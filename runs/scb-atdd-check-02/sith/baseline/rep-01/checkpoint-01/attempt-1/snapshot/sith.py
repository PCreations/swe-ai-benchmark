#!/usr/bin/env python3
"""sith - a small static Python code-intelligence tool (completions)."""
import ast
import builtins
import contextlib
import copy
import importlib
import inspect
import io
import json
import os
import pkgutil
import re
import sys
import types

KEYWORDS = [
    'False', 'None', 'True', 'and', 'as', 'assert', 'async', 'await',
    'break', 'class', 'continue', 'def', 'del', 'elif', 'else', 'except',
    'finally', 'for', 'from', 'global', 'if', 'import', 'in', 'is',
    'lambda', 'nonlocal', 'not', 'or', 'pass', 'raise', 'return', 'try',
    'while', 'with', 'yield',
]
KEYWORD_SET = set(KEYWORDS)

FUNC_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPE_DEF_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
COMP_NODES = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)

CLOSERS = {'(': ')', '[': ']', '{': '}'}


class Fail(Exception):
    pass


# ---------------------------------------------------------------------------
# Lexical scanning helpers
# ---------------------------------------------------------------------------

def scan(text):
    """Return (line_start_stacks, final_stack, final_quote, in_comment)."""
    starts = [()]
    stack = []
    q = None
    i = 0
    n = len(text)
    in_comment = False
    while i < n:
        c = text[i]
        if q is None:
            if c == '#':
                j = text.find('\n', i)
                if j < 0:
                    in_comment = True
                    i = n
                    break
                i = j
                continue
            if c in '\'"':
                if text.startswith(c * 3, i):
                    q = c * 3
                    i += 3
                else:
                    q = c
                    i += 1
                continue
            if c in '([{':
                stack.append(c)
            elif c in ')]}':
                if stack:
                    stack.pop()
            elif c == '\n':
                starts.append(tuple(stack))
            i += 1
        else:
            if c == '\\':
                if i + 1 < n and text[i + 1] == '\n':
                    starts.append(tuple(stack))
                i += 2
                continue
            if text.startswith(q, i):
                i += len(q)
                q = None
                continue
            if c == '\n':
                if len(q) == 1:
                    q = None
                starts.append(tuple(stack))
            i += 1
    return starts, stack, q, in_comment


def indent_of(s):
    return len(s) - len(s.lstrip())


def is_blank(s):
    t = s.strip()
    return not t or t.startswith('#')


def try_parse(src):
    try:
        return ast.parse(src), None
    except SyntaxError as e:
        return None, e
    except Exception as e:  # ValueError (null bytes), RecursionError...
        return None, e


def _stub(lines, idx):
    s = lines[idx]
    ind = s[:indent_of(s)]
    nxt = idx + 1
    while nxt < len(lines) and is_blank(lines[nxt]):
        nxt += 1
    code = s.split('#', 1)[0].rstrip()
    has_body = nxt < len(lines) and indent_of(lines[nxt]) > len(ind)
    m = re.match(r'\s*(async\s+)?(def|class)\s+(\w+)', s)
    if m:
        hdr = ind + (m.group(1) or '') + m.group(2) + ' ' + m.group(3)
        hdr += '():' if m.group(2) == 'def' else ':'
        if hdr.strip() != s.strip():
            return hdr if has_body else hdr + ' pass'
    if has_body or code.endswith(':'):
        return ind + 'if 1:'
    return ind + 'pass'


def parse_tolerant(text, cursor=None):
    tree, err = try_parse(text)
    if tree is not None:
        return tree, text.split('\n')
    lines = text.split('\n')
    if cursor is not None:
        L, core = cursor
        if 1 <= L <= len(lines):
            prev = '\n'.join(lines[:L - 1])
            _, stack, q, _ = scan((prev + '\n' if L > 1 else '') + core)
            closers = ''.join(CLOSERS[c] for c in reversed(stack))
            best = None
            for suf in ('', ':', ':pass'):
                for c in (core, core + '_'):
                    cand = c + closers + suf
                    trial = lines[:]
                    trial[L - 1] = cand
                    t, e = try_parse('\n'.join(trial))
                    if t is not None:
                        return t, trial
                    ln = getattr(e, 'lineno', None)
                    if best is None and ln is not None and ln > L:
                        best = trial
            if best is not None:
                lines = best
            else:
                lines[L - 1] = _stub(lines, L - 1)
    trimmed_once = set()
    for _ in range(600):
        src = '\n'.join(lines)
        t, e = try_parse(src)
        if t is not None:
            return t, lines
        L = getattr(e, 'lineno', None)
        if not L:
            break
        L = max(1, min(L, len(lines)))
        idx = L - 1
        starts = scan(src)[0]
        if idx < len(starts) and starts[idx]:
            j = idx
            while j > 0 and j < len(starts) and starts[j]:
                j -= 1
            ind = indent_of(lines[j])
            k = j + 1
            while k < len(lines) and k < len(starts) and starts[k] and (
                    not lines[k].strip() or indent_of(lines[k]) > ind):
                k += 1
            new = _stub(lines, j)
            for m in range(j + 1, k):
                lines[m] = ''
            if new == lines[j] and k == j + 1:
                lines[j] = ''
            else:
                lines[j] = new
            continue
        msg = getattr(e, 'msg', '') or ''
        while idx > 0 and not lines[idx].strip():
            idx -= 1
        if 'expected an indented block' in msg:
            p = L - 2 if L - 1 > idx else idx
            p = min(p, len(lines) - 1)
            while p >= 0 and is_blank(lines[p]):
                p -= 1
            if p >= 0 and lines[p].split('#', 1)[0].rstrip().endswith(':'):
                lines[p] = lines[p].split('#', 1)[0].rstrip() + ' pass'
                continue
        if 'unexpected indent' in msg or 'unindent' in msg:
            if lines[idx] == '':
                break
            lines[idx] = ''
            continue
        trimmed = re.sub(r'\.\s*\w*\s*$', '', lines[idx])
        if trimmed != lines[idx] and trimmed.strip() and idx not in trimmed_once:
            trimmed_once.add(idx)
            lines[idx] = trimmed
            continue
        new = _stub(lines, idx)
        if new == lines[idx]:
            if lines[idx] == '':
                break
            lines[idx] = ''
        else:
            lines[idx] = new
    return ast.parse(''), lines


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

