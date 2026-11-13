#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool.

Usage:
    python sith.py complete <file> <line> <col> [--fuzzy] [--project DIR]
    python sith.py infer <file> <line> <col> [--project DIR]
    python sith.py goto <file> <line> <col> [--follow-imports] [--project DIR]
    python sith.py signatures <file> <line> <col> [--project DIR]
    python sith.py references <file> <line> <col> [--scope file|project] [--project DIR]
    python sith.py search <query> [--project DIR]
    python sith.py names <file> [--all-scopes] [--project DIR]
    python sith.py context <file> <line> <col> [--project DIR]
    python sith.py env list | env find-virtualenvs [--path DIR] | env info [EXE]
    python sith.py project init [<dir>] [--environment EXE] [--sys-path P,...] [--added-sys-path P,...]

Analysis commands accept --interpreter [--namespaces FILE]; all commands accept
--setting key=value (case_insensitive, dynamic_params, smart_sys_path, add_bracket).
"""
import ast
import builtins
import contextlib
import importlib
import inspect
import json
import keyword
import os
import re
import sys
import types


class SithError(Exception):
    pass



# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

MAXD = 60


class Value(object):
    def key(self):
        return ('v', id(self))


class ModuleVal(Value):
    def __init__(self, name, obj=None, analysis=None, path=None):
        self.name = name
        self.obj = obj
        self.analysis = analysis
        self.path = path  # directory for packages

    def key(self):
        return ('m', self.name, id(self.obj) if self.obj is not None else None,
                self.analysis.path if self.analysis is not None else self.path)


class ClassVal(Value):
    def __init__(self, node, analysis):
        self.node = node
        self.analysis = analysis

    def key(self):
        return ('c', id(self.node))


class InstanceVal(Value):
    def __init__(self, cls, env=None):
        self.cls = cls
        self.env = env

    def key(self):
        return ('i', id(self.cls.node))


class FuncVal(Value):
    def __init__(self, node, analysis, bound=None):
        self.node = node
        self.analysis = analysis
        self.bound = bound

    def key(self):
        return ('f', id(self.node))


class BClass(Value):
    def __init__(self, t):
        self.t = t

    def key(self):
        return ('bc', self.t)


class BInst(Value):
    def __init__(self, t):
        self.t = t

    def key(self):
        return ('bi', self.t)


class BFunc(Value):
    def __init__(self, obj):
        self.obj = obj

    def key(self):
        o = self.obj
        return ('bf', getattr(o, '__module__', None), getattr(o, '__qualname__', None) or id(o),
                type(getattr(o, '__self__', None)))


class NsVal(Value):
    """A value coming from an interpreter namespace (runtime fallback)."""

    def __init__(self, key, entry):
        self.name = key
        self.entry = entry if isinstance(entry, dict) else {}

    @property
    def typ(self):
        t = self.entry.get('type')
        return t if isinstance(t, str) and t else 'statement'

    def key(self):
        return ('ns', self.name)


class NsAttr(Value):
    """A known attribute name of a runtime namespace value."""

    def __init__(self, owner, name):
        self.owner = owner
        self.name = name

    def key(self):
        return ('nsa', self.owner.name, self.name)


# Global configuration (settings, project config, interpreter namespaces).
DEFAULT_SETTINGS = {'case_insensitive': True, 'dynamic_params': True,
                    'smart_sys_path': True, 'add_bracket': False}
CFG = {
    'settings': dict(DEFAULT_SETTINGS),
    'namespaces': None,      # list of dicts, or None when not in interpreter mode
    'sys_path': [],
    'added_sys_path': [],
    'environment_path': '',
    'config_root': None,
}


def setting(name):
    return CFG['settings'].get(name, DEFAULT_SETTINGS.get(name))


def ns_lookup(name):
    """First-match lookup of a name in the interpreter namespaces."""
    nss = CFG['namespaces']
    if not nss:
        return None
    for ns in nss:
        if isinstance(ns, dict) and name in ns:
            return NsVal(name, ns[name])
    return None


def ns_names():
    out = {}
    for ns in CFG['namespaces'] or []:
        if isinstance(ns, dict):
            for k, e in ns.items():
                if k not in out:
                    out[k] = NsVal(k, e)
    return out


NONE_T = type(None)


def none_val():
    return BInst(NONE_T)


def dedupe(vals):
    seen = set()
    out = []
    for v in vals:
        if v is None:
            continue
        k = v.key()
        if k in seen:
            continue
        seen.add(k)
        out.append(v)
    return out


def first(vals):
    return vals[0] if vals else None


_SAMPLES = {
    int: 0, float: 0.0, complex: 0j, str: '', bytes: b'', bool: False,
    list: [], dict: {}, set: set(), frozenset: frozenset(), tuple: (),
    bytearray: bytearray(), type(None): None,
}


def classify(obj):
    if isinstance(obj, types.ModuleType):
        return ModuleVal(getattr(obj, '__name__', '?'), obj=obj)
    if isinstance(obj, type):
        return BClass(obj)
    if inspect.isroutine(obj) or isinstance(obj, (
            types.BuiltinFunctionType, types.MethodWrapperType,
            types.WrapperDescriptorType, types.MethodDescriptorType,
            types.ClassMethodDescriptorType)):
        return BFunc(obj)
    return BInst(type(obj))


def describe(name, v):
    if isinstance(v, list):
        v = first(v)
    if v is None:
        return 'statement', 'statement'
    if isinstance(v, NsVal):
        return v.typ, '%s (runtime)' % v.typ
    if isinstance(v, NsAttr):
        return 'attribute', 'attribute (runtime)'
    if isinstance(v, ModuleVal):
        return 'module', 'module %s' % name
    if isinstance(v, (ClassVal, BClass)):
        return 'class', 'class %s' % name
    if isinstance(v, (FuncVal, BFunc)):
        return 'function', 'def %s(...)' % name
    if isinstance(v, InstanceVal):
        return 'instance', 'instance of %s' % v.cls.node.name
    if isinstance(v, BInst):
        return 'instance', 'instance of %s' % v.t.__name__
    return 'statement', 'statement'


def instance_of(v):
    if isinstance(v, ClassVal):
        return InstanceVal(v)
    if isinstance(v, BClass):
        return BInst(v.t)
    return None


def _deco_names(func):
    out = []
    for d in getattr(func, 'decorator_list', []):
        if isinstance(d, ast.Call):
            d = d.func
        if isinstance(d, ast.Name):
            out.append(d.id)
        elif isinstance(d, ast.Attribute):
            out.append(d.attr)
    return out

# ---------------------------------------------------------------------------
# Tolerant parsing
# ---------------------------------------------------------------------------

def _indent_of(line):
    return line[:len(line) - len(line.lstrip(' \t'))]


def _fix_unclosed(lines, replaced):
    """Replace statements whose brackets are never closed (heuristic)."""
    depth = 0
    start = None
    in_str = None
    for idx, line in enumerate(lines):
        if depth == 0 and in_str is None:
            if not line.strip():
                continue
            start = idx
        elif in_str is None and line.strip() and start is not None:
            # still inside brackets: if this line is indented no deeper than
            # the statement start and looks like a new statement, the
            # brackets of the statement were never closed.
            if len(_indent_of(line)) <= len(_indent_of(lines[start])) and \
                    re.match(r'\s*([A-Za-z_]\w*\s*(=[^=]|\.|\(|:)|(def|class|if|for|while|return|import|from|with|try)\b)',
                             line):
                for k in range(start, idx):
                    if lines[k].strip():
                        lines[k] = (_indent_of(lines[start]) + 'pass') if k == start else ''
                        replaced[k] = 2
                depth = 0
                start = idx
        i = 0
        n = len(line)
        while i < n:
            c = line[i]
            if in_str is not None:
                if c == '\\':
                    i += 2
                    continue
                if line.startswith(in_str, i):
                    i += len(in_str)
                    in_str = None
                    continue
                i += 1
                continue
            if c == '#':
                break
            if c in '"\'':
                q = c * 3 if line.startswith(c * 3, i) else c
                in_str = q
                i += len(q)
                continue
            if c in '([{':
                depth += 1
            elif c in ')]}':
                depth = max(0, depth - 1)
            i += 1
        if in_str is not None and len(in_str) == 1:
            in_str = None
    if depth > 0 and start is not None:
        for k in range(start, len(lines)):
            if lines[k].strip():
                lines[k] = (_indent_of(lines[start]) + 'pass') if k == start else ''
                replaced[k] = 2


def parse_tolerant(text, cursor_line=None):
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError):
        pass
    lines = text.split('\n')
    replaced = {}

    def try_parse():
        try:
            return ast.parse('\n'.join(lines)), None
        except SyntaxError as e:
            return None, e
        except ValueError as e:
            return None, e

    if cursor_line is not None and 1 <= cursor_line <= len(lines):
        idx = cursor_line - 1
        if lines[idx].strip():
            lines[idx] = _indent_of(lines[idx]) + 'pass'
            replaced[idx] = 1
        tree, err = try_parse()
        if tree is not None:
            return tree

    _fix_unclosed(lines, replaced)
    max_iter = 2 * len(lines) + 20
    for _ in range(max_iter):
        tree, err = try_parse()
        if tree is not None:
            return tree
        lineno = getattr(err, 'lineno', None)
        if not lineno or lineno < 1 or lineno > len(lines):
            # find last non blank line
            lineno = None
            for k in range(len(lines) - 1, -1, -1):
                if lines[k].strip():
                    lineno = k + 1
                    break
            if lineno is None:
                break
        idx = lineno - 1
        state = replaced.get(idx, 0)
        if state == 0:
            orig = lines[idx]
            ind = _indent_of(orig)
            # keep block structure if next non-blank line is more indented
            nxt = None
            for k in range(idx + 1, len(lines)):
                if lines[k].strip():
                    nxt = lines[k]
                    break
            if nxt is not None and len(_indent_of(nxt)) > len(ind) and \
                    not orig.rstrip().endswith((',', '(', '[', '{', '\\')):
                lines[idx] = ind + 'if True:'
            else:
                lines[idx] = ind + 'pass'
            replaced[idx] = 1
        elif state == 1:
            lines[idx] = ''
            replaced[idx] = 2
        else:
            # blank a previous non-blank line
            done = False
            for k in range(idx - 1, -1, -1):
                if lines[k].strip() and replaced.get(k, 0) < 2:
                    if replaced.get(k, 0) == 0:
                        lines[k] = _indent_of(lines[k]) + 'pass'
                        replaced[k] = 1
                    else:
                        lines[k] = ''
                        replaced[k] = 2
                    done = True
                    break
            if not done:
                break
    # Fallback: truncate from the end
    lines = text.split('\n')
    for k in range(len(lines) - 1, -1, -1):
        try:
            return ast.parse('\n'.join(lines[:k]))
        except (SyntaxError, ValueError):
            continue
    return ast.parse('')



# ---------------------------------------------------------------------------
# Scopes and bindings
# ---------------------------------------------------------------------------

class Binding(object):
    __slots__ = ('name', 'line', 'col', 'kind', 'data', 'stmt', 'scope')

    def __init__(self, name, line, kind, data=None, col=0, stmt=None, scope=None):
        self.name = name
        self.line = line
        self.col = col
        self.kind = kind
        self.data = data
        self.stmt = stmt
        self.scope = scope


class Scope(object):
    def __init__(self, node, parent, kind, analysis):
        self.node = node
        self.parent = parent
        self.kind = kind
        self.analysis = analysis
        self.bindings = []
        self.children = []
        self.own = {}

    def add(self, b, owner):
        b.scope = self
        self.bindings.append(b)
        self.own.setdefault(id(owner), []).append(b)

    def find(self, name, limit):
        best = None
        for b in self.bindings:
            if b.name != name:
                continue
            if limit is not None and b.line > limit:
                continue
            best = b
        return best


class _Found(Exception):
    def __init__(self, state):
        Exception.__init__(self)
        self.state = state


INF = 10 ** 9


def _start(n):
    return (n.lineno, n.col_offset)


def _end(n):
    return (getattr(n, 'end_lineno', None) or n.lineno, INF)


def _dedupe_state(st):
    seen = set()
    out = []
    for b, c in st:
        k = (id(b), tuple((x[0], id(x[1]) if len(x) > 2 else None, x[-1]) for x in c))
        if k in seen:
            continue
        seen.add(k)
        out.append((b, c))
    return out


class _Ctx(object):
    def __init__(self):
        self.loops = []


class Analysis(object):
    def __init__(self, path, text, cursor_line=None, project=None):
        self.path = path
        self.dir = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
        self.text = text
        self.lines = text.split('\n')
        self.project = project
        self.tree = parse_tolerant(text, cursor_line)
        self.scopes = {}
        self._flow_cache = {}
        self._selfattr_cache = {}
        self.module_scope = self._build_scope(self.tree, None, 'module')

    # -- building --------------------------------------------------------
    def _build_scope(self, node, parent, kind):
        scope = Scope(node, parent, kind, self)
        self.scopes[node] = scope
        if parent is not None:
            parent.children.append(scope)
        if kind == 'function':
            self._bind_params(node, scope)
        self._collect(node.body, scope)
        return scope

    def _line(self, n):
        return self.lines[n - 1] if 1 <= n <= len(self.lines) else ''

    def def_name_pos(self, node):
        kw = 'class' if isinstance(node, ast.ClassDef) else 'def'
        for ln in range(node.lineno, min(node.lineno + 3, len(self.lines) + 1)):
            text = self._line(ln)
            start = node.col_offset if ln == node.lineno else 0
            m = re.compile(r'\b%s\s+(%s)\b' % (kw, re.escape(node.name))).search(text, start)
            if m:
                return ln, m.start(1)
        return node.lineno, node.col_offset

    def _stmt_text(self, s):
        l0 = s.lineno
        l1 = getattr(s, 'end_lineno', None) or l0
        return '\n'.join(self.lines[l0 - 1:l1]), l0

    @staticmethod
    def _off_to_pos(l0, text, off):
        before = text[:off]
        nl = before.count('\n')
        if nl == 0:
            return l0, off
        return l0 + nl, off - before.rfind('\n') - 1

    def _import_positions(self, s):
        text, l0 = self._stmt_text(s)
        m = re.compile(r'\bimport\b').search(text, s.col_offset)
        p = m.end() if m else s.col_offset
        out = []
        for al in s.names:
            if al.name == '*':
                out.append((s.lineno, s.col_offset))
                continue
            parts = al.name.split('.')
            pat = r'(?<![\w.])' + r'\s*\.\s*'.join(re.escape(x) for x in parts) + r'\b'
            m = re.compile(pat).search(text, p)
            if not m:
                out.append((s.lineno, s.col_offset))
                continue
            p = m.end()
            if al.asname:
                m2 = re.compile(r'\bas\s+(%s)\b' % re.escape(al.asname)).search(text, p)
                if m2:
                    out.append(self._off_to_pos(l0, text, m2.start(1)))
                    p = m2.end()
                    continue
            out.append(self._off_to_pos(l0, text, m.start()))
        return out

    def _as_name_pos(self, node, name, line):
        text = self._line(line)
        m = re.compile(r'\bas\s+(%s)\b' % re.escape(name)).search(text)
        if m:
            return line, m.start(1)
        return line, getattr(node, 'col_offset', 0)

    def _bind_params(self, node, scope):
        a = node.args
        pos = list(getattr(a, 'posonlyargs', [])) + list(a.args)
        idx = 0
        for arg in pos:
            scope.add(Binding(arg.arg, arg.lineno, 'param', (node, arg, idx, 'pos'), arg.col_offset, node), node)
            idx += 1
        if a.vararg:
            scope.add(Binding(a.vararg.arg, a.vararg.lineno, 'param', (node, a.vararg, -1, 'var'),
                              a.vararg.col_offset, node), node)
        for arg in a.kwonlyargs:
            scope.add(Binding(arg.arg, arg.lineno, 'param', (node, arg, -1, 'kwonly'), arg.col_offset, node), node)
        if a.kwarg:
            scope.add(Binding(a.kwarg.arg, a.kwarg.lineno, 'param', (node, a.kwarg, -1, 'kw'),
                              a.kwarg.col_offset, node), node)

    def _bind_target(self, t, value, scope, owner, stmt, ann=None, path=()):
        if isinstance(t, ast.Name):
            if path:
                b = Binding(t.id, t.lineno, 'unpack', (value, path), t.col_offset, stmt)
            else:
                b = Binding(t.id, t.lineno, 'assign', (value, ann), t.col_offset, stmt)
            scope.add(b, owner)
        elif isinstance(t, (ast.Tuple, ast.List)):
            if path == () and isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(t.elts) \
                    and not any(isinstance(e, ast.Starred) for e in t.elts + value.elts):
                for i, e in enumerate(t.elts):
                    self._bind_target(e, value.elts[i], scope, owner, stmt)
                return
            star = any(isinstance(e, ast.Starred) for e in t.elts)
            for i, e in enumerate(t.elts):
                if star:
                    self._bind_target(e, None, scope, owner, stmt, None, path + (None,))
                else:
                    self._bind_target(e, value, scope, owner, stmt, None, path + (i,))
        elif isinstance(t, ast.Starred):
            if isinstance(t.value, ast.Name):
                scope.add(Binding(t.value.id, t.value.lineno, 'assign',
                                  (ast.List(elts=[], ctx=ast.Load()), None), t.value.col_offset, stmt), owner)
            else:
                self._bind_target(t.value, None, scope, owner, stmt, None, path + (None,))

    def _walrus(self, node, scope, owner):
        for sub in ast.walk(node):
            if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                scope.add(Binding(sub.target.id, sub.target.lineno, 'assign', (sub.value, None),
                                  sub.target.col_offset, sub), owner)

    def _collect(self, stmts, scope):
        for s in stmts:
            line = getattr(s, 'lineno', 0)
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                for d in s.decorator_list:
                    self._walrus(d, scope, s)
                ln, cl = self.def_name_pos(s)
                kind = 'class' if isinstance(s, ast.ClassDef) else 'def'
                scope.add(Binding(s.name, ln, kind, s, cl, s), s)
                self._build_scope(s, scope, 'class' if kind == 'class' else 'function')
            elif isinstance(s, ast.Import):
                poss = self._import_positions(s)
                for al, (ln, cl) in zip(s.names, poss):
                    if al.asname:
                        scope.add(Binding(al.asname, ln, 'import', al.name, cl, s), s)
                    else:
                        f = al.name.split('.')[0]
                        scope.add(Binding(f, ln, 'import', f, cl, s), s)
            elif isinstance(s, ast.ImportFrom):
                poss = self._import_positions(s)
                for al, (ln, cl) in zip(s.names, poss):
                    if al.name == '*':
                        scope.add(Binding('*', ln, 'star', (s.module, s.level), cl, s), s)
                    else:
                        scope.add(Binding(al.asname or al.name, ln, 'importfrom',
                                          (s.module, al.name, s.level), cl, s), s)
            elif isinstance(s, ast.Assign):
                self._walrus(s.value, scope, s)
                for t in s.targets:
                    self._bind_target(t, s.value, scope, s, s)
            elif isinstance(s, ast.AnnAssign):
                if s.value is not None:
                    self._walrus(s.value, scope, s)
                if isinstance(s.target, ast.Name):
                    self._bind_target(s.target, s.value, scope, s, s, s.annotation)
            elif isinstance(s, (ast.For, ast.AsyncFor)):
                self._walrus(s.iter, scope, s)
                if isinstance(s.target, ast.Name):
                    scope.add(Binding(s.target.id, s.target.lineno, 'for', (s.iter, None),
                                      s.target.col_offset, s), s)
                elif isinstance(s.target, (ast.Tuple, ast.List)):
                    for i, e in enumerate(s.target.elts):
                        if isinstance(e, ast.Name):
                            scope.add(Binding(e.id, e.lineno, 'for', (s.iter, i), e.col_offset, s), s)
                        else:
                            self._bind_stmt_target(e, scope, s)
                else:
                    self._bind_stmt_target(s.target, scope, s)
                self._collect(s.body, scope)
                self._collect(s.orelse, scope)
            elif isinstance(s, (ast.While, ast.If)):
                self._walrus(s.test, scope, s)
                self._collect(s.body, scope)
                self._collect(s.orelse, scope)
            elif isinstance(s, (ast.With, ast.AsyncWith)):
                for item in s.items:
                    self._walrus(item.context_expr, scope, s)
                    v = item.optional_vars
                    if isinstance(v, ast.Name):
                        scope.add(Binding(v.id, v.lineno, 'with', item.context_expr, v.col_offset, s), s)
                    elif v is not None:
                        self._bind_stmt_target(v, scope, s)
                self._collect(s.body, scope)
            elif isinstance(s, ast.Try):
                self._collect(s.body, scope)
                for h in s.handlers:
                    if h.name:
                        ln, cl = self._as_name_pos(h, h.name, h.lineno)
                        scope.add(Binding(h.name, ln, 'except', h.type, cl, h), h)
                    self._collect(h.body, scope)
                self._collect(s.orelse, scope)
                self._collect(s.finalbody, scope)
            elif isinstance(s, (ast.Expr, ast.Return, ast.AugAssign)):
                if getattr(s, 'value', None) is not None:
                    self._walrus(s.value, scope, s)
            else:
                for field in ('body', 'orelse', 'finalbody'):
                    sub = getattr(s, field, None)
                    if isinstance(sub, list) and sub and isinstance(sub[0], ast.stmt):
                        self._collect(sub, scope)
                handlers = getattr(s, 'handlers', None)
                if isinstance(handlers, list):
                    for h in handlers:
                        if getattr(h, 'name', None):
                            scope.add(Binding(h.name, h.lineno, 'stmt', None, h.col_offset, h), h)
                        self._collect(h.body, scope)

    def _bind_stmt_target(self, t, scope, owner):
        if isinstance(t, ast.Name):
            scope.add(Binding(t.id, t.lineno, 'stmt', None, t.col_offset, owner), owner)
        elif isinstance(t, (ast.Tuple, ast.List)):
            for e in t.elts:
                self._bind_stmt_target(e, scope, owner)
        elif isinstance(t, ast.Starred):
            self._bind_stmt_target(t.value, scope, owner)

    # -- cursor scope ----------------------------------------------------
    def _contains(self, node, line, col, indent):
        body = node.body
        if not body:
            return False
        b0 = body[0]
        end = getattr(node, 'end_lineno', None) or node.lineno
        if b0.lineno <= line <= end:
            if line == b0.lineno == node.lineno and col < b0.col_offset:
                return False
            return True
        if node.lineno < line < b0.lineno:
            return indent > node.col_offset
        if line > end:
            for k in range(end, line - 1):
                s = self.lines[k].strip() if k < len(self.lines) else ''
                if s and not s.startswith('#'):
                    return False
            return indent > node.col_offset
        return False

    def scope_at(self, line, col):
        text = self.lines[line - 1] if line - 1 < len(self.lines) else ''
        if text[:col].strip():
            indent = len(_indent_of(text))
        else:
            indent = col
        scope = self.module_scope
        while True:
            nxt = None
            for ch in scope.children:
                if self._contains(ch.node, line, col, indent):
                    nxt = ch
            if nxt is None:
                return scope
            scope = nxt

    # -- flow analysis ---------------------------------------------------
    def flow(self, scope, name, pos):
        key = (id(scope), name, pos)
        if key in self._flow_cache:
            return self._flow_cache[key]
        self._flow_cache[key] = []
        init = []
        if scope.kind == 'function':
            for b in scope.own.get(id(scope.node), ()):
                if b.name == name:
                    init = [(b, ())]
        try:
            st, _ = self._walk(scope.node.body, init, name, pos, scope, _Ctx())
        except _Found as f:
            st = f.state
        except RecursionError:
            st = []
        st = _dedupe_state(st)
        self._flow_cache[key] = st
        return st

    def _apply(self, node, state, name, scope):
        for b in scope.own.get(id(node), ()):
            if b.name == name:
                state = [(b, ())]
            elif b.kind == 'star':
                mod = self.project.resolve_module(b.data[0], b.data[1], self.dir)
                if mod is not None and name in self.project.star_names(mod):
                    state = [(Binding(name, b.line, 'starname', mod, b.col, b.stmt, scope), ())]
        return state

    def _conds(self, test, positive, name):
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            return self._conds(test.operand, not positive, name)
        if isinstance(test, ast.BoolOp):
            if (isinstance(test.op, ast.And) and positive) or (isinstance(test.op, ast.Or) and not positive):
                out = ()
                for v in test.values:
                    out += self._conds(v, positive, name)
                return out
            return ()
        if isinstance(test, ast.Call) and isinstance(test.func, ast.Name) and test.func.id == 'isinstance' \
                and len(test.args) == 2 and isinstance(test.args[0], ast.Name) and test.args[0].id == name:
            return (('isinstance', test.args[1], positive),)
        if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.left, ast.Name) \
                and test.left.id == name and isinstance(test.comparators[0], ast.Constant) \
                and test.comparators[0].value is None:
            op = test.ops[0]
            if isinstance(op, (ast.Is, ast.Eq)):
                return (('none', positive),)
            if isinstance(op, (ast.IsNot, ast.NotEq)):
                return (('none', not positive),)
            return ()
        if isinstance(test, ast.Name) and test.id == name and positive:
            return (('none', False),)
        return ()

    def _narrow(self, state, test, positive, name):
        cs = self._conds(test, positive, name)
        if not cs:
            return state
        return [(b, c + cs) for b, c in state]

    def _merge(self, orig, results):
        live = [r for r, t in results if not t]
        if not live:
            return orig, True
        if len(live) == len(results):
            ob = [id(b) for b, _ in orig]
            if all([id(b) for b, _ in r] == ob for r in live):
                return orig, False
        out = []
        for r in live:
            out.extend(r)
        return _dedupe_state(out), False

    def _walk(self, stmts, state, name, pos, scope, ctx):
        term = False
        for s in stmts:
            if pos is not None:
                if _start(s) > pos:
                    raise _Found(state)
                if pos <= _end(s):
                    self._enter(s, state, name, pos, scope, ctx)
            state, t = self._stmt(s, state, name, scope, ctx)
            if t:
                term = True
                if pos is None:
                    return state, True
        return state, term

    def _enter(self, s, state, name, pos, scope, ctx):
        def blk(block, st):
            if block and _start(block[0]) <= pos <= _end(block[-1]):
                r, _ = self._walk(block, st, name, pos, scope, ctx)
                raise _Found(r)

        if isinstance(s, ast.If):
            st = self._apply(s, state, name, scope)
            blk(s.body, self._narrow(st, s.test, True, name))
            blk(s.orelse, self._narrow(st, s.test, False, name))
            raise _Found(st)
        if isinstance(s, ast.While):
            st = self._apply(s, state, name, scope)
            blk(s.body, self._narrow(st, s.test, True, name))
            blk(s.orelse, self._narrow(st, s.test, False, name))
            raise _Found(st)
        if isinstance(s, (ast.For, ast.AsyncFor)):
            st = self._apply(s, state, name, scope)
            blk(s.body, st)
            body_end, _ = self._walk(s.body, st, name, None, scope, ctx)
            blk(s.orelse, _dedupe_state(state + body_end))
            raise _Found(state)
        if isinstance(s, (ast.With, ast.AsyncWith)):
            st = self._apply(s, state, name, scope)
            blk(s.body, st)
            raise _Found(state)
        if isinstance(s, ast.Try):
            blk(s.body, state)
            body_end, _ = self._walk(s.body, state, name, None, scope, ctx)
            for h in s.handlers:
                blk(h.body, self._apply(h, _dedupe_state(state + body_end), name, scope))
            blk(s.orelse, body_end)
            merged, _ = self._stmt(s, state, name, scope, ctx, skip_final=True)
            blk(s.finalbody, merged)
            raise _Found(state)
        raise _Found(state)

    def _stmt(self, s, state, name, scope, ctx, skip_final=False):
        if isinstance(s, (ast.Return, ast.Raise)):
            return self._apply(s, state, name, scope), True
        if isinstance(s, (ast.Break, ast.Continue)):
            if ctx.loops:
                ctx.loops[-1].append(state)
            return state, True
        if isinstance(s, ast.If):
            st = self._apply(s, state, name, scope)
            r1 = self._walk(s.body, self._narrow(st, s.test, True, name), name, None, scope, ctx)
            st_else = self._narrow(st, s.test, False, name)
            if s.orelse:
                r2 = self._walk(s.orelse, st_else, name, None, scope, ctx)
            else:
                r2 = (st_else, False)
            return self._merge(st, [r1, r2])
        if isinstance(s, (ast.For, ast.AsyncFor, ast.While)):
            st = self._apply(s, state, name, scope)
            if isinstance(s, ast.While):
                bst = self._narrow(st, s.test, True, name)
                est = self._narrow(st, s.test, False, name)
            else:
                bst = st
                est = state
            ctx.loops.append([])
            b, bt = self._walk(s.body, bst, name, None, scope, ctx)
            exits = ctx.loops.pop()
            results = [(est, False)]
            if not bt:
                results.append((b, False))
            for e in exits:
                results.append((e, False))
            after, _ = self._merge(state, results)
            if s.orelse:
                after, t = self._walk(s.orelse, after, name, None, scope, ctx)
                return after, t
            return after, False
        if isinstance(s, (ast.With, ast.AsyncWith)):
            st = self._apply(s, state, name, scope)
            return self._walk(s.body, st, name, None, scope, ctx)
        if isinstance(s, ast.Try):
            b, bt = self._walk(s.body, state, name, None, scope, ctx)
            results = []
            if s.orelse and not bt:
                results.append(self._walk(s.orelse, b, name, None, scope, ctx))
            else:
                results.append((b, bt))
            for h in s.handlers:
                hs = self._apply(h, _dedupe_state(state + b), name, scope)
                results.append(self._walk(h.body, hs, name, None, scope, ctx))
            merged, term = self._merge(state, results)
            if s.finalbody and not skip_final:
                merged, t2 = self._walk(s.finalbody, merged, name, None, scope, ctx)
                term = term or t2
            return merged, term
        return self._apply(s, state, name, scope), False

    # -- lookups -----------------------------------------------------------
    def lookup_defs(self, name, scope, pos):
        """Return list of (binding, constraints) or None for builtins/unknown."""
        s = scope
        first_scope = True
        while s is not None:
            if s.kind == 'class' and not first_scope:
                s = s.parent
                continue
            st = self.flow(s, name, pos if first_scope else None)
            if st:
                return st
            first_scope = False
            s = s.parent
        return None

    def lookup(self, name, scope, pos, depth=0, env=None):
        if depth > MAXD:
            return []
        st = self.lookup_defs(name, scope, pos)
        if st is None:
            if hasattr(builtins, name):
                return [classify(getattr(builtins, name))]
            nv = ns_lookup(name)
            return [nv] if nv is not None else []
        out = []
        for b, cons in st:
            an = b.scope.analysis if b.scope is not None else self
            vals = an.binding_value(b, depth + 1, env)
            if cons:
                vals = an._apply_constraints(vals, cons, b.scope, depth + 1, env)
            out.extend(vals)
        return dedupe(out)

    def _class_list(self, node, scope, depth, env):
        elts = node.elts if isinstance(node, ast.Tuple) else [node]
        out = []
        for e in elts:
            for v in self.infer(e, scope, _start(e), depth + 1, env):
                if isinstance(v, (ClassVal, BClass)):
                    out.append(v)
        return out

    def _isinst(self, v, C):
        if isinstance(C, ClassVal):
            if isinstance(v, InstanceVal):
                return any(c.node is C.node for c in v.cls.analysis.class_mro(v.cls))
            return False
        if isinstance(C, BClass):
            if isinstance(v, BInst):
                try:
                    return issubclass(v.t, C.t)
                except TypeError:
                    return False
            if isinstance(v, InstanceVal):
                return C.t is object
        return False

    def _apply_constraints(self, vals, cons, scope, depth, env):
        for c in cons:
            if c[0] == 'none':
                if c[1]:
                    vals = [none_val()]
                else:
                    vals = [v for v in vals if not (isinstance(v, BInst) and v.t is NONE_T)]
            elif c[0] == 'isinstance':
                classes = self._class_list(c[1], scope, depth, env)
                if not classes:
                    continue
                if c[2]:
                    out = []
                    for C in classes:
                        m = [v for v in vals if self._isinst(v, C)]
                        out.extend(m if m else [instance_of(C)])
                    vals = dedupe(out)
                else:
                    vals = [v for v in vals if not any(self._isinst(v, C) for C in classes)]
        return vals

    # -- binding values ----------------------------------------------------
    def binding_value(self, b, depth=0, env=None):
        if depth > MAXD:
            return []
        k = b.kind
        scope = b.scope
        stmt = b.stmt
        pos = _start(stmt) if stmt is not None and hasattr(stmt, 'lineno') else (b.line, b.col)
        try:
            if k == 'def':
                return [FuncVal(b.data, self)]
            if k == 'class':
                return [ClassVal(b.data, self)]
            if k == 'import':
                m = self.project.resolve_module(b.data, 0, self.dir)
                return [m] if m is not None else []
            if k in ('importfrom', 'starname'):
                if k == 'importfrom':
                    modname, attr, level = b.data
                    mod = self.project.resolve_module(modname, level, self.dir)
                    if mod is None:
                        return []
                else:
                    mod, attr = b.data, b.name
                stack = self.project.import_stack
                stack.append((os.path.abspath(self.path) if self.path else None, b.line))
                try:
                    return self.project.get_attr(mod, attr, depth + 1)
                finally:
                    stack.pop()
            if k in ('assign', 'selfattr'):
                value, ann = b.data[0], b.data[1]
                if k == 'selfattr':
                    env = b.data[2]
                if ann is not None:
                    v = self.annotation_values(ann, scope, pos, depth + 1)
                    if v:
                        return v
                if value is not None:
                    return self.infer(value, scope, pos, depth + 1, env)
                return []
            if k == 'unpack':
                value, path = b.data
                if value is None or None in path:
                    return []
                items = self.sequence_items(value, scope, pos, depth + 1, env)
                for i in path:
                    if items is None or i >= len(items):
                        return []
                    e, an_, sc_, ps_, env_ = items[i]
                    if i == path[-1] and len(path) == 1:
                        return an_.infer(e, sc_, ps_, depth + 1, env_)
                    items = an_.sequence_items(e, sc_, ps_, depth + 1, env_)
                return []
            if k == 'param':
                return self._param_value(b, depth + 1, env)
            if k == 'for':
                it, idx = b.data
                vals = self.iter_elements(it, scope, pos, depth + 1, env, idx)
                return vals
            if k == 'with':
                out = []
                for v in self.infer(b.data, scope, pos, depth + 1, env):
                    if isinstance(v, InstanceVal):
                        ent = [f for f in self.project.get_attr(v, '__enter__', depth + 1) if isinstance(f, FuncVal)]
                        if ent:
                            for f in ent:
                                out.extend(self.call_result(f, None, scope, pos, depth + 1, env))
                            continue
                    out.append(v)
                return dedupe(out)
            if k == 'except':
                if b.data is None:
                    return []
                return dedupe([instance_of(c) for c in self._class_list(b.data, scope, depth + 1, env)])
        except RecursionError:
            return []
        return []

    def sequence_items(self, e, scope, pos, depth, env):
        """Return list of (expr, analysis, scope, pos, env) for a literal sequence, or None."""
        if depth > MAXD:
            return None
        if isinstance(e, (ast.Tuple, ast.List)):
            if any(isinstance(x, ast.Starred) for x in e.elts):
                return None
            return [(x, self, scope, pos, env) for x in e.elts]
        if isinstance(e, ast.Name):
            st = self.lookup_defs(e.id, scope, pos)
            if st and len(st) == 1:
                b = st[0][0]
                if b.kind == 'assign' and b.data[0] is not None and b.data[1] is None:
                    an = b.scope.analysis
                    return an.sequence_items(b.data[0], b.scope, _start(b.stmt), depth + 1, env)
            return None
        if isinstance(e, ast.Call):
            fs = self.infer(e.func, scope, pos, depth + 1, env)
            if len(fs) == 1 and isinstance(fs[0], FuncVal):
                f = fs[0]
                node = f.node
                rets = [r for r in _walk_no_nested(node) if isinstance(r, ast.Return) and r.value is not None]
                if len(rets) == 1:
                    newenv = self.bind_args(node, e, scope, pos, depth + 1, env, f.bound)
                    fscope = f.analysis.scopes.get(node)
                    return f.analysis.sequence_items(rets[0].value, fscope, _start(rets[0]), depth + 1, newenv)
        return None

    def iter_elements(self, it, scope, pos, depth, env, idx=None):
        items = None
        if isinstance(it, (ast.List, ast.Tuple, ast.Set)):
            items = [(x, self, scope, pos, env) for x in it.elts if not isinstance(x, ast.Starred)]
        elif isinstance(it, ast.Name):
            st = self.lookup_defs(it.id, scope, pos)
            if st and len(st) == 1 and st[0][0].kind == 'assign' and st[0][0].data[0] is not None \
                    and isinstance(st[0][0].data[0], (ast.List, ast.Tuple, ast.Set)):
                b = st[0][0]
                items = [(x, b.scope.analysis, b.scope, _start(b.stmt), env) for x in b.data[0].elts
                         if not isinstance(x, ast.Starred)]
        if items is not None:
            out = []
            for e, an, sc, ps, ev in items:
                if idx is None:
                    out.extend(an.infer(e, sc, ps, depth + 1, ev))
                else:
                    sub = an.sequence_items(e, sc, ps, depth + 1, ev)
                    if sub and idx < len(sub):
                        x = sub[idx]
                        out.extend(x[1].infer(x[0], x[2], x[3], depth + 1, x[4]))
            return dedupe(out)
        if idx is not None:
            if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == 'enumerate' \
                    and it.args:
                if idx == 0:
                    return [BInst(int)]
                return self.iter_elements(it.args[0], scope, pos, depth + 1, env)
            return []
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == 'range':
            return [BInst(int)]
        out = []
        for v in self.infer(it, scope, pos, depth + 1, env):
            if isinstance(v, BInst) and v.t in (str,):
                out.append(BInst(str))
            elif isinstance(v, BInst) and v.t in (bytes, bytearray):
                out.append(BInst(int))
        return out

    def annotation_values(self, ann, scope, pos, depth):
        if depth > MAXD or ann is None:
            return []
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value.strip(), mode='eval').body
            except SyntaxError:
                return []
        if isinstance(ann, ast.Constant) and ann.value is None:
            return [none_val()]
        if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
            return dedupe(self.annotation_values(ann.left, scope, pos, depth + 1) +
                          self.annotation_values(ann.right, scope, pos, depth + 1))
        if isinstance(ann, ast.Subscript):
            base = ann.value
            bname = base.id if isinstance(base, ast.Name) else getattr(base, 'attr', None)
            sl = ann.slice
            if isinstance(sl, ast.Index):  # pragma: no cover (py<3.9)
                sl = sl.value
            elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
            if bname == 'Optional':
                return dedupe(self.annotation_values(sl, scope, pos, depth + 1) + [none_val()])
            if bname == 'Union':
                out = []
                for x in elts:
                    out.extend(self.annotation_values(x, scope, pos, depth + 1))
                return dedupe(out)
            if bname in ('ClassVar', 'Final', 'Annotated'):
                return self.annotation_values(elts[0], scope, pos, depth + 1)
            mapping = {'List': list, 'Dict': dict, 'Set': set, 'FrozenSet': frozenset, 'Tuple': tuple,
                       'Sequence': list, 'MutableSequence': list, 'Iterable': list, 'Mapping': dict,
                       'MutableMapping': dict, 'DefaultDict': dict, 'Deque': list}
            if bname in mapping:
                return [BInst(mapping[bname])]
            if bname in ('Type', 'type'):
                return [v for v in self.infer(elts[0], scope, pos, depth + 1) if isinstance(v, (ClassVal, BClass))]
            ann = base
        out = []
        for v in self.infer(ann, scope, pos, depth + 1):
            i = instance_of(v)
            if i is not None:
                out.append(i)
        return dedupe(out)

    def _param_value(self, b, depth, env):
        func, arg, idx, kind = b.data
        scope = b.scope
        key = (id(func), arg.arg)
        if kind == 'var':
            return [BInst(tuple)]
        if kind == 'kw':
            return [BInst(dict)]
        decos = _deco_names(func)
        is_method = idx == 0 and scope.parent is not None and scope.parent.kind == 'class' \
            and 'staticmethod' not in decos
        if is_method:
            if env and key in env:
                return env[key]
            cls = ClassVal(scope.parent.node, self)
            if 'classmethod' in decos:
                return [cls]
            return [InstanceVal(cls)]
        defpos = (func.lineno, func.col_offset)
        if self.project is not None:
            stub, snode = self.project.stub_func(self, func)
            if snode is not None:
                sa = snode.args
                for sarg in list(getattr(sa, 'posonlyargs', [])) + list(sa.args) + list(sa.kwonlyargs):
                    if sarg.arg == arg.arg and sarg.annotation is not None:
                        ss = stub.scopes.get(snode)
                        v = stub.annotation_values(sarg.annotation, ss.parent if ss else stub.module_scope,
                                                   (snode.lineno, snode.col_offset), depth)
                        if v:
                            return v
        if arg.annotation is not None:
            v = self.annotation_values(arg.annotation, scope.parent, defpos, depth)
            if v:
                return v
        if env and key in env:
            return env[key]
        dyn = []
        if env is None and arg.annotation is None:
            dyn = self._callsite_values(func, arg, scope, depth)
        a = func.args
        pos = list(getattr(a, 'posonlyargs', [])) + list(a.args)
        d = None
        if arg in pos:
            i = pos.index(arg)
            off = len(pos) - len(a.defaults)
            if i >= off:
                d = a.defaults[i - off]
        elif arg in a.kwonlyargs:
            d = a.kw_defaults[a.kwonlyargs.index(arg)]
        if d is not None and not (isinstance(d, ast.Constant) and d.value is None):
            return dedupe(self.infer(d, scope.parent, defpos, depth) + dyn)
        return dyn

    def _call_sites(self):
        cs = self.__dict__.get('_call_site_cache')
        if cs is not None:
            return cs
        cs = []
        for node, scope in list(self.scopes.items()):
            body = getattr(node, 'body', None)
            if not isinstance(body, list):
                continue
            for sub in _walk_no_nested(node):
                if isinstance(sub, ast.Call):
                    cs.append((sub, scope))
        self._call_site_cache = cs
        return cs

    def _callsite_values(self, func, arg, scope, depth):
        """Dynamic parameter inference: look at call sites in this file."""
        p = self.project
        if p is None or depth > MAXD - 10 or not setting('dynamic_params'):
            return []
        active =p.__dict__.setdefault('_dyn_active', set())
        key = (id(func), arg.arg)
        if key in active or len(active) > 6:
            return []
        names = {func.name}
        is_init = func.name == '__init__' and scope.parent is not None and scope.parent.kind == 'class'
        if is_init:
            names.add(scope.parent.node.name)
        active.add(key)
        out = []
        try:
            for call, cscope in self._call_sites():
                f = call.func
                nm = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else None)
                if nm not in names:
                    continue
                cpos = _start(call)
                for fv in self.infer(f, cscope, cpos, depth + 1):
                    bound = None
                    if isinstance(fv, FuncVal) and fv.node is func:
                        bound = fv.bound
                    elif is_init and isinstance(fv, ClassVal):
                        inits = [x for x in p.get_attr(fv, '__init__', depth + 1) if isinstance(x, FuncVal)]
                        if not inits or inits[0].node is not func:
                            continue
                        bound = InstanceVal(fv)
                    else:
                        continue
                    newenv = self.bind_args(func, call, cscope, cpos, depth + 1, None, bound)
                    out.extend(newenv.get(key, []))
        except RecursionError:
            pass
        finally:
            active.discard(key)
        return dedupe(out)

    # -- expression inference ----------------------------------------------
    def infer(self, e, scope, pos, depth=0, env=None):
        if depth > MAXD or e is None:
            return []
        if isinstance(pos, int):
            pos = (pos, INF)
        p = self.project
        p.steps += 1
        if p.steps > 400000:
            return []
        try:
            return self._infer(e, scope, pos, depth, env)
        except RecursionError:
            return []

    def _infer(self, e, scope, pos, depth, env):
        if isinstance(e, ast.Constant):
            if e.value is Ellipsis:
                return [BInst(type(Ellipsis))]
            return [BInst(type(e.value))]
        if isinstance(e, ast.JoinedStr):
            return [BInst(str)]
        if isinstance(e, (ast.List, ast.ListComp)):
            return [BInst(list)]
        if isinstance(e, (ast.Dict, ast.DictComp)):
            return [BInst(dict)]
        if isinstance(e, (ast.Set, ast.SetComp)):
            return [BInst(set)]
        if isinstance(e, ast.Tuple):
            return [BInst(tuple)]
        if isinstance(e, ast.GeneratorExp):
            return [BInst(types.GeneratorType)]
        if isinstance(e, ast.Lambda):
            return [BFunc(lambda: None)]
        if isinstance(e, ast.Compare):
            return [BInst(bool)]
        if isinstance(e, ast.Name):
            return self.lookup(e.id, scope, pos, depth + 1, env)
        if isinstance(e, (ast.NamedExpr, ast.Await)):
            return self.infer(e.value, scope, pos, depth + 1, env)
        if isinstance(e, ast.Attribute):
            out = []
            for base in self.infer(e.value, scope, pos, depth + 1, env):
                out.extend(self.project.get_attr(base, e.attr, depth + 1))
            return dedupe(out)
        if isinstance(e, ast.Call):
            out = []
            for f in self.infer(e.func, scope, pos, depth + 1, env):
                out.extend(self.call_result(f, e, scope, pos, depth + 1, env))
            return dedupe(out)
        if isinstance(e, ast.UnaryOp):
            if isinstance(e.op, ast.Not):
                return [BInst(bool)]
            return self.infer(e.operand, scope, pos, depth + 1, env)
        if isinstance(e, ast.BinOp):
            out = []
            ls = self.infer(e.left, scope, pos, depth + 1, env)
            rs = self.infer(e.right, scope, pos, depth + 1, env)
            for l in ls:
                for r in rs:
                    v = self._binop(e.op, l, r, depth)
                    out.extend(v)
            return dedupe(out)
        if isinstance(e, ast.IfExp):
            return dedupe(self.infer(e.body, scope, pos, depth + 1, env) +
                          self.infer(e.orelse, scope, pos, depth + 1, env))
        if isinstance(e, ast.BoolOp):
            out = []
            for v in e.values:
                out.extend(self.infer(v, scope, pos, depth + 1, env))
            return dedupe(out)
        if isinstance(e, ast.Subscript):
            return self._subscript(e, scope, pos, depth, env)
        return []

    def _binop(self, op, l, r, depth):
        if isinstance(l, BInst) and isinstance(r, BInst):
            if l.t is r.t and l.t in (int, float, complex, str, bytes, list, tuple, set):
                if l.t is int and isinstance(op, ast.Div):
                    return [BInst(float)]
                return [l]
            nums = (bool, int, float, complex)
            if l.t in nums and r.t in nums:
                order = {bool: 0, int: 1, float: 2, complex: 3}
                t = l.t if order[l.t] >= order[r.t] else r.t
                if t is bool:
                    t = int
                if t is int and isinstance(op, ast.Div):
                    t = float
                return [BInst(t)]
            if l.t in (str, bytes) and isinstance(op, ast.Mod):
                return [l]
            if l.t in (str, list, tuple, bytes) and r.t in (int, bool) and isinstance(op, ast.Mult):
                return [l]
            return []
        if isinstance(l, InstanceVal):
            names = {ast.Add: '__add__', ast.Sub: '__sub__', ast.Mult: '__mul__', ast.Div: '__truediv__',
                     ast.FloorDiv: '__floordiv__', ast.Mod: '__mod__', ast.MatMult: '__matmul__'}
            mname = names.get(type(op))
            if mname:
                out = []
                for f in self.project.get_attr(l, mname, depth + 1):
                    if isinstance(f, FuncVal):
                        out.extend(self.call_result(f, None, None, None, depth + 1, None))
                return out
        return []

    def _subscript(self, e, scope, pos, depth, env):
        sl = e.slice
        if isinstance(sl, ast.Index):  # pragma: no cover
            sl = sl.value
        if not isinstance(sl, ast.Slice):
            items = self.sequence_items(e.value, scope, pos, depth + 1, env)
            if items is not None:
                if isinstance(sl, ast.Constant) and isinstance(sl.value, int):
                    try:
                        x = items[sl.value]
                    except IndexError:
                        return []
                    return x[1].infer(x[0], x[2], x[3], depth + 1, x[4])
                out = []
                for x in items:
                    out.extend(x[1].infer(x[0], x[2], x[3], depth + 1, x[4]))
                return dedupe(out)
        out = []
        for base in self.infer(e.value, scope, pos, depth + 1, env):
            if isinstance(base, BInst) and base.t in (str, bytes, bytearray, list, tuple) and \
                    isinstance(sl, ast.Slice):
                out.append(base)
            elif isinstance(base, BInst) and base.t in (str, bytes) and not isinstance(sl, ast.Slice):
                out.append(BInst(str) if base.t is str else BInst(int))
            elif isinstance(base, InstanceVal):
                for f in self.project.get_attr(base, '__getitem__', depth + 1):
                    if isinstance(f, FuncVal):
                        out.extend(self.call_result(f, None, None, None, depth + 1, None))
        return dedupe(out)

    # -- calls ---------------------------------------------------------------
    def bind_args(self, node, call, scope, pos, depth, env, bound):
        a = node.args
        params = list(getattr(a, 'posonlyargs', [])) + list(a.args)
        allp = params + list(a.kwonlyargs)
        newenv = {}
        decos = _deco_names(node)
        if bound is not None and 'staticmethod' not in decos and params:
            newenv[(id(node), params[0].arg)] = [bound]
            params = params[1:]
        if call is None:
            return newenv
        i = 0
        for argnode in call.args:
            if isinstance(argnode, ast.Starred):
                break
            if i < len(params):
                v = self.infer(argnode, scope, pos, depth + 1, env)
                if v:
                    newenv[(id(node), params[i].arg)] = v
            i += 1
        for kw in call.keywords:
            if kw.arg is None:
                continue
            for p_ in allp:
                if p_.arg == kw.arg:
                    v = self.infer(kw.value, scope, pos, depth + 1, env)
                    if v:
                        newenv[(id(node), kw.arg)] = v
        return newenv

    def call_result(self, f, call, scope, pos, depth, env):
        if f is None or depth > MAXD:
            return []
        if isinstance(f, ClassVal):
            inst = InstanceVal(f)
            inits = [x for x in self.project.get_attr(ClassVal(f.node, f.analysis), '__init__', depth + 1)
                     if isinstance(x, FuncVal)]
            if inits and call is not None:
                try:
                    inst.env = self.bind_args(inits[0].node, call, scope, pos, depth + 1, env, inst)
                except RecursionError:
                    inst.env = None
            return [inst]
        if isinstance(f, BClass):
            if f.t is type:
                if call is not None and len(call.args) == 1:
                    out = []
                    for v in self.infer(call.args[0], scope, pos, depth + 1, env):
                        if isinstance(v, InstanceVal):
                            out.append(v.cls)
                        elif isinstance(v, BInst):
                            out.append(BClass(v.t))
                    return dedupe(out)
                return []
            if f.t is super:
                return []
            return [BInst(f.t)]
        if isinstance(f, FuncVal):
            node = f.node
            an = f.analysis
            fscope = an.scopes.get(node)
            if fscope is None:
                return []
            active = self.project.active
            k = id(node)
            if active.get(k, 0) >= 2:
                return []
            try:
                newenv = self.bind_args(node, call, scope, pos, depth + 1, env, f.bound)
            except RecursionError:
                newenv = {}
            active[k] = active.get(k, 0) + 1
            try:
                return an.return_values(node, fscope, depth + 1, newenv)
            finally:
                active[k] -= 1
        if isinstance(f, BFunc):
            return _builtin_call(f.obj)
        if isinstance(f, InstanceVal):
            out = []
            for m in self.project.get_attr(f, '__call__', depth + 1):
                if isinstance(m, FuncVal):
                    out.extend(self.call_result(m, call, scope, pos, depth + 1, env))
            return out
        return []

    def return_values(self, node, fscope, depth, env):
        if self.project is not None:
            stub, snode = self.project.stub_func(self, node)
            if snode is not None and snode.returns is not None:
                ss = stub.scopes.get(snode)
                v = stub.annotation_values(snode.returns, ss.parent if ss else stub.module_scope,
                                           (snode.lineno, snode.col_offset), depth)
                if v:
                    return v
        if node.returns is not None:
            v = self.annotation_values(node.returns, fscope.parent, (node.lineno, node.col_offset), depth)
            if v:
                return v
        subs = list(_walk_no_nested(node))
        if any(isinstance(s, (ast.Yield, ast.YieldFrom)) for s in subs):
            return [BInst(types.GeneratorType)]
        out = []
        has_return = False
        for sub in subs:
            if isinstance(sub, ast.Return):
                has_return = True
                if sub.value is None:
                    out.append(none_val())
                else:
                    out.extend(self.infer(sub.value, fscope, _start(sub), depth + 1, env))
        if not has_return:
            return [none_val()]
        return dedupe(out)

    # -- class members ---------------------------------------------------
    def class_mro(self, cls, seen=None):
        """Return list of ClassVal (user classes) in MRO-ish order."""
        if seen is None:
            seen = set()
        if id(cls.node) in seen:
            return []
        seen.add(id(cls.node))
        out = [cls]
        an = cls.analysis
        scope = an.scopes.get(cls.node)
        parent = scope.parent if scope else an.module_scope
        for base in cls.node.bases:
            try:
                bvs = an.infer(base, parent, _start(cls.node), 1)
            except RecursionError:
                bvs = []
            for bv in bvs:
                if isinstance(bv, ClassVal):
                    for c in bv.analysis.class_mro(bv, seen):
                        out.append(c)
        return out

    def self_attrs(self, cls_node):
        key = id(cls_node)
        if key in self._selfattr_cache:
            return self._selfattr_cache[key]
        out = []
        self._selfattr_cache[key] = out
        scope = self.scopes.get(cls_node)
        if scope is None:
            return out
        for b in scope.bindings:
            if b.kind != 'def':
                continue
            fn = b.data
            decos = _deco_names(fn)
            if 'staticmethod' in decos or 'classmethod' in decos:
                continue
            params = list(getattr(fn.args, 'posonlyargs', [])) + list(fn.args.args)
            if not params:
                continue
            selfname = params[0].arg
            fscope = self.scopes.get(fn)
            if fscope is None:
                continue
            for sub in _walk_no_nested(fn):
                pairs = []
                ann = None
                if isinstance(sub, ast.Assign):
                    for t in sub.targets:
                        if isinstance(t, (ast.Tuple, ast.List)):
                            vals = sub.value.elts if isinstance(sub.value, (ast.Tuple, ast.List)) and \
                                len(sub.value.elts) == len(t.elts) else [None] * len(t.elts)
                            pairs.extend(zip(t.elts, vals))
                        else:
                            pairs.append((t, sub.value))
                elif isinstance(sub, ast.AnnAssign):
                    pairs.append((sub.target, sub.value))
                    ann = sub.annotation
                for t, v in pairs:
                    if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == selfname:
                        line = getattr(t, 'end_lineno', None) or t.lineno
                        col = (t.end_col_offset - len(t.attr)) if t.end_col_offset is not None else t.col_offset
                        out.append(Binding(t.attr, line, 'selfattr', (v, ann, None, fn, selfname), col, sub, fscope))
        return out

    def is_dataclass(self, cls_node):
        scope = self.scopes.get(cls_node)
        parent = scope.parent if scope is not None else self.module_scope
        for d in cls_node.decorator_list:
            target = d.func if isinstance(d, ast.Call) else d
            try:
                vals = self.infer(target, parent, _start(cls_node), 1)
            except RecursionError:
                vals = []
            for v in vals:
                if isinstance(v, BFunc) and getattr(v.obj, '__name__', '') == 'dataclass' and \
                        getattr(v.obj, '__module__', '') == 'dataclasses':
                    return True
            if not vals:
                nm = target.id if isinstance(target, ast.Name) else getattr(target, 'attr', '')
                if nm == 'dataclass':
                    return True
        return False


def _walk_no_nested(node):
    stack = list(node.body)
    while stack:
        n = stack.pop(0)
        yield n
        for child in ast.iter_child_nodes(n):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            stack.append(child)


_BUILTIN_RET = {
    'len': int, 'repr': str, 'ascii': str, 'format': str, 'chr': str, 'ord': int, 'hash': int,
    'id': int, 'input': str, 'isinstance': bool, 'issubclass': bool, 'hasattr': bool,
    'callable': bool, 'sorted': list, 'bin': str, 'hex': str, 'oct': str, 'divmod': tuple,
    'print': NONE_T, 'setattr': NONE_T, 'delattr': NONE_T, 'any': bool, 'all': bool, 'dir': list,
    'vars': dict, 'globals': dict, 'locals': dict,
}

_STR_RET = {
    'join': str, 'replace': str, 'format': str, 'center': str, 'ljust': str, 'rjust': str,
    'zfill': str, 'removeprefix': str, 'removesuffix': str, 'translate': str, 'expandtabs': str,
    'count': int, 'find': int, 'rfind': int, 'index': int, 'rindex': int, 'startswith': bool,
    'endswith': bool, 'partition': tuple, 'rpartition': tuple, 'format_map': str,
}


def _builtin_call(obj):
    name = getattr(obj, '__name__', None)
    selfobj = getattr(obj, '__self__', None)
    if name and getattr(builtins, name, None) is obj:
        if name == 'open':
            import io
            return [BInst(io.TextIOWrapper)]
        t = _BUILTIN_RET.get(name)
        return [BInst(t)] if t is not None else []
    if type(selfobj) in (str, bytes, int, float) and selfobj in ('', b'', 0, 0.0):
        try:
            r = obj()
            return [BInst(type(r))]
        except Exception:
            t = _STR_RET.get(name)
            if t is not None:
                if t is str and type(selfobj) is bytes:
                    t = bytes
                return [BInst(t)]
    return []



# ---------------------------------------------------------------------------
# Module discovery helpers
# ---------------------------------------------------------------------------

_STDLIB_DIR = os.path.dirname(os.path.abspath(os.__file__))
_STDLIB_CACHE = {}


def stdlib_module_names():
    if 'names' in _STDLIB_CACHE:
        return _STDLIB_CACHE['names']
    names = getattr(sys, 'stdlib_module_names', None)
    if names is not None:
        names = set(names)
    else:
        names = set(sys.builtin_module_names)
        dirs = [_STDLIB_DIR, os.path.join(_STDLIB_DIR, 'lib-dynload')]
        for d in dirs:
            try:
                entries = os.listdir(d)
            except OSError:
                continue
            for e in entries:
                full = os.path.join(d, e)
                if e in ('site-packages', 'dist-packages'):
                    continue
                if os.path.isdir(full):
                    if e.isidentifier() and os.path.isfile(os.path.join(full, '__init__.py')):
                        names.add(e)
                    continue
                m = re.match(r'^([A-Za-z_]\w*)(\.py|\.[\w-]*\.so|\.so|\.pyd)$', e)
                if m:
                    names.add(m.group(1))
        names.discard('__main__')
        names.discard('this')
        names.discard('antigravity')
    names.discard('sith')
    _STDLIB_CACHE['names'] = names
    return names


def is_stdlib_module(top):
    return top in stdlib_module_names()


def local_module_names(d):
    out = set()
    if not d:
        return out
    try:
        entries = os.listdir(d)
    except OSError:
        return out
    for e in entries:
        full = os.path.join(d, e)
        if e.endswith('.py') and os.path.isfile(full):
            n = e[:-3]
            if n.isidentifier() and n != '__init__':
                out.add(n)
        elif os.path.isdir(full) and e.isidentifier() and not e.startswith('.') and e != '__pycache__':
            if os.path.isfile(os.path.join(full, '__init__.py')) or _has_py(full):
                out.add(e)
    return out


def _has_py(d, depth=0):
    """True if a (namespace) package directory contains python sources."""
    if depth > 3:
        return False
    try:
        entries = os.listdir(d)
    except OSError:
        return False
    for e in entries:
        full = os.path.join(d, e)
        if e.endswith('.py') and os.path.isfile(full):
            return True
    for e in entries:
        full = os.path.join(d, e)
        if os.path.isdir(full) and e.isidentifier() and _has_py(full, depth + 1):
            return True
    return False


# ---------------------------------------------------------------------------
# Project: module resolution and attribute access
# ---------------------------------------------------------------------------

class Project(object):
    def __init__(self, root=None):
        self.analyses = {}
        self.real_cache = {}
        self.root = root
        self.active = {}
        self.steps = 0
        self.import_stack = []

    def analysis_for(self, path):
        path = os.path.abspath(path)
        if path in self.analyses:
            return self.analyses[path]
        self.analyses[path] = None  # guard against cycles
        try:
            with open(path, 'rb') as fh:
                text = fh.read().decode('utf-8', 'replace')
            if text.startswith('\ufeff'):
                text = text[1:]
            text = text.replace('\r\n', '\n')
            an = Analysis(path, text, None, self)
        except Exception:
            an = None
        self.analyses[path] = an
        return an

    def _local_module(self, name, base_dir):
        parts = name.split('.') if name else []
        d = base_dir
        mod = None
        for i, p in enumerate(parts):
            pkg = os.path.join(d, p)
            init = os.path.join(pkg, '__init__.py')
            f = os.path.join(d, p + '.py')
            if os.path.isfile(init):
                an = self.analysis_for(init)
                mod = ModuleVal('.'.join(parts[:i + 1]), analysis=an, path=pkg)
                d = pkg
            elif os.path.isfile(f):
                an = self.analysis_for(f)
                mod = ModuleVal('.'.join(parts[:i + 1]), analysis=an)
                if i != len(parts) - 1:
                    return None
            elif os.path.isfile(os.path.join(pkg, '__init__.pyi')):
                an = self.analysis_for(os.path.join(pkg, '__init__.pyi'))
                mod = ModuleVal('.'.join(parts[:i + 1]), analysis=an, path=pkg)
                d = pkg
            elif os.path.isfile(f + 'i'):
                an = self.analysis_for(f + 'i')
                mod = ModuleVal('.'.join(parts[:i + 1]), analysis=an)
                if i != len(parts) - 1:
                    return None
            elif os.path.isdir(pkg) and p.isidentifier():
                # namespace package
                mod = ModuleVal('.'.join(parts[:i + 1]), path=pkg)
                d = pkg
            else:
                return None
        return mod

    # -- stubs -------------------------------------------------------------
    def stub_for(self, an):
        """Return the stub Analysis (.pyi) for a runtime analysis, or None."""
        if an is None or not an.path or an.path.endswith('.pyi'):
            return None
        path = os.path.abspath(an.path)
        cache = self.__dict__.setdefault('_stub_cache', {})
        if path in cache:
            return cache[path]
        cache[path] = None
        cands = []
        if path.endswith('.py'):
            cands.append(path + 'i')
        if self.root:
            root = os.path.abspath(self.root)
            rel = os.path.relpath(path, root)
            if not rel.startswith('..') and rel.endswith('.py'):
                parts = rel[:-3].split(os.sep)
                if parts and parts[-1] == '__init__':
                    parts = parts[:-1]
                if parts:
                    base = os.path.join(root, 'stubs', *parts)
                    cands.append(base + '.pyi')
                    cands.append(os.path.join(base, '__init__.pyi'))
        res = None
        for c in cands:
            if os.path.isfile(c):
                res = self.analysis_for(c)
                if res is not None:
                    break
        cache[path] = res
        return res

    def _stub_dir_module(self, name):
        if not self.root or not name:
            return None
        base = os.path.join(os.path.abspath(self.root), 'stubs')
        if not os.path.isdir(base):
            return None
        parts = name.split('.')
        d = base
        mod = None
        for i, p in enumerate(parts):
            pkg = os.path.join(d, p)
            init = os.path.join(pkg, '__init__.pyi')
            f = os.path.join(d, p + '.pyi')
            if os.path.isfile(init):
                mod = ModuleVal('.'.join(parts[:i + 1]), analysis=self.analysis_for(init), path=pkg)
                d = pkg
            elif os.path.isfile(f):
                mod = ModuleVal('.'.join(parts[:i + 1]), analysis=self.analysis_for(f))
                if i != len(parts) - 1:
                    return None
            else:
                return None
        return mod

    def stub_nodes(self, an, node):
        """Stub counterparts (def/class nodes) of a def/class node of a runtime analysis."""
        stub = self.stub_for(an)
        if stub is None or an is None:
            return None, []
        s = an.scopes.get(node)
        if s is None:
            return None, []
        chain = [node.name]
        p = s.parent
        while p is not None and p.kind != 'module':
            if p.kind != 'class':
                return None, []
            chain.append(p.node.name)
            p = p.parent
        chain.reverse()
        sc = stub.module_scope
        for i, nm in enumerate(chain):
            cands = [b for b in sc.bindings if b.name == nm and b.kind in ('def', 'class')]
            if not cands:
                return None, []
            if i == len(chain) - 1:
                want = 'class' if isinstance(node, ast.ClassDef) else 'def'
                return stub, [b.data for b in cands if b.kind == want]
            cls = [b for b in cands if b.kind == 'class']
            if not cls:
                return None, []
            sc = stub.scopes.get(cls[-1].data)
            if sc is None:
                return None, []
        return None, []

    def stub_func(self, an, node):
        """Single stub FunctionDef best matching node (non-overload preferred)."""
        stub, nodes = self.stub_nodes(an, node)
        if not nodes:
            return None, None
        plain = [n for n in nodes if 'overload' not in _deco_names(n)]
        return stub, (plain[-1] if plain else nodes[-1])

    def stub_class_bindings(self, cls, name):
        stub, nodes = self.stub_nodes(cls.analysis, cls.node)
        if not nodes:
            return []
        sc = stub.scopes.get(nodes[-1])
        if sc is None:
            return []
        return [b for b in sc.bindings if b.name == name]

    def stub_class_names(self, cls):
        stub, nodes = self.stub_nodes(cls.analysis, cls.node)
        if not nodes:
            return []
        sc = stub.scopes.get(nodes[-1])
        return [b.name for b in sc.bindings] if sc is not None else []

    def _real_module(self, name):
        if name in self.real_cache:
            return self.real_cache[name]
        mod = None
        if is_stdlib_module(name.split('.')[0]):
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    obj = importlib.import_module(name)
                mod = ModuleVal(name, obj=obj)
            except BaseException:
                mod = None
        self.real_cache[name] = mod
        return mod

    def _within_root(self, d):
        if not self.root:
            return True
        r = os.path.abspath(self.root)
        d = os.path.abspath(d)
        return d == r or d.startswith(r.rstrip(os.sep) + os.sep)

    def resolve_module(self, name, level, from_dir):
        if level:
            d = from_dir
            for _ in range(level - 1):
                d = os.path.dirname(d)
            if not self._within_root(d):
                return None
            if not name:
                init = os.path.join(d, '__init__.py')
                return ModuleVal(os.path.basename(d), path=d,
                                 analysis=self.analysis_for(init) if os.path.isfile(init) else None)
            return self._local_module(name, d)
        if not name:
            return None
        for d in self.search_paths(from_dir):
            local = self._local_module(name, d)
            if local is not None:
                return local
        real = self._real_module(name)
        if real is not None:
            return real
        return self._stub_dir_module(name)

    def search_paths(self, from_dir=None):
        """Import roots, honouring project configuration and settings."""
        base = os.path.abspath(CFG.get('config_root') or self.root or from_dir or '.')

        def norm(p):
            p = os.path.expanduser(p)
            return os.path.abspath(p if os.path.isabs(p) else os.path.join(base, p))

        out = []
        explicit = [norm(p) for p in CFG.get('sys_path') or [] if isinstance(p, str) and p]
        if explicit:
            out.extend(explicit)
        elif setting('smart_sys_path'):
            root = self.root or from_dir
            if root:
                out.append(os.path.abspath(root))
            if from_dir:
                # directory containing the top-level package of from_dir
                d = os.path.abspath(from_dir)
                while os.path.isfile(os.path.join(d, '__init__.py')) and os.path.dirname(d) != d:
                    d = os.path.dirname(d)
                if self._within_root(d):
                    out.append(d)
        for p in CFG.get('added_sys_path') or []:
            if isinstance(p, str) and p:
                out.append(norm(p))
        seen = set()
        res = []
        for p in out:
            if p not in seen:
                seen.add(p)
                res.append(p)
        return res

    def top_level_modules(self):
        names = set(stdlib_module_names())
        for d in self.search_paths():
            names.update(local_module_names(d))
        return names

    def submodule_names(self, mod):
        out = set()
        if mod.path:
            out.update(local_module_names(mod.path))
        elif mod.obj is not None and getattr(mod.obj, '__path__', None) is not None:
            try:
                import pkgutil
                for info in pkgutil.iter_modules(list(mod.obj.__path__)):
                    out.add(info.name)
            except Exception:
                pass
        return out

    def import_names(self, mod):
        """Names offered by `from mod import ...` completion."""
        if mod.analysis is not None or mod.obj is not None:
            al = self.all_names(mod)
            if al is not None:
                return set(al)
        names = set(n for n in self.module_names(mod) if not n.startswith('_'))
        names.update(n for n in self.submodule_names(mod) if not n.startswith('_'))
        return names

    def _submodule(self, mod, attr):
        if mod.path:
            m = self._local_module(attr, mod.path)
            if m is not None:
                m.name = mod.name + '.' + attr
                return m
        if mod.obj is not None:
            return self._real_module(mod.name + '.' + attr) if \
                getattr(mod.obj, '__path__', None) is not None else None
        return None

    def module_names(self, mod):
        """All names defined in a module (unfiltered)."""
        names = {}
        if mod.obj is not None:
            try:
                for n in dir(mod.obj):
                    names[n] = None
            except Exception:
                pass
        elif mod.analysis is not None:
            an = mod.analysis
            for b in an.module_scope.bindings:
                if b.kind == 'star':
                    sub = self.resolve_module(b.data[0], b.data[1], an.dir)
                    if sub is not None and sub is not mod:
                        for n in self.star_names(sub):
                            names[n] = None
                else:
                    names[b.name] = None
            stub = self.stub_for(an)
            if stub is not None:
                for b in stub.module_scope.bindings:
                    if b.kind not in ('star', 'import', 'importfrom'):
                        names[b.name] = None
        return list(names)

    def all_names(self, mod):
        if mod.obj is not None:
            al = getattr(mod.obj, '__all__', None)
            if isinstance(al, (list, tuple)):
                return [n for n in al if isinstance(n, str)]
            return None
        if mod.analysis is None:
            return None
        result = None
        for s in mod.analysis.tree.body:
            tgts = []
            val = None
            if isinstance(s, ast.Assign):
                tgts, val = s.targets, s.value
            elif isinstance(s, ast.AnnAssign):
                tgts, val = [s.target], s.value
            elif isinstance(s, ast.AugAssign):
                if isinstance(s.target, ast.Name) and s.target.id == '__all__' and result is not None \
                        and isinstance(s.value, (ast.List, ast.Tuple)):
                    result = result + [e.value for e in s.value.elts
                                       if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                continue
            if any(isinstance(t, ast.Name) and t.id == '__all__' for t in tgts) and \
                    isinstance(val, (ast.List, ast.Tuple)):
                result = [e.value for e in val.elts
                          if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        return result

    def star_names(self, mod):
        key = ('star', id(mod.obj) if mod.obj is not None else
               (mod.analysis.path if mod.analysis else mod.path))
        cache = getattr(self, '_star_cache', None)
        if cache is None:
            cache = self._star_cache = {}
        if key in cache:
            return cache[key]
        cache[key] = set()
        al = self.all_names(mod)
        if al is not None:
            result = set(al)
        else:
            result = set(n for n in self.module_names(mod) if not n.startswith('_'))
        cache[key] = result
        return result

    # -- members ---------------------------------------------------------
    def member_defs(self, cls, instance):
        """dict name -> list of bindings (from the first class in the MRO defining it)."""
        out = {}
        for c in cls.analysis.class_mro(cls):
            an = c.analysis
            scope = an.scopes.get(c.node)
            if scope is None:
                continue
            here = {}
            if instance:
                for b in an.self_attrs(c.node):
                    here.setdefault(b.name, []).append(b)
            for b in scope.bindings:
                if b.kind == 'star' or b.name in here and any(x.scope is scope for x in here[b.name]):
                    continue
                st = an.flow(scope, b.name, None)
                here.setdefault(b.name, []).extend(x for x, _ in st)
            for n, bs in here.items():
                if n not in out and bs:
                    out[n] = bs
        return out

    def module_defs(self, mod, name):
        an = mod.analysis
        if an is None:
            return None
        limit = None
        p = os.path.abspath(an.path) if an.path else None
        for sp, ln in self.import_stack:
            if sp == p and (limit is None or ln < limit):
                limit = ln
        st = an.flow(an.module_scope, name, (limit, 0) if limit is not None else None)
        res = [b for b, _ in st]
        if not res:
            stub = self.stub_for(an)
            if stub is not None:
                res = [b for b, _ in stub.flow(stub.module_scope, name, None)]
        return res

    def stub_module_values(self, mod, name, depth):
        """Values from the stub when it declares `name` as an annotated variable."""
        stub = self.stub_for(mod.analysis)
        if stub is None:
            return None
        sbs = [b for b, _ in stub.flow(stub.module_scope, name, None)]
        if sbs and all(b.kind == 'assign' and b.data[1] is not None for b in sbs):
            out = []
            for b in sbs:
                out.extend(stub.binding_value(b, depth + 1))
            if out:
                return dedupe(out)
        return None

    def _bind_member(self, v, owner, b, depth):
        """Value of class member binding b accessed through owner (ClassVal or InstanceVal)."""
        an = b.scope.analysis
        if b.kind == 'selfattr':
            value, ann, _, fn, selfname = b.data
            env = dict(owner.env or {}) if isinstance(owner, InstanceVal) else {}
            if isinstance(owner, InstanceVal):
                env[(id(fn), selfname)] = [owner]
            nb = Binding(b.name, b.line, 'selfattr', (value, ann, env, fn, selfname), b.col, b.stmt, b.scope)
            return an.binding_value(nb, depth + 1, env)
        vals = an.binding_value(b, depth + 1, None)
        out = []
        for x in vals:
            if isinstance(x, FuncVal):
                decos = _deco_names(x.node)
                if 'staticmethod' in decos:
                    out.append(x)
                elif 'classmethod' in decos:
                    out.append(FuncVal(x.node, x.analysis,
                                       owner.cls if isinstance(owner, InstanceVal) else owner))
                elif isinstance(owner, InstanceVal):
                    bf = FuncVal(x.node, x.analysis, owner)
                    if 'property' in decos or 'cached_property' in decos:
                        out.extend(an.call_result(bf, None, None, None, depth + 1, None))
                    else:
                        out.append(bf)
                else:
                    out.append(x)
            else:
                out.append(x)
        return out

    def get_attr(self, v, name, depth=0):
        if depth > MAXD or v is None:
            return []
        try:
            if isinstance(v, ModuleVal):
                if v.obj is not None:
                    try:
                        with contextlib.redirect_stdout(sys.stderr):
                            return [classify(getattr(v.obj, name))]
                    except Exception:
                        m = self._submodule(v, name)
                        return [m] if m else []
                if v.analysis is not None:
                    sv = self.stub_module_values(v, name, depth)
                    if sv:
                        return sv
                    bs = self.module_defs(v, name)
                    if bs:
                        out = []
                        for b in bs:
                            out.extend(b.scope.analysis.binding_value(b, depth + 1))
                        return dedupe(out)
                m = self._submodule(v, name)
                return [m] if m else []
            if isinstance(v, (ClassVal, InstanceVal)):
                cls = v if isinstance(v, ClassVal) else v.cls
                mdefs = self.member_defs(cls, isinstance(v, InstanceVal))
                bs = mdefs.get(name)
                # stub annotations take precedence
                for c in cls.analysis.class_mro(cls):
                    sbs = self.stub_class_bindings(c, name)
                    if sbs:
                        if not bs or all(b.kind == 'assign' and b.data[1] is not None for b in sbs):
                            out = []
                            for b in sbs:
                                out.extend(self._bind_member(v, v, b, depth))
                            if out:
                                return dedupe(out)
                        break
                    if bs and any(b.scope is not None and b.scope.node is c.node or
                                  b.kind == 'selfattr' and b.scope is not None and
                                  b.scope.parent is not None and b.scope.parent.node is c.node
                                  for b in bs):
                        break
                if not bs:
                    if name.startswith('__'):
                        return self.get_attr(BInst(object) if isinstance(v, InstanceVal) else BClass(object),
                                             name, depth + 1)
                    return []
                out = []
                for b in bs:
                    out.extend(self._bind_member(v, v, b, depth))
                return dedupe(out)
            if isinstance(v, BInst):
                target = _SAMPLES.get(v.t, v.t)
                return [classify(getattr(target, name))]
            if isinstance(v, BClass):
                return [classify(getattr(v.t, name))]
            if isinstance(v, BFunc):
                return [classify(getattr(v.obj, name))]
            if isinstance(v, NsVal):
                attrs = v.entry.get('attributes') or []
                if name in attrs:
                    return [NsAttr(v, name)]
                bt = _ns_builtin(v)
                return self.get_attr(bt, name, depth + 1) if bt is not None else []
        except RecursionError:
            return []
        except Exception:
            return []
        return []

    def list_attrs(self, v):
        """Return dict name -> thunk returning list of Values."""
        out = {}
        if isinstance(v, ModuleVal):
            names = list(self.module_names(v))
            if v.analysis is None and v.obj is None:
                names.extend(self.submodule_names(v))
            for n in names:
                if not n.startswith('_'):
                    out[n] = (lambda n=n: self.get_attr(v, n))
            return out
        if isinstance(v, (ClassVal, InstanceVal)):
            cls = v if isinstance(v, ClassVal) else v.cls
            for n in self.member_defs(cls, isinstance(v, InstanceVal)):
                out[n] = (lambda n=n: self.get_attr(v, n))
            for c in cls.analysis.class_mro(cls):
                for n in self.stub_class_names(c):
                    if n not in out:
                        out[n] = (lambda n=n: self.get_attr(v, n))
            return out
        if isinstance(v, BInst):
            target = _SAMPLES.get(v.t, None)
            try:
                names = dir(target) if target is not None or v.t is type(None) else dir(v.t)
            except Exception:
                names = []
            for n in names:
                out[n] = (lambda n=n: self.get_attr(v, n))
            return out
        if isinstance(v, (BClass, BFunc)):
            obj = v.t if isinstance(v, BClass) else v.obj
            try:
                names = dir(obj)
            except Exception:
                names = []
            for n in names:
                out[n] = (lambda n=n: self.get_attr(v, n))
            return out
        if isinstance(v, NsVal):
            bt = _ns_builtin(v)
            if bt is not None:
                out.update(self.list_attrs(bt))
            for n in v.entry.get('attributes') or []:
                if isinstance(n, str):
                    out[n] = (lambda n=n: [NsAttr(v, n)])
            return out
        return out


def _ns_builtin(v):
    """Builtin instance value matching a runtime namespace value's type, if any."""
    t = v.entry.get('type')
    if not isinstance(t, str) or t in ('class', 'module', 'function', 'type'):
        return None
    bt = getattr(builtins, t, None)
    if isinstance(bt, type) and bt in _SAMPLES:
        return BInst(bt)
    return None

