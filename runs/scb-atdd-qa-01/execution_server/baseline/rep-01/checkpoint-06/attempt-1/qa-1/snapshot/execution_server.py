#!/usr/bin/env python3
"""Tiny local runner HTTP API.

Endpoints:
  POST /v1/execute
  GET  /v1/stats/execution
"""
import argparse
import bz2
import copy
import hashlib
import csv
import glob
import gzip
import io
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


def _dur_stats(d):
    if not d:
        return {"average": None, "median": None, "max": None, "min": None, "stddev": None}
    return {
        "average": round(sum(d) / len(d), 3),
        "median": round(statistics.median(d), 3),
        "max": round(max(d), 3),
        "min": round(min(d), 3),
        "stddev": round(statistics.pstdev(d), 3) if len(d) > 1 else 0.0,
    }


class Stats:
    def __init__(self):
        self._lock = threading.Lock()
        self._durations = []
        self._cmd_durations = []
        self._cmd_total = 0
        self._hits = 0
        self._misses = 0

    def record_hit(self):
        with self._lock:
            self._hits += 1

    def record_miss(self):
        with self._lock:
            self._misses += 1

    def record(self, duration, cmd_durations=None, cmd_total=None):
        if cmd_durations is None:
            cmd_durations = [duration]
        if cmd_total is None:
            cmd_total = len(cmd_durations)
        with self._lock:
            self._durations.append(duration)
            self._cmd_durations.extend(cmd_durations)
            self._cmd_total += cmd_total

    def snapshot(self):
        with self._lock:
            d = list(self._durations)
            cd = list(self._cmd_durations)
            total = self._cmd_total
            hits, misses = self._hits, self._misses
        n = len(d)
        lookups = hits + misses
        if lookups:
            cache = {"hits": hits, "misses": misses,
                     "hit_rate": round(hits / lookups, 3)}
        else:
            cache = {"hits": None, "misses": None, "hit_rate": None}
        return {
            "ran": n,
            "commands": {
                "total": total,
                "ran": len(cd),
                "average": round(total / n, 3) if n else None,
                "average_ran": round(len(cd) / n, 3) if n else None,
                "duration": _dur_stats(cd),
            },
            "duration": _dur_stats(d),
            "cache": cache,
        }


STATS = Stats()


class ResultCache:
    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}

    def get(self, key):
        with self._lock:
            entry = self._data.get(key)
            return copy.deepcopy(entry) if entry is not None else None

    def put(self, key, result):
        with self._lock:
            self._data[key] = copy.deepcopy(result)


CACHE = ResultCache()


# ------------------------------------------------------------- environments

CONCURRENCY_MODES = ("fork", "base", "never")
ENV_NAME_RE = __import__("re").compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def dir_digest(root):
    """Content digest of a directory tree (paths, file contents, symlinks)."""
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        rel_dir = os.path.relpath(dirpath, root)
        h.update(b"D\0" + rel_dir.encode("utf-8", "surrogateescape") + b"\0")
        for fn in sorted(filenames + [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]):
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).encode("utf-8", "surrogateescape")
            if os.path.islink(full):
                h.update(b"L\0" + rel + b"\0" + os.readlink(full).encode("utf-8", "surrogateescape") + b"\0")
                continue
            h.update(b"F\0" + rel + b"\0")
            try:
                with open(full, "rb") as fh:
                    for chunk in iter(lambda: fh.read(65536), b""):
                        h.update(chunk)
            except OSError:
                h.update(b"?")
            h.update(b"\0")
    return h.hexdigest()


class Environment:
    def __init__(self, name, mode, base_dir, current_dir):
        self.name = name
        self.mode = mode
        self.base_dir = base_dir
        self.current_dir = current_dir
        self.active = 0          # number of exclusive holders (0 or 1)
        self.base_digest = dir_digest(base_dir)
        self.current_digest = self.base_digest
        self.lock = threading.Lock()


class EnvironmentStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._envs = {}
        self._root = tempfile.mkdtemp(prefix="runner-envs-")

    def _new_dir(self):
        return tempfile.mkdtemp(prefix="snap-", dir=self._root)

    def create(self, name, mode, files):
        with self._lock:
            if name in self._envs:
                raise ApiError(404, "ENVIRONMENT_EXISTS", "Environment already exists")
            base = self._new_dir()
            try:
                _write_files(base, files)
                current = self._new_dir()
                shutil.copytree(base, current, symlinks=True, dirs_exist_ok=True)
            except BaseException:
                shutil.rmtree(base, ignore_errors=True)
                raise
            self._envs[name] = Environment(name, mode, base, current)

    def get(self, name):
        with self._lock:
            env = self._envs.get(name)
        if env is None:
            raise ApiError(404, "ENVIRONMENT_NOT_FOUND", "Environment not found")
        return env

    def acquire(self, env):
        """Return (seed_dir_copy, snapshot_source, exclusive)."""
        with env.lock:
            if env.mode == "base":
                src, source, exclusive = env.base_dir, "base", False
            elif env.active:
                if env.mode == "never":
                    raise ApiError(423, "ENVIRONMENT_LOCKED", "Environment is in use")
                src, source, exclusive = env.current_dir, "current", False
            else:
                env.active += 1
                src, source, exclusive = env.current_dir, "exclusive", True
            seed = tempfile.mkdtemp(prefix="seed-", dir=self._root)
            try:
                shutil.copytree(src, seed, symlinks=True, dirs_exist_ok=True)
            except BaseException:
                shutil.rmtree(seed, ignore_errors=True)
                if exclusive:
                    env.active -= 1
                raise
        return seed, source, exclusive

    def release(self, env, exclusive):
        if exclusive:
            with env.lock:
                env.active -= 1

    def commit(self, env, workdir):
        new = self._new_dir()
        shutil.copytree(workdir, new, symlinks=True, dirs_exist_ok=True)
        digest = dir_digest(new)
        with env.lock:
            old, env.current_dir = env.current_dir, new
            env.current_digest = digest
        shutil.rmtree(old, ignore_errors=True)


ENVIRONMENTS = EnvironmentStore()


def validate_environment_create(body):
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_REQUEST", "request body must be a JSON object")
    name = body.get("name")
    if name is None:
        raise ApiError(400, "INVALID_ENVIRONMENT", "field 'name' is required")
    if not isinstance(name, str) or not ENV_NAME_RE.match(name):
        raise ApiError(400, "INVALID_ENVIRONMENT", "invalid environment name")
    mode = body.get("concurrency_mode")
    if mode is None:
        mode = "never"
    if not isinstance(mode, str) or mode not in CONCURRENCY_MODES:
        raise ApiError(400, "INVALID_ENVIRONMENT",
                       "field 'concurrency_mode' must be one of: fork, base, never")
    files = body.get("files")
    if files is None:
        files = {}
    if not isinstance(files, dict):
        raise ApiError(400, "INVALID_FILES", "field 'files' must be an object")
    encoded = {}
    for k, v in files.items():
        _check_path(k)
        encoded[k] = encode_file(k, v)
    return name, mode, encoded


