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


DEFAULT_SETTINGS = {"case_insensitive": True, "dynamic_params": True,
                    "smart_sys_path": True, "add_bracket": False}
SETTINGS = dict(DEFAULT_SETTINGS)
# Explicit import search path (None: derive from the analysis root).
SEARCH_PATHS = None
# Interpreter-mode namespaces: list of {name: {"type": ..., ...}} dicts.
NAMESPACES = []


def search_paths(root):
    if SEARCH_PATHS is not None:
        return SEARCH_PATHS
    return [root]


def namespace_lookup(name):
    """First namespace entry for `name` (first match wins), or None."""
    for ns in NAMESPACES:
        if name in ns:
            return ns[name]
    return None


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

    def call(self, depth=0, args=None):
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

    def call(self, depth=0, args=None):
        return make_union([v.call(depth, args) for v in self.values])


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

    def call(self, depth=0, args=None):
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

    def is_method(self):
        """True when defined in a class body and not a staticmethod."""
        if isinstance(self.node, ast.Lambda) or not isinstance(self.scope.node, ast.ClassDef):
            return False
        return "staticmethod" not in _decorator_names(self.node)

    def _annotated_return(self, depth=0):
        if self.node.__dict__.get("_sith_ret_cache", None) is not None:
            return self.node._sith_ret_cache or None
        res = None
        if not isinstance(self.node, ast.Lambda) and self.node.returns is not None:
            try:
                res = instantiate(infer_annotation(self.node.returns, self.scope, INF, depth + 1))
            except RecursionError:
                res = None
        self.node._sith_ret_cache = res if res is not None else False
        return res

    def bind_args(self, args, depth=0):
        """Map parameter name -> inferred argument value for a call site."""
        call, cscope, line = args
        a = self.node.args
        pos = list(a.posonlyargs + a.args)
        if self.is_method() and pos:
            pos = pos[1:]
        out = {}
        for p, arg in zip(pos, call.args):
            if isinstance(arg, ast.Starred):
                break
            out[p.arg] = arg
        names = {p.arg for p in pos} | {p.arg for p in a.kwonlyargs}
        for kw in call.keywords:
            if kw.arg and kw.arg in names:
                out[kw.arg] = kw.value
        vals = {}
        for name, expr in out.items():
            v = infer(expr, cscope, line, depth + 1)
            if v is not None and v is not UNKNOWN:
                vals[name] = v
        return vals

    def _infer_body(self, depth, overrides=None):
        returns, has_yield = _collect_returns(self.node)
        if has_yield:
            gen = type(x for x in ())
            return RuntimeValue.of_type(gen)
        if not returns:
            return NONE_VALUE
        fscope = Scope(self.node, self.scope, self.scope.analysis)
        fscope.param_overrides = overrides or {}
        vals = []
        for r in returns:
            if r.value is None:
                vals.append(NONE_VALUE)
            else:
                vals.append(infer(r.value, fscope, r.lineno, depth + 1))
        return make_union(vals) or UNKNOWN

    def call(self, depth=0, args=None):
        if isinstance(self.node, ast.Lambda) or depth > MAX_DEPTH:
            return UNKNOWN
        ann = self._annotated_return(depth)
        if ann is not None:
            return ann
        if args is not None and not self._calling:
            try:
                overrides = self.bind_args(args, depth)
            except RecursionError:
                overrides = {}
            if overrides:
                self._calling = True
                try:
                    return self._infer_body(depth, overrides)
                finally:
                    self._calling = False
        if self._result is not None:
            return self._result
        if self._calling:
            return UNKNOWN
        self._calling = True
        try:
            result = self._infer_body(depth)
        finally:
            self._calling = False
        self._result = result
        return result


def _decorator_names(fn):
    out = []
    for d in getattr(fn, "decorator_list", []):
        if isinstance(d, ast.Call):
            d = d.func
        if isinstance(d, ast.Name):
            out.append(d.id)
        elif isinstance(d, ast.Attribute):
            out.append(d.attr)
    return out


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

    def call(self, depth=0, args=None):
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

    def call(self, depth=0, args=None):
        v = self.cls.get_attr("__call__")
        if isinstance(v, LocalFunction):
            return v.call(depth + 1, args)
        return None


class LocalModule(Value):
    kind = "module"
    stub = None  # LocalModule of the `.pyi` stub, when one exists

    def __init__(self, analysis):
        self.analysis = analysis

    def description(self, name):
        return "module " + name

    def attr_names(self):
        names = list(self.analysis.module_scope.definitions_dict(INF).keys())
        if self.stub is not None:
            names.extend(n for n in self.stub.attr_names() if n not in names)
        return names

    def stub_defs(self, name):
        if self.stub is None:
            return []
        return self.stub.analysis.module_scope.final_defs(name)

    def get_attr(self, name):
        sdefs = self.stub_defs(name)
        if sdefs:
            return make_union([d.value() for d in sdefs]) or UNKNOWN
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
            return self._param_value(depth)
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

    def _self_value(self):
        fn = self.node
        parent = self.scope.parent
        if parent is None or not isinstance(parent.node, ast.ClassDef):
            return None
        args = fn.args.posonlyargs + fn.args.args
        if not args or args[0] is not self.name_node:
            return None
        decos = _decorator_names(fn)
        if "staticmethod" in decos:
            return None
        cdef = parent.parent.definitions_dict(INF).get(parent.node.name) if parent.parent else None
        cls = cdef.value() if cdef is not None else None
        if not isinstance(cls, LocalClass):
            cls = LocalClass(parent.node, parent.parent)
        if "classmethod" in decos:
            return cls
        return LocalInstance(cls)

    def _param_value(self, depth=0):
        fn = self.node
        a = self.name_node
        if isinstance(fn, ast.Lambda) or a is None:
            return UNKNOWN
        v = self._self_value()
        if v is not None:
            return v
        outer = self.scope.parent or self.scope
        if a is fn.args.vararg:
            return RuntimeValue.of_type(tuple)
        if a is fn.args.kwarg:
            return RuntimeValue.of_type(dict)
        if a.annotation is not None:
            v = instantiate(infer_annotation(a.annotation, outer, INF, depth + 1))
            if v is not None:
                return v
        overrides = getattr(self.scope, "param_overrides", None)
        if overrides and self.name in overrides:
            return overrides[self.name]
        v = (callsite_param_value(fn, self.scope, self.name, depth)
             if SETTINGS["dynamic_params"] else None)
        if v is not None and v is not UNKNOWN:
            return v
        default = _param_default(fn, a)
        if default is not None:
            v = infer(default, outer, fn.lineno, depth + 1)
            if v is not None:
                return v
        return UNKNOWN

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


def _param_default(fn, a):
    args = fn.args
    pos = args.posonlyargs + args.args
    if a in pos:
        i = pos.index(a) - (len(pos) - len(args.defaults))
        return args.defaults[i] if i >= 0 else None
    if a in args.kwonlyargs:
        return args.kw_defaults[args.kwonlyargs.index(a)]
    return None


_CS_ACTIVE = set()
_CS_CACHE = {}


def _calls_in(an):
    calls = getattr(an, "_calls", None)
    if calls is None:
        calls = [n for n in ast.walk(an.tree) if isinstance(n, ast.Call)]
        calls.sort(key=lambda n: (n.lineno, n.col_offset))
        an._calls = calls
    return calls


def callsite_param_value(fn, fscope, name, depth=0):
    """Infer a parameter's type from call sites in the function's own file."""
    key = (id(fn), name)
    if key in _CS_CACHE:
        return _CS_CACHE[key]
    if key in _CS_ACTIVE or depth > MAX_DEPTH // 2:
        return None
    an = fscope.analysis
    owner = fscope.parent
    in_class = owner is not None and isinstance(owner.node, ast.ClassDef)
    is_method = in_class and "staticmethod" not in _decorator_names(fn)
    pos = list(fn.args.posonlyargs + fn.args.args)
    names = [p.arg for p in pos]
    idx = names.index(name) if name in names else None
    if idx is not None and is_method:
        idx -= 1
    kw_ok = name not in [p.arg for p in fn.args.posonlyargs]
    targets = {fn.name}
    if in_class and fn.name == "__init__":
        targets.add(owner.node.name)
    _CS_ACTIVE.add(key)
    vals = []
    try:
        for call in _calls_in(an):
            f = call.func
            fname = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else None)
            if fname not in targets:
                continue
            expr = None
            if kw_ok:
                for kw in call.keywords:
                    if kw.arg == name:
                        expr = kw.value
            if expr is None and idx is not None and 0 <= idx < len(call.args):
                if not any(isinstance(x, ast.Starred) for x in call.args[:idx + 1]):
                    expr = call.args[idx]
            if expr is None:
                continue
            cscope = an.scope_at(call.lineno)
            fv = infer(f, cscope, call.lineno, depth + 1)
            ok = False
            for v in flatten(fv):
                if isinstance(v, LocalFunction) and v.node is fn:
                    ok = True
                elif (isinstance(v, LocalClass) and fn.name == "__init__" and in_class
                      and v.node is owner.node):
                    ok = True
            if ok:
                vals.append(infer(expr, cscope, call.lineno, depth + 1))
    except RecursionError:
        vals = []
    finally:
        _CS_ACTIVE.discard(key)
    res = make_union(vals)
    _CS_CACHE[key] = res
    return res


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
        return f.call(depth + 1, (expr, scope, line))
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
        if path.endswith(".py"):
            stub = self._find_stub(path)
            if stub:
                smod = self._load_local(stub)
                if isinstance(smod, LocalModule) and smod.analysis is not None:
                    smod.analysis.dotted = module_name_of(mod.analysis)
                    mod.stub = smod
        return mod

    def _find_stub(self, path):
        adjacent = path[:-3] + ".pyi"
        if os.path.isfile(adjacent):
            return adjacent
        if not self._within_root(path):
            return None
        parts = [x for x in module_name_of_path(path, self.root).split(".") if x]
        if not parts:
            return None
        base = os.path.join(self.root, "stubs", *parts)
        for cand in (base + ".pyi", os.path.join(base, "__init__.pyi")):
            if os.path.isfile(cand):
                return cand
        return None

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
        for base in search_paths(self.root):
            p = self._local_module(base, dotted)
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
        cache = self.__dict__.setdefault("_scope_cache", {})
        if line not in cache:
            cache[line] = self._scope_at(line)
        return cache[line]

    def _scope_at(self, line):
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
    n, p = name, prefix
    if SETTINGS["case_insensitive"]:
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
            names = [n for base in search_paths(analysis.root) for n in list_modules(base)]
            names += sorted(stdlib_names())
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
            ns = (namespace_lookup(expr.id)
                  if isinstance(expr, ast.Name) and not scope.lookup_defs(expr.id, line)
                  else None)
            if ns is None:
                return []
            for n in ns.get("attributes") or []:
                if isinstance(n, str) and matches(n, prefix, fuzzy):
                    results.append(make_entry(n, prefix, "statement", "statement"))
            results = _dedupe_entries(results)
            results.sort(key=sort_key)
            return results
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
            seen.add(kw)
            results.append(make_entry(kw, prefix, "keyword", kw))
        for ns in NAMESPACES:
            for n, info in ns.items():
                if n in seen:
                    continue
                seen.add(n)
                if not matches(n, prefix, fuzzy):
                    continue
                typ = _ns_type(info)
                results.append(make_entry(n, prefix, typ, "%s (runtime)" % typ))

    results.sort(key=sort_key)
    return results


