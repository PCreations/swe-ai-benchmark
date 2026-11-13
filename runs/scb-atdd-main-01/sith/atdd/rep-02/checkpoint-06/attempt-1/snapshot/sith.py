"""sith - a small static Python code-completion tool.

Usage:
    python sith.py complete <file> <line> <col> [--fuzzy] [--project <dir>]
    python sith.py infer <file> <line> <col> [--project <dir>]
    python sith.py goto <file> <line> <col> [--follow-imports] [--project <dir>]
    python sith.py signatures <file> <line> <col> [--project <dir>]
    python sith.py references <file> <line> <col> [--scope file|project] [--project <dir>]
    python sith.py search <query> [--project <dir>]
    python sith.py names <file> [--all-scopes] [--project <dir>]
    python sith.py context <file> <line> <col> [--project <dir>]
    python sith.py env list | find-virtualenvs [--path <dir>] | info [<executable>]
    python sith.py project init [<dir>] [--environment <exe>] [--sys-path <p,...>]
                                [--added-sys-path <p,...>]

Global flags: --setting key=value (repeatable); analysis commands also accept
--interpreter [--namespaces <file.json>] for runtime-namespace fallback.
"""

import ast
import builtins
import contextlib
import difflib
import importlib
import inspect
import io
import json
import keyword
import os
import re as _re
import sys
import tokenize

KEYWORDS = list(keyword.kwlist)
KEYWORD_SET = set(KEYWORDS)

# Avoid importing things from the directory containing this script.
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != _SCRIPT_DIR]


class SithError(Exception):
    pass


# --------------------------------------------------------------------------- values


class RtVal:
    """A runtime (imported) Python object."""

    def __init__(self, obj):
        self.obj = obj


class AstModule:
    def __init__(self, name, scope):
        self.name = name
        self.scope = scope


class AstClass:
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope  # scope in which the class is defined
        self.name = node.name


class AstFunc:
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope


class Instance:
    def __init__(self, cls):
        self.cls = cls  # RtVal (class) or AstClass

    @property
    def cls_name(self):
        if isinstance(self.cls, AstClass):
            return self.cls.name
        return getattr(self.cls.obj, "__name__", "object")


class NsVal:
    """A value coming from a runtime namespace (interpreter mode)."""

    def __init__(self, name, entry):
        self.name = name
        self.entry = entry if isinstance(entry, dict) else {}

    @property
    def typ(self):
        t = self.entry.get("type")
        return t if isinstance(t, str) and t else "object"


class NsBinding:
    def __init__(self, name, entry):
        self.name = name
        self.entry = entry
        self.kind = "ns"

    def value(self):
        return NsVal(self.name, self.entry)

    def values(self):
        return [self.value()]

    def describe(self):
        t = self.value().typ
        return t, "%s (runtime)" % t


class NsAttrBinding:
    def __init__(self, name, owner):
        self.name = name
        self.owner = owner
        self.kind = "nsattr"

    def value(self):
        return None

    def values(self):
        return []

    def describe(self):
        return "statement", "statement"


# Merged runtime namespaces (first match wins); empty unless interpreter mode.
NAMESPACES = {}


def is_class_val(v):
    return isinstance(v, AstClass) or (isinstance(v, RtVal) and inspect.isclass(v.obj))


def describe_val(name, v):
    if isinstance(v, NsVal):
        return v.typ, "%s (runtime)" % v.typ
    if isinstance(v, AstModule):
        return "module", "module %s" % v.name
    if isinstance(v, AstClass):
        return "class", "class %s" % name
    if isinstance(v, AstFunc):
        return "function", "def %s(...)" % name
    if isinstance(v, Instance):
        return "instance", "instance of %s" % v.cls_name
    if isinstance(v, RtVal):
        obj = v.obj
        if inspect.ismodule(obj):
            return "module", "module %s" % obj.__name__
        if inspect.isclass(obj):
            return "class", "class %s" % name
        if callable(obj) or inspect.isroutine(obj) or inspect.ismethoddescriptor(obj):
            return "function", "def %s(...)" % name
        return "instance", "instance of %s" % type(obj).__name__
    return "statement", "statement"


# --------------------------------------------------------------------------- bindings

_IN_PROGRESS = set()


def val_key(v):
    if isinstance(v, AstClass):
        return ("c", id(v.node))
    if isinstance(v, AstFunc):
        return ("f", id(v.node))
    if isinstance(v, AstModule):
        return ("m", id(v.scope))
    if isinstance(v, Instance):
        return ("i", val_key(v.cls))
    if isinstance(v, RtVal):
        return ("r", id(v.obj))
    return ("o", id(v))


def dedupe(vals):
    out, seen = [], set()
    for v in vals:
        if v is None:
            continue
        k = val_key(v)
        if k not in seen:
            seen.add(k)
            out.append(v)
    return out


def instances_from_annotation(ann, scope, line):
    if ann is None:
        return []
    if isinstance(ann, ast.Constant):
        if ann.value is None:
            return [Instance(RtVal(type(None)))]
        if isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value, mode="eval").body
            except Exception:
                return []
            return instances_from_annotation(ann, scope, line)
        return []
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        return dedupe(instances_from_annotation(ann.left, scope, line) +
                      instances_from_annotation(ann.right, scope, line))
    if isinstance(ann, ast.Subscript):
        base = ann.value
        bname = base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", "")
        if bname in ("Optional", "Union"):
            sl = ann.slice
            elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
            out = []
            for e in elts:
                out += instances_from_annotation(e, scope, line)
            if bname == "Optional":
                out.append(Instance(RtVal(type(None))))
            return dedupe(out)
        ann = base
    out = []
    for v in infer_all(ann, scope, line):
        if is_class_val(v):
            out.append(Instance(v))
    return dedupe(out)


class Binding:
    def __init__(self, name, kind, node, scope, value_expr=None, modname=None,
                 import_full=None, level=0, attr=None):
        self.name = name
        self.kind = kind  # def, class, import, importfrom, assign, param, except, other
        self.node = node
        self.scope = scope
        self.value_expr = value_expr
        self.modname = modname
        self.import_full = import_full
        self.level = level
        self.attr = attr
        self.self_value = None
        self.target = None
        self.stub = None
        self._cache = None
        self._computing = False
        self._done = False

    def values(self):
        if self._done:
            return self._cache
        if self._computing:
            return []
        self._computing = True
        try:
            v = dedupe(self._compute())
        except RecursionError:
            v = []
        except Exception:
            v = []
        self._computing = False
        self._cache = v
        self._done = True
        return v

    def value(self):
        vs = self.values()
        return vs[0] if vs else None

    def _compute(self):
        if self.stub is not None:
            sv = self.stub.values()
            if sv:
                return sv
        k = self.kind
        if k == "def":
            return [make_func(self.node, self.scope)]
        if k == "class":
            return [make_class(self.node, self.scope)]
        if k == "import":
            if self.import_full and self.import_full != self.modname:
                resolve_module(self.import_full, 0, self.scope.ctx_dir)
            return [resolve_module(self.modname, 0, self.scope.ctx_dir)]
        if k == "importfrom":
            mod = resolve_module(self.modname, self.level, self.scope.ctx_dir)
            if mod is not None:
                b = get_attr(mod, self.attr)
                if b is not None:
                    return b.values()
            full = ((self.modname + ".") if self.modname else "") + self.attr
            return [resolve_module(full, self.level, self.scope.ctx_dir)]
        line = getattr(self.node, "lineno", None)
        if k == "assign":
            if self.value_expr is not None:
                return infer_all(self.value_expr, self.scope, line)
            if isinstance(self.node, ast.AnnAssign):
                return instances_from_annotation(self.node.annotation, self.scope, line)
            return []
        if k == "param":
            if self.self_value is not None:
                return [self.self_value]
            ann = getattr(self.node, "annotation", None)
            if ann is not None:
                return instances_from_annotation(ann, self.scope.parent or self.scope, None)
            if self.value_expr is not None:
                return infer_all(self.value_expr, self.scope.parent or self.scope, None)
            return call_site_values(self)
        if k == "except":
            t = self.node.type
            if t is None:
                return []
            elts = t.elts if isinstance(t, ast.Tuple) else [t]
            out = []
            for e in elts:
                for v in infer_all(e, self.scope, line):
                    if is_class_val(v):
                        out.append(Instance(v))
            return out
        return []

    def describe(self):
        k = self.kind
        if k == "def":
            return "function", "def %s(...)" % self.name
        if k == "class":
            return "class", "class %s" % self.name
        if k == "import":
            return "module", "module %s" % self.modname
        if k == "param":
            return "param", "param %s" % self.name
        v = self.value()
        if v is None:
            return "statement", "statement"
        return describe_val(self.name, v)


class RtBinding:
    def __init__(self, name, container):
        self.name = name
        self.container = container
        self.kind = "rt"

    def value(self):
        try:
            return RtVal(getattr(self.container, self.name))
        except Exception:
            return None

    def values(self):
        v = self.value()
        return [v] if v is not None else []

    def describe(self):
        v = self.value()
        if v is None:
            return "statement", "statement"
        return describe_val(self.name, v)


class ValBinding:
    def __init__(self, name, val):
        self.name = name
        self.val = val
        self.kind = "val"

    def value(self):
        return self.val

    def values(self):
        return [self.val] if self.val is not None else []

    def describe(self):
        return describe_val(self.name, self.val)


_OBJ_CACHE = {}


def make_func(node, scope):
    key = ("f", id(node))
    if key not in _OBJ_CACHE:
        _OBJ_CACHE[key] = (node, AstFunc(node, scope))
    return _OBJ_CACHE[key][1]


def make_class(node, scope):
    key = ("c", id(node))
    if key not in _OBJ_CACHE:
        _OBJ_CACHE[key] = (node, AstClass(node, scope))
    return _OBJ_CACHE[key][1]


# --------------------------------------------------------------------------- scopes


class Scope:
    def __init__(self, kind, parent, ctx_dir, node=None):
        self.kind = kind  # module, function, class, builtins
        self.parent = parent
        self.ctx_dir = ctx_dir
        self.node = node
        self.names = {}
        self.params = {}
        self.tree = None
        self.modname = None
        self.relpath = ""
        self.lines = None
        self.source = None
        self.is_stub = False

    def add(self, b):
        self.names[b.name] = b

    def lookup(self, name):
        s = self
        first = True
        while s is not None:
            if first or s.kind != "class":
                b = s.names.get(name)
                if b is not None:
                    return b
            first = False
            s = s.parent
        b = BUILTINS.names.get(name)
        if b is None and name in NAMESPACES:
            b = NsBinding(name, NAMESPACES[name])
        return b


def _make_builtins():
    s = Scope("builtins", None, None)
    for n in dir(builtins):
        if n in KEYWORD_SET:
            continue
        s.add(RtBinding(n, builtins))
    return s


BUILTINS = _make_builtins()

COMPOUND_BODIES = ("body", "orelse", "finalbody")


def iter_stmts(body):
    for s in body:
        yield s
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for field in COMPOUND_BODIES:
            sub = getattr(s, field, None)
            if isinstance(sub, list) and sub and isinstance(sub[0], ast.stmt):
                yield from iter_stmts(sub)
        for h in getattr(s, "handlers", None) or []:
            yield h
            yield from iter_stmts(h.body)
        for c in getattr(s, "cases", None) or []:
            yield from iter_stmts(c.body)


def target_names(t):
    if isinstance(t, ast.Name):
        yield t.id
    elif isinstance(t, (ast.Tuple, ast.List)):
        for e in t.elts:
            yield from target_names(e)
    elif isinstance(t, ast.Starred):
        yield from target_names(t.value)


def collect(scope, body, limit):
    for stmt in iter_stmts(body):
        if limit is not None and getattr(stmt, "lineno", 0) > limit:
            continue
        add_stmt(scope, stmt)


def add_stmt(scope, stmt):
    if isinstance(stmt, ast.ImportFrom):
        for a in stmt.names:
            if a.name == "*":
                star_import(scope, stmt.module or "", stmt.level or 0)
    for bnd in stmt_bindings(scope, stmt):
        if bnd.kind == "augassign":
            if bnd.name not in scope.names:
                bnd.kind = "assign"
                scope.add(bnd)
            continue
        scope.add(bnd)


_SB_CACHE = {}


def stmt_bindings(scope, stmt):
    key = (id(scope), id(stmt))
    hit = _SB_CACHE.get(key)
    if hit is not None and hit[0] is scope and hit[1] is stmt:
        return hit[2]
    res = _stmt_bindings(scope, stmt)
    _SB_CACHE[key] = (scope, stmt, res)
    return res


def _stmt_bindings(scope, stmt):
    out = []
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
        out.append(Binding(stmt.name, "def", stmt, scope))
    elif isinstance(stmt, ast.ClassDef):
        out.append(Binding(stmt.name, "class", stmt, scope))
    elif isinstance(stmt, ast.Import):
        for a in stmt.names:
            if a.asname:
                out.append(Binding(a.asname, "import", stmt, scope, modname=a.name,
                                   import_full=a.name))
            else:
                first = a.name.split(".")[0]
                out.append(Binding(first, "import", stmt, scope, modname=first,
                                   import_full=a.name))
    elif isinstance(stmt, ast.ImportFrom):
        for a in stmt.names:
            if a.name != "*":
                out.append(Binding(a.asname or a.name, "importfrom", stmt, scope,
                                   modname=stmt.module or "", level=stmt.level or 0,
                                   attr=a.name))
    elif isinstance(stmt, ast.Assign):
        for t in stmt.targets:
            if isinstance(t, ast.Name):
                out.append(Binding(t.id, "assign", stmt, scope, value_expr=stmt.value))
            else:
                for n in target_names(t):
                    out.append(Binding(n, "assign", stmt, scope))
    elif isinstance(stmt, ast.AnnAssign):
        if isinstance(stmt.target, ast.Name):
            out.append(Binding(stmt.target.id, "assign", stmt, scope, value_expr=stmt.value))
    elif isinstance(stmt, ast.AugAssign):
        if isinstance(stmt.target, ast.Name):
            out.append(Binding(stmt.target.id, "augassign", stmt, scope))
    elif isinstance(stmt, (ast.For, ast.AsyncFor)):
        for n in target_names(stmt.target):
            out.append(Binding(n, "other", stmt, scope))
    elif isinstance(stmt, (ast.With, ast.AsyncWith)):
        for item in stmt.items:
            if item.optional_vars is not None:
                for n in target_names(item.optional_vars):
                    out.append(Binding(n, "other", stmt, scope))
    elif isinstance(stmt, ast.ExceptHandler):
        if stmt.name:
            out.append(Binding(stmt.name, "except", stmt, scope))
    return out


def star_import(scope, modname, level):
    mod = resolve_module(modname, level, scope.ctx_dir)
    if mod is None:
        return
    if isinstance(mod, AstModule):
        explicit = module_all(mod)
        names = explicit if explicit is not None else \
            [n for n in list(mod.scope.names) if not n.startswith("_")]
        for n in names:
            b = mod.scope.names.get(n)
            if b is None and explicit is not None:
                sub = resolve_absolute(mod.scope.modname + "." + n, local_only=True) \
                    if mod.scope.modname else None
                if sub is not None:
                    b = ValBinding(n, sub)
            if b is not None:
                scope.names[n] = b
    elif isinstance(mod, RtVal):
        obj = mod.obj
        for n in exported_names(mod):
            if hasattr(obj, n):
                scope.add(RtBinding(n, obj))


def function_scope(node, parent, limit=None):
    s = Scope("function", parent, parent.ctx_dir, node)
    a = node.args
    params = list(a.posonlyargs) + list(a.args)
    allp = params + ([a.vararg] if a.vararg else []) + list(a.kwonlyargs) + \
        ([a.kwarg] if a.kwarg else [])
    defaults = {}
    for p, d in zip(params[len(params) - len(a.defaults):], a.defaults):
        defaults[id(p)] = d
    for p, d in zip(a.kwonlyargs, a.kw_defaults):
        if d is not None:
            defaults[id(p)] = d
    for i, p in enumerate(allp):
        b = Binding(p.arg, "param", p, s)
        b.value_expr = defaults.get(id(p))
        if i == 0 and params and p is params[0] and parent.kind == "class" \
                and isinstance(parent.node, ast.ClassDef):
            decos = [d.id for d in node.decorator_list if isinstance(d, ast.Name)]
            if "staticmethod" not in decos:
                cls = AstClass(parent.node, parent.parent)
                b.self_value = cls if "classmethod" in decos else Instance(cls)
        s.add(b)
        s.params[p.arg] = b
    collect(s, node.body, limit)
    return s


def class_scope(node, parent, limit=None):
    s = Scope("class", parent, parent.ctx_dir, node)
    collect(s, node.body, limit)
    return s


# --------------------------------------------------------------------------- modules

_MODULE_CACHE = {}

PROJECT_ROOT = [None]

# --------------------------------------------------------------------------- settings / config

SETTING_DEFAULTS = {
    "case_insensitive": True,
    "dynamic_params": True,
    "smart_sys_path": True,
    "add_bracket": False,
}
CLI_SETTINGS = {}
_CONFIG_CACHE = {}


def parse_bool(text):
    t = str(text).strip().lower()
    if t == "true":
        return True
    if t == "false":
        return False
    raise ValueError(text)


