"""Environment toolpacks: upload validation, sandboxed tool execution and WD state."""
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
import stat
import subprocess
import sys
import tempfile
import time
import zipfile

MAX_ARCHIVE = 10 * 1024 * 1024
MAX_MANIFEST = 50 * 1024
MAX_UNCOMPRESSED = 64 * 1024 * 1024
MAX_ZIP_ENTRIES = 5000
DEFAULT_TIMEOUT_MS = 5000
MEMORY_LIMIT = 256 * 1024 * 1024
MAX_CALL_CONTENT = 512 * 1024
MAX_WD_BYTES = 10 * 1024 * 1024
MAX_WD_FILES = 2000
MAX_PATH_LEN = 200
MAX_DEPTH = 12
MAX_LOG = 500
MAX_STDERR = 500
MAX_STDOUT = 16 * 1024 * 1024

TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
FUNC_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MODE_RE = re.compile(r"^0?[0-7]{3}$")
TOOL_FIELDS = {"runtime", "entrypoint", "timeout_ms"}

_BASE_DIR = None


def base_dir():
    global _BASE_DIR
    if _BASE_DIR is None:
        _BASE_DIR = tempfile.mkdtemp(prefix="trajectory_toolpacks_")
        atexit.register(shutil.rmtree, _BASE_DIR, True)
    return _BASE_DIR


class PackError(Exception):
    def __init__(self, status, code, message, field_path=None):
        super().__init__(message)
        self.status, self.code, self.message, self.field_path = status, code, message, field_path


def _input_err(msg, fp=None):
    return PackError(400, "INVALID_INPUT", msg, fp)


def _manifest_err(msg, fp=None):
    return PackError(422, "INVALID_MANIFEST", msg, fp)


def safe_rel_path(p):
    """True if p is a safe relative '/'-separated path inside the archive."""
    if not isinstance(p, str) or not p or len(p) > MAX_PATH_LEN:
        return False
    if p.startswith("/") or "\\" in p or "\x00" in p or re.match(r"^[A-Za-z]:", p):
        return False
    parts = p.split("/")
    return all(part not in ("", ".", "..") for part in parts)


# ---------------------------------------------------------------- upload

def parse_toolpack(data):
    """Validate a toolpack ZIP. Returns (manifest_raw, tools, members).

    tools: {name: {"runtime", "path", "func", "timeout_ms"}}
    members: {path: (bytes, unix_mode or None)}
    """
    if len(data) > MAX_ARCHIVE:
        raise _input_err("archive must be at most 10 MB")
    if not data:
        raise PackError(415, "UNSUPPORTED_MEDIA_TYPE", "body must be a ZIP archive")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        infos = zf.infolist()
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, EOFError, OSError):
        raise PackError(415, "UNSUPPORTED_MEDIA_TYPE", "body must be a ZIP archive")
    if len(infos) > MAX_ZIP_ENTRIES:
        raise _input_err("archive has too many entries")
    if sum(i.file_size for i in infos) > MAX_UNCOMPRESSED:
        raise _input_err("archive uncompressed size is too large")
    members = {}
    try:
        for info in infos:
            name = info.filename
            if info.is_dir():
                continue
            if not safe_rel_path(name):
                raise _input_err("archive entry has an unsafe path: %r" % name)
            if name in members:
                raise _input_err("archive has duplicate entry %r" % name)
            mode = (info.external_attr >> 16) & 0o7777
            ftype = (info.external_attr >> 16) & 0o170000
            if ftype and stat.S_ISLNK(ftype):
                raise _input_err("archive must not contain symlinks")
            members[name] = (zf.read(info), mode if (info.external_attr >> 16) else None)
    except PackError:
        raise
    except Exception:
        raise _input_err("archive could not be read")
    if "manifest.json" not in members:
        raise _input_err("manifest.json is required", "manifest.json")
    raw = members["manifest.json"][0]
    if len(raw) > MAX_MANIFEST:
        raise _input_err("manifest.json must be at most 50 KB", "manifest.json")
    tools = validate_manifest(raw, members)
    return raw, tools, members


