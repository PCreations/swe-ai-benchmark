#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool (completion, infer, goto)."""

import argparse
import ast
import builtins
import contextlib
import importlib
import inspect
import io
import json
import keyword
import operator
import os
import re
import sys

KEYWORDS = list(keyword.kwlist)
KEYWORD_SET = set(KEYWORDS)
BIG = 1 << 30
MAX_CALL_DEPTH = 12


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


class NamespacePkg:
    """A directory without __init__.py used as a (namespace) package."""

    def __init__(self, path):
        self.path = os.path.abspath(path)


PROJECT = {"root": None}
SETTINGS = {"case_insensitive": True, "dynamic_params": True, "smart_sys_path": True,
            "add_bracket": False}
CONFIG = {"environment_path": "", "sys_path": [], "added_sys_path": []}
NAMESPACES = []  # list of dicts: name -> runtime description


def search_roots(path=None):
    """Directories used for absolute import resolution, in priority order."""
    roots = []
    explicit = [p for p in CONFIG.get("sys_path") or [] if isinstance(p, str) and p]
    if explicit:
        roots += explicit
    elif SETTINGS["smart_sys_path"]:
        roots.append(project_root(path))
    roots += [p for p in CONFIG.get("added_sys_path") or [] if isinstance(p, str) and p]
    out = []
    for r in roots:
        r = os.path.abspath(r)
        if r not in out:
            out.append(r)
    return out


def namespace_lookup(name):
    for ns in NAMESPACES:
        if name in ns:
            return ns[name]
    return None


def project_root(path=None):
    if PROJECT["root"] is not None:
        return PROJECT["root"]
    return os.path.dirname(os.path.abspath(path)) if path else os.getcwd()


def _within(path, root):
    try:
        r = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    except ValueError:
        return False
    return r != ".." and not r.startswith(".." + os.sep)


def find_local(base, parts):
    """Locate module `parts` under directory `base`: a file path, NamespacePkg, or None."""
    d = base
    for i, part in enumerate(parts):
        p = os.path.join(d, part)
        last = i == len(parts) - 1
        init = os.path.join(p, "__init__.py")
        if os.path.isfile(init):
            if last:
                return init
            d = p
            continue
        if last and os.path.isfile(p + ".py"):
            return p + ".py"
        if os.path.isdir(p) and part.isidentifier():
            if last:
                return NamespacePkg(p)
            d = p
            continue
        return None
    return None


_STDLIB = set(getattr(sys, "stdlib_module_names", ())) | set(sys.builtin_module_names)


def is_stdlib(name):
    return name in _STDLIB


def _list_dir_modules(d):
    out = []
    try:
        entries = sorted(os.listdir(d))
    except OSError:
        return out
    for e in entries:
        p = os.path.join(d, e)
        if e.endswith(".py") and os.path.isfile(p):
            stem = e[:-3]
            if stem.isidentifier() and stem != "__init__":
                out.append(stem)
        elif e.isidentifier() and os.path.isdir(p) and e != "__pycache__":
            if os.path.isfile(os.path.join(p, "__init__.py")):
                out.append(e)
            else:
                try:
                    if any(x.endswith(".py") or os.path.isdir(os.path.join(p, x))
                           for x in os.listdir(p)):
                        out.append(e)
                except OSError:
                    pass
    return out


def package_dir(v):
    if isinstance(v, NamespacePkg):
        return v.path
    if isinstance(v, LocalModule) and os.path.basename(v.analyzer.path) == "__init__.py":
        return os.path.dirname(v.analyzer.path)
    return None


def submodule_names(v):
    d = package_dir(v)
    if d is not None:
        return _list_dir_modules(d)
    if isinstance(v, RealObj) and inspect.ismodule(v.obj) and hasattr(v.obj, "__path__"):
        try:
            import pkgutil
            return sorted({m.name for m in pkgutil.iter_modules(list(v.obj.__path__))})
        except Exception:
            return []
    return []


def submodule(v, name):
    d = package_dir(v)
    if d is not None:
        r = find_local(d, [name])
        if r is None:
            return None
        if isinstance(r, NamespacePkg):
            return r
        a = analyzer_for_file(r)
        return LocalModule(a) if a is not None else None
    if isinstance(v, RealObj) and inspect.ismodule(v.obj):
        mod = import_real(v.obj.__name__ + "." + name)
        return RealObj(mod) if mod is not None else None
    return None


class LocalClass:
    def __init__(self, analyzer, node, scope):
        self.analyzer = analyzer
        self.node = node
        self.scope = scope  # enclosing scope (where the class is defined)

    @property
    def name(self):
        return self.node.name


class LocalFunction:
    def __init__(self, analyzer, node, scope, bound=False):
        self.analyzer = analyzer
        self.node = node
        self.scope = scope
        self.bound = bound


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


def value_key(v):
    if isinstance(v, LocalClass):
        return ("c", id(v.node))
    if isinstance(v, Instance):
        return ("i",) + value_key(v.cls)
    if isinstance(v, LocalFunction):
        return ("f", id(v.node), v.bound)
    if isinstance(v, LocalModule):
        return ("m", v.analyzer.path)
    if isinstance(v, NamespacePkg):
        return ("n", v.path)
    if isinstance(v, RealObj):
        return ("r", id(v.obj))
    return ("?", id(v))


def unique(values):
    out = []
    seen = set()
    for v in values:
        if v is None:
            continue
        k = value_key(v)
        if k in seen:
            continue
        seen.add(k)
        out.append(v)
    return out


# ---------------------------------------------------------------------------
# Bindings and scopes
# ---------------------------------------------------------------------------

class Binding:
    __slots__ = ("name", "kind", "lineno", "node", "scope", "extra", "pos", "path", "tnode", "ann")

    def __init__(self, name, kind, lineno, node, scope, extra=None, pos=None, path=(),
                 tnode=None, ann=None):
        self.name = name
        self.kind = kind
        self.lineno = lineno
        self.node = node
        self.scope = scope
        self.extra = extra
        self.pos = pos if pos is not None else (lineno, 0)
        self.path = path
        self.tnode = tnode
        self.ann = ann


def norm_pos(pos):
    if pos is None:
        return (BIG, BIG)
    if isinstance(pos, int):
        return (pos, BIG)
    return pos


def _diverges(p, q):
    d = dict(p)
    for k, br in q:
        if k in d and d[k] != br:
            return True
    return False


def _is_prefix(p, q):
    return len(p) <= len(q) and tuple(q[:len(p)]) == tuple(p)


def stmt_branches(st):
    """(key, branch, stmts) for the sub-blocks of a compound statement."""
    i = id(st)
    if isinstance(st, ast.If):
        return [((i, "i"), 0, st.body), ((i, "i"), 1, st.orelse)]
    if isinstance(st, (ast.For, ast.AsyncFor, ast.While)):
        return [((i, "b"), 0, st.body), ((i, "e"), 0, st.orelse)]
    if isinstance(st, (ast.With, ast.AsyncWith)):
        return [(None, 0, st.body)]
    if isinstance(st, (ast.Try, getattr(ast, "TryStar", ast.Try))):
        out = [((i, "t"), 0, st.body)]
        for n, h in enumerate(st.handlers):
            out.append(((i, "t"), n + 1, h.body))
        out.append(((i, "t"), 0, st.orelse))
        out.append((None, 0, st.finalbody))
        return out
    if isinstance(st, ast.Match):
        return [((i, "m"), n, c.body) for n, c in enumerate(st.cases)]
    return []


def branch_path(stmts, line):
    """Enclosing conditional blocks of `line`: list of (stmt, key, branch)."""
    res = []
    while True:
        found = False
        for st in stmts:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if not (st.lineno <= line <= (st.end_lineno or st.lineno)):
                continue
            for key, br, sub in stmt_branches(st):
                if sub and sub[0].lineno <= line <= (sub[-1].end_lineno or sub[-1].lineno):
                    if key is not None:
                        res.append((st, key, br))
                    stmts = sub
                    found = True
                    break
            break
        if not found:
            return res


class Scope:
    def __init__(self, analyzer, node, parent, kind):
        self.analyzer = analyzer
        self.node = node
        self.parent = parent
        self.kind = kind  # 'module', 'function', 'class'
        self.bindings = {}

    def add(self, binding):
        self.bindings.setdefault(binding.name, []).append(binding)

    def cursor_path(self, pos):
        if pos is None:
            return ()
        line = norm_pos(pos)[0]
        if line >= BIG:
            return ()
        return tuple((k, br) for _, k, br in branch_path(self.node.body, line))

    def reaching(self, name, pos=None):
        """All bindings of `name` that may reach position `pos`."""
        lst = self.bindings.get(name)
        if not lst:
            return []
        p = norm_pos(pos)
        cpath = self.cursor_path(pos)
        current = []
        for b in lst:
            if b.pos > p:
                continue
            if cpath and _diverges(b.path, cpath):
                continue
            current = [c for c in current if not _is_prefix(b.path, c.path)]
            current.append(b)
        return current

    def find(self, name, line=None):
        r = self.reaching(name, line)
        return r[-1] if r else None

    def visible(self, line=None):
        out = {}
        for name in self.bindings:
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

    def lookup_all(self, name, pos=None):
        first = True
        for s, _ in self.chain():
            if first:
                bs = s.reaching(name, pos)
            elif s.kind == "module" and self.kind == "class":
                bs = s.reaching(name, norm_pos(pos)[0])
            else:
                bs = s.reaching(name, None)
            first = False
            if bs:
                return bs
        if hasattr(builtins, name):
            return [Binding(name, "real", 0, None, None, getattr(builtins, name))]
        return []

    def lookup(self, name, line=None):
        bs = self.lookup_all(name, line)
        return bs[-1] if bs else None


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
CALL_CTX = []  # stack of (function scope, {param name: [values]})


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
    if text.startswith("﻿"):
        text = text[1:]
    a = Analyzer(text.split("\n"), path)
    _ANALYZERS[path] = a
    a.build()
    return a


_STUBS = {}


def stub_analyzer(an):
    """The .pyi stub analyzer providing type information for module analyzer `an`."""
    if an is None or an.is_stub or not an.path.endswith(".py"):
        return None
    path = an.path
    if path in _STUBS:
        return _STUBS[path]
    cands = [path[:-3] + ".pyi"]
    root = project_root(path)
    if _within(path, root):
        rel = os.path.relpath(path, root)[:-3]
        parts = rel.split(os.sep)
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        if parts and parts[0] != "stubs":
            sd = os.path.join(root, "stubs", *parts)
            cands += [sd + ".pyi", os.path.join(sd, "__init__.pyi")]
    res = None
    for c in cands:
        if os.path.isfile(c):
            res = analyzer_for_file(c)
            if res is not None:
                break
    _STUBS[path] = res
    return res


