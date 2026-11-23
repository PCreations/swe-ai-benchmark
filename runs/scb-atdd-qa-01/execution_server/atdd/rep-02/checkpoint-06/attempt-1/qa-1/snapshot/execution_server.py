"""Tiny local runner HTTP API.

Endpoints:
  POST /v1/environment      create a named persistent environment
  POST /v1/execute          run a shell command inside a persistent environment
  GET  /v1/stats/execution  in-memory rollup stats of all runs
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
import re
import shutil
import signal
import stat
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
            cmd_total = self._cmd_total
            cmd_values = list(self._cmd_durations)
            hits, misses = self._hits, self._misses
        runs = len(values)
        lookups = hits + misses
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
            "cache": {
                "hits": hits if lookups else None,
                "misses": misses if lookups else None,
                "hit_rate": round(hits / lookups, 3) if lookups else None,
            },
        }


class ResultCache:
    """In-memory cache of execution results keyed by the normalized request."""

    def __init__(self):
        self._lock = threading.Lock()
        self._entries = {}

    @staticmethod
    def key(command, env, files, stdin, timeout, track, continue_on_error):
        material = json.dumps(
            {
                "command": command,
                "env": env,
                "files": {k: hashlib.sha256(v).hexdigest() for k, v in files.items()},
                "stdin": stdin,
                "timeout": timeout,
                "track": track,
                "continue_on_error": continue_on_error,
            },
            sort_keys=True,
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def get(self, key):
        with self._lock:
            entry = self._entries.get(key)
        return copy.deepcopy(entry) if entry is not None else None

    def put(self, key, result):
        with self._lock:
            self._entries[key] = copy.deepcopy(result)


CACHE = ResultCache()


STATS = Stats()


# ---------------------------------------------------------------- file encoding

COMPRESSIONS = {".gz": lambda d: gzip.compress(d, mtime=0), ".bz2": bz2.compress}
JSON_EXTS = {".json"}
YAML_EXTS = {".yaml", ".yml"}
JSONL_EXTS = {".jsonl", ".ndjson"}
TABLE_EXTS = {".csv": ",", ".tsv": "\t"}


def _file_error(name, msg):
    return ApiError(400, "INVALID_FILES", f"{name!r}: {msg}")


def _split_exts(name):
    """Return (base_extension, compression_extension) for a file name."""
    base = os.path.basename(name).lower()
    parts = base.split(".")
    suffixes = ["." + p for p in parts[1:]] if len(parts) > 1 else []
    if parts and parts[0] == "" and len(parts) == 2:
        suffixes = []  # dotfile like ".gz" without a stem
    compression = None
    if suffixes and suffixes[-1] in COMPRESSIONS:
        if len(suffixes) >= 2 and suffixes[-2] in COMPRESSIONS:
            raise _file_error(name, "multiple compression extensions are not allowed")
        compression = suffixes.pop()
    return (suffixes[-1] if suffixes else ""), compression


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, str)):
        return str(value)
    return json.dumps(value)


def _table(name, value, delimiter):
    if value == "" or value == [] or value == {}:
        return "\n"
    if isinstance(value, dict):
        if not all(isinstance(col, list) for col in value.values()):
            raise _file_error(name, "dict of columns must map names to arrays")
        columns = sorted(value)
        length = max((len(value[c]) for c in columns), default=0)
        rows = [
            [_cell(value[c][i]) if i < len(value[c]) else "" for c in columns]
            for i in range(length)
        ]
    elif isinstance(value, list):
        if not all(isinstance(row, dict) for row in value):
            raise _file_error(name, "list of rows must contain objects")
        columns = sorted({k for row in value for k in row})
        rows = [[_cell(row.get(c)) for c in columns] for row in value]
    else:
        raise _file_error(name, "tabular data must be a dict of columns or a list of rows")
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
    writer.writerow(columns)
    writer.writerows(rows)
    return buf.getvalue()


_YAML_PLAIN = re.compile(r"^[A-Za-z_/][A-Za-z0-9_ ./-]*$")
_YAML_RESERVED = {"true", "false", "yes", "no", "on", "off", "null", "y", "n", "~"}


def _yaml_scalar(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    s = str(value)
    if _YAML_PLAIN.match(s) and not s.endswith(" ") and s.lower() not in _YAML_RESERVED:
        return s
    return json.dumps(s)


def _yaml_lines(value, indent):
    pad = "  " * indent
    lines = []
    if isinstance(value, dict):
        for key, item in value.items():
            k = _yaml_scalar(str(key))
            if isinstance(item, (dict, list)) and item:
                lines.append(f"{pad}{k}:")
                lines.extend(_yaml_lines(item, indent + 1))
            else:
                lines.append(f"{pad}{k}: {_yaml_inline(item)}")
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, (dict, list)) and item:
                sub = _yaml_lines(item, indent + 1)
                first = sub[0][len(pad) + 2:]
                lines.append(f"{pad}- {first}")
                lines.extend(sub[1:])
            else:
                lines.append(f"{pad}- {_yaml_inline(item)}")
    else:
        lines.append(pad + _yaml_scalar(value))
    return lines


def _yaml_inline(value):
    if value == {}:
        return "{}"
    if value == []:
        return "[]"
    return _yaml_scalar(value)


def _to_yaml(value):
    try:
        import yaml  # type: ignore

        return yaml.safe_dump(value, default_flow_style=False, sort_keys=False, allow_unicode=True)
    except ImportError:
        if isinstance(value, (dict, list)) and value:
            return "\n".join(_yaml_lines(value, 0)) + "\n"
        return _yaml_inline(value) + "\n"


def encode_file(name, value):
    """Serialize a `files` entry to the bytes written on disk."""
    ext, compression = _split_exts(name)
    if ext in TABLE_EXTS and (not isinstance(value, str) or value == ""):
        text = _table(name, value, TABLE_EXTS[ext])
    elif isinstance(value, str):
        text = value
    elif ext in JSON_EXTS:
        text = json.dumps(value) + "\n"
    elif ext in YAML_EXTS:
        text = _to_yaml(value)
    elif ext in JSONL_EXTS:
        if isinstance(value, dict):
            if not all(isinstance(col, list) for col in value.values()):
                raise _file_error(name, "dict of columns must map names to arrays")
            columns = sorted(value)
            length = max((len(value[c]) for c in columns), default=0)
            value = [
                {c: (value[c][i] if i < len(value[c]) else None) for c in columns}
                for i in range(length)
            ]
        if not isinstance(value, list):
            raise _file_error(name, "JSON Lines content must be an array or a dict of columns")
        text = "".join(json.dumps(item) + "\n" for item in value)
    else:
        raise _file_error(name, "raw text files must have string content")
    data = text.encode("utf-8")
    if compression:
        data = COMPRESSIONS[compression](data)
    return data


# ---------------------------------------------------------------- validation

def _check_timeout(timeout, label):
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ApiError(400, "INVALID_TIMEOUT", f"{label} must be a positive number of seconds")
    return float(timeout)


def _validate_chain(items):
    """Return a list of {"cmd", "timeout" (float|None), "required" (bool)}."""
    if not items:
        raise ApiError(400, "INVALID_COMMAND", "'command' array must not be empty")
    steps = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            raise ApiError(400, "INVALID_COMMAND", f"command[{i}] must be an object")
        if "cmd" not in item:
            raise ApiError(400, "MISSING_COMMAND", f"command[{i}].cmd is required")
        cmd = item["cmd"]
        if not isinstance(cmd, str) or not cmd.strip():
            raise ApiError(400, "INVALID_COMMAND", f"command[{i}].cmd must be a non-empty string")
        timeout = item.get("timeout")
        if timeout is not None:
            timeout = _check_timeout(timeout, f"command[{i}].timeout")
        required = item.get("required", False)
        if required is None:
            required = False
        if not isinstance(required, bool):
            raise ApiError(400, "INVALID_REQUIRED", f"command[{i}].required must be a boolean")
        steps.append({"cmd": cmd, "timeout": timeout, "required": required})
    return steps


def _validate_files(files):
    if not isinstance(files, dict):
        raise ApiError(400, "INVALID_FILES", "'files' must be an object")
    for name in files:
        norm = os.path.normpath(name)
        if (
            not name
            or "\x00" in name
            or os.path.isabs(name)
            or norm == "."
            or norm == ".."
            or norm.startswith("../")
        ):
            raise ApiError(400, "INVALID_FILES", f"invalid file path: {name!r}")
    return {name: encode_file(name, value) for name, value in files.items()}


def _validate(payload):
    if not isinstance(payload, dict):
        raise ApiError(400, "INVALID_REQUEST", "request body must be a JSON object")

    if "command" not in payload:
        raise ApiError(400, "MISSING_COMMAND", "'command' is required")
    command = payload["command"]
    if isinstance(command, list):
        command = _validate_chain(command)
    elif not isinstance(command, str) or not command.strip():
        raise ApiError(
            400, "INVALID_COMMAND", "'command' must be a non-empty string or array of command objects"
        )

    continue_on_error = payload.get("continue_on_error", False)
    if continue_on_error is None:
        continue_on_error = False
    if not isinstance(continue_on_error, bool):
        raise ApiError(400, "INVALID_CONTINUE_ON_ERROR", "'continue_on_error' must be a boolean")

    force = payload.get("force", False)
    if force is None:
        force = False
    if not isinstance(force, bool):
        raise ApiError(400, "INVALID_FORCE", "'force' must be a boolean")

    env = payload.get("env", {})
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        raise ApiError(400, "INVALID_ENV", "'env' must be an object of string to string")

    files = _validate_files(payload.get("files", {}))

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
    timeout = _check_timeout(timeout, "'timeout'")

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

    return command, env, files, stdin, timeout, track, continue_on_error, force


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


def _prepare_workdir(files):
    workdir = tempfile.mkdtemp(prefix="exec-run-")
    try:
        for name, content in files.items():
            mode = None
            if isinstance(content, tuple):
                content, mode = content
            path = os.path.join(workdir, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(content)
            if mode is not None:
                os.chmod(path, mode)
    except BaseException:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
    return workdir


def _exec_one(command, workdir, child_env, stdin, timeout):
    """Run one shell command in workdir. Returns (result dict, raw duration)."""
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

    return {
        "stdout": (out or b"").decode("utf-8", errors="replace"),
        "stderr": (err or b"").decode("utf-8", errors="replace"),
        "exit_code": exit_code,
        "duration": round(duration, 3),
        "timed_out": timed_out,
    }, duration


def _child_env(env):
    child_env = dict(os.environ)
    child_env.update(env)
    return child_env


def run_command(command, env, files, stdin, timeout, track=None, on_finish=None):
    workdir = _prepare_workdir(files)
    try:
        res, duration = _exec_one(command, workdir, _child_env(env), stdin, timeout)
        result = {"id": str(uuid.uuid4())}
        result.update(res)
        if track:
            result["files"] = collect_tracked(workdir, track)
        if on_finish is not None:
            on_finish(workdir)
        return result, duration
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def run_chain(steps, env, files, stdin, default_timeout, track=None, continue_on_error=False,
              on_finish=None):
    """Run steps sequentially in one workdir.

    Returns (result dict, total raw duration, list of per-command raw durations).
    """
    workdir = _prepare_workdir(files)
    try:
        child_env = _child_env(env)
        commands = []
        durations = []
        failed = False
        first_stdin = True
        for step in steps:
            if failed and not continue_on_error and not step["required"]:
                continue
            timeout = step["timeout"] if step["timeout"] is not None else default_timeout
            res, duration = _exec_one(
                step["cmd"], workdir, child_env, stdin if first_stdin else "", timeout
            )
            first_stdin = False
            entry = {"cmd": step["cmd"]}
            entry.update(res)
            if step["required"]:
                entry["required"] = True
            commands.append(entry)
            durations.append(duration)
            if res["exit_code"] != 0 or res["timed_out"]:
                failed = True

        exit_code = next((c["exit_code"] for c in commands if c["exit_code"] != 0), 0)
        total = sum(durations)
        result = {
            "id": str(uuid.uuid4()),
            "commands": commands,
            "exit_code": exit_code,
            "duration": round(total, 3),
            "timed_out": any(c["timed_out"] for c in commands),
        }
        if track:
            result["files"] = collect_tracked(workdir, track)
        if on_finish is not None:
            on_finish(workdir)
        return result, total, durations
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------------- environments

CONCURRENCY_MODES = ("fork", "base", "never")


def _snapshot_dir(workdir):
    """Read a working directory into {relpath: (bytes, mode)} (regular files only)."""
    snap = {}
    for root, dirs, files in os.walk(workdir, followlinks=False):
        for fname in files:
            full = os.path.join(root, fname)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            try:
                with open(full, "rb") as fh:
                    data = fh.read()
            except OSError:
                continue
            rel = os.path.relpath(full, workdir).replace(os.sep, "/")
            snap[rel] = (data, stat.S_IMODE(st.st_mode))
    return snap


class Environment:
    def __init__(self, name, mode, files):
        self.name = name
        self.mode = mode
        self.base = {k: (v, 0o644) for k, v in files.items()}
        self.current = dict(self.base)
        self.base_digest = self._digest(self.base)
        self.current_digest = self.base_digest
        self.busy = False
        self.lock = threading.Lock()

    @staticmethod
    def _digest(snapshot):
        h = hashlib.sha256()
        for rel in sorted(snapshot):
            data, mode = snapshot[rel]
            h.update(rel.encode("utf-8", "surrogateescape") + b"\x00")
            h.update(f"{mode:o}\x00{len(data)}\x00".encode())
            h.update(data)
        return h.hexdigest()

    def state_digest(self):
        """Digest of the state an execution would start from right now.

        Raises 423 for a busy never-mode environment so cache hits respect the lock.
        """
        with self.lock:
            if self.mode == "base":
                return self.base_digest
            if self.busy and self.mode == "never":
                raise ApiError(423, "ENVIRONMENT_LOCKED", "Environment is in use")
            return self.current_digest

    def acquire(self):
        """Pick the snapshot to run from.

        Returns (snapshot files, snapshot_source, commit flag, holds_exclusive).
        """
        with self.lock:
            if self.mode == "base":
                return dict(self.base), "base", False, False, self.base_digest
            if not self.busy:
                self.busy = True
                return dict(self.current), "exclusive", True, True, self.current_digest
            if self.mode == "never":
                raise ApiError(423, "ENVIRONMENT_LOCKED", "Environment is in use")
            # fork: run from a copy of the current committed state
            return dict(self.current), "current", True, False, self.current_digest

    def finish(self, snapshot, exclusive):
        with self.lock:
            if snapshot is not None:
                self.current = snapshot
                self.current_digest = self._digest(snapshot)
            if exclusive:
                self.busy = False


class EnvironmentStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._envs = {}

    def create(self, payload):
        if not isinstance(payload, dict):
            raise ApiError(400, "INVALID_ENVIRONMENT", "request body must be a JSON object")
        name = payload.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ApiError(400, "INVALID_ENVIRONMENT", "'name' must be a non-empty string")
        if "\x00" in name or "/" in name:
            raise ApiError(400, "INVALID_ENVIRONMENT", f"invalid environment name: {name!r}")
        mode = payload.get("concurrency_mode", "never")
        if mode is None:
            mode = "never"
        if not isinstance(mode, str) or mode not in CONCURRENCY_MODES:
            raise ApiError(
                400, "INVALID_ENVIRONMENT", "'concurrency_mode' must be one of: fork, base, never"
            )
        files = payload.get("files", {})
        if files is None:
            files = {}
        files = _validate_files(files)
        env = Environment(name, mode, files)
        with self._lock:
            if name in self._envs:
                raise ApiError(404, "ENVIRONMENT_EXISTS", f"Environment already exists: {name}")
            self._envs[name] = env
        return {
            "name": name,
            "concurrency_mode": mode,
            "files": {k: {"written_bytes": len(v)} for k, v in files.items()},
        }

    def get(self, name):
        with self._lock:
            env = self._envs.get(name)
        if env is None:
            raise ApiError(404, "ENVIRONMENT_NOT_FOUND", "Environment not found")
        return env


ENVIRONMENTS = EnvironmentStore()


def _environment_name(payload):
    if "environment" not in payload or payload["environment"] is None:
        raise ApiError(400, "MISSING_ENVIRONMENT", "Missing required field: environment")
    name = payload["environment"]
    if not isinstance(name, str):
        raise ApiError(400, "INVALID_ENVIRONMENT", "'environment' must be a string")
    if not name.strip():
        raise ApiError(400, "MISSING_ENVIRONMENT", "Missing required field: environment")
    return name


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
            elif path == "/v1/environment":
                if method != "POST":
                    self._read_body()
                    raise ApiError(405, "METHOD_NOT_ALLOWED", f"{method} not allowed on {path}")
                self._send(201, ENVIRONMENTS.create(self._read_json()))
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

    def _read_json(self):
        raw = self._read_body()
        if not raw.strip():
            raise ApiError(400, "INVALID_JSON", "request body is empty")
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "INVALID_JSON", "request body is not valid JSON")

    def _handle_execute(self):
        payload = self._read_json()
        command, env, files, stdin, timeout, track, continue_on_error, force = _validate(payload)
        environment = ENVIRONMENTS.get(_environment_name(payload))
        # The cache key includes the environment and the digest of the state the
        # execution starts from, so results are reused only for identical inputs.
        cacheable = True
        base_key = ResultCache.key(command, env, files, stdin, timeout, track, continue_on_error)
        state = environment.state_digest()
        key = hashlib.sha256(
            f"{environment.name}\x00{state}\x00{base_key}".encode("utf-8")
        ).hexdigest()
        if cacheable and not force:
            cached = CACHE.get(key)
            if cached is not None:
                STATS.record_cache(hit=True)
                cached["id"] = str(uuid.uuid4())
                cached["cached"] = True
                self._send(201, cached)
                return
        snapshot, source, commit, exclusive, start_state = environment.acquire()
        if start_state != state:
            # state changed between the cache lookup and acquisition
            key = hashlib.sha256(
                f"{environment.name}\x00{start_state}\x00{base_key}".encode("utf-8")
            ).hexdigest()
        workfiles = dict(snapshot)
        workfiles.update(files)
        captured = {}

        def on_finish(workdir):
            if commit:
                captured["snapshot"] = _snapshot_dir(workdir)

        try:
            if isinstance(command, list):
                result, duration, cmd_durations = run_chain(
                    command, env, workfiles, stdin, timeout, track, continue_on_error,
                    on_finish=on_finish,
                )
                STATS.record(duration, len(command), cmd_durations)
            else:
                result, duration = run_command(
                    command, env, workfiles, stdin, timeout, track, on_finish=on_finish
                )
                STATS.record(duration)
        except OSError as exc:
            raise ApiError(500, "EXECUTION_FAILED", f"failed to run command: {exc}")
        finally:
            environment.finish(captured.get("snapshot"), exclusive)
        result["environment"] = {
            "name": environment.name,
            "snapshot_source": source,
            "committed": "snapshot" in captured,
        }
        STATS.record_cache(hit=False)
        result["cached"] = False
        if cacheable:
            CACHE.put(key, result)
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
