"""Interpreter namespaces, Python environment discovery and project configuration."""

import glob
import json
import os
import re
import shutil
import subprocess
import sys

from sith_engine import SithError, SETTINGS, PATHS

# =========================================================================== settings

SETTING_TYPES = {"case_insensitive": bool, "dynamic_params": bool,
                 "smart_sys_path": bool, "add_bracket": bool}


def parse_bool(text):
    t = str(text).strip().lower()
    if t == "true":
        return True
    if t == "false":
        return False
    raise ValueError(text)


def parse_settings(items):
    """Parse `key=value` strings into a dict; raise SithError when invalid."""
    out = {}
    for item in items:
        if "=" not in item:
            raise SithError("invalid setting (expected key=value): %s" % item)
        key, value = item.split("=", 1)
        key = key.strip()
        if key not in SETTING_TYPES:
            raise SithError("unknown setting: %s" % key)
        try:
            out[key] = parse_bool(value)
        except ValueError:
            raise SithError("invalid value for setting %s: %s" % (key, value))
    return out


# =========================================================================== project config

CONFIG_DEFAULTS = {"environment_path": "", "sys_path": [], "added_sys_path": [],
                   "smart_sys_path": True}


def config_path(root):
    return os.path.join(root, ".sith", "project.json")


def read_config(root):
    """The project configuration dict (only valid fields), or {} if absent."""
    path = config_path(root)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    env = data.get("environment_path")
    if env is None or isinstance(env, str):
        out["environment_path"] = env
    for key in ("sys_path", "added_sys_path"):
        v = data.get(key)
        if isinstance(v, list):
            out[key] = [p for p in v if isinstance(p, str)]
    v = data.get("smart_sys_path")
    if isinstance(v, bool):
        out["smart_sys_path"] = v
    elif isinstance(v, str):
        try:
            out["smart_sys_path"] = parse_bool(v)
        except ValueError:
            pass
    return out


def apply_configuration(root, cli_settings):
    """Apply defaults < project config < CLI settings to the engine globals."""
    cfg = read_config(root)
    SETTINGS.update({"case_insensitive": True, "dynamic_params": True,
                     "smart_sys_path": True, "add_bracket": False})
    if "smart_sys_path" in cfg:
        SETTINGS["smart_sys_path"] = cfg["smart_sys_path"]
    SETTINGS.update(cli_settings)

    def resolve(p):
        p = os.path.expanduser(p)
        return p if os.path.isabs(p) else os.path.join(root, p)

    PATHS["sys_path"] = [resolve(p) for p in cfg.get("sys_path", [])]
    PATHS["added_sys_path"] = [resolve(p) for p in cfg.get("added_sys_path", [])]
    return cfg


def project_init(argv):
    directory = None
    updates = {}
    i = 0
    flag_keys = {"--environment": "environment_path", "--sys-path": "sys_path",
                 "--added-sys-path": "added_sys_path"}
    while i < len(argv):
        a = argv[i]
        name, value = a, None
        if a.startswith("--") and "=" in a:
            name, value = a.split("=", 1)
        if name in flag_keys:
            if value is None:
                if i + 1 >= len(argv):
                    raise SithError("missing value for %s" % name)
                value = argv[i + 1]
                i += 1
            key = flag_keys[name]
            if key == "environment_path":
                updates[key] = value
            else:
                updates[key] = [p for p in value.split(",") if p]
        elif a.startswith("--"):
            raise SithError("unknown option: %s" % a)
        elif directory is None:
            directory = a
        else:
            raise SithError("unexpected argument: %s" % a)
        i += 1
    directory = os.path.abspath(directory or os.getcwd())
    if not os.path.isdir(directory):
        raise SithError("directory not found: %s" % directory)
    path = config_path(directory)
    config = dict(CONFIG_DEFAULTS)
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                existing = json.load(f)
        except (OSError, ValueError):
            existing = {}
        if isinstance(existing, dict):
            config.update(existing)
    config.update(updates)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)
        f.write("\n")
    return {"path": path, "config": config}


# =========================================================================== namespaces

