#!/usr/bin/env python3
"""Tiny local runner HTTP API.

Endpoints:
  POST /v1/execute          run a shell command in a fresh temp working directory
  GET  /v1/stats/execution  in-memory rollup stats of all successful runs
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
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_TIMEOUT = 10


class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _bad(message, code="INVALID_INPUT"):
    return ApiError(400, code, message)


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
            ds = list(self._durations)
        if not ds:
            keys = ("average", "median", "max", "min", "stddev")
            return {"ran": 0, "duration": {k: None for k in keys}}
        return {
            "ran": len(ds),
            "duration": {
                "average": round(statistics.fmean(ds), 3),
                "median": round(statistics.median(ds), 3),
                "max": round(max(ds), 3),
                "min": round(min(ds), 3),
                "stddev": round(statistics.pstdev(ds), 3),
            },
        }


STATS = Stats()


# ---------------------------------------------------------------- validation


def validate(payload):
    if not isinstance(payload, dict):
        raise _bad("request body must be a JSON object", "INVALID_BODY")

    command = payload.get("command")
    if "command" not in payload or command is None:
        raise _bad("'command' is required", "MISSING_FIELD")
    if not isinstance(command, str) or not command.strip():
        raise _bad("'command' must be a non-empty string")

    env = payload.get("env", {})
    if env is None:
        env = {}
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        raise _bad("'env' must be an object of string to string")

    files = payload.get("files", {})
    if files is None:
        files = {}
    if not isinstance(files, dict) or not all(isinstance(k, str) for k in files):
        raise _bad("'files' must be an object mapping file names to contents")
    for name in files:
        if not name or "\x00" in name:
            raise _bad(f"invalid file name: {name!r}")
        norm = os.path.normpath(name)
        if os.path.isabs(name) or norm == ".." or norm.startswith(".." + os.sep) or norm == ".":
            raise _bad(f"file path must be relative to the working directory: {name!r}")
    files = {name: encode_file(name, value) for name, value in files.items()}

    stdin = payload.get("stdin", "")
    if stdin is None:
        stdin = ""
    if isinstance(stdin, list):
        if not all(isinstance(s, str) for s in stdin):
            raise _bad("'stdin' array must contain only strings")
        stdin = "".join(s + "\n" for s in stdin)
    elif not isinstance(stdin, str):
        raise _bad("'stdin' must be a string or an array of strings")

    timeout = payload.get("timeout", DEFAULT_TIMEOUT)
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise _bad("'timeout' must be a positive number of seconds")

    track = payload.get("track")
    if track is None:
        track = []
    if not isinstance(track, list):
        raise _bad("'track' must be an array of glob strings")
    for pattern in track:
        if not isinstance(pattern, str):
            raise _bad("'track' entries must be strings")
        if not pattern or "\x00" in pattern:
            raise _bad(f"invalid track pattern: {pattern!r}")
        if pattern.startswith("/") or os.path.isabs(pattern):
            raise _bad(f"track pattern must be relative: {pattern!r}")
        norm = os.path.normpath(pattern)
        if norm == ".." or norm.startswith("../") or "/../" in "/" + norm + "/":
            raise _bad(f"track pattern escapes the working directory: {pattern!r}")

    return command, env, files, stdin, float(timeout), track


# ---------------------------------------------------------------- file encoding

COMPRESSIONS = {".gz": "gzip", ".bz2": "bz2"}


def _split_ext(name):
    """Return (base_ext, compression) for a file name; raise on stacked compression."""
    base = os.path.basename(name)
    root, ext = os.path.splitext(base)
    ext = ext.lower()
    compression = None
    if ext in COMPRESSIONS:
        compression = COMPRESSIONS[ext]
        root, ext = os.path.splitext(root)
        ext = ext.lower()
        if ext in COMPRESSIONS:
            raise _bad(f"multiple compression extensions are not supported: {name!r}")
    return ext, compression


def _yaml_scalar(v):
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, (int, float)):
        if isinstance(v, float) and not math.isfinite(v):
            return ".nan" if v != v else (".inf" if v > 0 else "-.inf")
        return json.dumps(v)
    s = str(v)
    plain_ok = (
        s
        and s == s.strip()
        and s[0] not in "-?:,[]{}#&*!|>'\"%@`"
        and ": " not in s
        and " #" not in s
        and not s.endswith(":")
        and all(c.isprintable() for c in s)
        and s.lower() not in ("null", "~", "true", "false", "yes", "no", "on", "off", "y", "n")
    )
    if plain_ok:
        try:
            float(s)
            plain_ok = False
        except ValueError:
            pass
    return s if plain_ok else json.dumps(s, ensure_ascii=False)


def _yaml_lines(v, indent):
    pad = "  " * indent
    if isinstance(v, dict):
        if not v:
            return [pad + "{}"]
        out = []
        for k, item in v.items():
            key = _yaml_scalar(k)
            if isinstance(item, (dict, list)) and item:
                out.append(f"{pad}{key}:")
                out.extend(_yaml_lines(item, indent + 1))
            else:
                out.append(f"{pad}{key}: {_yaml_inline(item)}")
        return out
    if isinstance(v, list):
        if not v:
            return [pad + "[]"]
        out = []
        for item in v:
            if isinstance(item, (dict, list)) and item:
                sub = _yaml_lines(item, indent + 1)
                out.append(f"{pad}- " + sub[0].lstrip())
                out.extend(sub[1:])
            else:
                out.append(f"{pad}- {_yaml_inline(item)}")
        return out
    return [pad + _yaml_scalar(v)]


def _yaml_inline(v):
    if isinstance(v, dict) and not v:
        return "{}"
    if isinstance(v, list) and not v:
        return "[]"
    return _yaml_scalar(v)


def to_yaml(value):
    return "\n".join(_yaml_lines(value, 0)) + "\n"


def _cell(v):
    if v is None:
        return ""
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return str(v)


def to_table(name, value, delimiter):
    import csv
    import io

    if value == "":
        header, rows = [], []
    elif isinstance(value, dict):
        if not all(isinstance(col, list) for col in value.values()):
            raise _bad(f"{name!r}: dict-of-columns values must be arrays")
        header = sorted(value)
        length = max((len(c) for c in value.values()), default=0)
        rows = [
            [value[h][i] if i < len(value[h]) else None for h in header]
            for i in range(length)
        ]
    elif isinstance(value, list):
        if not all(isinstance(r, dict) for r in value):
            raise _bad(f"{name!r}: list-of-rows entries must be objects")
        header = sorted({k for r in value for k in r})
        rows = [[r.get(h) for h in header] for r in value]
    else:
        raise _bad(f"{name!r}: table content must be a dict of columns or a list of rows")
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow([_cell(c) for c in row])
    return buf.getvalue()


def encode_file(name, value):
    """Serialize a `files` entry to the bytes written on disk."""
    ext, compression = _split_ext(name)
    if ext in (".csv", ".tsv") and (value == "" or not isinstance(value, str)):
        text = to_table(name, value, "," if ext == ".csv" else "\t")
    elif isinstance(value, str):
        text = value
    elif ext == ".json":
        text = json.dumps(value, ensure_ascii=False) + "\n"
    elif ext in (".yaml", ".yml"):
        text = to_yaml(value)
    elif ext in (".jsonl", ".ndjson"):
        if not isinstance(value, list):
            raise _bad(f"{name!r}: JSON Lines content must be an array")
        text = "".join(json.dumps(v, ensure_ascii=False) + "\n" for v in value)
    else:
        raise _bad(f"{name!r}: content for this file type must be a string")
    data = text.encode("utf-8")
    if compression == "gzip":
        import gzip

        data = gzip.compress(data, mtime=0)
    elif compression == "bz2":
        import bz2

        data = bz2.compress(data)
    return data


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
    root = os.path.realpath(workdir)
    found = {}
    for pattern in patterns:
        prefix = glob.escape(root) + os.sep
        for match in sorted(glob.glob(prefix + pattern, recursive=True)):
            rel = os.path.relpath(match, root)
            full = os.path.realpath(match)
            if full != root and not full.startswith(root + os.sep):
                continue  # e.g. symlink pointing outside the workdir
            if not os.path.isfile(full):
                continue
            key = rel.replace(os.sep, "/")
            if key in found:
                continue
            try:
                with open(full, "rb") as f:
                    data = f.read()
            except OSError:
                continue
            found[key] = data.decode("utf-8", errors="replace")
    return found


def run(command, env, files, stdin, timeout, track=()):
    workdir = tempfile.mkdtemp(prefix="run-")
    try:
        for name, content in files.items():
            path = os.path.join(workdir, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(content)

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
                # Grandchildren may hold pipes open; give up on further output.
                out, err = b"", b""
                proc.wait()
        duration = time.monotonic() - start
        if not timed_out:
            # Clean up any lingering background processes from the run.
            _kill_group(proc)

        result = {
            "id": str(uuid.uuid4()),
            "stdout": (out or b"").decode("utf-8", errors="replace"),
            "stderr": (err or b"").decode("utf-8", errors="replace"),
            "exit_code": -1 if timed_out else proc.returncode,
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
    server_version = "LocalRunner/1.0"

    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, status, obj):
        data = json.dumps(obj).encode("utf-8")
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
            raise _bad("invalid Content-Length", "INVALID_BODY")
        if n < 0:
            raise _bad("invalid Content-Length", "INVALID_BODY")
        return self.rfile.read(n) if n else b""

    def _path(self):
        return self.path.split("?", 1)[0].rstrip("/") or "/"

    def _dispatch(self, method):
        try:
            path = self._path()
            if path == "/v1/execute":
                if method != "POST":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                raw = self._read_body()
                if not raw.strip():
                    raise _bad("request body is empty", "INVALID_BODY")
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    raise _bad("request body is not valid JSON", "INVALID_JSON")
                args = validate(payload)
                result, duration = run(*args)
                STATS.record(duration)
                self._send(201, result)
            elif path == "/v1/stats/execution":
                if method != "GET":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                self._send(200, STATS.snapshot())
            else:
                # Drain any body to keep the connection sane.
                try:
                    self._read_body()
                except ApiError:
                    pass
                raise ApiError(404, "NOT_FOUND", f"route not found: {method} {path}")
        except ApiError as e:
            self._error(e)
        except Exception as e:  # pragma: no cover
            self._error(ApiError(500, "INTERNAL_ERROR", f"internal error: {e}"))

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
    parser = argparse.ArgumentParser(description="Local runner execution API")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--address", default="0.0.0.0")
    args = parser.parse_args(argv)

    httpd = ThreadingHTTPServer((args.address, args.port), Handler)
    httpd.daemon_threads = True

    def _term(*_):
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _term)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
