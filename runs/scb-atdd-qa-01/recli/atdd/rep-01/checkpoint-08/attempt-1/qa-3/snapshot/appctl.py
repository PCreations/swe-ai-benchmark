#!/usr/bin/env python3
"""appctl - hierarchical command-line dispatcher."""

import csv
import datetime
import io
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time

VERSION = "0.1.0"


class CLIError(Exception):
    """Error reported to STDERR with an exit code.

    ``sensitive`` errors contain user-supplied material that must never be
    persisted to disk (they are shown on STDERR but not logged).
    """

    def __init__(self, message, code=1, sensitive=False):
        super().__init__(message)
        self.message = message
        self.code = code
        self.sensitive = sensitive


# ---------------------------------------------------------------------------
# Output, colorization and file logging
# ---------------------------------------------------------------------------

START_TIME = time.monotonic()
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
COLORS = {
    "Error": "\x1b[1;31m",
    "Warning": "\x1b[1;33m",
    "Success": "\x1b[1;32m",
    "Debug": "\x1b[1;34m",
}
RESET = "\x1b[0m"
TRUE_WORDS = ("1", "true", "yes", "on", "always", "force")
FALSE_WORDS = ("0", "false", "no", "off", "never", "")


class Output:
    def __init__(self):
        self.color = False
        self.quiet = False
        self.debug = False  # False | True (all groups) | group name
        self.log_enabled = True
        self._log_started = False

    # -- settings ---------------------------------------------------------
    def configure(self, config):
        self.color = resolve_color(config.get("color", "auto"))
        self.quiet = bool(config.get("quiet"))
        self.debug = config.get("debug") or False

    # -- logging ----------------------------------------------------------
    @staticmethod
    def log_path():
        return os.path.join(root_dir(), "logs", "appctl.log")

    @staticmethod
    def timestamp():
        return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _append(self, text):
        if not self.log_enabled:
            return
        try:
            path = self.log_path()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(text)
        except OSError:
            pass

    def start_log(self):
        if self._log_started or not self.log_enabled:
            return
        self._log_started = True
        self._append(f"========== {self.timestamp()} appctl invocation (pid {os.getpid()}) ==========\n")

    def log(self, level, message):
        message = ANSI_RE.sub("", message)
        lines = message.split("\n")
        text = f"{self.timestamp()} [{level}] {lines[0]}\n"
        text += "".join(f"{self.timestamp()} [{level}]   {l}\n" for l in lines[1:])
        self._append(text)

    # -- messages ---------------------------------------------------------
    def prefix(self, word, suffix=":"):
        if self.color:
            return f"{COLORS[word]}{word}{suffix}{RESET}"
        return word + suffix

    def error(self, message, sensitive=False):
        if message.startswith("Error: "):
            message = message[len("Error: "):]
        elif message.startswith("Error:"):
            message = message[len("Error:"):].lstrip()
        lines = message.split("\n")
        if len(lines) > 1 and self.color:
            body = [f"Error: {lines[0]}"] + lines[1:]
            width = max(len(l) for l in body) + 2
            out = []
            out.append(f"\x1b[41;97m{' ' * (width + 2)}{RESET}")
            for l in body:
                out.append(f"\x1b[41;97m {l.ljust(width)} {RESET}")
            out.append(f"\x1b[41;97m{' ' * (width + 2)}{RESET}")
            text = "\n".join(out)
        else:
            text = f"{self.prefix('Error')} {message}"
        sys.stdout.flush()
        sys.stderr.write(text + "\n")
        sys.stderr.flush()
        if not sensitive:
            self.log("error", f"Error: {message}")

    def warning(self, message):
        sys.stdout.flush()
        sys.stderr.write(f"{self.prefix('Warning')} {message}\n")
        sys.stderr.flush()
        self.log("warning", f"Warning: {message}")

    def success(self, message):
        if self.quiet:
            return
        sys.stdout.write(f"{self.prefix('Success')} {message}\n")

    def info(self, message, sensitive=False):
        if self.quiet:
            return
        sys.stdout.write(message + "\n")
        if not sensitive:
            self.log("info", message)

    def debug_msg(self, message, group="bootstrap"):
        active = self.debug
        if not active:
            return
        if active is not True and active != group:
            return
        elapsed = f"({time.monotonic() - START_TIME:.3f}s)"
        if active is True:
            label = self.prefix("Debug")
            plain = "Debug:"
        else:
            label = self.prefix("Debug", f" ({group}):")
            plain = f"Debug ({group}):"
        sys.stderr.write(f"{label} {message} {elapsed}\n")
        sys.stderr.flush()
        self.log("debug", f"{plain} {message} {elapsed}")


def resolve_color(value):
    if isinstance(value, bool):
        return value
    v = str(value if value is not None else "auto").strip().lower()
    if v in TRUE_WORDS:
        return True
    if v in FALSE_WORDS:
        return False
    try:
        tty = sys.stdout.isatty()
    except (AttributeError, ValueError):
        tty = False
    return tty and os.name != "nt" and not sys.platform.startswith("win")


OUT = Output()


def prompt(question):
    """Display a question, read one line from STDIN, return it trimmed and lowercased."""
    sys.stdout.write(question)
    sys.stdout.flush()
    try:
        line = sys.stdin.readline() if sys.stdin is not None else ""
    except (OSError, ValueError):
        line = ""
    return line.strip().lower()


def confirm(question, assoc=None):
    """Ask a [y/n] question; --yes auto-confirms. Returns True when confirmed."""
    if assoc and assoc.get("yes"):
        return True
    answer = prompt(f"{question} [y/n] ")
    if answer != "y":
        if OUT.quiet:
            OUT.log("warning", "Warning: Operation cancelled.")
        else:
            OUT.warning("Operation cancelled.")
        return False
    return True


# ---------------------------------------------------------------------------
# Result formatting
# ---------------------------------------------------------------------------

FORMATS = ("table", "csv", "json", "yaml", "count", "ids")


def _cell(value):
    if isinstance(value, (list, dict)):
        return json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


class Formatter:
    """Render result items according to --format / --fields / --field."""

    def __init__(self, assoc, fields, prefix=None, known=None):
        self.fmt = assoc.get("format") or "table"
        self.fields = list(fields)
        # Fields accepted by --field/--fields: the displayed fields plus any
        # additional fields belonging to the command's schema.
        self.known = list(self.fields) + [f for f in (known or []) if f not in self.fields]
        self.prefix = prefix
        self.assoc = assoc

    def lookup(self, name):
        if name in self.known:
            return name
        lowered = name.lower()
        for f in self.known:
            if f.lower() == lowered:
                return f
        if self.prefix:
            pref = (self.prefix + name).lower()
            for f in self.known:
                if f.lower() == pref:
                    return f
        raise CLIError(f"Error: Invalid field: {name}.")

    def selected(self):
        raw = self.assoc.get("fields")
        if raw:
            return [self.lookup(n.strip()) for n in str(raw).split(",") if n.strip()]
        return list(self.fields)

    def display(self, items, single=False):
        if self.fmt not in FORMATS:
            raise CLIError(f"Error: Invalid format: {self.fmt}.")
        if self.assoc.get("field"):
            key = self.lookup(self.assoc["field"])
            for item in items:
                value = item.get(key)
                if self.fmt == "json":
                    sys.stdout.write(json.dumps(value, indent=4) + "\n")
                else:
                    sys.stdout.write(_cell(value) + "\n")
            return
        fields = self.selected()
        rows = [{f: item.get(f) for f in fields} for item in items]
        if self.fmt == "count":
            sys.stdout.write(f"{len(items)}\n")
        elif self.fmt == "ids":
            key = self.lookup("id")
            sys.stdout.write(" ".join(_cell(i.get(key)) for i in items) + "\n")
        elif self.fmt == "json":
            data = rows[0] if single and rows else rows
            sys.stdout.write(json.dumps(data, indent=4) + "\n")
        elif self.fmt == "yaml":
            data = rows[0] if single and rows else rows
            sys.stdout.write(_yaml().safe_dump(data, default_flow_style=False,
                                               sort_keys=False, allow_unicode=True))
        elif self.fmt == "csv":
            buf = io.StringIO()
            w = csv.writer(buf, lineterminator="\n")
            w.writerow(fields)
            for r in rows:
                w.writerow([_cell(r[f]) for f in fields])
            sys.stdout.write(buf.getvalue())
        else:
            if len(rows) == 1:
                table = [["Field", "Value"]] + [[f, _cell(rows[0][f])] for f in fields]
            elif rows:
                table = [fields] + [[_cell(r[f]) for f in fields] for r in rows]
            else:
                return
            sys.stdout.write(render_table(table) + "\n")


def render_table(table):
    widths = [max(len(row[i]) for row in table) for i in range(len(table[0]))]
    sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"

    def line(row):
        return "|" + "|".join(f" {c.ljust(w)} " for c, w in zip(row, widths)) + "|"

    out = [sep, line(table[0]), sep] + [line(r) for r in table[1:]] + [sep]
    return "\n".join(out)


class UsageError(Exception):
    """Usage line printed to STDOUT with exit code 1."""

    def __init__(self, usage):
        super().__init__(usage)
        self.usage = usage


# ---------------------------------------------------------------------------
# Synopsis parsing
# ---------------------------------------------------------------------------

class SynopsisError(Exception):
    pass


_NAME = r"[a-zA-Z0-9][a-zA-Z0-9_-]*"
_RE_POSITIONAL = re.compile(rf"^<({_NAME})>$")
_RE_ASSOC = re.compile(rf"^--({_NAME})=<({_NAME})>$")
_RE_FLAG = re.compile(rf"^--(\[no-\])?({_NAME})$")
_RE_GENERIC = re.compile(rf"^--<({_NAME})>=<({_NAME})>$")


class Param:
    def __init__(self, kind, name, optional, repeating, negatable=False, default=None):
        self.kind = kind  # positional | assoc | flag | generic
        self.name = name
        self.optional = optional
        self.repeating = repeating
        self.negatable = negatable
        self.default = default


def parse_synopsis(synopsis, defaults=None):
    defaults = defaults or {}
    params = []
    for raw in synopsis.split():
        token = raw
        optional = False
        repeating = False
        if token.startswith("[") and token.endswith("]") and not token.startswith("[no-"):
            optional = True
            token = token[1:-1]
        if token.endswith("..."):
            repeating = True
            token = token[:-3]
        if token.startswith("[") and token.endswith("]") and not optional:
            optional = True
            token = token[1:-1]
        m = _RE_POSITIONAL.match(token)
        if m:
            params.append(Param("positional", m.group(1), optional, repeating,
                                default=defaults.get(m.group(1))))
            continue
        m = _RE_GENERIC.match(token)
        if m:
            params.append(Param("generic", m.group(1), optional, repeating))
            continue
        m = _RE_ASSOC.match(token)
        if m:
            params.append(Param("assoc", m.group(1), optional, repeating,
                                default=defaults.get(m.group(1))))
            continue
        m = _RE_FLAG.match(token)
        if m:
            # Flags are inherently optional.
            params.append(Param("flag", m.group(2), True, repeating,
                                negatable=bool(m.group(1)),
                                default=defaults.get(m.group(2), False)))
            continue
        raise SynopsisError(f"Invalid synopsis token: '{raw}'")
    return params


# ---------------------------------------------------------------------------
# Command tree
# ---------------------------------------------------------------------------

class Command:
    def __init__(self, name, parent=None, synopsis="", shortdesc="", handler=None,
                 alias=None, defaults=None, longdesc=""):
        self.name = name
        self.parent = parent
        self.synopsis = synopsis
        self.shortdesc = shortdesc
        self.longdesc = longdesc
        self.handler = handler
        self.alias = alias
        self.params = parse_synopsis(synopsis, defaults)
        self.subcommands = {}

    @property
    def path(self):
        parts = []
        node = self
        while node is not None and node.name is not None:
            parts.append(node.name)
            node = node.parent
        return " ".join(reversed(parts))

    def add(self, cmd):
        cmd.parent = self
        self.subcommands[cmd.name] = cmd
        return cmd

    def find_sub(self, token):
        if token in self.subcommands:
            return self.subcommands[token]
        for sub in self.subcommands.values():
            if sub.alias and sub.alias == token:
                return sub
        return None

    def sorted_subs(self):
        return sorted(self.subcommands.values(), key=lambda c: (c.name.lower(), c.name))

    def usage_line(self):
        if self.subcommands and self.handler is None:
            return f"usage: appctl {self.path} <subcommand>"
        line = f"usage: appctl {self.path}"
        if self.synopsis:
            line += " " + self.synopsis
        return line


def format_listing(commands):
    if not commands:
        return []
    width = max(len(c.name) for c in commands) + 2
    return [f"  {c.name:<{width}}{c.shortdesc}" for c in commands]


# ---------------------------------------------------------------------------
# Suggestions
# ---------------------------------------------------------------------------

def edit_distance(a, b):
    """Optimal string alignment distance (Levenshtein with transpositions)."""
    la, lb = len(a), len(b)
    d = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1):
        d[i][0] = i
    for j in range(lb + 1):
        d[0][j] = j
    for i in range(1, la + 1):
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[la][lb]


def closest_match(word, candidates, threshold=2):
    best = None
    for cand in sorted(set(candidates), key=lambda c: (c.lower(), c)):
        dist = edit_distance(word.lower(), cand.lower())
        if dist <= threshold and dist < max(len(word), 1):
            if best is None or dist < best[0]:
                best = (dist, cand)
    return best[1] if best else None


# Curated synonyms: variant -> canonical name (only suggested when registered).
SYNONYMS = {
    "add": "create",
    "new": "create",
    "make": "create",
    "remove": "delete",
    "rm": "delete",
    "del": "delete",
    "show": "list",
    "ver": "version",
    "sites": "site",
    "man": "help",
}


def suggest(word, parent):
    syn = SYNONYMS.get(word.lower())
    if syn and syn in parent.subcommands:
        return syn
    return closest_match(word, parent.subcommands.keys())


# ---------------------------------------------------------------------------
# Argument parsing / validation
# ---------------------------------------------------------------------------

