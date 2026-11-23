"""Environment toolpacks: upload validation, sandboxed tool execution and
in-memory working-directory (WD) state tracking."""
import atexit
import base64
import binascii
import hashlib
import io
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import zipfile

MAX_ARCHIVE = 10 * 1024 * 1024
MAX_MANIFEST = 50 * 1024
MAX_UNCOMPRESSED = 64 * 1024 * 1024
TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
FUNC_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MODE_RE = re.compile(r"^0?[0-7]{3,4}$")
DEFAULT_TIMEOUT_MS = 5000
MEM_LIMIT = 256 * 1024 * 1024

MAX_CALL_CONTENT = 512 * 1024
MAX_WD_BYTES = 10 * 1024 * 1024
MAX_WD_FILES = 2000
MAX_PATH_LEN = 200
MAX_DEPTH = 12
MAX_LOG = 500
MAX_STDERR = 500
TIMEOUT_EXIT = 213
BADOUT_EXIT = 214

STORAGE_ROOT = tempfile.mkdtemp(prefix="toolpacks-")
atexit.register(shutil.rmtree, STORAGE_ROOT, True)


class PackError(Exception):
    def __init__(self, status, code, message, field_path=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.field_path = field_path


def _bad_manifest(msg, path=None):
    return PackError(422, "INVALID_MANIFEST", msg, path)


def _bad_input(msg, path=None):
    return PackError(400, "INVALID_INPUT", msg, path)


def safe_rel_path(p):
    """Return True if p is a clean relative '/'-separated path inside a root."""
    if not isinstance(p, str) or not p or len(p) > 200:
        return False
    if p.startswith("/") or "\\" in p or "\x00" in p:
        return False
    parts = p.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            return False
    return True


# ---------------------------------------------------------------- upload

def load_toolpack(body):
    """Validate a ZIP archive; return dict(manifest, files, manifest_bytes)."""
    if not body:
        raise _bad_input("request body must be a non-empty ZIP archive")
    if len(body) > MAX_ARCHIVE:
        raise _bad_input("archive must be at most 10 MB")
    try:
        zf = zipfile.ZipFile(io.BytesIO(body))
        infos = zf.infolist()
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, OSError):
        raise PackError(415, "UNSUPPORTED_MEDIA_TYPE", "body must be a ZIP archive")
    total = 0
    files = {}
    modes = {}
    for info in infos:
        name = info.filename
        if name.endswith("/"):
            continue
        if name.startswith("./"):
            name = name[2:]
        if not safe_rel_path(name):
            raise _bad_input("archive entry has an invalid path: %r" % info.filename)
        total += info.file_size
        if total > MAX_UNCOMPRESSED:
            raise _bad_input("archive contents are too large")
        try:
            data = zf.read(info)
        except Exception:
            raise _bad_input("archive entry could not be read: %r" % info.filename)
        files[name] = data
        modes[name] = (info.external_attr >> 16) & 0o777
    if "manifest.json" not in files:
        raise _bad_input("manifest.json is missing", "manifest.json")
    mbytes = files["manifest.json"]
    if len(mbytes) > MAX_MANIFEST:
        raise _bad_input("manifest.json must be at most 50 KB", "manifest.json")
    try:
        manifest = json.loads(mbytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _bad_manifest("manifest.json must be valid UTF-8 JSON")
    tools = validate_manifest(manifest)
    for tname, t in tools.items():
        if t["file"] not in files:
            raise _bad_input("entrypoint file '%s' is missing from the archive" % t["file"],
                             "tools.%s.entrypoint" % tname)
    return {"manifest": manifest, "tools": tools, "files": files, "modes": modes,
            "manifest_sha256": hashlib.sha256(mbytes).hexdigest()}


def validate_manifest(m):
    if not isinstance(m, dict):
        raise _bad_manifest("manifest must be a JSON object")
    for k in m:
        if k != "tools":
            raise _bad_manifest("unknown field '%s'" % k, k)
    if "tools" not in m:
        raise _bad_manifest("tools is required", "tools")
    tools = m["tools"]
    if not isinstance(tools, dict):
        raise _bad_manifest("tools must be an object", "tools")
    if not 1 <= len(tools) <= 100:
        raise _bad_manifest("tools must contain between 1 and 100 entries", "tools")
    out = {}
    for name, spec in tools.items():
        base = "tools.%s" % name
        if not TOOL_NAME_RE.match(name):
            raise _bad_manifest("tool name must match [A-Za-z0-9_]{1,64}", base)
        if not isinstance(spec, dict):
            raise _bad_manifest("tool definition must be an object", base)
        for k in spec:
            if k not in ("runtime", "entrypoint", "timeout_ms"):
                raise _bad_manifest("unknown field '%s'" % k, "%s.%s" % (base, k))
        rt = spec.get("runtime")
        if rt not in ("python", "bash"):
            raise _bad_manifest("runtime must be one of python, bash", base + ".runtime")
        ep = spec.get("entrypoint")
        if not isinstance(ep, str) or not ep:
            raise _bad_manifest("entrypoint must be a non-empty string", base + ".entrypoint")
        func = None
        if rt == "python":
            if ep.count("::") != 1:
                raise _bad_manifest("python entrypoint must be '<file>::<function>'",
                                    base + ".entrypoint")
            path, func = ep.split("::")
            if not FUNC_RE.match(func):
                raise _bad_manifest("invalid python function name", base + ".entrypoint")
        else:
            if "::" in ep:
                raise _bad_manifest("bash entrypoint must be a script path",
                                    base + ".entrypoint")
            path = ep
        if path.startswith("./"):
            path = path[2:]
        if not safe_rel_path(path):
            raise _bad_manifest("entrypoint path must be a relative path inside the archive",
                                base + ".entrypoint")
        tmo = spec.get("timeout_ms", None)
        if tmo is None:
            tmo = DEFAULT_TIMEOUT_MS
        else:
            if isinstance(tmo, float) and tmo.is_integer():
                tmo = int(tmo)
            if not isinstance(tmo, int) or isinstance(tmo, bool) or not 100 <= tmo <= 60000:
                raise _bad_manifest("timeout_ms must be an integer in 100..60000",
                                    base + ".timeout_ms")
        out[name] = {"runtime": rt, "file": path, "function": func, "timeout_ms": tmo}
    return out


def store_toolpack(pack, env_name, version):
    """Materialize the toolpack files on disk; return the directory."""
    d = tempfile.mkdtemp(prefix="v%d-" % version, dir=STORAGE_ROOT)
    for name, data in pack["files"].items():
        full = os.path.join(d, *name.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as fh:
            fh.write(data)
        mode = pack["modes"].get(name) or 0o644
        os.chmod(full, (mode | 0o600) & 0o777)
    return d


# ---------------------------------------------------------------- WD state

class WD:
    """Immutable-ish snapshot of a working directory (files + dirs)."""
    __slots__ = ("files", "dirs")

    def __init__(self, files=None, dirs=None):
        self.files = dict(files or {})
        self.dirs = set(dirs or ())

    def copy(self):
        return WD(self.files, self.dirs)

    def total_bytes(self):
        return sum(len(b) for b in self.files.values())

    def after_hash(self):
        h = hashlib.sha256()
        for p in sorted(self.files):
            h.update(p.encode("utf-8") + b"\n" +
                     hashlib.sha256(self.files[p]).hexdigest().encode("ascii") + b"\n")
        return h.hexdigest()

    def listing(self):
        return [{"path": p, "bytes": len(self.files[p])} for p in sorted(self.files)]

    def materialize(self, root):
        for d in sorted(self.dirs):
            os.makedirs(os.path.join(root, *d.split("/")), exist_ok=True)
        for p, data in self.files.items():
            full = os.path.join(root, *p.split("/"))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as fh:
                fh.write(data)


def norm_path(p):
    """Normalize a relative WD path; None if invalid/escaping."""
    if not isinstance(p, str) or not p or "\x00" in p or "\\" in p:
        return None
    if p.startswith("/"):
        return None
    parts = []
    for part in p.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            return None
        parts.append(part)
    if not parts:
        return None
    return "/".join(parts)


class OpInvalid(Exception):
    pass


class OpFailed(Exception):
    pass


class LimitExceeded(Exception):
    def __init__(self, message, field):
        super().__init__(message)
        self.field = field


def _parents(path):
    parts = path.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def _check_path_limits(path, is_dir, field):
    if len(path) > MAX_PATH_LEN:
        raise LimitExceeded("path length exceeds %d" % MAX_PATH_LEN, field)
    depth = path.count("/") + (1 if is_dir else 0)
    if depth > MAX_DEPTH:
        raise LimitExceeded("directory depth exceeds %d" % MAX_DEPTH, field)


def _ensure_parents(wd, path):
    for par in _parents(path):
        if par in wd.files:
            raise OpFailed("parent '%s' is a file" % par)
        wd.dirs.add(par)


def _get_path(op, key):
    raw = op.get(key)
    if not isinstance(raw, str):
        raise OpInvalid("%s must be a string" % key)
    p = norm_path(raw)
    if p is None:
        raise OpInvalid("%s '%s' is not a valid relative path" % (key, raw))
    return p


def apply_fs_ops(wd, ops, prefix):
    """Apply ops to a copy of wd. Returns new WD. Raises OpInvalid / OpFailed /
    LimitExceeded."""
    if not isinstance(ops, list):
        raise OpInvalid("fs_ops must be an array")
    new = wd.copy()
    content_total = 0
    for i, op in enumerate(ops):
        fp = "%s.fs_ops[%d]" % (prefix, i)
        if not isinstance(op, dict):
            raise OpInvalid("fs_ops[%d] must be an object" % i)
        kind = op.get("op")
        if "mode" in op and op["mode"] is not None:
            if not isinstance(op["mode"], str) or not MODE_RE.match(op["mode"]):
                raise OpInvalid("fs_ops[%d].mode is invalid" % i)
        if kind == "write":
            path = _get_path(op, "path")
            b64 = op.get("content_b64")
            if not isinstance(b64, str):
                raise OpInvalid("fs_ops[%d].content_b64 must be a string" % i)
            try:
                data = base64.b64decode(b64, validate=True)
            except (binascii.Error, ValueError):
                raise OpInvalid("fs_ops[%d].content_b64 is not valid base64" % i)
            content_total += len(data)
            if content_total > MAX_CALL_CONTENT:
                raise LimitExceeded("decoded content per tool call exceeds 512 KB",
                                    fp + ".content_b64")
            _check_path_limits(path, False, fp + ".path")
            if path in new.dirs:
                raise OpFailed("'%s' is a directory" % path)
            _ensure_parents(new, path)
            new.files[path] = data
            if len(new.files) > MAX_WD_FILES:
                raise LimitExceeded("working directory file count exceeds %d" % MAX_WD_FILES,
                                    fp + ".path")
            if new.total_bytes() > MAX_WD_BYTES:
                raise LimitExceeded("working directory size exceeds 10 MB",
                                    fp + ".content_b64")
        elif kind == "mkdir":
            path = _get_path(op, "path")
            _check_path_limits(path, True, fp + ".path")
            if path in new.files:
                raise OpFailed("'%s' exists and is a file" % path)
            _ensure_parents(new, path)
            new.dirs.add(path)
        elif kind == "rm":
            path = _get_path(op, "path")
            if path in new.files:
                del new.files[path]
            elif path in new.dirs:
                pre = path + "/"
                new.dirs = {d for d in new.dirs if d != path and not d.startswith(pre)}
                for f in [f for f in new.files if f.startswith(pre)]:
                    del new.files[f]
            else:
                raise OpFailed("'%s' does not exist" % path)
        elif kind == "mv":
            src = _get_path(op, "src")
            dst = _get_path(op, "dst")
            if src == dst:
                if src not in new.files and src not in new.dirs:
                    raise OpFailed("'%s' does not exist" % src)
                continue
            if src in new.files:
                _check_path_limits(dst, False, fp + ".dst")
                if dst in new.dirs:
                    raise OpFailed("destination '%s' is a directory" % dst)
                data = new.files.pop(src)
                _ensure_parents(new, dst)
                new.files[dst] = data
            elif src in new.dirs:
                if dst in new.files or dst in new.dirs:
                    raise OpFailed("destination '%s' already exists" % dst)
                if dst.startswith(src + "/"):
                    raise OpFailed("cannot move a directory into itself")
                pre = src + "/"
                _check_path_limits(dst, True, fp + ".dst")
                _ensure_parents(new, dst)
                moved_dirs = {d for d in new.dirs if d == src or d.startswith(pre)}
                moved_files = {f: b for f, b in new.files.items() if f.startswith(pre)}
                new.dirs -= moved_dirs
                for f in moved_files:
                    del new.files[f]
                for d in moved_dirs:
                    nd = dst + d[len(src):]
                    _check_path_limits(nd, True, fp + ".dst")
                    new.dirs.add(nd)
                for f, b in moved_files.items():
                    nf = dst + f[len(src):]
                    _check_path_limits(nf, False, fp + ".dst")
                    new.files[nf] = b
            else:
                raise OpFailed("'%s' does not exist" % src)
        else:
            raise OpInvalid("fs_ops[%d].op must be one of write, mkdir, rm, mv" % i)
    return new


# ---------------------------------------------------------------- execution

PY_RUNNER = r'''
import sys, os, json, signal
def _tmo(*a):
    os._exit(%(TIMEOUT)d)
def main():
    tpdir, rel, func, tmo_ms = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
    data = sys.stdin.buffer.read().decode("utf-8", "replace")
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    sys.stdout = sys.stderr
    try:
        import socket
        def _nonet(*a, **k):
            raise OSError("network access is disabled")
        socket.socket.connect = _nonet
        socket.socket.connect_ex = _nonet
        socket.socket.sendto = _nonet
        socket.create_connection = _nonet
        socket.getaddrinfo = _nonet
    except Exception:
        pass
    path = os.path.join(tpdir, *rel.split("/"))
    sys.path.insert(0, os.path.dirname(path))
    signal.signal(signal.SIGALRM, _tmo)
    signal.setitimer(signal.ITIMER_REAL, tmo_ms / 1000.0)
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("_toolpack_tool", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        fn = getattr(mod, func)
        res = fn(data)
    except BaseException as e:
        signal.setitimer(signal.ITIMER_REAL, 0)
        sys.stderr.write("%%s: %%s\n" %% (type(e).__name__, e))
        sys.stderr.flush()
        os._exit(1)
    signal.setitimer(signal.ITIMER_REAL, 0)
    try:
        text = json.dumps(res)
    except Exception as e:
        sys.stderr.write("return value is not JSON serializable: %%s\n" %% e)
        sys.stderr.flush()
        os._exit(%(BADOUT)d)
    out.write(text)
    out.flush()
    sys.stderr.flush()
    os._exit(0)
main()
''' % {"TIMEOUT": TIMEOUT_EXIT, "BADOUT": BADOUT_EXIT}


def _limits(cpu_seconds):
    def fn():
        try:
            import resource
            try:
                resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 1))
            except (ValueError, OSError):
                pass
            for lim in ("RLIMIT_AS", "RLIMIT_DATA"):
                r = getattr(resource, lim, None)
                if r is None:
                    continue
                try:
                    resource.setrlimit(r, (MEM_LIMIT, MEM_LIMIT))
                except (ValueError, OSError):
                    pass
            try:
                resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            except (ValueError, OSError):
                pass
        except Exception:
            pass
    return fn


