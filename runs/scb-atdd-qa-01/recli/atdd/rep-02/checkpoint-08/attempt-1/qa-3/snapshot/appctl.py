#!/usr/bin/env python3
"""appctl - hierarchical command-line dispatcher."""
import datetime
import json
import os
import re
import sys
import time

VERSION = "1.0.0"


# --------------------------------------------------------------------------
# Synopsis parsing
# --------------------------------------------------------------------------

class SynopsisError(Exception):
    pass


def parse_synopsis(synopsis):
    """Parse a synopsis string into a list of token specs."""
    specs = []
    for raw in synopsis.split():
        tok = raw
        optional = False
        if tok.startswith("[") and tok.endswith("]"):
            optional = True
            tok = tok[1:-1]
        repeating = False
        if tok.endswith("..."):
            repeating = True
            tok = tok[:-3]
        spec = {"raw": raw, "optional": optional, "repeating": repeating}
        m = re.fullmatch(r"<([A-Za-z0-9_-]+)>", tok)
        if m:
            spec.update(type="positional", name=m.group(1))
            specs.append(spec)
            continue
        if tok == "--<field>=<value>":
            spec.update(type="generic", name="field")
            specs.append(spec)
            continue
        m = re.fullmatch(r"--([A-Za-z0-9_-]+)=<([A-Za-z0-9_-]+)>", tok)
        if m:
            spec.update(type="assoc", name=m.group(1), value=m.group(2))
            specs.append(spec)
            continue
        m = re.fullmatch(r"--\[no-\]([A-Za-z0-9_-]+)", tok)
        if m:
            spec.update(type="flag", name=m.group(1), negatable=True)
            specs.append(spec)
            continue
        m = re.fullmatch(r"--([A-Za-z0-9_-]+)", tok)
        if m:
            spec.update(type="flag", name=m.group(1), negatable=False)
            specs.append(spec)
            continue
        raise SynopsisError("Invalid synopsis token: %s" % raw)
    return specs


# --------------------------------------------------------------------------
# Command tree
# --------------------------------------------------------------------------

class Command:
    def __init__(self, name, shortdesc="", synopsis="", handler=None,
                 alias=None, defaults=None, longdesc=""):
        self.name = name
        self.shortdesc = shortdesc
        self.synopsis = synopsis
        self.handler = handler
        self.alias = alias
        self.defaults = defaults or {}
        self.longdesc = longdesc
        self.parent = None
        self.children = {}
        self.specs = parse_synopsis(synopsis) if synopsis else []

    @property
    def path(self):
        parts = []
        node = self
        while node is not None and node.parent is not None:
            parts.append(node.name)
            node = node.parent
        return " ".join(reversed(parts))

    def add(self, cmd):
        cmd.parent = self
        self.children[cmd.name] = cmd
        return cmd

    def sorted_children(self):
        return sorted(self.children.values(), key=lambda c: (c.name.lower(), c.name))

    def find_child(self, name):
        if name in self.children:
            return self.children[name]
        for child in self.sorted_children():
            if child.alias and child.alias == name:
                return child
        return None

    def usage_line(self):
        s = "appctl %s" % self.path
        if self.synopsis:
            s += " " + self.synopsis
        return s


ROOT = Command("appctl", "Manage applications from the command line.")

# Global runtime configuration parameters.
GLOBAL_FLAGS = {"color", "debug", "quiet", "skip-tty"}
GLOBAL_NEGATABLE = {"color", "skip-tty"}
GLOBAL_ASSOC = {"path", "user", "custom-compose"}
GLOBAL_VALUED = {"color", "debug", "skip-tty"}

# Curated synonym suggestions: input -> suggested command name.
SYNONYMS = {
    "add": "create",
    "new": "create",
    "make": "create",
    "remove": "delete",
    "rm": "delete",
    "del": "delete",
    "show": "list",
    "sites": "site",
    "ver": "version",
}


def register(path, shortdesc="", synopsis="", handler=None, alias=None,
             defaults=None, longdesc=""):
    parts = path.split()
    node = ROOT
    for part in parts[:-1]:
        if part not in node.children:
            node.add(Command(part))
        node = node.children[part]
    name = parts[-1]
    existing = node.children.get(name)
    cmd = Command(name, shortdesc, synopsis, handler, alias, defaults, longdesc)
    if existing is not None:
        cmd.children = existing.children
        for c in cmd.children.values():
            c.parent = cmd
    node.add(cmd)
    return cmd


# --------------------------------------------------------------------------
# Output helpers
# --------------------------------------------------------------------------

START_TIME = time.monotonic()

COLORS = {
    "Error": "\x1b[31;1m",
    "Warning": "\x1b[33;1m",
    "Success": "\x1b[32;1m",
    "Debug": "\x1b[34;1m",
}
RESET = "\x1b[0m"
ERROR_BOX = "\x1b[41;37;1m"


class OutputState:
    color = None        # None = not resolved yet (auto)
    quiet = False
    debug = False       # False, True (all groups) or group name
    log_enabled = True
    log_started = False


STATE = OutputState()


def color_enabled():
    if STATE.color is None:
        return auto_color()
    return STATE.color


def auto_color():
    try:
        tty = sys.stdout.isatty()
    except (AttributeError, ValueError):
        tty = False
    return tty and os.name != "nt" and not sys.platform.startswith("win")


def resolve_color(value):
    if isinstance(value, bool):
        return value
    v = str(value).strip().lower() if value is not None else "auto"
    if v in ("1", "true", "yes", "on", "always", "force"):
        return True
    if v in ("0", "false", "no", "off", "never", "none"):
        return False
    return auto_color()


def colorize_prefix(prefix):
    """prefix is e.g. 'Error:' or 'Debug (group):'."""
    if not color_enabled():
        return prefix
    word = prefix.split()[0].rstrip(":")
    code = COLORS.get(word)
    if not code:
        return prefix
    return code + prefix + RESET


def utc_timestamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def log_path():
    return os.path.join(root_dir(), "logs", "appctl.log")


def _log_write(text):
    if not STATE.log_enabled:
        return
    try:
        path = log_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as fh:
            fh.write(text)
    except OSError:
        pass


def log_start(args):
    """Write the per-invocation delimiter line."""
    if STATE.log_started:
        return
    STATE.log_started = True
    _log_write("%s %s appctl %s\n" % ("-" * 40, utc_timestamp(),
                                      " ".join(redact_args(args))))


SENSITIVE_WORDS = ("password", "passwd", "pass", "pwd", "secret", "token",
                   "key", "apikey", "credential", "credentials", "auth")


def _is_sensitive_key(key):
    parts = re.split(r"[-_]", key.lower())
    return any(p in SENSITIVE_WORDS for p in parts) or "password" in key.lower()


def redact_args(args):
    """Mask values of sensitive --key=value arguments before persisting."""
    result = []
    for a in args:
        if a.startswith("--") and "=" in a:
            k = a[2:].split("=", 1)[0]
            if _is_sensitive_key(k):
                result.append("--%s=[REDACTED]" % k)
                continue
        result.append(a)
    return result


def log_entry(level, msg):
    ts = utc_timestamp()
    lines = str(msg).splitlines() or [""]
    text = "[%s] %s: %s\n" % (ts, level, lines[0])
    for line in lines[1:]:
        text += "[%s] %s: %s\n" % (ts, level, line)
    _log_write(text)


def out(msg=""):
    sys.stdout.write(msg + "\n")


def err(msg):
    sys.stderr.write(msg + "\n")


def error(msg, sensitive=False):
    """Print an error message to STDERR (without exiting)."""
    msg = str(msg)
    lines = msg.splitlines() or [""]
    prefix = colorize_prefix("Error:")
    if len(lines) > 1 and color_enabled():
        body = ["Error: " + lines[0]] + lines[1:]
        width = max(len(l) for l in body) + 2
        sys.stderr.write(ERROR_BOX + " " * width + RESET + "\n")
        for l in body:
            sys.stderr.write(ERROR_BOX + " " + l.ljust(width - 1) + RESET + "\n")
        sys.stderr.write(ERROR_BOX + " " * width + RESET + "\n")
    else:
        sys.stderr.write(prefix + " " + msg + "\n")
    if sensitive:
        log_entry("Error", "[sensitive error message redacted]")
    else:
        log_entry("Error", msg)


def error_exit(msg, code=1, sensitive=False):
    sys.stdout.flush()
    error(msg, sensitive=sensitive)
    sys.exit(code)


def warning(msg):
    if STATE.quiet:
        log_entry("Warning", msg)
        return
    sys.stderr.write(colorize_prefix("Warning:") + " " + str(msg) + "\n")
    log_entry("Warning", msg)


def success(msg):
    if STATE.quiet:
        return
    out(colorize_prefix("Success:") + " " + str(msg))


def info(msg, sensitive=False):
    if STATE.quiet:
        return
    out(str(msg))
    log_entry("Info", "[sensitive output redacted]" if sensitive else msg)


def debug(msg, group=None):
    active = STATE.debug
    if not active:
        return
    if active is not True and group != active:
        return
    elapsed = "(%.3fs)" % (time.monotonic() - START_TIME)
    if active is True:
        label = "Debug:"
    else:
        label = "Debug (%s):" % active
    for line in str(msg).split("\n"):
        sys.stderr.write("%s %s %s\n" % (colorize_prefix(label), line, elapsed))
        log_entry(label[:-1], "%s %s" % (line, elapsed))


def prompt(question):
    sys.stdout.write(question)
    sys.stdout.flush()
    try:
        line = sys.stdin.readline() if sys.stdin is not None else ""
    except (OSError, ValueError):
        line = ""
    return line.strip().lower()


def confirm(question, assoc=None):
    if assoc and assoc.get("yes"):
        return True
    answer = prompt(question + " [y/n] ")
    if answer != "y":
        sys.stdout.write("\n")
        sys.stdout.flush()
        warning("Operation cancelled.")
        return False
    return True


def levenshtein(a, b):
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def suggest(word, candidates, threshold=2):
    best = None
    best_d = None
    for cand in sorted(set(candidates)):
        d = levenshtein(word.lower(), cand.lower())
        if d <= threshold and (best_d is None or d < best_d):
            best, best_d = cand, d
    return best


def command_suggestion(word, node):
    names = list(node.children.keys())
    syn = SYNONYMS.get(word.lower())
    if syn and syn != word and syn in node.children:
        return syn
    aliases = [c.alias for c in node.children.values() if c.alias]
    s = suggest(word, names + aliases)
    return s


def format_columns(rows, indent="  "):
    if not rows:
        return []
    width = max(len(n) for n, _ in rows)
    return ["%s%s  %s" % (indent, n.ljust(width), d) for n, d in rows]


# --------------------------------------------------------------------------
# Help
# --------------------------------------------------------------------------

def print_root_help():
    out("NAME")
    out()
    out("  appctl")
    out()
    out("DESCRIPTION")
    out()
    out("  " + ROOT.shortdesc)
    out()
    out("SYNOPSIS")
    out()
    out("  appctl <command>")
    out()
    out("SUBCOMMANDS")
    out()
    for line in format_columns([(c.name, c.shortdesc) for c in ROOT.sorted_children()]):
        out(line)
    out()
    out("GLOBAL PARAMETERS")
    out()
    for line in format_columns([
        ("--path=<path>", "Path to the application."),
        ("--user=<id>", "Set the user."),
        ("--[no-]color", "Whether to colorize the output."),
        ("--debug", "Show all errors and debug output."),
        ("--quiet", "Suppress informational messages."),
    ]):
        out(line)


def print_command_help(cmd):
    out("NAME")
    out()
    out("  appctl " + cmd.path)
    out()
    out("DESCRIPTION")
    out()
    out("  " + (cmd.shortdesc or ""))
    out()
    out("SYNOPSIS")
    out()
    if cmd.children and not cmd.handler:
        out("  appctl %s <command>" % cmd.path)
    else:
        out("  " + cmd.usage_line())
    if cmd.alias:
        out()
        out("ALIAS")
        out()
        out("  " + cmd.alias)
    if cmd.longdesc:
        out()
        for line in cmd.longdesc.splitlines():
            out("  " + line if line else "")
    if cmd.children:
        out()
        out("SUBCOMMANDS")
        out()
        for line in format_columns([(c.name, c.shortdesc) for c in cmd.sorted_children()]):
            out(line)


def print_parent_usage(cmd):
    lines = []
    for child in cmd.sorted_children():
        lines.append(child.usage_line())
    for i, line in enumerate(lines):
        prefix = "usage: " if i == 0 else "   or: "
        out(prefix + line)
    out()
    out("See 'appctl help %s <command>' for more information on a specific command."
        % cmd.path)


# --------------------------------------------------------------------------
# Argument handling
# --------------------------------------------------------------------------

def split_args(args):
    """Split raw argv tokens into positional args and assoc args (ordered)."""
    positional = []
    assoc = []
    end_of_opts = False
    for a in args:
        if not end_of_opts and a == "--":
            end_of_opts = True
            continue
        if not end_of_opts and a.startswith("--") and len(a) > 2:
            body = a[2:]
            if "=" in body:
                k, v = body.split("=", 1)
                assoc.append((k, v))
            else:
                assoc.append((body, True))
        else:
            positional.append(a)
    return positional, assoc


def extract_globals(args, strict):
    """Remove global runtime flags; return (remaining_args, globals)."""
    remaining = []
    globs = {}
    seen_positional = False
    for a in args:
        if not a.startswith("--") or a == "--":
            seen_positional = True
            remaining.append(a)
            continue
        if strict and seen_positional:
            remaining.append(a)
            continue
        body = a[2:]
        key, _, val = body.partition("=")
        if "=" not in body:
            if key in GLOBAL_FLAGS:
                globs[key] = True
                continue
            if key.startswith("no-") and key[3:] in GLOBAL_NEGATABLE:
                globs[key[3:]] = False
                continue
        elif key in GLOBAL_ASSOC or key in GLOBAL_VALUED:
            globs[key] = val
            continue
        remaining.append(a)
    return remaining, globs


def read_stdin_value(assoc_list):
    """Try to read a missing positional value from STDIN."""
    stdin = sys.stdin
    if stdin is None:
        return None
    try:
        if stdin.isatty():
            return None
        raw = stdin.read()
    except (OSError, ValueError):
        return None
    fmt = None
    for k, v in assoc_list:
        if k == "format":
            fmt = v
    if fmt == "json":
        if not raw.strip():
            return None
        try:
            value = json.loads(raw)
        except ValueError:
            error_exit("Invalid JSON: %s" % raw.rstrip("\r\n"))
        if isinstance(value, str):
            return value
        return json.dumps(value)
    value = raw.strip()
    return value or None


