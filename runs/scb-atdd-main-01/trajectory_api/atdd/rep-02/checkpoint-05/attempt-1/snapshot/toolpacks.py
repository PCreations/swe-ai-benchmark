"""Environment toolpacks: upload validation, sandboxed tool execution, WD state."""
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
MAX_TOOLS = 100
TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
FUNC_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DEFAULT_TIMEOUT_MS = 5000
MEMORY_LIMIT = 256 * 1024 * 1024
TIMEOUT_GRACE_S = 0.15

MAX_CALL_CONTENT = 512 * 1024
MAX_WD_BYTES = 10 * 1024 * 1024
MAX_WD_FILES = 2000
MAX_PATH_LEN = 200
MAX_DEPTH = 12
MAX_STDERR = 500
MAX_LOG = 500

_TP_ROOT = None


class ManifestError(Exception):
    pass


class UploadError(Exception):
    pass


class LimitError(Exception):
    """A resource limit was exceeded; field is relative to the call (e.g. fs_ops[0].path)."""

    def __init__(self, message, field):
        super().__init__(message)
        self.field = field


class OpError(Exception):
    def __init__(self, message, status="error"):
        super().__init__(message)
        self.status = status


def _tp_root():
    global _TP_ROOT
    if _TP_ROOT is None:
        _TP_ROOT = tempfile.mkdtemp(prefix="toolpacks-")
        atexit.register(shutil.rmtree, _TP_ROOT, True)
    return _TP_ROOT


def safe_rel_path(p):
    """Return True if p is a safe relative zip/manifest path."""
    if not isinstance(p, str) or not p or len(p) > 200:
        return False
    if p.startswith("/") or "\\" in p or "\0" in p:
        return False
    parts = p.split("/")
    return all(part not in ("", ".", "..") for part in parts)


# ------------------------------------------------------------------ upload