GLOBAL_KEYED = {"path", "url", "user"}
GLOBAL_FLAGS = {"debug", "quiet", "color", "skip-tty"}


def split_token(token):
    """Return (key, value) for a --token, value True for bare flags."""
    body = token[2:]
    if "=" in body:
        key, value = body.split("=", 1)
        return key, value
    return body, True


def is_global(token):
    if not token.startswith("--") or token == "--":
        return False
    key, value = split_token(token)
    if key in GLOBAL_KEYED:
        return True
    if value is True and (key in GLOBAL_FLAGS or (key.startswith("no-") and key[3:] in GLOBAL_FLAGS)):
        return True
    if value is not True and key in GLOBAL_FLAGS:
        return True
    return False


def extract_globals(argv, strict, file_config=None, warn=True):
    config = {name: p.default for name, p in GLOBAL_PARAMS.items()}
    for name, value in (file_config or {}).items():
        if GLOBAL_PARAMS.get(name) is not None and GLOBAL_PARAMS[name].file:
            config[name] = value
    rest = []
    seen_positional = False
    for token in argv:
        if not token.startswith("--"):
            seen_positional = True
        if is_global(token) and not (strict and seen_positional):
            key, value = split_token(token)
            base = key[3:] if key.startswith("no-") else key
            gp = GLOBAL_PARAMS.get(base)
            if gp is not None and gp.deprecated and warn:
                OUT.warning(f"The --{base} global parameter is deprecated.")
            if key.startswith("no-"):
                config[key[3:]] = False
            elif key == "debug" and value is not True:
                v = value.strip()
                if v.lower() in FALSE_WORDS:
                    config[key] = False
                elif v.lower() in TRUE_WORDS:
                    config[key] = True
                else:
                    config[key] = v
            elif key == "quiet" and value is not True:
                config[key] = value.lower() not in ("0", "false", "no", "off", "")
            else:
                config[key] = value
            continue
        rest.append(token)
    return config, rest


def read_stdin_value(assoc_tokens):
    """Read a missing positional value from STDIN (never blocks on a TTY)."""
    try:
        if sys.stdin is None or sys.stdin.closed or sys.stdin.isatty():
            return None
        raw = sys.stdin.read()
    except (OSError, ValueError):
        return None
    data = raw.strip()
    if not data:
        return None
    if "--format=json" in assoc_tokens:
        try:
            parsed = json.loads(data)
        except ValueError:
            raise CLIError(f"Error: Invalid JSON: {data}")
        return parsed if isinstance(parsed, str) else json.dumps(parsed)
    return data


def validate_args(cmd, positionals, assoc_tokens):
    pos_params = [p for p in cmd.params if p.kind == "positional"]
    assoc_params = {p.name: p for p in cmd.params if p.kind == "assoc"}
    flag_params = {p.name: p for p in cmd.params if p.kind == "flag"}
    generic = any(p.kind == "generic" for p in cmd.params)

    # Positionals.
    args = []
    required_count = sum(1 for p in pos_params if not p.optional)
    if len(positionals) < len(pos_params):
        value = read_stdin_value(assoc_tokens)
        if value is not None:
            positionals = list(positionals) + [value]
    if len(positionals) < required_count:
        raise UsageError(cmd.usage_line())
    repeating = any(p.repeating for p in pos_params)
    if not repeating and len(positionals) > len(pos_params):
        extra = positionals[len(pos_params):]
        raise CLIError("Error: Too many positional arguments: " + " ".join(extra))
    args = list(positionals)
    for p in pos_params[len(args):]:
        if p.default is not None:
            args.append(p.default)

    # Associative arguments.
    errors = []
    assoc = {}
    known_names = sorted(set(assoc_params) | set(flag_params))
    for token in assoc_tokens:
        key, value = split_token(token)
        if key in assoc_params:
            if value is True or value == "":
                if not assoc_params[key].optional:
                    errors.append(f"missing --{key} parameter")
                else:
                    errors.append(f"--{key} parameter needs a value")
                assoc[key] = None
                continue
            assoc[key] = value
            continue
        if key in flag_params:
            if value is True:
                assoc[key] = True
            else:
                assoc[key] = value.lower() not in ("0", "false", "no", "off", "")
            continue
        if key.startswith("no-") and key[3:] in flag_params and value is True:
            assoc[key[3:]] = False
            continue
        if generic and value is not True:
            assoc[key] = value
            continue
        msg = f"unknown --{key} parameter"
        match = closest_match(key, known_names)
        if match:
            msg += f"\nDid you mean '--{match}'?"
        errors.append(msg)

    for name, p in assoc_params.items():
        if not p.optional and name not in assoc:
            errors.append(f"missing --{name} parameter")

    if errors:
        raise CLIError("Error: Parameter errors:\n" + "\n".join(" " + e for e in errors))

    for name, p in assoc_params.items():
        if assoc.get(name) is None:
            if p.default is not None:
                assoc[name] = p.default
            else:
                assoc.pop(name, None)
    for name, p in flag_params.items():
        assoc.setdefault(name, p.default)
    return args, assoc


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------

class Context:
    def __init__(self, root, config):
        self.root = root
        self.config = config

    def out(self, text=""):
        """Raw command output (help text, results)."""
        sys.stdout.write(text + "\n")

    def success(self, text):
        OUT.success(text)

    def info(self, text, sensitive=False):
        OUT.info(text, sensitive=sensitive)

    def warning(self, text):
        OUT.warning(text)

    def debug(self, text, group="bootstrap"):
        OUT.debug_msg(text, group)


def resolve(root, tokens):
    """Resolve a command path. Returns (command, remaining_tokens)."""
    node = root
    i = 0
    while i < len(tokens):
        if not node.subcommands:
            break
        token = tokens[i]
        sub = node.find_sub(token)
        if sub is None:
            if node.handler is not None and node is not root:
                break
            if node is root:
                msg = (f"Error: '{token}' is not a registered appctl command. "
                       "See 'appctl help' for available commands.")
            else:
                msg = (f"Error: '{token}' is not a registered subcommand of '{node.path}'. "
                       f"See 'appctl help {node.path}' for available subcommands.")
            s = suggest(token, node)
            if s:
                msg += f"\nDid you mean '{s}'?"
            raise CLIError(msg)
        node = sub
        i += 1
    return node, tokens[i:]


def render_help(cmd):
    lines = []
    if cmd.name is None:
        lines.append("usage: appctl <command> [<subcommand>] [<args>] [--<flags>]")
        lines.append("")
        lines.append("Available commands:")
        lines.extend(format_listing(cmd.sorted_subs()))
        lines.append("")
        lines.append("See 'appctl help <command>' for more information on a specific command.")
        return "\n".join(lines)
    lines.append(cmd.usage_line())
    if cmd.shortdesc:
        lines.append("")
        lines.append(cmd.shortdesc)
    if cmd.longdesc:
        lines.append("")
        lines.append(cmd.longdesc)
    if cmd.alias:
        lines.append("")
        lines.append(f"Alias: {cmd.alias}")
    if cmd.subcommands:
        lines.append("")
        lines.append("Available subcommands:")
        lines.extend(format_listing(cmd.sorted_subs()))
        lines.append("")
        lines.append(f"See 'appctl help {cmd.path} <subcommand>' for more information on a specific subcommand.")
    return "\n".join(lines)


def h_help(ctx, args, assoc):
    cmd, rest = resolve(ctx.root, args)
    terminal_columns()
    ctx.out(render_help(cmd))


def h_cli_version(ctx, args, assoc):
    ctx.out(f"appctl {VERSION}")


def cli_info_data():
    import platform
    rbin = runtime_bin()
    pkg = packages_dir()
    gpath = global_config_path()[0]
    project_cfg = find_project_config(os.getcwd())
    return [
        ("os", f"{platform.system()} {platform.release()} {platform.version()} {platform.machine()}"),
        ("shell", os.environ.get("SHELL") or os.environ.get("COMSPEC")),
        ("runtime_binary_name", os.path.basename(rbin)),
        ("runtime_binary_path", rbin),
        ("runtime_version", sys.version.split()[0]),
        ("appctl_root_dir", root_dir()),
        ("appctl_packages_dir", pkg if os.path.isdir(pkg) else None),
        ("appctl_global_config", gpath),
        ("appctl_project_config", project_cfg),
        ("appctl_cache_dir", cache_dir()),
        ("strict_args_mode", "on" if os.environ.get("APPCTL_STRICT_ARGS_MODE") else "off"),
        ("appctl_version", VERSION),
    ]


INFO_LABELS = {
    "os": "OS", "shell": "Shell", "runtime_binary_name": "Runtime binary",
    "runtime_binary_path": "Runtime binary path", "runtime_version": "Runtime version",
    "appctl_root_dir": "AppCtl root dir", "appctl_packages_dir": "AppCtl packages dir",
    "appctl_global_config": "AppCtl global config", "appctl_project_config": "AppCtl project config",
    "appctl_cache_dir": "AppCtl cache dir", "appctl_version": "AppCtl version",
    "strict_args_mode": "Strict args mode",
}


def h_cli_info(ctx, args, assoc):
    fmt = assoc.get("format") or "list"
    data = cli_info_data()
    if fmt == "json":
        ctx.out(json.dumps(dict(data), indent=4))
        return 0
    if fmt != "list":
        raise CLIError(f"Error: Invalid format: {fmt}.")
    for key, value in data:
        ctx.out(f"{INFO_LABELS[key]}:\t{'' if value is None else value}")


def h_site_create(ctx, args, assoc):
    require_runtime()
    title = assoc.get("title", args[0])
    save_site(args[0], assoc["type"], title)
    site_up(args[0], ctx.config)
    ctx.success(f"Created site '{args[0]}' (type: {assoc['type']}, title: {title}).")


def h_site_delete(ctx, args, assoc):
    if not confirm(f"Are you sure you want to delete site(s) {', '.join(args)}?", assoc):
        return 1
    require_runtime()
    for name in args:
        site_down(name, ctx.config)
        ctx.success(f"Deleted site '{name}'.")


def _site_value(value):
    """Complex values (JSON arrays/objects) given on the command line are stored as such."""
    if isinstance(value, str) and value.strip()[:1] in ("[", "{"):
        try:
            parsed = json.loads(value)
        except ValueError:
            return value
        if isinstance(parsed, (list, dict)):
            return parsed
    return value


def update_site(name, changes):
    """Persist field changes on an existing site (non-halting on failure)."""
    path = sites_store_path()
    try:
        sites = load_sites()
    except CLIError:
        return
    for site in sites:
        if site.get("name") == name:
            for k, v in changes.items():
                site[k] = _site_value(v)
            break
    else:
        return
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(sites, fh, indent=4)
        os.replace(tmp, path)
    except OSError as exc:
        OUT.warning(f"Unable to save site '{name}': {exc.strerror or exc}.")


def h_site_update(ctx, args, assoc):
    update_site(args[0], {k: v for k, v in assoc.items() if k not in ("yes", "format")})
    fields = ", ".join(f"{k}={assoc[k]}" for k in sorted(assoc))
    ctx.success(f"Updated site '{args[0]}' ({fields}).")


SITE_FIELD_PREFIX = "site_"
SITE_DEFAULT_FIELDS = ["id", "url", "title"]
# All standard site fields; always accepted by --field/--fields.
SITE_SCHEMA_FIELDS = ["id", "name", "url", "title", "status", "tags", "meta"]


def sites_store_path():
    return os.path.join(root_dir(), "sites.json")


def load_sites():
    path = sites_store_path()
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except OSError as e:
        raise CLIError(f"Error: Cannot read data file '{path}': {e.strerror}.")
    except ValueError:
        raise CLIError(f"Error: Data file '{path}' does not contain valid JSON.")
    if isinstance(data, dict) and isinstance(data.get("sites"), (list, dict)):
        # Wrapped store: {"sites": [...]} (or {"sites": {"<name>": {...}}}).
        data = data["sites"]
        if isinstance(data, list) and not data:
            return []
    if isinstance(data, dict) and data and all(isinstance(v, dict) for v in data.values()):
        # Store keyed by site name: {"<name>": {...record...}, ...}
        sites = []
        for key, record in data.items():
            site = dict(record)
            if "name" not in site and "url" not in site:
                site["name"] = key
            sites.append(site)
        return sites
    if isinstance(data, dict) and not data:
        return []
    if not isinstance(data, list) or not all(isinstance(i, dict) for i in data):
        raise CLIError(f"Error: Data file '{path}' must contain a JSON array of objects.")
    return data


def save_site(name, site_type, title):
    """Persist a created site in the site store (non-halting on failure)."""
    path = sites_store_path()
    try:
        sites = load_sites()
    except CLIError:
        sites = []
    record = {"name": name, "url": name, "title": title, "type": str(site_type),
              "status": "active", "tags": [], "meta": {}}
    for i, site in enumerate(sites):
        if site.get("name") == name:
            record["id"] = site.get("id", i + 1)
            sites[i] = {"id": record["id"], **{k: v for k, v in record.items() if k != "id"}}
            break
    else:
        ids = [s.get("id") for s in sites if isinstance(s.get("id"), int)]
        sites.append({"id": (max(ids) + 1) if ids else 1, **record})
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(sites, fh, indent=4)
        os.replace(tmp, path)
    except OSError as exc:
        OUT.warning(f"Unable to save site '{name}': {exc.strerror or exc}.")


def h_site_list(ctx, args, assoc):
    require_runtime()
    sites = load_sites()
    check_requirements()
    terminal_columns()
    fields = item_fields(sites) if sites else list(SITE_DEFAULT_FIELDS)
    fmt = assoc.get("format") or "table"
    formatter = Formatter(assoc, fields, SITE_FIELD_PREFIX, SITE_SCHEMA_FIELDS)
    if not sites and fmt == "table" and not assoc.get("field"):
        formatter.selected()  # validate --fields even without results
        ctx.info(f"No sites found (format: {fmt}).")
        return 0
    formatter.display(sites)


ITEM_FIELD_PREFIX = "item_"