def validate(cmd, positional, assoc_list):
    specs = cmd.specs
    pos_specs = [s for s in specs if s["type"] == "positional"]
    required_pos = [s for s in pos_specs if not s["optional"]]
    repeating = any(s["repeating"] for s in pos_specs)

    if len(positional) < len(required_pos):
        value = read_stdin_value(assoc_list)
        if value is not None:
            positional = list(positional) + [value]
    if len(positional) < len(required_pos):
        out("usage: " + cmd.usage_line())
        sys.exit(1)

    if not repeating and len(positional) > len(pos_specs):
        extra = positional[len(pos_specs):]
        error_exit("Too many positional arguments: " + " ".join(extra))

    assoc_specs = {s["name"]: s for s in specs if s["type"] == "assoc"}
    flag_specs = {s["name"]: s for s in specs if s["type"] == "flag"}
    generic = any(s["type"] == "generic" for s in specs)
    known = sorted(set(assoc_specs) | set(flag_specs))

    errors = []
    assoc = {}
    for key, val in assoc_list:
        if key in assoc_specs:
            assoc[key] = val
            continue
        if key in flag_specs:
            assoc[key] = True if val is True else val
            continue
        if key.startswith("no-") and key[3:] in flag_specs and val is True:
            assoc[key[3:]] = False
            continue
        if generic:
            assoc[key] = val
            continue
        msg = "unknown --%s parameter" % key
        s = suggest(key, known)
        if s:
            msg += "\nDid you mean '--%s'?" % s
        errors.append(msg)

    for name, s in assoc_specs.items():
        if s["optional"]:
            continue
        v = assoc.get(name)
        if v is None or v is True or v == "":
            errors.append("missing --%s parameter" % name)

    if errors:
        err(colorize_prefix("Error:") + " Parameter errors:")
        log_entry("Error", "Parameter errors:\n" + "\n".join(errors))
        for e in errors:
            err(" " + e.replace("\n", "\n "))
        sys.exit(1)

    # Apply defaults.
    pos_values = {}
    for i, s in enumerate(pos_specs):
        if s["repeating"]:
            pos_values[s["name"]] = positional[i:]
        elif i < len(positional):
            pos_values[s["name"]] = positional[i]
        elif s["name"] in cmd.defaults:
            pos_values[s["name"]] = cmd.defaults[s["name"]]
    for name, default in cmd.defaults.items():
        if name in assoc_specs or name in flag_specs:
            assoc.setdefault(name, default)
    return positional, pos_values, assoc


# --------------------------------------------------------------------------
# Command handlers
# --------------------------------------------------------------------------

def resolve_path(tokens, report=True):
    """Resolve tokens to deepest command. Returns (cmd, remaining)."""
    node = ROOT
    i = 0
    while i < len(tokens):
        child = node.find_child(tokens[i])
        if child is None:
            if node.children and node is not ROOT and not node.handler:
                pass
            break
        node = child
        i += 1
    return node, tokens[i:]


def unknown_command(node, name):
    if node is ROOT:
        msg = ("'%s' is not a registered appctl command. "
               "See 'appctl help' for available commands." % name)
    else:
        msg = ("'%s' is not a registered subcommand of '%s'. "
               "See 'appctl help %s' for available subcommands."
               % (name, node.path, node.path))
    s = command_suggestion(name, node)
    if s:
        msg += "\nDid you mean '%s'?" % s
    error_exit(msg)


def cmd_help(ctx, positional, pos_values, assoc):
    if not positional:
        print_root_help()
        return 0
    node = ROOT
    for tok in positional:
        child = node.find_child(tok)
        if child is None:
            unknown_command(node, tok)
        node = child
    print_command_help(node)
    return 0


def cmd_cli_version(ctx, positional, pos_values, assoc):
    out("appctl " + VERSION)
    return 0


def cmd_cli_info(ctx, positional, pos_values, assoc):
    fmt = assoc.get("format", "list")
    pyver = sys.version.split()[0]
    if sys.executable:
        res = proc_run([sys.executable, "-c",
                        "import platform; print(platform.python_version())"])
        if res.return_code == 0 and res.stdout.strip():
            pyver = res.stdout.strip()
    info = [
        ("Python version", pyver),
        ("appctl version", VERSION),
        ("Strict args mode", "on" if os.environ.get("APPCTL_STRICT_ARGS_MODE") else "off"),
    ]
    if fmt == "json":
        import json
        out(json.dumps({k: v for k, v in info}))
    else:
        for line in format_columns(info, indent=""):
            out(line)
    return 0


def cmd_site_create(ctx, positional, pos_values, assoc):
    name = pos_values["site-name"]
    t = assoc.get("type")
    title = assoc.get("title") or name
    public = "public" if assoc.get("public") else "private"
    CURRENT_PARAMS.update(ctx.get("params") or {})
    require_runtime()
    compose_command()  # resolve compose files (and warn) up front
    network = project_prefix(name)
    if not network_exists(network):
        network_create(name)
    create_volumes(name, [dict(v) for v in SITE_VOLUMES])
    status = container_status(project_container(name))
    boot_container(project_container(name), project=name)
    if status is not None:
        # Existing container booted: bring the project services up too.
        compose_up(project=name)
    try:
        network_connect(network, GLOBAL_CONTAINER)
    except RuntimeOperationError as e:
        error_exit(str(e))
    if _DB is not None and _DB.conn is not None:
        _DB.add_site(name, t)
    success("Created %s site '%s' (%s, title: %s)." % (t, name, public, title))
    return 0


def cmd_site_delete(ctx, positional, pos_values, assoc):
    names = pos_values["site-name"]
    if isinstance(names, str):
        names = [names]
    if not confirm("Are you sure you want to delete %s?"
                   % ", ".join("'%s'" % n for n in names), assoc):
        return 1
    CURRENT_PARAMS.update(ctx.get("params") or {})
    require_runtime()
    for name in names:
        network = project_prefix(name)
        network_disconnect(network, GLOBAL_CONTAINER)
        compose_down(project=name)
        network_remove(network)
        if _DB is not None and _DB.conn is not None:
            _DB.remove_site(name)
        success("Deleted site '%s'." % name)
    return 0


def cmd_site_shell(ctx, positional, pos_values, assoc):
    name = pos_values["site-name"]
    CURRENT_PARAMS.update(ctx.get("params") or {})
    require_runtime()
    service = assoc.get("service")
    if not service or service is True:
        names = compose_services(compose_files())
        service = names[0] if names else "web"
    user = assoc.get("user")
    command = assoc.get("command")
    if command is True:
        command = None
    return compose_exec(service, command,
                        user=user if isinstance(user, str) else None,
                        project=name)


# --------------------------------------------------------------------------
# Result formatting
# --------------------------------------------------------------------------

FORMATS = ("table", "csv", "json", "yaml", "count", "ids")


def _cell(value):
    if isinstance(value, (list, dict)):
        return json.dumps(value)
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def resolve_field(name, fields, prefix=None):
    lname = name.strip().lower()
    for f in fields:
        if f.lower() == lname:
            return f
    if prefix:
        for f in fields:
            if f.lower() == (prefix + lname).lower():
                return f
    error_exit("Invalid field: %s." % name.strip())


def _ascii_table(headers, rows):
    widths = [len(h) for h in headers]
    for row in rows:
        for i, c in enumerate(row):
            widths[i] = max(widths[i], len(c))
    border = "+" + "+".join("-" * (w + 2) for w in widths) + "+"

    def line(cells):
        return "|" + "|".join(" %s " % c.ljust(w)
                              for c, w in zip(cells, widths)) + "|"
    lines = [border, line(headers), border]
    lines += [line(r) for r in rows]
    lines.append(border)
    return lines


def format_items(items, fields, assoc, id_field=None, prefix=None):
    """Render a list of dict items according to --format/--fields/--field."""
    fmt = assoc.get("format") or "table"
    if fmt is True or fmt not in FORMATS:
        error_exit("Invalid format: %s." % fmt)
    field = assoc.get("field")
    if field is not None and field is not True:
        name = resolve_field(field, fields, prefix)
        for item in items:
            v = item.get(name)
            if fmt == "json":
                out(json.dumps(v))
            else:
                out(_cell(v))
        return
    sel = assoc.get("fields")
    if sel is not None and sel is not True:
        names = [n for n in str(sel).split(",") if n.strip()]
        fields = [resolve_field(n, fields, prefix) for n in names]
    rows = [{f: item.get(f) for f in fields} for item in items]
    if fmt == "count":
        out(str(len(items)))
    elif fmt == "ids":
        key = id_field or fields[0]
        out(" ".join(_cell(item.get(key)) for item in items))
    elif fmt == "json":
        out(json.dumps(rows, indent=4))
    elif fmt == "yaml":
        sys.stdout.write(_yaml().safe_dump(rows, default_flow_style=False,
                                           sort_keys=False))
    elif fmt == "csv":
        import csv
        import io
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(fields)
        for r in rows:
            w.writerow([_cell(r[f]) for f in fields])
        sys.stdout.write(buf.getvalue())
    else:
        if len(rows) == 1:
            table = _ascii_table(["Field", "Value"],
                                 [[f, _cell(rows[0][f])] for f in fields])
        else:
            table = _ascii_table(list(fields),
                                 [[_cell(r[f]) for f in fields] for r in rows])
        for l in table:
            out(l)


ALIAS_FIELDS = ["alias", "ssh", "user", "path", "members"]


def _alias_item(name, value):
    item = {"alias": name, "ssh": "", "user": "", "path": "", "members": []}
    if isinstance(value, list):
        item["members"] = [str(m) for m in value]
    elif isinstance(value, dict):
        for k in ("ssh", "user", "path"):
            if value.get(k) is not None:
                item[k] = str(value[k])
    return item


def cmd_cli_alias_list(ctx, positional, pos_values, assoc):
    aliases = ctx["aliases"]
    names = sorted((n for n in aliases if n in ctx["explicit_aliases"]),
                   key=lambda s: (s.lower(), s))
    items = [_alias_item(n, aliases[n]) for n in names]
    format_items(items, ALIAS_FIELDS, assoc, id_field="alias")
    return 0


def cmd_cli_alias_get(ctx, positional, pos_values, assoc):
    name = pos_values["key"]
    aliases = ctx["aliases"]
    if name not in aliases:
        error_exit("Alias '%s' not found." % name)
    value = aliases[name]
    fmt = assoc.get("format") or "yaml"
    if fmt == "json":
        out(json.dumps(value, indent=4))
    elif fmt == "yaml":
        sys.stdout.write(_yaml().safe_dump(value, default_flow_style=False,
                                           sort_keys=False))
    else:
        error_exit("Invalid format: %s." % fmt)
    return 0


SITE_FIELDS = ["name", "type", "status", "public", "tags", "meta"]

SITES = [
    {"name": "example.test", "type": "wordpress", "status": "running",
     "public": True, "tags": ["prod", "blue"],
     "meta": {"owner": "ops"}},
    {"name": "shop.test", "type": "php", "status": "stopped",
     "public": False, "tags": {"env": "staging", "team": "commerce"},
     "meta": {"php": "8.1", "db": {"engine": "mysql", "version": "8.0"}}},
    {"name": "static.test", "type": "html", "status": "running",
     "public": True, "tags": [],
     "meta": ["cdn", "gzip"]},
]

SITE_LIST_RESERVED = ("format", "field", "fields")


def _python_command():
    """External Python interpreter: resolved through PATH like any external
    command, falling back to the running interpreter."""
    import shutil
    for name in ("python", "python3"):
        found = shutil.which(name)
        if found:
            return found
    return sys.executable or "python3"


RUNTIME_PROBE = {}


def probe_runtime():
    """Detect the external runtime through the detailed process execution
    path (command, output, return code and run time are logged at debug
    level; an exit code of -1 triggers the signal handling warning)."""
    if "version" in RUNTIME_PROBE:
        return RUNTIME_PROBE["version"]
    result = proc_run([_python_command(), "-c",
                       "import platform; print(platform.python_version())"])
    version = None
    if result.return_code == 0 and result.stdout.strip():
        version = result.stdout.strip()
    RUNTIME_PROBE["version"] = version
    return version


def load_sites():
    """Fetch the site records through an external data-provider process."""
    script = ("import sys; sys.stdout.write(sys.argv[1]); "
              "sys.stdout.flush()")
    result = proc_run([_python_command(), "-c", script, json.dumps(SITES)])
    try:
        data = json.loads(result.stdout)
        if isinstance(data, list):
            return data
    except ValueError:
        pass
    return [dict(s) for s in SITES]


def cmd_site_list(ctx, positional, pos_values, assoc):
    require_runtime()
    fmt = assoc.get("format") or "table"
    filters = {k: v for k, v in assoc.items() if k not in SITE_LIST_RESERVED}
    selecting = any(assoc.get(k) not in (None, True)
                    for k in ("field", "fields"))
    if fmt == "table" and not selecting:
        # Human-readable header describing the request, then the table.
        out("Format: %s" % fmt)
        for k in sorted(filters):
            out("Filter: %s=%s" % (k, filters[k]))
    items = []
    for site in load_sites():
        keep = True
        for k, v in filters.items():
            f = next((f for f in SITE_FIELDS if f.lower() == k.lower()), None)
            if f is not None and _cell(site[f]) != _cell(v):
                keep = False
        if keep:
            items.append(dict(site))
    format_items(items, SITE_FIELDS, assoc, id_field="name")
    return 0


# --------------------------------------------------------------------------
# External process execution
# --------------------------------------------------------------------------

OBFUSCATED = "******"
SIGNAL_WARNING = ("Spawned process returned exit code -1, which could be "
                  "caused by the signal handling configuration (e.g. SIGCHLD "
                  "being ignored by the parent process).")


class ProcessRun:
    """Structured result of an external command."""

    def __init__(self, command, stdout, stderr, return_code, run_time,
                 cwd=None, env=None):
        self.command = command
        self.stdout = stdout
        self.stderr = stderr
        self.return_code = return_code
        self.run_time = run_time
        self.cwd = cwd
        self.env = env

    def __repr__(self):
        return ("ProcessRun(return_code=%r, run_time=%.3f)"
                % (self.return_code, self.run_time))


def _command_text(command):
    if isinstance(command, (list, tuple)):
        import shlex
        return " ".join(shlex.quote(str(c)) for c in command)
    return str(command)


def obfuscate_text(text, obfuscate=()):
    text = str(text)
    for secret in obfuscate or ():
        if secret:
            text = text.replace(str(secret), OBFUSCATED)
    return text


