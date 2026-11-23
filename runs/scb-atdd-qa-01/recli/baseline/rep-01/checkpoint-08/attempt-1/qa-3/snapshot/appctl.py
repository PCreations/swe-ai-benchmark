#!/usr/bin/env python3
"""appctl - hierarchical command-line dispatcher.

Usage: python appctl.py [<command>] [<subcommand>] [<args>] [--<flags>]
"""

import csv
import errno
import datetime
import io
import json
import os
import re
import select
import shlex
import shutil
import subprocess
import sys
import time

try:  # pragma: no cover - import guard
    import yaml as _yaml
except Exception:  # pragma: no cover
    _yaml = None

PROG = "appctl"
VERSION = "1.0.0"

# Let required/exec'd code `import appctl` and share this module's state.
if __name__ == "__main__":
    sys.modules.setdefault("appctl", sys.modules[__name__])


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

class CLIExit(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


RUNTIME = {}
START_TIME = time.time()

# ---------------------------------------------------------------------------
# File logging
# ---------------------------------------------------------------------------

LOG_STATE = {"enabled": True}
SENSITIVE_PLACEHOLDER = "[sensitive content redacted]"


def log_path():
    return os.path.join(root_dir(), "logs", "appctl.log")


def utc_timestamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _log_raw(text):
    if not LOG_STATE["enabled"]:
        return
    path = log_path()
    try:
        directory = os.path.dirname(path)
        if not os.path.isdir(directory):
            os.makedirs(directory)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text)
    except OSError:
        pass


def log_entry(msg):
    """Append a message to the log file; every line carries a UTC timestamp."""
    ts = utc_timestamp()
    lines = str(msg).split("\n")
    _log_raw("".join("[{}] {}\n".format(ts, line) for line in lines))


def log_delimiter():
    _log_raw("=" * 72 + "\n")
    log_entry("Invocation started (pid {})".format(os.getpid()))


# ---------------------------------------------------------------------------
# Colorization
# ---------------------------------------------------------------------------

COLORS = {
    "Error": "\033[1;31m",
    "Warning": "\033[1;33m",
    "Success": "\033[1;32m",
    "Debug": "\033[1;34m",
}
RESET = "\033[0m"


def _truthy(value):
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    low = str(value).strip().lower()
    if low in ("1", "true", "yes", "on", "always", "force"):
        return True
    if low in ("0", "false", "no", "off", "never", "none"):
        return False
    return None


def use_color():
    value = RUNTIME.get("color", CONFIG.get("color", "auto"))
    forced = _truthy(value)
    if forced is not None:
        return forced
    try:
        tty = sys.stdout.isatty()
    except (AttributeError, ValueError):
        tty = False
    return bool(tty) and os.name != "nt" and not sys.platform.startswith("win")


def colorize_prefix(label):
    prefix = label + ":"
    if use_color():
        return COLORS.get(label.split(" ")[0], "") + prefix + RESET
    return prefix


# ---------------------------------------------------------------------------
# Message categories
# ---------------------------------------------------------------------------

def out(msg=""):
    sys.stdout.write(str(msg) + "\n")


def success(msg):
    if not RUNTIME.get("quiet"):
        out(colorize_prefix("Success") + " " + msg)


def info(msg, sensitive=False):
    """General informational output: STDOUT + log file, suppressed by --quiet."""
    if RUNTIME.get("quiet"):
        return
    out(msg)
    log_entry(SENSITIVE_PLACEHOLDER if sensitive else msg)


def _error_box(lines):
    width = max(len(l) for l in lines) if lines else 0
    border = "+" + "-" * (width + 2) + "+"
    body = ["| " + l.ljust(width) + " |" for l in lines]
    color = use_color()
    if color:
        on = "\033[1;37;41m"
        border = on + border + RESET
        body = [on + b + RESET for b in body]
    return "\n".join([border] + body + [border])


def error(msg, code=1, sensitive=False):
    """Write an error to STDERR, log it (unless sensitive) and exit."""
    if isinstance(msg, (list, tuple)):
        lines = [str(l) for l in msg]
        text = "\n".join(lines)
        sys.stderr.write(colorize_prefix("Error") + "\n" + _error_box(lines) + "\n")
    else:
        text = str(msg)
        sys.stderr.write(colorize_prefix("Error") + " " + text + "\n")
    if sensitive:
        log_entry("Error: " + SENSITIVE_PLACEHOLDER)
    else:
        log_entry("Error: " + text)
    raise CLIExit(code)


def error_multi_line(lines, code=1):
    error(list(lines), code)


def _debug_setting():
    value = RUNTIME.get("debug")
    if value is None or value is False or value == "":
        return None
    if value is True:
        return True
    forced = _truthy(value)
    if forced is not None:
        return True if forced else None
    return str(value)


def debug(msg, group=None):
    setting = _debug_setting()
    if setting is None:
        return
    if setting is not True and group != setting:
        return
    elapsed = "({:.3f}s)".format(time.time() - START_TIME)
    label = "Debug" if setting is True else "Debug ({})".format(setting)
    sys.stderr.write(colorize_prefix(label) + " " + msg + " " + elapsed + "\n")
    log_entry(label + ": " + msg + " " + elapsed)


def warning(msg):
    if not RUNTIME.get("quiet"):
        sys.stderr.write(colorize_prefix("Warning") + " " + msg + "\n")
    log_entry("Warning: " + msg)


# ---------------------------------------------------------------------------
# User input
# ---------------------------------------------------------------------------

def prompt(question):
    """Display `question`, read one line from STDIN, return it trimmed/lowercased."""
    sys.stdout.write(question)
    sys.stdout.flush()
    try:
        line = sys.stdin.readline() if sys.stdin is not None else ""
    except (OSError, ValueError):
        line = ""
    return line.strip().lower()


def confirm(question, assoc=None):
    """Ask a [y/n] question. Returns True when confirmed."""
    if assoc and assoc.get("yes") not in (None, False):
        return True
    answer = prompt(question + " [y/n] ")
    if answer != "y":
        warning("Operation cancelled.")
        return False
    return True


def read_stdin_value(timeout=0.5):
    """Read all of STDIN if it is piped and readable; None otherwise."""
    stream = sys.stdin
    if stream is None:
        return None
    try:
        if stream.isatty():
            return None
        fd = stream.fileno()
    except (AttributeError, ValueError, OSError):
        return None
    try:
        import stat as _stat
        mode = os.fstat(fd).st_mode
        if _stat.S_ISREG(mode) or _stat.S_ISCHR(mode):
            timeout = 0
        elif _stat.S_ISFIFO(mode) or _stat.S_ISSOCK(mode):
            timeout = max(timeout, 15.0)
    except OSError:
        pass
    try:
        ready, _, _ = select.select([fd], [], [], timeout)
    except (OSError, ValueError):
        ready = [fd]
    if not ready:
        return None
    try:
        data = stream.read()
    except (OSError, ValueError):
        return None
    return data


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
        # Index of an optional positional that may be read from STDIN.
        self.stdin_arg = None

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
    "skip-tty": "flag",
    "custom-compose": "value",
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
    "skip-tty": (True, True, False, "Skip TTY allocation."),
    "custom-compose": (True, True, None, "Custom compose file."),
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

    CONFIG_PATHS.pop("_ssh", None)
    requires, execs = [], []
    for data, path in ((gdata, gpath), (pdata, ppath)):
        base = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
        req = data.get("require")
        for item in (req if isinstance(req, list) else [req] if req else []):
            item = os.path.expanduser(str(item))
            requires.append(item if os.path.isabs(item) else os.path.join(base, item))
        ex = data.get("exec")
        for item in (ex if isinstance(ex, list) else [ex] if ex else []):
            execs.append(str(item))
    CONFIG_PATHS["_require"] = requires
    CONFIG_PATHS["_exec"] = execs
    for data in (gdata, pdata):
        if isinstance(data.get("ssh"), str) and data.get("ssh").strip():
            CONFIG_PATHS["_ssh"] = data["ssh"].strip()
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
    result = process_run(cmd)
    if result.return_code == 127 and not result.stdout and shutil.which("ssh") is None:
        code = 255
    else:
        code = result.return_code
        if result.stdout:
            sys.stdout.write(result.stdout)
            sys.stdout.flush()
        if result.stderr:
            sys.stderr.write(result.stderr)
            sys.stderr.flush()
    if code == 255:
        msg = "Cannot connect over SSH using provided configuration."
        sys.stderr.write(colorize_prefix("Error") + " " + msg + "\n")
        log_entry("Error: " + msg)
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

    # 1. Missing positional: try STDIN first, then usage on STDOUT, exit 1.
    stdin_slot = len(args) < len(required_pos) or (
        cmd.stdin_arg is not None and len(args) == cmd.stdin_arg)
    if stdin_slot:
        raw = read_stdin_value()
        if raw is not None and raw != "":
            fmt = None
            for key, value in assoc_list:
                if key == "format":
                    fmt = value
            if fmt == "json":
                try:
                    value = json.loads(raw)
                except ValueError:
                    error("Invalid JSON: " + raw.strip(), sensitive=True)
            else:
                value = raw[:-1] if raw.endswith("\n") else raw
                if value.endswith("\r"):
                    value = value[:-1]
            args = list(args) + [value]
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
            if stdin_slot and key == "format":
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

FORMATS = ("table", "csv", "json", "yaml", "count", "ids")


