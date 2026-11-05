#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool (completions)."""

import ast
import builtins
import importlib
import inspect
import json
import keyword
import os
import sys

# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------


class Value:
    """Base class for inferred values."""


class PyObj(Value):
    """A real runtime object (module, class, function, constant...)."""

    def __init__(self, obj, name=None):
        self.obj = obj
        self.name = name


class PyInst(Value):
    """An instance of a runtime class (e.g. a str literal)."""

    def __init__(self, cls):
        self.cls = cls


class LocalModule(Value):
    def __init__(self, ctx, name):
        self.ctx = ctx
        self.name = name


class LocalClass(Value):
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope  # scope in which the class is defined


class LocalInst(Value):
    def __init__(self, cls):
        self.cls = cls


class LocalFunc(Value):
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------


def _indent_of(line):
    return line[: len(line) - len(line.lstrip(" \t"))]


def tolerant_parse(source, replace_line=None):
    """Parse source, neutralising broken lines until it parses."""
    lines = source.split("\n")
    state = [0] * len(lines)

    def bump(idx):
        state[idx] += 1
        if state[idx] == 1:
            lines[idx] = _indent_of(lines[idx]) + "pass"
        else:
            lines[idx] = ""

    if replace_line is not None and 0 <= replace_line < len(lines):
        lines[replace_line] = _indent_of(lines[replace_line]) + "pass"
        state[replace_line] = 1

    for _ in range(3 * len(lines) + 10):
        try:
            return ast.parse("\n".join(lines))
        except (SyntaxError, ValueError) as e:
            lineno = getattr(e, "lineno", None)
            if not lineno or lineno < 1:
                break
            idx = min(lineno, len(lines)) - 1
            if state[idx] < 2 and lines[idx].strip():
                bump(idx)
                continue
            j = idx
            while j >= 0 and (state[j] >= 2 or not lines[j].strip()):
                j -= 1
            if j < 0:
                break
            bump(j)
        except Exception:
            break
    return ast.Module(body=[], type_ignores=[])


# ---------------------------------------------------------------------------
# Scopes
# ---------------------------------------------------------------------------

FUNC_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPE_TYPES = FUNC_TYPES + (ast.ClassDef,)
INF = float("inf")


class Scope:
    def __init__(self, node, parent, ctx):
        self.node = node
        self.parent = parent
        self.ctx = ctx
        self.kind = (
            "module" if isinstance(node, ast.Module)
            else "class" if isinstance(node, ast.ClassDef)
            else "function"
        )
        self.bindings = {}  # name -> list of (line, binding)
        self.children = {}  # node id -> Scope
        self._collect()

    def add(self, name, line, binding):
        self.bindings.setdefault(name, []).append((line, binding))

    def lookup_here(self, name, line=INF):
        best = None
        for bline, binding in self.bindings.get(name, ()):
            if bline <= line and (best is None or bline >= best[0]):
                best = (bline, binding)
        return best

    def visible(self, line=INF):
        out = {}
        for name, entries in self.bindings.items():
            best = None
            for bline, binding in entries:
                if bline <= line and (best is None or bline >= best[0]):
                    best = (bline, binding)
            if best is not None:
                out[name] = best
        return out

    # -- collection --------------------------------------------------------

    def _collect(self):
        node = self.node
        if isinstance(node, FUNC_TYPES):
            a = node.args
            params = list(getattr(a, "posonlyargs", [])) + list(a.args) + list(a.kwonlyargs)
            if a.vararg:
                params.append(a.vararg)
            if a.kwarg:
                params.append(a.kwarg)
            for i, p in enumerate(params):
                self.add(p.arg, node.lineno, ("param", (node, i)))
        self._stmts(node.body)

    def _stmts(self, stmts):
        for s in stmts:
            self._stmt(s)

    def _target(self, t, line, value=None):
        if isinstance(t, ast.Name):
            self.add(t.id, line, ("assign", value))
        elif isinstance(t, (ast.Tuple, ast.List)):
            for e in t.elts:
                self._target(e, line, None)
        elif isinstance(t, ast.Starred):
            self._target(t.value, line, None)

    def _stmt(self, s):
        line = s.lineno
        if isinstance(s, FUNC_TYPES):
            self.add(s.name, line, ("def", s))
            self.children[id(s)] = Scope(s, self, self.ctx)
        elif isinstance(s, ast.ClassDef):
            self.add(s.name, line, ("class", s))
            self.children[id(s)] = Scope(s, self, self.ctx)
        elif isinstance(s, ast.Assign):
            for t in s.targets:
                self._target(t, line, s.value)
        elif isinstance(s, ast.AnnAssign):
            self._target(s.target, line, s.value)
        elif isinstance(s, ast.AugAssign):
            if isinstance(s.target, ast.Name) and not self.lookup_here(s.target.id):
                self._target(s.target, line, None)
        elif isinstance(s, ast.Import):
            for alias in s.names:
                if alias.asname:
                    self.add(alias.asname, line, ("import", alias.name))
                else:
                    top = alias.name.split(".")[0]
                    self.add(top, line, ("import", top))
        elif isinstance(s, ast.ImportFrom):
            mod = s.module or ""
            for alias in s.names:
                if alias.name == "*":
                    for name, binding in star_bindings(self.ctx, mod, s.level):
                        self.add(name, line, binding)
                else:
                    self.add(alias.asname or alias.name, line,
                             ("from", (mod, alias.name, s.level)))
        elif isinstance(s, (ast.For, ast.AsyncFor)):
            self._target(s.target, line, None)
            self._stmts(s.body)
            self._stmts(s.orelse)
        elif isinstance(s, (ast.While, ast.If)):
            self._stmts(s.body)
            self._stmts(s.orelse)
        elif isinstance(s, (ast.With, ast.AsyncWith)):
            for item in s.items:
                if item.optional_vars is not None:
                    self._target(item.optional_vars, line, None)
            self._stmts(s.body)
        elif isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
            self._stmts(s.body)
            for h in s.handlers:
                if h.name:
                    self.add(h.name, h.lineno, ("assign", None))
                self._stmts(h.body)
            self._stmts(s.orelse)
            self._stmts(s.finalbody)
        elif type(s).__name__ == "Match":
            for case in s.cases:
                self._stmts(case.body)


