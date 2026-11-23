"""Environment toolpacks: upload validation, sandboxed tool execution, WD state."""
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
MAX_TOOLS = 100
TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
PY_FUNC_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MODE_RE = re.compile(r"^0?[0-7]{3,4}$")
DEFAULT_TIMEOUT_MS = 5000
MEMORY_LIMIT = 256 * 1024 * 1024
MAX_CALL_CONTENT = 512 * 1024
MAX_WD_BYTES = 10 * 1024 * 1024
MAX_WD_FILES = 2000
MAX_PATH = 200
MAX_DEPTH = 12
MAX_TEXT = 500
MAX_STDOUT = 16 * 1024 * 1024


class PackError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class LimitError(Exception):
    """A tool output exceeded a resource limit (-> 422 VALIDATION_FAILED)."""

    def __init__(self, message, field_path):
        super().__init__(message)
        self.message = message
        self.field_path = field_path


class OpError(Exception):
    pass


# ---------------------------------------------------------------- upload
def _bad_manifest(msg):
    return PackError(422, "INVALID_MANIFEST", msg)


def valid_pack_path(p):
    return (isinstance(p, str) and 0 < len(p) <= MAX_PATH and "\\" not in p
            and not p.startswith("/") and "\x00" not in p
            and all(seg not in ("", ".", "..") for seg in p.split("/")))