# ---------------------------------------------------------------------------
# Cursor context
# ---------------------------------------------------------------------------

def _is_ident_char(c):
    return c == '_' or c.isalnum()


def in_comment_or_string(text, offset):
    i = 0
    n = offset
    while i < n:
        c = text[i]
        if c == '#':
            j = text.find('\n', i)
            if j == -1 or j >= n:
                return True
            i = j + 1
            continue
        if c in '"\'':
            if text.startswith(c * 3, i):
                q = c * 3
                j = i + 3
            else:
                q = c
                j = i + 1
            while True:
                if j >= n:
                    return True
                ch = text[j]
                if ch == '\\':
                    j += 2
                    continue
                if len(q) == 1 and ch == '\n':
                    break
                if text.startswith(q, j):
                    j += len(q)
                    break
                j += 1
            if j > n:
                return True
            i = j
            continue
        i += 1
    return False


def _scan_expr_back(s, end):
    k = end
    while k > 0:
        c = s[k - 1]
        if _is_ident_char(c) or c == '.':
            k -= 1
        elif c in ')]}':
            opening = {')': '(', ']': '[', '}': '{'}
            depth = 0
            j = k - 1
            found = False
            while j >= 0:
                ch = s[j]
                if ch in ')]}':
                    depth += 1
                elif ch in '([{':
                    depth -= 1
                    if depth == 0:
                        found = True
                        break
                elif ch in '"\'':
                    m = s.rfind(ch, 0, j)
                    if m == -1:
                        return k
                    j = m
                j -= 1
            if not found:
                return k
            k = j
        elif c in '"\'':
            m = k - 2
            while m >= 0 and not (s[m] == c and (m == 0 or s[m - 1] != '\\')):
                m -= 1
            if m < 0:
                return k
            k = m
        else:
            break
    return k


