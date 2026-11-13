#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool (completions)."""

import argparse
import ast
import builtins
import contextlib
import importlib
import inspect
import io
import json
import keyword
import os
import sys

KEYWORDS = list(keyword.kwlist)
KEYWORD_SET = set(KEYWORDS)


class SithError(Exception):
    pass


# ---------------------------------------------------------------------------
# Values produced by inference
# ---------------------------------------------------------------------------

class RealObj:
    """A real (imported) Python object."""

    def __init__(self, obj):
        self.obj = obj


class LocalModule:
    def __init__(self, analyzer):
        self.analyzer = analyzer


class LocalClass:
    def __init__(self, analyzer, node, scope):
        self.analyzer = analyzer
        self.node = node
        self.scope = scope  # enclosing scope (where the class is defined)

    @property
    def name(self):
        return self.node.name


class LocalFunction:
    def __init__(self, analyzer, node, scope):
        self.analyzer = analyzer
        self.node = node
        self.scope = scope


class Instance:
    def __init__(self, cls):
        self.cls = cls  # LocalClass or RealObj(type)

    @property
    def type_name(self):
        if isinstance(self.cls, LocalClass):
            return self.cls.name
        return getattr(self.cls.obj, "__name__", "object")


def is_class_value(v):
    return isinstance(v, LocalClass) or (isinstance(v, RealObj) and inspect.isclass(v.obj))


# ---------------------------------------------------------------------------
# Bindings and scopes
# ---------------------------------------------------------------------------

class Binding:
    __slots__ = ("name", "kind", "lineno", "node", "scope", "extra")

    def __init__(self, name, kind, lineno, node, scope, extra=None):
        self.name = name
        self.kind = kind
        self.lineno = lineno
        self.node = node
        self.scope = scope
        self.extra = extra


class Scope:
    def __init__(self, analyzer, node, parent, kind):
        self.analyzer = analyzer
        self.node = node
        self.parent = parent
        self.kind = kind  # 'module', 'function', 'class'
        self.bindings = {}

    def add(self, binding):
        self.bindings.setdefault(binding.name, []).append(binding)

    def find(self, name, line=None):
        lst = self.bindings.get(name)
        if not lst:
            return None
        if line is None:
            return lst[-1]
        best = None
        for b in lst:
            if b.lineno <= line:
                best = b
        return best

    def visible(self, line=None):
        out = {}
        for name, lst in self.bindings.items():
            b = self.find(name, line)
            if b is not None:
                out[name] = b
        return out

    def chain(self):
        """Scopes consulted for a name lookup starting here, with filter flags."""
        result = [(self, True)]
        s = self.parent
        while s is not None:
            if s.kind == "class":
                s = s.parent
                continue
            result.append((s, s.kind == "module"))
            s = s.parent
        return result

    def lookup(self, name, line=None):
        for s, filt in self.chain():
            b = s.find(name, line if filt else None)
            if b is not None:
                return b
        if hasattr(builtins, name):
            return Binding(name, "real", 0, None, None, getattr(builtins, name))
        return None


# ---------------------------------------------------------------------------
# Tolerant parsing
# ---------------------------------------------------------------------------

def tolerant_parse(lines, cursor_line=None):
    """Parse a list of lines, blanking out offending lines until it parses."""
    lines = list(lines)
    for _ in range(len(lines) * 2 + 10):
        src = "\n".join(lines)
        try:
            return ast.parse(src)
        except SyntaxError as e:
            ln = e.lineno
            if ln is None or ln < 1 or ln > len(lines) or not lines[ln - 1].strip():
                # find the last non-blank line at or before ln and blank it
                idx = min(len(lines), ln or len(lines)) - 1
                while idx >= 0 and not lines[idx].strip():
                    idx -= 1
                if idx < 0:
                    break
                ln = idx + 1
            lines[ln - 1] = ""
        except (ValueError, RecursionError, MemoryError):
            break
    try:
        return ast.parse("")
    except SyntaxError:  # pragma: no cover
        return ast.Module(body=[], type_ignores=[])


# ---------------------------------------------------------------------------
# Analyzer: one per module source
# ---------------------------------------------------------------------------