class V(object):
    kind = None


class RModule(V):
    kind = 'module'

    def __init__(self, mod):
        self.mod = mod


class SModule(V):
    kind = 'module'

    def __init__(self, an, pkgdir=None):
        self.an = an
        self.pkgdir = pkgdir


class RClass(V):
    kind = 'class'

    def __init__(self, cls):
        self.cls = cls
        self.name = getattr(cls, '__name__', 'object')


class UClass(V):
    kind = 'class'

    def __init__(self, node, an):
        self.node = node
        self.an = an
        self.name = node.name


class RFunc(V):
    kind = 'function'

    def __init__(self, obj, owner_cls=None, attr=None):
        self.obj = obj
        self.owner_cls = owner_cls
        self.attr = attr


class UFunc(V):
    kind = 'function'

    def __init__(self, node, an):
        self.node = node
        self.an = an


class Inst(V):
    kind = 'instance'

    def __init__(self, cls):
        self.cls = cls
        self.name = cls.name


SAMPLES = {
    int: 1, float: 1.0, complex: 1j, bool: True, str: 'a', bytes: b'a',
    list: [], dict: {}, set: set(), frozenset: frozenset(), tuple: (),
    bytearray: bytearray(b'a'), range: range(1),
}

BUILTIN_RET = {
    'len': int, 'repr': str, 'ascii': str, 'chr': str, 'ord': int,
    'hash': int, 'id': int, 'input': str, 'format': str, 'hex': str,
    'oct': str, 'bin': str, 'isinstance': bool, 'issubclass': bool,
    'callable': bool, 'hasattr': bool, 'sorted': list, 'divmod': tuple,
    'vars': dict, 'globals': dict, 'locals': dict, 'dir': list,
    'round': int, 'all': bool, 'any': bool,
}

METHOD_RET = {
    'join': 'same', 'format': str, 'replace': 'same', 'count': int,
    'index': int, 'find': int, 'rfind': int, 'rindex': int,
    'startswith': bool, 'endswith': bool, 'encode': bytes, 'decode': str,
    'partition': tuple, 'rpartition': tuple, 'split': list, 'rsplit': list,
    'zfill': 'same', 'center': 'same', 'ljust': 'same', 'rjust': 'same',
    'strip': 'same', 'lstrip': 'same', 'rstrip': 'same', 'copy': 'same',
    'keys': None, 'items': None, 'values': None, 'union': 'same',
    'intersection': 'same', 'difference': 'same', 'format_map': str,
    'translate': 'same', 'expandtabs': 'same', 'removeprefix': 'same',
    'removesuffix': 'same',
}


def classify(obj):
    if inspect.ismodule(obj):
        return RModule(obj)
    if inspect.isclass(obj):
        return RClass(obj)
    if isinstance(obj, (property, types.GetSetDescriptorType,
                        types.MemberDescriptorType)):
        return None
    if callable(obj) or inspect.isroutine(obj) or inspect.ismethoddescriptor(obj):
        return RFunc(obj)
    return Inst(RClass(type(obj)))


def describe(val, name):
    if val is None:
        return 'statement', 'statement'
    if val.kind == 'module':
        return 'module', 'module ' + name
    if val.kind == 'class':
        return 'class', 'class ' + name
    if val.kind == 'function':
        return 'function', 'def ' + name + '(...)'
    if val.kind == 'instance':
        return 'instance', 'instance of ' + val.name
    return 'statement', 'statement'


def safe_getattr(obj, name):
    try:
        return True, getattr(obj, name)
    except BaseException:
        return False, None


def fresh_sample(cls):
    if cls in SAMPLES:
        return copy.copy(SAMPLES[cls])
    raise KeyError(cls)


_RT_CACHE = {}


def runtime_import(name):
    if name in _RT_CACHE:
        return _RT_CACHE[name]
    mod = None
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            mod = importlib.import_module(name)
    except BaseException:
        mod = None
    _RT_CACHE[name] = mod
    return mod


# ---------------------------------------------------------------------------
# Scopes and bindings
# ---------------------------------------------------------------------------

class B(object):
    def __init__(self, name, kind, line, col, end, scope, node=None,
                 value=None, extra=None):
        self.name = name
        self.kind = kind
        self.line = line
        self.col = col
        self.end = end
        self.scope = scope
        self.node = node
        self.value = value
        self.extra = extra


class Scope(object):
    def __init__(self, node, kind, parent, an):
        self.node = node
        self.kind = kind
        self.parent = parent
        self.an = an
        self.bindings = []
        self._expanded = None
        self.depth = 0 if parent is None else parent.depth + 1

    def all_bindings(self):
        if self._expanded is not None:
            return self._expanded
        if self.an.expanding:
            return [b for b in self.bindings if b.kind != 'star']
        self.an.expanding = True
        try:
            res = []
            for b in self.bindings:
                if b.kind != 'star':
                    res.append(b)
                    continue
                mod = self.an.import_value(b.extra[0], b.extra[1])
                for n in module_public_names(mod):
                    res.append(B(n, 'starname', b.line, b.col, b.end, self,
                                 node=b.node, extra=(mod, n)))
            self._expanded = res
        finally:
            self.an.expanding = False
        return res

    def find(self, name, pos):
        best = None
        for b in self.all_bindings():
            if b.name != name:
                continue
            if pos is not None and b.end > pos:
                continue
            if best is None or (b.line, b.col) >= (best.line, best.col):
                best = b
        return best

    def last_bindings(self, line=None):
        res = {}
        for b in self.all_bindings():
            if line is not None and b.line > line:
                continue
            cur = res.get(b.name)
            if cur is None or (b.line, b.col) >= (cur.line, cur.col):
                res[b.name] = b
        return res


def module_public_names(mod):
    if isinstance(mod, RModule):
        try:
            return [n for n in dir(mod.mod) if not n.startswith('_')]
        except BaseException:
            return []
    if isinstance(mod, SModule):
        return [n for n in mod.an.module_scope.last_bindings()
                if not n.startswith('_')]
    return []


_ANALYZERS = {}


def analyzer_for(path):
    path = os.path.abspath(path)
    if path in _ANALYZERS:
        return _ANALYZERS[path]
    try:
        with open(path, 'rb') as f:
            text = f.read().decode('utf-8', 'replace')
    except OSError:
        text = ''
    an = Analyzer(path, text)
    return an


