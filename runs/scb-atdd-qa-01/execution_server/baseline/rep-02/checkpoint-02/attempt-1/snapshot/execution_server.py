#!/usr/bin/env python3
"""Tiny local runner HTTP API.

Endpoints:
  POST /v1/execute
  GET  /v1/stats/execution
"""
import argparse
import glob
import json
import math
import os
from re import error as re_error
import shutil
import signal
import statistics
import subprocess
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_TIMEOUT = 10


class ClientError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


# ---------------------------------------------------------------- stats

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
                "duration": {k: None for k in ("average", "median", "max", "min", "stddev")},
            }
        return {
            "ran": len(d),
            "duration": {
                "average": round(sum(d) / len(d), 3),
                "median": round(statistics.median(d), 3),
                "max": round(max(d), 3),
                "min": round(min(d), 3),
                "stddev": round(statistics.pstdev(d), 3),
            },
        }


STATS = Stats()


# ---------------------------------------------------------------- validation

def validate_execute(body):
    if not isinstance(body, dict):
        raise ClientError(400, "INVALID_REQUEST", "request body must be a JSON object")

    if "command" not in body:
        raise ClientError(400, "MISSING_FIELD", "missing required field: command")
    command = body["command"]
    if not isinstance(command, str):
        raise ClientError(400, "INVALID_FIELD", "command must be a string")
    if not command.strip():
        raise ClientError(400, "INVALID_FIELD", "command must be a non-empty string")

    env = body.get("env", {})
    if not isinstance(env, dict):
        raise ClientError(400, "INVALID_FIELD", "env must be an object of string to string")
    for k, v in env.items():
        if not isinstance(v, str) or not k or "=" in k or "\x00" in k or "\x00" in v:
            raise ClientError(400, "INVALID_FIELD", "env must be an object of string to string")

    files = body.get("files", {})
    if not isinstance(files, dict):
        raise ClientError(400, "INVALID_FIELD", "files must be an object of string to string")
    for k, v in files.items():
        if not isinstance(v, str):
            raise ClientError(400, "INVALID_FIELD", "files must be an object of string to string")
        check_path(k)

    stdin = body.get("stdin")
    if stdin is None:
        stdin = ""
    if isinstance(stdin, list):
        if not all(isinstance(s, str) for s in stdin):
            raise ClientError(400, "INVALID_FIELD", "stdin array must contain only strings")
        stdin = "\n".join(stdin)
    elif not isinstance(stdin, str):
        raise ClientError(400, "INVALID_FIELD", "stdin must be a string or an array of strings")

    timeout = body.get("timeout")
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise ClientError(400, "INVALID_FIELD", "timeout must be a number")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ClientError(400, "INVALID_FIELD", "timeout must be a positive number")

    track = body.get("track")
    if track is None:
        track = []
    if not isinstance(track, list):
        raise ClientError(400, "INVALID_FIELD", "track must be an array of glob strings")
    for pat in track:
        check_pattern(pat)

    return command, env, files, stdin, float(timeout), track


def check_pattern(pat):
    if not isinstance(pat, str):
        raise ClientError(400, "INVALID_FIELD", "track must be an array of glob strings")
    if not pat.strip() or "\x00" in pat:
        raise ClientError(400, "INVALID_FIELD", "invalid track pattern: %r" % pat)
    if pat.startswith("/") or pat.startswith("\\"):
        raise ClientError(400, "INVALID_FIELD", "track pattern must be relative: %s" % pat)
    parts = pat.replace("\\", "/").split("/")
    if any(p == ".." for p in parts):
        raise ClientError(400, "INVALID_FIELD", "track pattern must not escape working directory: %s" % pat)
    if all(p in ("", ".") for p in parts):
        raise ClientError(400, "INVALID_FIELD", "invalid track pattern: %s" % pat)


def check_path(path):
    if not path or "\x00" in path:
        raise ClientError(400, "INVALID_FIELD", "invalid file path: %r" % path)
    if path.startswith("/") or path.startswith("\\"):
        raise ClientError(400, "INVALID_FIELD", "file path must be relative: %s" % path)
    parts = path.replace("\\", "/").split("/")
    if any(p == ".." for p in parts):
        raise ClientError(400, "INVALID_FIELD", "file path must not escape working directory: %s" % path)
    if all(p in ("", ".") for p in parts):
        raise ClientError(400, "INVALID_FIELD", "invalid file path: %s" % path)


# ---------------------------------------------------------------- execution