def _end(node):
    return (node.end_lineno or node.lineno, node.end_col_offset or 0)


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
        self.is_stub = self.path.endswith(".pyi")

    # -- building ---------------------------------------------------------
    def build(self):
        self.tree = tolerant_parse(self.lines)
        self.module_scope = Scope(self, self.tree, None, "module")
        self.scopes[id(self.tree)] = self.module_scope
        self._collect(self.tree.body, self.module_scope, ())

    def scope_of(self, node, parent):
        key = id(node)
        if key in self.scopes:
            return self.scopes[key]
        if isinstance(node, ast.ClassDef):
            s = Scope(self, node, parent, "class")
            self.scopes[key] = s
            self._collect(node.body, s, ())
        else:
            s = Scope(self, node, parent, "function")
            self.scopes[key] = s
            args = node.args
            allargs = list(args.posonlyargs) + list(args.args)
            pdefaults = [None] * (len(allargs) - len(args.defaults)) + list(args.defaults)
            for i, a in enumerate(allargs):
                s.add(Binding(a.arg, "param", node.lineno, a, s, i, pos=(0, 0), tnode=a,
                              ann=("default", pdefaults[i])))
            if args.vararg:
                s.add(Binding(args.vararg.arg, "param", node.lineno, args.vararg, s, -2,
                              pos=(0, 0), tnode=args.vararg))
            for a, d in zip(args.kwonlyargs, args.kw_defaults):
                s.add(Binding(a.arg, "param", node.lineno, a, s, -1, pos=(0, 0), tnode=a,
                              ann=("default", d)))
            if args.kwarg:
                s.add(Binding(args.kwarg.arg, "param", node.lineno, args.kwarg, s, -3,
                              pos=(0, 0), tnode=args.kwarg))
            self._collect(node.body, s, ())
        return s

    def ensure_all_scopes(self):
        def walk(stmts, scope):
            for st in Analyzer._iter_stmts(self, stmts):
                if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    walk(st.body, self.scope_of(st, scope))
        walk(self.tree.body, self.module_scope)

    def _bind_target(self, target, value, scope, stmt, path, pos, ann=None):
        if isinstance(target, ast.Name):
            scope.add(Binding(target.id, "assign", stmt.lineno, stmt, scope, value, pos=pos,
                              path=path, tnode=target, ann=ann))
        elif isinstance(target, (ast.Tuple, ast.List)):
            for e in target.elts:
                self._bind_target(e, None, scope, stmt, path, pos)
        elif isinstance(target, ast.Starred):
            self._bind_target(target.value, None, scope, stmt, path, pos)

    def _walrus(self, node, scope, path):
        for sub in ast.walk(node):
            if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                scope.add(Binding(sub.target.id, "assign", sub.lineno, sub, scope, sub.value,
                                  pos=_end(sub), path=path, tnode=sub.target))

    def _pattern(self, pat, scope, lineno, path):
        for sub in ast.walk(pat):
            name = None
            if isinstance(sub, ast.MatchAs) or isinstance(sub, ast.MatchStar):
                name = sub.name
            elif isinstance(sub, ast.MatchMapping):
                name = sub.rest
            if name:
                scope.add(Binding(name, "assign", lineno, sub, scope, None, path=path))

    def _collect(self, stmts, scope, path):
        for st in stmts:
            ln = st.lineno
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scope.add(Binding(st.name, "def", ln, st, scope, path=path))
            elif isinstance(st, ast.ClassDef):
                scope.add(Binding(st.name, "class", ln, st, scope, path=path))
            elif isinstance(st, ast.Assign):
                self._walrus(st.value, scope, path)
                for t in st.targets:
                    self._bind_target(t, st.value if isinstance(t, ast.Name) else None,
                                      scope, st, path, _end(st))
            elif isinstance(st, ast.AnnAssign):
                if st.value is not None:
                    self._walrus(st.value, scope, path)
                self._bind_target(st.target, st.value, scope, st, path, _end(st),
                                  ann=st.annotation)
            elif isinstance(st, ast.AugAssign):
                if isinstance(st.target, ast.Name) and st.target.id not in scope.bindings:
                    scope.add(Binding(st.target.id, "assign", ln, st, scope, None,
                                      pos=_end(st), path=path, tnode=st.target))
            elif isinstance(st, (ast.For, ast.AsyncFor)):
                self._walrus(st.iter, scope, path)
                bpath = path + (((id(st), "b"), 0),)
                self._bind_target(st.target, None, scope, st, bpath, _end(st.target))
                self._collect(st.body, scope, bpath)
                self._collect(st.orelse, scope, path + (((id(st), "e"), 0),))
            elif isinstance(st, ast.While):
                self._walrus(st.test, scope, path)
                self._collect(st.body, scope, path + (((id(st), "b"), 0),))
                self._collect(st.orelse, scope, path + (((id(st), "e"), 0),))
            elif isinstance(st, ast.If):
                self._walrus(st.test, scope, path)
                self._collect(st.body, scope, path + (((id(st), "i"), 0),))
                self._collect(st.orelse, scope, path + (((id(st), "i"), 1),))
            elif isinstance(st, (ast.With, ast.AsyncWith)):
                for item in st.items:
                    if item.optional_vars is not None:
                        self._bind_target(item.optional_vars, None, scope, st, path,
                                          _end(item.optional_vars))
                self._collect(st.body, scope, path)
            elif isinstance(st, (ast.Try, getattr(ast, "TryStar", ast.Try))):
                key = (id(st), "t")
                self._collect(st.body, scope, path + ((key, 0),))
                for n, h in enumerate(st.handlers):
                    hp = path + ((key, n + 1),)
                    if h.name:
                        hpos = (h.body[0].lineno, 0) if h.body else (h.lineno, BIG)
                        scope.add(Binding(h.name, "assign", h.lineno, h, scope, None,
                                          pos=hpos, path=hp))
                    self._collect(h.body, scope, hp)
                self._collect(st.orelse, scope, path + ((key, 0),))
                self._collect(st.finalbody, scope, path)
            elif isinstance(st, ast.Match):
                for n, case in enumerate(st.cases):
                    cp = path + (((id(st), "m"), n),)
                    self._pattern(case.pattern, scope, case.pattern.lineno, cp)
                    self._collect(case.body, scope, cp)
            elif isinstance(st, ast.Import):
                for al in st.names:
                    if al.asname:
                        scope.add(Binding(al.asname, "import", ln, st, scope, al.name,
                                          pos=_end(st), path=path, tnode=al))
                    else:
                        first = al.name.split(".")[0]
                        scope.add(Binding(first, "import", ln, st, scope, first,
                                          pos=_end(st), path=path, tnode=al))
            elif isinstance(st, ast.ImportFrom):
                modname = st.module or ""
                for al in st.names:
                    if al.name == "*":
                        self._star_import(modname, st.level, scope, ln, st, path)
                    else:
                        scope.add(Binding(al.asname or al.name, "from", ln, st, scope,
                                          (modname, al.name, st.level), pos=_end(st),
                                          path=path, tnode=al))
            elif isinstance(st, (ast.Expr, ast.Return)) and st.value is not None:
                self._walrus(st.value, scope, path)

    def _star_import(self, modname, level, scope, ln, st, path):
        mod = self.resolve_module(modname, level)
        if mod is None:
            return
        for name, item in module_public_items(mod).items():
            if isinstance(item, Binding):
                scope.add(Binding(name, "alias", ln, st, scope, item, pos=_end(st), path=path))
            else:
                scope.add(Binding(name, "real", ln, st, scope, item, pos=_end(st), path=path))

    # -- module resolution -----------------------------------------------
    def _local_value(self, p):
        if isinstance(p, NamespacePkg):
            return p
        if os.path.abspath(p) == self.path:
            return LocalModule(self)
        a = analyzer_for_file(p)
        if a is not None and a.module_scope is not None:
            return LocalModule(a)
        return None

    def resolve_module(self, modname, level=0):
        parts = [p for p in modname.split(".") if p] if modname else []
        root = project_root(self.path)
        if level:
            base = self.base_dir
            for _ in range(level - 1):
                base = os.path.dirname(base)
            if not _within(base, root):
                return None
            if not parts:
                init = os.path.join(base, "__init__.py")
                if os.path.isfile(init):
                    return self._local_value(init)
                return NamespacePkg(base)
            r = find_local(base, parts)
            return self._local_value(r) if r is not None else None
        if not parts:
            return None
        for sroot in search_roots(self.path):
            r = find_local(sroot, parts)
            if r is not None:
                return self._local_value(r)
        if not is_stdlib(parts[0]):
            return None
        mod = import_real(".".join(parts))
        return RealObj(mod) if mod is not None else None

    # -- inference --------------------------------------------------------
    def infer_binding(self, b):
        """Return the list of possible values of binding `b`."""
        key = id(b)
        if key in self._inferring:
            return []
        self._inferring.add(key)
        try:
            return unique(self._infer_binding(b))
        except RecursionError:
            return []
        finally:
            self._inferring.discard(key)

    def _infer_binding(self, b):
        k = b.kind
        if k == "def":
            return [LocalFunction(self, b.node, b.scope)]
        if k == "class":
            return [LocalClass(self, b.node, b.scope)]
        if k == "real":
            return [RealObj(b.extra)]
        if k == "alias":
            return b.extra.scope.analyzer.infer_binding(b.extra)
        if k == "import":
            m = self.resolve_module(b.extra)
            return [m] if m is not None else []
        if k == "from":
            modname, name, level = b.extra
            mod = self.resolve_module(modname, level)
            if mod is not None:
                v = get_attr(mod, name)
                if v:
                    return v
            sub = (modname + "." + name) if modname else name
            m = self.resolve_module(sub, level)
            return [m] if m is not None else []
        if k == "assign":
            if b.extra is not None:
                start = (b.node.lineno, b.node.col_offset) if isinstance(
                    b.node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) else b.pos
                return self.infer_expr(b.extra, b.scope, start)
            if b.ann is not None:
                return self.annotation_values(b.ann, b.scope, b.lineno)
            return []
        if k == "param":
            return self._infer_param(b)
        return []

    def annotation_values(self, ann, scope, line):
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value, mode="eval").body
            except SyntaxError:
                return []
        if isinstance(ann, ast.Constant) and ann.value is None:
            return [RealObj(None)]
        if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
            return (self.annotation_values(ann.left, scope, line)
                    + self.annotation_values(ann.right, scope, line))
        if isinstance(ann, ast.Subscript):
            base = ann.value
            bname = base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", "")
            if bname in ("Optional", "Union"):
                sl = ann.slice
                elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
                out = []
                for e in elts:
                    out += self.annotation_values(e, scope, line)
                if bname == "Optional":
                    out.append(RealObj(None))
                return out
            ann = base
        out = []
        for v in self.infer_expr(ann, scope, line):
            if is_class_value(v):
                if isinstance(v, RealObj) and v.obj is type(None):
                    out.append(RealObj(None))
                else:
                    out.append(Instance(v))
        return out

    def _infer_param(self, b):
        sc = b.scope
        for fscope, mapping in reversed(CALL_CTX):
            if fscope is sc:
                if b.name in mapping:
                    return mapping[b.name]
                break
        if b.extra == -2:
            return [Instance(RealObj(tuple))]
        if b.extra == -3:
            return [Instance(RealObj(dict))]
        if b.extra == 0 and sc.parent is not None and sc.parent.kind == "class":
            decos = [d.id for d in sc.node.decorator_list if isinstance(d, ast.Name)]
            cls = LocalClass(self, sc.parent.node, sc.parent.parent)
            if "staticmethod" in decos:
                pass
            elif "classmethod" in decos:
                return [cls]
            else:
                return [Instance(cls)]
        out = []
        node = b.node
        outer = sc.parent
        if getattr(node, "annotation", None) is not None:
            out += self.annotation_values(node.annotation, outer, sc.node.lineno)
        if not out and b.ann and b.ann[1] is not None:
            out += self.infer_expr(b.ann[1], outer, sc.node.lineno)
        if not out and getattr(node, "annotation", None) is None and not self.is_stub \
                and SETTINGS["dynamic_params"]:
            out += self._call_site_values(b)
        return out

    def _call_site_values(self, b):
        """Dynamic parameter inference: values passed at call sites in this file."""
        sc = b.scope
        fnode = sc.node
        if not isinstance(fnode, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return []
        if not isinstance(b.extra, int) or b.extra in (-2, -3):
            return []
        key = ("dyn", id(b))
        if key in self._inferring:
            return []
        in_class = sc.parent is not None and sc.parent.kind == "class"
        decos = _decorator_names(fnode)
        self._inferring.add(key)
        out = []
        try:
            for call in ast.walk(self.tree):
                if not isinstance(call, ast.Call):
                    continue
                f = call.func
                shift = None
                if isinstance(f, ast.Name):
                    if f.id == fnode.name and not in_class:
                        cscope = self.scope_at(call.lineno)
                        bs = cscope.lookup_all(f.id, (call.lineno, call.col_offset))
                        if any(x.node is fnode for x in bs):
                            shift = 0
                    elif in_class and fnode.name == "__init__" and f.id == sc.parent.node.name:
                        shift = 1
                elif isinstance(f, ast.Attribute) and f.attr == fnode.name and in_class:
                    shift = 0 if "staticmethod" in decos else 1
                if shift is None:
                    continue
                arg = None
                if b.extra >= 0:
                    pi = b.extra - shift
                    if 0 <= pi < len(call.args) and not any(
                            isinstance(a, ast.Starred) for a in call.args[:pi + 1]):
                        arg = call.args[pi]
                for kw in call.keywords:
                    if kw.arg == b.name:
                        arg = kw.value
                if arg is None:
                    continue
                cscope = self.scope_at(call.lineno)
                out += self.infer_expr(arg, cscope, (call.lineno, call.col_offset))
        finally:
            self._inferring.discard(key)
        return unique(out)

    def infer_name(self, name, scope, pos):
        bs = scope.lookup_all(name, pos)
        vals = []
        for b in bs:
            an = b.scope.analyzer if b.scope is not None else self
            vals += an.infer_binding(b)
        vals = unique(vals)
        if pos is not None and norm_pos(pos)[0] < BIG:
            vals = self._narrow(name, scope, norm_pos(pos), bs, vals)
        return vals

    def _narrow(self, name, scope, pos, bs, vals):
        line = pos[0]
        stmts = scope.node.body
        enclosing = branch_path(stmts, line)
        blocks = [stmts]
        for st, key, br in enclosing:
            for k, b2, sub in stmt_branches(st):
                if k == key and b2 == br and sub and sub[0].lineno <= line <= \
                        (sub[-1].end_lineno or sub[-1].lineno):
                    blocks.append(sub)
                    break
        conds = []  # (if stmt, positive)
        for st, key, br in enclosing:
            if isinstance(st, ast.If):
                conds.append((st, br == 0))
        # early-exit guards: `if <test>: return` before the cursor in an enclosing block
        exits = (ast.Return, ast.Raise, ast.Continue, ast.Break)
        for block in blocks:
            for st in block:
                if st.lineno > line or (st.end_lineno or st.lineno) >= line:
                    break
                if isinstance(st, ast.If) and not st.orelse and st.body and \
                        isinstance(st.body[-1], exits):
                    conds.append((st, False))
        conds.sort(key=lambda c: c[0].lineno)
        for st, positive in conds:
            if any(b.scope is scope and b.pos >= (st.lineno, 0) for b in bs):
                continue
            vals = self._apply_test(st.test, positive, name, vals, scope, (st.lineno, 0))
        return vals

    def _apply_test(self, test, positive, name, vals, scope, pos):
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            return self._apply_test(test.operand, not positive, name, vals, scope, pos)
        if isinstance(test, ast.BoolOp):
            if (isinstance(test.op, ast.And) and positive) or \
                    (isinstance(test.op, ast.Or) and not positive):
                for v in test.values:
                    vals = self._apply_test(v, positive, name, vals, scope, pos)
            return vals
        if (isinstance(test, ast.Call) and isinstance(test.func, ast.Name)
                and test.func.id == "isinstance" and len(test.args) == 2
                and isinstance(test.args[0], ast.Name) and test.args[0].id == name):
            cexpr = test.args[1]
            elts = cexpr.elts if isinstance(cexpr, ast.Tuple) else [cexpr]
            classes = []
            for e in elts:
                classes += [c for c in self.infer_expr(e, scope, pos) if is_class_value(c)]
            if not classes:
                return vals
            ckeys = {value_key(c) for c in classes}
            if positive:
                return unique([RealObj(None) if isinstance(c, RealObj) and c.obj is type(None)
                               else Instance(c) for c in classes])
            return [v for v in vals
                    if not (isinstance(v, Instance) and value_key(v.cls) in ckeys)]
        if (isinstance(test, ast.Compare) and len(test.ops) == 1
                and isinstance(test.ops[0], (ast.Is, ast.IsNot))
                and isinstance(test.left, ast.Name) and test.left.id == name
                and isinstance(test.comparators[0], ast.Constant)
                and test.comparators[0].value is None):
            is_none = positive if isinstance(test.ops[0], ast.Is) else not positive
            if is_none:
                return [RealObj(None)]
            return [v for v in vals if not (isinstance(v, RealObj) and v.obj is None)]
        return vals

    def infer_expr(self, expr, scope, pos):
        try:
            return unique(self._infer_expr(expr, scope, pos))
        except RecursionError:
            return []

    def _infer_expr(self, e, scope, pos):
        if isinstance(e, ast.Constant):
            if e.value is None or e.value is Ellipsis:
                return [RealObj(e.value)]
            return [Instance(RealObj(type(e.value)))]
        if isinstance(e, (ast.List, ast.ListComp)):
            return [Instance(RealObj(list))]
        if isinstance(e, (ast.Dict, ast.DictComp)):
            return [Instance(RealObj(dict))]
        if isinstance(e, (ast.Set, ast.SetComp)):
            return [Instance(RealObj(set))]
        if isinstance(e, ast.Tuple):
            return [Instance(RealObj(tuple))]
        if isinstance(e, ast.JoinedStr):
            return [Instance(RealObj(str))]
        if isinstance(e, ast.GeneratorExp):
            return []
        if isinstance(e, ast.Lambda):
            return [RealObj(lambda: None)]
        if isinstance(e, ast.Name):
            return self.infer_name(e.id, scope, pos)
        if isinstance(e, ast.Attribute):
            out = []
            for base in self._infer_expr(e.value, scope, pos):
                out += get_attr(base, e.attr)
            return out
        if isinstance(e, ast.Call):
            out = []
            for f in unique(self._infer_expr(e.func, scope, pos)):
                out += self.call_value(f, e, scope, pos)
            return out
        if isinstance(e, ast.NamedExpr):
            return self._infer_expr(e.value, scope, pos)
        if isinstance(e, ast.IfExp):
            return self._infer_expr(e.body, scope, pos) + self._infer_expr(e.orelse, scope, pos)
        if isinstance(e, ast.BoolOp):
            out = []
            for v in e.values:
                out += self._infer_expr(v, scope, pos)
            return out
        if isinstance(e, ast.Compare):
            return [Instance(RealObj(bool))]
        if isinstance(e, ast.UnaryOp):
            if isinstance(e.op, ast.Not):
                return [Instance(RealObj(bool))]
            return [v for v in self._infer_expr(e.operand, scope, pos)
                    if isinstance(v, Instance) and isinstance(v.cls, RealObj)
                    and v.cls.obj in (int, float, complex, bool)]
        if isinstance(e, ast.BinOp):
            return self._binop(e, scope, pos)
        if isinstance(e, ast.Await):
            return []
        return []

    _OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
            ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
            ast.Pow: operator.pow, ast.BitAnd: operator.and_, ast.BitOr: operator.or_,
            ast.BitXor: operator.xor, ast.LShift: operator.lshift, ast.RShift: operator.rshift}
    _SAMPLES = {int: 1, float: 1.0, complex: 1j, bool: True, str: "a", bytes: b"a",
                list: [1], tuple: (1,), set: {1}, dict: {1: 1}, frozenset: frozenset({1})}

    def _binop(self, e, scope, pos):
        fn = self._OPS.get(type(e.op))
        if fn is None:
            return []
        left = self._infer_expr(e.left, scope, pos)
        right = self._infer_expr(e.right, scope, pos)
        out = []
        for l in unique(left):
            for r in unique(right):
                lt = self._builtin_type(l)
                rt = self._builtin_type(r)
                if lt in self._SAMPLES and rt in self._SAMPLES:
                    try:
                        if fn is operator.lshift or fn is operator.rshift:
                            res = fn(lt(1) if lt in (int, bool) else self._SAMPLES[lt],
                                     rt(1) if rt in (int, bool) else self._SAMPLES[rt])
                        else:
                            res = fn(self._SAMPLES[lt], self._SAMPLES[rt])
                    except Exception:
                        continue
                    out.append(Instance(RealObj(type(res))))
                elif isinstance(l, Instance) and isinstance(l.cls, LocalClass):
                    name = "__%s__" % type(e.op).__name__.lower().replace("mult", "mul") \
                        .replace("div", "truediv").replace("floortruediv", "floordiv")
                    for m in get_attr(l, name):
                        if isinstance(m, LocalFunction):
                            out += self.function_returns(m, None, scope, pos)
        return out

    @staticmethod
    def _builtin_type(v):
        if isinstance(v, Instance) and isinstance(v.cls, RealObj):
            return v.cls.obj
        return None

    def call_value(self, f, call, scope, pos):
        if is_class_value(f):
            if isinstance(f, RealObj) and f.obj is type:
                return []
            return [Instance(f)]
        if isinstance(f, LocalFunction):
            return f.analyzer.function_returns(f, call, scope, pos, caller=self)
        if isinstance(f, Instance) and isinstance(f.cls, LocalClass):
            out = []
            for m in get_attr(f, "__call__"):
                if isinstance(m, LocalFunction):
                    out += m.analyzer.function_returns(m, call, scope, pos, caller=self)
            return out
        return []

    def function_returns(self, f, call, scope, pos, caller=None):
        node = f.node
        if len(CALL_CTX) >= MAX_CALL_DEPTH:
            return []
        key = ("ret", id(node))
        if key in self._inferring:
            return []
        fscope = self.scope_of(node, f.scope)
        if self.is_stub:
            if node.returns is None:
                return []
            return self.annotation_values(node.returns, f.scope, None)
        mapping = {}
        if call is not None:
            caller = caller or self
            params = list(node.args.posonlyargs) + list(node.args.args)
            if f.bound and params:
                params = params[1:]
            i = 0
            for a in call.args:
                if isinstance(a, ast.Starred):
                    break
                if i < len(params):
                    mapping[params[i].arg] = caller.infer_expr(a, scope, pos)
                i += 1
            for kw in call.keywords:
                if kw.arg is not None:
                    mapping[kw.arg] = caller.infer_expr(kw.value, scope, pos)
        self._inferring.add(key)
        CALL_CTX.append((fscope, mapping))
        try:
            returns = []
            is_gen = False
            stack = list(node.body)
            while stack:
                n = stack.pop()
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                                  ast.Lambda)):
                    continue
                if isinstance(n, ast.Return):
                    returns.append(n)
                if isinstance(n, (ast.Yield, ast.YieldFrom)):
                    is_gen = True
                stack.extend(ast.iter_child_nodes(n))
            if is_gen:
                return []
            out = []
            has_none = not returns
            for r in sorted(returns, key=lambda r: (r.lineno, r.col_offset)):
                if r.value is None:
                    has_none = True
                else:
                    out += self.infer_expr(r.value, fscope, (r.lineno, r.col_offset))
            if has_none:
                out.append(RealObj(None))
            if isinstance(node, ast.AsyncFunctionDef):
                return []
            return out
        finally:
            CALL_CTX.pop()
            self._inferring.discard(key)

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
        for bv in cls.analyzer.infer_expr(base, cls.scope, cls.node.lineno)[:1]:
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
    """Bindings for self.X = ... assignments in methods (``__init__`` first)."""
    out = {}
    csc = cls.analyzer.scope_of(cls.node, cls.scope)
    methods = [st for st in cls.node.body if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))]
    methods.sort(key=lambda st: st.name != "__init__")
    for st in methods:
        params = list(st.args.posonlyargs) + list(st.args.args)
        if not params:
            continue
        decos = [d.id for d in st.decorator_list if isinstance(d, ast.Name)]
        if "staticmethod" in decos or "classmethod" in decos:
            continue
        fsc = cls.analyzer.scope_of(st, csc)
        selfname = params[0].arg
        for sub in ast.walk(st):
            targets = []
            value = None
            ann = None
            if isinstance(sub, ast.Assign):
                targets = sub.targets
                value = sub.value
            elif isinstance(sub, (ast.AnnAssign, ast.AugAssign)):
                targets = [sub.target]
                if isinstance(sub, ast.AnnAssign):
                    value = sub.value
                    ann = sub.annotation
            for t in targets:
                elts = t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t]
                for el in elts:
                    if (isinstance(el, ast.Attribute) and isinstance(el.value, ast.Name)
                            and el.value.id == selfname):
                        v = value if el is t else None
                        old = out.get(el.attr)
                        if old is None or (old.extra is None and old.ann is None and
                                           (v is not None or ann is not None)):
                            out[el.attr] = Binding(el.attr, "assign", sub.lineno, sub, fsc, v,
                                                   pos=(sub.lineno, sub.col_offset),
                                                   tnode=el, ann=ann)
    return out


