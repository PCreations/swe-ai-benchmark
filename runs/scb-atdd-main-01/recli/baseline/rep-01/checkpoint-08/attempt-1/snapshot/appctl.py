#!/usr/bin/env python3
"""appctl - hierarchical command-line dispatcher."""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys

import appctl_config
import appctl_db
import appctl_docker
import appctl_process
import appctl_system
import appctl_upgrade
import appctl_output as out

VERSION = "1.0.0"
BIN = "appctl"

# Global configuration parameters.
#   runtime: synopsis token when usable as a runtime flag (False otherwise)
#   file:    whether the parameter may be set from a config file
CONFIG_SPEC = {
    "path": dict(runtime="--path=<path>", file=True, desc="Path to the application files."),
    "url": dict(runtime="--url=<url>", file=True, desc="Pretend request came from given URL."),
    "ssh": dict(runtime="--ssh=[<scheme>:][<user>@]<host|container>[:<port>][<path>]", file=True, desc="Perform operation against a remote server over SSH."),
    "http": dict(runtime="--http=<http>", file=True, desc="Perform operation against a remote installation over HTTP."),
    "blog": dict(runtime="--blog=<url>", file=False, desc="Deprecated. Use --url instead.", deprecated=True, hidden=True),
    "user": dict(runtime="--user=<id|login|email>", file=True, desc="Set the user for the command."),
    "skip-plugins": dict(runtime="--skip-plugins[=<plugins>]", file=True, desc="Skip loading all plugins, or a comma-separated list of plugins."),
    "skip-themes": dict(runtime="--skip-themes[=<themes>]", file=True, desc="Skip loading all themes, or a comma-separated list of themes."),
    "skip-packages": dict(runtime="--skip-packages", file=True, desc="Skip loading all installed packages."),
    "require": dict(runtime="--require=<path>", file=True, multiple=True, desc="Load PHP file before running the command (may be used more than once)."),
    "exec": dict(runtime="--exec=<code>", file=True, multiple=True, desc="Execute code before running the command (may be used more than once)."),
    "context": dict(runtime="--context=<context>", file=True, desc="Load the application in a given context."),
    "color": dict(runtime="--[no-]color", file=True, default="auto", desc="Whether to colorize the output."),
    "debug": dict(runtime="--debug[=<group>]", file=False, default=False, desc="Show all errors and debug messages; optionally filter by group."),
    "prompt": dict(runtime="--prompt[=<assoc>]", file=False, desc="Prompt the user to enter values for all command arguments, or a subset."),
    "quiet": dict(runtime="--quiet", file=False, default=False, desc="Suppress informational messages."),
    "disabled_commands": dict(runtime=False, file=True, default=[], multiple=True, desc="List of commands to disable."),
    "projects_path": dict(runtime=False, file=True, desc="Path where projects are stored."),
    "locale": dict(runtime=False, file=True, default="en_US", desc="Locale to use."),
    "cert-email": dict(runtime=False, file=True, desc="Email address used for certificates."),
    "env": dict(runtime=False, file=True, desc="Environment variables."),
    "admin-email": dict(runtime=False, file=True, desc="Administrator email address."),
    "sysctl": dict(runtime=False, file=True, desc="Kernel parameters to apply."),
    "skip-tty": dict(runtime=False, file=True, default=False, desc="Do not allocate a TTY for remote commands."),
    "custom-compose": dict(runtime=False, file=True, desc="Custom compose file."),
    "installer_version": dict(runtime=False, file=True, default="stable", desc="Installer version channel."),
}

# Runtime-capable global parameters: name -> (synopsis token, description)
GLOBAL_PARAMS = {k: (v["runtime"], v["desc"]) for k, v in CONFIG_SPEC.items() if v["runtime"]}
HELP_GLOBAL_PARAMS = [(v["runtime"], v["desc"]) for v in CONFIG_SPEC.values()
                      if v["runtime"] and not v.get("hidden")]


# Curated synonyms: typed name -> canonical name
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
    "trash": "delete",
    "v": "version",
    "ver": "version",
    "add": "create",
    "ls": "list",
    "rm": "delete",
}