def parse_archive(data):
    """Validate a toolpack ZIP. Returns (manifest dict, manifest bytes, files dict)."""
    if len(data) > MAX_ARCHIVE:
        raise PackError(413, "PAYLOAD_TOO_LARGE", f"archive exceeds {MAX_ARCHIVE} bytes")
    if not data:
        raise PackError(400, "INVALID_INPUT", "archive is empty")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        infos = zf.infolist()
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, OSError):
        raise PackError(415, "UNSUPPORTED_MEDIA_TYPE", "body is not a valid ZIP archive")
    files = {}
    total = 0
    try:
        for info in infos:
            if info.is_dir():
                continue
            name = info.filename
            if name == "manifest.json":
                if info.file_size > MAX_MANIFEST:
                    raise PackError(400, "INVALID_INPUT",
                                    f"manifest.json exceeds {MAX_MANIFEST} bytes")
            elif not valid_pack_path(name):
                continue
            total += info.file_size
            if total > 64 * 1024 * 1024:
                raise PackError(400, "INVALID_INPUT", "archive expands too large")
            content = zf.read(info)
            files[name] = (content, (info.external_attr >> 16) & 0o777)
    except PackError:
        raise
    except Exception:
        raise PackError(400, "INVALID_INPUT", "archive could not be read")
    if "manifest.json" not in files:
        raise PackError(400, "INVALID_INPUT", "manifest.json is missing")
    mbytes = files["manifest.json"][0]
    if len(mbytes) > MAX_MANIFEST:
        raise PackError(400, "INVALID_INPUT", f"manifest.json exceeds {MAX_MANIFEST} bytes")
    try:
        manifest = json.loads(mbytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise _bad_manifest("manifest.json is not valid UTF-8 JSON")
    tools = validate_manifest(manifest)
    for name, t in tools.items():
        if t["file"] not in files:
            raise PackError(400, "INVALID_INPUT",
                            f"entrypoint file {t['file']} for tool {name} is missing")
    return tools, mbytes, files


def validate_manifest(m):
    if not isinstance(m, dict):
        raise _bad_manifest("manifest must be a JSON object")
    extra = set(m) - {"tools"}
    if extra:
        raise _bad_manifest(f"unknown manifest field: {sorted(extra)[0]}")
    tools = m.get("tools")
    if not isinstance(tools, dict):
        raise _bad_manifest("tools must be an object")
    if not 1 <= len(tools) <= MAX_TOOLS:
        raise _bad_manifest(f"tools must contain between 1 and {MAX_TOOLS} entries")
    out = {}
    for name, spec in tools.items():
        if not TOOL_NAME_RE.match(name):
            raise _bad_manifest(f"invalid tool name: {name!r}")
        if not isinstance(spec, dict):
            raise _bad_manifest(f"tools.{name} must be an object")
        extra = set(spec) - {"runtime", "entrypoint", "timeout_ms"}
        if extra:
            raise _bad_manifest(f"unknown field tools.{name}.{sorted(extra)[0]}")
        runtime = spec.get("runtime")
        if runtime not in ("python", "bash"):
            raise _bad_manifest(f"tools.{name}.runtime must be python or bash")
        ep = spec.get("entrypoint")
        if not isinstance(ep, str) or not ep:
            raise _bad_manifest(f"tools.{name}.entrypoint is required")
        if runtime == "python":
            if ep.count("::") != 1:
                raise _bad_manifest(f"tools.{name}.entrypoint must be file.py::function")
            path, func = ep.split("::")
            if not PY_FUNC_RE.match(func):
                raise _bad_manifest(f"tools.{name}.entrypoint has an invalid function name")
        else:
            if "::" in ep:
                raise _bad_manifest(f"tools.{name}.entrypoint must be a script path")
            path, func = ep, None
        if not valid_pack_path(path):
            raise _bad_manifest(f"tools.{name}.entrypoint path is invalid")
        timeout = spec.get("timeout_ms", DEFAULT_TIMEOUT_MS)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 100 <= timeout <= 60000:
            raise _bad_manifest(f"tools.{name}.timeout_ms must be an integer in 100..60000")
        out[name] = {"runtime": runtime, "file": path, "function": func, "timeout_ms": timeout}
    return out


# ---------------------------------------------------------------- pack materialization
_PACK_DIRS = {}


def pack_dir(pack):
    key = id(pack)
    d = _PACK_DIRS.get(key)
    if d and os.path.isdir(d):
        return d
    d = tempfile.mkdtemp(prefix="toolpack-")
    for name, (content, mode) in pack["files"].items():
        full = os.path.join(d, *name.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as fh:
            fh.write(content)
        os.chmod(full, 0o755 if (mode & 0o111 or name.endswith(".sh")) else 0o644)
    _PACK_DIRS[key] = d
    return d


# ---------------------------------------------------------------- WD state
def new_state():
    return {"files": {}, "dirs": set()}


def copy_state(s):
    return {"files": dict(s["files"]), "dirs": set(s["dirs"])}


def state_hash(state):
    h = hashlib.sha256()
    for path in sorted(state["files"]):
        h.update(path.encode("utf-8") + b"\n"
                 + hashlib.sha256(state["files"][path]).hexdigest().encode("ascii") + b"\n")
    return h.hexdigest()


def state_listing(state):
    return [{"path": p, "bytes": len(state["files"][p])} for p in sorted(state["files"])]


def norm_wd_path(p):
    if not isinstance(p, str) or p == "" or "\x00" in p or "\\" in p:
        return None
    if p.startswith("/"):
        return None
    segs = []
    for seg in p.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            return None
        segs.append(seg)
    if not segs:
        return None
    return "/".join(segs)


def _parents(path):
    segs = path.split("/")
    return ["/".join(segs[:i]) for i in range(1, len(segs))]


def _check_shape(path, field):
    if len(path) > MAX_PATH:
        raise LimitError(f"path exceeds {MAX_PATH} characters", field)
    if path.count("/") + 1 > MAX_DEPTH:
        raise LimitError(f"directory depth exceeds {MAX_DEPTH}", field)


def _ensure_dirs(state, path):
    for parent in _parents(path):
        if parent in state["files"]:
            raise OpError(f"{parent} is a file")
        state["dirs"].add(parent)


def _under(path, prefix):
    return path.startswith(prefix + "/")


def apply_ops(state, ops, field_prefix):
    """Apply fs_ops to a copy of state; returns new state. Raises OpError/LimitError."""
    s = copy_state(state)
    for i, op in enumerate(ops):
        fp = f"{field_prefix}.fs_ops[{i}]"
        if not isinstance(op, dict):
            raise OpError(f"fs_ops[{i}] must be an object")
        kind = op.get("op")
        if "mode" in op and op["mode"] is not None:
            if not isinstance(op["mode"], str) or not MODE_RE.match(op["mode"]):
                raise OpError(f"fs_ops[{i}].mode is invalid")
        if kind == "write":
            path = norm_wd_path(op.get("path"))
            if path is None:
                raise OpError(f"fs_ops[{i}].path is invalid")
            _check_shape(path, fp + ".path")
            content = op.get("_decoded")
            if path in s["dirs"]:
                raise OpError(f"{path} is a directory")
            _ensure_dirs(s, path)
            s["files"][path] = content
        elif kind == "mkdir":
            path = norm_wd_path(op.get("path"))
            if path is None:
                raise OpError(f"fs_ops[{i}].path is invalid")
            _check_shape(path, fp + ".path")
            if path in s["files"]:
                raise OpError(f"{path} is a file")
            _ensure_dirs(s, path)
            s["dirs"].add(path)
        elif kind == "rm":
            path = norm_wd_path(op.get("path"))
            if path is None:
                raise OpError(f"fs_ops[{i}].path is invalid")
            if path in s["files"]:
                del s["files"][path]
            elif path in s["dirs"]:
                s["dirs"] = {d for d in s["dirs"] if d != path and not _under(d, path)}
                s["files"] = {f: c for f, c in s["files"].items() if not _under(f, path)}
            else:
                raise OpError(f"{path} does not exist")
        elif kind == "mv":
            src = norm_wd_path(op.get("src"))
            dst = norm_wd_path(op.get("dst"))
            if src is None:
                raise OpError(f"fs_ops[{i}].src is invalid")
            if dst is None:
                raise OpError(f"fs_ops[{i}].dst is invalid")
            _check_shape(dst, fp + ".dst")
            if src == dst:
                if src not in s["files"] and src not in s["dirs"]:
                    raise OpError(f"{src} does not exist")
                continue
            if src in s["files"]:
                if dst in s["dirs"]:
                    raise OpError(f"{dst} is a directory")
                _ensure_dirs(s, dst)
                s["files"][dst] = s["files"].pop(src)
            elif src in s["dirs"]:
                if _under(dst, src):
                    raise OpError("cannot move a directory into itself")
                if dst in s["files"] or dst in s["dirs"]:
                    raise OpError(f"{dst} already exists")
                _ensure_dirs(s, dst)
                moved_dirs = {d for d in s["dirs"] if d == src or _under(d, src)}
                moved_files = {f for f in s["files"] if _under(f, src)}
                s["dirs"] -= moved_dirs
                for d in moved_dirs:
                    nd = dst + d[len(src):]
                    _check_shape(nd, fp + ".dst")
                    s["dirs"].add(nd)
                for f in moved_files:
                    nf = dst + f[len(src):]
                    _check_shape(nf, fp + ".dst")
                    s["files"][nf] = s["files"].pop(f)
            else:
                raise OpError(f"{src} does not exist")
        else:
            raise OpError(f"fs_ops[{i}].op is not supported")
        if len(s["files"]) > MAX_WD_FILES:
            raise LimitError(f"working directory exceeds {MAX_WD_FILES} files",
                             fp + (".dst" if kind == "mv" else ".path"))
        if kind == "write" and sum(len(c) for c in s["files"].values()) > MAX_WD_BYTES:
            raise LimitError(f"working directory exceeds {MAX_WD_BYTES} bytes",
                             fp + ".content_b64")
    return s


def decode_contents(ops, field_prefix):
    """Validate op shapes and decode write contents in place. Returns error message or None."""
    total = 0
    for i, op in enumerate(ops):
        if not isinstance(op, dict) or op.get("op") not in ("write", "mkdir", "rm", "mv"):
            return f"fs_ops[{i}] has an unsupported op"
        if op["op"] == "write":
            b64 = op.get("content_b64")
            if not isinstance(b64, str):
                return f"fs_ops[{i}].content_b64 must be a string"
            try:
                content = base64.b64decode(b64.encode("ascii"), validate=True)
            except (binascii.Error, ValueError, UnicodeEncodeError):
                return f"fs_ops[{i}].content_b64 is not valid base64"
            total += len(content)
            if total > MAX_CALL_CONTENT:
                raise LimitError(f"decoded content exceeds {MAX_CALL_CONTENT} bytes per tool call",
                                 f"{field_prefix}.fs_ops[{i}].content_b64")
            op["_decoded"] = content
    return None


# ---------------------------------------------------------------- running tools
PY_RUNNER = r'''
import sys, json, os, importlib.util
out = sys.stdout
sys.stdout = sys.stderr
try:
    import socket as _s
    def _blocked(*a, **k):
        raise OSError("network access is disabled")
    _s.socket.connect = _blocked
    _s.socket.connect_ex = _blocked
    _s.socket.bind = _blocked
    _s.create_connection = _blocked
    _s.getaddrinfo = _blocked
except Exception:
    pass
path, func = sys.argv[1], sys.argv[2]
args = sys.stdin.buffer.read().decode("utf-8", "replace")
try:
    sys.path.insert(0, os.path.dirname(path))
    spec = importlib.util.spec_from_file_location("_toolpack_tool", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    res = getattr(mod, func)(args)
except BaseException as e:
    if isinstance(e, SystemExit) and e.code in (None, 0):
        e = RuntimeError("tool exited without a result")
    sys.stderr.write(f"{type(e).__name__}: {e}")
    sys.stderr.flush()
    os._exit(1)
try:
    data = json.dumps(res)
except Exception:
    data = "\x00not-json"
out.write(data)
out.flush()
os._exit(0)
'''


def _limits(timeout_ms):
    def setup():
        try:
            import resource
            cpu = max(1, math.ceil(timeout_ms / 1000))
            resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
        except Exception:
            pass
        try:
            import resource
            resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))
        except Exception:
            pass
    return setup


