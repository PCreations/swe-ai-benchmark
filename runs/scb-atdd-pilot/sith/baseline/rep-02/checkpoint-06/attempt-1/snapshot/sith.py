#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool (autocompletion)."""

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
import sys
import tokenize
import types

KEYWORDS = sorted(k for k in keyword.kwlist if not k.startswith("__"))
KEYWORD_SET = set(KEYWORDS)
BLOCKED_IMPORTS = {"antigravity", "this", "__hello__", "__phello__"}
MAX_DEPTH = 40

# Runtime configuration (populated by main()).
DEFAULT_SETTINGS = {"case_insensitive": True, "dynamic_params": True,
                    "smart_sys_path": True, "add_bracket": False}
SETTINGS = dict(DEFAULT_SETTINGS)
CLI_SETTINGS = {}
NAMESPACES = []
_PROJECT_CACHE = {}


def load_project_config(root):
    """Return the parsed .sith/project.json of root (or {})."""
    if root is None:
        return {}
    root = os.path.realpath(root)
    if root in _PROJECT_CACHE:
        return _PROJECT_CACHE[root]
    cfg = {}
    p = os.path.join(root, ".sith", "project.json")
    if os.path.isfile(p):
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg = data
        except (OSError, ValueError):
            cfg = {}
    _PROJECT_CACHE[root] = cfg
    return cfg


def effective_settings(root):
    st = dict(DEFAULT_SETTINGS)
    cfg = load_project_config(root)
    for k in DEFAULT_SETTINGS:
        if isinstance(cfg.get(k), bool):
            st[k] = cfg[k]
    st.update(CLI_SETTINGS)
    return st


def apply_settings(root):
    SETTINGS.clear()
    SETTINGS.update(effective_settings(root))


class SithError(Exception):
    pass


# ---------------------------------------------------------------------------
# Tolerant parsing
# ---------------------------------------------------------------------------

def _indent_of(line):
    return len(line) - len(line.lstrip(" \t"))


def _is_blank(line):
    s = line.strip()
    return not s or s.startswith("#")


def _next_nonblank(lines, idx):
    for j in range(idx + 1, len(lines)):
        if not _is_blank(lines[j]):
            return j
    return None


_DEF_RE = re.compile(r"^(\s*)(async\s+def|def)\s+([A-Za-z_]\w*)")
_CLASS_RE = re.compile(r"^(\s*)class\s+([A-Za-z_]\w*)")


def _patch_line(lines, idx):
    """Replace line idx with something syntactically harmless."""
    line = lines[idx]
    ind = line[: _indent_of(line)]
    stripped = line.strip()
    nxt = _next_nonblank(lines, idx)
    has_body = nxt is not None and _indent_of(lines[nxt]) > len(ind)
    if has_body:
        m = _DEF_RE.match(line)
        if m:
            kw = "async def" if m.group(2).startswith("async") else "def"
            return ind + "%s %s(*args, **kwargs):" % (kw, m.group(3))
        m = _CLASS_RE.match(line)
        if m:
            return ind + "class %s:" % m.group(2)
        if stripped.endswith(":") or stripped.split(" ")[0] in (
            "if", "elif", "else", "for", "while", "try", "except", "finally",
            "with", "async",
        ):
            return ind + "if True:"
        return ind + "pass"
    if not stripped:
        return ""
    return ind + "pass"


def _line_depths(lines):
    """Bracket depth at the start of each line (strings/comments skipped)."""
    depths = []
    depth = 0
    quote = None
    for line in lines:
        depths.append(depth if quote is None else max(depth, 1))
        i = 0
        n = len(line)
        while i < n:
            c = line[i]
            if quote:
                if c == "\\":
                    i += 2
                    continue
                if line.startswith(quote, i):
                    i += len(quote)
                    quote = None
                    continue
                i += 1
                continue
            if c == "#":
                break
            if c in "\"'":
                if line.startswith(c * 3, i):
                    quote = c * 3
                    i += 3
                else:
                    quote = c
                    i += 1
                continue
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth = max(0, depth - 1)
            i += 1
        if quote is not None and len(quote) == 1:
            quote = None
    return depths


def tolerant_parse(source):
    try:
        return ast.parse(source)
    except (SyntaxError, ValueError):
        pass
    except Exception:
        pass
    lines = source.split("\n")
    patched = set()
    for _ in range(max(50, len(lines) * 3)):
        try:
            return ast.parse("\n".join(lines))
        except SyntaxError as e:
            lineno = e.lineno
            msg = (e.msg or "").lower()
            if lineno is None or lineno < 1:
                break
            idx = min(lineno, len(lines)) - 1
            depths = _line_depths(lines)
            if depths[idx] > 0:
                j = idx
                while j > 0 and depths[j] > 0:
                    j -= 1
                if (j, "patch") not in patched:
                    patched.add((j, "patch"))
                    lines[j] = _patch_line(lines, j)
                    continue
            if "expected an indented block" in msg:
                # find opener before idx and give it an inline body
                j = idx - 1
                while j >= 0 and _is_blank(lines[j]):
                    j -= 1
                if j >= 0 and (j, "body") not in patched:
                    patched.add((j, "body"))
                    lines[j] = lines[j].rstrip() + " pass"
                    continue
            if "unexpected indent" in msg or "unindent" in msg:
                if (idx, "blank") not in patched:
                    patched.add((idx, "blank"))
                    lines[idx] = ""
                    continue
            if (idx, "patch") not in patched:
                patched.add((idx, "patch"))
                new = _patch_line(lines, idx)
                if new != lines[idx]:
                    lines[idx] = new
                    continue
            if (idx, "blank") not in patched:
                patched.add((idx, "blank"))
                if lines[idx] != "":
                    lines[idx] = ""
                    continue
            # error persists on this line: patch the previous non-blank line
            j = idx - 1
            while j >= 0 and (lines[j].strip() == "" or (j, "patch") in patched):
                j -= 1
            if j < 0:
                break
            patched.add((j, "patch"))
            lines[j] = _patch_line(lines, j)
        except (ValueError, Exception):
            break
    # last resort: progressively shorter prefixes
    orig = source.split("\n")
    n = len(orig)
    while n > 0:
        n -= 1
        try:
            return ast.parse("\n".join(orig[:n]))
        except Exception:
            continue
    return ast.parse("")


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

class ModuleVal:
    def __init__(self, name, real=None, info=None):
        self.name = name
        self.real = real
        self.info = info


class ClassVal:
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope  # defining scope

    @property
    def name(self):
        return self.node.name


class PyClassVal:
    def __init__(self, cls):
        self.cls = cls

    @property
    def name(self):
        return getattr(self.cls, "__name__", "object")


class InstanceVal:
    def __init__(self, cls):
        self.cls = cls


class FuncVal:
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope


class PyFuncVal:
    def __init__(self, obj):
        self.obj = obj


class RuntimeVal:
    """A value known only from an interpreter namespace."""

    def __init__(self, key, entry):
        self.key = key
        self.entry = entry if isinstance(entry, dict) else {}

    @property
    def type(self):
        t = self.entry.get("type")
        return t if isinstance(t, str) and t else "object"

    @property
    def name(self):
        n = self.entry.get("name")
        return n if isinstance(n, str) and n else self.key

    @property
    def attributes(self):
        a = self.entry.get("attributes")
        if isinstance(a, list):
            return [x for x in a if isinstance(x, str)]
        return None

    def py_type(self):
        t = getattr(builtins, self.type, None)
        return t if inspect.isclass(t) else None


def namespace_lookup(name):
    """First namespace entry defining `name` (first match wins)."""
    for ns in NAMESPACES:
        if isinstance(ns, dict) and name in ns:
            return RuntimeVal(name, ns[name])
    return None


def namespace_names():
    out = {}
    for ns in NAMESPACES:
        if not isinstance(ns, dict):
            continue
        for k, v in ns.items():
            if k not in out:
                out[k] = RuntimeVal(k, v)
    return out


def wrap_pyobj(obj):
    if isinstance(obj, types.ModuleType):
        return ModuleVal(obj.__name__, real=obj)
    if inspect.isclass(obj):
        return PyClassVal(obj)
    if inspect.isroutine(obj):
        return PyFuncVal(obj)
    return InstanceVal(PyClassVal(type(obj)))


def vkey(v):
    if isinstance(v, ModuleVal):
        if v.info is not None:
            return ("m", id(v.info))
        if v.real is not None:
            return ("m", id(v.real))
        return ("m", v.name)
    if isinstance(v, ClassVal):
        return ("c", id(v.node))
    if isinstance(v, PyClassVal):
        return ("pc", id(v.cls))
    if isinstance(v, InstanceVal):
        return ("i",) + vkey(v.cls)
    if isinstance(v, FuncVal):
        return ("f", id(v.node))
    if isinstance(v, PyFuncVal):
        return ("pf", id(v.obj))
    if isinstance(v, RuntimeVal):
        return ("rt", v.key, id(v.entry))
    return ("o", id(v))


def uniq(vals):
    seen = set()
    out = []
    for v in vals:
        if v is None:
            continue
        k = vkey(v)
        if k not in seen:
            seen.add(k)
            out.append(v)
    return out


def none_instance():
    return InstanceVal(PyClassVal(type(None)))


def is_none_val(v):
    return isinstance(v, InstanceVal) and isinstance(v.cls, PyClassVal) \
        and v.cls.cls is type(None)


def _is_property(fn):
    for d in fn.decorator_list:
        if isinstance(d, ast.Name) and d.id in ("property", "cached_property"):
            return True
        if isinstance(d, ast.Attribute) and d.attr in ("cached_property",):
            return True
    return False


_BUILTIN_RETURNS = {
    "len": int, "repr": str, "hash": int, "id": int, "sorted": list, "input": str,
    "ord": int, "chr": str, "hex": str, "oct": str, "bin": str, "isinstance": bool,
    "issubclass": bool, "callable": bool, "hasattr": bool, "format": str,
    "ascii": str, "dir": list, "globals": dict, "locals": dict, "vars": dict, "open": io.TextIOWrapper,
}


def describe_value(name, val):
    if isinstance(val, RuntimeVal):
        return val.type, "%s (runtime)" % val.type
    if isinstance(val, ModuleVal):
        return "module", "module %s" % name
    if isinstance(val, (ClassVal, PyClassVal)):
        return "class", "class %s" % name
    if isinstance(val, (FuncVal, PyFuncVal)):
        return "function", "def %s(...)" % name
    if isinstance(val, InstanceVal):
        return "instance", "instance of %s" % val.cls.name
    return "statement", "statement"


# ---------------------------------------------------------------------------
# Scopes and bindings
# ---------------------------------------------------------------------------

class Binding:
    __slots__ = ("name", "lineno", "kind", "node", "data", "scope", "stmt")

    def __init__(self, name, lineno, kind, node, data, scope, stmt=None):
        self.stmt = stmt
        self.name = name
        self.lineno = lineno
        self.kind = kind
        self.node = node
        self.data = data
        self.scope = scope


class Scope:
    def __init__(self, kind, node, parent, module):
        self.kind = kind  # 'module' | 'function' | 'class'
        self.node = node
        self.parent = parent
        self.module = module
        self._bindings = None

    @property
    def bindings(self):
        if self._bindings is None:
            self._bindings = []
            BindingCollector(self).collect()
        return self._bindings

    def add(self, name, lineno, kind, node, data=None, stmt=None):
        self._bindings.append(Binding(name, lineno, kind, node, data, self, stmt))

    def end_line(self):
        return getattr(self.node, "end_lineno", None) or 10 ** 9


class BindingCollector:
    def __init__(self, scope):
        self.scope = scope
        self.stmt = scope.node

    def add(self, *a, **k):
        k["stmt"] = self.stmt
        self.scope.add(*a, **k)

    def collect(self):
        node = self.scope.node
        if self.scope.kind == "function":
            args = node.args
            allargs = list(getattr(args, "posonlyargs", [])) + list(args.args)
            for i, a in enumerate(allargs):
                self.add(a.arg, node.lineno, "param", a, ("pos", i))
            if args.vararg:
                self.add(args.vararg.arg, node.lineno, "param", args.vararg, ("var", 0))
            for a in args.kwonlyargs:
                self.add(a.arg, node.lineno, "param", a, ("kw", 0))
            if args.kwarg:
                self.add(args.kwarg.arg, node.lineno, "param", args.kwarg, ("kwarg", 0))
        self.visit_body(node.body)

    def visit_body(self, body):
        for s in body:
            self.visit_stmt(s)

    def walrus(self, node):
        stack = [node]
        while stack:
            n = stack.pop()
            if isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name):
                self.add(n.target.id, n.lineno, "assign", n, n.value)
            if isinstance(n, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef,
                              ast.ClassDef)):
                continue
            for c in ast.iter_child_nodes(n):
                if isinstance(c, ast.expr) or isinstance(c, ast.comprehension):
                    stack.append(c)

    def target(self, t, value, kind, lineno):
        if isinstance(t, ast.Name):
            self.add(t.id, lineno, kind, t, value)
        elif isinstance(t, (ast.Tuple, ast.List)):
            vals = None
            if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(t.elts) \
                    and not any(isinstance(e, ast.Starred) for e in t.elts):
                vals = value.elts
            for i, e in enumerate(t.elts):
                self.target(e, vals[i] if vals else None, kind, lineno)
        elif isinstance(t, ast.Starred):
            self.target(t.value, None, kind, lineno)

    def visit_stmt(self, s):
        ln = s.lineno
        self.stmt = s
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self.add(s.name, ln, "def", s)
            return
        if isinstance(s, ast.ClassDef):
            self.add(s.name, ln, "class", s)
            return
        if isinstance(s, ast.Import):
            for a in s.names:
                if a.asname:
                    self.add(a.asname, ln, "import", s, a.name)
                else:
                    self.add(a.name.split(".")[0], ln, "import", s, a.name.split(".")[0])
            return
        if isinstance(s, ast.ImportFrom):
            for a in s.names:
                if a.name == "*":
                    self.add("*", ln, "star", s, (s.module, s.level or 0))
                else:
                    self.add(a.asname or a.name, ln, "from", s,
                             (s.module, s.level or 0, a.name))
            return
        if isinstance(s, ast.Assign):
            self.walrus(s.value)
            for t in s.targets:
                self.target(t, s.value, "assign", ln)
            return
        if isinstance(s, ast.AnnAssign):
            if s.value is not None:
                self.walrus(s.value)
            if isinstance(s.target, ast.Name):
                self.add(s.target.id, ln, "annassign", s, (s.value, s.annotation))
            return
        if isinstance(s, ast.AugAssign):
            if isinstance(s.target, ast.Name):
                name = s.target.id
                if not any(b.name == name for b in self.scope._bindings):
                    self.add(name, ln, "statement", s)
            return
        if isinstance(s, (ast.For, ast.AsyncFor)):
            self.walrus(s.iter)
            self.target(s.target, None, "statement", ln)
            self.visit_body(s.body)
            self.visit_body(s.orelse)
            return
        if isinstance(s, (ast.While, ast.If)):
            self.walrus(s.test)
            self.visit_body(s.body)
            self.visit_body(s.orelse)
            return
        if isinstance(s, (ast.With, ast.AsyncWith)):
            for it in s.items:
                self.walrus(it.context_expr)
                if it.optional_vars is not None:
                    self.target(it.optional_vars, None, "statement", ln)
            self.visit_body(s.body)
            return
        if isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
            self.visit_body(s.body)
            for h in s.handlers:
                self.stmt = h
                if h.name:
                    self.add(h.name, h.lineno, "except", h, h.type)
                self.visit_body(h.body)
            self.visit_body(s.orelse)
            self.visit_body(s.finalbody)
            return
        if type(s).__name__ == "Match":
            self.walrus(s.subject)
            for c in s.cases:
                self.stmt = c
                for n in ast.walk(c.pattern):
                    nm = getattr(n, "name", None)
                    if isinstance(nm, str):
                        self.add(nm, c.pattern.lineno, "statement", n)
                self.visit_body(c.body)
            return
        if isinstance(s, (ast.Expr, ast.Return)):
            if s.value is not None:
                self.walrus(s.value)
            return


# ---------------------------------------------------------------------------
# Flow analysis (reaching definitions + narrowing constraints)
# ---------------------------------------------------------------------------

class _Found(Exception):
    def __init__(self, state, cons):
        Exception.__init__(self)
        self.state = state
        self.cons = cons


def _union(*states):
    out = []
    seen = set()
    for st in states:
        for b in st:
            if id(b) not in seen:
                seen.add(id(b))
                out.append(b)
    return out


def _common(*conss):
    if not conss:
        return []
    res = list(conss[0])
    for c in conss[1:]:
        n = 0
        while n < len(res) and n < len(c) and res[n] is c[n]:
            n += 1
        res = res[:n]
    return res


def _same(a, b):
    return len(a) == len(b) and all(x is y for x, y in zip(a, b))


def _end(n):
    return getattr(n, "end_lineno", None) or n.lineno


_TERMINATORS = (ast.Return, ast.Raise, ast.Continue, ast.Assert)


def scope_summary(scope):
    """id(stmt) -> (names bound inside, has terminator) for compound stmts;
    simple statements map to None-equivalent (absent) unless terminators."""
    summ = getattr(scope, "_summary", None)
    if summ is not None:
        return summ
    summ = {}
    by_stmt = {}
    for b in scope.bindings:
        by_stmt.setdefault(id(b.stmt), set()).add(b.name)

    def visit(s):
        names = set(by_stmt.get(id(s), ()))
        term = isinstance(s, _TERMINATORS)
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            summ[id(s)] = (names, False)
            return names, False
        for field in ("body", "orelse", "finalbody", "handlers", "cases"):
            for c in getattr(s, field, None) or []:
                n2, t2 = visit(c)
                names |= n2
                term = term or t2
        summ[id(s)] = (names, term)
        return names, term

    for st in scope.node.body:
        visit(st)
    scope._summary = summ
    return summ


class FlowWalker:
    def __init__(self, name, by_stmt, pos, summary=None):
        self.summary = summary
        self.name = name
        self.by_stmt = by_stmt
        self.pos = pos

    def run(self, body, init):
        try:
            st, cons, _ = self.block(body, list(init), [], self.pos)
            return st, cons
        except _Found as f:
            return f.state, f.cons

    def header(self, s, state, cons):
        bs = self.by_stmt.get(id(s))
        if bs:
            return [bs[-1]], []
        return state, cons

    @staticmethod
    def contains(nodes, pos):
        if pos is None or not nodes:
            return False
        return nodes[0].lineno <= pos <= _end(nodes[-1])

    def cond(self, t, positive):
        name = self.name
        if isinstance(t, ast.UnaryOp) and isinstance(t.op, ast.Not):
            return self.cond(t.operand, not positive)
        if isinstance(t, ast.Call) and isinstance(t.func, ast.Name) \
                and t.func.id == "isinstance" and len(t.args) == 2 \
                and isinstance(t.args[0], ast.Name) and t.args[0].id == name:
            return [("isinstance", t.args[1], positive)]
        if isinstance(t, ast.Compare) and len(t.ops) == 1:
            left, right = t.left, t.comparators[0]
            if isinstance(left, ast.Constant) and left.value is None:
                left, right = right, left
            if isinstance(left, ast.Name) and left.id == name \
                    and isinstance(right, ast.Constant) and right.value is None:
                op = t.ops[0]
                if isinstance(op, (ast.Is, ast.Eq)):
                    return [("none", None, positive)]
                if isinstance(op, (ast.IsNot, ast.NotEq)):
                    return [("none", None, not positive)]
            return []
        if isinstance(t, ast.BoolOp):
            out = []
            if isinstance(t.op, ast.And) and positive:
                for v in t.values:
                    out.extend(self.cond(v, True))
            elif isinstance(t.op, ast.Or) and not positive:
                for v in t.values:
                    out.extend(self.cond(v, False))
            return out
        if isinstance(t, ast.Name) and t.id == name and positive:
            return [("none", None, False)]
        return []

    def block(self, body, state, cons, pos):
        summ = self.summary
        for s in body:
            if pos is not None and s.lineno >= pos:
                raise _Found(state, cons)
            if summ is not None and (pos is None or _end(s) < pos) \
                    and id(s) not in self.by_stmt:
                info = summ.get(id(s))
                if info is None or (self.name not in info[0] and not info[1]):
                    continue
            state, cons, term = self.stmt(s, state, cons, pos)
            if term:
                return state, cons, True
        return state, cons, False

    def descend(self, body, state, cons, pos):
        st, cs, _ = self.block(body, state, cons, pos)
        raise _Found(st, cs)

    def stmt(self, s, state, cons, pos):
        inside = pos is not None and s.lineno < pos <= _end(s)
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if inside:
                raise _Found(state, cons)
            st, cs = self.header(s, state, cons)
            return st, cs, False
        if isinstance(s, ast.If):
            state, cons = self.header(s, state, cons)
            pc = self.cond(s.test, True)
            nc = self.cond(s.test, False)
            if self.contains(s.body, pos):
                self.descend(s.body, state, cons + pc, pos)
            if self.contains(s.orelse, pos):
                self.descend(s.orelse, state, cons + nc, pos)
            if inside:
                raise _Found(state, cons)
            sb, cb, tb = self.block(s.body, state, cons + pc, None)
            so, co, to = self.block(s.orelse, state, cons + nc, None)
            if tb and to:
                return state, cons, True
            if tb:
                return so, co, False
            if to:
                return sb, cb, False
            return _union(sb, so), _common(cb, co), False
        if isinstance(s, (ast.For, ast.AsyncFor, ast.While)):
            state, cons = self.header(s, state, cons)
            pc = self.cond(s.test, True) if isinstance(s, ast.While) else []
            sb, cb, tb = self.block(s.body, state, cons + pc, None)
            entry = _union(state, sb)
            econs = cons if _same(entry, state) else []
            if self.contains(s.body, pos):
                self.descend(s.body, entry, econs + pc, pos)
            if self.contains(s.orelse, pos):
                self.descend(s.orelse, entry, econs, pos)
            if inside:
                raise _Found(entry, econs)
            so, co, to = self.block(s.orelse, entry, econs, None)
            return so, co, False
        if isinstance(s, (ast.With, ast.AsyncWith)):
            state, cons = self.header(s, state, cons)
            if self.contains(s.body, pos):
                self.descend(s.body, state, cons, pos)
            if inside:
                raise _Found(state, cons)
            return self.block(s.body, state, cons, None)
        if isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
            if self.contains(s.body, pos):
                self.descend(s.body, state, cons, pos)
            sb, cb, tb = self.block(s.body, state, cons, None)
            mid = _union(state, sb)
            mcons = cons if _same(mid, state) else []
            results = []
            for h in s.handlers:
                hs, hc = self.header(h, mid, mcons)
                if pos is not None and h.lineno <= pos and (
                        not h.body or pos < h.body[0].lineno):
                    raise _Found(mid, mcons)
                if self.contains(h.body, pos):
                    self.descend(h.body, hs, hc, pos)
                r = self.block(h.body, hs, hc, None)
                if not r[2]:
                    results.append(r)
            if self.contains(s.orelse, pos):
                self.descend(s.orelse, sb, cb, pos)
            if not tb:
                r = self.block(s.orelse, sb, cb, None)
                if not r[2]:
                    results.insert(0, r)
            if results:
                st = _union(*[r[0] for r in results])
                cs = _common(*[r[1] for r in results])
                term = False
            else:
                st, cs, term = mid, mcons, True
            if self.contains(s.finalbody, pos):
                self.descend(s.finalbody, _union(mid, st), [], pos)
            if inside:
                raise _Found(_union(mid, st), [])
            sf, cf, tf = self.block(s.finalbody, st, cs, None)
            return sf, cf, tf or term
        if type(s).__name__ == "Match":
            state, cons = self.header(s, state, cons)
            results = [(state, cons)]
            for c in s.cases:
                hs, hc = self.header(c, state, cons)
                if self.contains(c.body, pos):
                    self.descend(c.body, hs, hc, pos)
                r = self.block(c.body, hs, hc, None)
                if not r[2]:
                    results.append(r)
            if inside:
                raise _Found(state, cons)
            return (_union(*[r[0] for r in results]),
                    _common(*[r[1] for r in results]), False)
        # simple statement
        if inside:
            raise _Found(state, cons)
        state, cons = self.header(s, state, cons)
        if isinstance(s, ast.Assert):
            cons = cons + self.cond(s.test, True)
        if isinstance(s, (ast.Return, ast.Raise, ast.Continue)):
            return state, cons, True
        return state, cons, False


