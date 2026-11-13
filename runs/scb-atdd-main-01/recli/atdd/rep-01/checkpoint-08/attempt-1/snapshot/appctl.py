#!/usr/bin/env python3
"""appctl - hierarchical command-line dispatcher."""
import json
import os
import re
import shlex
import subprocess
import sys
import platform
import time
from datetime import datetime, timezone

START_TIME = time.monotonic()

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import miniyaml  # noqa: E402
import runtime_support  # noqa: E402
import container_ops  # noqa: E402
import state_db  # noqa: E402
import cli_manage  # noqa: E402

VERSION = "appctl 0.1.0"

# Global parameter specifications.
#   runtime: may be given as --<name> on the command line
#   file:    may be given in a config file
#   flag:    boolean runtime flag (--name / --no-name)
GLOBAL_PARAM_SPECS = {
    "disabled_commands": {"runtime": False, "file": True, "default": []},
    "projects_path": {"runtime": False, "file": True, "default": None},
    "locale": {"runtime": False, "file": True, "default": "en_US"},
    "cert-email": {"runtime": False, "file": True, "default": None},
    "env": {"runtime": False, "file": True, "default": None},
    "admin-email": {"runtime": False, "file": True, "default": None},
    "sysctl": {"runtime": False, "file": True, "default": None},
    "skip-tty": {"runtime": False, "file": True, "default": False},
    "custom-compose": {"runtime": False, "file": True, "default": None},
    "installer_version": {"runtime": False, "file": True, "default": "stable"},
    "color": {"runtime": True, "file": True, "default": "auto", "flag": True, "valued": True},
    "debug": {"runtime": True, "file": False, "default": False, "flag": True, "valued": True},
    "quiet": {"runtime": True, "file": False, "default": False, "flag": True},
    "path": {"runtime": True, "file": False, "default": None, "hidden": True},
}

GLOBAL_FLAGS = {k for k, s in GLOBAL_PARAM_SPECS.items() if s["runtime"] and s.get("flag")}
GLOBAL_PARAMS = {k for k, s in GLOBAL_PARAM_SPECS.items() if s["runtime"] and not s.get("flag")}
VALUED_FLAGS = {k for k, s in GLOBAL_PARAM_SPECS.items() if s.get("valued")}
DEPRECATED_PARAMS = {k for k, s in GLOBAL_PARAM_SPECS.items() if s.get("deprecated")}


class CliError(Exception):
    def __init__(self, message, code=1, sensitive=False):
        super().__init__(message)
        self.message = message
        self.code = code
        self.sensitive = sensitive


class UsageError(Exception):
    """Raised to print a usage line on STDOUT and exit 1."""


# --------------------------------------------------------------------------
# Synopsis parsing
# --------------------------------------------------------------------------

_POSITIONAL_RE = re.compile(r"^<([A-Za-z0-9_-]+)>$")
_ASSOC_RE = re.compile(r"^--([A-Za-z0-9_-]+)=<([A-Za-z0-9_-]+)>$")
_FLAG_RE = re.compile(r"^--(\[no-\])?([A-Za-z0-9_-]+)$")
_GENERIC_RE = re.compile(r"^--<field>=<value>$")


class SynopsisToken:
    def __init__(self, kind, name=None, optional=False, repeating=False, negatable=False):
        self.kind = kind  # positional | assoc | flag | generic
        self.name = name
        self.optional = optional
        self.repeating = repeating
        self.negatable = negatable


def parse_synopsis(synopsis):
    tokens = []
    for raw in synopsis.split():
        tok = raw
        optional = False
        repeating = False
        if tok.startswith("[") and tok.endswith("]") and not tok.startswith("--[no-]"):
            optional = True
            tok = tok[1:-1]
        if tok.endswith("..."):
            repeating = True
            tok = tok[:-3]
        if tok.startswith("[") and tok.endswith("]") and not tok.startswith("--[no-]"):
            # form like [<name>...]
            optional = True
            tok = tok[1:-1]
        m = _POSITIONAL_RE.match(tok)
        if m:
            tokens.append(SynopsisToken("positional", m.group(1), optional, repeating))
            continue
        if _GENERIC_RE.match(tok):
            tokens.append(SynopsisToken("generic", None, optional, repeating))
            continue
        m = _ASSOC_RE.match(tok)
        if m:
            tokens.append(SynopsisToken("assoc", m.group(1), optional, repeating))
            continue
        m = _FLAG_RE.match(tok)
        if m:
            tokens.append(SynopsisToken("flag", m.group(2), True, repeating, bool(m.group(1))))
            continue
        raise CliError(f"Error: Invalid synopsis token: {raw}")
    return tokens


# --------------------------------------------------------------------------
# Command tree
# --------------------------------------------------------------------------

class Command:
    def __init__(self, name, parent=None, handler=None, synopsis="", shortdesc="",
                 alias=None, defaults=None, synonyms=None, longdesc=""):
        self.name = name
        self.longdesc = longdesc
        self.parent = parent
        self.handler = handler
        self.synopsis = synopsis
        self.shortdesc = shortdesc
        self.alias = alias
        self.defaults = defaults or {}
        self.synonyms = synonyms or {}  # variant -> canonical subcommand name
        self.subcommands = {}
        self.tokens = parse_synopsis(synopsis)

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

    def find(self, name):
        if name in self.subcommands:
            return self.subcommands[name]
        for sub in self.subcommands.values():
            if sub.alias and sub.alias == name:
                return sub
        return None

    def sorted_subcommands(self):
        return sorted(self.subcommands.values(), key=lambda c: (c.name.lower(), c.name))

    def usage_line(self):
        if self.subcommands and self.handler is None:
            return f"usage: appctl {self.path} <command>"
        line = f"usage: appctl {self.path}"
        if self.synopsis:
            line += " " + self.synopsis
        return line


def format_listing(commands, indent="  "):
    if not commands:
        return []
    width = max(len(c.name) for c in commands)
    return [f"{indent}{c.name.ljust(width)}  {c.shortdesc}".rstrip() for c in commands]


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def levenshtein(a, b):
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def suggest(word, candidates, max_distance=2):
    best = None
    best_dist = None
    for cand in sorted(set(candidates)):
        d = levenshtein(word.lower(), cand.lower())
        if d <= max_distance and d < len(cand) and (best_dist is None or d < best_dist):
            best, best_dist = cand, d
    return best


def out(msg):
    sys.stdout.write(msg + "\n")


def err(msg):
    sys.stderr.write(msg + "\n")


# --------------------------------------------------------------------------
# Output / logging
# --------------------------------------------------------------------------

COLORS = {
    "Error": "\x1b[1;31m",
    "Warning": "\x1b[1;33m",
    "Success": "\x1b[1;32m",
    "Debug": "\x1b[1;36m",
}
RESET = "\x1b[0m"
SENSITIVE_PLACEHOLDER = "[sensitive content redacted]"


def utc_timestamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse_bool_setting(value):
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    lowered = str(value).strip().lower()
    if lowered in ("true", "1", "yes", "on", "always"):
        return True
    if lowered in ("false", "0", "no", "off", "never"):
        return False
    return None  # auto