_ANALYZERS = {}
_REAL_MODULES = {}


def import_real(name):
    if name in _REAL_MODULES:
        return _REAL_MODULES[name]
    mod = None
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            mod = importlib.import_module(name)
    except BaseException:
        mod = None
    _REAL_MODULES[name] = mod
    return mod


def analyzer_for_file(path):
    path = os.path.abspath(path)
    if path in _ANALYZERS:
        return _ANALYZERS[path]
    try:
        with open(path, "rb") as f:
            text = f.read().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        _ANALYZERS[path] = None
        return None
    a = Analyzer(text.split("\n"), path)
    _ANALYZERS[path] = a
    a.build()
    return a


class Analyzer:
    def __init__(self, lines, path, cursor_line=None):
        self.lines = [l.rstrip("\r") for l in lines]
        self.path = os.path.abspath(path)
        self.base_dir = os.path.dirname(self.path)
        self.cursor_line = cursor_line
        self.tree = None
        self.module_scope = None
        self.scopes = {}  # id(node) -> Scope
        self._inferring = set()

    # -- building ---------------------------------------------------------
    def build(self):
        self.tree = tolerant_parse(self.lines)
        self.module_scope = Scope(self, self.tree, None, "module")
        self.scopes[id(self.tree)] = self.module_scope
        self._collect(self.tree.body, self.module_scope)

    def scope_of(self, node, parent):
        key = id(node)
        if key in self.scopes:
            return self.scopes[key]
        if isinstance(node, ast.ClassDef):
            s = Scope(self, node, parent, "class")
            self.scopes[key] = s
            self._collect(node.body, s)
        else:
            s = Scope(self, node, parent, "function")
            self.scopes[key] = s
            args = node.args
            allargs = list(args.posonlyargs) + list(args.args)
            for i, a in enumerate(allargs):
                s.add(Binding(a.arg, "param", node.lineno, a, s, i))
            if args.vararg:
                s.add(Binding(args.vararg.arg, "param", node.lineno, args.vararg, s, -1))
            for a in args.kwonlyargs:
                s.add(Binding(a.arg, "param", node.lineno, a, s, -1))
            if args.kwarg:
                s.add(Binding(args.kwarg.arg, "param", node.lineno, args.kwarg, s, -1))
            self._collect(node.body, s)
        return s

    def _bind_target(self, target, value, scope, lineno, stmt):
        if isinstance(target, ast.Name):
            scope.add(Binding(target.id, "assign", lineno, stmt, scope, value))
        elif isinstance(target, (ast.Tuple, ast.List)):
            for e in target.elts:
                self._bind_target(e, None, scope, lineno, stmt)
        elif isinstance(target, ast.Starred):
            self._bind_target(target.value, None, scope, lineno, stmt)

    def _walrus(self, node, scope):
        for sub in ast.walk(node):
            if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                scope.add(Binding(sub.target.id, "assign", sub.lineno, sub, scope, sub.value))

    def _pattern(self, pat, scope, lineno):
        for sub in ast.walk(pat):
            name = None
            if isinstance(sub, ast.MatchAs) or isinstance(sub, ast.MatchStar):
                name = sub.name
            elif isinstance(sub, ast.MatchMapping):
                name = sub.rest
            if name:
                scope.add(Binding(name, "assign", lineno, sub, scope, None))

    def _collect(self, stmts, scope):
        for st in stmts:
            ln = st.lineno
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scope.add(Binding(st.name, "def", ln, st, scope))
            elif isinstance(st, ast.ClassDef):
                scope.add(Binding(st.name, "class", ln, st, scope))
            elif isinstance(st, ast.Assign):
                self._walrus(st.value, scope)
                for t in st.targets:
                    self._bind_target(t, st.value if isinstance(t, ast.Name) else None, scope, ln, st)
            elif isinstance(st, ast.AnnAssign):
                if st.value is not None:
                    self._walrus(st.value, scope)
                self._bind_target(st.target, st.value, scope, ln, st)
            elif isinstance(st, ast.AugAssign):
                if isinstance(st.target, ast.Name) and st.target.id not in scope.bindings:
                    scope.add(Binding(st.target.id, "assign", ln, st, scope, None))
            elif isinstance(st, (ast.For, ast.AsyncFor)):
                self._walrus(st.iter, scope)
                self._bind_target(st.target, None, scope, ln, st)
                self._collect(st.body, scope)
                self._collect(st.orelse, scope)
            elif isinstance(st, (ast.While, ast.If)):
                self._walrus(st.test, scope)
                self._collect(st.body, scope)
                self._collect(st.orelse, scope)
            elif isinstance(st, (ast.With, ast.AsyncWith)):
                for item in st.items:
                    if item.optional_vars is not None:
                        self._bind_target(item.optional_vars, None, scope, ln, st)
                self._collect(st.body, scope)
            elif isinstance(st, (ast.Try, getattr(ast, "TryStar", ast.Try))):
                self._collect(st.body, scope)
                for h in st.handlers:
                    if h.name:
                        scope.add(Binding(h.name, "assign", h.lineno, h, scope, None))
                    self._collect(h.body, scope)
                self._collect(st.orelse, scope)
                self._collect(st.finalbody, scope)
            elif isinstance(st, ast.Match):
                for case in st.cases:
                    self._pattern(case.pattern, scope, case.pattern.lineno)
                    self._collect(case.body, scope)
            elif isinstance(st, ast.Import):
                for al in st.names:
                    if al.asname:
                        scope.add(Binding(al.asname, "import", ln, st, scope, al.name))
                    else:
                        first = al.name.split(".")[0]
                        scope.add(Binding(first, "import", ln, st, scope, first))
            elif isinstance(st, ast.ImportFrom):
                modname = st.module or ""
                for al in st.names:
                    if al.name == "*":
                        self._star_import(modname, st.level, scope, ln, st)
                    else:
                        scope.add(Binding(al.asname or al.name, "from", ln, st, scope,
                                          (modname, al.name, st.level)))
            elif isinstance(st, (ast.Expr, ast.Return)) and st.value is not None:
                self._walrus(st.value, scope)

    def _star_import(self, modname, level, scope, ln, st):
        mod = self.resolve_module(modname, level)
        if mod is None:
            return
        for name, item in module_public_items(mod).items():
            if isinstance(item, Binding):
                scope.add(Binding(name, "alias", ln, st, scope, item))
            else:
                scope.add(Binding(name, "real", ln, st, scope, item))

    # -- module resolution -----------------------------------------------
    def local_module_path(self, modname, level=0):
        base = self.base_dir
        if level > 1:
            for _ in range(level - 1):
                base = os.path.dirname(base)
        parts = [p for p in modname.split(".") if p] if modname else []
        if not parts:
            if level:
                p = os.path.join(base, "__init__.py")
                return p if os.path.isfile(p) else None
            return None
        p = os.path.join(base, *parts)
        if os.path.isfile(p + ".py"):
            return p + ".py"
        if os.path.isfile(os.path.join(p, "__init__.py")):
            return os.path.join(p, "__init__.py")
        return None

    def resolve_module(self, modname, level=0):
        lp = self.local_module_path(modname, level)
        if lp is not None:
            if os.path.abspath(lp) == self.path:
                return LocalModule(self)
            a = analyzer_for_file(lp)
            if a is not None and a.module_scope is not None:
                return LocalModule(a)
            return None
        if level or not modname:
            return None
        mod = import_real(modname)
        return RealObj(mod) if mod is not None else None

    # -- inference --------------------------------------------------------
    def infer_binding(self, b):
        key = id(b)
        if key in self._inferring:
            return None
        self._inferring.add(key)
        try:
            return self._infer_binding(b)
        except RecursionError:
            return None
        finally:
            self._inferring.discard(key)

    def _infer_binding(self, b):
        k = b.kind
        if k == "def":
            return LocalFunction(self, b.node, b.scope)
        if k == "class":
            return LocalClass(self, b.node, b.scope)
        if k == "real":
            return RealObj(b.extra)
        if k == "alias":
            return b.extra.scope.analyzer.infer_binding(b.extra)
        if k == "import":
            return self.resolve_module(b.extra)
        if k == "from":
            modname, name, level = b.extra
            mod = self.resolve_module(modname, level)
            if mod is not None:
                v = get_attr(mod, name)
                if v is not None:
                    return v
            sub = (modname + "." + name) if modname else name
            return self.resolve_module(sub, level)
        if k == "assign":
            if b.extra is None:
                return None
            return self.infer_expr(b.extra, b.scope, b.lineno)
        if k == "param":
            # first parameter of a method -> instance of the class
            sc = b.scope
            if b.extra == 0 and sc.parent is not None and sc.parent.kind == "class":
                decos = [d.id for d in sc.node.decorator_list if isinstance(d, ast.Name)]
                cls = LocalClass(self, sc.parent.node, sc.parent.parent)
                if "staticmethod" in decos:
                    return None
                if "classmethod" in decos:
                    return cls
                return Instance(cls)
            return None
        return None

    def infer_expr(self, expr, scope, line):
        try:
            return self._infer_expr(expr, scope, line)
        except RecursionError:
            return None

    def _infer_expr(self, e, scope, line):
        if isinstance(e, ast.Constant):
            if e.value is None or e.value is Ellipsis:
                return RealObj(e.value)
            return Instance(RealObj(type(e.value)))
        if isinstance(e, (ast.List, ast.ListComp)):
            return Instance(RealObj(list))
        if isinstance(e, (ast.Dict, ast.DictComp)):
            return Instance(RealObj(dict))
        if isinstance(e, (ast.Set, ast.SetComp)):
            return Instance(RealObj(set))
        if isinstance(e, ast.Tuple):
            return Instance(RealObj(tuple))
        if isinstance(e, ast.JoinedStr):
            return Instance(RealObj(str))
        if isinstance(e, ast.Lambda):
            return RealObj(lambda: None)
        if isinstance(e, ast.Name):
            b = scope.lookup(e.id, line)
            if b is None:
                return None
            an = b.scope.analyzer if b.scope is not None else self
            return an.infer_binding(b)
        if isinstance(e, ast.Attribute):
            base = self._infer_expr(e.value, scope, line)
            if base is None:
                return None
            return get_attr(base, e.attr)
        if isinstance(e, ast.Call):
            f = self._infer_expr(e.func, scope, line)
            if f is None:
                return None
            if is_class_value(f):
                if isinstance(f, RealObj) and f.obj is type:
                    return None
                return Instance(f)
            return None
        if isinstance(e, ast.NamedExpr):
            return self._infer_expr(e.value, scope, line)
        return None

    # -- cursor scope -----------------------------------------------------
    def scope_at(self, line):
        scope = self.module_scope
        body = self.tree.body
        while True:
            found = None
            for st in self._iter_stmts(body):
                if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if st.body and st.body[0].lineno <= line <= (st.end_lineno or st.lineno) \
                            and st.lineno < line:
                        found = st
                        break
                    if st.body and st.lineno == line and st.body[0].lineno == line:
                        found = st
                        break
            if found is None:
                return scope
            scope = self.scope_of(found, scope)
            body = found.body

    def _iter_stmts(self, stmts):
        for st in stmts:
            yield st
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            for field in ("body", "orelse", "finalbody"):
                sub = getattr(st, field, None)
                if isinstance(sub, list):
                    yield from self._iter_stmts(sub)
            for h in getattr(st, "handlers", []) or []:
                yield from self._iter_stmts(h.body)
            for c in getattr(st, "cases", []) or []:
                yield from self._iter_stmts(c.body)


