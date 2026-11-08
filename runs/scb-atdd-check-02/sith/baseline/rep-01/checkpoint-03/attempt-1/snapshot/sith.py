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

    def __init__(self, node, an, self_val=None):
        self.node = node
        self.an = an
        self.self_val = self_val


class Inst(V):
    kind = 'instance'

    def __init__(self, cls, call=None):
        self.cls = cls
        self.name = cls.name
        self.call = call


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
        all_ = getattr(mod.mod, '__all__', None)
        if isinstance(all_, (list, tuple)):
            return [n for n in all_ if isinstance(n, str)]
        try:
            return [n for n in dir(mod.mod) if not n.startswith('_')]
        except BaseException:
            return []
    if isinstance(mod, SModule):
        all_ = module_all(mod.an)
        if all_ is not None:
            return all_
        return [n for n in mod.an.module_scope.last_bindings()
                if not n.startswith('_')]
    return []


def _str_list(node):
    if isinstance(node, (ast.List, ast.Tuple)):
        out = []
        for e in node.elts:
            if isinstance(e, ast.Constant) and isinstance(e.value, str):
                out.append(e.value)
        return out
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _str_list(node.left), _str_list(node.right)
        if a is None and b is None:
            return None
        return (a or []) + (b or [])
    return None


def module_all(an):
    """Return the literal names in a module's __all__, or None if undefined."""
    cache = getattr(an, '_all_cache', False)
    if cache is not False:
        return cache
    res = None

    def is_all(t):
        return isinstance(t, ast.Name) and t.id == '__all__'

    def visit(stmts):
        nonlocal res
        for st in stmts:
            if isinstance(st, ast.Assign) and any(is_all(t) for t in st.targets):
                v = _str_list(st.value)
                res = v if v is not None else (res or [])
            elif isinstance(st, ast.AnnAssign) and is_all(st.target) and st.value is not None:
                v = _str_list(st.value)
                res = v if v is not None else (res or [])
            elif isinstance(st, ast.AugAssign) and is_all(st.target):
                res = (res or []) + (_str_list(st.value) or [])
            elif isinstance(st, ast.Expr) and isinstance(st.value, ast.Call) and \
                    isinstance(st.value.func, ast.Attribute) and \
                    is_all(st.value.func.value) and st.value.args:
                meth = st.value.func.attr
                arg = st.value.args[0]
                if meth == 'extend':
                    res = (res or []) + (_str_list(arg) or [])
                elif meth == 'append' and isinstance(arg, ast.Constant) and \
                        isinstance(arg.value, str):
                    res = (res or []) + [arg.value]
            elif isinstance(st, (ast.If, ast.Try)):
                visit(st.body)
                visit(getattr(st, 'orelse', []))
                for h in getattr(st, 'handlers', []):
                    visit(h.body)
    visit(an.tree.body)
    if res is not None:
        seen = set()
        res = [n for n in res if not (n in seen or seen.add(n))]
    an._all_cache = res
    return res


def project_root(default):
    return ROOT[0] or default


def within_root(path):
    root = ROOT[0]
    if root is None:
        return True
    path = os.path.abspath(path)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


_STDLIB_CACHE = {}


def _stdlib_dirs():
    import sysconfig
    dirs = set()
    for k in ('stdlib', 'platstdlib'):
        try:
            p = sysconfig.get_paths().get(k)
        except Exception:
            p = None
        if p:
            dirs.add(os.path.realpath(p))
    dirs.add(os.path.realpath(os.path.dirname(os.__file__)))
    return dirs


def is_stdlib(top):
    if top in _STDLIB_CACHE:
        return _STDLIB_CACHE[top]
    res = False
    names = getattr(sys, 'stdlib_module_names', None)
    if names is not None:
        res = top in names
    elif top in sys.builtin_module_names:
        res = True
    else:
        try:
            import importlib.util
            spec = importlib.util.find_spec(top)
        except BaseException:
            spec = None
        if spec is not None:
            origin = spec.origin
            if origin in ('frozen', 'built-in'):
                res = True
            else:
                if not origin or origin == 'namespace':
                    locs = list(spec.submodule_search_locations or [])
                    origin = locs[0] if locs else None
                if origin:
                    rp = os.path.realpath(origin)
                    if 'site-packages' not in rp and 'dist-packages' not in rp:
                        for d in _stdlib_dirs():
                            if rp.startswith(d + os.sep):
                                res = True
                                break
    _STDLIB_CACHE[top] = res
    return res


def stdlib_top_modules():
    names = set(getattr(sys, 'stdlib_module_names', ()) or ())
    names |= set(sys.builtin_module_names)
    paths = []
    for d in _stdlib_dirs():
        paths.append(d)
        paths.append(os.path.join(d, 'lib-dynload'))
    try:
        for m in pkgutil.iter_modules([p for p in paths if os.path.isdir(p)]):
            names.add(m.name)
    except Exception:
        pass
    return {n for n in names if n.isidentifier() and n != '__main__'}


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
            if not within_root(base):
                return None
            if not dotted:
                init = os.path.join(base, '__init__.py')
                if os.path.isfile(init):
                    return SModule(analyzer_for(init), base)
                return SModule(EmptyAnalyzer(base), base)
            return self.find_local(base, dotted)
        if not dotted:
            return None
        v = self.find_local(project_root(self.dir), dotted)
        if v is not None:
            return v
        if not is_stdlib(dotted.split('.')[0]):
            return None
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
# Inference (all functions return lists of possible values)
# ---------------------------------------------------------------------------

_GUARD = set()
CALLCTX = []
NONE_T = type(None)


def guarded(fn):
    def wrapper(*args):
        key = (fn.__name__,) + tuple(id(a) for a in args if not isinstance(a, (str, tuple)))
        key = key + tuple(a for a in args if isinstance(a, (str, tuple)))
        if key in _GUARD or len(_GUARD) > 80:
            return []
        _GUARD.add(key)
        try:
            return fn(*args)
        except RecursionError:
            return []
        finally:
            _GUARD.discard(key)
    wrapper.__name__ = fn.__name__
    return wrapper


def none_inst():
    return Inst(RClass(NONE_T))


def is_none(v):
    return isinstance(v, Inst) and isinstance(v.cls, RClass) and v.cls.cls is NONE_T


def vkey(v):
    if isinstance(v, Inst):
        return ('i', vkey(v.cls))
    if isinstance(v, UClass):
        return ('uc', id(v.node))
    if isinstance(v, UFunc):
        return ('uf', id(v.node))
    if isinstance(v, RClass):
        return ('rc', id(v.cls))
    if isinstance(v, RFunc):
        return ('rf', id(v.obj), v.attr)
    if isinstance(v, RModule):
        return ('rm', id(v.mod))
    if isinstance(v, SModule):
        return ('sm', v.an.path)
    return ('o', id(v))


def uniq(vals):
    seen = set()
    out = []
    for v in vals:
        if v is None:
            continue
        k = vkey(v)
        if k in seen:
            continue
        seen.add(k)
        out.append(v)
    return out


def first(vals):
    return vals[0] if vals else None


def node_start(n):
    return (n.lineno, n.col_offset)


def node_end(n):
    return (getattr(n, 'end_lineno', None) or n.lineno,
            getattr(n, 'end_col_offset', None) or 0)


# -- flow analysis ----------------------------------------------------------

class _Found(Exception):
    def __init__(self, state):
        Exception.__init__(self)
        self.state = state


class FlowCtx(object):
    def __init__(self, name, pos, kill, bymap, walrus):
        self.name = name
        self.pos = pos
        self.kill = kill
        self.bymap = bymap
        self.walrus = walrus


def _union(a, b):
    if a is None:
        return None if b is None else list(b)
    if b is None:
        return list(a)
    out = []
    for e in list(a) + list(b):
        for i, x in enumerate(out):
            if x[0] is e[0]:
                # same binding reached through different branches: keep only
                # the narrowing constraints common to both paths
                k = 0
                while k < min(len(x[1]), len(e[1])) and x[1][k] == e[1][k]:
                    k += 1
                out[i] = (x[0], x[1][:k])
                break
        else:
            out.append(e)
    return out