class Logger:
    """Message categories, colorization and file logging."""

    def __init__(self):
        self.quiet = False
        self.color = False
        self.debug = False  # False, True (all groups) or group name
        self.file_logging = True
        self.entries = []

    # -- configuration -------------------------------------------------
    def configure(self, color=None, debug=None, quiet=None):
        if color is not None:
            setting = parse_bool_setting(color)
            if setting is None:
                setting = sys.stdout.isatty() and os.name != "nt" and not sys.platform.startswith("win")
            self.color = setting
        if debug is not None:
            self.debug = debug
        if quiet is not None:
            self.quiet = bool(quiet)

    # -- helpers ---------------------------------------------------------
    def label(self, name):
        if self.color:
            return f"{COLORS[name]}{name}:{RESET}"
        return f"{name}:"

    def log(self, text):
        if not self.file_logging:
            return
        ts = utc_timestamp()
        for line in str(text).split("\n"):
            self.entries.append(f"{ts} {line}")

    def delimiter(self):
        self.entries.append("=" * 60)

    def flush(self):
        if not self.file_logging or not self.entries:
            self.entries = []
            return
        path = os.path.join(root_dir(), "logs", "appctl.log")
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write("\n".join(self.entries) + "\n")
        except OSError:
            pass
        self.entries = []

    # -- categories ------------------------------------------------------
    def error(self, message, sensitive=False):
        if message.startswith("Error: "):
            message = message[len("Error: "):]
        lines = message.split("\n")
        if len(lines) > 1 and self.color:
            width = max(len(l) for l in lines) + len("Error: ")
            box = ["Error: " + lines[0]] + ["       " + l for l in lines[1:]]
            sys.stderr.write("\n".join(
                f"\x1b[41;1;37m {l.ljust(width)} {RESET}" for l in box) + "\n")
        else:
            err(f"{self.label('Error')} {message}")
        self.log(f"Error: {SENSITIVE_PLACEHOLDER}" if sensitive else f"Error: {message}")

    def warning(self, message):
        err(f"{self.label('Warning')} {message}")
        self.log(f"Warning: {message}")

    def success(self, message):
        if not self.quiet:
            out(f"{self.label('Success')} {message}")

    def info(self, message, sensitive=False):
        if not self.quiet:
            out(message)
        self.log(f"Info: {SENSITIVE_PLACEHOLDER}" if sensitive else f"Info: {message}")

    def debug_msg(self, message, group=None):
        if not self.debug:
            return
        if self.debug is not True and group != self.debug:
            return
        elapsed = time.monotonic() - START_TIME
        tag = f"({group}) " if group else ""
        err(f"{self.label('Debug')} {tag}{message} ({elapsed:.3f}s)")
        self.log(f"Debug: {tag}{message} ({elapsed:.3f}s)")


LOGGER = Logger()


def prescan_globals(argv):
    """Find runtime output flags before full parsing."""
    found = {}
    for tok in argv:
        if tok == "--":
            break
        if not tok.startswith("--"):
            continue
        key, value = parse_arg_token(tok)
        if key in ("color", "debug", "quiet"):
            found[key] = value
        elif key in ("no-color", "no-debug", "no-quiet") and value is True:
            found[key[3:]] = False
    return found


def prompt(question):
    sys.stdout.write(question)
    sys.stdout.flush()
    line = sys.stdin.readline() if sys.stdin is not None else ""
    return line.strip().lower()


def confirm(question, assoc):
    if assoc.get("yes"):
        return True
    answer = prompt(f"{question} [y/n] ")
    if answer != "y":
        LOGGER.warning("Operation cancelled.")
        return False
    return True


def read_stdin():
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return None
        data = sys.stdin.read()
    except (OSError, ValueError):
        return None
    return data


# --------------------------------------------------------------------------
# Formatter
# --------------------------------------------------------------------------

class Formatter:
    def __init__(self, assoc, fields, prefix=None):
        self.format = assoc.get("format") or "table"
        self.prefix = prefix
        self.all_fields = list(fields)
        self.field = assoc.get("field") or None
        if self.field:
            self.field = self.resolve(self.field)
        requested = assoc.get("fields")
        if requested:
            if isinstance(requested, list):
                requested = ",".join(requested)
            self.fields = [self.resolve(f.strip()) for f in str(requested).split(",") if f.strip()]
        else:
            self.fields = list(fields)

    def resolve(self, name):
        lowered = name.lower()
        for f in self.all_fields:
            if f.lower() == lowered:
                return f
        if self.prefix:
            pref = f"{self.prefix}_{lowered}".lower()
            for f in self.all_fields:
                if f.lower() == pref:
                    return f
        raise CliError(f"Error: Invalid field: {name}.")

    @staticmethod
    def cell(value):
        if isinstance(value, (list, dict)):
            return json.dumps(value)
        if value is None:
            return ""
        if value is True:
            return "true"
        if value is False:
            return "false"
        return str(value)

    def display(self, items):
        items = list(items)
        if self.field:
            for item in items:
                out(self.cell(item.get(self.field)))
            return
        fmt = self.format
        rows = [{f: item.get(f) for f in self.fields} for item in items]
        if fmt == "count":
            out(str(len(items)))
        elif fmt == "ids":
            out(" ".join(self.cell(item.get("id")) for item in items))
        elif fmt == "json":
            out(json.dumps(rows, indent=4))
        elif fmt == "yaml":
            sys.stdout.write(miniyaml.dumps(rows) if rows else "[]\n")
        elif fmt == "csv":
            import csv
            import io
            buf = io.StringIO()
            writer = csv.writer(buf, lineterminator="\n")
            writer.writerow(self.fields)
            for row in rows:
                writer.writerow([self.cell(row[f]) for f in self.fields])
            sys.stdout.write(buf.getvalue())
        elif fmt == "table":
            if len(rows) == 1:
                self.table(["Field", "Value"],
                           [[f, self.cell(rows[0][f])] for f in self.fields])
            else:
                self.table(self.fields, [[self.cell(r[f]) for f in self.fields] for r in rows])
        else:
            raise CliError(f"Error: Invalid format: {fmt}.")

    @staticmethod
    def table(headers, rows):
        widths = [len(h) for h in headers]
        for row in rows:
            for i, v in enumerate(row):
                widths[i] = max(widths[i], len(v))
        sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"

        def line(vals):
            return "| " + " | ".join(v.ljust(w) for v, w in zip(vals, widths)) + " |"

        lines = [sep, line(headers), sep] + [line(r) for r in rows] + [sep]
        out("\n".join(lines))


# --------------------------------------------------------------------------
# Handlers
# --------------------------------------------------------------------------

class Context:
    def __init__(self, config):
        self.config = config

    def success(self, msg):
        LOGGER.success(msg)

    def info(self, msg, sensitive=False):
        LOGGER.info(msg, sensitive=sensitive)


def cmd_cli_version(ctx, args, assoc):
    out(VERSION)


def cmd_help(ctx, args, assoc):
    node = ROOT_CMD
    for i, name in enumerate(args):
        nxt = node.find(name)
        if nxt is None:
            raise_unknown(node, name)
        node = nxt
    print_help(node)


def cmd_site_create(ctx, args, assoc):
    ctx.success(f"Created site '{args[0]}' (type: {assoc['type']}).")


SITE_FIELDS = ["id", "name", "type", "site_url", "tags"]


def sites_store_path():
    return os.path.join(root_dir(), "sites.json")


def load_sites():
    path = sites_store_path()
    if not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        raise CliError(f"Error: Cannot read site store '{path}': {e}")
    if not isinstance(data, list):
        raise CliError(f"Error: Site store '{path}' must contain a JSON array.")
    return data


