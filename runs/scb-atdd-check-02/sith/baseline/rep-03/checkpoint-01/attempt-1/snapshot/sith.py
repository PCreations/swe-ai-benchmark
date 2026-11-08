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
import re
import sys

KEYWORDS = list(keyword.kwlist)
KEYWORD_SET = set(KEYWORDS)
MAX_DEPTH = 40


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
    def __init__(self, cls):
        self.cls = cls  # LocalClass


class LocalFunc(Value):
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope


def wrap_real(obj):
    if inspect.ismodule(obj):
        return RealModule(obj)
    if inspect.isclass(obj):
        return RealClass(obj)
    if inspect.isroutine(obj) or callable(obj):
        return RealObj(obj)
    return RealInstance(type(obj))


LITERAL_TYPES = {
    ast.List: list, ast.ListComp: list,
    ast.Dict: dict, ast.DictComp: dict,
    ast.Set: set, ast.SetComp: set,
    ast.Tuple: tuple, ast.JoinedStr: str,
}


# ---------------------------------------------------------------------------
# Bindings and scopes
# ---------------------------------------------------------------------------

class Binding:
    __slots__ = ("name", "kind", "node", "lineno", "value", "extra", "scope")

    def __init__(self, name, kind, node, lineno, scope, value=None, extra=None):
        self.name = name
        self.kind = kind
        self.node = node
        self.lineno = lineno
        self.scope = scope
        self.value = value
        self.extra = extra


class Scope:
    def __init__(self, node, parent, module):
        self.node = node
        self.parent = parent
        self.module = module  # ModuleContext
        self._bindings = None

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

    def _add(self, name, kind, node, lineno, value=None, extra=None):
        self._bindings.append(Binding(name, kind, node, lineno, self, value, extra))

    def _collect_params(self):
        args = self.node.args
        allargs = list(getattr(args, "posonlyargs", [])) + list(args.args)
        lineno = self.node.lineno
        for i, a in enumerate(allargs):
            self._add(a.arg, "param", a, lineno, extra=("first" if i == 0 else None))
        if args.vararg:
            self._add(args.vararg.arg, "param", args.vararg, lineno, extra="vararg")
        for a in args.kwonlyargs:
            self._add(a.arg, "param", a, lineno)
        if args.kwarg:
            self._add(args.kwarg.arg, "param", args.kwarg, lineno, extra="kwarg")

    def _collect_target(self, target, value, lineno, node):
        if isinstance(target, ast.Name):
            self._add(target.id, "assign", node, lineno, value=value)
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
                self._add(sub.target.id, "assign", sub, lineno, value=sub.value)

    def _collect_stmt(self, stmt):
        ln = stmt.lineno
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self._add(stmt.name, "def", stmt, ln)
        elif isinstance(stmt, ast.ClassDef):
            self._add(stmt.name, "class", stmt, ln)
        elif isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.asname:
                    self._add(alias.asname, "import", stmt, ln, extra=(alias.name, True))
                else:
                    self._add(alias.name.split(".")[0], "import", stmt, ln,
                              extra=(alias.name.split(".")[0], False))
        elif isinstance(stmt, ast.ImportFrom):
            for alias in stmt.names:
                if alias.name == "*":
                    self._add("*", "star", stmt, ln)
                else:
                    self._add(alias.asname or alias.name, "importfrom", stmt, ln, extra=alias.name)
        elif isinstance(stmt, ast.Assign):
            self._collect_expr_walrus(stmt.value, ln)
            for t in stmt.targets:
                self._collect_target(t, stmt.value, ln, stmt)
        elif isinstance(stmt, ast.AnnAssign):
            if isinstance(stmt.target, ast.Name):
                self._add(stmt.target.id, "assign", stmt, ln, value=stmt.value,
                          extra=stmt.annotation)
        elif isinstance(stmt, ast.AugAssign):
            if isinstance(stmt.target, ast.Name):
                self._add(stmt.target.id, "other", stmt, ln)
        elif isinstance(stmt, (ast.For, ast.AsyncFor)):
            self._collect_target_other(stmt.target, ln, stmt)
            for s in stmt.body + stmt.orelse:
                self._collect_stmt(s)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                if item.optional_vars is not None:
                    if isinstance(item.optional_vars, ast.Name):
                        self._add(item.optional_vars.id, "assign", stmt, ln,
                                  value=None)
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
                    self._add(h.name, "except", h, h.lineno, value=h.type)
                for s in h.body:
                    self._collect_stmt(s)
            for s in stmt.orelse + stmt.finalbody:
                self._collect_stmt(s)
        elif type(stmt).__name__ == "Match":
            for case in stmt.cases:
                for sub in ast.walk(case.pattern):
                    nm = getattr(sub, "name", None)
                    if isinstance(nm, str):
                        self._add(nm, "other", stmt, case.pattern.lineno)
                for s in case.body:
                    self._collect_stmt(s)
        elif isinstance(stmt, ast.Expr):
            self._collect_expr_walrus(stmt.value, ln)

    def _collect_target_other(self, target, ln, node):
        for sub in ast.walk(target):
            if isinstance(sub, ast.Name):
                self._add(sub.id, "other", node, ln)