def _narrow(st, cons):
    if st is None or not cons:
        return st
    return [(b, c + tuple(cons)) for b, c in st]


def _set(st, node, fc):
    bs = fc.bymap.get(id(node))
    if bs:
        return [(b, ()) for b in bs]
    return st


def _walrus(expr, st, fc):
    if expr is None or not fc.walrus:
        return st
    for n in ast.walk(expr):
        if isinstance(n, ast.NamedExpr):
            st = _set(st, n, fc)
    return st


def _within(n, pos):
    return pos is not None and node_start(n) <= pos <= node_end(n)


def flow_run(stmts, st, fc):
    for stmt in stmts:
        if fc.pos is not None and node_start(stmt) > fc.pos:
            raise _Found(st)
        st = flow_stmt(stmt, st, fc)
    return st


def _prepass(stmts, st, fc):
    saved = fc.pos
    fc.pos = None
    try:
        return flow_run(stmts, st, fc)
    finally:
        fc.pos = saved


def flow_stmt(stmt, st, fc):
    pos = fc.pos
    inside = _within(stmt, pos)
    if isinstance(stmt, (ast.If, ast.While)):
        st = _walrus(stmt.test, st, fc)
        if inside and pos <= node_end(stmt.test):
            raise _Found(st)
        pc = narrow_conds(stmt.test, fc.name, True)
        nc = narrow_conds(stmt.test, fc.name, False)
        if isinstance(stmt, ast.If):
            b = flow_run(stmt.body, _narrow(st, pc), fc)
            o = flow_run(stmt.orelse, _narrow(st, nc), fc)
            return _union(b, o)
        entry = st
        if pos is not None:
            entry = _union(st, _prepass(stmt.body, _narrow(st, pc), fc))
        b = flow_run(stmt.body, _narrow(entry, pc), fc)
        after = _union(entry, b)
        return flow_run(stmt.orelse, _narrow(after, nc), fc)
    if isinstance(stmt, (ast.For, ast.AsyncFor)):
        st = _walrus(stmt.iter, st, fc)
        if inside and pos <= node_end(stmt.iter):
            raise _Found(st)
        entry = st
        if pos is not None:
            entry = _union(st, _prepass(stmt.body, _set(st, stmt, fc), fc))
        b = flow_run(stmt.body, _set(entry, stmt, fc), fc)
        after = _union(_union(entry, _set(entry, stmt, fc)), b)
        return flow_run(stmt.orelse, after, fc)
    if isinstance(stmt, (ast.With, ast.AsyncWith)):
        for it in stmt.items:
            st = _walrus(it.context_expr, st, fc)
        if inside and stmt.body and pos < node_start(stmt.body[0]):
            raise _Found(st)
        st = _set(st, stmt, fc)
        return flow_run(stmt.body, st, fc)
    if isinstance(stmt, ast.Try) or type(stmt).__name__ == 'TryStar':
        b = flow_run(stmt.body, st, fc)
        hentry = _union(st, b)
        if hentry is None:
            hentry = []
        outs = None
        for h in stmt.handlers:
            if _within(h, pos) and h.body and pos < node_start(h.body[0]):
                raise _Found(hentry)
            outs = _union(outs, flow_run(h.body, _set(hentry, h, fc), fc))
        outs = _union(outs, flow_run(stmt.orelse, b, fc))
        if stmt.finalbody:
            fin_in = outs if outs is not None else hentry
            fin = flow_run(stmt.finalbody, fin_in, fc)
            return fin if outs is not None else (None if fc.kill else fin)
        return outs
    if type(stmt).__name__ == 'Match':
        st = _walrus(stmt.subject, st, fc)
        if inside and pos <= node_end(stmt.subject):
            raise _Found(st)
        outs = st
        for case in stmt.cases:
            outs = _union(outs, flow_run(case.body, _set(st, case, fc), fc))
        return outs
    if isinstance(stmt, SCOPE_DEF_NODES):
        if inside:
            raise _Found(st)
        return _set(st, stmt, fc)
    if isinstance(stmt, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
        if inside:
            raise _Found(st)
        st = _walrus(stmt, st, fc)
        return None if fc.kill else st
    if inside:
        raise _Found(st)
    st = _walrus(stmt, st, fc)
    return _set(st, stmt, fc)


def narrow_conds(test, name, positive):
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return narrow_conds(test.operand, name, not positive)
    if isinstance(test, ast.BoolOp):
        if isinstance(test.op, ast.And) == positive:
            out = []
            for v in test.values:
                out += narrow_conds(v, name, positive)
            return out
        return []
    if isinstance(test, ast.NamedExpr):
        return narrow_conds(test.target, name, positive)
    if isinstance(test, ast.Call) and isinstance(test.func, ast.Name) and \
            test.func.id == 'isinstance' and len(test.args) == 2 and \
            isinstance(test.args[0], ast.Name) and test.args[0].id == name:
        return [('isinstance', test.args[1], positive)]
    if isinstance(test, ast.Compare) and len(test.ops) == 1:
        l, r = test.left, test.comparators[0]
        op = test.ops[0]
        if isinstance(op, (ast.Is, ast.IsNot, ast.Eq, ast.NotEq)):
            if isinstance(r, ast.Name) and r.id == name:
                l, r = r, l
            if isinstance(l, ast.Name) and l.id == name and \
                    isinstance(r, ast.Constant) and r.value is None:
                is_pos = isinstance(op, (ast.Is, ast.Eq))
                return [('none', None, positive == is_pos)]
    if isinstance(test, ast.Name) and test.id == name:
        return [('truthy', None, positive)]
    return []


def scope_entries(s, name, pos, kill=True):
    bs = [b for b in s.all_bindings() if b.name == name]
    if not bs:
        return []
    body = getattr(s.node, 'body', None)
    if s.kind in ('lambda', 'comp') or not isinstance(body, list):
        b = s.find(name, pos)
        return [(b, ())] if b is not None else []
    bymap = {}
    for b in bs:
        if b.kind != 'param':
            bymap.setdefault(id(b.node), []).append(b)
    init = [(b, ()) for b in bs if b.kind == 'param']
    fc = FlowCtx(name, pos, kill, bymap, any(b.kind == 'walrus' for b in bs))
    try:
        st = flow_run(body, init, fc)
    except _Found as f:
        st = f.state
    except RecursionError:
        st = None
    if st is None:
        if kill:
            return scope_entries(s, name, pos, False)
        st = []
    return st


def lookup_entries(scope, name, pos):
    s = scope
    filtering = True
    while s is not None:
        if s.kind == 'class' and s is not scope:
            s = s.parent
            continue
        ents = scope_entries(s, name, pos if filtering else None)
        if ents:
            return ents
        if s.kind == 'function':
            filtering = False
        s = s.parent
    return []


def lookup(scope, name, pos):
    ents = lookup_entries(scope, name, pos)
    return ents[-1][0] if ents else None


def infer_entry(b, cons):
    vals = infer_binding(b)
    for kind, node, positive in cons:
        vals = apply_cons(vals, kind, node, positive, b.scope)
    return vals


def inst_of(v, c):
    if not isinstance(v, Inst):
        return False
    vc = v.cls
    if isinstance(c, RClass):
        if isinstance(vc, RClass):
            try:
                return issubclass(vc.cls, c.cls)
            except Exception:
                return False
        if c.cls is object:
            return True
        for m in mro(vc):
            if isinstance(m, RClass):
                try:
                    if issubclass(m.cls, c.cls):
                        return True
                except Exception:
                    pass
        return False
    if isinstance(c, UClass) and isinstance(vc, UClass):
        return any(isinstance(m, UClass) and m.node is c.node for m in mro(vc))
    return False


def apply_cons(vals, kind, node, positive, scope):
    if kind == 'none':
        if positive:
            return [none_inst()]
        return [v for v in vals if not is_none(v)]
    if kind == 'truthy':
        return [v for v in vals if not is_none(v)] if positive else vals
    if kind == 'isinstance':
        elts = node.elts if isinstance(node, ast.Tuple) else [node]
        classes = []
        for e in elts:
            for c in infer(e, scope, node_start(e)):
                if isinstance(c, (UClass, RClass)):
                    classes.append(c)
        if not classes:
            return vals
        if positive:
            kept = [v for v in vals if any(inst_of(v, c) for c in classes)]
            return kept or uniq([instance_of(c) for c in classes])
        return [v for v in vals if not any(inst_of(v, c) for c in classes)]
    return vals


# -- decorators / dataclasses -------------------------------------------------

def is_decorated_with(node, name):
    for d in getattr(node, 'decorator_list', []):
        if isinstance(d, ast.Name) and d.id == name:
            return True
        if isinstance(d, ast.Attribute) and d.attr == name:
            return True
    return False


def is_dataclass(uc):
    s = uc.an.scopes.get(id(uc.node))
    parent = s.parent if s is not None else uc.an.module_scope
    for d in uc.node.decorator_list:
        e = d.func if isinstance(d, ast.Call) else d
        if isinstance(e, ast.Name) and e.id == 'dataclass':
            return True
        if isinstance(e, ast.Attribute) and e.attr == 'dataclass':
            return True
        for v in infer(e, parent, node_start(e)):
            if isinstance(v, RFunc) and getattr(v.obj, '__name__', '') == 'dataclass' \
                    and getattr(v.obj, '__module__', '') == 'dataclasses':
                return True
    return False


# -- bindings ---------------------------------------------------------------

@guarded
def infer_binding(b):
    k = b.kind
    an = b.scope.an
    if k == 'def':
        return [UFunc(b.node, an)]
    if k == 'class':
        return [UClass(b.node, an)]
    if k == 'import':
        v = an.import_value(b.extra)
        return [v] if v is not None else []
    if k == 'from':
        modname, level, name = b.extra
        mod = an.import_value(modname, level)
        if mod is None:
            return []
        return get_attr(mod, name)
    if k == 'starname':
        mod, name = b.extra
        return get_attr(mod, name)
    if k in ('assign', 'walrus'):
        if b.value is None:
            return []
        return infer(b.value, b.scope, node_start(b.value))
    if k == 'ann':
        ann = b.node.annotation
        dc = b.scope.kind == 'class' and is_dataclass(UClass(b.scope.node, an))
        if dc:
            vals = infer_annotation(ann, b.scope, node_start(ann))
            if vals:
                return vals
        if b.value is not None:
            vals = infer(b.value, b.scope, node_start(b.value))
            if vals:
                return vals
        return infer_annotation(ann, b.scope, node_start(ann))
    if k == 'except':
        if b.value is None:
            return [Inst(RClass(BaseException))]
        elts = b.value.elts if isinstance(b.value, ast.Tuple) else [b.value]
        out = []
        for e in elts:
            out += [instance_of(v) for v in infer(e, b.scope, node_start(e))]
        return uniq(out)
    if k == 'param':
        return infer_param(b)
    if k == 'for':
        st = b.node
        if isinstance(st.target, ast.Name) and isinstance(st.iter, (ast.List, ast.Tuple, ast.Set)):
            out = []
            for e in st.iter.elts:
                out += infer(e, b.scope, node_start(e))
            return uniq(out)
        it = st.iter
        if isinstance(st.target, ast.Name) and isinstance(it, ast.Call) and \
                isinstance(it.func, ast.Name) and it.func.id == 'range':
            return [Inst(RClass(int))]
        return []
    if k == 'with':
        out = []
        for it in b.node.items:
            ov = it.optional_vars
            if isinstance(ov, ast.Name) and ov.id == b.name:
                for v in infer(it.context_expr, b.scope, node_start(it.context_expr)):
                    if isinstance(v, Inst) and isinstance(v.cls, UClass):
                        ent = get_attr(v, '__enter__')
                        if ent:
                            for f in ent:
                                out += call_result(f, None, b.scope, None)
                            continue
                    out.append(v)
        return uniq(out)
    return []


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
    for fid, mapping in reversed(CALLCTX):
        if fid == id(func):
            m = mapping.get(arg.arg)
            if m is not None:
                if m[0] == 'vals':
                    return m[1]
                vals = infer(m[1], m[2], m[3])
                if vals:
                    return vals
            break
    if idx == 0 and isinstance(func, FUNC_NODES) and outer is not None \
            and outer.kind == 'class' and not is_decorated_with(func, 'staticmethod'):
        cls = UClass(outer.node, s.an)
        if is_decorated_with(func, 'classmethod'):
            return [cls]
        return [Inst(cls)]
    if idx == -1:
        return [Inst(RClass(tuple))]
    if idx == -3:
        return [Inst(RClass(dict))]
    if arg.annotation is not None and outer is not None:
        vals = infer_annotation(arg.annotation, outer, node_start(arg.annotation))
        if vals:
            return vals
    args = func.args
    allargs = list(getattr(args, 'posonlyargs', [])) + list(args.args)
    if idx is not None and idx >= 0 and outer is not None:
        nd = len(args.defaults)
        off = idx - (len(allargs) - nd)
        if 0 <= off < nd:
            d = args.defaults[off]
            return infer(d, outer, node_start(d))
    if idx == -2 and outer is not None:
        for a, d in zip(args.kwonlyargs, args.kw_defaults):
            if a is arg and d is not None:
                return infer(d, outer, node_start(d))
    return []


TYPING_ALIASES = {'List': list, 'Dict': dict, 'Set': set, 'FrozenSet': frozenset,
                  'Tuple': tuple, 'Type': type, 'DefaultDict': dict,
                  'Sequence': list, 'Iterable': list, 'Mapping': dict}


def _ann_name(n):
    if isinstance(n, ast.Name):
        return n.id
    if isinstance(n, ast.Attribute):
        return n.attr
    return None


def infer_annotation(ann, scope, pos):
    if ann is None:
        return []
    if isinstance(ann, ast.Constant):
        if ann.value is None:
            return [none_inst()]
        if isinstance(ann.value, str):
            try:
                e = ast.parse(ann.value.strip(), mode='eval').body
            except Exception:
                return []
            return infer_annotation(e, scope, pos)
        return []
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        return uniq(infer_annotation(ann.left, scope, pos) +
                    infer_annotation(ann.right, scope, pos))
    if isinstance(ann, ast.Subscript):
        nm = _ann_name(ann.value)
        sl = ann.slice
        if type(sl).__name__ == 'Index':
            sl = sl.value
        if nm == 'Optional':
            return uniq(infer_annotation(sl, scope, pos) + [none_inst()])
        if nm == 'Union':
            elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
            out = []
            for e in elts:
                out += infer_annotation(e, scope, pos)
            return uniq(out)
        if nm in ('ClassVar', 'Final', 'Annotated'):
            e = sl.elts[0] if isinstance(sl, ast.Tuple) else sl
            return infer_annotation(e, scope, pos)
        if nm in TYPING_ALIASES:
            return [Inst(RClass(TYPING_ALIASES[nm]))]
        return infer_annotation(ann.value, scope, pos)
    nm = _ann_name(ann)
    if nm in TYPING_ALIASES and isinstance(ann, (ast.Name, ast.Attribute)):
        vals = infer(ann, scope, pos)
        if not any(isinstance(v, (UClass,)) for v in vals):
            return [Inst(RClass(TYPING_ALIASES[nm]))]
    if nm == 'Any':
        return []
    return uniq([instance_of(v) for v in infer(ann, scope, pos)])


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


BINOP_DUNDER = {ast.Add: '__add__', ast.Sub: '__sub__', ast.Mult: '__mul__',
                ast.Div: '__truediv__', ast.FloorDiv: '__floordiv__',
                ast.Mod: '__mod__', ast.Pow: '__pow__', ast.MatMult: '__matmul__'}


@guarded
def infer(node, scope, pos):
    if isinstance(node, ast.Constant):
        return [Inst(RClass(type(node.value)))]
    if isinstance(node, ast.JoinedStr):
        return [Inst(RClass(str))]
    if isinstance(node, (ast.List, ast.ListComp)):
        return [Inst(RClass(list))]
    if isinstance(node, ast.Tuple):
        return [Inst(RClass(tuple))]
    if isinstance(node, (ast.Dict, ast.DictComp)):
        return [Inst(RClass(dict))]
    if isinstance(node, (ast.Set, ast.SetComp)):
        return [Inst(RClass(set))]
    if isinstance(node, ast.GeneratorExp):
        return [Inst(RClass(types.GeneratorType))]
    if isinstance(node, ast.Lambda):
        return [UFunc(node, scope.an)]
    if isinstance(node, ast.Name):
        ents = lookup_entries(scope, node.id, pos)
        if ents:
            out = []
            for b, cons in ents:
                out += infer_entry(b, cons)
            return uniq(out)
        v = builtin_value(node.id)
        return [v] if v is not None else []
    if isinstance(node, ast.Attribute):
        out = []
        for v in infer(node.value, scope, pos):
            out += get_attr(v, node.attr)
        return uniq(out)
    if isinstance(node, ast.Call):
        out = []
        for f in infer(node.func, scope, pos):
            out += call_result(f, node, scope, pos)
        return uniq(out)
    if isinstance(node, ast.BinOp):
        out = []
        ls = infer(node.left, scope, pos)
        rs = infer(node.right, scope, pos)
        for l in ls:
            if isinstance(l, Inst) and isinstance(l.cls, UClass):
                dn = BINOP_DUNDER.get(type(node.op))
                if dn:
                    for f in get_attr(l, dn):
                        out += call_result(f, None, scope, pos)
                continue
            for r in rs:
                if isinstance(l, Inst) and isinstance(r, Inst) and \
                        isinstance(l.cls, RClass) and isinstance(r.cls, RClass):
                    t = binop_type(l.cls.cls, r.cls.cls, node.op)
                    if t is not None:
                        out.append(Inst(RClass(t)))
        return uniq(out)
    if isinstance(node, ast.Compare):
        return [Inst(RClass(bool))]
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.Not):
            return [Inst(RClass(bool))]
        return infer(node.operand, scope, pos)
    if isinstance(node, ast.BoolOp):
        out = []
        for v in node.values:
            out += infer(v, scope, pos)
        return uniq(out)
    if isinstance(node, ast.IfExp):
        return uniq(infer(node.body, scope, pos) + infer(node.orelse, scope, pos))
    if isinstance(node, ast.NamedExpr):
        return infer(node.value, scope, pos)
    if isinstance(node, ast.Await):
        return []
    if isinstance(node, ast.Subscript):
        out = []
        for v in infer(node.value, scope, pos):
            if isinstance(v, Inst) and isinstance(v.cls, RClass):
                c = v.cls.cls
                if c in (str, bytes):
                    out.append(v)
                elif isinstance(node.slice, ast.Slice) and c in (list, tuple):
                    out.append(v)
            elif isinstance(v, Inst) and isinstance(v.cls, UClass):
                for f in get_attr(v, '__getitem__'):
                    out += call_result(f, None, scope, pos)
        return uniq(out)
    return []