def save_sites(sites):
    path = sites_store_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(sites, fh, indent=4)


def cmd_site_list(ctx, args, assoc):
    sites = load_sites()
    LOGGER.debug_msg(f"Loaded {len(sites)} site(s) from store.", "site")
    Formatter(assoc, SITE_FIELDS, prefix="site").display(sites)


def cmd_site_import(ctx, args, assoc):
    data = args[0]
    if isinstance(data, str) and assoc.get("format") == "json":
        data = parse_json_input(data)
    if isinstance(data, str):
        data = [{"name": n.strip()} for n in data.split(",") if n.strip()]
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise CliError("Error: Sites to import must be a list of objects.")
    sites = load_sites()
    next_id = max([s.get("id", 0) for s in sites if isinstance(s.get("id"), int)] + [0]) + 1
    imported = 0
    for entry in data:
        if isinstance(entry, str):
            entry = {"name": entry}
        if not isinstance(entry, dict) or not entry.get("name"):
            raise CliError("Error: Each imported site must be an object with a 'name'.")
        site = {"id": next_id, "name": str(entry["name"]),
                "type": entry.get("type", "standard"),
                "site_url": entry.get("site_url", ""),
                "tags": entry.get("tags", [])}
        for k, v in entry.items():
            site.setdefault(k, v)
        sites.append(site)
        next_id += 1
        imported += 1
    save_sites(sites)
    ctx.success(f"Imported {imported} site(s).")


def cmd_site_purge(ctx, args, assoc):
    if not confirm("Are you sure you want to delete all sites?", assoc):
        return
    save_sites([])
    ctx.success("Deleted all sites.")


def info_data():
    pdir = packages_dir()
    project_cfg = find_project_config(os.getcwd())
    return [
        ("os", "OS", " ".join(p for p in (platform.system(), platform.release(),
                                          platform.machine()) if p)),
        ("shell", "Shell", os.environ.get("SHELL") or os.environ.get("COMSPEC")),
        ("python_binary", "Python binary", sys.executable),
        ("python_version", "Python version", sys.version.split()[0]),
        ("runtime_binary", "Container runtime binary", container_ops.resolve_runtime_bin()),
        ("path", "PATH", os.environ.get("PATH", "")),
        ("appctl_dir", "AppCtl dir", os.path.dirname(os.path.abspath(__file__))),
        ("root_dir", "AppCtl root dir", root_dir()),
        ("packages_dir", "AppCtl packages dir", pdir if os.path.isdir(pdir) else None),
        ("global_config", "AppCtl global config", global_config_path()),
        ("project_config", "AppCtl project config", project_cfg),
        ("version", "AppCtl version", VERSION),
        ("version_number", "AppCtl version number", tool_version()),
        ("nightly", "AppCtl nightly build", cli_manage.is_nightly(tool_version())),
    ]


def cmd_cli_info(ctx, args, assoc):
    fmt = assoc.get("format") or "list"
    data = info_data()
    if fmt == "json":
        out(json.dumps({k: v for k, _, v in data}, indent=4))
        return
    if fmt != "list":
        raise CliError(f"Error: Invalid format: {fmt}.")
    width = max(len(label) for _, label, _ in data) + 1
    for _, label, value in data:
        ctx.info(f"{(label + ':').ljust(width)}\t{Formatter.cell(value)}".rstrip())


def completion_options(node, partial, zsh):
    """Return sorted (name, description) suggestions for *node*."""
    options = []
    if node.subcommands:
        for c in node.subcommands.values():
            options.append((c.name, c.shortdesc))
        if node is ROOT_CMD and CFG is not None:
            for name, value in CFG.aliases.items():
                options.append((name, "Alias group." if isinstance(value, list) else "Alias."))
    else:
        for t in node.tokens:
            if t.kind == "assoc":
                options.append((f"--{t.name}=", f"{t.name.replace('-', ' ').capitalize()}."))
            elif t.kind == "flag":
                options.append((f"--{t.name}", f"{t.name.replace('-', ' ').capitalize()}."))
        if not partial.startswith("-"):
            for t in node.tokens:
                if t.kind == "positional" and re.search(r"file|path|archive", t.name or ""):
                    options.append(("<file>", "File path."))
                    break
    seen = set()
    result = []
    for name, desc in sorted(options, key=lambda o: o[0]):
        if name in seen or not name.startswith(partial):
            continue
        seen.add(name)
        result.append((name, desc))
    return result


def cmd_cli_completions(ctx, args, assoc):
    LOGGER.file_logging = False
    line = str(assoc.get("line") or "")
    point = assoc.get("point")
    try:
        point = int(point) if point not in (None, "", True) else len(line)
    except ValueError:
        raise CliError(f"Error: Invalid --point value: {point}.")
    shell = assoc.get("shell") or "bash"
    if shell not in ("bash", "zsh"):
        raise CliError(f"Error: Invalid --shell value: {shell}. Supported: bash, zsh.")
    line = line[:max(0, point)]
    words = line.split()
    if words:
        words = words[1:]  # program name
    partial = "" if line.endswith((" ", "\t")) or not words else words.pop()
    node = ROOT_CMD
    for w in words:
        if w.startswith("-") or w.startswith("@"):
            continue
        if not node.subcommands:
            break
        nxt = node.find(w)
        if nxt is None:
            return
        node = nxt
    for name, desc in completion_options(node, partial, shell == "zsh"):
        if shell == "zsh" and desc:
            out(f"{name}:{desc}")
        else:
            out(name)


def cmd_cli_param_dump(ctx, args, assoc):
    data = {}
    for name in sorted(GLOBAL_PARAM_SPECS):
        spec = dict(GLOBAL_PARAM_SPECS[name])
        if assoc.get("with-values"):
            spec["current"] = ctx.config.get(name, spec.get("default"))
        data[name] = spec
    fmt = assoc.get("format") or "json"
    if fmt == "json":
        out(json.dumps(data, indent=4))
    elif fmt == "var_export":
        out(cli_manage.var_export(data))
    else:
        raise CliError(f"Error: Invalid format: {fmt}.")


def dump_command(node):
    entry = {"name": node.name or "appctl", "description": node.shortdesc,
             "longdesc": node.longdesc,
             "subcommands": [dump_command(c) for c in
                             sorted(node.subcommands.values(), key=lambda c: c.name)]}
    if not node.subcommands:
        entry["synopsis"] = node.synopsis
    return entry


def cmd_cli_cmd_dump(ctx, args, assoc):
    out(json.dumps(dump_command(ROOT_CMD), indent=4))


def cmd_cli_has_command(ctx, args, assoc):
    words = " ".join(str(a) for a in args).split()
    if not words:
        return 1
    node = ROOT_CMD
    for w in words:
        if not node.subcommands:
            return 1
        nxt = node.find(w)
        if nxt is None:
            return 1
        node = nxt
    return 0


def cmd_cli_alias(ctx, args, assoc):
    aliases = CFG.registered_aliases if CFG is not None else {}
    fmt = assoc.get("format") or "yaml"
    if fmt == "json":
        out(json.dumps(aliases, indent=4))
    elif fmt == "yaml":
        sys.stdout.write(miniyaml.dumps(aliases) if aliases else "{}\n")
    else:
        raise CliError(f"Error: Invalid format: {fmt}.")


