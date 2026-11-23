"""sith - a small static Python code intelligence tool.

Usage:
    python sith.py complete <file> <line> <col> [--fuzzy]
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
import re
import shutil
import subprocess
import sys
import types


class UsageError(Exception):
    pass


# ---------------------------------------------------------------------------
# Tolerant parsing
# ---------------------------------------------------------------------------

def _indent_of(line):
    return line[: len(line) - len(line.lstrip(" \t"))]


def _try_parse(lines):
    try:
        return ast.parse("\n".join(lines)), None
    except SyntaxError as e:
        return None, e
    except (ValueError, RecursionError, MemoryError):
        return ast.Module(body=[], type_ignores=[]), None


def parse_tolerant(text):
    """Parse source, blanking out offending lines until it parses."""
    lines = text.split("\n")
    attempts = {}
    first = next((i for i, l in enumerate(lines)
                  if l.strip() and not l.lstrip().startswith("#")), None)
    if first and lines[first][:1] in (" ", "\t") and not lines[first - 1].strip():
        # Uniformly indented source (e.g. an undedented snippet): open a block
        # on the preceding blank line so positions stay unchanged.
        tree, _ = _try_parse(lines)
        if tree is None:
            lines = list(lines)
            lines[first - 1] = "if True:"
    for _ in range(max(200, len(lines) * 3)):
        tree, err = _try_parse(lines)
        if tree is not None:
            return tree
        ln = err.lineno or len(lines)
        if ln > len(lines):
            ln = len(lines)
        if ln < 1:
            ln = 1
        msg = str(err.msg or "")
        if "expected an indented block" in msg:
            m = re.search(r"on line (\d+)", msg)
            h = int(m.group(1)) if m else None
            if h is None:
                h = ln - 1
                while h >= 1 and not lines[h - 1].strip():
                    h -= 1
            if 1 <= h <= len(lines) and attempts.get(("hdr", h), 0) == 0:
                attempts[("hdr", h)] = 1
                code = lines[h - 1]
                if "#" in code:
                    code = code.split("#", 1)[0]
                lines[h - 1] = code.rstrip() + " pass"
                continue
        n = attempts.get(ln, 0)
        attempts[ln] = n + 1
        if n == 0 and lines[ln - 1].strip() and lines[ln - 1].strip() != "pass":
            lines[ln - 1] = _indent_of(lines[ln - 1]) + "pass"
        elif lines[ln - 1] != "":
            lines[ln - 1] = ""
        else:
            # blank the previous non-blank line
            p = ln - 1
            while p >= 1 and not lines[p - 1].strip():
                p -= 1
            if p < 1:
                break
            lines[p - 1] = ""
    return ast.Module(body=[], type_ignores=[])


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

_infer_depth = [0]
MAX_DEPTH = 40


class Value:
    def members(self):
        return {}

    def get_member(self, name):
        return self.members().get(name)


class RealValue(Value):
    def __init__(self, obj):
        self.obj = obj

    def members(self):
        obj = self.obj
        out = {}
        try:
            names = dir(obj)
        except Exception:
            names = []
        is_mod = inspect.ismodule(obj)
        for n in names:
            if is_mod and n.startswith("_"):
                continue
            out[n] = RealMemberDef(n, obj)
        return out


class StaticModule(Value):
    def __init__(self, ctx, pkg_dir=None):
        self.ctx = ctx
        if pkg_dir is None and os.path.basename(ctx.path) == "__init__.py":
            pkg_dir = os.path.dirname(os.path.abspath(ctx.path))
        self.pkg_dir = pkg_dir
        self._busy = False

    def members(self):
        if self._busy:
            return {}
        self._busy = True
        try:
            scope = self.ctx.module_scope
            out = {}
            for d in scope.all_star_members():
                if not d.name.startswith("_"):
                    out[d.name] = d
            for name, defs in scope.defs.items():
                if name.startswith("_") or not defs:
                    continue
                out[name] = defs[-1]
            st = self.stub_module()
            if st is not None:
                for name, defs in st.ctx.module_scope.defs.items():
                    if name.startswith("_") or not defs:
                        continue
                    if defs[-1].kind in ("import", "from") and name in out:
                        continue
                    out[name] = StubbedDef(out[name], defs[-1]) if name in out else defs[-1]
            return out
        finally:
            self._busy = False

    def stub_module(self):
        if "_stub" not in self.__dict__:
            self._stub = None
            try:
                sp = _find_stub(self.ctx.path)
                if sp is not None:
                    self._stub = _load_stub(sp)
            except Exception:
                self._stub = None
        return self._stub

    def dunder_all(self):
        return _module_all(self.ctx.tree)

    def exported(self):
        """Names made visible by `from module import *`."""
        names = self.dunder_all()
        if names is None:
            return self.members()
        if self._busy:
            return {}
        self._busy = True
        try:
            out = {}
            for n in names:
                d = self._lookup(n)
                if d is not None:
                    out[n] = d
            return out
        finally:
            self._busy = False

    def _lookup(self, name):
        d = self._lookup_runtime(name)
        st = self.stub_module()
        if st is not None:
            sd = st.ctx.module_scope.find(name, None)
            if sd is not None and not (d is not None and sd.kind in ("import", "from")):
                return sd if d is None else StubbedDef(d, sd)
        return d

    def _lookup_runtime(self, name):
        d = self.ctx.module_scope.find(name, None)
        if d is None and self.pkg_dir:
            sub = _static_module_at(self.pkg_dir, name)
            if sub is not None:
                d = Def(name, "value", None, None, sub)
        return d

    def get_member(self, name):
        if self._busy:
            return None
        self._busy = True
        try:
            return self._lookup(name)
        finally:
            self._busy = False


def _module_all(tree):
    names = None
    for s in getattr(tree, "body", []):
        tgt = val = None
        if isinstance(s, ast.Assign) and len(s.targets) == 1:
            tgt, val = s.targets[0], s.value
        elif isinstance(s, (ast.AnnAssign, ast.AugAssign)):
            tgt, val = s.target, s.value
        if not (isinstance(tgt, ast.Name) and tgt.id == "__all__"):
            continue
        if not isinstance(val, (ast.List, ast.Tuple)):
            continue
        items = [e.value for e in val.elts
                 if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        if isinstance(s, ast.AugAssign):
            names = (names or []) + items
        else:
            names = items
    return names


class FuncValue(Value):
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope

    def members(self):
        return RealValue(types.FunctionType).members()

    def returns(self):
        node = self.node
        fscope = Scope(node, self.scope, self.scope.ctx)
        rets = []
        has_yield = [False]

        def visit(n):
            for c in ast.iter_child_nodes(n):
                if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                    continue
                if isinstance(c, (ast.Yield, ast.YieldFrom)):
                    has_yield[0] = True
                if isinstance(c, ast.Return):
                    rets.append(c)
                visit(c)

        for st in node.body:
            if isinstance(st, ast.Return):
                rets.append(st)
            visit(st)
        if has_yield[0]:
            return [InstanceValue(RealValue(types.GeneratorType))]
        if isinstance(node, ast.FunctionDef) and node.returns is not None:
            try:
                ann = annotation_values(node.returns, self.scope, _start(node))
            except Exception:
                ann = []
            if ann:
                return ann
        if _is_stub_ctx(self.scope.ctx):
            return []
        out = []
        if not rets or any(r.value is None for r in rets):
            out.append(InstanceValue(RealValue(type(None))))
        for r in rets:
            if r.value is not None:
                out.extend(infer_all(r.value, fscope, _start(r)))
        return out


class ClassValue(Value):
    def __init__(self, node, parent_scope):
        self.node = node
        self.parent_scope = parent_scope
        self.scope = Scope(node, parent_scope, parent_scope.ctx)

    @property
    def name(self):
        return self.node.name

    def bases(self):
        out = []
        pos = (self.node.lineno, self.node.col_offset)
        for b in self.node.bases:
            v = infer(b, self.parent_scope, pos)
            if v is not None:
                out.append(v)
        return out

    def members(self, _seen=None):
        seen = _seen if _seen is not None else set()
        if id(self.node) in seen:
            return {}
        seen.add(id(self.node))
        result = {}
        for b in reversed(self.bases()):
            if isinstance(b, ClassValue):
                result.update(b.members(seen))
            elif isinstance(b, RealValue) and inspect.isclass(b.obj) and b.obj is not object:
                for n, d in b.members().items():
                    if hasattr(object, n) and getattr(b.obj, n, None) is getattr(object, n, None):
                        continue
                    result[n] = d
        for name, defs in self.scope.defs.items():
            if defs:
                result[name] = defs[-1]
        return result

    def instance_attrs(self, _seen=None):
        seen = _seen if _seen is not None else set()
        if id(self.node) in seen:
            return {}
        seen.add(id(self.node))
        result = {}
        for b in reversed(self.bases()):
            if isinstance(b, ClassValue):
                result.update(b.instance_attrs(seen))
        methods = [st for st in self.node.body
                   if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))]
        methods.sort(key=lambda st: st.name != "__init__")
        own = {}
        alts = {}
        alt_src = {}
        for stmt in methods:
            if True:
                init = stmt.name == "__init__"
                params = stmt.args.posonlyargs + stmt.args.args
                if not params:
                    continue
                selfname = params[0].arg
                fscope = Scope(stmt, self.scope, self.scope.ctx)
                for sub in ast.walk(stmt):
                    targets = []
                    value = None
                    if isinstance(sub, ast.Assign):
                        targets = sub.targets
                        value = sub.value
                    elif isinstance(sub, ast.AnnAssign):
                        targets = [sub.target]
                        value = sub.value
                    elif isinstance(sub, ast.AugAssign):
                        targets = [sub.target]
                    for t in targets:
                        for a in _flatten_targets(t):
                            if (isinstance(a, ast.Attribute) and isinstance(a.value, ast.Name)
                                    and a.value.id == selfname):
                                expr = value if (value is not None and a is t) else None
                                prev = own.get(a.attr)
                                if prev is None or (expr is not None and (
                                        init or (prev[1] is None and not prev[0]))):
                                    own[a.attr] = (init, expr)
                                    alt_src[a.attr] = (sub, fscope, expr, a)
                                    d = _mk(a.attr, "assign", sub, fscope, expr, a,
                                            sub.annotation if isinstance(sub, ast.AnnAssign) else None)
                                    d.qual_scope = self.scope
                                    result[a.attr] = d
                                if expr is not None:
                                    alts.setdefault(a.attr, []).append((sub, fscope, expr, a))
        for attr, items in alts.items():
            d = result.get(attr)
            if d is None:
                continue
            extra = []
            for sub, fs, expr, a in items:
                if alt_src.get(attr) is not None and alt_src[attr][0] is sub \
                        and alt_src[attr][3] is a:
                    continue
                ad = _mk(a.attr, "assign", sub, fs, expr, a)
                ad.qual_scope = self.scope
                extra.append(ad)
            if extra:
                d.alt_defs = extra
        return result


class InstanceValue(Value):
    def __init__(self, cls):
        self.cls = cls

    @property
    def type_name(self):
        if isinstance(self.cls, ClassValue):
            return self.cls.name
        return getattr(self.cls.obj, "__name__", "object")

    def members(self):
        if isinstance(self.cls, ClassValue):
            result = self.cls.members()
            for n, d in self.cls.instance_attrs().items():
                if n not in result or result[n].kind == "assign":
                    result[n] = d
            return result
        return self.cls.members()


def _flatten_targets(t):
    if isinstance(t, (ast.Tuple, ast.List)):
        for e in t.elts:
            yield from _flatten_targets(e)
    elif isinstance(t, ast.Starred):
        yield from _flatten_targets(t.value)
    else:
        yield t


def entry_for_value(name, v):
    if isinstance(v, RealValue):
        obj = v.obj
        if inspect.ismodule(obj):
            return "module", "module %s" % name
        if inspect.isclass(obj):
            return "class", "class %s" % name
        if inspect.isroutine(obj) or inspect.ismethoddescriptor(obj) or isinstance(
                obj, (types.BuiltinFunctionType, types.FunctionType, types.MethodType)):
            return "function", "def %s(...)" % name
        return "instance", "instance of %s" % type(obj).__name__
    if isinstance(v, StaticModule):
        return "module", "module %s" % name
    if isinstance(v, ClassValue):
        return "class", "class %s" % name
    if isinstance(v, FuncValue):
        return "function", "def %s(...)" % name
    if isinstance(v, InstanceValue):
        return "instance", "instance of %s" % v.type_name
    return "statement", "statement"


# ---------------------------------------------------------------------------
# Definitions and scopes
# ---------------------------------------------------------------------------

_MISSING = object()


class Def:
    def __init__(self, name, kind, node, scope, extra=None):
        self.name = name
        self.kind = kind
        self.node = node
        self.scope = scope
        self.extra = extra
        self._value = _MISSING
        self._values = _MISSING
        self.name_node = None
        self.annotation = None
        self.qual_scope = None

    @property
    def pos(self):
        if self.kind == "param" or self.node is None:
            return (0, 0)
        return (self.node.lineno, self.node.col_offset)

    def visible_at(self, line, col):
        if self.kind == "param" or self.node is None:
            return True
        n = self.node
        if n.lineno < line:
            return True
        if n.lineno == line and getattr(n, "end_lineno", None) == line and n.end_col_offset <= col:
            return True
        return False

    def value(self):
        vals = self.values()
        return vals[0] if vals else None

    def values(self):
        if self._values is _MISSING:
            self._values = []
            if _infer_depth[0] > MAX_DEPTH:
                self._values = _MISSING
                return []
            _infer_depth[0] += 1
            try:
                res = list(self._compute_all())
                for alt in getattr(self, "alt_defs", ()):
                    res.extend(alt.values())
            except RecursionError:
                res = []
            except Exception:
                res = []
            finally:
                _infer_depth[0] -= 1
            self._values = unique_values(res)
        return self._values

    def _compute_all(self):
        k = self.kind
        if k == "assign":
            if self.annotation is not None:
                ann = annotation_values(self.annotation, self.scope, self.pos)
                if ann:
                    return ann
            if self.extra is not None:
                return infer_all(self.extra, self.scope, self.pos)
            if isinstance(self.node, (ast.For, ast.AsyncFor)) and self.node.target is self.name_node:
                return iter_values(self.node.iter, self.scope, self.pos)
            return []
        if k == "param":
            v = self._compute()
            if v is not None:
                return [v]
            if self.annotation is not None:
                return annotation_values(self.annotation, self.scope.parent or self.scope,
                                         self.pos)
            return param_values(self)
        v = self._compute()
        return [v] if v is not None else []

    def _compute(self):
        k = self.kind
        if k == "func":
            return FuncValue(self.node, self.scope)
        if k == "class":
            return ClassValue(self.node, self.scope)
        if k == "assign":
            if self.extra is None:
                return None
            return infer(self.extra, self.scope, self.pos)
        if k == "param":
            func, index = self.extra
            if index != 0 or not isinstance(self.scope.parent and self.scope.parent.node, ast.ClassDef):
                return None
            decos = {d.id for d in func.decorator_list if isinstance(d, ast.Name)}
            if "staticmethod" in decos:
                return None
            cls_scope = self.scope.parent
            cls = ClassValue(cls_scope.node, cls_scope.parent)
            if "classmethod" in decos:
                return cls
            return InstanceValue(cls)
        if k == "import":
            return resolve_module(self.extra, 0, self.scope.ctx)
        if k == "from":
            if self.name_node is not None and id(self.name_node) in _BLOCKED:
                return None
            module, level, name = self.extra
            return resolve_from(module, level, name, self.scope.ctx)
        if k == "except":
            if self.extra is None:
                return None
            v = infer(self.extra, self.scope, self.pos)
            if isinstance(v, ClassValue) or (isinstance(v, RealValue) and inspect.isclass(v.obj)):
                return InstanceValue(v)
            return None
        if k == "value":
            return self.extra
        return None

    def entry(self):
        name = self.name
        if self.kind == "param":
            return "param", "param %s" % name
        if self.kind == "func":
            return "function", "def %s(...)" % name
        if self.kind == "class":
            return "class", "class %s" % name
        if self.kind == "import":
            return "module", "module %s" % name
        v = self.value()
        if v is None:
            return "statement", "statement"
        return entry_for_value(name, v)


class StubbedDef(Def):
    """A runtime definition whose type information comes from a stub."""

    def __init__(self, runtime, stub):
        super().__init__(runtime.name, runtime.kind, runtime.node, runtime.scope, runtime.extra)
        self.name_node = runtime.name_node
        self.annotation = runtime.annotation
        self.qual_scope = runtime.qual_scope
        self.runtime = runtime
        self.stub = stub

    def values(self):
        sv = self.stub.values()
        return sv if sv else self.runtime.values()

    def entry(self):
        try:
            return self.stub.entry()
        except Exception:
            return self.runtime.entry()


def _is_stub_ctx(ctx):
    return ctx is not None and str(getattr(ctx, "path", "")).endswith(".pyi")


_stub_cache = {}


def _find_stub(path):
    path = os.path.abspath(path)
    if not path.endswith(".py"):
        return None
    adj = path + "i"
    if os.path.isfile(adj):
        return adj
    root = _project_root()
    try:
        rel = os.path.relpath(path, root)
    except ValueError:
        return None
    if rel.startswith(".."):
        return None
    parts = rel[:-3].split(os.sep)
    if parts and parts[-1] == "__init__":
        parts.pop()
    if not parts or parts[0] == "stubs":
        return None
    base = os.path.join(root, "stubs", *parts)
    for c in (base + ".pyi", os.path.join(base, "__init__.pyi")):
        if os.path.isfile(c):
            return c
    return None


def _load_stub(sp):
    sp = os.path.abspath(sp)
    if sp in _stub_cache:
        return _stub_cache[sp]
    _stub_cache[sp] = None
    try:
        with open(sp, "rb") as fh:
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    mod = StaticModule.__new__(StaticModule)
    mod.pkg_dir = None
    mod._busy = False
    mod._stub = None
    mod.ctx = ModuleCtx(sp, text)
    _stub_cache[sp] = mod
    return mod


class RealMemberDef(Def):
    def __init__(self, name, owner):
        super().__init__(name, "real", None, None)
        self.owner = owner

    def _compute(self):
        try:
            return RealValue(getattr(self.owner, self.name))
        except Exception:
            return None


def _names_in_target(t):
    for e in _flatten_targets(t):
        if isinstance(e, ast.Name):
            yield e.id


def _mk(name, kind, node, scope, extra=None, name_node=None, annotation=None):
    d = Def(name, kind, node, scope, extra)
    d.name_node = name_node
    d.annotation = annotation
    return d


def _name_nodes(t):
    for e in _flatten_targets(t):
        if isinstance(e, ast.Name):
            yield e


def _pair_targets(t, v):
    """(Name node, value expr or None) pairs for an assignment target."""
    if isinstance(t, ast.Name):
        yield t, v
        return
    if isinstance(t, ast.Starred):
        yield from _pair_targets(t.value, None)
        return
    if isinstance(t, (ast.Tuple, ast.List)):
        if (isinstance(v, (ast.Tuple, ast.List)) and len(v.elts) == len(t.elts)
                and not any(isinstance(e, ast.Starred) for e in t.elts + v.elts)):
            for te, ve in zip(t.elts, v.elts):
                yield from _pair_targets(te, ve)
        else:
            for te in t.elts:
                yield from _pair_targets(te, None)


def _walrus_nodes(s):
    """Walrus expressions in the non-body parts of statement `s`."""
    if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return
    stack = []
    for _, val in ast.iter_fields(s):
        items = val if isinstance(val, list) else [val]
        for x in items:
            if isinstance(x, ast.AST) and not isinstance(
                    x, (ast.stmt, ast.excepthandler, ast.match_case)):
                stack.append(x)
    while stack:
        n = stack.pop()
        if isinstance(n, ast.Lambda):
            continue
        if isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name):
            yield n
        stack.extend(ast.iter_child_nodes(n))


def collect_defs(stmts, scope, out):
    for s in stmts:
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(Def(s.name, "func", s, scope))
            continue
        if isinstance(s, ast.ClassDef):
            out.append(Def(s.name, "class", s, scope))
            continue
        for ne in _walrus_nodes(s):
            out.append(_mk(ne.target.id, "assign", s, scope, ne.value, ne.target))
        if isinstance(s, ast.Assign):
            for t in s.targets:
                for n, v in _pair_targets(t, s.value):
                    out.append(_mk(n.id, "assign", s, scope, v, n))
        elif isinstance(s, ast.AnnAssign):
            if isinstance(s.target, ast.Name):
                out.append(_mk(s.target.id, "assign", s, scope, s.value, s.target, s.annotation))
        elif isinstance(s, ast.AugAssign):
            if isinstance(s.target, ast.Name):
                out.append(_mk(s.target.id, "assign", s, scope,
                               ast.BinOp(left=ast.Name(id=s.target.id, ctx=ast.Load()),
                                         op=s.op, right=s.value), s.target))
        elif isinstance(s, (ast.For, ast.AsyncFor)):
            for n in _name_nodes(s.target):
                out.append(_mk(n.id, "assign", s, scope, None, n))
        elif isinstance(s, (ast.With, ast.AsyncWith)):
            for item in s.items:
                if item.optional_vars is not None:
                    for n in _name_nodes(item.optional_vars):
                        out.append(_mk(n.id, "assign", s, scope, None, n))
        elif isinstance(s, ast.Import):
            for a in s.names:
                if a.asname:
                    out.append(_mk(a.asname, "import", s, scope, a.name, a))
                else:
                    first = a.name.split(".")[0]
                    out.append(_mk(first, "import", s, scope, first, a))
        elif isinstance(s, ast.ImportFrom):
            for a in s.names:
                if a.name == "*":
                    out.append(Def("*", "star", s, scope, (s.module or "", s.level)))
                else:
                    out.append(_mk(a.asname or a.name, "from", s, scope,
                                   (s.module or "", s.level, a.name), a))
        if isinstance(s, ast.Try) or (hasattr(ast, "TryStar") and isinstance(s, ast.TryStar)):
            collect_defs(s.body, scope, out)
            for h in s.handlers:
                if h.name:
                    out.append(_mk(h.name, "except", h, scope, h.type))
                collect_defs(h.body, scope, out)
            collect_defs(s.orelse, scope, out)
            collect_defs(s.finalbody, scope, out)
        elif isinstance(s, ast.Match):
            for c in s.cases:
                collect_defs(c.body, scope, out)
        else:
            for field in ("body", "orelse"):
                sub = getattr(s, field, None)
                if isinstance(sub, list) and sub and isinstance(sub[0], ast.stmt):
                    collect_defs(sub, scope, out)


class Scope:
    def __init__(self, node, parent, ctx):
        self.node = node
        self.parent = parent
        self.ctx = ctx
        self._defs = None
        self._list = None

    @property
    def is_class(self):
        return isinstance(self.node, ast.ClassDef)

    def def_list(self):
        if self._list is None:
            out = []
            node = self.node
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                a = node.args
                params = a.posonlyargs + a.args
                for i, p in enumerate(params):
                    out.append(_mk(p.arg, "param", None, self, (node, i), p, p.annotation))
                if a.vararg:
                    out.append(_mk(a.vararg.arg, "param", None, self, (node, -1), a.vararg))
                for p in a.kwonlyargs:
                    out.append(_mk(p.arg, "param", None, self, (node, -1), p, p.annotation))
                if a.kwarg:
                    out.append(_mk(a.kwarg.arg, "param", None, self, (node, -1), a.kwarg))
            body = getattr(node, "body", [])
            if isinstance(body, list):
                collect_defs(body, self, out)
            self._list = out
        return self._list

    @property
    def defs(self):
        if self._defs is None:
            d = {}
            for x in self.def_list():
                if x.kind == "star":
                    continue
                d.setdefault(x.name, []).append(x)
            self._defs = d
        return self._defs

    def star_defs(self):
        return [x for x in self.def_list() if x.kind == "star"]

    def star_members(self, star):
        res = self._star_members(star)
        lim = _STAR_LIMIT.get(id(star.node))
        if lim is not None:
            mctx, mpos = lim
            res = [(n, d) for n, d in res if _defined_before(mctx, n, mpos)]
        return res

    def _star_members(self, star):
        module, level = star.extra
        m = resolve_module(module, level, self.ctx)
        if m is None:
            return []
        try:
            if isinstance(m, StaticModule):
                return list(m.exported().items())
            obj = getattr(m, "obj", None)
            names = getattr(obj, "__all__", None) if inspect.ismodule(obj) else None
            if names is not None:
                out = []
                for n in names:
                    if isinstance(n, str) and hasattr(obj, n):
                        out.append((n, RealMemberDef(n, obj)))
                return out
            members = m.members()
        except Exception:
            return []
        return [(n, d) for n, d in members.items() if not n.startswith("_")]

    def all_star_members(self):
        out = []
        for s in self.star_defs():
            for n, d in self.star_members(s):
                out.append(StarDef(n, s, d))
        return out

    def find(self, name, pos=None):
        """Return the last definition of `name` visible at pos (or any if pos None)."""
        cands = list(self.defs.get(name, []))
        for s in self.star_defs():
            for n, d in self.star_members(s):
                if n == name:
                    cands.append(StarDef(n, s, d))
        if not cands:
            return None
        if pos is not None:
            vis = [c for c in cands if c.visible_at(pos[0], pos[1])]
            if vis:
                cands = vis
            elif not self.is_module:
                return None
        cands.sort(key=lambda c: c.pos)
        return cands[-1]

    @property
    def is_module(self):
        return isinstance(self.node, ast.Module)


class StarDef(Def):
    def __init__(self, name, star, target):
        super().__init__(name, "starred", star.node, star.scope)
        self.target = target

    def _compute_all(self):
        return self.target.values()

    def entry(self):
        return self.target.entry_as(self.name) if hasattr(self.target, "entry_as") else _entry_rename(self.target, self.name)


def _entry_rename(d, name):
    t, desc = d.entry()
    if d.kind in ("func", "class", "import", "param"):
        return t, desc.replace(d.name, name, 1) if d.name != name else desc
    return t, desc


def builtin_def(name):
    try:
        obj = getattr(builtins, name)
    except AttributeError:
        return None
    return Def(name, "value", None, None, RealValue(obj))


# ---------------------------------------------------------------------------
# Flow-sensitive lookup
# ---------------------------------------------------------------------------

# The query cursor: {"pos": (line, col), "lines": [...], "indent": int}
_CURSOR = {}

_COMPOUND = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith,
             ast.Try, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Match)
if hasattr(ast, "TryStar"):
    _COMPOUND = _COMPOUND + (ast.TryStar,)


def _start(n):
    return (n.lineno, n.col_offset)


def _inside(s, pos):
    end = (s.end_lineno, s.end_col_offset)
    if _start(s) < pos < end or (isinstance(s, _COMPOUND) and _start(s) < pos == end):
        return True
    cur = _CURSOR
    if not cur or pos != cur.get("pos") or not isinstance(s, _COMPOUND):
        return False
    line = pos[0]
    if line <= s.end_lineno or cur["indent"] <= s.col_offset:
        return False
    lines = cur["lines"]
    for ln in range(s.end_lineno + 1, line):
        t = lines[ln - 1]
        st = t.strip()
        if not st or st.startswith("#"):
            continue
        if _line_indent(t) <= s.col_offset:
            return False
    return True


def _merge(*states):
    out = []
    seen = set()
    for st in states:
        for d in st:
            if id(d) not in seen:
                seen.add(id(d))
                out.append(d)
    return out


def _key(e):
    """Dotted key for Name / Attribute chains (walrus binds its target)."""
    if isinstance(e, ast.NamedExpr):
        return _key(e.target)
    if isinstance(e, ast.Name):
        return e.id
    if isinstance(e, ast.Attribute):
        k = _key(e.value)
        return None if k is None else k + "." + e.attr
    return None


def _narrowings(test, name, positive):
    """Return narrowing facts about `name` implied by `test` being `positive`."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return _narrowings(test.operand, name, not positive)
    if isinstance(test, ast.BoolOp):
        if isinstance(test.op, ast.And) and positive:
            out = []
            for v in test.values:
                out.extend(_narrowings(v, name, True))
            return out
        if isinstance(test.op, ast.Or) and not positive:
            out = []
            for v in test.values:
                out.extend(_narrowings(v, name, False))
            return out
        return []
    if (isinstance(test, ast.Call) and isinstance(test.func, ast.Name)
            and test.func.id == "isinstance" and len(test.args) == 2
            and _key(test.args[0]) == name):
        return [("isinstance", test.args[1], positive)]
    if (isinstance(test, ast.Compare) and len(test.ops) == 1
            and isinstance(test.left, ast.Constant) and test.left.value is None
            and _key(test.comparators[0]) == name):
        test = ast.Compare(left=test.comparators[0], ops=test.ops,
                           comparators=[test.left])
    if (isinstance(test, ast.Compare) and len(test.ops) == 1
            and _key(test.left) == name
            and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value is None):
        op = test.ops[0]
        if isinstance(op, (ast.Is, ast.Eq)):
            return [("none", None, positive)]
        if isinstance(op, (ast.IsNot, ast.NotEq)):
            return [("none", None, not positive)]
    return []


