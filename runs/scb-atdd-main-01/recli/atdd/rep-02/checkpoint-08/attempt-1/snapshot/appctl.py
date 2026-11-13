#!/usr/bin/env python3
"""appctl - hierarchical command-line dispatcher."""

import json
import os
import platform
import re
import shlex
import subprocess
import sys

import appctl_config
from appctl_config import ALIAS_RE, ConfigError
from appctl_cache import FileCache
import appctl_db
from appctl_db import DBError
from appctl_extract import extract, validate_archive
from appctl_output import OUT, OutputError, format_items, to_yaml
import appctl_system
import appctl_docker
import appctl_upgrade
from appctl_upgrade import UpgradeError

VERSION = "1.0.0"

# Global runtime configuration parameters (accepted by every command).
GLOBAL_PARAMS = {
    "path": "value",
    "url": "value",
    "user": "value",
    "debug": "flag",
    "quiet": "flag",
    "color": "flag",
}

# Deprecated global parameters remain functional but warn when used at runtime.
DEPRECATED_PARAMS = set()
# Hidden global parameters remain functional but never appear in help output.
HIDDEN_PARAMS = set()

CONFIG = None


class AppError(Exception):
    def __init__(self, message, code=1, sensitive=False):
        super().__init__(message)
        self.message = message
        self.code = code
        self.sensitive = sensitive


# ---------------------------------------------------------------------------
# Synopsis parsing
# ---------------------------------------------------------------------------

class SynToken:
    def __init__(self, kind, name=None, optional=False, repeating=False,
                 negatable=False, default=None):
        self.kind = kind  # positional | assoc | flag | generic
        self.name = name
        self.optional = optional
        self.repeating = repeating
        self.negatable = negatable
        self.default = default


_POS_RE = re.compile(r"^<([A-Za-z0-9_-]+)>$")
_ASSOC_RE = re.compile(r"^--([A-Za-z0-9_-]+)=<([A-Za-z0-9_-]+)>$")
_FLAG_RE = re.compile(r"^--(\[no-\])?([A-Za-z0-9_-]+)$")
_GENERIC_RE = re.compile(r"^--<field>=<value>$")


def parse_synopsis(synopsis):
    tokens = []
    for raw in synopsis.split():
        tok = raw
        optional = False
        repeating = False
        if tok.endswith("..."):
            repeating = True
            tok = tok[:-3]
        if tok.startswith("[") and tok.endswith("]"):
            optional = True
            tok = tok[1:-1]
        if tok.endswith("..."):
            repeating = True
            tok = tok[:-3]
        if _GENERIC_RE.match(tok):
            tokens.append(SynToken("generic", optional=optional,
                                   repeating=repeating))
            continue
        m = _POS_RE.match(tok)
        if m:
            tokens.append(SynToken("positional", m.group(1), optional,
                                   repeating))
            continue
        m = _ASSOC_RE.match(tok)
        if m:
            tokens.append(SynToken("assoc", m.group(1), optional, repeating))
            continue
        m = _FLAG_RE.match(tok)
        if m:
            tokens.append(SynToken("flag", m.group(2), True, repeating,
                                   negatable=bool(m.group(1))))
            continue
        raise ValueError("Invalid synopsis token: %s" % raw)
    return tokens


# ---------------------------------------------------------------------------
# Command tree
# ---------------------------------------------------------------------------

class Command:
    def __init__(self, name, shortdesc="", synopsis="", handler=None,
                 alias=None, defaults=None, parent=None):
        self.name = name
        self.shortdesc = shortdesc
        self.synopsis = synopsis
        self.handler = handler
        self.alias = alias
        self.defaults = defaults or {}
        self.parent = parent
        self.subcommands = {}
        self.tokens = parse_synopsis(synopsis)

    @property
    def path(self):
        parts = []
        node = self
        while node is not None and node.parent is not None:
            parts.append(node.name)
            node = node.parent
        return " ".join(reversed(parts))

    def find_sub(self, name):
        if name in self.subcommands:
            return self.subcommands[name]
        for sub in self.subcommands.values():
            if sub.alias and sub.alias == name:
                return sub
        return None

    def sorted_subs(self):
        return sorted(self.subcommands.values(),
                      key=lambda c: (c.name.lower(), c.name))

    def usage_line(self):
        parts = ["usage: appctl", self.path]
        if self.subcommands and not self.handler:
            parts.append("<command>")
        elif self.synopsis:
            parts.append(self.synopsis)
        return " ".join(p for p in parts if p)


ROOT = Command("appctl")


def register(path, shortdesc="", synopsis="", handler=None, alias=None,
             defaults=None):
    parts = path.split()
    node = ROOT
    for part in parts[:-1]:
        child = node.subcommands.get(part)
        if child is None:
            child = Command(part, parent=node)
            node.subcommands[part] = child
        node = child
    leaf = parts[-1]
    existing = node.subcommands.get(leaf)
    cmd = Command(leaf, shortdesc, synopsis, handler, alias, defaults, node)
    if existing is not None:
        cmd.subcommands = existing.subcommands
        for sub in cmd.subcommands.values():
            sub.parent = cmd
    node.subcommands[leaf] = cmd
    return cmd