class AppctlExit(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class SynopsisError(Exception):
    pass


def error(msg, code=1, sensitive=False):
    """Print `Error: <msg>` to STDERR, log it (unless sensitive) and exit."""
    if isinstance(msg, (list, tuple)):
        out.write_error_box(msg, sensitive=sensitive)
    else:
        out.write_error(msg, sensitive=sensitive)
    raise AppctlExit(1 if code is None else code)


def error_multi_line(lines, code=1, sensitive=False):
    out.write_error_box(list(lines), sensitive=sensitive)
    raise AppctlExit(1 if code is None else code)


def success(msg):
    out.success(msg)


def warning(msg):
    out.warning(msg)


def log(msg, sensitive=False, redacted=None):
    """Informational message: STDOUT + log file, suppressed by --quiet."""
    out.info(msg, sensitive=sensitive, redacted=redacted)


def debug(msg, group=None, log_message=None):
    out.debug(msg, group=group, log_message=log_message)


def line(msg=""):
    sys.stdout.write("%s\n" % msg)


def format_items(assoc, items, fields, prefix=None, all_fields=None, id_field=None):
    f = out.Formatter(assoc, fields, prefix=prefix, all_fields=all_fields, id_field=id_field)
    try:
        text = f.render_items(items)
    except out.FormatError as e:
        error(str(e))
    if text != "":
        line(text)


def format_item(assoc, item, fields, prefix=None, all_fields=None, id_field=None):
    f = out.Formatter(assoc, fields, prefix=prefix, all_fields=all_fields, id_field=id_field)
    try:
        text = f.render_item(item)
    except out.FormatError as e:
        error(str(e))
    if text != "":
        line(text)


# ---------------------------------------------------------------------------
# Synopsis parsing
# ---------------------------------------------------------------------------

_NAME = r"[a-zA-Z0-9_-]+"
RE_POSITIONAL = re.compile(r"^<([a-zA-Z0-9_|-]+)>$")
RE_ASSOC = re.compile(r"^--(%s)=<(%s)>$" % (_NAME, r"[a-zA-Z0-9_|-]+"))
RE_ASSOC_OPTVAL = re.compile(r"^--(%s)\[=<(%s)>\]$" % (_NAME, r"[a-zA-Z0-9_|-]+"))
RE_FLAG = re.compile(r"^--(\[no-\])?(%s)$" % _NAME)
RE_GENERIC = re.compile(r"^--<field>=<value>$")


def parse_synopsis(synopsis):
    params = []
    if not synopsis:
        return params
    for raw in synopsis.split():
        token = raw
        optional = False
        repeating = False
        if token.startswith("[") and token.endswith("]") and len(token) > 2 \
                and not RE_ASSOC_OPTVAL.match(token):
            optional = True
            token = token[1:-1]
        if token.endswith("...") and len(token) > 3:
            repeating = True
            token = token[:-3]
        # Optional wrapper may also come after the "..." (e.g. "[<a>]...")
        if not optional and token.startswith("[") and token.endswith("]") \
                and not RE_ASSOC_OPTVAL.match(token):
            optional = True
            token = token[1:-1]
        p = {"token": raw, "optional": optional, "repeating": repeating}
        m = RE_POSITIONAL.match(token)
        if m:
            p.update(type="positional", name=m.group(1))
            params.append(p)
            continue
        m = RE_GENERIC.match(token)
        if m:
            p.update(type="generic", name="field")
            params.append(p)
            continue
        m = RE_ASSOC.match(token)
        if m:
            p.update(type="assoc", name=m.group(1), value=m.group(2), value_optional=False)
            params.append(p)
            continue
        m = RE_ASSOC_OPTVAL.match(token)
        if m:
            p.update(type="assoc", name=m.group(1), value=m.group(2), value_optional=True)
            params.append(p)
            continue
        m = RE_FLAG.match(token)
        if m:
            p.update(type="flag", name=m.group(2), negatable=bool(m.group(1)))
            params.append(p)
            continue
        raise SynopsisError("Invalid synopsis token: '%s'" % raw)
    return params


# ---------------------------------------------------------------------------
# Command tree
# ---------------------------------------------------------------------------

class Command:
    def __init__(self, name, parent=None, desc="", synopsis="", alias=None,
                 handler=None, defaults=None, stdin_param=None):
        self.stdin_param = stdin_param
        self.name = name
        self.parent = parent
        self.desc = desc
        self.synopsis = synopsis
        self.params = parse_synopsis(synopsis)
        self.alias = alias
        self.handler = handler
        self.defaults = dict(defaults or {})
        self.subcommands = {}

    @property
    def path(self):
        parts = []
        node = self
        while node is not None and node.parent is not None:
            parts.append(node.name)
            node = node.parent
        return " ".join(reversed(parts))

    def sorted_subcommands(self):
        return sorted(self.subcommands.values(), key=lambda c: (c.name.lower(), c.name))

    def find_subcommand(self, name):
        if name in self.subcommands:
            return self.subcommands[name]
        for sub in self.sorted_subcommands():
            if sub.alias and sub.alias == name:
                return sub
        return None

    def usage_line(self):
        s = "%s %s" % (BIN, self.path)
        if self.synopsis:
            s += " " + self.synopsis
        return s


ROOT = Command("", None, desc="Manage applications through the command-line.")


def register(path, synopsis="", desc="", alias=None, defaults=None, stdin_param=None):
    """Decorator registering a handler under a (multi-level) path."""

    def deco(fn):
        c = add_command(path, synopsis, desc, alias, fn, defaults)
        c.stdin_param = stdin_param
        return fn

    return deco


def add_command(path, synopsis="", desc="", alias=None, handler=None, defaults=None):
    parts = path.split()
    node = ROOT
    for part in parts[:-1]:
        child = node.subcommands.get(part)
        if child is None:
            child = Command(part, node)
            node.subcommands[part] = child
        node = child
    leaf_name = parts[-1]
    existing = node.subcommands.get(leaf_name)
    cmd = Command(leaf_name, node, desc=desc, synopsis=synopsis, alias=alias,
                  handler=handler, defaults=defaults)
    if existing is not None:
        cmd.subcommands = existing.subcommands
        for sub in cmd.subcommands.values():
            sub.parent = cmd
    node.subcommands[leaf_name] = cmd
    return cmd


def namespace(path, desc, alias=None):
    """Register (or describe) a command group without a direct handler."""
    parts = path.split()
    node = ROOT
    for part in parts[:-1]:
        node = node.subcommands.setdefault(part, Command(part, node))
    existing = node.subcommands.get(parts[-1])
    if existing is not None:
        existing.desc = desc
        existing.alias = alias
        return existing
    cmd = Command(parts[-1], node, desc=desc, alias=alias)
    node.subcommands[parts[-1]] = cmd
    return cmd


# ---------------------------------------------------------------------------
# Suggestions
# ---------------------------------------------------------------------------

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
        return None
    if target in SYNONYMS and SYNONYMS[target] in options:
        return SYNONYMS[target]
    best = None
    best_dist = None
    for opt in options:
        d = levenshtein(target, opt)
        if best_dist is None or d < best_dist:
            best, best_dist = opt, d
    if best_dist is not None and best_dist <= threshold:
        return best
    return None


def get_param_suggestion(target, options, threshold=2):
    options = sorted(set(options))
    best = None
    best_dist = None
    for opt in options:
        d = levenshtein(target, opt)
        if best_dist is None or d < best_dist:
            best, best_dist = opt, d
    if best_dist is not None and best_dist <= threshold:
        return best
    return None


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

def parse_argv(argv):
    """Return list of items: ('pos', value) or ('assoc', key, value)."""
    items = []
    end_of_opts = False
    for arg in argv:
        if end_of_opts:
            items.append(("pos", arg))
            continue
        if arg == "--":
            end_of_opts = True
            continue
        if arg.startswith("--") and len(arg) > 2:
            body = arg[2:]
            if "=" in body:
                key, value = body.split("=", 1)
                items.append(("assoc", key, value))
            elif body.startswith("no-") and len(body) > 3:
                items.append(("assoc", body[3:], False))
            else:
                items.append(("assoc", body, True))
        else:
            items.append(("pos", arg))
    return items


def split_runtime(items, strict):
    """Separate global runtime config from command arguments."""
    runtime = {}
    positionals = []
    assoc = []  # ordered list of (key, value)
    seen_positional = False
    for item in items:
        if item[0] == "pos":
            seen_positional = True
            positionals.append(item[1])
            continue
        key, value = item[1], item[2]
        if key in GLOBAL_PARAMS and (not strict or not seen_positional):
            if CONFIG_SPEC[key].get("multiple"):
                runtime.setdefault(key, []).append(value)
            else:
                runtime[key] = value
            continue
        assoc.append((key, value))
    return runtime, positionals, assoc


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def show_usage_and_exit(cmd):
    line("usage: %s" % cmd.usage_line())
    raise AppctlExit(1)


def validate_and_build(cmd, args, assoc_list):
    params = cmd.params
    pos_params = [p for p in params if p["type"] == "positional"]
    required_pos = [p for p in pos_params if not p["optional"]]
    has_repeating = any(p["repeating"] for p in pos_params)

    # 1. Required positionals (missing values may be supplied on STDIN).
    args = list(args)
    stdin_slot = None
    if len(args) < len(required_pos):
        stdin_slot = len(args)
    elif cmd.stdin_param and len(args) < len(pos_params):
        names = [p["name"] for p in pos_params]
        if cmd.stdin_param in names and names.index(cmd.stdin_param) == len(args):
            stdin_slot = len(args)
    if stdin_slot is not None:
        raw = out.read_stdin_value()
        if raw is not None:
            fmt = None
            for key, value in assoc_list:
                if key == "format":
                    fmt = value
            if fmt is None:
                fmt = cmd.defaults.get("format")
            if fmt == "json":
                try:
                    args.append(json.loads(raw))
                except ValueError:
                    error("Invalid JSON: %s" % raw.rstrip("\r\n"))
            else:
                args.append(raw.rstrip("\r\n"))
    if len(args) < len(required_pos):
        show_usage_and_exit(cmd)
    # Required repeating positional after optionals still needs at least one.
    # 2. Excess positionals.
    if not has_repeating and len(args) > len(pos_params):
        extra = args[len(pos_params):]
        error("Too many positional arguments: %s" % " ".join(extra))

    assoc = {}
    for key, value in assoc_list:
        assoc[key] = value

    errors = []
    assoc_params = {p["name"]: p for p in params if p["type"] in ("assoc", "flag")}
    has_generic = any(p["type"] == "generic" for p in params)

    # 3. Required associative arguments.
    for p in params:
        if p["type"] != "assoc" or p["optional"]:
            continue
        val = assoc.get(p["name"])
        if val is None or val is True or val is False or val == "":
            if p["value_optional"] and val is True:
                continue
            errors.append("missing --%s parameter" % p["name"])

    # Optional keyed parameters given without a value.
    for p in params:
        if p["type"] == "assoc" and p["optional"] and not p["value_optional"]:
            if assoc.get(p["name"]) is True:
                errors.append("--%s parameter needs a value" % p["name"])

    # 4. Unknown associative arguments.
    if not has_generic:
        reported = set()
        for key, _ in assoc_list:
            if key in assoc_params or key in reported:
                continue
            reported.add(key)
            msg = "unknown --%s parameter" % key
            sugg = get_param_suggestion(key, list(assoc_params.keys()))
            if sugg:
                msg += "\nDid you mean '--%s'?" % sugg
            errors.append(msg)

    if errors:
        error("Parameter errors:\n" + "\n".join(" " + e for e in errors))

    # Build positional mapping and apply defaults.
    positional_values = list(args)
    for p in pos_params:
        if p["name"] in cmd.defaults:
            idx = pos_params.index(p)
            if idx >= len(positional_values) and not p["repeating"]:
                # Fill gaps only when all prior positionals are present.
                if idx == len(positional_values):
                    positional_values.append(cmd.defaults[p["name"]])
    for name, default in cmd.defaults.items():
        if name in assoc_params and name not in assoc:
            assoc[name] = default
    for name, p in assoc_params.items():
        if p["type"] == "flag" and name not in assoc and name not in cmd.defaults:
            pass
    return positional_values, assoc


# ---------------------------------------------------------------------------
# Help
# ---------------------------------------------------------------------------

def format_columns(entries, indent="  "):
    if not entries:
        return []
    width = max(len(name) for name, _ in entries)
    out = []
    for name, desc in entries:
        if desc:
            out.append("%s%s  %s" % (indent, name.ljust(width), desc))
        else:
            out.append("%s%s" % (indent, name))
    return out


def render_help(cmd):
    out = []
    out.append("NAME")
    out.append("")
    out.append("  %s" % ((BIN + " " + cmd.path).strip()))
    out.append("")
    if cmd.desc:
        out.append("DESCRIPTION")
        out.append("")
        out.append("  %s" % cmd.desc)
        out.append("")
    out.append("SYNOPSIS")
    out.append("")
    if cmd.subcommands and not cmd.handler:
        out.append("  %s <command>" % (BIN + " " + cmd.path).strip())
    else:
        out.append("  %s" % cmd.usage_line())
    out.append("")
    if cmd.alias:
        out.append("ALIAS")
        out.append("")
        out.append("  %s" % cmd.alias)
        out.append("")
    if cmd.subcommands:
        out.append("SUBCOMMANDS")
        out.append("")
        out.extend(format_columns([(c.name, c.desc) for c in cmd.sorted_subcommands()]))
        out.append("")
    if cmd.params:
        out.append("OPTIONS")
        out.append("")
        for p in cmd.params:
            out.append("  %s" % p["token"])
            if p["name"] in cmd.defaults:
                d = cmd.defaults[p["name"]]
                if isinstance(d, bool):
                    d = "true" if d else "false"
                out.append("    default: %s" % d)
        out.append("")
    if cmd.parent is None:
        out.append("GLOBAL PARAMETERS")
        out.append("")
        out.extend(format_columns(HELP_GLOBAL_PARAMS))
        out.append("")
    elif cmd.subcommands and not cmd.handler:
        out.append("See '%s help %s <command>' for more information on a specific command." % (BIN, cmd.path))
        out.append("")
    sys.stdout.write("\n".join(out).rstrip("\n") + "\n")


def show_composite_usage(cmd):
    subs = cmd.sorted_subcommands()
    lines = []
    for i, sub in enumerate(subs):
        prefix = "usage: " if i == 0 else "   or: "
        lines.append(prefix + sub.usage_line() if not sub.subcommands or sub.handler
                     else prefix + "%s %s <command>" % (BIN, sub.path))
    for l in lines:
        line(l)
    line()
    line("See '%s help %s <command>' for more information on a specific command." % (BIN, cmd.path))


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------

def unknown_top(name):
    msg = "'%s' is not a registered %s command. See '%s help' for available commands." % (name, BIN, BIN)
    sugg = get_suggestion(name, ROOT.subcommands.keys())
    if sugg:
        msg += "\nDid you mean '%s'?" % sugg
    error(msg)


def unknown_sub(name, parent):
    msg = ("'%s' is not a registered subcommand of '%s'. See '%s help %s' for available subcommands."
           % (name, parent.path, BIN, parent.path))
    sugg = get_suggestion(name, parent.subcommands.keys())
    if sugg:
        msg += "\nDid you mean '%s'?" % sugg
    error(msg)


def check_disabled(cmd, typed):
    disabled = STATE.get("disabled") or []
    if not disabled:
        return
    for candidate in (cmd.path, " ".join(typed)):
        if candidate in disabled:
            error("The '%s' command has been disabled." % candidate)


def resolve(positionals, honor_disabled=False):
    """Return (command, remaining_positionals)."""
    args = list(positionals)
    first = args.pop(0)
    typed = [first]
    cmd = ROOT.find_subcommand(first)
    if cmd is None:
        unknown_top(first)
    if honor_disabled:
        check_disabled(cmd, typed)
    while args and cmd.subcommands:
        nxt = cmd.find_subcommand(args[0])
        if nxt is None:
            if cmd.handler is not None:
                break
            unknown_sub(args[0], cmd)
        typed.append(args.pop(0))
        cmd = nxt
        if honor_disabled:
            check_disabled(cmd, typed)
    return cmd, args


def run_command(cmd, args, assoc_list, runtime):
    if cmd.handler is None:
        if cmd.subcommands:
            show_composite_usage(cmd)
            return 0
        error("'%s' has no handler." % cmd.path)
    positional_values, assoc = validate_and_build(cmd, args, assoc_list)
    debug("running '%s' with args=%s assoc_args=%s"
          % (cmd.path, json.dumps(positional_values), json.dumps(assoc, sort_keys=True)),
          log_message="running '%s' (arguments withheld from log)" % cmd.path)
    result = cmd.handler(positional_values, assoc, runtime)
    return result or 0


# ---------------------------------------------------------------------------
# Built-in commands
# ---------------------------------------------------------------------------

STATE = {"runtime": {}}


# ---------------------------------------------------------------------------
# Sample data backing the read-only commands
# ---------------------------------------------------------------------------

SITES = [
    {"blog_id": 1, "site_id": 1, "url": "http://example.com/", "domain": "example.com", "path": "/",
     "last_updated": "2026-01-01 00:00:00", "registered": "2026-01-01 00:00:00",
     "public": 1, "archived": 0, "spam": 0, "deleted": 0},
    {"blog_id": 2, "site_id": 1, "url": "http://example.com/blog/", "domain": "example.com",
     "path": "/blog/", "last_updated": "2026-02-15 10:30:00", "registered": "2026-02-01 08:00:00",
     "public": 1, "archived": 0, "spam": 0, "deleted": 0},
]

USERS = [
    {"ID": 1, "user_login": "admin", "display_name": "Administrator", "user_email": "admin@example.com",
     "user_registered": "2026-01-01 00:00:00", "user_nicename": "admin", "user_url": "",
     "user_status": 0, "roles": ["administrator"]},
    {"ID": 2, "user_login": "editor", "display_name": "Jane Editor", "user_email": "editor@example.com",
     "user_registered": "2026-02-01 12:00:00", "user_nicename": "editor", "user_url": "http://example.org",
     "user_status": 0, "roles": ["editor", "author"]},
]
USER_LIST_FIELDS = ["ID", "user_login", "display_name", "user_email", "user_registered", "roles"]
USER_GET_FIELDS = ["ID", "user_login", "user_email", "user_registered", "display_name", "roles"]
USER_ALL_FIELDS = ["ID", "user_login", "display_name", "user_email", "user_registered",
                   "user_nicename", "user_url", "user_status", "roles"]
USER_META = [("nickname", "admin"), ("first_name", ""), ("last_name", ""),
             ("rich_editing", "true"), ("locale", "")]

POSTS = [
    {"ID": 1, "post_title": "Hello world!", "post_name": "hello-world",
     "post_date": "2026-01-01 00:00:00", "post_status": "publish", "post_type": "post",
     "post_author": 1, "post_content": "Welcome. This is your first post.", "post_excerpt": "",
     "comment_status": "open", "post_category": [1]},
    {"ID": 2, "post_title": "Sample Page", "post_name": "sample-page",
     "post_date": "2026-01-01 00:00:00", "post_status": "publish", "post_type": "page",
     "post_author": 1, "post_content": "This is an example page.", "post_excerpt": "",
     "comment_status": "closed", "post_category": []},
    {"ID": 3, "post_title": "Draft, with \"quotes\"", "post_name": "draft-with-quotes",
     "post_date": "2026-03-10 09:15:00", "post_status": "draft", "post_type": "post",
     "post_author": 2, "post_content": "Work in progress.", "post_excerpt": "",
     "comment_status": "open", "post_category": [1, 2]},
]
POST_ALL_FIELDS = ["ID", "post_title", "post_name", "post_date", "post_status", "post_type",
                   "post_author", "post_content", "post_excerpt", "comment_status", "post_category"]

PLUGINS = [
    {"name": "akismet", "status": "active", "update": "none", "version": "5.3",
     "title": "Akismet Anti-spam", "author": "Automattic", "description": "Spam protection.",
     "file": "akismet/akismet.php", "auto_update": "off"},
    {"name": "hello", "status": "inactive", "update": "none", "version": "1.7.2",
     "title": "Hello Dolly", "author": "Matt Mullenweg", "description": "A plugin that sings.",
     "file": "hello.php", "auto_update": "off"},
]
PLUGIN_FIELDS = ["name", "status", "update", "version"]

THEMES = [
    {"name": "twentytwentysix", "status": "active", "update": "none", "version": "1.0",
     "title": "Twenty Twenty-Six", "author": "the team"},
    {"name": "twentytwentyfive", "status": "inactive", "update": "none", "version": "1.3",
     "title": "Twenty Twenty-Five", "author": "the team"},
]
THEME_FIELDS = ["name", "status", "update", "version"]

OPTIONS = [
    {"option_id": 1, "option_name": "siteurl", "option_value": "http://example.com", "autoload": "on"},
    {"option_id": 2, "option_name": "home", "option_value": "http://example.com", "autoload": "on"},
    {"option_id": 3, "option_name": "blogname", "option_value": "My Site", "autoload": "on"},
    {"option_id": 4, "option_name": "admin_email", "option_value": "admin@example.com", "autoload": "on"},
    {"option_id": 5, "option_name": "active_plugins", "option_value": ["akismet/akismet.php"],
     "autoload": "on"},
]

CONFIG_ENTRIES = [
    {"name": "DB_NAME", "value": "appctl", "type": "constant"},
    {"name": "DB_USER", "value": "appctl", "type": "constant"},
    {"name": "DB_HOST", "value": "localhost", "type": "constant"},
    {"name": "DB_CHARSET", "value": "utf8mb4", "type": "constant"},
    {"name": "table_prefix", "value": "wp_", "type": "variable"},
    {"name": "app-settings.php", "value": "", "type": "includes"},
]

REWRITES = [
    {"match": "^page/?([0-9]{1,})/?$", "query": "index.php?&paged=$matches[1]", "source": "other"},
    {"match": "category/(.+?)/?$", "query": "index.php?category_name=$matches[1]", "source": "category"},
    {"match": "tag/([^/]+)/?$", "query": "index.php?tag=$matches[1]", "source": "post_tag"},
]

LANGUAGES = [
    {"language": "en_US", "english_name": "English (United States)", "native_name": "English (United States)",
     "status": "active", "update": "none", "updated": ""},
    {"language": "fr_FR", "english_name": "French (France)", "native_name": "Français",
     "status": "uninstalled", "update": "none", "updated": "2026-01-10 12:00:00"},
    {"language": "de_DE", "english_name": "German", "native_name": "Deutsch",
     "status": "installed", "update": "none", "updated": "2026-01-12 08:00:00"},
]
LANGUAGE_FIELDS = ["language", "english_name", "native_name", "status", "update", "updated"]

DB_TABLES = [("wp_options", 81920), ("wp_posts", 65536), ("wp_users", 16384)]

FORMATTER_ARGS = ("format", "field", "fields")


def filter_items(items, assoc, fields, prefix=None, reserved=()):
    """Apply generic `--<field>=<value>` filters to a list of items."""
    available = list(fields)
    for it in items:
        for k in it:
            if k not in available:
                available.append(k)
    f = out.Formatter({}, fields, prefix=prefix)
    for key, value in assoc.items():
        if key in FORMATTER_ARGS or key in reserved or value in (True, False, None):
            continue
        try:
            real = f.resolve_field(key, available)
        except out.FormatError:
            continue
        items = [it for it in items if out.stringify(it.get(real)) == str(value)
                 or (isinstance(it.get(real), list) and str(value) in [str(x) for x in it[real]])]
    return items


def find_user(ident):
    ident = str(ident)
    for u in USERS:
        if ident in (str(u["ID"]), u["user_login"], u["user_email"]):
            return dict(u)
    new = dict(USERS[-1])
    new.update(ID=len(USERS) + 1, user_login=ident, display_name=ident, user_nicename=ident,
               user_email="%s@example.com" % ident if "@" not in ident else ident, roles=["subscriber"])
    return new


FILE_MARKER_NAMES = ("file", "path", "zip", "archive")


def _param_desc(p):
    if p["type"] == "positional":
        return p["token"]
    return p["token"].strip("[]")


@register("cli completions", "--line=<line> [--point=<point>] [--shell=<shell>]",
          "Generates tab completion strings.", defaults={"shell": "bash"})
def cmd_cli_completions(args, assoc, runtime):
    out.disable_file_log()
    text = str(assoc["line"])
    shell = assoc.get("shell") or "bash"
    if shell not in ("bash", "zsh"):
        error("Invalid shell: '%s'. Supported shells: bash, zsh." % shell)
    point = assoc.get("point")
    if point not in (None, True, False):
        try:
            text = text[:max(0, int(point))]
        except ValueError:
            pass
    words = text.split()
    if text.endswith(" ") or not words:
        words.append("")
    if words and os.path.basename(words[0]) in (BIN, "appctl.py"):
        words = words[1:]
    if not words:
        words = [""]
    current = words[-1]
    node = ROOT
    consumed_pos = []
    for w in words[:-1]:
        if w.startswith("-"):
            continue
        if node is ROOT and w.startswith("@"):
            continue
        nxt = node.find_subcommand(w) if node.subcommands else None
        if nxt is None:
            if node.handler is not None:
                consumed_pos.append(w)
                continue
            return 0
        if consumed_pos:
            consumed_pos.append(w)
            continue
        node = nxt
    candidates = {}  # suggestion -> description
    if node.subcommands and not current.startswith("-") and not consumed_pos:
        for c in node.sorted_subcommands():
            candidates[c.name + " "] = c.desc
    if node is ROOT and not current.startswith("-"):
        cfg = STATE.get("config")
        for a in (cfg.aliases if cfg else {}):
            val = cfg.aliases[a]
            candidates[a + " "] = val if isinstance(val, str) else "Alias"
    if node is not ROOT and (node.handler is not None or not node.subcommands):
        used = {w.split("=", 1)[0] for w in words[:-1] if w.startswith("--")}
        pos_params = [p for p in node.params if p["type"] == "positional"]
        if not current.startswith("-") and pos_params:
            idx = len(consumed_pos)
            nxt_param = None
            if idx < len(pos_params):
                nxt_param = pos_params[idx]
            elif pos_params[-1]["repeating"]:
                nxt_param = pos_params[-1]
            if nxt_param and any(k in nxt_param["name"] for k in FILE_MARKER_NAMES):
                candidates["<file> "] = "File path"
        for p in node.params:
            if p["type"] not in ("assoc", "flag"):
                continue
            opt = "--%s" % p["name"]
            if opt in used:
                continue
            if p["type"] == "assoc":
                candidates[opt + ("=" if not p.get("value_optional") else "")] = _param_desc(p)
            else:
                candidates[opt + " "] = _param_desc(p)
        for name, (token, gdesc) in GLOBAL_PARAMS.items():
            if CONFIG_SPEC[name].get("hidden"):
                continue
            opt = "--%s" % name
            if opt in used or any(c.rstrip(" =") == opt for c in candidates):
                continue
            candidates[opt + ("=" if "=" in token and "[=" not in token else " ")] = gdesc
    matches = sorted((c for c in candidates if c.startswith(current)),
                     key=lambda c: (c.rstrip(" =").lower(), c))
    for c in matches:
        if shell == "zsh":
            desc = " ".join(str(candidates[c] or "").split())
            name = c.rstrip(" ").replace(":", "\\:")
            line("%s:%s" % (name, desc) if desc else name)
        else:
            line(c)
    return 0


@register("help", "[<command>...]", "Gets help on appctl, or on a specific command.")
def cmd_help(args, assoc, runtime):
    if not args:
        render_help(ROOT)
        return 0
    cmd, rest = resolve(args)
    if rest:
        if cmd.subcommands:
            unknown_sub(rest[0], cmd)
    render_help(cmd)
    return 0


namespace("cli", "Reviews current appctl info, checks for updates, or views defined aliases.")


@register("cli version", "", "Prints appctl version.")
def cmd_cli_version(args, assoc, runtime):
    line("%s %s" % (BIN, VERSION))


def _info_data():
    cfg = STATE.get("config")
    pkg = appctl_config.packages_dir()
    rbin = appctl_system.runtime_binary()
    return [
        ("os", appctl_system.os_description()),
        ("shell", os.environ.get("SHELL") or os.environ.get("ComSpec") or ""),
        ("runtime_binary", rbin),
        ("runtime_binary_path", shutil.which(rbin) or rbin),
        ("runtime_version", appctl_system.runtime_version()),
        ("container_runtime_binary", appctl_docker.RUNTIME_BIN),
        ("appctl_dir", appctl_system.tool_dir()),
        ("appctl_binary_path", appctl_system.binary_path()),
        ("appctl_root_dir", appctl_config.root_dir()),
        ("appctl_packages_dir", pkg if os.path.isdir(pkg) else None),
        ("appctl_global_config", cfg.global_path if cfg else appctl_config.global_config_path()),
        ("appctl_project_config", (cfg.project_path if cfg else None)),
        ("appctl_version", VERSION),
    ]


@register("cli info", "[--format=<format>]", "Prints various details about the appctl environment.",
          defaults={"format": "list"})
def cmd_cli_info(args, assoc, runtime):
    data = _info_data()
    fmt = assoc.get("format")
    if fmt == "json":
        line(json.dumps(dict(data)))
    elif fmt == "list":
        for k, v in data:
            line("%s:\t%s" % (k, "null" if v is None else v))
    else:
        error("Invalid format: %s. Supported formats: list, json." % fmt)


def var_export(value, indent=0):
    pad = "  " * indent
    if value is None:
        return "NULL"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, tuple, dict)):
        items = value.items() if isinstance(value, dict) else enumerate(value)
        lines = ["array ("]
        for k, v in items:
            key = repr(k) if isinstance(k, int) else "'%s'" % str(k).replace("\\", "\\\\").replace("'", "\\'")
            if isinstance(v, (list, tuple, dict)):
                lines.append("%s  %s => \n%s  %s," % (pad, key, pad, var_export(v, indent + 1)))
            else:
                lines.append("%s  %s => %s," % (pad, key, var_export(v, indent + 1)))
        lines.append("%s)" % pad)
        return "\n".join(lines)
    return "'%s'" % str(value).replace("\\", "\\\\").replace("'", "\\'")