def load_items(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except OSError as e:
        raise CLIError(f"Error: Cannot read data file '{path}': {e.strerror}.")
    except ValueError:
        raise CLIError(f"Error: Data file '{path}' does not contain valid JSON.")
    if not isinstance(data, list) or not all(isinstance(i, dict) for i in data):
        raise CLIError(f"Error: Data file '{path}' must contain a JSON array of objects.")
    return data


def item_fields(items):
    fields = []
    for item in items:
        for k in item:
            if k not in fields:
                fields.append(k)
    return fields


def item_id(item):
    for key in ("id", ITEM_FIELD_PREFIX + "id"):
        if key in item:
            return _cell(item[key])
    return None


def h_item_list(ctx, args, assoc):
    items = load_items(assoc["file"])
    ctx.debug(f"Loaded {len(items)} item(s) from {assoc['file']}", "items")
    Formatter(assoc, item_fields(items), ITEM_FIELD_PREFIX).display(items)


def h_item_get(ctx, args, assoc):
    items = load_items(assoc["file"])
    for item in items:
        if item_id(item) == args[0]:
            Formatter(assoc, list(item.keys()), ITEM_FIELD_PREFIX).display([item], single=True)
            return 0
    raise CLIError(f"Error: Invalid item ID: {args[0]}.")


def h_item_delete(ctx, args, assoc):
    path = assoc["file"]
    items = load_items(path)
    known = {item_id(i) for i in items}
    missing = [a for a in args if a not in known]
    if missing:
        raise CLIError(f"Error: Invalid item ID: {missing[0]}.")
    if not confirm(f"Are you sure you want to delete item(s) {', '.join(args)}?", assoc):
        return 1
    remaining = [i for i in items if item_id(i) not in set(args)]
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(remaining, indent=4) + "\n")
    except OSError as e:
        raise CLIError(f"Error: Cannot write data file '{path}': {e.strerror}.")
    for a in args:
        ctx.success(f"Deleted item '{a}'.")


# ---------------------------------------------------------------------------
# External process execution
# ---------------------------------------------------------------------------

class ProcessRun:
    """Result of a detailed external command execution."""

    def __init__(self, stdout, stderr, return_code, command, cwd, env, run_time):
        self.stdout = stdout
        self.stderr = stderr
        self.return_code = return_code
        self.command = command
        self.cwd = cwd
        self.env = env
        self.run_time = run_time

    def __repr__(self):
        return (f"ProcessRun(return_code={self.return_code!r}, "
                f"run_time={self.run_time:.3f})")


SIGNAL_WARNING = ("The command exited with code -1. This may indicate that signal handling "
                  "is misconfigured (e.g. SIGCHLD is ignored); check your signal handling "
                  "configuration.")


def _obfuscate(text, obfuscate):
    for secret in obfuscate or ():
        if secret:
            text = text.replace(str(secret), "******")
    return text


def _command_text(command):
    if isinstance(command, (list, tuple)):
        return " ".join(shlex.quote(str(c)) for c in command)
    return str(command)


def check_requirements():
    """Non-halting runtime requirement check for site commands (container engine)."""
    run_process_success(["docker", "ps"], timeout=10)


def run_process(command, cwd=None, env=None, obfuscate=None, group="exec", timeout=None):
    """Run an external command and return a ProcessRun with outputs and runtime."""
    shown = _obfuscate(_command_text(command), obfuscate)
    OUT.debug_msg(f"Running command: {shown}", group)
    started = time.monotonic()
    try:
        proc = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            shell=isinstance(command, str),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
        )
        stdout, stderr, code = proc.stdout, proc.stderr, proc.returncode
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        code = 124
    except OSError as exc:
        # The process could not be spawned, so no exit status could be
        # collected: report it as -1 (unknown status).
        stdout, stderr, code = "", str(exc), -1
    if code == 0 and _sigchld_ignored():
        # With SIGCHLD ignored the child's exit status is reaped by the kernel
        # and cannot be collected; report it as -1 (unknown status).
        code = -1
    if code == 255 or code < 0:
        # 255 is the 8-bit form of exit(-1); a negative code means the child
        # was terminated by a signal and has no normal exit status. Both are
        # reported as -1.
        code = -1
    run_time = time.monotonic() - started
    if stdout:
        OUT.debug_msg(f"STDOUT: {_obfuscate(stdout.rstrip(), obfuscate)}", group)
    if stderr:
        OUT.debug_msg(f"STDERR: {_obfuscate(stderr.rstrip(), obfuscate)}", group)
    OUT.debug_msg(f"Return code: {code}", group)
    if code == -1:
        OUT.warning(SIGNAL_WARNING)
    return ProcessRun(stdout, stderr, code, command, cwd, env, run_time)


def _sigchld_ignored():
    sig = getattr(signal, "SIGCHLD", None)
    if sig is None:
        return False
    try:
        return signal.getsignal(sig) == signal.SIG_IGN
    except (ValueError, OSError):
        return False


def terminal_columns(default=80):
    """Detect the terminal width by running external probe commands.

    Tries `tput cols`, then `stty size`, then a Python probe. Any probe
    exiting with code -1 triggers the (non-halting) signal-handling warning
    in run_process; detection then falls back to the default width.
    """
    env = dict(os.environ)
    for probe, pick in ((["tput", "cols"], 0), (["stty", "size"], 1)):
        result = run_process(probe, env=env)
        if result.return_code == -1:
            return default
        if result.return_code == 0:
            parts = str(result.stdout).split()
            try:
                cols = int(parts[pick])
                if cols > 0:
                    return cols
            except (IndexError, ValueError):
                pass
    probe = [sys.executable, "-c",
             "import shutil; print(shutil.get_terminal_size((%d, 24)).columns)" % default]
    result = run_process(probe, env=env)
    try:
        cols = int(str(result.stdout).strip())
        return cols if cols > 0 else default
    except ValueError:
        return default


def run_process_success(command, cwd=None, env=None, obfuscate=None, group="exec", timeout=None):
    """Run an external command; return True when it exits with code 0."""
    return run_process(command, cwd=cwd, env=env, obfuscate=obfuscate, group=group,
                       timeout=timeout).return_code == 0


RUNTIME_FLAGS = ("color", "debug", "quiet")


def runtime_args(config):
    """Global flags to forward to a re-dispatched child invocation."""
    out = []
    color = str(config.get("color", "auto")).lower()
    if color in TRUE_WORDS:
        out.append("--color")
    elif color in FALSE_WORDS and color != "":
        out.append("--no-color")
    debug = config.get("debug")
    if debug is True:
        out.append("--debug")
    elif debug:
        out.append(f"--debug={debug}")
    if config.get("quiet"):
        out.append("--quiet")
    return out


def run_self(args, config=None, parse=None, obfuscate=None, return_detail=False):
    """Re-dispatch appctl as a child process, preserving runtime configuration."""
    config = config or {}
    # The inherited environment carries APPCTL_CONFIG_PATH / APPCTL_ROOT_DIR etc.
    env = dict(os.environ)
    argv = [sys.executable, os.path.abspath(__file__)] + list(args) + runtime_args(config)
    result = run_process(argv, env=env, obfuscate=obfuscate)
    if parse == "json":
        try:
            result.stdout = json.loads(result.stdout) if result.stdout.strip() else None
        except ValueError:
            result.stdout = None
    if return_detail:
        return result
    return result.stdout


# ---------------------------------------------------------------------------
# File cache
# ---------------------------------------------------------------------------

CACHE_TTL = 15552000            # 180 days
CACHE_MAX_SIZE = 314572800      # 300 MiB
_KEY_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