# ---------------------------------------------------------------------------
# Analyzer
# ---------------------------------------------------------------------------

class ModuleInfo:
    def __init__(self, analyzer, path, source, tree, name):
        self.analyzer = analyzer
        self.path = path
        self.dir = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
        self.source = source
        self.tree = tree
        self.name = name
        self.scope = Scope("module", tree, None, self)
        self.scopes = {id(tree): self.scope}
        self.pkgdir = os.path.dirname(self.path) if path and \
            os.path.basename(path) == "__init__.py" else None
        self.namespace = False
        self.is_stub = bool(path) and path.endswith(".pyi")
        self.py_info = None

    def scope_for(self, node, parent):
        sc = self.scopes.get(id(node))
        if sc is None:
            kind = "class" if isinstance(node, ast.ClassDef) else "function"
            sc = Scope(kind, node, parent, self)
            self.scopes[id(node)] = sc
        return sc


def list_module_dir(d):
    """Importable module names in directory d -> path."""
    out = {}
    try:
        entries = sorted(os.listdir(d))
    except OSError:
        return out
    for e in entries:
        full = os.path.join(d, e)
        if os.path.isdir(full):
            if e.isidentifier() and e != "__pycache__":
                init = os.path.join(full, "__init__.py")
                out[e] = init if os.path.isfile(init) else full
        elif e.endswith(".py"):
            n = e[:-3]
            if n.isidentifier() and n != "__init__" and n not in out:
                out[n] = full
    return out


_STDLIB_CACHE = None


def stdlib_names():
    """Top-level standard library module names for the running interpreter."""
    global _STDLIB_CACHE
    if _STDLIB_CACHE is not None:
        return _STDLIB_CACHE
    names = set(getattr(sys, "stdlib_module_names", ()) or ())
    names.update(sys.builtin_module_names)
    if not getattr(sys, "stdlib_module_names", None):
        try:
            import sysconfig
            dirs = {sysconfig.get_paths().get("stdlib"),
                    sysconfig.get_paths().get("platstdlib")}
        except Exception:
            dirs = set()
        for d in dirs:
            if not d or not os.path.isdir(d):
                continue
            dyn = os.path.join(d, "lib-dynload")
            for base in (d, dyn):
                try:
                    entries = os.listdir(base)
                except OSError:
                    continue
                for e in entries:
                    full = os.path.join(base, e)
                    if e in ("site-packages", "dist-packages", "__pycache__",
                             "test", "idlelib", "lib2to3", "turtledemo"):
                        if e in ("site-packages", "dist-packages", "__pycache__"):
                            continue
                    if os.path.isdir(full):
                        if e.isidentifier() and os.path.isfile(
                                os.path.join(full, "__init__.py")):
                            names.add(e)
                    else:
                        m = re.match(r"^([A-Za-z_]\w*)(\.[\w.-]*)?\.(py|so|pyd)$", e)
                        if m:
                            names.add(m.group(1))
    names = {n for n in names if n.isidentifier()}
    names -= BLOCKED_IMPORTS
    names.discard("__main__")
    _STDLIB_CACHE = names
    return names


def _norm(p):
    return os.path.normcase(os.path.abspath(p))


