#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool.

Usage:
    python sith.py complete <file> <line> <col> [--fuzzy]
    python sith.py infer <file> <line> <col>
    python sith.py goto <file> <line> <col> [--follow-imports]
    python sith.py signatures <file> <line> <col>
    python sith.py references <file> <line> <col> [--scope file|project]
    python sith.py search <query>
    python sith.py names <file> [--all-scopes]
    python sith.py rename <file> <line> <col> --new-name <name> [--diff]
    python sith.py inline <file> <line> <col> [--diff]
    python sith.py extract-variable <file> <line> <col> --until <l>:<c> --name <n> [--diff]
    python sith.py extract-function <file> <line> <col> --until <l>:<c> --name <n> [--diff]
    python sith.py errors <file>
    python sith.py context <file> <line> <col>
    python sith.py env list | env find-virtualenvs [--path <dir>] | env info [<exe>]
    python sith.py project init [<dir>] [--environment <exe>] [--sys-path ...] [--added-sys-path ...]

complete/infer/goto/signatures accept --interpreter [--namespaces <file>].
All commands accept --setting key=value and --project <dir>; project
configuration is read from <project>/.sith/project.json.  Type information is read from .pyi
stubs (adjacent to the module or under <project>/stubs/) when present.
"""
import ast
import builtins
import copy
import difflib
import importlib
import inspect
import io
import json
import keyword
import os
import re
import sys
import tokenize

MAX_DEPTH = 30
ROOT = None  # project root used for module paths / names

DEFAULT_SETTINGS = {"case_insensitive": True, "dynamic_params": True,
                    "smart_sys_path": True, "add_bracket": False}
SETTINGS = dict(DEFAULT_SETTINGS)
PROJECT_CONFIG = {}   # loaded from <root>/.sith/project.json
NAMESPACES = None     # list of dicts (interpreter mode) or None


class SithError(Exception):
    pass


# --------------------------------------------------------------------------
# Tolerant parsing

def tolerant_parse(lines):
    """Parse source lines, neutralising lines that cause syntax errors."""
    work = list(lines)
    replaced = {}  # lineno -> stage (1 = replaced by pass, 2 = blanked)
    for _ in range(len(work) * 2 + 10):
        try:
            return ast.parse("\n".join(work))
        except (SyntaxError, ValueError) as exc:
            lineno = getattr(exc, "lineno", None)
            if not lineno or lineno < 1 or lineno > len(work):
                lineno = len(work)
            idx = lineno - 1
            while idx > 0 and (not work[idx].strip() or replaced.get(idx + 1) == 2):
                idx -= 1
            ln = idx + 1
            stage = replaced.get(ln, 0)
            text = work[idx]
            if stage == 0 and text.strip() and text.strip() not in ("pass", "if True:"):
                indent = text[: len(text) - len(text.lstrip())]
                head = text.split("#", 1)[0].rstrip()
                work[idx] = indent + ("if True:" if head.endswith(":") else "pass")
                replaced[ln] = 1
            elif stage < 2 and text.strip():
                work[idx] = ""
                replaced[ln] = 2
            else:
                if all(not w.strip() for w in work[idx:]) and idx == 0:
                    break
                for j in range(idx, len(work)):
                    work[j] = ""
                    replaced[j + 1] = 2
    try:
        return ast.parse("")
    except SyntaxError:  # pragma: no cover
        return ast.Module(body=[], type_ignores=[])


# --------------------------------------------------------------------------
# Paths and names

def module_path_of(path):
    if not path:
        return ""
    path = os.path.abspath(path)
    if ROOT:
        rel = os.path.relpath(path, ROOT)
        if not rel.startswith(".."):
            return rel.replace(os.sep, "/")
    return path.replace(os.sep, "/")


def module_name_of(path):
    path = os.path.abspath(path)
    rel = None
    if ROOT:
        rel = os.path.relpath(path, ROOT)
        if rel.startswith(".."):
            rel = None
    if rel is None:
        rel = os.path.basename(path)
    if rel.endswith(".pyi"):
        rel = rel[:-4]
    elif rel.endswith(".py"):
        rel = rel[:-3]
    parts = [p for p in rel.split(os.sep) if p]
    if len(parts) > 1 and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def first_line(text):
    return text.split("\n", 1)[0].strip()


# --------------------------------------------------------------------------
# Values

def describe_real(name, obj):
    """Return (type, description) for a real Python object bound to name."""
    if inspect.ismodule(obj):
        return "module", "module %s" % name
    if inspect.isclass(obj):
        return "class", "class %s" % name
    if inspect.isroutine(obj) or callable(obj):
        return "function", "def %s(...)" % name
    return "instance", "instance of %s" % type(obj).__name__


class Value:
    def kind(self, name):
        return "statement", "statement"

    def attributes(self):
        """Return dict name -> Binding."""
        return {}

    def getattr(self, name):
        b = self.attributes().get(name)
        return b.value() if b else None

    def call(self, args=None):
        return None

    def members(self):
        return [self]


class RealValue(Value):
    def __init__(self, obj, is_instance=False):
        self.obj = obj
        self.is_instance = is_instance  # obj is a type; value is an instance

    def kind(self, name):
        if self.is_instance:
            return "instance", "instance of %s" % self.obj.__name__
        return describe_real(name, self.obj)

    def attributes(self):
        target = self.obj
        try:
            names = dir(target)
        except Exception:
            names = []
        is_module = inspect.ismodule(target) and not self.is_instance
        out = {}
        for n in names:
            if is_module and n.startswith("_"):
                continue
            out[n] = RealAttrBinding(n, target)
        return out

    def getattr(self, name):
        try:
            obj = getattr(self.obj, name)
        except Exception:
            if inspect.ismodule(self.obj) and not self.is_instance:
                mod = import_real("%s.%s" % (self.obj.__name__, name))
                if mod is not None:
                    return RealValue(mod)
            return None
        return real_to_value(obj)

    def call(self, args=None):
        if inspect.isclass(self.obj) and not self.is_instance:
            return RealValue(self.obj, is_instance=True)
        return None


def real_to_value(obj):
    if inspect.ismodule(obj) or inspect.isclass(obj) or callable(obj):
        return RealValue(obj)
    return RealValue(type(obj), is_instance=True)


NONE_VALUE = RealValue(type(None), is_instance=True)


class AstModule(Value):
    def __init__(self, ctx, name):
        self.ctx = ctx
        self.name = name

    def kind(self, name):
        return "module", "module %s" % name

    def all_globals(self):
        return self.ctx.global_bindings()

    def public_names(self):
        explicit = self.ctx.explicit_all()
        g = self.all_globals()
        if explicit is not None:
            return {n: g[n] for n in explicit if n in g}
        return {n: b for n, b in g.items() if not n.startswith("_")}

    def attributes(self):
        return {n: b for n, b in self.all_globals().items() if not n.startswith("_")}

    def getattr(self, name):
        b = self.all_globals().get(name)
        if b is not None:
            return b.value()
        return self.ctx.resolve_submodule(name)


def decorator_names(node):
    out = set()
    for d in getattr(node, "decorator_list", []):
        if isinstance(d, ast.Call):
            d = d.func
        if isinstance(d, ast.Name):
            out.add(d.id)
        elif isinstance(d, ast.Attribute):
            out.add(d.attr)
    return out


class AstClass(Value):
    def __init__(self, ctx, node):
        self.ctx = ctx
        self.node = node

    def kind(self, name):
        return "class", "class %s" % self.node.name

    def _cache(self):
        return self.ctx.attr_cache.setdefault(id(self.node), {})

    def bases(self):
        out = []
        for base in self.node.bases:
            try:
                bv = self.ctx.infer(base, self.ctx.global_lookup)
            except Exception:
                bv = None
            if bv is not None:
                out.extend(bv.members())
        return out

    def class_attributes(self, seen=None):
        cache = self._cache()
        if "class" in cache:
            return cache["class"]
        if seen is None:
            seen = set()
        if id(self.node) in seen:
            return {}
        seen.add(id(self.node))
        out = {}
        for bv in reversed(self.bases()):
            if isinstance(bv, AstClass):
                out.update(bv.class_attributes(seen))
            elif isinstance(bv, RealValue) and inspect.isclass(bv.obj) and not bv.is_instance:
                if bv.obj is not object:
                    out.update(bv.attributes())
        out.update(self.own_bindings())
        cache["class"] = out
        return out

    def class_lookup(self, name):
        b = self.own_bindings().get(name)
        if b is not None:
            return b
        return self.ctx.global_lookup(name)

    def own_bindings(self):
        cache = self._cache()
        if "own" not in cache:
            cache["own"] = {}
            cache["own"] = collect_bindings(self.node.body, self.ctx, self.class_lookup, None)
        return cache["own"]

    def attributes(self):
        return self.class_attributes()

    def getattr(self, name):
        b = self.attributes().get(name)
        if b is None:
            return None
        out = []
        for v in members_of(b.value()):
            if isinstance(v, AstFunction) and "classmethod" in v.decorators():
                out.append(BoundMethod(v, self))
            else:
                out.append(v)
        return make_union(out)

    def instance_attributes(self, seen=None):
        cache = self._cache()
        if "inst" in cache:
            return cache["inst"]
        if seen is None:
            seen = set()
        if id(self.node) in seen:
            return {}
        seen.add(id(self.node))
        out = {}
        for bv in reversed(self.bases()):
            if isinstance(bv, AstClass):
                out.update(bv.instance_attributes(seen))
        out.update(self.class_attributes())
        own = {}
        methods = [s for s in self.node.body
                   if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
        methods.sort(key=lambda s: s.name != "__init__")
        for m in methods:
            if decorator_names(m) & {"staticmethod", "classmethod"}:
                continue
            for n, b in self_assignments(m, self).items():
                own.setdefault(n, b)
        for n, b in own.items():
            if n not in self.own_bindings():
                out[n] = b
        cache["inst"] = out
        return out

    def call(self, args=None):
        return AstInstance(self)


class AstInstance(Value):
    def __init__(self, cls):
        self.cls = cls

    def kind(self, name):
        return "instance", "instance of %s" % self.cls.node.name

    def attributes(self):
        return self.cls.instance_attributes()

    def getattr(self, name):
        b = self.attributes().get(name)
        if b is None:
            return None
        out = []
        for v in members_of(b.value()):
            if isinstance(v, AstFunction):
                decos = v.decorators()
                if "staticmethod" in decos:
                    out.append(v)
                elif "classmethod" in decos:
                    out.append(BoundMethod(v, self.cls))
                elif "property" in decos or "cached_property" in decos:
                    out.append(v.call(None, bound=self))
                else:
                    out.append(BoundMethod(v, self))
            else:
                out.append(v)
        return make_union(out)

    def call(self, args=None):
        b = self.attributes().get("__call__")
        if b is None:
            return None
        return make_union([BoundMethod(v, self).call(args) if isinstance(v, AstFunction) else None
                           for v in members_of(b.value())])


class CallArgs:
    def __init__(self, node, ctx, lookup):
        self.node = node
        self.ctx = ctx
        self.lookup = lookup


_active_calls = set()


def infer_annotation(ctx, expr, lookup):
    if expr is None:
        return None
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        try:
            expr = ast.parse(expr.value, mode="eval").body
        except SyntaxError:
            return None
    if isinstance(expr, ast.Constant) and expr.value is None:
        return NONE_VALUE
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitOr):
        return make_union([infer_annotation(ctx, expr.left, lookup),
                           infer_annotation(ctx, expr.right, lookup)])
    if isinstance(expr, ast.Subscript):
        base = ctx.infer(expr.value, lookup)
        name = getattr(getattr(base, "obj", None), "_name", None) or \
            getattr(expr.value, "id", getattr(expr.value, "attr", None))
        if name == "Optional":
            return make_union([infer_annotation(ctx, expr.slice, lookup), NONE_VALUE])
        if name == "Union":
            elts = expr.slice.elts if isinstance(expr.slice, ast.Tuple) else [expr.slice]
            return make_union([infer_annotation(ctx, e, lookup) for e in elts])
        expr = expr.value
    v = ctx.infer(expr, lookup)
    out = []
    for m in members_of(v):
        if isinstance(m, AstClass):
            out.append(AstInstance(m))
        elif isinstance(m, RealValue) and inspect.isclass(m.obj) and not m.is_instance:
            out.append(RealValue(m.obj, is_instance=True))
    return make_union(out)


class AstFunction(Value):
    def __init__(self, ctx, node, lookup=None):
        self.ctx = ctx
        self.node = node
        self.lookup = lookup

    def kind(self, name):
        return "function", "def %s(...)" % self.node.name

    def decorators(self):
        return decorator_names(self.node)

    def outer_lookup(self):
        return self.lookup or self.ctx.global_lookup

    def bind_params(self, args=None, bound=None):
        ctx = self.ctx
        node = self.node
        a = node.args
        outer = self.outer_lookup()
        positional = a.posonlyargs + a.args
        defaults = [None] * (len(positional) - len(a.defaults)) + list(a.defaults)
        pos_values = []
        if bound is not None:
            pos_values.append(lambda: bound)
        kw = {}
        if args is not None:
            for e in args.node.args:
                if isinstance(e, ast.Starred):
                    break
                pos_values.append(lambda e=e: args.ctx.infer(e, args.lookup))
            for k in args.node.keywords:
                if k.arg:
                    kw[k.arg] = (lambda e=k.value: args.ctx.infer(e, args.lookup))
        out = {}

        def make(p, getter):
            site = Site(ctx, p.arg, p.lineno, p.col_offset, "param", p)
            out[p.arg] = Binding(p.arg, ctx, getter=getter,
                                 fixed_kind=("param", "param %s" % p.arg), site=site)

        dynamic = args is None

        def dyn(getter, p, index):
            if not dynamic:
                return getter

            def combined():
                vals = [call_site_values(self, p.arg, index)]
                if getter is not None:
                    vals.append(getter())
                return make_union(vals)
            return combined

        for i, p in enumerate(positional):
            getter = None
            if i == 0 and bound is not None:
                getter = pos_values[0]
            elif p.annotation is not None:
                getter = (lambda p=p: infer_annotation(ctx, p.annotation, outer))
            elif i < len(pos_values):
                getter = pos_values[i]
            elif p.arg in kw:
                getter = kw[p.arg]
            else:
                if defaults[i] is not None:
                    getter = (lambda d=defaults[i]: ctx.infer(d, outer))
                if not (i == 0 and self.is_method()):
                    getter = dyn(getter, p, i)
            make(p, getter)
        if a.vararg:
            make(a.vararg, lambda: RealValue(tuple, is_instance=True))
        for p, d in zip(a.kwonlyargs, a.kw_defaults):
            getter = None
            if p.annotation is not None:
                getter = (lambda p=p: infer_annotation(ctx, p.annotation, outer))
            elif p.arg in kw:
                getter = kw[p.arg]
            else:
                if d is not None:
                    getter = (lambda d=d: ctx.infer(d, outer))
                getter = dyn(getter, p, None)
            make(p, getter)
        if a.kwarg:
            make(a.kwarg, lambda: RealValue(dict, is_instance=True))
        return out

    def is_method(self):
        parent = self.ctx.parent_of(self.node)
        return isinstance(parent, ast.ClassDef) and "staticmethod" not in self.decorators()

    def scope_lookup(self, args=None, bound=None):
        params = self.bind_params(args, bound)
        outer = self.outer_lookup()
        holder = {}

        def lookup(name):
            loc = holder.get("locals", {})
            if name in loc:
                return loc[name]
            if name in params:
                return params[name]
            return outer(name)

        holder["locals"] = collect_bindings(self.node.body, self.ctx, lookup, None)
        return lookup

    def call(self, args=None, bound=None):
        key = id(self.node)
        if key in _active_calls or len(_active_calls) > MAX_DEPTH:
            return None
        if isinstance(self.node, ast.AsyncFunctionDef):
            return None
        _active_calls.add(key)
        try:
            returns = []
            generator = False
            for n in walk_function(self.node):
                if isinstance(n, ast.Return):
                    returns.append(n)
                elif isinstance(n, (ast.Yield, ast.YieldFrom)):
                    generator = True
            if generator:
                return None
            ann = self.node.returns
            if ann is not None:
                v = infer_annotation(self.ctx, ann, self.outer_lookup())
                if v is not None:
                    return v
            if not returns:
                return NONE_VALUE
            lookup = self.scope_lookup(args, bound)
            vals = []
            for r in returns:
                if r.value is None:
                    vals.append(NONE_VALUE)
                else:
                    vals.append(self.ctx.infer(r.value, lookup))
            return make_union(vals)
        except RecursionError:
            return None
        finally:
            _active_calls.discard(key)


_dyn_active = set()


def call_site_values(fn, pname, index):
    """Infer a parameter's value from call sites in the function's own file."""
    if not SETTINGS["dynamic_params"]:
        return None
    key = (id(fn.node), pname)
    if key in _dyn_active or len(_dyn_active) > 8:
        return None
    _dyn_active.add(key)
    try:
        ctx = fn.ctx
        method = fn.is_method()
        name = fn.node.name
        out = []
        for call in ast.walk(ctx.tree):
            if not isinstance(call, ast.Call):
                continue
            f = call.func
            if method:
                if not (isinstance(f, ast.Attribute) and f.attr == name):
                    continue
                pos = index - 1 if index is not None else None
            else:
                if not (isinstance(f, ast.Name) and f.id == name):
                    continue
                pos = index
            expr = None
            for k in call.keywords:
                if k.arg == pname:
                    expr = k.value
            if expr is None and pos is not None and pos >= 0:
                plain = []
                for e in call.args:
                    if isinstance(e, ast.Starred):
                        break
                    plain.append(e)
                if pos < len(plain):
                    expr = plain[pos]
            if expr is None:
                continue
            try:
                limit = (call.lineno, call.col_offset)
                lookup = build_lookup(ctx, ctx.tree, ctx.lines, call.lineno, call.col_offset,
                                      limit, nav=True)[0]
                if not method:
                    b = lookup(name)
                    if b is None or not any(it.site is not None and it.site.node is fn.node
                                            for it in b.def_items()):
                        continue
                out.append(ctx.infer(expr, lookup))
            except RecursionError:
                continue
        return make_union(out)
    finally:
        _dyn_active.discard(key)


class BoundMethod(Value):
    def __init__(self, func, inst):
        self.func = func
        self.inst = inst

    def kind(self, name):
        return self.func.kind(name)

    def call(self, args=None):
        return self.func.call(args, bound=self.inst)


class Union(Value):
    def __init__(self, values):
        self.values = values

    def members(self):
        return list(self.values)

    def kind(self, name):
        return self.values[0].kind(name)

    def attributes(self):
        out = {}
        for v in self.values:
            try:
                attrs = v.attributes()
            except Exception:
                attrs = {}
            for n, b in attrs.items():
                out.setdefault(n, b)
        return out

    def getattr(self, name):
        return make_union([v.getattr(name) for v in self.values])

    def call(self, args=None):
        return make_union([v.call(args) for v in self.values])


def members_of(v):
    return v.members() if v is not None else []


def value_key(v):
    if isinstance(v, RealValue):
        return ("real", id(v.obj), v.is_instance)
    if isinstance(v, AstClass):
        return ("class", id(v.node))
    if isinstance(v, AstInstance):
        return ("inst", id(v.cls.node))
    if isinstance(v, AstFunction):
        return ("func", id(v.node))
    if isinstance(v, BoundMethod):
        return ("func", id(v.func.node))
    if isinstance(v, AstModule):
        return ("mod", v.ctx.path)
    return ("obj", id(v))


def make_union(values):
    out = []
    seen = set()
    for v in values:
        for m in members_of(v):
            if m is None:
                continue
            k = value_key(m)
            if k in seen:
                continue
            seen.add(k)
            out.append(m)
    if not out:
        return None
    if len(out) == 1:
        return out[0]
    return Union(out)


def walk_function(func):
    """Yield nodes of a function body, excluding nested scopes."""
    stack = list(func.body)
    while stack:
        n = stack.pop()
        yield n
        for c in ast.iter_child_nodes(n):
            if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            stack.append(c)


def self_assignments(func, cls):
    ctx = cls.ctx
    args = func.args.posonlyargs + func.args.args
    if not args:
        return {}
    selfname = args[0].arg
    out = {}
    fn = AstFunction(ctx, func, ctx.global_lookup)
    holder = []

    def lookup(name):
        if not holder:
            holder.append(fn.scope_lookup(None, bound=AstInstance(cls)))
        return holder[0](name)

    nodes = sorted((n for n in walk_function(func)
                    if isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign))),
                   key=lambda n: (n.lineno, n.col_offset))
    for node in nodes:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        else:
            targets, value = [node.target], node.value
        for t in targets:
            for sub in flatten_targets(t):
                if (isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name)
                        and sub.value.id == selfname and sub.attr not in out):
                    v = value if not isinstance(t, (ast.Tuple, ast.List)) else None
                    getter = None
                    if v is None and isinstance(node, ast.AnnAssign):
                        getter = (lambda a=node.annotation: infer_annotation(ctx, a, lookup))
                    site = Site(ctx, sub.attr, sub.end_lineno,
                                sub.end_col_offset - len(sub.attr), "statement", node, sub)
                    site.full_name = ctx.full_name(cls.node, cls.node.name) + "." + sub.attr
                    out[sub.attr] = Binding(sub.attr, ctx, expr=v, lookup=lookup,
                                            getter=getter, site=site)
    return out


def flatten_targets(t):
    if isinstance(t, (ast.Tuple, ast.List)):
        for e in t.elts:
            yield from flatten_targets(e)
    elif isinstance(t, ast.Starred):
        yield from flatten_targets(t.value)
    else:
        yield t


# --------------------------------------------------------------------------
# Bindings

class Site:
    """Location where a name is bound."""

    def __init__(self, ctx, name, line, col, kind, node, pos_node=None):
        self.ctx = ctx
        self.name = name
        self.line = line
        self.col = col
        self.kind = kind  # statement / function / class / param / import
        self.node = node
        self.pos_node = pos_node if pos_node is not None else node
        self.full_name = None


class Binding:
    """A name bound to something; value inferred lazily."""

    def __init__(self, name, ctx, expr=None, lookup=None, value=None,
                 fixed_kind=None, getter=None, site=None):
        self.name = name
        self.ctx = ctx
        self.expr = expr
        self.lookup = lookup
        self._value = value
        self._resolved = value is not None
        self.fixed_kind = fixed_kind
        self.getter = getter
        self.site = site
        self._busy = False

    def compute(self):
        if self.getter is not None:
            return self.getter()
        if self.expr is not None and self.ctx is not None:
            return self.ctx.infer(self.expr, self.lookup)
        return None

    def value(self):
        if self._resolved:
            return self._value
        if self._busy:
            return None
        self._busy = True
        try:
            self._value = self.compute()
        except Exception:
            self._value = None
        finally:
            self._busy = False
        self._resolved = True
        return self._value

    def kind(self):
        if self.fixed_kind is not None:
            return self.fixed_kind
        v = self.value()
        if v is None:
            return "statement", "statement"
        return v.kind(self.name)

    def def_items(self):
        return [self]


class MultiBinding(Binding):
    def __init__(self, name, children):
        Binding.__init__(self, name, None)
        self.children = children
        fixed = [c.fixed_kind for c in children if c.fixed_kind is not None]
        self.fixed_kind = fixed[0] if fixed and len(fixed) == len(children) else None

    def compute(self):
        return make_union([c.value() for c in self.children])

    def kind(self):
        if self.fixed_kind is not None:
            return self.fixed_kind
        for c in reversed(self.children):
            v = c.value()
            if v is not None:
                return v.kind(self.name)
        return "statement", "statement"

    def def_items(self):
        out = []
        for c in self.children:
            out.extend(c.def_items())
        return out


class NarrowBinding(Binding):
    def __init__(self, orig, fn, name):
        Binding.__init__(self, name, None)
        self.orig = orig
        self.fn = fn
        if orig is not None:
            self.fixed_kind = orig.fixed_kind

    def compute(self):
        return self.fn(self.orig.value() if self.orig is not None else None)

    def def_items(self):
        return self.orig.def_items() if self.orig is not None else []


class RealAttrBinding(Binding):
    def __init__(self, name, owner):
        Binding.__init__(self, name, None)
        self.owner = owner

    def value(self):
        if not self._resolved:
            self._resolved = True
            try:
                self._value = real_to_value(getattr(self.owner, self.name))
            except Exception:
                self._value = None
        return self._value

    def kind(self):
        try:
            obj = getattr(self.owner, self.name)
        except Exception:
            return "statement", "statement"
        return describe_real(self.name, obj)


def find_name_col(ctx, line, start, name):
    try:
        text = ctx.lines[line - 1]
    except (IndexError, TypeError):
        return start
    m = re.compile(r"\b%s\b" % re.escape(name)).search(text, start)
    return m.start() if m else start


def collect_bindings(body, ctx, lookup, limit):
    """Collect names bound by the statements of a scope body.

    limit is None or (line, col): only bindings before the cursor count.
    Branches are merged so that a name may be bound by several statements.
    """

    def before(node):
        if limit is None:
            return True
        end = (getattr(node, "end_lineno", node.lineno) or node.lineno,
               getattr(node, "end_col_offset", 0) or 0)
        return end <= limit

    def contains(s):
        return limit is not None and s.lineno <= limit[0] <= (s.end_lineno or s.lineno)

    def copy(state):
        return {k: list(v) for k, v in state.items()}

    def merge(*states):
        out = {}
        for st in states:
            for k, v in st.items():
                lst = out.setdefault(k, [])
                for b in v:
                    if all(b is not x for x in lst):
                        lst.append(b)
        return out

    def add(state, name, binding):
        state[name] = [binding]

    def add_target(state, t, value, stmt, getter=None):
        if isinstance(t, ast.Name):
            site = Site(ctx, t.id, t.lineno, t.col_offset, "statement", stmt, t)
            add(state, t.id, Binding(t.id, ctx, expr=value, lookup=lookup,
                                     getter=getter, site=site))
        elif isinstance(t, (ast.Tuple, ast.List)):
            elts = None
            if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(t.elts) \
                    and not any(isinstance(e, ast.Starred) for e in t.elts):
                elts = value.elts
            for i, e in enumerate(t.elts):
                add_target(state, e, elts[i] if elts else None, stmt)
        elif isinstance(t, ast.Starred):
            add_target(state, t.value, None, stmt)

    def visit(stmts, state):
        for s in stmts:
            if limit is not None and s.lineno > limit[0]:
                break
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
                site = Site(ctx, s.name, s.lineno, def_name_col(ctx, s), "function", s)
                add(state, s.name, Binding(s.name, ctx, value=AstFunction(ctx, s, lookup),
                                           site=site))
            elif isinstance(s, ast.ClassDef):
                site = Site(ctx, s.name, s.lineno, def_name_col(ctx, s), "class", s)
                add(state, s.name, Binding(s.name, ctx, value=AstClass(ctx, s), site=site))
            elif isinstance(s, ast.Assign):
                if before(s):
                    for t in s.targets:
                        add_target(state, t, s.value, s)
            elif isinstance(s, ast.AnnAssign):
                if before(s):
                    getter = None
                    if s.value is None:
                        getter = (lambda a=s.annotation: infer_annotation(ctx, a, lookup))
                    add_target(state, s.target, s.value, s, getter)
            elif isinstance(s, ast.AugAssign):
                if before(s) and isinstance(s.target, ast.Name) and s.target.id not in state:
                    add_target(state, s.target, None, s)
            elif isinstance(s, (ast.For, ast.AsyncFor, ast.While)):
                if isinstance(s, (ast.For, ast.AsyncFor)) and before(s.target):
                    add_target(state, s.target, None, s)
                if contains(s):
                    state = visit(s.body, state)
                    state = visit(s.orelse, state)
                else:
                    after = visit(s.body, copy(state))
                    state = merge(state, after)
                    state = visit(s.orelse, state)
            elif isinstance(s, ast.If):
                if contains(s):
                    if s.orelse and limit[0] >= s.orelse[0].lineno:
                        state = visit(s.orelse, state)
                    else:
                        state = visit(s.body, state)
                else:
                    a = visit(s.body, copy(state))
                    b = visit(s.orelse, copy(state))
                    state = merge(a, b)
            elif isinstance(s, (ast.With, ast.AsyncWith)):
                for item in s.items:
                    if item.optional_vars is not None and before(item.optional_vars):
                        add_target(state, item.optional_vars, item.context_expr, s)
                state = visit(s.body, state)
            elif isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
                if contains(s):
                    state = visit(s.body, state)
                    for h in s.handlers:
                        if h.lineno <= limit[0] <= (h.end_lineno or h.lineno):
                            if h.name:
                                add_handler(state, h)
                            state = visit(h.body, state)
                    state = visit(s.orelse, state)
                    state = visit(s.finalbody, state)
                else:
                    after = visit(s.body, copy(state))
                    after = visit(s.orelse, after)
                    results = [after]
                    for h in s.handlers:
                        st = copy(after)
                        if h.name:
                            add_handler(st, h)
                        results.append(visit(h.body, st))
                    state = merge(*results)
                    state = visit(s.finalbody, state)
            elif isinstance(s, ast.Import):
                if before(s):
                    for alias in s.names:
                        aline = getattr(alias, "lineno", s.lineno)
                        acol = getattr(alias, "col_offset", s.col_offset)
                        if alias.asname:
                            nm = alias.asname
                            full = alias.name
                            col = asname_col(ctx, aline, acol, nm)
                            getter = (lambda f=full: ctx.import_module(f, 0))
                        else:
                            nm = alias.name.split(".")[0]
                            col = acol
                            getter = (lambda f=nm: ctx.import_module(f, 0))
                        site = Site(ctx, nm, aline, col, "import", s)
                        add(state, nm, Binding(nm, ctx, getter=getter, site=site))
            elif isinstance(s, ast.ImportFrom):
                if before(s):
                    modname = s.module or ""
                    level = s.level or 0
                    for alias in s.names:
                        if alias.name == "*":
                            mod = ctx.import_module(modname, level)
                            for n, b in star_names(mod).items():
                                add(state, n, b)
                        else:
                            nm = alias.asname or alias.name
                            aline = getattr(alias, "lineno", s.lineno)
                            acol = getattr(alias, "col_offset", None)
                            if acol is None:
                                acol = find_name_col(ctx, aline, s.col_offset, alias.name)
                            col = asname_col(ctx, aline, acol, nm) if alias.asname else acol
                            site = Site(ctx, nm, aline, col, "import", s)
                            add(state, nm, Binding(nm, ctx, site=site, getter=(
                                lambda m=modname, lv=level, a=alias.name: ctx.import_from(m, lv, a))))
            elif hasattr(ast, "Match") and isinstance(s, ast.Match):
                if contains(s):
                    for case in s.cases:
                        if case.pattern.lineno <= limit[0]:
                            state = visit(case.body, state)
                else:
                    results = [state]
                    for case in s.cases:
                        results.append(visit(case.body, copy(state)))
                    state = merge(*results)
            elif isinstance(s, ast.Expr):
                for node in ast.walk(s):
                    if isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name) \
                            and before(s):
                        add_target(state, node.target, node.value, s)
        return state

    def add_handler(state, h):
        exc_type = h.type
        line = h.lineno
        col = asname_col(ctx, line, h.col_offset, h.name)
        site = Site(ctx, h.name, line, col, "statement", h)
        add(state, h.name, Binding(h.name, ctx, site=site, getter=(
            lambda et=exc_type: _call(ctx.infer(et, lookup)) if et is not None else None)))

    final = visit(body, {})
    out = {}
    for name, lst in final.items():
        if len(lst) == 1:
            out[name] = lst[0]
        elif lst:
            out[name] = MultiBinding(name, lst)
    return out


def asname_col(ctx, line, start, name):
    try:
        text = ctx.lines[line - 1]
    except (IndexError, TypeError):
        return start
    m = re.compile(r"\bas\s+(%s)\b" % re.escape(name)).search(text, start)
    return m.start(1) if m else start


def def_name_col(ctx, node):
    try:
        text = ctx.lines[node.lineno - 1]
    except (IndexError, TypeError):
        return node.col_offset
    m = re.compile(r"(?:def|class)\s+(%s)\b" % re.escape(node.name)).search(text, node.col_offset)
    return m.start(1) if m else node.col_offset


def _call(v):
    return v.call() if v is not None else None


def star_names(mod):
    if mod is None:
        return {}
    if isinstance(mod, AstModule):
        return mod.public_names()
    if isinstance(mod, RealValue) and inspect.ismodule(mod.obj):
        names = getattr(mod.obj, "__all__", None)
        if not isinstance(names, (list, tuple)):
            names = [n for n in dir(mod.obj) if not n.startswith("_")]
        out = {}
        for n in names:
            if isinstance(n, str) and hasattr(mod.obj, n):
                out[n] = RealAttrBinding(n, mod.obj)
        return out
    return {}


# --------------------------------------------------------------------------
# Module context

_real_cache = {}


def import_real(name):
    if name in _real_cache:
        return _real_cache[name]
    mod = None
    try:
        mod = importlib.import_module(name)
    except BaseException:
        mod = None
    _real_cache[name] = mod
    return mod


_ctx_cache = {}


class ModuleContext:
    def __init__(self, path, tree, directory, package_dir=None, lines=None):
        self.path = path
        self.tree = tree
        self.directory = directory
        self.package_dir = package_dir
        self.lines = lines or []
        self._globals = None
        self._parents = None
        self.attr_cache = {}

    @classmethod
    def from_file(cls, path):
        path = os.path.abspath(path)
        if path in _ctx_cache:
            return _ctx_cache[path]
        try:
            with open(path, "rb") as fh:
                text = fh.read().decode("utf-8", errors="replace")
        except OSError:
            return None
        if text.startswith("﻿"):
            text = text[1:]
        lines = [l.rstrip("\r") for l in text.split("\n")]
        ctx = cls(path, tolerant_parse(lines), os.path.dirname(path), lines=lines)
        _ctx_cache[path] = ctx
        return ctx

    # -- structure
    def parents(self):
        if self._parents is None:
            parents = {}
            prefixes = {}

            def rec(node, prefix):
                for child in ast.iter_child_nodes(node):
                    parents[id(child)] = node
                    prefixes[id(child)] = prefix
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        rec(child, prefix + [child.name])
                    else:
                        rec(child, prefix)

            rec(self.tree, [])
            self._parents = (parents, prefixes)
        return self._parents

    def parent_of(self, node):
        return self.parents()[0].get(id(node))

    def prefix_of(self, node):
        return self.parents()[1].get(id(node), [])

    def full_name(self, node, name):
        return ".".join([module_name_of(self.path)] + self.prefix_of(node) + [name])

    def stmt_of(self, node):
        n = node
        while n is not None and not isinstance(n, ast.stmt):
            n = self.parent_of(n)
        return n

    # -- globals
    def global_bindings(self):
        if self._globals is None:
            self._globals = {}
            self._globals = collect_bindings(self.tree.body, self, self.global_lookup, None)
        return self._globals

    def global_lookup(self, name):
        b = self.global_bindings().get(name)
        if b is not None:
            return b
        return builtin_bindings().get(name)

    def explicit_all(self):
        for s in self.tree.body:
            if isinstance(s, ast.Assign):
                for t in s.targets:
                    if isinstance(t, ast.Name) and t.id == "__all__":
                        try:
                            v = ast.literal_eval(s.value)
                            return [x for x in v if isinstance(x, str)]
                        except Exception:
                            return None
        return None

    # -- imports
    def _local_module_path(self, base_dir, parts):
        """Return a .py file path, or a directory path for namespace packages."""
        d = base_dir
        for i, p in enumerate(parts):
            last = i == len(parts) - 1
            if last:
                f = os.path.join(d, p + ".py")
                init = os.path.join(d, p, "__init__.py")
                if os.path.isfile(init):
                    return init
                if os.path.isfile(f):
                    return f
                if os.path.isdir(os.path.join(d, p)) and p.isidentifier():
                    return os.path.join(d, p)
                return None
            d = os.path.join(d, p)
            if not os.path.isdir(d):
                return None
        return None

    def import_module(self, name, level, stub=True):
        parts = [p for p in name.split(".") if p] if name else []
        root = project_root()
        if level > 0:
            base = self.directory
            for _ in range(level - 1):
                base = os.path.dirname(base)
            if not within(base, root):
                return None
            if not parts:
                return module_from_path(base, os.path.basename(base), stub)
            f = self._local_module_path(base, parts)
            return module_from_path(f, parts[-1], stub) if f else None
        if not parts:
            return None
        for sroot in search_roots():
            f = self._local_module_path(sroot, parts)
            if f is not None:
                return module_from_path(f, parts[-1], stub)
        if stub:
            s = stubs_dir_file(parts)
            if s is not None:
                return local_module(s, parts[-1])
        mod = import_real(".".join(parts))
        if mod is not None:
            return RealValue(mod)
        return None

    def import_from(self, modname, level, attr, stub=True):
        mod = self.import_module(modname, level, stub)
        if mod is None:
            return None
        v = mod.getattr(attr)
        if v is not None:
            return v
        if isinstance(mod, RealValue):
            full = (modname + "." + attr) if modname else attr
            return self.import_module(full, level, stub)
        return None

    def resolve_submodule(self, name):
        if os.path.basename(self.path) != "__init__.py":
            return None
        f = self._local_module_path(self.directory, [name])
        return module_from_path(f, name) if f else None

    # -- inference
    def infer(self, expr, lookup, depth=0):
        if expr is None or depth > MAX_DEPTH:
            return None
        if isinstance(expr, ast.Constant):
            return RealValue(type(expr.value), is_instance=True)
        if isinstance(expr, ast.JoinedStr):
            return RealValue(str, is_instance=True)
        if isinstance(expr, (ast.List, ast.ListComp)):
            return RealValue(list, is_instance=True)
        if isinstance(expr, (ast.Dict, ast.DictComp)):
            return RealValue(dict, is_instance=True)
        if isinstance(expr, (ast.Set, ast.SetComp)):
            return RealValue(set, is_instance=True)
        if isinstance(expr, ast.Tuple):
            return RealValue(tuple, is_instance=True)
        if isinstance(expr, ast.GeneratorExp):
            return None
        if isinstance(expr, ast.Name):
            b = lookup(expr.id) if lookup else None
            return b.value() if b is not None else None
        if isinstance(expr, ast.Attribute):
            base = self.infer(expr.value, lookup, depth + 1)
            return base.getattr(expr.attr) if base is not None else None
        if isinstance(expr, ast.Call):
            f = self.infer(expr.func, lookup, depth + 1)
            return f.call(CallArgs(expr, self, lookup)) if f is not None else None
        if isinstance(expr, ast.NamedExpr):
            return self.infer(expr.value, lookup, depth + 1)
        if isinstance(expr, ast.IfExp):
            return make_union([self.infer(expr.body, lookup, depth + 1),
                               self.infer(expr.orelse, lookup, depth + 1)])
        if isinstance(expr, ast.BoolOp):
            return make_union([self.infer(v, lookup, depth + 1) for v in expr.values])
        if isinstance(expr, ast.Compare):
            return RealValue(bool, is_instance=True)
        if isinstance(expr, ast.UnaryOp):
            if isinstance(expr.op, ast.Not):
                return RealValue(bool, is_instance=True)
            return self.infer(expr.operand, lookup, depth + 1)
        if isinstance(expr, ast.BinOp):
            left = self.infer(expr.left, lookup, depth + 1)
            right = self.infer(expr.right, lookup, depth + 1)
            return binop_result(left, right)
        if isinstance(expr, ast.Await):
            return None
        return None


NUMERIC_ORDER = [bool, int, float, complex]


def binop_result(left, right):
    if isinstance(left, RealValue) and left.is_instance:
        if isinstance(right, RealValue) and right.is_instance:
            a, b = left.obj, right.obj
            if a in NUMERIC_ORDER and b in NUMERIC_ORDER:
                t = NUMERIC_ORDER[max(NUMERIC_ORDER.index(a), NUMERIC_ORDER.index(b), 1)]
                return RealValue(t, is_instance=True)
        return left
    return None


def local_module(path, name):
    ctx = ModuleContext.from_file(path)
    if ctx is None:
        return None
    return AstModule(ctx, name)


def stubs_dir_file(parts):
    """Stub in the project's stubs/ directory for a dotted module name."""
    if not parts:
        return None
    base = os.path.join(project_root(), "stubs", *parts)
    for cand in (base + ".pyi", os.path.join(base, "__init__.pyi")):
        if os.path.isfile(cand):
            return cand
    return None


