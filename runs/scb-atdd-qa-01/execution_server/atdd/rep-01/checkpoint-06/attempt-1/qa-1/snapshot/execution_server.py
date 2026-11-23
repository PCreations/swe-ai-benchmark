"""Tiny local runner HTTP API.

Endpoints:
  POST /v1/execute          run a shell command in a throwaway working directory
  GET  /v1/stats/execution  in-memory rollup stats of all runs since start
"""

import argparse
import bz2
import copy
import csv
import fnmatch
import gzip
import hashlib
import io
import itertools
import json
import math
import os
import re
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


def _summary(values):
    if not values:
        return {k: None for k in ("average", "median", "max", "min", "stddev")}
    return {
        "average": round(statistics.fmean(values), 3),
        "median": round(statistics.median(values), 3),
        "max": round(max(values), 3),
        "min": round(min(values), 3),
        "stddev": round(statistics.pstdev(values), 3),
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

    def record(self, duration, total_commands=1, command_durations=None):
        if command_durations is None:
            command_durations = [duration]
        with self._lock:
            self._durations.append(duration)
            self._cmd_total += total_commands
            self._cmd_durations.extend(command_durations)

    def snapshot(self):
        with self._lock:
            values = list(self._durations)
            cmd_values = list(self._cmd_durations)
            cmd_total = self._cmd_total
            hits, misses = self._hits, self._misses
        runs = len(values)
        lookups = hits + misses
        if lookups:
            cache = {"hits": hits, "misses": misses, "hit_rate": round(hits / lookups, 3)}
        else:
            cache = {"hits": None, "misses": None, "hit_rate": None}
        return {
            "ran": runs,
            "commands": {
                "total": cmd_total,
                "ran": len(cmd_values),
                "average": round(cmd_total / runs, 3) if runs else None,
                "average_ran": round(len(cmd_values) / runs, 3) if runs else None,
                "duration": _summary(cmd_values),
            },
            "duration": _summary(values),
            "cache": cache,
        }


STATS = Stats()


class ResultCache:
    """In-memory map from a canonical request key to its last real result."""

    def __init__(self):
        self._lock = threading.Lock()
        self._entries = {}

    def get(self, key):
        with self._lock:
            entry = self._entries.get(key)
        return copy.deepcopy(entry) if entry is not None else None

    def put(self, key, result):
        stored = copy.deepcopy(result)
        stored.pop("id", None)
        stored.pop("cached", None)
        with self._lock:
            self._entries[key] = stored


CACHE = ResultCache()


def cache_key(command, env, files, stdin, timeout, track, continue_on_error, environment=None):
    """Canonical, order-insensitive (for maps) key of the normalized request."""
    payload = {
        "environment": environment,
        "command": command,
        "env": sorted(env.items()),
        "files": sorted(
            (path, hashlib.sha256(content).hexdigest()) for path, content in files.items()
        ),
        "stdin": stdin,
        "timeout": timeout,
        "track": list(track),
        "continue_on_error": continue_on_error,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- validation


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _validate_timeout(value, field):
    if not _is_number(value) or not math.isfinite(value) or value <= 0:
        raise ApiError(400, "INVALID_FIELD", f"'{field}' must be a number greater than 0")
    return float(value)


def _validate_chain(items):
    if not items:
        raise ApiError(400, "INVALID_FIELD", "'command' array must not be empty")
    chain = []
    for i, item in enumerate(items):
        where = f"command[{i}]"
        if not isinstance(item, dict):
            raise ApiError(400, "INVALID_FIELD", f"'{where}' must be an object")
        if "cmd" not in item:
            raise ApiError(400, "MISSING_FIELD", f"'{where}.cmd' is required")
        cmd = item["cmd"]
        if not isinstance(cmd, str) or not cmd.strip():
            raise ApiError(400, "INVALID_FIELD", f"'{where}.cmd' must be a non-empty string")
        timeout = item.get("timeout")
        if timeout is not None:
            timeout = _validate_timeout(timeout, f"{where}.timeout")
        required = item.get("required", False)
        if required is None:
            required = False
        if not isinstance(required, bool):
            raise ApiError(400, "INVALID_FIELD", f"'{where}.required' must be a boolean")
        chain.append({"cmd": cmd, "timeout": timeout, "required": required})
    return chain


def validate_files(files):
    if not isinstance(files, dict):
        raise ApiError(400, "INVALID_FIELD", "'files' must be an object")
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
    return {path: encode_file(path, value) for path, value in files.items()}


def validate_environment_field(body):
    if "environment" not in body:
        raise ApiError(400, "MISSING_ENVIRONMENT", "Missing required field: environment")
    name = body["environment"]
    if not isinstance(name, str) or not name.strip():
        raise ApiError(
            400, "INVALID_ENVIRONMENT", "'environment' must be a non-empty string"
        )
    return name


def validate_request(body):
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_REQUEST", "request body must be a JSON object")
    environment = validate_environment_field(body)
    return _validate_request(body, environment)


def _validate_request(body, environment):
    if "command" not in body:
        raise ApiError(400, "MISSING_FIELD", "'command' is required")
    command = body["command"]
    if isinstance(command, str):
        if not command.strip():
            raise ApiError(400, "INVALID_FIELD", "'command' must be a non-empty string")
    elif isinstance(command, list):
        command = _validate_chain(command)
    else:
        raise ApiError(
            400, "INVALID_FIELD", "'command' must be a string or an array of command objects"
        )

    continue_on_error = body.get("continue_on_error", False)
    if continue_on_error is None:
        continue_on_error = False
    if not isinstance(continue_on_error, bool):
        raise ApiError(400, "INVALID_FIELD", "'continue_on_error' must be a boolean")

    env = body.get("env", {})
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        raise ApiError(400, "INVALID_FIELD", "'env' must be an object of string to string")
    for k, v in env.items():
        if not k or "=" in k or "\x00" in k or "\x00" in v:
            raise ApiError(400, "INVALID_FIELD", f"invalid environment variable {k!r}")

    files = validate_files(body.get("files", {}))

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

    force = body.get("force", False)
    if not isinstance(force, bool):
        raise ApiError(400, "INVALID_FIELD", "'force' must be a boolean")

    timeout = float(timeout)
    key = cache_key(command, env, files, stdin, timeout, track, continue_on_error, environment)
    return (command, env, files, stdin, timeout, patterns, continue_on_error, force, key,
            environment)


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


# ---------------------------------------------------------------- file encoding

COMPRESSORS = {
    "gz": lambda data: gzip.compress(data, mtime=0),
    "bz2": bz2.compress,
}
STRUCTURED = {"json", "yaml", "yml", "jsonl", "ndjson", "csv", "tsv"}


def _bad_file(path, why):
    return ApiError(400, "INVALID_FILE", f"file {path!r}: {why}")


def encode_file(path, value):
    """Serialize a `files` entry to bytes according to its extension(s)."""
    exts = os.path.basename(path).split(".")[1:]
    compression = None
    if exts and exts[-1].lower() in COMPRESSORS:
        compression = exts.pop().lower()
        if exts and exts[-1].lower() in COMPRESSORS:
            raise _bad_file(path, "multiple compression extensions are not allowed")
    base = exts[-1].lower() if exts else ""
    text = _serialize(path, base, value)
    data = text.encode("utf-8")
    if compression:
        data = COMPRESSORS[compression](data)
    return data


def _serialize(path, base, value):
    if base in ("csv", "tsv"):
        if value == "":
            return "\n"
    if isinstance(value, str):
        return value
    if base not in STRUCTURED:
        raise _bad_file(path, "content must be a string for this file type")
    try:
        if base == "json":
            return json.dumps(value) + "\n"
        if base in ("jsonl", "ndjson"):
            if isinstance(value, list):
                rows = value
            elif (
                isinstance(value, dict)
                and value
                and all(isinstance(c, list) for c in value.values())
            ):
                # Dict of columns: expand into one object per row, columns sorted.
                columns = sorted(value)
                missing = object()
                rows = [
                    {c: v for c, v in zip(columns, r) if v is not missing}
                    for r in itertools.zip_longest(
                        *(value[c] for c in columns), fillvalue=missing
                    )
                ]
            else:
                rows = [value]
            return "".join(json.dumps(r) + "\n" for r in rows)
        if base in ("yaml", "yml"):
            return _yaml_dump(value)
        return _table(path, value, "\t" if base == "tsv" else ",")
    except (TypeError, ValueError) as e:
        raise _bad_file(path, str(e))


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return v


def _table(path, value, delimiter):
    if isinstance(value, dict):
        if not all(isinstance(c, list) for c in value.values()):
            raise _bad_file(path, "dict of columns must map names to arrays")
        columns = sorted(value)
        rows = [
            list(r)
            for r in itertools.zip_longest(*(value[c] for c in columns), fillvalue=None)
        ]
    elif isinstance(value, list):
        if not all(isinstance(r, dict) for r in value):
            raise _bad_file(path, "list of rows must contain only objects")
        columns = sorted({k for r in value for k in r})
        rows = [[r.get(c) for c in columns] for r in value]
    else:
        raise _bad_file(path, "tabular content must be a dict of columns or a list of rows")
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_cell(v) for v in row])
    return buf.getvalue()