def list_attrs(v):
    """Return dict name -> Binding or RealObj describing available attributes."""
    out = {}
    if isinstance(v, NamespacePkg):
        for n in submodule_names(v):
            m = submodule(v, n)
            if m is not None:
                out[n] = m
        return out
    if isinstance(v, LocalModule):
        for name, b in v.analyzer.module_scope.visible().items():
            if not name.startswith("_"):
                out[name] = b
        st = stub_analyzer(v.analyzer)
        if st is not None:
            for name, b in st.module_scope.visible().items():
                if not name.startswith("_") and b.kind not in ("import", "from"):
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


def _decorator_names(node):
    out = []
    for d in getattr(node, "decorator_list", []):
        if isinstance(d, ast.Call):
            d = d.func
        if isinstance(d, ast.Name):
            out.append(d.id)
        elif isinstance(d, ast.Attribute):
            out.append(d.attr)
    return out


def attr_sources(v, name):
    """Where attribute `name` of value `v` is defined: list of (Binding|value, owner)."""
    if isinstance(v, LocalModule):
        bs = v.analyzer.module_scope.reaching(name)
        if bs:
            return [(b, None) for b in bs]
        m = submodule(v, name)
        if m is not None:
            return [(m, None)]
        st = stub_analyzer(v.analyzer)
        if st is not None:
            return [(b, None) for b in st.module_scope.reaching(name)]
        return []
    if isinstance(v, NamespacePkg):
        m = submodule(v, name)
        return [(m, None)] if m is not None else []
    if isinstance(v, (LocalClass, Instance)):
        cls = v if isinstance(v, LocalClass) else v.cls
        if isinstance(cls, LocalClass):
            for c in class_mro(cls):
                if isinstance(c, LocalClass):
                    sc = c.analyzer.scope_of(c.node, c.scope)
                    bs = sc.reaching(name)
                    if isinstance(v, Instance):
                        sb = self_attr_bindings(c).get(name)
                        if sb is not None and not (bs and bs[-1].kind in ("def", "class")):
                            return [(sb, v)]
                    if bs:
                        return [(b, v) for b in bs]
                else:
                    ok, val = safe_getattr(c.obj, name)
                    if ok:
                        return [(RealObj(val), v)]
            ok, val = safe_getattr(object, name)
            return [(RealObj(val), v)] if ok else []
        ok, val = safe_getattr(cls.obj, name)
        return [(RealObj(val), v)] if ok else []
    if isinstance(v, RealObj):
        ok, val = safe_getattr(v.obj, name)
        if ok:
            return [(RealObj(val), v)]
        if inspect.ismodule(v.obj):
            m = submodule(v, name)
            return [(m, None)] if m is not None else []
    return []


def get_attr(v, name):
    """Possible values of attribute `name` on value `v` (a list)."""
    out = []
    srcs = None
    if isinstance(v, LocalModule):
        st = stub_analyzer(v.analyzer)
        if st is not None:
            sbs = [b for b in st.module_scope.reaching(name) if b.kind not in ("import", "from")]
            if sbs:
                srcs = [(b, None) for b in sbs]
    if srcs is None:
        srcs = attr_sources(v, name)
    for src, owner in srcs:
        if isinstance(src, Binding):
            vals = src.scope.analyzer.infer_binding(src)
            if isinstance(owner, Instance):
                fixed = []
                for x in vals:
                    if isinstance(x, LocalFunction) and src.kind == "def":
                        decos = _decorator_names(x.node)
                        if "property" in decos or "cached_property" in decos:
                            fixed += x.analyzer.function_returns(
                                LocalFunction(x.analyzer, x.node, x.scope, True), None, None, None)
                            continue
                        if "staticmethod" in decos:
                            fixed.append(x)
                            continue
                        x = LocalFunction(x.analyzer, x.node, x.scope, True)
                    fixed.append(x)
                vals = fixed
            elif isinstance(owner, LocalClass):
                fixed = []
                for x in vals:
                    if isinstance(x, LocalFunction) and "classmethod" in _decorator_names(x.node):
                        x = LocalFunction(x.analyzer, x.node, x.scope, True)
                    fixed.append(x)
                vals = fixed
            out += vals
        else:
            out.append(src)
    return unique(out)


# ---------------------------------------------------------------------------
# Describing completions
# ---------------------------------------------------------------------------

def describe_value(name, v):
    if isinstance(v, (LocalModule, NamespacePkg)):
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
        if item.kind == "import":
            return "module", "module " + name
        vals = an.infer_binding(item) if an is not None else []
        if not vals:
            return "statement", "statement"
        return describe_value(name, vals[0])
    return describe_value(name, item)


# ---------------------------------------------------------------------------
# Matching / ordering
# ---------------------------------------------------------------------------

def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    n, p = name, prefix
    if SETTINGS["case_insensitive"]:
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


def read_source(path, line, col):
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
    return lines, cur


_FROM_IMPORT_RE = re.compile(r"^\s*from\s+(\.*)\s*([\w.]*)\s+import\s+(.*)$")
_FROM_MOD_RE = re.compile(r"^\s*from\s+(\.*)([\w.]*)$")
_IMPORT_RE = re.compile(r"^\s*import\s+(.*)$")
_TOPLEVEL_CACHE = {}


def _stdlib_toplevel():
    if "std" in _TOPLEVEL_CACHE:
        return _TOPLEVEL_CACHE["std"]
    import importlib.util
    out = set(sys.builtin_module_names)
    for n in getattr(sys, "stdlib_module_names", ()):
        if n in out:
            continue
        try:
            if importlib.util.find_spec(n) is not None:
                out.add(n)
        except BaseException:
            pass
    out.discard("__main__")
    _TOPLEVEL_CACHE["std"] = out
    return out


def _module_entries(names_, prefix, fuzzy):
    out = []
    seen = set()
    for n in names_:
        if n in seen or not n.isidentifier() or not matches(n, prefix, fuzzy):
            continue
        seen.add(n)
        out.append(_entry(n, prefix, "module", "module " + n))
    return out


def _toplevel_entries(an, prefix, fuzzy):
    local = []
    for sroot in search_roots(an.path):
        local += _list_dir_modules(sroot)
    return _module_entries(local + sorted(_stdlib_toplevel()), prefix, fuzzy)


def _submodule_entries(mod, prefix, fuzzy):
    if mod is None:
        return []
    return _module_entries(submodule_names(mod), prefix, fuzzy)


def _last_segment(rest):
    seg = rest.rsplit(",", 1)[-1].lstrip("( \t")
    return seg


def import_completions(an, before, prefix, fuzzy):
    """Completions for import statements; None when not in an import context."""
    m = _FROM_IMPORT_RE.match(before)
    if m:
        dots, dotted, rest = m.groups()
        seg = _last_segment(rest)
        if seg != prefix:
            return []
        level = len(dots)
        if not dotted and not level:
            return []
        mod = an.resolve_module(dotted, level)
        if mod is None:
            return []
        entries = []
        seen = set()
        if not isinstance(mod, NamespacePkg):
            for name, item in module_public_items(mod).items():
                if name in KEYWORD_SET or not matches(name, prefix, fuzzy):
                    continue
                if not isinstance(item, Binding):
                    item = RealObj(item)
                t, d = describe(name, item)
                seen.add(name)
                entries.append(_entry(name, prefix, t, d))
        for e in _submodule_entries(mod, prefix, fuzzy):
            if e["name"] not in seen and not e["name"].startswith("_"):
                seen.add(e["name"])
                entries.append(e)
        return entries
    m = _FROM_MOD_RE.match(before)
    if m:
        dots, dotted = m.groups()
        level = len(dots)
        if "." in dotted:
            parent = dotted.rsplit(".", 1)[0]
            return _submodule_entries(an.resolve_module(parent, level), prefix, fuzzy)
        if level:
            return _submodule_entries(an.resolve_module("", level), prefix, fuzzy)
        return _toplevel_entries(an, prefix, fuzzy)
    m = _IMPORT_RE.match(before)
    if m:
        seg = _last_segment(m.group(1))
        if not re.fullmatch(r"[\w.]*", seg) or seg.startswith(".") or ".." in seg:
            return []
        if "." in seg:
            parent = seg.rsplit(".", 1)[0]
            return _submodule_entries(an.resolve_module(parent), prefix, fuzzy)
        return _toplevel_entries(an, prefix, fuzzy)
    return None


def complete(path, line, col, fuzzy):
    lines, cur = read_source(path, line, col)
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

    imp = import_completions(an, before, prefix, fuzzy)
    if imp is not None:
        imp.sort(key=sort_key)
        return imp

    results = {}
    if attr_ctx:
        recv_text = before[: j - 1]
        node = parse_receiver(recv_text)
        if node is None:
            return []
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, complex)) \
                and not recv_text.rstrip().endswith(")"):
            if recv_text and recv_text[-1].isdigit():
                return []
        values = an.infer_expr(node, scope, (line, 0))
        if not values:
            info = namespace_lookup(node.id) if isinstance(node, ast.Name) else None
            if not isinstance(info, dict) or not isinstance(info.get("attributes"), list):
                return []
            entries = []
            for name in info["attributes"]:
                if isinstance(name, str) and name not in {e["name"] for e in entries} \
                        and matches(name, prefix, fuzzy):
                    entries.append(_entry(name, prefix, "instance", "attribute (runtime)"))
            entries.sort(key=sort_key)
            return entries
        for value in values:
            for name, item in list_attrs(value).items():
                if name not in results and matches(name, prefix, fuzzy):
                    results[name] = item
        entries = []
        for name, item in results.items():
            t, d = describe(name, item)
            entries.append(_entry(name, prefix, t, d))
        entries.sort(key=sort_key)
        return _brackets(entries)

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
    taken = {e["name"] for e in entries}
    for ns in NAMESPACES:
        for name, info in ns.items():
            if name in taken or name in KEYWORD_SET or not matches(name, prefix, fuzzy):
                continue
            taken.add(name)
            t = _ns_type(info)
            entries.append(_entry(name, prefix, t, "%s (runtime)" % t))
    for kw in KEYWORDS:
        if matches(kw, prefix, fuzzy):
            entries.append(_entry(kw, prefix, "keyword", kw))
    entries.sort(key=sort_key)
    return _brackets(entries)


def _ns_type(info):
    t = info.get("type") if isinstance(info, dict) else None
    return t if isinstance(t, str) and t else "object"


def _brackets(entries):
    if SETTINGS["add_bracket"]:
        for e in entries:
            if e["type"] in ("function", "class"):
                e["complete"] += "("
    return entries


def _entry(name, prefix, t, d):
    return {"name": name, "complete": name[len(prefix):], "type": t, "description": d}


# ---------------------------------------------------------------------------
# Definitions (infer / goto)
# ---------------------------------------------------------------------------