def _within(path, root):
    path, root = _norm(path), _norm(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


class Analyzer:
    def __init__(self, root=None):
        self.static_modules = {}
        self.guard = set()
        self.depth = 0
        self.root = os.path.realpath(root) if root else os.path.realpath(os.getcwd())
        apply_settings(self.root)
        self.paths = self.compute_paths()

    def compute_paths(self):
        cfg = load_project_config(self.root)

        def norm_list(v):
            if isinstance(v, str):
                v = [v]
            if not isinstance(v, list):
                return []
            out = []
            for x in v:
                if isinstance(x, str) and x:
                    x = os.path.expanduser(x)
                    if not os.path.isabs(x):
                        x = os.path.join(self.root, x)
                    out.append(os.path.realpath(x))
            return out

        explicit = norm_list(cfg.get("sys_path"))
        added = norm_list(cfg.get("added_sys_path"))
        if explicit:
            base = explicit
        elif SETTINGS.get("smart_sys_path", True):
            base = [self.root]
        else:
            base = []
        out = []
        for p in base + added:
            if p not in out:
                out.append(p)
        return out

    # ---------------- module loading ----------------
    def dotted_name(self, path, fallback):
        try:
            rp = os.path.relpath(path, self.root).replace(os.sep, "/")
        except ValueError:
            return fallback
        if rp.startswith("../") or rp == "..":
            return fallback
        stub = rp.endswith(".pyi")
        if rp.endswith(".py"):
            rp = rp[:-3]
        elif stub:
            rp = rp[:-4]
        parts = [x for x in rp.split("/") if x and x != "."]
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        if stub and len(parts) > 1 and parts[0] == "stubs":
            parts = parts[1:]
        return ".".join(parts) or fallback

    def load_static(self, path, name=None):
        path = os.path.abspath(path)
        if path in self.static_modules:
            return self.static_modules[path]
        if os.path.isdir(path):
            info = ModuleInfo(self, path, "", ast.parse(""),
                              self.dotted_name(path, name or os.path.basename(path)))
            info.dir = path
            info.pkgdir = path
            info.namespace = True
            self.static_modules[path] = info
            return info
        try:
            with open(path, "rb") as f:
                src = f.read().decode("utf-8-sig", "replace")
        except Exception:
            return None
        src = "\n".join(re.split(r"\r\n|\r|\n", src))
        info = ModuleInfo(self, path, src, tolerant_parse(src),
                          self.dotted_name(path, name or os.path.splitext(
                              os.path.basename(path))[0]))
        self.static_modules[path] = info
        return info

    @staticmethod
    def find_in_dir(d, part):
        """Locate module `part` inside directory d (package > module > namespace)."""
        p = os.path.join(d, part)
        init = os.path.join(p, "__init__.py")
        if os.path.isfile(init):
            return init
        if os.path.isfile(p + ".py"):
            return p + ".py"
        if os.path.isdir(p) and part.isidentifier() and part != "__pycache__":
            return p
        return None

    def find_local(self, base_dir, dotted):
        parts = [p for p in dotted.split(".") if p]
        if not parts:
            init = os.path.join(base_dir, "__init__.py")
            if os.path.isfile(init):
                return init
            return base_dir if os.path.isdir(base_dir) else None
        d = base_dir
        found = None
        for i, part in enumerate(parts):
            found = self.find_in_dir(d, part)
            if found is None:
                return None
            if i < len(parts) - 1:
                if os.path.isdir(found):
                    d = found
                elif os.path.basename(found) == "__init__.py":
                    d = os.path.dirname(found)
                else:
                    return None
        return found

    def module_from_path(self, path, name):
        info = self.load_static(path, name)
        if info is None:
            return None
        return ModuleVal(info.name, info=info)

    def resolve_relative_dir(self, level, from_module):
        if from_module is None:
            return None
        d = from_module.dir
        for _ in range(level - 1):
            d = os.path.dirname(d)
        if not _within(d, self.root):
            return None
        return d

    def load_module(self, name, level, from_module):
        """Return ModuleVal or None."""
        if level and level > 0:
            d = self.resolve_relative_dir(level, from_module)
            if d is None:
                return None
            path = self.find_local(d, name or "")
            if path:
                return self.module_from_path(path, name or os.path.basename(d))
            return None
        if not name:
            return None
        for d in self.paths:
            path = self.find_local(d, name)
            if path:
                return self.module_from_path(path, name)
        for d in self.paths:
            if self.find_local(d, name.split(".")[0]):
                sp = self.find_stub_only(name)
                if sp:
                    return self.module_from_path(sp, name)
                return None  # top-level package is local; submodule missing
        r = self.import_real(name)
        if r is None:
            sp = self.find_stub_only(name)
            if sp:
                return self.module_from_path(sp, name)
        return r

    # ---------------- stubs ----------------
    def _stub_candidates(self, dotted):
        parts = [p for p in dotted.split(".") if p]
        if not parts:
            return []
        base = os.path.join(self.root, "stubs", *parts)
        return [base + ".pyi", os.path.join(base, "__init__.pyi")]

    def find_stub_only(self, dotted):
        parts = [p for p in dotted.split(".") if p]
        if not parts:
            return None
        cands = [os.path.join(self.root, *parts) + ".pyi",
                 os.path.join(self.root, *parts, "__init__.pyi")]
        cands += self._stub_candidates(dotted)
        for c in cands:
            if os.path.isfile(c):
                return c
        return None

    def stub_for(self, info):
        if info is None or info.is_stub or info.namespace or not info.path:
            return None
        cache = self.__dict__.setdefault("_stub_cache", {})
        if id(info) in cache:
            return cache[id(info)]
        cache[id(info)] = None
        cands = []
        if info.path.endswith(".py"):
            cands.append(info.path + "i")
        if _within(info.path, self.root):
            cands += self._stub_candidates(self.dotted_name(info.path, info.name))
        for c in cands:
            if os.path.isfile(c):
                st = self.load_static(c, info.name)
                if st is not None:
                    st.is_stub = True
                    st.py_info = info
                    st.name = info.name
                    cache[id(info)] = st
                    return st
        return None

    def stub_scope(self, scope):
        """Counterpart of a module/class scope inside the module's stub."""
        if scope is None or scope.module.is_stub:
            return None
        if scope.kind == "module":
            st = self.stub_for(scope.module)
            return st.scope if st is not None else None
        if scope.kind == "class":
            ps = self.stub_scope(scope.parent)
            if ps is None:
                return None
            for b in reversed(ps.bindings):
                if b.kind == "class" and b.name == scope.node.name:
                    return ps.module.scope_for(b.node, ps)
        return None

    def py_scope(self, scope):
        """Counterpart of a stub module/class scope in the runtime source."""
        if scope is None or not scope.module.is_stub or scope.module.py_info is None:
            return None
        if scope.kind == "module":
            return scope.module.py_info.scope
        if scope.kind == "class":
            ps = self.py_scope(scope.parent)
            if ps is None:
                return None
            for b in reversed(ps.bindings):
                if b.kind == "class" and b.name == scope.node.name:
                    return ps.module.scope_for(b.node, ps)
        return None

    def stub_bindings(self, b):
        if b.kind in ("param", "star", "import", "from"):
            return []
        if b.scope.kind not in ("module", "class"):
            return []
        ss = self.stub_scope(b.scope)
        if ss is None:
            return []
        return [x for x in self.reach(ss, b.name, None)[0]]

    def stub_func(self, fsc):
        """Stub FunctionDef node matching function scope fsc, or None."""
        ss = self.stub_scope(fsc.parent)
        if ss is None:
            return None
        for b in reversed(ss.bindings):
            if b.kind == "def" and b.name == fsc.node.name:
                return b.node, ss
        return None

    def scope_map(self, info):
        """id(node) -> (scope, enclosing comprehensions) for all nodes of a module."""
        cache = self.__dict__.setdefault("_smap_cache", {})
        if id(info) in cache:
            return cache[id(info)]
        m = {}
        cache[id(info)] = m
        comp_types = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)

        def visit(n, scope, comps):
            stack = [(n, scope, comps)]
            while stack:
                n, scope, comps = stack.pop()
                m[id(n)] = (scope, comps)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    inner = info.scope_for(n, scope)
                    for d in n.decorator_list + list(getattr(n, "bases", [])) + \
                            list(getattr(n, "keywords", [])):
                        stack.append((d, scope, comps))
                    if not isinstance(n, ast.ClassDef):
                        a = n.args
                        m[id(a)] = (scope, comps)
                        for arg in list(getattr(a, "posonlyargs", [])) + list(a.args) + \
                                list(a.kwonlyargs) + [x for x in (a.vararg, a.kwarg) if x]:
                            m[id(arg)] = (inner, ())
                            if arg.annotation is not None:
                                stack.append((arg.annotation, scope, comps))
                        for d in list(a.defaults) + [x for x in a.kw_defaults if x]:
                            stack.append((d, scope, comps))
                        if n.returns is not None:
                            stack.append((n.returns, scope, comps))
                    for s in n.body:
                        stack.append((s, inner, ()))
                    continue
                sub = comps + (n,) if isinstance(n, comp_types) else comps
                for c in ast.iter_child_nodes(n):
                    stack.append((c, scope, sub))

        visit(info.tree, info.scope, ())
        return m

    def dynamic_param(self, b):
        """Infer an unannotated parameter from call sites in the same module."""
        fsc = b.scope
        fn = fsc.node
        mod = fsc.module
        kind, idx = b.data
        key = ("dyn", id(fn), b.name)
        if key in self.guard:
            return None
        decos = [d.id if isinstance(d, ast.Name) else getattr(d, "attr", "")
                 for d in fn.decorator_list]
        is_method = fsc.parent is not None and fsc.parent.kind == "class" \
            and "staticmethod" not in decos
        tname = fn.name
        if is_method and fn.name == "__init__":
            tname = fsc.parent.node.name
        offset = 1 if is_method else 0
        args = fn.args
        allargs = list(getattr(args, "posonlyargs", [])) + list(args.args)
        default = None
        if kind == "pos":
            off = len(allargs) - len(args.defaults)
            if idx >= off:
                default = args.defaults[idx - off]
        elif kind == "kw":
            i = args.kwonlyargs.index(b.node)
            default = args.kw_defaults[i]
        self.guard.add(key)
        try:
            smap = self.scope_map(mod)
            out = []
            found = False
            for call in ast.walk(mod.tree):
                if not isinstance(call, ast.Call):
                    continue
                f = call.func
                if not ((isinstance(f, ast.Name) and f.id == tname) or
                        (isinstance(f, ast.Attribute) and f.attr == tname)):
                    continue
                csc = smap.get(id(call), (mod.scope, ()))[0]
                ok = False
                for v in self.infer_all(f, csc, call.lineno):
                    if isinstance(v, FuncVal) and v.node is fn:
                        ok = True
                    elif isinstance(v, ClassVal) and fn.name == "__init__":
                        init = self.class_attr_all(v, "__init__")
                        if any(isinstance(x, FuncVal) and x.node is fn for x in init):
                            ok = True
                if not ok:
                    continue
                found = True
                expr = None
                if kind == "pos":
                    ai = idx - offset
                    pos_args = []
                    for a in call.args:
                        if isinstance(a, ast.Starred):
                            break
                        pos_args.append(a)
                    if 0 <= ai < len(pos_args):
                        expr = pos_args[ai]
                if expr is None and kind in ("pos", "kw"):
                    for k in call.keywords:
                        if k.arg == b.name:
                            expr = k.value
                if expr is not None:
                    out.extend(self.infer_all(expr, csc, call.lineno))
                elif default is not None:
                    out.extend(self.infer_all(default, fsc.parent or fsc, fn.lineno))
            if not found:
                return None
            return uniq(out)
        finally:
            self.guard.discard(key)

    def import_real(self, name):
        if name.split(".")[0] in BLOCKED_IMPORTS:
            return None
        if name.split(".")[0] not in stdlib_names():
            return None
        if name in sys.modules and sys.modules[name] is not None:
            return ModuleVal(name, real=sys.modules[name])
        try:
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                mod = importlib.import_module(name)
            return ModuleVal(name, real=mod)
        except BaseException:
            return None

    # ---------------- exports ----------------
    def module_all(self, info):
        """Statically determined __all__ list of a module, or None."""
        cache = self.__dict__.setdefault("_all_cache", {})
        if id(info) in cache:
            return cache[id(info)]
        cache[id(info)] = None
        names = None

        def strs(node):
            if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
                return [e.value for e in node.elts
                        if isinstance(e, ast.Constant) and isinstance(e.value, str)]
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                a, b = strs(node.left), strs(node.right)
                if a is None and b is None:
                    return None
                return (a or []) + (b or [])
            if isinstance(node, ast.Attribute) and node.attr == "__all__" \
                    and isinstance(node.value, ast.Name):
                m = None
                for b in info.scope.bindings:
                    if b.name == node.value.id and b.kind == "import":
                        m = self.load_module(b.data, 0, info)
                if m is not None and m.info is not None:
                    return list(self.module_all(m.info) or [])
                return []
            return None

        for s in info.tree.body:
            if isinstance(s, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "__all__" for t in s.targets):
                v = strs(s.value)
                if v is not None:
                    names = list(v)
            elif isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name) \
                    and s.target.id == "__all__" and s.value is not None:
                v = strs(s.value)
                if v is not None:
                    names = list(v)
            elif isinstance(s, ast.AugAssign) and isinstance(s.target, ast.Name) \
                    and s.target.id == "__all__":
                v = strs(s.value)
                if v is not None:
                    names = (names or []) + v
            elif isinstance(s, ast.Expr) and isinstance(s.value, ast.Call) \
                    and isinstance(s.value.func, ast.Attribute) \
                    and isinstance(s.value.func.value, ast.Name) \
                    and s.value.func.value.id == "__all__" and names is not None:
                fn = s.value.func.attr
                args = s.value.args
                if fn == "append" and args and isinstance(args[0], ast.Constant) \
                        and isinstance(args[0].value, str):
                    names.append(args[0].value)
                elif fn == "extend" and args:
                    v = strs(args[0])
                    if v:
                        names.extend(v)
        cache[id(info)] = names
        return names

    def is_exported(self, mod, name):
        if mod.real is not None:
            al = getattr(mod.real, "__all__", None)
            if al is not None:
                try:
                    return name in list(al)
                except Exception:
                    pass
            return not name.startswith("_")
        if mod.info is not None:
            al = self.module_all(mod.info)
            if al is not None:
                return name in al
        return not name.startswith("_")

    def submodules(self, mod):
        """Names of submodules of a package ModuleVal -> path or None."""
        out = {}
        if mod.info is not None:
            d = getattr(mod.info, "pkgdir", None)
            if d is None:
                if os.path.basename(mod.info.path or "") != "__init__.py":
                    return out
                d = os.path.dirname(mod.info.path)
            out.update(list_module_dir(d))
        elif mod.real is not None and hasattr(mod.real, "__path__"):
            try:
                import pkgutil
                for mi in pkgutil.iter_modules(list(mod.real.__path__)):
                    out[mi.name] = None
            except Exception:
                pass
        return out

    def export_bindings(self, mod, name, seen=None):
        """Bindings (possibly through star imports) defining an exported name."""
        if mod is None or mod.info is None:
            return []
        seen = seen if seen is not None else set()
        if id(mod.info) in seen:
            return []
        seen.add(id(mod.info))
        bs = self.module_attr_bindings(mod, name)
        if bs:
            return bs
        sc = mod.info.scope
        for st in reversed([b for b in sc.bindings if b.kind == "star"]):
            m = self.load_module(st.data[0], st.data[1], mod.info)
            if m is not None and self.is_exported(m, name):
                r = self.export_bindings(m, name, seen)
                if r:
                    return r
        return []

    # ---------------- scope chain ----------------
    def chain(self, scope, line):
        """List of (scope, line_limit or None)."""
        res = [(scope, line)]
        p = scope.parent
        while p is not None:
            if p.kind == "module":
                res.append((p, line))
            elif p.kind == "function":
                res.append((p, None))
            p = p.parent
        return res

    def flow_chain(self, scope, line):
        res = [(scope, line)]
        in_func = scope.kind == "function"
        p = scope.parent
        while p is not None:
            if p.kind == "function":
                res.append((p, None))
                in_func = True
            elif p.kind == "module":
                res.append((p, None if in_func else line))
            p = p.parent
        return res

    @staticmethod
    def visible_bindings(scope, limit):
        """name -> last binding (respecting limit); star bindings listed separately."""
        named = {}
        stars = []
        for b in scope.bindings:
            if limit is not None and b.lineno > limit:
                continue
            if b.kind == "star":
                stars.append(b)
            else:
                named[b.name] = b
        return named, stars

    def reach(self, scope, name, pos):
        """Reaching bindings of name in scope at line pos (None = end)."""
        key = (id(scope), name, pos)
        cache = self.__dict__.setdefault("_reach_cache", {})
        if key in cache:
            return cache[key]
        by_stmt = {}
        init = []
        for b in scope.bindings:
            if b.name != name or b.kind == "star":
                continue
            if b.kind == "param":
                init.append(b)
            else:
                by_stmt.setdefault(id(b.stmt), []).append(b)
        if not by_stmt and not init:
            res = ([], [])
        else:
            try:
                res = FlowWalker(name, by_stmt, pos, scope_summary(scope)).run(
                    scope.node.body, init)
            except RecursionError:
                raise
            except Exception:
                cand = [b for b in scope.bindings if b.name == name and b.kind != "star"
                        and (pos is None or b.lineno <= pos)]
                res = (cand[-1:], [])
            if not res[0] and pos is None:
                cand = [b for b in scope.bindings if b.name == name and b.kind != "star"]
                res = (cand[-1:], [])
        cache[key] = res
        return res

    def lookup_all(self, name, scope, line):
        """Return (list of bindings/values, constraints, scope)."""
        for sc, limit in self.flow_chain(scope, line):
            bs, cons = self.reach(sc, name, limit)
            bs = [b for b in bs if id(b) not in self.guard]
            if bs:
                return bs, (cons if sc is scope else []), sc
            stars = getattr(sc, "_stars", None)
            if stars is None:
                stars = sc._stars = [b for b in sc.bindings if b.kind == "star"]
            stars = [b for b in stars if limit is None or b.lineno <= limit]
            for st in reversed(stars):
                mod = self.load_module(st.data[0], st.data[1], sc.module)
                if mod is not None and self.is_exported(mod, name):
                    key = ("lstar", id(st), name)
                    if key in self.guard:
                        continue
                    self.guard.add(key)
                    try:
                        bs = self.export_bindings(mod, name)
                        bs = [b for b in bs if id(b) not in self.guard]
                        if bs:
                            return bs, [], sc
                        v = self.module_attr_all(mod, name)
                    finally:
                        self.guard.discard(key)
                    if v:
                        return v, [], sc
        if hasattr(builtins, name):
            return [wrap_pyobj(getattr(builtins, name))], [], None
        rv = namespace_lookup(name)
        if rv is not None:
            return [rv], [], None
        return [], [], None

    def lookup(self, name, scope, line):
        r = self.lookup_all(name, scope, line)[0]
        return r[-1] if r else None

    # ---------------- inference ----------------
    def infer_binding(self, b):
        r = self.infer_binding_all(b)
        return r[0] if r else None

    def infer_binding_all(self, b):
        if b is None:
            return []
        if not isinstance(b, Binding):
            return [b]
        if id(b) in self.guard or self.depth > MAX_DEPTH:
            return []
        self.guard.add(id(b))
        self.depth += 1
        try:
            return uniq(self._infer_binding(b))
        except RecursionError:
            raise
        except Exception:
            return []
        finally:
            self.depth -= 1
            self.guard.discard(id(b))

    def _infer_binding(self, b):
        sc = b.scope
        mod = sc.module
        if sc.kind in ("module", "class") and not mod.is_stub:
            sbs = self.stub_bindings(b)
            if sbs:
                out = []
                for sb in sbs:
                    out.extend(self.infer_binding_all(sb))
                if out:
                    return out
        if b.kind == "def":
            return [FuncVal(b.node, sc)]
        if b.kind == "class":
            return [ClassVal(b.node, sc)]
        if b.kind == "import":
            v = self.load_module(b.data, 0, mod)
            return [v] if v is not None else []
        if b.kind == "from":
            modname, level, attr = b.data
            m = self.load_module(modname, level, mod)
            if m is None:
                return []
            v = self.module_attr_all(m, attr)
            if not v:
                full = ((modname + ".") if modname else "") + attr
                v = [self.load_module(full, level, mod)]
            return v
        if b.kind == "assign":
            if b.data is None:
                return []
            return self.infer_all(b.data, sc, b.lineno)
        if b.kind == "annassign":
            value, ann = b.data
            if value is not None:
                v = self.infer_all(value, sc, b.lineno)
                if v:
                    return v
            return self.from_annotation_all(ann, sc, b.lineno)
        if b.kind == "except":
            if b.data is None:
                return []
            ts = self.infer_all(b.data, sc, b.lineno)
            if isinstance(b.data, ast.Tuple):
                ts = []
                for el in b.data.elts:
                    ts.extend(self.infer_all(el, sc, b.lineno))
            return [InstanceVal(t) for t in ts if isinstance(t, (ClassVal, PyClassVal))]
        if b.kind == "param":
            return self.infer_param(b)
        if b.kind == "statement":
            return self.infer_statement(b)
        return []

    def infer_statement(self, b):
        s = b.stmt
        sc = b.scope
        if isinstance(s, (ast.For, ast.AsyncFor)) and isinstance(s.target, ast.Name) \
                and b.node is s.target:
            it = s.iter
            if isinstance(it, (ast.List, ast.Tuple, ast.Set)):
                out = []
                for el in it.elts:
                    out.extend(self.infer_all(el, sc, s.lineno))
                return out
            return []
        if isinstance(s, (ast.With, ast.AsyncWith)):
            for item in s.items:
                if item.optional_vars is b.node:
                    out = []
                    for v in self.infer_all(item.context_expr, sc, s.lineno):
                        enter = self.get_attr_all(v, "__enter__") \
                            if isinstance(v, InstanceVal) and isinstance(v.cls, ClassVal) else []
                        fv = [f for f in enter if isinstance(f, FuncVal)]
                        if fv:
                            for f in fv:
                                out.extend(self.infer_return_all(f))
                        else:
                            out.append(v)
                    return out
        return []

    def from_annotation(self, ann, sc, line):
        r = self.from_annotation_all(ann, sc, line)
        return r[0] if r else None

    def from_annotation_all(self, ann, sc, line):
        if ann is None:
            return []
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value, mode="eval").body
            except Exception:
                return []
        if isinstance(ann, ast.Constant) and ann.value is None:
            return [none_instance()]
        if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
            return uniq(self.from_annotation_all(ann.left, sc, line)
                        + self.from_annotation_all(ann.right, sc, line))
        if isinstance(ann, ast.Subscript):
            base = ann.value
            bname = base.id if isinstance(base, ast.Name) else getattr(base, "attr", "")
            sl = ann.slice
            if type(sl).__name__ == "Index":
                sl = sl.value
            if bname == "Optional":
                return uniq(self.from_annotation_all(sl, sc, line) + [none_instance()])
            if bname == "Union":
                elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
                out = []
                for el in elts:
                    out.extend(self.from_annotation_all(el, sc, line))
                return uniq(out)
            ann = base
        out = []
        for t in self.infer_all(ann, sc, line):
            if isinstance(t, (ClassVal, PyClassVal)):
                out.append(InstanceVal(t))
        return out

    def infer_param(self, b):
        fsc = b.scope
        fn = fsc.node
        kind, idx = b.data
        if kind == "pos" and idx == 0 and fsc.parent is not None \
                and fsc.parent.kind == "class":
            decos = [d.id if isinstance(d, ast.Name) else getattr(d, "attr", "")
                     for d in fn.decorator_list]
            if "staticmethod" not in decos:
                cls = ClassVal(fsc.parent.node, fsc.parent.parent)
                if "classmethod" in decos or fn.name == "__new__":
                    return [cls]
                return [InstanceVal(cls)]
        has_stub = False
        if b.node.annotation is None and not fsc.module.is_stub:
            sf = self.stub_func(fsc)
            if sf is not None:
                has_stub = True
                snode, ss = sf
                sa = snode.args
                for a in list(getattr(sa, "posonlyargs", [])) + list(sa.args) + \
                        list(sa.kwonlyargs) + [x for x in (sa.vararg, sa.kwarg) if x]:
                    if a.arg == b.name and a.annotation is not None:
                        v = self.from_annotation_all(a.annotation, ss, snode.lineno)
                        if v:
                            return v
        if b.node.annotation is not None:
            v = self.from_annotation_all(b.node.annotation, fsc.parent or fsc, fn.lineno)
            if v:
                return v
        if kind in ("pos", "kw") and b.node.annotation is None and not has_stub \
                and not fsc.module.is_stub and SETTINGS.get("dynamic_params", True):
            dyn = self.dynamic_param(b)
            if dyn:
                return dyn
        if kind == "var":
            return [InstanceVal(PyClassVal(tuple))]
        if kind == "kwarg":
            return [InstanceVal(PyClassVal(dict))]
        if kind in ("pos", "kw"):
            args = fn.args
            default = None
            if kind == "pos":
                allargs = list(getattr(args, "posonlyargs", [])) + list(args.args)
                off = len(allargs) - len(args.defaults)
                if idx >= off:
                    default = args.defaults[idx - off]
            else:
                i = args.kwonlyargs.index(b.node)
                default = args.kw_defaults[i]
            if default is not None:
                return self.infer_all(default, fsc.parent or fsc, fn.lineno)
        return []

    def infer(self, e, scope, line):
        r = self.infer_all(e, scope, line)
        return r[0] if r else None

    def infer_all(self, e, scope, line):
        if self.depth > MAX_DEPTH:
            return []
        self.depth += 1
        try:
            return uniq(self._infer(e, scope, line))
        except RecursionError:
            raise
        except Exception:
            return []
        finally:
            self.depth -= 1

    def _infer(self, e, scope, line):
        if isinstance(e, ast.Constant):
            return [InstanceVal(PyClassVal(type(e.value)))]
        if isinstance(e, ast.JoinedStr):
            return [InstanceVal(PyClassVal(str))]
        if isinstance(e, (ast.List, ast.ListComp)):
            return [InstanceVal(PyClassVal(list))]
        if isinstance(e, (ast.Dict, ast.DictComp)):
            return [InstanceVal(PyClassVal(dict))]
        if isinstance(e, (ast.Set, ast.SetComp)):
            return [InstanceVal(PyClassVal(set))]
        if isinstance(e, ast.Tuple):
            return [InstanceVal(PyClassVal(tuple))]
        if isinstance(e, ast.GeneratorExp):
            return [InstanceVal(PyClassVal(types.GeneratorType))]
        if isinstance(e, ast.Lambda):
            return [InstanceVal(PyClassVal(types.FunctionType))]
        if isinstance(e, ast.Compare):
            return [InstanceVal(PyClassVal(bool))]
        if isinstance(e, ast.UnaryOp):
            if isinstance(e.op, ast.Not):
                return [InstanceVal(PyClassVal(bool))]
            return self.infer_all(e.operand, scope, line)
        if isinstance(e, ast.BinOp):
            out = []
            rights = None
            for left in self.infer_all(e.left, scope, line):
                if not isinstance(left, InstanceVal):
                    continue
                if isinstance(left.cls, PyClassVal):
                    if rights is None:
                        rights = self.infer_all(e.right, scope, line)
                    if isinstance(e.op, ast.Div) and left.cls.cls in (int, bool):
                        out.append(InstanceVal(PyClassVal(float)))
                        continue
                    promoted = False
                    for right in rights:
                        if isinstance(right, InstanceVal) and isinstance(right.cls, PyClassVal) \
                                and left.cls.cls in (int, bool) \
                                and right.cls.cls in (float, complex):
                            out.append(right)
                            promoted = True
                    if not promoted:
                        out.append(left)
                else:
                    out.append(left)
            return out
        if isinstance(e, ast.BoolOp):
            out = []
            for v in e.values:
                out.extend(self.infer_all(v, scope, line))
            return out
        if isinstance(e, ast.IfExp):
            return self.infer_all(e.body, scope, line) + self.infer_all(e.orelse, scope, line)
        if isinstance(e, ast.NamedExpr):
            return self.infer_all(e.value, scope, line)
        if isinstance(e, ast.Await):
            return []
        if isinstance(e, ast.Name):
            return self.infer_name(e.id, scope, line)
        if isinstance(e, ast.Attribute):
            out = []
            for base in self.infer_all(e.value, scope, line):
                out.extend(self.get_attr_all(base, e.attr))
            return out
        if isinstance(e, ast.Call):
            out = []
            for f in self.infer_all(e.func, scope, line):
                out.extend(self.call(f, e, scope, line))
            return out
        return []

    def infer_name(self, name, scope, line):
        items, cons, sc = self.lookup_all(name, scope, line)
        vals = []
        for b in items:
            vals.extend(self.infer_binding_all(b))
        vals = uniq(vals)
        for c in cons:
            vals = self.apply_constraint(vals, c, scope, line)
        return vals

    def is_subclass(self, cls, target, seen=None):
        if isinstance(cls, ClassVal) and isinstance(target, ClassVal):
            if cls.node is target.node:
                return True
        if isinstance(cls, PyClassVal) and isinstance(target, PyClassVal):
            try:
                return issubclass(cls.cls, target.cls)
            except Exception:
                return False
        if isinstance(cls, ClassVal):
            seen = seen or set()
            if id(cls.node) in seen:
                return False
            seen.add(id(cls.node))
            for b in self.class_bases(cls):
                if self.is_subclass(b, target, seen):
                    return True
        return False

    def apply_constraint(self, vals, c, scope, line):
        kind, node, positive = c
        if kind == "none":
            if positive:
                return [none_instance()]
            return [v for v in vals if not is_none_val(v)]
        classes = []
        nodes = node.elts if isinstance(node, ast.Tuple) else [node]
        for n in nodes:
            for t in self.infer_all(n, scope, line):
                if isinstance(t, (ClassVal, PyClassVal)):
                    classes.append(t)
        if not classes:
            return vals

        def matches(v):
            return isinstance(v, InstanceVal) and any(
                self.is_subclass(v.cls, t) for t in classes)
        if positive:
            kept = [v for v in vals if matches(v)]
            return kept or [InstanceVal(t) for t in classes]
        return [v for v in vals if not matches(v)]

    def call(self, f, e=None, scope=None, line=None):
        if isinstance(f, ClassVal):
            return [InstanceVal(f)]
        if isinstance(f, PyClassVal):
            if f.cls is type:
                return []
            return [InstanceVal(f)]
        if isinstance(f, FuncVal):
            ovl = self.overloads_of(f)
            if ovl and e is not None:
                return self.call_overloads(f, ovl, e, scope, line)
            return self.infer_return_all(f)
        if isinstance(f, PyFuncVal):
            rt = _BUILTIN_RETURNS.get(getattr(f.obj, "__name__", None)) \
                if getattr(f.obj, "__module__", None) == "builtins" else None
            if rt is not None:
                return [InstanceVal(PyClassVal(rt))]
            owner = getattr(f.obj, "__objclass__", None)
            if owner in _SAFE_SAMPLES and e is not None and not e.args \
                    and not e.keywords:
                sample = _sample_instance(owner)
                if sample is not None:
                    try:
                        res = f.obj(sample)
                        return [InstanceVal(PyClassVal(type(res)))]
                    except Exception:
                        pass
        return []

    def overloads_of(self, f):
        sc = f.scope
        out = []
        for b in sc.bindings:
            if b.kind == "def" and b.name == f.node.name:
                decos = [d.id if isinstance(d, ast.Name) else getattr(d, "attr", "")
                         for d in b.node.decorator_list]
                if "overload" in decos:
                    out.append(b.node)
        return out

    def _arg_matches(self, arg, ann, scope, line, asc, aline):
        if ann is None:
            return True
        want = self.from_annotation_all(ann, asc, aline)
        if not want:
            return True
        got = self.infer_all(arg, scope, line) if scope is not None else []
        if not got:
            return True
        for g in got:
            if not isinstance(g, InstanceVal):
                return True
            for w in want:
                if isinstance(w, InstanceVal) and (self.is_subclass(g.cls, w.cls) or (
                        isinstance(g.cls, PyClassVal) and isinstance(w.cls, PyClassVal)
                        and g.cls.cls is bool and w.cls.cls is int)):
                    return True
        return False

    def call_overloads(self, f, ovl, e, scope, line):
        sc = f.scope
        is_method = sc.kind == "class"
        for node in ovl:
            a = node.args
            params = list(getattr(a, "posonlyargs", [])) + list(a.args)
            if is_method and params:
                params = params[1:]
                ndef = len(a.defaults)
            else:
                ndef = len(a.defaults)
            pos = [x for x in e.args if not isinstance(x, ast.Starred)]
            if len(pos) > len(params) and a.vararg is None:
                continue
            kwnames = {k.arg: k.value for k in e.keywords if k.arg}
            byname = {p.arg: p for p in params + list(a.kwonlyargs)}
            if any(k not in byname for k in kwnames) and a.kwarg is None:
                continue
            required = params[:len(params) - ndef] if ndef else params
            given = set(p.arg for p in params[:len(pos)]) | set(kwnames)
            if any(p.arg not in given for p in required):
                continue
            kwreq = [p for p, d in zip(a.kwonlyargs, a.kw_defaults) if d is None]
            if any(p.arg not in kwnames for p in kwreq):
                continue
            ok = True
            for arg, p in zip(pos, params):
                if not self._arg_matches(arg, p.annotation, scope, line, sc, node.lineno):
                    ok = False
                    break
            if ok:
                for k, v in kwnames.items():
                    p = byname.get(k)
                    if p is not None and not self._arg_matches(
                            v, p.annotation, scope, line, sc, node.lineno):
                        ok = False
                        break
            if ok:
                return self.infer_return_all(FuncVal(node, sc))
        out = []
        for node in ovl:
            out.extend(self.infer_return_all(FuncVal(node, sc)))
        return uniq(out)

    def infer_return(self, f):
        r = self.infer_return_all(f)
        return r[0] if r else None

    def infer_return_all(self, f):
        key = ("ret", id(f.node))
        if key in self.guard:
            return []
        self.guard.add(key)
        try:
            fsc = f.scope.module.scope_for(f.node, f.scope)
            if f.node.returns is not None:
                v = self.from_annotation_all(f.node.returns, f.scope, f.node.lineno)
                if v:
                    return v
            if f.scope.module.is_stub:
                return []
            if self._is_generator(f.node):
                return [InstanceVal(PyClassVal(types.GeneratorType))]
            rets = list(self._returns(f.node.body))
            if not rets:
                return [none_instance()]
            out = []
            for r in rets:
                if r.value is None:
                    out.append(none_instance())
                else:
                    out.extend(self.infer_all(r.value, fsc, r.lineno))
            return uniq(out)
        finally:
            self.guard.discard(key)

    def _is_generator(self, fn):
        cache = self.__dict__.setdefault("_gen_cache", {})
        if id(fn) not in cache:
            cache[id(fn)] = self._is_generator_raw(fn)
        return cache[id(fn)]

    def _is_generator_raw(self, fn):
        stack = list(fn.body)
        while stack:
            n = stack.pop()
            if isinstance(n, (ast.Yield, ast.YieldFrom)):
                return True
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                              ast.Lambda)):
                continue
            stack.extend(ast.iter_child_nodes(n))
        return False

    def _returns(self, body):
        stack = list(reversed(body))
        while stack:
            n = stack.pop()
            if isinstance(n, ast.Return):
                yield n
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                              ast.Lambda)):
                continue
            children = [c for c in ast.iter_child_nodes(n) if isinstance(c, ast.stmt)
                        or isinstance(c, ast.excepthandler)
                        or type(c).__name__ == "match_case"]
            stack.extend(reversed(children))

    # ---------------- attributes ----------------
    def module_attr(self, mod, name):
        r = self.module_attr_all(mod, name)
        return r[0] if r else None

    def module_attr_bindings(self, mod, name):
        if mod.info is None:
            return []
        return self.reach(mod.info.scope, name, None)[0]

    def module_attr_all(self, mod, name):
        if mod.real is not None:
            try:
                return [wrap_pyobj(getattr(mod.real, name))]
            except Exception:
                v = self.import_real(mod.real.__name__ + "." + name)
                return [v] if v is not None else []
        if mod.info is not None:
            sc = mod.info.scope
            bs = self.module_attr_bindings(mod, name)
            if bs:
                out = []
                for b in bs:
                    out.extend(self.infer_binding_all(b))
                return uniq(out)
            st = self.stub_for(mod.info)
            if st is not None:
                sbs = self.reach(st.scope, name, None)[0]
                if sbs:
                    out = []
                    for b in sbs:
                        out.extend(self.infer_binding_all(b))
                    if out:
                        return uniq(out)
            if True:
                for st in reversed([b for b in sc.bindings if b.kind == "star"]):
                    key = ("star", id(st), name)
                    if key in self.guard:
                        continue
                    self.guard.add(key)
                    try:
                        m = self.load_module(st.data[0], st.data[1], mod.info)
                        if m is not None and self.is_exported(m, name):
                            v = self.module_attr_all(m, name)
                            if v:
                                return v
                    finally:
                        self.guard.discard(key)
            if mod.info.pkgdir:
                path = self.find_in_dir(mod.info.pkgdir, name)
                if path:
                    v = self.module_from_path(path, name)
                    if v is not None:
                        return [v]
        return []

    def class_bases(self, cls):
        res = []
        for be in cls.node.bases:
            for v in self.infer_all(be, cls.scope, cls.node.lineno):
                if isinstance(v, (ClassVal, PyClassVal)):
                    res.append(v)
        return res

    def class_scope(self, cls):
        return cls.scope.module.scope_for(cls.node, cls.scope)

    def class_attr_bindings(self, cls, name, seen=None):
        """Bindings of name in the class hierarchy (static classes only)."""
        seen = seen or set()
        if not isinstance(cls, ClassVal) or id(cls.node) in seen:
            return []
        seen.add(id(cls.node))
        sc = self.class_scope(cls)
        bs = self.reach(sc, name, None)[0]
        if bs:
            return bs
        for base in self.class_bases(cls):
            r = self.class_attr_bindings(base, name, seen)
            if r:
                return r
        return []

    def class_attr(self, cls, name, seen=None):
        r = self.class_attr_all(cls, name, seen)
        return r[0] if r else None

    def class_attr_all(self, cls, name, seen=None):
        seen = seen or set()
        if isinstance(cls, PyClassVal):
            try:
                raw = getattr(cls.cls, name)
                sample = _sample_instance(cls.cls)
                if sample is not None and (inspect.isgetsetdescriptor(raw)
                                           or inspect.ismemberdescriptor(raw)):
                    raw = getattr(sample, name)
                return [wrap_pyobj(raw)]
            except Exception:
                return []
        if id(cls.node) in seen:
            return []
        seen.add(id(cls.node))
        sc = self.class_scope(cls)
        bs = self.reach(sc, name, None)[0]
        if bs:
            out = []
            for b in bs:
                out.extend(self.infer_binding_all(b))
            return uniq(out)
        for base in self.class_bases(cls):
            if isinstance(base, PyClassVal) and base.cls is object:
                continue
            v = self.class_attr_all(base, name, seen)
            if v:
                return v
        return []

    def self_attrs(self, cls, seen=None):
        """name -> (ast value or None, method scope, lineno, target node)."""
        if seen is None and isinstance(cls, ClassVal):
            cache = self.__dict__.setdefault("_sa_cache", {})
            k = id(cls.node)
            if k not in cache:
                cache[k] = self.self_attrs(cls, set())
            return cache[k]
        seen = seen if seen is not None else set()
        res = {}
        if not isinstance(cls, ClassVal) or id(cls.node) in seen:
            return res
        seen.add(id(cls.node))
        for base in reversed(self.class_bases(cls)):
            res.update(self.self_attrs(base, seen))
        sc = self.class_scope(cls)
        methods = [s for s in cls.node.body
                   if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
        methods.sort(key=lambda s: 0 if s.name == "__init__" else 1)
        own = {}
        for m in methods:
            decos = [d.id if isinstance(d, ast.Name) else getattr(d, "attr", "")
                     for d in m.decorator_list]
            if "staticmethod" in decos or "classmethod" in decos:
                continue
            allargs = list(getattr(m.args, "posonlyargs", [])) + list(m.args.args)
            if not allargs:
                continue
            selfname = allargs[0].arg
            fsc = cls.scope.module.scope_for(m, sc)
            first_method = not own or all(v[4] is m for v in own.values())
            for n in ast.walk(m):
                targets = []
                value = None
                if isinstance(n, ast.Assign):
                    targets, value = n.targets, n.value
                elif isinstance(n, ast.AnnAssign):
                    targets, value = [n.target], n.value
                elif isinstance(n, ast.AugAssign):
                    targets, value = [n.target], None
                for t in targets:
                    for tt in self._flatten(t):
                        if isinstance(tt, ast.Attribute) and isinstance(tt.value, ast.Name) \
                                and tt.value.id == selfname:
                            v = value if isinstance(t, ast.Attribute) else None
                            cur = own.get(tt.attr)
                            if cur is None:
                                own[tt.attr] = (v, fsc, n.lineno, tt, m)
                            elif cur[4] is m and cur[0] is None and v is not None:
                                own[tt.attr] = (v, fsc, n.lineno, tt, m)
        for k, v in own.items():
            res[k] = v[:4]
        return res

    def _flatten(self, t):
        if isinstance(t, (ast.Tuple, ast.List)):
            out = []
            for e in t.elts:
                out.extend(self._flatten(e))
            return out
        if isinstance(t, ast.Starred):
            return self._flatten(t.value)
        return [t]

    def get_attr(self, val, name):
        r = self.get_attr_all(val, name)
        return r[0] if r else None

    def get_attr_all(self, val, name):
        if isinstance(val, ModuleVal):
            return self.module_attr_all(val, name)
        if isinstance(val, (ClassVal, PyClassVal)):
            return self.class_attr_all(val, name)
        if isinstance(val, InstanceVal):
            if isinstance(val.cls, ClassVal):
                attrs = self.self_attrs(val.cls)
                if name in attrs:
                    value, fsc, ln, _ = attrs[name]
                    if value is not None:
                        v = self.infer_all(value, fsc, ln)
                        if v:
                            return v
                out = []
                for v in self.class_attr_all(val.cls, name):
                    if isinstance(v, FuncVal) and _is_property(v.node):
                        out.extend(self.infer_return_all(v))
                    else:
                        out.append(v)
                return uniq(out)
            return self.class_attr_all(val.cls, name)
        if isinstance(val, PyFuncVal):
            try:
                return [wrap_pyobj(getattr(val.obj, name))]
            except Exception:
                return []
        if isinstance(val, FuncVal):
            try:
                return [wrap_pyobj(getattr(_sample_function, name))]
            except Exception:
                return []
        if isinstance(val, RuntimeVal):
            attrs = val.attributes
            if attrs is None and val.py_type() is not None \
                    and val.type not in ("type", "object"):
                return self.class_attr_all(PyClassVal(val.py_type()), name)
            return []
        return []

    # ---------------- listing ----------------
    def describe_binding(self, b):
        if b.kind == "def":
            return "function", "def %s(...)" % b.name
        if b.kind == "class":
            return "class", "class %s" % b.name
        if b.kind == "import":
            return "module", "module %s" % b.name
        if b.kind == "param":
            return "param", "param %s" % b.name
        if b.kind == "from":
            v = self.infer_binding(b)
            return describe_value(b.name, v)
        if b.kind in ("assign", "annassign", "except"):
            v = self.infer_binding(b)
            if isinstance(v, InstanceVal):
                return describe_value(b.name, v)
            return "statement", "statement"
        return "statement", "statement"

    def module_members(self, mod, seen=None, exported=False, subs=False):
        """name -> (type, description); public (or exported) names only."""
        out = {}
        if subs:
            for n in self.submodules(mod):
                if not n.startswith("_"):
                    out[n] = ("module", "module %s" % n)
        if mod.real is not None:
            try:
                names = dir(mod.real)
            except Exception:
                names = []
            al = getattr(mod.real, "__all__", None) if exported else None
            if al is not None:
                try:
                    names = [n for n in al if isinstance(n, str)]
                except Exception:
                    al = None
            for n in names:
                if n.startswith("_") and al is None:
                    continue
                try:
                    v = wrap_pyobj(getattr(mod.real, n))
                except Exception:
                    v = None
                out[n] = describe_value(n, v)
            return out
        if mod.info is not None:
            seen = seen or set()
            if mod.info.path in seen:
                return out
            seen.add(mod.info.path)
            sc = mod.info.scope
            al = self.module_all(mod.info) if exported else None
            for b in sc.bindings:
                if b.kind == "star":
                    m = self.load_module(b.data[0], b.data[1], mod.info)
                    if m is not None:
                        for k, v in self.module_members(m, seen, exported=True).items():
                            out[k] = v
                elif not b.name.startswith("_") or (al is not None and b.name in al):
                    out[b.name] = b
            if al is not None:
                for k in list(out):
                    if k not in al:
                        del out[k]
                for k in al:
                    if k not in out:
                        vs = self.module_attr_all(mod, k)
                        if vs:
                            out[k] = describe_value(k, vs[0])
            for k, v in list(out.items()):
                if isinstance(v, Binding):
                    out[k] = self.describe_binding(v)
        return out

    def pyclass_members(self, cls):
        out = {}
        sample = _sample_instance(cls)
        try:
            names = dir(cls)
        except Exception:
            names = []
        for n in names:
            try:
                raw = getattr(cls, n)
                if sample is not None and (inspect.isgetsetdescriptor(raw)
                                           or inspect.ismemberdescriptor(raw)):
                    raw = getattr(sample, n)
                v = wrap_pyobj(raw)
            except Exception:
                v = None
            out[n] = describe_value(n, v)
        return out

    def class_members(self, cls, seen=None):
        if isinstance(cls, PyClassVal):
            if cls.cls is object:
                return {}
            return self.pyclass_members(cls.cls)
        seen = seen or set()
        if id(cls.node) in seen:
            return {}
        seen.add(id(cls.node))
        out = {}
        for base in reversed(self.class_bases(cls)):
            out.update(self.class_members(base, seen))
        sc = self.class_scope(cls)
        last = {}
        for b in sc.bindings:
            if b.kind != "star":
                last[b.name] = b
        for n, b in last.items():
            out[n] = self.describe_binding(b)
        return out

    def members(self, val):
        if isinstance(val, ModuleVal):
            return self.module_members(val, subs=True)
        if isinstance(val, (ClassVal, PyClassVal)):
            if isinstance(val, PyClassVal):
                return self.pyclass_members(val.cls)
            return self.class_members(val)
        if isinstance(val, InstanceVal):
            if isinstance(val.cls, PyClassVal):
                return self.pyclass_members(val.cls.cls)
            out = self.class_members(val.cls)
            for n, (value, fsc, ln, _t) in self.self_attrs(val.cls).items():
                if n in out and out[n][0] in ("function", "class"):
                    continue
                v = self.infer(value, fsc, ln) if value is not None else None
                if isinstance(v, InstanceVal):
                    out[n] = describe_value(n, v)
                else:
                    out[n] = ("statement", "statement")
            return out
        if isinstance(val, PyFuncVal):
            return self.pyclass_members(type(val.obj))
        if isinstance(val, FuncVal):
            return self.pyclass_members(types.FunctionType)
        if isinstance(val, RuntimeVal):
            out = {}
            attrs = val.attributes
            if attrs is not None:
                for a in attrs:
                    out[a] = ("statement", "statement (runtime)")
            elif val.py_type() is not None and val.type not in ("type", "object"):
                out = self.pyclass_members(val.py_type())
            return out
        return {}

    def visible_names(self, scope, line):
        out = {}
        for sc, limit in self.chain(scope, line):
            named, stars = self.visible_bindings(sc, limit)
            local = {}
            for st in stars:
                m = self.load_module(st.data[0], st.data[1], sc.module)
                if m is not None:
                    for k, v in self.module_members(m, exported=True).items():
                        local[k] = (st.lineno, v)
            for k, b in named.items():
                if k in local and local[k][0] > b.lineno:
                    continue
                local[k] = (b.lineno, b)
            for k, (_, v) in local.items():
                if k in out:
                    continue
                out[k] = self.describe_binding(v) if isinstance(v, Binding) else v
        for n in dir(builtins):
            if n in out or n in KEYWORD_SET:
                continue
            try:
                v = wrap_pyobj(getattr(builtins, n))
            except Exception:
                v = None
            out[n] = describe_value(n, v)
        for n, rv in namespace_names().items():
            if n not in out:
                out[n] = describe_value(n, rv)
        return out


def _sample_function():
    pass


_SAFE_SAMPLES = (int, float, complex, str, bytes, bytearray, list, dict, set,
                 frozenset, tuple, bool, type(None))


def _sample_instance(cls):
    if cls in _SAFE_SAMPLES:
        try:
            return cls()
        except Exception:
            return None
    return None


# ---------------------------------------------------------------------------
# Cursor context
# ---------------------------------------------------------------------------

def _is_ident_char(c):
    return c == "_" or c.isalnum()


def line_state(text):
    """Return 'comment', 'string' or None for the text before the cursor."""
    i = 0
    n = len(text)
    quote = None
    while i < n:
        c = text[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if text.startswith(quote, i):
                i += len(quote)
                quote = None
                continue
            i += 1
            continue
        if c == "#":
            return "comment"
        if c in "\"'":
            if text.startswith(c * 3, i):
                quote = c * 3
                i += 3
            else:
                quote = c
                i += 1
            continue
        i += 1
    return "string" if quote else None


def extract_receiver(text):
    """text ends with '.', return expression string before it (or None)."""
    j = len(text) - 2
    closers = {")": "(", "]": "[", "}": "{"}
    while j >= 0:
        c = text[j]
        if _is_ident_char(c):
            while j >= 0 and _is_ident_char(text[j]):
                j -= 1
        elif c in closers:
            depth = 0
            while j >= 0:
                ch = text[j]
                if ch in closers:
                    depth += 1
                elif ch in "([{":
                    depth -= 1
                    if depth == 0:
                        break
                elif ch in "\"'":
                    k = text.rfind(ch, 0, j)
                    if k < 0:
                        return None
                    j = k
                j -= 1
            if j < 0:
                return None
            j -= 1
        elif c in "\"'":
            if j >= 2 and text[j - 2:j + 1] == c * 3:
                k = text.rfind(c * 3, 0, j - 2)
                if k < 0:
                    return None
                j = k - 1
            else:
                k = j - 1
                while k >= 0:
                    if text[k] == c and (k == 0 or text[k - 1] != "\\"):
                        break
                    k -= 1
                if k < 0:
                    return None
                j = k - 1
        elif c == ".":
            j -= 1
            continue
        else:
            break
        if j >= 0 and text[j] == ".":
            j -= 1
            continue
        if j >= 0 and (_is_ident_char(text[j]) or text[j] in ")]}\"'"):
            continue
        break
    expr = text[j + 1:len(text) - 1].strip()
    return expr or None


def find_scope(info, lines, line, col):
    cur = lines[line - 1]
    before = cur[:col]
    if before.strip() == "":
        cindent = len(before)
    else:
        cindent = _indent_of(cur)

    def contains(d):
        if line <= d.lineno:
            return False
        if cindent <= d.col_offset:
            return False
        end = getattr(d, "end_lineno", None) or d.lineno
        if line <= end:
            return True
        for k in range(end + 1, line):
            ln = lines[k - 1]
            if _is_blank(ln):
                continue
            if _indent_of(ln) <= d.col_offset:
                return False
        return True

    scope = info.scope

    def search(body, scope):
        for s in body:
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if contains(s):
                    inner = info.scope_for(s, scope)
                    return search(s.body, inner) or inner
            else:
                for field in ("body", "orelse", "finalbody", "handlers", "cases"):
                    sub = getattr(s, field, None)
                    if isinstance(sub, list) and sub:
                        items = []
                        for x in sub:
                            if isinstance(x, ast.stmt):
                                items.append(x)
                            elif hasattr(x, "body"):
                                items.extend(x.body)
                        r = search(items, scope)
                        if r is not None:
                            return r
        return None

    return search(info.tree.body, scope) or scope


def fuzzy_match(query, name):
    if SETTINGS.get("case_insensitive", True):
        q = query.lower()
        n = name.lower()
    else:
        q, n = query, name
    i = 0
    for ch in n:
        if i < len(q) and ch == q[i]:
            i += 1
    return i == len(q)


def sort_key(item):
    name, is_kw = item
    if is_kw:
        group = 3
    elif name.startswith("__") and name.endswith("__") and len(name) > 4:
        group = 2
    elif name.startswith("_"):
        group = 1
    else:
        group = 0
    return (group, name.lower(), name)


_FROM_IMPORT_RE = re.compile(r"^\s*from\s+(\.*)\s*([\w.]*?)\s+import\s+(.*)$", re.S)
_FROM_MOD_RE = re.compile(r"^\s*from\s+(\.*)\s*([\w.]*)$")
_FROM_KW_RE = re.compile(r"^\s*from\s+\.*\s*[\w.]*\s+$")
_IMPORT_RE = re.compile(r"^\s*import\s+(.*)$", re.S)


def _logical_head(lines, line, before):
    """Text of the logical line up to the cursor (joins bracket/backslash
    continuations)."""
    depths = _line_depths(lines)
    j = line - 1
    while j > 0 and (depths[j] > 0 or lines[j - 1].rstrip().endswith("\\")):
        j -= 1
    parts = [lines[k] for k in range(j, line - 1)] + [before]
    text = " ".join(p.rstrip().rstrip("\\") for p in parts[:-1])
    text = (text + " " + parts[-1]) if len(parts) > 1 else parts[-1]
    # drop a trailing ';'-separated earlier statement
    if ";" in text:
        text = text.rsplit(";", 1)[1]
    return text


def import_context(analyzer, info, head):
    """Return None if not in an import context, else list of
    (name, type, description) candidates."""
    stripped = head.lstrip()
    if not (stripped.startswith("import") or stripped.startswith("from")):
        return None
    m = _FROM_IMPORT_RE.match(head)
    if m:
        dots, modname, rest = m.group(1), m.group(2), m.group(3)
        rest = rest.replace("(", " ").replace(")", " ")
        last = rest.split(",")[-1]
        toks = last.split()
        if len(toks) > 1 or (toks and last != last.rstrip()):
            return []
        mod = analyzer.load_module(modname, len(dots), info)
        if mod is None:
            return []
        members = analyzer.module_members(mod, exported=True, subs=True)
        if not (mod.info is not None and analyzer.module_all(mod.info) is not None):
            for n in analyzer.submodules(mod):
                if not n.startswith("_"):
                    members.setdefault(n, ("module", "module %s" % n))
        return [(n, t, d) for n, (t, d) in members.items()]
    if _FROM_KW_RE.match(head):
        return [("import", "keyword", "import")]
    m = _FROM_MOD_RE.match(head)
    if m:
        dots, dotted = m.group(1), m.group(2)
        return module_name_candidates(analyzer, info, dotted, len(dots))
    m = _IMPORT_RE.match(head)
    if m:
        rest = m.group(1)
        last = rest.split(",")[-1]
        if re.search(r"\sas\b", " " + last):
            return []
        tokens = last.split()
        if len(tokens) > 1 or (tokens and head.endswith(" ") and not
                               last.rstrip().endswith(",")):
            return []
        return module_name_candidates(analyzer, info, tokens[0] if tokens else "", 0)
    if stripped in ("import", "from"):
        return None
    return None


def module_name_candidates(analyzer, info, dotted, level):
    """Candidates for a (partially typed) dotted module path."""
    pkg = dotted.rsplit(".", 1)[0] if "." in dotted else ""
    out = {}
    if level:
        d = analyzer.resolve_relative_dir(level, info)
        if d is None:
            return []
        if pkg:
            m = analyzer.load_module(pkg, level, info)
            if m is None:
                return []
            subs = analyzer.submodules(m)
        else:
            subs = list_module_dir(d)
            if "." not in dotted and not dotted:
                out["import"] = ("keyword", "import")
        for n in subs:
            out.setdefault(n, ("module", "module %s" % n))
        return [(n, t, d) for n, (t, d) in out.items()]
    if pkg:
        m = analyzer.load_module(pkg, 0, info)
        if m is None:
            return []
        for n in analyzer.submodules(m):
            out[n] = ("module", "module %s" % n)
        return [(n, t, d) for n, (t, d) in out.items()]
    for d in analyzer.paths:
        for n in list_module_dir(d):
            out.setdefault(n, ("module", "module %s" % n))
    for n in stdlib_names():
        out.setdefault(n, ("module", "module %s" % n))
    return [(n, t, d) for n, (t, d) in out.items()]


def complete(path, line, col, fuzzy, project=None):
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
    if source.startswith("\ufeff"):
        source = source[1:]
    lines = re.split(r"\r\n|\r|\n", source)
    if line < 1 or line > len(lines):
        raise SithError("line out of range")
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise SithError("column out of range")

    before = cur[:col]
    if line_state(before) is not None:
        return []
    k = len(before)
    while k > 0 and _is_ident_char(before[k - 1]):
        k -= 1
    prefix = before[k:]
    if prefix and prefix[0].isdigit():
        return []

    norm_source = "\n".join(lines)
    abspath = os.path.realpath(path)
    root = os.path.realpath(project) if project else os.path.dirname(abspath)
    analyzer = Analyzer(root)
    tree = tolerant_parse(norm_source)
    info = ModuleInfo(analyzer, abspath, norm_source, tree,
                      analyzer.dotted_name(abspath, os.path.splitext(
                          os.path.basename(path))[0]))
    analyzer.static_modules[abspath] = info
    scope = find_scope(info, lines, line, col)

    head = before[:k]
    attr_ctx = head.endswith(".")
    imp = import_context(analyzer, info, _logical_head(lines, line, head))
    if imp is not None:
        entries = [(n, t, d, t == "keyword") for n, t, d in imp]
    elif attr_ctx:
        expr = extract_receiver(head)
        if not expr:
            return []
        if re.fullmatch(r"\d+", expr):
            return []
        try:
            node = ast.parse(expr, mode="eval").body
        except SyntaxError:
            return []
        vals = analyzer.infer_all(node, scope, line)
        if not vals:
            return []
        members = {}
        for val in vals:
            for n, d in analyzer.members(val).items():
                members.setdefault(n, d)
        entries = [(n, t, d, False) for n, (t, d) in members.items()]
    else:
        names = analyzer.visible_names(scope, line)
        entries = [(n, t, d, False) for n, (t, d) in names.items()]
        entries += [(kw, "keyword", kw, True) for kw in KEYWORDS]

    results = []
    pl = prefix.lower()
    for n, t, d, is_kw in entries:
        if prefix:
            if fuzzy:
                if not fuzzy_match(prefix, n):
                    continue
            elif SETTINGS.get("case_insensitive", True):
                if not n.lower().startswith(pl):
                    continue
            elif not n.startswith(prefix):
                continue
        results.append((n, t, d, is_kw))
    results.sort(key=lambda r: sort_key((r[0], r[3])))
    bracket = SETTINGS.get("add_bracket", False)
    return [{"name": n, "complete": n[len(prefix):] + (
        "(" if bracket and t in ("function", "class") else ""),
        "type": t, "description": d}
        for n, t, d, _ in results]


# ---------------------------------------------------------------------------
# Navigation: infer / goto
# ---------------------------------------------------------------------------

class NotOnName(SithError):
    pass


def read_source(path):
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
    return source


def _src_lines(info):
    ls = getattr(info, "_split_lines", None)
    if ls is None or getattr(info, "_split_src", None) is not info.source:
        ls = info.source.split("\n")
        info._split_lines = ls
        info._split_src = info.source
    return ls


def _tokens_in(info, stmt):
    """NAME tokens (string, line, col) of a statement."""
    lines = _src_lines(info)
    seg = "\n".join(lines[stmt.lineno - 1:_end(stmt)]) + "\n"
    out = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(seg).readline):
            if tok.type == tokenize.NAME:
                out.append((tok.string, tok.start[0] + stmt.lineno - 1, tok.start[1]))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    return out


def _import_name_pos(info, stmt, bound):
    toks = _tokens_in(info, stmt)
    seen_import = False
    for i, (t, ln, c) in enumerate(toks):
        if t == "import":
            seen_import = True
            continue
        if seen_import and t == bound:
            return ln, c
    return stmt.lineno, stmt.col_offset


def _def_name_pos(info, node):
    lines = _src_lines(info)
    ln = node.lineno
    text = lines[ln - 1] if ln - 1 < len(lines) else ""
    m = re.compile(r"(async\s+def|def|class)\s+(%s)\b" % re.escape(node.name)).search(
        text, node.col_offset)
    if m:
        return ln, m.start(2)
    return ln, node.col_offset


def source_segment(mod, node):
    """Cached equivalent of ast.get_source_segment for a ModuleInfo."""
    try:
        lineno = node.lineno - 1
        end_lineno = node.end_lineno - 1
        col = node.col_offset
        end_col = node.end_col_offset
    except AttributeError:
        return None
    if end_lineno is None or end_col is None:
        return None
    lines = getattr(mod, "_seg_lines", None)
    if lines is None:
        try:
            lines = ast._splitlines_no_ff(mod.source)
        except Exception:
            lines = mod.source.splitlines(True)
        mod._seg_lines = lines
    if end_lineno >= len(lines):
        return None
    if end_lineno == lineno:
        return lines[lineno].encode()[col:end_col].decode()
    first = lines[lineno].encode()[col:].decode()
    last = lines[end_lineno].encode()[:end_col].decode()
    return "".join([first] + lines[lineno + 1:end_lineno] + [last])


class Navigator:
    def __init__(self, analyzer, info, root, follow=False):
        self.an = analyzer
        self.info = info
        self.root = root
        self.follow_imports = follow

    # ------------- import following -------------
    def goto_binding(self, b):
        if self.follow_imports and b.kind in ("import", "from"):
            r = self.follow(b, set())
            if r:
                return r
            if b.scope.module is not self.info:
                return None  # caller falls back to the local import site
        return [self.binding_def(b)]

    def module_def(self, m):
        if m is None or m.info is None:
            return None
        return [self.value_def(m)]

    def follow(self, b, seen):
        """Follow an import binding to its final definition (list) or None."""
        if id(b) in seen or len(seen) > 100:
            return None
        seen.add(id(b))
        an = self.an
        mod = b.scope.module
        if b.kind == "import":
            return self.module_def(an.load_module(b.data, 0, mod))
        if b.kind != "from":
            return [self.binding_def(b)]
        modname, level, attr = b.data
        m = an.load_module(modname, level, mod)
        if m is None or m.info is None:
            return None
        bs = an.export_bindings(m, attr)
        if bs:
            out = []
            for bb in bs:
                if bb.kind in ("import", "from"):
                    r = self.follow(bb, seen)
                    if r is None:
                        return None
                    out.extend(r)
                else:
                    out.append(self.binding_def(bb))
            return out
        if m.info.pkgdir:
            path = an.find_in_dir(m.info.pkgdir, attr)
            if path:
                return self.module_def(an.module_from_path(path, attr))
        return None

    def defs_for_bindings(self, bs):
        out = []
        fallback = False
        for b in bs:
            r = self.goto_binding(b)
            if r is None:
                fallback = True
            else:
                out.extend(r)
        return out, fallback

    # ------------- naming helpers -------------
    def relpath(self, mod):
        if mod is None or not mod.path:
            return ""
        try:
            return os.path.relpath(mod.path, self.root).replace(os.sep, "/")
        except ValueError:
            return mod.path

    def modname(self, mod):
        if getattr(mod, "is_stub", False):
            return mod.name
        rp = self.relpath(mod)
        if rp.endswith(".py"):
            rp = rp[:-3]
        if rp.startswith("../"):
            return mod.name
        parts = [p for p in rp.split("/") if p]
        if parts and parts[-1] == "__init__" and len(parts) > 1:
            parts = parts[:-1]
        return ".".join(parts) or mod.name

    def qual(self, scope):
        parts = []
        sc = scope
        while sc is not None and sc.kind != "module":
            parts.append(sc.node.name)
            sc = sc.parent
        return list(reversed(parts))

    def full(self, scope, name):
        return ".".join([self.modname(scope.module)] + self.qual(scope) + [name])

    def seg(self, mod, node):
        try:
            t = source_segment(mod, node)
        except Exception:
            t = None
        if t is None:
            try:
                t = ast.unparse(node)
            except Exception:
                t = ""
        return " ".join(t.split()) if "\n" in t else t

    def mk(self, name, typ, full, path, line, col, desc, doc):
        return {"name": name, "type": typ, "full_name": full, "module_path": path,
                "line": line, "column": col, "description": desc, "docstring": doc or ""}

    # ------------- value definitions -------------
    def func_desc(self, node):
        try:
            params = ast.unparse(node.args)
        except Exception:
            params = "..."
        return "def %s(%s)" % (node.name, params)

    def node_def(self, node, scope, typ=None):
        if scope.module.is_stub:
            ps = self.an.py_scope(scope)
            if ps is not None:
                kinds = ("class",) if isinstance(node, ast.ClassDef) else ("def",)
                for b in reversed(ps.bindings):
                    if b.name == node.name and b.kind in kinds:
                        node, scope = b.node, ps
                        break
        mod = scope.module
        ln, col = _def_name_pos(mod, node)
        if isinstance(node, ast.ClassDef):
            t = typ or "class"
            desc = "instance of %s" % node.name if t == "instance" else "class %s" % node.name
        else:
            t = typ or "function"
            desc = self.func_desc(node)
        try:
            doc = ast.get_docstring(node) or ""
        except Exception:
            doc = ""
        return self.mk(node.name, t, self.full(scope, node.name), self.relpath(mod),
                       ln, col, desc, doc)

    def py_full(self, obj, name):
        m = getattr(obj, "__module__", None) or "builtins"
        q = getattr(obj, "__qualname__", None) or name
        return "%s.%s" % (m, q)

    def value_def(self, v):
        if isinstance(v, ClassVal):
            return self.node_def(v.node, v.scope, "class")
        if isinstance(v, FuncVal):
            return self.node_def(v.node, v.scope, "function")
        if isinstance(v, InstanceVal):
            c = v.cls
            if isinstance(c, ClassVal):
                return self.node_def(c.node, c.scope, "instance")
            if isinstance(c, PyClassVal):
                if c.cls is type(None):
                    return self.mk("None", "instance", "builtins.None", "", 0, 0,
                                   "instance of None", "")
                n = c.name
                return self.mk(n, "instance", self.py_full(c.cls, n), "", 0, 0,
                               "instance of %s" % n, "")
        if isinstance(v, PyClassVal):
            n = v.name
            return self.mk(n, "class", self.py_full(v.cls, n), "", 0, 0, "class %s" % n,
                           inspect.getdoc(v.cls) or "")
        if isinstance(v, PyFuncVal):
            n = getattr(v.obj, "__name__", "function")
            try:
                sig = str(inspect.signature(v.obj))
            except Exception:
                sig = "(...)"
            full = self.py_full(v.obj, n)
            if getattr(v.obj, "__self__", None) is builtins:
                full = "builtins." + n
            return self.mk(n, "function", full, "", 0, 0, "def %s%s" % (n, sig), "")
        if isinstance(v, ModuleVal):
            short = v.name.split(".")[-1]
            if v.info is not None:
                return self.mk(short, "module", self.modname(v.info), self.relpath(v.info),
                               1, 0, "module %s" % short, ast.get_docstring(v.info.tree) or ""
                               if isinstance(v.info.tree, ast.Module) else "")
            return self.mk(short, "module", v.name, "", 0, 0, "module %s" % short, "")
        if isinstance(v, RuntimeVal):
            mod = v.entry.get("module")
            full = "%s.%s" % (mod, v.name) if isinstance(mod, str) and mod else v.name
            doc = v.entry.get("value")
            return self.mk(v.key, v.type, full, "", 0, 0, "%s (runtime)" % v.type,
                           doc if isinstance(doc, str) else "")
        return None

    # ------------- binding definitions -------------
    def binding_def(self, b):
        if b.scope.module.is_stub and b.kind != "param":
            ps = self.an.py_scope(b.scope)
            if ps is not None:
                pbs = [x for x in ps.bindings if x.name == b.name and x.kind != "star"]
                if pbs:
                    return self.binding_def(pbs[-1])
        sc = b.scope
        mod = sc.module
        path = self.relpath(mod)
        full = self.full(sc, b.name)
        if b.kind in ("def", "class"):
            return self.node_def(b.node, sc)
        if b.kind == "param":
            a = b.node
            return self.mk(b.name, "param", full, path, a.lineno, a.col_offset,
                           "param %s" % b.name, "")
        if b.kind in ("import", "from"):
            s = b.stmt
            ln, col = _import_name_pos(mod, s, b.name)
            if b.kind == "import":
                typ = "module"
                fn = b.data if b.data == b.name else None
                for a in s.names:
                    if (a.asname or a.name.split(".")[0]) == b.name:
                        fn = a.name if a.asname else a.name.split(".")[0]
                fn = fn or b.name
            else:
                modname, level, attr = b.data
                fn = ((modname + ".") if modname else "") + attr
                if level:
                    m = self.an.load_module(modname, level, mod)
                    if m is not None and m.info is not None:
                        fn = self.modname(m.info) + "." + attr
                vals = self.an.infer_binding_all(b)
                typ = describe_value(b.name, vals[0])[0] if vals else "module"
                if typ == "statement":
                    typ = "instance"
            return self.mk(b.name, typ, fn, path, ln, col, self.seg(mod, s), "")
        # assignments and other statements
        node = b.node
        ln, col = b.lineno, 0
        if isinstance(node, ast.Name):
            ln, col = node.lineno, node.col_offset
        elif isinstance(node, ast.AnnAssign):
            ln, col = node.target.lineno, node.target.col_offset
        elif isinstance(node, ast.NamedExpr):
            ln, col = node.target.lineno, node.target.col_offset
        elif isinstance(node, ast.ExceptHandler):
            for t, tl, tc in _tokens_in(mod, ast.Pass(lineno=node.lineno,
                                                      end_lineno=node.lineno)):
                if t == b.name:
                    ln, col = tl, tc
        elif hasattr(node, "lineno"):
            ln, col = node.lineno, node.col_offset
        desc = self.binding_desc(b)
        return self.mk(b.name, "statement", full, path, ln, col, desc, "")

    def binding_desc(self, b):
        mod = b.scope.module
        if b.kind == "assign" and b.data is not None:
            return self.seg(mod, b.data)
        if b.kind == "annassign":
            value, ann = b.data
            if value is not None:
                return self.seg(mod, value)
            return self.seg(mod, b.node)
        s = b.stmt
        if s is None or not hasattr(s, "lineno"):
            return ""
        lines = _src_lines(mod)
        return lines[s.lineno - 1].strip() if s.lineno - 1 < len(lines) else ""

    def self_attr_def(self, cls, name, attr):
        value, fsc, ln, tgt = attr
        mod = fsc.module
        line = _end(tgt)
        col = (tgt.end_col_offset or 0) - len(name)
        csc = self.an.class_scope(cls)
        desc = self.seg(mod, value) if value is not None else \
            _src_lines(mod)[ln - 1].strip()
        return self.mk(name, "statement", self.full(csc, name), self.relpath(mod),
                       line, col, desc, "")

    # ------------- cursor target -------------
    def target_at(self, line, col):
        """Return (kind, node, extra) for the identifier/literal at cursor."""
        exact = []
        edge = []

        def consider(lo, hi, item, ln):
            if ln != line:
                return
            if lo <= col < hi:
                exact.append((hi - lo, item))
            elif col == hi and hi > lo:
                edge.append((hi - lo, item))

        for n in ast.walk(self.info.tree):
            if isinstance(n, ast.Name):
                consider(n.col_offset, n.end_col_offset, ("name", n, None), n.lineno)
            elif isinstance(n, ast.Attribute):
                hi = n.end_col_offset
                consider(hi - len(n.attr), hi, ("attr", n, None), n.end_lineno)
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                ln, c = _def_name_pos(self.info, n)
                consider(c, c + len(n.name), ("def", n, None), ln)
            elif isinstance(n, ast.arg):
                consider(n.col_offset, n.col_offset + len(n.arg), ("arg", n, None), n.lineno)
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                if n.lineno <= line <= _end(n):
                    seen_import = isinstance(n, ast.Import)
                    for t, tl, tc in _tokens_in(self.info, n):
                        if t == "import":
                            seen_import = True
                            continue
                        if t in ("from", "as"):
                            continue
                        consider(tc, tc + len(t), ("alias" if seen_import else "frommod",
                                                   n, t), tl)
            elif isinstance(n, ast.Constant):
                if n.lineno == n.end_lineno:
                    consider(n.col_offset, n.end_col_offset, ("const", n, None), n.lineno)
            elif isinstance(n, ast.keyword) and n.arg and hasattr(n, "lineno"):
                consider(n.col_offset, n.col_offset + len(n.arg), ("kwarg", n, None),
                         n.lineno)
            elif isinstance(n, ast.ExceptHandler) and n.name:
                for t, tl, tc in _tokens_in(self.info, ast.Pass(lineno=n.lineno,
                                                                end_lineno=n.lineno)):
                    if t == n.name:
                        consider(tc, tc + len(t), ("except", n, None), tl)
        for group in (exact, edge):
            if group:
                group.sort(key=lambda x: x[0])
                return group[0][1]
        return None

    def scope_of_node(self, node):
        """Find the scope whose body directly contains node (by walking)."""
        info = self.info

        def walk(sc_node, scope):
            for child in ast.iter_child_nodes(sc_node):
                r = visit(child, scope)
                if r is not None:
                    return r
            return None

        def visit(n, scope):
            if n is node:
                return scope
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                for d in n.decorator_list + getattr(n, "bases", []) + [
                        k for k in getattr(n, "keywords", [])]:
                    r = visit(d, scope)
                    if r is not None:
                        return r
                if not isinstance(n, ast.ClassDef):
                    r = visit(n.args, scope)
                    if r is not None:
                        # defaults/annotations are in outer scope; args themselves inner
                        if isinstance(node, ast.arg):
                            return info.scope_for(n, scope)
                        return r
                    if n.returns is not None:
                        r = visit(n.returns, scope)
                        if r is not None:
                            return r
                inner = info.scope_for(n, scope)
                for s in n.body:
                    r = visit(s, inner)
                    if r is not None:
                        return r
                return None
            for c in ast.iter_child_nodes(n):
                r = visit(c, scope)
                if r is not None:
                    return r
            return None

        return walk(info.tree, info.scope) or info.scope

    def own_binding(self, scope, node):
        for b in scope.bindings:
            if b.node is node or getattr(b.node, "target", None) is node:
                return b
        return None

    # ------------- commands -------------
    def run(self, mode, line, col):
        tgt = self.target_at(line, col)
        if tgt is None:
            raise NotOnName("cursor is not on a name")
        kind, node, extra = tgt
        an = self.an
        defs = []
        if kind == "const":
            if mode == "infer":
                defs = [self.value_def(v) for v in an.infer_all(node, self.info.scope, line)]
            return defs
        scope = self.scope_of_node(node)
        if kind == "name":
            if isinstance(node.ctx, (ast.Store, ast.Del)):
                b = self.own_binding(scope, node)
                if b is not None:
                    if mode == "goto":
                        return [self.binding_def(b)]
                    return [self.value_def(v) for v in an.infer_binding_all(b)]
            if mode == "infer":
                return [self.value_def(v) for v in an.infer_all(node, scope, line)]
            items, _c, _s = an.lookup_all(node.id, scope, line)
            for it in items:
                if isinstance(it, Binding):
                    r = self.goto_binding(it)
                    if r is None:
                        r = self.star_fallback(node.id, scope, line)
                    defs.extend(r)
                else:
                    defs.append(self.value_def(it))
            return defs
        if kind == "attr":
            if mode == "infer":
                return [self.value_def(v) for v in an.infer_all(node, scope, line)]
            name = node.attr
            if isinstance(node.ctx, ast.Store):
                mod = scope.module
                return [self.mk(name, "statement", self.full(scope, name),
                                self.relpath(mod), _end(node),
                                node.end_col_offset - len(name),
                                self._store_desc(node, scope), "")]
            for base in an.infer_all(node.value, scope, line):
                defs.extend(self.attr_defs(base, name))
            return defs
        if kind == "def":
            b = self.own_binding(scope, node)
            if mode == "goto" and b is not None:
                return [self.binding_def(b)]
            if isinstance(node, ast.ClassDef):
                return [self.node_def(node, scope, "class")]
            return [self.node_def(node, scope, "function")]
        if kind == "arg":
            fsc = scope
            b = self.own_binding(fsc, node)
            if b is None:
                return []
            if mode == "goto":
                return [self.binding_def(b)]
            return [self.value_def(v) for v in an.infer_binding_all(b)]
        if kind == "except":
            b = self.own_binding(scope, node)
            if b is None:
                return []
            if mode == "goto":
                return [self.binding_def(b)]
            return [self.value_def(v) for v in an.infer_binding_all(b)]
        if kind == "alias":
            b = None
            for a in node.names:
                bound = a.asname or a.name.split(".")[0]
                if extra in (a.asname, a.name, a.name.split(".")[0]) or \
                        extra in a.name.split("."):
                    for bb in scope.bindings:
                        if bb.stmt is node and bb.name == bound:
                            b = bb
                    if b is not None:
                        break
            if b is None:
                return []
            if mode == "goto":
                if self.follow_imports and isinstance(node, ast.Import):
                    for a in node.names:
                        parts = a.name.split(".")
                        if (a.asname or parts[0]) == b.name and extra in parts \
                                and extra != a.asname:
                            target = ".".join(parts[:parts.index(extra) + 1])
                            r = self.module_def(an.load_module(target, 0, self.info))
                            if r:
                                return r
                            return [self.binding_def(b)]
                return self.goto_binding(b) or [self.binding_def(b)]
            return [self.value_def(v) for v in an.infer_binding_all(b)]
        if kind == "frommod":
            parts = (node.module or "").split(".")
            if extra in parts:
                modname = ".".join(parts[:parts.index(extra) + 1])
            else:
                modname = node.module
            m = an.load_module(modname, node.level or 0, self.info)
            return [self.value_def(m)] if m is not None else []
        if kind == "kwarg":
            call = None
            for n in ast.walk(self.info.tree):
                if isinstance(n, ast.Call) and node in n.keywords:
                    call = n
                    break
            if call is None:
                return []
            for f in an.infer_all(call.func, scope, line):
                fn = None
                if isinstance(f, FuncVal):
                    fn = f
                elif isinstance(f, ClassVal):
                    init = an.class_attr(f, "__init__")
                    fn = init if isinstance(init, FuncVal) else None
                if fn is None:
                    continue
                fsc = fn.scope.module.scope_for(fn.node, fn.scope)
                for b in fsc.bindings:
                    if b.kind == "param" and b.name == node.arg:
                        if mode == "goto":
                            defs.append(self.binding_def(b))
                        else:
                            defs.extend(self.value_def(v) for v in an.infer_binding_all(b))
            return defs
        return []

    def star_fallback(self, name, scope, line):
        """Local import site for a name whose import chain is unresolvable."""
        for sc, limit in self.an.flow_chain(scope, line):
            if sc.module is not self.info:
                continue
            stars = [b for b in sc.bindings if b.kind == "star"
                     and (limit is None or b.lineno <= limit)]
            for st in reversed(stars):
                m = self.an.load_module(st.data[0], st.data[1], sc.module)
                if m is not None and self.an.export_bindings(m, name):
                    ln, col = st.stmt.lineno, st.stmt.col_offset
                    return [self.mk(name, "module" if False else "statement",
                                    self.full(sc, name), self.relpath(sc.module), ln, col,
                                    self.seg(sc.module, st.stmt), "")]
        return []

    def _store_desc(self, node, scope):
        mod = scope.module
        for n in ast.walk(mod.tree):
            if isinstance(n, ast.Assign) and any(
                    t is node or node in ast.walk(t) for t in n.targets):
                return self.seg(mod, n.value)
            if isinstance(n, ast.AnnAssign) and n.target is node and n.value is not None:
                return self.seg(mod, n.value)
        lines = _src_lines(mod)
        return lines[node.lineno - 1].strip()

    def attr_defs(self, base, name):
        an = self.an
        out = []
        if isinstance(base, ModuleVal) and base.info is not None:
            bs = an.module_attr_bindings(base, name)
            if not bs:
                bs = an.export_bindings(base, name)
            if bs:
                out = []
                for b in bs:
                    r = self.goto_binding(b)
                    out.extend(r if r is not None else [self.binding_def(b)])
                return out
            return [d for d in (self.value_def(v) for v in an.module_attr_all(base, name))
                    if d is not None]
        cls = None
        if isinstance(base, InstanceVal) and isinstance(base.cls, ClassVal):
            cls = base.cls
            attrs = an.self_attrs(cls)
            if name in attrs:
                owner = cls
                tgt_scope = attrs[name][1]
                # owner class = class whose scope contains the method
                psc = tgt_scope.parent
                if psc is not None and psc.kind == "class":
                    owner = ClassVal(psc.node, psc.parent)
                return [self.self_attr_def(owner, name, attrs[name])]
        elif isinstance(base, ClassVal):
            cls = base
        if cls is not None:
            bs = an.class_attr_bindings(cls, name)
            if bs:
                out = []
                for b in bs:
                    r = self.goto_binding(b)
                    out.extend(r if r is not None else [self.binding_def(b)])
                return out
        for v in an.get_attr_all(base, name):
            d = self.value_def(v)
            if d is not None:
                out.append(d)
        return out


def navigate(mode, path, line, col, project=None, follow=False):
    source = read_source(path)
    lines = re.split(r"\r\n|\r|\n", source)
    if line < 1 or line > len(lines):
        raise SithError("line out of range")
    if col < 0 or col > len(lines[line - 1]):
        raise SithError("column out of range")
    norm = "\n".join(lines)
    abspath = os.path.realpath(path)
    root = os.path.realpath(project) if project else os.path.dirname(abspath)
    analyzer = Analyzer(root)
    tree = tolerant_parse(norm)
    info = ModuleInfo(analyzer, abspath, norm, tree,
                      analyzer.dotted_name(abspath, os.path.splitext(
                          os.path.basename(path))[0]))
    analyzer.static_modules[abspath] = info
    nav = Navigator(analyzer, info, root, follow)
    defs = [d for d in nav.run(mode, line, col) if d is not None]
    uniq_defs = []
    seen = set()
    for d in defs:
        k = json.dumps(d, sort_keys=True)
        if k not in seen:
            seen.add(k)
            uniq_defs.append(d)
    uniq_defs.sort(key=lambda d: (d["module_path"], d["line"], d["column"]))
    return uniq_defs


# ---------------------------------------------------------------------------
# Shared setup
# ---------------------------------------------------------------------------

def load_target(path, project=None):
    source = read_source(path)
    lines = re.split(r"\r\n|\r|\n", source)
    norm = "\n".join(lines)
    abspath = os.path.realpath(path)
    root = os.path.realpath(project) if project else os.path.dirname(abspath)
    analyzer = Analyzer(root)
    tree = tolerant_parse(norm)
    info = ModuleInfo(analyzer, abspath, norm, tree,
                      analyzer.dotted_name(abspath, os.path.splitext(
                          os.path.basename(path))[0]))
    analyzer.static_modules[abspath] = info
    return analyzer, info, lines, root


def check_pos(lines, line, col):
    if line < 1 or line > len(lines):
        raise SithError("line out of range")
    if col < 0 or col > len(lines[line - 1]):
        raise SithError("column out of range")


_SKIP_DIRS = {"__pycache__", "node_modules", "site-packages", "dist-packages"}


def project_files(root, target=None):
    out = []
    for d, dirs, files in os.walk(root):
        keep = []
        for x in sorted(dirs):
            if x.startswith(".") or x in _SKIP_DIRS:
                continue
            if os.path.isfile(os.path.join(d, x, "pyvenv.cfg")):
                continue
            keep.append(x)
        dirs[:] = keep
        for f in sorted(files):
            if f.endswith(".py"):
                out.append(os.path.realpath(os.path.join(d, f)))
    if target is not None and target not in out:
        out.append(target)
    return sorted(set(out))


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------

def call_context(lines, line, col):
    """(callee expr, completed arg segments, current segment) or None."""
    depths = _line_depths(lines)
    j = line - 1
    while j > 0 and (depths[j] > 0 or lines[j - 1].rstrip().endswith("\\")):
        j -= 1
    text = "\n".join(lines[j:line - 1] + [lines[line - 1][:col]])
    stack = []
    i = 0
    n = len(text)
    quote = None
    while i < n:
        c = text[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == "\n" and len(quote) == 1:
                quote = None
                i += 1
                continue
            if text.startswith(quote, i):
                i += len(quote)
                quote = None
                continue
            i += 1
            continue
        if c == "#":
            k = text.find("\n", i)
            i = n if k < 0 else k
            continue
        if c in "\"'":
            if text.startswith(c * 3, i):
                quote = c * 3
                i += 3
            else:
                quote = c
                i += 1
            continue
        if c in "([{":
            stack.append([c, i, []])
        elif c in ")]}":
            if stack:
                stack.pop()
        elif c == "," and stack:
            stack[-1][2].append(i)
        i += 1
    for k in range(len(stack) - 1, -1, -1):
        ch, pos, commas = stack[k]
        if ch != "(":
            continue
        before = text[:pos].rstrip()
        if not before:
            continue
        last = before[-1]
        if _is_ident_char(last):
            m = re.search(r"([A-Za-z_]\w*)$", before)
            word = m.group(1) if m else ""
            if not word or word in KEYWORD_SET:
                continue
            if re.search(r"(^|[^\w.])(def|class)\s+[A-Za-z_]\w*$", before):
                return None
        elif last not in ")]":
            continue
        callee = extract_receiver(before + ".")
        if not callee:
            continue
        starts = [pos + 1] + [c + 1 for c in commas]
        segs = [text[starts[t]:commas[t]] for t in range(len(commas))]
        cur = text[starts[-1]:]
        return callee, segs, cur
    return None


_KW_ARG_RE = re.compile(r"^\s*([A-Za-z_]\w*)\s*=(?!=)")


def classify_arg(seg):
    s = seg.strip()
    if s.startswith("**"):
        return ("kwunpack", None)
    if s.startswith("*"):
        return ("star", None)
    m = _KW_ARG_RE.match(seg)
    if m:
        return ("kw", m.group(1))
    return ("pos", None)


def param_index(params, segs, cur):
    """params: list of (name, kind); kind in posonly,pos,var,kwonly,varkw."""
    before = [classify_arg(s) for s in segs]
    ck, cname = classify_arg(cur)
    var_i = next((i for i, (_, k) in enumerate(params) if k == "var"), None)
    varkw_i = next((i for i, (_, k) in enumerate(params) if k == "varkw"), None)
    if ck == "kw":
        for i, (nm, k) in enumerate(params):
            if nm == cname and k in ("pos", "kwonly"):
                return i
        return varkw_i
    if ck == "kwunpack":
        return varkw_i
    if any(k in ("kw", "kwunpack") for k, _ in before):
        return None
    npos = sum(1 for k, _ in before if k in ("pos", "star"))
    positional = [i for i, (_, k) in enumerate(params) if k in ("posonly", "pos")]
    if npos < len(positional):
        return positional[npos]
    return var_i


def _seg_text(mod, node):
    if node is None:
        return ""
    t = None
    try:
        t = source_segment(mod, node)
    except Exception:
        t = None
    if t is None:
        try:
            t = ast.unparse(node)
        except Exception:
            t = "..."
    return " ".join(t.split()) if "\n" in t else t


def ast_params(fn, mod, drop_first):
    a = fn.args
    out = []
    pos = list(getattr(a, "posonlyargs", []))
    npo = len(pos)
    allp = pos + list(a.args)
    off = len(allp) - len(a.defaults)

    def render(arg, default, prefix=""):
        s = prefix + arg.arg
        if arg.annotation is not None:
            s += ": " + _seg_text(mod, arg.annotation)
        if default is not None:
            s += "=" + _seg_text(mod, default)
        return s

    for i, arg in enumerate(allp):
        if drop_first and i == 0:
            continue
        d = a.defaults[i - off] if i >= off else None
        out.append((arg.arg, "posonly" if i < npo else "pos", render(arg, d)))
    if a.vararg:
        out.append((a.vararg.arg, "var", render(a.vararg, None, "*")))
    for arg, d in zip(a.kwonlyargs, a.kw_defaults):
        out.append((arg.arg, "kwonly", render(arg, d)))
    if a.kwarg:
        out.append((a.kwarg.arg, "varkw", render(a.kwarg, None, "**")))
    return out


def _decos(fn):
    return [d.id if isinstance(d, ast.Name) else getattr(d, "attr", "")
            for d in fn.decorator_list]


def py_params(obj, drop_self=False):
    sig = inspect.signature(obj)
    out = []
    kinds = {inspect.Parameter.POSITIONAL_ONLY: "posonly",
             inspect.Parameter.POSITIONAL_OR_KEYWORD: "pos",
             inspect.Parameter.VAR_POSITIONAL: "var",
             inspect.Parameter.KEYWORD_ONLY: "kwonly",
             inspect.Parameter.VAR_KEYWORD: "varkw"}
    for i, p in enumerate(sig.parameters.values()):
        if drop_self and i == 0 and p.name in ("self", "cls"):
            continue
        k = kinds[p.kind]
        s = ("*" if k == "var" else "**" if k == "varkw" else "") + p.name
        if p.annotation is not inspect.Parameter.empty:
            s += ": " + inspect.formatannotation(p.annotation)
        if p.default is not inspect.Parameter.empty:
            s += "=" + repr(p.default)
        out.append((p.name, k, s))
    ret = None
    if sig.return_annotation is not inspect.Signature.empty:
        ret = inspect.formatannotation(sig.return_annotation)
    return out, ret


class SigBuilder:
    def __init__(self, analyzer, nav):
        self.an = analyzer
        self.nav = nav

    def overloads(self, f):
        sc = f.scope
        node = f.node
        same = [b.node for b in sc.bindings if b.kind == "def" and b.name == node.name]
        ovl = [n for n in same if "overload" in _decos(n)]
        return ovl or [node]

    def func_sigs(self, f, name=None, as_class=None):
        out = []
        sc = f.scope
        is_method = sc.kind == "class" and "staticmethod" not in _decos(f.node)
        for node in self.overloads(f):
            mod = sc.module
            params = ast_params(node, mod, is_method)
            nm = name or node.name
            desc = "def %s(%s)" % (nm, ", ".join(p[2] for p in params))
            if node.returns is not None and as_class is None:
                desc += " -> " + _seg_text(mod, node.returns)
            if as_class is not None:
                doc = ast.get_docstring(as_class.node) or ast.get_docstring(node) or ""
                anchor = (as_class.scope.module, as_class.node.lineno)
            else:
                doc = ast.get_docstring(node) or ""
                anchor = (mod, node.lineno)
            out.append((self.sort_key(*anchor), nm, params, desc, doc))
        return out

    def sort_key(self, mod, line):
        if mod.is_stub and mod.py_info is not None:
            mod = mod.py_info
        return (self.nav.relpath(mod), line)

    def class_sigs(self, cls):
        an = self.an
        for meth in ("__init__", "__new__"):
            vals = an.class_attr_all(cls, meth)
            fv = [v for v in vals if isinstance(v, FuncVal)]
            if fv:
                out = []
                for f in fv:
                    out.extend(self.func_sigs(f, cls.name, cls))
                return out
        # dataclass-like: fields from annotated class attributes
        params = []
        if any(d in ("dataclass",) for d in _decos(cls.node)) or any(
                isinstance(d, ast.Call) and getattr(d.func, "id", getattr(d.func, "attr", ""))
                == "dataclass" for d in cls.node.decorator_list):
            mod = cls.scope.module
            for s in cls.node.body:
                if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name):
                    t = s.target.id + ": " + _seg_text(mod, s.annotation)
                    if s.value is not None:
                        t += "=" + _seg_text(mod, s.value)
                    params.append((s.target.id, "pos", t))
        desc = "def %s(%s)" % (cls.name, ", ".join(p[2] for p in params))
        return [(self.sort_key(cls.scope.module, cls.node.lineno), cls.name, params, desc,
                 ast.get_docstring(cls.node) or "")]

    def py_sigs(self, v):
        obj = v.cls if isinstance(v, PyClassVal) else v.obj
        name = getattr(obj, "__name__", "function")
        drop = isinstance(v, PyFuncVal) and getattr(obj, "__objclass__", None) is not None
        try:
            params, ret = py_params(obj, drop)
        except Exception:
            if obj is print:
                params = [("values", "var", "*values"), ("sep", "kwonly", "sep=' '"),
                          ("end", "kwonly", "end='\\n'"), ("file", "kwonly", "file=None"),
                          ("flush", "kwonly", "flush=False")]
                ret = None
            else:
                return []
        desc = "def %s(%s)" % (name, ", ".join(p[2] for p in params))
        if ret and isinstance(v, PyFuncVal):
            desc += " -> " + ret
        doc = inspect.getdoc(obj) or ""
        return [(("", 0), name, params, desc, doc)]

    def sigs_for(self, v):
        if isinstance(v, FuncVal):
            return self.func_sigs(v)
        if isinstance(v, ClassVal):
            return self.class_sigs(v)
        if isinstance(v, (PyFuncVal, PyClassVal)):
            return self.py_sigs(v)
        return []


def signatures(path, line, col, project=None):
    analyzer, info, lines, root = load_target(path, project)
    check_pos(lines, line, col)
    if line_state(lines[line - 1][:col]) == "comment":
        return []
    ctx = call_context(lines, line, col)
    if ctx is None:
        return []
    callee, segs, cur = ctx
    try:
        node = ast.parse(callee.replace("\n", " ").strip(), mode="eval").body
    except SyntaxError:
        return []
    scope = find_scope(info, lines, line, col)
    vals = analyzer.infer_all(node, scope, line)
    nav = Navigator(analyzer, info, root)
    sb = SigBuilder(analyzer, nav)
    raw = []
    for v in vals:
        try:
            raw.extend(sb.sigs_for(v))
        except RecursionError:
            raise
        except Exception:
            continue
    raw.sort(key=lambda r: r[0])
    out = []
    seen = set()
    for _k, name, params, desc, doc in raw:
        key = (_k, desc)
        if key in seen:
            continue
        seen.add(key)
        out.append({"name": name, "params": [p[2] for p in params],
                    "index": param_index([(p[0], p[1]) for p in params], segs, cur),
                    "description": desc, "docstring": doc})
    return out


# ---------------------------------------------------------------------------
# References
# ---------------------------------------------------------------------------

class RefResolver:
    def __init__(self, analyzer):
        self.an = analyzer

    def scope_ident(self, sc, name):
        mod = sc.module
        if mod.is_stub and mod.py_info is not None:
            mod = mod.py_info
        qual = []
        s = sc
        while s is not None and s.kind != "module":
            qual.append((s.kind, s.node.name,
                         s.node.lineno if s.kind == "function" else 0))
            s = s.parent
        return ("s", _norm(mod.path or ""), tuple(reversed(qual)), name)

    def mod_ident(self, m):
        if m is None:
            return None
        if m.info is not None:
            info = m.info
            if info.is_stub and info.py_info is not None:
                info = info.py_info
            return ("m", _norm(info.path))
        return ("m", m.name)

    def follow(self, b, seen=None):
        seen = seen if seen is not None else set()
        if id(b) in seen or len(seen) > 50:
            return self.scope_ident(b.scope, b.name)
        seen.add(id(b))
        an = self.an
        mod = b.scope.module
        if b.kind == "import":
            r = self.mod_ident(an.load_module(b.data, 0, mod))
            return r or self.scope_ident(b.scope, b.name)
        if b.kind != "from":
            return self.scope_ident(b.scope, b.name)
        modname, level, attr = b.data
        m = an.load_module(modname, level, mod)
        if m is None:
            return self.scope_ident(b.scope, b.name)
        return self.module_attr_ident(m, attr, seen) or self.scope_ident(b.scope, b.name)

    def module_attr_ident(self, m, attr, seen=None):
        an = self.an
        if m.info is not None:
            bs = an.export_bindings(m, attr)
            if bs:
                return self.from_bindings(bs, seen)
            if m.info.pkgdir:
                p = an.find_in_dir(m.info.pkgdir, attr)
                if p:
                    return self.mod_ident(an.module_from_path(p, attr))
            st = an.stub_for(m.info)
            if st is not None:
                sbs = an.reach(st.scope, attr, None)[0]
                if sbs:
                    return self.from_bindings(sbs, seen)
            return self.scope_ident(m.info.scope, attr)
        if m.real is not None:
            try:
                v = getattr(m.real, attr)
                if isinstance(v, types.ModuleType):
                    return ("m", v.__name__)
            except Exception:
                pass
            return ("r", m.name, attr)
        return None

    def from_bindings(self, bs, seen=None):
        non_imp = [b for b in bs if b.kind not in ("import", "from")]
        if non_imp:
            return self.scope_ident(non_imp[0].scope, non_imp[0].name)
        return self.follow(bs[-1], seen)

    @staticmethod
    def _declared(sc, name, kinds):
        if sc.kind != "function":
            return False
        stack = list(sc.node.body)
        while stack:
            n = stack.pop()
            if isinstance(n, kinds) and name in n.names:
                return True
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                              ast.Lambda)):
                continue
            stack.extend(ast.iter_child_nodes(n))
        return False

    def name_ident(self, scope, name, comps=(), line=None):
        an = self.an
        for comp in reversed(comps):
            for g in comp.generators:
                for t in ast.walk(g.target):
                    if isinstance(t, ast.Name) and t.id == name:
                        return ("c", _norm(scope.module.path or ""), comp.lineno,
                                comp.col_offset, name)
        for sc, _limit in an.flow_chain(scope, None):
            if sc.kind == "function" and self._declared(sc, name, (ast.Global, ast.Nonlocal)):
                continue
            bs = [b for b in sc.bindings if b.name == name and b.kind != "star"]
            if bs:
                return self.from_bindings(bs)
            for st in reversed([b for b in sc.bindings if b.kind == "star"]):
                m = an.load_module(st.data[0], st.data[1], sc.module)
                if m is not None and an.is_exported(m, name):
                    r = self.module_attr_ident(m, name) if m.real is None else ("r", m.name, name)
                    if m.real is not None and not hasattr(m.real, name):
                        continue
                    if m.info is not None and not an.export_bindings(m, name):
                        continue
                    if r:
                        return r
        if hasattr(builtins, name):
            return ("b", name)
        return ("u", _norm(scope.module.path or ""), name)

    def attr_ident(self, node, scope):
        an = self.an
        name = node.attr
        for v in an.infer_all(node.value, scope, node.lineno):
            if isinstance(v, ModuleVal):
                r = self.module_attr_ident(v, name)
                if r:
                    return r
                continue
            cls = None
            if isinstance(v, InstanceVal):
                cls = v.cls
            elif isinstance(v, (ClassVal, PyClassVal)):
                cls = v
            if isinstance(cls, ClassVal):
                bs = an.class_attr_bindings(cls, name)
                if bs:
                    return self.scope_ident(bs[0].scope, name)
                sa = an.self_attrs(cls).get(name)
                if sa is not None:
                    owner = sa[1].parent
                    if owner is not None and owner.kind == "class":
                        return self.scope_ident(owner, name)
                return self.scope_ident(an.class_scope(cls), name)
            if isinstance(cls, PyClassVal):
                return ("r", cls.name, name)
        return ("ua", _norm(scope.module.path or ""), name)

    def ident(self, info, occ):
        kind, node, extra = occ
        smap = self.an.scope_map(info)
        scope, comps = smap.get(id(node), (info.scope, ()))
        if kind == "name":
            return self.name_ident(scope, node.id, comps)
        if kind == "attr":
            return self.attr_ident(node, scope)
        if kind == "def":
            return self.name_ident(scope, node.name)
        if kind == "arg":
            return self.scope_ident(scope, node.arg)
        if kind == "except":
            return self.name_ident(scope, node.name)
        if kind == "alias":
            an = self.an
            for a in node.names:
                bound = a.asname or a.name.split(".")[0]
                parts = a.name.split(".")
                if extra == bound or (extra == a.name and isinstance(node, ast.ImportFrom)):
                    for b in scope.bindings:
                        if b.stmt is node and b.name == bound:
                            return self.follow(b)
                if isinstance(node, ast.Import) and extra in parts:
                    target = ".".join(parts[:parts.index(extra) + 1])
                    return self.mod_ident(an.load_module(target, 0, info)) or ("u", extra)
            return ("u", extra)
        if kind == "frommod":
            parts = (node.module or "").split(".")
            modname = ".".join(parts[:parts.index(extra) + 1]) if extra in parts \
                else node.module
            return self.mod_ident(self.an.load_module(modname, node.level or 0, info)) \
                or ("u", extra)
        return None