# ---------------------------------------------------------------------------
# Module context and module resolution
# ---------------------------------------------------------------------------

_LOCAL_CACHE = {}


class ModuleCtx:
    def __init__(self, path, tree):
        self.path = path
        self.dir = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
        self.tree = tree
        self.scope = None

    def build(self):
        self.scope = Scope(self.tree, None, self)
        return self


def find_local_module(base_dir, dotted):
    parts = [p for p in dotted.split(".") if p]
    if not parts:
        init = os.path.join(base_dir, "__init__.py")
        return init if os.path.isfile(init) else None
    p = os.path.join(base_dir, *parts)
    if os.path.isfile(p + ".py"):
        return p + ".py"
    if os.path.isdir(p):
        init = os.path.join(p, "__init__.py")
        return init if os.path.isfile(init) else p
    return None


def load_local_module(path, name):
    key = os.path.abspath(path)
    if key in _LOCAL_CACHE:
        return _LOCAL_CACHE[key]
    if os.path.isdir(path):
        ctx = ModuleCtx(os.path.join(path, "__init__.py"), ast.Module(body=[], type_ignores=[]))
    else:
        try:
            with open(path, "rb") as f:
                src = f.read().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            src = ""
        ctx = ModuleCtx(path, tolerant_parse(src))
    mod = LocalModule(ctx, name)
    _LOCAL_CACHE[key] = mod
    ctx.build()
    return mod


def resolve_module(ctx, dotted, level=0):
    base = ctx.dir
    if level > 0:
        for _ in range(level - 1):
            base = os.path.dirname(base)
        path = find_local_module(base, dotted)
        return load_local_module(path, dotted) if path else None
    path = find_local_module(base, dotted)
    if path:
        return load_local_module(path, dotted)
    try:
        return PyObj(importlib.import_module(dotted), dotted)
    except BaseException:
        return None


def star_bindings(ctx, mod, level):
    m = resolve_module(ctx, mod, level)
    out = []
    if isinstance(m, LocalModule):
        for name, (_, binding) in m.ctx.scope.visible().items():
            if not name.startswith("_"):
                out.append((name, ("ext", (m.ctx.scope, name))))
    elif isinstance(m, PyObj):
        names = getattr(m.obj, "__all__", None)
        if not isinstance(names, (list, tuple)):
            names = [n for n in dir(m.obj) if not n.startswith("_")]
        for name in names:
            try:
                out.append((name, ("value", PyObj(getattr(m.obj, name), name))))
            except Exception:
                pass
    return out


# ---------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------

_LITERAL_TYPES = {
    ast.List: list, ast.ListComp: list,
    ast.Dict: dict, ast.DictComp: dict,
    ast.Set: set, ast.SetComp: set,
    ast.Tuple: tuple, ast.JoinedStr: str,
    ast.GeneratorExp: type(x for x in ()),
}