class DefBuilder:
    def __init__(self, root):
        self.root = os.path.abspath(root)

    def rel(self, path):
        try:
            r = os.path.relpath(path, self.root)
        except ValueError:
            return path
        return r.replace(os.sep, "/")

    def module_name(self, an):
        r = self.rel(an.path)
        if r.startswith("../"):
            r = os.path.basename(an.path)
        if r.endswith(".pyi"):
            r = r[:-4]
            if r.startswith("stubs/"):
                r = r[len("stubs/"):]
        elif r.endswith(".py"):
            r = r[:-3]
        r = r.replace("/", ".")
        if r.endswith(".__init__"):
            r = r[: -len(".__init__")]
        elif r == "__init__":
            r = os.path.basename(os.path.dirname(an.path)) or r
        return r

    def qual(self, an, scope, name):
        parts = []
        s = scope
        while s is not None and s.kind != "module":
            parts.append(s.node.name)
            s = s.parent
        parts.reverse()
        return ".".join([self.module_name(an)] + parts + [name])

    @staticmethod
    def char_col(an, lineno, bytecol):
        if lineno < 1 or lineno > len(an.lines):
            return bytecol
        b = an.lines[lineno - 1].encode("utf-8")
        return len(b[:bytecol].decode("utf-8", "replace"))

    @staticmethod
    def name_col(an, node):
        """Column of the name identifier of a def/class statement."""
        line = an.lines[node.lineno - 1] if node.lineno <= len(an.lines) else ""
        start = DefBuilder.char_col(an, node.lineno, node.col_offset)
        kw = "class" if isinstance(node, ast.ClassDef) else "def"
        m = re.compile(r"\b%s\s+(%s)\b" % (kw, re.escape(node.name))).search(line, start)
        return m.start(1) if m else start

    @staticmethod
    def stmt_text(an, node):
        ln = node.lineno
        if ln < 1 or ln > len(an.lines):
            return ""
        if (node.end_lineno or ln) == ln:
            line = an.lines[ln - 1]
            s = DefBuilder.char_col(an, ln, node.col_offset)
            e = DefBuilder.char_col(an, ln, node.end_col_offset or len(line.encode()))
            return line[s:e].strip()
        return an.lines[ln - 1].strip()

    @staticmethod
    def params_text(node):
        try:
            return ast.unparse(node.args)
        except Exception:
            return "..."

    def make(self, name, typ, full, mpath, line, col, desc, doc):
        return {"name": name, "type": typ, "full_name": full, "module_path": mpath,
                "line": line, "column": col, "description": desc, "docstring": doc or ""}

    def for_value(self, v):
        if isinstance(v, NamespacePkg):
            r = self.rel(v.path)
            mod = os.path.basename(v.path) if r.startswith("../") or r == "." \
                else r.replace("/", ".")
            return self.make(mod.split(".")[-1], "module", mod, r, 1, 0,
                             "module " + mod.split(".")[-1], "")
        if isinstance(v, LocalModule):
            an = v.analyzer
            mod = self.module_name(an)
            return self.make(mod.split(".")[-1], "module", mod, self.rel(an.path), 1, 0,
                             "module " + mod.split(".")[-1],
                             ast.get_docstring(an.tree) if an.tree else "")
        if isinstance(v, (LocalClass, Instance)) and isinstance(
                v if isinstance(v, LocalClass) else v.cls, LocalClass):
            c = v if isinstance(v, LocalClass) else v.cls
            an = c.analyzer
            node = c.node
            inst = isinstance(v, Instance)
            return self.make(node.name, "instance" if inst else "class",
                             self.qual(an, c.scope, node.name), self.rel(an.path), node.lineno,
                             self.name_col(an, node),
                             ("instance of " if inst else "class ") + node.name,
                             ast.get_docstring(node))
        if isinstance(v, LocalFunction):
            an = v.analyzer
            node = v.node
            return self.make(node.name, "function", self.qual(an, v.scope, node.name),
                             self.rel(an.path), node.lineno, self.name_col(an, node),
                             "def %s(%s)" % (node.name, self.params_text(node)),
                             ast.get_docstring(node))
        if isinstance(v, Instance):
            return self._real_instance(v.cls.obj)
        if isinstance(v, RealObj):
            o = v.obj
            if inspect.ismodule(o):
                n = o.__name__
                return self.make(n.split(".")[-1], "module", n, "", 0, 0,
                                 "module " + n.split(".")[-1], _getdoc(o))
            if inspect.isclass(o):
                n = getattr(o, "__name__", "?")
                return self.make(n, "class", _real_full(o), "", 0, 0, "class " + n, _getdoc(o))
            if callable(o):
                n = getattr(o, "__name__", None) or type(o).__name__
                try:
                    sig = str(inspect.signature(o))[1:].rsplit(")", 1)[0]
                except (TypeError, ValueError):
                    sig = "..."
                return self.make(n, "function", _real_full(o), "", 0, 0,
                                 "def %s(%s)" % (n, sig), _getdoc(o))
            if o is None:
                return self.make("None", "instance", "builtins.None", "", 0, 0,
                                 "instance of None", "")
            return self._real_instance(type(o))
        return None

    def _real_instance(self, t):
        n = getattr(t, "__name__", "object")
        if t is type(None):
            return self.make("None", "instance", "builtins.None", "", 0, 0, "instance of None", "")
        return self.make(n, "instance", _real_full(t), "", 0, 0, "instance of " + n, _getdoc(t))

    def for_binding(self, b):
        if b.kind == "real":
            return self.for_value(RealObj(b.extra))
        an = b.scope.analyzer
        if b.kind in ("def", "class"):
            v = LocalFunction(an, b.node, b.scope) if b.kind == "def" else \
                LocalClass(an, b.node, b.scope)
            return self.for_value(v)
        full = self.qual(an, b.scope, b.name)
        mpath = self.rel(an.path)
        if b.kind == "param":
            t = b.tnode
            return self.make(b.name, "param", full, mpath, t.lineno,
                             self.char_col(an, t.lineno, t.col_offset), "param " + b.name, "")
        if b.kind in ("import", "from", "alias"):
            st = b.node
            line, col = st.lineno, self.char_col(an, st.lineno, st.col_offset)
            al = b.tnode
            if al is not None and getattr(al, "lineno", None):
                line = al.lineno
                col = self.char_col(an, al.lineno, al.col_offset)
                if al.asname:
                    text = an.lines[line - 1]
                    m = re.compile(r"\bas\s+(%s)\b" % re.escape(al.asname)).search(text, col)
                    if m:
                        col = m.start(1)
            if b.kind == "import":
                typ = "module"
                full = b.extra if al is None or al.asname else b.name
            else:
                vals = an.infer_binding(b)
                typ = self.for_value(vals[0])["type"] if vals else "module"
                if b.kind == "from":
                    modname, name, _ = b.extra
                    full = (modname + "." + name) if modname else name
                else:
                    full = b.name
            return self.make(b.name, typ, full, mpath, line, col, self.stmt_text(an, st), "")
        # assignments and other statements
        t = b.tnode
        if t is not None and getattr(t, "lineno", None):
            line, col = t.lineno, self.char_col(an, t.lineno, t.col_offset)
            if isinstance(t, ast.Attribute):
                col = self.char_col(an, t.end_lineno, t.end_col_offset) - len(t.attr)
                line = t.end_lineno
        else:
            node = b.node
            line = getattr(node, "lineno", 0)
            col = self.char_col(an, line, getattr(node, "col_offset", 0))
            if isinstance(node, ast.ExceptHandler) and line:
                m = re.compile(r"\bas\s+(%s)\b" % re.escape(b.name)).search(an.lines[line - 1])
                if m:
                    col = m.start(1)
        if b.scope.kind == "function" and isinstance(t, ast.Attribute):
            cls_scope = b.scope.parent
            if cls_scope is not None and cls_scope.kind == "class":
                full = self.qual(an, cls_scope, b.name)
        return self.make(b.name, "statement", full, mpath, line, col,
                         self.stmt_text(an, b.node), "")

    def for_item(self, item):
        if isinstance(item, Binding):
            return self.for_binding(item)
        return self.for_value(item)


def _getdoc(o):
    try:
        return inspect.getdoc(o) or ""
    except Exception:
        return ""


def _real_full(o):
    mod = getattr(o, "__module__", None)
    if not isinstance(mod, str):
        mod = "builtins"
    qn = getattr(o, "__qualname__", None) or getattr(o, "__name__", None) or type(o).__name__
    return "%s.%s" % (mod, qn)


def _cursor_word(cur, col):
    if col < len(cur) and _is_ident_char(cur[col]):
        start = col
    elif col > 0 and _is_ident_char(cur[col - 1]):
        start = col - 1
    else:
        return None
    while start > 0 and _is_ident_char(cur[start - 1]):
        start -= 1
    end = start
    while end < len(cur) and _is_ident_char(cur[end]):
        end += 1
    word = cur[start:end]
    if not word or word[0].isdigit() or not word.isidentifier():
        return None
    if start > 0 and cur[start - 1].isdigit():
        return None
    return start, word


def _find_node(an, line, start, word):
    """Locate the AST node for identifier `word` starting at char column `start`."""
    text = an.lines[line - 1]
    bstart = len(text[:start].encode("utf-8"))
    blen = len(word.encode("utf-8"))
    for node in ast.walk(an.tree):
        if isinstance(node, ast.Name):
            if node.lineno == line and node.col_offset == bstart and node.id == word:
                return "name", node
        elif isinstance(node, ast.Attribute):
            if (node.attr == word and node.end_lineno == line
                    and node.end_col_offset - blen == bstart):
                return "attr", node
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.lineno == line and node.name == word and DefBuilder.name_col(an, node) == start:
                return "def", node
        elif isinstance(node, ast.arg):
            if node.lineno == line and node.col_offset == bstart and node.arg == word:
                return "arg", node
        elif isinstance(node, ast.alias):
            if getattr(node, "lineno", None) != line:
                continue
            if node.asname == word:
                m = re.compile(r"\bas\s+(%s)\b" % re.escape(word)).search(
                    text, DefBuilder.char_col(an, line, node.col_offset))
                if m and m.start(1) == start:
                    return "alias", node
            ac = node.col_offset
            if ac <= bstart < ac + len(node.name.encode("utf-8")):
                dotted = node.name.encode("utf-8")
                off = bstart - ac
                if off == 0 or dotted[off - 1:off] == b".":
                    prefix = dotted[:off + blen].decode("utf-8")
                    return "aliaspart", (node, prefix)
        elif isinstance(node, ast.ImportFrom):
            if node.lineno == line and node.module:
                m = re.compile(r"\bfrom\s+(\.*)([\w.]+)").search(text)
                if m and m.start(2) <= start < m.end(2):
                    off = start - m.start(2)
                    mod = node.module
                    if off == 0 or mod[off - 1] == ".":
                        return "frompart", (node, mod[:off + len(word)])
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            if node.lineno == line and word in node.names:
                return "global", node
    return None


def _binding_for_target(an, tnode):
    for scope in list(an.scopes.values()):
        for lst in scope.bindings.values():
            for b in lst:
                if b.tnode is tnode or (b.tnode is None and b.node is tnode):
                    return b
    return None


def _import_parent(an, al):
    for node in ast.walk(an.tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)) and any(x is al for x in node.names):
            return node
    return None


LOCAL_VALUES = (LocalModule, NamespacePkg, LocalClass, LocalFunction)


def follow_import(item, seen, depth=0):
    """Follow an import binding to its final definitions; None if unresolvable."""
    if depth > 64:
        return None
    if not isinstance(item, Binding):
        return [item] if isinstance(item, LOCAL_VALUES) else None
    if item.kind not in ("import", "from", "alias", "real"):
        return [item]
    if id(item) in seen:
        return None
    seen.add(id(item))
    if item.kind == "real":
        return None
    if item.kind == "alias":
        return follow_import(item.extra, seen, depth + 1)
    an = item.scope.analyzer
    if item.kind == "import":
        al = item.tnode
        modname = al.name if (al is not None and al.asname) else item.extra
        m = an.resolve_module(modname)
        return [m] if isinstance(m, LOCAL_VALUES) else None
    modname, name, level = item.extra
    mod = an.resolve_module(modname, level)
    srcs = []
    if mod is not None and not isinstance(mod, RealObj):
        srcs = [s for s, _ in attr_sources(mod, name)]
    if not srcs and mod is None:
        sub = (modname + "." + name) if modname else name
        m = an.resolve_module(sub, level)
        if m is not None:
            srcs = [m]
    out = []
    for s in srcs:
        r = follow_import(s, seen, depth + 1)
        if r:
            out += r
    return out or None


def resolve_items(an, cmd, line, start, word):
    """Items (bindings/values) for the identifier `word` at (line, start)."""
    hit = _find_node(an, line, start, word)
    items = []
    bpos = (line, len(an.lines[line - 1][:start].encode("utf-8")))
    if hit is None:
        scope = an.scope_at(line)
        if cmd == "goto":
            items = scope.lookup_all(word, bpos)
        else:
            items = an.infer_name(word, scope, bpos)
    else:
        kind, node = hit
        if kind == "name":
            scope = an.scope_at(line)
            b = _binding_for_target(an, node) if not isinstance(node.ctx, ast.Load) else None
            if b is not None:
                items = [b] if cmd == "goto" else an.infer_binding(b)
            elif cmd == "goto":
                items = scope.lookup_all(word, bpos)
            else:
                items = an.infer_name(word, scope, bpos)
        elif kind == "attr":
            scope = an.scope_at(line)
            bases = an.infer_expr(node.value, scope, (node.value.lineno, node.value.col_offset))
            for base in bases:
                if cmd == "goto":
                    items += [s for s, _ in attr_sources(base, word)]
                else:
                    items += get_attr(base, word)
        elif kind in ("def", "arg", "alias"):
            b = _binding_for_target(an, node)
            if b is None and kind == "def":
                for scope in an.scopes.values():
                    for lst in scope.bindings.values():
                        for x in lst:
                            if x.node is node and x.kind in ("def", "class"):
                                b = x
            if b is not None:
                items = [b] if cmd == "goto" else an.infer_binding(b)
        elif kind == "aliaspart":
            al, prefix = node
            parent = _import_parent(an, al)
            if isinstance(parent, ast.ImportFrom):
                b = _binding_for_target(an, al)
                if b is not None:
                    items = [b] if cmd == "goto" else an.infer_binding(b)
            else:
                m = an.resolve_module(prefix)
                items = [m] if m is not None else []
        elif kind == "frompart":
            st, prefix = node
            m = an.resolve_module(prefix, st.level)
            items = [m] if m is not None else []
        elif kind == "global":
            items = an.module_scope.reaching(word)
            if cmd != "goto":
                vals = []
                for b in items:
                    vals += an.infer_binding(b)
                items = vals
    return items


def navigate(cmd, path, line, col, project=None, follow=False):
    lines, cur = read_source(path, line, col)
    found = _cursor_word(cur, col)
    if found is None:
        raise SithError("no name at cursor")
    start, word = found
    if in_string_or_comment(cur[:start]):
        raise SithError("no name at cursor")
    if word in KEYWORD_SET and word not in ("True", "False", "None"):
        raise SithError("no name at cursor")
    root = project_root(path)
    db = DefBuilder(root)
    an = Analyzer(lines, path)
    _ANALYZERS[an.path] = an
    an.build()
    an.ensure_all_scopes()

    if word in ("True", "False", "None"):
        if cmd == "goto":
            return []
        return [db.for_value(Instance(RealObj(bool)) if word != "None" else RealObj(None))]

    items = resolve_items(an, cmd, line, start, word)

    if cmd == "goto" and follow:
        followed = []
        for it in items:
            r = follow_import(it, set())
            followed += r if r else [it]
        items = followed

    defs = []
    seen = set()
    for it in items:
        if it is None:
            continue
        try:
            d = db.for_item(it)
        except Exception:
            d = None
        if d is None:
            continue
        k = (d["module_path"], d["line"], d["column"], d["name"], d["type"], d["full_name"])
        if k in seen:
            continue
        seen.add(k)
        defs.append(d)
    defs.sort(key=lambda d: (d["module_path"], d["line"], d["column"]))
    if not defs and NAMESPACES:
        hit = _find_node(an, line, start, word)
        if hit is None or hit[0] == "name":
            info = namespace_lookup(word)
            if info is not None:
                defs.append(_runtime_def(db, word, info))
    return defs