def _cell(value):
    """Stringify a value for table/csv output."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, dict, tuple)):
        return json.dumps(value)
    return str(value)


def _ascii_table(headers, rows):
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    border = "+" + "+".join("-" * (w + 2) for w in widths) + "+"

    def line(cells):
        return "|" + "|".join(" " + c.ljust(w) + " " for c, w in zip(cells, widths)) + "|"

    lines = [border, line(headers), border]
    lines.extend(line(r) for r in rows)
    lines.append(border)
    return "\n".join(lines)


class Formatter:
    """Renders a list of items according to --format / --fields / --field."""

    def __init__(self, assoc, fields, prefix=None, id_field=None):
        self.assoc = assoc
        self.default_fields = list(fields)
        self.prefix = prefix
        self.id_field = id_field

    def _keys(self, items):
        keys = list(self.default_fields)
        for item in items:
            for key in item:
                if key not in keys:
                    keys.append(key)
        return keys

    def resolve_field(self, name, keys):
        low = name.strip().lower()
        for key in keys:
            if key.lower() == low:
                return key
        if self.prefix:
            prefixed = (self.prefix + "_" + low).lower()
            for key in keys:
                if key.lower() == prefixed:
                    return key
        error("Invalid field: {}.".format(name))

    def _format(self):
        fmt = self.assoc.get("format")
        if fmt in (None, True, False, ""):
            fmt = "table"
        fmt = str(fmt).lower()
        if fmt not in FORMATS:
            error("Invalid format: {}.".format(fmt))
        return fmt

    def display_items(self, items):
        self._display(list(items), single=False)

    def display_item(self, item):
        self._display([item], single=True)

    def _display(self, items, single):
        fmt = self._format()
        keys = self._keys(items)
        field = self.assoc.get("field")
        if field not in (None, False, True, ""):
            name = self.resolve_field(str(field), keys)
            values = [item.get(name) for item in items]
            if fmt == "json":
                out(json.dumps(values[0] if single else values, indent=4))
            elif fmt == "yaml":
                out(_dump_yaml(values[0] if single else values))
            elif fmt == "count":
                out(str(len(values)))
            else:
                for value in values:
                    out(_cell(value))
            return
        fields = self.default_fields or keys
        requested = self.assoc.get("fields")
        if requested not in (None, False, True, ""):
            names = [f for f in str(requested).split(",") if f.strip()]
            fields = [self.resolve_field(f, keys) for f in names]
        rows = [{f: item.get(f) for f in fields} for item in items]

        if fmt == "count":
            out(str(len(rows)))
        elif fmt == "ids":
            id_field = self.id_field or (keys[0] if keys else None)
            out(" ".join(_cell(item.get(id_field)) for item in items))
        elif fmt == "json":
            out(json.dumps(rows[0] if single else rows, indent=4))
        elif fmt == "yaml":
            out(_dump_yaml(rows[0] if single else rows))
        elif fmt == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf, lineterminator="\n")
            if single:
                writer.writerow(["Field", "Value"])
                for f in fields:
                    writer.writerow([f, _cell(rows[0][f])])
            else:
                writer.writerow(fields)
                for row in rows:
                    writer.writerow([_cell(row[f]) for f in fields])
            sys.stdout.write(buf.getvalue())
        else:  # table
            if len(rows) == 1:
                table_rows = [[f, _cell(rows[0][f])] for f in fields]
                out(_ascii_table(["Field", "Value"], table_rows))
            elif rows:
                out(_ascii_table(fields, [[_cell(r[f]) for f in fields] for r in rows]))
            else:
                out(_ascii_table(fields, []))


# Sample datasets backing list/get commands.
# name: (fields, prefix, id_field, items)
DATASETS = {
    "post": (
        ["ID", "post_title", "post_name", "post_date", "post_status"], "post", "ID", [
            {"ID": 1, "post_title": "Hello world!", "post_name": "hello-world",
             "post_date": "2026-01-01 10:00:00", "post_status": "publish",
             "post_author": 1, "post_type": "post", "comment_count": 1,
             "tags": ["intro", "welcome"]},
            {"ID": 2, "post_title": "Sample Page", "post_name": "sample-page",
             "post_date": "2026-01-02 11:30:00", "post_status": "publish",
             "post_author": 1, "post_type": "page", "comment_count": 0,
             "tags": []},
            {"ID": 3, "post_title": "Draft, with comma", "post_name": "draft-with-comma",
             "post_date": "2026-01-03 09:15:00", "post_status": "draft",
             "post_author": 2, "post_type": "post", "comment_count": 0,
             "tags": ["draft"]},
        ]),
    "user": (
        ["ID", "user_login", "display_name", "user_email", "user_registered", "roles"],
        "user", "ID", [
            {"ID": 1, "user_login": "admin", "display_name": "Administrator",
             "user_email": "admin@example.com", "user_registered": "2026-01-01 10:00:00",
             "roles": "administrator", "user_url": "", "meta": {"locale": "en_US"}},
            {"ID": 2, "user_login": "editor", "display_name": "Ed Itor",
             "user_email": "editor@example.com", "user_registered": "2026-02-01 08:00:00",
             "roles": "editor", "user_url": "https://example.com", "meta": {}},
        ]),
    "site": (
        ["blog_id", "name", "url", "status", "last_updated", "registered"], "blog", "blog_id", [
            {"blog_id": 1, "name": "example.test", "url": "https://example.test/",
             "status": "active", "last_updated": "2026-01-05 12:00:00",
             "registered": "2026-01-01 10:00:00", "public": True,
             "tags": ["prod", "blue"], "meta": {"lang": "en"}},
            {"blog_id": 2, "name": "blog.example.test", "url": "https://blog.example.test/",
             "status": "archived", "last_updated": "2026-01-06 12:00:00",
             "registered": "2026-01-02 10:00:00", "public": False,
             "tags": ["blog"], "meta": {}},
        ]),
    "option": (
        ["option_name", "option_value"], "option", "option_id", [
            {"option_id": 1, "option_name": "siteurl", "option_value": "https://example.com",
             "autoload": "yes"},
            {"option_id": 2, "option_name": "blogname", "option_value": "My Site",
             "autoload": "yes"},
            {"option_id": 3, "option_name": "active_plugins",
             "option_value": ["akismet/akismet.py", "hello.py"], "autoload": "yes"},
        ]),
    "plugin": (
        ["name", "status", "update", "version"], None, "name", [
            {"name": "akismet", "status": "active", "update": "none", "version": "5.3",
             "title": "Akismet Anti-spam"},
            {"name": "hello", "status": "inactive", "update": "available", "version": "1.7.2",
             "title": "Hello Dolly"},
        ]),
    "theme": (
        ["name", "status", "update", "version"], None, "name", [
            {"name": "twentytwentysix", "status": "active", "update": "none", "version": "1.0",
             "title": "Twenty Twenty-Six"},
            {"name": "classic", "status": "inactive", "update": "none", "version": "2.1",
             "title": "Classic"},
        ]),
}

FORMAT_KEYS = ("format", "field", "fields")


def _filter_items(items, assoc, fields):
    result = []
    for item in items:
        keep = True
        for key, value in assoc.items():
            if key in FORMAT_KEYS or key not in item or value in (True, False):
                continue
            if _cell(item[key]) != str(value):
                keep = False
                break
        if keep:
            result.append(item)
    return result


def _stdin_items():
    """Result items supplied as JSON on STDIN (list of objects, a single
    object, or an object with an ``items`` list). None when absent/invalid."""
    if "_stdin_items_raw" not in RUNTIME:
        RUNTIME["_stdin_items_raw"] = read_stdin_value(timeout=0.5)
    raw = RUNTIME["_stdin_items_raw"]
    if raw is None or not raw.strip():
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        try:
            data = [json.loads(line) for line in raw.splitlines() if line.strip()]
        except ValueError:
            try:
                data = _load_yaml_text(raw)
            except Exception:
                return None
    if isinstance(data, dict):
        nested = None
        for key in ("items", "data", "results", "rows"):
            if isinstance(data.get(key), list):
                nested = data[key]
                break
        if nested is None:
            lists = [v for v in data.values() if isinstance(v, list) and v
                     and all(isinstance(i, dict) for i in v)]
            if len(lists) == 1 and (len(data) == 1 or all(
                    not isinstance(v, (dict, list)) or v is lists[0]
                    for v in data.values())):
                nested = lists[0]
        if nested is None and len(data) > 1 and all(
                isinstance(v, dict) and v for v in data.values()) and all(
                any(_cell(x) == str(k) for x in v.values()) for k, v in data.items()):
            nested = list(data.values())
        data = nested if nested is not None else [data]
    if isinstance(data, list) and all(isinstance(i, dict) for i in data):
        return [dict(i) for i in data]
    return None


def list_handler(entity):
    def handler(cmd, args, assoc):
        fields, prefix, id_field, items = DATASETS[entity]
        use_fields, use_items, use_id = fields, items, id_field
        supplied = _stdin_items()
        if supplied is not None:
            use_items = supplied
            keys = []
            for item in supplied:
                for key in item:
                    if key not in keys:
                        keys.append(key)
            use_fields = keys
            if use_id not in keys:
                use_id = keys[0] if keys else id_field
        data = _filter_items(use_items, assoc, use_fields)
        Formatter(assoc, use_fields, prefix, use_id).display_items(data)
    return handler


def get_handler(entity):
    def handler(cmd, args, assoc):
        fields, prefix, id_field, items = DATASETS[entity]
        target = str(args[0])
        supplied = _stdin_items()
        if supplied is not None:
            match = None
            for item in supplied:
                if target in [_cell(v) for v in item.values()]:
                    match = item
                    break
            if match is None and len(supplied) == 1:
                match = supplied[0]
            if match is not None:
                keys = [k for k in fields if k in match] + [k for k in match if k not in fields]
                Formatter(assoc, keys, prefix, id_field if id_field in match else
                          (keys[0] if keys else id_field)).display_item(match)
                return
        for item in items:
            values = [_cell(item.get(id_field))]
            if entity == "user":
                values += [item.get("user_login"), item.get("user_email")]
            if target in values:
                keys = list(fields) + [k for k in item if k not in fields]
                Formatter(assoc, keys, prefix, id_field).display_item(item)
                return
        error("Could not find the {} with ID {}.".format(entity, target))
    return handler


def data_or_generic(data_handler):
    """Render real result items when output formatting was explicitly requested;
    otherwise keep the generic execution payload."""
    def handler(cmd, args, assoc):
        explicit = RUNTIME.get("_explicit_keys") or ()
        if any(key in FORMAT_KEYS for key in explicit) or (
                not args and _stdin_items() is not None):
            return data_handler(cmd, args, assoc)
        return generic_handler(cmd, args, assoc)
    return handler


def config_list_handler(cmd, args, assoc):
    items = []
    for name in sorted(CONFIG_SPEC):
        value = CONFIG.get(name)
        items.append({"name": name, "value": value, "type": type(value).__name__
                      if value is not None else "null"})
    if args:
        items = [i for i in items if any(f in i["name"] for f in args)]
    Formatter(assoc, ["name", "value", "type"], None, "name").display_items(items)


DESTRUCTIVE = {
    "site delete": "Are you sure you want to delete the '{0}' site?",
    "site empty": "Are you sure you want to empty the site '{0}' of all its content?",
    "db drop": "Are you sure you want to drop the database?",
    "user delete": "Are you sure you want to delete the user(s) {0}?",
}


def generic_handler(cmd, args, assoc):
    question = DESTRUCTIVE.get(cmd.path)
    if question is not None:
        if not confirm(question.format(", ".join(str(a) for a in args)), assoc):
            raise CLIExit(1)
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
    out("{} {}".format(PROG, tool_version()))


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
            entry["value"] = CONFIG.get(name)
            entry["current"] = entry["value"]
        data[name] = entry
    if assoc.get("format") == "var_export":
        import pprint
        out(pprint.pformat(data, width=100, sort_dicts=True)
            if sys.version_info >= (3, 8) else pprint.pformat(data, width=100))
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
# External command execution
# ---------------------------------------------------------------------------

OBFUSCATED = "******"
EXIT_CODE_MINUS_ONE_WARNING = (
    "Spawned process returned exit code -1, which could be caused by a custom "
    "signal handling configuration (e.g. SIGCHLD being ignored or a custom "
    "compiled interpreter).")


def sigchld_ignored():
    """True when SIGCHLD is ignored: spawned processes are then auto-reaped
    and their exit status is reported as -1."""
    try:
        import signal as _signal
        return hasattr(_signal, "SIGCHLD") and \
            _signal.getsignal(_signal.SIGCHLD) == _signal.SIG_IGN
    except (ValueError, OSError, AttributeError):
        return False


def warn_exit_code_minus_one():
    """Emit the exit code -1 warning (once per invocation)."""
    if _CACHE.get("minus_one_warned"):
        return
    _CACHE["minus_one_warned"] = True
    warning(EXIT_CODE_MINUS_ONE_WARNING)


class ProcessRun:
    """Result of a detailed command execution."""

    def __init__(self, command, stdout, stderr, return_code, cwd, env, run_time):
        self.command = command
        self.stdout = stdout
        self.stderr = stderr
        self.return_code = return_code
        self.cwd = cwd
        self.env = env
        self.run_time = run_time

    def __repr__(self):
        return "ProcessRun(command={!r}, return_code={!r}, run_time={:.3f})".format(
            self.command, self.return_code, self.run_time)

    def to_dict(self):
        return {"command": self.command, "stdout": self.stdout, "stderr": self.stderr,
                "return_code": self.return_code, "cwd": self.cwd,
                "env": self.env, "run_time": self.run_time}


def _command_display(command):
    if isinstance(command, (list, tuple)):
        return " ".join(shlex.quote(str(c)) for c in command)
    return str(command)


def obfuscate_text(text, obfuscate=None):
    text = str(text)
    for secret in sorted((s for s in (obfuscate or ()) if s not in (None, "")),
                         key=lambda s: -len(str(s))):
        text = text.replace(str(secret), OBFUSCATED)
    return text


def _child_signal_reset():
    """Give spawned processes default signal dispositions, regardless of
    signals ignored by whatever launched appctl (nohup, CI runners...)."""
    import signal as _signal
    for name in ("SIGHUP", "SIGINT", "SIGQUIT", "SIGTERM", "SIGPIPE", "SIGCHLD",
                 "SIGUSR1", "SIGUSR2", "SIGALRM", "SIGXFSZ"):
        sig = getattr(_signal, name, None)
        if sig is None:
            continue
        try:
            _signal.signal(sig, _signal.SIG_DFL)
        except (OSError, ValueError, RuntimeError):
            pass


def _which_or_self(program):
    return shutil.which(program) or program


def process_run(command, cwd=None, env=None, obfuscate=None, stdin=None):
    """Run an external command, returning a ProcessRun with real outputs."""
    display = obfuscate_text(_command_display(command), obfuscate)
    debug("Running command: " + display, "process")
    start = time.time()
    shell = not isinstance(command, (list, tuple))
    run_env = None
    if env is not None:
        run_env = dict(os.environ)
        run_env.update({str(k): str(v) for k, v in env.items()})
    sigchld_ignored = False
    try:
        import signal as _signal
        if hasattr(_signal, "SIGCHLD"):
            sigchld_ignored = _signal.getsignal(_signal.SIGCHLD) == _signal.SIG_IGN
    except (ValueError, OSError):
        pass
    if stdin is not None:
        stdin_kw = {"input": stdin}
    elif _CACHE.get("isolate_stdin"):
        # Internal (upgrade) commands must never consume the user's STDIN.
        stdin_kw = {"stdin": subprocess.DEVNULL}
    else:
        stdin_kw = {}
    try:
        argv = command if shell else [str(c) for c in command]
        if not shell and argv and os.sep not in argv[0]:
            # Resolve like a shell does: the first PATH match is the one run.
            path_var = (run_env or os.environ).get("PATH")
            resolved = shutil.which(argv[0], path=path_var)
            if resolved:
                argv = [resolved] + argv[1:]
        try:
            proc = subprocess.run(
                argv, shell=shell, cwd=cwd,
                env=run_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **stdin_kw,
                universal_newlines=True,
                preexec_fn=_child_signal_reset if os.name == "posix" else None)
        except OSError as exc:
            # Executable scripts without a shebang line: run them through the
            # shell, like a shell would.
            if shell or exc.errno != errno.ENOEXEC:
                raise
            proc = subprocess.run(
                ["/bin/sh", _which_or_self(argv[0])] + argv[1:], cwd=cwd,
                env=run_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **stdin_kw,
                universal_newlines=True,
                preexec_fn=_child_signal_reset if os.name == "posix" else None)
        stdout, stderr, code = proc.stdout or "", proc.stderr or "", proc.returncode
        if sigchld_ignored and code == 0:
            # Children are auto-reaped: the real exit status is unavailable.
            code = -1
    except OSError as exc:
        stdout, stderr, code = "", str(exc.strerror or exc), 127
    run_time = time.time() - start
    if stdout:
        debug("STDOUT: " + obfuscate_text(stdout.rstrip("\n"), obfuscate), "process")
    if stderr:
        debug("STDERR: " + obfuscate_text(stderr.rstrip("\n"), obfuscate), "process")
    debug("Return code: {}".format(code), "process")
    if code == -1:
        warn_exit_code_minus_one()
    return ProcessRun(command, stdout, stderr, code, cwd, env, run_time)


def process_run_check(command, cwd=None, env=None, obfuscate=None):
    """Success-only view: True when the command exits with code 0."""
    return process_run(command, cwd=cwd, env=env, obfuscate=obfuscate).return_code == 0


def _runtime_flags():
    """Rebuild the global flags of the current runtime configuration."""
    flags = []
    for key in sorted(RUNTIME):
        if key.startswith("_") or key not in GLOBAL_PARAMS or key in DEPRECATED_PARAMS \
                or key in ("require", "exec"):
            continue
        value = RUNTIME[key]
        values = value if isinstance(value, list) else [value]
        for v in values:
            if v is None:
                continue
            if v is True:
                flags.append("--" + key)
            elif v is False:
                if GLOBAL_PARAMS[key] == "flag":
                    flags.append("--no-" + key)
            else:
                flags.append("--{}={}".format(key, v))
    return flags


def run_appctl(command, return_mode="all", parse=None, exit_error=True,
               obfuscate=None, cwd=None):
    """Re-dispatch an appctl command in a child process, preserving the
    current runtime configuration (config path + global flags)."""
    args = shlex.split(command) if isinstance(command, str) else list(command)
    full = [runtime_binary(), os.path.abspath(__file__)] + _runtime_flags() + args
    env = {"APPCTL_REDISPATCH": "1", "APPCTL_RUNTIME_BIN_USED": runtime_binary()}
    if CONFIG_PATHS.get("global"):
        env["APPCTL_CONFIG_PATH"] = CONFIG_PATHS["global"]
    result = process_run(full, cwd=cwd, env=env, obfuscate=obfuscate)
    if exit_error and result.return_code not in (0,) and return_mode is not True \
            and return_mode not in ("all", "return_code"):
        error("Command '{}' failed with exit code {}.".format(
            obfuscate_text(_command_display(args), obfuscate), result.return_code))
    if parse == "json":
        try:
            result.stdout = json.loads(result.stdout) if result.stdout.strip() else None
        except ValueError:
            result.stdout = None
    if return_mode == "all":
        return result
    if return_mode == "return_code":
        return result.return_code
    if return_mode == "stderr":
        return result.stderr if parse != "json" else result.stderr.strip()
    if parse == "json":
        return result.stdout
    return result.stdout.rstrip("\n") if isinstance(result.stdout, str) else result.stdout


class Process:
    """Object-style wrapper: Process.create(cmd).run() / .run_check()."""

    def __init__(self, command, cwd=None, env=None):
        self.command, self.cwd, self.env = command, cwd, env

    @classmethod
    def create(cls, command, cwd=None, env=None):
        return cls(command, cwd, env)

    def run(self, obfuscate=None):
        return process_run(self.command, cwd=self.cwd, env=self.env, obfuscate=obfuscate)

    def run_check(self, obfuscate=None):
        return process_run_check(self.command, cwd=self.cwd, env=self.env,
                                 obfuscate=obfuscate)


def launch(command, exit_on_error=True, return_detailed=False, obfuscate=None,
           cwd=None, env=None):
    """Launch an external command. Returns a ProcessRun when return_detailed,
    otherwise the exit code (halting on non-zero when exit_on_error)."""
    result = process_run(command, cwd=cwd, env=env, obfuscate=obfuscate)
    if return_detailed:
        return result
    if exit_on_error and result.return_code != 0:
        raise CLIExit(result.return_code)
    return result.return_code


def runcommand(command, options=None, **kwargs):
    """Re-dispatch an appctl command (options: return, parse, exit_error,
    obfuscate)."""
    opts = dict(options or {})
    opts.update(kwargs)
    return run_appctl(command, return_mode=opts.get("return", "all"),
                      parse=opts.get("parse"), exit_error=opts.get("exit_error", True),
                      obfuscate=opts.get("obfuscate"), cwd=opts.get("cwd"))


run_command = process_run
run_check = process_run_check
launch_appctl = run_appctl
run_self = run_appctl


def load_requires_and_exec(runtime):
    """Execute --require files and --exec code (CLI and config files)."""
    if _CACHE.get("required") or os.environ.get("APPCTL_REDISPATCH"):
        return
    _CACHE["required"] = True
    module = sys.modules.get(__name__)
    files = list(CONFIG_PATHS.get("_require") or [])
    req = runtime.get("require")
    for item in (req if isinstance(req, list) else [req] if req else []):
        if item is True or item is False:
            continue
        item = os.path.expanduser(str(item))
        files.append(os.path.abspath(item))
    codes = list(CONFIG_PATHS.get("_exec") or [])
    ex = runtime.get("exec")
    for item in (ex if isinstance(ex, list) else [ex]):
        if isinstance(item, str) and item:
            codes.append(item)

    def namespace(filename):
        ns = dict(vars(module))
        ns.update({"__name__": "__appctl_require__", "__file__": filename,
                   "appctl": module})
        return ns

    def publish(ns, snapshot):
        """Propagate top-level overrides of existing appctl names (e.g. a
        redefined handler or dataset) back to the live module."""
        current = vars(module)
        for name, value in ns.items():
            if name not in snapshot or not (
                    name.endswith("_handler") or name in ("DATASETS", "DESTRUCTIVE")):
                continue
            if snapshot[name] is not value:
                current[name] = value

    for path in files:
        if not os.path.isfile(path):
            error("Required file '{}' doesn't exist.".format(os.path.basename(path)))
        debug("Requiring file: " + path, "bootstrap")
        with open(path, "r", encoding="utf-8") as fh:
            source = fh.read()
        ns = namespace(path)
        snapshot = dict(ns)
        exec(compile(source, path, "exec"), ns)
        publish(ns, snapshot)
    for code in codes:
        debug("Executing code: " + code, "bootstrap")
        ns = namespace("<exec>")
        snapshot = dict(ns)
        exec(compile(code, "<exec>", "exec"), ns)
        publish(ns, snapshot)


# ---------------------------------------------------------------------------
# File cache
# ---------------------------------------------------------------------------

CACHE_TTL = 15552000                 # 180 days
CACHE_MAX_SIZE = 300 * 1024 * 1024   # 300 MB


def _env_int(name, default):
    try:
        value = int(os.environ.get(name, ""))
        return value if value >= 0 else default
    except ValueError:
        return default


def cache_dir():
    env = os.environ.get("APPCTL_CACHE_DIR")
    if env:
        return env
    return os.path.join(root_dir(), ".cache")


def sanitize_cache_key(key):
    """Deterministic, filesystem-safe and collision-avoiding key mapping."""
    key = str(key)
    parts = [p for p in re.split(r"[/\\]+", key) if p not in ("", ".", "..")]
    clean = []
    for part in parts:
        safe = re.sub(r"[^A-Za-z0-9._-]", "-", part).lstrip(".")
        clean.append(safe or "-")
    result = "/".join(clean) if clean else "-"
    if result != key or len(result) > 200:
        digest = __import__("hashlib").sha1(key.encode("utf-8")).hexdigest()[:10]
        if len(result) > 200:
            result = result[:180]
        result = result.rstrip("/") + "-" + digest
    return result


class FileCache:
    def __init__(self, root=None, ttl=None, max_size=None):
        self.root = os.path.abspath(root or cache_dir())
        self.ttl = CACHE_TTL if ttl is None else ttl
        self.max_size = CACHE_MAX_SIZE if max_size is None else max_size
        self.enabled = self._ensure_dir(self.root)

    @staticmethod
    def _ensure_dir(path):
        if os.path.isdir(path):
            return os.access(path, os.W_OK | os.X_OK)
        try:
            os.makedirs(path)
        except OSError as exc:
            warning("Failed to create directory '{}': {}.".format(
                path, exc.strerror or exc))
            return False
        return True

    def filename(self, key):
        return os.path.join(self.root, *sanitize_cache_key(key).split("/"))

    def has(self, key, ttl=None):
        if not self.enabled:
            return False
        path = self.filename(key)
        if not os.path.isfile(path):
            return False
        ttl = self.ttl if ttl is None else ttl
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return False
        if ttl > 0 and mtime + ttl < time.time():
            try:
                os.remove(path)
            except OSError:
                pass
            return False
        return path

    def read(self, key, ttl=None):
        path = self.has(key, ttl)
        if not path:
            return False
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            return False
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return data

    def write(self, key, contents):
        if not self.enabled:
            return False
        path = self.filename(key)
        if not self._ensure_dir(os.path.dirname(path)):
            return False
        data = contents.encode("utf-8") if isinstance(contents, str) else contents
        try:
            with open(path, "wb") as fh:
                fh.write(data)
            now = time.time()
            os.utime(path, (now, now))
        except OSError:
            return False
        return True

    def remove(self, key):
        if not self.enabled:
            return False
        path = self.filename(key)
        try:
            os.remove(path)
            return True
        except OSError:
            return False

    def _entries(self):
        entries = []
        for dirpath, _dirs, files in os.walk(self.root):
            for name in files:
                path = os.path.join(dirpath, name)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                entries.append((st.st_mtime, os.path.relpath(path, self.root),
                                path, st.st_size))
        # Oldest first; ties broken by relative path for determinism.
        entries.sort(key=lambda e: (e[0], e[1]))
        return entries

    def clean(self):
        """Remove expired entries, then evict LRU entries until under the limit."""
        if not self.enabled:
            return False
        now = time.time()
        remaining = []
        for entry in self._entries():
            if self.ttl > 0 and entry[0] + self.ttl < now:
                try:
                    os.remove(entry[2])
                except OSError:
                    remaining.append(entry)
            else:
                remaining.append(entry)
        total = sum(e[3] for e in remaining)
        for entry in remaining:
            if total <= self.max_size:
                break
            try:
                os.remove(entry[2])
                total -= entry[3]
            except OSError:
                pass
        return True

    def clear(self):
        if not self.enabled:
            return False
        for entry in self._entries():
            try:
                os.remove(entry[2])
            except OSError:
                pass
        return True


_CACHE = {}


def get_cache():
    if "instance" not in _CACHE:
        _CACHE["instance"] = FileCache(
            ttl=_env_int("APPCTL_CACHE_TTL", CACHE_TTL),
            max_size=_env_int("APPCTL_CACHE_MAX_SIZE", CACHE_MAX_SIZE))
    return _CACHE["instance"]


# ---------------------------------------------------------------------------
# Persistent state database (sqlite)
# ---------------------------------------------------------------------------

import sqlite3  # noqa: E402

DB_FILENAME = "appctl.sqlite"
_DB = {"conn": None, "path": None}

_DB_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS options ("
    " key VARCHAR NOT NULL PRIMARY KEY,"
    " value VARCHAR NOT NULL,"
    " created_on VARCHAR,"
    " modified_on VARCHAR"
    ")",
    "CREATE TABLE IF NOT EXISTS migrations ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " migration VARCHAR NOT NULL,"
    " type VARCHAR NOT NULL,"
    " timestamp VARCHAR NOT NULL,"
    " UNIQUE (migration, type)"
    ")",
    "CREATE TABLE IF NOT EXISTS sites ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " site_url VARCHAR NOT NULL UNIQUE,"
    " site_type VARCHAR,"
    " site_fs_path VARCHAR,"
    " created_on VARCHAR,"
    " modified_on VARCHAR"
    ")",
)


def db_dir():
    return os.path.join(root_dir(), "db")


def db_path():
    return os.path.join(db_dir(), DB_FILENAME)


def db_timestamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def db_close():
    conn = _DB.get("conn")
    if conn is not None:
        try:
            conn.close()
        except sqlite3.Error:
            pass
    _DB["conn"] = None
    _DB["path"] = None


def db_connection():
    """Return the (lazily created) connection to the persistent store."""
    path = db_path()
    if _DB["conn"] is not None and _DB["path"] == path:
        return _DB["conn"]
    db_close()
    try:
        directory = os.path.dirname(path)
        if not os.path.isdir(directory):
            os.makedirs(directory)
        conn = sqlite3.connect(path, timeout=10, isolation_level=None)
        conn.execute("PRAGMA foreign_keys = ON")
    except (OSError, sqlite3.Error) as exc:
        error("Unable to initialize connection to appctl sqlite database: {}".format(exc))
    try:
        for statement in _DB_SCHEMA:
            conn.execute(statement)
    except sqlite3.Error as exc:
        try:
            conn.close()
        except sqlite3.Error:
            pass
        error("Encountered Error while creating table: {}".format(exc))
    _DB["conn"] = conn
    _DB["path"] = path
    return conn


init_db = db_connection


def get_option(key, default=False):
    """Return the stored string for *key*, or False when it is missing."""
    row = db_connection().execute(
        "SELECT value FROM options WHERE key = ?", (str(key),)).fetchone()
    if row is None:
        return default
    return str(row[0])


def set_option(key, value):
    """Upsert a string setting."""
    now = db_timestamp()
    db_connection().execute(
        "INSERT INTO options (key, value, created_on, modified_on) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
        "modified_on = excluded.modified_on",
        (str(key), _option_str(value), now, now))
    return True


def _option_str(value):
    if value is True:
        return "1"
    if value is False or value is None:
        return ""
    return str(value)


update_option = set_option


def delete_option(key):
    cur = db_connection().execute("DELETE FROM options WHERE key = ?", (str(key),))
    return cur.rowcount > 0


def all_options():
    rows = db_connection().execute(
        "SELECT key, value FROM options ORDER BY key ASC").fetchall()
    return [(str(k), str(v)) for k, v in rows]


class Option:
    get = staticmethod(get_option)
    set = staticmethod(set_option)
    update = staticmethod(set_option)
    delete = staticmethod(delete_option)
    all = staticmethod(all_options)


def get_migrations(migration_type=None):
    """Return applied migrations ordered deterministically."""
    sql = "SELECT id, migration, type, timestamp FROM migrations"
    params = ()
    if migration_type is not None:
        sql += " WHERE type = ?"
        params = (str(migration_type),)
    sql += " ORDER BY migration ASC, type ASC, id ASC"
    rows = db_connection().execute(sql, params).fetchall()
    return [{"id": r[0], "migration": r[1], "type": r[2], "timestamp": r[3]}
            for r in rows]


def get_migration_names(migration_type=None):
    return [m["migration"] for m in get_migrations(migration_type)]


def is_migration_applied(migration, migration_type=None):
    sql = "SELECT 1 FROM migrations WHERE migration = ?"
    params = [str(migration)]
    if migration_type is not None:
        sql += " AND type = ?"
        params.append(str(migration_type))
    return db_connection().execute(sql, params).fetchone() is not None


def record_migration(migration, migration_type):
    """Record a successfully applied migration."""
    db_connection().execute(
        "INSERT INTO migrations (migration, type, timestamp) VALUES (?, ?, ?) "
        "ON CONFLICT(migration, type) DO UPDATE SET timestamp = excluded.timestamp",
        (str(migration), str(migration_type), db_timestamp()))
    return True


def remove_migration(migration, migration_type=None):
    """Remove the record of a rolled-back migration."""
    sql = "DELETE FROM migrations WHERE migration = ?"
    params = [str(migration)]
    if migration_type is not None:
        sql += " AND type = ?"
        params.append(str(migration_type))
    return db_connection().execute(sql, params).rowcount > 0


class Migration:
    all = staticmethod(get_migrations)
    get_migrations = staticmethod(get_migrations)
    names = staticmethod(get_migration_names)
    exists = staticmethod(is_migration_applied)
    create = staticmethod(record_migration)
    record = staticmethod(record_migration)
    delete = staticmethod(remove_migration)
    remove = staticmethod(remove_migration)


def run_migration(name, migration_type, up, down=None):
    """Apply *up* unless already applied; record on success, roll back on failure."""
    if is_migration_applied(name, migration_type):
        return False
    try:
        up()
    except Exception:
        if down is not None:
            try:
                down()
            except Exception:
                pass
        remove_migration(name, migration_type)
        raise
    record_migration(name, migration_type)
    return True


def rollback_migration(name, migration_type, down=None):
    if down is not None:
        down()
    return remove_migration(name, migration_type)


# ---------------------------------------------------------------------------
# Archive extraction
# ---------------------------------------------------------------------------

class ExtractionError(Exception):
    pass


def _safe_member_path(base, name):
    target = os.path.normpath(os.path.join(base, name))
    base = os.path.normpath(base)
    if os.path.isabs(name) or not (target == base or target.startswith(base + os.sep)):
        raise ExtractionError("Archive member '{}' escapes the extraction directory.".format(name))
    return target


def _extract_zip(archive, dest):
    try:
        import zipfile
    except ImportError:
        error("Extracting a zip file requires the 'zipfile' archive extension.")
    try:
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                _safe_member_path(dest, info.filename)
            zf.extractall(dest)
    except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
        raise ExtractionError("Cannot extract zip archive '{}': {}".format(archive, exc))


def _extract_tar_python(archive, dest):
    import tarfile
    with tarfile.open(archive, "r:gz") as tf:
        members = []
        for member in tf.getmembers():
            _safe_member_path(dest, member.name)
            if member.issym() or member.islnk():
                _safe_member_path(dest, os.path.join(os.path.dirname(member.name),
                                                     member.linkname))
            if member.isdev():
                continue
            members.append(member)
        tf.extractall(dest, members=members)


def _clear_dir(dest):
    for name in os.listdir(dest):
        path = os.path.join(dest, name)
        if os.path.isdir(path) and not os.path.islink(path):
            __import__("shutil").rmtree(path, ignore_errors=True)
        else:
            try:
                os.remove(path)
            except OSError:
                pass


def _extract_tar(archive, dest):
    """Extract with the system 'tar' (logged like any external command); on
    failure warn and retry with Python's tarfile module."""
    reason = None
    if shutil.which("tar"):
        result = process_run(["tar", "xz", "-f", archive, "-C", dest])
        if result.return_code == 0:
            return
        reason = result.stderr.strip() or "tar exited with code {}".format(
            result.return_code)
    else:
        reason = "'tar' executable not found"
    warning("Failed to extract '{}' with 'tar' ({}), retrying with Python tarfile.".format(
        os.path.basename(archive), reason))
    _clear_dir(dest)
    try:
        _extract_tar_python(archive, dest)
    except Exception as exc:  # noqa: BLE001
        raise ExtractionError("Failed to extract '{}': {}".format(archive, exc))


