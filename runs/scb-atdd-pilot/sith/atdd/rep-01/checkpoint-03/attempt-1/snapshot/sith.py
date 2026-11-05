"""sith - a small static Python code intelligence tool.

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
import re
import sys

INF = float("inf")
MAX_DEPTH = 30


class SithError(Exception):
    pass


# --------------------------------------------------------------------------- parsing


def _indent_of(line):
    return line[: len(line) - len(line.lstrip())]


def tolerant_parse(lines):
    """Parse source lines, neutralising lines that cause syntax errors."""
    lines = list(lines)
    tried = set()
    for _ in range(max(50, len(lines) * 3)):
        try:
            return ast.parse("\n".join(lines))
        except (SyntaxError, ValueError) as exc:
            lineno = getattr(exc, "lineno", None)
            msg = getattr(exc, "msg", "") or ""
            m = re.search(r"expected an indented block.*on line (\d+)", msg)
            if m:
                hdr = int(m.group(1)) - 1
                if 0 <= hdr < len(lines) and ("hdr", hdr) not in tried:
                    tried.add(("hdr", hdr))
                    lines[hdr] = lines[hdr].rstrip() + " pass"
                    continue
            if lineno is None:
                break
            idx = min(max(lineno - 1, 0), len(lines) - 1) if lines else 0
            if not lines:
                break
            # find a non-blank line at or before idx
            while idx > 0 and not lines[idx].strip():
                idx -= 1
            line = lines[idx]
            if not line.strip():
                break
            indent = _indent_of(line)
            if line.strip() != "pass" and (idx, "pass") not in tried:
                tried.add((idx, "pass"))
                lines[idx] = indent + "pass"
            else:
                lines[idx] = ""
    try:
        return ast.parse("")
    except SyntaxError:  # pragma: no cover
        return ast.Module(body=[], type_ignores=[])


# --------------------------------------------------------------------------- values


class Value:
    kind = "statement"

    def description(self, name):
        return "statement"

    def attr_names(self):
        return []

    def get_attr(self, name):
        return None

    def call(self, depth=0):
        return None

    def key(self):
        return ("id", id(self))


UNKNOWN = Value()


class UnionValue(Value):
    """Several possible values for one expression."""

    kind = "union"

    def __init__(self, values):
        self.values = values

    def description(self, name):
        return self.values[0].description(name)

    def attr_names(self):
        out = []
        for v in self.values:
            out.extend(v.attr_names())
        return out

    def get_attr(self, name):
        return make_union([v.get_attr(name) for v in self.values])

    def call(self, depth=0):
        return make_union([v.call(depth) for v in self.values])


def flatten(value):
    if value is None:
        return []
    if isinstance(value, UnionValue):
        return list(value.values)
    return [value]


def make_union(values):
    known, seen, has_unknown = [], set(), False
    for v in values:
        for x in flatten(v):
            if x is UNKNOWN or x.kind == "statement":
                has_unknown = True
                continue
            k = x.key()
            if k in seen:
                continue
            seen.add(k)
            known.append(x)
    if not known:
        return UNKNOWN if has_unknown else None
    if len(known) == 1:
        return known[0]
    return UnionValue(known)


def primary(value):
    """A single representative value (for descriptions)."""
    vals = flatten(value)
    return vals[0] if vals else value


def _runtime_kind(obj):
    if inspect.ismodule(obj):
        return "module"
    if inspect.isclass(obj):
        return "class"
    if inspect.isroutine(obj) or callable(obj) and not inspect.isdatadescriptor(obj):
        return "function"
    return "instance"


class RuntimeValue(Value):
    """A real Python object (module, class, function), or an instance of a type."""

    def __init__(self, obj, instance=False):
        self.obj = obj
        self.instance = instance
        if instance:
            self.kind = "instance"
        else:
            self.kind = _runtime_kind(obj)
            if self.kind == "instance":
                self.obj = type(obj)
                self.instance = True

    @classmethod
    def of_type(cls, typ):
        return cls(typ, instance=True)

    def key(self):
        return ("rt", id(self.obj), self.instance)

    def description(self, name):
        if self.instance:
            return "instance of " + getattr(self.obj, "__name__", "object")
        if self.kind == "module":
            return "module " + name
        if self.kind == "class":
            return "class " + name
        return "def %s(...)" % name

    def attr_names(self):
        try:
            return list(dir(self.obj))
        except Exception:
            return []

    def get_attr(self, name):
        try:
            with _quiet():
                obj = getattr(self.obj, name)
        except BaseException:
            return None
        if self.instance and inspect.isdatadescriptor(obj) and not inspect.isroutine(obj):
            return UNKNOWN
        return RuntimeValue(obj)

    def call(self, depth=0):
        if self.kind == "class":
            return RuntimeValue.of_type(self.obj)
        return None


NONE_VALUE = RuntimeValue.of_type(type(None))


def _collect_returns(fn):
    """Return (return statements, has_yield) of a function, skipping nested scopes."""
    returns, has_yield = [], False
    stack = list(fn.body) if isinstance(fn.body, list) else []
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(n, ast.Return):
            returns.append(n)
        elif isinstance(n, (ast.Yield, ast.YieldFrom)):
            has_yield = True
        stack.extend(ast.iter_child_nodes(n))
    returns.sort(key=lambda r: (r.lineno, r.col_offset))
    return returns, has_yield


class LocalFunction(Value):
    kind = "function"

    def __init__(self, node, scope):
        self.node = node
        self.scope = scope
        self._result = None
        self._calling = False

    def key(self):
        return ("fn", id(self.node))

    def description(self, name):
        return "def %s(...)" % name

    def attr_names(self):
        return dir(lambda: None)

    def get_attr(self, name):
        return RuntimeValue(getattr(lambda: None, name, None)) if hasattr(lambda: None, name) else None

    def call(self, depth=0):
        if self._result is not None:
            return self._result
        if self._calling or depth > MAX_DEPTH or isinstance(self.node, ast.Lambda):
            return UNKNOWN
        self._calling = True
        try:
            returns, has_yield = _collect_returns(self.node)
            if has_yield:
                gen = type(x for x in ())
                result = RuntimeValue.of_type(gen)
            elif not returns:
                result = NONE_VALUE
            else:
                fscope = Scope(self.node, self.scope, self.scope.analysis)
                vals = []
                for r in returns:
                    if r.value is None:
                        vals.append(NONE_VALUE)
                    else:
                        vals.append(infer(r.value, fscope, r.lineno, depth + 1))
                result = make_union(vals) or UNKNOWN
        finally:
            self._calling = False
        self._result = result
        return result


class LocalClass(Value):
    kind = "class"

    def __init__(self, node, scope):
        self.node = node
        self.scope = scope  # scope in which the class is defined
        self.body_scope = Scope(node, scope, scope.analysis)
        self._bases = None

    def key(self):
        return ("cls", id(self.node))

    @property
    def name(self):
        return self.node.name

    def description(self, name):
        return "class " + name

    def bases(self, depth=0):
        if self._bases is None:
            self._bases = []
            if depth > MAX_DEPTH:
                return self._bases
            for b in self.node.bases:
                for v in flatten(infer(b, self.scope, self.node.lineno, depth + 1)):
                    if v.kind == "class" and v.key() != self.key():
                        self._bases.append(v)
        return self._bases

    def mro(self, seen=None):
        seen = seen if seen is not None else set()
        if id(self.node) in seen:
            return []
        seen.add(id(self.node))
        out = [self]
        for b in self.bases():
            if isinstance(b, LocalClass):
                out.extend(b.mro(seen))
            else:
                out.append(b)
        return out

    def attr_names(self):
        names = []
        has_runtime = False
        for c in self.mro():
            if isinstance(c, LocalClass):
                names.extend(c.body_scope.definitions_dict(INF).keys())
            else:
                has_runtime = True
                names.extend(c.attr_names())
        if not has_runtime:
            names.extend(dir(object))
        return names

    def attr_definitions(self, name):
        """Definitions of class attribute `name` in the first class of the MRO defining it."""
        for c in self.mro():
            if isinstance(c, LocalClass):
                defs = c.body_scope.final_defs(name)
                if defs:
                    return defs
        return []

    def get_attr(self, name):
        for c in self.mro():
            if isinstance(c, LocalClass):
                defs = c.body_scope.final_defs(name)
                if defs:
                    return make_union([d.value() for d in defs]) or UNKNOWN
            else:
                v = c.get_attr(name)
                if v is not None:
                    return v
        if hasattr(object, name):
            return RuntimeValue(getattr(object, name))
        return None

    def call(self, depth=0):
        return LocalInstance(self)


class LocalInstance(Value):
    kind = "instance"

    def __init__(self, cls):
        self.cls = cls
        self._sa = None

    def key(self):
        return ("inst", id(self.cls.node))

    def description(self, name):
        return "instance of " + self.cls.name

    def self_attrs(self):
        """attr name -> list of (value expr, scope, line, target node, stmt, class)."""
        if self._sa is not None:
            return self._sa
        out = {}
        for c in reversed(self.cls.mro()):
            if not isinstance(c, LocalClass):
                continue
            for st in c.node.body:
                if not isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                decos = [d.id for d in st.decorator_list if isinstance(d, ast.Name)]
                if "staticmethod" in decos or "classmethod" in decos:
                    continue
                args = st.args.posonlyargs + st.args.args
                if not args:
                    continue
                selfname = args[0].arg
                fscope = Scope(st, c.body_scope, c.scope.analysis)
                for node in ast.walk(st):
                    targets = []
                    if isinstance(node, ast.Assign):
                        targets = [(t, node.value if len(node.targets) == 1 else None)
                                   for t in node.targets]
                    elif isinstance(node, ast.AnnAssign):
                        targets = [(node.target, node.value)]
                    elif isinstance(node, ast.AugAssign):
                        targets = [(node.target, None)]
                    for t, val in targets:
                        if (isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name)
                                and t.value.id == selfname):
                            out.setdefault(t.attr, []).append((val, fscope, node.lineno, t, node, c))
        self._sa = out
        return out

    def attr_names(self):
        return self.cls.attr_names() + list(self.self_attrs().keys())

    def get_attr(self, name):
        v = self.cls.get_attr(name)
        if v is not None:
            return v
        sa = self.self_attrs().get(name)
        if sa:
            vals = []
            for val, scope, line, _t, _st, _c in sa:
                vals.append(UNKNOWN if val is None else infer(val, scope, line, 1))
            return make_union(vals) or UNKNOWN
        return None

    def call(self, depth=0):
        v = self.cls.get_attr("__call__")
        if isinstance(v, LocalFunction):
            return v.call(depth + 1)
        return None


class LocalModule(Value):
    kind = "module"

    def __init__(self, analysis):
        self.analysis = analysis

    def description(self, name):
        return "module " + name

    def attr_names(self):
        return list(self.analysis.module_scope.definitions_dict(INF).keys())

    def get_attr(self, name):
        defs = self.analysis.module_scope.final_defs(name)
        if defs:
            return make_union([d.value() for d in defs]) or UNKNOWN
        return self.analysis.resolve_submodule(name)

    def public_names(self):
        return [n for n in self.attr_names() if not n.startswith("_")]

    def all_names(self):
        """Names listed in a static `__all__`, or None when there is no `__all__`."""
        result = None
        for st in self.analysis.tree.body:
            value = None
            if isinstance(st, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "__all__" for t in st.targets):
                value, result = st.value, []
            elif (isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name)
                  and st.target.id == "__all__" and st.value is not None):
                value, result = st.value, []
            elif (isinstance(st, ast.AugAssign) and isinstance(st.target, ast.Name)
                  and st.target.id == "__all__"):
                value = st.value
                result = result or []
            if value is not None and isinstance(value, (ast.List, ast.Tuple)):
                for e in value.elts:
                    if isinstance(e, ast.Constant) and isinstance(e.value, str):
                        result.append(e.value)
        return result

    def export_names(self):
        all_ = self.all_names()
        return list(all_) if all_ is not None else self.public_names()

    def submodule_names(self):
        if not self.analysis.is_package:
            return []
        return list_modules(self.analysis.dir)


class NamespaceModule(Value):
    """A namespace package: a directory without `__init__.py`."""

    kind = "module"

    def __init__(self, path, loader):
        self.path = path
        self.loader = loader  # an Analysis used to load submodules

    def key(self):
        return ("ns", self.path)

    def description(self, name):
        return "module " + name

    def attr_names(self):
        return self.submodule_names()

    def submodule_names(self):
        return list_modules(self.path)

    def export_names(self):
        return []

    def get_attr(self, name):
        return self.loader.load_from_dir(self.path, name)


def list_modules(dirpath):
    """Names of modules / packages (incl. namespace packages) directly inside `dirpath`."""
    out = []
    try:
        entries = sorted(os.listdir(dirpath))
    except OSError:
        return out
    for e in entries:
        full = os.path.join(dirpath, e)
        if e.endswith(".py") and os.path.isfile(full):
            name = e[:-3]
            if name.isidentifier() and name != "__init__":
                out.append(name)
        elif e.isidentifier() and e != "__pycache__" and os.path.isdir(full):
            out.append(e)
    seen = set()
    return [n for n in out if not (n in seen or seen.add(n))]


_STDLIB = None


def stdlib_names():
    global _STDLIB
    if _STDLIB is None:
        names = set(getattr(sys, "stdlib_module_names", ()) or ())
        names.update(sys.builtin_module_names)
        if not getattr(sys, "stdlib_module_names", None):
            import pkgutil
            import sysconfig
            paths = []
            for key in ("stdlib", "platstdlib"):
                p = sysconfig.get_paths().get(key)
                if p:
                    paths.append(p)
                    paths.append(os.path.join(p, "lib-dynload"))
            for info in pkgutil.iter_modules(paths):
                names.add(info.name)
        names.discard("__main__")
        names.discard("this")
        names.discard("antigravity")
        _STDLIB = names
    return _STDLIB


def runtime_submodule_names(value):
    obj = getattr(value, "obj", None)
    path = getattr(obj, "__path__", None)
    if not path:
        return []
    import pkgutil
    try:
        return [m.name for m in pkgutil.iter_modules(list(path))]
    except Exception:
        return []


@contextlib.contextmanager
def _quiet():
    out, err = sys.stdout, sys.stderr
    sys.stdout = io.StringIO()
    sys.stderr = io.StringIO()
    try:
        yield
    finally:
        sys.stdout, sys.stderr = out, err


def star_names(module_value):
    if isinstance(module_value, LocalModule):
        return module_value.export_names()
    if isinstance(module_value, NamespaceModule):
        return []
    if isinstance(module_value, RuntimeValue) and module_value.kind == "module":
        all_ = getattr(module_value.obj, "__all__", None)
        if isinstance(all_, (list, tuple)) and all(isinstance(x, str) for x in all_):
            return list(all_)
        return [n for n in module_value.attr_names() if not n.startswith("_")]
    return []


# --------------------------------------------------------------------------- definitions & scopes


class Definition:
    def __init__(self, name, kind, lineno, scope, node=None, value_expr=None,
                 alias=None, fixed_value=None, name_node=None, stmt=None, annotation=None):
        self.name = name
        self.kind = kind
        self.lineno = lineno
        self.scope = scope
        self.node = node
        self.value_expr = value_expr
        self.alias = alias
        self.name_node = name_node
        self.stmt = stmt
        self.annotation = annotation
        self._value = fixed_value
        self._computing = False

    def value(self, depth=0):
        if self._value is not None:
            return self._value
        if self._computing or depth > MAX_DEPTH:
            return UNKNOWN
        self._computing = True
        try:
            v = self._compute(depth)
        except RecursionError:
            v = UNKNOWN
        finally:
            self._computing = False
        self._value = v or UNKNOWN
        return self._value

    def _compute(self, depth):
        an = self.scope.analysis
        if self.kind == "func":
            return LocalFunction(self.node, self.scope)
        if self.kind == "class":
            return LocalClass(self.node, self.scope)
        if self.kind == "assign":
            if self.value_expr is None:
                if self.annotation is not None:
                    return instantiate(infer_annotation(self.annotation, self.scope,
                                                        self.lineno, depth + 1))
                return UNKNOWN
            return infer(self.value_expr, self.scope, self.lineno if self.lineno else INF,
                         depth + 1)
        if self.kind == "param":
            return self._param_value()
        if self.kind == "import":
            # `import a.b.c` binds `a` (unless aliased)
            if self.alias.asname:
                return an.resolve_module(self.alias.name)
            return an.resolve_module(self.alias.name.split(".")[0])
        if self.kind == "from":
            return an.resolve_from(self.node.module, self.node.level, self.alias.name)
        if self.kind == "star_member":
            v = self.star_module.get_attr(self.name)
            return v if v is not None else UNKNOWN
        return UNKNOWN

    def _param_value(self):
        fn = self.node
        parent = self.scope.parent
        if parent is None or not isinstance(parent.node, ast.ClassDef):
            return UNKNOWN
        args = fn.args.posonlyargs + fn.args.args
        if not args or args[0].arg != self.name:
            return UNKNOWN
        decos = [d.id for d in fn.decorator_list if isinstance(d, ast.Name)]
        if "staticmethod" in decos:
            return UNKNOWN
        cdef = parent.parent.definitions_dict(INF).get(parent.node.name) if parent.parent else None
        cls = cdef.value() if cdef is not None else None
        if not isinstance(cls, LocalClass):
            cls = LocalClass(parent.node, parent.parent)
        if "classmethod" in decos:
            return cls
        return LocalInstance(cls)

    def completion_info(self):
        if self.kind == "param":
            return "param", "param " + self.name
        v = primary(self.value())
        if v is None or v is UNKNOWN or v.kind == "statement":
            return "statement", "statement"
        return v.kind, v.description(self.name)


def _iter_param_nodes(args):
    for a in args.posonlyargs + args.args:
        yield a
    if args.vararg:
        yield args.vararg
    for a in args.kwonlyargs:
        yield a
    if args.kwarg:
        yield args.kwarg


def _contains(st, line):
    return st.lineno <= line <= (st.end_lineno or st.lineno)


def _merge(*states):
    out = {}
    for s in states:
        for k, v in s.items():
            lst = out.get(k)
            if lst is None:
                out[k] = list(v)
            else:
                for d in v:
                    if d not in lst:
                        lst.append(d)
    return out


def _narrowings(test, positive):
    """List of (name, kind, expr) narrowings implied by `test` being truthy/falsy."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return _narrowings(test.operand, not positive)
    if isinstance(test, ast.BoolOp):
        if (isinstance(test.op, ast.And) and positive) or (
                isinstance(test.op, ast.Or) and not positive):
            out = []
            for v in test.values:
                out.extend(_narrowings(v, positive))
            return out
        return []
    if (isinstance(test, ast.Call) and isinstance(test.func, ast.Name)
            and test.func.id == "isinstance" and len(test.args) == 2
            and isinstance(test.args[0], ast.Name)):
        if positive:
            return [(test.args[0].id, "isinstance", test.args[1])]
        return []
    if (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.left, ast.Name)
            and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value is None):
        op = test.ops[0]
        if isinstance(op, ast.Is):
            return [(test.left.id, "none" if positive else "notnone", None)]
        if isinstance(op, ast.IsNot):
            return [(test.left.id, "notnone" if positive else "none", None)]
    return []