class Inferrer:
    def __init__(self):
        self.stack = set()

    def lookup(self, name, scope, line=INF):
        start = scope
        s = scope
        first = True
        while s is not None:
            if s.kind == "class" and not first:
                s = s.parent
                continue
            lim = line if (first or s.kind == "module") else INF
            found = s.lookup_here(name, lim)
            if found is not None:
                return found[1], s
            first = False
            s = s.parent
        if hasattr(builtins, name):
            return ("value", PyObj(getattr(builtins, name), name)), None
        _ = start
        return None, None

    def binding_value(self, binding, scope):
        kind, data = binding
        key = (id(binding), id(scope))
        if key in self.stack:
            return None
        self.stack.add(key)
        try:
            return self._binding_value(kind, data, scope)
        except Exception:
            return None
        finally:
            self.stack.discard(key)

    def _binding_value(self, kind, data, scope):
        if kind == "value":
            return data
        if kind == "def":
            return LocalFunc(data, scope)
        if kind == "class":
            return LocalClass(data, scope)
        if kind == "import":
            return resolve_module(scope.ctx, data)
        if kind == "from":
            mod, attr, level = data
            m = resolve_module(scope.ctx, mod, level)
            if m is None:
                return None
            v = self.attribute(m, attr)
            if v is None and isinstance(m, LocalModule):
                sub = (mod + "." + attr) if mod else attr
                return resolve_module(scope.ctx, sub, level)
            return v
        if kind == "ext":
            mscope, name = data
            found = mscope.lookup_here(name)
            return self.binding_value(found[1], mscope) if found else None
        if kind == "param":
            fnode, idx = data
            decos = {getattr(d, "id", None) for d in fnode.decorator_list}
            cls_scope = scope.parent
            if (idx == 0 and cls_scope is not None and cls_scope.kind == "class"
                    and "staticmethod" not in decos):
                cls = LocalClass(cls_scope.node, cls_scope.parent)
                return cls if "classmethod" in decos else LocalInst(cls)
            return None
        if kind == "assign":
            if data is None:
                return None
            v = self.infer(data, scope, getattr(data, "lineno", INF))
            return v
        return None

    def infer(self, expr, scope, line=INF):
        if isinstance(expr, ast.Constant):
            return PyInst(type(expr.value))
        for t, cls in _LITERAL_TYPES.items():
            if isinstance(expr, t):
                return PyInst(cls)
        if isinstance(expr, ast.Name):
            binding, s = self.lookup(expr.id, scope, line)
            if binding is None:
                return None
            if s is None:
                return binding[1]
            return self.binding_value(binding, s)
        if isinstance(expr, ast.Attribute):
            base = self.infer(expr.value, scope, line)
            return self.attribute(base, expr.attr) if base is not None else None
        if isinstance(expr, ast.Call):
            f = self.infer(expr.func, scope, line)
            if isinstance(f, LocalClass):
                return LocalInst(f)
            if isinstance(f, PyObj) and inspect.isclass(f.obj):
                return PyInst(f.obj)
            return None
        if isinstance(expr, ast.Subscript):
            return None
        return None

    # -- attributes ---------------------------------------------------------

    def class_mro(self, cls, seen=None):
        """Yield LocalClass or runtime classes in MRO-ish order."""
        seen = seen if seen is not None else set()
        if id(cls.node) in seen:
            return []
        seen.add(id(cls.node))
        out = [cls]
        for b in cls.node.bases:
            bv = self.infer(b, cls.scope, cls.node.lineno)
            if isinstance(bv, LocalClass):
                out.extend(self.class_mro(bv, seen))
            elif isinstance(bv, PyObj) and inspect.isclass(bv.obj) and bv.obj is not object:
                out.append(bv.obj)
        return out

    def class_scope(self, cls):
        return cls.scope.children.get(id(cls.node)) or Scope(cls.node, cls.scope, cls.scope.ctx)

    def instance_attrs(self, cls):
        """Return dict name -> (binding, scope) for self.X assignments in __init__."""
        out = {}
        cscope = self.class_scope(cls)
        for st in cls.node.body:
            if isinstance(st, FUNC_TYPES) and st.name == "__init__":
                args = list(getattr(st.args, "posonlyargs", [])) + list(st.args.args)
                if not args:
                    continue
                selfname = args[0].arg
                fscope = cscope.children.get(id(st)) or Scope(st, cscope, cscope.ctx)
                for n in ast.walk(st):
                    targets = []
                    value = None
                    if isinstance(n, ast.Assign):
                        targets, value = n.targets, n.value
                    elif isinstance(n, (ast.AnnAssign, ast.AugAssign)):
                        targets, value = [n.target], n.value
                    for t in targets:
                        elts = t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t]
                        for e in elts:
                            if (isinstance(e, ast.Attribute) and isinstance(e.value, ast.Name)
                                    and e.value.id == selfname and e.attr not in out):
                                v = value if len(elts) == 1 else None
                                out[e.attr] = (("assign", v), fscope)
        return out

    def members(self, value):
        """Return dict name -> callable producing (type, description)."""
        out = {}
        if isinstance(value, PyObj):
            obj = value.obj
            is_mod = inspect.ismodule(obj)
            try:
                names = dir(obj)
            except Exception:
                names = []
            for n in names:
                if is_mod and n.startswith("_"):
                    continue
                out[n] = ("pyattr", obj, n)
        elif isinstance(value, PyInst):
            try:
                names = dir(value.cls)
            except Exception:
                names = []
            for n in names:
                out[n] = ("pyattr", value.cls, n)
        elif isinstance(value, LocalModule):
            for n, (_, b) in value.ctx.scope.visible().items():
                if not n.startswith("_"):
                    out[n] = ("bind", b, value.ctx.scope)
        elif isinstance(value, (LocalClass, LocalInst)):
            cls = value if isinstance(value, LocalClass) else value.cls
            mro = self.class_mro(cls)
            if isinstance(value, LocalInst):
                for c in mro:
                    if isinstance(c, LocalClass):
                        for n, (b, s) in self.instance_attrs(c).items():
                            out.setdefault(n, ("bind", b, s))
            for c in mro:
                if isinstance(c, LocalClass):
                    cs = self.class_scope(c)
                    for n, (_, b) in cs.visible().items():
                        out.setdefault(n, ("bind", b, cs))
                else:
                    for n in dir(c):
                        out.setdefault(n, ("pyattr", c, n))
        return out

    def member_value(self, entry):
        if entry[0] == "pyattr":
            _, obj, n = entry
            try:
                return PyObj(inspect.getattr_static(obj, n) if False else getattr(obj, n), n)
            except Exception:
                return None
        _, b, s = entry
        return self.binding_value(b, s)

    def attribute(self, value, attr):
        if isinstance(value, PyObj):
            try:
                return PyObj(getattr(value.obj, attr), attr)
            except Exception:
                return None
        if isinstance(value, PyInst):
            try:
                return PyObj(getattr(value.cls, attr), attr)
            except Exception:
                return None
        if isinstance(value, LocalModule):
            found = value.ctx.scope.lookup_here(attr)
            if found:
                return self.binding_value(found[1], value.ctx.scope)
            sub = find_local_module(value.ctx.dir, attr) if value.ctx.path.endswith("__init__.py") else None
            return load_local_module(sub, attr) if sub else None
        if isinstance(value, (LocalClass, LocalInst)):
            entry = self.members(value).get(attr)
            return self.member_value(entry) if entry else None
        return None