def _terminates(body):
    return bool(body) and isinstance(body[-1], (ast.Return, ast.Raise, ast.Continue, ast.Break))


def _flow(stmts, name, by_node, pos, state, narrow):
    """Walk statements up to `pos`.  Returns (state, narrow, hit)."""
    for s in stmts:
        if _start(s) >= pos:
            return state, narrow, True
        inside = _inside(s, pos)
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if inside:
                return state, narrow, True
            if id(s) in by_node:
                state, narrow = [by_node[id(s)]], []
            continue
        if isinstance(s, (ast.If, ast.While)) and id(s) in by_node:
            # walrus binding in the test
            state, narrow = [by_node[id(s)]], []
        if isinstance(s, ast.If):
            if inside:
                if s.orelse and pos >= _start(s.orelse[0]):
                    nar = narrow + _narrowings(s.test, name, False)
                    st, nr, _ = _flow(s.orelse, name, by_node, pos, state, nar)
                    return st, nr, True
                if pos[0] > s.test.end_lineno or (s.body and pos >= _start(s.body[0])):
                    nar = narrow + _narrowings(s.test, name, True)
                    st, nr, _ = _flow(s.body, name, by_node, pos, state, nar)
                    return st, nr, True
                return state, narrow, True
            st1, n1, _ = _flow(s.body, name, by_node, pos, state,
                               narrow + _narrowings(s.test, name, True))
            st2, n2, _ = _flow(s.orelse, name, by_node, pos, state,
                               narrow + _narrowings(s.test, name, False))
            if _terminates(s.body) and not _terminates(s.orelse):
                state, narrow = st2, n2
            elif _terminates(s.orelse) and s.orelse and not _terminates(s.body):
                state, narrow = st1, n1
            else:
                new = _merge(st1, st2)
                if [id(x) for x in new] != [id(x) for x in state]:
                    narrow = []
                state = new
            continue
        if isinstance(s, (ast.For, ast.AsyncFor, ast.While)):
            entry = state
            if id(s) in by_node:
                entry = [by_node[id(s)]]
            if inside:
                if s.orelse and pos >= _start(s.orelse[0]):
                    st, nr, _ = _flow(s.orelse, name, by_node, pos, _merge(state, entry), narrow)
                    return st, nr, True
                if isinstance(s, ast.While):
                    nar = narrow + _narrowings(s.test, name, True)
                else:
                    nar = [] if id(s) in by_node else narrow
                st, nr, _ = _flow(s.body, name, by_node, pos, entry, nar)
                return st, nr, True
            st1, _, _ = _flow(s.body, name, by_node, pos, entry, [])
            merged = _merge(state, entry if entry is not state else [], st1)
            st2, _, _ = _flow(s.orelse, name, by_node, pos, merged, [])
            new = _merge(merged, st2)
            if [id(x) for x in new] != [id(x) for x in state]:
                narrow = []
            state = new
            continue
        if isinstance(s, (ast.With, ast.AsyncWith)):
            if id(s) in by_node:
                state, narrow = [by_node[id(s)]], []
            if inside:
                st, nr, _ = _flow(s.body, name, by_node, pos, state, narrow)
                return st, nr, True
            state, narrow, _ = _flow(s.body, name, by_node, pos, state, narrow)
            continue
        if isinstance(s, ast.Try) or (hasattr(ast, "TryStar") and isinstance(s, ast.TryStar)):
            st_body, n_body, _ = _flow(s.body, name, by_node, pos, state, narrow)
            if inside and s.body and pos < (s.body[-1].end_lineno, s.body[-1].end_col_offset + 1):
                return st_body, n_body, True
            exc_entry = _merge(state, st_body)
            results = []
            for h in s.handlers:
                ent = [by_node[id(h)]] if id(h) in by_node else exc_entry
                if inside and _start(h) <= pos and (_inside(h, pos) or h is s.handlers[-1] and not s.orelse and not s.finalbody):
                    st, nr, _ = _flow(h.body, name, by_node, pos, ent, [])
                    return st, nr, True
                st, _, _ = _flow(h.body, name, by_node, pos, ent, [])
                results.append(st)
            if s.orelse:
                if inside and pos >= _start(s.orelse[0]) and not (s.finalbody and pos >= _start(s.finalbody[0])):
                    st, nr, _ = _flow(s.orelse, name, by_node, pos, st_body, n_body)
                    return st, nr, True
                st_else, _, _ = _flow(s.orelse, name, by_node, pos, st_body, [])
            else:
                st_else = st_body
            new = _merge(st_else, *results)
            if s.finalbody:
                if inside:
                    st, nr, _ = _flow(s.finalbody, name, by_node, pos, new, [])
                    return st, nr, True
                new, _, _ = _flow(s.finalbody, name, by_node, pos, new, [])
            elif inside:
                return new, [], True
            if [id(x) for x in new] != [id(x) for x in state]:
                narrow = []
            state = new
            continue
        if isinstance(s, ast.Match):
            results = []
            for c in s.cases:
                if inside and c.body and pos >= _start(c.body[0]) and (
                        c is s.cases[-1] or pos < _start(s.cases[s.cases.index(c) + 1].pattern)):
                    st, nr, _ = _flow(c.body, name, by_node, pos, state, narrow)
                    return st, nr, True
                st, _, _ = _flow(c.body, name, by_node, pos, state, narrow)
                results.append(st)
            if inside:
                return state, narrow, True
            new = _merge(state, *results)
            if [id(x) for x in new] != [id(x) for x in state]:
                narrow = []
            state = new
            continue
        if inside:
            return state, narrow + _expr_narrowings(s, name, pos), True
        if id(s) in by_node:
            state, narrow = [by_node[id(s)]], []
        elif isinstance(s, ast.Assert):
            narrow = narrow + _narrowings(s.test, name, True)
    return state, narrow, False


def _node_contains(n, pos):
    if not hasattr(n, "lineno") or getattr(n, "end_lineno", None) is None:
        return False
    return (n.lineno, n.col_offset) <= pos < (n.end_lineno, n.end_col_offset)


def _expr_narrowings(stmt, name, pos):
    """Narrowings from conditional expressions / boolean operators around pos."""
    out = []
    node = stmt
    while True:
        nxt = None
        if isinstance(node, ast.IfExp):
            if _node_contains(node.body, pos):
                out.extend(_narrowings(node.test, name, True))
                nxt = node.body
            elif _node_contains(node.orelse, pos):
                out.extend(_narrowings(node.test, name, False))
                nxt = node.orelse
        elif isinstance(node, ast.BoolOp):
            for i, v in enumerate(node.values):
                if _node_contains(v, pos):
                    for prev in node.values[:i]:
                        out.extend(_narrowings(prev, name, isinstance(node.op, ast.And)))
                    nxt = v
                    break
        if nxt is None:
            for c in ast.iter_child_nodes(node):
                if isinstance(c, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef,
                                  ast.ClassDef, ast.ListComp, ast.SetComp,
                                  ast.DictComp, ast.GeneratorExp)):
                    continue
                if _node_contains(c, pos):
                    nxt = c
                    break
        if nxt is None:
            return out
        node = nxt


def _scope_find_all(scope, name, pos):
    """Reaching definitions of `name` in `scope` at `pos`: (defs, narrowings)."""
    cands = list(scope.defs.get(name, []))
    stars = []
    for st in scope.star_defs():
        for n, d in scope.star_members(st):
            if n == name:
                stars.append(StarDef(n, st, d))
    if pos is None:
        d = scope.find(name, None)
        return ([d] if d is not None else []), []
    params = [c for c in cands if c.kind == "param"]
    by_node = {}
    for c in cands + stars:
        if c.kind != "param" and c.node is not None:
            by_node[id(c.node)] = c
    body = getattr(scope.node, "body", None)
    if isinstance(body, list) and (by_node or params):
        state, narrow, _ = _flow(body, name, by_node, pos, params, [])
        if state:
            return state, narrow
        if params or by_node:
            # name is bound in this scope but nothing reaches yet
            if narrow:
                return [], narrow
    d = scope.find(name, pos)
    return ([d] if d is not None else []), []