class Scope:
    def __init__(self, node, parent, analysis):
        self.node = node
        self.parent = parent
        self.analysis = analysis
        self._defs = None
        self._by_stmt = {}
        self._star_cache = {}
        self._flow_cache = {}

    def definitions(self):
        if self._defs is None:
            self._defs = []
            node = self.node
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                for a in _iter_param_nodes(node.args):
                    self._defs.append(Definition(a.arg, "param", node.lineno, self, node=node,
                                                 name_node=a))
            body = node.body if isinstance(node.body, list) else []
            self._collect(body)
        return self._defs

    def _add(self, name, kind, stmt, **kw):
        d = Definition(name, kind, stmt.lineno, self, stmt=stmt, **kw)
        self._defs.append(d)
        self._by_stmt.setdefault(id(stmt), []).append(d)

    def _add_target(self, target, value, stmt, annotation=None):
        if isinstance(target, ast.Name):
            self._add(target.id, "assign", stmt, value_expr=value, name_node=target,
                      annotation=annotation)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self._add_target(elt, None, stmt)
        elif isinstance(target, ast.Starred):
            self._add_target(target.value, None, stmt)

    def _collect(self, body):
        for st in body:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self._add(st.name, "func", st, node=st)
            elif isinstance(st, ast.ClassDef):
                self._add(st.name, "class", st, node=st)
            elif isinstance(st, ast.Assign):
                for t in st.targets:
                    self._add_target(t, st.value, st)
            elif isinstance(st, ast.AnnAssign):
                self._add_target(st.target, st.value, st, annotation=st.annotation)
            elif isinstance(st, ast.AugAssign):
                self._add_target(st.target, None, st)
            elif isinstance(st, (ast.For, ast.AsyncFor)):
                self._add_target(st.target, None, st)
                self._collect(st.body)
                self._collect(st.orelse)
            elif isinstance(st, (ast.While, ast.If)):
                self._collect(st.body)
                self._collect(st.orelse)
            elif isinstance(st, (ast.With, ast.AsyncWith)):
                for item in st.items:
                    if item.optional_vars is not None:
                        self._add_target(item.optional_vars, None, st)
                self._collect(st.body)
            elif isinstance(st, ast.Try) or type(st).__name__ == "TryStar":
                self._collect(st.body)
                for h in st.handlers:
                    if h.name:
                        self._add(h.name, "assign", h, annotation=h.type)
                    self._collect(h.body)
                self._collect(st.orelse)
                self._collect(st.finalbody)
            elif isinstance(st, ast.Import):
                for alias in st.names:
                    name = alias.asname or alias.name.split(".")[0]
                    self._add(name, "import", st, node=st, alias=alias)
            elif isinstance(st, ast.ImportFrom):
                for alias in st.names:
                    if alias.name == "*":
                        self._add("*", "star", st, node=st)
                    else:
                        self._add(alias.asname or alias.name, "from", st, node=st, alias=alias)
            elif type(st).__name__ == "Match":
                for case in st.cases:
                    self._collect(case.body)
            if isinstance(st, (ast.Expr, ast.Assign, ast.AnnAssign, ast.AugAssign, ast.If,
                               ast.While, ast.Return)):
                for n in ast.walk(st):
                    if type(n).__name__ == "NamedExpr" and isinstance(n.target, ast.Name):
                        self._add(n.target.id, "assign", st, value_expr=n.value,
                                  name_node=n.target)

    def _star_defs(self, d):
        if id(d) not in self._star_cache:
            # sentinel: a circular star import sees nothing from the re-entered module
            self._star_cache[id(d)] = []
            out = []
            mod = self.analysis.resolve_module(d.node.module, d.node.level)
            if mod is not None:
                for n in star_names(mod):
                    sd = Definition(n, "star_member", d.lineno, self, stmt=d.stmt, node=d.node)
                    sd.star_module = mod
                    out.append(sd)
            self._star_cache[id(d)] = out
        return self._star_cache[id(d)]

    def definitions_dict(self, line):
        """name -> last Definition visible at `line` in this scope (star imports expanded)."""
        out = {}
        for d in self.definitions():
            if d.lineno > line:
                continue
            if d.kind == "star":
                for sd in self._star_defs(d):
                    out.pop(sd.name, None)
                    out[sd.name] = sd
                continue
            out.pop(d.name, None)
            out[d.name] = d
        return out

    # -- flow analysis
    def _bind(self, st, state):
        defs = self._by_stmt.get(id(st))
        if not defs:
            return state
        state = dict(state)
        for d in defs:
            if d.kind == "star":
                for sd in self._star_defs(d):
                    state[sd.name] = [sd]
            else:
                state[d.name] = [d]
        return state

    def _run(self, body, state):
        for st in body:
            state = self._apply(st, state)
        return state

    def _apply(self, st, state):
        state = self._bind(st, state)
        if isinstance(st, ast.If):
            return _merge(self._run(st.body, state), self._run(st.orelse, state))
        if isinstance(st, (ast.For, ast.AsyncFor, ast.While)):
            s = _merge(state, self._run(st.body, state))
            return _merge(s, self._run(st.orelse, s))
        if isinstance(st, (ast.With, ast.AsyncWith)):
            return self._run(st.body, state)
        if isinstance(st, ast.Try) or type(st).__name__ == "TryStar":
            after_body = self._run(st.body, state)
            mid = _merge(state, after_body)
            results = [self._run(st.orelse, after_body)]
            for h in st.handlers:
                results.append(self._run(h.body, self._bind(h, mid)))
            res = _merge(*results)
            return self._run(st.finalbody, res) if st.finalbody else res
        if type(st).__name__ == "Match":
            return _merge(state, *[self._run(c.body, state) for c in st.cases])
        return state

    def _walk(self, body, state, line, narrow):
        """Run `body` until `line`; returns (state, narrowings)."""
        for st in body:
            if st.lineno > line:
                break
            if not _contains(st, line):
                state = self._apply(st, state)
                continue
            # the statement contains the cursor line
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                return self._bind(st, state), narrow
            if isinstance(st, (ast.If, ast.While)):
                state = self._bind(st, state)
                if st.body and st.body[0].lineno <= line and (
                        not st.orelse or line < st.orelse[0].lineno):
                    if isinstance(st, ast.While):
                        state = _merge(state, self._run(st.body, state))
                    return self._walk(st.body, state, line, narrow + _narrowings(st.test, True))
                if st.orelse and line >= st.orelse[0].lineno:
                    return self._walk(st.orelse, state, line,
                                      narrow + _narrowings(st.test, False))
                return state, narrow
            if isinstance(st, (ast.For, ast.AsyncFor)):
                state = self._bind(st, state)
                if st.orelse and line >= st.orelse[0].lineno:
                    s = _merge(state, self._run(st.body, state))
                    return self._walk(st.orelse, s, line, narrow)
                if st.body and st.body[0].lineno <= line:
                    state = _merge(state, self._run(st.body, state))
                    return self._walk(st.body, state, line, narrow)
                return state, narrow
            if isinstance(st, (ast.With, ast.AsyncWith)):
                state = self._bind(st, state)
                return self._walk(st.body, state, line, narrow)
            if isinstance(st, ast.Try) or type(st).__name__ == "TryStar":
                for h in st.handlers:
                    if _contains(h, line):
                        mid = _merge(state, self._run(st.body, state))
                        return self._walk(h.body, self._bind(h, mid), line, narrow)
                if st.finalbody and line >= st.finalbody[0].lineno:
                    return self._walk(st.finalbody, _merge(state, self._run(st.body, state)), line, narrow)
                if st.orelse and line >= st.orelse[0].lineno:
                    return self._walk(st.orelse, self._run(st.body, state), line, narrow)
                return self._walk(st.body, state, line, narrow)
            if type(st).__name__ == "Match":
                for c in st.cases:
                    if c.body and c.body[0].lineno <= line <= (c.body[-1].end_lineno or line):
                        return self._walk(c.body, state, line, narrow)
                return state, narrow
            return state, narrow
        return state, narrow

    def flow(self, line):
        """(name -> reaching definitions, narrowings) at `line` in this scope."""
        if line not in self._flow_cache:
            self.definitions()
            if line == INF:
                body = self.node.body if isinstance(self.node.body, list) else []
                state = {}
                for d in self.definitions():
                    if d.kind == "param":
                        state[d.name] = [d]
                res = (self._run(body, state), [])
            else:
                state = {}
                for d in self.definitions():
                    if d.kind == "param":
                        state[d.name] = [d]
                body = self.node.body if isinstance(self.node.body, list) else []
                res = self._walk(body, state, line, [])
            self._flow_cache[line] = res
        return self._flow_cache[line]

    def final_defs(self, name):
        return self.flow(INF)[0].get(name, [])

    def chain(self):
        """Scopes searched for name lookup, innermost first."""
        out = [self]
        s = self.parent
        while s is not None:
            if not isinstance(s.node, ast.ClassDef):
                out.append(s)
            s = s.parent
        return out

    def lookup_defs(self, name, line):
        crossed_function = False
        for s in self.chain():
            state, _ = s.flow(INF if crossed_function else line)
            defs = state.get(name)
            if defs:
                return defs
            if isinstance(s.node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                crossed_function = True
        return []

    def lookup(self, name, line, depth=0):
        defs = self.lookup_defs(name, line)
        if defs:
            value = make_union([d.value(depth) for d in defs]) or UNKNOWN
        elif name in BUILTIN_NAMES:
            value = RuntimeValue(getattr(builtins, name))
        else:
            value = None
        _, narrow = self.flow(line)
        for nname, kind, expr in narrow:
            if nname != name:
                continue
            if kind == "isinstance":
                value = instantiate(infer_classinfo(expr, self, line, depth + 1)) or value
            elif kind == "none":
                value = NONE_VALUE
            elif kind == "notnone":
                value = make_union([v for v in flatten(value) if v.key() != NONE_VALUE.key()])
        return value


BUILTIN_NAMES = [n for n in dir(builtins) if n not in ("True", "False", "None")]


# --------------------------------------------------------------------------- inference

_LITERAL_TYPES = {
    ast.List: list, ast.ListComp: list,
    ast.Dict: dict, ast.DictComp: dict,
    ast.Set: set, ast.SetComp: set,
    ast.Tuple: tuple, ast.JoinedStr: str,
    ast.GeneratorExp: type(x for x in ()),
}


def infer(expr, scope, line, depth=0):
    if depth > MAX_DEPTH or expr is None:
        return None
    if isinstance(expr, ast.Constant):
        return RuntimeValue.of_type(type(expr.value))
    for k, t in _LITERAL_TYPES.items():
        if isinstance(expr, k):
            return RuntimeValue.of_type(t)
    if isinstance(expr, ast.Name):
        return scope.lookup(expr.id, line, depth + 1)
    if isinstance(expr, ast.Attribute):
        base = infer(expr.value, scope, line, depth + 1)
        if base is None or base is UNKNOWN:
            return None
        return base.get_attr(expr.attr)
    if isinstance(expr, ast.Call):
        f = infer(expr.func, scope, line, depth + 1)
        if f is None:
            return None
        return f.call(depth + 1)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Mod) and isinstance(
            expr.left, ast.Constant) and isinstance(expr.left.value, str):
        return RuntimeValue.of_type(str)
    if isinstance(expr, ast.Compare):
        return RuntimeValue.of_type(bool)
    if isinstance(expr, ast.Lambda):
        return RuntimeValue(lambda: None)
    if isinstance(expr, ast.IfExp):
        return make_union([infer(expr.body, scope, line, depth + 1),
                           infer(expr.orelse, scope, line, depth + 1)])
    if isinstance(expr, ast.BoolOp):
        return make_union([infer(v, scope, line, depth + 1) for v in expr.values])
    if type(expr).__name__ == "NamedExpr":
        return infer(expr.value, scope, line, depth + 1)
    if isinstance(expr, ast.Await):
        return None
    return None