def cache_key(command, env, files, stdin, timeout, track, continue_on_error):
    def fdigest(v):
        if isinstance(v, bytes):
            return "b:" + hashlib.sha256(v).hexdigest()
        return "s:" + hashlib.sha256(v.encode("utf-8", "surrogatepass")).hexdigest()

    payload = {
        "command": command,
        "env": sorted(env.items()),
        "files": sorted((k, fdigest(v)) for k, v in files.items()),
        "stdin": stdin,
        "timeout": float(timeout),
        "track": list(track),
        "continue_on_error": bool(continue_on_error) if isinstance(command, list) else False,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- validation

def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_request(body):
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_REQUEST", "request body must be a JSON object")

    if "command" not in body or body["command"] is None:
        raise ApiError(400, "MISSING_COMMAND", "field 'command' is required")
    command = body["command"]
    if isinstance(command, str):
        if not command.strip():
            raise ApiError(400, "INVALID_COMMAND", "field 'command' must be a non-empty string")
    elif isinstance(command, list):
        if not command:
            raise ApiError(400, "INVALID_COMMAND", "field 'command' must be a non-empty array")
        for i, item in enumerate(command):
            if not isinstance(item, dict):
                raise ApiError(400, "INVALID_COMMAND", "command[%d] must be an object" % i)
            if "cmd" not in item or item["cmd"] is None:
                raise ApiError(400, "MISSING_COMMAND", "command[%d].cmd is required" % i)
            if not isinstance(item["cmd"], str) or not item["cmd"].strip():
                raise ApiError(400, "INVALID_COMMAND", "command[%d].cmd must be a non-empty string" % i)
            t = item.get("timeout")
            if t is not None and (not _is_number(t) or not math.isfinite(t) or t <= 0):
                raise ApiError(400, "INVALID_TIMEOUT", "command[%d].timeout must be a positive number of seconds" % i)
            r = item.get("required")
            if r is not None and not isinstance(r, bool):
                raise ApiError(400, "INVALID_COMMAND", "command[%d].required must be a boolean" % i)
    else:
        raise ApiError(400, "INVALID_COMMAND", "field 'command' must be a string or an array of command objects")

    continue_on_error = body.get("continue_on_error")
    if continue_on_error is None:
        continue_on_error = False
    if not isinstance(continue_on_error, bool):
        raise ApiError(400, "INVALID_CONTINUE_ON_ERROR", "field 'continue_on_error' must be a boolean")

    env = body.get("env", {})
    if not isinstance(env, dict):
        raise ApiError(400, "INVALID_ENV", "field 'env' must be an object of strings")
    for k, v in env.items():
        if not isinstance(k, str) or not k or "=" in k or "\x00" in k:
            raise ApiError(400, "INVALID_ENV", "invalid environment variable name: %r" % k)
        if not isinstance(v, str) or "\x00" in v:
            raise ApiError(400, "INVALID_ENV", "environment variable %r must be a string" % k)

    files = body.get("files", {})
    if not isinstance(files, dict):
        raise ApiError(400, "INVALID_FILES", "field 'files' must be an object of strings")
    encoded = {}
    for k, v in files.items():
        _check_path(k)
        encoded[k] = encode_file(k, v)
    files = encoded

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

    track = body.get("track")
    if track is None:
        track = []
    if not isinstance(track, list):
        raise ApiError(400, "INVALID_TRACK", "field 'track' must be an array of glob strings")
    for pattern in track:
        _check_track_pattern(pattern)

    force = body.get("force")
    if force is None:
        force = False
    if not isinstance(force, bool):
        raise ApiError(400, "INVALID_FORCE", "field 'force' must be a boolean")

    if isinstance(command, list):
        command = [
            {
                "cmd": item["cmd"],
                "timeout": float(item["timeout"]) if item.get("timeout") is not None else float(timeout),
                "required": bool(item.get("required") or False),
            }
            for item in command
        ]
    return command, env, files, stdin, float(timeout), track, continue_on_error, force


def _check_track_pattern(pattern):
    if not isinstance(pattern, str):
        raise ApiError(400, "INVALID_TRACK", "track patterns must be strings")
    if not pattern.strip() or "\x00" in pattern:
        raise ApiError(400, "INVALID_TRACK", "invalid track pattern: %r" % (pattern,))
    if pattern.startswith("/") or pattern.startswith("\\") or pattern.startswith("~"):
        raise ApiError(400, "INVALID_TRACK", "track pattern must be relative: %r" % pattern)
    parts = pattern.replace("\\", "/").split("/")
    if any(p == ".." for p in parts):
        raise ApiError(400, "INVALID_TRACK", "track pattern must not escape working directory: %r" % pattern)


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


# ------------------------------------------------------- structured files

COMPRESSIONS = (".gz", ".bz2")
TABULAR = (".jsonl", ".ndjson", ".csv", ".tsv")


def _split_ext(path):
    """Return (base_ext, compression) for a file path."""
    name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    parts = name.split(".")
    exts = ["." + p for p in parts[1:]] if len(parts) > 1 else []
    compression = None
    if exts and exts[-1] in COMPRESSIONS:
        compression = exts.pop()
        if exts and exts[-1] in COMPRESSIONS:
            raise ApiError(400, "INVALID_FILES",
                           "multiple compression extensions not allowed: %r" % path)
    base = exts[-1] if exts else None
    return base, compression


def _to_rows(path, value):
    """Normalize a dict-of-columns or list-of-rows into (columns, rows)."""
    if isinstance(value, dict):
        columns = sorted(value.keys())
        cols = {}
        for c in columns:
            v = value[c]
            if not isinstance(v, list):
                raise ApiError(400, "INVALID_FILES",
                               "column %r of file %r must be an array" % (c, path))
            cols[c] = v
        n = max((len(v) for v in cols.values()), default=0)
        rows = []
        for i in range(n):
            row = {}
            for c in columns:
                if i < len(cols[c]):
                    row[c] = cols[c][i]
            rows.append(row)
        return columns, rows
    if isinstance(value, list):
        keys = set()
        for row in value:
            if not isinstance(row, dict):
                raise ApiError(400, "INVALID_FILES",
                               "rows of file %r must be objects" % path)
            keys.update(row.keys())
        return sorted(keys), list(value)
    raise ApiError(400, "INVALID_FILES",
                   "content of file %r must be an array of rows or an object of columns" % path)


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return json.dumps(v)
    return json.dumps(v)


def _encode_text(path, base, value):
    if isinstance(value, str):
        if value == "" and base in (".csv", ".tsv"):
            return "\n"
        return value
    if base == ".json":
        return json.dumps(value) + "\n"
    if base in (".yaml", ".yml"):
        import yaml
        return yaml.safe_dump(value, sort_keys=False, allow_unicode=True,
                              default_flow_style=False)
    if base in (".jsonl", ".ndjson"):
        if isinstance(value, dict):
            _, rows = _to_rows(path, value)
        elif isinstance(value, list):
            rows = value
        else:
            raise ApiError(400, "INVALID_FILES",
                           "content of file %r must be an array of rows or an object of columns" % path)
        return "".join(json.dumps(r) + "\n" for r in rows)
    if base in (".csv", ".tsv"):
        columns, rows = _to_rows(path, value)
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter="," if base == ".csv" else "\t",
                            lineterminator="\n")
        writer.writerow(columns)
        for row in rows:
            writer.writerow([_cell(row.get(c)) for c in columns])
        return buf.getvalue()
    raise ApiError(400, "INVALID_FILES", "content of file %r must be a string" % path)