# ---------------------------------------------------------------------------
# Suggestions
# ---------------------------------------------------------------------------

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
    best_dist = None
    for cand in sorted(set(candidates)):
        d = levenshtein(word.lower(), cand.lower())
        if d <= threshold and (best_dist is None or d < best_dist):
            best, best_dist = cand, d
    return best


# Curated synonyms: input -> suggested command path (relative to parent).
SYNONYMS = {
    "": {
        "ver": "cli version",
        "about": "cli info",
        "man": "help",
    },
    "site": {
        "new": "create",
        "add": "create",
        "remove": "delete",
        "rm": "delete",
        "ls": "list",
    },
}


def synonym_for(parent, word):
    target = SYNONYMS.get(parent.path, {}).get(word)
    if not target:
        return None
    node = parent
    for part in target.split():
        node = node.subcommands.get(part) if node else None
    return target if node is not None else None


# ---------------------------------------------------------------------------
# Argument parsing / validation
# ---------------------------------------------------------------------------

def split_args(argv, strict):
    """Split argv into (positional, assoc dict list, global runtime config)."""
    positional = []
    assoc = []  # list of (key, value) where value True/False for flags
    runtime = {}
    seen_positional = False
    for arg in argv:
        if arg.startswith("--") and len(arg) > 2:
            body = arg[2:]
            if "=" in body:
                key, value = body.split("=", 1)
            else:
                key, value = body, True
                if key.startswith("no-"):
                    key, value = key[3:], False
            is_global = key in GLOBAL_PARAMS
            if is_global and (not strict or not seen_positional):
                runtime[key] = value
            else:
                assoc.append((key, value, arg))
        else:
            positional.append(arg)
            seen_positional = True
    return positional, assoc, runtime


def read_stdin_value(assoc):
    """Fallback for a missing positional: read its value from STDIN."""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return None
        raw = sys.stdin.read()
    except (OSError, ValueError):
        return None
    fmt = None
    for key, value, _ in assoc:
        if key == "format":
            fmt = value
    if fmt == "json":
        if raw.strip() == "":
            return None
        try:
            value = json.loads(raw)
        except ValueError:
            raise AppError("Error: Invalid JSON: %s" % raw.rstrip("\r\n"),
                           sensitive=True)
        if isinstance(value, (dict, list)):
            return json.dumps(value)
        if value is None:
            return None
        return str(value)
    value = raw.rstrip("\r\n")
    if value.strip() == "":
        return None
    return value


def validate(cmd, positional, assoc):
    tokens = cmd.tokens
    pos_tokens = [t for t in tokens if t.kind == "positional"]
    named = {t.name: t for t in tokens if t.kind in ("assoc", "flag")}
    has_generic = any(t.kind == "generic" for t in tokens)

    # Positional checks
    required = [t for t in pos_tokens if not t.optional]
    if len(positional) < len(required):
        value = read_stdin_value(assoc)
        if value is not None:
            positional = list(positional) + [value]
    if len(positional) < len(required):
        print(cmd.usage_line())
        raise AppError(None)
    repeating = any(t.repeating for t in pos_tokens)
    if not repeating and len(positional) > len(pos_tokens):
        extra = positional[len(pos_tokens):]
        raise AppError("Error: Too many positional arguments: %s"
                       % " ".join(extra))

    errors = []
    values = {}
    for key, value, raw in assoc:
        tok = named.get(key)
        if tok is None:
            if has_generic and value is not True and value is not False:
                values[key] = value
                continue
            msg = "unknown --%s parameter" % key
            sugg = suggest(key, [n for n in list(named) + list(GLOBAL_PARAMS) if n != key])
            if sugg:
                msg += "\nDid you mean '--%s'?" % sugg
            errors.append(msg)
            continue
        if tok.kind == "flag":
            if value is False and not tok.negatable and False:
                pass
            if value is not True and value is not False:
                low = str(value).lower()
                value = low not in ("0", "false", "no", "")
            values[key] = value
        else:
            if value is True or value is False:
                value = "" if value is True else value
            if tok.repeating:
                values.setdefault(key, []).append(value)
            else:
                values[key] = value

    for name, tok in named.items():
        if tok.kind == "assoc" and not tok.optional:
            v = values.get(name)
            if v is None or v == "" or v == []:
                errors.append("missing --%s parameter" % name)

    if errors:
        lines = ["Error: Parameter errors:"]
        for e in errors:
            lines.extend(" " + l for l in e.split("\n"))
        raise AppError("\n".join(lines))

    # Apply defaults
    for name, default in cmd.defaults.items():
        if name not in values:
            values[name] = default
    for tok in named.values():
        if tok.kind == "flag" and tok.name not in values \
                and tok.name not in cmd.defaults:
            pass
    return positional, values