class ModuleContext:
    def __init__(self, path, tree, is_main=False):
        self.path = path
        self.dir = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
        self.tree = tree
        self.scope = Scope(tree, None, self)
        self.is_main = is_main


# ---------------------------------------------------------------------------
# Inference engine
# ---------------------------------------------------------------------------

class Engine:
    def __init__(self, main_path, limit_line):
        self.main_path = os.path.abspath(main_path)
        self.limit_line = limit_line
        self.module_cache = {}
        self.real_cache = {}
        self.depth = 0
        self.active = set()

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
            tree = tolerant_parse(src)
        except Exception:
            return None
        ctx = ModuleContext(path, tree)
        self.module_cache[path] = ctx
        return ctx

    def find_local_module(self, base_dir, dotted):
        parts = dotted.split(".") if dotted else []
        cur = base_dir
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            pkg = os.path.join(cur, part)
            if last:
                init = os.path.join(pkg, "__init__.py")
                if os.path.isfile(init):
                    return self.load_local(init)
                f = pkg + ".py"
                if os.path.isfile(f):
                    return self.load_local(f)
                return None
            if not os.path.isdir(pkg):
                return None
            cur = pkg
        if not parts:
            init = os.path.join(base_dir, "__init__.py")
            if os.path.isfile(init):
                return self.load_local(init)
        return None

    def import_real(self, name):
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
            if not dotted:
                init = os.path.join(base, "__init__.py")
                if os.path.isfile(init):
                    m = self.load_local(init)
                    return LocalModule(m) if m else None
                return None
            m = self.find_local_module(base, dotted)
            return LocalModule(m) if m else None
        m = self.find_local_module(ctx.dir, dotted)
        if m is not None:
            return LocalModule(m)
        real = self.import_real(dotted)
        if real is not None:
            return RealModule(real)
        return None

    def module_attr(self, modval, name):
        if isinstance(modval, RealModule):
            try:
                return wrap_real(getattr(modval.obj, name))
            except Exception:
                return None
        if isinstance(modval, LocalModule):
            b = self.lookup_in_scope(modval.ctx.scope, name)
            if b is not None:
                return self.eval_binding(b)
            # maybe submodule of a package
            if os.path.basename(modval.ctx.path) == "__init__.py":
                sub = self.find_local_module(os.path.dirname(modval.ctx.path), name)
                if sub:
                    return LocalModule(sub)
        return None

    def module_names(self, modval):
        """Public names of a module -> list of (name, Value-or-binding)."""
        out = []
        if isinstance(modval, RealModule):
            for n in dir(modval.obj):
                if n.startswith("_"):
                    continue
                try:
                    out.append((n, ("real", getattr(modval.obj, n))))
                except Exception:
                    out.append((n, ("none", None)))
        elif isinstance(modval, LocalModule):
            seen = {}
            for b in self.scope_bindings(modval.ctx.scope):
                if b.name.startswith("_"):
                    continue
                seen[b.name] = ("binding", b)
            for n, v in seen.items():
                out.append((n, v))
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
                                                  extra=ref))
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

    def lookup(self, scope, name):
        first = True
        s = scope
        while s is not None:
            if first or not s.is_class:
                b = self.lookup_in_scope(s, name)
                if b is not None:
                    return self.eval_binding(b)
            first = False
            s = s.parent
        if hasattr(builtins, name):
            return wrap_real(getattr(builtins, name))
        return None

    # --- evaluation ----------------------------------------------------
    def eval_binding(self, b):
        key = ("b", id(b), b.name)
        if key in self.active or len(self.active) > MAX_DEPTH:
            return None
        self.active.add(key)
        try:
            return self._eval_binding(b)
        finally:
            self.active.discard(key)

    def _eval_binding(self, b):
        k = b.kind
        if k == "def":
            return LocalFunc(b.node, b.scope)
        if k == "class":
            return LocalClass(b.node, b.scope)
        if k == "import":
            dotted, _ = b.extra
            return self.resolve_module(b.scope.module, dotted)
        if k == "importfrom":
            node = b.node
            mod = self.resolve_module(b.scope.module, node.module or "", node.level or 0)
            if mod is None:
                # "from . import x" where x is a submodule
                if node.level and not node.module:
                    return self.resolve_module(b.scope.module, b.extra, node.level)
                return None
            v = self.module_attr(mod, b.extra)
            if v is None and isinstance(mod, RealModule):
                sub = self.import_real(mod.obj.__name__ + "." + b.extra)
                if sub is not None:
                    return RealModule(sub)
            return v
        if k == "starref":
            kind, ref = b.extra
            if kind == "real":
                return wrap_real(ref)
            if kind == "binding":
                return self.eval_binding(ref)
            return None
        if k == "assign":
            if b.value is not None:
                v = self.eval_expr(b.value, b.scope)
                if v is not None:
                    return v
            ann = b.extra if isinstance(b.extra, ast.AST) else None
            if ann is not None:
                c = self.eval_expr(ann, b.scope)
                return self.instantiate(c)
            return None
        if k == "param":
            return self.eval_param(b)
        return None

    def eval_param(self, b):
        fn = b.scope.node
        parent = b.scope.parent
        if b.extra == "first" and parent is not None and parent.is_class:
            decos = [d.id for d in getattr(fn, "decorator_list", []) if isinstance(d, ast.Name)]
            if "staticmethod" in decos:
                return None
            cls = LocalClass(parent.node, parent.parent)
            if "classmethod" in decos:
                return cls
            return LocalInstance(cls)
        ann = getattr(b.node, "annotation", None)
        if ann is not None and b.extra not in ("vararg", "kwarg"):
            return self.instantiate(self.eval_expr(ann, parent or b.scope))
        return None

    def instantiate(self, c):
        if isinstance(c, LocalClass):
            return LocalInstance(c)
        if isinstance(c, RealClass):
            return RealInstance(c.obj)
        return None

    def eval_expr(self, node, scope):
        self.depth += 1
        try:
            if self.depth > MAX_DEPTH:
                return None
            return self._eval_expr(node, scope)
        finally:
            self.depth -= 1

    def _eval_expr(self, node, scope):
        if isinstance(node, ast.Constant):
            return RealInstance(type(node.value))
        for t, py in LITERAL_TYPES.items():
            if isinstance(node, t):
                return RealInstance(py)
        if isinstance(node, ast.Name):
            return self.lookup(scope, node.id)
        if isinstance(node, ast.Attribute):
            base = self.eval_expr(node.value, scope)
            if base is None:
                return None
            return self.get_attr(base, node.attr)
        if isinstance(node, ast.Call):
            f = self.eval_expr(node.func, scope)
            if isinstance(f, LocalClass):
                return LocalInstance(f)
            if isinstance(f, RealClass):
                if f.obj is type:
                    return None
                return RealInstance(f.obj)
            if isinstance(f, LocalFunc) and f.node.returns is not None:
                return self.instantiate(self.eval_expr(f.node.returns, f.scope))
            return None
        if isinstance(node, ast.BinOp):
            l = self.eval_expr(node.left, scope)
            r = self.eval_expr(node.right, scope)
            if isinstance(l, RealInstance) and isinstance(r, RealInstance) and l.cls is r.cls \
                    and l.cls in (str, bytes, list, tuple, int, float):
                return l
            return None
        if isinstance(node, ast.Subscript):
            return None
        return None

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
        return Scope(cls.node, cls.scope, cls.scope.module)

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
            for n, v in self.init_attrs(c).items():
                members.setdefault(n, v)
        return members

    def init_attrs(self, cls):
        out = {}
        init = None
        for stmt in cls.node.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == "__init__":
                init = stmt
        if init is None:
            return out
        args = list(getattr(init.args, "posonlyargs", [])) + list(init.args.args)
        if not args:
            return out
        selfname = args[0].arg
        cscope = self.class_scope(cls)
        fscope = Scope(init, cscope, cls.scope.module)

        def visit(stmts):
            for st in stmts:
                if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue
                targets = []
                value = None
                if isinstance(st, ast.Assign):
                    targets = st.targets
                    value = st.value
                elif isinstance(st, ast.AnnAssign):
                    targets = [st.target]
                    value = st.value
                elif isinstance(st, ast.AugAssign):
                    targets = [st.target]
                for t in targets:
                    for sub in ([t] if not isinstance(t, (ast.Tuple, ast.List)) else t.elts):
                        if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name) \
                                and sub.value.id == selfname and sub.attr not in out:
                            v = value if not isinstance(t, (ast.Tuple, ast.List)) else None
                            out[sub.attr] = ("binding", Binding(sub.attr, "assign", st, st.lineno,
                                                                fscope, value=v))
                for field in ("body", "orelse", "finalbody"):
                    sub = getattr(st, field, None)
                    if isinstance(sub, list):
                        visit(sub)
                for h in getattr(st, "handlers", []) or []:
                    visit(h.body)
                for case in getattr(st, "cases", []) or []:
                    visit(case.body)
        visit(init.body)
        return out

    def get_attr(self, val, name):
        if isinstance(val, (RealModule, LocalModule)):
            return self.module_attr(val, name)
        if isinstance(val, LocalClass):
            m = self.class_members(val).get(name)
        elif isinstance(val, LocalInstance):
            m = self.instance_members(val.cls).get(name)
        elif isinstance(val, RealClass):
            try:
                return wrap_real(getattr(val.obj, name))
            except Exception:
                return None
        elif isinstance(val, RealInstance):
            try:
                attr = getattr(val.cls, name)
            except Exception:
                return None
            if isinstance(attr, property):
                return None
            return wrap_real(attr)
        else:
            return None
        if m is None:
            return None
        return self.resolve_member(m)

    def resolve_member(self, m):
        kind, ref = m
        if kind == "real":
            return wrap_real(ref)
        if kind == "binding":
            return self.eval_binding(ref)
        return None

    def attr_members(self, val):
        """Return dict name -> member ref for attribute completion."""
        if isinstance(val, (RealModule, LocalModule)):
            return dict(self.module_names(val))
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
            if k == "assign" and isinstance(v, (RealObj, LocalFunc)) is False and v is None:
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
        return "statement", "statement"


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
    if fuzzy:
        return fuzzy_match(prefix, name)
    return name.lower().startswith(prefix.lower())


