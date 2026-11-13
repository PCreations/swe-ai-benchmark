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

DEFAULT_TIMEOUT = 10
MAX_BODY_BYTES = 10 * 1024 * 1024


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
            d = list(self._durations)
        if not d:
            stats = dict.fromkeys(("average", "median", "max", "min", "stddev"))
        else:
            stats = {
                "average": round(statistics.fmean(d), 3),
                "median": round(statistics.median(d), 3),
                "max": round(max(d), 3),
                "min": round(min(d), 3),
                "stddev": round(statistics.pstdev(d), 3),
            }
        return {"ran": len(d), "duration": stats}


STATS = Stats()


# ---------------------------------------------------------------- validation


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _validate_str_map(body, name):
    value = body.get(name, {})
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ApiError(400, "INVALID_" + name.upper(), f"'{name}' must be an object of strings")
    for k, v in value.items():
        if not isinstance(v, str):
            raise ApiError(400, "INVALID_" + name.upper(), f"'{name}.{k}' must be a string")
    return value


def validate(body):
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_BODY", "request body must be a JSON object")

    if "command" not in body:
        raise ApiError(400, "MISSING_COMMAND", "'command' is required")
    command = body["command"]
    if not isinstance(command, str) or not command.strip():
        raise ApiError(400, "INVALID_COMMAND", "'command' must be a non-empty string")

    env = _validate_str_map(body, "env")
    files = _validate_str_map(body, "files")
    for path in files:
        if not path or os.path.isabs(path) or ".." in path.replace("\\", "/").split("/"):
            raise ApiError(400, "INVALID_FILES", f"invalid file path: {path!r}")
        if "\x00" in path:
            raise ApiError(400, "INVALID_FILES", "file path contains NUL byte")

    stdin = body.get("stdin", "")
    if stdin is None:
        stdin = ""
    if isinstance(stdin, list):
        if not all(isinstance(s, str) for s in stdin):
            raise ApiError(400, "INVALID_STDIN", "'stdin' array must contain only strings")
        stdin = "".join(s + "\n" for s in stdin)
    elif not isinstance(stdin, str):
        raise ApiError(400, "INVALID_STDIN", "'stdin' must be a string or an array of strings")

    timeout = body.get("timeout", DEFAULT_TIMEOUT)
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    if not _is_number(timeout) or not math.isfinite(timeout) or timeout <= 0:
        raise ApiError(400, "INVALID_TIMEOUT", "'timeout' must be a number of seconds > 0")

    track = body.get("track")
    if track is None:
        track = []
    if not isinstance(track, list):
        raise ApiError(400, "INVALID_TRACK", "'track' must be an array of glob strings")
    for pattern in track:
        if not isinstance(pattern, str) or not pattern:
            raise ApiError(400, "INVALID_TRACK", "'track' entries must be non-empty strings")
        if "\x00" in pattern:
            raise ApiError(400, "INVALID_TRACK", "track pattern contains NUL byte")
        if pattern.startswith("/") or os.path.isabs(pattern):
            raise ApiError(400, "INVALID_TRACK", f"track pattern must be relative: {pattern!r}")
        if ".." in pattern.split("/"):
            raise ApiError(
                400, "INVALID_TRACK", f"track pattern must not escape the working directory: {pattern!r}"
            )

    return command, env, files, stdin, float(timeout), track


# ---------------------------------------------------------------- tracking


def _split_pattern(pattern):
    return [seg for seg in pattern.split("/") if seg not in ("", ".")]


def _seg_match(name, seg):
    # Like POSIX glob: wildcards do not match a leading dot.
    if name.startswith(".") and not seg.startswith("."):
        return False
    return fnmatch.fnmatchcase(name, seg)


def _match(parts, segs):
    """Match path components against pattern segments ('**' = zero or more dirs)."""
    if not segs:
        return not parts
    seg = segs[0]
    if seg == "**":
        if _match(parts, segs[1:]):
            return True
        # '**' consumes one directory component (never the final file name alone
        # unless further segments allow it), skipping hidden directories.
        return bool(parts) and not parts[0].startswith(".") and _match(parts[1:], segs)
    return bool(parts) and _seg_match(parts[0], seg) and _match(parts[1:], segs[1:])