_YAML_PLAIN = re.compile(r"^[A-Za-z_/][A-Za-z0-9_./ -]*$")
_YAML_RESERVED = {"true", "false", "null", "yes", "no", "on", "off", "y", "n", "~"}


def _yaml_scalar(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v):
            return ".nan"
        if math.isinf(v):
            return ".inf" if v > 0 else "-.inf"
        return repr(v)
    s = str(v)
    if _YAML_PLAIN.match(s) and not s.endswith(" ") and s.lower() not in _YAML_RESERVED:
        return s
    return json.dumps(s)


def _yaml_lines(v, indent):
    pad = " " * indent
    lines = []
    if isinstance(v, dict) and v:
        for k, item in v.items():
            key = _yaml_scalar(str(k))
            if isinstance(item, (dict, list)) and item:
                lines.append(f"{pad}{key}:")
                lines.extend(_yaml_lines(item, indent + 2))
            else:
                lines.append(f"{pad}{key}: {_yaml_inline(item)}")
    elif isinstance(v, list) and v:
        for item in v:
            if isinstance(item, (dict, list)) and item:
                sub = _yaml_lines(item, indent + 2)
                lines.append(f"{pad}- " + sub[0][indent + 2:])
                lines.extend(sub[1:])
            else:
                lines.append(f"{pad}- {_yaml_inline(item)}")
    else:
        lines.append(pad + _yaml_inline(v))
    return lines


