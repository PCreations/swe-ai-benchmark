#!/usr/bin/env python3
"""Tiny local runner HTTP API.

Endpoints:
  POST /v1/execute
  POST /v1/environment
  GET  /v1/stats/execution
"""
import argparse
import copy
import glob
import hashlib
import json
import math
import os
import re
from re import error as re_error
import shutil
import signal
import statistics
import subprocess
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_TIMEOUT = 10


class ClientError(Exception):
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
        self._cmd_total = 0
        self._cmd_durations = []
        self._hits = 0
        self._misses = 0

    def record_cache(self, hit):
        with self._lock:
            if hit:
                self._hits += 1
            else:
                self._misses += 1

    def record(self, duration, cmd_total=1, cmd_durations=None):
        with self._lock:
            self._durations.append(duration)
            self._cmd_total += cmd_total
            self._cmd_durations.extend(cmd_durations if cmd_durations is not None else [duration])

    @staticmethod
    def _dist(d):
        if not d:
            return {k: None for k in ("average", "median", "max", "min", "stddev")}
        return {
            "average": round(sum(d) / len(d), 3),
            "median": round(statistics.median(d), 3),
            "max": round(max(d), 3),
            "min": round(min(d), 3),
            "stddev": round(statistics.pstdev(d), 3),
        }

    def snapshot(self):
        with self._lock:
            d = list(self._durations)
            total = self._cmd_total
            cd = list(self._cmd_durations)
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
                "duration": self._dist(cd),
            },
            "duration": self._dist(d),
            "cache": {
                "hits": hits,
                "misses": misses,
                "hit_rate": round(hits / lookups, 3) if lookups else None,
            },
        }


STATS = Stats()


class ResultCache:
    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}

    def get(self, key):
        with self._lock:
            v = self._data.get(key)
            return copy.deepcopy(v) if v is not None else None

    def put(self, key, payload):
        with self._lock:
            self._data[key] = copy.deepcopy(payload)


CACHE = ResultCache()