def load_project_config(root=None):
    """Return the parsed .sith/project.json for `root` (or {} if absent/invalid)."""
    root = root or PROJECT_ROOT[0]
    if not root:
        return {}
    root = os.path.abspath(root)
    if root in _CONFIG_CACHE:
        return _CONFIG_CACHE[root]
    cfg = {}
    p = os.path.join(root, ".sith", "project.json")
    if os.path.isfile(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg = data
        except Exception:
            cfg = {}
    _CONFIG_CACHE[root] = cfg
    return cfg


def get_setting(name):
    if name in CLI_SETTINGS:
        return CLI_SETTINGS[name]
    cfg = load_project_config()
    v = cfg.get(name)
    if isinstance(v, bool):
        return v
    return SETTING_DEFAULTS[name]


def _cfg_paths(cfg, key, root):
    v = cfg.get(key)
    if not isinstance(v, list):
        return []
    out = []
    for p in v:
        if isinstance(p, str) and p:
            out.append(os.path.normpath(os.path.join(root or os.getcwd(), os.path.expanduser(p))))
    return out


_ROOTS_CACHE = {}


def search_roots():
    """Directories searched for project (non-stdlib) imports, in order."""
    root = PROJECT_ROOT[0]
    key = (root, tuple(sorted(CLI_SETTINGS.items())))
    hit = _ROOTS_CACHE.get(key)
    if hit is not None:
        return hit
    cfg = load_project_config(root) if root else {}
    explicit = _cfg_paths(cfg, "sys_path", root)
    added = _cfg_paths(cfg, "added_sys_path", root)
    roots = []
    if explicit:
        roots += explicit
    elif get_setting("smart_sys_path") and root:
        roots.append(os.path.abspath(root))
    roots += added
    out = []
    for r in roots:
        if r not in out:
            out.append(r)
    _ROOTS_CACHE[key] = out
    return out

CURRENT_PATH = [""]


def _is_ident(s):
    return bool(s) and s.isidentifier() and s not in KEYWORD_SET


def module_info(path):
    """Return (qualified module name, package name) for a file path."""
    ap = os.path.abspath(path)
    root = PROJECT_ROOT[0]
    stem = os.path.splitext(os.path.basename(ap))[0]
    rel = None
    if root:
        try:
            rel = os.path.relpath(ap, root)
        except ValueError:
            rel = None
    if rel is None or rel == os.pardir or rel.startswith(os.pardir + os.sep):
        if stem == "__init__":
            return os.path.basename(os.path.dirname(ap)), os.path.basename(os.path.dirname(ap))
        return stem, ""
    parts = rel.replace(os.sep, "/").split("/")
    parts[-1] = os.path.splitext(parts[-1])[0]
    if parts[-1] == "__init__":
        parts = parts[:-1]
        name = ".".join(parts)
        return (name or os.path.basename(root.rstrip(os.sep)) or stem), name
    return ".".join(parts), ".".join(parts[:-1])


def _find_project(full):
    """Locate module `full` in the import search roots: (kind, path) or None."""
    if not full:
        return None
    parts = full.split(".")
    if not all(_is_ident(p) for p in parts):
        return None
    ns = None
    for root in search_roots():
        p = os.path.join(root, *parts)
        init = os.path.join(p, "__init__.py")
        if os.path.isfile(init):
            return ("file", init)
        if os.path.isfile(p + ".py"):
            return ("file", p + ".py")
        if ns is None and os.path.isdir(p):
            ns = ("ns", p)
    return ns


def load_local_module(path):
    path = os.path.abspath(path)
    if path in _MODULE_CACHE:
        return _MODULE_CACHE[path]
    modname, package = module_info(path)
    scope = Scope("module", None, package)
    mod = AstModule(modname, scope)
    _MODULE_CACHE[path] = mod
    try:
        with open(path, "rb") as f:
            src = f.read().decode("utf-8", errors="replace")
        if src.startswith("\ufeff"):
            src = src[1:]
        lines = [ln[:-1] if ln.endswith("\r") else ln for ln in src.split("\n")]
        tree = tolerant_parse(lines)
        set_module_meta(scope, tree, lines, modname, path)
        collect(scope, tree.body, None)
    except Exception:
        pass
    if not path.endswith(".pyi"):
        try:
            attach_stub(mod, path, modname, package)
        except Exception:
            pass
    return mod


def find_stub(path, modname):
    base = os.path.splitext(path)[0]
    adj = base + ".pyi"
    if os.path.isfile(adj):
        return adj
    root = PROJECT_ROOT[0]
    if root and modname:
        parts = modname.split(".")
        if all(_is_ident(p) for p in parts):
            p = os.path.join(root, "stubs", *parts)
            if os.path.isfile(p + ".pyi"):
                return p + ".pyi"
            if os.path.isfile(os.path.join(p, "__init__.pyi")):
                return os.path.join(p, "__init__.pyi")
    return None


def load_stub_module(path, modname, package):
    path = os.path.abspath(path)
    key = ("stub", path)
    if key in _MODULE_CACHE:
        return _MODULE_CACHE[key]
    scope = Scope("module", None, package)
    scope.is_stub = True
    mod = AstModule(modname, scope)
    _MODULE_CACHE[key] = mod
    try:
        with open(path, "rb") as f:
            src = f.read().decode("utf-8", errors="replace")
        if src.startswith("\ufeff"):
            src = src[1:]
        lines = [ln[:-1] if ln.endswith("\r") else ln for ln in src.split("\n")]
        tree = tolerant_parse(lines)
        set_module_meta(scope, tree, lines, modname, path)
        collect(scope, tree.body, None)
    except Exception:
        pass
    return mod


def attach_stub(mod, path, modname, package):
    sp = find_stub(path, modname)
    if sp is None:
        return
    smod = load_stub_module(sp, modname, package)
    scope = mod.scope
    for n, sb in list(smod.scope.names.items()):
        b = scope.names.get(n)
        if b is None:
            scope.names[n] = sb
        elif isinstance(b, Binding) and b is not sb:
            b.stub = sb


def load_namespace(path, full):
    path = os.path.abspath(path)
    key = ("ns", path)
    if key in _MODULE_CACHE:
        return _MODULE_CACHE[key]
    scope = Scope("module", None, full)
    scope.modname = full
    scope.lines = []
    scope.source = ""
    root = PROJECT_ROOT[0]
    scope.relpath = os.path.relpath(path, root).replace(os.sep, "/") if root else ""
    mod = AstModule(full, scope)
    _MODULE_CACHE[key] = mod
    return mod


def is_stdlib(full):
    top = full.split(".")[0]
    return top in sys.stdlib_module_names or top in sys.builtin_module_names


def resolve_absolute(full, local_only=False):
    key = ("abs", full, local_only)
    if key in _MODULE_CACHE:
        return _MODULE_CACHE[key]
    _MODULE_CACHE[key] = None
    result = None
    found = _find_project(full)
    if found is not None:
        kind, p = found
        result = load_local_module(p) if kind == "file" else load_namespace(p, full)
    elif not local_only and full and is_stdlib(full):
        try:
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                result = RtVal(importlib.import_module(full))
        except BaseException:
            result = None
    _MODULE_CACHE[key] = result
    return result


def absolute_name(name, level, package):
    """Compute the absolute module name for a (possibly relative) import."""
    if not level:
        return name
    pkg_parts = package.split(".") if package else []
    drop = level - 1
    if drop > len(pkg_parts):
        return None
    base = pkg_parts[:len(pkg_parts) - drop]
    full = ".".join(base + (name.split(".") if name else []))
    return full or None


def resolve_module(name, level, package):
    full = absolute_name(name, level, package or "")
    if not full:
        return None
    return resolve_absolute(full, local_only=bool(level))


def module_all(mod):
    """Return the list of names in __all__ of a module value, or None."""
    if isinstance(mod, AstModule):
        b = mod.scope.names.get("__all__")
        if not isinstance(b, Binding) or b.kind != "assign":
            return None
        e = b.value_expr
        if isinstance(e, (ast.List, ast.Tuple)):
            out = []
            for el in e.elts:
                if isinstance(el, ast.Constant) and isinstance(el.value, str):
                    out.append(el.value)
            return out
        return None
    if isinstance(mod, RtVal):
        names = getattr(mod.obj, "__all__", None)
        if isinstance(names, (list, tuple)):
            return [n for n in names if isinstance(n, str)]
    return None


def submodule_names(mod):
    """Names of submodules of a package value."""
    out = []
    if isinstance(mod, AstModule):
        root = PROJECT_ROOT[0]
        if not root or not mod.scope.modname:
            return out
        if mod.scope.ctx_dir != mod.scope.modname:
            return out  # plain module, not a package
        d = os.path.join(root, *mod.scope.modname.split("."))
        out = list_dir_modules(d)
    elif isinstance(mod, RtVal) and hasattr(mod.obj, "__path__"):
        try:
            import pkgutil
            out = [m.name for m in pkgutil.iter_modules(list(mod.obj.__path__))]
        except Exception:
            out = []
    return out


def list_dir_modules(d):
    out = []
    try:
        entries = os.listdir(d)
    except OSError:
        return out
    for e in entries:
        p = os.path.join(d, e)
        if e.endswith(".py") and os.path.isfile(p):
            stem = e[:-3]
            if _is_ident(stem) and stem != "__init__":
                out.append(stem)
        elif _is_ident(e) and os.path.isdir(p):
            if os.path.isfile(os.path.join(p, "__init__.py")):
                out.append(e)
            else:
                try:
                    sub = os.listdir(p)
                except OSError:
                    sub = []
                if any(s.endswith(".py") for s in sub):
                    out.append(e)
    return out


def exported_names(mod):
    """Public names exported by a module (for star imports / from-import completion)."""
    names = module_all(mod)
    if names is not None:
        return names
    if isinstance(mod, AstModule):
        return [n for n in mod.scope.names if not n.startswith("_")]
    if isinstance(mod, RtVal):
        try:
            return [n for n in dir(mod.obj) if isinstance(n, str) and not n.startswith("_")]
        except Exception:
            return []
    return []


# --------------------------------------------------------------------------- inference


def set_module_meta(scope, tree, lines, modname, path):
    scope.tree = tree
    scope.lines = lines
    scope.source = "\n".join(lines)
    scope.modname = modname
    root = PROJECT_ROOT[0]
    ap = os.path.abspath(path)
    if root:
        try:
            rel = os.path.relpath(ap, root)
        except ValueError:
            rel = ap
    else:
        rel = os.path.basename(ap)
    scope.relpath = rel.replace(os.sep, "/")



LITERAL_TYPES = {
    ast.List: list, ast.ListComp: list, ast.Dict: dict, ast.DictComp: dict,
    ast.Set: set, ast.SetComp: set, ast.Tuple: tuple, ast.JoinedStr: str,
    ast.GeneratorExp: type(x for x in ()),
}

_ARITH_TYPES = (str, list, tuple, bytes, int, float, complex)


def infer(node, scope):
    vals = infer_all(node, scope, None)
    return vals[0] if vals else None


def infer_all(node, scope, line):
    try:
        return dedupe(_infer_all(node, scope, line))
    except RecursionError:
        return []


def _infer_all(node, scope, line):
    if isinstance(node, ast.Constant):
        return [Instance(RtVal(type(node.value)))]
    for t, py in LITERAL_TYPES.items():
        if isinstance(node, t):
            return [Instance(RtVal(py))]
    if isinstance(node, ast.Name):
        return lookup_values(scope, node.id, line)
    if isinstance(node, ast.Attribute):
        out = []
        for v in infer_all(node.value, scope, line):
            out += attr_values(v, node.attr)
        return out
    if isinstance(node, ast.Call):
        out = []
        for f in infer_all(node.func, scope, line):
            out += call_values(f)
        return out
    if isinstance(node, ast.BinOp):
        out = []
        lefts = infer_all(node.left, scope, line)
        rights = infer_all(node.right, scope, line)
        for left in lefts:
            for right in rights:
                if isinstance(left, Instance) and isinstance(right, Instance) and \
                        isinstance(left.cls, RtVal) and isinstance(right.cls, RtVal):
                    lo, ro = left.cls.obj, right.cls.obj
                    if lo is ro and lo in _ARITH_TYPES:
                        if lo is int and isinstance(node.op, ast.Div):
                            out.append(Instance(RtVal(float)))
                        else:
                            out.append(left)
                    elif {lo, ro} == {int, float}:
                        out.append(Instance(RtVal(float)))
        return out
    if isinstance(node, ast.IfExp):
        return infer_all(node.body, scope, line) + infer_all(node.orelse, scope, line)
    if isinstance(node, ast.BoolOp):
        out = []
        for v in node.values:
            out += infer_all(v, scope, line)
        return out
    if isinstance(node, ast.Compare):
        return [Instance(RtVal(bool))]
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.Not):
            return [Instance(RtVal(bool))]
        return infer_all(node.operand, scope, line)
    if isinstance(node, ast.NamedExpr):
        return infer_all(node.value, scope, line)
    if isinstance(node, ast.Lambda):
        return []
    return []


def attr_values(v, name):
    b = get_attr(v, name)
    if b is None:
        return []
    vals = b.values()
    if isinstance(v, Instance):
        out = []
        for f in vals:
            if isinstance(f, AstFunc) and _has_decorator(f.node, "property"):
                out += func_returns(f)
            else:
                out.append(f)
        return out
    return vals


def _has_decorator(node, name):
    for d in getattr(node, "decorator_list", []):
        if isinstance(d, ast.Call):
            d = d.func
        if isinstance(d, ast.Name) and d.id == name:
            return True
        if isinstance(d, ast.Attribute) and d.attr == name:
            return True
    return False


def call_values(f):
    if is_class_val(f):
        if isinstance(f, RtVal) and f.obj is type:
            return []
        return [Instance(f)]
    if isinstance(f, AstFunc):
        return func_returns(f)
    return []


_FUNC_SCOPES = {}


def func_scope_for(f):
    key = (id(f.node), id(f.scope))
    hit = _FUNC_SCOPES.get(key)
    if hit is None or hit[0] is not f.node or hit[1] is not f.scope:
        hit = (f.node, f.scope, function_scope(f.node, f.scope))
        _FUNC_SCOPES[key] = hit
    return hit[2]


def _own_nodes(node):
    """Walk a function body without entering nested functions/classes/lambdas."""
    stack = list(node.body)
    while stack:
        n = stack.pop()
        yield n
        for c in ast.iter_child_nodes(n):
            if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            stack.append(c)


_RETURNS = {}


def func_returns(f):
    key = id(f.node)
    if key in _RETURNS:
        return _RETURNS[key][1]
    if key in _IN_PROGRESS:
        return []
    _IN_PROGRESS.add(key)
    out = []
    try:
        fmod = module_of(f.scope)
        if fmod is not None and fmod.is_stub:
            out = instances_from_annotation(f.node.returns, f.scope, None) \
                if f.node.returns is not None else []
            _IN_PROGRESS.discard(key)
            _RETURNS[key] = (f.node, out)
            return out
        fscope = func_scope_for(f)
        rets = []
        is_gen = False
        for n in _own_nodes(f.node):
            if isinstance(n, ast.Return):
                rets.append(n)
            elif isinstance(n, (ast.Yield, ast.YieldFrom)):
                is_gen = True
        if is_gen:
            out = [Instance(RtVal(type(x for x in ())))]
        elif not rets:
            out = [Instance(RtVal(type(None)))]
        else:
            for r in rets:
                if r.value is None:
                    out.append(Instance(RtVal(type(None))))
                else:
                    out += infer_all(r.value, fscope, r.lineno)
        out = dedupe(out)
    except RecursionError:
        out = []
    finally:
        _IN_PROGRESS.discard(key)
    _RETURNS[key] = (f.node, out)
    return out


# ------------------------------------------------------------- flow-sensitive lookup


class Narrow:
    def __init__(self, inner, kind, expr, positive, scope, line):
        self.inner = inner
        self.kind = kind  # "isinstance" or "none"
        self.expr = expr
        self.positive = positive
        self.scope = scope
        self.line = line


