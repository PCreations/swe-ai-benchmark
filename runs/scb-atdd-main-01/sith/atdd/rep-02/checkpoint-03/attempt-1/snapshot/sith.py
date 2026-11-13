"""sith - a small static Python code-completion tool.

Usage:
    python sith.py complete <file> <line> <col> [--fuzzy] [--project <dir>]
    python sith.py infer <file> <line> <col> [--project <dir>]
    python sith.py goto <file> <line> <col> [--follow-imports] [--project <dir>]
"""

import ast
import builtins
import contextlib
import importlib
import inspect
import io
import json
import keyword
import os
import re as _re
import sys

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


def is_class_val(v):
    return isinstance(v, AstClass) or (isinstance(v, RtVal) and inspect.isclass(v.obj))


def describe_val(name, v):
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
            return []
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
        return BUILTINS.names.get(name)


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
    """Locate module `full` in the project root: (kind, path) or None."""
    root = PROJECT_ROOT[0]
    if not root or not full:
        return None
    parts = full.split(".")
    if not all(_is_ident(p) for p in parts):
        return None
    p = os.path.join(root, *parts)
    init = os.path.join(p, "__init__.py")
    if os.path.isfile(init):
        return ("file", init)
    if os.path.isfile(p + ".py"):
        return ("file", p + ".py")
    if os.path.isdir(p):
        return ("ns", p)
    return None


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
    return mod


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
    return None, ([b] if b is not None else [])


def source_bindings(src, name, scope):
    if isinstance(src, (Binding, RtBinding, ValBinding)):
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
    n = name.lower()
    p = prefix.lower()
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
    names = set(list_dir_modules(PROJECT_ROOT[0])) if PROJECT_ROOT[0] else set()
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
        out.append({"name": n, "complete": n[plen:], "type": typ, "description": desc})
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


def main(argv):
    argv = list(argv)
    follow = "--follow-imports" in argv
    argv = [a for a in argv if a != "--follow-imports"]
    if "--project" in argv:
        i = argv.index("--project")
        if i + 1 < len(argv):
            PROJECT_ROOT[0] = os.path.abspath(argv[i + 1])
            del argv[i:i + 2]
        else:
            del argv[i]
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
