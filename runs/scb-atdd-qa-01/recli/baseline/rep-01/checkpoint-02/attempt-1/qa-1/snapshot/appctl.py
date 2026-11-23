#!/usr/bin/env python3
"""appctl - hierarchical command-line dispatcher.

Usage: python appctl.py [<command>] [<subcommand>] [<args>] [--<flags>]
"""

import json
import os
import re
import shlex
import subprocess
import sys

try:  # pragma: no cover - import guard
    import yaml as _yaml
except Exception:  # pragma: no cover
    _yaml = None

PROG = "appctl"
VERSION = "1.0.0"


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

class CLIExit(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


RUNTIME = {}


def out(msg=""):
    sys.stdout.write(msg + "\n")


def success(msg):
    if not RUNTIME.get("quiet"):
        out("Success: " + msg)


def error(msg, code=1):
    sys.stderr.write("Error: " + msg + "\n")
    raise CLIExit(code)


def debug(msg):
    if RUNTIME.get("debug"):
        sys.stderr.write("Debug: " + msg + "\n")


def warning(msg):
    sys.stderr.write("Warning: " + msg + "\n")


# ---------------------------------------------------------------------------
# Synopsis parsing
# ---------------------------------------------------------------------------

_NAME = r"[a-zA-Z0-9_][a-zA-Z0-9_-]*"
RE_POSITIONAL = re.compile(r"^<(" + _NAME + r")>$")
RE_GENERIC = re.compile(r"^--<(" + _NAME + r")>=<(" + _NAME + r")>$")
RE_ASSOC = re.compile(r"^--(" + _NAME + r")=<(" + _NAME + r")>$")
RE_ASSOC_OPTVAL = re.compile(r"^--(" + _NAME + r")\[=<(" + _NAME + r")>\]$")
RE_FLAG = re.compile(r"^--(\[no-\])?(" + _NAME + r")$")


class SynopsisError(ValueError):
    pass


def classify_token(token):
    """Classify a single synopsis token into a spec dict.

    Malformed tokens yield type 'unknown'.
    """
    spec = {
        "token": token,
        "optional": False,
        "repeating": False,
        "type": "unknown",
        "name": None,
        "value_optional": False,
        "negatable": False,
    }
    inner = token
    if inner.startswith("[") and inner.endswith("]"):
        spec["optional"] = True
        inner = inner[1:-1]
    if inner.endswith("..."):
        spec["repeating"] = True
        inner = inner[:-3]

    m = RE_POSITIONAL.match(inner)
    if m:
        spec.update(type="positional", name=m.group(1))
        return spec
    m = RE_GENERIC.match(inner)
    if m:
        spec.update(type="generic", name=m.group(1))
        return spec
    m = RE_ASSOC.match(inner)
    if m:
        spec.update(type="assoc", name=m.group(1))
        return spec
    m = RE_ASSOC_OPTVAL.match(inner)
    if m:
        spec.update(type="assoc", name=m.group(1), value_optional=True)
        return spec
    m = RE_FLAG.match(inner)
    if m and not spec["repeating"]:
        spec.update(type="flag", name=m.group(2), negatable=bool(m.group(1)))
        # Boolean flags are always optional by nature.
        spec["optional"] = True
        return spec
    return spec


def parse_synopsis(synopsis):
    specs = [classify_token(t) for t in (synopsis or "").split()]
    bad = [s["token"] for s in specs if s["type"] == "unknown"]
    if bad:
        raise SynopsisError("Invalid synopsis token(s): " + ", ".join(bad))
    return specs


# ---------------------------------------------------------------------------
# Command tree
# ---------------------------------------------------------------------------

class Command:
    def __init__(self, name, parent=None, shortdesc="", synopsis="",
                 handler=None, alias=None, defaults=None):
        self.name = name
        self.parent = parent
        self.shortdesc = shortdesc
        self.synopsis = synopsis
        self.specs = parse_synopsis(synopsis)
        self.handler = handler
        self.alias = alias
        self.defaults = dict(defaults or {})
        self.subcommands = {}
        self.hidden = False

    @property
    def path(self):
        parts = []
        node = self
        while node is not None and node.name:
            parts.append(node.name)
            node = node.parent
        return " ".join(reversed(parts))

    def add(self, cmd):
        cmd.parent = self
        self.subcommands[cmd.name] = cmd
        return cmd

    def sorted_subcommands(self, include_hidden=False):
        cmds = [c for c in self.subcommands.values() if include_hidden or not c.hidden]
        return sorted(cmds, key=lambda c: (c.name.lower(), c.name))

    def find_subcommand(self, name):
        if name in self.subcommands:
            return self.subcommands[name]
        for cmd in self.sorted_subcommands(include_hidden=True):
            if cmd.alias and cmd.alias == name:
                return cmd
        return None

    def usage_line(self):
        if self.subcommands and self.handler is None:
            return "{} {} <command>".format(PROG, self.path).strip()
        parts = [PROG]
        if self.path:
            parts.append(self.path)
        if self.synopsis:
            parts.append(self.synopsis)
        return " ".join(parts)


def _register(root, path, shortdesc, synopsis="", handler=None, alias=None,
              defaults=None):
    names = path.split()
    node = root
    for part in names[:-1]:
        child = node.subcommands.get(part)
        if child is None:
            child = node.add(Command(part))
        node = child
    leaf = node.subcommands.get(names[-1])
    if leaf is None:
        leaf = node.add(Command(names[-1]))
    leaf.shortdesc = shortdesc
    leaf.synopsis = synopsis
    leaf.specs = parse_synopsis(synopsis)
    leaf.handler = handler
    leaf.alias = alias
    leaf.defaults = dict(defaults or {})
    return leaf


# ---------------------------------------------------------------------------
# Suggestions
# ---------------------------------------------------------------------------

SYNONYMS = {
    "add": "create",
    "check": "check-update",
    "clear": "flush",
    "decrement": "decr",
    "del": "delete",
    "directory": "dir",
    "exec": "eval",
    "increment": "incr",
    "lang": "locale",
    "language": "locale",
    "ls": "list",
    "make": "create",
    "new": "create",
    "number": "count",
    "regen": "regenerate",
    "remove": "delete",
    "rm": "delete",
    "set": "update",
    "show": "get",
    "trash": "delete",
    "v": "version",
}


def levenshtein(a, b):
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (0 if ca == cb else 1)))
        prev = cur
    return prev[-1]