def _narrow_info(test, name):
    """Return list of (kind, expr, positive) describing narrowings of name."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return [(k, e, not p) for k, e, p in _narrow_info(test.operand, name)][:1] \
            if len(_narrow_info(test.operand, name)) == 1 else []
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
        out = []
        for v in test.values:
            out += _narrow_info(v, name)
        return out
    if isinstance(test, ast.Call) and isinstance(test.func, ast.Name) and \
            test.func.id == "isinstance" and len(test.args) == 2 and \
            isinstance(test.args[0], ast.Name) and test.args[0].id == name:
        return [("isinstance", test.args[1], True)]
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and \
            isinstance(test.left, ast.Name) and test.left.id == name and \
            isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value is None:
        op = test.ops[0]
        if isinstance(op, (ast.Is, ast.Eq)):
            return [("none", None, True)]
        if isinstance(op, (ast.IsNot, ast.NotEq)):
            return [("none", None, False)]
    return []


def _apply_narrow(state, test, name, positive, scope, line):
    infos = _narrow_info(test, name)
    if not positive:
        # negation of a conjunction only narrows when it has a single condition
        if len(infos) != 1:
            return state
        infos = [(k, e, not p) for k, e, p in infos]
    for k, e, p in infos:
        state = [Narrow(state, k, e, p, scope, line)]
    return state


def _merge(*states):
    out, seen = [], set()
    for st in states:
        for s in st:
            if id(s) not in seen:
                seen.add(id(s))
                out.append(s)
    return out


def _binds(s, name, scope):
    if isinstance(s, (ast.AugAssign,)):
        return False
    for b in stmt_bindings(scope, s):
        if b.name == name:
            return True
    return False


def _in_body(body, L):
    if not body:
        return False
    end = getattr(body[-1], "end_lineno", body[-1].lineno) or body[-1].lineno
    return body[0].lineno <= L <= end


def _walk(stmts, name, state, L, scope):
    """Return (state, done) after executing stmts up to line L."""
    for s in stmts:
        if L is not None and s.lineno > L:
            return state, True
        end = getattr(s, "end_lineno", s.lineno) or s.lineno
        if L is not None and s.lineno <= L <= end:
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                return state, True
            return _enter(s, name, state, L, scope), True
        state = _apply(s, name, state, scope)
    return state, False


def _enter(s, name, state, L, scope):
    if isinstance(s, ast.If):
        if _in_body(s.body, L):
            st = _apply_narrow(state, s.test, name, True, scope, s.lineno)
            return _walk(s.body, name, st, L, scope)[0]
        if _in_body(s.orelse, L):
            st = _apply_narrow(state, s.test, name, False, scope, s.lineno)
            return _walk(s.orelse, name, st, L, scope)[0]
        return state
    if isinstance(s, ast.While):
        if _in_body(s.body, L):
            st = _apply_narrow(state, s.test, name, True, scope, s.lineno)
            st = _merge(st, _walk(s.body, name, st, None, scope)[0])
            return _walk(s.body, name, st, L, scope)[0]
        if _in_body(s.orelse, L):
            st = _merge(state, _walk(s.body, name, state, None, scope)[0])
            return _walk(s.orelse, name, st, L, scope)[0]
        return state
    if isinstance(s, (ast.For, ast.AsyncFor)):
        if _in_body(s.body, L):
            st = [s] if _binds(s, name, scope) else state
            st = _merge(st, _walk(s.body, name, st, None, scope)[0])
            if _binds(s, name, scope):
                st = [s]
            return _walk(s.body, name, st, L, scope)[0]
        if _in_body(s.orelse, L):
            st = _apply(s, name, state, scope)
            return st
        return state
    if isinstance(s, (ast.With, ast.AsyncWith)):
        if _in_body(s.body, L):
            st = [s] if _binds(s, name, scope) else state
            return _walk(s.body, name, st, L, scope)[0]
        return state
    if isinstance(s, (ast.Try, getattr(ast, "TryStar", ast.Try))):
        if _in_body(s.body, L):
            return _walk(s.body, name, state, L, scope)[0]
        after_body = _walk(s.body, name, state, None, scope)[0]
        for h in s.handlers:
            if _in_body([h], L):
                st = _merge(state, after_body)
                if h.name == name:
                    st = [h]
                return _walk(h.body, name, st, L, scope)[0]
        if _in_body(s.orelse, L):
            return _walk(s.orelse, name, after_body, L, scope)[0]
        if _in_body(s.finalbody, L):
            st = _apply(ast.Try(body=s.body, handlers=s.handlers, orelse=s.orelse,
                                finalbody=[]), name, state, scope)
            return _walk(s.finalbody, name, st, L, scope)[0]
        return state
    if isinstance(s, ast.Match):
        for c in s.cases:
            if _in_body(c.body, L):
                return _walk(c.body, name, state, L, scope)[0]
        return state
    return state


def _apply(s, name, state, scope):
    if isinstance(s, ast.If):
        a = _walk(s.body, name, _apply_narrow(state, s.test, name, True, scope, s.lineno),
                  None, scope)[0]
        b = _walk(s.orelse, name, _apply_narrow(state, s.test, name, False, scope, s.lineno),
                  None, scope)[0]
        return _merge(a, b)
    if isinstance(s, ast.While):
        body = _walk(s.body, name, state, None, scope)[0]
        st = _merge(state, body)
        return _walk(s.orelse, name, st, None, scope)[0]
    if isinstance(s, (ast.For, ast.AsyncFor)):
        st = [s] if _binds(s, name, scope) else state
        body = _walk(s.body, name, st, None, scope)[0]
        st = _merge(state, body) if not _binds(s, name, scope) else _merge(state, [s], body)
        return _walk(s.orelse, name, st, None, scope)[0]
    if isinstance(s, (ast.With, ast.AsyncWith)):
        st = [s] if _binds(s, name, scope) else state
        return _walk(s.body, name, st, None, scope)[0]
    if isinstance(s, (ast.Try, getattr(ast, "TryStar", ast.Try))):
        body = _walk(s.body, name, state, None, scope)[0]
        results = [_walk(s.orelse, name, body, None, scope)[0]]
        for h in s.handlers:
            st = _merge(state, body)
            if h.name == name:
                st = [h]
            results.append(_walk(h.body, name, st, None, scope)[0])
        st = _merge(*results)
        return _walk(s.finalbody, name, st, None, scope)[0]
    if isinstance(s, ast.Match):
        results = [state]
        for c in s.cases:
            results.append(_walk(c.body, name, state, None, scope)[0])
        return _merge(*results)
    if _binds(s, name, scope):
        return [s]
    return state


def scope_sources(s, name, L):
    if isinstance(s.node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        body = s.node.body
    elif s.tree is not None:
        body = s.tree.body
    else:
        b = s.names.get(name)
        return [b] if b is not None else []
    init = [s.params[name]] if name in s.params else []
    state, _ = _walk(body, name, init, L, s)
    if not state:
        b = s.names.get(name)
        if b is not None and (not isinstance(b, Binding) or b.scope is not s):
            state = [b]
    return state


def lookup_sources(scope, name, line):
    s = scope
    first = True
    L = line
    while s is not None:
        if first or s.kind != "class":
            srcs = scope_sources(s, name, L)
            if srcs:
                return s, srcs
        first = False
        s = s.parent
        L = None
    b = BUILTINS.names.get(name)
    if b is None and name in NAMESPACES:
        b = NsBinding(name, NAMESPACES[name])
    return None, ([b] if b is not None else [])


def source_bindings(src, name, scope):
    if isinstance(src, (Binding, RtBinding, ValBinding, NsBinding, NsAttrBinding)):
        return [src]
    if isinstance(src, Narrow):
        out = []
        for i in src.inner:
            out += source_bindings(i, name, scope)
        return out
    res = [b for b in stmt_bindings(scope, src) if b.name == name]
    return res[-1:]


def _class_matches(v, classes):
    if not isinstance(v, Instance):
        return False
    for c in classes:
        if _is_subclass(v.cls, c):
            return True
    return False


def _is_subclass(a, b, depth=0):
    if depth > 20:
        return False
    if val_key(a) == val_key(b):
        return True
    if isinstance(a, RtVal) and isinstance(b, RtVal):
        try:
            return issubclass(a.obj, b.obj)
        except Exception:
            return False
    if isinstance(a, AstClass):
        if isinstance(b, RtVal) and b.obj is object:
            return True
        for base in a.node.bases:
            for bv in infer_all(base, a.scope, None):
                if is_class_val(bv) and _is_subclass(bv, b, depth + 1):
                    return True
    return False


def sources_values(srcs, name, scope):
    out = []
    for src in srcs:
        if isinstance(src, Narrow):
            inner = sources_values(src.inner, name, scope)
            if src.kind == "isinstance":
                e = src.expr
                elts = e.elts if isinstance(e, ast.Tuple) else [e]
                classes = []
                for el in elts:
                    classes += [c for c in infer_all(el, src.scope, src.line) if is_class_val(c)]
                if not classes:
                    out += inner
                elif src.positive:
                    kept = [v for v in inner if _class_matches(v, classes)]
                    out += kept if kept else [Instance(c) for c in classes]
                else:
                    out += [v for v in inner if not _class_matches(v, classes)]
            else:
                none_cls = [RtVal(type(None))]
                if src.positive:
                    out.append(Instance(none_cls[0]))
                else:
                    out += [v for v in inner if not _class_matches(v, none_cls)]
            continue
        for b in source_bindings(src, name, scope):
            out += b.values()
    return dedupe(out)


def lookup_values(scope, name, line):
    s, srcs = lookup_sources(scope, name, line)
    return sources_values(srcs, name, s)


_CLASS_SCOPES = {}


def _class_scope_for(c):
    key = id(c.node)
    if key not in _CLASS_SCOPES:
        _CLASS_SCOPES[key] = (c.node, class_scope(c.node, c.scope))
    return _CLASS_SCOPES[key][1]


def _self_attrs(c, cscope):
    out = {}
    methods = [s for s in c.node.body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
    methods.sort(key=lambda m: 0 if m.name == "__init__" else 1)
    for stmt in methods:
        if _has_decorator(stmt, "staticmethod") or _has_decorator(stmt, "classmethod"):
            continue
        args = stmt.args.posonlyargs + stmt.args.args
        if not args:
            continue
        selfname = args[0].arg
        fscope = None
        for n in _own_nodes(stmt):
            targets = []
            value = None
            if isinstance(n, ast.Assign):
                targets, value = n.targets, n.value
            elif isinstance(n, ast.AnnAssign):
                targets, value = [n.target], n.value
            elif isinstance(n, ast.AugAssign):
                targets = [n.target]
            for t in targets:
                if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                        and t.value.id == selfname and t.attr not in out:
                    if fscope is None:
                        fscope = func_scope_for(make_func(stmt, cscope))
                    b = Binding(t.attr, "assign", n, fscope, value_expr=value)
                    b.target = t
                    out[t.attr] = b
    return out


def class_attrs(c, instance, seen=None):
    if seen is None:
        seen = set()
    result = {}
    if id(c.node) in seen:
        return result
    seen.add(id(c.node))
    cscope = _class_scope_for(c)
    for n, b in cscope.names.items():
        result.setdefault(n, b)
    if instance:
        for n, b in _self_attrs(c, cscope).items():
            result.setdefault(n, b)
    for base in c.node.bases:
        try:
            bv = infer(base, c.scope)
        except Exception:
            bv = None
        if isinstance(bv, AstClass):
            for n, b in class_attrs(bv, instance, seen).items():
                result.setdefault(n, b)
        elif isinstance(bv, RtVal) and inspect.isclass(bv.obj):
            for n in dir(bv.obj):
                result.setdefault(n, RtBinding(n, bv.obj))
    return result


def list_attrs(v):
    """Return dict name -> binding for all attributes of value v."""
    if isinstance(v, NsVal):
        attrs = v.entry.get("attributes")
        if not isinstance(attrs, list):
            return {}
        return {a: NsAttrBinding(a, v) for a in attrs if isinstance(a, str)}
    if isinstance(v, AstModule):
        return dict(v.scope.names)
    if isinstance(v, AstClass):
        r = class_attrs(v, False)
        for n in dir(type):
            if n in dir(object):
                r.setdefault(n, RtBinding(n, object))
        return r
    if isinstance(v, Instance):
        if isinstance(v.cls, AstClass):
            r = class_attrs(v.cls, True)
            for n in dir(object):
                r.setdefault(n, RtBinding(n, object))
            return r
        obj = v.cls.obj
        return {n: RtBinding(n, obj) for n in dir(obj)}
    if isinstance(v, AstFunc):
        def _f():
            pass
        return {n: RtBinding(n, _f) for n in dir(_f)}
    if isinstance(v, RtVal):
        try:
            names = dir(v.obj)
        except Exception:
            names = []
        return {n: RtBinding(n, v.obj) for n in names if isinstance(n, str)}
    return {}


def get_attr(v, name):
    if isinstance(v, RtVal) and inspect.ismodule(v.obj):
        if hasattr(v.obj, name):
            return RtBinding(name, v.obj)
        sub = resolve_absolute(v.obj.__name__ + "." + name)
        return ValBinding(name, sub) if sub is not None else None
    b = list_attrs(v).get(name)
    if b is None and isinstance(v, AstModule) and v.scope.modname:
        sub = resolve_absolute(v.scope.modname + "." + name, local_only=True)
        if sub is not None:
            return ValBinding(name, sub)
    return b


def is_module_val(v):
    return isinstance(v, AstModule) or (isinstance(v, RtVal) and inspect.ismodule(v.obj))


# --------------------------------------------------------------------------- parsing


def _indent(s):
    return len(s) - len(s.lstrip(" \t"))


def tolerant_parse(lines):
    lines = list(lines)
    for _ in range(len(lines) + 20):
        src = "\n".join(lines)
        try:
            return ast.parse(src)
        except SyntaxError as e:
            ln = e.lineno
            if ln is None or ln > len(lines) or ln < 1:
                ln = None
                for i in range(len(lines) - 1, -1, -1):
                    if lines[i].strip():
                        ln = i + 1
                        break
                if ln is None:
                    break
            if not lines[ln - 1].strip():
                # Error on blank line: blank last non-blank line before it.
                found = False
                for i in range(ln - 2, -1, -1):
                    if lines[i].strip():
                        lines[i] = ""
                        found = True
                        break
                if not found:
                    break
            else:
                lines[ln - 1] = ""
        except Exception:
            break
    return ast.Module(body=[], type_ignores=[])


def parse_with_sentinel(prev_lines, cursor_indent):
    """Parse lines before the cursor, plus a sentinel 'pass' at the cursor indent."""
    lines = list(prev_lines)
    sent_idx = len(lines)
    lines.append(" " * cursor_indent + "pass")
    for _ in range(len(lines) + 20):
        try:
            return ast.parse("\n".join(lines))
        except SyntaxError as e:
            ln = e.lineno
            if ln == sent_idx + 1:
                if isinstance(e, IndentationError) and "expected" not in (e.msg or ""):
                    # Wrong indentation of the sentinel: align it with the last code line.
                    ind = 0
                    for i in range(sent_idx - 1, -1, -1):
                        if lines[i].strip():
                            ind = _indent(lines[i])
                            if lines[i].rstrip().endswith(":"):
                                ind += 4
                            break
                    newl = " " * ind + "pass"
                    if newl != lines[sent_idx]:
                        lines[sent_idx] = newl
                        continue
                ln = None
            if ln is None or ln < 1 or ln > sent_idx:
                ln = None
                for i in range(sent_idx - 1, -1, -1):
                    if lines[i].strip():
                        ln = i + 1
                        break
                if ln is None:
                    break
            if not lines[ln - 1].strip():
                found = False
                for i in range(ln - 2, -1, -1):
                    if lines[i].strip():
                        lines[i] = ""
                        found = True
                        break
                if not found:
                    break
            else:
                lines[ln - 1] = ""
        except Exception:
            break
    return ast.Module(body=[], type_ignores=[])


def _contains(node, L, cursor_indent, lines):
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return False
    if node.lineno >= L or cursor_indent <= node.col_offset:
        return False
    end = getattr(node, "end_lineno", node.lineno) or node.lineno
    for ln in range(end + 1, L):
        s = lines[ln - 1]
        st = s.strip()
        if not st or st.startswith("#"):
            continue
        if _indent(s) <= node.col_offset:
            return False
    return True


def build_cursor_scope(lines, L, cursor_indent, ctx_dir):
    tree = parse_with_sentinel(lines[:L - 1], cursor_indent)
    module = Scope("module", None, ctx_dir)
    modname = module_info(CURRENT_PATH[0])[0]
    set_module_meta(module, tree, list(lines), modname, CURRENT_PATH[0])
    collect(module, tree.body, L - 1)
    cur = module
    body = tree.body
    while True:
        cand = None
        for s in iter_stmts(body):
            if _contains(s, L, cursor_indent, lines):
                if cand is None or s.lineno > cand.lineno:
                    cand = s
        if cand is None:
            break
        if isinstance(cand, ast.ClassDef):
            cur = class_scope(cand, cur, L - 1)
        else:
            cur = function_scope(cand, cur, L - 1)
        body = cand.body
    return cur


# --------------------------------------------------------------------------- completion

ALLOWED_RECEIVERS = (ast.Name, ast.Attribute, ast.Call, ast.Subscript, ast.Constant,
                     ast.List, ast.Dict, ast.Set, ast.JoinedStr, ast.ListComp,
                     ast.DictComp, ast.SetComp, ast.GeneratorExp, ast.Tuple)


def _is_ident_char(c):
    return c == "_" or c.isalnum()


def parse_receiver(text):
    text = text.rstrip()
    for i in range(len(text)):
        if i > 0 and _is_ident_char(text[i - 1]) and _is_ident_char(text[i]):
            continue
        s = text[i:].strip()
        if not s:
            continue
        try:
            node = ast.parse(s, mode="eval").body
        except Exception:
            continue
        if not isinstance(node, ALLOWED_RECEIVERS):
            continue
        if isinstance(node, ast.Tuple) and not s.startswith("("):
            continue
        return node
    return None


def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    if get_setting("case_insensitive"):
        n = name.lower()
        p = prefix.lower()
    else:
        n, p = name, prefix
    if not fuzzy:
        return n.startswith(p)
    it = iter(n)
    return all(ch in it for ch in p)


def group_of(name):
    if name.startswith("__") and name.endswith("__"):
        return 2
    if name.startswith("_"):
        return 1
    return 0


_IMPORT_RE = _re.compile(r"^\s*import\s+(.*)$")
_FROM_MOD_RE = _re.compile(r"^\s*from\s+([\w.]*)$")
_FROM_KW_RE = _re.compile(r"^\s*from\s+[\w.]+\s+(\w*)$")
_FROM_IMPORT_RE = _re.compile(r"^\s*from\s+([\w.]+)\s+import\s+(.*)$")


def top_level_modules():
    names = set()
    for r in search_roots():
        names |= set(list_dir_modules(r))
    for n in sys.stdlib_module_names:
        if _is_ident(n):
            names.add(n)
    return names


def _module_entries(dotted, package):
    """Complete a dotted module path: return (prefix, [(name, binding)]) or None."""
    level = len(dotted) - len(dotted.lstrip("."))
    rest = dotted[level:]
    parts = rest.split(".")
    prefix = parts[-1]
    parent = ".".join(parts[:-1])
    if not level and not parent:
        names = top_level_modules()
    elif level and not parent:
        pkg_parts = package.split(".") if package else []
        drop = level - 1
        names = set()
        if drop <= len(pkg_parts) and PROJECT_ROOT[0]:
            base = pkg_parts[:len(pkg_parts) - drop]
            names = set(list_dir_modules(os.path.join(PROJECT_ROOT[0], *base)))
    else:
        mod = resolve_module(parent, level, package)
        names = set(submodule_names(mod)) if mod is not None else set()
    return prefix, [(n, ModBinding(n)) for n in names]


class ModBinding:
    kind = "mod"

    def __init__(self, name):
        self.name = name

    def describe(self):
        return "module", "module %s" % self.name


def import_completions(before, package, fuzzy):
    """Completions for import statements, or None if not in an import context."""
    m = _IMPORT_RE.match(before)
    if m:
        item = m.group(1).split(",")[-1].strip()
        if " " in item or not _re.fullmatch(r"[\w.]*", item) or item.startswith("."):
            return []
        prefix, entries = _module_entries(item, package)
        return _format_import(entries, prefix, fuzzy, [])
    m = _FROM_MOD_RE.match(before)
    if m:
        prefix, entries = _module_entries(m.group(1), package)
        return _format_import(entries, prefix, fuzzy, [])
    m = _FROM_KW_RE.match(before)
    if m:
        prefix = m.group(1)
        kws = ["import"] if matches("import", prefix, fuzzy) else []
        return _format_import([], prefix, fuzzy, kws)
    m = _FROM_IMPORT_RE.match(before)
    if m:
        dotted = m.group(1)
        rest = m.group(2).lstrip("(")
        item = rest.split(",")[-1].strip()
        if not _re.fullmatch(r"\w*", item):
            return []
        level = len(dotted) - len(dotted.lstrip("."))
        mod = resolve_module(dotted[level:], level, package)
        if mod is None:
            return []
        entries = {}
        for n in exported_names(mod):
            b = get_attr(mod, n)
            if b is not None:
                entries[n] = b
        for n in submodule_names(mod):
            entries.setdefault(n, ModBinding(n))
        return _format_import(list(entries.items()), item, fuzzy, [])
    return None


def _format_import(entries, prefix, fuzzy, keywords):
    results = [(n, b) for n, b in entries if matches(n, prefix, fuzzy)]
    results.sort(key=lambda nb: (group_of(nb[0]), nb[0].lower(), nb[0]))
    out = []
    plen = len(prefix)
    for n, b in results:
        try:
            typ, desc = b.describe()
        except Exception:
            typ, desc = "statement", "statement"
        out.append({"name": n, "complete": n[plen:], "type": typ, "description": desc})
    for k in keywords:
        out.append({"name": k, "complete": k[plen:], "type": "keyword", "description": k})
    return out


def complete(path, line, col, fuzzy):
    if not os.path.exists(path):
        raise SithError("file not found: %s" % path)
    if not os.path.isfile(path):
        raise SithError("not a regular file: %s" % path)
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        raise SithError("cannot read file: %s" % e)
    try:
        source = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SithError("file is not valid UTF-8: %s" % path)
    if source.startswith("\ufeff"):
        source = source[1:]
    lines = [ln[:-1] if ln.endswith("\r") else ln for ln in source.split("\n")]
    if line < 1 or line > len(lines):
        raise SithError("line out of range: %d" % line)
    text = lines[line - 1]
    if col < 0 or col > len(text):
        raise SithError("column out of range: %d" % col)

    before = text[:col]
    i = col
    while i > 0 and _is_ident_char(before[i - 1]):
        i -= 1
    prefix = before[i:]
    head = before[:i]
    cursor_indent = _indent(before) if before.strip() else len(before.expandtabs(4))
    CURRENT_PATH[0] = path
    if PROJECT_ROOT[0] is None:
        PROJECT_ROOT[0] = os.path.dirname(os.path.abspath(path))
    ctx_dir = module_info(path)[1]

    imp = import_completions(before, ctx_dir, fuzzy)
    if imp is not None:
        return imp

    scope = build_cursor_scope(lines, line, cursor_indent, ctx_dir)

    results = []
    stripped = head.rstrip()
    if stripped.endswith(".") and not stripped.endswith(".."):
        recv = parse_receiver(stripped[:-1])
        if recv is None:
            return []
        try:
            vals = infer_all(recv, scope, line)
        except Exception:
            vals = []
        if not vals:
            return []
        attrs = {}
        for v in vals:
            module_like = is_module_val(v)
            for n, b in list_attrs(v).items():
                if module_like and n.startswith("_"):
                    continue
                attrs.setdefault(n, b)
        for n, b in attrs.items():
            if matches(n, prefix, fuzzy):
                results.append((n, b))
        keywords = []
    else:
        if prefix and prefix[0].isdigit():
            return []
        seen = {}
        s = scope
        first = True
        while s is not None:
            if first or s.kind != "class":
                for n, b in s.names.items():
                    if n not in seen:
                        seen[n] = b
            first = False
            s = s.parent
        for n, b in BUILTINS.names.items():
            if n not in seen:
                seen[n] = b
        for n, e in NAMESPACES.items():
            if n not in seen and _is_ident(n):
                seen[n] = NsBinding(n, e)
        for n, b in seen.items():
            if n in KEYWORD_SET:
                continue
            if matches(n, prefix, fuzzy):
                results.append((n, b))
        keywords = [k for k in KEYWORDS if matches(k, prefix, fuzzy)]

    results.sort(key=lambda nb: (group_of(nb[0]), nb[0].lower(), nb[0]))
    keywords.sort(key=lambda k: (k.lower(), k))
    out = []
    plen = len(prefix)
    for n, b in results:
        try:
            typ, desc = b.describe()
        except Exception:
            typ, desc = "statement", "statement"
        comp = n[plen:]
        if get_setting("add_bracket") and typ in ("function", "class"):
            comp += "("
        out.append({"name": n, "complete": comp, "type": typ, "description": desc})
    for k in keywords:
        out.append({"name": k, "complete": k[plen:], "type": "keyword", "description": k})
    return out


# --------------------------------------------------------------------------- definitions



def read_source(path):
    if not os.path.exists(path):
        raise SithError("file not found: %s" % path)
    if not os.path.isfile(path):
        raise SithError("not a regular file: %s" % path)
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        raise SithError("cannot read file: %s" % e)
    try:
        source = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SithError("file is not valid UTF-8: %s" % path)
    if source.startswith("﻿"):
        source = source[1:]
    return [ln[:-1] if ln.endswith("\r") else ln for ln in source.split("\n")]


def module_of(scope):
    s = scope
    while s is not None and s.kind != "module":
        s = s.parent
    return s


def qualname(scope):
    if scope is None:
        return ""
    if scope.kind == "module":
        return scope.modname or ""
    base = qualname(scope.parent)
    nm = getattr(scope.node, "name", "")
    return (base + "." + nm) if base else nm


def _line_text(mod, lineno):
    if mod is None or not mod.lines or lineno < 1 or lineno > len(mod.lines):
        return ""
    return mod.lines[lineno - 1]


def _char_col(text, bytecol):
    return len(text.encode("utf-8")[:bytecol].decode("utf-8", errors="ignore"))


def _node_pos(mod, node):
    text = _line_text(mod, node.lineno)
    return node.lineno, _char_col(text, node.col_offset)


def def_name_pos(mod, node):
    text = _line_text(mod, node.lineno)
    col = _char_col(text, node.col_offset)
    kw = "class" if isinstance(node, ast.ClassDef) else "def"
    m = _re.compile(r"(?:async\s+)?%s\s+(%s)\b" % (kw, _re.escape(node.name))).search(text, col)
    if m:
        return node.lineno, m.start(1)
    return node.lineno, col


def _alias_pos(mod, stmt, alias, bound):
    if getattr(alias, "lineno", None) is None:
        lineno, col = stmt.lineno, None
        text = _line_text(mod, lineno)
        idx = text.find(alias.name)
        col = idx if idx >= 0 else 0
    else:
        lineno = alias.lineno
        text = _line_text(mod, lineno)
        col = _char_col(text, alias.col_offset)
    if alias.asname and bound == alias.asname:
        m = _re.compile(r"\bas\s+(%s)\b" % _re.escape(alias.asname)).search(text, col)
        if m:
            return lineno, m.start(1)
    return lineno, col


def _first_name_node(nodes, name):
    for t in nodes:
        if t is None:
            continue
        for n in ast.walk(t):
            if isinstance(n, ast.Name) and n.id == name:
                return n
    return None


def binding_pos(b):
    mod = module_of(b.scope)
    node = b.node
    t = getattr(b, "target", None)
    if isinstance(t, ast.Attribute):
        text = _line_text(mod, t.end_lineno)
        return t.end_lineno, _char_col(text, t.end_col_offset) - len(t.attr)
    if isinstance(t, ast.Name):
        return _node_pos(mod, t)
    k = b.kind
    if k in ("def", "class"):
        return def_name_pos(mod, node)
    if k == "param":
        return _node_pos(mod, node)
    if k in ("import", "importfrom"):
        for a in node.names:
            bound = a.asname or (a.name if k == "importfrom" else a.name.split(".")[0])
            if bound == b.name:
                return _alias_pos(mod, node, a, b.name)
        return _node_pos(mod, node)
    if isinstance(node, ast.ExceptHandler):
        text = _line_text(mod, node.lineno)
        m = _re.compile(r"\bas\s+(%s)\b" % _re.escape(b.name)).search(text)
        if m:
            return node.lineno, m.start(1)
        return _node_pos(mod, node)
    targets = []
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.For, ast.AsyncFor)):
        targets = [node.target]
    elif isinstance(node, (ast.With, ast.AsyncWith)):
        targets = [i.optional_vars for i in node.items]
    n = _first_name_node(targets, b.name)
    if n is not None:
        return _node_pos(mod, n)
    return _node_pos(mod, node)


def _segment(mod, node):
    try:
        seg = ast.get_source_segment(mod.source, node)
    except Exception:
        seg = None
    if seg is None:
        try:
            seg = ast.unparse(node)
        except Exception:
            seg = ""
    return seg


def func_description(node):
    try:
        params = ast.unparse(node.args)
    except Exception:
        params = ""
    return "def %s(%s)" % (node.name, params)


def _rt_full_name(obj, name):
    if inspect.ismodule(obj):
        return obj.__name__
    modname = getattr(obj, "__module__", None)
    qn = getattr(obj, "__qualname__", None) or getattr(obj, "__name__", None) or name
    if isinstance(modname, str) and modname:
        return modname + "." + qn
    return qn


def _rt_doc(obj):
    try:
        return inspect.getdoc(obj) or ""
    except Exception:
        return ""


def mkdef(name, typ, full_name, module_path, line, column, description, docstring):
    return {"name": name, "type": typ, "full_name": full_name, "module_path": module_path,
            "line": line, "column": column, "description": description,
            "docstring": docstring or ""}


def value_def(v):
    if isinstance(v, NsVal):
        e = v.entry
        nm = e.get("name") if isinstance(e.get("name"), str) and e.get("name") else v.name
        mod = e.get("module") if isinstance(e.get("module"), str) else ""
        full = (mod + "." + nm) if mod and mod != nm else (mod or nm)
        doc = e.get("value") if isinstance(e.get("value"), str) else ""
        return mkdef(v.name, v.typ, full, "", 0, 0, "%s (runtime)" % v.typ, doc)
    if isinstance(v, Instance):
        c = v.cls
        if isinstance(c, AstClass):
            d = value_def(c)
            d["type"] = "instance"
            d["description"] = "instance of %s" % c.name
            return d
        obj = c.obj
        nm = getattr(obj, "__name__", "object")
        return mkdef(nm, "instance", _rt_full_name(obj, nm), "", 0, 0,
                     "instance of %s" % nm, "")
    if isinstance(v, AstClass):
        mod = module_of(v.scope)
        line, col = def_name_pos(mod, v.node)
        return mkdef(v.name, "class", qualname(v.scope) + "." + v.name,
                     mod.relpath if mod else "", line, col, "class %s" % v.name,
                     ast.get_docstring(v.node) or "")
    if isinstance(v, AstFunc):
        mod = module_of(v.scope)
        line, col = def_name_pos(mod, v.node)
        return mkdef(v.node.name, "function", qualname(v.scope) + "." + v.node.name,
                     mod.relpath if mod else "", line, col, func_description(v.node),
                     ast.get_docstring(v.node) or "")
    if isinstance(v, AstModule):
        s = v.scope
        nm = (s.modname or v.name or "").split(".")[-1]
        doc = ""
        try:
            doc = ast.get_docstring(s.tree) or ""
        except Exception:
            pass
        return mkdef(nm, "module", s.modname or v.name, s.relpath, 1, 0, "module %s" % nm, doc)
    if isinstance(v, RtVal):
        obj = v.obj
        if inspect.ismodule(obj):
            nm = obj.__name__.split(".")[-1]
            return mkdef(nm, "module", obj.__name__, "", 0, 0, "module %s" % nm, _rt_doc(obj))
        nm = getattr(obj, "__name__", None)
        if inspect.isclass(obj):
            return mkdef(nm, "class", _rt_full_name(obj, nm), "", 0, 0, "class %s" % nm,
                         _rt_doc(obj))
        if callable(obj) and isinstance(nm, str):
            try:
                sig = str(inspect.signature(obj))
            except Exception:
                sig = "(...)"
            return mkdef(nm, "function", _rt_full_name(obj, nm), "", 0, 0,
                         "def %s%s" % (nm, sig), _rt_doc(obj))
        tn = type(obj).__name__
        return mkdef(tn, "instance", _rt_full_name(type(obj), tn), "", 0, 0,
                     "instance of %s" % tn, "")
    return None


def binding_def(b):
    if isinstance(b, NsBinding):
        return value_def(b.value())
    if isinstance(b, NsAttrBinding):
        return mkdef(b.name, "statement", "%s.%s" % (b.owner.name, b.name), "", 0, 0,
                     "statement", "")
    if isinstance(b, ValBinding):
        d = value_def(b.val)
        if d is not None:
            d["name"] = b.name
        return d
    if isinstance(b, RtBinding):
        c = b.container
        v = b.value()
        typ, desc = describe_val(b.name, v) if v is not None else ("statement", b.name)
        if inspect.ismodule(c):
            full = c.__name__ + "." + b.name
        else:
            full = _rt_full_name(c, getattr(c, "__name__", "")) + "." + b.name
        if c is builtins and v is not None and inspect.isclass(v.obj):
            typ = "class"
        if v is not None and callable(v.obj) and not inspect.isclass(v.obj):
            try:
                desc = "def %s%s" % (b.name, inspect.signature(v.obj))
            except Exception:
                pass
        return mkdef(b.name, typ, full, "", 0, 0, desc,
                     _rt_doc(v.obj) if v is not None and (callable(v.obj)) else "")
    mod = module_of(b.scope)
    line, col = binding_pos(b)
    k = b.kind
    full = qualname(b.scope)
    full = (full + "." + b.name) if full else b.name
    path = mod.relpath if mod else ""
    if k == "def":
        return mkdef(b.name, "function", full, path, line, col, func_description(b.node),
                     ast.get_docstring(b.node) or "")
    if k == "class":
        return mkdef(b.name, "class", full, path, line, col, "class %s" % b.name,
                     ast.get_docstring(b.node) or "")
    if k == "param":
        try:
            desc = "param " + ast.unparse(b.node)
        except Exception:
            desc = "param %s" % b.name
        return mkdef(b.name, "param", full, path, line, col, desc, "")
    if k in ("import", "importfrom"):
        typ = "module"
        if k == "importfrom":
            v = b.value()
            if v is not None:
                typ = describe_val(b.name, v)[0]
        return mkdef(b.name, typ, full, path, line, col, _segment(mod, b.node).strip(), "")
    node = b.node
    if isinstance(node, ast.ExceptHandler):
        desc = "except " + (ast.unparse(node.type) if node.type is not None else "") + \
            " as " + b.name
    elif isinstance(node, (ast.For, ast.AsyncFor, ast.While, ast.If, ast.With, ast.AsyncWith,
                           ast.Try)):
        desc = _segment(mod, node).split("\n")[0].rstrip(":").strip()
    else:
        desc = _segment(mod, node).strip()
    return mkdef(b.name, "statement", full, path, line, col, desc, "")


def follow_binding(b, depth=0):
    """Follow an import binding to its final definition; None if unresolvable."""
    if depth > 100:
        return None
    if isinstance(b, ValBinding):
        return b if isinstance(b.val, AstModule) else None
    if not isinstance(b, Binding):
        return None
    if b.kind == "import":
        mod = resolve_module(b.modname, 0, b.scope.ctx_dir)
        return ValBinding(b.name, mod) if isinstance(mod, AstModule) else None
    if b.kind == "importfrom":
        mod = resolve_module(b.modname, b.level, b.scope.ctx_dir)
        if isinstance(mod, AstModule):
            nb = mod.scope.names.get(b.attr)
            if nb is not None and nb is not b:
                return follow_binding(nb, depth + 1)
            if mod.scope.modname:
                sub = resolve_absolute(mod.scope.modname + "." + b.attr, local_only=True)
                if isinstance(sub, AstModule):
                    return ValBinding(b.attr, sub)
            return None
        if mod is None:
            full = ((b.modname + ".") if b.modname else "") + b.attr
            sub = resolve_module(full, b.level, b.scope.ctx_dir)
            if isinstance(sub, AstModule):
                return ValBinding(b.attr, sub)
        return None
    return b


def goto_def(b, follow):
    if follow and isinstance(b, Binding) and b.kind in ("import", "importfrom"):
        r = follow_binding(b)
        if r is not None:
            d = binding_def(r)
            if d is not None:
                return d
    return binding_def(b)


def sort_defs(defs):
    out, seen = [], set()
    for d in defs:
        if d is None:
            continue
        k = json.dumps(d, sort_keys=True)
        if k not in seen:
            seen.add(k)
            out.append(d)
    out.sort(key=lambda d: (d["module_path"], d["line"], d["column"]))
    return out


# --------------------------------------------------------------------------- cursor target


def find_target(tree, L, start, end, word, lines, mod):
    text = lines[L - 1]
    bs = len(text[:start].encode("utf-8"))
    be = len(text[:end].encode("utf-8"))
    found = None
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if node.lineno == L and node.col_offset == bs and node.id == word:
                return node
        elif isinstance(node, ast.Attribute):
            if node.end_lineno == L and node.end_col_offset == be and node.attr == word:
                return node
        elif isinstance(node, ast.arg):
            if node.lineno == L and node.col_offset == bs and node.arg == word:
                return node
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name == word and def_name_pos(mod, node) == (L, start):
                return node
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                if getattr(a, "lineno", None) == L and \
                        a.col_offset <= bs and be <= a.end_col_offset:
                    found = (node, a)
    return found


def _parents(tree):
    par = {}
    for n in ast.walk(tree):
        for c in ast.iter_child_nodes(n):
            par[c] = n
    return par


def _scope_chain(target, par):
    chain = []
    child = target
    n = par.get(target)
    while n is not None:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            inside = child in n.body or (isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                                         and child is n.args)
            if inside:
                chain.append(n)
        child = n
        n = par.get(n)
    chain.reverse()
    return chain


def navigate(cmd, path, line, col, follow=False):
    lines = read_source(path)
    if line < 1 or line > len(lines):
        raise SithError("line out of range: %d" % line)
    text = lines[line - 1]
    if col < 0 or col > len(text):
        raise SithError("column out of range: %d" % col)
    start = col
    if not (start < len(text) and _is_ident_char(text[start])):
        if start > 0 and _is_ident_char(text[start - 1]):
            start -= 1
        else:
            return None
    while start > 0 and _is_ident_char(text[start - 1]):
        start -= 1
    end = start
    while end < len(text) and _is_ident_char(text[end]):
        end += 1
    word = text[start:end]
    if not word or word[0].isdigit():
        return None
    if word in KEYWORD_SET and word not in ("True", "False", "None"):
        return None

    abspath = os.path.abspath(path)
    if PROJECT_ROOT[0] is None:
        PROJECT_ROOT[0] = os.path.dirname(abspath)
    modname, ctx_dir = module_info(abspath)
    tree = tolerant_parse(lines)
    module = Scope("module", None, ctx_dir)
    set_module_meta(module, tree, lines, modname, abspath)
    _MODULE_CACHE[abspath] = AstModule(module.modname, module)
    collect(module, tree.body, None)

    target = find_target(tree, line, start, end, word, lines, module)
    if target is None:
        if word in ("True", "False", "None"):
            return [value_def(Instance(RtVal(type(eval(word)))))]
        return []
    par = _parents(tree)
    node_for_chain = target[0] if isinstance(target, tuple) else target
    scope = module
    for d in _scope_chain(node_for_chain, par):
        if isinstance(d, ast.ClassDef):
            scope = class_scope(d, scope)
        else:
            scope = function_scope(d, scope)

    def own_binding(stmt, name):
        res = [b for b in stmt_bindings(scope, stmt) if b.name == name]
        return res[-1] if res else None

    defs = []
    if isinstance(target, tuple):
        stmt, alias = target
        bound = alias.asname or (alias.name if isinstance(stmt, ast.ImportFrom)
                                 else alias.name.split(".")[0])
        b = own_binding(stmt, bound)
        if b is None:
            return []
        if cmd == "goto":
            return [goto_def(b, follow)]
        return [value_def(v) for v in b.values()]
    if isinstance(target, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        b = own_binding(target, target.name)
        if b is None:
            return []
        return [binding_def(b)] if cmd == "goto" else [value_def(v) for v in b.values()]
    if isinstance(target, ast.arg):
        b = scope.params.get(target.arg)
        if b is None:
            return []
        return [binding_def(b)] if cmd == "goto" else [value_def(v) for v in b.values()]
    if isinstance(target, ast.Name):
        if isinstance(target.ctx, ast.Store):
            stmt = par.get(target)
            while stmt is not None and not isinstance(stmt, (ast.stmt, ast.ExceptHandler)):
                stmt = par.get(stmt)
            b = own_binding(stmt, target.id) if stmt is not None else None
            if b is not None and b.kind != "augassign":
                if cmd == "goto":
                    d = binding_def(b)
                    d["line"], d["column"] = _node_pos(module, target)
                    return [d]
                return [value_def(v) for v in b.values()]
        s, srcs = lookup_sources(scope, target.id, line)
        if cmd == "goto":
            bs = []
            for src in srcs:
                bs += source_bindings(src, target.id, s)
            for b in bs:
                defs.append(goto_def(b, follow))
            return defs
        return [value_def(v) for v in sources_values(srcs, target.id, s)]
    if isinstance(target, ast.Attribute):
        recvs = infer_all(target.value, scope, line)
        for v in recvs:
            if cmd == "goto":
                b = get_attr(v, target.attr)
                if b is not None:
                    defs.append(goto_def(b, follow))
            else:
                for av in attr_values(v, target.attr):
                    defs.append(value_def(av))
        return defs
    return []


# --------------------------------------------------------------------------- call sites

_PARENTS_CACHE = {}


def parents_of(tree):
    hit = _PARENTS_CACHE.get(id(tree))
    if hit is None or hit[0] is not tree:
        hit = (tree, _parents(tree))
        _PARENTS_CACHE[id(tree)] = hit
    return hit[1]


def scope_for_node(mod_scope, node, par):
    scope = mod_scope
    for d in _scope_chain(node, par):
        if isinstance(d, ast.ClassDef):
            scope = _class_scope_for(make_class(d, scope))
        else:
            scope = func_scope_for(make_func(d, scope))
    return scope


def _is_static(node):
    return _has_decorator(node, "staticmethod")


def call_site_values(b):
    """Infer an unannotated parameter's values from call sites in its own module."""
    if not get_setting("dynamic_params"):
        return []
    fscope = b.scope
    fnode = fscope.node
    if not isinstance(fnode, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return []
    mod = module_of(fscope)
    if mod is None or mod.tree is None or mod.is_stub:
        return []
    key = ("cs", id(fnode), b.name)
    if key in _IN_PROGRESS:
        return []
    _IN_PROGRESS.add(key)
    try:
        return _call_site_values(b, fscope, fnode, mod)
    except RecursionError:
        return []
    finally:
        _IN_PROGRESS.discard(key)


def _call_site_values(b, fscope, fnode, mod):
    a = fnode.args
    positional = list(a.posonlyargs) + list(a.args)
    pnode = b.node
    if pnode is a.vararg or pnode is a.kwarg:
        return []
    pos_index = None
    for i, p in enumerate(positional):
        if p is pnode:
            pos_index = i
    kw_ok = pnode not in a.posonlyargs
    parent = fscope.parent
    is_method = parent is not None and parent.kind == "class" and \
        isinstance(parent.node, ast.ClassDef) and not _is_static(fnode)
    is_init = is_method and fnode.name == "__init__"
    names = {fnode.name}
    if is_init:
        names.add(parent.node.name)
    par = parents_of(mod.tree)
    out = []
    for call in ast.walk(mod.tree):
        if not isinstance(call, ast.Call):
            continue
        fn = call.func
        nm = fn.id if isinstance(fn, ast.Name) else \
            (fn.attr if isinstance(fn, ast.Attribute) else None)
        if nm not in names:
            continue
        cscope = scope_for_node(mod, call, par)
        offset = None
        for v in infer_all(fn, cscope, call.lineno):
            if isinstance(v, AstFunc) and v.node is fnode:
                offset = 1 if (is_method and isinstance(fn, ast.Attribute)) else 0
                break
            if is_init and isinstance(v, AstClass) and v.node is parent.node:
                offset = 1
                break
        if offset is None:
            continue
        expr = None
        if kw_ok:
            for k in call.keywords:
                if k.arg == b.name:
                    expr = k.value
        if expr is None and pos_index is not None:
            i = pos_index - offset
            if 0 <= i < len(call.args) and \
                    not any(isinstance(x, ast.Starred) for x in call.args[:i + 1]):
                expr = call.args[i]
        if expr is not None:
            out += infer_all(expr, cscope, call.lineno)
    return dedupe(out)


# --------------------------------------------------------------------------- signatures

_NON_CALL_KW = KEYWORD_SET - {"True", "False", "None"}


def _scan_brackets(text, end):
    """Return the stack of unclosed brackets [char, pos, commas] up to offset end."""
    stack = []
    i = 0
    while i < end:
        ch = text[i]
        if ch == "#":
            j = text.find("\n", i)
            if j < 0 or j >= end:
                break
            i = j
            continue
        if ch in "\"'":
            q = ch * 3 if text[i:i + 3] == ch * 3 else ch
            j = i + len(q)
            closed = False
            while j < end:
                c = text[j]
                if c == "\\":
                    j += 2
                    continue
                if text.startswith(q, j):
                    j += len(q)
                    closed = True
                    break
                if c == "\n" and len(q) == 1:
                    break
                j += 1
            if not closed and (j >= end):
                break
            i = j
            continue
        if ch in "([{":
            stack.append([ch, i, []])
        elif ch in ")]}":
            if stack:
                stack.pop()
        elif ch == "," and stack:
            stack[-1][2].append(i)
        i += 1
    return stack


_KW_ARG_RE = _re.compile(r"^\s*([A-Za-z_]\w*)\s*=(?!=)")


def _classify(seg):
    st = seg.strip()
    if st.startswith("**"):
        return ("dstar", None)
    if st.startswith("*"):
        return ("pos", None)
    m = _KW_ARG_RE.match(seg)
    if m:
        return ("kw", m.group(1))
    return ("pos", None)


def _param_list(node, bound):
    a = node.args
    positional = list(a.posonlyargs) + list(a.args)
    defaults = {}
    for p, d in zip(positional[len(positional) - len(a.defaults):], a.defaults):
        defaults[id(p)] = d
    for p, d in zip(a.kwonlyargs, a.kw_defaults):
        if d is not None:
            defaults[id(p)] = d
    entries = []  # (kind, argnode, rendered)

    def render(p, prefix=""):
        s = prefix + p.arg
        if p.annotation is not None:
            s += ": " + ast.unparse(p.annotation)
        d = defaults.get(id(p))
        if d is not None:
            s += "=" + ast.unparse(d)
        return s

    for i, p in enumerate(positional):
        if bound and i == 0:
            continue
        kind = "posonly" if p in a.posonlyargs else "pos"
        entries.append((kind, p.arg, render(p)))
    if a.vararg:
        entries.append(("vararg", a.vararg.arg, render(a.vararg, "*")))
    for p in a.kwonlyargs:
        entries.append(("kwonly", p.arg, render(p)))
    if a.kwarg:
        entries.append(("kwarg", a.kwarg.arg, render(a.kwarg, "**")))
    return entries


def _rt_param_list(obj):
    try:
        sig = inspect.signature(obj)
    except Exception:
        return None, None
    entries = []
    for p in sig.parameters.values():
        k = p.kind
        prefix = ""
        if k == p.VAR_POSITIONAL:
            kind, prefix = "vararg", "*"
        elif k == p.VAR_KEYWORD:
            kind, prefix = "kwarg", "**"
        elif k == p.POSITIONAL_ONLY:
            kind = "posonly"
        elif k == p.KEYWORD_ONLY:
            kind = "kwonly"
        else:
            kind = "pos"
        s = prefix + p.name
        if p.annotation is not p.empty:
            s += ": " + inspect.formatannotation(p.annotation)
        if p.default is not p.empty:
            s += "=" + repr(p.default)
        entries.append((kind, p.name, s))
    ret = None
    if sig.return_annotation is not sig.empty:
        ret = inspect.formatannotation(sig.return_annotation)
    return entries, ret


def _active_index(entries, done, current):
    npos = sum(1 for k, _ in done if k == "pos")
    kind, kwname = current
    if kind == "kw":
        for i, (pk, pn, _) in enumerate(entries):
            if pn == kwname and pk in ("pos", "kwonly"):
                return i
        for i, (pk, _, _) in enumerate(entries):
            if pk == "kwarg":
                return i
        return None
    if kind == "dstar":
        for i, (pk, _, _) in enumerate(entries):
            if pk == "kwarg":
                return i
        return None
    if any(k == "kw" for k, _ in done):
        return None
    posp = [i for i, (pk, _, _) in enumerate(entries) if pk in ("posonly", "pos")]
    if npos < len(posp):
        return posp[npos]
    for i, (pk, _, _) in enumerate(entries):
        if pk == "vararg":
            return i
    return None


def _overloads(f):
    s = f.scope
    if isinstance(s.node, ast.ClassDef):
        body = s.node.body
    elif s.tree is not None:
        body = s.tree.body
    else:
        return [f]
    out = [make_func(n, s) for n in body
           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and
           n.name == f.node.name and _has_decorator(n, "overload")]
    return out or [f]


def _sig_entries_for(v):
    """Yield (name, entries, return, docstring, sortkey) for a callable value."""
    if isinstance(v, AstFunc):
        for f in _overloads(v):
            node = f.node
            bound = f.scope.kind == "class" and not _is_static(node)
            ret = ast.unparse(node.returns) if node.returns is not None else None
            mod = module_of(f.scope)
            yield (node.name, _param_list(node, bound), ret, ast.get_docstring(node) or "",
                   (mod.relpath if mod else "", node.lineno))
        return
    if isinstance(v, AstClass):
        init = class_attrs(v, False).get("__init__")
        found = False
        if isinstance(init, Binding):
            for fv in init.values():
                if isinstance(fv, AstFunc):
                    found = True
                    mod = module_of(fv.scope)
                    yield (v.name, _param_list(fv.node, True), None,
                           ast.get_docstring(v.node) or "",
                           (mod.relpath if mod else "", fv.node.lineno))
        if not found:
            mod = module_of(v.scope)
            entries = []
            if isinstance(init, RtBinding) and init.container is not object:
                rv = init.value()
                if rv is not None:
                    entries = (_rt_param_list(rv.obj)[0] or [])[1:]
            yield (v.name, entries, None, ast.get_docstring(v.node) or "",
                   (mod.relpath if mod else "", v.node.lineno))
        return
    if isinstance(v, RtVal) and callable(v.obj):
        entries, ret = _rt_param_list(v.obj)
        if entries is None:
            return
        nm = getattr(v.obj, "__name__", "") or ""
        if inspect.isclass(v.obj):
            ret = None
        yield (nm, entries, ret, _rt_doc(v.obj), ("", 0))


def signatures(path, line, col):
    lines = read_source(path)
    if line < 1 or line > len(lines):
        raise SithError("line out of range: %d" % line)
    if col < 0 or col > len(lines[line - 1]):
        raise SithError("column out of range: %d" % col)
    text = "\n".join(lines)
    offset = sum(len(ln) + 1 for ln in lines[:line - 1]) + col
    stack = _scan_brackets(text, offset)
    entry = None
    for e in reversed(stack):
        if e[0] != "(":
            continue
        pos = e[1]
        ls = text.rfind("\n", 0, pos) + 1
        before = text[ls:pos].rstrip()
        if not before or not (_is_ident_char(before[-1]) or before[-1] in ")]\"'"):
            continue
        m = _re.search(r"(\w+)$", before)
        if m and m.group(1) in _NON_CALL_KW:
            continue
        if _re.search(r"\b(def|class)\s+\w+$", before):
            break
        entry = (e, ls, before)
        break
    if entry is None:
        return []
    e, ls, before = entry
    pos = e[1]
    recv = parse_receiver(before)
    if recv is None:
        return []
    segs = []
    start = pos + 1
    for c in e[2]:
        segs.append(text[start:c])
        start = c + 1
    segs.append(text[start:offset])
    done = [_classify(s) for s in segs[:-1] if s.strip()]
    current = _classify(segs[-1])

    paren_line = text.count("\n", 0, pos) + 1
    abspath = os.path.abspath(path)
    if PROJECT_ROOT[0] is None:
        PROJECT_ROOT[0] = os.path.dirname(abspath)
    CURRENT_PATH[0] = path
    ctx_dir = module_info(abspath)[1]
    ptext = lines[paren_line - 1]
    scope = build_cursor_scope(lines, paren_line, _indent(ptext), ctx_dir)
    try:
        vals = infer_all(recv, scope, paren_line)
    except Exception:
        vals = []
    results = []
    seen = set()
    for v in vals:
        for name, entries, ret, doc, sk in _sig_entries_for(v):
            params = [r for _, _, r in entries]
            desc = "def %s(%s)" % (name, ", ".join(params))
            if ret is not None:
                desc += " -> " + ret
            k = (name, desc, sk)
            if k in seen:
                continue
            seen.add(k)
            results.append((sk, {"name": name, "params": params,
                                 "index": _active_index(entries, done, current),
                                 "description": desc, "docstring": doc}))
    results.sort(key=lambda r: r[0])
    return [r[1] for r in results]


# --------------------------------------------------------------------------- references


def cursor_word(text, col):
    start = col
    if not (start < len(text) and _is_ident_char(text[start])):
        if start > 0 and _is_ident_char(text[start - 1]):
            start -= 1
        else:
            return None
    while start > 0 and _is_ident_char(text[start - 1]):
        start -= 1
    end = start
    while end < len(text) and _is_ident_char(text[end]):
        end += 1
    word = text[start:end]
    if not word or word[0].isdigit() or word in KEYWORD_SET:
        return None
    return start, end, word


def _scope_pos(s):
    out = []
    while s is not None and s.kind != "module":
        n = s.node
        out.append((getattr(n, "lineno", 0), getattr(n, "col_offset", 0)))
        s = s.parent
    out.reverse()
    mod = s
    return (mod.relpath if mod is not None else ""), tuple(out)


def binding_key(b):
    if isinstance(b, Binding) and b.kind in ("import", "importfrom"):
        r = follow_binding(b)
        if r is not None:
            b = r
    if isinstance(b, ValBinding):
        v = b.val
        if isinstance(v, AstModule):
            return ("mod", v.scope.relpath or v.name)
        return ("val",) + val_key(v)
    if isinstance(b, RtBinding):
        c = b.container
        return ("rt", getattr(c, "__name__", str(id(c))), b.name)
    if isinstance(b, Binding):
        rel, sp = _scope_pos(b.scope)
        attr = isinstance(getattr(b, "target", None), ast.Attribute)
        return ("b", rel, sp, b.name, attr)
    return None


def _occurrences(tree, mod, word):
    """Yield (line, col, target, is_definition) for name occurrences of word."""
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == word:
            ln, c = _node_pos(mod, node)
            out.append((ln, c, node, isinstance(node.ctx, (ast.Store, ast.Del))))
        elif isinstance(node, ast.Attribute) and node.attr == word:
            text = _line_text(mod, node.end_lineno)
            c = _char_col(text, node.end_col_offset) - len(word)
            out.append((node.end_lineno, c, node, isinstance(node.ctx, ast.Store)))
        elif isinstance(node, ast.arg) and node.arg == word:
            ln, c = _node_pos(mod, node)
            out.append((ln, c, node, True))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and \
                node.name == word:
            ln, c = def_name_pos(mod, node)
            out.append((ln, c, node, True))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                if a.name == "*":
                    continue
                bound = a.asname or (a.name if isinstance(node, ast.ImportFrom)
                                     else a.name.split(".")[0])
                if bound == word:
                    ln, c = _alias_pos(mod, node, a, bound)
                    out.append((ln, c, (node, a), True))
    return out


def _target_bindings(mod_scope, par, target, line):
    node = target[0] if isinstance(target, tuple) else target
    scope = scope_for_node(mod_scope, node, par)

    def own(stmt, name):
        res = [b for b in stmt_bindings(scope, stmt) if b.name == name]
        return res[-1:]

    if isinstance(target, tuple):
        stmt, a = target
        bound = a.asname or (a.name if isinstance(stmt, ast.ImportFrom)
                             else a.name.split(".")[0])
        return own(stmt, bound)
    if isinstance(target, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return own(target, target.name)
    if isinstance(target, ast.arg):
        b = scope.params.get(target.arg)
        return [b] if b is not None else []
    if isinstance(target, ast.Name):
        if isinstance(target.ctx, ast.Store):
            stmt = par.get(target)
            while stmt is not None and not isinstance(stmt, (ast.stmt, ast.ExceptHandler)):
                stmt = par.get(stmt)
            if stmt is not None:
                bs = [b for b in own(stmt, target.id) if b.kind != "augassign"]
                if bs:
                    return bs
        s, srcs = lookup_sources(scope, target.id, line)
        bs = []
        for src in srcs:
            bs += source_bindings(src, target.id, s)
        return bs
    if isinstance(target, ast.Attribute):
        out = []
        for v in infer_all(target.value, scope, line):
            b = get_attr(v, target.attr)
            if b is not None:
                out.append(b)
        return out
    return []


def _keys_of(bindings):
    keys = set()
    for b in bindings:
        try:
            k = binding_key(b)
        except Exception:
            k = None
        if k is not None:
            keys.add(k)
    return keys


def project_files(root):
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x != "__pycache__"
                         and x not in ("node_modules", "venv", "site-packages"))
        for f in files:
            if f.endswith(".py"):
                out.append(os.path.join(d, f))
    out.sort()
    return out


def references(path, line, col, scope_kind):
    lines = read_source(path)
    if line < 1 or line > len(lines):
        raise SithError("line out of range: %d" % line)
    text = lines[line - 1]
    if col < 0 or col > len(text):
        raise SithError("column out of range: %d" % col)
    cw = cursor_word(text, col)
    if cw is None:
        return None
    start, end, word = cw
    abspath = os.path.abspath(path)
    if PROJECT_ROOT[0] is None:
        PROJECT_ROOT[0] = os.path.dirname(abspath)
    CURRENT_PATH[0] = path
    mod = load_local_module(abspath)
    ms = mod.scope
    tree = ms.tree
    if tree is None:
        return []
    par = parents_of(tree)
    target = find_target(tree, line, start, end, word, ms.lines, ms)
    if target is None:
        return []
    keys = _keys_of(_target_bindings(ms, par, target, line))
    is_def_target = None
    for ln, c, t, isdef in _occurrences(tree, ms, word):
        if t is target or (isinstance(t, tuple) and isinstance(target, tuple) and
                           t[1] is target[1]):
            is_def_target = (ms.relpath, ln, c, isdef)
    if not keys:
        if is_def_target is None:
            return []
        return [{"module_path": is_def_target[0], "line": is_def_target[1],
                 "column": is_def_target[2], "is_definition": is_def_target[3]}]
    if scope_kind == "project" and PROJECT_ROOT[0]:
        files = project_files(PROJECT_ROOT[0])
        if abspath not in files:
            files.append(abspath)
    else:
        files = [abspath]
    results = {}
    for fp in files:
        if fp != abspath:
            try:
                with open(fp, "rb") as f:
                    raw = f.read().decode("utf-8", errors="replace")
            except OSError:
                continue
            if word not in raw:
                continue
        m = load_local_module(fp)
        s = m.scope
        if s.tree is None:
            continue
        p = parents_of(s.tree)
        for ln, c, t, isdef in _occurrences(s.tree, s, word):
            try:
                ks = _keys_of(_target_bindings(s, p, t, ln))
            except Exception:
                ks = set()
            if ks & keys:
                k = (s.relpath, ln, c)
                results[k] = results.get(k, False) or isdef
    if is_def_target is not None:
        k = is_def_target[:3]
        if k not in results:
            results[k] = is_def_target[3]
    out = [{"module_path": k[0], "line": k[1], "column": k[2], "is_definition": v}
           for k, v in results.items()]
    out.sort(key=lambda r: (r["module_path"], r["line"], r["column"]))
    return out


# --------------------------------------------------------------------------- search / names


def _module_defs(mod, all_scopes):
    """Return list of bindings defined in module (search-style or names-style)."""
    out = []

    def walk(scope, body, top):
        for stmt in iter_stmts(body):
            for b in stmt_bindings(scope, stmt):
                if b.kind != "augassign":
                    out.append(b)
            if not all_scopes:
                continue
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fs = func_scope_for(make_func(stmt, scope))
                out.extend(fs.params.values())
                walk(fs, stmt.body, False)
            elif isinstance(stmt, ast.ClassDef):
                cs = _class_scope_for(make_class(stmt, scope))
                walk(cs, stmt.body, False)

    if mod.scope.tree is not None:
        walk(mod.scope, mod.scope.tree.body, True)
    return out


def _search_defs(mod):
    out = []

    def walk(scope, body, top):
        for stmt in iter_stmts(body):
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.extend(stmt_bindings(scope, stmt))
            elif isinstance(stmt, ast.ClassDef):
                out.extend(stmt_bindings(scope, stmt))
                walk(_class_scope_for(make_class(stmt, scope)), stmt.body, False)
            elif top and isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                out.extend(stmt_bindings(scope, stmt))

    if mod.scope.tree is not None:
        walk(mod.scope, mod.scope.tree.body, True)
    return out


def search(query):
    root = PROJECT_ROOT[0] or os.getcwd()
    PROJECT_ROOT[0] = root
    q = query.lower()
    results = []
    seen = set()
    for fp in project_files(root):
        mod = load_local_module(fp)
        for b in _search_defs(mod):
            n = b.name.lower()
            if q not in n:
                continue
            rank = 0 if n == q else (1 if n.startswith(q) else 2)
            try:
                d = binding_def(b)
            except Exception:
                continue
            if d is None:
                continue
            d.pop("docstring", None)
            k = (d["module_path"], d["line"], d["column"], d["name"])
            if k in seen:
                continue
            seen.add(k)
            results.append((rank, d["module_path"], d["line"], d["column"], d))
    results.sort(key=lambda r: r[:4])
    return [r[4] for r in results]


def names(path, all_scopes):
    read_source(path)
    abspath = os.path.abspath(path)
    if PROJECT_ROOT[0] is None:
        PROJECT_ROOT[0] = os.path.dirname(abspath)
    CURRENT_PATH[0] = path
    mod = load_local_module(abspath)
    out = []
    seen = set()
    for b in _module_defs(mod, all_scopes):
        try:
            d = binding_def(b)
        except Exception:
            continue
        if d is None:
            continue
        k = (d["line"], d["column"], d["name"])
        if k in seen:
            continue
        seen.add(k)
        d["is_definition"] = True
        out.append(d)
    out.sort(key=lambda d: (d["line"], d["column"]))
    return out


def _emit(key, value):
    sys.stdout.write(json.dumps({key: value}, separators=(",", ":")) + "\n")
    return 0


def _pop_option(argv, opt):
    if opt in argv:
        i = argv.index(opt)
        val = argv[i + 1] if i + 1 < len(argv) else None
        del argv[i:i + 2]
        return val
    return None


def main_new(cmd, argv):
    scope_kind = _pop_option(argv, "--scope") or "file"
    all_scopes = "--all-scopes" in argv
    argv = [a for a in argv if a != "--all-scopes"]
    try:
        if cmd == "search":
            if len(argv) != 2:
                sys.stderr.write("usage: sith.py search <query> [--project <dir>]\n")
                return 1
            with contextlib.redirect_stdout(io.StringIO()):
                res = search(argv[1])
            return _emit("definitions", res)
        if cmd == "names":
            if len(argv) != 2:
                sys.stderr.write("usage: sith.py names <file> [--all-scopes]\n")
                return 1
            with contextlib.redirect_stdout(io.StringIO()):
                res = names(argv[1], all_scopes)
            return _emit("names", res)
        if len(argv) != 4:
            sys.stderr.write("usage: sith.py %s <file> <line> <col>\n" % cmd)
            return 1
        try:
            line = int(argv[2])
            col = int(argv[3])
        except ValueError:
            sys.stderr.write("error: line and column must be integers\n")
            return 1
        if cmd == "signatures":
            with contextlib.redirect_stdout(io.StringIO()):
                res = signatures(argv[1], line, col)
            return _emit("signatures", res)
        if scope_kind not in ("file", "project"):
            sys.stderr.write("error: --scope must be 'file' or 'project'\n")
            return 1
        with contextlib.redirect_stdout(io.StringIO()):
            res = references(argv[1], line, col, scope_kind)
        if res is None:
            sys.stderr.write("error: cursor is not on a name\n")
            return 1
        return _emit("references", res)
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1


# --------------------------------------------------------------------------- refactoring


class RefactorError(SithError):
    pass


def _read_text(path):
    if not os.path.isfile(path):
        raise SithError("file not found: %s" % path)
    with open(path, "rb") as f:
        data = f.read()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise SithError("file is not valid UTF-8: %s" % path)


def _line_offsets(text):
    offs = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            offs.append(i + 1)
    return offs


class SourceFile:
    def __init__(self, path, text=None):
        self.path = os.path.abspath(path)
        self.text = _read_text(path) if text is None else text
        self.offs = _line_offsets(self.text)
        self.lines = self.text.split("\n")
        self._tree = None

    @property
    def tree(self):
        if self._tree is None:
            try:
                self._tree = ast.parse(self.text)
            except SyntaxError as e:
                raise RefactorError("file has syntax errors: %s" % e.msg)
        return self._tree

    def line_text(self, ln):
        if 1 <= ln <= len(self.lines):
            t = self.lines[ln - 1]
            return t[:-1] if t.endswith("\r") else t
        return ""

    def offset(self, ln, col):
        """Offset from 1-based line and character column."""
        if ln < 1 or ln > len(self.offs):
            raise RefactorError("line out of range: %d" % ln)
        return self.offs[ln - 1] + col

    def node_offset(self, ln, bytecol):
        return self.offset(ln, _char_col(self.line_text(ln), bytecol))

    def node_span(self, node):
        return (self.node_offset(node.lineno, node.col_offset),
                self.node_offset(node.end_lineno, node.end_col_offset))


def _apply_edits(text, edits):
    """edits: list of (start, end, replacement) offsets."""
    seen = set()
    uniq = []
    for e in edits:
        if e in seen:
            continue
        seen.add(e)
        uniq.append(e)
    uniq.sort(key=lambda e: (e[0], e[1]), reverse=True)
    last = None
    for s, e, r in uniq:
        if last is not None and e > last:
            raise RefactorError("overlapping edits")
        text = text[:s] + r + text[e:]
        last = s
    return text


def _project_root(path):
    if PROJECT_ROOT[0] is None:
        PROJECT_ROOT[0] = os.path.dirname(os.path.abspath(path))
    return PROJECT_ROOT[0]


def _rel(root, p):
    return os.path.relpath(os.path.abspath(p), root).replace(os.sep, "/")


def _check_ident(name, what="name"):
    if name is None:
        raise RefactorError("missing --%s" % what)
    if not name.isidentifier() or keyword.iskeyword(name):
        raise RefactorError("invalid identifier: %r" % name)


# ---- scope-name helpers

def _scope_bound_names(node):
    """Names bound directly in the scope defined by node (module/function/class)."""
    out = set()
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        a = node.args
        for p in a.posonlyargs + a.args + a.kwonlyargs:
            out.add(p.arg)
        if a.vararg:
            out.add(a.vararg.arg)
        if a.kwarg:
            out.add(a.kwarg.arg)
    body = node.body if isinstance(node.body, list) else [node.body]
    stack = list(body)
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(n.name)
            stack.extend(n.decorator_list)
            continue
        if isinstance(n, ast.Lambda):
            continue
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            out.add(n.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for al in n.names:
                if al.name != "*":
                    out.add(al.asname or (al.name if isinstance(n, ast.ImportFrom)
                                          else al.name.split(".")[0]))
        elif isinstance(n, ast.ExceptHandler) and n.name:
            out.add(n.name)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            out.update(n.names)
        stack.extend(ast.iter_child_nodes(n))
    return out


def _enclosing_scopes(tree, ln):
    """Chain of scope nodes (module first) enclosing line ln."""
    chain = [tree]
    node = tree
    while True:
        found = None
        for n in ast.walk(node):
            if n is node:
                continue
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and \
                    n.lineno <= ln <= n.end_lineno and n.body and ln >= n.body[0].lineno:
                if found is None or n.lineno > found.lineno:
                    found = n
        if found is None:
            return chain
        chain.append(found)
        node = found


# ---- import token parsing

def _stmt_tokens(sf, stmt):
    src = "\n".join(sf.line_text(i) for i in range(stmt.lineno, stmt.end_lineno + 1)) + "\n"
    start = (stmt.lineno, _char_col(sf.line_text(stmt.lineno), stmt.col_offset))
    end = (stmt.end_lineno, _char_col(sf.line_text(stmt.end_lineno), stmt.end_col_offset))
    toks = []
    try:
        for t in tokenize.generate_tokens(io.StringIO(src).readline):
            pos = (t.start[0] + stmt.lineno - 1, t.start[1])
            if pos < start or pos >= end:
                continue
            if t.type in (tokenize.NAME, tokenize.OP):
                toks.append((t.string, pos[0], pos[1]))
    except (tokenize.TokenError, SyntaxError):
        pass
    return toks


def _parse_import_tokens(sf, stmt):
    """Return (level, module_parts, groups) where module_parts is list of
    (name, line, col) and groups is list of (parts, asname_tok)."""
    toks = _stmt_tokens(sf, stmt)
    i = 0
    level = 0
    mod_parts = []
    if isinstance(stmt, ast.ImportFrom):
        i = 1  # 'from'
        while i < len(toks) and toks[i][0] != "import":
            s = toks[i][0]
            if s in (".", "..."):
                if not mod_parts:
                    level += len(s)
            else:
                mod_parts.append(toks[i])
            i += 1
    i += 1  # 'import'
    groups = []
    cur = []
    asname = None
    while i < len(toks):
        s = toks[i][0]
        if s == ",":
            if cur:
                groups.append((cur, asname))
            cur, asname = [], None
        elif s == "as":
            if i + 1 < len(toks):
                asname = toks[i + 1]
            i += 1
        elif s in ("(", ")", ".", "*"):
            pass
        else:
            cur.append(toks[i])
        i += 1
    if cur:
        groups.append((cur, asname))
    return level, mod_parts, groups


def _file_modname(root, path):
    rel = os.path.relpath(os.path.abspath(path), root)
    parts = rel.replace(os.sep, "/").split("/")
    if parts[-1].endswith(".py"):
        parts[-1] = parts[-1][:-3]
    if parts[-1] == "__init__":
        parts = parts[:-1]
        is_pkg = True
    else:
        is_pkg = False
    return parts, is_pkg


def _base_parts(root, path, level):
    parts, is_pkg = _file_modname(root, path)
    pkg = parts if is_pkg else parts[:-1]
    if level - 1 > len(pkg):
        return None
    return pkg[:len(pkg) - (level - 1)] if level > 1 else pkg


def _module_target(root, parts):
    """Return relative path of module/package for dotted parts in project, or None."""
    p = os.path.join(root, *parts)
    if os.path.isdir(p) and os.path.isfile(os.path.join(p, "__init__.py")):
        return p, True
    if os.path.isfile(p + ".py"):
        return p + ".py", False
    if os.path.isdir(p):
        return p, True
    return None


def _module_at_cursor(root, sf, line, col, word):
    """If cursor is on a module name component, return absolute dotted parts."""
    for stmt in ast.walk(sf.tree):
        if not isinstance(stmt, (ast.Import, ast.ImportFrom)):
            continue
        if not (stmt.lineno <= line <= stmt.end_lineno):
            continue
        level, mod_parts, groups = _parse_import_tokens(sf, stmt)

        def hit(t):
            return t[1] == line and t[2] <= col <= t[2] + len(t[0]) and t[0] == word

        if isinstance(stmt, ast.ImportFrom):
            base = [] if level == 0 else _base_parts(root, sf.path, level)
            if base is None:
                continue
            for k, t in enumerate(mod_parts):
                if hit(t):
                    return base + [p[0] for p in mod_parts[:k + 1]]
            for parts, asn in groups:
                if parts and hit(parts[0]):
                    full = base + [p[0] for p in mod_parts] + [parts[0][0]]
                    if _module_target(root, full):
                        return full
                    return None
        else:
            for parts, asn in groups:
                for k, t in enumerate(parts):
                    if hit(t):
                        return [p[0] for p in parts[:k + 1]]
    return None


def _file_refs_edits(sf, ln, c, old, new):
    """Edits renaming all file-local references of the binding at (ln, c)."""
    edits = []
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            refs = references(sf.path, ln, c, "file") or []
    except Exception:
        refs = []
    for r in refs:
        if r["line"] < 1 or r["line"] > len(sf.offs):
            continue
        txt = sf.line_text(r["line"])
        if txt[r["column"]:r["column"] + len(old)] == old:
            o = sf.offset(r["line"], r["column"])
            edits.append((o, o + len(old), new))
    return edits


def _rename_module(root, old_parts, new_name):
    target = _module_target(root, old_parts)
    if target is None:
        raise RefactorError("module %s is not part of the project" % ".".join(old_parts))
    path, is_pkg = target
    new_path = os.path.join(os.path.dirname(path), new_name + ("" if is_pkg else ".py"))
    if os.path.exists(new_path):
        raise RefactorError("cannot rename: %s already exists" % _rel(root, new_path))
    k = len(old_parts) - 1
    old = old_parts[-1]
    changed = {}
    for fp in project_files(root):
        try:
            sf = SourceFile(fp)
        except SithError:
            continue
        if old not in sf.text:
            continue
        try:
            tree = sf.tree
        except RefactorError:
            continue
        edits = []

        def tok_edit(t):
            o = sf.offset(t[1], t[2])
            edits.append((o, o + len(t[0]), new_name))

        for stmt in ast.walk(tree):
            if not isinstance(stmt, (ast.Import, ast.ImportFrom)):
                continue
            level, mod_parts, groups = _parse_import_tokens(sf, stmt)
            if isinstance(stmt, ast.Import):
                for parts, asn in groups:
                    names = [p[0] for p in parts]
                    if names[:k + 1] == old_parts:
                        tok_edit(parts[k])
                        if asn is None and k == 0:
                            edits.extend(_file_refs_edits(sf, parts[0][1], parts[0][2],
                                                          old, new_name))
                continue
            base = [] if level == 0 else _base_parts(root, fp, level)
            if base is None:
                continue
            absmod = base + [p[0] for p in mod_parts]
            if absmod[:k + 1] == old_parts and k >= len(base):
                tok_edit(mod_parts[k - len(base)])
            for parts, asn in groups:
                if not parts:
                    continue
                if absmod + [parts[0][0]] == old_parts:
                    tok_edit(parts[0])
                    if asn is None:
                        edits.extend(_file_refs_edits(sf, parts[0][1], parts[0][2],
                                                      old, new_name))
        if edits:
            new_text = _apply_edits(sf.text, edits)
            if new_text != sf.text:
                changed[_rel(root, fp)] = new_text
    return changed, {_rel(root, path): _rel(root, new_path)}


def do_rename(path, line, col, new_name):
    _check_ident(new_name, "new-name")
    root = _project_root(path)
    sf = SourceFile(path)
    text = sf.line_text(line)
    if line < 1 or line > len(sf.lines) or col < 0 or col > len(text):
        raise RefactorError("position out of range")
    cw = cursor_word(text, col)
    if cw is None:
        raise RefactorError("cursor is not on a name")
    start, end, word = cw
    sf.tree
    mod_parts = _module_at_cursor(root, sf, line, start, word)
    if mod_parts is not None and _module_target(root, mod_parts) is not None:
        if word == new_name:
            return {}, {}
        return _rename_module(root, mod_parts, new_name)
    with contextlib.redirect_stdout(io.StringIO()):
        refs = references(path, line, col, "project")
    if not refs:
        raise RefactorError("cursor is not on a renameable name")
    if word == new_name:
        return {}, {}
    files = {}
    edits = {}
    for r in refs:
        fp = os.path.join(root, r["module_path"])
        if not os.path.isfile(fp):
            fp = os.path.abspath(r["module_path"])
        if fp not in files:
            try:
                files[fp] = SourceFile(fp)
            except SithError:
                continue
        f = files[fp]
        txt = f.line_text(r["line"])
        if txt[r["column"]:r["column"] + len(word)] != word:
            continue
        # collision check
        try:
            chain = _enclosing_scopes(f.tree, r["line"])
        except RefactorError:
            chain = []
        for sc in chain:
            if isinstance(sc, ast.ClassDef) and sc is not chain[-1]:
                continue
            if new_name in _scope_bound_names(sc):
                raise RefactorError("cannot rename %r to %r: name %r already exists in scope"
                                    % (word, new_name, new_name))
        o = f.offset(r["line"], r["column"])
        edits.setdefault(fp, []).append((o, o + len(word), new_name))
    changed = {}
    for fp, es in edits.items():
        nt = _apply_edits(files[fp].text, es)
        if nt != files[fp].text:
            changed[_rel(root, fp)] = nt
    return changed, {}


# ---- inline

def _prec(e):
    if isinstance(e, (ast.NamedExpr, ast.Tuple, ast.Yield, ast.YieldFrom, ast.Starred)):
        return -1
    if isinstance(e, ast.Lambda):
        return 0
    if isinstance(e, ast.IfExp):
        return 1
    if isinstance(e, ast.BoolOp):
        return 2 if isinstance(e.op, ast.Or) else 3
    if isinstance(e, ast.UnaryOp):
        return 4 if isinstance(e.op, ast.Not) else 12
    if isinstance(e, ast.Compare):
        return 5
    if isinstance(e, ast.BinOp):
        return _BINPREC[type(e.op)]
    if isinstance(e, ast.Await):
        return 14
    return 16


_BINPREC = {ast.BitOr: 6, ast.BitXor: 7, ast.BitAnd: 8, ast.LShift: 9, ast.RShift: 9,
            ast.Add: 10, ast.Sub: 10, ast.Mult: 11, ast.Div: 11, ast.FloorDiv: 11,
            ast.Mod: 11, ast.MatMult: 11, ast.Pow: 13}


def _needs_parens(expr, use, parent):
    p = _prec(expr)
    if isinstance(parent, ast.BinOp):
        pp = _prec(parent)
        if isinstance(parent.op, ast.Pow):
            if use is parent.left:
                return p <= pp
            return p < 12
        if use is parent.left:
            return p < pp
        return p <= pp
    if isinstance(parent, ast.UnaryOp):
        return p < _prec(parent)
    if isinstance(parent, ast.BoolOp):
        return p <= _prec(parent)
    if isinstance(parent, ast.Compare):
        return p <= 5
    if isinstance(parent, ast.Await):
        return p < 16
    if isinstance(parent, ast.Attribute) and use is parent.value:
        return p < 16 or (isinstance(expr, ast.Constant) and isinstance(expr.value, int))
    if isinstance(parent, ast.Subscript) and use is parent.value:
        return p < 16
    if isinstance(parent, ast.Call) and use is parent.func:
        return p < 16
    if isinstance(parent, ast.IfExp):
        return p <= 1
    if isinstance(parent, (ast.keyword, ast.Call, ast.List, ast.Set, ast.Dict,
                           ast.comprehension, ast.FormattedValue)):
        return p < 0
    if isinstance(parent, ast.Tuple):
        return p < 0
    return p < 0 and not isinstance(expr, ast.Tuple)


def do_inline(path, line, col):
    root = _project_root(path)
    sf = SourceFile(path)
    text = sf.line_text(line)
    if line < 1 or line > len(sf.lines) or col < 0 or col > len(text):
        raise RefactorError("position out of range")
    cw = cursor_word(text, col)
    if cw is None:
        raise RefactorError("cursor is not on a name")
    word = cw[2]
    tree = sf.tree
    with contextlib.redirect_stdout(io.StringIO()):
        refs = references(path, line, col, "file") or []
    if not refs:
        raise RefactorError("cursor is not on a name that can be inlined")
    # map positions to nodes
    pos_nodes = {}
    par = {}
    for n in ast.walk(tree):
        for ch in ast.iter_child_nodes(n):
            par[ch] = n
        if isinstance(n, ast.Name) and n.id == word:
            pos_nodes[(n.lineno, _char_col(sf.line_text(n.lineno), n.col_offset))] = n
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and \
                n.name == word:
            pos_nodes[def_name_pos(None if False else _ModLines(sf), n)] = n
    defs, uses = [], []
    for r in refs:
        n = pos_nodes.get((r["line"], r["column"]))
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            raise RefactorError("cannot inline a function/class definition")
        if n is None:
            if r["is_definition"]:
                raise RefactorError("can only inline a simple assignment")
            continue
        if isinstance(n.ctx, ast.Load):
            uses.append(n)
        else:
            defs.append(n)
    if len(defs) != 1:
        if not defs:
            raise RefactorError("can only inline a simple assignment")
        raise RefactorError("cannot inline a name that is assigned more than once")
    target = defs[0]
    stmt = par.get(target)
    if not (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and
            stmt.targets[0] is target) and \
            not (isinstance(stmt, ast.AnnAssign) and stmt.target is target and
                 stmt.value is not None):
        raise RefactorError("can only inline a simple assignment (x = <expr>)")
    if not uses:
        raise RefactorError("name has no references to inline")
    value = stmt.value
    vs, ve = sf.node_span(value)
    vtext = sf.text[vs:ve]
    if "\n" in vtext and _prec(value) == 16 and not vtext.rstrip().endswith((")", "]", "}")):
        multiline = True
    else:
        multiline = "\n" in vtext and _prec(value) != 16
    edits = []
    for u in uses:
        s, e = sf.node_span(u)
        rep = vtext
        if _needs_parens(value, u, par.get(u)) or multiline:
            rep = "(" + vtext + ")"
        edits.append((s, e, rep))
    # delete the definition statement
    ss, se = sf.node_span(stmt)
    line_start = sf.offs[stmt.lineno - 1]
    end_line_end = sf.offs[stmt.end_lineno] if stmt.end_lineno < len(sf.offs) else len(sf.text)
    before = sf.text[line_start:ss]
    after = sf.text[se:end_line_end]
    container = par.get(stmt)
    body = None
    for fld in ("body", "orelse", "finalbody"):
        b = getattr(container, fld, None)
        if isinstance(b, list) and stmt in b:
            body = b
    if before.strip() == "" and after.strip() in ("", ";") or after.strip().startswith("#"):
        if body is not None and len(body) == 1:
            edits.append((ss, se, "pass"))
        else:
            edits.append((line_start, end_line_end, ""))
    else:
        tail = after
        if tail.lstrip().startswith(";"):
            edits.append((ss, se + len(tail) - len(tail.lstrip()) + 1, ""))
        else:
            edits.append((ss, se, "pass"))
    nt = _apply_edits(sf.text, edits)
    return ({_rel(root, sf.path): nt} if nt != sf.text else {}), {}


class _ModLines:
    def __init__(self, sf):
        self.lines = [sf.line_text(i + 1) for i in range(len(sf.lines))]


# ---- extract variable

def _parse_pos(s):
    try:
        a, b = s.split(":")
        return int(a), int(b)
    except (ValueError, AttributeError):
        raise RefactorError("--until must be <line>:<col>")


def _stmt_bodies(node):
    for fld in ("body", "orelse", "finalbody"):
        b = getattr(node, fld, None)
        if isinstance(b, list) and b and isinstance(b[0], ast.stmt):
            yield b
    for h in getattr(node, "handlers", []) or []:
        yield h.body
    for c in getattr(node, "cases", []) or []:
        yield c.body


def do_extract_variable(path, line, col, until, name):
    _check_ident(name, "name")
    root = _project_root(path)
    sf = SourceFile(path)
    tree = sf.tree
    el, ec = _parse_pos(until)
    s0 = sf.offset(line, col)
    e0 = sf.offset(el, ec)
    if e0 <= s0:
        raise RefactorError("selection is not a complete expression")
    sel = sf.text[s0:e0]
    s = s0 + (len(sel) - len(sel.lstrip()))
    e = e0 - (len(sel) - len(sel.rstrip()))
    found = None
    par = {}
    for n in ast.walk(tree):
        for ch in ast.iter_child_nodes(n):
            par[ch] = n
    for n in ast.walk(tree):
        if not isinstance(n, ast.expr) or not hasattr(n, "end_lineno"):
            continue
        if isinstance(n, (ast.Starred, ast.Slice)):
            continue
        ns, ne = sf.node_span(n)
        txt_ok = (ns, ne) == (s, e)
        if not txt_ok and sf.text[s:s + 1] == "(" and sf.text[e - 1:e] == ")":
            inner = sf.text[s + 1:e - 1]
            lead = len(inner) - len(inner.lstrip())
            trail = len(inner) - len(inner.rstrip())
            txt_ok = (ns, ne) == (s + 1 + lead, e - 1 - trail)
        if txt_ok:
            if isinstance(n.ctx if hasattr(n, "ctx") else ast.Load(), (ast.Store, ast.Del)):
                continue
            found = n
            break
    if found is None:
        raise RefactorError("selection is not a complete expression")
    p = par.get(found)
    if isinstance(p, ast.keyword) or isinstance(p, (ast.comprehension,)) and \
            found is not p.iter:
        pass
    stmt = found
    while stmt is not None and not isinstance(stmt, ast.stmt):
        stmt = par.get(stmt)
    if stmt is None:
        raise RefactorError("selection is not a complete expression")
    expr_text = sf.text[s:e]
    if "\n" in expr_text and not (expr_text.startswith("(") and expr_text.endswith(")")):
        expr_text = "(" + expr_text + ")"
    if isinstance(found, ast.Tuple) and not expr_text.startswith("("):
        pass
    ltxt = sf.line_text(stmt.lineno)
    indent = ltxt[:len(ltxt) - len(ltxt.lstrip())]
    stmt_start = sf.node_offset(stmt.lineno, stmt.col_offset)
    line_start = sf.offs[stmt.lineno - 1]
    edits = [(s, e, name)]
    if sf.text[line_start:stmt_start].strip() == "":
        edits.append((line_start, line_start, indent + name + " = " + expr_text + "\n"))
    else:
        raise RefactorError("cannot extract from a compound one-line statement")
    nt = _apply_edits(sf.text, edits)
    return ({_rel(root, sf.path): nt} if nt != sf.text else {}), {}


# ---- extract function

def _find_stmt_block(tree, sf, s, e):
    """Find (container, body, i, j) with statements body[i..j] spanning [s, e)."""
    best = None
    stack = [tree]
    while stack:
        node = stack.pop()
        for body in _stmt_bodies(node):
            sel = []
            for k, st in enumerate(body):
                a, b = _stmt_full_span(sf, st)
                if a >= s and b <= e:
                    sel.append(k)
                elif a < e and b > s:
                    stack.append(st)
            if sel:
                i, j = sel[0], sel[-1]
                if sel != list(range(i, j + 1)):
                    raise RefactorError("selection is not a sequence of complete statements")
                if best is None:
                    best = (node, body, i, j)
                else:
                    raise RefactorError("selection is not a sequence of complete statements")
    return best


def _stmt_full_span(sf, st):
    start_ln = st.lineno
    decos = getattr(st, "decorator_list", None)
    if decos:
        start_ln = min(start_ln, min(d.lineno for d in decos))
        a = sf.offset(start_ln, 0)
        txt = sf.line_text(start_ln)
        a += len(txt) - len(txt.lstrip())
    else:
        a = sf.node_offset(st.lineno, st.col_offset)
    b = sf.node_offset(st.end_lineno, st.end_col_offset)
    return a, b


def _names_in_order(nodes):
    out = []
    for st in nodes:
        for n in ast.walk(st):
            if isinstance(n, ast.Name):
                out.append(n)
    out.sort(key=lambda n: (n.lineno, n.col_offset))
    return out


def _store_names(st):
    out = []
    for n in ast.walk(st):
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            out.append(n)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.append(n)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            out.append(n)
    return out


def _bound_name(n):
    if isinstance(n, ast.Name):
        return [n.id]
    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [n.name]
    if isinstance(n, (ast.Import, ast.ImportFrom)):
        return [a.asname or (a.name if isinstance(n, ast.ImportFrom) else a.name.split(".")[0])
                for a in n.names if a.name != "*"]
    return []


def _local_var_names(scope_node, exclude):
    """Variable-like names bound in scope (params + assignment targets), excluding
    statements in `exclude` (set of ids of nodes)."""
    out = set()
    if isinstance(scope_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        a = scope_node.args
        for p in a.posonlyargs + a.args + a.kwonlyargs:
            out.add(p.arg)
        if a.vararg:
            out.add(a.vararg.arg)
        if a.kwarg:
            out.add(a.kwarg.arg)
    func = isinstance(scope_node, (ast.FunctionDef, ast.AsyncFunctionDef))
    stack = list(scope_node.body)
    while stack:
        n = stack.pop()
        if id(n) in exclude:
            continue
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if func:
                out.add(n.name)
            continue
        if isinstance(n, ast.Lambda):
            continue
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            out.add(n.id)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            out.add(n.name)
        elif func and isinstance(n, (ast.Import, ast.ImportFrom)):
            out.update(_bound_name(n))
        stack.extend(ast.iter_child_nodes(n))
    return out


def do_extract_function(path, line, col, until, name):
    _check_ident(name, "name")
    root = _project_root(path)
    sf = SourceFile(path)
    tree = sf.tree
    el, ec = _parse_pos(until)
    s0 = sf.offset(line, col)
    e0 = sf.offset(el, ec)
    if e0 <= s0:
        raise RefactorError("selection must span complete statements")
    if sf.text[sf.offs[line - 1]:s0].strip() != "":
        raise RefactorError("selection must span complete statements")
    end_line_end = sf.offs[el] - 1 if el < len(sf.offs) else len(sf.text)
    rest = sf.text[e0:end_line_end].strip()
    if rest and not rest.startswith("#"):
        raise RefactorError("selection must span complete statements")
    s = s0 + (len(sf.text[s0:e0]) - len(sf.text[s0:e0].lstrip()))
    e = e0 - (len(sf.text[s0:e0]) - len(sf.text[s0:e0].rstrip()))
    block = _find_stmt_block(tree, sf, s, e)
    if block is None:
        raise RefactorError("selection must span complete statements")
    container, body, i, j = block
    stmts = body[i:j + 1]
    a0 = _stmt_full_span(sf, stmts[0])[0]
    b0 = _stmt_full_span(sf, stmts[-1])[1]
    if sf.text[s:a0].strip() or sf.text[b0:e].strip():
        raise RefactorError("selection must span complete statements")
    for st in stmts:
        for n in ast.walk(st):
            if isinstance(n, (ast.Return, ast.Yield, ast.YieldFrom)):
                if not _inside_nested_def(st, n):
                    raise RefactorError("cannot extract code containing return/yield")
    # determine scope chain
    par = {}
    for n in ast.walk(tree):
        for ch in ast.iter_child_nodes(n):
            par[ch] = n
    scope = container
    while scope is not tree and not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef,
                                                       ast.ClassDef)):
        scope = par[scope]
    sel_ids = set()
    for st in stmts:
        for n in ast.walk(st):
            sel_ids.add(id(n))
    if isinstance(scope, ast.ClassDef):
        raise RefactorError("cannot extract a function from a class body")
    outer = _local_var_names(scope, sel_ids)
    # parameters
    assigned = set()
    params = []
    for st in stmts:
        loads = [n for n in _names_in_order([st]) if isinstance(n.ctx, ast.Load)]
        if isinstance(st, ast.AugAssign) and isinstance(st.target, ast.Name):
            loads.insert(0, st.target)
        for n in loads:
            if n.id not in assigned and n.id in outer and n.id not in params:
                params.append(n.id)
        for n in _store_names(st):
            assigned.update(_bound_name(n))
    # returns: assigned in selection and used after
    stored_order = []
    for st in stmts:
        for n in sorted([x for x in ast.walk(st) if isinstance(x, ast.Name)
                         and isinstance(x.ctx, ast.Store)],
                        key=lambda x: (x.lineno, x.col_offset)):
            if n.id not in stored_order:
                stored_order.append(n.id)
    after_loads = set()
    sel_end = (stmts[-1].end_lineno, stmts[-1].end_col_offset)
    scope_body = scope.body
    stack = list(scope_body)
    while stack:
        n = stack.pop()
        if id(n) in sel_ids:
            continue
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and \
                (n.lineno, n.col_offset) > sel_end:
            after_loads.add(n.id)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and \
                scope is tree:
            # module-level functions reading globals later
            pass
        stack.extend(ast.iter_child_nodes(n))
    # names used in loops containing the selection also count
    p = container
    while p is not None and p is not scope:
        if isinstance(p, (ast.For, ast.AsyncFor, ast.While)):
            for n in ast.walk(p):
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and \
                        id(n) not in sel_ids:
                    after_loads.add(n.id)
        p = par.get(p)
    rets = [v for v in stored_order if v in after_loads]
    # build function text
    first_ln = stmts[0].lineno
    decos = getattr(stmts[0], "decorator_list", None)
    if decos:
        first_ln = min(first_ln, min(d.lineno for d in decos))
    last_ln = stmts[-1].end_lineno
    ftxt = sf.line_text(first_ln)
    body_indent = ftxt[:len(ftxt) - len(ftxt.lstrip())]
    if scope is tree:
        ins_ln = first_ln
        def_indent = body_indent
    else:
        top = scope
        while isinstance(par.get(top), ast.ClassDef) or \
                (par.get(top) is not None and par.get(top) is not tree and
                 isinstance(top, ast.ClassDef) and False):
            top = par[top]
        ins_node = top
        ins_ln = ins_node.lineno
        if ins_node.decorator_list:
            ins_ln = min(ins_ln, min(d.lineno for d in ins_node.decorator_list))
        itxt = sf.line_text(ins_ln)
        def_indent = itxt[:len(itxt) - len(itxt.lstrip())]
    inner_indent = def_indent + "    "
    nl = "\r\n" if "\r\n" in sf.text else "\n"
    body_lines = []
    for ln in range(first_ln, last_ln + 1):
        t = sf.line_text(ln)
        if t.startswith(body_indent):
            t2 = t[len(body_indent):]
        else:
            t2 = t.lstrip()
        body_lines.append((inner_indent + t2) if t2.strip() else "")
    if rets:
        body_lines.append(inner_indent + "return " + ", ".join(rets))
    func_lines = ["%sdef %s(%s):" % (def_indent, name, ", ".join(params))] + body_lines
    blank = 2 if def_indent == "" else 1
    func_text = nl.join(func_lines) + nl + nl * blank
    call = "%s(%s)" % (name, ", ".join(params))
    if rets:
        call = "%s = %s" % (", ".join(rets), call)
    sel_start = sf.offs[first_ln - 1]
    sel_end_off = sf.offs[last_ln] if last_ln < len(sf.offs) else len(sf.text)
    trailing_nl = sf.text[sel_end_off - 1:sel_end_off] == "\n" if last_ln < len(sf.offs) else False
    call_text = body_indent + call + (nl if trailing_nl else "")
    ins_off = sf.offs[ins_ln - 1]
    if scope is tree:
        edits = [(sel_start, sel_end_off, func_text + call_text)]
    else:
        edits = [(ins_off, ins_off, func_text), (sel_start, sel_end_off, call_text)]
    nt = _apply_edits(sf.text, edits)
    return ({_rel(root, sf.path): nt} if nt != sf.text else {}), {}


def _inside_nested_def(st, target):
    for n in ast.walk(st):
        if n is not st and isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda,
                                          ast.ClassDef)):
            for m in ast.walk(n):
                if m is target:
                    return True
    return False


