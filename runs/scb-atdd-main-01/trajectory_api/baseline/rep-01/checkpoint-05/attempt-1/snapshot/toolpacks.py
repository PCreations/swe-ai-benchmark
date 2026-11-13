"""Environment toolpacks: upload validation, sandboxed tool execution, WD state."""
import ast
import base64
import binascii
import hashlib
import io
import json
import os
import posixpath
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
TOOL_KEY_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
FUNC_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DEFAULT_TIMEOUT_MS = 5000
MEM_LIMIT = 256 * 1024 * 1024

MAX_CALL_CONTENT = 512 * 1024
MAX_WD_BYTES = 10 * 1024 * 1024
MAX_FILES = 2000
MAX_PATH = 200
MAX_DEPTH = 12
MAX_LOG = 500
MAX_STDERR = 500
MAX_STDOUT = 32 * 1024 * 1024

BASE_DIR = tempfile.mkdtemp(prefix="toolpacks_")


class ToolpackError(Exception):
    def __init__(self, status, code, message, field_path=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.field_path = field_path


class LimitError(Exception):
    def __init__(self, message, field_path):
        super().__init__(message)
        self.message = message
        self.field_path = field_path


def _bad_input(msg, fp=None):
    return ToolpackError(400, "INVALID_INPUT", msg, fp)


def _bad_manifest(msg, fp=None):
    return ToolpackError(422, "INVALID_MANIFEST", msg, fp)


def _safe_archive_path(p):
    if not isinstance(p, str) or p == "" or len(p) > MAX_PATH:
        return False
    if "\\" in p or p.startswith("/") or "\x00" in p:
        return False
    parts = p.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            return False
    return True


# ---------------- upload ----------------

def parse_toolpack(raw):
    """Validate a toolpack ZIP. Returns dict with manifest, tools, files."""
    if len(raw) == 0:
        raise _bad_input("request body is required")
    if len(raw) > MAX_ARCHIVE:
        raise _bad_input("archive must be at most 10 MB")
    if not raw.startswith(b"PK"):
        raise ToolpackError(415, "UNSUPPORTED_MEDIA_TYPE", "body must be a ZIP archive")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
        infos = zf.infolist()
    except Exception:
        raise ToolpackError(415, "UNSUPPORTED_MEDIA_TYPE", "body must be a valid ZIP archive")
    files = {}
    modes = {}
    total = 0
    for info in infos:
        name = info.filename
        if name.endswith("/"):
            continue
        if name.startswith("./"):
            name = name[2:]
        if not _safe_archive_path(name):
            raise _bad_input("archive contains an invalid path: %s" % info.filename)
        total += info.file_size
        if total > MAX_UNCOMPRESSED:
            raise _bad_input("archive uncompressed size too large")
        try:
            data = zf.read(info)
        except Exception:
            raise _bad_input("archive member could not be read: %s" % info.filename)
        files[name] = data
        modes[name] = (info.external_attr >> 16) & 0o777
    if "manifest.json" not in files:
        raise _bad_input("manifest.json is required", "manifest.json")
    mraw = files["manifest.json"]
    if len(mraw) > MAX_MANIFEST:
        raise _bad_input("manifest.json must be at most 50 KB", "manifest.json")
    try:
        manifest = json.loads(mraw.decode("utf-8"))
    except Exception:
        raise _bad_manifest("manifest.json must be valid UTF-8 JSON", "manifest")
    if not isinstance(manifest, dict):
        raise _bad_manifest("manifest must be a JSON object", "manifest")
    for k in manifest:
        if k != "tools":
            raise _bad_manifest("unknown field: %s" % k, "manifest.%s" % k)
    if "tools" not in manifest:
        raise _bad_manifest("tools is required", "manifest.tools")
    tools_in = manifest["tools"]
    if not isinstance(tools_in, dict):
        raise _bad_manifest("tools must be an object", "manifest.tools")
    if len(tools_in) < 1 or len(tools_in) > 100:
        raise _bad_manifest("tools must have between 1 and 100 entries", "manifest.tools")
    tools = {}
    for tname, spec in tools_in.items():
        base = "manifest.tools.%s" % tname
        if not isinstance(tname, str) or not TOOL_KEY_RE.match(tname):
            raise _bad_manifest("tool names must match [A-Za-z0-9_]{1,64}", base)
        if not isinstance(spec, dict):
            raise _bad_manifest("tool spec must be an object", base)
        for k in spec:
            if k not in ("runtime", "entrypoint", "timeout_ms"):
                raise _bad_manifest("unknown field: %s" % k, "%s.%s" % (base, k))
        rt = spec.get("runtime")
        if rt not in ("python", "bash"):
            raise _bad_manifest("runtime must be one of python, bash", base + ".runtime")
        ep = spec.get("entrypoint")
        if not isinstance(ep, str) or ep == "":
            raise _bad_manifest("entrypoint must be a non-empty string", base + ".entrypoint")
        func = None
        if rt == "python":
            if ep.count("::") != 1:
                raise _bad_manifest("python entrypoint must be <file.py>::<function>",
                                    base + ".entrypoint")
            path, func = ep.split("::")
            if not FUNC_RE.match(func):
                raise _bad_manifest("invalid function name", base + ".entrypoint")
        else:
            if "::" in ep:
                raise _bad_manifest("bash entrypoint must be a script path", base + ".entrypoint")
            path = ep
        if path.startswith("./"):
            path = path[2:]
        if not _safe_archive_path(path):
            raise _bad_manifest("entrypoint path must be a relative path inside the archive",
                                base + ".entrypoint")
        if path not in files:
            raise _bad_input("entrypoint file not found in archive: %s" % path, base + ".entrypoint")
        if rt == "python":
            try:
                tree = ast.parse(files[path].decode("utf-8"))
            except Exception:
                raise _bad_manifest("python entrypoint file could not be parsed", base + ".entrypoint")
            names = set()
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    names.add(node.name)
                elif isinstance(node, ast.Assign):
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            names.add(t.id)
                elif isinstance(node, (ast.Import, ast.ImportFrom)):
                    for a in node.names:
                        names.add((a.asname or a.name).split(".")[0])
            if func not in names:
                raise _bad_manifest("function %s not found in %s" % (func, path), base + ".entrypoint")
        to = spec.get("timeout_ms", DEFAULT_TIMEOUT_MS)
        if to is None:
            to = DEFAULT_TIMEOUT_MS
        if isinstance(to, bool) or not isinstance(to, int) or to < 100 or to > 60000:
            raise _bad_manifest("timeout_ms must be an integer in 100..60000", base + ".timeout_ms")
        tools[tname] = {"runtime": rt, "path": path, "function": func, "timeout_ms": to}
    return {"manifest": manifest, "tools": tools, "files": files, "modes": modes,
            "manifest_sha256": hashlib.sha256(mraw).hexdigest(), "archive_len": len(raw)}


def install_toolpack(env_name, version, parsed):
    d = tempfile.mkdtemp(prefix="tp_v%d_" % version, dir=BASE_DIR)
    for p, data in parsed["files"].items():
        full = os.path.join(d, *p.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as fh:
            fh.write(data)
        os.chmod(full, 0o755)
    return d


# ---------------- WD state ----------------

def empty_state():
    return {"files": {}, "dirs": set()}


def copy_state(st):
    return {"files": dict(st["files"]), "dirs": set(st["dirs"])}


def state_hash(st):
    h = hashlib.sha256()
    for p in sorted(st["files"]):
        h.update(p.encode("utf-8") + b"\n" + hashlib.sha256(st["files"][p]).hexdigest().encode() + b"\n")
    return h.hexdigest()


def state_listing(st):
    return [{"path": p, "bytes": len(st["files"][p])} for p in sorted(st["files"])]


def materialize(st, d):
    for p in sorted(st["dirs"]):
        os.makedirs(os.path.join(d, *p.split("/")), exist_ok=True)
    for p, data in st["files"].items():
        full = os.path.join(d, *p.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as fh:
            fh.write(data)


class OpInvalid(Exception):
    pass


class OpFailed(Exception):
    pass


def norm_path(p, fp):
    if not isinstance(p, str) or p == "":
        raise OpInvalid("path must be a non-empty string")
    if "\x00" in p or "\\" in p:
        raise OpInvalid("path contains invalid characters")
    if p.startswith("/"):
        raise OpInvalid("path must be relative")
    parts = p.split("/")
    if any(x == ".." for x in parts):
        raise OpInvalid("path must not contain '..'")
    n = posixpath.normpath(p)
    if n in (".", "") or n.startswith("/"):
        raise OpInvalid("path must refer to an entry inside the working directory")
    if len(n) > MAX_PATH:
        raise LimitError("path must be at most %d characters" % MAX_PATH, fp)
    return n


def _parents(p):
    parts = p.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def _check_depth(p, is_dir, fp):
    depth = len(p.split("/")) - (0 if is_dir else 1)
    if depth > MAX_DEPTH:
        raise LimitError("directory depth must be at most %d" % MAX_DEPTH, fp)


def _ensure_dirs(st, dirs):
    for d in dirs:
        if d in st["files"]:
            raise OpFailed("a file exists where a directory is required: %s" % d)
    for d in dirs:
        st["dirs"].add(d)


def _check_mode(op):
    if "mode" in op and op["mode"] is not None:
        m = op["mode"]
        if not isinstance(m, str) or not re.match(r"^0?[0-7]{3,4}$", m):
            raise OpInvalid("mode must be an octal string")


def apply_ops(st, ops, prefix):
    """Apply fs_ops to state st in place. Raises OpInvalid/OpFailed/LimitError."""
    content_total = 0
    for i, op in enumerate(ops):
        fp = "%s.fs_ops[%d]" % (prefix, i)
        if not isinstance(op, dict):
            raise OpInvalid("fs_ops entries must be objects")
        kind = op.get("op")
        if kind == "write":
            path = norm_path(op.get("path"), fp + ".path")
            _check_depth(path, False, fp + ".path")
            _check_mode(op)
            c = op.get("content_b64", "")
            if c is None:
                c = ""
            if not isinstance(c, str):
                raise OpInvalid("content_b64 must be a string")
            try:
                data = base64.b64decode(c, validate=True)
            except (binascii.Error, ValueError):
                raise OpInvalid("content_b64 must be valid base64")
            content_total += len(data)
            if content_total > MAX_CALL_CONTENT:
                raise LimitError("decoded content per tool call must be at most 512 KB",
                                 fp + ".content_b64")
            if path in st["dirs"]:
                raise OpFailed("cannot write over a directory: %s" % path)
            _ensure_dirs(st, _parents(path))
            new = path not in st["files"]
            st["files"][path] = data
            if new and len(st["files"]) > MAX_FILES:
                raise LimitError("working directory must contain at most %d files" % MAX_FILES,
                                 fp + ".path")
            if sum(len(v) for v in st["files"].values()) > MAX_WD_BYTES:
                raise LimitError("working directory size must be at most 10 MB", fp + ".content_b64")
        elif kind == "mkdir":
            path = norm_path(op.get("path"), fp + ".path")
            _check_depth(path, True, fp + ".path")
            _check_mode(op)
            if path in st["files"]:
                raise OpFailed("a file exists at %s" % path)
            _ensure_dirs(st, _parents(path) + [path])
        elif kind == "rm":
            path = norm_path(op.get("path"), fp + ".path")
            if path in st["files"]:
                del st["files"][path]
            elif path in st["dirs"]:
                pre = path + "/"
                for k in [k for k in st["files"] if k.startswith(pre)]:
                    del st["files"][k]
                st["dirs"] = {d for d in st["dirs"] if d != path and not d.startswith(pre)}
            else:
                raise OpFailed("no such file or directory: %s" % path)
        elif kind == "mv":
            src = norm_path(op.get("src"), fp + ".src")
            dst = norm_path(op.get("dst"), fp + ".dst")
            if src in st["files"]:
                _check_depth(dst, False, fp + ".dst")
                if dst in st["dirs"]:
                    raise OpFailed("destination is a directory: %s" % dst)
                if src == dst:
                    continue
                _ensure_dirs(st, _parents(dst))
                st["files"][dst] = st["files"].pop(src)
            elif src in st["dirs"]:
                if dst == src or dst.startswith(src + "/"):
                    raise OpFailed("cannot move a directory into itself")
                if dst in st["files"] or dst in st["dirs"]:
                    raise OpFailed("destination exists: %s" % dst)
                spre = src + "/"
                moved_files = {dst + k[len(src):]: v for k, v in st["files"].items()
                               if k.startswith(spre)}
                moved_dirs = {dst + d[len(src):] for d in st["dirs"]
                              if d == src or d.startswith(spre)}
                for p in list(moved_files) + list(moved_dirs):
                    if len(p) > MAX_PATH:
                        raise LimitError("path must be at most %d characters" % MAX_PATH, fp + ".dst")
                for p in moved_files:
                    _check_depth(p, False, fp + ".dst")
                for p in moved_dirs:
                    _check_depth(p, True, fp + ".dst")
                _ensure_dirs(st, _parents(dst))
                for k in [k for k in st["files"] if k.startswith(spre)]:
                    del st["files"][k]
                st["dirs"] = {d for d in st["dirs"] if d != src and not d.startswith(spre)}
                st["files"].update(moved_files)
                st["dirs"] |= moved_dirs
            else:
                raise OpFailed("no such file or directory: %s" % src)
        else:
            raise OpInvalid("unsupported op: %r" % (kind,))


# ---------------- tool invocation ----------------

PY_RUNNER = r'''
import sys, json, importlib.util, socket
root, rel, func = sys.argv[1], sys.argv[2], sys.argv[3]
def _blocked(*a, **k):
    raise OSError("network access is disabled")
class _NoSock(socket.socket):
    def __init__(self, *a, **k):
        _blocked()
socket.socket = _NoSock
socket.create_connection = _blocked
socket.getaddrinfo = _blocked
real_out = sys.stdout
sys.stdout = sys.stderr
args_raw = sys.stdin.read()
try:
    sys.path.insert(0, root)
    import os
    spec = importlib.util.spec_from_file_location("_toolpack_entry", os.path.join(root, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fn = getattr(mod, func)
    result = fn(args_raw)
except SystemExit as e:
    code = e.code if isinstance(e.code, int) else 1
    sys.stderr.write("SystemExit: %s\n" % (e.code,))
    sys.stderr.flush()
    sys.exit(code if code else 1)
except BaseException as e:
    sys.stderr.write("%s: %s\n" % (type(e).__name__, e))
    sys.stderr.flush()
    sys.exit(1)
try:
    if isinstance(result, (bytes, bytearray)):
        result = result.decode("utf-8")
    out = result if isinstance(result, str) else json.dumps(result)
except Exception:
    out = "<<non-serializable result>>"
real_out.write(out)
real_out.flush()
sys.stderr.flush()
'''


def _limits(timeout_ms):
    def fn():
        try:
            import resource
            cpu = max(1, -(-timeout_ms // 1000))
            resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
        except Exception:
            pass
        try:
            import resource
            resource.setrlimit(resource.RLIMIT_AS, (MEM_LIMIT, MEM_LIMIT))
        except Exception:
            pass
        try:
            import resource
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        except Exception:
            pass
    return fn


def _clean_env(wd):
    return {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": wd, "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8",
            "http_proxy": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9",
            "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
            "no_proxy": "", "TMPDIR": wd}


def run_tool(tp_dir, tool, args_raw, wd):
    """Run a tool. Returns (status, exit_code, runtime_ms, stdout_bytes, stderr_text)."""
    timeout_ms = tool["timeout_ms"]
    if tool["runtime"] == "python":
        cmd = [sys.executable, "-I", "-B", "-c", PY_RUNNER, tp_dir, tool["path"], tool["function"]]
    else:
        cmd = ["/bin/bash", os.path.join(tp_dir, *tool["path"].split("/"))]
    t0 = time.monotonic()
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, cwd=wd, env=_clean_env(wd),
                                preexec_fn=_limits(timeout_ms), start_new_session=True,
                                close_fds=True)
    except Exception as e:
        return "error", None, 0, b"", "failed to start tool: %s" % e
    timed_out = False
    try:
        out, err = proc.communicate((args_raw or "").encode("utf-8"), timeout=timeout_ms / 1000.0)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            proc.kill()
        try:
            out, err = proc.communicate(timeout=5)
        except Exception:
            out, err = b"", b""
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            pass
    rt_ms = int((time.monotonic() - t0) * 1000)
    stderr = (err or b"").decode("utf-8", "replace")[:MAX_STDERR]
    rc = proc.returncode
    if timed_out or rc in (-signal.SIGXCPU, -signal.SIGKILL):
        return "timeout", None, rt_ms, b"", stderr
    if rc != 0:
        return "error", rc, rt_ms, out or b"", stderr
    return "ok", 0, rt_ms, out or b"", stderr


def parse_output(out):
    try:
        obj = json.loads(out.decode("utf-8"))
    except Exception:
        return None
    if not isinstance(obj, dict) or "fs_ops" not in obj or not isinstance(obj["fs_ops"], list):
        return None
    return obj


def execute_steps(record, tool_calls, start_step, base_state, toolpack):
    """Execute assistant steps with index >= start_step.

    Returns (snapshots{step: state}, step_states[], exec_log[]). Raises LimitError.
    """
    by_step = {}
    for c in tool_calls:
        by_step.setdefault(c["step_index"], []).append(c)
    st = copy_state(base_state)
    snaps, states, logs = {}, [], []
    tools = toolpack["tools"]
    for i, step in enumerate(record["trajectory"]):
        if i < start_step or step.get("role") != "assistant":
            continue
        for ci, call in enumerate(by_step.get(i, [])):
            name = call["name"]
            entry = {"step_index": i, "call_index": ci, "tool": name, "status": "ok",
                     "exit_code": None, "runtime_ms": None, "stderr": "", "log": ""}
            logs.append(entry)
            tool = tools.get(name)
            if tool is None:
                entry["status"] = "not_found"
                break
            wd = tempfile.mkdtemp(prefix="wd_", dir=BASE_DIR)
            try:
                materialize(st, wd)
                status, rc, rt_ms, out, stderr = run_tool(toolpack["dir"], tool, call["args_raw"], wd)
            finally:
                shutil.rmtree(wd, ignore_errors=True)
            entry.update(status=status, exit_code=rc, runtime_ms=rt_ms, stderr=stderr)
            if status != "ok":
                break
            obj = parse_output(out)
            if obj is None:
                entry["status"] = "invalid_output"
                break
            lg = obj.get("log", "")
            if lg is None:
                lg = ""
            if not isinstance(lg, str):
                lg = json.dumps(lg)
            entry["log"] = lg[:MAX_LOG]
            trial = copy_state(st)
            try:
                apply_ops(trial, obj["fs_ops"], "exec[%d][%d]" % (i, ci))
            except OpInvalid as e:
                entry["status"] = "invalid_output"
                entry["stderr"] = (stderr or str(e))[:MAX_STDERR]
                break
            except OpFailed as e:
                entry["status"] = "error"
                entry["stderr"] = str(e)[:MAX_STDERR]
                break
            st = trial
        snaps[i] = copy_state(st)
        states.append({"step_index": i, "after_hash": state_hash(st), "files": state_listing(st)})
    return snaps, states, logs, st
