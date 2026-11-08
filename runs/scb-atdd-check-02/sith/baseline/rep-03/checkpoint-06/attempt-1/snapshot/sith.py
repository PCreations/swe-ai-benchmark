#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool.

Usage:
    python sith.py complete <file> <line> <col> [--fuzzy]
    python sith.py infer <file> <line> <col>
    python sith.py goto <file> <line> <col>
    python sith.py signatures <file> <line> <col>
    python sith.py references <file> <line> <col> [--scope file|project]
    python sith.py search <query>
    python sith.py names <file> [--all-scopes]
    python sith.py rename <file> <line> <col> --new-name <name> [--diff]
    python sith.py inline <file> <line> <col> [--diff]
    python sith.py extract-variable <file> <line> <col> --until <l>:<c> --name <n> [--diff]
    python sith.py extract-function <file> <line> <col> --until <l>:<c> --name <n> [--diff]
    python sith.py errors <file>
(all accept --project <dir>)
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
import re
import sys
import time

KEYWORDS = list(keyword.kwlist)
KEYWORD_SET = set(KEYWORDS)
MAX_DEPTH = 40
TIME_BUDGET = 6.0


class SithError(Exception):
    pass


# ---------------------------------------------------------------------------
# Tolerant parsing
# ---------------------------------------------------------------------------

def _indent_of(line):
    return line[: len(line) - len(line.lstrip(" \t"))]


_HEADER_RE = re.compile(r"^(async\s+)?(def|class)\s+([A-Za-z_]\w*)")


def _block_replacement(line):
    """Replacement for a broken line that keeps block headers usable."""
    indent = _indent_of(line)
    stripped = line.strip()
    m = _HEADER_RE.match(stripped)
    if m:
        kw, name = m.group(2), m.group(3)
        if kw == "class":
            return indent + "class %s:" % name
        params = ""
        pm = re.match(r"^(?:async\s+)?def\s+\w+\s*\(\s*([A-Za-z_]\w*)", stripped)
        if pm:
            params = pm.group(1)
        return indent + "def %s(%s):" % (name, params)
    if stripped.endswith(":") and not stripped.startswith("#"):
        return indent + "if True:"
    return indent + "pass"


def tolerant_parse(source):
    """Parse source; on syntax errors, neutralise offending lines (keeping
    line numbers stable) until it parses."""
    try:
        return ast.parse(source)
    except (SyntaxError, ValueError):
        pass
    lines = source.split("\n")
    state = {}  # line index -> 'pass' | 'blank'
    max_iter = len(lines) * 3 + 20
    for _ in range(max_iter):
        text = "\n".join(lines)
        try:
            return ast.parse(text)
        except SyntaxError as e:
            lineno = e.lineno or len(lines)
            msg = e.msg or ""
        except ValueError:
            # e.g. null bytes
            lines = [l.replace("\x00", "") for l in lines]
            continue
        idx = min(max(lineno - 1, 0), len(lines) - 1)
        if "expected an indented block" in msg:
            # find header line before idx
            j = idx - 1
            while j >= 0 and (not lines[j].strip() or lines[j].strip().startswith("#")):
                j -= 1
            if j >= 0 and lines[j].rstrip().endswith(":") and state.get(j) in (None, "block"):
                lines[j] = lines[j].rstrip() + " pass"
                state[j] = "header"
                continue
        # pick a line to neutralise
        while idx >= 0 and (state.get(idx) == "blank" or
                            (not lines[idx].strip() and idx not in state)):
            idx -= 1
        if idx < 0:
            return ast.parse("")
        if idx not in state:
            lines[idx] = _block_replacement(lines[idx])
            state[idx] = "block"
        elif state[idx] in ("header", "block"):
            lines[idx] = _indent_of(lines[idx]) + "pass"
            state[idx] = "pass"
        else:
            lines[idx] = ""
            state[idx] = "blank"
    return ast.parse("")


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

class Value:
    pass


class RealModule(Value):
    def __init__(self, obj):
        self.obj = obj


class LocalModule(Value):
    def __init__(self, ctx):
        self.ctx = ctx  # ModuleContext


class RealClass(Value):
    def __init__(self, obj):
        self.obj = obj


class RealInstance(Value):
    def __init__(self, cls):
        self.cls = cls


class RealObj(Value):
    """A real function / routine / other callable."""
    def __init__(self, obj):
        self.obj = obj


class LocalClass(Value):
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope  # scope in which the class is defined


class LocalInstance(Value):
    def __init__(self, cls, args=None):
        self.cls = cls  # LocalClass
        self.args = args  # (call node, scope, pos) of instantiation


class LocalFunc(Value):
    def __init__(self, node, scope, bound=None):
        self.node = node
        self.scope = scope
        self.bound = bound


class NsValue(Value):
    """A runtime value coming from an interpreter namespace."""
    def __init__(self, key, entry):
        self.key = key
        self.entry = entry

    @property
    def typ(self):
        t = self.entry.get("type")
        return t if isinstance(t, str) and t else "object"

    @property
    def attributes(self):
        a = self.entry.get("attributes")
        if isinstance(a, list):
            return [x for x in a if isinstance(x, str)]
        return []

    def builtin_type(self):
        t = self.typ
        if t in ("function", "class", "module", "type", "method",
                 "builtin_function_or_method"):
            return None
        o = getattr(builtins, t, None)
        if inspect.isclass(o):
            return o
        return None


DEFAULT_SETTINGS = {"case_insensitive": True, "dynamic_params": True,
                    "smart_sys_path": True, "add_bracket": False}

CONFIG = {
    "settings": dict(DEFAULT_SETTINGS),
    "namespaces": None,
    "sys_path": [],
    "added_sys_path": [],
    "environment_path": "",
    "config_root": None,
}


def setting(name):
    return CONFIG["settings"].get(name, DEFAULT_SETTINGS.get(name))


def ns_lookup(name):
    for ns in CONFIG["namespaces"] or ():
        if isinstance(ns, dict) and name in ns:
            e = ns[name]
            if not isinstance(e, dict):
                e = {"type": type(e).__name__ if e is not None else "NoneType"}
            return NsValue(name, e)
    return None


def ns_names():
    out = {}
    for ns in CONFIG["namespaces"] or ():
        if isinstance(ns, dict):
            for k in ns:
                if k not in out:
                    v = ns_lookup(k)
                    out[k] = v
    return out


def wrap_real(obj):
    if inspect.ismodule(obj):
        return RealModule(obj)
    if inspect.isclass(obj):
        return RealClass(obj)
    if inspect.isroutine(obj) or callable(obj):
        return RealObj(obj)
    return RealInstance(type(obj))


def vkey(v):
    if isinstance(v, (RealModule, RealClass, RealObj)):
        return (type(v).__name__, id(v.obj))
    if isinstance(v, RealInstance):
        return ("ri", id(v.cls))
    if isinstance(v, LocalModule):
        return ("lm", v.ctx.path)
    if isinstance(v, LocalClass):
        return ("lc", id(v.node))
    if isinstance(v, LocalInstance):
        return ("li", id(v.cls.node))
    if isinstance(v, LocalFunc):
        return ("lf", id(v.node))
    if isinstance(v, NsValue):
        return ("ns", v.key, v.typ)
    return ("?", id(v))


def dedup(vals):
    out = []
    seen = set()
    for v in vals:
        if v is None:
            continue
        k = vkey(v)
        if k in seen:
            continue
        seen.add(k)
        out.append(v)
    return out


NONE_INST = RealInstance(type(None))

LITERAL_TYPES = {
    ast.List: list, ast.ListComp: list,
    ast.Dict: dict, ast.DictComp: dict,
    ast.Set: set, ast.SetComp: set,
    ast.Tuple: tuple, ast.JoinedStr: str,
}

BUILTIN_RETURNS = {
    "len": int, "hash": int, "id": int, "ord": int, "repr": str, "ascii": str,
    "chr": str, "hex": str, "oct": str, "bin": str, "input": str, "format": str,
    "sorted": list, "isinstance": bool, "issubclass": bool, "callable": bool,
    "hasattr": bool, "open": io.TextIOWrapper, "print": None, "dir": list,
    "globals": dict, "locals": dict, "vars": dict, "setattr": None, "delattr": None,
}

FUNC_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


# ---------------------------------------------------------------------------
# Bindings and scopes
# ---------------------------------------------------------------------------

class Binding:
    __slots__ = ("name", "kind", "node", "lineno", "value", "extra", "scope",
                 "target", "owner")

    def __init__(self, name, kind, node, lineno, scope, value=None, extra=None,
                 target=None, owner=None):
        self.name = name
        self.kind = kind
        self.node = node
        self.lineno = lineno
        self.scope = scope
        self.value = value
        self.extra = extra
        self.target = target
        self.owner = owner


OUTER = object()  # flow marker: "value comes from an enclosing scope"


class Scope:
    def __init__(self, node, parent, module):
        self.node = node
        self.parent = parent
        self.module = module  # ModuleContext
        self._bindings = None
        self._cur = None

    @property
    def is_function(self):
        return isinstance(self.node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))

    @property
    def is_class(self):
        return isinstance(self.node, ast.ClassDef)

    def bindings(self):
        if self._bindings is None:
            self._bindings = []
            if self.is_function:
                self._collect_params()
            body = self.node.body if not isinstance(self.node, ast.Lambda) else []
            for stmt in body:
                self._collect_stmt(stmt)
        return self._bindings

    def _add(self, name, kind, node, lineno, value=None, extra=None, target=None,
             owner=False):
        if owner is False:
            owner = self._cur
        self._bindings.append(Binding(name, kind, node, lineno, self, value, extra,
                                      target, owner))

    def _collect_params(self):
        args = self.node.args
        allargs = list(getattr(args, "posonlyargs", [])) + list(args.args)
        lineno = self.node.lineno
        for i, a in enumerate(allargs):
            self._add(a.arg, "param", a, lineno, extra=("first" if i == 0 else None),
                      target=a, owner=None)
        if args.vararg:
            self._add(args.vararg.arg, "param", args.vararg, lineno, extra="vararg",
                      target=args.vararg, owner=None)
        for a in args.kwonlyargs:
            self._add(a.arg, "param", a, lineno, target=a, owner=None)
        if args.kwarg:
            self._add(args.kwarg.arg, "param", args.kwarg, lineno, extra="kwarg",
                      target=args.kwarg, owner=None)

    def _collect_target(self, target, value, lineno, node):
        if isinstance(target, ast.Name):
            self._add(target.id, "assign", node, lineno, value=value, target=target)
        elif isinstance(target, (ast.Tuple, ast.List)):
            vals = None
            if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(target.elts) \
                    and not any(isinstance(e, ast.Starred) for e in target.elts):
                vals = value.elts
            for i, elt in enumerate(target.elts):
                self._collect_target(elt, vals[i] if vals else None, lineno, node)
        elif isinstance(target, ast.Starred):
            self._collect_target(target.value, None, lineno, node)

    def _collect_expr_walrus(self, expr, lineno):
        if expr is None:
            return
        for sub in ast.walk(expr):
            if isinstance(sub, getattr(ast, "NamedExpr", ())) and isinstance(sub.target, ast.Name):
                self._add(sub.target.id, "assign", sub, lineno, value=sub.value,
                          target=sub.target)

    def _collect_stmt(self, stmt):
        ln = stmt.lineno
        self._cur = stmt
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self._add(stmt.name, "def", stmt, ln, target=stmt)
        elif isinstance(stmt, ast.ClassDef):
            self._add(stmt.name, "class", stmt, ln, target=stmt)
        elif isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.asname:
                    self._add(alias.asname, "import", stmt, ln, extra=(alias.name, True),
                              target=alias)
                else:
                    self._add(alias.name.split(".")[0], "import", stmt, ln,
                              extra=(alias.name.split(".")[0], False), target=alias)
        elif isinstance(stmt, ast.ImportFrom):
            for alias in stmt.names:
                if alias.name == "*":
                    self._add("*", "star", stmt, ln)
                else:
                    self._add(alias.asname or alias.name, "importfrom", stmt, ln,
                              extra=alias.name, target=alias)
        elif isinstance(stmt, ast.Assign):
            self._collect_expr_walrus(stmt.value, ln)
            for t in stmt.targets:
                self._collect_target(t, stmt.value, ln, stmt)
        elif isinstance(stmt, ast.AnnAssign):
            if isinstance(stmt.target, ast.Name):
                self._add(stmt.target.id, "assign", stmt, ln, value=stmt.value,
                          extra=stmt.annotation, target=stmt.target)
        elif isinstance(stmt, ast.AugAssign):
            if isinstance(stmt.target, ast.Name):
                self._add(stmt.target.id, "other", stmt, ln, target=stmt.target)
        elif isinstance(stmt, (ast.For, ast.AsyncFor)):
            self._collect_target_other(stmt.target, ln, stmt)
            for s in stmt.body + stmt.orelse:
                self._collect_stmt(s)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                if item.optional_vars is not None:
                    if isinstance(item.optional_vars, ast.Name):
                        self._add(item.optional_vars.id, "assign", stmt, ln,
                                  value=None, extra=("with", item),
                                  target=item.optional_vars)
                    else:
                        self._collect_target_other(item.optional_vars, ln, stmt)
            for s in stmt.body:
                self._collect_stmt(s)
        elif isinstance(stmt, (ast.If, ast.While)):
            self._collect_expr_walrus(stmt.test, ln)
            for s in stmt.body + stmt.orelse:
                self._collect_stmt(s)
        elif isinstance(stmt, ast.Try) or type(stmt).__name__ == "TryStar":
            for s in stmt.body:
                self._collect_stmt(s)
            for h in stmt.handlers:
                if h.name:
                    self._add(h.name, "except", h, h.lineno, value=h.type, target=h,
                              owner=h)
                for s in h.body:
                    self._collect_stmt(s)
            for s in stmt.orelse + stmt.finalbody:
                self._collect_stmt(s)
        elif type(stmt).__name__ == "Match":
            for case in stmt.cases:
                for sub in ast.walk(case.pattern):
                    nm = getattr(sub, "name", None)
                    if isinstance(nm, str):
                        self._add(nm, "other", stmt, case.pattern.lineno, target=sub,
                                  owner=case)
                for s in case.body:
                    self._collect_stmt(s)
        elif isinstance(stmt, ast.Expr):
            self._collect_expr_walrus(stmt.value, ln)
        elif isinstance(stmt, ast.Return):
            self._collect_expr_walrus(stmt.value, ln)

    def _collect_target_other(self, target, ln, node):
        for sub in ast.walk(target):
            if isinstance(sub, ast.Name):
                self._add(sub.id, "other", node, ln, target=sub, owner=node)


class ModuleContext:
    def __init__(self, path, tree, is_main=False, source=""):
        self.path = path
        self.dir = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
        self.tree = tree
        self.scope = Scope(tree, None, self)
        self.is_main = is_main
        self.source = source
        self.lines = source.split("\n")
        self.is_namespace = False
        self.pkg_dir = None
        if path and os.path.basename(path) == "__init__.py":
            self.pkg_dir = os.path.dirname(os.path.abspath(path))


def _is_ident(name):
    return name.isidentifier() and name not in KEYWORD_SET


def _has_py(d, depth=2):
    try:
        entries = os.listdir(d)
    except OSError:
        return False
    for e in entries:
        p = os.path.join(d, e)
        if e.endswith(".py") and os.path.isfile(p):
            return True
    if depth > 0:
        for e in entries:
            p = os.path.join(d, e)
            if _is_ident(e) and e != "__pycache__" and os.path.isdir(p) and _has_py(p, depth - 1):
                return True
    return False


def _is_namespace_dir(d):
    name = os.path.basename(d)
    return _is_ident(name) and name != "__pycache__" and os.path.isdir(d) and _has_py(d)


def list_dir_modules(d):
    """Module / package names importable from directory `d`."""
    out = set()
    try:
        entries = os.listdir(d)
    except OSError:
        return out
    for e in entries:
        p = os.path.join(d, e)
        if e.endswith(".py") and os.path.isfile(p):
            stem = e[:-3]
            if _is_ident(stem) and stem != "__init__":
                out.add(stem)
        elif os.path.isdir(p) and _is_ident(e) and e != "__pycache__":
            if os.path.isfile(os.path.join(p, "__init__.py")) or _has_py(p):
                out.add(e)
    return out


def _stdlib_names():
    names = set(getattr(sys, "stdlib_module_names", ()) or ())
    names |= set(sys.builtin_module_names)
    return names


STDLIB_NAMES = _stdlib_names()


def _end(node):
    return (getattr(node, "end_lineno", None) or node.lineno,
            getattr(node, "end_col_offset", None) or 0)


def _start(node):
    return (node.lineno, node.col_offset)


def _union(*states):
    live = [s for s in states if s is not None]
    if not live:
        return None
    out = []
    seen = set()
    for s in live:
        for item in s:
            k = (id(item[0]), item[1])
            if k in seen:
                continue
            seen.add(k)
            out.append(item)
    return out


def _collect_returns(body):
    rets = []
    has_yield = [False]

    def visit(node):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, SCOPE_NODES):
                continue
            if isinstance(child, ast.Return):
                rets.append(child)
            if isinstance(child, (ast.Yield, ast.YieldFrom)):
                has_yield[0] = True
            visit(child)
    for st in body:
        if isinstance(st, SCOPE_NODES):
            continue
        if isinstance(st, ast.Return):
            rets.append(st)
        if isinstance(st, ast.Expr) and isinstance(st.value, (ast.Yield, ast.YieldFrom)):
            has_yield[0] = True
        visit(st)
    return rets, has_yield[0]


def _deco_names(fn):
    out = []
    for d in getattr(fn, "decorator_list", []):
        if isinstance(d, ast.Call):
            d = d.func
        if isinstance(d, ast.Name):
            out.append(d.id)
        elif isinstance(d, ast.Attribute):
            out.append(d.attr)
    return out


# ---------------------------------------------------------------------------
# Inference engine
# ---------------------------------------------------------------------------

