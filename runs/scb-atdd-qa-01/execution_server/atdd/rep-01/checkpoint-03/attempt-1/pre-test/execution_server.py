"""Tiny local runner HTTP API.

Endpoints:
  POST /v1/execute          run a shell command in a throwaway working directory
  GET  /v1/stats/execution  in-memory rollup stats of all runs since start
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

DEFAULT_TIMEOUT = 10.0


class ApiError(Exception):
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
            values = list(self._durations)
        if not values:
            return {
                "ran": 0,
                "duration": {k: None for k in ("average", "median", "max", "min", "stddev")},
            }
        return {
            "ran": len(values),
            "duration": {
                "average": round(statistics.fmean(values), 3),
                "median": round(statistics.median(values), 3),
                "max": round(max(values), 3),
                "min": round(min(values), 3),
                "stddev": round(statistics.pstdev(values), 3),
            },
        }


STATS = Stats()


# ---------------------------------------------------------------- validation


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_request(body):
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_REQUEST", "request body must be a JSON object")

    if "command" not in body:
        raise ApiError(400, "MISSING_FIELD", "'command' is required")
    command = body["command"]
    if not isinstance(command, str):
        raise ApiError(400, "INVALID_FIELD", "'command' must be a string")
    if not command.strip():
        raise ApiError(400, "INVALID_FIELD", "'command' must be a non-empty string")

    env = body.get("env", {})
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        raise ApiError(400, "INVALID_FIELD", "'env' must be an object of string to string")
    for k, v in env.items():
        if not k or "=" in k or "\x00" in k or "\x00" in v:
            raise ApiError(400, "INVALID_FIELD", f"invalid environment variable {k!r}")

    files = body.get("files", {})
    if not isinstance(files, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in files.items()
    ):
        raise ApiError(400, "INVALID_FIELD", "'files' must be an object of string to string")
    for path in files:
        norm = os.path.normpath(path)
        if (
            not path
            or "\x00" in path
            or os.path.isabs(path)
            or norm == "."
            or norm == ".."
            or norm.startswith(".." + os.sep)
        ):
            raise ApiError(400, "INVALID_FIELD", f"invalid file path {path!r}")

    stdin = body.get("stdin", "")
    if stdin is None:
        stdin = ""
    if isinstance(stdin, list):
        if not all(isinstance(s, str) for s in stdin):
            raise ApiError(400, "INVALID_FIELD", "'stdin' array must contain only strings")
        stdin = "\n".join(stdin)
    elif not isinstance(stdin, str):
        raise ApiError(400, "INVALID_FIELD", "'stdin' must be a string or an array of strings")

    timeout = body.get("timeout", DEFAULT_TIMEOUT)
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    if not _is_number(timeout) or not math.isfinite(timeout) or timeout <= 0:
        raise ApiError(400, "INVALID_FIELD", "'timeout' must be a number greater than 0")

    track = body.get("track", [])
    if track is None:
        track = []
    if not isinstance(track, list) or not all(isinstance(t, str) for t in track):
        raise ApiError(400, "INVALID_FIELD", "'track' must be an array of strings")
    patterns = [_parse_pattern(t) for t in track]

    return command, env, files, stdin, float(timeout), patterns


def _parse_pattern(pattern):
    """Split a POSIX glob into path segments, rejecting anything escaping the workdir."""
    if not pattern or "\x00" in pattern:
        raise ApiError(400, "INVALID_TRACK_PATTERN", f"invalid track pattern {pattern!r}")
    if pattern.startswith("/"):
        raise ApiError(
            400, "INVALID_TRACK_PATTERN", f"track pattern must be relative: {pattern!r}"
        )
    segments = [seg for seg in pattern.split("/") if seg not in ("", ".")]
    if any(seg == ".." for seg in segments):
        raise ApiError(
            400, "INVALID_TRACK_PATTERN", f"track pattern must not contain '..': {pattern!r}"
        )
    if not segments:
        raise ApiError(400, "INVALID_TRACK_PATTERN", f"invalid track pattern {pattern!r}")
    if pattern.endswith("/"):
        # A trailing slash only matches directories; we only report files.
        return None
    # Collapse runs of consecutive '**' segments.
    collapsed = []
    for seg in segments:
        if seg == "**" and collapsed and collapsed[-1] == "**":
            continue
        collapsed.append(seg)
    return tuple(collapsed)


# ---------------------------------------------------------------- tracking


def _segment_matches(pat, name):
    # POSIX glob: a leading '.' must be matched explicitly.
    if name.startswith(".") and not pat.startswith("."):
        return False
    return fnmatch.fnmatchcase(name, pat)


def _path_matches(pat_segs, parts):
    if not pat_segs:
        return not parts
    head = pat_segs[0]
    if head == "**":
        # '**' matches zero or more (non-hidden) directory levels.
        if _path_matches(pat_segs[1:], parts):
            return True
        if len(parts) > 1 and not parts[0].startswith("."):
            return _path_matches(pat_segs, parts[1:])
        return False
    if not parts:
        return False
    return _segment_matches(head, parts[0]) and _path_matches(pat_segs[1:], parts[1:])


def collect_tracked(workdir, patterns):
    patterns = [p for p in patterns if p]
    result = {}
    if not patterns:
        return result
    root = os.path.realpath(workdir)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root)
            parts = rel.split(os.sep)
            if not any(_path_matches(p, parts) for p in patterns):
                continue
            real = os.path.realpath(full)
            if os.path.commonpath([root, real]) != root or not os.path.isfile(real):
                continue
            try:
                with open(real, "rb") as fh:
                    data = fh.read()
            except OSError:
                continue
            result["/".join(parts)] = data.decode("utf-8", errors="replace")
    return result


# ---------------------------------------------------------------- execution


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def run(command, env, files, stdin, timeout, patterns=None):
    workdir = tempfile.mkdtemp(prefix="exec-run-")
    try:
        for rel, content in files.items():
            dest = os.path.join(workdir, rel)
            parent = os.path.dirname(dest)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(dest, "w", encoding="utf-8") as fh:
                fh.write(content)

        child_env = dict(os.environ)
        child_env.update(env)

        start = time.monotonic()
        proc = subprocess.Popen(
            ["/bin/sh", "-c", command],
            cwd=workdir,
            env=child_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        timed_out = False
        try:
            out, err = proc.communicate(stdin.encode("utf-8"), timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_group(proc)
            try:
                out, err = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                out, err = b"", b""
        duration = time.monotonic() - start
        # Ensure any lingering grandchildren are cleaned up.
        _kill_group(proc)

        exit_code = -1 if timed_out else proc.returncode
        if exit_code is None:
            exit_code = -1
        result = {
            "id": str(uuid.uuid4()),
            "stdout": (out or b"").decode("utf-8", errors="replace"),
            "stderr": (err or b"").decode("utf-8", errors="replace"),
            "exit_code": int(exit_code),
            "duration": round(duration, 3),
            "timed_out": timed_out,
        }
        if patterns:
            result["files"] = collect_tracked(workdir, patterns)
        return result
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------------- HTTP


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ExecutionServer/1.0"

    def log_message(self, fmt, *args):  # keep quiet
        pass

    def _send(self, status, payload):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _error(self, err):
        self._send(err.status, {"error": err.message, "code": err.code})

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            return b""
        try:
            n = int(length)
        except ValueError:
            raise ApiError(400, "INVALID_REQUEST", "invalid Content-Length")
        if n < 0:
            raise ApiError(400, "INVALID_REQUEST", "invalid Content-Length")
        return self.rfile.read(n)

    def _path(self):
        return self.path.split("?", 1)[0].rstrip("/") or "/"

    def _dispatch(self, method):
        try:
            path = self._path()
            if path == "/v1/execute":
                if method != "POST":
                    self._drain()
                    raise ApiError(405, "METHOD_NOT_ALLOWED", f"{method} not allowed on {path}")
                self._handle_execute()
            elif path == "/v1/stats/execution":
                if method != "GET":
                    self._drain()
                    raise ApiError(405, "METHOD_NOT_ALLOWED", f"{method} not allowed on {path}")
                self._send(200, STATS.snapshot())
            else:
                self._drain()
                raise ApiError(404, "NOT_FOUND", f"no route for {method} {path}")
        except ApiError as e:
            self._error(e)
        except Exception as e:  # pragma: no cover - unexpected
            try:
                self._error(ApiError(500, "INTERNAL_ERROR", f"internal error: {e}"))
            except Exception:
                pass

    def _drain(self):
        try:
            self._read_body()
        except ApiError:
            pass

    def _handle_execute(self):
        raw = self._read_body()
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "INVALID_JSON", "request body is not valid JSON")
        command, env, files, stdin, timeout, patterns = validate_request(body)
        try:
            result = run(command, env, files, stdin, timeout, patterns)
        except OSError as e:
            raise ApiError(500, "EXECUTION_FAILED", f"failed to execute command: {e}")
        STATS.record(result["duration"])
        self._send(201, result)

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


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local execution server")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--address", default="0.0.0.0")
    args = parser.parse_args(argv)

    server = ThreadingHTTPServer((args.address, args.port), Handler)
    server.daemon_threads = True

    def _stop(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