def _runtime_def(db, key, info):
    t = _ns_type(info)
    info = info if isinstance(info, dict) else {}
    name = info.get("name") if isinstance(info.get("name"), str) and info.get("name") else key
    mod = info.get("module") if isinstance(info.get("module"), str) else ""
    full = "%s.%s" % (mod, name) if mod else name
    doc = info.get("value") if isinstance(info.get("value"), str) else ""
    return db.make(key, t, full, "", 0, 0, "%s (runtime)" % t, doc)


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------

def _skip_string(text, i):
    """Index just past the string literal starting at text[i]; None if unterminated."""
    q3 = text[i:i + 3]
    quote = q3 if q3 in ("'''", '"""') else text[i]
    j = i + len(quote)
    n = len(text)
    while j < n:
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if len(quote) == 1 and ch == "\n":
            return j
        if text.startswith(quote, j):
            return j + len(quote)
        j += 1
    return None


def call_context(lines, line, col):
    """(paren offset, text, argument segments) of the call enclosing the cursor, or None."""
    text = "\n".join(lines[:line - 1] + [lines[line - 1][:col]])
    stack = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "#":
            nl = text.find("\n", i)
            if nl < 0:
                return None
            i = nl
            continue
        if ch in "'\"":
            j = _skip_string(text, i)
            if j is None:
                return None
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
    for ch, off, commas in reversed(stack):
        if ch != "(":
            continue
        stripped = text[:off].rstrip()
        if not stripped or not (_is_ident_char(stripped[-1]) or stripped[-1] in ")]"):
            continue
        m = re.search(r"(\w+)$", stripped)
        if m and m.group(1) in KEYWORD_SET and m.group(1) not in ("True", "False", "None"):
            continue
        if re.search(r"\b(def|class)\s+\w+$", stripped):
            return None
        bounds = [off + 1] + [c + 1 for c in commas] + [len(text) + 1]
        segs = [text[bounds[k]:bounds[k + 1] - 1] for k in range(len(bounds) - 1)]
        return off, text, segs
    return None


class SigParam:
    __slots__ = ("name", "kind", "text")

    def __init__(self, name, kind, text):
        self.name = name
        self.kind = kind  # posonly, pos, kwonly, var, kw, marker
        self.text = text


def _render(name, ann, default):
    t = name
    if ann:
        t += ": " + ann
    if default is not None:
        t += "=" + default
    return t


def _unparse(node):
    try:
        return ast.unparse(node)
    except Exception:
        return "..."


def ast_sig_params(node, drop_first):
    a = node.args
    pos = [(x, "posonly") for x in a.posonlyargs] + [(x, "pos") for x in a.args]
    defaults = [None] * (len(pos) - len(a.defaults)) + list(a.defaults)
    items = list(zip(pos, defaults))
    if drop_first and items:
        items = items[1:]
    out = []
    had_posonly = False
    for (arg, kind), d in items:
        if kind == "pos" and had_posonly:
            out.append(SigParam("/", "marker", "/"))
            had_posonly = False
        if kind == "posonly":
            had_posonly = True
        ann = _unparse(arg.annotation) if arg.annotation is not None else None
        out.append(SigParam(arg.arg, kind, _render(arg.arg, ann,
                                                   _unparse(d) if d is not None else None)))
    if had_posonly:
        out.append(SigParam("/", "marker", "/"))
    if a.vararg:
        ann = _unparse(a.vararg.annotation) if a.vararg.annotation is not None else None
        out.append(SigParam(a.vararg.arg, "var", _render("*" + a.vararg.arg, ann, None)))
    elif a.kwonlyargs:
        out.append(SigParam("*", "marker", "*"))
    for arg, d in zip(a.kwonlyargs, a.kw_defaults):
        ann = _unparse(arg.annotation) if arg.annotation is not None else None
        out.append(SigParam(arg.arg, "kwonly", _render(arg.arg, ann,
                                                       _unparse(d) if d is not None else None)))
    if a.kwarg:
        ann = _unparse(a.kwarg.annotation) if a.kwarg.annotation is not None else None
        out.append(SigParam(a.kwarg.arg, "kw", _render("**" + a.kwarg.arg, ann, None)))
    return out


def real_sig_params(obj):
    try:
        sig = inspect.signature(obj)
    except (TypeError, ValueError):
        return None, None
    kinds = {inspect.Parameter.POSITIONAL_ONLY: "posonly",
             inspect.Parameter.POSITIONAL_OR_KEYWORD: "pos",
             inspect.Parameter.VAR_POSITIONAL: "var",
             inspect.Parameter.KEYWORD_ONLY: "kwonly",
             inspect.Parameter.VAR_KEYWORD: "kw"}
    out = []
    had_posonly = False
    had_var = False
    for p in sig.parameters.values():
        kind = kinds[p.kind]
        if kind != "posonly" and had_posonly:
            out.append(SigParam("/", "marker", "/"))
            had_posonly = False
        if kind == "posonly":
            had_posonly = True
        if kind == "var":
            had_var = True
        if kind == "kwonly" and not had_var:
            out.append(SigParam("*", "marker", "*"))
            had_var = True
        ann = None
        if p.annotation is not inspect.Parameter.empty:
            ann = inspect.formatannotation(p.annotation)
        default = None
        if p.default is not inspect.Parameter.empty:
            try:
                default = repr(p.default)
            except Exception:
                default = "..."
        prefix = "*" if kind == "var" else "**" if kind == "kw" else ""
        out.append(SigParam(p.name, kind, _render(prefix + p.name, ann, default)))
    if had_posonly:
        out.append(SigParam("/", "marker", "/"))
    ret = None
    if sig.return_annotation is not inspect.Signature.empty:
        ret = inspect.formatannotation(sig.return_annotation)
    return out, ret


_KW_ARG_RE = re.compile(r"^\s*([A-Za-z_]\w*)\s*=(?!=)")


def param_index(params, segs):
    """Index of the parameter the cursor (in the last segment) is bound to."""
    def kind_of(seg):
        m = _KW_ARG_RE.match(seg)
        if m:
            return "kw", m.group(1)
        st = seg.lstrip()
        if st.startswith("**"):
            return "kwunpack", None
        if st.startswith("*"):
            return "star", None
        return "pos", None

    positional = [i for i, p in enumerate(params) if p.kind in ("posonly", "pos")]
    var = next((i for i, p in enumerate(params) if p.kind == "var"), None)
    kwarg = next((i for i, p in enumerate(params) if p.kind == "kw"), None)
    npos = 0
    seen_kw = False
    for seg in segs[:-1]:
        k, _ = kind_of(seg)
        if k == "pos":
            if seen_kw:
                return None
            npos += 1
        elif k == "star":
            return None
        else:
            seen_kw = True
    k, name = kind_of(segs[-1])
    if k == "kw":
        for i, p in enumerate(params):
            if p.name == name and p.kind in ("pos", "kwonly"):
                return i
        return kwarg
    if k == "kwunpack":
        return kwarg
    if k == "star":
        return var
    if seen_kw:
        return None
    if npos < len(positional):
        return positional[npos]
    return var


def _sig_from_function(f, name=None, drop=None):
    node = f.node
    drop_first = f.bound if drop is None else drop
    params = ast_sig_params(node, drop_first)
    ret = _unparse(node.returns) if node.returns is not None else None
    return {"name": name or node.name, "params": params, "ret": ret,
            "doc": ast.get_docstring(node) or "", "path": f.analyzer.path,
            "line": node.lineno, "kw": "def"}


def _class_init(cls):
    for c in class_mro(cls):
        if isinstance(c, LocalClass):
            sc = c.analyzer.scope_of(c.node, c.scope)
            bs = [b for b in sc.reaching("__init__") if b.kind == "def"]
            if bs:
                return LocalFunction(c.analyzer, bs[-1].node, sc)
        else:
            return c
    return None


def signature_infos(v):
    out = []
    if isinstance(v, LocalFunction):
        out.append(_sig_from_function(v))
    elif isinstance(v, LocalClass):
        init = _class_init(v)
        doc = ast.get_docstring(v.node) or ""
        if isinstance(init, LocalFunction):
            info = _sig_from_function(init, v.node.name, True)
            info["doc"] = doc or info["doc"]
        else:
            info = {"name": v.node.name, "params": [], "ret": None, "doc": doc}
            if isinstance(init, RealObj) and init.obj is not object:
                params, _ = real_sig_params(init.obj)
                info["params"] = params or []
        info.update(path=v.analyzer.path, line=v.node.lineno, kw="class", ret=None)
        out.append(info)
    elif isinstance(v, Instance) and isinstance(v.cls, LocalClass):
        for m in get_attr(v, "__call__"):
            if isinstance(m, LocalFunction):
                out.append(_sig_from_function(m))
    elif isinstance(v, RealObj) and callable(v.obj) and not isinstance(v.obj, type(None)):
        params, ret = real_sig_params(v.obj)
        if params is not None:
            n = getattr(v.obj, "__name__", None) or type(v.obj).__name__
            out.append({"name": n, "params": params, "ret": ret, "doc": _getdoc(v.obj),
                        "path": "", "line": 0,
                        "kw": "class" if inspect.isclass(v.obj) else "def"})
    return out


def parse_callee(text):
    """Longest suffix of text that is a callable expression (name, attribute, call...)."""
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
        if isinstance(node, (ast.Name, ast.Attribute, ast.Call, ast.Subscript)):
            return node
    return None


def signatures(path, line, col):
    lines, cur = read_source(path, line, col)
    ctx = call_context(lines, line, col)
    if ctx is None:
        return []
    off, text, segs = ctx
    before = text[:off]
    pline = before.count("\n") + 1
    recv_text = before.split("\n")[-1]
    node = parse_callee(recv_text)
    if node is None:
        return []
    an = Analyzer(lines, path)
    _ANALYZERS[an.path] = an
    an.build()
    scope = an.scope_at(pline)
    values = an.infer_expr(node, scope, (pline, 0))
    root = project_root(path)
    db = DefBuilder(root)
    infos = []
    for v in values:
        infos += signature_infos(v)
    out = []
    for info in infos:
        params = info["params"]
        texts = [p.text for p in params]
        desc = "%s %s(%s)" % (info["kw"], info["name"], ", ".join(texts))
        if info.get("ret"):
            desc += " -> " + info["ret"]
        mp = db.rel(info["path"]) if info["path"] else ""
        out.append(((mp, info["line"]), {
            "name": info["name"], "params": texts, "index": param_index(params, segs),
            "description": desc, "docstring": info["doc"] or ""}))
    out.sort(key=lambda t: t[0])
    return [d for _, d in out]


# ---------------------------------------------------------------------------
# Project files / references / search / names
# ---------------------------------------------------------------------------

_SKIP_DIRS = {"__pycache__", "node_modules", "site-packages", "venv", "env"}


def project_files(root):
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in _SKIP_DIRS)
        for f in sorted(files):
            if f.endswith(".py"):
                out.append(os.path.abspath(os.path.join(d, f)))
    return out


def name_occurrences(an, word):
    """(line, char col, is_definition) of identifier `word` in analyzer `an`."""
    out = set()
    for node in ast.walk(an.tree):
        if isinstance(node, ast.Name) and node.id == word:
            out.add((node.lineno, DefBuilder.char_col(an, node.lineno, node.col_offset),
                     not isinstance(node.ctx, ast.Load)))
        elif isinstance(node, ast.Attribute) and node.attr == word:
            ln = node.end_lineno
            c = DefBuilder.char_col(an, ln, node.end_col_offset) - len(word)
            out.add((ln, c, not isinstance(node.ctx, ast.Load)))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                and node.name == word:
            out.add((node.lineno, DefBuilder.name_col(an, node), True))
        elif isinstance(node, ast.arg) and node.arg == word:
            out.add((node.lineno, DefBuilder.char_col(an, node.lineno, node.col_offset), True))
        elif isinstance(node, ast.alias) and getattr(node, "lineno", None):
            ln = node.lineno
            text = an.lines[ln - 1] if ln <= len(an.lines) else ""
            c0 = DefBuilder.char_col(an, ln, node.col_offset)
            if node.asname == word:
                m = re.compile(r"\bas\s+(%s)\b" % re.escape(word)).search(text, c0)
                if m:
                    out.add((ln, m.start(1), True))
            parts = node.name.split(".")
            pos = c0
            for k, part in enumerate(parts):
                if part == word:
                    out.add((ln, pos, node.asname is None and k == 0))
                pos += len(part) + 1
    return sorted(out)


def _identity(an, db, line, start, word):
    try:
        items = None
        hit = _find_node(an, line, start, word)
        if hit is not None and hit[0] == "aliaspart":
            al, prefix = hit[1]
            if isinstance(_import_parent(an, al), ast.Import) and al.asname is None \
                    and "." not in prefix:
                b = _binding_for_target(an, al)
                items = [b] if b is not None else None
        if items is None:
            items = resolve_items(an, "goto", line, start, word)
    except Exception:
        return frozenset()
    keys = set()
    for it in items:
        if it is None:
            continue
        r = follow_import(it, set())
        for x in (r if r else [it]):
            try:
                d = db.for_item(x)
            except Exception:
                d = None
            if d is not None:
                keys.add((d["module_path"], d["line"], d["column"], d["name"]))
    return frozenset(keys)


def references(path, line, col, scope="file"):
    lines, cur = read_source(path, line, col)
    found = _cursor_word(cur, col)
    if found is None or in_string_or_comment(cur[:found[0]]):
        return []
    start, word = found
    if word in KEYWORD_SET:
        return []
    root = project_root(path)
    db = DefBuilder(root)
    an = Analyzer(lines, path)
    _ANALYZERS[an.path] = an
    an.build()
    an.ensure_all_scopes()
    target = _identity(an, db, line, start, word)
    analyzers = [an]
    if scope == "project":
        for f in project_files(root):
            if f == an.path:
                continue
            try:
                with open(f, "rb") as fh:
                    if word.encode("utf-8") not in fh.read():
                        continue
            except OSError:
                continue
            a = analyzer_for_file(f)
            if a is not None:
                a.ensure_all_scopes()
                analyzers.append(a)
    out = []
    for a in analyzers:
        for ln, c, is_def in name_occurrences(a, word):
            ident = _identity(a, db, ln, c, word)
            if target:
                if not (ident & target):
                    continue
            elif a is not an or ident:
                continue
            out.append({"module_path": db.rel(a.path), "line": ln, "column": c,
                        "is_definition": bool(is_def)})
    out.sort(key=lambda r: (r["module_path"], r["line"], r["column"]))
    return out


def _strip_doc(d):
    d = dict(d)
    d.pop("docstring", None)
    return d


