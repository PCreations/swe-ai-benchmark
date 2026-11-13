"""Tiny local runner HTTP API.

Endpoints:
  POST /v1/environment      create a named persistent environment
  POST /v1/execute          run a shell command against a persistent environment
  GET  /v1/stats/execution  in-memory rollup stats of all runs since start
"""

import argparse
import bz2
import csv
import fnmatch
import gzip
import io
import json
import re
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


def _summary(d):
    if not d:
        return dict.fromkeys(("average", "median", "max", "min", "stddev"))
    return {
        "average": round(statistics.fmean(d), 3),
        "median": round(statistics.median(d), 3),
        "max": round(max(d), 3),
        "min": round(min(d), 3),
        "stddev": round(statistics.pstdev(d), 3),
    }


class Stats:
    def __init__(self):
        self._lock = threading.Lock()
        self._durations = []
        self._cmd_durations = []
        self._cmd_total = 0
        self._hits = 0
        self._misses = 0

    def record_cache(self, hit):
        with self._lock:
            if hit:
                self._hits += 1
            else:
                self._misses += 1

    def record(self, duration, cmd_durations, cmd_total):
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
        cache = {
            "hits": hits,
            "misses": misses,
            "hit_rate": round(hits / lookups, 3) if lookups else None,
        }
        commands = {
            "total": total,
            "ran": len(cd),
            "average": round(total / n, 3) if n else None,
            "average_ran": round(len(cd) / n, 3) if n else None,
            "duration": _summary(cd),
        }
        return {"ran": n, "commands": commands, "duration": _summary(d), "cache": cache}


STATS = Stats()


# ---------------------------------------------------------------- cache


