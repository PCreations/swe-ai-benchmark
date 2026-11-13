#!/usr/bin/env python3
"""Tiny local runner HTTP API.

Endpoints:
  POST /v1/execute
  GET  /v1/stats/execution
"""
import argparse
import fnmatch
import json
import math
import os
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_TIMEOUT = 10
MAX_BODY = 50 * 1024 * 1024


class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class Stats:
    def __init__(self):
        self._lock = threading.Lock()
        self._durations = []

    def record(self, duration):
        with self._lock:
            self._durations.append(duration)

    def snapshot(self):
        with self._lock:
            d = list(self._durations)
        if not d:
            return {
                "ran": 0,
                "duration": {
                    "average": None,
                    "median": None,
                    "max": None,
                    "min": None,
                    "stddev": None,
                },
            }
        return {
            "ran": len(d),
            "duration": {
                "average": round(sum(d) / len(d), 3),
                "median": round(statistics.median(d), 3),
                "max": round(max(d), 3),
                "min": round(min(d), 3),
                "stddev": round(statistics.pstdev(d), 3) if len(d) > 1 else 0.0,
            },
        }


STATS = Stats()


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_request(body):
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_REQUEST", "Request body must be a JSON object")

    if "command" not in body:
        raise ApiError(400, "MISSING_COMMAND", "Field 'command' is required")
    command = body["command"]
    if not isinstance(command, str):
        raise ApiError(400, "INVALID_COMMAND", "Field 'command' must be a string")
    if not command.strip():
        raise ApiError(400, "INVALID_COMMAND", "Field 'command' must be a non-empty string")

    env = body.get("env", {})
    if env is None:
        env = {}
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        raise ApiError(400, "INVALID_ENV", "Field 'env' must be an object of string to string")
    for k in env:
        if not k or "=" in k or "\x00" in k or "\x00" in env[k]:
            raise ApiError(400, "INVALID_ENV", "Invalid environment variable: %r" % k)

    files = body.get("files", {})
    if files is None:
        files = {}
    if not isinstance(files, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in files.items()
    ):
        raise ApiError(400, "INVALID_FILES", "Field 'files' must be an object of string to string")
    for path in files:
        if not path or "\x00" in path:
            raise ApiError(400, "INVALID_FILES", "Invalid file path: %r" % path)
        if os.path.isabs(path):
            raise ApiError(400, "INVALID_FILES", "File path must be relative: %r" % path)
        norm = os.path.normpath(path)
        if norm == "." or norm == ".." or norm.startswith(".." + os.sep):
            raise ApiError(400, "INVALID_FILES", "File path escapes working directory: %r" % path)

    stdin = body.get("stdin", "")
    if stdin is None:
        stdin = ""
    if isinstance(stdin, list):
        if not all(isinstance(s, str) for s in stdin):
            raise ApiError(400, "INVALID_STDIN", "Field 'stdin' array must contain only strings")
        stdin = "\n".join(stdin)
    elif not isinstance(stdin, str):
        raise ApiError(400, "INVALID_STDIN", "Field 'stdin' must be a string or array of strings")

    timeout = body.get("timeout", DEFAULT_TIMEOUT)
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    if not _is_number(timeout) or not math.isfinite(timeout) or timeout <= 0:
        raise ApiError(400, "INVALID_TIMEOUT", "Field 'timeout' must be a positive number")

    track = body.get("track", [])
    if track is None:
        track = []
    if not isinstance(track, list) or not all(isinstance(t, str) for t in track):
        raise ApiError(400, "INVALID_TRACK", "Field 'track' must be an array of strings")
    patterns = []
    for t in track:
        patterns.append(_parse_pattern(t))

    return command, env, files, stdin, float(timeout), patterns


def _parse_pattern(pattern):
    if not pattern or not pattern.strip() or "\x00" in pattern:
        raise ApiError(400, "INVALID_TRACK", "Invalid track pattern: %r" % pattern)
    if pattern.startswith("/"):
        raise ApiError(400, "INVALID_TRACK", "Track pattern must be relative: %r" % pattern)
    segs = [s for s in pattern.split("/") if s not in ("", ".")]
    if not segs:
        raise ApiError(400, "INVALID_TRACK", "Invalid track pattern: %r" % pattern)
    if any(s == ".." for s in segs):
        raise ApiError(400, "INVALID_TRACK", "Track pattern escapes working directory: %r" % pattern)
    if pattern.endswith("/"):
        segs.append("/")  # marker: matches directories only -> no files
    return segs


def _seg_match(name, seg):
    if name.startswith(".") and not seg.startswith("."):
        return False
    return fnmatch.fnmatchcase(name, seg)


def _glob_files(root, segs):
    """Return set of relative file paths (POSIX) matching pattern segments."""
    results = set()

    def walk(dirpath, rel, i):
        if i >= len(segs):
            return
        seg = segs[i]
        last = i == len(segs) - 1
        if seg == "/":
            return
        try:
            entries = list(os.scandir(dirpath))
        except OSError:
            return
        if seg == "**":
            # zero directories
            if last:
                for e in entries:
                    if e.name.startswith("."):
                        continue
                    _consider(e, rel, recurse_all=True)
                return
            walk(dirpath, rel, i + 1)
            for e in entries:
                if e.name.startswith("."):
                    continue
                try:
                    if e.is_dir(follow_symlinks=False):
                        walk(e.path, rel + e.name + "/", i)
                except OSError:
                    pass
            return
        for e in entries:
            if not _seg_match(e.name, seg):
                continue
            try:
                if last:
                    if e.is_file():
                        results.add(rel + e.name)
                elif e.is_dir():
                    walk(e.path, rel + e.name + "/", i + 1)
            except OSError:
                pass

    def _consider(e, rel, recurse_all):
        try:
            if e.is_file():
                results.add(rel + e.name)
            elif e.is_dir(follow_symlinks=False):
                try:
                    sub = list(os.scandir(e.path))
                except OSError:
                    return
                for c in sub:
                    if c.name.startswith("."):
                        continue
                    _consider(c, rel + e.name + "/", recurse_all)
        except OSError:
            pass

    walk(root, "", 0)
    return results