def _copy_overwrite_files(source, dest):
    import shutil
    failed = []
    for dirpath, dirs, files in os.walk(source):
        dirs.sort()
        rel_dir = os.path.relpath(dirpath, source)
        target_dir = dest if rel_dir == "." else os.path.join(dest, rel_dir)
        if not os.path.isdir(target_dir):
            try:
                os.makedirs(target_dir)
            except OSError:
                pass
        for name in sorted(files):
            src = os.path.join(dirpath, name)
            rel = name if rel_dir == "." else os.path.join(rel_dir, name)
            rel_display = rel.replace(os.sep, "/")
            dst = os.path.join(dest, rel)
            ok = True
            if os.path.lexists(dst) and (os.path.isdir(dst) or
                                         not os.access(dst, os.W_OK)):
                ok = False
            elif not os.path.lexists(dst) and not os.access(target_dir, os.W_OK):
                ok = False
            if ok:
                try:
                    if os.path.islink(src):
                        if os.path.lexists(dst):
                            os.remove(dst)
                        os.symlink(os.readlink(src), dst)
                    else:
                        if os.path.islink(dst):
                            os.remove(dst)
                        shutil.copyfile(src, dst)
                        try:
                            shutil.copymode(src, dst)
                        except OSError:
                            pass
                except OSError:
                    ok = False
            if not ok:
                warning("Unable to copy '{}' to current directory.".format(rel_display))
                failed.append(rel_display)
    return failed


def extract_archive(archive, dest):
    import shutil
    import tempfile
    lower = archive.lower()
    if lower.endswith(".zip"):
        kind = "zip"
    elif lower.endswith(".tar.gz"):
        kind = "tar"
    else:
        error("Extraction only supported for '.zip' and '.tar.gz' file types.")
    if not os.path.isfile(archive):
        error("Archive file '{}' does not exist.".format(archive))
    if not os.path.isdir(dest):
        try:
            os.makedirs(dest)
        except OSError as exc:
            error("Failed to create directory '{}': {}.".format(dest, exc.strerror or exc))
    tempdir = tempfile.mkdtemp(prefix="appctl-extract-")
    try:
        try:
            if kind == "zip":
                _extract_zip(archive, tempdir)
            else:
                _extract_tar(archive, tempdir)
        except ExtractionError as exc:
            error(str(exc))
        failed = _copy_overwrite_files(tempdir, dest)
    finally:
        shutil.rmtree(tempdir, ignore_errors=True)
    if failed:
        error("There was an error overwriting existing files.")


def cli_update_archive_handler(cmd, args, assoc):
    archive = assoc.get("archive")
    if archive in (None, True, False) or str(archive).strip() == "":
        error("Parameter errors:\n missing --archive parameter")
    archive = os.path.abspath(os.path.expanduser(str(archive)))
    dest = RUNTIME.get("path")
    if dest in (None, True, False, ""):
        dest = os.getcwd()
    dest = os.path.abspath(os.path.expanduser(str(dest)))
    debug("Extracting '{}' to '{}'.".format(archive, dest), "extract")
    extract_archive(archive, dest)
    success("Extracted '{}' to '{}'.".format(os.path.basename(archive), dest))


# ---------------------------------------------------------------------------
# Container runtime: compose merging, containers, volumes, networks
# ---------------------------------------------------------------------------

CONTAINER_RUNTIME = "docker"
RUNTIME_MISSING_MSG = ("Container runtime is not installed. Please install the "
                       "container runtime to run AppCtl.")
COMPOSE_BASE_NAMES = ("docker-compose.yml", "docker-compose.yaml",
                      "compose.yml", "compose.yaml")
COMPOSE_OVERRIDE_NAMES = ("docker-compose.override.yml", "docker-compose.override.yaml",
                          "compose.override.yml", "compose.override.yaml")
LABEL_TOOL = "org.appctl"
LABEL_PROJECT = "org.appctl.project"


def is_compose_file(path):
    """A compose file is an existing regular file with a YAML extension."""
    return bool(path) and os.path.isfile(path) and \
        os.path.splitext(str(path))[1].lower() in (".yml", ".yaml")


def services_dir():
    """Directory holding the tool's global services compose project."""
    return os.path.join(root_dir(), "services")


def projects_dir():
    configured = CONFIG.get("projects_path")
    if isinstance(configured, str) and configured.strip():
        return os.path.abspath(os.path.expanduser(configured.strip()))
    return os.path.join(root_dir(), "sites")


def site_dir(name):
    return os.path.join(projects_dir(), str(name))


def _has_base_compose(directory):
    return any(is_compose_file(os.path.join(directory, n)) for n in COMPOSE_BASE_NAMES)


def _project_dir(project_dir=None):
    if project_dir:
        return os.path.abspath(os.path.expanduser(str(project_dir)))
    path = RUNTIME.get("path")
    if isinstance(path, str) and path.strip():
        return os.path.abspath(os.path.expanduser(path))
    cwd = os.getcwd()
    if _has_base_compose(cwd):
        return cwd
    sdir = services_dir()
    if _has_base_compose(sdir):
        return sdir
    return cwd


def base_compose_file(project_dir=None):
    directory = _project_dir(project_dir)
    for name in COMPOSE_BASE_NAMES:
        candidate = os.path.join(directory, name)
        if is_compose_file(candidate):
            return candidate
    return None


def custom_compose_dir():
    return os.path.join(root_dir(), "custom-compose")


def _compose_files_in_dir(directory, exclude=()):
    found = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return found
    excluded = set(os.path.abspath(e) for e in exclude)
    for name in names:
        candidate = os.path.abspath(os.path.join(directory, name))
        if candidate in excluded:
            continue
        if is_compose_file(candidate):
            found.append(candidate)
    return found


def _resolve_custom_path(value, directory):
    path = os.path.expanduser(value)
    if os.path.isabs(path):
        return path
    for base in (os.getcwd(), directory):
        candidate = os.path.join(base, path)
        if os.path.exists(candidate):
            return os.path.abspath(candidate)
    return os.path.abspath(os.path.join(directory, path))


_WARNED_COMPOSE = set()


def get_compose_files(project_dir=None):
    """Ordered list of compose files: base first, then overrides.

    A non-empty `custom-compose` config wins over discovered overrides."""
    directory = _project_dir(project_dir)
    files = []
    base = base_compose_file(directory)
    if base:
        files.append(os.path.abspath(base))
    custom = CONFIG.get("custom-compose")
    if isinstance(custom, str) and custom.strip():
        custom_path = _resolve_custom_path(custom.strip(), directory)
        if not os.path.exists(custom_path):
            if custom_path not in _WARNED_COMPOSE:
                _WARNED_COMPOSE.add(custom_path)
                warning("File: {} does not exist. Falling back to default compose file."
                        .format(custom_path))
        elif os.path.isdir(custom_path):
            files += [f for f in _compose_files_in_dir(custom_path, files) if f not in files]
        elif is_compose_file(custom_path) and os.path.abspath(custom_path) not in files:
            files.append(os.path.abspath(custom_path))
        return files
    # Discovered overrides (deterministic): project-level override file, then
    # sorted compose files of the override directories.
    for name in COMPOSE_OVERRIDE_NAMES:
        candidate = os.path.join(directory, name)
        if is_compose_file(candidate):
            files.append(os.path.abspath(candidate))
            break
    for cdir in (os.path.join(directory, "user-docker-compose"),
                 os.path.join(directory, "custom-compose"),
                 os.path.join(directory, "compose.d"),
                 custom_compose_dir()):
        if os.path.isdir(cdir):
            for f in _compose_files_in_dir(cdir, files):
                if f not in files:
                    files.append(f)
    return files


def _deep_merge(base, over):
    if isinstance(base, dict) and isinstance(over, dict):
        result = dict(base)
        for key, value in over.items():
            result[key] = _deep_merge(result[key], value) if key in result else value
        return result
    return over


def load_compose_config(project_dir=None, files=None):
    """Merge the compose files into a single mapping (key order preserved)."""
    files = get_compose_files(project_dir) if files is None else files
    merged = {}
    for path in files:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = _load_yaml_text(fh.read())
        except OSError as exc:
            error("Unable to read compose file '{}': {}".format(path, exc.strerror or exc))
        except Exception as exc:
            error("Unable to parse compose file '{}': {}".format(path, exc))
        if isinstance(data, dict):
            merged = _deep_merge(merged, data)
    return merged


def compose_services(project_dir=None):
    config = load_compose_config(project_dir)
    services = config.get("services") if isinstance(config, dict) else None
    if not isinstance(services, dict):
        return []
    return [str(name) for name in services]


def service_exists(service, project_dir=None):
    return str(service) in compose_services(project_dir)


def check_runtime():
    if not _CACHE.get("requirements_gate"):
        if shutil.which(CONTAINER_RUNTIME) is None:
            error(RUNTIME_MISSING_MSG)
        return True
    # Validate the host environment (runtime, compose tool, host runtime)
    # the first time the container runtime is actually needed.
    check_system_requirements()
    return True


def docker_run(args, **kwargs):
    check_runtime()
    return process_run([CONTAINER_RUNTIME] + [str(a) for a in args], **kwargs)


def get_project_prefix(project):
    """Deterministic, compose-safe prefix for project-scoped resources."""
    name = re.sub(r"[^a-z0-9_-]", "", str(project).lower())
    return name or "project"


def default_project_name(directory):
    """Project name of a compose directory: the tool's own services project,
    else the directory's basename."""
    directory = os.path.abspath(directory)
    if directory == os.path.abspath(services_dir()):
        return "appctl"
    return os.path.basename(directory.rstrip(os.sep)) or "project"


def volume_name(project, name):
    return "{}_{}".format(get_project_prefix(project), name)


def compose_binary():
    """Prefer the standalone docker-compose binary, else the docker plugin."""
    if shutil.which("docker-compose") is not None:
        return ["docker-compose"]
    return [CONTAINER_RUNTIME, "compose"]


def compose_command(project_dir=None, project=None):
    directory = _project_dir(project_dir)
    cmd = compose_binary()
    if not project:
        project = default_project_name(directory)
    cmd += ["-p", get_project_prefix(project)]
    for path in get_compose_files(directory):
        cmd += ["-f", path]
    return cmd, directory


# --- Containers -----------------------------------------------------------

def container_status(container):
    """Return 'running', 'exited' or False when the container is missing."""
    check_runtime()
    result = docker_run(["inspect", "-f", "{{.State.Status}}", container])
    if result.return_code != 0:
        return False
    text = (result.stdout or "").strip().strip("'\"").lower()
    if not text:
        return False
    if text in ("running", "true", "restarting"):
        return "running"
    if "no such" in text or "not found" in text:
        return False
    return "exited"


def container_exists(container):
    return container_status(container) is not False


def start_container(container):
    return docker_run(["start", container]).return_code == 0


def stop_container(container):
    return docker_run(["stop", container]).return_code == 0