def occurrences(info):
    """List of (line, col, spelled name, (kind, node, extra), is_definition)."""
    out = []
    for n in ast.walk(info.tree):
        if isinstance(n, ast.Name):
            out.append((n.lineno, n.col_offset, n.id, ("name", n, None),
                        isinstance(n.ctx, ast.Store)))
        elif isinstance(n, ast.Attribute):
            out.append((n.end_lineno, n.end_col_offset - len(n.attr), n.attr,
                        ("attr", n, None), isinstance(n.ctx, ast.Store)))
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            ln, c = _def_name_pos(info, n)
            out.append((ln, c, n.name, ("def", n, None), True))
        elif isinstance(n, ast.arg):
            out.append((n.lineno, n.col_offset, n.arg, ("arg", n, None), True))
        elif isinstance(n, ast.ExceptHandler) and n.name:
            for t, tl, tc in _tokens_in(info, ast.Pass(lineno=n.lineno, end_lineno=n.lineno)):
                if t == n.name:
                    out.append((tl, tc, t, ("except", n, None), True))
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            bound = set(a.asname or (a.name if isinstance(n, ast.ImportFrom)
                                     else a.name.split(".")[0]) for a in n.names)
            seen_import = isinstance(n, ast.Import)
            for t, tl, tc in _tokens_in(info, n):
                if t == "import":
                    seen_import = True
                    continue
                if t in ("from", "as"):
                    continue
                if seen_import:
                    out.append((tl, tc, t, ("alias", n, t), t in bound))
                else:
                    out.append((tl, tc, t, ("frommod", n, t), False))
    return out