# ---------------------------------------------------------------------------
# Help rendering
# ---------------------------------------------------------------------------

def format_listing(commands):
    if not commands:
        return []
    width = max(len(c.name) for c in commands)
    return [("  %s  %s" % (c.name.ljust(width), c.shortdesc)).rstrip()
            for c in commands]


def render_help(cmd):
    lines = []
    if cmd is ROOT:
        lines.append("usage: appctl <command> [<subcommand>] [<args>]")
        lines.append("")
        lines.append("Available commands:")
        lines.extend(format_listing(ROOT.sorted_subs()))
        lines.append("")
        lines.append("See 'appctl help <command>' for more information "
                     "on a specific command.")
        return "\n".join(lines)
    lines.append(cmd.usage_line())
    if cmd.shortdesc:
        lines.append("")
        lines.append(cmd.shortdesc)
    if cmd.alias:
        lines.append("")
        lines.append("Alias: %s" % cmd.alias)
    if cmd.subcommands:
        lines.append("")
        lines.append("Available subcommands:")
        lines.extend(format_listing(cmd.sorted_subs()))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------

def cmd_help(args, assoc, runtime):
    node = ROOT
    for i, part in enumerate(args):
        nxt = node.find_sub(part)
        if nxt is None:
            raise unknown_command_error(node, part)
        node = nxt
    print(render_help(node))


def cmd_cli_version(args, assoc, runtime):
    print(VERSION)


def _info_items():
    pk = appctl_config.packages_dir()
    gpath = CONFIG.global_path if CONFIG is not None and \
        CONFIG.global_path else appctl_config.global_config_path()
    ppath = CONFIG.project_path if CONFIG is not None else None
    return [
        ("os", "OS", "%s %s" % (appctl_system.host_os(), platform.release())),
        ("shell", "Shell", os.environ.get("SHELL")),
        ("runtime_binary", "Runtime binary",
         appctl_system.resolve_runtime_bin()),
        ("runtime_path", "Runtime path", appctl_system.runtime_path()),
        ("python_binary", "Python binary", sys.executable),
        ("python_version", "Python version", platform.python_version()),
        ("global_config_path", "Global config", gpath),
        ("project_config_path", "Project config", ppath),
        ("root_dir", "Root dir", appctl_config.root_dir()),
        ("packages_dir", "Packages dir", pk if os.path.isdir(pk) else None),
        ("program_dir", "Program dir", os.path.dirname(
            os.path.abspath(__file__))),
        ("version", "AppCtl version", VERSION),
        ("nightly", "Nightly build", appctl_system.is_nightly(VERSION)),
    ]


def cmd_cli_info(args, assoc, runtime):
    fmt = assoc.get("format") or "list"
    items = _info_items()
    if fmt == "json":
        print(json.dumps({k: v for k, _, v in items}, indent=4))
    elif fmt == "list":
        width = max(len(label) for _, label, _ in items) + 1
        for _, label, v in items:
            if v is None:
                v = ""
            elif v is True or v is False:
                v = "yes" if v else "no"
            print(("%s %s" % ((label + ":").ljust(width), v)).rstrip())
    else:
        raise AppError("Error: Invalid format: %s." % fmt)


# -- check-update / update ---------------------------------------------------

UPDATE_FIELDS = ["version", "update_type", "package_url"]


def _update_filter(assoc):
    kind = None
    for key, value in assoc.items():  # insertion order == command line order
        if key in ("patch", "minor", "major") and value is True:
            kind = key
    return kind


def cmd_cli_check_update(args, assoc, runtime):
    kind = _update_filter(assoc)
    fmt = assoc.get("format") or "table"
    field = assoc.get("field")
    fields = assoc.get("fields")
    updates = appctl_system.available_updates(VERSION, kind)
    if not updates and fmt == "table" and field is None:
        if kind:
            OUT.success("AppCtl is at the latest %s version." % kind)
        else:
            OUT.success("AppCtl is at the latest version.")
        return 0
    text = format_items(updates, fmt, fields, field, UPDATE_FIELDS,
                        id_field="version")
    if text != "":
        print(text)
    return 0


def cmd_cli_update(args, assoc, runtime):
    archive = assoc.get("archive")
    if archive is not None:
        return _update_from_archive(archive, runtime)
    if appctl_system.is_macos():
        raise AppError(appctl_system.UPDATE_REFUSED)
    if assoc.get("nightly"):
        rel = appctl_system.nightly_release()
        if rel is None:
            raise AppError("Error: Unable to find a nightly build.")
    elif assoc.get("stable"):
        rel = appctl_system.latest_stable()
        if rel is None or (not appctl_system.is_nightly(VERSION) and
                           appctl_system.compare_versions(
                               rel["version"], VERSION) != 1):
            OUT.success("AppCtl is at the latest version.")
            return 0
    else:
        updates = appctl_system.available_updates(VERSION)
        if not updates:
            OUT.success("AppCtl is at the latest version.")
            return 0
        rel = max(updates, key=lambda u: appctl_system.version_key(
            u["version"]) or ((0, 0, 0), (0,)))
        print("New version available: %s (%s)." % (rel["version"],
                                                   rel.get("update_type")))
    if not OUT.confirm("You are currently using AppCtl %s. Update to %s?"
                       % (VERSION, rel["version"]), assoc):
        return 0
    OUT.log("Downloading %s" % rel.get("package_url"))
    expected = rel["version"] if not assoc.get("nightly") else None
    new = appctl_system.install_update(rel.get("package_url"), expected)
    OUT.success("Updated AppCtl to %s." % new)
    return 0