def _dedupe_entries(entries):
    seen, out = set(), []
    for e in entries:
        if e["name"] not in seen:
            seen.add(e["name"])
            out.append(e)
    return out


def _ns_type(info):
    typ = info.get("type") if isinstance(info, dict) else None
    return typ if isinstance(typ, str) and typ else "object"


def namespace_definition(name, info):
    typ = _ns_type(info)
    module = info.get("module") if isinstance(info.get("module"), str) else ""
    orig = info.get("name") if isinstance(info.get("name"), str) and info.get("name") else name
    full = module + "." + orig if module else orig
    value = info.get("value") if isinstance(info.get("value"), str) else ""
    return _mk(name, typ, full, "", 0, 0, "%s (runtime)" % typ, value)


# --------------------------------------------------------------------------- definitions output

PROJECT_ROOT = None


def _rel_path(path, root):
    return os.path.relpath(os.path.abspath(path), root).replace(os.sep, "/")


def module_path_of(an):
    return _rel_path(an.path, an.root)


def _dotted_from_rel(p):
    if p.endswith(".pyi"):
        p = p[:-4]
    elif p.endswith(".py"):
        p = p[:-3]
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if parts and parts[-1] == "__init__" and len(parts) > 1:
        parts = parts[:-1]
    return ".".join(parts)


def module_name_of(an):
    dotted = getattr(an, "dotted", None)
    return dotted if dotted else _dotted_from_rel(module_path_of(an))


def module_name_of_path(path, root):
    return _dotted_from_rel(_rel_path(path, root))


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
            defs = v.analysis.module_scope.final_defs(name) or v.stub_defs(name)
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
            defs = v.analysis.module_scope.final_defs(attr) or v.stub_defs(attr)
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
            elif namespace_lookup(name) is not None:
                out = [namespace_definition(name, namespace_lookup(name))]
        elif name:
            if (not scope.lookup_defs(name, line) and name not in BUILTIN_NAMES
                    and namespace_lookup(name) is not None):
                out = [namespace_definition(name, namespace_lookup(name))]
            else:
                out = describe_value(scope.lookup(name, line))

    seen, result = set(), []
    for item in out:
        k = json.dumps(item, sort_keys=True)
        if k not in seen:
            seen.add(k)
            result.append(item)
    result.sort(key=lambda x: (x["module_path"], x["line"], x["column"]))
    return result


# --------------------------------------------------------------------------- signatures


def _check_pos(lines, line, col):
    if line < 1 or line > len(lines):
        raise SithError("line %d out of range (file has %d lines)" % (line, len(lines)))
    if col < 0 or col > len(lines[line - 1]):
        raise SithError("column %d out of range (line has %d characters)"
                        % (col, len(lines[line - 1])))


def _split_lines(source):
    return source.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _scan(text):
    """Scan code text; return the stack of unclosed brackets as [(char, index)].

    Strings and comments are skipped.
    """
    stack = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "#":
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if c in "'\"":
            if text[i:i + 3] == c * 3:
                j = text.find(c * 3, i + 3)
                i = n if j < 0 else j + 3
                continue
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            i = j + 1
            continue
        if c in "([{":
            stack.append((c, i))
        elif c in ")]}":
            if stack:
                stack.pop()
        i += 1
    return stack


def _call_context(text):
    """Find the innermost call around the end of `text`.

    Returns (callee_text, args_text) or None.
    """
    stack = _scan(text)
    for k in range(len(stack) - 1, -1, -1):
        ch, pos = stack[k]
        if ch != "(":
            continue
        head = text[:pos].rstrip()
        if not head or not (_is_ident_char(head[-1]) or head[-1] in ")]"):
            continue
        if re.search(r"\b(?:def|class)\s+\w+$", head):
            return None
        callee = extract_receiver(head)
        if not callee or keyword.iskeyword(callee) or callee[0].isdigit():
            continue
        return callee, text[pos + 1:]
    return None


def _split_args(text):
    pieces, depth, start, i, n = [], 0, 0, 0, len(text)
    while i < n:
        c = text[i]
        if c == "#":
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if c in "'\"":
            if text[i:i + 3] == c * 3:
                j = text.find(c * 3, i + 3)
                i = n if j < 0 else j + 3
                continue
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            i = j + 1
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "," and depth == 0:
            pieces.append(text[start:i])
            start = i + 1
        i += 1
    pieces.append(text[start:])
    return [p.strip() for p in pieces]


_KW_ARG_RE = re.compile(r"^([A-Za-z_]\w*)\s*=(?!=)")


def _classify_arg(piece):
    if piece.startswith("**"):
        return ("kwsplat", None)
    if piece.startswith("*"):
        return ("star", None)
    m = _KW_ARG_RE.match(piece)
    if m:
        return ("kw", m.group(1))
    return ("pos", None)


def _param_index(params, args_text):
    pieces = _split_args(args_text)
    prev, cur = [_classify_arg(p) for p in pieces[:-1]], _classify_arg(pieces[-1])
    var = next((i for i, p in enumerate(params) if p["kind"] == "var"), None)
    varkw = next((i for i, p in enumerate(params) if p["kind"] == "varkw"), None)
    if cur[0] == "kw":
        for i, p in enumerate(params):
            if p["name"] == cur[1] and p["kind"] in ("pos", "kwonly"):
                return i
        return varkw
    if cur[0] == "kwsplat":
        return varkw
    if any(k in ("kw", "kwsplat") for k, _ in prev):
        return None
    n = len(prev)
    positional = [i for i, p in enumerate(params) if p["kind"] in ("posonly", "pos")]
    if n < len(positional):
        return positional[n]
    return var


def _ast_params(fn, drop_first):
    a = fn.args
    pos = a.posonlyargs + a.args
    defaults = [None] * (len(pos) - len(a.defaults)) + list(a.defaults)
    out = []

    def render(prefix, arg, default):
        t = prefix + arg.arg
        if arg.annotation is not None:
            t += ": " + ast.unparse(arg.annotation)
        if default is not None:
            t += "=" + ast.unparse(default)
        return t

    for i, (arg, d) in enumerate(zip(pos, defaults)):
        kind = "posonly" if i < len(a.posonlyargs) else "pos"
        out.append({"name": arg.arg, "kind": kind, "text": render("", arg, d)})
    if a.vararg:
        out.append({"name": a.vararg.arg, "kind": "var", "text": render("*", a.vararg, None)})
    for arg, d in zip(a.kwonlyargs, a.kw_defaults):
        out.append({"name": arg.arg, "kind": "kwonly", "text": render("", arg, d)})
    if a.kwarg:
        out.append({"name": a.kwarg.arg, "kind": "varkw", "text": render("**", a.kwarg, None)})
    if drop_first and out and out[0]["kind"] in ("posonly", "pos"):
        out = out[1:]
    return out


_RT_KINDS = {
    inspect.Parameter.POSITIONAL_ONLY: "posonly",
    inspect.Parameter.POSITIONAL_OR_KEYWORD: "pos",
    inspect.Parameter.VAR_POSITIONAL: "var",
    inspect.Parameter.KEYWORD_ONLY: "kwonly",
    inspect.Parameter.VAR_KEYWORD: "varkw",
}


def _rt_params(sig):
    out = []
    for p in sig.parameters.values():
        kind = _RT_KINDS[p.kind]
        t = ("*" if kind == "var" else "**" if kind == "varkw" else "") + p.name
        if p.annotation is not inspect.Parameter.empty:
            t += ": " + inspect.formatannotation(p.annotation)
        if p.default is not inspect.Parameter.empty:
            t += "=" + repr(p.default)
        out.append({"name": p.name, "kind": kind, "text": t})
    return out


def _overloads(fnv):
    """Overload variants of a local function (or the function itself)."""
    node = fnv.node
    if isinstance(node, ast.Lambda):
        return []
    variants = []
    for d in fnv.scope.definitions():
        if (d.kind == "func" and d.name == node.name
                and "overload" in _decorator_names(d.node)):
            variants.append(d.node)
    if not variants:
        return [node]
    return sorted(variants, key=lambda n: (n.lineno, n.col_offset))