def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def collect_tracked(root, patterns):
    result = {}
    base = glob.escape(root)
    for pat in patterns:
        try:
            matches = glob.glob(os.path.join(base, pat), recursive=True)
        except (OSError, ValueError, re_error):
            continue
        for m in matches:
            real = os.path.realpath(m)
            if not real.startswith(root + os.sep):
                continue
            if not os.path.isfile(real):
                continue
            rel = os.path.relpath(os.path.normpath(m), root).replace(os.sep, "/")
            if rel in result or rel.startswith("../"):
                continue
            try:
                with open(real, "rb") as fh:
                    data = fh.read()
            except OSError:
                continue
            result[rel] = data.decode("utf-8", errors="replace")
    return {k: result[k] for k in sorted(result)}


def run(command, env, files, stdin, timeout, track=None):
    workdir = tempfile.mkdtemp(prefix="runner-")
    try:
        root = os.path.realpath(workdir)
        for rel, content in files.items():
            target = os.path.realpath(os.path.join(root, rel))
            if not (target == root or target.startswith(root + os.sep)):
                raise ClientError(400, "INVALID_FIELD", "file path escapes working directory: %s" % rel)
            parent = os.path.dirname(target)
            try:
                os.makedirs(parent, exist_ok=True)
                with open(target, "w", encoding="utf-8") as fh:
                    fh.write(content)
            except OSError as e:
                raise ClientError(400, "INVALID_FIELD", "cannot write file %s: %s" % (rel, e))

        child_env = dict(os.environ)
        child_env.update(env)
        shell = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"

        start = time.monotonic()
        proc = subprocess.Popen(
            [shell, "-c", command],
            cwd=root,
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
                # Grandchildren may hold pipes open; give up on further output.
                for s in (proc.stdout, proc.stderr):
                    try:
                        s.close()
                    except Exception:
                        pass
                proc.wait()
                out, err = b"", b""
        duration = time.monotonic() - start
        # Make sure no stray children of the group remain.
        if not timed_out:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass

        exit_code = -1 if timed_out else proc.returncode
        payload = {
            "id": str(uuid.uuid4()),
            "stdout": (out or b"").decode("utf-8", errors="replace"),
            "stderr": (err or b"").decode("utf-8", errors="replace"),
            "exit_code": exit_code,
            "duration": round(duration, 3),
            "timed_out": timed_out,
        }
        if track:
            payload["files"] = collect_tracked(root, track)
        return payload, duration
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "LocalRunner/1.0"

    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, status, payload):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _error(self, status, code, message):
        self._send(status, {"error": message, "code": code})

    def _path(self):
        p = self.path.split("?", 1)[0]
        if len(p) > 1:
            p = p.rstrip("/")
        return p

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            return b""
        try:
            n = int(length)
        except ValueError:
            raise ClientError(400, "INVALID_REQUEST", "invalid Content-Length")
        if n < 0:
            raise ClientError(400, "INVALID_REQUEST", "invalid Content-Length")
        return self.rfile.read(n)

    def _dispatch(self, method):
        try:
            path = self._path()
            routes = {
                "/v1/execute": {"POST": self._execute},
                "/v1/stats/execution": {"GET": self._stats},
            }
            if path not in routes:
                # drain body to keep connection sane
                if method in ("POST", "PUT", "PATCH"):
                    self._read_body()
                raise ClientError(404, "NOT_FOUND", "no such endpoint: %s" % path)
            handler = routes[path].get(method)
            if handler is None:
                if method in ("POST", "PUT", "PATCH"):
                    self._read_body()
                raise ClientError(405, "METHOD_NOT_ALLOWED", "method %s not allowed on %s" % (method, path))
            handler()
        except ClientError as e:
            self._error(e.status, e.code, e.message)
        except Exception as e:  # pragma: no cover
            try:
                self._error(500, "INTERNAL_ERROR", "internal server error: %s" % e)
            except Exception:
                pass

    def _execute(self):
        raw = self._read_body()
        if not raw.strip():
            raise ClientError(400, "INVALID_JSON", "request body is empty")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            raise ClientError(400, "INVALID_JSON", "malformed JSON body: %s" % e)
        command, env, files, stdin, timeout, track = validate_execute(body)
        try:
            result, duration = run(command, env, files, stdin, timeout, track)
        except ClientError:
            raise
        except OSError as e:
            self._error(500, "EXECUTION_FAILED", "failed to start process: %s" % e)
            return
        STATS.record(result["duration"])
        self._send(201, result)

    def _stats(self):
        self._send(200, STATS.snapshot())

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_PATCH(self):
        self._dispatch("PATCH")


def main():
    parser = argparse.ArgumentParser(description="Local runner API")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--address", type=str, default="0.0.0.0")
    args = parser.parse_args()
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((args.address, args.port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