def lookup_all(name, scope, pos):
    s = scope
    first = True
    pending = []
    while s is not None:
        if first or not s.is_class:
            defs, narrow = _scope_find_all(s, name, pos)
            if defs or narrow:
                return defs, narrow + pending, s
            body = getattr(s.node, "body", None)
            if (pos is not None and isinstance(s.node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and isinstance(body, list) and not s.defs.get(name)):
                try:
                    _, inner, _ = _flow(body, name, {}, pos, [], [])
                except Exception:
                    inner = []
                pending = list(inner) + pending
        first = False
        s = s.parent
    d = builtin_def(name)
    return ([d] if d is not None else []), [], scope


def lookup(name, scope, pos):
    defs, _, _ = lookup_all(name, scope, pos)
    return defs[-1] if defs else None


# ---------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------

_LITERAL_TYPES = {
    ast.List: list, ast.ListComp: list, ast.Tuple: tuple, ast.Dict: dict,
    ast.DictComp: dict, ast.Set: set, ast.SetComp: set, ast.JoinedStr: str,
    ast.GeneratorExp: types.GeneratorType,
}


def value_key(v):
    if isinstance(v, InstanceValue):
        return ("inst", value_key(v.cls))
    if isinstance(v, ClassValue):
        return ("class", id(v.node))
    if isinstance(v, FuncValue):
        return ("func", id(v.node))
    if isinstance(v, StaticModule):
        return ("smod", id(v.ctx))
    if isinstance(v, RealValue):
        return ("real", id(v.obj))
    return ("other", id(v))


def unique_values(vals):
    out = []
    seen = set()
    for v in vals:
        if v is None:
            continue
        k = value_key(v)
        if k not in seen:
            seen.add(k)
            out.append(v)
    return out


def _is_class_value(v):
    return isinstance(v, ClassValue) or (isinstance(v, RealValue) and inspect.isclass(v.obj))


def instantiate(vals):
    out = []
    for v in vals:
        if _is_class_value(v):
            out.append(InstanceValue(v))
        elif isinstance(v, RealValue) and v.obj is None:
            out.append(InstanceValue(RealValue(type(None))))
    return out


def _class_matches(inst, cls):
    if not isinstance(inst, InstanceValue):
        return False
    c = inst.cls
    if isinstance(c, ClassValue) and isinstance(cls, ClassValue):
        seen = set()
        todo = [c]
        while todo:
            x = todo.pop()
            if not isinstance(x, ClassValue) or id(x.node) in seen:
                continue
            if x.node is cls.node:
                return True
            seen.add(id(x.node))
            todo.extend(x.bases())
        return False
    if isinstance(c, RealValue) and isinstance(cls, RealValue):
        try:
            return issubclass(c.obj, cls.obj)
        except TypeError:
            return False
    return False


def _is_none_value(v):
    return (isinstance(v, InstanceValue) and isinstance(v.cls, RealValue)
            and v.cls.obj is type(None))


def apply_narrowing(vals, narrow, scope, pos):
    for kind, expr, positive in narrow:
        if kind == "isinstance":
            if isinstance(expr, ast.Tuple):
                classes = []
                for e in expr.elts:
                    classes.extend(infer_all(e, scope, pos))
            else:
                classes = infer_all(expr, scope, pos)
            classes = [c for c in classes if _is_class_value(c)]
            if not classes:
                continue
            if positive:
                kept = [v for v in vals if any(_class_matches(v, c) for c in classes)]
                vals = kept if kept else [InstanceValue(c) for c in classes]
            else:
                vals = [v for v in vals if not any(_class_matches(v, c) for c in classes)]
        elif kind == "none":
            if positive:
                vals = [InstanceValue(RealValue(type(None)))]
            else:
                vals = [v for v in vals if not _is_none_value(v)]
    return vals


def annotation_values(ann, scope, pos):
    if ann is None:
        return []
    if isinstance(ann, ast.Constant):
        if ann.value is None:
            return [InstanceValue(RealValue(type(None)))]
        if isinstance(ann.value, str):
            try:
                parsed = ast.parse(ann.value.strip(), mode="eval").body
            except SyntaxError:
                return []
            return annotation_values(parsed, scope, pos)
        return []
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        return unique_values(annotation_values(ann.left, scope, pos)
                             + annotation_values(ann.right, scope, pos))
    if isinstance(ann, ast.Subscript):
        base = ann.value
        bname = base.attr if isinstance(base, ast.Attribute) else (
            base.id if isinstance(base, ast.Name) else None)
        sl = ann.slice
        if bname == "Optional":
            return unique_values(annotation_values(sl, scope, pos)
                                 + [InstanceValue(RealValue(type(None)))])
        if bname == "Union":
            elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
            out = []
            for e in elts:
                out.extend(annotation_values(e, scope, pos))
            return unique_values(out)
        return instantiate(infer_all(base, scope, pos))
    return instantiate(infer_all(ann, scope, pos))


def infer(expr, scope, pos):
    vals = infer_all(expr, scope, pos)
    return vals[0] if vals else None


def infer_all(expr, scope, pos):
    if _infer_depth[0] > MAX_DEPTH:
        return []
    _infer_depth[0] += 1
    try:
        return unique_values(_infer(expr, scope, pos))
    except RecursionError:
        return []
    finally:
        _infer_depth[0] -= 1


_in_progress = set()


def call_results(f, scope, pos):
    if _is_class_value(f):
        return [InstanceValue(f)]
    if isinstance(f, FuncValue):
        key = id(f.node)
        if key in _in_progress:
            return []
        _in_progress.add(key)
        try:
            return f.returns()
        finally:
            _in_progress.discard(key)
    if isinstance(f, RealValue):
        try:
            types_ = _known_real_returns(f.obj)
        except Exception:
            types_ = None
        if types_:
            return [InstanceValue(RealValue(t)) for t in types_]
    return []


_KNOWN_RETURNS = None


def _known_real_returns(obj):
    """Return types of a few common stdlib callables (no typeshed available)."""
    global _KNOWN_RETURNS
    if _KNOWN_RETURNS is None:
        import re as _re
        none = type(None)
        table = {}

        def add(mod, names, rtypes):
            try:
                m = importlib.import_module(mod)
            except Exception:
                return
            for n in names:
                fn = getattr(m, n, None)
                if fn is not None:
                    table[id(fn)] = (fn, rtypes)

        add("os", ["getenv"], (str, none))
        add("os", ["getcwd"], (str,))
        add("os.path", ["join", "basename", "dirname", "abspath", "realpath",
                        "normpath", "expanduser", "relpath"], (str,))
        add("os.path", ["exists", "isfile", "isdir"], (bool,))
        add("re", ["match", "search", "fullmatch"], (_re.Match, none))
        add("re", ["compile"], (_re.Pattern,))
        add("re", ["sub"], (str,))
        add("re", ["findall", "split"], (list,))
        add("json", ["dumps"], (str,))
        add("shutil", ["which"], (str, none))
        _KNOWN_RETURNS = table
    hit = _KNOWN_RETURNS.get(id(obj))
    if hit is not None and hit[0] is obj:
        return list(hit[1])
    self_ = getattr(obj, "__self__", None)
    if getattr(obj, "__name__", None) == "get" and self_ is not None:
        import os as _os
        if self_ is _os.environ:
            return [str, type(None)]
    return None


_param_in_progress = set()


def _module_calls(ctx):
    """All (call, scope) pairs in the module, scopes built for enclosing defs."""
    cached = getattr(ctx, "_calls", None)
    if cached is not None:
        return cached
    out = []

    def walk(node, scope):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                for sub in child.decorator_list:
                    walk(sub, scope)
                inner = Scope(child, scope, ctx)
                for stmt in child.body:
                    walk(stmt, inner)
                continue
            if isinstance(child, ast.Call):
                out.append((child, scope))
            walk(child, scope)

    try:
        walk(ctx.tree, ctx.module_scope)
    except RecursionError:
        pass
    ctx._calls = out
    return out


def param_values(d):
    """Infer an unannotated parameter from its default and same-module calls."""
    func, _ = d.extra
    if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return []
    a = func.args
    positional = a.posonlyargs + a.args
    pname = d.name
    index = None
    default = None
    keyword_ok = True
    for i, p in enumerate(positional):
        if p.arg == pname:
            index = i
            k = i - (len(positional) - len(a.defaults))
            if k >= 0:
                default = a.defaults[k]
            keyword_ok = p not in a.posonlyargs
            break
    else:
        for p, dflt in zip(a.kwonlyargs, a.kw_defaults):
            if p.arg == pname:
                default = dflt
                break
        else:
            return []
    key = (id(func), pname)
    if key in _param_in_progress:
        return []
    _param_in_progress.add(key)
    try:
        outer = d.scope.parent or d.scope
        vals = []
        if default is not None:
            vals.extend(infer_all(default, outer, (func.lineno, func.col_offset)))
        cls_scope = d.scope.parent
        is_method = isinstance(cls_scope and cls_scope.node, ast.ClassDef)
        decos = {x.id for x in func.decorator_list if isinstance(x, ast.Name)}
        offset = 1 if is_method and "staticmethod" not in decos else 0
        ctx = d.scope.ctx
        if ctx is None or getattr(ctx, "tree", None) is None:
            return vals
        if not _SETTINGS["dynamic_params"]:
            return unique_values(vals)
        for call, scope in _module_calls(ctx):
            f = call.func
            fname = f.id if isinstance(f, ast.Name) else (
                f.attr if isinstance(f, ast.Attribute) else None)
            ctor = is_method and func.name == "__init__"
            if fname != func.name and not ctor:
                continue
            cpos = (call.lineno, call.col_offset)
            try:
                targets = infer_all(f, scope, cpos)
            except Exception:
                continue
            hit = False
            for t in targets:
                if isinstance(t, FuncValue) and t.node is func:
                    hit = True
                elif ctor and isinstance(t, ClassValue) and t.node is cls_scope.node:
                    hit = True
            if not hit:
                continue
            arg = None
            if index is not None:
                ai = index - offset
                if 0 <= ai < len(call.args):
                    arg = call.args[ai]
                    if isinstance(arg, ast.Starred):
                        arg = None
            if arg is None and keyword_ok:
                for kw in call.keywords:
                    if kw.arg == pname:
                        arg = kw.value
            if arg is not None:
                try:
                    vals.extend(infer_all(arg, scope, cpos))
                except Exception:
                    pass
        return unique_values(vals)
    finally:
        _param_in_progress.discard(key)


def _infer_under_test(expr, test, positive, scope, pos):
    vals = infer_all(expr, scope, pos)
    if isinstance(expr, ast.Name):
        nar = _narrowings(test, expr.id, positive)
        if nar:
            _, _, found = lookup_all(expr.id, scope, pos)
            vals = apply_narrowing(vals, nar, found or scope, pos)
    return vals


_ITER_ELEMENT = {str: str, bytes: int, bytearray: int, range: int}


def iter_values(it, scope, pos):
    """Element types produced by iterating over `it`."""
    if isinstance(it, (ast.List, ast.Tuple, ast.Set)):
        out = []
        for e in it.elts:
            if not isinstance(e, ast.Starred):
                out.extend(infer_all(e, scope, pos))
        return unique_values(out)
    if isinstance(it, ast.Dict):
        out = []
        for k in it.keys:
            if k is not None:
                out.extend(infer_all(k, scope, pos))
        return unique_values(out)
    out = []
    for v in infer_all(it, scope, pos):
        if isinstance(v, InstanceValue) and isinstance(v.cls, RealValue):
            el = _ITER_ELEMENT.get(v.cls.obj)
            if el is not None:
                out.append(InstanceValue(RealValue(el)))
    if not out and isinstance(it, ast.Call):
        try:
            fvals = infer_all(it.func, scope, pos)
        except Exception:
            fvals = []
        for fv in fvals:
            if isinstance(fv, FuncValue) and fv.node.returns is not None:
                el = _annotation_element(fv.node.returns)
                if el is not None:
                    try:
                        out.extend(annotation_values(el, fv.scope, (fv.node.lineno, fv.node.col_offset)))
                    except Exception:
                        pass
    if not out and isinstance(it, ast.Name):
        try:
            defs, _, _ = lookup_all(it.id, scope, pos)
        except Exception:
            defs = []
        for d in defs:
            if getattr(d, "kind", None) == "param" and d.annotation is not None:
                el = _annotation_element(d.annotation)
                if el is not None:
                    try:
                        ascope = d.scope.parent or d.scope
                        apos = (d.scope.node.lineno, d.scope.node.col_offset)
                    except Exception:
                        ascope, apos = d.scope, d.pos
                    out.extend(annotation_values(el, ascope, apos))
                continue
            if getattr(d, "kind", None) != "assign":
                continue
            if d.annotation is not None:
                el = _annotation_element(d.annotation)
                if el is not None:
                    out.extend(annotation_values(el, d.scope, d.pos))
                    continue
            if isinstance(d.extra, (ast.List, ast.Tuple, ast.Set, ast.Dict)):
                out.extend(iter_values(d.extra, d.scope, d.pos))
    return unique_values(out)


def _container_values(cont, scope, pos, dict_only=False):
    """Value types stored in a literal container (dict values / list items)."""
    lits = []
    if isinstance(cont, (ast.Dict, ast.List, ast.Tuple)):
        lits.append((cont, scope, pos))
    elif isinstance(cont, ast.Name):
        try:
            defs, _, _ = lookup_all(cont.id, scope, pos)
        except Exception:
            defs = []
        for d in defs:
            ann = getattr(d, "annotation", None)
            if ann is not None and isinstance(ann, ast.Subscript):
                base = ann.value
                bname = base.attr if isinstance(base, ast.Attribute) else (
                    base.id if isinstance(base, ast.Name) else None)
                sl = ann.slice
                el = None
                if bname in ("dict", "Dict", "Mapping", "MutableMapping", "defaultdict", "OrderedDict"):
                    if isinstance(sl, ast.Tuple) and len(sl.elts) == 2:
                        el = sl.elts[1]
                elif not dict_only and bname in ("list", "List", "Sequence", "MutableSequence"):
                    el = sl
                if el is not None:
                    try:
                        if d.kind == "param":
                            ascope = d.scope.parent or d.scope
                            apos = (d.scope.node.lineno, d.scope.node.col_offset)
                        else:
                            ascope, apos = d.scope, d.pos
                        return annotation_values(el, ascope, apos)
                    except Exception:
                        return []
            if getattr(d, "kind", None) == "assign" and isinstance(
                    d.extra, (ast.Dict, ast.List, ast.Tuple)):
                lits.append((d.extra, d.scope, d.pos))
    out = []
    for lit, sc, ps in lits:
        if isinstance(lit, ast.Dict):
            elts = [v for k, v in zip(lit.keys, lit.values) if k is not None]
        elif dict_only:
            continue
        else:
            elts = [e for e in lit.elts if not isinstance(e, ast.Starred)]
        for e in elts:
            try:
                out.extend(infer_all(e, sc, ps))
            except Exception:
                pass
    return unique_values(out)


_ITERABLE_GENERICS = {"list", "List", "set", "Set", "frozenset", "FrozenSet",
                      "Sequence", "MutableSequence", "Iterable", "Iterator",
                      "Collection", "AbstractSet", "MutableSet", "deque", "Deque",
                      "tuple", "Tuple", "dict", "Dict", "Mapping", "MutableMapping"}


def _annotation_element(ann):
    """Element annotation of an iterable generic annotation like list[X]."""
    if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
        try:
            ann = ast.parse(ann.value.strip(), mode="eval").body
        except SyntaxError:
            return None
    if not isinstance(ann, ast.Subscript):
        return None
    base = ann.value
    bname = base.attr if isinstance(base, ast.Attribute) else (
        base.id if isinstance(base, ast.Name) else None)
    if bname not in _ITERABLE_GENERICS:
        return None
    sl = ann.slice
    if isinstance(sl, ast.Tuple):
        if not sl.elts:
            return None
        if bname in ("tuple", "Tuple") and not (
                len(sl.elts) == 2 and isinstance(sl.elts[1], ast.Constant)
                and sl.elts[1].value is Ellipsis):
            return None
        return sl.elts[0]
    return sl


def _attr_narrow(expr, vals, scope, pos):
    """Apply `is None` / isinstance narrowing facts about `a.b` at pos."""
    key = _key(expr)
    body = getattr(scope.node, "body", None)
    if key is None or pos is None or not isinstance(body, list) or not vals:
        return vals
    try:
        _, narrow, _ = _flow(body, key, {}, pos, [], [])
    except Exception:
        narrow = []
    if narrow:
        narrowed = apply_narrowing(unique_values(vals), narrow, scope, pos)
        if narrowed:
            vals = narrowed
    return vals


def _attr_chain(e):
    names = []
    while isinstance(e, ast.Attribute):
        names.append(e.attr)
        e = e.value
    if not isinstance(e, ast.Name):
        return None
    names.append(e.id)
    return names[::-1]


def _import_time_scope(scope):
    """True for the module scope and class bodies nested only in classes:
    code there runs while the module is being imported."""
    sc = scope
    while sc is not None and not sc.is_module:
        if not isinstance(sc.node, ast.ClassDef):
            return False
        sc = sc.parent
    return sc is not None


def _partial_attr_hidden(expr, scope, pos):
    """`X.attr` evaluated at module level while X is only partially
    initialised (circular import) cannot see names X defines later."""
    if not _PARTIAL or not _import_time_scope(scope):
        return False
    chain = _attr_chain(expr.value)
    if not chain:
        return False
    try:
        defs, _, _ = lookup_all(chain[0], scope, pos)
    except Exception:
        return False
    if not defs:
        return False
    local = ".".join(chain)
    for d in defs:
        if d.kind not in ("import", "from") or d.name_node is None:
            return False
        info = _PARTIAL.get((id(d.name_node), local))
        if info is None:
            return False
        mctx, mpos, sub_exists = info
        if _defined_before(mctx, expr.attr, mpos):
            return False
        if sub_exists(expr.attr):
            return False
    return True


def _infer(expr, scope, pos):
    if isinstance(expr, ast.Constant):
        return [InstanceValue(RealValue(type(expr.value)))]
    for t, py in _LITERAL_TYPES.items():
        if isinstance(expr, t):
            return [InstanceValue(RealValue(py))]
    if isinstance(expr, ast.Name):
        defs, narrow, found_scope = lookup_all(expr.id, scope, pos)
        vals = []
        for d in defs:
            vals.extend(d.values())
        if narrow:
            vals = apply_narrowing(unique_values(vals), narrow, found_scope, pos)
        return vals
    if isinstance(expr, ast.Attribute):
        if _partial_attr_hidden(expr, scope, pos):
            return []
        out = []
        for base in infer_all(expr.value, scope, pos):
            try:
                m = base.get_member(expr.attr)
            except Exception:
                m = None
            if m is not None:
                out.extend(m.values())
        return _attr_narrow(expr, out, scope, pos)
    if isinstance(expr, ast.Call):
        out = []
        for f in infer_all(expr.func, scope, pos):
            out.extend(call_results(f, scope, pos))
        if (not out and isinstance(expr.func, ast.Attribute)
                and expr.func.attr == "get" and expr.args):
            vals = _container_values(expr.func.value, scope, pos, dict_only=True)
            if vals:
                out = vals + [InstanceValue(RealValue(type(None)))]
        return out
    if isinstance(expr, ast.Subscript) and not isinstance(expr.slice, ast.Slice):
        return _container_values(expr.value, scope, pos)
    if isinstance(expr, ast.BinOp):
        left = infer(expr.left, scope, pos)
        right = infer(expr.right, scope, pos)
        if (isinstance(left, InstanceValue) and isinstance(right, InstanceValue)
                and isinstance(left.cls, RealValue) and isinstance(right.cls, RealValue)
                and left.cls.obj is right.cls.obj
                and left.cls.obj in (str, list, tuple, int, float, bytes)):
            return [left]
        return []
    if isinstance(expr, ast.IfExp):
        return (_infer_under_test(expr.body, expr.test, True, scope, pos)
                + _infer_under_test(expr.orelse, expr.test, False, scope, pos))
    if isinstance(expr, ast.BoolOp):
        out = []
        for v in expr.values:
            out.extend(infer_all(v, scope, pos))
        return out
    if isinstance(expr, ast.NamedExpr):
        return infer_all(expr.value, scope, pos)
    return []


# ---------------------------------------------------------------------------
# Module resolution
# ---------------------------------------------------------------------------

class ModuleCtx:
    def __init__(self, path, text, tree=None):
        self.path = path
        self.dir = os.path.dirname(os.path.abspath(path))
        self.lines = [l[:-1] if l.endswith("\r") else l for l in text.split("\n")]
        self.tree = tree if tree is not None else parse_tolerant(text)
        self.module_scope = Scope(self.tree, None, self)


_static_cache = {}
_real_cache = {}


def _static_module_at(base, dotted):
    parts = [p for p in dotted.split(".") if p] if dotted else []
    if any(not p.isidentifier() for p in parts):
        return None
    path = os.path.join(base, *parts) if parts else base
    cands = []
    if parts:
        cands.append(path + ".py")
    cands.append(os.path.join(path, "__init__.py"))
    for c in cands:
        if os.path.isfile(c):
            c = os.path.abspath(c)
            if c in _static_cache:
                return _static_cache[c]
            try:
                with open(c, "rb") as fh:
                    text = fh.read().decode("utf-8", errors="replace")
            except OSError:
                return None
            pkg = os.path.dirname(c) if os.path.basename(c) == "__init__.py" else None
            mod = StaticModule.__new__(StaticModule)
            mod.pkg_dir = pkg
            mod._busy = False
            _static_cache[c] = mod
            mod.ctx = ModuleCtx(c, text)
            return mod
    if parts and os.path.isdir(path) and _is_namespace_dir(path):
        key = os.path.abspath(path)
        if key not in _static_cache:
            mod = StaticModule.__new__(StaticModule)
            mod.pkg_dir = key
            mod._busy = False
            _static_cache[key] = mod
            mod.ctx = ModuleCtx(key, "")
        return _static_cache[key]
    return None


def _is_namespace_dir(path):
    try:
        for e in os.listdir(path):
            full = os.path.join(path, e)
            if e.endswith(".py") or (os.path.isdir(full) and e.isidentifier()):
                return True
    except OSError:
        pass
    return False


def _project_root():
    return os.path.abspath(_ROOT[0] or os.getcwd())


_SETTINGS = {"case_insensitive": True, "dynamic_params": True,
             "smart_sys_path": True, "add_bracket": False}
_CONFIG = {"environment_path": "", "sys_path": [], "added_sys_path": [],
           "smart_sys_path": True}
_NAMESPACES = []


def _cfg_paths(key):
    root = _project_root()
    out = []
    for p in _CONFIG.get(key) or []:
        if isinstance(p, str) and p:
            out.append(os.path.abspath(os.path.join(root, os.path.expanduser(p))))
    return out


def _smart_parent_paths():
    """Directories between the analysed file and the project root that are
    not packages themselves (e.g. `src/` above a top-level package)."""
    ctx = _ENTRY[0]
    path = getattr(ctx, "path", None)
    if not path:
        return []
    root = _project_root()
    out = []
    d = os.path.dirname(os.path.abspath(path))
    while d and d != root:
        parent = os.path.dirname(d)
        try:
            if os.path.commonpath([root, d]) != root:
                return []
        except ValueError:
            return []
        if not os.path.isfile(os.path.join(d, "__init__.py")):
            out.append(d)
        if parent == d:
            break
        d = parent
    return list(reversed(out))


_SMART_PKG_CACHE = {}
_SMART_SKIP_DIRS = {"__pycache__", "node_modules", "site-packages", "venv", "env",
              "build", "dist"}


def _smart_package_paths(max_depth=4, max_dirs=2000):
    """Parents of packages found under the project root (e.g. `src/`),
    followed by the directories that contain an `__init__.py`."""
    root = _project_root()
    if root in _SMART_PKG_CACHE:
        return _SMART_PKG_CACHE[root]
    parents, pkgs = [], []
    queue = [(root, 0)]
    seen = 0
    while queue and seen < max_dirs:
        d, depth = queue.pop(0)
        seen += 1
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        if d != root and "__init__.py" in names:
            pkgs.append(d)
            par = os.path.dirname(d)
            if par != root and par not in parents and \
                    not os.path.isfile(os.path.join(par, "__init__.py")):
                parents.append(par)
        if depth >= max_depth:
            continue
        for n in names:
            if n.startswith(".") or n in _SMART_SKIP_DIRS:
                continue
            sub = os.path.join(d, n)
            if os.path.isdir(sub) and not os.path.islink(sub) and \
                    not os.path.isfile(os.path.join(sub, "pyvenv.cfg")):
                queue.append((sub, depth + 1))
    out = parents + [p for p in pkgs if p not in parents]
    _SMART_PKG_CACHE[root] = out
    return out


def _search_bases():
    """Import roots in resolution order (project config aware)."""
    explicit = _cfg_paths("sys_path")
    if explicit:
        bases = explicit
    elif _SETTINGS["smart_sys_path"]:
        bases = [_project_root()] + _smart_parent_paths() + _smart_package_paths()
    else:
        bases = []
    out = []
    for b in bases + _cfg_paths("added_sys_path"):
        if b not in out:
            out.append(b)
    return out


def _is_stdlib(name):
    top = name.split(".")[0]
    return top in getattr(sys, "stdlib_module_names", ()) or top in sys.builtin_module_names


def _within_root(path):
    root = _project_root()
    try:
        return os.path.commonpath([root, os.path.abspath(path)]) == root
    except ValueError:
        return False


def _real_module(name):
    if name in _real_cache:
        return _real_cache[name]
    _real_cache[name] = None
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            mod = importlib.import_module(name)
        _real_cache[name] = RealValue(mod)
    except BaseException as e:  # noqa: B902 - imports may do anything
        if isinstance(e, KeyboardInterrupt):
            raise
    return _real_cache[name]


def _stub_only_module(bases, dotted):
    """A module that exists only as a `.pyi` stub (no runtime source)."""
    parts = [p for p in dotted.split(".") if p] if dotted else []
    if not parts or any(not p.isidentifier() for p in parts):
        return None
    for base in bases:
        path = os.path.join(base, *parts)
        for c in (path + ".pyi", os.path.join(path, "__init__.pyi")):
            if os.path.isfile(c):
                try:
                    return _load_stub(c)
                except Exception:
                    return None
    return None


def resolve_module(dotted, level, ctx):
    if level and level > 0:
        base = ctx.dir
        for _ in range(level - 1):
            base = os.path.dirname(base)
        if not _within_root(base):
            return None
        m = _static_module_at(base, dotted)
        if m is None:
            m = _stub_only_module([base], dotted)
        return m
    if not dotted:
        return None
    bases = _search_bases()
    for base in bases:
        local = _static_module_at(base, dotted)
        if local is not None:
            return local
    stub_bases = list(bases)
    if _SETTINGS["smart_sys_path"]:
        stub_bases.append(os.path.join(_project_root(), "stubs"))
    local = _stub_only_module(stub_bases, dotted)
    if local is not None:
        return local
    if not _is_stdlib(dotted):
        return None
    return _real_module(dotted)


def resolve_from(module, level, name, ctx):
    m = resolve_module(module, level, ctx)
    if m is not None:
        d = m.get_member(name)
        if d is not None:
            v = d.value()
            if v is not None:
                return v
    sub = (module + "." + name) if module else name
    return resolve_module(sub, level, ctx)


# Import-order simulation (circular imports).  `from X import name` executed
# while X is only partially initialised cannot see names X defines later.
_BLOCKED = set()
_LOAD_STATE = {}
# The file under analysis runs as __main__: when a module it imports imports it
# back, the re-executed copy sees that module only partially initialised.
_ENTRY = [None]
_CYCLE_POINT = {}
# `import X` executed while X is partially initialised: alias id -> (ctx, pos, dotted)
_PARTIAL = {}
# `from X import *` executed while X is partially initialised: stmt id -> (ctx, pos)
_STAR_LIMIT = {}


def _toplevel_stmts(stmts):
    for s in stmts:
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        yield s
        if isinstance(s, ast.Match):
            for c in s.cases:
                yield from _toplevel_stmts(c.body)
            continue
        for field in ("body", "handlers", "orelse", "finalbody"):
            sub = getattr(s, field, None)
            if isinstance(sub, list):
                for x in sub:
                    if isinstance(x, ast.ExceptHandler):
                        yield from _toplevel_stmts(x.body)
                    elif isinstance(x, ast.stmt):
                        yield from _toplevel_stmts([x])


def _defined_before(ctx, name, pos):
    scope = ctx.module_scope
    for d in scope.defs.get(name, []):
        if d.node is not None and d.pos < pos:
            return True
    for st in scope.star_defs():
        if st.pos < pos:
            try:
                if any(n == name for n, _ in scope.star_members(st)):
                    return True
            except Exception:
                pass
    return False


def _entry_view(ctx, target):
    st = _LOAD_STATE.get(id(target))
    entry = _ENTRY[0]
    if entry is None:
        return st
    if isinstance(st, list):
        if target is entry and ctx is not entry:
            # Cycle back to the entry file: every module still loading is
            # seen only up to its current import by the entry's re-run copy.
            for k, v in list(_LOAD_STATE.items()):
                if isinstance(v, list) and k != id(entry):
                    if k not in _CYCLE_POINT or v[0] < _CYCLE_POINT[k]:
                        _CYCLE_POINT[k] = v[0]
        return st
    if ctx is entry and id(target) in _CYCLE_POINT:
        return [_CYCLE_POINT[id(target)]]
    return st


def _load_module(ctx):
    key = id(ctx)
    if key in _LOAD_STATE:
        return
    cur = [(0, 0)]
    _LOAD_STATE[key] = cur
    try:
        for stmt in _toplevel_stmts(getattr(ctx.tree, "body", [])):
            cur[0] = _start(stmt)
            if isinstance(stmt, ast.Import):
                for a in stmt.names:
                    parts = a.name.split(".")
                    bound = len(parts) if a.asname else 1
                    for i in range(1, len(parts) + 1):
                        dotted = ".".join(parts[:i])
                        m = resolve_module(dotted, 0, ctx)
                        if isinstance(m, StaticModule):
                            _load_module(m.ctx)
                            st = _entry_view(ctx, m.ctx)
                            if isinstance(st, list) and (i >= bound if a.asname is None else i == bound):
                                localname = a.asname if a.asname else dotted
                                _PARTIAL[(id(a), localname)] = (
                                    m.ctx, st[0],
                                    (lambda attr, _d=dotted: resolve_module(_d + "." + attr, 0, ctx) is not None))
            elif isinstance(stmt, ast.ImportFrom):
                module, level = stmt.module or "", stmt.level
                m = resolve_module(module, level, ctx)
                if not isinstance(m, StaticModule):
                    continue
                _load_module(m.ctx)
                st = _entry_view(ctx, m.ctx)
                for a in stmt.names:
                    if a.name == "*" or not isinstance(st, list) or not _defined_before(m.ctx, a.name, st[0]):
                        sub = (module + "." + a.name) if module else a.name
                        sm = resolve_module(sub, level, ctx) if a.name != "*" else None
                        if isinstance(sm, StaticModule) and sm is not m:
                            _load_module(sm.ctx)
                            sst = _entry_view(ctx, sm.ctx)
                            if isinstance(sst, list):
                                _PARTIAL[(id(a), a.asname or a.name)] = (
                                    sm.ctx, sst[0],
                                    (lambda attr, _s=sub, _l=level: resolve_module(_s + "." + attr, _l, ctx) is not None))
                if not isinstance(st, list):
                    continue
                for a in stmt.names:
                    if a.name == "*":
                        _STAR_LIMIT[id(stmt)] = (m.ctx, st[0])
                        continue
                    if _defined_before(m.ctx, a.name, st[0]):
                        continue
                    sub = (module + "." + a.name) if module else a.name
                    if resolve_module(sub, level, ctx) is not None:
                        continue
                    _BLOCKED.add(id(a))
    finally:
        _LOAD_STATE[key] = "done"


def simulate_imports(ctx):
    try:
        _load_module(ctx)
    except (RecursionError, Exception):
        pass


def _static_member(m, name):
    return m.ctx.module_scope.find(name, None)


# ---------------------------------------------------------------------------
# Cursor context
# ---------------------------------------------------------------------------

def _is_ident_char(c):
    return c == "_" or c.isalnum()


def _match_open(s, close_idx):
    pairs = {")": "(", "]": "[", "}": "{"}
    stack = []
    i = close_idx
    while i >= 0:
        c = s[i]
        if c in pairs:
            stack.append(pairs[c])
        elif c in "([{":
            if not stack or stack[-1] != c:
                return None
            stack.pop()
            if not stack:
                return i
        elif c in "\"'":
            k = s.rfind(c, 0, i)
            if k < 0:
                return None
            i = k
        i -= 1
    return None


def scan_expr_start(s, end):
    i = end
    while True:
        if i > 0 and s[i - 1] in ")]}":
            j = _match_open(s, i - 1)
            if j is None:
                return None
            i = j
            if i > 0 and (_is_ident_char(s[i - 1]) or s[i - 1] in ")]}"):
                continue
            if i > 0 and s[i - 1] == ".":
                i -= 1
                continue
            break
        elif i > 0 and s[i - 1] in "\"'":
            q = s[i - 1]
            k = s.rfind(q, 0, i - 1)
            if k < 0:
                return None
            i = k
            while i > 0 and s[i - 1] in "rRbBfFuU" and (i < 2 or not _is_ident_char(s[i - 2])):
                i -= 1
            break
        elif i > 0 and _is_ident_char(s[i - 1]):
            while i > 0 and _is_ident_char(s[i - 1]):
                i -= 1
            if i > 0 and s[i - 1] == ".":
                i -= 1
                continue
            break
        else:
            break
    return i


def in_comment_or_string(s):
    quote = None
    i = 0
    while i < len(s):
        c = s[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if s.startswith(quote, i):
                i += len(quote)
                quote = None
                continue
        else:
            if c == "#":
                return True
            if c in "\"'":
                quote = s[i:i + 3] if s[i:i + 3] in ('"""', "'''") else c
                i += len(quote)
                continue
        i += 1
    return quote is not None


def _line_indent(line):
    return len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip())


def find_scope_chain(ctx, lines, line, col):
    cur_line_text = lines[line - 1]
    before = cur_line_text[:col]
    if before.strip():
        cursor_indent = _line_indent(cur_line_text)
    else:
        cursor_indent = len(before.expandtabs(4))

    def contains(node):
        if line <= node.lineno:
            return False
        if line <= node.end_lineno:
            return True
        if cursor_indent <= node.col_offset:
            return False
        for ln in range(node.end_lineno + 1, line):
            t = lines[ln - 1]
            st = t.strip()
            if not st or st.startswith("#"):
                continue
            if _line_indent(t) <= node.col_offset:
                return False
        return True

    def iter_child_defs(node):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                yield child
            elif isinstance(child, (ast.stmt, ast.excepthandler, ast.match_case)):
                yield from iter_child_defs(child)

    scope = ctx.module_scope
    node = ctx.tree
    while True:
        found = None
        for c in iter_child_defs(node):
            if contains(c):
                found = c
        if found is None:
            break
        scope = Scope(found, scope, ctx)
        node = found
    return scope


# ---------------------------------------------------------------------------
# Completion
# ---------------------------------------------------------------------------

def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    if _SETTINGS["case_insensitive"]:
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
    name = item["name"]
    if item["type"] == "keyword":
        g = 3
    elif name.startswith("__") and name.endswith("__"):
        g = 2
    elif name.startswith("_"):
        g = 1
    else:
        g = 0
    return (g, name.lower(), name)


def visible_names(scope, line, col):
    result = {}
    s = scope
    first = True
    while s is not None:
        if first or not s.is_class:
            entries = {}
            order = []
            for d in s.def_list():
                if not d.visible_at(line, col):
                    continue
                if d.kind == "star":
                    for n, target in s.star_members(d):
                        order.append((d.pos, n, StarDef(n, d, target)))
                else:
                    order.append((d.pos, d.name, d))
            order.sort(key=lambda x: x[0])
            for _, n, d in order:
                entries[n] = d
            for n, d in entries.items():
                if n not in result:
                    result[n] = d
        first = False
        s = s.parent
    kws = set(keyword.kwlist)
    for n in dir(builtins):
        if n not in result and n not in kws:
            d = builtin_def(n)
            if d is not None:
                result[n] = d
    return result


_IMPORT_RE = re.compile(r"^\s*import\s+(.*)$")
_FROM_MOD_RE = re.compile(r"^\s*from\s+(\.*)\s*([\w.]*)$")
_FROM_NAMES_RE = re.compile(r"^\s*from\s+(\.*)\s*([\w.]*)\s+import\s+(.*)$")


def _top_level_modules():
    names = {}
    for root in _search_bases():
        _add_top_level(root, names)
    for n in list(getattr(sys, "stdlib_module_names", ())) + list(sys.builtin_module_names):
        if n.isidentifier():
            names.setdefault(n, None)
    return list(names)


def _add_top_level(root, names):
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        entries = []
    for e in entries:
        full = os.path.join(root, e)
        if e.endswith(".py") and os.path.isfile(full):
            n = e[:-3]
            if n.isidentifier() and n != "__init__":
                names[n] = None
        elif e.isidentifier() and os.path.isdir(full):
            if os.path.isfile(os.path.join(full, "__init__.py")) or _is_namespace_dir(full):
                names.setdefault(e, None)


def _submodule_names(m):
    out = []
    if isinstance(m, StaticModule):
        d = m.pkg_dir
        if not d:
            return out
        try:
            entries = sorted(os.listdir(d))
        except OSError:
            return out
        for e in entries:
            full = os.path.join(d, e)
            if e.endswith(".py") and os.path.isfile(full):
                n = e[:-3]
                if n.isidentifier() and n != "__init__":
                    out.append(n)
            elif e.isidentifier() and os.path.isdir(full) and (
                    os.path.isfile(os.path.join(full, "__init__.py")) or _is_namespace_dir(full)):
                out.append(e)
        return out
    obj = getattr(m, "obj", None)
    path = getattr(obj, "__path__", None) if inspect.ismodule(obj) else None
    if path:
        try:
            import pkgutil
            out = [i.name for i in pkgutil.iter_modules(list(path))]
        except Exception:
            out = []
    return out


def _module_entry(n):
    return {"type": "module", "description": "module %s" % n}


def _mod_items(names, prefix, fuzzy):
    out = []
    for n in names:
        if matches(n, prefix, fuzzy):
            e = _module_entry(n)
            out.append({"name": n, "complete": n[len(prefix):], "type": e["type"],
                        "description": e["description"]})
    return out


def _module_names_for(dots, dotted, prefix, fuzzy, ctx):
    """Completion of a (possibly relative) module path ending with `prefix`."""
    parts = dotted.split(".")
    parent = ".".join(parts[:-1])
    level = len(dots)
    if not parent and not level:
        return _mod_items(_top_level_modules(), prefix, fuzzy)
    m = resolve_module(parent, level, ctx) if (parent or level) else None
    if m is None:
        return []
    return _mod_items(_submodule_names(m), prefix, fuzzy)


def import_completions(ctx, before, prefix, fuzzy):
    """Return completions for import statements, or None if not in one."""
    m = _FROM_NAMES_RE.match(before)
    if m:
        dots, module, rest = m.groups()
        seg = rest.split(",")[-1].strip().lstrip("(").strip()
        if seg != prefix:
            return []
        mod = resolve_module(module, len(dots), ctx) if (module or dots) else None
        if mod is None:
            return []
        items = {}
        try:
            if isinstance(mod, StaticModule):
                members = mod.exported()
            else:
                obj = getattr(mod, "obj", None)
                all_ = getattr(obj, "__all__", None)
                if all_ is not None:
                    members = {n: RealMemberDef(n, obj) for n in all_
                               if isinstance(n, str) and hasattr(obj, n)}
                else:
                    members = {n: d for n, d in mod.members().items() if not n.startswith("_")}
        except Exception:
            members = {}
        for n, d in members.items():
            if matches(n, prefix, fuzzy):
                try:
                    t, desc = d.entry()
                except Exception:
                    t, desc = "statement", "statement"
                items[n] = {"name": n, "complete": n[len(prefix):], "type": t,
                            "description": desc}
        for it in _mod_items(_submodule_names(mod), prefix, fuzzy):
            if not it["name"].startswith("_"):
                items.setdefault(it["name"], it)
        return list(items.values())
    m = _FROM_MOD_RE.match(before)
    if m:
        dots, dotted = m.groups()
        if not dotted.endswith(prefix):
            return []
        return _module_names_for(dots, dotted, prefix, fuzzy, ctx)
    m = _IMPORT_RE.match(before)
    if m:
        seg = m.group(1).split(",")[-1].strip()
        if not re.fullmatch(r"[\w.]*", seg) or not seg.endswith(prefix):
            return []
        return _mod_items_for_import(seg, prefix, fuzzy, ctx)
    return None


def _mod_items_for_import(seg, prefix, fuzzy, ctx):
    return _module_names_for("", seg, prefix, fuzzy, ctx)


def complete(path, text, line, col, fuzzy):
    lines = text.split("\n")
    lines = [l[:-1] if l.endswith("\r") else l for l in lines]
    if line < 1 or line > len(lines):
        raise UsageError("line %d out of range (file has %d lines)" % (line, len(lines)))
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise UsageError("column %d out of range (line has %d characters)" % (col, len(cur)))

    before = cur[:col]
    if in_comment_or_string(before):
        return []
    i = col
    while i > 0 and _is_ident_char(before[i - 1]):
        i -= 1
    prefix = before[i:]
    if prefix and prefix[0].isdigit():
        return []

    ctx = ModuleCtx(path, "\n".join(lines))
    _static_cache[os.path.abspath(path)] = StaticModule(ctx)
    _ENTRY[0] = ctx
    simulate_imports(ctx)
    imp = import_completions(ctx, before, prefix, fuzzy)
    if imp is not None:
        imp.sort(key=sort_key)
        return imp
    scope = find_scope_chain(ctx, lines, line, col)
    _set_cursor(lines, line, col)

    items = []
    if i > 0 and before[i - 1] == ".":
        start = scan_expr_start(before, i - 1)
        if start is None:
            return []
        expr_src = before[start:i - 1].strip()
        if not expr_src:
            return []
        try:
            expr = ast.parse(expr_src, mode="eval").body
        except (SyntaxError, ValueError):
            return []
        members = {}
        static_vals = list(infer_all(expr, scope, (line, col)))
        for value in static_vals:
            try:
                ms = value.members()
            except Exception:
                ms = {}
            for n, d in ms.items():
                members.setdefault(n, d)
        if not static_vals and _NAMESPACES and isinstance(expr, ast.Name):
            entry = _runtime_names().get(expr.id)
            attrs = entry.get("attributes") if isinstance(entry, dict) else None
            if isinstance(attrs, list):
                for a in attrs:
                    if isinstance(a, str) and a.isidentifier() and a not in members:
                        members[a] = _RuntimeEntry({"type": _runtime_type(entry)})
        for n, d in members.items():
            if matches(n, prefix, fuzzy):
                items.append((n, d))
        keywords = []
    else:
        visible = visible_names(scope, line, col)
        for n, d in visible.items():
            if matches(n, prefix, fuzzy):
                items.append((n, d))
        keywords = [k for k in keyword.kwlist if matches(k, prefix, fuzzy)]
        taken = set(visible) | set(keywords)
        for n, entry in _runtime_names().items():
            if n not in taken and matches(n, prefix, fuzzy):
                taken.add(n)
                items.append((n, _RuntimeEntry(entry)))

    out = []
    for n, d in items:
        try:
            t, desc = d.entry()
        except Exception:
            t, desc = "statement", "statement"
        out.append({"name": n, "complete": n[len(prefix):], "type": t, "description": desc})
    for k in keywords:
        out.append({"name": k, "complete": k[len(prefix):], "type": "keyword", "description": k})
    out.sort(key=sort_key)
    return out


# ---------------------------------------------------------------------------
# Definitions output (infer / goto)
# ---------------------------------------------------------------------------

_ROOT = [None]


class NotAName(Exception):
    pass


def _set_cursor(lines, line, col, pos=None):
    cur = lines[line - 1]
    before = cur[:col]
    indent = _line_indent(cur) if before.strip() else len(before.expandtabs(4))
    _CURSOR.clear()
    _CURSOR.update(pos=pos or (line, col), lines=lines, indent=indent)


def _rel(path):
    root = _ROOT[0] or os.getcwd()
    try:
        rel = os.path.relpath(os.path.abspath(path), root)
    except ValueError:
        return os.path.abspath(path)
    if rel == ".." or rel.startswith(".." + os.sep):
        # Outside the project (e.g. reached through an extra sys.path entry).
        return os.path.abspath(path)
    return rel.replace(os.sep, "/")


def _module_name(ctx):
    rel = _rel(ctx.path)
    if rel.endswith(".pyi"):
        rel = rel[:-4]
        if rel.startswith("stubs/"):
            rel = rel[6:]
    elif rel.endswith(".py"):
        rel = rel[:-3]
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _qual(scope):
    names = []
    s = scope
    while s is not None and not s.is_module:
        n = getattr(s.node, "name", None)
        if n:
            names.append(n)
        s = s.parent
    ctx = scope.ctx
    return [_module_name(ctx)] + list(reversed(names))


def _ccol(lines, lineno, bcol):
    if lineno < 1 or lineno > len(lines):
        return bcol
    text = lines[lineno - 1]
    return len(text.encode("utf-8")[:bcol].decode("utf-8", "ignore"))


def _line_text(lines, lineno):
    return lines[lineno - 1] if 1 <= lineno <= len(lines) else ""


_DEF_KW = re.compile(r"(?:async\s+)?(?:def|class)\s+")


def _defname_col(ctx, node):
    text = _line_text(ctx.lines, node.lineno)
    c = _ccol(ctx.lines, node.lineno, node.col_offset)
    m = _DEF_KW.match(text, c)
    if m and text.startswith(node.name, m.end()):
        return m.end()
    i = text.find(node.name, c)
    return i if i >= 0 else c


def _alias_col(ctx, a):
    text = _line_text(ctx.lines, a.lineno)
    c = _ccol(ctx.lines, a.lineno, a.col_offset)
    if a.asname:
        m = re.compile(r"\bas\s+(" + re.escape(a.asname) + r")\b").search(text, c)
        if m:
            return m.start(1)
    return c


def _def_location(d):
    ctx = d.scope.ctx
    nn = d.name_node
    if isinstance(nn, (ast.Name, ast.arg)):
        return nn.lineno, _ccol(ctx.lines, nn.lineno, nn.col_offset)
    if isinstance(nn, ast.Attribute):
        return nn.end_lineno, _ccol(ctx.lines, nn.end_lineno, nn.end_col_offset) - len(nn.attr)
    if isinstance(nn, ast.alias):
        return nn.lineno, _alias_col(ctx, nn)
    node = d.node
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.lineno, _defname_col(ctx, node)
    if isinstance(node, ast.ExceptHandler) and d.name:
        text = _line_text(ctx.lines, node.lineno)
        m = re.compile(r"\bas\s+(" + re.escape(d.name) + r")\b").search(text)
        if m:
            return node.lineno, m.start(1)
    if node is not None:
        return node.lineno, _ccol(ctx.lines, node.lineno, node.col_offset)
    return 0, 0


def _stmt_text(ctx, node):
    if isinstance(node, (ast.For, ast.AsyncFor, ast.With, ast.AsyncWith, ast.ExceptHandler)):
        t = _line_text(ctx.lines, node.lineno).strip()
        return t[:-1].rstrip() if t.endswith(":") else t
    lines = ctx.lines
    if node.lineno == node.end_lineno:
        text = _line_text(lines, node.lineno)
        a = _ccol(lines, node.lineno, node.col_offset)
        b = _ccol(lines, node.lineno, node.end_col_offset)
        return text[a:b]
    parts = []
    for ln in range(node.lineno, node.end_lineno + 1):
        text = _line_text(lines, ln)
        if ln == node.lineno:
            text = text[_ccol(lines, ln, node.col_offset):]
        elif ln == node.end_lineno:
            text = text[:_ccol(lines, ln, node.end_col_offset)]
        parts.append(text.strip())
    return " ".join(p for p in parts if p)


def _func_desc(node):
    try:
        params = ast.unparse(node.args)
    except Exception:
        params = "..."
    return "def %s(%s)" % (node.name, params)


def _doc(node):
    try:
        return ast.get_docstring(node) or ""
    except Exception:
        return ""


def _mkjson(name, typ, full_name, module_path, line, column, description, docstring):
    return {"name": name, "type": typ, "full_name": full_name, "module_path": module_path,
            "line": line, "column": column, "description": description,
            "docstring": docstring}


def _node_json(node, scope, typ=None):
    ctx = scope.ctx
    name = node.name
    if isinstance(node, ast.ClassDef):
        t, desc = "class", "class %s" % name
    else:
        t, desc = "function", _func_desc(node)
    if typ == "instance":
        t, desc = "instance", "instance of %s" % name
    full = ".".join([p for p in _qual(scope) if p] + [name])
    return _mkjson(name, t, full, _rel(ctx.path), node.lineno, _defname_col(ctx, node), desc,
                   _doc(node))


def _real_full_name(obj, name):
    mod = getattr(obj, "__module__", None)
    qn = getattr(obj, "__qualname__", None) or getattr(obj, "__name__", None) or name
    if inspect.ismodule(obj):
        return obj.__name__
    if mod:
        return "%s.%s" % (mod, qn)
    return qn


def value_json(v, name=None):
    if isinstance(v, InstanceValue):
        c = v.cls
        if isinstance(c, ClassValue):
            return _node_json(c.node, c.parent_scope, "instance")
        obj = c.obj
        if obj is type(None):
            return _mkjson("None", "instance", "builtins.None", "", 0, 0, "instance of None", "")
        if inspect.isclass(obj):
            n = obj.__name__
            return _mkjson(n, "instance", _real_full_name(obj, n), "", 0, 0, "instance of %s" % n, "")
        return None
    if isinstance(v, ClassValue):
        return _node_json(v.node, v.parent_scope)
    if isinstance(v, FuncValue):
        return _node_json(v.node, v.scope)
    if isinstance(v, StaticModule):
        full = _module_name(v.ctx)
        return _mkjson(full.split(".")[-1] if full else (name or ""), "module", full,
                       _rel(v.ctx.path), 1, 0, "module %s" % full, _doc(v.ctx.tree))
    if isinstance(v, RealValue):
        obj = v.obj
        if inspect.ismodule(obj):
            n = obj.__name__
            return _mkjson(n.split(".")[-1], "module", n, "", 0, 0, "module %s" % n, "")
        n = getattr(obj, "__name__", None) or name or ""
        if inspect.isclass(obj):
            return _mkjson(n, "class", _real_full_name(obj, n), "", 0, 0, "class %s" % n, "")
        t, _ = entry_for_value(n, v)
        if t == "function":
            return _mkjson(n, "function", _real_full_name(obj, n), "", 0, 0, "def %s(...)" % n, "")
        if obj is None:
            return _mkjson("None", "instance", "builtins.None", "", 0, 0, "instance of None", "")
        tn = type(obj).__name__
        return _mkjson(tn, "instance", _real_full_name(type(obj), tn), "", 0, 0,
                       "instance of %s" % tn, "")
    return None


def def_json(d):
    if isinstance(d, StarDef):
        return def_json(d.target)
    if isinstance(d, StubbedDef):
        return def_json(d.runtime)
    if d.scope is None or isinstance(d, RealMemberDef) or d.kind == "value":
        out = []
        for v in d.values():
            j = value_json(v, d.name)
            if j is not None:
                if d.kind == "value" and d.name in ("True", "False", "None"):
                    pass
                elif not (isinstance(v, InstanceValue)):
                    j["name"] = d.name if j["type"] != "module" else j["name"]
                out.append(j)
        return out
    k = d.kind
    if k in ("func", "class"):
        return [_node_json(d.node, d.scope)]
    ctx = d.scope.ctx
    line, col = _def_location(d)
    qual = _qual(d.qual_scope or d.scope)
    full = ".".join([p for p in qual if p] + [d.name])
    if k == "param":
        typ = "param"
        desc = "param %s" % d.name
    elif k in ("import", "from"):
        desc = _stmt_text(ctx, d.node)
        typ = "module"
        if k == "from":
            vals = d.values()
            if vals:
                typ = entry_for_value(d.name, vals[0])[0]
                if typ == "statement":
                    typ = "instance"
    else:
        typ = "statement"
        desc = _stmt_text(ctx, d.node) if d.node is not None else d.name
    return [_mkjson(d.name, typ, full, _rel(ctx.path), line, col, desc, "")]


# ---------------------------------------------------------------------------
# Cursor resolution
# ---------------------------------------------------------------------------

def _scopes(scope):
    s = scope
    while s is not None:
        yield s
        s = s.parent


def _def_by_node(scope, pred):
    for s in _scopes(scope):
        for d in s.def_list():
            if pred(d):
                return d
    return None


def _find_cursor_node(ctx, line, start, word):
    lines = ctx.lines
    parents = {}
    found = None
    for node in ast.walk(ctx.tree):
        for c in ast.iter_child_nodes(node):
            parents[id(c)] = node
    for node in ast.walk(ctx.tree):
        ln = getattr(node, "lineno", None)
        if ln is None:
            continue
        if isinstance(node, ast.Name):
            if ln == line and node.id == word and _ccol(lines, ln, node.col_offset) == start:
                return node, parents
        elif isinstance(node, ast.Attribute):
            if (node.end_lineno == line and node.attr == word
                    and _ccol(lines, line, node.end_col_offset) - len(word) == start):
                return node, parents
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if ln == line and node.name == word and _defname_col(ctx, node) == start:
                found = node
        elif isinstance(node, ast.arg):
            if ln == line and node.arg == word and _ccol(lines, ln, node.col_offset) == start:
                return node, parents
        elif isinstance(node, ast.alias):
            if ln != line:
                continue
            if node.asname == word and _alias_col(ctx, node) == start:
                return node, parents
            c = _ccol(lines, ln, node.col_offset)
            if not node.asname and c <= start < c + len(node.name):
                return node, parents
        elif isinstance(node, ast.ExceptHandler):
            if node.name == word and ln == line:
                text = _line_text(lines, ln)
                m = re.compile(r"\bas\s+(" + re.escape(word) + r")\b").search(text)
                if m and m.start(1) == start:
                    return node, parents
    return found, parents


def _resolve_expr(expr, scope, pos):
    """Return (defs, values) for a Name / Attribute expression."""
    if isinstance(expr, ast.Name):
        defs, narrow, fs = lookup_all(expr.id, scope, pos)
        vals = []
        for d in defs:
            vals.extend(d.values())
        vals = unique_values(vals)
        if narrow:
            vals = apply_narrowing(vals, narrow, fs, pos)
        return defs, vals
    if isinstance(expr, ast.Attribute):
        defs = []
        vals = []
        if _partial_attr_hidden(expr, scope, pos):
            return [], []
        for base in infer_all(expr.value, scope, pos):
            try:
                m = base.get_member(expr.attr)
            except Exception:
                m = None
            if m is not None:
                defs.append(m)
                vals.extend(m.values())
        return defs, unique_values(_attr_narrow(expr, vals, scope, pos))
    return [], unique_values(infer_all(expr, scope, pos))


def follow_def(d, _seen=None):
    """Follow an import chain to the final definition (Def or StaticModule).

    Returns None if the chain cannot be followed to project source."""
    seen = _seen if _seen is not None else set()
    for _ in range(100):
        if id(d) in seen:
            return None
        seen.add(id(d))
        if isinstance(d, StubbedDef):
            d = d.runtime
            continue
        k = d.kind
        if k == "starred":
            d = d.target
            continue
        if k == "value" and isinstance(d.extra, StaticModule):
            return d.extra
        if k == "import":
            m = resolve_module(d.extra, 0, d.scope.ctx)
            return m if isinstance(m, StaticModule) else None
        if k == "from":
            if d.name_node is not None and id(d.name_node) in _BLOCKED:
                return None
            module, level, name = d.extra
            m = resolve_module(module, level, d.scope.ctx)
            if not isinstance(m, StaticModule):
                return None
            t = m.get_member(name)
            if t is None:
                return None
            d = t
            continue
        if isinstance(d, RealMemberDef) or d.scope is None:
            return None
        return d
    return None


_COMPS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _comprehension_binding(node, parents, scope, pos):
    """(defs, values) for a name bound by an enclosing comprehension."""
    name = node.id
    child = node
    cur = parents.get(id(node))
    while cur is not None and not isinstance(
            cur, (ast.stmt, ast.Lambda)):
        if isinstance(cur, _COMPS):
            gens = cur.generators
            # generator the cursor sits in (None: element expression)
            in_gen = None
            for i, g in enumerate(gens):
                if child is g:
                    in_gen = i
            if in_gen is not None:
                g = gens[in_gen]
                if _within(g.iter, node):
                    usable = gens[:in_gen]
                else:
                    usable = gens[:in_gen + 1]
            else:
                usable = gens
            for gi in range(len(usable) - 1, -1, -1):
                g = usable[gi]
                if not any(n.id == name for n in _name_nodes(g.target)):
                    continue
                if not isinstance(g.target, ast.Name):
                    return [], []
                vals = iter_values(g.iter, scope, pos)
                narrow = []
                for later in usable[gi:]:
                    for cond in later.ifs:
                        if in_gen is not None and later is gens[in_gen] and not (
                                (cond.end_lineno, cond.end_col_offset) <= pos):
                            continue
                        narrow.extend(_narrowings(cond, name, True))
                if narrow:
                    vals = apply_narrowing(unique_values(vals), narrow, scope, pos)
                return [], unique_values(vals)
        child = cur
        cur = parents.get(id(cur))
    return None


def _within(outer, inner):
    return any(n is inner for n in ast.walk(outer))


def navigate(path, text, line, col, mode, follow=False):
    lines = text.split("\n")
    lines = [l[:-1] if l.endswith("\r") else l for l in lines]
    if line < 1 or line > len(lines):
        raise UsageError("line %d out of range (file has %d lines)" % (line, len(lines)))
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise UsageError("column %d out of range (line has %d characters)" % (col, len(cur)))
    st = col
    while st > 0 and _is_ident_char(cur[st - 1]):
        st -= 1
    en = col
    while en < len(cur) and _is_ident_char(cur[en]):
        en += 1
    word = cur[st:en]
    if (not word or word[0].isdigit()
            or (keyword.iskeyword(word) and word not in ("True", "False", "None"))
            or in_comment_or_string(cur[:st])):
        raise NotAName("cursor is not on a name")

    ctx = _prepare_ctx(path, lines)
    defs, vals = _defs_at(ctx, lines, line, st, en, word, mode)
    out = _nav_output(defs, vals, mode, follow)
    if not out and _NAMESPACES and not cur[:st].rstrip().endswith("."):
        entry = _runtime_names().get(word)
        if entry is not None and not defs:
            out = [_runtime_def_json(word, entry)]
    return out


class _RuntimeEntry:
    def __init__(self, entry):
        self._e = entry

    def entry(self):
        t = _runtime_type(self._e)
        return t, "%s (runtime)" % t


def _runtime_type(entry):
    t = entry.get("type") if isinstance(entry, dict) else None
    return t if isinstance(t, str) and t else "instance"


def _runtime_names():
    """Merged namespace view: first namespace defining a key wins."""
    out = {}
    for ns in _NAMESPACES:
        if not isinstance(ns, dict):
            continue
        for k, v in ns.items():
            if isinstance(k, str) and k not in out:
                out[k] = v if isinstance(v, dict) else {}
    return out


def _runtime_def_json(word, entry):
    t = _runtime_type(entry)
    name = entry.get("name") if isinstance(entry.get("name"), str) and entry.get("name") else word
    mod = entry.get("module") if isinstance(entry.get("module"), str) else ""
    full = "%s.%s" % (mod, name) if mod else name
    val = entry.get("value") if isinstance(entry.get("value"), str) else ""
    return _mkjson(word, t, full, "", 0, 0, "%s (runtime)" % t, val)


def _prepare_ctx(path, lines):
    ctx = ModuleCtx(path, "\n".join(lines))
    _static_cache[os.path.abspath(path)] = StaticModule(ctx)
    _ENTRY[0] = ctx
    simulate_imports(ctx)
    return ctx


def _defs_at(ctx, lines, line, st, en, word, mode):
    cur = lines[line - 1]
    scope = find_scope_chain(ctx, lines, line, st)
    pos = (line, st)
    _set_cursor(lines, line, st, pos)

    node, parents = _find_cursor_node(ctx, line, st, word)
    defs, vals = [], []
    comp = (_comprehension_binding(node, parents, scope, pos)
            if mode != "goto" and isinstance(node, ast.Name) else None)
    if comp is not None:
        defs, vals = comp
    elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
        d = _def_by_node(scope, lambda x: x.name_node is node)
        if d is not None:
            defs, vals = [d], d.values()
        else:
            defs, vals = _resolve_expr(ast.Name(id=word, ctx=ast.Load()), scope,
                                       (node.end_lineno, node.end_col_offset + 1))
    elif isinstance(node, (ast.Name, ast.Attribute)):
        defs, vals = _resolve_expr(node, scope, pos)
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        d = _def_by_node(scope, lambda x: x.node is node and x.kind in ("func", "class"))
        if d is None:
            d = Def(node.name, "class" if isinstance(node, ast.ClassDef) else "func", node, scope)
        defs, vals = [d], d.values()
    elif isinstance(node, ast.arg):
        func = parents.get(id(node))
        while func is not None and not isinstance(
                func, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            func = parents.get(id(func))
        if func is not None:
            fscope = Scope(func, scope, ctx)
            d = _def_by_node(fscope, lambda x: x.name_node is node)
            if d is not None:
                defs, vals = [d], d.values()
    elif isinstance(node, ast.alias):
        d = _def_by_node(scope, lambda x: x.name_node is node)
        if d is not None:
            defs, vals = [d], d.values()
    elif isinstance(node, ast.ExceptHandler):
        d = _def_by_node(scope, lambda x: x.node is node and x.kind == "except")
        if d is not None:
            defs, vals = [d], d.values()
    else:
        start = scan_expr_start(cur[:en], en)
        if start is not None:
            try:
                expr = ast.parse(cur[start:en].strip(), mode="eval").body
            except (SyntaxError, ValueError):
                expr = None
            if isinstance(expr, (ast.Name, ast.Attribute)):
                defs, vals = _resolve_expr(expr, scope, pos)
    return defs, vals


def _runtime_path_for_stub(sp):
    sp = os.path.abspath(sp)
    cands = [sp[:-1]]
    root = _project_root()
    stubs = os.path.join(root, "stubs")
    try:
        rel = os.path.relpath(sp, stubs)
    except ValueError:
        rel = ".."
    if not rel.startswith(".."):
        base = os.path.join(root, rel[:-4])
        if os.path.basename(base) == "__init__":
            cands.append(base + ".py")
        else:
            cands.append(base + ".py")
            cands.append(os.path.join(base, "__init__.py"))
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


def _runtime_for_stub_def(d):
    """Map a definition found in a `.pyi` stub to the runtime `.py` definition
    with the same qualified name, or return `d` if there is none."""
    try:
        if isinstance(d, StubbedDef) or d.scope is None or not _is_stub_ctx(d.scope.ctx):
            return d
        rp = _runtime_path_for_stub(d.scope.ctx.path)
        if rp is None:
            return d
        path = []
        sc = d.scope
        while sc is not None and not sc.is_module:
            if not isinstance(sc.node, ast.ClassDef):
                return d
            path.append(sc.node.name)
            sc = sc.parent
        path.reverse()
        m = _file_module(rp)
        if m is None:
            return d
        scope = m.ctx.module_scope
        for cname in path:
            cands = [x for x in scope.defs.get(cname, []) if x.kind == "class"]
            if not cands:
                return d
            scope = Scope(cands[-1].node, scope, scope.ctx)
        cands = [x for x in scope.defs.get(d.name, []) if x.node is not None]
        if not cands:
            return d
        same = [x for x in cands if x.kind == d.kind]
        return (same or cands)[-1]
    except Exception:
        return d


def _stub_backed(t):
    try:
        if isinstance(t, StubbedDef):
            return True
        if t.scope is None:
            return False
        path = os.path.abspath(t.scope.ctx.path)
        if path.endswith(".pyi"):
            return True
        base = os.path.splitext(path)[0]
        if os.path.isfile(base + ".pyi"):
            return True
        if os.path.basename(path) == "__init__.py" and \
                os.path.isfile(os.path.join(os.path.dirname(path), "__init__.pyi")):
            return True
        if _within_root(path):
            rel = os.path.relpath(base, _project_root())
            st = os.path.join(_project_root(), "stubs", rel)
            if os.path.isfile(st + ".pyi"):
                return True
            if os.path.basename(path) == "__init__.py" and \
                    os.path.isfile(os.path.join(os.path.dirname(st), "__init__.pyi")):
                return True
    except Exception:
        return False
    return False


def _nav_output(defs, vals, mode, follow):
    out = []
    if mode == "goto":
        for d in defs:
            try:
                d = _runtime_for_stub_def(d)
                tgt = follow_def(d) if follow else None
                if tgt is None and not follow and d.kind == "from":
                    # Names imported from a stub-backed module: goto lands on
                    # the definition (the .py source, or the stub when the
                    # definition only exists there).
                    t2 = follow_def(d)
                    if t2 is not None and not isinstance(t2, StaticModule) \
                            and _stub_backed(t2):
                        tgt = t2
                if tgt is not None and not isinstance(tgt, StaticModule):
                    tgt = _runtime_for_stub_def(tgt)
                if isinstance(tgt, StaticModule):
                    out.append(value_json(tgt))
                elif tgt is not None:
                    out.extend(def_json(tgt))
                else:
                    out.extend(def_json(d))
            except Exception:
                pass
    else:
        for v in vals:
            try:
                j = value_json(v)
            except Exception:
                j = None
            if j is not None:
                out.append(j)
    uniq = []
    seen = set()
    for j in out:
        k = json.dumps(j, sort_keys=True)
        if k not in seen:
            seen.add(k)
            uniq.append(j)
    uniq.sort(key=lambda j: (j["module_path"], j["line"], j["column"]))
    return uniq


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------

_KW_ARG_RE = re.compile(r"^\s*([A-Za-z_]\w*)\s*=(?!=)")


def _scan_open_brackets(s):
    """Return the stack of unclosed brackets [(char, offset)] at end of `s`,
    or None if the end of `s` is inside a string or comment."""
    stack = []
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == "#":
            j = s.find("\n", i)
            if j < 0:
                return None
            i = j + 1
            continue
        if c in "\"'":
            q = s[i:i + 3] if s[i:i + 3] in ('"""', "'''") else c
            j = i + len(q)
            while True:
                if j >= n:
                    return None
                if s[j] == "\\":
                    j += 2
                    continue
                if s.startswith(q, j):
                    j += len(q)
                    break
                if len(q) == 1 and s[j] == "\n":
                    j += 1
                    break
                j += 1
            i = j
            continue
        if c in "([{":
            stack.append((c, i))
        elif c in ")]}":
            if stack:
                stack.pop()
        i += 1
    return stack


def _split_args(s):
    parts = []
    depth = 0
    cur_start = 0
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c in "\"'":
            q = s[i:i + 3] if s[i:i + 3] in ('"""', "'''") else c
            j = i + len(q)
            while j < n and not s.startswith(q, j):
                j += 2 if s[j] == "\\" else 1
            i = j + len(q)
            continue
        if c == "#":
            j = s.find("\n", i)
            i = n if j < 0 else j
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "," and depth == 0:
            parts.append(s[cur_start:i])
            cur_start = i + 1
        i += 1
    parts.append(s[cur_start:])
    return parts


def _classify_arg(text):
    t = text.strip()
    if t.startswith("**"):
        return ("dstar", None)
    if t.startswith("*"):
        return ("star", None)
    m = _KW_ARG_RE.match(text)
    if m:
        return ("kw", m.group(1))
    return ("pos", None)


def _unparse(n):
    try:
        return ast.unparse(n)
    except Exception:
        return "..."


def _ast_params(node, drop_first):
    """[(rendered, kind, name)] for a function node."""
    a = node.args
    out = []
    positional = list(a.posonlyargs) + list(a.args)
    ndef = len(a.defaults)
    first = len(positional) - ndef
    for i, p in enumerate(positional):
        if drop_first and i == 0:
            continue
        r = p.arg
        if p.annotation is not None:
            r += ": " + _unparse(p.annotation)
        if i >= first:
            r += "=" + _unparse(a.defaults[i - first])
        kind = "posonly" if p in a.posonlyargs else "pos"
        out.append((r, kind, p.arg))
    if a.vararg is not None:
        r = "*" + a.vararg.arg
        if a.vararg.annotation is not None:
            r += ": " + _unparse(a.vararg.annotation)
        out.append((r, "vararg", a.vararg.arg))
    for p, dflt in zip(a.kwonlyargs, a.kw_defaults):
        r = p.arg
        if p.annotation is not None:
            r += ": " + _unparse(p.annotation)
        if dflt is not None:
            r += "=" + _unparse(dflt)
        out.append((r, "kwonly", p.arg))
    if a.kwarg is not None:
        r = "**" + a.kwarg.arg
        if a.kwarg.annotation is not None:
            r += ": " + _unparse(a.kwarg.annotation)
        out.append((r, "kwarg", a.kwarg.arg))
    return out


def _real_params(obj, drop_first=False):
    sig = inspect.signature(obj)
    out = []
    kinds = {inspect.Parameter.POSITIONAL_ONLY: "posonly",
             inspect.Parameter.POSITIONAL_OR_KEYWORD: "pos",
             inspect.Parameter.VAR_POSITIONAL: "vararg",
             inspect.Parameter.KEYWORD_ONLY: "kwonly",
             inspect.Parameter.VAR_KEYWORD: "kwarg"}
    for i, p in enumerate(sig.parameters.values()):
        if drop_first and i == 0:
            continue
        kind = kinds[p.kind]
        r = p.name
        if kind == "vararg":
            r = "*" + r
        elif kind == "kwarg":
            r = "**" + r
        if p.annotation is not inspect.Parameter.empty:
            r += ": " + inspect.formatannotation(p.annotation)
        if p.default is not inspect.Parameter.empty:
            r += "=" + repr(p.default)
        out.append((r, kind, p.name))
    ret = None
    if sig.return_annotation is not inspect.Signature.empty:
        ret = inspect.formatannotation(sig.return_annotation)
    return out, ret


def _param_index(params, before, current):
    for k, _ in before:
        if k in ("star", "dstar"):
            if current[0] == "pos":
                return None
    ck, cname = current
    vararg = next((i for i, p in enumerate(params) if p[1] == "vararg"), None)
    kwarg = next((i for i, p in enumerate(params) if p[1] == "kwarg"), None)
    if ck == "kw":
        for i, p in enumerate(params):
            if p[2] == cname and p[1] in ("pos", "kwonly"):
                return i
        return kwarg
    if ck == "star":
        return vararg
    if ck == "dstar":
        return kwarg
    if any(k == "kw" for k, _ in before):
        return None
    npos = sum(1 for k, _ in before if k == "pos")
    positional = [i for i, p in enumerate(params) if p[1] in ("posonly", "pos")]
    if npos < len(positional):
        return positional[npos]
    return vararg


def _is_method_node(func_node, scope):
    if not isinstance(scope.node, ast.ClassDef):
        return False
    decos = {d.id for d in func_node.decorator_list if isinstance(d, ast.Name)}
    return "staticmethod" not in decos


def _overloads(fv):
    node = fv.node
    try:
        defs = fv.scope.defs.get(node.name, [])
    except Exception:
        return [node]
    ov = []
    for d in defs:
        if d.kind == "func" and any(
                (isinstance(x, ast.Name) and x.id == "overload")
                or (isinstance(x, ast.Attribute) and x.attr == "overload")
                for x in d.node.decorator_list):
            ov.append(d.node)
    return ov or [node]


def _is_dataclass_node(node):
    for d in node.decorator_list:
        if isinstance(d, ast.Call):
            d = d.func
        if isinstance(d, ast.Name) and d.id == "dataclass":
            return True
        if isinstance(d, ast.Attribute) and d.attr == "dataclass":
            return True
    return False


def _dataclass_params(v, _seen=None):
    """[(rendered, kind, name)] synthesized __init__ params for a dataclass."""
    seen = _seen if _seen is not None else set()
    if id(v.node) in seen:
        return []
    seen.add(id(v.node))
    fields = {}
    order = []
    try:
        bases = v.bases()
    except Exception:
        bases = []
    for b in reversed(bases):
        if isinstance(b, ClassValue) and _is_dataclass_node(b.node):
            for item in _dataclass_params(b, seen):
                if item[2] not in fields:
                    order.append(item[2])
                fields[item[2]] = item
    kwonly = False
    for st in v.node.body:
        if not isinstance(st, ast.AnnAssign) or not isinstance(st.target, ast.Name):
            continue
        ann = st.annotation
        ann_s = _unparse(ann)
        if re.match(r"^(typing\.)?ClassVar\b", ann_s):
            continue
        if re.match(r"^(dataclasses\.)?KW_ONLY$", ann_s):
            kwonly = True
            continue
        name = st.target.id
        r = name + ": " + ann_s
        val = st.value
        if isinstance(val, ast.Call) and (
                (isinstance(val.func, ast.Name) and val.func.id == "field")
                or (isinstance(val.func, ast.Attribute) and val.func.attr == "field")):
            dflt = None
            skip = False
            for kw in val.keywords:
                if kw.arg == "default":
                    dflt = _unparse(kw.value)
                elif kw.arg == "default_factory":
                    dflt = "<factory>"
                elif kw.arg == "init" and isinstance(kw.value, ast.Constant) \
                        and kw.value.value is False:
                    skip = True
            if skip:
                continue
            if dflt is not None:
                r += "=" + dflt
        elif val is not None:
            r += "=" + _unparse(val)
        if name not in fields:
            order.append(name)
        fields[name] = (r, "kwonly" if kwonly else "pos", name)
    return [fields[n] for n in order]


def _sig_entries(v):
    """[(sort_key, name, params, ret, doc)] for a callable value."""
    out = []
    if isinstance(v, FuncValue):
        drop = _is_method_node(v.node, v.scope)
        for node in _overloads(v):
            ret = _unparse(node.returns) if node.returns is not None else None
            key = (_rel(v.scope.ctx.path), node.lineno)
            out.append((key, node.name, _ast_params(node, drop), ret, _doc(node)))
    elif isinstance(v, ClassValue):
        init = None
        try:
            m = v.members().get("__init__")
            if m is not None:
                for iv in m.values():
                    if isinstance(iv, FuncValue):
                        init = iv
                        break
        except Exception:
            init = None
        doc = _doc(v.node)
        key = (_rel(v.parent_scope.ctx.path), v.node.lineno)
        own_init = any(isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))
                       and st.name == "__init__" for st in v.node.body)
        if _is_dataclass_node(v.node) and not own_init:
            out.append((key, v.name, _dataclass_params(v), None, doc))
        elif init is None:
            out.append((key, v.name, [], None, doc))
        else:
            for node in _overloads(init):
                out.append((key, v.name, _ast_params(node, True), None, doc or _doc(node)))
    elif isinstance(v, RealValue) and callable(v.obj):
        obj = v.obj
        try:
            params, ret = _real_params(obj)
        except (TypeError, ValueError):
            return out
        name = getattr(obj, "__name__", "") or ""
        if inspect.isclass(obj):
            ret = None
        doc = inspect.getdoc(obj) or ""
        out.append((("", 0), name, params, ret, doc))
    return out


