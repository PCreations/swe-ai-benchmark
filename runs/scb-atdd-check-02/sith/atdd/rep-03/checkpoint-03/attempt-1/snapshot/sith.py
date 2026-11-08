#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool.

Usage:
    python sith.py complete <file> <line> <col> [--fuzzy]
    python sith.py infer <file> <line> <col>
    python sith.py goto <file> <line> <col>
"""
import ast
import builtins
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
    if rel.endswith(".py"):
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
            elif defaults[i] is not None:
                getter = (lambda d=defaults[i]: ctx.infer(d, outer))
            make(p, getter)
        if a.vararg:
            make(a.vararg, lambda: RealValue(tuple, is_instance=True))
        for p, d in zip(a.kwonlyargs, a.kw_defaults):
            getter = None
            if p.annotation is not None:
                getter = (lambda p=p: infer_annotation(ctx, p.annotation, outer))
            elif p.arg in kw:
                getter = kw[p.arg]
            elif d is not None:
                getter = (lambda d=d: ctx.infer(d, outer))
            make(p, getter)
        if a.kwarg:
            make(a.kwarg, lambda: RealValue(dict, is_instance=True))
        return out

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

    def import_module(self, name, level):
        parts = [p for p in name.split(".") if p] if name else []
        root = project_root()
        if level > 0:
            base = self.directory
            for _ in range(level - 1):
                base = os.path.dirname(base)
            if not within(base, root):
                return None
            if not parts:
                return module_from_path(base, os.path.basename(base))
            f = self._local_module_path(base, parts)
            return module_from_path(f, parts[-1]) if f else None
        if not parts:
            return None
        f = self._local_module_path(root, parts)
        if f is not None:
            return module_from_path(f, parts[-1])
        mod = import_real(".".join(parts))
        if mod is not None:
            return RealValue(mod)
        return None

    def import_from(self, modname, level, attr):
        mod = self.import_module(modname, level)
        if mod is None:
            return None
        v = mod.getattr(attr)
        if v is not None:
            return v
        if isinstance(mod, RealValue):
            full = (modname + "." + attr) if modname else attr
            return self.import_module(full, level)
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


def module_from_path(path, name):
    if path is None:
        return None
    if os.path.isdir(path):
        init = os.path.join(path, "__init__.py")
        if os.path.isfile(init):
            return local_module(init, name)
        return NamespaceModule(path, name)
    return local_module(path, name)


def project_root():
    return ROOT or os.getcwd()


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
            return builtin_bindings().get(name)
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
    n = name.lower()
    p = prefix.lower()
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
        out.append({"name": name, "complete": name[len(prefix):],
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
    for n in package_entries(project_root()):
        out[n] = ModuleEntry(n)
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
                res = follow_attr(ctx.import_module(stmt.module or "", stmt.level or 0),
                                  alias.name, set())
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
        return follow_attr(ctx.import_module(stmt.module or "", stmt.level or 0),
                           alias.name, seen)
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
        return module_definitions(ctx.import_module(full, 0))
    return None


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
# CLI

USAGE = ("usage: python sith.py complete <file> <line> <col> [--fuzzy] [--project <dir>]\n"
         "       python sith.py infer <file> <line> <col> [--project <dir>]\n"
         "       python sith.py goto <file> <line> <col> [--follow-imports] [--project <dir>]")


def main(argv):
    global ROOT
    args = []
    fuzzy = False
    follow = False
    project = None
    it = iter(argv)
    for a in it:
        if a == "--fuzzy":
            fuzzy = True
        elif a == "--follow-imports":
            follow = True
        elif a == "--project":
            project = next(it, None)
            if project is None:
                sys.stderr.write(USAGE + "\n")
                return 1
        elif a.startswith("--project="):
            project = a[len("--project="):]
        else:
            args.append(a)
    if len(args) != 4 or args[0] not in ("complete", "infer", "goto") or \
            (fuzzy and args[0] != "complete") or (follow and args[0] == "complete"):
        sys.stderr.write(USAGE + "\n")
        return 1
    cmd, path, line_s, col_s = args
    try:
        line = int(line_s)
        col = int(col_s)
    except ValueError:
        sys.stderr.write("error: line and column must be integers\n")
        return 1
    if project is not None:
        if not os.path.isdir(project):
            sys.stderr.write("error: project directory not found: %s\n" % project)
            return 1
        ROOT = os.path.realpath(os.path.abspath(project))
    else:
        ROOT = os.path.realpath(os.path.dirname(os.path.abspath(path)))
    path = os.path.join(os.path.realpath(os.path.dirname(os.path.abspath(path))),
                        os.path.basename(path))
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 10000))
    try:
        if cmd == "complete":
            out = {"completions": complete(path, line, col, fuzzy)}
        else:
            out = {"definitions": finalize(navigate(cmd, path, line, col, follow))}
    except SithError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    sys.stdout.write(json.dumps(out, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