class Engine:
    def __init__(self, main_path, limit_line, root=None):
        self.main_path = os.path.abspath(main_path)
        self.root = os.path.abspath(root or os.path.dirname(self.main_path))
        self.limit_line = limit_line
        self.module_cache = {}
        self.real_cache = {}
        self.depth = 0
        self.active = set()
        self.scopes = {}
        self.index_cache = {}
        self.flow_cache = {}
        self.call_ctx = {}
        self.memo = {}
        self.deadline = time.time() + TIME_BUDGET
        self.search_paths = self._search_paths()

    def _search_paths(self):
        base = CONFIG.get("config_root") or self.root

        def absp(p):
            p = os.path.expanduser(p)
            return os.path.abspath(os.path.join(base, p))
        paths = []
        if CONFIG.get("sys_path"):
            paths = [absp(p) for p in CONFIG["sys_path"]]
        elif setting("smart_sys_path"):
            paths = [self.root]
            d = os.path.dirname(self.main_path)
            if os.path.isfile(os.path.join(d, "__init__.py")):
                while os.path.isfile(os.path.join(d, "__init__.py")):
                    nd = os.path.dirname(d)
                    if nd == d:
                        break
                    d = nd
                if self.in_root(d):
                    paths.append(d)
        added = [absp(p) for p in CONFIG.get("added_sys_path") or []]
        self.explicit_paths = [absp(p) for p in CONFIG.get("sys_path") or []] + added
        paths += added
        out = []
        for p in paths:
            if p not in out:
                out.append(p)
        return out

    def mkscope(self, node, parent, module):
        s = self.scopes.get(id(node))
        if s is None:
            s = Scope(node, parent, module)
            self.scopes[id(node)] = s
        return s

    def register_module(self, ctx):
        self.scopes[id(ctx.tree)] = ctx.scope

    # --- line limits ---------------------------------------------------
    def visible(self, binding):
        if binding.scope.module.is_main:
            return binding.lineno <= self.limit_line
        return True

    # --- module resolution --------------------------------------------
    def load_local(self, path):
        path = os.path.abspath(path)
        if path in self.module_cache:
            return self.module_cache[path]
        self.module_cache[path] = None
        try:
            with open(path, "rb") as f:
                src = f.read().decode("utf-8")
            if src.startswith("﻿"):
                src = src[1:]
            src = src.replace("\r\n", "\n").replace("\r", "\n")
            tree = tolerant_parse(src)
        except Exception:
            return None
        ctx = ModuleContext(path, tree, source=src)
        self.register_module(ctx)
        self.module_cache[path] = ctx
        return ctx

    def load_namespace(self, d):
        d = os.path.abspath(d)
        key = ("ns", d)
        if key in self.module_cache:
            return self.module_cache[key]
        ctx = ModuleContext(d, ast.Module(body=[], type_ignores=[]), source="")
        ctx.dir = d
        ctx.is_namespace = True
        ctx.pkg_dir = d
        self.register_module(ctx)
        self.module_cache[key] = ctx
        return ctx

    def package_ctx(self, d):
        """Module context for directory `d` as a package (regular or namespace)."""
        init = os.path.join(d, "__init__.py")
        if os.path.isfile(init):
            return self.load_local(init)
        if os.path.isdir(d):
            return self.load_namespace(d)
        return None

    def find_local_module(self, base_dir, dotted):
        parts = dotted.split(".") if dotted else []
        if not parts:
            return self.package_ctx(base_dir)
        cur = base_dir
        ctx = None
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            if not part:
                return None
            pkg = os.path.join(cur, part)
            init = os.path.join(pkg, "__init__.py")
            if os.path.isfile(init):
                ctx = self.load_local(init)
                if ctx is None:
                    return None
                cur = pkg
                continue
            f = pkg + ".py"
            if os.path.isfile(f):
                if last:
                    return self.load_local(f)
                return None
            if os.path.isfile(init + "i"):
                ctx = self.load_local(init + "i")
                if ctx is None:
                    return None
                cur = pkg
                continue
            if os.path.isfile(f + "i"):
                if last:
                    return self.load_local(f + "i")
                return None
            if _is_namespace_dir(pkg):
                ctx = self.load_namespace(pkg)
                cur = pkg
                continue
            return None
        return ctx

    def in_root(self, d):
        try:
            d = os.path.abspath(d)
            return os.path.commonpath([d, self.root]) == self.root
        except ValueError:
            return False

    def import_real(self, name):
        if name.split(".")[0] not in STDLIB_NAMES:
            self.real_cache[name] = None
            return None
        if name in self.real_cache:
            return self.real_cache[name]
        mod = None
        try:
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                mod = importlib.import_module(name)
        except BaseException:
            mod = None
        self.real_cache[name] = mod
        return mod

    def resolve_module(self, ctx, dotted, level=0):
        """Return a Value for a module, or None."""
        if level:
            base = ctx.dir
            for _ in range(level - 1):
                base = os.path.dirname(base)
            if not self.in_root(base):
                return None
            m = self.find_local_module(base, dotted)
            return LocalModule(m) if m else None
        if not dotted:
            return None
        for sp in self.search_paths:
            if not os.path.isdir(sp):
                continue
            m = self.find_local_module(sp, dotted)
            if m is not None:
                if m.is_namespace and len(self.search_paths) > 1:
                    continue
                return LocalModule(m)
        for sp in self.search_paths:
            if os.path.isdir(sp):
                m = self.find_local_module(sp, dotted)
                if m is not None:
                    return LocalModule(m)
        real = self.import_real(dotted)
        if real is not None:
            return RealModule(real)
        sd = os.path.join(self.root, "stubs")
        if os.path.isdir(sd):
            m = self.find_local_module(sd, dotted)
            if m is not None and not m.is_namespace:
                return LocalModule(m)
        return None

    # --- stubs ---------------------------------------------------------
    @staticmethod
    def is_stub(ctx):
        return bool(ctx.path) and ctx.path.endswith(".pyi")

    def stub_ctx(self, ctx):
        """Stub ModuleContext for a runtime module context, or None."""
        if ctx is None or ctx.is_namespace or not ctx.path or self.is_stub(ctx):
            return None
        path = os.path.abspath(ctx.path)
        key = ("stubfor", path)
        if key in self.index_cache:
            return self.index_cache[key]
        self.index_cache[key] = None
        found = None
        if path.endswith(".py"):
            cands = [path + "i"]
            try:
                rel = os.path.relpath(path, self.root)
            except ValueError:
                rel = None
            if rel and not rel.startswith(".."):
                parts = rel[:-3].split(os.sep)
                if parts and parts[-1] == "__init__":
                    parts = parts[:-1]
                if parts and parts[0] != "stubs":
                    sd = os.path.join(self.root, "stubs", *parts)
                    cands += [sd + ".pyi", os.path.join(sd, "__init__.pyi")]
            for c in cands:
                if os.path.isfile(c):
                    found = c
                    break
        res = self.load_local(found) if found else None
        self.index_cache[key] = res
        return res

    def runtime_ctx(self, sctx):
        """Runtime (.py) module context for a stub context, or None."""
        if sctx is None or not self.is_stub(sctx):
            return None
        path = os.path.abspath(sctx.path)
        key = ("rtfor", path)
        if key in self.index_cache:
            return self.index_cache[key]
        self.index_cache[key] = None
        cands = [path[:-1]]
        sd = os.path.join(self.root, "stubs")
        try:
            rel = os.path.relpath(path, sd)
        except ValueError:
            rel = ".."
        if not rel.startswith(".."):
            parts = rel[:-4].split(os.sep)
            if parts and parts[-1] == "__init__":
                parts = parts[:-1]
            if parts:
                base = os.path.join(self.root, *parts)
                cands += [base + ".py", os.path.join(base, "__init__.py")]
        res = None
        for c in cands:
            if os.path.isfile(c):
                res = self.load_local(c)
                break
        self.index_cache[key] = res
        return res

    def qual_path(self, scope):
        """Class-name path from module to `scope` (None if inside a function)."""
        parts = []
        s = scope
        while s is not None and s.parent is not None:
            if not s.is_class:
                return None
            parts.append(s.node.name)
            s = s.parent
        return list(reversed(parts))

    def find_qual(self, ctx, path):
        """Bindings named path[-1] inside the class chain path[:-1] of ctx."""
        if ctx is None or not path:
            return []
        scope = ctx.scope
        for name in path[:-1]:
            cb = None
            for b in scope.bindings():
                if b.name == name and b.kind == "class":
                    cb = b
            if cb is None:
                return []
            scope = self.mkscope(cb.node, scope, ctx)
        return [b for b in scope.bindings() if b.name == path[-1] and b.kind != "star"]

    def stub_lookup(self, ctx, path):
        if ctx is None or self.is_stub(ctx):
            return []
        sctx = self.stub_ctx(ctx)
        if sctx is None:
            return []
        return self.find_qual(sctx, path)

    def stub_funcs(self, fn, parent_scope):
        """Stub FunctionDef bindings matching a runtime function."""
        if parent_scope is None or not isinstance(fn, FUNC_NODES):
            return []
        qp = self.qual_path(parent_scope)
        if qp is None:
            return []
        return [b for b in self.stub_lookup(parent_scope.module, qp + [fn.name])
                if b.kind == "def"]

    def stub_class_scope(self, c):
        if self.is_stub(c.scope.module):
            return None
        qp = self.qual_path(c.scope)
        if qp is None:
            return None
        for b in reversed(self.stub_lookup(c.scope.module, qp + [c.node.name])):
            if b.kind == "class":
                return self.mkscope(b.node, b.scope, b.scope.module)
        return None

    def stub_member_bindings(self, val, name):
        cls = val.cls if isinstance(val, LocalInstance) else val
        for c in self.class_mro(cls):
            if not isinstance(c, LocalClass):
                continue
            sc = self.stub_class_scope(c)
            if sc is None:
                continue
            bs = [b for b in sc.bindings() if b.name == name and b.kind != "star"]
            if bs:
                return bs
        return []

    def unstub(self, vals):
        out = []
        for v in vals:
            out.append(self._unstub(v))
        return dedup(out)

    def _unstub(self, v):
        if isinstance(v, LocalInstance):
            c = self._unstub(v.cls)
            return v if c is v.cls else LocalInstance(c, v.args)
        if isinstance(v, LocalModule):
            if self.is_stub(v.ctx):
                rt = self.runtime_ctx(v.ctx)
                if rt is not None:
                    return LocalModule(rt)
            return v
        if isinstance(v, (LocalClass, LocalFunc)) and not isinstance(v.node, ast.Lambda):
            ctx = v.scope.module if v.scope is not None else None
            if ctx is None or not self.is_stub(ctx):
                return v
            rt = self.runtime_ctx(ctx)
            qp = self.qual_path(v.scope)
            if rt is None or qp is None:
                return v
            kind = "class" if isinstance(v, LocalClass) else "def"
            for b in reversed(self.find_qual(rt, qp + [v.node.name])):
                if b.kind == kind:
                    if kind == "class":
                        return LocalClass(b.node, b.scope)
                    return LocalFunc(b.node, b.scope, v.bound)
            return v
        return v

    def stub_binding_values(self, b):
        """Annotation-derived values from a stub for a runtime assignment."""
        ctx = b.scope.module
        if self.is_stub(ctx):
            return None
        s = b.scope
        if s.is_function:
            if isinstance(b.target, ast.Attribute) and s.parent is not None and s.parent.is_class:
                s = s.parent
            else:
                return None
        qp = self.qual_path(s)
        if qp is None:
            return None
        for sb in reversed(self.stub_lookup(ctx, qp + [b.name])):
            if sb.kind == "assign" and isinstance(sb.extra, ast.AST):
                vals = self.unstub(self.annotation_values(sb.extra, sb.scope))
                if vals:
                    return vals
        return None

    def module_attr_bindings(self, modval, name):
        if isinstance(modval, LocalModule):
            st = self.flow_state(modval.ctx.scope, name, None)
            out = [b for b, _ in st if b is not OUTER]
            if not out:
                sctx = self.stub_ctx(modval.ctx)
                if sctx is not None:
                    st = self.flow_state(sctx.scope, name, None)
                    out = [b for b, _ in st if b is not OUTER]
            return out
        return []

    def module_all(self, ctx):
        """Names listed in a module's __all__, or None."""
        key = ("all", id(ctx.tree))
        if key in self.index_cache:
            return self.index_cache[key]
        names = None

        def strs(node):
            if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
                return [e.value for e in node.elts
                        if isinstance(e, ast.Constant) and isinstance(e.value, str)]
            return None

        def visit(stmts):
            nonlocal names
            for st in stmts:
                if isinstance(st, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id == "__all__" for t in st.targets):
                    v = strs(st.value)
                    if v is not None:
                        names = v
                    elif isinstance(st.value, ast.BinOp):
                        l, r = strs(st.value.left), strs(st.value.right)
                        if l is not None and r is not None:
                            names = l + r
                elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name) \
                        and st.target.id == "__all__" and st.value is not None:
                    v = strs(st.value)
                    if v is not None:
                        names = v
                elif isinstance(st, ast.AugAssign) and isinstance(st.target, ast.Name) \
                        and st.target.id == "__all__":
                    v = strs(st.value)
                    if v is not None:
                        names = (names or []) + v
                elif isinstance(st, ast.Expr) and isinstance(st.value, ast.Call):
                    f = st.value.func
                    if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) \
                            and f.value.id == "__all__" and st.value.args:
                        a = st.value.args[0]
                        if f.attr == "extend":
                            v = strs(a)
                            if v is not None:
                                names = (names or []) + v
                        elif f.attr == "append" and isinstance(a, ast.Constant) \
                                and isinstance(a.value, str):
                            names = (names or []) + [a.value]
                elif isinstance(st, (ast.If, ast.Try)):
                    visit(st.body)
                    visit(getattr(st, "orelse", []))
                    for h in getattr(st, "handlers", []):
                        visit(h.body)
        visit(ctx.tree.body)
        if names is not None:
            names = list(dict.fromkeys(names))
        self.index_cache[key] = names
        return names

    IMPORT_KINDS = ("import", "importfrom", "starref", "star")

    def follow_binding(self, b, seen=None):
        """Follow an import binding to its final definitions.
        Returns (terminals, unresolved) where terminals are Bindings or Values."""
        if seen is None:
            seen = set()
        if b.kind not in self.IMPORT_KINDS:
            return [b], False
        key = (id(b), b.name)
        if key in seen or len(seen) > 50:
            return [], True
        seen.add(key)
        if b.kind == "import":
            dotted, asname = b.extra
            if asname:
                alias = b.target
                dotted = alias.name if alias is not None else dotted
            m = self.resolve_module(b.scope.module, dotted)
            if isinstance(m, LocalModule):
                return [m], False
            return [], True
        if b.kind == "starref":
            kind, ref = b.extra
            if kind == "binding":
                return self.follow_binding(ref, seen)
            if kind == "value" and isinstance(ref, LocalModule):
                return [ref], False
            return [], True
        if b.kind == "star":
            return [], True
        node = b.node
        mod = self.resolve_module(b.scope.module, node.module or "", node.level or 0)
        if not isinstance(mod, LocalModule):
            return [], True
        return self.follow_module_attr(mod, b.extra, seen)

    def follow_module_attr(self, mod, name, seen=None):
        if seen is None:
            seen = set()
        bs = self.module_attr_bindings(mod, name)
        if bs:
            out = []
            unresolved = False
            for nb in bs:
                t, u = self.follow_binding(nb, seen)
                out.extend(t)
                unresolved = unresolved or u
            return out, unresolved
        vals = [v for v in self.module_attr_values(mod, name) if isinstance(v, LocalModule)]
        if vals:
            return vals, False
        return [], True

    def submodule_names(self, modval):
        if isinstance(modval, LocalModule):
            if modval.ctx.pkg_dir:
                return list_dir_modules(modval.ctx.pkg_dir)
            return set()
        if isinstance(modval, RealModule):
            out = set()
            obj = modval.obj
            for n in dir(obj):
                try:
                    if inspect.ismodule(getattr(obj, n)) and _is_ident(n):
                        out.add(n)
                except Exception:
                    pass
            path = getattr(obj, "__path__", None)
            if path:
                try:
                    import pkgutil
                    out |= {m.name for m in pkgutil.iter_modules(list(path))}
                except Exception:
                    pass
            return out
        return set()

    def module_attr_values(self, modval, name):
        if isinstance(modval, RealModule):
            try:
                return [wrap_real(getattr(modval.obj, name))]
            except Exception:
                sub = self.import_real(modval.obj.__name__ + "." + name)
                return [RealModule(sub)] if sub is not None else []
        if isinstance(modval, LocalModule):
            bs = self.module_attr_bindings(modval, name)
            if bs:
                out = []
                for b in bs:
                    out.extend(self.infer_binding(b))
                return dedup(out)
            if modval.ctx.pkg_dir and _is_ident(name):
                sub = self.find_local_module(modval.ctx.pkg_dir, name)
                if sub:
                    return [LocalModule(sub)]
        return []

    def module_attr(self, modval, name):
        vals = self.module_attr_values(modval, name)
        return vals[0] if vals else None

    def module_names(self, modval, private=False, use_all=True, submodules=False):
        """Exported names of a module -> list of (name, member ref).
        Honours __all__ (when use_all); otherwise names not starting with '_'
        (unless `private`)."""
        out = []
        if isinstance(modval, RealModule):
            obj = modval.obj
            allnames = getattr(obj, "__all__", None) if use_all else None
            if isinstance(allnames, (list, tuple)) and \
                    all(isinstance(n, str) for n in allnames):
                names = list(allnames)
            else:
                names = [n for n in dir(obj) if private or not n.startswith("_")]
            for n in names:
                try:
                    out.append((n, ("real", getattr(obj, n))))
                except Exception:
                    sub = self.import_real(obj.__name__ + "." + n)
                    out.append((n, ("value", RealModule(sub)) if sub is not None
                                else ("none", None)))
        elif isinstance(modval, LocalModule):
            seen = {}
            for b in self.scope_bindings(modval.ctx.scope):
                seen[b.name] = ("binding", b)
            sctx = self.stub_ctx(modval.ctx)
            if sctx is not None:
                for b in sctx.scope.bindings():
                    if b.kind in ("star", "import", "importfrom"):
                        continue
                    seen.setdefault(b.name, ("binding", b))
            allnames = self.module_all(modval.ctx) if use_all else None
            if allnames is not None:
                for n in allnames:
                    if n in seen:
                        out.append((n, seen[n]))
                    else:
                        vals = self.module_attr_values(modval, n)
                        out.append((n, ("value", vals[0]) if vals else ("none", None)))
            else:
                for n, v in seen.items():
                    if private or not n.startswith("_"):
                        out.append((n, v))
        if submodules:
            have = {n for n, _ in out}
            allnames = None
            if use_all and isinstance(modval, LocalModule):
                allnames = self.module_all(modval.ctx)
            for n in sorted(self.submodule_names(modval)):
                if n in have:
                    continue
                if not private and n.startswith("_"):
                    continue
                if allnames is not None and n not in allnames:
                    continue
                vals = self.module_attr_values(modval, n)
                out.append((n, ("value", vals[0]) if vals else ("modname", n)))
        return out

    # --- scope bindings (with star expansion) -------------------------
    def scope_bindings(self, scope):
        """Visible bindings of a scope in order, star imports expanded."""
        result = []
        for b in scope.bindings():
            if not self.visible(b):
                continue
            if b.kind == "star":
                key = ("star", id(b))
                if key in self.active:
                    continue
                self.active.add(key)
                try:
                    node = b.node
                    mod = self.resolve_module(scope.module, node.module or "", node.level or 0)
                    if mod is not None:
                        for n, ref in self.module_names(mod):
                            result.append(Binding(n, "starref", node, b.lineno, scope,
                                                  extra=ref, owner=b.owner))
                finally:
                    self.active.discard(key)
            else:
                result.append(b)
        return result

    def lookup_in_scope(self, scope, name):
        found = None
        for b in self.scope_bindings(scope):
            if b.name == name:
                found = b
        return found

    # --- flow analysis -------------------------------------------------
    def owner_index(self, scope):
        key = id(scope.node)
        idx = self.index_cache.get(key)
        if idx is None:
            idx = {}
            for b in self.scope_bindings(scope):
                idx.setdefault(id(b.owner) if b.owner is not None else None, []).append(b)
            self.index_cache[key] = idx
        return idx

    def flow_state(self, scope, name, pos):
        """Reaching bindings of `name` in `scope` at `pos` (None = end of scope).
        Returns list of (binding | OUTER, narrows)."""
        key = (id(scope.node), name, pos)
        if key in self.flow_cache:
            return self.flow_cache[key]
        self.flow_cache[key] = []
        idx = self.owner_index(scope)
        init = []
        if scope.is_function:
            init = [(b, ()) for b in idx.get(None, []) if b.name == name and b.kind == "param"]
        body = scope.node.body if not isinstance(scope.node, ast.Lambda) else []
        exits = []
        fl = _Flow(self, scope, name, pos, idx, exits)
        st, _ = fl.run(body, init)
        if pos is None:
            st = _union(st, *exits)
        elif st is None:
            st = _union(*exits)
        st = st or []
        self.flow_cache[key] = st
        return st

    def parent_scope(self, scope):
        p = scope.parent
        while p is not None and p.is_class:
            p = p.parent
        return p

    def name_bindings(self, scope, name, pos):
        """goto: bindings for a name usage. Returns (bindings, builtin_obj)."""
        s = scope
        p = pos
        while s is not None:
            st = self.flow_state(s, name, p)
            bs = [b for b, _ in st if b is not OUTER]
            if bs:
                return bs, None
            s = self.parent_scope(s)
            p = None
        if hasattr(builtins, name):
            return [], getattr(builtins, name)
        return [], None

    def infer_name(self, scope, name, pos):
        if scope is None:
            if hasattr(builtins, name):
                return [wrap_real(getattr(builtins, name))]
            nv = ns_lookup(name)
            return [nv] if nv is not None else []
        st = self.flow_state(scope, name, pos)
        if not st:
            return self.infer_name(self.parent_scope(scope), name, None)
        vals = []
        for b, ns in st:
            if b is OUTER:
                v = self.infer_name(self.parent_scope(scope), name, None)
            else:
                v = self.infer_binding(b)
            if ns:
                v = self.apply_narrows(v, ns)
            vals.extend(v)
        return dedup(vals)

    def lookup(self, scope, name):
        vals = self.infer_name(scope, name, None)
        return vals[0] if vals else None

    # --- narrowing -----------------------------------------------------
    def narrows_for(self, test, positive, name, scope):
        if isinstance(test, ast.BoolOp):
            if isinstance(test.op, ast.And) and positive:
                out = []
                for v in test.values:
                    out.extend(self.narrows_for(v, True, name, scope))
                return out
            if isinstance(test.op, ast.Or) and not positive:
                out = []
                for v in test.values:
                    out.extend(self.narrows_for(v, False, name, scope))
                return out
            return []
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            return self.narrows_for(test.operand, not positive, name, scope)
        if isinstance(test, ast.Call) and isinstance(test.func, ast.Name) \
                and test.func.id == "isinstance" and len(test.args) == 2 \
                and isinstance(test.args[0], ast.Name) and test.args[0].id == name:
            return [("isinstance", test.args[1], scope, positive)]
        if isinstance(test, ast.Compare) and len(test.ops) == 1:
            left, right = test.left, test.comparators[0]
            if isinstance(right, ast.Name) and right.id == name:
                left, right = right, left
            if isinstance(left, ast.Name) and left.id == name and \
                    isinstance(right, ast.Constant) and right.value is None:
                op = test.ops[0]
                if isinstance(op, (ast.Is, ast.Eq)):
                    return [("none", None, scope, positive)]
                if isinstance(op, (ast.IsNot, ast.NotEq)):
                    return [("none", None, scope, not positive)]
            return []
        if isinstance(test, ast.Name) and test.id == name and positive:
            return [("none", None, scope, False)]
        return []

    def is_none(self, v):
        return isinstance(v, RealInstance) and v.cls is type(None)

    def is_inst_of(self, v, c):
        if isinstance(c, RealClass) and c.obj is object:
            return True
        if isinstance(v, LocalInstance):
            for m in self.class_mro(v.cls):
                if isinstance(c, LocalClass) and isinstance(m, LocalClass) and m.node is c.node:
                    return True
                if isinstance(c, RealClass) and isinstance(m, RealClass):
                    try:
                        if issubclass(m.obj, c.obj):
                            return True
                    except Exception:
                        pass
            return False
        if isinstance(v, RealInstance) and isinstance(c, RealClass):
            try:
                return issubclass(v.cls, c.obj)
            except Exception:
                return False
        return False

    def classinfo(self, node, scope):
        if isinstance(node, ast.Tuple):
            out = []
            for e in node.elts:
                out.extend(self.classinfo(e, scope))
            return out
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return self.classinfo(node.left, scope) + self.classinfo(node.right, scope)
        vals = self.infer_expr(node, scope, None)
        return [v for v in vals if isinstance(v, (LocalClass, RealClass))]

    def apply_narrows(self, values, ns):
        for kind, node, scope, positive in ns:
            if kind == "none":
                if positive:
                    values = [NONE_INST]
                else:
                    values = [v for v in values if not self.is_none(v)]
            elif kind == "isinstance":
                classes = self.classinfo(node, scope)
                if not classes:
                    continue
                if positive:
                    kept = [v for v in values if any(self.is_inst_of(v, c) for c in classes)]
                    if not kept:
                        kept = [self.instantiate(c) for c in classes]
                    values = dedup(kept)
                else:
                    values = [v for v in values if not any(self.is_inst_of(v, c) for c in classes)]
        return values

    # --- evaluation ----------------------------------------------------
    def eval_binding(self, b):
        vals = self.infer_binding(b)
        return vals[0] if vals else None

    def infer_binding(self, b):
        key = ("b", id(b), b.name, self._ctx_sig())
        if key in self.memo:
            return self.memo[key]
        if key in self.active or len(self.active) > MAX_DEPTH or self.over_budget():
            return []
        self.active.add(key)
        try:
            res = dedup(self._infer_binding(b))
        except RecursionError:
            res = []
        finally:
            self.active.discard(key)
        self.memo[key] = res
        return res

    def over_budget(self):
        return time.time() > self.deadline

    def _map_sig(self, mapping):
        out = []
        for k, v in mapping.items():
            if k == "__self__":
                a = v.args[0] if isinstance(v, LocalInstance) and v.args else None
                out.append((k, vkey(v), id(a)))
            else:
                out.append((k, id(v[0])))
        return tuple(sorted(out, key=repr))

    def _ctx_sig(self):
        return tuple(sorted((k, self._map_sig(v[-1])) for k, v in self.call_ctx.items() if v))

    def _infer_binding(self, b):
        k = b.kind
        if k == "def":
            return [LocalFunc(b.node, b.scope)]
        if k == "class":
            return [LocalClass(b.node, b.scope)]
        if k == "import":
            dotted, _ = b.extra
            m = self.resolve_module(b.scope.module, dotted)
            return [m] if m else []
        if k == "importfrom":
            node = b.node
            mod = self.resolve_module(b.scope.module, node.module or "", node.level or 0)
            if mod is None:
                if node.level and not node.module:
                    m = self.resolve_module(b.scope.module, b.extra, node.level)
                    return [m] if m else []
                return []
            return self.module_attr_values(mod, b.extra)
        if k == "starref":
            kind, ref = b.extra
            if kind == "real":
                return [wrap_real(ref)]
            if kind == "binding":
                return self.infer_binding(ref)
            if kind == "value":
                return [ref]
            return []
        if k == "assign":
            sv = self.stub_binding_values(b)
            if sv:
                return sv
            ann = b.extra if isinstance(b.extra, ast.AST) else None
            if ann is not None:
                vals = self.annotation_values(ann, b.scope)
                if vals:
                    return vals
            owner = b.owner if b.owner is not None else b.node
            pos = _start(owner) if hasattr(owner, "lineno") else None
            if b.value is not None:
                return self.infer_expr(b.value, b.scope, pos)
            if isinstance(b.extra, tuple) and b.extra and b.extra[0] == "with":
                item = b.extra[1]
                out = []
                for cm in self.infer_expr(item.context_expr, b.scope, pos):
                    if isinstance(cm, LocalInstance):
                        for enter in self.get_attr_values(cm, "__enter__"):
                            out.extend(self.infer_call(enter, None, b.scope, pos))
                    elif isinstance(cm, RealInstance) and hasattr(cm.cls, "__enter__"):
                        out.append(cm)
                return out
            return []
        if k == "param":
            return self.eval_param(b)
        if k == "other" and isinstance(b.owner, (ast.For, ast.AsyncFor)) \
                and isinstance(b.target, ast.Name) and b.owner.target is b.target:
            return self.iter_values(b.owner.iter, b.scope, _start(b.owner))
        if k == "except":
            if b.value is None:
                return []
            return [self.instantiate(c) for c in self.classinfo(b.value, b.scope)]
        return []

    def iter_values(self, node, scope, pos):
        """Values produced by iterating over `node`."""
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            out = []
            for e in node.elts:
                if not isinstance(e, ast.Starred):
                    out.extend(self.infer_expr(e, scope, pos))
            return dedup(out)
        if isinstance(node, ast.Dict):
            out = []
            for k in node.keys:
                if k is not None:
                    out.extend(self.infer_expr(k, scope, pos))
            return dedup(out)
        out = []
        for v in self.infer_expr(node, scope, pos):
            if isinstance(v, RealInstance):
                if v.cls in (str,):
                    out.append(v)
                elif v.cls in (range, bytes, bytearray):
                    out.append(RealInstance(int))
            elif isinstance(v, LocalInstance):
                for it in self.get_attr_values(v, "__iter__"):
                    for r in self.infer_call(it, None, scope, pos):
                        if isinstance(r, LocalInstance):
                            for nx in self.get_attr_values(r, "__next__"):
                                out.extend(self.infer_call(nx, None, scope, pos))
        return dedup(out)

    def _top_ctx(self, fn):
        stack = self.call_ctx.get(id(fn))
        return stack[-1] if stack else None

    def eval_param(self, b):
        fn = b.scope.node
        parent = b.scope.parent
        ctx = self._top_ctx(fn)
        if b.extra == "first" and parent is not None and parent.is_class \
                and isinstance(fn, FUNC_NODES):
            decos = _deco_names(fn)
            if "staticmethod" not in decos:
                cls = LocalClass(parent.node, parent.parent)
                if "classmethod" in decos:
                    return [cls]
                if ctx is not None and "__self__" in ctx:
                    return [ctx["__self__"]]
                return [LocalInstance(cls)]
        if isinstance(fn, FUNC_NODES):
            for sb in reversed(self.stub_funcs(fn, parent)):
                sargs = sb.node.args
                for a in (list(getattr(sargs, "posonlyargs", [])) + list(sargs.args) +
                          list(sargs.kwonlyargs) + [sargs.vararg, sargs.kwarg]):
                    if a is not None and a.arg == b.name and a.annotation is not None:
                        vals = self.unstub(self.annotation_values(a.annotation, sb.scope))
                        if vals:
                            if b.extra == "vararg":
                                return [RealInstance(tuple)]
                            if b.extra == "kwarg":
                                return [RealInstance(dict)]
                            return vals
        if ctx is not None and b.name in ctx:
            expr, cscope, cpos = ctx[b.name]
            saved = self.call_ctx.pop(id(fn))
            try:
                vals = self.infer_expr(expr, cscope, cpos)
            finally:
                self.call_ctx[id(fn)] = saved
            if vals:
                return vals
        if b.extra == "vararg":
            return [RealInstance(tuple)]
        if b.extra == "kwarg":
            return [RealInstance(dict)]
        ann = getattr(b.node, "annotation", None)
        if ann is not None:
            vals = self.annotation_values(ann, parent or b.scope)
            if vals:
                return vals
        default = self.param_default(fn, b.node)
        if default is not None:
            return self.infer_expr(default, parent or b.scope, None)
        if (ctx is None or set(ctx) <= {"__self__"}) and isinstance(fn, FUNC_NODES) \
                and setting("dynamic_params"):
            return self.call_site_values(b)
        return []

    def call_sites(self, module):
        """List of (call node, scope, pos) for every call in a module."""
        key = ("calls", id(module.tree))
        cached = self.index_cache.get(key)
        if cached is not None:
            return cached
        out = []
        self.index_cache[key] = out

        def visit(node, scope):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    for d in child.decorator_list:
                        visit(d, scope)
                    visit_body(child, self.mkscope(child, scope, module))
                    continue
                if isinstance(child, ast.Call):
                    out.append((child, scope))
                visit(child, scope)

        def visit_body(node, scope):
            for st in node.body:
                visit_stmt(st, scope)

        def visit_stmt(st, scope):
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                visit_body(st, self.mkscope(st, scope, module))
                return
            if isinstance(st, ast.Call):
                out.append((st, scope))
            visit(st, scope)

        visit_body(module.tree, module.scope)
        return out

    def call_site_values(self, b):
        fn = b.scope.node
        key = ("dyn", id(fn))
        if key in self.active:
            return []
        self.active.add(key)
        try:
            module = b.scope.module
            is_method = b.scope.parent is not None and b.scope.parent.is_class
            out = []
            n = 0
            for call, cscope in self.call_sites(module):
                f = call.func
                fname = f.id if isinstance(f, ast.Name) else \
                    f.attr if isinstance(f, ast.Attribute) else None
                target = fn.name
                skip = False
                if is_method:
                    if fn.name == "__init__" and isinstance(f, ast.Name) and \
                            f.id == b.scope.parent.node.name:
                        skip = True
                    elif fname == fn.name and isinstance(f, ast.Attribute):
                        skip = True
                    else:
                        continue
                elif fname != target:
                    continue
                if is_method and fn.name != "__init__" and fname != fn.name:
                    continue
                callee = self.infer_expr(f, cscope, _start(call))
                ok = any(isinstance(v, LocalFunc) and v.node is fn for v in callee)
                if not ok and is_method and fn.name == "__init__":
                    ok = any(isinstance(v, LocalClass) and v.node is b.scope.parent.node
                             for v in callee)
                if not ok:
                    continue
                mapping = self.map_args(fn, call, cscope, _start(call), skip)
                if b.name in mapping:
                    expr, sc, p = mapping[b.name]
                    out.extend(self.infer_expr(expr, sc, p))
                n += 1
                if n > 20:
                    break
            return dedup(out)
        finally:
            self.active.discard(key)

    def param_default(self, fn, arg):
        args = fn.args
        pos = list(getattr(args, "posonlyargs", [])) + list(args.args)
        if arg in pos:
            i = pos.index(arg)
            off = len(pos) - len(args.defaults)
            if i >= off:
                return args.defaults[i - off]
        if arg in args.kwonlyargs:
            return args.kw_defaults[args.kwonlyargs.index(arg)]
        return None

    def instantiate(self, c):
        if isinstance(c, LocalClass):
            return LocalInstance(c)
        if isinstance(c, RealClass):
            if c.obj is type(None):
                return NONE_INST
            return RealInstance(c.obj)
        return None

    TYPING_CONTAINERS = {"List": list, "list": list, "Dict": dict, "dict": dict,
                         "Set": set, "set": set, "Tuple": tuple, "tuple": tuple,
                         "FrozenSet": frozenset, "frozenset": frozenset,
                         "DefaultDict": dict, "Sequence": list, "Iterable": list,
                         "Mapping": dict}

    def annotation_values(self, node, scope):
        if node is None:
            return []
        if isinstance(node, ast.Constant):
            if node.value is None:
                return [NONE_INST]
            if isinstance(node.value, str):
                try:
                    sub = ast.parse(node.value.strip(), mode="eval").body
                except SyntaxError:
                    return []
                return self.annotation_values(sub, scope)
            return []
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return dedup(self.annotation_values(node.left, scope) +
                         self.annotation_values(node.right, scope))
        if isinstance(node, ast.Subscript):
            base = node.value
            bname = base.id if isinstance(base, ast.Name) else \
                base.attr if isinstance(base, ast.Attribute) else None
            sl = node.slice
            elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
            if bname == "Optional":
                return dedup(self.annotation_values(sl, scope) + [NONE_INST])
            if bname == "Union":
                out = []
                for e in elts:
                    out.extend(self.annotation_values(e, scope))
                return dedup(out)
            if bname in ("Annotated", "ClassVar", "Final", "InitVar", "Required",
                         "NotRequired", "ReadOnly"):
                return self.annotation_values(elts[0], scope)
            if bname in ("Type", "type"):
                return [v for v in self.infer_expr(elts[0], scope, None)
                        if isinstance(v, (LocalClass, RealClass))]
            if bname in self.TYPING_CONTAINERS:
                return [RealInstance(self.TYPING_CONTAINERS[bname])]
            return self.annotation_values(base, scope)
        if isinstance(node, (ast.Name, ast.Attribute)):
            out = []
            for v in self.infer_expr(node, scope, None):
                inst = self.instantiate(v)
                if inst is not None:
                    out.append(inst)
            return dedup(out)
        return []

    def eval_expr(self, node, scope):
        vals = self.infer_expr(node, scope, None)
        return vals[0] if vals else None

    def infer_expr(self, node, scope, pos=None):
        self.depth += 1
        try:
            if self.depth > MAX_DEPTH or self.over_budget():
                return []
            return dedup(self._infer_expr(node, scope, pos))
        except RecursionError:
            return []
        finally:
            self.depth -= 1

    NUMERIC = (bool, int, float, complex)

    def _binop(self, l, r, op):
        if not (isinstance(l, RealInstance) and isinstance(r, RealInstance)):
            return None
        a, b = l.cls, r.cls
        if isinstance(op, ast.Mod) and a in (str, bytes):
            return l
        if a in self.NUMERIC and b in self.NUMERIC:
            if isinstance(op, ast.Div):
                return RealInstance(complex if complex in (a, b) else float)
            order = [bool, int, float, complex]
            res = order[max(order.index(a), order.index(b))]
            if res is bool:
                res = int
            return RealInstance(res)
        if a is b and a in (str, bytes, list, tuple) and isinstance(op, ast.Add):
            return l
        if a in (str, bytes, list, tuple) and b in (int, bool) and isinstance(op, ast.Mult):
            return l
        if b in (str, bytes, list, tuple) and a in (int, bool) and isinstance(op, ast.Mult):
            return r
        if a is b and a in (set, frozenset):
            return l
        return None

    def _infer_expr(self, node, scope, pos):
        if isinstance(node, ast.Constant):
            return [RealInstance(type(node.value))]
        for t, py in LITERAL_TYPES.items():
            if isinstance(node, t):
                return [RealInstance(py)]
        if isinstance(node, ast.Name):
            return self.infer_name(scope, node.id, pos)
        if isinstance(node, ast.Attribute):
            out = []
            for base in self.infer_expr(node.value, scope, pos):
                out.extend(self.get_attr_values(base, node.attr))
            return out
        if isinstance(node, ast.Call):
            out = []
            for f in self.infer_expr(node.func, scope, pos):
                out.extend(self.infer_call(f, node, scope, pos))
            return out
        if isinstance(node, ast.BinOp):
            out = []
            ls = self.infer_expr(node.left, scope, pos)
            rs = self.infer_expr(node.right, scope, pos)
            for l in ls:
                for r in rs:
                    v = self._binop(l, r, node.op)
                    if v is not None:
                        out.append(v)
            return out
        if isinstance(node, ast.BoolOp):
            out = []
            for v in node.values:
                out.extend(self.infer_expr(v, scope, pos))
            return out
        if isinstance(node, ast.Compare):
            return [RealInstance(bool)]
        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not):
                return [RealInstance(bool)]
            return self.infer_expr(node.operand, scope, pos)
        if isinstance(node, ast.IfExp):
            return self.infer_expr(node.body, scope, pos) + \
                self.infer_expr(node.orelse, scope, pos)
        if isinstance(node, getattr(ast, "NamedExpr", ())):
            return self.infer_expr(node.value, scope, pos)
        if isinstance(node, ast.Subscript):
            out = []
            for base in self.infer_expr(node.value, scope, pos):
                if isinstance(base, RealInstance) and base.cls in (str, bytes):
                    out.append(base)
                elif isinstance(base, RealInstance) and isinstance(node.slice, ast.Slice) \
                        and base.cls in (list, tuple):
                    out.append(base)
            return out
        return []

    def map_args(self, fn, call, scope, pos, skip_first):
        mapping = {}
        if call is None:
            return mapping
        args = fn.args
        params = list(getattr(args, "posonlyargs", [])) + list(args.args)
        if skip_first:
            params = params[1:]
        for i, a in enumerate(call.args):
            if isinstance(a, ast.Starred):
                break
            if i < len(params):
                mapping[params[i].arg] = (a, scope, pos)
        names = {p.arg for p in params} | {p.arg for p in args.kwonlyargs}
        for kw in call.keywords:
            if kw.arg and kw.arg in names:
                mapping[kw.arg] = (kw.value, scope, pos)
        return mapping

    def push_ctx(self, fn, mapping):
        self.call_ctx.setdefault(id(fn), []).append(mapping)

    def pop_ctx(self, fn):
        stack = self.call_ctx.get(id(fn))
        if stack:
            stack.pop()
            if not stack:
                del self.call_ctx[id(fn)]

    def infer_call(self, f, call, scope, pos):
        if isinstance(f, LocalClass):
            return [LocalInstance(f, (call, scope, pos) if call is not None else None)]
        if isinstance(f, RealClass):
            if f.obj is super and scope is not None:
                s = scope
                while s is not None and not s.is_class:
                    s = s.parent
                if s is not None:
                    mro = self.class_mro(LocalClass(s.node, s.parent))
                    for base in mro[1:2]:
                        inst = self.instantiate(base)
                        return [inst] if inst is not None else []
                    return [RealInstance(object)]
            if f.obj is type:
                if call is not None and len(call.args) == 1:
                    out = []
                    for v in self.infer_expr(call.args[0], scope, pos):
                        if isinstance(v, LocalInstance):
                            out.append(v.cls)
                        elif isinstance(v, RealInstance):
                            out.append(RealClass(v.cls))
                    return out
                return []
            return [RealInstance(f.obj)]
        if isinstance(f, LocalFunc):
            if isinstance(f.node, ast.Lambda):
                return []
            is_method = f.scope is not None and f.scope.is_class
            decos = _deco_names(f.node)
            skip_first = is_method and "staticmethod" not in decos and \
                (f.bound is not None or "classmethod" in decos)
            mapping = self.map_args(f.node, call, scope, pos, skip_first)
            if f.bound is not None:
                mapping["__self__"] = f.bound
            self.push_ctx(f.node, mapping)
            try:
                return self.return_values(f)
            finally:
                self.pop_ctx(f.node)
        if isinstance(f, RealObj):
            name = getattr(f.obj, "__name__", None)
            if getattr(builtins, name or "-", None) is f.obj and name in BUILTIN_RETURNS:
                r = BUILTIN_RETURNS[name]
                return [RealInstance(r)] if r is not None else [NONE_INST]
            return []
        if isinstance(f, LocalInstance):
            out = []
            for c in self.get_attr_values(f, "__call__"):
                out.extend(self.infer_call(c, call, scope, pos))
            return out
        return []

    def return_values(self, f):
        node = f.node
        key = ("ret", id(node), self._ctx_sig())
        if key in self.memo:
            return self.memo[key]
        if key in self.active or self.over_budget():
            return []
        self.active.add(key)
        try:
            res = self._return_values(f)
        finally:
            self.active.discard(key)
        self.memo[key] = res
        return res

    def _return_values(self, f):
        node = f.node
        sfs = self.stub_funcs(node, f.scope) if f.scope is not None else []
        if sfs:
            out = []
            for sb in sfs:
                if sb.node.returns is not None:
                    out.extend(self.annotation_values(sb.node.returns, sb.scope))
            if any(sb.node.returns is not None for sb in sfs):
                return self.unstub(out)
        if f.scope is not None and self.is_stub(f.scope.module):
            if node.returns is None:
                return []
            return self.unstub(self.annotation_values(node.returns, f.scope))
        if True:
            if node.returns is not None:
                return self.annotation_values(node.returns, f.scope)
            fscope = self.mkscope(node, f.scope, f.scope.module)
            ck = ("rets", id(node))
            if ck not in self.index_cache:
                self.index_cache[ck] = _collect_returns(node.body)
            rets, has_yield = self.index_cache[ck]
            if has_yield:
                import types as _types
                return [RealInstance(_types.GeneratorType)]
            if not any(r.value is not None for r in rets):
                return [NONE_INST]
            out = []
            for r in rets:
                if r.value is None:
                    out.append(NONE_INST)
                else:
                    out.extend(self.infer_expr(r.value, fscope, _start(r)))
            return dedup(out)

    # --- attributes ----------------------------------------------------
    def class_mro(self, cls, seen=None):
        """Yield LocalClass / RealClass objects in lookup order."""
        if seen is None:
            seen = set()
        if id(cls.node) in seen:
            return []
        seen.add(id(cls.node))
        out = [cls]
        for base in cls.node.bases:
            bv = self.eval_expr(base, cls.scope)
            if isinstance(bv, LocalClass):
                out.extend(self.class_mro(bv, seen))
            elif isinstance(bv, RealClass) and bv.obj is not object:
                out.append(bv)
        return out

    def class_scope(self, cls):
        return self.mkscope(cls.node, cls.scope, cls.scope.module)

    def class_members(self, cls):
        """dict name -> ('binding', b) | ('real', obj), in MRO priority."""
        members = {}
        for c in self.class_mro(cls):
            if isinstance(c, LocalClass):
                sc = self.class_scope(c)
                local = {}
                for b in sc.bindings():
                    if b.kind == "star":
                        continue
                    local[b.name] = ("binding", b)
                for n, v in local.items():
                    members.setdefault(n, v)
                ssc = self.stub_class_scope(c)
                if ssc is not None:
                    for b in ssc.bindings():
                        if b.kind != "star":
                            members.setdefault(b.name, ("binding", b))
            else:
                base_obj_names = set(dir(object))
                for n in dir(c.obj):
                    if n in base_obj_names:
                        continue
                    try:
                        members.setdefault(n, ("real", getattr(c.obj, n)))
                    except Exception:
                        pass
        return members

    def instance_members(self, cls):
        members = dict(self.class_members(cls))
        for c in self.class_mro(cls):
            if not isinstance(c, LocalClass):
                continue
            for n, bs in self.instance_attrs(c).items():
                members.setdefault(n, ("binding", bs[0]))
        return members

    def instance_attrs(self, cls):
        """name -> list of Bindings for `self.<name> = ...` in methods
        (__init__ first)."""
        key = ("iattrs", id(cls.node))
        cache = self.index_cache.get(key)
        if cache is not None:
            return cache
        out = {}
        self.index_cache[key] = out
        cscope = self.class_scope(cls)
        methods = [st for st in cls.node.body if isinstance(st, FUNC_NODES)]
        methods.sort(key=lambda m: 0 if m.name == "__init__" else 1)
        for fn in methods:
            if "staticmethod" in _deco_names(fn) or "classmethod" in _deco_names(fn):
                continue
            args = list(getattr(fn.args, "posonlyargs", [])) + list(fn.args.args)
            if not args:
                continue
            selfname = args[0].arg
            fscope = self.mkscope(fn, cscope, cls.scope.module)

            def visit(stmts):
                for st in stmts:
                    if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        continue
                    targets = []
                    value = None
                    ann = None
                    if isinstance(st, ast.Assign):
                        targets = st.targets
                        value = st.value
                    elif isinstance(st, ast.AnnAssign):
                        targets = [st.target]
                        value = st.value
                        ann = st.annotation
                    elif isinstance(st, ast.AugAssign):
                        targets = [st.target]
                    for t in targets:
                        tup = isinstance(t, (ast.Tuple, ast.List))
                        subs = t.elts if tup else [t]
                        vals = None
                        if tup and isinstance(value, (ast.Tuple, ast.List)) and \
                                len(value.elts) == len(subs):
                            vals = value.elts
                        for i, sub in enumerate(subs):
                            if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name) \
                                    and sub.value.id == selfname:
                                v = value if not tup else (vals[i] if vals else None)
                                kind = "other" if isinstance(st, ast.AugAssign) else "assign"
                                out.setdefault(sub.attr, []).append(
                                    Binding(sub.attr, kind, st, st.lineno, fscope, value=v,
                                            extra=ann, target=sub, owner=st))
                    for field in ("body", "orelse", "finalbody"):
                        sub = getattr(st, field, None)
                        if isinstance(sub, list):
                            visit(sub)
                    for h in getattr(st, "handlers", []) or []:
                        visit(h.body)
                    for case in getattr(st, "cases", []) or []:
                        visit(case.body)
            visit(fn.body)
        return out

    def init_attrs(self, cls):
        return {n: ("binding", bs[0]) for n, bs in self.instance_attrs(cls).items()}

    def member_bindings(self, val, name):
        """Bindings defining attribute `name` on a local class/instance."""
        if isinstance(val, LocalInstance):
            cls, inst = val.cls, True
        elif isinstance(val, LocalClass):
            cls, inst = val, False
        else:
            return []
        for c in self.class_mro(cls):
            if not isinstance(c, LocalClass):
                continue
            found = []
            cb = self.lookup_class_binding(c, name)
            if cb is not None:
                found.append(cb)
            if inst:
                found.extend(self.instance_attrs(c).get(name, []))
            if found:
                return found
        return []

    def lookup_class_binding(self, c, name):
        found = None
        for b in self.class_scope(c).bindings():
            if b.name == name and b.kind != "star":
                found = b
        return found

    def infer_member_binding(self, b, inst):
        """Infer an attribute binding, with the instance's call context."""
        fn = b.scope.node if b.scope.is_function else None
        if inst is None or fn is None:
            return self.infer_binding(b)
        mapping = {"__self__": inst}
        if fn.name == "__init__" and inst.args is not None:
            call, cscope, cpos = inst.args
            mapping.update(self.map_args(fn, call, cscope, cpos, True))
        self.push_ctx(fn, mapping)
        try:
            return self.infer_binding(b)
        finally:
            self.pop_ctx(fn)

    def get_attr_values(self, val, name):
        if isinstance(val, NsValue):
            bt = val.builtin_type()
            if bt is not None and hasattr(bt, name):
                return self.get_attr_values(RealInstance(bt), name)
            if name in val.attributes:
                return [NsValue(name, {"type": "statement"})]
            return []
        if isinstance(val, (RealModule, LocalModule)):
            return self.module_attr_values(val, name)
        if isinstance(val, (LocalClass, LocalInstance)):
            inst = val if isinstance(val, LocalInstance) else None
            bs = self.member_bindings(val, name) or self.stub_member_bindings(val, name)
            if bs:
                out = []
                for b in bs:
                    for v in self.infer_member_binding(b, inst):
                        if isinstance(v, LocalFunc) and inst is not None and \
                                b.scope.is_class:
                            decos = _deco_names(v.node)
                            if "property" in decos or "cached_property" in decos:
                                out.extend(self.infer_call(LocalFunc(v.node, v.scope, inst),
                                                           None, None, None))
                                continue
                            if "staticmethod" not in decos and "classmethod" not in decos:
                                v = LocalFunc(v.node, v.scope, inst)
                        out.append(v)
                return self.unstub(out)
            cls = val.cls if inst is not None else val
            for c in self.class_mro(cls):
                if isinstance(c, RealClass):
                    try:
                        attr = getattr(c.obj, name)
                    except Exception:
                        continue
                    if isinstance(attr, property):
                        return []
                    return [wrap_real(attr)]
            return []
        if isinstance(val, RealClass):
            try:
                return [wrap_real(getattr(val.obj, name))]
            except Exception:
                return []
        if isinstance(val, RealInstance):
            try:
                attr = getattr(val.cls, name)
            except Exception:
                return []
            if isinstance(attr, property):
                return []
            return [wrap_real(attr)]
        if isinstance(val, RealObj):
            try:
                return [wrap_real(getattr(val.obj, name))]
            except Exception:
                return []
        return []

    def get_attr(self, val, name):
        vals = self.get_attr_values(val, name)
        return vals[0] if vals else None

    def resolve_member(self, m):
        kind, ref = m
        if kind == "real":
            return wrap_real(ref)
        if kind == "binding":
            return self.eval_binding(ref)
        if kind == "value":
            return ref
        return None

    def attr_members(self, val, private=False):
        """Return dict name -> member ref for attribute completion."""
        if isinstance(val, NsValue):
            out = {}
            bt = val.builtin_type()
            if bt is not None:
                out.update(self.attr_members(RealInstance(bt), private))
            for a in val.attributes:
                out.setdefault(a, ("value", NsValue(a, {"type": "statement"})))
            return out
        if isinstance(val, (RealModule, LocalModule)):
            return dict(self.module_names(val, private=private, use_all=False))
        if isinstance(val, LocalClass):
            return self.class_members(val)
        if isinstance(val, LocalInstance):
            return self.instance_members(val.cls)
        if isinstance(val, (RealClass, RealInstance)):
            cls = val.obj if isinstance(val, RealClass) else val.cls
            out = {}
            for n in dir(cls):
                try:
                    out[n] = ("real", getattr(cls, n))
                except Exception:
                    out[n] = ("none", None)
            return out
        if isinstance(val, RealObj):
            out = {}
            for n in dir(val.obj):
                try:
                    out[n] = ("real", getattr(val.obj, n))
                except Exception:
                    out[n] = ("none", None)
            return out
        return {}

    # --- descriptions --------------------------------------------------
    def describe_value(self, name, v):
        if isinstance(v, NsValue):
            return v.typ, "%s (runtime)" % v.typ
        if isinstance(v, (RealModule, LocalModule)):
            return "module", "module " + name
        if isinstance(v, (RealClass, LocalClass)):
            return "class", "class " + name
        if isinstance(v, (RealObj, LocalFunc)):
            return "function", "def %s(...)" % name
        if isinstance(v, RealInstance):
            return "instance", "instance of " + v.cls.__name__
        if isinstance(v, LocalInstance):
            return "instance", "instance of " + v.cls.node.name
        return "statement", "statement"

    def describe_real(self, name, obj):
        return self.describe_value(name, wrap_real(obj))

    def describe_binding(self, b):
        k = b.kind
        n = b.name
        if k == "def":
            return "function", "def %s(...)" % n
        if k == "class":
            return "class", "class " + n
        if k == "import":
            return "module", "module " + n
        if k == "param":
            return "param", "param " + n
        if k in ("importfrom", "starref", "assign"):
            v = self.eval_binding(b)
            if k == "assign" and v is None:
                return "statement", "statement"
            return self.describe_value(n, v)
        return "statement", "statement"

    def describe_member(self, name, m):
        kind, ref = m
        if kind == "real":
            return self.describe_real(name, ref)
        if kind == "binding":
            if ref.name != name:
                v = self.eval_binding(ref)
                return self.describe_value(name, v)
            return self.describe_binding(ref)
        if kind == "value":
            return self.describe_value(name, ref)
        if kind == "modname":
            return "module", "module " + name
        return "statement", "statement"