def _update_from_archive(archive, runtime):
    if archive == "" or archive is True:
        raise AppError("Error: Parameter errors:\n missing --archive "
                       "parameter")
    validate_archive(archive)
    cache = FileCache()
    cache.clean()
    dest = runtime.get("path")
    if dest is None or dest is True or dest is False or dest == "":
        dest = os.getcwd()
    dest = os.path.abspath(os.path.expanduser(str(dest)))
    OUT.debug_msg("Extracting '%s' to '%s'." % (archive, dest), "update")
    extract(archive, dest)
    OUT.success("Extracted '%s' to '%s'." % (archive, dest))
    return 0


# -- param-dump / cmd-dump / has-command ---------------------------------------

PARAM_DESCS = {
    "path": "Path to the project.",
    "url": "URL of the site.",
    "user": "Run the command as a given user.",
    "debug": "Show all debug output.",
    "quiet": "Suppress informational messages.",
    "color": "Whether to colorize the output.",
}


def param_spec():
    specs = {}
    names = set(GLOBAL_PARAMS) | set(appctl_config.GLOBAL_PARAM_SPECS)
    for name in sorted(names):
        if name in HIDDEN_PARAMS:
            continue
        cs = appctl_config.GLOBAL_PARAM_SPECS.get(name, {})
        kind = GLOBAL_PARAMS.get(name)
        if kind == "value":
            rt = "=<%s>" % name
        elif kind == "flag" or cs.get("runtime"):
            rt = ""
        else:
            rt = False
        specs[name] = {
            "runtime": rt,
            "file": "<%s>" % name if cs.get("file") else False,
            "default": cs.get("default"),
            "multiple": isinstance(cs.get("default"), list),
            "desc": PARAM_DESCS.get(name, "The %s setting." % name),
            "deprecated": name in DEPRECATED_PARAMS,
        }
    return specs


def var_export(value, indent=0):
    pad = "  " * indent
    if isinstance(value, dict) or isinstance(value, list):
        items = value.items() if isinstance(value, dict) else enumerate(value)
        lines = ["array ("]
        for k, v in items:
            key = var_export(k) if isinstance(k, str) else str(k)
            if isinstance(v, (dict, list)):
                lines.append("%s  %s => " % (pad, key))
                lines.append("%s  %s," % (pad, var_export(v, indent + 1)))
            else:
                lines.append("%s  %s => %s," % (pad, key, var_export(v)))
        lines.append(pad + ")")
        return "\n".join(lines)
    if value is None:
        return "NULL"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return repr(value)
    return "'%s'" % str(value).replace("\\", "\\\\").replace("'", "\\'")


def cmd_cli_param_dump(args, assoc, runtime):
    specs = param_spec()
    if assoc.get("with-values"):
        values = dict(CONFIG.values) if CONFIG is not None else {}
        for name, spec in specs.items():
            cur = runtime.get(name, values.get(name, spec["default"]))
            spec["current"] = cur
    fmt = assoc.get("format") or "json"
    if fmt == "json":
        print(json.dumps(specs))
    elif fmt == "var_export":
        print(var_export(specs))
    else:
        raise AppError("Error: Invalid format: %s." % fmt)


def _cmd_node(cmd):
    node = {
        "name": cmd.name,
        "description": cmd.shortdesc,
        "longdesc": getattr(cmd, "longdesc", "") or "",
    }
    if cmd.handler is not None:
        node["synopsis"] = cmd.synopsis
    if cmd.alias:
        node["alias"] = cmd.alias
    node["subcommands"] = [_cmd_node(c) for c in cmd.sorted_subs()]
    return node


def cmd_cli_cmd_dump(args, assoc, runtime):
    root = _cmd_node(ROOT)
    root["description"] = "Manage AppCtl."
    print(json.dumps(root))


def find_command(words):
    node = ROOT
    for w in words:
        nxt = node.find_sub(w)
        if nxt is None:
            return None
        node = nxt
    return node


def cmd_cli_has_command(args, assoc, runtime):
    words = " ".join(args).split()
    return 0 if words and find_command(words) is not None else 1


# -- self-uninstall --------------------------------------------------------