class Analyzer(object):
    def __init__(self, path, text, cursor=None):
        self.path = os.path.abspath(path)
        _ANALYZERS[self.path] = self
        self.dir = os.path.dirname(self.path)
        self.expanding = False
        text = text.replace('\r\n', '\n').replace('\r', '\n')
        if text.startswith('﻿'):
            text = text[1:]
        self.tree, self.lines = parse_tolerant(text, cursor)
        self.scopes = {}
        self.module_scope = self.build_scope(self.tree, 'module', None)

    # -- scope construction ------------------------------------------------
    def build_scope(self, node, kind, parent):
        s = Scope(node, kind, parent, self)
        self.scopes[id(node)] = s
        if kind in ('function', 'lambda'):
            args = node.args
            allargs = list(getattr(args, 'posonlyargs', [])) + list(args.args)
            params = []
            for i, a in enumerate(allargs):
                params.append((a, i))
            if args.vararg:
                params.append((args.vararg, -1))
            for a in args.kwonlyargs:
                params.append((a, -2))
            if args.kwarg:
                params.append((args.kwarg, -3))
            pos = (node.lineno, node.col_offset)
            for a, i in params:
                s.bindings.append(B(a.arg, 'param', node.lineno, node.col_offset,
                                    pos, s, node=node, value=a, extra=i))
        if kind == 'module':
            self.visit_stmts(node.body, s)
        elif kind in ('function', 'class'):
            self.visit_stmts(node.body, s)
        elif kind == 'lambda':
            self.visit_expr(node.body, s)
        elif kind == 'comp':
            for g in node.generators:
                self.add_targets(g.target, None, g, s, 'comp')
                self.visit_expr(g.iter, s)
                for c in g.ifs:
                    self.visit_expr(c, s)
            for f in ('elt', 'key', 'value'):
                self.visit_expr(getattr(node, f, None), s)
        return s

    def add_targets(self, t, value, stmt, s, kind):
        if isinstance(t, ast.Name):
            end = (getattr(stmt, 'end_lineno', t.lineno) or t.lineno,
                   getattr(stmt, 'end_col_offset', 0) or 0)
            if kind == 'comp':
                end = (t.lineno, t.col_offset)
            s.bindings.append(B(t.id, kind, t.lineno, t.col_offset, end, s,
                                node=stmt, value=value))
        elif isinstance(t, (ast.Tuple, ast.List)):
            vals = None
            if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(t.elts) \
                    and not any(isinstance(e, ast.Starred) for e in t.elts):
                vals = value.elts
            for i, e in enumerate(t.elts):
                self.add_targets(e, vals[i] if vals else None, stmt, s, kind)
        elif isinstance(t, ast.Starred):
            self.add_targets(t.value, None, stmt, s, kind)

    def visit_stmts(self, stmts, s):
        for st in stmts:
            self.visit_stmt(st, s)

    def visit_stmt(self, st, s):
        pos = (st.lineno, st.col_offset)
        if isinstance(st, SCOPE_DEF_NODES):
            for d in st.decorator_list:
                self.visit_expr(d, s)
            if isinstance(st, ast.ClassDef):
                for b in st.bases:
                    self.visit_expr(b, s)
                s.bindings.append(B(st.name, 'class', st.lineno, st.col_offset,
                                    pos, s, node=st))
                self.build_scope(st, 'class', s)
            else:
                for d in st.args.defaults + [d for d in st.args.kw_defaults if d]:
                    self.visit_expr(d, s)
                s.bindings.append(B(st.name, 'def', st.lineno, st.col_offset,
                                    pos, s, node=st))
                self.build_scope(st, 'function', s)
            return
        if isinstance(st, ast.Assign):
            self.visit_expr(st.value, s)
            for t in st.targets:
                self.add_targets(t, st.value, st, s, 'assign')
            return
        if isinstance(st, ast.AnnAssign):
            if st.value is not None:
                self.visit_expr(st.value, s)
            if isinstance(st.target, ast.Name):
                self.add_targets(st.target, st.value, st, s, 'ann')
            return
        if isinstance(st, ast.AugAssign):
            self.visit_expr(st.value, s)
            if isinstance(st.target, ast.Name):
                if not any(b.name == st.target.id for b in s.bindings):
                    self.add_targets(st.target, None, st, s, 'aug')
            return
        if isinstance(st, ast.Import):
            for a in st.names:
                if a.asname:
                    s.bindings.append(B(a.asname, 'import', st.lineno, st.col_offset,
                                        (st.end_lineno, st.end_col_offset), s,
                                        node=st, extra=a.name))
                else:
                    top = a.name.split('.')[0]
                    s.bindings.append(B(top, 'import', st.lineno, st.col_offset,
                                        (st.end_lineno, st.end_col_offset), s,
                                        node=st, extra=top))
            return
        if isinstance(st, ast.ImportFrom):
            for a in st.names:
                end = (st.end_lineno, st.end_col_offset)
                if a.name == '*':
                    s.bindings.append(B(None, 'star', st.lineno, st.col_offset, end, s,
                                        node=st, extra=(st.module or '', st.level or 0)))
                else:
                    s.bindings.append(B(a.asname or a.name, 'from', st.lineno,
                                        st.col_offset, end, s, node=st,
                                        extra=(st.module or '', st.level or 0, a.name)))
            return
        if isinstance(st, (ast.For, ast.AsyncFor)):
            self.visit_expr(st.iter, s)
            self.add_targets(st.target, None, st, s, 'for')
            self.visit_stmts(st.body, s)
            self.visit_stmts(st.orelse, s)
            return
        if isinstance(st, (ast.With, ast.AsyncWith)):
            for it in st.items:
                self.visit_expr(it.context_expr, s)
                if it.optional_vars is not None:
                    self.add_targets(it.optional_vars, None, st, s, 'with')
            self.visit_stmts(st.body, s)
            return
        if isinstance(st, ast.Try) or type(st).__name__ == 'TryStar':
            self.visit_stmts(st.body, s)
            for h in st.handlers:
                if h.type is not None:
                    self.visit_expr(h.type, s)
                if h.name:
                    s.bindings.append(B(h.name, 'except', h.lineno, h.col_offset,
                                        (h.lineno, h.col_offset), s, node=h,
                                        value=h.type))
                self.visit_stmts(h.body, s)
            self.visit_stmts(st.orelse, s)
            self.visit_stmts(st.finalbody, s)
            return
        if isinstance(st, (ast.If, ast.While)):
            self.visit_expr(st.test, s)
            self.visit_stmts(st.body, s)
            self.visit_stmts(st.orelse, s)
            return
        if type(st).__name__ == 'Match':
            self.visit_expr(st.subject, s)
            for case in st.cases:
                for n in ast.walk(case.pattern):
                    nm = getattr(n, 'name', None) if type(n).__name__ in (
                        'MatchAs', 'MatchStar') else getattr(n, 'rest', None) \
                        if type(n).__name__ == 'MatchMapping' else None
                    if nm:
                        s.bindings.append(B(nm, 'match', case.pattern.lineno,
                                            case.pattern.col_offset,
                                            (case.pattern.lineno, case.pattern.col_offset),
                                            s, node=case))
                self.visit_stmts(case.body, s)
            return
        for child in ast.iter_child_nodes(st):
            if isinstance(child, ast.expr):
                self.visit_expr(child, s)
            elif isinstance(child, ast.stmt):
                self.visit_stmt(child, s)

    def visit_expr(self, e, s):
        if e is None:
            return
        if isinstance(e, ast.Lambda):
            for d in e.args.defaults + [d for d in e.args.kw_defaults if d]:
                self.visit_expr(d, s)
            self.build_scope(e, 'lambda', s)
            return
        if isinstance(e, COMP_NODES):
            self.build_scope(e, 'comp', s)
            return
        if isinstance(e, ast.NamedExpr) and isinstance(e.target, ast.Name):
            tgt = s
            while tgt.kind == 'comp' and tgt.parent is not None:
                tgt = tgt.parent
            tgt.bindings.append(B(e.target.id, 'walrus', e.target.lineno,
                                  e.target.col_offset,
                                  (e.end_lineno, e.end_col_offset), tgt,
                                  node=e, value=e.value))
        for child in ast.iter_child_nodes(e):
            if isinstance(child, ast.expr):
                self.visit_expr(child, s)
            elif isinstance(child, ast.comprehension):
                self.visit_expr(child.iter, s)

    # -- imports -----------------------------------------------------------
    def find_local(self, base, dotted):
        parts = [p for p in dotted.split('.') if p]
        if not parts:
            return None
        path = base
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            f = os.path.join(path, part + '.py')
            d = os.path.join(path, part)
            if last:
                if os.path.isdir(d) and os.path.isfile(os.path.join(d, '__init__.py')):
                    return SModule(analyzer_for(os.path.join(d, '__init__.py')), d)
                if os.path.isfile(f):
                    return SModule(analyzer_for(f))
                if os.path.isdir(d):
                    return SModule(EmptyAnalyzer(d), d)
                return None
            if not os.path.isdir(d):
                return None
            path = d
        return None

    def import_value(self, dotted, level=0):
        if level:
            base = self.dir
            for _ in range(level - 1):
                base = os.path.dirname(base)
            if not dotted:
                init = os.path.join(base, '__init__.py')
                if os.path.isfile(init):
                    return SModule(analyzer_for(init), base)
                return SModule(EmptyAnalyzer(base), base)
            return self.find_local(base, dotted)
        if not dotted:
            return None
        v = self.find_local(self.dir, dotted)
        if v is not None:
            return v
        mod = runtime_import(dotted)
        return RModule(mod) if mod is not None else None


