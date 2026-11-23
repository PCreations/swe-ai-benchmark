#!/usr/bin/env python3
"""appctl - hierarchical command-line dispatcher."""

import json
import os
import re
import sys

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


def out(msg=""):
    sys.stdout.write(msg + "\n")


def error(msg, code=1):
    sys.stderr.write("Error: " + msg + "\n")
    raise Exit(code)


def warning(msg):
    sys.stderr.write("Warning: " + msg + "\n")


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

GLOBAL_PARAMS = {
    # name: takes value?
    "path": True,
    "url": True,
    "ssh": True,
    "http": True,
    "user": True,
    "skip-plugins": False,
    "skip-themes": False,
    "skip-packages": False,
    "require": True,
    "exec": True,
    "context": True,
    "color": False,
    "debug": False,
    "prompt": False,
    "quiet": False,
}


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
            runtime[gkey] = value if gkey == key else True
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
                  for k, v in sorted(GLOBAL_PARAMS.items())]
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

def resolve(root, positionals):
    """Return (command, remaining positionals) or raise via error()."""
    cmd = root
    rest = list(positionals)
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
        rest.pop(0)
    return cmd, rest


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------

def generic_handler(cmd, args, assoc, runtime):
    payload = {"command": cmd.path, "args": args, "assoc_args": assoc}
    if not runtime.get("quiet"):
        out("Success: Ran '%s %s'." % (PROG, cmd.path))
        out(json.dumps(payload, sort_keys=True))


def cli_version(cmd, args, assoc, runtime):
    out("%s %s" % (PROG, VERSION))