IMPORT_STMT_RE = re.compile(r'^\s*import\s+(.*)$')
FROM_MOD_RE = re.compile(r'^\s*from\s+(\.*)\s*([\w.]*)$')
FROM_NAMES_RE = re.compile(r'^\s*from\s+(\.*)\s*([\w.]*)\s+import\s+\(?\s*'
                           r'(?:\w+(?:\s+as\s+\w+)?\s*,\s*)*$')


def _import_context(head, prefix):
    """Completion context inside import statements (head = text before prefix)."""
    m = IMPORT_STMT_RE.match(head)
    if m:
        seg = m.group(1).split(',')[-1].lstrip()
        if not re.match(r'^[\w.\s]*$', seg) or re.search(r'\w\s+(as\b|\w)', seg):
            return ('none', prefix, None)
        seg = re.sub(r'\s+', '', seg)
        if seg and not seg.endswith('.'):
            return ('none', prefix, None)
        return ('modname', prefix, (seg[:-1], 0))
    if re.match(r'^\s*import$', head):
        return ('none', prefix, None)
    m = FROM_MOD_RE.match(head)
    if m and re.match(r'^\s*from\s', head):
        dotted = m.group(2)
        level = len(m.group(1))
        if dotted and not dotted.endswith('.'):
            return ('none', prefix, None)
        return ('modname', prefix, (dotted[:-1], level))
    if re.match(r'^\s*from$', head):
        return ('none', prefix, None)
    m = FROM_NAMES_RE.match(head)
    if m:
        return ('fromimport', prefix, (m.group(2), len(m.group(1))))
    if re.match(r'^\s*(from|import)\s', head):
        return ('none', prefix, None)
    return None