def last_update_filter(assoc_list):
    kind = None
    for key, value in assoc_list:
        if key in cli_manage.UPDATE_TYPES and value not in (False, "false", "0", "no"):
            kind = key
    return kind


def cmd_cli_check_update(ctx, args, assoc):
    kind = last_update_filter(getattr(ctx, "assoc_list", []))
    try:
        updates = cli_manage.find_updates(tool_version(), kind)
    except cli_manage.RequirementError as e:
        raise CliError(str(e))
    fmt = assoc.get("format") or "table"
    if not updates and fmt == "table" and not assoc.get("field"):
        if kind:
            ctx.success(f"AppCtl is at the latest {kind} version.")
        else:
            ctx.success("AppCtl is at the latest version.")
        return
    Formatter(assoc, ["version", "update_type", "package_url"]).display(updates)


def cmd_cli_update(ctx, args, assoc):
    if assoc.get("archive"):
        return extract_update_archive(ctx, assoc)
    if cli_manage.is_mac():
        raise CliError(cli_manage.MAC_UPDATE_ERROR)
    current = tool_version()
    try:
        if assoc.get("nightly"):
            target = cli_manage.nightly_release()
            target["version"] = target["version"] or "nightly"
        elif assoc.get("stable"):
            target = cli_manage.latest_stable()
            if target is None:
                raise CliError("Error: No stable release is available.")
        else:
            updates = cli_manage.find_updates(current)
            if not updates:
                ctx.success("AppCtl is at the latest version.")
                return
            target = updates[-1]
            for item in updates:
                if upgrade_mod().semver_lt(target["version"], item["version"]):
                    target = item
    except cli_manage.RequirementError as e:
        raise CliError(str(e))
    if not target.get("package_url"):
        raise CliError("Error: No download URL is available for the update.")
    if not confirm(f"You have version {current}. Would you like to update to "
                   f"{target['version']}?", assoc):
        return
    LOGGER.debug_msg(f"Downloading update from {target['package_url']}.", "update")
    try:
        cli_manage.install_update(target["package_url"],
                                  os.path.dirname(os.path.abspath(__file__)), LOGGER)
    except cli_manage.RequirementError as e:
        raise CliError(str(e))
    ctx.success(f"Updated AppCtl to {target['version']}.")


def upgrade_mod():
    import upgrade
    return upgrade


def archive_mode():
    """True when running from a single-file (zipapp) distribution."""
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.isfile(here)


def cmd_cli_self_uninstall(ctx, args, assoc):
    try:
        cli_manage.check_requirements(LOGGER)
    except cli_manage.RequirementError as e:
        raise CliError(str(e))
    if not confirm("Are you sure you want to remove AppCtl and all its data?", assoc):
        return 1
    rt = container_ops.Runtime(LOGGER, ctx.config, root_dir())
    label = f"label={container_ops.TOOL_LABEL}"
    for listing, remove in ((["ps", "-aq", "--filter", label], ["rm", "-f"]),
                            (["network", "ls", "-q", "--filter", label], ["network", "rm"]),
                            (["volume", "ls", "-q", "--filter", label], ["volume", "rm", "-f"]),
                            (["image", "ls", "-q", "--filter", label], ["image", "rm", "-f"])):
        res = rt.run(listing)
        if res.return_code != 0:
            LOGGER.warning(f"Unable to list {listing[0]} resources.")
            continue
        ids = sorted(set(res.stdout.split()))
        if ids:
            rm = rt.run(remove + ids)
            if rm.return_code != 0:
                LOGGER.warning(f"Unable to remove some {listing[0]} resources.")
    import shutil
    try:
        sites = load_sites()
    except CliError:
        sites = []
    for site in sites:
        pdir = site.get("path") or site.get("site_path") if isinstance(site, dict) else None
        if pdir and os.path.isdir(str(pdir)):
            shutil.rmtree(str(pdir), ignore_errors=True)
    db = state_db.get_db()
    if db is not None:
        db.close()
    LOGGER.file_logging = False
    shutil.rmtree(root_dir(), ignore_errors=True)
    if os.environ.get("APPCTL_CACHE_DIR"):
        shutil.rmtree(cache_dir(), ignore_errors=True)
    if archive_mode():
        try:
            os.remove(os.path.dirname(os.path.abspath(__file__)))
        except OSError as e:
            LOGGER.warning(f"Unable to remove the AppCtl binary: {e}")
    ctx.success("Uninstalled AppCtl.")


def cache_dir():
    return os.environ.get("APPCTL_CACHE_DIR") or os.path.join(root_dir(), ".cache")


_CACHE = None


def get_cache():
    global _CACHE
    if _CACHE is None:
        _CACHE = runtime_support.FileCache(cache_dir(), LOGGER)
    return _CACHE


def run_command(command, obfuscate_list=None, **kwargs):
    """Detailed external command execution (outputs, return code, runtime)."""
    return runtime_support.run_process(command, LOGGER, obfuscate_list, **kwargs)


def run_command_success(command, obfuscate_list=None, **kwargs):
    """Success-only external command execution."""
    return runtime_support.run_success(command, LOGGER, obfuscate_list, **kwargs)


def run_appctl(args, ctx=None, parse=None, obfuscate_list=None):
    """Re-dispatch an appctl command in a child process, preserving runtime config."""
    runtime_args = []
    if LOGGER.quiet:
        runtime_args.append("--quiet")
    if LOGGER.debug:
        runtime_args.append("--debug" if LOGGER.debug is True else f"--debug={LOGGER.debug}")
    runtime_args.append("--color" if LOGGER.color else "--no-color")
    if ctx is not None and ctx.config.get("path"):
        runtime_args.append(f"--path={ctx.config['path']}")
    return runtime_support.run_self(args, LOGGER, os.path.abspath(__file__),
                                    runtime_args=runtime_args, parse=parse,
                                    obfuscate_list=obfuscate_list,
                                    config_path=global_config_path())


def extract_update_archive(ctx, assoc):
    archive = assoc.get("archive")
    archive = os.path.abspath(os.path.expanduser(str(archive)))
    if not os.path.isfile(archive):
        raise CliError(f"Error: Archive file '{archive}' does not exist.")
    if runtime_support.archive_type(archive) is None:
        raise CliError("Error: Extraction only supported for '.zip' and '.tar.gz' file types.")
    dest = assoc.get("path") or ctx.config.get("path") or os.getcwd()
    dest = os.path.abspath(os.path.expanduser(str(dest)))
    get_cache().clean()
    LOGGER.debug_msg(f"Extracting '{archive}' to '{dest}'.", "update")
    try:
        count = runtime_support.extract_archive(archive, dest, LOGGER)
    except runtime_support.ExtractionError as e:
        raise CliError(f"Error: {e}")
    except OSError as e:
        raise CliError(f"Error: Extraction failed: {e}")
    ctx.success(f"Extracted {count} file(s) to '{dest}'.")


def cmd_site_delete(ctx, args, assoc):
    for name in args:
        ctx.success(f"Deleted site '{name}'.")


def cmd_site_config(ctx, args, assoc):
    project_dir = ctx.config.get("path") or os.getcwd()
    rt = container_ops.Runtime(LOGGER, ctx.config, root_dir())
    try:
        if assoc.get("services"):
            for name in rt.services(project_dir):
                out(name)
            return
        res = rt.compose(["config"], project_dir)
    except container_ops.ContainerError as e:
        raise CliError(str(e))
    if res.return_code != 0:
        raise CliError("Error: " + (res.stderr.strip() or "Unable to read compose configuration."))
    sys.stdout.write(res.stdout)