def cache_key(command, env, files, stdin, timeout, track, continue_on_error):
    material = {
        "command": command,
        "env": sorted(env.items()),
        "files": sorted((k, hashlib.sha256(v).hexdigest()) for k, v in files.items()),
        "stdin": stdin,
        "timeout": timeout,
        "track": track,
        "continue_on_error": continue_on_error if isinstance(command, list) else False,
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- validation

def validate_execute(body):
    if not isinstance(body, dict):
        raise ClientError(400, "INVALID_REQUEST", "request body must be a JSON object")

    if "command" not in body:
        raise ClientError(400, "MISSING_FIELD", "missing required field: command")
    command = body["command"]
    if isinstance(command, str):
        if not command.strip():
            raise ClientError(400, "INVALID_FIELD", "command must be a non-empty string")
    elif not isinstance(command, list):
        raise ClientError(400, "INVALID_FIELD", "command must be a string or an array of command objects")
    elif not command:
        raise ClientError(400, "INVALID_FIELD", "command array must not be empty")

    continue_on_error = body.get("continue_on_error")
    if continue_on_error is None:
        continue_on_error = False
    if not isinstance(continue_on_error, bool):
        raise ClientError(400, "INVALID_FIELD", "continue_on_error must be a boolean")

    env = body.get("env", {})
    if not isinstance(env, dict):
        raise ClientError(400, "INVALID_FIELD", "env must be an object of string to string")
    for k, v in env.items():
        if not isinstance(v, str) or not k or "=" in k or "\x00" in k or "\x00" in v:
            raise ClientError(400, "INVALID_FIELD", "env must be an object of string to string")

    files = body.get("files", {})
    if not isinstance(files, dict):
        raise ClientError(400, "INVALID_FIELD", "files must be an object of string to string")
    encoded = {}
    for k, v in files.items():
        check_path(k)
        encoded[k] = encode_file(k, v)
    files = encoded

    stdin = body.get("stdin")
    if stdin is None:
        stdin = ""
    if isinstance(stdin, list):
        if not all(isinstance(s, str) for s in stdin):
            raise ClientError(400, "INVALID_FIELD", "stdin array must contain only strings")
        stdin = "\n".join(stdin)
    elif not isinstance(stdin, str):
        raise ClientError(400, "INVALID_FIELD", "stdin must be a string or an array of strings")

    timeout = body.get("timeout")
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise ClientError(400, "INVALID_FIELD", "timeout must be a number")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ClientError(400, "INVALID_FIELD", "timeout must be a positive number")

    track = body.get("track")
    if track is None:
        track = []
    if not isinstance(track, list):
        raise ClientError(400, "INVALID_FIELD", "track must be an array of glob strings")
    for pat in track:
        check_pattern(pat)

    force = body.get("force")
    if force is None:
        force = False
    if not isinstance(force, bool):
        raise ClientError(400, "INVALID_FIELD", "force must be a boolean")

    if isinstance(command, list):
        command = [validate_step(i, s) for i, s in enumerate(command)]

    return command, env, files, stdin, float(timeout), track, continue_on_error, force


def validate_step(i, step):
    if not isinstance(step, dict):
        raise ClientError(400, "INVALID_FIELD", "command[%d] must be an object" % i)
    if "cmd" not in step:
        raise ClientError(400, "MISSING_FIELD", "missing required field: command[%d].cmd" % i)
    cmd = step["cmd"]
    if not isinstance(cmd, str) or not cmd.strip():
        raise ClientError(400, "INVALID_FIELD", "command[%d].cmd must be a non-empty string" % i)
    timeout = step.get("timeout")
    if timeout is not None:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise ClientError(400, "INVALID_FIELD", "command[%d].timeout must be a number" % i)
        if not math.isfinite(timeout) or timeout <= 0:
            raise ClientError(400, "INVALID_FIELD", "command[%d].timeout must be a positive number" % i)
        timeout = float(timeout)
    required = step.get("required")
    if required is None:
        required = False
    if not isinstance(required, bool):
        raise ClientError(400, "INVALID_FIELD", "command[%d].required must be a boolean" % i)
    return {"cmd": cmd, "timeout": timeout, "required": required}


COMPRESSIONS = (".gz", ".bz2")
STRUCTURED = (".json", ".yaml", ".yml", ".jsonl", ".ndjson", ".csv", ".tsv")


def _bad_file(path, msg):
    return ClientError(400, "INVALID_FIELD", "invalid content for file %s: %s" % (path, msg))


def split_extensions(path):
    """Return (base_ext, compression) for the file name, both lowercase."""
    name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    compression = None
    for c in COMPRESSIONS:
        if name.endswith(c) and len(name) > len(c):
            compression = c
            name = name[: -len(c)]
            break
    if compression:
        for c in COMPRESSIONS:
            if name.endswith(c):
                raise ClientError(400, "INVALID_FIELD",
                                  "multiple compression extensions are not allowed: %s" % path)
    base = None
    for ext in STRUCTURED:
        if name.endswith(ext) and len(name) > len(ext):
            base = ext
            break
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


def _to_rows(path, value):
    """Normalise a 'dict of columns' or 'list of rows' value to a list of dicts."""
    if isinstance(value, list):
        for r in value:
            if not isinstance(r, dict):
                raise _bad_file(path, "rows must be objects")
        return value
    if isinstance(value, dict):
        cols = list(value.values())
        if all(isinstance(c, list) for c in cols):
            n = max((len(c) for c in cols), default=0)
            rows = []
            for i in range(n):
                rows.append({k: c[i] for k, c in value.items() if i < len(c)})
            return rows
        if not any(isinstance(c, list) for c in cols):
            return [value]
        raise _bad_file(path, "columns must all be arrays")
    raise _bad_file(path, "expected an array of rows or an object of columns")


def _encode_table(path, value, delimiter):
    rows = _to_rows(path, value)
    columns = sorted({k for r in rows for k in r})
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
    w.writerow(columns)
    for r in rows:
        w.writerow([_cell(r.get(c)) for c in columns])
    return buf.getvalue()


def _encode_jsonl(path, value):
    if isinstance(value, dict):
        rows = _to_rows(path, value)
    elif isinstance(value, list):
        rows = value
    else:
        rows = [value]
    return "".join(json.dumps(r) + "\n" for r in rows)


def _encode_yaml(value):
    try:
        import yaml
    except ImportError:  # JSON is valid YAML
        return json.dumps(value) + "\n"
    return yaml.safe_dump(value, sort_keys=False, default_flow_style=False, allow_unicode=True)


def encode_file(path, value):
    """Convert a request file value to the bytes written on disk."""
    base, compression = split_extensions(path)
    if isinstance(value, str):
        if base in (".csv", ".tsv") and value == "":
            text = "\n"
        else:
            text = value
    elif base is None:
        raise ClientError(400, "INVALID_FIELD",
                          "file %s has no structured extension; content must be a string" % path)
    elif base == ".json":
        text = json.dumps(value) + "\n"
    elif base in (".yaml", ".yml"):
        text = _encode_yaml(value)
    elif base in (".jsonl", ".ndjson"):
        text = _encode_jsonl(path, value)
    elif base == ".csv":
        text = _encode_table(path, value, ",")
    else:
        text = _encode_table(path, value, "\t")
    data = text.encode("utf-8")
    if compression == ".gz":
        import gzip
        data = gzip.compress(data, mtime=0)
    elif compression == ".bz2":
        import bz2
        data = bz2.compress(data)
    return data


def check_pattern(pat):
    if not isinstance(pat, str):
        raise ClientError(400, "INVALID_FIELD", "track must be an array of glob strings")
    if not pat.strip() or "\x00" in pat:
        raise ClientError(400, "INVALID_FIELD", "invalid track pattern: %r" % pat)
    if pat.startswith("/") or pat.startswith("\\"):
        raise ClientError(400, "INVALID_FIELD", "track pattern must be relative: %s" % pat)
    parts = pat.replace("\\", "/").split("/")
    if any(p == ".." for p in parts):
        raise ClientError(400, "INVALID_FIELD", "track pattern must not escape working directory: %s" % pat)
    if all(p in ("", ".") for p in parts):
        raise ClientError(400, "INVALID_FIELD", "invalid track pattern: %s" % pat)


def check_path(path):
    if not path or "\x00" in path:
        raise ClientError(400, "INVALID_FIELD", "invalid file path: %r" % path)
    if path.startswith("/") or path.startswith("\\"):
        raise ClientError(400, "INVALID_FIELD", "file path must be relative: %s" % path)
    parts = path.replace("\\", "/").split("/")
    if any(p == ".." for p in parts):
        raise ClientError(400, "INVALID_FIELD", "file path must not escape working directory: %s" % path)
    if all(p in ("", ".") for p in parts):
        raise ClientError(400, "INVALID_FIELD", "invalid file path: %s" % path)


# ---------------------------------------------------------------- execution

def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def collect_tracked(root, patterns):
    result = {}
    base = glob.escape(root)
    for pat in patterns:
        try:
            matches = glob.glob(os.path.join(base, pat), recursive=True)
        except (OSError, ValueError, re_error):
            continue
        for m in matches:
            real = os.path.realpath(m)
            if not real.startswith(root + os.sep):
                continue
            if not os.path.isfile(real):
                continue
            rel = os.path.relpath(os.path.normpath(m), root).replace(os.sep, "/")
            if rel in result or rel.startswith("../"):
                continue
            try:
                with open(real, "rb") as fh:
                    data = fh.read()
            except OSError:
                continue
            result[rel] = data.decode("utf-8", errors="replace")
    return {k: result[k] for k in sorted(result)}


def prepare_workdir(files, snapshot=None):
    workdir = tempfile.mkdtemp(prefix="runner-")
    root = os.path.realpath(workdir)
    try:
        if snapshot is not None:
            restore_snapshot(root, snapshot)
        for rel, content in files.items():
            target = os.path.realpath(os.path.join(root, rel))
            if not (target == root or target.startswith(root + os.sep)):
                raise ClientError(400, "INVALID_FIELD", "file path escapes working directory: %s" % rel)
            parent = os.path.dirname(target)
            try:
                os.makedirs(parent, exist_ok=True)
                with open(target, "wb") as fh:
                    fh.write(content)
            except OSError as e:
                raise ClientError(400, "INVALID_FIELD", "cannot write file %s: %s" % (rel, e))
    except Exception:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
    return workdir, root


def _child_env(env):
    child_env = dict(os.environ)
    child_env.update(env)
    return child_env


def run(command, env, files, stdin, timeout, track=None, snapshot=None, capture=None):
    workdir, root = prepare_workdir(files, snapshot)
    try:
        res, duration = run_one(root, command, _child_env(env), stdin, timeout)
        payload = {"id": str(uuid.uuid4())}
        payload.update(res)
        payload["files"] = collect_tracked(root, track) if track else {}
        if capture is not None:
            capture.append(capture_snapshot(root))
        return payload, duration
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def run_chain(steps, env, files, stdin, timeout, track, continue_on_error,
              snapshot=None, capture=None):
    """Run validated steps in one shared working directory.

    Returns (payload, durations of executed commands)."""
    workdir, root = prepare_workdir(files, snapshot)
    try:
        child_env = _child_env(env)
        results = []
        cmd_durations = []
        failed = False
        overall_exit = 0
        any_timeout = False
        total = 0.0
        for i, step in enumerate(steps):
            if failed and not continue_on_error and not step["required"]:
                continue
            t = step["timeout"] if step["timeout"] is not None else timeout
            res, _ = run_one(root, step["cmd"], child_env, stdin if i == 0 else "", t)
            entry = {"cmd": step["cmd"]}
            entry.update(res)
            if step["required"]:
                entry["required"] = True
            results.append(entry)
            cmd_durations.append(res["duration"])
            total += res["duration"]
            if res["timed_out"]:
                any_timeout = True
            if res["exit_code"] != 0:
                if overall_exit == 0:
                    overall_exit = res["exit_code"]
                failed = True
        payload = {
            "id": str(uuid.uuid4()),
            "commands": results,
            "exit_code": overall_exit,
            "duration": round(total, 3),
            "timed_out": any_timeout,
            "files": collect_tracked(root, track) if track else {},
        }
        if capture is not None:
            capture.append(capture_snapshot(root))
        return payload, cmd_durations
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def run_one(root, command, child_env, stdin, timeout):
    shell = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"
    start = time.monotonic()
    proc = subprocess.Popen(
        [shell, "-c", command],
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
            # Grandchildren may hold pipes open; give up on further output.
            for s in (proc.stdout, proc.stderr):
                try:
                    s.close()
                except Exception:
                    pass
            proc.wait()
            out, err = b"", b""
    duration = time.monotonic() - start
    # Make sure no stray children of the group remain.
    if not timed_out:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass

    return {
        "stdout": (out or b"").decode("utf-8", errors="replace"),
        "stderr": (err or b"").decode("utf-8", errors="replace"),
        "exit_code": -1 if timed_out else proc.returncode,
        "duration": round(duration, 3),
        "timed_out": timed_out,
    }, duration


# ---------------------------------------------------------------- environments

ENV_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
CONCURRENCY_MODES = ("fork", "base", "never")


class Environment:
    def __init__(self, name, mode, snapshot):
        self.name = name
        self.mode = mode
        self.base = snapshot          # immutable initial state
        self.current = snapshot       # latest committed state
        self.exclusive = False        # an exclusive execution is running
        self.lock = threading.Lock()


class EnvironmentStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._envs = {}

    def create(self, name, mode, snapshot):
        with self._lock:
            if name in self._envs:
                raise ClientError(409, "ENVIRONMENT_EXISTS", "Environment already exists: %s" % name)
            self._envs[name] = Environment(name, mode, snapshot)

    def get(self, name):
        with self._lock:
            env = self._envs.get(name)
        if env is None:
            raise ClientError(404, "ENVIRONMENT_NOT_FOUND", "Environment not found")
        return env

    @staticmethod
    def acquire(env):
        """Return (snapshot, source, commit, holds_exclusive)."""
        with env.lock:
            if env.mode == "base":
                return env.base, "base", False, False
            if not env.exclusive:
                env.exclusive = True
                return env.current, "exclusive", True, True
            if env.mode == "never":
                raise ClientError(423, "ENVIRONMENT_LOCKED", "Environment is in use")
            return env.current, "current", True, False

    @staticmethod
    def release(env, holds_exclusive, new_snapshot=None):
        with env.lock:
            if new_snapshot is not None:
                env.current = new_snapshot
            if holds_exclusive:
                env.exclusive = False


ENVIRONMENTS = EnvironmentStore()


def snapshot_hash(snapshot):
    h = hashlib.sha256()
    for rel in sorted(snapshot["files"]):
        data, mode = snapshot["files"][rel]
        h.update(rel.encode("utf-8", "surrogateescape") + b"\0" + str(mode).encode() + b"\0")
        h.update(hashlib.sha256(data).digest())
    for d in snapshot["dirs"]:
        h.update(b"D" + d.encode("utf-8", "surrogateescape") + b"\0")
    return h.hexdigest()


def capture_snapshot(root):
    files, dirs = {}, []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = os.path.relpath(dirpath, root)
        if rel_dir != "." and not filenames and not dirnames:
            dirs.append(rel_dir.replace(os.sep, "/"))
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            if os.path.islink(full) or not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                with open(full, "rb") as fh:
                    data = fh.read()
                mode = os.stat(full).st_mode & 0o777
            except OSError:
                continue
            files[rel] = (data, mode)
    return {"files": files, "dirs": sorted(dirs)}


def restore_snapshot(root, snapshot):
    for d in snapshot["dirs"]:
        os.makedirs(os.path.join(root, d), exist_ok=True)
    for rel, (data, mode) in snapshot["files"].items():
        target = os.path.join(root, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as fh:
            fh.write(data)
        try:
            os.chmod(target, mode)
        except OSError:
            pass


def validate_environment_create(body):
    if not isinstance(body, dict):
        raise ClientError(400, "INVALID_REQUEST", "request body must be a JSON object")
    name = body.get("name")
    if name is None:
        raise ClientError(400, "INVALID_ENVIRONMENT", "Missing required field: name")
    if not isinstance(name, str) or not ENV_NAME_RE.match(name):
        raise ClientError(400, "INVALID_ENVIRONMENT", "Invalid environment name")
    mode = body.get("concurrency_mode")
    if mode is None:
        mode = "never"
    if not isinstance(mode, str) or mode not in CONCURRENCY_MODES:
        raise ClientError(400, "INVALID_ENVIRONMENT",
                          "concurrency_mode must be one of: fork, base, never")
    files = body.get("files")
    if files is None:
        files = {}
    if not isinstance(files, dict):
        raise ClientError(400, "INVALID_FIELD", "files must be an object")
    encoded = {}
    for k, v in files.items():
        check_path(k)
        encoded[k] = encode_file(k, v)
    return name, mode, encoded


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
        if self.command != "HEAD":
            self.wfile.write(data)

    def _error(self, status, code, message):
        self._send(status, {"error": message, "code": code})

    def _path(self):
        p = self.path.split("?", 1)[0]
        if len(p) > 1:
            p = p.rstrip("/")
        return p

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            return b""
        try:
            n = int(length)
        except ValueError:
            raise ClientError(400, "INVALID_REQUEST", "invalid Content-Length")
        if n < 0:
            raise ClientError(400, "INVALID_REQUEST", "invalid Content-Length")
        return self.rfile.read(n)

    def _dispatch(self, method):
        try:
            path = self._path()
            routes = {
                "/v1/execute": {"POST": self._execute},
                "/v1/environment": {"POST": self._create_environment},
                "/v1/stats/execution": {"GET": self._stats},
            }
            if path not in routes:
                # drain body to keep connection sane
                if method in ("POST", "PUT", "PATCH"):
                    self._read_body()
                raise ClientError(404, "NOT_FOUND", "no such endpoint: %s" % path)
            handler = routes[path].get(method)
            if handler is None:
                if method in ("POST", "PUT", "PATCH"):
                    self._read_body()
                raise ClientError(405, "METHOD_NOT_ALLOWED", "method %s not allowed on %s" % (method, path))
            handler()
        except ClientError as e:
            self._error(e.status, e.code, e.message)
        except Exception as e:  # pragma: no cover
            try:
                self._error(500, "INTERNAL_ERROR", "internal server error: %s" % e)
            except Exception:
                pass

    def _json_body(self):
        raw = self._read_body()
        if not raw.strip():
            raise ClientError(400, "INVALID_JSON", "request body is empty")
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            raise ClientError(400, "INVALID_JSON", "malformed JSON body: %s" % e)

    def _create_environment(self):
        body = self._json_body()
        name, mode, files = validate_environment_create(body)
        workdir, root = prepare_workdir(files)
        try:
            snapshot = capture_snapshot(root)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        ENVIRONMENTS.create(name, mode, snapshot)
        self._send(201, {
            "name": name,
            "concurrency_mode": mode,
            "files": {k: {"written_bytes": len(v)} for k, v in files.items()},
        })

    def _execute(self):
        body = self._json_body()
        (command, env, files, stdin, timeout, track,
         continue_on_error, force) = validate_execute(body)
        env_name = body.get("environment")
        if env_name is None or env_name == "":
            raise ClientError(400, "MISSING_ENVIRONMENT", "Missing required field: environment")
        if not isinstance(env_name, str) or not env_name.strip():
            raise ClientError(400, "INVALID_ENVIRONMENT", "environment must be a non-empty string")
        environment = ENVIRONMENTS.get(env_name)
        snapshot, source, commit, holds = ENVIRONMENTS.acquire(environment)
        new_snapshot = None
        try:
            key = cache_key(command, env, files, stdin, timeout, track, continue_on_error)
            key = hashlib.sha256(json.dumps(
                [key, env_name, environment.mode, source, snapshot_hash(snapshot)]
            ).encode("utf-8")).hexdigest()
            env_meta = {"name": env_name, "snapshot_source": source, "committed": commit}
            if not force:
                cached = CACHE.get(key)
                if cached is not None:
                    result, cached_snapshot = cached
                    if commit:
                        new_snapshot = cached_snapshot
                    result["id"] = str(uuid.uuid4())
                    result["cached"] = True
                    result["environment"] = env_meta
                    STATS.record_cache(True)
                    self._send(201, result)
                    return
            capture = []
            try:
                if isinstance(command, list):
                    result, cmd_durations = run_chain(command, env, files, stdin, timeout,
                                                      track, continue_on_error,
                                                      snapshot=snapshot, capture=capture)
                    STATS.record(result["duration"], len(command), cmd_durations)
                else:
                    result, duration = run(command, env, files, stdin, timeout, track,
                                           snapshot=snapshot, capture=capture)
                    STATS.record(result["duration"])
            except ClientError:
                raise
            except OSError as e:
                self._error(500, "EXECUTION_FAILED", "failed to start process: %s" % e)
                return
            if commit and capture:
                new_snapshot = capture[0]
            STATS.record_cache(False)
            result["cached"] = False
            result["environment"] = env_meta
            CACHE.put(key, (result, capture[0] if capture else None))
        finally:
            ENVIRONMENTS.release(environment, holds, new_snapshot)
        self._send(201, result)

    def _stats(self):
        self._send(200, STATS.snapshot())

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
    parser = argparse.ArgumentParser(description="Local runner API")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--address", type=str, default="0.0.0.0")
    args = parser.parse_args()
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((args.address, args.port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