def _local_sigs(fnv, name=None, is_ctor=False, doc=None):
    an = fnv.scope.analysis
    drop = fnv.is_method()
    out = []
    for node in _overloads(fnv):
        params = _ast_params(node, drop)
        nm = name or node.name
        desc = "def %s(%s)" % (nm, ", ".join(p["text"] for p in params))
        if node.returns is not None and not is_ctor:
            desc += " -> " + ast.unparse(node.returns)
        out.append({"key": (module_path_of(an), node.lineno, node.col_offset),
                    "sig": {"name": nm, "params": params, "description": desc,
                            "docstring": doc if doc is not None else _docstring(node)}})
    return out


def _rt_sigs(obj, name=None):
    try:
        sig = inspect.signature(obj)
    except (TypeError, ValueError):
        return []
    nm = name or getattr(obj, "__name__", "") or ""
    params = _rt_params(sig)
    desc = "def %s(%s)" % (nm, ", ".join(p["text"] for p in params))
    if sig.return_annotation is not inspect.Signature.empty and not inspect.isclass(obj):
        desc += " -> " + inspect.formatannotation(sig.return_annotation)
    return [{"key": ("", 0, 0),
             "sig": {"name": nm, "params": params, "description": desc,
                     "docstring": _rt_doc(obj)}}]


def signatures_of(value):
    out = []
    for v in flatten(value):
        if isinstance(v, LocalFunction):
            out.extend(_local_sigs(v))
        elif isinstance(v, LocalClass):
            init = None
            for c in v.mro():
                if isinstance(c, LocalClass):
                    defs = c.body_scope.final_defs("__init__")
                    if defs:
                        init = primary(defs[-1].value())
                        break
                else:
                    if c.obj is not object:
                        init = c
                    break
            an = v.scope.analysis
            key = (module_path_of(an), v.node.lineno, v.node.col_offset)
            doc = _docstring(v.node)
            if isinstance(init, LocalFunction):
                for item in _local_sigs(init, name=v.name, is_ctor=True,
                                        doc=doc or _docstring(init.node)):
                    item["key"] = key
                    out.append(item)
            elif isinstance(init, RuntimeValue) and init.kind == "class":
                for item in _rt_sigs(init.obj, name=v.name):
                    item["key"] = key
                    item["sig"]["docstring"] = doc
                    out.append(item)
            else:
                out.append({"key": key, "sig": {"name": v.name, "params": [],
                                                "description": "def %s()" % v.name,
                                                "docstring": doc}})
        elif isinstance(v, LocalInstance):
            call = v.cls.get_attr("__call__")
            if isinstance(call, LocalFunction):
                out.extend(_local_sigs(call))
        elif isinstance(v, RuntimeValue) and v.kind in ("function", "class"):
            out.extend(_rt_sigs(v.obj))
    return out


def signatures(source, line, col, path):
    lines = _split_lines(source)
    _check_pos(lines, line, col)
    text = "\n".join(lines[:line - 1] + [lines[line - 1][:col]])
    ctx = _call_context(text)
    if ctx is None:
        return []
    callee, args_text = ctx
    try:
        expr = ast.parse(callee, mode="eval").body
    except SyntaxError:
        return []
    tree = tolerant_parse(lines)
    an = Analysis(path, tree, lines=lines)
    scope = an.scope_at(line)
    try:
        value = infer(expr, scope, line)
    except RecursionError:
        value = None
    items = signatures_of(value)
    items.sort(key=lambda it: it["key"][:2])
    result, seen = [], set()
    for it in items:
        sig = it["sig"]
        k = json.dumps([sig["name"], sig["description"], it["key"]])
        if k in seen:
            continue
        seen.add(k)
        result.append({"name": sig["name"],
                       "params": [p["text"] for p in sig["params"]],
                       "index": _param_index(sig["params"], args_text),
                       "description": sig["description"],
                       "docstring": sig["docstring"] or ""})
    return result


# --------------------------------------------------------------------------- project files

_SKIP_DIRS = {"__pycache__", "node_modules", "site-packages", "venv", "env"}


def project_files(root):
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames
                             if not d.startswith(".") and d not in _SKIP_DIRS)
        for f in sorted(filenames):
            if f.endswith(".py"):
                out.append(os.path.join(dirpath, f))
    return out


def _loader(path):
    return Analysis(path, ast.parse(""), module_cache={}, lines=[])


def _load_analysis(loader, path):
    mod = loader._load_local(path)
    return mod.analysis if isinstance(mod, LocalModule) else None


# --------------------------------------------------------------------------- references


class Occurrence:
    __slots__ = ("name", "line", "col", "is_def", "kind", "node", "scope")

    def __init__(self, name, line, col, is_def, kind, node, scope):
        self.name, self.line, self.col, self.is_def = name, line, col, is_def
        self.kind, self.node, self.scope = kind, node, scope


def occurrences(an):
    out = []

    def add(name, line, col, is_def, kind, node, scope):
        out.append(Occurrence(name, line, col, is_def, kind, node, scope))

    def visit_args(args, scope, inner):
        for a in _iter_param_nodes(args):
            if a.annotation is not None:
                visit(a.annotation, scope)
        for d in list(args.defaults) + [k for k in args.kw_defaults if k is not None]:
            visit(d, scope)
        for a in _iter_param_nodes(args):
            add(a.arg, a.lineno, _char_col(an, a.lineno, a.col_offset), True, "name", a, inner)

    def visit(node, scope):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in node.decorator_list:
                visit(d, scope)
            l, c = _scope_def_pos(an, node)
            add(node.name, l, c, True, "name", node, scope)
            if node.returns is not None:
                visit(node.returns, scope)
            fs = Scope(node, scope, an)
            visit_args(node.args, scope, fs)
            for st in node.body:
                visit(st, fs)
            return
        if isinstance(node, ast.ClassDef):
            for d in node.decorator_list:
                visit(d, scope)
            l, c = _scope_def_pos(an, node)
            add(node.name, l, c, True, "name", node, scope)
            for b in node.bases:
                visit(b, scope)
            for k in node.keywords:
                visit(k.value, scope)
            cs = Scope(node, scope, an)
            for st in node.body:
                visit(st, cs)
            return
        if isinstance(node, ast.Lambda):
            ls = Scope(node, scope, an)
            visit_args(node.args, scope, ls)
            visit(node.body, ls)
            return
        if isinstance(node, ast.Name):
            add(node.id, node.lineno, _char_col(an, node.lineno, node.col_offset),
                isinstance(node.ctx, ast.Store), "name", node, scope)
            return
        if isinstance(node, ast.Attribute):
            visit(node.value, scope)
            if node.end_lineno is not None:
                end = _char_col(an, node.end_lineno, node.end_col_offset)
                add(node.attr, node.end_lineno, end - len(node.attr),
                    isinstance(node.ctx, ast.Store), "attr", node, scope)
            return
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            pos = _import_positions(an, node)
            for a in node.names:
                if id(a) in pos:
                    l, c, _ln = pos[id(a)]
                    add(a.asname or a.name.split(".")[0], l, c, True, "name", a, scope)
            return
        if isinstance(node, ast.ExceptHandler) and node.name:
            if node.type is not None:
                visit(node.type, scope)
            line = node.lineno
            if 1 <= line <= len(an.lines):
                m = re.compile(r"\bas\s+(%s)\b" % re.escape(node.name)).search(an.lines[line - 1])
                if m:
                    add(node.name, line, m.start(1), True, "name", node, scope)
            for st in node.body:
                visit(st, scope)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    for st in an.tree.body:
        visit(st, an.module_scope)
    return out


def _scope_id(scope):
    n = scope.node
    if isinstance(n, ast.Module):
        return ("module",)
    return (n.lineno, n.col_offset)


def _module_key(v):
    if isinstance(v, LocalModule):
        return ("module", os.path.abspath(v.analysis.path))
    if isinstance(v, NamespaceModule):
        return ("module", os.path.abspath(v.path))
    if isinstance(v, RuntimeValue) and v.kind == "module":
        return ("module", v.obj.__name__)
    return None


def _member_key(mod, name, seen):
    for v in flatten(mod):
        if isinstance(v, LocalModule):
            ms = v.analysis.module_scope
            if any(d.name == name for d in ms.definitions()) or name in ms.definitions_dict(INF):
                return name_key(v.analysis, ms, name, seen)
            sub = v.analysis.resolve_submodule(name)
            if sub is not None:
                return _module_key(sub)
            if v.stub_defs(name):
                return name_key(v.stub.analysis, v.stub.analysis.module_scope, name, seen)
        elif isinstance(v, NamespaceModule):
            return _module_key(v.get_attr(name))
        elif isinstance(v, RuntimeValue):
            return ("rt", getattr(v.obj, "__name__", ""), name)
    return None


def name_key(an, scope, name, seen=None):
    seen = seen if seen is not None else set()
    marker = (os.path.abspath(an.path), _scope_id(scope), name)
    if marker in seen:
        return ("sym",) + marker
    seen.add(marker)
    for s in scope.chain():
        defs = [d for d in s.definitions() if d.name == name]
        if defs:
            for d in defs:
                if d.kind == "from":
                    mod = s.analysis.resolve_module(d.node.module, d.node.level)
                    k = _member_key(mod, d.alias.name, seen) if mod is not None else None
                    if k is None and mod is None:
                        dotted = ((d.node.module + ".") if d.node.module else "") + d.alias.name
                        sub = s.analysis.resolve_module(dotted, d.node.level)
                        k = _module_key(sub)
                    if k is not None:
                        return k
                elif d.kind == "import":
                    k = _module_key(primary(d.value()))
                    if k is not None:
                        return k
            return ("sym", os.path.abspath(s.analysis.path), _scope_id(s), name)
        d = s.definitions_dict(INF).get(name)
        if d is not None and d.kind == "star_member":
            k = _member_key(d.star_module, name, seen)
            if k is not None:
                return k
    if name in BUILTIN_NAMES:
        return ("builtin", name)
    return ("free", os.path.abspath(an.path), name)