def cmd_user_create(ctx, args, assoc):
    password = assoc.get("password")
    if password is not None and password is not False:
        password = str(password)
        if len(password) < 8:
            raise CliError(f"Error: Password '{password}' is too short.", sensitive=True)
        ctx.info(f"Password: {password}", sensitive=True)
    ctx.success(f"Created user '{args[0]}' ({assoc['email']}).")


def build_tree():
    root = Command("", synopsis="", shortdesc="")
    cli = root.add(Command("cli", shortdesc="Review, update, and inspect appctl itself."))
    cli.add(Command("version", handler=cmd_cli_version, shortdesc="Print the appctl version."))
    cli.add(Command("info", handler=cmd_cli_info, synopsis="[--format=<format>]",
                    shortdesc="Print information about the environment.",
                    longdesc="Displays OS, shell, runtime binary, config paths, root and "
                             "packages paths, and version information.",
                    defaults={"format": "list"}))
    cli.add(Command("completions", handler=cmd_cli_completions,
                    synopsis="--line=<line> --point=<point> [--shell=<shell>]",
                    shortdesc="Generate tab completion strings.",
                    defaults={"shell": "bash"}))
    cli.add(Command("update", handler=cmd_cli_update,
                    synopsis="[--stable] [--nightly] [--yes] [--archive=<archive>] [--path=<path>]",
                    shortdesc="Update appctl to the latest release.",
                    longdesc="Downloads and installs a newer release. With --archive, "
                             "extracts a local release archive instead."))
    cli.add(Command("check-update", handler=cmd_cli_check_update,
                    synopsis="[--patch] [--minor] [--major] [--format=<format>] "
                             "[--field=<field>] [--fields=<fields>]",
                    shortdesc="Check for appctl updates."))
    cli.add(Command("param-dump", handler=cmd_cli_param_dump,
                    synopsis="[--with-values] [--format=<format>]",
                    shortdesc="Dump the global parameter specification."))
    cli.add(Command("cmd-dump", handler=cmd_cli_cmd_dump,
                    shortdesc="Dump the registered command tree as JSON."))
    cli.add(Command("has-command", handler=cmd_cli_has_command, synopsis="<command>...",
                    shortdesc="Test whether a command is registered."))
    cli.add(Command("self-uninstall", handler=cmd_cli_self_uninstall, synopsis="[--yes]",
                    shortdesc="Remove appctl and all of its resources."))
    cli.add(Command("alias", handler=cmd_cli_alias, synopsis="[--format=<format>]",
                    shortdesc="List registered aliases."))
    cli.add(Command("aliases", handler=cmd_cli_alias, synopsis="[--format=<format>]",
                    shortdesc="List registered aliases."))
    root.add(Command("help", handler=cmd_help, synopsis="[<command>...]",
                     shortdesc="Get help on appctl or a specific command."))
    site = root.add(Command("site", shortdesc="Create, delete, and manage sites.",
                            synonyms={"new": "create", "add": "create",
                                      "remove": "delete", "rm": "delete"}))
    site.add(Command("create", handler=cmd_site_create,
                     synopsis="<site-name> [--type=<type>] [--force]",
                     shortdesc="Create a new site.", alias="add",
                     defaults={"type": "standard"}))
    site.add(Command("delete", handler=cmd_site_delete, synopsis="<site-name>...",
                     shortdesc="Delete one or more sites."))
    site.add(Command("list", handler=cmd_site_list,
                     synopsis="[--format=<format>] [--fields=<fields>] [--field=<field>]",
                     shortdesc="List sites.", defaults={"format": "table"}))
    site.add(Command("import", handler=cmd_site_import, synopsis="<sites> [--format=<format>]",
                     shortdesc="Import sites."))
    site.add(Command("purge", handler=cmd_site_purge, synopsis="[--yes]",
                     shortdesc="Delete all sites."))
    site.add(Command("config", handler=cmd_site_config, synopsis="[--services]",
                     shortdesc="Print the merged compose configuration of a site."))
    user = root.add(Command("user", shortdesc="Create and manage users.",
                            synonyms={"new": "create", "add": "create"}))
    user.add(Command("create", handler=cmd_user_create, synopsis="<login> --email=<email> [--password=<password>]",
                     shortdesc="Create a new user."))
    return root


ROOT_CMD = None
CFG = None


def print_help(node):
    if node is ROOT_CMD:
        out("usage: appctl <command> [<subcommand>] [<args>] [--<flags>]")
        out("")
        out("Commands:")
        for line in format_listing(node.sorted_subcommands()):
            out(line)
        out("")
        out("See 'appctl help <command>' for more information on a specific command.")
        return
    out(f"NAME\n\n  appctl {node.path}\n")
    if node.shortdesc:
        out(f"DESCRIPTION\n\n  {node.shortdesc}\n")
    out("SYNOPSIS\n")
    out("  " + node.usage_line()[len("usage: "):])
    if node.alias:
        out(f"\nALIAS\n\n  {node.alias}")
    if node.subcommands:
        out("\nSUBCOMMANDS\n")
        for line in format_listing(node.sorted_subcommands()):
            out(line)


def print_parent_usage(node):
    out(node.usage_line())
    out("")
    out("Available subcommands:")
    for line in format_listing(node.sorted_subcommands()):
        out(line)


def raise_unknown(parent, name):
    if parent is ROOT_CMD:
        msg = (f"Error: '{name}' is not a registered appctl command. "
               "See 'appctl help' for available commands.")
    else:
        msg = (f"Error: '{name}' is not a registered subcommand of '{parent.path}'. "
               f"See 'appctl help {parent.path}' for available subcommands.")
    suggestion = None
    syn = parent.synonyms.get(name)
    if syn and syn in parent.subcommands:
        suggestion = syn
    if suggestion is None:
        candidates = list(parent.subcommands)
        suggestion = suggest(name, candidates)
    if suggestion:
        msg += f"\nDid you mean '{suggestion}'?"
    raise CliError(msg)


# --------------------------------------------------------------------------
# Argument handling
# --------------------------------------------------------------------------

def parse_arg_token(tok):
    """Return (key, value) for an associative token."""
    body = tok[2:]
    if "=" in body:
        key, value = body.split("=", 1)
        return key, value
    return body, True


def split_args(argv, strict):
    """Split argv into (positionals, assoc list, global config)."""
    positionals = []
    assoc = []  # list of (key, value)
    config = {}
    seen_positional = False
    only_positional = False
    for tok in argv:
        if only_positional:
            positionals.append(tok)
            seen_positional = True
            continue
        if tok == "--":
            only_positional = True
            continue
        if tok.startswith("--") and len(tok) > 2:
            key, value = parse_arg_token(tok)
            allow_global = not (strict and seen_positional)
            if allow_global:
                base_key = key[3:] if key.startswith("no-") else key
                if (base_key in DEPRECATED_PARAMS and
                        (base_key in GLOBAL_FLAGS or (key in GLOBAL_PARAMS and value is not True))):
                    LOGGER.warning(f"The --{base_key} global parameter is deprecated.")
                if key in VALUED_FLAGS:
                    config[key] = value
                    continue
                if key in GLOBAL_FLAGS and value is True:
                    config[key] = True
                    continue
                if key.startswith("no-") and key[3:] in GLOBAL_FLAGS and value is True:
                    config[key[3:]] = False
                    continue
                if key in GLOBAL_PARAMS and value is not True:
                    config[key] = value
                    continue
            assoc.append((key, value))
        else:
            positionals.append(tok)
            seen_positional = True
    return positionals, assoc, config