def encode_file(path, value):
    """Return str (text) or bytes (compressed) content for a file entry."""
    base, compression = _split_ext(path)
    text = _encode_text(path, base, value)
    if compression is None:
        return text
    data = text.encode("utf-8")
    if compression == ".gz":
        return gzip.compress(data, mtime=0)
    return bz2.compress(data)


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
            if isinstance(content, bytes):
                with open(target, "wb") as fh:
                    fh.write(content)
            else:
                with open(target, "w", encoding="utf-8", newline="") as fh:
                    fh.write(content)
        except OSError as exc:
            raise ApiError(400, "INVALID_FILES", "could not write file %r: %s" % (rel, exc))


def _collect_tracked(workdir, patterns):
    root = os.path.realpath(workdir)
    base = glob.escape(root)
    found = {}
    for pattern in patterns:
        try:
            matches = glob.glob(os.path.join(base, pattern), recursive=True)
        except (OSError, ValueError, RecursionError):
            continue
        for match in matches:
            real = os.path.realpath(match)
            if not real.startswith(root + os.sep):
                continue
            if not os.path.isfile(real):
                continue
            rel = os.path.relpath(os.path.normpath(match), root).replace(os.sep, "/")
            if rel.startswith("../") or rel in found:
                continue
            try:
                with open(real, "rb") as fh:
                    data = fh.read()
            except OSError:
                continue
            found[rel] = data.decode("utf-8", errors="replace")
    return {k: found[k] for k in sorted(found)}


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def _exec_one(workdir, child_env, command, stdin, timeout):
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
        "stdout": (out or b"").decode("utf-8", errors="replace"),
        "stderr": (err or b"").decode("utf-8", errors="replace"),
        "exit_code": exit_code,
        "duration": round(duration, 3),
        "timed_out": timed_out,
    }, duration


def _prepare(files, env, seed=None):
    workdir = tempfile.mkdtemp(prefix="runner-")
    try:
        if seed is not None:
            shutil.copytree(seed, workdir, symlinks=True, dirs_exist_ok=True)
        _write_files(workdir, files)
    except BaseException:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
    child_env = dict(os.environ)
    child_env.update(env)
    child_env["PWD"] = workdir
    return workdir, child_env