def proc_run(command, cwd=None, env=None, obfuscate=(), stdin=None):
    """Run a command; return a ProcessRun with outputs and runtime."""
    import subprocess
    shown = obfuscate_text(_command_text(command), obfuscate)
    debug("Running command: %s" % shown, "exec")
    start = time.monotonic()
    try:
        p = subprocess.run(command, shell=isinstance(command, str), cwd=cwd,
                           env=env, capture_output=True, text=True,
                           stdin=subprocess.DEVNULL if stdin is None else stdin)
        stdout, stderr, rc = p.stdout, p.stderr, p.returncode
    except OSError as e:
        # The process could not be spawned / its status is unavailable.
        stdout, stderr, rc = "", str(e), -1
    run_time = time.monotonic() - start
    if rc == 0 and _sigchld_ignored():
        # With SIGCHLD ignored the child's exit status cannot be collected.
        rc = -1
    if stdout:
        debug("STDOUT: %s" % obfuscate_text(stdout.rstrip("\n"), obfuscate),
              "exec")
    if stderr:
        debug("STDERR: %s" % obfuscate_text(stderr.rstrip("\n"), obfuscate),
              "exec")
    debug("Return code: %d" % rc, "exec")
    debug("Run time: %.3fs" % run_time, "exec")
    if rc in (-1, 255) or _launcher_sigchld_ignored():
        warning(SIGNAL_WARNING)
    return ProcessRun(command, stdout, stderr, rc, run_time, cwd, env)


def proc_call(command, stdin=None, spawn_error_code=-1, obfuscate=()):
    """Run a command with inherited stdio, logging it like proc_run."""
    import subprocess
    shown = obfuscate_text(_command_text(command), obfuscate)
    debug("Running command: %s" % shown, "exec")
    try:
        rc = subprocess.call(command, stdin=stdin)
    except OSError as e:
        debug("STDERR: %s" % obfuscate_text(str(e), obfuscate), "exec")
        rc = spawn_error_code
    if rc == 0 and _sigchld_ignored():
        rc = -1
    debug("Return code: %d" % rc, "exec")
    if rc in (-1, 255) or _launcher_sigchld_ignored():
        warning(SIGNAL_WARNING)
    return rc


def _sigchld_ignored():
    import signal
    sig = getattr(signal, "SIGCHLD", None)
    if sig is None:
        return False
    try:
        if signal.getsignal(sig) == signal.SIG_IGN:
            return True
    except (ValueError, OSError):
        pass
    return False


def _launcher_sigchld_ignored():
    import signal
    sig = getattr(signal, "SIGCHLD", None)
    if sig is None:
        return False
    return _ancestor_ignores_sigchld(int(sig))


SIGCHLD_ANCESTOR_LIMIT = 64


def _proc_status(pid):
    """Parse /proc/<pid>/status (Linux); None when unavailable."""
    try:
        with open("/proc/%d/status" % pid) as fh:
            data = {}
            for line in fh:
                key, _, value = line.partition(":")
                data[key.strip()] = value.strip()
            return data
    except (OSError, ValueError):
        return None


def _linux_proc_info(pid, mask):
    """(ignores_sigchld, ppid) from /proc, or None when unavailable."""
    st = _proc_status(pid)
    if st is None:
        return None
    try:
        return (bool(int(st.get("SigIgn", "0"), 16) & mask),
                int(st.get("PPid", "0")))
    except ValueError:
        return None


_KINFO_SIZE = 648          # sizeof(struct kinfo_proc), 64-bit Darwin
_KINFO_FLAG_OFF = 32       # kp_proc.p_flag
_KINFO_PPID_OFF = 560      # kp_eproc.e_ppid
_P_NOCLDWAIT = 0x40000000  # set while SIGCHLD is ignored


def _darwin_proc_info(pid):
    """(ignores_sigchld, ppid) via sysctl(KERN_PROC_PID) on macOS."""
    try:
        import ctypes
        import ctypes.util
        import struct
        libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.dylib",
                           use_errno=True)
        mib = (ctypes.c_int * 4)(1, 14, 1, int(pid))  # CTL_KERN, KERN_PROC, KERN_PROC_PID
        buf = ctypes.create_string_buffer(_KINFO_SIZE)
        size = ctypes.c_size_t(_KINFO_SIZE)
        if libc.sysctl(mib, 4, buf, ctypes.byref(size), None, 0) != 0:
            return None
        if size.value != _KINFO_SIZE:
            return None
        raw = buf.raw
        flag = struct.unpack_from("=i", raw, _KINFO_FLAG_OFF)[0]
        ppid = struct.unpack_from("=i", raw, _KINFO_PPID_OFF)[0]
        return (bool(flag & _P_NOCLDWAIT), ppid)
    except Exception:
        return None


def _proc_info(pid, mask):
    info = _linux_proc_info(pid, mask)
    if info is None and sys.platform == "darwin":
        info = _darwin_proc_info(pid)
    return info


def _ancestor_ignores_sigchld(signum):
    """The signal handling configuration may have been set by a process
    that launched this one through one or more intermediate launchers
    (each of which can reinstall its own SIGCHLD handler, resetting the
    disposition seen here). Inspect the whole ancestor chain (excluding
    init) for an ignored SIGCHLD."""
    mask = 1 << (signum - 1)
    pid = os.getpid()
    seen = set()
    for _ in range(SIGCHLD_ANCESTOR_LIMIT):
        if pid <= 1 or pid in seen:
            break
        seen.add(pid)
        info = _proc_info(pid, mask)
        if info is None:
            break
        ignored, ppid = info
        if ignored:
            return True
        pid = ppid
    return False


def proc_success(command, cwd=None, env=None, obfuscate=()):
    """Return True when the command exits with status 0."""
    return proc_run(command, cwd=cwd, env=env, obfuscate=obfuscate).return_code == 0


RUNTIME_GLOBALS = {}


def runtime_global_args():
    """Global flags of the current invocation, for child re-dispatch."""
    args = []
    for key in sorted(RUNTIME_GLOBALS):
        val = RUNTIME_GLOBALS[key]
        if val is True:
            args.append("--%s" % key)
        elif val is False:
            args.append("--no-%s" % key)
        else:
            args.append("--%s=%s" % (key, val))
    return args


def run_appctl(args, parse_json=False, exit_error=True, obfuscate=()):
    """Re-dispatch an appctl command in a child process."""
    env = dict(os.environ)
    env["APPCTL_CONFIG_PATH"] = global_config_path()
    if isinstance(args, str):
        import shlex
        args = shlex.split(args)
    cmd = [sys.executable, os.path.abspath(__file__)] + runtime_global_args() \
        + list(args)
    result = proc_run(cmd, env=env, obfuscate=obfuscate)
    if result.return_code and exit_error:
        if result.stderr:
            sys.stderr.write(result.stderr)
        sys.exit(result.return_code)
    if parse_json:
        try:
            return json.loads(result.stdout)
        except ValueError:
            return None
    return result


# --------------------------------------------------------------------------
# File cache
# --------------------------------------------------------------------------

CACHE_TTL = 15552000          # 180 days
CACHE_MAX_SIZE = 314572800    # 300 MB


def cache_dir():
    d = os.environ.get("APPCTL_CACHE_DIR")
    if d:
        return d
    return os.path.join(root_dir(), ".cache")


