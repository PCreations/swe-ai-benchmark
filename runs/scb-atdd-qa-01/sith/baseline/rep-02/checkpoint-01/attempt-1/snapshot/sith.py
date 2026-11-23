#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool.

Usage:
    python sith.py complete <file> <line> <col> [--fuzzy]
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
import sys
import types

# Keep the tool's own directory from shadowing modules during dynamic imports.
_SELF_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path[:] = [p for p in sys.path
               if p not in ("", ".") and os.path.abspath(p) != _SELF_DIR]

KEYWORDS = sorted(k for k in keyword.kwlist if not k.startswith("_"))
KEYWORD_SET = set(KEYWORDS)


class SithError(Exception):
    pass


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

class Val(object):
    kind = None

    def type_name(self):
        return ""


class PyVal(Val):
    """A real Python object obtained by introspection."""

    def __init__(self, obj):
        self.obj = obj
        try:
            if inspect.ismodule(obj):
                self.kind = "module"
            elif inspect.isclass(obj):
                self.kind = "class"
            elif callable(obj):
                self.kind = "function"
            else:
                self.kind = "instance"
        except Exception:
            self.kind = "instance"

    def type_name(self):
        if self.kind == "class":
            return getattr(self.obj, "__name__", "")
        return type(self.obj).__name__


class UnknownModule(Val):
    kind = "module"

    def __init__(self, name):
        self.name = name


class AstModule(Val):
    kind = "module"

    def __init__(self, ctx):
        self.ctx = ctx


class AstClass(Val):
    kind = "class"

    def __init__(self, node, scope):
        self.node = node
        self.scope = scope  # defining scope

    def type_name(self):
        return self.node.name


class AstFunc(Val):
    kind = "function"

    def __init__(self, node, scope):
        self.node = node
        self.scope = scope


class Instance(Val):
    kind = "instance"

    def __init__(self, cls):
        self.cls = cls  # AstClass or PyVal(class)

    def type_name(self):
        return self.cls.type_name()


def py_instance(tp):
    return Instance(PyVal(tp))


def same_type(a, b):
    if not isinstance(a, Instance) or not isinstance(b, Instance):
        return False
    ca, cb = a.cls, b.cls
    if isinstance(ca, PyVal) and isinstance(cb, PyVal):
        return ca.obj is cb.obj
    if isinstance(ca, AstClass) and isinstance(cb, AstClass):
        return ca.node is cb.node
    return False


# ---------------------------------------------------------------------------
# Scopes and bindings
# ---------------------------------------------------------------------------

class Binding(object):
    __slots__ = ("name", "line", "kind", "data", "scope")

    def __init__(self, name, line, kind, data, scope):
        self.name = name
        self.line = line
        self.kind = kind
        self.data = data
        self.scope = scope


FUNC_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)