def collect_tracked(workdir, patterns):
    real_root = os.path.realpath(workdir)
    matched = set()
    for segs in patterns:
        matched |= _glob_files(workdir, segs)
    out = {}
    for rel in sorted(matched):
        full = os.path.join(workdir, rel)
        real = os.path.realpath(full)
        if not real.startswith(real_root + os.sep):
            continue
        if not os.path.isfile(real):
            continue
        try:
            with open(real, "rb") as fh:
                data = fh.read()
        except OSError:
            continue
        out[rel] = data.decode("utf-8", errors="replace")
    return out


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except Exception:
            pass


def run_command(command, env, files, stdin, timeout, patterns=None):
    workdir = tempfile.mkdtemp(prefix="exec-")
    try:
        real_root = os.path.realpath(workdir)
        for rel, content in files.items():
            target = os.path.realpath(os.path.join(workdir, rel))
            if not (target == real_root or target.startswith(real_root + os.sep)):
                raise ApiError(400, "INVALID_FILES", "File path escapes working directory: %r" % rel)
            parent = os.path.dirname(target)
            try:
                os.makedirs(parent, exist_ok=True)
                with open(target, "w", encoding="utf-8") as fh:
                    fh.write(content)
            except (IsADirectoryError, NotADirectoryError, FileExistsError) as e:
                raise ApiError(400, "INVALID_FILES", "Cannot create file %r: %s" % (rel, e))

        child_env = dict(os.environ)
        child_env.update(env)
        shell = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"

        start = time.monotonic()
        proc = subprocess.Popen(
            [shell, "-c", command],
            cwd=workdir,
            env=child_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        timed_out = False
        try:
            out, err = proc.communicate(input=stdin.encode("utf-8"), timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_group(proc)
            try:
                out, err = proc.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                # Grandchildren may hold pipes open; give up on remaining output.
                out, err = b"", b""
                try:
                    proc.wait(timeout=1)
                except Exception:
                    pass
        duration = time.monotonic() - start
        if not timed_out:
            # Clean up any lingering background processes from the group.
            _kill_group(proc)

        exit_code = -1 if timed_out else proc.returncode
        if exit_code is None:
            exit_code = -1
        elif exit_code < 0 and not timed_out:
            # Killed by signal: report shell-style code.
            exit_code = 128 + (-exit_code)

        result = {
            "id": str(uuid.uuid4()),
            "stdout": (out or b"").decode("utf-8", errors="replace"),
            "stderr": (err or b"").decode("utf-8", errors="replace"),
            "exit_code": exit_code,
            "duration": round(duration, 3),
            "timed_out": timed_out,
        }
        if patterns:
            result["files"] = collect_tracked(workdir, patterns)
        return result
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "LocalRunner/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, status, obj):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _error(self, status, code, message):
        self._send(status, {"error": message, "code": code})

    def _path(self):
        return self.path.split("?", 1)[0].rstrip("/") or "/"

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                chunks = []
                while True:
                    line = self.rfile.readline().strip()
                    size = int(line.split(b";")[0], 16)
                    if size == 0:
                        self.rfile.readline()
                        break
                    chunks.append(self.rfile.read(size))
                    self.rfile.readline()
                return b"".join(chunks)
            return b""
        try:
            n = int(length)
        except ValueError:
            raise ApiError(400, "INVALID_REQUEST", "Invalid Content-Length")
        if n < 0 or n > MAX_BODY:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "Request body too large")
        return self.rfile.read(n)

    def _handle(self, method):
        try:
            path = self._path()
            if path == "/v1/execute":
                if method != "POST":
                    # Drain body to keep the connection usable.
                    self._read_body()
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "Method not allowed")
                raw = self._read_body()
                if not raw.strip():
                    raise ApiError(400, "INVALID_JSON", "Request body is empty")
                try:
                    body = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError) as e:
                    raise ApiError(400, "INVALID_JSON", "Malformed JSON: %s" % e)
                command, env, files, stdin, timeout, patterns = validate_request(body)
                result = run_command(command, env, files, stdin, timeout, patterns)
                STATS.record(result["duration"])
                self._send(201, result)
            elif path == "/v1/stats/execution":
                if method != "GET":
                    self._read_body()
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "Method not allowed")
                self._send(200, STATS.snapshot())
            else:
                self._read_body()
                raise ApiError(404, "NOT_FOUND", "Not found")
        except ApiError as e:
            self._error(e.status, e.code, e.message)
        except Exception as e:  # pragma: no cover
            try:
                self._error(500, "INTERNAL_ERROR", "Internal server error: %s" % e)
            except Exception:
                pass

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")

    def do_PATCH(self):
        self._handle("PATCH")


def main():
    parser = argparse.ArgumentParser(description="Local runner execution server")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--address", type=str, default="0.0.0.0")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.address, args.port), Handler)
    server.daemon_threads = True
    print("Listening on %s:%d" % (args.address, args.port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