def search(query, root):
    db = DefBuilder(root)
    q = query.lower()
    out = []
    seen = set()
    for f in project_files(root):
        an = analyzer_for_file(f)
        if an is None or an.module_scope is None:
            continue
        todo = [an.module_scope]
        while todo:
            sc = todo.pop()
            for name, lst in sc.bindings.items():
                if q not in name.lower():
                    continue
                for b in lst:
                    if b.kind not in ("def", "class", "assign"):
                        continue
                    if b.kind == "assign" and sc.kind != "module":
                        continue
                    try:
                        d = db.for_binding(b)
                    except Exception:
                        continue
                    k = (d["module_path"], d["line"], d["column"], d["name"])
                    if k in seen:
                        continue
                    seen.add(k)
                    n = name.lower()
                    rank = 0 if n == q else 1 if n.startswith(q) else 2
                    out.append(((rank, d["module_path"], d["line"], d["column"]), _strip_doc(d)))
            for lst in sc.bindings.values():
                for b in lst:
                    if b.kind == "class" and b.scope is sc:
                        todo.append(an.scope_of(b.node, sc))
    out.sort(key=lambda t: t[0])
    return [d for _, d in out]


def names(path, all_scopes=False):
    read_source(path, 1, 0)
    root = project_root(path)
    db = DefBuilder(root)
    an = analyzer_for_file(path)
    if an is None:
        raise SithError("cannot read file: %s" % path)
    scopes = [an.module_scope]
    if all_scopes:
        an.ensure_all_scopes()
        scopes = list(an.scopes.values())
    out = []
    seen = set()
    for sc in scopes:
        for lst in sc.bindings.values():
            for b in lst:
                if b.kind in ("real", "alias"):
                    continue
                try:
                    d = db.for_binding(b)
                except Exception:
                    continue
                k = (d["line"], d["column"], d["name"])
                if k in seen:
                    continue
                seen.add(k)
                d["is_definition"] = True
                out.append(d)
    out.sort(key=lambda d: (d["line"], d["column"]))
    return out


# ---------------------------------------------------------------------------
# refactoring


import difflib


class Doc:
    """Source text of a file with line/column <-> offset helpers."""

    def __init__(self, path, text=None):
        self.path = os.path.abspath(path)
        if text is None:
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError as e:
                raise SithError("cannot read file: %s" % e)
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                raise SithError("file is not valid UTF-8: %s" % path)
        self.text = text
        self.starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                self.starts.append(i + 1)
        self._tree = None

    def line_text(self, ln):
        s = self.starts[ln - 1]
        e = self.starts[ln] - 1 if ln < len(self.starts) else len(self.text)
        return self.text[s:e].rstrip("\r")

    def off(self, ln, col):
        return self.starts[ln - 1] + col

    def boff(self, ln, bcol):
        lt = self.line_text(ln)
        return self.starts[ln - 1] + len(lt.encode("utf-8")[:bcol].decode("utf-8", "ignore"))

    def node_span(self, node):
        return (self.boff(node.lineno, node.col_offset),
                self.boff(node.end_lineno, node.end_col_offset))

    def stmt_start(self, st):
        decs = getattr(st, "decorator_list", None)
        if decs:
            first = min(decs, key=lambda d: (d.lineno, d.col_offset))
            ln = first.lineno
            lt = self.line_text(ln)
            at = lt.find("@")
            if at >= 0:
                return self.starts[ln - 1] + at
        return self.boff(st.lineno, st.col_offset)

    def pos(self, off):
        import bisect
        ln = bisect.bisect_right(self.starts, off)
        return ln, off - self.starts[ln - 1]

    @property
    def tree(self):
        if self._tree is None:
            try:
                self._tree = ast.parse(self.text)
            except (SyntaxError, ValueError) as e:
                raise SithError("cannot parse %s: %s" % (self.path, e))
        return self._tree


def apply_edits(text, edits):
    seen = {}
    for s, e, r in edits:
        seen[(s, e)] = r
    out = text
    last = None
    for (s, e), r in sorted(seen.items(), key=lambda t: t[0], reverse=True):
        if last is not None and e > last:
            raise SithError("overlapping edits")
        out = out[:s] + r + out[e:]
        last = s
    return out


def check_identifier(name):
    if not name or not name.isidentifier() or keyword.iskeyword(name):
        raise SithError("invalid identifier: %r" % name)


def parent_map(tree):
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    return parents


def emit_refactor(changes, renames, diff, root):
    """changes: abs path -> (old text, new text); renames: rel old -> rel new."""
    db = DefBuilder(root)
    changed = {}
    olds = {}
    for p in sorted(changes):
        old, new, edits = changes[p]
        if old != new:
            rel = db.rel(p)
            changed[rel] = new
            olds[rel] = (old, edits)
    if not diff:
        _write_json({"changed_files": changed, "renames": renames})
        return

    def renamed(rel):
        for o, n in renames.items():
            if rel == o:
                return n
            if rel.startswith(o + "/"):
                return n + rel[len(o):]
        return rel

    out = []
    for o, n in sorted(renames.items()):
        out.append("rename from %s\n" % o)
        out.append("rename to %s\n" % n)
    for rel in sorted(changed):
        out += edit_diff(olds[rel][0], olds[rel][1], "a/" + rel, "b/" + renamed(rel))
    sys.stdout.buffer.write("".join(out).encode("utf-8"))
    sys.stdout.flush()


def edit_diff(old, edits, a, b, context=3):
    """Unified diff whose hunks follow the edited regions."""
    lines = old.splitlines(True)
    starts = [0]
    for l in lines:
        starts.append(starts[-1] + len(l))
    import bisect

    def line_of(off):
        return max(bisect.bisect_right(starts, off) - 1, 0)

    uniq = {}
    for s, e, r in edits:
        uniq[(s, e)] = r
    regions = []
    for (s, e), r in sorted(uniq.items()):
        l1 = line_of(s)
        if e > s and e == starts[line_of(e)] and line_of(e) > l1:
            l2 = line_of(e)
        elif s == e and s == starts[l1]:
            l2 = l1
        else:
            l2 = min(line_of(e) + 1, len(lines))
        if regions and (l1 < regions[-1][1] or (l1 == regions[-1][1] and l2 > l1
                                                and regions[-1][1] > regions[-1][0])):
            regions[-1][1] = max(regions[-1][1], l2)
            regions[-1][2].append((s, e, r))
        else:
            regions.append([l1, l2, [(s, e, r)]])
    reg = []
    for l1, l2, eds in regions:
        base = starts[l1]
        seg = old[base:starts[l2]]
        new_seg = apply_edits(seg, [(s - base, e - base, r) for s, e, r in eds])
        reg.append((l1, l2, seg.splitlines(True), new_seg.splitlines(True)))
    groups = []
    for r in reg:
        if groups and r[0] - groups[-1][-1][1] <= 2 * context:
            groups[-1].append(r)
        else:
            groups.append([r])
    out = []
    if not groups:
        return out
    out.append("--- %s\n" % a)
    out.append("+++ %s\n" % b)
    delta = 0
    body_delta = {}
    acc = 0
    for g in groups:
        for r in g:
            body_delta[id(r)] = acc
            acc += len(r[3]) - len(r[2])

    def fix(l):
        return l if l.endswith("\n") else l + "\n\\ No newline at end of file\n"

    for g in groups:
        o1 = max(g[0][0] - context, 0)
        o2 = min(g[-1][1] + context, len(lines))
        delta = body_delta[id(g[0])]
        hunk = []
        cur = o1
        ocount = ncount = 0
        for l1, l2, ol, nl_ in g:
            for l in lines[cur:l1]:
                hunk.append(" " + fix(l))
                ocount += 1
                ncount += 1
            for l in ol:
                hunk.append("-" + fix(l))
                ocount += 1
            for l in nl_:
                hunk.append("+" + fix(l))
                ncount += 1
            cur = l2
        for l in lines[cur:o2]:
            hunk.append(" " + fix(l))
            ocount += 1
            ncount += 1
        ostart = o1 + 1 if ocount else o1
        n1 = o1 + delta
        nstart = n1 + 1 if ncount else n1
        out.append("@@ -%d,%d +%d,%d @@\n" % (ostart, ocount, nstart, ncount))
        out += hunk
    return out


def _cursor_name(path, line, col):
    lines, cur = read_source(path, line, col)
    found = _cursor_word(cur, col)
    if found is None or in_string_or_comment(cur[:found[0]]) or found[1] in KEYWORD_SET:
        raise SithError("no name at cursor")
    start, word = found
    an = Analyzer(lines, path)
    _ANALYZERS[an.path] = an
    an.build()
    an.ensure_all_scopes()
    return an, start, word


# ----------------------------------------------------------------- rename


def _module_file(m):
    """(path, is_package_dir) of a local module value, or None."""
    if isinstance(m, LocalModule):
        p = m.analyzer.path
        if os.path.basename(p) == "__init__.py":
            return os.path.dirname(p), True
        return p, False
    if isinstance(m, NamespacePkg):
        return getattr(m, "path", None), True
    return None


def _module_target(an, line, start, word):
    hit = _find_node(an, line, start, word)
    if hit is None:
        return None
    kind, node = hit
    m = None
    if kind == "aliaspart":
        al, prefix = node
        if isinstance(_import_parent(an, al), ast.ImportFrom):
            return None
        m = an.resolve_module(prefix)
    elif kind == "frompart":
        st, prefix = node
        m = an.resolve_module(prefix, st.level)
    elif kind == "name" and isinstance(node.ctx, ast.Load):
        items = resolve_items(an, "goto", line, start, word)
        if len(items) == 1 and isinstance(items[0], Binding) and items[0].kind == "import":
            al = items[0].tnode
            if al is not None and al.asname is None:
                m = an.resolve_module(word)
        if m is None:
            return None
    else:
        return None
    if m is None:
        raise SithError("cannot resolve module %r" % word)
    mf = _module_file(m)
    if mf is None or mf[0] is None:
        raise SithError("cannot rename a module outside the project: %r" % word)
    return mf


def _dotted_of(path, root):
    rel = os.path.relpath(path, root)
    parts = rel.replace(os.sep, "/").split("/")
    if parts[-1].endswith(".py"):
        parts[-1] = parts[-1][:-3]
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return parts


def _file_package(path, root):
    parts = _dotted_of(path, root)
    if os.path.basename(path) == "__init__.py":
        return parts
    return parts[:-1]


def _rename_module(mf, new_name, root, diff):
    mpath, is_pkg = mf
    root = os.path.abspath(root)
    if not _within(mpath, root):
        raise SithError("cannot rename a module outside the project")
    parent = os.path.dirname(mpath)
    newpath = os.path.join(parent, new_name if is_pkg else new_name + ".py")
    if os.path.exists(newpath):
        raise SithError("cannot rename: %s already exists" % os.path.relpath(newpath, root))
    if not is_pkg and os.path.isdir(os.path.join(parent, new_name)):
        raise SithError("cannot rename: package %s already exists" % new_name)
    abs_parts = _dotted_of(mpath if not is_pkg else os.path.join(mpath, "__init__.py"), root)
    k = len(abs_parts) - 1
    old = abs_parts[k]
    changes = {}
    for f in project_files(root):
        try:
            doc = Doc(f)
        except SithError:
            continue
        if old not in doc.text:
            continue
        try:
            tree = doc.tree
        except SithError:
            continue
        edits = []
        refs_from = []
        fpkg = _file_package(f, root)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for al in node.names:
                    parts = al.name.split(".")
                    if parts[:k + 1] != abs_parts:
                        continue
                    c = doc.boff(al.lineno, al.col_offset) + sum(len(p) + 1 for p in parts[:k])
                    edits.append((c, c + len(old), new_name))
                    if al.asname is None:
                        if k == 0:
                            refs_from.append((al.lineno, doc.pos(c)[1]))
                        else:
                            for sub in ast.walk(tree):
                                if isinstance(sub, ast.Attribute) and sub.attr == old \
                                        and _dotted_expr(sub.value) == ".".join(parts[:k]):
                                    e = doc.boff(sub.end_lineno, sub.end_col_offset)
                                    edits.append((e - len(old), e, new_name))
            elif isinstance(node, ast.ImportFrom):
                written = (node.module or "").split(".") if node.module else []
                if node.level:
                    base = fpkg[:len(fpkg) - (node.level - 1)] if node.level > 1 else list(fpkg)
                    if node.level - 1 > len(fpkg):
                        continue
                else:
                    base = []
                mparts = base + written
                if mparts[:k + 1] == abs_parts:
                    idx = k - len(base)
                    if idx >= 0:
                        s0 = doc.boff(node.lineno, node.col_offset)
                        m = re.compile(r"from\s+\.*\s*").match(doc.text, s0)
                        if m:
                            c = m.end() + sum(len(p) + 1 for p in written[:idx])
                            if doc.text[c:c + len(old)] == old:
                                edits.append((c, c + len(old), new_name))
                elif mparts == abs_parts[:k]:
                    for al in node.names:
                        if al.name == old:
                            c = doc.boff(al.lineno, al.col_offset)
                            edits.append((c, c + len(old), new_name))
                            if al.asname is None:
                                refs_from.append((al.lineno, doc.pos(c)[1]))
        for ln, c in refs_from:
            try:
                refs = references(f, ln, c, "file")
            except Exception:
                refs = []
            for r in refs:
                s = doc.off(r["line"], r["column"])
                if doc.text[s:s + len(old)] == old:
                    edits.append((s, s + len(old), new_name))
        if edits:
            changes[f] = (doc.text, apply_edits(doc.text, edits), edits)
    rel_old = os.path.relpath(mpath, root).replace(os.sep, "/")
    rel_new = os.path.relpath(newpath, root).replace(os.sep, "/")
    emit_refactor(changes, {rel_old: rel_new}, diff, root)


def _dotted_expr(e):
    if isinstance(e, ast.Name):
        return e.id
    if isinstance(e, ast.Attribute):
        b = _dotted_expr(e.value)
        return b + "." + e.attr if b else None
    return None


def rename(path, line, col, new_name, diff=False):
    check_identifier(new_name)
    an, start, word = _cursor_name(path, line, col)
    root = project_root(path)
    mf = _module_target(an, line, start, word)
    if mf is not None:
        return _rename_module(mf, new_name, root, diff)
    refs = references(path, line, col, "project")
    if not refs:
        raise SithError("no name at cursor")
    if new_name == word:
        return emit_refactor({}, {}, diff, root)
    by_file = {}
    for r in refs:
        by_file.setdefault(os.path.join(root, r["module_path"]), []).append(r)
    changes = {}
    for f, rs in by_file.items():
        doc = Doc(f)
        a = an if os.path.abspath(f) == an.path else analyzer_for_file(f)
        edits = []
        for r in rs:
            s = doc.off(r["line"], r["column"])
            if doc.text[s:s + len(word)] != word:
                continue
            j = s - 1
            while j >= 0 and doc.text[j] in " \t\\\r\n":
                j -= 1
            is_attr = j >= 0 and doc.text[j] == "."
            if not is_attr and a is not None:
                _check_collision(a, r["line"], new_name)
            edits.append((s, s + len(word), new_name))
        if edits:
            changes[f] = (doc.text, apply_edits(doc.text, edits), edits)
    emit_refactor(changes, {}, diff, root)


def _check_collision(an, line, new_name):
    try:
        scope = an.scope_at(line)
    except Exception:
        return
    scopes = [scope]
    if scope.node is not None and isinstance(scope.node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                                          ast.ClassDef)) \
            and getattr(scope.node, "lineno", None) == line and scope.parent is not None:
        scopes.append(scope.parent)
    for sc in scopes:
        for s, _ in sc.chain():
            if s.bindings.get(new_name):
                raise SithError("rename would collide with existing name %r" % new_name)


# ----------------------------------------------------------------- inline