class EmptyAnalyzer(Analyzer):
    def __init__(self, d):
        self.path = os.path.join(d, '__init__.py')
        self.dir = d
        self.expanding = False
        self.tree = ast.parse('')
        self.lines = ['']
        self.scopes = {}
        self.module_scope = self.build_scope(self.tree, 'module', None)


# ---------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------

_GUARD = set()


def guarded(fn):
    def wrapper(*args):
        key = (fn.__name__,) + tuple(id(a) for a in args if not isinstance(a, (str, tuple)))
        key = key + tuple(a for a in args if isinstance(a, (str, tuple)))
        if key in _GUARD or len(_GUARD) > 60:
            return None
        _GUARD.add(key)
        try:
            return fn(*args)
        except RecursionError:
            return None
        finally:
            _GUARD.discard(key)
    return wrapper


def lookup(scope, name, pos):
    s = scope
    filtering = True
    while s is not None:
        if s.kind == 'class' and s is not scope:
            s = s.parent
            continue
        b = s.find(name, pos if filtering else None)
        if b is not None:
            return b
        if s.kind == 'function':
            filtering = False
        s = s.parent
    return None


def is_decorated_with(node, name):
    for d in getattr(node, 'decorator_list', []):
        if isinstance(d, ast.Name) and d.id == name:
            return True
        if isinstance(d, ast.Attribute) and d.attr == name:
            return True
    return False


@guarded
def infer_binding(b):
    k = b.kind
    an = b.scope.an
    if k == 'def':
        return UFunc(b.node, an)
    if k == 'class':
        return UClass(b.node, an)
    if k == 'import':
        return an.import_value(b.extra)
    if k == 'from':
        modname, level, name = b.extra
        mod = an.import_value(modname, level)
        if mod is None:
            return None
        return get_attr(mod, name)
    if k == 'starname':
        mod, name = b.extra
        return get_attr(mod, name)
    if k in ('assign', 'walrus'):
        if b.value is None:
            return None
        return infer(b.value, b.scope, (b.value.lineno, b.value.col_offset))
    if k == 'ann':
        if b.value is not None:
            v = infer(b.value, b.scope, (b.value.lineno, b.value.col_offset))
            if v is not None:
                return v
        ann = b.node.annotation
        return instance_of(infer(ann, b.scope, (ann.lineno, ann.col_offset)))
    if k == 'except':
        if b.value is None:
            return Inst(RClass(BaseException))
        return instance_of(infer(b.value, b.scope,
                                 (b.value.lineno, b.value.col_offset)))
    if k == 'param':
        return infer_param(b)
    return None


def instance_of(v):
    if isinstance(v, (RClass, UClass)):
        if isinstance(v, RClass) and v.cls is type:
            return None
        return Inst(v)
    return None