def _yaml_inline(v):
    if isinstance(v, dict):
        return "{}"
    if isinstance(v, list):
        return "[]"
    return _yaml_scalar(v)


def _yaml_dump(value):
    return "\n".join(_yaml_lines(value, 0)) + "\n"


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


def _run_one(command, workdir, child_env, stdin, timeout):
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
    return {
        "stdout": (out or b"").decode("utf-8", errors="replace"),
        "stderr": (err or b"").decode("utf-8", errors="replace"),
        "exit_code": int(exit_code),
        "duration": round(duration, 3),
        "timed_out": timed_out,
    }


def _write_files(workdir, files):
    for rel, content in files.items():
        dest = os.path.join(workdir, rel)
        parent = os.path.dirname(dest)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if os.path.isdir(dest) and not os.path.islink(dest):
            shutil.rmtree(dest)
        elif os.path.lexists(dest):
            os.unlink(dest)
        with open(dest, "wb") as fh:
            fh.write(content)


def _child_env(env):
    child_env = dict(os.environ)
    child_env.update(env)
    return child_env


def run_in(workdir, command, env, stdin, timeout, patterns=None):
    """Run a single string command in `workdir` (original response format)."""
    result = {"id": str(uuid.uuid4())}
    result.update(_run_one(command, workdir, _child_env(env), stdin, timeout))
    if patterns:
        result["files"] = collect_tracked(workdir, patterns)
    return result