def load_namespaces(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except OSError as exc:
        raise SithError("cannot read namespaces file %s: %s" % (path, exc))
    except ValueError as exc:
        raise SithError("invalid namespaces file %s: %s" % (path, exc))
    if not isinstance(data, list) or not all(isinstance(ns, dict) for ns in data):
        raise SithError("namespaces file must be a JSON array of objects")
    out = []
    for ns in data:
        clean = {}
        for k, v in ns.items():
            if isinstance(v, dict):
                clean[k] = v
            elif isinstance(v, str):
                clean[k] = {"type": v}
        out.append(clean)
    return out


def ns_lookup(namespaces, name):
    """First namespace entry for `name` (first match wins), or None."""
    for ns in namespaces or ():
        if name in ns:
            return ns[name]
    return None


def ns_type(entry):
    t = entry.get("type")
    return t if isinstance(t, str) and t else "object"


def ns_names(namespaces):
    """[(name, entry)] in namespace order, first occurrence only."""
    seen, out = set(), []
    for ns in namespaces or ():
        for k, v in ns.items():
            if k not in seen:
                seen.add(k)
                out.append((k, v))
    return out


def ns_definition(name, entry):
    typ = ns_type(entry)
    module = entry.get("module") if isinstance(entry.get("module"), str) else ""
    orig = entry.get("name") if isinstance(entry.get("name"), str) else name
    if module and typ != "module":
        full = "%s.%s" % (module, orig)
    else:
        full = module or orig
    value = entry.get("value")
    return {"name": name, "type": typ, "full_name": full, "module_path": "",
            "line": 0, "column": 0, "description": "%s (runtime)" % typ,
            "docstring": value if isinstance(value, str) else ""}


# =========================================================================== environments

_INFO_SCRIPT = ("import sys, json, platform; print(json.dumps({"
                "'version': platform.python_version(), 'prefix': sys.prefix, "
                "'base_prefix': getattr(sys, 'base_prefix', sys.prefix), "
                "'real_prefix': getattr(sys, 'real_prefix', None), "
                "'sys_path': sys.path}))")


def probe(executable):
    """Run `executable` and return its info dict, or None if not a usable Python."""
    if not executable or not os.path.isfile(executable) or \
            not os.access(executable, os.X_OK):
        return None
    try:
        proc = subprocess.run([executable, "-I", "-c", _INFO_SCRIPT], capture_output=True,
                              timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("version"), str):
        return None
    exe = os.path.abspath(executable)
    is_venv = bool(data.get("real_prefix")) or data.get("prefix") != data.get("base_prefix")
    return {"executable": exe, "version": data["version"], "is_virtualenv": is_venv,
            "prefix": data.get("prefix") or "", "sys_path": [
                p for p in data.get("sys_path") or [] if isinstance(p, str)]}


def _version_key(v):
    parts = []
    for p in v.split("."):
        digits = "".join(ch for ch in p if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def _public(info):
    return {"executable": info["executable"], "version": info["version"],
            "is_virtualenv": info["is_virtualenv"]}


def _collect(candidates, only_venvs=False):
    seen = set()
    out = []
    for c in candidates:
        if not c:
            continue
        try:
            real = os.path.realpath(c)
        except OSError:
            continue
        if real in seen or not os.path.isfile(real):
            continue
        info = probe(c)
        if info is None:
            continue
        if only_venvs and not info["is_virtualenv"]:
            continue
        seen.add(real)
        out.append(_public(info))
    out.sort(key=lambda e: (tuple(-x for x in _version_key(e["version"])),
                            e["executable"]))
    return out


_PY_NAME = re.compile(r"^python(\d+(\.\d+)?)?$")


def env_list():
    dirs = os.environ.get("PATH", "").split(os.pathsep)
    dirs += ["/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"]
    candidates = [sys.executable]
    seen_dirs = set()
    for d in dirs:
        if not d or d in seen_dirs or not os.path.isdir(d):
            continue
        seen_dirs.add(d)
        try:
            entries = sorted(os.listdir(d))
        except OSError:
            continue
        for e in entries:
            if _PY_NAME.match(e):
                candidates.append(os.path.join(d, e))
    return _collect(candidates)


def _venv_python(d):
    for rel in (("bin", "python"), ("Scripts", "python.exe")):
        p = os.path.join(d, *rel)
        if os.path.isfile(p):
            return p
    return None


def find_virtualenvs(path=None, project=None):
    candidates = []
    if path is not None:
        if not os.path.isdir(path):
            raise SithError("directory not found: %s" % path)
        for e in sorted(os.listdir(path)):
            full = os.path.join(path, e)
            if os.path.isdir(full):
                candidates.append(_venv_python(full))
    home = os.path.expanduser(os.path.join("~", ".virtualenvs"))
    if os.path.isdir(home):
        try:
            for e in sorted(os.listdir(home)):
                full = os.path.join(home, e)
                if os.path.isdir(full):
                    candidates.append(_venv_python(full))
        except OSError:
            pass
    for base in [os.getcwd()] + ([project] if project else []):
        for name in (".venv", "venv"):
            full = os.path.join(base, name)
            if os.path.isdir(full):
                candidates.append(_venv_python(full))
    return _collect([os.path.abspath(c) for c in candidates if c], only_venvs=True)


def env_info(executable=None):
    if executable is None:
        executable = shutil.which("python3") or shutil.which("python") or sys.executable
    elif not os.path.isabs(executable) and os.sep not in executable:
        executable = shutil.which(executable) or executable
    if not os.path.exists(executable):
        raise SithError("python executable not found: %s" % executable)
    info = probe(executable)
    if info is None:
        raise SithError("not a valid python executable: %s" % executable)
    return info


def env_command(argv):
    if not argv:
        raise SithError("missing env subcommand")
    sub, rest = argv[0], argv[1:]
    if sub == "list":
        if rest:
            raise SithError("unexpected arguments")
        return {"environments": env_list()}
    if sub == "find-virtualenvs":
        path = project = None
        i = 0
        while i < len(rest):
            a = rest[i]
            name, value = a, None
            if a.startswith("--") and "=" in a:
                name, value = a.split("=", 1)
            if name not in ("--path", "--project"):
                raise SithError("unexpected argument: %s" % a)
            if value is None:
                if i + 1 >= len(rest):
                    raise SithError("missing value for %s" % name)
                value = rest[i + 1]
                i += 1
            if name == "--path":
                path = value
            else:
                project = value
            i += 1
        return {"environments": find_virtualenvs(path, project)}
    if sub == "info":
        if len(rest) > 1:
            raise SithError("unexpected arguments")
        return env_info(rest[0] if rest else None)
    raise SithError("unknown env subcommand: %s" % sub)


def context(analysis, lines, line_no, col):
    """Enclosing class/function scopes (outermost first) at the cursor."""
    from sith_engine import enclosing_nodes, _indent_of
    import ast
    cur = lines[line_no - 1]
    before = cur[:col]
    indent = len(before.expandtabs()) if before.strip() == "" else _indent_of(cur)
    out = []
    for node in enclosing_nodes(analysis.tree, lines, line_no, indent):
        out.append({"name": node.name,
                    "type": "class" if isinstance(node, ast.ClassDef) else "function",
                    "line": node.lineno,
                    "column": analysis.char_col(node.lineno, node.col_offset)})
    return out