def instantiate(value):
    """Turn class values into instances of those classes."""
    out = []
    for v in flatten(value):
        if isinstance(v, LocalClass):
            out.append(LocalInstance(v))
        elif isinstance(v, RuntimeValue) and v.kind == "class":
            out.append(RuntimeValue.of_type(v.obj))
    return make_union(out)


def infer_classinfo(expr, scope, line, depth=0):
    if isinstance(expr, ast.Tuple):
        return make_union([infer_classinfo(e, scope, line, depth + 1) for e in expr.elts])
    return infer(expr, scope, line, depth)


def infer_annotation(expr, scope, line, depth=0):
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        try:
            expr = ast.parse(expr.value.strip(), mode="eval").body
        except SyntaxError:
            return None
    if isinstance(expr, ast.Constant) and expr.value is None:
        return RuntimeValue(type(None))
    if isinstance(expr, ast.Tuple):
        return make_union([infer_annotation(e, scope, line, depth + 1) for e in expr.elts])
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitOr):
        return make_union([infer_annotation(expr.left, scope, line, depth + 1),
                           infer_annotation(expr.right, scope, line, depth + 1)])
    if isinstance(expr, ast.Subscript):
        base = expr.value
        bname = base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", None)
        sl = expr.slice
        if type(sl).__name__ == "Index":
            sl = sl.value
        if bname == "Optional":
            return make_union([infer_annotation(sl, scope, line, depth + 1),
                               RuntimeValue(type(None))])
        if bname == "Union":
            elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
            return make_union([infer_annotation(e, scope, line, depth + 1) for e in elts])
        return infer(base, scope, line, depth + 1)
    return infer(expr, scope, line, depth)