def signatures(path, text, line, col):
    lines = [l[:-1] if l.endswith("\r") else l for l in text.split("\n")]
    if line < 1 or line > len(lines):
        raise UsageError("line %d out of range (file has %d lines)" % (line, len(lines)))
    if col < 0 or col > len(lines[line - 1]):
        raise UsageError("column %d out of range (line has %d characters)"
                         % (col, len(lines[line - 1])))
    prefix = "\n".join(lines[:line - 1] + [lines[line - 1][:col]])
    stack = _scan_open_brackets(prefix)
    if not stack:
        return []
    paren = None
    for c, off in reversed(stack):
        if c == "(":
            paren = off
            break
    if paren is None:
        return []
    pline = prefix.count("\n", 0, paren) + 1
    pcol = paren - (prefix.rfind("\n", 0, paren) + 1)
    ltext = lines[pline - 1]
    head = ltext[:pcol]
    end = len(head.rstrip())
    start = scan_expr_start(head, end)
    if start is None or start >= end:
        return []
    callee = head[start:end]
    before_text = head[:start]
    if re.search(r"\b(def|class)\s*$", before_text):
        return []
    try:
        expr = ast.parse(callee.strip(), mode="eval").body
    except (SyntaxError, ValueError):
        return []
    if isinstance(expr, ast.Name) and keyword.iskeyword(expr.id):
        return []
    args = _split_args(prefix[paren + 1:])
    before = [_classify_arg(a) for a in args[:-1]]
    current = _classify_arg(args[-1])

    ctx = _prepare_ctx(path, lines)
    scope = find_scope_chain(ctx, lines, pline, start)
    pos = (pline, start)
    _set_cursor(lines, pline, start, pos)
    try:
        _, vals = _resolve_expr(expr, scope, pos)
    except Exception:
        vals = []
    entries = []
    for v in vals:
        try:
            entries.extend(_sig_entries(v))
        except Exception:
            pass
    entries.sort(key=lambda e: e[0])
    out = []
    seen = set()
    for _, name, params, ret, doc in entries:
        rendered = [p[0] for p in params]
        desc = "def %s(%s)" % (name, ", ".join(rendered))
        if ret:
            desc += " -> " + ret
        item = {"name": name, "params": rendered,
                "index": _param_index(params, before, current),
                "description": desc, "docstring": doc}
        k = json.dumps(item, sort_keys=True)
        if k not in seen:
            seen.add(k)
            out.append(item)
    return out