def find_stub(path):
    """Return the .pyi stub for a runtime module file, or None."""
    if not path or not path.endswith(".py"):
        return None
    inline = path[:-3] + ".pyi"
    if os.path.isfile(inline):
        return inline
    if within(path, project_root()):
        modname = module_name_of(path)
        if modname:
            return stubs_dir_file(modname.split("."))
    return None


def module_from_path(path, name, stub=True):
    if path is None:
        return None
    if os.path.isdir(path):
        init = os.path.join(path, "__init__.py")
        if os.path.isfile(init):
            return module_from_path(init, name, stub)
        return NamespaceModule(path, name)
    if stub:
        s = find_stub(path)
        if s is not None:
            return local_module(s, name)
    return local_module(path, name)


def project_root():
    return ROOT or os.getcwd()


def search_roots():
    """Directories searched for absolute imports of project modules."""
    cfg = PROJECT_CONFIG
    explicit = [p for p in (cfg.get("sys_path") or []) if isinstance(p, str)]
    added = [p for p in (cfg.get("added_sys_path") or []) if isinstance(p, str)]
    if explicit:
        roots = list(explicit)
    elif SETTINGS["smart_sys_path"]:
        roots = [project_root()]
    else:
        roots = []
    roots.extend(added)
    out = []
    for r in roots:
        if not os.path.isabs(r):
            r = os.path.join(project_root(), r)
        r = os.path.abspath(r)
        if r not in out:
            out.append(r)
    return out