class _Flow:
    """Reaching-definition walk of a statement list for one name."""

    def __init__(self, engine, scope, name, pos, idx, exits):
        self.e = engine
        self.scope = scope
        self.name = name
        self.pos = pos
        self.idx = idx
        self.exits = exits

    def own(self, owner):
        return [b for b in self.idx.get(id(owner), []) if b.name == self.name]

    def narrow(self, state, test, positive):
        if state is None:
            return None
        ns = self.e.narrows_for(test, positive, self.name, self.scope)
        if not ns:
            return state
        if not state:
            state = [(OUTER, ())]
        return [(b, n + tuple(ns)) for b, n in state]

    def walrus(self, owner, state):
        bs = [b for b in self.own(owner) if isinstance(b.node, getattr(ast, "NamedExpr", ()))]
        if bs:
            return [(bs[-1], ())]
        return state

    def owned_in(self, stmts):
        out = []
        for st in stmts:
            for n in ast.walk(st):
                out.extend(self.own(n))
        return [(b, ()) for b in out]

    def run(self, stmts, state):
        pos = self.pos
        for st in stmts:
            if state is None:
                return None, False
            if pos is not None:
                if _start(st) > pos:
                    return state, True
                if pos <= _end(st):
                    return self.inside(st, state), True
            state = self.apply(st, state)
        return state, False

    def sub(self, stmts, state):
        r, _ = self.run(stmts, state)
        return r

    def inside(self, st, state):
        pos = self.pos
        if isinstance(st, (ast.If, ast.While)):
            if pos <= _end(st.test):
                return state
            state = self.walrus(st, state)
            if st.orelse and pos >= (st.orelse[0].lineno, 0) and pos > _end(st.body[-1]):
                r = self.sub(st.orelse, self.narrow(state, st.test, False))
            else:
                r = self.sub(st.body, self.narrow(state, st.test, True))
            return r if r is not None else state
        if isinstance(st, (ast.For, ast.AsyncFor)):
            if pos <= _end(st.iter):
                return state
            tg = [(b, ()) for b in self.own(st)]
            s = tg or state
            if st.orelse and pos > _end(st.body[-1]):
                r = self.sub(st.orelse, _union(state, s, self.sub(st.body, s)))
            else:
                r = self.sub(st.body, s)
            return r if r is not None else s
        if isinstance(st, (ast.With, ast.AsyncWith)):
            if st.body and pos < _start(st.body[0]) and pos[0] == st.lineno:
                return state
            s = [(b, ()) for b in self.own(st)] or state
            r = self.sub(st.body, s)
            return r if r is not None else s
        if isinstance(st, ast.Try) or type(st).__name__ == "TryStar":
            if pos <= _end(st.body[-1]):
                r = self.sub(st.body, state)
                return r if r is not None else state
            allb = _union(state, self.owned_in(st.body)) or []
            for h in st.handlers:
                if _start(h) <= pos <= _end(h):
                    s = [(b, ()) for b in self.own(h)] or allb
                    r = self.sub(h.body, s)
                    return r if r is not None else s
            sb = self.sub(st.body, state)
            if st.orelse and pos <= _end(st.orelse[-1]):
                r = self.sub(st.orelse, sb if sb is not None else allb)
                return r if r is not None else allb
            res = self._try_result(st, state) or allb
            r = self.sub(st.finalbody, res)
            return r if r is not None else res
        if type(st).__name__ == "Match":
            for case in st.cases:
                if _start(case.pattern) <= pos <= _end(case.body[-1]):
                    s = [(b, ()) for b in self.own(case)] or state
                    r = self.sub(case.body, s)
                    return r if r is not None else s
            return state
        return state

    def _try_result(self, st, state):
        sb = self.sub(st.body, state)
        allb = _union(state, self.owned_in(st.body)) or []
        outs = [self.sub(st.orelse, sb) if sb is not None else None]
        for h in st.handlers:
            s = [(b, ()) for b in self.own(h)] or allb
            outs.append(self.sub(h.body, s))
        return _union(*outs)

    def apply(self, st, state):
        if isinstance(st, (ast.Return, ast.Raise)):
            if isinstance(st, ast.Return):
                state = self.walrus(st, state)
            self.exits.append(state)
            return None
        if isinstance(st, (ast.Continue, ast.Break)):
            self.exits.append(state)
            return None
        if isinstance(st, ast.If):
            state = self.walrus(st, state)
            s1 = self.sub(st.body, self.narrow(state, st.test, True))
            s2 = self.sub(st.orelse, self.narrow(state, st.test, False))
            return _union(s1, s2)
        if isinstance(st, ast.While):
            state = self.walrus(st, state)
            s1 = self.sub(st.body, self.narrow(state, st.test, True))
            res = _union(state, s1)
            if st.orelse:
                res = self.sub(st.orelse, res)
            return res
        if isinstance(st, (ast.For, ast.AsyncFor)):
            tg = [(b, ()) for b in self.own(st)]
            s1 = self.sub(st.body, tg or state)
            res = _union(state, tg, s1)
            if st.orelse:
                res = self.sub(st.orelse, res)
            return res
        if isinstance(st, (ast.With, ast.AsyncWith)):
            s = [(b, ()) for b in self.own(st)] or state
            return self.sub(st.body, s)
        if isinstance(st, ast.Try) or type(st).__name__ == "TryStar":
            res = self._try_result(st, state)
            if st.finalbody:
                res = self.sub(st.finalbody, res if res is not None else state)
            return res
        if type(st).__name__ == "Match":
            outs = []
            irrefutable = False
            for case in st.cases:
                s = [(b, ()) for b in self.own(case)] or state
                outs.append(self.sub(case.body, s))
                if isinstance(case.pattern, ast.MatchAs) and case.pattern.pattern is None \
                        and case.guard is None:
                    irrefutable = True
            if not irrefutable:
                outs.append(state)
            return _union(*outs)
        own = self.own(st)
        if own:
            if all(b.kind == "other" for b in own) and isinstance(st, ast.AugAssign) and state:
                return state
            return [(own[-1], ())]
        return state


