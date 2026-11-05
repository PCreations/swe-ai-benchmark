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

    def call(self):
        return None


UNKNOWN = Value()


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

    def call(self):
        if self.kind == "class":
            return RuntimeValue.of_type(self.obj)
        return None


class LocalFunction(Value):
    kind = "function"

    def __init__(self, node, scope):
        self.node = node
        self.scope = scope

    def description(self, name):
        return "def %s(...)" % name

    def attr_names(self):
        return dir(lambda: None)

    def get_attr(self, name):
        return RuntimeValue(getattr(lambda: None, name, None)) if hasattr(lambda: None, name) else None


class LocalClass(Value):
    kind = "class"

    def __init__(self, node, scope):
        self.node = node
        self.scope = scope  # scope in which the class is defined
        self.body_scope = Scope(node, scope, scope.analysis)
        self._bases = None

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
                v = infer(b, self.scope, INF, depth + 1)
                if v is not None and v.kind == "class" and v is not self:
                    self._bases.append(v)
        return self._bases

    def mro(self, seen=None):
        seen = seen if seen is not None else set()
        if id(self) in seen:
            return []
        seen.add(id(self))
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

    def get_attr(self, name):
        for c in self.mro():
            if isinstance(c, LocalClass):
                d = c.body_scope.definitions_dict(INF).get(name)
                if d is not None:
                    return d.value()
            else:
                v = c.get_attr(name)
                if v is not None:
                    return v
        if hasattr(object, name):
            return RuntimeValue(getattr(object, name))
        return None

    def call(self):
        return LocalInstance(self)


class LocalInstance(Value):
    kind = "instance"

    def __init__(self, cls):
        self.cls = cls

    def description(self, name):
        return "instance of " + self.cls.name

    def _self_attrs(self):
        out = {}
        for c in reversed(self.cls.mro()):
            if not isinstance(c, LocalClass):
                continue
            for st in c.node.body:
                if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)) and st.name == "__init__":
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
                        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
                            targets = [(node.target, getattr(node, "value", None))]
                        for t, val in targets:
                            if (isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name)
                                    and t.value.id == selfname):
                                out[t.attr] = (val, fscope, node.lineno)
        return out

    def attr_names(self):
        return self.cls.attr_names() + list(self._self_attrs().keys())

    def get_attr(self, name):
        v = self.cls.get_attr(name)
        if v is not None:
            return v
        sa = self._self_attrs().get(name)
        if sa is not None:
            val, scope, line = sa
            if val is None:
                return UNKNOWN
            return infer(val, scope, line, 1) or UNKNOWN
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
        d = self.analysis.module_scope.definitions_dict(INF).get(name)
        if d is not None:
            return d.value()
        sub = self.analysis.resolve_submodule(name)
        return sub

    def public_names(self):
        return [n for n in self.attr_names() if not n.startswith("_")]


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
        return module_value.public_names()
    if isinstance(module_value, RuntimeValue) and module_value.kind == "module":
        all_ = getattr(module_value.obj, "__all__", None)
        if isinstance(all_, (list, tuple)) and all(isinstance(x, str) for x in all_):
            return list(all_)
        return [n for n in module_value.attr_names() if not n.startswith("_")]
    return []


# --------------------------------------------------------------------------- definitions & scopes