def within(path, root):
    path = os.path.abspath(path)
    root = os.path.abspath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def package_entries(directory):
    """Map submodule name -> path for modules/packages inside directory."""
    out = {}
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return out
    for fn in names:
        full = os.path.join(directory, fn)
        if fn.endswith(".py") and os.path.isfile(full):
            nm = fn[:-3]
            if nm.isidentifier() and nm != "__init__":
                out.setdefault(nm, full)
        elif os.path.isdir(full) and fn.isidentifier() and not fn.startswith("."):
            if os.path.isfile(os.path.join(full, "__init__.py")) or _has_python(full):
                out.setdefault(fn, full)
    return out


def _has_python(directory, depth=0):
    if depth > 3:
        return False
    try:
        for fn in os.listdir(directory):
            full = os.path.join(directory, fn)
            if fn.endswith(".py"):
                return True
            if os.path.isdir(full) and fn.isidentifier() and _has_python(full, depth + 1):
                return True
    except OSError:
        pass
    return False


class ModuleEntry(Binding):
    """Completion candidate for a module/package name."""

    def __init__(self, name):
        Binding.__init__(self, name, None, fixed_kind=("module", "module %s" % name))


class NamespaceModule(Value):
    def __init__(self, directory, name):
        self.directory = directory
        self.name = name

    def kind(self, name):
        return "module", "module %s" % name

    def attributes(self):
        return {n: ModuleEntry(n) for n in package_entries(self.directory)}

    def public_names(self):
        return {}

    def getattr(self, name):
        p = package_entries(self.directory).get(name)
        return module_from_path(p, name) if p else None


_builtins = None


def builtin_bindings():
    global _builtins
    if _builtins is None:
        _builtins = {}
        for n in dir(builtins):
            if n in KEYWORDS:
                continue
            _builtins[n] = RealAttrBinding(n, builtins)
    return _builtins


KEYWORDS = list(keyword.kwlist)


class RuntimeValue(Value):
    """A value known only from an interpreter namespace."""

    def __init__(self, name, spec):
        self.name = name
        self.spec = spec

    @property
    def typ(self):
        t = self.spec.get("type")
        return t if isinstance(t, str) and t else "object"

    def kind(self, name):
        return self.typ, "%s (runtime)" % self.typ

    def attributes(self):
        out = {}
        for a in self.spec.get("attributes") or []:
            if isinstance(a, str) and a not in out:
                out[a] = Binding(a, None, fixed_kind=("statement", "statement"))
        return out

    def getattr(self, name):
        return None

    def call(self, args=None):
        return None


_ns_bindings = None


def namespace_bindings():
    """name -> Binding for interpreter namespaces (first namespace wins)."""
    global _ns_bindings
    if _ns_bindings is None:
        _ns_bindings = {}
        for ns in NAMESPACES or []:
            if not isinstance(ns, dict):
                continue
            for k, spec in ns.items():
                if not isinstance(k, str) or k in _ns_bindings:
                    continue
                if not isinstance(spec, dict):
                    spec = {}
                v = RuntimeValue(k, spec)
                _ns_bindings[k] = Binding(k, None, value=v, fixed_kind=v.kind(k))
    return _ns_bindings


# --------------------------------------------------------------------------
# Cursor scope analysis

def indent_of(text):
    return len(text) - len(text.lstrip(" \t"))


def scope_contains(node, lines, line, cursor_indent):
    if node.lineno >= line:
        return False
    end = node.end_lineno or node.lineno
    if line <= end:
        return True
    if cursor_indent <= node.col_offset:
        return False
    for ln in range(end + 1, line):
        t = lines[ln - 1]
        if t.strip() and not t.strip().startswith("#") and indent_of(t) <= node.col_offset:
            return False
    return True


def find_scope_chain(tree, lines, line, cursor_indent):
    """Return list of (node, parent_class) from outermost to innermost."""
    chain = []

    def search(stmts, parent):
        for s in stmts:
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if scope_contains(s, lines, line, cursor_indent):
                    chain.append((s, parent))
                    search(s.body, s if isinstance(s, ast.ClassDef) else None)
                    return True
            else:
                for field in ("body", "orelse", "finalbody"):
                    sub = getattr(s, field, None)
                    if isinstance(sub, list) and sub and isinstance(sub[0], ast.stmt):
                        if search(sub, parent):
                            return True
                for h in getattr(s, "handlers", []) or []:
                    if search(h.body, parent):
                        return True
                for c in getattr(s, "cases", []) or []:
                    if search(c.body, parent):
                        return True
        return False

    search(tree.body, None)
    return chain


def param_bindings(func, parent_class, ctx, lookup):
    decorators = decorator_names(func)
    bound = None
    positional = func.args.posonlyargs + func.args.args
    if parent_class is not None and positional and "staticmethod" not in decorators:
        cls = AstClass(ctx, parent_class)
        bound = cls if "classmethod" in decorators else AstInstance(cls)
    return AstFunction(ctx, func, lookup).bind_params(None, bound)


def build_lookup(ctx, tree, lines, line, col, limit, nav=False):
    """Build the name lookup visible at the cursor."""
    cur = lines[line - 1] if 0 < line <= len(lines) else ""
    cursor_indent = indent_of(cur) if cur.strip() else col
    chain = find_scope_chain(tree, lines, line, cursor_indent)
    in_function = any(not isinstance(n, ast.ClassDef) for n, _ in chain)
    holder = []
    global_limit = None if (nav and in_function) else limit
    global_scope = collect_bindings(tree.body, ctx, lambda n: holder[0](n), global_limit)
    scopes = []

    def make_lookup(idx):
        def lookup(name):
            for sc in scopes[idx:]:
                if name in sc:
                    return sc[name]
            if name in global_scope:
                return global_scope[name]
            b = builtin_bindings().get(name)
            if b is None:
                b = namespace_bindings().get(name)
            return b
        return lookup

    pending = []
    for i, (node, parent) in enumerate(chain):
        is_innermost = i == len(chain) - 1
        if isinstance(node, ast.ClassDef):
            if is_innermost:
                pending.append(("class", node, parent))
            continue
        pending.append(("func", node, parent))
    pending.reverse()  # innermost first
    for _ in pending:
        scopes.append({})
    for idx, (kind, node, parent) in enumerate(pending):
        lookup = make_lookup(idx + 1)
        sc = {}
        if kind == "func":
            sc.update(param_bindings(node, parent, ctx, lookup))
        own_lookup = make_lookup(idx)
        sc.update(collect_bindings(node.body, ctx, own_lookup, limit))
        scopes[idx] = sc
    holder.append(make_lookup(len(scopes)))
    return make_lookup(0), scopes, global_scope


# --------------------------------------------------------------------------
# Flow-sensitive narrowing

def _class_targets(ctx, texpr, lookup):
    v = ctx.infer(texpr, lookup) if not isinstance(texpr, ast.Tuple) else \
        make_union([ctx.infer(e, lookup) for e in texpr.elts])
    return [m for m in members_of(v)
            if isinstance(m, AstClass) or (isinstance(m, RealValue) and not m.is_instance
                                           and inspect.isclass(m.obj))]


def _is_instance_of(m, classes):
    for c in classes:
        if isinstance(c, AstClass) and isinstance(m, AstInstance) and m.cls.node is c.node:
            return True
        if isinstance(c, RealValue) and isinstance(m, RealValue) and m.is_instance:
            try:
                if issubclass(m.obj, c.obj):
                    return True
            except TypeError:
                pass
    return False


def _instances(classes):
    out = []
    for c in classes:
        out.append(AstInstance(c) if isinstance(c, AstClass) else RealValue(c.obj, is_instance=True))
    return make_union(out)


def _is_none(m):
    return isinstance(m, RealValue) and m.is_instance and m.obj is type(None)


def narrowing_conditions(ctx, test, positive, lookup):
    """Return list of (name, fn) where fn maps old value -> narrowed value."""
    out = []
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return narrowing_conditions(ctx, test.operand, not positive, lookup)
    if isinstance(test, ast.BoolOp):
        if (isinstance(test.op, ast.And) and positive) or (isinstance(test.op, ast.Or) and not positive):
            for v in test.values:
                out.extend(narrowing_conditions(ctx, v, positive, lookup))
        return out
    if (isinstance(test, ast.Call) and isinstance(test.func, ast.Name)
            and test.func.id == "isinstance" and len(test.args) == 2
            and isinstance(test.args[0], ast.Name)):
        name = test.args[0].id
        texpr = test.args[1]
        if positive:
            def fn(old, texpr=texpr):
                classes = _class_targets(ctx, texpr, lookup)
                return _instances(classes)
        else:
            def fn(old, texpr=texpr):
                classes = _class_targets(ctx, texpr, lookup)
                return make_union([m for m in members_of(old) if not _is_instance_of(m, classes)])
        out.append((name, fn))
        return out
    if (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name)
            and len(test.ops) == 1 and isinstance(test.ops[0], (ast.Is, ast.IsNot))
            and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value is None):
        is_none = isinstance(test.ops[0], ast.Is) == positive
        if is_none:
            out.append((test.left.id, lambda old: NONE_VALUE))
        else:
            out.append((test.left.id,
                        lambda old: make_union([m for m in members_of(old) if not _is_none(m)])))
        return out
    if isinstance(test, ast.Name) and positive:
        out.append((test.id, lambda old: make_union([m for m in members_of(old) if not _is_none(m)])))
    return out


def narrow_lookup(ctx, tree, lines, line, col, lookup):
    cur = lines[line - 1] if 0 < line <= len(lines) else ""
    cursor_indent = indent_of(cur) if cur.strip() else col
    conds = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.If, ast.While)):
            continue
        if node.lineno > line:
            continue
        test_end = node.test.end_lineno or node.lineno
        in_body = False
        in_else = False
        body_end = node.body[-1].end_lineno or node.body[-1].lineno
        if node.orelse and line >= node.orelse[0].lineno and \
                line <= (node.orelse[-1].end_lineno or node.orelse[-1].lineno):
            in_else = True
        elif test_end < line <= body_end:
            in_body = True
        elif line == node.body[0].lineno and col >= node.body[0].col_offset:
            in_body = True
        elif line > body_end and not node.orelse and cursor_indent > node.col_offset:
            in_body = all(not lines[ln - 1].strip() or indent_of(lines[ln - 1]) > node.col_offset
                          for ln in range(body_end + 1, line))
        if in_body:
            conds.append((node.lineno, narrowing_conditions(ctx, node.test, True, lookup)))
        elif in_else and isinstance(node, ast.If):
            conds.append((node.lineno, narrowing_conditions(ctx, node.test, False, lookup)))
    if not conds:
        return lookup
    conds.sort(key=lambda t: t[0])
    narrowed = {}
    for _, lst in conds:
        for name, fn in lst:
            prev = narrowed.get(name)
            if prev is None:
                prev = lookup(name)
            narrowed[name] = NarrowBinding(prev, fn, name)

    def wrapped(name):
        if name in narrowed:
            return narrowed[name]
        return lookup(name)
    return wrapped