def validate_manifest(raw, members):
    try:
        m = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise _manifest_err("manifest.json is not valid UTF-8 JSON")
    if not isinstance(m, dict):
        raise _manifest_err("manifest must be a JSON object")
    for k in m:
        if k != "tools":
            raise _manifest_err("unknown field %r" % k, k)
    if "tools" not in m:
        raise _manifest_err("tools is required", "tools")
    tools = m["tools"]
    if not isinstance(tools, dict):
        raise _manifest_err("tools must be an object", "tools")
    if not 1 <= len(tools) <= 100:
        raise _manifest_err("tools must have between 1 and 100 entries", "tools")
    out = {}
    for name, spec in tools.items():
        fp = "tools.%s" % name
        if not TOOL_NAME_RE.match(name):
            raise _manifest_err("tool name must match [A-Za-z0-9_]{1,64}", fp)
        if not isinstance(spec, dict):
            raise _manifest_err("tool spec must be an object", fp)
        for k in spec:
            if k not in TOOL_FIELDS:
                raise _manifest_err("unknown field %r" % k, "%s.%s" % (fp, k))
        runtime = spec.get("runtime")
        if runtime not in ("python", "bash"):
            raise _manifest_err("runtime must be one of python, bash", fp + ".runtime")
        ep = spec.get("entrypoint")
        if not isinstance(ep, str) or not ep:
            raise _manifest_err("entrypoint must be a non-empty string", fp + ".entrypoint")
        timeout = spec.get("timeout_ms", DEFAULT_TIMEOUT_MS)
        if not (isinstance(timeout, int) and not isinstance(timeout, bool)
                and 100 <= timeout <= 60000):
            raise _manifest_err("timeout_ms must be an integer in 100..60000", fp + ".timeout_ms")
        func = None
        if runtime == "python":
            if ep.count("::") != 1:
                raise _manifest_err("python entrypoint must be <file.py>::<function>",
                                    fp + ".entrypoint")
            path, func = ep.split("::")
            if not FUNC_RE.match(func):
                raise _manifest_err("invalid python function name", fp + ".entrypoint")
        else:
            if "::" in ep:
                raise _manifest_err("bash entrypoint must be a script path", fp + ".entrypoint")
            path = ep
        if not safe_rel_path(path):
            raise _manifest_err("entrypoint path must be a relative path inside the archive",
                                fp + ".entrypoint")
        if path not in members:
            raise _input_err("entrypoint file %r is missing from the archive" % path,
                             fp + ".entrypoint")
        if runtime == "bash":
            mode = members[path][1]
            if mode is not None and not mode & 0o111:
                raise _manifest_err("bash script must be executable", fp + ".entrypoint")
        out[name] = {"runtime": runtime, "path": path, "func": func, "timeout_ms": timeout}
    return out