def build_mapping(f, call, scope, pos):
    node = f.node
    args = node.args
    params = list(getattr(args, 'posonlyargs', [])) + list(args.args)
    mapping = {}
    offset = 0
    if f.self_val is not None and params:
        mapping[params[0].arg] = ('vals', [f.self_val])
        offset = 1
    if call is not None:
        for i, a in enumerate(call.args):
            if isinstance(a, ast.Starred):
                break
            j = i + offset
            if j < len(params):
                mapping[params[j].arg] = ('node', a, scope, pos)
        for kw in call.keywords:
            if kw.arg:
                mapping[kw.arg] = ('node', kw.value, scope, pos)
    return mapping


def call_function(f, call, scope, pos):
    CALLCTX.append((id(f.node), build_mapping(f, call, scope, pos)))
    try:
        return infer_return(f)
    finally:
        CALLCTX.pop()


def call_result(f, call, scope, pos):
    if f is None:
        return []
    if isinstance(f, UClass):
        return [Inst(f, (call, scope, pos) if call is not None else None)]
    if isinstance(f, RClass):
        v = instance_of(f)
        return [v] if v is not None else []
    if isinstance(f, UFunc):
        return call_function(f, call, scope, pos)
    if isinstance(f, Inst) and isinstance(f.cls, UClass):
        out = []
        for m in get_attr(f, '__call__'):
            if isinstance(m, UFunc):
                out += call_function(m, call, scope, pos)
        return uniq(out)
    if isinstance(f, RFunc):
        obj = f.obj
        if f.owner_cls is not None and f.attr:
            try:
                sample = fresh_sample(f.owner_cls)
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    res = getattr(sample, f.attr)()
                if inspect.ismodule(res):
                    return []
                v = classify(res)
                return [v] if v is not None else []
            except BaseException:
                pass
            r = METHOD_RET.get(f.attr, None)
            if r == 'same':
                return [Inst(RClass(f.owner_cls))]
            if r is not None:
                return [Inst(RClass(r))]
            return []
        name = getattr(obj, '__name__', None)
        if name in BUILTIN_RET:
            ok, bv = safe_getattr(builtins, name)
            if ok and bv is obj:
                return [Inst(RClass(BUILTIN_RET[name]))]
        if name == 'open':
            ok, bv = safe_getattr(builtins, 'open')
            if ok and bv is obj:
                return [Inst(RClass(io.TextIOWrapper))]
    return []


