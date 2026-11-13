#!/usr/bin/env python3
"""Tiny local runner HTTP API.

Endpoints:
  POST /v1/execute
  POST /v1/environment
  GET  /v1/stats/execution
"""
import argparse
import copy
import fnmatch
import hashlib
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

DEFAULT_TIMEOUT = 10
MAX_BODY = 50 * 1024 * 1024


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

    def record_cache(self, hit):
        with self._lock:
            if hit:
                self._hits += 1
            else:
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
            "cache": {
                "hits": hits if lookups else None,
                "misses": misses if lookups else None,
                "hit_rate": round(hits / lookups, 3) if lookups else None,
            },
        }


class ResultCache:
    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}

    @staticmethod
    def make_key(command, env, files, stdin, timeout, patterns, coe, environment=None):
        def enc(v):
            if isinstance(v, bytes):
                return {"b": v.hex()}
            return {"s": v}

        if isinstance(command, str):
            cmd = {"single": command}
        else:
            cmd = {
                "chain": [
                    {
                        "cmd": c["cmd"],
                        "timeout": float(c["timeout"]) if c.get("timeout") is not None else None,
                        "required": c.get("required") is True,
                    }
                    for c in command
                ],
                "continue_on_error": coe,
            }
        key = {
            "command": cmd,
            "env": env,
            "files": {k: enc(v) for k, v in files.items()},
            "stdin": stdin,
            "timeout": float(timeout),
            "track": patterns,
            "environment": environment,
        }
        return json.dumps(key, sort_keys=True, separators=(",", ":"))

    def get(self, key):
        with self._lock:
            v = self._data.get(key)
        return copy.deepcopy(v) if v is not None else None

    def put(self, key, result):
        r = copy.deepcopy(result)
        r.pop("id", None)
        r.pop("cached", None)
        with self._lock:
            self._data[key] = r


CACHE = ResultCache()


STATS = Stats()


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_request(body):
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_REQUEST", "Request body must be a JSON object")

    if "command" not in body:
        raise ApiError(400, "MISSING_COMMAND", "Field 'command' is required")
    command = body["command"]
    if isinstance(command, str):
        if not command.strip():
            raise ApiError(400, "INVALID_COMMAND", "Field 'command' must be a non-empty string")
    elif isinstance(command, list):
        if not command:
            raise ApiError(400, "INVALID_COMMAND", "Field 'command' array must not be empty")
        for i, c in enumerate(command):
            if not isinstance(c, dict):
                raise ApiError(400, "INVALID_COMMAND", "command[%d] must be an object" % i)
            if "cmd" not in c:
                raise ApiError(400, "MISSING_COMMAND", "command[%d].cmd is required" % i)
            if not isinstance(c["cmd"], str) or not c["cmd"].strip():
                raise ApiError(400, "INVALID_COMMAND", "command[%d].cmd must be a non-empty string" % i)
            t = c.get("timeout")
            if t is not None and (not _is_number(t) or not math.isfinite(t) or t <= 0):
                raise ApiError(400, "INVALID_TIMEOUT", "command[%d].timeout must be a positive number" % i)
            r = c.get("required")
            if r is not None and not isinstance(r, bool):
                raise ApiError(400, "INVALID_COMMAND", "command[%d].required must be a boolean" % i)
    else:
        raise ApiError(400, "INVALID_COMMAND", "Field 'command' must be a string or an array of command objects")

    coe = body.get("continue_on_error", False)
    if coe is None:
        coe = False
    if not isinstance(coe, bool):
        raise ApiError(400, "INVALID_CONTINUE_ON_ERROR", "Field 'continue_on_error' must be a boolean")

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
    files = validate_files(files)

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

    force = body.get("force", False)
    if force is None:
        force = False
    if not isinstance(force, bool):
        raise ApiError(400, "INVALID_FORCE", "Field 'force' must be a boolean")

    return command, env, files, stdin, float(timeout), patterns, coe, force


def validate_files(files):
    if not isinstance(files, dict) or not all(isinstance(k, str) for k in files):
        raise ApiError(400, "INVALID_FILES", "Field 'files' must be an object keyed by path")
    for path in files:
        if not path or "\x00" in path:
            raise ApiError(400, "INVALID_FILES", "Invalid file path: %r" % path)
        if os.path.isabs(path):
            raise ApiError(400, "INVALID_FILES", "File path must be relative: %r" % path)
        norm = os.path.normpath(path)
        if norm == "." or norm == ".." or norm.startswith(".." + os.sep):
            raise ApiError(400, "INVALID_FILES", "File path escapes working directory: %r" % path)
    return {path: serialize_file(path, value) for path, value in files.items()}