def references(path, line, col, scope_kind="file", project=None):
    analyzer, info, lines, root = load_target(path, project)
    check_pos(lines, line, col)
    nav = Navigator(analyzer, info, root)
    tgt = nav.target_at(line, col)
    if tgt is None:
        raise NotOnName("cursor is not on a name")
    res = RefResolver(analyzer)
    kind, node, extra = tgt
    name = {"name": lambda: node.id, "attr": lambda: node.attr,
            "def": lambda: node.name, "arg": lambda: node.arg,
            "except": lambda: node.name, "alias": lambda: extra,
            "frommod": lambda: extra}.get(kind)
    if name is None:
        return []
    name = name()
    target = res.ident(info, tgt)
    if target is None:
        return []
    if scope_kind == "project":
        files = project_files(root, info.path)
    else:
        files = [info.path]
    out = {}
    for f in files:
        minfo = info if f == info.path else analyzer.load_static(f)
        if minfo is None:
            continue
        for ln, c, spelled, occ, is_def in occurrences(minfo):
            if spelled != name:
                continue
            try:
                ident = res.ident(minfo, occ)
            except RecursionError:
                raise
            except Exception:
                ident = None
            if ident != target:
                continue
            rp = nav.relpath(minfo)
            key = (rp, ln, c)
            if key in out:
                out[key]["is_definition"] = out[key]["is_definition"] or is_def
                continue
            out[key] = {"module_path": rp, "line": ln, "column": c,
                        "is_definition": bool(is_def)}
    return [out[k] for k in sorted(out)]