# --------------------------------------------------------------------------
# File loading

def load_source(path, line, col):
    if not os.path.exists(path):
        raise SithError("file not found: %s" % path)
    if not os.path.isfile(path):
        raise SithError("not a regular file: %s" % path)
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise SithError("cannot read file: %s" % exc)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SithError("file is not valid UTF-8: %s" % exc)
    if text.startswith("﻿"):
        text = text[1:]
    lines = [l.rstrip("\r") for l in text.split("\n")]
    if line < 1 or line > len(lines):
        raise SithError("line %d out of range (1-%d)" % (line, len(lines)))
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise SithError("column %d out of range (0-%d)" % (col, len(cur)))
    tree = tolerant_parse(lines)
    abspath = os.path.abspath(path)
    ctx = ModuleContext(abspath, tree, os.path.dirname(abspath), lines=lines)
    _ctx_cache[abspath] = ctx
    return ctx, lines, tree, text


# --------------------------------------------------------------------------
# Completion

def scan_prefix(text, col):
    i = col
    while i > 0 and (text[i - 1].isalnum() or text[i - 1] == "_"):
        i -= 1
    return i, text[i:col]


def scan_expression(text, end):
    """Scan backwards from end (exclusive) to find an expression start."""
    i = end
    while i > 0 and text[i - 1] in " \t":
        i -= 1
    stop = i
    pairs = {")": "(", "]": "[", "}": "{"}
    while i > 0:
        ch = text[i - 1]
        if ch.isalnum() or ch == "_" or ch == ".":
            i -= 1
        elif ch in pairs:
            depth = 0
            j = i - 1
            found = False
            while j >= 0:
                c = text[j]
                if c in pairs:
                    depth += 1
                elif c in "([{":
                    depth -= 1
                    if depth == 0:
                        found = True
                        break
                elif c in "'\"":
                    k = text.rfind(c, 0, j)
                    if k < 0:
                        return None
                    j = k
                j -= 1
            if not found:
                return None
            i = j
        elif ch in "'\"":
            k = text.rfind(ch, 0, i - 1)
            if k < 0:
                return None
            i = k
            while i > 0 and text[i - 1] in "rRbBuUfF":
                i -= 1
        else:
            break
    return text[i:stop].strip()


def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    n, p = name, prefix
    if SETTINGS["case_insensitive"]:
        n = n.lower()
        p = p.lower()
    if fuzzy:
        it = iter(n)
        return all(ch in it for ch in p)
    return n.startswith(p)


def group_of(name, is_keyword):
    if is_keyword:
        return 3
    if name.startswith("__") and name.endswith("__"):
        return 2
    if name.startswith("_"):
        return 1
    return 0


def build_completions(candidates, prefix, fuzzy, keywords):
    """candidates: dict name -> Binding. keywords: list of keyword names."""
    items = []
    for name, b in candidates.items():
        if not matches(name, prefix, fuzzy):
            continue
        try:
            typ, desc = b.kind()
        except Exception:
            typ, desc = "statement", "statement"
        items.append((group_of(name, False), name.lower(), name, typ, desc))
    seen = set(candidates)
    for kw in keywords:
        if kw in seen or not matches(kw, prefix, fuzzy):
            continue
        items.append((3, kw.lower(), kw, "keyword", kw))
    items.sort(key=lambda t: (t[0], t[1], t[2]))
    out = []
    for _, _, name, typ, desc in items:
        comp = name[len(prefix):]
        if SETTINGS["add_bracket"] and typ in ("function", "class"):
            comp += "("
        out.append({"name": name, "complete": comp,
                    "type": typ, "description": desc})
    return out


_IMPORT_RE = re.compile(r"^\s*import\s+((?:[\w.]+(?:\s+as\s+\w+)?\s*,\s*)*)([\w.]*)$")
_FROM_MOD_RE = re.compile(r"^\s*from\s+(\.*)([\w.]*)$")
_FROM_NAMES_RE = re.compile(
    r"^\s*from\s+(\.*)([\w.]*)\s+import\s+\(?\s*"
    r"((?:\w+(?:\s+as\s+\w+)?\s*,\s*)*)(\w*)$")


def import_statement_text(lines, line, col):
    """Text of the (possibly multi-line, parenthesized) import statement up to the cursor."""
    cur = lines[line - 1][:col]
    seg = cur.split(";")[-1]
    if re.match(r"^\s*(import|from)\b", seg):
        return seg
    # parenthesized continuation of a from-import
    for k in range(line - 1, max(0, line - 50), -1):
        chunk = lines[k - 1:line - 1] + [cur]
        joined = " ".join(chunk)
        stripped = joined.split(";")[-1]
        if re.match(r"^\s*from\s", stripped):
            if stripped.count("(") > stripped.count(")"):
                return stripped.replace("\\", " ")
            return None
        if not lines[k - 1].rstrip().endswith((",", "(", "\\")):
            return None
    return None


def submodule_names(mod):
    out = {}
    if isinstance(mod, AstModule):
        if os.path.basename(mod.ctx.path) == "__init__.py":
            for n in package_entries(mod.ctx.directory):
                out[n] = ModuleEntry(n)
    elif isinstance(mod, NamespaceModule):
        for n in package_entries(mod.directory):
            out[n] = ModuleEntry(n)
    elif isinstance(mod, RealValue) and inspect.ismodule(mod.obj):
        paths = getattr(mod.obj, "__path__", None)
        if paths:
            try:
                import pkgutil
                for info in pkgutil.iter_modules(list(paths)):
                    out[info.name] = ModuleEntry(info.name)
            except Exception:
                pass
        for n, v in list(vars(mod.obj).items()):
            if inspect.ismodule(v) and getattr(v, "__name__", "") == "%s.%s" % (
                    mod.obj.__name__, n) or (inspect.ismodule(v) and n == "path"
                                             and mod.obj.__name__ == "os"):
                out.setdefault(n, ModuleEntry(n))
    return out


def top_level_modules():
    out = {}
    for sroot in search_roots():
        for n in package_entries(sroot):
            out.setdefault(n, ModuleEntry(n))
    names = set(getattr(sys, "stdlib_module_names", ())) | set(sys.builtin_module_names)
    for n in names:
        if n.isidentifier() and n not in out:
            out[n] = ModuleEntry(n)
    return out


def module_completion_candidates(ctx, dots, dotted):
    """Candidates for the module part of an import; dotted ends with the partial name."""
    parts = dotted.split(".")
    parents = parts[:-1]
    level = len(dots)
    if not parents and level == 0:
        return top_level_modules()
    if level and not parents:
        mod = ctx.import_module("", level)
    else:
        mod = ctx.import_module(".".join(parents), level)
    return submodule_names(mod)


def from_import_candidates(ctx, dots, modname):
    mod = ctx.import_module(modname, len(dots))
    if mod is None:
        return {}
    out = {}
    if isinstance(mod, AstModule):
        out.update(mod.public_names())
    elif isinstance(mod, RealValue) and inspect.ismodule(mod.obj):
        out.update(star_names(mod))
    for n, b in submodule_names(mod).items():
        if n not in out and not n.startswith("_"):
            out[n] = b
    return out


def import_completions(ctx, lines, line, col, prefix, fuzzy):
    text = import_statement_text(lines, line, col)
    if text is None:
        return None
    m = _IMPORT_RE.match(text)
    if m:
        return build_completions(module_completion_candidates(ctx, "", m.group(2)),
                                 prefix, fuzzy, [])
    m = _FROM_MOD_RE.match(text)
    if m:
        return build_completions(module_completion_candidates(ctx, m.group(1), m.group(2)),
                                 prefix, fuzzy, [])
    m = _FROM_NAMES_RE.match(text)
    if m:
        return build_completions(from_import_candidates(ctx, m.group(1), m.group(2)),
                                 prefix, fuzzy, [])
    if re.match(r"^\s*from\s+\.*[\w.]*\s+\w*$", text):
        return build_completions({}, prefix, fuzzy, ["import"])
    if re.match(r"^\s*(import|from)\s", text):
        return []
    return None


def complete(path, line, col, fuzzy=False):
    ctx, lines, tree, _ = load_source(path, line, col)
    cur = lines[line - 1]

    start, prefix = scan_prefix(cur, col)
    if prefix and prefix[0].isdigit():
        before_char = cur[start - 1] if start > 0 else ""
        if before_char != ".":
            return []

    imp = import_completions(ctx, lines, line, col, prefix, fuzzy)
    if imp is not None:
        return imp

    limit = (line, col)
    full_lookup, scopes, global_scope = build_lookup(ctx, tree, lines, line, col, limit)

    if start > 0 and cur[start - 1] == ".":
        expr_text = scan_expression(cur, start - 1)
        if not expr_text:
            return []
        try:
            expr = ast.parse(expr_text, mode="eval").body
        except SyntaxError:
            return []
        lookup = narrow_lookup(ctx, tree, lines, line, col, full_lookup)
        value = ctx.infer(expr, lookup)
        if value is None:
            return []
        try:
            attrs = value.attributes()
        except Exception:
            attrs = {}
        return build_completions(attrs, prefix, fuzzy, [])

    candidates = {}
    for sc in scopes:
        for n, b in sc.items():
            candidates.setdefault(n, b)
    for n, b in global_scope.items():
        candidates.setdefault(n, b)
    for n, b in builtin_bindings().items():
        candidates.setdefault(n, b)
    for n, b in namespace_bindings().items():
        candidates.setdefault(n, b)
    return build_completions(candidates, prefix, fuzzy, KEYWORDS)


# --------------------------------------------------------------------------
# Definitions (infer / goto)

def make_def(name, typ, full_name, module_path, line, column, description, docstring):
    return {"name": name, "type": typ, "full_name": full_name,
            "module_path": module_path, "line": line, "column": column,
            "description": description, "docstring": docstring or ""}


def func_description(node):
    try:
        params = ast.unparse(node.args)
    except Exception:
        params = "..."
    return "def %s(%s)" % (node.name, params)


def docstring_of(node):
    try:
        return ast.get_docstring(node) or ""
    except Exception:
        return ""


def class_def(ctx, node, instance=False):
    return make_def(node.name, "instance" if instance else "class",
                    ctx.full_name(node, node.name), module_path_of(ctx.path),
                    node.lineno, def_name_col(ctx, node),
                    ("instance of %s" if instance else "class %s") % node.name,
                    docstring_of(node))


def func_def(ctx, node):
    return make_def(node.name, "function", ctx.full_name(node, node.name),
                    module_path_of(ctx.path), node.lineno, def_name_col(ctx, node),
                    func_description(node), docstring_of(node))


def real_def(v, name=None):
    obj = v.obj
    if v.is_instance:
        tname = getattr(obj, "__name__", str(obj))
        typ, desc = "instance", "instance of %s" % tname
        target = obj
        name = tname
    else:
        name = getattr(obj, "__name__", None) or name or "?"
        typ, desc = describe_real(name, obj)
        target = obj
    if inspect.ismodule(target):
        modname = target.__name__
        full = modname
    else:
        modname = getattr(target, "__module__", None) or "builtins"
        qual = getattr(target, "__qualname__", None) or getattr(target, "__name__", name)
        full = "%s.%s" % (modname, qual)
    path = ""
    line = 0
    col = 0
    if modname != "builtins":
        try:
            src = inspect.getsourcefile(target)
            if src and os.path.isfile(src):
                path = module_path_of(src)
                if not inspect.ismodule(target):
                    srclines, line = inspect.getsourcelines(target)
                    m = re.search(r"(?:def|class)\s+(\w+)", srclines[0])
                    col = m.start(1) if m else 0
                else:
                    line = 1
        except Exception:
            pass
    return make_def(name, typ, full, path, line, col, desc, "")


def value_definitions(v, name=None):
    out = []
    for m in members_of(v):
        if isinstance(m, AstClass):
            out.append(class_def(m.ctx, m.node))
        elif isinstance(m, AstInstance):
            out.append(class_def(m.cls.ctx, m.cls.node, instance=True))
        elif isinstance(m, AstFunction):
            out.append(func_def(m.ctx, m.node))
        elif isinstance(m, BoundMethod):
            out.append(func_def(m.func.ctx, m.func.node))
        elif isinstance(m, AstModule):
            out.append(make_def(m.name, "module", module_name_of(m.ctx.path),
                                module_path_of(m.ctx.path), 1, 0, "module %s" % m.name,
                                docstring_of(m.ctx.tree)))
        elif isinstance(m, RealValue):
            out.append(real_def(m, name))
        elif isinstance(m, RuntimeValue):
            spec = m.spec
            orig = spec.get("name") if isinstance(spec.get("name"), str) else m.name
            mod = spec.get("module") if isinstance(spec.get("module"), str) else ""
            full = "%s.%s" % (mod, orig) if mod else orig
            val = spec.get("value") if isinstance(spec.get("value"), str) else ""
            out.append(make_def(m.name, m.typ, full, "", 0, 0,
                                "%s (runtime)" % m.typ, val))
    return out


def site_definition(site, binding):
    ctx = site.ctx
    node = site.node
    if site.kind == "function":
        return func_def(ctx, node)
    if site.kind == "class":
        return class_def(ctx, node)
    full = site.full_name or ctx.full_name(site.pos_node, site.name)
    path = module_path_of(ctx.path)
    if site.kind == "param":
        return make_def(site.name, "param", full, path, site.line, site.col,
                        "param %s" % site.name, "")
    try:
        text = ast.get_source_segment("\n".join(ctx.lines), node) or ""
    except Exception:
        text = ""
    desc = first_line(text) or site.name
    if site.kind == "import":
        typ = "module"
        try:
            v = binding.value()
            if v is not None:
                typ = v.kind(site.name)[0]
        except Exception:
            pass
        return make_def(site.name, typ, full, path, site.line, site.col, desc, "")
    return make_def(site.name, "statement", full, path, site.line, site.col, desc, "")


def binding_definitions(b):
    if b is None:
        return []
    out = []
    for item in b.def_items():
        if item.site is not None:
            out.append(site_definition(item.site, item))
        else:
            out.extend(value_definitions(item.value(), item.name))
    return out


def word_at(text_source, lines, line, col):
    cur = lines[line - 1]

    def is_ident(ch):
        return ch.isalnum() or ch == "_"

    if col < len(cur) and is_ident(cur[col]):
        pos = col
    elif col > 0 and is_ident(cur[col - 1]):
        pos = col - 1
    else:
        return None
    start = pos
    while start > 0 and is_ident(cur[start - 1]):
        start -= 1
    end = pos + 1
    while end < len(cur) and is_ident(cur[end]):
        end += 1
    word = cur[start:end]
    if not word.isidentifier():
        return None
    # reject names inside strings and comments
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text_source).readline):
            if tok.type in (tokenize.STRING, tokenize.COMMENT) or \
                    tokenize.tok_name.get(tok.type) == "FSTRING_MIDDLE":
                (sl, sc), (el, ec) = tok.start, tok.end
                if (sl, sc) <= (line, start) and (line, end) <= (el, ec):
                    return None
            if tok.start[0] > line:
                break
    except (tokenize.TokenError, SyntaxError, IndentationError):
        pass
    return start, end, word


def find_target(ctx, tree, line, start, word):
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if node.lineno == line and node.col_offset == start and node.id == word:
                return ("name", node)
        elif isinstance(node, ast.Attribute):
            if node.attr == word and node.end_lineno == line and \
                    node.end_col_offset - len(word) == start:
                return ("attr", node)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name == word and node.lineno == line and def_name_col(ctx, node) == start:
                return ("def", node)
        elif isinstance(node, ast.arg):
            if node.arg == word and node.lineno == line and node.col_offset == start:
                return ("arg", node)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if node.lineno <= line <= (node.end_lineno or node.lineno):
                for alias in node.names:
                    aline = getattr(alias, "lineno", node.lineno)
                    if aline != line:
                        continue
                    acol = getattr(alias, "col_offset", 0)
                    parts = alias.name.split(".")
                    off = acol
                    for i, p in enumerate(parts):
                        if p == word and off == start:
                            return ("alias", node, alias, i)
                        off += len(p) + 1
                    if alias.asname == word and asname_col(ctx, aline, acol, word) == start:
                        return ("alias", node, alias, len(parts) - 1)
    return None


def pick_site(b, line, col):
    if b is None:
        return None
    for item in b.def_items():
        if item.site is not None and item.site.line == line and item.site.col == col:
            return item
    return b