class FileCache:
    def __init__(self, root, ttl=CACHE_TTL, max_size=CACHE_MAX_SIZE):
        self.root = root
        self.ttl = int(ttl)
        self.max_size = int(max_size)
        self.enabled = self._ensure_dir(root)

    @staticmethod
    def _ensure_dir(path):
        if os.path.isdir(path):
            return True
        try:
            os.makedirs(path)
            return True
        except OSError as e:
            reason = e.strerror or str(e)
            warning("Failed to create directory '%s': %s." % (path, reason))
            return False

    @staticmethod
    def sanitize_key(key):
        import hashlib
        key = str(key)
        safe = re.sub(r"[^A-Za-z0-9._-]+", "-", key).strip("-.")[:100]
        if safe != key or not safe:
            digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
            safe = (safe + "-" if safe else "") + digest
        return safe

    def filename(self, key):
        return os.path.join(self.root, self.sanitize_key(key))

    def has(self, key, ttl=None):
        if not self.enabled:
            return False
        path = self.filename(key)
        if not os.path.isfile(path):
            return False
        ttl = self.ttl if ttl is None else int(ttl)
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

    def write(self, key, contents):
        if not self.enabled:
            return False
        path = self.filename(key)
        if isinstance(contents, str):
            contents = contents.encode("utf-8")
        try:
            with open(path, "wb") as fh:
                fh.write(contents)
            now = time.time()
            os.utime(path, (now, now))
            return True
        except OSError:
            return False

    def remove(self, key):
        if not self.enabled:
            return False
        try:
            os.remove(self.filename(key))
            return True
        except OSError:
            return False

    def _entries(self):
        entries = []
        try:
            names = os.listdir(self.root)
        except OSError:
            return entries
        for name in names:
            path = os.path.join(self.root, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            if os.path.isfile(path):
                entries.append((st.st_mtime, name, st.st_size, path))
        # Oldest first; name breaks ties deterministically.
        entries.sort(key=lambda e: (e[0], e[1]))
        return entries

    def clean(self):
        """Remove expired entries, then evict LRU entries above max size."""
        if not self.enabled:
            return False
        now = time.time()
        kept = []
        for mtime, name, size, path in self._entries():
            if self.ttl > 0 and mtime + self.ttl < now:
                try:
                    os.remove(path)
                except OSError:
                    kept.append((mtime, name, size, path))
            else:
                kept.append((mtime, name, size, path))
        total = sum(e[2] for e in kept)
        for mtime, name, size, path in kept:
            if total <= self.max_size:
                break
            try:
                os.remove(path)
                total -= size
            except OSError:
                pass
        return True


_CACHE = None


def get_cache():
    global _CACHE
    if _CACHE is None:
        _CACHE = FileCache(cache_dir())
    return _CACHE


# --------------------------------------------------------------------------
# Archive extraction
# --------------------------------------------------------------------------

class ExtractionError(Exception):
    pass


def archive_type(path):
    lower = path.lower()
    if lower.endswith(".tar.gz"):
        return "tar.gz"
    if lower.endswith(".zip"):
        return "zip"
    return None


def _extract_zip(archive, dest):
    try:
        import zipfile
    except ImportError:
        raise ExtractionError("Extracting a zip file requires the zipfile "
                              "module.")
    try:
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(dest)
    except (zipfile.BadZipFile, OSError) as e:
        raise ExtractionError("Failed to extract '%s': %s" % (archive, e))


def _extract_targz(archive, dest):
    import tarfile
    try:
        with tarfile.open(archive, "r:gz") as tf:
            try:
                tf.extractall(dest, filter="data")
            except TypeError:
                tf.extractall(dest)
        return
    except (tarfile.TarError, OSError, EOFError) as e:
        warning("tarfile failed, falling back to 'tar xz' (%s)." % e)
    result = proc_run(["tar", "xzf", archive, "-C", dest])
    if result.return_code:
        raise ExtractionError("Failed to extract '%s': %s"
                              % (archive, result.stderr.strip()
                                 or "tar exited with %d" % result.return_code))


def copy_overwrite_files(source, dest):
    """Copy the tree at source over dest; return failed relative paths."""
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
            rel = name if rel_dir == "." else os.path.join(rel_dir, name)
            rel = rel.replace(os.sep, "/")
            src = os.path.join(dirpath, name)
            dst = os.path.join(target_dir, name)
            ok = True
            if os.path.lexists(dst) and not os.access(dst, os.W_OK):
                ok = False
            else:
                try:
                    shutil.copyfile(src, dst)
                except OSError:
                    ok = False
            if not ok:
                warning("Unable to copy '%s' to current directory." % rel)
                failed.append(rel)
    return failed


def extract_archive(archive, dest):
    import shutil
    import tempfile
    kind = archive_type(archive)
    if kind is None:
        raise ExtractionError("Extraction only supported for '.zip' and "
                              "'.tar.gz' file types.")
    if not os.path.isdir(dest):
        try:
            os.makedirs(dest)
        except OSError as e:
            raise ExtractionError("Failed to create directory '%s': %s."
                                  % (dest, e.strerror or e))
    tmp = tempfile.mkdtemp(prefix="appctl-extract-")
    try:
        if kind == "zip":
            _extract_zip(archive, tmp)
        else:
            _extract_targz(archive, tmp)
        failed = copy_overwrite_files(tmp, dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if failed:
        raise ExtractionError("There was an error overwriting existing files: "
                              "%d file(s) could not be copied."
                              % len(failed))


def cmd_cli_update(ctx, positional, pos_values, assoc):
    archive = assoc.get("archive")
    if archive is None or archive is True or archive == "":
        get_cache().clean()
        success("appctl is at the latest version.")
        return 0
    archive = str(archive)
    if archive_type(archive) is None:
        error_exit("Extraction only supported for '.zip' and '.tar.gz' "
                   "file types.")
    if not os.path.isfile(archive):
        error_exit("Archive file '%s' does not exist." % archive)
    dest = assoc.get("path") or ctx["globals"].get("path") or os.getcwd()
    if dest is True:
        dest = os.getcwd()
    get_cache().clean()
    try:
        extract_archive(archive, str(dest))
    except ExtractionError as e:
        error_exit(str(e))
    success("Extracted '%s' to '%s'." % (os.path.basename(archive), dest))
    return 0


# --------------------------------------------------------------------------
# Container operations, volumes, networks and compose integration
# --------------------------------------------------------------------------

RUNTIME_BINARY = "docker"
COMPOSE_BINARY = "docker-compose"
GLOBAL_CONTAINER = "appctl-global-proxy"
SITE_VOLUMES = (
    {"name": "htdocs", "path_in_container": "/var/www/htdocs"},
    {"name": "logs", "path_in_container": "/var/log/appctl"},
)
TOOL_LABEL = "org.appctl"
PROJECT_LABEL = "org.appctl.project"
BASE_COMPOSE_NAMES = ("docker-compose.yml", "docker-compose.yaml",
                      "compose.yml", "compose.yaml")
COMPOSE_EXTENSIONS = (".yml", ".yaml")
RUNTIME_MISSING = ("Container runtime is not installed. Please install the "
                   "container runtime to run AppCtl.")
CURRENT_PARAMS = {}


def is_compose_file(path):
    return (os.path.isfile(path)
            and os.path.splitext(path)[1].lower() in COMPOSE_EXTENSIONS)


def services_dir():
    return os.path.join(root_dir(), "services")


def _find_base(d):
    for name in BASE_COMPOSE_NAMES:
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return None


DEFAULT_BASE_COMPOSE = """\
version: '3.5'
services:
  web:
    image: nginx:latest
    restart: unless-stopped
"""


def ensure_default_base():
    """The tool's own base compose definition, written into the runtime
    layout when it holds none (falls back to the cache dir)."""
    candidates = [services_dir()]
    try:
        candidates.append(os.path.join(cache_dir(), "compose"))
    except Exception:
        pass
    import tempfile
    candidates.append(os.path.join(tempfile.gettempdir(), "appctl-compose"))
    for d in candidates:
        p = os.path.join(d, "docker-compose.yml")
        if os.path.isfile(p):
            return p
        try:
            os.makedirs(d, exist_ok=True)
            with open(p, "w") as fh:
                fh.write(DEFAULT_BASE_COMPOSE)
            return p
        except OSError:
            continue
    return None


def base_compose_file(project_dir=None):
    """Project compose file in the project dir, else the runtime layout's,
    else the tool's default base definition."""
    return (_find_base(project_dir or os.getcwd())
            or _find_base(services_dir())
            or ensure_default_base())


def discovered_overrides(exclude=()):
    """Optional overrides from the runtime layout, in sorted order."""
    found = []
    excluded = {os.path.realpath(e) for e in exclude if e}
    for d in (services_dir(), os.path.join(root_dir(), "compose-overrides")):
        if not os.path.isdir(d):
            continue
        for n in sorted(os.listdir(d)):
            p = os.path.join(d, n)
            if n in BASE_COMPOSE_NAMES and d == services_dir():
                continue
            if os.path.realpath(p) in excluded or not is_compose_file(p):
                continue
            found.append(p)
    return found


def compose_files(project_dir=None, params=None):
    """Ordered list of compose files: base first, then overrides."""
    params = CURRENT_PARAMS if params is None else params
    files = []
    base = base_compose_file(project_dir)
    if base:
        files.append(base)
    custom = params.get("custom-compose")
    custom = str(custom).strip() if custom not in (None, False) else ""
    if custom:
        path = os.path.expanduser(custom)
        if not os.path.isabs(path):
            path = os.path.join(project_dir or os.getcwd(), path)
        if not os.path.exists(path):
            warning("File: %s does not exist. Falling back to default "
                    "compose file." % custom)
        elif is_compose_file(path):
            files.append(path)
    else:
        files.extend(discovered_overrides(exclude=files))
    return files


def compose_file_args(files):
    args = []
    for f in files:
        args += ["-f", f]
    return args


def compose_services(files):
    """Service names in order of first appearance across merged files."""
    names = []
    for f in files:
        try:
            data = _read_yaml(f)
        except ConfigError as e:
            error_exit(str(e))
        services = data.get("services") or {}
        if isinstance(services, dict):
            for name in services:
                if str(name) not in names:
                    names.append(str(name))
    return names


def service_exists(service, project_dir=None):
    return service in compose_services(compose_files(project_dir))


def _which(name):
    import shutil
    return shutil.which(name)


def runtime_installed():
    import shutil
    return shutil.which(RUNTIME_BINARY) is not None


_RUNTIME_CHECKED = []


def require_runtime():
    if not runtime_installed():
        error_exit(RUNTIME_MISSING)
    if not _RUNTIME_CHECKED:
        _RUNTIME_CHECKED.append(True)
        # Spawn the runtime once (logged; exit code -1 warns).
        proc_run([RUNTIME_BINARY, "--version"])


def project_prefix(project):
    """Deterministic, project-scoped resource name prefix."""
    slug = re.sub(r"[^a-z0-9]", "", str(project).lower())
    return slug or "appctl"


def container_status(name):
    """Return 'running', 'exited' or None (missing)."""
    require_runtime()
    res = proc_run([RUNTIME_BINARY, "inspect", "-f", "{{.State.Running}}",
                    name])
    if res.return_code != 0:
        return None
    state = res.stdout.strip().strip("'\"").lower()
    return "running" if state in ("true", "running") else "exited"


def container_start(name):
    return proc_success([RUNTIME_BINARY, "start", name])


def container_stop(name):
    return proc_success([RUNTIME_BINARY, "stop", name])


def container_restart(name):
    return proc_success([RUNTIME_BINARY, "restart", name])


def boot_container(name, create_command=None, project=None):
    status = container_status(name)
    if status == "exited":
        return container_start(name)
    if status == "running":
        return True
    if create_command:
        return proc_success(create_command)
    return compose_up(project=project)


def project_container(project):
    return "%s-web" % project_prefix(project)


_COMPOSE_FILES_CACHE = {}


def compose_base():
    """Standalone `docker-compose` when available, else `docker compose`."""
    import shutil
    if shutil.which(COMPOSE_BINARY):
        return [COMPOSE_BINARY]
    return [RUNTIME_BINARY, "compose"]


def compose_command(project_dir=None, project=None):
    key = project_dir or os.getcwd()
    if key not in _COMPOSE_FILES_CACHE:
        # Computed once per run so warnings are not repeated.
        _COMPOSE_FILES_CACHE[key] = compose_files(project_dir)
    cmd = compose_base() + compose_file_args(_COMPOSE_FILES_CACHE[key])
    if project:
        cmd += ["-p", project_prefix(project)]
    return cmd


def compose_up(project_dir=None, services=None, project=None):
    cmd = (compose_command(project_dir, project) + ["up", "-d"]
           + list(services or []))
    return proc_success(cmd, cwd=project_dir)


def compose_down(project_dir=None, project=None):
    cmd = compose_command(project_dir, project) + ["down", "--volumes",
                                                  "--remove-orphans"]
    return proc_success(cmd, cwd=project_dir)


def is_truthy(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "y")
    return False


def compose_exec(service, command, user=None, shell="sh", shell_wrapper=True,
                 project_dir=None, params=None, project=None):
    params = CURRENT_PARAMS if params is None else params
    cmd = compose_command(project_dir, project) + ["exec"]
    if is_truthy(params.get("skip-tty")):
        cmd.append("-T")
    if user:
        cmd += ["--user", user]
    cmd.append(service)
    if not command:
        cmd.append(shell)
    elif shell_wrapper:
        cmd += [shell, "-c", command]
    else:
        cmd += command.split() if isinstance(command, str) else list(command)
    return proc_call(cmd)


def volume_name(project, volume):
    return "%s_%s" % (project_prefix(project), volume)


def volume_exists(name):
    return proc_success([RUNTIME_BINARY, "volume", "inspect", name])


def create_volumes(project, volumes):
    for spec in volumes:
        if spec.get("skip_volume") is True:
            continue
        name = volume_name(project, spec["name"])
        if volume_exists(name):
            continue
        proc_run([RUNTIME_BINARY, "volume", "create",
                  "--label", "%s=true" % TOOL_LABEL,
                  "--label", "%s=%s" % (PROJECT_LABEL, project), name])
        path = spec.get("path_to_symlink")
        if path and sys.platform.startswith("linux"):
            target = os.path.join("/var/lib/docker/volumes", name, "_data")
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            if not os.path.lexists(path):
                os.symlink(target, path)


def volume_mounts(project, volumes, platform=None):
    platform = platform or sys.platform
    darwin = platform == "darwin"
    mounts = []
    for spec in volumes:
        if darwin and spec.get("skip_darwin"):
            continue
        if not darwin and spec.get("skip_linux"):
            continue
        if darwin and spec.get("host_path"):
            src = spec["host_path"]
        else:
            src = volume_name(project, spec["name"])
        mounts.append("%s:%s" % (src, spec["path_in_container"]))
    return mounts


def network_create(project):
    return proc_success([RUNTIME_BINARY, "network", "create",
                         "--label", "%s=true" % TOOL_LABEL,
                         "--label", "%s=%s" % (PROJECT_LABEL, project),
                         project_prefix(project)])


class RuntimeOperationError(Exception):
    pass


def network_connect(network, container):
    if not proc_success([RUNTIME_BINARY, "network", "connect", network,
                         container]):
        raise RuntimeOperationError(
            "There was some error connecting to %s." % container)
    success("Connected %s to %s network." % (container, network))


def network_disconnect(network, container):
    if proc_success([RUNTIME_BINARY, "network", "disconnect", network,
                     container]):
        log_entry("Info", "Disconnected %s from %s network."
                  % (container, network))
        return True
    warning("Error in disconnecting from Docker network of %s" % container)
    return False


def network_remove(network):
    return proc_success([RUNTIME_BINARY, "network", "rm", network])


def network_exists(network):
    res = proc_run([RUNTIME_BINARY, "network", "ls", "--filter",
                    "name=^%s$" % network, "--format", "{{.Name}}"])
    if res.return_code != 0:
        return False
    return network in [l.strip() for l in res.stdout.splitlines()]


def cmd_site_config(ctx, positional, pos_values, assoc):
    CURRENT_PARAMS.update(ctx.get("params") or {})
    files = compose_files()
    if assoc.get("services"):
        names = []
        if runtime_installed() or _which(COMPOSE_BINARY):
            res = proc_run(compose_base() + compose_file_args(files)
                           + ["config", "--services"])
            if res.return_code == 0:
                names = [l.strip() for l in res.stdout.splitlines()
                         if l.strip()]
        if not names:
            names = compose_services(files)
        for name in names:
            out(name)
    return 0


register("help", "Get help on appctl, or on a specific command.",
         "[<command>...]", cmd_help)
register("cli", "Review current appctl info and check for updates.")
register("cli version", "Print appctl version.", "", cmd_cli_version)
register("cli info", "Print various details about the appctl environment.",
         "[--format=<format>]", cmd_cli_info, defaults={"format": "list"})
register("cli alias", "Retrieve, list, and inspect aliases.")
register("cli alias list", "List aliases.",
         "[--format=<format>] [--fields=<fields>] [--field=<field>]",
         cmd_cli_alias_list, defaults={"format": "table"})
register("cli update", "Update appctl, or extract an update archive.",
         "[--archive=<archive>] [--path=<path>]", cmd_cli_update)
register("cli alias get", "Get the value of an alias.",
         "<key> [--format=<format>]", cmd_cli_alias_get,
         defaults={"format": "yaml"})
register("site", "Create, delete, and list sites.")
register("site create", "Create a site.",
         "<site-name> --type=<type> [--title=<title>] [--[no-]public] [--force] "
         "[--format=<format>]",
         cmd_site_create, alias="new",
         defaults={"public": True, "force": False})
register("site delete", "Delete one or more sites.",
         "<site-name>... [--yes] [--format=<format>]", cmd_site_delete, alias="rm",
         defaults={"yes": False})
register("site list", "List sites.",
         "[--format=<format>] [--fields=<fields>] [--field=<field>] "
         "[--<field>=<value>]", cmd_site_list, alias="ls",
         defaults={"format": "table"})
register("site shell", "Run a command inside a site's service container.",
         "<site-name> [--command=<command>] [--service=<service>] "
         "[--user=<user>]", cmd_site_shell)
register("site config", "Inspect the merged compose configuration.",
         "[--services]", cmd_site_config, defaults={"services": False})


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

# name -> (runtime, file, default, deprecated, hidden)
GLOBAL_PARAMS = {
    "disabled_commands": (False, True, [], False, False),
    "projects_path": (False, True, None, False, False),
    "locale": (False, True, "en_US", False, False),
    "cert-email": (False, True, None, False, False),
    "env": (False, True, None, False, False),
    "admin-email": (False, True, None, False, False),
    "sysctl": (False, True, None, False, False),
    "skip-tty": (True, True, False, False, False),
    "custom-compose": (True, True, None, False, False),
    "installer_version": (False, True, "stable", False, False),
    "color": (True, True, "auto", False, False),
    "debug": (True, False, False, False, False),
    "quiet": (True, False, False, False, False),
}
DEPRECATED_PARAMS = {n for n, p in GLOBAL_PARAMS.items() if p[3]}

EXPLICIT_ALIASES = set()

ALIAS_RE = re.compile(r"^@[A-Za-z0-9_.\-]+$")


class ConfigError(Exception):
    pass


def root_dir():
    d = os.environ.get("APPCTL_ROOT_DIR")
    if d:
        return d
    return os.path.join(os.path.expanduser("~"), ".appctl")


def packages_dir():
    d = os.environ.get("APPCTL_PACKAGES_DIR")
    if d:
        return d
    return os.path.join(root_dir(), "packages")


def global_config_path():
    p = os.environ.get("APPCTL_CONFIG_PATH")
    if p:
        return p
    return os.path.join(root_dir(), "config", "config.yml")


def _yaml():
    import yaml
    return yaml


def _read_yaml(path):
    try:
        with open(path) as fh:
            data = _yaml().safe_load(fh)
    except OSError as e:
        raise ConfigError("Cannot read config file '%s': %s" % (path, e))
    except Exception as e:
        raise ConfigError("Invalid YAML in config file '%s': %s" % (path, e))
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError("Config file '%s' must contain a mapping." % path)
    return data


def _merge(base, over, append):
    result = dict(base)
    for k, v in over.items():
        if k in result:
            b = result[k]
            if isinstance(b, dict) and isinstance(v, dict):
                result[k] = _merge(b, v, append)
                continue
            if append and isinstance(b, list) and isinstance(v, list):
                result[k] = b + v
                continue
        result[k] = v
    return result


def _absolutize_aliases(data, directory):
    for k, v in data.items():
        if isinstance(k, str) and k.startswith("@") and isinstance(v, dict):
            if "path" in v and "ssh" not in v and isinstance(v["path"], str):
                p = os.path.expanduser(v["path"])
                if not os.path.isabs(p):
                    p = os.path.join(directory, p)
                v["path"] = os.path.normpath(p)
    return data


def load_config_file(path, _seen=None):
    path = os.path.abspath(path)
    seen = set(_seen or ())
    if path in seen:
        raise ConfigError("Circular inheritance in config file '%s'." % path)
    seen.add(path)
    data = _read_yaml(path)
    directory = os.path.dirname(path)
    meta = data.pop("_", None) or {}
    if not isinstance(meta, dict):
        meta = {}
    data = _absolutize_aliases(data, directory)
    inherit = meta.get("inherit")
    if inherit:
        ipath = os.path.expanduser(str(inherit))
        if not os.path.isabs(ipath):
            ipath = os.path.join(directory, ipath)
        base = load_config_file(ipath, seen)
        data = _merge(base, data, bool(meta.get("merge")))
    return data


def find_project_config(start):
    d = os.path.abspath(start)
    while True:
        for name in ("appctl.local.yml", "appctl.yml"):
            p = os.path.join(d, name)
            if os.path.isfile(p):
                return p
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def ensure_global_config(path):
    explicit = bool(os.environ.get("APPCTL_CONFIG_PATH")
                    or os.environ.get("APPCTL_ROOT_DIR"))
    data = {}
    if os.path.exists(path):
        data = _read_yaml(path)
    if "locale" in data and "installer_version" in data:
        return
    data.setdefault("locale", "en_US")
    data.setdefault("installer_version", "stable")
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as fh:
            _yaml().safe_dump(data, fh, default_flow_style=False, sort_keys=False)
    except OSError as e:
        if explicit:
            raise ConfigError("Cannot write config file '%s': %s" % (path, e))


def load_config(runtime):
    """Return (params, aliases)."""
    gpath = global_config_path()
    ensure_global_config(gpath)
    sources = []
    if os.path.exists(gpath):
        sources.append(load_config_file(gpath))
    ppath = find_project_config(os.getcwd())
    if ppath:
        sources.append(load_config_file(ppath))

    params = {n: (list(p[2]) if isinstance(p[2], list) else p[2])
              for n, p in GLOBAL_PARAMS.items()}
    aliases = {}
    for src in sources:
        for k, v in src.items():
            if not isinstance(k, str):
                continue
            if k.startswith("@"):
                aliases[k] = v
            elif k in GLOBAL_PARAMS and GLOBAL_PARAMS[k][1]:
                params[k] = v
    for k, v in runtime.items():
        if k in GLOBAL_PARAMS and GLOBAL_PARAMS[k][0]:
            params[k] = v

    rt = os.environ.get("APPCTL_RUNTIME_ALIAS")
    if rt:
        import json
        try:
            rtdata = json.loads(rt)
        except ValueError as e:
            raise ConfigError("Invalid APPCTL_RUNTIME_ALIAS: %s" % e)
        if isinstance(rtdata, dict):
            rtdata = _absolutize_aliases(rtdata, os.getcwd())
            for k, v in rtdata.items():
                if isinstance(k, str) and k.startswith("@"):
                    aliases[k] = v

    aliases = {k: v for k, v in aliases.items() if ALIAS_RE.match(k)}
    EXPLICIT_ALIASES.clear()
    EXPLICIT_ALIASES.update(aliases)
    if aliases and "@all" not in aliases:
        members = sorted((k for k, v in aliases.items() if not isinstance(v, list)),
                         key=lambda s: (s.lower(), s))
        aliases["@all"] = members
    return params, aliases


# --------------------------------------------------------------------------
# Alias execution
# --------------------------------------------------------------------------

def resolve_alias(name, aliases):
    """Return ordered list of (alias_name, definition) targets."""
    if name == "@all" and not aliases:
        error_exit("Cannot use '@all' when no aliases are registered.")
    if name not in aliases:
        msg = "Alias '%s' not found." % name
        s = suggest(name, [a for a in aliases if a != "@all"])
        if s:
            msg += "\nDid you mean '%s'?" % s
        error_exit(msg)
    value = aliases[name]
    if not isinstance(value, list):
        return [(name, value or {})]
    invalid = []
    targets = []
    seen = set()
    for member in value:
        m = str(member)
        if m in seen:
            continue
        seen.add(m)
        if m not in aliases or isinstance(aliases[m], list):
            invalid.append(m)
            continue
        targets.append((m, aliases[m] or {}))
    if invalid:
        error_exit("Group '%s' contains one or more invalid aliases: %s."
                   % (name, ", ".join(invalid)))
    return targets


def parse_ssh(value):
    s = str(value)
    if s.startswith("ssh://"):
        s = s[len("ssh://"):]
    path = None
    if "/" in s:
        s, path = s.split("/", 1)
        path = "/" + path
    port = None
    hostpart = s
    if ":" in hostpart:
        hostpart, port = hostpart.rsplit(":", 1)
    return hostpart, port, path


def run_remote(definition, args):
    import shlex
    import subprocess
    host, port, path = parse_ssh(definition["ssh"])
    if definition.get("path"):
        path = definition["path"]
    remote = ["appctl"]
    if path:
        remote.append("--path=%s" % path)
    if definition.get("user"):
        remote.append("--user=%s" % definition["user"])
    remote += args
    cmd = " ".join(shlex.quote(a) for a in remote)
    pre = os.environ.get("APPCTL_SSH_PRE_CMD")
    if pre:
        cmd = "%s && %s" % (pre, cmd)
    ssh = ["ssh", "-T", "-q"]
    if port:
        ssh += ["-p", port]
    ssh += [host, cmd]
    rc = proc_call(ssh, stdin=subprocess.DEVNULL, spawn_error_code=255)
    if rc == 255:
        error("Cannot connect over SSH using provided configuration.")
    return rc


def run_local(definition, args):
    import subprocess
    prefix = []
    if definition.get("path"):
        prefix.append("--path=%s" % definition["path"])
    if definition.get("user"):
        prefix.append("--user=%s" % definition["user"])
    sys.stdout.flush()
    return proc_call([sys.executable, os.path.abspath(__file__)]
                     + prefix + args)


def run_aliases(name, aliases, args):
    targets = resolve_alias(name, aliases)
    rc = 0
    for _, definition in targets:
        if not isinstance(definition, dict):
            definition = {}
        if definition.get("ssh"):
            r = run_remote(definition, args)
        else:
            r = run_local(definition, args)
        if r and not rc:
            rc = r
    return rc


# --------------------------------------------------------------------------
# Persistent state database
# --------------------------------------------------------------------------

DB_FILENAME = "appctl.sqlite"


def db_dir():
    return os.path.join(root_dir(), "db")


def db_path():
    return os.path.join(db_dir(), DB_FILENAME)


class StateDB:
    """SQLite-backed key-value options and migration history."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS options ("
        " key TEXT PRIMARY KEY NOT NULL,"
        " value TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS migrations ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " migration TEXT NOT NULL,"
        " type TEXT NOT NULL,"
        " timestamp TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,"
        " modified_on TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,"
        " UNIQUE (migration, type))",
        "CREATE TABLE IF NOT EXISTS sites ("
        " site_url TEXT PRIMARY KEY NOT NULL,"
        " site_type TEXT NOT NULL,"
        " created_on TEXT NOT NULL)",
    )

    def __init__(self, path=None):
        self.path = path or db_path()
        self.conn = None

    def connect(self, fatal=True):
        """Open the store, creating it if needed.

        With fatal=False, failures return None instead of exiting, so the
        error surfaces on the first real access instead.
        """
        import sqlite3

        def fail(msg):
            if self.conn is not None:
                self.conn.close()
                self.conn = None
            if fatal:
                error_exit(msg)
            return None

        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            self.conn = sqlite3.connect(self.path)
        except (OSError, sqlite3.Error) as e:
            return fail("Unable to initialize connection to appctl sqlite "
                        "database: %s" % e)
        try:
            for stmt in self.SCHEMA:
                self.conn.execute(stmt)
            self._upgrade_migrations_table()
            self.conn.commit()
        except sqlite3.Error as e:
            return fail("Encountered Error while creating table: %s" % e)
        return self

    # Options ---------------------------------------------------------------

    def get_option(self, key):
        row = self.conn.execute("SELECT value FROM options WHERE key = ?",
                                (str(key),)).fetchone()
        if row is None:
            return False
        return str(row[0])

    def set_option(self, key, value):
        self.conn.execute(
            "INSERT INTO options (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(key), str(value)))
        self.conn.commit()

    # Migrations ------------------------------------------------------------

    def _upgrade_migrations_table(self):
        """Stores created by older versions lack the `timestamp` column."""
        cols = [r[1] for r in self.conn.execute(
            "PRAGMA table_info(migrations)")]
        if "timestamp" in cols and "modified_on" in cols:
            return
        src = ("timestamp" if "timestamp" in cols else
               "modified_on" if "modified_on" in cols else "CURRENT_TIMESTAMP")
        self.conn.execute("ALTER TABLE migrations RENAME TO migrations_old")
        self.conn.execute(self.SCHEMA[1])
        self.conn.execute(
            "INSERT OR IGNORE INTO migrations "
            "(migration, type, timestamp, modified_on) "
            "SELECT migration, type, %s, %s FROM migrations_old" % (src, src))
        self.conn.execute("DROP TABLE migrations_old")

    def applied_migrations(self, type_=None):
        if type_ is None:
            rows = self.conn.execute(
                "SELECT migration, type, timestamp FROM migrations "
                "ORDER BY type, migration")
        else:
            rows = self.conn.execute(
                "SELECT migration, type, timestamp FROM migrations "
                "WHERE type = ? ORDER BY migration", (str(type_),))
        return [{"migration": r[0], "type": r[1], "timestamp": r[2]}
                for r in rows]

    def is_migration_applied(self, migration, type_):
        return self.conn.execute(
            "SELECT 1 FROM migrations WHERE migration = ? AND type = ?",
            (str(migration), str(type_))).fetchone() is not None

    def add_migration(self, migration, type_):
        now = utc_timestamp()
        self.conn.execute(
            "DELETE FROM migrations WHERE migration = ? AND type = ?",
            (str(migration), str(type_)))
        self.conn.execute(
            "INSERT INTO migrations (migration, type, timestamp, modified_on) "
            "VALUES (?, ?, ?, ?)",
            (str(migration), str(type_), now, now))
        self.conn.commit()

    def remove_migration(self, migration, type_):
        self.conn.execute(
            "DELETE FROM migrations WHERE migration = ? AND type = ?",
            (str(migration), str(type_)))
        self.conn.commit()

    # Sites -----------------------------------------------------------------

    def add_site(self, name, type_):
        self.conn.execute(
            "INSERT INTO sites (site_url, site_type, created_on) "
            "VALUES (?, ?, ?) ON CONFLICT(site_url) DO UPDATE SET "
            "site_type = excluded.site_type", (str(name), str(type_ or ""),
                                               utc_timestamp()))
        self.conn.commit()

    def remove_site(self, name):
        self.conn.execute("DELETE FROM sites WHERE site_url = ?", (str(name),))
        self.conn.commit()

    def list_sites(self):
        return [r[0] for r in self.conn.execute(
            "SELECT site_url FROM sites ORDER BY site_url")]

    def close(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None


_DB = None


def get_db(fatal=True):
    global _DB
    if _DB is None:
        _DB = StateDB().connect(fatal=fatal)
    return _DB


# --------------------------------------------------------------------------
# Version upgrade infrastructure
# --------------------------------------------------------------------------

VERSION_OPTION = "version"
IMAGE_OPTION_PREFIX = "image:"
MIN_DISK_BYTES = 5 * 1024 ** 3
DISK_SPACE_ERR = ("Unable to upgrade appctl: minimum 5GB disk space is "
                  "required.")
DEFAULT_RUNTIME_DATA_ROOT = "/var/lib/docker"
UPGRADE_ERR = "There was some error while migrating. Please check logs."
MIN_COMPOSE_VERSION = "1.29.2"
COMPOSE_DOWNLOAD_URL = ("https://github.com/docker/compose/releases/download/"
                        "v2.27.0/docker-compose-{system}-{machine}")
MIGRATION_TYPES = ("db", "container")
TOOL_SOURCE = "appctl"

# Images managed by the tool: repository -> target tag.
TOOL_IMAGES = {
    "appctl/nginx-proxy": "v1.0.0",
    "appctl/mariadb": "v1.0.0",
    "appctl/redis": "v1.0.0",
    "appctl/php": "v1.0.0",
    "appctl/nginx": "v1.0.0",
}
# Global infrastructure containers: container name -> image repository.
GLOBAL_CONTAINERS = {
    GLOBAL_CONTAINER: "appctl/nginx-proxy",
    "appctl-global-db": "appctl/mariadb",
    "appctl-global-redis": "appctl/redis",
}


class UpgradeError(Exception):
    pass


class RuntimeUnreachable(Exception):
    """The runtime daemon turned out to be unreachable: image state cannot
    be observed, so the image phase is skipped for a later run."""


class RevertableSteps:
    """Run steps in order; on failure undo the completed ones in reverse.

    Undo failures are logged and rollback continues; steps without an undo
    action are skipped silently."""

    def __init__(self):
        self.done = []

    def run(self, name, action, undo=None):
        debug("Upgrade step: %s" % name, "upgrade")
        action()
        self.done.append((name, undo))

    def rollback(self):
        while self.done:
            name, undo = self.done.pop()
            if undo is None:
                continue
            try:
                undo()
            except Exception as e:  # noqa: BLE001 - keep rolling back
                log_entry("Error", "Rollback of '%s' failed: %s" % (name, e))
                debug("Rollback of '%s' failed: %s" % (name, e), "upgrade")


def _failed(res):
    """Exit code -1 means the status could not be obtained (signal handling
    configuration, already warned about); it is not treated as a failure."""
    return res.return_code not in (0, -1, 255)


def _check(cmd, what):
    res = proc_run(cmd)
    if _failed(res):
        raise UpgradeError("%s failed: %s" % (what, res.stderr.strip()))
    return res


# Migrations ----------------------------------------------------------------

def tool_dir():
    return os.path.dirname(os.path.abspath(__file__))


def migration_sources():
    """(source name, migrations base dir) for the tool and extensions."""
    sources = [(TOOL_SOURCE, os.path.join(tool_dir(), "migrations"))]
    root_migrations = os.path.join(root_dir(), "migrations")
    if os.path.abspath(root_migrations) != os.path.abspath(sources[0][1]):
        sources.append(("root", root_migrations))
    pk = packages_dir()
    if os.path.isdir(pk):
        for first in sorted(os.listdir(pk)):
            d1 = os.path.join(pk, first)
            if not os.path.isdir(d1) or first.startswith("."):
                continue
            if os.path.isdir(os.path.join(d1, "migrations")):
                sources.append((first, os.path.join(d1, "migrations")))
                continue
            for second in sorted(os.listdir(d1)):
                d2 = os.path.join(d1, second)
                if os.path.isdir(os.path.join(d2, "migrations")):
                    sources.append(("%s/%s" % (first, second),
                                    os.path.join(d2, "migrations")))
    return sources


def discover_migrations(type_, db):
    """Pending migrations of a type, sorted by (name, source)."""
    applied = {m["migration"] for m in db.applied_migrations(type_)}
    found = []
    for source, base in migration_sources():
        d = os.path.join(base, type_)
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if not fn.endswith(".py") or fn.startswith("_"):
                continue
            name = fn[:-3]
            ident = "%s:%s" % (source, name)
            if ident in applied:
                continue
            found.append({"id": ident, "name": name, "source": source,
                          "path": os.path.join(d, fn), "type": type_})
    found.sort(key=lambda m: (m["name"], m["source"]))
    return found


def _load_migration(mig):
    import importlib.util
    if not os.path.isfile(mig["path"]):
        raise UpgradeError("Migration file not found: %s" % mig["path"])
    modname = "appctl_migration_%s" % re.sub(r"\W", "_", mig["id"])
    spec = importlib.util.spec_from_file_location(modname, mig["path"])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _call_migration(module, names):
    """Call the first available entry point among `names`, either a module
    level function or a method of a migration class instance."""
    import inspect
    targets = [module]
    for attr in sorted(dir(module)):
        obj = getattr(module, attr)
        if (inspect.isclass(obj) and getattr(obj, "__module__", None)
                == module.__name__):
            targets.append(obj)
    for target in targets:
        for name in names:
            fn = getattr(target, name, None)
            if not callable(fn):
                continue
            if inspect.isclass(target):
                fn = getattr(target(), name)
            try:
                params = [p for p in inspect.signature(fn).parameters.values()
                          if p.default is p.empty and p.kind in (
                              p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
            except (TypeError, ValueError):
                params = []
            return fn(*([None] * len(params)))
    return None


def run_migration_batch(type_, db, steps):
    pending = discover_migrations(type_, db)
    for mig in pending:
        try:
            module = _load_migration(mig)
        except UpgradeError:
            raise
        except Exception as e:  # noqa: BLE001
            raise UpgradeError("Unable to load migration %s: %s"
                               % (mig["id"], e))
        info("Running %s migration: %s" % (type_, mig["id"]))

        def up(module=module, mig=mig):
            try:
                _call_migration(module, ("up", "migrate", "run"))
            except Exception as e:  # noqa: BLE001
                raise UpgradeError("Migration %s failed: %s" % (mig["id"], e))
            db.add_migration(mig["id"], mig["type"])

        def down(module=module, mig=mig):
            try:
                _call_migration(module, ("down", "revert", "rollback"))
            finally:
                db.remove_migration(mig["id"], mig["type"])

        steps.run("migration %s" % mig["id"], up, down)
    return pending


# Disk space ----------------------------------------------------------------

def _free_bytes(path):
    import shutil
    path = os.path.abspath(path)
    while not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return shutil.disk_usage(path).free


_RUNTIME_INFO = []


_DAEMON_ERRORS = ("cannot connect to the docker daemon",
                  "is the docker daemon running",
                  "error during connect",
                  "failed to connect to the docker",
                  "connection refused")


def _daemon_unreachable_text(text):
    low = (text or "").lower()
    return any(m in low for m in _DAEMON_ERRORS)


def _parse_data_root(output):
    """Extract the runtime data root from `info` output: a bare path, a
    JSON document or the human readable "Docker Root Dir:" line."""
    text = (output or "").strip()
    if not text:
        return None
    if text.startswith("{"):
        try:
            import json
            data = json.loads(text)
            value = data.get("DockerRootDir") if isinstance(data, dict) \
                else None
            if isinstance(value, str) and value.strip():
                return value.strip()
        except ValueError:
            pass
        m = re.search(r'"DockerRootDir"\s*:\s*"([^"]+)"', text)
        return m.group(1) if m else None
    for line in text.splitlines():
        m = re.match(r"\s*Docker Root Dir\s*:\s*(.+?)\s*$", line)
        if m:
            return m.group(1)
    lines = [l.strip().strip("'\"") for l in text.splitlines() if l.strip()]
    if len(lines) == 1 and os.path.isabs(lines[0]) \
            and lines[0] != "<no value>":
        return lines[0]
    return None


def _runtime_info():
    """(reachable, reported data root), queried once per invocation.

    Some runtime clients exit 0 from `info` even when the daemon cannot be
    reached (the connection error only goes to stderr); such a runtime is
    not reachable."""
    if not _RUNTIME_INFO:
        reachable, root = False, None
        if runtime_installed():
            res = proc_run([RUNTIME_BINARY, "info", "--format",
                            "{{.DockerRootDir}}"])
            text = res.stderr + "\n" + res.stdout
            if res.return_code not in (0, -1) and not \
                    _daemon_unreachable_text(text):
                # The client may not support the format query: ask for the
                # plain report (it holds a "Docker Root Dir:" line).
                plain = proc_run([RUNTIME_BINARY, "info"])
                if plain.return_code in (0, -1) or _daemon_unreachable_text(
                        plain.stderr + "\n" + plain.stdout):
                    res = plain
                    text = res.stderr + "\n" + res.stdout
            if _daemon_unreachable_text(text) or _failed(res):
                # Neither form of the daemon query answered: the runtime
                # state cannot be observed.
                if res.return_code in (0, -1):
                    root = _parse_data_root(res.stdout)
            else:
                # Only a daemon connection error proves the runtime
                # unreachable; other failures surface on actual operations.
                reachable = True
                if res.return_code in (0, -1):
                    root = _parse_data_root(res.stdout)
        _RUNTIME_INFO.append((reachable, root))
    return _RUNTIME_INFO[0]


def runtime_reachable():
    """The runtime client is installed and can reach its daemon."""
    return _runtime_info()[0]


def runtime_data_root():
    if not runtime_installed():
        return None
    return _runtime_info()[1] or DEFAULT_RUNTIME_DATA_ROOT


def check_disk_space():
    try:
        if _free_bytes(root_dir()) < MIN_DISK_BYTES:
            return False
        data_root = runtime_data_root()
        if data_root and _free_bytes(data_root) < MIN_DISK_BYTES:
            return False
    except OSError:
        return False
    return True


# Compose tool --------------------------------------------------------------

def parse_semver(text):
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    if not m:
        return None
    return tuple(int(x or 0) for x in m.groups())


def compose_installed_version():
    import shutil
    if not shutil.which(COMPOSE_BINARY):
        return None
    res = proc_run([COMPOSE_BINARY, "version", "--short"])
    if res.return_code != 0:
        return None
    return parse_semver(res.stdout)


def upgrade_compose_tool():
    """Replace an outdated compose binary; keep the old one on failure."""
    import platform
    import shutil
    import tempfile
    current = compose_installed_version()
    if current is None or current >= parse_semver(MIN_COMPOSE_VERSION):
        return
    path = shutil.which(COMPOSE_BINARY)
    backup = path + ".appctl-backup"
    try:
        shutil.copy2(path, backup)
    except OSError as e:
        warning("Unable to back up compose tool: %s" % e)
        return
    try:
        import urllib.request
        url = COMPOSE_DOWNLOAD_URL.format(system=platform.system().lower(),
                                          machine=platform.machine())
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
        os.close(fd)
        with urllib.request.urlopen(url, timeout=30) as resp, \
                open(tmp, "wb") as fh:
            shutil.copyfileobj(resp, fh)
        os.chmod(tmp, 0o755)
        os.replace(tmp, path)
        new = compose_installed_version()
        if new is None or new < parse_semver(MIN_COMPOSE_VERSION):
            raise UpgradeError("upgraded compose tool is not usable")
        os.remove(backup)
    except Exception as e:  # noqa: BLE001 - restore the working tool
        try:
            if "tmp" in locals() and os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        try:
            os.replace(backup, path)
        except OSError:
            pass
        warning("Unable to upgrade the compose tool (%s); keeping the "
                "installed version." % e)


# Images and containers -----------------------------------------------------

def changed_images(db):
    """Images whose target version is not present in the runtime (observed
    runtime image state compared with the target tags), in sorted order."""
    changed = []
    for repo in sorted(TOOL_IMAGES):
        tag = TOOL_IMAGES[repo]
        present = proc_success([RUNTIME_BINARY, "image", "inspect",
                                "--format", "{{.Id}}", "%s:%s" % (repo, tag)])
        if not present:
            changed.append(repo)
    return changed


def pull_images(repos):
    for repo in repos:
        image = "%s:%s" % (repo, TOOL_IMAGES[repo])
        res = proc_run([RUNTIME_BINARY, "pull", image])
        if _failed(res):
            if _daemon_unreachable_text(res.stderr + "\n" + res.stdout):
                raise RuntimeUnreachable(image)
            raise UpgradeError("Unable to pull %s. Please check logs for "
                               "more details." % image)


def upgrade_global_containers(changed, steps):
    for name in sorted(GLOBAL_CONTAINERS):
        repo = GLOBAL_CONTAINERS[name]
        if repo not in changed or container_status(name) is None:
            continue
        backup = name + "-backup"
        image = "%s:%s" % (repo, TOOL_IMAGES[repo])
        steps.run("rename %s" % name,
                  lambda n=name, b=backup: _check(
                      [RUNTIME_BINARY, "rename", n, b], "rename"),
                  lambda n=name, b=backup: _check(
                      [RUNTIME_BINARY, "rename", b, n], "rename"))
        steps.run("stop %s" % backup,
                  lambda b=backup: _check([RUNTIME_BINARY, "stop", b], "stop"),
                  lambda b=backup: _check([RUNTIME_BINARY, "start", b],
                                          "start"))
        steps.run("create %s" % name,
                  lambda n=name, i=image: _check(
                      [RUNTIME_BINARY, "run", "-d", "--name", n, "--label",
                       TOOL_LABEL, "--restart", "always", i], "run"),
                  lambda n=name: _check([RUNTIME_BINARY, "rm", "-f", n],
                                        "rm"))


def remove_global_backups(changed):
    for name in sorted(GLOBAL_CONTAINERS):
        if GLOBAL_CONTAINERS[name] in changed:
            backup = name + "-backup"
            if container_status(backup) is not None:
                proc_run([RUNTIME_BINARY, "rm", "-f", backup])


def _project_images(files):
    images = set()
    for f in files:
        try:
            data = _read_yaml(f) or {}
        except ConfigError:
            continue
        services = data.get("services") if isinstance(data, dict) else None
        for svc in (services or {}).values():
            if isinstance(svc, dict) and svc.get("image"):
                images.add(str(svc["image"]).rsplit(":", 1)[0])
    return images


def upgrade_projects(db, changed, steps):
    for site in db.list_sites():
        files = compose_files()
        if not (_project_images(files) & set(changed)):
            continue
        down = compose_command(project=site) + ["down"]
        up = compose_command(project=site) + ["up", "-d"]
        steps.run("stop project %s" % site,
                  lambda c=down: _check(c, "compose down"),
                  lambda c=up: _check(c, "compose up"))
        steps.run("start project %s" % site,
                  lambda c=up: _check(c, "compose up"),
                  lambda c=down: _check(c, "compose down"))


def prune_runtime():
    """Cleanup only: failures are not fatal."""
    for cmd in ([RUNTIME_BINARY, "image", "prune", "-af", "--filter",
                 "label=%s" % TOOL_LABEL],
                [RUNTIME_BINARY, "network", "prune", "-f", "--filter",
                 "label=%s" % TOOL_LABEL]):
        res = proc_run(cmd)
        if res.return_code != 0:
            log_entry("Warning", "Cleanup failed: %s" % " ".join(cmd))
            debug("Cleanup failed: %s" % " ".join(cmd), "upgrade")


# Orchestration -------------------------------------------------------------

def _upgrade_failed(steps, msg):
    steps.rollback()
    if msg:
        error(msg)
    error_exit(UPGRADE_ERR)


def run_upgrade(db, params=None):
    """Run migrations and container upgrades when the version changed."""
    if db is None or db.conn is None:
        return
    stored = db.get_option(VERSION_OPTION)
    if stored == VERSION and not is_nightly():
        return
    CURRENT_PARAMS.update(params or {})
    # A missing recorded version (first run) is a version change too; there
    # are no containers from a previous version to replace then.
    fresh = stored is False
    if not check_disk_space():
        error_exit(DISK_SPACE_ERR)

    steps = RevertableSteps()
    changed = []
    images_observed = False
    try:
        run_migration_batch("db", db, steps)
        run_migration_batch("container", db, steps)
        # Image state can only be observed (and images pulled) when the
        # runtime is reachable; otherwise the image phase is skipped and
        # image versions are left unrecorded for a later run.
        images_observed = False
        if runtime_reachable():
            upgrade_compose_tool()
            changed = changed_images(db)
            try:
                pull_images(changed)
                images_observed = True
            except RuntimeUnreachable:
                changed = []
            if images_observed and not fresh:
                upgrade_global_containers(changed, steps)
                upgrade_projects(db, changed, steps)
    except UpgradeError as e:
        _upgrade_failed(steps, str(e))
    except Exception as e:  # noqa: BLE001
        _upgrade_failed(steps, "Upgrade failed: %s" % e)

    if not fresh and images_observed:
        remove_global_backups(changed)
    if images_observed:
        for repo in sorted(TOOL_IMAGES):
            db.set_option(IMAGE_OPTION_PREFIX + repo, TOOL_IMAGES[repo])
    db.set_option(VERSION_OPTION, VERSION)
    if changed:
        prune_runtime()
    if fresh:
        first_run_message()


# --------------------------------------------------------------------------
# System requirements, first run, version checks and CLI management
# --------------------------------------------------------------------------

EXEMPT_FAMILIES = ("cli", "config", "help")
MIN_PYTHON_VERSION = (3, 8)
RUNTIME_CHECK_ATTEMPTS = 3
RUNTIME_CHECK_BACKOFF = 1.0          # seconds, doubled after each attempt
FALLBACK_RUNTIME = "docker"
RELEASES_URL = "https://api.github.com/repos/appctl/appctl/releases"
NIGHTLY_URL = "https://appctl.example.com/nightly/version.json"
LAST_UPDATE_CHECK_OPTION = "last_update_check"
UPDATE_CHECK_CACHE_OPTION = "update_check_cache"
MACOS_UPDATE_ERR = ("Self-update is not available. Please use your system "
                    "package manager to update.")
MACOS_RUNTIME_HINT = ("Install it with your system package manager, e.g. "
                      "'brew install --cask docker'.")
MACOS_RUNTIME_SETUP = ("Container runtime configuration: open the container "
                       "runtime application, allow at least 2 CPUs and 4GB "
                       "of memory, and share your projects directory with "
                       "it.")
# Commands whose output is machine-readable or consumed by the shell: the
# first-run message never goes to their STDOUT.
MACHINE_COMMANDS = {"cli version", "cli cmd-dump", "cli param-dump",
                    "cli completions", "cli alias", "cli aliases",
                    "cli check-update", "cli update", "site config"}
SILENT_COMMANDS = {"cli has-command", "cli completions"}
FIRST_RUN = {"route": "stdout"}


def is_macos():
    return sys.platform == "darwin"


def is_nightly(version=VERSION):
    return "nightly" in str(version).lower()


def resolve_runtime_bin():
    """APPCTL_RUNTIME_BIN, APPCTL_RUNTIME_BIN_USED, system default (PATH),
    then the fallback command name."""
    import shutil
    for var in ("APPCTL_RUNTIME_BIN", "APPCTL_RUNTIME_BIN_USED"):
        v = os.environ.get(var)
        if v:
            return v
    found = shutil.which(FALLBACK_RUNTIME)
    if found:
        return found
    return FALLBACK_RUNTIME


def version_key(text):
    """Semantic version sort key (pre-releases sort before releases)."""
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?(?:-([0-9A-Za-z.\-]+))?",
                  str(text or ""))
    if not m:
        return None
    core = tuple(int(x or 0) for x in m.groups()[:3])
    pre = m.group(4)
    if pre is None:
        return core + ((1,),)
    parts = tuple((0, int(p), "") if p.isdigit() else (1, 0, p)
                  for p in pre.split("."))
    return core + ((0,) + parts,)


def compare_versions(a, b):
    ka, kb = version_key(a), version_key(b)
    if ka is None or kb is None:
        return 0
    return (ka > kb) - (ka < kb)


_RUNTIME_PROBES = (["--version"], ["info", "--format", "{{.ServerVersion}}"])


def _runtime_responsive(attempt=0):
    """One responsiveness probe. Attempts alternate between the client
    version query and a daemon query: some runtime clients only answer one
    of them."""
    cmd = _RUNTIME_PROBES[attempt % len(_RUNTIME_PROBES)]
    res = proc_run([RUNTIME_BINARY] + cmd)
    return not _failed(res)


def _compose_version_output():
    """Return (installed, version_text)."""
    import shutil
    if shutil.which(COMPOSE_BINARY):
        res = proc_run([COMPOSE_BINARY, "version", "--short"])
        if not _failed(res):
            return True, res.stdout
    res = proc_run([RUNTIME_BINARY, "compose", "version", "--short"])
    if not _failed(res):
        return True, res.stdout
    return False, ""


_SYSREQ_DONE = []


def check_system_requirements():
    """Validate the host environment (once per invocation); exit 1 on
    failure."""
    if _SYSREQ_DONE:
        return
    if sys.version_info[:2] < MIN_PYTHON_VERSION:
        error_exit("Python %s or newer is required (found %s)."
                   % (".".join(map(str, MIN_PYTHON_VERSION)),
                      sys.version.split()[0]))
    if not runtime_installed():
        msg = RUNTIME_MISSING
        if is_macos():
            msg += " " + MACOS_RUNTIME_HINT
        error_exit(msg)
    delay = RUNTIME_CHECK_BACKOFF
    for attempt in range(RUNTIME_CHECK_ATTEMPTS):
        if _runtime_responsive(attempt):
            break
        if attempt + 1 < RUNTIME_CHECK_ATTEMPTS:
            debug("Container runtime not responding, retrying in %.1fs"
                  % delay, "bootstrap")
            time.sleep(delay)
            delay *= 2
    else:
        msg = ("Container runtime is not running or not responding. Please "
               "make sure the container runtime is installed and running.")
        if is_macos():
            msg += " " + MACOS_RUNTIME_HINT
        error_exit(msg)
    installed, text = _compose_version_output()
    if not installed:
        error_exit("Compose tool is not installed. Please install compose "
                   "%s or newer." % MIN_COMPOSE_VERSION)
    found = version_key(text)
    if found is not None and compare_versions(text, MIN_COMPOSE_VERSION) < 0:
        error_exit("Compose tool version %s is below the minimum required "
                   "version %s. Please upgrade it."
                   % (".".join(map(str, found[:3])), MIN_COMPOSE_VERSION))
    _RUNTIME_CHECKED.append(True)
    _SYSREQ_DONE.append(True)


def first_run_message():
    route = FIRST_RUN["route"]
    if route is None or STATE.quiet:
        return
    lines = [colorize_prefix("Success:")
             + " appctl has been set up successfully."]
    if is_macos():
        lines.append(MACOS_RUNTIME_SETUP)
    if route == "defer":
        # Printed on STDOUT once the command's own payload is complete.
        FIRST_RUN["pending"] = lines
        return
    stream = sys.stdout if route == "stdout" else sys.stderr
    for line in lines:
        stream.write(line + "\n")
    stream.flush()


def startup_version_check(db, family, command):
    """Compare the binary version with the stored version. Returns False when
    the upgrade must not run (binary older than the store)."""
    if db is None or db.conn is None:
        return True
    stored = db.get_option(VERSION_OPTION)
    if not stored or is_nightly() or is_nightly(stored):
        return True
    if compare_versions(VERSION, stored) >= 0:
        return True
    if family == "cli":
        if command not in SILENT_COMMANDS:
            warning("appctl %s is older than the recorded version %s. "
                    "Please update appctl." % (VERSION, stored))
        return False
    error_exit("appctl %s is older than the recorded version %s. Please "
               "update appctl to the latest version (appctl cli update)."
               % (VERSION, stored))
    return False


def _binary_writable():
    path = os.path.abspath(sys.argv[0] or __file__)
    return os.path.exists(path) and os.access(path, os.W_OK)


def auto_check_update(db):
    """Periodic update check (interactive terminals, writable binary)."""
    if os.environ.get("APPCTL_DISABLE_AUTO_CHECK_UPDATE"):
        return
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            return
    except (AttributeError, ValueError):
        return
    if not _binary_writable() or db is None or db.conn is None:
        return
    try:
        days = int(os.environ.get("APPCTL_AUTO_CHECK_UPDATE_DAYS", "1"))
    except ValueError:
        days = 1
    now = int(time.time())
    last = db.get_option(LAST_UPDATE_CHECK_OPTION)
    try:
        last = int(last) if last else None
    except ValueError:
        last = None
    if last is not None and (now - last) // 86400 < days:
        return
    db.set_option(LAST_UPDATE_CHECK_OPTION, str(now))
    try:
        updates = fetch_updates()
    except UpdateError:
        return
    db.set_option(UPDATE_CHECK_CACHE_OPTION, json.dumps(updates))
    if updates:
        info("A new version of appctl is available. Updating...")
        try:
            perform_update(updates[0]["version"], updates[0]["package_url"],
                           assume_yes=False)
        except SystemExit:
            pass


# Updates --------------------------------------------------------------------

class UpdateError(Exception):
    pass


def _http_get(url):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "appctl"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.read()
    except Exception as e:  # noqa: BLE001
        raise UpdateError("Failed to get the latest versions (%s)." % e)


def update_type(new, current=VERSION):
    a, b = version_key(new), version_key(current)
    if a is None or b is None or a <= b:
        return None
    if a[0] != b[0]:
        return "major"
    if a[1] != b[1]:
        return "minor"
    return "patch"


def fetch_updates(kind=None):
    """Newer versions, newest first, as dicts version/update_type/package_url."""
    if is_nightly():
        data = json.loads(_http_get(NIGHTLY_URL).decode() or "{}")
        version = data.get("version")
        url = data.get("package_url") or data.get("url") or ""
        if version and version != VERSION:
            return [{"version": version, "update_type": "nightly",
                     "package_url": url}]
        return []
    try:
        releases = json.loads(_http_get(RELEASES_URL).decode() or "[]")
    except ValueError as e:
        raise UpdateError("Invalid releases data: %s" % e)
    updates = []
    for rel in releases if isinstance(releases, list) else []:
        if rel.get("prerelease") or rel.get("draft"):
            continue
        version = str(rel.get("tag_name", "")).lstrip("v")
        t = update_type(version)
        if t is None or (kind and t != kind):
            continue
        url = ""
        for asset in rel.get("assets") or []:
            name = asset.get("name", "")
            if name.endswith((".zip", ".tar.gz", ".pyz")):
                url = asset.get("browser_download_url", "")
                break
        updates.append({"version": version, "update_type": t,
                        "package_url": url})
    updates.sort(key=lambda u: version_key(u["version"]), reverse=True)
    return updates


def _last_filter(argv):
    kind = None
    for a in argv:
        if a in ("--patch", "--minor", "--major"):
            kind = a[2:]
    return kind


def cmd_cli_check_update(ctx, positional, pos_values, assoc):
    kind = _last_filter(ctx.get("argv") or sys.argv[1:])
    try:
        updates = fetch_updates(kind)
    except UpdateError as e:
        debug(str(e), "updates")
        updates = []
    fmt = assoc.get("format") or "table"
    if not updates and fmt == "table" and not assoc.get("field"):
        if kind:
            success("appctl is at the latest %s version." % kind)
        else:
            success("appctl is at the latest version.")
        return 0
    format_items(updates, ["version", "update_type", "package_url"], assoc)
    return 0


def _validate_update(path):
    """A downloaded update must be a usable appctl distribution."""
    import subprocess
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        raise UpdateError("The downloaded update is empty.")
    try:
        p = subprocess.run([sys.executable, path, "cli", "version"],
                           capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL,
                           env=dict(os.environ, APPCTL_COMPLETION="1"))
    except Exception as e:  # noqa: BLE001
        raise UpdateError("The downloaded update could not be run: %s" % e)
    if p.returncode != 0 or "appctl" not in p.stdout:
        raise UpdateError("The downloaded update failed validation.")
    return p.stdout.strip()


def perform_update(version, url, assume_yes):
    import shutil
    import tempfile
    if not url:
        error_exit("No package available for version %s." % version)
    if not confirm("You have version %s. Would you like to update to %s?"
                   % (VERSION, version), {"yes": assume_yes}):
        return 1
    target = os.path.abspath(sys.argv[0] or __file__)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(target))
    os.close(fd)
    try:
        data = _http_get(url)
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o755)
        _validate_update(tmp)
        backup = target + ".appctl-old"
        shutil.copy2(target, backup)
        os.replace(tmp, target)
        os.remove(backup)
    except UpdateError as e:
        if os.path.exists(tmp):
            os.remove(tmp)
        error_exit(str(e))
    except OSError as e:
        if os.path.exists(tmp):
            os.remove(tmp)
        error_exit("Unable to install the update: %s" % e)
    success("Updated AppCtl to %s." % version)
    return 0


def cmd_cli_update_v2(ctx, positional, pos_values, assoc):
    if assoc.get("archive") not in (None, True, ""):
        return cmd_cli_update(ctx, positional, pos_values, assoc)
    if is_macos():
        error_exit(MACOS_UPDATE_ERR)
    get_cache().clean()
    version = url = None
    lookup_error = None
    try:
        if assoc.get("nightly"):
            data = json.loads(_http_get(NIGHTLY_URL).decode() or "{}")
            version = data.get("version")
            url = data.get("package_url") or data.get("url") or ""
            if not version:
                raise UpdateError("Unable to determine the latest nightly "
                                  "build.")
        else:
            updates = fetch_updates() if not is_nightly() else []
            if assoc.get("stable") and is_nightly():
                rel = json.loads(_http_get(RELEASES_URL).decode() or "[]")
                stable = [r for r in rel if not r.get("prerelease")]
                updates = [{"version": str(stable[0]["tag_name"]).lstrip("v"),
                            "package_url": (stable[0].get("assets") or [{}])[0]
                            .get("browser_download_url", "")}] if stable else []
            if not updates:
                success("appctl is at the latest version.")
                return 0
            version, url = updates[0]["version"], updates[0]["package_url"]
    except (UpdateError, ValueError, KeyError, TypeError, AttributeError) as e:
        lookup_error = str(e) or "Failed to get the latest versions."
    if lookup_error is not None:
        # The confirmation is still required before anything is attempted.
        if not confirm("You have version %s. Would you like to update to the "
                       "latest %s version?"
                       % (VERSION, "nightly" if assoc.get("nightly")
                          else "stable"), assoc):
            return 1
        error_exit(lookup_error)
    return perform_update(version, url, bool(assoc.get("yes")))


# Introspection ---------------------------------------------------------------

PARAM_DESCRIPTIONS = {
    "disabled_commands": "List of commands to disable.",
    "projects_path": "Directory where projects are stored.",
    "locale": "Locale used by the tool.",
    "cert-email": "E-mail address used for certificates.",
    "env": "Environment name.",
    "admin-email": "Administrator e-mail address.",
    "sysctl": "Kernel parameters for containers.",
    "skip-tty": "Skip TTY allocation for commands.",
    "custom-compose": "Custom compose file to use.",
    "installer_version": "Installer release channel.",
    "color": "Whether to colorize the output.",
    "debug": "Show all PHP errors and debug output.",
    "quiet": "Suppress informational messages.",
}


def _param_spec(name, current=None, with_values=False):
    runtime, file_, default, deprecated, hidden = GLOBAL_PARAMS[name]
    spec = {
        "runtime": ("=<value>" if name in GLOBAL_ASSOC else bool(runtime)),
        "file": "<value>" if file_ else False,
        "synopsis": "",
        "default": default,
        "multiple": isinstance(default, list),
        "desc": PARAM_DESCRIPTIONS.get(name, ""),
        "deprecated": bool(deprecated),
        "hidden": bool(hidden),
    }
    if with_values:
        spec["value"] = current
    return spec


def var_export(value, indent=0):
    pad = "  " * indent
    if isinstance(value, dict):
        lines = ["array ("]
        for k, v in value.items():
            key = repr(str(k)) if not isinstance(k, int) else str(k)
            lines.append("%s  %s => %s" % (pad, key.replace('"', "'"),
                                           ("\n" + pad + "  " + var_export(v, indent + 1))
                                           if isinstance(v, (dict, list)) else
                                           var_export(v, indent + 1)) + ",")
        lines.append(pad + ")")
        return "\n".join(lines)
    if isinstance(value, list):
        return var_export({i: v for i, v in enumerate(value)}, indent)
    if value is None:
        return "NULL"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return repr(value)
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


def cmd_cli_param_dump(ctx, positional, pos_values, assoc):
    params = ctx.get("params") or {}
    with_values = bool(assoc.get("with-values"))
    data = {n: _param_spec(n, params.get(n), with_values)
            for n in sorted(GLOBAL_PARAMS)}
    fmt = assoc.get("format") or "json"
    if fmt == "json":
        out(json.dumps(data))
    elif fmt == "var_export":
        import pprint
        out(pprint.pformat(data, sort_dicts=False))
    else:
        error_exit("Invalid format: %s." % fmt)
    return 0


def _dump_command(cmd):
    node = {"name": cmd.name, "description": cmd.shortdesc,
            "longdesc": cmd.longdesc,
            "subcommands": [_dump_command(c) for c in
                            sorted(cmd.children.values(), key=lambda c: c.name)]}
    if not cmd.children or cmd.handler is not None:
        node["synopsis"] = cmd.synopsis
    return node


def cmd_cli_cmd_dump(ctx, positional, pos_values, assoc):
    # The registered commands themselves (no synthetic root entry), sorted
    # by full command path.
    out(json.dumps(_dump_command(ROOT), sort_keys=True))
    return 0


def lookup_command(words):
    node = ROOT
    for w in words:
        child = node.find_child(w)
        if child is None:
            return None
        node = child
    return node if node is not ROOT else None


def cmd_cli_has_command(ctx, positional, pos_values, assoc):
    names = pos_values.get("command_name") or []
    if isinstance(names, str):
        names = [names]
    words = " ".join(names).split()
    return 0 if words and lookup_command(words) is not None else 1


def cmd_cli_aliases(ctx, positional, pos_values, assoc):
    aliases = ctx["aliases"]
    names = sorted((n for n in aliases if n in ctx["explicit_aliases"]),
                   key=lambda s: (s.lower(), s))
    data = {n: aliases[n] for n in names}
    fmt = assoc.get("format") or "yaml"
    if fmt == "json":
        out(json.dumps(data))
    elif fmt == "yaml":
        if data:
            sys.stdout.write(_yaml().safe_dump(data, default_flow_style=False,
                                               sort_keys=False))
    else:
        error_exit("Invalid format: %s." % fmt)
    return 0


def cmd_cli_info_v2(ctx, positional, pos_values, assoc):
    import platform
    import shutil
    fmt = assoc.get("format", "list")
    pyver = sys.version.split()[0]
    if sys.executable:
        res = proc_run([sys.executable, "-c",
                        "import platform; print(platform.python_version())"])
        if res.return_code == 0 and res.stdout.strip():
            pyver = res.stdout.strip()
    pkgs = packages_dir()
    runtime_path = shutil.which(RUNTIME_BINARY)
    rows = [
        ("os", "OS", "%s %s %s" % (platform.system(), platform.release(),
                                   platform.machine())),
        ("shell", "Shell", os.environ.get("SHELL") or None),
        ("python_binary", "Python binary", sys.executable),
        ("python_version", "Python version", pyver),
        ("runtime_binary", "Runtime binary", RUNTIME_BINARY),
        ("runtime_path", "Runtime path", runtime_path),
        ("root_dir", "appctl root dir", root_dir()),
        ("packages_dir", "appctl packages dir",
         pkgs if os.path.isdir(pkgs) else None),
        ("global_config_path", "appctl global config", global_config_path()),
        ("project_config_path", "appctl project config",
         find_project_config(os.getcwd())),
        ("strict_args_mode", "appctl strict args mode",
         "on" if os.environ.get("APPCTL_STRICT_ARGS_MODE") else "off"),
        ("version", "appctl version", VERSION),
    ]
    if fmt == "json":
        out(json.dumps({k: v for k, _, v in rows}))
    else:
        for _, label, v in rows:
            out("%s: %s" % (label, "" if v is None else str(v)))
    return 0


# Self-uninstall --------------------------------------------------------------

def _list_ids(cmd):
    res = proc_run(cmd)
    if _failed(res):
        return []
    return [l.strip() for l in res.stdout.splitlines() if l.strip()]


def cmd_cli_self_uninstall(ctx, positional, pos_values, assoc):
    import shutil
    check_system_requirements()
    if not confirm("Are you sure you want to remove appctl and all its "
                   "sites, containers, volumes, networks and images?", assoc):
        return 1
    label = "label=" + TOOL_LABEL
    ids = _list_ids([RUNTIME_BINARY, "ps", "-aq", "--filter", label])
    if ids:
        proc_run([RUNTIME_BINARY, "rm", "-f"] + ids)
    ids = _list_ids([RUNTIME_BINARY, "network", "ls", "-q", "--filter", label])
    if ids:
        proc_run([RUNTIME_BINARY, "network", "rm"] + ids)
    ids = _list_ids([RUNTIME_BINARY, "volume", "ls", "-q", "--filter", label])
    if ids:
        proc_run([RUNTIME_BINARY, "volume", "rm", "-f"] + ids)
    ids = _list_ids([RUNTIME_BINARY, "images", "-q", "--filter", label])
    for repo in sorted(TOOL_IMAGES):
        ids += _list_ids([RUNTIME_BINARY, "images", "-q", repo])
    ids = sorted(set(ids))
    if ids:
        proc_run([RUNTIME_BINARY, "rmi", "-f"] + ids)
    # Project directories.
    sites = []
    if _DB is not None and _DB.conn is not None:
        try:
            sites = _DB.conn.execute("SELECT site_url FROM sites").fetchall()
        except Exception:  # noqa: BLE001
            sites = []
    base = (ctx.get("params") or {}).get("projects_path")
    if base:
        for (site,) in sites:
            d = os.path.join(os.path.expanduser(str(base)), site)
            if os.path.isdir(d):
                shutil.rmtree(d, ignore_errors=True)
    if _DB is not None:
        _DB.close()
    STATE.log_enabled = False
    shutil.rmtree(root_dir(), ignore_errors=True)
    # Archive mode: the program runs from a zip archive (e.g. .pyz).
    import zipfile
    binary = os.path.abspath(sys.argv[0] or "")
    if os.path.isfile(binary) and zipfile.is_zipfile(binary):
        try:
            os.remove(binary)
        except OSError as e:
            warning("Unable to remove %s: %s" % (binary, e))
    success("Uninstalled appctl.")
    return 0


# Tab completion --------------------------------------------------------------

def _completion_words(line):
    import shlex
    try:
        words = shlex.split(line)
    except ValueError:
        words = line.split()
    if line and line[-1].isspace():
        words.append("")
    elif not words:
        words = [""]
    return words


def _flag_suggestions(cmd, used):
    out_ = {}
    for spec in cmd.specs:
        if spec["type"] == "assoc":
            out_["--%s=" % spec["name"]] = "<%s>" % spec["value"]
        elif spec["type"] == "flag":
            out_["--%s" % spec["name"]] = ""
            if spec.get("negatable"):
                out_["--no-%s" % spec["name"]] = ""
    for k in list(out_):
        base = k.rstrip("=")
        if base in used:
            del out_[k]
    return out_


def completions(line, point, aliases):
    words = _completion_words(line[:point])
    current = words[-1]
    words = words[1:-1]  # drop the program name and the current word
    node = ROOT
    used = set()
    for w in words:
        if w.startswith("--"):
            used.add(w.split("=", 1)[0])
            continue
        if w.startswith("@") and node is ROOT:
            continue
        child = node.find_child(w)
        if child is not None:
            node = child
    items = {}
    for c in node.sorted_children():
        items[c.name] = c.shortdesc
    if node is ROOT:
        for a in aliases:
            items[a] = "Alias"
    if node is not ROOT and node.handler is not None:
        if not current.startswith("-") and any(
                s["type"] == "positional" for s in node.specs) \
                and not node.children:
            items["<file>"] = "File"
        items.update(_flag_suggestions(node, used))
    return sorted(((k, v) for k, v in items.items() if k.startswith(current)),
                  key=lambda kv: kv[0])


def cmd_cli_completions(ctx, positional, pos_values, assoc):
    STATE.log_enabled = False
    line = str(assoc.get("line") or "")
    try:
        point = int(assoc.get("point"))
    except (TypeError, ValueError):
        point = len(line)
    point = max(0, min(point, len(line)))
    shell = assoc.get("shell") or "bash"
    if shell not in ("bash", "zsh"):
        error_exit("Invalid shell: %s. Supported: bash, zsh." % shell)
    for name, desc in completions(line, point, ctx.get("aliases") or {}):
        if shell == "zsh":
            out("%s:%s" % (name.replace(":", "\\:"), desc or name))
        else:
            out(name)
    return 0


register("cli info", "Print various details about the appctl environment.",
         "[--format=<format>]", cmd_cli_info_v2, defaults={"format": "list"})
register("cli update", "Update appctl to the latest release.",
         "[--archive=<archive>] [--path=<path>] [--stable] [--nightly] "
         "[--yes]", cmd_cli_update_v2)
register("cli check-update", "Check for appctl updates.",
         "[--patch] [--minor] [--major] [--format=<format>] "
         "[--field=<field>] [--fields=<fields>]", cmd_cli_check_update)
register("cli param-dump", "Dump the list of global parameters.",
         "[--with-values] [--format=<format>]", cmd_cli_param_dump)
register("cli cmd-dump", "Dump the list of installed commands as JSON.",
         "", cmd_cli_cmd_dump)
register("cli has-command", "Detect if a command exists.",
         "<command_name>...", cmd_cli_has_command)
register("cli self-uninstall", "Remove appctl and all its resources.",
         "[--yes]", cmd_cli_self_uninstall)
register("cli alias", "Retrieve, list, and inspect aliases.",
         "[--format=<format>]", cmd_cli_aliases)
register("cli aliases", "List available aliases.",
         "[--format=<format>]", cmd_cli_aliases)
register("cli completions", "Generate tab completion strings.",
         "--line=<line> --point=<point> [--shell=<shell>]",
         cmd_cli_completions)


def rewrite(args):
    if args and args[0] == "--version":
        return ["cli", "version"] + args[1:]
    if "--help" in args:
        rest = [a for a in args if a != "--help"]
        return ["help"] + rest
    return args


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    strict = bool(os.environ.get("APPCTL_STRICT_ARGS_MODE"))

    # Alias token: first non-option token starting with '@'.
    alias_name = None
    for i, a in enumerate(args):
        if a.startswith("--"):
            continue
        if a.startswith("@"):
            alias_name = a
            args = args[:i] + args[i + 1:]
        break

    args = rewrite(args)
    args, globs = extract_globals(args, strict)
    args = rewrite(args)

    raw_args = list(sys.argv[1:] if argv is None else argv)
    if (os.environ.get("APPCTL_COMPLETION") or os.environ.get("COMP_LINE")
            or args[:2] == ["cli", "completions"]):
        STATE.log_enabled = False
    if "color" in globs:
        STATE.color = resolve_color(globs["color"])
    if globs.get("quiet"):
        STATE.quiet = True
    log_start(raw_args)
    RUNTIME_GLOBALS.clear()
    RUNTIME_GLOBALS.update({k: v for k, v in globs.items()
                            if k in GLOBAL_FLAGS or k in GLOBAL_VALUED})

    for name in sorted(globs):
        if name in DEPRECATED_PARAMS:
            warning("The --%s global parameter is deprecated." % name)

    try:
        params, aliases = load_config(globs)
    except ConfigError as e:
        error_exit(str(e))

    # Initialize the persistent store up front. A failure is fatal when the
    # root directory was explicitly configured; otherwise it is reported on
    # the first command that actually needs the store.
    get_db(fatal=bool(os.environ.get("APPCTL_ROOT_DIR")))

    STATE.color = resolve_color(params.get("color", "auto"))
    STATE.quiet = bool(params.get("quiet"))
    dbg = params.get("debug")
    if dbg is True or dbg == "" or (isinstance(dbg, str)
                                     and dbg.lower() in ("true", "1", "all")):
        STATE.debug = True
    elif dbg:
        STATE.debug = str(dbg)
    else:
        STATE.debug = False

    debug("Global config path: %s" % global_config_path(), "bootstrap")
    debug("Project config: %s" % (find_project_config(os.getcwd()) or "none"),
          "bootstrap")
    debug("Arguments: %s" % " ".join(args), "bootstrap")

    global RUNTIME_BINARY
    RUNTIME_BINARY = resolve_runtime_bin()
    cmd_words = []
    walk_node = ROOT
    for tok in split_args(args)[0]:
        child = walk_node.find_child(tok)
        if child is None:
            break
        walk_node = child
        cmd_words.append(child.name)
    command_path = " ".join(cmd_words)
    family = cmd_words[0] if cmd_words else ""
    if alias_name is not None or family == "help" or not split_args(args)[0] or (
            command_path in MACHINE_COMMANDS or any(
            a.startswith(("--format=", "--field=", "--fields="))
            and a.split("=", 1)[1] not in ("table", "list") for a in args)):
        FIRST_RUN["route"] = "stderr"
    if command_path in SILENT_COMMANDS or command_path == "cli version":
        FIRST_RUN["route"] = None
    elif command_path == "cli info" and FIRST_RUN["route"] == "stdout":
        FIRST_RUN["route"] = "defer"

    if not (os.environ.get("APPCTL_COMPLETION") or os.environ.get("COMP_LINE")
            or args[:2] == ["cli", "completions"]):
        upgrade = startup_version_check(_DB, family, command_path)
        # Host requirements are validated before anything else touches the
        # container runtime (first-run setup / upgrade included).
        if (alias_name is None and family and family not in EXEMPT_FAMILIES
                and walk_node.handler is not None):
            check_system_requirements()
        if upgrade:
            run_upgrade(_DB, params)
        if command_path not in SILENT_COMMANDS:
            auto_check_update(_DB)

    if alias_name is not None:
        raw = list(sys.argv[1:] if argv is None else argv)
        raw.remove(alias_name)
        return run_aliases(alias_name, aliases, raw)

    disabled = params.get("disabled_commands") or []
    if not isinstance(disabled, list):
        disabled = [disabled]
    disabled = {" ".join(str(d).split()) for d in disabled}

    positional, assoc_list = split_args(args)
    if not positional:
        if assoc_list:
            # Flags without a command: validate against help's synopsis.
            validate(ROOT.children["help"], [], assoc_list)
        print_root_help()
        return 0

    node = ROOT
    i = 0
    while i < len(positional):
        child = node.find_child(positional[i])
        if child is None:
            break
        node = child
        i += 1
    remaining = positional[i:]

    if node is ROOT:
        unknown_command(ROOT, positional[0])

    walk = node
    while walk is not None and walk is not ROOT:
        if walk.path in disabled:
            error_exit("The '%s' command has been disabled." % walk.path)
        walk = walk.parent

    if node.handler is None:
        if remaining:
            unknown_command(node, remaining[0])
        print_parent_usage(node)
        return 0

    if node.children and remaining and not any(
            s["type"] == "positional" for s in node.specs):
        unknown_command(node, remaining[0])

    pos, pos_values, assoc = validate(node, remaining, assoc_list)
    ctx = {"globals": globs, "strict": strict, "aliases": aliases,
           "explicit_aliases": set(EXPLICIT_ALIASES), "params": params,
           "argv": args}
    if node.path.split()[0] not in EXEMPT_FAMILIES:
        check_system_requirements()
    debug("Running command: %s" % node.path, "commands")
    probe_runtime()
    rc = node.handler(ctx, pos, pos_values, assoc) or 0
    pending = FIRST_RUN.pop("pending", None)
    if pending:
        for line in pending:
            out(line)
    return rc


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(1)