class FileCache:
    def __init__(self, directory, ttl=CACHE_TTL, max_size=CACHE_MAX_SIZE):
        self.root = directory
        self.ttl = ttl
        self.max_size = max_size
        self.enabled = self._ensure_dir(directory)

    @staticmethod
    def _ensure_dir(path):
        if os.path.isdir(path):
            return True
        try:
            os.makedirs(path, exist_ok=True)
            return True
        except OSError as exc:
            reason = exc.strerror or str(exc)
            OUT.warning(f"Failed to create directory '{path}': {reason}.")
            return False

    @staticmethod
    def sanitize_key(key):
        import hashlib
        key = str(key)
        parts = []
        for part in key.replace("\\", "/").split("/"):
            clean = _KEY_SAFE_RE.sub("-", part).strip(".-")
            if clean:
                parts.append(clean[:64])
        readable = "-".join(parts)[:100] or "key"
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
        return f"{readable}-{digest}"

    def filename(self, key):
        return os.path.join(self.root, self.sanitize_key(key))

    def has(self, key, ttl=None):
        if not self.enabled:
            return False
        path = self.filename(key)
        if not os.path.isfile(path):
            return False
        ttl = self.ttl if ttl is None else ttl
        if ttl > 0 and os.path.getmtime(path) + ttl < time.time():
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
                return fh.read()
        except OSError:
            return False

    def write(self, key, content):
        if not self.enabled:
            return False
        path = self.filename(key)
        try:
            data = content.encode("utf-8") if isinstance(content, str) else content
            with open(path, "wb") as fh:
                fh.write(data)
            now = time.time()
            os.utime(path, (now, now))
            return True
        except OSError:
            return False

    def remove(self, key):
        path = self.filename(key)
        try:
            os.remove(path)
            return True
        except OSError:
            return False

    def _entries(self):
        out = []
        try:
            names = sorted(os.listdir(self.root))
        except OSError:
            return out
        for name in names:
            path = os.path.join(self.root, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            if os.path.isfile(path):
                out.append((st.st_mtime, name, path, st.st_size))
        return out

    def clean(self):
        """Remove expired entries, then evict least-recently-used ones over the limit."""
        if not self.enabled:
            return
        now = time.time()
        remaining = []
        for mtime, name, path, size in self._entries():
            if self.ttl > 0 and mtime + self.ttl < now:
                try:
                    os.remove(path)
                except OSError:
                    remaining.append((mtime, name, path, size))
            else:
                remaining.append((mtime, name, path, size))
        total = sum(e[3] for e in remaining)
        if total <= self.max_size:
            return
        for mtime, name, path, size in sorted(remaining, key=lambda e: (e[0], e[1])):
            if total <= self.max_size:
                break
            try:
                os.remove(path)
                total -= size
            except OSError:
                pass


def cache_dir():
    env = os.environ.get("APPCTL_CACHE_DIR")
    if env:
        return env
    return os.path.join(root_dir(), ".cache")


_CACHE = None


def get_cache():
    global _CACHE
    if _CACHE is None:
        _CACHE = FileCache(cache_dir())
    return _CACHE


# ---------------------------------------------------------------------------
# Archive extraction
# ---------------------------------------------------------------------------

UNSUPPORTED_ARCHIVE = "Error: Extraction only supported for '.zip' and '.tar.gz' file types."


def _safe_member(name):
    norm = os.path.normpath(name.replace("\\", "/"))
    return not (os.path.isabs(norm) or norm == ".." or norm.startswith(".." + os.sep))


def _extract_zip(archive, tempdir):
    try:
        import zipfile
    except ImportError:
        raise CLIError("Error: Extracting a zip file requires the 'zipfile' extension.")
    try:
        with zipfile.ZipFile(archive) as zf:
            for member in zf.namelist():
                if not _safe_member(member):
                    raise CLIError(f"Error: Unsafe path in archive: '{member}'.")
            zf.extractall(tempdir)
    except (zipfile.BadZipFile, OSError) as exc:
        raise CLIError(f"Error: Failed to extract zip archive '{archive}': {exc}.")


def _extract_targz(archive, tempdir):
    try:
        import tarfile
        with tarfile.open(archive, "r:gz") as tf:
            try:
                tf.extractall(tempdir, filter="data")
            except TypeError:
                for member in tf.getmembers():
                    if not _safe_member(member.name):
                        raise tarfile.TarError(f"unsafe path '{member.name}'")
                tf.extractall(tempdir)
        return
    except Exception as exc:  # noqa: BLE001 - any failure triggers a retry
        reason = str(exc) or exc.__class__.__name__
        OUT.warning(f"Failed to extract tarball with Python: {reason}. Retrying with system tar.")
    result = run_process(["tar", "-xzf", archive, "-C", tempdir])
    if result.return_code != 0:
        detail = result.stderr.strip() or f"exit code {result.return_code}"
        raise CLIError(f"Error: Failed to extract tarball '{archive}': {detail}")


def copy_overwrite_files(source, dest):
    """Copy the extracted tree into dest; return the list of files that could not be copied."""
    import shutil
    failed = []
    for dirpath, dirnames, filenames in os.walk(source):
        dirnames.sort()
        rel_dir = os.path.relpath(dirpath, source)
        target_dir = dest if rel_dir == "." else os.path.join(dest, rel_dir)
        try:
            os.makedirs(target_dir, exist_ok=True)
        except OSError:
            pass
        for name in sorted(filenames):
            rel = name if rel_dir == "." else os.path.join(rel_dir, name)
            rel = rel.replace(os.sep, "/")
            target = os.path.join(target_dir, name)
            src = os.path.join(dirpath, name)
            if os.path.lexists(target) and not os.access(target, os.W_OK):
                OUT.warning(f"Unable to copy '{rel}' to current directory.")
                failed.append(rel)
                continue
            try:
                shutil.copyfile(src, target)
            except OSError:
                OUT.warning(f"Unable to copy '{rel}' to current directory.")
                failed.append(rel)
    return failed


def extract_archive(archive, dest):
    import shutil
    import tempfile
    lower = archive.lower()
    if lower.endswith(".zip"):
        kind = "zip"
    elif lower.endswith(".tar.gz"):
        kind = "tar.gz"
    else:
        raise CLIError(UNSUPPORTED_ARCHIVE)
    tempdir = tempfile.mkdtemp(prefix="appctl-extract-")
    try:
        if kind == "zip":
            _extract_zip(archive, tempdir)
        else:
            _extract_targz(archive, tempdir)
        os.makedirs(dest, exist_ok=True)
        failed = copy_overwrite_files(tempdir, dest)
    finally:
        shutil.rmtree(tempdir, ignore_errors=True)
    if failed:
        raise CLIError("Error: There was an error overwriting existing files.")


def h_cli_extract(ctx, args, assoc):
    archive = assoc.get("archive")
    if not isinstance(archive, str) or not archive:
        raise CLIError("Error: Please provide a valid --archive path.")
    if not os.path.isfile(archive):
        raise CLIError(f"Error: Cannot find archive '{archive}'.")
    lower = archive.lower()
    if not (lower.endswith(".zip") or lower.endswith(".tar.gz")):
        raise CLIError(UNSUPPORTED_ARCHIVE)
    dest = assoc.get("path") or ctx.config.get("path")
    if not isinstance(dest, str) or not dest:
        dest = os.getcwd()
    cache = get_cache()
    cache.clean()
    ctx.debug(f"Extracting '{archive}' to '{dest}'.", "extract")
    extract_archive(archive, dest)
    ctx.success(f"Extracted '{archive}' to '{dest}'.")


# ---------------------------------------------------------------------------
# Container runtime, compose, volumes and networks
# ---------------------------------------------------------------------------

CONTAINER_RUNTIME = "docker"
RUNTIME_MISSING = ("Error: Container runtime is not installed. Please install the "
                   "container runtime to run AppCtl.")
COMPOSE_BASENAMES = ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")
OVERRIDE_BASENAMES = ("docker-compose.override.yml", "docker-compose.override.yaml",
                      "compose.override.yml", "compose.override.yaml")
COMPOSE_OVERRIDE_DIR = "compose.d"
TOOL_LABEL = "io.appctl"
PROJECT_LABEL = "io.appctl.project"


def is_compose_file(path):
    """A compose file is a readable YAML mapping (with .yml/.yaml extension)."""
    if not str(path).lower().endswith((".yml", ".yaml")) or not os.path.isfile(path):
        return False
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = _yaml().safe_load(fh)
    except Exception:
        return False
    return data is None or isinstance(data, dict)


def project_prefix(project):
    """Deterministic, runtime-safe prefix for project-scoped resources."""
    name = re.sub(r"[^a-z0-9]", "", str(project).lower())
    return name or "appctl"


def base_compose_file(directory):
    for name in COMPOSE_BASENAMES:
        path = os.path.join(directory, name)
        if os.path.isfile(path):
            return path
    return None


def services_dir():
    """Runtime layout directory holding the base project compose definition."""
    return os.path.join(root_dir(), "services")


DEFAULT_BASE_COMPOSE = """\
services:
  nginx:
    image: nginx:stable-alpine
    volumes:
      - htdocs:/var/www/htdocs
      - logs:/var/log/appctl
  php:
    image: php:8.2-fpm
    volumes:
      - htdocs:/var/www/htdocs
  db:
    image: mariadb:10
    volumes:
      - db_data:/var/lib/mysql
volumes:
  htdocs:
  db_data:
  logs:
"""


def ensure_base_compose(directory):
    """Make sure the tool's base project compose definition exists in its layout."""
    if base_compose_file(directory):
        return base_compose_file(directory)
    if os.path.abspath(directory) != os.path.abspath(services_dir()):
        return None
    path = os.path.join(directory, COMPOSE_BASENAMES[0])
    try:
        os.makedirs(directory, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(DEFAULT_BASE_COMPOSE)
        os.replace(tmp, path)
    except OSError:
        return None
    return path


def compose_directory(directory=None):
    """Directory whose compose definition drives compose operations.

    An explicit directory wins; otherwise the current directory is used when it
    holds a base compose file, else the tool's runtime layout (<root>/services).
    """
    if directory:
        return directory
    cwd = os.getcwd()
    if base_compose_file(cwd):
        return cwd
    return services_dir()


def discover_overrides(directory):
    """Optional overrides, in deterministic (sorted) order."""
    base = base_compose_file(directory)
    if os.path.abspath(directory) == os.path.abspath(services_dir()):
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            names = []
        return [os.path.join(directory, n) for n in names
                if os.path.join(directory, n) != base]
    found = [os.path.join(directory, n) for n in OVERRIDE_BASENAMES
             if os.path.isfile(os.path.join(directory, n))]
    extra = os.path.join(directory, COMPOSE_OVERRIDE_DIR)
    if os.path.isdir(extra):
        found += [os.path.join(extra, n) for n in sorted(os.listdir(extra))]
    return found


def compose_files(directory=None, config=None):
    """Ordered compose files: base first, then overrides (deterministic)."""
    directory = compose_directory(directory)
    config = config if config is not None else {}
    base = ensure_base_compose(directory)
    files = [base] if base and is_compose_file(base) else []
    custom = config.get("custom-compose")
    custom = "" if custom is None else str(custom)
    if custom.strip():
        path = os.path.expanduser(custom)
        path = path if os.path.isabs(path) else os.path.join(directory, path)
        if not os.path.isfile(path):
            OUT.warning(f"File: {path} does not exist. Falling back to default compose file.")
        elif is_compose_file(path) and path not in files:
            files.append(path)
    else:
        files += [p for p in discover_overrides(directory)
                  if is_compose_file(p) and p not in files]
    return files


def compose_command(files, project=None):
    """Compose invocation prefix (legacy docker-compose binary when available)."""
    import shutil
    if shutil.which("docker-compose"):
        cmd = ["docker-compose"]
    else:
        cmd = [CONTAINER_RUNTIME, "compose"]
    cmd += compose_file_args(files)
    if project:
        cmd += ["-p", project_prefix(project)]
    return cmd


def compose_file_args(files):
    out = []
    for f in files:
        out += ["-f", f]
    return out


def merged_compose_config(files):
    merged = {}
    for f in files:
        with open(f, "r", encoding="utf-8") as fh:
            data = _yaml().safe_load(fh) or {}
        merged = _deep_merge(merged, data)
    return merged


def _deep_merge(base, override):
    if isinstance(base, dict) and isinstance(override, dict):
        out = dict(base)
        for k, v in override.items():
            out[k] = _deep_merge(base[k], v) if k in base else v
        return out
    return override


def compose_services(directory=None, config=None):
    files = compose_files(directory, config)
    services = merged_compose_config(files).get("services") or {}
    return list(services.keys()) if isinstance(services, dict) else []


def service_exists(service, directory=None, config=None):
    return service in compose_services(directory, config)


def runtime_installed():
    import shutil
    return shutil.which(CONTAINER_RUNTIME) is not None


def require_runtime():
    if not runtime_installed():
        raise CLIError(RUNTIME_MISSING)


def container_status(name):
    """Return 'running', 'exited' or None (missing)."""
    require_runtime()
    result = run_process([CONTAINER_RUNTIME, "inspect", "-f", "{{.State.Status}}", name])
    if result.return_code != 0:
        return None
    state = str(result.stdout).strip().lower()
    if state in ("running", "true"):
        return "running"
    return "exited"


def start_container(name):
    return run_process_success([CONTAINER_RUNTIME, "start", name])


def stop_container(name):
    return run_process_success([CONTAINER_RUNTIME, "stop", name])


def restart_container(name):
    return run_process_success([CONTAINER_RUNTIME, "restart", name])


def boot_container(name, create_command=None):
    status = container_status(name)
    if status == "exited":
        return start_container(name)
    if status == "running":
        return True
    if create_command:
        return run_process_success(create_command)
    return False


def compose_up(directory=None, services=None, config=None, project=None):
    files = compose_files(directory, config)
    if not files:
        return False
    cmd = compose_command(files, project) + ["up", "-d"] + list(services or [])
    return run_process_success(cmd, cwd=compose_directory(directory))


def compose_down(directory=None, config=None, project=None):
    files = compose_files(directory, config)
    if not files:
        return False
    cmd = compose_command(files, project) + ["down", "--volumes", "--remove-orphans"]
    return run_process_success(cmd, cwd=compose_directory(directory))


def compose_exec(directory, service, command, user=None, shell="sh", shell_wrapper=False,
                 config=None, project=None, files=None):
    config = config or {}
    if files is None:
        files = compose_files(directory, config)
    cmd = compose_command(files, project) + ["exec"]
    skip_tty = str(config.get("skip-tty", False)).strip().lower() in TRUE_WORDS
    if skip_tty:
        cmd.append("-T")
    if user:
        cmd += ["--user", str(user)]
    cmd.append(service)
    if shell_wrapper:
        cmd += [shell, "-c", command if isinstance(command, str) else _command_text(command)]
    else:
        cmd += shlex.split(command) if isinstance(command, str) else list(command)
    return run_process(cmd, cwd=compose_directory(directory))


def volume_name(project, name):
    return f"{project_prefix(project)}_{name}"


def volume_exists(name):
    return run_process_success([CONTAINER_RUNTIME, "volume", "inspect", name])


def create_volumes(project, volumes, base_dir=None):
    created = []
    for spec in volumes:
        if spec.get("skip_volume") is True:
            continue
        name = volume_name(project, spec["name"])
        if volume_exists(name):
            continue
        ok = run_process_success([CONTAINER_RUNTIME, "volume", "create",
                                  "--label", f"{TOOL_LABEL}=true",
                                  "--label", f"{PROJECT_LABEL}={project}", name])
        if ok and base_dir and spec.get("path_to_symlink") and sys.platform != "darwin":
            target = os.path.join(base_dir, spec["path_to_symlink"])
            try:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                if not os.path.lexists(target):
                    os.symlink(f"/var/lib/docker/volumes/{name}/_data", target)
            except OSError:
                pass
        if ok:
            created.append(name)
    return created


def volume_mounts(volumes, platform=None):
    platform = platform or sys.platform
    mounts = []
    for spec in volumes:
        if platform == "darwin" and spec.get("skip_darwin"):
            continue
        if platform.startswith("linux") and spec.get("skip_linux"):
            continue
        source = spec.get("name")
        mounts.append(f"{source}:{spec.get('path_to_mount', '')}" if spec.get("path_to_mount")
                      else source)
    return mounts


def create_network(project):
    name = f"{project_prefix(project)}-network"
    return run_process_success([CONTAINER_RUNTIME, "network", "create",
                                "--label", f"{TOOL_LABEL}=true",
                                "--label", f"{PROJECT_LABEL}={project}", name])


def connect_network(network, container):
    if not run_process_success([CONTAINER_RUNTIME, "network", "connect", network, container]):
        raise CLIError(f"Error: There was some error connecting to {container}.")
    OUT.success(f"Connected {container} to network {network}.")
    return True


def disconnect_network(network, container):
    if run_process_success([CONTAINER_RUNTIME, "network", "disconnect", network, container]):
        OUT.log("info", f"Disconnected {container} from network {network}.")
        return True
    OUT.warning(f"Error in disconnecting from Docker network of {container}")
    return False


def remove_network(name):
    return run_process_success([CONTAINER_RUNTIME, "network", "rm", name])


def network_exists(name):
    return run_process_success([CONTAINER_RUNTIME, "network", "inspect", name])


def h_site_config(ctx, args, assoc):
    directory = compose_directory()
    if ensure_base_compose(directory) is None:
        raise CLIError(f"Error: No compose file found in {directory}.")
    files = compose_files(directory, ctx.config)
    merged = merged_compose_config(files)
    if assoc.get("services"):
        services = merged.get("services") or {}
        for name in (services if isinstance(services, dict) else []):
            ctx.out(str(name))
        return 0
    ctx.out(_yaml().safe_dump(merged, default_flow_style=False, sort_keys=False).rstrip("\n"))
    return 0


GLOBAL_CONTAINER = "appctl_global_proxy"
GLOBAL_CONTAINER_IMAGE = "nginx:stable-alpine"
PROJECT_VOLUMES = [
    {"name": "htdocs", "path_to_symlink": "app/htdocs", "path_to_mount": "/var/www/htdocs"},
    {"name": "db_data", "path_to_mount": "/var/lib/mysql"},
    {"name": "logs", "path_to_symlink": "logs", "path_to_mount": "/var/log/appctl"},
]


def network_name(project):
    return f"{project_prefix(project)}-network"


def boot_global_container():
    create = [CONTAINER_RUNTIME, "run", "-d", "--name", GLOBAL_CONTAINER,
              "--restart=always", "--label", f"{TOOL_LABEL}=true", GLOBAL_CONTAINER_IMAGE]
    return boot_container(GLOBAL_CONTAINER, create)


def site_up(name, config):
    """Create the project's network, volumes and services, and bring them up."""
    create_network(name)
    create_volumes(name, PROJECT_VOLUMES, os.path.join(root_dir(), "sites", name))
    boot_global_container()
    files = compose_files(None, config)
    if files:
        cmd = compose_command(files, name) + ["up", "-d"]
        run_process_success(cmd, cwd=compose_directory())
        services = merged_compose_config(files).get("services") or {}
        if isinstance(services, dict) and services:
            first = next(iter(services))
            compose_exec(None, str(first), "mkdir -p /var/www/htdocs", shell_wrapper=True,
                         config=config, project=name, files=files)
    connect_network(network_name(name), GLOBAL_CONTAINER)


def site_down(name, config):
    """Tear down the project's containers, networks and volumes."""
    disconnect_network(network_name(name), GLOBAL_CONTAINER)
    compose_down(None, config, project=name)
    if network_exists(network_name(name)):
        remove_network(network_name(name))


def build_tree():
    root = Command(None)
    root.add(Command("help", synopsis="[<command>...]",
                     shortdesc="Get help on appctl, or on a specific command.",
                     handler=h_help))
    cli = root.add(Command("cli", shortdesc="Review current appctl info."))
    cli.add(Command("version", shortdesc="Print appctl version.", handler=h_cli_version))
    cli.add(Command("info", synopsis="[--format=<format>]",
                    shortdesc="Print various details about the appctl environment.",
                    handler=h_cli_info))
    cli.add(Command("completions", synopsis="--line=<line> --point=<point> [--shell=<shell>]",
                    shortdesc="Generate tab completion strings.", handler=h_cli_completions))
    cli.add(Command("update", synopsis="[--stable] [--nightly] [--yes] [--archive=<archive-path>] "
                    "[--path=<destination>]",
                    shortdesc="Update AppCtl to the latest release.", handler=h_cli_update))
    cli.add(Command("check-update", synopsis="[--patch] [--minor] [--major] [--format=<format>] "
                    "[--field=<field>] [--fields=<fields>]",
                    shortdesc="Check to see if there is a newer version of AppCtl available.",
                    handler=h_cli_check_update))
    cli.add(Command("param-dump", synopsis="[--with-values] [--format=<format>]",
                    shortdesc="Dump the list of global parameters, as JSON or in var_export format.",
                    handler=h_cli_param_dump))
    cli.add(Command("cmd-dump", shortdesc="Dump the list of installed commands, as JSON.",
                    handler=h_cli_cmd_dump))
    cli.add(Command("has-command", synopsis="<command-name>",
                    shortdesc="Detect if a command exists.", handler=h_cli_has_command))
    cli.add(Command("self-uninstall", synopsis="[--yes]",
                    shortdesc="Remove AppCtl and all its resources from the system.",
                    handler=h_cli_self_uninstall))
    cli.add(Command("alias", synopsis="[--format=<format>]",
                    shortdesc="List available aliases.", handler=h_cli_alias))
    cli.add(Command("aliases", synopsis="[--format=<format>]",
                    shortdesc="List available aliases.", handler=h_cli_alias))
    item = root.add(Command("item", shortdesc="Inspect items stored in a JSON data file."))
    fmt = "[--format=<format>] [--fields=<fields>] [--field=<field>]"
    item.add(Command("list", synopsis=f"--file=<file> {fmt}", shortdesc="List items.",
                     handler=h_item_list, defaults={"format": "table"}))
    item.add(Command("get", synopsis=f"<id> --file=<file> {fmt}", shortdesc="Get a single item.",
                     handler=h_item_get, defaults={"format": "table"}))
    item.add(Command("delete", synopsis="<id>... --file=<file> [--yes]",
                     shortdesc="Delete one or more items.", handler=h_item_delete))
    site = root.add(Command("site", shortdesc="Manage sites."))
    site.add(Command("create", synopsis="<site-name> --type=<type> [--title=<title>] [--force] [--format=<format>]",
                     shortdesc="Create a new site.", handler=h_site_create))
    site.add(Command("delete", synopsis="<site-name>... [--yes] [--format=<format>]",
                     shortdesc="Delete one or more sites.", handler=h_site_delete))
    site.add(Command("update", synopsis="<site-name> --title=<title> [--<field>=<value>]",
                     shortdesc="Update a site's title and other fields.", handler=h_site_update))
    site.add(Command("list", synopsis=fmt, shortdesc="List sites.",
                     handler=h_site_list, alias="ls", defaults={"format": "table"}))
    site.add(Command("config", synopsis="[--services]",
                     shortdesc="Show the merged compose configuration.", handler=h_site_config))
    return root


# ---------------------------------------------------------------------------
# Persistent state database
# ---------------------------------------------------------------------------

DB_FILENAME = "appctl.sqlite"


def db_path():
    return os.path.join(root_dir(), "db", DB_FILENAME)


def utc_now():
    """Deterministic, machine-parseable UTC timestamp (ISO 8601, second precision)."""
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


MIGRATIONS_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS {name} ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " migration VARCHAR NOT NULL,"
    " type VARCHAR NOT NULL,"
    " timestamp DATETIME NOT NULL,"
    " UNIQUE (migration, type))")


class StateDB:
    """SQLite-backed store for key-value options and migration history."""

    _instance = None

    def __init__(self, path=None):
        import sqlite3
        self.path = path or db_path()
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            self.conn = sqlite3.connect(self.path)
        except (OSError, sqlite3.Error) as exc:
            detail = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
            raise CLIError("Error: Unable to initialize connection to appctl sqlite "
                           f"database: {detail}")
        try:
            with self.conn:
                self.conn.execute(
                    "CREATE TABLE IF NOT EXISTS options ("
                    " key VARCHAR NOT NULL PRIMARY KEY,"
                    " value VARCHAR NOT NULL)")
                self.conn.execute(MIGRATIONS_SCHEMA.format(name="migrations"))
                cols = [r[1] for r in
                        self.conn.execute("PRAGMA table_info(migrations)").fetchall()]
                if "id" not in cols:
                    # Legacy layout without an id column: rebuild, keeping rows
                    # in their recorded order.
                    self.conn.execute("DROP TABLE IF EXISTS migrations_new")
                    self.conn.execute(MIGRATIONS_SCHEMA.format(name="migrations_new"))
                    self.conn.execute(
                        "INSERT INTO migrations_new (migration, type, timestamp) "
                        "SELECT migration, type, timestamp FROM migrations "
                        "ORDER BY rowid")
                    self.conn.execute("DROP TABLE migrations")
                    self.conn.execute("ALTER TABLE migrations_new RENAME TO migrations")
        except sqlite3.Error as exc:
            try:
                self.conn.close()
            except sqlite3.Error:
                pass
            raise CLIError(f"Error: Encountered Error while creating table: {exc}")

    @classmethod
    def get(cls):
        if cls._instance is None or cls._instance.path != db_path():
            cls._instance = cls()
        return cls._instance

    # -- options -----------------------------------------------------------
    def get_option(self, key):
        row = self.conn.execute("SELECT value FROM options WHERE key = ?",
                                (str(key),)).fetchone()
        return False if row is None else str(row[0])

    def set_option(self, key, value):
        with self.conn:
            self.conn.execute(
                "INSERT INTO options (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(key), str(value)))

    # -- migrations --------------------------------------------------------
    def add_migration(self, migration, mtype, timestamp=None):
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO migrations (migration, type, timestamp) "
                "VALUES (?, ?, ?)", (str(migration), str(mtype), timestamp or utc_now()))

    def remove_migration(self, migration, mtype=None):
        with self.conn:
            if mtype is None:
                self.conn.execute("DELETE FROM migrations WHERE migration = ?",
                                  (str(migration),))
            else:
                self.conn.execute("DELETE FROM migrations WHERE migration = ? AND type = ?",
                                  (str(migration), str(mtype)))

    def migrations(self, mtype=None):
        sql = "SELECT migration, type, timestamp FROM migrations"
        params = ()
        if mtype is not None:
            sql += " WHERE type = ?"
            params = (str(mtype),)
        sql += " ORDER BY migration, type"
        return [{"migration": m, "type": t, "timestamp": ts}
                for m, t, ts in self.conn.execute(sql, params).fetchall()]

    def is_migrated(self, migration, mtype=None):
        return any(r["migration"] == str(migration) for r in self.migrations(mtype))


def get_option(key):
    return StateDB.get().get_option(key)


def set_option(key, value):
    StateDB.get().set_option(key, value)


# ---------------------------------------------------------------------------
# Version upgrade infrastructure
# ---------------------------------------------------------------------------

UPGRADE_ERROR = "Error: There was some error while migrating. Please check logs."
MIN_DISK_BYTES = 5 * 1024 ** 3
DISK_SPACE_ERROR = ("Error: Not enough free disk space: minimum 5GB disk space is required "
                    "to run the upgrade.")
TOOL_SOURCE = "appctl"
MIGRATION_TYPES = ("db", "container")
IMAGE_VERSIONS_OPTION = "image_versions"
MIN_COMPOSE_VERSION = "2.0.0"
COMPOSE_DOWNLOAD_URL = ("https://github.com/docker/compose/releases/download/v{version}/"
                        "docker-compose-{system}-{machine}")


class UpgradeFailed(Exception):
    pass


class RevertableSteps:
    """Run steps in order; on failure undo the completed ones in reverse order.

    A step is ``(name, do, undo)``; ``undo`` may be None (skipped silently on
    rollback). Undo failures are logged and rollback continues.
    """

    def __init__(self):
        self.steps = []

    def add(self, name, do, undo=None):
        self.steps.append((name, do, undo))

    def execute(self):
        done = []
        for name, do, undo in self.steps:
            try:
                ok = do()
            except Exception as exc:  # noqa: BLE001
                OUT.log("error", f"Step '{name}' failed: {exc}")
                ok = False
            if ok is False:
                OUT.log("error", f"Step '{name}' failed. Rolling back.")
                self.rollback(done)
                return False
            done.append((name, undo))
        return True

    @staticmethod
    def rollback(done):
        for name, undo in reversed(done):
            if undo is None:
                continue
            try:
                if undo() is False:
                    raise RuntimeError("undo action reported failure")
            except Exception as exc:  # noqa: BLE001
                OUT.warning(f"Unable to revert step '{name}': {exc}")


def tool_dir():
    return os.path.dirname(os.path.abspath(__file__))


def migration_sources():
    """(source-name, base-directory) pairs: the tool first, then extensions."""
    sources = [(TOOL_SOURCE, tool_dir())]
    root = root_dir()
    if os.path.realpath(root) != os.path.realpath(tool_dir()):
        # The tool's own artifacts may also live under the tool root directory.
        sources.append((TOOL_SOURCE, root))
    pkg = packages_dir()
    try:
        names = sorted(os.listdir(pkg))
    except OSError:
        names = []
    for name in names:
        path = os.path.join(pkg, name)
        if os.path.isdir(path):
            sources.append((name, path))
    return sources


def migration_id(source, stem):
    return f"{source}/{stem}"


def discover_migrations(mtype):
    """Pending migrations of a type, sorted by (file stem, source)."""
    applied = {r["migration"] for r in StateDB.get().migrations(mtype)}
    found = []
    seen = set()
    for source, base in migration_sources():
        d = os.path.join(base, "migrations", mtype)
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for fname in names:
            if not fname.endswith(".py") or fname.startswith(("_", ".")):
                continue
            stem = fname[:-3]
            mid = migration_id(source, stem)
            if mid in applied or mid in seen:
                continue
            seen.add(mid)
            found.append({"id": mid, "stem": stem, "source": source,
                          "path": os.path.join(d, fname), "type": mtype})
    found.sort(key=lambda m: (m["stem"], m["source"]))
    return found


def load_migration(migration):
    import importlib.util
    path = migration["path"]
    if not os.path.isfile(path):
        raise CLIError(f"Error: Migration file not found: {path}")
    modname = "appctl_migration_" + re.sub(r"[^A-Za-z0-9_]", "_",
                                           f"{migration['type']}_{migration['id']}")
    spec = importlib.util.spec_from_file_location(modname, path)
    if spec is None or spec.loader is None:
        raise CLIError(f"Error: Migration file not found: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def execute_migrations(mtype):
    pending = discover_migrations(mtype)
    if not pending:
        return
    db = StateDB.get()
    completed = []
    for migration in pending:
        try:
            module = load_migration(migration)
            up = getattr(module, "up", None)
            if callable(up):
                OUT.log("info", f"Running {mtype} migration {migration['id']}")
                if up() is False:
                    raise RuntimeError("migration reported failure")
            db.add_migration(migration["id"], mtype)
            completed.append((migration, module))
        except Exception as exc:  # noqa: BLE001 - includes CLIError
            if isinstance(exc, CLIError) and "not found" in exc.message:
                msg = exc.message
            else:
                msg = f"Error: Migration {migration['id']} failed: {exc}"
            OUT.log("error", msg)
            for done, mod in reversed(completed):
                down = getattr(mod, "down", None)
                if callable(down):
                    try:
                        down()
                    except Exception as undo_exc:  # noqa: BLE001
                        OUT.warning(f"Unable to revert migration {done['id']}: {undo_exc}")
                try:
                    db.remove_migration(done["id"], mtype)
                except Exception as rm_exc:  # noqa: BLE001
                    OUT.log("error", f"Unable to remove migration record {done['id']}: {rm_exc}")
            raise CLIError(msg)


# -- disk space ---------------------------------------------------------------

def _existing_parent(path):
    path = os.path.abspath(path)
    while not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return path


def free_bytes(path):
    """Free space for ``path``: the lowest of what df and the OS report."""
    import shutil
    values = []
    try:
        proc = subprocess.run(["df", "-Pk", path], capture_output=True, text=True,
                              timeout=30, stdin=subprocess.DEVNULL)
        if proc.returncode == 0:
            lines = [l for l in proc.stdout.splitlines() if l.strip()]
            fields = lines[-1].split()
            values.append(int(fields[3]) * 1024)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        pass
    try:
        target = path if os.path.exists(path) else _existing_parent(path)
        values.append(int(shutil.disk_usage(target).free))
    except (OSError, ValueError, TypeError):
        pass
    return min(values) if values else None


def runtime_data_root():
    if not runtime_installed():
        return None
    try:
        result = run_process([CONTAINER_RUNTIME, "info", "--format", "{{.DockerRootDir}}"],
                             timeout=60)
    except Exception:  # noqa: BLE001
        return None
    if result.return_code != 0:
        return None
    value = str(result.stdout).strip()
    if not value:
        return None
    for line in value.splitlines():
        # Human-readable `docker info` output (format template not honoured).
        m = re.match(r"\s*Docker Root Dir:\s*(\S.*?)\s*$", line)
        if m:
            return m.group(1)
    lines = [l.strip() for l in value.splitlines() if l.strip()]
    return lines[-1] if lines else None


def check_disk_space():
    paths = [root_dir()]
    data_root = runtime_data_root()
    if data_root:
        paths.append(data_root)
    for path in paths:
        free = free_bytes(path)
        if free is not None and free < MIN_DISK_BYTES:
            raise CLIError(DISK_SPACE_ERROR)


# -- images ---------------------------------------------------------------------

def split_image(image):
    """('repo', 'tag') with exact string tags (default 'latest')."""
    image = str(image)
    if "@" in image:
        repo, digest = image.split("@", 1)
        return repo, "@" + digest
    last = image.rsplit("/", 1)[-1]
    if ":" in last:
        repo, tag = image.rsplit(":", 1)
        return repo, tag
    return image, "latest"


def project_images(config):
    try:
        files = compose_files(services_dir(), config)
        services = merged_compose_config(files).get("services") or {}
    except Exception:  # noqa: BLE001
        return []
    images = []
    if isinstance(services, dict):
        for svc in services.values():
            if isinstance(svc, dict) and svc.get("image"):
                img = str(svc["image"])
                if img not in images:
                    images.append(img)
    return images


def managed_images(config):
    images = [GLOBAL_CONTAINER_IMAGE]
    for img in project_images(config):
        if img not in images:
            images.append(img)
    return images


def stored_image_versions():
    raw = get_option(IMAGE_VERSIONS_OPTION)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def image_present(image):
    result = run_process([CONTAINER_RUNTIME, "image", "inspect", image], timeout=120)
    # A negative code means the exit status could not be observed (e.g. broken
    # signal handling): that is no evidence that the image is missing.
    return result.return_code == 0 or result.return_code < 0


def runtime_image_tags():
    """{repo: set(tags)} as reported by the runtime's image listing.

    An unreachable runtime yields an empty mapping (no observed state).
    """
    try:
        result = run_process([CONTAINER_RUNTIME, "images", "--format",
                              "{{.Repository}}:{{.Tag}}"], timeout=120)
    except Exception:  # noqa: BLE001
        return {}
    if result.return_code != 0:
        return {}
    observed = {}
    for line in str(result.stdout or "").splitlines():
        line = line.strip()
        if not line or line.startswith("REPOSITORY"):
            continue
        cols = line.split()
        if len(cols) >= 2:
            # Default table layout: REPOSITORY TAG IMAGE ID ...
            repo, tag = cols[0], cols[1]
        elif ":" in line:
            repo, tag = line.rsplit(":", 1)
        else:
            continue
        if not repo or repo == "<none>" or tag == "<none>":
            continue
        observed.setdefault(repo, set()).add(tag)
    return observed


def changed_images(images):
    """Images whose observed (runtime) or recorded version differs from target.

    An image whose repository is not present at all (nothing installed yet)
    is not a change. Tags are compared as exact strings.
    """
    stored = stored_image_versions()
    observed = runtime_image_tags()
    changed = []
    for image in images:
        repo, tag = split_image(image)
        if repo in observed and tag not in observed[repo]:
            changed.append(image)
        elif repo in stored and stored[repo] != tag:
            changed.append(image)
    return changed


def pull_images(images):
    for image in images:
        if not run_process_success([CONTAINER_RUNTIME, "pull", image]):
            OUT.error(f"Unable to pull {image}. Please check logs for more details.")
            raise UpgradeFailed(f"pull {image}")


# -- compose tool -----------------------------------------------------------------

def parse_semver(text):
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", str(text))
    if not m:
        return None
    return tuple(int(g or 0) for g in m.groups())


def compose_binary_version(path):
    try:
        proc = subprocess.run([path, "version", "--short"], capture_output=True, text=True,
                              timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return parse_semver(proc.stdout)


def maybe_upgrade_compose_tool():
    """Replace an outdated docker-compose binary, keeping the old one on failure."""
    import shutil
    import platform
    path = shutil.which("docker-compose")
    if not path:
        return
    current = compose_binary_version(path)
    minimum = parse_semver(MIN_COMPOSE_VERSION)
    if current is None or current >= minimum:
        return
    backup = path + ".appctl-backup"
    tmp = path + ".appctl-new"
    try:
        import urllib.request
        url = COMPOSE_DOWNLOAD_URL.format(version=MIN_COMPOSE_VERSION,
                                          system=platform.system().lower(),
                                          machine=platform.machine())
        with urllib.request.urlopen(url, timeout=120) as resp, open(tmp, "wb") as fh:
            shutil.copyfileobj(resp, fh)
        os.chmod(tmp, 0o755)
        new_version = compose_binary_version(tmp)
        if new_version is None or new_version < minimum:
            raise RuntimeError("downloaded compose tool is not usable")
        shutil.copy2(path, backup)
        try:
            os.replace(tmp, path)
            if compose_binary_version(path) is None:
                raise RuntimeError("upgraded compose tool is not usable")
        except Exception:
            os.replace(backup, path)
            raise
        try:
            os.remove(backup)
        except OSError:
            pass
    except Exception as exc:  # noqa: BLE001
        OUT.log("warning", f"Unable to upgrade docker-compose, keeping existing one: {exc}")
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


# -- containers -----------------------------------------------------------------

def _docker(*args):
    return run_process_success([CONTAINER_RUNTIME, *args])


def _require(ok, what):
    if not ok:
        raise RuntimeError(what)
    return True


def add_global_container_steps(steps, changed):
    if GLOBAL_CONTAINER_IMAGE not in changed:
        return
    backup = f"{GLOBAL_CONTAINER}_backup"
    existed = container_status(GLOBAL_CONTAINER) is not None
    create = [CONTAINER_RUNTIME, "run", "-d", "--name", GLOBAL_CONTAINER,
              "--restart=always", "--label", f"{TOOL_LABEL}=true", GLOBAL_CONTAINER_IMAGE]
    if existed:
        steps.add("stop global container",
                  lambda: _require(_docker("stop", GLOBAL_CONTAINER), "stop"),
                  lambda: _docker("start", GLOBAL_CONTAINER))
        steps.add("backup global container",
                  lambda: _require(_docker("rename", GLOBAL_CONTAINER, backup), "rename"),
                  lambda: _docker("rename", backup, GLOBAL_CONTAINER))
    steps.add("create global container",
              lambda: _require(run_process_success(create), "run"),
              lambda: _docker("rm", "-f", GLOBAL_CONTAINER))
    if existed:
        steps.add("remove old global container", lambda: _docker("rm", "-f", backup) or True)


def add_project_steps(steps, changed, config):
    images = project_images(config)
    affected = [i for i in images if i in changed]
    if not affected:
        return
    try:
        sites = load_sites()
    except CLIError:
        sites = []
    files = compose_files(services_dir(), config)
    if not files:
        return
    cwd = services_dir()
    for site in sites:
        name = site.get("name") or site.get("url")
        if not name:
            continue
        base = compose_command(files, str(name))
        steps.add(f"stop {name}",
                  lambda b=base: _require(run_process_success(b + ["stop"], cwd=cwd), "stop"),
                  lambda b=base: run_process_success(b + ["start"], cwd=cwd))
        steps.add(f"recreate {name}",
                  lambda b=base: _require(run_process_success(b + ["up", "-d"], cwd=cwd), "up"),
                  lambda b=base: run_process_success(b + ["up", "-d"], cwd=cwd))


# -- orchestration -------------------------------------------------------------

def finalize_upgrade(images):
    versions = stored_image_versions()
    for image in images:
        repo, tag = split_image(image)
        versions[repo] = tag
    set_option(IMAGE_VERSIONS_OPTION, json.dumps(versions, sort_keys=True))
    set_option("version", VERSION)
    if runtime_installed():
        for kind in ("image", "network"):
            args = [kind, "prune", "-f", "--filter", f"label={TOOL_LABEL}"]
            if kind == "image":
                args.insert(2, "-a")
            try:
                if not _docker(*args):
                    OUT.log("warning", f"Unable to prune old {kind}s.")
            except Exception as exc:  # noqa: BLE001
                OUT.log("warning", f"Unable to prune old {kind}s: {exc}")


def run_upgrade(config):
    check_disk_space()
    execute_migrations("db")
    execute_migrations("container")
    images = managed_images(config)
    has_runtime = runtime_installed()
    try:
        if has_runtime:
            changed = changed_images(images)
            pull_images(changed)
            maybe_upgrade_compose_tool()
            steps = RevertableSteps()
            add_global_container_steps(steps, changed)
            add_project_steps(steps, changed, config)
            if not steps.execute():
                raise UpgradeFailed("container upgrade")
    except (UpgradeFailed, CLIError) as exc:
        OUT.log("error", f"Upgrade failed: {exc}")
        raise CLIError(UPGRADE_ERROR)
    finalize_upgrade(images)


def maybe_upgrade(config):
    stored = get_option("version")
    # A missing recorded version (fresh state) is a version change too.
    if stored == VERSION:
        return
    run_upgrade(config)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

class GlobalParam:
    def __init__(self, name, runtime, file, default=None, deprecated=False, hidden=False):
        self.name = name
        self.runtime = runtime
        self.file = file
        self.default = default
        self.deprecated = deprecated
        self.hidden = hidden


GLOBAL_PARAMS = {p.name: p for p in [
    GlobalParam("disabled_commands", False, True, []),
    GlobalParam("projects_path", False, True),
    GlobalParam("locale", False, True, "en_US"),
    GlobalParam("cert-email", False, True),
    GlobalParam("env", False, True),
    GlobalParam("admin-email", False, True),
    GlobalParam("sysctl", False, True),
    GlobalParam("skip-tty", True, True, False),
    GlobalParam("custom-compose", False, True),
    GlobalParam("installer_version", False, True, "stable"),
    GlobalParam("color", True, True, "auto"),
    GlobalParam("debug", True, False, False),
    GlobalParam("quiet", True, False, False),
]}

ALIAS_RE = re.compile(r"^@[A-Za-z0-9_.\-]+$")
CONFIG_DEFAULTS = (("locale", "en_US"), ("installer_version", "stable"))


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
        return env, True
    explicit = bool(os.environ.get("APPCTL_ROOT_DIR"))
    return os.path.join(root_dir(), "config", "config.yml"), explicit


def _yaml():
    import yaml
    return yaml


def merge_values(base, override, append):
    if isinstance(base, dict) and isinstance(override, dict):
        out = dict(base)
        for k, v in override.items():
            out[k] = merge_values(out[k], v, append) if k in out else v
        return out
    if append and isinstance(base, list) and isinstance(override, list):
        return base + override
    return override


def annotate_aliases(data, directory):
    """Absolutize local alias paths relative to the defining file's directory."""
    for key, value in data.items():
        if isinstance(key, str) and key.startswith("@") and isinstance(value, dict):
            if "path" in value and "ssh" not in value and isinstance(value["path"], str):
                value["path"] = os.path.normpath(os.path.join(directory, os.path.expanduser(value["path"])))


def load_config_file(path, seen=None):
    """Load a YAML config file, resolving `_: inherit`. Returns (data, merge_flag)."""
    seen = set() if seen is None else seen
    real = os.path.realpath(path)
    if real in seen:
        raise CLIError(f"Error: Circular config inheritance detected in '{path}'.")
    seen.add(real)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = _yaml().safe_load(fh)
    except OSError as e:
        raise CLIError(f"Error: Cannot read config file '{path}': {e.strerror}.")
    except Exception as e:  # yaml errors
        raise CLIError(f"Error: Invalid YAML in config file '{path}': {e}")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise CLIError(f"Error: Config file '{path}' must contain a mapping.")
    directory = os.path.dirname(os.path.abspath(path))
    meta = data.pop("_", None) or {}
    if not isinstance(meta, dict):
        meta = {}
    merge = bool(meta.get("merge"))
    annotate_aliases(data, directory)
    inherit = meta.get("inherit")
    if inherit:
        ipath = os.path.join(directory, os.path.expanduser(str(inherit)))
        base, _ = load_config_file(ipath, seen)
        data = merge_values(base, data, merge)
    return data, merge


def find_project_config(start):
    directory = os.path.abspath(start)
    while True:
        for name in ("appctl.local.yml", "appctl.yml"):
            candidate = os.path.join(directory, name)
            if os.path.isfile(candidate):
                return candidate
        parent = os.path.dirname(directory)
        if parent == directory:
            return None
        directory = parent


def ensure_global_defaults(path, explicit):
    """Make sure the global config contains locale and installer_version."""
    try:
        existing = {}
        text = ""
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read()
            try:
                existing = _yaml().safe_load(text) or {}
            except Exception:
                existing = {}
            if not isinstance(existing, dict):
                existing = {}
        missing = [(k, v) for k, v in CONFIG_DEFAULTS if k not in existing]
        if not missing:
            return
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        appended = text
        if appended and not appended.endswith("\n"):
            appended += "\n"
        appended += "".join(f"{k}: {v}\n" for k, v in missing)
        expected = dict(existing)
        expected.update(dict(missing))
        try:
            ok = _yaml().safe_load(appended) == expected
        except Exception:
            ok = False
        if ok:
            text = appended
        else:
            try:
                parsed = _yaml().safe_load(text) if text else {}
            except Exception:
                return  # leave unparsable files untouched; loading reports it
            if parsed is not None and not isinstance(parsed, dict):
                return
            text = _yaml().safe_dump(expected, default_flow_style=False,
                                     sort_keys=False, allow_unicode=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
    except OSError as e:
        if explicit:
            raise CLIError(f"Error: Config file '{path}' is not writable: "
                           f"{e.strerror or e}.")


def load_configuration():
    """Return (merged file config, aliases dict)."""
    gpath, explicit = global_config_path()
    ensure_global_defaults(gpath, explicit)
    config = {}
    if os.path.isfile(gpath):
        config, _ = load_config_file(gpath)
    ppath = find_project_config(os.getcwd())
    if ppath:
        pdata, merge = load_config_file(ppath)
        config = merge_values(config, pdata, merge)

    aliases = {k: v for k, v in config.items() if isinstance(k, str) and k.startswith("@")}
    runtime = os.environ.get("APPCTL_RUNTIME_ALIAS")
    if runtime:
        try:
            rdata = json.loads(runtime)
        except ValueError:
            raise CLIError("Error: APPCTL_RUNTIME_ALIAS must be a JSON-encoded object.")
        if not isinstance(rdata, dict):
            raise CLIError("Error: APPCTL_RUNTIME_ALIAS must be a JSON-encoded object.")
        rdata = {k: v for k, v in rdata.items() if isinstance(k, str) and k.startswith("@")}
        annotate_aliases(rdata, os.getcwd())
        aliases.update(rdata)
    aliases = {k: v for k, v in aliases.items() if ALIAS_RE.match(k)}
    if aliases and "@all" not in aliases:
        aliases["@all"] = None  # auto-registered broadcast

    file_config = {}
    for name, p in GLOBAL_PARAMS.items():
        if p.file and name in config:
            file_config[name] = config[name]
    return file_config, aliases


# ---------------------------------------------------------------------------
# Aliases
# ---------------------------------------------------------------------------

def expand_alias(name, aliases):
    """Return the ordered list of (alias_name, definition) targets."""
    if name == "@all":
        if not aliases:
            raise CLIError("Error: Cannot use '@all' when no aliases are registered.")
        if aliases.get("@all") is not None:
            name_def = aliases["@all"]
        else:
            members = sorted((k for k, v in aliases.items()
                              if k != "@all" and isinstance(v, dict)),
                             key=lambda k: (k.lower(), k))
            return [(k, aliases[k]) for k in members]
    elif name not in aliases:
        msg = f"Error: Alias '{name}' not found."
        s = closest_match(name[1:], [k[1:] for k in aliases])
        if s:
            msg += f"\nDid you mean '@{s}'?"
        raise CLIError(msg)
    else:
        name_def = aliases[name]
    if isinstance(name_def, list):
        members = []
        for m in name_def:
            if m not in members:
                members.append(m)
        invalid = [str(m) for m in members
                   if not isinstance(m, str) or m not in aliases
                   or not isinstance(aliases[m], dict)]
        if invalid:
            raise CLIError(f"Error: Group '{name}' contains one or more invalid aliases: "
                           f"{', '.join(invalid)}.")
        return [(m, aliases[m]) for m in members]
    if isinstance(name_def, dict):
        return [(name, name_def)]
    raise CLIError(f"Error: Alias '{name}' has an invalid definition.")


def parse_ssh(target):
    """Parse [ssh://][user@]host[:port][/path] → (user, host, port, path)."""
    target = str(target)
    if target.startswith("ssh://"):
        target = target[len("ssh://"):]
    user = None
    if "@" in target:
        user, target = target.split("@", 1)
    path = None
    if "/" in target:
        target, rest = target.split("/", 1)
        path = "/" + rest
    port = None
    if ":" in target:
        target, p = target.rsplit(":", 1)
        if p:
            port = p
    return user, target, port, path


def run_remote(definition, argv):
    user, host, port, ssh_path = parse_ssh(definition["ssh"])
    if definition.get("user"):
        user = str(definition["user"])
    path = definition.get("path") or ssh_path
    parts = []
    pre = os.environ.get("APPCTL_SSH_PRE_CMD")
    if pre:
        parts.append(pre + " &&")
    if path:
        parts.append(f"cd {shlex.quote(str(path))} &&")
    parts.append("appctl " + " ".join(shlex.quote(a) for a in argv))
    remote_cmd = " ".join(parts)
    cmd = ["ssh", "-T"]
    if port:
        cmd += ["-p", str(port)]
    cmd.append(f"{user}@{host}" if user else host)
    cmd.append(remote_cmd)
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        code = subprocess.call(cmd, stdin=subprocess.DEVNULL)
    except OSError:
        code = 255
    if code == 255:
        OUT.error("Cannot connect over SSH using provided configuration.")
    return code


def run_with_alias(name, argv, aliases, file_config):
    targets = expand_alias(name, aliases)
    code = 0
    for alias_name, definition in targets:
        if definition.get("ssh"):
            rc = run_remote(definition, argv)
        else:
            cwd = os.getcwd()
            path = definition.get("path")
            try:
                if path:
                    try:
                        os.chdir(path)
                    except OSError:
                        raise CLIError(f"Error: Cannot change to alias path '{path}'.")
                rc = run_command(argv, file_config)
            except CLIError as e:
                OUT.error(e.message, sensitive=e.sensitive)
                rc = e.code
            finally:
                os.chdir(cwd)
        if rc and not code:
            code = rc
    return code


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def rewrite(argv):
    positionals = [t for t in argv if not t.startswith("--")]
    if "--help" in argv:
        if positionals:
            return ["help"] + [t for t in argv if t != "--help"]
        return ["help"]
    if "--version" in argv and not positionals:
        return ["cli", "version"] + [t for t in argv if t != "--version"]
    return argv


def debug_log(message, group="bootstrap"):
    OUT.debug_msg(message, group)


# ---------------------------------------------------------------------------
# System requirements, first run, version checks and CLI management
# ---------------------------------------------------------------------------

MIN_PYTHON_VERSION = (3, 8, 0)
RUNTIME_CHECK_ATTEMPTS = 3
RUNTIME_CHECK_BACKOFF = 1.0           # seconds, doubled after each failure
EXEMPT_FAMILIES = ("cli", "config", "help")
RELEASES_URL = "https://api.github.com/repos/appctl/appctl/releases?per_page=100"
NIGHTLY_URL = "https://appctl.example.com/nightly/version.txt"
NIGHTLY_ARCHIVE_URL = "https://appctl.example.com/nightly/appctl-nightly.zip"
STABLE_ARCHIVE_URL = "https://appctl.example.com/stable/appctl-stable.zip"
LAST_UPDATE_CHECK_OPTION = "last_update_check"
UPDATE_CHECK_CACHE_OPTION = "update_check_result"
FALLBACK_RUNTIME_BIN = "python3"
MACOS_RUNTIME_HINT = "Install it with your system package manager: `brew install --cask docker`."
MACOS_SETUP_INSTRUCTIONS = (
    "Make sure the container runtime is configured to allow file sharing of your "
    "home directory and has at least 4 GB of memory available.")
UPDATE_UNAVAILABLE_MAC = ("Error: Self-update is not available. Please use your system "
                          "package manager to update.")
LOADED_ALIASES = {}


def is_macos():
    return sys.platform == "darwin"


def is_nightly(version=VERSION):
    return "nightly" in str(version) or "-alpha" in str(version)


def version_key(text):
    """Semantic version tuple (major, minor, patch, is_release) or None."""
    m = re.match(r"^\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(-[0-9A-Za-z.-]+)?", str(text))
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0),
            0 if m.group(4) else 1)


def runtime_bin():
    for name in ("APPCTL_RUNTIME_BIN", "APPCTL_RUNTIME_BIN_USED"):
        value = os.environ.get(name)
        if value:
            return value
    if sys.executable:
        return sys.executable
    import shutil
    return shutil.which(FALLBACK_RUNTIME_BIN) or FALLBACK_RUNTIME_BIN


def _quiet_run(command, timeout=30):
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None


def runtime_responsive():
    """True when responsive; None when inconclusive (check exited with -1)."""
    inconclusive = False
    for probe in (["ps"], ["info"], ["version"], ["--version"]):
        try:
            proc = run_process([CONTAINER_RUNTIME] + probe, timeout=30)
        except Exception:  # noqa: BLE001
            continue
        if proc.return_code == 0:
            return True
        if proc.return_code == -1:
            # Signal-handling anomaly (warned about by run_process): not a
            # verdict on the runtime itself.
            inconclusive = True
    return None if inconclusive else False


def check_system_requirements():
    import shutil
    if not shutil.which(CONTAINER_RUNTIME):
        msg = RUNTIME_MISSING
        if is_macos():
            msg += " " + MACOS_RUNTIME_HINT
        raise CLIError(msg)
    delay = RUNTIME_CHECK_BACKOFF
    for attempt in range(RUNTIME_CHECK_ATTEMPTS):
        if runtime_responsive() is not False:
            break
        if attempt + 1 < RUNTIME_CHECK_ATTEMPTS:
            OUT.log("warning", f"Container runtime not responding, retrying in {delay}s.")
            time.sleep(delay)
            delay *= 2
    else:
        msg = "Error: Container runtime is not running or not responding."
        if is_macos():
            msg += " " + MACOS_RUNTIME_HINT
        raise CLIError(msg)
    compose = shutil.which("docker-compose")
    if not compose:
        raise CLIError("Error: docker-compose is not installed. Please install "
                       "docker-compose to run AppCtl.")
    current = compose_binary_version(compose)
    if current is None:
        proc = _quiet_run([compose, "--version"])
        current = parse_semver(proc.stdout) if proc is not None and proc.returncode == 0 else None
    if current is not None and current < parse_semver(MIN_COMPOSE_VERSION):
        raise CLIError(f"Error: AppCtl requires docker-compose version {MIN_COMPOSE_VERSION} "
                       "or above. Please update docker-compose.")
    if tuple(sys.version_info[:3]) < MIN_PYTHON_VERSION:
        raise CLIError("Error: AppCtl requires Python "
                       f"{'.'.join(map(str, MIN_PYTHON_VERSION))} or above.")


def machine_readable(cmd, assoc):
    """Commands whose output must stay a clean, parseable payload."""
    if cmd.path.split(" ")[0] == "help" or cmd.path == "cli info":
        return True
    if cmd.path in ("cli version", "cli completions", "cli has-command", "cli cmd-dump",
                    "cli param-dump", "cli alias", "cli aliases"):
        return True
    if assoc.get("field") or assoc.get("services"):
        return True
    fmt = assoc.get("format")
    return isinstance(fmt, str) and fmt not in ("table", "list")


def startup_version_check(cmd, config, assoc):
    """First-run setup and binary/database version comparison."""
    db = StateDB.get()
    stored = db.get_option("version")
    family = cmd.path.split(" ")[0] if cmd.path else ""
    if stored is False or stored is None:
        run_upgrade(config)
        if machine_readable(cmd, assoc):
            OUT.log("success", "Success: AppCtl has been set up successfully.")
        else:
            OUT.success("AppCtl has been set up successfully.")
            if is_macos():
                OUT.info(MACOS_SETUP_INSTRUCTIONS)
        return
    if is_nightly():
        run_upgrade(config)
        return
    cur, old = version_key(VERSION), version_key(stored)
    if cur is None or old is None or cur == old:
        if stored != VERSION:
            run_upgrade(config)
        return
    if cur > old:
        run_upgrade(config)
        return
    if family == "cli":
        OUT.warning(f"The AppCtl binary ({VERSION}) is older than the database "
                    f"version ({stored}). Please update AppCtl.")
        return
    raise CLIError(f"Error: The AppCtl binary ({VERSION}) is older than the database "
                   f"version ({stored}). Please update AppCtl using 'appctl cli update'.")


def binary_writable():
    path = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    return bool(path) and os.access(path, os.W_OK)


def maybe_auto_check_update(cmd):
    if os.environ.get("APPCTL_DISABLE_AUTO_CHECK_UPDATE"):
        return
    if not (sys.stdin.isatty() and sys.stdout.isatty()) or not binary_writable():
        return
    if cmd.path.startswith("cli "):
        return
    try:
        days = int(os.environ.get("APPCTL_AUTO_CHECK_UPDATE_DAYS") or 1)
    except ValueError:
        days = 1
    today = datetime.datetime.now(datetime.timezone.utc).date()
    last = get_option(LAST_UPDATE_CHECK_OPTION)
    if last:
        try:
            last_day = datetime.date.fromisoformat(last[:10])
            if (today - last_day).days < days:
                return
        except ValueError:
            pass
    try:
        updates = find_updates(None)
    except CLIError:
        return
    set_option(LAST_UPDATE_CHECK_OPTION, today.isoformat())
    set_option(UPDATE_CHECK_CACHE_OPTION, json.dumps(updates))
    if updates and not is_macos():
        OUT.info(f"A new version of AppCtl is available: {updates[0]['version']}.")
        try:
            install_update(updates[0], yes=True)
        except CLIError as exc:
            OUT.warning(exc.message.replace("Error: ", "", 1))


# -- releases ---------------------------------------------------------------------

def _fetch(url, timeout=20):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "appctl"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except Exception as exc:  # noqa: BLE001
        raise CLIError(f"Error: Failed to get latest version ({exc}).")


def update_type(current, candidate):
    if candidate[0] > current[0]:
        return "major"
    if candidate[1] > current[1]:
        return "minor"
    return "patch"


UPDATE_SOURCE_REACHABLE = [True]


def find_updates(kind):
    UPDATE_SOURCE_REACHABLE[0] = True
    current = version_key(VERSION)
    if is_nightly():
        url = os.environ.get("APPCTL_NIGHTLY_URL") or NIGHTLY_URL
        try:
            text = _fetch(url).decode("utf-8", "replace").strip()
        except CLIError:
            UPDATE_SOURCE_REACHABLE[0] = False
            return []
        if text and text != VERSION:
            return [{"version": text, "update_type": "nightly",
                     "package_url": NIGHTLY_ARCHIVE_URL}]
        return []
    url = os.environ.get("APPCTL_RELEASES_URL") or RELEASES_URL
    try:
        releases = json.loads(_fetch(url).decode("utf-8", "replace"))
    except CLIError:
        # No reachable releases source (e.g. 404): nothing newer is published.
        UPDATE_SOURCE_REACHABLE[0] = False
        return []
    except ValueError:
        raise CLIError("Error: Failed to parse the releases information.")
    found = {}
    for rel in releases if isinstance(releases, list) else []:
        tag = str(rel.get("tag_name", "")).lstrip("v")
        key = version_key(tag)
        if key is None or key[3] == 0 or key <= current:
            continue
        utype = update_type(current, key)
        if kind and utype != kind:
            continue
        pkg = ""
        for asset in rel.get("assets") or []:
            name = str(asset.get("name", ""))
            if name.endswith(".zip") or name.endswith(".tar.gz"):
                pkg = asset.get("browser_download_url", "")
                break
        if utype not in found or key > found[utype][0]:
            found[utype] = (key, {"version": tag, "update_type": utype, "package_url": pkg})
    order = {"major": 0, "minor": 1, "patch": 2}
    return [v[1] for k, v in sorted(found.items(), key=lambda kv: order[kv[0]])]


def last_filter():
    kind = None
    for tok in sys.argv[1:]:
        if tok in ("--patch", "--minor", "--major"):
            kind = tok[2:]
    return kind


def h_cli_check_update(ctx, args, assoc):
    kind = last_filter()
    if kind is None:
        for k in ("patch", "minor", "major"):
            if assoc.get(k):
                kind = k
    updates = find_updates(kind)
    fmt = assoc.get("format") or "table"
    if not updates and fmt == "table":
        if kind:
            ctx.success(f"AppCtl is at the latest {kind} release.")
        else:
            ctx.success("AppCtl is at the latest version.")
        return 0
    a = dict(assoc)
    a["format"] = fmt
    Formatter(a, ["version", "update_type", "package_url"]).display(updates)
    return 0


def validate_update(path):
    """A usable update reports a version through `cli version`; returns it (or None)."""
    proc = _quiet_run([runtime_bin(), path, "cli", "version"], timeout=60)
    if proc is None or proc.returncode != 0:
        return None
    m = SEMVER_RE.search(proc.stdout or "")
    if not m or version_key(m.group(0)) is None:
        return None
    return m.group(0)


SEMVER_RE = re.compile(r"\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z.-]+)?")


def install_update(update, yes=False):
    import shutil
    import tempfile
    url = update.get("package_url")
    if not url:
        raise CLIError("Error: No downloadable package found for this release.")
    target = os.path.abspath(sys.argv[0])
    tmpdir = tempfile.mkdtemp(prefix="appctl-update-")
    try:
        archive = os.path.join(tmpdir, "update.zip" if url.endswith(".zip") else "update.tar.gz")
        with open(archive, "wb") as fh:
            fh.write(_fetch(url, timeout=120))
        extracted = os.path.join(tmpdir, "extracted")
        os.makedirs(extracted)
        try:
            extract_archive(archive, extracted)
        except CLIError:
            raise CLIError("Error: The downloaded update is invalid. Keeping the current version.")
        candidate = None
        for dirpath, _dirs, files in os.walk(extracted):
            if "appctl.py" in files:
                candidate = os.path.join(dirpath, "appctl.py")
                break
        new_version = validate_update(candidate) if candidate is not None else None
        if new_version is None:
            raise CLIError("Error: The downloaded update is invalid. Keeping the current version.")
        backup = target + ".appctl-backup"
        shutil.copy2(target, backup)
        try:
            shutil.copy2(candidate, target)
        except OSError as exc:
            shutil.copy2(backup, target)
            raise CLIError(f"Error: Unable to replace the binary: {exc.strerror}.")
        finally:
            if os.path.exists(backup):
                os.remove(backup)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    shown = update["version"]
    if shown in ("stable", "nightly") and new_version:
        shown = new_version
    OUT.success(f"Updated AppCtl to {shown}.")


def h_cli_update(ctx, args, assoc):
    if assoc.get("archive") is not None:
        return h_cli_extract(ctx, args, assoc)
    if is_macos():
        raise CLIError(UPDATE_UNAVAILABLE_MAC)
    if assoc.get("nightly"):
        update = {"version": "nightly", "update_type": "nightly",
                  "package_url": os.environ.get("APPCTL_NIGHTLY_ARCHIVE_URL")
                  or NIGHTLY_ARCHIVE_URL}
    elif assoc.get("stable"):
        update = {"version": "stable", "update_type": "stable",
                  "package_url": os.environ.get("APPCTL_STABLE_ARCHIVE_URL")
                  or STABLE_ARCHIVE_URL}
    else:
        updates = find_updates(None)
        if updates:
            update = updates[0]
        elif not UPDATE_SOURCE_REACHABLE[0]:
            # Newer versions could not be determined: offer the latest release.
            kind = "nightly" if is_nightly() else "stable"
            env_name = "APPCTL_NIGHTLY_ARCHIVE_URL" if kind == "nightly" else "APPCTL_STABLE_ARCHIVE_URL"
            update = {"version": kind, "update_type": kind,
                      "package_url": os.environ.get(env_name)
                      or (NIGHTLY_ARCHIVE_URL if kind == "nightly" else STABLE_ARCHIVE_URL)}
        else:
            ctx.success("AppCtl is at the latest version.")
            return 0
    if update["version"] in ("stable", "nightly"):
        question = (f"You have version {VERSION}. Would you like to update to the latest "
                    f"{update['version']} release?")
    else:
        question = f"You are about to install AppCtl {update['version']}. Do you want to continue?"
    if not confirm(question, assoc):
        return 0
    install_update(update, yes=True)
    return 0


# -- param-dump / cmd-dump / has-command ---------------------------------------------

def php_export(value, indent=0):
    pad = "  " * indent
    if isinstance(value, dict):
        lines = ["array ("]
        for k, v in value.items():
            lines.append(f"{pad}  {php_export(k)} => {php_export(v, indent + 1).lstrip()},")
        lines.append(f"{pad})")
        return "\n".join(lines)
    if isinstance(value, list):
        return php_export({i: v for i, v in enumerate(value)}, indent)
    if value is None:
        return "NULL"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return repr(value)
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


def h_cli_param_dump(ctx, args, assoc):
    fmt = assoc.get("format") or "json"
    if fmt not in ("json", "var_export"):
        raise CLIError(f"Error: Invalid format: {fmt}.")
    data = {}
    for name in sorted(GLOBAL_PARAMS):
        p = GLOBAL_PARAMS[name]
        entry = {"runtime": p.runtime, "file": p.file, "default": p.default,
                 "deprecated": p.deprecated, "hidden": p.hidden}
        if assoc.get("with-values"):
            entry["value"] = ctx.config.get(name, p.default)
        data[name] = entry
    if fmt == "json":
        ctx.out(json.dumps(data, indent=4, default=str))
    else:
        import pprint
        ctx.out(pprint.pformat(data, indent=1, width=100, sort_dicts=False))


def cmd_to_dict(cmd):
    entry = {"name": cmd.name if cmd.name is not None and cmd.path else "appctl",
             "description": cmd.shortdesc or "",
             "longdesc": cmd.longdesc or ""}
    subs = sorted(cmd.subcommands.values(), key=lambda c: c.name)
    if not subs:
        entry["synopsis"] = cmd.synopsis or ""
    entry["subcommands"] = [cmd_to_dict(s) for s in subs]
    return entry


def h_cli_cmd_dump(ctx, args, assoc):
    ctx.out(json.dumps(cmd_to_dict(ctx.root), indent=4, sort_keys=True))


def h_cli_has_command(ctx, args, assoc):
    words = " ".join(args).split()
    node = ctx.root
    for w in words:
        sub = node.find_sub(w)
        if sub is None:
            return 1
        node = sub
    return 0 if words else 1


# -- self-uninstall ---------------------------------------------------------------

def running_from_archive():
    path = os.path.abspath(sys.argv[0]) if sys.argv else ""
    lower = path.lower()
    return lower.endswith(".pyz") or lower.endswith(".zip") or ".pyz" + os.sep in lower


def _remove_labeled(list_args, rm_args):
    proc = _quiet_run([CONTAINER_RUNTIME] + list_args + ["--filter", f"label={TOOL_LABEL}"],
                      timeout=120)
    ids = proc.stdout.split() if proc is not None and proc.returncode == 0 else []
    if ids:
        _quiet_run([CONTAINER_RUNTIME] + rm_args + ids, timeout=300)


def h_cli_self_uninstall(ctx, args, assoc):
    import shutil
    check_system_requirements()
    if not confirm("Are you sure you want to remove AppCtl and all its data?", assoc):
        return 0
    _remove_labeled(["ps", "-a", "-q"], ["rm", "-f"])
    _remove_labeled(["network", "ls", "-q"], ["network", "rm"])
    _remove_labeled(["volume", "ls", "-q"], ["volume", "rm", "-f"])
    _remove_labeled(["images", "-q"], ["rmi", "-f"])
    projects = ctx.config.get("projects_path")
    if isinstance(projects, str) and projects:
        try:
            sites = load_sites()
        except CLIError:
            sites = []
        for site in sites:
            name = site.get("name") if isinstance(site, dict) else None
            if name:
                shutil.rmtree(os.path.join(os.path.expanduser(projects), str(name)),
                              ignore_errors=True)
    shutil.rmtree(root_dir(), ignore_errors=True)
    if running_from_archive():
        try:
            os.remove(os.path.abspath(sys.argv[0]))
        except OSError:
            pass
    ctx.success("AppCtl has been uninstalled.")


# -- aliases ------------------------------------------------------------------------

def h_cli_alias(ctx, args, assoc):
    fmt = assoc.get("format") or "yaml"
    data = {k: v for k, v in LOADED_ALIASES.items() if k != "@all" or v is not None}
    if fmt == "json":
        ctx.out(json.dumps(data, indent=4))
    elif fmt == "yaml":
        y = _yaml()
        ctx.out(y.safe_dump(data, default_flow_style=False, sort_keys=False).rstrip("\n")
                if data else "{}")
    else:
        raise CLIError(f"Error: Invalid format: {fmt}.")


# -- completions --------------------------------------------------------------------

def h_cli_completions(ctx, args, assoc):
    """Print completion candidates for a partial command line."""
    line = assoc.get("line", "") or ""
    shell = assoc.get("shell") or "bash"
    if shell not in ("bash", "zsh"):
        raise CLIError(f"Error: Invalid shell: {shell}. Supported shells: bash, zsh.")
    point = assoc.get("point")
    try:
        point = int(point) if point not in (None, "", True) else len(line)
    except (TypeError, ValueError):
        raise CLIError("Error: --point must be an integer.")
    line = line[:max(0, point)]
    try:
        words = shlex.split(line)
    except ValueError:
        words = line.split()
    if words and os.path.basename(words[0]) in ("appctl", "appctl.py"):
        words = words[1:]
    partial = "" if (not line or line.endswith(" ")) else (words.pop() if words else "")
    node = ctx.root
    used = set()
    for w in words:
        if w.startswith("--"):
            used.add(w[2:].split("=", 1)[0])
            continue
        if w.startswith("@") and node is ctx.root:
            continue
        sub = node.find_sub(w)
        if sub is None:
            break
        node = sub
    candidates = []  # (text, description)
    if node.subcommands:
        candidates = [(c.name, c.shortdesc) for c in node.sorted_subs()]
        if node is ctx.root:
            candidates += [(a, "Alias") for a in LOADED_ALIASES]
    elif node.handler is not None:
        for p in node.params:
            if p.kind in ("assoc", "flag") and p.name not in used:
                candidates.append((f"--{p.name}" + ("=" if p.kind == "assoc" else ""),
                                   p.name))
        if any(p.kind == "positional" for p in node.params):
            candidates.append(("<file>", "File"))
    out = sorted({c for c in candidates if c[0].startswith(partial)}, key=lambda c: c[0])
    for text, desc in out:
        if shell == "zsh":
            desc = (desc or "").replace(":", "\\:")
            ctx.out(f"{text.replace(':', chr(92) + ':')}:{desc}" if desc else text)
        else:
            ctx.out(text)


# Commands that never touch persistent state.


def bootstrap(cmd, config, assoc, argv):
    """Persistent-store setup, version checks and system requirement checks."""
    if is_completion(argv):
        return
    if cmd is None:
        # Unknown command: initialize the store, then let the error surface.
        StateDB.get()
        maybe_upgrade(config)
        return
    family = cmd.path.split(" ")[0] if cmd.path else ""
    startup_version_check(cmd, config, assoc)
    if family not in EXEMPT_FAMILIES and cmd.handler is not None:
        check_system_requirements()
    try:
        maybe_auto_check_update(cmd)
    except Exception as exc:  # noqa: BLE001
        OUT.log("warning", f"Automatic update check failed: {exc}")


def run_command(argv, file_config):
    """Run a single command (no alias handling). Raises CLIError."""
    root = build_tree()
    strict = bool(os.environ.get("APPCTL_STRICT_ARGS_MODE"))
    try:
        argv = rewrite(argv)
        config, rest = extract_globals(argv, strict, file_config)
        OUT.configure(config)
        positionals = []
        assoc_tokens = []
        end_of_opts = False
        for t in rest:
            if end_of_opts:
                positionals.append(t)
            elif t == "--":
                end_of_opts = True
            elif t.startswith("--") and len(t) > 2:
                assoc_tokens.append(t)
            else:
                positionals.append(t)
        if config.get("debug"):
            debug_log(f"Running appctl with arguments: {' '.join(argv) or '(none)'}")
            for name in sorted(file_config or {}):
                debug_log(f"Config: {name} = {file_config[name]!r}")
        if not positionals and not assoc_tokens:
            bootstrap(root.find_sub("help"), config, {}, argv)
            sys.stdout.write(render_help(root) + "\n")
            return 0
        try:
            cmd, remaining = resolve(root, positionals)
        except CLIError:
            bootstrap(None, config, {}, argv)
            raise
        if config.get("debug") and cmd is not root:
            debug_log(f"Resolved command: {cmd.path}")
        if cmd is root:
            bootstrap(root.find_sub("help"), config, {}, argv)
            sys.stdout.write(render_help(root) + "\n")
            return 0
        check_disabled(cmd, config)
        if cmd.handler is None:
            bootstrap(cmd, config, {}, argv)
            sys.stdout.write(render_help(cmd) + "\n")
            return 0
        args, assoc = validate_args(cmd, remaining, assoc_tokens)
        bootstrap(cmd, config, assoc, argv)
        ctx = Context(root, config)
        result = cmd.handler(ctx, args, assoc)
        return int(result or 0)
    except UsageError as e:
        sys.stdout.write(e.usage + "\n")
        return 1


def check_disabled(cmd, config):
    disabled = config.get("disabled_commands") or []
    if isinstance(disabled, str):
        disabled = [disabled]
    path = cmd.path
    for entry in disabled:
        entry = " ".join(str(entry).split())
        if entry and (path == entry or path.startswith(entry + " ")):
            raise CLIError(f"Error: The '{path}' command has been disabled.")


def is_completion(argv):
    words = [t for t in argv if not t.startswith("-")]
    if words and words[0].startswith("@"):
        words = words[1:]
    return words[:2] == ["cli", "completions"]


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    strict = bool(os.environ.get("APPCTL_STRICT_ARGS_MODE"))
    early_argv = argv[1:] if argv and argv[0].startswith("@") else argv
    # Early output settings (before configuration files are read).
    OUT.configure(extract_globals(early_argv, strict, None, warn=False)[0])
    OUT.log_enabled = not is_completion(argv)
    OUT.start_log()
    try:
        file_config, aliases = load_configuration()
        LOADED_ALIASES.clear()
        LOADED_ALIASES.update(aliases)
        OUT.configure(extract_globals(early_argv, strict, file_config, warn=False)[0])
        if argv and argv[0].startswith("@"):
            return run_with_alias(argv[0], argv[1:], aliases, file_config)
        return run_command(argv, file_config)
    except CLIError as e:
        OUT.error(e.message, sensitive=e.sensitive)
        return e.code
    finally:
        sys.stdout.flush()


if __name__ == "__main__":
    sys.exit(main())