# ---- errors

def syntax_errors(path):
    text = _read_text(path)
    if text.startswith("﻿"):
        text = text[1:]
    try:
        compile(text, path, "exec", flags=ast.PyCF_ONLY_AST, dont_inherit=True)
        return []
    except SyntaxError as e:
        lines = text.split("\n")
        ln = e.lineno or 1
        col = max((e.offset or 1) - 1, 0)
        eln = getattr(e, "end_lineno", None) or ln
        ecol = getattr(e, "end_offset", None)
        ecol = (ecol - 1) if ecol else col
        if ln > len(lines):
            ln = len(lines)
        if eln > len(lines):
            eln = len(lines)
        if ln >= 1:
            col = min(col, len(lines[ln - 1]))
        if eln >= 1:
            ecol = min(max(ecol, 0), len(lines[eln - 1]))
        if (eln, ecol) < (ln, col):
            eln, ecol = ln, col
        return [{"line": ln, "column": col, "until_line": eln, "until_column": ecol,
                 "message": e.msg or "invalid syntax"}]
    except ValueError as e:
        return [{"line": 1, "column": 0, "until_line": 1, "until_column": 0,
                 "message": str(e)}]


# ---- CLI

def _format_diff(root, changed, renames):
    out = []
    inv = {v: k for k, v in renames.items()}
    for old, new in sorted(renames.items()):
        out.append("rename from %s\nrename to %s\n" % (old, new))
    for rel in sorted(changed):
        old_rel = rel
        for o, n in renames.items():
            if rel == n or rel.startswith(n + "/"):
                old_rel = o + rel[len(n):]
        old_path = os.path.join(root, old_rel)
        try:
            old_text = _read_text(old_path)
        except SithError:
            old_text = ""
        new_text = changed[rel]
        d = difflib.unified_diff(old_text.splitlines(True), new_text.splitlines(True),
                                 "a/" + old_rel, "b/" + rel)
        for ln in d:
            out.append(ln if ln.endswith("\n") else ln + "\n\\ No newline at end of file\n")
    del inv
    return "".join(out)