# ---------------------------------------------------------------------------
# Project files, names, search, references
# ---------------------------------------------------------------------------

_SKIP_DIRS = {"__pycache__", "node_modules", "site-packages"}


def _project_files():
    root = _project_root()
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames
                             if not d.startswith(".") and d not in _SKIP_DIRS
                             and not os.path.isfile(os.path.join(dirpath, d, "pyvenv.cfg")))
        for f in sorted(filenames):
            if f.endswith(".py"):
                out.append(os.path.join(dirpath, f))
    return out


def _read_text(path):
    try:
        with open(path, "rb") as fh:
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    if text.startswith("﻿"):
        text = text[1:]
    return text


def _file_module(path):
    key = os.path.abspath(path)
    m = _static_cache.get(key)
    if m is not None:
        return m
    text = _read_text(path)
    if text is None:
        return None
    m = StaticModule(ModuleCtx(key, text))
    _static_cache[key] = m
    return m


def _walk_defs(scope, all_scopes, out, class_assigns=True, imports=True):
    for d in scope.def_list():
        if d.kind == "star":
            continue
        if not imports and d.kind in ("import", "from"):
            continue
        if d.kind == "param" and not all_scopes:
            continue
        if not class_assigns and scope.is_class and d.kind not in ("func", "class"):
            continue
        out.append(d)
        if d.kind in ("func", "class"):
            if d.kind == "func" and not all_scopes:
                continue
            if d.kind == "class" or all_scopes:
                sub = Scope(d.node, scope, scope.ctx)
                if d.kind == "class" and not all_scopes:
                    _walk_defs(sub, False, out, class_assigns, imports)
                else:
                    _walk_defs(sub, all_scopes, out, class_assigns, imports)