# --------------------------------------------------------------------------- analysis


class Analysis:
    def __init__(self, path, tree, module_cache=None, lines=None, root=None):
        self.path = path
        self.lines = lines or []
        self.dir = os.path.dirname(os.path.abspath(path))
        self.root = os.path.abspath(root or PROJECT_ROOT or self.dir)
        self.tree = tree
        self.module_scope = Scope(tree, None, self)
        self.module_cache = module_cache if module_cache is not None else {}
        self.is_package = os.path.basename(path) == "__init__.py"

    # -- module resolution
    @staticmethod
    def _find_in_dir(d, part):
        """Path of module `part` inside directory `d` (file, package init or namespace dir)."""
        if not part.isidentifier():
            return None
        pkg_init = os.path.join(d, part, "__init__.py")
        if os.path.isfile(pkg_init):
            return pkg_init
        modfile = os.path.join(d, part + ".py")
        if os.path.isfile(modfile):
            return modfile
        nsdir = os.path.join(d, part)
        if os.path.isdir(nsdir):
            return nsdir
        return None

    def _local_module(self, base_dir, dotted):
        d = base_dir
        found = None
        for part in dotted.split("."):
            if found is not None and not os.path.isdir(d):
                return None
            found = self._find_in_dir(d, part)
            if found is None:
                return None
            d = os.path.dirname(found) if found.endswith("__init__.py") else found
        return found

    def _load_local(self, path):
        path = os.path.abspath(path)
        if path in self.module_cache:
            return self.module_cache[path]
        if os.path.isdir(path):
            mod = NamespaceModule(path, self)
            self.module_cache[path] = mod
            return mod
        try:
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
        except (OSError, UnicodeDecodeError):
            self.module_cache[path] = None
            return None
        mod = LocalModule(None)
        self.module_cache[path] = mod
        if src.startswith("\ufeff"):
            src = src[1:]
        lines = src.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        tree = tolerant_parse(lines)
        mod.analysis = Analysis(path, tree, self.module_cache, lines, root=self.root)
        return mod

    def load_from_dir(self, d, name):
        p = self._find_in_dir(d, name)
        return self._load_local(p) if p else None

    def _within_root(self, path):
        root = self.root
        return path == root or path.startswith(root.rstrip(os.sep) + os.sep)

    def relative_base(self, level):
        base = self.dir
        for _ in range(level - 1):
            base = os.path.dirname(base)
        return base if self._within_root(base) else None

    def resolve_module(self, dotted, level=0):
        if level:
            base = self.relative_base(level)
            if base is None:
                return None
            if not dotted:
                init = os.path.join(base, "__init__.py")
                if os.path.isfile(init):
                    return self._load_local(init)
                return self._load_local(base) if os.path.isdir(base) else None
            p = self._local_module(base, dotted)
            return self._load_local(p) if p else None
        if not dotted:
            return None
        p = self._local_module(self.root, dotted)
        if p:
            return self._load_local(p)
        if dotted.split(".")[0] not in stdlib_names():
            return None
        key = ("runtime", dotted)
        if key in self.module_cache:
            return self.module_cache[key]
        val = None
        try:
            with _quiet():
                mod = importlib.import_module(dotted)
            val = RuntimeValue(mod)
        except BaseException:
            val = None
        self.module_cache[key] = val
        return val

    def resolve_submodule(self, name):
        if not self.is_package:
            return None
        return self.load_from_dir(self.dir, name)

    def resolve_from(self, module, level, name):
        mod = self.resolve_module(module, level)
        if mod is not None:
            v = mod.get_attr(name)
            if v is not None:
                return v
        if level:
            dotted = (module + "." + name) if module else name
            return self.resolve_module(dotted, level)
        if module:
            return self.resolve_module(module + "." + name)
        return None

    # -- cursor scope
    def scope_at(self, line):
        scope = self.module_scope
        body = self.tree.body
        while True:
            found = None
            for st in _walk_compound(body):
                if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if st.body and st.body[0].lineno <= line <= (st.end_lineno or st.lineno):
                        found = st
                    elif st.lineno == line and st.body and st.body[0].lineno == line:
                        found = st
            if found is None:
                return scope
            scope = Scope(found, scope, self)
            body = found.body


