#!/usr/bin/env python3
"""appctl - hierarchical command-line dispatcher."""

import os
import re
import sys

VERSION = "1.0.0"
PROG = "appctl"


import json
import time

START_TIME = time.time()


class CommandError(Exception):
    """Fatal error: message printed to STDERR as 'Error: <msg>'.

    ``code`` is the exit code (default 1). ``sensitive`` errors carry
    user-supplied material that must never be persisted to disk.
    """

    def __init__(self, msg, code=1, sensitive=False):
        Exception.__init__(self, msg)
        self.code = code
        self.sensitive = sensitive


class SynopsisError(ValueError):
    """Raised when a synopsis contains a malformed token."""


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

class Runtime:
    quiet = False
    debug = False          # False, True (all groups) or a group name
    color = False
    config = None
    sensitive_output = False   # informational output must not be logged
    yes = False
    runtime_args = None        # global flags of this invocation
    assoc_order = None         # (key, value) command arguments in command-line order


COLORS = {
    "Error": "\033[1;31m",
    "Warning": "\033[1;33m",
    "Success": "\033[1;32m",
    "Debug": "\033[1;34m",
}
RESET = "\033[0m"


def auto_color():
    try:
        tty = sys.stdout.isatty()
    except (AttributeError, ValueError):
        tty = False
    return bool(tty) and os.name != "nt" and not sys.platform.startswith("win")


def resolve_color(value):
    """Turn a --[no-]color / config value into a boolean."""
    if value is True or value is False:
        return value
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("1", "true", "yes", "on", "always"):
            return True
        if v in ("0", "false", "no", "off", "never"):
            return False
    if isinstance(value, int):
        return bool(value)
    return auto_color()


def colorize_prefix(prefix, kind):
    if Runtime.color:
        return "%s%s%s" % (COLORS[kind], prefix, RESET)
    return prefix


# -- file logging -----------------------------------------------------------

class Log:
    enabled = True
    started = False
    failed = False

    @staticmethod
    def path():
        return os.path.join(root_dir(), "logs", "appctl.log")


def utc_timestamp():
    t = time.time()
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".%03dZ" % int((t % 1) * 1000)


LOG_DELIMITER = "=" * 80


def log_write(level, msg):
    if not Log.enabled or Log.failed:
        return
    try:
        path = Log.path()
        d = os.path.dirname(path)
        if not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        ts = utc_timestamp()
        lines = []
        if not Log.started:
            lines.append(LOG_DELIMITER)
            Log.started = True
        for line in (str(msg).split("\n") if msg != "" else [""]):
            lines.append("[%s] %s: %s" % (ts, level, line))
        with open(path, "a") as fh:
            fh.write("\n".join(lines) + "\n")
    except OSError:
        Log.failed = True


def log_start():
    if not Log.started:
        log_write("INFO", "Invocation started (%s %s, pid %d)" % (PROG, VERSION, os.getpid()))


# -- message categories -----------------------------------------------------

def out(msg="", sensitive=False):
    """Informational output: STDOUT + log file; suppressed by --quiet."""
    if Runtime.quiet:
        return
    sys.stdout.write(str(msg) + "\n")
    if not (sensitive or Runtime.sensitive_output):
        log_write("INFO", msg)


def success(msg):
    if Runtime.quiet:
        return
    sys.stdout.write("%s %s\n" % (colorize_prefix("Success:", "Success"), msg))


def warning(msg):
    sys.stderr.write("%s %s\n" % (colorize_prefix("Warning:", "Warning"), msg))
    log_write("WARNING", msg)


def debug(msg, group=None):
    active = Runtime.debug
    if active is False or active is None:
        return
    if active is not True and group != active:
        return
    label = "Debug (%s):" % group if group else "Debug:"
    elapsed = "(%.3fs)" % (time.time() - START_TIME)
    sys.stderr.write("%s %s %s\n" % (colorize_prefix(label, "Debug"), msg, elapsed))
    log_write("DEBUG", ("(%s) %s %s" % (group, msg, elapsed)) if group else
              ("%s %s" % (msg, elapsed)))


def box_lines(lines):
    width = max(len(l) for l in lines) if lines else 0
    border = "+" + "-" * (width + 2) + "+"
    body = ["| %-*s |" % (width, l) for l in lines]
    return [border] + body + [border]


def emit_error(msg, sensitive=False):
    """Write an error (without exiting). Multi-line errors get a highlighted box."""
    msg = str(msg)
    lines = msg.split("\n")
    prefix = colorize_prefix("Error:", "Error")
    if len(lines) > 1:
        sys.stderr.write("%s %s\n" % (prefix, lines[0]))
        boxed = box_lines(lines[1:])
        if Runtime.color:
            boxed = ["\033[41;37m%s%s" % (b, RESET) for b in boxed]
        sys.stderr.write("\n".join(boxed) + "\n")
    else:
        sys.stderr.write("%s %s\n" % (prefix, msg))
    if sensitive:
        log_write("ERROR", "[sensitive error details redacted]")
    else:
        log_write("ERROR", msg)


def error(msg, code=1, sensitive=False):
    raise CommandError(msg, code=code, sensitive=sensitive)


# -- user input -------------------------------------------------------------

def _stdin_ready(timeout):
    stdin = sys.stdin
    if stdin is None:
        return False
    try:
        if stdin.isatty():
            return True
    except (AttributeError, ValueError):
        return False
    try:
        import select
        r, _, _ = select.select([stdin], [], [], timeout)
        return bool(r)
    except (OSError, ValueError, TypeError):
        return True


def prompt(question):
    """Display question, read one line from STDIN, return it lowercased and trimmed."""
    sys.stdout.write(question)
    sys.stdout.flush()
    if not _stdin_ready(5.0):
        line = ""
    else:
        try:
            line = sys.stdin.readline()
        except (OSError, ValueError):
            line = ""
    if not line.endswith("\n"):
        sys.stdout.write("\n")
    return line.strip().lower()


def confirm(question, assoc=None):
    if Runtime.yes or (assoc and assoc.get("yes") not in (None, False)):
        return True
    answer = prompt(question + " [y/n] ")
    if answer != "y":
        warning("Operation cancelled.")
        return False
    return True


def read_stdin_value():
    """Read a positional value from STDIN when available, else None."""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return None
    except (AttributeError, ValueError):
        return None
    if not _stdin_ready(0.5):
        return None
    try:
        data = sys.stdin.read()
    except (OSError, ValueError):
        return None
    if data == "":
        return None
    return data


# ---------------------------------------------------------------------------
# Synopsis parsing
# ---------------------------------------------------------------------------

_NAME = r"[a-zA-Z0-9][a-zA-Z0-9_-]*"
_RE_POSITIONAL = re.compile(r"^<(%s)>$" % _NAME)
_RE_ASSOC = re.compile(r"^--(%s)=<(%s)>$" % (_NAME, _NAME))
_RE_FLAG = re.compile(r"^--(%s)$" % _NAME)
_RE_NEGFLAG = re.compile(r"^--\[no-\](%s)$" % _NAME)
_RE_GENERIC = re.compile(r"^--<field>=<value>$")


def parse_synopsis(synopsis):
    """Parse a synopsis string into a list of parameter dicts."""
    params = []
    for raw in synopsis.split():
        token = raw
        optional = False
        repeating = False
        if token.startswith("[") and token.endswith("]"):
            optional = True
            token = token[1:-1]
            # "[--[no-]color]" -> "--[no-]color"
        if token.endswith("..."):
            repeating = True
            token = token[:-3]
        if not optional and token.startswith("[") and token.endswith("]") and "no-]" not in token:
            raise SynopsisError("Malformed synopsis token: %s" % raw)
        param = {"optional": optional, "repeating": repeating, "token": raw}
        m = _RE_POSITIONAL.match(token)
        if m:
            param.update(type="positional", name=m.group(1))
            params.append(param)
            continue
        if _RE_GENERIC.match(token):
            param.update(type="generic", name=None)
            params.append(param)
            continue
        m = _RE_ASSOC.match(token)
        if m:
            param.update(type="assoc", name=m.group(1), value=m.group(2))
            params.append(param)
            continue
        m = _RE_NEGFLAG.match(token)
        if m:
            param.update(type="flag", name=m.group(1), negatable=True)
            params.append(param)
            continue
        m = _RE_FLAG.match(token)
        if m:
            param.update(type="flag", name=m.group(1), negatable=False)
            params.append(param)
            continue
        raise SynopsisError("Malformed synopsis token: %s" % raw)
    return params


# ---------------------------------------------------------------------------
# Suggestions
# ---------------------------------------------------------------------------

SYNONYMS = {
    "check": "check-update",
    "clear": "flush",
    "decrement": "decr",
    "del": "delete",
    "directory": "dir",
    "exec": "eval",
    "exec-file": "eval-file",
    "increment": "incr",
    "language": "locale",
    "lang": "locale",
    "new": "create",
    "number": "count",
    "remove": "delete",
    "regen": "regenerate",
    "rep": "replace",
    "repl": "replace",
    "rm": "delete",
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
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def get_suggestion(target, options, threshold=2):
    options = sorted(set(options), key=lambda s: (s.lower(), s))
    if not options:
        return ""
    syn = SYNONYMS.get(target)
    if syn is not None and syn in options:
        return syn
    best = ""
    best_dist = None
    for opt in options:
        d = levenshtein(target, opt)
        if best_dist is None or d < best_dist:
            best, best_dist = opt, d
    if best_dist is not None and best_dist <= threshold:
        return best
    return ""


# ---------------------------------------------------------------------------
# Command model
# ---------------------------------------------------------------------------

def _sort_key(name):
    return (name.lower(), name)


class Command:
    def __init__(self, name, parent=None, shortdesc="", synopsis="", handler=None,
                 alias=None, defaults=None):
        self.name = name
        self.parent = parent
        self.shortdesc = shortdesc
        self.synopsis = synopsis
        self.params = parse_synopsis(synopsis)
        self.handler = handler
        self.alias = alias
        self.defaults = dict(defaults or {})
        self.subcommands = {}
        self.stdin_fallback = True

    # -- tree ----------------------------------------------------------------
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

    def find_subcommand(self, token):
        if token in self.subcommands:
            return self.subcommands[token]
        for sub in self.subcommands.values():
            if sub.alias and sub.alias == token:
                return sub
        return None

    def sorted_subcommands(self):
        return [self.subcommands[k] for k in sorted(self.subcommands, key=_sort_key)]

    def can_have_subcommands(self):
        return bool(self.subcommands)

    # -- usage ---------------------------------------------------------------
    def usage_line(self):
        line = "%s %s" % (PROG, self.path)
        if self.synopsis:
            line += " " + self.synopsis
        return line

    def show_usage(self, stream=None):
        stream = stream or sys.stdout
        if self.subcommands and self.handler is None:
            lines = []
            for i, sub in enumerate(self.sorted_subcommands()):
                prefix = "usage: " if i == 0 else "   or: "
                lines.append(prefix + sub.usage_line())
            stream.write("\n".join(lines) + "\n")
            stream.write("\nSee '%s help %s <command>' for more information on a specific command.\n"
                         % (PROG, self.path))
        else:
            stream.write("usage: " + self.usage_line() + "\n")

    # -- validation ----------------------------------------------------------
    def param_names(self):
        return [p["name"] for p in self.params if p["type"] in ("assoc", "flag")]

    def validate_and_prepare(self, args, assoc):
        params = self.params
        positionals = [p for p in params if p["type"] == "positional"]

        # Apply defaults for omitted optional arguments.
        assoc = dict(assoc)
        args = list(args)
        for i, p in enumerate(positionals):
            if p["optional"] and len(args) == i and p["name"] in self.defaults:
                args.append(self.defaults[p["name"]])
        for p in params:
            if p["type"] in ("assoc", "flag") and p["optional"] and p["name"] not in assoc \
                    and p["name"] in self.defaults:
                assoc[p["name"]] = self.defaults[p["name"]]

        # 0. STDIN fallback for the first missing positional value.
        required = sum(1 for p in positionals if not p["optional"])
        if self.stdin_fallback and len(args) < len(positionals):
            p = positionals[len(args)]
            if not p["optional"] or (not p["repeating"] and p["name"] not in self.defaults):
                raw = read_stdin_value()
                if raw is not None:
                    Runtime.sensitive_output = True
                    if assoc.get("format") == "json":
                        try:
                            value = json.loads(raw)
                        except ValueError:
                            raise CommandError("Invalid JSON: %s" % raw.rstrip("\r\n"),
                                               sensitive=True)
                    else:
                        value = raw.rstrip("\r\n") if "\n" not in raw.rstrip("\r\n") else raw
                    args.append(value)

        # 1. Required positionals.
        if len(args) < required:
            self.show_usage(sys.stdout)
            raise SystemExit(1)

        # 2. Excess positionals.
        has_repeating = any(p["repeating"] for p in positionals)
        if not has_repeating and len(args) > len(positionals):
            extra = args[len(positionals):]
            raise CommandError("Too many positional arguments: " + " ".join(str(x) for x in extra))

        # 3/4. Associative arguments.
        errors = []
        known = {}
        for p in params:
            if p["type"] in ("assoc", "flag"):
                known[p["name"]] = p
        generic = any(p["type"] == "generic" for p in params)

        for p in params:
            if p["type"] == "assoc":
                name = p["name"]
                if not p["optional"]:
                    if name not in assoc or assoc[name] is None or assoc[name] == "" \
                            or assoc[name] is False:
                        errors.append("missing --%s parameter" % name)
                        continue
                if name in assoc and assoc[name] is True:
                    errors.append("--%s parameter needs a value" % name)
            elif p["type"] == "flag" and not p["optional"]:
                if p["name"] not in assoc:
                    errors.append("missing --%s parameter" % p["name"])

        if not generic:
            options = self.param_names()
            for key in assoc:
                if key in known:
                    continue
                msg = "unknown --%s parameter" % key
                suggestion = get_suggestion(key, options, 2)
                if suggestion:
                    msg += "\nDid you mean '--%s'?" % suggestion
                errors.append(msg)

        if errors:
            raise CommandError("Parameter errors:\n" + "\n".join(errors))

        return args, assoc

    def invoke(self, args, assoc):
        args, assoc = self.validate_and_prepare(args, assoc)
        return self.handler(self, args, assoc)


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

GLOBAL_PARAMS = {
    # name: kind ('value' or 'flag')
    "path": "value",
    "url": "value",
    "ssh": "value",
    "http": "value",
    "user": "value",
    "skip-plugins": "flag",
    "skip-themes": "flag",
    "skip-packages": "flag",
    "require": "value",
    "exec": "value",
    "context": "value",
    "color": "flag",
    "debug": "flag",
    "prompt": "flag",
    "quiet": "flag",
    # Deprecated: kept functional, maps onto --url.
    "blog": "value",
}

# Specification of recognized global parameters.
#   runtime: may be passed as --<name>[=<value>]
#   file:    may be set in config files
CONFIG_SPEC = {
    "disabled_commands": {"runtime": False, "file": True, "default": [], "list": True},
    "projects_path": {"runtime": False, "file": True, "default": None},
    "locale": {"runtime": False, "file": True, "default": "en_US"},
    "cert-email": {"runtime": False, "file": True, "default": None},
    "env": {"runtime": False, "file": True, "default": None},
    "admin-email": {"runtime": False, "file": True, "default": None},
    "sysctl": {"runtime": False, "file": True, "default": None},
    "skip-tty": {"runtime": False, "file": True, "default": False},
    "custom-compose": {"runtime": False, "file": True, "default": None},
    "installer_version": {"runtime": False, "file": True, "default": "stable"},
    "color": {"runtime": True, "file": True, "default": "auto"},
    "debug": {"runtime": True, "file": False, "default": False},
    "quiet": {"runtime": True, "file": False, "default": False},
    # Connection parameters (runtime and file).
    "path": {"runtime": True, "file": True, "default": None},
    "url": {"runtime": True, "file": True, "default": None},
    "ssh": {"runtime": True, "file": True, "default": None},
    "http": {"runtime": True, "file": True, "default": None},
    "user": {"runtime": True, "file": True, "default": None},
    "skip-plugins": {"runtime": True, "file": True, "default": False},
    "skip-themes": {"runtime": True, "file": True, "default": False},
    "skip-packages": {"runtime": True, "file": True, "default": False},
    "require": {"runtime": True, "file": True, "default": [], "list": True},
    "exec": {"runtime": True, "file": True, "default": [], "list": True},
    "context": {"runtime": True, "file": True, "default": None},
    "prompt": {"runtime": True, "file": False, "default": False},
    "blog": {"runtime": True, "file": True, "default": None, "deprecated": "Use --url instead.",
             "hidden": True, "maps_to": "url"},
}


def parse_token(arg):
    """Return (key, value) for an associative token, or None for a positional."""
    if not arg.startswith("--") or arg == "--":
        return None
    body = arg[2:]
    if "=" in body:
        key, value = body.split("=", 1)
        return key, value
    if body.startswith("no-"):
        return body[3:], False
    return body, True


def parse_args(argv, strict):
    """Split argv into positionals, command assoc args, and runtime config."""
    positional = []
    assoc = []  # list of (key, value) preserving order
    runtime = {}
    seen_positional = False
    for arg in argv:
        parsed = parse_token(arg)
        if parsed is None:
            positional.append(arg)
            seen_positional = True
            continue
        key, value = parsed
        is_global = key in GLOBAL_PARAMS
        if is_global and (not strict or not seen_positional):
            runtime[key] = value
        else:
            assoc.append((key, value))
    return positional, assoc, runtime


# ---------------------------------------------------------------------------
# Help rendering
# ---------------------------------------------------------------------------

def render_listing(commands):
    if not commands:
        return []
    width = max(len(c.name) for c in commands)
    return ["  %-*s  %s" % (width, c.name, c.shortdesc) for c in commands]


def render_root_help(root):
    lines = ["usage: %s <command> [<subcommand>] [<args>] [--<flags>]" % PROG, "",
             "Available commands:", ""]
    lines += render_listing(root.sorted_subcommands())
    lines += ["", "See '%s help <command>' for more information on a specific command." % PROG]
    return "\n".join(lines)


def render_command_help(cmd):
    lines = ["NAME", "", "  %s %s" % (PROG, cmd.path), ""]
    if cmd.shortdesc:
        lines += ["DESCRIPTION", "", "  " + cmd.shortdesc, ""]
    lines += ["SYNOPSIS", ""]
    if cmd.subcommands and cmd.handler is None:
        lines.append("  %s %s <command>" % (PROG, cmd.path))
    else:
        lines.append("  " + cmd.usage_line())
    if cmd.alias:
        lines += ["", "ALIAS", "", "  " + cmd.alias]
    if cmd.subcommands:
        lines += ["", "SUBCOMMANDS", ""]
        lines += render_listing(cmd.sorted_subcommands())
    if cmd.params:
        lines += ["", "OPTIONS", ""]
        for p in cmd.params:
            lines.append("  " + p["token"])
            if p.get("name") in cmd.defaults:
                lines.append("    default: %s" % format_value(cmd.defaults[p["name"]]))
    return "\n".join(lines)


def format_value(v):
    if v is True:
        return "true"
    if v is False:
        return "false"
    return str(v)


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------

def unknown_top_level(name, root):
    msg = "'%s' is not a registered %s command. See '%s help' for available commands." % (
        name, PROG, PROG)
    suggestion = get_suggestion(name, list(root.subcommands), 2)
    if suggestion:
        msg += "\nDid you mean '%s'?" % suggestion
    return CommandError(msg)


def unknown_subcommand(name, parent):
    msg = ("'%s' is not a registered subcommand of '%s'. "
           "See '%s help %s' for available subcommands.") % (name, parent.path, PROG, parent.path)
    suggestion = get_suggestion(name, list(parent.subcommands), 2)
    if suggestion:
        msg += "\nDid you mean '%s'?" % suggestion
    return CommandError(msg)


def resolve(root, positional, for_help=False):
    """Walk the tree. Returns (command, remaining_positional)."""
    if not positional:
        return root, []
    node = root
    i = 0
    while i < len(positional):
        token = positional[i]
        if not node.subcommands:
            break
        sub = node.find_subcommand(token)
        if sub is None:
            if node is root:
                raise unknown_top_level(token, root)
            if node.handler is not None:
                break
            raise unknown_subcommand(token, node)
        node = sub
        i += 1
    return node, positional[i:]


# ---------------------------------------------------------------------------
# Output formatting
# ---------------------------------------------------------------------------

FORMATS = ("table", "csv", "json", "yaml", "count", "ids")


def scalar_text(v):
    """Render a value for table/csv cells; complex values become JSON."""
    if v is None:
        return ""
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, (list, dict, tuple)):
        return json.dumps(v)
    return str(v)