FROM_IMPORT_RE = re.compile(r'^\s*from\s+(\.*)([\w.]*)\s+import\s+\(?[\w\s,]*$')


def cursor_context(line_text, col):
    before = line_text[:col]
    i = col
    while i > 0 and _is_ident_char(before[i - 1]):
        i -= 1
    prefix = before[i:]
    if prefix and prefix[0].isdigit():
        return ('none', prefix, None)
    ic = _import_context(before[:i], prefix)
    if ic is not None:
        return ic
    if i > 0 and before[i - 1] == '.':
        dot = i - 1
        start = _scan_expr_back(before, dot)
        expr = before[start:dot].strip()
        if not expr or expr.isdigit() or expr.endswith('.'):
            return ('none', prefix, None)
        if start > 0 and before[start - 1] == '.':
            return ('none', prefix, None)
        rest = before[:start]
        m = re.match(r'^\s*(from|import)\s', rest)
        if m and re.match(r'^\s*(from\s+\S*|import\s+[\w.\s,]*)$', rest):
            return ('none', prefix, None)
        return ('attr', prefix, expr)
    m = FROM_IMPORT_RE.match(before[:i])
    if m:
        return ('fromimport', prefix, (m.group(2), len(m.group(1))))
    return ('name', prefix, None)


# ---------------------------------------------------------------------------
# Completion
# ---------------------------------------------------------------------------

def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    n = name
    p = prefix
    if setting('case_insensitive'):
        n = name.lower()
        p = prefix.lower()
    if not fuzzy:
        return n.startswith(p)
    it = iter(n)
    return all(ch in it for ch in p)


def group_of(name, is_kw):
    if is_kw:
        return 3
    if name.startswith('__') and name.endswith('__') and len(name) > 4:
        return 2
    if name.startswith('_'):
        return 1
    return 0


KEYWORD_EXCLUDE_FROM_BUILTINS = {'True', 'False', 'None'}


def complete(path, text, line, col, fuzzy, project_root=None):
    lines = text.split('\n')
    if line < 1 or line > len(lines):
        raise SithError('line out of range')
    line_text = lines[line - 1]
    if line_text.endswith('\r'):
        line_text = line_text[:-1]
    if col < 0 or col > len(line_text):
        raise SithError('column out of range')

    offset = sum(len(l) + 1 for l in lines[:line - 1]) + col
    if in_comment_or_string(text, offset):
        return []

    kind, prefix, extra = cursor_context(line_text, col)
    if kind == 'none':
        return []

    project = Project(project_root or os.path.dirname(os.path.abspath(path)))
    an = Analysis(path, text, line, project)
    project.analyses[os.path.abspath(path)] = an

    entries = {}  # name -> (thunk returning (type, desc), is_kw)

    if kind == 'attr':
        try:
            expr = ast.parse(extra.strip(), mode='eval').body
        except SyntaxError:
            return []
        scope = an.scope_at(line, col)
        try:
            vs = an.infer(expr, scope, (line, col))
        except RecursionError:
            vs = []
        if not vs:
            return []
        for v in vs:
            for n, th in project.list_attrs(v).items():
                if n in entries:
                    continue
                if matches(n, prefix, fuzzy):
                    entries[n] = (lambda n=n, th=th: describe(n, _safe(th)), False)
    elif kind == 'fromimport':
        modname, level = extra
        mod = project.resolve_module(modname, level, an.dir)
        if mod is None:
            return []
        for n in project.import_names(mod):
            if matches(n, prefix, fuzzy):
                entries[n] = (lambda n=n: describe(n, _safe(lambda: project.get_attr(mod, n))), False)
    elif kind == 'modname':
        base, level = extra
        if not base and not level:
            names = project.top_level_modules()
        else:
            mod = project.resolve_module(base, level, an.dir)
            if mod is None:
                return []
            names = project.submodule_names(mod)
        for n in names:
            if matches(n, prefix, fuzzy):
                entries[n] = (lambda n=n: ('module', 'module %s' % n), False)
    else:
        scope = an.scope_at(line, col)
        s = scope
        first = True
        while s is not None:
            if s.kind == 'class' and not first:
                s = s.parent
                continue
            limit = line if (first or s.kind == 'module') else None
            last = {}
            for b in s.bindings:
                if limit is not None and b.line > limit:
                    continue
                if b.kind == 'star':
                    mod = project.resolve_module(b.data[0], b.data[1], an.dir)
                    if mod is not None:
                        for n in project.star_names(mod):
                            last[n] = Binding(n, b.line, 'starname', mod)
                    continue
                last[b.name] = b
            for n, b in last.items():
                if n in entries or not matches(n, prefix, fuzzy):
                    continue
                entries[n] = (lambda b=b, s=s: _binding_desc(an, b, s), False)
            first = False
            s = s.parent
        for n in dir(builtins):
            if n in KEYWORD_EXCLUDE_FROM_BUILTINS or n in entries:
                continue
            if matches(n, prefix, fuzzy):
                entries[n] = (lambda n=n: describe(n, classify(getattr(builtins, n))), False)
        for kw in keyword.kwlist:
            if kw in entries or kw.startswith('_'):
                continue
            if matches(kw, prefix, fuzzy):
                entries[kw] = (lambda kw=kw: ('keyword', kw), True)
        for n, nv in ns_names().items():
            if n in entries or not matches(n, prefix, fuzzy):
                continue
            entries[n] = (lambda nv=nv: describe(nv.name, nv), False)

    names = sorted(entries, key=lambda n: (group_of(n, entries[n][1]), n.lower(), n))
    result = []
    for n in names:
        th, is_kw = entries[n]
        try:
            typ, desc = th()
        except Exception:
            typ, desc = 'statement', 'statement'
        comp = n[len(prefix):]
        if setting('add_bracket') and typ in ('function', 'class'):
            comp += '('
        result.append({
            'name': n,
            'complete': comp,
            'type': typ,
            'description': desc,
        })
    return result


def _safe(th):
    try:
        return th()
    except Exception:
        return None


def _binding_desc(an, b, scope):
    n = b.name
    if b.kind == 'param':
        return 'param', 'param %s' % n
    if b.kind in ('stmt', 'for', 'with', 'except', 'unpack'):
        return 'statement', 'statement'
    if b.kind == 'import':
        return 'module', 'module %s' % n
    try:
        v = (b.scope.analysis if b.scope is not None else an).binding_value(b)
    except Exception:
        v = None
    return describe(n, v)


# ---------------------------------------------------------------------------
# Definitions (infer / goto)
# ---------------------------------------------------------------------------

def _source_segment(an, node):
    """Like ast.get_source_segment but uses the analysis' cached lines."""
    l0, l1 = getattr(node, 'lineno', None), getattr(node, 'end_lineno', None)
    c0, c1 = getattr(node, 'col_offset', None), getattr(node, 'end_col_offset', None)
    if None in (l0, l1, c0, c1):
        return None
    lines = an.lines[l0 - 1:l1]
    if not lines:
        return None
    if len(lines) == 1:
        return lines[0].encode()[c0:c1].decode()
    first = lines[0].encode()[c0:].decode()
    last = lines[-1].encode()[:c1].decode()
    return '\n'.join([first] + lines[1:-1] + [last])


def _norm_ws(s):
    s = re.sub(r'#[^\n]*', ' ', s)
    return re.sub(r'\s+', ' ', s).strip()


