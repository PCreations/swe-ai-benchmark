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


_START_TIME = None


def debug(msg, runtime):
    flag = runtime.get("debug") if runtime else False
    if not flag or str(flag).lower() in ("false", "0", "no", "off"):
        return
    import time
    global _START_TIME
    if _START_TIME is None:
        _START_TIME = time.time()
    sys.stderr.write("Debug: %s (%.3fs)\n" % (msg, time.time() - _START_TIME))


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
    "skip-tty": _p(False, True, default=False),
    "custom-compose": _p(False, True),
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
        ("%s root dir" % PROG, get_root_dir()),
        ("%s packages dir" % PROG, get_packages_dir()),
        ("%s global config" % PROG, CONTEXT.get("global_path") or ""),
        ("%s project config" % PROG, CONTEXT.get("project_path") or ""),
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
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        code = subprocess.call(cmd)
    except OSError as exc:
        sys.stderr.write("Error: Cannot connect over SSH using provided "
                         "configuration.\n")
        return 255
    if code == 255:
        sys.stderr.write("Error: Cannot connect over SSH using provided "
                         "configuration.\n")
    return code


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


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    argv = list(argv)
    try:
        load_environment()
        alias, argv = extract_alias(argv)
        if alias:
            return run_alias(alias, argv)
        return run_command(argv)
    except Exit as exc:
        return exc.code


def run_command(argv, alias_params=None):
    root = build_tree()
    try:
        argv = rewrite_args(argv)
        positionals, assoc_list, cli_runtime = split_args(argv)
        runtime = dict(CONTEXT.get("config") or {})
        runtime.update(alias_params or {})
        runtime.update(cli_runtime)
        if True:
            debug("Using global config: %s"
                  % (CONTEXT.get("global_path") or "none"), runtime)
            debug("Using project config: %s"
                  % (CONTEXT.get("project_path") or "none"), runtime)
            debug("Packages directory: %s" % get_packages_dir(), runtime)
        if not positionals:
            show_help(root)
            return 0
        cmd, rest = resolve(root, positionals,
                            disabled=runtime.get("disabled_commands"))
        if cmd.handler is None:
            if rest:
                # Unreachable: resolve() errors on unknown subcommands.
                error("Too many positional arguments: " + " ".join(rest))
            show_composite_usage(cmd)
            return 0
        args, assoc = validate_and_prepare(cmd, rest, assoc_list)
        debug("Running command: %s" % cmd.path, runtime)
        cmd.handler(cmd, args, assoc, runtime)
        return 0
    except Exit as exc:
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