def infer_param(b):
    func = b.node
    arg = b.value
    idx = b.extra
    s = b.scope
    outer = s.parent
    if idx == 0 and isinstance(func, FUNC_NODES) and outer is not None \
            and outer.kind == 'class' and not is_decorated_with(func, 'staticmethod'):
        cls = UClass(outer.node, s.an)
        if is_decorated_with(func, 'classmethod'):
            return cls
        return Inst(cls)
    if idx == -1:
        return Inst(RClass(tuple))
    if idx == -3:
        return Inst(RClass(dict))
    if arg.annotation is not None and outer is not None:
        v = instance_of(infer(arg.annotation, outer,
                              (arg.annotation.lineno, arg.annotation.col_offset)))
        if v is not None:
            return v
    # default value
    args = func.args
    allargs = list(getattr(args, 'posonlyargs', [])) + list(args.args)
    if idx is not None and idx >= 0 and outer is not None:
        nd = len(args.defaults)
        off = idx - (len(allargs) - nd)
        if 0 <= off < nd:
            d = args.defaults[off]
            return infer(d, outer, (d.lineno, d.col_offset))
    if idx == -2 and outer is not None:
        for a, d in zip(args.kwonlyargs, args.kw_defaults):
            if a is arg and d is not None:
                return infer(d, outer, (d.lineno, d.col_offset))
    return None


def builtin_value(name):
    ok, v = safe_getattr(builtins, name)
    if not ok:
        return None
    return classify(v)


def binop_type(lt, rt, op):
    import operator
    ops = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
           ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
           ast.Mod: operator.mod, ast.Pow: operator.pow,
           ast.BitOr: operator.or_, ast.BitAnd: operator.and_,
           ast.BitXor: operator.xor, ast.LShift: operator.lshift,
           ast.RShift: operator.rshift}
    f = ops.get(type(op))
    if f is None:
        return None
    try:
        return type(f(fresh_sample(lt), fresh_sample(rt)))
    except BaseException:
        return None


@guarded
def infer(node, scope, pos):
    if isinstance(node, ast.Constant):
        return Inst(RClass(type(node.value)))
    if isinstance(node, ast.JoinedStr):
        return Inst(RClass(str))
    if isinstance(node, (ast.List, ast.ListComp)):
        return Inst(RClass(list))
    if isinstance(node, ast.Tuple):
        return Inst(RClass(tuple))
    if isinstance(node, (ast.Dict, ast.DictComp)):
        return Inst(RClass(dict))
    if isinstance(node, (ast.Set, ast.SetComp)):
        return Inst(RClass(set))
    if isinstance(node, ast.GeneratorExp):
        return Inst(RClass(types.GeneratorType))
    if isinstance(node, ast.Lambda):
        return UFunc(node, scope.an)
    if isinstance(node, ast.Name):
        b = lookup(scope, node.id, pos)
        if b is not None:
            return infer_binding(b)
        return builtin_value(node.id)
    if isinstance(node, ast.Attribute):
        v = infer(node.value, scope, pos)
        if v is None:
            return None
        return get_attr(v, node.attr)
    if isinstance(node, ast.Call):
        f = infer(node.func, scope, pos)
        return call_result(f)
    if isinstance(node, ast.BinOp):
        l = infer(node.left, scope, pos)
        r = infer(node.right, scope, pos)
        if isinstance(l, Inst) and isinstance(r, Inst) and \
                isinstance(l.cls, RClass) and isinstance(r.cls, RClass):
            t = binop_type(l.cls.cls, r.cls.cls, node.op)
            if t is not None:
                return Inst(RClass(t))
        return None
    if isinstance(node, ast.Compare):
        return Inst(RClass(bool))
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.Not):
            return Inst(RClass(bool))
        return infer(node.operand, scope, pos)
    if isinstance(node, ast.BoolOp):
        return infer(node.values[0], scope, pos)
    if isinstance(node, ast.IfExp):
        return infer(node.body, scope, pos)
    if isinstance(node, ast.NamedExpr):
        return infer(node.value, scope, pos)
    if isinstance(node, ast.Subscript):
        v = infer(node.value, scope, pos)
        if isinstance(v, Inst) and isinstance(v.cls, RClass):
            c = v.cls.cls
            if c in (str, bytes):
                return v
            if isinstance(node.slice, ast.Slice) and c in (list, tuple):
                return v
        return None
    return None


def call_result(f):
    if f is None:
        return None
    if isinstance(f, (RClass, UClass)):
        return instance_of(f)
    if isinstance(f, UFunc):
        return infer_return(f)
    if isinstance(f, RFunc):
        obj = f.obj
        if f.owner_cls is not None and f.attr:
            try:
                sample = fresh_sample(f.owner_cls)
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    res = getattr(sample, f.attr)()
                return classify(res) if not inspect.ismodule(res) else None
            except BaseException:
                pass
            r = METHOD_RET.get(f.attr, None)
            if r == 'same':
                return Inst(RClass(f.owner_cls))
            if r is not None:
                return Inst(RClass(r))
            return None
        name = getattr(obj, '__name__', None)
        if name in BUILTIN_RET:
            ok, bv = safe_getattr(builtins, name)
            if ok and bv is obj:
                return Inst(RClass(BUILTIN_RET[name]))
        if name == 'open':
            ok, bv = safe_getattr(builtins, 'open')
            if ok and bv is obj:
                return Inst(RClass(io.TextIOWrapper))
    return None


def iter_func_body(node):
    stack = list(node.body)
    while stack:
        n = stack.pop(0)
        yield n
        for c in ast.iter_child_nodes(n):
            if isinstance(c, SCOPE_DEF_NODES) or isinstance(c, ast.Lambda):
                continue
            stack.append(c)


@guarded
def infer_return(f):
    node = f.node
    s = f.an.scopes.get(id(node))
    if s is None:
        return None
    if isinstance(node, ast.Lambda):
        return infer(node.body, s, (node.body.lineno, node.body.col_offset))
    rets = []
    for n in iter_func_body(node):
        if isinstance(n, (ast.Yield, ast.YieldFrom)):
            return Inst(RClass(types.GeneratorType))
        if isinstance(n, ast.Return) and n.value is not None:
            rets.append(n)
    rets.sort(key=lambda r: (r.lineno, r.col_offset))
    for r in rets:
        v = infer(r.value, s, (r.value.lineno, r.value.col_offset))
        if v is not None:
            return v
    return None