def find_scope_chain(tree, module_ctx, line, col, lines):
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
                    return descend(st.body, Scope(st, scope, module_ctx))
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


def complete(path, line, col, fuzzy):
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
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    lines = source.split("\n")
    if line < 1 or line > len(lines):
        raise SithError("line out of range")
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise SithError("column out of range")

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
    module_ctx = ModuleContext(path, tree, is_main=True)
    engine = Engine(path, line)
    scope = find_scope_chain(tree, module_ctx, line, col, lines)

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
        val = engine.eval_expr(expr, scope)
        if val is None:
            return results
        members = engine.attr_members(val)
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
        for n, ref in seen.items():
            if n in KEYWORD_SET:
                continue
            if not matches(prefix, n, fuzzy):
                continue
            try:
                if ref[0] == "binding":
                    typ, desc = engine.describe_binding(ref[1])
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


def main(argv):
    args = [a for a in argv if a != "--fuzzy"]
    fuzzy = "--fuzzy" in argv
    if len(args) != 4 or args[0] != "complete":
        sys.stderr.write("usage: python sith.py complete <file> <line> <col> [--fuzzy]\n")
        return 1
    _, path, line_s, col_s = args
    try:
        line = int(line_s)
        col = int(col_s)
    except ValueError:
        sys.stderr.write("error: line and col must be integers\n")
        return 1
    try:
        results = complete(path, line, col, fuzzy)
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    out = json.dumps({"completions": results}, separators=(",", ":"), ensure_ascii=False)
    sys.stdout.write(out + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