class DefMaker(object):
    def __init__(self, project, follow=False):
        self.project = project
        self.follow = follow

    def _follow(self, b, seen):
        """Follow an import binding to its final definitions; None if unresolvable."""
        project = self.project
        an = b.scope.analysis if b.scope is not None else None
        key = (an.path if an is not None else None, b.line, b.col, b.name)
        if key in seen or len(seen) > 200:
            return None
        seen = seen | {key}
        k = b.kind
        if k == 'import':
            mod = project.resolve_module(b.data, 0, an.dir if an else None)
            if mod is None or mod.obj is not None:
                return None
            if mod.analysis is None and not mod.path:
                return None
            return [self.from_value(mod)]
        if k == 'importfrom':
            modname, attr, level = b.data
            mod = project.resolve_module(modname, level, an.dir if an else None)
        elif k == 'starname':
            mod, attr = b.data, b.name
        else:
            return [self._plain_binding(b)]
        if mod is None or mod.obj is not None:
            return None
        if mod.analysis is not None:
            bs = project.module_defs(mod, attr)
            if bs:
                out = []
                for b2 in bs:
                    if b2.kind in ('import', 'importfrom', 'starname'):
                        r = self._follow(b2, seen)
                        if r is None:
                            return None
                        out.extend(r)
                    else:
                        out.append(self._plain_binding(b2))
                return out
        sub = project._submodule(mod, attr)
        if sub is not None and sub.obj is None and (sub.analysis is not None or sub.path):
            return [self.from_value(sub)]
        return None

    def rel(self, an):
        if an is None or not an.path:
            return ''
        root = self.project.root or an.dir
        p = os.path.relpath(os.path.abspath(an.path), os.path.abspath(root))
        return p.replace(os.sep, '/')

    def _configured_rel(self, an):
        """Path of an relative to the deepest explicitly configured import root containing it."""
        if an is None or not an.path:
            return None
        paths = list(CFG.get('sys_path') or []) + list(CFG.get('added_sys_path') or [])
        if not paths:
            return None
        ap = os.path.abspath(an.path)
        best = None
        base = os.path.abspath(CFG.get('config_root') or self.project.root or an.dir)
        for d in paths:
            if not isinstance(d, str) or not d:
                continue
            d = os.path.expanduser(d)
            d = os.path.abspath(d if os.path.isabs(d) else os.path.join(base, d))
            pref = d.rstrip(os.sep) + os.sep
            if ap.startswith(pref) and (best is None or len(d) > len(best)):
                best = d
        root = os.path.abspath(self.project.root or an.dir)
        if best is None or best == root:
            return None
        return os.path.relpath(ap, best).replace(os.sep, '/')

    def modname(self, an):
        rel = self._configured_rel(an) or self.rel(an)
        if rel.startswith('..'):
            rel = os.path.basename(an.path)
        if rel.endswith('.py'):
            rel = rel[:-3]
        elif rel.endswith('.pyi'):
            rel = rel[:-4]
            if rel.startswith('stubs/'):
                rel = rel[6:]
        parts = [x for x in rel.split('/') if x]
        if parts and parts[-1] == '__init__' and len(parts) > 1:
            parts = parts[:-1]
        return '.'.join(parts)

    def qual(self, scope):
        names = []
        s = scope
        while s is not None and s.kind != 'module':
            names.append(s.node.name)
            s = s.parent
        return list(reversed(names))

    def _mk(self, name, typ, full, path, line, col, desc, doc):
        return {'name': name, 'type': typ, 'full_name': full, 'module_path': path,
                'line': line, 'column': col, 'description': desc, 'docstring': doc or ''}

    def _node_scope(self, an, node):
        s = an.scopes.get(node)
        return s.parent if s is not None else an.module_scope

    def func_def(self, an, node):
        ln, cl = an.def_name_pos(node)
        full = '.'.join([self.modname(an)] + self.qual(self._node_scope(an, node)) + [node.name])
        try:
            params = ast.unparse(node.args)
        except Exception:
            params = '...'
        return self._mk(node.name, 'function', full, self.rel(an), ln, cl,
                        'def %s(%s)' % (node.name, params), ast.get_docstring(node) or '')

    def class_def(self, an, node, typ='class'):
        ln, cl = an.def_name_pos(node)
        full = '.'.join([self.modname(an)] + self.qual(self._node_scope(an, node)) + [node.name])
        desc = 'class %s' % node.name if typ == 'class' else 'instance of %s' % node.name
        return self._mk(node.name, typ, full, self.rel(an), ln, cl, desc, ast.get_docstring(node) or '')

    def from_value(self, v):
        if isinstance(v, NsVal):
            e = v.entry
            orig = e.get('name') if isinstance(e.get('name'), str) and e.get('name') else v.name
            mod = e.get('module') if isinstance(e.get('module'), str) else ''
            if v.typ == 'module':
                full = orig if not mod or orig.startswith(mod) else '%s.%s' % (mod, orig)
            else:
                full = '%s.%s' % (mod, orig) if mod else orig
            val = e.get('value')
            return self._mk(v.name, v.typ, full, '', 0, 0, '%s (runtime)' % v.typ,
                            val if isinstance(val, str) else '')
        if isinstance(v, NsAttr):
            base = self.from_value(v.owner)
            return self._mk(v.name, 'attribute', '%s.%s' % (base['full_name'], v.name), '', 0, 0,
                            'attribute (runtime)', '')
        if isinstance(v, FuncVal):
            return self.func_def(v.analysis, v.node)
        if isinstance(v, ClassVal):
            return self.class_def(v.analysis, v.node)
        if isinstance(v, InstanceVal):
            return self.class_def(v.cls.analysis, v.cls.node, 'instance')
        if isinstance(v, ModuleVal):
            short = v.name.split('.')[-1]
            if v.analysis is not None:
                doc = ast.get_docstring(v.analysis.tree) if isinstance(v.analysis.tree, ast.Module) else ''
                return self._mk(short, 'module', self.modname(v.analysis) or v.name, self.rel(v.analysis),
                                1, 0, 'module %s' % short, doc or '')
            return self._mk(short, 'module', v.name, '', 0, 0, 'module %s' % short, '')
        if isinstance(v, (BClass, BInst)):
            t = v.t
            mod = getattr(t, '__module__', None) or 'builtins'
            qn = getattr(t, '__qualname__', None) or t.__name__
            if isinstance(v, BClass):
                return self._mk(t.__name__, 'class', '%s.%s' % (mod, qn), '', 0, 0, 'class %s' % t.__name__, '')
            return self._mk(t.__name__, 'instance', '%s.%s' % (mod, qn), '', 0, 0,
                            'instance of %s' % t.__name__, '')
        if isinstance(v, BFunc):
            o = v.obj
            name = getattr(o, '__name__', None) or 'function'
            mod = getattr(o, '__module__', None)
            if mod is None:
                so = getattr(o, '__self__', None)
                mod = getattr(type(so), '__module__', None) if so is not None and \
                    not isinstance(so, types.ModuleType) else getattr(so, '__name__', None)
                mod = mod or 'builtins'
            qn = getattr(o, '__qualname__', None) or name
            try:
                sig = str(inspect.signature(o))
            except (TypeError, ValueError):
                sig = '(...)'
            return self._mk(name, 'function', '%s.%s' % (mod, qn), '', 0, 0, 'def %s%s' % (name, sig), '')
        return None

    @staticmethod
    def _vtype(v):
        if isinstance(v, ModuleVal):
            return 'module'
        if isinstance(v, (ClassVal, BClass)):
            return 'class'
        if isinstance(v, (FuncVal, BFunc)):
            return 'function'
        if isinstance(v, (InstanceVal, BInst)):
            return 'instance'
        if isinstance(v, NsVal):
            return v.typ
        return 'statement'

    def _param_str(self, b):
        func, arg, idx, kind = b.data
        s = arg.arg
        if kind == 'var':
            s = '*' + s
        elif kind == 'kw':
            s = '**' + s
        if arg.annotation is not None:
            try:
                s += ': ' + ast.unparse(arg.annotation)
            except Exception:
                pass
        a = func.args
        pos = list(getattr(a, 'posonlyargs', [])) + list(a.args)
        d = None
        if kind == 'pos' and arg in pos:
            i = pos.index(arg)
            off = len(pos) - len(a.defaults)
            if i >= off:
                d = a.defaults[i - off]
        elif kind == 'kwonly':
            d = a.kw_defaults[a.kwonlyargs.index(arg)]
        if d is not None:
            try:
                s += '=' + ast.unparse(d)
            except Exception:
                pass
        return s

    def _stmt_desc(self, an, b):
        st = b.stmt
        if st is None:
            return b.name
        if isinstance(st, (ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.ExceptHandler,
                           ast.If)):
            body = getattr(st, 'body', None)
            if body:
                end_line = body[0].lineno
                text = '\n'.join(an.lines[st.lineno - 1:end_line - 1]) if end_line > st.lineno else \
                    an.lines[st.lineno - 1][:body[0].col_offset]
                text = text[st.col_offset:] if end_line > st.lineno or True else text
                text = _norm_ws(text)
                if text.endswith(':'):
                    text = text[:-1].rstrip()
                return text
        seg = None
        try:
            seg = _source_segment(an, st)
        except Exception:
            seg = None
        if not seg:
            try:
                seg = ast.unparse(st)
            except Exception:
                seg = b.name
        return _norm_ws(seg)

    def from_binding(self, b):
        if self.follow and b.kind in ('import', 'importfrom', 'starname'):
            try:
                r = self._follow(b, frozenset())
            except RecursionError:
                r = None
            if r:
                return r
        return self._plain_binding(b)

    def _plain_binding(self, b):
        an = b.scope.analysis
        k = b.kind
        if k == 'def':
            return self.func_def(an, b.data)
        if k == 'class':
            return self.class_def(an, b.data)
        scope = b.scope
        if k == 'selfattr':
            scope = scope.parent
        full = '.'.join([self.modname(an)] + self.qual(scope) + [b.name])
        path = self.rel(an)
        if k == 'param':
            return self._mk(b.name, 'param', full, path, b.line, b.col, 'param ' + self._param_str(b), '')
        if k in ('import', 'importfrom', 'starname'):
            try:
                vals = an.binding_value(b)
            except Exception:
                vals = []
            v = first(vals)
            typ = self._vtype(v) if v is not None else ('module' if k == 'import' else 'statement')
            doc = ''
            if v is not None:
                vd = self.from_value(v)
                if vd is not None:
                    full = vd['full_name']
                    doc = vd['docstring']
            elif k == 'import':
                full = b.data
            return self._mk(b.name, typ, full, path, b.line, b.col, self._stmt_desc(an, b), doc)
        return self._mk(b.name, 'statement', full, path, b.line, b.col, self._stmt_desc(an, b), '')


def _sort_defs(defs):
    seen = set()
    out = []
    flat = []
    for d in defs:
        if isinstance(d, list):
            flat.extend(d)
        else:
            flat.append(d)
    for d in flat:
        if d is None:
            continue
        k = json.dumps(d, sort_keys=True)
        if k in seen:
            continue
        seen.add(k)
        out.append(d)
    out.sort(key=lambda d: (d['module_path'], d['line'], d['column']))
    return out


def _node_at(tree, line, wstart, word, an):
    """Find the AST node for the identifier at (line, wstart)."""
    found = None
    for node in ast.walk(tree):
        ln = getattr(node, 'lineno', None)
        if isinstance(node, ast.Name):
            if ln == line and node.col_offset == wstart and node.id == word:
                return ('name', node)
        elif isinstance(node, ast.Attribute):
            el = getattr(node, 'end_lineno', None)
            ec = getattr(node, 'end_col_offset', None)
            if el == line and ec is not None and ec - len(node.attr) == wstart and node.attr == word:
                found = ('attr', node)
        elif isinstance(node, ast.keyword):
            if ln == line and node.col_offset == wstart and node.arg == word:
                found = found or ('keyword', node)
        elif isinstance(node, ast.Call):
            for kw in node.keywords:
                if getattr(kw, 'lineno', None) == line and kw.col_offset == wstart and kw.arg == word:
                    found = ('keyword', (node, kw))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            el = getattr(node, 'end_lineno', None) or ln
            if ln is not None and ln <= line <= el and found is None:
                found = ('import', node)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            if ln == line and word in node.names and found is None:
                found = ('global', node)
    return found


def _word_at(line_text, col):
    n = len(line_text)
    if col < n and _is_ident_char(line_text[col]):
        i = col
    elif col > 0 and col - 1 < n and _is_ident_char(line_text[col - 1]):
        i = col - 1
    else:
        return None
    s = i
    while s > 0 and _is_ident_char(line_text[s - 1]):
        s -= 1
    e = i
    while e < n and _is_ident_char(line_text[e]):
        e += 1
    return s, e, line_text[s:e]


def navigate(path, text, line, col, mode, project_root=None, follow=False):
    lines = text.split('\n')
    if line < 1 or line > len(lines):
        raise SithError('line out of range')
    line_text = lines[line - 1]
    if col < 0 or col > len(line_text):
        raise SithError('column out of range')
    offset = sum(len(l) + 1 for l in lines[:line - 1]) + col
    w = _word_at(line_text, col)
    if w is None:
        raise SithError('cursor is not on a name')
    wstart, wend, word = w
    if word[0].isdigit() or (keyword.iskeyword(word) and word not in ('True', 'False', 'None')):
        raise SithError('cursor is not on a name')
    soff = sum(len(l) + 1 for l in lines[:line - 1]) + wstart
    if in_comment_or_string(text, soff) or in_comment_or_string(text, offset):
        raise SithError('cursor is not on a name')

    root = project_root or os.path.dirname(os.path.abspath(path))
    project = Project(root)
    an = Analysis(path, text, None, project)
    project.analyses[os.path.abspath(path)] = an
    return navigate_core(an, project, line, col, mode, follow, wstart, wend, word)


def navigate_core(an, project, line, col, mode, follow, wstart, wend, word):
    line_text = an.lines[line - 1] if line - 1 < len(an.lines) else ''
    dm = DefMaker(project, follow and mode == 'goto')
    pos = (line, wstart)
    scope = an.scope_at(line, wstart)

    def out_values(vals):
        return _sort_defs([dm.from_value(v) for v in vals])

    if word in ('True', 'False', 'None'):
        v = BInst(bool) if word != 'None' else none_val()
        return out_values([v])

    # 1. definition site
    for s in an.scopes.values():
        for b in s.bindings:
            if b.line == line and b.col == wstart and b.name == word:
                if mode == 'goto':
                    return _sort_defs([dm.from_binding(b)])
                return out_values(an.binding_value(b))

    found = _node_at(an.tree, line, wstart, word, an)
    if found is not None:
        kind, node = found
        if kind in ('name', 'global'):
            return _name_result(an, dm, word, scope, pos, mode)
        if kind == 'attr':
            return _attr_result(an, dm, node.value, word, scope, pos, mode)
        if kind == 'keyword':
            call, kw = node if isinstance(node, tuple) else (None, node)
            if call is not None:
                if mode == 'infer':
                    return out_values(an.infer(kw.value, scope, pos))
                res = []
                for f in an.infer(call.func, scope, pos):
                    fn = f
                    if isinstance(f, ClassVal):
                        fn = first([x for x in project.get_attr(f, '__init__') if isinstance(x, FuncVal)])
                    if isinstance(fn, FuncVal):
                        fs = fn.analysis.scopes.get(fn.node)
                        for b in fs.bindings if fs else []:
                            if b.kind == 'param' and b.name == word:
                                res.append(dm.from_binding(b))
                return _sort_defs(res)
        if kind == 'import':
            r = _import_result(an, dm, node, line, wstart, word, mode)
            if r is not None:
                return r

    # fallback: textual expression
    start = _scan_expr_back(line_text, wend)
    expr_text = line_text[start:wend].strip()
    try:
        expr = ast.parse(expr_text, mode='eval').body
    except SyntaxError:
        expr = ast.Name(id=word, ctx=ast.Load())
    if isinstance(expr, ast.Attribute):
        return _attr_result(an, dm, expr.value, expr.attr, scope, (line, col), mode)
    return _name_result(an, dm, word, scope, (line, col), mode)


def _name_result(an, dm, name, scope, pos, mode):
    if mode == 'infer':
        vals = an.lookup(name, scope, pos)
        if not vals:
            nv = ns_lookup(name)
            if nv is not None:
                vals = [nv]
        return _sort_defs([dm.from_value(v) for v in vals])
    st = an.lookup_defs(name, scope, pos)
    if st is None:
        if hasattr(builtins, name):
            return _sort_defs([dm.from_value(classify(getattr(builtins, name)))])
        nv = ns_lookup(name)
        if nv is not None:
            return _sort_defs([dm.from_value(nv)])
        return []
    return _sort_defs([dm.from_binding(b) for b, _ in st])


def _attr_result(an, dm, base_expr, attr, scope, pos, mode):
    project = an.project
    bases = an.infer(base_expr, scope, pos)
    out = []
    for base in bases:
        if mode == 'infer':
            out.extend(dm.from_value(v) for v in project.get_attr(base, attr))
            continue
        if isinstance(base, (ClassVal, InstanceVal)):
            cls = base if isinstance(base, ClassVal) else base.cls
            bs = project.member_defs(cls, isinstance(base, InstanceVal)).get(attr)
            if bs:
                out.extend(dm.from_binding(b) for b in bs)
                continue
        if isinstance(base, ModuleVal) and base.analysis is not None:
            bs = project.module_defs(base, attr)
            if bs:
                out.extend(dm.from_binding(b) for b in bs)
                continue
        out.extend(dm.from_value(v) for v in project.get_attr(base, attr))
    return _sort_defs(out)


def _import_result(an, dm, node, line, wstart, word, mode):
    project = an.project
    text, l0 = an._stmt_text(node)
    lines = text.split('\n')
    off = sum(len(x) + 1 for x in lines[:line - l0]) + wstart
    m = re.compile(r'\bimport\b').search(text, node.col_offset)
    imp_off = m.start() if m else len(text)
    if isinstance(node, ast.ImportFrom) and off < imp_off:
        mtxt = text[:off + len(word)]
        mm = re.search(r'from\s+(\.*)\s*([\w.\s]*)$', mtxt)
        if not mm:
            return None
        level = len(mm.group(1))
        dotted = re.sub(r'\s+', '', mm.group(2))
        mod = project.resolve_module(dotted, level, an.dir) if dotted or level else None
        return _sort_defs([dm.from_value(mod)]) if mod is not None else []
    if isinstance(node, ast.ImportFrom):
        mod = project.resolve_module(node.module, node.level, an.dir)
        if mod is None:
            return []
        for al in node.names:
            if al.name == word:
                if mode == 'goto' and isinstance(mod, ModuleVal) and mod.analysis is not None:
                    bs = project.module_defs(mod, word)
                    if bs:
                        return _sort_defs([dm.from_binding(b) for b in bs])
                return _sort_defs([dm.from_value(v) for v in project.get_attr(mod, word)])
        return None
    # plain import: dotted segment
    before = text[imp_off:off + len(word)]
    mm = re.search(r'([\w.\s]*)$', before.replace('\n', ' '))
    seg = re.sub(r'\s+', '', mm.group(1)) if mm else word
    seg = seg.split(',')[-1]
    if seg.startswith('import'):
        seg = seg[6:]
    mod = project.resolve_module(seg, 0, an.dir)
    if mod is None:
        return []
    return _sort_defs([dm.from_value(mod)])


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------

def _open_brackets(text, offset):
    """Return stack of [char, offset, [top-level comma offsets]] open at offset."""
    stack = []
    i = 0
    n = min(offset, len(text))
    while i < n:
        c = text[i]
        if c == '#':
            j = text.find('\n', i)
            if j == -1 or j >= n:
                return stack
            i = j + 1
            continue
        if c in '"\'':
            if text.startswith(c * 3, i):
                q = c * 3
                j = i + 3
            else:
                q = c
                j = i + 1
            closed = False
            while j < n:
                ch = text[j]
                if ch == '\\':
                    j += 2
                    continue
                if len(q) == 1 and ch == '\n':
                    closed = True
                    break
                if text.startswith(q, j):
                    j += len(q)
                    closed = True
                    break
                j += 1
            if not closed or j > n:
                return stack
            i = j
            continue
        if c in '([{':
            stack.append([c, i, []])
        elif c in ')]}':
            if stack:
                stack.pop()
        elif c == ',' and stack:
            stack[-1][2].append(i)
        i += 1
    return stack


def _classify_arg(seg):
    s = seg.strip()
    if s.startswith('**'):
        return ('dstar', None)
    if s.startswith('*'):
        return ('star', None)
    m = re.match(r'^([A-Za-z_]\w*)\s*=(?!=)', s)
    if m:
        return ('kw', m.group(1))
    return ('pos', None)


def _param_index(kinds, prior, current):
    """kinds: list of (kind, name). prior: list of classified args. current: classified arg."""
    pos_idx = [i for i, (k, _) in enumerate(kinds) if k in ('posonly', 'pos')]
    var_idx = next((i for i, (k, _) in enumerate(kinds) if k == 'var'), None)
    kw_idx = next((i for i, (k, _) in enumerate(kinds) if k == 'kw'), None)
    npos = 0
    had_kw = False
    had_star = False
    for k, _ in prior:
        if k == 'pos':
            npos += 1
        elif k == 'star':
            had_star = True
        else:
            had_kw = True
    ck, cname = current
    if ck == 'pos':
        if had_kw:
            return None
        if had_star:
            return var_idx
        if npos < len(pos_idx):
            return pos_idx[npos]
        return var_idx
    if ck == 'star':
        return var_idx
    if ck == 'dstar':
        return kw_idx
    for i, (k, n) in enumerate(kinds):
        if n == cname and k in ('pos', 'kwonly'):
            return i
    return kw_idx


def _arg_defaults(node):
    a = node.args
    pos = list(getattr(a, 'posonlyargs', [])) + list(a.args)
    out = {}
    for arg, d in zip(pos[len(pos) - len(a.defaults):], a.defaults):
        out[arg.arg] = d
    for arg, d in zip(a.kwonlyargs, a.kw_defaults):
        if d is not None:
            out[arg.arg] = d
    return out


def _ast_param_list(node, drop_first, runtime=None):
    rdef = _arg_defaults(runtime) if runtime is not None else {}
    a = node.args
    pos = list(getattr(a, 'posonlyargs', []))
    npo = len(pos)
    pos += list(a.args)
    defaults = [None] * (len(pos) - len(a.defaults)) + list(a.defaults)
    items = []

    def fmt(prefix, arg, d):
        s = prefix + arg.arg
        if arg.annotation is not None:
            try:
                s += ': ' + ast.unparse(arg.annotation)
            except Exception:
                pass
        if d is not None and isinstance(d, ast.Constant) and d.value is Ellipsis and arg.arg in rdef:
            d = rdef[arg.arg]
        if d is not None:
            try:
                s += '=' + ast.unparse(d)
            except Exception:
                pass
        return s

    for i, arg in enumerate(pos):
        items.append(('posonly' if i < npo else 'pos', arg.arg, fmt('', arg, defaults[i])))
    if a.vararg:
        items.append(('var', a.vararg.arg, fmt('*', a.vararg, None)))
    for arg, d in zip(a.kwonlyargs, a.kw_defaults):
        items.append(('kwonly', arg.arg, fmt('', arg, d)))
    if a.kwarg:
        items.append(('kw', a.kwarg.arg, fmt('**', a.kwarg, None)))
    if drop_first and items and items[0][0] in ('posonly', 'pos'):
        items = items[1:]
    return items


def _inspect_param_list(sig):
    items = []
    P = inspect.Parameter
    kmap = {P.POSITIONAL_ONLY: 'posonly', P.POSITIONAL_OR_KEYWORD: 'pos', P.VAR_POSITIONAL: 'var',
            P.KEYWORD_ONLY: 'kwonly', P.VAR_KEYWORD: 'kw'}
    for p in sig.parameters.values():
        k = kmap[p.kind]
        s = ('*' if k == 'var' else '**' if k == 'kw' else '') + p.name
        if p.annotation is not P.empty:
            s += ': ' + inspect.formatannotation(p.annotation)
        if p.default is not P.empty:
            s += '=' + repr(p.default)
        items.append((k, p.name, s))
    return items


def _is_method_node(an, node):
    s = an.scopes.get(node)
    if s is None or s.parent is None or s.parent.kind != 'class':
        return False
    return 'staticmethod' not in _deco_names(node)


def _dataclass_items(an, cls_node):
    items = []
    for c in reversed(an.class_mro(ClassVal(cls_node, an))):
        for s in c.node.body:
            if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name):
                try:
                    ann = ast.unparse(s.annotation)
                except Exception:
                    ann = ''
                if ann.startswith(('ClassVar', 'typing.ClassVar')):
                    continue
                txt = s.target.id + (': ' + ann if ann else '')
                if s.value is not None:
                    try:
                        txt += '=' + ast.unparse(s.value)
                    except Exception:
                        pass
                items = [x for x in items if x[1] != s.target.id]
                items.append(('pos', s.target.id, txt))
    return items


def _sig_entries_for_value(project, v, depth=0):
    """Return list of (sortkey, name, items, ret, doc)."""
    out = []
    if isinstance(v, FuncVal):
        an, node = v.analysis, v.node
        drop = _is_method_node(an, node)
        stub, snodes = project.stub_nodes(an, node)
        overl = [n for n in snodes if 'overload' in _deco_names(n)]
        use = overl or snodes[-1:]
        if use:
            doc = ast.get_docstring(node) or ''
            for sn in use:
                out.append(((DefMaker(project).rel(stub), sn.lineno), node.name,
                            _ast_param_list(sn, drop, node), sn.returns, ast.get_docstring(sn) or doc))
            return out
        # overloads within the same file
        sc = an.scopes.get(node)
        nodes = [node]
        if sc is not None and sc.parent is not None:
            ov = [b.data for b in sc.parent.bindings if b.kind == 'def' and b.name == node.name
                  and 'overload' in _deco_names(b.data)]
            if ov:
                nodes = ov
        for n in nodes:
            out.append(((DefMaker(project).rel(an), n.lineno), node.name, _ast_param_list(n, drop),
                        n.returns, ast.get_docstring(n) or ast.get_docstring(node) or ''))
        return out
    if isinstance(v, ClassVal):
        an, node = v.analysis, v.node
        cdoc = ast.get_docstring(node) or ''
        inits = [x for x in project.get_attr(v, '__init__') if isinstance(x, FuncVal)]
        if inits:
            for e in _sig_entries_for_value(project, inits[0], depth + 1):
                out.append((e[0], node.name, e[2], None, cdoc or e[4]))
            return out
        if an.is_dataclass(node):
            items = _dataclass_items(an, node)
        else:
            items = []
        return [((DefMaker(project).rel(an), node.lineno), node.name, items, None, cdoc)]
    if isinstance(v, (BFunc, BClass)):
        obj = v.obj if isinstance(v, BFunc) else v.t
        try:
            sig = inspect.signature(obj)
        except (TypeError, ValueError):
            return out
        ret = None
        if sig.return_annotation is not inspect.Signature.empty:
            ret = inspect.formatannotation(sig.return_annotation)
        name = getattr(obj, '__name__', None) or 'function'
        doc = inspect.getdoc(obj) or ''
        return [(('', 0), name, _inspect_param_list(sig), ret, doc)]
    if isinstance(v, InstanceVal):
        for m in project.get_attr(v, '__call__'):
            if isinstance(m, FuncVal):
                out.extend(_sig_entries_for_value(project, m, depth + 1))
    return out