def main_refactor(cmd, argv):
    argv = list(argv)
    diff = "--diff" in argv
    argv = [a for a in argv if a != "--diff"]
    try:
        if cmd == "errors":
            if len(argv) != 2:
                sys.stderr.write("usage: sith.py errors <file>\n")
                return 1
            return _emit("errors", syntax_errors(argv[1]))
        new_name = _pop_option(argv, "--new-name")
        until = _pop_option(argv, "--until")
        name = _pop_option(argv, "--name")
        if len(argv) != 4:
            sys.stderr.write("usage: sith.py %s <file> <line> <col> ...\n" % cmd)
            return 1
        try:
            line = int(argv[2])
            col = int(argv[3])
        except ValueError:
            sys.stderr.write("error: line and column must be integers\n")
            return 1
        path = argv[1]
        if not os.path.isfile(path):
            raise SithError("file not found: %s" % path)
        with contextlib.redirect_stdout(io.StringIO()):
            if cmd == "rename":
                changed, renames = do_rename(path, line, col, new_name)
            elif cmd == "inline":
                changed, renames = do_inline(path, line, col)
            elif cmd == "extract-variable":
                if until is None:
                    raise RefactorError("missing --until")
                changed, renames = do_extract_variable(path, line, col, until, name)
            else:
                if until is None:
                    raise RefactorError("missing --until")
                changed, renames = do_extract_function(path, line, col, until, name)
        root = PROJECT_ROOT[0]
        if diff:
            sys.stdout.write(_format_diff(root, changed, renames))
            return 0
        sys.stdout.write(json.dumps({"changed_files": changed, "renames": renames},
                                    separators=(",", ":")) + "\n")
        return 0
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1