def iter_func_body(node):
    stack = list(node.body)
    while stack:
        n = stack.pop(0)
        yield n
        for c in ast.iter_child_nodes(n):
            if isinstance(c, SCOPE_DEF_NODES) or isinstance(c, ast.Lambda):
                continue
            stack.append(c)


_RET_GUARD = set()


def infer_return(f):
    node = f.node
    if id(node) in _RET_GUARD or len(_RET_GUARD) > 30:
        return []
    _RET_GUARD.add(id(node))
    try:
        return _infer_return(f)
    except RecursionError:
        return []
    finally:
        _RET_GUARD.discard(id(node))


def _infer_return(f):
    node = f.node
    s = f.an.scopes.get(id(node))
    if s is None:
        return []
    if isinstance(node, ast.Lambda):
        return infer(node.body, s, node_start(node.body))
    rets = []
    bare = False
    for n in iter_func_body(node):
        if isinstance(n, (ast.Yield, ast.YieldFrom)):
            return [Inst(RClass(types.GeneratorType))]
        if isinstance(n, ast.Return):
            if n.value is None:
                bare = True
            else:
                rets.append(n)
    if not rets and not bare and node.returns is not None and s.parent is not None:
        vals = infer_annotation(node.returns, s.parent, node_start(node.returns))
        if vals:
            return vals
    rets.sort(key=lambda r: (r.lineno, r.col_offset))
    out = []
    for r in rets:
        out += infer(r.value, s, node_start(r.value))
    if bare or not rets:
        out.append(none_inst())
    return uniq(out)


def class_bases(uc):
    s = uc.an.scopes.get(id(uc.node))
    parent = s.parent if s else uc.an.module_scope
    res = []
    for b in uc.node.bases:
        for v in infer(b, parent, (uc.node.lineno, uc.node.col_offset)):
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


def self_attr_assigns(uc):
    """Return {name: [(value, scope, stmt, target, method)]} for self.x
    assignments in the methods of a user class (in source order)."""
    res = {}
    for st in uc.node.body:
        if not isinstance(st, FUNC_NODES):
            continue
        if is_decorated_with(st, 'staticmethod') or is_decorated_with(st, 'classmethod'):
            continue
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
            elif isinstance(n, ast.AnnAssign):
                targets = [n.target]
                value = n.value if n.value is not None else ('ann', n.annotation)
            elif isinstance(n, ast.AugAssign):
                targets = [n.target]
                value = ('aug', None)
            for t in targets:
                collect_self_targets(t, value, selfname, s, n, st, res)
    for lst in res.values():
        lst.sort(key=lambda e: (e[2].lineno, e[2].col_offset))
    return res