class Scope(object):
    def __init__(self, an, node, parent, ctx):
        self.an = an
        self.node = node
        self.parent = parent
        self.ctx = ctx
        self._bindings = None
        self._index = None
        if isinstance(node, ast.ClassDef):
            self.kind = "class"
        elif isinstance(node, FUNC_TYPES) or isinstance(node, ast.Lambda):
            self.kind = "function"
        else:
            self.kind = "module"

    def bindings(self):
        if self._bindings is None:
            self._bindings = []
            self._index = {}
            try:
                self._collect_all()
            except RecursionError:
                pass
            for b in self._bindings:
                self._index.setdefault(b.name, []).append(b)
        return self._bindings

    def find(self, name, line=None):
        self.bindings()
        res = None
        for b in self._index.get(name, ()):
            if line is None or b.line <= line:
                res = b
        return res

    def add(self, name, line, kind, data):
        self._bindings.append(Binding(name, line, kind, data, self))

    def _collect_all(self):
        node = self.node
        if self.kind == "function":
            self._collect_params(node)
            if isinstance(node, ast.Lambda):
                return
        self._collect(getattr(node, "body", []))

    def _collect_params(self, node):
        a = node.args
        posonly = list(getattr(a, "posonlyargs", []))
        positional = posonly + list(a.args)
        defaults = [None] * (len(positional) - len(a.defaults)) + list(a.defaults)
        for i, arg in enumerate(positional):
            self.add(arg.arg, 0, "param", (node, arg, i, "arg", defaults[i]))
        if a.vararg:
            self.add(a.vararg.arg, 0, "param", (node, a.vararg, -1, "vararg", None))
        for arg, d in zip(a.kwonlyargs, a.kw_defaults):
            self.add(arg.arg, 0, "param", (node, arg, -1, "kwonly", d))
        if a.kwarg:
            self.add(a.kwarg.arg, 0, "param", (node, a.kwarg, -1, "kwarg", None))

    def _add_target(self, target, line, kind, value, path=()):
        if isinstance(target, ast.Name):
            self.add(target.id, line, kind, (value, path))
        elif isinstance(target, (ast.Tuple, ast.List)):
            for i, elt in enumerate(target.elts):
                if isinstance(elt, ast.Starred):
                    self._add_target(elt.value, line, "statement", None)
                else:
                    self._add_target(elt, line, kind, value, path + (i,))
        elif isinstance(target, ast.Starred):
            self._add_target(target.value, line, "statement", None)

    def _walrus(self, node):
        for sub in _walk_no_scopes(node):
            if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                self.add(sub.target.id, sub.lineno, "assign", (sub.value, ()))

    def _collect(self, stmts):
        for s in stmts:
            line = s.lineno
            if isinstance(s, FUNC_TYPES):
                self.add(s.name, line, "def", s)
            elif isinstance(s, ast.ClassDef):
                self.add(s.name, line, "class", s)
            elif isinstance(s, ast.Import):
                for alias in s.names:
                    name = alias.asname or alias.name.split(".")[0]
                    self.add(name, line, "import", alias)
            elif isinstance(s, ast.ImportFrom):
                for alias in s.names:
                    if alias.name == "*":
                        mod = self.an.resolve_module(s.module or "", s.level, self.ctx)
                        if mod is not None:
                            for n in self.an.star_names(mod):
                                self.add(n, line, "star", (mod, n))
                    else:
                        self.add(alias.asname or alias.name, line, "importfrom", (s, alias))
            elif isinstance(s, ast.Assign):
                self._walrus(s.value)
                for t in s.targets:
                    self._add_target(t, line, "assign", s.value)
            elif isinstance(s, ast.AnnAssign):
                if s.value is not None:
                    self._walrus(s.value)
                if isinstance(s.target, ast.Name):
                    self.add(s.target.id, line, "annassign", (s.annotation, s.value))
            elif isinstance(s, ast.AugAssign):
                if isinstance(s.target, ast.Name) and self.find(s.target.id) is None:
                    self.add(s.target.id, line, "statement", None)
            elif isinstance(s, (ast.For, ast.AsyncFor)):
                self._walrus(s.iter)
                self._add_target(s.target, line, "statement", None)
                self._collect(s.body)
                self._collect(s.orelse)
            elif isinstance(s, (ast.While, ast.If)):
                self._walrus(s.test)
                self._collect(s.body)
                self._collect(s.orelse)
            elif isinstance(s, (ast.With, ast.AsyncWith)):
                for item in s.items:
                    self._walrus(item.context_expr)
                    if item.optional_vars is not None:
                        self._add_target(item.optional_vars, line, "statement", None)
                self._collect(s.body)
            elif isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
                self._collect(s.body)
                for h in s.handlers:
                    if h.name:
                        self.add(h.name, h.lineno, "except", h.type)
                    self._collect(h.body)
                self._collect(s.orelse)
                self._collect(s.finalbody)
            elif type(s).__name__ == "Match":
                for case in s.cases:
                    for sub in ast.walk(case.pattern):
                        n = getattr(sub, "name", None)
                        if isinstance(n, str):
                            self.add(n, case.pattern.lineno, "statement", None)
                    self._collect(case.body)
            elif isinstance(s, (ast.Global, ast.Nonlocal)):
                pass
            else:
                self._walrus(s)


def _walk_no_scopes(node):
    stack = [node]
    while stack:
        n = stack.pop()
        yield n
        for child in ast.iter_child_nodes(n):
            if isinstance(child, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef,
                                  ast.ClassDef, ast.ListComp, ast.SetComp,
                                  ast.DictComp, ast.GeneratorExp)):
                continue
            stack.append(child)


class ModuleCtx(object):
    def __init__(self, an, path, tree, root, pkg_dir=None):
        self.path = path
        self.tree = tree
        self.root = root
        self.dir = os.path.dirname(path) if path else pkg_dir
        self.pkg_dir = pkg_dir  # set if this module is a package
        self.scope = Scope(an, tree, None, self) if tree is not None else None


# ---------------------------------------------------------------------------
# Robust parsing
# ---------------------------------------------------------------------------

def _indent_of(text):
    return text[:len(text) - len(text.lstrip())]


def _next_nonblank(work, idx):
    for j in range(idx + 1, len(work)):
        t = work[j]
        if t.strip() and not t.strip().startswith("#"):
            return j
    return None


def _replacement(work, idx, orig):
    text = work[idx]
    indent = _indent_of(text)
    nxt = _next_nonblank(work, idx)
    opens_block = nxt is not None and len(_indent_of(work[nxt])) > len(indent)
    if opens_block:
        stripped = orig.strip()
        import re
        m = re.match(r"(?:async\s+)?def\s+([A-Za-z_]\w*)", stripped)
        if m:
            return indent + "def %s():" % m.group(1)
        m = re.match(r"class\s+([A-Za-z_]\w*)", stripped)
        if m:
            return indent + "class %s:" % m.group(1)
        return indent + "if 1:"
    return indent + "pass"


def robust_parse(source, cursor_line=None):
    try:
        return ast.parse(source)
    except (SyntaxError, ValueError):
        pass
    orig = source.split("\n")
    work = list(orig)
    modified = set()
    if cursor_line is not None and 1 <= cursor_line <= len(work):
        idx = cursor_line - 1
        if work[idx].strip():
            work[idx] = _replacement(work, idx, orig[idx])
            modified.add(idx)
    last_err = None
    for _ in range(3 * len(work) + 20):
        try:
            return ast.parse("\n".join(work))
        except (SyntaxError, ValueError) as e:
            ln = getattr(e, "lineno", None) or len(work)
            idx = min(max(ln - 1, 0), len(work) - 1)
            # move to a non-blank line
            while idx > 0 and not work[idx].strip():
                idx -= 1
            msg = str(getattr(e, "msg", ""))
            if "expected an indented block" in msg:
                # find the header line and append a body to it
                j = idx
                while j >= 0 and not work[j].rstrip().endswith(":"):
                    j -= 1
                if j >= 0 and (j, "body") not in modified:
                    work[j] = work[j].rstrip() + " pass"
                    modified.add((j, "body"))
                    continue
            if idx in modified or last_err == ln:
                # walk back to the nearest unmodified non-blank line
                j = idx - 1
                while j >= 0 and (j in modified or not work[j].strip()
                                  or work[j].strip().startswith("#")):
                    j -= 1
                if j < 0:
                    # give up on everything after idx
                    for k in range(idx, len(work)):
                        work[k] = ""
                    continue
                work[j] = _replacement(work, j, orig[j])
                modified.add(j)
            else:
                work[idx] = _replacement(work, idx, orig[idx])
                modified.add(idx)
            last_err = ln
    try:
        return ast.parse("")
    except Exception:
        return ast.Module(body=[], type_ignores=[])