# ---------------------------------------------------------------------------
# Cursor analysis
# ---------------------------------------------------------------------------

def is_ident_char(c):
    return c == "_" or c.isalnum()


def in_comment(text):
    """Is the end of `text` inside a comment (rough string-aware scan)?"""
    quote = None
    i = 0
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if text.startswith(quote, i):
                i += len(quote)
                quote = None
                continue
        else:
            if c == "#":
                return True
            if c in "'\"":
                if text.startswith(c * 3, i):
                    quote = c * 3
                    i += 3
                    continue
                quote = c
        i += 1
    return False


CLOSE_TO_OPEN = {")": "(", "]": "[", "}": "{"}


def extract_expr(text):
    """Extract the trailing primary expression of `text` (text before a dot)."""
    i = len(text)
    while True:
        if i <= 0:
            break
        c = text[i - 1]
        if is_ident_char(c):
            j = i
            while j > 0 and is_ident_char(text[j - 1]):
                j -= 1
            i = j
            if i > 0 and text[i - 1] == ".":
                i -= 1
                continue
            break
        if c in CLOSE_TO_OPEN:
            depth = 0
            j = i - 1
            quote = None
            while j >= 0:
                ch = text[j]
                if quote:
                    if ch == quote and (j == 0 or text[j - 1] != "\\"):
                        quote = None
                elif ch in "'\"":
                    quote = ch
                elif ch in CLOSE_TO_OPEN:
                    depth += 1
                elif ch in "([{":
                    depth -= 1
                    if depth == 0:
                        break
                j -= 1
            if j < 0:
                return None
            i = j
            opener = text[j]
            if opener in "([" and i > 0 and (is_ident_char(text[i - 1]) or text[i - 1] in ")]"):
                continue  # call or subscript; keep going
            if i > 0 and text[i - 1] == ".":
                i -= 1
                continue
            break
        if c in "'\"":
            # string literal
            if text[max(0, i - 3):i] == c * 3:
                k = text.rfind(c * 3, 0, i - 3)
                if k < 0:
                    return None
                j = k
            else:
                j = i - 2
                while j >= 0:
                    if text[j] == c and (j == 0 or text[j - 1] != "\\"):
                        break
                    j -= 1
                if j < 0:
                    return None
            while j > 0 and text[j - 1].lower() in "rbuf" and \
                    (j - 1 == 0 or not is_ident_char(text[j - 2])):
                j -= 1
            i = j
            if i > 0 and text[i - 1] == ".":
                i -= 1
                continue
            break
        break
    expr = text[i:].strip()
    return expr or None


def fuzzy_match(query, name):
    q = query.lower()
    n = name.lower()
    pos = 0
    for ch in q:
        pos = n.find(ch, pos)
        if pos < 0:
            return False
        pos += 1
    return True


def matches(prefix, name, fuzzy):
    if not prefix:
        return True
    ci = setting("case_insensitive")
    if fuzzy:
        if ci:
            return fuzzy_match(prefix, name)
        pos = 0
        for ch in prefix:
            pos = name.find(ch, pos)
            if pos < 0:
                return False
            pos += 1
        return True
    if ci:
        return name.lower().startswith(prefix.lower())
    return name.startswith(prefix)


def find_scope_chain(tree, module_ctx, line, col, lines, engine=None):
    """Return innermost Scope containing the cursor."""
    cur_line_text = lines[line - 1] if line - 1 < len(lines) else ""
    stripped = cur_line_text.lstrip(" \t")
    if stripped.strip():
        cursor_indent = len(cur_line_text) - len(stripped)
        if col < cursor_indent:
            cursor_indent = col
    else:
        cursor_indent = min(col, len(cur_line_text))

    def contains(node):
        if line <= node.lineno:
            return False
        end = getattr(node, "end_lineno", None) or node.lineno
        if line <= end:
            return True
        if cursor_indent <= node.col_offset:
            return False
        for ln in range(end + 1, line):
            t = lines[ln - 1] if ln - 1 < len(lines) else ""
            if not t.strip() or t.strip().startswith("#"):
                continue
            ind = len(t) - len(t.lstrip(" \t"))
            if ind <= node.col_offset:
                return False
        return True

    scope = module_ctx.scope

    def descend(stmts, scope):
        for st in stmts:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if contains(st):
                    ns = engine.mkscope(st, scope, module_ctx) if engine else Scope(st, scope, module_ctx)
                    return descend(st.body, ns)
            else:
                for field in ("body", "orelse", "finalbody"):
                    sub = getattr(st, field, None)
                    if isinstance(sub, list) and sub and isinstance(sub[0], ast.stmt):
                        r = descend(sub, scope)
                        if r is not scope:
                            return r
                for h in getattr(st, "handlers", []) or []:
                    r = descend(h.body, scope)
                    if r is not scope:
                        return r
                for case in getattr(st, "cases", []) or []:
                    r = descend(case.body, scope)
                    if r is not scope:
                        return r
        return scope

    return descend(tree.body, scope)



def sort_key(item):
    name = item["name"]
    if item["type"] == "keyword":
        group = 3
    elif name.startswith("__") and name.endswith("__") and len(name) > 4:
        group = 2
    elif name.startswith("_"):
        group = 1
    else:
        group = 0
    return (group, name.lower(), name)


def read_source(path):
    if not os.path.isfile(path):
        raise SithError("file not found or not a regular file: %s" % path)
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise SithError("cannot read file: %s" % e)
    try:
        source = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SithError("file is not valid UTF-8")
    if source.startswith("﻿"):
        source = source[1:]
    return source.replace("\r\n", "\n").replace("\r", "\n")


def check_position(lines, line, col):
    if line < 1 or line > len(lines):
        raise SithError("line out of range")
    if col < 0 or col > len(lines[line - 1]):
        raise SithError("column out of range")


_FROM_MOD_RE = re.compile(r"^\s*from\s+(\.*)\s*((?:[A-Za-z_]\w*\s*\.\s*)*)[A-Za-z_]?\w*$")
_FROM_KW_RE = re.compile(r"^\s*from\s+\.*\s*[\w.]*\s+\w*$")
_FROM_IMPORT_RE = re.compile(r"^\s*from\s+(\.*)\s*([\w.\s]*?)\s+import\b(.*)$", re.S)
_IMPORT_RE = re.compile(r"^\s*import\s+(.*)$", re.S)


def _import_stmt_text(lines, line, before):
    """Text of the (possibly multi-line) import statement up to the cursor,
    or None if the cursor is not inside one."""
    text = before
    ln = line - 1
    while ln >= 1 and lines[ln - 1].rstrip().endswith("\\"):
        text = lines[ln - 1].rstrip()[:-1] + " " + text
        ln -= 1
    s = text.lstrip()
    if (s.startswith("from") or s.startswith("import")) and ";" not in text:
        return text
    for k in range(line - 1, max(0, line - 30), -1):
        t = "\n".join(lines[k - 1:line - 1]) + "\n" + before
        if re.match(r"^\s*from\s+[\w.\s]+?\s+import\s*\(", t):
            if ")" in t or ";" in t:
                return None
            return t
    return None


def import_completions(engine, ctx, lines, line, before, prefix, fuzzy):
    """Completions in import statements, or None if not in import context."""
    text = _import_stmt_text(lines, line, before)
    if text is None:
        return None

    def mod_item(n):
        return {"name": n, "complete": n[len(prefix):], "type": "module",
                "description": "module " + n}

    def module_list(level, base):
        """Names of modules importable at `base` (dotted, relative `level`)."""
        names = set()
        if level:
            d = ctx.dir
            for _ in range(level - 1):
                d = os.path.dirname(d)
            if not engine.in_root(d):
                return names
            if base:
                m = engine.find_local_module(d, base)
                if m is not None and m.pkg_dir:
                    names |= list_dir_modules(m.pkg_dir)
            else:
                names |= list_dir_modules(d)
            return names
        if not base:
            for sp in engine.search_paths:
                if os.path.isdir(sp):
                    names |= list_dir_modules(sp)
            for n in STDLIB_NAMES:
                if n in names:
                    continue
                try:
                    import importlib.util
                    if n in sys.builtin_module_names or importlib.util.find_spec(n) is not None:
                        names.add(n)
                except Exception:
                    pass
            return names
        m = engine.resolve_module(ctx, base, 0)
        if m is not None:
            names |= engine.submodule_names(m)
        return names

    def modules(level, base):
        out = []
        for n in module_list(level, base):
            if matches(prefix, n, fuzzy):
                out.append(mod_item(n))
        return out

    flat = " ".join(text.split("\n"))
    m = _FROM_MOD_RE.match(flat)
    if m:
        level = len(m.group(1))
        base = re.sub(r"\s+", "", m.group(2)).rstrip(".")
        return modules(level, base)
    m = _FROM_IMPORT_RE.match(text)
    if m:
        level = len(m.group(1))
        dotted = re.sub(r"\s+", "", m.group(2))
        if not m.group(3):
            return None
        rest = m.group(3).replace("(", " ").replace(")", " ")
        last = rest.split(",")[-1].strip()
        if last and " " in last.replace("\t", " ") or rest and not rest[0].isspace():
            return []
        mod = engine.resolve_module(ctx, dotted, level)
        if mod is None:
            return []
        private = prefix.startswith("_")
        items = engine.module_names(mod, private=private, submodules=True)
        out = []
        seen = set()
        for n, ref in items:
            if n in seen or n in KEYWORD_SET or not matches(prefix, n, fuzzy):
                continue
            seen.add(n)
            try:
                typ, desc = engine.describe_member(n, ref)
            except Exception:
                typ, desc = "statement", "statement"
            out.append({"name": n, "complete": n[len(prefix):], "type": typ,
                        "description": desc})
        return out
    if _FROM_KW_RE.match(flat):
        return [{"name": "import", "complete": "import"[len(prefix):], "type": "keyword",
                 "description": "import"}] if matches(prefix, "import", fuzzy) else []
    m = _IMPORT_RE.match(text)
    if m:
        last = m.group(1).split(",")[-1].strip()
        if " " in last or "\t" in last:
            return []
        if not re.match(r"^[\w.\s]*$", last):
            return []
        parts = last.split(".")
        base = ".".join(p.strip() for p in parts[:-1])
        return modules(0, base)
    return None


BRACKET_TYPES = ("function", "class", "method", "builtin_function_or_method", "type")


def complete(path, line, col, fuzzy, root=None):
    res = _complete(path, line, col, fuzzy, root)
    if setting("add_bracket"):
        for r in res:
            if r.get("type") in BRACKET_TYPES:
                r["complete"] = r["complete"] + "("
    return res


def _complete(path, line, col, fuzzy, root=None):
    source = read_source(path)
    lines = source.split("\n")
    check_position(lines, line, col)
    cur = lines[line - 1]

    before = cur[:col]
    results = []
    if in_comment(before):
        return results

    j = len(before)
    while j > 0 and is_ident_char(before[j - 1]):
        j -= 1
    prefix = before[j:]
    if prefix and prefix[0].isdigit():
        return results

    tree = tolerant_parse(source)
    module_ctx = ModuleContext(path, tree, is_main=True, source=source)
    engine = Engine(path, line, root)
    engine.register_module(module_ctx)
    scope = find_scope_chain(tree, module_ctx, line, col, lines, engine)

    imp = import_completions(engine, module_ctx, lines, line, before, prefix, fuzzy)
    if imp is not None:
        imp.sort(key=sort_key)
        return imp

    k = j
    while k > 0 and before[k - 1] in " \t":
        k -= 1
    is_attr = k > 0 and before[k - 1] == "." and not before[:k].endswith("..")

    if is_attr:
        expr_text = extract_expr(before[: k - 1].rstrip())
        if not expr_text:
            return results
        try:
            expr = ast.parse(expr_text, mode="eval").body
        except SyntaxError:
            return results
        if isinstance(expr, ast.Constant) and isinstance(expr.value, (int, float, complex)) \
                and not isinstance(expr.value, bool):
            return results
        vals = engine.infer_expr(expr, scope, (line, col))
        if not vals:
            return results
        members = {}
        for val in vals:
            for name, ref in engine.attr_members(val, prefix.startswith("_")).items():
                members.setdefault(name, ref)
        for name, ref in members.items():
            if not matches(prefix, name, fuzzy):
                continue
            try:
                typ, desc = engine.describe_member(name, ref)
            except Exception:
                typ, desc = "statement", "statement"
            results.append({"name": name, "complete": name[len(prefix):],
                            "type": typ, "description": desc})
    else:
        seen = {}
        s = scope
        first = True
        while s is not None:
            if first or not s.is_class:
                local = {}
                for b in engine.scope_bindings(s):
                    local[b.name] = b
                for n, b in local.items():
                    if n not in seen:
                        seen[n] = ("binding", b)
            first = False
            s = s.parent
        for n in dir(builtins):
            if n in KEYWORD_SET or n in seen:
                continue
            seen[n] = ("real", getattr(builtins, n))
        for n, nv in ns_names().items():
            if n in KEYWORD_SET or n in seen:
                continue
            seen[n] = ("value", nv)
        for n, ref in seen.items():
            if n in KEYWORD_SET:
                continue
            if not matches(prefix, n, fuzzy):
                continue
            try:
                if ref[0] == "binding":
                    typ, desc = engine.describe_binding(ref[1])
                elif ref[0] == "value":
                    typ, desc = engine.describe_value(n, ref[1])
                else:
                    typ, desc = engine.describe_real(n, ref[1])
            except Exception:
                typ, desc = "statement", "statement"
            results.append({"name": n, "complete": n[len(prefix):],
                            "type": typ, "description": desc})
        for kw in KEYWORDS:
            if matches(prefix, kw, fuzzy):
                results.append({"name": kw, "complete": kw[len(prefix):],
                                "type": "keyword", "description": kw})
    results.sort(key=sort_key)
    return results


# ---------------------------------------------------------------------------
# infer / goto
# ---------------------------------------------------------------------------

def def_name_col(ctx, node):
    """Column of the name identifier of a def/class node."""
    line = ctx.lines[node.lineno - 1] if node.lineno - 1 < len(ctx.lines) else ""
    kw = "class" if isinstance(node, ast.ClassDef) else "def"
    m = re.compile(r"\b%s\s+(%s)\b" % (kw, re.escape(node.name))).search(line, node.col_offset)
    if m:
        return m.start(1)
    i = line.find(node.name, node.col_offset)
    return i if i >= 0 else node.col_offset


def _find_after(ctx, lineno, col, name, pattern=r"\bas\s+(%s)\b"):
    for ln in range(lineno, min(lineno + 20, len(ctx.lines) + 1)):
        text = ctx.lines[ln - 1]
        m = re.compile(pattern % re.escape(name)).search(text, col if ln == lineno else 0)
        if m:
            return ln, m.start(1)
    return None


def alias_name_pos(ctx, alias):
    """(line, col) of the bound identifier of an import alias."""
    if alias.asname:
        r = _find_after(ctx, alias.lineno, alias.col_offset, alias.asname)
        if r:
            return r
    return alias.lineno, alias.col_offset


def binding_pos(b):
    ctx = b.scope.module
    t = b.target
    if b.kind in ("def", "class"):
        return b.node.lineno, def_name_col(ctx, b.node)
    if isinstance(t, ast.alias):
        return alias_name_pos(ctx, t)
    if isinstance(t, ast.ExceptHandler):
        r = _find_after(ctx, t.lineno, t.col_offset, b.name)
        return r if r else (t.lineno, t.col_offset)
    if isinstance(t, ast.Attribute):
        return t.end_lineno, t.end_col_offset - len(t.attr)
    if t is not None and hasattr(t, "lineno"):
        return t.lineno, t.col_offset
    n = b.node
    return getattr(n, "lineno", b.lineno), getattr(n, "col_offset", 0)