@register("cli param-dump", "[--with-values] [--format=<format>]",
          "Dumps the list of global parameters, as JSON or in var_export format.",
          defaults={"format": "json"})
def cmd_cli_param_dump(args, assoc, runtime):
    values = STATE.get("values", {})
    result = {}
    for name in sorted(CONFIG_SPEC):
        s = CONFIG_SPEC[name]
        if s.get("hidden"):
            continue
        entry = {
            "runtime": s["runtime"][len("--" + name):] if s["runtime"] and s["runtime"].startswith("--" + name)
            else bool(s["runtime"]),
            "file": bool(s["file"]),
            "default": s.get("default"),
            "multiple": bool(s.get("multiple")),
            "desc": s["desc"],
        }
        if s.get("deprecated"):
            entry["deprecated"] = True
        if assoc.get("with-values"):
            entry["current"] = values.get(name)
        result[name] = entry
    fmt = assoc.get("format")
    if fmt == "var_export":
        line(var_export(result))
    elif fmt == "json":
        line(json.dumps(result))
    else:
        error("Invalid format: %s. Supported formats: json, var_export." % fmt)


def _update_filter(assoc_order):
    """Last of --patch/--minor/--major in command-line order wins."""
    chosen = None
    for key, value in assoc_order:
        if key in appctl_system.UPDATE_TYPES and value not in (False, None):
            chosen = key
    return chosen