def cmd_cli_self_uninstall(args, assoc, runtime):
    appctl_system.check_requirements()
    if not OUT.confirm("Are you sure you want to remove AppCtl and all its "
                       "sites and data?", assoc):
        return 0
    appctl_system.remove_labeled_resources()
    db = appctl_db.get_db()
    try:
        project_dirs = appctl_upgrade.projects(db)
    except Exception:  # noqa: BLE001
        project_dirs = []
    try:
        db.close()
    except Exception:  # noqa: BLE001
        pass
    OUT.log("Removing AppCtl resources.")
    OUT.log_enabled = False
    import shutil
    for d in project_dirs:
        if d and os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)
    root = appctl_config.root_dir()
    if os.path.isdir(root):
        shutil.rmtree(root, ignore_errors=True)
    if appctl_system.archive_mode():
        try:
            os.unlink(os.path.abspath(sys.argv[0]))
        except OSError:
            pass
    OUT.success("Uninstalled AppCtl.")
    return 0


# -- aliases ---------------------------------------------------------------

def cmd_cli_alias(args, assoc, runtime):
    aliases = CONFIG.aliases if CONFIG is not None else {}
    data = {k: aliases[k] for k in sorted(aliases, key=_alias_key)}
    fmt = assoc.get("format") or "yaml"
    if fmt == "json":
        print(json.dumps(data))
    elif fmt == "yaml":
        print("---\n" + to_yaml(data))
    else:
        raise AppError("Error: Invalid format: %s." % fmt)


# -- completions ---------------------------------------------------------------

def _split_line(text):
    try:
        return shlex.split(text)
    except ValueError:
        try:
            return shlex.split(text + '"')
        except ValueError:
            return text.split()


def completions(line, point, shell="bash"):
    try:
        point = int(point)
    except (TypeError, ValueError):
        point = len(line)
    text = line[:max(0, point)]
    words = _split_line(text)
    if text == "" or text[-1].isspace():
        cur = ""
    else:
        cur = words.pop() if words else ""
    words = words[1:]  # program name
    node = ROOT
    used_positional = 0
    for w in words:
        if w.startswith("-"):
            continue
        nxt = node.find_sub(w) if node.subcommands else None
        if nxt is not None and used_positional == 0:
            node = nxt
        else:
            used_positional += 1
    used = {w[2:].split("=", 1)[0] for w in words if w.startswith("--")}
    out = {}
    if cur.startswith("-"):
        cands = {}
        for tok in node.tokens:
            if tok.kind == "assoc":
                cands["--%s=" % tok.name] = "Parameter"
            elif tok.kind == "flag":
                cands["--%s" % tok.name] = "Flag"
        for name, kind in GLOBAL_PARAMS.items():
            if name in HIDDEN_PARAMS:
                continue
            cands["--%s=" % name if kind == "value" else "--%s" % name] = \
                "Global parameter"
        for c, d in cands.items():
            name = c[2:].rstrip("=")
            if name in used and not any(t.repeating for t in node.tokens
                                        if t.name == name):
                continue
            if c.startswith(cur):
                out[c] = d
    elif node.subcommands and used_positional == 0:
        for sub in node.sorted_subs():
            if sub.name.startswith(cur):
                out[sub.name] = sub.shortdesc or "Command"
        if node is ROOT and CONFIG is not None:
            for name in CONFIG.aliases:
                if name.startswith(cur):
                    out[name] = "Alias"
    else:
        pos = [t for t in node.tokens if t.kind == "positional"]
        if pos and (used_positional < len(pos)
                    or any(t.repeating for t in pos)):
            out["<file>"] = "File"
    names = sorted(out)
    if shell == "zsh":
        return ["%s:%s" % (n.replace(":", "\\:"), out[n]) for n in names]
    return names


def cmd_cli_completions(args, assoc, runtime):
    shell = assoc.get("shell") or "bash"
    if shell not in ("bash", "zsh"):
        raise AppError("Error: Invalid shell: %s. Supported shells: bash, "
                       "zsh." % shell)
    line = assoc.get("line") or ""
    point = assoc.get("point")
    if point in (None, ""):
        point = len(line)
    for s in completions(line, point, shell):
        print(s)
    return 0


def cmd_site_create(args, assoc, runtime):
    OUT.debug_msg("Creating site '%s'." % args[0], "site")
    OUT.success("Created site '%s' (type: %s)." % (args[0], assoc["type"]))


def cmd_site_delete(args, assoc, runtime):
    if not OUT.confirm("Are you sure you want to delete site '%s'?"
                       % args[0], assoc):
        return 0
    OUT.success("Deleted site '%s'." % args[0])


SITE_FIELDS = ["name", "type", "url"]


def cmd_site_list(args, assoc, runtime):
    sites = []  # no persistent site storage yet
    fmt = assoc.get("format", "table")
    field = assoc.get("field")
    fields = assoc.get("fields")
    if not sites and fmt == "table" and field is None:
        if fields:
            format_items(sites, fmt, fields, None, SITE_FIELDS, "site")
        OUT.info("No sites found.")
        return 0
    text = format_items(sites, fmt, fields, field, SITE_FIELDS,
                        prefix="site", id_field="name")
    if text != "":
        print(text)
    return 0