def extract_pack(env_name, version, members):
    d = os.path.join(base_dir(), "pack_%s_%d" % (hashlib.sha256(env_name.encode("utf-8",
                     "surrogatepass")).hexdigest()[:16], version))
    os.makedirs(d, exist_ok=True)
    for path, (data, mode) in members.items():
        full = os.path.join(d, *path.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as fh:
            fh.write(data)
        os.chmod(full, 0o755 if (mode is None or mode & 0o111) else 0o644)
    return d


# ---------------------------------------------------------------- WD state

def new_state():
    return {"files": {}, "dirs": set()}


def copy_state(s):
    return {"files": dict(s["files"]), "dirs": set(s["dirs"])}


def state_hash(files):
    h = hashlib.sha256()
    for p in sorted(files):
        h.update(p.encode("utf-8", "surrogatepass") + b"\n"
                 + hashlib.sha256(files[p]).hexdigest().encode("ascii") + b"\n")
    return h.hexdigest()


def state_listing(files):
    return [{"path": p, "bytes": len(files[p])} for p in sorted(files)]


def _prefixes(p):
    parts = p.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


class OpInvalid(Exception):
    """Tool output is malformed (shape / unsafe path)."""


class OpFailed(Exception):
    """fs op could not be applied to the WD."""


class LimitExceeded(Exception):
    def __init__(self, message, suffix):
        super().__init__(message)
        self.message, self.suffix = message, suffix


def _norm_path(p, field):
    if not isinstance(p, str) or not p:
        raise OpInvalid("%s must be a non-empty string" % field)
    if p.startswith("/") or "\\" in p or "\x00" in p:
        raise OpInvalid("%s must be a relative path" % field)
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if any(x == ".." for x in parts):
        raise OpInvalid("%s must not escape the working directory" % field)
    if not parts:
        raise OpInvalid("%s must not be the working directory root" % field)
    norm = "/".join(parts)
    if len(norm) > MAX_PATH_LEN:
        raise LimitExceeded("path must be at most %d characters" % MAX_PATH_LEN, field)
    if len(parts) > MAX_DEPTH:
        raise LimitExceeded("directory depth must be at most %d" % MAX_DEPTH, field)
    return norm


def _check_mode(op):
    if "mode" in op and op["mode"] is not None:
        if not isinstance(op["mode"], str) or not MODE_RE.match(op["mode"]):
            raise OpInvalid("mode must be an octal string like 0644")


def _no_file_prefix(st, p):
    for pre in _prefixes(p):
        if pre in st["files"]:
            raise OpFailed("%s is a file" % pre)


def apply_fs_ops(state, ops):
    """Apply ops to a copy of state. Returns new state.

    Raises OpInvalid / OpFailed / LimitExceeded (suffix relative to fs_ops[i]).
    """
    if not isinstance(ops, list):
        raise OpInvalid("fs_ops must be an array")
    st = copy_state(state)
    content_total = 0
    for i, op in enumerate(ops):
        pre = "fs_ops[%d]" % i
        try:
            if not isinstance(op, dict):
                raise OpInvalid("op must be an object")
            kind = op.get("op")
            if kind == "write":
                p = _norm_path(op.get("path"), "path")
                _check_mode(op)
                c = op.get("content_b64", "")
                if not isinstance(c, str):
                    raise OpInvalid("content_b64 must be a string")
                try:
                    data = base64.b64decode(c, validate=True)
                except (binascii.Error, ValueError):
                    raise OpInvalid("content_b64 is not valid base64")
                content_total += len(data)
                if content_total > MAX_CALL_CONTENT:
                    raise LimitExceeded("decoded content per tool call must be at most 512 KB",
                                        "content_b64")
                if p in st["dirs"]:
                    raise OpFailed("%s is a directory" % p)
                _no_file_prefix(st, p)
                st["dirs"].update(_prefixes(p))
                st["files"][p] = data
            elif kind == "mkdir":
                p = _norm_path(op.get("path"), "path")
                _check_mode(op)
                if p in st["files"]:
                    raise OpFailed("%s is a file" % p)
                _no_file_prefix(st, p)
                st["dirs"].update(_prefixes(p))
                st["dirs"].add(p)
            elif kind == "rm":
                p = _norm_path(op.get("path"), "path")
                if p in st["files"]:
                    del st["files"][p]
                elif p in st["dirs"]:
                    pref = p + "/"
                    st["dirs"] = {d for d in st["dirs"] if d != p and not d.startswith(pref)}
                    st["files"] = {f: v for f, v in st["files"].items() if not f.startswith(pref)}
                else:
                    raise OpFailed("%s does not exist" % p)
            elif kind == "mv":
                src = _norm_path(op.get("src"), "src")
                dst = _norm_path(op.get("dst"), "dst")
                if src == dst:
                    if src not in st["files"] and src not in st["dirs"]:
                        raise OpFailed("%s does not exist" % src)
                    continue
                if dst in st["dirs"]:
                    raise OpFailed("%s is a directory" % dst)
                _no_file_prefix(st, dst)
                if src in st["files"]:
                    st["files"][dst] = st["files"].pop(src)
                    st["dirs"].update(_prefixes(dst))
                elif src in st["dirs"]:
                    if dst.startswith(src + "/"):
                        raise OpFailed("cannot move a directory into itself")
                    if dst in st["files"]:
                        raise OpFailed("%s is a file" % dst)
                    pref = src + "/"
                    nd = set()
                    for d in st["dirs"]:
                        if d == src:
                            nd.add(dst)
                        elif d.startswith(pref):
                            nd.add(dst + d[len(src):])
                        else:
                            nd.add(d)
                    nf = {}
                    for f, v in st["files"].items():
                        nf[dst + f[len(src):] if f.startswith(pref) else f] = v
                    for f in nf:
                        if len(f) > MAX_PATH_LEN:
                            raise LimitExceeded("path must be at most %d characters"
                                                % MAX_PATH_LEN, "dst")
                        if f.count("/") + 1 > MAX_DEPTH:
                            raise LimitExceeded("directory depth must be at most %d"
                                                % MAX_DEPTH, "dst")
                    nd.update(_prefixes(dst))
                    st["dirs"], st["files"] = nd, nf
                else:
                    raise OpFailed("%s does not exist" % src)
            else:
                raise OpInvalid("unsupported op %r" % (kind,))
            if len(st["files"]) > MAX_WD_FILES:
                raise LimitExceeded("working directory must contain at most %d files"
                                    % MAX_WD_FILES, None)
            if kind in ("write",) and sum(len(v) for v in st["files"].values()) > MAX_WD_BYTES:
                raise LimitExceeded("working directory must be at most 10 MB", None)
        except LimitExceeded as e:
            e.suffix = pre + ("." + e.suffix if e.suffix else "")
            raise
        except (OpInvalid, OpFailed) as e:
            raise type(e)("%s: %s" % (pre, e))
    return st


# ---------------------------------------------------------------- execution

RUNNER = r'''
import os, sys
mode, cpu, mem, root, path, func = sys.argv[1:7]
try:
    import resource
    cpu = int(cpu); mem = int(mem)
    for lim, val in (("RLIMIT_CPU", (cpu, cpu + 1)), ("RLIMIT_AS", (mem, mem)),
                     ("RLIMIT_DATA", (mem, mem)), ("RLIMIT_CORE", (0, 0)),
                     ("RLIMIT_FSIZE", (64 * 1024 * 1024, 64 * 1024 * 1024))):
        if hasattr(resource, lim):
            try:
                resource.setrlimit(getattr(resource, lim), val)
            except Exception:
                pass
except Exception:
    pass
if mode == "bash":
    try:
        os.execv(path, [path])
    except OSError:
        os.execv("/bin/bash", ["bash", path])
import json, importlib.util, traceback
data = sys.stdin.buffer.read().decode("utf-8", "replace")
real_out = sys.stdout
sys.stdout = sys.stderr
try:
    sys.path.insert(0, os.path.dirname(path))
    sys.path.insert(0, root)
    spec = importlib.util.spec_from_file_location("_toolpack_module", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fn = getattr(mod, func)
    res = fn(data)
except BaseException as e:
    sys.stderr.write("%s: %s\n" % (type(e).__name__, e))
    traceback.print_exc()
    sys.stderr.flush()
    os._exit(1)
try:
    out = json.dumps(res)
except Exception:
    out = ""
real_out.write(out)
real_out.flush()
os._exit(0)
'''


def _materialize(state):
    d = tempfile.mkdtemp(prefix="wd_", dir=base_dir())
    for p in sorted(state["dirs"]):
        os.makedirs(os.path.join(d, *p.split("/")), exist_ok=True)
    for p, data in state["files"].items():
        full = os.path.join(d, *p.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as fh:
            fh.write(data)
    return d


def run_tool(pack, tool, args_raw, state):
    """Run one tool invocation. Returns dict(status, exit_code, runtime_ms, stderr, out)."""
    timeout_ms = tool.get("timeout_ms") or DEFAULT_TIMEOUT_MS
    cpu_s = max(1, int(math.ceil(timeout_ms / 1000.0)))
    path = os.path.join(pack["dir"], *tool["path"].split("/"))
    wd = _materialize(state)
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": wd, "LANG": "C.UTF-8",
           "LC_ALL": "C.UTF-8", "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
           "no_proxy": "*", "NO_PROXY": "*"}
    cmd = [sys.executable, "-I", "-c", RUNNER, tool["runtime"], str(cpu_s), str(MEMORY_LIMIT),
           pack["dir"], path, tool["func"] or ""]
    start = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.Popen(cmd, cwd=wd, env=env, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True, close_fds=True)
        try:
            out, err = proc.communicate(args_raw.encode("utf-8", "surrogatepass"),
                                        timeout=timeout_ms / 1000.0)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            out, err = proc.communicate()
        rc = proc.returncode
    except OSError as e:
        shutil.rmtree(wd, True)
        return {"status": "error", "exit_code": None, "runtime_ms": None,
                "stderr": str(e)[:MAX_STDERR], "out": None}
    finally:
        pass
    runtime_ms = int((time.monotonic() - start) * 1000)
    shutil.rmtree(wd, True)
    try:  # kill any leftovers in the session
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    stderr = err.decode("utf-8", "replace")[:MAX_STDERR]
    xcpu = getattr(signal, "SIGXCPU", None)
    if timed_out or (xcpu is not None and rc == -xcpu):
        return {"status": "timeout", "exit_code": None, "runtime_ms": runtime_ms,
                "stderr": stderr, "out": None}
    if rc != 0:
        return {"status": "error", "exit_code": rc, "runtime_ms": runtime_ms,
                "stderr": stderr, "out": None}
    return {"status": "ok", "exit_code": 0, "runtime_ms": runtime_ms, "stderr": stderr,
            "out": out[:MAX_STDOUT]}


def execute(pack, start_state, steps, step_calls, start_index):
    """Execute assistant steps from start_index on. Returns (states, logs, final_state).

    Raises LimitExceeded with suffix set to the full field path.
    """
    state = start_state
    states, logs = [], []
    for i in range(start_index, len(steps)):
        if steps[i]["role"] != "assistant":
            continue
        calls = step_calls[i] if i < len(step_calls) else []
        for ci, call in enumerate(calls):
            entry = {"step_index": i, "call_index": ci, "tool": call["name"], "status": "ok",
                     "exit_code": None, "runtime_ms": None, "stderr": "", "log": ""}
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
            try:
                obj = json.loads(res["out"].decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                obj = None
            if not isinstance(obj, dict) or not isinstance(obj.get("fs_ops"), list):
                entry["status"] = "invalid_output"
                break
            lg = obj.get("log", "")
            if lg is None:
                lg = ""
            if not isinstance(lg, str):
                lg = json.dumps(lg)
            entry["log"] = lg[:MAX_LOG]
            try:
                state = apply_fs_ops(state, obj["fs_ops"])
            except LimitExceeded as e:
                e.suffix = "exec[%d][%d].%s" % (i, ci, e.suffix)
                raise
            except OpInvalid as e:
                entry["status"] = "invalid_output"
                entry["stderr"] = (entry["stderr"] or str(e))[:MAX_STDERR]
                break
            except OpFailed as e:
                entry["status"] = "error"
                entry["stderr"] = (entry["stderr"] or str(e))[:MAX_STDERR]
                break
        states.append({"step_index": i, "after_hash": state_hash(state["files"]),
                       "files": state_listing(state["files"]), "_state": state})
    return states, logs, state