# ---------------------------------------------------------------------------
# Attribute access / listing
# ---------------------------------------------------------------------------

def safe_getattr(obj, name):
    try:
        return True, getattr(obj, name)
    except BaseException:
        return False, None


def module_public_items(mod):
    """Names exported by a star import: name -> Binding or real object."""
    out = {}
    if isinstance(mod, LocalModule):
        sc = mod.analyzer.module_scope
        allb = sc.find("__all__")
        names_all = None
        if allb is not None and allb.kind == "assign" and isinstance(allb.extra, (ast.List, ast.Tuple)):
            names_all = [e.value for e in allb.extra.elts
                         if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        for name, b in sc.visible().items():
            if names_all is not None:
                if name in names_all:
                    out[name] = b
            elif not name.startswith("_"):
                out[name] = b
        return out
    obj = mod.obj
    names_all = getattr(obj, "__all__", None)
    try:
        names_all = list(names_all) if names_all is not None else None
    except BaseException:
        names_all = None
    if names_all is None:
        names_all = [n for n in dir(obj) if not n.startswith("_")]
    for n in names_all:
        if not isinstance(n, str):
            continue
        ok, v = safe_getattr(obj, n)
        if ok:
            out[n] = v
    return out


def class_mro(cls, seen=None):
    """Yield LocalClass and RealObj(type) entries in an approximate MRO."""
    if seen is None:
        seen = set()
    key = id(cls.node)
    if key in seen:
        return []
    seen.add(key)
    out = [cls]
    real_bases = []
    for base in cls.node.bases:
        bv = cls.analyzer.infer_expr(base, cls.scope, cls.node.lineno)
        if isinstance(bv, LocalClass):
            for c in class_mro(bv, seen):
                if isinstance(c, LocalClass):
                    out.append(c)
                else:
                    real_bases.append(c)
        elif isinstance(bv, RealObj) and inspect.isclass(bv.obj):
            real_bases.append(bv)
    out.extend(real_bases)
    return out


def self_attr_bindings(cls):
    """Bindings for self.X = ... assignments in __init__."""
    out = {}
    csc = cls.analyzer.scope_of(cls.node, cls.scope)
    for st in cls.node.body:
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)) and st.name == "__init__":
            fsc = cls.analyzer.scope_of(st, csc)
            params = list(st.args.posonlyargs) + list(st.args.args)
            if not params:
                continue
            selfname = params[0].arg
            for sub in ast.walk(st):
                targets = []
                value = None
                if isinstance(sub, ast.Assign):
                    targets = sub.targets
                    value = sub.value
                elif isinstance(sub, (ast.AnnAssign, ast.AugAssign)):
                    targets = [sub.target]
                    value = sub.value if isinstance(sub, ast.AnnAssign) else None
                for t in targets:
                    elts = t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t]
                    for el in elts:
                        if (isinstance(el, ast.Attribute) and isinstance(el.value, ast.Name)
                                and el.value.id == selfname):
                            v = value if el is t else None
                            if el.attr not in out or v is not None:
                                out[el.attr] = Binding(el.attr, "assign", sub.lineno, sub, fsc, v)
    return out