def run_chain_in(workdir, chain, env, stdin, timeout, patterns=None, continue_on_error=False):
    """Run a chain of commands sharing one working directory."""
    child_env = _child_env(env)
    results = []
    failed = False
    overall_exit = 0
    any_timed_out = False
    first = True
    for step in chain:
        if failed and not continue_on_error and not step["required"]:
            continue
        step_timeout = step["timeout"] if step["timeout"] is not None else timeout
        res = _run_one(step["cmd"], workdir, child_env, stdin if first else "", step_timeout)
        first = False
        entry = {"cmd": step["cmd"]}
        entry.update(res)
        if step["required"]:
            entry["required"] = True
        results.append(entry)
        if res["exit_code"] != 0:
            if not failed:
                overall_exit = res["exit_code"]
            failed = True
        if res["timed_out"]:
            any_timed_out = True
    return {
        "id": str(uuid.uuid4()),
        "commands": results,
        "exit_code": overall_exit,
        "duration": round(sum(r["duration"] for r in results), 3),
        "timed_out": any_timed_out,
        "files": collect_tracked(workdir, patterns) if patterns else {},
    }


# ---------------------------------------------------------------- environments

CONCURRENCY_MODES = ("fork", "base", "never")


class Environment:
    def __init__(self, name, mode, root, base_files):
        self.name = name
        self.mode = mode
        self.root = root  # private directory holding snapshot + work dirs
        self.base_files = base_files  # initial serialized files (for "base" mode)
        self.snapshot = os.path.join(root, "snapshot")
        self.exclusive = threading.Lock()  # held by the exclusive runner
        self.state = threading.Lock()  # guards reading/swapping the snapshot

    def new_workdir(self):
        return tempfile.mkdtemp(prefix="work-", dir=self.root)

    def copy_current(self):
        """Fresh work dir holding a copy of the last committed state."""
        work = self.new_workdir()
        with self.state:
            shutil.copytree(self.snapshot, work, symlinks=True, dirs_exist_ok=True)
        return work

    def commit(self, workdir):
        """Make `workdir` the new committed state (consumes `workdir`)."""
        with self.state:
            old = self.snapshot + ".old-" + uuid.uuid4().hex
            os.rename(self.snapshot, old)
            os.rename(workdir, self.snapshot)
        shutil.rmtree(old, ignore_errors=True)


class EnvironmentRegistry:
    def __init__(self):
        self._lock = threading.Lock()
        self._envs = {}
        self._root = None

    def _base_dir(self):
        if self._root is None:
            self._root = tempfile.mkdtemp(prefix="exec-envs-")
        return self._root

    def create(self, name, mode, files):
        with self._lock:
            if name in self._envs:
                raise ApiError(404, "ENVIRONMENT_EXISTS", f"Environment {name!r} already exists")
            root = tempfile.mkdtemp(prefix="env-", dir=self._base_dir())
            try:
                env = Environment(name, mode, root, files)
                os.makedirs(env.snapshot)
                _write_files(env.snapshot, files)
            except OSError as e:
                shutil.rmtree(root, ignore_errors=True)
                raise ApiError(500, "ENVIRONMENT_CREATE_FAILED", f"failed to create environment: {e}")
            self._envs[name] = env
            return env

    def get(self, name):
        with self._lock:
            env = self._envs.get(name)
        if env is None:
            raise ApiError(404, "ENVIRONMENT_NOT_FOUND", "Environment not found")
        return env

    def cleanup(self):
        if self._root:
            shutil.rmtree(self._root, ignore_errors=True)