COMPRESSIONS = (".gz", ".bz2")
STRUCTURED = (".json", ".yaml", ".yml", ".jsonl", ".ndjson", ".csv", ".tsv")


def _files_error(path, msg):
    return ApiError(400, "INVALID_FILES", "%s: %r" % (msg, path))


def _split_ext(path):
    """Return (base_ext, compression) for a file path."""
    name = os.path.basename(path).lower()
    parts = name.split(".")[1:] if not name.startswith(".") else name.split(".")[2:]
    exts = ["." + p for p in parts]
    comp = None
    if exts and exts[-1] in COMPRESSIONS:
        comp = exts.pop()
        if exts and exts[-1] in COMPRESSIONS:
            raise _files_error(path, "Multiple compression extensions")
    base = exts[-1] if exts else ""
    return base, comp


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return str(v)


def _row(cells, delim):
    out = []
    for c in cells:
        c = _cell(c)
        if any(ch in c for ch in (delim, '"', "\n", "\r")):
            c = '"' + c.replace('"', '""') + '"'
        out.append(c)
    return delim.join(out) + "\n"


def _table_text(path, value, delim):

    if value == "" or value == [] or value == {}:
        return "\n"
    if isinstance(value, dict):
        if not all(isinstance(c, list) for c in value.values()):
            raise _files_error(path, "Column values must be arrays")
        cols = sorted(value)
        n = max((len(c) for c in value.values()), default=0)
        rows = [[value[c][i] if i < len(value[c]) else None for c in cols] for i in range(n)]
    elif isinstance(value, list):
        if all(isinstance(r, dict) for r in value):
            cols = sorted({k for r in value for k in r})
            rows = [[r.get(c) for c in cols] for r in value]
        elif all(isinstance(r, list) for r in value):
            return "".join(_row(r, delim) for r in value)
        else:
            raise _files_error(path, "Rows must all be objects")
    else:
        raise _files_error(path, "Tabular content must be an object of columns or array of rows")
    return _row(cols, delim) + "".join(_row(r, delim) for r in rows)


def serialize_file(path, value):
    """Convert a request file value into bytes/str according to its extension."""
    base, comp = _split_ext(path)
    if isinstance(value, str) and not (base in (".csv", ".tsv") and value == ""):
        data = value
    elif base not in STRUCTURED:
        raise _files_error(path, "Structured content not supported for file")
    elif base == ".json":
        data = json.dumps(value) + "\n"
    elif base in (".yaml", ".yml"):
        import yaml
        data = yaml.safe_dump(value, sort_keys=False, allow_unicode=True, default_flow_style=False)
    elif base in (".jsonl", ".ndjson"):
        items = value if isinstance(value, list) else [value]
        data = "".join(json.dumps(item) + "\n" for item in items)
    else:
        data = _table_text(path, value, "," if base == ".csv" else "\t")
    if comp is None:
        return data
    raw = data.encode("utf-8")
    if comp == ".gz":
        import gzip
        return gzip.compress(raw, mtime=0)
    import bz2
    return bz2.compress(raw)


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


def _exec_one(command, workdir, child_env, stdin, timeout):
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

    return {
        "stdout": (out or b"").decode("utf-8", errors="replace"),
        "stderr": (err or b"").decode("utf-8", errors="replace"),
        "exit_code": exit_code,
        "duration": round(duration, 3),
        "timed_out": timed_out,
    }


def _write_files(workdir, files):
    """Write files into workdir; return {path: written_bytes}."""
    written = {}
    real_root = os.path.realpath(workdir)
    for rel, content in files.items():
        target = os.path.realpath(os.path.join(workdir, rel))
        if not (target == real_root or target.startswith(real_root + os.sep)):
            raise ApiError(400, "INVALID_FILES", "File path escapes working directory: %r" % rel)
        parent = os.path.dirname(target)
        data = content if isinstance(content, bytes) else content.encode("utf-8")
        try:
            os.makedirs(parent, exist_ok=True)
            if os.path.isdir(target):
                raise IsADirectoryError("is a directory")
            with open(target, "wb") as fh:
                fh.write(data)
        except (IsADirectoryError, NotADirectoryError, FileExistsError) as e:
            raise ApiError(400, "INVALID_FILES", "Cannot create file %r: %s" % (rel, e))
        written[rel] = len(data)
    return written