def _walk_compound(body):
    """Yield statements of a body, descending into compound (non-scope) statements."""
    for st in body:
        yield st
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for field in ("body", "orelse", "finalbody"):
            sub = getattr(st, field, None)
            if isinstance(sub, list) and sub and isinstance(sub[0], ast.stmt):
                yield from _walk_compound(sub)
        for h in getattr(st, "handlers", []) or []:
            yield from _walk_compound(h.body)
        for c in getattr(st, "cases", []) or []:
            yield from _walk_compound(c.body)


# --------------------------------------------------------------------------- cursor context


def _is_ident_char(c):
    return c == "_" or c.isalnum()


def _skip_string_back(s, i):
    """s[i] is a closing quote; return index of the opening quote, or None."""
    q = s[i]
    if i >= 2 and s[i - 2:i + 1] == q * 3:
        j = s.rfind(q * 3, 0, i - 2)
        return j if j >= 0 else None
    j = i - 1
    while j >= 0:
        if s[j] == q and (j == 0 or s[j - 1] != "\\"):
            return j
        if s[j] == "\n":
            return None
        j -= 1
    return None


def _match_bracket_back(s, i):
    pairs = {")": "(", "]": "[", "}": "{"}
    stack = []
    j = i
    while j >= 0:
        c = s[j]
        if c in "'\"":
            k = _skip_string_back(s, j)
            if k is None:
                return None
            j = k - 1
            continue
        if c in pairs:
            stack.append(pairs[c])
        elif c in "([{":
            if not stack or stack.pop() != c:
                return None
            if not stack:
                return j
        j -= 1
    return None


def extract_receiver(s):
    """Extract the expression text ending at the end of s (just before a '.')."""
    i = len(s)
    while i > 0:
        c = s[i - 1]
        if c in ")]}":
            j = _match_bracket_back(s, i - 1)
            if j is None:
                return None
            i = j
            if i > 0 and (_is_ident_char(s[i - 1]) or s[i - 1] in ")]'\""):
                continue
            break
        elif c in "'\"":
            j = _skip_string_back(s, i - 1)
            if j is None:
                return None
            i = j
            while i > 0 and s[i - 1] in "rRbBuUfF":
                i -= 1
            break
        elif _is_ident_char(c):
            while i > 0 and _is_ident_char(s[i - 1]):
                i -= 1
            if i > 0 and s[i - 1] == ".":
                i -= 1
                continue
            break
        else:
            break
    text = s[i:].strip()
    return text or None


# --------------------------------------------------------------------------- matching & output


def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    n, p = name.lower(), prefix.lower()
    if not fuzzy:
        return n.startswith(p)
    it = iter(n)
    return all(ch in it for ch in p)


def sort_key(entry):
    name, typ = entry["name"], entry["type"]
    if typ == "keyword":
        group = 3
    elif name.startswith("__") and name.endswith("__"):
        group = 2
    elif name.startswith("_"):
        group = 1
    else:
        group = 0
    return (group, name.lower(), name)


def make_entry(name, prefix, typ, desc):
    return {"name": name, "complete": name[len(prefix):], "type": typ, "description": desc}


_FROM_NAMES_RE = re.compile(r"^\s*from\s+(\.*)\s*([\w.]*?)\s*(?<=\s)import\s+(\(?)(.*)$", re.S)
_FROM_MODULE_RE = re.compile(r"^\s*from\s+(\.*)([\w.]*)$")
_IMPORT_RE = re.compile(r"^\s*import\s+(.*)$")
_NAME_LIST_RE = re.compile(r"^\s*(?:\w+(?:\s+as\s+\w+)?\s*,\s*)*(\w*)$")
_MODULE_LIST_RE = re.compile(r"^(?:[\w.]+(?:\s+as\s+\w+)?\s*,\s*)*([\w.]*)$")
_ALIAS_TAIL_RE = re.compile(r"\bas\s+\w*$")


