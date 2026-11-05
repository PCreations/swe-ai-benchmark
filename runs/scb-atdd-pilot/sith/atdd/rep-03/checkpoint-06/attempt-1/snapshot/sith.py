"""sith - a small static Python code intelligence tool.

Usage:
    python sith.py complete <file> <line> <col> [--fuzzy] [--project <dir>]
    python sith.py infer <file> <line> <col> [--project <dir>]
    python sith.py goto <file> <line> <col> [--follow-imports] [--project <dir>]
    python sith.py signatures <file> <line> <col> [--project <dir>]
    python sith.py references <file> <line> <col> [--scope file|project] [--project <dir>]
    python sith.py search <query> [--project <dir>]
    python sith.py names <file> [--all-scopes] [--project <dir>]
    python sith.py rename <file> <line> <col> --new-name <name> [--diff] [--project <dir>]
    python sith.py inline <file> <line> <col> [--diff] [--project <dir>]
    python sith.py extract-variable <file> <line> <col> --until <line>:<col> --name <name>
                   [--diff] [--project <dir>]
    python sith.py extract-function <file> <line> <col> --until <line>:<col> --name <name>
                   [--diff] [--project <dir>]
    python sith.py errors <file>
"""

import ast
import builtins
import json
import keyword
import os
import pkgutil
import re
import sys

from sith_engine import (SithError, Analysis, Loader, Inferer, Scope, build_scopes,
                         py_value, describe_value, _indent_of, _STDLIB,
                         is_ident_char, extract_receiver, SETTINGS)
import sith_env
from sith_nav import navigate, read_source
import sith_features as features
import sith_refactor as refactor

KEYWORDS = sorted(k for k in keyword.kwlist if not k.startswith("_"))


# --------------------------------------------------------------------------- completion

def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    if SETTINGS["case_insensitive"]:
        n = name.lower()
        p = prefix.lower()
    else:
        n, p = name, prefix
    if not fuzzy:
        return n.startswith(p)
    i = 0
    for ch in n:
        if i < len(p) and ch == p[i]:
            i += 1
    return i == len(p)


def sort_key(item):
    name, typ = item["name"], item["type"]
    if typ == "keyword":
        group = 3
    elif name.startswith("__") and name.endswith("__") and len(name) > 4:
        group = 2
    elif name.startswith("_"):
        group = 1
    else:
        group = 0
    return (group, name.lower(), name)


# --------------------------------------------------------------------------- imports

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FROM_IMPORT_RE = re.compile(r"^\s*from\s+(\.*)\s*([\w.]*)\s+import\s*\(?([^#]*)$")
_FROM_RE = re.compile(r"^\s*from\s+(\.*)([\w.]*)$")
_IMPORT_RE = re.compile(r"^\s*import\s+([^#]*)$")


def _project_modules(directory):
    """{name: kind} of modules and packages directly inside `directory`."""
    out = {}
    try:
        entries = sorted(os.listdir(directory))
    except OSError:
        return out
    for e in entries:
        full = os.path.join(directory, e)
        if e.endswith(".py") and os.path.isfile(full):
            n = e[:-3]
            if _IDENT.match(n) and n != "__init__":
                out[n] = True
        elif os.path.isdir(full) and _IDENT.match(e):
            if os.path.isfile(os.path.join(full, "__init__.py")) or _has_python(full):
                out[e] = True
    return out


def _has_python(directory, depth=3):
    try:
        entries = os.listdir(directory)
    except OSError:
        return False
    for e in entries:
        full = os.path.join(directory, e)
        if e.endswith(".py") and os.path.isfile(full):
            return True
        if depth > 0 and os.path.isdir(full) and _IDENT.match(e) and \
                _has_python(full, depth - 1):
            return True
    return False


def _submodule_names(mod):
    if mod is None:
        return []
    if mod.kind == "module":
        d = mod.obj.pkg_dir
        return list(_project_modules(d)) if d else []
    if mod.kind == "pymodule" and hasattr(mod.obj, "__path__"):
        try:
            return [m.name for m in pkgutil.iter_modules(mod.obj.__path__)]
        except Exception:
            return []
    return []


def _module_names_items(loader, level, dotted, base_dir):
    """Candidate module names for `import <dotted>.<prefix>`."""
    if dotted:
        mod = loader.load(dotted, level, base_dir)
        return _submodule_names(mod)
    if level:
        mod = loader.load(None, level, base_dir)
        return _submodule_names(mod)
    names = set(_project_modules(loader.root))
    names.update(n for n in _STDLIB if _IDENT.match(n))
    return sorted(names)