@register("cli check-update", "[--patch] [--minor] [--major] [--field=<field>] [--fields=<fields>] [--format=<format>]",
          "Checks to see if there is a newer version of appctl available.",
          defaults={"format": "table"})
def cmd_cli_check_update(args, assoc, runtime):
    flt = _update_filter(STATE.get("assoc_order", []))
    fmt = assoc.get("format") or "table"
    if fmt not in ("table", "csv", "json", "count", "yaml"):
        error("Invalid format: %s. Supported formats: table, csv, json, count, yaml." % fmt)
    try:
        updates = appctl_system.get_updates(VERSION, [flt] if flt else None)
    except appctl_system.FetchError as e:
        error(str(e))
    if not updates and fmt == "table" and assoc.get("field") in (None, True, False, ""):
        if flt:
            success("appctl is at the latest %s version." % flt)
        else:
            success("appctl is at the latest version.")
        return 0
    format_items(assoc, updates, ["version", "update_type", "package_url"])
    return 0


def _cmd_entry(c, full_path):
    d = {"name": c.name, "description": c.desc, "longdesc": getattr(c, "longdesc", "") or ""}
    if c.alias:
        d["alias"] = c.alias
    if c.handler is not None:
        d["synopsis"] = c.synopsis
    d["subcommands"] = [_cmd_entry(s, (full_path + " " + s.name).strip())
                        for s in sorted(c.subcommands.values(),
                                        key=lambda s: ((full_path + " " + s.name).strip(), s.name))]
    return d


@register("cli cmd-dump", "", "Dumps the list of installed commands, as JSON.")
def cmd_cli_cmd_dump(args, assoc, runtime):
    root = _cmd_entry(ROOT, "")
    root["name"] = BIN
    line(json.dumps(root))


@register("cli has-command", "<command-name>...", "Detects if a command exists.")
def cmd_cli_has_command(args, assoc, runtime):
    words = []
    for a in args:
        words.extend(str(a).split())
    if not words:
        return 1
    node = ROOT
    for w in words:
        nxt = node.find_subcommand(w) if node.subcommands else None
        if nxt is None:
            return 1
        node = nxt
    disabled = STATE.get("disabled") or []
    if node.path in disabled:
        return 1
    return 0


def _run_update(version, url, assoc, question):
    if appctl_system.is_darwin():
        error(appctl_system.MACOS_UPDATE_ERROR)
    if not out.confirm(question, assoc):
        return 0
    log("Downloading from %s..." % url)
    try:
        appctl_system.install_update(url)
    except appctl_system.UpdateError as e:
        error(str(e))
    success("Updated AppCtl to %s." % version)
    return 0


@register("cli update", "[--stable] [--nightly] [--archive=<archive-path>] [--path=<destination>] [--yes]",
          "Updates appctl to the latest release, or extracts a local archive into a destination directory.")
def cmd_cli_update(args, assoc, runtime):
    archive = assoc.get("archive")
    if archive is not None:
        return _extract_local_archive(archive, assoc)
    if appctl_system.is_darwin():
        error(appctl_system.MACOS_UPDATE_ERROR)
    if not os.access(appctl_system.binary_path(), os.W_OK):
        error("%s is not writable by current user." % appctl_system.binary_path())
    order = [k for k, v in STATE.get("assoc_order", []) if k in ("stable", "nightly") and v]
    choice = order[-1] if order else None
    try:
        if choice == "nightly":
            version = appctl_system.get_nightly_updates("")
            version = version[0]["version"] if version else "nightly"
            return _run_update(version, appctl_system.nightly_url(), assoc,
                               "You are updating to the latest nightly release. Do you want to continue?")
        if choice == "stable":
            rel = [r for r in appctl_system.fetch_releases()
                   if not r.get("draft") and not r.get("prerelease") and r.get("tag_name")]
            if not rel:
                error("Unable to find the latest stable release.")
            rel.sort(key=__import__("functools").cmp_to_key(
                lambda a, b: appctl_system.compare_versions(a["tag_name"], b["tag_name"])))
            latest = rel[-1]
            version = str(latest["tag_name"]).lstrip("vV")
            return _run_update(version, appctl_system._package_url(latest), assoc,
                               "You are updating to the latest stable release. Do you want to continue?")
        updates = appctl_system.get_updates(VERSION)
    except appctl_system.FetchError as e:
        error(str(e))
    if not updates:
        success("appctl is at the latest version.")
        return 0
    newest = updates[0]
    return _run_update(newest["version"], newest["package_url"], assoc,
                       "You have version %s. Would you like to update to %s?" % (VERSION, newest["version"]))


def _extract_local_archive(archive, assoc):
    if archive is True or not str(archive).strip():
        error("Missing archive path.")
    archive = str(archive)
    if appctl_process.archive_type(archive) is None:
        error(appctl_process.UNSUPPORTED_MSG)
    if not os.path.isfile(archive):
        error("Cannot find archive '%s'." % archive)
    dest = assoc.get("path")
    if dest is None or dest is True or not str(dest).strip():
        dest = os.getcwd()
    dest = str(dest)
    cache = appctl_process.get_cache()
    cache.clean()
    try:
        appctl_process.extract(archive, dest)
    except appctl_process.ExtractionError as e:
        error(str(e))
    success("Extracted '%s' to '%s'." % (archive, dest))
    return 0


def _labeled(kind):
    label = "label=%s" % appctl_docker.LABEL_VENDOR
    if kind == "container":
        res = appctl_docker._run(["ps", "-aq", "--filter", label])
    elif kind == "image":
        res = appctl_docker._run(["images", "-q", "--filter", label])
    else:
        res = appctl_docker._run([kind, "ls", "-q", "--filter", label])
    if not res.success:
        return []
    ids = []
    for l in res.stdout.split():
        if l.strip() and l.strip() not in ids:
            ids.append(l.strip())
    return ids


def _rm_path(path):
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
    elif os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)


@register("cli self-uninstall", "[--yes]", "Removes appctl and all its resources from the system.")
def cmd_cli_self_uninstall(args, assoc, runtime):
    appctl_system.check_requirements(error)
    if not out.confirm("Are you sure you want to remove AppCtl and all its sites (along with their data)?", assoc):
        return 0
    log("Removing containers...")
    ids = _labeled("container")
    if ids:
        appctl_docker._run(["rm", "-f"] + ids)
    log("Removing networks...")
    ids = _labeled("network")
    if ids:
        appctl_docker._run(["network", "rm"] + ids)
    log("Removing volumes...")
    ids = _labeled("volume")
    if ids:
        appctl_docker._run(["volume", "rm", "-f"] + ids)
    log("Removing images...")
    ids = _labeled("image")
    if ids:
        appctl_docker._run(["rmi", "-f"] + ids)
    log("Removing project directories...")
    try:
        sites = appctl_db.get_sites()
    except Exception:  # noqa
        sites = []
    root = appctl_config.root_dir()
    projects = STATE.get("values", {}).get("projects_path")
    for site in sites:
        p = site.get("site_fs_path")
        if p and os.path.exists(p):
            _rm_path(p)
    if projects and isinstance(projects, str):
        pp = os.path.expanduser(projects)
        if os.path.isdir(pp) and os.path.realpath(pp) not in ("/", os.path.realpath(os.path.expanduser("~"))):
            _rm_path(pp)
    log("Removing AppCtl root directory...")
    appctl_db.close()
    if os.path.realpath(root) not in ("/", os.path.realpath(os.path.expanduser("~"))):
        _rm_path(root)
    out.disable_file_log()
    archive = appctl_system.archive_path()
    if archive:
        log("Removing AppCtl binary...")
        try:
            os.unlink(archive)
        except OSError as e:
            warning("Unable to remove %s: %s" % (archive, e.strerror or e))
    success("AppCtl uninstalled.")
    return 0


namespace("cli cache", "Manages the internal appctl file cache.")


@register("cli cache clear", "", "Clears the internal cache.")
def cmd_cli_cache_clear(args, assoc, runtime):
    cache = appctl_process.get_cache()
    if not cache.enabled:
        error("Cache directory does not exist.")
    cache.clear()
    success("Cache cleared.")


@register("cli cache prune", "", "Prunes the internal cache, keeping the newest entries.")
def cmd_cli_cache_prune(args, assoc, runtime):
    cache = appctl_process.get_cache()
    if not cache.enabled:
        error("Cache directory does not exist.")
    cache.clean()
    cache.prune()
    success("Cache pruned.")


def _list_aliases(assoc):
    aliases = STATE["config"].aliases if STATE.get("config") else {}
    fmt = assoc.get("format") or "yaml"
    if fmt == "json":
        line(json.dumps(aliases))
    elif fmt == "var_export":
        line(repr(aliases))
    elif fmt == "yaml":
        line("---")
        for l in appctl_config.dump_yaml(aliases):
            line(l)
    else:
        error("Invalid format: %s. Supported formats: yaml, json." % fmt)


@register("cli alias", "[--format=<format>]", "Retrieves, sets and updates aliases for appctl.",
          defaults={"format": "yaml"})
def cmd_cli_alias(args, assoc, runtime):
    _list_aliases(assoc)


@register("cli aliases", "[--format=<format>]", "Lists available appctl aliases.",
          defaults={"format": "yaml"})
def cmd_cli_aliases(args, assoc, runtime):
    _list_aliases(assoc)


