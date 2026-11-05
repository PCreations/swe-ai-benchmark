#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool (autocompletion)."""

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
import tokenize
import types

KEYWORDS = sorted(k for k in keyword.kwlist if not k.startswith("__"))
KEYWORD_SET = set(KEYWORDS)
BLOCKED_IMPORTS = {"antigravity", "this", "__hello__", "__phello__"}
MAX_DEPTH = 40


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

    # ---------------- module loading ----------------
    def dotted_name(self, path, fallback):
        try:
            rp = os.path.relpath(path, self.root).replace(os.sep, "/")
        except ValueError:
            return fallback
        if rp.startswith("../") or rp == "..":
            return fallback
        if rp.endswith(".py"):
            rp = rp[:-3]
        parts = [x for x in rp.split("/") if x and x != "."]
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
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
        path = self.find_local(self.root, name)
        if path:
            return self.module_from_path(path, name)
        if self.find_local(self.root, name.split(".")[0]):
            return None  # top-level package is local; submodule missing
        return self.import_real(name)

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
        if b.node.annotation is not None:
            v = self.from_annotation_all(b.node.annotation, fsc.parent or fsc, fn.lineno)
            if v:
                return v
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
    q = query.lower()
    n = name.lower()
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
    for n in list_module_dir(analyzer.root):
        out[n] = ("module", "module %s" % n)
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
            elif not n.lower().startswith(pl):
                continue
        results.append((n, t, d, is_kw))
    results.sort(key=lambda r: sort_key((r[0], r[3])))
    return [{"name": n, "complete": n[len(prefix):], "type": t, "description": d}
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


def _tokens_in(info, stmt):
    """NAME tokens (string, line, col) of a statement."""
    lines = info.source.split("\n")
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
    lines = info.source.split("\n")
    ln = node.lineno
    text = lines[ln - 1] if ln - 1 < len(lines) else ""
    m = re.compile(r"(async\s+def|def|class)\s+(%s)\b" % re.escape(node.name)).search(
        text, node.col_offset)
    if m:
        return ln, m.start(2)
    return ln, node.col_offset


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
            t = ast.get_source_segment(mod.source, node)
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
        return None

    # ------------- binding definitions -------------
    def binding_def(self, b):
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
        lines = mod.source.split("\n")
        return lines[s.lineno - 1].strip() if s.lineno - 1 < len(lines) else ""

    def self_attr_def(self, cls, name, attr):
        value, fsc, ln, tgt = attr
        mod = fsc.module
        line = _end(tgt)
        col = (tgt.end_col_offset or 0) - len(name)
        csc = self.an.class_scope(cls)
        desc = self.seg(mod, value) if value is not None else \
            mod.source.split("\n")[ln - 1].strip()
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
        lines = mod.source.split("\n")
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


def main(argv):
    args = list(argv)
    fuzzy = False
    if "--fuzzy" in args:
        fuzzy = True
        args = [a for a in args if a != "--fuzzy"]
    follow = False
    if "--follow-imports" in args:
        follow = True
        args = [a for a in args if a != "--follow-imports"]
    project = None
    if "--project" in args:
        i = args.index("--project")
        if i + 1 >= len(args):
            sys.stderr.write("error: --project requires a directory\n")
            return 1
        project = args[i + 1]
        args = args[:i] + args[i + 2:]
    if len(args) != 4 or args[0] not in ("complete", "infer", "goto"):
        sys.stderr.write("usage: sith.py complete|infer|goto <file> <line> <col> "
                         "[--fuzzy] [--project <dir>] [--follow-imports]\n")
        return 1
    cmd = args[0]
    try:
        line = int(args[2])
        col = int(args[3])
    except ValueError:
        sys.stderr.write("error: line and col must be integers\n")
        return 1
    if cmd == "complete":
        try:
            comps = complete(args[1], line, col, fuzzy, project)
        except SithError as e:
            sys.stderr.write("error: %s\n" % e)
            return 1
        except RecursionError:
            comps = []
        sys.stdout.write(json.dumps({"completions": comps}, separators=(",", ":")) + "\n")
        return 0
    try:
        defs = navigate(cmd, args[1], line, col, project, follow)
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    except RecursionError:
        defs = []
    sys.stdout.write(json.dumps({"definitions": defs}, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    sys.setrecursionlimit(10000)
    sys.exit(main(sys.argv[1:]))