def _exported_items(inferer, mod):
    """[(name, type, description)] exported by a module for `from X import`."""
    out = []
    if mod is None:
        return out
    seen = set()
    if mod.kind == "module":
        local = mod.obj
        allnames = local.all_names()
        scope = Scope(local, None)
        last = {}
        for b in scope.bindings:
            last.setdefault(b.name, b)
            last[b.name] = b
        if allnames is not None:
            order = [n for n in local.all_names_list() if n in last]
        else:
            order = [n for n in last if not n.startswith("_")]
        for n in order:
            if n in seen:
                continue
            seen.add(n)
            typ, desc = inferer.describe(n, last[n], [scope])
            out.append((n, typ, desc))
    elif mod.kind == "pymodule":
        m = mod.obj
        names = getattr(m, "__all__", None)
        if not isinstance(names, (list, tuple)):
            names = [n for n in dir(m) if not n.startswith("_")]
        for n in names:
            if not isinstance(n, str) or n in seen:
                continue
            try:
                typ, desc = describe_value(n, py_value(getattr(m, n)))
            except Exception:
                continue
            seen.add(n)
            out.append((n, typ, desc))
    for n in _submodule_names(mod):
        if n not in seen and not n.startswith("_"):
            seen.add(n)
            out.append((n, "module", "module %s" % n))
    return out


def import_completions(before, prefix, loader, inferer, base_dir):
    """Completions for an import statement context, or None if not in one."""
    if ";" in before:
        before = before.rsplit(";", 1)[1]
    m = _FROM_IMPORT_RE.match(before)
    if m:
        dots, module, rest = m.groups()
        item = rest.split(",")[-1].strip()
        if " " in item or item != prefix:
            return []  # e.g. after "as"
        mod = loader.load(module or None, len(dots), base_dir)
        return [(n, t, d) for n, t, d in _exported_items(inferer, mod)]
    m = _FROM_RE.match(before)
    if m:
        dots, dotted = m.groups()
        parent = dotted.rsplit(".", 1)[0] if "." in dotted else ""
        return [(n, "module", "module %s" % n)
                for n in _module_names_items(loader, len(dots), parent, base_dir)]
    m = _IMPORT_RE.match(before)
    if m:
        item = m.group(1).split(",")[-1].strip()
        if " " in item:
            return []
        parent = item.rsplit(".", 1)[0] if "." in item else ""
        return [(n, "module", "module %s" % n)
                for n in _module_names_items(loader, 0, parent, base_dir)]
    return None


# --------------------------------------------------------------------------- complete

def complete(path, line_no, col, fuzzy, root=None, namespaces=None):
    lines = read_source(path, line_no, col)
    cur = lines[line_no - 1]

    before = cur[:col]
    start = col
    while start > 0 and is_ident_char(before[start - 1]):
        start -= 1
    prefix = before[start:]
    if prefix and prefix[0].isdigit():
        # numbers are not identifiers
        return []

    if before.strip() == "":
        indent = len(before.expandtabs())
    else:
        indent = _indent_of(cur)
    patched = list(lines)
    patched[line_no - 1] = " " * indent + "pass"

    loader = Loader(root or os.path.dirname(os.path.abspath(path)))
    analysis = Analysis("\n".join(patched), path, loader)
    inferer = Inferer(loader)

    results = []
    seen = set()

    def add(name, typ, desc):
        if name in seen or not matches(name, prefix, fuzzy):
            return
        seen.add(name)
        rest = name[len(prefix):]
        if SETTINGS["add_bracket"] and typ in ("function", "class"):
            rest += "("
        results.append({"name": name, "complete": rest,
                        "type": typ, "description": desc})

    imp = import_completions(before, prefix, loader, inferer, analysis.dir) \
        if before.lstrip().startswith(("import", "from")) else None
    if imp is not None:
        for name, typ, desc in imp:
            add(name, typ, desc)
        # stable sort: ties keep the module's export / definition order
        results.sort(key=lambda r: sort_key(r)[:2])
        return results

    scopes = build_scopes(analysis, lines, line_no, indent)

    is_attr = start > 0 and before[start - 1] == "."
    if is_attr:
        receiver_text = before[:start - 1]
        node = extract_receiver(receiver_text)
        values = inferer.infer_values(node, scopes) if node is not None else []
        for name, (b, bscopes) in inferer.union_attributes(values).items():
            if not matches(name, prefix, fuzzy):
                continue
            typ, desc = inferer.describe(name, b, bscopes)
            add(name, typ, desc)
        if not values and namespaces and isinstance(node, ast.Name) and \
                not inferer.lookup_bindings(node.id, scopes)[0]:
            entry = sith_env.ns_lookup(namespaces, node.id)
            attrs = entry.get("attributes") if entry is not None else None
            if isinstance(attrs, list):
                for a in attrs:
                    if isinstance(a, str):
                        add(a, "statement", "attribute (runtime)")
    else:
        for i, s in enumerate(scopes):
            for b in reversed(s.bindings):
                if b.name in seen or not matches(b.name, prefix, fuzzy):
                    continue
                typ, desc = inferer.describe(b.name, b, scopes[i:])
                add(b.name, typ, desc)
        kwset = set(keyword.kwlist)
        for n in dir(builtins):
            if n in kwset or n in seen or not matches(n, prefix, fuzzy):
                continue
            typ, desc = describe_value(n, py_value(getattr(builtins, n)))
            add(n, typ, desc)
        for n, entry in sith_env.ns_names(namespaces):
            typ = sith_env.ns_type(entry)
            add(n, typ, "%s (runtime)" % typ)
        for kw in KEYWORDS:
            if matches(kw, prefix, fuzzy):
                results.append({"name": kw, "complete": kw[len(prefix):],
                                "type": "keyword", "description": kw})

    results.sort(key=sort_key)
    return results