class ResultCache:
    """In-memory map of canonical request -> stored response (without id/cached)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}

    @staticmethod
    def key(args):
        command = args["command"]
        if isinstance(command, list):
            command = [
                [s["cmd"], s["timeout"], s["required"], s["required_given"]] for s in command
            ]
        else:
            command = ["str", command]
        canon = {
            "command": command,
            "env": sorted(args["env"].items()),
            "files": sorted((k, v.hex()) for k, v in args["files"].items()),
            "stdin": args["stdin"],
            "timeout": args["timeout"],
            "track": list(args["track"]),
            "continue_on_error": args["continue_on_error"],
        }
        return json.dumps(canon, sort_keys=True, separators=(",", ":"))

    def get(self, key):
        with self._lock:
            entry = self._data.get(key)
        return None if entry is None else json.loads(entry)

    def put(self, key, result):
        stored = {k: v for k, v in result.items() if k not in ("id", "cached")}
        with self._lock:
            self._data[key] = json.dumps(stored)


CACHE = ResultCache()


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


def _validate_files(raw_files):
    if raw_files is None:
        raw_files = {}
    if not isinstance(raw_files, dict):
        raise ApiError(400, "INVALID_FILES", "'files' must be an object")
    files = {}
    for path, value in raw_files.items():
        if not path or os.path.isabs(path) or ".." in path.replace("\\", "/").split("/"):
            raise ApiError(400, "INVALID_FILES", f"invalid file path: {path!r}")
        if "\x00" in path:
            raise ApiError(400, "INVALID_FILES", "file path contains NUL byte")
        files[path] = encode_file(path, value)
    return files


def validate(body):
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_BODY", "request body must be a JSON object")

    if "command" not in body:
        raise ApiError(400, "MISSING_COMMAND", "'command' is required")
    command = body["command"]
    if isinstance(command, list):
        command = _validate_chain(command)
    elif not isinstance(command, str) or not command.strip():
        raise ApiError(
            400, "INVALID_COMMAND", "'command' must be a non-empty string or an array of command objects"
        )

    continue_on_error = body.get("continue_on_error", False)
    if continue_on_error is None:
        continue_on_error = False
    if not isinstance(continue_on_error, bool):
        raise ApiError(400, "INVALID_CONTINUE_ON_ERROR", "'continue_on_error' must be a boolean")

    env = _validate_str_map(body, "env")
    files = _validate_files(body.get("files", {}))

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

    force = body.get("force", False)
    if force is None:
        force = False
    if not isinstance(force, bool):
        raise ApiError(400, "INVALID_FORCE", "'force' must be a boolean")

    if "environment" not in body or body["environment"] is None:
        raise ApiError(400, "MISSING_ENVIRONMENT", "Missing required field: environment")
    environment = body["environment"]
    if not isinstance(environment, str) or not environment.strip():
        raise ApiError(400, "INVALID_ENVIRONMENT", "'environment' must be a non-empty string")

    return {
        "environment": environment,
        "force": force,
        "command": command,
        "env": env,
        "files": files,
        "stdin": stdin,
        "timeout": float(timeout),
        "track": track,
        "continue_on_error": continue_on_error,
    }


def _valid_timeout(v):
    return _is_number(v) and math.isfinite(v) and v > 0


def _validate_chain(items):
    if not items:
        raise ApiError(400, "INVALID_COMMAND", "'command' array must not be empty")
    chain = []
    for i, item in enumerate(items):
        where = f"'command[{i}]'"
        if not isinstance(item, dict):
            raise ApiError(400, "INVALID_COMMAND", f"{where} must be an object")
        if "cmd" not in item:
            raise ApiError(400, "MISSING_COMMAND", f"{where}.cmd is required")
        cmd = item["cmd"]
        if not isinstance(cmd, str) or not cmd.strip():
            raise ApiError(400, "INVALID_COMMAND", f"{where}.cmd must be a non-empty string")
        timeout = item.get("timeout")
        if timeout is not None and not _valid_timeout(timeout):
            raise ApiError(400, "INVALID_TIMEOUT", f"{where}.timeout must be a number of seconds > 0")
        required = item.get("required", False)
        if required is None:
            required = False
        if not isinstance(required, bool):
            raise ApiError(400, "INVALID_REQUIRED", f"{where}.required must be a boolean")
        chain.append(
            {
                "cmd": cmd,
                "timeout": None if timeout is None else float(timeout),
                "required": required,
                "required_given": item.get("required") is not None,
            }
        )
    return chain


# ---------------------------------------------------------------- file encoding

COMPRESSIONS = (".gz", ".bz2")
JSON_EXTS = (".json",)
YAML_EXTS = (".yaml", ".yml")
JSONL_EXTS = (".jsonl", ".ndjson")
TABLE_EXTS = {".csv": ",", ".tsv": "\t"}


def _bad_file(path, msg):
    return ApiError(400, "INVALID_FILES", f"'files.{path}': {msg}")


def _split_ext(path):
    """Return (base_extension, compression) for a file path; reject stacked compression."""
    name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    stem = name[1:] if name.startswith(".") else name
    exts = ["." + p for p in stem.split(".")[1:]]
    compression = None
    if exts and exts[-1] in COMPRESSIONS:
        compression = exts.pop()
    if exts and exts[-1] in COMPRESSIONS:
        raise _bad_file(path, "multiple compression extensions are not supported")
    return (exts[-1] if exts else ""), compression


def _json_line(value):
    return json.dumps(value, ensure_ascii=False)


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    return _json_line(value)


def _encode_table(path, value, delimiter):
    if isinstance(value, dict):
        columns = sorted(value)
        cols = {c: (value[c] if isinstance(value[c], list) else [value[c]]) for c in columns}
        n = max((len(v) for v in cols.values()), default=0)
        rows = [[_cell(cols[c][i]) if i < len(cols[c]) else "" for c in columns] for i in range(n)]
        header = columns
    elif isinstance(value, list):
        if all(isinstance(r, dict) for r in value):
            columns = sorted({k for r in value for k in r})
            rows = [[_cell(r.get(c)) for c in columns] for r in value]
            header = columns
        elif all(isinstance(r, list) for r in value):
            header = None
            rows = [[_cell(c) for c in r] for r in value]
        else:
            raise _bad_file(path, "rows must all be objects or all be arrays")
    else:
        raise _bad_file(path, "table data must be an object of columns or an array of rows")
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
    if header is not None:
        writer.writerow(header)
    writer.writerows(rows)
    return buf.getvalue() or "\n"


_YAML_PLAIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_ ./-]*$")
_YAML_RESERVED = {"true", "false", "yes", "no", "on", "off", "null", "~"}


def _yaml_scalar(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return json.dumps(v)
    s = str(v)
    if _YAML_PLAIN.match(s) and s.lower() not in _YAML_RESERVED and not s.endswith(" "):
        return s
    return json.dumps(s, ensure_ascii=False)


def _yaml_inline(v):
    if isinstance(v, dict):
        return "{}"
    if isinstance(v, list):
        return "[]"
    return _yaml_scalar(v)


def _yaml_lines(value, indent):
    pad = "  " * indent
    lines = []
    if isinstance(value, dict):
        for k, v in value.items():
            key = _yaml_scalar(str(k))
            if isinstance(v, (dict, list)) and v:
                lines.append(f"{pad}{key}:")
                lines.extend(_yaml_lines(v, indent + 1))
            else:
                lines.append(f"{pad}{key}: {_yaml_inline(v)}")
    elif isinstance(value, list):
        for v in value:
            if isinstance(v, (dict, list)) and v:
                sub = _yaml_lines(v, indent + 1)
                lines.append(f"{pad}- {sub[0].lstrip()}")
                lines.extend(sub[1:])
            else:
                lines.append(f"{pad}- {_yaml_inline(v)}")
    else:
        lines.append(pad + _yaml_scalar(value))
    return lines


def _encode_yaml(value):
    if isinstance(value, (dict, list)) and not value:
        return _yaml_inline(value) + "\n"
    return "\n".join(_yaml_lines(value, 0)) + "\n"


def encode_file(path, value):
    """Turn a request `files` value into the bytes written to disk."""
    ext, compression = _split_ext(path)
    if isinstance(value, str):
        text = "\n" if (value == "" and ext in TABLE_EXTS) else value
    elif ext in JSON_EXTS:
        text = _json_line(value) + "\n"
    elif ext in JSONL_EXTS:
        items = value if isinstance(value, list) else [value]
        text = "".join(_json_line(v) + "\n" for v in items)
    elif ext in TABLE_EXTS:
        text = _encode_table(path, value, TABLE_EXTS[ext])
    elif ext in YAML_EXTS:
        text = _encode_yaml(value)
    else:
        raise ApiError(400, "INVALID_FILES", f"'files.{path}' must be a string")
    data = text.encode("utf-8")
    if compression == ".gz":
        data = gzip.compress(data, mtime=0)
    elif compression == ".bz2":
        data = bz2.compress(data)
    return data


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


def _prepare_workdir(root, files):
    for rel, content in files.items():
        target = os.path.realpath(os.path.join(root, rel))
        if os.path.commonpath([root, target]) != root:
            raise ApiError(400, "INVALID_FILES", f"invalid file path: {rel!r}")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as fh:
            fh.write(content)


def _run_one(command, root, child_env, stdin, timeout):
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

    return {
        "stdout": (out or b"").decode("utf-8", errors="replace"),
        "stderr": (err or b"").decode("utf-8", errors="replace"),
        "exit_code": exit_code,
        "duration": round(duration, 3),
        "timed_out": timed_out,
    }


def run(command, env, files, stdin, timeout, track=None, continue_on_error=False, seed=None, on_done=None):
    """Execute a request. Returns (response, [per-command durations], commands_total).

    `seed(root)` populates the working directory before request files are
    overlaid; `on_done(root)` is called after execution (before cleanup).
    """
    workdir = tempfile.mkdtemp(prefix="run-")
    try:
        root = os.path.realpath(workdir)
        if seed is not None:
            seed(root)
        _prepare_workdir(root, files)
        result, durations, total = _execute(command, env, root, stdin, timeout, track, continue_on_error)
        if on_done is not None:
            on_done(root)
        return result, durations, total
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _execute(command, env, root, stdin, timeout, track, continue_on_error):
    child_env = dict(os.environ)
    child_env.update(env)

    if isinstance(command, str):
        res = _run_one(command, root, child_env, stdin, timeout)
        result = {"id": str(uuid.uuid4()), **res}
        if track:
            result["files"] = collect_tracked(root, track)
        return result, [res["duration"]], 1

    # Command chain: stop at the first failure (unless continue_on_error),
    # but always run steps marked required.
    results = []
    failed = False
    overall_exit = 0
    any_timeout = False
    for i, step in enumerate(command):
        if failed and not step["required"]:
            continue
        res = _run_one(
            step["cmd"],
            root,
            child_env,
            stdin if i == 0 else "",
            step["timeout"] if step["timeout"] is not None else timeout,
        )
        entry = {"cmd": step["cmd"], **res}
        if step["required_given"]:
            entry["required"] = step["required"]
        results.append(entry)
        any_timeout = any_timeout or res["timed_out"]
        if res["exit_code"] != 0 or res["timed_out"]:
            if overall_exit == 0:
                overall_exit = res["exit_code"] if res["exit_code"] != 0 else -1
            if not continue_on_error:
                failed = True
    durations = [r["duration"] for r in results]
    result = {
        "id": str(uuid.uuid4()),
        "commands": results,
        "exit_code": overall_exit,
        "duration": round(sum(durations), 3),
        "timed_out": any_timeout,
        "files": collect_tracked(root, track) if track else {},
    }
    return result, durations, len(command)


# ---------------------------------------------------------------- environments

CONCURRENCY_MODES = ("fork", "base", "never")


class Environment:
    def __init__(self, name, mode, directory):
        self.name = name
        self.mode = mode
        self.dir = directory
        self.run_lock = threading.Lock()  # held by the exclusive execution
        self.snap_lock = threading.Lock()  # guards reading/replacing the snapshot

    def copy_into(self, root):
        with self.snap_lock:
            shutil.copytree(self.dir, root, symlinks=True, dirs_exist_ok=True)

    def commit(self, root):
        new = tempfile.mkdtemp(prefix="snap-", dir=STORE.root)
        shutil.copytree(root, new, symlinks=True, dirs_exist_ok=True)
        with self.snap_lock:
            old, self.dir = self.dir, new
        shutil.rmtree(old, ignore_errors=True)


class EnvironmentStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._envs = {}
        self.root = None

    def _ensure_root(self):
        if self.root is None:
            self.root = os.path.realpath(tempfile.mkdtemp(prefix="envs-"))

    def create(self, body):
        if not isinstance(body, dict):
            raise ApiError(400, "INVALID_BODY", "request body must be a JSON object")
        name = body.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ApiError(400, "INVALID_ENVIRONMENT", "'name' must be a non-empty string")
        mode = body.get("concurrency_mode", "never")
        if not isinstance(mode, str) or mode not in CONCURRENCY_MODES:
            raise ApiError(
                400, "INVALID_CONCURRENCY_MODE", "'concurrency_mode' must be one of: fork, base, never"
            )
        files = _validate_files(body.get("files", {}))
        with self._lock:
            if name in self._envs:
                raise ApiError(409, "ENVIRONMENT_EXISTS", "Environment already exists")
            self._ensure_root()
            directory = tempfile.mkdtemp(prefix="snap-", dir=self.root)
            try:
                _prepare_workdir(os.path.realpath(directory), files)
            except Exception:
                shutil.rmtree(directory, ignore_errors=True)
                raise
            self._envs[name] = Environment(name, mode, directory)
        return {
            "name": name,
            "concurrency_mode": mode,
            "files": {p: {"written_bytes": len(data)} for p, data in files.items()},
        }

    def get(self, name):
        with self._lock:
            env = self._envs.get(name)
        if env is None:
            raise ApiError(404, "ENVIRONMENT_NOT_FOUND", "Environment not found")
        return env

    def cleanup(self):
        if self.root is not None:
            shutil.rmtree(self.root, ignore_errors=True)


STORE = EnvironmentStore()


def run_in_environment(environment, args):
    """Run `args` against a persistent environment honouring its concurrency mode."""
    meta = {"name": environment.name}
    if environment.mode == "base":
        meta.update(snapshot_source="base", committed=False)
        result = run(**args, seed=environment.copy_into)
    else:
        exclusive = environment.run_lock.acquire(blocking=False)
        if not exclusive and environment.mode == "never":
            raise ApiError(423, "ENVIRONMENT_LOCKED", "Environment is in use")
        try:
            meta.update(snapshot_source="exclusive" if exclusive else "current", committed=True)
            result = run(**args, seed=environment.copy_into, on_done=environment.commit)
        finally:
            if exclusive:
                environment.run_lock.release()
    result[0]["environment"] = meta
    return result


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
                force = args.pop("force")
                environment = STORE.get(args.pop("environment"))
                # Only base-mode runs are reproducible from the request alone;
                # stateful environments are never served from the cache.
                cacheable = environment.mode == "base"
                key = CACHE.key(args) + "|" + json.dumps(environment.name)
                cached = None if (force or not cacheable) else CACHE.get(key)
                if cached is not None:
                    STATS.record_cache(True)
                    result = {"id": str(uuid.uuid4()), **cached, "cached": True}
                else:
                    result, cmd_durations, cmd_total = run_in_environment(environment, args)
                    if cacheable:
                        CACHE.put(key, result)
                    STATS.record(result["duration"], cmd_durations, cmd_total)
                    STATS.record_cache(False)
                    result["cached"] = False
                self._send(201, result)
            elif path == "/v1/environment":
                if method != "POST":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "use POST for /v1/environment")
                self._send(201, STORE.create(self._read_body()))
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
        STORE.cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