def _prepare_workdir(files, workdir=None):
    if workdir is not None:
        try:
            _write_files(workdir, files)
        except BaseException:
            shutil.rmtree(workdir, ignore_errors=True)
            raise
        return workdir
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
                with open(target, "wb") as fh:
                    fh.write(content if isinstance(content, bytes) else content.encode("utf-8"))
            except (IsADirectoryError, NotADirectoryError, FileExistsError) as e:
                raise ApiError(400, "INVALID_FILES", "Cannot create file %r: %s" % (rel, e))
    except BaseException:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
    return workdir


def run_command(command, env, files, stdin, timeout, patterns=None, workdir=None, on_done=None):
    workdir = _prepare_workdir(files, workdir)
    try:
        child_env = dict(os.environ)
        child_env.update(env)
        result = {"id": str(uuid.uuid4())}
        result.update(_exec_one(command, workdir, child_env, stdin, timeout))
        result["files"] = collect_tracked(workdir, patterns) if patterns else {}
        if on_done is not None:
            on_done(workdir)
        return result
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def run_chain(commands, env, files, stdin, timeout, patterns=None, continue_on_error=False,
              workdir=None, on_done=None):
    """Run a chain of commands in one working directory.

    Returns (result, list_of_executed_command_durations)."""
    workdir = _prepare_workdir(files, workdir)
    try:
        child_env = dict(os.environ)
        child_env.update(env)
        results = []
        failed = False
        overall_exit = 0
        any_timeout = False
        first = True
        for c in commands:
            required = c.get("required") is True
            if failed and not continue_on_error and not required:
                continue
            t = c.get("timeout")
            t = float(t) if t is not None else timeout
            r = {"cmd": c["cmd"]}
            r.update(_exec_one(c["cmd"], workdir, child_env, stdin if first else "", t))
            first = False
            if required:
                r["required"] = True
            results.append(r)
            if r["timed_out"]:
                any_timeout = True
            if r["exit_code"] != 0 or r["timed_out"]:
                if not failed:
                    overall_exit = r["exit_code"] if r["exit_code"] != 0 else -1
                failed = True
        result = {
            "id": str(uuid.uuid4()),
            "commands": results,
            "exit_code": overall_exit,
            "duration": round(sum(r["duration"] for r in results), 3),
            "timed_out": any_timeout,
            "files": collect_tracked(workdir, patterns) if patterns else {},
        }
        if on_done is not None:
            on_done(workdir)
        return result, [r["duration"] for r in results]
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


ENV_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
CONCURRENCY_MODES = ("fork", "base", "never")


def _tree_hash(root):
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        rel_dir = os.path.relpath(dirpath, root)
        h.update(b"D\0" + rel_dir.encode("utf-8", "surrogateescape") + b"\0")
        for fn in sorted(filenames):
            full = os.path.join(dirpath, fn)
            rel = os.path.join(rel_dir, fn)
            h.update(b"F\0" + rel.encode("utf-8", "surrogateescape") + b"\0")
            try:
                if os.path.islink(full):
                    h.update(b"L" + os.readlink(full).encode("utf-8", "surrogateescape"))
                else:
                    with open(full, "rb") as fh:
                        h.update(hashlib.sha256(fh.read()).digest())
            except OSError:
                pass
    return h.hexdigest()


def _copy_tree(src):
    dst = tempfile.mkdtemp(prefix="exec-")
    shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True)
    return dst


class Environment:
    def __init__(self, name, mode, snapshot_dir):
        self.name = name
        self.mode = mode
        self.lock = threading.Lock()
        self.snapshot = snapshot_dir
        self.hash = _tree_hash(snapshot_dir)
        self.active = 0

    def acquire(self):
        """Reserve the environment for one execution.

        Returns (snapshot_source, workdir_copy, snapshot_hash)."""
        with self.lock:
            if self.mode == "never":
                if self.active:
                    raise ApiError(423, "ENVIRONMENT_LOCKED", "Environment is in use")
                source = "exclusive"
            elif self.mode == "fork":
                source = "current" if self.active else "exclusive"
            else:
                source = "base"
            workdir = _copy_tree(self.snapshot)
            self.active += 1
            return source, workdir, self.hash

    def release(self):
        with self.lock:
            self.active -= 1

    def commit(self, workdir):
        new_snap = tempfile.mkdtemp(prefix="envsnap-")
        os.rmdir(new_snap)
        try:
            os.rename(workdir, new_snap)
        except OSError:
            shutil.copytree(workdir, new_snap, symlinks=True)
        new_hash = _tree_hash(new_snap)
        with self.lock:
            old = self.snapshot
            self.snapshot = new_snap
            self.hash = new_hash
        shutil.rmtree(old, ignore_errors=True)