# ---------------------------------------------------------------------------
# Describing values
# ---------------------------------------------------------------------------


def describe_value(name, value):
    if isinstance(value, LocalModule):
        return "module", "module " + value.name
    if isinstance(value, LocalClass):
        return "class", "class " + value.node.name
    if isinstance(value, LocalFunc):
        return "function", "def %s(...)" % value.node.name
    if isinstance(value, LocalInst):
        return "instance", "instance of " + value.cls.node.name
    if isinstance(value, PyInst):
        return "instance", "instance of " + getattr(value.cls, "__name__", "object")
    if isinstance(value, PyObj):
        obj = value.obj
        if inspect.ismodule(obj):
            return "module", "module " + (value.name or name)
        if inspect.isclass(obj):
            return "class", "class " + name
        if inspect.isroutine(obj) or callable(obj):
            return "function", "def %s(...)" % name
        return "instance", "instance of " + type(obj).__name__
    return "statement", "statement"


def describe_binding(inf, name, binding, scope):
    kind = binding[0]
    if kind == "param":
        return "param", "param " + name
    if kind == "import":
        v = inf.binding_value(binding, scope)
        if v is None:
            return "module", "module " + binding[1]
        t, _ = describe_value(name, v)
        return t, "module " + binding[1] if t == "module" else describe_value(name, v)[1]
    v = inf.binding_value(binding, scope) if scope is not None else binding[1]
    return describe_value(name, v)


# ---------------------------------------------------------------------------
# Completion
# ---------------------------------------------------------------------------


def is_ident_char(ch):
    return ch == "_" or ch.isalnum()


def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    n, p = name.lower(), prefix.lower()
    if not fuzzy:
        return n.startswith(p)
    it = iter(n)
    return all(ch in it for ch in p)