def class_bases(uc):
    """Yield base values for a user class."""
    s = uc.an.scopes.get(id(uc.node))
    parent = s.parent if s else uc.an.module_scope
    res = []
    for b in uc.node.bases:
        v = infer(b, parent, (uc.node.lineno, uc.node.col_offset))
        if isinstance(v, (UClass, RClass)):
            res.append(v)
    return res


def mro(uc, seen=None):
    if seen is None:
        seen = set()
    out = []
    if id(uc.node) in seen:
        return out
    seen.add(id(uc.node))
    out.append(uc)
    for b in class_bases(uc):
        if isinstance(b, UClass):
            out.extend(mro(b, seen))
        else:
            out.append(b)
    return out


def init_self_attrs(uc):
    """Return {name: (value_node, scope, pos)} for self.x assignments in __init__."""
    res = {}
    for st in uc.node.body:
        if isinstance(st, FUNC_NODES) and st.name == '__init__':
            allargs = list(getattr(st.args, 'posonlyargs', [])) + list(st.args.args)
            if not allargs:
                continue
            selfname = allargs[0].arg
            s = uc.an.scopes.get(id(st))
            for n in iter_func_body(st):
                targets = []
                value = None
                if isinstance(n, ast.Assign):
                    targets = n.targets
                    value = n.value
                elif isinstance(n, (ast.AnnAssign, ast.AugAssign)):
                    targets = [n.target]
                    value = n.value if isinstance(n, ast.AnnAssign) else None
                for t in targets:
                    collect_self_targets(t, value, selfname, s, n, res)
    return res


def collect_self_targets(t, value, selfname, s, stmt, res):
    if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
            and t.value.id == selfname:
        if t.attr not in res:
            res[t.attr] = (value, s, stmt)
    elif isinstance(t, (ast.Tuple, ast.List)):
        vals = None
        if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(t.elts):
            vals = value.elts
        for i, e in enumerate(t.elts):
            collect_self_targets(e, vals[i] if vals else None, selfname, s, stmt, res)


def get_attr(v, name):
    if isinstance(v, RModule):
        ok, o = safe_getattr(v.mod, name)
        if ok:
            return classify(o)
        mname = getattr(v.mod, '__name__', None)
        if mname and hasattr(v.mod, '__path__'):
            m = runtime_import(mname + '.' + name)
            if m is not None:
                return RModule(m)
        return None
    if isinstance(v, SModule):
        b = v.an.module_scope.find(name, None)
        if b is not None:
            return infer_binding(b)
        if v.pkgdir:
            return v.an.find_local(v.pkgdir, name)
        return None
    if isinstance(v, RClass):
        ok, o = safe_getattr(v.cls, name)
        return classify(o) if ok else None
    if isinstance(v, Inst):
        c = v.cls
        if isinstance(c, RClass):
            return runtime_inst_attr(c.cls, name)
        return user_member(c, name, True)
    if isinstance(v, UClass):
        return user_member(v, name, False)
    if isinstance(v, (RFunc, UFunc)):
        obj = v.obj if isinstance(v, RFunc) else (lambda: None)
        ok, o = safe_getattr(obj, name)
        return classify(o) if ok else None
    return None


def runtime_inst_attr(cls, name):
    if cls in SAMPLES:
        ok, o = safe_getattr(fresh_sample(cls), name)
        if not ok:
            return None
        if inspect.isbuiltin(o) or inspect.ismethod(o) or \
                type(o).__name__ == 'method-wrapper':
            return RFunc(o, cls, name)
        return classify(o)
    ok, o = safe_getattr(cls, name)
    if not ok:
        return None
    if inspect.isroutine(o) or inspect.ismethoddescriptor(o):
        return RFunc(o)
    return classify(o)


def user_member(uc, name, instance):
    chain = mro(uc)
    for c in chain:
        if isinstance(c, UClass):
            s = c.an.scopes.get(id(c.node))
            if s is None:
                continue
            b = s.find(name, None)
            if b is not None:
                return infer_binding(b)
        elif c.cls is not object:
            ok, o = safe_getattr(c.cls, name)
            if ok:
                return runtime_inst_attr(c.cls, name) if instance else classify(o)
    if instance:
        for c in chain:
            if isinstance(c, UClass):
                attrs = init_self_attrs(c)
                if name in attrs:
                    value, s, stmt = attrs[name]
                    if value is None or s is None:
                        return None
                    return infer(value, s, (value.lineno, value.col_offset))
    return None


# ---------------------------------------------------------------------------
# Attribute listing
# ---------------------------------------------------------------------------

def describe_binding(b):
    if b.kind == 'param':
        return 'param', 'param ' + b.name
    v = infer_binding(b)
    if b.kind == 'import' and v is None:
        return 'module', 'module ' + b.name
    return describe(v, b.name)


def runtime_items(obj, names, getter):
    out = {}
    for n in names:
        out[n] = describe(getter(n), n)
    return out


def attr_items(v):
    if isinstance(v, RModule):
        def g(n):
            ok, o = safe_getattr(v.mod, n)
            return classify(o) if ok else None
        try:
            names = [n for n in dir(v.mod) if not n.startswith('_')]
        except BaseException:
            names = []
        return runtime_items(v.mod, names, g)
    if isinstance(v, SModule):
        out = {}
        for n, b in v.an.module_scope.last_bindings().items():
            if not n.startswith('_'):
                out[n] = describe_binding(b)
        return out
    if isinstance(v, RClass):
        def g(n):
            ok, o = safe_getattr(v.cls, n)
            return classify(o) if ok else None
        return runtime_items(v.cls, safe_dir(v.cls), g)
    if isinstance(v, Inst) and isinstance(v.cls, RClass):
        cls = v.cls.cls
        return runtime_items(cls, safe_dir(cls), lambda n: runtime_inst_attr(cls, n))
    if isinstance(v, (UClass, Inst)):
        uc = v if isinstance(v, UClass) else v.cls
        instance = isinstance(v, Inst)
        out = {}
        chain = mro(uc)
        for c in chain:
            if isinstance(c, UClass):
                s = c.an.scopes.get(id(c.node))
                if s is None:
                    continue
                for n, b in s.last_bindings().items():
                    if n not in out:
                        out[n] = describe_binding(b)
            elif c.cls is not object:
                for n in safe_dir(c.cls):
                    if n not in out:
                        if instance:
                            out[n] = describe(runtime_inst_attr(c.cls, n), n)
                        else:
                            ok, o = safe_getattr(c.cls, n)
                            out[n] = describe(classify(o) if ok else None, n)
        if instance:
            for c in chain:
                if isinstance(c, UClass):
                    for n, (value, s, stmt) in init_self_attrs(c).items():
                        if n in out:
                            continue
                        val = None
                        if value is not None and s is not None:
                            val = infer(value, s, (value.lineno, value.col_offset))
                        out[n] = describe(val, n)
        return out
    if isinstance(v, (RFunc, UFunc)):
        obj = v.obj if isinstance(v, RFunc) else (lambda: None)

        def g(n):
            ok, o = safe_getattr(obj, n)
            return classify(o) if ok else None
        return runtime_items(obj, safe_dir(obj), g)
    return {}