def collect_tracked(root, patterns):
    """Resolve globs relative to root and return {relative_path: contents}."""
    compiled = [_split_pattern(p) for p in patterns]
    compiled = [c for c in compiled if c]
    matched = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        rel_dir = os.path.relpath(dirpath, root)
        prefix = [] if rel_dir == "." else rel_dir.split(os.sep)
        for name in sorted(filenames):
            parts = prefix + [name]
            if any(_match(parts, segs) for segs in compiled):
                matched.append("/".join(parts))
    result = {}
    for rel in matched:
        full = os.path.join(root, *rel.split("/"))
        real = os.path.realpath(full)
        if os.path.commonpath([root, real]) != root or not os.path.isfile(real):
            continue
        try:
            with open(real, "rb") as fh:
                data = fh.read()
        except OSError:
            continue
        result[rel] = data.decode("utf-8", errors="replace")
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


def run(command, env, files, stdin, timeout, track=None):
    workdir = tempfile.mkdtemp(prefix="run-")
    try:
        root = os.path.realpath(workdir)
        for rel, content in files.items():
            target = os.path.realpath(os.path.join(root, rel))
            if os.path.commonpath([root, target]) != root:
                raise ApiError(400, "INVALID_FILES", f"invalid file path: {rel!r}")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "w", encoding="utf-8", newline="") as fh:
                fh.write(content)

        child_env = dict(os.environ)
        child_env.update(env)

        timed_out = False
        start = time.monotonic()
        proc = subprocess.Popen(
            ["/bin/sh", "-c", command],
            cwd=root,
            env=child_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            out, err = proc.communicate(stdin.encode("utf-8"), timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_group(proc)
            try:
                out, err = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                # Grandchildren may still hold the pipes open; give up on them.
                for f in (proc.stdout, proc.stderr):
                    try:
                        f.close()
                    except OSError:
                        pass
                proc.wait()
                out, err = b"", b""
        duration = time.monotonic() - start
        # Clean up any leftover processes in the group.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass

        exit_code = -1 if timed_out else proc.returncode
        if exit_code is None:
            exit_code = -1
        elif exit_code < 0 and not timed_out:
            # Killed by a signal: report shell-like 128+N.
            exit_code = 128 - exit_code

        result = {
            "id": str(uuid.uuid4()),
            "stdout": (out or b"").decode("utf-8", errors="replace"),
            "stderr": (err or b"").decode("utf-8", errors="replace"),
            "exit_code": exit_code,
            "duration": round(duration, 3),
            "timed_out": timed_out,
        }
        if track:
            result["files"] = collect_tracked(root, track)
        return result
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
        self.wfile.write(data)

    def _error(self, err):
        self._send(err.status, {"error": err.message, "code": err.code})

    def _path(self):
        return self.path.split("?", 1)[0].rstrip("/") or "/"

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            raise ApiError(411, "LENGTH_REQUIRED", "Content-Length header is required")
        try:
            n = int(length)
        except ValueError:
            raise ApiError(400, "INVALID_CONTENT_LENGTH", "invalid Content-Length")
        if n < 0:
            raise ApiError(400, "INVALID_CONTENT_LENGTH", "invalid Content-Length")
        if n > MAX_BODY_BYTES:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "request body too large")
        raw = self.rfile.read(n)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "INVALID_JSON", "request body is not valid JSON")

    def _dispatch(self, method):
        try:
            path = self._path()
            if path == "/v1/execute":
                if method != "POST":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "use POST for /v1/execute")
                body = self._read_body()
                args = validate(body)
                result = run(*args)
                STATS.record(result["duration"])
                self._send(201, result)
            elif path == "/v1/stats/execution":
                if method != "GET":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "use GET for /v1/stats/execution")
                self._send(200, STATS.snapshot())
            else:
                raise ApiError(404, "NOT_FOUND", f"no route for {path}")
        except ApiError as e:
            self._error(e)
        except Exception as e:  # pragma: no cover - unexpected failure
            try:
                self._error(ApiError(500, "INTERNAL_ERROR", f"internal error: {e}"))
            except Exception:
                pass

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
    parser = argparse.ArgumentParser(description="Local runner execution server")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--address", default="0.0.0.0")
    args = parser.parse_args(argv)

    server = ThreadingHTTPServer((args.address, args.port), Handler)
    server.daemon_threads = True

    def _shutdown(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