def _alias_config_target(assoc):
    cfg = STATE["config"]
    target = assoc.get("config") or "global"
    if target == "project":
        path = cfg.project_path or os.path.join(os.getcwd(), "appctl.yml")
    elif target == "global":
        path = cfg.global_path
    else:
        error("Invalid config option: '%s'. Use 'global' or 'project'." % target)
    return path


def _write_config(path, data):
    try:
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(appctl_config.dump_yaml(data)) + "\n")
    except OSError as e:
        error("Unable to write config file '%s': %s." % (path, e.strerror or e))


def _check_alias_name(name):
    if not appctl_config.ALIAS_RE.match(name):
        error("Alias '%s' is not valid. Alias names must match %s." % (name, appctl_config.ALIAS_RE.pattern))


@register("cli alias list", "[--format=<format>]", "Lists available appctl aliases.",
          alias="ls", defaults={"format": "yaml"})
def cmd_cli_alias_list(args, assoc, runtime):
    _list_aliases(assoc)


@register("cli alias get", "<key>", "Gets the value for an alias.")
def cmd_cli_alias_get(args, assoc, runtime):
    aliases = STATE["config"].aliases
    name = args[0]
    if name not in aliases:
        alias_not_found(name, aliases)
    value = aliases[name]
    if isinstance(value, (dict, list)):
        for l in appctl_config.dump_yaml(value):
            line(l)
    else:
        line(value)


@register("cli alias is-group", "<key>", "Checks whether an alias is a group.")
def cmd_cli_alias_is_group(args, assoc, runtime):
    aliases = STATE["config"].aliases
    name = args[0]
    if name not in aliases:
        alias_not_found(name, aliases)
    return 0 if isinstance(aliases[name], list) else 1


def _alias_mutate(args, assoc, mode):
    name = args[0]
    _check_alias_name(name)
    path = _alias_config_target(assoc)
    data = appctl_config.load_yaml(path) if os.path.isfile(path) else {}
    if mode == "add" and name in data:
        error("Key '%s' exists already." % name)
    if mode in ("update", "delete") and name not in data:
        error("No alias found with key '%s'." % name)
    if mode == "delete":
        del data[name]
    else:
        if assoc.get("grouping"):
            if any(k in assoc for k in ("set-user", "set-url", "set-path", "set-ssh", "set-http")):
                error("--grouping argument works alone. Found invalid arg(s) 'set-user', 'set-url', 'set-path', 'set-ssh', 'set-http'.")
            value = [g.strip() for g in str(assoc["grouping"]).split(",") if g.strip()]
        else:
            value = dict(data.get(name) or {}) if mode == "update" and isinstance(data.get(name), dict) else {}
            for k in ("user", "url", "path", "ssh", "http"):
                if ("set-" + k) in assoc and assoc["set-" + k] not in (True, False):
                    value[k] = assoc["set-" + k]
            if not value:
                error("No valid arguments passed.")
        data[name] = value
    _write_config(path, data)
    success("%s alias '%s'." % ({"add": "Added", "update": "Updated", "delete": "Deleted"}[mode], name))


@register("cli alias add", "<key> [--set-user=<user>] [--set-url=<url>] [--set-path=<path>] [--set-ssh=<ssh>] [--set-http=<http>] [--grouping=<grouping>] [--config=<config>]",
          "Creates an alias.")
def cmd_cli_alias_add(args, assoc, runtime):
    _alias_mutate(args, assoc, "add")


@register("cli alias update", "<key> [--set-user=<user>] [--set-url=<url>] [--set-path=<path>] [--set-ssh=<ssh>] [--set-http=<http>] [--grouping=<grouping>] [--config=<config>]",
          "Updates an alias.")
def cmd_cli_alias_update(args, assoc, runtime):
    _alias_mutate(args, assoc, "update")


@register("cli alias delete", "<key> [--config=<config>]", "Deletes an alias.")
def cmd_cli_alias_delete(args, assoc, runtime):
    _alias_mutate(args, assoc, "delete")


namespace("package", "Lists, installs, and removes appctl packages.")


@register("package path", "[<name>]", "Gets the path to an installed appctl package, or the package directory.")
def cmd_package_path(args, assoc, runtime):
    d = appctl_config.packages_dir()
    if args:
        d = os.path.join(d, "vendor", args[0])
    line(d)


namespace("site", "Creates, deletes, empties, moderates, and lists one or more sites.")


@register("site create", "--slug=<slug> [--title=<title>] [--email=<email>] [--network_id=<network-id>] [--private] [--porcelain]",
          "Creates a site in a multisite installation.", defaults={"network_id": "1"})
def cmd_site_create(args, assoc, runtime):
    title = assoc.get("title") or assoc["slug"]
    if assoc.get("porcelain"):
        line("2")
    else:
        success("Site '%s' (%s) created in network %s." % (title, assoc["slug"], assoc["network_id"]))


@register("site delete", "[<site-id>] [--slug=<slug>] [--yes] [--keep-tables]",
          "Deletes a site in a multisite installation.", alias="remove")
def cmd_site_delete(args, assoc, runtime):
    target = args[0] if args else assoc.get("slug")
    if not target:
        error("Need a site ID or --slug.")
    if not out.confirm("Are you sure you want to delete the site '%s'?" % target, assoc):
        return 0
    success("The site '%s' was deleted." % target)


@register("site list", "[--network=<id>] [--field=<field>] [--fields=<fields>] [--format=<format>]",
          "Lists all sites in a multisite installation.", defaults={"format": "table"})
def cmd_site_list(args, assoc, runtime):
    items = [dict(s) for s in SITES]
    if assoc.get("network") not in (None, True, False):
        items = [s for s in items if str(s["site_id"]) == str(assoc["network"])]
    format_items(assoc, items, ["blog_id", "url", "last_updated", "registered"], prefix="blog")


@register("site empty", "[--uploads] [--yes]", "Empties a site of its content.")
def cmd_site_empty(args, assoc, runtime):
    if not out.confirm("Are you sure you want to empty the site at 'http://example.com' of all posts, links, comments, and terms?", assoc):
        return 0
    success("The site at 'http://example.com' was emptied.")


@register("site activate", "<id>...", "Activates one or more sites.")
def cmd_site_activate(args, assoc, runtime):
    for i in args:
        success("Site %s activated." % i)


@register("site deactivate", "<id>...", "Deactivates one or more sites.")
def cmd_site_deactivate(args, assoc, runtime):
    for i in args:
        success("Site %s deactivated." % i)


@register("site url", "<id>...", "Gets site url.")
def cmd_site_url(args, assoc, runtime):
    for i in args:
        line("http://example.com/site-%s" % i)


def _site_project_dir(args):
    values = STATE.get("values", {})
    if args:
        base = values.get("projects_path")
        candidates = []
        if base:
            candidates.append(os.path.join(os.path.expanduser(str(base)), args[0]))
        candidates.append(args[0])
        for c in candidates:
            if os.path.isdir(c):
                return os.path.abspath(c)
        error("Site %s does not exist." % args[0])
    path = values.get("path")
    if path and path is not True and os.path.isdir(str(path)):
        return os.path.abspath(str(path))
    return os.getcwd()


@register("site config", "[<site-name>] [--services]",
          "Shows the merged compose configuration of a site.")
def cmd_site_config(args, assoc, runtime):
    project_dir = _site_project_dir(args)
    custom = STATE.get("values", {}).get("custom-compose")
    files = appctl_docker.compose_files(project_dir, custom)
    if not files:
        error("No compose file found in %s." % project_dir)
    if assoc.get("services"):
        for s in appctl_docker.get_services(project_dir, files=files):
            line(s)
        return 0
    line(out._yaml_dump(appctl_docker.merged_config(files)).rstrip("\n"))
    return 0


namespace("config", "Generates and reads the configuration file.")


@register("config get", "<name> [--type=<type>] [--format=<format>]",
          "Gets the value of a specific constant or variable defined in the config file.",
          defaults={"type": "all", "format": "var_export"})
def cmd_config_get(args, assoc, runtime):
    line("'%s'" % args[0])


@register("config set", "<name> <value> [--add] [--raw] [--anchor=<anchor>] [--placement=<placement>] [--separator=<separator>] [--type=<type>]",
          "Sets the value of a specific constant or variable defined in the config file.",
          defaults={"type": "all", "placement": "before"})
def cmd_config_set(args, assoc, runtime):
    success("Updated the %s '%s' in the config file with the value '%s'." % (
        "constant" if assoc["type"] in ("all", "constant") else "variable", args[0], args[1]))


@register("config delete", "<name> [--type=<type>]",
          "Deletes a specific constant or variable from the config file.",
          alias="rm", defaults={"type": "all"})
def cmd_config_delete(args, assoc, runtime):
    success("Deleted the %s '%s' from the config file." % ("constant", args[0]))


@register("config list", "[<filter>...] [--fields=<fields>] [--format=<format>] [--strict]",
          "Lists variables, constants, and file includes defined in the config file.",
          defaults={"format": "table"})
def cmd_config_list(args, assoc, runtime):
    items = [dict(c) for c in CONFIG_ENTRIES]
    if args:
        if assoc.get("strict"):
            items = [c for c in items if c["name"] in args]
        else:
            items = [c for c in items if any(str(a) in c["name"] for a in args)]
        if not items:
            error("No matching entries found in the config file.")
    format_items(assoc, items, ["name", "value", "type"])


@register("config path", "", "Gets the path to the config file.")
def cmd_config_path(args, assoc, runtime):
    line(os.path.join(os.getcwd(), "app-config.php"))


namespace("option", "Retrieves and sets site options, including plugin and application settings.")


@register("option get", "<key> [--format=<format>]", "Gets the value for an option.",
          defaults={"format": "var_export"})
def cmd_option_get(args, assoc, runtime):
    line(args[0])


@register("option add", "<key> [<value>] [--format=<format>] [--autoload=<autoload>]",
          "Adds a new option value.", defaults={"format": "plaintext"}, stdin_param="value")
def cmd_option_add(args, assoc, runtime):
    success("Added '%s' option." % args[0])


@register("option update", "<key> [<value>] [--autoload=<autoload>] [--format=<format>]",
          "Updates an option value.", defaults={"format": "plaintext"}, stdin_param="value")
def cmd_option_update(args, assoc, runtime):
    success("Updated '%s' option." % args[0])


@register("option delete", "<key>...", "Deletes an option.")
def cmd_option_delete(args, assoc, runtime):
    for k in args:
        success("Deleted '%s' option." % k)


@register("option list", "[--search=<pattern>] [--exclude=<pattern>] [--autoload=<value>] [--transients] [--unserialize] [--field=<field>] [--fields=<fields>] [--format=<format>] [--orderby=<fields>] [--order=<order>]",
          "Lists options and their values.",
          defaults={"format": "table", "orderby": "option_id", "order": "asc"})
def cmd_option_list(args, assoc, runtime):
    import fnmatch
    items = [dict(o) for o in OPTIONS]
    if assoc.get("search") not in (None, True, False):
        items = [o for o in items if fnmatch.fnmatchcase(o["option_name"], assoc["search"])]
    if assoc.get("exclude") not in (None, True, False):
        items = [o for o in items if not fnmatch.fnmatchcase(o["option_name"], assoc["exclude"])]
    if assoc.get("autoload") not in (None, True, False):
        items = [o for o in items if o["autoload"] == assoc["autoload"]]
    key = assoc.get("orderby") or "option_id"
    if items and key in items[0]:
        items.sort(key=lambda o: (str(type(o[key])), o[key]), reverse=(assoc.get("order") == "desc"))
    format_items(assoc, items, ["option_name", "option_value"], prefix="option",
                 id_field="option_id")


