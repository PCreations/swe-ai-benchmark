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
    def __init__(self, ctx):
        self.ctx = ctx

    def members(self):
        scope = self.ctx.module_scope
        out = {}
        for d in scope.all_star_members():
            if not d.name.startswith("_"):
                out[d.name] = d
        for name, defs in scope.defs.items():
            if name.startswith("_") or not defs:
                continue
            out[name] = defs[-1]
        return out


class FuncValue(Value):
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope

    def members(self):
        return RealValue(types.FunctionType).members()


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
        for stmt in self.node.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == "__init__":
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
                                if a.attr not in result or expr is not None:
                                    result[a.attr] = Def(a.attr, "assign", sub, fscope, expr)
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
        if self._value is _MISSING:
            self._value = None
            if _infer_depth[0] > MAX_DEPTH:
                return None
            _infer_depth[0] += 1
            try:
                self._value = self._compute()
            except RecursionError:
                self._value = None
            except Exception:
                self._value = None
            finally:
                _infer_depth[0] -= 1
        return self._value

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


def collect_defs(stmts, scope, out):
    for s in stmts:
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(Def(s.name, "func", s, scope))
            continue
        if isinstance(s, ast.ClassDef):
            out.append(Def(s.name, "class", s, scope))
            continue
        if isinstance(s, ast.Assign):
            for t in s.targets:
                direct = isinstance(t, ast.Name)
                for n in _names_in_target(t):
                    out.append(Def(n, "assign", s, scope, s.value if direct else None))
        elif isinstance(s, ast.AnnAssign):
            if isinstance(s.target, ast.Name):
                out.append(Def(s.target.id, "assign", s, scope, s.value))
        elif isinstance(s, (ast.For, ast.AsyncFor)):
            for n in _names_in_target(s.target):
                out.append(Def(n, "assign", s, scope, None))
        elif isinstance(s, (ast.With, ast.AsyncWith)):
            for item in s.items:
                if item.optional_vars is not None:
                    for n in _names_in_target(item.optional_vars):
                        out.append(Def(n, "assign", s, scope, None))
        elif isinstance(s, ast.Import):
            for a in s.names:
                if a.asname:
                    out.append(Def(a.asname, "import", s, scope, a.name))
                else:
                    first = a.name.split(".")[0]
                    out.append(Def(first, "import", s, scope, first))
        elif isinstance(s, ast.ImportFrom):
            for a in s.names:
                if a.name == "*":
                    out.append(Def("*", "star", s, scope, (s.module or "", s.level)))
                else:
                    out.append(Def(a.asname or a.name, "from", s, scope,
                                   (s.module or "", s.level, a.name)))
        if isinstance(s, ast.Try) or (hasattr(ast, "TryStar") and isinstance(s, ast.TryStar)):
            collect_defs(s.body, scope, out)
            for h in s.handlers:
                if h.name:
                    out.append(Def(h.name, "except", h, scope, h.type))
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
                    out.append(Def(p.arg, "param", None, self, (node, i)))
                if a.vararg:
                    out.append(Def(a.vararg.arg, "param", None, self, (node, -1)))
                for p in a.kwonlyargs:
                    out.append(Def(p.arg, "param", None, self, (node, -1)))
                if a.kwarg:
                    out.append(Def(a.kwarg.arg, "param", None, self, (node, -1)))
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
        module, level = star.extra
        m = resolve_module(module, level, self.ctx)
        if m is None:
            return []
        out = []
        try:
            members = m.members()
        except Exception:
            return []
        for n, d in members.items():
            if n.startswith("_"):
                continue
            out.append((n, d))
        return out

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

    def _compute(self):
        return self.target.value()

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


def lookup(name, scope, pos):
    s = scope
    first = True
    while s is not None:
        if first or not s.is_class:
            d = s.find(name, pos)
            if d is not None:
                return d
        first = False
        s = s.parent
    return builtin_def(name)


# ---------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------

_LITERAL_TYPES = {
    ast.List: list, ast.ListComp: list, ast.Tuple: tuple, ast.Dict: dict,
    ast.DictComp: dict, ast.Set: set, ast.SetComp: set, ast.JoinedStr: str,
    ast.GeneratorExp: types.GeneratorType,
}


