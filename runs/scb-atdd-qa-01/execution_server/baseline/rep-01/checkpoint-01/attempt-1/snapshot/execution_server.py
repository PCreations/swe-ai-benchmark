#!/usr/bin/env python3
"""Tiny local runner HTTP API.

Endpoints:
  POST /v1/execute
  GET  /v1/stats/execution
"""
import argparse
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
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn

DEFAULT_TIMEOUT = 10
MAX_BODY_BYTES = 50 * 1024 * 1024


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


# ---------------------------------------------------------------- validation

def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_request(body):
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_REQUEST", "request body must be a JSON object")

    if "command" not in body or body["command"] is None:
        raise ApiError(400, "MISSING_COMMAND", "field 'command' is required")
    command = body["command"]
    if not isinstance(command, str):
        raise ApiError(400, "INVALID_COMMAND", "field 'command' must be a string")
    if not command.strip():
        raise ApiError(400, "INVALID_COMMAND", "field 'command' must be a non-empty string")

    env = body.get("env")
    if env is None:
        env = {}
    if not isinstance(env, dict):
        raise ApiError(400, "INVALID_ENV", "field 'env' must be an object of strings")
    for k, v in env.items():
        if not isinstance(k, str) or not k or "=" in k or "\x00" in k:
            raise ApiError(400, "INVALID_ENV", "invalid environment variable name: %r" % k)
        if not isinstance(v, str) or "\x00" in v:
            raise ApiError(400, "INVALID_ENV", "environment variable %r must be a string" % k)

    files = body.get("files")
    if files is None:
        files = {}
    if not isinstance(files, dict):
        raise ApiError(400, "INVALID_FILES", "field 'files' must be an object of strings")
    for k, v in files.items():
        if not isinstance(v, str):
            raise ApiError(400, "INVALID_FILES", "content of file %r must be a string" % k)
        _check_path(k)

    stdin = body.get("stdin")
    if stdin is None:
        stdin = ""
    if isinstance(stdin, list):
        for item in stdin:
            if not isinstance(item, str):
                raise ApiError(400, "INVALID_STDIN", "field 'stdin' array must contain only strings")
        stdin = "\n".join(stdin)
    elif not isinstance(stdin, str):
        raise ApiError(400, "INVALID_STDIN", "field 'stdin' must be a string or an array of strings")

    timeout = body.get("timeout")
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    if not _is_number(timeout) or not math.isfinite(timeout) or timeout <= 0:
        raise ApiError(400, "INVALID_TIMEOUT", "field 'timeout' must be a positive number of seconds")

    return command, env, files, stdin, float(timeout)


def _check_path(path):
    if not isinstance(path, str) or not path or "\x00" in path:
        raise ApiError(400, "INVALID_FILES", "invalid file path: %r" % (path,))
    if path.startswith("/") or path.startswith("\\"):
        raise ApiError(400, "INVALID_FILES", "file path must be relative: %r" % path)
    parts = path.replace("\\", "/").split("/")
    if any(p == ".." for p in parts):
        raise ApiError(400, "INVALID_FILES", "file path must not escape working directory: %r" % path)
    if all(p in ("", ".") for p in parts):
        raise ApiError(400, "INVALID_FILES", "invalid file path: %r" % path)


# ------------------------------------------------------------------ execution