namespace("plugin", "Manages plugins, including installs, activations, and updates.")


@register("plugin install", "<plugin|zip|url>... [--version=<version>] [--force] [--activate] [--activate-network] [--insecure]",
          "Installs one or more plugins.")
def cmd_plugin_install(args, assoc, runtime):
    for p in args:
        log("Installing %s" % p)
    success("Installed %d of %d plugins." % (len(args), len(args)))


@register("plugin activate", "[<plugin>...] [--all] [--exclude=<name>] [--network]",
          "Activates one or more plugins.")
def cmd_plugin_activate(args, assoc, runtime):
    if not args and not assoc.get("all"):
        error("Please specify one or more plugins, or use --all.")
    for p in args:
        log("Plugin '%s' activated." % p)
    success("Activated %d of %d plugins." % (len(args), len(args)))


@register("plugin deactivate", "[<plugin>...] [--uninstall] [--all] [--exclude=<name>] [--network]",
          "Deactivates one or more plugins.")
def cmd_plugin_deactivate(args, assoc, runtime):
    if not args and not assoc.get("all"):
        error("Please specify one or more plugins, or use --all.")
    for p in args:
        log("Plugin '%s' deactivated." % p)
    success("Deactivated %d of %d plugins." % (len(args), len(args)))


@register("plugin delete", "[<plugin>...] [--all] [--exclude=<name>]",
          "Deletes plugin files without deactivating or uninstalling.")
def cmd_plugin_delete(args, assoc, runtime):
    if assoc.get("all") and not args:
        args = [p["name"] for p in PLUGINS]
    for p in args:
        log("Deleted '%s' plugin." % p)
    success("Deleted %d of %d plugins." % (len(args), len(args)))


@register("plugin list", "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>] [--status=<status>]",
          "Gets a list of plugins.", defaults={"format": "table"})
def cmd_plugin_list(args, assoc, runtime):
    items = [dict(p) for p in PLUGINS]
    if assoc.get("status") not in (None, True, False):
        items = [p for p in items if p["status"] == assoc["status"]]
    items = filter_items(items, assoc, PLUGIN_FIELDS, reserved=("status",))
    format_items(assoc, items, PLUGIN_FIELDS, id_field="name")


@register("plugin get", "<plugin> [--field=<field>] [--fields=<fields>] [--format=<format>]",
          "Gets details about an installed plugin.", defaults={"format": "table"})
def cmd_plugin_get(args, assoc, runtime):
    found = [p for p in PLUGINS if p["name"] == args[0]]
    item = dict(found[0]) if found else dict(PLUGINS[0], name=args[0], title=args[0], file="%s/%s.php" % (args[0], args[0]))
    format_item(assoc, item, ["name", "title", "author", "version", "description", "status"])


@register("plugin status", "[<plugin>]", "Reveals the status of one or all plugins.")
def cmd_plugin_status(args, assoc, runtime):
    line("Status of %s" % (args[0] if args else "all plugins"))


namespace("theme", "Manages themes, including installs, activations, and updates.")


@register("theme activate", "<theme>", "Activates a theme.")
def cmd_theme_activate(args, assoc, runtime):
    success("Switched to '%s' theme." % args[0])


@register("theme install", "<theme|zip|url>... [--version=<version>] [--force] [--activate] [--insecure]",
          "Installs one or more themes.")
def cmd_theme_install(args, assoc, runtime):
    success("Installed %d of %d themes." % (len(args), len(args)))


@register("theme list", "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>]",
          "Gets a list of themes.", defaults={"format": "table"})
def cmd_theme_list(args, assoc, runtime):
    items = filter_items([dict(t) for t in THEMES], assoc, THEME_FIELDS)
    format_items(assoc, items, THEME_FIELDS, id_field="name")


@register("theme delete", "[<theme>...] [--all] [--force]", "Deletes one or more themes.")
def cmd_theme_delete(args, assoc, runtime):
    success("Deleted %d of %d themes." % (len(args), len(args)))


namespace("user", "Manages users, along with their roles, capabilities, and meta.")


@register("user create", "<user-login> <user-email> [--role=<role>] [--user_pass=<password>] [--user_registered=<yyyy-mm-dd-hh-ii-ss>] [--display_name=<name>] [--user_nicename=<nice_name>] [--user_url=<url>] [--nickname=<nickname>] [--first_name=<first_name>] [--last_name=<last_name>] [--description=<description>] [--rich_editing=<rich_editing>] [--send-email] [--porcelain]",
          "Creates a new user.", alias="add", defaults={"role": "subscriber"})
def cmd_user_create(args, assoc, runtime):
    login, email = args[0], args[1]
    password = assoc.get("user_pass")
    generated = password in (None, True, False, "")
    if generated:
        import secrets
        password = secrets.token_urlsafe(18)
    if assoc.get("porcelain"):
        line("3")
        return 0
    success("Created user 3 (%s, %s, role: %s)." % (login, email, assoc["role"]))
    if generated:
        log("Password: %s" % password, sensitive=True, redacted="Password: %s" % out.REDACTED)


@register("user delete", "<user>... [--network] [--reassign=<user-id>] [--yes]",
          "Deletes one or more users from the current site.")
def cmd_user_delete(args, assoc, runtime):
    if assoc.get("reassign") in (None, True, False):
        if not out.confirm("--reassign parameter not passed. All associated posts will be deleted. Proceed?", assoc):
            return 0
    for u in args:
        success("Removed user %s." % u)


@register("user get", "<user> [--field=<field>] [--fields=<fields>] [--format=<format>]",
          "Gets details about a user.", defaults={"format": "table"})
def cmd_user_get(args, assoc, runtime):
    format_item(assoc, find_user(args[0]), USER_GET_FIELDS, prefix="user")


@register("user list", "[--role=<role>] [--<field>=<value>] [--network] [--field=<field>] [--fields=<fields>] [--format=<format>]",
          "Lists users.", defaults={"format": "table"})
def cmd_user_list(args, assoc, runtime):
    items = [dict(u) for u in USERS]
    if assoc.get("role") not in (None, True, False):
        items = [u for u in items if assoc["role"] in u["roles"]]
    items = filter_items(items, assoc, USER_ALL_FIELDS, prefix="user", reserved=("role", "network"))
    format_items(assoc, items, USER_LIST_FIELDS, prefix="user", all_fields=USER_ALL_FIELDS)


@register("user update", "<user>... [--user_pass=<password>] [--user_nicename=<nice_name>] [--user_url=<url>] [--user_email=<email>] [--display_name=<display_name>] [--nickname=<nickname>] [--first_name=<first_name>] [--last_name=<last_name>] [--description=<description>] [--rich_editing=<rich_editing>] [--user_registered=<yyyy-mm-dd-hh-ii-ss>] [--role=<role>] --<field>=<value> [--skip-email]",
          "Updates an existing user.")
def cmd_user_update(args, assoc, runtime):
    for u in args:
        success("Updated user %s." % u)


namespace("user meta", "Adds, updates, deletes, and lists user custom fields.")


@register("user meta get", "<user> <key> [--format=<format>]", "Gets meta field value.",
          defaults={"format": "var_export"})
def cmd_user_meta_get(args, assoc, runtime):
    line("''")


@register("user meta add", "<user> <key> <value> [--format=<format>]", "Adds a meta field.",
          defaults={"format": "plaintext"})
def cmd_user_meta_add(args, assoc, runtime):
    value = args[2]
    if assoc.get("format") == "json" and isinstance(value, str):
        try:
            json.loads(value)
        except ValueError:
            error("Invalid JSON: %s" % value)
    success("Added custom field.")


@register("user meta delete", "<user> <key> [<value>] [--all]", "Deletes a meta field.")
def cmd_user_meta_delete(args, assoc, runtime):
    success("Deleted custom field.")


@register("user meta list", "<user> [--keys=<keys>] [--fields=<fields>] [--format=<format>] [--orderby=<fields>] [--order=<order>] [--unserialize]",
          "Lists all metadata associated with a user.",
          defaults={"format": "table", "orderby": "id", "order": "asc"})
def cmd_user_meta_list(args, assoc, runtime):
    user = find_user(args[0])
    items = [{"user_id": user["ID"], "meta_key": k, "meta_value": v} for k, v in USER_META]
    if assoc.get("keys") not in (None, True, False):
        keys = [k.strip() for k in str(assoc["keys"]).split(",")]
        items = [m for m in items if m["meta_key"] in keys]
    format_items(assoc, items, ["user_id", "meta_key", "meta_value"], prefix="meta",
                 id_field="user_id")


namespace("post", "Manages posts, content, and meta.")


@register("post create", "[<file>] [--post_author=<post_author>] [--post_date=<post_date>] [--post_content=<post_content>] [--post_title=<post_title>] [--post_status=<post_status>] [--post_type=<post_type>] [--<field>=<value>] [--edit] [--porcelain]",
          "Creates a new post.", defaults={"post_status": "draft", "post_type": "post"})
def cmd_post_create(args, assoc, runtime):
    if assoc.get("porcelain"):
        line("1")
    else:
        success("Created %s 1." % assoc["post_type"])


@register("post delete", "<id>... [--force] [--defer-term-counting]", "Deletes an existing post.",
          alias="trash")
def cmd_post_delete(args, assoc, runtime):
    for i in args:
        if assoc.get("force"):
            success("Deleted post %s." % i)
        else:
            success("Trashed post %s." % i)


@register("post get", "<id> [--field=<field>] [--fields=<fields>] [--format=<format>]",
          "Gets details about a post.", defaults={"format": "table"})
def cmd_post_get(args, assoc, runtime):
    found = [p for p in POSTS if str(p["ID"]) == str(args[0])]
    item = dict(found[0]) if found else dict(POSTS[0], ID=args[0])
    format_item(assoc, item, POST_ALL_FIELDS, prefix="post")


@register("post list", "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>]",
          "Gets a list of posts.", defaults={"format": "table"})
def cmd_post_list(args, assoc, runtime):
    items = filter_items([dict(p) for p in POSTS], assoc, POST_ALL_FIELDS, prefix="post")
    format_items(assoc, items, ["ID", "post_title", "post_name", "post_date", "post_status"],
                 prefix="post", all_fields=POST_ALL_FIELDS)


@register("post update", "<id>... [<file>] --<field>=<value> [--defer-term-counting]",
          "Updates one or more existing posts.")
def cmd_post_update(args, assoc, runtime):
    for i in args:
        success("Updated post %s." % i)


namespace("cache", "Adds, removes, fetches, and flushes the object cache object.")


@register("cache flush", "", "Flushes the object cache.")
def cmd_cache_flush(args, assoc, runtime):
    success("The cache was flushed.")


@register("cache get", "<key> [<group>] [--format=<format>]", "Gets a value from the object cache.",
          defaults={"format": "plaintext"})
def cmd_cache_get(args, assoc, runtime):
    error("Object with key '%s' and group '%s' not found." % (args[0], args[1] if len(args) > 1 else ""))