def safe_dir(o):
    try:
        return dir(o)
    except BaseException:
        return []


# ---------------------------------------------------------------------------
# Cursor scope detection
# ---------------------------------------------------------------------------

class CursorInfo(object):
    def __init__(self, line, col, indent, blank_before):
        self.line = line
        self.col = col
        self.indent = indent
        self.blank_before = blank_before


def header_end(node):
    end = node.lineno
    subs = []
    if isinstance(node, ast.ClassDef):
        subs = list(node.bases) + [k.value for k in node.keywords]
    else:
        a = node.args
        for x in list(getattr(a, 'posonlyargs', [])) + a.args + a.kwonlyargs + \
                [a.vararg, a.kwarg]:
            if x is not None:
                subs.append(x)
        subs += [d for d in a.defaults] + [d for d in a.kw_defaults if d]
        if node.returns is not None:
            subs.append(node.returns)
    for s in subs:
        end = max(end, getattr(s, 'end_lineno', end) or end)
    return end


def contains(node, cur, lines):
    if not node.body:
        return False
    b0 = node.body[0]
    line, col = cur.line, cur.col
    if line == node.lineno and b0.lineno == node.lineno:
        return col >= b0.col_offset
    if line <= header_end(node):
        return False
    # effective end
    E = node.end_lineno or node.lineno
    if line > E:
        l = E + 1
        while l <= len(lines):
            if l == line:
                if cur.indent > node.col_offset:
                    E = l
                break
            s = lines[l - 1]
            if is_blank(s):
                l += 1
                continue
            if indent_of(s) > node.col_offset:
                E = l
                l += 1
                continue
            break
        if line > E:
            return False
    if cur.blank_before and cur.indent <= node.col_offset:
        return False
    return True


def find_cursor_scope(an, cur):
    def descend(node, scope):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, SCOPE_DEF_NODES):
                if contains(child, cur, an.lines):
                    return descend(child, an.scopes[id(child)]) or an.scopes[id(child)]
            elif isinstance(child, (ast.stmt, ast.excepthandler)) or \
                    type(child).__name__ == 'match_case':
                r = descend(child, scope)
                if r is not None:
                    return r
        return None

    scope = descend(an.tree, an.module_scope) or an.module_scope
    # lambdas / comprehensions
    pos = (cur.line, cur.col)
    best = scope
    for s in an.scopes.values():
        if s.kind not in ('lambda', 'comp'):
            continue
        p = s.parent
        while p is not None and p.kind in ('lambda', 'comp'):
            p = p.parent
        if p is not scope:
            continue
        n = s.node
        if s.kind == 'lambda':
            start = (n.body.lineno, n.body.col_offset)
        else:
            start = (n.lineno, n.col_offset + 1)
        end = (n.end_lineno, n.end_col_offset)
        if start <= pos <= end and (s.kind == 'comp' and pos < end or s.kind == 'lambda'):
            if s.depth > best.depth:
                best = s
    return best


# ---------------------------------------------------------------------------
# Completion
# ---------------------------------------------------------------------------

def match(name, prefix, fuzzy):
    if not prefix:
        return True
    nl, pl = name.lower(), prefix.lower()
    if not fuzzy:
        return nl.startswith(pl)
    i = 0
    for ch in nl:
        if i < len(pl) and ch == pl[i]:
            i += 1
    return i == len(pl)


def group_of(name, is_kw):
    if is_kw:
        return 3
    if name.startswith('__') and name.endswith('__') and len(name) > 4:
        return 2
    if name.startswith('_'):
        return 1
    return 0


def build_output(items, keywords, prefix, fuzzy):
    out = []
    for name, (typ, desc) in items.items():
        if match(name, prefix, fuzzy):
            out.append((group_of(name, False), name.lower(), name, typ, desc))
    for kw in keywords:
        if match(kw, prefix, fuzzy):
            out.append((3, kw.lower(), kw, 'keyword', kw))
    out.sort(key=lambda t: (t[0], t[1], t[2]))
    res = []
    for _, _, name, typ, desc in out:
        res.append({'name': name, 'complete': name[len(prefix):],
                    'type': typ, 'description': desc})
    return res


def extract_receiver(text):
    """Scan backwards from the end of text to find a receiver expression."""
    i = len(text)
    while True:
        if i == 0:
            break
        c = text[i - 1]
        if c in ')]}':
            depth = 0
            j = i - 1
            q = None
            while j >= 0:
                ch = text[j]
                if q:
                    if ch == q:
                        q = None
                elif ch in '\'"':
                    q = ch
                elif ch in ')]}':
                    depth += 1
                elif ch in '([{':
                    depth -= 1
                    if depth == 0:
                        break
                j -= 1
            if j < 0:
                return None
            i = j
            if i > 0 and (text[i - 1].isalnum() or text[i - 1] == '_' or text[i - 1] in ')]'):
                continue
            break
        if c in '\'"':
            j = i - 2
            while j >= 0 and text[j] != c:
                j -= 1
            if j < 0:
                return None
            i = j
            while i > 0 and text[i - 1] in 'rRbBuUfF':
                i -= 1
            break
        if c.isalnum() or c == '_':
            while i > 0 and (text[i - 1].isalnum() or text[i - 1] == '_'):
                i -= 1
            if i > 0 and text[i - 1] == '.':
                i -= 1
                continue
            break
        break
    return text[i:]


