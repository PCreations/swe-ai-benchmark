#!/usr/bin/env python3
"""appctl - hierarchical command-line dispatcher."""
import json
import os
import re
import shlex
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import miniyaml  # noqa: E402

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
    "color": {"runtime": True, "file": True, "default": "auto"},
    "debug": {"runtime": True, "file": False, "default": False, "flag": True},
    "quiet": {"runtime": True, "file": False, "default": False, "flag": True},
    "path": {"runtime": True, "file": False, "default": None, "hidden": True},
}

GLOBAL_FLAGS = {k for k, s in GLOBAL_PARAM_SPECS.items() if s["runtime"] and s.get("flag")}
GLOBAL_PARAMS = {k for k, s in GLOBAL_PARAM_SPECS.items() if s["runtime"] and not s.get("flag")}
DEPRECATED_PARAMS = {k for k, s in GLOBAL_PARAM_SPECS.items() if s.get("deprecated")}


class CliError(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.message = message
        self.code = code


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
                 alias=None, defaults=None, synonyms=None):
        self.name = name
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
# Handlers
# --------------------------------------------------------------------------

class Context:
    def __init__(self, config):
        self.config = config

    def success(self, msg):
        if not self.config.get("quiet"):
            out(f"Success: {msg}")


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


def cmd_site_delete(ctx, args, assoc):
    for name in args:
        ctx.success(f"Deleted site '{name}'.")


def cmd_user_create(ctx, args, assoc):
    ctx.success(f"Created user '{args[0]}' ({assoc['email']}).")


def build_tree():
    root = Command("", synopsis="", shortdesc="")
    cli = root.add(Command("cli", shortdesc="Review, update, and inspect appctl itself."))
    cli.add(Command("version", handler=cmd_cli_version, shortdesc="Print the appctl version."))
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
    user = root.add(Command("user", shortdesc="Create and manage users.",
                            synonyms={"new": "create", "add": "create"}))
    user.add(Command("create", handler=cmd_user_create, synopsis="<login> --email=<email>",
                     shortdesc="Create a new user."))
    return root


ROOT_CMD = None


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
                    err(f"Warning: The --{base_key} global parameter is deprecated.")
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


def validate(cmd, args, assoc_list):
    tokens = cmd.tokens
    pos_tokens = [t for t in tokens if t.kind == "positional"]
    required_pos = [t for t in pos_tokens if not t.optional]
    repeating = any(t.repeating for t in pos_tokens)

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

    check_disabled(node, merged.get("disabled_commands"))

    if node.handler is None:
        print_parent_usage(node)
        return 1 if idx < len(positionals) or assoc_list else 0

    args, assoc = validate(node, positionals[idx:], assoc_list)
    node.handler(Context(merged), args, assoc)
    return 0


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
        err(e.message)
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
        err("Error: Cannot connect over SSH using provided configuration.")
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
    def __init__(self, settings, aliases):
        self.settings = settings
        self.aliases = aliases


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
    ensure_global_config(gpath)
    sources = []
    if os.path.isfile(gpath):
        sources.append(load_config_file(gpath))
    ppath = find_project_config(os.getcwd())
    if ppath:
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
    if aliases and "@all" not in aliases:
        aliases["@all"] = sorted((n for n, v in aliases.items() if isinstance(v, dict)),
                                 key=lambda n: (n.lower(), n))
    return Config(settings, aliases)


def main(argv=None):
    global ROOT_CMD
    if argv is None:
        argv = sys.argv[1:]
    try:
        ROOT_CMD = build_tree()
        cfg = load_config()
        argv = list(argv)
        ai = find_alias_token(argv)
        if ai is not None:
            alias_name = argv.pop(ai)
            return run_aliased(alias_name, argv, cfg)
        return dispatch(rewrite(argv), cfg.settings)
    except UsageError as e:
        out(str(e))
        return 1
    except CliError as e:
        err(e.message)
        return e.code


if __name__ == "__main__":
    sys.exit(main())