# ---------------------------------------------------------------------------
# Analyzer
# ---------------------------------------------------------------------------

def _is_ident_char(c):
    return c == "_" or c.isalnum() or (ord(c) > 127 and ("a" + c).isidentifier())


class Analyzer(object):
    def __init__(self, root):
        self.root = root
        self.module_cache = {}
        self.local_cache = {}
        self.scope_cache = {}
        self.class_cache = {}
        self.binding_cache = {}
        self.in_progress = set()
        self.loading = set()

    # -- module resolution -------------------------------------------------

    def _load_local(self, path, pkg_dir=None):
        key = (path, pkg_dir)
        if key in self.local_cache:
            return self.local_cache[key]
        tree = None
        if path:
            try:
                with open(path, "rb") as f:
                    src = f.read().decode("utf-8", errors="replace")
                tree = robust_parse(src.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿"))
            except Exception:
                tree = ast.Module(body=[], type_ignores=[])
        else:
            tree = ast.Module(body=[], type_ignores=[])
        val = AstModule(ModuleCtx(self, path, tree, self.root, pkg_dir))
        self.local_cache[key] = val
        return val

    def _find_local(self, base, parts):
        cur = base
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            pdir = os.path.join(cur, part)
            if last:
                f = pdir + ".py"
                if os.path.isfile(f):
                    return self._load_local(f)
                init = os.path.join(pdir, "__init__.py")
                if os.path.isfile(init):
                    return self._load_local(init, pdir)
                if os.path.isdir(pdir) and part.isidentifier():
                    return self._load_local(None, pdir)
                return None
            if not os.path.isdir(pdir):
                return None
            cur = pdir
        return None

    def resolve_module(self, name, level=0, ctx=None):
        if level:
            base = ctx.dir if ctx is not None and ctx.dir else self.root
            for _ in range(level - 1):
                base = os.path.dirname(base)
            if not name:
                init = os.path.join(base, "__init__.py")
                if os.path.isfile(init):
                    return self._load_local(init, base)
                return self._load_local(None, base)
            return self._find_local(base, name.split("."))
        if not name:
            return None
        local = self._find_local(self.root, name.split("."))
        if local is not None:
            return local
        return self._import_real(name)

    def _import_real(self, name):
        if name in self.module_cache:
            return self.module_cache[name]
        val = None
        try:
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                mod = importlib.import_module(name)
            val = PyVal(mod)
        except BaseException:
            val = None
        self.module_cache[name] = val
        return val

    def star_names(self, mod):
        if isinstance(mod, PyVal):
            allv = getattr(mod.obj, "__all__", None)
            if isinstance(allv, (list, tuple)):
                return [n for n in allv if isinstance(n, str)]
            return [n for n in _safe_dir(mod.obj) if not n.startswith("_")]
        if isinstance(mod, AstModule):
            ctx = mod.ctx
            if ctx.scope is None or id(ctx) in self.loading:
                return []
            self.loading.add(id(ctx))
            try:
                b = ctx.scope.find("__all__")
                if b is not None and b.kind == "assign":
                    value, path = b.data
                    if not path and isinstance(value, (ast.List, ast.Tuple)):
                        return [e.value for e in value.elts
                                if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                seen = []
                for b in ctx.scope.bindings():
                    if not b.name.startswith("_") and b.name not in seen:
                        seen.append(b.name)
                return seen
            finally:
                self.loading.discard(id(ctx))
        return []

    # -- scopes --------------------------------------------------------------

    def get_scope(self, node, parent, ctx):
        key = id(node)
        s = self.scope_cache.get(key)
        if s is None:
            s = Scope(self, node, parent, ctx)
            self.scope_cache[key] = s
        return s

    def class_val(self, node, scope):
        key = id(node)
        v = self.class_cache.get(key)
        if v is None:
            v = AstClass(node, scope)
            self.class_cache[key] = v
        return v

    def lookup(self, scope, name, line, filter_outer=False):
        s = scope
        first = True
        while s is not None:
            if first or s.kind != "class":
                b = s.find(name, line if (first or filter_outer) else None)
                if b is not None:
                    return b
            first = False
            s = s.parent
        if name in KEYWORD_SET:
            if name == "None":
                return None
        if hasattr(builtins, name):
            return Binding(name, 0, "builtin", getattr(builtins, name), None)
        return None

    # -- inference -----------------------------------------------------------

    def infer_binding(self, b):
        if b is None:
            return None
        key = id(b)
        if key in self.binding_cache:
            return self.binding_cache[key]
        if key in self.in_progress or len(self.in_progress) > 60:
            return None
        self.in_progress.add(key)
        try:
            v = self._infer_binding(b)
        except RecursionError:
            v = None
        except Exception:
            v = None
        finally:
            self.in_progress.discard(key)
        self.binding_cache[key] = v
        return v

    def _infer_binding(self, b):
        k = b.kind
        sc = b.scope
        if k == "builtin":
            return PyVal(b.data)
        if k == "py":
            return PyVal(b.data)
        if k == "def":
            return AstFunc(b.data, sc)
        if k == "class":
            return self.class_val(b.data, sc)
        if k == "import":
            alias = b.data
            name = alias.name if alias.asname else alias.name.split(".")[0]
            if not alias.asname and "." in alias.name:
                # make sure submodules are imported so attribute access works
                self.resolve_module(alias.name, 0, sc.ctx)
            m = self.resolve_module(name, 0, sc.ctx)
            return m if m is not None else UnknownModule(name)
        if k == "importfrom":
            stmt, alias = b.data
            mod = self.resolve_module(stmt.module or "", stmt.level, sc.ctx)
            v = None
            if mod is not None:
                v = self.get_attr(mod, alias.name)
            if v is None:
                full = ((stmt.module + ".") if stmt.module else "") + alias.name
                v = self.resolve_module(full, stmt.level, sc.ctx)
            return v
        if k == "star":
            mod, name = b.data
            return self.get_attr(mod, name)
        if k == "assign":
            value, path = b.data
            node = value
            for i in path:
                if isinstance(node, (ast.Tuple, ast.List)) and i < len(node.elts) and \
                        not any(isinstance(e, ast.Starred) for e in node.elts):
                    node = node.elts[i]
                else:
                    return None
            return self.infer(node, sc, b.line)
        if k == "annassign":
            ann, value = b.data
            v = None
            if value is not None:
                v = self.infer(value, sc, b.line)
            if v is None:
                v = self.infer_annotation(ann, sc, b.line)
            return v
        if k == "except":
            if b.data is None:
                return None
            c = self.infer(b.data, sc, b.line)
            if c is not None and c.kind == "class":
                return Instance(c)
            return None
        if k == "param":
            return self._infer_param(b)
        return None

    def infer_annotation(self, ann, scope, line):
        if ann is None:
            return None
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value, mode="eval").body
            except SyntaxError:
                return None
        c = self.infer(ann, scope, line)
        if c is not None and c.kind == "class":
            return Instance(c)
        return None

    def _infer_param(self, b):
        func, arg, index, pkind, default = b.data
        fs = b.scope
        outer = fs.parent
        if pkind == "vararg":
            return py_instance(tuple)
        if pkind == "kwarg":
            return py_instance(dict)
        if index == 0 and outer is not None and outer.kind == "class" \
                and isinstance(func, FUNC_TYPES):
            decos = set()
            for d in func.decorator_list:
                if isinstance(d, ast.Name):
                    decos.add(d.id)
                elif isinstance(d, ast.Attribute):
                    decos.add(d.attr)
            cls = self.class_val(outer.node, outer.parent)
            if "staticmethod" in decos:
                pass
            elif "classmethod" in decos:
                return cls
            else:
                return Instance(cls)
        if arg.annotation is not None:
            v = self.infer_annotation(arg.annotation, outer, func.lineno)
            if v is not None:
                return v
        if default is not None:
            v = self.infer(default, outer, func.lineno)
            if v is not None and not (isinstance(v, Instance) and isinstance(v.cls, PyVal)
                                      and v.cls.obj is type(None)):
                return v
        return None

    def infer(self, node, scope, line, depth=0):
        if depth > 40 or node is None:
            return None
        try:
            return self._infer(node, scope, line, depth)
        except RecursionError:
            return None
        except Exception:
            return None

    def _infer(self, node, scope, line, depth):
        d = depth + 1
        if isinstance(node, ast.Constant):
            return py_instance(type(node.value))
        if isinstance(node, ast.JoinedStr):
            return py_instance(str)
        if isinstance(node, (ast.List, ast.ListComp)):
            return py_instance(list)
        if isinstance(node, ast.Tuple):
            return py_instance(tuple)
        if isinstance(node, (ast.Dict, ast.DictComp)):
            return py_instance(dict)
        if isinstance(node, (ast.Set, ast.SetComp)):
            return py_instance(set)
        if isinstance(node, ast.GeneratorExp):
            return py_instance(types.GeneratorType)
        if isinstance(node, ast.Lambda):
            return AstFunc(node, scope)
        if isinstance(node, ast.Name):
            return self.infer_binding(self.lookup(scope, node.id, line))
        if isinstance(node, ast.Attribute):
            v = self.infer(node.value, scope, line, d)
            if v is None:
                return None
            return self.get_attr(v, node.attr)
        if isinstance(node, ast.Call):
            f = self.infer(node.func, scope, line, d)
            if f is None:
                return None
            if f.kind == "class":
                if isinstance(f, PyVal) and f.obj is type:
                    if len(node.args) == 1:
                        v = self.infer(node.args[0], scope, line, d)
                        if isinstance(v, Instance):
                            return v.cls
                    return None
                return Instance(f)
            if isinstance(f, AstFunc):
                return self.infer_return(f, d)
            return None
        if isinstance(node, (ast.Compare,)):
            return py_instance(bool)
        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not):
                return py_instance(bool)
            return self.infer(node.operand, scope, line, d)
        if isinstance(node, ast.BoolOp):
            vals = [self.infer(v, scope, line, d) for v in node.values]
            if vals and all(v is not None for v in vals) and \
                    all(same_type(vals[0], v) for v in vals[1:]):
                return vals[0]
            return None
        if isinstance(node, ast.BinOp):
            l = self.infer(node.left, scope, line, d)
            r = self.infer(node.right, scope, line, d)
            if isinstance(l, Instance) and isinstance(l.cls, PyVal):
                if l.cls.obj is str and isinstance(node.op, ast.Mod):
                    return l
                if isinstance(r, Instance) and isinstance(r.cls, PyVal):
                    a, b = l.cls.obj, r.cls.obj
                    if a is b and a is not bool:
                        if a is int and isinstance(node.op, ast.Div):
                            return py_instance(float)
                        return l
                    nums = {int, float, complex, bool}
                    if a in nums and b in nums:
                        if complex in (a, b):
                            return py_instance(complex)
                        if float in (a, b) or isinstance(node.op, ast.Div):
                            return py_instance(float)
                        return py_instance(int)
                    if a in (list, tuple, str, bytes) and b is int and isinstance(node.op, ast.Mult):
                        return l
                    if b in (list, tuple, str, bytes) and a is int and isinstance(node.op, ast.Mult):
                        return r
            if same_type(l, r):
                return l
            return None
        if isinstance(node, ast.IfExp):
            a = self.infer(node.body, scope, line, d)
            b = self.infer(node.orelse, scope, line, d)
            if same_type(a, b):
                return a
            return None
        if isinstance(node, ast.NamedExpr):
            return self.infer(node.value, scope, line, d)
        if isinstance(node, ast.Subscript):
            v = self.infer(node.value, scope, line, d)
            if isinstance(v, Instance) and isinstance(v.cls, PyVal) and \
                    v.cls.obj in (str, bytes, list, tuple) and isinstance(node.slice, ast.Slice):
                return v
            if isinstance(v, Instance) and isinstance(v.cls, PyVal) and \
                    v.cls.obj in (str, bytes) and not isinstance(node.slice, ast.Slice):
                return v if v.cls.obj is str else py_instance(int)
            return None
        return None

    def infer_return(self, f, depth=0):
        node = f.node
        key = ("ret", id(node))
        if key in self.binding_cache:
            return self.binding_cache[key]
        if key in self.in_progress:
            return None
        self.in_progress.add(key)
        try:
            res = self._infer_return(f, depth)
        except Exception:
            res = None
        finally:
            self.in_progress.discard(key)
        self.binding_cache[key] = res
        return res

    def _infer_return(self, f, depth):
        node = f.node
        if isinstance(node, ast.Lambda):
            fs = self.get_scope(node, f.scope, f.scope.ctx if f.scope else None)
            return self.infer(node.body, fs, node.lineno, depth)
        if node.returns is not None:
            v = self.infer_annotation(node.returns, f.scope, node.lineno)
            if v is not None:
                return v
            if isinstance(node.returns, ast.Constant) and node.returns.value is None:
                return py_instance(type(None))
        fs = self.get_scope(node, f.scope, f.scope.ctx)
        rets = []
        is_gen = False
        for sub in _walk_no_scopes(ast.Module(body=node.body, type_ignores=[])):
            if isinstance(sub, (ast.Yield, ast.YieldFrom)):
                is_gen = True
            elif isinstance(sub, ast.Return):
                rets.append(sub)
        if is_gen:
            return py_instance(types.GeneratorType)
        if isinstance(node, ast.AsyncFunctionDef):
            return py_instance(types.CoroutineType)
        if not rets:
            return py_instance(type(None))
        vals = []
        for r in rets:
            if r.value is None:
                vals.append(py_instance(type(None)))
            else:
                vals.append(self.infer(r.value, fs, r.lineno, depth + 1))
        if all(v is not None for v in vals) and all(same_type(vals[0], v) for v in vals[1:]):
            return vals[0]
        if len(vals) == 1:
            return vals[0]
        return None

    # -- attributes ------------------------------------------------------------

    def class_bases(self, cls):
        res = []
        for base in cls.node.bases:
            v = self.infer(base, cls.scope, cls.node.lineno)
            if v is not None and v.kind == "class":
                res.append(v)
        return res

    def class_members(self, cls, seen=None):
        """Ordered dict name -> Binding for an AstClass, including bases."""
        if seen is None:
            seen = set()
        if id(cls.node) in seen:
            return {}
        seen.add(id(cls.node))
        result = {}
        for base in reversed(self.class_bases(cls)):
            if isinstance(base, AstClass):
                result.update(self.class_members(base, seen))
            elif isinstance(base, PyVal) and base.obj is not object:
                for n in _safe_dir(base.obj):
                    try:
                        result[n] = Binding(n, 0, "py", getattr(base.obj, n), None)
                    except Exception:
                        pass
        cs = self.get_scope(cls.node, cls.scope, cls.scope.ctx)
        for b in cs.bindings():
            result[b.name] = b
        return result

    def init_attrs(self, cls, seen=None):
        if seen is None:
            seen = set()
        if id(cls.node) in seen:
            return {}
        seen.add(id(cls.node))
        result = {}
        for base in reversed(self.class_bases(cls)):
            if isinstance(base, AstClass):
                result.update(self.init_attrs(base, seen))
        cs = self.get_scope(cls.node, cls.scope, cls.scope.ctx)
        init = None
        for s in cls.node.body:
            if isinstance(s, FUNC_TYPES) and s.name == "__init__":
                init = s
        if init is None:
            return result
        args = list(getattr(init.args, "posonlyargs", [])) + list(init.args.args)
        if not args:
            return result
        selfname = args[0].arg
        fs = self.get_scope(init, cs, cs.ctx)

        def is_self_attr(t):
            return isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                and t.value.id == selfname

        def add_target(t, value, line, path=()):
            if is_self_attr(t):
                result[t.attr] = Binding(t.attr, line, "assign" if value is not None else "statement",
                                         (value, path), fs)
            elif isinstance(t, (ast.Tuple, ast.List)):
                for i, e in enumerate(t.elts):
                    add_target(e, value, line, path + (i,))

        for sub in _walk_no_scopes(ast.Module(body=init.body, type_ignores=[])):
            if isinstance(sub, ast.Assign):
                for t in sub.targets:
                    add_target(t, sub.value, sub.lineno)
            elif isinstance(sub, ast.AnnAssign) and is_self_attr(sub.target):
                result[sub.target.attr] = Binding(sub.target.attr, sub.lineno, "annassign",
                                                  (sub.annotation, sub.value), fs)
            elif isinstance(sub, (ast.AugAssign, ast.For, ast.AsyncFor)):
                t = sub.target
                if is_self_attr(t) and t.attr not in result:
                    result[t.attr] = Binding(t.attr, sub.lineno, "statement", None, fs)
            elif isinstance(sub, (ast.With, ast.AsyncWith)):
                for item in sub.items:
                    if is_self_attr(item.optional_vars):
                        t = item.optional_vars
                        result[t.attr] = Binding(t.attr, sub.lineno, "statement", None, fs)
        return result

    def instance_members(self, cls):
        members = dict(self.class_members(cls))
        for name, b in self.init_attrs(cls).items():
            old = members.get(name)
            if old is not None and old.kind in ("def", "class"):
                continue
            members[name] = b
        return members

    def get_attr(self, val, name):
        try:
            return self._get_attr(val, name)
        except Exception:
            return None

    def _get_attr(self, val, name):
        if isinstance(val, PyVal):
            obj = val.obj
            if val.kind == "module":
                try:
                    return PyVal(getattr(obj, name))
                except AttributeError:
                    return self._import_real(obj.__name__ + "." + name)
            return PyVal(getattr(obj, name))
        if isinstance(val, AstModule):
            ctx = val.ctx
            if ctx.scope is not None:
                b = ctx.scope.find(name)
                if b is not None:
                    return self.infer_binding(b)
            if ctx.pkg_dir:
                return self._find_local(ctx.pkg_dir, [name])
            return None
        if isinstance(val, AstClass):
            b = self.class_members(val).get(name)
            return self.infer_binding(b) if b is not None else None
        if isinstance(val, Instance):
            if isinstance(val.cls, AstClass):
                b = self.instance_members(val.cls).get(name)
                return self.infer_binding(b) if b is not None else None
            if isinstance(val.cls, PyVal):
                return PyVal(getattr(val.cls.obj, name))
        if isinstance(val, AstFunc):
            return PyVal(getattr(types.FunctionType, name))
        return None

    def attr_entries(self, val):
        """Return list of (name, type, description)."""
        out = []
        if isinstance(val, PyVal):
            obj = val.obj
            names = _safe_dir(obj)
            if val.kind == "module":
                names = [n for n in names if not n.startswith("_")]
            for n in names:
                out.append((n,) + self.describe_py(obj, n))
        elif isinstance(val, AstModule):
            ctx = val.ctx
            seen = {}
            if ctx.scope is not None:
                for b in ctx.scope.bindings():
                    if not b.name.startswith("_"):
                        seen[b.name] = b
            for n, b in seen.items():
                out.append((n,) + self.describe_binding(b))
        elif isinstance(val, AstClass):
            for n, b in self.class_members(val).items():
                out.append((n,) + self.describe_binding(b))
        elif isinstance(val, Instance):
            if isinstance(val.cls, AstClass):
                for n, b in self.instance_members(val.cls).items():
                    out.append((n,) + self.describe_binding(b))
            elif isinstance(val.cls, PyVal):
                obj = val.cls.obj
                for n in _safe_dir(obj):
                    out.append((n,) + self.describe_py(obj, n))
        elif isinstance(val, AstFunc):
            for n in _safe_dir(types.FunctionType):
                out.append((n,) + self.describe_py(types.FunctionType, n))
        return out

    # -- descriptions -------------------------------------------------------

    def describe_py(self, obj, name):
        try:
            v = PyVal(getattr(obj, name))
        except Exception:
            return ("statement", "statement")
        return describe_val(name, v)

    def describe_binding(self, b):
        name = b.name
        if b.kind == "param":
            return ("param", "param %s" % name)
        if b.kind == "def":
            return ("function", "def %s(...)" % name)
        if b.kind == "class":
            return ("class", "class %s" % name)
        if b.kind == "import":
            return ("module", "module %s" % name)
        v = self.infer_binding(b)
        return describe_val(name, v)