def run_command(command, env, files, stdin, timeout, track=None, seed=None, on_done=None):
    workdir, child_env = _prepare(files, env, seed)
    try:
        res, duration = _exec_one(workdir, child_env, command, stdin, timeout)
        result = {"id": str(uuid.uuid4())}
        result.update(res)
        result["files"] = _collect_tracked(workdir, track) if track else {}
        if on_done is not None:
            result["environment"] = on_done(workdir)
        return result, duration
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def run_chain(commands, env, files, stdin, track=None, continue_on_error=False,
              seed=None, on_done=None):
    """Run a chain of commands in one working directory.

    Returns (result, total_duration, per_command_durations)."""
    workdir, child_env = _prepare(files, env, seed)
    try:
        results = []
        durations = []
        failed = False
        first_nonzero = 0
        any_timeout = False
        first = True
        for item in commands:
            if failed and not continue_on_error and not item["required"]:
                continue
            res, duration = _exec_one(workdir, child_env, item["cmd"],
                                      stdin if first else "", item["timeout"])
            first = False
            entry = {"cmd": item["cmd"]}
            entry.update(res)
            if item["required"]:
                entry["required"] = True
            results.append(entry)
            durations.append(duration)
            if res["timed_out"]:
                any_timeout = True
            if res["exit_code"] != 0:
                failed = True
                if first_nonzero == 0:
                    first_nonzero = res["exit_code"]
        total = sum(durations)
        result = {
            "id": str(uuid.uuid4()),
            "commands": results,
            "exit_code": first_nonzero,
            "duration": round(sum(e["duration"] for e in results), 3),
            "timed_out": any_timeout,
            "files": _collect_tracked(workdir, track) if track else {},
        }
        if on_done is not None:
            result["environment"] = on_done(workdir)
        return result, total, durations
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
            elif path == "/v1/environment":
                if method != "POST":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method %s not allowed" % method)
                self._handle_create_environment()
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

    def _handle_create_environment(self):
        raw = self._read_body()
        if not raw.strip():
            raise ApiError(400, "INVALID_JSON", "request body is required")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "INVALID_JSON", "request body is not valid JSON")
        name, mode, files = validate_environment_create(body)
        try:
            ENVIRONMENTS.create(name, mode, files)
        except ApiError:
            raise
        except OSError as exc:
            raise ApiError(500, "ENVIRONMENT_CREATE_FAILED", "failed to create environment: %s" % exc)
        written = {}
        for k, v in files.items():
            n = len(v) if isinstance(v, bytes) else len(v.encode("utf-8", "surrogatepass"))
            written[k] = {"written_bytes": n}
        self._send_json(201, {"name": name, "concurrency_mode": mode, "files": written})

    def _handle_execute(self):
        raw = self._read_body()
        if not raw.strip():
            raise ApiError(400, "INVALID_JSON", "request body is required")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "INVALID_JSON", "request body is not valid JSON")
        command, env, files, stdin, timeout, track, continue_on_error, force = validate_request(body)
        env_name = body.get("environment")
        if env_name is None or env_name == "":
            raise ApiError(400, "MISSING_ENVIRONMENT", "Missing required field: environment")
        if not isinstance(env_name, str) or not env_name.strip():
            raise ApiError(400, "INVALID_ENVIRONMENT", "field 'environment' must be a non-empty string")
        environment = ENVIRONMENTS.get(env_name)
        # Results are cacheable per environment snapshot content: the key
        # includes a digest of the snapshot the execution would start from.
        with environment.lock:
            if environment.mode == "base":
                digest, hit_source = environment.base_digest, "base"
            else:
                if environment.active and environment.mode == "never":
                    raise ApiError(423, "ENVIRONMENT_LOCKED", "Environment is in use")
                digest = environment.current_digest
                hit_source = "current" if environment.active else "exclusive"
        key = cache_key(command, env, files, stdin, timeout, track, continue_on_error)
        key = hashlib.sha256(("env:%s:%s:%s" % (env_name, digest, key)).encode("utf-8")).hexdigest()
        if not force:
            cached = CACHE.get(key)
            if cached is not None:
                if isinstance(cached.get("environment"), dict):
                    cached["environment"]["snapshot_source"] = hit_source
                STATS.record_hit()
                cached["id"] = str(uuid.uuid4())
                cached["cached"] = True
                self._send_json(201, cached)
                return
        seed, source, exclusive = ENVIRONMENTS.acquire(environment)

        def on_done(workdir):
            committed = environment.mode != "base"
            if committed:
                ENVIRONMENTS.commit(environment, workdir)
            return {"name": env_name, "snapshot_source": source, "committed": committed}

        try:
            if isinstance(command, list):
                result, duration, cmd_durations = run_chain(
                    command, env, files, stdin, track, continue_on_error,
                    seed=seed, on_done=on_done)
                STATS.record(duration, cmd_durations, len(command))
            else:
                result, duration = run_command(command, env, files, stdin, timeout, track,
                                               seed=seed, on_done=on_done)
                STATS.record(duration)
        except ApiError:
            raise
        except OSError as exc:
            raise ApiError(500, "EXECUTION_FAILED", "failed to execute command: %s" % exc)
        finally:
            ENVIRONMENTS.release(environment, exclusive)
            shutil.rmtree(seed, ignore_errors=True)
        STATS.record_miss()
        CACHE.put(key, result)
        result["cached"] = False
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