def _run_process(argv, cwd, stdin_bytes, timeout_ms, wall_grace):
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": cwd, "LANG": "C.UTF-8",
           "LC_ALL": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8",
           "no_proxy": "*", "NO_PROXY": "*"}
    cpu = max(1, int(math.ceil(timeout_ms / 1000.0)))
    start = time.monotonic()
    proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env, start_new_session=True,
                            preexec_fn=_limits(cpu), close_fds=True)
    timed_out = False
    try:
        out, err = proc.communicate(stdin_bytes, timeout=timeout_ms / 1000.0 + wall_grace)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        out, err = proc.communicate()
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    elapsed = int(round((time.monotonic() - start) * 1000))
    rc = proc.returncode
    if rc is not None and rc < 0 and -rc in (signal.SIGXCPU, signal.SIGKILL):
        if -rc == signal.SIGXCPU or timed_out:
            timed_out = True
    return timed_out, rc, out, err, elapsed


def _truncate(s, n):
    if s is None:
        return ""
    return s if len(s) <= n else s[:n]


def run_tool(tool, tpdir, args_raw, wd):
    """Run one tool against a materialized copy of wd. Returns a dict with
    keys timed_out, exit_code, stdout, stderr, runtime_ms."""
    cwd = tempfile.mkdtemp(prefix="wd-", dir=STORAGE_ROOT)
    try:
        wd.materialize(cwd)
        data = (args_raw or "").encode("utf-8")
        if tool["runtime"] == "python":
            argv = [sys.executable, "-I", "-c", PY_RUNNER, tpdir, tool["file"],
                    tool["function"], str(tool["timeout_ms"])]
            grace = 2.0
        else:
            script = os.path.join(tpdir, *tool["file"].split("/"))
            argv = ["/bin/bash", script]
            grace = 0.05
        try:
            timed_out, rc, out, err, ms = _run_process(argv, cwd, data, tool["timeout_ms"],
                                                       grace)
        except OSError as e:
            return {"timed_out": False, "exit_code": None, "stdout": b"",
                    "stderr": "failed to start tool: %s" % e, "runtime_ms": 0}
        if rc == TIMEOUT_EXIT and tool["runtime"] == "python":
            timed_out = True
        return {"timed_out": timed_out, "exit_code": rc, "stdout": out,
                "stderr": err.decode("utf-8", "replace"), "runtime_ms": ms}
    finally:
        shutil.rmtree(cwd, ignore_errors=True)