# ---------------------------------------------------------------------------
# Search / names
# ---------------------------------------------------------------------------

def search(query, project=None):
    root = os.path.realpath(project) if project else os.path.realpath(os.getcwd())
    analyzer = Analyzer(root)
    q = query.lower()
    results = []
    for f in project_files(root):
        info = analyzer.load_static(f)
        if info is None:
            continue
        nav = Navigator(analyzer, info, root)
        stack = [info.scope]
        while stack:
            sc = stack.pop()
            for b in sc.bindings:
                if b.kind == "class":
                    stack.append(info.scope_for(b.node, sc))
                if b.kind not in ("def", "class", "assign", "annassign"):
                    continue
                nl = b.name.lower()
                if q not in nl:
                    continue
                group = 0 if nl == q else 1 if nl.startswith(q) else 2
                try:
                    d = nav.binding_def(b)
                except Exception:
                    continue
                d = dict(d)
                d.pop("docstring", None)
                results.append((group, d["module_path"], d["line"], d["column"], d))
    results.sort(key=lambda r: r[:4])
    out = []
    seen = set()
    for r in results:
        k = (r[1], r[2], r[3], r[4]["name"])
        if k in seen:
            continue
        seen.add(k)
        out.append(r[4])
    return out


def names(path, all_scopes=False, project=None):
    analyzer, info, lines, root = load_target(path, project)
    nav = Navigator(analyzer, info, root)
    out = []
    stack = [info.scope]
    while stack:
        sc = stack.pop()
        for b in sc.bindings:
            if b.kind == "star":
                continue
            if all_scopes and b.kind in ("def", "class"):
                stack.append(info.scope_for(b.node, sc))
            try:
                d = dict(nav.binding_def(b))
            except Exception:
                continue
            d["is_definition"] = True
            out.append(d)
    out.sort(key=lambda d: (d["line"], d["column"]))
    uniq_out = []
    seen = set()
    for d in out:
        k = json.dumps(d, sort_keys=True)
        if k not in seen:
            seen.add(k)
            uniq_out.append(d)
    return uniq_out


# ---------------------------------------------------------------------------
# Refactoring
# ---------------------------------------------------------------------------

class RefactorError(SithError):
    pass


def _valid_ident(name):
    return bool(name) and name.isidentifier() and not keyword.iskeyword(name)


def _bc2c(text, bcol):
    """Convert a UTF-8 byte column (as used by ast) to a character column."""
    if text.isascii():
        return bcol
    return len(text.encode("utf-8")[:bcol].decode("utf-8", "ignore"))


class FileText:
    """Editable view of a source file (normalized newlines, original style kept)."""

    def __init__(self, path, source=None):
        self.path = path
        raw = read_source(path) if source is None else source
        self.newline = "\r\n" if "\r\n" in raw else "\n"
        self.original = raw
        self.text = "\n".join(re.split(r"\r\n|\r|\n", raw))
        self.lines = self.text.split("\n")
        self.edits = []

    def line(self, ln):
        return self.lines[ln - 1] if 1 <= ln <= len(self.lines) else ""

    def ccol(self, ln, bcol):
        return _bc2c(self.line(ln), bcol)

    def npos(self, node):
        """Character based (line, col, end_line, end_col) of an ast node."""
        return (node.lineno, self.ccol(node.lineno, node.col_offset),
                node.end_lineno, self.ccol(node.end_lineno, node.end_col_offset))

    def seg(self, l1, c1, l2, c2):
        if l1 == l2:
            return self.line(l1)[c1:c2]
        parts = [self.line(l1)[c1:]]
        parts += [self.line(i) for i in range(l1 + 1, l2)]
        parts.append(self.line(l2)[:c2])
        return "\n".join(parts)

    def node_text(self, node):
        return self.seg(*self.npos(node))

    def offset(self, ln, col):
        off = 0
        for i in range(ln - 1):
            off += len(self.lines[i]) + 1
        return off + col

    def replace(self, l1, c1, l2, c2, new):
        self.edits.append((self.offset(l1, c1), self.offset(l2, c2), new))

    def insert(self, ln, col, new):
        self.replace(ln, col, ln, col, new)

    def result(self):
        text = self.text
        for a, b, new in sorted(self.edits, key=lambda e: (e[0], e[1]), reverse=True):
            text = text[:a] + new + text[b:]
        if self.newline != "\n":
            text = text.replace("\n", self.newline)
        return text

    def changed(self):
        return self.result() != self.original


def _parents(tree):
    par = {}
    for n in ast.walk(tree):
        for c in ast.iter_child_nodes(n):
            par[id(c)] = n
    return par


def _diff_text(old, new, from_p, to_p):
    a = old.splitlines(True)
    b = new.splitlines(True)
    if a and not a[-1].endswith(("\n", "\r")):
        a[-1] += "\n"
    if b and not b[-1].endswith(("\n", "\r")):
        b[-1] += "\n"
    return "".join(difflib.unified_diff(a, b, fromfile="a/" + from_p, tofile="b/" + to_p))


def _refactor_output(changes, renames, diff):
    """changes: list of (old_rel, new_rel, old_text, new_text)."""
    if diff:
        out = []
        for old_rel, new_rel, old, new in sorted(changes, key=lambda c: c[0]):
            if old_rel != new_rel:
                out.append("rename from %s\nrename to %s\n" % (old_rel, new_rel))
            if old != new:
                out.append(_diff_text(old, new, old_rel, new_rel))
        sys.stdout.write("".join(out))
        return 0
    cf = {}
    for old_rel, new_rel, old, new in changes:
        if old != new:
            cf[new_rel] = new
    sys.stdout.write(json.dumps({"changed_files": dict(sorted(cf.items())),
                                 "renames": dict(sorted(renames.items()))},
                                separators=(",", ":")) + "\n")
    return 0


def _rel(root, path):
    try:
        return os.path.relpath(path, root).replace(os.sep, "/")
    except ValueError:
        return path


def _occ_name(kind, node, extra):
    return {"name": lambda: node.id, "attr": lambda: node.attr,
            "def": lambda: node.name, "arg": lambda: node.arg,
            "kwarg": lambda: node.arg,
            "except": lambda: node.name, "alias": lambda: extra,
            "frommod": lambda: extra}.get(kind, lambda: None)()


def _ref_sites(path, line, col, project, scope_kind, with_kwargs=False):
    analyzer, info, lines, root = load_target(path, project)
    check_pos(lines, line, col)
    nav = Navigator(analyzer, info, root)
    tgt = nav.target_at(line, col)
    if tgt is None:
        raise NotOnName("cursor is not on a name")
    name = _occ_name(*tgt)
    if name is None:
        raise NotOnName("cursor is not on a name")
    res = RefResolver(analyzer)
    if tgt[0] == "kwarg":
        target = _kwarg_ident(analyzer, res, info, tgt[1])
    else:
        target = res.ident(info, tgt)
    if target is None:
        raise NotOnName("cursor is not on a name")
    files = project_files(root, info.path) if scope_kind == "project" else [info.path]
    sites = []
    seen = set()
    for f in files:
        minfo = info if f == info.path else analyzer.load_static(f)
        if minfo is None:
            continue
        for ln, c, spelled, occ, is_def in occurrences(minfo):
            if spelled != name:
                continue
            try:
                ident = res.ident(minfo, occ)
            except RecursionError:
                raise
            except Exception:
                ident = None
            if ident != target:
                continue
            key = (minfo.path, ln, c)
            if key in seen:
                continue
            seen.add(key)
            sites.append((minfo, ln, c, occ, is_def))
        if with_kwargs and target[0] == "s":
            for n in ast.walk(minfo.tree):
                if not isinstance(n, ast.Call):
                    continue
                for kw in n.keywords:
                    if kw.arg != name or not hasattr(kw, "lineno"):
                        continue
                    try:
                        ident = _kwarg_ident(analyzer, res, minfo, kw, n)
                    except RecursionError:
                        raise
                    except Exception:
                        ident = None
                    if ident != target:
                        continue
                    key = (minfo.path, kw.lineno, kw.col_offset)
                    if key not in seen:
                        seen.add(key)
                        sites.append((minfo, kw.lineno, kw.col_offset,
                                      ("kwarg", kw, None), False))
    return analyzer, info, root, res, tgt, name, target, sites