def navigate(cmd, path, line, col, follow=False):
    ctx, lines, tree, text = load_source(path, line, col)
    w = word_at(text, lines, line, col)
    if w is None:
        raise SithError("cursor is not on a name")
    start, end, word = w
    if keyword.iskeyword(word):
        if word in ("None", "True", "False"):
            if cmd == "infer":
                return value_definitions(RealValue(type(ast.literal_eval(word)), True))
            return []
        raise SithError("cursor is on a keyword")
    target = find_target(ctx, tree, line, start, word)
    if target is None:
        return []
    kind = target[0]
    node = target[1]
    limit = (line, start)
    lookup, _, _ = build_lookup(ctx, tree, lines, line, start, limit, nav=True)
    lookup = narrow_lookup(ctx, tree, lines, line, start, lookup)

    if kind == "name":
        if isinstance(node.ctx, ast.Store):
            stmt = ctx.stmt_of(node) or node
            slimit = (stmt.end_lineno or line, stmt.end_col_offset or 0)
            slookup, _, _ = build_lookup(ctx, tree, lines, line, start, slimit, nav=True)
            b = pick_site(slookup(node.id), node.lineno, node.col_offset)
        else:
            b = lookup(node.id)
        if cmd == "goto":
            if follow:
                return follow_binding(b)
            return binding_definitions(b)
        return value_definitions(b.value() if b is not None else None, word)
    if kind == "attr":
        base = ctx.infer(node.value, lookup)
        if base is None:
            return []
        if cmd == "goto":
            out = []
            for m in members_of(base):
                try:
                    b = m.attributes().get(node.attr)
                except Exception:
                    b = None
                if b is not None:
                    out.extend(follow_binding(b) if follow else binding_definitions(b))
                else:
                    out.extend(value_definitions(m.getattr(node.attr), word))
            return out
        return value_definitions(base.getattr(node.attr), word)
    if kind == "def":
        if isinstance(node, ast.ClassDef):
            return [class_def(ctx, node)]
        return [func_def(ctx, node)]
    if kind == "arg":
        func = ctx.parent_of(ctx.parent_of(node))
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if cmd == "goto":
                return [make_def(word, "param", ctx.full_name(node, word),
                                 module_path_of(ctx.path), node.lineno, node.col_offset,
                                 "param %s" % word, "")]
            return []
        parent = ctx.parent_of(func)
        parent_class = parent if isinstance(parent, ast.ClassDef) else None
        params = param_bindings(func, parent_class, ctx, lookup)
        b = params.get(word)
        if cmd == "goto":
            return binding_definitions(b)
        return value_definitions(b.value() if b is not None else None, word)
    if kind == "alias":
        stmt, alias, idx = target[1], target[2], target[3]
        parts = alias.name.split(".")
        if isinstance(stmt, ast.ImportFrom):
            value = ctx.import_from(stmt.module or "", stmt.level or 0, alias.name)
        else:
            value = ctx.import_module(".".join(parts[: idx + 1]), 0)
        if cmd == "goto" and follow:
            if isinstance(stmt, ast.ImportFrom):
                res = follow_attr_src(ctx, stmt, alias.name, set())
            else:
                res = module_definitions(value)
            if res:
                return res
        if cmd == "goto":
            nm = alias.asname or (alias.name if isinstance(stmt, ast.ImportFrom) else parts[0])
            b = lookup(nm)
            if b is not None:
                for item in b.def_items():
                    if item.site is not None and item.site.node is stmt:
                        return binding_definitions(item)
            site = Site(ctx, word, line, start, "import", stmt)
            return [site_definition(site, Binding(word, ctx, value=value))]
        return value_definitions(value, word)
    return []


def module_definitions(mod):
    if isinstance(mod, AstModule):
        return value_definitions(mod)
    return None


def follow_attr(mod, attr, seen):
    if isinstance(mod, AstModule):
        b = mod.all_globals().get(attr)
        if b is not None:
            res = follow_binding(b, seen, strict=True)
            if res:
                return res
            return None
        return module_definitions(mod.ctx.resolve_submodule(attr))
    if isinstance(mod, NamespaceModule):
        return module_definitions(mod.getattr(attr))
    return None


def follow_import_site(site, seen):
    key = (site.ctx.path, site.line, site.col)
    if key in seen:
        return None
    seen.add(key)
    stmt = site.node
    ctx = site.ctx
    if isinstance(stmt, ast.ImportFrom):
        for alias in stmt.names:
            if (alias.asname or alias.name) == site.name:
                break
        else:
            return None
        return follow_attr_src(ctx, stmt, alias.name, seen)
    if isinstance(stmt, ast.Import):
        for alias in stmt.names:
            if alias.asname == site.name:
                full = alias.name
                break
            if not alias.asname and alias.name.split(".")[0] == site.name:
                full = site.name
                break
        else:
            return None
        return module_definitions(ctx.import_module(full, 0, stub=False))
    return None


def follow_attr_src(ctx, stmt, attr, seen):
    """Follow `from X import attr` to the runtime source, else to the stub."""
    modname, level = stmt.module or "", stmt.level or 0
    src = ctx.import_module(modname, level, stub=False)
    res = follow_attr(src, attr, seen)
    if res:
        return res
    stubmod = ctx.import_module(modname, level, stub=True)
    if stubmod is not None and value_key(stubmod) != value_key(src):
        return follow_attr(stubmod, attr, seen)
    return res


def follow_binding(b, seen=None, strict=False):
    """Definitions of b, following import statements to their source."""
    if b is None:
        return []
    if seen is None:
        seen = set()
    out = []
    for item in b.def_items():
        site = item.site
        if site is None or site.kind != "import":
            out.extend(binding_definitions(item))
            continue
        res = follow_import_site(site, seen)
        if res:
            out.extend(res)
        elif not strict:
            out.extend(binding_definitions(item))
    return out


def finalize(defs):
    seen = set()
    out = []
    for d in defs:
        key = json.dumps(d, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    out.sort(key=lambda d: (d["module_path"], d["line"], d["column"]))
    return out


# --------------------------------------------------------------------------
# Signatures

def _unparse(node):
    try:
        return ast.unparse(node)
    except Exception:
        return "..."


def ast_signature(node, name, skip_first, docstring):
    """Build a signature dict (without index) plus a param index map."""
    a = node.args
    positional = list(a.posonlyargs) + list(a.args)
    defaults = [None] * (len(positional) - len(a.defaults)) + list(a.defaults)
    posonly_count = len(a.posonlyargs)
    items = list(zip(positional, defaults, [i < posonly_count for i in range(len(positional))]))
    if skip_first and items:
        items = items[1:]

    def fmt(p, d, prefix=""):
        s = prefix + p.arg
        if p.annotation is not None:
            s += ": " + _unparse(p.annotation)
        if d is not None:
            s += "=" + _unparse(d)
        return s

    params = []
    info = {"positional": [], "keyword": {}, "vararg": None, "kwarg": None}
    for p, d, posonly in items:
        info["positional"].append(len(params))
        if not posonly:
            info["keyword"][p.arg] = len(params)
        params.append(fmt(p, d))
    if a.vararg:
        info["vararg"] = len(params)
        params.append(fmt(a.vararg, None, "*"))
    elif a.kwonlyargs:
        params.append("*")
    for p, d in zip(a.kwonlyargs, a.kw_defaults):
        info["keyword"][p.arg] = len(params)
        params.append(fmt(p, d))
    if a.kwarg:
        info["kwarg"] = len(params)
        params.append(fmt(a.kwarg, None, "**"))
    desc = "def %s(%s)" % (name, ", ".join(params))
    if node.returns is not None:
        desc += " -> " + _unparse(node.returns)
    sig = {"name": name, "params": params, "index": None,
           "description": desc, "docstring": docstring or ""}
    return sig, info


def real_signature(obj, name):
    try:
        sig = inspect.signature(obj)
    except (TypeError, ValueError):
        return None
    params = []
    info = {"positional": [], "keyword": {}, "vararg": None, "kwarg": None}
    P = inspect.Parameter
    for p in sig.parameters.values():
        s = p.name
        if p.annotation is not P.empty:
            s += ": " + inspect.formatannotation(p.annotation)
        if p.default is not P.empty:
            s += "=" + repr(p.default)
        if p.kind == P.VAR_POSITIONAL:
            info["vararg"] = len(params)
            s = "*" + s
        elif p.kind == P.VAR_KEYWORD:
            info["kwarg"] = len(params)
            s = "**" + s
        else:
            if p.kind in (P.POSITIONAL_ONLY, P.POSITIONAL_OR_KEYWORD):
                info["positional"].append(len(params))
            if p.kind != P.POSITIONAL_ONLY:
                info["keyword"][p.name] = len(params)
        params.append(s)
    desc = "def %s(%s)" % (name, ", ".join(params))
    if sig.return_annotation is not inspect.Signature.empty:
        desc += " -> " + inspect.formatannotation(sig.return_annotation)
    try:
        doc = inspect.getdoc(obj) or ""
    except Exception:
        doc = ""
    sk = (getattr(obj, "__module__", "") or "", 0)
    return sk, {"name": name, "params": params, "index": None,
                "description": desc, "docstring": doc}, info


def overloads_of(ctx, node):
    parent = ctx.parent_of(node)
    body = getattr(parent, "body", None) or []
    return [s for s in body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))
            and s.name == node.name and "overload" in decorator_names(s)]


def callable_signatures(v):
    """List of (sort_key, sig, info) for a callable value."""
    out = []
    seen = set()

    def add_func(ctx, node, name, skip_first, doc=None):
        nodes = overloads_of(ctx, node) or [node]
        for n in nodes:
            if id(n) in seen:
                continue
            seen.add(id(n))
            sig, info = ast_signature(n, name, skip_first,
                                      doc if doc is not None else docstring_of(n))
            out.append(((module_path_of(ctx.path), n.lineno), sig, info))

    for m in members_of(v):
        if isinstance(m, AstFunction):
            add_func(m.ctx, m.node, m.node.name, False)
        elif isinstance(m, BoundMethod):
            add_func(m.func.ctx, m.func.node, m.func.node.name, True)
        elif isinstance(m, AstClass):
            b = m.class_attributes().get("__init__")
            init = None
            for iv in members_of(b.value() if b is not None else None):
                if isinstance(iv, AstFunction):
                    init = iv
                    break
            doc = docstring_of(m.node)
            if init is not None:
                add_func(init.ctx, init.node, m.node.name, True,
                         doc or docstring_of(init.node))
            elif id(m.node) not in seen:
                seen.add(id(m.node))
                out.append(((module_path_of(m.ctx.path), m.node.lineno),
                            {"name": m.node.name, "params": [], "index": None,
                             "description": "def %s()" % m.node.name, "docstring": doc},
                            {"positional": [], "keyword": {}, "vararg": None, "kwarg": None}))
        elif isinstance(m, AstInstance):
            b = m.attributes().get("__call__")
            for iv in members_of(b.value() if b is not None else None):
                if isinstance(iv, AstFunction):
                    add_func(iv.ctx, iv.node, iv.node.name, True)
        elif isinstance(m, RealValue) and not m.is_instance and callable(m.obj):
            name = getattr(m.obj, "__name__", None) or "?"
            r = real_signature(m.obj, name)
            if r is not None and id(m.obj) not in seen:
                seen.add(id(m.obj))
                out.append(r)
    out.sort(key=lambda t: t[0])
    return out


def find_call(lines, line, col):
    """Locate the innermost call whose argument list contains the cursor.

    Returns (paren_line, paren_col, segments) or None.  segments is a list of
    (keyword_name_or_None, is_star) for arguments up to and including the
    current one.
    """
    src = "\n".join(lines[:line - 1] + [lines[line - 1][:col]])
    toks = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            toks.append(tok)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    skip = (tokenize.NL, tokenize.COMMENT, tokenize.NEWLINE, tokenize.INDENT,
            tokenize.DEDENT, tokenize.ENDMARKER)
    toks = [t for t in toks if t.type not in skip]
    stack = []
    for i, t in enumerate(toks):
        if t.type == tokenize.OP:
            if t.string in "([{":
                stack.append(i)
            elif t.string in ")]}":
                if stack:
                    stack.pop()
    call_idx = None
    for i in reversed(stack):
        t = toks[i]
        if t.string != "(" or i == 0:
            continue
        prev = toks[i - 1]
        if (prev.type == tokenize.NAME and not keyword.iskeyword(prev.string)) or \
                (prev.type == tokenize.OP and prev.string in (")", "]")):
            call_idx = i
            break
    if call_idx is None:
        return None
    segments = [[]]
    depth = 0
    for t in toks[call_idx + 1:]:
        if t.type == tokenize.OP and t.string in "([{":
            depth += 1
        elif t.type == tokenize.OP and t.string in ")]}":
            depth -= 1
        elif depth == 0 and t.type == tokenize.OP and t.string == ",":
            segments.append([])
            continue
        segments[-1].append(t)
    out = []
    for seg in segments:
        kw = None
        star = False
        if len(seg) >= 2 and seg[0].type == tokenize.NAME and seg[1].string == "=":
            kw = seg[0].string
        elif seg and seg[0].string in ("*", "**"):
            star = True
        out.append((kw, star))
    pt = toks[call_idx]
    return pt.start[0], pt.start[1], out


def param_index(info, segments):
    kw, star = segments[-1]
    if star:
        return None
    if kw is not None:
        if kw in info["keyword"]:
            return info["keyword"][kw]
        return info["kwarg"]
    pos = sum(1 for k, _ in segments[:-1] if k is None)
    if pos < len(info["positional"]):
        return info["positional"][pos]
    return info["vararg"]


def signatures(path, line, col):
    ctx, lines, tree, _ = load_source(path, line, col)
    found = find_call(lines, line, col)
    if found is None:
        return []
    pl, pc, segments = found
    expr_text = scan_expression(lines[pl - 1], pc)
    if not expr_text:
        return []
    try:
        expr = ast.parse(expr_text, mode="eval").body
    except SyntaxError:
        return []
    lookup, _, _ = build_lookup(ctx, tree, lines, pl, pc, (pl, pc), nav=True)
    lookup = narrow_lookup(ctx, tree, lines, pl, pc, lookup)
    try:
        value = ctx.infer(expr, lookup)
    except RecursionError:
        value = None
    out = []
    for _, sig, info in callable_signatures(value):
        sig["index"] = param_index(info, segments)
        out.append(sig)
    return out


# --------------------------------------------------------------------------
# Scope analysis for references

class Scope:
    def __init__(self, node, parent, kind):
        self.node = node
        self.parent = parent
        self.kind = kind  # module / function / class
        self.locals = set()
        self.globals = set()
        self.nonlocals = set()

    def module(self):
        s = self
        while s.parent is not None:
            s = s.parent
        return s


class Occurrence:
    def __init__(self, scope, name, line, col, is_def, node=None, attr_of=None):
        self.scope = scope
        self.name = name
        self.line = line
        self.col = col
        self.is_def = is_def
        self.node = node
        self.attr_of = attr_of  # base expression for attribute occurrences


def analyze_scopes(ctx):
    """Return the list of occurrences of names in a module."""
    occs = []
    module = Scope(ctx.tree, None, "module")

    def name_occ(scope, name, line, col, is_def, node=None):
        occs.append(Occurrence(scope, name, line, col, is_def, node))
        if is_def:
            scope.locals.add(name)

    def visit_args(args, outer, inner):
        for d in list(args.defaults) + [d for d in args.kw_defaults if d is not None]:
            visit(d, outer)
        allargs = args.posonlyargs + args.args + args.kwonlyargs
        if args.vararg:
            allargs.append(args.vararg)
        if args.kwarg:
            allargs.append(args.kwarg)
        for p in allargs:
            if p.annotation is not None:
                visit(p.annotation, outer)
            name_occ(inner, p.arg, p.lineno, p.col_offset, True, p)

    def visit_comp(node, scope):
        inner = Scope(node, scope, "function")
        for i, gen in enumerate(node.generators):
            visit(gen.iter, scope if i == 0 else inner)
            visit(gen.target, inner)
            for c in gen.ifs:
                visit(c, inner)
        for field in ("elt", "key", "value"):
            sub = getattr(node, field, None)
            if sub is not None:
                visit(sub, inner)

    def visit(node, scope):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in node.decorator_list:
                visit(d, scope)
            name_occ(scope, node.name, node.lineno, def_name_col(ctx, node), True, node)
            inner = Scope(node, scope, "function")
            visit_args(node.args, scope, inner)
            if node.returns is not None:
                visit(node.returns, scope)
            for s in node.body:
                visit(s, inner)
        elif isinstance(node, ast.Lambda):
            inner = Scope(node, scope, "function")
            visit_args(node.args, scope, inner)
            visit(node.body, inner)
        elif isinstance(node, ast.ClassDef):
            for d in node.decorator_list:
                visit(d, scope)
            for b in node.bases:
                visit(b, scope)
            for k in node.keywords:
                visit(k.value, scope)
            name_occ(scope, node.name, node.lineno, def_name_col(ctx, node), True, node)
            inner = Scope(node, scope, "class")
            for s in node.body:
                visit(s, inner)
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            visit_comp(node, scope)
        elif isinstance(node, ast.Name):
            name_occ(scope, node.id, node.lineno, node.col_offset,
                     not isinstance(node.ctx, ast.Load), node)
        elif isinstance(node, ast.Attribute):
            visit(node.value, scope)
            occs.append(Occurrence(scope, node.attr, node.end_lineno,
                                   node.end_col_offset - len(node.attr),
                                   not isinstance(node.ctx, ast.Load), node, node.value))
        elif isinstance(node, ast.Global):
            scope.globals.update(node.names)
        elif isinstance(node, ast.Nonlocal):
            scope.nonlocals.update(node.names)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name == "*":
                    continue
                aline = getattr(alias, "lineno", node.lineno)
                acol = getattr(alias, "col_offset", None)
                if acol is None:
                    acol = find_name_col(ctx, aline, node.col_offset, alias.name.split(".")[0])
                if alias.asname:
                    nm = alias.asname
                    col = asname_col(ctx, aline, acol, nm)
                elif isinstance(node, ast.Import):
                    nm = alias.name.split(".")[0]
                    col = acol
                else:
                    nm = alias.name
                    col = acol
                name_occ(scope, nm, aline, col, True, node)
        elif isinstance(node, ast.ExceptHandler):
            if node.type is not None:
                visit(node.type, scope)
            if node.name:
                name_occ(scope, node.name, node.lineno,
                         asname_col(ctx, node.lineno, node.col_offset, node.name), True, node)
            for s in node.body:
                visit(s, scope)
        else:
            for child in ast.iter_child_nodes(node):
                visit(child, scope)

    for s in ctx.tree.body:
        visit(s, module)
    return occs