def list_modules(an, parent):
    names = set()
    if parent:
        v = an.import_value(parent)
        if isinstance(v, SModule) and v.pkgdir:
            names |= local_modules(v.pkgdir)
        elif isinstance(v, RModule) and hasattr(v.mod, '__path__'):
            try:
                for m in pkgutil.iter_modules(v.mod.__path__):
                    names.add(m.name)
            except Exception:
                pass
    else:
        names |= local_modules(an.dir)
        names |= set(sys.builtin_module_names)
        try:
            for m in pkgutil.iter_modules():
                names.add(m.name)
        except Exception:
            pass
    return {n: ('module', 'module ' + n) for n in names if n.isidentifier()}


def local_modules(d):
    res = set()
    try:
        for f in os.listdir(d):
            p = os.path.join(d, f)
            if f.endswith('.py') and os.path.isfile(p):
                res.add(f[:-3])
            elif os.path.isdir(p) and f.isidentifier() and \
                    os.path.isfile(os.path.join(p, '__init__.py')):
                res.add(f)
    except OSError:
        pass
    return res


def complete(path, text, line, col, fuzzy):
    lines = text.split('\n')
    cur_line = lines[line - 1]
    before_cursor = cur_line[:col]
    offset = sum(len(l) + 1 for l in lines[:line - 1]) + col
    _, _, q, in_comment = scan(text[:offset])
    if q is not None or in_comment:
        return []

    i = len(before_cursor)
    while i > 0 and (before_cursor[i - 1].isalnum() or before_cursor[i - 1] == '_'):
        i -= 1
    prefix = before_cursor[i:]
    before = before_cursor[:i]
    if prefix and prefix[0].isdigit():
        return []

    is_attr = before.endswith('.')
    receiver = None
    if is_attr:
        receiver = extract_receiver(before[:-1])
        core = before[:-1]
    else:
        core = before_cursor

    stripped = before_cursor.strip()
    blank_before = not before_cursor.strip()
    cur_indent = len(before_cursor) if blank_before else indent_of(cur_line)

    an = Analyzer(path, text, cursor=(line, core))
    cur = CursorInfo(line, col, cur_indent, blank_before)

    # import contexts
    m = re.match(r'^\s*from\s+(\.*)([\w.]*)\s+import\s+(?:\(\s*)?(?:[\w]+(?:\s+as\s+\w+)?\s*,\s*)*$',
                 before)
    if m:
        level = len(m.group(1))
        mod = an.import_value(m.group(2), level)
        items = attr_items(mod) if mod is not None else {}
        if isinstance(mod, SModule) and mod.pkgdir:
            for n in local_modules(mod.pkgdir):
                items.setdefault(n, ('module', 'module ' + n))
        return build_output(items, [], prefix, fuzzy)
    m = re.match(r'^\s*import\s+(?:[\w.]+(?:\s+as\s+\w+)?\s*,\s*)*([\w.]*?)\.?$', before) \
        if re.match(r'^\s*import\s', before) else None
    m2 = re.match(r'^\s*from\s+(\.*)([\w.]*?)\.?$', before)
    if m or m2:
        if m:
            parent = m.group(1)
            dotted = before.endswith('.')
            items = list_modules(an, parent if dotted else '') if (dotted or not parent) else {}
        else:
            level = len(m2.group(1))
            parent = m2.group(2)
            if level and not parent:
                items = {n: ('module', 'module ' + n)
                         for n in local_modules(an.dir if level == 1 else
                                                os.path.dirname(an.dir))}
            else:
                items = list_modules(an, parent if before.endswith('.') else '')
        return build_output(items, [], prefix, fuzzy)
    if re.match(r'^\s*(async\s+)?(def|class)\s+$', before):
        return []

    scope = find_cursor_scope(an, cur)

    if is_attr:
        if not receiver or not receiver.strip():
            return []
        if re.fullmatch(r'\d+', receiver):
            return []
        try:
            expr = ast.parse(receiver.strip(), mode='eval').body
        except Exception:
            return []
        v = infer_expr_at(expr, scope, (line, col))
        if v is None:
            return []
        items = attr_items(v)
        return build_output(items, [], prefix, fuzzy)

    # name completion
    items = {}
    s = scope
    filtering = True
    while s is not None:
        if s.kind == 'class' and s is not scope:
            s = s.parent
            continue
        use_filter = filtering or s.kind == 'module'
        for n, b in s.last_bindings(line if use_filter else None).items():
            if n not in items:
                items[n] = describe_binding(b)
        if s.kind == 'function':
            filtering = False
        s = s.parent
    for n in safe_dir(builtins):
        if n in items or n in KEYWORD_SET:
            continue
        items[n] = describe(builtin_value(n), n)
    return build_output(items, KEYWORDS, prefix, fuzzy)


def infer_expr_at(expr, scope, pos):
    # strip location dependence: names are resolved at the cursor position
    return infer(expr, scope, pos)


def main(argv):
    args = argv[1:]
    fuzzy = False
    pos = []
    for a in args:
        if a == '--fuzzy':
            fuzzy = True
        else:
            pos.append(a)
    if len(pos) != 4 or pos[0] != 'complete':
        raise Fail('usage: sith.py complete <file> <line> <col> [--fuzzy]')
    path = pos[1]
    try:
        line = int(pos[2])
        col = int(pos[3])
    except ValueError:
        raise Fail('line and column must be integers')
    if not os.path.isfile(path):
        raise Fail('file not found or not a regular file: %s' % path)
    try:
        with open(path, 'rb') as f:
            data = f.read()
    except OSError as e:
        raise Fail('cannot read file: %s' % e)
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        raise Fail('file is not valid UTF-8')
    if text.startswith('﻿'):
        text = text[1:]
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    lines = text.split('\n')
    if line < 1 or line > len(lines):
        raise Fail('line out of range')
    if col < 0 or col > len(lines[line - 1]):
        raise Fail('column out of range')
    # avoid importing from the tool's own directory
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if p and os.path.abspath(p) != here]
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
    comps = complete(path, text, line, col, fuzzy)
    sys.stdout.write(json.dumps({'completions': comps}, separators=(',', ':')) + '\n')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv))
    except Fail as e:
        sys.stderr.write('error: %s\n' % e)
        sys.exit(1)