def attr_key(value, attr):
    for v in flatten(value):
        if isinstance(v, (LocalModule, NamespaceModule, RuntimeValue)) and v.kind == "module":
            k = _member_key(v, attr, set())
            if k is not None:
                return k
        elif isinstance(v, (LocalClass, LocalInstance)):
            cls = v if isinstance(v, LocalClass) else v.cls
            for c in cls.mro():
                if isinstance(c, LocalClass) and any(
                        d.name == attr for d in c.body_scope.definitions()):
                    return ("sym", os.path.abspath(c.scope.analysis.path),
                            _scope_id(c.body_scope), attr)
            inst = v if isinstance(v, LocalInstance) else LocalInstance(cls)
            sa = inst.self_attrs().get(attr)
            if sa:
                c = sa[0][5]
                return ("selfattr", os.path.abspath(c.scope.analysis.path),
                        _scope_id(c.body_scope), attr)
    return None


def occurrence_key(an, occ):
    try:
        if occ.kind == "attr":
            base = infer(occ.node.value, occ.scope, occ.node.lineno)
            return attr_key(base, occ.name)
        return name_key(an, occ.scope, occ.name)
    except RecursionError:
        return None


def _occ_at(occs, line, col):
    strict = [o for o in occs if o.line == line and o.col <= col < o.col + len(o.name)]
    if strict:
        return strict[0]
    loose = [o for o in occs if o.line == line and col == o.col + len(o.name)]
    return loose[0] if loose else None


def references(source, line, col, path, scope="file"):
    lines = _split_lines(source)
    _check_pos(lines, line, col)
    loader = _loader(path)
    an = _load_analysis(loader, path)
    if an is None:
        raise SithError("cannot read %s" % path)
    target = _occ_at(occurrences(an), line, col)
    if target is None:
        return []
    tkey = occurrence_key(an, target)
    root = PROJECT_ROOT

    def ref(a, o):
        return {"module_path": _rel_path(a.path, root), "line": o.line, "column": o.col,
                "is_definition": bool(o.is_def)}

    if tkey is None:
        return [ref(an, target)]
    if scope == "project":
        files = project_files(root)
        if os.path.abspath(path) not in [os.path.abspath(f) for f in files]:
            files.append(path)
    else:
        files = [path]
    out, seen = [], set()
    for f in files:
        fa = an if os.path.abspath(f) == os.path.abspath(path) else _load_analysis(loader, f)
        if fa is None:
            continue
        for o in occurrences(fa):
            if o.name != target.name:
                continue
            if occurrence_key(fa, o) != tkey:
                continue
            r = ref(fa, o)
            k = (r["module_path"], r["line"], r["column"])
            if k not in seen:
                seen.add(k)
                out.append(r)
    out.sort(key=lambda r: (r["module_path"], r["line"], r["column"]))
    return out


# --------------------------------------------------------------------------- search & names


def _dedupe_sorted(items, key):
    seen, out = set(), []
    for it in items:
        k = json.dumps(it, sort_keys=True)
        if k not in seen:
            seen.add(k)
            out.append(it)
    out.sort(key=key)
    return out


def _searchable_defs(an):
    out = [d for d in an.module_scope.definitions() if d.kind in ("func", "class", "assign")]
    stack = [(an.module_scope, d) for d in out if d.kind == "class"]
    while stack:
        parent, d = stack.pop()
        cs = Scope(d.node, parent, an)
        for sd in cs.definitions():
            if sd.kind in ("func", "class"):
                out.append(sd)
                if sd.kind == "class":
                    stack.append((cs, sd))
    return out


def search(query):
    root = PROJECT_ROOT
    q = query.lower()
    loader = None
    results = []
    for f in project_files(root):
        loader = loader or _loader(f)
        an = _load_analysis(loader, f)
        if an is None:
            continue
        for d in _searchable_defs(an):
            n = d.name.lower()
            if q not in n:
                continue
            rank = 0 if n == q else 1 if n.startswith(q) else 2
            for item in describe_def(d):
                item = dict(item)
                item.pop("docstring", None)
                item["_rank"] = rank
                results.append(item)
    results = _dedupe_sorted(results, key=lambda r: (r["_rank"], r["module_path"], r["line"],
                                                     r["column"]))
    for r in results:
        del r["_rank"]
    return results


def names(source, path, all_scopes=False):
    lines = _split_lines(source)
    tree = tolerant_parse(lines)
    an = Analysis(path, tree, lines=lines)
    scopes = _all_scopes(an) if all_scopes else [an.module_scope]
    results = []
    for s in scopes:
        for d in s.definitions():
            if d.kind == "star":
                continue
            for item in describe_def(d):
                item = dict(item)
                item["is_definition"] = True
                results.append(item)
    return _dedupe_sorted(results, key=lambda r: (r["line"], r["column"], r["name"]))


# --------------------------------------------------------------------------- refactoring


def _valid_ident(name):
    return isinstance(name, str) and name.isidentifier() and not keyword.iskeyword(name)


class _Doc:
    """Mutable view of a source file supporting offset-based edits."""

    def __init__(self, an):
        self.an = an
        self.text = "\n".join(an.lines)
        self.offs = [0]
        for i, ch in enumerate(self.text):
            if ch == "\n":
                self.offs.append(i + 1)
        self.edits = {}

    def off(self, line, col):
        line = max(1, min(line, len(self.offs)))
        start = self.offs[line - 1]
        end = self.offs[line] - 1 if line < len(self.offs) else len(self.text)
        return min(start + max(col, 0), end)

    def boff(self, line, bcol):
        return self.off(line, _char_col(self.an, line, bcol))

    def span(self, node):
        return (self.boff(node.lineno, node.col_offset),
                self.boff(node.end_lineno, node.end_col_offset))

    def line_start(self, line):
        return self.offs[line - 1]

    def line_end(self, line):
        """Offset just past the newline of `line` (or end of text)."""
        return self.offs[line] if line < len(self.offs) else len(self.text)

    def replace(self, start, end, new):
        key = (start, end)
        if key in self.edits and self.edits[key] != new:
            raise SithError("conflicting edits")
        self.edits[key] = new

    def result(self):
        text = self.text
        last = None
        for (s, e) in sorted(self.edits, reverse=True):
            if last is not None and e > last:
                raise SithError("overlapping edits")
            text = text[:s] + self.edits[(s, e)] + text[e:]
            last = s
        return text


def _parent_map(tree):
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    return parents


def _module_ref_spans(an, st):
    """[(level, [part...], [(line, col)...])] for module names referenced by an import."""
    text, pos = _stmt_source(an, st)
    out = []

    def parts_at(dotted, pos):
        spans = []
        for p in dotted.split("."):
            m = re.compile(r"\b%s\b" % re.escape(p)).search(text, pos)
            if not m:
                return None, pos
            spans.append(_offset_to_pos(st.lineno, text, m.start()))
            pos = m.end()
        return spans, pos

    if isinstance(st, ast.ImportFrom):
        m = re.compile(r"\bfrom\b").search(text, pos)
        if m and st.module:
            spans, _ = parts_at(st.module, m.end())
            if spans:
                out.append((st.level, st.module.split("."), spans))
        return out
    m = re.compile(r"\bimport\b").search(text, pos)
    if not m:
        return out
    pos = m.end()
    for a in st.names:
        spans, pos = parts_at(a.name, pos)
        if not spans:
            break
        out.append((0, a.name.split("."), spans))
        if a.asname:
            m2 = re.compile(r"\bas\s+%s\b" % re.escape(a.asname)).search(text, pos)
            if m2:
                pos = m2.end()
    return out


def _from_alias_name_positions(an, st):
    """alias -> (line, col) of the imported (original) name in a from-import."""
    text, pos = _stmt_source(an, st)
    out = {}
    m = re.compile(r"\bimport\b").search(text, pos)
    if not m:
        return out
    pos = m.end()
    for a in st.names:
        if a.name == "*":
            continue
        m = re.compile(r"\b%s\b" % re.escape(a.name)).search(text, pos)
        if not m:
            break
        out[id(a)] = _offset_to_pos(st.lineno, text, m.start())
        pos = m.end()
        if a.asname:
            m2 = re.compile(r"\bas\s+%s\b" % re.escape(a.asname)).search(text, pos)
            if m2:
                pos = m2.end()
    return out


def _imports(an):
    return [n for n in ast.walk(an.tree) if isinstance(n, (ast.Import, ast.ImportFrom))]


def _path_module_key(key):
    return key is not None and key[0] == "module" and os.path.isabs(str(key[1]))


def _module_at_cursor(an, line, col):
    for st in _imports(an):
        if not (st.lineno <= line <= (st.end_lineno or st.lineno)):
            continue
        for level, parts, spans in _module_ref_spans(an, st):
            for i, (l, c) in enumerate(spans):
                if l == line and c <= col <= c + len(parts[i]):
                    key = _module_key(an.resolve_module(".".join(parts[:i + 1]), level))
                    if _path_module_key(key):
                        return key, parts[i]
                    raise SithError("cannot rename module '%s': not a project module"
                                    % ".".join(parts[:i + 1]))
    return None


def _refactor_files(path):
    root = PROJECT_ROOT
    files = project_files(root)
    if os.path.abspath(path) not in [os.path.abspath(f) for f in files]:
        files.append(path)
    return files


def _iter_analyses(loader, an, path, files):
    for f in files:
        fa = an if os.path.abspath(f) == os.path.abspath(path) else _load_analysis(loader, f)
        if fa is not None:
            yield fa