def list_attrs(v):
    """Return dict name -> Binding or RealObj describing available attributes."""
    out = {}
    if isinstance(v, LocalModule):
        for name, b in v.analyzer.module_scope.visible().items():
            if not name.startswith("_"):
                out[name] = b
        return out
    if isinstance(v, RealObj) and inspect.ismodule(v.obj):
        for n in dir(v.obj):
            if n.startswith("_"):
                continue
            ok, val = safe_getattr(v.obj, n)
            if ok:
                out[n] = RealObj(val)
        return out
    if isinstance(v, (LocalClass, Instance)):
        cls = v if isinstance(v, LocalClass) else v.cls
        if isinstance(cls, LocalClass):
            mro = class_mro(cls)
            if not any(isinstance(c, RealObj) for c in mro):
                mro.append(RealObj(object))
            for c in reversed(mro):
                if isinstance(c, LocalClass):
                    if isinstance(v, Instance):
                        out.update(self_attr_bindings(c))
                    sc = c.analyzer.scope_of(c.node, c.scope)
                    out.update(sc.visible())
                else:
                    out.update(_real_dir(c.obj))
            return out
        return _real_dir(cls.obj)
    if isinstance(v, RealObj):
        return _real_dir(v.obj)
    return out


def _real_dir(obj):
    out = {}
    try:
        names = dir(obj)
    except BaseException:
        return out
    for n in names:
        ok, val = safe_getattr(obj, n)
        if ok:
            out[n] = RealObj(val)
    return out