def collapse(text):
    text = re.sub(r"#[^\n]*", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def stmt_text(ctx, node):
    try:
        seg = ast.get_source_segment(ctx.source, node)
    except Exception:
        seg = None
    if seg is None:
        line = ctx.lines[node.lineno - 1] if node.lineno - 1 < len(ctx.lines) else ""
        return collapse(line)
    return collapse(seg)


def header_text(ctx, node):
    line = ctx.lines[node.lineno - 1] if node.lineno - 1 < len(ctx.lines) else ""
    return collapse(line).rstrip(":").strip()


class Renderer:
    def __init__(self, engine, root):
        self.e = engine
        self.root = root

    def rel(self, ctx):
        p = os.path.abspath(ctx.path)
        try:
            r = os.path.relpath(p, self.root)
        except ValueError:
            r = p
        return r.replace(os.sep, "/")

    def modname(self, ctx):
        rel = self.rel(ctx).replace(os.sep, "/")
        p = os.path.abspath(ctx.path) if ctx.path else ""
        best = None
        for sp in getattr(self.e, "explicit_paths", ()):
            try:
                if os.path.commonpath([p, sp]) == sp and p != sp and \
                        (best is None or len(sp) > len(best)):
                    best = sp
            except ValueError:
                pass
        if best is not None:
            rel = os.path.relpath(p, best).replace(os.sep, "/")
        if rel.endswith(".py"):
            rel = rel[:-3]
        elif rel.endswith(".pyi"):
            rel = rel[:-4]
            if rel.startswith("stubs/"):
                rel = rel[len("stubs/"):]
        if rel.endswith("/__init__"):
            rel = rel[: -len("/__init__")]
        rel = rel.lstrip("./") if rel.startswith("../") else rel
        return rel.replace("/", ".")

    def qual(self, scope):
        parts = []
        s = scope
        while s is not None and s.parent is not None:
            if isinstance(s.node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                parts.append(s.node.name)
            s = s.parent
        parts.append(self.modname(scope.module))
        return ".".join(reversed(parts))

    def make(self, name, typ, full, ctx, line, col, desc, doc):
        return {"name": name, "type": typ, "full_name": full,
                "module_path": self.rel(ctx) if ctx is not None else "",
                "line": line, "column": col, "description": desc,
                "docstring": doc or ""}

    def func_desc(self, node):
        try:
            params = ast.unparse(node.args)
        except Exception:
            params = ""
        return "def %s(%s)" % (node.name, params)

    def doc(self, node):
        try:
            return ast.get_docstring(node) or ""
        except Exception:
            return ""

    # --- values (infer) ---
    def value(self, v):
        if isinstance(v, LocalClass):
            ctx = v.scope.module
            return self.make(v.node.name, "class", self.qual(v.scope) + "." + v.node.name, ctx,
                             v.node.lineno, def_name_col(ctx, v.node),
                             "class " + v.node.name, self.doc(v.node))
        if isinstance(v, LocalInstance):
            c = v.cls
            ctx = c.scope.module
            return self.make(c.node.name, "instance", self.qual(c.scope) + "." + c.node.name,
                             ctx, c.node.lineno, def_name_col(ctx, c.node),
                             "instance of " + c.node.name, self.doc(c.node))
        if isinstance(v, LocalFunc):
            if isinstance(v.node, ast.Lambda):
                return None
            ctx = v.scope.module
            return self.make(v.node.name, "function", self.qual(v.scope) + "." + v.node.name,
                             ctx, v.node.lineno, def_name_col(ctx, v.node),
                             self.func_desc(v.node), self.doc(v.node))
        if isinstance(v, LocalModule):
            ctx = v.ctx
            full = self.modname(ctx)
            name = full.split(".")[-1]
            return self.make(name, "module", full, ctx, 1, 0, "module " + name,
                             self.doc(ctx.tree))
        if isinstance(v, RealModule):
            full = v.obj.__name__
            name = full.split(".")[-1]
            return self.make(name, "module", full, None, 0, 0, "module " + name, "")
        if isinstance(v, RealClass):
            o = v.obj
            return self.make(o.__name__, "class", self.real_full(o), None, 0, 0,
                             "class " + o.__name__, "")
        if isinstance(v, RealInstance):
            o = v.cls
            return self.make(o.__name__, "instance", self.real_full(o), None, 0, 0,
                             "instance of " + o.__name__, "")
        if isinstance(v, NsValue):
            e = v.entry
            orig = e.get("name") if isinstance(e.get("name"), str) and e.get("name") else v.key
            mod = e.get("module") if isinstance(e.get("module"), str) else ""
            if v.typ == "module":
                full = mod or orig
            else:
                full = "%s.%s" % (mod, orig) if mod else orig
            doc = e.get("value") if isinstance(e.get("value"), str) else ""
            return self.make(v.key, v.typ, full, None, 0, 0, "%s (runtime)" % v.typ, doc)
        if isinstance(v, RealObj):
            o = v.obj
            name = getattr(o, "__name__", None) or type(o).__name__
            try:
                sig = str(inspect.signature(o))
                desc = "def %s%s" % (name, sig.split(" ->")[0])
            except Exception:
                desc = "def %s(...)" % name
            return self.make(name, "function", self.real_full(o, name), None, 0, 0, desc, "")
        return None

    def real_full(self, o, name=None):
        mod = getattr(o, "__module__", None) or "builtins"
        qn = getattr(o, "__qualname__", None) or name or getattr(o, "__name__", "")
        return "%s.%s" % (mod, qn)

    # --- bindings (goto) ---
    def binding(self, b, attr_cls_scope=None):
        k = b.kind
        if k == "def":
            return self.value(LocalFunc(b.node, b.scope))
        if k == "class":
            return self.value(LocalClass(b.node, b.scope))
        ctx = b.scope.module
        line, col = binding_pos(b)
        if attr_cls_scope is not None:
            full = attr_cls_scope + "." + b.name
        else:
            full = self.qual(b.scope) + "." + b.name
        if k in ("import", "importfrom", "starref"):
            typ = "module"
            if k != "import":
                vals = self.e.infer_binding(b)
                if vals:
                    d = self.value(vals[0])
                    if d is not None:
                        typ = d["type"]
            return self.make(b.name, typ, full, ctx, line, col,
                             stmt_text(ctx, b.node), "")
        if k == "param":
            a = b.node
            s = a.arg
            if a.annotation is not None:
                s += ": " + ast.unparse(a.annotation)
            fn = b.scope.node
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                d = self.e.param_default(fn, a)
                if d is not None:
                    s += "=" + ast.unparse(d)
            if b.extra == "vararg":
                s = "*" + s
            elif b.extra == "kwarg":
                s = "**" + s
            return self.make(b.name, "param", full, ctx, line, col, "param " + s, "")
        owner = b.owner if b.owner is not None else b.node
        if isinstance(owner, (ast.For, ast.AsyncFor, ast.With, ast.AsyncWith,
                              ast.ExceptHandler, ast.If, ast.While)) or \
                type(owner).__name__ == "match_case":
            if isinstance(b.node, getattr(ast, "NamedExpr", ())):
                desc = stmt_text(ctx, b.node)
            elif type(owner).__name__ == "match_case":
                desc = collapse("case " + ast.unparse(owner.pattern))
            else:
                desc = header_text(ctx, owner)
        else:
            desc = stmt_text(ctx, owner)
        return self.make(b.name, "statement", full, ctx, line, col, desc, "")


def finalize(defs):
    out = []
    seen = set()
    for d in defs:
        if d is None:
            continue
        k = json.dumps(d, sort_keys=True)
        if k in seen:
            continue
        seen.add(k)
        out.append(d)
    out.sort(key=lambda d: (d["module_path"], d["line"], d["column"]))
    return out


def _set_parents(tree):
    for n in ast.walk(tree):
        for c in ast.iter_child_nodes(n):
            c._sith_parent = n


def node_at(ctx, tree, line, col):
    """Find the name-ish node under the cursor.
    Returns (kind, node, extra) or None."""
    strict = []
    loose = []

    def consider(span_line, start, end, item):
        if span_line != line:
            return
        if start <= col < end:
            strict.append((end - start, item))
        elif col == end:
            loose.append((end - start, item))

    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            consider(n.lineno, n.col_offset, n.end_col_offset, ("name", n, None))
        elif isinstance(n, ast.Attribute):
            if n.end_lineno is not None:
                consider(n.end_lineno, n.end_col_offset - len(n.attr), n.end_col_offset,
                         ("attr", n, None))
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            c = def_name_col(ctx, n)
            consider(n.lineno, c, c + len(n.name), ("def", n, None))
        elif isinstance(n, ast.arg):
            consider(n.lineno, n.col_offset, n.col_offset + len(n.arg), ("arg", n, None))
        elif isinstance(n, ast.alias):
            if getattr(n, "lineno", None) is None:
                continue
            consider(n.lineno, n.col_offset, n.col_offset + len(n.name), ("alias", n, None))
            if n.asname:
                p = alias_name_pos(ctx, n)
                consider(p[0], p[1], p[1] + len(n.asname), ("alias", n, None))
        elif isinstance(n, ast.Constant):
            if n.end_lineno is None:
                continue
            if n.lineno <= line <= n.end_lineno:
                start = n.col_offset if line == n.lineno else 0
                end = n.end_col_offset if line == n.end_lineno else 10 ** 6
                consider(line, start, end, ("const", n, None))
        elif isinstance(n, ast.ImportFrom):
            text = ctx.lines[n.lineno - 1] if n.lineno - 1 < len(ctx.lines) else ""
            m = re.compile(r"\bfrom\s+(\.*)\s*([\w.]*)").match(text, n.col_offset)
            if m:
                dots = m.group(1)
                start = m.start(1) if dots else m.start(2)
                consider(n.lineno, start, m.end(2), ("frommod", n,
                                                     (m.start(2), m.group(2), len(dots))))
        elif isinstance(n, ast.ExceptHandler) and n.name:
            p = _find_after(ctx, n.lineno, n.col_offset, n.name)
            if p:
                consider(p[0], p[1], p[1] + len(n.name), ("except", n, None))
    pool = strict or loose
    if not pool:
        return None
    pool.sort(key=lambda t: t[0])
    return pool[0][1]


def _enclosing_func(node):
    p = getattr(node, "_sith_parent", None)
    while p is not None and not isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        p = getattr(p, "_sith_parent", None)
    return p


def _find_binding(engine, scope, pred):
    for b in engine.scope_bindings(scope):
        if pred(b):
            return b
    return None


def analyze(path, line, col, mode, root=None, follow=False):
    source = read_source(path)
    lines = source.split("\n")
    check_position(lines, line, col)
    if in_comment(lines[line - 1][:col]) and in_comment(lines[line - 1][:col + 1]):
        raise SithError("cursor is not on a name")
    tree = tolerant_parse(source)
    _set_parents(tree)
    ctx = ModuleContext(path, tree, is_main=True, source=source)
    root = root or os.path.dirname(os.path.abspath(path))
    engine = Engine(path, 10 ** 9, root)
    engine.register_module(ctx)
    found = node_at(ctx, tree, line, col)
    if found is None:
        raise SithError("cursor is not on a name")
    kind, node, extra = found
    R = Renderer(engine, os.path.abspath(root))
    scope = find_scope_chain(tree, ctx, line, col, lines, engine)
    defs = []

    def from_values(vals):
        return [R.value(v) for v in vals]

    def render_terminal(t):
        if isinstance(t, Binding):
            if t.scope.is_function and t.scope.parent is not None and \
                    isinstance(t.target, ast.Attribute):
                return R.binding(t, R.qual(t.scope.parent))
            return R.binding(t)
        return R.value(t)

    def goto_bindings(bs):
        out = []
        for b in bs:
            if not follow or b.kind not in Engine.IMPORT_KINDS:
                out.append(R.binding(b))
                continue
            terms, _unres = engine.follow_binding(b)
            if terms:
                out.extend(render_terminal(t) for t in terms)
            else:
                out.append(R.binding(b))
        return out

    def goto_attr(base_vals, attr):
        out = []
        for bv in base_vals:
            if isinstance(bv, LocalModule):
                bs = engine.module_attr_bindings(bv, attr)
                if bs:
                    out.extend(goto_bindings(bs))
                else:
                    out.extend(from_values(engine.module_attr_values(bv, attr)))
            elif isinstance(bv, (LocalClass, LocalInstance)):
                bs = engine.member_bindings(bv, attr) or engine.stub_member_bindings(bv, attr)
                if bs:
                    for b in bs:
                        if b.scope.is_function and b.scope.parent is not None:
                            out.append(R.binding(b, R.qual(b.scope.parent)))
                        else:
                            out.append(R.binding(b))
                else:
                    out.extend(from_values(engine.get_attr_values(bv, attr)))
            else:
                out.extend(from_values(engine.get_attr_values(bv, attr)))
        return out

    if kind == "const":
        if mode == "goto":
            return []
        defs = from_values(engine.infer_expr(node, scope, None))
    elif kind == "def":
        v = LocalFunc(node, scope) if not isinstance(node, ast.ClassDef) else LocalClass(node, scope)
        defs = [R.value(v)]
    elif kind == "arg":
        fn = _enclosing_func(node)
        if fn is None:
            raise SithError("cursor is not on a name")
        fscope = engine.mkscope(fn, scope, ctx)
        b = _find_binding(engine, fscope, lambda b: b.target is node)
        if b is None:
            defs = []
        elif mode == "goto":
            defs = [R.binding(b)]
        else:
            defs = from_values(engine.infer_binding(b))
    elif kind == "frommod":
        start, dotted, level = extra
        upto = dotted
        if dotted and col >= start:
            end = dotted.find(".", col - start)
            if end >= 0:
                upto = dotted[:end]
        mod = engine.resolve_module(ctx, upto, level)
        defs = from_values([mod]) if mod is not None else []
    elif kind in ("alias", "except"):
        b = _find_binding(engine, scope, lambda b: b.target is node)
        parent = getattr(node, "_sith_parent", None)
        on_modname = isinstance(parent, ast.Import) and kind == "alias" and \
            line == node.lineno and node.col_offset <= col <= node.col_offset + len(node.name)
        if on_modname:
            off = col - node.col_offset
            end = node.name.find(".", off)
            upto = node.name if end < 0 else node.name[:end]
            if not node.asname and "." not in node.name[:off]:
                upto = node.name.split(".")[0]
            mod = engine.resolve_module(ctx, upto)
            if mode == "goto":
                if follow and isinstance(mod, LocalModule):
                    defs = from_values([mod])
                elif b is not None:
                    defs = [R.binding(b)]
            else:
                defs = from_values([mod]) if mod is not None else []
        elif b is None:
            defs = []
        elif mode == "goto":
            defs = goto_bindings([b])
        else:
            defs = from_values(engine.infer_binding(b))
    elif kind == "name":
        if isinstance(node.ctx, ast.Store):
            b = _find_binding(engine, scope, lambda b: b.target is node)
            if b is not None:
                if mode == "goto":
                    defs = [R.binding(b)]
                else:
                    defs = from_values(engine.infer_binding(b))
                return finalize(defs)
        pos = (node.lineno, node.col_offset)
        if mode == "goto":
            bs, builtin = engine.name_bindings(scope, node.id, pos)
            if bs:
                defs = goto_bindings(bs)
            elif builtin is not None:
                defs = from_values([wrap_real(builtin)])
            else:
                nv = ns_lookup(node.id)
                if nv is not None:
                    defs = from_values([nv])
        else:
            defs = from_values(engine.infer_name(scope, node.id, pos))
    elif kind == "attr":
        pos = (node.lineno, node.col_offset)
        base_vals = engine.infer_expr(node.value, scope, pos)
        if isinstance(node.ctx, ast.Store):
            for bv in base_vals:
                if isinstance(bv, LocalInstance):
                    for b in engine.member_bindings(bv, node.attr):
                        if b.target is node:
                            if mode == "goto":
                                defs = [R.binding(b, R.qual(b.scope.parent))]
                            else:
                                defs = from_values(engine.infer_member_binding(b, bv))
                            return finalize(defs)
        if mode == "goto":
            defs = goto_attr(base_vals, node.attr)
        else:
            vals = []
            for bv in base_vals:
                vals.extend(engine.get_attr_values(bv, node.attr))
            defs = from_values(dedup(vals))
    return finalize(defs)


# ---------------------------------------------------------------------------
# signatures
# ---------------------------------------------------------------------------

def find_call_context(lines, line, col):
    """Locate the innermost call whose argument list contains the cursor.
    Returns (text, open_index, comma_indices) or None."""
    text = "\n".join(lines[:line - 1] + [lines[line - 1][:col]])
    n = len(text)
    stack = []
    i = 0
    while i < n:
        c = text[i]
        if c == "#":
            j = text.find("\n", i)
            if j < 0:
                return None
            i = j
            continue
        if c in "'\"":
            q = c * 3 if text.startswith(c * 3, i) else c
            j = i + len(q)
            closed = False
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text.startswith(q, j):
                    closed = True
                    break
                if len(q) == 1 and text[j] == "\n":
                    break
                j += 1
            if not closed:
                if j >= n:
                    return None
                i = j + 1
                continue
            i = j + len(q)
            continue
        if c in "([{":
            stack.append([c, i, []])
        elif c in ")]}":
            if stack:
                stack.pop()
        elif c == "," and stack:
            stack[-1][2].append(i)
        i += 1
    for opener, idx, commas in reversed(stack):
        if opener != "(":
            continue
        before = text[:idx].rstrip()
        if not before:
            continue
        if re.search(r"(^|[^\w.])(def|class)\s+[A-Za-z_]\w*$", before):
            return None
        last = before[-1]
        if is_ident_char(last):
            m = re.search(r"([A-Za-z_]\w*)$", before)
            if m and m.group(1) in KEYWORD_SET:
                continue
            if m is None:  # numeric literal
                continue
            return text, idx, commas
        if last in ")]":
            return text, idx, commas
        if last in "'\"":
            continue
    return None


_KWARG_RE = re.compile(r"^\s*([A-Za-z_]\w*)\s*=(?!=)")


def classify_arg(seg):
    s = seg.strip()
    if s.startswith("**"):
        return ("dstar", None)
    if s.startswith("*"):
        return ("star", None)
    m = _KWARG_RE.match(seg)
    if m:
        return ("kw", m.group(1))
    if not s:
        return ("empty", None)
    return ("pos", None)


def render_ast_params(fn):
    """[(name, kind, rendered)] for a FunctionDef."""
    a = fn.args
    posonly = list(getattr(a, "posonlyargs", []))
    allpos = posonly + list(a.args)
    defaults = [None] * (len(allpos) - len(a.defaults)) + list(a.defaults)

    def rend(arg, default, prefix=""):
        s = prefix + arg.arg
        if arg.annotation is not None:
            s += ": " + ast.unparse(arg.annotation)
        if default is not None:
            s += "=" + ast.unparse(default)
        return s
    out = []
    for i, arg in enumerate(allpos):
        out.append((arg.arg, "pos" if i < len(posonly) else "pk", rend(arg, defaults[i])))
    if a.vararg:
        out.append((a.vararg.arg, "var", rend(a.vararg, None, "*")))
    for arg, d in zip(a.kwonlyargs, a.kw_defaults):
        out.append((arg.arg, "kwonly", rend(arg, d)))
    if a.kwarg:
        out.append((a.kwarg.arg, "varkw", rend(a.kwarg, None, "**")))
    return out


_INSPECT_KINDS = {
    inspect.Parameter.POSITIONAL_ONLY: "pos",
    inspect.Parameter.POSITIONAL_OR_KEYWORD: "pk",
    inspect.Parameter.VAR_POSITIONAL: "var",
    inspect.Parameter.KEYWORD_ONLY: "kwonly",
    inspect.Parameter.VAR_KEYWORD: "varkw",
}


def _fmt_ann(a):
    try:
        return inspect.formatannotation(a)
    except Exception:
        return str(a)


def render_inspect_params(sig):
    out = []
    for p in sig.parameters.values():
        kind = _INSPECT_KINDS.get(p.kind, "pk")
        s = p.name
        if kind == "var":
            s = "*" + s
        elif kind == "varkw":
            s = "**" + s
        if p.annotation is not inspect.Parameter.empty:
            s += ": " + _fmt_ann(p.annotation)
        if p.default is not inspect.Parameter.empty:
            s += "=" + repr(p.default)
        out.append((p.name, kind, s))
    return out


def param_index(params, args):
    """Python-style binding of the argument under the cursor (last of args)."""
    if not args:
        return None
    prior, cur = args[:-1], args[-1]
    npos = 0
    seen_kw = False
    for kind, _ in prior:
        if kind == "pos":
            if seen_kw:
                return None
            npos += 1
        elif kind == "star":
            return None
        elif kind in ("kw", "dstar"):
            seen_kw = True
    names = {}
    var_i = varkw_i = None
    positional = []
    for i, (name, kind, _) in enumerate(params):
        if kind in ("pk", "kwonly"):
            names.setdefault(name, i)
        if kind in ("pos", "pk"):
            positional.append(i)
        elif kind == "var":
            var_i = i
        elif kind == "varkw":
            varkw_i = i
    ck, cname = cur
    if ck == "kw":
        if cname in names:
            return names[cname]
        return varkw_i
    if ck == "dstar":
        return varkw_i
    if ck == "star":
        if npos < len(positional):
            return positional[npos]
        return var_i
    if seen_kw:
        return None
    if npos < len(positional):
        return positional[npos]
    return var_i


def _dataclass_params(engine, c):
    sc = engine.class_scope(c)
    out = []
    for st in c.node.body:
        if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
            ann = ast.unparse(st.annotation)
            if ann.startswith("ClassVar") or ann.startswith("typing.ClassVar"):
                continue
            s = st.target.id + ": " + ann
            if st.value is not None:
                s += "=" + ast.unparse(st.value)
            out.append((st.target.id, "pk", s))
    return out


def signatures(path, line, col, root=None):
    source = read_source(path)
    lines = source.split("\n")
    check_position(lines, line, col)
    found = find_call_context(lines, line, col)
    if found is None:
        return []
    text, idx, commas = found
    bounds = [idx + 1] + [c + 1 for c in commas]
    ends = list(commas) + [len(text)]
    args = [classify_arg(text[s:e]) for s, e in zip(bounds, ends)]
    oline = text.count("\n", 0, idx) + 1
    ocol = idx - (text.rfind("\n", 0, idx) + 1)
    expr_text = extract_expr(text[:idx].rstrip())
    if not expr_text:
        return []
    try:
        expr = ast.parse(expr_text.replace("\n", " "), mode="eval").body
    except SyntaxError:
        return []
    tree = tolerant_parse(source)
    ctx = ModuleContext(path, tree, is_main=True, source=source)
    root = os.path.abspath(root or os.path.dirname(os.path.abspath(path)))
    engine = Engine(path, 10 ** 9, root)
    engine.register_module(ctx)
    R = Renderer(engine, root)
    scope = find_scope_chain(tree, ctx, line, col, lines, engine)
    vals = engine.infer_expr(expr, scope, (oline, ocol))

    sigs = []

    def add(name, params, ret, doc, mpath, mline):
        desc = "def %s(%s)" % (name, ", ".join(p[2] for p in params))
        if ret:
            desc += " -> " + ret
        sigs.append(((mpath, mline), {
            "name": name, "params": [p[2] for p in params],
            "index": param_index(params, args), "description": desc,
            "docstring": doc or ""}))

    def add_real(name, obj, skip_first=False):
        try:
            sig = inspect.signature(obj)
        except (TypeError, ValueError):
            add(name, [], None, inspect.getdoc(obj) or "", "", 0)
            return
        params = render_inspect_params(sig)
        if skip_first and params:
            params = params[1:]
        ret = None
        if sig.return_annotation is not inspect.Signature.empty:
            ret = _fmt_ann(sig.return_annotation)
        try:
            doc = inspect.getdoc(obj) or ""
        except Exception:
            doc = ""
        add(name, params, ret, doc, "", 0)

    def func_nodes(v):
        """[(node, ctx)] signature sources for a LocalFunc."""
        node = v.node
        sfs = engine.stub_funcs(node, v.scope)
        if sfs:
            ov = [b for b in sfs if "overload" in _deco_names(b.node)]
            return [(b.node, b.scope.module) for b in (ov or sfs[-1:])]
        if v.scope is not None:
            ov = [b for b in v.scope.bindings() if b.kind == "def" and
                  b.name == node.name and "overload" in _deco_names(b.node)]
            if ov:
                return [(b.node, b.scope.module) for b in ov]
        return [(node, v.scope.module if v.scope is not None else None)]

    def add_func(name, v, skip_first, doc_node=None, cls_doc=None):
        rt_doc = R.doc(v.node)
        for node, mctx in func_nodes(v):
            params = render_ast_params(node)
            if skip_first and params and params[0][1] in ("pos", "pk"):
                params = params[1:]
            ret = None
            if node.returns is not None and cls_doc is None:
                ret = ast.unparse(node.returns)
            doc = cls_doc if cls_doc is not None else (R.doc(node) or rt_doc)
            add(name, params, ret, doc, R.rel(mctx) if mctx is not None else "",
                node.lineno)

    for v in vals:
        if isinstance(v, LocalFunc):
            if isinstance(v.node, ast.Lambda):
                continue
            decos = _deco_names(v.node)
            in_cls = v.scope is not None and v.scope.is_class
            skip = in_cls and "staticmethod" not in decos and \
                (v.bound is not None or "classmethod" in decos)
            add_func(v.node.name, v, skip)
        elif isinstance(v, LocalClass):
            cname = v.node.name
            cdoc = R.doc(v.node)
            done = False
            for c in engine.class_mro(v):
                if isinstance(c, LocalClass):
                    init = engine.lookup_class_binding(c, "__init__")
                    sinit = None
                    ssc = engine.stub_class_scope(c)
                    if ssc is not None:
                        for b in ssc.bindings():
                            if b.name == "__init__" and b.kind == "def":
                                sinit = b
                    if init is not None and init.kind == "def":
                        add_func(cname, LocalFunc(init.node, init.scope), True,
                                 cls_doc=cdoc or R.doc(init.node))
                        done = True
                        break
                    if sinit is not None:
                        add_func(cname, LocalFunc(sinit.node, sinit.scope), True,
                                 cls_doc=cdoc)
                        done = True
                        break
                    if "dataclass" in _deco_names(c.node):
                        add(cname, _dataclass_params(engine, c), None, cdoc,
                            R.rel(v.scope.module), v.node.lineno)
                        done = True
                        break
                elif isinstance(c, RealClass):
                    if c.obj is object:
                        break
                    try:
                        sig = inspect.signature(c.obj)
                        params = render_inspect_params(sig)
                    except (TypeError, ValueError):
                        params = []
                    add(cname, params, None, cdoc, R.rel(v.scope.module), v.node.lineno)
                    done = True
                    break
            if not done:
                add(cname, [], None, cdoc, R.rel(v.scope.module), v.node.lineno)
        elif isinstance(v, LocalInstance):
            for c in engine.get_attr_values(v, "__call__"):
                if isinstance(c, LocalFunc):
                    add_func(c.node.name, c, c.bound is not None)
        elif isinstance(v, RealClass):
            add_real(v.obj.__name__, v.obj)
        elif isinstance(v, RealObj):
            name = getattr(v.obj, "__name__", None) or type(v.obj).__name__
            add_real(name, v.obj)
    sigs.sort(key=lambda t: t[0])
    out = []
    seen = set()
    for _, s in sigs:
        k = json.dumps(s, sort_keys=True)
        if k not in seen:
            seen.add(k)
            out.append(s)
    return out


# ---------------------------------------------------------------------------
# project helpers
# ---------------------------------------------------------------------------

SKIP_DIRS = {"__pycache__", "node_modules", "site-packages", "venv", "env"}


def project_files(root):
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in SKIP_DIRS)
        for f in sorted(files):
            if f.endswith(".py"):
                out.append(os.path.join(d, f))
    return out


def scope_of_node(engine, ctx, node):
    """Scope in which `node` (with _sith_parent links) is evaluated."""
    chain = []
    prev = node
    p = getattr(node, "_sith_parent", None)
    while p is not None:
        if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if prev in p.body or (isinstance(prev, ast.arguments) and
                                  not isinstance(p, ast.ClassDef)):
                chain.append(p)
        elif isinstance(p, ast.Lambda):
            if prev is p.body or isinstance(prev, ast.arguments):
                chain.append(p)
        prev = p
        p = getattr(p, "_sith_parent", None)
    scope = ctx.scope
    for n in reversed(chain):
        scope = engine.mkscope(n, scope, ctx)
    return scope


def _abspath(ctx):
    return os.path.abspath(ctx.path) if ctx.path else ""


def scope_id(s):
    if s.parent is None:
        return (0, 0)
    return (s.node.lineno, s.node.col_offset)


def sym_of_binding(b):
    s = b.scope
    if s.is_function and isinstance(b.target, ast.Attribute) and s.parent is not None \
            and s.parent.is_class:
        s = s.parent
    return ("b", _abspath(s.module), scope_id(s), b.name)


def sym_of_value(engine, v):
    if isinstance(v, LocalModule):
        return ("m", _abspath(v.ctx))
    if isinstance(v, (LocalFunc, LocalClass)) and v.scope is not None \
            and not isinstance(v.node, ast.Lambda):
        return ("b", _abspath(v.scope.module), scope_id(v.scope), v.node.name)
    if isinstance(v, RealModule):
        return ("r", v.obj.__name__)
    if isinstance(v, (RealClass, RealObj)):
        o = v.obj
        return ("r", "%s.%s" % (getattr(o, "__module__", None),
                                getattr(o, "__qualname__", None) or getattr(o, "__name__", "")))
    return None


def terminal_syms(engine, bindings):
    out = set()
    for b in bindings:
        if b.kind in Engine.IMPORT_KINDS:
            try:
                terms, _ = engine.follow_binding(b)
            except Exception:
                terms = []
            if terms:
                for t in terms:
                    s = sym_of_binding(t) if isinstance(t, Binding) else sym_of_value(engine, t)
                    if s is not None:
                        out.add(s)
                continue
            if b.kind in ("starref", "star"):
                continue
        out.add(sym_of_binding(b))
    return out


def _declared_global(fn, name):
    for n in ast.walk(fn):
        if isinstance(n, ast.Global) and name in n.names:
            return True
    return False


def occurrence_syms(engine, ctx, item):
    """Symbol identities for an occurrence (kind, node, extra)."""
    kind, node, extra = item
    try:
        if kind == "def":
            scope = scope_of_node(engine, ctx, node)
            return {("b", _abspath(ctx), scope_id(scope), node.name)}
        if kind == "arg":
            fn = getattr(getattr(node, "_sith_parent", None), "_sith_parent", None)
            if fn is None:
                return set()
            scope = engine.mkscope(fn, scope_of_node(engine, ctx, fn), ctx)
            return {("b", _abspath(ctx), scope_id(scope), node.arg)}
        scope = scope_of_node(engine, ctx, node)
        if kind in ("alias", "except"):
            b = _find_binding(engine, scope, lambda b: b.target is node)
            if b is None:
                return set()
            return terminal_syms(engine, [b])
        if kind == "name":
            if isinstance(node.ctx, ast.Store):
                if scope.is_function and _declared_global(scope.node, node.id):
                    return {("b", _abspath(ctx), (0, 0), node.id)}
                b = _find_binding(engine, scope, lambda b: b.target is node)
                if b is not None:
                    return {sym_of_binding(b)}
            pos = (node.lineno, node.col_offset)
            bs, builtin = engine.name_bindings(scope, node.id, pos)
            if bs:
                return terminal_syms(engine, bs)
            if builtin is not None:
                return {("builtin", node.id)}
            return set()
        if kind == "attr":
            pos = (node.lineno, node.col_offset)
            out = set()
            for bv in engine.infer_expr(node.value, scope, pos):
                if isinstance(bv, LocalModule):
                    bs = engine.module_attr_bindings(bv, node.attr)
                    if bs:
                        out |= terminal_syms(engine, bs)
                        continue
                    vals = engine.module_attr_values(bv, node.attr)
                elif isinstance(bv, (LocalClass, LocalInstance)):
                    bs = engine.member_bindings(bv, node.attr)
                    if bs:
                        out |= {sym_of_binding(b) for b in bs}
                        continue
                    vals = engine.get_attr_values(bv, node.attr)
                else:
                    vals = engine.get_attr_values(bv, node.attr)
                for v in vals:
                    s = sym_of_value(engine, v)
                    if s is not None:
                        out.add(s)
            return out
        if kind == "kwarg":
            call = extra
            out = set()
            for f in engine.infer_expr(call.func, scope, (call.lineno, call.col_offset)):
                fn = None
                if isinstance(f, LocalFunc) and isinstance(f.node, FUNC_NODES):
                    fn = f
                elif isinstance(f, LocalClass):
                    for m in engine.get_attr_values(f, "__init__"):
                        if isinstance(m, LocalFunc):
                            fn = m
                            break
                if fn is not None and fn.scope is not None:
                    fs = engine.mkscope(fn.node, fn.scope, fn.scope.module)
                    out.add(("b", _abspath(fs.module), scope_id(fs), node.arg))
            return out
    except RecursionError:
        return set()
    return set()


def file_occurrences(ctx, tree, names):
    """Candidate occurrences of identifiers in `names`:
    list of (line, col, is_def, item)."""
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and n.id in names:
            out.append((n.lineno, n.col_offset, not isinstance(n.ctx, ast.Load),
                        ("name", n, None)))
        elif isinstance(n, ast.Attribute) and n.attr in names and n.end_lineno is not None:
            out.append((n.end_lineno, n.end_col_offset - len(n.attr),
                        not isinstance(n.ctx, ast.Load), ("attr", n, None)))
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                and n.name in names:
            out.append((n.lineno, def_name_col(ctx, n), True, ("def", n, None)))
        elif isinstance(n, ast.arg) and n.arg in names:
            out.append((n.lineno, n.col_offset, True, ("arg", n, None)))
        elif isinstance(n, ast.alias) and getattr(n, "lineno", None) is not None:
            parent = getattr(n, "_sith_parent", None)
            first = n.name.split(".")[0] if isinstance(parent, ast.Import) else n.name
            if first in names:
                out.append((n.lineno, n.col_offset, True, ("alias", n, None)))
            if n.asname and n.asname in names:
                p = alias_name_pos(ctx, n)
                out.append((p[0], p[1], True, ("alias", n, None)))
        elif isinstance(n, ast.ExceptHandler) and n.name and n.name in names:
            p = _find_after(ctx, n.lineno, n.col_offset, n.name)
            if p:
                out.append((p[0], p[1], True, ("except", n, None)))
        elif isinstance(n, ast.Call):
            for kw in n.keywords:
                if kw.arg and kw.arg in names and getattr(kw, "lineno", None) is not None:
                    out.append((kw.lineno, kw.col_offset, False, ("kwarg", kw, n)))
    return out


def _item_name(item):
    kind, node, _ = item
    if kind == "name":
        return node.id
    if kind == "attr":
        return node.attr
    if kind == "def":
        return node.name
    if kind == "arg":
        return node.arg
    if kind == "except":
        return node.name
    return None


def reference_items(path, line, col, scope_mode="file", root=None):
    """Core of `references`: returns (engine, ctx, found, root, occurrences)
    where occurrences is a list of (fctx, line, col, is_def, item)."""
    source = read_source(path)
    lines = source.split("\n")
    check_position(lines, line, col)
    root = os.path.abspath(root or os.path.dirname(os.path.abspath(path)))
    engine = Engine(path, 10 ** 9, root)
    engine.deadline = time.time() + 60
    ctx = engine.load_local(path)
    if ctx is None:
        raise SithError("cannot parse file")
    tree = ctx.tree
    _set_parents(tree)
    found = node_at(ctx, tree, line, col)
    if found is None or found[0] not in ("name", "attr", "def", "arg", "alias", "except"):
        # maybe a keyword argument name in a call
        found = None
        for ln, c, _d, item in file_occurrences(ctx, tree, {_word_at(lines, line, col)}):
            if item[0] == "kwarg" and ln == line and c <= col <= c + len(item[1].arg):
                found = item
                break
        if found is None:
            raise SithError("cursor is not on a name")
    kind, node, extra = found
    cname = _word_at(lines, line, col) or _item_name(found)
    target = occurrence_syms(engine, ctx, found)
    names = {cname}
    for s in target:
        if isinstance(s[-1], str):
            names.add(s[-1].split(".")[-1])
    if scope_mode == "project":
        files = project_files(root)
        if os.path.abspath(path) not in [os.path.abspath(f) for f in files]:
            files.append(path)
    else:
        files = [path]
    occ = []
    for f in files:
        fctx = engine.load_local(f)
        if fctx is None:
            continue
        _set_parents(fctx.tree)
        for ln, c, is_def, item in file_occurrences(fctx, fctx.tree, names):
            is_cursor = fctx is ctx and item[1] is node
            if not is_cursor:
                if not target:
                    continue
                engine.deadline = time.time() + 10
                syms = occurrence_syms(engine, fctx, item)
                if not (syms & target):
                    continue
            occ.append((fctx, ln, c, is_def, item))
    return engine, ctx, found, root, target, occ


def references(path, line, col, scope_mode="file", root=None):
    engine, ctx, found, root, target, occ = reference_items(path, line, col, scope_mode, root)
    R = Renderer(engine, root)
    results = {}
    for fctx, ln, c, is_def, item in occ:
        key = (R.rel(fctx), ln, c)
        if key in results:
            results[key]["is_definition"] = results[key]["is_definition"] or is_def
            continue
        results[key] = {"module_path": key[0], "line": ln, "column": c,
                        "is_definition": bool(is_def)}
    return [results[k] for k in sorted(results)]


def _word_start(lines, line, col):
    t = lines[line - 1]
    j = min(col, len(t))
    while j > 0 and is_ident_char(t[j - 1]):
        j -= 1
    return j


def _word_at(lines, line, col):
    t = lines[line - 1]
    j = _word_start(lines, line, col)
    k = col
    while k < len(t) and is_ident_char(t[k]):
        k += 1
    return t[j:k]


# ---------------------------------------------------------------------------
# search / names
# ---------------------------------------------------------------------------

def _render_def_binding(R, b):
    if b.scope.is_function and isinstance(b.target, ast.Attribute):
        return R.binding(b, R.qual(b.scope.parent))
    return R.binding(b)


def search(query, root=None):
    root = os.path.abspath(root or os.getcwd())
    engine = Engine(os.path.join(root, "__sith__.py"), 10 ** 9, root)
    engine.deadline = time.time() + 60
    R = Renderer(engine, root)
    q = query.lower()
    found = []

    def visit(scope, top):
        for b in scope.bindings():
            if b.kind in ("def", "class") or (top and b.kind == "assign"):
                if q in b.name.lower():
                    found.append(b)
            if b.kind == "class":
                visit(engine.mkscope(b.node, scope, scope.module), False)

    for f in project_files(root):
        ctx = engine.load_local(f)
        if ctx is None:
            continue
        visit(ctx.scope, True)
    out = []
    for b in found:
        try:
            d = _render_def_binding(R, b)
        except Exception:
            d = None
        if d is None:
            continue
        d.pop("docstring", None)
        n = b.name.lower()
        group = 0 if n == q else 1 if n.startswith(q) else 2
        out.append(((group, d["module_path"], d["line"], d["column"]), d))
    out.sort(key=lambda t: t[0])
    return [d for _, d in out]


def names_cmd(path, all_scopes=False, root=None):
    read_source(path)
    root = os.path.abspath(root or os.path.dirname(os.path.abspath(path)))
    engine = Engine(path, 10 ** 9, root)
    ctx = engine.load_local(path)
    if ctx is None:
        raise SithError("cannot parse file")
    R = Renderer(engine, root)
    bindings = []

    def visit(scope):
        for b in scope.bindings():
            if b.kind in ("star",):
                continue
            bindings.append(b)
            if all_scopes and b.kind in ("def", "class"):
                visit(engine.mkscope(b.node, scope, ctx))

    visit(ctx.scope)
    out = []
    seen = set()
    for b in bindings:
        try:
            d = R.binding(b)
        except Exception:
            d = None
        if d is None:
            continue
        d["is_definition"] = True
        k = (d["line"], d["column"], d["name"])
        if k in seen:
            continue
        seen.add(k)
        out.append(d)
    out.sort(key=lambda d: (d["line"], d["column"]))
    return out


# ---------------------------------------------------------------------------
# Refactoring: shared helpers
# ---------------------------------------------------------------------------

import difflib


def _b2c(lines, ln, bc):
    """Convert a UTF-8 byte column to a character column."""
    if ln - 1 >= len(lines) or ln < 1:
        return bc
    t = lines[ln - 1]
    return len(t.encode("utf-8")[:bc].decode("utf-8", "ignore"))


def _node_span(lines, node):
    return (node.lineno, _b2c(lines, node.lineno, node.col_offset),
            node.end_lineno, _b2c(lines, node.end_lineno, node.end_col_offset))


def _line_offsets(source):
    offs = [0]
    for i, ch in enumerate(source):
        if ch == "\n":
            offs.append(i + 1)
    return offs


def apply_edits(source, edits):
    """edits: iterable of (sl, sc, el, ec, text) with 1-based lines and char cols."""
    offs = _line_offsets(source)

    def off(l, c):
        if l - 1 >= len(offs):
            return len(source)
        return min(offs[l - 1] + c, len(source))

    spans = sorted({(off(sl, sc), off(el, ec), t) for sl, sc, el, ec, t in edits},
                   key=lambda x: (x[0], x[1]), reverse=True)
    out = source
    last_start = None
    for a, b, t in spans:
        if last_start is not None and b > last_start:
            continue  # overlapping edit; skip
        out = out[:a] + t + out[b:]
        last_start = a
    return out


def _check_ident(name, what="name"):
    if not name or not _is_ident(name):
        raise SithError("invalid %s: %r is not a valid Python identifier" % (what, name))


def _rel(root, p):
    try:
        r = os.path.relpath(os.path.abspath(p), root)
    except ValueError:
        r = os.path.abspath(p)
    return r.replace(os.sep, "/")


class Refactoring:
    def __init__(self, root):
        self.root = root
        self.originals = {}   # abs path -> source
        self.changed = {}     # abs path -> new source
        self.renames = []     # (old abs, new abs)

    def set(self, path, old, new):
        path = os.path.abspath(path)
        self.originals.setdefault(path, old)
        if new != self.originals[path]:
            self.changed[path] = new
        else:
            self.changed.pop(path, None)

    def payload(self):
        cf = {}
        for p in sorted(self.changed):
            cf[_rel(self.root, p)] = self.changed[p]
        rn = {}
        for a, b in self.renames:
            rn[_rel(self.root, a)] = _rel(self.root, b)
        return {"changed_files": cf, "renames": rn}

    def diff(self):
        text = ""
        ren = {}
        for a, b in self.renames:
            text += "rename from %s\nrename to %s\n" % (_rel(self.root, a), _rel(self.root, b))
            ren[a] = b
        for p in sorted(self.changed):
            old = self.originals[p]
            new = self.changed[p]
            ol = old.splitlines(True)
            nl = new.splitlines(True)
            if ol and not ol[-1].endswith("\n"):
                ol[-1] += "\n"
            if nl and not nl[-1].endswith("\n"):
                nl[-1] += "\n"
            to = p
            for a, b in ren.items():
                if p == a:
                    to = b
                elif p.startswith(a + os.sep):
                    to = b + p[len(a):]
            text += "".join(difflib.unified_diff(ol, nl, fromfile=_rel(self.root, p),
                                                 tofile=_rel(self.root, to)))
        return text


# ---------------------------------------------------------------------------
# rename
# ---------------------------------------------------------------------------

def _ident_end(text, c):
    k = c
    while k < len(text) and is_ident_char(text[k]):
        k += 1
    return k


def _dotted_parts(text, start):
    """Parse a dotted name in `text` starting at char `start`.
    Returns list of (name, col)."""
    parts = []
    i = start
    while True:
        while i < len(text) and text[i] in " \t":
            i += 1
        j = _ident_end(text, i)
        if j == i:
            break
        parts.append((text[i:j], i))
        k = j
        while k < len(text) and text[k] in " \t":
            k += 1
        if k < len(text) and text[k] == ".":
            i = k + 1
            continue
        break
    return parts


def _module_path_of(v):
    if isinstance(v, LocalModule) and v.ctx.path:
        return os.path.abspath(v.ctx.path)
    return None


def _import_module_refs(engine, fctx, lines, target_path):
    """Positions (line, charcol, name) in import statements that name the
    module whose file is target_path."""
    out = []

    def resolves(dotted, level):
        try:
            v = engine.resolve_module(fctx, dotted, level)
        except Exception:
            return False
        return _module_path_of(v) == target_path

    for n in ast.walk(fctx.tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                if getattr(a, "lineno", None) is None:
                    continue
                text = lines[a.lineno - 1]
                parts = _dotted_parts(text, _b2c(lines, a.lineno, a.col_offset))
                for i in range(len(parts)):
                    dotted = ".".join(p for p, _ in parts[:i + 1])
                    if resolves(dotted, 0):
                        out.append((a.lineno, parts[i][1], parts[i][0]))
        elif isinstance(n, ast.ImportFrom):
            text = lines[n.lineno - 1]
            m = re.compile(r"\bfrom\s+(\.*)\s*").match(text, _b2c(lines, n.lineno, n.col_offset))
            if not m:
                continue
            level = len(m.group(1))
            parts = _dotted_parts(text, m.end())
            if parts and parts[0][0] == "import":
                parts = []
            for i in range(len(parts)):
                dotted = ".".join(p for p, _ in parts[:i + 1])
                if resolves(dotted, level):
                    out.append((n.lineno, parts[i][1], parts[i][0]))
            base = ".".join(p for p, _ in parts)
            for a in n.names:
                if a.name == "*" or getattr(a, "lineno", None) is None:
                    continue
                dotted = (base + "." + a.name) if base else a.name
                if resolves(dotted, level):
                    out.append((a.lineno, _b2c(lines, a.lineno, a.col_offset), a.name))
    return out


def _cursor_module(engine, ctx, lines, found, line, col):
    """If the cursor designates a local module, return its abs path."""
    kind, node, extra = found if found else (None, None, None)
    ccol = col

    def res(dotted, level):
        try:
            return _module_path_of(engine.resolve_module(ctx, dotted, level))
        except Exception:
            return None

    if kind == "alias":
        parent = getattr(node, "_sith_parent", None)
        text = lines[node.lineno - 1]
        start = _b2c(lines, node.lineno, node.col_offset)
        if isinstance(parent, ast.Import):
            parts = _dotted_parts(text, start)
            for i, (p, c) in enumerate(parts):
                if node.lineno == line and c <= ccol <= c + len(p):
                    return res(".".join(q for q, _ in parts[:i + 1]), 0)
            if node.asname:
                return res(node.name, 0)
            return None
        if isinstance(parent, ast.ImportFrom):
            base = parent.module or ""
            dotted = (base + "." + node.name) if base else node.name
            return res(dotted, parent.level or 0)
    if kind == "frommod":
        text = lines[node.lineno - 1]
        m = re.compile(r"\bfrom\s+(\.*)\s*").match(text, _b2c(lines, node.lineno, node.col_offset))
        if m:
            parts = _dotted_parts(text, m.end())
            for i, (p, c) in enumerate(parts):
                if c <= ccol <= c + len(p):
                    return res(".".join(q for q, _ in parts[:i + 1]), len(m.group(1)))
        return None
    return None


def _occ_char_pos(fctx, lines, ln, c, item):
    kind, node, _ = item
    if kind in ("name", "arg", "kwarg"):
        return ln, _b2c(lines, ln, c)
    if kind == "attr":
        cc = _b2c(lines, node.end_lineno, node.end_col_offset) - len(node.attr)
        return node.end_lineno, cc
    return ln, _b2c(lines, ln, c)


def rename_cmd(path, line, col, new_name, root=None):
    _check_ident(new_name, "new name")
    source = read_source(path)
    lines = source.split("\n")
    check_position(lines, line, col)
    root = os.path.abspath(root or os.path.dirname(os.path.abspath(path)))
    engine = Engine(path, 10 ** 9, root)
    engine.deadline = time.time() + 60
    ctx = engine.load_local(path)
    if ctx is None:
        raise SithError("cannot parse file")
    _set_parents(ctx.tree)
    found = node_at(ctx, ctx.tree, line, col)
    mod_path = None
    if found is not None and found[0] in ("alias", "frommod"):
        mod_path = _cursor_module(engine, ctx, lines, found, line, col)
    if mod_path is None and found is not None and found[0] in ("name", "attr"):
        try:
            syms = occurrence_syms(engine, ctx, found)
        except Exception:
            syms = set()
        ms = [s for s in syms if s[0] == "m"]
        if ms and len(ms) == len(syms):
            mod_path = ms[0][1]
    if mod_path is not None:
        if not (mod_path == root or mod_path.startswith(root + os.sep)):
            raise SithError("cannot rename a module outside the project")
        return _rename_module(engine, root, mod_path, new_name, path)
    if found is None or found[0] == "const" or found[0] == "frommod":
        word = _word_at(lines, line, col)
        if not word or not _is_ident(word):
            raise SithError("cursor is not on a name")
    engine, ctx, found, root, target, occ = reference_items(path, line, col, "project", root)
    old_word = _word_at(lines, line, col) or _item_name(found)
    if old_word == new_name:
        return Refactoring(root)
    for s in target:
        if s[0] in ("builtin", "r"):
            raise SithError("cannot rename a builtin or external name")
    _check_rename_collision(engine, occ, target, new_name)
    names = {old_word}
    for s in target:
        if isinstance(s[-1], str):
            names.add(s[-1].split(".")[-1])
    ref = Refactoring(root)
    per_file = {}
    for fctx, ln, c, is_def, item in occ:
        per_file.setdefault(os.path.abspath(fctx.path), (fctx, []))[1].append((ln, c, item))
    for p, (fctx, items) in per_file.items():
        src = read_source(p)
        flines = src.split("\n")
        edits = []
        for ln, c, item in items:
            cl, cc = _occ_char_pos(fctx, flines, ln, c, item)
            if cl - 1 >= len(flines):
                continue
            text = flines[cl - 1]
            end = _ident_end(text, cc)
            if text[cc:end] not in names:
                continue
            edits.append((cl, cc, cl, end, new_name))
        ref.set(p, src, apply_edits(src, edits))
    return ref


def _scope_has_name(engine, scope, name):
    for b in engine.scope_bindings(scope):
        if b.name == name:
            return True
    return False


def _check_rename_collision(engine, occ, target, new_name):
    for fctx, ln, c, is_def, item in occ:
        kind, node, _ = item
        try:
            if kind == "arg":
                fn = getattr(getattr(node, "_sith_parent", None), "_sith_parent", None)
                if fn is None:
                    continue
                scope = engine.mkscope(fn, scope_of_node(engine, fctx, fn), fctx)
            elif kind in ("name", "def", "alias", "except"):
                scope = scope_of_node(engine, fctx, node)
            else:
                continue
            if _scope_has_name(engine, scope, new_name):
                raise SithError("name %r already exists in scope" % new_name)
            if kind == "name":
                bs, _b = engine.name_bindings(scope, new_name,
                                              (node.lineno, node.col_offset))
                if bs:
                    raise SithError("name %r already exists in scope" % new_name)
        except SithError:
            raise
        except Exception:
            continue


def _rename_module(engine, root, mod_path, new_name, cursor_file):
    is_pkg = os.path.basename(mod_path) in ("__init__.py", "__init__.pyi")
    if is_pkg:
        old_fs = os.path.dirname(mod_path)
        new_fs = os.path.join(os.path.dirname(old_fs), new_name)
        old_name = os.path.basename(old_fs)
    else:
        old_fs = mod_path
        ext = ".pyi" if mod_path.endswith(".pyi") else ".py"
        old_name = os.path.basename(mod_path)[: -len(ext)]
        new_fs = os.path.join(os.path.dirname(mod_path), new_name + ext)
    ref = Refactoring(root)
    if old_name == new_name:
        return ref
    d = os.path.dirname(old_fs)
    if os.path.exists(os.path.join(d, new_name)) or \
            os.path.exists(os.path.join(d, new_name + ".py")) or \
            os.path.exists(os.path.join(d, new_name + ".pyi")):
        raise SithError("a module named %r already exists" % new_name)
    files = project_files(root)
    if os.path.abspath(cursor_file) not in [os.path.abspath(f) for f in files]:
        files.append(cursor_file)
    tsym = ("m", mod_path)
    for f in files:
        fctx = engine.load_local(f)
        if fctx is None:
            continue
        _set_parents(fctx.tree)
        try:
            src = read_source(f)
        except SithError:
            continue
        flines = src.split("\n")
        edits = []
        for ln, cc, nm in _import_module_refs(engine, fctx, flines, mod_path):
            if nm == old_name:
                edits.append((ln, cc, ln, cc + len(nm), new_name))
        for ln, c, is_def, item in file_occurrences(fctx, fctx.tree, {old_name}):
            if item[0] not in ("name", "attr"):
                continue
            engine.deadline = time.time() + 10
            try:
                syms = occurrence_syms(engine, fctx, item)
            except Exception:
                continue
            if tsym not in syms:
                continue
            cl, cc = _occ_char_pos(fctx, flines, ln, c, item)
            text = flines[cl - 1]
            end = _ident_end(text, cc)
            if text[cc:end] == old_name:
                edits.append((cl, cc, cl, end, new_name))
        if edits:
            ref.set(f, src, apply_edits(src, edits))
    ref.renames.append((old_fs, new_fs))
    return ref


# ---------------------------------------------------------------------------
# inline
# ---------------------------------------------------------------------------

P_TUPLE, P_YIELD, P_NAMED, P_LAMBDA, P_IFEXP, P_OR, P_AND, P_NOT, P_CMP, P_BOR, \
    P_BXOR, P_BAND, P_SHIFT, P_ARITH, P_TERM, P_FACTOR, P_POWER, P_AWAIT, P_ATOM = range(19)

_BINOP_PREC = {
    ast.BitOr: P_BOR, ast.BitXor: P_BXOR, ast.BitAnd: P_BAND,
    ast.LShift: P_SHIFT, ast.RShift: P_SHIFT, ast.Add: P_ARITH, ast.Sub: P_ARITH,
    ast.Mult: P_TERM, ast.Div: P_TERM, ast.FloorDiv: P_TERM, ast.Mod: P_TERM,
    ast.MatMult: P_TERM, ast.Pow: P_POWER,
}


def _expr_prec(node, text):
    if isinstance(node, ast.Tuple):
        return P_ATOM if text.startswith("(") else P_TUPLE
    if isinstance(node, (ast.Yield, ast.YieldFrom)):
        return P_YIELD
    if isinstance(node, ast.NamedExpr):
        return P_NAMED
    if isinstance(node, ast.Lambda):
        return P_LAMBDA
    if isinstance(node, ast.IfExp):
        return P_IFEXP
    if isinstance(node, ast.BoolOp):
        return P_OR if isinstance(node.op, ast.Or) else P_AND
    if isinstance(node, ast.UnaryOp):
        return P_NOT if isinstance(node.op, ast.Not) else P_FACTOR
    if isinstance(node, ast.Compare):
        return P_CMP
    if isinstance(node, ast.BinOp):
        return _BINOP_PREC.get(type(node.op), P_ATOM)
    if isinstance(node, ast.Await):
        return P_AWAIT
    if isinstance(node, ast.Starred):
        return P_TUPLE
    return P_ATOM


_STMT_VALUE = (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Return, ast.Expr)


def _needs_parens(ref, parent, value, text):
    """Does `text` (expression `value`) need parentheses when it replaces
    `ref` whose parent is `parent`?"""
    p = _expr_prec(value, text)
    if "\n" in text and p < P_ATOM:
        return True
    if isinstance(parent, ast.BinOp):
        op = _BINOP_PREC.get(type(parent.op), P_ATOM)
        if isinstance(parent.op, ast.Pow):
            return p <= op if parent.left is ref else p < P_FACTOR
        return p < op if parent.left is ref else p <= op
    if isinstance(parent, ast.UnaryOp):
        return p < (P_NOT if isinstance(parent.op, ast.Not) else P_FACTOR)
    if isinstance(parent, ast.BoolOp):
        return p <= (P_OR if isinstance(parent.op, ast.Or) else P_AND)
    if isinstance(parent, ast.Compare):
        return p <= P_CMP
    if isinstance(parent, ast.IfExp):
        return p < P_IFEXP if parent.orelse is ref else p <= P_IFEXP
    if isinstance(parent, ast.Lambda):
        return p < P_LAMBDA
    if isinstance(parent, (ast.Attribute, ast.Subscript, ast.Call)) and \
            getattr(parent, "value", getattr(parent, "func", None)) is ref:
        if isinstance(value, ast.Constant) and isinstance(value.value, (int, float, complex)) \
                and isinstance(parent, ast.Attribute):
            return True
        return p < P_ATOM
    if isinstance(parent, ast.Await):
        return p < P_ATOM
    if isinstance(parent, ast.Starred):
        return p < P_BOR
    if isinstance(parent, ast.comprehension):
        return p < P_OR
    if isinstance(parent, _STMT_VALUE) and getattr(parent, "value", None) is ref:
        return p == P_NAMED
    if isinstance(parent, (ast.For, ast.AsyncFor)) and parent.iter is ref:
        return p <= P_NAMED and p != P_TUPLE
    if isinstance(parent, ast.Subscript) and parent.slice is ref:
        return p <= P_NAMED and p != P_TUPLE
    if isinstance(parent, ast.FormattedValue):
        return p <= P_LAMBDA
    return p <= P_NAMED


def _stmt_body_of(stmt):
    """The statement list containing stmt."""
    parent = getattr(stmt, "_sith_parent", None)
    if parent is None:
        return None
    for field in ("body", "orelse", "finalbody", "handlers"):
        lst = getattr(parent, field, None)
        if isinstance(lst, list) and stmt in lst:
            return lst
    return None


def _delete_stmt_edits(lines, stmt):
    sl, sc, el, ec = _node_span(lines, stmt)
    before = lines[sl - 1][:sc]
    after = lines[el - 1][ec:]
    body = _stmt_body_of(stmt)
    if before.strip() == "" and after.strip() in ("", ";") or after.strip().startswith("#"):
        if body is not None and len(body) == 1:
            return [(sl, sc, el, ec, "pass")]
        if before.strip() == "":
            return [(sl, 0, el + 1, 0, "")] if el < len(lines) else \
                [(sl, 0, el, len(lines[el - 1]), "")]
    # statement shares its line with others (semicolons)
    m = re.match(r"\s*;\s*", after)
    if m:
        return [(sl, sc, el, ec + m.end(), "")]
    m = re.search(r"\s*;\s*$", before)
    if m:
        return [(sl, m.start(), el, ec, "")]
    return [(sl, sc, el, ec, "pass")]


def inline_cmd(path, line, col, root=None):
    source = read_source(path)
    lines = source.split("\n")
    check_position(lines, line, col)
    engine, ctx, found, root, target, occ = reference_items(path, line, col, "project", root)
    kind, node, _ = found
    if kind == "def":
        raise SithError("cannot inline a function/class definition")
    defs = [o for o in occ if o[3]]
    for o in defs:
        if o[4][0] == "def":
            raise SithError("cannot inline a function/class definition")
    # imports of the name in other modules are not definitions to inline
    real_defs = [o for o in defs if o[4][0] != "alias"]
    if not real_defs:
        if defs:
            raise SithError("cannot inline an imported name defined outside the project")
        raise SithError("cannot inline: definition not found")
    if len(real_defs) != 1:
        raise SithError("cannot inline a name with multiple definitions")
    dctx, dl, dc, _d, ditem = real_defs[0]
    if ditem[0] == "def":
        raise SithError("cannot inline a function/class definition")
    dnode = ditem[1]
    stmt = getattr(dnode, "_sith_parent", None)
    if ditem[0] != "name" or not isinstance(stmt, (ast.Assign, ast.AnnAssign)) \
            or (isinstance(stmt, ast.Assign) and
                (len(stmt.targets) != 1 or stmt.targets[0] is not dnode)) \
            or (isinstance(stmt, ast.AnnAssign) and (stmt.target is not dnode or
                                                    stmt.value is None)):
        raise SithError("can only inline a simple assignment (name = expression)")
    dpath = os.path.abspath(dctx.path)
    dsrc = read_source(dpath)
    dlines = dsrc.split("\n")
    value = stmt.value
    text = ast.get_source_segment(dsrc, value)
    if text is None:
        raise SithError("cannot inline: expression source not found")
    refs = [o for o in occ if not o[3]]
    if not refs:
        raise SithError("name has no references to inline")
    import_aliases = [o for o in defs if o[4][0] == "alias" and o not in real_defs]
    ref = Refactoring(root)
    per_file = {}
    for o in refs:
        per_file.setdefault(os.path.abspath(o[0].path), []).append(o)
    per_file.setdefault(dpath, [])
    alias_by_file = {}
    for o in import_aliases:
        alias_by_file.setdefault(os.path.abspath(o[0].path), []).append(o[4][1])
        per_file.setdefault(os.path.abspath(o[0].path), [])
    for p, items in per_file.items():
        src = dsrc if p == dpath else read_source(p)
        flines = src.split("\n")
        edits = []
        for fctx, ln, c, is_def, item in items:
            rnode = item[1]
            if item[0] not in ("name", "attr"):
                raise SithError("cannot inline this reference")
            parent = getattr(rnode, "_sith_parent", None)
            rep = text
            if _needs_parens(rnode, parent, value, text):
                rep = "(" + text + ")"
            sl, sc, el, ec = _node_span(flines, rnode)
            edits.append((sl, sc, el, ec, rep))
        if p == dpath:
            edits.extend(_delete_stmt_edits(dlines, stmt))
        drop = alias_by_file.get(p, [])
        stmts_done = set()
        for al in drop:
            imp = getattr(al, "_sith_parent", None)
            if not isinstance(imp, ast.ImportFrom) or id(imp) in stmts_done:
                continue
            stmts_done.add(id(imp))
            keep = [a for a in imp.names if a not in drop]
            if not keep:
                edits.extend(_delete_stmt_edits(flines, imp))
                continue
            sl, sc, el, ec = _node_span(flines, imp)
            txt = "from %s%s import %s" % ("." * (imp.level or 0), imp.module or "",
                                           ", ".join(a.name + (" as " + a.asname if a.asname
                                                               else "") for a in keep))
            edits.append((sl, sc, el, ec, txt))
        ref.set(p, src, apply_edits(src, edits))
    return ref


# ---------------------------------------------------------------------------
# extract-variable
# ---------------------------------------------------------------------------

def _parse_strict(path):
    source = read_source(path)
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError) as e:
        raise SithError("cannot refactor a file with syntax errors: %s" % e)
    _set_parents(tree)
    return source, source.split("\n"), tree


def _pos_le(a, b):
    return a <= b


def _trim_selection(lines, start, end):
    """Move start forward / end backward over whitespace."""
    (sl, sc), (el, ec) = start, end
    while (sl, sc) < (el, ec):
        t = lines[sl - 1] if sl - 1 < len(lines) else ""
        if sc >= len(t):
            sl, sc = sl + 1, 0
            continue
        if t[sc] in " \t\\":
            sc += 1
            continue
        break
    while (el, ec) > (sl, sc):
        if ec == 0:
            el -= 1
            ec = len(lines[el - 1]) if el - 1 < len(lines) else 0
            continue
        t = lines[el - 1]
        if ec > len(t):
            ec = len(t)
            continue
        if t[ec - 1] in " \t":
            ec -= 1
            continue
        if t[ec - 1] == "\\" and ec == len(t):
            ec -= 1
            continue
        break
    return (sl, sc), (el, ec)


def _check_range(lines, line, col, ul, uc):
    check_position(lines, line, col)
    if ul < 1 or ul > len(lines) or uc < 0 or uc > len(lines[ul - 1]):
        raise SithError("--until position out of range")
    if (ul, uc) <= (line, col):
        raise SithError("selection is empty")


def extract_variable_cmd(path, line, col, ul, uc, name, root=None):
    _check_ident(name)
    root = os.path.abspath(root or os.path.dirname(os.path.abspath(path)))
    source, lines, tree = _parse_strict(path)
    _check_range(lines, line, col, ul, uc)
    start, end = _trim_selection(lines, (line, col), (ul, uc))
    spans = {}
    for n in ast.walk(tree):
        if not isinstance(n, ast.expr) or isinstance(n, (ast.Slice, ast.Starred)):
            continue
        if getattr(n, "end_lineno", None) is None:
            continue
        if isinstance(getattr(n, "ctx", None), (ast.Store, ast.Del)):
            continue
        parent = getattr(n, "_sith_parent", None)
        if isinstance(parent, (ast.JoinedStr, ast.FormattedValue)) and \
                not isinstance(parent, ast.FormattedValue):
            continue
        if isinstance(parent, ast.keyword) or isinstance(parent, ast.comprehension) and \
                parent.target is n:
            continue
        sl, sc, el, ec = _node_span(lines, n)
        spans.setdefault(((sl, sc), (el, ec)), []).append(n)
    target = None
    rep_span = None

    def match(s, e):
        for _ in range(10):
            cands = spans.get((s, e))
            if cands:
                return cands[0]  # outermost node with that span
            t1 = lines[s[0] - 1]
            t2 = lines[e[0] - 1]
            if s[1] < len(t1) and t1[s[1]] == "(" and e[1] > 0 and t2[e[1] - 1] == ")":
                s, e = _trim_selection(lines, (s[0], s[1] + 1), (e[0], e[1] - 1))
                continue
            return None
        return None

    target = match(start, end)
    if target is not None:
        rep_span = (start, end)
    elif uc < len(lines[ul - 1]):
        # tolerate an inclusive end column
        s2, e2 = _trim_selection(lines, (line, col), (ul, uc + 1))
        target = match(s2, e2)
        if target is not None:
            rep_span = (s2, e2)
    if target is None:
        raise SithError("selection is not a complete expression")
    text = ast.get_source_segment(source, target)
    if text is None:
        raise SithError("selection is not a complete expression")
    if "\n" in text and _expr_prec(target, text) < P_ATOM:
        text = "(" + text + ")"
    stmt = target
    while stmt is not None and not isinstance(stmt, ast.stmt):
        stmt = getattr(stmt, "_sith_parent", None)
    if stmt is None:
        raise SithError("selection is not inside a statement")
    # an `elif` test belongs to the outer `if`
    while isinstance(stmt, ast.If):
        par = getattr(stmt, "_sith_parent", None)
        if isinstance(par, ast.If) and par.orelse == [stmt] and \
                lines[stmt.lineno - 1].lstrip().startswith("elif"):
            stmt = par
        else:
            break
    sline = stmt.lineno
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and \
            stmt.decorator_list:
        sline = min(d.lineno for d in stmt.decorator_list)
    indent = _indent_of(lines[sline - 1])
    (sl, sc), (el, ec) = rep_span
    edits = [(sl, sc, el, ec, name),
             (sline, 0, sline, 0, "%s%s = %s\n" % (indent, name, text))]
    ref = Refactoring(root)
    ref.set(path, source, apply_edits(source, edits))
    return ref


# ---------------------------------------------------------------------------
# extract-function
# ---------------------------------------------------------------------------

_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
                ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _stmt_lists(tree):
    for n in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            lst = getattr(n, field, None)
            if isinstance(lst, list) and lst and isinstance(lst[0], ast.stmt):
                yield n, lst
        if isinstance(n, ast.Try) or type(n).__name__ == "TryStar":
            for h in n.handlers:
                yield h, h.body
        if type(n).__name__ == "Match":
            for c in n.cases:
                yield c, c.body


def _only_ws_between(lines, a, b, allow_comments=False):
    """Is text between char positions a and b whitespace (or comments)?"""
    (al, ac), (bl, bc) = a, b
    if (al, ac) >= (bl, bc):
        return True
    for ln in range(al, bl + 1):
        t = lines[ln - 1]
        s = ac if ln == al else 0
        e = bc if ln == bl else len(t)
        seg = t[s:e]
        if allow_comments and "#" in seg:
            seg = seg[:seg.index("#")]
        if seg.strip(" \t;"):
            return False
    return True


def _bound_names(node):
    """Names bound by a statement/expression in its own scope (not nested)."""
    out = []

    def visit(n, top):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.append(n.name)
            for d in n.decorator_list:
                visit(d, False)
            if not isinstance(n, ast.ClassDef):
                for d in n.args.defaults + [d for d in n.args.kw_defaults if d]:
                    visit(d, False)
            return
        if isinstance(n, ast.Lambda) or isinstance(n, (ast.ListComp, ast.SetComp,
                                                         ast.DictComp, ast.GeneratorExp)):
            for sub in ast.walk(n):
                if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                    out.append(sub.target.id)
            return
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            out.append(n.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                if a.name != "*":
                    out.append(a.asname or a.name.split(".")[0])
        elif isinstance(n, ast.ExceptHandler) and n.name:
            out.append(n.name)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            pass
        else:
            nm = getattr(n, "name", None) if type(n).__name__.startswith("Match") else None
            if isinstance(nm, str):
                out.append(nm)
        for c in ast.iter_child_nodes(n):
            visit(c, False)

    visit(node, True)
    return out


def _ordered_events(stmts):
    """Name events in source order: (pos, name, 'load'|'store'), honouring
    nested scopes (loads of names bound inside nested scopes are skipped)."""
    events = []

    def visit(n, shadow):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for d in n.args.defaults + [d for d in n.args.kw_defaults if d]:
                visit(d, shadow)
            if not isinstance(n, ast.Lambda):
                for d in n.decorator_list:
                    visit(d, shadow)
            a = n.args
            params = {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs}
            if a.vararg:
                params.add(a.vararg.arg)
            if a.kwarg:
                params.add(a.kwarg.arg)
            inner = set(shadow) | params
            body = n.body if isinstance(n.body, list) else [n.body]
            for s in body:
                inner |= set(_bound_names(s))
            for s in body:
                visit(s, inner)
            if not isinstance(n, ast.Lambda):
                events.append(((n.lineno, n.col_offset), n.name, "store"))
            return
        if isinstance(n, ast.ClassDef):
            for d in n.decorator_list + n.bases:
                visit(d, shadow)
            for s in n.body:
                visit(s, shadow)
            events.append(((n.lineno, n.col_offset), n.name, "store"))
            return
        if isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            inner = set(shadow)
            for g in n.generators:
                for sub in ast.walk(g.target):
                    if isinstance(sub, ast.Name):
                        inner.add(sub.id)
            for i, g in enumerate(n.generators):
                visit(g.iter, shadow if i == 0 else inner)
                for c in g.ifs:
                    visit(c, inner)
            for elt in ("elt", "key", "value"):
                if getattr(n, elt, None) is not None:
                    visit(getattr(n, elt), inner)
            return
        if isinstance(n, ast.Name):
            if n.id in shadow:
                return
            kind = "load" if isinstance(n.ctx, ast.Load) else "store"
            events.append(((n.lineno, n.col_offset), n.id, kind))
            return
        if isinstance(n, ast.AugAssign):
            visit(n.value, shadow)
            if isinstance(n.target, ast.Name) and n.target.id not in shadow:
                p = (n.target.lineno, n.target.col_offset)
                events.append((p, n.target.id, "load"))
                events.append((p, n.target.id, "store"))
            else:
                visit(n.target, shadow)
            return
        if isinstance(n, ast.Assign):
            visit(n.value, shadow)
            for t in n.targets:
                visit(t, shadow)
            return
        if isinstance(n, ast.AnnAssign):
            if n.value is not None:
                visit(n.value, shadow)
            visit(n.annotation, shadow)
            visit(n.target, shadow)
            return
        if isinstance(n, ast.NamedExpr):
            visit(n.value, shadow)
            visit(n.target, shadow)
            return
        if isinstance(n, (ast.For, ast.AsyncFor)):
            visit(n.iter, shadow)
            visit(n.target, shadow)
            for s in n.body + n.orelse:
                visit(s, shadow)
            return
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                if a.name != "*":
                    events.append(((n.lineno, n.col_offset),
                                   a.asname or a.name.split(".")[0], "store"))
            return
        if isinstance(n, ast.ExceptHandler):
            if n.type is not None:
                visit(n.type, shadow)
            if n.name and n.name not in shadow:
                events.append(((n.lineno, n.col_offset), n.name, "store"))
            for s in n.body:
                visit(s, shadow)
            return
        for c in ast.iter_child_nodes(n):
            visit(c, shadow)

    for s in stmts:
        visit(s, set())
    return events


def _func_params(fn):
    a = fn.args
    out = [x.arg for x in a.posonlyargs + a.args + a.kwonlyargs]
    if a.vararg:
        out.append(a.vararg.arg)
    if a.kwarg:
        out.append(a.kwarg.arg)
    return out


def _has_own(stmts, types):
    found = []

    def visit(n):
        if isinstance(n, types):
            found.append(n)
        if isinstance(n, _SCOPE_NODES):
            return
        for c in ast.iter_child_nodes(n):
            visit(c)

    for s in stmts:
        for c in ([s] if not isinstance(s, _SCOPE_NODES) else []):
            visit(c)
    return found


def extract_function_cmd(path, line, col, ul, uc, name, root=None):
    _check_ident(name)
    root = os.path.abspath(root or os.path.dirname(os.path.abspath(path)))
    source, lines, tree = _parse_strict(path)
    _check_range(lines, line, col, ul, uc)
    start, end = _trim_selection(lines, (line, col), (ul, uc))
    chosen = _choose_stmts(tree, lines, start, end)
    if chosen is None and uc < len(lines[ul - 1]):
        # tolerate an inclusive end column
        start, end = _trim_selection(lines, (line, col), (ul, uc + 1))
        chosen = _choose_stmts(tree, lines, start, end)
    if chosen is None:
        raise SithError("selection must span one or more complete statements")
    owner, lst, inside = chosen
    stmts = [s for s, _a, _b in inside]
    first_line = inside[0][1][0]
    last_line = inside[-1][2][0]
    sel_first, sel_last = stmts[0], stmts[-1]
    # line-level checks: the selected statements must own their lines
    if lines[first_line - 1][:inside[0][1][1]].strip() or \
            lines[last_line - 1][inside[-1][2][1]:].split("#")[0].strip(" \t;"):
        raise SithError("selection must span one or more complete statements")
    return _extract_function_impl(path, root, source, lines, tree, name, inside)


def _choose_stmts(tree, lines, start, end):
    chosen = None
    for owner, lst in _stmt_lists(tree):
        inside = []
        ok = True
        for s in lst:
            sl, sc, el, ec = _node_span(lines, s)
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                    and s.decorator_list:
                d0 = min(s.decorator_list, key=lambda d: d.lineno)
                sl, sc = d0.lineno, _b2c(lines, d0.lineno, d0.col_offset) - 1
            a, b = (sl, sc), (el, ec)
            if b <= start or a >= end:
                continue
            if a >= start and b <= end:
                inside.append((s, a, b))
            else:
                ok = False
                break
        if not ok or not inside:
            continue
        if not _only_ws_between(lines, start, inside[0][1]):
            continue
        if not _only_ws_between(lines, inside[-1][2], end, allow_comments=True):
            continue
        chosen = (owner, lst, inside)
        break
    return chosen


def _extract_function_impl(path, root, source, lines, tree, name, inside):
    stmts = [s for s, _a, _b in inside]
    first_line = inside[0][1][0]
    last_line = inside[-1][2][0]
    sel_first, sel_last = stmts[0], stmts[-1]
    # enclosing function
    fn = None
    p = getattr(sel_first, "_sith_parent", None)
    while p is not None:
        if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn = p
            break
        if isinstance(p, ast.ClassDef):
            break
        p = getattr(p, "_sith_parent", None)
    scope_node = fn if fn is not None else tree
    scope_body = fn.body if fn is not None else tree.body
    # names bound in the enclosing scope outside the selection
    sel_ids = set()
    for s in stmts:
        for sub in ast.walk(s):
            sel_ids.add(id(sub))
    outside_bound = set(_func_params(fn)) if fn is not None else set()

    def scope_bound_outside():
        names = set()

        def visit(n):
            if id(n) in sel_ids:
                return
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(n.name)
                return
            if isinstance(n, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp,
                              ast.GeneratorExp)):
                return
            if isinstance(n, ast.stmt) or isinstance(n, ast.ExceptHandler):
                if not isinstance(n, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With,
                                      ast.AsyncWith, ast.Try)) and \
                        type(n).__name__ not in ("TryStar", "Match"):
                    names.update(_bound_names(n))
                    return
                if isinstance(n, (ast.For, ast.AsyncFor)):
                    names.update(_bound_names(n.target))
                if isinstance(n, (ast.With, ast.AsyncWith)):
                    for it in n.items:
                        if it.optional_vars is not None:
                            names.update(_bound_names(it.optional_vars))
                if isinstance(n, ast.ExceptHandler) and n.name:
                    names.add(n.name)
            for c in ast.iter_child_nodes(n):
                visit(c)

        for s in scope_body:
            visit(s)
        return names

    outside_bound |= scope_bound_outside()
    global_decl = set()
    if fn is not None:
        for sub in ast.walk(fn):
            if isinstance(sub, ast.Global):
                global_decl.update(sub.names)
    outside_bound -= global_decl
    events = _ordered_events(stmts)
    params = []
    assigned = []
    stored = set()
    for pos, nm, kind in sorted(events, key=lambda e: (e[0], 0 if e[2] == "load" else 1)):
        if kind == "load":
            if nm not in stored and nm in outside_bound and nm not in params:
                params.append(nm)
        else:
            stored.add(nm)
            if nm not in assigned:
                assigned.append(nm)
    # outputs: assigned names used after the selection
    end_pos = (sel_last.end_lineno, sel_last.end_col_offset)
    later_loads = set()
    after_events = []
    for pos, nm, kind in _ordered_events(scope_body):
        if pos > end_pos:
            after_events.append((pos, nm, kind))
    # also loop-carried uses: loads earlier in an enclosing loop body
    loop = getattr(sel_first, "_sith_parent", None)
    loop_events = []
    while loop is not None and loop is not scope_node:
        if isinstance(loop, (ast.For, ast.AsyncFor, ast.While)):
            loop_events = [e for e in _ordered_events(loop.body) if e[0] < (
                sel_first.lineno, sel_first.col_offset)]
        loop = getattr(loop, "_sith_parent", None)
    for pos, nm, kind in after_events + loop_events:
        if kind == "load":
            later_loads.add(nm)
    if fn is None:
        # later uses inside functions defined after the selection
        for s in tree.body:
            if (s.lineno, s.col_offset) > end_pos:
                for sub in ast.walk(s):
                    if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                        later_loads.add(sub.id)
    outputs = [n for n in assigned if n in later_loads and n not in global_decl]
    # returns inside the selection
    rets = _has_own(stmts, (ast.Return,))
    ends_with_return = False
    if rets:
        if len(rets) == 1 and rets[0] is sel_last and isinstance(sel_last, ast.Return):
            ends_with_return = True
            outputs = []
        else:
            raise SithError("cannot extract code containing a return statement")
    if _has_own(stmts, (ast.Yield, ast.YieldFrom)):
        raise SithError("cannot extract code containing yield")
    for lp in _has_own(stmts, (ast.Break, ast.Continue)):
        par = getattr(lp, "_sith_parent", None)
        inner_loop = False
        while par is not None and id(par) in sel_ids:
            if isinstance(par, (ast.For, ast.AsyncFor, ast.While)):
                inner_loop = True
                break
            par = getattr(par, "_sith_parent", None)
        if not inner_loop:
            raise SithError("cannot extract break/continue outside of a selected loop")
    is_async = bool(_has_own(stmts, (ast.Await, ast.AsyncFor, ast.AsyncWith)))
    # method handling
    self_name = None
    deco = ""
    call_prefix = ""
    cls = getattr(fn, "_sith_parent", None) if fn is not None else None
    if fn is not None and isinstance(cls, ast.ClassDef) and fn in cls.body:
        dnames = [d.id for d in fn.decorator_list if isinstance(d, ast.Name)]
        fparams = [x.arg for x in fn.args.posonlyargs + fn.args.args]
        if "staticmethod" in dnames or not fparams:
            deco = "@staticmethod"
            call_prefix = cls.name + "."
        else:
            self_name = fparams[0]
            if "classmethod" in dnames:
                deco = "@classmethod"
            call_prefix = self_name + "."
            params = [p for p in params if p != self_name]
    # insertion point and indentation
    if fn is not None:
        ins_line = fn.lineno
        if fn.decorator_list:
            ins_line = min(d.lineno for d in fn.decorator_list)
        ins_indent = _indent_of(lines[fn.lineno - 1])
    else:
        ins_line = first_line
        ins_indent = _indent_of(lines[first_line - 1])
    base_indent = _indent_of(lines[first_line - 1])
    body_indent = ins_indent + "    "
    body_lines = []
    for ln in range(first_line, last_line + 1):
        t = lines[ln - 1]
        if not t.strip():
            body_lines.append("")
        elif t.startswith(base_indent):
            body_lines.append(body_indent + t[len(base_indent):])
        else:
            body_lines.append(body_indent + t.lstrip(" \t"))
    if outputs:
        body_lines.append(body_indent + "return " + ", ".join(outputs))
    sig_params = ([self_name] if self_name else []) + params
    head = []
    if deco:
        head.append(ins_indent + deco)
    head.append("%s%sdef %s(%s):" % (ins_indent, "async " if is_async else "", name,
                                       ", ".join(sig_params)))
    sep = "\n\n\n" if (fn is not None and not ins_indent) else "\n\n"
    new_func = "\n".join(head + body_lines) + sep
    call = "%s%s(%s)" % (call_prefix, name, ", ".join(params))
    if is_async:
        call = "await " + call
    if ends_with_return:
        call_stmt = "return " + call
    elif outputs:
        call_stmt = "%s = %s" % (", ".join(outputs), call)
    else:
        call_stmt = call
    edits = [(first_line, 0, last_line, len(lines[last_line - 1]), base_indent + call_stmt)]
    if ins_line == first_line:
        edits = [(first_line, 0, last_line, len(lines[last_line - 1]),
                  new_func + base_indent + call_stmt)]
    else:
        edits.append((ins_line, 0, ins_line, 0, new_func))
    ref = Refactoring(root)
    ref.set(path, source, apply_edits(source, edits))
    return ref