def render_table(headers, rows):
    """Fixed-width ASCII table; widths from the widest value per column."""
    cells = [[scalar_text(c) for c in r] for r in rows]
    widths = [len(str(h)) for h in headers]
    for r in cells:
        for i, c in enumerate(r):
            for part in c.split("\n"):
                widths[i] = max(widths[i], len(part))
    border = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
    lines = [border, "|" + "|".join(" %-*s " % (w, h) for w, h in zip(widths, headers)) + "|",
             border]
    for r in cells:
        lines.append("|" + "|".join(" %-*s " % (w, c.replace("\n", " "))
                                    for w, c in zip(widths, r)) + "|")
    lines.append(border)
    return "\n".join(lines)


def render_csv(headers, rows):
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(headers)
    for r in rows:
        w.writerow([scalar_text(c) for c in r])
    return buf.getvalue().rstrip("\n")


def render_yaml(data):
    import yaml
    return yaml.safe_dump(data, default_flow_style=False, sort_keys=False,
                          allow_unicode=True).rstrip("\n")


def data_out(text):
    """Command result output (not an informational message)."""
    sys.stdout.write(text + "\n")


class Formatter:
    def __init__(self, assoc, fields, prefix=None, all_fields=None):
        fmt = assoc.get("format")
        self.format = fmt if isinstance(fmt, str) and fmt else "table"
        if self.format not in FORMATS:
            raise CommandError("Invalid format: %s. Use one of: %s." % (
                self.format, ", ".join(FORMATS)))
        field = assoc.get("field")
        self.field = field if isinstance(field, str) and field else None
        fields_arg = assoc.get("fields")
        self.prefix = prefix
        self.default_fields = list(fields)
        self.all_fields = list(all_fields or fields)
        for f in self.default_fields:
            if f not in self.all_fields:
                self.all_fields.append(f)
        if isinstance(fields_arg, str) and fields_arg.strip():
            names = [f.strip() for f in fields_arg.split(",") if f.strip()]
            self.fields = [self.resolve(n) for n in names]
        else:
            self.fields = list(self.default_fields)
        if self.field:
            self.field = self.resolve(self.field)

    def resolve(self, name, available=None):
        available = list(available or self.all_fields)
        for cand in available:
            if cand == name:
                return cand
        low = name.lower()
        for cand in available:
            if cand.lower() == low:
                return cand
        if self.prefix:
            pre = ("%s_%s" % (self.prefix, name)).lower()
            for cand in available:
                if cand.lower() == pre:
                    return cand
        raise CommandError("Invalid field: %s." % name)

    def id_field(self):
        for cand in ("ID", "id"):
            try:
                return self.resolve(cand)
            except CommandError:
                pass
        if self.prefix:
            try:
                return self.resolve("%s_id" % self.prefix)
            except CommandError:
                pass
        return self.default_fields[0]

    def _rows(self, items):
        return [dict((f, item.get(f)) for f in self.fields) for item in items]

    def display_items(self, items, single=False):
        items = list(items)
        if self.field:
            for item in items:
                data_out(scalar_text(item.get(self.field)))
            return
        fmt = self.format
        if fmt == "count":
            data_out(str(len(items)))
            return
        if fmt == "ids":
            key = self.id_field()
            data_out(" ".join(scalar_text(i.get(key)) for i in items))
            return
        rows = self._rows(items)
        if fmt == "json":
            data_out(json.dumps(rows[0] if single and len(rows) == 1 else rows, indent=4))
        elif fmt == "yaml":
            data_out(render_yaml(rows[0] if single and len(rows) == 1 else rows))
        elif fmt == "csv":
            if single and len(rows) == 1:
                data_out(render_csv(["Field", "Value"], list(rows[0].items())))
            else:
                data_out(render_csv(self.fields, [[r[f] for f in self.fields] for r in rows]))
        else:  # table
            if len(rows) == 1:
                data_out(render_table(["Field", "Value"], list(rows[0].items())))
            else:
                data_out(render_table(self.fields, [[r[f] for f in self.fields] for r in rows]))

    def display_item(self, item):
        self.display_items([item], single=True)


# ---------------------------------------------------------------------------
# Sample data backing the list/get commands
# ---------------------------------------------------------------------------

DATASETS = {
    "site": {
        "fields": ["blog_id", "url", "last_updated", "registered"],
        "prefix": "blog",
        "items": [
            {"blog_id": 1, "url": "http://example.com/", "last_updated": "2026-01-10 12:00:00",
             "registered": "2025-06-01 09:00:00", "archived": False, "spam": False},
            {"blog_id": 2, "url": "http://example.com/blog/", "last_updated": "2026-02-14 08:30:00",
             "registered": "2025-07-15 10:20:00", "archived": False, "spam": False},
            {"blog_id": 3, "url": "http://example.com/shop/", "last_updated": "2026-03-03 17:45:00",
             "registered": "2025-09-09 14:00:00", "archived": True, "spam": False},
        ],
    },
    "plugin": {
        "fields": ["name", "status", "update", "version"],
        "prefix": "plugin",
        "items": [
            {"name": "akismet", "status": "active", "update": "none", "version": "5.3",
             "title": "Akismet Anti-spam", "author": "Automattic",
             "description": "Spam protection.", "tags": ["spam", "comments"]},
            {"name": "hello", "status": "inactive", "update": "available", "version": "1.7.2",
             "title": "Hello Dolly", "author": "Matt Mullenweg",
             "description": "A plugin that sings.", "tags": ["fun"]},
            {"name": "query-monitor", "status": "active", "update": "none", "version": "3.15.0",
             "title": "Query Monitor", "author": "John Blackbourn",
             "description": "The developer tools panel.", "tags": ["debug", "performance"]},
        ],
    },
    "plugin-search": {
        "fields": ["name", "slug", "rating"],
        "items": [
            {"name": "Akismet Anti-spam", "slug": "akismet", "rating": 92},
            {"name": "Hello Dolly", "slug": "hello", "rating": 60},
            {"name": "Query Monitor", "slug": "query-monitor", "rating": 98},
            {"name": "Contact Form 7", "slug": "contact-form-7", "rating": 80},
            {"name": "Classic Editor", "slug": "classic-editor", "rating": 98},
        ],
    },
    "theme": {
        "fields": ["name", "status", "update", "version"],
        "prefix": "theme",
        "items": [
            {"name": "twentytwentyfour", "status": "active", "update": "none", "version": "1.2",
             "title": "Twenty Twenty-Four"},
            {"name": "twentytwentythree", "status": "inactive", "update": "available",
             "version": "1.4", "title": "Twenty Twenty-Three"},
        ],
    },
    "user": {
        "fields": ["ID", "user_login", "display_name", "user_email", "user_registered", "roles"],
        "prefix": "user",
        "items": [
            {"ID": 1, "user_login": "admin", "display_name": "Admin", "user_email": "admin@example.com",
             "user_registered": "2025-06-01 09:00:00", "roles": "administrator",
             "caps": {"administrator": True}},
            {"ID": 2, "user_login": "editor", "display_name": "Ed Itor",
             "user_email": "editor@example.com", "user_registered": "2025-07-02 11:00:00",
             "roles": "editor", "caps": {"editor": True}},
            {"ID": 3, "user_login": "author", "display_name": "Au Thor",
             "user_email": "author@example.com", "user_registered": "2025-08-03 12:00:00",
             "roles": "author", "caps": {"author": True}},
        ],
    },
    "post": {
        "fields": ["ID", "post_title", "post_name", "post_date", "post_status"],
        "prefix": "post",
        "items": [
            {"ID": 1, "post_title": "Hello world!", "post_name": "hello-world",
             "post_date": "2025-06-01 09:00:00", "post_status": "publish", "post_type": "post",
             "post_author": 1, "post_content": "Welcome. This is your first post."},
            {"ID": 2, "post_title": "Sample Page", "post_name": "sample-page",
             "post_date": "2025-06-01 09:05:00", "post_status": "publish", "post_type": "page",
             "post_author": 1, "post_content": "This is an example page."},
            {"ID": 3, "post_title": "Draft notes", "post_name": "draft-notes",
             "post_date": "2025-09-12 16:40:00", "post_status": "draft", "post_type": "post",
             "post_author": 2, "post_content": "Work in progress."},
        ],
    },
    "option": {
        "fields": ["option_name", "option_value"],
        "prefix": "option",
        "items": [
            {"option_name": "siteurl", "option_value": "http://example.com", "autoload": "yes"},
            {"option_name": "blogname", "option_value": "My Site", "autoload": "yes"},
            {"option_name": "admin_email", "option_value": "admin@example.com", "autoload": "yes"},
            {"option_name": "active_plugins",
             "option_value": ["akismet/akismet.php", "query-monitor/query-monitor.php"],
             "autoload": "yes"},
            {"option_name": "theme_mods_twentytwentyfour",
             "option_value": {"custom_logo": 0, "background_color": "ffffff"}, "autoload": "no"},
        ],
    },
    "config": {
        "fields": ["name", "value", "type"],
        "items": [
            {"name": "table_prefix", "value": "wp_", "type": "variable"},
            {"name": "DB_NAME", "value": "appdb", "type": "constant"},
            {"name": "DB_USER", "value": "appuser", "type": "constant"},
            {"name": "DB_HOST", "value": "localhost", "type": "constant"},
            {"name": "DB_CHARSET", "value": "utf8mb4", "type": "constant"},
            {"name": "ABSPATH", "value": "/var/www/html/", "type": "constant"},
        ],
    },
    "rewrite": {
        "fields": ["match", "query", "source"],
        "items": [
            {"match": "^wp-json/?$", "query": "index.php?rest_route=/", "source": "other"},
            {"match": "category/(.+?)/?$", "query": "index.php?category_name=$matches[1]",
             "source": "category"},
            {"match": "tag/([^/]+)/?$", "query": "index.php?tag=$matches[1]", "source": "post_tag"},
            {"match": "([0-9]{4})/?$", "query": "index.php?year=$matches[1]", "source": "date"},
        ],
    },
    "db-size": {
        "fields": ["Name", "Size"],
        "items": [{"Name": "appdb", "Size": "1048576 B"}],
    },
    "theme-mod": {
        "fields": ["key", "value"],
        "items": [
            {"key": "background_color", "value": "ffffff"},
            {"key": "custom_logo", "value": 0},
            {"key": "nav_menu_locations", "value": {"primary": 2}},
        ],
    },
}


def dataset(name):
    ds = DATASETS[name]
    items = [dict(i) for i in ds["items"]]
    all_fields = list(ds["fields"])
    for i in items:
        for k in i:
            if k not in all_fields:
                all_fields.append(k)
    return ds, items, all_fields


def make_formatter(name, assoc):
    ds, items, all_fields = dataset(name)
    return Formatter(assoc, ds["fields"], prefix=ds.get("prefix"), all_fields=all_fields), items


def filter_items(fmt, items, assoc, known):
    """Apply generic --<field>=<value> filters."""
    for key, value in assoc.items():
        if key in known or value is True or value is False:
            continue
        try:
            field = fmt.resolve(key)
        except CommandError:
            continue
        items = [i for i in items if scalar_text(i.get(field)) == str(value)
                 or (isinstance(i.get(field), list) and value in i.get(field))]
    return items


def h_data_list(name):
    def handler(cmd, args, assoc):
        fmt, items = make_formatter(name, assoc)
        known = set(cmd.param_names())
        if name == "option":
            import fnmatch
            if isinstance(assoc.get("search"), str):
                items = [i for i in items if fnmatch.fnmatchcase(i["option_name"], assoc["search"])]
            if isinstance(assoc.get("exclude"), str):
                items = [i for i in items
                         if not fnmatch.fnmatchcase(i["option_name"], assoc["exclude"])]
            if isinstance(assoc.get("autoload"), str):
                want = {"on": "yes", "off": "no"}.get(assoc["autoload"], assoc["autoload"])
                items = [i for i in items if i["autoload"] == want]
        elif name == "config":
            if args:
                if assoc.get("strict"):
                    items = [i for i in items if i["name"] in args]
                else:
                    items = [i for i in items if any(str(a) in i["name"] for a in args)]
        elif name == "rewrite":
            if isinstance(assoc.get("source"), str):
                items = [i for i in items if i["source"] == assoc["source"]]
            if isinstance(assoc.get("match"), str):
                items = [i for i in items if re.search(i["match"], assoc["match"].lstrip("/"))]
        elif name == "plugin-search":
            term = str(args[0]).lower() if args else ""
            items = [i for i in items if term in i["name"].lower() or term in i["slug"]]
            try:
                page = max(1, int(assoc.get("page", 1)))
                per = max(1, int(assoc.get("per-page", 10)))
            except (TypeError, ValueError):
                raise CommandError("Invalid pagination parameters.")
            items = items[(page - 1) * per:page * per]
        elif name == "user" and isinstance(assoc.get("role"), str):
            items = [i for i in items if i["roles"] == assoc["role"]]
        elif name == "theme-mod":
            if args and not assoc.get("all"):
                items = [i for i in items if i["key"] in args]
        if name in ("plugin", "theme", "post", "user", "site"):
            items = filter_items(fmt, items, assoc, known)
        fmt.display_items(items)
        return 0
    return handler


def h_data_get(name, label):
    def handler(cmd, args, assoc):
        fmt, items = make_formatter(name, assoc)
        target = str(args[0])
        keys = [fmt.id_field()] + [f for f in ("name", "user_login", "user_email", "post_name")
                                   if f in fmt.all_fields]
        for item in items:
            if any(scalar_text(item.get(k)) == target for k in keys):
                fmt.display_item(item)
                return 0
        raise CommandError("Could not find the %s '%s'." % (label, target))
    return handler


def h_db_size(cmd, args, assoc):
    fmt, items = make_formatter("db-size", assoc)
    fmt.display_items(items)
    return 0


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------

def h_help(cmd, args, assoc):
    root = cmd.parent
    if not args:
        out(render_root_help(root))
        return 0
    target, _rest = resolve(root, args, for_help=True)
    out(render_command_help(target))
    return 0


def h_cli_has_command(cmd, args, assoc):
    root = cmd.parent.parent
    words = " ".join(args).split()
    node = root
    for w in words:
        nxt = node.find_subcommand(w)
        if nxt is None:
            return 1
        node = nxt
    return 0


def describe(assoc, skip=()):
    parts = []
    for k in sorted(assoc):
        if k in skip:
            continue
        parts.append("%s=%s" % (k, format_value(assoc[k])))
    return ", ".join(parts)


def make_generic(verb):
    def handler(cmd, args, assoc):
        subject = cmd.parent.name if cmd.parent and cmd.parent.name else cmd.name
        target = " ".join("'%s'" % (a if isinstance(a, str) else json.dumps(a)) for a in args)
        msg = "%s %s" % (subject.capitalize(), verb)
        if target:
            msg = "%s %s %s" % (subject.capitalize(), target, verb)
        extra = describe(assoc)
        if extra:
            msg += " (%s)" % extra
        success(msg + ".")
        return 0
    return handler


def h_list(cmd, args, assoc):
    subject = cmd.parent.name
    fmt = assoc.get("format", "table")
    extra = describe(assoc)
    out("Listing %s items (format: %s)%s" % (subject, fmt, (" [%s]" % extra) if extra else ""))
    return 0