USAGE = ("usage: sith.py complete <file> <line> <col> [--fuzzy] [--project <dir>]\n"
         "       sith.py infer <file> <line> <col> [--project <dir>]\n"
         "       sith.py goto <file> <line> <col> [--follow-imports] [--project <dir>]\n"
         "       sith.py signatures <file> <line> <col> [--project <dir>]\n"
         "       sith.py references <file> <line> <col> [--scope file|project]"
         " [--project <dir>]\n"
         "       sith.py search <query> [--project <dir>]\n"
         "       sith.py names <file> [--all-scopes] [--project <dir>]\n"
         "       sith.py rename <file> <line> <col> --new-name <name> [--diff]"
         " [--project <dir>]\n"
         "       sith.py inline <file> <line> <col> [--diff] [--project <dir>]\n"
         "       sith.py extract-variable <file> <line> <col> --until <line>:<col>"
         " --name <name> [--diff] [--project <dir>]\n"
         "       sith.py extract-function <file> <line> <col> --until <line>:<col>"
         " --name <name> [--diff] [--project <dir>]\n"
         "       sith.py errors <file>\n"
         "       sith.py context <file> <line> <col> [--project <dir>]\n"
         "       sith.py env list | find-virtualenvs [--path <dir>] | info [<executable>]\n"
         "       sith.py project init [<dir>] [--environment <exe>] [--sys-path <p,...>]"
         " [--added-sys-path <p,...>]\n"
         "  analysis commands accept --interpreter [--namespaces <file>];\n"
         "  all commands accept --setting key=value (repeatable)\n")

ANALYSIS = ("complete", "infer", "goto", "signatures")

# command -> (number of positional args after the command, allowed flags)
COMMANDS = {
    "complete": (3, {"--fuzzy", "--interpreter"}),
    "infer": (3, {"--interpreter"}),
    "goto": (3, {"--follow-imports", "--interpreter"}),
    "signatures": (3, {"--interpreter"}),
    "references": (3, set()),
    "search": (1, set()),
    "names": (1, {"--all-scopes"}),
    "rename": (3, {"--diff"}),
    "inline": (3, {"--diff"}),
    "extract-variable": (3, {"--diff"}),
    "extract-function": (3, {"--diff"}),
    "errors": (1, set()),
    "context": (3, set()),
}
# option -> commands accepting it (None: every command)
VALUE_OPTIONS = {"--project": None, "--scope": ("references",),
                 "--new-name": ("rename",),
                 "--until": ("extract-variable", "extract-function"),
                 "--name": ("extract-variable", "extract-function"),
                 "--namespaces": ANALYSIS,
                 "--setting": None}
MULTI_OPTIONS = {"--setting"}
REQUIRED_OPTIONS = {"rename": ("--new-name",),
                    "extract-variable": ("--until", "--name"),
                    "extract-function": ("--until", "--name")}


def split_settings(argv):
    """Remove `--setting key=value` pairs from argv; return (rest, settings) or None."""
    rest, settings = [], []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--setting":
            if i + 1 >= len(argv):
                return None
            settings.append(argv[i + 1])
            i += 2
            continue
        if a.startswith("--setting="):
            settings.append(a.split("=", 1)[1])
        else:
            rest.append(a)
        i += 1
    return rest, settings