def parse_json_input(data):
    try:
        return json.loads(data)
    except ValueError:
        raise CliError(f"Error: Invalid JSON: {data.rstrip(chr(10)).rstrip(chr(13))}")


def validate(cmd, args, assoc_list):
    tokens = cmd.tokens
    pos_tokens = [t for t in tokens if t.kind == "positional"]
    required_pos = [t for t in pos_tokens if not t.optional]
    repeating = any(t.repeating for t in pos_tokens)

    if len(args) < len(required_pos):
        data = read_stdin()
        if data is not None and data.strip() != "":
            fmt = None
            for key, value in assoc_list:
                if key == "format":
                    fmt = value
            if fmt == "json":
                args = list(args) + [parse_json_input(data)]
            else:
                args = list(args) + [data.rstrip("\r\n")]
        if len(args) < len(required_pos):
            raise UsageError(cmd.usage_line())
    if not repeating and len(args) > len(pos_tokens):
        extra = args[len(pos_tokens):]
        raise CliError("Error: Too many positional arguments: " + " ".join(extra))

    named = {t.name: t for t in tokens if t.kind in ("assoc", "flag")}
    generic = any(t.kind == "generic" for t in tokens)

    assoc = {}
    errors = []
    for key, value in assoc_list:
        tok = named.get(key)
        if tok is None and key.startswith("no-") and value is True:
            base = named.get(key[3:])
            if base is not None and base.kind == "flag":
                assoc[key[3:]] = False
                continue
        if tok is not None:
            if tok.kind == "flag":
                if value is not True:
                    lowered = str(value).lower()
                    if lowered in ("true", "1", "yes"):
                        value = True
                    elif lowered in ("false", "0", "no", ""):
                        value = False
                    else:
                        errors.append(f"invalid value for --{key} flag")
                        continue
                assoc[key] = value
            else:
                if value is True:
                    value = ""
                if tok.repeating:
                    assoc.setdefault(key, []).append(value)
                else:
                    assoc[key] = value
            continue
        if generic and value is not True:
            assoc[key] = value
            continue
        msg = f"unknown --{key} parameter"
        candidates = list(named) + sorted(
            k for k in GLOBAL_FLAGS | GLOBAL_PARAMS
            if not GLOBAL_PARAM_SPECS[k].get("hidden"))
        suggestion = suggest(key, candidates)
        if suggestion:
            msg += f"\nDid you mean '--{suggestion}'?"
        errors.append(msg)

    for t in tokens:
        if t.kind == "assoc" and not t.optional:
            v = assoc.get(t.name)
            if v is None or v == "" or v == []:
                errors.append(f"missing --{t.name} parameter")

    if errors:
        raise CliError("Error: Parameter errors:\n" + "\n".join(errors))

    for key, value in cmd.defaults.items():
        if key not in assoc:
            assoc[key] = value
    for t in tokens:
        if t.kind == "flag" and t.name not in assoc:
            assoc[t.name] = False
    return args, assoc


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def rewrite(argv):
    if argv == ["--version"] or (argv and argv[0] == "--version"):
        return ["cli", "version"] + argv[1:]
    if "--help" in argv:
        rest = [a for a in argv if a != "--help"]
        positionals = [a for a in rest if not a.startswith("--")]
        return ["help"] + positionals
    return argv


def dispatch(argv, settings):
    """Run a single (non-aliased) command invocation. Returns exit code."""
    strict = bool(os.environ.get("APPCTL_STRICT_ARGS_MODE"))
    positionals, assoc_list, config = split_args(argv, strict)
    merged = dict(settings)
    merged.update(config)
    LOGGER.configure(color=merged.get("color"), debug=merged.get("debug"),
                     quiet=merged.get("quiet"))

    if not positionals:
        if assoc_list:
            key = assoc_list[0][0]
            raise CliError(f"Error: Parameter errors:\nunknown --{key} parameter")
        print_help(ROOT_CMD)
        return 0

    node = ROOT_CMD
    idx = 0
    while idx < len(positionals) and node.subcommands:
        name = positionals[idx]
        nxt = node.find(name)
        if nxt is None:
            raise_unknown(node, name)
        node = nxt
        idx += 1

    if node.path == "cli completions":
        LOGGER.file_logging = False
    LOGGER.log(f"Command: {node.path}")
    LOGGER.debug_msg(f"Resolved command '{node.path}'.", "commands")
    check_disabled(node, merged.get("disabled_commands"))

    if node.handler is None:
        print_parent_usage(node)
        return 1 if idx < len(positionals) or assoc_list else 0

    args, assoc = validate(node, positionals[idx:], assoc_list)
    LOGGER.debug_msg(f"Running command '{node.path}'.", "commands")
    ctx = Context(merged)
    ctx.assoc_list = assoc_list
    rc = node.handler(ctx, args, assoc)
    LOGGER.debug_msg(f"Command '{node.path}' finished.", "commands")
    return rc if isinstance(rc, int) else 0


def check_disabled(node, disabled):
    if not disabled:
        return
    if isinstance(disabled, str):
        disabled = [disabled]
    path = node.path.split()
    for entry in disabled:
        words = str(entry).split()
        if words and path[:len(words)] == words:
            raise CliError(f"Error: The '{' '.join(words)}' command has been disabled.")


def find_alias_token(argv):
    for i, tok in enumerate(argv):
        if tok == "--":
            return None
        if tok.startswith("--"):
            continue
        return i if tok.startswith("@") else None
    return None


def run_aliased(alias_name, argv, cfg):
    targets = resolve_alias(alias_name, cfg.aliases)
    code = 0
    for name, definition in targets:
        if definition.get("ssh"):
            rc = run_remote(definition, argv)
        else:
            rc = run_local(definition, argv, cfg)
        if rc != 0:
            code = rc
    return code


def run_local(definition, argv, cfg):
    cwd = os.getcwd()
    settings = dict(cfg.settings)
    path = definition.get("path")
    try:
        if path:
            if not os.path.isdir(path):
                raise CliError(f"Error: Alias path '{path}' does not exist.")
            os.chdir(path)
            settings["path"] = path
        return dispatch(rewrite(list(argv)), settings)
    except UsageError as e:
        out(str(e))
        return 1
    except CliError as e:
        LOGGER.error(e.message, sensitive=e.sensitive)
        return e.code
    finally:
        os.chdir(cwd)


_SSH_RE = re.compile(r"^(?:ssh://)?(?:(?P<user>[^@/]+)@)?(?P<host>\[[^\]]+\]|[^:/]+)"
                     r"(?::(?P<port>\d*))?(?P<path>/.*)?$")


def parse_ssh(spec):
    m = _SSH_RE.match(str(spec).strip())
    if not m:
        raise CliError(f"Error: Invalid SSH target '{spec}'.")
    return m.group("user"), m.group("host"), m.group("port") or None, m.group("path")