def resolve_scope(scope, name):
    s = scope
    first = True
    while s is not None:
        if name in s.globals:
            return s.module()
        if name in s.nonlocals:
            s = s.parent
            while s is not None and (s.kind == "class" or name not in s.locals):
                s = s.parent
            return s or scope.module()
        if s.kind == "class" and not first:
            s = s.parent
            continue
        if name in s.locals:
            return s
        first = False
        s = s.parent
    return scope.module()


def module_identity(path, name, seen=None):
    """Canonical identity of a module-level name, following plain re-imports."""
    if seen is None:
        seen = set()
    key = ("global", path, name)
    if key in seen or len(seen) > MAX_DEPTH:
        return key
    seen.add(key)
    ctx = ModuleContext.from_file(path)
    if ctx is None:
        return key
    b = ctx.global_bindings().get(name)
    if b is None:
        return key
    items = b.def_items()
    if not items or any(it.site is None or it.site.kind != "import" for it in items):
        return key
    stmt = items[0].site.node
    if isinstance(stmt, ast.ImportFrom):
        for alias in stmt.names:
            if (alias.asname or alias.name) == name:
                break
        else:
            return key
        mod = ctx.import_module(stmt.module or "", stmt.level or 0, stub=False)
        return value_identity_attr(mod, alias.name, seen) or key
    if isinstance(stmt, ast.Import):
        for alias in stmt.names:
            if alias.asname == name:
                return module_value_identity(ctx.import_module(alias.name, 0, stub=False)) or key
            if not alias.asname and alias.name.split(".")[0] == name:
                return module_value_identity(ctx.import_module(name, 0, stub=False)) or key
    return key


def module_value_identity(mod):
    if isinstance(mod, AstModule):
        return ("module", mod.ctx.path)
    if isinstance(mod, NamespaceModule):
        return ("module", mod.directory)
    if isinstance(mod, RealValue) and inspect.ismodule(mod.obj):
        return ("module", mod.obj.__name__)
    return None


def class_member_identity(cls, attr):
    seen = set()
    stack = [cls]
    while stack:
        c = stack.pop(0)
        if id(c.node) in seen:
            continue
        seen.add(id(c.node))
        if attr in c.own_bindings():
            return ("member", c.ctx.path, c.node.lineno, c.node.col_offset, attr)
        for m in c.node.body:
            if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and \
                    attr in self_assignments(m, c):
                return ("member", c.ctx.path, c.node.lineno, c.node.col_offset, attr)
        stack.extend(b for b in c.bases() if isinstance(b, AstClass))
    return None


def value_identity_attr(base, attr, seen=None):
    if isinstance(base, AstModule):
        if attr in base.all_globals():
            return module_identity(base.ctx.path, attr, seen)
        return module_value_identity(base.ctx.resolve_submodule(attr))
    if isinstance(base, NamespaceModule):
        return module_value_identity(base.getattr(attr))
    if isinstance(base, AstInstance):
        return class_member_identity(base.cls, attr)
    if isinstance(base, AstClass):
        return class_member_identity(base, attr)
    if isinstance(base, BoundMethod):
        return None
    if isinstance(base, RealValue):
        return ("real", id(base.obj), attr)
    return None


class FileRefs:
    def __init__(self, ctx):
        self.ctx = ctx
        self.occs = analyze_scopes(ctx)

    def identity(self, occ):
        ctx = self.ctx
        if occ.attr_of is not None:
            try:
                lookup, _, _ = build_lookup(ctx, ctx.tree, ctx.lines, occ.line, occ.col,
                                            (occ.line, occ.col), nav=True)
                base = ctx.infer(occ.attr_of, lookup)
            except RecursionError:
                base = None
            ids = set()
            for m in members_of(base):
                i = value_identity_attr(m, occ.name)
                if i is not None:
                    ids.add(i)
            return ids
        sc = resolve_scope(occ.scope, occ.name)
        if sc.kind == "module":
            return {module_identity(ctx.path, occ.name)}
        if sc.kind == "class":
            n = sc.node
            return {("member", ctx.path, n.lineno, n.col_offset, occ.name)}
        n = sc.node
        return {("local", ctx.path, n.lineno, n.col_offset, occ.name)}


def project_files():
    root = project_root()
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames
                             if not d.startswith(".") and d != "__pycache__")
        for fn in sorted(filenames):
            if fn.endswith(".py"):
                out.append(os.path.join(dirpath, fn))
    return out


def references(path, line, col, scope="file"):
    ctx, target, matches = collect_references(path, line, col, scope)
    if target is None:
        return []
    out = []
    seen = set()
    for f, o in matches:
        key = (module_path_of(f.ctx.path), o.line, o.col)
        if key in seen:
            continue
        seen.add(key)
        out.append({"module_path": key[0], "line": o.line, "column": o.col,
                    "is_definition": o.is_def})
    out.sort(key=lambda r: (r["module_path"], r["line"], r["column"]))
    return out


def collect_references(path, line, col, scope="file"):
    """Return (ctx, target occurrence, [(FileRefs, occurrence)])."""
    ctx, lines, tree, text = load_source(path, line, col)
    w = word_at(text, lines, line, col)
    if w is None:
        raise SithError("cursor is not on a name")
    start, _, word = w
    if keyword.iskeyword(word):
        raise SithError("cursor is on a keyword")
    fr = FileRefs(ctx)
    target = None
    for o in fr.occs:
        if o.name == word and o.line == line and o.col == start:
            target = o
            break
    if target is None:
        return ctx, None, []
    ids = fr.identity(target)
    if not ids:
        return ctx, target, [(fr, target)]
    files = [fr]
    if scope == "project":
        for f in project_files():
            fpath = os.path.abspath(f)
            if fpath == ctx.path:
                continue
            try:
                with open(fpath, "rb") as fh:
                    if word.encode() not in fh.read():
                        continue
            except OSError:
                continue
            other = ModuleContext.from_file(fpath)
            if other is not None:
                files.append(FileRefs(other))
    out = []
    for f in files:
        for o in f.occs:
            if o.name != word:
                continue
            if o is not target and not (f.identity(o) & ids):
                continue
            out.append((f, o))
    return ctx, target, out


# --------------------------------------------------------------------------
# Names / search

def import_entries(ctx, s):
    out = []
    for alias in s.names:
        if alias.name == "*":
            continue
        aline = getattr(alias, "lineno", s.lineno)
        acol = getattr(alias, "col_offset", None)
        if acol is None:
            acol = find_name_col(ctx, aline, s.col_offset, alias.name.split(".")[0])
        if isinstance(s, ast.Import):
            if alias.asname:
                nm, col = alias.asname, asname_col(ctx, aline, acol, alias.asname)
                getter = (lambda f=alias.name: ctx.import_module(f, 0))
            else:
                nm, col = alias.name.split(".")[0], acol
                getter = (lambda f=nm: ctx.import_module(f, 0))
        else:
            nm = alias.asname or alias.name
            col = asname_col(ctx, aline, acol, nm) if alias.asname else acol
            getter = (lambda m=s.module or "", lv=s.level or 0, a=alias.name:
                      ctx.import_from(m, lv, a))
        site = Site(ctx, nm, aline, col, "import", s)
        out.append(site_definition(site, Binding(nm, ctx, getter=getter, site=site)))
    return out


def scope_definitions(ctx, stmts, into_class, into_func, imports=True, params=False):
    out = []

    def stmt_def(t, stmt):
        for sub in flatten_targets(t):
            if isinstance(sub, ast.Name):
                site = Site(ctx, sub.id, sub.lineno, sub.col_offset, "statement", stmt, sub)
                out.append(site_definition(site, None))

    def visit(stmts):
        for s in stmts:
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.append(func_def(ctx, s))
                if into_func:
                    if params:
                        a = s.args
                        ps = a.posonlyargs + a.args + a.kwonlyargs + \
                            [p for p in (a.vararg, a.kwarg) if p is not None]
                        for p in ps:
                            out.append(make_def(p.arg, "param", ctx.full_name(p, p.arg),
                                                module_path_of(ctx.path), p.lineno,
                                                p.col_offset, "param %s" % p.arg, ""))
                    visit(s.body)
            elif isinstance(s, ast.ClassDef):
                out.append(class_def(ctx, s))
                if into_class:
                    visit(s.body)
            elif isinstance(s, ast.Assign):
                for t in s.targets:
                    stmt_def(t, s)
            elif isinstance(s, (ast.AnnAssign, ast.AugAssign)):
                stmt_def(s.target, s)
            elif isinstance(s, (ast.Import, ast.ImportFrom)):
                if imports:
                    out.extend(import_entries(ctx, s))
            else:
                if isinstance(s, (ast.For, ast.AsyncFor)):
                    stmt_def(s.target, s)
                if isinstance(s, (ast.With, ast.AsyncWith)):
                    for item in s.items:
                        if item.optional_vars is not None:
                            stmt_def(item.optional_vars, s)
                for field in ("body", "orelse", "finalbody"):
                    sub = getattr(s, field, None)
                    if isinstance(sub, list) and sub and isinstance(sub[0], ast.stmt):
                        visit(sub)
                for h in getattr(s, "handlers", []) or []:
                    visit(h.body)
                for c in getattr(s, "cases", []) or []:
                    visit(c.body)

    visit(stmts)
    return out


def names(path, all_scopes=False):
    ctx, _, tree, _ = load_source(path, 1, 0)
    defs = scope_definitions(ctx, tree.body, all_scopes, all_scopes, True, all_scopes)
    out = []
    seen = set()
    for d in defs:
        key = (d["line"], d["column"], d["name"])
        if key in seen:
            continue
        seen.add(key)
        d["is_definition"] = True
        out.append(d)
    out.sort(key=lambda d: (d["line"], d["column"]))
    return out


def search(query):
    q = query.lower()
    out = []
    for f in project_files():
        ctx = ModuleContext.from_file(f)
        if ctx is None:
            continue
        for d in scope_definitions(ctx, ctx.tree.body, True, False, imports=False):
            n = d["name"].lower()
            if q not in n:
                continue
            rank = 0 if n == q else (1 if n.startswith(q) else 2)
            d.pop("docstring", None)
            out.append((rank, d["module_path"], d["line"], d["column"], d))
    out.sort(key=lambda t: t[:4])
    return [t[4] for t in out]


# --------------------------------------------------------------------------
# Refactoring

class SourceFile:
    """A file's text plus a set of pending (non-overlapping) text edits."""

    def __init__(self, path):
        self.path = os.path.abspath(path)
        if not os.path.isfile(self.path):
            raise SithError("file not found: %s" % path)
        try:
            with open(self.path, "rb") as fh:
                raw = fh.read()
        except OSError as exc:
            raise SithError("cannot read file: %s" % exc)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SithError("file is not valid UTF-8: %s" % exc)
        self.bom = text.startswith("﻿")
        if self.bom:
            text = text[1:]
        self.text = text
        self.lines = text.split("\n")
        self.starts = []
        pos = 0
        for l in self.lines:
            self.starts.append(pos)
            pos += len(l) + 1
        self.edits = []
        self._tree = None

    def tree(self):
        if self._tree is None:
            try:
                self._tree = ast.parse(self.text)
            except (SyntaxError, ValueError):
                raise SithError("cannot refactor %s: file has syntax errors"
                                % module_path_of(self.path))
        return self._tree

    def char_col(self, line, bcol):
        l = self.lines[line - 1]
        return len(l.encode("utf-8")[:bcol].decode("utf-8", "ignore"))

    def off(self, line, bcol):
        return self.starts[line - 1] + self.char_col(line, bcol)

    def offc(self, line, ccol):
        return self.starts[line - 1] + ccol

    def node_range(self, node):
        return (self.off(node.lineno, node.col_offset),
                self.off(node.end_lineno, node.end_col_offset))

    def line_end(self, line):
        """Offset just past the newline that terminates `line`."""
        if line < len(self.lines):
            return self.starts[line]
        return len(self.text)

    def name_offset(self, line, col, name):
        if line < 1 or line > len(self.lines):
            return None
        l = self.lines[line - 1]
        for c in (col, self.char_col(line, col)):
            if l[c:c + len(name)] == name:
                return self.starts[line - 1] + c
        m = re.compile(r"\b%s\b" % re.escape(name)).search(l, min(col, len(l)))
        return self.starts[line - 1] + m.start() if m else None

    def add(self, start, end, repl):
        if (start, end, repl) not in self.edits:
            self.edits.append((start, end, repl))

    def original(self):
        return ("﻿" if self.bom else "") + self.text

    def result(self):
        edits = sorted(self.edits, key=lambda t: (t[0], t[1]))
        out = []
        pos = 0
        for s, e, r in edits:
            if s < pos:
                raise SithError("conflicting edits in %s" % module_path_of(self.path))
            out.append(self.text[pos:s])
            out.append(r)
            pos = e
        out.append(self.text[pos:])
        return ("﻿" if self.bom else "") + "".join(out)


def rel_path(p):
    return os.path.relpath(p, project_root()).replace(os.sep, "/")


class Changes:
    def __init__(self):
        self.files = {}
        self.renames = {}

    def get(self, path):
        path = os.path.abspath(path)
        if path not in self.files:
            self.files[path] = SourceFile(path)
        return self.files[path]

    def changed(self):
        out = []
        for p in sorted(self.files, key=rel_path):
            sf = self.files[p]
            old, new = sf.original(), sf.result()
            if old != new:
                out.append((rel_path(p), old, new))
        return out

    def renamed(self, rel):
        for old, new in self.renames.items():
            if rel == old:
                return new
            if rel.startswith(old + "/"):
                return new + rel[len(old):]
        return rel

    def as_json(self):
        return {"changed_files": {r: new for r, _, new in self.changed()},
                "renames": dict(self.renames)}

    def as_diff(self):
        out = []
        for old, new in sorted(self.renames.items()):
            out.append("rename from %s\nrename to %s\n" % (old, new))
        for rel, old, new in self.changed():
            for l in difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                          "a/" + rel, "b/" + self.renamed(rel)):
                if not l.endswith("\n"):
                    l += "\n\\ No newline at end of file\n"
                out.append(l)
        return "".join(out)


def valid_identifier(name):
    return isinstance(name, str) and name.isidentifier() and not keyword.iskeyword(name)


def leading_ws(s):
    return s[:len(s) - len(s.lstrip(" \t"))]


def stmt_first_line(stmt):
    return min([stmt.lineno] + [d.lineno for d in getattr(stmt, "decorator_list", [])])


def stmt_bodies(node):
    out = []
    for field in ("body", "orelse", "finalbody"):
        v = getattr(node, field, None)
        if isinstance(v, list) and v and isinstance(v[0], ast.stmt):
            out.append(v)
    for h in getattr(node, "handlers", []) or []:
        out.append(h.body)
    for c in getattr(node, "cases", []) or []:
        out.append(c.body)
    return out


def parent_map(tree):
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    return parents


# -- rename

