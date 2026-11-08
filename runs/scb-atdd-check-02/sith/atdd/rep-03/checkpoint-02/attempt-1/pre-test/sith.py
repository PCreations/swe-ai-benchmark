#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool.

Usage:
    python sith.py complete <file> <line> <col> [--fuzzy]
"""
import ast
import builtins
import importlib
import inspect
import json
import keyword
import os
import sys

MAX_DEPTH = 30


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
            # find a non-blank line to fix, going backwards if needed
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
                # nothing left to fix here; blank everything from here on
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

    def call(self):
        return None

    def instance(self):
        return None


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

    def call(self):
        if inspect.isclass(self.obj) and not self.is_instance:
            return RealValue(self.obj, is_instance=True)
        return None


def real_to_value(obj):
    if inspect.ismodule(obj) or inspect.isclass(obj) or callable(obj):
        return RealValue(obj)
    return RealValue(type(obj), is_instance=True)


class AstModule(Value):
    def __init__(self, ctx, name):
        self.ctx = ctx
        self.name = name

    def kind(self, name):
        return "module", "module %s" % name

    def all_globals(self):
        return self.ctx.global_bindings()

    def public_names(self):
        """Names exported by star import."""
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
        sub = self.ctx.resolve_submodule(name)
        return sub


class AstClass(Value):
    def __init__(self, ctx, node):
        self.ctx = ctx
        self.node = node

    def kind(self, name):
        return "class", "class %s" % self.node.name

    def class_attributes(self, seen=None):
        if seen is None:
            seen = set()
        if id(self.node) in seen:
            return {}
        seen.add(id(self.node))
        out = {}
        for base in reversed(self.node.bases):
            bv = self.ctx.infer(base, self.ctx.global_lookup)
            if isinstance(bv, AstClass):
                out.update(bv.class_attributes(seen))
            elif isinstance(bv, RealValue) and inspect.isclass(bv.obj) and not bv.is_instance:
                if bv.obj is not object:
                    out.update(bv.attributes())
        own = collect_bindings(self.node.body, self.ctx, self.class_lookup, None)
        out.update(own)
        return out

    def class_lookup(self, name):
        b = self.own_bindings().get(name)
        if b is not None:
            return b
        return self.ctx.global_lookup(name)

    def own_bindings(self):
        if not hasattr(self, "_own"):
            self._own = {}
            self._own = collect_bindings(self.node.body, self.ctx, self.class_lookup, None)
        return self._own

    def attributes(self):
        return self.class_attributes()

    def instance_attributes(self, seen=None):
        if seen is None:
            seen = set()
        if id(self.node) in seen:
            return {}
        seen.add(id(self.node))
        out = {}
        for base in reversed(self.node.bases):
            bv = self.ctx.infer(base, self.ctx.global_lookup)
            if isinstance(bv, AstClass):
                out.update(bv.instance_attributes(seen))
        out.update(self.class_attributes())
        for stmt in self.node.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == "__init__":
                out.update(self_assignments(stmt, self.ctx))
        return out

    def call(self):
        return AstInstance(self)


class AstInstance(Value):
    def __init__(self, cls):
        self.cls = cls

    def kind(self, name):
        return "instance", "instance of %s" % self.cls.node.name

    def attributes(self):
        return self.cls.instance_attributes()


class AstFunction(Value):
    def __init__(self, ctx, node):
        self.ctx = ctx
        self.node = node

    def kind(self, name):
        return "function", "def %s(...)" % self.node.name


def self_assignments(func, ctx):
    args = func.args.posonlyargs + func.args.args
    if not args:
        return {}
    selfname = args[0].arg
    out = {}
    for node in ast.walk(func):
        targets = []
        value = None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets, value = [node.target], node.value
        for t in targets:
            for sub in flatten_targets(t):
                if (isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name)
                        and sub.value.id == selfname and sub.attr not in out):
                    v = value if not isinstance(t, (ast.Tuple, ast.List)) else None
                    out[sub.attr] = Binding(sub.attr, ctx, expr=v, lookup=ctx.global_lookup)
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

class Binding:
    """A name bound to something; value inferred lazily."""

    def __init__(self, name, ctx, expr=None, lookup=None, value=None,
                 fixed_kind=None, getter=None):
        self.name = name
        self.ctx = ctx
        self.expr = expr
        self.lookup = lookup
        self._value = value
        self._resolved = value is not None
        self.fixed_kind = fixed_kind
        self.getter = getter
        self._busy = False

    def value(self):
        if self._resolved:
            return self._value
        if self._busy:
            return None
        self._busy = True
        try:
            if self.getter is not None:
                self._value = self.getter()
            elif self.expr is not None and self.ctx is not None:
                self._value = self.ctx.infer(self.expr, self.lookup)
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


def collect_bindings(body, ctx, lookup, limit):
    """Collect names bound by the statements of a scope body.

    limit is None or (line, col): only bindings before the cursor count.
    """
    out = {}

    def before(node):
        if limit is None:
            return True
        end = (getattr(node, "end_lineno", node.lineno) or node.lineno,
               getattr(node, "end_col_offset", 0) or 0)
        return end <= limit

    def add(name, binding):
        out[name] = binding

    def add_target(t, value):
        if isinstance(t, ast.Name):
            add(t.id, Binding(t.id, ctx, expr=value, lookup=lookup))
        elif isinstance(t, (ast.Tuple, ast.List)):
            elts = None
            if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(t.elts) \
                    and not any(isinstance(e, ast.Starred) for e in t.elts):
                elts = value.elts
            for i, e in enumerate(t.elts):
                add_target(e, elts[i] if elts else None)
        elif isinstance(t, ast.Starred):
            add_target(t.value, None)

    def visit(stmts):
        for s in stmts:
            if limit is not None and s.lineno > limit[0]:
                break
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
                add(s.name, Binding(s.name, ctx, value=AstFunction(ctx, s)))
            elif isinstance(s, ast.ClassDef):
                add(s.name, Binding(s.name, ctx, value=AstClass(ctx, s)))
            elif isinstance(s, ast.Assign):
                if before(s):
                    for t in s.targets:
                        add_target(t, s.value)
            elif isinstance(s, ast.AnnAssign):
                if before(s):
                    add_target(s.target, s.value)
            elif isinstance(s, ast.AugAssign):
                if before(s) and isinstance(s.target, ast.Name) and s.target.id not in out:
                    add_target(s.target, None)
            elif isinstance(s, (ast.For, ast.AsyncFor)):
                if before(s.target):
                    add_target(s.target, None)
                visit(s.body)
                visit(s.orelse)
            elif isinstance(s, (ast.While, ast.If)):
                visit(s.body)
                visit(s.orelse)
            elif isinstance(s, (ast.With, ast.AsyncWith)):
                for item in s.items:
                    if item.optional_vars is not None and before(item.optional_vars):
                        add_target(item.optional_vars, item.context_expr)
                visit(s.body)
            elif isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
                visit(s.body)
                for h in s.handlers:
                    if limit is None or h.lineno <= limit[0]:
                        if h.name:
                            exc_type = h.type
                            add(h.name, Binding(h.name, ctx, getter=(
                                lambda et=exc_type: _call(ctx.infer(et, lookup)) if et is not None else None)))
                        visit(h.body)
                visit(s.orelse)
                visit(s.finalbody)
            elif isinstance(s, ast.Import):
                if before(s):
                    for alias in s.names:
                        if alias.asname:
                            nm = alias.asname
                            full = alias.name
                            add(nm, Binding(nm, ctx, getter=(lambda f=full: ctx.import_module(f, 0))))
                        else:
                            nm = alias.name.split(".")[0]
                            add(nm, Binding(nm, ctx, getter=(lambda f=nm: ctx.import_module(f, 0))))
            elif isinstance(s, ast.ImportFrom):
                if before(s):
                    modname = s.module or ""
                    level = s.level or 0
                    for alias in s.names:
                        if alias.name == "*":
                            mod = ctx.import_module(modname, level)
                            for n, b in star_names(mod).items():
                                add(n, b)
                        else:
                            nm = alias.asname or alias.name
                            add(nm, Binding(nm, ctx, getter=(
                                lambda m=modname, lv=level, a=alias.name: ctx.import_from(m, lv, a))))
            elif hasattr(ast, "Match") and isinstance(s, ast.Match):
                for case in s.cases:
                    visit(case.body)
            elif isinstance(s, ast.Expr):
                for node in ast.walk(s):
                    if isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name) and before(s):
                        add_target(node.target, node.value)

    visit(body)
    return out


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
    def __init__(self, path, tree, directory, package_dir=None):
        self.path = path
        self.tree = tree
        self.directory = directory
        self.package_dir = package_dir
        self._globals = None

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
        lines = [l.rstrip("\r") for l in text.split("\n")]
        ctx = cls(path, tolerant_parse(lines), os.path.dirname(path))
        _ctx_cache[path] = ctx
        return ctx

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
        d = base_dir
        for i, p in enumerate(parts):
            last = i == len(parts) - 1
            if last:
                f = os.path.join(d, p + ".py")
                if os.path.isfile(f):
                    return f
                init = os.path.join(d, p, "__init__.py")
                if os.path.isfile(init):
                    return init
                return None
            d = os.path.join(d, p)
            if not os.path.isdir(d):
                return None
        return None

    def import_module(self, name, level):
        parts = [p for p in name.split(".") if p] if name else []
        if level > 0:
            base = self.directory
            for _ in range(level - 1):
                base = os.path.dirname(base)
            if not parts:
                f = os.path.join(base, "__init__.py")
                if os.path.isfile(f):
                    return local_module(f, os.path.basename(base))
                return None
            f = self._local_module_path(base, parts)
            return local_module(f, parts[-1]) if f else None
        if not parts:
            return None
        f = self._local_module_path(self.directory, parts)
        if f is not None:
            return local_module(f, parts[-1])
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
        full = (modname + "." + attr) if modname else attr
        return self.import_module(full, level)

    def resolve_submodule(self, name):
        if os.path.basename(self.path) != "__init__.py":
            return None
        f = self._local_module_path(self.directory, [name])
        return local_module(f, name) if f else None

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
            return f.call() if f is not None else None
        if isinstance(expr, ast.NamedExpr):
            return self.infer(expr.value, lookup, depth + 1)
        return None


def local_module(path, name):
    ctx = ModuleContext.from_file(path)
    if ctx is None:
        return None
    return AstModule(ctx, name)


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
    out = {}
    a = func.args
    positional = a.posonlyargs + a.args
    decorators = {d.id for d in func.decorator_list if isinstance(d, ast.Name)}
    allargs = list(positional)
    if a.vararg:
        allargs.append(a.vararg)
    allargs += a.kwonlyargs
    if a.kwarg:
        allargs.append(a.kwarg)
    for i, arg in enumerate(allargs):
        name = arg.arg
        value = None
        if (parent_class is not None and i == 0 and positional and arg is positional[0]
                and "staticmethod" not in decorators):
            cls = AstClass(ctx, parent_class)
            value = cls if "classmethod" in decorators else AstInstance(cls)
        b = Binding(name, ctx, value=value, fixed_kind=("param", "param %s" % name))
        out[name] = b
    return out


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
            # string prefixes such as b'', r'', f''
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


def complete(path, line, col, fuzzy=False):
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
    ctx = ModuleContext(abspath, tree, os.path.dirname(abspath))
    _ctx_cache[abspath] = ctx

    start, prefix = scan_prefix(cur, col)
    if prefix and prefix[0].isdigit():
        # inside a number literal; nothing sensible to complete
        before_char = cur[start - 1] if start > 0 else ""
        if before_char != ".":
            return []

    cursor_indent = indent_of(cur) if cur.strip() else col
    limit = (line, col)

    # Build the visible scope chain.
    holder = []
    global_scope = collect_bindings(tree.body, ctx, lambda n: holder[0](n), limit)
    scopes = []  # innermost first
    chain = find_scope_chain(tree, lines, line, cursor_indent)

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
    # scopes list is innermost first
    for kind, node, parent in reversed(pending):
        scopes.append({})
    for idx, (kind, node, parent) in enumerate(reversed(pending)):
        lookup = make_lookup(idx)
        sc = {}
        if kind == "func":
            sc.update(param_bindings(node, parent, ctx, lookup))
        sc.update(collect_bindings(node.body, ctx, lookup, limit))
        scopes[idx] = sc
    holder.append(make_lookup(len(scopes)))

    full_lookup = make_lookup(0)

    if start > 0 and cur[start - 1] == ".":
        expr_text = scan_expression(cur, start - 1)
        if not expr_text:
            return []
        try:
            expr = ast.parse(expr_text, mode="eval").body
        except SyntaxError:
            return []
        value = ctx.infer(expr, full_lookup)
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
# CLI

USAGE = "usage: python sith.py complete <file> <line> <col> [--fuzzy]"


def main(argv):
    args = list(argv)
    fuzzy = False
    if "--fuzzy" in args:
        fuzzy = True
        args = [a for a in args if a != "--fuzzy"]
    if len(args) != 4 or args[0] != "complete":
        sys.stderr.write(USAGE + "\n")
        return 1
    _, path, line_s, col_s = args
    try:
        line = int(line_s)
        col = int(col_s)
    except ValueError:
        sys.stderr.write("error: line and column must be integers\n")
        return 1
    # Keep the analysed file's directory importable for local modules only via
    # static analysis; avoid the tool's own directory shadowing stdlib modules.
    try:
        comps = complete(path, line, col, fuzzy)
    except SithError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    out = json.dumps({"completions": comps}, separators=(",", ":"))
    sys.stdout.write(out + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