_BINPREC = {ast.BitOr: 7, ast.BitXor: 8, ast.BitAnd: 9, ast.LShift: 10, ast.RShift: 10,
            ast.Add: 11, ast.Sub: 11, ast.Mult: 12, ast.Div: 12, ast.FloorDiv: 12,
            ast.Mod: 12, ast.MatMult: 12, ast.Pow: 14}
ATOM = 16


def expr_prec(e):
    if isinstance(e, (ast.NamedExpr, ast.Yield, ast.YieldFrom, ast.Starred)):
        return 0
    if isinstance(e, ast.Lambda):
        return 1
    if isinstance(e, ast.IfExp):
        return 2
    if isinstance(e, ast.BoolOp):
        return 3 if isinstance(e.op, ast.Or) else 4
    if isinstance(e, ast.UnaryOp):
        return 5 if isinstance(e.op, ast.Not) else 13
    if isinstance(e, ast.Compare):
        return 6
    if isinstance(e, ast.BinOp):
        return _BINPREC.get(type(e.op), 11)
    if isinstance(e, ast.Await):
        return 15
    return ATOM


def required_prec(parent, child):
    """(minimum precedence, strict) the child must have in this position."""
    if isinstance(parent, ast.BinOp):
        p = _BINPREC.get(type(parent.op), 11)
        if isinstance(parent.op, ast.Pow):
            return (p + 1, False) if child is parent.left else (13, False)
        return (p, False) if child is parent.left else (p + 1, False)
    if isinstance(parent, ast.UnaryOp):
        return (5, False) if isinstance(parent.op, ast.Not) else (13, False)
    if isinstance(parent, ast.BoolOp):
        p = 3 if isinstance(parent.op, ast.Or) else 4
        return (p, False) if child is parent.values[0] else (p + 1, False)
    if isinstance(parent, ast.Compare):
        return (7, False)
    if isinstance(parent, (ast.Attribute, ast.Subscript)) and child is parent.value:
        return (ATOM, True)
    if isinstance(parent, ast.Call) and child is parent.func:
        return (ATOM, True)
    if isinstance(parent, ast.Await):
        return (15, False)
    if isinstance(parent, ast.IfExp):
        return (2, False) if child is parent.orelse else (3, False)
    if isinstance(parent, ast.Starred):
        return (7, False)
    if isinstance(parent, ast.comprehension):
        return (3, False) if child is not parent.iter else (3, False)
    return (1, False)


def needs_parens(value, text, parent, child):
    if "\n" in text:
        return True
    if isinstance(value, ast.Tuple) and not text.startswith("("):
        return True
    need, strict = required_prec(parent, child)
    if strict and isinstance(value, ast.Constant) and isinstance(value.value, (int, float, complex)) \
            and not isinstance(value.value, bool):
        return True
    return expr_prec(value) < need


def inline(path, line, col, diff=False):
    an, start, word = _cursor_name(path, line, col)
    root = project_root(path)
    items = resolve_items(an, "goto", line, start, word)
    bs = [b for b in items if isinstance(b, Binding)]
    if not bs:
        raise SithError("cannot find definition of %r" % word)
    if any(b.kind in ("def", "class") for b in bs):
        raise SithError("cannot inline a function/class definition")
    if len(bs) > 1:
        raise SithError("cannot inline %r: it has multiple definitions" % word)
    b = bs[0]
    st = b.node
    if b.kind != "assign" or b.scope.analyzer is not an or not (
            (isinstance(st, ast.Assign) and len(st.targets) == 1
             and isinstance(st.targets[0], ast.Name))
            or (isinstance(st, ast.AnnAssign) and st.value is not None
                and isinstance(st.target, ast.Name))):
        raise SithError("can only inline a simple assignment (x = <expr>)")
    doc = Doc(path)
    tree = doc.tree
    # locate the same statement in our fresh tree
    target = None
    for node in ast.walk(tree):
        if type(node) is type(st) and node.lineno == st.lineno and node.col_offset == st.col_offset:
            target = node
            break
    if target is None:
        raise SithError("cannot locate definition")
    tname = target.targets[0] if isinstance(target, ast.Assign) else target.target
    tline, tcol = tname.lineno, doc.boff(tname.lineno, tname.col_offset) - doc.starts[tname.lineno - 1]
    refs = references(path, tline, tcol, "file")
    uses = [r for r in refs if not r["is_definition"]]
    others = [r for r in refs if r["is_definition"] and (r["line"], r["column"]) != (tline, tcol)]
    if others:
        raise SithError("cannot inline %r: it is assigned more than once" % word)
    if not uses:
        raise SithError("name has no references to inline")
    value = target.value
    vtext = ast.get_source_segment(doc.text, value)
    parents = parent_map(tree)
    names_at = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == word:
            names_at[doc.boff(node.lineno, node.col_offset)] = node
    edits = []
    for r in uses:
        s = doc.off(r["line"], r["column"])
        node = names_at.get(s)
        if node is None:
            raise SithError("cannot inline reference at %d:%d" % (r["line"], r["column"]))
        par = parents.get(node)
        rep = vtext
        if needs_parens(value, vtext, par, node):
            rep = "(" + vtext + ")"
        edits.append((s, s + len(word), rep))
    edits.append(_delete_stmt(doc, target, parents))
    new = apply_edits(doc.text, edits)
    emit_refactor({doc.path: (doc.text, new, edits)}, {}, diff, root)


def _delete_stmt(doc, st, parents):
    s = doc.stmt_start(st)
    e = doc.boff(st.end_lineno, st.end_col_offset)
    ls = doc.starts[st.lineno - 1]
    before = doc.text[ls:s]
    le = doc.text.find("\n", e)
    le = len(doc.text) if le < 0 else le
    after = doc.text[e:le]
    owner = parents.get(st)
    body = None
    if owner is not None:
        for field in ("body", "orelse", "finalbody"):
            lst = getattr(owner, field, None)
            if isinstance(lst, list) and any(x is st for x in lst):
                body = lst
    only = body is not None and len(body) == 1 and not isinstance(owner, ast.Module)
    if before.strip() == "" and (after.strip() == "" or after.strip().startswith("#")):
        if only:
            return (s, e, "pass")
        return (ls, min(le + 1, len(doc.text)), "")
    m = re.compile(r"\s*;\s*").match(doc.text, e)
    if m:
        return (s, m.end(), "")
    if only:
        return (s, e, "pass")
    return (s, e, "")


# ----------------------------------------------------------------- extract


def _parse_until(s):
    m = re.match(r"^(\d+):(\d+)$", s or "")
    if not m:
        raise SithError("invalid --until position: %r (expected LINE:COL)" % s)
    return int(m.group(1)), int(m.group(2))


def _selection(doc, line, col, until):
    nlines = len(doc.starts)
    ul, uc = until
    for ln, c in ((line, col), (ul, uc)):
        if ln < 1 or ln > nlines:
            raise SithError("line out of range: %d" % ln)
        if c < 0 or c > len(doc.line_text(ln)):
            raise SithError("column out of range: %d" % c)
    s, e = doc.off(line, col), doc.off(ul, uc)
    if e <= s:
        raise SithError("empty selection")
    return s, e


def _only_ws_parens(text, ch):
    return all(c.isspace() or c == ch for c in text)


def extract_variable(path, line, col, until, name, diff=False):
    check_identifier(name)
    read_source(path, line, col)
    root = project_root(path)
    doc = Doc(path)
    s, e = _selection(doc, line, col, until)
    tree = doc.tree
    parents = parent_map(tree)
    best = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.expr) or not hasattr(node, "lineno"):
            continue
        if isinstance(getattr(node, "ctx", None), (ast.Store, ast.Del)):
            continue
        if isinstance(node, (ast.Starred, ast.Slice)):
            continue
        if isinstance(parents.get(node), ast.JoinedStr):
            continue
        ns, ne = doc.node_span(node)
        if ns < s or ne > e:
            continue
        pre, post = doc.text[s:ns], doc.text[ne:e]
        if not (_only_ws_parens(pre, "(") and _only_ws_parens(post, ")")
                and pre.count("(") == post.count(")")):
            continue
        if best is None or (ne - ns) > (best[2] - best[1]):
            best = (node, ns, ne)
    if best is None:
        raise SithError("selection is not a complete expression")
    node = best[0]
    stmt = node
    while stmt is not None and not isinstance(stmt, ast.stmt):
        stmt = parents.get(stmt)
    if stmt is None:
        raise SithError("selection is not inside a statement")
    sel = doc.text[s:e].strip()
    try:
        ast.parse("(" + sel + ")", mode="eval")
    except SyntaxError:
        raise SithError("selection is not a complete expression")
    if "\n" in sel and not (sel.startswith("(") and sel.endswith(")")):
        sel = "(" + sel + ")"
    ss = doc.stmt_start(stmt)
    sline = doc.pos(ss)[0]
    ls = doc.starts[sline - 1]
    lt = doc.line_text(sline)
    indent = lt[:len(lt) - len(lt.lstrip())]
    nl = "\r\n" if doc.text[ls:].split("\n", 1)[0].endswith("\r") else "\n"
    edits = [(s, e, name), (ls, ls, indent + name + " = " + sel + nl)]
    new = apply_edits(doc.text, edits)
    emit_refactor({doc.path: (doc.text, new, edits)}, {}, diff, root)


_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
                ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _stmt_lists(tree):
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody", "handlers", "cases"):
            lst = getattr(node, field, None)
            if isinstance(lst, list) and lst and isinstance(lst[0], ast.stmt):
                yield node, lst
        if isinstance(node, (ast.ExceptHandler, getattr(ast, "match_case", ast.ExceptHandler))):
            lst = getattr(node, "body", None)


def _own_nodes(stmts):
    """Walk nodes in statements without descending into nested scopes."""
    todo = list(stmts)
    while todo:
        n = todo.pop()
        yield n
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            todo.extend(n.decorator_list)
            if not isinstance(n, ast.ClassDef):
                todo.extend(n.args.defaults)
                todo.extend(d for d in n.args.kw_defaults if d is not None)
            else:
                todo.extend(n.bases)
            continue
        if isinstance(n, _SCOPE_NODES):
            continue
        todo.extend(ast.iter_child_nodes(n))


def _bound_names(nodes):
    out = {}
    for n in nodes:
        name = None
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            name = n.id
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = n.name
        elif isinstance(n, ast.alias):
            name = n.asname or n.name.split(".")[0]
        elif isinstance(n, ast.ExceptHandler) and n.name:
            name = n.name
        elif isinstance(n, ast.arg):
            name = n.arg
        if name is not None:
            pos = (getattr(n, "lineno", 0), getattr(n, "col_offset", 0))
            if name not in out or pos < out[name]:
                out[name] = pos
    return out


def extract_function(path, line, col, until, name, diff=False):
    check_identifier(name)
    read_source(path, line, col)
    root = project_root(path)
    doc = Doc(path)
    s, e = _selection(doc, line, col, until)
    tree = doc.tree
    parents = parent_map(tree)
    found = None
    for owner, lst in _stmt_lists(tree):
        if isinstance(lst[0], (ast.ExceptHandler,)) or not isinstance(lst[0], ast.stmt):
            continue
        sel = []
        ok = True
        for st in lst:
            ss, se = doc.stmt_start(st), doc.boff(st.end_lineno, st.end_col_offset)
            if se <= s or ss >= e:
                continue
            if ss < s or se > e:
                ok = False
                break
            sel.append(st)
        if not ok or not sel:
            continue
        first, last = doc.stmt_start(sel[0]), doc.boff(sel[-1].end_lineno, sel[-1].end_col_offset)
        if _blankish(doc.text[s:first]) and _blankish(doc.text[last:e]):
            found = (owner, lst, sel)
            break
    if found is None:
        raise SithError("selection is not a complete set of statements")
    owner, lst, sel = found
    for st in sel:
        for n in ast.walk(st):
            if isinstance(n, (ast.Return, ast.Yield, ast.YieldFrom)) and not _inside_scope(n, st, parents):
                raise SithError("cannot extract code containing return/yield")
    # enclosing function
    fn = owner
    while fn is not None and not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
        if isinstance(fn, ast.ClassDef):
            raise SithError("cannot extract statements from a class body")
        fn = parents.get(fn)
    module_level = isinstance(fn, ast.Module)
    sel_ids = set()
    for st in sel:
        for n in ast.walk(st):
            sel_ids.add(id(n))
    scope_stmts = fn.body
    all_own = list(_own_nodes(scope_stmts))
    if not module_level:
        all_own += [a for a in ast.walk(fn.args) if isinstance(a, ast.arg)]
    outside = [n for n in all_own if id(n) not in sel_ids]
    bound_outside = _bound_names(outside)
    # reads inside selection (including nested scopes), by first appearance
    reads = {}
    for st in sel:
        for n in ast.walk(st):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                pos = (n.lineno, n.col_offset)
            elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
                n = n.target
                pos = (n.lineno, n.col_offset)
            else:
                continue
            if n.id not in reads or pos < reads[n.id]:
                reads[n.id] = pos
    params = [nm for nm, _ in sorted(reads.items(), key=lambda t: t[1]) if nm in bound_outside]
    # assigned in selection, used after
    assigned = _bound_names(list(_own_nodes(sel)))
    sel_end = (sel[-1].end_lineno, sel[-1].end_col_offset)
    used_after = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and id(n) not in sel_ids \
                and (n.lineno, n.col_offset) >= sel_end:
            used_after.add(n.id)
    returns = [nm for nm, _ in sorted(assigned.items(), key=lambda t: t[1]) if nm in used_after]
    # body text
    first = doc.stmt_start(sel[0])
    last = doc.boff(sel[-1].end_lineno, sel[-1].end_col_offset)
    fline = doc.pos(first)[0]
    flt = doc.line_text(fline)
    body_indent = flt[:len(flt) - len(flt.lstrip())]
    first_line_prefix = doc.text[doc.starts[fline - 1]:first]
    whole_line = first_line_prefix.strip() == ""
    src_lines = doc.text[first:last].replace("\r\n", "\n").split("\n")
    nl = "\r\n" if "\r\n" in doc.text else "\n"
    if module_level:
        anchor = sel[0]
        def_indent = body_indent if whole_line else ""
    else:
        anchor = fn
        while isinstance(parents.get(anchor), ast.ClassDef):
            anchor = parents.get(anchor)
        alt = doc.line_text(doc.pos(doc.stmt_start(anchor))[0])
        def_indent = alt[:len(alt) - len(alt.lstrip())]
    inner = def_indent + "    "
    out_lines = []
    for k, l in enumerate(src_lines):
        if k == 0:
            out_lines.append(inner + l)
        elif l.strip() == "":
            out_lines.append("")
        elif l.startswith(body_indent):
            out_lines.append(inner + l[len(body_indent):])
        else:
            out_lines.append(inner + l.lstrip())
    if returns:
        out_lines.append(inner + "return " + ", ".join(returns))
    deftext = def_indent + "def %s(%s):" % (name, ", ".join(params)) + nl + nl.join(out_lines) + nl
    call = "%s(%s)" % (name, ", ".join(params))
    if returns:
        call = ", ".join(returns) + " = " + call
    edits = [(first, last, call)]
    if module_level:
        if whole_line:
            ins = doc.starts[fline - 1]
            edits = [(ins, last, deftext + body_indent + call)]
        else:
            edits = [(first, last, call), (doc.starts[fline - 1], doc.starts[fline - 1], deftext)]
    else:
        astart = doc.stmt_start(anchor)
        aline = doc.pos(astart)[0]
        ins = doc.starts[aline - 1]
        sep = nl + nl if def_indent == "" else nl
        edits.append((ins, ins, deftext + sep))
    new = apply_edits(doc.text, edits)
    emit_refactor({doc.path: (doc.text, new, edits)}, {}, diff, root)