def _import_context(lines, line, before):
    """Classify an import statement ending at the cursor.

    Returns None (not an import context), ("none",), ("modules", level, parent_parts)
    or ("names", level, module).
    """
    for i in range(line - 1, max(-1, line - 1 - 50), -1):
        text = "\n".join(lines[i:line - 1] + [before]).replace("\\\n", " ")
        multiline = "\n" in text
        m = _FROM_NAMES_RE.match(text)
        if m:
            level, module, paren, rest = len(m.group(1)), m.group(2), m.group(3), m.group(4)
            if multiline and not paren:
                continue
            if paren and ")" in rest:
                return None
            if _ALIAS_TAIL_RE.search(rest):
                return ("none",)
            if not _NAME_LIST_RE.match(rest):
                return None
            if not module and not level:
                return None
            return ("names", level, module)
        if multiline:
            continue
        m = _FROM_MODULE_RE.match(text)
        if m:
            parts = m.group(2).split(".")
            return ("modules", len(m.group(1)), parts[:-1])
        m = _IMPORT_RE.match(text)
        if m:
            rest = m.group(1)
            if _ALIAS_TAIL_RE.search(rest):
                return ("none",)
            mm = _MODULE_LIST_RE.match(rest)
            if not mm:
                return None
            return ("modules", 0, mm.group(1).split(".")[:-1])
        # maybe a continuation line of a parenthesized `from X import (...)`
        if i < line - 1 and lines[i].strip() and not re.match(r"^[\w\s,]*$", lines[i]):
            return None
    return None


def _module_entry(name, prefix):
    return make_entry(name, prefix, "module", "module " + name)


def _submodule_names(value):
    out = []
    for v in flatten(value):
        if isinstance(v, (LocalModule, NamespaceModule)):
            out.extend(v.submodule_names())
        elif isinstance(v, RuntimeValue) and v.kind == "module":
            out.extend(runtime_submodule_names(v))
            # module-valued attributes such as `os.path`
            for n, obj in list(vars(v.obj).items()):
                if inspect.ismodule(obj) and not n.startswith("_") and n not in out:
                    out.append(n)
    return out


def import_completions(ctx, analysis, prefix, fuzzy):
    if ctx[0] == "none":
        return []
    results, seen = [], set()

    def add(n, entry_fn):
        if n in seen or not matches(n, prefix, fuzzy):
            return
        seen.add(n)
        results.append(entry_fn(n))

    if ctx[0] == "modules":
        _, level, parent = ctx
        if parent:
            mod = analysis.resolve_module(".".join(parent), level)
            names = _submodule_names(mod) if mod is not None else []
        elif level:
            base = analysis.relative_base(level)
            names = list_modules(base) if base else []
        else:
            names = list_modules(analysis.root) + sorted(stdlib_names())
        for n in names:
            add(n, lambda n: _module_entry(n, prefix))
        results.sort(key=sort_key)
        return results

    _, level, module = ctx
    mod = analysis.resolve_module(module or None, level)
    if mod is None:
        return []
    names = []
    for v in flatten(mod):
        if isinstance(v, LocalModule):
            all_ = v.all_names()
            if all_ is not None:
                names.extend(all_)
            elif prefix.startswith("_"):
                names.extend(v.attr_names())
            else:
                names.extend(v.public_names())
        else:
            names.extend(n for n in star_names(v) if prefix.startswith("_") or not n.startswith("_"))
    subs = set(_submodule_names(mod))

    def entry(n):
        val = primary(mod.get_attr(n))
        if (val is None or val is UNKNOWN) and n in subs:
            return _module_entry(n, prefix)
        if val is None or val is UNKNOWN or val.kind == "statement":
            return make_entry(n, prefix, "statement", "statement")
        return make_entry(n, prefix, val.kind, val.description(n))

    for n in names:
        add(n, entry)
    for n in sorted(subs):
        add(n, entry)
    results.sort(key=sort_key)
    return results


def complete(source, line, col, path, fuzzy=False):
    text = source.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if line < 1 or line > len(lines):
        raise SithError("line %d out of range (file has %d lines)" % (line, len(lines)))
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise SithError("column %d out of range (line has %d characters)" % (col, len(cur)))

    before = cur[:col]
    start = col
    while start > 0 and _is_ident_char(before[start - 1]):
        start -= 1
    prefix = before[start:]
    if prefix and prefix[0].isdigit():
        return []

    ctx = _import_context(lines, line, before)
    if ctx is not None:
        return import_completions(ctx, Analysis(path, ast.parse(""), lines=lines), prefix, fuzzy)

    # Determine attribute context
    k = start
    while k > 0 and before[k - 1] in " \t":
        k -= 1
    is_attr = k > 0 and before[k - 1] == "."
    receiver_text = None
    if is_attr:
        full_before = "\n".join(lines[: line - 1] + [before[: k - 1]])
        receiver_text = extract_receiver(full_before)

    # Build parseable source: truncate the cursor line at the cursor.
    parse_lines = list(lines)
    if not before.strip():
        parse_lines[line - 1] = before + "pass"
    elif is_attr:
        parse_lines[line - 1] = _indent_of(before) + "pass"
    else:
        parse_lines[line - 1] = before
    tree = tolerant_parse(parse_lines)
    analysis = Analysis(path, tree, lines=parse_lines)
    scope = analysis.scope_at(line)

    results = []
    if is_attr:
        if receiver_text is None:
            return []
        try:
            expr = ast.parse(receiver_text, mode="eval").body
        except SyntaxError:
            return []
        value = infer(expr, scope, line)
        if value is None or value is UNKNOWN:
            return []
        names = value.attr_names()
        if value.kind == "module":
            names = [n for n in names if not n.startswith("_")]
        seen = set()
        for n in names:
            if n in seen or not matches(n, prefix, fuzzy):
                continue
            seen.add(n)
            v = primary(value.get_attr(n))
            if v is None or v is UNKNOWN or v.kind == "statement":
                typ, desc = "statement", "statement"
            else:
                typ, desc = v.kind, v.description(n)
            results.append(make_entry(n, prefix, typ, desc))
    else:
        seen = set()
        for s in scope.chain():
            for n, d in s.definitions_dict(line).items():
                if n in seen:
                    continue
                seen.add(n)
                if not matches(n, prefix, fuzzy):
                    continue
                typ, desc = d.completion_info()
                results.append(make_entry(n, prefix, typ, desc))
        for n in BUILTIN_NAMES:
            if n in seen or not matches(n, prefix, fuzzy):
                continue
            seen.add(n)
            v = RuntimeValue(getattr(builtins, n))
            results.append(make_entry(n, prefix, v.kind, v.description(n)))
        for kw in keyword.kwlist:
            if kw in seen or not matches(kw, prefix, fuzzy):
                continue
            results.append(make_entry(kw, prefix, "keyword", kw))

    results.sort(key=sort_key)
    return results


# --------------------------------------------------------------------------- definitions output

PROJECT_ROOT = None


def _rel_path(path, root):
    return os.path.relpath(os.path.abspath(path), root).replace(os.sep, "/")


def module_path_of(an):
    return _rel_path(an.path, an.root)


def _dotted_from_rel(p):
    if p.endswith(".py"):
        p = p[:-3]
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if parts and parts[-1] == "__init__" and len(parts) > 1:
        parts = parts[:-1]
    return ".".join(parts)


def module_name_of(an):
    return _dotted_from_rel(module_path_of(an))


def _char_col(an, lineno, bcol):
    if 1 <= lineno <= len(an.lines):
        return len(an.lines[lineno - 1].encode("utf-8")[:bcol].decode("utf-8", errors="ignore"))
    return bcol