def signatures(path, text, line, col, project_root=None):
    lines = text.split('\n')
    if line < 1 or line > len(lines):
        raise SithError('line out of range')
    if col < 0 or col > len(lines[line - 1]):
        raise SithError('column out of range')
    offset = sum(len(l) + 1 for l in lines[:line - 1]) + col
    stack = _open_brackets(text, offset)
    if not stack:
        return []
    call = None
    for entry in reversed(stack):
        ch, idx, commas = entry
        if ch != '(':
            continue
        pline = text.count('\n', 0, idx)  # 0-based
        if pline < line - 1:
            base_ind = len(_indent_of(lines[pline]))
            broken = False
            for k in range(pline + 1, line):
                lt = lines[k]
                if lt.strip() and len(_indent_of(lt)) <= base_ind and re.match(
                        r'\s*([A-Za-z_]\w*\s*(=[^=]|\.\w+\s*=[^=])|(def|class|if|for|while|return|import|from|with|try)\b)',
                        lt):
                    broken = True
                    break
            if broken:
                return []
        k = idx
        while k > 0 and text[k - 1] in ' \t':
            k -= 1
        if k == 0 or not (_is_ident_char(text[k - 1]) or text[k - 1] in ')]'):
            continue
        cs = _scan_expr_back(text, k)
        callee = text[cs:k].strip()
        if not callee or callee[0].isdigit():
            continue
        if keyword.iskeyword(callee) or re.search(r'\b(def|class)\s+$', text[max(0, cs - 20):cs]):
            continue
        # skip if callee is a keyword-terminated word like `if (`
        last = re.split(r'\W+', callee)[-1] if callee[-1] not in ')]' else ''
        if last and keyword.iskeyword(last):
            continue
        call = (callee, idx, commas)
        break
    if call is None:
        return []
    callee, idx, commas = call
    try:
        expr = ast.parse(callee, mode='eval').body
    except SyntaxError:
        return []
    bounds = [idx + 1] + [c + 1 for c in commas]
    segs = []
    for i, b in enumerate(bounds):
        e = commas[i] if i < len(commas) else offset
        segs.append(text[b:e])
    prior = [_classify_arg(s) for s in segs[:-1]]
    cur = segs[-1]
    if re.match(r'^\s*\w*$', cur):
        m = re.match(r'\w*\s*=(?!=)', text[offset:])
        if m:
            cur = cur + m.group(0)
    current = _classify_arg(cur)

    root = project_root or os.path.dirname(os.path.abspath(path))
    project = Project(root)
    an = Analysis(path, text, line, project)
    project.analyses[os.path.abspath(path)] = an
    cpos = an._off_to_pos(1, text, idx)
    scope = an.scope_at(line, col)
    try:
        vals = an.infer(expr, scope, (cpos[0], cpos[1]))
    except RecursionError:
        vals = []
    entries = []
    seen = set()
    for v in vals:
        try:
            es = _sig_entries_for_value(project, v)
        except RecursionError:
            es = []
        for e in es:
            k = (e[0], e[1], tuple(x[2] for x in e[2]))
            if k in seen:
                continue
            seen.add(k)
            entries.append(e)
    entries.sort(key=lambda e: e[0])
    out = []
    for key, name, items, ret, doc in entries:
        params = [x[2] for x in items]
        desc = 'def %s(%s)' % (name, ', '.join(params))
        if ret is not None:
            if not isinstance(ret, str):
                try:
                    ret = ast.unparse(ret)
                except Exception:
                    ret = None
            if ret:
                desc += ' -> ' + ret
        out.append({'name': name, 'params': params,
                    'index': _param_index([(x[0], x[1]) for x in items], prior, current),
                    'description': desc, 'docstring': doc or ''})
    return out


# ---------------------------------------------------------------------------
# Project files, references, search, names
# ---------------------------------------------------------------------------

_SKIP_DIRS = {'__pycache__', 'node_modules', 'site-packages', 'venv', 'env'}


def project_files(root):
    out = []
    root = os.path.abspath(root)
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not x.startswith('.') and x not in _SKIP_DIRS)
        for f in sorted(files):
            if f.endswith('.py'):
                out.append(os.path.join(d, f))
    return out


def _name_occurrences(text, word):
    import io
    import tokenize
    out = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.NAME and tok.string == word:
                out.append(tok.start)
        return out
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    out = []
    lines = text.split('\n')
    off = 0
    for i, l in enumerate(lines):
        for m in re.finditer(r'(?<![\w])%s(?![\w])' % re.escape(word), l):
            if not in_comment_or_string(text, off + m.start()):
                out.append((i + 1, m.start()))
        off += len(l) + 1
    return out


def _def_positions(an):
    pos = set()
    for s in an.scopes.values():
        for b in s.bindings:
            if b.kind != 'star':
                pos.add((b.line, b.col, b.name))
        if s.kind == 'class':
            for b in an.self_attrs(s.node):
                pos.add((b.line, b.col, b.name))
    return pos


def _identity(an, project, line, col, word):
    try:
        defs = navigate_core(an, project, line, col, 'goto', True, col, col + len(word), word)
    except (SithError, RecursionError):
        return set()
    except Exception:
        return set()
    return set((d['module_path'], d['line'], d['column'], d['name']) for d in defs)


def references(path, text, line, col, scope_kind='file', project_root=None):
    lines = text.split('\n')
    if line < 1 or line > len(lines):
        raise SithError('line out of range')
    line_text = lines[line - 1]
    if col < 0 or col > len(line_text):
        raise SithError('column out of range')
    w = _word_at(line_text, col)
    if w is None:
        raise SithError('cursor is not on a name')
    wstart, wend, word = w
    if word[0].isdigit() or keyword.iskeyword(word):
        raise SithError('cursor is not on a name')
    soff = sum(len(l) + 1 for l in lines[:line - 1]) + wstart
    if in_comment_or_string(text, soff):
        raise SithError('cursor is not on a name')
    root = project_root or os.path.dirname(os.path.abspath(path))
    project = Project(root)
    an = Analysis(path, text, None, project)
    apath = os.path.abspath(path)
    project.analyses[apath] = an
    dm = DefMaker(project)
    target = _identity(an, project, line, wstart, word)

    files = [apath]
    if scope_kind == 'project':
        for f in project_files(root):
            if os.path.abspath(f) != apath:
                files.append(os.path.abspath(f))
    results = {}
    for f in files:
        fan = an if f == apath else project.analysis_for(f)
        if fan is None or word not in fan.text:
            continue
        defpos = _def_positions(fan)
        fscope_target = None
        for (ln, cl) in _name_occurrences(fan.text, word):
            if f == apath and ln == line and cl == wstart:
                ok = True
            else:
                ident = _identity(fan, project, ln, cl, word)
                if target:
                    ok = bool(ident & target)
                else:
                    # unresolved symbol: match other unresolved names in the same scope
                    if f != apath or ident:
                        ok = False
                    else:
                        if fscope_target is None:
                            fscope_target = an.scope_at(line, wstart)
                        ok = fan.scope_at(ln, cl) is fscope_target
            if ok:
                rel = dm.rel(fan)
                results[(rel, ln, cl)] = {'module_path': rel, 'line': ln, 'column': cl,
                                          'is_definition': (ln, cl, word) in defpos}
    return [results[k] for k in sorted(results)]


def _searchable_bindings(an):
    out = []
    ms = an.module_scope

    def walk_scope(s, module_level):
        for b in s.bindings:
            if b.kind in ('def', 'class'):
                out.append(b)
            elif module_level and b.kind in ('assign', 'unpack'):
                out.append(b)
        for ch in s.children:
            if ch.kind == 'class':
                walk_scope(ch, False)
    walk_scope(ms, True)
    return out


def search(query, project_root=None):
    root = project_root or os.getcwd()
    project = Project(root)
    dm = DefMaker(project)
    q = query.lower()
    res = []
    for f in project_files(root):
        an = project.analysis_for(f)
        if an is None:
            continue
        for b in _searchable_bindings(an):
            nl = b.name.lower()
            if q not in nl:
                continue
            grp = 0 if nl == q else (1 if nl.startswith(q) else 2)
            try:
                d = dm._plain_binding(b)
            except Exception:
                continue
            d = dict(d)
            d.pop('docstring', None)
            res.append((grp, d['module_path'], d['line'], d['column'], d))
    res.sort(key=lambda x: x[:4])
    out = []
    seen = set()
    for r in res:
        k = (r[1], r[2], r[3], r[4]['name'])
        if k in seen:
            continue
        seen.add(k)
        out.append(r[4])
    return out


def names(path, text, all_scopes=False, project_root=None):
    root = project_root or os.path.dirname(os.path.abspath(path))
    project = Project(root)
    an = Analysis(path, text, None, project)
    project.analyses[os.path.abspath(path)] = an
    dm = DefMaker(project)
    scopes = list(an.scopes.values()) if all_scopes else [an.module_scope]
    out = []
    seen = set()
    for s in scopes:
        for b in s.bindings:
            if b.kind == 'star':
                continue
            k = (b.line, b.col, b.name)
            if k in seen:
                continue
            seen.add(k)
            try:
                d = dict(dm._plain_binding(b))
            except Exception:
                continue
            d['is_definition'] = True
            out.append(d)
    out.sort(key=lambda d: (d['line'], d['column']))
    return out


# ---------------------------------------------------------------------------
# Refactoring: rename, inline, extract-variable, extract-function, errors
# ---------------------------------------------------------------------------

def _valid_ident(name):
    return bool(name) and name.isidentifier() and not keyword.iskeyword(name)


def _rel_path(root, p):
    return os.path.relpath(os.path.abspath(p), os.path.abspath(root)).replace(os.sep, '/')


def _line_offsets(text):
    offs = [0]
    for l in text.split('\n'):
        offs.append(offs[-1] + len(l) + 1)
    return offs


def _bcol_to_char(line_text, bcol):
    try:
        return len(line_text.encode('utf-8')[:bcol].decode('utf-8'))
    except UnicodeDecodeError:
        return bcol


def _node_range(lines, node):
    """Character-based (l0, c0, l1, c1) of an AST node."""
    l0 = node.lineno
    l1 = getattr(node, 'end_lineno', None) or l0
    c0 = _bcol_to_char(lines[l0 - 1] if l0 - 1 < len(lines) else '', node.col_offset)
    ec = getattr(node, 'end_col_offset', None)
    lt = lines[l1 - 1] if l1 - 1 < len(lines) else ''
    c1 = _bcol_to_char(lt, ec) if ec is not None else len(lt)
    return l0, c0, l1, c1


def _apply_edits(text, edits):
    """edits: iterable of ((l0, c0), (l1, c1), replacement); char positions."""
    offs = _line_offsets(text)
    flat = []
    for (a, b, rep) in edits:
        flat.append((offs[a[0] - 1] + a[1], offs[b[0] - 1] + b[1], rep))
    flat.sort(key=lambda x: (x[0], x[1]), reverse=True)
    out = text
    last = None
    for s, e, rep in flat:
        if last is not None and e > last:
            continue  # overlapping edit; skip
        out = out[:s] + rep + out[e:]
        last = s
    return out


def _strict_parse(text):
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError) as e:
        raise SithError('file has syntax errors: %s' % getattr(e, 'msg', e))


def _check_cursor_name(text, line, col):
    lines = text.split('\n')
    if line < 1 or line > len(lines):
        raise SithError('line out of range')
    lt = lines[line - 1]
    if col < 0 or col > len(lt):
        raise SithError('column out of range')
    w = _word_at(lt, col)
    if w is None:
        raise SithError('cursor is not on a name')
    wstart, wend, word = w
    if word[0].isdigit() or keyword.iskeyword(word):
        raise SithError('cursor is not on a name')
    soff = sum(len(l) + 1 for l in lines[:line - 1]) + wstart
    if in_comment_or_string(text, soff):
        raise SithError('cursor is not on a name')
    return wstart, wend, word


def _stmt_tokens(an, stmt):
    import io
    import tokenize
    l0 = stmt.lineno
    l1 = getattr(stmt, 'end_lineno', None) or l0
    seg = '\n'.join(an.lines[l0 - 1:l1]) + '\n'
    c0 = _bcol_to_char(an.lines[l0 - 1], stmt.col_offset)
    toks = []
    try:
        for t in tokenize.generate_tokens(io.StringIO(seg).readline):
            if t.type not in (tokenize.NAME, tokenize.OP):
                continue
            ln, cl = t.start[0] + l0 - 1, t.start[1]
            if (ln, cl) < (l0, c0):
                continue
            toks.append((t.string, ln, cl))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    return toks


def _parse_import_tokens(an, stmt):
    """Return for Import: list of (parts[(name,ln,col)], asname_tok)
    for ImportFrom: (module_parts[(name,ln,col)], [(name_tok, asname_tok)])."""
    toks = _stmt_tokens(an, stmt)
    i = 0
    n = len(toks)
    if isinstance(stmt, ast.Import):
        while i < n and toks[i][0] != 'import':
            i += 1
        i += 1
        out = []
        while i < n:
            parts = []
            while i < n:
                parts.append(toks[i])
                i += 1
                if i < n and toks[i][0] == '.':
                    i += 1
                    continue
                break
            asn = None
            if i < n and toks[i][0] == 'as':
                asn = toks[i + 1] if i + 1 < n else None
                i += 2
            out.append((parts, asn))
            if i < n and toks[i][0] == ',':
                i += 1
            else:
                break
        return out
    while i < n and toks[i][0] != 'from':
        i += 1
    i += 1
    mparts = []
    while i < n and toks[i][0] != 'import':
        if toks[i][0] not in ('.', '...'):
            mparts.append(toks[i])
        i += 1
    i += 1
    names = []
    while i < n:
        s = toks[i][0]
        if s in ('(', ')', ','):
            i += 1
            continue
        nt = toks[i]
        i += 1
        asn = None
        if i < n and toks[i][0] == 'as':
            asn = toks[i + 1] if i + 1 < n else None
            i += 2
        names.append((nt, asn))
    return mparts, names


def _abs_from_module(an, root, stmt):
    if not stmt.level:
        return stmt.module or ''
    rel = _rel_path(root, an.path)
    pkg = rel.split('/')[:-1]
    if stmt.level > 1:
        pkg = pkg[:len(pkg) - (stmt.level - 1)] if len(pkg) >= stmt.level - 1 else []
    parts = pkg + (stmt.module.split('.') if stmt.module else [])
    return '.'.join(parts)


def _module_location(root, qual):
    base = os.path.join(os.path.abspath(root), *qual.split('.'))
    if os.path.isdir(base) and os.path.isfile(os.path.join(base, '__init__.py')):
        return base, True
    if os.path.isfile(base + '.py'):
        return base + '.py', False
    return None, False


def _module_qual_at(an, project, root, line, wstart, word):
    """If the cursor is on a module name, return its qualified name."""
    try:
        defs = navigate_core(an, project, line, wstart, 'goto', False, wstart,
                             wstart + len(word), word)
    except Exception:
        defs = []
    for d in defs:
        if d.get('type') == 'module' and d.get('name') == word:
            q = d.get('full_name') or word
            if q.split('.')[-1] == word:
                return q
    # fall back: inspect import statements directly
    for node in ast.walk(an.tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if not (node.lineno <= line <= (getattr(node, 'end_lineno', None) or node.lineno)):
            continue
        if isinstance(node, ast.Import):
            for parts, asn in _parse_import_tokens(an, node):
                for k, (nm, ln, cl) in enumerate(parts):
                    if ln == line and cl == wstart:
                        return '.'.join(p[0] for p in parts[:k + 1])
        else:
            mparts, names_ = _parse_import_tokens(an, node)
            absmod = _abs_from_module(an, root, node)
            ap = absmod.split('.') if absmod else []
            off = len(ap) - len(mparts)
            for k, (nm, ln, cl) in enumerate(mparts):
                if ln == line and cl == wstart:
                    return '.'.join(ap[:off + k + 1])
            for nt, asn in names_:
                if nt[1] == line and nt[2] == wstart:
                    q = '.'.join(ap + [nt[0]])
                    if _module_location(root, q)[0]:
                        return q
    # cursor in the module's own file, on its own name (e.g. module docstring)
    return None


def _refs_for_binding(fan, project, ln, cl, word, skip):
    target = _identity(fan, project, ln, cl, word)
    out = []
    if not target:
        return out
    for (l2, c2) in _name_occurrences(fan.text, word):
        if (l2, c2) in skip:
            continue
        if _identity(fan, project, l2, c2, word) & target:
            out.append((l2, c2))
    return out


def _module_rename_edits(root, project, qual, new_name):
    q = qual.split('.')
    old = q[-1]
    k = len(q) - 1
    edits = {}  # abs path -> {(ln, col): (len, new)}
    for f in project_files(root):
        f = os.path.abspath(f)
        fan = project.analysis_for(f)
        if fan is None or old not in fan.text:
            continue
        fe = {}
        import_pos = set()
        local_binds = []
        attr_chains = False
        for node in ast.walk(fan.tree):
            if isinstance(node, ast.Import):
                for (parts, asn), al in zip(_parse_import_tokens(fan, node), node.names):
                    names_ = [p[0] for p in parts]
                    for p in parts:
                        import_pos.add((p[1], p[2]))
                    if names_[:len(q)] == q:
                        p = parts[k]
                        fe[(p[1], p[2])] = (len(old), new_name)
                        if asn is None:
                            if k == 0:
                                local_binds.append((parts[0][1], parts[0][2]))
                            else:
                                attr_chains = True
            elif isinstance(node, ast.ImportFrom):
                mparts, names_ = _parse_import_tokens(fan, node)
                for p in mparts:
                    import_pos.add((p[1], p[2]))
                absmod = _abs_from_module(fan, root, node)
                ap = absmod.split('.') if absmod else []
                off = len(ap) - len(mparts)
                if ap[:len(q)] == q and k - off >= 0 and k - off < len(mparts):
                    p = mparts[k - off]
                    fe[(p[1], p[2])] = (len(old), new_name)
                elif ap == q[:-1]:
                    for nt, asn in names_:
                        if nt[0] == old:
                            fe[(nt[1], nt[2])] = (len(old), new_name)
                            import_pos.add((nt[1], nt[2]))
                            if asn is None:
                                local_binds.append((nt[1], nt[2]))
        for (ln, cl) in local_binds:
            for pos in _refs_for_binding(fan, project, ln, cl, old, import_pos):
                fe[pos] = (len(old), new_name)
        if attr_chains:
            for node in ast.walk(fan.tree):
                if isinstance(node, ast.Attribute) and node.attr == old:
                    chain = []
                    v = node.value
                    while isinstance(v, ast.Attribute):
                        chain.append(v.attr)
                        v = v.value
                    if isinstance(v, ast.Name):
                        chain.append(v.id)
                        if list(reversed(chain)) == q[:-1]:
                            l0, c0, l1, c1 = _node_range(fan.lines, node)
                            fe[(l1, c1 - len(old))] = (len(old), new_name)
        if fe:
            edits[f] = fe
    return edits


def _collision(an, line, col, new_name):
    scope = an.scope_at(line, col)
    first = True
    while scope is not None:
        if (first or scope.kind != 'class') and any(b.name == new_name for b in scope.bindings):
            return True
        first = False
        scope = scope.parent
    return False


def renames_map_path(rel, renames):
    for o, n in renames.items():
        if rel == o:
            return n
        if rel.startswith(o + '/'):
            return n + rel[len(o):]
    return rel


def make_diff(root, originals, new_texts, renames):
    import difflib
    chunks = []
    files = sorted(set(originals) | set(new_texts))
    done_renames = set()
    for f in files:
        old = originals.get(f, '')
        new = new_texts.get(f, old)
        orel = _rel_path(root, f)
        nrel = renames_map_path(orel, renames)
        if old == new and orel == nrel:
            continue
        if old == new:
            chunks.append('--- a/%s\n+++ b/%s\n' % (orel, nrel))
            continue
        d = difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                 'a/' + orel, 'b/' + nrel)
        s = ''
        for l in d:
            if not l.endswith('\n'):
                l += '\n\\ No newline at end of file\n'
            s += l
        chunks.append(s)
        done_renames.add(orel)
    for o, n in sorted(renames.items()):
        moved = [f for f in files if _rel_path(root, f) == o or _rel_path(root, f).startswith(o + '/')]
        if not moved:
            chunks.append('--- a/%s\n+++ b/%s\n' % (o, n))
    return ''.join(chunks)


def _cursor_setup(path, text, project_root):
    root = os.path.abspath(project_root or os.path.dirname(os.path.abspath(path)))
    project = Project(root)
    apath = os.path.abspath(path)
    an = Analysis(path, text, None, project)
    project.analyses[apath] = an
    return root, project, apath, an


def refactor_rename(path, text, line, col, new_name, project_root=None):
    if not _valid_ident(new_name):
        raise SithError('invalid identifier: %r' % new_name)
    wstart, wend, word = _check_cursor_name(text, line, col)
    root, project, apath, an = _cursor_setup(path, text, project_root)
    originals = {}
    renames = {}
    qual = _module_qual_at(an, project, root, line, wstart, word)
    loc = None
    if qual:
        loc, is_pkg = _module_location(root, qual)
    if qual and loc:
        if new_name == word:
            raise SithError('new name is the same as the old name')
        newloc = os.path.join(os.path.dirname(loc), new_name + ('' if is_pkg else '.py'))
        if os.path.exists(newloc) or (os.path.exists(os.path.join(os.path.dirname(loc), new_name))
                                      or os.path.exists(os.path.join(os.path.dirname(loc), new_name + '.py'))):
            raise SithError('module %r already exists' % new_name)
        edits = _module_rename_edits(root, project, qual, new_name)
        renames[_rel_path(root, loc)] = _rel_path(root, newloc)
    else:
        if new_name == word:
            raise SithError('new name is the same as the old name')
        refs = references(path, text, line, col, 'project', root)
        if not refs:
            raise SithError('no references found')
        edits = {}
        for r in refs:
            f = os.path.abspath(os.path.join(root, r['module_path']))
            fan = an if f == apath else project.analysis_for(f)
            if fan is None:
                continue
            ln, cl = r['line'], r['column']
            lt = fan.lines[ln - 1]
            if lt[cl:cl + len(word)] != word:
                continue
            is_attr = lt[:cl].rstrip().endswith('.')
            if r.get('is_definition') or not is_attr:
                if _collision(fan, ln, cl, new_name):
                    raise SithError('name %r already exists in scope' % new_name)
            edits.setdefault(f, {})[(ln, cl)] = (len(word), new_name)
    new_texts = {}
    for f, fe in edits.items():
        fan = an if f == apath else project.analysis_for(f)
        originals[f] = fan.text if fan is not None else _read_source(f)
        new_texts[f] = _apply_edits(originals[f], [((ln, cl), (ln, cl + n), rep)
                                                   for (ln, cl), (n, rep) in fe.items()])
    return root, originals, new_texts, renames