def h_get(cmd, args, assoc):
    extra = describe(assoc)
    out("%s %s%s" % (cmd.parent.name, " ".join(args), (" [%s]" % extra) if extra else ""))
    return 0


def h_eval(cmd, args, assoc):
    # Evaluated code / queries are user-supplied and may be sensitive.
    out(" ".join(a if isinstance(a, str) else json.dumps(a) for a in args), sensitive=True)
    return 0


def destructive(question, handler, only_without_args=False):
    def wrapped(cmd, args, assoc):
        if not (only_without_args and args):
            q = question(args) if callable(question) else question
            if not confirm(q, assoc):
                return 0
        return handler(cmd, args, assoc)
    return wrapped


def _param_desc(p):
    if p["type"] == "assoc":
        return "Accepts a %s value." % p.get("value", p["name"])
    return "Flag."


def completion_entries(root, line, aliases=None):
    """Return sorted (candidate, description) pairs for the end of ``line``."""
    words = line.split()
    if words and (words[0] in (PROG, PROG + ".py") or words[0].endswith("appctl.py")):
        words = words[1:]
    trailing = line.endswith(" ") or not words
    current = "" if trailing else words[-1]
    done = words if trailing else words[:-1]
    node = root
    positionals_given = 0
    for w in done:
        if w.startswith("--") or w.startswith("@"):
            continue
        nxt = node.find_subcommand(w) if node.subcommands else None
        if nxt is None:
            positionals_given += 1
            continue
        node = nxt
    cands = []
    is_leaf = node.handler is not None and not node.subcommands
    if node is not root and (current.startswith("--") or is_leaf):
        for p in node.params:
            if p["type"] == "assoc":
                cands.append(("--%s=" % p["name"], _param_desc(p)))
            elif p["type"] == "flag":
                cands.append(("--%s" % p["name"], "Flag."))
                if p.get("negatable"):
                    cands.append(("--no-%s" % p["name"], "Flag."))
        for name, kind in sorted(GLOBAL_PARAMS.items()):
            spec = CONFIG_SPEC.get(name, {})
            if spec.get("hidden"):
                continue
            cands.append(("--%s=" % name if kind == "value" else "--%s" % name,
                          GLOBAL_DESC.get(name, "")))
    if not current.startswith("--"):
        cands = [(c.name, c.shortdesc) for c in node.sorted_subcommands()] + cands
        if node is root:
            for a in sorted(aliases or {}):
                cands.append((a, "Alias."))
        if is_leaf:
            positionals = [p for p in node.params if p["type"] == "positional"]
            if positionals and (positionals_given < len(positionals)
                                or positionals[-1].get("repeating")):
                cands.append(("<file>", "File."))
    seen = set()
    used = set(w.split("=")[0] for w in done if w.startswith("--"))
    result = []
    for c, desc in cands:
        if c in seen or not c.startswith(current):
            continue
        if c.startswith("--") and c.rstrip("=") in used:
            continue
        seen.add(c)
        result.append((c, desc))
    return sorted(result, key=lambda x: x[0])


def completion_candidates(root, line, aliases=None):
    return [c for c, _d in completion_entries(root, line, aliases)]


def h_cli_completion(cmd, args, assoc):
    root = cmd.parent.parent
    line = assoc.get("line") if isinstance(assoc.get("line"), str) else ""
    point = assoc.get("point")
    if isinstance(point, str) and point.strip().isdigit():
        line = line[:int(point)]
    shell = assoc.get("shell") if isinstance(assoc.get("shell"), str) else "bash"
    if shell not in ("bash", "zsh"):
        raise CommandError("Invalid shell: %s. Use one of: bash, zsh." % shell)
    cfg = Runtime.config
    aliases = cfg.aliases if cfg is not None else {}
    for c, desc in completion_entries(root, line, aliases):
        if shell == "zsh":
            data_out("%s:%s" % (c.replace(":", "\\:"), " ".join(str(desc or c).split())))
        else:
            data_out(c)
    return 0


# ---------------------------------------------------------------------------
# Command registration
# ---------------------------------------------------------------------------

def build_tree():
    root = Command("")

    def group(name, desc, alias=None):
        return root.add(Command(name, shortdesc=desc, alias=alias))

    def leaf(parent, name, desc, synopsis="", handler=None, alias=None, defaults=None):
        return parent.add(Command(name, shortdesc=desc, synopsis=synopsis,
                                  handler=handler, alias=alias, defaults=defaults))

    # help
    root.add(Command("help", shortdesc="Get help on appctl, or on a specific command.",
                     synopsis="[<command>...]", handler=h_help)).stdin_fallback = False

    # cli
    cli = group("cli", "Review current appctl info, check for updates, or see defined aliases.")
    leaf(cli, "version", "Print appctl version.", handler=h_cli_version)
    leaf(cli, "info", "Print various details about the appctl environment.",
         "[--format=<format>]", h_cli_info, defaults={"format": "list"})
    leaf(cli, "has-command", "Detects if a command exists.", "<command-name>", h_cli_has_command)
    leaf(cli, "completion", "Generates tab completion strings.",
         "--line=<line> [--point=<point>] [--shell=<shell>]", h_cli_completion)
    leaf(cli, "completions", "Generates tab completion strings.",
         "--line=<line> [--point=<point>] [--shell=<shell>]", h_cli_completion)
    leaf(cli, "check-update", "Checks for appctl updates.",
         "[--patch] [--minor] [--major] [--field=<field>] [--fields=<fields>] [--format=<format>]",
         h_cli_check_update, defaults={"format": "table"})
    leaf(cli, "update", "Updates appctl to the latest release.",
         "[--stable] [--nightly] [--archive=<archive>] [--yes]",
         lambda c, a, s: h_cli_update(c, a, s))
    leaf(cli, "param-dump", "Dumps the list of global parameters, as JSON or in var_export format.",
         "[--with-values] [--format=<format>]", h_cli_param_dump, defaults={"format": "json"})
    leaf(cli, "cmd-dump", "Dumps the list of installed commands, as JSON.", "", h_cli_cmd_dump)
    leaf(cli, "self-uninstall", "Removes appctl and all its resources from the system.",
         "[--yes]", h_cli_self_uninstall)
    leaf(cli, "alias", "Lists registered aliases.", "[--format=<format>]", h_cli_alias,
         defaults={"format": "yaml"})
    leaf(cli, "aliases", "Lists registered aliases.", "[--format=<format>]", h_cli_alias,
         defaults={"format": "yaml"})

    # site
    site = group("site", "Creates, deletes, empties, and lists sites.")
    leaf(site, "create", "Creates a site.",
         "<site-name> [--type=<type>] [--title=<title>] [--email=<email>] [--[no-]private] [--force]",
         make_generic("created"), defaults={"type": "standard"})
    leaf(site, "delete", "Deletes one or more sites.", "<site-name>... [--keep-tables] [--yes]",
         destructive(lambda a: "Are you sure you want to delete the site(s) %s?" % ", ".join(
             "'%s'" % x for x in a), make_generic("deleted")))
    leaf(site, "empty", "Empties a site of its content.", "<site-name> [--uploads] [--yes]",
         destructive(lambda a: "Are you sure you want to empty the site '%s'?" % a[0],
                     make_generic("emptied")))
    leaf(site, "list", "Lists all sites.",
         "[--field=<field>] [--fields=<fields>] [--format=<format>]", h_data_list("site"),
         alias="ls", defaults={"format": "table"})
    leaf(site, "update", "Updates one or more sites.", "<site-name>... --<field>=<value>",
         make_generic("updated"))
    leaf(site, "activate", "Activates one or more sites.", "<site-name>...", make_generic("activated"))
    leaf(site, "deactivate", "Deactivates one or more sites.", "<site-name>...",
         make_generic("deactivated"))
    leaf(site, "config", "Shows the merged compose configuration of a site.",
         "[<site-name>] [--services]", h_site_config).stdin_fallback = False

    # cache
    cache = group("cache", "Adds, removes, fetches, and flushes the object cache.")
    leaf(cache, "add", "Adds a value to the object cache.", "<key> <value> [<group>] [<expiration>]",
         make_generic("added"), defaults={"group": "default", "expiration": "0"})
    leaf(cache, "get", "Gets a value from the object cache.", "<key> [<group>]", h_get,
         defaults={"group": "default"})
    leaf(cache, "set", "Sets a value to the object cache.", "<key> <value> [<group>] [<expiration>]",
         make_generic("set"), defaults={"group": "default", "expiration": "0"})
    leaf(cache, "delete", "Removes a value from the object cache.", "<key> [<group>]",
         make_generic("deleted"), defaults={"group": "default"})
    leaf(cache, "flush", "Flushes the object cache.", "", make_generic("flushed"), alias="clear")
    leaf(cache, "incr", "Increments a value in the object cache.", "<key> [<offset>] [<group>]",
         make_generic("incremented"), defaults={"offset": "1", "group": "default"})
    leaf(cache, "decr", "Decrements a value in the object cache.", "<key> [<offset>] [<group>]",
         make_generic("decremented"), defaults={"offset": "1", "group": "default"})
    leaf(cache, "type", "Attempts to determine which object cache is being used.", "",
         h_get)

    # config
    config = group("config", "Generates and reads the configuration file.", alias="cfg")
    leaf(config, "get", "Gets the value of a specific constant or variable.",
         "<name> [--type=<type>] [--format=<format>]", h_get,
         defaults={"type": "all", "format": "var_export"})
    leaf(config, "set", "Sets the value of a specific constant or variable.",
         "<name> <value> [--add] [--raw] [--type=<type>]", make_generic("set"),
         defaults={"type": "all"})
    leaf(config, "delete", "Deletes a specific constant or variable.", "<name> [--type=<type>]",
         make_generic("deleted"), defaults={"type": "all"})
    leaf(config, "has", "Checks whether a specific constant or variable exists.",
         "<name> [--type=<type>]", h_get, defaults={"type": "all"})
    leaf(config, "list", "Lists variables, constants, and file includes.",
         "[<filter>...] [--fields=<fields>] [--format=<format>] [--strict]", h_data_list("config"),
         defaults={"format": "table"})
    leaf(config, "create", "Generates a configuration file.",
         "--dbname=<dbname> --dbuser=<dbuser> [--dbpass=<dbpass>] [--dbhost=<dbhost>] [--force]",
         make_generic("created"), defaults={"dbhost": "localhost"})
    leaf(config, "path", "Gets the path to the configuration file.", "", h_get)

    # db
    db = group("db", "Performs basic database operations.")
    leaf(db, "create", "Creates a new database.", "", make_generic("created"))
    leaf(db, "drop", "Deletes the existing database.", "[--yes]",
         destructive("Are you sure you want to drop the database?", make_generic("dropped")))
    leaf(db, "reset", "Removes all tables from the database.", "[--yes]",
         destructive("Are you sure you want to reset the database?", make_generic("reset")))
    leaf(db, "check", "Checks the current status of the database.", "", make_generic("checked"))
    leaf(db, "export", "Exports the database to a file or to STDOUT.",
         "[<file>] [--tables=<tables>] [--exclude_tables=<tables>] [--porcelain]",
         make_generic("exported"))
    leaf(db, "import", "Imports a database from a file or from STDIN.",
         "[<file>] [--skip-optimization]", make_generic("imported"))
    leaf(db, "query", "Executes a SQL query against the database.", "[<sql>]", h_eval)
    leaf(db, "size", "Displays the database name and size.",
         "[--size_format=<format>] [--tables] [--field=<field>] [--fields=<fields>] [--format=<format>]",
         h_db_size,
         defaults={"format": "table"})

    # eval
    root.add(Command("eval", shortdesc="Executes arbitrary code.", synopsis="<code> [--skip-app]",
                     handler=h_eval))
    root.add(Command("eval-file", shortdesc="Loads and executes a file.",
                     synopsis="<file> [<arg>...] [--skip-app]", handler=h_eval))

    # option
    option = group("option", "Retrieves and sets options.")
    leaf(option, "add", "Adds a new option value.", "<key> [<value>] [--format=<format>] [--autoload=<autoload>]",
         make_generic("added"), defaults={"format": "plaintext"})
    leaf(option, "get", "Gets the value for an option.", "<key> [--format=<format>]", h_get)
    leaf(option, "update", "Updates an option value.", "<key> [<value>] [--autoload=<autoload>] [--format=<format>]",
         make_generic("updated"), defaults={"format": "plaintext"})
    leaf(option, "delete", "Deletes an option.", "<key>...", make_generic("deleted"))
    leaf(option, "list", "Lists options and their values.",
         "[--search=<pattern>] [--exclude=<pattern>] [--autoload=<value>] [--field=<field>] "
         "[--fields=<fields>] [--format=<format>]", h_data_list("option"),
         defaults={"format": "table"})

    # plugin
    plugin = group("plugin", "Manages plugins, including installs, activations, and updates.")
    leaf(plugin, "install", "Installs one or more plugins.",
         "<plugin>... [--version=<version>] [--force] [--activate]", make_generic("installed"))
    leaf(plugin, "activate", "Activates one or more plugins.", "[<plugin>...] [--all] [--network]",
         make_generic("activated"))
    leaf(plugin, "deactivate", "Deactivates one or more plugins.",
         "[<plugin>...] [--uninstall] [--all] [--network]", make_generic("deactivated"))
    leaf(plugin, "delete", "Deletes plugin files without deactivating or uninstalling.",
         "[<plugin>...] [--all]", make_generic("deleted"))
    leaf(plugin, "uninstall", "Uninstalls one or more plugins.",
         "[<plugin>...] [--deactivate] [--skip-delete] [--all]", make_generic("uninstalled"))
    leaf(plugin, "update", "Updates one or more plugins.",
         "[<plugin>...] [--all] [--minor] [--patch] [--dry-run] [--version=<version>]",
         make_generic("updated"))
    leaf(plugin, "list", "Gets a list of plugins.",
         "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>]",
         h_data_list("plugin"), defaults={"format": "table"})
    leaf(plugin, "get", "Gets details about an installed plugin.",
         "<plugin> [--field=<field>] [--fields=<fields>] [--format=<format>]",
         h_data_get("plugin", "plugin"),
         defaults={"format": "table"})
    leaf(plugin, "search", "Searches the plugin directory.",
         "<search> [--page=<page>] [--per-page=<per-page>] [--field=<field>] [--fields=<fields>] "
         "[--format=<format>]", h_data_list("plugin-search"), defaults={"page": "1", "per-page": "10", "format": "table"})

    # post
    post = group("post", "Manages posts, content, and meta.")
    leaf(post, "create", "Creates a new post.", "[--<field>=<value>] [--porcelain]",
         make_generic("created"))
    leaf(post, "delete", "Deletes an existing post.", "<id>... [--force] [--defer-term-counting]",
         make_generic("deleted"))
    leaf(post, "get", "Gets details about a post.",
         "<id> [--field=<field>] [--fields=<fields>] [--format=<format>]",
         h_data_get("post", "post"), defaults={"format": "table"})
    leaf(post, "list", "Gets a list of posts.",
         "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>]",
         h_data_list("post"),
         defaults={"format": "table"})
    leaf(post, "update", "Updates one or more existing posts.", "<id>... --<field>=<value>",
         make_generic("updated"))

    # rewrite
    rewrite = group("rewrite", "Lists or flushes the site's rewrite rules.")
    leaf(rewrite, "flush", "Flushes rewrite rules.", "[--hard]", make_generic("flushed"))
    leaf(rewrite, "list", "Gets a list of the current rewrite rules.",
         "[--match=<url>] [--source=<source>] [--fields=<fields>] [--format=<format>]",
         h_data_list("rewrite"),
         defaults={"format": "table"})
    leaf(rewrite, "structure", "Updates the permalink structure.",
         "<permastruct> [--category-base=<base>] [--tag-base=<base>] [--hard]",
         make_generic("updated"))

    # search-replace
    root.add(Command("search-replace", shortdesc="Searches/replaces strings in the database.",
                     synopsis="<old> <new> [<table>...] [--dry-run] [--network] [--all-tables] "
                              "[--precise] [--report]",
                     handler=make_generic("replaced")))

    # theme
    theme = group("theme", "Manages themes, including installs, activations, and updates.")
    leaf(theme, "install", "Installs one or more themes.",
         "<theme>... [--version=<version>] [--force] [--activate]", make_generic("installed"))
    leaf(theme, "activate", "Activates a theme.", "<theme>", make_generic("activated"))
    leaf(theme, "delete", "Deletes one or more themes.", "[<theme>...] [--all] [--force]",
         make_generic("deleted"))
    leaf(theme, "list", "Gets a list of themes.",
         "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>]",
         h_data_list("theme"),
         defaults={"format": "table"})
    leaf(theme, "update", "Updates one or more themes.",
         "[<theme>...] [--all] [--dry-run] [--version=<version>]", make_generic("updated"))
    mod = theme.add(Command("mod", shortdesc="Sets, gets, and removes theme mods."))
    leaf(mod, "get", "Gets one or more theme mods.", "[<mod>...] [--field=<field>] [--all] [--format=<format>]",
         h_data_list("theme-mod"), defaults={"format": "table"})
    leaf(mod, "set", "Sets the value of a theme mod.", "<mod> <value>", make_generic("set"))
    leaf(mod, "remove", "Removes one or more theme mods.", "[<mod>...] [--all]",
         make_generic("removed"))

    # user
    user = group("user", "Manages users, along with their roles, capabilities, and meta.")
    leaf(user, "create", "Creates a new user.",
         "<user-login> <user-email> [--role=<role>] [--user_pass=<password>] "
         "[--display_name=<name>] [--send-email] [--porcelain]",
         make_generic("created"), defaults={"role": "subscriber"})
    leaf(user, "delete", "Deletes one or more users.", "<user>... [--network] [--reassign=<user-id>] [--yes]",
         destructive("Are you sure you want to delete the user(s)?", make_generic("deleted")))
    leaf(user, "get", "Gets details about a user.",
         "<user> [--field=<field>] [--fields=<fields>] [--format=<format>]",
         h_data_get("user", "user"),
         defaults={"format": "table"})
    leaf(user, "list", "Lists users.",
         "[--role=<role>] [--<field>=<value>] [--network] [--field=<field>] [--fields=<fields>] "
         "[--format=<format>]", h_data_list("user"), defaults={"format": "table"})
    leaf(user, "update", "Updates an existing user.", "<user>... --<field>=<value> [--skip-email]",
         make_generic("updated"))
    leaf(user, "set-role", "Sets the user role.", "<user> [<role>]", make_generic("role set"))

    # media
    media = group("media", "Imports files as attachments and regenerates thumbnails.")
    leaf(media, "import", "Creates attachments from local files or URLs.",
         "<file>... [--post_id=<post_id>] [--title=<title>] [--porcelain]", make_generic("imported"))
    leaf(media, "regenerate", "Regenerates thumbnails for one or more attachments.",
         "[<attachment-id>...] [--image_size=<image_size>] [--skip-delete] [--only-missing] [--yes]",
         destructive("Do you really want to regenerate all images?", make_generic("regenerated"),
                     only_without_args=True))

    # transient
    transient = group("transient", "Adds, gets, and deletes entries in the transient cache.")
    leaf(transient, "get", "Gets a transient value.", "<key> [--format=<format>] [--network]", h_get)
    leaf(transient, "set", "Sets a transient value.", "<key> <value> [<expiration>] [--network]",
         make_generic("set"), defaults={"expiration": "0"})
    leaf(transient, "delete", "Deletes a transient value.", "[<key>] [--network] [--all] [--expired]",
         make_generic("deleted"))

    return root


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def rewrite_args(argv):
    """Apply --help / --version rewrites."""
    if "--help" in argv:
        rest = [a for a in argv if a != "--help"]
        positional = [a for a in rest if parse_token(a) is None]
        return ["help"] + positional
    if "--version" in argv:
        positional = [a for a in argv if parse_token(a) is None]
        if not positional:
            return ["cli", "version"]
    return argv




# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

ALIAS_RE = re.compile(r"^@[A-Za-z0-9_.\-]+$")
PROJECT_FILES = ("appctl.local.yml", "appctl.yml")


def root_dir():
    env = os.environ.get("APPCTL_ROOT_DIR")
    if env:
        return env
    return os.path.join(os.path.expanduser("~"), ".appctl")


def packages_dir():
    env = os.environ.get("APPCTL_PACKAGES_DIR")
    if env:
        return env
    return os.path.join(root_dir(), "packages")


def global_config_path():
    env = os.environ.get("APPCTL_CONFIG_PATH")
    if env:
        return env
    return os.path.join(root_dir(), "config", "config.yml")


def find_project_config(start=None):
    d = os.path.abspath(start or os.getcwd())
    while True:
        for name in PROJECT_FILES:
            candidate = os.path.join(d, name)
            if os.path.isfile(candidate):
                return candidate
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def _read_yaml(path):
    import yaml
    try:
        with open(path, "r") as fh:
            data = yaml.safe_load(fh)
    except FileNotFoundError:
        return {}
    except yaml.YAMLError as e:
        raise CommandError("Failed to parse YAML config file '%s': %s" % (path, e))
    except OSError as e:
        raise CommandError("Cannot read config file '%s': %s" % (path, e))
    return data if isinstance(data, dict) else {}


def combine(base, new, merge):
    result = dict(base)
    for k, v in new.items():
        if merge and isinstance(v, list) and isinstance(result.get(k), list):
            result[k] = list(result[k]) + list(v)
        else:
            result[k] = v
    return result


def load_config_file(path, _seen=None):
    """Load a YAML config file with inheritance. Returns (data, merge_flag)."""
    path = os.path.abspath(os.path.expanduser(path))
    seen = set(_seen or ())
    if path in seen:
        return {}, False
    seen.add(path)
    data = _read_yaml(path)
    meta = data.pop("_", None)
    if not isinstance(meta, dict):
        meta = {}
    merge = bool(meta.get("merge"))
    base_dir = os.path.dirname(path)
    # Absolutize local alias paths relative to the defining file.
    for key, value in list(data.items()):
        if isinstance(key, str) and key.startswith("@") and isinstance(value, dict):
            if "path" in value and "ssh" not in value and isinstance(value["path"], str):
                p = os.path.expanduser(value["path"])
                if not os.path.isabs(p):
                    p = os.path.normpath(os.path.join(base_dir, p))
                value = dict(value)
                value["path"] = p
                data[key] = value
    # Top-level relative path also resolves relative to the file.
    if isinstance(data.get("path"), str):
        p = os.path.expanduser(data["path"])
        if not os.path.isabs(p):
            data["path"] = os.path.normpath(os.path.join(base_dir, p))
    inherit = meta.get("inherit")
    if isinstance(inherit, str) and inherit:
        ipath = os.path.expanduser(inherit)
        if not os.path.isabs(ipath):
            ipath = os.path.join(base_dir, ipath)
        base, _ = load_config_file(ipath, seen)
        data = combine(base, data, merge)
    return data, merge


def ensure_global_defaults(path):
    """Auto-create locale / installer_version in the global config file."""
    data = _read_yaml(path) if os.path.exists(path) else {}
    missing = []
    if "locale" not in data:
        missing.append(("locale", "en_US"))
    if "installer_version" not in data:
        missing.append(("installer_version", "stable"))
    if not missing:
        return
    try:
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        prefix = ""
        if os.path.exists(path):
            with open(path, "r") as fh:
                existing = fh.read()
            if existing and not existing.endswith("\n"):
                prefix = "\n"
        with open(path, "a") as fh:
            fh.write(prefix + "".join("%s: %s\n" % kv for kv in missing))
    except OSError as e:
        raise CommandError("Cannot write to config file '%s': %s" % (
            path, e.strerror or str(e)))


class Config:
    def __init__(self):
        self.values = {k: (list(v["default"]) if isinstance(v["default"], list) else v["default"])
                       for k, v in CONFIG_SPEC.items()}
        self.extra = {}       # non-spec keys (command defaults etc.)
        self.aliases = {}
        self.global_path = None
        self.project_path = None

    def apply_file(self, data, merge):
        for key, value in data.items():
            if not isinstance(key, str):
                continue
            if key.startswith("@"):
                self.aliases[key] = value
                continue
            spec = CONFIG_SPEC.get(key)
            if spec is None:
                self.extra[key] = value
                continue
            if not spec["file"]:
                continue
            if spec.get("maps_to"):
                key = spec["maps_to"]
                spec = CONFIG_SPEC[key]
            if spec.get("list"):
                if value is None:
                    value = []
                elif not isinstance(value, list):
                    value = [value]
                if merge and isinstance(self.values.get(key), list):
                    value = list(self.values[key]) + value
            self.values[key] = value

    def apply_runtime(self, runtime):
        for key, value in runtime.items():
            spec = CONFIG_SPEC.get(key)
            if spec is None or not spec["runtime"]:
                continue
            if spec.get("deprecated"):
                warning("The --%s global parameter is deprecated." % key)
            if spec.get("maps_to"):
                key = spec["maps_to"]
                spec = CONFIG_SPEC[key]
            if spec.get("list"):
                cur = self.values.get(key) or []
                value = list(cur) + [value]
            self.values[key] = value

    def __getitem__(self, key):
        return self.values.get(key)


def load_config(runtime):
    cfg = Config()
    gpath = global_config_path()
    cfg.global_path = gpath
    ensure_global_defaults(gpath)
    data, merge = load_config_file(gpath)
    cfg.apply_file(data, merge)
    ppath = find_project_config()
    if ppath and os.path.abspath(ppath) != os.path.abspath(gpath):
        cfg.project_path = ppath
        data, merge = load_config_file(ppath)
        cfg.apply_file(data, merge)
    raw = os.environ.get("APPCTL_RUNTIME_ALIAS")
    if raw:
        import json
        try:
            rt = json.loads(raw)
        except ValueError:
            rt = None
        if isinstance(rt, dict):
            for k, v in rt.items():
                if isinstance(k, str) and k.startswith("@"):
                    cfg.aliases[k] = v
    # Only keep well-formed alias names.
    cfg.aliases = {k: v for k, v in cfg.aliases.items() if ALIAS_RE.match(k)}
    if cfg.aliases and "@all" not in cfg.aliases:
        cfg.aliases["@all"] = sorted((k for k, v in cfg.aliases.items() if not isinstance(v, list)),
                                     key=lambda s: (s.lower(), s))
    cfg.apply_runtime(runtime)
    return cfg


# ---------------------------------------------------------------------------
# Alias execution
# ---------------------------------------------------------------------------

def expand_group(name, aliases, _stack=()):
    """Return (members, invalid) for a group alias."""
    members, invalid = [], []
    for item in aliases.get(name) or []:
        item = str(item)
        if not item.startswith("@"):
            item = "@" + item
        if item not in aliases or item in _stack or item == name:
            if item not in aliases:
                invalid.append(item)
            continue
        if isinstance(aliases[item], list):
            sub, bad = expand_group(item, aliases, _stack + (name,))
            members += sub
            invalid += bad
        else:
            members.append(item)
    seen, ordered = set(), []
    for m in members:
        if m not in seen:
            seen.add(m)
            ordered.append(m)
    inv_seen, inv = set(), []
    for m in invalid:
        if m not in inv_seen:
            inv_seen.add(m)
            inv.append(m)
    return ordered, inv


def parse_ssh(spec):
    """Parse [ssh://][user@]host[:port][/path]."""
    m = re.match(r"^(?:(?P<scheme>[a-z][a-z0-9+.-]*):(?://)?)?(?:(?P<user>[^@/]+)@)?"
                 r"(?P<host>\[[^\]]+\]|[^:/~]+)?(?::(?P<port>\d+))?(?P<path>[/~].*)?$", spec)
    if not m:
        return {"host": spec}
    return {k: v for k, v in m.groupdict().items() if v}


def shell_quote(s):
    import shlex
    return shlex.quote(str(s))


def assoc_to_args(assoc_list):
    out_args = []
    for k, v in assoc_list:
        if v is True:
            out_args.append("--%s" % k)
        elif v is False:
            out_args.append("--no-%s" % k)
        else:
            out_args.append("--%s=%s" % (k, v))
    return out_args


def run_remote(ssh_spec, path, argv):
    import subprocess
    info = parse_ssh(str(ssh_spec))
    remote_path = path or info.get("path")
    words = ["appctl"]
    if remote_path:
        words.append("--path=%s" % remote_path)
    words += list(argv)
    command = " ".join(shell_quote(w) for w in words)
    pre = os.environ.get("APPCTL_SSH_PRE_CMD")
    if pre:
        command = "%s; %s" % (pre, command)
    ssh_cmd = ["ssh", "-q"]
    if info.get("port"):
        ssh_cmd += ["-p", info["port"]]
    target = info.get("host", "")
    if info.get("user"):
        target = "%s@%s" % (info["user"], target)
    ssh_cmd += ["-T", target, command]
    debug("Running SSH command: %s" % " ".join(shell_quote(w) for w in ssh_cmd), "ssh")
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        rc = subprocess.call(ssh_cmd)
    except OSError:
        rc = 255
    if rc == 255:
        emit_error("Cannot connect over SSH using provided configuration.")
    return rc


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def split_alias(argv):
    """Remove and return the alias token if the first positional is '@...'."""
    for i, a in enumerate(argv):
        if parse_token(a) is None:
            if a.startswith("@"):
                return a, argv[:i] + argv[i + 1:]
            return None, argv
    return None, argv


def check_disabled(cmd, cfg):
    disabled = cfg["disabled_commands"] or []
    if isinstance(disabled, str):
        disabled = [disabled]
    disabled = [" ".join(str(d).split()) for d in disabled]
    parts = cmd.path.split()
    for i in range(1, len(parts) + 1):
        prefix = " ".join(parts[:i])
        if prefix in disabled:
            raise CommandError("The '%s' command has been disabled." % prefix)


def run_command(root, cfg, positional, assoc):
    if not positional:
        if assoc:
            key = next(iter(assoc))
            raise CommandError("Parameter errors:\nunknown --%s parameter" % key)
        out(render_root_help(root))
        return 0
    cmd, rest = resolve(root, positional)
    log_write("INFO", "Running command: %s %s" % (PROG, cmd.path))
    debug("Running command: %s" % cmd.path, "commands")
    check_disabled(cmd, cfg)
    if cmd.handler is None:
        cmd.show_usage(sys.stdout)
        return 0
    defaults = cfg.extra.get(cmd.path)
    if isinstance(defaults, dict) and cmd.name != "help":
        merged = {}
        for k, v in defaults.items():
            merged[str(k)] = v if isinstance(v, bool) else str(v)
        merged.update(assoc)
        assoc = merged
    rc = cmd.invoke(rest, assoc)
    return rc or 0


def run_alias(alias, root, cfg, argv, positional, assoc):
    aliases = cfg.aliases
    if alias == "@all" and not aliases:
        raise CommandError("Cannot use '@all' when no aliases are registered.")
    if alias not in aliases:
        msg = "Alias '%s' not found." % alias
        suggestion = get_suggestion(alias, list(aliases), 2)
        if suggestion:
            msg += "\nDid you mean '%s'?" % suggestion
        raise CommandError(msg)
    definition = aliases[alias]
    if isinstance(definition, list):
        members, invalid = expand_group(alias, aliases)
        if invalid:
            raise CommandError("Group '%s' contains one or more invalid aliases: %s." % (
                alias, ", ".join(invalid)))
        final_rc = 0
        for member in members:
            out(member)
            try:
                rc = run_single_alias(member, aliases[member], root, cfg, argv, positional, assoc)
            except CommandError as e:
                emit_error(e, sensitive=e.sensitive)
                rc = e.code
            if rc:
                final_rc = rc
        return final_rc
    return run_single_alias(alias, definition, root, cfg, argv, positional, assoc)


def run_single_alias(name, definition, root, cfg, argv, positional, assoc):
    if not isinstance(definition, dict):
        definition = {}
    ssh = definition.get("ssh")
    if ssh:
        return run_remote(ssh, definition.get("path"), argv)
    saved = dict(cfg.values)
    try:
        for k, v in definition.items():
            if k in CONFIG_SPEC:
                cfg.values[k] = v
        return run_command(root, cfg, positional, assoc)
    finally:
        cfg.values = saved


def is_completion(positional):
    return positional[:2] in (["cli", "completion"], ["cli", "completions"])


# ---------------------------------------------------------------------------
# External process execution
# ---------------------------------------------------------------------------

OBFUSCATED = "******"


class ProcessRun(object):
    """Structured result of an external command execution."""

    def __init__(self, stdout, stderr, command, return_code, run_time, cwd=None, env=None):
        self.stdout = stdout
        self.stderr = stderr
        self.command = command
        self.return_code = return_code
        self.run_time = run_time
        self.cwd = cwd
        self.env = env

    @property
    def success(self):
        return self.return_code == 0

    def __repr__(self):
        return "ProcessRun(command=%r, return_code=%r, run_time=%.3f)" % (
            self.command, self.return_code, self.run_time)


def _command_text(command):
    if isinstance(command, (list, tuple)):
        return " ".join(shell_quote(c) for c in command)
    return str(command)


def obfuscate(text, obfuscate_list=None):
    text = str(text)
    for item in obfuscate_list or ():
        if item is None:
            continue
        item = str(item)
        if item:
            text = text.replace(item, OBFUSCATED)
    return text


def _warn_minus_one(rc):
    if rc == -1:
        warning("Spawned process returned exit code -1, which could be caused by the signal "
                "handling configuration of the runtime (e.g. SIGCHLD being ignored or a "
                "custom signal handler). Results may be unreliable.")