def cmd_config_set(args, assoc, runtime):
    OUT.success("Set '%s' to '%s'." % (args[0], args[1]))


def cmd_config_get(args, assoc, runtime):
    raise AppError("Error: Config key '%s' not set." % args[0])


def cmd_site_config(args, assoc, runtime):
    if assoc.get("services"):
        for name in appctl_docker.config_services(os.getcwd(), CONFIG):
            print(name)
        return 0
    r = appctl_docker.compose(["config"], os.getcwd(), CONFIG)
    if r.stdout:
        sys.stdout.write(r.stdout)
    if r.return_code:
        if r.stderr:
            sys.stderr.write(r.stderr)
        return r.return_code
    return 0


def register_commands():
    register("help", "Get help on appctl commands.", "[<command>...]",
             cmd_help)
    register("cli", "Manage appctl itself.")
    register("cli version", "Print appctl version.", "", cmd_cli_version)
    register("cli info", "Print information about the environment.",
             "[--format=<format>]", cmd_cli_info,
             defaults={"format": "list"})
    register("cli check-update", "Check for newer appctl releases.",
             "[--patch] [--minor] [--major] [--format=<format>] "
             "[--field=<field>] [--fields=<fields>]", cmd_cli_check_update)
    register("cli update", "Update appctl to a newer release.",
             "[--stable] [--nightly] [--yes] [--archive=<archive>]",
             cmd_cli_update)
    register("cli param-dump", "Dump the global parameter specification.",
             "[--with-values] [--format=<format>]", cmd_cli_param_dump)
    register("cli cmd-dump", "Dump the registered command tree.", "",
             cmd_cli_cmd_dump)
    register("cli has-command", "Test whether a command is registered.",
             "<command>...", cmd_cli_has_command)
    register("cli self-uninstall", "Remove appctl and all its resources.",
             "[--yes]", cmd_cli_self_uninstall)
    register("cli alias", "List registered aliases.", "[--format=<format>]",
             cmd_cli_alias, alias="aliases")
    register("cli completions", "Generate tab completion suggestions.",
             "--line=<line> --point=<point> [--shell=<shell>]",
             cmd_cli_completions)
    register("site", "Manage sites.")
    register("site create", "Create a new site.",
             "<site-name> [--type=<type>] [--<field>=<value>]",
             cmd_site_create, alias="new", defaults={"type": "default"})
    register("site delete", "Delete a site.", "<site-name> [--yes]",
             cmd_site_delete, alias="rm")
    register("site list", "List sites.",
             "[--format=<format>] [--field=<field>] [--fields=<fields>]",
             cmd_site_list, alias="ls", defaults={"format": "table"})
    register("site config", "Show the compose configuration of a site.",
             "[--services]", cmd_site_config)
    register("config", "Manage configuration values.")
    register("config get", "Get a configuration value.", "<key>",
             cmd_config_get)
    register("config set", "Set a configuration value.", "<key> <value>",
             cmd_config_set)


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------

def unknown_command_error(parent, word):
    if parent is ROOT:
        msg = ("Error: '%s' is not a registered appctl command. "
               "See 'appctl help' for available commands." % word)
    else:
        msg = ("Error: '%s' is not a registered subcommand of '%s'. "
               "See 'appctl help %s' for available subcommands."
               % (word, parent.path, parent.path))
    sugg = synonym_for(parent, word)
    if sugg is None:
        names = list(parent.subcommands.keys())
        names += [c.alias for c in parent.subcommands.values() if c.alias]
        sugg = suggest(word, names)
    if sugg:
        msg += "\nDid you mean '%s'?" % sugg
    return AppError(msg)


def rewrite(argv):
    argv = list(argv)
    if argv == ["--version"] or (argv and argv[0] == "--version"):
        return ["cli", "version"] + argv[1:]
    if "--help" in argv:
        rest = [a for a in argv if a != "--help"]
        return ["help"] + [a for a in rest if not a.startswith("--")]
    return argv


def dispatch(argv, strict, alias_def=None):
    positional, assoc, runtime = split_args(argv, strict)
    for key in runtime:
        if key in DEPRECATED_PARAMS:
            OUT.warning("The --%s global parameter is deprecated." % key)
    if CONFIG is not None:
        CONFIG.apply_runtime(runtime)
        OUT.configure(CONFIG.values)
        OUT.debug_msg("Loaded global config: %s" % CONFIG.global_path,
                      "bootstrap")
        if CONFIG.project_path:
            OUT.debug_msg("Loaded project config: %s" % CONFIG.project_path,
                          "bootstrap")
    if isinstance(alias_def, dict):
        for key in ("path", "url", "user"):
            if alias_def.get(key) is not None and key not in runtime:
                runtime[key] = alias_def[key]
    if not positional:
        if assoc:
            key = assoc[0][0]
            raise AppError("Error: Parameter errors:\n unknown --%s "
                           "parameter" % key)
        print(render_help(ROOT))
        return 0
    node = ROOT
    idx = 0
    while idx < len(positional) and node.subcommands:
        nxt = node.find_sub(positional[idx])
        if nxt is None:
            if node is ROOT or not node.handler:
                raise unknown_command_error(node, positional[idx])
            break
        node = nxt
        idx += 1
    check_disabled(node)
    family = node.path.split()[0] if node.path else ""
    if family not in EXEMPT_FAMILIES:
        appctl_system.check_requirements()
    if node.handler is None:
        print(render_help(node))
        return 0
    OUT.debug_msg("Running command: %s" % node.path, "commands")
    args, values = validate(node, positional[idx:], assoc)
    rc = node.handler(args, values, runtime)
    OUT.debug_msg("Command '%s' finished." % node.path, "commands")
    return rc or 0