def _write_files(workdir, files):
    root = os.path.realpath(workdir)
    for rel, content in files.items():
        target = os.path.realpath(os.path.join(root, rel))
        if not target.startswith(root + os.sep):
            raise ApiError(400, "INVALID_FILES", "file path must not escape working directory: %r" % rel)
        parent = os.path.dirname(target)
        try:
            os.makedirs(parent, exist_ok=True)
            with open(target, "w", encoding="utf-8", newline="") as fh:
                fh.write(content)
        except OSError as exc:
            raise ApiError(400, "INVALID_FILES", "could not write file %r: %s" % (rel, exc))


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def run_command(command, env, files, stdin, timeout):
    workdir = tempfile.mkdtemp(prefix="runner-")
    try:
        _write_files(workdir, files)
        child_env = dict(os.environ)
        child_env.update(env)
        child_env["PWD"] = workdir

        timed_out = False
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
        try:
            out, err = proc.communicate(input=stdin.encode("utf-8"), timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_group(proc)
            try:
                out, err = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                out, err = b"", b""
        duration = time.monotonic() - start
        # Clean up any lingering background processes from the group.
        _kill_group(proc)
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass

        if timed_out:
            exit_code = -1
        else:
            rc = proc.returncode
            exit_code = rc if rc is not None and rc >= 0 else (128 - rc if rc is not None else -1)

        return {
            "id": str(uuid.uuid4()),
            "stdout": (out or b"").decode("utf-8", errors="replace"),
            "stderr": (err or b"").decode("utf-8", errors="replace"),
            "exit_code": exit_code,
            "duration": round(duration, 3),
            "timed_out": timed_out,
        }, duration
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# --------------------------------------------------------------------- server

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "LocalRunner/1.0"

    def log_message(self, fmt, *args):  # keep quiet
        pass

    def _send_json(self, status, payload):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _send_error(self, status, code, message):
        self._send_json(status, {"error": message, "code": code})

    def _path(self):
        return self.path.split("?", 1)[0].rstrip("/") or "/"

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
                return self._read_chunked()
            return b""
        try:
            n = int(length)
        except ValueError:
            raise ApiError(400, "INVALID_CONTENT_LENGTH", "invalid Content-Length header")
        if n < 0:
            raise ApiError(400, "INVALID_CONTENT_LENGTH", "invalid Content-Length header")
        if n > MAX_BODY_BYTES:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "request body too large")
        return self.rfile.read(n)

    def _read_chunked(self):
        chunks = []
        total = 0
        while True:
            line = self.rfile.readline().strip()
            try:
                size = int(line.split(b";")[0], 16)
            except ValueError:
                raise ApiError(400, "INVALID_BODY", "malformed chunked body")
            if size == 0:
                while self.rfile.readline().strip():
                    pass
                break
            total += size
            if total > MAX_BODY_BYTES:
                raise ApiError(413, "PAYLOAD_TOO_LARGE", "request body too large")
            chunks.append(self.rfile.read(size))
            self.rfile.readline()
        return b"".join(chunks)

    def _dispatch(self, method):
        try:
            path = self._path()
            if path == "/v1/execute":
                if method != "POST":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method %s not allowed" % method)
                self._handle_execute()
            elif path == "/v1/stats/execution":
                if method not in ("GET", "HEAD"):
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method %s not allowed" % method)
                self._send_json(200, STATS.snapshot())
            else:
                raise ApiError(404, "NOT_FOUND", "route not found: %s" % path)
        except ApiError as exc:
            self.close_connection = True if exc.status >= 500 else self.close_connection
            self._send_error(exc.status, exc.code, exc.message)
        except Exception as exc:  # pragma: no cover
            self._send_error(500, "INTERNAL_ERROR", "internal server error: %s" % exc)

    def _handle_execute(self):
        raw = self._read_body()
        if not raw.strip():
            raise ApiError(400, "INVALID_JSON", "request body is required")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "INVALID_JSON", "request body is not valid JSON")
        command, env, files, stdin, timeout = validate_request(body)
        try:
            result, duration = run_command(command, env, files, stdin, timeout)
        except ApiError:
            raise
        except OSError as exc:
            raise ApiError(500, "EXECUTION_FAILED", "failed to execute command: %s" % exc)
        STATS.record(duration)
        self._send_json(201, result)

    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("HEAD")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_PATCH(self):
        self._dispatch("PATCH")


class Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    parser = argparse.ArgumentParser(description="Local runner execution server")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--address", type=str, default="0.0.0.0")
    args = parser.parse_args()
    server = Server((args.address, args.port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