def collect_self_targets(t, value, selfname, s, stmt, method, res):
    if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
            and t.value.id == selfname:
        res.setdefault(t.attr, []).append((value, s, stmt, t, method))
    elif isinstance(t, (ast.Tuple, ast.List)):
        vals = None
        if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(t.elts):
            vals = value.elts
        for e_i, e in enumerate(t.elts):
            collect_self_targets(e, vals[e_i] if vals else None, selfname, s,
                                 stmt, method, res)


def infer_self_attr(inst, entries):
    out = []
    for value, s, stmt, t, method in entries:
        if value is None or s is None:
            continue
        if isinstance(value, tuple):
            if value[0] == 'ann':
                out += infer_annotation(value[1], s.parent, node_start(value[1]))
            continue
        f = UFunc(method, s.an, inst)
        call = None
        cscope = cpos = None
        if method.name == '__init__' and inst is not None and inst.call is not None:
            call, cscope, cpos = inst.call
        CALLCTX.append((id(method), build_mapping(f, call, cscope, cpos)))
        try:
            out += infer(value, s, node_start(value))
        finally:
            CALLCTX.pop()
    return uniq(out)


def get_attr(v, name):
    if isinstance(v, RModule):
        ok, o = safe_getattr(v.mod, name)
        if ok:
            c = classify(o)
            return [c] if c is not None else []
        mname = getattr(v.mod, '__name__', None)
        if mname and hasattr(v.mod, '__path__'):
            m = runtime_import(mname + '.' + name)
            if m is not None:
                return [RModule(m)]
        return []
    if isinstance(v, SModule):
        ents = scope_entries(v.an.module_scope, name, None)
        if ents:
            out = []
            for b, cons in ents:
                out += infer_entry(b, cons)
            return uniq(out)
        if v.pkgdir:
            m = v.an.find_local(v.pkgdir, name)
            return [m] if m is not None else []
        return []
    if isinstance(v, RClass):
        ok, o = safe_getattr(v.cls, name)
        c = classify(o) if ok else None
        return [c] if c is not None else []
    if isinstance(v, Inst):
        c = v.cls
        if isinstance(c, RClass):
            r = runtime_inst_attr(c.cls, name)
            return [r] if r is not None else []
        return user_member(c, name, v)
    if isinstance(v, UClass):
        return user_member(v, name, None)
    if isinstance(v, (RFunc, UFunc)):
        obj = v.obj if isinstance(v, RFunc) else (lambda: None)
        ok, o = safe_getattr(obj, name)
        c = classify(o) if ok else None
        return [c] if c is not None else []
    return []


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


def bind_member(val, b, inst, owner):
    if not (isinstance(val, UFunc) and b.kind == 'def' and isinstance(val.node, FUNC_NODES)):
        return [val]
    node = val.node
    if is_decorated_with(node, 'staticmethod'):
        return [val]
    if is_decorated_with(node, 'classmethod'):
        cls = inst.cls if inst is not None else owner
        return [UFunc(node, val.an, cls)]
    if inst is not None:
        if is_decorated_with(node, 'property') or is_decorated_with(node, 'cached_property'):
            return call_function(UFunc(node, val.an, inst), None, None, None)
        return [UFunc(node, val.an, inst)]
    return [val]


def class_member_entries(c, name):
    s = c.an.scopes.get(id(c.node))
    if s is None:
        return []
    return scope_entries(s, name, None)


def user_member(uc, name, inst):
    chain = mro(uc)
    for c in chain:
        if isinstance(c, UClass):
            ents = class_member_entries(c, name)
            if ents:
                out = []
                for b, cons in ents:
                    for val in infer_entry(b, cons):
                        out += bind_member(val, b, inst, uc)
                return uniq(out)
        elif c.cls is not object:
            ok, o = safe_getattr(c.cls, name)
            if ok:
                r = runtime_inst_attr(c.cls, name) if inst is not None else classify(o)
                return [r] if r is not None else []
    if inst is not None:
        for c in chain:
            if isinstance(c, UClass):
                attrs = self_attr_assigns(c)
                if name in attrs:
                    return infer_self_attr(inst, attrs[name])
    return []


# ---------------------------------------------------------------------------
# Attribute listing
# ---------------------------------------------------------------------------

def describe_binding(b):
    if b.kind == 'param':
        return 'param', 'param ' + b.name
    v = first(infer_binding(b))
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
        if v.pkgdir:
            for n in local_modules(v.pkgdir):
                out.setdefault(n, ('module', 'module ' + n))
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
                    for n, entries in self_attr_assigns(c).items():
                        if n in out:
                            continue
                        out[n] = describe(first(infer_self_attr(v, entries)), n)
        return out
    if isinstance(v, (RFunc, UFunc)):
        obj = v.obj if isinstance(v, RFunc) else (lambda: None)

        def g(n):
            ok, o = safe_getattr(obj, n)
            return classify(o) if ok else None
        return runtime_items(obj, safe_dir(obj), g)
    return {}


def exported_items(mod):
    """Names offered by `from mod import ...`."""
    if isinstance(mod, SModule):
        all_ = module_all(mod.an)
        if all_ is None:
            return attr_items(mod)
        binds = mod.an.module_scope.last_bindings()
        out = {}
        for n in all_:
            if n in binds:
                out[n] = describe_binding(binds[n])
            else:
                out[n] = describe(first(get_attr(mod, n)), n)
        return out
    if isinstance(mod, RModule):
        all_ = getattr(mod.mod, '__all__', None)
        if isinstance(all_, (list, tuple)):
            out = {}
            for n in all_:
                if isinstance(n, str):
                    ok, o = safe_getattr(mod.mod, n)
                    out[n] = describe(classify(o) if ok else None, n)
            return out
    return attr_items(mod)


def merged_attr_items(vals):
    out = {}
    for v in vals:
        for k, d in attr_items(v).items():
            out.setdefault(k, d)
    return out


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
        names |= local_modules(project_root(an.dir))
        names |= stdlib_top_modules()
    return {n: ('module', 'module ' + n) for n in names if n.isidentifier()}


def _has_python(d, depth=0):
    """True if directory d (a potential namespace package) holds Python code."""
    if depth > 4:
        return False
    try:
        entries = os.listdir(d)
    except OSError:
        return False
    for f in entries:
        p = os.path.join(d, f)
        if f.endswith('.py') and os.path.isfile(p):
            return True
    for f in entries:
        p = os.path.join(d, f)
        if f.isidentifier() and f != '__pycache__' and os.path.isdir(p) and \
                _has_python(p, depth + 1):
            return True
    return False


def local_modules(d):
    res = set()
    try:
        for f in os.listdir(d):
            p = os.path.join(d, f)
            if f.endswith('.py') and os.path.isfile(p):
                if f[:-3].isidentifier() and f[:-3] not in ('__init__', '__main__'):
                    res.add(f[:-3])
            elif os.path.isdir(p) and f.isidentifier() and f != '__pycache__' and (
                    os.path.isfile(os.path.join(p, '__init__.py')) or _has_python(p)):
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
        items = exported_items(mod) if mod is not None else {}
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
                base = an.dir
                for _ in range(level - 1):
                    base = os.path.dirname(base)
                items = {n: ('module', 'module ' + n)
                         for n in (local_modules(base) if within_root(base) else ())}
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
        vals = infer_expr_at(expr, scope, (line, col))
        if not vals:
            return []
        items = merged_attr_items(vals)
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



def merged_infer(expr, scope, pos):
    return infer(expr, scope, pos)


# ---------------------------------------------------------------------------
# Definitions (infer / goto)
# ---------------------------------------------------------------------------

ROOT = [None]


