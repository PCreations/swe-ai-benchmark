#!/usr/bin/env python3
"""appctl - hierarchical command-line dispatcher."""

import json
import os
import re
import shutil
import sys
import tempfile

VERSION = "1.0.0"
PROG = "appctl"

# ---------------------------------------------------------------------------
# Synopsis parsing
# ---------------------------------------------------------------------------

_RE_POSITIONAL = re.compile(r"^<([a-zA-Z0-9_|-]+)>$")
_RE_ASSOC = re.compile(r"^--([a-zA-Z0-9_-]+)(\[)?=<([^<>]+)>(\])?$")
_RE_FLAG = re.compile(r"^--(\[no-\])?([a-zA-Z0-9_-]+)$")
_RE_GENERIC = re.compile(r"^--<([a-zA-Z0-9_-]+)>=<([a-zA-Z0-9_-]+)>$")


def parse_synopsis(synopsis):
    """Classify every token of a synopsis string."""
    spec = []
    for token in synopsis.split():
        part = {"token": token, "optional": False, "repeating": False}
        inner = token
        m = re.match(r"^\[(.+)\]$", inner)
        if m and not _RE_ASSOC.match(inner):
            part["optional"] = True
            inner = m.group(1)
        if inner.endswith("..."):
            part["repeating"] = True
            inner = inner[:-3]

        m = _RE_POSITIONAL.match(inner)
        if m:
            part.update(type="positional", name=m.group(1))
            spec.append(part)
            continue
        m = _RE_GENERIC.match(inner)
        if m:
            part.update(type="generic", name=m.group(1), value=m.group(2))
            spec.append(part)
            continue
        m = _RE_ASSOC.match(inner)
        if m and bool(m.group(2)) == bool(m.group(4)):
            part.update(type="assoc", name=m.group(1), value=m.group(3),
                        value_optional=bool(m.group(2)))
            spec.append(part)
            continue
        m = _RE_FLAG.match(inner)
        if m:
            part.update(type="flag", name=m.group(2), negatable=bool(m.group(1)))
            spec.append(part)
            continue
        part.update(type="unknown", name=None)
        spec.append(part)
    return spec


# ---------------------------------------------------------------------------
# Command model
# ---------------------------------------------------------------------------

class Command(object):
    def __init__(self, name, parent=None, synopsis="", desc="", alias=None,
                 handler=None, defaults=None, longdesc=""):
        self.name = name
        self.parent = parent
        self.synopsis = synopsis
        self.desc = desc
        self.alias = alias
        self.handler = handler
        self.defaults = defaults or {}
        self.longdesc = longdesc
        self.subcommands = {}

    @property
    def path(self):
        parts = []
        cmd = self
        while cmd is not None and cmd.parent is not None:
            parts.append(cmd.name)
            cmd = cmd.parent
        return " ".join(reversed(parts))

    def add(self, cmd):
        cmd.parent = self
        self.subcommands[cmd.name] = cmd
        return cmd

    def sorted_subcommands(self):
        return sorted(self.subcommands.values(),
                      key=lambda c: (c.name.lower(), c.name))

    def find_subcommand(self, token):
        if token in self.subcommands:
            return self.subcommands[token]
        for sub in self.sorted_subcommands():
            if sub.alias and sub.alias == token:
                return sub
        return None

    def can_have_subcommands(self):
        return bool(self.subcommands)

    def usage_line(self):
        line = "%s %s" % (PROG, self.path)
        if self.synopsis:
            line += " " + self.synopsis
        return line.strip()


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

class Exit(Exception):
    def __init__(self, code):
        Exception.__init__(self, code)
        self.code = code


import time as _time

_START_TIME = _time.time()

# Output state, configured from runtime parameters.
STATE = {"color": "auto", "quiet": False, "debug": False}

# Effective runtime configuration of the command being executed.
RUNTIME = {}

# File logging state.
LOG = {"enabled": False, "fh": None, "secrets": []}

REDACTED = "[REDACTED]"
_SENSITIVE_RE = re.compile(r"(pass|pwd|secret|token|credential|api[_-]?key|"
                           r"private[_-]?key|auth)", re.I)

COLORS = {
    "Error": "\033[1;31m",
    "Warning": "\033[1;33m",
    "Success": "\033[1;32m",
    "Debug": "\033[1;34m",
}
RESET = "\033[0m"


def _falsy(value):
    return value is None or value is False or \
        str(value).strip().lower() in ("", "false", "0", "no", "off")


def color_enabled():
    value = STATE.get("color", "auto")
    if value is True:
        return True
    if value is False:
        return False
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "on", "always", "force"):
        return True
    if text in ("false", "0", "no", "off", "never", ""):
        return False
    # auto
    try:
        tty = sys.stdout.isatty()
    except (AttributeError, ValueError):
        tty = False
    return tty and os.name != "nt" and not sys.platform.startswith("win")


def colorize_prefix(prefix):
    """Return 'Prefix:' with the prefix colored when color is enabled."""
    if color_enabled():
        return "%s%s:%s" % (COLORS.get(prefix, ""), prefix, RESET)
    return prefix + ":"


def is_sensitive_name(name):
    return bool(name) and bool(_SENSITIVE_RE.search(str(name)))


def add_secret(value):
    if value is None or value is True or value is False:
        return
    value = str(value)
    if value.strip() and value not in LOG["secrets"]:
        LOG["secrets"].append(value)
        LOG["secrets"].sort(key=len, reverse=True)
        stripped = value.strip()
        if stripped != value:
            add_secret(stripped)


def scrub(text):
    for secret in LOG["secrets"]:
        text = text.replace(secret, REDACTED)
    return text