def describe_val(name, v):
    if v is None:
        return ("statement", "statement")
    if v.kind == "module":
        return ("module", "module %s" % name)
    if v.kind == "class":
        return ("class", "class %s" % name)
    if v.kind == "function":
        return ("function", "def %s(...)" % name)
    if v.kind == "instance":
        tn = v.type_name()
        if tn:
            return ("instance", "instance of %s" % tn)
    return ("statement", "statement")


def _safe_dir(obj):
    try:
        return [n for n in dir(obj) if isinstance(n, str)]
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Cursor context
# ---------------------------------------------------------------------------

def in_string_or_comment(before):
    i = 0
    n = len(before)
    quote = None
    while i < n:
        c = before[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if before.startswith(quote, i):
                i += len(quote)
                quote = None
                continue
            i += 1
            continue
        if c == "#":
            return True
        if c in "\"'":
            if before.startswith(c * 3, i):
                quote = c * 3
                i += 3
            else:
                quote = c
                i += 1
            continue
        i += 1
    return quote is not None


def _match_string_start(s, q):
    ch = s[q]
    if q >= 2 and s[q - 2:q + 1] == ch * 3:
        k = s.rfind(ch * 3, 0, q - 2)
        return k if k >= 0 else None
    k = q - 1
    while k >= 0:
        if s[k] == ch:
            bs = 0
            m = k - 1
            while m >= 0 and s[m] == "\\":
                bs += 1
                m -= 1
            if bs % 2 == 0:
                return k
        k -= 1
    return None


def _match_open(s, close_idx):
    pairs = {")": "(", "]": "[", "}": "{"}
    stack = []
    k = close_idx
    while k >= 0:
        c = s[k]
        if c in pairs:
            stack.append(pairs[c])
        elif c in "([{":
            if not stack or stack[-1] != c:
                return None
            stack.pop()
            if not stack:
                return k
        elif c in "\"'":
            st = _match_string_start(s, k)
            if st is None:
                return None
            k = st
        k -= 1
    return None


def scan_receiver(s, end):
    """Return start index of the primary expression ending at s[end]."""
    j = end
    while j > 0:
        c = s[j - 1]
        if _is_ident_char(c):
            while j > 0 and _is_ident_char(s[j - 1]):
                j -= 1
        elif c in ")]}":
            k = _match_open(s, j - 1)
            if k is None:
                return None
            j = k
            if c in ")]" and j > 0 and (_is_ident_char(s[j - 1]) or s[j - 1] in ")]}\"'"):
                continue
        elif c in "\"'":
            k = _match_string_start(s, j - 1)
            if k is None:
                return None
            j = k
            while j > 0 and s[j - 1] in "rRbBfFuU":
                j -= 1
        else:
            break
        while j > 0 and s[j - 1] in " \t":
            j -= 1
        if j > 0 and s[j - 1] == ".":
            j -= 1
            while j > 0 and s[j - 1] in " \t":
                j -= 1
            continue
        break
    return j


# ---------------------------------------------------------------------------
# Scope location
# ---------------------------------------------------------------------------

def _scope_children(stmts):
    """Yield def/class nodes in statements (not descending into them)."""
    for s in stmts:
        if isinstance(s, FUNC_TYPES + (ast.ClassDef,)):
            yield s
            continue
        for field in ("body", "orelse", "finalbody"):
            sub = getattr(s, field, None)
            if isinstance(sub, list):
                for x in _scope_children(sub):
                    yield x
        for h in getattr(s, "handlers", []) or []:
            for x in _scope_children(h.body):
                yield x
        for case in getattr(s, "cases", []) or []:
            for x in _scope_children(case.body):
                yield x


def _contains(node, L, col, cur_indent, lines):
    if not node.body:
        return False
    b0 = node.body[0]
    if L < node.lineno:
        return False
    if L == node.lineno:
        # single-line body, e.g. "def f(): return x"
        if not (b0.lineno == L and col >= b0.col_offset):
            return False
    elif L < b0.lineno:
        # between header and body (header continuation or blank lines)
        hdr_end = None
        # only inside if past the header (header lines end before body)
        last_hdr = b0.lineno
        for d in getattr(node, "decorator_list", []):
            pass
        if hdr_end is None and L < last_hdr:
            # Is the line part of the signature? Treat lines with indent > def as inside.
            if cur_indent <= node.col_offset:
                return False
    end = getattr(node, "end_lineno", None) or node.lineno
    if L <= end:
        return True
    # after the end of the node: inside if all lines in between are blank or
    # indented deeper, and the cursor indentation is deeper.
    if cur_indent <= node.col_offset:
        return False
    for k in range(end, L - 1):
        t = lines[k]
        if not t.strip() or t.strip().startswith("#"):
            continue
        if len(_indent_of(t)) <= node.col_offset:
            return False
    return True


def find_scope_chain(an, ctx, L, col, lines):
    line_text = lines[L - 1]
    stripped = line_text.lstrip()
    if stripped.strip():
        cur_indent = len(line_text) - len(stripped)
    else:
        cur_indent = col
    scope = ctx.scope
    node = ctx.tree
    while True:
        found = None
        for child in _scope_children(getattr(node, "body", [])):
            if _contains(child, L, col, cur_indent, lines):
                found = child
        if found is None:
            break
        scope = an.get_scope(found, scope, ctx)
        node = found
    return scope


# ---------------------------------------------------------------------------
# Completion
# ---------------------------------------------------------------------------

def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    n = name.lower()
    p = prefix.lower()
    if not fuzzy:
        return n.startswith(p)
    i = 0
    for ch in n:
        if i < len(p) and ch == p[i]:
            i += 1
    return i == len(p)


def sort_key(item):
    name, is_kw = item[0], item[3]
    if is_kw:
        group = 3
    elif name.startswith("__") and name.endswith("__") and len(name) > 4:
        group = 2
    elif name.startswith("_"):
        group = 1
    else:
        group = 0
    return (group, name.lower(), name)


def complete(path, line, col, fuzzy):
    if not os.path.exists(path) or not os.path.isfile(path):
        raise SithError("file not found or not a regular file: %s" % path)
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise SithError("cannot read file: %s" % e)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SithError("file is not valid UTF-8")
    if text.startswith("﻿"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if line < 1 or line > len(lines):
        raise SithError("line out of range")
    line_text = lines[line - 1]
    if col < 0 or col > len(line_text):
        raise SithError("column out of range")

    before = line_text[:col]
    root = os.path.dirname(os.path.abspath(path))
    an = Analyzer(root)
    tree = robust_parse(text, line)
    ctx = ModuleCtx(an, os.path.abspath(path), tree, root)
    an.local_cache[(os.path.abspath(path), None)] = AstModule(ctx)

    if in_string_or_comment(before) or _in_multiline_string(tree, line, col):
        return []

    i = col
    while i > 0 and _is_ident_char(before[i - 1]):
        i -= 1
    prefix = before[i:]
    if prefix and prefix[0].isdigit():
        return []

    scope = find_scope_chain(an, ctx, line, col, lines)

    j = i
    while j > 0 and before[j - 1] in " \t":
        j -= 1
    results = []  # (name, type, desc, is_kw)
    if j > 0 and before[j - 1] == ".":
        dot = j - 1
        start = scan_receiver(before, dot)
        if start is None:
            return []
        expr_text = before[start:dot].strip()
        if not expr_text or expr_text[0].isdigit() or expr_text.endswith("."):
            return []
        try:
            expr = ast.parse(expr_text, mode="eval").body
        except SyntaxError:
            return []
        val = _infer_receiver(an, expr, scope, line)
        if val is None:
            return []
        seen = set()
        for name, typ, desc in an.attr_entries(val):
            if name in seen or not matches(name, prefix, fuzzy):
                continue
            seen.add(name)
            results.append((name, typ, desc, False))
    else:
        if j > 0 and _is_ident_char(before[j - 1]) and before[j:i].strip() == "" and j != i:
            # e.g. "import os" + space: still plain name completion
            pass
        names = {}
        s = scope
        first = True
        while s is not None:
            if first or s.kind != "class":
                local = {}
                for b in s.bindings():
                    if b.line <= line:
                        local[b.name] = b
                for n, b in local.items():
                    names.setdefault(n, b)
            first = False
            s = s.parent
        for name, b in names.items():
            if name in KEYWORD_SET or not matches(name, prefix, fuzzy):
                continue
            typ, desc = an.describe_binding(b)
            results.append((name, typ, desc, False))
        for name in _safe_dir(builtins):
            if name in names or name in KEYWORD_SET or not matches(name, prefix, fuzzy):
                continue
            typ, desc = an.describe_py(builtins, name)
            results.append((name, typ, desc, False))
        for kw in KEYWORDS:
            if matches(kw, prefix, fuzzy):
                results.append((kw, "keyword", kw, True))

    results.sort(key=sort_key)
    out = []
    plen = len(prefix)
    for name, typ, desc, _ in results:
        out.append({"name": name, "complete": name[plen:], "type": typ,
                    "description": desc})
    return out


def _infer_receiver(an, expr, scope, line):
    if isinstance(expr, ast.Name):
        b = an.lookup(scope, expr.id, line, filter_outer=True)
        return an.infer_binding(b)
    return an.infer(expr, scope, line)


def _in_multiline_string(tree, line, col):
    for node in ast.walk(tree):
        if isinstance(node, (ast.Constant, ast.JoinedStr)) and \
                (isinstance(node, ast.JoinedStr) or isinstance(node.value, (str, bytes))):
            end = getattr(node, "end_lineno", None)
            if end is None or end == node.lineno:
                continue
            if (node.lineno, node.col_offset) < (line, col) < (end, node.end_col_offset):
                return True
    return False


def main(argv):
    if len(argv) < 1 or argv[0] != "complete":
        sys.stderr.write("usage: sith.py complete <file> <line> <col> [--fuzzy]\n")
        return 1
    args = argv[1:]
    fuzzy = False
    pos = []
    for a in args:
        if a == "--fuzzy":
            fuzzy = True
        else:
            pos.append(a)
    if len(pos) != 3:
        sys.stderr.write("usage: sith.py complete <file> <line> <col> [--fuzzy]\n")
        return 1
    try:
        line = int(pos[1])
        col = int(pos[2])
    except ValueError:
        sys.stderr.write("error: line and column must be integers\n")
        return 1
    try:
        comps = complete(pos[0], line, col, fuzzy)
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    data = json.dumps({"completions": comps}, separators=(",", ":"), ensure_ascii=False)
    out = getattr(sys.stdout, "buffer", None)
    if out is not None:
        out.write((data + "\n").encode("utf-8"))
        out.flush()
    else:
        sys.stdout.write(data + "\n")
    return 0


if __name__ == "__main__":
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
    sys.exit(main(sys.argv[1:]))