# --------------------------------------------------------------------------- environments

_ENV_SCRIPT = (
    "import sys, json, platform\n"
    "print(json.dumps({'version': platform.python_version(),"
    " 'prefix': sys.prefix,"
    " 'is_virtualenv': bool(sys.prefix != getattr(sys, 'base_prefix', sys.prefix)"
    " or hasattr(sys, 'real_prefix')),"
    " 'sys_path': [p for p in sys.path if isinstance(p, str)]}))\n"
)


def probe_python(exe, timeout=20):
    """Run `exe` to collect environment info; None if it is not a usable Python."""
    if not exe or not os.path.isfile(exe) or not os.access(exe, os.X_OK):
        return None
    import subprocess
    try:
        proc = subprocess.run([exe, "-I", "-c", _ENV_SCRIPT], capture_output=True,
                              text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    try:
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        data = json.loads(lines[-1])
    except Exception:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("version"), str):
        return None
    return {
        "executable": os.path.abspath(exe),
        "version": data["version"],
        "is_virtualenv": bool(data.get("is_virtualenv")),
        "prefix": data.get("prefix", ""),
        "sys_path": list(data.get("sys_path") or []),
    }


_PY_NAME_RE = _re.compile(r"^python(\d+(\.\d+)?)?(\.exe)?$")