def check_disabled(node):
    if CONFIG is None:
        return
    disabled = CONFIG.disabled_commands
    n = node
    while n is not None and n is not ROOT:
        if n.path in disabled:
            raise AppError("Error: The '%s' command has been disabled."
                           % node.path)
        n = n.parent


# ---------------------------------------------------------------------------
# Aliases
# ---------------------------------------------------------------------------

def _alias_key(name):
    return (name.lower(), name)


def resolve_alias(name, aliases):
    """Return the ordered list of (alias name, definition) to run."""
    if name == "@all" and aliases.get("@all") is None:
        targets = [n for n, d in aliases.items()
                   if n != "@all" and not isinstance(d, list)]
        if not targets:
            raise AppError("Error: Cannot use '@all' when no aliases are "
                           "registered.")
        return [(n, aliases[n]) for n in sorted(targets, key=_alias_key)]
    if not ALIAS_RE.match(name) or name not in aliases:
        msg = "Error: Alias '%s' not found." % name
        sugg = suggest(name, [n for n in aliases if n != name])
        if sugg:
            msg += "\nDid you mean '%s'?" % sugg
        raise AppError(msg)
    definition = aliases[name]
    if isinstance(definition, list):
        members = []
        for m in definition:
            m = str(m)
            if m not in members:
                members.append(m)
        invalid = [m for m in members
                   if not ALIAS_RE.match(m) or m not in aliases
                   or isinstance(aliases[m], list) or m == name]
        if invalid:
            raise AppError("Error: Group '%s' contains one or more invalid "
                           "aliases: %s." % (name, ", ".join(invalid)))
        return [(m, aliases[m]) for m in members]
    return [(name, definition)]


def parse_ssh_target(spec):
    spec = str(spec)
    if spec.startswith("ssh://"):
        spec = spec[len("ssh://"):]
    path = None
    if "/" in spec:
        spec, path = spec.split("/", 1)
        path = "/" + path
    port = None
    m = re.match(r"^(.*?)(?::(\d+))?$", spec)
    if m and m.group(2):
        spec, port = m.group(1), m.group(2)
    return spec, port, path


def run_remote(definition, argv):
    target, port, ssh_path = parse_ssh_target(definition["ssh"])
    if definition.get("user") and "@" not in target:
        target = "%s@%s" % (definition["user"], target)
    path = definition.get("path") or ssh_path
    parts = []
    pre = os.environ.get("APPCTL_SSH_PRE_CMD")
    if pre:
        parts.append(pre)
    if path:
        parts.append("cd %s" % shlex.quote(str(path)))
    parts.append(" ".join(["appctl"] + [shlex.quote(a) for a in argv]))
    remote_cmd = " && ".join(parts)
    cmd = ["ssh", "-q"]
    if port:
        cmd += ["-p", port]
    cmd += [target, remote_cmd]
    sys.stdout.flush()
    try:
        rc = subprocess.call(cmd)
    except OSError:
        rc = 255
    if rc == 255:
        OUT.error_text("Error: Cannot connect over SSH using provided "
                       "configuration.")
    return rc


def run_alias(name, argv, strict):
    targets = resolve_alias(name, CONFIG.aliases)
    final = 0
    for _, definition in targets:
        if isinstance(definition, dict) and definition.get("ssh"):
            rc = run_remote(definition, argv)
        else:
            try:
                rc = dispatch(argv, strict, definition)
            except (AppError, OutputError) as e:
                if e.message:
                    OUT.error_text(e.message, e.sensitive)
                rc = e.code
        if rc:
            final = rc
    return final