def _collect_changes(docs):
    changed = {}
    for fa, doc in docs:
        new = doc.result()
        if new != doc.text:
            changed[_rel_path(fa.path, PROJECT_ROOT)] = (doc.text, new)
    return changed


def rename(source, line, col, path, new_name):
    if not _valid_ident(new_name):
        raise SithError("invalid identifier: %r" % new_name)
    lines = _split_lines(source)
    _check_pos(lines, line, col)
    loader = _loader(path)
    an = _load_analysis(loader, path)
    if an is None:
        raise SithError("cannot read %s" % path)
    files = _refactor_files(path)
    mod = _module_at_cursor(an, line, col)
    target = None
    if mod is None:
        target = _occ_at(occurrences(an), line, col)
        if target is None:
            raise SithError("cursor is not on a name")
        tkey = occurrence_key(an, target)
        if _path_module_key(tkey):
            mp = tkey[1]
            base = os.path.basename(mp[:-len(os.sep + "__init__.py")]
                                    if mp.endswith(os.sep + "__init__.py") else mp)
            if os.path.splitext(base)[0] == target.name:
                mod = (tkey, target.name)
    if mod is not None:
        return _rename_module(loader, an, path, files, mod[0], mod[1], new_name)
    if tkey is None or tkey[0] in ("builtin", "rt") or (tkey[0] == "module"):
        raise SithError("cannot rename '%s': not defined in the project" % target.name)
    old = target.name
    if old == new_name:
        return {}, {}
    docs = []
    for fa in _iter_analyses(loader, an, path, files):
        doc = _Doc(fa)
        for o in occurrences(fa):
            if o.name != old or occurrence_key(fa, o) != tkey:
                continue
            if o.kind == "name":
                for s in o.scope.chain():
                    if any(d.name == new_name for d in s.definitions()):
                        raise SithError("name '%s' already exists in scope" % new_name)
            s = doc.off(o.line, o.col)
            doc.replace(s, s + len(old), new_name)
        for st in _imports(fa):
            if not isinstance(st, ast.ImportFrom):
                continue
            aliases = [a for a in st.names if a.name == old and a.asname]
            if not aliases:
                continue
            m = fa.resolve_module(st.module, st.level)
            pos = _from_alias_name_positions(fa, st)
            for a in aliases:
                if m is not None and _member_key(m, a.name, set()) == tkey and id(a) in pos:
                    s = doc.off(*pos[id(a)])
                    doc.replace(s, s + len(old), new_name)
        docs.append((fa, doc))
    if not any(d.edits for _f, d in docs):
        raise SithError("nothing to rename")
    return _collect_changes(docs), {}


def _rename_module(loader, an, path, files, mkey, old, new_name):
    mp = mkey[1]
    if mp.endswith(os.sep + "__init__.py") or mp.endswith(os.sep + "__init__.pyi"):
        target = os.path.dirname(mp)
        new_target = os.path.join(os.path.dirname(target), new_name)
    elif os.path.isdir(mp):
        target = mp
        new_target = os.path.join(os.path.dirname(target), new_name)
    else:
        target = mp
        new_target = os.path.join(os.path.dirname(target), new_name + os.path.splitext(mp)[1])
    if old == new_name:
        return {}, {}
    if os.path.exists(new_target) or (not os.path.isdir(target) and os.path.isdir(
            os.path.join(os.path.dirname(target), new_name))) or (
            os.path.isdir(target) and os.path.exists(new_target + ".py")):
        raise SithError("cannot rename module: '%s' already exists" % new_name)
    docs = []
    for fa in _iter_analyses(loader, an, path, files):
        doc = _Doc(fa)
        for st in _imports(fa):
            for level, parts, spans in _module_ref_spans(fa, st):
                for i, (l, c) in enumerate(spans):
                    if parts[i] != old:
                        continue
                    if _module_key(fa.resolve_module(".".join(parts[:i + 1]), level)) == mkey:
                        s = doc.off(l, c)
                        doc.replace(s, s + len(old), new_name)
            if isinstance(st, ast.ImportFrom):
                aliases = [a for a in st.names if a.name == old and a.asname]
                if aliases:
                    m = fa.resolve_module(st.module, st.level)
                    pos = _from_alias_name_positions(fa, st)
                    for a in aliases:
                        k = _member_key(m, a.name, set()) if m is not None else None
                        if k == mkey and id(a) in pos:
                            s = doc.off(*pos[id(a)])
                            doc.replace(s, s + len(old), new_name)
        for o in occurrences(fa):
            if o.name == old and occurrence_key(fa, o) == mkey:
                s = doc.off(o.line, o.col)
                doc.replace(s, s + len(old), new_name)
        docs.append((fa, doc))
    renames = {_rel_path(target, PROJECT_ROOT): _rel_path(new_target, PROJECT_ROOT)}
    return _collect_changes(docs), renames


# -- inline


def _replace_child(parent, old, new):
    for field, value in ast.iter_fields(parent):
        if value is old:
            setattr(parent, field, new)
            return True
        if isinstance(value, list):
            for i, v in enumerate(value):
                if v is old:
                    value[i] = new
                    return True
    return False


def _find_node(tree, typ, lineno, col):
    for n in ast.walk(tree):
        if isinstance(n, typ) and getattr(n, "lineno", None) == lineno \
                and getattr(n, "col_offset", None) == col:
            return n
    return None


def _needs_parens(text, s, e, expr_text, ref_node, value_node):
    """Whether replacing text[s:e] (the Name ref_node) by expr_text changes the AST."""
    import copy
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return True
    ref = _find_node(tree, ast.Name, ref_node.lineno, ref_node.col_offset)
    val = _find_node(tree, type(value_node), value_node.lineno, value_node.col_offset)
    if ref is None or val is None:
        return True
    parents = _parent_map(tree)
    if not _replace_child(parents[ref], ref, copy.deepcopy(val)):
        return True
    try:
        cand = ast.parse(text[:s] + expr_text + text[e:])
    except SyntaxError:
        return True
    return ast.dump(cand) != ast.dump(tree)


def _body_containing(parents, st):
    p = parents.get(st)
    if p is None:
        return None
    for field in ("body", "orelse", "finalbody", "handlers"):
        b = getattr(p, field, None)
        if isinstance(b, list) and st in b:
            return b
    return None


def _alone_on_lines(doc, s, e, st):
    before = doc.text[doc.line_start(st.lineno):s]
    after = doc.text[e:doc.line_end(st.end_lineno)]
    return not before.strip() and (not after.strip() or after.strip().startswith("#"))


def _delete_stmt(doc, st, parents):
    s, e = doc.span(st)
    body = _body_containing(parents, st)
    if _alone_on_lines(doc, s, e, st):
        if body is not None and len(body) == 1 and not isinstance(parents.get(st), ast.Module):
            doc.replace(s, e, "pass")
        else:
            doc.replace(doc.line_start(st.lineno), doc.line_end(st.end_lineno), "")
        return
    m = re.compile(r"\s*;[ \t]*").match(doc.text, e)
    if m:
        doc.replace(s, m.end(), "")
        return
    before = doc.text[:s]
    m = re.search(r";\s*$", before)
    if m:
        doc.replace(m.start(), e, "")
    else:
        doc.replace(s, e, "pass")