def rel_path(p):
    p = os.path.abspath(p)
    root = ROOT[0] or os.path.dirname(p)
    try:
        r = os.path.relpath(p, root)
    except ValueError:
        r = p
    return r.replace(os.sep, '/')


def module_name(an):
    path = os.path.abspath(an.path)
    root = ROOT[0]
    if root and within_root(path):
        rel = os.path.relpath(path, root)
        parts = rel.replace(os.sep, '/').split('/')
        if parts[-1] == '__init__.py':
            parts = parts[:-1]
        elif parts[-1].endswith('.py'):
            parts[-1] = parts[-1][:-3]
        if parts and all(p.isidentifier() for p in parts):
            return '.'.join(parts)
    base = os.path.basename(path)
    if base == '__init__.py':
        return os.path.basename(os.path.dirname(path))
    return base[:-3] if base.endswith('.py') else base


def scope_qual(s):
    parts = []
    while s is not None:
        if s.kind in ('class', 'function'):
            parts.append(s.node.name)
        s = s.parent
    return list(reversed(parts))


def full_name_for(an, scope, name):
    return '.'.join([module_name(an)] + scope_qual(scope) + [name])


def src_line(an, lineno):
    if 1 <= lineno <= len(an.lines):
        return an.lines[lineno - 1]
    return ''


def def_name_col(an, node):
    line = src_line(an, node.lineno)
    kw = 'class' if isinstance(node, ast.ClassDef) else 'def'
    m = re.compile(r'\b' + kw + r'\s+(' + re.escape(node.name) + r')\b').search(
        line, node.col_offset)
    return m.start(1) if m else node.col_offset


def stmt_text(an, node, first_line=False):
    try:
        lines = an.lines
        sl, sc = node.lineno, node.col_offset
        el, ec = node_end(node)
        if sl == el:
            seg = lines[sl - 1][sc:ec]
        else:
            seg = '\n'.join([lines[sl - 1][sc:]] + lines[sl:el - 1] + [lines[el - 1][:ec]])
    except Exception:
        try:
            seg = ast.unparse(node)
        except Exception:
            seg = ''
    if first_line:
        seg = seg.split('\n', 1)[0].rstrip()
        if seg.endswith(':'):
            seg = seg[:-1].rstrip()
    return re.sub(r'\s+', ' ', seg).strip()


def func_params_text(an, node):
    lines = an.lines
    try:
        li = node.lineno - 1
        col = def_name_col(an, node) + len(node.name)
        text = '\n'.join(lines[li:(node.body[0].lineno if node.body else li + 1)])
        i = text.index('(', col)
    except Exception:
        try:
            return ast.unparse(node.args)
        except Exception:
            return ''
    depth = 0
    q = None
    j = i
    while j < len(text):
        c = text[j]
        if q:
            if c == '\\':
                j += 2
                continue
            if c == q:
                q = None
        elif c in '\'"':
            q = c
        elif c in '([{':
            depth += 1
        elif c in ')]}':
            depth -= 1
            if depth == 0:
                break
        j += 1
    inner = text[i + 1:j]
    inner = '\n'.join(l.split('#', 1)[0] if '#' in l and '"' not in l and "'" not in l
                      else l for l in inner.split('\n'))
    inner = re.sub(r'\s+', ' ', inner).strip()
    if inner.endswith(','):
        inner = inner[:-1].rstrip()
    inner = inner.replace('( ', '(').replace(' )', ')')
    return inner


def docstring_of(node):
    try:
        return ast.get_docstring(node) or ''
    except Exception:
        return ''


def mkdef(name, typ, full, path, line, col, desc, doc):
    return {'name': name, 'type': typ, 'full_name': full, 'module_path': path,
            'line': line, 'column': col, 'description': desc, 'docstring': doc}


def _parent_scope_of(an, node):
    s = an.scopes.get(id(node))
    return s.parent if s is not None else an.module_scope


def _rt_name(obj):
    return getattr(obj, '__name__', None) or type(obj).__name__


def _rt_full(obj):
    mod = getattr(obj, '__module__', None) or 'builtins'
    qn = getattr(obj, '__qualname__', None) or _rt_name(obj)
    return mod + '.' + qn


def value_def(v):
    if isinstance(v, (UClass, Inst)) and isinstance(v if isinstance(v, UClass) else v.cls,
                                                   UClass):
        uc = v if isinstance(v, UClass) else v.cls
        an, node = uc.an, uc.node
        full = full_name_for(an, _parent_scope_of(an, node), node.name)
        if isinstance(v, Inst):
            return mkdef(node.name, 'instance', full, rel_path(an.path), node.lineno,
                         def_name_col(an, node), 'instance of ' + node.name,
                         docstring_of(node))
        return mkdef(node.name, 'class', full, rel_path(an.path), node.lineno,
                     def_name_col(an, node), 'class ' + node.name, docstring_of(node))
    if isinstance(v, UFunc):
        an, node = v.an, v.node
        if isinstance(node, ast.Lambda):
            s = an.scopes.get(id(node))
            return mkdef('<lambda>', 'function',
                         full_name_for(an, s.parent if s else an.module_scope, '<lambda>'),
                         rel_path(an.path), node.lineno, node.col_offset, 'lambda', '')
        full = full_name_for(an, _parent_scope_of(an, node), node.name)
        return mkdef(node.name, 'function', full, rel_path(an.path), node.lineno,
                     def_name_col(an, node),
                     'def %s(%s)' % (node.name, func_params_text(an, node)),
                     docstring_of(node))
    if isinstance(v, Inst) and isinstance(v.cls, RClass):
        cls = v.cls.cls
        if cls is NONE_T:
            name, full = 'None', 'builtins.None'
        else:
            name, full = _rt_name(cls), _rt_full(cls)
        return mkdef(name, 'instance', full, '', 0, 0, 'instance of ' + name, '')
    if isinstance(v, RClass):
        name = _rt_name(v.cls)
        return mkdef(name, 'class', _rt_full(v.cls), '', 0, 0, 'class ' + name, '')
    if isinstance(v, RFunc):
        name = _rt_name(v.obj)
        try:
            sig = str(inspect.signature(v.obj))
            params = sig[1:sig.rindex(')')]
        except Exception:
            params = '...'
        return mkdef(name, 'function', _rt_full(v.obj), '', 0, 0,
                     'def %s(%s)' % (name, params), '')
    if isinstance(v, RModule):
        name = getattr(v.mod, '__name__', 'module')
        return mkdef(name.split('.')[-1], 'module', name, '', 0, 0, 'module ' + name, '')
    if isinstance(v, SModule):
        an = v.an
        name = module_name(an)
        doc = docstring_of(an.tree) if not isinstance(an, EmptyAnalyzer) else ''
        return mkdef(name, 'module', name, rel_path(an.path), 1, 0, 'module ' + name, doc)
    return None


def import_spans(an, stmt):
    """Return list of (kind, alias_index, part_index, line, col, text) identifier
    tokens for an import statement (kind: 'mod', 'name', 'as')."""
    text_lines = an.lines[stmt.lineno - 1:node_end(stmt)[0]]
    toks = []
    for li, l in enumerate(text_lines):
        start = stmt.col_offset if li == 0 else 0
        code = l
        for m in re.finditer(r'[A-Za-z_]\w*|#.*', code[start:] if li == 0 else code):
            if m.group(0).startswith('#'):
                break
            toks.append((stmt.lineno + li, m.start() + start, m.group(0)))
    out = []
    i = 0

    def take(expect=None):
        nonlocal i
        if i < len(toks) and (expect is None or toks[i][2] == expect):
            i += 1
            return toks[i - 1]
        return None
    if isinstance(stmt, ast.ImportFrom):
        take('from')
        if stmt.module:
            for k, part in enumerate(stmt.module.split('.')):
                t = take()
                if t:
                    out.append(('mod', -1, k, t[0], t[1], t[2]))
        take('import')
    else:
        take('import')
    for ai, a in enumerate(stmt.names):
        if a.name == '*':
            continue
        for k, part in enumerate(a.name.split('.')):
            t = take()
            if t:
                out.append(('name', ai, k, t[0], t[1], t[2]))
        if a.asname:
            take('as')
            t = take()
            if t:
                out.append(('as', ai, 0, t[0], t[1], t[2]))
    return out