def proc_run(command, cwd=None, env=None, obfuscate_list=None, stdin=None):
    """Run an external command and return a ProcessRun with outputs and runtime."""
    import subprocess
    text = _command_text(command)
    debug("Running command: %s" % obfuscate(text, obfuscate_list), "exec")
    shell = not isinstance(command, (list, tuple))
    start = time.time()
    try:
        p = subprocess.Popen(command, shell=shell, cwd=cwd, env=env,
                             stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out_b, err_b = p.communicate(stdin.encode() if isinstance(stdin, str) else stdin)
        rc = p.returncode
        stdout = out_b.decode("utf-8", "replace")
        stderr = err_b.decode("utf-8", "replace")
    except OSError as e:
        stdout, stderr, rc = "", str(e), 127
    run_time = time.time() - start
    if stdout:
        debug("STDOUT: %s" % obfuscate(stdout.rstrip("\n"), obfuscate_list), "exec")
    if stderr:
        debug("STDERR: %s" % obfuscate(stderr.rstrip("\n"), obfuscate_list), "exec")
    debug("Return code: %d" % rc, "exec")
    _warn_minus_one(rc)
    return ProcessRun(stdout, stderr, text, rc, run_time, cwd, env)


def proc_succeeds(command, cwd=None, env=None, obfuscate_list=None):
    """Run a command and return True when it exits with code 0."""
    return proc_run(command, cwd=cwd, env=env, obfuscate_list=obfuscate_list).return_code == 0


def runtime_global_args():
    """Global flags of the current invocation, to be forwarded to child invocations."""
    result = []
    for k, v in (Runtime.runtime_args or {}).items():
        if isinstance(v, list):
            for item in v:
                result.append("--%s=%s" % (k, item))
        elif v is True:
            result.append("--%s" % k)
        elif v is False:
            result.append("--no-%s" % k)
        else:
            result.append("--%s=%s" % (k, v))
    return result


def run_tool(command, return_mode=False, parse=None, exit_error=True, obfuscate_list=None):
    """Re-dispatch an appctl command as a child process.

    ``return_mode``: False (stream output, return exit code), True/'stdout',
    'stderr', 'return_code' or 'all' (ProcessRun). ``parse='json'`` decodes stdout.
    """
    import shlex
    args = shlex.split(command) if isinstance(command, str) else list(command)
    argv = [sys.executable, os.path.abspath(__file__)] + args
    have = set(a.split("=", 1)[0] for a in args if a.startswith("--"))
    for g in runtime_global_args():
        if g.split("=", 1)[0] not in have:
            argv.append(g)
    env = dict(os.environ)
    cfg = Runtime.config
    if cfg is not None and cfg.global_path:
        env["APPCTL_CONFIG_PATH"] = cfg.global_path
    if not return_mode and parse is None:
        import subprocess
        debug("Running command: %s" % obfuscate(_command_text(argv), obfuscate_list), "exec")
        sys.stdout.flush()
        sys.stderr.flush()
        rc = subprocess.call(argv, env=env)
        debug("Return code: %d" % rc, "exec")
        _warn_minus_one(rc)
        if rc and exit_error:
            raise CommandError("Command '%s' failed with exit code %d." % (
                obfuscate(" ".join(args), obfuscate_list), rc), code=rc)
        return rc
    result = proc_run(argv, env=env, obfuscate_list=obfuscate_list)
    if result.return_code and exit_error:
        if result.stderr:
            sys.stderr.write(result.stderr)
        raise CommandError("Command '%s' failed with exit code %d." % (
            obfuscate(" ".join(args), obfuscate_list), result.return_code),
            code=result.return_code)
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
    return value.strip() if isinstance(value, str) else value


# ---------------------------------------------------------------------------
# File cache
# ---------------------------------------------------------------------------

CACHE_TTL = 15552000                 # ~6 months
CACHE_MAX_SIZE = 300 * 1024 * 1024   # 300 MB


def _env_int(name, default):
    v = os.environ.get(name)
    try:
        return int(v) if v not in (None, "") else default
    except ValueError:
        return default


class FileCache(object):
    def __init__(self, cache_dir=None, ttl=None, max_size=None):
        if cache_dir is None:
            cache_dir = os.environ.get("APPCTL_CACHE_DIR") or os.path.join(root_dir(), ".cache")
        self.root = os.path.abspath(os.path.expanduser(cache_dir))
        self.ttl = int(ttl if ttl is not None else _env_int("APPCTL_CACHE_EXPIRY", CACHE_TTL))
        self.max_size = int(max_size if max_size is not None else
                            _env_int("APPCTL_CACHE_MAX_SIZE", CACHE_MAX_SIZE))
        self.enabled = self._ensure_dir(self.root)

    @staticmethod
    def _ensure_dir(path):
        if os.path.isdir(path):
            return os.access(path, os.W_OK | os.X_OK)
        try:
            os.makedirs(path)
            return True
        except OSError as e:
            warning("Failed to create directory '%s': %s." % (path, e.strerror or str(e)))
            return False

    # -- keys -----------------------------------------------------------------
    @staticmethod
    def sanitize_key(key):
        import hashlib
        key = str(key)
        segments = []
        for seg in re.split(r"[/\\]+", key):
            if seg in ("", ".", ".."):
                continue
            clean = re.sub(r"[^A-Za-z0-9._-]", "-", seg).lstrip(".") or "-"
            segments.append(clean[:200])
        joined = "/".join(segments) or "-"
        if joined != key:
            digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]
            base = segments[-1] if segments else "-"
            name = "%s-%s" % (base, digest)
            segments = (segments[:-1] if segments else []) + [name]
            joined = "/".join(segments)
        return joined

    def filename(self, key):
        return os.path.join(self.root, *self.sanitize_key(key).split("/"))

    # -- read/write -----------------------------------------------------------
    def has(self, key, ttl=None):
        if not self.enabled:
            return False
        path = self.filename(key)
        if not os.path.isfile(path):
            return False
        ttl = self.ttl if ttl is None else int(ttl)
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
        try:
            mode = "wb" if isinstance(contents, bytes) else "w"
            with open(path, mode) as fh:
                fh.write(contents)
            now = time.time()
            os.utime(path, (now, now))
        except OSError:
            return False
        return path

    def import_file(self, key, source):
        import shutil
        if not self.enabled:
            return False
        path = self.filename(key)
        if not self._ensure_dir(os.path.dirname(path)):
            return False
        try:
            shutil.copyfile(source, path)
            now = time.time()
            os.utime(path, (now, now))
        except OSError:
            return False
        return path

    def export_file(self, key, target, ttl=None):
        import shutil
        path = self.has(key, ttl)
        if not path:
            return False
        try:
            shutil.copyfile(path, target)
        except OSError:
            return False
        return target

    def remove(self, key):
        path = self.filename(key)
        try:
            os.remove(path)
            return True
        except OSError:
            return False

    # -- maintenance ----------------------------------------------------------
    def _entries(self):
        entries = []
        for dirpath, _dirs, files in os.walk(self.root):
            for f in files:
                p = os.path.join(dirpath, f)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                entries.append((st.st_mtime, os.path.relpath(p, self.root), p, st.st_size))
        return entries

    def clean(self):
        """Remove expired entries, then evict least recently used until under max size."""
        if not self.enabled:
            return []
        removed = []
        now = time.time()
        remaining = []
        for mtime, rel, path, size in self._entries():
            if self.ttl > 0 and mtime + self.ttl < now:
                try:
                    os.remove(path)
                    removed.append(rel)
                except OSError:
                    remaining.append((mtime, rel, path, size))
            else:
                remaining.append((mtime, rel, path, size))
        total = sum(e[3] for e in remaining)
        if total > self.max_size:
            # Oldest first; ties broken by relative path for determinism.
            for mtime, rel, path, size in sorted(remaining, key=lambda e: (e[0], e[1])):
                if total <= self.max_size:
                    break
                try:
                    os.remove(path)
                    removed.append(rel)
                    total -= size
                except OSError:
                    pass
        return removed

    def clear(self):
        if not self.enabled:
            return []
        removed = []
        for _m, rel, path, _s in self._entries():
            try:
                os.remove(path)
                removed.append(rel)
            except OSError:
                pass
        return removed


_CACHE = []


def get_cache():
    if not _CACHE:
        _CACHE.append(FileCache())
    return _CACHE[0]


# ---------------------------------------------------------------------------
# Archive extraction
# ---------------------------------------------------------------------------

def archive_type(path):
    lower = path.lower()
    if lower.endswith(".zip"):
        return "zip"
    if lower.endswith(".tar.gz"):
        return "tar.gz"
    return None


def _single_top_dir(root):
    entries = [e for e in os.listdir(root) if e != "__MACOSX" and not e.startswith("._")]
    if len(entries) == 1 and os.path.isdir(os.path.join(root, entries[0])) \
            and not os.path.islink(os.path.join(root, entries[0])):
        return os.path.join(root, entries[0])
    return root


def _safe_member(name):
    norm = os.path.normpath(name.replace("\\", "/"))
    return not (os.path.isabs(norm) or norm == ".." or norm.startswith(".." + os.sep))


def _extract_zip(archive, tmp):
    try:
        import zipfile
    except ImportError:
        raise CommandError("Extracting a zip file requires the zipfile extension.")
    try:
        with zipfile.ZipFile(archive) as zf:
            for member in zf.infolist():
                if not _safe_member(member.filename):
                    continue
                zf.extract(member, tmp)
    except (zipfile.BadZipFile, OSError, RuntimeError) as e:
        raise CommandError("Failed to extract zip archive '%s': %s" % (archive, e))


def _extract_tar(archive, tmp):
    import tarfile
    try:
        with tarfile.open(archive, "r:gz") as tf:
            members = [m for m in tf.getmembers()
                       if _safe_member(m.name) and (m.isfile() or m.isdir())]
            try:
                tf.extractall(tmp, members=members, filter="data")
            except TypeError:
                tf.extractall(tmp, members=members)
        return
    except (tarfile.TarError, OSError, EOFError, ValueError) as e:
        warning("Failed to extract '%s' (%s), retrying with system tar." % (archive, e))
    result = proc_run(["tar", "-xzf", archive, "-C", tmp])
    if result.return_code != 0:
        raise CommandError("Failed to extract tar.gz archive '%s': %s" % (
            archive, (result.stderr or "").strip() or "exit code %d" % result.return_code))


def _copy_overwrite(src_root, dest):
    import shutil
    failed = []
    if not os.path.isdir(dest):
        try:
            os.makedirs(dest)
        except OSError as e:
            raise CommandError("Failed to create directory '%s': %s." % (dest, e.strerror or e))
    for dirpath, dirs, files in os.walk(src_root):
        dirs.sort()
        rel_dir = os.path.relpath(dirpath, src_root)
        target_dir = dest if rel_dir == "." else os.path.join(dest, rel_dir)
        if not os.path.isdir(target_dir):
            try:
                os.makedirs(target_dir)
            except OSError:
                pass
        for f in sorted(files):
            rel = f if rel_dir == "." else os.path.join(rel_dir, f)
            src = os.path.join(dirpath, f)
            target = os.path.join(dest, rel)
            if os.path.lexists(target) and not os.access(target, os.W_OK):
                warning("Unable to copy '%s' to current directory." % rel)
                failed.append(rel)
                continue
            try:
                shutil.copyfile(src, target)
                try:
                    shutil.copymode(src, target)
                except OSError:
                    pass
            except OSError:
                warning("Unable to copy '%s' to current directory." % rel)
                failed.append(rel)
    return failed