def inline(source, line, col, path):
    lines = _split_lines(source)
    _check_pos(lines, line, col)
    loader = _loader(path)
    an = _load_analysis(loader, path)
    if an is None:
        raise SithError("cannot read %s" % path)
    occs = occurrences(an)
    target = _occ_at(occs, line, col)
    if target is None or target.kind != "name":
        raise SithError("cursor is not on a name")
    if isinstance(target.node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        raise SithError("cannot inline a function/class definition")
    tkey = occurrence_key(an, target)
    if tkey is None or tkey[0] != "sym" or os.path.abspath(tkey[1]) != os.path.abspath(an.path):
        raise SithError("cannot inline '%s': no local assignment found" % target.name)
    same = [o for o in occs if o.name == target.name and occurrence_key(an, o) == tkey]
    defs = [o for o in same if o.is_def]
    refs = [o for o in same if not o.is_def]
    for d in defs:
        if isinstance(d.node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            raise SithError("cannot inline a function/class definition")
    parents = _parent_map(an.tree)
    if len(defs) != 1 or not isinstance(defs[0].node, ast.Name):
        raise SithError("can only inline a variable with a single simple assignment")
    assign = parents.get(defs[0].node)
    if not (isinstance(assign, ast.Assign) and len(assign.targets) == 1
            and assign.targets[0] is defs[0].node):
        raise SithError("can only inline a simple assignment (x = <expr>)")
    if not refs:
        raise SithError("name has no references to inline")
    doc = _Doc(an)
    vs, ve = doc.span(assign.value)
    expr_text = doc.text[vs:ve]
    for r in refs:
        if (r.line, r.col) < (assign.lineno, 0) or \
                (assign.lineno <= r.line <= assign.end_lineno and doc.off(r.line, r.col) < ve):
            raise SithError("cannot inline: '%s' is used before its assignment" % r.name)
    for r in refs:
        s = doc.off(r.line, r.col)
        e = s + len(r.name)
        text = expr_text
        if _needs_parens(doc.text, s, e, expr_text, r.node, assign.value):
            text = "(" + expr_text + ")"
        doc.replace(s, e, text)
    _delete_stmt(doc, assign, parents)
    return _collect_changes([(an, doc)]), {}


# -- extract


def _parse_until(spec):
    m = re.match(r"^(\d+):(\d+)$", spec or "")
    if not m:
        raise SithError("--until must be <line>:<col>")
    return int(m.group(1)), int(m.group(2))


def _selection(doc, lines, line, col, until):
    l2, c2 = until
    for (l, c) in ((line, col), (l2, c2)):
        if l < 1 or l > len(lines) or c < 0:
            raise SithError("selection out of range")
    s, e = doc.off(line, col), doc.off(l2, c2)
    if e < s:
        raise SithError("selection end is before its start")
    while s < e and doc.text[s].isspace():
        s += 1
    while e > s and doc.text[e - 1].isspace():
        e -= 1
    return s, e


def _enclosing_stmt(parents, node):
    n = node
    while n is not None and not isinstance(n, ast.stmt):
        n = parents.get(n)
    return n


def _stmt_first_line(st):
    lines = [st.lineno] + [d.lineno for d in getattr(st, "decorator_list", [])]
    return min(lines)


def extract_variable(source, line, col, path, until, name):
    if not _valid_ident(name):
        raise SithError("invalid identifier: %r" % name)
    lines = _split_lines(source)
    an = Analysis(path, ast.parse(""), lines=lines)
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError as exc:
        raise SithError("file has syntax errors: %s" % exc.msg)
    an.tree = tree
    doc = _Doc(an)
    s, e = _selection(doc, lines, line, col, until)
    node = None
    for n in ast.walk(tree):
        if isinstance(n, ast.expr) and getattr(n, "end_lineno", None) is not None \
                and not isinstance(getattr(n, "ctx", None), (ast.Store, ast.Del)) \
                and doc.span(n) == (s, e):
            node = n
            break
    if node is None:
        inner = doc.text[s:e]
        if inner.startswith("(") and inner.endswith(")"):
            for n in ast.walk(tree):
                if isinstance(n, ast.expr) and doc.span(n) == (s + 1, e - 1):
                    node = n
                    break
    if node is None or s == e:
        raise SithError("selection is not a complete expression")
    parents = _parent_map(tree)
    st = _enclosing_stmt(parents, node)
    if st is None:
        raise SithError("selection is not a complete expression")
    # an `elif` clause is represented as a nested If; insert before the whole chain
    while True:
        p = parents.get(st)
        if isinstance(p, ast.If) and p.orelse == [st] and isinstance(st, ast.If) \
                and lines[st.lineno - 1].lstrip().startswith("elif"):
            st = p
            continue
        break
    used = {ld.id for ld in _loads([node], free_only=True)}
    n = parents.get(node)
    while n is not None and n is not st:
        local = set()
        if isinstance(n, ast.Lambda):
            local = {a.arg for a in _iter_param_nodes(n.args)}
        elif isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            local = set(_bound_names([g.target for g in n.generators]))
        if used & local:
            raise SithError("cannot extract: expression uses variables local to a "
                            "lambda or comprehension")
        n = parents.get(n)
    first = _stmt_first_line(st)
    indent = _indent_of(lines[first - 1])
    expr_text = doc.text[s:e]
    if "\n" in expr_text and not (expr_text.startswith("(") and expr_text.endswith(")")):
        expr_text = "(" + expr_text + ")"
    doc.replace(s, e, name)
    ls = doc.line_start(first)
    doc.replace(ls, ls, "%s%s = %s\n" % (indent, name, expr_text))
    return _collect_changes([(an, doc)]), {}


def _stmt_bodies(tree):
    for n in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            b = getattr(n, field, None)
            if isinstance(b, list) and b and isinstance(b[0], ast.stmt):
                yield n, b


_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
                ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _bound_names(nodes, include_defs=True, include_imports=True):
    """Names bound by the given statements in their own scope (not nested scopes)."""
    out = []

    def add(n):
        if n not in out:
            out.append(n)

    def visit(node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for d in node.decorator_list:
                visit(d)
            if include_defs:
                add(node.name)
            return
        if isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp,
                             ast.GeneratorExp)):
            return
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            add(node.id)
            return
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if include_imports:
                for a in node.names:
                    if a.name != "*":
                        add(a.asname or a.name.split(".")[0])
            return
        if isinstance(node, ast.ExceptHandler) and node.name:
            add(node.name)
        for c in ast.iter_child_nodes(node):
            visit(c)

    for n in nodes:
        visit(n)
    return out


def _loads(nodes, free_only=False):
    """Name loads in source order; with free_only, skip names bound by an enclosing
    nested scope (lambda/def parameters, comprehension targets, nested-def locals)."""
    found = []

    def visit(n, bound):
        if free_only:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                for d in getattr(n, "decorator_list", []):
                    visit(d, bound)
                for d in list(n.args.defaults) + [k for k in n.args.kw_defaults if k]:
                    visit(d, bound)
                inner = set(bound) | {a.arg for a in _iter_param_nodes(n.args)}
                body = [n.body] if isinstance(n, ast.Lambda) else n.body
                inner |= set(_bound_names(body)) if not isinstance(n, ast.Lambda) else set()
                for b in body:
                    visit(b, inner)
                return
            if isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                inner = set(bound)
                for g in n.generators:
                    visit(g.iter, inner if g is not n.generators[0] else bound)
                    inner |= set(_bound_names([g.target]))
                    for c in g.ifs:
                        visit(c, inner)
                for f in ("elt", "key", "value"):
                    if getattr(n, f, None) is not None:
                        visit(getattr(n, f), inner)
                return
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
            if n.id not in bound:
                found.append(n)
            return
        for c in ast.iter_child_nodes(n):
            visit(c, bound)

    for root in nodes:
        visit(root, frozenset())
    found.sort(key=lambda n: (n.lineno, n.col_offset))
    return found


def extract_function(source, line, col, path, until, name):
    if not _valid_ident(name):
        raise SithError("invalid identifier: %r" % name)
    lines = _split_lines(source)
    an = Analysis(path, ast.parse(""), lines=lines)
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError as exc:
        raise SithError("file has syntax errors: %s" % exc.msg)
    an.tree = tree
    doc = _Doc(an)
    s, e = _selection(doc, lines, line, col, until)
    chosen = None
    for owner, body in _stmt_bodies(tree):
        spans = [(st, doc.span(st)) for st in body]
        sel = [(st, sp) for st, sp in spans if sp[0] < e and sp[1] > s]
        if not sel:
            continue
        first_st, (fs, _fe) = sel[0]
        last_st, (_ls, le) = sel[-1]
        fs = min(fs, doc.boff(_stmt_first_line(first_st), 0) +
                 len(_indent_of(lines[_stmt_first_line(first_st) - 1])))
        if fs != s or le > e:
            continue
        tail = doc.text[le:e]
        if tail.strip() and not re.match(r"^\s*(#[^\n]*)?$", tail):
            continue
        if doc.text[doc.line_start(_stmt_first_line(first_st)):fs].strip():
            continue
        rest = doc.text[le:doc.line_end(last_st.end_lineno)]
        if rest.strip() and not rest.strip().startswith("#"):
            continue
        chosen = (owner, body, [st for st, _ in sel])
        break
    if chosen is None:
        raise SithError("selection must span one or more complete statements")
    owner, body, sel = chosen
    parents = _parent_map(tree)
    encl = owner if isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef,
                                       ast.ClassDef)) else None
    n = owner
    while encl is None and n is not None:
        n = parents.get(n)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            encl = n
    func = encl if isinstance(encl, (ast.FunctionDef, ast.AsyncFunctionDef)) else None
    if any(isinstance(x, (ast.Return, ast.Yield, ast.YieldFrom)) for st in sel
           for x in ast.walk(st)
           if not isinstance(x, _SCOPE_NODES)) and func is not None:
        raise SithError("cannot extract statements containing return/yield")

    # names defined outside the selection in the relevant scope
    sel_ids = set(id(x) for st in sel for x in ast.walk(st))
    if func is not None:
        scope_names = set(a.arg for a in _iter_param_nodes(func.args))
        scope_names.update(_bound_names(_strip_selected(func.body, sel_ids)))
        after_root = func.body
    else:
        scope_names = set(_bound_names(_strip_selected(tree.body, sel_ids),
                                       include_defs=False, include_imports=False))
        after_root = tree.body
    params, assigned = [], []
    for st in sel:
        for ld in _loads([st], free_only=True):
            n_ = ld.id
            if n_ in assigned or n_ in params or n_ not in scope_names:
                continue
            params.append(n_)
        for b in _bound_names([st]):
            if b not in assigned:
                assigned.append(b)

    last = sel[-1]
    end_pos = (last.end_lineno, last.end_col_offset)
    used_after = set()
    for ld in _loads(after_root):
        if (ld.lineno, ld.col_offset) >= end_pos and id(ld) not in sel_ids:
            used_after.add(ld.id)
    rets = [n_ for n_ in assigned if n_ in used_after]

    first_line = _stmt_first_line(sel[0])
    last_line = last.end_lineno
    sel_indent = _indent_of(lines[first_line - 1])
    if encl is not None:
        insert_line = _stmt_first_line(encl)
        base = _indent_of(lines[insert_line - 1])
    else:
        insert_line = first_line
        base = sel_indent
    inner = base + "    "
    body_lines = []
    for l in lines[first_line - 1:last_line]:
        if l.startswith(sel_indent):
            l = l[len(sel_indent):]
        elif not l.strip():
            l = ""
        body_lines.append(inner + l if l.strip() else "")
    if rets:
        body_lines.append(inner + "return " + ", ".join(rets))
    is_async = any(isinstance(x, (ast.Await, ast.AsyncFor, ast.AsyncWith))
                   for st in sel for x in ast.walk(st))
    header = "%s%sdef %s(%s):" % (base, "async " if is_async else "", name, ", ".join(params))
    def_text = "\n".join([header] + body_lines) + "\n\n"
    call = "%s(%s)" % (name, ", ".join(params))
    if is_async:
        call = "await " + call
    if rets:
        call = ", ".join(rets) + " = " + call
    call_text = sel_indent + call + "\n"
    if encl is not None:
        ls = doc.line_start(insert_line)
        doc.replace(ls, ls, def_text)
        doc.replace(doc.line_start(first_line), doc.line_end(last_line), call_text)
    else:
        doc.replace(doc.line_start(first_line), doc.line_end(last_line), def_text + call_text)
    return _collect_changes([(an, doc)]), {}