def find_scope(scope, line):
    for st_id, child in scope.children.items():
        node = child.node
        start = node.lineno
        if node.decorator_list:
            start = min(start, min(d.lineno for d in node.decorator_list))
        end = getattr(node, "end_lineno", None) or start
        if node.lineno < line <= end:
            return find_scope(child, line)
    return scope


_EXPR_OK = (ast.Name, ast.Attribute, ast.Call, ast.Subscript, ast.Constant, ast.List,
            ast.Dict, ast.Set, ast.Tuple, ast.JoinedStr, ast.ListComp, ast.DictComp,
            ast.SetComp, ast.GeneratorExp)


def parse_receiver(text):
    for i in range(len(text)):
        cand = text[i:].strip()
        if not cand:
            break
        try:
            node = ast.parse(cand, mode="eval").body
        except Exception:
            continue
        if isinstance(node, _EXPR_OK):
            return node
    return None


def group_key(name, is_kw):
    if is_kw:
        g = 3
    elif name.startswith("__") and name.endswith("__"):
        g = 2
    elif name.startswith("_"):
        g = 1
    else:
        g = 0
    return (g, name.lower(), name)


def complete(path, source, line, col, fuzzy):
    lines = source.split("\n")
    cur = lines[line - 1]
    before = cur[:col]
    j = len(before)
    while j > 0 and is_ident_char(before[j - 1]):
        j -= 1
    prefix = before[j:]
    rest = before[:j].rstrip()

    tree = tolerant_parse(source, replace_line=line - 1)
    ctx = ModuleCtx(path, tree).build()
    scope = find_scope(ctx.scope, line)
    inf = Inferrer()

    results = []
    if rest.endswith(".") and not (prefix and prefix[0].isdigit()):
        recv = parse_receiver(rest[:-1])
        value = inf.infer(recv, scope, line) if recv is not None else None
        if value is not None:
            for n, entry in inf.members(value).items():
                if not matches(n, prefix, fuzzy):
                    continue
                if entry[0] == "bind":
                    t, d = describe_binding(inf, n, entry[1], entry[2])
                else:
                    t, d = describe_value(n, inf.member_value(entry))
                results.append((n, t, d, False))
    else:
        if prefix and prefix[0].isdigit():
            return []
        seen = {}
        s = scope
        first = True
        while s is not None:
            if s.kind == "class" and not first:
                s = s.parent
                continue
            lim = line if (first or s.kind == "module") else INF
            for n, (_, b) in s.visible(lim).items():
                if n not in seen and matches(n, prefix, fuzzy):
                    seen[n] = describe_binding(inf, n, b, s)
            first = False
            s = s.parent
        for n in dir(builtins):
            if n not in seen and matches(n, prefix, fuzzy):
                seen[n] = describe_value(n, PyObj(getattr(builtins, n), n))
        for n, (t, d) in seen.items():
            results.append((n, t, d, False))
        for kw in keyword.kwlist:
            if kw not in seen and matches(kw, prefix, fuzzy):
                results.append((kw, "keyword", kw, True))

    results.sort(key=lambda r: group_key(r[0], r[3]))
    out = []
    for n, t, d, _ in results:
        out.append({"name": n, "complete": n[len(prefix):], "type": t, "description": d})
    return out


def fail(msg):
    sys.stderr.write("error: %s\n" % msg)
    sys.exit(1)


def main(argv):
    args = [a for a in argv if a != "--fuzzy"]
    fuzzy = len(args) != len(argv)
    if len(args) != 4 or args[0] != "complete":
        fail("usage: sith.py complete <file> <line> <col> [--fuzzy]")
    _, path, line_s, col_s = args
    try:
        line, col = int(line_s), int(col_s)
    except ValueError:
        fail("line and column must be integers")
    if not os.path.isfile(path):
        fail("not a regular file: %s" % path)
    try:
        with open(path, "rb") as f:
            source = f.read().decode("utf-8")
    except UnicodeDecodeError:
        fail("file is not valid UTF-8: %s" % path)
    except OSError as e:
        fail("cannot read %s: %s" % (path, e))
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    lines = source.split("\n")
    if line < 1 or line > len(lines):
        fail("line out of range")
    if col < 0 or col > len(lines[line - 1]):
        fail("column out of range")
    # Avoid local files shadowing stdlib modules when importing.
    script_dir = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if p not in ("", ".", script_dir)]
    try:
        comps = complete(path, source, line, col, fuzzy)
    except RecursionError:
        comps = []
    sys.stdout.write(json.dumps({"completions": comps}, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