def extract_archive(archive, dest):
    import shutil
    import tempfile
    kind = archive_type(archive)
    if kind is None:
        raise CommandError("Extraction only supported for '.zip' and '.tar.gz' file types.")
    if not os.path.isfile(archive):
        raise CommandError("Archive '%s' does not exist." % archive)
    try:
        tmp = tempfile.mkdtemp(prefix="appctl-extract-")
    except OSError:
        if not os.path.isdir(dest):
            os.makedirs(dest)
        tmp = tempfile.mkdtemp(prefix=".appctl-extract-", dir=dest)
    try:
        if kind == "zip":
            _extract_zip(archive, tmp)
        else:
            _extract_tar(archive, tmp)
        failed = _copy_overwrite(_single_top_dir(tmp), dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if failed:
        raise CommandError("There was an error overwriting existing files (%d could not be "
                           "overwritten)." % len(failed))


def h_cli_update_archive(cmd, args, assoc):
    archive = assoc.get("archive")
    if not isinstance(archive, str) or archive == "":
        raise CommandError("The --archive parameter requires a path to an archive file.")
    kind = archive_type(archive)
    if kind is None:
        raise CommandError("Extraction only supported for '.zip' and '.tar.gz' file types.")
    archive = os.path.abspath(os.path.expanduser(archive))
    if not os.path.isfile(archive):
        raise CommandError("Archive '%s' does not exist." % archive)
    cfg = Runtime.config
    dest = (cfg["path"] if cfg is not None else None) or os.getcwd()
    dest = os.path.abspath(os.path.expanduser(str(dest)))
    try:
        get_cache().clean()
    except OSError:
        pass
    extract_archive(archive, dest)
    success("Extracted '%s' to '%s'." % (os.path.basename(archive), dest))
    return 0


# ---------------------------------------------------------------------------
# Persistent state database (sqlite)
# ---------------------------------------------------------------------------

import sqlite3


def db_dir():
    return os.path.join(root_dir(), "db")


def db_path():
    return os.path.join(db_dir(), "appctl.sqlite")


def db_timestamp(t=None):
    """Deterministic, machine-parseable UTC timestamp (ISO 8601)."""
    if t is None:
        t = time.time()
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


class Database(object):
    _instance = None

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS options ("
        " key TEXT PRIMARY KEY NOT NULL,"
        " value TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS migrations ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " name TEXT NOT NULL,"
        " type TEXT NOT NULL,"
        " modified_on TEXT NOT NULL,"
        " UNIQUE(name, type))",
        "CREATE TABLE IF NOT EXISTS projects ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " name TEXT NOT NULL UNIQUE,"
        " path TEXT NOT NULL)",
    )

    def __init__(self, path=None):
        self.path = path or db_path()
        try:
            d = os.path.dirname(self.path)
            if d and not os.path.isdir(d):
                os.makedirs(d, exist_ok=True)
            self.conn = sqlite3.connect(self.path)
        except (OSError, sqlite3.Error) as e:
            raise CommandError("Unable to initialize connection to appctl sqlite database: %s"
                               % (e.strerror if isinstance(e, OSError) and e.strerror else e))
        try:
            with self.conn:
                for stmt in self.SCHEMA:
                    self.conn.execute(stmt)
        except sqlite3.Error as e:
            raise CommandError("Encountered Error while creating table: %s" % e)

    @classmethod
    def get(cls):
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset(cls):
        if cls._instance is not None:
            try:
                cls._instance.conn.close()
            except sqlite3.Error:
                pass
        cls._instance = None

    # -- options ---------------------------------------------------------
    def get_option(self, key):
        row = self.conn.execute("SELECT value FROM options WHERE key = ?",
                                (str(key),)).fetchone()
        if row is None:
            return False
        return str(row[0])

    def set_option(self, key, value):
        with self.conn:
            self.conn.execute(
                "INSERT INTO options (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(key), str(value)))
        return True

    def delete_option(self, key):
        with self.conn:
            self.conn.execute("DELETE FROM options WHERE key = ?", (str(key),))

    def list_options(self):
        rows = self.conn.execute("SELECT key, value FROM options ORDER BY key ASC").fetchall()
        return [(str(k), str(v)) for k, v in rows]

    # -- migrations ------------------------------------------------------
    def get_migrations(self, type=None):
        if type is None:
            rows = self.conn.execute(
                "SELECT id, name, type, modified_on FROM migrations "
                "ORDER BY modified_on ASC, id ASC").fetchall()
        else:
            rows = self.conn.execute(
                "SELECT id, name, type, modified_on FROM migrations WHERE type = ? "
                "ORDER BY modified_on ASC, id ASC", (str(type),)).fetchall()
        return [{"id": r[0], "name": r[1], "type": r[2], "modified_on": r[3]} for r in rows]

    def has_migration(self, name, type):
        row = self.conn.execute("SELECT 1 FROM migrations WHERE name = ? AND type = ?",
                                (str(name), str(type))).fetchone()
        return row is not None

    def add_migration(self, name, type):
        with self.conn:
            self.conn.execute(
                "INSERT INTO migrations (name, type, modified_on) VALUES (?, ?, ?) "
                "ON CONFLICT(name, type) DO UPDATE SET modified_on = excluded.modified_on",
                (str(name), str(type), db_timestamp()))

    def remove_migration(self, name, type):
        with self.conn:
            self.conn.execute("DELETE FROM migrations WHERE name = ? AND type = ?",
                              (str(name), str(type)))


def get_option(key):
    return Database.get().get_option(key)


def set_option(key, value):
    return Database.get().set_option(key, value)


def run_migrations(migrations, type="core"):
    """Apply (name, callable) migrations not yet recorded; record on success."""
    db = Database.get()
    applied = []
    for name, fn in migrations:
        if db.has_migration(name, type):
            continue
        fn()
        db.add_migration(name, type)
        applied.append(name)
    return applied


def rollback_migration(name, type="core", fn=None):
    db = Database.get()
    if not db.has_migration(name, type):
        return False
    if fn is not None:
        fn()
    db.remove_migration(name, type)
    return True


# ---------------------------------------------------------------------------
# Container runtime, compose, volumes and networks
# ---------------------------------------------------------------------------

RUNTIME_BIN = "docker"
TOOL_LABEL = "io.appctl.tool"
PROJECT_LABEL = "io.appctl.project"
COMPOSE_BASE_FILES = ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")
COMPOSE_OVERRIDE_FILES = ("docker-compose.override.yml", "docker-compose.override.yaml",
                          "compose.override.yml", "compose.override.yaml")
COMPOSE_OVERRIDE_DIR = "compose.d"


def runtime_bin():
    return os.environ.get("APPCTL_CONTAINER_RUNTIME") or RUNTIME_BIN


def runtime_installed():
    import shutil
    return shutil.which(runtime_bin()) is not None


def require_runtime():
    if not runtime_installed():
        raise CommandError("Container runtime is not installed. Please install the container "
                           "runtime to run AppCtl.")


def current_platform():
    """'darwin' or 'linux' (anything non-darwin behaves like linux)."""
    plat = os.environ.get("APPCTL_PLATFORM") or sys.platform
    return "darwin" if plat.lower().startswith("darwin") else "linux"


def _truthy(value):
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in ("1", "true", "yes", "on", "y")


# -- naming ------------------------------------------------------------------

def get_project_prefix(project):
    """Deterministic, runtime-safe prefix for project-scoped resources."""
    name = os.path.basename(os.path.normpath(str(project))) if os.sep in str(project) else str(project)
    prefix = re.sub(r"[^a-z0-9]", "", name.lower())
    return prefix or "appctl"


get_docker_project_prefix = get_project_prefix


def volume_name(project, name):
    return "%s_%s" % (get_project_prefix(project), name)


def network_name(project):
    return "%s_network" % get_project_prefix(project)


# -- compose files -----------------------------------------------------------

def is_compose_file(path):
    if not os.path.isfile(path):
        return False
    if os.path.splitext(path)[1].lower() not in (".yml", ".yaml"):
        return False
    import yaml
    try:
        with open(path, "r") as fh:
            data = yaml.safe_load(fh)
    except (OSError, yaml.YAMLError):
        return False
    if not isinstance(data, dict):
        return False
    keys = ("services", "version", "volumes", "networks", "configs", "secrets", "name")
    return any(k in data for k in keys) or any(str(k).startswith("x-") for k in data)


def find_compose_project_dir(start=None):
    d = os.path.abspath(start or os.getcwd())
    while True:
        for name in COMPOSE_BASE_FILES:
            if os.path.isfile(os.path.join(d, name)):
                return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def base_compose_file(project_dir):
    for name in COMPOSE_BASE_FILES:
        p = os.path.join(project_dir, name)
        if os.path.isfile(p):
            return p
    return None


def discovered_overrides(project_dir):
    found = []
    for name in COMPOSE_OVERRIDE_FILES:
        p = os.path.join(project_dir, name)
        if os.path.isfile(p):
            found.append(p)
    d = os.path.join(project_dir, COMPOSE_OVERRIDE_DIR)
    if os.path.isdir(d):
        for name in sorted(os.listdir(d)):
            found.append(os.path.join(d, name))
    return found


def compose_files(project_dir, custom=None):
    """Ordered list of compose files: base first, then overrides."""
    if custom is None and Runtime.config is not None:
        custom = Runtime.config["custom-compose"]
    project_dir = os.path.abspath(project_dir)
    files = []
    base = base_compose_file(project_dir)
    if base and is_compose_file(base):
        files.append(base)
    if custom not in (None, False, True) and str(custom).strip() != "":
        custom = str(custom)
        path = os.path.expanduser(custom)
        if not os.path.isabs(path):
            cand = os.path.abspath(path)
            alt = os.path.join(project_dir, path)
            path = cand if os.path.exists(cand) or not os.path.exists(alt) else alt
        if not os.path.exists(path):
            warning("File: %s does not exist. Falling back to default compose file." % custom)
            overrides = discovered_overrides(project_dir)
        else:
            overrides = [path]
    else:
        overrides = discovered_overrides(project_dir)
    for p in overrides:
        if is_compose_file(p) and os.path.abspath(p) not in [os.path.abspath(f) for f in files]:
            files.append(p)
    return files


def _deep_merge(base, new):
    if isinstance(base, dict) and isinstance(new, dict):
        result = dict(base)
        for k, v in new.items():
            result[k] = _deep_merge(base[k], v) if k in base else v
        return result
    return new


def merged_compose_config(project_dir, custom=None):
    import yaml
    merged = {}
    for path in compose_files(project_dir, custom):
        with open(path, "r") as fh:
            data = yaml.safe_load(fh) or {}
        merged = _deep_merge(merged, data)
    return merged


def compose_cmd(project_dir, args, custom=None):
    cmd = [runtime_bin(), "compose"]
    for f in compose_files(project_dir, custom):
        cmd += ["-f", f]
    return cmd + list(args)


def get_services(project_dir, custom=None):
    services = merged_compose_config(project_dir, custom).get("services") or {}
    return [str(s) for s in services] if isinstance(services, dict) else []


def service_exists(service, project_dir, custom=None):
    return str(service) in get_services(project_dir, custom)


# -- containers --------------------------------------------------------------

def container_status(container):
    """'running', 'exited' or False when the container does not exist."""
    require_runtime()
    r = proc_run([runtime_bin(), "inspect", "-f", "{{.State.Status}}", str(container)])
    if r.return_code != 0:
        return False
    status = r.stdout.strip().lower()
    if status == "running":
        return "running"
    if status:
        return "exited"
    return False


def start_container(container):
    return proc_succeeds([runtime_bin(), "start", str(container)])


def stop_container(container):
    return proc_succeeds([runtime_bin(), "stop", str(container)])


def restart_container(container):
    return proc_succeeds([runtime_bin(), "restart", str(container)])


def create_container(container, project_dir=None, services=None):
    if project_dir is None:
        project_dir = find_compose_project_dir()
    if project_dir is None:
        raise CommandError("Unable to find a compose file to create container '%s'." % container)
    return compose_up(project_dir, services)


def boot_container(container, project_dir=None, services=None):
    status = container_status(container)
    if status == "exited":
        return start_container(container)
    if status == "running":
        return True
    return create_container(container, project_dir, services)


def compose_up(project_dir, services=None, custom=None):
    args = ["up", "-d"]
    if services:
        args += [str(s) for s in (services if isinstance(services, (list, tuple)) else [services])]
    return proc_succeeds(compose_cmd(project_dir, args, custom), cwd=project_dir)


def compose_down(project_dir, custom=None):
    return proc_succeeds(compose_cmd(project_dir, ["down", "-v", "--remove-orphans"], custom),
                         cwd=project_dir)


def exec_args(project_dir, service, command, user=None, shell="sh", shell_wrapper=False,
              tty=None, custom=None):
    args = ["exec"]
    skip_tty = Runtime.config is not None and _truthy(Runtime.config["skip-tty"])
    if skip_tty or tty is False:
        args.append("-T")
    if user:
        args += ["--user=%s" % user]
    args.append(str(service))
    if shell_wrapper:
        cmd_text = command if isinstance(command, str) else " ".join(shell_quote(c) for c in command)
        args += [shell or "sh", "-c", cmd_text]
    else:
        import shlex
        args += shlex.split(command) if isinstance(command, str) else list(command)
    return compose_cmd(project_dir, args, custom)


def exec_in_container(project_dir, service, command, user=None, shell="sh", shell_wrapper=False,
                      custom=None):
    import subprocess
    argv = exec_args(project_dir, service, command, user, shell, shell_wrapper, custom=custom)
    debug("Running command: %s" % _command_text(argv), "exec")
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        return subprocess.call(argv, cwd=project_dir) == 0
    except OSError:
        return False


# -- volumes -----------------------------------------------------------------

def volume_exists(name):
    return proc_succeeds([runtime_bin(), "volume", "inspect", str(name)])


def create_volumes(project, volumes, project_dir=None, update_symlink=True):
    """Create persistent project volumes. Returns the list of created names."""
    created = []
    for vol in volumes or []:
        if _truthy(vol.get("skip_volume")):
            continue
        name = volume_name(project, vol["name"])
        if volume_exists(name):
            continue
        cmd = [runtime_bin(), "volume", "create",
               "--label", "%s=1" % TOOL_LABEL,
               "--label", "%s=%s" % (PROJECT_LABEL, project), name]
        if not proc_succeeds(cmd):
            raise CommandError("Unable to create volume %s." % name)
        created.append(name)
        if update_symlink and project_dir and current_platform() == "linux" and vol.get("path_to_symlink"):
            r = proc_run([runtime_bin(), "volume", "inspect", "-f", "{{.Mountpoint}}", name])
            mountpoint = r.stdout.strip()
            link = vol["path_to_symlink"]
            if not os.path.isabs(link):
                link = os.path.join(project_dir, link)
            if mountpoint:
                try:
                    os.makedirs(os.path.dirname(link), exist_ok=True)
                    if os.path.islink(link):
                        os.unlink(link)
                    if not os.path.exists(link):
                        os.symlink(mountpoint, link)
                except OSError as e:
                    warning("Unable to create symlink %s: %s" % (link, e))
    return created


def get_mounting_volume_array(project, volumes, project_dir=None):
    plat = current_platform()
    mounts = []
    for vol in volumes or []:
        if plat == "darwin" and _truthy(vol.get("skip_darwin")):
            continue
        if plat == "linux" and _truthy(vol.get("skip_linux")):
            continue
        if plat == "darwin" and vol.get("path_to_symlink"):
            src = vol["path_to_symlink"]
            if project_dir and not os.path.isabs(src):
                src = os.path.join(project_dir, src)
        else:
            src = volume_name(project, vol["name"])
        mounts.append("%s:%s" % (src, vol["path"]))
    return mounts


# -- networks ----------------------------------------------------------------

def create_network(name, project=None):
    cmd = [runtime_bin(), "network", "create", "--label", "%s=1" % TOOL_LABEL]
    if project:
        cmd += ["--label", "%s=%s" % (PROJECT_LABEL, project)]
    return proc_succeeds(cmd + [str(name)])


def connect_network(name, container):
    if proc_succeeds([runtime_bin(), "network", "connect", str(name), str(container)]):
        out("Site connected to %s." % container)
        return True
    raise CommandError("There was some error connecting to %s." % container)


def disconnect_network(name, container):
    if proc_succeeds([runtime_bin(), "network", "disconnect", str(name), str(container)]):
        log_write("INFO", "[%s] Disconnected from Docker network of site %s" % (container, name))
        return True
    warning("Error in disconnecting from Docker network of %s" % container)
    return False


def rm_network(name):
    return proc_succeeds([runtime_bin(), "network", "rm", str(name)])


def network_exists(name):
    return proc_succeeds([runtime_bin(), "network", "inspect", str(name)])


# -- commands ----------------------------------------------------------------

def site_project_dir(args):
    cfg = Runtime.config
    if args:
        name = args[0]
        if os.path.isdir(name) and base_compose_file(name):
            return os.path.abspath(name)
        base = (cfg["projects_path"] if cfg is not None else None) or os.path.join(root_dir(), "sites")
        d = os.path.join(os.path.expanduser(str(base)), name)
        if not base_compose_file(d):
            raise CommandError("Site %s does not exist." % name)
        return d
    if cfg is not None and cfg["path"]:
        d = find_compose_project_dir(cfg["path"])
    else:
        d = find_compose_project_dir()
    if d is None:
        raise CommandError("Could not find a compose file in the current directory or its parents.")
    return d


def h_site_config(cmd, args, assoc):
    project_dir = site_project_dir(args)
    if assoc.get("services") not in (None, False):
        for s in get_services(project_dir):
            data_out(s)
        return 0
    import yaml
    data_out(yaml.safe_dump(merged_compose_config(project_dir), default_flow_style=False,
                            sort_keys=False).rstrip("\n"))
    return 0


# ---------------------------------------------------------------------------
# Version upgrade infrastructure
# ---------------------------------------------------------------------------
#
# Conventions
# -----------
# * Migration artifacts are Python files named ``<YYYYMMDDHHMMSS>_<description>.py``
#   that define ``up()`` and (optionally) ``down()`` (``migrate``/``revert`` are
#   accepted as aliases).
# * Database migrations live in ``migrations/db/`` and custom container
#   migrations in ``migrations/container/``, both relative to a *source*:
#     - the tool itself: the directory containing appctl.py (source ``appctl``)
#       or ``$APPCTL_MIGRATIONS_DIR`` when set;
#     - every installed extension under ``packages_dir()``: either
#       ``<packages>/<pkg>/`` or ``<packages>/<vendor>/<pkg>/`` (source
#       ``<pkg>`` / ``<vendor>/<pkg>``).
# * A migration is recorded in the ``migrations`` table as
#   ``name = "<source>:<file stem>"`` and ``type = "db" | "container"``, so
#   same-named files from different sources stay distinct.
# * Pending migrations are ordered by (file stem, source, path) ascending.

TOOL_SOURCE = "appctl"
MIGRATION_KINDS = ("db", "container")
MIN_DISK_SPACE = 5 * 1024 ** 3
COMPOSE_MIN_VERSION = "2.0.0"
COMPOSE_TARGET_VERSION = "2.27.0"
UPGRADE_ERROR = "There was some error while migrating. Please check logs."
DISK_ERROR = ("A minimum 5GB disk space is required to run the upgrade. "
              "Please free up some space and try again.")

# Target image versions managed by the tool (exact tag strings).
IMAGE_VERSIONS = {
    "appctl/nginx-proxy": "v1.0.0",
    "appctl/php": "v1.0.0",
    "appctl/nginx": "v1.0.0",
    "appctl/mariadb": "v1.0.0",
    "appctl/redis": "v1.0.0",
}


class UpgradeStepError(Exception):
    """A step of the upgrade failed; message already reported."""


def tool_version():
    return os.environ.get("APPCTL_VERSION") or VERSION


def tool_dir():
    return os.path.dirname(os.path.abspath(__file__))


# -- revertable steps ---------------------------------------------------------

class RevertableSteps(object):
    """Execute steps in order; on failure undo completed steps in reverse."""

    def __init__(self):
        self.steps = []
        self.done = []

    def add(self, name, up, down=None):
        self.steps.append((name, up, down))
        return self

    def execute(self):
        self.done = []
        for name, up, down in self.steps:
            debug("Executing step: %s" % name, "upgrade")
            try:
                up()
            except Exception as e:
                if not isinstance(e, UpgradeStepError):
                    log_write("ERROR", "Step '%s' failed: %s" % (name, e))
                self.rollback()
                raise
            self.done.append((name, up, down))
        return True

    def rollback(self):
        for name, _up, down in reversed(self.done):
            if down is None:
                continue
            debug("Reverting step: %s" % name, "upgrade")
            try:
                down()
            except Exception as e:     # undo failures are logged, rollback continues
                log_write("ERROR", "Unable to revert step '%s': %s" % (name, e))
        self.done = []


# -- migrations ----------------------------------------------------------------

class MigrationFileNotFound(Exception):
    pass


class Migration(object):
    def __init__(self, source, path, kind):
        self.source = source
        self.path = path
        self.kind = kind
        self.stem = os.path.splitext(os.path.basename(path))[0]
        self.record = "%s:%s" % (source, self.stem)
        self.module = None

    def sort_key(self):
        return (self.stem, self.source, self.path)

    def load(self):
        if not os.path.isfile(self.path):
            raise MigrationFileNotFound(self.path)
        import importlib.util
        modname = "appctl_migration_%s" % re.sub(r"[^A-Za-z0-9_]", "_", "%s_%s_%s" % (
            self.kind, self.source, self.stem))
        spec = importlib.util.spec_from_file_location(modname, self.path)
        if spec is None or spec.loader is None:
            raise MigrationFileNotFound(self.path)
        mod = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(mod)
        except FileNotFoundError:
            raise MigrationFileNotFound(self.path)
        self.module = mod
        return mod

    def _call(self, names):
        mod = self.module or self.load()
        for n in names:
            fn = getattr(mod, n, None)
            if callable(fn):
                return fn()
        return None

    def up(self):
        mod = self.module or self.load()
        if not any(callable(getattr(mod, n, None)) for n in ("up", "migrate")):
            raise RuntimeError("Migration %s does not define up()." % self.path)
        return self._call(("up", "migrate"))

    def down(self):
        return self._call(("down", "revert"))


def migration_sources():
    """Ordered list of (source_name, base_dir)."""
    sources = [(TOOL_SOURCE, os.environ.get("APPCTL_MIGRATIONS_DIR") or tool_dir())]
    pdir = packages_dir()
    ext = []
    if os.path.isdir(pdir):
        for a in sorted(os.listdir(pdir)):
            pa = os.path.join(pdir, a)
            if not os.path.isdir(pa):
                continue
            if os.path.isdir(os.path.join(pa, "migrations")):
                ext.append((a, pa))
                continue
            for b in sorted(os.listdir(pa)):
                pb = os.path.join(pa, b)
                if os.path.isdir(os.path.join(pb, "migrations")):
                    ext.append(("%s/%s" % (a, b), pb))
    seen = set()
    result = []
    for name, base in sources + ext:
        key = os.path.realpath(base)
        if key in seen:
            continue
        seen.add(key)
        result.append((name, base))
    return result


MIGRATION_FILE_RE = re.compile(r"^[0-9].*\.py$")


def discover_migrations(kind):
    found = []
    for source, base in migration_sources():
        d = os.path.join(base, "migrations", kind)
        if not os.path.isdir(d):
            continue
        for fname in sorted(os.listdir(d)):
            if MIGRATION_FILE_RE.match(fname) and os.path.isfile(os.path.join(d, fname)):
                found.append(Migration(source, os.path.join(d, fname), kind))
    return found


def pending_migrations(kind):
    db = Database.get()
    pending = [m for m in discover_migrations(kind) if not db.has_migration(m.record, kind)]
    pending.sort(key=lambda m: m.sort_key())
    return pending


class MigrationBatch(object):
    """Run a batch of migrations with all-or-nothing semantics."""

    def __init__(self, kind, migrations):
        self.kind = kind
        self.migrations = migrations
        self.completed = []

    def run(self):
        db = Database.get()
        self.completed = []
        for m in self.migrations:
            debug("Running %s migration %s" % (self.kind, m.record), "migration")
            try:
                m.load()
                m.up()
                db.add_migration(m.record, self.kind)
            except MigrationFileNotFound as e:
                emit_error("Migration file not found: %s" % e)
                self.rollback()
                raise UpgradeStepError(str(e))
            except Exception as e:
                emit_error("Migration %s failed: %s" % (m.record, e))
                self.rollback()
                raise UpgradeStepError(str(e))
            self.completed.append(m)
            log_write("INFO", "Migrated %s (%s)" % (m.record, self.kind))

    def rollback(self):
        db = Database.get()
        for m in reversed(self.completed):
            try:
                m.down()
            except Exception as e:
                log_write("ERROR", "Unable to revert migration %s: %s" % (m.record, e))
            try:
                db.remove_migration(m.record, self.kind)
            except sqlite3.Error as e:
                log_write("ERROR", "Unable to remove migration record %s: %s" % (m.record, e))
        self.completed = []


# -- disk space ---------------------------------------------------------------

def _existing_ancestor(path):
    p = os.path.abspath(path)
    while not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return p


def free_space(path):
    import shutil
    try:
        return shutil.disk_usage(_existing_ancestor(path)).free
    except OSError:
        return None


def runtime_data_root():
    env = os.environ.get("APPCTL_RUNTIME_DATA_ROOT")
    if env:
        return env
    if not runtime_installed():
        return None
    r = proc_run([runtime_bin(), "info", "--format", "{{.DockerRootDir}}"])
    root = r.stdout.strip() if r.return_code == 0 else ""
    return root or None


def check_disk_space():
    paths = [root_dir()]
    data_root = runtime_data_root()
    if data_root:
        paths.append(data_root)
    for p in paths:
        free = free_space(p)
        debug("Free disk space at %s: %s" % (p, free), "upgrade")
        if free is not None and free < MIN_DISK_SPACE:
            raise CommandError(DISK_ERROR)


# -- semantic versions --------------------------------------------------------

def parse_semver(text):
    m = re.search(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?", str(text or ""))
    if not m:
        return None
    pre = m.group(4)
    return (int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0), pre)


def semver_lt(a, b):
    va, vb = parse_semver(a), parse_semver(b)
    if va is None or vb is None:
        return False
    if va[:3] != vb[:3]:
        return va[:3] < vb[:3]
    pa, pb = va[3], vb[3]
    if pa == pb:
        return False
    if pa is None:
        return False
    if pb is None:
        return True

    def ids(p):
        return [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in p.split(".")]
    return ids(pa) < ids(pb)


# -- images -------------------------------------------------------------------

def target_image_versions():
    path = os.environ.get("APPCTL_IMG_VERSIONS_FILE") or os.path.join(tool_dir(), "img-versions.json")
    if os.path.isfile(path):
        try:
            with open(path) as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
        except (OSError, ValueError) as e:
            raise CommandError("Unable to read image versions file '%s': %s" % (path, e))
    return dict(IMAGE_VERSIONS)


def local_images():
    """{repository: set(tags)} as observed in the container runtime."""
    r = proc_run([runtime_bin(), "images", "--format", "{{.Repository}}:{{.Tag}}"])
    result = {}
    if r.return_code != 0:
        return result
    for line in r.stdout.splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        repo, tag = line.rsplit(":", 1)
        result.setdefault(repo, set()).add(tag)
    return result


def changed_images(targets):
    """{image: (old_tag_or_None, new_tag)} for images needing an update."""
    db = Database.get()
    observed = local_images()
    changed = {}
    for img in sorted(targets):
        new = targets[img]
        stored = db.get_option(img)
        tags = observed.get(img, set())
        if stored == new and new in tags:
            continue
        if stored is not False and stored != new:
            old = stored
        elif tags:
            others = sorted(t for t in tags if t != new)
            old = others[0] if others else None
        else:
            old = None
        if old == new and new in tags:
            continue
        changed[img] = (old, new)
    return changed


def pull_images(changed):
    for img in sorted(changed):
        tag = changed[img][1]
        out("Pulling %s:%s" % (img, tag))
        if not proc_succeeds([runtime_bin(), "pull", "%s:%s" % (img, tag)]):
            emit_error("Unable to pull %s. Please check logs for more details." % img)
            raise UpgradeStepError("pull %s" % img)


def _split_image(ref):
    ref = str(ref).strip().strip("'\"")
    if "@" in ref:
        ref = ref.split("@", 1)[0]
    last = ref.rsplit("/", 1)[-1]
    if ":" in last:
        repo, tag = ref.rsplit(":", 1)
        return repo, tag
    return ref, None


IMAGE_LINE_RE = re.compile(r"^(\s*image:\s*)([\"']?)([^\s\"'#]+)([\"']?)(.*)$")


def rewrite_compose_images(text, mapping):
    """Replace tags of images in ``mapping`` ({repo: tag}). Returns (text, changed)."""
    changed = False
    lines = text.split("\n")
    for i, line in enumerate(lines):
        m = IMAGE_LINE_RE.match(line)
        if not m:
            continue
        repo, tag = _split_image(m.group(3))
        if repo in mapping and tag != mapping[repo]:
            lines[i] = "%s%s%s:%s%s%s" % (m.group(1), m.group(2), repo, mapping[repo],
                                          m.group(4), m.group(5))
            changed = True
    return "\n".join(lines), changed


def services_using(project_dir, repos):
    try:
        services = merged_compose_config(project_dir).get("services") or {}
    except Exception:
        return []
    found = []
    if not isinstance(services, dict):
        return found
    for name, svc in services.items():
        if isinstance(svc, dict) and svc.get("image"):
            if _split_image(svc["image"])[0] in repos:
                found.append(str(name))
    return sorted(found)


class ComposeImageUpgrade(object):
    """Revertable replacement of a compose project's containers with new images."""

    def __init__(self, label, project_dir, changed, only_changed_services=True):
        self.label = label
        self.project_dir = project_dir
        self.changed = changed
        self.only_changed = only_changed_services
        self.backups = {}
        self.services = []

    def up(self):
        new_map = {img: v[1] for img, v in self.changed.items()}
        self.services = services_using(self.project_dir, set(new_map))
        if not self.services:
            return
        try:
            for path in compose_files(self.project_dir):
                with open(path) as fh:
                    text = fh.read()
                new_text, changed = rewrite_compose_images(text, new_map)
                if changed:
                    self.backups[path] = text
                    with open(path, "w") as fh:
                        fh.write(new_text)
            out("Upgrading %s containers: %s" % (self.label, ", ".join(self.services)))
            if not compose_up(self.project_dir, self.services if self.only_changed else None):
                emit_error("Unable to upgrade %s containers." % self.label)
                raise UpgradeStepError(self.label)
        except Exception:
            # Undo this step's own partial work before the processor reverts the rest.
            try:
                self.down()
            except Exception as e:
                log_write("ERROR", "Unable to revert %s containers: %s" % (self.label, e))
            raise

    def down(self):
        for path, text in self.backups.items():
            with open(path, "w") as fh:
                fh.write(text)
        self.backups = {}
        if self.services and not compose_up(self.project_dir,
                                            self.services if self.only_changed else None):
            raise RuntimeError("Unable to restore %s containers." % self.label)


def global_services_dir():
    return os.environ.get("APPCTL_GLOBAL_SERVICES_DIR") or os.path.join(root_dir(), "services")


def recorded_projects():
    db = Database.get()
    rows = db.conn.execute("SELECT name, path FROM projects ORDER BY name ASC").fetchall()
    return [(str(n), str(p)) for n, p in rows]


# -- compose tool -------------------------------------------------------------

def compose_version():
    r = proc_run([runtime_bin(), "compose", "version", "--short"])
    if r.return_code != 0:
        return None
    return r.stdout.strip() or None


def compose_plugin_path():
    return os.environ.get("APPCTL_COMPOSE_PLUGIN_PATH") or os.path.join(
        os.path.expanduser("~"), ".docker", "cli-plugins", "docker-compose")


def compose_download_url():
    env = os.environ.get("APPCTL_COMPOSE_DOWNLOAD_URL")
    if env:
        return env
    import platform
    system = "darwin" if current_platform() == "darwin" else "linux"
    machine = platform.machine().lower()
    machine = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    return ("https://github.com/docker/compose/releases/download/v%s/docker-compose-%s-%s"
            % (COMPOSE_TARGET_VERSION, system, machine))


class ComposeToolUpgrade(object):
    def __init__(self):
        self.backup = None
        self.installed = False
        self.target = compose_plugin_path()

    def _restore(self):
        if self.installed:
            try:
                os.remove(self.target)
            except OSError:
                pass
        if self.backup and os.path.exists(self.backup):
            os.replace(self.backup, self.target)
        self.backup = None
        self.installed = False

    def up(self):
        current = compose_version()
        if current is None or not semver_lt(current, COMPOSE_MIN_VERSION):
            return
        out("Upgrading compose tool from %s." % current)
        import tempfile
        import urllib.request
        d = os.path.dirname(self.target) or "."
        try:
            os.makedirs(d, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".compose-", dir=d)
            os.close(fd)
            url = compose_download_url()
            if url.startswith("file://") or os.path.isfile(url):
                import shutil
                shutil.copyfile(url[7:] if url.startswith("file://") else url, tmp)
            else:
                urllib.request.urlretrieve(url, tmp)
            os.chmod(tmp, 0o755)
            if os.path.exists(self.target):
                self.backup = self.target + ".appctl-backup"
                os.replace(self.target, self.backup)
            os.replace(tmp, self.target)
            self.installed = True
            new = compose_version()
            if new is None or semver_lt(new, COMPOSE_MIN_VERSION):
                raise RuntimeError("upgraded compose tool is not working")
        except Exception as e:
            try:
                if "tmp" in locals() and os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            try:
                self._restore()
            except OSError as re_err:
                log_write("ERROR", "Unable to restore compose tool: %s" % re_err)
            warning("Unable to upgrade compose tool (%s). Keeping the existing version." % e)
            log_write("ERROR", "Compose tool upgrade failed: %s" % e)

    def down(self):
        self._restore()

    def finalize(self):
        if self.backup and os.path.exists(self.backup):
            try:
                os.remove(self.backup)
            except OSError:
                pass
        self.backup = None


# -- cleanup ------------------------------------------------------------------

def prune_old_resources(changed):
    rb = runtime_bin()
    for img in sorted(changed):
        old = changed[img][0]
        if old and old != changed[img][1]:
            r = proc_run([rb, "rmi", "%s:%s" % (img, old)])
            if r.return_code != 0:
                log_write("WARNING", "Unable to remove old image %s:%s" % (img, old))
    for cmd in ([rb, "image", "prune", "-f", "--filter", "label=%s" % TOOL_LABEL],
                [rb, "network", "prune", "-f", "--filter", "label=%s" % TOOL_LABEL]):
        try:
            r = proc_run(cmd)
            if r.return_code != 0:
                log_write("WARNING", "Cleanup failed: %s" % _command_text(cmd))
        except Exception as e:
            log_write("WARNING", "Cleanup failed: %s" % e)


# -- orchestration ------------------------------------------------------------

def maybe_upgrade():
    """Run the upgrade flow when the tool version differs from the stored one."""
    db = Database.get()
    current = tool_version()
    stored = db.get_option("version")
    if stored == current:
        return
    fresh = stored is False
    pending = {k: pending_migrations(k) for k in MIGRATION_KINDS}
    use_runtime = (not fresh) and runtime_installed()
    if fresh and not any(pending.values()):
        db.set_option("version", current)
        return

    # No mutation may happen before this check.
    check_disk_space()

    targets = target_image_versions()
    changed = changed_images(targets) if use_runtime else {}
    steps = RevertableSteps()
    compose_tool = ComposeToolUpgrade()
    if use_runtime:
        steps.add("compose tool upgrade", compose_tool.up, compose_tool.down)
    for kind in MIGRATION_KINDS:
        batch = MigrationBatch(kind, pending[kind])
        steps.add("%s migrations" % kind, batch.run, batch.rollback)
    if changed:
        steps.add("pull images", lambda: pull_images(changed))
        gdir = global_services_dir()
        if base_compose_file(gdir):
            g = ComposeImageUpgrade("global", gdir, changed, only_changed_services=True)
            steps.add("global containers", g.up, g.down)
        for name, path in recorded_projects():
            if not base_compose_file(path):
                debug("Skipping project %s: no compose file" % name, "upgrade")
                continue
            if not services_using(path, set(changed)):
                debug("Skipping project %s: no changed images" % name, "upgrade")
                continue
            p = ComposeImageUpgrade("project %s" % name, path, changed,
                                    only_changed_services=False)
            steps.add("project %s containers" % name, p.up, p.down)
    try:
        steps.execute()
    except Exception as e:
        if not isinstance(e, UpgradeStepError):
            log_write("ERROR", "Upgrade failed: %s" % e)
        raise CommandError(UPGRADE_ERROR)

    # Finalization.
    compose_tool.finalize()
    if use_runtime or fresh:
        for img in sorted(targets):
            if fresh or img in changed or db.get_option(img) is False:
                db.set_option(img, targets[img])
    db.set_option("version", current)
    if use_runtime:
        prune_old_resources(changed)
    log_write("INFO", "Upgraded appctl from %s to %s" % (stored, current))


# ---------------------------------------------------------------------------
# System requirements, first run, version checks, CLI management
# ---------------------------------------------------------------------------

PRODUCT = "AppCtl"
MIN_HOST_VERSION = "3.6.0"
EXEMPT_FAMILIES = ("cli", "config", "help")
RELEASES_URL = "https://api.github.com/repos/appctl/appctl/releases?per_page=100"
NIGHTLY_URL = "https://appctl.dev/nightly/NIGHTLY_VERSION"
NIGHTLY_PACKAGE_URL = "https://appctl.dev/nightly/appctl-nightly.py"
UPDATE_TYPES = ("major", "minor", "patch")
MACOS_UPDATE_ERROR = ("Self-update is not available. Please use your system package manager "
                      "to update.")

# Commands whose output is machine readable / shell consumable.
MACHINE_CLI = ("version", "cmd-dump", "param-dump", "alias", "aliases")
SILENT_CLI = ("has-command", "completion", "completions")
MACHINE_FORMATS = ("json", "csv", "yaml", "count", "ids", "var_export")


def host_runtime_bin():
    """Resolve the host runtime (interpreter) binary with deterministic precedence."""
    for var in ("APPCTL_RUNTIME_BIN", "APPCTL_RUNTIME_BIN_USED"):
        v = os.environ.get(var)
        if v:
            return v
    if sys.executable:
        return sys.executable
    return "python3"


def host_runtime_version():
    return os.environ.get("APPCTL_HOST_VERSION") or "%d.%d.%d" % tuple(sys.version_info[:3])


def binary_path():
    main_mod = sys.modules.get("__main__")
    f = getattr(main_mod, "__file__", None) or __file__
    return os.path.realpath(os.path.abspath(f))


def archive_mode():
    if _truthy(os.environ.get("APPCTL_ARCHIVE_MODE")):
        return True
    p = binary_path()
    return p.endswith(".pyz") or ".pyz" + os.sep in p


def is_nightly(version):
    return "nightly" in str(version or "").lower()


def is_interactive():
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def command_family(root, positional):
    if not positional:
        return "help"
    node = root.find_subcommand(positional[0])
    return node.name if node is not None else None


def output_mode(positional, assoc):
    """'silent', 'stderr' or 'stdout' for first-run / informational messaging."""
    if positional[:1] == ["cli"] and len(positional) > 1:
        if positional[1] in SILENT_CLI:
            return "silent"
        if positional[1] in MACHINE_CLI:
            return "stderr"
    fmt = assoc.get("format")
    if isinstance(fmt, str) and fmt in MACHINE_FORMATS:
        return "stderr"
    if assoc.get("porcelain") or isinstance(assoc.get("field"), str):
        return "stderr"
    return "stdout"


def emit_info(text, mode, kind=None):
    if mode == "silent" or Runtime.quiet:
        return
    stream = sys.stderr if mode == "stderr" else sys.stdout
    if kind == "Success":
        text = "%s %s" % (colorize_prefix("Success:", "Success"), text)
    stream.write(text + "\n")
    log_write("INFO", text)


# -- system requirement checks ------------------------------------------------

def _runtime_responsive():
    return proc_run([runtime_bin(), "info"]).return_code == 0


def check_runtime_running():
    attempts = max(1, _env_int("APPCTL_RUNTIME_CHECK_ATTEMPTS", 3))
    try:
        delay = float(os.environ.get("APPCTL_RUNTIME_CHECK_BACKOFF", "0.5"))
    except ValueError:
        delay = 0.5
    for i in range(attempts):
        if _runtime_responsive():
            return True
        if i < attempts - 1:
            debug("Container runtime not responding, retrying (%d/%d)" % (i + 1, attempts),
                  "bootstrap")
            time.sleep(min(delay * (2 ** i), 5.0))
    msg = ("Container runtime is not installed or not running. Please install and start the "
           "container runtime to run %s." % PRODUCT)
    if current_platform() == "darwin":
        msg += " You can install it with Homebrew: `brew install --cask docker`."
    raise CommandError(msg)


def detect_compose_version():
    v = compose_version()
    if v is not None:
        return v
    r = proc_run(["docker-compose", "version", "--short"])
    if r.return_code == 0 and r.stdout.strip():
        return r.stdout.strip()
    return None


def check_system_requirements():
    check_runtime_running()
    cv = detect_compose_version()
    if cv is None:
        raise CommandError("Compose tool is not installed. Please install the compose tool "
                           "to run %s." % PRODUCT)
    if parse_semver(cv) is None or semver_lt(cv, COMPOSE_MIN_VERSION):
        raise CommandError("%s requires compose tool version %s or above. Found version %s." % (
            PRODUCT, COMPOSE_MIN_VERSION, cv))
    hv = host_runtime_version()
    if parse_semver(hv) is None or semver_lt(hv, MIN_HOST_VERSION):
        raise CommandError("%s requires Python version %s or above. Found version %s." % (
            PRODUCT, MIN_HOST_VERSION, hv))


# -- startup version comparison / first run -------------------------------------

def macos_runtime_instructions():
    return ["To use %s on macOS, configure the container runtime:" % PRODUCT,
            "  1. Open Docker Desktop > Settings > Resources.",
            "  2. Allocate at least 4 GB of memory and 2 CPUs.",
            "  3. Under File sharing, add your projects directory (e.g. %s)."
            % os.path.expanduser("~"),
            "  4. Apply & restart Docker Desktop."]


def startup(family, mode):
    """Version comparison, first-run setup and migrations."""
    db = Database.get()
    current = tool_version()
    stored = db.get_option("version")
    fresh = stored is False
    if not fresh and not is_nightly(current):
        if stored == current:
            return
        older = semver_lt(current, stored)
        if older:
            msg = ("%s version (%s) is older than the stored version (%s). Please update %s "
                   "using 'appctl cli update'." % (PRODUCT, current, stored, PRODUCT))
            if family == "cli":
                if mode != "silent":
                    warning(msg)
                return
            raise CommandError(msg)
        pv, ps = parse_semver(current), parse_semver(stored)
        if pv is not None and ps is not None and not semver_lt(stored, current):
            # Same semantic version (different spelling): nothing to migrate.
            return
    saved = sys.stdout
    sink = None
    if mode == "silent":
        sink = open(os.devnull, "w")
        sys.stdout = sink
    elif mode == "stderr":
        sys.stdout = sys.stderr
    try:
        maybe_upgrade()
    finally:
        sys.stdout = saved
        if sink is not None:
            sink.close()
    if fresh:
        emit_info("%s has been set up successfully." % PRODUCT, mode, "Success")
        if current_platform() == "darwin":
            for line in macos_runtime_instructions():
                emit_info(line, mode)


# -- remote releases -----------------------------------------------------------

def fetch_url(url):
    if url.startswith("file://"):
        url = url[7:]
    if os.path.isfile(url):
        with open(url, "rb") as fh:
            return fh.read()
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "%s/%s" % (PROG, tool_version()),
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=_env_int("APPCTL_HTTP_TIMEOUT", 15)) as resp:
        return resp.read()


def classify_update(current, candidate):
    c, n = parse_semver(current), parse_semver(candidate)
    if c is None or n is None or not semver_lt(current, candidate):
        return None
    if n[0] != c[0]:
        return "major"
    if n[1] != c[1]:
        return "minor"
    return "patch"


def _release_package_url(rel):
    for asset in rel.get("assets") or []:
        if isinstance(asset, dict) and asset.get("browser_download_url"):
            return asset["browser_download_url"]
    return rel.get("package_url") or rel.get("zipball_url") or rel.get("tarball_url") or ""


def stable_releases():
    url = os.environ.get("APPCTL_RELEASES_URL") or RELEASES_URL
    try:
        data = json.loads(fetch_url(url).decode("utf-8"))
    except Exception as e:
        raise CommandError("Failed to get latest version (%s)." % e)
    if isinstance(data, dict):
        data = data.get("releases") or [data]
    result = []
    for rel in data if isinstance(data, list) else []:
        if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
            continue
        tag = str(rel.get("tag_name") or rel.get("version") or "")
        version = tag[1:] if tag[:1] in ("v", "V") else tag
        if parse_semver(version) is None:
            continue
        result.append({"version": version, "package_url": _release_package_url(rel)})
    return result


def _semver_key(version):
    import functools
    return functools.cmp_to_key(lambda a, b: -1 if semver_lt(a, b) else (1 if semver_lt(b, a)
                                                                          else 0))(version)


def nightly_release():
    url = os.environ.get("APPCTL_NIGHTLY_URL") or NIGHTLY_URL
    try:
        raw = fetch_url(url).decode("utf-8").strip()
    except Exception as e:
        raise CommandError("Failed to get latest nightly version (%s)." % e)
    pkg = os.environ.get("APPCTL_NIGHTLY_PACKAGE_URL") or NIGHTLY_PACKAGE_URL
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if isinstance(data, dict):
        return {"version": str(data.get("version") or ""),
                "package_url": data.get("package_url") or pkg}
    return {"version": raw.split()[0] if raw else "", "package_url": pkg}


def available_updates(filter_type=None):
    current = tool_version()
    if is_nightly(current):
        rel = nightly_release()
        if rel["version"] and rel["version"] != current:
            return [{"version": rel["version"], "update_type": "nightly",
                     "package_url": rel["package_url"]}]
        return []
    best = {}
    for rel in stable_releases():
        kind = classify_update(current, rel["version"])
        if kind is None or (filter_type and kind != filter_type):
            continue
        if kind not in best or semver_lt(best[kind]["version"], rel["version"]):
            best[kind] = {"version": rel["version"], "update_type": kind,
                          "package_url": rel["package_url"]}
    return sorted(best.values(), key=lambda r: _semver_key(r["version"]), reverse=True)


def last_flag(names):
    """Return the last of ``names`` given (truthy) on the command line."""
    chosen = None
    for k, v in Runtime.assoc_order or []:
        if k in names and v not in (False, None):
            chosen = k
        elif k in names and v is False and chosen == k:
            chosen = None
    return chosen


def h_cli_check_update(cmd, args, assoc):
    fmt = assoc.get("format") if isinstance(assoc.get("format"), str) else "table"
    if fmt not in ("table", "csv", "json", "count", "yaml"):
        raise CommandError("Invalid format: %s. Use one of: table, csv, json, count, yaml." % fmt)
    filter_type = last_flag(UPDATE_TYPES)
    updates = available_updates(filter_type)
    if not updates and fmt == "table":
        if filter_type:
            success("%s is at the latest %s version." % (PRODUCT, filter_type))
        else:
            success("%s is at the latest version." % PRODUCT)
        return 0
    fields = ["version", "update_type", "package_url"]
    formatter = Formatter(dict(assoc, format=fmt), fields)
    if fmt == "table" and not formatter.field:
        data_out(render_table(formatter.fields,
                              [[u.get(f) for f in formatter.fields] for u in updates]))
    else:
        formatter.display_items(updates)
    return 0


# -- self update -----------------------------------------------------------------

def _download(url, dest):
    data = fetch_url(url)
    with open(dest, "wb") as fh:
        fh.write(data)


def validate_binary(path, expected=None):
    import subprocess
    import tempfile
    sandbox = tempfile.mkdtemp(prefix="appctl-validate-")
    env = dict(os.environ, APPCTL_ROOT_DIR=os.path.join(sandbox, "root"),
               APPCTL_CONFIG_PATH=os.path.join(sandbox, "config.yml"),
               APPCTL_DISABLE_AUTO_CHECK_UPDATE="1")
    for var in ("APPCTL_VERSION", "APPCTL_MIGRATIONS_DIR", "APPCTL_PACKAGES_DIR"):
        env.pop(var, None)
    try:
        p = subprocess.run([host_runtime_bin(), path, "cli", "version"], env=env,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=60)
        ok = p.returncode == 0 and p.stdout.strip() != b""
        if ok and expected:
            ok = expected.encode() in p.stdout
        return ok
    except Exception:
        return False
    finally:
        import shutil
        shutil.rmtree(sandbox, ignore_errors=True)


def install_update(url, version):
    import shutil
    import tempfile
    target = binary_path()
    work = tempfile.mkdtemp(prefix=".appctl-update-", dir=os.path.dirname(target))
    try:
        name = url.rstrip("/").split("/")[-1].split("?")[0] or "appctl-download"
        dl = os.path.join(work, name)
        try:
            _download(url, dl)
        except Exception as e:
            raise CommandError("Failed to download the update (%s)." % e)
        candidate = dl
        kind = archive_type(dl)
        if kind is not None:
            ex = os.path.join(work, "extracted")
            try:
                extract_archive(dl, ex)
            except Exception as e:
                raise CommandError("The downloaded update could not be extracted (%s)." % e)
            candidate = None
            for base, _dirs, files in os.walk(ex):
                if os.path.basename(target) in files or "appctl.py" in files:
                    fname = os.path.basename(target) if os.path.basename(target) in files \
                        else "appctl.py"
                    candidate = os.path.join(base, fname)
                    break
            if candidate is None:
                raise CommandError("The downloaded update is broken. Update aborted.")
        if not validate_binary(candidate):
            raise CommandError("The downloaded update is broken. Update aborted; the existing "
                               "binary has been preserved.")
        staged = os.path.join(work, ".staged")
        shutil.copyfile(candidate, staged)
        try:
            os.chmod(staged, os.stat(target).st_mode & 0o7777)
        except OSError:
            pass
        try:
            os.replace(staged, target)
        except OSError as e:
            raise CommandError("Unable to replace the existing binary (%s)." % (e.strerror or e))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    success("Updated %s to %s." % (PRODUCT, version))


def h_cli_update(cmd, args, assoc):
    if assoc.get("archive") is not None:
        return h_cli_update_archive(cmd, args, assoc)
    if current_platform() == "darwin":
        raise CommandError(MACOS_UPDATE_ERROR)
    channel = last_flag(("stable", "nightly"))
    current = tool_version()
    if channel == "nightly":
        rel = nightly_release()
        if not rel["version"]:
            raise CommandError("Failed to get latest nightly version.")
        target = {"version": rel["version"], "package_url": rel["package_url"]}
    elif channel == "stable":
        rels = stable_releases()
        if not rels:
            raise CommandError("Failed to get latest stable version.")
        latest = sorted(rels, key=lambda r: _semver_key(r["version"]))[-1]
        target = latest
    else:
        updates = available_updates()
        if not updates:
            success("%s is at the latest version." % PRODUCT)
            return 0
        target = updates[0]
    if not target.get("package_url"):
        raise CommandError("No package available for version %s." % target["version"])
    if not confirm("You are currently using %s version %s. Would you like to update to %s?"
                   % (PRODUCT, current, target["version"]), assoc):
        return 0
    install_update(target["package_url"], target["version"])
    return 0


def maybe_auto_update(positional, mode):
    if _truthy(os.environ.get("APPCTL_DISABLE_AUTO_CHECK_UPDATE")):
        return
    if positional[:2] in (["cli", "update"], ["cli", "check-update"]) or mode != "stdout":
        return
    if not is_interactive() or not os.access(binary_path(), os.W_OK):
        return
    days = _env_int("APPCTL_AUTO_CHECK_UPDATE_DAYS", 1)
    db = Database.get()
    now = int(time.time())
    last = db.get_option("last_update_check")
    try:
        last = int(last) if last is not False else None
    except (TypeError, ValueError):
        last = None
    if last is not None and (now - last) // 86400 < days:
        return
    db.set_option("last_update_check", str(now))
    try:
        updates = available_updates()
    except CommandError as e:
        log_write("WARNING", "Automatic update check failed: %s" % e)
        return
    db.set_option("last_update_check_result", json.dumps(updates))
    if not updates:
        return
    if current_platform() == "darwin":
        warning("%s %s is available. Please use your system package manager to update."
                % (PRODUCT, updates[0]["version"]))
        return
    try:
        if confirm("A new version of %s (%s) is available. Would you like to update?"
                   % (PRODUCT, updates[0]["version"])):
            install_update(updates[0]["package_url"], updates[0]["version"])
    except CommandError as e:
        emit_error(e)


# -- diagnostics / dumps ------------------------------------------------------------

def h_cli_version(cmd, args, assoc):
    data_out("%s %s" % (PROG, tool_version()))
    return 0


def cli_info_items():
    import platform
    import shutil
    rb = host_runtime_bin()
    rpath = rb if os.path.isabs(rb) else (shutil.which(rb) or None)
    pdir = packages_dir()
    stored = None
    try:
        s = Database.get().get_option("version")
        stored = s if s is not False else None
    except CommandError:
        pass
    crb = runtime_bin()
    return [
        ("OS", " ".join(x for x in (platform.system(), platform.release(), platform.version(),
                                    platform.machine()) if x)),
        ("Shell", os.environ.get("SHELL") or os.environ.get("COMSPEC") or None),
        ("Python binary", rb),
        ("Python path", rpath),
        ("Python version", "%d.%d.%d" % tuple(sys.version_info[:3])),
        ("Container runtime binary", crb),
        ("Container runtime path", crb if os.path.isabs(crb) else shutil.which(crb)),
        ("appctl binary", binary_path()),
        ("appctl root dir", root_dir()),
        ("appctl packages dir", pdir if os.path.isdir(pdir) else None),
        ("appctl global config", global_config_path()),
        ("appctl project config", (Runtime.config.project_path if Runtime.config else None)),
        ("appctl version", tool_version()),
        ("appctl stored version", stored),
        ("appctl nightly", is_nightly(tool_version())),
    ]


def h_cli_info(cmd, args, assoc):
    fmt = assoc.get("format", "list")
    if fmt not in ("list", "json"):
        raise CommandError("Invalid format: %s. Use one of: list, json." % fmt)
    info = cli_info_items()
    if fmt == "json":
        data_out(json.dumps(dict(info)))
    else:
        for k, v in info:
            data_out("%s:\t%s" % (k, "" if v is None else scalar_text(v)))
    return 0


GLOBAL_DESC = {
    "path": "Path to the application files.",
    "url": "Pretend request came from given URL.",
    "ssh": "Perform operation against a remote server over SSH.",
    "http": "Perform operation against a remote installation over HTTP.",
    "user": "Set the user.",
    "skip-plugins": "Skip loading all plugins.",
    "skip-themes": "Skip loading all themes.",
    "skip-packages": "Skip loading all installed packages.",
    "require": "Load a file before running the command.",
    "exec": "Execute code before running the command.",
    "context": "Load in a given context.",
    "color": "Whether to colorize the output.",
    "debug": "Show all errors and debug messages.",
    "prompt": "Prompt the user to enter values for all command arguments.",
    "quiet": "Suppress informational messages.",
    "blog": "Deprecated. Use --url instead.",
}


def param_spec():
    result = {}
    for name in sorted(CONFIG_SPEC):
        spec = CONFIG_SPEC[name]
        kind = GLOBAL_PARAMS.get(name)
        if spec["runtime"]:
            runtime = "=<%s>" % name if kind == "value" else ""
            synopsis = "--%s%s" % (name, runtime) if kind == "value" else "--[no-]%s" % name \
                if name == "color" else "--%s" % name
        else:
            runtime, synopsis = False, ""
        entry = {
            "runtime": runtime,
            "file": "<%s>" % name if spec["file"] else False,
            "synopsis": synopsis,
            "default": spec["default"],
            "multiple": bool(spec.get("list")),
            "desc": GLOBAL_DESC.get(name, ""),
        }
        if spec.get("deprecated"):
            entry["deprecated"] = spec["deprecated"]
        if spec.get("hidden"):
            entry["hidden"] = True
        result[name] = entry
    return result


def var_export(v, indent=0):
    pad = "  " * indent
    if v is None:
        return "NULL"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (list, tuple, dict)):
        items = list(v.items()) if isinstance(v, dict) else list(enumerate(v))
        lines = ["array ("]
        for k, val in items:
            key = str(k) if isinstance(k, int) else "'%s'" % str(k).replace("\\", "\\\\").replace(
                "'", "\\'")
            inner = var_export(val, indent + 1)
            if isinstance(val, (list, tuple, dict)):
                lines.append("%s  %s => \n%s  %s," % (pad, key, pad, inner))
            else:
                lines.append("%s  %s => %s," % (pad, key, inner))
        lines.append(pad + ")")
        return "\n".join(lines)
    return "'%s'" % str(v).replace("\\", "\\\\").replace("'", "\\'")