def run_remote(definition, argv):
    user, host, port, ssh_path = parse_ssh(definition["ssh"])
    if definition.get("user"):
        user = str(definition["user"])
    remote_path = definition.get("path") or ssh_path
    remote_cmd = "appctl " + " ".join(shlex.quote(a) for a in argv)
    if remote_path:
        remote_cmd = f"cd {shlex.quote(str(remote_path))} && {remote_cmd}"
    pre = os.environ.get("APPCTL_SSH_PRE_CMD")
    if pre:
        remote_cmd = f"{pre}; {remote_cmd}"
    cmd = ["ssh", "-T"]
    if port:
        cmd += ["-p", port]
    cmd.append(f"{user}@{host}" if user else host)
    cmd.append(remote_cmd)
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        rc = subprocess.call(cmd)
    except OSError as e:
        raise CliError(f"Error: Cannot run ssh: {e}")
    if rc == 255:
        LOGGER.error("Cannot connect over SSH using provided configuration.")
    return rc


ALIAS_RE = re.compile(r"^@[A-Za-z0-9_.\-]+$")


def resolve_alias(name, aliases):
    if name == "@all" and not any(k != "@all" for k in aliases):
        raise CliError("Error: Cannot use '@all' when no aliases are registered.")
    if name not in aliases:
        msg = f"Error: Alias '{name}' not found."
        cand = suggest(name, [k for k in aliases if k != name])
        if cand:
            msg += f"\nDid you mean '{cand}'?"
        raise CliError(msg)
    value = aliases[name]
    if isinstance(value, list):
        invalid = []
        targets = []
        seen = set()
        for member in value:
            member = str(member)
            if (member not in aliases or member == name or
                    not isinstance(aliases[member], dict)):
                if member not in invalid:
                    invalid.append(member)
                continue
            if member in seen:
                continue
            seen.add(member)
            targets.append((member, aliases[member]))
        if invalid:
            raise CliError(f"Error: Group '{name}' contains one or more invalid aliases: "
                           f"{', '.join(invalid)}.")
        return targets
    if not isinstance(value, dict):
        raise CliError(f"Error: Alias '{name}' has an invalid definition.")
    return [(name, value)]


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

def root_dir():
    return os.environ.get("APPCTL_ROOT_DIR") or os.path.join(os.path.expanduser("~"), ".appctl")


def packages_dir():
    return os.environ.get("APPCTL_PACKAGES_DIR") or os.path.join(root_dir(), "packages")


def global_config_path():
    return (os.environ.get("APPCTL_CONFIG_PATH") or
            os.path.join(root_dir(), "config", "config.yml"))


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


def read_yaml(path):
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as e:
        raise CliError(f"Error: Cannot read config file '{path}': {e.strerror}.")
    try:
        data = miniyaml.loads(text)
    except miniyaml.YamlError as e:
        raise CliError(f"Error: Cannot parse config file '{path}': {e}")
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise CliError(f"Error: Config file '{path}' must contain a mapping.")
    return data


def merge_values(base, override, append):
    if isinstance(base, dict) and isinstance(override, dict):
        res = dict(base)
        for k, v in override.items():
            res[k] = merge_values(res[k], v, append) if k in res else v
        return res
    if append and isinstance(base, list) and isinstance(override, list):
        return list(base) + list(override)
    return override


def absolutize_aliases(data, directory):
    for key, value in data.items():
        if key.startswith("@") and isinstance(value, dict):
            if "path" in value and "ssh" not in value and value["path"]:
                p = os.path.expanduser(str(value["path"]))
                value["path"] = os.path.normpath(os.path.join(directory, p))


def load_config_file(path, _stack=()):
    path = os.path.abspath(path)
    if path in _stack:
        raise CliError(f"Error: Circular config inheritance involving '{path}'.")
    data = read_yaml(path)
    directory = os.path.dirname(path)
    absolutize_aliases(data, directory)
    meta = data.pop("_", None)
    if meta is None:
        return data
    if not isinstance(meta, dict):
        raise CliError(f"Error: Invalid '_' section in config file '{path}'.")
    append = bool(meta.get("merge"))
    inherit = meta.get("inherit")
    if not inherit:
        return data
    inherits = inherit if isinstance(inherit, list) else [inherit]
    base = {}
    for item in inherits:
        ipath = os.path.join(directory, os.path.expanduser(str(item)))
        base = merge_values(base, load_config_file(ipath, _stack + (path,)), append)
    return merge_values(base, data, append)


AUTO_DEFAULTS = (("locale", "en_US"), ("installer_version", "stable"))


def ensure_global_config(path):
    explicit = bool(os.environ.get("APPCTL_CONFIG_PATH") or os.environ.get("APPCTL_ROOT_DIR"))
    data = read_yaml(path) if os.path.isfile(path) else {}
    missing = [(k, v) for k, v in AUTO_DEFAULTS if k not in data]
    if not missing:
        return
    for k, v in missing:
        data[k] = v
    try:
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(miniyaml.dumps(data))
    except OSError as e:
        if explicit:
            raise CliError(f"Error: Cannot write global config file '{path}': "
                           f"{e.strerror or e}.")


class Config:
    def __init__(self, settings, aliases, registered=None):
        self.settings = settings
        self.aliases = aliases
        self.registered_aliases = dict(registered if registered is not None else aliases)


def split_config(data):
    settings, aliases = {}, {}
    for k, v in data.items():
        if k.startswith("@"):
            if ALIAS_RE.match(k):
                aliases[k] = v
        elif k in GLOBAL_PARAM_SPECS and GLOBAL_PARAM_SPECS[k]["file"]:
            settings[k] = v
    return settings, aliases


def load_config():
    settings = {k: (list(s["default"]) if isinstance(s["default"], list) else s["default"])
                for k, s in GLOBAL_PARAM_SPECS.items()}
    aliases = {}
    gpath = global_config_path()
    LOGGER.debug_msg(f"Global config path: '{gpath}'.", "bootstrap")
    ensure_global_config(gpath)
    sources = []
    if os.path.isfile(gpath):
        sources.append(load_config_file(gpath))
    ppath = find_project_config(os.getcwd())
    if ppath:
        LOGGER.debug_msg(f"Project config found: '{ppath}'.", "bootstrap")
        sources.append(load_config_file(ppath))
    for data in sources:
        s, a = split_config(data)
        settings.update(s)
        aliases.update(a)
    runtime = os.environ.get("APPCTL_RUNTIME_ALIAS")
    if runtime:
        try:
            rt = json.loads(runtime)
        except ValueError:
            raise CliError("Error: APPCTL_RUNTIME_ALIAS must be a JSON-encoded object.")
        if not isinstance(rt, dict):
            raise CliError("Error: APPCTL_RUNTIME_ALIAS must be a JSON-encoded object.")
        for k, v in rt.items():
            if ALIAS_RE.match(k):
                if isinstance(v, dict) and v.get("path") and not v.get("ssh"):
                    v = dict(v)
                    v["path"] = os.path.abspath(os.path.expanduser(str(v["path"])))
                aliases[k] = v
    registered = dict(aliases)
    if aliases and "@all" not in aliases:
        aliases["@all"] = sorted((n for n, v in aliases.items() if isinstance(v, dict)),
                                 key=lambda n: (n.lower(), n))
    return Config(settings, aliases, registered)


def tool_version():
    return VERSION.split()[-1]


EXEMPT_FAMILIES = ("cli", "config", "help")
MACHINE_READABLE = {"cli version", "cli info", "cli cmd-dump", "cli param-dump",
                    "cli has-command", "cli completions", "cli check-update", "cli alias",
                    "cli aliases"}