def import_binding_pos(an, b):
    stmt = b.node
    try:
        spans = import_spans(an, stmt)
    except Exception:
        spans = []
    for kind, ai, k, line, col, text in spans:
        if kind == 'as' and text == b.name:
            return line, col
    for kind, ai, k, line, col, text in spans:
        if kind == 'name' and k == 0 and text == b.name and not stmt.names[ai].asname:
            return line, col
    return stmt.lineno, stmt.col_offset


def binding_def(b):
    an = b.scope.an
    if b.kind in ('def', 'class'):
        v = UFunc(b.node, an) if b.kind == 'def' else UClass(b.node, an)
        return value_def(v)
    path = rel_path(an.path)
    full = full_name_for(an, b.scope, b.name)
    if b.kind in ('import', 'from', 'starname'):
        line, col = import_binding_pos(an, b)
        v = first(infer_binding(b))
        typ = describe(v, b.name)[0] if v is not None else 'module'
        if typ == 'statement':
            typ = 'instance' if v is not None else 'module'
        if b.kind == 'import':
            full = b.extra
        elif b.kind == 'from':
            modname, level, name = b.extra
            full = (modname + '.' + name) if modname else name
            if level:
                mod = an.import_value(modname, level)
                if isinstance(mod, SModule):
                    full = module_name(mod.an) + '.' + name
        else:
            mod, name = b.extra
            vd = value_def(mod)
            full = (vd['full_name'] + '.' + name) if vd else name
        return mkdef(b.name, typ, full, path, line, col, stmt_text(an, b.node), '')
    if b.kind == 'param':
        arg = b.value
        return mkdef(b.name, 'param', full, path, arg.lineno, arg.col_offset,
                     'param ' + b.name, '')
    line, col = b.line, b.col
    node = b.node
    if b.kind == 'except':
        m = re.compile(r'\bas\s+(' + re.escape(b.name) + r')\b').search(src_line(an, line))
        if m:
            col = m.start(1)
    elif b.kind == 'match':
        m = re.compile(r'\b(' + re.escape(b.name) + r')\b').search(src_line(an, line), col)
        if m:
            col = m.start(1)
    val = getattr(node, 'value', None) if b.kind in ('assign', 'ann', 'aug', 'walrus') else None
    if isinstance(val, ast.AST):
        desc = stmt_text(an, val)
    else:
        desc = stmt_text(an, node, first_line=True)
    return mkdef(b.name, 'statement', full, path, line, col, desc, '')


FOLLOW = [False]
IMPORT_KINDS = ('import', 'from', 'starname')


def follow_binding(b, seen=None):
    """Follow an import binding to its final definition.  Returns a list of
    definitions, or None when the chain ends in an unresolvable module."""
    if b.kind not in IMPORT_KINDS:
        return [binding_def(b)]
    if seen is None:
        seen = set()
    key = (b.scope.an.path, b.line, b.col, b.name)
    if key in seen or len(seen) > 100:
        return None
    seen.add(key)
    an = b.scope.an
    if b.kind == 'import':
        v = an.import_value(b.extra)
        if isinstance(v, SModule):
            return [value_def(v)]
        return None
    if b.kind == 'from':
        modname, level, name = b.extra
        mod = an.import_value(modname, level)
    else:
        mod, name = b.extra
    return follow_member(mod, name, seen)


def follow_member(mod, name, seen):
    if not isinstance(mod, SModule):
        return None
    ents = scope_entries(mod.an.module_scope, name, None)
    if ents:
        out = []
        done = set()
        for b, _ in ents:
            if id(b) in done:
                continue
            done.add(id(b))
            r = follow_binding(b, seen)
            if r:
                out += r
        return out or None
    if mod.pkgdir:
        m = mod.an.find_local(mod.pkgdir, name)
        if isinstance(m, SModule):
            return [value_def(m)]
    return None


def goto_binding_defs(b):
    if FOLLOW[0] and b.kind in IMPORT_KINDS:
        r = follow_binding(b)
        if r:
            return r
    return [binding_def(b)]


def self_attr_def(uc, name, entry):
    value, s, stmt, t, method = entry
    an = uc.an
    line, col = node_end(t)
    col = col - len(name)
    full = full_name_for(an, _parent_scope_of(an, uc.node), uc.node.name) + '.' + name
    if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and stmt.value is not None:
        desc = stmt_text(an, stmt.value)
    else:
        desc = stmt_text(an, stmt, first_line=True)
    return mkdef(name, 'statement', full, rel_path(an.path), line, col, desc, '')


def attr_goto_defs(v, name):
    if isinstance(v, SModule):
        ents = scope_entries(v.an.module_scope, name, None)
        if ents:
            out = []
            for b, _ in ents:
                out += goto_binding_defs(b)
            return out
        if v.pkgdir:
            m = v.an.find_local(v.pkgdir, name)
            return [value_def(m)] if m is not None else []
        return []
    uc = None
    if isinstance(v, UClass):
        uc = v
    elif isinstance(v, Inst) and isinstance(v.cls, UClass):
        uc = v.cls
    if uc is not None:
        chain = mro(uc)
        for c in chain:
            if isinstance(c, UClass):
                ents = class_member_entries(c, name)
                if ents:
                    return [binding_def(b) for b, _ in ents]
            elif c.cls is not object:
                ok, _ = safe_getattr(c.cls, name)
                if ok:
                    return [d for d in (value_def(x) for x in get_attr(v, name)) if d]
        if isinstance(v, Inst):
            for c in chain:
                if isinstance(c, UClass):
                    attrs = self_attr_assigns(c)
                    if name in attrs:
                        return [self_attr_def(c, name, e) for e in attrs[name]
                                if not (isinstance(e[0], tuple) and e[0][0] == 'aug')]
        return []
    return [d for d in (value_def(x) for x in get_attr(v, name)) if d]


# -- cursor resolution ------------------------------------------------------

def scope_of_node(an, target):
    """Return the Scope in which the expression/node `target` is evaluated."""
    def rec(node, s):
        if node is target:
            return s
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            inner = an.scopes.get(id(node), s)
            a = node.args
            outer_parts = list(getattr(node, 'decorator_list', []))
            outer_parts += list(a.defaults) + [d for d in a.kw_defaults if d]
            if getattr(node, 'returns', None) is not None:
                outer_parts.append(node.returns)
            for x in list(getattr(a, 'posonlyargs', [])) + a.args + a.kwonlyargs + \
                    [a.vararg, a.kwarg]:
                if x is None:
                    continue
                if x is target:
                    return inner
                if x.annotation is not None:
                    outer_parts.append(x.annotation)
            for p in outer_parts:
                r = rec(p, s)
                if r is not None:
                    return r
            body = node.body if isinstance(node.body, list) else [node.body]
            for c in body:
                r = rec(c, inner)
                if r is not None:
                    return r
            return None
        if isinstance(node, ast.ClassDef):
            inner = an.scopes.get(id(node), s)
            for p in list(node.decorator_list) + list(node.bases) + \
                    [k.value for k in node.keywords]:
                r = rec(p, s)
                if r is not None:
                    return r
            for c in node.body:
                r = rec(c, inner)
                if r is not None:
                    return r
            return None
        if isinstance(node, COMP_NODES):
            inner = an.scopes.get(id(node), s)
            gens = node.generators
            if gens:
                r = rec(gens[0].iter, s)
                if r is not None:
                    return r
            for c in ast.iter_child_nodes(node):
                if gens and c is gens[0]:
                    for cc in [c.target] + list(c.ifs):
                        r = rec(cc, inner)
                        if r is not None:
                            return r
                    continue
                r = rec(c, inner)
                if r is not None:
                    return r
            return None
        for c in ast.iter_child_nodes(node):
            r = rec(c, s)
            if r is not None:
                return r
        return None
    return rec(an.tree, an.module_scope) or an.module_scope