def h_cli_param_dump(cmd, args, assoc):
    spec = param_spec()
    if assoc.get("with-values"):
        cfg = Runtime.config
        for name in spec:
            spec[name]["current"] = cfg[name] if cfg is not None else CONFIG_SPEC[name]["default"]
    fmt = assoc.get("format", "json")
    if fmt == "var_export":
        data_out(var_export(spec))
    elif fmt == "json":
        data_out(json.dumps(spec))
    else:
        raise CommandError("Invalid format: %s. Use one of: json, var_export." % fmt)
    return 0


def command_dump(node):
    entry = {"name": node.name or PROG,
             "description": node.shortdesc if node.name else
             "Manage applications through the command-line.",
             "longdesc": getattr(node, "longdesc", "") or ""}
    subs = sorted(node.subcommands.values(), key=lambda c: c.name)
    if node.name and not subs:
        entry["synopsis"] = node.synopsis
    entry["subcommands"] = [command_dump(c) for c in subs]
    return entry


def h_cli_cmd_dump(cmd, args, assoc):
    root = cmd.parent.parent
    data_out(json.dumps(command_dump(root)))
    return 0


def h_cli_alias(cmd, args, assoc):
    cfg = Runtime.config
    aliases = dict((k, (cfg.aliases[k])) for k in sorted(cfg.aliases)) if cfg else {}
    fmt = assoc.get("format", "yaml")
    if fmt == "json":
        data_out(json.dumps(aliases))
    elif fmt == "yaml":
        data_out(render_yaml(aliases))
    else:
        raise CommandError("Invalid format: %s. Use one of: yaml, json." % fmt)
    return 0