def restart_container(container):
    return docker_run(["restart", container]).return_code == 0


def create_container(container, project_dir=None, project=None, service=None):
    """Create the project container through compose (service-scoped when known)."""
    directory = _project_dir(project_dir)
    if get_compose_files(directory) and (service is None or service_exists(service, directory)):
        return compose_up(directory, [service] if service else None, project)
    return docker_run(["run", "-d", "--name", container,
                       "--label", "{}=true".format(LABEL_TOOL),
                       "nginx:alpine"]).return_code == 0


def boot_container(container, project_dir=None, project=None, service=None):
    status = container_status(container)
    if status == "exited":
        return start_container(container)
    if status == "running":
        return True
    return create_container(container, project_dir, project, service)


# --- Compose up/down/exec ---------------------------------------------------

def compose_up(project_dir=None, services=None, project=None):
    check_runtime()
    cmd, directory = compose_command(project_dir, project)
    cmd += ["up", "-d"]
    if services:
        cmd += [str(s) for s in (services if isinstance(services, (list, tuple))
                                 else str(services).replace(",", " ").split()) if s]
    return process_run(cmd).return_code == 0


def compose_down(project_dir=None, project=None):
    check_runtime()
    cmd, directory = compose_command(project_dir, project)
    cmd += ["down", "--volumes", "--remove-orphans"]
    return process_run(cmd).return_code == 0


def compose_stop(project_dir=None, services=None, project=None):
    check_runtime()
    cmd, directory = compose_command(project_dir, project)
    cmd += ["stop"] + [str(s) for s in (services or [])]
    return process_run(cmd).return_code == 0


def _skip_tty_enabled(value):
    """Loose truthiness: any non-empty value other than an explicit false."""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    low = str(value).strip().lower()
    return low not in ("", "0", "false", "no", "off", "never", "none", "null")


def compose_exec_command(service, command, user=None, shell="sh", shell_wrapper=False,
                         project_dir=None, project=None, skip_tty=None):
    cmd, directory = compose_command(project_dir, project)
    cmd.append("exec")
    if skip_tty is None:
        skip_tty = CONFIG.get("skip-tty")
    if _skip_tty_enabled(skip_tty):
        cmd.append("-T")
    if user:
        cmd += ["--user", str(user)]
    cmd.append(str(service))
    if shell_wrapper:
        text = command if isinstance(command, str) else _command_display(command)
        cmd += [shell or "sh", "-c", text]
    elif isinstance(command, (list, tuple)):
        cmd += [str(c) for c in command]
    elif command is None or str(command).strip() == "":
        cmd.append(shell or "sh")
    else:
        cmd += shlex.split(str(command))
    return cmd, directory


def compose_exec(service, command, user=None, shell="sh", shell_wrapper=False,
                 project_dir=None, project=None, skip_tty=None):
    check_runtime()
    cmd, directory = compose_exec_command(service, command, user, shell, shell_wrapper,
                                          project_dir, project, skip_tty)
    try:
        resolved = shutil.which(cmd[0]) if os.sep not in cmd[0] else None
        if resolved:
            cmd = [resolved] + cmd[1:]
        try:
            return subprocess.call(cmd)
        except OSError as exc:
            if exc.errno != errno.ENOEXEC:
                raise
            return subprocess.call(["/bin/sh", _which_or_self(cmd[0])] + cmd[1:])
    except OSError:
        return 1


# --- Volumes ----------------------------------------------------------------

def _current_platform():
    return "darwin" if sys.platform == "darwin" else "linux"


def volume_exists(name):
    return docker_run(["volume", "inspect", name]).return_code == 0


def create_volumes(project, volumes, symlink=True, base_dir=None):
    """Create project volumes. Each spec: {name, path_to_symlink, skip_volume...}."""
    platform = _current_platform()
    created = []
    for spec in volumes or []:
        if not isinstance(spec, dict):
            continue
        if spec.get("skip_volume") is True or _truthy(spec.get("skip_volume")) is True:
            continue
        name = volume_name(project, spec.get("name"))
        if volume_exists(name):
            continue
        result = docker_run(["volume", "create",
                             "--label", "{}=true".format(LABEL_TOOL),
                             "--label", "{}={}".format(LABEL_PROJECT, project),
                             name])
        if result.return_code != 0:
            continue
        created.append(name)
        target = spec.get("path_to_symlink")
        if not target:
            continue
        if base_dir and not os.path.isabs(target):
            target = os.path.join(base_dir, target)
        try:
            if platform == "darwin" or not symlink:
                os.makedirs(target, exist_ok=True)
                continue
            mount = docker_run(["volume", "inspect", "-f", "{{.Mountpoint}}", name])
            mountpoint = (mount.stdout or "").strip()
            parent = os.path.dirname(os.path.abspath(target))
            os.makedirs(parent, exist_ok=True)
            if mount.return_code == 0 and mountpoint and not os.path.lexists(target):
                os.symlink(mountpoint, target)
        except OSError:
            pass
    return created


def remove_project_volumes(project):
    result = docker_run(["volume", "ls", "-q", "--filter",
                         "label={}={}".format(LABEL_PROJECT, project)])
    names = [l.strip() for l in (result.stdout or "").splitlines() if l.strip()]
    if names:
        docker_run(["volume", "rm", "-f"] + names)
    return names


def get_mount_volumes(project, volumes):
    """Compose volume mount entries for the current platform."""
    platform = _current_platform()
    mounts = []
    for spec in volumes or []:
        if not isinstance(spec, dict):
            continue
        if platform == "darwin" and spec.get("skip_darwin"):
            continue
        if platform == "linux" and spec.get("skip_linux"):
            continue
        container_path = spec.get("container_path") or spec.get("path") or ""
        if spec.get("skip_volume"):
            source = spec.get("host_path") or spec.get("path_to_symlink") or spec.get("name")
        else:
            source = volume_name(project, spec.get("name"))
        mounts.append("{}:{}".format(source, container_path))
    return mounts


# --- Networks ---------------------------------------------------------------

def network_name(project):
    return get_project_prefix(project)


def create_network(project, name=None):
    name = name or network_name(project)
    return docker_run(["network", "create",
                       "--label", "{}=true".format(LABEL_TOOL),
                       "--label", "{}={}".format(LABEL_PROJECT, project),
                       name]).return_code == 0


def connect_network(network, container):
    if docker_run(["network", "connect", network, container]).return_code == 0:
        success("Site connected to {}.".format(container))
        return True
    raise Exception("There was some error connecting to {}.".format(container))


def disconnect_network(network, container):
    if docker_run(["network", "disconnect", network, container]).return_code == 0:
        log_entry("[{}] Disconnected from Docker network of {}".format(network, container))
        return True
    warning("Error in disconnecting from Docker network of {}".format(container))
    return False


def remove_network(name):
    return docker_run(["network", "rm", name]).return_code == 0


def network_exists(name):
    return docker_run(["network", "inspect", name]).return_code == 0


# --- Command handlers --------------------------------------------------------

GLOBAL_PROXY_SERVICE = "global-proxy"


def global_proxy_container():
    return "appctl-" + GLOBAL_PROXY_SERVICE


def compose_container_name(directory, project, service):
    try:
        config = load_compose_config(directory)
        svc = (config.get("services") or {}).get(service)
        if isinstance(svc, dict) and svc.get("container_name"):
            return str(svc["container_name"])
    except CLIExit:
        raise
    except Exception:
        pass
    if project == "appctl":
        return "appctl-{}".format(service)
    return "{}-{}-1".format(get_project_prefix(project), service)


SITE_VOLUMES = [
    {"name": "htdocs", "path": "/var/www/htdocs", "path_to_symlink": "app/htdocs"},
    {"name": "config_nginx", "path": "/etc/nginx", "path_to_symlink": "config/nginx",
     "skip_darwin": True},
    {"name": "log_nginx", "path": "/var/log/nginx", "path_to_symlink": "logs/nginx"},
]


def _site_compose(name, site_type):
    prefix = get_project_prefix(name)
    mounts = get_mount_volumes(name, SITE_VOLUMES)
    volumes = {}
    for spec in SITE_VOLUMES:
        if any(m.startswith(volume_name(name, spec["name"]) + ":") for m in mounts):
            volumes[volume_name(name, spec["name"])] = {"external": True}
    data = {
        "services": {
            "nginx": {
                "image": "nginx:alpine",
                "labels": ["{}=true".format(LABEL_TOOL),
                           "{}={}".format(LABEL_PROJECT, name)],
                "environment": ["VIRTUAL_HOST={}".format(name),
                                "SITE_TYPE={}".format(site_type or "html")],
                "volumes": mounts,
                "networks": ["site-network"],
            },
        },
        "volumes": volumes,
        "networks": {"site-network": {"external": True, "name": network_name(name)}},
    }
    if not volumes:
        del data["volumes"]
    return data


def _boot_project(directory, project):
    booted = True
    for service in compose_services(directory):
        container = compose_container_name(directory, project, service)
        booted = boot_container(container, directory, project, service) and booted
    return booted


def site_create_handler(cmd, args, assoc):
    check_runtime()
    name = str(args[0])
    directory = site_dir(name)
    try:
        os.makedirs(directory, exist_ok=True)
        if not _has_base_compose(directory):
            with open(os.path.join(directory, "docker-compose.yml"), "w",
                      encoding="utf-8") as fh:
                fh.write(_dump_yaml(_site_compose(name, assoc.get("type"))) + "\n")
    except OSError as exc:
        error("Unable to create site directory '{}': {}".format(directory, exc.strerror or exc))
    network = network_name(name)
    create_network(name, network)
    create_volumes(name, SITE_VOLUMES, base_dir=directory)
    _boot_project(directory, name)
    # Fix ownership of the web root inside the main service container.
    services = compose_services(directory)
    if services:
        compose_exec(services[0], "chown -R nginx: /var/www/htdocs", user="root",
                     shell_wrapper=True, project_dir=directory, project=name)
    proxy = global_proxy_container()
    boot_container(proxy, services_dir(), "appctl", GLOBAL_PROXY_SERVICE)
    try:
        connect_network(network, proxy)
    except Exception as exc:
        error(str(exc))
    try:
        record_site(name, assoc.get("type"), directory)
    except sqlite3.Error as exc:
        log_entry("Unable to record site {}: {}".format(name, exc))
    success("Site {} created.".format(name))
    generic_handler(cmd, args, assoc)


def site_delete_handler(cmd, args, assoc):
    name = str(args[0])
    question = DESTRUCTIVE.get(cmd.path)
    if question is not None and not confirm(question.format(name), assoc):
        raise CLIExit(1)
    check_runtime()
    directory = site_dir(name)
    network = network_name(name)
    disconnect_network(network, global_proxy_container())
    compose_down(directory, name)
    if network_exists(network):
        remove_network(network)
    remove_project_volumes(name)
    if os.path.isdir(directory):
        shutil.rmtree(directory, ignore_errors=True)
    try:
        delete_site_record(name)
    except sqlite3.Error as exc:
        log_entry("Unable to remove site record {}: {}".format(name, exc))
    success("Site {} deleted.".format(name))
    payload = {"command": cmd.path, "args": args, "assoc_args": assoc}
    out(json.dumps(payload, sort_keys=True))


def site_list_handler(inner):
    def handler(cmd, args, assoc):
        explicit = RUNTIME.get("_explicit_keys") or ()
        if not any(key in FORMAT_KEYS for key in explicit):
            check_runtime()
        if shutil.which(CONTAINER_RUNTIME) is not None:
            # Probe the runtime (surfaces e.g. the exit code -1 condition):
            # through compose for a compose project, else plain `ps`.
            probe = [CONTAINER_RUNTIME, "ps", "-q"]
            try:
                directory = _project_dir(None)
                if _has_base_compose(directory):
                    probe = compose_command(directory)[0] + ["ps", "-q"]
            except (OSError, CLIExit):
                pass
            process_run(probe, stdin="")
        return inner(cmd, args, assoc)
    return handler


def _project_from_args(args):
    if args and args[0]:
        candidate = str(args[0])
        if os.path.isdir(candidate):
            return os.path.abspath(candidate), os.path.basename(os.path.abspath(candidate))
        if os.path.isdir(site_dir(candidate)):
            return site_dir(candidate), candidate
        # Unknown site: still target its (project-scoped) location so the
        # container runtime reports the actual problem.
        return site_dir(candidate), candidate
    directory = _project_dir(None)
    return directory, None


def site_up_handler(cmd, args, assoc):
    check_runtime()
    directory, project = _project_from_args(args[:1])
    services = list(args[1:])
    if assoc.get("services") not in (None, True, False, ""):
        services += [s for s in str(assoc["services"]).replace(",", " ").split() if s]
    if not compose_up(directory, services or None, project):
        error("Unable to bring services up.")
    success("Services are up.")


def site_down_handler(cmd, args, assoc):
    check_runtime()
    directory, project = _project_from_args(args)
    if not compose_down(directory, project):
        error("Unable to bring services down.")
    success("Services are down.")


def shell_handler(cmd, args, assoc):
    check_runtime()
    directory, project = _project_from_args(args)
    service = assoc.get("service")
    if not service or service is True:
        services = compose_services(directory)
        service = services[0] if services else "nginx"
    skip_tty = assoc.get("skip-tty") if "skip-tty" in assoc else CONFIG.get("skip-tty")
    command = assoc.get("command")
    shell = assoc.get("shell") if isinstance(assoc.get("shell"), str) else "sh"
    code = compose_exec(service, command if isinstance(command, str) else None,
                        user=assoc.get("user") if isinstance(assoc.get("user"), str) else None,
                        shell=shell, shell_wrapper=isinstance(command, str),
                        project_dir=directory, project=project, skip_tty=skip_tty)
    if code:
        raise CLIExit(code if code > 0 else 1)


def _service_target(args):
    directory = services_dir()
    if not _has_base_compose(directory):
        directory = _project_dir(None)
    return directory


def service_enable_handler(cmd, args, assoc):
    check_runtime()
    directory = _service_target(args)
    services = list(args) or compose_services(directory)
    for service in services:
        container = compose_container_name(directory, "appctl", service)
        if not boot_container(container, directory, "appctl", service):
            error("Unable to enable service '{}'.".format(service))
        success("Service {} enabled.".format(service))


def _service_action(action, verb):
    def handler(cmd, args, assoc):
        check_runtime()
        directory = _service_target(args)
        for service in args:
            container = compose_container_name(directory, "appctl", service)
            if not action(container):
                error("Unable to {} service '{}'.".format(verb, service))
            success("Service {} {}.".format(service, verb + ("d" if verb.endswith("e") else "ed")))
    return handler


def service_list_handler(cmd, args, assoc):
    for name in compose_services(_service_target(args)):
        out(name)


def container_status_handler(cmd, args, assoc):
    status = container_status(str(args[0]))
    out(status if status else "false")


def container_boot_handler(cmd, args, assoc):
    if not boot_container(str(args[0])):
        error("Unable to boot container '{}'.".format(args[0]))
    success("Container {} is running.".format(args[0]))


def _container_action(action, verb):
    def handler(cmd, args, assoc):
        check_runtime()
        if not action(str(args[0])):
            error("Unable to {} container '{}'.".format(verb, args[0]))
        success("Container {} {}.".format(args[0], verb + ("ed" if verb != "stop" else "ped")))
    return handler


def network_create_handler(cmd, args, assoc):
    check_runtime()
    name = str(args[0])
    if not create_network(name, name):
        error("Unable to create network '{}'.".format(name))
    success("Network {} created.".format(name))


def network_connect_handler(cmd, args, assoc):
    check_runtime()
    try:
        connect_network(str(args[0]), str(args[1]))
    except Exception as exc:
        error(str(exc))


def network_disconnect_handler(cmd, args, assoc):
    check_runtime()
    disconnect_network(str(args[0]), str(args[1]))


def network_rm_handler(cmd, args, assoc):
    check_runtime()
    if not remove_network(str(args[0])):
        error("Unable to remove network '{}'.".format(args[0]))
    success("Network {} removed.".format(args[0]))


def network_exists_handler(cmd, args, assoc):
    check_runtime()
    exists = network_exists(str(args[0]))
    out("true" if exists else "false")


def site_config_handler(cmd, args, assoc):
    directory, _project = _project_from_args(args)
    files = get_compose_files(directory)
    if not files:
        error("No compose file found in '{}'.".format(directory))
    config = load_compose_config(directory, files)
    if assoc.get("services"):
        services = config.get("services") if isinstance(config, dict) else None
        for name in (services if isinstance(services, dict) else {}):
            out(name)
        return
    out(_dump_yaml(config))


# ---------------------------------------------------------------------------
# Site records
# ---------------------------------------------------------------------------

def record_site(name, site_type=None, fs_path=None):
    now = db_timestamp()
    db_connection().execute(
        "INSERT INTO sites (site_url, site_type, site_fs_path, created_on, modified_on) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(site_url) DO UPDATE SET "
        "site_type = excluded.site_type, site_fs_path = excluded.site_fs_path, "
        "modified_on = excluded.modified_on",
        (str(name), None if site_type in (None, True, False) else str(site_type),
         fs_path, now, now))
    return True


def delete_site_record(name):
    return db_connection().execute(
        "DELETE FROM sites WHERE site_url = ?", (str(name),)).rowcount > 0


def get_sites():
    rows = db_connection().execute(
        "SELECT site_url, site_type, site_fs_path FROM sites ORDER BY site_url ASC").fetchall()
    return [{"site_url": r[0], "site_type": r[1], "site_fs_path": r[2]} for r in rows]


# ---------------------------------------------------------------------------
# Revertable multi-step operations
# ---------------------------------------------------------------------------

class StepFailed(Exception):
    """A step of a revertable operation failed (message is user facing)."""

    def __init__(self, message, user_messages=()):
        super().__init__(message)
        self.user_messages = list(user_messages)


class RevertableStepProcessor:
    """Run steps in order; on failure undo the completed ones in reverse.

    Undo failures are logged and rollback continues; steps without an undo
    action are skipped silently."""

    def __init__(self, name="operation"):
        self.name = name
        self.steps = []
        self.completed = []

    def add_step(self, name, up, down=None, context=None):
        self.steps.append({"name": name, "up": up, "down": down, "context": context})
        return self

    def run_step(self, step):
        log_entry("Executing step: {}".format(step["name"]))
        result = step["up"]()
        if result is False:
            raise StepFailed("Step '{}' failed.".format(step["name"]))
        self.completed.append(step)
        return result

    def execute(self):
        try:
            for step in self.steps[len(self.completed):]:
                self.run_step(step)
        except Exception as exc:  # noqa: BLE001 (CLIExit included)
            log_entry("Step failed in {}: {}".format(self.name, exc))
            self.rollback()
            raise
        return True

    def rollback(self):
        while self.completed:
            step = self.completed.pop()
            if step["down"] is None:
                continue
            log_entry("Rolling back step: {}".format(step["name"]))
            try:
                step["down"]()
            except BaseException as exc:  # noqa: BLE001
                if isinstance(exc, KeyboardInterrupt):
                    raise
                log_entry("Failed to roll back step '{}': {}".format(step["name"], exc))