@register("cache set", "<key> <value> [<group>] [<expiration>]", "Sets a value to the object cache.")
def cmd_cache_set(args, assoc, runtime):
    success("Set object '%s' in group '%s'." % (args[0], args[2] if len(args) > 2 else ""))


@register("cache delete", "<key> [<group>]", "Removes a value from the object cache.")
def cmd_cache_delete(args, assoc, runtime):
    success("Object deleted.")


@register("cache incr", "<key> [<offset>] [<group>]", "Increments a value in the object cache.",
          defaults={"offset": "1"})
def cmd_cache_incr(args, assoc, runtime):
    line(args[1] if len(args) > 1 else "1")


@register("cache decr", "<key> [<offset>] [<group>]", "Decrements a value in the object cache.",
          defaults={"offset": "1"})
def cmd_cache_decr(args, assoc, runtime):
    line("0")


@register("cache type", "", "Attempts to determine which object cache is being used.")
def cmd_cache_type(args, assoc, runtime):
    line("Default")


namespace("db", "Performs basic database operations using credentials stored in the config file.")


@register("db create", "[--dbuser=<value>] [--dbpass=<value>]", "Creates a new database.")
def cmd_db_create(args, assoc, runtime):
    success("Database created.")


@register("db drop", "[--dbuser=<value>] [--dbpass=<value>] [--yes]", "Deletes the existing database.")
def cmd_db_drop(args, assoc, runtime):
    if not out.confirm("Are you sure you want to drop the 'appctl' database?", assoc):
        return 0
    success("Database dropped.")


@register("db export", "[<file>] [--dbuser=<value>] [--dbpass=<value>] [--<field>=<value>] [--tables=<tables>] [--exclude_tables=<tables>] [--porcelain]",
          "Exports the database to a file or to STDOUT.")
def cmd_db_export(args, assoc, runtime):
    success("Exported to '%s'." % (args[0] if args else "database.sql"))


@register("db query", "[<sql>] [--dbuser=<value>] [--dbpass=<value>] [--<field>=<value>]",
          "Executes a SQL query against the database.")
def cmd_db_query(args, assoc, runtime):
    pass


@register("db size", "[--size_format] [--tables] [--human-readable] [--format=<format>] [--scope=<scope>] [--network] [--all-tables-with-prefix] [--all-tables] [--order=<order>] [--orderby=<orderby>]",
          "Displays the database name and size.", defaults={"format": "table"})
def cmd_db_size(args, assoc, runtime):
    if assoc.get("tables"):
        items = [{"Name": t, "Size": "%d B" % sz} for t, sz in DB_TABLES]
    else:
        items = [{"Name": "appctl", "Size": "%d B" % sum(sz for _, sz in DB_TABLES)}]
    format_items(assoc, items, ["Name", "Size"], id_field="Name")


@register("eval", "<php-code> [--skip-application]", "Executes arbitrary code.")
def cmd_eval(args, assoc, runtime):
    pass


@register("eval-file", "<file> [<arg>...] [--skip-application] [--use-include]",
          "Loads and executes a file.")
def cmd_eval_file(args, assoc, runtime):
    pass


@register("search-replace", "<old> <new> [<table>...] [--dry-run] [--network] [--all-tables-with-prefix] [--all-tables] [--export[=<file>]] [--export_insert_size=<rows>] [--skip-tables=<tables>] [--skip-columns=<columns>] [--include-columns=<columns>] [--precise] [--recurse-objects] [--verbose] [--regex] [--regex-flags=<regex-flags>] [--regex-delimiter=<regex-delimiter>] [--regex-limit=<regex-limit>] [--format=<format>] [--report] [--report-changed-only] [--log[=<file>]] [--before_context=<num>] [--after_context=<num>]",
          "Searches/replaces strings in the database.",
          defaults={"format": "table", "export_insert_size": "50", "regex-limit": "-1", "before_context": "40", "after_context": "40"})
def cmd_search_replace(args, assoc, runtime):
    success("Made 0 replacements.")


namespace("core", "Downloads, installs, updates, and manages an application installation.")


@register("core version", "[--extra]", "Displays the application version.")
def cmd_core_version(args, assoc, runtime):
    line("6.0.0")


@register("core download", "[<download-url>] [--path=<path>] [--locale=<locale>] [--version=<version>] [--skip-content] [--force] [--insecure] [--extract]",
          "Downloads core application files.", defaults={"locale": "en_US"})
def cmd_core_download(args, assoc, runtime):
    success("Application downloaded.")


@register("core install", "--url=<url> --title=<site-title> --admin_user=<username> [--admin_password=<password>] --admin_email=<email> [--locale=<locale>] [--skip-email]",
          "Runs the standard installation process.")
def cmd_core_install(args, assoc, runtime):
    success("Application installed successfully.")


@register("core is-installed", "[--network]", "Checks if the application is installed.")
def cmd_core_is_installed(args, assoc, runtime):
    return 0


@register("core check-update", "[--minor] [--major] [--force-check] [--field=<field>] [--fields=<fields>] [--format=<format>]",
          "Checks for application updates via Version Check API.", defaults={"format": "table"})
def cmd_core_check_update(args, assoc, runtime):
    success("Application is at the latest version.")


namespace("rewrite", "Lists or flushes the site's rewrite rules, updates the permalink structure.")


@register("rewrite flush", "[--hard]", "Flushes rewrite rules.")
def cmd_rewrite_flush(args, assoc, runtime):
    success("Rewrite rules flushed.")


@register("rewrite list", "[--match=<url>] [--source=<source>] [--fields=<fields>] [--format=<format>]",
          "Gets a list of the current rewrite rules.", defaults={"format": "table"})
def cmd_rewrite_list(args, assoc, runtime):
    items = [dict(r) for r in REWRITES]
    if assoc.get("source") not in (None, True, False):
        items = [r for r in items if r["source"] == assoc["source"]]
    if assoc.get("match") not in (None, True, False):
        items = [r for r in items if re.search(r["match"], str(assoc["match"]).lstrip("/"))]
    format_items(assoc, items, ["match", "query", "source"], id_field="match")


namespace("transient", "Adds, gets, and deletes entries in the transient cache.")


@register("transient get", "<key> [--format=<format>] [--network]", "Gets a transient value.",
          defaults={"format": "plaintext"})
def cmd_transient_get(args, assoc, runtime):
    line("Warning: Transient with key \"%s\" is not set." % args[0])


@register("transient set", "<key> <value> [<expiration>] [--network]", "Sets a transient value.")
def cmd_transient_set(args, assoc, runtime):
    success("Transient added.")


@register("transient delete", "[<key>] [--network] [--all] [--expired]", "Deletes a transient value.")
def cmd_transient_delete(args, assoc, runtime):
    success("Transient deleted.")


namespace("language", "Installs, activates, and manages language packs.")
namespace("language core", "Installs, activates, and manages core language packs.")


@register("language core list", "[--field=<field>] [--<field>=<value>] [--fields=<fields>] [--format=<format>]",
          "Lists all available languages.", defaults={"format": "table"})
def cmd_language_core_list(args, assoc, runtime):
    items = filter_items([dict(l) for l in LANGUAGES], assoc, LANGUAGE_FIELDS)
    format_items(assoc, items, ["language", "english_name", "native_name", "status", "update", "updated"],
                 id_field="language")


@register("language core install", "<language>... [--activate]", "Installs a given language.")
def cmd_language_core_install(args, assoc, runtime):
    success("Installed %d of %d languages." % (len(args), len(args)))


@register("language core activate", "<language>", "Activates a given language.")
def cmd_language_core_activate(args, assoc, runtime):
    success("Language activated.")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def alias_not_found(name, aliases):
    msg = "Alias '%s' not found." % name
    candidates = [a for a in aliases]
    sugg = get_param_suggestion(name, candidates)
    if sugg:
        msg += "\nDid you mean '%s'?" % sugg
    error(msg)


RE_SSH = re.compile(r"^(?:(?P<scheme>[a-zA-Z][a-zA-Z0-9+-]*):(?://)?)?(?:(?P<user>[^@/:]+)@)?"
                    r"(?P<host>[^:/~]+)?(?::(?P<port>\d+))?(?P<path>[/~].*)?$")


def parse_ssh(target):
    target = str(target)
    m = RE_SSH.match(target)
    if not m:
        return {"scheme": "ssh", "user": None, "host": target, "port": None, "path": None}
    bits = m.groupdict()
    scheme = bits["scheme"]
    if scheme and scheme not in ("ssh", "docker", "docker-compose", "docker-compose-run", "vagrant"):
        # Not a scheme, e.g. "host:2222" handled by the regex already; treat as host.
        bits["host"] = scheme if not bits["host"] else bits["host"]
        scheme = None
    bits["scheme"] = scheme or "ssh"
    return bits


def build_remote_command(bits, args, alias_value):
    pre = os.environ.get("APPCTL_SSH_PRE_CMD", "")
    pre = (pre.rstrip().rstrip(";") + "; ") if pre.strip() else ""
    env_vars = "APPCTL_STRICT_ARGS_MODE=1 " if os.environ.get("APPCTL_STRICT_ARGS_MODE") else ""
    remote_args = [a for a in args if not a.startswith("--ssh=")]
    extra = []
    if bits.get("path"):
        extra.append("--path=%s" % bits["path"])
    if isinstance(alias_value, dict):
        for key in ("path", "url", "user", "http"):
            if key == "path" and bits.get("path"):
                continue
            if key in alias_value and alias_value[key] is not None \
                    and not any(a.startswith("--%s=" % key) for a in remote_args):
                extra.append("--%s=%s" % (key, alias_value[key]))
    cmd = pre + env_vars + BIN
    parts = remote_args + extra
    if parts:
        cmd += " " + " ".join(shlex.quote(p) for p in parts)
    return cmd


def build_transport(bits, remote_cmd, tty):
    scheme = bits["scheme"]
    host = bits.get("host") or ""
    if scheme == "docker":
        argv = ["docker", "exec"]
        if bits.get("user"):
            argv += ["--user", bits["user"]]
        if tty:
            argv.append("-t")
        return argv + [host, "sh", "-c", remote_cmd]
    if scheme in ("docker-compose", "docker-compose-run"):
        sub = "run" if scheme == "docker-compose-run" else "exec"
        argv = ["docker-compose", sub]
        if bits.get("user"):
            argv += ["--user", bits["user"]]
        if not tty:
            argv.append("-T")
        return argv + [host, "sh", "-c", remote_cmd]
    if scheme == "vagrant":
        return ["vagrant", "ssh", "-c", remote_cmd, host]
    argv = ["ssh", "-q"]
    if bits.get("port"):
        argv += ["-p", str(bits["port"])]
    argv.append("-t" if tty else "-T")
    dest = ("%s@%s" % (bits["user"], host)) if bits.get("user") else host
    argv += [dest, remote_cmd]
    return argv


def run_remote(alias_value, args, values):
    bits = parse_ssh(alias_value["ssh"])
    remote_cmd = build_remote_command(bits, args, alias_value)
    skip_tty = values.get("skip-tty")
    tty = bool(not skip_tty and sys.stdin.isatty() and sys.stdout.isatty())
    argv = build_transport(bits, remote_cmd, tty)
    debug("Running SSH command: %s" % " ".join(shlex.quote(a) for a in argv),
          log_message="Running SSH command (arguments withheld from log)")
    sys.stdout.flush()
    try:
        code = subprocess.call(argv)
    except OSError:
        code = 255
    if code == -1:
        warning(appctl_process.SIGCHLD_WARNING)
    if code == 255:
        error("Cannot connect over SSH using provided configuration.", 255)
    return code