ENVIRONMENTS = EnvironmentRegistry()


def validate_environment_create(body):
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_REQUEST", "request body must be a JSON object")
    if "name" not in body:
        raise ApiError(400, "MISSING_FIELD", "'name' is required")
    name = body["name"]
    if not isinstance(name, str) or not name.strip() or "\x00" in name:
        raise ApiError(400, "INVALID_ENVIRONMENT", "'name' must be a non-empty string")
    mode = body.get("concurrency_mode", "never")
    if mode not in CONCURRENCY_MODES or not isinstance(mode, str):
        raise ApiError(
            400,
            "INVALID_ENVIRONMENT",
            "'concurrency_mode' must be one of 'fork', 'base', 'never'",
        )
    files = validate_files(body.get("files", {}))
    return name, mode, files


def run_with_environment(environment, files, runner):
    """Run `runner(workdir)` according to the environment's concurrency mode.

    Returns (result, metadata)."""
    meta = {"name": environment.name}
    if environment.mode == "base":
        work = environment.new_workdir()
        try:
            _write_files(work, environment.base_files)
            _write_files(work, files)
            result = runner(work)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        meta.update(snapshot_source="base", committed=False)
        return result, meta

    exclusive = environment.exclusive.acquire(blocking=False)
    if not exclusive and environment.mode == "never":
        raise ApiError(423, "ENVIRONMENT_IN_USE", "Environment is in use")
    try:
        work = environment.copy_current()
        try:
            _write_files(work, files)
            result = runner(work)
            environment.commit(work)
            work = None
        finally:
            if work:
                shutil.rmtree(work, ignore_errors=True)
    finally:
        if exclusive:
            environment.exclusive.release()
    meta.update(snapshot_source="exclusive" if exclusive else "current", committed=True)
    return result, meta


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
            elif path == "/v1/environment":
                if method != "POST":
                    self._drain()
                    raise ApiError(405, "METHOD_NOT_ALLOWED", f"{method} not allowed on {path}")
                self._handle_environment_create()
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

    def _read_json(self):
        raw = self._read_body()
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "INVALID_JSON", "request body is not valid JSON")

    def _handle_environment_create(self):
        name, mode, files = validate_environment_create(self._read_json())
        ENVIRONMENTS.create(name, mode, files)
        self._send(
            201,
            {
                "name": name,
                "concurrency_mode": mode,
                "files": {p: {"written_bytes": len(data)} for p, data in files.items()},
            },
        )

    def _handle_execute(self):
        body = self._read_json()
        (command, env, files, stdin, timeout, patterns, continue_on_error,
         force, key, env_name) = validate_request(body)
        environment = ENVIRONMENTS.get(env_name)
        # The cache key includes the environment name, so identical requests
        # against the same environment are served from cache in every mode
        # (unless `force` is set), as for any other request.
        cacheable = True
        if cacheable and not force:
            cached = CACHE.get(key)
            if cached is not None:
                STATS.record_hit()
                result = {"id": str(uuid.uuid4())}
                result.update(cached)
                result["cached"] = True
                self._send(201, result)
                return

        if isinstance(command, str):
            def runner(workdir):
                return run_in(workdir, command, env, stdin, timeout, patterns)
        else:
            def runner(workdir):
                return run_chain_in(
                    workdir, command, env, stdin, timeout, patterns, continue_on_error
                )
        try:
            result, meta = run_with_environment(environment, files, runner)
        except OSError as e:
            raise ApiError(500, "EXECUTION_FAILED", f"failed to execute command: {e}")
        if isinstance(command, str):
            total, cmd_durations = 1, [result["duration"]]
        else:
            total = len(command)
            cmd_durations = [c["duration"] for c in result["commands"]]
        result["environment"] = meta
        STATS.record(result["duration"], total, cmd_durations)
        STATS.record_miss()
        if cacheable:
            CACHE.put(key, result)
        result["cached"] = False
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
        ENVIRONMENTS.cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