def names_cmd(path, text, all_scopes):
    lines = [l[:-1] if l.endswith("\r") else l for l in text.split("\n")]
    ctx = _prepare_ctx(path, lines)
    defs = []
    if all_scopes:
        _walk_defs(ctx.module_scope, True, defs)
    else:
        defs = [d for d in ctx.module_scope.def_list() if d.kind != "star"]
    out = []
    for d in defs:
        try:
            js = def_json(d)
        except Exception:
            js = []
        for j in js[:1]:
            j["is_definition"] = True
            out.append(j)
    out.sort(key=lambda j: (j["line"], j["column"]))
    return out


def _search_targets(t, out):
    if isinstance(t, ast.Name):
        out.append(t)
    elif isinstance(t, (ast.Tuple, ast.List)):
        for e in t.elts:
            _search_targets(e, out)
    elif isinstance(t, ast.Starred):
        _search_targets(t.value, out)


def _search_collect(body, quals, out):
    """(name, kind, node, name_node, stmt, quals) for definitions in `body`
    (module or class level, including nested blocks; never function bodies)."""
    for st in body:
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append((st.name, "func", st, None, st, quals))
        elif isinstance(st, ast.ClassDef):
            out.append((st.name, "class", st, None, st, quals))
            _search_collect(st.body, quals + [st.name], out)
        elif isinstance(st, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = st.targets if isinstance(st, ast.Assign) else [st.target]
            names = []
            for t in targets:
                _search_targets(t, names)
            for n in names:
                out.append((n.id, "assign", st, n, st, quals))
        elif isinstance(st, (ast.For, ast.AsyncFor)):
            names = []
            _search_targets(st.target, names)
            for n in names:
                out.append((n.id, "assign", st, n, st, quals))
            _search_collect(st.body, quals, out)
            _search_collect(st.orelse, quals, out)
        elif isinstance(st, (ast.With, ast.AsyncWith)):
            for item in st.items:
                if item.optional_vars is not None:
                    names = []
                    _search_targets(item.optional_vars, names)
                    for n in names:
                        out.append((n.id, "assign", st, n, st, quals))
            _search_collect(st.body, quals, out)
        elif isinstance(st, (ast.If, ast.While)):
            _search_collect(st.body, quals, out)
            _search_collect(st.orelse, quals, out)
        elif isinstance(st, ast.Try) or (hasattr(ast, "TryStar") and isinstance(st, ast.TryStar)):
            _search_collect(st.body, quals, out)
            for h in st.handlers:
                _search_collect(h.body, quals, out)
            _search_collect(st.orelse, quals, out)
            _search_collect(st.finalbody, quals, out)


def _search_json(path, lines, item):
    name, kind, node, nn, stmt, quals = item
    rel = _rel(path)
    mod = rel[:-3] if rel.endswith(".py") else rel
    parts = [p for p in mod.split("/") if p]
    if parts and parts[-1] == "__init__":
        parts.pop()
    full = ".".join(parts + quals + [name])
    if kind in ("func", "class"):
        line = node.lineno
        text = lines[line - 1] if 0 < line <= len(lines) else ""
        m = re.compile(r"\b(?:def|class)\s+(" + re.escape(name) + r")\b").search(text)
        col = m.start(1) if m else node.col_offset
        if kind == "class":
            typ, desc = "class", "class %s" % name
        else:
            typ = "function"
            try:
                desc = _func_desc(node)
            except Exception:
                desc = "def %s()" % name
    else:
        line = nn.lineno
        try:
            col = _ccol(lines, nn.lineno, nn.col_offset)
        except Exception:
            col = nn.col_offset
        typ = "statement"
        try:
            desc = _stmt_text(types.SimpleNamespace(lines=lines), stmt)
        except Exception:
            desc = name
    return {"name": name, "type": typ, "full_name": full, "module_path": rel,
            "line": int(line), "column": int(col), "description": desc}


def search_cmd(query):
    q = query.lower()
    results = []
    try:
        files = _project_files()
    except Exception:
        files = []
    for f in files:
        text = _read_text(f)
        if text is None:
            continue
        try:
            tree = ast.parse(text)
        except Exception:
            try:
                tree = parse_tolerant(text)
            except Exception:
                continue
        lines = [l[:-1] if l.endswith("\r") else l for l in text.split("\n")]
        items = []
        try:
            _search_collect(tree.body, [], items)
        except Exception:
            pass
        seen = set()
        for item in items:
            n = item[0].lower()
            if q not in n:
                continue
            rank = 0 if n == q else (1 if n.startswith(q) else 2)
            j = None
            try:
                j = _search_json(f, lines, item)
            except Exception:
                j = None
            if j is None:
                continue
            k = (j["name"], j["line"], j["column"])
            if k in seen:
                continue
            seen.add(k)
            results.append((rank, j))
    results.sort(key=lambda r: (r[0], str(r[1]["module_path"]), r[1]["line"], r[1]["column"]))
    return [j for _, j in results]


def _scope_key(scope):
    if scope is None:
        return None
    path = os.path.abspath(scope.ctx.path) if scope.ctx is not None else ""
    if scope.is_module:
        return (path, 0, 0)
    n = scope.node
    return (path, getattr(n, "lineno", 0), getattr(n, "col_offset", 0))


def _identity(d):
    try:
        tgt = follow_def(d)
    except Exception:
        tgt = None
    if isinstance(tgt, StaticModule):
        return ("module", os.path.abspath(tgt.ctx.path))
    if isinstance(tgt, Def):
        d = tgt
    while isinstance(d, (StarDef, StubbedDef)):
        d = d.target if isinstance(d, StarDef) else d.runtime
    if isinstance(d, RealMemberDef):
        return ("real", id(d.owner), d.name)
    if d.scope is None:
        if d.kind == "import" or d.kind == "value":
            v = d.extra
            if isinstance(v, RealValue):
                return ("realval", id(v.obj), d.name)
        return ("builtin", d.name)
    if d.kind == "import":
        m = None
        try:
            m = resolve_module(d.extra, 0, d.scope.ctx)
        except Exception:
            pass
        if isinstance(m, StaticModule):
            return ("module", os.path.abspath(m.ctx.path))
        if isinstance(m, RealValue):
            return ("realmod", getattr(m.obj, "__name__", d.extra))
    return ("def", _scope_key(d.qual_scope or d.scope), d.name)


def _occurrences(ctx, word):
    """[(line, col, is_definition)] of `word` in ctx."""
    lines = ctx.lines
    out = []
    for node in ast.walk(ctx.tree):
        ln = getattr(node, "lineno", None)
        if ln is None:
            continue
        if isinstance(node, ast.Name) and node.id == word:
            out.append((ln, _ccol(lines, ln, node.col_offset),
                        not isinstance(node.ctx, ast.Load)))
        elif isinstance(node, ast.Attribute) and node.attr == word:
            el = node.end_lineno
            out.append((el, _ccol(lines, el, node.end_col_offset) - len(word),
                        not isinstance(node.ctx, ast.Load)))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                and node.name == word:
            out.append((ln, _defname_col(ctx, node), True))
        elif isinstance(node, ast.arg) and node.arg == word:
            out.append((ln, _ccol(lines, ln, node.col_offset), True))
        elif isinstance(node, ast.alias):
            if node.asname == word:
                out.append((ln, _alias_col(ctx, node), True))
            elif not node.asname and node.name.split(".")[0] == word:
                out.append((ln, _ccol(lines, ln, node.col_offset), True))
        elif isinstance(node, ast.ExceptHandler) and node.name == word:
            text = _line_text(lines, ln)
            m = re.compile(r"\bas\s+(" + re.escape(word) + r")\b").search(text)
            if m:
                out.append((ln, m.start(1), True))
    return sorted(set(out))


def _identities_at(ctx, line, col, word):
    try:
        defs, _ = _defs_at(ctx, ctx.lines, line, col, col + len(word), word, "goto")
    except Exception:
        return set()
    out = set()
    for d in defs:
        try:
            out.add(_identity(d))
        except Exception:
            pass
    return out


def references_cmd(path, text, line, col, scope):
    lines = [l[:-1] if l.endswith("\r") else l for l in text.split("\n")]
    if line < 1 or line > len(lines):
        raise UsageError("line %d out of range (file has %d lines)" % (line, len(lines)))
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise UsageError("column %d out of range (line has %d characters)" % (col, len(cur)))
    st = col
    while st > 0 and _is_ident_char(cur[st - 1]):
        st -= 1
    en = col
    while en < len(cur) and _is_ident_char(cur[en]):
        en += 1
    word = cur[st:en]
    if (not word or word[0].isdigit() or keyword.iskeyword(word)
            or in_comment_or_string(cur[:st])):
        raise NotAName("cursor is not on a name")
    ctx = _prepare_ctx(path, lines)
    target = _identities_at(ctx, line, st, word)
    if not target:
        return []
    target_abs = os.path.abspath(path)
    if scope == "project":
        files = [os.path.abspath(f) for f in _project_files()]
        if target_abs not in files:
            files.append(target_abs)
    else:
        files = [target_abs]
    results = []
    for f in files:
        if f == target_abs:
            fctx = ctx
        else:
            text_f = _read_text(f)
            if text_f is None or word not in text_f:
                continue
            m = _file_module(f)
            if m is None:
                continue
            fctx = m.ctx
            simulate_imports(fctx)
        for ln, c, is_def in _occurrences(fctx, word):
            if ln == line and c == st and f == target_abs:
                ok = True
            else:
                ids = _identities_at(fctx, ln, c, word)
                ok = bool(target) and bool(ids & target)
            if ok:
                results.append({"module_path": _rel(f), "line": ln, "column": c,
                                "is_definition": bool(is_def)})
    results.sort(key=lambda r: (r["module_path"], r["line"], r["column"]))
    return results


# ---------------------------------------------------------------------------
# Refactoring
# ---------------------------------------------------------------------------

class RefactorError(Exception):
    pass


def _valid_ident(n):
    return isinstance(n, str) and n.isidentifier() and not keyword.iskeyword(n)


class _Text:
    def __init__(self, text):
        self.text = text
        self.lines = text.split("\n")
        self.starts = []
        o = 0
        for l in self.lines:
            self.starts.append(o)
            o += len(l) + 1

    def off(self, line, col):
        if line < 1 or line > len(self.lines):
            raise UsageError("line %d out of range (file has %d lines)" % (line, len(self.lines)))
        ln = self.lines[line - 1]
        if ln.endswith("\r"):
            ln = ln[:-1]
        if col < 0 or col > len(ln):
            raise UsageError("column %d out of range (line has %d characters)" % (col, len(ln)))
        return self.starts[line - 1] + col

    def boff(self, line, bcol):
        l = self.lines[line - 1]
        return self.starts[line - 1] + len(l.encode("utf-8")[:bcol].decode("utf-8", "ignore"))

    def nstart(self, n):
        return self.boff(n.lineno, n.col_offset)

    def nend(self, n):
        return self.boff(n.end_lineno, n.end_col_offset)

    def line_end(self, line):
        return self.starts[line - 1] + len(self.lines[line - 1])

    def indent(self, line):
        l = self.lines[line - 1]
        return l[:len(l) - len(l.lstrip())]


def _apply_edits(text, edits):
    edits = sorted(set(edits), key=lambda e: (e[0], e[1]))
    out = []
    last = 0
    for s, e, new in edits:
        if s < last:
            raise RefactorError("overlapping edits")
        out.append(text[last:s])
        out.append(new)
        last = e
    out.append(text[last:])
    return "".join(out)


def _parse_or_fail(text, path):
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError) as e:
        raise RefactorError("cannot refactor %s: syntax error: %s" % (path, e))


def _parents(tree):
    par = {}
    for n in ast.walk(tree):
        for c in ast.iter_child_nodes(n):
            par[id(c)] = n
    return par


def _cursor_word(text, line, col):
    lines = [l[:-1] if l.endswith("\r") else l for l in text.split("\n")]
    if line < 1 or line > len(lines):
        raise UsageError("line %d out of range (file has %d lines)" % (line, len(lines)))
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise UsageError("column %d out of range (line has %d characters)" % (col, len(cur)))
    st = col
    while st > 0 and _is_ident_char(cur[st - 1]):
        st -= 1
    en = col
    while en < len(cur) and _is_ident_char(cur[en]):
        en += 1
    word = cur[st:en]
    if (not word or word[0].isdigit() or keyword.iskeyword(word)
            or in_comment_or_string(cur[:st])):
        raise NotAName("cursor is not on a name")
    return lines, st, word


# ----------------------------------------------------------------- rename

def _module_dotted(abspath):
    rel = _rel(abspath)
    if rel.endswith(".py"):
        rel = rel[:-3]
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if parts and parts[-1] == "__init__":
        parts.pop()
    return parts


def _module_at_import(ctx, tree, T, line, st, word):
    """If the cursor is on a module path component inside an import, return
    the resolved module file path."""
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if not (node.lineno <= line <= node.end_lineno):
            continue
        pos = T.starts[line - 1] + st
        if isinstance(node, ast.Import):
            for a in node.names:
                s = T.nstart(a)
                parts = a.name.split(".")
                o = s
                for i, p in enumerate(parts):
                    if o == pos and p == word:
                        return _resolve_mod_path(".".join(parts[:i + 1]), 0, ctx)
                    o += len(p) + 1
        else:
            m = re.compile(r"from\s+(\.*)\s*").match(T.text, T.nstart(node))
            if m and node.module:
                o = m.end()
                parts = node.module.split(".")
                for i, p in enumerate(parts):
                    if o == pos and p == word:
                        return _resolve_mod_path(".".join(parts[:i + 1]), node.level, ctx)
                    o += len(p) + 1
            for a in node.names:
                if T.nstart(a) == pos and a.name == word:
                    base = node.module or ""
                    full = (base + "." + word) if base else word
                    r = _resolve_mod_path(full, node.level, ctx)
                    if r:
                        return r
    return None


def _resolve_mod_path(dotted, level, ctx):
    try:
        m = resolve_module(dotted, level, ctx)
    except Exception:
        return None
    if isinstance(m, StaticModule) and m.ctx.path.endswith(".py"):
        return os.path.abspath(m.ctx.path)
    return None


def _file_package_parts(abspath):
    parts = _rel(abspath)[:-3].split("/") if _rel(abspath).endswith(".py") else []
    parts = [p for p in parts if p not in ("", ".")]
    return parts[:-1]


def _rename_module(modfile, new, files):
    root = _project_root()
    if not _within_root(modfile):
        raise RefactorError("cannot rename a module outside the project")
    if os.path.basename(modfile) == "__init__.py":
        old_path = os.path.dirname(modfile)
        new_path = os.path.join(os.path.dirname(old_path), new)
    else:
        old_path = modfile
        new_path = os.path.join(os.path.dirname(modfile), new + ".py")
    if os.path.exists(new_path):
        raise RefactorError("cannot rename: '%s' already exists" % _rel(new_path))
    old_parts = _module_dotted(modfile)
    if not old_parts:
        raise RefactorError("cannot rename the project root")
    old = old_parts[-1]
    k = len(old_parts) - 1
    changes = {}
    for f in files:
        text = _read_text(f)
        if text is None or old not in text:
            continue
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            continue
        T = _Text(text)
        edits = []
        bound = set()
        attr_rename = False
        pkg = _file_package_parts(f)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    parts = a.name.split(".")
                    if parts[:k + 1] == old_parts:
                        o = T.nstart(a) + sum(len(p) + 1 for p in parts[:k])
                        if T.text[o:o + len(old)] == old:
                            edits.append((o, o + len(old), new))
                        if not a.asname:
                            if k == 0:
                                bound.add(old)
                            else:
                                attr_rename = True
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    base = pkg[:len(pkg) - (node.level - 1)] if node.level - 1 <= len(pkg) else None
                    if base is None:
                        continue
                else:
                    base = []
                written = node.module.split(".") if node.module else []
                absmod = base + written
                if absmod[:k + 1] == old_parts and k - len(base) >= 0:
                    m = re.compile(r"from\s+(\.*)\s*").match(T.text, T.nstart(node))
                    if m:
                        wi = k - len(base)
                        o = m.end() + sum(len(p) + 1 for p in written[:wi])
                        if T.text[o:o + len(old)] == old:
                            edits.append((o, o + len(old), new))
                elif absmod == old_parts[:-1]:
                    for a in node.names:
                        if a.name == old:
                            o = T.nstart(a)
                            edits.append((o, o + len(old), new))
                            if not a.asname:
                                bound.add(old)
        if bound or attr_rename:
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and node.id in bound:
                    o = T.nstart(node)
                    edits.append((o, o + len(old), new))
                elif attr_rename and isinstance(node, ast.Attribute) and node.attr == old:
                    chain = []
                    cur = node
                    while isinstance(cur, ast.Attribute):
                        chain.append(cur.attr)
                        cur = cur.value
                    if isinstance(cur, ast.Name):
                        chain.append(cur.id)
                        chain.reverse()
                        if chain == old_parts:
                            e = T.nend(node)
                            edits.append((e - len(old), e, new))
        if edits:
            new_text = _apply_edits(text, edits)
            if new_text != text:
                changes[f] = (text, new_text)
    return changes, {_rel(old_path): _rel(new_path)}


def _rename_collides(fctx, lines, ln, c, new):
    try:
        scope = find_scope_chain(fctx, lines, ln, c)
    except Exception:
        return False
    first = True
    while scope is not None:
        if first or not scope.is_class:
            try:
                if scope.defs.get(new):
                    return True
            except Exception:
                pass
        first = False
        scope = scope.parent
    return False


def _aliased_import_sites(f, word, def_rels):
    """Positions of `word` in `from M import word as alias` where M is a
    module defining `word` (one of `def_rels`)."""
    if not def_rels:
        return []
    ftext = _read_text(f)
    if ftext is None or word not in ftext:
        return []
    m = _file_module(f)
    if m is None:
        return []
    ctx = m.ctx
    out = []
    for node in ast.walk(ctx.tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        for a in node.names:
            if a.name != word or not a.asname or a.asname == word:
                continue
            mod = resolve_module(node.module or "", node.level or 0, ctx)
            mpath = getattr(getattr(mod, "ctx", None), "path", None)
            if not mpath or _rel(mpath) not in def_rels:
                continue
            ln = getattr(a, "lineno", None)
            c = getattr(a, "col_offset", None)
            if ln is None or c is None:
                continue
            out.append((_rel(f), ln, c))
    return out


def _aliased_import_origin(ctx, line, st, word):
    """If (line, st) is the original name in `from M import word as alias`,
    return (path, line, col) of `word`'s definition in module M."""
    for node in ast.walk(ctx.tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        for a in node.names:
            if a.name != word or not a.asname:
                continue
            if getattr(a, "lineno", None) != line or getattr(a, "col_offset", None) != st:
                continue
            mod = resolve_module(node.module or "", node.level or 0, ctx)
            mctx = getattr(mod, "ctx", None)
            if mctx is None or not getattr(mctx, "path", None):
                return None
            for ln, c, is_def in _occurrences(mctx, word):
                if is_def:
                    return (mctx.path, ln, c)
            return None
    return None


def rename_cmd(path, text, line, col, new):
    if not _valid_ident(new):
        raise RefactorError("invalid identifier: %r" % new)
    lines, st, word = _cursor_word(text, line, col)
    target_abs = os.path.abspath(path)
    files = [os.path.abspath(f) for f in _project_files()]
    if target_abs not in files:
        files.append(target_abs)
    ctx = _prepare_ctx(path, lines)
    tree = ctx.tree
    T = _Text(text)
    modfile = _module_at_import(ctx, tree, T, line, st, word)
    if modfile is None:
        ids = _identities_at(ctx, line, st, word)
        for i in ids:
            if i[0] == "module":
                modfile = i[1]
    if modfile is None and os.path.splitext(os.path.basename(target_abs))[0] == word \
            and not ctx.module_scope.defs.get(word):
        pass
    if modfile is not None:
        if word == new:
            return {}, {}
        return _rename_module(modfile, new, files)
    if word == new:
        return {}, {}
    refs = None
    alias_src = _aliased_import_origin(ctx, line, st, word)
    if alias_src is not None:
        try:
            mtext = _read_text(alias_src[0])
            if mtext is not None:
                refs = references_cmd(alias_src[0], mtext, alias_src[1], alias_src[2],
                                      "project")
        except Exception:
            refs = None
    if refs is None:
        refs = references_cmd(path, text, line, col, "project")
    locs = {}
    for r in refs:
        locs.setdefault(r["module_path"], set()).add((r["line"], r["column"]))
    locs.setdefault(_rel(target_abs), set()).add((line, st))
    by_rel = {_rel(f): f for f in files}
    no_collide = set()
    def_rels = {r["module_path"] for r in refs if r.get("is_definition")}
    for f in files:
        try:
            for rel_pos in _aliased_import_sites(f, word, def_rels):
                locs.setdefault(rel_pos[0], set()).add(rel_pos[1:])
                no_collide.add(rel_pos)
        except Exception:
            pass
    changes = {}
    for rel, positions in sorted(locs.items()):
        f = by_rel.get(rel)
        if f is None:
            f = os.path.abspath(os.path.join(_project_root(), rel))
        if f == target_abs:
            ftext, fctx = text, ctx
        else:
            ftext = _read_text(f)
            if ftext is None:
                continue
            m = _file_module(f)
            fctx = m.ctx if m is not None else None
        FT = _Text(ftext)
        flines = [l[:-1] if l.endswith("\r") else l for l in ftext.split("\n")]
        edits = []
        for ln, c in sorted(positions):
            o = FT.starts[ln - 1] + c
            if ftext[o:o + len(word)] != word:
                continue
            prev = flines[ln - 1][:c].rstrip()
            if fctx is not None and not prev.endswith(".") \
                    and (rel, ln, c) not in no_collide \
                    and _rename_collides(fctx, flines, ln, c, new):
                raise RefactorError("cannot rename '%s' to '%s': name '%s' already exists in scope"
                                    % (word, new, new))
            edits.append((o, o + len(word), new))
        if edits:
            nt = _apply_edits(ftext, edits)
            if nt != ftext:
                changes[f] = (ftext, nt)
    return changes, {}


# ----------------------------------------------------------------- inline

_BINPREC = {ast.BitOr: 7, ast.BitXor: 8, ast.BitAnd: 9, ast.LShift: 10, ast.RShift: 10,
            ast.Add: 11, ast.Sub: 11, ast.Mult: 12, ast.Div: 12, ast.FloorDiv: 12,
            ast.Mod: 12, ast.MatMult: 12, ast.Pow: 14}
_ATOM = 17


def _expr_prec(node, src):
    if isinstance(node, (ast.NamedExpr, ast.Yield, ast.YieldFrom, ast.Starred)):
        return 0
    if isinstance(node, ast.Lambda):
        return 1
    if isinstance(node, ast.IfExp):
        return 2
    if isinstance(node, ast.BoolOp):
        return 3 if isinstance(node.op, ast.Or) else 4
    if isinstance(node, ast.UnaryOp):
        return 5 if isinstance(node.op, ast.Not) else 13
    if isinstance(node, ast.Compare):
        return 6
    if isinstance(node, ast.BinOp):
        return _BINPREC.get(type(node.op), 11)
    if isinstance(node, ast.Await):
        return 15
    if isinstance(node, ast.Tuple):
        return _ATOM if src.lstrip().startswith("(") else 0
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, complex)) \
            and not isinstance(node.value, bool):
        return 16  # cannot be used directly as attribute target (1.real)
    return _ATOM