def _strip_selected(stmts, sel_ids):
    """Copy of statement list with selected statements removed (recursively)."""
    out = []
    for st in stmts:
        if id(st) in sel_ids:
            continue
        has_sel = any(id(x) in sel_ids for x in ast.walk(st))
        if not has_sel:
            out.append(st)
            continue
        # keep non-body parts; recurse into bodies
        shell = []
        for field, value in ast.iter_fields(st):
            if isinstance(value, list) and value and isinstance(value[0], ast.stmt):
                shell.extend(_strip_selected(value, sel_ids))
            elif isinstance(value, list):
                for v in value:
                    if isinstance(v, ast.ExceptHandler):
                        shell.extend(_strip_selected(v.body, sel_ids))
                        if v.name:
                            shell.append(ast.Name(id=v.name, ctx=ast.Store()))
                    elif isinstance(v, ast.AST):
                        shell.append(v)
            elif isinstance(value, ast.AST):
                shell.append(value)
        out.extend(x for x in shell)
    return out


# -- errors


def syntax_errors(source):
    try:
        compile(source, "<file>", "exec", dont_inherit=True)
    except SyntaxError as exc:
        line = exc.lineno or 1
        col = max((exc.offset or 1) - 1, 0)
        end_line = getattr(exc, "end_lineno", None) or line
        end_off = getattr(exc, "end_offset", None)
        end_col = max(end_off - 1, 0) if end_off else col
        if (end_line, end_col) < (line, col):
            end_line, end_col = line, col
        return [{"line": line, "column": col, "until_line": end_line,
                 "until_column": end_col, "message": exc.msg or "invalid syntax"}]
    except ValueError as exc:
        return [{"line": 1, "column": 0, "until_line": 1, "until_column": 0,
                 "message": str(exc)}]
    return []


def render_diff(changed, renames):
    import difflib

    def new_path(rel):
        for old, new in renames.items():
            if rel == old:
                return new
            if rel.startswith(old + "/"):
                return new + rel[len(old):]
        return rel

    out = []
    for old, new in sorted(renames.items()):
        out.append("rename from %s\nrename to %s\n" % (old, new))
    for rel in sorted(changed):
        a, b = changed[rel]
        diff = difflib.unified_diff(a.splitlines(True), b.splitlines(True),
                                    fromfile="a/" + rel, tofile="b/" + new_path(rel))
        for l in diff:
            out.append(l if l.endswith("\n") else l + "\n\\ No newline at end of file\n")
    return "".join(out)


# --------------------------------------------------------------------------- CLI

USAGE = ("usage: python sith.py complete <file> <line> <col> [--fuzzy]\n"
         "       python sith.py infer <file> <line> <col>\n"
         "       python sith.py goto <file> <line> <col> [--follow-imports]\n"
         "       python sith.py signatures <file> <line> <col>\n"
         "       python sith.py references <file> <line> <col> [--scope file|project]\n"
         "       python sith.py search <query>\n"
         "       python sith.py names <file> [--all-scopes]\n"
         "       python sith.py rename <file> <line> <col> --new-name <name> [--diff]\n"
         "       python sith.py inline <file> <line> <col> [--diff]\n"
         "       python sith.py extract-variable <file> <line> <col> --until <l>:<c> --name <n> [--diff]\n"
         "       python sith.py extract-function <file> <line> <col> --until <l>:<c> --name <n> [--diff]\n"
         "       python sith.py errors <file>\n"
         "       python sith.py context <file> <line> <col>\n"
         "       python sith.py env list|find-virtualenvs [--path <dir>]|info [<executable>]\n"
         "       python sith.py project init [<dir>] [--environment <exe>] [--sys-path <p,...>]"
         " [--added-sys-path <p,...>]\n"
         "  (complete/infer/goto/signatures accept --interpreter [--namespaces <file>];\n"
         "   all commands accept --project <dir> and --setting key=value)")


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


_REFACTOR_CMDS = ("rename", "inline", "extract-variable", "extract-function")
_INTERP_CMDS = ("complete", "infer", "goto", "signatures")
_FLAGS = {"--fuzzy": ("complete",), "--follow-imports": ("goto",), "--all-scopes": ("names",),
          "--diff": _REFACTOR_CMDS, "--interpreter": _INTERP_CMDS}
_OPTS = {"--project": None, "--scope": ("references",), "--new-name": ("rename",),
         "--until": ("extract-variable", "extract-function"),
         "--name": ("extract-variable", "extract-function"),
         "--namespaces": _INTERP_CMDS, "--path": ("env",),
         "--environment": ("project",), "--sys-path": ("project",),
         "--added-sys-path": ("project",)}
_CURSOR_CMDS = ("complete", "infer", "goto", "signatures", "references",
                "context") + _REFACTOR_CMDS


def parse_settings(items):
    out = {}
    for item in items:
        key, sep, val = item.partition("=")
        key = key.strip()
        if not sep or key not in DEFAULT_SETTINGS:
            raise SithError("invalid setting: %r" % item)
        out[key] = _parse_bool(val, item)
    return out


def _parse_bool(val, what):
    if isinstance(val, bool):
        return val
    if isinstance(val, str) and val.strip().lower() in ("true", "false"):
        return val.strip().lower() == "true"
    raise SithError("invalid boolean value for setting: %r" % (what,))


