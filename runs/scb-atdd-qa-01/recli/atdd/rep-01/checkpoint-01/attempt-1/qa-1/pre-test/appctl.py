#!/usr/bin/env python3
"""appctl - hierarchical command-line dispatcher."""

import os
import re
import sys

VERSION = "0.1.0"


class CLIError(Exception):
    """Error reported to STDERR with an exit code."""

    def __init__(self, message, code=1):
        super().__init__(message)
        self.message = message
        self.code = code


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
GLOBAL_FLAGS = {"debug", "quiet", "color"}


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
    return False


def extract_globals(argv, strict):
    config = {"color": True, "debug": False, "quiet": False}
    rest = []
    seen_positional = False
    for token in argv:
        if not token.startswith("--"):
            seen_positional = True
        if is_global(token) and not (strict and seen_positional):
            key, value = split_token(token)
            if key.startswith("no-"):
                config[key[3:]] = False
            else:
                config[key] = value
            continue
        rest.append(token)
    return config, rest


def validate_args(cmd, positionals, assoc_tokens):
    pos_params = [p for p in cmd.params if p.kind == "positional"]
    assoc_params = {p.name: p for p in cmd.params if p.kind == "assoc"}
    flag_params = {p.name: p for p in cmd.params if p.kind == "flag"}
    generic = any(p.kind == "generic" for p in cmd.params)

    # Positionals.
    args = []
    required_count = sum(1 for p in pos_params if not p.optional)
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
        sys.stdout.write(text + "\n")

    def success(self, text):
        if not self.config.get("quiet"):
            self.out(f"Success: {text}")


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
    ctx.out(render_help(cmd))


def h_cli_version(ctx, args, assoc):
    ctx.out(f"appctl {VERSION}")


def h_cli_info(ctx, args, assoc):
    ctx.out(f"appctl version:\t{VERSION}")
    ctx.out(f"Python version:\t{sys.version.split()[0]}")
    strict = "on" if os.environ.get("APPCTL_STRICT_ARGS_MODE") else "off"
    ctx.out(f"Strict args mode:\t{strict}")


def h_site_create(ctx, args, assoc):
    title = assoc.get("title", args[0])
    ctx.success(f"Created site '{args[0]}' (type: {assoc['type']}, title: {title}).")


def h_site_delete(ctx, args, assoc):
    for name in args:
        ctx.success(f"Deleted site '{name}'.")


def h_site_update(ctx, args, assoc):
    fields = ", ".join(f"{k}={assoc[k]}" for k in sorted(assoc))
    ctx.success(f"Updated site '{args[0]}' ({fields}).")


def h_site_list(ctx, args, assoc):
    ctx.out(f"No sites found (format: {assoc['format']}).")


def build_tree():
    root = Command(None)
    root.add(Command("help", synopsis="[<command>...]",
                     shortdesc="Get help on appctl, or on a specific command.",
                     handler=h_help))
    cli = root.add(Command("cli", shortdesc="Review current appctl info."))
    cli.add(Command("version", shortdesc="Print appctl version.", handler=h_cli_version))
    cli.add(Command("info", shortdesc="Print various details about the appctl environment.",
                    handler=h_cli_info))
    site = root.add(Command("site", shortdesc="Manage sites."))
    site.add(Command("create", synopsis="<site-name> [--type=<type>] [--title=<title>] [--force]",
                     shortdesc="Create a new site.", handler=h_site_create,
                     defaults={"type": "single"}))
    site.add(Command("delete", synopsis="<site-name>... [--yes]",
                     shortdesc="Delete one or more sites.", handler=h_site_delete))
    site.add(Command("update", synopsis="<site-name> --title=<title> [--<field>=<value>]",
                     shortdesc="Update a site's title and other fields.", handler=h_site_update))
    site.add(Command("list", synopsis="[--format=<format>]", shortdesc="List sites.",
                     handler=h_site_list, alias="ls", defaults={"format": "table"}))
    return root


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


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    root = build_tree()
    strict = bool(os.environ.get("APPCTL_STRICT_ARGS_MODE"))
    try:
        argv = rewrite(argv)
        config, rest = extract_globals(argv, strict)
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
        if not positionals and not assoc_tokens:
            sys.stdout.write(render_help(root) + "\n")
            return 0
        cmd, remaining = resolve(root, positionals)
        if cmd is root:
            sys.stdout.write(render_help(root) + "\n")
            return 0
        if cmd.handler is None:
            sys.stdout.write(render_help(cmd) + "\n")
            return 0
        args, assoc = validate_args(cmd, remaining, assoc_tokens)
        ctx = Context(root, config)
        result = cmd.handler(ctx, args, assoc)
        return int(result or 0)
    except UsageError as e:
        sys.stdout.write(e.usage + "\n")
        return 1
    except CLIError as e:
        sys.stderr.write(e.message + "\n")
        return e.code


if __name__ == "__main__":
    sys.exit(main())