def _required_prec(parent, child):
    if isinstance(parent, ast.BinOp):
        p = _BINPREC.get(type(parent.op), 11)
        if child is parent.left:
            return p + 1 if isinstance(parent.op, ast.Pow) else p
        return 13 if isinstance(parent.op, ast.Pow) else p + 1
    if isinstance(parent, ast.BoolOp):
        return (3 if isinstance(parent.op, ast.Or) else 4) + 1
    if isinstance(parent, ast.UnaryOp):
        return 5 if isinstance(parent.op, ast.Not) else 13
    if isinstance(parent, ast.Compare):
        return 7
    if isinstance(parent, (ast.Attribute, ast.Subscript)) and child is parent.value:
        return _ATOM
    if isinstance(parent, ast.Call) and child is parent.func:
        return _ATOM
    if isinstance(parent, ast.Await):
        return 16
    if isinstance(parent, ast.IfExp):
        return 2 if child is parent.orelse else 3
    if isinstance(parent, ast.Lambda):
        return 1
    if isinstance(parent, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Return, ast.Expr)):
        return 0
    return 1


def inline_cmd(path, text, line, col):
    lines, st, word = _cursor_word(text, line, col)
    tree = _parse_or_fail(text, path)
    T = _Text(text)
    par = _parents(tree)
    # Function / class definitions are never inlinable.
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == word:
            pass
    refs = references_cmd(path, text, line, col, "file")
    ctx = _ENTRY[0]
    pos_nodes = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and n.id == word:
            pos_nodes[(n.lineno, _ccol(lines, n.lineno, n.col_offset))] = n
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                and n.name == word:
            pos_nodes[(n.lineno, _defname_col(ctx, n))] = n
    cur_node = pos_nodes.get((line, st))
    if isinstance(cur_node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        raise RefactorError("cannot inline a function/class definition")
    defs = [r for r in refs if r["is_definition"]]
    uses = [r for r in refs if not r["is_definition"]]
    def_nodes = [pos_nodes.get((r["line"], r["column"])) for r in defs]
    if any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
           for n in def_nodes):
        raise RefactorError("cannot inline a function/class definition")
    if not defs:
        if isinstance(cur_node, ast.Name) and not isinstance(cur_node.ctx, ast.Load):
            def_nodes = [cur_node]
        else:
            raise RefactorError("cannot find a simple assignment to inline")
    if len(def_nodes) != 1:
        raise RefactorError("can only inline a variable assigned exactly once")
    dn = def_nodes[0]
    assign = par.get(id(dn)) if dn is not None else None
    if not (isinstance(dn, ast.Name) and isinstance(assign, ast.Assign)
            and len(assign.targets) == 1 and assign.targets[0] is dn):
        raise RefactorError("can only inline a simple assignment (x = <expr>)")
    if not uses:
        raise RefactorError("name has no references to inline")
    value = assign.value
    vsrc = text[T.nstart(value):T.nend(value)]
    vprec = _expr_prec(value, vsrc)
    multiline = "\n" in vsrc
    edits = []
    for r in uses:
        n = pos_nodes.get((r["line"], r["column"]))
        if not isinstance(n, ast.Name):
            raise RefactorError("cannot inline reference at %d:%d" % (r["line"], r["column"]))
        parent = par.get(id(n))
        need = _required_prec(parent, n)
        rep = vsrc
        if vprec < need or (multiline and not vsrc.lstrip().startswith(("(", "[", "{"))):
            rep = "(" + vsrc + ")"
        edits.append((T.nstart(n), T.nend(n), rep))
    # delete the definition statement
    s, e = T.nstart(assign), T.nend(assign)
    first_line, last_line = assign.lineno, assign.end_lineno
    before = text[T.starts[first_line - 1]:s]
    after = text[e:T.line_end(last_line)]
    after_s = after.strip()
    if not before.strip() and (not after_s or after_s.startswith("#")):
        owner = par.get(id(assign))
        body = None
        for fld in ("body", "orelse", "finalbody"):
            b = getattr(owner, fld, None)
            if isinstance(b, list) and assign in b:
                body = b
        ds = T.starts[first_line - 1]
        de = T.line_end(last_line) + 1 if last_line < len(T.lines) else T.line_end(last_line)
        if body is not None and len(body) == 1 and not isinstance(owner, ast.Module):
            edits.append((ds, T.line_end(last_line), before + "pass"))
        else:
            edits.append((ds, min(de, len(text)), ""))
    else:
        m = re.compile(r"\s*;\s*").match(text, e)
        if m:
            edits.append((s, m.end(), ""))
        else:
            edits.append((s, e, "pass"))
    nt = _apply_edits(text, edits)
    return ({os.path.abspath(path): (text, nt)} if nt != text else {}), {}


# -------------------------------------------------------- extract-variable

def _parse_until(s):
    m = re.fullmatch(r"\s*(\d+)\s*:\s*(\d+)\s*", s or "")
    if not m:
        raise UsageError("--until must be <line>:<col>")
    return int(m.group(1)), int(m.group(2))


def _selection(T, line, col, until):
    ul, uc = until
    s = T.off(line, col)
    if 1 <= ul <= len(T.lines):
        ln = T.lines[ul - 1]
        if ln.endswith("\r"):
            ln = ln[:-1]
        if uc == len(ln) + 1:
            # an end column one past the line end (1-based inclusive end)
            uc = len(ln)
    e = T.off(ul, uc)
    if e < s:
        raise RefactorError("selection end is before its start")
    return s, e


def _ev_tokens(text):
    import tokenize
    starts = [0]
    for ln in text.split("\n"):
        starts.append(starts[-1] + len(ln) + 1)
    skip = {tokenize.NEWLINE, tokenize.NL, tokenize.INDENT, tokenize.DEDENT,
            tokenize.COMMENT, tokenize.ENDMARKER}
    out = []
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type in skip:
            continue
        a = starts[tok.start[0] - 1] + tok.start[1]
        b = starts[tok.end[0] - 1] + tok.end[1]
        if b > a:
            out.append((a, b))
    return out


_ASSOC_OPS = (ast.Add, ast.Mult, ast.BitOr, ast.BitAnd, ast.BitXor)


def _ev_chain(tree, T, s, e):
    """A contiguous run of operands (not a prefix, which is a node itself) of
    an associative operator chain, e.g. `b + c` in `a + b + c`."""
    for n in ast.walk(tree):
        if isinstance(n, ast.BoolOp):
            vals = n.values
        elif isinstance(n, ast.BinOp) and isinstance(n.op, _ASSOC_OPS):
            vals = []
            cur = n
            while isinstance(cur, ast.BinOp) and type(cur.op) is type(n.op):
                vals.append(cur.right)
                cur = cur.left
            vals.append(cur)
            vals.reverse()
        else:
            continue
        if T.nend(n) < e or T.nstart(n) > s:
            continue
        starts = [T.nstart(v) for v in vals]
        ends = [T.nend(v) for v in vals]
        if s in starts and e in ends:
            i, j = starts.index(s), ends.index(e)
            if 0 < i < j:
                return n
    return None


def _ev_snap(text, T, tree, s0, e0, find):
    toks = _ev_tokens(text)
    first = next((t for t in toks if t[1] > s0), None)
    if first is None:
        return None
    s = first[0]
    cands = []
    before = [t for t in toks if t[0] < e0]
    if before:
        cands.append(before[-1][1])
    incl = [t for t in toks if t[0] <= e0]
    if incl and incl[-1][1] not in cands:
        cands.append(incl[-1][1])
    for e in cands:
        if e <= s:
            continue
        node = find(s, e)
        if node is not None:
            return node, s, e
    for e in cands:
        if e <= s:
            continue
        n = _ev_chain(tree, T, s, e)
        if n is not None:
            return n, s, e
    return None


def extract_variable_cmd(path, text, line, col, until, name):
    if not _valid_ident(name):
        raise RefactorError("invalid identifier: %r" % name)
    T = _Text(text)
    s0, e0 = _selection(T, line, col, until)
    tree = _parse_or_fail(text, path)
    par = _parents(tree)

    def find(s, e):
        for n in ast.walk(tree):
            if isinstance(n, ast.expr) and T.nstart(n) == s and T.nend(n) == e:
                return n
        return None

    def locate(s, e):
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if s >= e:
            return None, s, e
        node = find(s, e)
        if node is None and text[s] == "(" and text[e - 1] == ")":
            s2, e2 = s + 1, e - 1
            while s2 < e2 and text[s2].isspace():
                s2 += 1
            while e2 > s2 and text[e2 - 1].isspace():
                e2 -= 1
            node = find(s2, e2)
        return node, s, e

    node, s, e = locate(s0, e0)
    if node is None and e0 < len(text) and text[e0] not in "\n":
        # Accept an inclusive end position (the last selected character).
        node2, s2, e2 = locate(s0, e0 + 1)
        if node2 is not None:
            node, s, e = node2, s2, e2
    if node is None and s0 > 0 and text[s0 - 1] not in "\n" and \
            (text[s0 - 1].isalnum() or text[s0 - 1] in "_\"'([{"):
        # Tolerate a start column one past the expression's first character
        # (1-based start), with an exclusive or inclusive end position.
        for e1 in (e0, e0 + 1):
            if e1 > len(text) or (e1 > e0 and text[e0] == "\n"):
                continue
            node2, s2, e2 = locate(s0 - 1, e1)
            if node2 is not None and s2 == s0 - 1:
                node, s, e = node2, s2, e2
                break
    if node is None:
        # Snap the selection to whole tokens (a position inside or right
        # before a token selects that token; an end position at the start of
        # a token excludes it), then accept an exact expression or a
        # contiguous run of operands of an associative operator chain.
        try:
            res = _ev_snap(text, T, tree, s0, e0, find)
        except Exception:
            res = None
        if res is not None:
            node, s, e = res
    if s >= e:
        raise RefactorError("selection is not a complete expression")
    if node is None or isinstance(node, (ast.Starred, ast.Slice)) \
            or not isinstance(getattr(node, "ctx", ast.Load()), ast.Load):
        raise RefactorError("selection is not a complete expression")
    parent = par.get(id(node))
    if isinstance(parent, (ast.keyword, ast.arg, ast.comprehension)) and \
            getattr(parent, "target", None) is node:
        raise RefactorError("selection is not a complete expression")
    stmt = parent
    while stmt is not None and not isinstance(stmt, ast.stmt):
        stmt = par.get(id(stmt))
    if stmt is None:
        raise RefactorError("selection is not inside a statement")
    while isinstance(stmt, ast.If) and T.lines[stmt.lineno - 1].lstrip().startswith("elif"):
        up = par.get(id(stmt))
        if not isinstance(up, ast.stmt):
            break
        stmt = up
    expr_src = text[s:e]
    if isinstance(node, (ast.NamedExpr, ast.Yield, ast.YieldFrom)) or \
            ("\n" in expr_src and not expr_src.startswith(("(", "[", "{"))):
        expr_src = "(" + expr_src + ")"
    ind = T.indent(stmt.lineno)
    ins = T.starts[stmt.lineno - 1]
    nl = "\r\n" if T.lines[stmt.lineno - 1].endswith("\r") else "\n"
    edits = [(ins, ins, "%s%s = %s%s" % (ind, name, expr_src, nl)), (s, e, name)]
    nt = _apply_edits(text, edits)
    return {os.path.abspath(path): (text, nt)}, {}


# -------------------------------------------------------- extract-function

_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef,
                ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _bodies(node, anc):
    lists = []
    for fld in ("body", "orelse", "finalbody"):
        b = getattr(node, fld, None)
        if isinstance(b, list) and b and isinstance(b[0], ast.stmt):
            lists.append(b)
    for h in getattr(node, "handlers", None) or []:
        lists.append(h.body)
    for c in getattr(node, "cases", None) or []:
        lists.append(c.body)
    for b in lists:
        yield b, anc + [node]
        for st in b:
            yield from _bodies(st, anc + [node])


def _gap_ok(t):
    return all(not l.strip() or l.strip().startswith("#") for l in t.split("\n"))


def _scope_bindings(stmts, include_defs, skip=None):
    """Names bound directly in a scope body (not inside nested scopes)."""
    out = set()

    def visit(n):
        if skip is not None and id(n) in skip:
            return
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if include_defs:
                out.add(n.name)
            for d in getattr(n, "decorator_list", []):
                visit(d)
            return
        if isinstance(n, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            return
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            if include_defs:
                for a in n.names:
                    out.add(a.asname or a.name.split(".")[0])
            return
        if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load):
            out.add(n.id)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            out.add(n.name)
        elif isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name):
            out.add(n.target.id)
        for c in ast.iter_child_nodes(n):
            visit(c)

    for st in stmts:
        visit(st)
    return out


def _name_events(stmts):
    """Ordered list of (pos, kind, name) with kind 'load' or 'store' for names in
    the given statements, ignoring names local to nested scopes."""
    events = []

    def visit(n, stmt_end, nested_locals):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            args = n.args
            loc = set(nested_locals)
            for a in args.posonlyargs + args.args + args.kwonlyargs:
                loc.add(a.arg)
            if args.vararg:
                loc.add(args.vararg.arg)
            if args.kwarg:
                loc.add(args.kwarg.arg)
            body = n.body if isinstance(n.body, list) else [n.body]
            loc |= _scope_bindings(body, True) if isinstance(n.body, list) else set()
            if not isinstance(n, ast.Lambda):
                events.append(((n.lineno, n.col_offset), "store", n.name)) if not nested_locals else None
                for d in n.decorator_list:
                    visit(d, stmt_end, nested_locals)
            for d in args.defaults + [x for x in args.kw_defaults if x is not None]:
                visit(d, stmt_end, nested_locals)
            for b in body:
                visit(b, stmt_end, loc)
            return
        if isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            loc = set(nested_locals)
            for g in n.generators:
                for t in ast.walk(g.target):
                    if isinstance(t, ast.Name):
                        loc.add(t.id)
            for c in ast.iter_child_nodes(n):
                visit(c, stmt_end, loc)
            return
        if isinstance(n, ast.stmt):
            stmt_end = (n.end_lineno, n.end_col_offset)
            if isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
                if n.target.id not in nested_locals:
                    events.append(((n.lineno, n.col_offset), "load", n.target.id))
        if isinstance(n, ast.Name):
            if n.id in nested_locals:
                return
            if isinstance(n.ctx, ast.Load):
                events.append(((n.lineno, n.col_offset), "load", n.id))
            else:
                events.append((stmt_end, "store", n.id))
            return
        for c in ast.iter_child_nodes(n):
            visit(c, stmt_end, nested_locals)

    for st in stmts:
        visit(st, (st.end_lineno, st.end_col_offset), set())
    events.sort(key=lambda x: (x[0], 0 if x[1] == "load" else 1))
    return events


def extract_function_cmd(path, text, line, col, until, name):
    if not _valid_ident(name):
        raise RefactorError("invalid identifier: %r" % name)
    T = _Text(text)
    s, e = _selection(T, line, col, until)
    tree = _parse_or_fail(text, path)
    chosen = None
    for body, anc in _bodies(tree, []):
        inside = [st for st in body if T.nstart(st) >= s and T.nend(st) <= e]
        if not inside:
            continue
        first, last = inside[0], inside[-1]
        if _gap_ok(text[s:T.nstart(first)]) and _gap_ok(text[T.nend(last):e]) and \
                not text[T.starts[first.lineno - 1]:T.nstart(first)].strip() and \
                _gap_ok(text[T.nend(last):T.line_end(last.end_lineno)]):
            chosen = (inside, anc)
            break
    if chosen is None:
        raise RefactorError("selection does not span complete statements")
    sel, anc = chosen
    for st in sel:
        for n in ast.walk(st):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                continue
        stack = [st]
        while stack:
            n = stack.pop()
            if isinstance(n, (ast.Return, ast.Yield, ast.YieldFrom)):
                raise RefactorError("cannot extract code containing return/yield")
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                continue
            stack.extend(ast.iter_child_nodes(n))
    funcs = [i for i, a in enumerate(anc) if isinstance(a, (ast.FunctionDef, ast.AsyncFunctionDef))]
    sel_ids = {id(x) for x in sel}
    sel_start = (sel[0].lineno, sel[0].col_offset)
    sel_end = (sel[-1].end_lineno, sel[-1].end_col_offset)
    if funcs:
        fi = funcs[-1]
        enc = anc[fi]
        anchor = enc
        if fi > 0 and isinstance(anc[fi - 1], ast.ClassDef):
            anchor = anc[fi - 1]
        args = enc.args
        bound = {a.arg for a in args.posonlyargs + args.args + args.kwonlyargs}
        if args.vararg:
            bound.add(args.vararg.arg)
        if args.kwarg:
            bound.add(args.kwarg.arg)
        bound |= _scope_bindings(enc.body, True, skip=sel_ids)
        scope_stmts = enc.body
        ins_line = min([anchor.lineno] + [d.lineno for d in anchor.decorator_list])
        ind = T.indent(anchor.lineno)
    else:
        bound = _scope_bindings(tree.body, False, skip=sel_ids)
        scope_stmts = tree.body
        ins_line = sel[0].lineno
        ind = T.indent(sel[0].lineno)
    sel_events = _name_events(sel)
    params = []
    stored = {}
    for pos, kind, n in sel_events:
        if kind == "store":
            stored.setdefault(n, pos)
        elif n in bound and n not in params and n not in stored:
            params.append(n)
    after = set()
    for pos, kind, n in _name_events(scope_stmts):
        if kind == "load" and pos >= sel_end and n in stored:
            after.add(n)
    rets = sorted([n for n in stored if n in after], key=lambda n: stored[n])
    base_ind = T.indent(sel[0].lineno)
    body_ind = ind + "    "
    body = []
    for ln in range(sel[0].lineno, sel[-1].end_lineno + 1):
        l = T.lines[ln - 1]
        if not l.strip():
            body.append("")
        elif l.startswith(base_ind):
            body.append(body_ind + l[len(base_ind):])
        else:
            body.append(l)
    func = "%sdef %s(%s):\n%s\n" % (ind, name, ", ".join(params), "\n".join(body))
    if rets:
        func += "%sreturn %s\n" % (body_ind, ", ".join(rets))
    func += "\n\n" if not ind else "\n"
    call = "%s(%s)" % (name, ", ".join(params))
    if rets:
        call = "%s = %s" % (", ".join(rets), call)
    call = base_ind + call
    rs = T.starts[sel[0].lineno - 1]
    re_ = T.line_end(sel[-1].end_lineno)
    if T.lines[sel[-1].end_lineno - 1].endswith("\r"):
        re_ -= 1
    if ins_line == sel[0].lineno:
        edits = [(rs, re_, func + call)]
    else:
        ip = T.starts[ins_line - 1]
        edits = [(ip, ip, func), (rs, re_, call)]
    nt = _apply_edits(text, edits)
    return {os.path.abspath(path): (text, nt)}, {}


# ------------------------------------------------------------------ errors

def errors_cmd(path, text):
    try:
        ast.parse(text, filename=path)
        return []
    except SyntaxError as e:
        ln = e.lineno or 1
        col = (e.offset - 1) if e.offset else 0
        el = getattr(e, "end_lineno", None) or ln
        ec = getattr(e, "end_offset", None)
        ec = (ec - 1) if ec else col
        if (el, ec) < (ln, col):
            el, ec = ln, col
        return [{"line": ln, "column": max(col, 0), "until_line": el,
                 "until_column": max(ec, 0), "message": e.msg or str(e)}]
    except ValueError as e:
        return [{"line": 1, "column": 0, "until_line": 1, "until_column": 0,
                 "message": str(e)}]


