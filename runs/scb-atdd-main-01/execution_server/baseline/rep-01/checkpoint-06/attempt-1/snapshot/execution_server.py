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
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_TIMEOUT = 10


class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


# --------------------------------------------------------------------------
# Stats
# --------------------------------------------------------------------------
def _dist(d):
    if not d:
        return {"average": None, "median": None, "max": None, "min": None, "stddev": None}
    return {
        "average": round(sum(d) / len(d), 3),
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

    def record(self, duration, cmd_durations=None, cmd_total=None):
        with self._lock:
            self._durations.append(duration)
            if cmd_durations is None:
                cmd_durations = [duration]
            self._cmd_durations.extend(cmd_durations)
            self._cmd_total += len(cmd_durations) if cmd_total is None else cmd_total

    def snapshot(self):
        with self._lock:
            d = list(self._durations)
            cd = list(self._cmd_durations)
            total = self._cmd_total
            hits, misses = self._hits, self._misses
        n = len(d)
        lookups = hits + misses
        if lookups:
            cache = {"hits": hits, "misses": misses, "hit_rate": round(hits / lookups, 3)}
        else:
            cache = {"hits": None, "misses": None, "hit_rate": None}
        return {
            "ran": n,
            "commands": {
                "total": total,
                "ran": len(cd),
                "average": round(total / n, 3) if n else None,
                "average_ran": round(len(cd) / n, 3) if n else None,
                "duration": _dist(cd),
            },
            "duration": _dist(d),
            "cache": cache,
        }


STATS = Stats()


class ResultCache:
    """In-memory cache of execution results keyed by the normalized request."""

    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}

    @staticmethod
    def key(command, env, files, stdin, timeout, track, coe, environment=None):
        import hashlib
        payload = {
            "environment": environment,
            "command": command,
            "env": sorted(env.items()),
            "files": sorted((k, hashlib.sha256(v).hexdigest()) for k, v in files.items()),
            "stdin": stdin,
            "timeout": timeout,
            "track": list(track),
            "continue_on_error": coe if isinstance(command, list) else False,
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()

    def get(self, k):
        with self._lock:
            v = self._data.get(k)
        return None if v is None else (json.loads(v[0]), v[1])

    def put(self, k, result, post=None):
        data = {key: val for key, val in result.items()
                if key not in ("id", "cached", "environment")}
        with self._lock:
            self._data[k] = (json.dumps(data), post)


CACHE = ResultCache()


# --------------------------------------------------------------------------
# Persistent environments
# --------------------------------------------------------------------------
CONCURRENCY_MODES = ("fork", "base", "never")
_ENV_NAME_RE = None


def _snapshot_hash(snap):
    import hashlib
    h = hashlib.sha256()
    for rel in sorted(snap):
        data, mode = snap[rel]
        h.update(rel.encode("utf-8") + b"\x00")
        h.update(("%o" % mode).encode() + b"\x00")
        h.update(hashlib.sha256(data).digest())
    return h.hexdigest()


class Environment:
    def __init__(self, name, mode, snapshot):
        self.name = name
        self.mode = mode
        self.base = snapshot
        self.base_hash = _snapshot_hash(snapshot)
        self.current = snapshot
        self.current_hash = self.base_hash
        self.active = 0
        self.lock = threading.Lock()

    def acquire(self):
        """Reserve the environment; returns (source, snapshot, snapshot_hash)."""
        with self.lock:
            if self.mode == "base":
                self.active += 1
                return "base", self.base, self.base_hash
            if self.mode == "never" and self.active > 0:
                raise ApiError(423, "ENVIRONMENT_LOCKED", "Environment is in use")
            source = "exclusive" if self.active == 0 else "current"
            self.active += 1
            return source, self.current, self.current_hash

    def release(self, post=None):
        """Release the reservation, committing `post` if applicable.

        Returns True if the snapshot was updated."""
        with self.lock:
            self.active = max(0, self.active - 1)
            if self.mode == "base" or post is None:
                return False
            self.current = post
            self.current_hash = _snapshot_hash(post)
            return True


class EnvironmentStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._envs = {}

    def create(self, name, mode, snapshot):
        with self._lock:
            if name in self._envs:
                raise ApiError(409, "ENVIRONMENT_EXISTS", "Environment already exists: %s" % name)
            env = Environment(name, mode, snapshot)
            self._envs[name] = env
            return env

    def get(self, name):
        with self._lock:
            env = self._envs.get(name)
        if env is None:
            raise ApiError(404, "ENVIRONMENT_NOT_FOUND", "Environment not found")
        return env


ENVIRONMENTS = EnvironmentStore()


def _check_env_name(name):
    import re
    global _ENV_NAME_RE
    if _ENV_NAME_RE is None:
        _ENV_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    if not isinstance(name, str) or not _ENV_NAME_RE.match(name):
        raise ApiError(400, "INVALID_ENVIRONMENT",
                       "environment name must be 1-128 chars of letters, digits, '.', '_' or '-'")


def build_snapshot(files):
    """Materialize encoded files in a scratch dir to validate them; return snapshot."""
    workdir, root = _prepare_workdir(files)
    try:
        return capture_snapshot(root)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------
def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_request(body):
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_REQUEST", "request body must be a JSON object")

    if "command" not in body or body["command"] is None:
        raise ApiError(400, "MISSING_FIELD", "missing required field: command")
    command = body["command"]
    if isinstance(command, str):
        if not command.strip():
            raise ApiError(400, "INVALID_FIELD", "command must be a non-empty string")
    elif isinstance(command, list):
        if not command:
            raise ApiError(400, "INVALID_FIELD", "command array must not be empty")
        chain = []
        for i, item in enumerate(command):
            if not isinstance(item, dict):
                raise ApiError(400, "INVALID_FIELD", "command[%d] must be an object" % i)
            if "cmd" not in item or item["cmd"] is None:
                raise ApiError(400, "MISSING_FIELD", "missing required field: command[%d].cmd" % i)
            cmd = item["cmd"]
            if not isinstance(cmd, str) or not cmd.strip():
                raise ApiError(400, "INVALID_FIELD", "command[%d].cmd must be a non-empty string" % i)
            t = item.get("timeout")
            if t is not None and (not _is_number(t) or not math.isfinite(t) or t <= 0):
                raise ApiError(400, "INVALID_FIELD",
                               "command[%d].timeout must be a positive number of seconds" % i)
            req = item.get("required", False)
            if req is None:
                req = False
            if not isinstance(req, bool):
                raise ApiError(400, "INVALID_FIELD", "command[%d].required must be a boolean" % i)
            chain.append({"cmd": cmd, "timeout": None if t is None else float(t), "required": req})
        command = chain
    else:
        raise ApiError(400, "INVALID_FIELD", "command must be a string or an array of command objects")

    coe = body.get("continue_on_error", False)
    if coe is None:
        coe = False
    if not isinstance(coe, bool):
        raise ApiError(400, "INVALID_FIELD", "continue_on_error must be a boolean")

    env = body.get("env", {})
    if env is None:
        env = {}
    if not isinstance(env, dict):
        raise ApiError(400, "INVALID_FIELD", "env must be an object of string to string")
    for k, v in env.items():
        if not isinstance(k, str) or not k or "=" in k or "\x00" in k:
            raise ApiError(400, "INVALID_FIELD", "env keys must be non-empty strings without '='")
        if not isinstance(v, str) or "\x00" in v:
            raise ApiError(400, "INVALID_FIELD", "env values must be strings (key %r)" % k)

    files = body.get("files", {})
    if files is None:
        files = {}
    if not isinstance(files, dict):
        raise ApiError(400, "INVALID_FIELD", "files must be an object of string to string")
    encoded = {}
    for k, v in files.items():
        _check_rel_path(k)
        encoded[k] = encode_file(k, v)
    files = encoded

    stdin = body.get("stdin", "")
    if stdin is None:
        stdin = ""
    if isinstance(stdin, list):
        for item in stdin:
            if not isinstance(item, str):
                raise ApiError(400, "INVALID_FIELD", "stdin array items must be strings")
        stdin = "\n".join(stdin)
    elif not isinstance(stdin, str):
        raise ApiError(400, "INVALID_FIELD", "stdin must be a string or an array of strings")

    timeout = body.get("timeout", DEFAULT_TIMEOUT)
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    if not _is_number(timeout) or not math.isfinite(timeout) or timeout <= 0:
        raise ApiError(400, "INVALID_FIELD", "timeout must be a positive number of seconds")

    track = body.get("track")
    if track is None:
        track = []
    if not isinstance(track, list):
        raise ApiError(400, "INVALID_FIELD", "track must be an array of glob strings")
    for pat in track:
        _check_track_pattern(pat)

    force = body.get("force", False)
    if force is None:
        force = False
    if not isinstance(force, bool):
        raise ApiError(400, "INVALID_FIELD", "force must be a boolean")

    return command, env, files, stdin, float(timeout), track, coe, force


# --------------------------------------------------------------------------
# Structured file serialization
# --------------------------------------------------------------------------
COMPRESSIONS = (".gz", ".bz2")
STRUCTURED = (".json", ".yaml", ".yml", ".jsonl", ".ndjson", ".csv", ".tsv")


def _bad_file(path, msg):
    return ApiError(400, "INVALID_FIELD", "file %r: %s" % (path, msg))


def _split_exts(path):
    """Return (base_ext, compression) for a file path."""
    name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    parts = name.split(".")
    exts = ["." + p for p in parts[1:]] if len(parts) > 1 else []
    if parts and parts[0] == "" and len(parts) == 2:
        exts = []  # dotfile like ".gz" with no base name
    compression = None
    if exts and exts[-1] in COMPRESSIONS:
        compression = exts.pop()
        if exts and exts[-1] in COMPRESSIONS:
            raise _bad_file(path, "multiple compression extensions are not allowed")
    base = exts[-1] if exts else ""
    return base, compression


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


def _serialize_table(path, value, delimiter):
    import csv
    import io

    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
    if isinstance(value, dict):
        columns = sorted(value.keys(), key=str)
        cols = []
        for c in columns:
            col = value[c]
            if not isinstance(col, list):
                col = [col]
            cols.append(col)
        nrows = max((len(c) for c in cols), default=0)
        writer.writerow([str(c) for c in columns])
        for i in range(nrows):
            writer.writerow([_cell(col[i]) if i < len(col) else "" for col in cols])
    elif isinstance(value, list):
        if all(isinstance(r, dict) for r in value):
            columns = sorted({str(k) for r in value for k in r.keys()})
            writer.writerow(columns)
            for r in value:
                sr = {str(k): v for k, v in r.items()}
                writer.writerow([_cell(sr.get(c)) for c in columns])
        elif all(isinstance(r, list) for r in value):
            if not value:
                writer.writerow([])
            for r in value:
                writer.writerow([_cell(c) for c in r])
        else:
            raise _bad_file(path, "table rows must all be objects or all be arrays")
    else:
        raise _bad_file(path, "table content must be an object of columns or an array of rows")
    return buf.getvalue()


def _serialize(path, base, value):
    if isinstance(value, str):
        if value == "" and base in (".csv", ".tsv"):
            return "\n"
        return value
    if base == ".json":
        return json.dumps(value, ensure_ascii=False) + "\n"
    if base in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError:  # JSON is valid YAML
            return json.dumps(value, ensure_ascii=False) + "\n"
        return yaml.safe_dump(value, sort_keys=False, allow_unicode=True,
                              default_flow_style=False)
    if base in (".jsonl", ".ndjson"):
        items = value if isinstance(value, list) else [value]
        return "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items)
    if base == ".csv":
        return _serialize_table(path, value, ",")
    if base == ".tsv":
        return _serialize_table(path, value, "\t")
    raise _bad_file(path, "file contents must be strings for this file type")


def encode_file(path, value):
    """Serialize a request file value to bytes according to its extension."""
    base, compression = _split_exts(path)
    if value is None:
        raise _bad_file(path, "file contents must not be null")
    text = _serialize(path, base, value)
    data = text.encode("utf-8")
    if compression == ".gz":
        import gzip
        data = gzip.compress(data, mtime=0)
    elif compression == ".bz2":
        import bz2
        data = bz2.compress(data)
    return data


def _check_track_pattern(pat):
    if not isinstance(pat, str) or not pat.strip() or "\x00" in pat:
        raise ApiError(400, "INVALID_FIELD", "track patterns must be non-empty strings")
    if pat.startswith("/") or pat.startswith("~") or "\\" in pat:
        raise ApiError(400, "INVALID_FIELD", "track pattern must be a relative POSIX glob: %r" % pat)
    parts = pat.split("/")
    if ".." in parts:
        raise ApiError(400, "INVALID_FIELD", "track pattern escapes working directory: %r" % pat)
    if pat.count("[") != pat.count("]"):
        raise ApiError(400, "INVALID_FIELD", "track pattern has unbalanced brackets: %r" % pat)


def collect_tracked(root, patterns):
    result = {}
    base = glob.escape(root) + os.sep
    for pat in patterns:
        for match in glob.glob(base + pat, recursive=True):
            if not os.path.isfile(match):
                continue
            real = os.path.realpath(match)
            if not real.startswith(root + os.sep):
                continue
            rel = os.path.relpath(match, root).replace(os.sep, "/")
            if rel in result:
                continue
            try:
                with open(match, "rb") as fh:
                    data = fh.read()
            except OSError:
                continue
            result[rel] = data.decode("utf-8", errors="replace")
    return {k: result[k] for k in sorted(result)}


def _check_rel_path(path):
    if not isinstance(path, str) or not path or "\x00" in path:
        raise ApiError(400, "INVALID_FIELD", "file paths must be non-empty strings")
    if os.path.isabs(path) or path.startswith("~"):
        raise ApiError(400, "INVALID_FIELD", "file path must be relative: %r" % path)
    norm = os.path.normpath(path)
    parts = norm.split(os.sep)
    if norm in (".", "") or ".." in parts:
        raise ApiError(400, "INVALID_FIELD", "file path escapes working directory: %r" % path)


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------
def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def _prepare_workdir(files, base=None):
    workdir = tempfile.mkdtemp(prefix="exec-")
    root = os.path.realpath(workdir)
    try:
        for rel, (content, mode) in (base or {}).items():
            dest = os.path.join(root, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as fh:
                fh.write(content)
            try:
                os.chmod(dest, mode)
            except OSError:
                pass
        for rel, content in files.items():
            dest = os.path.realpath(os.path.join(root, rel))
            if not dest.startswith(root + os.sep):
                raise ApiError(400, "INVALID_FIELD", "file path escapes working directory: %r" % rel)
            parent = os.path.dirname(dest)
            try:
                os.makedirs(parent, exist_ok=True)
                with open(dest, "wb") as fh:
                    fh.write(content)
            except (IsADirectoryError, NotADirectoryError, FileExistsError) as exc:
                raise ApiError(400, "INVALID_FIELD", "cannot create file %r: %s" % (rel, exc))
    except BaseException:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
    return workdir, root


def _exec_one(command, root, env, stdin, timeout):
    child_env = dict(os.environ)
    child_env.update(env)
    child_env["PWD"] = root

    start = time.monotonic()
    proc = subprocess.Popen(
        command,
        shell=True,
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
            out, err = b"", b""
            for s in (proc.stdout, proc.stderr):
                try:
                    s.close()
                except Exception:
                    pass
            proc.wait()
    duration = time.monotonic() - start
    # Clean up any lingering children in the process group.
    if not timed_out:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass

    if timed_out:
        exit_code = -1
    else:
        rc = proc.returncode
        exit_code = rc if rc >= 0 else 128 + (-rc)

    return {
        "stdout": (out or b"").decode("utf-8", errors="replace"),
        "stderr": (err or b"").decode("utf-8", errors="replace"),
        "exit_code": exit_code,
        "duration": round(duration, 3),
        "timed_out": timed_out,
    }, duration


def capture_snapshot(root):
    """Read the working directory into a {rel: (bytes, mode)} snapshot."""
    snap = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in filenames:
            full = os.path.join(dirpath, name)
            if os.path.islink(full) or not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                with open(full, "rb") as fh:
                    data = fh.read()
                mode = os.stat(full).st_mode & 0o777
            except OSError:
                continue
            snap[rel] = (data, mode)
    return snap


def run_command(command, env, files, stdin, timeout, track=None, base=None, capture=None):
    workdir, root = _prepare_workdir(files, base)
    try:
        res, duration = _exec_one(command, root, env, stdin, timeout)
        result = {"id": str(uuid.uuid4())}
        result.update(res)
        result["files"] = collect_tracked(root, track) if track else {}
        if capture is not None:
            capture["snapshot"] = capture_snapshot(root)
        return result, duration
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def run_chain(chain, env, files, stdin, timeout, track=None, continue_on_error=False,
              base=None, capture=None):
    """Run a list of command specs in one working directory.

    Returns (result, total_duration, per_command_durations)."""
    workdir, root = _prepare_workdir(files, base)
    try:
        results = []
        durations = []
        failed = False
        first = True
        for spec in chain:
            if failed and not continue_on_error and not spec["required"]:
                continue
            t = spec["timeout"] if spec["timeout"] is not None else timeout
            res, dur = _exec_one(spec["cmd"], root, env, stdin if first else "", t)
            first = False
            entry = {"cmd": spec["cmd"]}
            entry.update(res)
            if spec["required"]:
                entry["required"] = True
            results.append(entry)
            durations.append(dur)
            if res["exit_code"] != 0:
                failed = True
        exit_code = 0
        for r in results:
            if r["exit_code"] != 0:
                exit_code = r["exit_code"]
                break
        total = sum(durations)
        result = {
            "id": str(uuid.uuid4()),
            "commands": results,
            "exit_code": exit_code,
            "duration": round(total, 3),
            "timed_out": any(r["timed_out"] for r in results),
            "files": collect_tracked(root, track) if track else {},
        }
        if capture is not None:
            capture["snapshot"] = capture_snapshot(root)
        return result, total, durations
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------
ROUTES = {
    "/v1/execute": {"POST"},
    "/v1/environment": {"POST"},
    "/v1/stats/execution": {"GET"},
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "LocalRunner/1.0"

    def log_message(self, fmt, *args):  # quiet
        pass

    def _send_json(self, status, obj, extra_headers=None):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _send_error(self, status, code, message, extra_headers=None):
        self._send_json(status, {"error": message, "code": code}, extra_headers)

    def _path(self):
        p = self.path.split("?", 1)[0].split("#", 1)[0]
        if len(p) > 1 and p.endswith("/"):
            p = p.rstrip("/")
        return p

    def _read_body(self):
        te = self.headers.get("Transfer-Encoding", "")
        if "chunked" in te.lower():
            chunks = []
            while True:
                line = self.rfile.readline().strip()
                size = int(line.split(b";")[0], 16)
                if size == 0:
                    while self.rfile.readline().strip():
                        pass
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.readline()
            return b"".join(chunks)
        length = self.headers.get("Content-Length")
        if not length:
            return b""
        try:
            n = int(length)
        except ValueError:
            raise ApiError(400, "INVALID_REQUEST", "invalid Content-Length")
        if n < 0:
            raise ApiError(400, "INVALID_REQUEST", "invalid Content-Length")
        return self.rfile.read(n)

    def _dispatch(self, method):
        try:
            path = self._path()
            allowed = ROUTES.get(path)
            if allowed is None:
                # drain body to keep connection sane
                if method in ("POST", "PUT", "PATCH", "DELETE"):
                    self._read_body()
                raise ApiError(404, "NOT_FOUND", "no route for %s %s" % (method, path))
            if method not in allowed:
                if method in ("POST", "PUT", "PATCH", "DELETE"):
                    self._read_body()
                self._send_error(405, "METHOD_NOT_ALLOWED",
                                 "method %s not allowed on %s" % (method, path),
                                 {"Allow": ", ".join(sorted(allowed))})
                return
            if path == "/v1/execute":
                self._handle_execute()
            elif path == "/v1/environment":
                self._handle_environment()
            else:
                self._send_json(200, STATS.snapshot())
        except ApiError as exc:
            self._send_error(exc.status, exc.code, exc.message)
        except Exception as exc:  # pragma: no cover
            traceback.print_exc(file=sys.stderr)
            try:
                self._send_error(500, "INTERNAL_ERROR", "internal server error: %s" % exc)
            except Exception:
                pass

    def _handle_execute(self):
        raw = self._read_body()
        if not raw.strip():
            raise ApiError(400, "INVALID_JSON", "request body is required")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ApiError(400, "INVALID_JSON", "malformed JSON body: %s" % exc)
        command, env, files, stdin, timeout, track, coe, force = validate_request(body)
        env_name = body.get("environment")
        if env_name is None or (isinstance(env_name, str) and not env_name.strip()):
            raise ApiError(400, "MISSING_ENVIRONMENT", "Missing required field: environment")
        if not isinstance(env_name, str):
            raise ApiError(400, "INVALID_ENVIRONMENT", "environment must be a string")
        environment = ENVIRONMENTS.get(env_name)
        source, snapshot, snap_hash = environment.acquire()
        post = None
        try:
            ckey = ResultCache.key(command, env, files, stdin, timeout, track, coe,
                                   [environment.name, environment.mode, snap_hash])
            result = None
            if not force:
                cached = CACHE.get(ckey)
                if cached is not None:
                    STATS.record_cache(True)
                    data, post = cached
                    result = {"id": str(uuid.uuid4())}
                    result.update(data)
                    result["cached"] = True
            if result is None:
                capture = {} if environment.mode != "base" else None
                try:
                    if isinstance(command, list):
                        result, duration, cmd_durs = run_chain(
                            command, env, files, stdin, timeout, track, coe,
                            base=snapshot, capture=capture)
                        STATS.record(duration, cmd_durs, len(command))
                    else:
                        result, duration = run_command(command, env, files, stdin, timeout,
                                                       track, base=snapshot, capture=capture)
                        STATS.record(duration)
                except ApiError:
                    raise
                except OSError as exc:
                    raise ApiError(500, "EXECUTION_FAILED", "failed to start process: %s" % exc)
                if capture is not None:
                    post = capture.get("snapshot")
                STATS.record_cache(False)
                CACHE.put(ckey, result, post)
                result["cached"] = False
        finally:
            committed = environment.release(post)
        result["environment"] = {
            "name": environment.name,
            "snapshot_source": source,
            "committed": committed,
        }
        self._send_json(201, result)

    def _handle_environment(self):
        raw = self._read_body()
        if not raw.strip():
            raise ApiError(400, "INVALID_JSON", "request body is required")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ApiError(400, "INVALID_JSON", "malformed JSON body: %s" % exc)
        if not isinstance(body, dict):
            raise ApiError(400, "INVALID_REQUEST", "request body must be a JSON object")
        name = body.get("name")
        if name is None:
            raise ApiError(400, "INVALID_ENVIRONMENT", "Missing required field: name")
        _check_env_name(name)
        mode = body.get("concurrency_mode", "never")
        if mode is None:
            mode = "never"
        if not isinstance(mode, str) or mode not in CONCURRENCY_MODES:
            raise ApiError(400, "INVALID_ENVIRONMENT",
                           "concurrency_mode must be one of: fork, base, never")
        files = body.get("files", {})
        if files is None:
            files = {}
        if not isinstance(files, dict):
            raise ApiError(400, "INVALID_FIELD", "files must be an object")
        encoded = {}
        for k, v in files.items():
            _check_rel_path(k)
            encoded[k] = encode_file(k, v)
        snapshot = build_snapshot(encoded)
        ENVIRONMENTS.create(name, mode, snapshot)
        self._send_json(201, {
            "name": name,
            "concurrency_mode": mode,
            "files": {k: {"written_bytes": len(v)} for k, v in encoded.items()},
        })

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_HEAD(self):
        self._dispatch("HEAD")

    def do_OPTIONS(self):
        self._dispatch("OPTIONS")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local runner execution server")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--address", type=str, default="0.0.0.0")
    args = parser.parse_args(argv)
    httpd = Server((args.address, args.port), Handler)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