# ---------------------------------------------------------------------------
# errors
# ---------------------------------------------------------------------------

def _syntax_error_record(e, lines):
    ln = e.lineno or 1
    ln = max(1, min(ln, max(len(lines), 1)))
    off = (e.offset or 1) - 1
    text = lines[ln - 1] if ln - 1 < len(lines) else ""
    off = max(0, min(off, len(text)))
    el = getattr(e, "end_lineno", None) or ln
    eo = getattr(e, "end_offset", None)
    if el < ln:
        el = ln
    el = min(el, max(len(lines), 1))
    if eo is None or eo <= 0:
        ec = off
    else:
        ec = eo - 1
    etext = lines[el - 1] if el - 1 < len(lines) else ""
    ec = max(0, min(ec, len(etext)))
    if (el, ec) < (ln, off):
        el, ec = ln, off
    if isinstance(e, IndentationError) and (e.msg or "").startswith("unindent"):
        off = 0
        el, ec = ln, len(_indent_of(text))
    elif (el, ec) == (ln, off) and off < len(text):
        ec = off + 1
    return {"line": ln, "column": off, "until_line": el, "until_column": ec,
            "message": e.msg or "invalid syntax"}


_COMPOUND_RE = re.compile(r"^(async\s+)?(if|elif|else|for|while|with|try|except|finally|"
                          r"def|class|match|case)\b")