def get_suggestion(target, options, threshold=2):
    options = sorted(set(options), key=lambda o: (o.lower(), o))
    if not options:
        return ""
    syn = SYNONYMS.get(target)
    if syn is not None and syn in options:
        return syn
    best = None
    best_dist = None
    for opt in options:
        d = levenshtein(opt, target)
        if best_dist is None or d < best_dist:
            best, best_dist = opt, d
    if best is not None and best_dist <= threshold and best != target:
        return best
    return ""


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

GLOBAL_PARAMS = {
    # name: kind ('flag' or 'value')
    "path": "value",
    "url": "value",
    "ssh": "value",
    "http": "value",
    "user": "value",
    "skip-plugins": "value",
    "skip-themes": "value",
    "skip-packages": "flag",
    "require": "value",
    "exec": "value",
    "context": "value",
    "color": "flag",
    "debug": "flag",
    "prompt": "value",
    "quiet": "flag",
    # Deprecated alias of --url; still functional.
    "blog": "value",
}

# Runtime parameters that are deprecated (still functional) and hidden ones
# (functional but never listed in help/param output).
DEPRECATED_PARAMS = {"blog": "url"}
HIDDEN_PARAMS = {"blog"}


def parse_token(arg):
    """Return (key, value) for an assoc-style token, or None if positional."""
    if not arg.startswith("--") or arg == "--":
        return None
    body = arg[2:]
    if "=" in body:
        key, value = body.split("=", 1)
        return key, value
    if body.startswith("no-") and len(body) > 3:
        return body[3:], False
    return body, True


def split_args(argv, strict):
    """Split argv into positional args, command assoc args and runtime config."""
    positional = []
    assoc = []  # list of (key, value) preserving order
    runtime = {}
    seen_positional = False
    end_of_opts = False
    for arg in argv:
        if end_of_opts:
            positional.append(arg)
            seen_positional = True
            continue
        if arg == "--":
            end_of_opts = True
            continue
        parsed = parse_token(arg)
        if parsed is None:
            positional.append(arg)
            seen_positional = True
            continue
        key, value = parsed
        is_global = key in GLOBAL_PARAMS
        if is_global and (not strict or not seen_positional):
            if key in DEPRECATED_PARAMS:
                warning("The --{} global parameter is deprecated.".format(key))
                target = DEPRECATED_PARAMS[key]
                if target:
                    runtime[target] = value
                    continue
            if key == "require":
                runtime.setdefault("require", []).append(value)
            else:
                runtime[key] = value
        else:
            assoc.append((key, value))
    return positional, assoc, runtime


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# name: (runtime, file, default, description)
CONFIG_SPEC = {
    "disabled_commands": (False, True, [], "List of commands to disable."),
    "projects_path": (False, True, None, "Path where projects are stored."),
    "locale": (False, True, "en_US", "Locale used for output."),
    "cert-email": (False, True, None, "Email used for certificate registration."),
    "env": (False, True, None, "Environment name."),
    "admin-email": (False, True, None, "Administrator email."),
    "sysctl": (False, True, None, "Sysctl settings."),
    "skip-tty": (False, True, False, "Skip TTY allocation."),
    "custom-compose": (False, True, None, "Custom compose file."),
    "installer_version": (False, True, "stable", "Installer release channel."),
    "color": (True, True, "auto", "Whether to colorize the output."),
    "debug": (True, False, False, "Show all errors and debug information."),
    "quiet": (True, False, False, "Suppress informational messages."),
}

ALIAS_RE = re.compile(r"^@[A-Za-z0-9_.\-]+$")
PROJECT_CONFIG_NAMES = ("appctl.local.yml", "appctl.yml")

CONFIG = {}       # resolved global parameter values
ALIASES = {}      # '@name' -> dict or list
CONFIG_PATHS = {"global": None, "project": None}
ALL_MARKER = "Run command against every registered alias."


class ConfigError(Exception):
    pass


def _parse_scalar(text):
    text = text.strip()
    if text == "" or text in ("~", "null", "Null", "NULL"):
        return None
    if (text[0] == text[-1]) and text[0] in "\"'" and len(text) >= 2:
        return text[1:-1]
    if text.startswith("[") or text.startswith("{"):
        try:
            return json.loads(text)
        except ValueError:
            inner = text[1:-1].strip()
            if text.startswith("["):
                return [_parse_scalar(p) for p in inner.split(",")] if inner else []
            result = {}
            for part in inner.split(","):
                if ":" in part:
                    k, v = part.split(":", 1)
                    result[_parse_scalar(k)] = _parse_scalar(v)
            return result
    low = text.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if re.match(r"^-?\d+$", text):
        return int(text)
    if re.match(r"^-?\d+\.\d+$", text):
        return float(text)
    return text