class EnvironmentRegistry:
    def __init__(self):
        self._lock = threading.Lock()
        self._envs = {}

    def get(self, name):
        with self._lock:
            return self._envs.get(name)

    def create(self, body):
        if not isinstance(body, dict):
            raise ApiError(400, "INVALID_REQUEST", "Request body must be a JSON object")
        name = body.get("name")
        if name is None or name == "":
            raise ApiError(400, "INVALID_ENVIRONMENT", "Missing required field: name")
        if not isinstance(name, str) or not ENV_NAME_RE.match(name):
            raise ApiError(400, "INVALID_ENVIRONMENT", "Invalid environment name")
        mode = body.get("concurrency_mode", "never")
        if mode is None:
            mode = "never"
        if mode not in CONCURRENCY_MODES:
            raise ApiError(400, "INVALID_ENVIRONMENT",
                           "Invalid concurrency_mode: must be one of fork, base, never")
        files = body.get("files", {})
        if files is None:
            files = {}
        files = validate_files(files)
        with self._lock:
            if name in self._envs:
                raise ApiError(409, "ENVIRONMENT_EXISTS", "Environment already exists")
        snap = tempfile.mkdtemp(prefix="envsnap-")
        try:
            written = _write_files(snap, files)
        except BaseException:
            shutil.rmtree(snap, ignore_errors=True)
            raise
        env = Environment(name, mode, snap)
        with self._lock:
            if name in self._envs:
                shutil.rmtree(snap, ignore_errors=True)
                raise ApiError(409, "ENVIRONMENT_EXISTS", "Environment already exists")
            self._envs[name] = env
        return {
            "name": name,
            "concurrency_mode": mode,
            "files": {k: {"written_bytes": v} for k, v in written.items()},
        }


ENVIRONMENTS = EnvironmentRegistry()


def _parse_environment_field(body):
    if "environment" not in body or body["environment"] is None or body["environment"] == "":
        raise ApiError(400, "MISSING_ENVIRONMENT", "Missing required field: environment")
    name = body["environment"]
    if not isinstance(name, str) or not name.strip():
        raise ApiError(400, "INVALID_ENVIRONMENT", "Field 'environment' must be a non-empty string")
    return name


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

    def _execute(self, environment, command, env, files, stdin, timeout, patterns, coe, force):
        source, workdir, snap_hash = environment.acquire()
        try:
            commits = environment.mode != "base"
            meta = {"name": environment.name, "snapshot_source": source, "committed": commits}
            key = CACHE.make_key(command, env, files, stdin, timeout, patterns, coe,
                                 [environment.name, environment.mode, snap_hash])
            cached = None if force else CACHE.get(key)
            if cached is not None:
                shutil.rmtree(workdir, ignore_errors=True)
                STATS.record_cache(True)
                result = {"id": str(uuid.uuid4())}
                result.update(cached)
                result["environment"] = meta
                result["cached"] = True
                self._send(201, result)
                return
            on_done = environment.commit if commits else None
            if isinstance(command, str):
                result = run_command(command, env, files, stdin, timeout, patterns,
                                     workdir=workdir, on_done=on_done)
                STATS.record(result["duration"])
            else:
                result, cmd_durs = run_chain(
                    command, env, files, stdin, timeout, patterns, coe,
                    workdir=workdir, on_done=on_done,
                )
                STATS.record(result["duration"], cmd_durs, len(command))
            result["environment"] = meta
            STATS.record_cache(False)
            CACHE.put(key, result)
            result["cached"] = False
        finally:
            environment.release()
        self._send(201, result)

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
                command, env, files, stdin, timeout, patterns, coe, force = validate_request(body)
                env_name = _parse_environment_field(body)
                environment = ENVIRONMENTS.get(env_name)
                if environment is None:
                    raise ApiError(404, "ENVIRONMENT_NOT_FOUND", "Environment not found")
                self._execute(environment, command, env, files, stdin, timeout, patterns, coe, force)
            elif path == "/v1/environment":
                if method != "POST":
                    self._read_body()
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "Method not allowed")
                raw = self._read_body()
                if not raw.strip():
                    raise ApiError(400, "INVALID_JSON", "Request body is empty")
                try:
                    body = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError) as e:
                    raise ApiError(400, "INVALID_JSON", "Malformed JSON: %s" % e)
                self._send(201, ENVIRONMENTS.create(body))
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