def infer(expr, scope, pos):
    if _infer_depth[0] > MAX_DEPTH:
        return None
    _infer_depth[0] += 1
    try:
        return _infer(expr, scope, pos)
    except RecursionError:
        return None
    finally:
        _infer_depth[0] -= 1


def _infer(expr, scope, pos):
    if isinstance(expr, ast.Constant):
        return InstanceValue(RealValue(type(expr.value)))
    for t, py in _LITERAL_TYPES.items():
        if isinstance(expr, t):
            return InstanceValue(RealValue(py))
    if isinstance(expr, ast.Name):
        d = lookup(expr.id, scope, pos)
        return d.value() if d is not None else None
    if isinstance(expr, ast.Attribute):
        base = infer(expr.value, scope, pos)
        if base is None:
            return None
        m = base.get_member(expr.attr)
        return m.value() if m is not None else None
    if isinstance(expr, ast.Call):
        f = infer(expr.func, scope, pos)
        if isinstance(f, ClassValue):
            return InstanceValue(f)
        if isinstance(f, RealValue) and inspect.isclass(f.obj):
            return InstanceValue(f)
        return None
    if isinstance(expr, ast.BinOp):
        left = infer(expr.left, scope, pos)
        right = infer(expr.right, scope, pos)
        if (isinstance(left, InstanceValue) and isinstance(right, InstanceValue)
                and isinstance(left.cls, RealValue) and isinstance(right.cls, RealValue)
                and left.cls.obj is right.cls.obj
                and left.cls.obj in (str, list, tuple, int, float, bytes)):
            return left
        return None
    return None


# ---------------------------------------------------------------------------
# Module resolution
# ---------------------------------------------------------------------------

class ModuleCtx:
    def __init__(self, path, text, tree=None):
        self.path = path
        self.dir = os.path.dirname(os.path.abspath(path))
        self.tree = tree if tree is not None else parse_tolerant(text)
        self.module_scope = Scope(self.tree, None, self)


_static_cache = {}
_real_cache = {}


def _static_module_at(base, dotted):
    parts = [p for p in dotted.split(".") if p] if dotted else []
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
            mod = StaticModule.__new__(StaticModule)
            _static_cache[c] = mod
            mod.ctx = ModuleCtx(c, text)
            return mod
    return None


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


def resolve_module(dotted, level, ctx):
    if level and level > 0:
        base = ctx.dir
        for _ in range(level - 1):
            base = os.path.dirname(base)
        return _static_module_at(base, dotted)
    if not dotted:
        return None
    local = _static_module_at(ctx.dir, dotted)
    if local is not None:
        return local
    return _real_module(dotted)


def resolve_from(module, level, name, ctx):
    m = resolve_module(module, level, ctx)
    if m is not None:
        d = m.get_member(name) if not isinstance(m, StaticModule) else _static_member(m, name)
        if d is not None:
            v = d.value()
            if v is not None:
                return v
    sub = (module + "." + name) if module else name
    return resolve_module(sub, level, ctx)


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
    scope = find_scope_chain(ctx, lines, line, col)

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
        value = infer(expr, scope, (line, col))
        if value is None:
            return []
        try:
            members = value.members()
        except Exception:
            members = {}
        for n, d in members.items():
            if matches(n, prefix, fuzzy):
                items.append((n, d))
        keywords = []
    else:
        for n, d in visible_names(scope, line, col).items():
            if matches(n, prefix, fuzzy):
                items.append((n, d))
        keywords = [k for k in keyword.kwlist if matches(k, prefix, fuzzy)]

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


def main(argv):
    args = list(argv)
    fuzzy = False
    if "--fuzzy" in args:
        fuzzy = True
        args = [a for a in args if a != "--fuzzy"]
    if len(args) != 4 or args[0] != "complete":
        raise UsageError("usage: python sith.py complete <file> <line> <col> [--fuzzy]")
    _, path, line_s, col_s = args
    try:
        line = int(line_s)
        col = int(col_s)
    except ValueError:
        raise UsageError("line and column must be integers")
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
    if text.startswith("﻿"):
        text = text[1:]
    try:
        results = complete(path, text, line, col, fuzzy)
    except UsageError:
        raise
    except Exception:
        # Analysis must be tolerant: never fail on valid input because of an
        # inference problem; fall back to no completions.
        results = []
    sys.stdout.write(json.dumps({"completions": results}, separators=(",", ":"),
                                ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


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