def run_alias_targets(targets, args):
    final = 0
    script = os.path.abspath(__file__)
    for target in targets:
        log(target)
        sys.stdout.flush()
        sys.stderr.flush()
        code = subprocess.call([sys.executable, script, target] + list(args))
        if code == -1:
            warning(appctl_process.SIGCHLD_WARNING)
        if code:
            final = code
    return final


def dispatch_alias(alias, cfg, args, values, runtime):
    """Handle an @alias invocation. Returns exit code, or None to continue locally."""
    aliases = cfg.aliases
    if alias == "@all" and not cfg.registered_aliases():
        error("Cannot use '@all' when no aliases are registered.")
    if alias not in aliases:
        alias_not_found(alias, aliases)
    value = aliases[alias]
    if alias == "@all" and not isinstance(value, (dict, list)):
        targets = sorted([a for a in cfg.registered_aliases() if not isinstance(aliases[a], list)],
                         key=lambda a: (a.lower(), a))
        return run_alias_targets(targets, args)
    if isinstance(value, list):
        members = []
        for m in value:
            m = str(m)
            if m not in members:
                members.append(m)
        invalid = [m for m in members if m not in aliases or not appctl_config.ALIAS_RE.match(m)]
        if invalid:
            error("Group '%s' contains one or more invalid aliases: %s." % (alias, ", ".join(invalid)))
        return run_alias_targets(members, args)
    if not isinstance(value, dict):
        value = {}
    if value.get("ssh"):
        return run_remote(value, args, values)
    for key, v in value.items():
        if key in CONFIG_SPEC and key not in runtime:
            runtime[key] = v
            values[key] = v
    return None


def init_db():
    try:
        return appctl_db.get_connection()
    except appctl_db.DBConnectionError as e:
        error("Unable to initialize connection to appctl sqlite database: %s" % e)
    except appctl_db.DBTableError as e:
        error("Encountered Error while creating table: %s" % e)


EXEMPT_FAMILIES = ("cli", "config", "help")
MACHINE_COMMANDS = ("cli version", "cli completions", "cli has-command", "cli cmd-dump",
                    "cli param-dump", "cli info", "cli alias", "cli aliases", "cli alias list",
                    "cli alias get", "cli alias is-group", "package path", "config path",
                    "config get", "option get", "cache get", "transient get", "user meta get")
MACHINE_FORMATS = ("json", "csv", "yaml", "count", "ids", "var_export")
MACOS_RUNTIME_INSTRUCTIONS = (
    "To finish setting up AppCtl on macOS, configure your container runtime:\n"
    "  1. Open the container runtime application and wait for it to start.\n"
    "  2. In its settings, allocate at least 2 CPUs and 4GB of memory.\n"
    "  3. Make sure your home directory is listed under shared file paths.")


def resolve_quiet(positionals):
    """Resolve a command path without emitting errors. Returns the Command or None."""
    node = ROOT
    for w in positionals:
        nxt = node.find_subcommand(w) if node.subcommands else None
        if nxt is None:
            break
        node = nxt
    return None if node is ROOT else node


def is_machine_output(cmd, assoc_list):
    if cmd is not None and cmd.path == "cli has-command":
        return "silent"
    for key, value in assoc_list:
        if key == "format" and value in MACHINE_FORMATS:
            return True
        if key in ("field", "porcelain") and value not in (None, False):
            return True
    if cmd is not None and cmd.path in MACHINE_COMMANDS:
        return True
    return False


def first_run_message(machine):
    msg = "AppCtl %s installed successfully." % VERSION
    if machine == "silent":
        out.write_log("Info", msg)
        return
    if machine:
        out._write(sys.stderr, "%s %s\n" % (out.colorize_prefix("Success"), msg))
        if appctl_system.is_darwin():
            out._write(sys.stderr, MACOS_RUNTIME_INSTRUCTIONS + "\n")
    else:
        success(msg)
        if appctl_system.is_darwin() and not out._Flags.quiet:
            line(MACOS_RUNTIME_INSTRUCTIONS)
    out.write_log("Info", msg)


def _do_upgrade():
    try:
        appctl_upgrade.run_upgrade(VERSION, error)
    except AppctlExit:
        raise
    except Exception as e:  # noqa
        out.write_log("Error", "Upgrade failed: %s" % e)
        error(appctl_upgrade.UPGRADE_FAILED_MSG)


def maybe_upgrade(family=None, machine=False):
    """First-run setup, version comparison and migrations."""
    if os.environ.get("APPCTL_SKIP_UPGRADE"):
        return
    try:
        stored = appctl_db.get_option(appctl_upgrade.VERSION_OPTION)
    except Exception as e:  # noqa
        error("Unable to read appctl state: %s" % e)
    if not stored:
        _do_upgrade()
        first_run_message(machine)
        return
    if appctl_system.is_nightly(VERSION):
        _do_upgrade()
        return
    cmp = appctl_system.compare_versions(VERSION, stored)
    if cmp < 0:
        msg = ("AppCtl %s is installed, but you are running an older binary (%s). "
               "Please update to the latest version with 'appctl cli update'." % (stored, VERSION))
        if family == "cli":
            if machine != "silent":
                warning(msg)
            return
        error(msg)
    if cmp > 0:
        _do_upgrade()
        return
    try:
        pending = appctl_upgrade.needs_upgrade(VERSION)
    except Exception as e:  # noqa
        out.write_log("Error", "Upgrade check failed: %s" % e)
        error(appctl_upgrade.UPGRADE_FAILED_MSG)
    if pending:
        _do_upgrade()


def _auto_update(updates):
    newest = updates[0]
    if appctl_system.is_darwin():
        warning("AppCtl %s is available. Please use your system package manager to update."
                % newest["version"])
        return
    log("A new version of AppCtl is available: %s." % newest["version"])
    try:
        _run_update(newest["version"], newest["package_url"], {},
                    "Would you like to update from %s to %s?" % (VERSION, newest["version"]))
    except AppctlExit as e:
        if e.code:
            warning("Automatic update failed; continuing with the current version.")


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    argv = list(argv)
    alias = None
    if argv and argv[0].startswith("@"):
        alias = argv.pop(0)
    strict = bool(os.environ.get("APPCTL_STRICT_ARGS_MODE"))
    items = parse_argv(argv)

    # Tab completion invocations never touch the log file.
    pos_words = [i[1] for i in items if i[0] == "pos"]
    if pos_words[:2] == ["cli", "completions"]:
        out.disable_file_log()

    # Early output settings from runtime flags (refined after config load).
    for i in items:
        if i[0] != "assoc":
            continue
        if i[1] == "color":
            out.set_color(i[2])
        elif i[1] == "quiet":
            out.set_quiet(i[2])
        elif i[1] == "debug":
            out.set_debug(i[2])

    warned = set()
    for i in items:
        if i[0] == "assoc" and i[1] in GLOBAL_PARAMS and CONFIG_SPEC[i[1]].get("deprecated") \
                and i[1] not in warned:
            warned.add(i[1])
            warning("The --%s global parameter is deprecated." % i[1])

    positionals_present = any(i[0] == "pos" for i in items)

    # --version rewrite: `appctl --version` -> `appctl cli version`
    if not positionals_present and any(i[0] == "assoc" and i[1] == "version" for i in items):
        items = [i for i in items if not (i[0] == "assoc" and i[1] == "version")]
        items = [("pos", "cli"), ("pos", "version")] + items

    runtime, positionals, assoc_list = split_runtime(items, strict)
    if "blog" in runtime:
        runtime.setdefault("url", runtime["blog"])

    # --help rewrite: `appctl <command> --help` -> `appctl help <command>`
    if any(k == "help" for k, _ in assoc_list):
        assoc_list = [(k, v) for k, v in assoc_list if k != "help"]
        positionals = ["help"] + positionals
        assoc_list = []

    STATE["runtime"] = runtime

    # Configuration: defaults < global file < project file < runtime flags.
    explicit = bool(os.environ.get("APPCTL_CONFIG_PATH") or os.environ.get("APPCTL_ROOT_DIR"))
    try:
        appctl_config.ensure_global_defaults(appctl_config.global_config_path(), explicit)
        cfg = appctl_config.Config(CONFIG_SPEC).load()
    except appctl_config.ConfigError as e:
        error(str(e))
    values = dict(cfg.values)
    for key, value in runtime.items():
        if key in CONFIG_SPEC and CONFIG_SPEC[key]["runtime"]:
            values[key] = value
    for key in ("quiet", "debug"):
        runtime.setdefault(key, values.get(key))
    out.set_color(values.get("color", "auto"))
    out.set_quiet(runtime.get("quiet"))
    out.set_debug(runtime.get("debug"))
    debug("Using global config: %s" % cfg.global_path, group="bootstrap")
    if cfg.project_path:
        debug("Using project config: %s" % cfg.project_path, group="bootstrap")
    disabled = values.get("disabled_commands") or []
    if isinstance(disabled, str):
        disabled = [disabled]
    STATE.update(config=cfg, values=values,
                 disabled=[" ".join(str(d).split()) for d in disabled if d is not None])

    target_cmd = resolve_quiet(positionals) if positionals else None
    family = positionals[0] if positionals else "help"
    if target_cmd is not None:
        top = target_cmd
        while top.parent is not None and top.parent is not ROOT:
            top = top.parent
        family = top.name

    # System requirements (cli, config and help families are exempt).
    if target_cmd is not None and family not in EXEMPT_FAMILIES:
        appctl_system.check_requirements(error)

    # Persistent state store: created on first access.
    if pos_words[:2] != ["cli", "completions"]:
        init_db()
        maybe_upgrade(family, is_machine_output(target_cmd, assoc_list))
        if target_cmd is not None and target_cmd.path not in (
                "cli update", "cli check-update", "cli has-command", "cli self-uninstall"):
            appctl_system.maybe_auto_update(VERSION, _auto_update)

    if alias is not None:
        out.write_log("Info", "Invocation: %s %s" % (BIN, alias))
        code = dispatch_alias(alias, cfg, argv, values, runtime)
        if code is not None:
            return code

    if not positionals:
        out.write_log("Info", "Invocation: %s" % BIN)
        render_help(ROOT)
        return 0

    cmd, args = resolve(positionals, honor_disabled=True)
    out.write_log("Info", "Invocation: %s %s" % (BIN, cmd.path))
    debug("Running command: %s" % cmd.path, group="commands")
    # Global values that the command itself declares are also handed to it.
    declared = {p["name"] for p in cmd.params if p["type"] in ("assoc", "flag")}
    given = {k for k, _ in assoc_list}
    for key, value in runtime.items():
        if key in declared and key not in given and not isinstance(value, list) \
                and value is not None:
            assoc_list.append((key, value))
    STATE["assoc_order"] = list(assoc_list)
    return run_command(cmd, args, assoc_list, runtime)


if __name__ == "__main__":
    try:
        code = main()
    except AppctlExit as e:
        code = e.code
    except SynopsisError as e:
        out.write_error(str(e))
        code = 1
    except KeyboardInterrupt:
        code = 130
    except BrokenPipeError:
        code = 0
    sys.stdout.flush()
    sys.exit(code if isinstance(code, int) else 0)