def _kwarg_ident(an, res, info, kw, call=None):
    if call is None:
        for n in ast.walk(info.tree):
            if isinstance(n, ast.Call) and any(k is kw for k in n.keywords):
                call = n
                break
    if call is None:
        return None
    scope, _c = an.scope_map(info).get(id(call), (info.scope, ()))
    for f in an.infer_all(call.func, scope, call.lineno):
        fn = None
        if isinstance(f, FuncVal):
            fn = f
        elif isinstance(f, ClassVal):
            init = an.class_attr(f, "__init__")
            fn = init if isinstance(init, FuncVal) else None
        if fn is None:
            continue
        fsc = fn.scope.module.scope_for(fn.node, fn.scope)
        for b in fsc.bindings:
            if b.kind == "param" and b.name == kw.arg:
                return res.scope_ident(fsc, kw.arg)
    return None


# ----------------------------------------------------------------- rename

def rename(path, line, col, new_name, project=None, diff=False):
    if not _valid_ident(new_name):
        raise RefactorError("invalid identifier: %r" % new_name)
    analyzer, info, root, res, tgt, name, target, sites = \
        _ref_sites(path, line, col, project, "project", with_kwargs=True)
    if target[0] in ("b", "r") or (target[0] == "m" and not os.path.isabs(target[1])):
        raise RefactorError("cannot rename built-in or external name %r" % name)
    if target[0] == "s" and target[1] and not _within(target[1], root):
        raise RefactorError("cannot rename name defined outside the project: %r" % name)
    renames = {}
    path_moves = {}
    if target[0] == "m":
        mpath = target[1]
        if not _within(mpath, root):
            raise RefactorError("cannot rename module outside the project: %r" % name)
        if os.path.basename(mpath) == "__init__.py":
            old = os.path.dirname(mpath)
            new = os.path.join(os.path.dirname(old), new_name)
        else:
            old = mpath
            new = os.path.join(os.path.dirname(mpath), new_name + os.path.splitext(mpath)[1])
        if os.path.basename(old) != os.path.basename(new):
            if os.path.exists(new):
                raise RefactorError("cannot rename: %s already exists" % _rel(root, new))
            renames[_rel(root, old)] = _rel(root, new)
            path_moves[old] = new
    if new_name != name:
        _check_rename_collision(analyzer, res, sites, new_name, target)
    texts = {}
    for minfo, ln, c, occ, is_def in sites:
        ft = texts.get(minfo.path)
        if ft is None:
            ft = texts[minfo.path] = FileText(minfo.path)
        lt = ft.line(ln)
        cc = c
        if lt[cc:cc + len(name)] != name:
            cc = _bc2c(lt, c)
            if lt[cc:cc + len(name)] != name:
                continue
        ft.replace(ln, cc, ln, cc + len(name), new_name)

    def moved(p):
        for old, new in path_moves.items():
            if p == old:
                return new
            if p.startswith(old + os.sep):
                return new + p[len(old):]
        return p

    changes = []
    for p, ft in texts.items():
        if ft.edits:
            changes.append((_rel(root, p), _rel(root, moved(p)), ft.original, ft.result()))
    for old, new in path_moves.items():
        if not any(c[0] == _rel(root, old) for c in changes):
            changes.append((_rel(root, old), _rel(root, new), "", ""))
    return _refactor_output(changes, renames, diff)


def _check_rename_collision(analyzer, res, sites, new_name, target):
    smaps = {}
    for minfo, ln, c, occ, is_def in sites:
        kind, node, extra = occ
        sm = smaps.get(id(minfo))
        if sm is None:
            sm = smaps[id(minfo)] = analyzer.scope_map(minfo)
        scope, comps = sm.get(id(node), (minfo.scope, ()))
        if kind == "arg":
            scopes = [scope]
        elif kind == "attr":
            scopes = []
            try:
                for v in analyzer.infer_all(node.value, scope, node.lineno):
                    cls = v.cls if isinstance(v, InstanceVal) else v
                    if isinstance(cls, ClassVal):
                        if analyzer.class_attr_bindings(cls, new_name) or \
                                new_name in analyzer.self_attrs(cls):
                            raise RefactorError(
                                "cannot rename: %r already exists in class %r"
                                % (new_name, cls.name))
            except RefactorError:
                raise
            except Exception:
                pass
            continue
        else:
            scopes = [scope]
        for sc in scopes:
            if any(b.name == new_name for b in sc.bindings):
                raise RefactorError("cannot rename: name %r already exists in scope"
                                    % new_name)
            if kind in ("name",):
                try:
                    other = res.name_ident(sc, new_name, comps)
                except Exception:
                    other = None
                if other is not None and other[0] not in ("b", "u") and other != target:
                    raise RefactorError("cannot rename: name %r already exists in scope"
                                        % new_name)
    # existing uses of new_name (e.g. builtins) that the renamed binding would shadow
    old_name = None
    for minfo, ln, c, occ, is_def in sites:
        old_name = _occ_name(*occ)
        break
    if old_name is None or target[0] not in ("s", "c"):
        return
    for minfo in {id(s[0]): s[0] for s in sites}.values():
        sm = smaps[id(minfo)]
        for n in ast.walk(minfo.tree):
            if not (isinstance(n, ast.Name) and n.id == new_name):
                continue
            scope, comps = sm.get(id(n), (minfo.scope, ()))
            try:
                cur = res.name_ident(scope, new_name, comps)
                if cur[0] not in ("b", "u"):
                    continue
                if res.name_ident(scope, old_name, comps) == target:
                    raise RefactorError("cannot rename: %r would shadow existing name "
                                        "%r used in scope" % (old_name, new_name))
            except RefactorError:
                raise
            except Exception:
                continue


# ----------------------------------------------------------------- inline

_BINPREC = {ast.BitOr: 7, ast.BitXor: 8, ast.BitAnd: 9, ast.LShift: 10, ast.RShift: 10,
            ast.Add: 11, ast.Sub: 11, ast.Mult: 12, ast.Div: 12, ast.FloorDiv: 12,
            ast.Mod: 12, ast.MatMult: 12, ast.Pow: 14}


def _prec(n, text):
    if isinstance(n, ast.NamedExpr):
        return -1
    if isinstance(n, (ast.Yield, ast.YieldFrom)):
        return 0
    if isinstance(n, ast.Tuple):
        t = text.strip()
        if not (t.startswith("(") and t.endswith(")")):
            return 0
        return 16
    if isinstance(n, ast.Lambda):
        return 1
    if isinstance(n, ast.IfExp):
        return 2
    if isinstance(n, ast.BoolOp):
        return 3 if isinstance(n.op, ast.Or) else 4
    if isinstance(n, ast.UnaryOp):
        return 5 if isinstance(n.op, ast.Not) else 13
    if isinstance(n, ast.Compare):
        return 6
    if isinstance(n, ast.BinOp):
        return _BINPREC.get(type(n.op), 12)
    if isinstance(n, ast.Await):
        return 15
    if isinstance(n, ast.Starred):
        return 7
    return 16


def _required(parent, child):
    if isinstance(parent, ast.BinOp):
        p = _BINPREC.get(type(parent.op), 12)
        if child is parent.left:
            return 15 if p == 14 else p
        return 13 if p == 14 else p + 1
    if isinstance(parent, ast.UnaryOp):
        return 5 if isinstance(parent.op, ast.Not) else 13
    if isinstance(parent, ast.BoolOp):
        return (3 if isinstance(parent.op, ast.Or) else 4) + 1
    if isinstance(parent, ast.Compare):
        return 7
    if isinstance(parent, ast.IfExp):
        return 2 if child is parent.orelse else 3
    if isinstance(parent, (ast.Attribute, ast.Subscript)) and child is parent.value:
        return 16
    if isinstance(parent, ast.Call) and child is parent.func:
        return 16
    if isinstance(parent, ast.Await):
        return 16
    if isinstance(parent, ast.Starred):
        return 7
    if isinstance(parent, ast.comprehension):
        return 3
    if isinstance(parent, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Return,
                           ast.Expr)):
        return 0
    if isinstance(parent, ast.Subscript) and child is parent.slice:
        return 0
    return 1


def _wrap_needed(value, text, parent, child):
    t = text.strip()
    if "\n" in t and not _bracketed(t):
        return True
    if isinstance(parent, ast.Attribute) and child is parent.value and \
            isinstance(value, ast.Constant) and isinstance(value.value, int) and \
            not isinstance(value.value, bool):
        return True
    return _prec(value, text) < _required(parent, child)


def _bracketed(t):
    """True if t is fully enclosed by one matching bracket pair."""
    if not t or t[0] not in "([{" or t[-1] not in ")]}":
        return False
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(t).readline))
    except (tokenize.TokenError, SyntaxError):
        return False
    depth = 0
    ops = [tk for tk in toks if tk.type == tokenize.OP]
    for i, tk in enumerate(ops):
        if tk.string in "([{":
            depth += 1
        elif tk.string in ")]}":
            depth -= 1
            if depth == 0 and i != len(ops) - 1:
                return False
    return True


def _stmt_of(node, par):
    n = node
    while n is not None and not isinstance(n, ast.stmt):
        n = par.get(id(n))
    return n


def _body_of(stmt, par):
    p = par.get(id(stmt))
    if p is None:
        return None, None
    for field in ("body", "orelse", "finalbody", "handlers"):
        lst = getattr(p, field, None)
        if isinstance(lst, list) and any(x is stmt for x in lst):
            return p, lst
    return p, None


def _delete_stmt(ft, stmt, par):
    l1, c1, l2, c2 = ft.npos(stmt)
    before = ft.line(l1)[:c1]
    after = ft.line(l2)[c2:]
    after_s = after.lstrip()
    _p, body = _body_of(stmt, par)
    sole = body is not None and len(body) == 1
    if before.strip() == "" and (after_s == "" or after_s.startswith("#")):
        if sole:
            ft.replace(l1, c1, l2, len(ft.line(l2)), "pass")
        elif l2 < len(ft.lines):
            ft.replace(l1, 0, l2 + 1, 0, "")
        elif l1 > 1:
            ft.replace(l1 - 1, len(ft.line(l1 - 1)), l2, len(ft.line(l2)), "")
        else:
            ft.replace(l1, 0, l2, len(ft.line(l2)), "")
        return
    if after_s.startswith(";"):
        rest = after_s[1:]
        skip = len(after) - len(rest) + (len(rest) - len(rest.lstrip()))
        if sole:
            ft.replace(l1, c1, l2, c2, "pass")
        else:
            ft.replace(l1, c1, l2, c2 + skip, "")
        return
    m = re.search(r";\s*$", before)
    if m and not sole:
        ft.replace(l1, m.start(), l2, c2, "")
        return
    ft.replace(l1, c1, l2, c2, "pass")


def inline(path, line, col, project=None, diff=False):
    analyzer, info, root, res, tgt, name, target, sites = \
        _ref_sites(path, line, col, project, "file")
    kind, node, extra = tgt
    if target[0] in ("b", "r", "m"):
        raise RefactorError("cannot inline %r: not a simple assignment" % name)
    par = _parents(info.tree)
    defs = [s for s in sites if s[4]]
    refs = [s for s in sites if not s[4]]
    for s in defs:
        if s[3][0] == "def":
            raise RefactorError("cannot inline a function/class definition")
    if not defs:
        raise RefactorError("cannot inline %r: definition not found" % name)
    if len(defs) > 1:
        raise RefactorError("cannot inline %r: name is assigned more than once" % name)
    dkind, dnode, _ = defs[0][3]
    stmt = par.get(id(dnode)) if dkind == "name" else None
    if not (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
            and stmt.targets[0] is dnode):
        raise RefactorError("cannot inline %r: not a simple assignment" % name)
    refs = [s for s in refs if s[3][0] == "name"]
    if not refs:
        raise RefactorError("name has no references to inline")
    ft = FileText(info.path)
    value = stmt.value
    vtext = ft.node_text(value)
    for minfo, ln, c, occ, is_def in refs:
        rnode = occ[1]
        parent = par.get(id(rnode))
        text = vtext
        if _wrap_needed(value, vtext, parent, rnode):
            text = "(" + vtext + ")"
        l1, c1, l2, c2 = ft.npos(rnode)
        ft.replace(l1, c1, l2, c2, text)
    _delete_stmt(ft, stmt, par)
    rp = _rel(root, info.path)
    return _refactor_output([(rp, rp, ft.original, ft.result())], {}, diff)


# ------------------------------------------------------- extract variable

def _parse_until(s):
    m = re.match(r"^\s*(\d+)\s*:\s*(\d+)\s*$", s or "")
    if not m:
        raise RefactorError("--until must be <line>:<col>")
    return int(m.group(1)), int(m.group(2))


def _target_file(path, project):
    source = read_source(path)
    abspath = os.path.realpath(path)
    root = os.path.realpath(project) if project else os.path.dirname(abspath)
    ft = FileText(abspath, source)
    try:
        tree = ast.parse(ft.text)
    except (SyntaxError, ValueError) as e:
        raise RefactorError("cannot refactor a file with syntax errors: %s" % e)
    return ft, tree, root


def _check_range(ft, line, col, eline, ecol):
    for ln, c in ((line, col), (eline, ecol)):
        if ln < 1 or ln > len(ft.lines):
            raise RefactorError("line out of range")
        if c < 0 or c > len(ft.line(ln)):
            raise RefactorError("column out of range")
    if (eline, ecol) < (line, col):
        raise RefactorError("selection end is before its start")


def _trim(ft, l1, c1, l2, c2):
    def nxt(l, c):
        return (l + 1, 0) if c >= len(ft.line(l)) else (l, c + 1)

    def prv(l, c):
        return (l - 1, len(ft.line(l - 1))) if c == 0 else (l, c - 1)

    while (l1, c1) < (l2, c2):
        ch = ft.line(l1)[c1] if c1 < len(ft.line(l1)) else "\n"
        if ch in " \t\n\\":
            l1, c1 = nxt(l1, c1)
        else:
            break
    while (l1, c1) < (l2, c2):
        pl, pc = prv(l2, c2)
        ch = ft.line(pl)[pc] if pc < len(ft.line(pl)) else "\n"
        if ch in " \t\n":
            l2, c2 = pl, pc
        else:
            break
    return l1, c1, l2, c2


def _find_expr(ft, tree, l1, c1, l2, c2):
    par = _parents(tree)
    cands = {}
    for n in ast.walk(tree):
        if not isinstance(n, ast.expr) or isinstance(n, (ast.Starred, ast.Slice)):
            continue
        if isinstance(getattr(n, "ctx", None), (ast.Store, ast.Del)):
            continue
        p = par.get(id(n))
        if isinstance(p, (ast.JoinedStr, ast.FormattedValue)) and \
                isinstance(n, ast.Constant):
            continue
        if isinstance(p, ast.FormattedValue) and n is p.format_spec:
            continue
        cands.setdefault(ft.npos(n), []).append(n)
    sel = (l1, c1, l2, c2)
    for _ in range(20):
        if sel in cands:
            # outermost node with this exact range
            ns = cands[sel]
            ids = set(id(n) for n in ns)
            for n in ns:
                if id(par.get(id(n))) not in ids:
                    return n, par
            return ns[0], par
        text = ft.seg(*sel)
        if _bracketed(text) and text[0] == "(":
            inner = _trim(ft, sel[0], sel[1] + 1, sel[2], sel[3] - 1)
            sel = inner
            continue
        break
    return None, par


def _stmt_anchor(ft, stmt, par):
    s = stmt
    while True:
        p = par.get(id(s))
        if isinstance(p, ast.stmt) and p.lineno == s.lineno:
            s = p
            continue
        if isinstance(s, ast.If) and isinstance(p, ast.If) and \
                ft.line(s.lineno)[ft.ccol(s.lineno, s.col_offset):].startswith("elif"):
            s = p
            continue
        break
    return s


def extract_variable(path, line, col, until, new_name, project=None, diff=False):
    if not _valid_ident(new_name):
        raise RefactorError("invalid identifier: %r" % new_name)
    eline, ecol = _parse_until(until)
    ft, tree, root = _target_file(path, project)
    _check_range(ft, line, col, eline, ecol)
    l1, c1, l2, c2 = _trim(ft, line, col, eline, ecol)
    node, par = _find_expr(ft, tree, l1, c1, l2, c2)
    if node is None and ecol < len(ft.line(eline)):
        l1, c1, l2, c2 = _trim(ft, line, col, eline, ecol + 1)
        node, par = _find_expr(ft, tree, l1, c1, l2, c2)
    if node is None or (l1, c1) == (l2, c2):
        raise RefactorError("selection is not a complete expression")
    stmt = _stmt_of(node, par)
    if stmt is None:
        raise RefactorError("selection is not a complete expression")
    anchor = _stmt_anchor(ft, stmt, par)
    if anchor.decorator_list if hasattr(anchor, "decorator_list") else False:
        first = min([anchor.lineno] + [d.lineno - 1 for d in anchor.decorator_list])
        first = max(first, 1)
        while first < anchor.lineno and not ft.line(first).lstrip().startswith("@"):
            first += 1
    else:
        first = anchor.lineno
    indent = ft.line(first)[:_indent_of(ft.line(first))]
    text = ft.node_text(node)
    if "\n" in text and not _bracketed(text.strip()):
        text = "(" + text + ")"
    ft.insert(first, 0, "%s%s = %s\n" % (indent, new_name, text))
    ft.replace(l1, c1, l2, c2, new_name)
    rp = _rel(root, ft.path)
    return _refactor_output([(rp, rp, ft.original, ft.result())], {}, diff)


# ------------------------------------------------------- extract function

_COMP_TYPES = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


class _Flow(ast.NodeVisitor):
    """Collect Name loads/stores in approximate evaluation order."""

    def __init__(self):
        self.events = []  # (kind 'L'/'S', name, node)
        self.depth = 0  # nested function/class depth
        self.local_stack = []

    def _shadowed(self, name):
        return any(name in s for s in self.local_stack)

    def emit(self, kind, name, node):
        if self._shadowed(name):
            return
        if self.depth and kind == "S":
            return
        self.events.append((kind, name, node))

    def visit_Name(self, n):
        self.emit("S" if isinstance(n.ctx, (ast.Store, ast.Del)) else "L", n.id, n)

    def visit_Assign(self, n):
        self.visit(n.value)
        for t in n.targets:
            self.visit(t)

    def visit_AnnAssign(self, n):
        if n.value is not None:
            self.visit(n.value)
        self.visit(n.annotation)
        self.visit(n.target)

    def visit_AugAssign(self, n):
        if isinstance(n.target, ast.Name):
            self.emit("L", n.target.id, n.target)
            self.visit(n.value)
            self.emit("S", n.target.id, n.target)
        else:
            self.visit(n.value)
            self.visit(n.target)

    def visit_NamedExpr(self, n):
        self.visit(n.value)
        self.visit(n.target)

    def visit_For(self, n):
        self.visit(n.iter)
        self.visit(n.target)
        for s in n.body + n.orelse:
            self.visit(s)

    visit_AsyncFor = visit_For

    def visit_With(self, n):
        for it in n.items:
            self.visit(it.context_expr)
            if it.optional_vars is not None:
                self.visit(it.optional_vars)
        for s in n.body:
            self.visit(s)

    visit_AsyncWith = visit_With

    def visit_ExceptHandler(self, n):
        if n.type is not None:
            self.visit(n.type)
        if n.name:
            self.emit("S", n.name, n)
        for s in n.body:
            self.visit(s)

    def visit_Import(self, n):
        for a in n.names:
            nm = a.asname or a.name.split(".")[0]
            self.emit("S", nm, n)

    def visit_ImportFrom(self, n):
        for a in n.names:
            if a.name != "*":
                self.emit("S", a.asname or a.name, n)

    def _func(self, n, name=None):
        for d in getattr(n, "decorator_list", []):
            self.visit(d)
        a = n.args
        for d in list(a.defaults) + [x for x in a.kw_defaults if x]:
            self.visit(d)
        if name:
            self.emit("S", name, n)
        params = set(x.arg for x in list(getattr(a, "posonlyargs", [])) + list(a.args) +
                     list(a.kwonlyargs) + [x for x in (a.vararg, a.kwarg) if x])
        local = set(params)
        body = n.body if isinstance(n.body, list) else [n.body]
        for s in body:
            for x in ast.walk(s):
                if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store):
                    local.add(x.id)
        self.local_stack.append(local)
        self.depth += 1
        for s in body:
            self.visit(s)
        self.depth -= 1
        self.local_stack.pop()

    def visit_FunctionDef(self, n):
        self._func(n, n.name)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, n):
        self._func(n)

    def visit_ClassDef(self, n):
        for d in n.decorator_list + n.bases + [k.value for k in n.keywords]:
            self.visit(d)
        self.emit("S", n.name, n)
        self.depth += 1
        for s in n.body:
            self.visit(s)
        self.depth -= 1

    def _comp(self, n, elts):
        local = set()
        for g in n.generators:
            for x in ast.walk(g.target):
                if isinstance(x, ast.Name):
                    local.add(x.id)
        first = True
        for g in n.generators:
            if first:
                self.visit(g.iter)
                self.local_stack.append(local)
                first = False
            else:
                self.visit(g.iter)
            for c in g.ifs:
                self.visit(c)
        for e in elts:
            self.visit(e)
        self.local_stack.pop()

    def visit_ListComp(self, n):
        self._comp(n, [n.elt])

    visit_SetComp = visit_ListComp
    visit_GeneratorExp = visit_ListComp

    def visit_DictComp(self, n):
        self._comp(n, [n.key, n.value])


def _func_locals(fn):
    """Names local to function fn (params + bound names), excluding nested scopes."""
    a = fn.args
    out = set(x.arg for x in list(getattr(a, "posonlyargs", [])) + list(a.args) +
              list(a.kwonlyargs) + [x for x in (a.vararg, a.kwarg) if x])
    glob = set()
    stack = list(fn.body)
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.Global, ast.Nonlocal)):
            glob.update(n.names)
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            out.add(n.id)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(n.name)
            stack.extend(getattr(n, "decorator_list", []))
            continue
        elif isinstance(n, ast.Lambda) or isinstance(n, _COMP_TYPES):
            continue
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for al in n.names:
                if al.name != "*":
                    out.add(al.asname or al.name.split(".")[0])
        elif isinstance(n, ast.ExceptHandler) and n.name:
            out.add(n.name)
        stack.extend(ast.iter_child_nodes(n))
    return out - glob


def _module_vars(tree, skip):
    """Module-level variable names (assignment-like bindings) outside `skip` stmts."""
    out = set()
    skip_ids = set(id(s) for s in skip)
    stack = [s for s in tree.body if id(s) not in skip_ids]
    while stack:
        n = stack.pop()
        if id(n) in skip_ids:
            continue
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                          ast.Lambda) + _COMP_TYPES):
            continue
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            out.add(n.id)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            out.add(n.name)
        stack.extend(ast.iter_child_nodes(n))
    return out