def _emit_changes(changes, renames, diff):
    files = {}
    for f, (old, new) in changes.items():
        if old != new:
            files[_rel(f)] = (old, new)
    if diff:
        out = []
        for old_p, new_p in sorted(renames.items()):
            out.append("rename from %s\nrename to %s\n" % (old_p, new_p))
        for rel in sorted(files):
            old, new = files[rel]
            ol = old.splitlines(True)
            nl = new.splitlines(True)
            for l in difflib.unified_diff(ol, nl, "a/" + rel, "b/" + rel):
                out.append(l if l.endswith("\n") else l + "\n\\ No newline at end of file\n")
        sys.stdout.write("".join(out))
        sys.stdout.flush()
        return 0
    data = {"changed_files": {k: files[k][1] for k in sorted(files)},
            "renames": dict(sorted(renames.items()))}
    sys.stdout.write(json.dumps(data, separators=(",", ":"), ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


_USAGE = ("usage: python sith.py complete|infer|goto|signatures|references <file> <line> <col> "
          "[--fuzzy] [--follow-imports] [--scope file|project] [--project <dir>] | "
          "search <query> [--project <dir>] | names <file> [--all-scopes] [--project <dir>]")


def _emit(key, results):
    sys.stdout.write(json.dumps({key: results}, separators=(",", ":"),
                                ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


def _read_source(path):
    if not os.path.isfile(path):
        raise UsageError("file not found or not a regular file: %s" % path)
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as e:
        raise UsageError("cannot read file: %s" % e)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise UsageError("file is not valid UTF-8: %s" % path)
    if text.startswith("\ufeff"):
        text = text[1:]
    return text


def _refactor_main(cmd, path, text, line, col, opts):
    diff = bool(opts.get("--diff"))
    try:
        if cmd == "rename":
            if "--new-name" not in opts:
                raise UsageError("rename requires --new-name <name>")
            changes, renames = rename_cmd(path, text, line, col, opts["--new-name"])
        elif cmd == "inline":
            changes, renames = inline_cmd(path, text, line, col)
        else:
            if "--until" not in opts or "--name" not in opts:
                raise UsageError("%s requires --until <line>:<col> and --name <name>" % cmd)
            until = _parse_until(opts["--until"])
            fn = extract_variable_cmd if cmd == "extract-variable" else extract_function_cmd
            changes, renames = fn(path, text, line, col, until, opts["--name"])
    except (UsageError, NotAName, RefactorError) as e:
        raise UsageError(str(e))
    except RecursionError:
        raise UsageError("refactoring failed: recursion limit")
    except Exception as e:
        raise UsageError("refactoring failed: %s" % e)
    return _emit_changes(changes, renames, diff)


_BOOL_SETTINGS = ("case_insensitive", "dynamic_params", "smart_sys_path", "add_bracket")


def _parse_setting(spec):
    if "=" not in spec:
        raise UsageError("--setting expects key=value, got %r" % spec)
    k, v = spec.split("=", 1)
    k = k.strip()
    if k not in _BOOL_SETTINGS:
        raise UsageError("unknown setting: %s" % k)
    lv = v.strip().lower()
    if lv not in ("true", "false"):
        raise UsageError("invalid value for setting %s: %r (expected true/false)" % (k, v))
    return k, lv == "true"


_CONFIG_DEFAULTS = {"environment_path": "", "sys_path": [], "added_sys_path": [],
                    "smart_sys_path": True}


def _config_file(root):
    return os.path.join(root, ".sith", "project.json")


def _read_config(root):
    """Return the stored config dict for `root`, or None if there is none."""
    f = _config_file(root)
    if not os.path.isfile(f):
        return None
    try:
        with open(f, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, UnicodeDecodeError) as e:
        raise UsageError("invalid project config %s: %s" % (f, e))
    if not isinstance(data, dict):
        raise UsageError("invalid project config %s: expected an object" % f)
    return data


def _apply_config(root, cli_settings):
    _CONFIG.clear()
    _CONFIG.update({k: (list(v) if isinstance(v, list) else v)
                    for k, v in _CONFIG_DEFAULTS.items()})
    data = _read_config(root)
    if data:
        for k in ("sys_path", "added_sys_path"):
            v = data.get(k)
            if isinstance(v, list):
                _CONFIG[k] = [x for x in v if isinstance(x, str)]
        if isinstance(data.get("environment_path"), str):
            _CONFIG["environment_path"] = data["environment_path"]
        if isinstance(data.get("smart_sys_path"), bool):
            _CONFIG["smart_sys_path"] = data["smart_sys_path"]
            _SETTINGS["smart_sys_path"] = data["smart_sys_path"]
        for k in ("case_insensitive", "dynamic_params", "add_bracket"):
            if isinstance(data.get(k), bool):
                _SETTINGS[k] = data[k]
    _SETTINGS.update(cli_settings)


def _split_paths(v):
    return [x.strip() for x in v.split(",") if x.strip()]


def project_init_cmd(rest):
    target = None
    updates = {}
    it = iter(rest)
    for a in it:
        key = None
        if a.startswith("--") and "=" in a:
            a, val = a.split("=", 1)
        else:
            val = None
        if a in ("--environment", "--sys-path", "--added-sys-path"):
            if val is None:
                val = next(it, None)
                if val is None:
                    raise UsageError("%s requires a value" % a)
            key = a
        elif a.startswith("--"):
            raise UsageError("unknown option for project init: %s" % a)
        else:
            if target is not None:
                raise UsageError("project init takes at most one directory")
            target = a
            continue
        if key == "--environment":
            updates["environment_path"] = val
        elif key == "--sys-path":
            updates["sys_path"] = _split_paths(val)
        else:
            updates["added_sys_path"] = _split_paths(val)
    root = os.path.abspath(target if target is not None else os.getcwd())
    if not os.path.isdir(root):
        raise UsageError("directory not found: %s" % root)
    cfg = {k: (list(v) if isinstance(v, list) else v) for k, v in _CONFIG_DEFAULTS.items()}
    existing = _read_config(root)
    if existing:
        cfg.update(existing)
    cfg.update(updates)
    d = os.path.join(root, ".sith")
    try:
        os.makedirs(d, exist_ok=True)
        with open(_config_file(root), "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    except OSError as e:
        raise UsageError("cannot write project config: %s" % e)
    sys.stdout.write(json.dumps({"project": dict(cfg, path=_config_file(root))},
                                separators=(",", ":"), ensure_ascii=False) + "\n")
    return 0


# ---------------------------------------------------------------------------
# Python environments
# ---------------------------------------------------------------------------

_ENV_PROBE = ("import sys, json, platform; print(json.dumps({'version': platform.python_version(), "
              "'prefix': sys.prefix, 'is_virtualenv': bool(getattr(sys, 'real_prefix', None)) "
              "or sys.prefix != getattr(sys, 'base_prefix', sys.prefix), 'sys_path': sys.path}))")


def _probe_python(exe):
    if not exe or not os.path.isfile(exe) or not os.access(exe, os.X_OK):
        return None
    try:
        proc = subprocess.run([exe, "-c", _ENV_PROBE], capture_output=True, text=True,
                              timeout=15, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    data = _parse_probe_json(proc.stdout or "") if proc.returncode == 0 else None
    if data is not None:
        data = _normalize_probe(exe, data)
    if data is None:
        data = _probe_plain_queries(exe)
    if data is None:
        data = _probe_version_only(exe, (proc.stdout or "") + "\n" + (proc.stderr or ""))
        if data is None:
            return None
    data["executable"] = os.path.abspath(exe)
    return data


def _parse_probe_json(out):
    out = out.strip()
    cands = [out]
    lines = out.splitlines()
    if lines:
        cands.append(lines[-1])
    i, j = out.find("{"), out.rfind("}")
    if 0 <= i < j:
        cands.append(out[i:j + 1])
    for c in cands:
        try:
            d = json.loads(c)
        except ValueError:
            try:
                d = ast.literal_eval(c)
            except Exception:
                continue
        if isinstance(d, dict):
            return d
    return None


def _run_query(exe, code):
    try:
        proc = subprocess.run([exe, "-c", code], capture_output=True, text=True,
                              timeout=15, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout or ""


def _probe_plain_queries(exe):
    """Fallback for interpreters that cannot run the JSON probe: ask for each
    value separately, answered as plain text."""
    out = _run_query(exe, "import sys; print('%d.%d.%d' % tuple(sys.version_info[:3]))")
    if out is None:
        return None
    v = out.strip().splitlines()[-1].strip() if out.strip() else ""
    if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?[A-Za-z0-9.+-]*", v):
        return None
    out = _run_query(exe, "import sys; print(sys.prefix)")
    prefix = out.strip() if out else ""
    if not prefix or "\n" in prefix or not os.path.isabs(prefix):
        return None
    out = _run_query(exe, "import sys; print(getattr(sys, 'base_prefix', sys.prefix))")
    base = out.strip() if out else ""
    if "\n" in base or (base and not os.path.isabs(base)):
        base = ""
    out = _run_query(exe, "import sys; print(chr(10).join(sys.path))")
    sp = [x for x in (out or "").splitlines() if x.strip()]
    if base:
        isv = base != prefix
    else:
        isv = _venv_dir_of(exe) is not None
    return {"version": v, "prefix": prefix, "is_virtualenv": isv, "sys_path": sp}


def _normalize_probe(exe, d):
    v = d.get("version")
    if not isinstance(v, str):
        vi = d.get("version_info")
        if isinstance(vi, (list, tuple)) and vi and all(isinstance(x, int) for x in vi[:3]):
            v = ".".join(str(x) for x in vi[:3])
        else:
            return None
    v = v.strip().split()[0] if v.strip() else v
    if v.lower().startswith("python"):
        v = v[6:].strip()
    if not v or not v[0].isdigit():
        return None
    prefix = d.get("prefix")
    if not isinstance(prefix, str):
        prefix = d.get("sys_prefix")
    venv = None
    if not isinstance(prefix, str):
        venv = _venv_dir_of(exe)
        prefix = venv or os.path.dirname(os.path.dirname(os.path.abspath(exe)))
    isv = d.get("is_virtualenv")
    if not isinstance(isv, bool):
        base = d.get("base_prefix")
        if isinstance(d.get("real_prefix"), str):
            isv = True
        elif isinstance(base, str):
            isv = base != prefix
        else:
            isv = (venv or _venv_dir_of(exe)) is not None
    sp = d.get("sys_path")
    if not isinstance(sp, list):
        sp = d.get("path") if isinstance(d.get("path"), list) else []
    return {"version": v, "prefix": prefix, "is_virtualenv": isv,
            "sys_path": [x for x in sp if isinstance(x, str)]}


_VERSION_RE = re.compile(r"^\s*Python\s+(\d+\.\d+(?:\.\d+)?[A-Za-z0-9.+-]*)\s*$", re.M)


def _venv_dir_of(exe):
    """The virtualenv root containing `exe` (marked by pyvenv.cfg), or None."""
    d = os.path.dirname(os.path.abspath(exe))
    for cand in (os.path.dirname(d), d):
        if os.path.isfile(os.path.join(cand, "pyvenv.cfg")):
            return cand
    return None


def _probe_version_only(exe, first_output):
    """Fallback for interpreters that cannot run the JSON probe: parse the
    `Python X.Y.Z` banner (as printed by `--version`)."""
    m = _VERSION_RE.search(first_output or "")
    if m is None:
        try:
            proc = subprocess.run([exe, "--version"], capture_output=True, text=True,
                                  timeout=15, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        m = _VERSION_RE.search((proc.stdout or "") + "\n" + (proc.stderr or ""))
        if m is None:
            return None
    venv = _venv_dir_of(exe)
    prefix = venv or os.path.dirname(os.path.dirname(os.path.abspath(exe)))
    return {"version": m.group(1), "prefix": prefix, "is_virtualenv": venv is not None,
            "sys_path": []}


def _env_key(exe, venv_aware=False):
    """Dedup key: the resolved executable path.  For virtualenv discovery the
    venv's own (symlinked) interpreter keeps its identity, otherwise every venv
    created from the same base Python would collapse into one entry."""
    exe = os.path.abspath(exe)
    if not venv_aware:
        return os.path.realpath(exe)
    venv = os.path.dirname(os.path.dirname(exe))
    if os.path.isfile(os.path.join(venv, "pyvenv.cfg")):
        return os.path.join(os.path.realpath(os.path.dirname(exe)), os.path.basename(exe))
    return os.path.realpath(exe)


def _version_tuple(v):
    out = []
    for part in v.split("."):
        digits = ""
        for ch in part:
            if not ch.isdigit():
                break
            digits += ch
        out.append(int(digits) if digits else 0)
    return tuple(out)


def _env_entries(cands, only_venv=False):
    seen = {}
    for c in cands:
        c = os.path.abspath(c)
        if not os.path.isfile(c):
            continue
        key = _env_key(c, only_venv)
        if key in seen and seen[key] is not None:
            prev = seen[key]["executable"]
            # Prefer the real (non-symlink) path, then the smallest path.
            if (c != key, c) < (prev != key, prev):
                info = _probe_python(c)
                if info is not None:
                    if only_venv:
                        info["is_virtualenv"] = True
                    seen[key] = info
            continue
        info = _probe_python(c)
        if info is None:
            continue
        if only_venv:
            # Found in a virtualenv location (`<env>/bin/python`): it is a venv.
            info["is_virtualenv"] = True
        seen[key] = info
    items = [{"executable": i["executable"], "version": i["version"],
              "is_virtualenv": bool(i["is_virtualenv"])} for i in seen.values() if i]
    items.sort(key=lambda e: e["executable"])
    items.sort(key=lambda e: _version_tuple(e["version"]), reverse=True)
    return items


def _python_names():
    names = ["python3", "python"]
    names += ["python3.%d" % i for i in range(6, 20)]
    if os.name == "nt":
        names = [n + ".exe" for n in names]
    return names


def _system_candidates():
    dirs = []
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if d and d not in dirs:
            dirs.append(d)
    for d in ("/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"):
        if d not in dirs:
            dirs.append(d)
    out = []
    for d in dirs:
        for n in _python_names():
            f = os.path.join(d, n)
            if os.path.isfile(f):
                out.append(f)
    if sys.executable:
        out.append(sys.executable)
    return out


def _venv_python(d):
    for rel in (("bin", "python"), ("bin", "python3"), ("Scripts", "python.exe")):
        f = os.path.join(d, *rel)
        if os.path.isfile(f):
            return f
    return None


def _subdirs(d):
    try:
        return [os.path.join(d, e) for e in sorted(os.listdir(d))
                if os.path.isdir(os.path.join(d, e))]
    except OSError:
        return []


def env_cmd(rest, project):
    if not rest:
        raise UsageError("usage: python sith.py env list|find-virtualenvs|info")
    sub, rest = rest[0], rest[1:]
    if sub == "list":
        if rest:
            raise UsageError("env list takes no arguments")
        return _emit("environments", _env_entries(_system_candidates()))
    if sub == "find-virtualenvs":
        path = None
        it = iter(rest)
        for a in it:
            if a == "--path":
                path = next(it, None)
                if path is None:
                    raise UsageError("--path requires a directory")
            elif a.startswith("--path="):
                path = a.split("=", 1)[1]
            else:
                raise UsageError("unexpected argument: %s" % a)
        if path is not None and not os.path.isdir(path):
            raise UsageError("directory not found: %s" % path)
        dirs = []
        if path is not None:
            dirs.extend(_subdirs(path))
        dirs.extend(_subdirs(os.path.join(os.path.expanduser("~"), ".virtualenvs")))
        roots = [os.getcwd()]
        if project is not None:
            roots.append(os.path.abspath(project))
        for r in roots:
            for n in (".venv", "venv"):
                dirs.append(os.path.join(r, n))
        cands = [p for p in (_venv_python(d) for d in dirs) if p]
        return _emit("environments", _env_entries(cands, only_venv=True))
    if sub == "info":
        if len(rest) > 1:
            raise UsageError("env info takes at most one executable")
        if rest:
            exe = rest[0]
            if not os.path.isfile(exe):
                found = shutil.which(exe)
                if found:
                    exe = found
        else:
            exe = shutil.which("python3") or shutil.which("python") or sys.executable
        info = _probe_python(exe)
        if info is None:
            raise UsageError("not a valid Python executable: %s" % exe)
        out = {"executable": info["executable"], "version": info["version"],
               "is_virtualenv": bool(info["is_virtualenv"]), "prefix": info["prefix"],
               "sys_path": [p for p in info["sys_path"] if isinstance(p, str)]}
        sys.stdout.write(json.dumps(out, separators=(",", ":"), ensure_ascii=False) + "\n")
        return 0
    raise UsageError("unknown env subcommand: %s" % sub)


# ---------------------------------------------------------------------------
# context
# ---------------------------------------------------------------------------

def context_cmd(path, text, line, col):
    lines = text.split("\n")
    if line < 1 or line > len(lines):
        raise UsageError("line %d out of range (file has %d lines)" % (line, len(lines)))
    cur = lines[line - 1].rstrip("\r")
    if col < 0 or col > len(cur):
        raise UsageError("column %d out of range (line has %d characters)" % (col, len(cur)))
    tree = None
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        try:
            tree = parse_tolerant(text)
            if isinstance(tree, tuple):
                tree = tree[0]
        except Exception:
            tree = None
    out = []
    if tree is None:
        return out
    pos = (line, col)
    body = list(getattr(tree, "body", []))
    while True:
        found = None
        for node in _iter_scope_nodes(body):
            start = (node.lineno, node.col_offset)
            end = (node.end_lineno, node.end_col_offset)
            if start <= pos <= end or (node.lineno <= line <= node.end_lineno
                                         and line > node.lineno):
                found = node
        if found is None:
            break
        out.append({"name": found.name,
                    "type": "class" if isinstance(found, ast.ClassDef) else "function",
                    "line": found.lineno, "column": found.col_offset})
        body = list(found.body)
    return out


def _iter_scope_nodes(stmts):
    """Class/function definitions directly within `stmts` (through compound
    statements such as if/for/try/with, but not into nested scopes)."""
    stack = list(stmts)
    while stack:
        n = stack.pop(0)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield n
            continue
        for field in ("body", "orelse", "finalbody", "handlers", "cases"):
            sub = getattr(n, field, None)
            if isinstance(sub, list):
                stack.extend(x for x in sub if isinstance(x, ast.AST))


def main(argv):
    args = []
    fuzzy = False
    follow = False
    all_scopes = False
    project = None
    ref_scope = None
    interpreter = False
    namespaces = None
    cli_settings = {}
    opts = {}
    if argv and argv[0] == "project":
        if len(argv) < 2 or argv[1] != "init":
            raise UsageError("usage: python sith.py project init [<dir>] [--environment <exe>] "
                             "[--sys-path <p,...>] [--added-sys-path <p,...>]")
        return project_init_cmd(argv[2:])
    it = iter(argv)
    for a in it:
        if a == "--":
            args.extend(it)
            break
        if a == "--fuzzy":
            fuzzy = True
        elif a == "--interpreter":
            interpreter = True
        elif a == "--namespaces" or a.startswith("--namespaces="):
            if a == "--namespaces":
                namespaces = next(it, None)
                if namespaces is None:
                    raise UsageError("--namespaces requires a file")
            else:
                namespaces = a.split("=", 1)[1]
        elif a == "--setting" or a.startswith("--setting="):
            if a == "--setting":
                spec = next(it, None)
                if spec is None:
                    raise UsageError("--setting requires key=value")
            else:
                spec = a.split("=", 1)[1]
            k, v = _parse_setting(spec)
            cli_settings[k] = v
        elif a == "--follow-imports":
            follow = True
        elif a == "--all-scopes":
            all_scopes = True
        elif a == "--project" or a.startswith("--project="):
            if a == "--project":
                project = next(it, None)
                if project is None:
                    raise UsageError("--project requires a directory")
            else:
                project = a.split("=", 1)[1]
        elif a in ("--new-name", "--name", "--until") or \
                a.startswith(("--new-name=", "--name=", "--until=")):
            if "=" in a:
                k, v = a.split("=", 1)
            else:
                k, v = a, next(it, None)
                if v is None:
                    raise UsageError("%s requires a value" % k)
            opts[k] = v
        elif a == "--diff":
            opts["--diff"] = True
        elif a == "--scope" or a.startswith("--scope="):
            if a == "--scope":
                ref_scope = next(it, None)
            else:
                ref_scope = a.split("=", 1)[1]
            if ref_scope not in ("file", "project"):
                raise UsageError("--scope must be 'file' or 'project'")
        else:
            args.append(a)
    if not args:
        raise UsageError(_USAGE)
    if namespaces is not None and not interpreter:
        raise UsageError("--namespaces requires --interpreter")
    cmd = args[0]
    if project is not None and not os.path.isdir(project):
        raise UsageError("project directory not found: %s" % project)
    if cmd == "env":
        _SETTINGS.update(cli_settings)
        return env_cmd(args[1:], project)
    if interpreter and cmd not in ("complete", "infer", "goto", "signatures"):
        raise UsageError("--interpreter is only valid with complete, infer, goto, signatures")
    if namespaces is not None:
        _load_namespaces(namespaces)
    arity = {"context": 4, "complete": 4, "infer": 4, "goto": 4, "signatures": 4, "references": 4,
             "search": 2, "names": 2, "rename": 4, "inline": 4,
             "extract-variable": 4, "extract-function": 4, "errors": 2}
    if cmd not in arity or len(args) != arity[cmd]:
        raise UsageError(_USAGE)
    if project is not None and not os.path.isdir(project):
        raise UsageError("project directory not found: %s" % project)
    if fuzzy and cmd != "complete":
        raise UsageError("--fuzzy is only valid with complete")
    if ref_scope is not None and cmd != "references":
        raise UsageError("--scope is only valid with references")
    if all_scopes and cmd != "names":
        raise UsageError("--all-scopes is only valid with names")

    if cmd == "search":
        _ROOT[0] = os.path.abspath(project) if project is not None else os.getcwd()
        _apply_config(_ROOT[0], cli_settings)
        try:
            results = search_cmd(args[1])
        except UsageError:
            raise
        except Exception:
            results = []
        return _emit("definitions", results)

    path = args[1]
    line = col = None
    if arity[cmd] == 4:
        try:
            line = int(args[2])
            col = int(args[3])
        except ValueError:
            raise UsageError("line and column must be integers")
    text = _read_source(path)
    _ROOT[0] = os.path.abspath(project) if project is not None else \
        os.path.dirname(os.path.abspath(path))
    if project is not None and not _within_root(path):
        # The analysed file lies outside the given project directory: fall back
        # to the file's own location (top of its package chain) as the root.
        d = os.path.dirname(os.path.abspath(path))
        while os.path.isfile(os.path.join(d, "__init__.py")) and \
                os.path.dirname(d) != d:
            d = os.path.dirname(d)
        _ROOT[0] = d
    _apply_config(_ROOT[0], cli_settings)

    if cmd == "context":
        return _emit("context", context_cmd(path, text, line, col))
    if cmd == "errors":
        return _emit("errors", errors_cmd(path, text))
    if cmd in ("rename", "inline", "extract-variable", "extract-function"):
        return _refactor_main(cmd, path, text, line, col, opts)
    if cmd == "names":
        try:
            results = names_cmd(path, text, all_scopes)
        except UsageError:
            raise
        except Exception:
            results = []
        return _emit("names", results)
    if cmd == "signatures":
        try:
            results = signatures(path, text, line, col)
        except UsageError:
            raise
        except Exception:
            results = []
        return _emit("signatures", results)
    if cmd == "references":
        try:
            results = references_cmd(path, text, line, col, ref_scope or "file")
        except (UsageError, NotAName) as e:
            raise UsageError(str(e))
        except Exception:
            results = []
        return _emit("references", results)
    if cmd != "complete":
        try:
            results = navigate(path, text, line, col, cmd, follow)
        except (UsageError, NotAName) as e:
            raise UsageError(str(e))
        except Exception:
            results = []
        return _emit("definitions", results)
    try:
        results = complete(path, text, line, col, fuzzy)
    except UsageError:
        raise
    except Exception:
        # Analysis must be tolerant: never fail on valid input because of an
        # inference problem; fall back to no completions.
        results = []
    if _SETTINGS["add_bracket"]:
        for r in results:
            if r.get("type") in ("function", "class") and not r["complete"].endswith("("):
                r["complete"] += "("
    return _emit("completions", results)


def _load_namespaces(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, UnicodeDecodeError) as e:
        raise UsageError("cannot read namespaces file %s: %s" % (path, e))
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
        raise UsageError("namespaces file must be a JSON array of objects")
    _NAMESPACES[:] = data


if __name__ == "__main__":
    # Avoid the tool's own directory shadowing modules being analysed.
    _here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if p and os.path.abspath(p) != _here]
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
    try:
        sys.exit(main(sys.argv[1:]))
    except UsageError as e:
        sys.stderr.write("error: %s\n" % e)
        sys.exit(1)