def parse_args(argv):
    """Return (args, flags, options) or None on usage error."""
    args, flags, options = [], set(), {}
    i = 0
    while i < len(argv):
        a = argv[i]
        name, value = a, None
        if a.startswith("--") and "=" in a:
            name, value = a.split("=", 1)
        if name in VALUE_OPTIONS:
            if value is None:
                if i + 1 >= len(argv):
                    return None
                value = argv[i + 1]
                i += 1
            if name in MULTI_OPTIONS:
                options.setdefault(name, []).append(value)
            else:
                if name in options:
                    return None
                options[name] = value
        elif a.startswith("--") and len(a) > 2:
            flags.add(a)
        else:
            args.append(a)
        i += 1
    if not args or args[0] not in COMMANDS:
        return None
    nargs, allowed = COMMANDS[args[0]]
    if len(args) != nargs + 1 or not flags <= allowed:
        return None
    for opt in REQUIRED_OPTIONS.get(args[0], ()):
        if opt not in options:
            return None
    if options.get("--scope", "file") not in ("file", "project"):
        return None
    return args, flags, options


def emit(out):
    sys.stdout.write(json.dumps(out, separators=(",", ":")) + "\n")
    sys.stdout.flush()
    return 0


def special_command(argv):
    """`env` / `project` commands; return an exit code."""
    split = split_settings(argv)
    if split is None:
        sys.stderr.write(USAGE)
        return 1
    argv, settings = split
    try:
        sith_env.parse_settings(settings)
        if argv[0] == "env":
            return emit(sith_env.env_command(argv[1:]))
        if len(argv) < 2 or argv[1] != "init":
            sys.stderr.write(USAGE)
            return 1
        return emit(sith_env.project_init(argv[2:]))
    except SithError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1


def main(argv):
    if argv and argv[0] in ("env", "project"):
        return special_command(argv)
    parsed = parse_args(argv)
    if parsed is None:
        sys.stderr.write(USAGE)
        return 1
    args, flags, options = parsed
    command = args[0]
    for opt, cmds in VALUE_OPTIONS.items():
        if cmds is not None and opt in options and command not in cmds:
            sys.stderr.write("error: %s is not valid for %s\n" % (opt, command))
            return 1
    if "--namespaces" in options and "--interpreter" not in flags:
        sys.stderr.write("error: --namespaces requires --interpreter\n")
        return 1
    project = options.get("--project")
    if project is not None:
        if not os.path.isdir(project):
            sys.stderr.write("error: project directory not found: %s\n" % project)
            return 1
        project = os.path.abspath(project)
    if COMMANDS[command][0] == 3:
        try:
            line_no = int(args[2])
            col = int(args[3])
        except ValueError:
            sys.stderr.write("error: line and column must be integers\n")
            return 1
    try:
        settings = sith_env.parse_settings(options.get("--setting", []))
        if command == "search":
            config_root = project or os.getcwd()
        else:
            config_root = project or os.path.dirname(os.path.abspath(args[1]))
        sith_env.apply_configuration(config_root, settings)
        namespaces = None
        if "--namespaces" in options:
            namespaces = sith_env.load_namespaces(options["--namespaces"])

        if command == "complete":
            out = {"completions": complete(args[1], line_no, col, "--fuzzy" in flags,
                                           project, namespaces)}
        elif command in ("infer", "goto"):
            out = {"definitions": navigate(command, args[1], line_no, col, project,
                                           "--follow-imports" in flags, namespaces)}
        elif command == "signatures":
            out = {"signatures": features.signatures(args[1], line_no, col, project)}
        elif command == "context":
            lines = read_source(args[1], line_no, col)
            loader = Loader(project or os.path.dirname(os.path.abspath(args[1])))
            analysis = Analysis("\n".join(lines), args[1], loader)
            out = {"context": sith_env.context(analysis, lines, line_no, col)}
        elif command == "references":
            out = {"references": features.references(
                args[1], line_no, col, options.get("--scope", "file"), project)}
        elif command == "search":
            out = {"results": features.search(args[1], project or os.getcwd())}
        elif command == "names":
            out = {"names": features.names(args[1], "--all-scopes" in flags, project)}
        elif command == "errors":
            out = {"errors": refactor.errors(args[1])}
        else:
            if command == "rename":
                result = refactor.rename(args[1], line_no, col, options["--new-name"],
                                         project)
            elif command == "inline":
                result = refactor.inline(args[1], line_no, col, project)
            elif command == "extract-variable":
                result = refactor.extract_variable(args[1], line_no, col,
                                                   options["--until"], options["--name"],
                                                   project)
            else:
                result = refactor.extract_function(args[1], line_no, col,
                                                   options["--until"], options["--name"],
                                                   project)
            out = result.render("--diff" in flags)
            if isinstance(out, str):
                sys.stdout.write(out)
                sys.stdout.flush()
                return 0
    except SithError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    return emit(out)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