def _error_line_replacement(work, idx):
    line = work[idx]
    rep = _block_replacement(line)
    indent = _indent_of(line)
    j = idx + 1
    while j < len(work) and not work[j].strip():
        j += 1
    opens_block = j < len(work) and len(_indent_of(work[j])) > len(indent)
    if opens_block and not rep.rstrip().endswith(":"):
        stripped = line.strip()
        if _COMPOUND_RE.match(stripped) or stripped.endswith(":"):
            return indent + "if True:"
    return rep


def errors_cmd(path):
    source = read_source(path)
    lines = source.split("\n")
    errors = []
    seen_lines = set()
    work = list(lines)
    state = {}
    for _ in range(len(lines) * 3 + 20):
        try:
            ast.parse("\n".join(work))
            break
        except SyntaxError as e:
            rec = _syntax_error_record(e, lines)
            lineno = e.lineno or len(work)
            msg = e.msg or ""
        except ValueError as e:
            # null bytes etc.
            for i, l in enumerate(work):
                if "\x00" in l:
                    errors.append({"line": i + 1, "column": l.index("\x00"),
                                   "until_line": i + 1, "until_column": l.index("\x00") + 1,
                                   "message": "source code cannot contain null bytes"})
                    work[i] = l.replace("\x00", "")
            continue
        if not errors or rec["line"] not in seen_lines:
            if not any(r["line"] == rec["line"] for r in errors):
                errors.append(rec)
            seen_lines.add(rec["line"])
        idx = min(max(lineno - 1, 0), len(work) - 1)
        if "expected an indented block" in msg:
            j = idx - 1
            while j >= 0 and (not work[j].strip() or work[j].strip().startswith("#")):
                j -= 1
            if j >= 0 and work[j].rstrip().endswith(":") and state.get(j) in (None, "block"):
                work[j] = work[j].rstrip() + " pass"
                state[j] = "header"
                continue
        while idx >= 0 and (state.get(idx) == "blank" or
                            (not work[idx].strip() and idx not in state)):
            idx -= 1
        if idx < 0:
            break
        if idx not in state:
            work[idx] = _error_line_replacement(work, idx)
            state[idx] = "block"
        elif state[idx] in ("header", "block"):
            work[idx] = _indent_of(work[idx]) + "pass"
            state[idx] = "pass"
        else:
            work[idx] = ""
            state[idx] = "blank"
    errors.sort(key=lambda r: (r["line"], r["column"]))
    return errors