def cli_info(cmd, args, assoc, runtime):
    info = [
        ("OS", sys.platform),
        ("Python binary", sys.executable),
        ("Python version", sys.version.split()[0]),
        ("%s version" % PROG, VERSION),
    ]
    if assoc.get("format") == "json":
        out(json.dumps(dict(info), sort_keys=True))
        return
    width = max(len(k) for k, _ in info) + 1
    for k, v in info:
        out("%-*s %s" % (width, k + ":", v))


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
    leaf(cli, "info", "[--format=<format>]", "Prints various details about the environment.",
         handler=cli_info, defaults={"format": "list"})
    leaf(cli, "version", "", "Prints appctl version.", handler=cli_version)
    leaf(cli, "check-update", "[--patch] [--minor] [--major] [--field=<field>] [--fields=<fields>] [--format=<format>]",
         "Checks to see if there is a newer version of appctl available.",
         defaults={"format": "table"})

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
         "Lists variables, constants, and file includes.", defaults={"format": "table"})
    leaf(config, "set", "<name> <value> [--add] [--raw] [--anchor=<anchor>] [--type=<type>]",
         "Sets the value of a specific constant or variable.",
         defaults={"type": "all"})

    # db
    db = group(root, "db", "Performs basic database operations.")
    leaf(db, "check", "", "Checks the current status of the database.")
    leaf(db, "create", "", "Creates a new database.")
    leaf(db, "drop", "[--yes]", "Deletes the existing database.")
    leaf(db, "export", "[<file>] [--tables=<tables>] [--porcelain]", "Exports the database to a file.")
    leaf(db, "import", "[<file>] [--skip-optimization]", "Imports a database from a file.")
    leaf(db, "query", "[<sql>]", "Executes a SQL query against the database.")
    leaf(db, "reset", "[--yes]", "Removes all tables from the database.")

    # eval
    leaf(root, "eval", "<code> [--skip-app]", "Executes arbitrary code.")
    leaf(root, "eval-file", "<file> [<arg>...] [--skip-app] [--use-include]",
         "Loads and executes a file.")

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
         "Lists options and their values.", defaults={"format": "table"})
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
         "Gets details about an installed plugin.", defaults={"format": "table"})
    leaf(plugin, "install", "<plugin|zip|url>... [--version=<version>] [--force] [--activate] "
         "[--activate-network] [--insecure]",
         "Installs one or more plugins.")
    leaf(plugin, "is-installed", "<plugin>", "Checks if a given plugin is installed.")
    leaf(plugin, "list", "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>] [--status=<status>]",
         "Gets a list of plugins.", defaults={"format": "table"})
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
         "Gets details about a post.", defaults={"format": "table"})
    leaf(post, "list", "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>]",
         "Gets a list of posts.", defaults={"format": "table"})
    leaf(post, "update", "<id>... [<file>] --<field>=<value> [--defer-term-counting]",
         "Updates one or more existing posts.")

    # site
    site = group(root, "site", "Creates, deletes, empties, moderates, and lists one or more sites.")
    leaf(site, "activate", "<id>...", "Activates one or more sites.")
    leaf(site, "create", "<site-name> --type=<type> [--slug=<slug>] [--title=<title>] [--email=<email>] "
         "[--network_id=<network-id>] [--private] [--porcelain]",
         "Creates a site in a multisite installation.",
         defaults={"network_id": "1"})
    leaf(site, "deactivate", "<id>...", "Deactivates one or more sites.")
    leaf(site, "delete", "[<site-id>] [--slug=<slug>] [--yes] [--keep-tables]",
         "Deletes a site in a multisite installation.")
    leaf(site, "empty", "[--uploads] [--yes]",
         "Empties a site of its content (posts, comments, terms, and meta).")
    leaf(site, "list", "[--network=<id>] [--<field>=<value>] [--site__in=<value>] [--field=<field>] "
         "[--fields=<fields>] [--format=<format>]",
         "Lists all sites in a multisite installation.", alias="ls",
         defaults={"format": "table"})

    # theme
    theme = group(root, "theme", "Manages themes, including installs, activations, and updates.")
    leaf(theme, "activate", "<theme>", "Activates a theme.")
    leaf(theme, "delete", "[<theme>...] [--all] [--force]", "Deletes one or more themes.")
    leaf(theme, "install", "<theme|zip|url>... [--version=<version>] [--force] [--activate] [--insecure]",
         "Installs one or more themes.")
    leaf(theme, "list", "[--<field>=<value>] [--field=<field>] [--fields=<fields>] [--format=<format>]",
         "Gets a list of themes.", defaults={"format": "table"})
    leaf(theme, "status", "[<theme>]", "Reveals the status of one or all themes.")
    leaf(theme, "update", "[<theme>...] [--all] [--exclude=<theme-names>] [--minor] [--patch] "
         "[--format=<format>] [--version=<version>] [--dry-run] [--insecure]",
         "Updates one or more themes.", defaults={"format": "table"})

    # user
    user = group(root, "user", "Manages users, along with their roles, capabilities, and meta.")
    leaf(user, "create", "<user-login> <user-email> [--role=<role>] [--user_pass=<password>] "
         "[--display_name=<name>] [--send-email] [--porcelain]",
         "Creates a new user.", defaults={"role": "subscriber"})
    leaf(user, "delete", "<user>... [--network] [--reassign=<user-id>] [--yes]",
         "Deletes one or more users.")
    leaf(user, "get", "<user> [--field=<field>] [--fields=<fields>] [--format=<format>]",
         "Gets details about a user.", defaults={"format": "table"})
    leaf(user, "list", "[--role=<role>] [--<field>=<value>] [--network] [--field=<field>] "
         "[--fields=<fields>] [--format=<format>]",
         "Lists users.", defaults={"format": "table"})
    leaf(user, "update", "<user>... [--user_pass=<password>] [--user_nicename=<nice_name>] "
         "[--user_url=<url>] [--user_email=<email>] [--display_name=<display_name>] "
         "[--role=<role>] --<field>=<value> [--skip-email]",
         "Updates an existing user.")

    return root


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


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    root = build_tree()
    try:
        argv = rewrite_args(argv)
        positionals, assoc_list, runtime = split_args(argv)
        if not positionals:
            show_help(root)
            return 0
        cmd, rest = resolve(root, positionals)
        if cmd.handler is None:
            if rest:
                # Unreachable: resolve() errors on unknown subcommands.
                error("Too many positional arguments: " + " ".join(rest))
            show_composite_usage(cmd)
            return 0
        args, assoc = validate_and_prepare(cmd, rest, assoc_list)
        cmd.handler(cmd, args, assoc, runtime)
        return 0
    except Exit as exc:
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