def execute_steps(traj, calls, step_indices, wd, pack):
    """Execute tool calls for the given assistant step indices in order.

    pack: dict(tools=..., dir=...). Returns (states, logs, wd) where states maps
    step_index -> WD snapshot. Raises LimitExceeded (with a field path)."""
    by_step = {}
    for c in calls:
        by_step.setdefault(c["step_index"], []).append(c)
    states = {}
    logs = []
    for si in step_indices:
        for ci, call in enumerate(by_step.get(si, ())):
            entry = {"step_index": si, "call_index": ci, "tool": call["name"],
                     "status": "ok", "exit_code": None, "runtime_ms": None,
                     "stderr": "", "log": ""}
            logs.append(entry)
            tool = pack["tools"].get(call["name"])
            if tool is None:
                entry["status"] = "not_found"
                break
            r = run_tool(tool, pack["dir"], call["args_raw"], wd)
            entry["runtime_ms"] = r["runtime_ms"]
            entry["stderr"] = _truncate(r["stderr"], MAX_STDERR)
            if r["timed_out"]:
                entry["status"] = "timeout"
                entry["exit_code"] = None
                break
            entry["exit_code"] = r["exit_code"]
            if r["exit_code"] == BADOUT_EXIT and tool["runtime"] == "python":
                entry["status"] = "invalid_output"
                break
            if r["exit_code"] != 0:
                entry["status"] = "error"
                break
            try:
                obj = json.loads(r["stdout"].decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError):
                obj = None
            if not isinstance(obj, dict) or not isinstance(obj.get("fs_ops"), list):
                entry["status"] = "invalid_output"
                break
            lg = obj.get("log")
            if isinstance(lg, str):
                entry["log"] = _truncate(lg, MAX_LOG)
            elif lg is not None:
                entry["status"] = "invalid_output"
                break
            prefix = "exec[%d][%d]" % (si, ci)
            try:
                wd = apply_fs_ops(wd, obj["fs_ops"], prefix)
            except OpInvalid as e:
                entry["status"] = "invalid_output"
                entry["stderr"] = _truncate(str(e), MAX_STDERR)
                break
            except OpFailed as e:
                entry["status"] = "error"
                entry["stderr"] = _truncate(str(e), MAX_STDERR)
                break
        states[si] = wd
    return states, logs, wd