def load_namespaces(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except OSError as exc:
        raise SithError("cannot read namespaces file %s: %s" % (path, exc))
    except ValueError as exc:
        raise SithError("invalid namespaces file %s: %s" % (path, exc))
    if not isinstance(data, list) or not all(isinstance(ns, dict) for ns in data):
        raise SithError("namespaces file must be a JSON array of objects")
    out = []
    for ns in data:
        out.append({k: (v if isinstance(v, dict) else {"type": type(v).__name__})
                    for k, v in ns.items() if isinstance(k, str)})
    return out


# --------------------------------------------------------------------------- project config

CONFIG_DEFAULTS = {"environment_path": "", "sys_path": [], "added_sys_path": [],
                   "smart_sys_path": True}


def config_path(root):
    return os.path.join(root, ".sith", "project.json")


def read_config(root):
    p = config_path(root)
    if not os.path.isfile(p):
        return None
    try:
        with open(p, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _str_list(v):
    if isinstance(v, str):
        return [v] if v else []
    if isinstance(v, list):
        return [x for x in v if isinstance(x, str) and x]
    return []


def apply_project_config(root, cli_settings):
    """Compute SETTINGS and SEARCH_PATHS from defaults < project config < CLI settings."""
    global SEARCH_PATHS
    cfg = read_config(root) or {}
    settings = dict(DEFAULT_SETTINGS)
    for k in DEFAULT_SETTINGS:
        if k in cfg:
            try:
                settings[k] = _parse_bool(cfg[k], k)
            except SithError:
                pass
    settings.update(cli_settings)
    SETTINGS.clear()
    SETTINGS.update(settings)

    def absolute(p):
        p = os.path.expanduser(p)
        return os.path.normpath(p if os.path.isabs(p) else os.path.join(root, p))

    explicit = [absolute(p) for p in _str_list(cfg.get("sys_path"))]
    added = [absolute(p) for p in _str_list(cfg.get("added_sys_path"))]
    if explicit:
        base = explicit
    elif settings["smart_sys_path"]:
        base = [root]
    else:
        base = []
    paths = []
    for p in base + added:
        if p not in paths:
            paths.append(p)
    SEARCH_PATHS = paths
    return cfg


def project_init(rest, opts):
    if len(rest) > 3 or len(rest) < 2 or rest[1] != "init":
        raise SithError(USAGE)
    d = os.path.abspath(rest[2] if len(rest) == 3 else os.getcwd())
    if os.path.exists(d) and not os.path.isdir(d):
        raise SithError("not a directory: %s" % d)
    existing = read_config(d)
    cfg = dict(CONFIG_DEFAULTS)
    if existing:
        cfg.update(existing)
    if "--environment" in opts:
        cfg["environment_path"] = opts["--environment"]
    if "--sys-path" in opts:
        cfg["sys_path"] = [p for p in opts["--sys-path"].split(",") if p]
    if "--added-sys-path" in opts:
        cfg["added_sys_path"] = [p for p in opts["--added-sys-path"].split(",") if p]
    try:
        os.makedirs(os.path.join(d, ".sith"), exist_ok=True)
        with open(config_path(d), "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2)
            fh.write("\n")
    except OSError as exc:
        raise SithError("cannot write project config: %s" % exc)
    return {"project": {"path": config_path(d), "config": cfg}}


# --------------------------------------------------------------------------- environments

_PROBE = ("import json, sys, platform; print(json.dumps({'version': platform.python_version(), "
          "'prefix': sys.prefix, 'is_virtualenv': sys.prefix != getattr(sys, 'base_prefix', "
          "getattr(sys, 'real_prefix', sys.prefix)) or hasattr(sys, 'real_prefix'), "
          "'sys_path': sys.path}))")


def probe_python(exe):
    import subprocess
    try:
        proc = subprocess.run([exe, "-c", _PROBE], capture_output=True, timeout=20,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("version"), str):
        return None
    return {"executable": os.path.abspath(exe), "version": data["version"],
            "is_virtualenv": bool(data.get("is_virtualenv")),
            "prefix": data.get("prefix") or "", "sys_path": list(data.get("sys_path") or [])}


def _version_key(v):
    return tuple(int(p) if p.isdigit() else 0 for p in v.split(".")[:3])


def _sort_envs(envs):
    return sorted(envs, key=lambda e: (tuple(-x for x in _version_key(e["version"])),
                                       e["executable"]))


def _public_env(e):
    return {"executable": e["executable"], "version": e["version"],
            "is_virtualenv": e["is_virtualenv"]}


_PY_NAME_RE = re.compile(r"^python(\d+(\.\d+)?)?(\.exe)?$")


def _python_candidates():
    dirs = os.environ.get("PATH", "").split(os.pathsep)
    dirs += ["/usr/bin", "/usr/local/bin", "/opt/homebrew/bin", "/opt/local/bin"]
    seen, out = set(), []
    for d in dirs:
        if not d or d in seen or not os.path.isdir(d):
            continue
        seen.add(d)
        try:
            entries = sorted(os.listdir(d))
        except OSError:
            continue
        for e in entries:
            full = os.path.join(d, e)
            if _PY_NAME_RE.match(e) and os.path.isfile(full) and os.access(full, os.X_OK):
                out.append(os.path.abspath(full))
    if sys.executable:
        out.insert(0, os.path.abspath(sys.executable))
    return out


def env_list():
    envs, seen = [], set()
    for exe in _python_candidates():
        real = os.path.realpath(exe)
        if real in seen:
            continue
        seen.add(real)
        info = probe_python(exe)
        if info is not None:
            envs.append(_public_env(info))
    return _sort_envs(envs)


def _venv_python(d):
    for rel in (("bin", "python"), ("bin", "python3"), ("Scripts", "python.exe")):
        p = os.path.join(d, *rel)
        if os.path.isfile(p):
            return p
    return None


def find_virtualenvs(path=None):
    cands = []
    if path is not None:
        if not os.path.isdir(path):
            raise SithError("directory not found: %s" % path)
        try:
            entries = sorted(os.listdir(path))
        except OSError:
            entries = []
        cands.extend(os.path.join(path, e) for e in entries)
    home = os.path.join(os.path.expanduser("~"), ".virtualenvs")
    if os.path.isdir(home):
        try:
            cands.extend(os.path.join(home, e) for e in sorted(os.listdir(home)))
        except OSError:
            pass
    for base in (os.getcwd(), PROJECT_ROOT):
        if base:
            cands.extend(os.path.join(base, n) for n in (".venv", "venv"))
    envs, seen = [], set()
    for d in cands:
        if not os.path.isdir(d):
            continue
        exe = _venv_python(d)
        if exe is None:
            continue
        exe = os.path.abspath(exe)
        key = os.path.join(os.path.realpath(os.path.dirname(exe)), os.path.basename(exe))
        if key in seen:
            continue
        seen.add(key)
        info = probe_python(exe)
        if info is not None and info["is_virtualenv"]:
            envs.append(_public_env(info))
    return _sort_envs(envs)


def env_info(exe=None):
    if exe is None:
        import shutil
        cfg = read_config(os.getcwd()) or {}
        env_path = cfg.get("environment_path")
        exe = env_path if isinstance(env_path, str) and env_path else (
            shutil.which("python3") or sys.executable)
    if not os.path.isfile(exe):
        raise SithError("python executable not found: %s" % exe)
    info = probe_python(exe)
    if info is None:
        raise SithError("not a valid python executable: %s" % exe)
    return info


def env_command(rest, opts):
    if len(rest) < 2:
        raise SithError(USAGE)
    sub = rest[1]
    if "--path" in opts and sub != "find-virtualenvs":
        raise SithError(USAGE)
    if sub == "list" and len(rest) == 2:
        return {"environments": env_list()}
    if sub == "find-virtualenvs" and len(rest) == 2:
        p = opts.get("--path")
        return {"environments": find_virtualenvs(os.path.abspath(p) if p else None)}
    if sub == "info" and len(rest) in (2, 3):
        return {"environment": env_info(rest[2] if len(rest) == 3 else None)}
    raise SithError(USAGE)


# --------------------------------------------------------------------------- context


def context(source, line, col, path):
    text = source.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    _check_pos(lines, line, col)
    tree = tolerant_parse(lines)
    an = Analysis(path, tree, lines=lines)
    out = []
    body = tree.body
    while True:
        found = None
        for st in _walk_compound(body):
            if not isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if not st.body:
                continue
            end = st.end_lineno or st.lineno
            first = st.body[0].lineno
            if first <= line <= end and (line > st.lineno or first == st.lineno):
                if line == first == st.lineno:
                    bcol = _char_col(an, first, st.body[0].col_offset)
                    if col < bcol:
                        continue
                found = st
        if found is None:
            return out
        out.append({"name": found.name,
                    "type": "class" if isinstance(found, ast.ClassDef) else "function",
                    "line": found.lineno,
                    "column": _char_col(an, found.lineno, found.col_offset)})
        body = found.body


def main(argv):
    global PROJECT_ROOT, NAMESPACES
    args = list(argv)
    flags = set()
    opts = {}
    settings_args = []
    rest = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in _FLAGS:
            flags.add(a)
        elif a == "--setting":
            if i + 1 >= len(args):
                raise SithError(USAGE)
            settings_args.append(args[i + 1])
            i += 1
        elif a in _OPTS:
            if i + 1 >= len(args):
                raise SithError(USAGE)
            opts[a] = args[i + 1]
            i += 1
        else:
            rest.append(a)
        i += 1
    if not rest:
        raise SithError(USAGE)
    cmd = rest[0]
    cli_settings = parse_settings(settings_args)
    if "--namespaces" in opts and "--interpreter" not in flags:
        raise SithError("--namespaces requires --interpreter")
    for f in flags:
        if cmd not in _FLAGS[f]:
            raise SithError(USAGE)
    for o in opts:
        if _OPTS[o] is not None and cmd not in _OPTS[o]:
            raise SithError(USAGE)
    required = {"rename": ("--new-name",), "extract-variable": ("--until", "--name"),
                "extract-function": ("--until", "--name")}
    for o in required.get(cmd, ()):
        if o not in opts:
            raise SithError(USAGE)
    if cmd == "rename" and not _valid_ident(opts["--new-name"]):
        raise SithError("invalid identifier: %r" % opts["--new-name"])
    if cmd.startswith("extract-") and not _valid_ident(opts["--name"]):
        raise SithError("invalid identifier: %r" % opts["--name"])
    if "--scope" in opts and (cmd != "references" or opts["--scope"] not in ("file", "project")):
        raise SithError(USAGE)
    if cmd in _CURSOR_CMDS:
        if len(rest) != 4:
            raise SithError(USAGE)
    elif cmd in ("search", "names", "errors"):
        if len(rest) != 2:
            raise SithError(USAGE)
    elif cmd not in ("env", "project"):
        raise SithError(USAGE)
    if "--project" in opts:
        PROJECT_ROOT = os.path.abspath(opts["--project"])
        if not os.path.isdir(PROJECT_ROOT):
            raise SithError("project directory not found: %s" % PROJECT_ROOT)
    if "--namespaces" in opts:
        NAMESPACES = load_namespaces(opts["--namespaces"])

    if cmd in ("env", "project", "search"):
        apply_project_config(PROJECT_ROOT or os.path.abspath(os.getcwd()), cli_settings)
    if cmd == "env":
        payload = env_command(rest, opts)
    elif cmd == "project":
        payload = project_init(rest, opts)
    elif cmd == "search":
        if PROJECT_ROOT is None:
            PROJECT_ROOT = os.path.abspath(os.getcwd())
        payload = {"definitions": search(rest[1])}
    elif cmd == "errors":
        apply_project_config(PROJECT_ROOT or os.path.dirname(os.path.abspath(rest[1])),
                             cli_settings)
        payload = {"errors": syntax_errors(_read_source(rest[1]))}
    elif cmd == "names":
        path = rest[1]
        source = _read_source(path)
        if PROJECT_ROOT is None:
            PROJECT_ROOT = os.path.dirname(os.path.abspath(path))
        apply_project_config(PROJECT_ROOT, cli_settings)
        payload = {"definitions": names(source, path, "--all-scopes" in flags)}
    else:
        _, path, line_s, col_s = rest
        try:
            line, col = int(line_s), int(col_s)
        except ValueError:
            raise SithError("line and column must be integers")
        source = _read_source(path)
        if PROJECT_ROOT is None:
            PROJECT_ROOT = os.path.dirname(os.path.abspath(path))
        apply_project_config(PROJECT_ROOT, cli_settings)
        if cmd == "complete":
            comps = complete(source, line, col, path, "--fuzzy" in flags)
            if SETTINGS["add_bracket"]:
                for c in comps:
                    if c["type"] in ("function", "class"):
                        c["complete"] += "("
            payload = {"completions": comps}
        elif cmd == "context":
            payload = {"context": context(source, line, col, path)}
        elif cmd == "signatures":
            payload = {"signatures": signatures(source, line, col, path)}
        elif cmd in _REFACTOR_CMDS:
            if cmd == "rename":
                changed, renames = rename(source, line, col, path, opts["--new-name"])
            elif cmd == "inline":
                changed, renames = inline(source, line, col, path)
            else:
                fn = extract_variable if cmd == "extract-variable" else extract_function
                changed, renames = fn(source, line, col, path, _parse_until(opts["--until"]),
                                      opts["--name"])
            if "--diff" in flags:
                sys.stdout.write(render_diff(changed, renames))
                sys.stdout.flush()
                return 0
            payload = {"changed_files": {k: v[1] for k, v in changed.items()},
                       "renames": renames}
        elif cmd == "references":
            payload = {"references": references(source, line, col, path,
                                                opts.get("--scope", "file"))}
        else:
            payload = {"definitions": navigate(cmd, source, line, col, path,
                                               "--follow-imports" in flags)}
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