def _timestamp():
    import datetime
    now = datetime.datetime.now(datetime.timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def log_path():
    return os.path.join(get_root_dir(), "logs", "%s.log" % PROG)


def log_start(argv):
    """Open the log file and write the invocation delimiter."""
    LOG["enabled"] = True
    try:
        path = log_path()
        directory = os.path.dirname(path)
        if not os.path.isdir(directory):
            os.makedirs(directory)
        LOG["fh"] = open(path, "a")
    except (IOError, OSError):
        LOG["fh"] = None
        return
    shown = []
    for arg in argv:
        if arg.startswith("--") and "=" in arg:
            key, value = arg[2:].split("=", 1)
            if is_sensitive_name(key):
                add_secret(value)
                arg = "--%s=%s" % (key, REDACTED)
        shown.append(arg)
    _log_raw("=" * 72)
    log_write("INVOKE", " ".join([PROG] + shown))


def log_stop():
    fh = LOG.get("fh")
    if fh is not None:
        try:
            fh.close()
        except (IOError, OSError):
            pass
    LOG["fh"] = None
    LOG["enabled"] = False


def _log_raw(line):
    fh = LOG.get("fh")
    if fh is None:
        return
    try:
        fh.write(line + "\n")
        fh.flush()
    except (IOError, OSError):
        pass


def log_write(level, msg):
    if not LOG["enabled"] or LOG.get("fh") is None:
        return
    ts = _timestamp()
    for line in scrub(str(msg)).split("\n"):
        _log_raw("[%s] %s: %s" % (ts, level, line))


def out(msg=""):
    sys.stdout.write(msg + "\n")


def _flush():
    try:
        sys.stdout.flush()
    except (IOError, ValueError):
        pass


def error(msg, code=1, sensitive=False):
    _flush()
    sys.stderr.write(colorize_prefix("Error") + " " + msg + "\n")
    if sensitive:
        log_write("ERROR", "[sensitive error message redacted]")
    else:
        log_write("ERROR", msg)
    raise Exit(code)


def error_multi_line(lines, code=1, sensitive=False):
    """Display a multi-line error inside a highlighted box."""
    if isinstance(lines, str):
        lines = lines.split("\n")
    lines = [str(l) for l in lines]
    width = max([len(l) for l in lines] + [0])
    border = "+" + "-" * (width + 2) + "+"
    color = color_enabled()
    box = [border] + ["| %s |" % l.ljust(width) for l in lines] + [border]
    _flush()
    sys.stderr.write(colorize_prefix("Error") + "\n")
    for row in box:
        if color:
            row = "\033[41;37m" + row + RESET
        sys.stderr.write(row + "\n")
    if sensitive:
        log_write("ERROR", "[sensitive error message redacted]")
    else:
        log_write("ERROR", "\n".join(lines))
    raise Exit(code)


def warning(msg):
    if STATE.get("quiet"):
        log_write("WARNING", msg)
        return
    _flush()
    sys.stderr.write(colorize_prefix("Warning") + " " + msg + "\n")
    log_write("WARNING", msg)


def success(msg):
    if STATE.get("quiet"):
        return
    out(colorize_prefix("Success") + " " + msg)


def info(msg, sensitive=False):
    """General informational output: STDOUT + log file."""
    if STATE.get("quiet"):
        return
    out(msg)
    if sensitive:
        log_write("INFO", "[sensitive output redacted]")
    else:
        log_write("INFO", msg)


def debug(msg, runtime=None, group=None):
    flag = runtime.get("debug") if runtime is not None else STATE.get("debug")
    if _falsy(flag):
        return
    active = None if flag is True or str(flag).lower() in ("true", "1") \
        else str(flag)
    if active is not None and group != active:
        return
    elapsed = "(%.3fs)" % (_time.time() - _START_TIME)
    if active is not None:
        label = "Debug"
        if color_enabled():
            label = COLORS["Debug"] + "Debug" + RESET
        line = "%s (%s): %s %s" % (label, active, msg, elapsed)
        logged = "(%s) %s %s" % (active, msg, elapsed)
    else:
        line = "%s %s %s" % (colorize_prefix("Debug"), msg, elapsed)
        logged = "%s %s" % (msg, elapsed)
    _flush()
    sys.stderr.write(line + "\n")
    log_write("DEBUG", logged)


def prompt(question):
    """Display a question and read one normalized line from STDIN."""
    sys.stdout.write(question)
    _flush()
    try:
        answer = sys.stdin.readline()
    except (IOError, OSError, ValueError, AttributeError):
        answer = ""
    return (answer or "").strip().lower()


def confirm(question, assoc=None):
    if assoc and not _falsy(assoc.get("yes")):
        return True
    answer = prompt(question + " [y/n] ")
    if answer != "y":
        warning("Operation cancelled.")
        return False
    return True


def read_stdin(first_timeout=0.5, timeout=10.0):
    """Read STDIN without blocking forever when nothing is piped."""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return None
        fd = sys.stdin.fileno()
    except (AttributeError, ValueError, OSError):
        return None
    chunks = []
    try:
        import select
        wait = first_timeout
        while True:
            ready, _, _ = select.select([fd], [], [], wait)
            if not ready:
                break
            data = os.read(fd, 65536)
            if not data:
                break
            chunks.append(data)
            wait = timeout
    except (ImportError, OSError, ValueError):
        try:
            return sys.stdin.read()
        except (IOError, OSError, ValueError):
            return None
    if not chunks:
        return None
    return b"".join(chunks).decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# Suggestions
# ---------------------------------------------------------------------------

SYNONYMS = {
    "add": "create",
    "new": "create",
    "make": "create",
    "check": "check-update",
    "clear": "flush",
    "purge": "flush",
    "del": "delete",
    "remove": "delete",
    "rm": "delete",
    "trash": "delete",
    "destroy": "delete",
    "show": "get",
    "view": "get",
    "fetch": "get",
    "ls": "list",
    "upgrade": "update",
    "edit": "update",
    "enable": "activate",
    "disable": "deactivate",
    "exec": "eval",
    "exec-file": "eval-file",
    "v": "version",
    "ver": "version",
    "setting": "option",
    "settings": "option",
    "configuration": "config",
    "conf": "config",
    "extension": "plugin",
    "extensions": "plugin",
    "users": "user",
    "sites": "site",
    "plugins": "plugin",
    "themes": "theme",
    "posts": "post",
    "options": "option",
    "database": "db",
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
                           prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def get_suggestion(target, options, threshold=2, use_synonyms=True):
    options = sorted(set(options), key=lambda o: (o.lower(), o))
    if use_synonyms:
        syn = SYNONYMS.get(target)
        if syn is not None and syn in options:
            return syn
    best = None
    best_dist = None
    for opt in options:
        d = levenshtein(target, opt)
        if best_dist is None or d < best_dist:
            best, best_dist = opt, d
    if best is not None and best_dist <= threshold and best != target:
        return best
    return ""


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

def _p(runtime, file, default=None, value=False, deprecated=None,
       hidden=False, multiple=False):
    return {"runtime": runtime, "file": file, "default": default,
            "value": value, "deprecated": deprecated, "hidden": hidden,
            "multiple": multiple}


# Full global-parameter specification.
CONFIG_SPEC = {
    # connection / bootstrap parameters
    "path": _p(True, True, value=True),
    "url": _p(True, True, value=True),
    "ssh": _p(True, True, value=True),
    "http": _p(True, True, value=True),
    "user": _p(True, True, value=True),
    "skip-plugins": _p(True, True, default=False),
    "skip-themes": _p(True, True, default=False),
    "skip-packages": _p(True, True, default=False),
    "require": _p(True, True, value=True, default=[], multiple=True),
    "exec": _p(True, True, value=True, default=[], multiple=True),
    "context": _p(True, True, value=True),
    "prompt": _p(True, False, default=False),
    # deprecated / hidden
    "blog": _p(True, True, value=True, deprecated="url", hidden=True),
    # global configuration parameters
    "disabled_commands": _p(False, True, default=[]),
    "projects_path": _p(False, True),
    "locale": _p(False, True, default="en_US"),
    "cert-email": _p(False, True),
    "env": _p(False, True),
    "admin-email": _p(False, True),
    "sysctl": _p(False, True),
    "skip-tty": _p(True, True, default=False, hidden=True),
    "custom-compose": _p(True, True, value=True, hidden=True),
    "installer_version": _p(False, True, default="stable"),
    "color": _p(True, True, default="auto"),
    "debug": _p(True, False, default=False),
    "quiet": _p(True, False, default=False),
}

# Runtime (command line) global parameters: name -> takes value?
GLOBAL_PARAMS = dict((k, v["value"]) for k, v in CONFIG_SPEC.items()
                     if v["runtime"])
VISIBLE_GLOBAL_PARAMS = dict((k, v["value"]) for k, v in CONFIG_SPEC.items()
                             if v["runtime"] and not v["hidden"])


def parse_token(arg):
    """Return ('positional', value) or ('assoc', key, value)."""
    if arg.startswith("--") and len(arg) > 2:
        body = arg[2:]
        if "=" in body:
            key, value = body.split("=", 1)
            return ("assoc", key, value)
        if body.startswith("no-") and len(body) > 3:
            return ("assoc", body[3:], False, body)
        return ("assoc", body, True)
    return ("positional", arg)


def split_args(argv):
    """Split argv into positionals, command assoc args and global config."""
    strict = bool(os.environ.get("APPCTL_STRICT_ARGS_MODE", ""))
    positionals = []
    assoc = []          # list of (key, value, raw_key)
    runtime = {}
    seen_positional = False
    for arg in argv:
        parsed = parse_token(arg)
        if parsed[0] == "positional":
            positionals.append(parsed[1])
            seen_positional = True
            continue
        key, value = parsed[1], parsed[2]
        raw_key = parsed[3] if len(parsed) > 3 else key
        is_global = key in GLOBAL_PARAMS or raw_key in GLOBAL_PARAMS
        if is_global and (not strict or not seen_positional):
            gkey = raw_key if raw_key in GLOBAL_PARAMS else key
            gvalue = value if gkey == key else True
            spec = CONFIG_SPEC[gkey]
            if spec["deprecated"]:
                warning("The --%s global parameter is deprecated." % gkey)
                runtime[gkey] = gvalue
                gkey = spec["deprecated"]
            if spec["multiple"] or CONFIG_SPEC[gkey]["multiple"]:
                runtime.setdefault(gkey, []).append(gvalue)
            else:
                runtime[gkey] = gvalue
            continue
        assoc.append((key, value, raw_key))
    return positionals, assoc, runtime


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def validate_and_prepare(cmd, args, assoc_list):
    spec = parse_synopsis(cmd.synopsis)

    unknown_parts = [p["token"] for p in spec if p["type"] == "unknown"]
    if unknown_parts:
        error("Invalid synopsis part: %s" % unknown_parts[0])

    assoc = {}
    for key, value, raw_key in assoc_list:
        # A parameter literally named "no-..." keeps its raw form.
        if value is False and raw_key != key and any(
                p.get("name") == raw_key and p["type"] in ("flag", "assoc")
                for p in spec):
            assoc[raw_key] = True
        else:
            assoc[key] = value

    positional_spec = [p for p in spec if p["type"] == "positional"]
    required_pos = [p for p in positional_spec if not p["optional"]]
    args = list(args)
    stdin_fallback = False
    if len(args) < len(positional_spec):
        missing = positional_spec[len(args)]
        if not missing["optional"] or (
                missing["name"] not in cmd.defaults and
                not missing["repeating"]):
            stdin_fallback = True
            raw = read_stdin()
            if raw is not None and raw.strip():
                fmt = assoc.get("format", cmd.defaults.get("format"))
                if fmt == "json":
                    try:
                        args.append(json.loads(raw))
                    except ValueError:
                        error("Invalid JSON: %s" % raw.rstrip("\r\n"),
                              sensitive=True)
                else:
                    args.append(raw.rstrip("\r\n"))
    if len(args) < len(required_pos):
        out("usage: " + cmd.usage_line())
        raise Exit(1)
    if not any(p["repeating"] for p in positional_spec):
        extra = args[len(positional_spec):]
        if extra:
            error("Too many positional arguments: " + " ".join(extra))

    errors = []      # list of (key, message)
    warnings = []
    known = []
    has_generic = any(p["type"] == "generic" for p in spec)
    if stdin_fallback and "format" not in known:
        known.append("format")
    for p in spec:
        if p["type"] not in ("assoc", "flag"):
            continue
        key = p["name"]
        known.append(key)
        if p["type"] == "assoc":
            if key not in assoc:
                if not p["optional"]:
                    errors.append((key, "missing --%s parameter" % key))
            else:
                value = assoc[key]
                if value is True or value is False:
                    if not p["value_optional"]:
                        msg = "--%s parameter needs a value" % key
                        if p["optional"]:
                            warnings.append(msg)
                            del assoc[key]
                        else:
                            errors.append((key, msg))
                elif value == "" and not p["optional"]:
                    errors.append((key, "missing --%s parameter" % key))

    if not has_generic:
        for key in list(dict.fromkeys(k for k, _, _ in assoc_list)):
            name = key if key in assoc else None
            if name is None:
                # Raw "no-x" key retained.
                continue
            if name in known:
                continue
            msg = "unknown --%s parameter" % name
            suggestion = get_suggestion(name, known, use_synonyms=False)
            if suggestion:
                msg += "\nDid you mean '--%s'?" % suggestion
            errors.append((name, msg))

    for w in warnings:
        warning(w)
    if errors:
        text = "Parameter errors:"
        for _, msg in errors:
            text += "\n " + msg
        error(text)

    # Apply defaults.
    for p in spec:
        name = p.get("name")
        if p["type"] in ("assoc", "flag") and name not in assoc \
                and name in cmd.defaults:
            assoc[name] = cmd.defaults[name]
    pos_names = [p["name"] for p in positional_spec]
    args = list(args)
    for idx, name in enumerate(pos_names):
        if idx >= len(args) and name in cmd.defaults:
            args.append(cmd.defaults[name])
        elif idx >= len(args):
            break
    return args, assoc


# ---------------------------------------------------------------------------
# Help
# ---------------------------------------------------------------------------

def format_listing(cmds):
    if not cmds:
        return []
    width = max(len(c.name) for c in cmds)
    lines = []
    for c in cmds:
        lines.append(("  %-*s  %s" % (width, c.name, c.desc)).rstrip())
    return lines


def show_help(cmd):
    lines = ["NAME", ""]
    if cmd.parent is None:
        lines.append("  %s" % PROG)
        lines += ["", "DESCRIPTION", "",
                  "  Manage applications and sites from the command line.",
                  "", "SYNOPSIS", "", "  %s <command>" % PROG,
                  "", "SUBCOMMANDS", ""]
        lines += format_listing(cmd.sorted_subcommands())
        lines += ["", "GLOBAL PARAMETERS", ""]
        lines += ["  --%s" % k + ("=<value>" if v else "")
                  for k, v in sorted(VISIBLE_GLOBAL_PARAMS.items())]
        lines += ["", "  See '%s help <command>' for more information on a "
                      "specific command." % PROG]
    else:
        lines.append("  %s %s" % (PROG, cmd.path))
        lines += ["", "DESCRIPTION", "", "  " + cmd.desc]
        if cmd.longdesc:
            lines += ["", "  " + cmd.longdesc]
        lines += ["", "SYNOPSIS", ""]
        if cmd.subcommands:
            lines.append("  %s %s <command>" % (PROG, cmd.path))
        else:
            lines.append("  " + cmd.usage_line())
        if cmd.alias:
            lines += ["", "ALIAS", "", "  " + cmd.alias]
        if cmd.subcommands:
            lines += ["", "SUBCOMMANDS", ""]
            lines += format_listing(cmd.sorted_subcommands())
    for line in lines:
        out(line)


def show_composite_usage(cmd):
    subs = cmd.sorted_subcommands()
    for i, sub in enumerate(subs):
        prefix = "usage: " if i == 0 else "   or: "
        if sub.subcommands:
            out(prefix + "%s %s <command>" % (PROG, sub.path))
        else:
            out(prefix + sub.usage_line())
    out("")
    out("See '%s help %s <command>' for more information on a specific "
        "command." % (PROG, cmd.path))


# ---------------------------------------------------------------------------
# Command resolution
# ---------------------------------------------------------------------------

def resolve(root, positionals, disabled=None):
    """Return (command, remaining positionals) or raise via error()."""
    cmd = root
    rest = list(positionals)
    disabled = [" ".join(str(d).split()) for d in (disabled or [])]
    typed = []
    while rest and cmd.subcommands:
        token = rest[0]
        sub = cmd.find_subcommand(token)
        if sub is None:
            if cmd.handler is not None:
                break
            names = [c.name for c in cmd.subcommands.values()]
            suggestion = get_suggestion(token, names)
            if cmd.parent is None:
                msg = ("'%s' is not a registered %s command. See '%s help' "
                       "for available commands." % (token, PROG, PROG))
            else:
                msg = ("'%s' is not a registered subcommand of '%s'. See "
                       "'%s help %s' for available subcommands."
                       % (token, cmd.path, PROG, cmd.path))
            if suggestion:
                msg += "\nDid you mean '%s'?" % suggestion
            error(msg)
        cmd = sub
        typed.append(rest.pop(0))
        if disabled:
            for candidate in (" ".join(typed), cmd.path):
                if candidate in disabled:
                    error("The '%s' command has been disabled." % candidate)
    return cmd, rest


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------

def generic_handler(cmd, args, assoc, runtime):
    payload = {"command": cmd.path, "args": args, "assoc_args": assoc}
    if not runtime.get("quiet"):
        success("Ran '%s %s'." % (PROG, cmd.path))
        sensitive = any(is_sensitive_name(k) for k in assoc)
        info(json.dumps(payload, sort_keys=True), sensitive=sensitive)


# ---------------------------------------------------------------------------
# Formatter
# ---------------------------------------------------------------------------

FORMATS = ("table", "csv", "json", "yaml", "count", "ids")


def stringify(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple, dict)):
        return json.dumps(value)
    return str(value)


def render_table(headers, rows):
    rows = [[stringify(c) for c in r] for r in rows]
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"

    def line(cells):
        return "| " + " | ".join(c.ljust(widths[i])
                                 for i, c in enumerate(cells)) + " |"
    lines = [sep, line(headers), sep]
    lines += [line(r) for r in rows]
    lines.append(sep)
    return "\n".join(lines)


def render_csv(headers, rows):
    import csv
    import io
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow([stringify(c) for c in row])
    return buf.getvalue().rstrip("\n")


def render_yaml(data):
    try:
        import yaml
        return yaml.safe_dump(data, default_flow_style=False,
                              sort_keys=False, allow_unicode=True).rstrip("\n")
    except ImportError:  # pragma: no cover
        return json.dumps(data, indent=4)


class Formatter(object):
    """Render command results according to --format/--field/--fields."""

    def __init__(self, assoc, fields, prefix=None, all_fields=None):
        fmt = assoc.get("format")
        self.format = fmt if isinstance(fmt, str) and fmt else "table"
        field = assoc.get("field")
        self.field = field if isinstance(field, str) and field else None
        raw = assoc.get("fields")
        if isinstance(raw, (list, tuple)):
            raw = ",".join(raw)
        self.requested = None
        if isinstance(raw, str) and raw.strip():
            self.requested = [f.strip() for f in raw.split(",") if f.strip()]
        self.prefix = prefix
        self.default_fields = list(fields)
        self.all_fields = list(all_fields or fields)

    def resolve_field(self, name, available):
        if name in available:
            return name
        low = name.lower()
        for key in available:
            if key.lower() == low:
                return key
        if self.prefix:
            prefixed = ("%s_%s" % (self.prefix, name)).lower()
            for key in available:
                if key.lower() == prefixed:
                    return key
        error("Invalid field: %s." % name)

    def _available(self, items):
        keys = list(self.all_fields)
        for item in items:
            for key in item:
                if key not in keys:
                    keys.append(key)
        return keys

    def columns(self, items):
        available = self._available(items)
        if self.requested:
            return [self.resolve_field(f, available) for f in self.requested]
        return list(self.default_fields)

    def _id_of(self, item):
        candidates = ["ID", "id"]
        if self.prefix:
            candidates += ["%s_id" % self.prefix, "%s_ID" % self.prefix]
        for key in candidates:
            if key in item:
                return item[key]
        lowered = dict((k.lower(), k) for k in item)
        for key in candidates:
            if key.lower() in lowered:
                return item[lowered[key.lower()]]
        for key in self.default_fields:
            if key in item:
                return item[key]
        return ""

    def _check_format(self):
        if self.format not in FORMATS:
            error("Invalid format: %s." % self.format)

    def display_items(self, items, single=False):
        items = list(items)
        self._check_format()
        available = self._available(items)
        field = self.resolve_field(self.field, available) \
            if self.field else None
        cols = self.columns(items)
        fmt = self.format
        if fmt == "count":
            out(str(len(items)))
            return
        if fmt == "ids":
            out(" ".join(stringify(self._id_of(i)) for i in items))
            return
        if field is not None:
            values = [item.get(field) for item in items]
            if fmt == "json":
                data = values[0] if single and values else values
                out(json.dumps(data, indent=4))
            elif fmt == "yaml":
                data = values[0] if single and values else values
                out(render_yaml(data))
            else:
                for value in values:
                    out(stringify(value))
            return
        rows = [[item.get(c) for c in cols] for item in items]
        if fmt == "json":
            data = [dict((c, item.get(c)) for c in cols) for item in items]
            if single and len(data) == 1:
                data = data[0]
            out(json.dumps(data, indent=4))
        elif fmt == "yaml":
            data = [dict((c, item.get(c)) for c in cols) for item in items]
            if single and len(data) == 1:
                data = data[0]
            out(render_yaml(data))
        elif fmt == "csv":
            out(render_csv(cols, rows))
        else:
            if len(items) == 1:
                out(render_table(["Field", "Value"],
                                 [[c, items[0].get(c)] for c in cols]))
            else:
                out(render_table(cols, rows))

    def display_item(self, item):
        self.display_items([item], single=True)


# ---------------------------------------------------------------------------
# Sample data
# ---------------------------------------------------------------------------

DATA = {
    "plugin": [
        {"name": "akismet", "status": "active", "update": "none",
         "version": "5.3", "update_version": "", "auto_update": "off",
         "title": "Akismet Anti-spam: Spam Protection",
         "author": "Automattic",
         "description": "Used by millions, Akismet is quite possibly the "
                        "best way in the world to protect your blog from "
                        "spam."},
        {"name": "classic-editor", "status": "active", "update": "available",
         "version": "1.6.3", "update_version": "1.6.5", "auto_update": "on",
         "title": "Classic Editor", "author": "WordPress Contributors",
         "description": "Enables the previous \"classic\" editor."},
        {"name": "hello", "status": "inactive", "update": "none",
         "version": "1.7.2", "update_version": "", "auto_update": "off",
         "title": "Hello Dolly", "author": "Matt Mullenweg",
         "description": "This is not just a plugin, it symbolizes the hope "
                        "and enthusiasm of an entire generation."},
    ],
    "theme": [
        {"name": "twentytwentyfour", "status": "active", "update": "none",
         "version": "1.0", "title": "Twenty Twenty-Four"},
        {"name": "twentytwentythree", "status": "inactive", "update": "none",
         "version": "1.3", "title": "Twenty Twenty-Three"},
        {"name": "twentytwentytwo", "status": "inactive",
         "update": "available", "version": "1.5",
         "title": "Twenty Twenty-Two"},
    ],
    "user": [
        {"ID": 1, "user_login": "admin", "display_name": "admin",
         "user_email": "admin@example.com",
         "user_registered": "2024-01-01 00:00:00",
         "roles": ["administrator"], "user_nicename": "admin",
         "user_url": ""},
        {"ID": 2, "user_login": "editor", "display_name": "Ed Itor",
         "user_email": "editor@example.com",
         "user_registered": "2024-02-01 09:30:00",
         "roles": ["editor"], "user_nicename": "editor", "user_url": ""},
        {"ID": 3, "user_login": "author", "display_name": "Au Thor",
         "user_email": "author@example.com",
         "user_registered": "2024-03-15 12:00:00",
         "roles": ["author", "contributor"], "user_nicename": "author",
         "user_url": "https://author.example.com"},
    ],
    "post": [
        {"ID": 1, "post_title": "Hello world!", "post_name": "hello-world",
         "post_date": "2024-01-01 00:00:00", "post_status": "publish",
         "post_type": "post", "post_author": 1,
         "post_content": "Welcome to your site. This is your first post.",
         "post_category": [1]},
        {"ID": 2, "post_title": "Sample Page", "post_name": "sample-page",
         "post_date": "2024-01-01 00:00:00", "post_status": "publish",
         "post_type": "page", "post_author": 1,
         "post_content": "This is an example page.", "post_category": []},
        {"ID": 3, "post_title": "Draft, with \"quotes\"",
         "post_name": "draft-with-quotes",
         "post_date": "2024-04-02 10:20:30", "post_status": "draft",
         "post_type": "post", "post_author": 2,
         "post_content": "Work in progress.", "post_category": [1, 4]},
    ],
    "site": [
        {"blog_id": 1, "name": "Main Site", "url": "https://example.com/",
         "last_updated": "2024-05-01 00:00:00",
         "registered": "2024-01-01 00:00:00", "site_id": 1,
         "domain": "example.com", "path": "/", "public": 1, "archived": 0,
         "status": "active", "tags": ["prod", "blue"],
         "meta": {"owner": "ops"}},
        {"blog_id": 2, "name": "Blog", "url": "https://example.com/blog/",
         "last_updated": "2024-05-02 00:00:00",
         "registered": "2024-02-01 00:00:00", "site_id": 1,
         "domain": "example.com", "path": "/blog/", "public": 1,
         "archived": 0, "status": "archived",
         "tags": {"team": "blog", "tier": 2},
         "meta": ["blog", "secondary"]},
    ],
    "option": [
        {"option_name": "siteurl", "option_value": "https://example.com",
         "autoload": "yes"},
        {"option_name": "blogname", "option_value": "My Site",
         "autoload": "yes"},
        {"option_name": "active_plugins",
         "option_value": ["akismet/akismet.php",
                          "classic-editor/classic-editor.php"],
         "autoload": "yes"},
        {"option_name": "theme_mods_twentytwentyfour",
         "option_value": {"custom_css_post_id": -1}, "autoload": "no"},
        {"option_name": "_transient_doing_cron",
         "option_value": "1700000000", "autoload": "yes"},
    ],
    "config": [
        {"name": "DB_NAME", "value": "appdb", "type": "constant"},
        {"name": "DB_USER", "value": "appuser", "type": "constant"},
        {"name": "DB_HOST", "value": "localhost", "type": "constant"},
        {"name": "DB_CHARSET", "value": "utf8mb4", "type": "constant"},
        {"name": "table_prefix", "value": "wp_", "type": "variable"},
    ],
}

# entity -> (default fields, prefix)
ENTITY = {
    "plugin": (["name", "status", "update", "version"], None),
    "theme": (["name", "status", "update", "version"], None),
    "user": (["ID", "user_login", "display_name", "user_email",
              "user_registered", "roles"], "user"),
    "post": (["ID", "post_title", "post_name", "post_date", "post_status"],
             "post"),
    "site": (["blog_id", "url", "last_updated", "registered"], "blog"),
    "option": (["option_name", "option_value"], "option"),
    "config": (["name", "value", "type"], None),
}

FORMATTER_KEYS = ("format", "field", "fields")


def all_fields(entity):
    keys = []
    for item in DATA[entity]:
        for k in item:
            if k not in keys:
                keys.append(k)
    return keys


def make_formatter(entity, assoc):
    fields, prefix = ENTITY[entity]
    return Formatter(assoc, fields, prefix, all_fields(entity))


def _match_key(item, name, prefix):
    if name in item:
        return name
    low = name.lower()
    for key in item:
        if key.lower() == low or (prefix and key.lower() ==
                                  ("%s_%s" % (prefix, name)).lower()):
            return key
    for key in item:
        if key.lower() == low + "s" and isinstance(item[key], list):
            return key
    return None


def filter_items(items, assoc, prefix, skip=()):
    result = []
    for item in items:
        keep = True
        for name, value in assoc.items():
            if name in FORMATTER_KEYS or name in skip:
                continue
            key = _match_key(item, name, prefix)
            if key is None:
                continue
            if stringify(item[key]) != stringify(value) and not (
                    isinstance(item[key], list) and
                    str(value) in [stringify(v) for v in item[key]]):
                keep = False
                break
        if keep:
            result.append(item)
    return result


def list_handler(entity, skip=()):
    def handler(cmd, args, assoc, runtime):
        prefix = ENTITY[entity][1]
        items = filter_items(DATA[entity], assoc, prefix, skip)
        make_formatter(entity, assoc).display_items(items)
    return handler


def option_list(cmd, args, assoc, runtime):
    import fnmatch
    items = list(DATA["option"])
    if not assoc.get("transients"):
        items = [i for i in items
                 if not i["option_name"].startswith("_transient")]
    search = assoc.get("search")
    if isinstance(search, str):
        items = [i for i in items if fnmatch.fnmatchcase(i["option_name"],
                                                         search)]
    exclude = assoc.get("exclude")
    if isinstance(exclude, str):
        items = [i for i in items
                 if not fnmatch.fnmatchcase(i["option_name"], exclude)]
    autoload = assoc.get("autoload")
    if isinstance(autoload, str):
        want = "yes" if autoload in ("on", "yes") else "no"
        items = [i for i in items if i["autoload"] == want]
    make_formatter("option", assoc).display_items(items)


def config_list(cmd, args, assoc, runtime):
    items = list(DATA["config"])
    if args:
        strict = not _falsy(assoc.get("strict"))
        items = [i for i in items if any(
            (i["name"] == f) if strict else (f in i["name"]) for f in args)]
        if not items:
            error("No matching entries found.")
    make_formatter("config", assoc).display_items(items)


def plugin_get(cmd, args, assoc, runtime):
    for item in DATA["plugin"]:
        if item["name"] == args[0]:
            fmt = Formatter(assoc, ["name", "title", "author", "version",
                                    "description", "status"],
                            None, all_fields("plugin"))
            fmt.display_item(item)
            return
    error("The '%s' plugin could not be found." % args[0])


def user_get(cmd, args, assoc, runtime):
    key = str(args[0])
    for item in DATA["user"]:
        if key in (str(item["ID"]), item["user_login"], item["user_email"]):
            make_formatter("user", assoc).display_item(item)
            return
    error("Invalid user ID, email or login: '%s'" % key)


def post_get(cmd, args, assoc, runtime):
    for item in DATA["post"]:
        if str(item["ID"]) == str(args[0]):
            fmt = Formatter(assoc, ["ID", "post_title", "post_name",
                                    "post_date", "post_status", "post_type",
                                    "post_author", "post_content"],
                            "post", all_fields("post"))
            fmt.display_item(item)
            return
    error("Could not find the post with ID %s." % args[0])


def user_create(cmd, args, assoc, runtime):
    password = assoc.get("user_pass")
    if isinstance(password, str) and len(password) < 8:
        error("The password '%s' is too short: it must be at least 8 "
              "characters." % password, sensitive=True)
    generic_handler(cmd, args, assoc, runtime)


def confirm_handler(question):
    def handler(cmd, args, assoc, runtime):
        q = question(args, assoc) if callable(question) else question
        if not confirm(q, assoc):
            raise Exit(1)
        generic_handler(cmd, args, assoc, runtime)
    return handler


def _run_user_code(code, filename, args, assoc):
    ns = _user_namespace(filename)
    ns.update(args=list(args), assoc_args=dict(assoc))
    sys.stdout.flush()
    exec(compile(code, filename, "exec"), ns)
    sys.stdout.flush()


def eval_handler(cmd, args, assoc, runtime):
    _run_user_code(str(args[0]) if args else "", "<eval>", args[1:], assoc)


def eval_file_handler(cmd, args, assoc, runtime):
    path = str(args[0]) if args else ""
    if path == "-":
        code, filename = sys.stdin.read(), "<stdin>"
    else:
        path = os.path.abspath(os.path.expanduser(path))
        if not os.path.isfile(path):
            error("'%s' does not exist." % args[0])
        with open(path) as fh:
            code, filename = fh.read(), path
    _run_user_code(code, filename, args[1:], assoc)


def help_handler(root):
    def handler(cmd, args, assoc, runtime):
        target, rest = resolve(root, args)
        if rest:
            # Leftover tokens under a leaf command.
            if target.parent is None:
                pass
            else:
                error("'%s' is not a registered subcommand of '%s'. See "
                      "'%s help %s' for available subcommands."
                      % (rest[0], target.path, PROG, target.path))
        show_help(target)
    return handler


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

def build_tree():
    root = Command("")

    def group(parent, name, desc, alias=None):
        return parent.add(Command(name, desc=desc, alias=alias))

    def leaf(parent, name, synopsis, desc, alias=None, handler=None,
             defaults=None):
        return parent.add(Command(name, synopsis=synopsis, desc=desc,
                                  alias=alias,
                                  handler=handler or generic_handler,
                                  defaults=defaults))

    # cache
    cache = group(root, "cache", "Adds, removes, fetches, and flushes the object cache.")
    leaf(cache, "add", "<key> <value> [<group>] [<expiration>]",
         "Adds a value to the object cache.",
         defaults={"group": "default", "expiration": "0"})
    leaf(cache, "delete", "<key> [<group>]", "Removes a value from the object cache.",
         defaults={"group": "default"})
    leaf(cache, "flush", "", "Flushes the object cache.")
    leaf(cache, "get", "<key> [<group>]", "Gets a value from the object cache.",
         defaults={"group": "default"})
    leaf(cache, "set", "<key> <value> [<group>] [<expiration>]",
         "Sets a value to the object cache.",
         defaults={"group": "default", "expiration": "0"})

    # cli
    cli = group(root, "cli", "Reviews current appctl info and checks for updates.")
    leaf(cli, "alias", "[--format=<format>]", "Lists registered aliases.",
         alias="aliases", handler=cli_alias, defaults={"format": "yaml"})
    leaf(cli, "check-update", "[--patch] [--minor] [--major] [--field=<field>] [--fields=<fields>] [--format=<format>]",
         "Checks to see if there is a newer version of appctl available.",
         handler=cli_check_update, defaults={"format": "table"})
    leaf(cli, "cmd-dump", "", "Dumps the list of installed commands, as JSON.",
         handler=cli_cmd_dump(root))
    leaf(cli, "completions", "--line=<line> [--point=<point>] [--shell=<shell>]",
         "Generates tab completion strings.", handler=cli_completions(root))
    leaf(cli, "has-command", "<command_name>...",
         "Detects if a command exists.", handler=cli_has_command(root))
    leaf(cli, "info", "[--format=<format>]", "Prints various details about the environment.",
         handler=cli_info, defaults={"format": "list"})
    leaf(cli, "param-dump", "[--with-values] [--format=<format>]",
         "Dumps the list of global parameters, as JSON or in var_export format.",
         handler=cli_param_dump, defaults={"format": "json"})
    leaf(cli, "self-uninstall", "[--yes]",
         "Removes all appctl resources from the system.",
         handler=cli_self_uninstall)
    leaf(cli, "update", "[--archive=<archive-path>] [--patch] [--minor] [--major] [--stable] [--nightly] [--yes] [--insecure]",
         "Updates appctl to the latest release.", handler=cli_update)
    leaf(cli, "version", "", "Prints appctl version.", handler=cli_version)

    # config
    config = group(root, "config", "Generates and reads the configuration file.", alias="cfg")
    leaf(config, "delete", "<name> [--type=<type>]", "Deletes a specific constant or variable.",
         defaults={"type": "all"})
    leaf(config, "get", "<name> [--type=<type>] [--format=<format>]",
         "Gets the value of a specific constant or variable.",
         defaults={"type": "all", "format": "var_export"})
    leaf(config, "has", "<name> [--type=<type>]", "Checks whether a constant or variable exists.",
         defaults={"type": "all"})
    leaf(config, "list", "[<filter>...] [--fields=<fields>] [--format=<format>] [--strict]",
         "Lists variables, constants, and file includes.", handler=config_list,
         defaults={"format": "table"})
    leaf(config, "set", "<name> <value> [--add] [--raw] [--anchor=<anchor>] [--type=<type>]",
         "Sets the value of a specific constant or variable.",
         defaults={"type": "all"})

    # db
    db = group(root, "db", "Performs basic database operations.")
    leaf(db, "check", "", "Checks the current status of the database.")
    leaf(db, "create", "", "Creates a new database.")
    leaf(db, "drop", "[--yes]", "Deletes the existing database.",
         handler=confirm_handler("Are you sure you want to drop the database?"))
    leaf(db, "export", "[<file>] [--tables=<tables>] [--porcelain]", "Exports the database to a file.")
    leaf(db, "import", "[<file>] [--skip-optimization]", "Imports a database from a file.")
    leaf(db, "query", "[<sql>]", "Executes a SQL query against the database.")
    leaf(db, "reset", "[--yes]", "Removes all tables from the database.",
         handler=confirm_handler("Are you sure you want to reset the database?"))

    # eval
    leaf(root, "eval", "<code> [--skip-app]", "Executes arbitrary code.",
         handler=eval_handler)
    leaf(root, "eval-file", "<file> [<arg>...] [--skip-app] [--use-include]",
         "Loads and executes a file.", handler=eval_file_handler)

    # help
    leaf(root, "help", "[<command>...]", "Gets help on appctl, or on a specific command.",
         handler=help_handler(root))

    # option
    option = group(root, "option", "Retrieves and sets site options.")
    leaf(option, "add", "<key> [<value>] [--format=<format>] [--autoload=<autoload>]",
         "Adds a new option value.", defaults={"format": "plaintext"})
    leaf(option, "delete", "<key>...", "Deletes an option.")
    leaf(option, "get", "<key> [--format=<format>]", "Gets the value for an option.",
         defaults={"format": "var_export"})
    leaf(option, "list", "[--search=<pattern>] [--exclude=<pattern>] [--autoload=<value>] "
         "[--transients] [--unserialize] [--field=<field>] [--fields=<fields>] [--format=<format>]",
         "Lists options and their values.", handler=option_list,
         defaults={"format": "table"})
    leaf(option, "update", "<key> [<value>] [--autoload=<autoload>] [--format=<format>]",
         "Updates an option value.", defaults={"format": "plaintext"})

    # plugin
    plugin = group(root, "plugin", "Manages plugins, including installs, activations, and updates.")
    leaf(plugin, "activate", "[<plugin>...] [--all] [--exclude=<name>] [--network]",
         "Activates one or more plugins.")
    leaf(plugin, "deactivate", "[<plugin>...] [--uninstall] [--all] [--exclude=<name>] [--network]",
         "Deactivates one or more plugins.")
    leaf(plugin, "delete", "[<plugin>...] [--all] [--exclude=<name>]",
         "Deletes plugin files without deactivating or uninstalling.")
    leaf(plugin, "get", "<plugin> [--field=<field>] [--fields=<fields>] [--format=<format>]",
         "Gets details about an installed plugin.", handler=plugin_get,
         defaults={"format": "table"})
    leaf(plugin, "install", "<plugin|zip|url>... [--version=<version>] [--force] [--activate] "
         "[--activate-network] [--insecure]",
         "Installs one or more plugins.")
    leaf(plugin, "is-installed", "<plugin>", "Checks if a given plugin is installed.")
    leaf(plugin, "list", "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>] [--status=<status>]",
         "Gets a list of plugins.", handler=list_handler("plugin"),
         defaults={"format": "table"})
    leaf(plugin, "status", "[<plugin>]", "Reveals the status of one or all plugins.")
    leaf(plugin, "uninstall", "[<plugin>...] [--deactivate] [--skip-delete] [--all] [--exclude=<name>]",
         "Uninstalls one or more plugins.")
    leaf(plugin, "update", "[<plugin>...] [--all] [--exclude=<name>] [--minor] [--patch] "
         "[--format=<format>] [--version=<version>] [--dry-run] [--insecure]",
         "Updates one or more plugins.", defaults={"format": "table"})

    # post
    post = group(root, "post", "Manages posts, content, and meta.")
    leaf(post, "create", "[<file>] [--post_title=<post_title>] [--post_content=<post_content>] "
         "[--post_status=<post_status>] [--post_type=<post_type>] [--porcelain]",
         "Creates a new post.", defaults={"post_status": "draft", "post_type": "post"})
    leaf(post, "delete", "<id>... [--force] [--defer-term-counting]", "Deletes an existing post.")
    leaf(post, "get", "<id> [--field=<field>] [--fields=<fields>] [--format=<format>]",
         "Gets details about a post.", handler=post_get,
         defaults={"format": "table"})
    leaf(post, "list", "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>]",
         "Gets a list of posts.", handler=list_handler("post"),
         defaults={"format": "table"})
    leaf(post, "update", "<id>... [<file>] --<field>=<value> [--defer-term-counting]",
         "Updates one or more existing posts.")

    # site
    site = group(root, "site", "Creates, deletes, empties, moderates, and lists one or more sites.")
    leaf(site, "activate", "<id>...", "Activates one or more sites.")
    leaf(site, "create", "<site-name> --type=<type> [--slug=<slug>] [--title=<title>] [--email=<email>] "
         "[--network_id=<network-id>] [--private] [--porcelain]",
         "Creates a site in a multisite installation.",
         handler=site_create, defaults={"network_id": "1"})
    leaf(site, "config", "[--services]",
         "Shows the merged compose configuration of the project.",
         handler=site_config)
    leaf(site, "deactivate", "<id>...", "Deactivates one or more sites.")
    leaf(site, "delete", "[<site-id>] [--slug=<slug>] [--yes] [--keep-tables]",
         "Deletes a site in a multisite installation.",
         handler=site_delete)
    leaf(site, "empty", "[--uploads] [--yes]",
         "Empties a site of its content (posts, comments, terms, and meta).",
         handler=confirm_handler("Are you sure you want to empty the site?"))
    leaf(site, "down", "[<site-name>]",
         "Removes the containers, networks and volumes of a site.",
         handler=site_down)
    leaf(site, "disable", "[<site-name>]",
         "Removes the containers, networks and volumes of a site.",
         handler=site_down)
    leaf(site, "enable", "[<site-name>] [--services=<services>]",
         "Brings up the services of a site.", handler=site_up)
    leaf(site, "exec", "[<site-name>] [<command>...] [--service=<service>] "
         "[--user=<user>] [--shell=<shell>] [--shell-wrapper] "
         "[--command=<command>]",
         "Executes a command inside a service container of a site.",
         handler=site_exec)
    leaf(site, "list", "[--network=<id>] [--<field>=<value>] [--site__in=<value>] [--field=<field>] "
         "[--fields=<fields>] [--format=<format>]",
         "Lists all sites in a multisite installation.", alias="ls",
         handler=list_handler("site", skip=("network", "site__in")),
         defaults={"format": "table"})

    leaf(site, "restart", "[<site-name>] [--services=<services>] "
         "[--container=<container>]",
         "Restarts the containers of a site.",
         handler=_lifecycle(restart_container, "restart", "restarted"))
    leaf(site, "shell", "[<site-name>] [<command>...] [--service=<service>] "
         "[--user=<user>] [--shell=<shell>] [--shell-wrapper] "
         "[--command=<command>]",
         "Executes a command inside a service container of a site.",
         handler=site_exec)
    leaf(site, "start", "[<site-name>] [--services=<services>] "
         "[--container=<container>]",
         "Starts the containers of a site.", handler=site_start)
    leaf(site, "stop", "[<site-name>] [--services=<services>] "
         "[--container=<container>]",
         "Stops the containers of a site.",
         handler=_lifecycle(stop_container, "stop", "stopped"))
    leaf(site, "up", "[<site-name>] [--services=<services>]",
         "Brings up the services of a site.", handler=site_up)

    # theme
    theme = group(root, "theme", "Manages themes, including installs, activations, and updates.")
    leaf(theme, "activate", "<theme>", "Activates a theme.")
    leaf(theme, "delete", "[<theme>...] [--all] [--force]", "Deletes one or more themes.")
    leaf(theme, "install", "<theme|zip|url>... [--version=<version>] [--force] [--activate] [--insecure]",
         "Installs one or more themes.")
    leaf(theme, "list", "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>]",
         "Gets a list of themes.", handler=list_handler("theme"),
         defaults={"format": "table"})
    leaf(theme, "status", "[<theme>]", "Reveals the status of one or all themes.")
    leaf(theme, "update", "[<theme>...] [--all] [--exclude=<theme-names>] [--minor] [--patch] "
         "[--format=<format>] [--version=<version>] [--dry-run] [--insecure]",
         "Updates one or more themes.", defaults={"format": "table"})

    # user
    user = group(root, "user", "Manages users, along with their roles, capabilities, and meta.")
    leaf(user, "create", "<user-login> <user-email> [--role=<role>] [--user_pass=<password>] "
         "[--display_name=<name>] [--send-email] [--porcelain]",
         "Creates a new user.", handler=user_create,
         defaults={"role": "subscriber"})
    leaf(user, "delete", "<user>... [--network] [--reassign=<user-id>] [--yes]",
         "Deletes one or more users.",
         handler=confirm_handler("Are you sure you want to delete the user(s)?"))
    leaf(user, "get", "<user> [--field=<field>] [--fields=<fields>] [--format=<format>]",
         "Gets details about a user.", handler=user_get,
         defaults={"format": "table"})
    leaf(user, "list", "[--role=<role>] [--<field>=<value>] [--network] [--field=<field>] "
         "[--fields=<fields>] [--format=<format>]",
         "Lists users.", handler=list_handler("user", skip=("network",)),
         defaults={"format": "table"})
    leaf(user, "update", "<user>... [--user_pass=<password>] [--user_nicename=<nice_name>] "
         "[--user_url=<url>] [--user_email=<email>] [--display_name=<display_name>] "
         "[--role=<role>] --<field>=<value> [--skip-email]",
         "Updates an existing user.")

    return root


# ---------------------------------------------------------------------------
# YAML
# ---------------------------------------------------------------------------

def _scalar(text):
    text = text.strip()
    if not text or text == "~" or text.lower() == "null":
        return None
    if text[0] in "\"'" and text[-1] == text[0] and len(text) > 1:
        inner = text[1:-1]
        if text[0] == '"':
            try:
                return json.loads(text)
            except ValueError:
                return inner
        return inner.replace("''", "'")
    if text[0] == "[" and text[-1] == "]":
        return [_scalar(p) for p in _split_flow(text[1:-1])]
    if text[0] == "{" and text[-1] == "}":
        result = {}
        for p in _split_flow(text[1:-1]):
            k, _, v = p.partition(":")
            result[_scalar(k)] = _scalar(v)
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


def _split_flow(text):
    parts, depth, cur, quote = [], 0, "", None
    for ch in text:
        if quote:
            cur += ch
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
            continue
        cur += ch
    if cur.strip():
        parts.append(cur)
    return [p.strip() for p in parts]


def _strip_comment(line):
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def _split_key(text):
    """Split 'key: value' respecting quotes; return (key, rest) or None."""
    quote = None
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'" and i == 0:
            quote = ch
        elif ch == ":" and (i + 1 == len(text) or text[i + 1] in " \t"):
            return _scalar(text[:i]), text[i + 1:].strip()
    return None


def simple_yaml_load(text):
    lines = []
    for raw in text.splitlines():
        line = _strip_comment(raw).rstrip()
        if not line.strip() or line.strip() in ("---", "..."):
            continue
        indent = len(line) - len(line.lstrip(" "))
        lines.append((indent, line.strip()))

    def parse_block(i, indent):
        if i >= len(lines):
            return None, i
        if lines[i][1].startswith("- ") or lines[i][1] == "-":
            result = []
            while i < len(lines) and lines[i][0] == indent and \
                    (lines[i][1].startswith("- ") or lines[i][1] == "-"):
                item = lines[i][1][1:].strip()
                i += 1
                if not item:
                    if i < len(lines) and lines[i][0] > indent:
                        val, i = parse_block(i, lines[i][0])
                    else:
                        val = None
                    result.append(val)
                elif _split_key(item) is not None:
                    sub_indent = indent + 2
                    lines.insert(i, (sub_indent, item))
                    val, i = parse_block(i, sub_indent)
                    result.append(val)
                else:
                    result.append(_scalar(item))
            return result, i
        result = {}
        while i < len(lines) and lines[i][0] == indent:
            kv = _split_key(lines[i][1])
            if kv is None:
                raise ValueError("invalid line: %s" % lines[i][1])
            key, rest = kv
            i += 1
            if rest:
                result[key] = _scalar(rest)
            elif i < len(lines) and (lines[i][0] > indent or (
                    lines[i][0] == indent and lines[i][1].startswith("-"))):
                result[key], i = parse_block(i, lines[i][0])
            else:
                result[key] = None
        return result, i

    if not lines:
        return None
    data, i = parse_block(0, lines[0][0])
    if i < len(lines):
        raise ValueError("unexpected indentation: %s" % lines[i][1])
    return data


def yaml_load(text):
    try:
        import yaml
    except ImportError:  # pragma: no cover - fallback
        return simple_yaml_load(text)
    return yaml.safe_load(text)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

ALIAS_RE = re.compile(r"^@[A-Za-z0-9_.\-]+$")
CONTEXT = {}


def get_root_dir():
    root = os.environ.get("APPCTL_ROOT_DIR")
    if root:
        return root.rstrip("/") or "/"
    return os.path.join(os.path.expanduser("~"), ".appctl")


def get_packages_dir():
    packages = os.environ.get("APPCTL_PACKAGES_DIR")
    if packages:
        return packages.rstrip("/") or "/"
    return os.path.join(get_root_dir(), "packages")


def get_global_config_path():
    path = os.environ.get("APPCTL_CONFIG_PATH")
    if path:
        return os.path.expanduser(path)
    return os.path.join(get_root_dir(), "config", "config.yml")


def find_project_config():
    try:
        cur = os.getcwd()
    except OSError:
        return None
    while True:
        for name in ("appctl.local.yml", "appctl.yml"):
            candidate = os.path.join(cur, name)
            if os.path.isfile(candidate):
                return candidate
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def read_yaml_file(path):
    try:
        with open(path) as fh:
            text = fh.read()
    except (IOError, OSError) as exc:
        error("Unable to read config file '%s': %s"
              % (path, getattr(exc, "strerror", None) or exc))
    try:
        data = yaml_load(text)
    except Exception as exc:  # noqa
        error("Unable to parse config file '%s': %s" % (path, exc))
    if data is None:
        return {}
    if not isinstance(data, dict):
        error("Invalid config file '%s': expected a mapping." % path)
    return data


def merge_values(base, override, merge):
    if merge and isinstance(base, list) and isinstance(override, list):
        return base + override
    if merge and isinstance(base, dict) and isinstance(override, dict):
        return merge_dicts(base, override, True)
    return override


def merge_dicts(base, override, merge):
    result = dict(base)
    for key, value in override.items():
        if key in result:
            result[key] = merge_values(result[key], value, merge)
        else:
            result[key] = value
    return result


def absolutize_alias_paths(data, base_dir):
    for key, value in list(data.items()):
        if isinstance(key, str) and ALIAS_RE.match(key) and \
                isinstance(value, dict) and "path" in value and \
                "ssh" not in value and isinstance(value["path"], str):
            value = dict(value)
            p = os.path.expanduser(value["path"])
            value["path"] = os.path.normpath(os.path.join(base_dir, p))
            data[key] = value
    return data


def load_config_file(path, seen=None):
    """Load a config file resolving inheritance. Returns (data, merge)."""
    path = os.path.abspath(path)
    seen = set(seen or ())
    if path in seen:
        error("Circular inheritance detected in config file '%s'." % path)
    seen.add(path)
    data = dict(read_yaml_file(path))
    meta = data.pop("_", None)
    if not isinstance(meta, dict):
        meta = {}
    merge = bool(meta.get("merge"))
    base_dir = os.path.dirname(path)
    absolutize_alias_paths(data, base_dir)
    if "require" in data and data["require"]:
        reqs = data["require"] if isinstance(data["require"], list) \
            else [data["require"]]
        data["require"] = [os.path.normpath(os.path.join(
            base_dir, os.path.expanduser(str(r)))) for r in reqs if r]
    inherit = meta.get("inherit")
    if inherit:
        inherit_path = os.path.join(base_dir, os.path.expanduser(str(inherit)))
        if not os.path.isfile(inherit_path):
            error("Unable to read config file '%s' inherited from '%s'."
                  % (inherit_path, path))
        base, _ = load_config_file(inherit_path, seen)
        data = merge_dicts(base, data, merge)
    return data, merge


def ensure_global_config(path):
    """Auto-create locale / installer_version in the global config file."""
    explicit = bool(os.environ.get("APPCTL_CONFIG_PATH") or
                    os.environ.get("APPCTL_ROOT_DIR"))
    existing = {}
    content = ""
    if os.path.exists(path):
        if os.path.isdir(path):
            if explicit:
                error("Unable to write config file '%s': it is a directory."
                      % path)
            return
        try:
            with open(path) as fh:
                content = fh.read()
            existing = yaml_load(content) or {}
        except Exception:  # noqa
            # Leave unparseable files untouched; loading reports the error.
            return
        if not isinstance(existing, dict):
            existing = {}
    defaults = [("locale", "en_US"), ("installer_version", "stable")]
    missing = [(k, v) for k, v in defaults if k not in existing]
    if not missing:
        return
    addition = "".join("%s: %s\n" % (k, v) for k, v in missing)
    if content and not content.endswith("\n"):
        addition = "\n" + addition
    new_content = content + addition
    try:
        check = yaml_load(new_content)
        valid = isinstance(check, dict) and \
            all(k in check for k, _ in defaults)
    except Exception:  # noqa
        valid = False
    if not valid:
        # Appending would produce invalid YAML (e.g. flow-style "{}"):
        # rewrite the whole file from the parsed content instead.
        data = dict(existing)
        for k, v in missing:
            data[k] = v
        try:
            import yaml
            new_content = yaml.safe_dump(data, default_flow_style=False,
                                         sort_keys=False)
        except ImportError:  # pragma: no cover
            new_content = json.dumps(data, indent=2) + "\n"
    try:
        directory = os.path.dirname(path)
        if directory and not os.path.isdir(directory):
            os.makedirs(directory)
        with open(path, "w") as fh:
            fh.write(new_content)
    except (IOError, OSError) as exc:
        if explicit:
            error("Unable to write config file '%s': %s"
                  % (path, getattr(exc, "strerror", None) or exc))


def load_environment():
    global_path = get_global_config_path()
    ensure_global_config(global_path)
    global_data, project_data = {}, {}
    if os.path.isfile(global_path):
        global_data, _ = load_config_file(global_path)
    else:
        global_path = None
    project_path = find_project_config()
    project_merge = False
    if project_path:
        project_data, project_merge = load_config_file(project_path)
    combined = merge_dicts(global_data, project_data, project_merge)

    config = {}
    for name, spec in CONFIG_SPEC.items():
        default = spec["default"]
        config[name] = list(default) if isinstance(default, list) else default
    for key, value in combined.items():
        spec = CONFIG_SPEC.get(key)
        if spec is None or not spec["file"]:
            continue
        if spec["deprecated"]:
            config[spec["deprecated"]] = value
        if spec["multiple"] and not isinstance(value, list):
            value = [value]
        config[key] = value
    if not isinstance(config.get("disabled_commands"), list):
        dc = config.get("disabled_commands")
        config["disabled_commands"] = [dc] if dc else []

    aliases = {}
    for key, value in combined.items():
        if isinstance(key, str) and ALIAS_RE.match(key):
            aliases[key] = value
    runtime_alias = os.environ.get("APPCTL_RUNTIME_ALIAS")
    if runtime_alias:
        try:
            extra = json.loads(runtime_alias)
        except ValueError:
            error("APPCTL_RUNTIME_ALIAS must be a valid JSON object.")
        if not isinstance(extra, dict):
            error("APPCTL_RUNTIME_ALIAS must be a valid JSON object.")
        extra = dict((k, v) for k, v in extra.items()
                     if isinstance(k, str) and ALIAS_RE.match(k))
        absolutize_alias_paths(extra, os.getcwd())
        aliases.update(extra)
    if aliases and "@all" not in aliases:
        aliases["@all"] = sorted(
            (k for k, v in aliases.items() if not isinstance(v, list)),
            key=lambda k: (k.lower(), k))

    CONTEXT.update(global_path=global_path, project_path=project_path,
                   config=config, aliases=aliases)
    return CONTEXT


# ---------------------------------------------------------------------------
# Alias execution
# ---------------------------------------------------------------------------

def parse_ssh(target):
    m = re.match(r"^(?:(?P<scheme>[a-z][a-z0-9+.\-]*):(?://)?)?"
                 r"(?:(?P<user>[^@:/]+)@)?(?P<host>\[[^\]]+\]|[^:/~]+)"
                 r"(?::(?P<port>\d*))?(?P<path>[/~].*)?$", target)
    if not m:
        return {"scheme": "ssh", "user": None, "host": target,
                "port": None, "path": None}
    bits = m.groupdict()
    bits["scheme"] = bits["scheme"] or "ssh"
    return bits


def run_remote(alias_def, argv):
    import shlex
    import subprocess
    bits = parse_ssh(str(alias_def["ssh"]))
    extra = []
    path = alias_def.get("path") or bits.get("path")
    if path:
        extra.append("--path=%s" % path)
    for key in ("url", "user", "http"):
        if alias_def.get(key):
            extra.append("--%s=%s" % (key, alias_def[key]))
    pre = os.environ.get("APPCTL_SSH_PRE_CMD", "")
    pre = pre.strip().rstrip(";").rstrip()
    pre = (pre + " && ") if pre else ""
    remote_cmd = pre + PROG + "".join(" " + shlex.quote(a)
                                      for a in extra + list(argv))
    scheme = bits["scheme"]
    if scheme in ("docker", "docker-compose", "docker-compose-run"):
        if scheme == "docker":
            cmd = ["docker", "exec", "-i"]
        elif scheme == "docker-compose":
            cmd = ["docker-compose", "exec", "-T"]
        else:
            cmd = ["docker-compose", "run", "-T", "--rm"]
        if bits.get("user"):
            cmd += ["--user", bits["user"]]
        cmd += [bits["host"], "sh", "-c", remote_cmd]
    else:
        cmd = ["ssh", "-q", "-T"]
        if bits.get("port"):
            cmd += ["-p", bits["port"]]
        if alias_def.get("proxyjump"):
            cmd += ["-J", str(alias_def["proxyjump"])]
        if alias_def.get("key"):
            cmd += ["-i", str(alias_def["key"])]
        host = bits["host"]
        if bits.get("user"):
            host = bits["user"] + "@" + host
        cmd += [host, remote_cmd]
    import shutil
    if shutil.which(cmd[0]) is None:
        sys.stderr.write("Error: Cannot connect over SSH using provided "
                         "configuration.\n")
        return 255
    sys.stdout.flush()
    sys.stderr.flush()
    debug("Running SSH command: %s" % _command_string(cmd), group="bootstrap")
    result = run_process(cmd, stdin=False, passthrough=True)
    code = result.return_code
    if code == -1:
        # Exit status unknown (warning already emitted); non-halting.
        return 0
    if code == 255:
        sys.stderr.write("Error: Cannot connect over SSH using provided "
                         "configuration.\n")
    return code if code >= 0 else 128 - code


def execute_alias_target(alias_def, argv):
    if not isinstance(alias_def, dict):
        alias_def = {}
    if alias_def.get("ssh"):
        return run_remote(alias_def, argv)
    params = dict((k, v) for k, v in alias_def.items()
                  if k in CONFIG_SPEC and CONFIG_SPEC[k]["runtime"])
    try:
        return run_command(argv, params)
    except Exit as exc:
        return exc.code


def run_alias(name, argv):
    aliases = CONTEXT["aliases"]
    if name == "@all" and not aliases:
        error("Cannot use '@all' when no aliases are registered.")
    if name not in aliases:
        msg = "Alias '%s' not found." % name
        suggestion = get_suggestion(name, list(aliases), use_synonyms=False)
        if suggestion:
            msg += "\nDid you mean '%s'?" % suggestion
        error(msg)
    value = aliases[name]
    if not isinstance(value, list):
        return execute_alias_target(value, argv)

    invalid = []
    for member in value:
        if not isinstance(member, str) or not ALIAS_RE.match(member) or \
                member not in aliases or member == name:
            if str(member) not in invalid:
                invalid.append(str(member))
    if invalid:
        error("Group '%s' contains one or more invalid aliases: %s."
              % (name, ", ".join(invalid)))

    members = []

    def expand(group, stack):
        for member in group:
            target = aliases[member]
            if isinstance(target, list):
                if member not in stack:
                    expand(target, stack + [member])
            elif member not in members:
                members.append(member)

    expand(value, [name])
    final = 0
    for member in members:
        out(member)
        sys.stdout.flush()
        code = execute_alias_target(aliases[member], argv)
        if code:
            final = code
    return final


# ---------------------------------------------------------------------------
# External process execution
# ---------------------------------------------------------------------------

OBFUSCATED = "******"


class ProcessRun(object):
    """Structured result of an external command execution."""

    def __init__(self, stdout, stderr, return_code, command, cwd, env,
                 run_time):
        self.stdout = stdout
        self.stderr = stderr
        self.return_code = return_code
        self.command = command
        self.cwd = cwd
        self.env = env
        self.run_time = run_time

    def __getitem__(self, key):
        return getattr(self, key)

    def __repr__(self):
        return ("ProcessRun(return_code=%r, run_time=%.3f, stdout=%r, "
                "stderr=%r)" % (self.return_code, self.run_time,
                                self.stdout, self.stderr))


def _command_string(command):
    if isinstance(command, (list, tuple)):
        import shlex
        return " ".join(shlex.quote(str(c)) for c in command)
    return str(command)


def obfuscate(text, obfuscate_list=None):
    text = str(text)
    for item in sorted((str(s) for s in (obfuscate_list or []) if s),
                       key=len, reverse=True):
        text = text.replace(item, OBFUSCATED)
    return text


def _sigchld_ignored():
    import signal
    sigchld = getattr(signal, "SIGCHLD", None)
    if sigchld is None:
        return False
    try:
        return signal.getsignal(sigchld) == signal.SIG_IGN
    except (ValueError, OSError):
        return False


def _popen_class():
    import subprocess

    class _Popen(subprocess.Popen):
        """Popen that records when the child's exit status was lost
        (waitpid failing with ECHILD because children are auto-reaped)."""
        status_lost = False

        def _try_wait(self, wait_flags):
            try:
                return os.waitpid(self.pid, wait_flags)
            except ChildProcessError:
                self.status_lost = True
                return (self.pid, 0)
    return _Popen


_REAP_PROBE = {}


def _children_auto_reaped():
    """Whether child exit statuses are lost in this process (SIGCHLD set to
    SIG_IGN, or SA_NOCLDWAIT semantics inherited from a parent)."""
    if _sigchld_ignored():
        return True
    if os.name != "posix":
        return False
    if "result" not in _REAP_PROBE:
        import subprocess
        lost = False
        try:
            probe = (["/bin/sh", "-c", "exit 3"] if os.path.exists("/bin/sh")
                     else [sys.executable, "-c", "import sys; sys.exit(3)"])
            proc = _popen_class()(probe,
                                  stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
            proc.wait()
            lost = proc.status_lost or proc.returncode != 3
        except OSError:
            lost = False
        _REAP_PROBE["result"] = lost
    return _REAP_PROBE["result"]


def _signal_warning():
    warning("The process exited with code -1. This usually indicates a "
            "signal handling configuration problem (e.g. SIGCHLD being "
            "ignored); the actual exit status could not be determined.")


def run_process(command, cwd=None, env=None, obfuscate_list=None,
                stdin=None, passthrough=False):
    """Run a command and return a ProcessRun with outputs and runtime.

    stdin: None -> no input, False -> inherit the parent's stdin,
    str/bytes -> data fed to the process.
    passthrough: echo captured stdout/stderr to our own streams.
    """
    import subprocess
    shown = obfuscate(_command_string(command), obfuscate_list)
    debug("Running command: %s" % shown, group="exec")
    start = _time.time()
    try:
        popen_kw = dict(cwd=cwd, env=env,
                        stdin=None if stdin is False else
                        subprocess.PIPE if stdin is not None
                        else subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE)
        if isinstance(command, (list, tuple)) and command \
                and os.sep not in str(command[0]):
            # Resolve the first match on PATH (as a shell would) so that an
            # earlier script lacking a shebang isn't skipped.
            import shutil
            found = shutil.which(str(command[0]), path=(env or os.environ)
                                 .get("PATH"))
            if found:
                command = [found] + list(command[1:])
        try:
            proc = _popen_class()(command, shell=isinstance(command, str),
                                  **popen_kw)
        except OSError as exc:
            import errno
            if isinstance(command, str) or exc.errno != errno.ENOEXEC \
                    or not os.path.exists("/bin/sh"):
                raise
            # Like a POSIX shell, run executables lacking a shebang
            # through /bin/sh.
            proc = _popen_class()(_command_string(command), shell=True,
                                  **popen_kw)
        data = stdin.encode() if isinstance(stdin, str) else stdin
        if data is False:
            data = None
        raw_out, raw_err = proc.communicate(data)
        code = proc.returncode
        if proc.status_lost or _sigchld_ignored():
            # Children are auto-reaped: the real exit status is lost (Python
            # silently reports 0). Report it as unknown (-1).
            code = -1
    except OSError as exc:
        raw_out, raw_err, code = b"", str(exc).encode(), 127
        if _children_auto_reaped():
            code = -1
    run_time = _time.time() - start
    stdout = raw_out.decode("utf-8", "replace")
    stderr = raw_err.decode("utf-8", "replace")
    if passthrough:
        _flush()
        sys.stdout.write(stdout)
        sys.stdout.flush()
        sys.stderr.write(stderr)
        sys.stderr.flush()
    if stdout:
        debug("STDOUT: %s" % obfuscate(stdout.rstrip("\n"), obfuscate_list),
              group="exec")
    if stderr:
        debug("STDERR: %s" % obfuscate(stderr.rstrip("\n"), obfuscate_list),
              group="exec")
    debug("Return code: %d" % code, group="exec")
    if code == -1:
        _signal_warning()
    return ProcessRun(stdout, stderr, code, command, cwd, env, run_time)


def run_process_success(command, cwd=None, env=None, obfuscate_list=None):
    """Run a command and only report whether it succeeded."""
    return run_process(command, cwd=cwd, env=env,
                       obfuscate_list=obfuscate_list).return_code == 0


def _runtime_flags(runtime):
    flags = []
    for key in sorted(GLOBAL_PARAMS):
        if key not in (runtime or {}):
            continue
        spec = CONFIG_SPEC[key]
        if spec["deprecated"]:
            continue
        value = runtime[key]
        default = spec["default"]
        if value == default or value is None:
            continue
        values = value if isinstance(value, list) else [value]
        for v in values:
            if v is True:
                flags.append("--%s" % key)
            elif v is False:
                flags.append("--no-%s" % key)
            else:
                flags.append("--%s=%s" % (key, v))
    return flags


def run_appctl(command, runtime=None, return_mode="stdout", parse=None,
               exit_on_error=True, obfuscate_list=None):
    """Re-dispatch an appctl command as a child process.

    return_mode: 'stdout', 'stderr', 'return_code' or 'all'.
    parse: 'json' to decode stdout as JSON.
    """
    import shlex
    args = shlex.split(command) if isinstance(command, str) \
        else list(command)
    if runtime is None:
        runtime = RUNTIME
    argv = [sys.executable, os.path.abspath(__file__)] + \
        _runtime_flags(runtime) + args
    env = dict(os.environ)
    if CONTEXT.get("global_path"):
        env["APPCTL_CONFIG_PATH"] = CONTEXT["global_path"]
    result = run_process(argv, env=env, obfuscate_list=obfuscate_list)
    if exit_on_error and result.return_code:
        if result.stderr:
            sys.stderr.write(result.stderr)
        raise Exit(result.return_code)
    if return_mode == "all":
        return result
    if return_mode == "return_code":
        return result.return_code
    value = result.stderr if return_mode == "stderr" else result.stdout
    if parse == "json":
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value.rstrip("\n") if return_mode == "stdout" else value


# ---------------------------------------------------------------------------
# File cache
# ---------------------------------------------------------------------------

CACHE_TTL = 15552000            # 180 days
CACHE_MAX_SIZE = 314572800      # 300 MiB


def _env_int(name, default):
    try:
        value = int(os.environ.get(name, ""))
        return value if value >= 0 else default
    except ValueError:
        return default


def get_cache_dir():
    path = os.environ.get("APPCTL_CACHE_DIR")
    if path:
        return os.path.expanduser(path)
    return os.path.join(get_root_dir(), ".cache") + os.sep


class FileCache(object):
    def __init__(self, root, ttl=CACHE_TTL, max_size=CACHE_MAX_SIZE):
        self.root = root.rstrip("/\\") or "/"
        self.ttl = int(ttl)
        self.max_size = int(max_size)
        self.enabled = self._ensure_dir(self.root)

    @staticmethod
    def _ensure_dir(path):
        if os.path.isdir(path):
            return os.access(path, os.W_OK)
        try:
            os.makedirs(path)
        except OSError as exc:
            warning("Failed to create directory '%s': %s."
                    % (path, getattr(exc, "strerror", None) or exc))
            return False
        return True

    # -- keys --------------------------------------------------------------
    @staticmethod
    def sanitize_key(key):
        import hashlib
        key = str(key)
        parts = []
        for seg in re.split(r"[/\\]+", key):
            clean = re.sub(r"[^A-Za-z0-9._-]+", "-", seg).strip("-")
            clean = clean.lstrip(".")
            if not clean:
                continue
            if clean != seg:
                digest = hashlib.sha1(seg.encode("utf-8")).hexdigest()[:8]
                clean = "%s-%s" % (clean[:200], digest)
            parts.append(clean[:240])
        if not parts:
            parts = ["_" + hashlib.sha1(key.encode("utf-8")).hexdigest()]
        return "/".join(parts)

    def filename(self, key):
        return os.path.join(self.root, *self.sanitize_key(key).split("/"))

    # -- reading ------------------------------------------------------------
    def has(self, key, ttl=None):
        if not self.enabled:
            return False
        path = self.filename(key)
        if not os.path.isfile(path):
            return False
        ttl = self.ttl if ttl is None else int(ttl)
        if ttl > 0 and os.path.getmtime(path) + ttl < _time.time():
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
        except (IOError, OSError):
            return False
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return data

    get = read

    # -- writing ------------------------------------------------------------
    def write(self, key, contents):
        if not self.enabled:
            return False
        path = self.filename(key)
        if not self._ensure_dir(os.path.dirname(path)):
            return False
        if isinstance(contents, str):
            contents = contents.encode("utf-8")
        try:
            with open(path, "wb") as fh:
                fh.write(contents)
            now = _time.time()
            os.utime(path, (now, now))
        except (IOError, OSError):
            return False
        return path

    set = write

    def import_file(self, key, source):
        try:
            with open(source, "rb") as fh:
                return self.write(key, fh.read())
        except (IOError, OSError):
            return False

    def export(self, key, target, ttl=None):
        path = self.has(key, ttl)
        if not path:
            return False
        import shutil
        try:
            shutil.copyfile(path, target)
        except (IOError, OSError):
            return False
        return True

    def remove(self, key):
        path = self.filename(key)
        if self.enabled and os.path.isfile(path):
            try:
                os.remove(path)
                return True
            except OSError:
                return False
        return False

    # -- maintenance ----------------------------------------------------------
    def _entries(self):
        entries = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames.sort()
            for name in sorted(filenames):
                path = os.path.join(dirpath, name)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                entries.append((st.st_mtime, path, st.st_size))
        return entries

    def clean(self):
        """Remove expired entries, then evict LRU entries above max size."""
        if not self.enabled:
            return 0
        removed = 0
        now = _time.time()
        survivors = []
        for mtime, path, size in self._entries():
            if self.ttl > 0 and mtime + self.ttl < now:
                try:
                    os.remove(path)
                    removed += 1
                except OSError:
                    survivors.append((mtime, path, size))
            else:
                survivors.append((mtime, path, size))
        total = sum(s for _, _, s in survivors)
        if total > self.max_size:
            # Oldest (least recently written) first; ties by path.
            for mtime, path, size in sorted(survivors):
                if total <= self.max_size:
                    break
                try:
                    os.remove(path)
                    removed += 1
                    total -= size
                except OSError:
                    pass
        return removed

    def clear(self):
        if not self.enabled:
            return False
        for _, path, _ in self._entries():
            try:
                os.remove(path)
            except OSError:
                pass
        return True


_CACHE = {}


def get_cache():
    if "cache" not in _CACHE:
        _CACHE["cache"] = FileCache(
            get_cache_dir(),
            ttl=_env_int("APPCTL_CACHE_EXPIRY", CACHE_TTL),
            max_size=_env_int("APPCTL_CACHE_MAX_SIZE", CACHE_MAX_SIZE))
    return _CACHE["cache"]


# ---------------------------------------------------------------------------
# Archive extraction
# ---------------------------------------------------------------------------

def _archive_type(path):
    lower = path.lower()
    if lower.endswith(".zip"):
        return "zip"
    if lower.endswith(".tar.gz"):
        return "tar.gz"
    return None


def _extract_zip(archive, dest):
    try:
        import zipfile
    except ImportError:
        error("Extracting a zip file requires the zipfile extension.")
    try:
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(dest)
    except (zipfile.BadZipfile, IOError, OSError, RuntimeError) as exc:
        error("Failed to extract '%s': %s" % (archive, exc))


def _extract_tarball(archive, dest):
    try:
        import tarfile
        with tarfile.open(archive, "r:gz") as tf:
            if hasattr(tarfile, "data_filter"):
                tf.extractall(dest, filter="data")
            else:
                tf.extractall(dest)
        return
    except Exception as exc:  # noqa
        warning("Native tar extraction of '%s' failed (%s). Retrying with "
                "the system tar command." % (archive, exc))
    result = run_process(["tar", "-xzf", archive, "-C", dest])
    if result.return_code != 0:
        error("Failed to extract '%s': %s"
              % (archive, result.stderr.strip() or "tar failed"))


def _copy_overwrite(source, dest):
    import shutil
    failed = []
    for dirpath, dirnames, filenames in os.walk(source):
        dirnames.sort()
        rel_dir = os.path.relpath(dirpath, source)
        target_dir = dest if rel_dir == "." else os.path.join(dest, rel_dir)
        if not os.path.isdir(target_dir):
            try:
                os.makedirs(target_dir)
            except OSError:
                pass
        for name in sorted(filenames):
            src = os.path.join(dirpath, name)
            rel = name if rel_dir == "." else os.path.join(rel_dir, name)
            rel = rel.replace(os.sep, "/")
            dst = os.path.join(target_dir, name)
            ok = True
            if os.path.lexists(dst) and (os.path.isdir(dst) or
                                         not os.access(dst, os.W_OK)):
                ok = False
            if ok:
                try:
                    shutil.copyfile(src, dst)
                    shutil.copymode(src, dst)
                except (IOError, OSError):
                    ok = False
            if not ok:
                warning("Unable to copy '%s' to current directory." % rel)
                failed.append(rel)
    return failed


def extract_archive(archive, dest):
    import shutil
    import tempfile
    kind = _archive_type(archive)
    if kind is None:
        error("Extraction only supported for '.zip' and '.tar.gz' file "
              "types.")
    if not os.path.isfile(archive):
        error("Archive file '%s' does not exist." % archive)
    if not os.path.isdir(dest):
        try:
            os.makedirs(dest)
        except OSError as exc:
            error("Failed to create directory '%s': %s."
                  % (dest, getattr(exc, "strerror", None) or exc))
    tmp = tempfile.mkdtemp(prefix="appctl-extract-")
    try:
        if kind == "zip":
            _extract_zip(archive, tmp)
        else:
            _extract_tarball(archive, tmp)
        failed = _copy_overwrite(tmp, dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if failed:
        error("There was an error overwriting existing files.")


# ---------------------------------------------------------------------------
# Platform, runtime binary and version helpers
# ---------------------------------------------------------------------------

MIN_RUNTIME_VERSION = (3, 6, 0)
FALLBACK_RUNTIME_BIN = "python3"
RUNTIME_RETRY_ATTEMPTS = 3
RUNTIME_RETRY_DELAY = 0.5
# Minimum compose tool version accepted by the system requirement checks
# (older tools are upgraded by migrations up to MIN_COMPOSE_VERSION).
SYSREQ_MIN_COMPOSE_VERSION = "1.18.0"
MACOS_RUNTIME_HINT = ("Install it with your system package manager, e.g. "
                      "'brew install --cask docker'.")
MACOS_SETUP_INSTRUCTIONS = (
    "To finish setting up the container runtime on macOS:\n"
    "  1. Start the container runtime application (Docker Desktop).\n"
    "  2. In its settings, allow file sharing for your projects directory.\n"
    "  3. Allocate at least 2 CPUs and 4GB of memory to the runtime.")
SELF_UPDATE_MACOS_MSG = ("Self-update is not available. Please use your "
                         "system package manager to update.")
DEFAULT_RELEASES_URL = ("https://api.github.com/repos/appctl/appctl/"
                        "releases?per_page=100")
DEFAULT_NIGHTLY_URL = "https://appctl.dev/builds/nightly.json"
CLI_EXEMPT_FAMILIES = ("cli", "config", "help")


def is_macos():
    forced = os.environ.get("APPCTL_PLATFORM")
    if forced:
        return forced.lower() in ("darwin", "macos", "mac", "osx")
    return sys.platform == "darwin"


def get_runtime_binary():
    """Resolve the host runtime binary with deterministic precedence."""
    for name in ("APPCTL_RUNTIME_BIN", "APPCTL_RUNTIME_BIN_USED"):
        value = os.environ.get(name)
        if value:
            return value
    if sys.executable:
        return sys.executable
    import shutil
    for candidate in ("python3", "python"):
        found = shutil.which(candidate)
        if found:
            return found
    return FALLBACK_RUNTIME_BIN


def is_nightly(version=None):
    version = str(version if version is not None else VERSION).lower()
    return "nightly" in version or "-alpha" in version


def version_key(text):
    """Semantic-version sort key: (major, minor, patch, pre-release key)."""
    text = str(text or "").strip()
    if text[:1] in ("v", "V"):
        text = text[1:]
    core, _, pre = text.partition("-")
    core = core.split("+", 1)[0]
    nums = []
    for part in core.split(".")[:3]:
        match = re.match(r"\d+", part)
        nums.append(int(match.group(0)) if match else 0)
    while len(nums) < 3:
        nums.append(0)
    if not pre:
        pre_key = (1,)
    else:
        idents = []
        for ident in pre.split("."):
            if ident.isdigit():
                idents.append((0, int(ident), ""))
            else:
                idents.append((1, 0, ident))
        pre_key = (0, tuple(idents))
    return (tuple(nums), pre_key)


def compare_versions(a, b):
    ka, kb = version_key(a), version_key(b)
    return (ka > kb) - (ka < kb)


def update_type(current, new):
    cur, nxt = version_key(current)[0], version_key(new)[0]
    if nxt[0] != cur[0]:
        return "major"
    if nxt[1] != cur[1]:
        return "minor"
    return "patch"


def _binary_path():
    return os.path.realpath(os.path.abspath(__file__))


def is_archive_mode():
    if os.environ.get("APPCTL_ARCHIVE_MODE"):
        return not _falsy(os.environ["APPCTL_ARCHIVE_MODE"])
    loader = globals().get("__loader__")
    if loader is not None and type(loader).__name__ == "zipimporter":
        return True
    return not os.path.isfile(os.path.abspath(__file__))


# ---------------------------------------------------------------------------
# System requirements
# ---------------------------------------------------------------------------

def _retry_settings():
    attempts = _env_int("APPCTL_RUNTIME_RETRIES", RUNTIME_RETRY_ATTEMPTS)
    try:
        delay = float(os.environ.get("APPCTL_RUNTIME_RETRY_DELAY",
                                     RUNTIME_RETRY_DELAY))
    except ValueError:
        delay = RUNTIME_RETRY_DELAY
    return max(1, min(attempts, 10)), max(0.0, min(delay, 10.0))


def _runtime_error(msg):
    if is_macos():
        msg += " " + MACOS_RUNTIME_HINT
    error(msg)


def check_container_runtime():
    attempts, delay = _retry_settings()
    missing = False
    for attempt in range(attempts):
        missing = not _runtime_bin()
        # Always executed through the detailed process API so the probe,
        # its output and return code are logged at debug level.
        code = run_process("%s ps" % CONTAINER_RUNTIME).return_code
        if not missing:
            if code == 0:
                return True
            if code in (-1, 255):
                # Exit status undeterminable (signal handling issue): the
                # warning has already been emitted; do not halt.
                if code == 255:
                    _signal_warning()
                return True
        if attempt + 1 < attempts:
            _time.sleep(delay * (2 ** attempt))
    if missing:
        _runtime_error(RUNTIME_MISSING_MSG)
    _runtime_error("Container runtime is not running or not responding. "
                   "Please start the container runtime and try again.")


def _compose_installed():
    import shutil
    if shutil.which("docker-compose"):
        return True
    result = run_process([CONTAINER_RUNTIME, "compose", "version"])
    return result.return_code in (0, -1, 255)


def check_compose_tool():
    if not _compose_installed():
        error("Compose tool is not installed. Please install the compose "
              "tool (version %s or later) to run AppCtl."
              % MIN_COMPOSE_VERSION)
    version = get_compose_version()
    minimum = SYSREQ_MIN_COMPOSE_VERSION
    if version is not None and version < parse_semver(minimum):
        error("Compose tool version %s is not supported. AppCtl requires "
              "version %s or later. Please upgrade the compose tool."
              % (".".join(str(v) for v in version), minimum))


def host_runtime_version():
    forced = os.environ.get("APPCTL_RUNTIME_VERSION_OVERRIDE")
    if forced:
        return forced
    return "%d.%d.%d" % tuple(sys.version_info[:3])


def check_host_runtime():
    current = host_runtime_version()
    minimum = "%d.%d.%d" % MIN_RUNTIME_VERSION
    if compare_versions(current, minimum) < 0:
        error("Python version %s is not supported. AppCtl requires Python "
              "%s or later." % (current, minimum))


def check_system_requirements():
    """Halting validation of the host environment."""
    check_container_runtime()
    check_compose_tool()
    check_host_runtime()
    return True


# ---------------------------------------------------------------------------
# Startup: first run, version comparison, auto update
# ---------------------------------------------------------------------------

MACHINE_FORMATS = ("json", "csv", "yaml", "count", "ids", "var_export")
MACHINE_COMMANDS = ("site config", "cli version", "cli completions", "cli has-command",
                    "cli cmd-dump", "cli param-dump", "cli alias",
                    "cli aliases", "eval", "eval-file")


def is_machine_output(positionals, assoc_list):
    path = " ".join(str(p) for p in positionals[:2])
    first = str(positionals[0]) if positionals else ""
    if first in ("eval", "eval-file") or path in MACHINE_COMMANDS:
        return True
    if len(positionals) >= 2 and positionals[1] in ("get", "has",
                                                    "is-installed"):
        return True
    for key, value, _ in assoc_list:
        if key == "format" and value in MACHINE_FORMATS:
            return True
        if key in ("field", "porcelain"):
            return True
    return False


def _stderr_line(msg):
    if STATE.get("quiet"):
        return
    _flush()
    sys.stderr.write(scrub(msg) + "\n")
    sys.stderr.flush()
    log_write("INFO", msg)


def check_version_mismatch(family):
    """Refuse (or warn) when the binary is older than the stored version."""
    stored = get_option("version", None)
    if stored is None or is_nightly():
        return
    if compare_versions(VERSION, stored) >= 0:
        return
    if family == "cli":
        warning("The AppCtl binary (version %s) is older than the stored "
                "data version (%s). Please update AppCtl." % (VERSION, stored))
        return
    error("The AppCtl binary (version %s) is older than the stored data "
          "version (%s). Please update AppCtl to version %s or later to "
          "continue." % (VERSION, stored, stored))


# Commands that drive the container runtime: the halting system
# requirement checks guard these (other commands are in-process only and
# never touch the runtime, so they are not blocked by it).
CONTAINER_COMMANDS = ("site create", "site delete",
                      "site down", "site disable", "site up", "site enable",
                      "site exec", "site shell", "site start", "site stop",
                      "site restart", "cli self-uninstall")

# Human-oriented commands whose STDOUT carries the first-run message.
FIRST_RUN_STDOUT_COMMANDS = ("cli update", "cli check-update",
                             "cli self-uninstall")


# Families whose commands are guarded by the halting system requirement
# checks; other (in-process) families only run the non-halting probe.
HALTING_FAMILIES = ()


def requires_container_runtime(cmd):
    if cmd.handler is None:
        return False
    return cmd.path in CONTAINER_COMMANDS


def first_run_on_stdout(cmd, path, assoc_list):
    if is_machine_output(path, assoc_list):
        return False
    return cmd.path in CONTAINER_COMMANDS or \
        cmd.path in FIRST_RUN_STDOUT_COMMANDS


def startup_upgrade(runtime, setup_channel="stdout"):
    first_run = get_option("version", None) is None
    if first_run or not is_nightly():
        maybe_upgrade(runtime)
    else:
        # Nightly builds always run pending migrations.
        run_upgrade(containers=False)
    if first_run:
        if setup_channel == "stdout":
            success("AppCtl has been set up successfully.")
            if is_macos():
                info(MACOS_SETUP_INSTRUCTIONS)
        elif setup_channel == "stderr":
            # Rerouted to STDERR so the documented STDOUT payload of the
            # command stays valid.
            _stderr_line("Success: AppCtl has been set up successfully.")
            if is_macos():
                _stderr_line(MACOS_SETUP_INSTRUCTIONS)
    return first_run


def _auto_check_days():
    value = os.environ.get("APPCTL_AUTO_CHECK_UPDATE_DAYS")
    try:
        return max(0, int(value)) if value not in (None, "") else 1
    except ValueError:
        return 1


def auto_update_check(positionals):
    if os.environ.get("APPCTL_DISABLE_AUTO_CHECK_UPDATE"):
        return
    if positionals[:2] in (["cli", "update"], ["cli", "completions"]):
        return
    try:
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        interactive = False
    if not interactive or is_macos():
        return
    if not os.access(_binary_path(), os.W_OK):
        return
    days = _auto_check_days()
    now = int(_time.time())
    last = get_option("last_update_check", None)
    try:
        last = int(last) if last is not None else None
    except (TypeError, ValueError):
        last = None
    if last is not None and (now - last) // 86400 < days:
        return
    updates = get_updates(None)
    set_option("last_update_check", str(now))
    set_option("last_update_check_result",
               json.dumps([u["version"] for u in updates]))
    if updates:
        log_write("INFO", "Update available: %s" % updates[0]["version"])
        perform_update(updates[0]["version"], updates[0]["package_url"], {})


# ---------------------------------------------------------------------------
# Releases
# ---------------------------------------------------------------------------

def _fetch_text(url):
    path = url[7:] if url.startswith("file://") else url
    if os.path.isfile(path):
        with open(path) as fh:
            return fh.read()
    from urllib.request import Request, urlopen
    req = Request(url, headers={"User-Agent": "appctl/%s" % VERSION,
                                "Accept": "application/json"})
    resp = urlopen(req, timeout=20)
    try:
        return resp.read().decode("utf-8")
    finally:
        resp.close()


def _asset_url(release):
    assets = release.get("assets") or []
    for suffix in (".tar.gz", ".zip", ".pyz", ".py"):
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            url = asset.get("browser_download_url") or asset.get("url") or ""
            name = asset.get("name") or url
            if str(name).endswith(suffix):
                return url
    for asset in assets:
        if isinstance(asset, dict) and asset.get("browser_download_url"):
            return asset["browser_download_url"]
    return release.get("package_url") or release.get("zipball_url") or \
        release.get("tarball_url") or ""


def fetch_stable_releases():
    url = os.environ.get("APPCTL_RELEASES_URL") or DEFAULT_RELEASES_URL
    try:
        data = json.loads(_fetch_text(url))
    except Exception as exc:
        log_write("DEBUG", "Unable to fetch releases from %s: %s"
                  % (url, exc))
        return []
    if isinstance(data, dict):
        data = data.get("releases") or [data]
    releases = []
    for release in data if isinstance(data, list) else []:
        if not isinstance(release, dict) or release.get("draft") or \
                release.get("prerelease"):
            continue
        version = release.get("tag_name") or release.get("version")
        if not version:
            continue
        version = str(version).lstrip("vV")
        releases.append({"version": version,
                         "package_url": _asset_url(release)})
    releases.sort(key=lambda r: version_key(r["version"]), reverse=True)
    return releases


def fetch_nightly():
    url = os.environ.get("APPCTL_NIGHTLY_URL") or DEFAULT_NIGHTLY_URL
    try:
        text = _fetch_text(url).strip()
    except Exception as exc:
        log_write("DEBUG", "Unable to fetch nightly from %s: %s" % (url, exc))
        return None
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict):
        version = data.get("version") or data.get("tag_name")
        if not version:
            return None
        return {"version": str(version).lstrip("vV"),
                "package_url": data.get("package_url") or _asset_url(data)}
    if text and "\n" not in text:
        return {"version": text.lstrip("vV"),
                "package_url": os.environ.get("APPCTL_NIGHTLY_PACKAGE_URL",
                                              "")}
    return None


def get_updates(kind=None):
    """Newer versions grouped by update type (newest per type)."""
    if is_nightly():
        nightly = fetch_nightly()
        candidates = [nightly] if nightly else []
    else:
        candidates = fetch_stable_releases()
    found = {}
    for release in candidates:
        if compare_versions(release["version"], VERSION) <= 0:
            continue
        rtype = update_type(VERSION, release["version"])
        if kind and rtype != kind:
            continue
        if rtype not in found or compare_versions(
                release["version"], found[rtype]["version"]) > 0:
            found[rtype] = {"version": release["version"],
                            "update_type": rtype,
                            "package_url": release["package_url"]}
    return sorted(found.values(), key=lambda r: version_key(r["version"]),
                  reverse=True)


def _last_filter(assoc):
    """The last of --patch/--minor/--major in command-line order."""
    kind = None
    for key, value, _ in ASSOC_ORDER:
        if key in ("patch", "minor", "major") and value is True:
            kind = key
        elif key in ("patch", "minor", "major") and value is False and \
                kind == key:
            kind = None
    if kind is None:
        for key in ("patch", "minor", "major"):
            if assoc.get(key) is True:
                kind = key
    return kind


ASSOC_ORDER = []


def cli_check_update(cmd, args, assoc, runtime):
    kind = _last_filter(assoc)
    fmt = Formatter(assoc, ["version", "update_type", "package_url"])
    updates = get_updates(kind)
    if not updates and fmt.format == "table" and not fmt.field:
        fmt.columns([])  # validate --fields
        if kind:
            success("%s is at the latest %s version." % (PROG, kind))
        else:
            success("%s is at the latest version." % PROG)
        return
    fmt.display_items(updates)


# ---------------------------------------------------------------------------
# Self update
# ---------------------------------------------------------------------------

def _find_binary_in(directory):
    names = (os.path.basename(_binary_path()), "appctl.py", "appctl")
    for name in names:
        for base, _, files in os.walk(directory):
            if name in files:
                return os.path.join(base, name)
    return None


def validate_binary(path):
    if not path or not os.path.isfile(path):
        return False
    tmp_root = tempfile.mkdtemp(prefix="appctl-validate-")
    try:
        env = dict(os.environ, APPCTL_ROOT_DIR=tmp_root,
                   APPCTL_CONFIG_PATH=os.path.join(tmp_root, "config.yml"),
                   APPCTL_DISABLE_AUTO_CHECK_UPDATE="1")
        env.pop("APPCTL_RUNTIME_ALIAS", None)
        import subprocess
        try:
            proc = subprocess.run([get_runtime_binary(), path, "cli",
                                   "version"], stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=env,
                                  cwd=tmp_root, timeout=60)
        except Exception:
            return False
        output = proc.stdout.decode("utf-8", "replace")
        return proc.returncode == 0 and bool(output.strip())
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def perform_update(version, package_url, assoc):
    if not package_url:
        error("Unable to find a download URL for AppCtl %s." % version)
    if not confirm("You are currently using AppCtl version %s. Would you "
                   "like to update to %s?" % (VERSION, version), assoc):
        raise Exit(1)
    target = _binary_path()
    work = tempfile.mkdtemp(prefix="appctl-update-")
    try:
        name = package_url.rstrip("/").rsplit("/", 1)[-1].split("?")[0] \
            or "appctl-download"
        download = os.path.join(work, name)
        try:
            _download(package_url, download)
        except Exception as exc:
            error("Failed to download AppCtl %s: %s" % (version, exc))
        candidate = download
        if _archive_type(download):
            extracted = os.path.join(work, "extracted")
            os.makedirs(extracted)
            try:
                if _archive_type(download) == "zip":
                    _extract_zip(download, extracted)
                else:
                    _extract_tarball(download, extracted)
            except Exception:
                candidate = None
            else:
                candidate = _find_binary_in(extracted)
        if not validate_binary(candidate):
            error("The downloaded AppCtl %s failed validation. The existing "
                  "binary has been preserved." % version)
        staged = target + ".appctl-update"
        try:
            shutil.copyfile(candidate, staged)
            mode = os.stat(target).st_mode if os.path.exists(target) \
                else 0o755
            os.chmod(staged, mode & 0o7777)
            os.replace(staged, target)
        except OSError as exc:
            try:
                os.remove(staged)
            except OSError:
                pass
            error("Unable to replace the AppCtl binary at '%s': %s. The "
                  "existing binary has been preserved."
                  % (target, getattr(exc, "strerror", None) or exc))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    success("Updated AppCtl to %s." % version)


def cli_update(cmd, args, assoc, runtime):
    archive = assoc.get("archive")
    if isinstance(archive, str) and archive:
        return cli_update_from_archive(archive, runtime)
    if is_macos():
        error(SELF_UPDATE_MACOS_MSG)
    if assoc.get("nightly"):
        target = "the latest nightly build"
    elif assoc.get("stable"):
        target = "the latest stable release"
    else:
        target = "the latest available version"
    if not confirm("You are currently using AppCtl version %s. Would you "
                   "like to update to %s?" % (VERSION, target), assoc):
        raise Exit(1)
    assoc = dict(assoc, yes=True)
    if assoc.get("nightly"):
        release = fetch_nightly()
        if not release:
            error("Unable to retrieve the latest nightly build.")
    elif assoc.get("stable"):
        releases = fetch_stable_releases()
        if not releases:
            error("Unable to retrieve the latest stable release.")
        release = releases[0]
    else:
        updates = get_updates(_last_filter(assoc))
        if not updates:
            success("%s is at the latest version." % PROG)
            return
        release = updates[0]
    perform_update(release["version"], release.get("package_url"), assoc)


def cli_update_from_archive(archive, runtime):
    if _archive_type(archive) is None:
        error("Extraction only supported for '.zip' and '.tar.gz' file "
              "types.")
    archive = os.path.abspath(os.path.expanduser(archive))
    if not os.path.isfile(archive):
        error("Archive file '%s' does not exist." % archive)
    dest = runtime.get("path")
    if not isinstance(dest, str) or not dest:
        dest = os.getcwd()
    dest = os.path.abspath(os.path.expanduser(dest))
    extract_archive(archive, dest)
    success("Extracted '%s' to '%s'." % (archive, dest))


# ---------------------------------------------------------------------------
# CLI management commands
# ---------------------------------------------------------------------------

def cli_version(cmd, args, assoc, runtime):
    out("%s %s" % (PROG, VERSION))


def _shell_name():
    shell = os.environ.get("SHELL") or os.environ.get("COMSPEC") or ""
    return shell


def cli_info(cmd, args, assoc, runtime):
    import platform
    packages = get_packages_dir()
    runtime_bin = get_runtime_binary()
    import shutil as _sh
    runtime_path = runtime_bin if os.path.isabs(runtime_bin) else \
        (_sh.which(runtime_bin) or runtime_bin)
    data = [
        ("os", "OS", " ".join(p for p in (platform.system(),
                                          platform.release(),
                                          platform.version(),
                                          platform.machine()) if p)),
        ("shell", "Shell", _shell_name()),
        ("runtime_binary", "Runtime binary", runtime_bin),
        ("runtime_binary_path", "Runtime binary path",
         os.path.realpath(runtime_path)),
        ("runtime_version", "Runtime version", host_runtime_version()),
        ("binary_path", "AppCtl binary path", _binary_path()),
        ("root_dir", "AppCtl root dir", get_root_dir()),
        ("packages_dir", "AppCtl packages dir",
         packages if os.path.isdir(packages) else None),
        ("global_config", "AppCtl global config",
         CONTEXT.get("global_path")),
        ("project_config", "AppCtl project config",
         CONTEXT.get("project_path")),
        ("version", "Version", VERSION),
        ("nightly", "AppCtl nightly", is_nightly()),
        ("stored_version", "AppCtl stored version",
         get_option("version", None)),
    ]
    if assoc.get("format") == "json":
        out(json.dumps(dict((k, v) for k, _, v in data)))
        return
    if assoc.get("format") not in (None, "list"):
        error("Invalid format: %s. Supported formats: list, json."
              % assoc.get("format"))
    for _, label, value in data:
        out("%s:\t%s" % (label, stringify(value)))


def var_export(value, indent=0):
    pad = "  " * indent
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return "'%s'" % value.replace("\\", "\\\\").replace("'", "\\'")
    if isinstance(value, dict):
        items = value.items()
    elif isinstance(value, (list, tuple)):
        items = enumerate(value)
    else:
        return var_export(str(value), indent)
    lines = ["array ("]
    for k, v in items:
        inner = var_export(v, indent + 1)
        if isinstance(v, (dict, list, tuple)):
            inner = "\n" + pad + "  " + inner
        lines.append("%s  %s => %s," % (pad, var_export(k), inner))
    lines.append(pad + ")")
    return "\n".join(lines)


PARAM_DESCRIPTIONS = {
    "path": "Path to the application files.",
    "url": "Pretend request came from given URL.",
    "ssh": "Perform operation against a remote server over SSH.",
    "http": "Perform operation against a remote instance over HTTP.",
    "user": "Set the user.",
    "skip-plugins": "Skip loading all plugins, or a list of plugins.",
    "skip-themes": "Skip loading all themes, or a list of themes.",
    "skip-packages": "Skip loading all installed packages.",
    "require": "Load a file before running the command.",
    "exec": "Execute code before running the command.",
    "context": "Load the application in a given context.",
    "prompt": "Prompt the user to enter values for all command arguments.",
    "blog": "Deprecated. Use --url instead.",
    "disabled_commands": "List of commands that cannot be run.",
    "projects_path": "Directory where projects are created.",
    "locale": "Default locale.",
    "cert-email": "Email used for certificate requests.",
    "env": "Environment name.",
    "admin-email": "Administrator email.",
    "sysctl": "Kernel parameters applied to containers.",
    "skip-tty": "Do not allocate a TTY.",
    "custom-compose": "Custom compose file to use.",
    "installer_version": "Installer release channel.",
    "color": "Whether to colorize the output.",
    "debug": "Show all PHP errors and add verbosity to output.",
    "quiet": "Suppress informational messages.",
}


def cli_param_dump(cmd, args, assoc, runtime):
    spec = {}
    for name in sorted(CONFIG_SPEC):
        item = CONFIG_SPEC[name]
        entry = {"runtime": item["runtime"], "file": item["file"],
                 "default": item["default"], "multiple": item["multiple"],
                 "desc": PARAM_DESCRIPTIONS.get(name, "")}
        if item["deprecated"]:
            entry["deprecated"] = item["deprecated"]
        if item["hidden"]:
            entry["hidden"] = True
        if assoc.get("with-values"):
            entry["value"] = runtime.get(name, item["default"])
        spec[name] = entry
    fmt = assoc.get("format") or "json"
    if fmt == "var_export":
        import pprint
        out(pprint.pformat(spec))
    elif fmt == "json":
        out(json.dumps(spec))
    else:
        error("Invalid format: %s. Supported formats: json, var_export."
              % fmt)


def _dump_command(cmd):
    entry = {"name": cmd.name if cmd.parent is not None else PROG,
             "description": cmd.desc if cmd.parent is not None else
             "Manage applications and sites from the command line.",
             "longdesc": cmd.longdesc or ""}
    if cmd.subcommands:
        entry["subcommands"] = [_dump_command(c) for c in sorted(
            cmd.subcommands.values(), key=lambda c: c.path)]
    else:
        entry["subcommands"] = []
        if cmd.parent is not None:
            entry["synopsis"] = cmd.synopsis
    return entry


def cli_cmd_dump(root):
    def handler(cmd, args, assoc, runtime):
        out(json.dumps(_dump_command(root), sort_keys=True))
    return handler


def cli_has_command(root):
    def handler(cmd, args, assoc, runtime):
        tokens = " ".join(str(a) for a in args).split()
        node = root
        for token in tokens:
            sub = node.find_subcommand(token)
            if sub is None:
                raise Exit(1)
            node = sub
        raise Exit(0 if tokens else 1)
    return handler


def cli_alias(cmd, args, assoc, runtime):
    aliases = CONTEXT.get("aliases") or {}
    data = dict(sorted(aliases.items(), key=lambda kv: (kv[0].lower(),
                                                       kv[0])))
    fmt = assoc.get("format") or "yaml"
    if fmt == "json":
        out(json.dumps(data))
    elif fmt == "yaml":
        out(render_yaml(data) if data else "{}")
    else:
        error("Invalid format: %s. Supported formats: yaml, json." % fmt)


def _labeled(kind_args):
    result = run_process([CONTAINER_RUNTIME] + kind_args +
                         ["--filter", "label=%s" % LABEL_TOOL])
    return [line.strip() for line in (result.stdout or "").splitlines()
            if line.strip()]


def cli_self_uninstall(cmd, args, assoc, runtime):
    check_system_requirements()
    if not confirm("Are you sure you want to remove AppCtl and all its "
                   "data?", assoc):
        raise Exit(1)
    containers = _labeled(["ps", "-aq"])
    if containers:
        run_process([CONTAINER_RUNTIME, "rm", "-f"] + containers)
    networks = _labeled(["network", "ls", "-q"])
    if networks:
        run_process([CONTAINER_RUNTIME, "network", "rm"] + networks)
    volumes = _labeled(["volume", "ls", "-q"])
    if volumes:
        run_process([CONTAINER_RUNTIME, "volume", "rm", "-f"] + volumes)
    images = _labeled(["images", "-q"])
    if images:
        run_process([CONTAINER_RUNTIME, "rmi", "-f"] + sorted(set(images)))
    try:
        sites = get_sites()
    except Exit:
        sites = []
    for site in sites:
        path = site.get("site_fs_path")
        if path and os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
    db_close()
    root_dir = get_root_dir()
    if os.path.isdir(root_dir):
        shutil.rmtree(root_dir, ignore_errors=True)
    if is_archive_mode():
        try:
            os.remove(_binary_path())
        except OSError:
            pass
    success("AppCtl has been uninstalled.")


# ---------------------------------------------------------------------------
# Tab completion
# ---------------------------------------------------------------------------

def _file_positional(name):
    return name == "file" or name.endswith("-file") or name.endswith(
        "_file") or "file" in name.split("|")


def cli_completions(root):
    def handler(cmd, args, assoc, runtime):
        shell = assoc.get("shell") or "bash"
        if shell not in ("bash", "zsh"):
            error("Invalid shell: %s. Supported shells: bash, zsh." % shell)
        line = assoc.get("line")
        line = line if isinstance(line, str) else ""
        point = assoc.get("point")
        if point not in (None, True, False):
            try:
                line = line[:max(0, int(point))]
            except (TypeError, ValueError):
                pass
        words = line.split()
        if words and os.path.basename(words[0]).startswith("python"):
            words = words[1:]
        if words and os.path.basename(words[0]) in (PROG, PROG + ".py"):
            words = words[1:]
        current = ""
        if words and not line[-1:].isspace():
            current = words.pop()
        node = root
        used = set()
        positional_count = 0
        alias_used = False
        for word in words:
            if word.startswith("-"):
                used.add(word[2:].split("=", 1)[0])
                continue
            if node is root and word.startswith("@") and not alias_used:
                alias_used = True
                continue
            if node.subcommands:
                sub = node.find_subcommand(word)
                if sub is None:
                    node = None
                    break
                node = sub
            else:
                positional_count += 1
        candidates = []   # (word, description)
        if node is None:
            pass
        elif node.subcommands:
            for c in node.sorted_subcommands():
                candidates.append((c.name + " ", c.desc))
            if node is root and not alias_used:
                for name in (CONTEXT.get("aliases") or {}):
                    candidates.append((name + " ", "Alias"))
        else:
            parts = parse_synopsis(node.synopsis)
            positionals = [p for p in parts if p["type"] == "positional"]
            if positional_count < len(positionals) or any(
                    p["repeating"] for p in positionals):
                idx = min(positional_count, len(positionals) - 1)
                if positionals and _file_positional(positionals[idx]["name"]):
                    candidates.append(("<file> ", "File"))
            for part in parts:
                if part["type"] == "flag" and part["name"] not in used:
                    candidates.append(("--%s " % part["name"],
                                       "Flag for %s" % node.path))
                elif part["type"] == "assoc" and part["name"] not in used:
                    candidates.append(("--%s=" % part["name"],
                                       "Parameter for %s" % node.path))
            for k, v in VISIBLE_GLOBAL_PARAMS.items():
                if k in used:
                    continue
                candidates.append(("--%s%s" % (k, "=" if v else " "),
                                   PARAM_DESCRIPTIONS.get(k, "Global "
                                                          "parameter")))
        seen = set()
        results = []
        for word, desc in candidates:
            if word in seen or not word.startswith(current):
                continue
            if word == "<file> " and current:
                continue
            seen.add(word)
            results.append((word, desc))
        results.sort(key=lambda r: r[0])
        for word, desc in results:
            if shell == "zsh":
                name = word.rstrip(" ").replace(":", "\\:")
                desc = " ".join(str(desc or "").split())
                out("%s:%s" % (name, desc))
            else:
                out(word)
    return handler


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def rewrite_args(argv):
    argv = list(argv)
    if "--help" in argv:
        rest = [a for a in argv if a != "--help"]
        positionals = [a for a in rest if not a.startswith("--")]
        if positionals and positionals[0] == "help":
            positionals = positionals[1:]
        return ["help"] + positionals
    if "--version" in argv:
        positionals = [a for a in argv if not a.startswith("--")]
        if not positionals:
            return ["cli", "version"]
    return argv


def extract_alias(argv):
    for idx, arg in enumerate(argv):
        if arg.startswith("--") and len(arg) > 2:
            continue
        if arg.startswith("@") and ALIAS_RE.match(arg):
            return arg, argv[:idx] + argv[idx + 1:]
        break
    return None, argv


def is_completion(argv):
    words = [a for a in argv if not a.startswith("--")]
    if words and words[0].startswith("@"):
        words = words[1:]
    return words[:2] == ["cli", "completions"]


def prescan_state(argv):
    """Apply output-related global flags early (before full parsing)."""
    for arg in argv:
        parsed = parse_token(arg)
        if parsed[0] != "assoc":
            continue
        key = parsed[3] if len(parsed) > 3 else parsed[1]
        if key == "no-color":
            STATE["color"] = False
        elif parsed[1] == "color":
            STATE["color"] = parsed[2]
        elif parsed[1] == "quiet" and len(parsed) == 3:
            STATE["quiet"] = not _falsy(parsed[2])
        elif parsed[1] == "debug" and len(parsed) == 3:
            STATE["debug"] = parsed[2]


# ---------------------------------------------------------------------------
# Persistent state database
# ---------------------------------------------------------------------------

DB_FILENAME = "appctl.sqlite"
_DB = {}

_DB_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS options ("
    " key VARCHAR(255) PRIMARY KEY NOT NULL,"
    " value TEXT NOT NULL,"
    " modified_on TEXT NOT NULL"
    " DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')))",
    "CREATE TABLE IF NOT EXISTS migrations ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " migration VARCHAR(255) NOT NULL,"
    " type VARCHAR(255) NOT NULL,"
    " modified_on TEXT NOT NULL"
    " DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),"
    " timestamp TEXT NOT NULL"
    " DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),"
    " UNIQUE (migration, type))",
    "CREATE TABLE IF NOT EXISTS sites ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " site_url VARCHAR(255) UNIQUE NOT NULL,"
    " site_fs_path TEXT NOT NULL,"
    " created_on TEXT NOT NULL"
    " DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')))",
)


def get_db_dir():
    return os.path.join(get_root_dir(), "db")


def get_db_path():
    return os.path.join(get_db_dir(), DB_FILENAME)


def _db_now():
    import time as _time
    return _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime())


def _db_details(exc):
    return getattr(exc, "strerror", None) or str(exc) or exc.__class__.__name__


def db_close():
    conn = _DB.pop("conn", None)
    _DB.pop("path", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


def db():
    """Return the (lazily initialized) sqlite connection for the store."""
    path = get_db_path()
    if _DB.get("conn") is not None and _DB.get("path") == path:
        return _DB["conn"]
    db_close()
    import sqlite3
    try:
        directory = os.path.dirname(path)
        if not os.path.isdir(directory):
            os.makedirs(directory)
        conn = sqlite3.connect(path, isolation_level=None)
    except Exception as exc:
        error("Unable to initialize connection to appctl sqlite database: %s"
              % _db_details(exc))
    try:
        for statement in _DB_SCHEMA:
            conn.execute(statement)
        columns = [r[1] for r in conn.execute(
            "PRAGMA table_info(migrations)")]
        if "timestamp" not in columns:
            conn.execute("ALTER TABLE migrations ADD COLUMN timestamp TEXT")
    except Exception as exc:
        try:
            conn.close()
        except Exception:
            pass
        error("Encountered Error while creating table: %s" % _db_details(exc))
    _DB["conn"] = conn
    _DB["path"] = path
    return conn


def get_option(key, default=False):
    """Return the stored string for ``key``; ``default`` (False) if missing."""
    row = db().execute("SELECT value FROM options WHERE key = ?",
                       (str(key),)).fetchone()
    if row is None:
        return default
    return str(row[0])


def set_option(key, value):
    """Upsert a string option."""
    if isinstance(value, bool):
        value = "true" if value else "false"
    db().execute(
        "INSERT INTO options (key, value, modified_on) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
        "modified_on = excluded.modified_on",
        (str(key), "" if value is None else str(value), _db_now()))
    return True


def delete_option(key):
    cur = db().execute("DELETE FROM options WHERE key = ?", (str(key),))
    return cur.rowcount > 0


def get_options():
    rows = db().execute(
        "SELECT key, value, modified_on FROM options ORDER BY key ASC")
    return [dict(key=r[0], value=str(r[1]), modified_on=r[2]) for r in rows]


def get_migrations(migration_type=None):
    sql = "SELECT id, migration, type, modified_on FROM migrations"
    params = ()
    if migration_type is not None:
        sql += " WHERE type = ?"
        params = (str(migration_type),)
    sql += " ORDER BY id ASC, migration ASC"
    return [dict(id=r[0], migration=r[1], type=r[2], modified_on=r[3])
            for r in db().execute(sql, params)]


def get_applied_migrations(migration_type=None):
    return [m["migration"] for m in get_migrations(migration_type)]


def migration_exists(migration, migration_type=None):
    sql = "SELECT 1 FROM migrations WHERE migration = ?"
    params = [str(migration)]
    if migration_type is not None:
        sql += " AND type = ?"
        params.append(str(migration_type))
    return db().execute(sql, params).fetchone() is not None


def add_migration(migration, migration_type):
    db().execute(
        "INSERT OR REPLACE INTO migrations (migration, type, modified_on, "
        "timestamp) VALUES (?, ?, ?, ?)",
        (str(migration), str(migration_type), _db_now(), _db_now()))
    return True


def remove_migration(migration, migration_type=None):
    sql = "DELETE FROM migrations WHERE migration = ?"
    params = [str(migration)]
    if migration_type is not None:
        sql += " AND type = ?"
        params.append(str(migration_type))
    return db().execute(sql, params).rowcount > 0


def add_site(site_url, site_fs_path):
    db().execute(
        "INSERT INTO sites (site_url, site_fs_path, created_on) "
        "VALUES (?, ?, ?) ON CONFLICT(site_url) DO UPDATE SET "
        "site_fs_path = excluded.site_fs_path",
        (str(site_url), str(site_fs_path), _db_now()))
    return True


def remove_site(site_url):
    return db().execute("DELETE FROM sites WHERE site_url = ?",
                        (str(site_url),)).rowcount > 0


def get_sites():
    rows = db().execute("SELECT site_url, site_fs_path, created_on FROM "
                        "sites ORDER BY site_url ASC")
    return [dict(site_url=r[0], site_fs_path=r[1], created_on=r[2])
            for r in rows]


def run_migrations(migrations, migration_type="db"):
    """Apply pending migrations in deterministic (name) order.

    ``migrations`` maps names to objects/dicts providing ``up`` and optional
    ``down`` callables.  Completed migrations are recorded; on failure,
    migrations applied in this run are rolled back (records removed).
    """
    applied = []
    items = migrations.items() if isinstance(migrations, dict) else migrations
    for name, mig in sorted(items, key=lambda kv: str(kv[0])):
        if migration_exists(name, migration_type):
            continue
        up = mig.get("up") if isinstance(mig, dict) else getattr(mig, "up")
        try:
            up()
        except Exception:
            for done_name, done in reversed(applied):
                rollback_migration(done_name, done, migration_type)
            raise
        add_migration(name, migration_type)
        applied.append((name, mig))
    return [name for name, _ in applied]


def rollback_migration(name, mig, migration_type="db"):
    down = mig.get("down") if isinstance(mig, dict) else getattr(
        mig, "down", None)
    if down is not None:
        down()
    remove_migration(name, migration_type)


# ---------------------------------------------------------------------------
# Container runtime, compose, volumes and networks
# ---------------------------------------------------------------------------

CONTAINER_RUNTIME = "docker"
RUNTIME_MISSING_MSG = ("Container runtime is not installed. Please install "
                       "the container runtime to run AppCtl.")
COMPOSE_BASENAMES = ("docker-compose.yml", "docker-compose.yaml",
                     "compose.yml", "compose.yaml")
COMPOSE_OVERRIDE_BASENAMES = ("docker-compose.override.yml",
                              "docker-compose.override.yaml",
                              "compose.override.yml", "compose.override.yaml")
LABEL_TOOL = "org.appctl"
LABEL_PROJECT = "org.appctl.project"


def _runtime_bin():
    import shutil
    return shutil.which(CONTAINER_RUNTIME)


def ensure_container_runtime():
    if not _runtime_bin():
        error(RUNTIME_MISSING_MSG)


def _docker(args, passthrough=False, cwd=None, stdin=None):
    ensure_container_runtime()
    return run_process([CONTAINER_RUNTIME] + list(args), cwd=cwd,
                       passthrough=passthrough, stdin=stdin)


def _compose_bin():
    """The compose CLI: standalone ``docker-compose`` when available,
    otherwise the ``docker compose`` plugin."""
    import shutil
    ensure_container_runtime()
    if shutil.which("docker-compose"):
        return ["docker-compose"]
    return [CONTAINER_RUNTIME, "compose"]


def _compose(args, cwd=None, passthrough=False, stdin=None):
    return run_process(_compose_bin() + list(args), cwd=cwd,
                       passthrough=passthrough, stdin=stdin)


def get_project_prefix(name):
    """Deterministic project-scoped prefix derived from the project name."""
    name = str(name or "").strip().lower()
    prefix = re.sub(r"[^a-z0-9]", "", name)
    if not prefix:
        import hashlib
        prefix = "p" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:12]
    return prefix


# -- compose files ----------------------------------------------------------

COMPOSE_KEYS = ("services", "version", "volumes", "networks", "configs",
                "secrets", "name", "include")
_WARNED = set()


def _project_dir_candidates(runtime=None):
    runtime = RUNTIME if runtime is None else runtime
    dirs = []
    path = runtime.get("path") if runtime else None
    if path and isinstance(path, str) and os.path.isdir(path):
        dirs.append(os.path.abspath(path))
    project = CONTEXT.get("project_path")
    if project:
        dirs.append(os.path.dirname(os.path.abspath(project)))
    try:
        dirs.append(os.getcwd())
    except OSError:
        pass
    dirs.append(os.path.join(get_root_dir(), "services"))
    result = []
    for d in dirs:
        if d not in result:
            result.append(d)
    return result


def _find_base(directory):
    for name in COMPOSE_BASENAMES:
        candidate = os.path.join(directory, name)
        if is_compose_file(candidate):
            return candidate
    return None


def get_project_dir(runtime=None):
    candidates = _project_dir_candidates(runtime)
    for d in candidates:
        if _find_base(d):
            return d
    for d in candidates:
        if os.path.isdir(d):
            return d
    return "."


def is_compose_file(path):
    """A compose file is a YAML file (by extension) holding a compose
    mapping (services, volumes, networks, ...)."""
    if not os.path.isfile(path):
        return False
    if os.path.splitext(path)[1].lower() not in (".yml", ".yaml"):
        return False
    try:
        with open(path) as fh:
            data = yaml_load(fh.read())
    except Exception:
        return False
    if not isinstance(data, dict) or not data:
        return False
    return any(str(k) in COMPOSE_KEYS or str(k).startswith("x-")
               for k in data)


def _compose_files_in(directory, exclude=()):
    if not os.path.isdir(directory):
        return []
    found = []
    for name in sorted(os.listdir(directory)):
        candidate = os.path.join(directory, name)
        if candidate in exclude:
            continue
        if is_compose_file(candidate):
            found.append(candidate)
    return found


def get_compose_files(project_dir=None, runtime=None):
    """Ordered list of compose files: base first, then overrides."""
    runtime = RUNTIME if runtime is None else runtime
    project_dir = project_dir or get_project_dir(runtime)
    files = []
    base = _find_base(project_dir)
    if base:
        files.append(base)
    custom = (runtime or {}).get("custom-compose")
    if custom and isinstance(custom, str) and custom.strip():
        path = os.path.expanduser(custom.strip())
        if not os.path.isabs(path):
            cwd_path = os.path.abspath(path)
            path = cwd_path if os.path.exists(cwd_path) \
                else os.path.join(project_dir, path)
        path = os.path.abspath(path)
        if not os.path.exists(path):
            if path not in _WARNED:
                _WARNED.add(path)
                warning("File: %s does not exist. Falling back to default "
                        "compose file." % path)
        elif is_compose_file(path) and path not in files:
            files.append(path)
        return files
    if not base:
        return files
    discovered = []
    # Well-known override names first, then any other compose file of the
    # project directory, then the user override directories (all sorted).
    for name in COMPOSE_OVERRIDE_BASENAMES:
        candidate = os.path.join(project_dir, name)
        if is_compose_file(candidate):
            discovered.append(candidate)
    discovered += _compose_files_in(project_dir, exclude=files + discovered)
    discovered += _compose_files_in(
        os.path.join(project_dir, "user-docker-compose"))
    extra_dir = os.path.join(get_root_dir(), "compose")
    if os.path.abspath(extra_dir) != os.path.abspath(project_dir):
        discovered += _compose_files_in(extra_dir)
    for path in discovered:
        if path not in files:
            files.append(path)
    return files


def _compose_merge(base, override):
    if isinstance(base, dict) and isinstance(override, dict):
        result = dict(base)
        for key, value in override.items():
            result[key] = _compose_merge(base[key], value) \
                if key in base else value
        return result
    return override


def load_compose_config(files):
    merged = {}
    for path in files:
        with open(path) as fh:
            data = yaml_load(fh.read()) or {}
        if isinstance(data, dict):
            merged = _compose_merge(merged, data)
    return merged


def compose_args(files=None, project_dir=None, project_name=None):
    files = get_compose_files(project_dir) if files is None else files
    args = []
    for path in files:
        args += ["-f", path]
    if project_name:
        args += ["-p", get_project_prefix(project_name)]
    return args


def get_compose_services(project_dir=None, runtime=None, files=None,
                         invoke=False):
    project_dir = project_dir or get_project_dir(runtime)
    if files is None:
        files = get_compose_files(project_dir, runtime)
    local = []
    if files:
        try:
            services = load_compose_config(files).get("services") or {}
        except Exception:  # noqa
            services = {}
        if isinstance(services, dict):
            local = [str(s) for s in services]
    if local and not invoke:
        return local
    result = _compose(compose_args(files=files) + ["config", "--services"],
                      cwd=project_dir)
    if local:
        return local
    if result.return_code:
        return []
    return [l.strip() for l in result.stdout.splitlines() if l.strip()]


def service_exists(service, project_dir=None):
    return str(service) in get_compose_services(project_dir)


# -- container lifecycle ----------------------------------------------------

def container_status(container):
    """Return 'running', 'exited' or False (missing)."""
    result = _docker(["inspect", "-f", "{{.State.Status}}", str(container)])
    if result.return_code:
        return False
    raw = result.stdout.strip()
    if not raw or raw == "[]":
        ps = _docker(["ps", "-a", "--filter", "name=^/?%s$" % container,
                      "--format", "{{.Status}}"])
        raw = ps.stdout.strip() if ps.return_code == 0 else ""
        if not raw:
            return False
    status = raw
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            data = data[0] if data else {}
        if isinstance(data, dict):
            state = data.get("State", data)
            if isinstance(state, dict):
                if state.get("Running") is True:
                    return "running"
                status = str(state.get("Status") or
                             ("running" if state.get("Running") else
                              "exited"))
            else:
                status = str(state)
        else:
            status = str(data)
    except ValueError:
        pass
    status = status.strip().strip("'\"").lower()
    if status.startswith("exited") or status.startswith("created"):
        return "exited"
    if status in ("running", "true", "up") or status.startswith("up ") or \
            status.startswith("running"):
        return "running"
    if "no such" in status or "not found" in status:
        return False
    return "exited"


def start_container(container):
    return _docker(["start", str(container)]).return_code == 0


def stop_container(container):
    return _docker(["stop", str(container)]).return_code == 0


def restart_container(container):
    return _docker(["restart", str(container)]).return_code == 0


def boot_container(container, command=None, project_dir=None,
                   project_name=None):
    """Ensure a container is running; create it when missing."""
    status = container_status(container)
    if status == "running":
        return True
    if status == "exited":
        return start_container(container)
    if command:
        return run_process(command, cwd=project_dir).return_code == 0
    return compose_up(project_dir=project_dir, project_name=project_name)


def compose_up(project_dir=None, services=None, project_name=None):
    project_dir = project_dir or get_project_dir()
    args = compose_args(project_dir=project_dir,
                        project_name=project_name) + ["up", "-d"]
    if services:
        if isinstance(services, str):
            services = services.split()
        args += [str(s) for s in services]
    return _compose(args, cwd=project_dir).return_code == 0


def compose_down(project_dir=None, project_name=None):
    project_dir = project_dir or get_project_dir()
    args = compose_args(project_dir=project_dir,
                        project_name=project_name) + \
        ["down", "--volumes", "--remove-orphans"]
    return _compose(args, cwd=project_dir).return_code == 0


def compose_exec(service, command, user=None, shell="sh", shell_wrapper=False,
                 project_dir=None, runtime=None, passthrough=True,
                 project_name=None):
    runtime = RUNTIME if runtime is None else runtime
    project_dir = project_dir or get_project_dir(runtime)
    args = compose_args(project_dir=project_dir,
                        project_name=project_name) + ["exec"]
    if not _falsy((runtime or {}).get("skip-tty")):
        args.append("-T")
    if user:
        args += ["--user", str(user)]
    args.append(str(service))
    if isinstance(command, (list, tuple)):
        command = list(command)
        if shell_wrapper:
            command = [shell, "-c", _command_string(command)]
    else:
        command = [shell, "-c", str(command)] if shell_wrapper \
            else __import__("shlex").split(str(command))
    return _compose(args + command, cwd=project_dir, passthrough=passthrough)


# -- volumes ----------------------------------------------------------------

def _current_platform():
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform.startswith("linux"):
        return "linux"
    return sys.platform


def _skipped_on_platform(spec):
    plat = _current_platform()
    return (plat == "darwin" and not _falsy(spec.get("skip_darwin"))) or \
        (plat == "linux" and not _falsy(spec.get("skip_linux")))


def volume_name(project, name):
    return "%s_%s" % (get_project_prefix(project), name)


def volume_exists(name):
    return _docker(["volume", "inspect", str(name)]).return_code == 0


def create_volumes(project, volumes, symlink_dir=None):
    created = []
    for spec in volumes or []:
        if spec.get("skip_volume") is True or \
                str(spec.get("skip_volume")).lower() == "true":
            continue
        name = volume_name(project, spec["name"])
        if volume_exists(name):
            continue
        result = _docker(["volume", "create",
                          "--label", "%s=true" % LABEL_TOOL,
                          "--label", "%s=%s" % (LABEL_PROJECT, project),
                          name])
        if result.return_code:
            error("Unable to create volume %s." % name)
        created.append(name)
        path = spec.get("path_to_symlink")
        try:
            if path and _current_platform() == "linux":
                mp = _docker(["volume", "inspect", "-f", "{{.Mountpoint}}",
                              name]).stdout.strip()
                if mp and os.path.isabs(mp):
                    parent = os.path.dirname(path)
                    if parent and not os.path.isdir(parent):
                        os.makedirs(parent)
                    if not os.path.lexists(path):
                        os.symlink(mp, path)
            elif path and not os.path.exists(path):
                os.makedirs(path)
        except OSError as exc:
            debug("Unable to prepare %s: %s" % (path, exc))
    return created


def get_mount_volumes(project, volumes):
    mounts = []
    for spec in volumes or []:
        if _skipped_on_platform(spec):
            continue
        target = spec.get("path_to_mount") or spec.get("target")
        if _current_platform() == "darwin" and spec.get("path_to_symlink"):
            source = spec["path_to_symlink"]
        elif spec.get("name"):
            source = volume_name(project, spec["name"]) if \
                spec.get("external") else spec["name"]
        else:
            source = spec.get("source")
        mounts.append("%s:%s" % (source, target) if target else str(source))
    return mounts


# -- networks ---------------------------------------------------------------

def project_network(project):
    return "%s-network" % get_project_prefix(project)


def create_network(project, name=None):
    name = name or project_network(project)
    result = _docker(["network", "create",
                      "--label", "%s=true" % LABEL_TOOL,
                      "--label", "%s=%s" % (LABEL_PROJECT, project),
                      name])
    if result.return_code == 0:
        return True
    # Already existing networks are fine.
    return "already exists" in (result.stderr + result.stdout).lower()


def connect_network(network, container):
    if _docker(["network", "connect", str(network),
                str(container)]).return_code == 0:
        success("Site connected to %s." % container)
        return True
    raise RuntimeError("There was some error connecting to %s." % container)


def disconnect_network(network, container):
    if _docker(["network", "disconnect", str(network),
                str(container)]).return_code == 0:
        log_write("INFO", "[%s] Disconnected from Docker network of %s"
                  % (network, container))
        debug("[%s] Disconnected from Docker network of %s"
              % (network, container))
        return True
    warning("Error in disconnecting from Docker network of %s" % container)
    return False


def remove_network(network):
    return _docker(["network", "rm", str(network)]).return_code == 0


def network_exists(network):
    return _docker(["network", "inspect", str(network)]).return_code == 0


# -- site operations ----------------------------------------------------------

GLOBAL_PROXY_CONTAINER = "appctl-global-proxy"


def site_volume_specs(site):
    site_dir = os.path.join(get_root_dir(), "sites", str(site))
    return [
        {"name": "htdocs", "path_to_mount": "/var/www/htdocs",
         "path_to_symlink": os.path.join(site_dir, "app", "htdocs")},
        {"name": "config", "path_to_mount": "/etc/appctl",
         "path_to_symlink": os.path.join(site_dir, "config")},
        {"name": "logs", "path_to_mount": "/var/log/appctl",
         "path_to_symlink": os.path.join(site_dir, "logs")},
    ]


def site_create(cmd, args, assoc, runtime):
    site = args[0] if args else assoc.get("slug") or "default"
    project_dir = get_project_dir(runtime)
    files = get_compose_files(project_dir, runtime)
    network = project_network(site)
    create_network(site, network)
    create_volumes(site, site_volume_specs(site))
    boot_container(GLOBAL_PROXY_CONTAINER, project_dir=project_dir,
                   project_name=site)
    if not compose_up(project_dir=project_dir, project_name=site):
        error("Unable to bring up the services of %s." % site)
    try:
        connect_network(network, GLOBAL_PROXY_CONTAINER)
    except RuntimeError as exc:
        error(str(exc))
    services = get_compose_services(project_dir, runtime, files=files)
    service = services[0] if services else "app"
    result = compose_exec(service, "true", project_dir=project_dir,
                          runtime=runtime, project_name=site,
                          passthrough=False)
    if result.return_code:
        debug("Post-create command in %s returned %d"
              % (service, result.return_code))
    add_site(site, project_dir)
    generic_handler(cmd, args, assoc, runtime)


def site_delete(cmd, args, assoc, runtime):
    if not confirm("Are you sure you want to delete the site?", assoc):
        raise Exit(1)
    site = args[0] if args else assoc.get("slug") or "default"
    project_dir = get_project_dir(runtime)
    network = project_network(site)
    disconnect_network(network, GLOBAL_PROXY_CONTAINER)
    compose_down(project_dir=project_dir, project_name=site)
    if network_exists(network):
        remove_network(network)
    remove_site(site)
    generic_handler(cmd, args, assoc, runtime)


def site_config(cmd, args, assoc, runtime):
    project_dir = get_project_dir(runtime)
    files = get_compose_files(project_dir, runtime)
    if assoc.get("services"):
        for name in get_compose_services(project_dir, runtime, files=files,
                                         invoke=True):
            out(name)
        return
    result = _compose(compose_args(files=files) + ["config"], cwd=project_dir)
    if not files:
        if result.return_code:
            sys.stderr.write(result.stderr)
            raise Exit(result.return_code or 1)
        sys.stdout.write(result.stdout)
        return
    out(render_yaml(load_compose_config(files)).rstrip("\n"))


def _site_name(args, assoc):
    for value in (args[0] if args else None, assoc.get("site-name"),
                  assoc.get("slug")):
        if value and value is not True:
            return str(value)
    return "default"


def _services_arg(assoc):
    services = assoc.get("services") or assoc.get("service")
    if not services or services is True:
        return None
    return [s for s in re.split(r"[,\s]+", str(services)) if s]


def site_up(cmd, args, assoc, runtime):
    site = _site_name(args, assoc)
    project_dir = get_project_dir(runtime)
    get_compose_files(project_dir, runtime)
    create_network(site, project_network(site))
    boot_container(GLOBAL_PROXY_CONTAINER, project_dir=project_dir,
                   project_name=site)
    if not compose_up(project_dir=project_dir, services=_services_arg(assoc),
                      project_name=site):
        error("Unable to bring up the services of %s." % site)
    success("Site %s started." % site)


def site_down(cmd, args, assoc, runtime):
    site = _site_name(args, assoc)
    project_dir = get_project_dir(runtime)
    get_compose_files(project_dir, runtime)
    disconnect_network(project_network(site), GLOBAL_PROXY_CONTAINER)
    if not compose_down(project_dir=project_dir, project_name=site):
        error("Unable to bring down the services of %s." % site)
    success("Site %s stopped." % site)


def _site_containers(site, assoc, runtime):
    project_dir = get_project_dir(runtime)
    files = get_compose_files(project_dir, runtime)
    services = _services_arg(assoc) or \
        get_compose_services(project_dir, runtime, files=files)
    prefix = get_project_prefix(site)
    return ["%s_%s_1" % (prefix, s) for s in services]


def _lifecycle(action, verb, past):
    def handler(cmd, args, assoc, runtime):
        if assoc.get("container") and assoc["container"] is not True:
            containers = [str(assoc["container"])]
            label = containers[0]
        else:
            site = _site_name(args, assoc)
            containers = _site_containers(site, assoc, runtime)
            label = site
        failed = [c for c in containers if not action(c)]
        if failed:
            error("Unable to %s %s." % (verb, ", ".join(failed)))
        success("%s %s." % (label, past))
    return handler


def site_exec(cmd, args, assoc, runtime):
    args = list(args)
    site = args.pop(0) if args else _site_name([], assoc)
    project_dir = get_project_dir(runtime)
    files = get_compose_files(project_dir, runtime)
    service = assoc.get("service")
    if not service or service is True:
        services = get_compose_services(project_dir, runtime, files=files)
        service = services[0] if services else "app"
    command = args or [assoc.get("command") or "sh"]
    if len(command) == 1 and isinstance(command[0], str) and \
            " " in command[0]:
        command = command[0]
    shell = assoc.get("shell") if assoc.get("shell") not in (None, True) \
        else "sh"
    user = assoc.get("user") if assoc.get("user") not in (None, True) \
        else runtime.get("user") if runtime.get("user") not in (None, True) \
        else None
    result = compose_exec(service, command, user=user, shell=shell,
                          shell_wrapper=bool(assoc.get("shell-wrapper")),
                          project_dir=project_dir, runtime=runtime,
                          project_name=site, passthrough=True)
    if result.return_code:
        raise Exit(result.return_code if result.return_code > 0 else 1)


def site_start(cmd, args, assoc, runtime):
    if assoc.get("container") and assoc["container"] is not True:
        site = _site_name(args, assoc)
        containers = [str(assoc["container"])]
    else:
        site = _site_name(args, assoc)
        containers = _site_containers(site, assoc, runtime)
    project_dir = get_project_dir(runtime)
    for name in containers:
        if not boot_container(name, project_dir=project_dir,
                              project_name=site):
            error("Unable to start %s." % name)
    success("%s started." % site)


# ---------------------------------------------------------------------------
# Upgrade orchestration: revertable steps, migrations, images, containers
# ---------------------------------------------------------------------------

class UpgradeError(Exception):
    """Upgrade failure. ``user_message`` (if any) is shown on STDERR instead
    of the generic migration error."""

    def __init__(self, msg, user_message=None):
        Exception.__init__(self, msg)
        self.user_message = user_message


UPGRADE_ERROR_MSG = "There was some error while migrating. Please check logs."


def _log_undo_failure(msg):
    """Undo failures are logged (and reported on STDERR); rollback goes on."""
    try:
        warning(msg)
    except Exception:
        log_write("ERROR", msg)


class RevertableSteps(object):
    """Run a sequence of (action, undo) steps; on failure, undo every step
    that started (including the failing one) in reverse order.

    A step fails when its action raises or returns ``False``.  Undo failures
    are logged and the rollback continues; steps without undo are skipped.
    """

    def __init__(self):
        self.steps = []
        self.started = []
        self.failure = None

    def add_step(self, name, action, undo=None):
        self.steps.append((str(name), action, undo))
        return self

    def execute(self):
        self.started = []
        self.failure = None
        for idx, (name, action, _undo) in enumerate(self.steps):
            log_write("INFO", "Executing step: %s" % name)
            self.started.append(idx)
            try:
                result = action()
            except (Exception, Exit) as exc:
                self.failure = exc
                log_write("ERROR", "Step '%s' failed: %s" % (name, exc))
                self.rollback()
                return False
            if result is False:
                self.failure = UpgradeError("Step '%s' failed." % name)
                log_write("ERROR", "Step '%s' failed." % name)
                self.rollback()
                return False
        self.started = []
        return True

    def rollback(self):
        for idx in reversed(self.started):
            name, _action, undo = self.steps[idx]
            if undo is None:
                continue
            log_write("INFO", "Rolling back step: %s" % name)
            try:
                if undo() is False:
                    _log_undo_failure("Rollback of step '%s' failed." % name)
            except (Exception, Exit) as exc:
                _log_undo_failure("Rollback of step '%s' failed: %s"
                                  % (name, exc))
        self.started = []


# -- migrations ---------------------------------------------------------------

MIGRATION_TYPES = ("db", "container")
TOOL_MIGRATION_SOURCE = "appctl"


class MigrationFileNotFound(UpgradeError):
    def __init__(self, path):
        UpgradeError.__init__(self, "Migration file not found: %s" % path,
                              "Migration file not found: %s" % path)
        self.path = path


def get_tool_dir():
    return os.path.dirname(os.path.abspath(__file__))


MIGRATION_TYPE_DIRS = {
    "db": ("db", "database", "databases", "sql", "schema"),
    "container": ("container", "containers", "custom-container",
                  "custom-containers", "custom_container"),
}
MIGRATION_EXTENSIONS = (".py", ".sql", ".sh")


ROOT_WALK_SKIP = ("sites", "services", "db", "cache", "logs", "global",
                  "config", "compose", "node_modules")


def _extension_dirs(base, max_depth=4, skip=()):
    """``(name, dir)`` of extensions below ``base`` holding a ``migrations``
    directory: ``<base>/<ext>``, ``<base>/<vendor>/<ext>``, or deeper (e.g.
    ``<base>/vendor/<vendor>/<ext>``).  ``name`` is the extension path
    relative to ``base``."""
    found = []

    def walk(directory, rel, depth):
        try:
            entries = sorted(os.listdir(directory))
        except OSError:
            return
        for name in entries:
            path = os.path.join(directory, name)
            if name.startswith(".") or name == "migrations" or \
                    (depth == 1 and name in skip) or \
                    not os.path.isdir(path):
                continue
            ident = "%s/%s" % (rel, name) if rel else name
            if os.path.isdir(os.path.join(path, "migrations")):
                found.append((ident, os.path.join(path, "migrations")))
                continue
            if depth < max_depth:
                walk(path, ident, depth + 1)

    if os.path.isdir(base):
        walk(base, "", 1)
    return found


def migration_sources():
    """Ordered (source, migrations_dir) pairs: the tool itself (next to the
    program and in the root directory), then every installed extension
    (``<packages>/<ext>`` or ``<packages>/<vendor>/<ext>``, also accepted
    under ``<root>/extensions``) holding a ``migrations`` directory.  The
    source name of an extension is its path relative to the packages
    directory."""
    sources = [(TOOL_MIGRATION_SOURCE,
                os.path.join(get_tool_dir(), "migrations"))]
    root_migrations = os.path.join(get_root_dir(), "migrations")
    if os.path.realpath(root_migrations) != os.path.realpath(sources[0][1]):
        sources.append((TOOL_MIGRATION_SOURCE, root_migrations))
    for var in ("APPCTL_MIGRATIONS_DIR", "APPCTL_MIGRATIONS_PATH"):
        for directory in (os.environ.get(var) or "").split(os.pathsep):
            if directory and os.path.realpath(directory) not in \
                    [os.path.realpath(d) for _s, d in sources]:
                sources.append((TOOL_MIGRATION_SOURCE, directory))
    seen = set()
    seen_dirs = set(os.path.realpath(d) for _s, d in sources)
    bases = [get_packages_dir()]
    for top in (get_root_dir(), get_tool_dir()):
        for sub in ("packages", "extensions", "vendor", "plugins"):
            bases.append(os.path.join(top, sub))
    # Any other extension installed below the root directory.
    bases.append(get_root_dir())
    done = set()
    for base in bases:
        real = os.path.realpath(base)
        if real in done:
            continue
        done.add(real)
        is_root = real == os.path.realpath(get_root_dir())
        for name, directory in _extension_dirs(
                base, skip=ROOT_WALK_SKIP if is_root else ()):
            if os.path.realpath(directory) in seen_dirs:
                continue
            if name in seen or name == TOOL_MIGRATION_SOURCE:
                continue
            seen.add(name)
            seen_dirs.add(os.path.realpath(directory))
            sources.append((name, directory))
    return sources


def migration_id(source, name):
    """Identity recorded in the migrations table: the artifact name for the
    tool's own migrations, ``<name>@<source>`` for extensions (so
    same-named migrations from different sources stay distinct and the
    identity still sorts by migration name)."""
    if source == TOOL_MIGRATION_SOURCE:
        return name
    return "%s@%s" % (name, source)


def _migration_files(base, migration_type):
    for sub in MIGRATION_TYPE_DIRS.get(migration_type, (migration_type,)):
        directory = os.path.join(base, sub)
        if os.path.isdir(directory):
            for filename in sorted(os.listdir(directory)):
                yield os.path.join(directory, filename)
    if migration_type == "db" and os.path.isdir(base):
        # Database migrations may also sit directly in ``migrations/``.
        for filename in sorted(os.listdir(base)):
            yield os.path.join(base, filename)


def discover_migrations(migration_type="db"):
    """Pending migrations of ``migration_type`` as a sorted list of dicts.

    Convention: ``<source migrations dir>/<type>/<name>.py`` (or ``.sql``)
    where ``name`` usually starts with a ``YYYYMMDDHHMMSS_`` timestamp.
    Pending migrations are ordered by ascending identity (migration name,
    then source); already applied migrations are excluded.
    """
    applied = set(get_applied_migrations(migration_type))
    found = []
    ids = set()
    for source, base in migration_sources():
        for path in _migration_files(base, migration_type):
            filename = os.path.basename(path)
            stem, ext = os.path.splitext(filename)
            if ext not in MIGRATION_EXTENSIONS:
                if not ext and os.path.isfile(path) and \
                        os.access(path, os.X_OK) and \
                        not filename.startswith((".", "_")):
                    stem = filename
                else:
                    continue
            if stem.startswith((".", "_")) or stem.endswith(".down"):
                continue
            # Broken links are kept: loading them reports the missing file.
            if not (os.path.isfile(path) or os.path.islink(path)):
                continue
            ident = migration_id(source, stem)
            if ident in ids:
                continue
            ids.add(ident)
            if applied & set([ident, stem, filename, "%s:%s" % (source, stem),
                              "%s/%s" % (source, stem)]):
                continue
            found.append(dict(id=ident, name=stem, source=source, path=path,
                              type=migration_type, ext=ext))
    found.sort(key=lambda m: (m["id"], m["path"]))
    return found


def _call_migration(func, migration):
    """Call ``up``/``down`` passing the database connection and/or the
    migration description when the callable accepts them."""
    import inspect
    try:
        params = [p for p in inspect.signature(func).parameters.values()
                  if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
                  and p.default is p.empty]
    except (TypeError, ValueError):
        params = []
    args = [db(), migration][:len(params)]
    return func(*args)


def _load_sql_migration(migration, text):
    parts = re.split(r"(?im)^\s*--\s*(up|down)\s*:?\s*$", text)
    up_sql, down_sql = text, None
    if len(parts) > 1:
        up_sql, down_sql = parts[0], ""
        for i in range(1, len(parts) - 1, 2):
            if parts[i].lower() == "up":
                up_sql += parts[i + 1]
            else:
                down_sql += parts[i + 1]
    down_path = os.path.splitext(migration["path"])[0] + ".down.sql"
    if down_sql is None and os.path.isfile(down_path):
        with open(down_path) as fh:
            down_sql = fh.read()

    def up():
        db().executescript(up_sql)

    def down():
        db().executescript(down_sql)

    return up, (down if down_sql and down_sql.strip() else None)


def _defines_up(code):
    """Whether a compiled migration defines ``up`` (function or method)."""
    for const in code.co_consts:
        if hasattr(const, "co_name"):
            if const.co_name == "up" or _defines_up(const):
                return True
    return "up" in code.co_names


def _load_script_migration(migration, python=False):
    """Executable/shell migrations: run with ``up`` (or ``down``)."""
    path = migration["path"]

    def run(direction):
        if python:
            command = [sys.executable, path, direction]
        elif os.access(path, os.X_OK):
            command = [path, direction]
        else:
            command = ["/bin/sh", path, direction]
        env = dict(os.environ, APPCTL_DB_PATH=get_db_path(),
                   APPCTL_MIGRATION=migration["id"],
                   APPCTL_MIGRATION_TYPE=migration["type"],
                   APPCTL_MIGRATION_DIRECTION=direction)
        result = run_process(command, cwd=os.path.dirname(path), env=env)
        if result.stdout:
            log_write("INFO", result.stdout.rstrip("\n"))
        if result.return_code:
            raise UpgradeError("Migration %s failed (%s): %s"
                               % (migration["id"], direction,
                                  result.stderr.strip()))
        return True

    return (lambda: run("up")), (lambda: run("down"))


def load_migration(migration):
    """Load a migration artifact from the source that discovered it and
    return its (up, down) callables."""
    path = migration["path"]
    if not os.path.isfile(path):
        raise MigrationFileNotFound(path)
    with open(path) as fh:
        text = fh.read()
    if migration.get("ext") == ".sql":
        return _load_sql_migration(migration, text)
    if migration.get("ext") != ".py":
        return _load_script_migration(migration)
    code = compile(text, path, "exec")
    if not _defines_up(code):
        # Plain script: executed as a separate process (``up``/``down``).
        return _load_script_migration(migration, python=True)
    ns = _user_namespace(path)
    base_names = set(ns)
    ns["migration"] = migration
    ns["__name__"] = "appctl_migration_%s" % re.sub(r"\W", "_",
                                                     migration["id"])
    exec(code, ns)
    target = ns.get("Migration")
    if target is None and not callable(ns.get("up")):
        # Any class defined by the artifact providing up().
        for key in list(ns):
            value = ns[key]
            if key not in base_names and isinstance(value, type) and \
                    callable(getattr(value, "up", None)):
                target = value
                break
    if isinstance(target, type):
        target = target()
    up = getattr(target, "up", None) if target is not None else None
    down = getattr(target, "down", None) if target is not None else None
    if up is None:
        up, down = ns.get("up"), ns.get("down")
    if not callable(up):
        raise UpgradeError("Migration %s does not define up()."
                           % migration["id"])
    down = down if callable(down) else None
    return (lambda: _call_migration(up, migration),
            (lambda: _call_migration(down, migration)) if down else None)


def _rollback_migrations(completed):
    for migration, down in reversed(completed):
        log_write("INFO", "Reverting migration: %s" % migration["id"])
        try:
            if down is not None:
                down()
        except (Exception, Exit) as exc:
            _log_undo_failure("Error while reverting migration %s: %s"
                              % (migration["id"], exc))
        try:
            remove_migration(migration["id"], migration["type"])
        except Exception as exc:
            log_write("ERROR", "Unable to remove migration record %s: %s"
                      % (migration["id"], exc))
    del completed[:]


def execute_migrations(pending, completed):
    """Run ``pending`` sequentially; successful ones are recorded and
    appended to ``completed``.  On failure the batch is rolled back in
    reverse order (records removed) and the error re-raised."""
    for migration in pending:
        log_write("INFO", "Running migration: %s" % migration["id"])
        try:
            up, down = load_migration(migration)
            if up() is False:
                raise UpgradeError("Migration %s failed." % migration["id"])
        except (Exception, Exit) as exc:
            log_write("ERROR", "Migration %s failed: %s"
                      % (migration["id"], exc))
            _rollback_migrations(completed)
            if isinstance(exc, UpgradeError):
                raise
            raise UpgradeError("Migration %s failed: %s"
                               % (migration["id"], exc))
        add_migration(migration["id"], migration["type"])
        completed.append((migration, down))
    return completed


def _migration_step(steps, migration_type):
    completed = []

    def action():
        pending = discover_migrations(migration_type)
        if pending:
            execute_migrations(pending, completed)

    steps.add_step("%s migrations" % migration_type, action,
                   lambda: _rollback_migrations(completed))


# -- images -------------------------------------------------------------------

IMAGE_VERSIONS = {
    "appctl/global-proxy": "v1.0.0",
    "appctl/global-db": "v1.0.0",
    "appctl/global-cache": "v1.0.0",
    "appctl/php": "v1.0.0",
    "appctl/nginx": "v1.0.0",
}

GLOBAL_SERVICES = (
    # (compose service, container name, image)
    ("global-proxy", GLOBAL_PROXY_CONTAINER, "appctl/global-proxy"),
    ("global-db", "appctl-global-db", "appctl/global-db"),
    ("global-cache", "appctl-global-cache", "appctl/global-cache"),
)
GLOBAL_PROJECT = "appctl"
GLOBAL_NETWORK = "appctl-global-network"
BACKUP_SUFFIX = "-appctl-backup"


def img_versions_files():
    """Target image version files: next to the tool, then in the root
    directory (later files override earlier ones)."""
    found = []
    for directory in (get_tool_dir(), get_root_dir()):
        path = os.path.join(directory, "img-versions.json")
        if os.path.isfile(path) and os.path.realpath(path) not in \
                [os.path.realpath(p) for p in found]:
            found.append(path)
    return found


def get_target_image_versions():
    """Target image tags (optionally overridden by img-versions.json next to
    the tool)."""
    versions = dict(IMAGE_VERSIONS)
    for path in img_versions_files():
        try:
            with open(path) as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                if os.path.dirname(os.path.abspath(path)) == \
                        os.path.abspath(get_root_dir()):
                    # Root-level file: the authoritative target list.
                    versions = {}
                versions.update((str(k), str(v)) for k, v in data.items())
        except (IOError, OSError, ValueError) as exc:
            log_write("ERROR", "Unable to read %s: %s" % (path, exc))
    return versions


def get_changed_images():
    """{image: (observed_tag_or_None, target_tag)} for images whose recorded
    tag differs (exact string comparison) from the target."""
    changed = {}
    for image, tag in sorted(get_target_image_versions().items()):
        observed = get_option(image, None)
        if observed != tag:
            changed[image] = (observed, tag)
    return changed


def split_image(ref):
    ref = str(ref)
    slash = ref.rfind("/")
    colon = ref.rfind(":")
    if colon > slash:
        return ref[:colon], ref[colon + 1:]
    return ref, None


def pull_images(changed):
    for image in sorted(changed):
        ref = "%s:%s" % (image, changed[image][1])
        log_write("INFO", "Pulling image: %s" % ref)
        if _docker(["pull", ref]).return_code:
            msg = "Unable to pull %s. Please check logs for more details." \
                % image
            raise UpgradeError(msg, msg)


# -- file helpers ---------------------------------------------------------------

def _read_file(path):
    if not os.path.isfile(path):
        return None
    with open(path) as fh:
        return fh.read()


def _restore_file(path, content):
    if content is None:
        if os.path.lexists(path):
            os.remove(path)
        return
    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
        os.makedirs(directory)
    with open(path, "w") as fh:
        fh.write(content)


# -- global containers ----------------------------------------------------------

def global_compose_path():
    return os.path.join(get_root_dir(), "global", "docker-compose.yml")


def render_global_compose(tags):
    data = {"services": {}, "networks": {"default": {
        "name": GLOBAL_NETWORK,
        "labels": {LABEL_TOOL: "true"}}}}
    for service, container, image in GLOBAL_SERVICES:
        data["services"][service] = {
            "image": "%s:%s" % (image, tags[image]),
            "container_name": container,
            "restart": "always",
            "labels": {LABEL_TOOL: "true"},
        }
    return render_yaml(data)


def _global_compose(args):
    path = global_compose_path()
    return _compose(["-f", path, "-p", GLOBAL_PROJECT] + list(args),
                    cwd=os.path.dirname(path))


def add_global_upgrade_steps(steps, changed, backups):
    targets = get_target_image_versions()
    affected = [s for s in GLOBAL_SERVICES if s[2] in changed]
    if not affected:
        return
    path = global_compose_path()
    saved = {}

    def write_compose():
        if not any(container_status(c) for _s, c, _i in affected):
            # Nothing deployed yet: containers get created on demand.
            saved["skipped"] = True
            return True
        saved["content"] = _read_file(path)
        saved["dir_existed"] = os.path.isdir(os.path.dirname(path))
        tags = {}
        for _s, _c, image in GLOBAL_SERVICES:
            tags[image] = targets.get(image) if image in changed else \
                (get_option(image, None) or targets.get(image) or "latest")
        _restore_file(path, render_global_compose(tags))

    def restore_compose():
        if saved.get("skipped"):
            return True
        _restore_file(path, saved.get("content"))
        directory = os.path.dirname(path)
        if not saved.get("dir_existed", True) and os.path.isdir(directory) \
                and not os.listdir(directory):
            os.rmdir(directory)

    steps.add_step("write global compose file", write_compose,
                   restore_compose)
    for service, container, image in affected:
        steps.add_step("upgrade global container %s" % container,
                       *_global_replace_step(service, container, backups))


def _global_replace_step(service, container, backups):
    state = {}

    def action():
        status = container_status(container)
        state["status"] = status
        if not status:
            return True     # not running: will be created on demand
        backup = container + BACKUP_SUFFIX
        if _docker(["rm", "-f", backup]).return_code == 0:
            pass
        if status == "running" and not stop_container(container):
            raise UpgradeError("Unable to stop %s." % container)
        state["stopped"] = status == "running"
        if _docker(["rename", container, backup]).return_code:
            raise UpgradeError("Unable to back up %s." % container)
        state["backup"] = backup
        if _global_compose(["up", "-d", "--no-deps", service]).return_code:
            raise UpgradeError("Unable to upgrade %s." % container)
        backups.append(backup)
        return True

    def undo():
        if not state.get("status"):
            return True
        ok = True
        backup = state.get("backup")
        if backup:
            _docker(["rm", "-f", container])
            ok = _docker(["rename", backup, container]).return_code == 0
            if backup in backups:
                backups.remove(backup)
        if state.get("stopped"):
            ok = start_container(container) and ok
        return ok

    return action, undo


# -- per-project containers -------------------------------------------------------

def _rewrite_images(content, changed):
    def repl(match):
        name, _tag = split_image(match.group(3))
        if name in changed:
            return "%s%s%s:%s%s" % (match.group(1), match.group(2), name,
                                     changed[name][1], match.group(4))
        return match.group(0)
    return re.sub(r"(?m)^(\s*image:\s*)(['\"]?)([^\s'\"#]+)(['\"]?)",
                  repl, content)


def project_changed_images(project_dir, changed):
    files = get_compose_files(project_dir, {})
    if not files:
        return files, []
    try:
        services = load_compose_config(files).get("services") or {}
    except Exception:
        services = {}
    images = []
    if isinstance(services, dict):
        for spec in services.values():
            if isinstance(spec, dict) and spec.get("image"):
                name, _tag = split_image(spec["image"])
                if name in changed and name not in images:
                    images.append(name)
    return files, images


def add_project_upgrade_steps(steps, changed):
    for site in get_sites():
        project_dir = site["site_fs_path"]
        if not os.path.isdir(project_dir):
            log_write("INFO", "Skipping %s: %s does not exist."
                      % (site["site_url"], project_dir))
            continue
        files, images = project_changed_images(project_dir, changed)
        if not images:
            continue
        steps.add_step("upgrade containers of %s" % site["site_url"],
                       *_project_replace_step(site["site_url"], project_dir,
                                              files, changed))


def _project_replace_step(site, project_dir, files, changed):
    saved = {}

    def up():
        args = compose_args(files=files, project_name=site) + \
            ["up", "-d", "--remove-orphans"]
        return _compose(args, cwd=project_dir).return_code == 0

    def action():
        for path in files:
            content = _read_file(path)
            saved[path] = content
            updated = _rewrite_images(content or "", changed)
            if updated != content:
                _restore_file(path, updated)
        if not up():
            raise UpgradeError("Unable to upgrade containers of %s." % site)
        return True

    def undo():
        for path, content in saved.items():
            _restore_file(path, content)
        return up()

    return action, undo


# -- compose tool ------------------------------------------------------------------

MIN_COMPOSE_VERSION = "2.0.0"
TARGET_COMPOSE_VERSION = "2.29.7"


def parse_semver(text):
    text = str(text or "").strip()
    match = re.match(r"^(?:[\w-]+ )*?(?:version )?v?(\d+)\.(\d+)(?:\.(\d+))?\b",
                     text, re.I)
    if not match:
        return None
    return tuple(int(g or 0) for g in match.groups())


def get_compose_version(binary=None):
    command = [binary] if binary else _compose_bin()
    result = run_process(command + ["version", "--short"])
    if result.return_code:
        return None
    return parse_semver(result.stdout)


def _compose_download_url():
    url = os.environ.get("APPCTL_COMPOSE_URL")
    if url:
        return url
    import platform
    system = platform.system().lower()
    machine = platform.machine().lower()
    machine = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    return ("https://github.com/docker/compose/releases/download/v%s/"
            "docker-compose-%s-%s" % (TARGET_COMPOSE_VERSION, system, machine))


def _download(url, dest):
    if os.path.isfile(url):
        import shutil
        shutil.copyfile(url, dest)
        return
    if url.startswith("file://") and os.path.isfile(url[7:]):
        import shutil
        shutil.copyfile(url[7:], dest)
        return
    from urllib.request import urlopen
    resp = urlopen(url, timeout=30)
    try:
        with open(dest, "wb") as fh:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                fh.write(chunk)
    finally:
        resp.close()


def upgrade_compose_tool():
    """Replace the standalone compose binary when below the minimum version.
    The previous binary is restored when anything fails.  Returns True when
    nothing needed changing or the upgrade succeeded."""
    import shutil
    binary = shutil.which("docker-compose")
    if not binary:
        return True
    current = get_compose_version(binary)
    if current is None or current >= parse_semver(MIN_COMPOSE_VERSION):
        return True
    binary = os.path.realpath(binary)
    backup = binary + BACKUP_SUFFIX
    tmp = binary + ".appctl-download"
    steps = RevertableSteps()

    def backup_action():
        shutil.copy2(binary, backup)

    def backup_undo():
        if os.path.exists(backup):
            os.remove(backup)

    def replace_action():
        _download(_compose_download_url(), tmp)
        os.chmod(tmp, 0o755)
        os.replace(tmp, binary)
        new = get_compose_version(binary)
        if new is None or new < parse_semver(MIN_COMPOSE_VERSION):
            raise UpgradeError("Downloaded compose tool is not usable.")

    def replace_undo():
        if os.path.exists(tmp):
            os.remove(tmp)
        if os.path.exists(backup):
            shutil.copy2(backup, binary)

    steps.add_step("back up compose tool", backup_action, backup_undo)
    steps.add_step("replace compose tool", replace_action, replace_undo)
    if not steps.execute():
        warning("Unable to upgrade the compose tool. Keeping the existing "
                "version.")
        return False
    try:
        os.remove(backup)
    except OSError:
        pass
    return True


# -- disk space ----------------------------------------------------------------------

MIN_DISK_SPACE = 5 * 1024 * 1024 * 1024
DISK_SPACE_MSG = "Not enough disk space: minimum 5GB disk space is " \
    "required to run the upgrade. Please free up some space and try again."


def _free_space(path):
    import shutil
    path = os.path.abspath(path)
    while not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return shutil.disk_usage(path).free


def get_runtime_data_root():
    if not _runtime_bin():
        return None
    result = _docker(["info", "--format", "{{.DockerRootDir}}"])
    root = _parse_data_root(result.stdout) if result.return_code == 0 \
        else None
    if root:
        return root
    result = _docker(["info"])
    if result.return_code == 0:
        return _parse_data_root(result.stdout)
    return None


def _parse_data_root(text):
    text = (text or "").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            for key in ("DockerRootDir", "docker_root_dir", "RootDir"):
                if isinstance(data.get(key), str) and \
                        os.path.isabs(data[key]):
                    return data[key]
        elif isinstance(data, str) and os.path.isabs(data):
            return data
    except ValueError:
        pass
    for line in text.splitlines():
        m = re.match(r"^\s*(?:docker\s*)?root\s*dir\s*[:=]\s*(\S.*)$",
                     line, re.I)
        if m and os.path.isabs(m.group(1).strip().strip("'\"")):
            return m.group(1).strip().strip("'\"")
    for line in reversed(text.splitlines()):
        line = line.strip().strip("'\"")
        if line and os.path.isabs(line) and " " not in line:
            return line
    return None


def _df_free_space(path):
    """Free bytes reported by ``df`` for ``path`` (None when unavailable)."""
    import shutil
    if not shutil.which("df"):
        return None
    try:
        result = run_process(["df", "-Pk", path])
    except Exception:
        return None
    if result.return_code:
        return None
    lines = [l for l in result.stdout.splitlines() if l.strip()]
    if not lines:
        return None
    header = lines[0].split()
    unit = 1024
    col = None
    for idx, name in enumerate(header):
        low = name.lower()
        if low.startswith("avail"):
            col = idx
        m = re.match(r"^(\d+)([kmg]?)(?:b|i)?-?blocks$", low)
        if m:
            unit = int(m.group(1)) * {"": 1, "k": 1024, "m": 1024 ** 2,
                                      "g": 1024 ** 3}[m.group(2)]
    fields = lines[-1].split()
    if len(lines) == 1 and len(fields) == 1:
        value = fields[0]
    elif len(lines) > 1 and col is not None and col < len(fields):
        value = fields[col]
    elif len(lines) > 1 and len(fields) >= 4:
        value = fields[3]
    else:
        return None
    m = re.match(r"^(\d+)$", value)
    if not m:
        return None
    return int(m.group(1)) * unit


SYSTEM_BIN_DIRS = ("/bin", "/sbin", "/usr/bin", "/usr/sbin",
                   "/usr/local/bin", "/usr/local/sbin", "/opt/homebrew/bin")


def _custom_df():
    """True when ``df`` resolves outside the standard system directories
    (e.g. a site-provided wrapper), in which case its report wins."""
    import shutil
    found = shutil.which("df")
    if not found:
        return False
    directory = os.path.dirname(os.path.abspath(found))
    return directory not in SYSTEM_BIN_DIRS


def _available_space(path):
    """Free space of the filesystem holding ``path`` (or its closest
    existing ancestor)."""
    probe = os.path.abspath(path)
    while not os.path.exists(probe) and os.path.dirname(probe) != probe:
        probe = os.path.dirname(probe)
    if _custom_df():
        for candidate in ([os.path.abspath(path), probe]
                          if probe != os.path.abspath(path) else [probe]):
            value = _df_free_space(candidate)
            if value is not None:
                return value
    try:
        return _free_space(path)
    except OSError as exc:
        log_write("ERROR", "Unable to check free space of %s: %s"
                  % (path, exc))
    return _df_free_space(probe)


def check_disk_space():
    required = MIN_DISK_SPACE
    override = os.environ.get("APPCTL_MIN_DISK_SPACE")
    if override and override.isdigit():
        required = int(override)
    paths = [get_root_dir()]
    data_root = get_runtime_data_root()
    if data_root:
        paths.append(data_root)
    for path in paths:
        free = _available_space(path)
        if free is None:
            continue
        if free < required:
            log_write("ERROR", "Not enough free space on %s (%d bytes)."
                      % (path, free))
            error(DISK_SPACE_MSG)


# -- cleanup ---------------------------------------------------------------------------

def prune_old_images(changed):
    for image in sorted(changed):
        old = changed[image][0]
        if old and old != changed[image][1]:
            result = _docker(["rmi", "%s:%s" % (image, old)])
            if result.return_code:
                log_write("WARNING", "Unable to remove %s:%s" % (image, old))
    result = _docker(["image", "prune", "-f", "--filter",
                      "label=%s" % LABEL_TOOL])
    if result.return_code:
        log_write("WARNING", "Unable to prune old images.")


def prune_old_networks():
    result = _docker(["network", "prune", "-f", "--filter",
                      "label=%s" % LABEL_TOOL])
    if result.return_code:
        log_write("WARNING", "Unable to prune old networks.")


def _cleanup(changed, backups):
    for task in ([lambda b=b: _docker(["rm", "-f", b]) for b in backups] +
                 [lambda: prune_old_images(changed), prune_old_networks]):
        try:
            task()
        except (Exception, Exit) as exc:
            log_write("WARNING", "Cleanup failed: %s" % exc)


# -- orchestrator ------------------------------------------------------------------------

def _option_snapshot(keys):
    return dict((k, get_option(k, None)) for k in keys)


def _restore_options(snapshot):
    for key, value in snapshot.items():
        if value is None:
            delete_option(key)
        else:
            set_option(key, value)


def _fail_upgrade(steps):
    exc = steps.failure
    if exc is not None:
        import traceback
        log_write("ERROR", "".join(traceback.format_exception(
            type(exc), exc, exc.__traceback__)).rstrip())
    message = getattr(exc, "user_message", None)
    if isinstance(exc, Exit):
        raise Exit(exc.code or 1)
    if message and message != UPGRADE_ERROR_MSG:
        try:
            error(message)
        except Exit:
            pass
    error(UPGRADE_ERROR_MSG)


def _pending_migrations():
    for migration_type in MIGRATION_TYPES:
        if discover_migrations(migration_type):
            return True
    return False


def _explicit_img_versions():
    path = os.path.join(get_root_dir(), "img-versions.json")
    return os.path.isfile(path)


def maybe_upgrade(runtime=None):
    """Run migrations and container upgrades when the tool version changed
    or when migrations are pending.  A fresh install (no recorded version)
    with nothing pending only records the current version."""
    stored = get_option("version", None)
    if stored is not None and compare_versions(stored, VERSION) > 0:
        # Older binary than the stored data: never migrate backwards.
        return
    pending = _pending_migrations()
    if stored is None and not pending and _explicit_img_versions() and \
            _runtime_bin() and get_changed_images():
        pending = True
    if not pending and stored in (None, VERSION):
        if stored is None:
            set_option("version", VERSION)
        return
    # Images and containers are only touched on a real version change; a
    # fresh install (nothing deployed yet) or pending migrations alone only
    # run the migrations.
    run_upgrade(containers=(stored is not None and stored != VERSION) or
                (stored is None and _explicit_img_versions()))


def run_upgrade(containers=True):
    check_disk_space()
    log_write("INFO", "Upgrading from %s to %s"
              % (get_option("version", None), VERSION))
    has_runtime = bool(_runtime_bin()) and containers
    if has_runtime:
        try:
            upgrade_compose_tool()
        except (Exception, Exit) as exc:
            log_write("ERROR", "Compose tool upgrade failed: %s" % exc)
    changed = get_changed_images() if has_runtime else {}
    backups = []
    snapshot = _option_snapshot(["version"] + sorted(changed))
    steps = RevertableSteps()
    _migration_step(steps, "db")
    _migration_step(steps, "container")
    if has_runtime:
        steps.add_step("pull images", lambda: pull_images(changed))
        add_global_upgrade_steps(steps, changed, backups)
        add_project_upgrade_steps(steps, changed)

    def finalize():
        for image in sorted(changed):
            set_option(image, changed[image][1])
        set_option("version", VERSION)

    steps.add_step("save versions", finalize,
                   lambda: _restore_options(snapshot))
    if not steps.execute():
        _fail_upgrade(steps)
    if has_runtime:
        _cleanup(changed, backups)
    return True


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    argv = list(argv)
    prescan_state(argv)
    if not is_completion(argv):
        log_start(argv)
    try:
        try:
            load_environment()
            config = CONTEXT.get("config") or {}
            if "color" in config and STATE["color"] == "auto":
                STATE["color"] = config["color"]
            prescan_state(argv)
            if not is_completion(argv):
                db()
                get_cache().clean()
            alias, argv = extract_alias(argv)
            if alias:
                return run_alias(alias, argv)
            return run_command(argv)
        except Exit as exc:
            return exc.code
    finally:
        db_close()
        _flush()
        log_stop()


def _user_namespace(filename):
    module = sys.modules.get("appctl") or sys.modules.get(__name__)
    ns = dict(module.__dict__ if module is not None else globals())
    ns.update(__name__="__appctl_require__", __file__=filename,
              appctl=module)
    ns.pop("__builtins__", None)
    return ns


def load_requires(runtime):
    requires = runtime.get("require") or []
    if not isinstance(requires, list):
        requires = [requires]
    for path in requires:
        path = os.path.abspath(os.path.expanduser(str(path)))
        if not os.path.isfile(path):
            error("Required file '%s' doesn't exist." % os.path.basename(path))
        debug("Required file from config: %s" % path, runtime, "bootstrap")
        with open(path) as fh:
            code = compile(fh.read(), path, "exec")
        exec(code, _user_namespace(path))
    codes = runtime.get("exec") or []
    if not isinstance(codes, list):
        codes = [codes]
    for snippet in codes:
        exec(compile(str(snippet), "<exec>", "exec"),
             _user_namespace("<exec>"))


def check_requirements():
    """Non-halting runtime requirements check (container engine).

    Executed through the detailed process API so the command, its output
    and its return code are logged at debug level; an exit code of -1
    triggers the signal handling warning.
    """
    code = run_process("%s ps" % CONTAINER_RUNTIME).return_code
    ensure_container_runtime()
    if code == 255:
        # exit(-1) as reported by the shell (unsigned 8-bit status).
        _signal_warning()
    return code == 0


def run_command(argv, alias_params=None):
    root = build_tree()
    try:
        argv = rewrite_args(argv)
        positionals, assoc_list, cli_runtime = split_args(argv)
        runtime = dict(CONTEXT.get("config") or {})
        runtime.update(alias_params or {})
        runtime.update(cli_runtime)
        if "no-color" in cli_runtime:
            runtime["color"] = False
        STATE.update(color=runtime.get("color", "auto"),
                     quiet=not _falsy(runtime.get("quiet")),
                     debug=runtime.get("debug", False))
        debug("Using global config: %s"
              % (CONTEXT.get("global_path") or "none"), runtime, "bootstrap")
        debug("Using project config: %s"
              % (CONTEXT.get("project_path") or "none"), runtime, "bootstrap")
        debug("Packages directory: %s" % get_packages_dir(), runtime,
              "bootstrap")
        ssh = runtime.get("ssh")
        if ssh and isinstance(ssh, str) and alias_params is None:
            remote = dict((k, runtime[k]) for k in
                          ("ssh", "path", "url", "user", "http", "proxyjump",
                           "key") if runtime.get(k))
            forward = [a for a in argv if not re.match(
                r"^--(ssh|path|url|user|http)(=|$)", a)]
            code = run_remote(remote, forward)
            raise Exit(code)
        RUNTIME.clear()
        RUNTIME.update(runtime)
        ASSOC_ORDER[:] = list(assoc_list)
        if positionals:
            cmd, rest = resolve(root, positionals,
                                disabled=runtime.get("disabled_commands"))
        else:
            cmd, rest = root, []
        path = cmd.path.split()
        family = path[0] if path else "help"
        sub = path[:2]
        completion = sub == ["cli", "completions"]
        if not completion and sub != ["cli", "has-command"]:
            check_version_mismatch(family)
        args = assoc = None
        if cmd.handler is not None:
            args, assoc = validate_and_prepare(cmd, rest, assoc_list)
        elif rest:
            # Unreachable: resolve() errors on unknown subcommands.
            error("Too many positional arguments: " + " ".join(rest))
        if family not in CLI_EXEMPT_FAMILIES and cmd is not root and \
                (family in HALTING_FAMILIES or cmd.path in CONTAINER_COMMANDS):
            check_system_requirements()
        elif family not in CLI_EXEMPT_FAMILIES and cmd is not root:
            # Non-halting probe (logged through the detailed process API);
            # only a missing container runtime is fatal here.
            check_requirements()
        elif family == "cli" and sub not in (["cli", "completions"],
                                             ["cli", "has-command"]):
            # Non-halting: the probe is still executed (and logged) through
            # the detailed process API.
            if _runtime_bin():
                check_requirements()
            else:
                run_process("%s ps" % CONTAINER_RUNTIME)
        if not completion:
            if is_machine_output(path, assoc_list):
                setup_channel = None
            elif first_run_on_stdout(cmd, path, assoc_list):
                setup_channel = "stdout"
            else:
                setup_channel = None
            startup_upgrade(runtime, setup_channel=setup_channel)
            auto_update_check(path)
        load_requires(runtime)
        if cmd is root:
            show_help(root)
            return 0
        if cmd.handler is None:
            show_composite_usage(cmd)
            return 0
        debug("Running command: %s" % cmd.path, runtime, "commands")
        RUNTIME.clear()
        RUNTIME.update(runtime)
        cmd.handler(cmd, args, assoc, runtime)
        return 0
    except Exit as exc:
        return exc.code


if __name__ == "__main__":
    sys.modules.setdefault("appctl", sys.modules[__name__])
    sys.exit(main())