# ---------------------------------------------------------------------------
# Migrations: discovery and execution
# ---------------------------------------------------------------------------

TOOL_SOURCE = "appctl"
MIGRATION_TYPES = ("db", "container")
MIGRATION_EXT = ".py"
MIGRATION_EXTS = (".py", ".sql", ".sh")


def tool_migrations_dir():
    env = os.environ.get("APPCTL_MIGRATIONS_DIR")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "migrations")


def _tool_migration_dirs():
    dirs = []
    env = os.environ.get("APPCTL_MIGRATIONS_DIR")
    candidates = [env] if env else []
    candidates += [os.path.join(os.path.dirname(os.path.abspath(__file__)), "migrations"),
                   os.path.join(root_dir(), "migrations")]
    try:
        candidates.append(os.path.join(os.getcwd(), "migrations"))
    except OSError:
        pass
    for cand in candidates:
        if not cand:
            continue
        cand = os.path.abspath(os.path.expanduser(cand))
        real = os.path.realpath(cand)
        if real not in [os.path.realpath(d) for d in dirs]:
            dirs.append(cand)
    return dirs


def _extension_dirs():
    bases = [packages_dir(), os.path.join(root_dir(), "vendor"),
             os.path.join(root_dir(), "extensions"), os.path.join(root_dir(), "plugins"),
             os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")]
    seen, result = set(), []
    for base in bases:
        real = os.path.realpath(base)
        if real in seen:
            continue
        seen.add(real)
        result.append(base)
    return result


def migration_sources():
    """(source name, migrations base dir) for the tool and installed extensions.

    Extensions live in the packages directory as `<pkg>/migrations` or
    `<vendor>/<pkg>/migrations`; the source name is the relative package path."""
    sources = [(TOOL_SOURCE, d) for d in _tool_migration_dirs()]
    seen_ext = set()
    for base in _extension_dirs():
        _add_extension_sources(base, sources, seen_ext)
    return sources


def _add_extension_sources(base, sources, seen_ext):
    try:
        first = sorted(os.listdir(base))
    except OSError:
        first = []
    for name in first:
        path = os.path.join(base, name)
        if not os.path.isdir(path) or name.startswith("."):
            continue
        if os.path.isdir(os.path.join(path, "migrations")):
            if name not in seen_ext:
                seen_ext.add(name)
                sources.append((name, os.path.join(path, "migrations")))
            continue
        try:
            second = sorted(os.listdir(path))
        except OSError:
            continue
        for sub in second:
            spath = os.path.join(path, sub)
            ident = name + "/" + sub
            if not sub.startswith(".") and ident not in seen_ext \
                    and os.path.isdir(os.path.join(spath, "migrations")):
                seen_ext.add(ident)
                sources.append((ident, os.path.join(spath, "migrations")))


def migration_identity(source, stem):
    """Identity recorded in the `migrations` table: the file stem for the
    tool's own migrations, '<file stem>@<source>' for extension migrations."""
    if source == TOOL_SOURCE:
        return stem
    return "{}@{}".format(stem, source)


MIGRATION_TYPE_DIRS = {
    "db": ("db", "database", "sql"),
    "container": ("container", "containers", "custom-container", "custom_container"),
}


def _split_artifact(fname):
    """'<stem>[.up|.down].<ext>' -> (stem, role, ext) or None."""
    base, ext = os.path.splitext(fname)
    if ext not in MIGRATION_EXTS:
        return None
    role = None
    low = base.lower()
    for marker in ("up", "down"):
        for sep in (".", "_", "-"):
            suffix = sep + marker
            if low.endswith(suffix) and len(base) > len(suffix):
                role, base = marker, base[:-len(suffix)]
                break
        if role:
            break
    return base, role, ext


def _artifacts_in(directory):
    """{stem: {"path": up artifact, "down_path": down artifact or None}}."""
    result = {}
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return result
    for fname in names:
        if fname.startswith((".", "_")):
            continue
        path = os.path.join(directory, fname)
        if os.path.isdir(path):
            up = down = None
            for ext in MIGRATION_EXTS:
                if up is None and os.path.isfile(os.path.join(path, "up" + ext)):
                    up = os.path.join(path, "up" + ext)
                if down is None and os.path.isfile(os.path.join(path, "down" + ext)):
                    down = os.path.join(path, "down" + ext)
            if up is not None:
                result.setdefault(fname, {"path": up, "down_path": down})
            continue
        if not os.path.isfile(path):
            continue
        parts = _split_artifact(fname)
        if parts is None:
            continue
        stem, role, _ext = parts
        entry = result.setdefault(stem, {"path": None, "down_path": None})
        if role == "down":
            entry["down_path"] = entry["down_path"] or path
        elif entry["path"] is None or role is None:
            entry["path"] = path if entry["path"] is None else entry["path"]
    return {k: v for k, v in result.items() if v["path"] is not None}


def discover_migrations(migration_type):
    """Pending migrations of a type, sorted by (file stem, source; tool first).

    Convention: `<source>/migrations/<type>/<YYYYMMDDHHMMSS>_<name>.<ext>`
    (ext: .py, .sql or .sh; `<stem>.up.<ext>`/`<stem>.down.<ext>` pairs and
    `<stem>/up.<ext>` directories are also accepted). Database migrations may
    also live directly in `<source>/migrations/`."""
    applied = set(get_migration_names(migration_type))
    found = []
    seen = set()
    for source, base in migration_sources():
        directories = [os.path.join(base, d) for d in MIGRATION_TYPE_DIRS[migration_type]]
        if migration_type == "db":
            directories.append(base)
        for directory in directories:
            for stem, entry in sorted(_artifacts_in(directory).items()):
                if os.path.normcase(stem) in [os.path.normcase(d) for t in MIGRATION_TYPE_DIRS
                                              for d in MIGRATION_TYPE_DIRS[t]]:
                    continue
                ident = migration_identity(source, stem)
                if ident in applied or ident in seen:
                    continue
                seen.add(ident)
                found.append({"name": ident, "stem": stem, "source": source,
                              "path": entry["path"], "down_path": entry["down_path"],
                              "type": migration_type})
    found.sort(key=lambda m: (m["stem"], "" if m["source"] == TOOL_SOURCE else m["source"]))
    return found


class MigrationFileNotFound(Exception):
    def __init__(self, path):
        super().__init__("Migration file not found: {}".format(path))
        self.path = path


def load_migration(migration):
    """Load `up`/`down` callables from the migration's own source file(s)."""
    path = migration["path"]
    if not os.path.isfile(path):
        raise MigrationFileNotFound(path)
    up, down = _load_artifact(path, migration)
    down_path = migration.get("down_path")
    if down_path:
        def down(down_path=down_path):
            if not os.path.isfile(down_path):
                raise MigrationFileNotFound(down_path)
            d_up, d_down = _load_artifact(down_path, migration, role="down")
            action = d_down or d_up
            if action is not None and action() is False:
                raise Exception("down action returned False")
    return up, down


def _load_artifact(path, migration, role="up"):
    if path.endswith(".sql"):
        if role == "down":
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read()
            return (lambda: db_connection().executescript(text) and True), None
        return _load_sql_migration(path)
    if path.endswith(".sh"):
        return _load_shell_migration(path, migration, role)
    return _load_py_migration(path, migration)


def _load_shell_migration(path, migration, role):
    """Shell migration: run with `up` (or `down` for rollback) as argument."""
    env = {"APPCTL_ROOT_DIR": root_dir(), "APPCTL_DB_PATH": db_path(),
           "APPCTL_MIGRATION": migration["name"], "APPCTL_MIGRATION_TYPE": migration["type"]}

    def runner(action):
        def call():
            result = process_run(["/bin/sh", path, action], env=env)
            if result.return_code not in (0, -1):
                raise Exception("{} exited with {}: {}".format(
                    path, result.return_code, (result.stderr or "").strip()))
            return True
        return call

    if role == "down":
        return runner("down"), None
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    takes_action = "$1" in text or "${1" in text
    return runner("up"), (runner("down") if takes_action and not migration.get("down_path")
                          else None)


def _adapt_callable(func, migration):
    """Call migration actions with whatever they accept: nothing, the DB
    connection, and/or the migration description."""
    if func is None:
        return None
    import inspect
    try:
        params = [p for p in inspect.signature(func).parameters.values()
                  if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
                  and p.default is p.empty]
    except (TypeError, ValueError):
        return func
    if not params:
        return func

    def call():
        values = []
        for param in params:
            name = param.name.lower()
            if name in ("migration", "meta", "info", "name"):
                values.append(dict(migration) if name != "name" else migration["name"])
            elif name in ("appctl", "app", "tool", "module", "ctx", "context"):
                values.append(sys.modules.get(__name__))
            elif name in ("db_path", "path", "database_path"):
                values.append(db_path())
            else:
                values.append(db_connection())
        return func(*values)
    return call


def _load_py_migration(path, migration):
    up, down = _load_py_migration_raw(path, migration)
    return _adapt_callable(up, migration), _adapt_callable(down, migration)


def _load_py_migration_raw(path, migration):
    module = sys.modules.get(__name__)
    ns = dict(vars(module))
    ns.update({"__name__": "__appctl_migration__", "__file__": path, "appctl": module,
               "MIGRATION": dict(migration)})
    with open(path, "r", encoding="utf-8") as fh:
        source = fh.read()
    exec(compile(source, path, "exec"), ns)
    def _pick(names):
        for key in names:
            value = ns.get(key)
            if callable(value) and value is not getattr(module, key, None) \
                    and not isinstance(value, type):
                return value
        return None
    up = _pick(("up", "migrate", "apply", "run"))
    down = _pick(("down", "revert", "rollback"))
    if up is None:
        up = None
        for value in list(ns.values()):
            if isinstance(value, type) and value.__module__ == "__appctl_migration__" \
                    and callable(getattr(value, "up", None)):
                instance = value()
                up = instance.up
                down = getattr(instance, "down", None)
                break
        if up is None and "up" not in ns and not any(
                isinstance(v, type) and v.__module__ == "__appctl_migration__"
                for v in ns.values()):
            # A plain script: executing the file was the migration itself.
            return (lambda: True), None
    if up is None:
        raise Exception("Migration '{}' does not define an 'up' action.".format(path))
    return up, down if callable(down) else None


def _load_sql_migration(path):
    """SQL migration: statements up to a `-- down` marker line are the up
    action, the remainder (if any) is the down action."""
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    up_sql, down_sql = text, ""
    match = re.search(r"^\s*--\s*(?:@?down|migrate:down)\b.*$", text, re.I | re.M)
    if match:
        up_sql, down_sql = text[:match.start()], text[match.end():]
    up_sql = re.sub(r"^\s*--\s*(?:@?up|migrate:up)\b.*$", "", up_sql, flags=re.I | re.M)

    def up():
        db_connection().executescript(up_sql)
        return True

    def down():
        db_connection().executescript(down_sql)

    return up, (down if down_sql.strip() else None)


class MigrationFailed(Exception):
    def __init__(self, migration, cause):
        super().__init__("Migration '{}' failed: {}".format(migration["name"], cause))
        self.migration = migration
        self.cause = cause


def run_migration_batch(migration_type, migrations=None):
    """Run pending migrations sequentially; on failure roll back the batch.

    Returns the list of (migration, down) applied, for later outer rollback."""
    migrations = discover_migrations(migration_type) if migrations is None else migrations
    done = []
    for migration in migrations:
        try:
            log_entry("Migrating: {}".format(migration["name"]))
            up, down = load_migration(migration)
            _savepoint("SAVEPOINT appctl_migration")
            if up() is False:
                raise Exception("up() returned False")
            _savepoint("RELEASE SAVEPOINT appctl_migration")
        except KeyboardInterrupt:
            raise
        except BaseException as exc:  # noqa: BLE001 (includes CLIExit/SystemExit)
            log_entry("Migration {} failed: {}".format(migration["name"], exc))
            # Undo the failed migration's own (transactional) database changes.
            _savepoint("ROLLBACK TO SAVEPOINT appctl_migration")
            _savepoint("RELEASE SAVEPOINT appctl_migration")
            rollback_migration_batch(done)
            if isinstance(exc, MigrationFileNotFound):
                raise
            raise MigrationFailed(migration, exc)
        record_migration(migration["name"], migration_type)
        log_entry("Migrated: {}".format(migration["name"]))
        done.append((migration, down))
    return done


def _savepoint(sql):
    """Best effort: migrations may legitimately commit on their own."""
    try:
        conn = db_connection()
        if sql.startswith("SAVEPOINT") or conn.in_transaction:
            conn.execute(sql)
    except (sqlite3.Error, CLIExit) as exc:
        log_entry("Savepoint '{}' skipped: {}".format(sql, exc))


def rollback_migration_batch(done):
    """Reverse-order rollback of applied migrations; records are deleted."""
    for migration, down in reversed(list(done)):
        log_entry("Reverting: {}".format(migration["name"]))
        if down is not None:
            try:
                down()
            except BaseException as exc:  # noqa: BLE001
                if isinstance(exc, KeyboardInterrupt):
                    raise
                log_entry("Failed to revert {}: {}".format(migration["name"], exc))
        try:
            remove_migration(migration["name"], migration["type"])
        except sqlite3.Error as exc:
            log_entry("Unable to delete migration record {}: {}".format(
                migration["name"], exc))
    del done[:]


# ---------------------------------------------------------------------------
# Disk space
# ---------------------------------------------------------------------------

MIN_DISK_SPACE = 5 * 1024 ** 3
DISK_SPACE_MSG = ("AppCtl upgrade requires minimum 5GB disk space to run. "
                  "Please free up some space and try again.")


def _existing_ancestor(path):
    path = os.path.abspath(path)
    while not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return path


_SIZE_SUFFIX = {"": 1, "B": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3,
                "T": 1024 ** 4, "P": 1024 ** 5}


def _parse_size(text, unit):
    match = re.match(r"^(\d+(?:\.\d+)?)([KMGTPB]?)(?:i?B)?$", str(text).strip(), re.I)
    if not match:
        return None
    number, suffix = match.groups()
    if suffix:
        return int(float(number) * _SIZE_SUFFIX[suffix.upper()])
    return int(float(number) * unit)


def _df_unit(header):
    low = header.lower()
    match = re.search(r"(\d+)([kmg]?)b?-blocks", low)
    if match:
        mult = {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}[match.group(2)]
        return int(match.group(1)) * mult
    return 1024


def _parse_df_output(text):
    lines = [l for l in (text or "").splitlines() if l.strip()]
    if not lines:
        return None
    header = lines[0]
    hfields = header.split()
    has_header = any(not re.match(r"^[\d.]+[KMGTPB]?$", f, re.I) for f in hfields) \
        and not lines[0].startswith("/")
    unit = _df_unit(header) if has_header else 1024
    rows = lines[1:] if has_header else lines
    avail_idx = None
    if has_header:
        for i, name in enumerate(hfields):
            if name.lower().startswith("avail"):
                avail_idx = i
                break
    for line in rows:
        fields = line.split()
        if not fields:
            continue
        if len(fields) == 1:
            value = _parse_size(fields[0], unit)
        elif avail_idx is not None and avail_idx < len(fields) and \
                len(fields) == len(hfields) - (1 if "mounted" in header.lower() else 0):
            value = _parse_size(fields[avail_idx], unit)
        elif avail_idx is not None and avail_idx < len(fields):
            value = _parse_size(fields[avail_idx], unit)
        elif len(fields) >= 4:
            value = _parse_size(fields[3], unit)
        else:
            value = None
        if value is None and len(fields) >= 4:
            value = _parse_size(fields[3], unit)
        if value is not None:
            return value
    return None


def _df_free(path):
    if shutil.which("df") is None:
        return None
    try:
        result = subprocess.run(["df", "-Pk", path], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, universal_newlines=True,
                                timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return _parse_df_output(result.stdout)


def free_disk_space(path):
    path = _existing_ancestor(path)
    df = _df_free(path)
    if df is not None:
        return df
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def container_data_root():
    env = os.environ.get("APPCTL_RUNTIME_DATA_ROOT")
    if env:
        return env
    if shutil.which(CONTAINER_RUNTIME) is None:
        return None
    result = process_run([CONTAINER_RUNTIME, "info", "--format", "{{.DockerRootDir}}"])
    if result.return_code != 0:
        return None
    for line in (result.stdout or "").splitlines():
        line = line.strip().strip("'\"")
        if line.lower().startswith("docker root dir:"):
            line = line.split(":", 1)[1].strip()
        if line.startswith("/"):
            return line
    return None


def check_disk_space(soft=False):
    paths = [root_dir()]
    data_root = container_data_root()
    if data_root:
        paths.append(data_root)
    for path in paths:
        free = free_disk_space(path)
        log_entry("Free disk space on {}: {}".format(path, free))
        if free is not None and free < MIN_DISK_SPACE:
            if soft:
                return False
            error(DISK_SPACE_MSG)
    return True


# ---------------------------------------------------------------------------
# Image versions
# ---------------------------------------------------------------------------

DEFAULT_IMAGE_VERSIONS = {"nginx": "alpine"}
IMAGE_OPTION_PREFIX = "image:"


def _read_image_file(path, result):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        log_entry("Unable to read image versions file {}: {}".format(path, exc))
        return
    if isinstance(data, dict):
        for name, tag in data.items():
            if isinstance(name, str) and tag not in (None, ""):
                result[name] = str(tag)


def target_image_versions(defaults=True):
    """Image -> tag managed by the tool (tool defaults, then extensions)."""
    result = dict(DEFAULT_IMAGE_VERSIONS) if defaults else {}
    env = os.environ.get("APPCTL_IMAGE_VERSIONS")
    if env:
        tool_files = [env]
    else:
        tool_files = []
        for d in (os.path.dirname(os.path.abspath(__file__)), root_dir()):
            f = os.path.join(d, "img-versions.json")
            if f not in tool_files:
                tool_files.append(f)
    for tool_file in tool_files:
        if os.path.isfile(tool_file):
            _read_image_file(tool_file, result)
    for source, base in migration_sources()[1:]:
        candidate = os.path.join(os.path.dirname(base), "img-versions.json")
        if os.path.isfile(candidate):
            _read_image_file(candidate, result)
    return dict(sorted(result.items()))


def split_image(image):
    """'repo/name:tag' -> ('repo/name', 'tag' or None)."""
    image = str(image).strip()
    ref = image.split("@", 1)[0]
    slash = ref.rfind("/")
    colon = ref.rfind(":")
    if colon > slash:
        return ref[:colon], ref[colon + 1:]
    return ref, None


def stored_image_version(name):
    value = get_option(IMAGE_OPTION_PREFIX + name)
    return value if value not in (False, "") else None


def image_present(image):
    return docker_run(["image", "inspect", image]).return_code == 0


def changed_images(fresh=False):
    """Images whose observed version differs from the target (exact compare).

    Returns {name: (old_tag or None, new_tag)} in sorted order."""
    changed = {}
    present = runtime_images()
    for name, tag in target_image_versions().items():
        current = stored_image_version(name)
        if fresh and current is None and present is not None \
                and _image_in(name, tag, present):
            continue
        if current != tag:
            changed[name] = (current, tag)
        elif present is not None and not _image_in(name, tag, present):
            # Recorded, but not observed in the runtime: (re)pull it.
            changed[name] = (None, tag)
    return changed


def runtime_images():
    """Set of 'repository:tag' observed in the container runtime, or None
    when the runtime cannot be queried."""
    result = docker_run(["images", "--format", "{{.Repository}}:{{.Tag}}"])
    if result.return_code != 0:
        return None
    return set(l.strip() for l in (result.stdout or "").splitlines() if l.strip())


def _image_in(name, tag, present):
    ref = "{}:{}".format(name, tag)
    variants = {ref, "docker.io/" + ref, "docker.io/library/" + ref}
    if ref.startswith("docker.io/library/"):
        variants.add(ref[len("docker.io/library/"):])
    return bool(variants & present)


def pull_image(image):
    result = docker_run(["pull", image])
    if result.return_code != 0:
        log_entry("Pull of {} failed: {}".format(image, (result.stderr or "").strip()))
        raise StepFailed("Unable to pull {}.".format(image),
                         ["Unable to pull {}. Please check logs for more details.".format(image)])
    return True


# ---------------------------------------------------------------------------
# Container upgrades (global services and projects)
# ---------------------------------------------------------------------------

def _service_images(directory):
    """{service: image} for a compose project."""
    try:
        config = load_compose_config(directory)
    except CLIExit:
        return {}
    services = config.get("services") if isinstance(config, dict) else None
    result = {}
    for name, svc in (services or {}).items():
        if isinstance(svc, dict) and isinstance(svc.get("image"), str):
            result[str(name)] = svc["image"]
    return result


def affected_services(directory, changed):
    return [svc for svc, image in _service_images(directory).items()
            if split_image(image)[0] in changed]


def _rewrite_compose_images(files, changed):
    """Rewrite image tags of changed images in the compose files.

    Returns {path: original_text} of modified files."""
    originals = {}
    for path in files:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read()
            data = _load_yaml_text(text)
        except Exception:  # noqa: BLE001
            continue
        services = data.get("services") if isinstance(data, dict) else None
        modified = False
        for svc in (services or {}).values():
            if isinstance(svc, dict) and isinstance(svc.get("image"), str):
                name, tag = split_image(svc["image"])
                if name in changed and tag != changed[name][1]:
                    svc["image"] = "{}:{}".format(name, changed[name][1])
                    modified = True
        if modified:
            originals[path] = text
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(_dump_yaml(data) + "\n")
    return originals


def _restore_files(originals):
    for path, text in originals.items():
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)


def _compose_run(directory, project, args):
    check_runtime()
    cmd, _ = compose_command(directory, project)
    result = process_run(cmd + list(args))
    if result.return_code != 0:
        raise StepFailed("Compose command '{}' failed: {}".format(
            " ".join(args), (result.stderr or "").strip()))
    return True


def add_container_upgrade_steps(processor, label, directory, project, changed):
    """Safely replace the affected services of a compose project."""
    services = affected_services(directory, changed)
    if not services:
        log_entry("No image changes for {}; skipping.".format(label))
        return False
    state = {"running": [], "originals": {}}

    def stop_old():
        for svc in services:
            container = compose_container_name(directory, project, svc)
            if container_status(container) == "running":
                state["running"].append(svc)
        _compose_run(directory, project, ["stop"] + services)
        _compose_run(directory, project, ["rm", "-f"] + services)
        return True

    def restore_old():
        if state["running"]:
            _compose_run(directory, project, ["up", "-d", "--no-deps"] + state["running"])

    def rewrite():
        state["originals"] = _rewrite_compose_images(get_compose_files(directory), changed)
        return True

    def unrewrite():
        _restore_files(state["originals"])

    def start_new():
        return _compose_run(directory, project, ["up", "-d", "--no-deps"] + services)

    def remove_new():
        _compose_run(directory, project, ["rm", "-s", "-f"] + services)

    processor.add_step("Stop old containers of " + label, stop_old, restore_old)
    processor.add_step("Update image versions of " + label, rewrite, unrewrite)
    processor.add_step("Start upgraded containers of " + label, start_new, remove_new)
    return True


def project_directory(site):
    path = site.get("site_fs_path")
    if path and os.path.isdir(path):
        return path
    return site_dir(site["site_url"])


# ---------------------------------------------------------------------------
# Compose tool auto-upgrade
# ---------------------------------------------------------------------------

COMPOSE_MIN_VERSION = "2.27.0"


def parse_semver(text):
    match = re.search(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?", str(text or ""))
    if not match:
        return None
    major, minor, patch, pre = match.groups()
    return (int(major), int(minor or 0), int(patch or 0),
            0 if pre else 1, pre or "")


def semver_lt(a, b):
    pa, pb = parse_semver(a), parse_semver(b)
    if pa is None or pb is None:
        return False
    return pa < pb


def installed_compose_version():
    if shutil.which(compose_binary()[0]) is None:
        return None
    result = process_run(compose_binary() + ["version", "--short"])
    text = (result.stdout or "").strip()
    if result.return_code != 0 or not text:
        return None
    return text


def compose_plugin_path():
    env = os.environ.get("APPCTL_COMPOSE_PLUGIN_PATH")
    if env:
        return env
    standalone = shutil.which("docker-compose")
    if standalone:
        return standalone
    return os.path.join(os.path.expanduser("~"), ".docker", "cli-plugins", "docker-compose")


def compose_download_url(version):
    env = os.environ.get("APPCTL_COMPOSE_DOWNLOAD_URL")
    if env:
        return env.replace("{version}", version)
    system = "darwin" if sys.platform == "darwin" else "linux"
    machine = os.uname().machine.lower() if hasattr(os, "uname") else "x86_64"
    machine = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    return ("https://github.com/docker/compose/releases/download/v{0}/"
            "docker-compose-{1}-{2}".format(version, system, machine))


def _download(url, dest):
    import urllib.request
    with urllib.request.urlopen(url, timeout=60) as resp, open(dest, "wb") as fh:
        shutil.copyfileobj(resp, fh)


def upgrade_compose_tool():
    """Upgrade the compose tool when below the minimum version (semver).

    The previously working binary is backed up and restored on any failure."""
    current = installed_compose_version()
    if current is None or not semver_lt(current, COMPOSE_MIN_VERSION):
        return True
    log_entry("Compose tool {} is below {}; upgrading.".format(current, COMPOSE_MIN_VERSION))
    target = compose_plugin_path()
    backup = target + ".appctl-backup"
    tmp = target + ".appctl-new"
    had_old = os.path.lexists(target)
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if had_old:
            shutil.copy2(target, backup)
        _download(compose_download_url(COMPOSE_MIN_VERSION), tmp)
        os.chmod(tmp, 0o755)
        check = process_run([tmp, "version"])
        if check.return_code != 0:
            raise Exception("downloaded compose binary is not working")
        os.replace(tmp, target)
        new_version = installed_compose_version()
        if new_version is None or semver_lt(new_version, COMPOSE_MIN_VERSION):
            raise Exception("compose tool version after upgrade: {}".format(new_version))
    except Exception as exc:  # noqa: BLE001
        log_entry("Compose tool upgrade failed: {}".format(exc))
        try:
            if had_old and os.path.exists(backup):
                os.replace(backup, target)
            elif not had_old and os.path.lexists(target):
                os.remove(target)
        except OSError as rexc:
            log_entry("Unable to restore compose tool: {}".format(rexc))
        warning("Unable to upgrade the compose tool; keeping version {}.".format(current))
        return False
    finally:
        for path in (tmp, backup):
            if os.path.lexists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
    log_entry("Compose tool upgraded to {}.".format(COMPOSE_MIN_VERSION))
    return True


# ---------------------------------------------------------------------------
# Upgrade orchestration
# ---------------------------------------------------------------------------

MIGRATE_ERROR = "There was some error while migrating. Please check logs."


def tool_version():
    return os.environ.get("APPCTL_VERSION") or VERSION


def _stderr_error(msg):
    sys.stderr.write(colorize_prefix("Error") + " " + msg + "\n")
    log_entry("Error: " + msg)


def _migration_steps(processor, migration_type):
    """Run a migration batch as one revertable step (undo = batch rollback)."""
    state = {"done": []}

    def up():
        state["done"] = run_migration_batch(migration_type)
        return True

    def down():
        rollback_migration_batch(state["done"])

    processor.add_step("{} migrations".format(migration_type), up, down)


def prune_old_resources(changed):
    for name, (old, new) in changed.items():
        if old and old != new:
            result = docker_run(["rmi", "{}:{}".format(name, old)])
            if result.return_code != 0:
                log_entry("Unable to remove old image {}:{}".format(name, old))
    for args in (["image", "prune", "-f", "--filter", "label={}".format(LABEL_TOOL)],
                 ["network", "prune", "-f", "--filter", "label={}".format(LABEL_TOOL)]):
        try:
            result = docker_run(args)
            if result.return_code != 0:
                log_entry("Cleanup '{}' failed: {}".format(
                    " ".join(args), (result.stderr or "").strip()))
        except CLIExit:
            log_entry("Cleanup '{}' skipped: runtime unavailable".format(" ".join(args)))


def run_upgrade(full=True, fresh=False, soft_disk=False):
    """Run migrations and container upgrades.

    `full` is False for a fresh install or a same-version run with pending
    migrations: image versions are then only recorded, never pulled, and the
    compose tool check is skipped."""
    version = tool_version()
    if check_disk_space(soft=soft_disk) is False:
        log_entry("Not enough disk space for the initial image setup; skipped.")
        return False
    use_runtime = full and shutil.which(CONTAINER_RUNTIME) is not None
    if use_runtime and not fresh:
        upgrade_compose_tool()
    processor = RevertableStepProcessor("upgrade")
    _migration_steps(processor, "db")
    _migration_steps(processor, "container")
    changed = {}
    if use_runtime:
        def compute():
            changed.update(changed_images(fresh=fresh))
            return True

        processor.add_step("Compute changed images", compute)
        try:
            processor.execute()
        except Exception as exc:  # noqa: BLE001
            _upgrade_failed(exc)
        for name, (_old, new) in changed.items():
            image = "{}:{}".format(name, new)
            processor.add_step("Pull " + image, lambda image=image: pull_image(image))
        if changed and not fresh:
            add_container_upgrade_steps(processor, "global services", services_dir(),
                                        "appctl", changed)
            for site in get_sites():
                add_container_upgrade_steps(processor, "site " + site["site_url"],
                                            project_directory(site), site["site_url"],
                                            changed)
    try:
        processor.execute()
    except Exception as exc:  # noqa: BLE001
        _upgrade_failed(exc)
    record_image_versions(changed if use_runtime else None)
    set_option("version", version)
    if use_runtime and (changed or not fresh):
        prune_old_resources(changed)
    return True


def record_image_versions(changed=None):
    """Persist image versions: the upgraded ones, or (without a runtime
    upgrade) the target versions of images not recorded yet."""
    for name, tag in target_image_versions().items():
        if changed is not None:
            if name in changed or stored_image_version(name) != tag:
                set_option(IMAGE_OPTION_PREFIX + name, tag)
        elif stored_image_version(name) is None:
            set_option(IMAGE_OPTION_PREFIX + name, tag)


def _upgrade_failed(exc):
    messages = []
    if isinstance(exc, MigrationFileNotFound):
        messages.append(str(exc))
    elif isinstance(exc, MigrationFailed) and isinstance(exc.cause, MigrationFileNotFound):
        messages.append(str(exc.cause))
    elif isinstance(exc, MigrationFailed):
        messages.append(str(exc))
    elif isinstance(exc, StepFailed):
        messages += exc.user_messages
    log_entry("Upgrade failed: {}".format(exc))
    for msg in messages:
        _stderr_error(msg)
    error(MIGRATE_ERROR)


def maybe_upgrade(context=None):
    """Run the upgrade when the stored tool version differs from the current one."""
    if _CACHE.get("upgrade_checked"):
        return
    _CACHE["upgrade_checked"] = True
    context = context or {}
    first_run = get_option("version") in (False, "")
    _CACHE["isolate_stdin"] = True
    try:
        _maybe_upgrade_inner(context)
    finally:
        _CACHE["isolate_stdin"] = False
    if first_run:
        first_run_messages(context)


def _maybe_upgrade_inner(context):
    if True:
        stored = get_option("version")
        current = tool_version()
        if stored not in (False, "") and stored != current and not is_nightly(current) \
                and semver_lt(current, stored):
            if context.get("silent"):
                if not context.get("cli"):
                    raise CLIExit(1)
                return
            if context.get("cli"):
                warning("The AppCtl binary ({}) is older than the version recorded in "
                        "the database ({}).".format(current, stored))
                return
            error("The AppCtl binary ({}) is older than the version recorded in the "
                  "database ({}). Please update AppCtl to the latest version "
                  "using 'appctl cli update'.".format(current, stored))
        pending = any(discover_migrations(t) for t in MIGRATION_TYPES)
        if stored == current and not is_nightly(current):
            if pending:
                run_upgrade(full=False)
            return
        if stored in (False, ""):
            # Fresh install: no previous version recorded. With a usable
            # container runtime this is a version change from "nothing":
            # managed images not observed in the runtime are pulled.
            if shutil.which(CONTAINER_RUNTIME) is not None \
                    and runtime_images() is not None:
                log_entry("Fresh install detected: {}".format(tool_version()))
                run_upgrade(full=True, fresh=True, soft_disk=not pending)
            elif pending:
                run_upgrade(full=False)
            else:
                record_image_versions()
                set_option("version", tool_version())
            return
        log_entry("Version change detected: {} -> {}".format(stored, tool_version()))
        run_upgrade(full=True)


# ---------------------------------------------------------------------------
# Runtime binary resolution
# ---------------------------------------------------------------------------

RUNTIME_FALLBACK = "python3"
RUNTIME_MIN_VERSION = "3.6.0"


def runtime_binary():
    """Resolve the host runtime binary with deterministic precedence."""
    for var in ("APPCTL_RUNTIME_BIN", "APPCTL_RUNTIME_BIN_USED"):
        value = os.environ.get(var)
        if value and value.strip():
            return value.strip()
    if sys.executable:
        return sys.executable
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found:
            return found
    return RUNTIME_FALLBACK


def binary_path():
    return os.path.realpath(os.path.abspath(__file__))


def is_archive_mode():
    """Running from a packaged archive (e.g. a zipapp) rather than a source file."""
    path = os.path.abspath(__file__)
    if os.environ.get("APPCTL_ARCHIVE_MODE"):
        return _truthy(os.environ.get("APPCTL_ARCHIVE_MODE")) is not False
    return not os.path.isfile(path) or ".pyz" in path


def is_macos():
    return sys.platform == "darwin"


def is_nightly(version=None):
    return "nightly" in str(version if version is not None else tool_version()).lower()


# ---------------------------------------------------------------------------
# System requirement checks
# ---------------------------------------------------------------------------

REQUIREMENT_EXEMPT = ("cli", "config", "help")
MACOS_RUNTIME_HINT = ("Install it with your system package manager: "
                      "brew install --cask docker")


def _runtime_retry_delays():
    attempts = _env_int("APPCTL_RUNTIME_CHECK_ATTEMPTS", 3)
    attempts = max(1, attempts)
    delays, delay = [], 1.0
    for _ in range(attempts - 1):
        delays.append(delay)
        delay = min(delay * 2, 8)
    return attempts, delays


def _runtime_responsive():
    if shutil.which(CONTAINER_RUNTIME) is None:
        return False
    # Daemon-backed probes only (a client-only `version` may succeed while
    # the daemon is down). Exit code -1 means the status was unavailable
    # (SIGCHLD ignored), not that the runtime failed.
    for probe in (["ps"], ["ps", "-q"], ["info"],
                  ["info", "--format", "{{.DockerRootDir}}"]):
        if process_run([CONTAINER_RUNTIME] + probe, stdin="").return_code in (0, -1):
            return True
    return False


def check_container_runtime():
    attempts, delays = _runtime_retry_delays()
    for attempt in range(attempts):
        if _runtime_responsive():
            return True
        if attempt < len(delays):
            debug("Container runtime not responding, retrying in {}s.".format(
                delays[attempt]), "bootstrap")
            time.sleep(delays[attempt])
    if shutil.which(CONTAINER_RUNTIME) is None:
        msg = RUNTIME_MISSING_MSG
    else:
        msg = "Container runtime is not running or not responding."
    if is_macos():
        msg += " " + MACOS_RUNTIME_HINT
    error(msg)


def compose_tool_version():
    """(installed, version-or-None) of the compose tool."""
    binary = compose_binary()
    if shutil.which(binary[0]) is None:
        return False, None
    result = process_run(binary + ["version", "--short"], stdin="")
    if result.return_code not in (0, -1):
        result = process_run(binary + ["version"], stdin="")
    if result.return_code == -1:
        return True, None
    if result.return_code != 0:
        if binary[0] == CONTAINER_RUNTIME and os.path.isfile(compose_plugin_path()):
            return True, None
        return False, None
    text = (result.stdout or "").strip()
    match = re.search(r"\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z.-]+)?", text)
    return True, (match.group(0) if match else None)


def check_compose_tool():
    installed, version = compose_tool_version()
    if not installed:
        error("Compose tool is not installed. Please install the compose tool "
              "to run AppCtl.")
    if version and parse_semver(version) and semver_lt(version, COMPOSE_MIN_VERSION):
        error("AppCtl requires compose tool version {} or above. Installed version: "
              "{}.".format(COMPOSE_MIN_VERSION, version))
    return True


def check_host_runtime():
    current = "{}.{}.{}".format(*sys.version_info[:3])
    minimum = os.environ.get("APPCTL_MIN_RUNTIME_VERSION") or RUNTIME_MIN_VERSION
    if semver_lt(current, minimum):
        error("AppCtl requires runtime version {} or above. Installed version: "
              "{}.".format(minimum, current))
    return True


def check_system_requirements():
    if _CACHE.get("requirements_ok"):
        return True
    check_container_runtime()
    check_compose_tool()
    check_host_runtime()
    _CACHE["requirements_ok"] = True
    return True


# Command families that drive the container runtime / compose tool.
REQUIREMENT_FAMILIES = ("site", "shell", "service", "container", "network")


def requirements_exempt(positional):
    if not positional or positional[0] in REQUIREMENT_EXEMPT:
        return True
    return positional[0] not in REQUIREMENT_FAMILIES


# ---------------------------------------------------------------------------
# First-run setup
# ---------------------------------------------------------------------------

FIRST_RUN_SUCCESS = "AppCtl has been set up successfully."
MACOS_RUNTIME_INSTRUCTIONS = (
    "Please make sure the container runtime is configured to share '{}' "
    "(container runtime settings > Resources > File sharing) and has at "
    "least 4GB of memory allocated.")

# Commands whose output is machine-readable / shell-consumable.
MACHINE_COMMANDS = ("cli version", "cli cmd-dump", "cli param-dump", "cli alias",
                    "cli aliases", "cli completions", "cli has-command")
SILENT_COMMANDS = ("cli has-command", "cli completions")


def output_context(positional, assoc_list):
    path = " ".join(positional[:2])
    ctx = {"cli": bool(positional) and positional[0] == "cli", "output": "stdout",
           "silent": path in SILENT_COMMANDS, "path": path}
    machine = path in MACHINE_COMMANDS
    for key, value in assoc_list:
        if key == "format" and str(value).lower() not in ("table", "list"):
            machine = True
        if key in ("porcelain", "field"):
            machine = True
    family = positional[0] if positional else ""
    if ctx["silent"] or machine or family in ("", "help"):
        # Keep machine-readable / documentation payloads pristine.
        ctx["output"] = "none"
    elif family == "cli":
        # Printed on STDOUT once the command payload has been written, so
        # the payload itself (e.g. `cli info` key/value lines) stays intact.
        ctx["output"] = "stdout_deferred"
    else:
        # Other commands' STDOUT is consumed by scripts: keep it pristine.
        ctx["output"] = "stderr"
    return ctx


def flush_deferred_first_run():
    lines = _CACHE.pop("first_run_deferred", None)
    if lines:
        sys.stdout.write("\n".join(lines) + "\n")
        sys.stdout.flush()


def first_run_messages(context):
    target = context.get("output", "stdout")
    lines = [colorize_prefix("Success") + " " + FIRST_RUN_SUCCESS]
    if is_macos():
        lines.append(MACOS_RUNTIME_INSTRUCTIONS.format(root_dir()))
    log_entry("First run setup completed.")
    if target == "none" or RUNTIME.get("quiet"):
        return
    if target == "stdout_deferred":
        _CACHE["first_run_deferred"] = lines
        return
    stream = sys.stderr if target == "stderr" else sys.stdout
    for line in lines:
        stream.write(line + "\n")
    stream.flush()


# ---------------------------------------------------------------------------
# Releases / update checks
# ---------------------------------------------------------------------------

DEFAULT_RELEASES_URL = "https://api.github.com/repos/appctl/appctl/releases?per_page=100"
DEFAULT_NIGHTLY_VERSION_URL = "https://appctl.example.org/nightly/NIGHTLY_VERSION"
DEFAULT_NIGHTLY_PACKAGE_URL = "https://appctl.example.org/nightly/appctl.py"
UPDATE_TYPES = ("major", "minor", "patch")
LAST_UPDATE_CHECK_OPTION = "last_update_check"
MACOS_UPDATE_ERROR = ("Self-update is not available. Please use your system "
                      "package manager to update.")


class UpdateSourceError(Exception):
    """The releases / nightly source could not be queried."""

    def __init__(self, message, status=None):
        Exception.__init__(self, message)
        self.status = status


def _http_get(url, timeout=30, soft=False):
    import urllib.request
    import urllib.error
    req = urllib.request.Request(url, headers={"User-Agent": PROG,
                                               "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        msg = "Failed to get latest version (HTTP code {}).".format(exc.code)
        status = exc.code
    except (urllib.error.URLError, OSError, ValueError) as exc:
        msg = "Failed to get latest version ({}).".format(
            getattr(exc, "reason", None) or exc)
        status = None
    if soft:
        raise UpdateSourceError(msg, status)
    error(msg)


def releases_url():
    return os.environ.get("APPCTL_RELEASES_URL") or DEFAULT_RELEASES_URL


def nightly_version_url():
    return os.environ.get("APPCTL_NIGHTLY_VERSION_URL") or DEFAULT_NIGHTLY_VERSION_URL


def nightly_package_url():
    return os.environ.get("APPCTL_NIGHTLY_URL") or DEFAULT_NIGHTLY_PACKAGE_URL


def _release_package_url(release):
    for key in ("package_url", "url_package"):
        if release.get(key):
            return str(release[key])
    assets = release.get("assets") or []
    preferred = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        url = asset.get("browser_download_url") or asset.get("url")
        name = str(asset.get("name") or url or "")
        if not url:
            continue
        if name.endswith((".sha512", ".sha256", ".md5", ".asc", ".sig")):
            continue
        if name.endswith((".py", ".pyz", ".zip", ".tar.gz", ".tgz", ".tar")):
            return str(url)
        preferred = preferred or str(url)
    if preferred:
        return preferred
    return str(release.get("zipball_url") or release.get("tarball_url") or "")


def fetch_releases(soft=False):
    raw = _http_get(releases_url(), soft=soft)
    try:
        data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except ValueError:
        error("Failed to get latest version (invalid response).")
    if isinstance(data, dict):
        data = data.get("releases") or [data]
    releases = []
    for entry in data if isinstance(data, list) else []:
        if not isinstance(entry, dict):
            continue
        version = entry.get("tag_name") or entry.get("version") or entry.get("name")
        if not version:
            continue
        version = str(version).strip()
        if version[:1] in ("v", "V"):
            version = version[1:]
        parsed = parse_semver(version)
        if parsed is None:
            continue
        stable = not entry.get("prerelease") and not entry.get("draft") and parsed[3] == 1
        releases.append({"version": version, "stable": stable,
                         "package_url": _release_package_url(entry)})
    releases.sort(key=lambda r: parse_semver(r["version"]), reverse=True)
    return releases


def update_type(current, new):
    a, b = parse_semver(current), parse_semver(new)
    if a is None or b is None:
        return "major"
    if b[0] > a[0]:
        return "major"
    if b[1] > a[1]:
        return "minor"
    return "patch"


def fetch_nightly_version(soft=False):
    raw = _http_get(nightly_version_url(), soft=soft)
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
    return text.strip()


def get_updates(filter_type=None):
    try:
        return _get_updates(filter_type)
    except UpdateSourceError as exc:
        # A missing releases source (HTTP 404) means nothing has been
        # published: there is nothing newer to offer.
        log_entry(str(exc))
        if exc.status != 404:
            warning(str(exc))
        return []


def _get_updates(filter_type=None):
    current = tool_version()
    if is_nightly(current):
        nightly = fetch_nightly_version(soft=True)
        if nightly and nightly != current:
            return [{"version": nightly, "update_type": "nightly",
                     "package_url": nightly_package_url()}]
        return []
    found = {}
    for release in fetch_releases(soft=True):
        if not release["stable"]:
            continue
        if not semver_lt(current, release["version"]):
            continue
        kind = update_type(current, release["version"])
        if kind not in found:
            found[kind] = {"version": release["version"], "update_type": kind,
                           "package_url": release["package_url"]}
    if filter_type:
        return [found[filter_type]] if filter_type in found else []
    return [found[t] for t in UPDATE_TYPES if t in found]


def _last_filter(assoc):
    """Last of --patch/--minor/--major in command-line order."""
    chosen = None
    for key in RUNTIME.get("_explicit_keys") or []:
        if key in UPDATE_TYPES and assoc.get(key) not in (None, False):
            chosen = key
    if chosen is None:
        for key in UPDATE_TYPES:
            if assoc.get(key) not in (None, False):
                chosen = key
    return chosen


CHECK_UPDATE_FORMATS = ("table", "csv", "json", "count", "yaml")


def cli_check_update_handler(cmd, args, assoc):
    fmt = assoc.get("format")
    fmt = "table" if fmt in (None, True, False, "") else str(fmt).lower()
    if fmt not in CHECK_UPDATE_FORMATS:
        error("Invalid format: {}.".format(fmt))
    filter_type = _last_filter(assoc)
    updates = get_updates(filter_type)
    if not updates and fmt == "table":
        if filter_type:
            success("AppCtl is at the latest {} release.".format(filter_type))
        else:
            success("AppCtl is at the latest version.")
        return
    fields = ["version", "update_type", "package_url"]
    field = assoc.get("field")
    if fmt == "table" and field in (None, True, False, ""):
        requested = assoc.get("fields")
        formatter = Formatter(assoc, fields)
        if requested not in (None, True, False, ""):
            fields = [formatter.resolve_field(f, fields)
                      for f in str(requested).split(",") if f.strip()]
        out(_ascii_table(fields, [[_cell(u.get(f)) for f in fields] for u in updates]))
        return
    Formatter(dict(assoc, format=fmt), fields).display_items(updates)


# ---------------------------------------------------------------------------
# Self-update
# ---------------------------------------------------------------------------

def _download_to(url, dest):
    data = _http_get(url, timeout=120)
    with open(dest, "wb") as fh:
        fh.write(data)


def _find_script(directory):
    candidates = []
    for base, _dirs, files in os.walk(directory):
        for name in files:
            if name == "appctl.py":
                candidates.append(os.path.join(base, name))
    candidates.sort(key=lambda p: (p.count(os.sep), p))
    return candidates[0] if candidates else None


def validate_update(path, workdir):
    """Return the validated script path, or None when invalid."""
    import tarfile
    import zipfile
    candidate = path
    try:
        if zipfile.is_zipfile(path) or tarfile.is_tarfile(path):
            dest = os.path.join(workdir, "extracted")
            os.makedirs(dest, exist_ok=True)
            extract_archive(path, dest)
            candidate = _find_script(dest)
    except Exception as exc:  # noqa: BLE001
        log_entry("Update extraction failed: {}".format(exc))
        return None, None
    if not candidate or not os.path.isfile(candidate) or os.path.getsize(candidate) == 0:
        return None, None
    sandbox = os.path.join(workdir, "validate-root")
    os.makedirs(sandbox, exist_ok=True)
    env = {"APPCTL_ROOT_DIR": sandbox,
           "APPCTL_CONFIG_PATH": os.path.join(sandbox, "config.yml"),
           "APPCTL_DISABLE_AUTO_CHECK_UPDATE": "1", "APPCTL_REDISPATCH": "1"}
    env_clean = dict(os.environ)
    env_clean.pop("APPCTL_VERSION", None)
    env_clean.update(env)
    try:
        proc = subprocess.run([runtime_binary(), candidate, "cli", "version"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              stdin=subprocess.DEVNULL, env=env_clean,
                              universal_newlines=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        log_entry("Update validation failed: {}".format(exc))
        return None, None
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        log_entry("Update validation failed: exit {} {}".format(
            proc.returncode, (proc.stderr or "").strip()))
        return None, None
    return candidate, proc.stdout.strip()


def install_update(version, url):
    import tempfile
    target = binary_path()
    if not os.access(target, os.W_OK) or not os.access(os.path.dirname(target), os.W_OK):
        error("{} is not writable by current user.".format(target))
    workdir = tempfile.mkdtemp(prefix="appctl-update-")
    try:
        download = os.path.join(workdir, "download")
        log_entry("Downloading AppCtl {} from {}".format(version, url))
        _download_to(url, download)
        candidate, _reported = validate_update(download, workdir)
        if candidate is None:
            error("The downloaded AppCtl package is invalid or corrupted. "
                  "The current version has been kept.")
        tmp_target = target + ".appctl-new"
        try:
            shutil.copyfile(candidate, tmp_target)
            mode = os.stat(target).st_mode & 0o7777
            os.chmod(tmp_target, mode)
            os.replace(tmp_target, target)
        except OSError as exc:
            if os.path.exists(tmp_target):
                try:
                    os.remove(tmp_target)
                except OSError:
                    pass
            error("Cannot replace the AppCtl binary: {}".format(exc))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    success("Updated AppCtl to {}.".format(version))


def latest_stable_release():
    for release in fetch_releases():
        if release["stable"]:
            return release
    return None


def cli_update_handler(cmd, args, assoc):
    archive = assoc.get("archive")
    if archive not in (None, False):
        return cli_update_archive_handler(cmd, args, assoc)
    if is_macos():
        error(MACOS_UPDATE_ERROR)
    current = tool_version()
    if assoc.get("nightly") not in (None, False):
        question = ("You are currently using AppCtl version {}. Would you like to "
                    "update to the latest nightly?".format(current))
    elif assoc.get("stable") not in (None, False):
        question = ("You are currently using AppCtl version {}. Would you like to "
                    "update to the latest stable release?".format(current))
    else:
        question = ("You are currently using AppCtl version {}. Would you like to "
                    "check for and install the latest AppCtl update?".format(current))
    # Confirmation is required before anything is downloaded or replaced.
    if not confirm(question, assoc):
        raise CLIExit(1)
    if assoc.get("nightly") not in (None, False):
        version, url = "nightly", nightly_package_url()
    elif assoc.get("stable") not in (None, False):
        release = latest_stable_release()
        if release is None:
            error("Unable to find a stable AppCtl release.")
        version, url = release["version"], release["package_url"]
    else:
        filter_type = _last_filter(assoc)
        updates = get_updates(filter_type)
        if not updates:
            if filter_type:
                success("AppCtl is at the latest {} release.".format(filter_type))
            else:
                success("AppCtl is at the latest version.")
            return
        newest = updates[0]
        version, url = newest["version"], newest["package_url"]
    if not url:
        error("Unable to determine the download URL for AppCtl {}.".format(version))
    install_update(version, url)


# ---------------------------------------------------------------------------
# Auto-update checking
# ---------------------------------------------------------------------------

def _interactive():
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def auto_update_interval():
    value = os.environ.get("APPCTL_AUTO_CHECK_UPDATE_DAYS")
    try:
        days = int(str(value).strip()) if value not in (None, "") else 1
    except ValueError:
        days = 1
    return max(0, days)


def maybe_auto_check_update(context):
    if os.environ.get("APPCTL_DISABLE_AUTO_CHECK_UPDATE"):
        return
    if context.get("silent") or context.get("path") in ("cli update", "cli self-uninstall"):
        return
    if os.environ.get("APPCTL_REDISPATCH") or not _interactive():
        return
    target = binary_path()
    if not os.access(target, os.W_OK) or is_macos():
        return
    now = int(time.time())
    last = get_option(LAST_UPDATE_CHECK_OPTION)
    try:
        last = int(last) if last not in (False, "") else None
    except ValueError:
        last = None
    if last is not None and (now - last) // 86400 < auto_update_interval():
        return
    set_option(LAST_UPDATE_CHECK_OPTION, now)
    try:
        updates = get_updates()
    except CLIExit:
        return
    if not updates:
        return
    newest = updates[0]
    try:
        cli_update_handler(None, [], {})
    except CLIExit as exc:
        if exc.code:
            log_entry("Automatic update to {} failed.".format(newest["version"]))


# ---------------------------------------------------------------------------
# CLI management commands
# ---------------------------------------------------------------------------

def _cmd_entry(cmd):
    # `name` is the full command path (e.g. "cli version"), the key the
    # dump is sorted by.
    entry = {"name": cmd.path if cmd.parent is not None else (cmd.name or ""),
             "description": cmd.shortdesc or "",
             "longdesc": getattr(cmd, "longdesc", "") or ""}
    subs = sorted(cmd.subcommands.values(), key=lambda c: c.path)
    entry["subcommands"] = [_cmd_entry(c) for c in subs]
    if not cmd.subcommands:
        entry["synopsis"] = cmd.synopsis or ""
    elif cmd.handler is not None and cmd.synopsis:
        entry["synopsis"] = cmd.synopsis
    return entry


def cli_cmd_dump_handler(root):
    def handler(cmd, args, assoc):
        out(json.dumps(_cmd_entry(root), sort_keys=True))
    return handler


def cli_has_command_handler(root):
    def handler(cmd, args, assoc):
        words = []
        for arg in args:
            words.extend(str(arg).split())
        if not words:
            raise CLIExit(1)
        node = root
        for word in words:
            nxt = node.find_subcommand(word)
            if nxt is None:
                raise CLIExit(1)
            node = nxt
        raise CLIExit(0)
    return handler


def _docker_ids(args):
    result = process_run([CONTAINER_RUNTIME] + args, stdin="")
    if result.return_code != 0:
        return []
    return [l.strip() for l in (result.stdout or "").splitlines() if l.strip()]


def cli_self_uninstall_handler(cmd, args, assoc):
    check_system_requirements()
    if not confirm("Are you sure you want to remove AppCtl and all its sites "
                   "(along with their data)?", assoc):
        raise CLIExit(1)
    label = "label={}".format(LABEL_TOOL)
    steps = (
        (["ps", "-aq", "--filter", label], ["rm", "-f"], "containers"),
        (["network", "ls", "-q", "--filter", label], ["network", "rm"], "networks"),
        (["volume", "ls", "-q", "--filter", label], ["volume", "rm", "-f"], "volumes"),
        (["images", "-q", "--filter", label], ["rmi", "-f"], "images"),
    )
    for list_args, rm_args, what in steps:
        ids = _docker_ids(list_args)
        if ids:
            info("Removing {}...".format(what))
            result = process_run([CONTAINER_RUNTIME] + rm_args + ids, stdin="")
            if result.return_code != 0:
                log_entry("Unable to remove {}: {}".format(what, (result.stderr or "").strip()))
    directories = []
    try:
        for site in get_sites():
            if site.get("site_fs_path"):
                directories.append(site["site_fs_path"])
    except Exception:  # noqa: BLE001
        pass
    directories.append(projects_dir())
    db_close()
    for directory in directories:
        if directory and os.path.isdir(directory):
            shutil.rmtree(directory, ignore_errors=True)
    LOG_STATE["enabled"] = False
    root = root_dir()
    if os.path.isdir(root):
        shutil.rmtree(root, ignore_errors=True)
    if is_archive_mode():
        try:
            os.remove(binary_path())
        except OSError as exc:
            warning("Unable to remove the AppCtl binary: {}".format(exc))
    success("AppCtl has been uninstalled.")


def _shell_name():
    shell = os.environ.get("SHELL") or os.environ.get("COMSPEC") or ""
    return shell


def cli_info_handler(cmd, args, assoc):
    import platform
    fmt = assoc.get("format", "list")
    pkg = packages_dir()
    runtime_bin = runtime_binary()
    resolved = shutil.which(runtime_bin) if os.sep not in runtime_bin else runtime_bin
    data = [
        ("os", "{} {} {} {}".format(platform.system(), platform.release(),
                                    platform.version(), platform.machine()).strip()),
        ("shell", _shell_name()),
        ("runtime_binary", runtime_bin),
        ("runtime_binary_path", os.path.realpath(resolved) if resolved else None),
        ("runtime_version", "{}.{}.{}".format(*sys.version_info[:3])),
        ("python_version", "{}.{}.{}".format(*sys.version_info[:3])),
        ("appctl_binary_path", binary_path()),
        ("appctl_dir_path", os.path.dirname(binary_path())),
        ("root_dir", root_dir()),
        ("packages_dir", pkg if os.path.isdir(pkg) else None),
        ("global_config", CONFIG_PATHS.get("global") or None),
        ("project_config", CONFIG_PATHS.get("project") or None),
        ("strict_args_mode", bool(os.environ.get("APPCTL_STRICT_ARGS_MODE"))),
        ("name", PROG),
        ("version", tool_version()),
        ("nightly", is_nightly()),
    ]
    if fmt == "json":
        out(json.dumps(dict(data)))
    else:
        for key, value in data:
            if value is None:
                value = ""
            elif isinstance(value, bool):
                value = "true" if value else "false"
            out("{}:\t{}".format(INFO_LABELS.get(key, key), value))


INFO_LABELS = {
    "os": "OS",
    "shell": "Shell",
    "runtime_binary": "Runtime binary",
    "runtime_binary_path": "Runtime binary path",
    "runtime_version": "Runtime version",
    "python_version": "Python version",
    "appctl_binary_path": "Binary path",
    "appctl_dir_path": "Dir path",
    "root_dir": "Root dir",
    "packages_dir": "Packages dir",
    "global_config": "Global config",
    "project_config": "Project config",
    "strict_args_mode": "Strict args mode",
    "name": "Name",
    "version": "Version",
    "nightly": "Nightly",
}


# ---------------------------------------------------------------------------
# Tab completion
# ---------------------------------------------------------------------------

def _completion_desc(text):
    return str(text or "").replace("\n", " ").replace(":", "\\:")


def completions_handler(root):
    def handler(cmd, args, assoc):
        LOG_STATE["enabled"] = False
        line = assoc.get("line")
        line = "" if line in (None, True, False) else str(line)
        point = assoc.get("point")
        try:
            if point not in (None, True, False, ""):
                line = line[:max(0, int(str(point)))]
        except ValueError:
            pass
        shell = assoc.get("shell")
        shell = "bash" if shell in (None, True, False, "") else str(shell).lower()
        if shell not in ("bash", "zsh"):
            error("Invalid shell: {}. Supported shells: bash, zsh.".format(shell))
        try:
            words = shlex.split(line)
        except ValueError:
            words = line.split()
        if words and os.path.basename(words[0]) in (PROG, "appctl.py"):
            words = words[1:]
        trailing = line.endswith(" ") or not words
        prefix = "" if trailing else words[-1]
        path = words if trailing else words[:-1]
        node = root
        consumed_positional = 0
        used = set()
        for word in path:
            if word.startswith("--"):
                used.add(word[2:].split("=", 1)[0])
                continue
            if word.startswith("@") and node is root:
                continue
            nxt = node.find_subcommand(word) if node.subcommands else None
            if nxt is None:
                consumed_positional += 1
                continue
            node = nxt
        suggestions = []  # (value, description)
        is_leaf = node is not root and (not node.subcommands or node.handler is not None)
        if prefix.startswith("-") or (is_leaf and not node.subcommands):
            if is_leaf:
                for s in node.specs:
                    if s["type"] in ("assoc", "flag") and s["name"] not in used:
                        value = "--" + s["name"] + ("=" if s["type"] == "assoc" else "")
                        desc = "Accepts a value" if s["type"] == "assoc" else "Flag"
                        suggestions.append((value, desc))
                pos = [s for s in node.specs if s["type"] == "positional"]
                if not prefix.startswith("-") and pos:
                    spec = pos[min(consumed_positional, len(pos) - 1)]
                    if consumed_positional < len(pos) or spec.get("repeating"):
                        if "file" in spec["name"]:
                            suggestions.append(("<file>", "File"))
            if prefix.startswith("-"):
                for name, kind in GLOBAL_PARAMS.items():
                    if name in HIDDEN_PARAMS or name in DEPRECATED_PARAMS or name in used:
                        continue
                    value = "--" + name + ("" if kind == "flag" else "=")
                    if all(v != value for v, _ in suggestions):
                        suggestions.append((value, "Global parameter"))
        if node.subcommands and not prefix.startswith("-"):
            for c in node.sorted_subcommands():
                suggestions.append((c.name, c.shortdesc))
            if node is root:
                for alias in ALIASES:
                    suggestions.append((alias, "Alias"))
        seen = set()
        result = []
        for value, desc in suggestions:
            if value.startswith(prefix) and value not in seen:
                seen.add(value)
                result.append((value, desc))
        result.sort(key=lambda vd: vd[0])
        for value, desc in result:
            if shell == "zsh":
                out("{}:{}".format(value.replace(":", "\\:"), _completion_desc(desc)))
            else:
                out(value)
    return handler


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

def build_tree():
    root = Command("", shortdesc="Manage applications from the command line.")
    G = generic_handler

    def D(entity):
        return data_or_generic(list_handler(entity))

    def DG(entity):
        return data_or_generic(get_handler(entity))

    _register(root, "help", "Gets help on appctl, or on a specific command.",
              "[<command>...]", help_handler(root))

    # cli
    _register(root, "cli", "Reviews current appctl info and checks for updates.")
    _register(root, "cli version", "Prints appctl version.", "", cli_version_handler)
    _register(root, "cli info", "Prints various details about the appctl environment.",
              "[--format=<format>]", cli_info_handler, defaults={"format": "list"})
    _register(root, "cli check-update", "Checks for appctl updates.",
              "[--patch] [--minor] [--major] [--field=<field>] [--fields=<fields>] "
              "[--format=<format>]", cli_check_update_handler,
              defaults={"format": "table"})
    _register(root, "cli update", "Updates appctl to the latest release.",
              "[--patch] [--minor] [--major] [--stable] [--nightly] [--yes] "
              "[--insecure] [--archive=<archive>]", cli_update_handler)
    _register(root, "cli param-dump", "Dumps the list of global parameters, as JSON.",
              "[--with-values] [--format=<format>]", cli_param_dump_handler,
              defaults={"format": "json"}).hidden = True
    _register(root, "cli cmd-dump", "Dumps the list of installed commands, as JSON.",
              "", cli_cmd_dump_handler(root)).hidden = True
    _register(root, "cli has-command", "Detects if a command exists.",
              "<command-name>...", cli_has_command_handler(root))
    _register(root, "cli self-uninstall", "Removes appctl and all its resources from the system.",
              "[--yes]", cli_self_uninstall_handler)
    _register(root, "cli alias", "Lists registered aliases.",
              "[--format=<format>]", cli_alias_list_handler, defaults={"format": "yaml"})
    _register(root, "cli aliases", "Lists registered aliases.",
              "[--format=<format>]", cli_alias_list_handler, defaults={"format": "yaml"})
    _register(root, "cli alias list", "Lists available aliases.",
              "[--format=<format>]", cli_alias_list_handler, defaults={"format": "yaml"})
    _register(root, "cli alias get", "Gets the value for an alias.",
              "<key>", cli_alias_get_handler)

    # site
    _register(root, "site", "Creates, deletes, lists and manages sites.")
    _register(root, "site create", "Creates a site.",
              "<site-name> --type=<type> [--title=<title>] [--email=<email>] "
              "[--force] [--[no-]color] [--url=<url>] [--porcelain]",
              site_create_handler, alias="new")
    _register(root, "site delete", "Deletes a site.",
              "<site-name> [--yes] [--keep-tables]", site_delete_handler)
    _register(root, "site list", "Lists all sites.",
              "[--field=<field>] [--fields=<fields>] [--format=<format>]",
              site_list_handler(D("site")),
              alias="ls", defaults={"format": "table"})
    _register(root, "site empty", "Empties a site of its content.",
              "<site-name> [--uploads] [--yes]", G)
    _register(root, "site config", "Displays the merged compose configuration of a site.",
              "[<site-name>] [--services]", site_config_handler)
    _register(root, "site up", "Brings site services up in detached mode.",
              "[<site-name>] [<service>...] [--services=<services>]", site_up_handler,
              alias="enable").hidden = True
    _register(root, "site down", "Tears down site containers, networks and volumes.",
              "[<site-name>]", site_down_handler).hidden = True
    _register(root, "shell", "Runs a command or opens a shell inside a service container.",
              "[<site-name>] [--service=<service>] [--user=<user>] [--shell=<shell>] "
              "[--command=<command>] [--skip-tty[=<value>]]", shell_handler).hidden = True

    # service
    _register(root, "service", "Manages global services.").hidden = True
    _register(root, "service enable", "Boots global service containers.",
              "[<service>...]", service_enable_handler, alias="start").hidden = True
    _register(root, "service disable", "Stops global service containers.",
              "<service>...", _service_action(stop_container, "stop"), alias="stop").hidden = True
    _register(root, "service restart", "Restarts global service containers.",
              "<service>...", _service_action(restart_container, "restart")).hidden = True
    _register(root, "service list", "Lists global services.", "", service_list_handler).hidden = True

    # container
    _register(root, "container", "Manages individual containers by name.").hidden = True
    _register(root, "container status", "Prints a container's status.",
              "<container>", container_status_handler).hidden = True
    _register(root, "container boot", "Ensures a container is running.",
              "<container>", container_boot_handler).hidden = True
    _register(root, "container start", "Starts a container.",
              "<container>", _container_action(start_container, "start")).hidden = True
    _register(root, "container stop", "Stops a container.",
              "<container>", _container_action(stop_container, "stop")).hidden = True
    _register(root, "container restart", "Restarts a container.",
              "<container>", _container_action(restart_container, "restart")).hidden = True

    # network
    _register(root, "network", "Manages project networks.").hidden = True
    _register(root, "network create", "Creates a network.", "<network>", network_create_handler).hidden = True
    _register(root, "network connect", "Connects a network to a container.",
              "<network> <container>", network_connect_handler).hidden = True
    _register(root, "network disconnect", "Disconnects a network from a container.",
              "<network> <container>", network_disconnect_handler).hidden = True
    _register(root, "network rm", "Removes a network.", "<network>", network_rm_handler).hidden = True
    _register(root, "network exists", "Checks whether a network exists.",
              "<network>", network_exists_handler).hidden = True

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
              "[<filter>...] [--fields=<fields>] [--format=<format>] [--strict]",
              data_or_generic(config_list_handler),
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
              defaults={"format": "plaintext"}).stdin_arg = 1
    _register(root, "option get", "Gets the value for an option.",
              "<key> [--format=<format>]", G, defaults={"format": "var_export"})
    _register(root, "option update", "Updates an option value.",
              "<key> [<value>] [--autoload=<autoload>] [--format=<format>]", G,
              defaults={"format": "plaintext"}).stdin_arg = 1
    _register(root, "option delete", "Deletes an option.", "<key>...", G)
    _register(root, "option list", "Lists options and their values.",
              "[--search=<pattern>] [--exclude=<pattern>] [--autoload=<value>] "
              "[--field=<field>] [--fields=<fields>] [--format=<format>]", D("option"),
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
              "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>]", D("plugin"),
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
              "<id> [--field=<field>] [--fields=<fields>] [--format=<format>]", DG("post"),
              defaults={"format": "table"})
    _register(root, "post update", "Updates one or more existing posts.",
              "<id>... [--<field>=<value>] [--defer-term-counting]", G)
    _register(root, "post delete", "Deletes an existing post.",
              "<id>... [--force] [--defer-term-counting]", G)
    _register(root, "post list", "Gets a list of posts.",
              "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>]", D("post"),
              defaults={"format": "table"})

    # theme
    _register(root, "theme", "Manages themes, including installs, activations, and updates.")
    _register(root, "theme activate", "Activates a theme.", "<theme>", G)
    _register(root, "theme install", "Installs one or more themes.",
              "<theme>... [--version=<version>] [--force] [--activate]", G)
    _register(root, "theme delete", "Deletes one or more themes.",
              "[<theme>...] [--all] [--force]", G)
    _register(root, "theme list", "Gets a list of themes.",
              "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>]", D("theme"),
              defaults={"format": "table"})

    # user
    _register(root, "user", "Manages users, along with their roles, capabilities, and meta.")
    _register(root, "user create", "Creates a new user.",
              "<user-login> <user-email> [--role=<role>] [--user_pass=<password>] "
              "[--display_name=<name>] [--send-email] [--porcelain]", G,
              defaults={"role": "subscriber"})
    _register(root, "user get", "Gets details about a user.",
              "<user> [--field=<field>] [--fields=<fields>] [--format=<format>]", DG("user"),
              defaults={"format": "table"})
    _register(root, "user update", "Updates an existing user.",
              "<user>... [--user_pass=<password>] [--display_name=<name>] "
              "[--user_email=<email>] [--skip-email] [--<field>=<value>]", G)
    _register(root, "user delete", "Deletes one or more users.",
              "<user>... [--network] [--reassign=<user-id>] [--yes]", G)
    _register(root, "user list", "Lists users.",
              "[--role=<role>] [--<field>=<value>] [--field=<field>] "
              "[--fields=<fields>] [--format=<format>]", D("user"),
              defaults={"format": "table"})
    _register(root, "cli completions", "Generates tab completion strings.",
              "--line=<line> [--point=<point>] [--shell=<shell>]",
              completions_handler(root), defaults={"shell": "bash"}).hidden = True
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


def _run_upgrade_check(argv, context=None):
    if is_completion_invocation(argv) or os.environ.get("APPCTL_REDISPATCH"):
        return
    db_connection()
    if not os.environ.get("APPCTL_UPGRADING"):
        os.environ["APPCTL_UPGRADING"] = "1"
        try:
            maybe_upgrade(context)
        finally:
            os.environ.pop("APPCTL_UPGRADING", None)


def _startup_checks(argv, positional, assoc_list):
    context = output_context(positional, assoc_list)
    _run_upgrade_check(argv, context)
    if is_completion_invocation(argv) or os.environ.get("APPCTL_REDISPATCH"):
        return
    try:
        maybe_auto_check_update(context)
    except CLIExit:
        pass


def execute(argv, alias_cfg=None):
    if not argv:
        _startup_checks(argv, [], [])
        show_top_help(build_tree())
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
    RUNTIME["_explicit_keys"] = [k for k, _ in assoc_list]
    debug("global config: {}".format(CONFIG_PATHS["global"]), "bootstrap")
    debug("project config: {}".format(CONFIG_PATHS["project"]), "bootstrap")
    debug("runtime config: " + json.dumps(
        {k: v for k, v in runtime.items()}, sort_keys=True), "bootstrap")

    # With SIGCHLD ignored, every spawned process reports exit code -1:
    # warn up front so the condition is visible even before any spawn.
    if not is_completion_invocation(argv) and sigchld_ignored():
        warn_exit_code_minus_one()

    # Remote execution via --ssh (flag or config file), unless already
    # running through an alias (aliases handle their own ssh target).
    if alias_cfg is None and not is_completion_invocation(argv):
        ssh_target = runtime.get("ssh")
        if ssh_target is None or ssh_target is True or ssh_target is False:
            ssh_target = CONFIG_PATHS.get("_ssh") if "ssh" not in runtime else None
        if isinstance(ssh_target, str) and ssh_target.strip():
            remote_argv = []
            for arg in argv:
                parsed = parse_token(arg)
                if parsed is not None and parsed[0] == "ssh":
                    continue
                remote_argv.append(arg)
            return run_remote({"ssh": ssh_target.strip()}, remote_argv)

    if not _CACHE.get("cleaned") and not is_completion_invocation(argv):
        _CACHE["cleaned"] = True
        try:
            get_cache().clean()
        except OSError:
            pass

    _startup_checks(argv, positional, assoc_list)

    if not is_completion_invocation(argv):
        load_requires_and_exec(runtime)
        if sigchld_ignored():
            warn_exit_code_minus_one()

    # Build the command tree only now, so --require / exec code can customise
    # datasets and handlers before they are bound to commands.
    root = build_tree()
    cmd, args = resolve(root, positional)
    if cmd is not root:
        log_entry("Command: {} {}".format(PROG, cmd.path))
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
    if not is_completion_invocation(argv) and not os.environ.get("APPCTL_REDISPATCH") \
            and not requirements_exempt(cmd.path.split()):
        # System requirements are validated when the command first needs
        # the container runtime (see check_runtime()).
        _CACHE["requirements_gate"] = True
    debug("Running command: {}".format(cmd.path), "commands")
    cmd.handler(cmd, args, assoc)
    return 0


def is_completion_invocation(argv):
    if os.environ.get("APPCTL_COMPLETION") or os.environ.get("COMP_LINE"):
        return True
    words = [a for a in argv if not a.startswith("-") and not a.startswith("@")]
    return words[:2] == ["cli", "completions"]


def main():
    argv = sys.argv[1:]
    if is_completion_invocation(argv):
        LOG_STATE["enabled"] = False
    log_delimiter()
    try:
        code = run(argv)
    except CLIExit as exc:
        code = exc.code
    except KeyboardInterrupt:
        code = 130
    flush_deferred_first_run()
    sys.stdout.flush()
    if not is_completion_invocation(argv):
        debug("Return code: {}".format(code), "bootstrap")
    log_entry("Exit code: {}".format(code))
    sys.exit(code)


if __name__ == "__main__":
    # Let `import appctl` (e.g. from --require files) share this live module.
    sys.modules.setdefault("appctl", sys.modules[__name__])
    main()