# -- inline ------------------------------------------------------------------

def _parent_map(tree):
    par = {}
    for node in ast.walk(tree):
        for ch in ast.iter_child_nodes(node):
            par[ch] = node
    return par


def _stmt_lists(tree):
    for node in ast.walk(tree):
        for field in ('body', 'orelse', 'finalbody', 'handlers'):
            v = getattr(node, field, None)
            if isinstance(v, list) and v and isinstance(v[0], (ast.stmt, ast.excepthandler)):
                if field == 'handlers':
                    for h in v:
                        yield h, h.body
                else:
                    yield node, v


def _delete_stmt_edit(lines, tree, stmt):
    """Return an edit that removes `stmt` (plus `pass` if block becomes empty)."""
    l0, c0, l1, c1 = _node_range(lines, stmt)
    before = lines[l0 - 1][:c0]
    after = lines[l1 - 1][c1:]
    owner_list = None
    for owner, lst in _stmt_lists(tree):
        if any(s is stmt for s in lst):
            owner_list = lst
    alone = owner_list is not None and len(owner_list) == 1 and not isinstance(owner_list, type(None))
    if not before.strip() and (not after.strip() or after.strip().startswith('#')):
        if alone and not isinstance(tree, type(None)) and owner_list is not tree.body:
            return ((l0, c0), (l1, len(lines[l1 - 1])), 'pass')
        return ((l0, 0), (l1 + 1, 0), '') if l1 < len(lines) else ((l0, 0), (l1, len(lines[l1 - 1])), '')
    # statement shares its line with others (semicolons)
    m = re.match(r'\s*;\s*', after)
    if m:
        return ((l0, c0), (l1, c1 + m.end()), '')
    m = re.search(r'\s*;\s*$', before)
    if m:
        return ((l0, m.start()), (l1, c1), '')
    if alone:
        return ((l0, c0), (l1, c1), 'pass')
    return ((l0, c0), (l1, c1), '')


def refactor_inline(path, text, line, col, project_root=None):
    wstart, wend, word = _check_cursor_name(text, line, col)
    tree = _strict_parse(text)
    root, project, apath, an = _cursor_setup(path, text, project_root)
    lines = text.split('\n')
    try:
        defs = navigate_core(an, project, line, wstart, 'goto', False, wstart, wstart + len(word), word)
    except Exception:
        defs = []
    if any(d.get('type') in ('function', 'class') and d.get('module_path') == _rel_path(root, apath)
           for d in defs):
        raise SithError('cannot inline a function/class definition')
    # locate the binding
    binding = None
    for d in defs:
        for s in an.scopes.values():
            for b in s.bindings:
                if b.name == word and b.line == d.get('line') and b.col == d.get('column'):
                    binding = b
    if binding is None:
        for s in an.scopes.values():
            for b in s.bindings:
                if b.name == word and b.line == line and b.col == wstart:
                    binding = b
    if binding is None:
        raise SithError('cannot find definition of %r' % word)
    if binding.kind in ('def', 'class'):
        raise SithError('cannot inline a function/class definition')
    stmt = binding.stmt
    ok = (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
          and isinstance(stmt.targets[0], ast.Name) and stmt.targets[0].id == word) or \
         (isinstance(stmt, ast.AnnAssign) and stmt.value is not None
          and isinstance(stmt.target, ast.Name) and stmt.target.id == word)
    if not ok:
        raise SithError('can only inline a simple assignment (name = expression)')
    # find the matching statement in the strictly-parsed tree
    tstmt = None
    for node in ast.walk(tree):
        if isinstance(node, type(stmt)) and node.lineno == stmt.lineno and node.col_offset == stmt.col_offset:
            tstmt = node
    if tstmt is None:
        raise SithError('cannot locate assignment')
    tgt = tstmt.targets[0] if isinstance(tstmt, ast.Assign) else tstmt.target
    tl0, tc0, _, _ = _node_range(lines, tgt)
    refs = references(path, text, tl0, tc0, 'file', root)
    uses = []
    for r in refs:
        if (r['line'], r['column']) == (tl0, tc0):
            continue
        if r['is_definition']:
            raise SithError('cannot inline a variable that is assigned more than once')
        uses.append((r['line'], r['column']))
    # make sure every use is a plain load of the name
    loads = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == word:
            l0, c0, _, _ = _node_range(lines, node)
            if isinstance(node.ctx, ast.Load):
                loads.add((l0, c0))
            elif (l0, c0) in uses:
                raise SithError('cannot inline a variable that is assigned more than once')
    uses = [u for u in uses if u in loads]
    if not uses:
        raise SithError('name has no references to inline')
    vl0, vc0, vl1, vc1 = _node_range(lines, tstmt.value)
    expr = _apply_edits(text, [((1, 0), (vl0, vc0), ''), ((vl1, vc1), (len(lines), len(lines[-1])), '')])
    if vl0 != vl1 or '\n' in expr:
        pass
    del_edit = _delete_stmt_edit(lines, tree, tstmt)

    def build(paren_flags):
        eds = [del_edit]
        for u, p in zip(uses, paren_flags):
            eds.append((u, (u[0], u[1] + len(word)), '(%s)' % expr if p else expr))
        return _apply_edits(text, eds)

    flags = [True] * len(uses)
    ref_text = build(flags)
    try:
        ref_dump = ast.dump(ast.parse(ref_text))
    except SyntaxError:
        ref_dump = None
    if ref_dump is not None:
        for i in range(len(uses)):
            trial = list(flags)
            trial[i] = False
            try:
                if ast.dump(ast.parse(build(trial))) == ref_dump:
                    flags = trial
            except SyntaxError:
                pass
    new = build(flags)
    return root, {apath: text}, {apath: new}, {}


# -- extract variable ----------------------------------------------------------

def _norm_sel(lines, l0, c0, l1, c1):
    if 1 <= l1 <= len(lines):
        c1 = min(c1, len(lines[l1 - 1]))
    for (l, c) in ((l0, c0), (l1, c1)):
        if l < 1 or l > len(lines) or c < 0 or c > len(lines[l - 1]):
            raise SithError('selection out of range')
    if (l1, c1) <= (l0, c0):
        raise SithError('empty selection')
    # trim whitespace
    while (l0, c0) < (l1, c1):
        if c0 >= len(lines[l0 - 1]):
            l0, c0 = l0 + 1, 0
        elif lines[l0 - 1][c0].isspace():
            c0 += 1
        else:
            break
    while (l1, c1) > (l0, c0):
        if c1 == 0:
            l1, c1 = l1 - 1, len(lines[l1 - 2])
        elif lines[l1 - 1][c1 - 1].isspace():
            c1 -= 1
        else:
            break
    return l0, c0, l1, c1


def _parse_until(s):
    m = re.match(r'^(\d+):(\d+)$', s or '')
    if not m:
        raise SithError('--until must be <line>:<col>')
    return int(m.group(1)), int(m.group(2))


def refactor_extract_variable(path, text, line, col, until, name, project_root=None):
    if not _valid_ident(name):
        raise SithError('invalid identifier: %r' % name)
    tree = _strict_parse(text)
    root = os.path.abspath(project_root or os.path.dirname(os.path.abspath(path)))
    lines = text.split('\n')
    l0, c0, l1, c1 = _norm_sel(lines, line, col, until[0], until[1])
    par = _parent_map(tree)
    target = None
    sel = (l0, c0, l1, c1)
    for _ in range(10):
        for node in ast.walk(tree):
            if isinstance(node, ast.expr) and _node_range(lines, node) == sel:
                if isinstance(getattr(node, 'ctx', None), (ast.Store, ast.Del)):
                    continue
                if isinstance(node, ast.Starred):
                    continue
                p = par.get(node)
                if isinstance(p, ast.keyword) and False:
                    continue
                if target is None:
                    target = node
        if target is not None:
            break
        # allow selection that includes enclosing parentheses
        a = lines[sel[0] - 1][sel[1]] if sel[1] < len(lines[sel[0] - 1]) else ''
        b = lines[sel[2] - 1][sel[3] - 1] if sel[3] > 0 else ''
        if a == '(' and b == ')':
            sel = _norm_sel(lines, sel[0], sel[1] + 1, sel[2], sel[3] - 1)
        else:
            break
    if target is None:
        raise SithError('selection is not a complete expression')
    # reject expressions that are bound names inside comprehensions etc. is fine
    stmt = target
    while stmt is not None and not isinstance(stmt, ast.stmt):
        stmt = par.get(stmt)
    if stmt is None:
        raise SithError('selection is not a complete expression')
    t0, tc0, t1, tc1 = _node_range(lines, target)
    seg = _apply_edits(text, [((1, 0), (t0, tc0), ''), ((t1, tc1), (len(lines), len(lines[-1])), '')])
    sline = stmt.lineno
    for d in getattr(stmt, 'decorator_list', []) or []:
        sline = min(sline, d.lineno)
    indent = _indent_of(lines[sline - 1])
    assign = '%s = %s' % (name, seg)
    try:
        ast.parse(assign)
    except SyntaxError:
        assign = '%s = (%s)' % (name, seg)
    assign = assign.replace('\n', '\n')
    new = _apply_edits(text, [((t0, tc0), (t1, tc1), name),
                              ((sline, 0), (sline, 0), indent + assign + '\n')])
    apath = os.path.abspath(path)
    return root, {apath: text}, {apath: new}, {}


# -- extract function ----------------------------------------------------------

class _NameEvents(ast.NodeVisitor):
    """Collect name loads/stores in (approximate) evaluation order."""

    def __init__(self):
        self.events = []  # (kind, name, (line, col))
        self.bad = []
        self.depth = 0

    def _ev(self, kind, node):
        self.events.append((kind, node.id, (node.lineno, node.col_offset)))

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Load):
            self._ev('load', node)
        else:
            self._ev('store', node)

    def visit_Assign(self, node):
        self.visit(node.value)
        for t in node.targets:
            self.visit(t)

    def visit_AnnAssign(self, node):
        if node.value is not None:
            self.visit(node.value)
        self.visit(node.annotation)
        self.visit(node.target)

    def visit_AugAssign(self, node):
        if isinstance(node.target, ast.Name):
            self.events.append(('load', node.target.id, (node.target.lineno, node.target.col_offset)))
        else:
            self.visit(node.target)
        self.visit(node.value)
        if isinstance(node.target, ast.Name):
            self._ev('store', node.target)

    def visit_NamedExpr(self, node):
        self.visit(node.value)
        self.visit(node.target)

    def visit_For(self, node):
        self.visit(node.iter)
        self.visit(node.target)
        for s in node.body + node.orelse:
            self.visit(s)
    visit_AsyncFor = visit_For

    def _nested(self, node, params, body_nodes):
        sub = _NameEvents()
        sub.depth = self.depth + 1
        for b in body_nodes:
            sub.visit(b)
        local = set(params) | set(n for k, n, _ in sub.events if k == 'store')
        for k, n, p in sub.events:
            if k == 'load' and n not in local:
                self.events.append(('load', n, p))
        self.bad.extend(sub.bad)

    def _argnames(self, args):
        out = [a.arg for a in args.args + args.kwonlyargs + getattr(args, 'posonlyargs', [])]
        if args.vararg:
            out.append(args.vararg.arg)
        if args.kwarg:
            out.append(args.kwarg.arg)
        return out

    def visit_FunctionDef(self, node):
        for d in node.decorator_list:
            self.visit(d)
        for d in node.args.defaults + [x for x in node.args.kw_defaults if x is not None]:
            self.visit(d)
        sub = _NameEvents()
        sub.depth = self.depth + 1
        sub.in_func = True
        self._nested(node, self._argnames(node.args), node.body)
        self.events.append(('store', node.name, (node.lineno, node.col_offset)))
    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node):
        for d in node.args.defaults + [x for x in node.args.kw_defaults if x is not None]:
            self.visit(d)
        self._nested(node, self._argnames(node.args), [node.body])

    def visit_ClassDef(self, node):
        for d in node.decorator_list + node.bases + [k.value for k in node.keywords]:
            self.visit(d)
        self._nested(node, [], node.body)
        self.events.append(('store', node.name, (node.lineno, node.col_offset)))

    def _comp(self, node, elts):
        gens = node.generators
        self.visit(gens[0].iter)
        sub = _NameEvents()
        for i, g in enumerate(gens):
            sub.visit(g.target)
            if i > 0:
                sub.visit(g.iter)
            for c in g.ifs:
                sub.visit(c)
        for e in elts:
            sub.visit(e)
        local = set(n for k, n, _ in sub.events if k == 'store')
        for k, n, p in sub.events:
            if k == 'load' and n not in local:
                self.events.append(('load', n, p))

    def visit_ListComp(self, node):
        self._comp(node, [node.elt])
    visit_SetComp = visit_ListComp
    visit_GeneratorExp = visit_ListComp

    def visit_DictComp(self, node):
        self._comp(node, [node.key, node.value])

    def visit_Global(self, node):
        self.bad.append('global')
    visit_Nonlocal = visit_Global

    def visit_Return(self, node):
        if self.depth == 0:
            self.bad.append('return')
        self.generic_visit(node)

    def visit_Yield(self, node):
        if self.depth == 0:
            self.bad.append('yield')
        self.generic_visit(node)
    visit_YieldFrom = visit_Yield

    def visit_Import(self, node):
        for al in node.names:
            nm = al.asname or al.name.split('.')[0]
            self.events.append(('store', nm, (node.lineno, node.col_offset)))
    visit_ImportFrom = visit_Import

    def visit_ExceptHandler(self, node):
        if node.type is not None:
            self.visit(node.type)
        if node.name:
            self.events.append(('store', node.name, (node.lineno, node.col_offset)))
        for s in node.body:
            self.visit(s)


def _loops_ok(stmts):
    """break/continue in the selection must be inside a loop that is also selected."""
    def walk(n, in_loop):
        if isinstance(n, (ast.Break, ast.Continue)) and not in_loop:
            return False
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            return True
        for ch in ast.iter_child_nodes(n):
            loop = in_loop or (isinstance(n, (ast.For, ast.AsyncFor, ast.While)) and
                               ch in n.body)
            if not walk(ch, loop):
                return False
        return True
    return all(walk(s, False) for s in stmts)


def _stmt_start_line(s):
    ln = s.lineno
    for d in getattr(s, 'decorator_list', []) or []:
        ln = min(ln, d.lineno)
    return ln


def refactor_extract_function(path, text, line, col, until, name, project_root=None):
    if not _valid_ident(name):
        raise SithError('invalid identifier: %r' % name)
    tree = _strict_parse(text)
    root = os.path.abspath(project_root or os.path.dirname(os.path.abspath(path)))
    lines = text.split('\n')
    ul, uc = until
    if 1 <= ul <= len(lines):
        uc = min(uc, len(lines[ul - 1]))
    for (l, c) in ((line, col), (ul, uc)):
        if l < 1 or l > len(lines) or c < 0 or c > len(lines[l - 1]):
            raise SithError('selection out of range')
    if (ul, uc) <= (line, col):
        raise SithError('empty selection')
    if uc == 0 and ul > line:
        ul -= 1
        uc = len(lines[ul - 1])
    if lines[line - 1][:col].strip() or (lines[ul - 1][uc:].strip() and
                                         not lines[ul - 1][uc:].strip().startswith('#')):
        raise SithError('selection must span complete statements')
    sl0, sl1 = line, ul
    # find stmt list containing the selected statements
    best = None
    for owner, lst in _stmt_lists(tree):
        if isinstance(lst[0], ast.excepthandler):
            continue
        sel = [s for s in lst if _stmt_start_line(s) >= sl0 and (s.end_lineno or s.lineno) <= sl1]
        if not sel:
            continue
        if best is None or _stmt_start_line(sel[0]) < _stmt_start_line(best[2][0]) or \
                (_stmt_start_line(sel[0]) == _stmt_start_line(best[2][0]) and
                 sel[-1].end_lineno > best[2][-1].end_lineno):
            best = (owner, lst, sel)
    if best is None:
        raise SithError('selection must span complete statements')
    owner, lst, sel = best
    idx = [i for i, s in enumerate(lst) if s in sel]
    if idx != list(range(idx[0], idx[-1] + 1)):
        raise SithError('selection must span complete statements')
    # every code line in the selection must belong to the selected statements
    covered = set()
    for s in sel:
        covered.update(range(_stmt_start_line(s), s.end_lineno + 1))
    import io
    import tokenize
    code_lines = set()
    try:
        for t in tokenize.generate_tokens(io.StringIO(text).readline):
            if t.type in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
                          tokenize.DEDENT, tokenize.ENDMARKER):
                continue
            for ln in range(t.start[0], t.end[0] + 1):
                code_lines.add(ln)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    for ln in range(sl0, sl1 + 1):
        if ln in code_lines and ln not in covered:
            raise SithError('selection must span complete statements')
    # same-line neighbours (semicolons)
    first, last = sel[0], sel[-1]
    f0 = _stmt_start_line(first)
    fl, fc, _, _ = _node_range(lines, first)
    _, _, ll, lc = _node_range(lines, last)
    if lines[f0 - 1][:_bcol_to_char(lines[f0 - 1], first.col_offset)].strip() or \
            (lines[ll - 1][lc:].strip() and not lines[ll - 1][lc:].strip().startswith('#')):
        raise SithError('selection must span complete statements')
    ev = _NameEvents()
    for s in sel:
        ev.visit(s)
    if ev.bad:
        raise SithError('cannot extract code containing %s' % ev.bad[0])
    if not _loops_ok(sel):
        raise SithError('cannot extract break/continue outside of a selected loop')
    # enclosing function/class
    par = _parent_map(tree)
    encl = None
    n = first
    while n in par:
        n = par[n]
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            encl = n
            break
        if isinstance(n, ast.ClassDef) and encl is None:
            encl = n
            break
    sel_start, sel_end = f0, last.end_lineno
    # locals of the enclosing scope
    if isinstance(encl, (ast.FunctionDef, ast.AsyncFunctionDef)):
        scope_node = encl
        cand = set(_NameEvents()._argnames(encl.args))
        sub = _NameEvents()
        for s in encl.body:
            sub.visit(s)
        outside_store = set(_NameEvents()._argnames(encl.args))
        for k, nm, p in sub.events:
            if k == 'store':
                cand.add(nm)
                if not (sel_start <= p[0] <= sel_end):
                    outside_store.add(nm)
        after_nodes = encl.body
    else:
        scope_node = encl if encl is not None else tree
        sub = _NameEvents()
        for s in scope_node.body:
            sub.visit(s)
        cand = set()
        outside_store = set()
        varkinds = set()
        for node in ast.walk(scope_node):
            pass
        for k, nm, p in sub.events:
            if k == 'store':
                cand.add(nm)
                if not (sel_start <= p[0] <= sel_end):
                    outside_store.add(nm)
        # only variables (not functions/classes/imports) become parameters at module level
        nonvars = set()
        for s in ast.walk(scope_node):
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and s is not scope_node:
                nonvars.add(s.name)
            elif isinstance(s, (ast.Import, ast.ImportFrom)):
                for al in s.names:
                    nonvars.add(al.asname or al.name.split('.')[0])
        varstores = set()
        for k, nm, p in sub.events:
            if k == 'store' and not (sel_start <= p[0] <= sel_end):
                varstores.add((nm, p))
        defpos = set()
        for s in ast.walk(scope_node):
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Import,
                              ast.ImportFrom)):
                for al in getattr(s, 'names', []) or [None]:
                    defpos.add(((al.asname or al.name.split('.')[0]) if al else s.name,
                                (s.lineno, s.col_offset)))
        outside_store = set(nm for nm, p in varstores if (nm, p) not in defpos)
        after_nodes = scope_node.body
    params = []
    first_pos = {}
    stored = []
    seen_store = set()
    for k, nm, p in ev.events:
        if nm not in first_pos or p < first_pos[nm]:
            first_pos[nm] = p
        if k == 'load' and nm not in seen_store and nm in outside_store and nm not in params:
            params.append(nm)
        if k == 'store':
            seen_store.add(nm)
            if nm not in stored:
                stored.append(nm)
    params.sort(key=lambda nm: first_pos[nm])
    # names used after the selection
    used_after = set()
    for s in after_nodes:
        for node in ast.walk(s):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.lineno > sel_end:
                used_after.add(node.id)
    # also: loops enclosing the selection may re-read values on the next iteration
    n = first
    while n in par and n is not scope_node:
        n = par[n]
        if isinstance(n, (ast.For, ast.AsyncFor, ast.While)):
            for node in ast.walk(n):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and \
                        node.lineno < sel_start:
                    used_after.add(node.id)
    stored_first = {}
    for k, nm, p in ev.events:
        if k == 'store' and nm not in stored_first:
            stored_first[nm] = p
    rets = [nm for nm in stored if nm in used_after]
    rets.sort(key=lambda nm: stored_first[nm])
    # indentation
    unit = '    '
    for l in lines:
        ind = _indent_of(l)
        if ind and l.strip():
            unit = ind
            break
    base_indent = _indent_of(lines[f0 - 1])
    if encl is not None:
        ins_line = _stmt_start_line(encl)
        def_indent = _indent_of(lines[ins_line - 1])
    else:
        ins_line = f0
        def_indent = base_indent
    body_indent = def_indent + unit
    body = []
    for ln in range(f0, sel_end + 1):
        l = lines[ln - 1]
        if not l.strip():
            body.append('')
        elif l.startswith(base_indent):
            body.append(body_indent + l[len(base_indent):])
        else:
            body.append(body_indent + l.lstrip())
    if rets:
        body.append(body_indent + 'return ' + ', '.join(rets))
    is_async = any(isinstance(x, (ast.Await, ast.AsyncFor, ast.AsyncWith))
                   for s in sel for x in ast.walk(s))
    func = [def_indent + ('async def ' if is_async else 'def ') + name + '(' + ', '.join(params) + '):'] + body
    if encl is not None and not def_indent:
        func += ['', '']
    else:
        func += ['']
    call = name + '(' + ', '.join(params) + ')'
    if is_async:
        call = 'await ' + call
    if rets:
        call = ', '.join(rets) + ' = ' + call
    call_line = base_indent + call
    # trailing comment on last selected line kept? (it is part of the moved body)
    new_lines = lines[:ins_line - 1] + func + lines[ins_line - 1:f0 - 1] + [call_line] + lines[sel_end:]
    new = '\n'.join(new_lines)
    apath = os.path.abspath(path)
    return root, {apath: text}, {apath: new}, {}


# -- errors ----------------------------------------------------------------------

def syntax_errors(path, text):
    import warnings
    lines = text.split('\n')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            compile(text, path, 'exec', dont_inherit=True)
        return []
    except (SyntaxError, ValueError) as e:
        if not isinstance(e, SyntaxError):
            return [{'line': 1, 'column': 0, 'until_line': 1, 'until_column': 0, 'message': str(e)}]
        msg = e.msg or 'invalid syntax'
        ln = e.lineno or 1
        ln = max(1, ln)
        off = e.offset or 1
        col = max(0, off - 1)
        lt = lines[ln - 1] if ln - 1 < len(lines) else ''
        if ln > len(lines):
            ln = len(lines)
            lt = lines[-1]
            col = len(lt)
        col = min(col, len(lt))
        el = getattr(e, 'end_lineno', None)
        eo = getattr(e, 'end_offset', None)
        if el and eo and (el, eo - 1) >= (ln, col) and el <= len(lines):
            ul, uc = el, max(0, eo - 1)
            uc = min(uc, len(lines[ul - 1]))
            if (ul, uc) == (ln, col) and col < len(lt):
                uc = col + 1
        else:
            ul = ln
            if col < len(lt) and _is_ident_char(lt[col]):
                uc = col
                while uc < len(lt) and _is_ident_char(lt[uc]):
                    uc += 1
            else:
                uc = min(len(lt), col + 1)
        return [{'line': ln, 'column': col, 'until_line': ul, 'until_column': uc, 'message': msg}]