USAGE = ("usage: python sith.py complete <file> <line> <col> [--fuzzy] [--project <dir>]\n"
         "       python sith.py infer <file> <line> <col> [--project <dir>]\n"
         "       python sith.py goto <file> <line> <col> [--follow-imports] [--project <dir>]\n"
         "       python sith.py signatures <file> <line> <col> [--project <dir>]\n"
         "       python sith.py references <file> <line> <col> [--scope file|project]"
         " [--project <dir>]\n"
         "       python sith.py search <query> [--project <dir>]\n"
         "       python sith.py names <file> [--all-scopes] [--project <dir>]\n"
         "       python sith.py rename <file> <line> <col> --new-name <name> [--diff]"
         " [--project <dir>]\n"
         "       python sith.py inline <file> <line> <col> [--diff] [--project <dir>]\n"
         "       python sith.py extract-variable <file> <line> <col> --until <line>:<col>"
         " --name <name> [--diff] [--project <dir>]\n"
         "       python sith.py extract-function <file> <line> <col> --until <line>:<col>"
         " --name <name> [--diff] [--project <dir>]\n"
         "       python sith.py errors <file>\n"
         "       python sith.py context <file> <line> <col> [--project <dir>]\n"
         "       python sith.py env list | env find-virtualenvs [--path <dir>]"
         " | env info [<executable>]\n"
         "       python sith.py project init [<dir>] [--environment <exe>]"
         " [--sys-path <p,...>] [--added-sys-path <p,...>]\n"
         "  analysis commands accept --interpreter [--namespaces <file>]"
         " and --setting key=value\n")

REFACTOR_CMDS = ("rename", "inline", "extract-variable", "extract-function")


def refactor_main(cmd, args, opts, project):
    if len(args) != 4:
        sys.stderr.write(USAGE)
        return 1
    _, path, line_s, col_s = args
    try:
        line = int(line_s)
        col = int(col_s)
    except ValueError:
        sys.stderr.write("error: line and col must be integers\n")
        return 1
    try:
        if project is not None and not os.path.isdir(project):
            raise SithError("project directory not found: %s" % project)
        if cmd == "rename":
            if opts.get("new_name") is None:
                raise SithError("--new-name is required")
            ref = rename_cmd(path, line, col, opts["new_name"], project)
        elif cmd == "inline":
            ref = inline_cmd(path, line, col, project)
        else:
            if opts.get("name") is None:
                raise SithError("--name is required")
            until = opts.get("until")
            if until is None:
                raise SithError("--until <line>:<col> is required")
            m = re.match(r"^\s*(\d+)\s*[:,]\s*(\d+)\s*$", until)
            if not m:
                raise SithError("--until must be <line>:<col>")
            ul, uc = int(m.group(1)), int(m.group(2))
            fn = extract_variable_cmd if cmd == "extract-variable" else extract_function_cmd
            ref = fn(path, line, col, ul, uc, opts["name"], project)
        if opts.get("diff"):
            out = ref.diff()
        else:
            out = json.dumps(ref.payload(), separators=(",", ":"), ensure_ascii=False) + "\n"
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    except RecursionError:
        sys.stderr.write("error: analysis too deep\n")
        return 1
    sys.stdout.write(out)
    sys.stdout.flush()
    return 0


# ---------------------------------------------------------------------------
# settings / project config / interpreter namespaces
# ---------------------------------------------------------------------------

def parse_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.strip().lower() in ("true", "false"):
        return v.strip().lower() == "true"
    raise SithError("invalid boolean value: %r" % (v,))


def parse_settings(items):
    out = {}
    for it in items:
        if "=" not in it:
            raise SithError("invalid setting (expected key=value): %s" % it)
        k, v = it.split("=", 1)
        k = k.strip()
        if k not in DEFAULT_SETTINGS:
            raise SithError("unknown setting: %s" % k)
        try:
            out[k] = parse_bool(v)
        except SithError:
            raise SithError("invalid value for setting %s: %s" % (k, v))
    return out


def _path_list(v):
    if isinstance(v, str):
        return [p for p in v.split(",") if p]
    if isinstance(v, list):
        return [p for p in v if isinstance(p, str) and p]
    return []


def load_project_config(root):
    """Read <root>/.sith/project.json; returns dict or None."""
    if not root:
        return None
    f = os.path.join(root, ".sith", "project.json")
    if not os.path.isfile(f):
        return None
    try:
        with open(f, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def apply_config(root, cli_settings):
    settings = dict(DEFAULT_SETTINGS)
    CONFIG["sys_path"] = []
    CONFIG["added_sys_path"] = []
    CONFIG["environment_path"] = ""
    CONFIG["config_root"] = None
    cfg = load_project_config(root)
    if cfg is not None:
        CONFIG["config_root"] = os.path.abspath(root)
        CONFIG["sys_path"] = _path_list(cfg.get("sys_path"))
        CONFIG["added_sys_path"] = _path_list(cfg.get("added_sys_path"))
        ep = cfg.get("environment_path")
        CONFIG["environment_path"] = ep if isinstance(ep, str) else ""
        extra = dict(cfg)
        if isinstance(cfg.get("settings"), dict):
            extra.update(cfg["settings"])
        for k in DEFAULT_SETTINGS:
            if k in extra:
                try:
                    settings[k] = parse_bool(extra[k])
                except SithError:
                    pass
    settings.update(cli_settings)
    CONFIG["settings"] = settings


def load_namespaces(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except OSError as e:
        raise SithError("cannot read namespaces file: %s" % e)
    except ValueError as e:
        raise SithError("invalid namespaces JSON: %s" % e)
    if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
        raise SithError("namespaces file must be a JSON array of objects")
    return data


# ---------------------------------------------------------------------------
# environments
# ---------------------------------------------------------------------------

_ENV_PROBE = ("import sys, json; print(json.dumps({'version': '%d.%d.%d' % sys.version_info[:3],"
              " 'prefix': sys.prefix, 'base_prefix': getattr(sys, 'base_prefix', sys.prefix),"
              " 'real_prefix': getattr(sys, 'real_prefix', None), 'sys_path': sys.path,"
              " 'executable': sys.executable}))")


def probe_python(exe):
    import subprocess
    try:
        r = subprocess.run([exe, "-c", _ENV_PROBE], capture_output=True, text=True,
                           timeout=15, stdin=subprocess.DEVNULL)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    try:
        lines = [l for l in r.stdout.strip().splitlines() if l.strip()]
        info = json.loads(lines[-1])
    except Exception:
        return None
    if not isinstance(info, dict) or "version" not in info:
        return None
    info["is_virtualenv"] = bool(info.get("real_prefix")) or \
        info.get("prefix") != info.get("base_prefix")
    return info


def _env_record(exe, info, detail=False):
    rec = {"executable": exe, "version": info["version"],
           "is_virtualenv": info["is_virtualenv"]}
    if detail:
        rec["prefix"] = info.get("prefix") or ""
        rec["sys_path"] = [p for p in info.get("sys_path") or [] if isinstance(p, str) and p]
    return rec


def _version_key(v):
    out = []
    for part in v.split("."):
        m = re.match(r"\d+", part)
        out.append(int(m.group(0)) if m else 0)
    return tuple(out)


def _venv_python(d):
    for rel in (("bin", "python"), ("bin", "python3"), ("Scripts", "python.exe")):
        p = os.path.join(d, *rel)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return os.path.abspath(p)
    return None


def _collect_envs(cands, only_venv=False):
    seen = {}
    for exe in cands:
        if not exe:
            continue
        exe = os.path.abspath(exe)
        if not (os.path.isfile(exe) and os.access(exe, os.X_OK)):
            continue
        real = os.path.realpath(exe)
        info = probe_python(exe)
        if info is None:
            continue
        if only_venv and not info["is_virtualenv"]:
            continue
        key = (real, os.path.realpath(info.get("prefix") or ""))
        rec = _env_record(exe, info)
        if key not in seen or exe < seen[key]["executable"]:
            seen[key] = rec
    envs = list(seen.values())
    envs.sort(key=lambda r: r["executable"])
    envs.sort(key=lambda r: _version_key(r["version"]), reverse=True)
    return envs


def virtualenv_candidates(path=None, project=None):
    cands = []
    if path is not None:
        if not os.path.isdir(path):
            raise SithError("directory not found: %s" % path)
        try:
            for n in sorted(os.listdir(path)):
                d = os.path.join(path, n)
                if os.path.isdir(d):
                    cands.append(_venv_python(d))
        except OSError:
            pass
    home = os.path.expanduser("~/.virtualenvs")
    if os.path.isdir(home):
        try:
            for n in sorted(os.listdir(home)):
                d = os.path.join(home, n)
                if os.path.isdir(d):
                    cands.append(_venv_python(d))
        except OSError:
            pass
    bases = [os.getcwd()]
    if project:
        bases.append(os.path.abspath(project))
    for b in bases:
        for n in (".venv", "venv"):
            d = os.path.join(b, n)
            if os.path.isdir(d):
                cands.append(_venv_python(d))
    return [c for c in cands if c]


def env_list(project=None):
    import shutil
    cands = [sys.executable]
    names = re.compile(r"^python(\d+(\.\d+)?)?(\.exe)?$")
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d or not os.path.isdir(d):
            continue
        try:
            entries = sorted(os.listdir(d))
        except OSError:
            continue
        for n in entries:
            if names.match(n):
                cands.append(os.path.join(d, n))
    try:
        cands.extend(virtualenv_candidates(None, project))
    except SithError:
        pass
    w = shutil.which("python3")
    if w:
        cands.append(w)
    return _collect_envs(cands)


def resolve_executable(exe):
    import shutil
    if os.sep in exe or (os.altsep and os.altsep in exe):
        p = os.path.abspath(os.path.expanduser(exe))
        if os.path.isdir(p):
            vp = _venv_python(p)
            if vp:
                return vp
        return p if os.path.isfile(p) else None
    w = shutil.which(exe)
    if w:
        return os.path.abspath(w)
    p = os.path.abspath(exe)
    return p if os.path.isfile(p) else None


def env_info(exe=None):
    if not exe:
        exe = CONFIG.get("environment_path") or "python3"
        if exe != "python3" and CONFIG.get("config_root") and not os.path.isabs(exe) \
                and (os.sep in exe):
            exe = os.path.join(CONFIG["config_root"], exe)
    p = resolve_executable(exe)
    if p is None or not os.access(p, os.X_OK):
        raise SithError("python executable not found: %s" % exe)
    info = probe_python(p)
    if info is None:
        raise SithError("not a valid python executable: %s" % exe)
    return _env_record(p, info, detail=True)


# ---------------------------------------------------------------------------
# project init
# ---------------------------------------------------------------------------

def project_init(d, opts):
    d = os.path.abspath(d or os.getcwd())
    if not os.path.isdir(d):
        raise SithError("directory not found: %s" % d)
    sd = os.path.join(d, ".sith")
    f = os.path.join(sd, "project.json")
    cfg = {"environment_path": "", "sys_path": [], "added_sys_path": [],
           "smart_sys_path": True}
    if os.path.isfile(f):
        try:
            with open(f, "r", encoding="utf-8") as fh:
                old = json.load(fh)
        except Exception:
            raise SithError("existing project config is invalid: %s" % f)
        if not isinstance(old, dict):
            raise SithError("existing project config is invalid: %s" % f)
        cfg.update(old)
    if "environment" in opts:
        cfg["environment_path"] = opts["environment"]
    if "sys_path" in opts:
        cfg["sys_path"] = _path_list(opts["sys_path"])
    if "added_sys_path" in opts:
        cfg["added_sys_path"] = _path_list(opts["added_sys_path"])
    if "smart_sys_path" in opts:
        cfg["smart_sys_path"] = opts["smart_sys_path"]
    try:
        os.makedirs(sd, exist_ok=True)
        with open(f, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2)
            fh.write("\n")
    except OSError as e:
        raise SithError("cannot write project config: %s" % e)
    return cfg


# ---------------------------------------------------------------------------
# context
# ---------------------------------------------------------------------------

def context_cmd(path, line, col, root=None):
    source = read_source(path)
    lines = source.split("\n")
    check_position(lines, line, col)
    tree = tolerant_parse(source)
    ctx = ModuleContext(path, tree, is_main=True, source=source)
    engine = Engine(path, line, root)
    engine.register_module(ctx)
    scope = find_scope_chain(tree, ctx, line, col, lines, engine)
    out = []
    s = scope
    while s is not None and s.parent is not None:
        n = s.node
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.append({"name": n.name,
                        "type": "class" if isinstance(n, ast.ClassDef) else "function",
                        "line": n.lineno, "column": n.col_offset})
        s = s.parent
    out.reverse()
    return out


def _emit(payload):
    sys.stdout.write(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


def _err(msg):
    sys.stderr.write("error: %s\n" % msg)
    return 1


def main(argv):
    fuzzy = False
    follow = False
    all_scopes = False
    scope_mode = "file"
    project = None
    args = []
    opts = {}
    setting_items = []
    interpreter = False
    namespaces_path = None
    i = 0
    valued = ("--new-name", "--name", "--until", "--namespaces", "--setting",
              "--environment", "--sys-path", "--added-sys-path", "--path")
    while i < len(argv):
        a = argv[i]
        key = None
        for flag in valued:
            val = None
            if a == flag:
                if i + 1 >= len(argv):
                    return _err("%s requires a value" % flag)
                val = argv[i + 1]
                i += 1
            elif a.startswith(flag + "="):
                val = a.split("=", 1)[1]
            if val is not None:
                key = flag
                if flag == "--setting":
                    setting_items.append(val)
                elif flag == "--namespaces":
                    namespaces_path = val
                else:
                    opts[flag[2:].replace("-", "_")] = val
                break
        if key is not None:
            pass
        elif a == "--interpreter":
            interpreter = True
        elif a == "--smart-sys-path":
            opts["smart_sys_path"] = True
        elif a == "--no-smart-sys-path":
            opts["smart_sys_path"] = False
        elif a == "--diff":
            opts["diff"] = True
        elif a == "--fuzzy":
            fuzzy = True
        elif a == "--follow-imports":
            follow = True
        elif a == "--all-scopes":
            all_scopes = True
        elif a == "--scope" and i + 1 < len(argv):
            scope_mode = argv[i + 1]
            i += 1
        elif a.startswith("--scope="):
            scope_mode = a.split("=", 1)[1]
        elif a == "--project" and i + 1 < len(argv):
            project = argv[i + 1]
            i += 1
        elif a.startswith("--project="):
            project = a.split("=", 1)[1]
        else:
            args.append(a)
        i += 1
    if scope_mode not in ("file", "project"):
        return _err("--scope must be 'file' or 'project'")
    if namespaces_path is not None and not interpreter:
        return _err("--namespaces requires --interpreter")
    try:
        cli_settings = parse_settings(setting_items)
    except SithError as e:
        return _err(e)
    cmd0 = args[0] if args else None
    # determine project root for config loading
    if project is not None:
        root = project
    elif cmd0 in ("env", "project"):
        root = os.getcwd()
        if cmd0 == "project" and len(args) > 2:
            root = args[2]
    elif len(args) >= 2 and cmd0 != "search":
        root = os.path.dirname(os.path.abspath(args[1]))
    else:
        root = os.getcwd()
    apply_config(root, cli_settings)
    if namespaces_path is not None:
        try:
            CONFIG["namespaces"] = load_namespaces(namespaces_path)
        except SithError as e:
            return _err(e)
    if cmd0 == "env":
        try:
            if len(args) == 2 and args[1] == "list":
                return _emit({"environments": env_list(project)})
            if len(args) == 2 and args[1] == "find-virtualenvs":
                cands = virtualenv_candidates(opts.get("path"), project)
                return _emit({"environments": _collect_envs(cands, only_venv=True)})
            if len(args) in (2, 3) and args[1] == "info":
                return _emit(env_info(args[2] if len(args) == 3 else None))
        except SithError as e:
            return _err(e)
        sys.stderr.write(USAGE)
        return 1
    if cmd0 == "project":
        if len(args) not in (2, 3) or args[1] != "init":
            sys.stderr.write(USAGE)
            return 1
        if "smart_sys_path" in cli_settings and "smart_sys_path" not in opts:
            opts["smart_sys_path"] = cli_settings["smart_sys_path"]
        try:
            cfg = project_init(args[2] if len(args) == 3 else None, opts)
        except SithError as e:
            return _err(e)
        return _emit(cfg)
    if cmd0 == "context":
        if len(args) != 4:
            sys.stderr.write(USAGE)
            return 1
        try:
            line, col = int(args[2]), int(args[3])
        except ValueError:
            return _err("line and col must be integers")
        try:
            if project is not None and not os.path.isdir(project):
                raise SithError("project directory not found: %s" % project)
            return _emit({"context": context_cmd(args[1], line, col, project)})
        except SithError as e:
            return _err(e)
    if args and args[0] in REFACTOR_CMDS:
        return refactor_main(args[0], args, opts, project)
    if args and args[0] == "errors":
        if len(args) != 2:
            sys.stderr.write(USAGE)
            return 1
        try:
            payload = {"errors": errors_cmd(args[1])}
        except SithError as e:
            sys.stderr.write("error: %s\n" % e)
            return 1
        sys.stdout.write(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n")
        return 0
    if args and args[0] in ("search", "names"):
        if len(args) != 2:
            sys.stderr.write(USAGE)
            return 1
        try:
            if args[0] == "search":
                if project is not None and not os.path.isdir(project):
                    raise SithError("project directory not found: %s" % project)
                payload = {"results": search(args[1], project)}
            else:
                payload = {"names": names_cmd(args[1], all_scopes, project)}
        except SithError as e:
            sys.stderr.write("error: %s\n" % e)
            return 1
        sys.stdout.write(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n")
        sys.stdout.flush()
        return 0
    if len(args) != 4 or args[0] not in ("complete", "infer", "goto", "signatures",
                                         "references"):
        sys.stderr.write(USAGE)
        return 1
    cmd, path, line_s, col_s = args
    try:
        line = int(line_s)
        col = int(col_s)
    except ValueError:
        sys.stderr.write("error: line and col must be integers\n")
        return 1
    try:
        if cmd == "complete":
            payload = {"completions": complete(path, line, col, fuzzy, project)}
        elif cmd == "signatures":
            payload = {"signatures": signatures(path, line, col, project)}
        elif cmd == "references":
            payload = {"references": references(path, line, col, scope_mode, project)}
        else:
            payload = {"definitions": analyze(path, line, col, cmd, project, follow)}
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    out = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    sys.stdout.write(out + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.setrecursionlimit(10000)
    sys.exit(main(sys.argv[1:]))