def _version_key(v):
    nums = [int(x) for x in _re.findall(r"\d+", v)[:3]]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def _env_entry(info):
    return {"executable": info["executable"], "version": info["version"],
            "is_virtualenv": info["is_virtualenv"]}


def _sorted_envs(candidates, only_venv=False):
    seen = set()
    out = []
    for exe in candidates:
        try:
            real = os.path.realpath(exe)
        except Exception:
            continue
        if real in seen:
            continue
        info = probe_python(exe)
        if info is None:
            continue
        if only_venv and not info["is_virtualenv"]:
            continue
        seen.add(real)
        out.append(_env_entry(info))
    out.sort(key=lambda e: (tuple(-x for x in _version_key(e["version"])), e["executable"]))
    return out


def _venv_python(d):
    for rel in (("bin", "python"), ("Scripts", "python.exe"), ("bin", "python3")):
        p = os.path.join(d, *rel)
        if os.path.isfile(p):
            return os.path.abspath(p)
    return None


def env_list():
    cands = []
    if sys.executable:
        cands.append(sys.executable)
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d or not os.path.isdir(d):
            continue
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            if _PY_NAME_RE.match(n):
                p = os.path.join(d, n)
                if os.path.isfile(p) and os.access(p, os.X_OK):
                    cands.append(os.path.abspath(p))
    return _sorted_envs(cands)