def _mini_yaml(text):
    """Very small block-YAML subset parser used when PyYAML is unavailable."""
    lines = []
    for raw in text.splitlines():
        stripped = raw.split(" #")[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if stripped.strip() and stripped.strip() != "---":
            lines.append((len(stripped) - len(stripped.lstrip()), stripped.strip()))

    def parse_block(i, indent):
        if i >= len(lines):
            return None, i
        if lines[i][1].startswith("- ") or lines[i][1] == "-":
            result = []
            while i < len(lines) and lines[i][0] == indent and \
                    (lines[i][1].startswith("- ") or lines[i][1] == "-"):
                item = lines[i][1][1:].strip()
                if not item:
                    val, i = parse_block(i + 1, lines[i + 1][0]) if i + 1 < len(lines) else (None, i + 1)
                    result.append(val)
                    continue
                result.append(_parse_scalar(item))
                i += 1
            return result, i
        result = {}
        while i < len(lines) and lines[i][0] == indent:
            content = lines[i][1]
            m = re.match(r'^("[^"]*"|\'[^\']*\'|[^:]+):(\s+.*)?$', content)
            if not m:
                raise ConfigError("unable to parse line: " + content)
            key = _parse_scalar(m.group(1))
            rest = (m.group(2) or "").strip()
            i += 1
            if rest:
                result[key] = _parse_scalar(rest)
            elif i < len(lines) and (lines[i][0] > indent or
                                     (lines[i][0] == indent and lines[i][1].startswith("-"))):
                result[key], i = parse_block(i, lines[i][0])
            else:
                result[key] = None
        return result, i

    if not lines:
        return None
    data, _ = parse_block(0, lines[0][0])
    return data


def _load_yaml_text(text):
    if _yaml is not None:
        return _yaml.safe_load(text)
    return _mini_yaml(text)


def _dump_yaml(data):
    if _yaml is not None:
        return _yaml.safe_dump(data, default_flow_style=False, sort_keys=False).rstrip("\n")
    return json.dumps(data, indent=2)


def _merge(base, over, append):
    result = dict(base)
    for key, value in over.items():
        if append and isinstance(value, list) and isinstance(result.get(key), list):
            result[key] = result[key] + value
        else:
            result[key] = value
    return result


def load_config_file(path, _seen=None):
    """Load a YAML config file, resolving `_: inherit` chains.

    Returns (data, merge_flag)."""
    path = os.path.abspath(path)
    _seen = set(_seen or ())
    if path in _seen:
        return {}, False
    _seen.add(path)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return {}, False
    try:
        data = _load_yaml_text(text)
    except Exception as exc:
        raise ConfigError("Unable to parse config file '{}': {}".format(path, exc))
    if not isinstance(data, dict):
        data = {}
    data = dict(data)
    meta = data.pop("_", None)
    if not isinstance(meta, dict):
        meta = {}
    base_dir = os.path.dirname(path)
    # Absolutize local alias paths relative to the defining file.
    for key, value in list(data.items()):
        if isinstance(key, str) and key.startswith("@") and isinstance(value, dict):
            data[key] = _absolutize_alias(value, base_dir)
    merge_flag = bool(meta.get("merge"))
    inherit = meta.get("inherit")
    if inherit:
        inherit = os.path.expanduser(str(inherit))
        if not os.path.isabs(inherit):
            inherit = os.path.join(base_dir, inherit)
        base, _ = load_config_file(inherit, _seen)
        data = _merge(base, data, merge_flag)
    return data, merge_flag


def _absolutize_alias(value, base_dir):
    value = dict(value)
    if "path" in value and "ssh" not in value and isinstance(value["path"], str):
        p = os.path.expanduser(value["path"])
        if not os.path.isabs(p):
            p = os.path.normpath(os.path.join(base_dir, p))
        value["path"] = p
    return value


def root_dir():
    env = os.environ.get("APPCTL_ROOT_DIR")
    if env:
        return env
    return os.path.join(os.path.expanduser("~"), ".appctl")


def global_config_path():
    env = os.environ.get("APPCTL_CONFIG_PATH")
    if env:
        return env
    return os.path.join(root_dir(), "config", "config.yml")


def packages_dir():
    env = os.environ.get("APPCTL_PACKAGES_DIR")
    if env:
        return env
    return os.path.join(root_dir(), "packages")


def find_project_config(start=None):
    try:
        cur = os.path.abspath(start or os.getcwd())
    except OSError:
        return None
    while True:
        for name in PROJECT_CONFIG_NAMES:
            candidate = os.path.join(cur, name)
            if os.path.isfile(candidate):
                return candidate
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def ensure_global_defaults(path):
    """Make sure the global config contains locale and installer_version."""
    existing = {}
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read()
            existing = _load_yaml_text(text) or {}
        except Exception:
            return
        if not isinstance(existing, dict):
            return
    else:
        text = ""
    missing = [(k, d) for k, d in (("locale", "en_US"), ("installer_version", "stable"))
               if k not in existing]
    if not missing:
        return
    addition = ""
    if text and not text.endswith("\n"):
        addition += "\n"
    for key, default in missing:
        addition += "{}: {}\n".format(key, default)
    new_text = text + addition
    try:
        check = _load_yaml_text(new_text)
        ok = isinstance(check, dict) and all(k in check for k, _ in missing)
    except Exception:
        ok = False
    if not ok:
        # Appending would yield invalid YAML (e.g. a flow-style `{}` document);
        # rewrite the whole file with the merged content instead.
        merged = dict(existing)
        for key, default in missing:
            merged[key] = default
        if _yaml is not None:
            new_text = _yaml.safe_dump(merged, default_flow_style=False, sort_keys=False)
        else:
            new_text = json.dumps(merged, indent=2) + "\n"
    try:
        directory = os.path.dirname(os.path.abspath(path))
        if not os.path.isdir(directory):
            os.makedirs(directory)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(new_text)
    except OSError as exc:
        raise ConfigError("Unable to write global config file '{}': {}".format(
            path, exc.strerror or exc))


def _normalize_param(name, value):
    if name == "disabled_commands":
        if value is None:
            return []
        if isinstance(value, str):
            return [v.strip() for v in value.split(",") if v.strip()]
        if isinstance(value, list):
            return [str(v) for v in value]
        return [str(value)]
    return value


def load_configuration():
    """Load global + project config into CONFIG / ALIASES."""
    CONFIG.clear()
    ALIASES.clear()
    gpath = global_config_path()
    CONFIG_PATHS["global"] = gpath
    ensure_global_defaults(gpath)
    gdata, _ = load_config_file(gpath)
    ppath = find_project_config()
    CONFIG_PATHS["project"] = ppath
    pdata, pmerge = load_config_file(ppath) if ppath else ({}, False)

    for name, (_rt, in_file, default, _d) in CONFIG_SPEC.items():
        CONFIG[name] = list(default) if isinstance(default, list) else default
    for data, append in ((gdata, False), (pdata, pmerge)):
        for name, value in data.items():
            if name not in CONFIG_SPEC or not CONFIG_SPEC[name][1]:
                continue
            value = _normalize_param(name, value)
            if append and isinstance(value, list) and isinstance(CONFIG.get(name), list):
                CONFIG[name] = CONFIG[name] + value
            else:
                CONFIG[name] = value

    for data in (gdata, pdata):
        for key, value in data.items():
            if isinstance(key, str) and key.startswith("@"):
                ALIASES[key] = value

    runtime_alias = os.environ.get("APPCTL_RUNTIME_ALIAS")
    if runtime_alias:
        try:
            parsed = json.loads(runtime_alias)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            cwd = os.getcwd()
            for key, value in parsed.items():
                if not isinstance(key, str):
                    continue
                if not key.startswith("@"):
                    key = "@" + key
                if isinstance(value, dict):
                    value = _absolutize_alias(value, cwd)
                ALIASES[key] = value

    if ALIASES and "@all" not in ALIASES:
        ALIASES["@all"] = ALL_MARKER


def apply_runtime_config(runtime):
    for name, (rt, _f, _default, _d) in CONFIG_SPEC.items():
        if rt and name in runtime:
            CONFIG[name] = runtime[name]
    RUNTIME.update({k: CONFIG[k] for k in ("debug", "quiet", "color") if k in CONFIG})
    RUNTIME.update(runtime)


# ---------------------------------------------------------------------------
# Aliases
# ---------------------------------------------------------------------------

def all_alias_members():
    names = [k for k in ALIASES
             if k != "@all" and not isinstance(ALIASES[k], list)]
    return sorted(names, key=lambda n: (n.lower(), n))


def alias_not_found(name):
    msg = "Alias '{}' not found.".format(name)
    options = sorted(ALIASES.keys(), key=lambda n: (n.lower(), n))
    best, best_dist = None, None
    for opt in options:
        d = levenshtein(opt, name)
        if best_dist is None or d < best_dist:
            best, best_dist = opt, d
    if best is not None and best_dist <= 2 and best != name:
        msg += "\nDid you mean '{}'?".format(best)
    error(msg)


def parse_ssh(value):
    value = str(value)
    m = re.match(r"^(?:(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*)://)?"
                 r"(?:(?P<user>[^@/]+)@)?"
                 r"(?P<host>\[[^\]]+\]|[^:/~]+)?"
                 r"(?::(?P<port>\d+))?"
                 r"(?P<path>[/~].*)?$", value)
    if not m:
        return {"host": value}
    return {k: v for k, v in m.groupdict().items() if v}


def run_remote(alias_cfg, argv):
    info = parse_ssh(alias_cfg["ssh"])
    host = info.get("host", "")
    if info.get("user"):
        host = "{}@{}".format(info["user"], host)
    path = info.get("path") or alias_cfg.get("path")
    parts = [PROG]
    if path:
        parts.append("--path={}".format(path))
    for key in ("url", "user", "http"):
        if alias_cfg.get(key):
            parts.append("--{}={}".format(key, alias_cfg[key]))
    parts.extend(argv)
    remote_cmd = " ".join(shlex.quote(str(p)) for p in parts)
    pre = os.environ.get("APPCTL_SSH_PRE_CMD")
    if pre:
        remote_cmd = "{} && {}".format(pre, remote_cmd)
    cmd = ["ssh", "-q"]
    if info.get("port"):
        cmd += ["-p", info["port"]]
    cmd += ["-T", host, remote_cmd]
    debug("Running SSH command: " + " ".join(shlex.quote(c) for c in cmd))
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        code = subprocess.call(cmd)
    except OSError:
        code = 255
    if code == 255:
        sys.stderr.write("Error: Cannot connect over SSH using provided configuration.\n")
    return code


def run_with_alias(name, argv, depth=0):
    """Run argv against the alias `name`. Returns exit code."""
    if name == "@all" and (not ALIASES or isinstance(ALIASES.get("@all"), str)):
        members = all_alias_members()
        if not members:
            error("Cannot use '@all' when no aliases are registered.")
        return run_group(members, argv, depth)
    if name not in ALIASES:
        alias_not_found(name)
    value = ALIASES[name]
    if isinstance(value, list):
        invalid = []
        for member in value:
            if not isinstance(member, str) or not ALIAS_RE.match(member) \
                    or member not in ALIASES or member == name:
                if str(member) not in invalid:
                    invalid.append(str(member))
        if invalid:
            error("Group '{}' contains one or more invalid aliases: {}.".format(
                name, ", ".join(invalid)))
        members = []
        for member in value:
            if member not in members:
                members.append(member)
        return run_group(members, argv, depth)
    if not isinstance(value, dict):
        value = {}
    if value.get("ssh"):
        return run_remote(value, argv)
    try:
        return execute(argv, alias_cfg=value)
    except CLIExit as exc:
        return exc.code


def run_group(members, argv, depth):
    if depth > 10:
        error("Alias group nesting is too deep.")
    code = 0
    for member in members:
        out(member)
        sys.stdout.flush()
        try:
            rc = run_with_alias(member, argv, depth + 1)
        except CLIExit as exc:
            rc = exc.code
        sys.stdout.flush()
        sys.stderr.flush()
        if rc:
            code = rc
    return code


def check_disabled(cmd):
    disabled = CONFIG.get("disabled_commands") or []
    if not disabled:
        return
    path = cmd.path
    parts = path.split()
    for i in range(1, len(parts) + 1):
        prefix = " ".join(parts[:i])
        if prefix in disabled:
            error("The '{}' command has been disabled.".format(prefix))


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def validate_and_prepare(cmd, args, assoc_list):
    specs = cmd.specs
    pos_specs = [s for s in specs if s["type"] == "positional"]
    required_pos = [s for s in pos_specs if not s["optional"]]
    repeating = any(s["repeating"] for s in pos_specs)

    # 1. Missing required positionals -> usage on STDOUT, exit 1.
    if len(args) < len(required_pos):
        out("usage: " + cmd.usage_line())
        raise CLIExit(1)

    # 2. Too many positionals.
    if not repeating and len(args) > len(pos_specs):
        extra = args[len(pos_specs):]
        error("Too many positional arguments: " + " ".join(extra))

    # Build assoc dict (last value wins).
    assoc = {}
    for key, value in assoc_list:
        assoc[key] = value

    assoc_specs = {s["name"]: s for s in specs if s["type"] in ("assoc", "flag")}
    has_generic = any(s["type"] == "generic" for s in specs)

    errors = []
    # 3. Required associative arguments.
    for s in specs:
        if s["type"] != "assoc" or s["optional"]:
            continue
        key = s["name"]
        if key not in assoc or assoc[key] == "" or assoc[key] is False:
            errors.append("missing --{} parameter".format(key))
        elif assoc[key] is True and not s["value_optional"]:
            errors.append("--{} parameter needs a value".format(key))

    # 4. Unknown associative arguments.
    if not has_generic:
        known = sorted(assoc_specs.keys())
        reported = set()
        for key, _ in assoc_list:
            if key in assoc_specs or key in reported:
                continue
            reported.add(key)
            msg = "unknown --{} parameter".format(key)
            suggestion = get_suggestion(key, known)
            if suggestion:
                msg += "\nDid you mean '--{}'?".format(suggestion)
            errors.append(msg)

    if errors:
        error("Parameter errors:\n" + "\n".join(" " + e for e in errors))

    # Apply defaults for omitted optional arguments.
    for s in specs:
        if s["type"] in ("assoc", "flag") and s["name"] not in assoc:
            if s["name"] in cmd.defaults:
                assoc[s["name"]] = cmd.defaults[s["name"]]
            elif s["type"] == "flag":
                assoc[s["name"]] = False
    args = list(args)
    for idx, s in enumerate(pos_specs):
        if idx >= len(args) and s["name"] in cmd.defaults and not s["repeating"]:
            args.append(cmd.defaults[s["name"]])
    return args, assoc


# ---------------------------------------------------------------------------
# Help rendering
# ---------------------------------------------------------------------------

def format_listing(commands, indent="  "):
    if not commands:
        return []
    width = max(len(c.name) for c in commands)
    lines = []
    for c in commands:
        lines.append("{}{}  {}".format(indent, c.name.ljust(width), c.shortdesc).rstrip())
    return lines


def show_top_help(root):
    out("usage: {} <command> [<subcommand>] [<args>] [--<flags>]".format(PROG))
    out()
    out("Available commands:")
    out()
    for line in format_listing(root.sorted_subcommands()):
        out(line)
    out()
    out("See '{} help <command>' for more information on a specific command.".format(PROG))


def show_command_usage(cmd):
    """Usage for a command that has subcommands (namespace)."""
    lines = []
    for sub in cmd.sorted_subcommands():
        lines.append(sub.usage_line())
    for i, line in enumerate(lines):
        prefix = "usage: " if i == 0 else "   or: "
        out(prefix + line)
    out()
    out("See '{} help {} <command>' for more information on a specific command.".format(
        PROG, cmd.path))


def show_command_help(cmd):
    out("NAME")
    out()
    out("  {} {}".format(PROG, cmd.path))
    out()
    if cmd.shortdesc:
        out("DESCRIPTION")
        out()
        out("  " + cmd.shortdesc)
        out()
    out("SYNOPSIS")
    out()
    out("  " + cmd.usage_line())
    if cmd.alias:
        out()
        out("ALIAS")
        out()
        out("  " + cmd.alias)
    if cmd.subcommands:
        out()
        out("SUBCOMMANDS")
        out()
        for line in format_listing(cmd.sorted_subcommands()):
            out(line)
    if cmd.defaults:
        out()
        out("DEFAULTS")
        out()
        for key in sorted(cmd.defaults):
            out("  {}: {}".format(key, cmd.defaults[key]))


# ---------------------------------------------------------------------------
# Command resolution
# ---------------------------------------------------------------------------

def resolve(root, positional):
    """Walk the command tree. Returns (command, remaining_args)."""
    if not positional:
        return root, []
    first = positional[0]
    cmd = root.find_subcommand(first)
    if cmd is None:
        msg = ("'{}' is not a registered {} command. "
               "See '{} help' for available commands.").format(first, PROG, PROG)
        suggestion = get_suggestion(first, root.subcommands.keys())
        if suggestion:
            msg += "\nDid you mean '{}'?".format(suggestion)
        error(msg)
    i = 1
    while i < len(positional) and cmd.subcommands:
        token = positional[i]
        sub = cmd.find_subcommand(token)
        if sub is None:
            if cmd.handler is not None:
                break  # remaining tokens are arguments for cmd
            msg = ("'{}' is not a registered subcommand of '{}'. "
                   "See '{} help {}' for available subcommands.").format(
                       token, cmd.path, PROG, cmd.path)
            suggestion = get_suggestion(token, cmd.subcommands.keys())
            if suggestion:
                msg += "\nDid you mean '{}'?".format(suggestion)
            error(msg)
        cmd = sub
        i += 1
    return cmd, positional[i:]


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------

def generic_handler(cmd, args, assoc):
    payload = {"command": cmd.path, "args": args, "assoc_args": assoc}
    success("Executed '{}'.".format(cmd.path))
    out(json.dumps(payload, sort_keys=True))


def help_handler(root):
    def handler(cmd, args, assoc):
        if not args:
            show_top_help(root)
            return
        target, rest = resolve(root, args)
        if rest:
            # Extra tokens under a leaf command: treat as unknown subcommand.
            msg = ("'{}' is not a registered subcommand of '{}'. "
                   "See '{} help {}' for available subcommands.").format(
                       rest[0], target.path, PROG, target.path)
            error(msg)
        show_command_help(target)
    return handler


def cli_version_handler(cmd, args, assoc):
    out("{} {}".format(PROG, VERSION))


def cli_info_handler(cmd, args, assoc):
    fmt = assoc.get("format", "list")
    info = {
        "name": PROG,
        "version": VERSION,
        "python_version": "{}.{}.{}".format(*sys.version_info[:3]),
        "strict_args_mode": bool(os.environ.get("APPCTL_STRICT_ARGS_MODE")),
        "packages_dir": packages_dir(),
        "global_config": CONFIG_PATHS.get("global") or "",
        "project_config": CONFIG_PATHS.get("project") or "",
    }
    if fmt == "json":
        out(json.dumps(info, sort_keys=True))
    else:
        for key in sorted(info):
            out("{}:\t{}".format(key, info[key]))


def echo_handler(cmd, args, assoc):
    out(" ".join(args))


def cli_param_dump_handler(cmd, args, assoc):
    data = {}
    for name in sorted(CONFIG_SPEC):
        rt, in_file, default, desc = CONFIG_SPEC[name]
        if name in HIDDEN_PARAMS:
            continue
        entry = {"runtime": rt, "file": in_file, "default": default, "desc": desc}
        if assoc.get("with-values"):
            entry["current"] = CONFIG.get(name)
        data[name] = entry
    if assoc.get("format") == "var_export":
        for name in sorted(data):
            out("{}: {}".format(name, json.dumps(data[name], sort_keys=True)))
    else:
        out(json.dumps(data, sort_keys=True))


def _alias_display():
    return {k: v for k, v in sorted(ALIASES.items(), key=lambda kv: (kv[0].lower(), kv[0]))}


def cli_alias_list_handler(cmd, args, assoc):
    data = _alias_display()
    if assoc.get("format") == "json":
        out(json.dumps(data))
    elif data:
        out(_dump_yaml(data))


def cli_alias_get_handler(cmd, args, assoc):
    key = args[0]
    if not key.startswith("@"):
        key = "@" + key
    if key not in ALIASES:
        alias_not_found(key)
    value = ALIASES[key]
    if isinstance(value, (dict, list)):
        out(_dump_yaml(value))
    else:
        out(str(value))


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

def build_tree():
    root = Command("", shortdesc="Manage applications from the command line.")
    G = generic_handler

    _register(root, "help", "Gets help on appctl, or on a specific command.",
              "[<command>...]", help_handler(root))

    # cli
    _register(root, "cli", "Reviews current appctl info and checks for updates.")
    _register(root, "cli version", "Prints appctl version.", "", cli_version_handler)
    _register(root, "cli info", "Prints various details about the appctl environment.",
              "[--format=<format>]", cli_info_handler, defaults={"format": "list"})
    _register(root, "cli check-update", "Checks for appctl updates.",
              "[--patch] [--minor] [--major] [--format=<format>]", G,
              defaults={"format": "table"})
    _register(root, "cli param-dump", "Dumps the list of global parameters, as JSON.",
              "[--with-values] [--format=<format>]", cli_param_dump_handler,
              defaults={"format": "json"}).hidden = True
    _register(root, "cli alias", "Retrieves, sets and updates aliases.").hidden = True
    _register(root, "cli alias list", "Lists available aliases.",
              "[--format=<format>]", cli_alias_list_handler, defaults={"format": "yaml"})
    _register(root, "cli alias get", "Gets the value for an alias.",
              "<key>", cli_alias_get_handler)

    # site
    _register(root, "site", "Creates, deletes, lists and manages sites.")
    _register(root, "site create", "Creates a site.",
              "<site-name> --type=<type> [--title=<title>] [--email=<email>] "
              "[--force] [--[no-]color] [--url=<url>] [--porcelain]", G,
              alias="new")
    _register(root, "site delete", "Deletes a site.",
              "<site-name> [--yes] [--keep-tables]", G)
    _register(root, "site list", "Lists all sites.",
              "[--field=<field>] [--fields=<fields>] [--format=<format>]", G,
              alias="ls", defaults={"format": "table"})
    _register(root, "site empty", "Empties a site of its content.",
              "<site-name> [--uploads] [--yes]", G)
    _register(root, "site meta", "Adds, updates, deletes, and lists site metadata.")
    _register(root, "site meta get", "Gets meta field value.",
              "<site-name> <key> [--format=<format>]", G, defaults={"format": "var_export"})
    _register(root, "site meta set", "Sets a meta field value.",
              "<site-name> <key> <value>", G)
    _register(root, "site meta delete", "Deletes a meta field.",
              "<site-name> <key>", G)
    _register(root, "site meta list", "Lists all metadata of a site.",
              "<site-name> [--keys=<keys>] [--format=<format>]", G,
              defaults={"format": "table"})

    # config
    _register(root, "config", "Generates and reads configuration values.")
    _register(root, "config create", "Generates a configuration file.",
              "--dbname=<dbname> --dbuser=<dbuser> [--dbpass=<dbpass>] "
              "[--dbhost=<dbhost>] [--dbprefix=<dbprefix>] [--force]", G,
              defaults={"dbhost": "localhost", "dbprefix": "app_"})
    _register(root, "config get","Gets the value of a configuration key.",
              "<name> [--type=<type>] [--format=<format>]", G,
              defaults={"type": "all", "format": "var_export"})
    _register(root, "config set", "Sets the value of a configuration key.",
              "<name> <value> [--add] [--raw] [--type=<type>]", G,
              defaults={"type": "all"})
    _register(root, "config delete", "Deletes a configuration key.",
              "<name> [--type=<type>]", G, defaults={"type": "all"})
    _register(root, "config list", "Lists configuration values.",
              "[<filter>...] [--fields=<fields>] [--format=<format>] [--strict]", G,
              defaults={"format": "table"})

    # cache
    _register(root, "cache", "Adds, removes, fetches, and flushes the object cache.")
    _register(root, "cache add", "Adds a value to the cache.",
              "<key> <value> [<group>] [<expiration>]", G,
              defaults={"group": "default", "expiration": 0})
    _register(root, "cache get", "Gets a value from the cache.",
              "<key> [<group>]", G, defaults={"group": "default"})
    _register(root, "cache set", "Sets a value in the cache.",
              "<key> <value> [<group>] [<expiration>]", G,
              defaults={"group": "default", "expiration": 0})
    _register(root, "cache delete", "Removes a value from the cache.",
              "<key> [<group>]", G, defaults={"group": "default"})
    _register(root, "cache flush", "Flushes the object cache.", "", G)
    _register(root, "cache incr", "Increments a value in the cache.",
              "<key> [<offset>] [<group>]", G, defaults={"offset": 1, "group": "default"})
    _register(root, "cache decr", "Decrements a value in the cache.",
              "<key> [<offset>] [<group>]", G, defaults={"offset": 1, "group": "default"})

    # db
    _register(root, "db", "Performs basic database operations.")
    _register(root, "db create", "Creates a new database.", "[--dbuser=<value>] [--dbpass=<value>]", G)
    _register(root, "db drop", "Deletes the existing database.", "[--yes]", G)
    _register(root, "db export", "Exports the database to a file or to STDOUT.",
              "[<file>] [--tables=<tables>] [--exclude_tables=<tables>] [--porcelain]", G)
    _register(root, "db import", "Imports a database from a file or from STDIN.",
              "[<file>] [--skip-optimization]", G)
    _register(root, "db query", "Executes a SQL query against the database.",
              "[<sql>] [--<field>=<value>]", G)
    _register(root, "db cli", "Opens a MySQL console using credentials.",
              "[--database=<database>] [--default-character-set=<character-set>] [--<field>=<value>]",
              G, alias="connect")

    # eval
    _register(root, "eval", "Executes arbitrary code.", "<code> [--skip-app]", G)
    _register(root, "echo", "Prints its positional arguments.", "<text>...", echo_handler)

    # option
    _register(root, "option", "Retrieves and sets options.")
    _register(root, "option add", "Adds a new option value.",
              "<key> [<value>] [--format=<format>] [--autoload=<autoload>]", G,
              defaults={"format": "plaintext"})
    _register(root, "option get", "Gets the value for an option.",
              "<key> [--format=<format>]", G, defaults={"format": "var_export"})
    _register(root, "option update", "Updates an option value.",
              "<key> [<value>] [--autoload=<autoload>] [--format=<format>]", G,
              defaults={"format": "plaintext"})
    _register(root, "option delete", "Deletes an option.", "<key>...", G)
    _register(root, "option list", "Lists options and their values.",
              "[--search=<pattern>] [--exclude=<pattern>] [--autoload=<value>] "
              "[--field=<field>] [--fields=<fields>] [--format=<format>]", G,
              defaults={"format": "table"})

    # plugin
    _register(root, "plugin", "Manages plugins, including installs, activations, and updates.")
    _register(root, "plugin install", "Installs one or more plugins.",
              "<plugin>... [--version=<version>] [--force] [--activate]", G)
    _register(root, "plugin activate", "Activates one or more plugins.",
              "[<plugin>...] [--all] [--network]", G)
    _register(root, "plugin deactivate", "Deactivates one or more plugins.",
              "[<plugin>...] [--uninstall] [--all] [--network]", G)
    _register(root, "plugin delete", "Deletes plugin files without deactivating or uninstalling.",
              "[<plugin>...] [--all]", G, alias="remove")
    _register(root, "plugin list", "Gets a list of plugins.",
              "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>]", G,
              defaults={"format": "table"})
    _register(root, "plugin update", "Updates one or more plugins.",
              "[<plugin>...] [--all] [--minor] [--patch] [--dry-run]", G)

    # post
    _register(root, "post", "Manages posts, content, and meta.")
    _register(root, "post create", "Creates a new post.",
              "[<file>] [--post_title=<post_title>] [--post_content=<post_content>] "
              "[--post_status=<post_status>] [--post_type=<post_type>] [--porcelain]", G,
              defaults={"post_status": "draft", "post_type": "post"})
    _register(root, "post get", "Gets details about a post.",
              "<id> [--field=<field>] [--fields=<fields>] [--format=<format>]", G,
              defaults={"format": "table"})
    _register(root, "post update", "Updates one or more existing posts.",
              "<id>... [--<field>=<value>] [--defer-term-counting]", G)
    _register(root, "post delete", "Deletes an existing post.",
              "<id>... [--force] [--defer-term-counting]", G)
    _register(root, "post list", "Gets a list of posts.",
              "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>]", G,
              defaults={"format": "table"})

    # theme
    _register(root, "theme", "Manages themes, including installs, activations, and updates.")
    _register(root, "theme activate", "Activates a theme.", "<theme>", G)
    _register(root, "theme install", "Installs one or more themes.",
              "<theme>... [--version=<version>] [--force] [--activate]", G)
    _register(root, "theme delete", "Deletes one or more themes.",
              "[<theme>...] [--all] [--force]", G)
    _register(root, "theme list", "Gets a list of themes.",
              "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>]", G,
              defaults={"format": "table"})

    # user
    _register(root, "user", "Manages users, along with their roles, capabilities, and meta.")
    _register(root, "user create", "Creates a new user.",
              "<user-login> <user-email> [--role=<role>] [--user_pass=<password>] "
              "[--display_name=<name>] [--send-email] [--porcelain]", G,
              defaults={"role": "subscriber"})
    _register(root, "user get", "Gets details about a user.",
              "<user> [--field=<field>] [--fields=<fields>] [--format=<format>]", G,
              defaults={"format": "table"})
    _register(root, "user update", "Updates an existing user.",
              "<user>... [--user_pass=<password>] [--display_name=<name>] "
              "[--user_email=<email>] [--skip-email] [--<field>=<value>]", G)
    _register(root, "user delete", "Deletes one or more users.",
              "<user>... [--network] [--reassign=<user-id>] [--yes]", G)
    _register(root, "user list", "Lists users.",
              "[--role=<role>] [--<field>=<value>] [--field=<field>] "
              "[--fields=<fields>] [--format=<format>]", G,
              defaults={"format": "table"})
    return root


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def rewrite_args(argv):
    argv = list(argv)
    if "--help" in argv:
        rest = [a for a in argv if a != "--help"]
        positional = [a for a in rest if not a.startswith("--")]
        others = [a for a in rest if a.startswith("--")]
        return ["help"] + positional + others
    if "--version" in argv:
        positional = [a for a in argv if not a.startswith("--")]
        if not positional:
            rest = [a for a in argv if a != "--version"]
            return ["cli", "version"] + rest
    return argv


def run(argv):
    try:
        load_configuration()
    except ConfigError as exc:
        error(str(exc))
    if argv and argv[0].startswith("@"):
        name = argv[0]
        return run_with_alias(name, argv[1:])
    return execute(argv)


def execute(argv, alias_cfg=None):
    root = build_tree()
    if not argv:
        show_top_help(root)
        return 0

    argv = rewrite_args(argv)
    strict = bool(os.environ.get("APPCTL_STRICT_ARGS_MODE"))
    positional, assoc_list, runtime = split_args(argv, strict)
    if alias_cfg:
        merged = {}
        for key, value in alias_cfg.items():
            if key in GLOBAL_PARAMS:
                merged[key] = value
        merged.update(runtime)
        runtime = merged
    RUNTIME.clear()
    apply_runtime_config(runtime)
    debug("global config: {}".format(CONFIG_PATHS["global"]))
    debug("project config: {}".format(CONFIG_PATHS["project"]))
    debug("runtime config: " + json.dumps(runtime, sort_keys=True))

    cmd, args = resolve(root, positional)
    if cmd is not root and cmd.path != "help":
        check_disabled(cmd)
    if cmd is root:
        if assoc_list:
            # Flags but no command: validate against an empty synopsis.
            validate_and_prepare(Command("", synopsis=""), [], assoc_list)
        show_top_help(root)
        return 0

    if cmd.handler is None:
        show_command_usage(cmd)
        return 0

    args, assoc = validate_and_prepare(cmd, args, assoc_list)
    debug("running '{}' with args={} assoc={}".format(
        cmd.path, json.dumps(args), json.dumps(assoc, sort_keys=True)))
    cmd.handler(cmd, args, assoc)
    return 0


def main():
    try:
        code = run(sys.argv[1:])
    except CLIExit as exc:
        code = exc.code
    sys.stdout.flush()
    sys.exit(code)


if __name__ == "__main__":
    main()