def get_attr(v, name):
    if isinstance(v, LocalModule):
        b = v.analyzer.module_scope.find(name)
        if b is not None:
            return v.analyzer.infer_binding(b)
        p = v.analyzer.path
        if os.path.basename(p) == "__init__.py":
            sub = os.path.join(os.path.dirname(p), name)
            for cand in (sub + ".py", os.path.join(sub, "__init__.py")):
                if os.path.isfile(cand):
                    a = analyzer_for_file(cand)
                    return LocalModule(a) if a else None
        return None
    if isinstance(v, (LocalClass, Instance)):
        cls = v if isinstance(v, LocalClass) else v.cls
        if isinstance(cls, LocalClass):
            for c in class_mro(cls):
                if isinstance(c, LocalClass):
                    if isinstance(v, Instance):
                        sb = self_attr_bindings(c).get(name)
                        if sb is not None:
                            return c.analyzer.infer_binding(sb)
                    sc = c.analyzer.scope_of(c.node, c.scope)
                    b = sc.find(name)
                    if b is not None:
                        return c.analyzer.infer_binding(b)
                else:
                    ok, val = safe_getattr(c.obj, name)
                    if ok:
                        return RealObj(val)
            ok, val = safe_getattr(object, name)
            return RealObj(val) if ok else None
        ok, val = safe_getattr(cls.obj, name)
        return RealObj(val) if ok else None
    if isinstance(v, RealObj):
        ok, val = safe_getattr(v.obj, name)
        if ok:
            return RealObj(val)
        if inspect.ismodule(v.obj):
            mod = import_real(v.obj.__name__ + "." + name)
            return RealObj(mod) if mod is not None else None
    return None