# ---------------------------------------------------------------------------
# Scope context
# ---------------------------------------------------------------------------

def scope_context(path, text, line, col, project_root=None):
    lines = text.split('\n')
    if line < 1 or line > len(lines):
        raise SithError('line out of range')
    if col < 0 or col > len(lines[line - 1]):
        raise SithError('column out of range')
    project = Project(project_root or os.path.dirname(os.path.abspath(path)))
    an = Analysis(path, text, line, project)
    project.analyses[os.path.abspath(path)] = an
    scope = an.scope_at(line, col)
    out = []
    while scope is not None and scope.kind != 'module':
        node = scope.node
        ln, cl = an.def_name_pos(node)
        out.append({'name': node.name,
                    'type': 'class' if isinstance(node, ast.ClassDef) else 'function',
                    'line': ln, 'column': cl})
        scope = scope.parent
    out.reverse()
    return out


# ---------------------------------------------------------------------------
# Python environments
# ---------------------------------------------------------------------------

_PROBE = ('import sys, json, platform\n'
          'print(json.dumps({"version": platform.python_version(), '
          '"prefix": sys.prefix, '
          '"is_virtualenv": bool(hasattr(sys, "real_prefix") or '
          'getattr(sys, "base_prefix", sys.prefix) != sys.prefix), '
          '"sys_path": [p for p in sys.path if p]}))\n')


def _venv_python(d):
    for rel in (('bin', 'python'), ('bin', 'python3'), ('Scripts', 'python.exe')):
        p = os.path.join(d, *rel)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def _pyvenv_version(exe):
    d = os.path.dirname(os.path.dirname(exe))
    cfg = os.path.join(d, 'pyvenv.cfg')
    try:
        with open(cfg) as fh:
            for ln in fh:
                k, _, v = ln.partition('=')
                if k.strip() in ('version', 'version_info'):
                    return v.strip()
    except OSError:
        pass
    return None


_PROBE_CACHE = {}


def probe_python(exe):
    """Run an executable and return its environment info dict, or None."""
    import subprocess
    exe = os.path.abspath(exe)
    if exe in _PROBE_CACHE:
        return _PROBE_CACHE[exe]
    info = None
    if os.path.isfile(exe) and os.access(exe, os.X_OK):
        try:
            r = subprocess.run([exe, '-c', _PROBE], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               stdin=subprocess.DEVNULL, timeout=15)
            if r.returncode == 0:
                lines = [l for l in r.stdout.decode('utf-8', 'replace').splitlines() if l.strip()]
                if lines:
                    d = json.loads(lines[-1])
                    if isinstance(d, dict) and isinstance(d.get('version'), str):
                        info = d
        except Exception:
            info = None
        if info is None:
            v = _pyvenv_version(exe)
            if v:
                d = os.path.dirname(os.path.dirname(exe))
                info = {'version': v, 'prefix': d, 'is_virtualenv': True, 'sys_path': []}
    if info is not None:
        info = dict(info)
        info['executable'] = exe
    _PROBE_CACHE[exe] = info
    return info


def _version_key(v):
    parts = re.findall(r'\d+', v or '')
    return tuple(int(x) for x in parts[:3])


def _sort_envs(envs):
    envs = sorted(envs, key=lambda e: e['executable'])
    envs.sort(key=lambda e: _version_key(e['version']), reverse=True)
    return envs


def _env_entry(info):
    return {'executable': info['executable'], 'version': info['version'],
            'is_virtualenv': bool(info.get('is_virtualenv'))}


def _dedupe_envs(cands):
    seen = set()
    out = []
    for exe in cands:
        if not exe:
            continue
        exe = os.path.abspath(exe)
        try:
            real = os.path.realpath(exe)
        except OSError:
            real = exe
        if real in seen:
            continue
        info = probe_python(exe)
        if info is None:
            continue
        seen.add(real)
        out.append(info)
    return out


def virtualenv_candidates(path=None, project_root=None):
    cands = []
    if path:
        base = os.path.abspath(os.path.expanduser(path))
        if not os.path.isdir(base):
            raise SithError('directory not found: %s' % path)
        try:
            entries = sorted(os.listdir(base))
        except OSError:
            entries = []
        for e in entries:
            d = os.path.join(base, e)
            if os.path.isdir(d):
                exe = _venv_python(d)
                if exe:
                    cands.append(exe)
    home = os.path.expanduser('~/.virtualenvs')
    if os.path.isdir(home):
        try:
            entries = sorted(os.listdir(home))
        except OSError:
            entries = []
        for e in entries:
            d = os.path.join(home, e)
            if os.path.isdir(d):
                exe = _venv_python(d)
                if exe:
                    cands.append(exe)
    roots = [os.getcwd()]
    if project_root:
        roots.append(os.path.abspath(project_root))
    for r in roots:
        for n in ('.venv', 'venv'):
            d = os.path.join(r, n)
            if os.path.isdir(d):
                exe = _venv_python(d)
                if exe:
                    cands.append(exe)
    return cands


def find_virtualenvs(path=None, project_root=None):
    infos = _dedupe_envs(virtualenv_candidates(path, project_root))
    return _sort_envs([_env_entry(i) for i in infos if i.get('is_virtualenv')])


def list_environments(project_root=None):
    import shutil
    cands = []
    seen_dirs = set()
    pat = re.compile(r'^python(\d+(\.\d+)?)?$')
    for d in (os.environ.get('PATH') or '').split(os.pathsep) + \
            ['/usr/bin', '/usr/local/bin', '/opt/homebrew/bin', '/opt/local/bin']:
        if not d:
            continue
        d = os.path.abspath(d)
        if d in seen_dirs:
            continue
        seen_dirs.add(d)
        try:
            entries = sorted(os.listdir(d))
        except OSError:
            continue
        for e in entries:
            if pat.match(e):
                full = os.path.join(d, e)
                if os.path.isfile(full) and os.access(full, os.X_OK):
                    cands.append(full)
    if sys.executable:
        cands.append(sys.executable)
    w = shutil.which('python3')
    if w:
        cands.append(w)
    try:
        cands.extend(virtualenv_candidates(None, project_root))
    except SithError:
        pass
    infos = _dedupe_envs(cands)
    return _sort_envs([_env_entry(i) for i in infos])


def _resolve_executable(exe):
    import shutil
    if os.sep in exe or (os.altsep and os.altsep in exe) or os.path.exists(exe):
        p = os.path.abspath(os.path.expanduser(exe))
        if os.path.isdir(p):
            v = _venv_python(p)
            if v:
                return v
        return p
    w = shutil.which(exe)
    return os.path.abspath(w) if w else None


def environment_info(exe=None):
    if not exe:
        exe = CFG.get('environment_path') or 'python3'
    path = _resolve_executable(exe)
    if path is None or not os.path.isfile(path):
        raise SithError('python executable not found: %s' % exe)
    info = probe_python(path)
    if info is None:
        raise SithError('not a valid python executable: %s' % exe)
    out = _env_entry(info)
    out['prefix'] = info.get('prefix') or ''
    out['sys_path'] = [p for p in info.get('sys_path') or [] if isinstance(p, str)]
    return out


# ---------------------------------------------------------------------------
# Project configuration
# ---------------------------------------------------------------------------

CONFIG_DEFAULTS = {'environment_path': '', 'sys_path': [], 'added_sys_path': [], 'smart_sys_path': True}


def _config_path(root):
    return os.path.join(os.path.abspath(root), '.sith', 'project.json')


def read_project_config(root):
    p = _config_path(root)
    if not os.path.isfile(p):
        return None
    try:
        with open(p, 'rb') as fh:
            data = json.loads(fh.read().decode('utf-8'))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _str_list(v):
    if isinstance(v, str):
        return [x for x in v.split(',') if x]
    if isinstance(v, list):
        return [x for x in v if isinstance(x, str) and x]
    return []


def apply_project_config(root, cli_settings):
    """Load .sith/project.json from root (if any) into CFG, then apply CLI settings."""
    settings = dict(DEFAULT_SETTINGS)
    CFG['sys_path'] = []
    CFG['added_sys_path'] = []
    CFG['environment_path'] = ''
    CFG['config_root'] = os.path.abspath(root) if root else None
    cfg = read_project_config(root) if root else None
    if cfg:
        CFG['sys_path'] = _str_list(cfg.get('sys_path'))
        CFG['added_sys_path'] = _str_list(cfg.get('added_sys_path'))
        env = cfg.get('environment_path')
        CFG['environment_path'] = env if isinstance(env, str) else ''
        if isinstance(cfg.get('smart_sys_path'), bool):
            settings['smart_sys_path'] = cfg['smart_sys_path']
        extra = cfg.get('settings')
        if isinstance(extra, dict):
            for k, v in extra.items():
                if k in DEFAULT_SETTINGS and isinstance(v, bool):
                    settings[k] = v
    settings.update(cli_settings)
    CFG['settings'] = settings


def project_init(argv):
    d = None
    updates = {}
    valued = {'--environment': 'environment_path', '--sys-path': 'sys_path',
              '--added-sys-path': 'added_sys_path'}
    i = 0
    while i < len(argv):
        a = argv[i]
        key = val = None
        if a in valued:
            if i + 1 >= len(argv):
                raise SithError('missing value for %s' % a)
            key, val = valued[a], argv[i + 1]
            i += 1
        elif '=' in a and a.split('=', 1)[0] in valued:
            k, val = a.split('=', 1)
            key = valued[k]
        elif a == '--smart-sys-path' or a == '--no-smart-sys-path':
            updates['smart_sys_path'] = a == '--smart-sys-path'
        elif a.startswith('--'):
            raise SithError('unknown option: %s' % a)
        elif d is None:
            d = a
        else:
            raise SithError('usage: python sith.py project init [<dir>] [--environment EXE] '
                            '[--sys-path P[,P...]] [--added-sys-path P[,P...]]')
        if key is not None:
            updates[key] = _str_list(val) if key != 'environment_path' else val
        i += 1
    d = d or '.'
    if not os.path.isdir(d):
        raise SithError('directory not found: %s' % d)
    cfg = dict(CONFIG_DEFAULTS)
    cfg['sys_path'] = []
    cfg['added_sys_path'] = []
    p = _config_path(d)
    if os.path.exists(p):
        old = read_project_config(d)
        if old is None:
            raise SithError('invalid project configuration: %s' % p)
        cfg.update(old)
    cfg.update(updates)
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w') as fh:
            json.dump(cfg, fh, indent=2)
            fh.write('\n')
    except OSError as e:
        raise SithError('cannot write project configuration: %s' % e)
    return _emit(cfg)


def env_main(argv, project_root):
    if not argv:
        raise SithError(ENV_USAGE)
    sub = argv[0]
    rest = argv[1:]
    if sub == 'list':
        if rest:
            raise SithError(ENV_USAGE)
        return _emit({'environments': list_environments(project_root)})
    if sub == 'find-virtualenvs':
        path = None
        i = 0
        while i < len(rest):
            a = rest[i]
            if a == '--path':
                if i + 1 >= len(rest):
                    raise SithError('missing value for --path')
                path = rest[i + 1]
                i += 1
            elif a.startswith('--path='):
                path = a.split('=', 1)[1]
            else:
                raise SithError(ENV_USAGE)
            i += 1
        return _emit({'environments': find_virtualenvs(path, project_root)})
    if sub == 'info':
        if len(rest) > 1 or (rest and rest[0].startswith('--')):
            raise SithError(ENV_USAGE)
        return _emit(environment_info(rest[0] if rest else None))
    raise SithError(ENV_USAGE)


ENV_USAGE = ('usage: python sith.py env list\n'
             '       python sith.py env find-virtualenvs [--path DIR]\n'
             '       python sith.py env info [EXECUTABLE]')


def _parse_bool(v):
    lv = v.strip().lower()
    if lv == 'true':
        return True
    if lv == 'false':
        return False
    raise SithError('invalid boolean value: %r' % v)


def load_namespaces(path):
    try:
        with open(path, 'rb') as fh:
            data = json.loads(fh.read().decode('utf-8'))
    except OSError as e:
        raise SithError('cannot read namespaces file: %s' % e)
    except (ValueError, UnicodeDecodeError) as e:
        raise SithError('invalid namespaces file: %s' % e)
    if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
        raise SithError('namespaces file must contain a JSON array of objects')
    for ns in data:
        for k, v in ns.items():
            if not isinstance(v, dict):
                raise SithError('namespace entry %r must be an object' % k)
    return data


def entry(argv):
    """Strip global flags (--setting, --interpreter, --namespaces) and dispatch."""
    settings = {}
    interpreter = False
    ns_path = None
    rest = []
    i = 0
    args = list(argv)
    while i < len(args):
        a = args[i]
        if a == '--setting' or a.startswith('--setting='):
            if a == '--setting':
                if i + 1 >= len(args):
                    raise SithError('missing value for --setting')
                kv = args[i + 1]
                i += 1
            else:
                kv = a.split('=', 1)[1]
            if '=' not in kv:
                raise SithError('invalid setting (expected key=value): %s' % kv)
            k, v = kv.split('=', 1)
            k = k.strip()
            if k not in DEFAULT_SETTINGS:
                raise SithError('unknown setting: %s' % k)
            settings[k] = _parse_bool(v)
        elif a == '--interpreter':
            interpreter = True
        elif a == '--namespaces' or a.startswith('--namespaces='):
            if a == '--namespaces':
                if i + 1 >= len(args):
                    raise SithError('missing value for --namespaces')
                ns_path = args[i + 1]
                i += 1
            else:
                ns_path = a.split('=', 1)[1]
        else:
            rest.append(a)
        i += 1
    CFG['cli_settings'] = settings
    CFG['settings'] = dict(DEFAULT_SETTINGS, **settings)
    if ns_path is not None and not interpreter:
        raise SithError('--namespaces requires --interpreter')
    cmd = rest[0] if rest else None
    if ns_path is not None:
        CFG['namespaces'] = load_namespaces(ns_path)
    if cmd in ('env', 'project'):
        sub = rest[1:]
        project_root = None
        cleaned = []
        j = 0
        while j < len(sub):
            if sub[j] == '--project':
                if j + 1 >= len(sub):
                    raise SithError('missing value for --project')
                project_root = sub[j + 1]
                j += 1
            elif sub[j].startswith('--project='):
                project_root = sub[j].split('=', 1)[1]
            else:
                cleaned.append(sub[j])
            j += 1
        if project_root is not None and not os.path.isdir(project_root):
            raise SithError('project directory not found: %s' % project_root)
        if cmd == 'project':
            if not cleaned or cleaned[0] != 'init':
                raise SithError('usage: python sith.py project init [<dir>] [--environment EXE] '
                                '[--sys-path P[,P...]] [--added-sys-path P[,P...]]')
            return project_init(cleaned[1:])
        apply_project_config(project_root or os.getcwd(), settings)
        return env_main(cleaned, project_root)
    return main(rest)


def setup_for(path, project_root):
    """Load project config for a file-based command."""
    root = project_root or (os.path.dirname(os.path.abspath(path)) if path else os.getcwd())
    apply_project_config(root, CFG.get('cli_settings') or {})


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

USAGE = ('usage: python sith.py complete <file> <line> <col> [--fuzzy] [--project DIR]\n'
         '       python sith.py infer <file> <line> <col> [--project DIR]\n'
         '       python sith.py goto <file> <line> <col> [--follow-imports] [--project DIR]\n'
         '       python sith.py signatures <file> <line> <col> [--project DIR]\n'
         '       python sith.py references <file> <line> <col> [--scope file|project] [--project DIR]\n'
         '       python sith.py search <query> [--project DIR]\n'
         '       python sith.py names <file> [--all-scopes] [--project DIR]\n'
         '       python sith.py context <file> <line> <col> [--project DIR]\n'
         '       python sith.py env list|find-virtualenvs [--path DIR]|info [EXE]\n'
         '       python sith.py project init [<dir>] [--environment EXE] [--sys-path P,...] '
         '[--added-sys-path P,...]\n'
         '  analysis commands accept --interpreter [--namespaces FILE]; '
         'all commands accept --setting key=value')


def _read_source(path):
    if not os.path.isfile(path):
        raise SithError('file not found or not a regular file: %s' % path)
    try:
        with open(path, 'rb') as fh:
            raw = fh.read()
    except OSError as e:
        raise SithError('cannot read file: %s' % e)
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        raise SithError('file is not valid UTF-8: %s' % path)
    if text.startswith('\ufeff'):
        text = text[1:]
    return text.replace('\r\n', '\n')


def main(argv):
    args = list(argv)
    if args and args[0] in _REFACTOR_CMDS:
        return refactor_main(args)
    fuzzy = False
    follow = False
    project_root = None
    scope_kind = None
    all_scopes = False
    rest = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == '--fuzzy':
            fuzzy = True
        elif a == '--follow-imports':
            follow = True
        elif a == '--project':
            if i + 1 >= len(args):
                raise SithError(USAGE)
            project_root = args[i + 1]
            i += 1
        elif a.startswith('--project='):
            project_root = a.split('=', 1)[1]
        elif a == '--all-scopes':
            all_scopes = True
        elif a == '--scope':
            if i + 1 >= len(args):
                raise SithError(USAGE)
            scope_kind = args[i + 1]
            i += 1
        elif a.startswith('--scope='):
            scope_kind = a.split('=', 1)[1]
        else:
            rest.append(a)
        i += 1
    args = rest
    if not args:
        raise SithError(USAGE)
    cmd = args[0]
    if fuzzy and cmd != 'complete':
        raise SithError(USAGE)
    if follow and cmd != 'goto':
        raise SithError(USAGE)
    if (scope_kind is not None) != (cmd == 'references') and scope_kind is not None:
        raise SithError(USAGE)
    if all_scopes and cmd != 'names':
        raise SithError(USAGE)
    if scope_kind is not None and scope_kind not in ('file', 'project'):
        raise SithError('invalid scope: %s (expected file or project)' % scope_kind)
    if project_root is not None and not os.path.isdir(project_root):
        raise SithError('project directory not found: %s' % project_root)
    if cmd == 'search':
        if len(args) != 2:
            raise SithError(USAGE)
        setup_for(None, project_root)
        return _emit({'definitions': search(args[1], project_root)})
    if cmd == 'names':
        if len(args) != 2:
            raise SithError(USAGE)
        text = _read_source(args[1])
        setup_for(args[1], project_root)
        return _emit({'names': names(args[1], text, all_scopes, project_root)})
    if len(args) != 4 or cmd not in ('complete', 'infer', 'goto', 'signatures', 'references', 'context'):
        raise SithError(USAGE)
    cmd, path, line_s, col_s = args
    try:
        line = int(line_s)
        col = int(col_s)
    except ValueError:
        raise SithError('line and col must be integers')
    text = _read_source(path)
    setup_for(path, project_root)
    if cmd == 'context':
        return _emit({'context': scope_context(path, text, line, col, project_root)})
    if cmd == 'complete':
        comps = complete(path, text, line, col, fuzzy, project_root)
        out = {'completions': comps}
    elif cmd == 'signatures':
        out = {'signatures': signatures(path, text, line, col, project_root)}
    elif cmd == 'references':
        out = {'references': references(path, text, line, col, scope_kind or 'file', project_root)}
    else:
        out = {'definitions': navigate(path, text, line, col, cmd, project_root, follow)}
    return _emit(out)


_REFACTOR_CMDS = ('rename', 'inline', 'extract-variable', 'extract-function', 'errors')

REFACTOR_USAGE = (
    'usage: python sith.py rename <file> <line> <col> --new-name NAME [--diff] [--project DIR]\n'
    '       python sith.py inline <file> <line> <col> [--diff] [--project DIR]\n'
    '       python sith.py extract-variable <file> <line> <col> --until L:C --name NAME [--diff] [--project DIR]\n'
    '       python sith.py extract-function <file> <line> <col> --until L:C --name NAME [--diff] [--project DIR]\n'
    '       python sith.py errors <file>')


def refactor_main(argv):
    cmd = argv[0]
    opts = {}
    diff = False
    rest = []
    valued = {'--new-name': 'new_name', '--until': 'until', '--name': 'name', '--project': 'project'}
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == '--diff':
            diff = True
        elif a in valued:
            if i + 1 >= len(argv):
                raise SithError('missing value for %s' % a)
            opts[valued[a]] = argv[i + 1]
            i += 1
        elif '=' in a and a.split('=', 1)[0] in valued:
            k, v = a.split('=', 1)
            opts[valued[k]] = v
        elif a.startswith('--'):
            raise SithError('unknown option: %s\n%s' % (a, REFACTOR_USAGE))
        else:
            rest.append(a)
        i += 1
    allowed = {'rename': {'new_name', 'project'}, 'inline': {'project'},
               'extract-variable': {'until', 'name', 'project'},
               'extract-function': {'until', 'name', 'project'}, 'errors': set()}[cmd]
    for k in opts:
        if k not in allowed:
            raise SithError(REFACTOR_USAGE)
    project_root = opts.get('project')
    if project_root is not None and not os.path.isdir(project_root):
        raise SithError('project directory not found: %s' % project_root)
    if cmd == 'errors':
        if len(rest) != 1 or diff:
            raise SithError(REFACTOR_USAGE)
        text = _read_source(rest[0])
        setup_for(rest[0], project_root)
        return _emit({'errors': syntax_errors(rest[0], text)})
    if len(rest) != 3:
        raise SithError(REFACTOR_USAGE)
    path, line_s, col_s = rest
    try:
        line = int(line_s)
        col = int(col_s)
    except ValueError:
        raise SithError('line and col must be integers')
    if cmd == 'rename':
        if 'new_name' not in opts:
            raise SithError('missing --new-name')
        if not _valid_ident(opts['new_name']):
            raise SithError('invalid identifier: %r' % opts['new_name'])
    if cmd.startswith('extract'):
        if 'until' not in opts or 'name' not in opts:
            raise SithError('missing --until or --name')
        if not _valid_ident(opts['name']):
            raise SithError('invalid identifier: %r' % opts['name'])
        until = _parse_until(opts['until'])
    text = _read_source(path)
    setup_for(path, project_root)
    if cmd == 'rename':
        res = refactor_rename(path, text, line, col, opts['new_name'], project_root)
    elif cmd == 'inline':
        res = refactor_inline(path, text, line, col, project_root)
    elif cmd == 'extract-variable':
        res = refactor_extract_variable(path, text, line, col, until, opts['name'], project_root)
    else:
        res = refactor_extract_function(path, text, line, col, until, opts['name'], project_root)
    root, originals, new_texts, renames = res
    if diff:
        sys.stdout.write(make_diff(root, originals, new_texts, renames))
        sys.stdout.flush()
        return 0
    changed = {}
    for f in sorted(new_texts):
        if new_texts[f] != originals.get(f):
            changed[renames_map_path(_rel_path(root, f), renames)] = new_texts[f]
    return _emit({'changed_files': changed, 'renames': renames})


def _emit(out):
    sys.stdout.write(json.dumps(out, separators=(',', ':')) + '\n')
    sys.stdout.flush()
    return 0


if __name__ == '__main__':
    sys.setrecursionlimit(5000)
    try:
        sys.exit(entry(sys.argv[1:]))
    except SithError as e:
        sys.stderr.write('error: %s\n' % e)
        sys.exit(1)
