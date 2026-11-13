#!/usr/bin/env python3
"""appctl - hierarchical command-line dispatcher."""

import os
import re
import sys

VERSION = "1.0.0"
PROG = "appctl"


class CommandError(Exception):
    """Fatal error: message printed to STDERR as 'Error: <msg>', exit 1."""


class SynopsisError(ValueError):
    """Raised when a synopsis contains a malformed token."""


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

class Runtime:
    quiet = False


def out(msg=""):
    if not Runtime.quiet:
        sys.stdout.write(msg + "\n")


def success(msg):
    out("Success: " + msg)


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

        # 1. Required positionals.
        required = sum(1 for p in positionals if not p["optional"])
        if len(args) < required:
            self.show_usage(sys.stdout)
            raise SystemExit(1)

        # 2. Excess positionals.
        has_repeating = any(p["repeating"] for p in positionals)
        if not has_repeating and len(args) > len(positionals):
            extra = args[len(positionals):]
            raise CommandError("Too many positional arguments: " + " ".join(extra))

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


def h_cli_version(cmd, args, assoc):
    out("%s %s" % (PROG, VERSION))
    return 0


def h_cli_info(cmd, args, assoc):
    fmt = assoc.get("format", "list")
    info = [
        ("OS", sys.platform),
        ("Python binary", sys.executable),
        ("Python version", sys.version.split()[0]),
        ("appctl version", VERSION),
    ]
    if fmt == "json":
        import json
        out(json.dumps({k: v for k, v in info}))
    else:
        for k, v in info:
            out("%s:\t%s" % (k, v))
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
        target = " ".join("'%s'" % a for a in args)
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
    out(" ".join(args))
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
                     synopsis="[<command>...]", handler=h_help))

    # cli
    cli = group("cli", "Review current appctl info, check for updates, or see defined aliases.")
    leaf(cli, "version", "Print appctl version.", handler=h_cli_version)
    leaf(cli, "info", "Print various details about the appctl environment.",
         "[--format=<format>]", h_cli_info, defaults={"format": "list"})
    leaf(cli, "has-command", "Detects if a command exists.", "<command-name>", h_cli_has_command)
    leaf(cli, "check-update", "Checks for appctl updates.",
         "[--patch] [--minor] [--major] [--field=<field>] [--format=<format>]",
         make_generic("update check complete"), defaults={"format": "table"})

    # site
    site = group("site", "Creates, deletes, empties, and lists sites.")
    leaf(site, "create", "Creates a site.",
         "<site-name> [--type=<type>] [--title=<title>] [--email=<email>] [--[no-]private] [--force]",
         make_generic("created"), defaults={"type": "standard"})
    leaf(site, "delete", "Deletes one or more sites.", "<site-name>... [--keep-tables] [--yes]",
         make_generic("deleted"))
    leaf(site, "empty", "Empties a site of its content.", "<site-name> [--uploads] [--yes]",
         make_generic("emptied"))
    leaf(site, "list", "Lists all sites.",
         "[--field=<field>] [--fields=<fields>] [--format=<format>]", h_list,
         alias="ls", defaults={"format": "table"})
    leaf(site, "update", "Updates one or more sites.", "<site-name>... --<field>=<value>",
         make_generic("updated"))
    leaf(site, "activate", "Activates one or more sites.", "<site-name>...", make_generic("activated"))
    leaf(site, "deactivate", "Deactivates one or more sites.", "<site-name>...",
         make_generic("deactivated"))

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
         "[<filter>...] [--fields=<fields>] [--format=<format>] [--strict]", h_list,
         defaults={"format": "table"})
    leaf(config, "create", "Generates a configuration file.",
         "--dbname=<dbname> --dbuser=<dbuser> [--dbpass=<dbpass>] [--dbhost=<dbhost>] [--force]",
         make_generic("created"), defaults={"dbhost": "localhost"})
    leaf(config, "path", "Gets the path to the configuration file.", "", h_get)

    # db
    db = group("db", "Performs basic database operations.")
    leaf(db, "create", "Creates a new database.", "", make_generic("created"))
    leaf(db, "drop", "Deletes the existing database.", "[--yes]", make_generic("dropped"))
    leaf(db, "reset", "Removes all tables from the database.", "[--yes]", make_generic("reset"))
    leaf(db, "check", "Checks the current status of the database.", "", make_generic("checked"))
    leaf(db, "export", "Exports the database to a file or to STDOUT.",
         "[<file>] [--tables=<tables>] [--exclude_tables=<tables>] [--porcelain]",
         make_generic("exported"))
    leaf(db, "import", "Imports a database from a file or from STDIN.",
         "[<file>] [--skip-optimization]", make_generic("imported"))
    leaf(db, "query", "Executes a SQL query against the database.", "[<sql>]", h_eval)
    leaf(db, "size", "Displays the database name and size.",
         "[--size_format=<format>] [--tables] [--format=<format>]", h_get,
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
         "[--fields=<fields>] [--format=<format>]", h_list, defaults={"format": "table"})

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
         h_list, defaults={"format": "table"})
    leaf(plugin, "get", "Gets details about an installed plugin.",
         "<plugin> [--field=<field>] [--fields=<fields>] [--format=<format>]", h_get,
         defaults={"format": "table"})
    leaf(plugin, "search", "Searches the plugin directory.",
         "<search> [--page=<page>] [--per-page=<per-page>] [--field=<field>] [--fields=<fields>] "
         "[--format=<format>]", h_list, defaults={"page": "1", "per-page": "10", "format": "table"})

    # post
    post = group("post", "Manages posts, content, and meta.")
    leaf(post, "create", "Creates a new post.", "[--<field>=<value>] [--porcelain]",
         make_generic("created"))
    leaf(post, "delete", "Deletes an existing post.", "<id>... [--force] [--defer-term-counting]",
         make_generic("deleted"))
    leaf(post, "get", "Gets details about a post.",
         "<id> [--field=<field>] [--fields=<fields>] [--format=<format>]", h_get,
         defaults={"format": "table"})
    leaf(post, "list", "Gets a list of posts.",
         "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>]", h_list,
         defaults={"format": "table"})
    leaf(post, "update", "Updates one or more existing posts.", "<id>... --<field>=<value>",
         make_generic("updated"))

    # rewrite
    rewrite = group("rewrite", "Lists or flushes the site's rewrite rules.")
    leaf(rewrite, "flush", "Flushes rewrite rules.", "[--hard]", make_generic("flushed"))
    leaf(rewrite, "list", "Gets a list of the current rewrite rules.",
         "[--match=<url>] [--source=<source>] [--fields=<fields>] [--format=<format>]", h_list,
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
         "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>]", h_list,
         defaults={"format": "table"})
    leaf(theme, "update", "Updates one or more themes.",
         "[<theme>...] [--all] [--dry-run] [--version=<version>]", make_generic("updated"))
    mod = theme.add(Command("mod", shortdesc="Sets, gets, and removes theme mods."))
    leaf(mod, "get", "Gets one or more theme mods.", "[<mod>...] [--field=<field>] [--all] [--format=<format>]",
         h_get, defaults={"format": "table"})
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
         make_generic("deleted"))
    leaf(user, "get", "Gets details about a user.",
         "<user> [--field=<field>] [--fields=<fields>] [--format=<format>]", h_get,
         defaults={"format": "table"})
    leaf(user, "list", "Lists users.",
         "[--role=<role>] [--<field>=<value>] [--network] [--field=<field>] [--fields=<fields>] "
         "[--format=<format>]", h_list, defaults={"format": "table"})
    leaf(user, "update", "Updates an existing user.", "<user>... --<field>=<value> [--skip-email]",
         make_generic("updated"))
    leaf(user, "set-role", "Sets the user role.", "<user> [<role>]", make_generic("role set"))

    # media
    media = group("media", "Imports files as attachments and regenerates thumbnails.")
    leaf(media, "import", "Creates attachments from local files or URLs.",
         "<file>... [--post_id=<post_id>] [--title=<title>] [--porcelain]", make_generic("imported"))
    leaf(media, "regenerate", "Regenerates thumbnails for one or more attachments.",
         "[<attachment-id>...] [--image_size=<image_size>] [--skip-delete] [--only-missing] [--yes]",
         make_generic("regenerated"))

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


def apply_runtime(runtime):
    if runtime.get("quiet") is True:
        Runtime.quiet = True


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    strict = bool(os.environ.get("APPCTL_STRICT_ARGS_MODE"))
    root = build_tree()

    argv = rewrite_args(list(argv))
    positional, assoc_list, runtime = parse_args(argv, strict)
    apply_runtime(runtime)
    assoc = {}
    for k, v in assoc_list:
        assoc[k] = v

    try:
        if not positional:
            if assoc:
                # Flags without any command: treat like an unknown invocation of root.
                key = next(iter(assoc))
                raise CommandError("Parameter errors:\nunknown --%s parameter" % key)
            out(render_root_help(root))
            return 0
        cmd, rest = resolve(root, positional)
        if cmd.handler is None:
            cmd.show_usage(sys.stdout)
            return 0
        rc = cmd.invoke(rest, assoc)
        return rc or 0
    except CommandError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(0)