def import_module_parts(sf, node):
    """Yield (line, col, dotted_prefix, level, component, is_alias) for each
    module-name component of an import statement."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            line = getattr(alias, "lineno", node.lineno)
            col = getattr(alias, "col_offset", None)
            if col is None:
                continue
            col = sf.char_col(line, col)
            parts = alias.name.split(".")
            for i, p in enumerate(parts):
                yield line, col, ".".join(parts[:i + 1]), 0, p, False
                col += len(p) + 1
        return
    level = node.level or 0
    modparts = node.module.split(".") if node.module else []
    if node.module:
        text = sf.lines[node.lineno - 1]
        m = re.compile(r"from\s+\.*\s*(%s)" % re.escape(node.module).replace(r"\.", r"\s*\.\s*")) \
            .search(text, sf.char_col(node.lineno, node.col_offset))
        if m:
            col = m.start(1)
            for i, p in enumerate(modparts):
                col = text.index(p, col)
                yield node.lineno, col, ".".join(modparts[:i + 1]), level, p, False
                col += len(p)
    for alias in node.names:
        if alias.name == "*" or getattr(alias, "col_offset", None) is None:
            continue
        line = alias.lineno
        yield (line, sf.char_col(line, alias.col_offset), ".".join(modparts + [alias.name]),
               level, alias.name, True)


def module_at_import(ctx, sf, line, start, word):
    for node in ast.walk(sf.tree()):
        if isinstance(node, (ast.Import, ast.ImportFrom)) and \
                node.lineno <= line <= node.end_lineno:
            for pline, pcol, prefix, level, comp, _ in import_module_parts(sf, node):
                if pline == line and pcol == start and comp == word:
                    return module_value_identity(ctx.import_module(prefix, level, stub=False))
    return None


def rename_module(ch, ident, old, new):
    p = ident[1]
    root = project_root()
    if not isinstance(p, str) or not os.path.isabs(p) or not within(p, root):
        raise SithError("cannot rename module %r: it is not part of the project" % old)
    if os.path.basename(p) == "__init__.py":
        src = os.path.dirname(p)
        dst = os.path.join(os.path.dirname(src), new)
    elif os.path.isdir(p):
        src, dst = p, os.path.join(os.path.dirname(p), new)
    else:
        src, dst = p, os.path.join(os.path.dirname(p), new + ".py")
    if os.path.basename(src) in (old, old + ".py") and old != new:
        if os.path.exists(dst):
            raise SithError("cannot rename module %r: %s already exists" % (old, rel_path(dst)))
        ch.renames[rel_path(src)] = rel_path(dst)
    for f in project_files():
        try:
            with open(f, "rb") as fh:
                if old.encode() not in fh.read():
                    continue
        except OSError:
            continue
        fctx = ModuleContext.from_file(f)
        if fctx is None:
            continue
        sf = ch.get(f)
        try:
            tree = sf.tree()
        except SithError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            for line, col, prefix, level, comp, _ in import_module_parts(sf, node):
                if comp != old:
                    continue
                if module_value_identity(fctx.import_module(prefix, level, stub=False)) == ident:
                    s = sf.offc(line, col)
                    sf.add(s, s + len(old), new)
        fr = FileRefs(fctx)
        for o in fr.occs:
            if o.name == old and ident in fr.identity(o):
                s = sf.name_offset(o.line, o.col, old)
                if s is not None:
                    sf.add(s, s + len(old), new)


def check_collisions(matches, new):
    for f, o in matches:
        if o.attr_of is not None:
            continue
        sc = resolve_scope(o.scope, new)
        if new in sc.locals:
            raise SithError("cannot rename: name %r already exists in scope (%s:%d)"
                            % (new, module_path_of(f.ctx.path), o.line))


def rename(path, line, col, new):
    if not valid_identifier(new):
        raise SithError("invalid identifier: %r" % new)
    ctx, lines, tree, text = load_source(path, line, col)
    w = word_at(text, lines, line, col)
    if w is None:
        raise SithError("cursor is not on a name")
    start, _, word = w
    if keyword.iskeyword(word):
        raise SithError("cursor is on a keyword")
    ch = Changes()
    sf = ch.get(path)
    ident = module_at_import(ctx, sf, line, start, word)
    if ident is not None:
        if new != word:
            rename_module(ch, ident, word, new)
        return ch
    ctx, target, matches = collect_references(path, line, col, "project")
    if target is None:
        raise SithError("cursor is not on a renamable name")
    ids = set()
    for f, o in matches:
        if o is target:
            ids = f.identity(o)
            break
    mods = [i for i in ids if i and i[0] == "module"]
    if mods and len(ids) == 1:
        p = mods[0][1]
        base = os.path.basename(os.path.dirname(p) if p.endswith("__init__.py") else p)
        if base in (word, word + ".py"):
            if new != word:
                rename_module(ch, mods[0], word, new)
            return ch
    if new == word:
        return ch
    check_collisions(matches, new)
    files = set()
    for f, o in matches:
        fsf = ch.get(f.ctx.path)
        files.add(f.ctx.path)
        s = fsf.name_offset(o.line, o.col, word)
        if s is not None:
            fsf.add(s, s + len(word), new)
    # `from mod import word as alias` keeps the alias but renames the source name
    if ids:
        for fpath in project_files():
            fpath = os.path.abspath(fpath)
            try:
                with open(fpath, "rb") as fh:
                    if word.encode() not in fh.read():
                        continue
            except OSError:
                continue
            fctx = ModuleContext.from_file(fpath)
            if fctx is None:
                continue
            for node in ast.walk(fctx.tree):
                if not isinstance(node, ast.ImportFrom):
                    continue
                for alias in node.names:
                    if alias.name != word or not alias.asname or \
                            getattr(alias, "col_offset", None) is None:
                        continue
                    mod = fctx.import_module(node.module or "", node.level or 0, stub=False)
                    if value_identity_attr(mod, word) in ids:
                        fsf = ch.get(fpath)
                        s = fsf.name_offset(alias.lineno, alias.col_offset, word)
                        if s is not None:
                            fsf.add(s, s + len(word), new)
    return ch


# -- inline

def find_parent_body(tree, stmt):
    for node in ast.walk(tree):
        for body in stmt_bodies(node):
            if any(s is stmt for s in body):
                return body
    return [stmt]


def delete_stmt(sf, stmt, body):
    s, e = sf.node_range(stmt)
    first = sf.lines[stmt.lineno - 1]
    last = sf.lines[stmt.end_lineno - 1]
    before = first[:sf.char_col(stmt.lineno, stmt.col_offset)]
    after = last[sf.char_col(stmt.end_lineno, stmt.end_col_offset):]
    if not before.strip() and (not after.strip() or after.strip().startswith("#")):
        repl = before + "pass\n" if len(body) == 1 else ""
        sf.add(sf.starts[stmt.lineno - 1], sf.line_end(stmt.end_lineno), repl)
        return
    m = re.match(r"\s*;[ \t]*", after)
    if m:
        sf.add(s, e + m.end(), "")
        return
    m = re.search(r";\s*$", before)
    if m:
        sf.add(s - (len(before) - m.start()), e, "")
        return
    sf.add(s, e, "pass")


class _Replace(ast.NodeTransformer):
    def __init__(self, line, col, name, repl):
        self.key = (line, col, name)
        self.repl = repl

    def visit_Name(self, node):
        if (node.lineno, node.col_offset, node.id) == self.key:
            return copy.deepcopy(self.repl)
        return node


def needs_parens(sf, name_node, value_src, value_node):
    s, e = sf.node_range(name_node)
    cand = sf.text[:s] + value_src + sf.text[e:]
    try:
        got = ast.parse(cand)
    except (SyntaxError, ValueError):
        return True
    expected = _Replace(name_node.lineno, name_node.col_offset, name_node.id,
                        value_node).visit(ast.parse(sf.text))
    return ast.dump(got) != ast.dump(expected)


def inline(path, line, col):
    ctx, target, matches = collect_references(path, line, col, "file")
    if target is None:
        raise SithError("cursor is not on a variable")
    defs = [o for _, o in matches if o.is_def]
    refs = [o for _, o in matches if not o.is_def]
    for d in defs:
        if isinstance(d.node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            raise SithError("cannot inline a function/class definition")
    if not defs:
        raise SithError("cannot find the definition of %r" % target.name)
    if len(defs) > 1:
        raise SithError("cannot inline %r: it is assigned more than once" % target.name)
    d = defs[0]
    ch = Changes()
    sf = ch.get(path)
    tree = sf.tree()
    assign = None
    if isinstance(d.node, ast.Name):
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and \
                    isinstance(node.targets[0], ast.Name) and \
                    node.targets[0].id == d.name and node.targets[0].lineno == d.line and \
                    node.targets[0].col_offset == d.col:
                assign = node
                break
    if assign is None:
        raise SithError("cannot inline %r: not a simple assignment (x = <expr>)" % d.name)
    if not refs:
        raise SithError("name has no references to inline")
    vs, ve = sf.node_range(assign.value)
    value_src = sf.text[vs:ve]
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names[(node.lineno, node.col_offset, node.id)] = node
    a_s, a_e = sf.node_range(assign)
    for o in refs:
        node = names.get((o.line, o.col, o.name))
        if node is None or not isinstance(node.ctx, ast.Load):
            raise SithError("cannot inline %r: unsupported reference at line %d"
                            % (o.name, o.line))
        s, e = sf.node_range(node)
        if a_s <= s < a_e:
            raise SithError("cannot inline %r: self-referencing definition" % o.name)
        repl = value_src
        if needs_parens(sf, node, value_src, assign.value):
            repl = "(" + value_src + ")"
        sf.add(s, e, repl)
    delete_stmt(sf, assign, find_parent_body(tree, assign))
    return ch


# -- extract variable

def extract_variable(path, l1, c1, l2, c2, name):
    if not valid_identifier(name):
        raise SithError("invalid identifier: %r" % name)
    ch = Changes()
    sf = ch.get(path)
    tree = sf.tree()
    S, E = selection_offsets(sf, l1, c1, l2, c2)
    while S < E and sf.text[S].isspace():
        S += 1
    while E > S and sf.text[E - 1].isspace():
        E -= 1
    parents = parent_map(tree)
    by_range = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.expr) and not isinstance(node, (ast.Slice, ast.Starred)):
            by_range.setdefault(sf.node_range(node), node)
    node = None
    while S < E:
        cand = by_range.get((S, E))
        if cand is not None:
            node = cand
            break
        if sf.text[S] == "(" and sf.text[E - 1] == ")":
            S, E = S + 1, E - 1
            while S < E and sf.text[S].isspace():
                S += 1
            while E > S and sf.text[E - 1].isspace():
                E -= 1
            continue
        break
    if node is None or not isinstance(getattr(node, "ctx", ast.Load()), ast.Load) or \
            isinstance(parents.get(node), (ast.JoinedStr, ast.FormattedValue)):
        raise SithError("selection is not a complete expression")
    stmt = node
    while stmt is not None and not isinstance(stmt, ast.stmt):
        stmt = parents.get(stmt)
    if stmt is None:
        raise SithError("selection is not a complete expression")
    first = stmt_first_line(stmt)
    if re.match(r"\s*elif\b", sf.lines[first - 1]):
        raise SithError("cannot extract a variable from an elif condition")
    indent = leading_ws(sf.lines[first - 1])
    expr_text = sf.text[S:E]
    assign = "%s = %s" % (name, expr_text)
    try:
        ast.parse(assign)
    except SyntaxError:
        assign = "%s = (%s)" % (name, expr_text)
    ins = sf.starts[first - 1]
    sf.add(ins, ins, indent + assign + "\n")
    sf.add(S, E, name)
    return ch


def selection_offsets(sf, l1, c1, l2, c2):
    n = len(sf.lines)
    if not (1 <= l1 <= n and 1 <= l2 <= n):
        raise SithError("selection line out of range")
    if not (0 <= c1 <= len(sf.lines[l1 - 1]) and 0 <= c2 <= len(sf.lines[l2 - 1])):
        raise SithError("selection column out of range")
    S, E = sf.offc(l1, c1), sf.offc(l2, c2)
    if E <= S:
        raise SithError("empty selection")
    return S, E


# -- extract function

def _gap_ok(text):
    text = re.sub(r"#[^\n]*", "", text)
    return not text.replace(";", "").strip()


def find_statements(sf, stmts, S, E, chain):
    def start_of(s):
        decos = getattr(s, "decorator_list", None)
        if decos:
            return min(sf.off(d.lineno, d.col_offset) - 1 for d in decos)
        return sf.node_range(s)[0]

    ranges = [(start_of(s), sf.node_range(s)[1]) for s in stmts]
    sel = [i for i, (rs, re_) in enumerate(ranges) if rs < E and re_ > S]
    if not sel:
        return None
    if all(S <= ranges[i][0] and ranges[i][1] <= E for i in sel):
        gaps = [sf.text[S:ranges[sel[0]][0]], sf.text[ranges[sel[-1]][1]:E]]
        for a, b in zip(sel, sel[1:]):
            gaps.append(sf.text[ranges[a][1]:ranges[b][0]])
        if not all(_gap_ok(g) for g in gaps):
            return None
        chosen = [stmts[i] for i in sel]
        lo, hi = stmt_first_line(chosen[0]), chosen[-1].end_lineno
        for i, s in enumerate(stmts):
            if i not in sel and s.end_lineno >= lo and stmt_first_line(s) <= hi:
                return None
        return chosen, chain
    if len(sel) == 1:
        s = stmts[sel[0]]
        for body in stmt_bodies(s):
            r = find_statements(sf, body, S, E, chain + [s])
            if r:
                return r
    return None


def ordered_events(nodes):
    """Name events (kind, name, (line, col)) in approximate evaluation order.
    kind is "load", "store" (variable binding) or "defstore" (def/class/import)."""
    events = []

    def stored_names(node_list):
        out = set()
        for n in node_list:
            for sub in ast.walk(n):
                if isinstance(sub, ast.Name) and not isinstance(sub.ctx, ast.Load):
                    out.add(sub.id)
                elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    out.add(sub.name)
                elif isinstance(sub, ast.arg):
                    out.add(sub.arg)
        return out

    def arg_names(args):
        ps = args.posonlyargs + args.args + args.kwonlyargs + \
            [p for p in (args.vararg, args.kwarg) if p is not None]
        return {p.arg for p in ps}

    def v(node, bound):
        if node is None:
            return
        if isinstance(node, list):
            for n in node:
                v(n, bound)
            return
        if isinstance(node, ast.Name):
            if node.id not in bound:
                kind = "load" if isinstance(node.ctx, ast.Load) else "store"
                events.append((kind, node.id, (node.lineno, node.col_offset)))
        elif isinstance(node, ast.Assign):
            v(node.value, bound)
            v(node.targets, bound)
        elif isinstance(node, ast.AugAssign):
            if isinstance(node.target, ast.Name):
                if node.target.id not in bound:
                    events.append(("load", node.target.id,
                                   (node.target.lineno, node.target.col_offset)))
                v(node.value, bound)
                v(node.target, bound)
            else:
                v(node.target, bound)
                v(node.value, bound)
        elif isinstance(node, ast.AnnAssign):
            v(node.value, bound)
            v(node.annotation, bound)
            v(node.target, bound)
        elif isinstance(node, ast.NamedExpr):
            v(node.value, bound)
            v(node.target, bound)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            v(node.iter, bound)
            v(node.target, bound)
            v(node.body, bound)
            v(node.orelse, bound)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            v(node.decorator_list, bound)
            v(node.args.defaults, bound)
            v([d for d in node.args.kw_defaults if d is not None], bound)
            if node.name not in bound:
                events.append(("defstore", node.name, (node.lineno, node.col_offset)))
            v(node.body, bound | arg_names(node.args) | stored_names(node.body))
        elif isinstance(node, ast.Lambda):
            v(node.args.defaults, bound)
            v(node.body, bound | arg_names(node.args))
        elif isinstance(node, ast.ClassDef):
            v(node.decorator_list, bound)
            v(node.bases, bound)
            v([k.value for k in node.keywords], bound)
            v(node.body, bound | stored_names(node.body))
            if node.name not in bound:
                events.append(("defstore", node.name, (node.lineno, node.col_offset)))
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            inner = bound | stored_names([g.target for g in node.generators])
            for g in node.generators:
                v(g.iter, inner)
                v(g.ifs, inner)
            for field in ("elt", "key", "value"):
                v(getattr(node, field, None), inner)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name == "*":
                    continue
                nm = alias.asname or alias.name.split(".")[0]
                if nm not in bound:
                    events.append(("defstore", nm, (node.lineno, node.col_offset)))
        elif isinstance(node, ast.ExceptHandler):
            v(node.type, bound)
            if node.name and node.name not in bound:
                events.append(("store", node.name, (node.lineno, node.col_offset)))
            v(node.body, bound)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                v(item.context_expr, bound)
                v(item.optional_vars, bound)
            v(node.body, bound)
        else:
            for child in ast.iter_child_nodes(node):
                v(child, bound)

    v(list(nodes), frozenset())
    return events


def check_extractable(stmts):
    def walk(node, loop):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            return
        if isinstance(node, (ast.Return, ast.Yield, ast.YieldFrom)):
            raise SithError("cannot extract code containing return/yield")
        if isinstance(node, (ast.Break, ast.Continue)) and not loop:
            raise SithError("cannot extract break/continue outside of a selected loop")
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            raise SithError("cannot extract code containing global/nonlocal")
        for child in ast.iter_child_nodes(node):
            inner = loop or isinstance(node, (ast.For, ast.AsyncFor, ast.While))
            if isinstance(node, (ast.For, ast.AsyncFor, ast.While)) and child in node.orelse:
                inner = loop
            walk(child, inner)

    for s in stmts:
        walk(s, False)


def extract_function(path, l1, c1, l2, c2, name):
    if not valid_identifier(name):
        raise SithError("invalid identifier: %r" % name)
    ch = Changes()
    sf = ch.get(path)
    tree = sf.tree()
    S, E = selection_offsets(sf, l1, c1, l2, c2)
    found = find_statements(sf, tree.body, S, E, [])
    if not found:
        raise SithError("selection must span one or more complete statements")
    sel, chain = found
    check_extractable(sel)
    scope = None
    scope_idx = -1
    for i, n in enumerate(chain):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            scope, scope_idx = n, i
    is_func = isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef))
    first, last = sel[0], sel[-1]
    sel_lo = (first.lineno, first.col_offset)
    if getattr(first, "decorator_list", None):
        sel_lo = (stmt_first_line(first), 0)
    sel_hi = (last.end_lineno, last.end_col_offset)

    def inside(pos):
        return sel_lo <= pos <= sel_hi

    scope_body = scope.body if scope is not None else tree.body
    scope_events = ordered_events(scope_body)
    outer = set()
    if is_func:
        a = scope.args
        outer |= {p.arg for p in a.posonlyargs + a.args + a.kwonlyargs +
                  [p for p in (a.vararg, a.kwarg) if p is not None]}
    for kind, nm, pos in scope_events:
        if kind == "load" or inside(pos):
            continue
        if kind == "store" or is_func:
            outer.add(nm)
    params = []
    seen = set()
    stores = []
    sel_events = ordered_events(sel)
    for kind, nm, pos in sel_events:
        if kind != "load" and nm not in stores:
            stores.append(nm)
        if nm in seen:
            continue
        seen.add(nm)
        if kind == "load" and nm in outer:
            params.append(nm)
    if scope is None:
        later = {nm for kind, nm, pos in ordered_events(tree.body)
                 if kind == "load" and pos > sel_hi}
    else:
        later = {nm for kind, nm, pos in scope_events if kind == "load" and pos > sel_hi}
    returns = [nm for nm in stores if nm in later]

    first_line, last_line = stmt_first_line(first), last.end_lineno
    sel_indent = leading_ws(sf.lines[first_line - 1])
    if is_func:
        def_line = stmt_first_line(scope)
        def_indent = leading_ws(sf.lines[def_line - 1])
    else:
        def_line, def_indent = first_line, sel_indent
    body = []
    for l in sf.lines[first_line - 1:last_line]:
        if not l.strip():
            body.append("")
        elif l.startswith(sel_indent):
            body.append(def_indent + "    " + l[len(sel_indent):])
        else:
            body.append(def_indent + "    " + l.lstrip(" \t"))
    call = "%s(%s)" % (name, ", ".join(params))
    deco = []
    if is_func and scope_idx > 0 and isinstance(chain[scope_idx - 1], ast.ClassDef):
        cls = chain[scope_idx - 1]
        is_static = any(isinstance(d, ast.Name) and d.id == "staticmethod"
                        for d in scope.decorator_list)
        pos_args = scope.args.posonlyargs + scope.args.args
        prefix = pos_args[0].arg if pos_args and not is_static else cls.name
        call = prefix + "." + call
        deco = [def_indent + "@staticmethod"]
    out = deco + [def_indent + "def %s(%s):" % (name, ", ".join(params))] + body
    if returns:
        out.append(def_indent + "    return " + ", ".join(returns))
    def_text = "\n".join(out) + "\n\n"
    call_line = sel_indent + (", ".join(returns) + " = " if returns else "") + call + "\n"
    ins = sf.starts[def_line - 1]
    sf.add(ins, ins, def_text)
    sf.add(sf.starts[first_line - 1], sf.line_end(last_line), call_line)
    return ch


# -- errors

def syntax_errors(path):
    if not os.path.isfile(path):
        raise SithError("file not found: %s" % path)
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise SithError("cannot read file: %s" % exc)
    try:
        ast.parse(raw, filename=path)
    except SyntaxError as exc:
        line = exc.lineno or 1
        col = max(0, (exc.offset or 1) - 1)
        eline = exc.end_lineno or line
        ecol = (exc.end_offset - 1) if exc.end_offset else col
        if (eline, ecol) < (line, col):
            eline, ecol = line, col
        return [{"line": line, "column": col, "until_line": eline,
                 "until_column": max(ecol, 0), "message": exc.msg or str(exc)}]
    except ValueError as exc:
        return [{"line": 1, "column": 0, "until_line": 1, "until_column": 0,
                 "message": str(exc)}]
    return []


# --------------------------------------------------------------------------
# Scope context

def scope_context(path, line, col):
    ctx, lines, tree, _ = load_source(path, line, col)
    cur = lines[line - 1]
    cursor_indent = indent_of(cur) if cur.strip() else col
    chain = find_scope_chain(tree, lines, line, cursor_indent)
    out = []
    for node, _ in chain:
        out.append({"name": node.name,
                    "type": "class" if isinstance(node, ast.ClassDef) else "function",
                    "line": node.lineno, "column": node.col_offset})
    return out


# --------------------------------------------------------------------------
# Python environments

_ENV_PROBE = ("import sys, json, platform; print(json.dumps({'version': "
              "platform.python_version(), 'prefix': sys.prefix, 'base_prefix': "
              "getattr(sys, 'base_prefix', sys.prefix), 'real_prefix': "
              "getattr(sys, 'real_prefix', None), 'sys_path': sys.path, "
              "'executable': sys.executable}))")


def probe_python(exe):
    """Run exe to collect environment information; None if not a Python."""
    import subprocess
    if not exe or not os.path.isfile(exe) or not os.access(exe, os.X_OK):
        return None
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    try:
        proc = subprocess.run([exe, "-I", "-c", _ENV_PROBE], capture_output=True,
                              text=True, timeout=20, env=env,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("version"), str):
        return None
    is_venv = bool(data.get("real_prefix")) or data.get("prefix") != data.get("base_prefix")
    if not is_venv:
        d = os.path.dirname(os.path.dirname(os.path.abspath(exe)))
        is_venv = os.path.isfile(os.path.join(d, "pyvenv.cfg"))
    return {"executable": os.path.abspath(exe), "version": data["version"],
            "is_virtualenv": bool(is_venv), "prefix": data.get("prefix") or "",
            "sys_path": [p for p in data.get("sys_path") or [] if isinstance(p, str)]}


def _version_key(v):
    out = []
    for p in v.split(".")[:3]:
        m = re.match(r"\d+", p)
        out.append(int(m.group(0)) if m else 0)
    return tuple(out)


def sort_envs(envs):
    envs = sorted(envs, key=lambda e: e["executable"])
    envs.sort(key=lambda e: _version_key(e["version"]), reverse=True)
    return [{"executable": e["executable"], "version": e["version"],
             "is_virtualenv": e["is_virtualenv"]} for e in envs]


def venv_python(d):
    if os.name == "nt":
        cand = [os.path.join(d, "Scripts", "python.exe")]
    else:
        cand = [os.path.join(d, "bin", "python"), os.path.join(d, "bin", "python3")]
    for c in cand:
        if os.path.isfile(c):
            return c
    return None


def env_list():
    cands = []
    names = ["python", "python3"] + ["python3.%d" % i for i in range(30)] + ["python2"]
    if os.name == "nt":
        names = [n + ".exe" for n in names]
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d:
            continue
        for n in names:
            f = os.path.join(d, n)
            if os.path.isfile(f) and os.access(f, os.X_OK):
                cands.append(os.path.abspath(f))
    if sys.executable:
        cands.append(os.path.abspath(sys.executable))
    by_real = {}
    for c in cands:
        r = os.path.realpath(c)
        if r not in by_real or c < by_real[r]:
            by_real[r] = c
    envs = []
    for c in by_real.values():
        info = probe_python(c)
        if info is not None:
            envs.append(info)
    return sort_envs(envs)


def find_virtualenvs(path=None):
    dirs = []
    if path is not None:
        try:
            for fn in sorted(os.listdir(path)):
                full = os.path.join(path, fn)
                if os.path.isdir(full):
                    dirs.append(full)
        except OSError:
            pass
    home = os.path.expanduser("~")
    wrapper = os.path.join(home, ".virtualenvs")
    if os.path.isdir(wrapper):
        for fn in sorted(os.listdir(wrapper)):
            full = os.path.join(wrapper, fn)
            if os.path.isdir(full):
                dirs.append(full)
    for base in (os.getcwd(), project_root()):
        for n in (".venv", "venv"):
            full = os.path.join(base, n)
            if os.path.isdir(full):
                dirs.append(full)
    seen = set()
    envs = []
    for d in dirs:
        exe = venv_python(os.path.abspath(d))
        if exe is None:
            continue
        exe = os.path.abspath(exe)
        if exe in seen:
            continue
        seen.add(exe)
        info = probe_python(exe)
        if info is not None and info["is_virtualenv"]:
            envs.append(info)
    return sort_envs(envs)


def env_info(exe=None):
    import shutil
    if exe is None:
        exe = shutil.which("python3") or shutil.which("python")
        if exe is None:
            raise SithError("no default python3 found")
    elif os.sep not in exe and not os.path.exists(exe):
        exe = shutil.which(exe) or exe
    if not os.path.exists(exe):
        raise SithError("python executable not found: %s" % exe)
    info = probe_python(exe)
    if info is None:
        raise SithError("not a valid python executable: %s" % exe)
    return info


# --------------------------------------------------------------------------
# Project configuration

CONFIG_DEFAULTS = {"environment_path": "", "sys_path": [], "added_sys_path": [],
                   "smart_sys_path": True}


def config_file(root):
    return os.path.join(root, ".sith", "project.json")


def load_project_config(root):
    try:
        with open(config_file(root), "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def project_init(directory, updates):
    directory = os.path.abspath(directory)
    if not os.path.isdir(directory):
        raise SithError("directory not found: %s" % directory)
    cfg = dict(CONFIG_DEFAULTS)
    cfg.update(load_project_config(directory))
    cfg.update(updates)
    os.makedirs(os.path.join(directory, ".sith"), exist_ok=True)
    with open(config_file(directory), "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
        fh.write("\n")
    return cfg


def parse_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.lower() in ("true", "false"):
        return v.lower() == "true"
    raise ValueError(v)


# --------------------------------------------------------------------------
# CLI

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
         "       python sith.py env list | find-virtualenvs [--path <dir>] | info [<exe>]\n"
         "       python sith.py project init [<dir>] [--environment <exe>]"
         " [--sys-path <p,...>] [--added-sys-path <p,...>]\n"
         "  analysis commands accept --interpreter [--namespaces <file>];"
         " all commands accept --setting key=value")

POSITION_CMDS = ("complete", "infer", "goto", "signatures", "references", "context",
                 "rename", "inline", "extract-variable", "extract-function")
REFACTOR_CMDS = ("rename", "inline", "extract-variable", "extract-function")


def usage():
    sys.stderr.write(USAGE + "\n")
    return 1


VALUE_OPTS = ("--new-name", "--until", "--name", "--namespaces", "--path",
              "--environment", "--sys-path", "--added-sys-path")
ANALYSIS_CMDS = ("complete", "infer", "goto", "signatures")


def main(argv):
    global ROOT, NAMESPACES, PROJECT_CONFIG, SETTINGS, _ns_bindings
    args = []
    flags = set()
    project = None
    scope = None
    opts = {}
    cli_settings = {}
    it = iter(argv)
    for a in it:
        if a in ("--fuzzy", "--follow-imports", "--all-scopes", "--diff", "--interpreter"):
            flags.add(a)
        elif a == "--setting" or a.startswith("--setting="):
            v = next(it, None) if a == "--setting" else a[len("--setting="):]
            if v is None or "=" not in v:
                sys.stderr.write("error: --setting expects key=value\n")
                return 1
            k, val = v.split("=", 1)
            k = k.strip()
            if k not in DEFAULT_SETTINGS:
                sys.stderr.write("error: unknown setting: %s\n" % k)
                return 1
            try:
                cli_settings[k] = parse_bool(val.strip())
            except ValueError:
                sys.stderr.write("error: invalid value for %s: %s\n" % (k, val))
                return 1
        elif a in VALUE_OPTS:
            v = next(it, None)
            if v is None:
                return usage()
            opts[a] = v
        elif a.split("=", 1)[0] in VALUE_OPTS and "=" in a:
            k, v = a.split("=", 1)
            opts[k] = v
        elif a == "--project":
            project = next(it, None)
            if project is None:
                return usage()
        elif a.startswith("--project="):
            project = a[len("--project="):]
        elif a == "--scope":
            scope = next(it, None)
            if scope is None:
                return usage()
        elif a.startswith("--scope="):
            scope = a[len("--scope="):]
        else:
            args.append(a)
    if not args:
        return usage()
    cmd = args[0]
    if cmd in ANALYSIS_CMDS and "--namespaces" in opts:
        if "--interpreter" not in flags:
            sys.stderr.write("error: --namespaces requires --interpreter\n")
            return 1
        try:
            with open(opts["--namespaces"], "r", encoding="utf-8") as fh:
                ns = json.load(fh)
        except (OSError, ValueError) as exc:
            sys.stderr.write("error: cannot read namespaces: %s\n" % exc)
            return 1
        if not isinstance(ns, list) or not all(isinstance(x, dict) for x in ns):
            sys.stderr.write("error: namespaces must be a JSON array of objects\n")
            return 1
        NAMESPACES = ns
        _ns_bindings = None
        del opts["--namespaces"]
    if cmd in ANALYSIS_CMDS:
        flags.discard("--interpreter")
    if cmd in ("env", "project"):
        return admin_command(args, flags, opts, project)
    allowed = {"complete": {"--fuzzy"}, "infer": set(), "goto": {"--follow-imports"},
               "signatures": set(), "references": set(), "search": set(),
               "names": {"--all-scopes"}, "rename": {"--diff"}, "inline": {"--diff"},
               "extract-variable": {"--diff"}, "extract-function": {"--diff"},
               "errors": set(), "context": set()}
    if cmd not in allowed or not flags <= allowed[cmd]:
        return usage()
    allowed_opts = {"rename": {"--new-name"}, "extract-variable": {"--until", "--name"},
                    "extract-function": {"--until", "--name"}}.get(cmd, set())
    if set(opts) != allowed_opts:
        return usage()
    until = None
    if "--until" in opts:
        m = re.fullmatch(r"\s*(\d+)\s*:\s*(\d+)\s*", opts["--until"])
        if not m:
            sys.stderr.write("error: --until must be <line>:<col>\n")
            return 1
        until = (int(m.group(1)), int(m.group(2)))
    if scope is not None and (cmd != "references" or scope not in ("file", "project")):
        return usage()
    expected = 4 if cmd in POSITION_CMDS else 2
    if len(args) != expected:
        return usage()
    line = col = None
    if cmd in POSITION_CMDS:
        try:
            line = int(args[2])
            col = int(args[3])
        except ValueError:
            sys.stderr.write("error: line and column must be integers\n")
            return 1
    path = args[1] if cmd != "search" else None
    if project is not None:
        if not os.path.isdir(project):
            sys.stderr.write("error: project directory not found: %s\n" % project)
            return 1
        ROOT = os.path.realpath(os.path.abspath(project))
    elif path is not None:
        ROOT = os.path.realpath(os.path.dirname(os.path.abspath(path)))
    else:
        ROOT = os.path.realpath(os.getcwd())
    if path is not None:
        path = os.path.join(os.path.realpath(os.path.dirname(os.path.abspath(path))),
                            os.path.basename(path))
    PROJECT_CONFIG = load_project_config(ROOT)
    SETTINGS = dict(DEFAULT_SETTINGS)
    for k in DEFAULT_SETTINGS:
        if k in PROJECT_CONFIG:
            try:
                SETTINGS[k] = parse_bool(PROJECT_CONFIG[k])
            except ValueError:
                pass
    SETTINGS.update(cli_settings)
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 10000))
    try:
        if cmd == "complete":
            out = {"completions": complete(path, line, col, "--fuzzy" in flags)}
        elif cmd in ("infer", "goto"):
            out = {"definitions": finalize(navigate(cmd, path, line, col,
                                                    "--follow-imports" in flags))}
        elif cmd == "signatures":
            out = {"signatures": signatures(path, line, col)}
        elif cmd == "references":
            out = {"references": references(path, line, col, scope or "file")}
        elif cmd == "search":
            out = {"definitions": search(args[1])}
        elif cmd == "errors":
            out = {"errors": syntax_errors(path)}
        elif cmd == "context":
            out = {"context": scope_context(path, line, col)}
        elif cmd in REFACTOR_CMDS:
            if cmd == "rename":
                ch = rename(path, line, col, opts["--new-name"])
            elif cmd == "inline":
                ch = inline(path, line, col)
            elif cmd == "extract-variable":
                ch = extract_variable(path, line, col, until[0], until[1], opts["--name"])
            else:
                ch = extract_function(path, line, col, until[0], until[1], opts["--name"])
            if "--diff" in flags:
                text = ch.as_diff()
                sys.stdout.write(text)
                return 0
            out = ch.as_json()
        else:
            out = {"names": names(path, "--all-scopes" in flags)}
    except SithError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    sys.stdout.write(json.dumps(out, separators=(",", ":")) + "\n")
    return 0


def split_paths(v):
    return [p for p in (x.strip() for x in v.split(",")) if p]


def admin_command(args, flags, opts, project):
    global ROOT
    cmd = args[0]
    sub = args[1] if len(args) > 1 else None
    rest = args[2:]
    if flags:
        return usage()
    try:
        if cmd == "env":
            ROOT = os.path.realpath(os.path.abspath(project or os.getcwd()))
            allowed = {"find-virtualenvs": {"--path"}}.get(sub, set())
            if sub not in ("list", "find-virtualenvs", "info") or not set(opts) <= allowed:
                return usage()
            if sub == "list":
                if rest:
                    return usage()
                out = {"environments": env_list()}
            elif sub == "find-virtualenvs":
                if rest:
                    return usage()
                p = opts.get("--path")
                if p is not None and not os.path.isdir(p):
                    raise SithError("directory not found: %s" % p)
                out = {"environments": find_virtualenvs(p)}
            else:
                if len(rest) > 1:
                    return usage()
                info = env_info(rest[0] if rest else None)
                out = info
        else:
            if sub != "init" or len(rest) > 1 or project is not None:
                return usage()
            if not set(opts) <= {"--environment", "--sys-path", "--added-sys-path"}:
                return usage()
            updates = {}
            if "--environment" in opts:
                updates["environment_path"] = opts["--environment"]
            if "--sys-path" in opts:
                updates["sys_path"] = split_paths(opts["--sys-path"])
            if "--added-sys-path" in opts:
                updates["added_sys_path"] = split_paths(opts["--added-sys-path"])
            d = rest[0] if rest else os.getcwd()
            cfg = project_init(d, updates)
            out = {"path": os.path.abspath(config_file(d)), "config": cfg}
    except SithError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    sys.stdout.write(json.dumps(out, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