def parse_toolpack(data):
    """Validate a toolpack ZIP. Returns dict with tools, files, manifest_sha256.

    Raises UploadError (400), ManifestError (422) or zipfile.BadZipFile (415).
    """
    if len(data) > MAX_ARCHIVE:
        raise UploadError("archive must be at most 10 MB")
    zf = zipfile.ZipFile(io.BytesIO(data))
    infos = zf.infolist()
    total = 0
    for info in infos:
        total += info.file_size
        if total > MAX_UNCOMPRESSED:
            raise UploadError("archive uncompressed contents are too large")
    try:
        minfo = zf.getinfo("manifest.json")
    except KeyError:
        raise UploadError("manifest.json is missing from the archive")
    if minfo.file_size > MAX_MANIFEST:
        raise UploadError("manifest.json must be at most 50 KB")
    try:
        mbytes = zf.read(minfo)
    except Exception:
        raise UploadError("manifest.json could not be read")
    if len(mbytes) > MAX_MANIFEST:
        raise UploadError("manifest.json must be at most 50 KB")
    try:
        manifest = json.loads(mbytes.decode("utf-8"),
                              parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    except (ValueError, UnicodeDecodeError):
        raise ManifestError("manifest.json is not valid UTF-8 JSON")
    if not isinstance(manifest, dict):
        raise ManifestError("manifest must be a JSON object")
    for k in manifest:
        if k != "tools":
            raise ManifestError("unknown manifest field: %s" % k)
    tools = manifest.get("tools")
    if not isinstance(tools, dict):
        raise ManifestError("tools must be an object")
    if not 1 <= len(tools) <= MAX_TOOLS:
        raise ManifestError("tools must contain between 1 and 100 entries")

    files = {}
    for info in infos:
        if info.is_dir():
            continue
        files[info.filename] = info

    out = {}
    for name, spec in tools.items():
        if not TOOL_NAME_RE.match(name):
            raise ManifestError("invalid tool name: %r" % name)
        if not isinstance(spec, dict):
            raise ManifestError("tools.%s must be an object" % name)
        for k in spec:
            if k not in ("runtime", "entrypoint", "timeout_ms"):
                raise ManifestError("unknown field tools.%s.%s" % (name, k))
        runtime = spec.get("runtime")
        if runtime not in ("python", "bash"):
            raise ManifestError("tools.%s.runtime must be python or bash" % name)
        ep = spec.get("entrypoint")
        if not isinstance(ep, str) or not ep:
            raise ManifestError("tools.%s.entrypoint must be a non-empty string" % name)
        func = None
        if runtime == "python":
            if ep.count("::") != 1:
                raise ManifestError("tools.%s.entrypoint must be <file.py>::<function>" % name)
            path, func = ep.split("::")
            if not FUNC_RE.match(func):
                raise ManifestError("tools.%s.entrypoint has an invalid function name" % name)
        else:
            if "::" in ep:
                raise ManifestError("tools.%s.entrypoint must be a script path" % name)
            path = ep
        if not safe_rel_path(path):
            raise ManifestError("tools.%s.entrypoint path is invalid" % name)
        timeout = spec.get("timeout_ms", DEFAULT_TIMEOUT_MS)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 100 <= timeout <= 60000:
            raise ManifestError("tools.%s.timeout_ms must be an integer in 100..60000" % name)
        if path not in files:
            raise UploadError("entrypoint file %s for tool %s is missing from the archive"
                              % (path, name))
        out[name] = {"runtime": runtime, "path": path, "function": func, "timeout_ms": timeout}
    return {"zip": zf, "files": files, "tools": out,
            "manifest_sha256": hashlib.sha256(mbytes).hexdigest()}


def extract_toolpack(parsed, env, version):
    """Extract safe archive members to a private directory; return its path."""
    root = tempfile.mkdtemp(prefix="v%d-" % version, dir=_tp_root())
    zf = parsed["zip"]
    bash_paths = {t["path"] for t in parsed["tools"].values() if t["runtime"] == "bash"}
    for name, info in parsed["files"].items():
        if not safe_rel_path(name):
            continue
        dest = os.path.join(root, *name.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(zf.read(info))
        mode = (info.external_attr >> 16) & 0o777
        if name in bash_paths:
            mode = (mode or 0o644) | 0o500
        os.chmod(dest, (mode or 0o644) | 0o400)
    return root


# ------------------------------------------------------------------ WD state

EMPTY_STATE = ({}, frozenset())


def state_hash(files):
    h = hashlib.sha256()
    for p in sorted(files):
        h.update(p.encode("utf-8") + b"\n" + hashlib.sha256(files[p]).hexdigest().encode() + b"\n")
    return h.hexdigest()


def state_listing(files):
    return [{"path": p, "bytes": len(files[p])} for p in sorted(files)]


def _norm_path(p, field):
    if not isinstance(p, str) or not p:
        raise OpError("%s must be a non-empty string" % field, "invalid_output")
    if p.startswith("/") or "\\" in p or "\0" in p:
        raise OpError("%s must be a relative path inside the working directory" % field)
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if any(x == ".." for x in parts):
        raise OpError("%s must not escape the working directory" % field)
    if not parts:
        raise OpError("%s must not refer to the working directory root" % field)
    norm = "/".join(parts)
    return norm, parts


def _check_path_limits(norm, parts, is_dir, field):
    if len(norm) > MAX_PATH_LEN:
        raise LimitError("path length must be at most %d" % MAX_PATH_LEN, field)
    depth = len(parts) if is_dir else len(parts) - 1
    if depth > MAX_DEPTH:
        raise LimitError("directory depth must be at most %d" % MAX_DEPTH, field)


def _parents(parts):
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def _check_mode(op, i):
    if "mode" in op and op["mode"] is not None:
        m = op["mode"]
        if not isinstance(m, str) or not re.fullmatch(r"0?[0-7]{3}", m):
            raise OpError("fs_ops[%d].mode must be an octal string like 0644" % i, "invalid_output")


def apply_ops(state, ops):
    """Apply fs_ops to an immutable state; return the new state.

    Raises OpError (call fails, state unchanged) or LimitError.
    """
    files = dict(state[0])
    dirs = set(state[1])
    written = 0

    def ensure_parents(parts, field):
        for d in _parents(parts):
            if d in files:
                raise OpError("%s: parent %s is a file" % (field, d))
            dirs.add(d)

    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            raise OpError("fs_ops[%d] must be an object" % i, "invalid_output")
        kind = op.get("op")
        if kind == "write":
            norm, parts = _norm_path(op.get("path"), "fs_ops[%d].path" % i)
            _check_mode(op, i)
            b64 = op.get("content_b64")
            if not isinstance(b64, str):
                raise OpError("fs_ops[%d].content_b64 must be a string" % i, "invalid_output")
            if len(b64) > 4 * math.ceil((MAX_CALL_CONTENT - written + 3) / 3) + 8:
                raise LimitError("decoded content per tool call must be at most 512 KB",
                                 "fs_ops[%d].content_b64" % i)
            try:
                content = base64.b64decode(b64, validate=True)
            except (binascii.Error, ValueError):
                raise OpError("fs_ops[%d].content_b64 is not valid base64" % i, "invalid_output")
            written += len(content)
            if written > MAX_CALL_CONTENT:
                raise LimitError("decoded content per tool call must be at most 512 KB",
                                 "fs_ops[%d].content_b64" % i)
            _check_path_limits(norm, parts, False, "fs_ops[%d].path" % i)
            if norm in dirs:
                raise OpError("fs_ops[%d].path is a directory" % i)
            ensure_parents(parts, "fs_ops[%d].path" % i)
            files[norm] = content
        elif kind == "mkdir":
            norm, parts = _norm_path(op.get("path"), "fs_ops[%d].path" % i)
            _check_mode(op, i)
            _check_path_limits(norm, parts, True, "fs_ops[%d].path" % i)
            if norm in files:
                raise OpError("fs_ops[%d].path exists as a file" % i)
            ensure_parents(parts, "fs_ops[%d].path" % i)
            dirs.add(norm)
        elif kind == "rm":
            norm, parts = _norm_path(op.get("path"), "fs_ops[%d].path" % i)
            if norm in files:
                del files[norm]
            elif norm in dirs:
                pre = norm + "/"
                for p in [p for p in files if p.startswith(pre)]:
                    del files[p]
                for d in [d for d in dirs if d == norm or d.startswith(pre)]:
                    dirs.discard(d)
            else:
                raise OpError("fs_ops[%d].path does not exist" % i)
        elif kind == "mv":
            src, sparts = _norm_path(op.get("src"), "fs_ops[%d].src" % i)
            dst, dparts = _norm_path(op.get("dst"), "fs_ops[%d].dst" % i)
            if src == dst:
                if src not in files and src not in dirs:
                    raise OpError("fs_ops[%d].src does not exist" % i)
                continue
            if dst in dirs:
                raise OpError("fs_ops[%d].dst is an existing directory" % i)
            if src in files:
                _check_path_limits(dst, dparts, False, "fs_ops[%d].dst" % i)
                ensure_parents(dparts, "fs_ops[%d].dst" % i)
                files[dst] = files.pop(src)
            elif src in dirs:
                if dst.startswith(src + "/"):
                    raise OpError("fs_ops[%d].dst is inside src" % i)
                if dst in files:
                    raise OpError("fs_ops[%d].dst exists as a file" % i)
                pre = src + "/"
                moved_files = {dst + p[len(src):]: c for p, c in files.items() if p.startswith(pre)}
                moved_dirs = {dst + d[len(src):] for d in dirs if d == src or d.startswith(pre)}
                for p in moved_files:
                    pp = p.split("/")
                    _check_path_limits(p, pp, False, "fs_ops[%d].dst" % i)
                for d in moved_dirs:
                    _check_path_limits(d, d.split("/"), True, "fs_ops[%d].dst" % i)
                for p in [p for p in files if p.startswith(pre)]:
                    del files[p]
                for d in [d for d in dirs if d == src or d.startswith(pre)]:
                    dirs.discard(d)
                ensure_parents(dparts, "fs_ops[%d].dst" % i)
                files.update(moved_files)
                dirs.update(moved_dirs)
            else:
                raise OpError("fs_ops[%d].src does not exist" % i)
        else:
            raise OpError("fs_ops[%d].op must be one of write, mkdir, rm, mv" % i,
                          "invalid_output")
        if len(files) > MAX_WD_FILES:
            raise LimitError("working directory must contain at most %d files" % MAX_WD_FILES,
                             "fs_ops[%d]" % i)
        if kind in ("write", "mv") and sum(len(c) for c in files.values()) > MAX_WD_BYTES:
            raise LimitError("working directory must be at most 10 MB", "fs_ops[%d]" % i)
    return files, frozenset(dirs)


# ------------------------------------------------------------------ execution

RUNNER = r'''
import os, sys
try:
    import resource
    cpu = max(1, int(sys.argv[1]))
    try:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
    except Exception:
        pass
    for lim in ("RLIMIT_AS", "RLIMIT_DATA"):
        try:
            resource.setrlimit(getattr(resource, lim), (%d, %d))
        except Exception:
            pass
except Exception:
    pass
if sys.argv[2] == "bash":
    os.execv(sys.argv[3], [sys.argv[3]])
import json, traceback
out = os.dup(1)
os.dup2(2, 1)
root, path, func = sys.argv[3], sys.argv[4], sys.argv[5]
args_raw = sys.stdin.buffer.read().decode("utf-8", "replace")
import socket
def _deny(*a, **k):
    raise OSError("network access is disabled")
for _n in ("connect", "connect_ex", "bind", "sendto", "sendmsg"):
    try:
        setattr(socket.socket, _n, _deny)
    except Exception:
        pass
socket.create_connection = _deny
socket.getaddrinfo = _deny
sys.path.insert(0, root)
code = 0
try:
    import importlib.util
    spec = importlib.util.spec_from_file_location("_toolpack_module", os.path.join(root, path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    res = getattr(mod, func)(args_raw)
    try:
        payload = json.dumps({"result": res})
    except Exception:
        payload = json.dumps({"unserializable": True})
except BaseException as e:
    try:
        traceback.print_exc()
    except Exception:
        pass
    msg = "%%s: %%s" %% (type(e).__name__, e)
    payload = json.dumps({"exc": msg})
    code = 1
try:
    sys.stdout.flush()
    sys.stderr.flush()
except Exception:
    pass
with os.fdopen(out, "wb") as f:
    f.write(payload.encode("utf-8"))
os._exit(code)
''' % (MEMORY_LIMIT, MEMORY_LIMIT)


def _materialize(state, dest):
    for d in sorted(state[1]):
        os.makedirs(os.path.join(dest, *d.split("/")), exist_ok=True)
    for p, c in state[0].items():
        full = os.path.join(dest, *p.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(c)


def _kill(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def invoke(tool, root, args_raw, state):
    """Run one tool. Returns (status, exit_code, runtime_ms, stderr, output_obj)."""
    timeout_s = tool["timeout_ms"] / 1000.0
    cpu = int(math.ceil(timeout_s))
    if tool["runtime"] == "python":
        argv = [sys.executable, "-I", "-c", RUNNER, str(cpu), "python", root, tool["path"],
                tool["function"]]
    else:
        argv = [sys.executable, "-I", "-c", RUNNER, str(cpu), "bash",
                os.path.join(root, *tool["path"].split("/"))]
    wd = tempfile.mkdtemp(prefix="wd-")
    try:
        _materialize(state, wd)
        env = {"PATH": "/usr/bin:/bin", "HOME": wd, "TMPDIR": wd, "LC_ALL": "C",
               "PYTHONDONTWRITEBYTECODE": "1"}
        t0 = time.monotonic()
        try:
            proc = subprocess.Popen(argv, cwd=wd, env=env, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    start_new_session=True, close_fds=True)
        except OSError as e:
            return "error", None, 0, str(e)[:MAX_STDERR], None
        timed_out = False
        try:
            out, err = proc.communicate(args_raw.encode("utf-8"),
                                        timeout=timeout_s + TIMEOUT_GRACE_S)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill(proc)
            out, err = proc.communicate()
        runtime_ms = int((time.monotonic() - t0) * 1000)
        _kill(proc)  # reap any leftover children in the session
    finally:
        shutil.rmtree(wd, ignore_errors=True)

    stderr = err.decode("utf-8", "replace")[:MAX_STDERR]
    rc = proc.returncode
    xcpu = getattr(signal, "SIGXCPU", None)
    if timed_out or (xcpu is not None and rc == -xcpu):
        return "timeout", None, runtime_ms, stderr, None
    if tool["runtime"] == "python":
        try:
            frame = json.loads(out.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            frame = None
        if not isinstance(frame, dict):
            return "error", rc, runtime_ms, stderr or "tool process terminated abnormally", None
        if "exc" in frame:
            return "error", rc if rc else 1, runtime_ms, str(frame["exc"])[:MAX_STDERR], None
        if rc != 0:
            return "error", rc, runtime_ms, stderr, None
        if "unserializable" in frame:
            return "invalid_output", rc, runtime_ms, stderr, None
        return "ok", rc, runtime_ms, stderr, frame.get("result")
    if rc != 0:
        return "error", rc, runtime_ms, stderr, None
    try:
        obj = json.loads(out.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return "invalid_output", rc, runtime_ms, stderr, None
    return "ok", rc, runtime_ms, stderr, obj


def new_wd(version=None):
    return {"version": version, "states": {}, "step_states": [], "exec_log": []}


def wd_prefix(wd, up_to):
    """Copy of wd restricted to steps <= up_to."""
    return {
        "version": wd["version"],
        "states": {k: v for k, v in wd["states"].items() if k <= up_to},
        "step_states": [s for s in wd["step_states"] if s["step_index"] <= up_to],
        "exec_log": [e for e in wd["exec_log"] if e["step_index"] <= up_to],
    }


def execute(wd, toolpack, steps, tool_calls, start):
    """Execute assistant steps[start:] on top of wd; return a new wd.

    Raises LimitError-derived (step, call, field) via ExecLimitError.
    """
    res = {"version": toolpack["version"], "states": dict(wd["states"]),
           "step_states": list(wd["step_states"]), "exec_log": list(wd["exec_log"])}
    state = res["states"][max(res["states"])] if res["states"] else EMPTY_STATE
    by_step = {}
    for c in tool_calls:
        by_step.setdefault(c["step_index"], []).append(c)
    for i in range(start, len(steps)):
        if steps[i]["role"] != "assistant":
            continue
        for ci, call in enumerate(by_step.get(i, [])):
            entry = {"step_index": i, "call_index": ci, "tool": call["name"],
                     "status": "ok", "exit_code": None, "runtime_ms": None,
                     "stderr": "", "log": ""}
            res["exec_log"].append(entry)
            tool = toolpack["tools"].get(call["name"])
            if tool is None:
                entry["status"] = "not_found"
                entry["stderr"] = ""
                break
            status, rc, ms, stderr, obj = invoke(tool, toolpack["root"], call["args_raw"], state)
            entry.update(status=status, exit_code=rc, runtime_ms=ms, stderr=stderr)
            if status != "ok":
                break
            if not isinstance(obj, dict) or not isinstance(obj.get("fs_ops"), list):
                entry["status"] = "invalid_output"
                break
            log = obj.get("log", "")
            if log is None:
                log = ""
            if not isinstance(log, str):
                entry["status"] = "invalid_output"
                break
            entry["log"] = log[:MAX_LOG]
            try:
                state = apply_ops(state, obj["fs_ops"])
            except OpError as e:
                entry["status"] = e.status
                entry["stderr"] = str(e)[:MAX_STDERR]
                break
            except LimitError as e:
                raise ExecLimitError(str(e), "exec[%d][%d].%s" % (i, ci, e.field))
        res["states"][i] = state
        res["step_states"].append({"step_index": i, "after_hash": state_hash(state[0]),
                                   "files": state_listing(state[0])})
    return res


class ExecLimitError(Exception):
    def __init__(self, message, field_path):
        super().__init__(message)
        self.field_path = field_path