def main(argv=None):
    global CONFIG
    if argv is None:
        argv = sys.argv[1:]
    if not ROOT.subcommands:
        register_commands()
    strict = bool(os.environ.get("APPCTL_STRICT_ARGS_MODE"))
    argv = list(argv)
    start_logging(argv)
    # Early runtime flags so config errors are rendered consistently.
    OUT.configure(split_args(argv, False)[2])
    try:
        try:
            CONFIG = appctl_config.load_config()
        except ConfigError as e:
            raise AppError(str(e))
        if not is_completion(argv):
            startup_version_check(argv)
            maybe_auto_update(argv)
        argv = list(argv)
        if argv and argv[0].startswith("@"):
            name = argv.pop(0)
            return run_alias(name, rewrite(argv), strict)
        return dispatch(rewrite(argv), strict)
    except (AppError, OutputError, DBError, UpgradeError) as e:
        if isinstance(e, UpgradeError):
            if e.message:
                OUT.error_text(e.message)
            return 1
        if e.message:
            OUT.error_text(e.message, e.sensitive)
        return e.code


EXEMPT_FAMILIES = ("cli", "config", "help", "")
MACHINE_FORMATS = ("json", "csv", "yaml", "count", "ids", "var_export")


def command_family(argv):
    argv = list(argv)
    if argv and argv[0].startswith("@"):
        argv = argv[1:]
    for a in rewrite(argv):
        if not a.startswith("--"):
            return a
    return ""


# Commands whose whole output is meant to be consumed by scripts / shells.
SHELL_CONSUMABLE = ("site config",)


def machine_output(argv):
    if command_family(argv) == "cli":
        return True
    words = [a for a in rewrite([a for a in argv if not a.startswith("@")])
             if not a.startswith("--")]
    if " ".join(words[:2]) in SHELL_CONSUMABLE:
        return True
    for a in argv:
        if a.startswith("--format="):
            if a.split("=", 1)[1].lower() in MACHINE_FORMATS:
                return True
        if a.startswith("--field="):
            return True
    return False


def startup_version_check(argv):
    db = appctl_db.get_db()
    stored = db.get_option("version")
    if stored is False:
        appctl_upgrade.maybe_upgrade(db, VERSION)
        if not machine_output(argv):
            OUT.success("AppCtl has been set up successfully.")
            if appctl_system.is_macos():
                OUT.info(appctl_system.MACOS_RUNTIME_INSTRUCTIONS)
        return
    if appctl_system.is_nightly(VERSION):
        appctl_upgrade.maybe_upgrade(db, VERSION, force=True)
        return
    cmp = appctl_system.compare_versions(VERSION, stored)
    if cmp == 0:
        return
    if cmp == -1:
        if command_family(argv) == "cli":
            OUT.warning("The AppCtl binary (%s) is older than the version "
                        "recorded in the database (%s). Please update "
                        "AppCtl." % (VERSION, stored))
            return
        raise AppError("Error: The AppCtl binary (%s) is older than the "
                       "version recorded in the database (%s). Please update "
                       "AppCtl to the latest version using 'appctl cli "
                       "update'." % (VERSION, stored))
    appctl_upgrade.maybe_upgrade(db, VERSION)


AUTO_CHECK_KEY = "last_update_check"
AUTO_CHECK_RESULT_KEY = "last_update_check_result"


def maybe_auto_update(argv):
    """Periodic update check in interactive terminals (writable binary)."""
    if os.environ.get("APPCTL_DISABLE_AUTO_CHECK_UPDATE"):
        return
    family = command_family(argv)
    if family == "cli":
        return
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            return
    except (AttributeError, ValueError):
        return
    if not os.access(os.path.abspath(__file__), os.W_OK):
        return
    if appctl_system.is_macos():
        return
    try:
        days = int(os.environ.get("APPCTL_AUTO_CHECK_UPDATE_DAYS") or 1)
    except ValueError:
        days = 1
    import time
    db = appctl_db.get_db()
    now = int(time.time())
    last = db.get_option(AUTO_CHECK_KEY)
    if last is not False:
        try:
            if (now - int(last)) // 86400 < days:
                return
        except ValueError:
            pass
    try:
        updates = appctl_system.available_updates(VERSION)
    except OutputError as e:
        OUT.log(e.message or "Update check failed.")
        return
    db.set_option(AUTO_CHECK_KEY, str(now))
    db.set_option(AUTO_CHECK_RESULT_KEY, json.dumps(updates))
    if updates:
        try:
            cmd_cli_update([], {}, {})
        except (AppError, OutputError) as e:
            if e.message:
                OUT.error_text(e.message)


SENSITIVE_KEY_RE = re.compile(r"pass|secret|token|key|auth", re.I)


def _log_arg(arg):
    if arg.startswith("--") and "=" in arg:
        key, _ = arg[2:].split("=", 1)
        if SENSITIVE_KEY_RE.search(key):
            return "--%s=***" % key
    return shlex.quote(arg)


def is_completion(argv):
    return (len(argv) >= 2 and argv[0] == "cli" and argv[1] == "completions") \
        or bool(os.environ.get("COMP_LINE"))


def start_logging(argv):
    if is_completion(argv):
        OUT.log_enabled = False
        return
    path = os.path.join(appctl_config.root_dir(), "logs", "appctl.log")
    OUT.start_log(path, " ".join(["appctl"] + [_log_arg(a) for a in argv]))


if __name__ == "__main__":
    sys.exit(main())