# ---------------------------------------------------------------------------
# Describing completions
# ---------------------------------------------------------------------------

def describe_value(name, v):
    if isinstance(v, LocalModule):
        return "module", "module " + name
    if isinstance(v, LocalClass):
        return "class", "class " + name
    if isinstance(v, LocalFunction):
        return "function", "def %s(...)" % name
    if isinstance(v, Instance):
        return "instance", "instance of " + v.type_name
    if isinstance(v, RealObj):
        o = v.obj
        if inspect.ismodule(o):
            return "module", "module " + name
        if inspect.isclass(o):
            return "class", "class " + name
        if callable(o):
            return "function", "def %s(...)" % name
        return "instance", "instance of " + type(o).__name__
    return "statement", "statement"


def describe(name, item):
    if isinstance(item, Binding):
        an = item.scope.analyzer if item.scope is not None else None
        if item.kind == "param":
            return "param", "param " + name
        if item.kind == "real":
            return describe_value(name, RealObj(item.extra))
        v = an.infer_binding(item) if an is not None else None
        if item.kind == "import":
            return "module", "module " + name
        if v is None:
            return "statement", "statement"
        return describe_value(name, v)
    return describe_value(name, item)


# ---------------------------------------------------------------------------
# Matching / ordering
# ---------------------------------------------------------------------------

def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    n = name.lower()
    p = prefix.lower()
    if not fuzzy:
        return n.startswith(p)
    it = iter(n)
    return all(ch in it for ch in p)


def sort_key(entry):
    name = entry["name"]
    if entry["type"] == "keyword":
        group = 3
    elif name.startswith("__") and name.endswith("__"):
        group = 2
    elif name.startswith("_"):
        group = 1
    else:
        group = 0
    return (group, name.lower(), name)


# ---------------------------------------------------------------------------
# Completion driver
# ---------------------------------------------------------------------------

def _is_ident_char(ch):
    return ch.isalnum() or ch == "_"


PRIMARY_NODES = (ast.Name, ast.Attribute, ast.Call, ast.Subscript, ast.Constant, ast.List,
                 ast.Dict, ast.Set, ast.Tuple, ast.JoinedStr, ast.ListComp, ast.DictComp,
                 ast.SetComp)


def parse_receiver(text):
    """Find the longest suffix of text that is a primary expression."""
    for i in range(len(text)):
        if i > 0 and _is_ident_char(text[i - 1]) and _is_ident_char(text[i]):
            continue
        frag = text[i:].strip()
        if not frag:
            break
        try:
            node = ast.parse(frag, mode="eval").body
        except (SyntaxError, ValueError):
            continue
        if isinstance(node, PRIMARY_NODES):
            return node
    return None