MACHINE_FLAGS = ("format", "field", "fields", "porcelain")


class Invocation:
    """What the command line is going to run, resolved without side effects."""

    def __init__(self, argv):
        argv = list(argv)
        ai = find_alias_token(argv)
        if ai is not None:
            argv.pop(ai)
        positionals, assoc_list, _ = split_args(rewrite(argv), False)
        self.family = positionals[0] if positionals else "help"
        node = ROOT_CMD
        for name in positionals:
            if not node.subcommands:
                break
            nxt = node.find(name)
            if nxt is None:
                break
            node = nxt
        self.node = node
        self.path = node.path
        self.assoc_keys = {k for k, _ in assoc_list}
        # The `cli` family is the tool's self-management/scripting surface:
        # its output contracts are kept intact on first run.
        self.machine = (self.family == "cli" or self.path in MACHINE_READABLE or
                        bool(self.assoc_keys & set(MACHINE_FLAGS)) or
                        any(t.name in MACHINE_FLAGS for t in node.tokens))


def run_migrations_only(db):
    import upgrade
    tool_dir = os.path.dirname(os.path.abspath(__file__))
    for mtype in upgrade.MIGRATION_TYPES:
        batch = upgrade.MigrationBatch(mtype, db, LOGGER, tool_dir, packages_dir())
        try:
            batch.run()
        except upgrade.UpgradeError as e:
            raise CliError(str(e))


MAC_RUNTIME_INSTRUCTIONS = (
    "To finish setting up AppCtl on macOS, configure your container runtime:\n"
    "  1. Open the container runtime settings (e.g. Docker Desktop > Settings).\n"
    "  2. Under Resources > File sharing, add the AppCtl root directory: {root}\n"
    "  3. Apply the settings and restart the container runtime.")


def first_run(db, inv):
    current = tool_version()
    LOGGER.debug_msg("First run: initializing AppCtl.", "bootstrap")
    run_migrations_only(db)
    db.update_option("version", current)
    # Only free-form help output can carry the setup message without breaking
    # a command's documented STDOUT/STDERR contract (results, success lines,
    # prompts, exact error output); every other command suppresses it.
    if inv.family != "help" or inv.machine or LOGGER.quiet:
        return
    LOGGER.success("AppCtl has been set up successfully.")
    if cli_manage.is_mac():
        out(MAC_RUNTIME_INSTRUCTIONS.format(root=root_dir()))


def check_upgrade(cfg, inv):
    """Compare the running version with the stored one; migrate when newer."""
    import upgrade
    db = state_db.get_db()
    if db is None:
        return
    current = tool_version()
    stored = db.get_option("version")
    if stored is False:
        first_run(db, inv)
        return
    nightly = cli_manage.is_nightly(current)
    if not nightly:
        if stored == current:
            return
        if (upgrade.parse_semver(stored) is not None and
                upgrade.semver_lt(current, stored)):
            msg = (f"AppCtl version {current} is older than the version {stored} "
                   "recorded in the database.")
            if inv.family == "cli":
                LOGGER.warning(msg + " Please update AppCtl.")
                return
            raise CliError(f"Error: {msg} Please update AppCtl with 'appctl cli update' "
                           "or your system package manager.")
    LOGGER.debug_msg(f"Upgrading from {stored} to {current}.", "bootstrap")
    try:
        projects = load_sites()
    except CliError:
        projects = []
    try:
        upgrade.run_upgrade(LOGGER, db, root_dir=root_dir(), packages_dir=packages_dir(),
                            tool_dir=os.path.dirname(os.path.abspath(__file__)),
                            version=current, settings=cfg.settings, projects=projects)
    except upgrade.UpgradeError as e:
        raise CliError(str(e))


def check_system_requirements(inv):
    if inv.family in EXEMPT_FAMILIES:
        return
    try:
        cli_manage.check_requirements(LOGGER)
    except cli_manage.RequirementError as e:
        raise CliError(str(e))


def auto_update_interval():
    raw = os.environ.get("APPCTL_AUTO_CHECK_UPDATE_DAYS")
    if raw in (None, ""):
        return 1
    try:
        return max(0, int(raw))
    except ValueError:
        return 1


def maybe_auto_update(inv):
    if os.environ.get("APPCTL_DISABLE_AUTO_CHECK_UPDATE"):
        return
    if inv.path in ("cli update", "cli check-update", "cli completions", "cli self-uninstall"):
        return
    try:
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        interactive = False
    if not interactive or not os.access(os.path.abspath(__file__), os.W_OK):
        return
    db = state_db.get_db()
    if db is None:
        return
    now = int(time.time())
    last = db.get_option("last_update_check")
    if last is not False:
        try:
            if (now - int(float(last))) // 86400 < auto_update_interval():
                return
        except ValueError:
            pass
    try:
        updates = cli_manage.find_updates(tool_version())
    except cli_manage.RequirementError as e:
        LOGGER.debug_msg(f"Automatic update check failed: {e}", "update")
        return
    db.update_option("last_update_check", str(now))
    db.update_option("last_update_check_result", json.dumps(updates))
    if not updates or cli_manage.is_mac():
        return
    LOGGER.info("A new version of AppCtl is available.")
    ctx = Context(CFG.settings if CFG is not None else {})
    ctx.assoc_list = []
    try:
        cmd_cli_update(ctx, [], {})
    except CliError as e:
        LOGGER.error(e.message)


def main(argv=None):
    global ROOT_CMD, CFG
    if argv is None:
        argv = sys.argv[1:]
    argv = list(argv)
    early = prescan_globals(argv)
    LOGGER.configure(color=early.get("color", "auto"), debug=early.get("debug"),
                     quiet=early.get("quiet"))
    LOGGER.delimiter()
    LOGGER.log("Invocation started.")
    try:
        ROOT_CMD = build_tree()
        inv = Invocation(argv)
        if inv.path == "cli completions":
            LOGGER.file_logging = False
        LOGGER.debug_msg(f"Using root dir '{root_dir()}'.", "bootstrap")
        cfg = load_config()
        CFG = cfg
        try:
            state_db.open_db(os.path.join(root_dir(), "db"))
        except state_db.DatabaseError as e:
            if os.environ.get("APPCTL_ROOT_DIR"):
                raise CliError(str(e))
            # Implicit (home-based) root that cannot be used: keep the
            # invocation working with a transient in-memory store.
            LOGGER.debug_msg(f"{e}; falling back to in-memory store.", "bootstrap")
            state_db.open_db(None)
        LOGGER.debug_msg("State database initialized.", "bootstrap")
        check_system_requirements(inv)
        check_upgrade(cfg, inv)
        maybe_auto_update(inv)
        if "color" not in early:
            LOGGER.configure(color=cfg.settings.get("color"))
        LOGGER.debug_msg("Configuration loaded.", "bootstrap")
        ai = find_alias_token(argv)
        if ai is not None:
            alias_name = argv.pop(ai)
            return run_aliased(alias_name, argv, cfg)
        return dispatch(rewrite(argv), cfg.settings)
    except UsageError as e:
        out(str(e))
        return 1
    except CliError as e:
        LOGGER.error(e.message, sensitive=e.sensitive)
        return e.code
    finally:
        db = state_db.get_db()
        if db is not None:
            db.close()
        LOGGER.flush()


if __name__ == "__main__":
    sys.exit(main())