def _inside_scope(n, top, parents):
    p = parents.get(n)
    while p is not None and p is not top:
        if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            return True
        p = parents.get(p)
    return isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n is not top


def _blankish(text):
    for l in text.split("\n"):
        t = l.strip()
        if t and not t.startswith("#"):
            return False
    return True


# ----------------------------------------------------------------- errors


def syntax_errors(path):
    read_source(path, 1, 0)
    doc = Doc(path)
    text = doc.text
    if text.startswith("﻿"):
        text = text[1:]
    try:
        compile(text, path, "exec", flags=ast.PyCF_ONLY_AST, dont_inherit=True)
    except SyntaxError as e:
        ln = e.lineno or 1
        c = max((e.offset or 1) - 1, 0)
        el = getattr(e, "end_lineno", None) or ln
        ec = getattr(e, "end_offset", None)
        ec = max(ec - 1, 0) if ec else c
        if (el, ec) < (ln, c):
            el, ec = ln, c
        return [{"line": ln, "column": c, "until_line": el, "until_column": ec,
                 "message": e.msg or "invalid syntax"}]
    except ValueError as e:
        return [{"line": 1, "column": 0, "until_line": 1, "until_column": 0,
                 "message": str(e) or "invalid source"}]
    return []



# ---------------------------------------------------------------------------
# Scope context
# ---------------------------------------------------------------------------

def scope_context(path, line, col):
    lines, cur = read_source(path, line, col)
    an = Analyzer(lines, path, line)
    an.build()
    eff, limit = line, None
    if not cur.strip():
        # Blank (indented) line: inherit the enclosing block of the previous code line,
        # restricted to scopes whose definition is indented less than the cursor.
        k = line - 1
        while k >= 1 and (not an.lines[k - 1].strip()
                          or an.lines[k - 1].lstrip().startswith("#")):
            k -= 1
        if k >= 1:
            eff, limit = k, len(cur[:col].expandtabs())
    scope = an.scope_at(eff)
    out = []
    while scope is not None and scope.kind != "module":
        node = scope.node
        if limit is not None and node.col_offset >= limit:
            scope = scope.parent
            continue
        out.append({"name": node.name, "type": "class" if scope.kind == "class" else "function",
                    "line": node.lineno, "column": DefBuilder.char_col(an, node.lineno,
                                                                       node.col_offset)})
        scope = scope.parent
    out.reverse()
    return out


# ---------------------------------------------------------------------------
# Python environments
# ---------------------------------------------------------------------------

_ENV_PROBE = (
    "import sys, json, platform\n"
    "print(json.dumps({'version': platform.python_version(), 'prefix': sys.prefix,"
    " 'is_virtualenv': bool(getattr(sys, 'real_prefix', None)) or"
    " sys.prefix != getattr(sys, 'base_prefix', sys.prefix), 'sys_path': sys.path}))\n"
)


def probe_python(exe):
    """Query interpreter `exe`; None when it is not a usable Python."""
    import subprocess
    if not exe or not os.path.isfile(exe) or not os.access(exe, os.X_OK):
        return None
    try:
        r = subprocess.run([exe, "-c", _ENV_PROBE], capture_output=True, timeout=20,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if r.returncode != 0:
        return None
    try:
        data = json.loads(r.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("version"), str):
        return None
    data["executable"] = os.path.abspath(exe)
    data["is_virtualenv"] = bool(data.get("is_virtualenv"))
    data["sys_path"] = [p for p in data.get("sys_path") or [] if isinstance(p, str)]
    return data


def _version_key(v):
    return tuple(int(p) for p in re.findall(r"\d+", v))


def _env_records(candidates, only_venv=False):
    from concurrent.futures import ThreadPoolExecutor
    cands = []
    seen = set()
    for c in candidates:
        c = os.path.abspath(c)
        if not os.path.isfile(c):
            continue
        real = os.path.realpath(c)
        if real in seen:
            continue
        seen.add(real)
        cands.append(c)
    with ThreadPoolExecutor(max_workers=8) as ex:
        infos = list(ex.map(probe_python, cands))
    out = []
    for info in infos:
        if info is None or (only_venv and not info["is_virtualenv"]):
            continue
        out.append({"executable": info["executable"], "version": info["version"],
                    "is_virtualenv": info["is_virtualenv"]})
    out.sort(key=lambda e: (tuple(-x for x in _version_key(e["version"])), e["executable"]))
    return out


_PY_NAME_RE = re.compile(r"^python(\d+(\.\d+)?)?(\.exe)?$")


def _python_candidates():
    dirs = []
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if d and d not in dirs:
            dirs.append(d)
    for d in ("/usr/bin", "/usr/local/bin", "/opt/homebrew/bin", "/opt/local/bin"):
        if d not in dirs:
            dirs.append(d)
    out = [sys.executable] if sys.executable else []
    for d in dirs:
        try:
            entries = sorted(os.listdir(d))
        except OSError:
            continue
        for e in entries:
            if _PY_NAME_RE.match(e):
                out.append(os.path.join(d, e))
    return out


def _venv_python(d):
    for rel in (("bin", "python"), ("bin", "python3"), ("Scripts", "python.exe")):
        p = os.path.join(d, *rel)
        if os.path.isfile(p):
            return p
    return None


def _subdirs(d):
    try:
        return [os.path.join(d, e) for e in sorted(os.listdir(d))
                if os.path.isdir(os.path.join(d, e))]
    except OSError:
        return []


def find_virtualenvs(path=None):
    cands = []
    if path:
        for sd in _subdirs(path):
            p = _venv_python(sd)
            if p:
                cands.append(p)
    for sd in _subdirs(os.path.expanduser("~/.virtualenvs")):
        p = _venv_python(sd)
        if p:
            cands.append(p)
    bases = [os.getcwd()]
    if PROJECT["root"] and PROJECT["root"] not in bases:
        bases.append(PROJECT["root"])
    for b in bases:
        for n in (".venv", "venv"):
            p = _venv_python(os.path.join(b, n))
            if p:
                cands.append(p)
    return _env_records(cands, only_venv=True)


def env_info(exe=None):
    import shutil
    if not exe:
        exe = CONFIG.get("environment_path") or shutil.which("python3")
        if not exe:
            raise SithError("python3 not found")
    elif os.sep not in exe and not os.path.exists(exe):
        exe = shutil.which(exe) or exe
    info = probe_python(exe)
    if info is None:
        raise SithError("not a valid Python executable: %s" % exe)
    return {"executable": info["executable"], "version": info["version"],
            "is_virtualenv": info["is_virtualenv"], "prefix": info.get("prefix") or "",
            "sys_path": info["sys_path"]}


# ---------------------------------------------------------------------------
# Project configuration / settings
# ---------------------------------------------------------------------------

def _split_paths(v):
    return [p for p in v.split(",") if p] if v else []


def _read_config_file(root):
    p = os.path.join(root, ".sith", "project.json")
    if not os.path.isfile(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        raise SithError("invalid project configuration: %s" % p)
    if not isinstance(data, dict):
        raise SithError("invalid project configuration: %s" % p)
    return data


def project_init(d, environment=None, sys_path=None, added=None):
    d = os.path.abspath(d or os.getcwd())
    if not os.path.isdir(d):
        raise SithError("directory not found: %s" % d)
    cfg = {"environment_path": "", "sys_path": [], "added_sys_path": [], "smart_sys_path": True}
    try:
        existing = _read_config_file(d)
    except SithError:
        existing = None
    if existing:
        cfg.update(existing)
    if environment is not None:
        cfg["environment_path"] = environment
    if sys_path is not None:
        cfg["sys_path"] = _split_paths(sys_path)
    if added is not None:
        cfg["added_sys_path"] = _split_paths(added)
    os.makedirs(os.path.join(d, ".sith"), exist_ok=True)
    with open(os.path.join(d, ".sith", "project.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    return cfg


def _parse_bool(v):
    lv = v.strip().lower()
    if lv == "true":
        return True
    if lv == "false":
        return False
    raise SithError("invalid boolean value: %r" % v)


def parse_settings(items):
    out = {}
    for it in items or []:
        if "=" not in it:
            raise SithError("invalid setting (expected key=value): %r" % it)
        k, v = it.split("=", 1)
        k = k.strip()
        if k not in SETTINGS:
            raise SithError("unknown setting: %r" % k)
        out[k] = _parse_bool(v)
    return out


def apply_project_config(root, cli_settings):
    data = _read_config_file(root) if root and os.path.isdir(root) else None
    if data:
        env = data.get("environment_path")
        CONFIG["environment_path"] = env if isinstance(env, str) else ""
        for k in ("sys_path", "added_sys_path"):
            v = data.get(k)
            CONFIG[k] = [p for p in v if isinstance(p, str)] if isinstance(v, list) else []
        for k in SETTINGS:
            if isinstance(data.get(k), bool):
                SETTINGS[k] = data[k]
    SETTINGS.update(cli_settings)


def load_namespaces(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise SithError("cannot read namespaces file: %s" % e)
    if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
        raise SithError("namespaces file must be a JSON array of objects")
    return data


def _write_json(obj):
    out = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
    sys.stdout.buffer.write((out + "\n").encode("utf-8"))
    sys.stdout.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sith")
    sub = parser.add_subparsers(dest="command")
    pc = sub.add_parser("complete")
    pc.add_argument("file")
    pc.add_argument("line", type=int)
    pc.add_argument("col", type=int)
    pc.add_argument("--fuzzy", action="store_true")
    pc.add_argument("--project", default=None)
    for name in ("infer", "goto"):
        p = sub.add_parser(name)
        p.add_argument("file")
        p.add_argument("line", type=int)
        p.add_argument("col", type=int)
        p.add_argument("--project", default=None)
        p.add_argument("--follow-imports", dest="follow_imports", action="store_true")
    p = sub.add_parser("signatures")
    p.add_argument("file")
    p.add_argument("line", type=int)
    p.add_argument("col", type=int)
    p.add_argument("--project", default=None)
    p = sub.add_parser("references")
    p.add_argument("file")
    p.add_argument("line", type=int)
    p.add_argument("col", type=int)
    p.add_argument("--scope", choices=("file", "project"), default="file")
    p.add_argument("--project", default=None)
    p = sub.add_parser("search")
    p.add_argument("query")
    p.add_argument("--project", default=None)
    p = sub.add_parser("names")
    p.add_argument("file")
    p.add_argument("--all-scopes", dest="all_scopes", action="store_true")
    p.add_argument("--project", default=None)
    p = sub.add_parser("rename")
    p.add_argument("file")
    p.add_argument("line", type=int)
    p.add_argument("col", type=int)
    p.add_argument("--new-name", dest="new_name", required=True)
    p.add_argument("--diff", action="store_true")
    p.add_argument("--project", default=None)
    p = sub.add_parser("inline")
    p.add_argument("file")
    p.add_argument("line", type=int)
    p.add_argument("col", type=int)
    p.add_argument("--diff", action="store_true")
    p.add_argument("--project", default=None)
    for name in ("extract-variable", "extract-function"):
        p = sub.add_parser(name)
        p.add_argument("file")
        p.add_argument("line", type=int)
        p.add_argument("col", type=int)
        p.add_argument("--until", required=True)
        p.add_argument("--name", required=True)
        p.add_argument("--diff", action="store_true")
        p.add_argument("--project", default=None)
    p = sub.add_parser("errors")
    p.add_argument("file")
    p.add_argument("--project", default=None)
    p = sub.add_parser("context")
    p.add_argument("file")
    p.add_argument("line", type=int)
    p.add_argument("col", type=int)
    p.add_argument("--project", default=None)
    pe = sub.add_parser("env")
    esub = pe.add_subparsers(dest="env_command")
    p = esub.add_parser("list")
    p = esub.add_parser("find-virtualenvs")
    p.add_argument("--path", default=None)
    p = esub.add_parser("info")
    p.add_argument("executable", nargs="?", default=None)
    pp = sub.add_parser("project")
    psub = pp.add_subparsers(dest="project_command")
    p = psub.add_parser("init")
    p.add_argument("dir", nargs="?", default=None)
    p.add_argument("--environment", default=None)
    p.add_argument("--sys-path", dest="sys_path", default=None)
    p.add_argument("--added-sys-path", dest="added_sys_path", default=None)
    parsers = [x for x in sub.choices.values() if x not in (pe, pp)]
    parsers += list(esub.choices.values()) + list(psub.choices.values())
    for x in parsers:
        x.add_argument("--setting", action="append", default=[])
        if x.prog.split()[-1] in ("complete", "infer", "goto", "signatures"):
            x.add_argument("--interpreter", action="store_true")
            x.add_argument("--namespaces", default=None)
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return 1 if e.code else 0
    commands = ("complete", "infer", "goto", "signatures", "references", "search", "names",
                "rename", "inline", "extract-variable", "extract-function", "errors",
                "context", "env", "project")
    if args.command not in commands:
        print("usage: sith.py {%s} ..." % ",".join(commands), file=sys.stderr)
        return 1
    if args.command == "env" and not args.env_command:
        print("usage: sith.py env {list,find-virtualenvs,info} ...", file=sys.stderr)
        return 1
    if args.command == "project" and not args.project_command:
        print("usage: sith.py project init [<dir>] ...", file=sys.stderr)
        return 1
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
    try:
        cli_settings = parse_settings(args.setting)
        if getattr(args, "namespaces", None) is not None and not args.interpreter:
            raise SithError("--namespaces requires --interpreter")
        if getattr(args, "project", None):
            PROJECT["root"] = os.path.abspath(args.project)
        elif args.command in ("search", "env", "project"):
            PROJECT["root"] = os.getcwd()
        else:
            PROJECT["root"] = os.path.dirname(os.path.abspath(args.file))
        if args.command == "project":
            _write_json(project_init(args.dir, args.environment, args.sys_path,
                                     args.added_sys_path))
            return 0
        apply_project_config(PROJECT["root"], cli_settings)
        if getattr(args, "interpreter", False) and args.namespaces is not None:
            NAMESPACES[:] = load_namespaces(args.namespaces)
        if args.command == "env":
            if args.env_command == "list":
                _write_json({"environments": _env_records(_python_candidates())})
            elif args.env_command == "find-virtualenvs":
                _write_json({"environments": find_virtualenvs(args.path)})
            else:
                _write_json(env_info(args.executable))
        elif args.command == "context":
            _write_json({"context": scope_context(args.file, args.line, args.col)})
        elif args.command == "complete":
            _write_json({"completions": complete(args.file, args.line, args.col, args.fuzzy)})
        elif args.command == "signatures":
            _write_json({"signatures": signatures(args.file, args.line, args.col)})
        elif args.command == "references":
            _write_json({"references": references(args.file, args.line, args.col, args.scope)})
        elif args.command == "search":
            if not os.path.isdir(PROJECT["root"]):
                raise SithError("project directory not found: %s" % PROJECT["root"])
            _write_json({"definitions": search(args.query, PROJECT["root"])})
        elif args.command == "rename":
            rename(args.file, args.line, args.col, args.new_name, args.diff)
        elif args.command == "inline":
            inline(args.file, args.line, args.col, args.diff)
        elif args.command == "extract-variable":
            extract_variable(args.file, args.line, args.col, _parse_until(args.until),
                             args.name, args.diff)
        elif args.command == "extract-function":
            extract_function(args.file, args.line, args.col, _parse_until(args.until),
                             args.name, args.diff)
        elif args.command == "errors":
            _write_json({"errors": syntax_errors(args.file)})
        elif args.command == "names":
            _write_json({"definitions": names(args.file, args.all_scopes)})
        else:
            _write_json({"definitions": navigate(args.command, args.file, args.line, args.col,
                                                 args.project, args.follow_imports)})
    except SithError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