def _select_stmts(ft, tree, line, col, eline, ecol):
    l1, c1, l2, c2 = _trim(ft, line, col, eline, ecol)
    if (l1, c1) >= (l2, c2):
        raise RefactorError("selection does not contain any statement")
    best = None
    stack = [(tree, None)]
    while stack:
        n, _ = stack.pop()
        for field in ("body", "orelse", "finalbody"):
            lst = getattr(n, field, None)
            if not isinstance(lst, list):
                continue
            idx = [i for i, s in enumerate(lst) if isinstance(s, ast.stmt)]
            run = [lst[i] for i in idx if
                   ft.npos(lst[i])[0] >= l1 and ft.npos(lst[i])[2] <= l2]
            if run:
                p = [ft.npos(s) for s in run]
                if (p[0][0], p[0][1]) == (l1, c1) or (p[0][0] == l1 and c1 <= p[0][1]):
                    if (p[-1][2], p[-1][3]) == (l2, c2) or \
                            (p[-1][2] == l2 and c2 >= p[-1][3]):
                        cand = (n, lst, run)
                        if best is None or len(run) >= len(best[2]):
                            best = cand
        for h in getattr(n, "handlers", []) or []:
            stack.append((h, n))
        for field in ("body", "orelse", "finalbody"):
            for s in getattr(n, field, None) or []:
                if isinstance(s, ast.stmt):
                    stack.append((s, n))
        for c in getattr(n, "cases", []) or []:
            stack.append((c, n))
    if best is None:
        raise RefactorError("selection must span complete statements")
    owner, lst, run = best
    # the run must be contiguous and nothing but whitespace/comments outside it
    i0 = next(i for i, s in enumerate(lst) if s is run[0])
    if any(lst[i0 + k] is not run[k] for k in range(len(run))):
        raise RefactorError("selection must span complete statements")
    p0 = ft.npos(run[0])
    pn = ft.npos(run[-1])
    if ft.line(p0[0])[:p0[1]].strip() or \
            (ft.line(pn[2])[pn[3]:].strip() and
             not ft.line(pn[2])[pn[3]:].strip().startswith("#")):
        raise RefactorError("selection must span complete statements (full lines)")
    return owner, lst, run


def extract_function(path, line, col, until, new_name, project=None, diff=False):
    if not _valid_ident(new_name):
        raise RefactorError("invalid identifier: %r" % new_name)
    eline, ecol = _parse_until(until)
    ft, tree, root = _target_file(path, project)
    _check_range(ft, line, col, eline, ecol)
    if ecol == 0 and eline > line:
        eline -= 1
        ecol = len(ft.line(eline))
    owner, lst, run = _select_stmts(ft, tree, line, col, eline, ecol)
    par = _parents(tree)
    for s in run:
        for x in ast.walk(s):
            if isinstance(x, (ast.Yield, ast.YieldFrom)):
                q = x
                while q is not None and not isinstance(q, (ast.FunctionDef,
                                                           ast.AsyncFunctionDef,
                                                           ast.Lambda)):
                    q = par.get(id(q))
                if q is None or not _inside(q, run, par):
                    raise RefactorError("cannot extract code containing yield")
    # enclosing function chain
    funcs = []
    q = par.get(id(run[0]))
    while q is not None:
        if isinstance(q, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs.append(q)
        q = par.get(id(q))
    sel_start = ft.npos(run[0])[:2]
    sel_end = ft.npos(run[-1])[2:]
    flow = _Flow()
    for s in run:
        flow.visit(s)
    if funcs:
        candidates = set()
        for f in funcs:
            candidates |= _func_locals(f)
        scope_node = funcs[0]
    else:
        candidates = _module_vars(tree, run)
        scope_node = tree
    stored = set()
    params = []
    assigned = []
    for kind, nm, n in flow.events:
        if kind == "L":
            if nm not in stored and nm not in params and nm in candidates:
                params.append(nm)
        else:
            stored.add(nm)
            if nm not in assigned:
                assigned.append(nm)
    # ordering of params by first textual appearance
    first_pos = {}
    for kind, nm, n in flow.events:
        if nm in params and hasattr(n, "lineno"):
            pos = (n.lineno, n.col_offset)
            if nm not in first_pos or pos < first_pos[nm]:
                first_pos[nm] = pos
    params.sort(key=lambda nm: first_pos.get(nm, (0, 0)))
    # return values: assigned in selection, loaded after it
    used_after = set()
    for n in ast.walk(scope_node):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
            if ft.npos(n)[:2] > sel_end:
                used_after.add(n.id)
    first_store = {}
    for kind, nm, n in flow.events:
        if kind == "S" and nm not in first_store:
            first_store[nm] = (getattr(n, "lineno", 0), getattr(n, "col_offset", 0))
    returns = [nm for nm in assigned if nm in used_after]
    returns.sort(key=lambda nm: first_store.get(nm, (0, 0)))
    ends_return = isinstance(run[-1], ast.Return)
    if ends_return:
        returns = []
    # anchor for insertion
    if funcs:
        anchor = funcs[0]
        q = par.get(id(anchor))
        while isinstance(q, ast.ClassDef):
            anchor = q
            q = par.get(id(q))
        first = anchor.lineno
        if getattr(anchor, "decorator_list", None):
            first = min([first] + [d.lineno for d in anchor.decorator_list])
            while first > 1 and not ft.line(first).lstrip().startswith("@"):
                first -= 1
        aind = ft.line(first)[:_indent_of(ft.line(first))]
    else:
        first = sel_start[0]
        aind = ft.line(first)[:_indent_of(ft.line(first))]
    # body
    bl1 = sel_start[0]
    bl2 = sel_end[0]
    base = ft.line(bl1)[:_indent_of(ft.line(bl1))]
    body_lines = []
    for i in range(bl1, bl2 + 1):
        t = ft.line(i)
        if t.startswith(base):
            t = t[len(base):]
        elif not t.strip():
            t = ""
        else:
            t = t.lstrip(" \t")
        body_lines.append(aind + "    " + t if t else "")
    if returns:
        body_lines.append(aind + "    return " + ", ".join(returns))
    async_ = any(isinstance(x, (ast.Await, ast.AsyncFor, ast.AsyncWith))
                 and not _nested_in_func(x, run, par) for s in run for x in ast.walk(s))
    header = "%s%sdef %s(%s):" % (aind, "async " if async_ else "", new_name,
                                   ", ".join(params))
    sep = "\n\n" if aind == "" else "\n"
    func_text = header + "\n" + "\n".join(body_lines) + "\n" + sep
    call = "%s(%s)" % (new_name, ", ".join(params))
    if async_:
        call = "await " + call
    if ends_return:
        call = "return " + call
    elif returns:
        call = "%s = %s" % (", ".join(returns), call)
    ft.replace(bl1, 0, bl2, len(ft.line(bl2)), base + call)
    ft.insert(first, 0, func_text)
    rp = _rel(root, ft.path)
    return _refactor_output([(rp, rp, ft.original, ft.result())], {}, diff)


def _inside(node, run, par):
    ids = set(id(s) for s in run)
    q = node
    while q is not None:
        if id(q) in ids:
            return True
        q = par.get(id(q))
    return False


def _nested_in_func(node, run, par):
    ids = set(id(s) for s in run)
    q = par.get(id(node))
    while q is not None and id(q) not in ids:
        if isinstance(q, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return True
        q = par.get(id(q))
    if q is not None and isinstance(q, (ast.FunctionDef, ast.AsyncFunctionDef)) \
            and q is not node:
        return True
    return False


# ----------------------------------------------------------------- errors

def syntax_errors(path):
    source = read_source(path)
    lines = re.split(r"\r\n|\r|\n", source)
    out = []
    seen = set()
    work = list(lines)
    for _ in range(50):
        try:
            compile("\n".join(work), path, "exec", ast.PyCF_ONLY_AST)
            break
        except SyntaxError as e:
            ln = e.lineno or 1
            ln = max(1, min(ln, len(lines)))
            text = lines[ln - 1]
            off = (e.offset or 1) - 1
            col = max(0, min(off, len(text)))
            eln = getattr(e, "end_lineno", None) or ln
            eoff = getattr(e, "end_offset", None)
            if eln < ln:
                eln = ln
            eln = min(eln, len(lines))
            if eoff is None or eoff <= 0:
                ecol = col + 1 if col < len(lines[eln - 1]) else col
            else:
                ecol = eoff - 1
            ecol = max(0, min(ecol, len(lines[eln - 1])))
            if eln == ln and ecol < col:
                ecol = col
            msg = e.msg or "invalid syntax"
            key = (ln, col)
            if key in seen:
                break
            cascade = out and ("indent" in msg.lower())
            if not cascade:
                seen.add(key)
                out.append({"line": ln, "column": col, "until_line": eln,
                            "until_column": ecol, "message": msg})
            # patch the offending region and keep looking for more errors
            depths = _line_depths(work)
            j = ln - 1
            while j > 0 and depths[j] > 0:
                j -= 1
            new = _patch_line(work, j)
            if new == work[j]:
                new = ""
            if new == work[j]:
                break
            work[j] = new
            for k in range(j + 1, len(work)):
                if depths[k] > 0:
                    work[k] = ""
                else:
                    break
        except (ValueError, OverflowError, MemoryError, RecursionError) as e:
            if not out:
                out.append({"line": 1, "column": 0, "until_line": 1, "until_column": 0,
                            "message": str(e)})
            break
    return out


# ---------------------------------------------------------------------------
# Scope context
# ---------------------------------------------------------------------------

def scope_context(path, line, col, project=None):
    analyzer, info, lines, root = load_target(path, project)
    check_pos(lines, line, col)
    sc = find_scope(info, lines, line, col)
    out = []
    while sc is not None and sc.kind != "module":
        node = sc.node
        out.append({"name": getattr(node, "name", "<lambda>"),
                    "type": "class" if sc.kind == "class" else "function",
                    "line": node.lineno, "column": node.col_offset})
        sc = sc.parent
    out.reverse()
    return out


# ---------------------------------------------------------------------------
# Python environments
# ---------------------------------------------------------------------------

_PROBE = ("import sys, json, platform;"
          "print(json.dumps({'version': platform.python_version(),"
          "'prefix': sys.prefix,"
          "'base_prefix': getattr(sys, 'base_prefix', sys.prefix),"
          "'real_prefix': getattr(sys, 'real_prefix', None),"
          "'sys_path': sys.path}))")
_PROBE_CACHE = {}


def probe_python(exe):
    """Run `exe` and return its environment description, or None."""
    import subprocess
    if not exe:
        return None
    exe = os.path.abspath(os.path.expanduser(exe))
    if exe in _PROBE_CACHE:
        return _PROBE_CACHE[exe]
    res = None
    if os.path.isfile(exe) and os.access(exe, os.X_OK):
        try:
            p = subprocess.run([exe, "-c", _PROBE], capture_output=True, text=True,
                               timeout=20, stdin=subprocess.DEVNULL)
            if p.returncode == 0:
                data = json.loads(p.stdout.strip().splitlines()[-1])
                is_venv = bool(data.get("real_prefix")) or \
                    os.path.realpath(data["prefix"]) != os.path.realpath(
                        data["base_prefix"])
                if not is_venv:
                    d = os.path.dirname(os.path.dirname(exe))
                    is_venv = os.path.isfile(os.path.join(d, "pyvenv.cfg"))
                res = {"executable": exe, "version": str(data["version"]),
                       "is_virtualenv": is_venv, "prefix": data["prefix"],
                       "sys_path": [x for x in data.get("sys_path", []) if x]}
        except Exception:
            res = None
    _PROBE_CACHE[exe] = res
    return res


def _version_key(v):
    parts = []
    for x in re.split(r"[.]", v):
        m = re.match(r"(\d+)", x)
        parts.append(int(m.group(1)) if m else 0)
    return parts


def _sorted_envs(envs):
    envs = sorted(envs, key=lambda e: e["executable"])
    envs.sort(key=lambda e: _version_key(e["version"]), reverse=True)
    return [{"executable": e["executable"], "version": e["version"],
             "is_virtualenv": e["is_virtualenv"]} for e in envs]


def _dedup_probe(cands, venv_only=False):
    seen = set()
    out = []
    for c in cands:
        if not c:
            continue
        c = os.path.abspath(os.path.expanduser(c))
        if not os.path.isfile(c):
            continue
        rp = os.path.realpath(c)
        if rp in seen:
            continue
        info = probe_python(c)
        if info is None:
            continue
        if venv_only and not info["is_virtualenv"]:
            continue
        seen.add(rp)
        out.append(info)
    return out


def _venv_python(d):
    for rel in (("bin", "python"), ("bin", "python3"), ("Scripts", "python.exe")):
        p = os.path.join(d, *rel)
        if os.path.isfile(p):
            return p
    return None


def virtualenv_candidates(path=None, project=None):
    cands = []
    if path:
        base = os.path.abspath(os.path.expanduser(path))
        if not os.path.isdir(base):
            raise SithError("directory not found: %s" % path)
        for n in sorted(os.listdir(base)):
            d = os.path.join(base, n)
            if os.path.isdir(d):
                cands.append(_venv_python(d))
    home = os.path.expanduser("~/.virtualenvs")
    if os.path.isdir(home):
        try:
            for n in sorted(os.listdir(home)):
                d = os.path.join(home, n)
                if os.path.isdir(d):
                    cands.append(_venv_python(d))
        except OSError:
            pass
    roots = [os.getcwd()]
    if project:
        roots.append(os.path.abspath(project))
    for r in roots:
        for n in (".venv", "venv"):
            d = os.path.join(r, n)
            if os.path.isdir(d):
                cands.append(_venv_python(d))
    return cands


def find_virtualenvs(path=None, project=None):
    return _sorted_envs(_dedup_probe(virtualenv_candidates(path, project), True))


def list_environments(project=None):
    cands = [sys.executable]
    pat = re.compile(r"^python(\d+(\.\d+)?)?(\.exe)?$")
    dirs = [d for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    dirs += ["/usr/bin", "/usr/local/bin", "/opt/homebrew/bin", "/opt/local/bin"]
    pyenv = os.path.expanduser("~/.pyenv/versions")
    if os.path.isdir(pyenv):
        try:
            dirs += [os.path.join(pyenv, n, "bin") for n in sorted(os.listdir(pyenv))]
        except OSError:
            pass
    seen_dirs = set()
    for d in dirs:
        if d in seen_dirs or not os.path.isdir(d):
            continue
        seen_dirs.add(d)
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            if pat.match(n):
                cands.append(os.path.join(d, n))
    try:
        cands += virtualenv_candidates(None, project)
    except SithError:
        pass
    return _sorted_envs(_dedup_probe(cands))


def default_python(project=None):
    root = os.path.realpath(project) if project else os.getcwd()
    env = load_project_config(root).get("environment_path")
    if isinstance(env, str) and env:
        if not os.path.isabs(env) and os.sep not in env:
            import shutil
            return shutil.which(env) or env
        return env if os.path.isabs(env) else os.path.join(root, env)
    import shutil
    return shutil.which("python3") or shutil.which("python") or sys.executable


def env_info(executable=None, project=None):
    import shutil
    exe = executable if executable else default_python(project)
    if exe and not os.path.exists(exe) and os.sep not in exe:
        exe = shutil.which(exe) or exe
    info = probe_python(exe)
    if info is None:
        raise SithError("not a valid Python executable: %s" % exe)
    return {"executable": info["executable"], "version": info["version"],
            "is_virtualenv": info["is_virtualenv"], "prefix": info["prefix"],
            "sys_path": info["sys_path"]}


# ---------------------------------------------------------------------------
# Project configuration
# ---------------------------------------------------------------------------

def _split_paths(v):
    return [x.strip() for x in v.split(",") if x.strip()]


def project_init(d=None, environment=None, sys_path=None, added_sys_path=None,
                 smart=None):
    d = os.path.abspath(d or os.getcwd())
    if os.path.exists(d) and not os.path.isdir(d):
        raise SithError("not a directory: %s" % d)
    cdir = os.path.join(d, ".sith")
    cpath = os.path.join(cdir, "project.json")
    cfg = {}
    if os.path.isfile(cpath):
        try:
            with open(cpath, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg = data
        except (OSError, ValueError):
            cfg = {}
    cfg.setdefault("environment_path", "")
    cfg.setdefault("sys_path", [])
    cfg.setdefault("added_sys_path", [])
    cfg.setdefault("smart_sys_path", True)
    if environment is not None:
        cfg["environment_path"] = environment
    if sys_path is not None:
        cfg["sys_path"] = _split_paths(sys_path)
    if added_sys_path is not None:
        cfg["added_sys_path"] = _split_paths(added_sys_path)
    if smart is not None:
        cfg["smart_sys_path"] = smart
    try:
        os.makedirs(cdir, exist_ok=True)
        with open(cpath, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")
    except OSError as e:
        raise SithError("cannot write project config: %s" % e)
    _PROJECT_CACHE.pop(os.path.realpath(d), None)
    return cfg


def parse_settings(items):
    out = {}
    for it in items:
        if "=" not in it:
            raise SithError("invalid setting: %s" % it)
        k, v = it.split("=", 1)
        k = k.strip()
        if k not in DEFAULT_SETTINGS:
            raise SithError("unknown setting: %s" % k)
        lv = v.strip().lower()
        if lv == "true":
            out[k] = True
        elif lv == "false":
            out[k] = False
        else:
            raise SithError("invalid value for setting %s: %s" % (k, v))
    return out


def load_namespaces(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except OSError as e:
        raise SithError("cannot read namespaces file: %s" % e)
    except ValueError as e:
        raise SithError("invalid namespaces JSON: %s" % e)
    if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
        raise SithError("namespaces file must be a JSON array of objects")
    return data


USAGE = ("usage: sith.py complete|infer|goto|signatures <file> <line> <col> "
         "[--fuzzy] [--follow-imports] [--project <dir>]\n"
         "       sith.py references <file> <line> <col> [--scope file|project] "
         "[--project <dir>]\n"
         "       sith.py search <query> [--project <dir>]\n"
         "       sith.py names <file> [--all-scopes] [--project <dir>]\n"
         "       sith.py rename <file> <line> <col> --new-name <name> [--diff] "
         "[--project <dir>]\n"
         "       sith.py inline <file> <line> <col> [--diff] [--project <dir>]\n"
         "       sith.py extract-variable|extract-function <file> <line> <col> "
         "--until <line>:<col> --name <name> [--diff] [--project <dir>]\n"
         "       sith.py errors <file>\n"
         "       sith.py context <file> <line> <col> [--project <dir>]\n"
         "       sith.py env list | env find-virtualenvs [--path <dir>] | env info [<exe>]\n"
         "       sith.py project init [<dir>] [--environment <exe>] [--sys-path <p,...>] "
         "[--added-sys-path <p,...>]\n"
         "  analysis commands accept --interpreter [--namespaces <file>] and "
         "--setting key=value\n")


def _emit(key, items):
    sys.stdout.write(json.dumps({key: items}, separators=(",", ":")) + "\n")
    return 0


def _env_project(cmd, rest, opts, project):
    if cmd == "env":
        if not rest:
            raise SithError("missing env subcommand")
        sub = rest[0]
        if sub == "list" and len(rest) == 1:
            return _emit("environments", list_environments(project))
        if sub == "find-virtualenvs" and len(rest) == 1:
            return _emit("environments", find_virtualenvs(opts["--path"], project))
        if sub == "info" and len(rest) <= 2:
            info = env_info(rest[1] if len(rest) == 2 else None, project)
            sys.stdout.write(json.dumps(info, separators=(",", ":")) + "\n")
            return 0
        raise SithError("unknown env subcommand")
    if not rest or rest[0] != "init" or len(rest) > 2:
        raise SithError("usage: project init [<dir>]")
    cfg = project_init(rest[1] if len(rest) == 2 else project,
                       opts["--environment"], opts["--sys-path"],
                       opts["--added-sys-path"], CLI_SETTINGS.get("smart_sys_path"))
    sys.stdout.write(json.dumps(cfg, separators=(",", ":")) + "\n")
    return 0


def main(argv):
    args = list(argv)
    flags = {"--fuzzy": False, "--follow-imports": False, "--all-scopes": False,
             "--diff": False, "--interpreter": False}
    opts = {"--project": None, "--scope": None, "--new-name": None, "--until": None,
            "--name": None, "--namespaces": None, "--environment": None,
            "--sys-path": None, "--added-sys-path": None, "--path": None}
    setting_items = []
    pos = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in flags:
            flags[a] = True
        elif a in opts or a == "--setting":
            if i + 1 >= len(args):
                sys.stderr.write("error: %s requires a value\n" % a)
                return 1
            if a == "--setting":
                setting_items.append(args[i + 1])
            else:
                opts[a] = args[i + 1]
            i += 1
        else:
            m = re.match(r"^(--[\w-]+)=(.*)$", a)
            if m and m.group(1) == "--setting":
                setting_items.append(m.group(2))
            elif m and m.group(1) in opts:
                opts[m.group(1)] = m.group(2)
            else:
                pos.append(a)
        i += 1
    if not pos:
        sys.stderr.write(USAGE)
        return 1
    try:
        CLI_SETTINGS.clear()
        CLI_SETTINGS.update(parse_settings(setting_items))
        if opts["--namespaces"] is not None and not flags["--interpreter"]:
            raise SithError("--namespaces requires --interpreter")
        del NAMESPACES[:]
        if opts["--namespaces"] is not None:
            NAMESPACES.extend(load_namespaces(opts["--namespaces"]))
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    cmd = pos[0]
    project = opts["--project"]
    if cmd in ("env", "project"):
        try:
            return _env_project(cmd, pos[1:], opts, project)
        except SithError as e:
            sys.stderr.write("error: %s\n" % e)
            return 1
    arity = {"complete": 4, "infer": 4, "goto": 4, "signatures": 4, "references": 4,
             "search": 2, "names": 2, "rename": 4, "inline": 4,
             "extract-variable": 4, "extract-function": 4, "errors": 2, "context": 4}
    if cmd not in arity or len(pos) != arity[cmd]:
        sys.stderr.write(USAGE)
        return 1
    scope_kind = opts["--scope"] or "file"
    if cmd == "references" and scope_kind not in ("file", "project"):
        sys.stderr.write("error: --scope must be 'file' or 'project'\n")
        return 1
    if arity[cmd] == 4:
        try:
            line = int(pos[2])
            col = int(pos[3])
        except ValueError:
            sys.stderr.write("error: line and col must be integers\n")
            return 1
    try:
        if cmd == "errors":
            return _emit("errors", syntax_errors(pos[1]))
        if cmd == "context":
            return _emit("context", scope_context(pos[1], line, col, project))
        if cmd == "rename":
            if opts["--new-name"] is None:
                raise RefactorError("--new-name is required")
            return rename(pos[1], line, col, opts["--new-name"], project, flags["--diff"])
        if cmd == "inline":
            return inline(pos[1], line, col, project, flags["--diff"])
        if cmd in ("extract-variable", "extract-function"):
            if opts["--until"] is None:
                raise RefactorError("--until is required")
            if opts["--name"] is None:
                raise RefactorError("--name is required")
            fn = extract_variable if cmd == "extract-variable" else extract_function
            return fn(pos[1], line, col, opts["--until"], opts["--name"], project,
                      flags["--diff"])
        if cmd == "complete":
            try:
                comps = complete(pos[1], line, col, flags["--fuzzy"], project)
            except RecursionError:
                comps = []
            return _emit("completions", comps)
        if cmd in ("infer", "goto"):
            try:
                defs = navigate(cmd, pos[1], line, col, project, flags["--follow-imports"])
            except RecursionError:
                defs = []
            return _emit("definitions", defs)
        if cmd == "signatures":
            try:
                sigs = signatures(pos[1], line, col, project)
            except RecursionError:
                sigs = []
            return _emit("signatures", sigs)
        if cmd == "references":
            try:
                refs = references(pos[1], line, col, scope_kind, project)
            except RecursionError:
                refs = []
            return _emit("references", refs)
        if cmd == "search":
            try:
                res = search(pos[1], project)
            except RecursionError:
                res = []
            return _emit("definitions", res)
        if cmd == "names":
            try:
                res = names(pos[1], flags["--all-scopes"], project)
            except RecursionError:
                res = []
            return _emit("definitions", res)
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    except RecursionError:
        sys.stderr.write("error: recursion limit exceeded\n")
        return 1
    return 1


if __name__ == "__main__":
    sys.setrecursionlimit(10000)
    sys.exit(main(sys.argv[1:]))