class Definition:
    def __init__(self, name, kind, lineno, scope, node=None, value_expr=None,
                 alias=None, fixed_value=None):
        self.name = name
        self.kind = kind
        self.lineno = lineno
        self.scope = scope
        self.node = node
        self.value_expr = value_expr
        self.alias = alias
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
                return UNKNOWN
            return infer(self.value_expr, self.scope, self.lineno - 1 if self.lineno else INF,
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
        v = self.value()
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


class Scope:
    def __init__(self, node, parent, analysis):
        self.node = node
        self.parent = parent
        self.analysis = analysis
        self._defs = None

    def definitions(self):
        if self._defs is None:
            self._defs = []
            node = self.node
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                for a in _iter_param_nodes(node.args):
                    self._defs.append(Definition(a.arg, "param", node.lineno, self, node=node))
            body = node.body if isinstance(node.body, list) else []
            self._collect(body)
        return self._defs

    def _add(self, name, kind, stmt, **kw):
        self._defs.append(Definition(name, kind, stmt.lineno, self, **kw))

    def _add_target(self, target, value, stmt):
        if isinstance(target, ast.Name):
            self._add(target.id, "assign", stmt, value_expr=value)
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
                self._add_target(st.target, st.value, st)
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
                        self._add(h.name, "assign", h)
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
                        self._add(n.target.id, "assign", st, value_expr=n.value)

    def definitions_dict(self, line):
        """name -> last Definition visible at `line` in this scope (star imports expanded)."""
        out = {}
        for d in self.definitions():
            if d.lineno > line:
                continue
            if d.kind == "star":
                mod = self.analysis.resolve_module(d.node.module, d.node.level)
                if mod is None:
                    continue
                for n in star_names(mod):
                    v = mod.get_attr(n)
                    out.pop(n, None)
                    out[n] = Definition(n, "star_member", d.lineno, self,
                                        fixed_value=v if v is not None else UNKNOWN)
                continue
            out.pop(d.name, None)
            out[d.name] = d
        return out

    def chain(self):
        """Scopes searched for name lookup, innermost first."""
        out = [self]
        s = self.parent
        while s is not None:
            if not isinstance(s.node, ast.ClassDef):
                out.append(s)
            s = s.parent
        return out

    def lookup(self, name, line, depth=0):
        for s in self.chain():
            d = s.definitions_dict(line).get(name)
            if d is not None:
                return d.value(depth)
        if name in BUILTIN_NAMES:
            return RuntimeValue(getattr(builtins, name))
        return None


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
        if base is None:
            return None
        return base.get_attr(expr.attr)
    if isinstance(expr, ast.Call):
        f = infer(expr.func, scope, line, depth + 1)
        if f is None:
            return None
        return f.call()
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Mod) and isinstance(
            expr.left, ast.Constant) and isinstance(expr.left.value, str):
        return RuntimeValue.of_type(str)
    if isinstance(expr, ast.Compare):
        return RuntimeValue.of_type(bool)
    if isinstance(expr, ast.Lambda):
        return RuntimeValue(lambda: None)
    return None


# --------------------------------------------------------------------------- analysis


class Analysis:
    def __init__(self, path, tree, module_cache=None):
        self.path = path
        self.dir = os.path.dirname(os.path.abspath(path))
        self.tree = tree
        self.module_scope = Scope(tree, None, self)
        self.module_cache = module_cache if module_cache is not None else {}
        self.is_package = os.path.basename(path) == "__init__.py"

    # -- module resolution
    def _local_module(self, base_dir, dotted):
        parts = dotted.split(".")
        d = base_dir
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            pkg_init = os.path.join(d, part, "__init__.py")
            modfile = os.path.join(d, part + ".py")
            if last:
                if os.path.isfile(pkg_init):
                    return pkg_init
                if os.path.isfile(modfile):
                    return modfile
                return None
            if os.path.isfile(pkg_init):
                d = os.path.join(d, part)
            else:
                return None
        return None

    def _load_local(self, path):
        path = os.path.abspath(path)
        if path in self.module_cache:
            return self.module_cache[path]
        try:
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
        except (OSError, UnicodeDecodeError):
            self.module_cache[path] = None
            return None
        mod = LocalModule(None)
        self.module_cache[path] = mod
        tree = tolerant_parse(src.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
        mod.analysis = Analysis(path, tree, self.module_cache)
        return mod

    def resolve_module(self, dotted, level=0):
        if level:
            base = self.dir
            for _ in range(level - 1):
                base = os.path.dirname(base)
            if not dotted:
                init = os.path.join(base, "__init__.py")
                return self._load_local(init) if os.path.isfile(init) else None
            p = self._local_module(base, dotted)
            return self._load_local(p) if p else None
        if not dotted:
            return None
        p = self._local_module(self.dir, dotted)
        if p:
            return self._load_local(p)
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
        p = self._local_module(self.dir, name)
        return self._load_local(p) if p else None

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
    analysis = Analysis(path, tree)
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
            v = value.get_attr(n)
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


# --------------------------------------------------------------------------- CLI

USAGE = "usage: python sith.py complete <file> <line> <col> [--fuzzy]"


def main(argv):
    args = list(argv)
    fuzzy = False
    if "--fuzzy" in args:
        fuzzy = True
        args = [a for a in args if a != "--fuzzy"]
    if len(args) != 4 or args[0] != "complete":
        raise SithError(USAGE)
    _, path, line_s, col_s = args
    try:
        line, col = int(line_s), int(col_s)
    except ValueError:
        raise SithError("line and column must be integers")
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
    if source.startswith("﻿"):
        source = source[1:]
    comps = complete(source, line, col, path, fuzzy)
    sys.stdout.write(json.dumps({"completions": comps}, separators=(",", ":")) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
    try:
        sys.exit(main(sys.argv[1:]))
    except SithError as exc:
        sys.stderr.write("error: %s\n" % exc)
        sys.exit(1)