def node_at(an, line, col):
    cands = []
    for n in ast.walk(an.tree):
        if isinstance(n, ast.Name):
            if n.lineno == line and n.end_lineno == line:
                cands.append((n.col_offset, n.end_col_offset, 'name', n, None))
        elif isinstance(n, ast.Attribute):
            el, ec = node_end(n)
            if el == line:
                cands.append((ec - len(n.attr), ec, 'attr', n, None))
        elif isinstance(n, (SCOPE_DEF_NODES)):
            if n.lineno == line:
                c = def_name_col(an, n)
                cands.append((c, c + len(n.name), 'def', n, None))
        elif isinstance(n, ast.arg):
            if n.lineno == line:
                cands.append((n.col_offset, n.col_offset + len(n.arg), 'arg', n, None))
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            if n.lineno <= line <= node_end(n)[0]:
                try:
                    spans = import_spans(an, n)
                except Exception:
                    spans = []
                for sp in spans:
                    if sp[3] == line:
                        cands.append((sp[4], sp[4] + len(sp[5]), 'import', n, sp))
        elif isinstance(n, ast.ExceptHandler) and n.name and n.lineno == line:
            m = re.compile(r'\bas\s+(' + re.escape(n.name) + r')\b').search(src_line(an, line))
            if m:
                cands.append((m.start(1), m.end(1), 'except', n, None))
    for strict in (True, False):
        for c in cands:
            if (c[0] <= col < c[1]) if strict else (col == c[1]):
                return c
    return None


def find_binding(scope, name, kinds, pred):
    for b in scope.all_bindings():
        if b.name == name and b.kind in kinds and pred(b):
            return b
    return None


def resolve_cursor(an, line, col, mode):
    c = node_at(an, line, col)
    if c is None:
        return None
    _, _, kind, n, extra = c
    if kind == 'name':
        scope = scope_of_node(an, n)
        if isinstance(n.ctx, ast.Store):
            b = None
            for s in _walk_up(scope):
                b = find_binding(s, n.id, ('assign', 'ann', 'aug', 'for', 'with', 'walrus',
                                           'comp', 'match'),
                                 lambda b: b.line == n.lineno and b.col == n.col_offset)
                if b is not None:
                    break
            if b is not None:
                if mode == 'goto':
                    return [binding_def(b)]
                vals = infer_binding(b)
                if b.kind == 'aug':
                    vals = infer(b.node.value, scope, node_start(b.node.value))
                return [value_def(v) for v in vals]
        pos = (n.lineno, n.col_offset)
        ents = lookup_entries(scope, n.id, pos)
        if mode == 'goto':
            if ents:
                seen = set()
                out = []
                for b, _ in ents:
                    if id(b) not in seen:
                        seen.add(id(b))
                        out += goto_binding_defs(b)
                return out
            v = builtin_value(n.id)
            return [value_def(v)] if v is not None else []
        return [value_def(v) for v in infer(n, scope, pos)]
    if kind == 'attr':
        scope = scope_of_node(an, n)
        pos = (n.lineno, n.col_offset)
        bases = infer(n.value, scope, pos)
        if mode == 'goto':
            out = []
            for v in bases:
                out += attr_goto_defs(v, n.attr)
            return out
        out = []
        for v in bases:
            out += get_attr(v, n.attr)
        return [value_def(v) for v in uniq(out)]
    if kind == 'def':
        v = UClass(n, an) if isinstance(n, ast.ClassDef) else UFunc(n, an)
        return [value_def(v)]
    if kind == 'arg':
        scope = scope_of_node(an, n)
        b = find_binding(scope, n.arg, ('param',), lambda b: b.value is n)
        if b is None:
            return []
        if mode == 'goto':
            return [binding_def(b)]
        return [value_def(v) for v in infer_param(b)]
    if kind == 'except':
        scope = scope_of_node(an, n)
        b = find_binding(scope, n.name, ('except',), lambda b: b.node is n)
        if b is None:
            return []
        if mode == 'goto':
            return [binding_def(b)]
        return [value_def(v) for v in infer_binding(b)]
    if kind == 'import':
        scope = scope_of_node(an, n)
        skind, ai, k, _, _, text = extra
        if skind == 'mod':
            parts = n.module.split('.')[:k + 1]
            if n.level:
                v = an.import_value('.'.join(parts), n.level)
            else:
                v = an.import_value('.'.join(parts))
            return [value_def(v)] if v is not None else []
        alias = n.names[ai]
        if isinstance(n, ast.Import) and skind == 'name' and \
                (alias.asname or k > 0):
            v = an.import_value('.'.join(alias.name.split('.')[:k + 1]))
            return [value_def(v)] if v is not None else []
        bname = alias.asname or (alias.name.split('.')[0] if isinstance(n, ast.Import)
                                 else alias.name)
        if skind == 'name' and isinstance(n, ast.ImportFrom) and alias.asname:
            mod = an.import_value(n.module or '', n.level or 0)
            vals = get_attr(mod, alias.name) if mod is not None else []
            if mode == 'goto':
                return [value_def(v) for v in vals]
            return [value_def(v) for v in vals]
        b = find_binding(scope, bname, ('import', 'from'), lambda b: b.node is n)
        if b is None:
            return []
        if mode == 'goto':
            return goto_binding_defs(b)
        return [value_def(v) for v in infer_binding(b)]
    return None


def _walk_up(scope):
    s = scope
    while s is not None:
        yield s
        s = s.parent


def navigate(path, text, line, col, mode):
    an = Analyzer(path, text)
    res = resolve_cursor(an, line, col, mode)
    if res is None:
        raise Fail('no name at cursor position')
    out = []
    seen = set()
    for d in res:
        if d is None:
            continue
        key = json.dumps(d, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    out.sort(key=lambda d: (d['module_path'], d['line'], d['column']))
    return out


def read_source(path):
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
    return text.replace('\r\n', '\n').replace('\r', '\n')


COMMANDS = ('complete', 'infer', 'goto')


def main(argv):
    args = argv[1:]
    fuzzy = False
    project = None
    pos = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == '--fuzzy':
            fuzzy = True
        elif a == '--follow-imports':
            FOLLOW[0] = True
        elif a == '--project':
            if i + 1 >= len(args):
                raise Fail('--project requires a directory')
            project = args[i + 1]
            i += 1
        elif a.startswith('--project='):
            project = a.split('=', 1)[1]
        else:
            pos.append(a)
        i += 1
    if len(pos) != 4 or pos[0] not in COMMANDS:
        raise Fail('usage: sith.py {complete,infer,goto} <file> <line> <col> '
                   '[--fuzzy] [--follow-imports] [--project DIR]')
    cmd, path = pos[0], pos[1]
    try:
        line = int(pos[2])
        col = int(pos[3])
    except ValueError:
        raise Fail('line and column must be integers')
    text = read_source(path)
    lines = text.split('\n')
    if line < 1 or line > len(lines):
        raise Fail('line out of range')
    if col < 0 or col > len(lines[line - 1]):
        raise Fail('column out of range')
    if project is not None:
        if not os.path.isdir(project):
            raise Fail('project directory not found: %s' % project)
        ROOT[0] = os.path.abspath(project)
    else:
        ROOT[0] = os.path.dirname(os.path.abspath(path))
    # avoid importing from the tool's own directory
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if p and os.path.abspath(p) != here]
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
    if cmd == 'complete':
        comps = complete(path, text, line, col, fuzzy)
        sys.stdout.write(json.dumps({'completions': comps}, separators=(',', ':')) + '\n')
        return 0
    defs = navigate(path, text, line, col, cmd)
    sys.stdout.write(json.dumps({'definitions': defs}, separators=(',', ':')) + '\n')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv))
    except Fail as e:
        sys.stderr.write('error: %s\n' % e)
        sys.exit(1)