# -- self uninstall -------------------------------------------------------------------

def _labeled_ids(args):
    r = proc_run([runtime_bin()] + args)
    if r.return_code != 0:
        return []
    return sorted(set(x.strip() for x in r.stdout.split() if x.strip()))


def h_cli_self_uninstall(cmd, args, assoc):
    import shutil
    check_system_requirements()
    if not confirm("Are you sure you want to remove %s and all its sites (along with their "
                   "data)?" % PRODUCT, assoc):
        return 0
    rb = runtime_bin()
    label = "label=%s" % TOOL_LABEL
    steps = (
        (["ps", "-aq", "--filter", label], ["rm", "-f"], "containers"),
        (["network", "ls", "-q", "--filter", label], ["network", "rm"], "networks"),
        (["volume", "ls", "-q", "--filter", label], ["volume", "rm", "-f"], "volumes"),
        (["images", "-q", "--filter", label], ["rmi", "-f"], "images"),
    )
    for list_args, rm_args, what in steps:
        ids = _labeled_ids(list_args)
        if ids:
            r = proc_run([rb] + rm_args + ids)
            if r.return_code != 0:
                warning("Unable to remove some %s." % what)
    try:
        projects = recorded_projects()
    except Exception:
        projects = []
    for _name, path in projects:
        if path and os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
    Database.reset()
    Log.enabled = False
    rd = root_dir()
    if os.path.isdir(rd):
        shutil.rmtree(rd, ignore_errors=True)
    if archive_mode():
        try:
            os.remove(binary_path())
        except OSError as e:
            warning("Unable to remove the %s binary: %s" % (PRODUCT, e.strerror or e))
    success("%s and all its sites have been uninstalled successfully." % PRODUCT)
    return 0


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    strict = bool(os.environ.get("APPCTL_STRICT_ARGS_MODE"))
    root = build_tree()

    alias, argv = split_alias(list(argv))
    argv = rewrite_args(argv)
    positional, assoc_list, runtime = parse_args(argv, strict)
    Runtime.runtime_args = dict(runtime)
    if runtime.get("quiet") is True:
        Runtime.quiet = True
    dbg = runtime.get("debug")
    if dbg not in (None, False):
        Runtime.debug = True if (dbg is True or dbg == "") else str(dbg)
    Runtime.color = resolve_color(runtime.get("color", "auto"))
    if is_completion(positional):
        Log.enabled = False
    else:
        log_start()
    assoc = {}
    for k, v in assoc_list:
        assoc[k] = v
    Runtime.assoc_order = list(assoc_list)
    if assoc.get("yes") is True:
        Runtime.yes = True

    try:
        if not is_completion(positional):
            Database.get()
        cfg = load_config(runtime)
        Runtime.config = cfg
        if "color" not in runtime:
            Runtime.color = resolve_color(cfg["color"])
        if Runtime.debug is not True and Runtime.debug:
            debug("Showing debug messages for group '%s'." % Runtime.debug, Runtime.debug)
        debug("Using global config: %s" % cfg.global_path, "bootstrap")
        if cfg.project_path:
            debug("Using project config: %s" % cfg.project_path, "bootstrap")
        family = "help" if (alias is None and not positional) else command_family(root, positional)
        if alias is not None and positional:
            family = command_family(root, positional)
        mode = output_mode(positional, assoc)
        if family is not None and family not in EXEMPT_FAMILIES:
            check_system_requirements()
        if not is_completion(positional):
            startup(family, mode)
            maybe_auto_update(positional, mode)
        if alias is not None:
            return run_alias(alias, root, cfg, argv, positional, assoc) or 0
        return run_command(root, cfg, positional, assoc)
    except CommandError as e:
        emit_error(e, sensitive=e.sensitive)
        return e.code


if __name__ == "__main__":
    sys.modules.setdefault("appctl", sys.modules[__name__])
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(0)
