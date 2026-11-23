"""Tiny local runner HTTP API.

Endpoints:
  POST /v1/execute          run a shell command in a throwaway working directory
  GET  /v1/stats/execution  in-memory rollup stats of all runs
"""

import argparse
import glob
import json
import math
import os
import shutil
import signal
import statistics
import subprocess
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_TIMEOUT = 10.0
MAX_BODY_BYTES = 10 * 1024 * 1024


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

def _validate(payload):
    if not isinstance(payload, dict):
        raise ApiError(400, "INVALID_REQUEST", "request body must be a JSON object")

    if "command" not in payload:
        raise ApiError(400, "MISSING_COMMAND", "'command' is required")
    command = payload["command"]
    if not isinstance(command, str) or not command.strip():
        raise ApiError(400, "INVALID_COMMAND", "'command' must be a non-empty string")

    env = payload.get("env", {})
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        raise ApiError(400, "INVALID_ENV", "'env' must be an object of string to string")

    files = payload.get("files", {})
    if not isinstance(files, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in files.items()
    ):
        raise ApiError(400, "INVALID_FILES", "'files' must be an object of string to string")
    for name in files:
        norm = os.path.normpath(name)
        if (
            not name
            or os.path.isabs(name)
            or norm == "."
            or norm.startswith("..")
        ):
            raise ApiError(400, "INVALID_FILES", f"invalid file path: {name!r}")

    stdin = payload.get("stdin", "")
    if stdin is None:
        stdin = ""
    if isinstance(stdin, list):
        if not all(isinstance(s, str) for s in stdin):
            raise ApiError(400, "INVALID_STDIN", "'stdin' array items must be strings")
        stdin = "\n".join(stdin)
    elif not isinstance(stdin, str):
        raise ApiError(400, "INVALID_STDIN", "'stdin' must be a string or array of strings")

    timeout = payload.get("timeout", DEFAULT_TIMEOUT)
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ApiError(400, "INVALID_TIMEOUT", "'timeout' must be a positive number of seconds")

    if "track" in payload:
        track = payload["track"]
        if not isinstance(track, list) or not all(isinstance(t, str) for t in track):
            raise ApiError(400, "INVALID_TRACK", "'track' must be an array of glob strings")
        for pattern in track:
            parts = pattern.split("/")
            if not pattern.strip() or pattern.startswith("/") or ".." in parts or "\x00" in pattern:
                raise ApiError(400, "INVALID_TRACK", f"invalid track pattern: {pattern!r}")
    else:
        track = []

    return command, env, files, stdin, float(timeout), track


# ---------------------------------------------------------------- execution

def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def collect_tracked(workdir, patterns):
    """Resolve globs relative to workdir and read matched regular files."""
    root = os.path.realpath(workdir)
    matches = set()
    for pattern in patterns:
        for rel in glob.glob(pattern, root_dir=root, recursive=True):
            full = os.path.realpath(os.path.join(root, rel))
            if os.path.commonpath([root, full]) != root or not os.path.isfile(full):
                continue
            matches.add(os.path.relpath(os.path.join(root, rel), root).replace(os.sep, "/"))
    result = {}
    for rel in sorted(matches):
        try:
            with open(os.path.join(root, rel), "rb") as fh:
                result[rel] = fh.read().decode("utf-8", errors="replace")
        except OSError:
            continue
    return result


def run_command(command, env, files, stdin, timeout, track=None):
    workdir = tempfile.mkdtemp(prefix="exec-run-")
    try:
        for name, content in files.items():
            path = os.path.join(workdir, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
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
                # Pipes held open by stray descendants; give up on them.
                for stream in (proc.stdout, proc.stderr):
                    try:
                        stream.close()
                    except OSError:
                        pass
                proc.wait(timeout=5)
                out, err = b"", b""
        duration = time.monotonic() - start

        exit_code = -1 if timed_out else proc.returncode
        if exit_code is None:
            exit_code = -1
        elif exit_code < 0 and not timed_out:
            # Killed by a signal: mirror shell convention.
            exit_code = 128 + (-exit_code)

        result = {
            "id": str(uuid.uuid4()),
            "stdout": (out or b"").decode("utf-8", errors="replace"),
            "stderr": (err or b"").decode("utf-8", errors="replace"),
            "exit_code": exit_code,
            "duration": round(duration, 3),
            "timed_out": timed_out,
        }
        if track:
            result["files"] = collect_tracked(workdir, track)
        return result, duration
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ExecutionServer/1.0"

    def log_message(self, fmt, *args):  # keep quiet
        pass

    def _send(self, status, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _error(self, err):
        self._send(err.status, {"error": err.message, "code": err.code})

    def _path(self):
        return self.path.split("?", 1)[0].rstrip("/") or "/"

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
        if n > MAX_BODY_BYTES:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "request body too large")
        return self.rfile.read(n)

    def _dispatch(self, method):
        try:
            path = self._path()
            if path == "/v1/execute":
                if method != "POST":
                    # drain body to keep the connection usable
                    self._read_body()
                    raise ApiError(405, "METHOD_NOT_ALLOWED", f"{method} not allowed on {path}")
                self._handle_execute()
            elif path == "/v1/stats/execution":
                if method != "GET":
                    self._read_body()
                    raise ApiError(405, "METHOD_NOT_ALLOWED", f"{method} not allowed on {path}")
                self._send(200, STATS.snapshot())
            else:
                self._read_body()
                raise ApiError(404, "NOT_FOUND", f"no route for {method} {path}")
        except ApiError as err:
            self._error(err)
        except Exception as exc:  # pragma: no cover - unexpected
            self._error(ApiError(500, "INTERNAL_ERROR", f"internal server error: {exc}"))

    def _handle_execute(self):
        raw = self._read_body()
        if not raw.strip():
            raise ApiError(400, "INVALID_JSON", "request body is empty")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "INVALID_JSON", "request body is not valid JSON")
        command, env, files, stdin, timeout, track = _validate(payload)
        try:
            result, duration = run_command(command, env, files, stdin, timeout, track)
        except OSError as exc:
            raise ApiError(500, "EXECUTION_FAILED", f"failed to run command: {exc}")
        STATS.record(duration)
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


def main():
    parser = argparse.ArgumentParser(description="Local execution runner API")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--address", type=str, default="0.0.0.0")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.address, args.port), Handler)
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