def in_string_or_comment(line_text):
    """Rough check whether the end of line_text is inside a string or comment."""
    quote = None
    i = 0
    n = len(line_text)
    while i < n:
        ch = line_text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if line_text.startswith(quote, i):
                i += len(quote)
                quote = None
                continue
        else:
            if ch == "#":
                return True
            if ch in "'\"":
                q3 = line_text[i:i + 3]
                quote = q3 if q3 in ("'''", '"""') else ch
                i += len(quote)
                continue
        i += 1
    return quote is not None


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
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SithError("file is not valid UTF-8: %s" % path)
    if text.startswith("﻿"):
        text = text[1:]
    lines = [l.rstrip("\r") for l in text.split("\n")]
    if line < 1 or line > len(lines):
        raise SithError("line out of range: %d" % line)
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise SithError("column out of range: %d" % col)

    before = cur[:col]
    if in_string_or_comment(before):
        return []
    j = col
    while j > 0 and _is_ident_char(before[j - 1]):
        j -= 1
    prefix = before[j:]
    attr_ctx = j > 0 and before[j - 1] == "."

    # Replace the cursor line by a placeholder so the rest parses cleanly.
    stripped = cur.lstrip()
    indent = cur[: len(cur) - len(stripped)] if stripped else before
    mod_lines = list(lines)
    mod_lines[line - 1] = indent + "pass"
    an = Analyzer(mod_lines, path, line)
    _ANALYZERS[an.path] = an
    an.build()
    scope = an.scope_at(line)

    results = {}
    if attr_ctx:
        recv_text = before[: j - 1]
        node = parse_receiver(recv_text)
        if node is None:
            return []
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, complex)) \
                and not recv_text.rstrip().endswith(")"):
            # "1." is a float literal being typed; no completions
            if recv_text and recv_text[-1].isdigit():
                return []
        value = an.infer_expr(node, scope, line)
        if value is None:
            return []
        for name, item in list_attrs(value).items():
            if matches(name, prefix, fuzzy):
                results[name] = item
        entries = []
        for name, item in results.items():
            t, d = describe(name, item)
            entries.append(_entry(name, prefix, t, d))
        entries.sort(key=sort_key)
        return entries

    if prefix and prefix[0].isdigit():
        return []
    visible = {}
    for s, filt in scope.chain():
        for name, b in s.visible(line if filt else None).items():
            visible.setdefault(name, b)
    entries = []
    for name, b in visible.items():
        if name in KEYWORD_SET or not matches(name, prefix, fuzzy):
            continue
        t, d = describe(name, b)
        entries.append(_entry(name, prefix, t, d))
    for name in dir(builtins):
        if name in visible or name in KEYWORD_SET or not matches(name, prefix, fuzzy):
            continue
        t, d = describe_value(name, RealObj(getattr(builtins, name)))
        entries.append(_entry(name, prefix, t, d))
    for kw in KEYWORDS:
        if matches(kw, prefix, fuzzy):
            entries.append(_entry(kw, prefix, "keyword", kw))
    entries.sort(key=sort_key)
    return entries


def _entry(name, prefix, t, d):
    return {"name": name, "complete": name[len(prefix):], "type": t, "description": d}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sith")
    sub = parser.add_subparsers(dest="command")
    pc = sub.add_parser("complete")
    pc.add_argument("file")
    pc.add_argument("line", type=int)
    pc.add_argument("col", type=int)
    pc.add_argument("--fuzzy", action="store_true")
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return 1 if e.code else 0
    if args.command != "complete":
        print("usage: sith.py complete <file> <line> <col> [--fuzzy]", file=sys.stderr)
        return 1
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
    try:
        comps = complete(args.file, args.line, args.col, args.fuzzy)
    except SithError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    out = json.dumps({"completions": comps}, separators=(",", ":"), ensure_ascii=False)
    sys.stdout.buffer.write((out + "\n").encode("utf-8"))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