def _qual(scope):
    names = []
    s = scope
    while s is not None:
        if isinstance(s.node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append(s.node.name)
        s = s.parent
    return list(reversed(names))


def _full_name(an, scope, name):
    return ".".join([module_name_of(an)] + _qual(scope) + [name])


def _scope_def_pos(an, node):
    """(line, col) of the name of a def/class node."""
    line = node.lineno
    col = _char_col(an, line, node.col_offset)
    if 1 <= line <= len(an.lines):
        m = re.compile(r"\b(?:def|class)\s+(%s)\b" % re.escape(node.name)).search(
            an.lines[line - 1], col)
        if m:
            return line, m.start(1)
    return line, col


def _offset_to_pos(start_line, text, off):
    n = text.count("\n", 0, off)
    return start_line + n, off - (text.rfind("\n", 0, off) + 1)


def _stmt_source(an, st):
    lines = an.lines[st.lineno - 1:(st.end_lineno or st.lineno)]
    if not lines:
        return "", 0
    return "\n".join(lines), _char_col(an, st.lineno, st.col_offset)


def _import_positions(an, st):
    """alias -> (line, col, length) of the bound name in an import statement."""
    text, pos = _stmt_source(an, st)
    out = {}
    m = re.compile(r"\bimport\b").search(text, pos)
    if not m:
        return out
    pos = m.end()
    for a in st.names:
        if a.name == "*":
            continue
        pat = r"\b" + r"\s*\.\s*".join(re.escape(p) for p in a.name.split("."))
        m = re.compile(pat).search(text, pos)
        if not m:
            break
        start, pos = m.start(), m.end()
        length = len(a.name.split(".")[0])
        if a.asname:
            m2 = re.compile(r"\bas\s+(%s)\b" % re.escape(a.asname)).search(text, pos)
            if not m2:
                break
            start, pos, length = m2.start(1), m2.end(), len(a.asname)
        line, col = _offset_to_pos(st.lineno, text, start)
        out[id(a)] = (line, col, length)
    return out


def _stmt_text(an, st):
    if isinstance(st, ast.ExceptHandler) or isinstance(st, (
            ast.For, ast.AsyncFor, ast.With, ast.AsyncWith, ast.If, ast.While)):
        line = an.lines[st.lineno - 1] if 1 <= st.lineno <= len(an.lines) else ""
        text = line[_char_col(an, st.lineno, st.col_offset):]
    else:
        text, start = _stmt_source(an, st)
        end_line = st.end_lineno or st.lineno
        if st.end_col_offset is not None and 1 <= end_line <= len(an.lines):
            last = an.lines[end_line - 1]
            end_col = _char_col(an, end_line, st.end_col_offset)
            cut = len(text) - len(last) + end_col
            text = text[:cut]
        text = text[start:]
    text = re.sub(r"#[^\n]*(\n|$)", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _mk(name, typ, full, path, line, col, desc, doc):
    return {"name": name, "type": typ, "full_name": full, "module_path": path,
            "line": line, "column": col, "description": desc, "docstring": doc or ""}


def _docstring(node):
    try:
        return ast.get_docstring(node) or ""
    except TypeError:
        return ""


def _rt_full_name(obj):
    if inspect.ismodule(obj):
        return obj.__name__
    mod = getattr(obj, "__module__", None)
    if not isinstance(mod, str):
        owner = getattr(obj, "__objclass__", None)
        mod = getattr(owner, "__module__", None) if owner is not None else None
    if not isinstance(mod, str):
        mod = "builtins"
    qual = getattr(obj, "__qualname__", None) or getattr(obj, "__name__", "")
    return mod + "." + qual if qual else mod


def _rt_doc(obj):
    try:
        return inspect.getdoc(obj) or ""
    except Exception:
        return ""


def describe_value(value):
    out = []
    for v in flatten(value):
        if isinstance(v, LocalFunction):
            if isinstance(v.node, ast.Lambda):
                continue
            an = v.scope.analysis
            line, col = _scope_def_pos(an, v.node)
            out.append(_mk(v.node.name, "function", _full_name(an, v.scope, v.node.name),
                           module_path_of(an), line, col,
                           "def %s(%s)" % (v.node.name, ast.unparse(v.node.args)),
                           _docstring(v.node)))
        elif isinstance(v, (LocalClass, LocalInstance)):
            c = v if isinstance(v, LocalClass) else v.cls
            an = c.scope.analysis
            line, col = _scope_def_pos(an, c.node)
            inst = isinstance(v, LocalInstance)
            out.append(_mk(c.name, "instance" if inst else "class",
                           _full_name(an, c.scope, c.name), module_path_of(an), line, col,
                           ("instance of " if inst else "class ") + c.name, _docstring(c.node)))
        elif isinstance(v, LocalModule):
            an = v.analysis
            full = module_name_of(an)
            name = full.split(".")[-1]
            out.append(_mk(name, "module", full, module_path_of(an), 1, 0, "module " + name,
                           _docstring(an.tree)))
        elif isinstance(v, NamespaceModule):
            rel = _rel_path(v.path, v.loader.root)
            full = _dotted_from_rel(rel)
            name = full.split(".")[-1]
            out.append(_mk(name, "module", full, rel, 0, 0, "module " + name, ""))
        elif isinstance(v, RuntimeValue):
            obj = v.obj
            name = getattr(obj, "__name__", None) or type(obj).__name__
            if v.instance:
                desc = "instance of " + name
            elif v.kind == "module":
                desc = "module " + name
            elif v.kind == "class":
                desc = "class " + name
            else:
                try:
                    sig = inspect.signature(obj)
                    params = ", ".join(str(p) for p in sig.parameters.values())
                    desc = "def %s(%s)" % (name, params)
                except (TypeError, ValueError):
                    desc = "def %s(...)" % name
            out.append(_mk(name, v.kind, _rt_full_name(obj), "", 0, 0, desc, _rt_doc(obj)))
    return out


def describe_def(d):
    an = d.scope.analysis
    if d.kind in ("func", "class", "star_member"):
        return describe_value(d.value())
    if d.kind == "param":
        a = d.name_node
        return [_mk(d.name, "param", _full_name(an, d.scope, d.name), module_path_of(an),
                    a.lineno, _char_col(an, a.lineno, a.col_offset), "param " + d.name, "")]
    if d.kind in ("import", "from"):
        pos = _import_positions(an, d.stmt).get(id(d.alias))
        line, col = (pos[0], pos[1]) if pos else (d.stmt.lineno,
                                                   _char_col(an, d.stmt.lineno, d.stmt.col_offset))
        return [_mk(d.name, "module", _full_name(an, d.scope, d.name), module_path_of(an),
                    line, col, _stmt_text(an, d.stmt), "")]
    if d.kind == "assign":
        st = d.stmt
        if d.name_node is not None:
            line = d.name_node.lineno
            col = _char_col(an, line, d.name_node.col_offset)
        else:
            line = st.lineno
            col = _char_col(an, line, st.col_offset)
            if 1 <= line <= len(an.lines):
                m = re.compile(r"\bas\s+(%s)\b" % re.escape(d.name)).search(an.lines[line - 1], col)
                if m:
                    col = m.start(1)
        return [_mk(d.name, "statement", _full_name(an, d.scope, d.name), module_path_of(an),
                    line, col, _stmt_text(an, st), "")]
    return []


def _follow_module_attr(mod, name, visited):
    """Final definitions of `name` inside module value(s) `mod`; [] if unresolvable."""
    out = []
    for v in flatten(mod):
        if isinstance(v, LocalModule):
            defs = v.analysis.module_scope.final_defs(name)
            if defs:
                for d in defs:
                    out.extend(follow_def(d, visited))
            else:
                out.extend(describe_value(v.analysis.resolve_submodule(name)))
        elif isinstance(v, NamespaceModule):
            out.extend(describe_value(v.get_attr(name)))
    return out


def follow_def(d, visited=None):
    """Follow an import chain from definition `d` to the final definition(s).

    Non-import definitions describe themselves; unresolvable imports give [].
    """
    visited = visited if visited is not None else set()
    if id(d) in visited:
        return []
    visited.add(id(d))
    if d.kind == "import":
        mods = [v for v in flatten(d.value())
                if isinstance(v, (LocalModule, NamespaceModule))]
        return describe_value(make_union(mods)) if mods else []
    if d.kind == "from":
        an = d.scope.analysis
        mod = an.resolve_module(d.node.module, d.node.level)
        out = _follow_module_attr(mod, d.alias.name, visited) if mod is not None else []
        if not out and mod is None:
            # `from pkg import submodule` where pkg itself cannot be loaded as a module
            dotted = ((d.node.module + ".") if d.node.module else "") + d.alias.name
            sub = an.resolve_module(dotted, d.node.level) if (d.node.module or d.node.level) else None
            if isinstance(sub, (LocalModule, NamespaceModule)):
                out = describe_value(sub)
        return out
    if d.kind == "star_member":
        return _follow_module_attr(d.star_module, d.name, visited)
    return describe_def(d)


def describe_def_follow(d):
    return follow_def(d, set()) or describe_def(d)


def _attr_goto(value, attr, follow=False):
    out = []
    for v in flatten(value):
        if isinstance(v, LocalModule):
            defs = v.analysis.module_scope.final_defs(attr)
            if defs:
                for d in defs:
                    out.extend(describe_def_follow(d) if follow else describe_def(d))
            else:
                out.extend(describe_value(v.analysis.resolve_submodule(attr)))
        elif isinstance(v, NamespaceModule):
            out.extend(describe_value(v.get_attr(attr)))
        elif isinstance(v, (LocalClass, LocalInstance)):
            cls = v if isinstance(v, LocalClass) else v.cls
            defs = cls.attr_definitions(attr)
            if defs:
                for d in defs:
                    out.extend(describe_def(d))
                continue
            sa = v.self_attrs().get(attr) if isinstance(v, LocalInstance) else None
            if sa:
                for _val, _scope, _line, t, st, c in sa:
                    an = c.scope.analysis
                    line = t.end_lineno
                    col = _char_col(an, line, t.end_col_offset) - len(attr)
                    out.append(_mk(attr, "statement", _full_name(an, c.body_scope, attr),
                                   module_path_of(an), line, col, _stmt_text(an, st), ""))
                continue
            out.extend(describe_value(v.get_attr(attr)))
        else:
            out.extend(describe_value(v.get_attr(attr)))
    return out


def _all_scopes(an):
    out = [an.module_scope]
    i = 0
    while i < len(out):
        s = out[i]
        i += 1
        body = s.node.body if isinstance(s.node.body, list) else []
        for st in _walk_compound(body):
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                out.append(Scope(st, s, an))
    return out


def _find_def(an, node):
    for s in _all_scopes(an):
        for d in s.definitions():
            if d.name_node is node or d.alias is node or (
                    d.kind in ("func", "class") and d.node is node):
                return d
    return None


def _cursor_target(an, tree, line, col):
    """Find the AST node whose identifier contains the cursor."""
    strict, loose = [], []

    def consider(node, l, start, length):
        if l != line:
            return
        end = start + length
        if start <= col < end:
            strict.append(node)
        elif col == end:
            loose.append(node)

    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            consider(node, node.lineno, _char_col(an, node.lineno, node.col_offset), len(node.id))
        elif isinstance(node, ast.Attribute) and node.end_lineno is not None:
            end = _char_col(an, node.end_lineno, node.end_col_offset)
            consider(node, node.end_lineno, end - len(node.attr), len(node.attr))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            l, c = _scope_def_pos(an, node)
            consider(node, l, c, len(node.name))
        elif isinstance(node, ast.arg):
            consider(node, node.lineno, _char_col(an, node.lineno, node.col_offset), len(node.arg))
        elif isinstance(node, (ast.Import, ast.ImportFrom)) and _contains(node, line):
            pos = _import_positions(an, node)
            for a in node.names:
                if id(a) in pos:
                    consider(a, *pos[id(a)])
    if strict:
        return strict[0]
    if loose:
        return loose[0]
    return None


def navigate(cmd, source, line, col, path, follow=False):
    text = source.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if line < 1 or line > len(lines):
        raise SithError("line %d out of range (file has %d lines)" % (line, len(lines)))
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise SithError("column %d out of range (line has %d characters)" % (col, len(cur)))
    tree = tolerant_parse(lines)
    an = Analysis(path, tree, lines=lines)
    node = _cursor_target(an, tree, line, col)
    if node is None:
        s = e = col
        while s > 0 and _is_ident_char(cur[s - 1]):
            s -= 1
        while e < len(cur) and _is_ident_char(cur[e]):
            e += 1
        word = cur[s:e]
        if not word or word[0].isdigit() or keyword.iskeyword(word):
            raise SithError("no name at line %d, column %d" % (line, col))
        node = ast.Name(id=word, ctx=ast.Load())
    scope = an.scope_at(line)

    out = []
    d = None
    if not isinstance(node, (ast.Name, ast.Attribute)) or isinstance(node.ctx, ast.Store):
        d = _find_def(an, node) if hasattr(node, "lineno") or isinstance(node, ast.alias) else None
    if d is not None:
        if cmd == "goto":
            out = describe_def_follow(d) if follow else describe_def(d)
        else:
            out = describe_value(d.value())
    elif isinstance(node, ast.Attribute):
        if cmd == "goto":
            out = _attr_goto(infer(node.value, scope, line), node.attr, follow)
        else:
            out = describe_value(infer(node, scope, line))
    else:
        name = getattr(node, "id", None) or getattr(node, "name", None) or getattr(node, "arg", None)
        if name and cmd == "goto":
            defs = scope.lookup_defs(name, line)
            if defs:
                for dd in defs:
                    out.extend(describe_def_follow(dd) if follow else describe_def(dd))
            elif name in BUILTIN_NAMES:
                out = describe_value(RuntimeValue(getattr(builtins, name)))
        elif name:
            out = describe_value(scope.lookup(name, line))

    seen, result = set(), []
    for item in out:
        k = json.dumps(item, sort_keys=True)
        if k not in seen:
            seen.add(k)
            result.append(item)
    result.sort(key=lambda x: (x["module_path"], x["line"], x["column"]))
    return result


# --------------------------------------------------------------------------- CLI

USAGE = ("usage: python sith.py complete <file> <line> <col> [--fuzzy]\n"
         "       python sith.py infer <file> <line> <col>\n"
         "       python sith.py goto <file> <line> <col> [--follow-imports]\n"
         "  (all commands accept --project <dir>)")


def _read_source(path):
    if not os.path.exists(path):
        raise SithError("file not found: %s" % path)
    if not os.path.isfile(path):
        raise SithError("not a regular file: %s" % path)
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        raise SithError("cannot read %s: %s" % (path, exc))
    try:
        source = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SithError("file is not valid UTF-8: %s" % path)
    if source.startswith("\ufeff"):
        source = source[1:]
    return source


def main(argv):
    global PROJECT_ROOT
    args = list(argv)
    fuzzy = False
    if "--fuzzy" in args:
        fuzzy = True
        args = [a for a in args if a != "--fuzzy"]
    follow = False
    if "--follow-imports" in args:
        follow = True
        args = [a for a in args if a != "--follow-imports"]
    if "--project" in args:
        i = args.index("--project")
        if i + 1 >= len(args):
            raise SithError(USAGE)
        PROJECT_ROOT = os.path.abspath(args[i + 1])
        del args[i:i + 2]
        if not os.path.isdir(PROJECT_ROOT):
            raise SithError("project directory not found: %s" % PROJECT_ROOT)
    if len(args) != 4 or args[0] not in ("complete", "infer", "goto"):
        raise SithError(USAGE)
    cmd, path, line_s, col_s = args
    if fuzzy and cmd != "complete":
        raise SithError(USAGE)
    if follow and cmd != "goto":
        raise SithError(USAGE)
    try:
        line, col = int(line_s), int(col_s)
    except ValueError:
        raise SithError("line and column must be integers")
    source = _read_source(path)
    if PROJECT_ROOT is None:
        PROJECT_ROOT = os.path.dirname(os.path.abspath(path))
    if cmd == "complete":
        payload = {"completions": complete(source, line, col, path, fuzzy)}
    else:
        payload = {"definitions": navigate(cmd, source, line, col, path, follow)}
    sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
    try:
        sys.exit(main(sys.argv[1:]))
    except SithError as exc:
        sys.stderr.write("error: %s\n" % exc)
        sys.exit(1)