def env_find_virtualenvs(path=None):
    cands = []

    def scan_children(base):
        try:
            names = sorted(os.listdir(base))
        except OSError:
            return
        for n in names:
            d = os.path.join(base, n)
            if os.path.isdir(d):
                exe = _venv_python(d)
                if exe:
                    cands.append(exe)

    if path:
        scan_children(os.path.abspath(path))
    scan_children(os.path.join(os.path.expanduser("~"), ".virtualenvs"))
    dirs = [os.getcwd()]
    if PROJECT_ROOT[0] and PROJECT_ROOT[0] not in dirs:
        dirs.append(PROJECT_ROOT[0])
    for d in dirs:
        for n in (".venv", "venv"):
            exe = _venv_python(os.path.join(d, n))
            if exe:
                cands.append(exe)
    return _sorted_envs(cands, only_venv=True)


def env_info(exe=None):
    if exe is None:
        import shutil
        exe = shutil.which("python3")
        info = probe_python(exe) if exe else None
        if info is None:
            exe = sys.executable
            info = probe_python(exe)
    else:
        info = probe_python(os.path.abspath(exe))
    if info is None:
        raise SithError("not a valid Python executable: %s" % exe)
    return info


def main_env(argv):
    sub = argv[1] if len(argv) > 1 else None
    rest = argv[2:]
    try:
        if sub == "list" and not rest:
            return _emit("environments", env_list())
        if sub == "find-virtualenvs":
            path = _pop_option(rest, "--path")
            if rest:
                sys.stderr.write("usage: sith.py env find-virtualenvs [--path <dir>]\n")
                return 1
            return _emit("environments", env_find_virtualenvs(path))
        if sub == "info" and len(rest) <= 1:
            info = env_info(rest[0] if rest else None)
            sys.stdout.write(json.dumps(info, separators=(",", ":")) + "\n")
            return 0
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    sys.stderr.write("usage: sith.py env list | find-virtualenvs [--path <dir>] | "
                     "info [<executable>]\n")
    return 1


# --------------------------------------------------------------------------- project config


def _split_paths(v):
    return [p for p in v.split(",") if p != ""]


def main_project(argv):
    if len(argv) < 2 or argv[1] != "init":
        sys.stderr.write("usage: sith.py project init [<dir>] [--environment <exe>] "
                         "[--sys-path <p,...>] [--added-sys-path <p,...>]\n")
        return 1
    rest = argv[2:]
    updates = {}
    for opt, key in (("--environment", "environment_path"), ("--sys-path", "sys_path"),
                     ("--added-sys-path", "added_sys_path")):
        if opt in rest:
            i = rest.index(opt)
            if i + 1 >= len(rest):
                sys.stderr.write("error: %s requires a value\n" % opt)
                return 1
            val = rest[i + 1]
            del rest[i:i + 2]
            updates[key] = val if key == "environment_path" else _split_paths(val)
    if len(rest) > 1 or any(r.startswith("--") for r in rest):
        sys.stderr.write("error: unexpected arguments: %s\n" % " ".join(rest))
        return 1
    d = os.path.abspath(rest[0]) if rest else (PROJECT_ROOT[0] or os.getcwd())
    if os.path.exists(d) and not os.path.isdir(d):
        sys.stderr.write("error: not a directory: %s\n" % d)
        return 1
    cfg_dir = os.path.join(d, ".sith")
    cfg_path = os.path.join(cfg_dir, "project.json")
    cfg = {}
    if os.path.isfile(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg = data
        except Exception:
            cfg = {}
    defaults = {"environment_path": "", "sys_path": [], "added_sys_path": [],
                "smart_sys_path": True}
    for k, v in defaults.items():
        cfg.setdefault(k, v)
    cfg.update(updates)
    try:
        os.makedirs(cfg_dir, exist_ok=True)
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")
    except OSError as e:
        sys.stderr.write("error: cannot write config: %s\n" % e)
        return 1
    sys.stdout.write(json.dumps({"project": cfg, "path": cfg_path},
                                separators=(",", ":")) + "\n")
    return 0


# --------------------------------------------------------------------------- context


def scope_context(path, line, col):
    lines = read_source(path)
    if line < 1 or line > len(lines):
        raise SithError("line out of range: %d" % line)
    if col < 0 or col > len(lines[line - 1]):
        raise SithError("column out of range: %d" % col)
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        tree = tolerant_parse(lines)
    out = []
    body = tree.body
    while True:
        found = None
        for node in body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            first = min([node.lineno] + [d.lineno for d in node.decorator_list])
            end = getattr(node, "end_lineno", None) or node.lineno
            if first <= line <= end:
                if line == node.lineno and col <= node.col_offset:
                    continue
                found = node
                break
        if found is None:
            for node in body:
                for sub in _stmt_child_bodies(node):
                    if sub and sub[0].lineno <= line <= (getattr(sub[-1], "end_lineno", None)
                                                         or sub[-1].lineno):
                        found = ("body", sub)
                        break
                if found is not None:
                    break
            if found is None:
                break
            body = found[1]
            continue
        lno, c = found.lineno, found.col_offset
        out.append({"name": found.name,
                    "type": "class" if isinstance(found, ast.ClassDef) else "function",
                    "line": lno, "column": _char_col(lines[lno - 1], c)
                    if lno - 1 < len(lines) else c})
        body = found.body
    return out


def _stmt_child_bodies(node):
    """Statement lists nested in compound (non-def) statements."""
    out = []
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return out
    for field in ("body", "orelse", "finalbody"):
        v = getattr(node, field, None)
        if isinstance(v, list) and v and isinstance(v[0], ast.stmt):
            out.append(v)
    for h in getattr(node, "handlers", []) or []:
        out.append(h.body)
    for c in getattr(node, "cases", []) or []:
        out.append(c.body)
    return out


# --------------------------------------------------------------------------- main


def _extract_globals(argv):
    """Strip global flags (--setting, --interpreter, --namespaces). Returns argv or exits."""
    out = []
    interp = False
    ns_path = None
    have_ns = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--setting":
            if i + 1 >= len(argv):
                raise SithError("--setting requires key=value")
            kv = argv[i + 1]
            if "=" not in kv:
                raise SithError("invalid setting: %s" % kv)
            k, v = kv.split("=", 1)
            k = k.strip()
            if k not in SETTING_DEFAULTS:
                raise SithError("unknown setting: %s" % k)
            try:
                CLI_SETTINGS[k] = parse_bool(v)
            except ValueError:
                raise SithError("invalid value for %s: %s" % (k, v))
            i += 2
            continue
        if a.startswith("--setting="):
            argv = argv[:i] + ["--setting", a[len("--setting="):]] + argv[i + 1:]
            continue
        if a == "--interpreter":
            interp = True
            i += 1
            continue
        if a == "--namespaces":
            if i + 1 >= len(argv):
                raise SithError("--namespaces requires a file")
            have_ns = True
            ns_path = argv[i + 1]
            i += 2
            continue
        out.append(a)
        i += 1
    if have_ns and not interp:
        raise SithError("--namespaces requires --interpreter")
    if have_ns:
        load_namespaces(ns_path)
    return out


def load_namespaces(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except OSError as e:
        raise SithError("cannot read namespaces file: %s" % e)
    except ValueError as e:
        raise SithError("invalid namespaces JSON: %s" % e)
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise SithError("namespaces file must contain a JSON array of objects")
    for ns in data:
        if not isinstance(ns, dict):
            raise SithError("each namespace must be a JSON object")
        for k, v in ns.items():
            if k not in NAMESPACES:
                NAMESPACES[k] = v if isinstance(v, dict) else {}


def main(argv):
    argv = list(argv)
    try:
        argv = _extract_globals(argv)
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    follow = "--follow-imports" in argv
    argv = [a for a in argv if a != "--follow-imports"]
    if "--project" in argv:
        i = argv.index("--project")
        if i + 1 < len(argv):
            PROJECT_ROOT[0] = os.path.abspath(argv[i + 1])
            del argv[i:i + 2]
        else:
            del argv[i]
    if argv and argv[0] == "env":
        return main_env(argv)
    if argv and argv[0] == "project":
        return main_project(argv)
    if argv and argv[0] == "context":
        if len(argv) != 4:
            sys.stderr.write("usage: sith.py context <file> <line> <col> [--project <dir>]\n")
            return 1
        try:
            line, col = int(argv[2]), int(argv[3])
        except ValueError:
            sys.stderr.write("error: line and column must be integers\n")
            return 1
        try:
            return _emit("context", scope_context(argv[1], line, col))
        except SithError as e:
            sys.stderr.write("error: %s\n" % e)
            return 1
    if argv and argv[0] in ("rename", "inline", "extract-variable", "extract-function",
                            "errors"):
        return main_refactor(argv[0], argv)
    if argv and argv[0] in ("signatures", "references", "search", "names"):
        return main_new(argv[0], argv)
    if argv and argv[0] in ("infer", "goto"):
        if len(argv) != 4:
            sys.stderr.write("usage: sith.py %s <file> <line> <col>\n" % argv[0])
            return 1
        try:
            line = int(argv[2])
            col = int(argv[3])
        except ValueError:
            sys.stderr.write("error: line and column must be integers\n")
            return 1
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                defs = navigate(argv[0], argv[1], line, col, follow)
        except SithError as e:
            sys.stderr.write("error: %s\n" % e)
            return 1
        if defs is None:
            sys.stderr.write("error: cursor is not on a name\n")
            return 1
        out = {"definitions": sort_defs(defs)}
        sys.stdout.write(json.dumps(out, separators=(",", ":")) + "\n")
        return 0
    return main_complete(argv)


def main_complete(argv):
    args = [a for a in argv if a != "--fuzzy"]
    fuzzy = len(args) != len(argv)
    if len(args) != 4 or args[0] != "complete":
        sys.stderr.write("usage: sith.py complete <file> <line> <col> [--fuzzy]\n")
        return 1
    try:
        line = int(args[2])
        col = int(args[3])
    except ValueError:
        sys.stderr.write("error: line and column must be integers\n")
        return 1
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            comps = complete(args[1], line, col, fuzzy)
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    sys.stdout.write(json.dumps({"completions": comps}, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