def _kill(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def materialize(state, root):
    for d in sorted(state["dirs"]):
        os.makedirs(os.path.join(root, *d.split("/")), exist_ok=True)
    for f, content in state["files"].items():
        full = os.path.join(root, *f.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as fh:
            fh.write(content)


def run_tool(pack, tool, args_raw, state):
    """Run one tool. Returns dict(status, exit_code, runtime_ms, stderr, output)."""
    pdir = pack_dir(pack)
    script = os.path.join(pdir, *tool["file"].split("/"))
    if tool["runtime"] == "python":
        cmd = [sys.executable, "-I", "-S", "-c", PY_RUNNER, script, tool["function"]]
    else:
        bash = shutil.which("bash") or "/bin/bash"
        cmd = [bash, script]
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "PYTHONDONTWRITEBYTECODE": "1", "HOME": "/nonexistent"}
    timeout_ms = tool.get("timeout_ms") or DEFAULT_TIMEOUT_MS
    wd = tempfile.mkdtemp(prefix="wd-")
    try:
        materialize(state, wd)
        start = time.monotonic()
        try:
            proc = subprocess.Popen(cmd, cwd=wd, env=env, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    preexec_fn=_limits(timeout_ms), start_new_session=True)
        except OSError as exc:
            return {"status": "error", "exit_code": None, "runtime_ms": 0,
                    "stderr": str(exc)[:MAX_TEXT], "output": None}
        timed_out = False
        try:
            out, err = proc.communicate(args_raw.encode("utf-8"),
                                        timeout=timeout_ms / 1000 + 0.5)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill(proc)
            try:
                out, err = proc.communicate(timeout=5)
            except Exception:
                out, err = b"", b""
        runtime = int((time.monotonic() - start) * 1000)
    finally:
        shutil.rmtree(wd, ignore_errors=True)
    rc = proc.returncode
    stderr = err.decode("utf-8", "replace")[:MAX_TEXT]
    if timed_out or rc in (-getattr(signal, "SIGXCPU", 24),):
        return {"status": "timeout", "exit_code": None, "runtime_ms": runtime,
                "stderr": stderr, "output": None}
    if rc != 0:
        return {"status": "error", "exit_code": rc, "runtime_ms": runtime,
                "stderr": stderr, "output": None}
    try:
        output = json.loads(out.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        output = None
    if not isinstance(output, dict) or not isinstance(output.get("fs_ops"), list):
        return {"status": "invalid_output", "exit_code": rc, "runtime_ms": runtime,
                "stderr": stderr, "output": None}
    return {"status": "ok", "exit_code": rc, "runtime_ms": runtime,
            "stderr": stderr, "output": output}


def execute_steps(pack, doc, tool_calls, state, step_indices):
    """Execute assistant steps in order starting from `state`.

    Returns (final_state, step_states, exec_log). step_states entries hold the
    full state snapshot under "state". Raises LimitError.
    """
    by_step = {}
    for c in tool_calls:
        by_step.setdefault(c["step_index"], []).append(c)
    traj = doc["trajectory"]
    states, logs = [], []
    for si in step_indices:
        if traj[si].get("role") != "assistant":
            continue
        for ci, call in enumerate(by_step.get(si, [])):
            entry = {"step_index": si, "call_index": ci, "tool": call["name"],
                     "status": "ok", "exit_code": None, "runtime_ms": None,
                     "stderr": "", "log": ""}
            logs.append(entry)
            tool = pack["tools"].get(call["name"])
            if tool is None:
                entry["status"] = "not_found"
                break
            res = run_tool(pack, tool, call["args_raw"], state)
            entry.update(status=res["status"], exit_code=res["exit_code"],
                         runtime_ms=res["runtime_ms"], stderr=res["stderr"])
            if res["status"] != "ok":
                break
            output = res["output"]
            log = output.get("log", "")
            entry["log"] = (log if isinstance(log, str) else "")[:MAX_TEXT]
            prefix = f"exec[{si}][{ci}]"
            ops = output["fs_ops"]
            msg = decode_contents(ops, prefix)
            if msg is not None:
                entry["status"] = "invalid_output"
                entry["stderr"] = msg[:MAX_TEXT]
                break
            try:
                state = apply_ops(state, ops, prefix)
            except OpError as exc:
                entry["status"] = "error"
                entry["stderr"] = str(exc)[:MAX_TEXT]
                break
        states.append({"step_index": si, "state": state})
    return state, states, logs
