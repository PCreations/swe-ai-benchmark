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


class NSVal(V):
    """A value known only from an interpreter namespace."""
    kind = 'ns'

    def __init__(self, key, entry):
        self.key = key
        self.entry = entry
        self.name = entry.get('name') or key
        self.type = entry.get('type') or 'object'


NAMESPACES = []      # list of dicts: name -> entry
MAIN_PATH = [None]   # file analyzed by the current command


def ns_lookup(name, scope=None):
    if not NAMESPACES:
        return None
    if scope is not None and MAIN_PATH[0] is not None and \
            getattr(scope.an, 'path', None) != MAIN_PATH[0]:
        return None
    for ns in NAMESPACES:
        if name in ns:
            return NSVal(name, ns[name])
    return None


def ns_builtin_type(v):
    t = getattr(builtins, v.type, None)
    if isinstance(t, type) and v.type not in ('object', 'type'):
        return t
    return None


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
    if isinstance(val, NSVal):
        return val.type, val.type + ' (runtime)'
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


# effective settings (defaults, overridden by project config, then --setting)
SETTINGS = {'case_insensitive': True, 'dynamic_params': True, 'smart_sys_path': True,
            'add_bracket': False}
# project configuration (loaded from <root>/.sith/project.json)
PROJECT_CFG = {'environment_path': '', 'sys_path': [], 'added_sys_path': [],
               'smart_sys_path': True}


def _cfg_paths(key):
    root = ROOT[0] or os.getcwd()
    out = []
    for p in PROJECT_CFG.get(key) or []:
        if not isinstance(p, str) or not p:
            continue
        p = os.path.expanduser(p)
        if not os.path.isabs(p):
            p = os.path.join(root, p)
        out.append(os.path.normpath(os.path.abspath(p)))
    return out


def search_paths(default):
    """Import roots for absolute imports, in priority order."""
    explicit = _cfg_paths('sys_path')
    if explicit:
        paths = explicit
    elif SETTINGS['smart_sys_path']:
        paths = [project_root(default)]
    else:
        paths = []
    for p in _cfg_paths('added_sys_path'):
        if p not in paths:
            paths.append(p)
    return paths


def _path_within(path, root):
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def within_root(path):
    root = ROOT[0]
    if root is None:
        return True
    path = os.path.abspath(path)
    if _path_within(path, root):
        return True
    return any(_path_within(path, p) for p in _cfg_paths('sys_path') +
               _cfg_paths('added_sys_path'))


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
    is_stub = False

    def __init__(self, path, text, cursor=None):
        self.path = os.path.abspath(path)
        _ANALYZERS[self.path] = self
        self.is_stub = self.path.endswith('.pyi')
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
                if os.path.isdir(d) and os.path.isfile(os.path.join(d, '__init__.pyi')):
                    return SModule(analyzer_for(os.path.join(d, '__init__.pyi')), d)
                if os.path.isfile(f + 'i'):
                    return SModule(analyzer_for(f + 'i'))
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
        empty = None
        for base in search_paths(self.dir):
            v = self.find_local(base, dotted)
            if v is not None:
                if not isinstance(v.an, EmptyAnalyzer):
                    return v
                if empty is None:
                    empty = v
        if empty is not None:
            return empty
        sd = os.path.join(project_root(self.dir), 'stubs')
        if os.path.isdir(sd):
            v = self.find_local(sd, dotted)
            if v is not None and not isinstance(v.an, EmptyAnalyzer):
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
    if isinstance(v, NSVal):
        return ('ns', v.key)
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
    if k == 'ann' and an.is_stub and b.value is None:
        return infer_annotation(b.node.annotation, b.scope, None)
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
    in_call = False
    for fid, mapping in reversed(CALLCTX):
        if fid == id(func):
            in_call = True
            m = mapping.get(arg.arg)
            if m is not None:
                if m[0] == 'vals':
                    return m[1]
                vals = infer(m[1], m[2], m[3])
                if vals:
                    return vals
            break
    if idx not in (-1, -3) and isinstance(func, FUNC_NODES):
        sarg = stub_param(s.an, func, arg.arg)
        if sarg is not None and sarg[0].annotation is not None:
            vals = convert_stub_vals(infer_annotation(
                sarg[0].annotation, sarg[1], None))
            if vals:
                return vals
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
    dyn = []
    if DYNAMIC[0] and not in_call and arg.annotation is None and \
            isinstance(func, FUNC_NODES):
        dyn = dynamic_param(b)
    args = func.args
    allargs = list(getattr(args, 'posonlyargs', [])) + list(args.args)
    if idx is not None and idx >= 0 and outer is not None:
        nd = len(args.defaults)
        off = idx - (len(allargs) - nd)
        if 0 <= off < nd:
            d = args.defaults[off]
            return uniq(dyn + infer(d, outer, node_start(d)))
    if idx == -2 and outer is not None:
        for a, d in zip(args.kwonlyargs, args.kw_defaults):
            if a is arg and d is not None:
                return uniq(dyn + infer(d, outer, node_start(d)))
    return dyn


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
            return infer_annotation(e, scope, None)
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
        if v is None:
            v = ns_lookup(node.id, scope)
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
    sd = stub_func_defs(f.an, node)
    if sd:
        sb = sd[-1]
        if sb.node.returns is not None:
            vals = convert_stub_vals(infer_annotation(
                sb.node.returns, sb.scope, None))
            if vals:
                return vals
    if getattr(f.an, 'is_stub', False):
        if node.returns is not None and s.parent is not None:
            return convert_stub_vals(infer_annotation(node.returns, s.parent, None))
        return []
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
    if isinstance(v, NSVal):
        t = ns_builtin_type(v)
        if t is not None:
            return get_attr(Inst(RClass(t)), name)
        return []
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
        sv = stub_member_vals(v.an, v.an.module_scope, [], name)
        if sv is not None:
            return sv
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
            cs = c.an.scopes.get(id(c.node))
            if cs is not None:
                sv = stub_member_vals(c.an, cs, scope_qual(cs), name, inst, uc)
                if sv is not None:
                    return sv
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
    if isinstance(v, NSVal):
        out = {}
        t = ns_builtin_type(v)
        if t is not None and v.type not in ('function', 'module'):
            out.update(attr_items(Inst(RClass(t))))
        for a in v.entry.get('attributes') or []:
            if isinstance(a, str) and a.isidentifier():
                out.setdefault(a, ('attribute', 'attribute (runtime)'))
        return out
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
        st = stub_scope_for(v.an, [])
        if st is not None:
            for n, b in st.last_bindings().items():
                if not n.startswith('_') and b.kind not in IMPORT_KINDS:
                    out[n] = describe_binding(b)
        for n, b in v.an.module_scope.last_bindings().items():
            if n in out:
                continue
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
                st = stub_scope_for(c.an, scope_qual(s))
                if st is not None:
                    for n, b in st.last_bindings().items():
                        if n not in out:
                            out[n] = describe_binding(b)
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
    if SETTINGS['case_insensitive']:
        nl, pl = name.lower(), prefix.lower()
    else:
        nl, pl = name, prefix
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
        comp = name[len(prefix):]
        if SETTINGS['add_bracket'] and typ in ('function', 'class'):
            comp += '('
        res.append({'name': name, 'complete': comp,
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
        for base in search_paths(an.dir):
            names |= local_modules(base)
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
    for ns in NAMESPACES:
        for n, e in ns.items():
            if n in items or n in KEYWORD_SET or not n.isidentifier():
                continue
            t = e.get('type') or 'object'
            items[n] = (t, t + ' (runtime)')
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
    if root and not _path_within(path, root):
        for p in _cfg_paths('sys_path') + _cfg_paths('added_sys_path'):
            if _path_within(path, p):
                root = p
                break
    if root and within_root(path):
        rel = os.path.relpath(path, root)
        parts = rel.replace(os.sep, '/').split('/')
        if parts[-1].endswith('.pyi') and parts[0] == 'stubs' and len(parts) > 1:
            parts = parts[1:]
        if parts[-1] in ('__init__.py', '__init__.pyi'):
            parts = parts[:-1]
        elif parts[-1].endswith('.py'):
            parts[-1] = parts[-1][:-3]
        elif parts[-1].endswith('.pyi'):
            parts[-1] = parts[-1][:-4]
        if parts and all(p.isidentifier() for p in parts):
            return '.'.join(parts)
    base = os.path.basename(path)
    if base in ('__init__.py', '__init__.pyi'):
        return os.path.basename(os.path.dirname(path))
    if base.endswith('.pyi'):
        return base[:-4]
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
    if isinstance(v, NSVal):
        mod = v.entry.get('module')
        full = (mod + '.' + v.name) if isinstance(mod, str) and mod else v.name
        doc = v.entry.get('value')
        return mkdef(v.key, v.type, full, '', 0, 0, v.type + ' (runtime)',
                     doc if isinstance(doc, str) else '')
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
        if REFMODE[0]:
            ds = [value_def(v) for v in infer_binding(b)]
            ds = [d for d in ds if d]
            if ds:
                return ds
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
    res = _attr_goto_defs(v, name)
    if res:
        return res
    sc = None
    if isinstance(v, SModule):
        sc = stub_scope_for(v.an, [])
    else:
        uc = v if isinstance(v, UClass) else (
            v.cls if isinstance(v, Inst) and isinstance(v.cls, UClass) else None)
        if uc is not None:
            for c in mro(uc):
                if isinstance(c, UClass):
                    cs = c.an.scopes.get(id(c.node))
                    sc = stub_scope_for(c.an, scope_qual(cs)) if cs else None
                    if sc is not None and any(b.name == name for b in sc.bindings):
                        break
                    sc = None
    if sc is not None:
        return [binding_def(b) for b in sc.bindings if b.name == name]
    return res


def _attr_goto_defs(v, name):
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
    return resolve_cand(an, c, mode)


def resolve_cand(an, c, mode):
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
            if v is None:
                v = ns_lookup(n.id, scope)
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


# ---------------------------------------------------------------------------
# Stub (.pyi) support
# ---------------------------------------------------------------------------

DYNAMIC = [False]
REFMODE = [False]


def stub_an_for(an):
    """Return the stub analyzer providing type information for `an`."""
    if getattr(an, 'is_stub', False) or isinstance(an, EmptyAnalyzer):
        return None
    c = an.__dict__.get('_stub_an', False)
    if c is not False:
        return c
    an._stub_an = None
    cands = []
    if an.path.endswith('.py'):
        cands.append(an.path + 'i')
    root = ROOT[0]
    if root:
        mn = module_name(an)
        if mn and all(p.isidentifier() for p in mn.split('.')):
            base = os.path.join(root, 'stubs', *mn.split('.'))
            cands += [base + '.pyi', os.path.join(base, '__init__.pyi')]
    for p in cands:
        if os.path.isfile(p) and os.path.abspath(p) != an.path:
            st = analyzer_for(p)
            st.source_an = an
            an._stub_an = st
            break
    return an._stub_an


def _class_binding(scope, name):
    b = None
    for x in scope.bindings:
        if x.name == name and x.kind == 'class':
            b = x
    return b


def stub_scope_for(an, qual):
    st = stub_an_for(an)
    if st is None:
        return None
    s = st.module_scope
    for part in qual:
        b = _class_binding(s, part)
        if b is None:
            return None
        s = st.scopes.get(id(b.node))
        if s is None:
            return None
    return s


def stub_func_defs(an, node):
    if not isinstance(node, FUNC_NODES):
        return []
    s = an.scopes.get(id(node))
    if s is None or s.parent is None or s.parent.kind not in ('module', 'class'):
        return []
    ss = stub_scope_for(an, scope_qual(s.parent))
    if ss is None:
        return []
    return [b for b in ss.bindings if b.name == node.name and b.kind == 'def']


def _all_args(a):
    res = list(getattr(a, 'posonlyargs', [])) + list(a.args)
    if a.vararg:
        res.append(a.vararg)
    res += list(a.kwonlyargs)
    if a.kwarg:
        res.append(a.kwarg)
    return res


def stub_param(an, func, name):
    defs = stub_func_defs(an, func)
    if not defs:
        return None
    b = defs[-1]
    for a in _all_args(b.node.args):
        if a.arg == name:
            return a, b.scope
    return None


def from_stub(v):
    uc = v if isinstance(v, UClass) else (
        v.cls if isinstance(v, Inst) and isinstance(v.cls, UClass) else None)
    if uc is None or not getattr(uc.an, 'is_stub', False):
        return v
    src = getattr(uc.an, 'source_an', None)
    if src is None:
        return v
    s = uc.an.scopes.get(id(uc.node))
    if s is None:
        return v
    sc = src.module_scope
    node = None
    for part in scope_qual(s):
        b = _class_binding(sc, part)
        if b is None:
            return v
        node = b.node
        sc = src.scopes.get(id(node))
        if sc is None:
            return v
    if node is None:
        return v
    nc = UClass(node, src)
    return Inst(nc) if isinstance(v, Inst) else nc


def convert_stub_vals(vals):
    return uniq([from_stub(v) for v in vals])


def stub_member_vals(an, scope, qual, name, inst=None, owner=None):
    """Values for `name` from the stub of a (module/class) scope, or None."""
    ss = stub_scope_for(an, qual)
    if ss is None:
        return None
    bs = [b for b in ss.bindings if b.name == name]
    if not bs:
        return None
    b = bs[-1]
    in_src = any(x.name == name for x in scope.bindings)
    if b.kind in ('def', 'class'):
        if in_src:
            return None
        out = []
        for val in infer_binding(b):
            out += bind_member(val, b, inst, owner) if owner is not None else [val]
        return uniq(out) or None
    if b.kind in IMPORT_KINDS or b.kind == 'star':
        return None
    vals = convert_stub_vals(infer_binding(b))
    return vals or None


# ---------------------------------------------------------------------------
# Dynamic parameter inference (call sites in the same file)
# ---------------------------------------------------------------------------

_DYN_GUARD = set()


def call_sites(an, func):
    cache = an.__dict__.setdefault('_callsites', {})
    if id(func) in cache:
        return cache[id(func)]
    cache[id(func)] = []
    s = an.scopes.get(id(func))
    parent = s.parent if s is not None else None
    names = {func.name}
    cls_node = None
    if func.name == '__init__' and parent is not None and parent.kind == 'class':
        cls_node = parent.node
        names.add(cls_node.name)
    res = []
    for n in ast.walk(an.tree):
        if not isinstance(n, ast.Call):
            continue
        fn = n.func
        nm = fn.id if isinstance(fn, ast.Name) else (
            fn.attr if isinstance(fn, ast.Attribute) else None)
        if nm not in names:
            continue
        sc = scope_of_node(an, n)
        for v in infer(fn, sc, node_start(n)):
            if isinstance(v, UFunc) and v.node is func:
                res.append((v, n, sc))
                break
            if cls_node is not None and isinstance(v, UClass) and v.node is cls_node:
                res.append((UFunc(func, an, Inst(v)), n, sc))
                break
    res.sort(key=lambda t: node_start(t[1]))
    cache[id(func)] = res
    return res


def dynamic_param(b):
    func = b.node
    if id(func) in _DYN_GUARD:
        return []
    _DYN_GUARD.add(id(func))
    try:
        out = []
        for f, call, sc in call_sites(b.scope.an, func):
            m = build_mapping(f, call, sc, node_start(call)).get(b.value.arg)
            if m is not None and m[0] == 'node':
                out += infer(m[1], m[2], m[3])
        return uniq(out)
    except RecursionError:
        return []
    finally:
        _DYN_GUARD.discard(id(func))


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------

def open_brackets(text, offset):
    stack = []
    i = 0
    q = None
    while i < offset:
        c = text[i]
        if q is None:
            if c == '#':
                j = text.find('\n', i)
                if j < 0 or j >= offset:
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
                stack.append((c, i))
            elif c in ')]}':
                if stack:
                    stack.pop()
            i += 1
        else:
            if c == '\\':
                i += 2
                continue
            if text.startswith(q, i):
                i += len(q)
                q = None
                continue
            if c == '\n' and len(q) == 1:
                q = None
            i += 1
    return stack


def split_args(seg):
    parts = []
    cur = []
    depth = 0
    q = None
    i = 0
    while i < len(seg):
        c = seg[i]
        if q is None:
            if c in '\'"':
                q = c * 3 if seg.startswith(c * 3, i) else c
                cur.append(seg[i:i + len(q)])
                i += len(q)
                continue
            if c in '([{':
                depth += 1
            elif c in ')]}':
                depth -= 1
            elif c == ',' and depth == 0:
                parts.append(''.join(cur))
                cur = []
                i += 1
                continue
        else:
            if c == '\\':
                cur.append(seg[i:i + 2])
                i += 2
                continue
            if seg.startswith(q, i):
                cur.append(q)
                i += len(q)
                q = None
                continue
        cur.append(c)
        i += 1
    parts.append(''.join(cur))
    return parts


def classify_arg(t):
    t = t.strip()
    if t.startswith('**'):
        return ('dstar', None)
    if t.startswith('*'):
        return ('star', None)
    m = re.match(r'([A-Za-z_]\w*)\s*=(?!=)', t)
    if m:
        return ('kw', m.group(1))
    return ('pos', None)


def calc_index(params, before, cur):
    kinds = [p[0] for p in params]
    var = kinds.index('var') if 'var' in kinds else None
    kwarg = kinds.index('kwarg') if 'kwarg' in kinds else None
    if cur[0] == 'kw':
        for i, p in enumerate(params):
            if p[1] == cur[1] and p[0] in ('pos', 'kwonly'):
                return i
        return kwarg
    if cur[0] == 'dstar':
        return kwarg
    if cur[0] == 'star':
        return var
    if any(a[0] in ('kw', 'dstar') for a in before):
        return None
    if any(a[0] == 'star' for a in before):
        return var
    k = sum(1 for a in before if a[0] == 'pos')
    posl = [i for i, p in enumerate(params) if p[0] in ('posonly', 'pos')]
    if k < len(posl):
        return posl[k]
    return var


def src_of(an, node):
    if node is None:
        return ''
    t = stmt_text(an, node)
    if not t:
        try:
            t = ast.unparse(node)
        except Exception:
            t = ''
    return t


def ast_sig_params(an, node, drop_first):
    a = node.args
    posonly = list(getattr(a, 'posonlyargs', []))
    allpos = posonly + list(a.args)
    defaults = [None] * (len(allpos) - len(a.defaults)) + list(a.defaults)

    def fmt(p, d):
        t = p.arg
        if getattr(p, 'annotation', None) is not None:
            t += ': ' + src_of(an, p.annotation)
        if d is not None:
            t += '=' + src_of(an, d)
        return t
    out = []
    for i, p in enumerate(allpos):
        out.append(('posonly' if i < len(posonly) else 'pos', p.arg, fmt(p, defaults[i])))
    if drop_first and allpos:
        out.pop(0)
    if a.vararg:
        out.append(('var', a.vararg.arg, '*' + fmt(a.vararg, None)))
    for p, d in zip(a.kwonlyargs, a.kw_defaults):
        out.append(('kwonly', p.arg, fmt(p, d)))
    if a.kwarg:
        out.append(('kwarg', a.kwarg.arg, '**' + fmt(a.kwarg, None)))
    return out


def is_method_node(an, node):
    s = an.scopes.get(id(node))
    return s is not None and s.parent is not None and s.parent.kind == 'class' \
        and not is_decorated_with(node, 'staticmethod')


def _pick_overloads(bindings):
    ov = [b for b in bindings if is_decorated_with(b.node, 'overload')]
    if ov:
        return ov
    return bindings[-1:]


def func_sig_entries(an, node, name=None, doc_node=None, force_drop=None):
    """Signature entries for a user function (taking stubs/overloads into
    account).  Returns a list of (sortkey, name, params, desc, doc)."""
    if isinstance(node, ast.Lambda):
        ps = ast_sig_params(an, node, False)
        return [((rel_path(an.path), node.lineno), name or '<lambda>', ps,
                 None, '')]
    nodes = []
    sd = stub_func_defs(an, node)
    if sd:
        nodes = [(b.scope.an, b.node) for b in _pick_overloads(sd)]
    else:
        s = an.scopes.get(id(node))
        parent = s.parent if s is not None else None
        same = [b for b in (parent.bindings if parent is not None else [])
                if b.kind == 'def' and b.name == node.name]
        ov = [b for b in same if is_decorated_with(b.node, 'overload')]
        if ov:
            nodes = [(an, b.node) for b in ov]
        else:
            nodes = [(an, node)]
    out = []
    base_doc = docstring_of(doc_node if doc_node is not None else node)
    for nan, n in nodes:
        drop = is_method_node(nan, n) if force_drop is None else force_drop
        ps = ast_sig_params(nan, n, drop)
        ret = src_of(nan, n.returns) if n.returns is not None else None
        doc = docstring_of(n) or base_doc
        out.append(((rel_path(nan.path), n.lineno), name or n.name, ps, ret, doc))
    return out


def _fmt_ann(a):
    try:
        return inspect.formatannotation(a)
    except Exception:
        return str(a)


def rt_sig_entries(obj, name):
    try:
        sig = inspect.signature(obj)
    except Exception:
        return []
    ps = []
    for p in sig.parameters.values():
        k = {p.POSITIONAL_ONLY: 'posonly', p.POSITIONAL_OR_KEYWORD: 'pos',
             p.VAR_POSITIONAL: 'var', p.KEYWORD_ONLY: 'kwonly',
             p.VAR_KEYWORD: 'kwarg'}[p.kind]
        t = p.name
        if p.annotation is not p.empty:
            t += ': ' + _fmt_ann(p.annotation)
        if p.default is not p.empty:
            try:
                t += '=' + repr(p.default)
            except Exception:
                t += '=...'
        if k == 'var':
            t = '*' + t
        elif k == 'kwarg':
            t = '**' + t
        ps.append((k, p.name, t))
    ret = None
    if sig.return_annotation is not sig.empty:
        ret = _fmt_ann(sig.return_annotation)
    try:
        doc = inspect.getdoc(obj) or ''
    except Exception:
        doc = ''
    return [(('', 0), name, ps, ret, doc)]


def dataclass_params(uc):
    fields = {}
    order = []
    for c in reversed(mro(uc)):
        if not isinstance(c, UClass):
            continue
        s = c.an.scopes.get(id(c.node))
        for st in c.node.body:
            if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
                ann = src_of(c.an, st.annotation)
                if ann.startswith('ClassVar') or ann.startswith('typing.ClassVar'):
                    continue
                t = st.target.id + ': ' + ann
                if st.value is not None:
                    t += '=' + src_of(c.an, st.value)
                if st.target.id not in fields:
                    order.append(st.target.id)
                fields[st.target.id] = ('pos', st.target.id, t)
    return [fields[n] for n in order]


def class_sig_entries(uc):
    name = uc.name
    for c in mro(uc):
        if isinstance(c, UClass):
            cs = c.an.scopes.get(id(c.node))
            if cs is None:
                continue
            ss = stub_scope_for(c.an, scope_qual(cs))
            if ss is not None:
                sb = [b for b in ss.bindings if b.kind == 'def' and b.name == '__init__']
                if sb:
                    out = []
                    for b in _pick_overloads(sb):
                        ps = ast_sig_params(b.scope.an, b.node, True)
                        out.append(((rel_path(b.scope.an.path), b.node.lineno), name, ps,
                                    None, docstring_of(uc.node) or docstring_of(b.node)))
                    return out
            init = [b for b in cs.bindings if b.kind == 'def' and b.name == '__init__']
            if init:
                out = func_sig_entries(c.an, init[-1].node, name, force_drop=True)
                return [(k, n, ps, None, docstring_of(uc.node) or d)
                        for k, n, ps, r, d in out]
            if is_dataclass(c):
                return [((rel_path(c.an.path), c.node.lineno), name, dataclass_params(c),
                         None, docstring_of(uc.node))]
        elif isinstance(c, RClass) and c.cls is not object:
            out = rt_sig_entries(c.cls, name)
            return [(('', 0), name, ps, None, docstring_of(uc.node) or d)
                    for _, _, ps, _, d in out]
    return [((rel_path(uc.an.path), uc.node.lineno), name, [], None,
             docstring_of(uc.node))]


def value_sig_entries(v):
    if isinstance(v, UFunc):
        nm = None if not isinstance(v.node, ast.Lambda) else '<lambda>'
        return func_sig_entries(v.an, v.node, nm)
    if isinstance(v, UClass):
        return class_sig_entries(v)
    if isinstance(v, Inst) and isinstance(v.cls, UClass):
        out = []
        for m in get_attr(v, '__call__'):
            if isinstance(m, UFunc):
                out += func_sig_entries(m.an, m.node)
        return out
    if isinstance(v, RFunc):
        return rt_sig_entries(v.obj, _rt_name(v.obj))
    if isinstance(v, RClass):
        return rt_sig_entries(v.cls, _rt_name(v.cls))
    return []


def find_call(text, offset):
    for ch, idx in reversed(open_brackets(text, offset)):
        if ch != '(':
            continue
        before = text[:idx]
        if not before or not (before[-1].isalnum() or before[-1] in '_)]\'"'):
            continue
        recv = extract_receiver(before)
        if not recv or not recv.strip():
            continue
        head = before[:len(before) - len(recv)]
        if re.search(r'\b(def|class)\s+$', head):
            return None
        if recv in KEYWORD_SET and recv not in ('True', 'False', 'None'):
            continue
        return idx, recv
    return None


def signatures(path, text, line, col):
    lines = text.split('\n')
    offset = sum(len(l) + 1 for l in lines[:line - 1]) + col
    fc = find_call(text, offset)
    if fc is None:
        return []
    idx, recv = fc
    parts = split_args(text[idx + 1:offset])
    before = [classify_arg(p) for p in parts[:-1]]
    cur_arg = classify_arg(parts[-1])
    cur_line = lines[line - 1]
    before_cursor = cur_line[:col]
    blank_before = not before_cursor.strip()
    cur_indent = len(before_cursor) if blank_before else indent_of(cur_line)
    an = Analyzer(path, text, cursor=(line, before_cursor))
    scope = find_cursor_scope(an, CursorInfo(line, col, cur_indent, blank_before))
    try:
        expr = ast.parse('(' + recv.strip() + ')', mode='eval').body
    except Exception:
        return []
    pl = text[:idx].count('\n') + 1
    pc = idx - (text.rfind('\n', 0, idx) + 1)
    vals = infer(expr, scope, (pl, pc))
    entries = []
    for v in vals:
        try:
            entries += value_sig_entries(v)
        except RecursionError:
            pass
    entries.sort(key=lambda e: e[0])
    out = []
    seen = set()
    for _, name, ps, ret, doc in entries:
        desc = 'def %s(%s)' % (name, ', '.join(p[2] for p in ps))
        if ret:
            desc += ' -> ' + ret
        key = (name, desc, doc)
        if key in seen:
            continue
        seen.add(key)
        out.append({'name': name, 'params': [p[2] for p in ps],
                    'index': calc_index(ps, before, cur_arg),
                    'description': desc, 'docstring': doc})
    return out


# ---------------------------------------------------------------------------
# References
# ---------------------------------------------------------------------------

SKIP_DIRS = {'__pycache__', 'node_modules', 'site-packages', 'venv', '.venv'}


def project_files(root):
    res = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if not d.startswith('.') and d not in SKIP_DIRS
            and not os.path.isfile(os.path.join(dirpath, d, 'pyvenv.cfg')))
        for f in sorted(filenames):
            if f.endswith('.py'):
                res.append(os.path.abspath(os.path.join(dirpath, f)))
    return res


def ref_cands(an, name):
    """Occurrences of identifier `name`: list of (line, col, cand, is_def)."""
    out = []
    for n in ast.walk(an.tree):
        if isinstance(n, ast.Name):
            if n.id == name:
                out.append((n.lineno, n.col_offset,
                            (n.col_offset, n.end_col_offset, 'name', n, None),
                            isinstance(n.ctx, ast.Store)))
        elif isinstance(n, ast.Attribute):
            if n.attr == name:
                el, ec = node_end(n)
                out.append((el, ec - len(name), (ec - len(name), ec, 'attr', n, None),
                            isinstance(n.ctx, ast.Store)))
        elif isinstance(n, SCOPE_DEF_NODES):
            if n.name == name:
                c = def_name_col(an, n)
                out.append((n.lineno, c, (c, c + len(name), 'def', n, None), True))
        elif isinstance(n, ast.arg):
            if n.arg == name:
                out.append((n.lineno, n.col_offset,
                            (n.col_offset, n.col_offset + len(name), 'arg', n, None), True))
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            try:
                spans = import_spans(an, n)
            except Exception:
                spans = []
            for sp in spans:
                kind, ai, k, line, col, text = sp
                if text != name:
                    continue
                is_def = kind == 'as' or (kind == 'name' and k == 0 and
                                          not n.names[ai].asname)
                out.append((line, col, (col, col + len(name), 'import', n, sp), is_def))
        elif isinstance(n, ast.ExceptHandler):
            if n.name == name:
                m = re.compile(r'\bas\s+(' + re.escape(name) + r')\b').search(
                    src_line(an, n.lineno))
                if m:
                    out.append((n.lineno, m.start(1),
                                (m.start(1), m.end(1), 'except', n, None), True))
        elif isinstance(n, ast.Call):
            for kw in n.keywords:
                if kw.arg == name and getattr(kw, 'lineno', None):
                    out.append((kw.lineno, kw.col_offset,
                                (kw.col_offset, kw.col_offset + len(name), 'kwarg',
                                 (n, kw), None), False))
    return out


def _func_of(v):
    if isinstance(v, UFunc) and isinstance(v.node, FUNC_NODES):
        return v
    if isinstance(v, UClass):
        for m in get_attr(v, '__init__'):
            if isinstance(m, UFunc):
                return m
    return None


def ref_keys(an, c):
    try:
        if c[2] == 'kwarg':
            call, kw = c[3]
            sc = scope_of_node(an, call)
            keys = set()
            for v in infer(call.func, sc, node_start(call)):
                f = _func_of(v)
                if f is None:
                    continue
                fs = f.an.scopes.get(id(f.node))
                if fs is None:
                    continue
                if any(a.arg == kw.arg for a in _all_args(f.node.args)):
                    keys.add((rel_path(f.an.path), full_name_for(f.an, fs, kw.arg)))
            return keys
        defs = resolve_cand(an, c, 'goto')
    except RecursionError:
        return set()
    return {(d['module_path'], d['full_name']) for d in (defs or []) if d}


def references(path, text, line, col, scope):
    FOLLOW[0] = True
    REFMODE[0] = True
    an = Analyzer(path, text)
    c = node_at(an, line, col)
    if c is None:
        for n in ast.walk(an.tree):
            if isinstance(n, ast.Call):
                for kw in n.keywords:
                    if kw.arg and getattr(kw, 'lineno', None) == line and \
                            kw.col_offset <= col <= kw.col_offset + len(kw.arg):
                        c = (kw.col_offset, kw.col_offset + len(kw.arg), 'kwarg',
                             (n, kw), None)
    if c is None:
        raise Fail('no name at cursor position')
    kind, n = c[2], c[3]
    name = {'kwarg': lambda: n[1].arg, 'name': lambda: n.id, 'attr': lambda: n.attr, 'def': lambda: n.name,
            'arg': lambda: n.arg, 'except': lambda: n.name,
            'import': lambda: c[4][5]}[kind]()
    target = ref_keys(an, c)
    files = [an.path]
    if scope == 'project':
        root = ROOT[0] or an.dir
        files = project_files(root)
        if an.path not in files:
            files.append(an.path)
    pat = re.compile(r'\b' + re.escape(name) + r'\b')
    out = {}
    for fp in files:
        if fp == an.path:
            fan = an
        else:
            try:
                with open(fp, 'rb') as f:
                    raw = f.read().decode('utf-8', 'replace')
            except OSError:
                continue
            if not pat.search(raw):
                continue
            fan = analyzer_for(fp)
        for ln, cl, cand, is_def in ref_cands(fan, name):
            if fan is an and ln == line and cand[0] <= col <= cand[1]:
                ok = True
            elif not target:
                ok = False
            else:
                ok = bool(ref_keys(fan, cand) & target)
            if not ok:
                continue
            key = (rel_path(fan.path), ln, cl)
            out[key] = out.get(key, False) or bool(is_def)
    res = [{'module_path': k[0], 'line': k[1], 'column': k[2], 'is_definition': v}
           for k, v in out.items()]
    res.sort(key=lambda d: (d['module_path'], d['line'], d['column']))
    return res


# ---------------------------------------------------------------------------
# Search / names
# ---------------------------------------------------------------------------

def search(query):
    root = ROOT[0]
    q = query.lower()
    res = []
    for fp in project_files(root):
        an = analyzer_for(fp)
        found = []

        def visit(scope, top):
            for b in scope.bindings:
                if b.kind in ('def', 'class') or (top and b.kind in ('assign', 'ann', 'aug')):
                    found.append(b)
                if b.kind == 'class':
                    cs = an.scopes.get(id(b.node))
                    if cs is not None:
                        visit(cs, False)
        visit(an.module_scope, True)
        for b in found:
            nl = b.name.lower()
            if nl == q:
                g = 0
            elif nl.startswith(q):
                g = 1
            elif q in nl:
                g = 2
            else:
                continue
            try:
                d = binding_def(b)
            except RecursionError:
                continue
            d.pop('docstring', None)
            res.append((g, d))
    res.sort(key=lambda t: (t[0], t[1]['module_path'], t[1]['line'], t[1]['column']))
    return [d for _, d in res]


def list_names(path, text, all_scopes):
    an = Analyzer(path, text)
    scopes = list(an.scopes.values()) if all_scopes else [an.module_scope]
    out = []
    seen = set()
    for s in scopes:
        for b in s.bindings:
            if b.kind in ('star', 'starname') or not b.name:
                continue
            try:
                d = binding_def(b)
            except RecursionError:
                continue
            key = (d['line'], d['column'], d['name'])
            if key in seen:
                continue
            seen.add(key)
            d['is_definition'] = True
            out.append(d)
    out.sort(key=lambda d: (d['line'], d['column']))
    return out


# ---------------------------------------------------------------------------
# Refactoring
# ---------------------------------------------------------------------------

import difflib
import keyword


def valid_ident(name):
    return bool(name) and name.isidentifier() and not keyword.iskeyword(name)


class Src(object):
    """Text buffer with line offset helpers (columns are character based)."""

    def __init__(self, text):
        self.text = text
        self.lines = text.split('\n')
        self.offs = [0]
        for l in self.lines:
            self.offs.append(self.offs[-1] + len(l) + 1)

    def line(self, ln):
        return self.lines[ln - 1] if 1 <= ln <= len(self.lines) else ''

    def ccol(self, ln, bcol):
        """Convert a UTF-8 byte column to a character column."""
        l = self.line(ln)
        return len(l.encode('utf-8')[:bcol].decode('utf-8', 'ignore'))

    def off(self, ln, col):
        if ln > len(self.lines):
            return len(self.text)
        if ln < 1:
            return 0
        return self.offs[ln - 1] + min(col, len(self.lines[ln - 1]))

    def noff_start(self, n):
        return self.off(n.lineno, self.ccol(n.lineno, n.col_offset))

    def noff_end(self, n):
        return self.off(n.end_lineno, self.ccol(n.end_lineno, n.end_col_offset))

    def line_start(self, ln):
        return self.off(ln, 0)

    def line_after(self, ln):
        """Offset of the start of the line following `ln`."""
        if ln >= len(self.lines):
            return len(self.text)
        return self.offs[ln]

    def pos(self, off):
        import bisect
        i = bisect.bisect_right(self.offs, off) - 1
        return i + 1, off - self.offs[i]


def apply_edits(text, edits):
    edits = sorted(set(edits), key=lambda e: (e[0], e[1]))
    for a, b in zip(edits, edits[1:]):
        if a[1] > b[0]:
            raise Fail('conflicting edits')
    for s, e, t in reversed(edits):
        text = text[:s] + t + text[e:]
    return text


def parse_strict(text, what='file'):
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError) as e:
        raise Fail('cannot refactor %s with syntax errors: %s' % (what, e))


def fmt_result(changes, renames, diff):
    """changes: {abs_path: (old_text, new_text, new_abs_path)}."""
    root = ROOT[0]

    def rel(p):
        return rel_path(p)
    if diff:
        out = []
        for p in sorted(changes, key=rel):
            old, new, np_ = changes[p]
            a, b = rel(p), rel(np_)
            if old == new and a == b:
                continue
            ol = old.splitlines(True)
            nl = new.splitlines(True)
            ol = [l if l.endswith('\n') else l + '\n' for l in ol]
            nl = [l if l.endswith('\n') else l + '\n' for l in nl]
            d = list(difflib.unified_diff(ol, nl, 'a/' + a, 'b/' + b))
            if not d:
                d = ['--- a/%s\n' % a, '+++ b/%s\n' % b]
            out.extend(d)
        for o, n in sorted(renames.items()):
            if not any(rel(p) == o for p in changes):
                out.append('rename from %s\nrename to %s\n' % (o, n))
        sys.stdout.write(''.join(out))
        return
    del root
    cf = {}
    for p, (old, new, np_) in changes.items():
        if old != new:
            cf[rel(np_)] = new
    sys.stdout.write(json.dumps({'changed_files': dict(sorted(cf.items())),
                                 'renames': dict(sorted(renames.items()))},
                                separators=(',', ':')) + '\n')


def _cursor_cand(an, line, col):
    c = node_at(an, line, col)
    if c is None:
        for n in ast.walk(an.tree):
            if isinstance(n, ast.Call):
                for kw in n.keywords:
                    if kw.arg and getattr(kw, 'lineno', None) == line and \
                            kw.col_offset <= col <= kw.col_offset + len(kw.arg):
                        c = (kw.col_offset, kw.col_offset + len(kw.arg), 'kwarg',
                             (n, kw), None)
    return c


def _cand_name(c):
    kind, n = c[2], c[3]
    return {'kwarg': lambda: n[1].arg, 'name': lambda: n.id, 'attr': lambda: n.attr,
            'def': lambda: n.name, 'arg': lambda: n.arg, 'except': lambda: n.name,
            'import': lambda: c[4][5]}[kind]()


def _read(path):
    try:
        return read_source(path)
    except Fail:
        return None


def _ref_offset(src, line, col, name):
    l = src.line(line)
    if l[col:col + len(name)] == name:
        return src.off(line, col)
    cc = src.ccol(line, col)
    if l[cc:cc + len(name)] == name:
        return src.off(line, cc)
    return None


# -- module resolution -------------------------------------------------------

def _pkg_parts(an):
    parts = module_name(an).split('.')
    if os.path.basename(an.path) not in ('__init__.py', '__init__.pyi'):
        parts = parts[:-1]
    return parts


def _from_base(an, node):
    """Absolute dotted parts of the module of an ImportFrom node."""
    mod = node.module.split('.') if node.module else []
    if not node.level:
        return mod
    pk = _pkg_parts(an)
    if node.level - 1 > len(pk):
        return None
    pk = pk[:len(pk) - (node.level - 1)]
    return pk + mod


def _span_dotted(an, node, sp):
    kind, ai, k = sp[0], sp[1], sp[2]
    if isinstance(node, ast.Import):
        if kind != 'name':
            return None
        return '.'.join(node.names[ai].name.split('.')[:k + 1])
    base = _from_base(an, node)
    if base is None:
        return None
    if kind == 'mod':
        nmod = len(node.module.split('.')) if node.module else 0
        return '.'.join(base[:len(base) - nmod + k + 1])
    if kind == 'name':
        return '.'.join(base + [node.names[ai].name])
    return None


def _module_file(dotted):
    root = ROOT[0]
    p = os.path.join(root, *dotted.split('.'))
    if os.path.isfile(os.path.join(p, '__init__.py')):
        return os.path.join(p, '__init__.py')
    if os.path.isfile(p + '.py'):
        return p + '.py'
    return None


class _P(object):
    def __init__(self, path):
        self.path = path


def _module_target(an, c, name):
    """Return absolute module file if the cursor names a project module."""
    if c[2] == 'import':
        sp = c[4]
        if sp[0] == 'as':
            return None
        d = _span_dotted(an, c[3], sp)
        if d and d.split('.')[-1] == name:
            f = _module_file(d)
            if f:
                return f
        if sp[0] == 'mod' or isinstance(c[3], ast.Import):
            return None
        return None
    if c[2] not in ('name', 'attr'):
        return None
    try:
        defs = resolve_cand(an, c, 'goto') or []
    except RecursionError:
        defs = []
    for d in defs:
        if d and d.get('type') == 'module' and d.get('module_path'):
            f = os.path.join(ROOT[0], d['module_path'])
            if not os.path.isfile(f) or not f.endswith('.py'):
                continue
            base = os.path.basename(f)
            mname = os.path.basename(os.path.dirname(f)) if base == '__init__.py' \
                else base[:-3]
            if mname == name:
                return os.path.abspath(f)
    return None


# -- rename ------------------------------------------------------------------

def _scope_at(fan, c):
    kind, n = c[2], c[3]
    if kind == 'kwarg':
        return None
    target = n
    return scope_of_node(fan, target)


def _check_collision(an_files, refs, old, new):
    for fp, line, col in refs:
        fan = an_files.get(fp)
        if fan is None:
            continue
        c = node_at(fan, line, col)
        if c is None or c[2] in ('kwarg',):
            continue
        if c[2] == 'attr':
            continue
        s = _scope_at(fan, c)
        first = True
        while s is not None:
            if first or s.kind != 'class':
                for b in s.bindings:
                    if b.name == new:
                        raise Fail("cannot rename '%s' to '%s': name '%s' already exists "
                                   "in scope" % (old, new, new))
            first = False
            s = s.parent


def do_rename(path, text, line, col, new, diff):
    if not valid_ident(new):
        raise Fail('invalid identifier: %r' % new)
    parse_strict(text)
    an = Analyzer(path, text)
    c = _cursor_cand(an, line, col)
    if c is None:
        raise Fail('no name at cursor position')
    old = _cand_name(c)
    FOLLOW[0] = True
    modfile = _module_target(an, c, old)
    refs = references(path, text, line, col, 'project')
    root = ROOT[0]
    occ = set()
    for r in refs:
        occ.add((os.path.abspath(os.path.join(root, r['module_path'])), r['line'],
                 r['column']))
    renames = {}
    pathmap = {}
    if modfile:
        if os.path.basename(modfile) == '__init__.py':
            od = os.path.dirname(modfile)
            nd = os.path.join(os.path.dirname(od), new)
        else:
            od = modfile
            nd = os.path.join(os.path.dirname(od), new + '.py')
        if os.path.exists(nd) and os.path.abspath(nd) != os.path.abspath(od):
            raise Fail("cannot rename module '%s' to '%s': %s already exists" %
                       (old, new, rel_path(nd)))
        if old != new:
            renames[rel_path(od)] = rel_path(nd)
            pathmap[od] = nd
        tdot = module_name(_P(modfile))
        for fp in project_files(root):
            ftext = _read(fp)
            if ftext is None or not re.search(r'\b' + re.escape(old) + r'\b', ftext):
                continue
            try:
                ast.parse(ftext)
            except (SyntaxError, ValueError):
                continue
            fan = an if fp == an.path else analyzer_for(fp)
            for n in ast.walk(fan.tree):
                if not isinstance(n, (ast.Import, ast.ImportFrom)):
                    continue
                try:
                    spans = import_spans(fan, n)
                except Exception:
                    continue
                for sp in spans:
                    if sp[5] != old:
                        continue
                    if _span_dotted(fan, n, sp) == tdot:
                        occ.add((fp, sp[3], sp[4]))
    else:
        files = {}
        for fp, l, cl in occ:
            if fp not in files:
                ftext = _read(fp)
                if ftext is None:
                    continue
                files[fp] = an if fp == an.path else analyzer_for(fp)
        if old != new:
            _check_collision(files, sorted(occ), old, new)
    byfile = {}
    for fp, l, cl in sorted(occ):
        byfile.setdefault(fp, []).append((l, cl))
    changes = {}

    def newpath(p):
        for o, n in pathmap.items():
            if p == o:
                return n
            if p.startswith(o + os.sep):
                return n + p[len(o):]
        return p
    for fp, poss in byfile.items():
        ftext = text if fp == an.path else _read(fp)
        if ftext is None:
            continue
        src = Src(ftext)
        edits = []
        for l, cl in poss:
            o = _ref_offset(src, l, cl, old)
            if o is not None:
                edits.append((o, o + len(old), new))
        changes[fp] = (ftext, apply_edits(ftext, edits), newpath(fp))
    for o in pathmap:
        if os.path.isfile(o) and o not in changes:
            t = _read(o) or ''
            changes[o] = (t, t, pathmap[o])
    fmt_result(changes, renames, diff)


# -- inline ------------------------------------------------------------------

def _parents(tree):
    par = {}
    for n in ast.walk(tree):
        for ch in ast.iter_child_nodes(n):
            par[id(ch)] = n
    return par


class _Subst(ast.NodeTransformer):
    def __init__(self, target_key, repl):
        self.key = target_key
        self.repl = repl

    def visit_Name(self, n):
        if (n.lineno, n.col_offset, n.id) == self.key:
            return copy.deepcopy(self.repl)
        return n


def _strip_ctx(tree):
    for n in ast.walk(tree):
        if hasattr(n, 'ctx'):
            n.ctx = ast.Load()
    return tree


def _needs_parens(ftext, ftree, src, name_node, expr_text, expr_node):
    s = src.noff_start(name_node)
    e = src.noff_end(name_node)
    cand = ftext[:s] + expr_text + ftext[e:]
    try:
        t2 = ast.parse(cand)
    except (SyntaxError, ValueError):
        return True
    exp = _Subst((name_node.lineno, name_node.col_offset, name_node.id),
                 expr_node).visit(copy.deepcopy(ftree))
    return ast.dump(_strip_ctx(t2)) != ast.dump(_strip_ctx(exp))


def _body_lists(node):
    for f in ('body', 'orelse', 'finalbody'):
        v = getattr(node, f, None)
        if isinstance(v, list) and v and isinstance(v[0], ast.stmt):
            yield v
    for h in getattr(node, 'handlers', []) or []:
        yield h.body
    for c in getattr(node, 'cases', []) or []:
        yield c.body


def _container(tree, stmt):
    for n in ast.walk(tree):
        for lst in _body_lists(n):
            for x in lst:
                if x is stmt:
                    return n, lst
    return None, None


def _delete_stmt_edit(src, tree, stmt):
    parent, lst = _container(tree, stmt)
    first_line = stmt.lineno
    last_line = stmt.end_lineno
    s = src.noff_start(stmt)
    e = src.noff_end(stmt)
    before = src.text[src.line_start(first_line):s]
    after = src.text[e:src.line_after(last_line)]
    alone = before.strip() == '' and after.strip() in ('', ';') or \
        (before.strip() == '' and after.strip().startswith('#'))
    only = lst is not None and len(lst) == 1 and not isinstance(parent, ast.Module)
    if alone:
        if only:
            ind = before
            return (src.line_start(first_line), src.line_after(last_line),
                    ind + 'pass\n' if src.line_after(last_line) <= len(src.text) and
                    last_line < len(src.lines) else ind + 'pass')
        return (src.line_start(first_line), src.line_after(last_line), '')
    # shares a line with other statements
    m = re.match(r'\s*;\s*', after)
    if m:
        return (s, e + m.end(), '' if not only else 'pass')
    m = re.search(r';\s*$', before)
    if m:
        return (src.line_start(first_line) + m.start(), e, '' if not only else '; pass')
    return (s, e, 'pass')


def do_inline(path, text, line, col, diff):
    tree = parse_strict(text)
    an = Analyzer(path, text)
    c = _cursor_cand(an, line, col)
    if c is None:
        raise Fail('no name at cursor position')
    name = _cand_name(c)
    if c[2] == 'def':
        raise Fail('cannot inline a function/class definition')
    FOLLOW[0] = True
    refs = references(path, text, line, col, 'project')
    root = ROOT[0]
    defs = [r for r in refs if r['is_definition']]
    uses = [r for r in refs if not r['is_definition']]
    # locate the defining statement(s)
    def_stmts = []
    imports = []
    for r in defs:
        fp = os.path.abspath(os.path.join(root, r['module_path']))
        ft = text if fp == an.path else _read(fp)
        if ft is None:
            continue
        ftree = tree if fp == an.path else parse_strict(ft, r['module_path'])
        fsrc = Src(ft)
        found = None
        imp = None
        for n in ast.walk(ftree):
            if isinstance(n, (ast.Import, ast.ImportFrom)) and \
                    n.lineno <= r['line'] <= n.end_lineno:
                imp = n
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and \
                    n.name == name and n.lineno == r['line']:
                raise Fail('cannot inline a function/class definition')
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and \
                    isinstance(n.targets[0], ast.Name) and n.targets[0].id == name:
                t = n.targets[0]
                if t.lineno == r['line'] and r['column'] in (
                        t.col_offset, fsrc.ccol(t.lineno, t.col_offset)):
                    found = n
            if isinstance(n, ast.AnnAssign) and n.value is not None and \
                    isinstance(n.target, ast.Name) and n.target.id == name:
                t = n.target
                if t.lineno == r['line'] and r['column'] in (
                        t.col_offset, fsrc.ccol(t.lineno, t.col_offset)):
                    found = n
        if found is None and imp is not None:
            imports.append((fp, ft, ftree, imp))
            continue
        if found is None:
            raise Fail("can only inline a variable defined by a simple assignment")
        def_stmts.append((fp, ft, ftree, found))
    if not def_stmts:
        raise Fail('cannot find the definition of %r' % name)
    if len(def_stmts) > 1:
        raise Fail('cannot inline %r: it is assigned more than once' % name)
    dfp, dtext, dtree, dstmt = def_stmts[0]
    if not uses:
        raise Fail('name has no references to inline')
    dsrc = Src(dtext)
    expr_text = dtext[dsrc.noff_start(dstmt.value):dsrc.noff_end(dstmt.value)]
    try:
        expr_node = ast.parse('(' + expr_text + ')', mode='eval').body
    except SyntaxError:
        raise Fail('cannot parse the assigned expression')
    edits = {}
    files = {dfp: (dtext, dtree)}
    for r in uses:
        fp = os.path.abspath(os.path.join(root, r['module_path']))
        if fp not in files:
            ft = _read(fp)
            if ft is None:
                continue
            files[fp] = (ft, parse_strict(ft, r['module_path']))
        ft, ftree = files[fp]
        fsrc = Src(ft)
        node = None
        for n in ast.walk(ftree):
            if isinstance(n, ast.Name) and n.id == name and n.lineno == r['line'] and \
                    r['column'] in (n.col_offset, fsrc.ccol(n.lineno, n.col_offset)):
                node = n
                break
        if node is None:
            raise Fail('cannot inline %r: unsupported reference at %s:%d:%d' %
                       (name, r['module_path'], r['line'], r['column']))
        if not isinstance(node.ctx, ast.Load):
            raise Fail('cannot inline %r: it is reassigned' % name)
        rt = expr_text
        if '\n' in rt and not _needs_parens(ft, ftree, fsrc, node, rt, expr_node):
            pass
        if _needs_parens(ft, ftree, fsrc, node, rt, expr_node):
            rt = '(' + rt + ')'
        edits.setdefault(fp, []).append((fsrc.noff_start(node), fsrc.noff_end(node), rt))
    edits.setdefault(dfp, []).append(_delete_stmt_edit(dsrc, dtree, dstmt))
    for fp, ft, ftree, imp in imports:
        if fp not in files:
            files[fp] = (ft, ftree)
        fsrc = Src(ft)
        keep = [a for a in imp.names if (a.asname or a.name) != name]
        if not keep:
            edits.setdefault(fp, []).append(_delete_stmt_edit(fsrc, ftree, imp))
        else:
            parts = [a.name + (' as ' + a.asname if a.asname else '') for a in keep]
            if isinstance(imp, ast.ImportFrom):
                txt = 'from %s%s import %s' % ('.' * imp.level, imp.module or '',
                                               ', '.join(parts))
            else:
                txt = 'import ' + ', '.join(parts)
            edits.setdefault(fp, []).append((fsrc.noff_start(imp), fsrc.noff_end(imp), txt))
    changes = {}
    for fp, ed in edits.items():
        ft = files[fp][0]
        changes[fp] = (ft, apply_edits(ft, ed), fp)
    fmt_result(changes, {}, diff)


# -- selection helpers ---------------------------------------------------------

def parse_until(s):
    m = re.match(r'^(\d+):(\d+)$', s or '')
    if not m:
        raise Fail('--until must be <line>:<col>')
    return int(m.group(1)), int(m.group(2))


def _norm_sel(src, l1, c1, l2, c2):
    if l1 < 1 or l2 < 1 or l1 > len(src.lines) or l2 > len(src.lines) + 1:
        raise Fail('selection out of range')
    s = src.off(l1, c1)
    e = src.off(l2, c2)
    if e < s:
        raise Fail('selection end is before its start')
    t = src.text
    while s < e and t[s].isspace():
        s += 1
    while e > s and t[e - 1].isspace():
        e -= 1
    if s >= e:
        raise Fail('empty selection')
    return s, e


def _enclosing_stmt(tree, node):
    """Innermost statement (inside a body list) containing `node`."""
    par = _parents(tree)
    cur = node
    while id(cur) in par:
        p = par[id(cur)]
        if isinstance(cur, ast.stmt):
            return cur, par
        cur = p
    return None, par


# -- extract variable ----------------------------------------------------------

def do_extract_variable(path, text, l1, c1, l2, c2, name, diff):
    if not valid_ident(name):
        raise Fail('invalid identifier: %r' % name)
    tree = parse_strict(text)
    src = Src(text)
    s, e = _norm_sel(src, l1, c1, l2, c2)
    target = None
    ss, ee = s, e
    for _ in range(10):
        for n in ast.walk(tree):
            if isinstance(n, ast.expr) and not isinstance(n, (ast.Starred, ast.Slice)) and \
                    src.noff_start(n) == ss and src.noff_end(n) == ee:
                if isinstance(getattr(n, 'ctx', None), (ast.Store, ast.Del)):
                    continue
                target = n
                break
        if target is not None:
            break
        inner = text[ss:ee]
        if inner.startswith('(') and inner.endswith(')'):
            ss += 1
            ee -= 1
            while ss < ee and text[ss].isspace():
                ss += 1
            while ee > ss and text[ee - 1].isspace():
                ee -= 1
            continue
        break
    if target is None:
        raise Fail('selection is not a complete expression')
    par = _parents(tree)
    p = par.get(id(target))
    if isinstance(p, ast.keyword) or isinstance(p, ast.JoinedStr) or \
            isinstance(p, ast.FormattedValue):
        if not isinstance(p, ast.keyword):
            raise Fail('selection is not a complete expression')
    stmt, par = _enclosing_stmt(tree, target)
    if stmt is None:
        raise Fail('selection is not inside a statement')
    # elif: hoist to the top-level if statement
    while True:
        pp = par.get(id(stmt))
        if isinstance(stmt, ast.If) and isinstance(pp, ast.If) and pp.orelse == [stmt] and \
                src.line(stmt.lineno).lstrip().startswith('elif'):
            stmt = pp
            continue
        break
    first = stmt.lineno
    for d in getattr(stmt, 'decorator_list', []) or []:
        first = min(first, d.lineno)
    ln = src.line(first)
    indent = ln[:len(ln) - len(ln.lstrip())]
    expr_text = text[s:e]
    if '\n' in expr_text:
        try:
            ast.parse(name + ' = ' + expr_text)
        except SyntaxError:
            expr_text = '(' + expr_text + ')'
    ins = indent + name + ' = ' + expr_text + '\n'
    edits = [(src.line_start(first), src.line_start(first), ins), (s, e, name)]
    new = apply_edits(text, edits)
    fmt_result({os.path.abspath(path): (text, new, os.path.abspath(path))}, {}, diff)


# -- extract function ----------------------------------------------------------

def _select_stmts(src, stmts, s, e):
    def rng(st):
        a = st.lineno
        for d in getattr(st, 'decorator_list', []) or []:
            a = min(a, d.lineno)
        so = src.noff_start(st) if a == st.lineno else src.off(a, src.ccol(a, 0))
        if a != st.lineno:
            dl = src.line(a)
            so = src.off(a, len(dl) - len(dl.lstrip()))
        return so, src.noff_end(st)
    over = []
    for st in stmts:
        a, b = rng(st)
        if b <= s or a >= e:
            continue
        over.append((st, a, b))
    if not over:
        raise Fail('selection does not contain complete statements')
    full = [o for o in over if o[1] >= s and o[2] <= e]
    if len(full) == len(over):
        return stmts, [o[0] for o in over]
    if len(over) == 1:
        st = over[0][0]
        for lst in _body_lists(st):
            if lst is getattr(st, 'body', None) and False:
                continue
            fs = [rng(x) for x in lst]
            if fs and fs[0][0] <= e and s >= min(f[0] for f in fs) - 0 and \
                    e <= max(f[1] for f in fs):
                return _select_stmts(src, lst, s, e)
    raise Fail('selection must span one or more complete statements')


class _Events(ast.NodeVisitor):
    """Collect Name reads/writes in (approximate) evaluation order."""

    def __init__(self):
        self.ev = []  # (kind, name, node)

    def visit_Name(self, n):
        k = 'r' if isinstance(n.ctx, ast.Load) else 'w'
        self.ev.append((k, n.id, n))

    def visit_Assign(self, n):
        self.visit(n.value)
        for t in n.targets:
            self.visit(t)

    def visit_AnnAssign(self, n):
        if n.value is not None:
            self.visit(n.value)
        self.visit(n.target)

    def visit_AugAssign(self, n):
        self.visit(n.value)
        if isinstance(n.target, ast.Name):
            self.ev.append(('r', n.target.id, n.target))
            self.ev.append(('w', n.target.id, n.target))
        else:
            self.visit(n.target)

    def visit_NamedExpr(self, n):
        self.visit(n.value)
        self.visit(n.target)

    def visit_For(self, n):
        self.visit(n.iter)
        self.visit(n.target)
        for x in n.body + n.orelse:
            self.visit(x)
    visit_AsyncFor = visit_For

    def _comp(self, n):
        for g in n.generators:
            self.visit(g.iter)
            self.visit(g.target)
            for i in g.ifs:
                self.visit(i)
        if isinstance(n, ast.DictComp):
            self.visit(n.key)
            self.visit(n.value)
        else:
            self.visit(n.elt)
    visit_ListComp = visit_SetComp = visit_GeneratorExp = visit_DictComp = _comp

    def _func(self, n):
        for d in getattr(n, 'decorator_list', []):
            self.visit(d)
        a = n.args
        for d in a.defaults + [x for x in a.kw_defaults if x]:
            self.visit(d)
        if not isinstance(n, ast.Lambda):
            self.ev.append(('w', n.name, n))
        inner = _Events()
        for x in _all_args(a):
            inner.ev.append(('w', x.arg, x))
        for x in (n.body if isinstance(n.body, list) else [n.body]):
            inner.visit(x)
        seen = set()
        for k, nm, node in inner.ev:
            if nm in seen:
                continue
            seen.add(nm)
            if k == 'r':
                self.ev.append(('r', nm, node))
    visit_FunctionDef = visit_AsyncFunctionDef = visit_Lambda = _func

    def visit_ClassDef(self, n):
        for x in n.decorator_list + n.bases + [k.value for k in n.keywords]:
            self.visit(x)
        for x in n.body:
            self.visit(x)
        self.ev.append(('w', n.name, n))

    def visit_Import(self, n):
        for a in n.names:
            self.ev.append(('w', a.asname or a.name.split('.')[0], n))

    def visit_ImportFrom(self, n):
        for a in n.names:
            if a.name != '*':
                self.ev.append(('w', a.asname or a.name, n))

    def visit_ExceptHandler(self, n):
        if n.type is not None:
            self.visit(n.type)
        if n.name:
            self.ev.append(('w', n.name, n))
        for x in n.body:
            self.visit(x)


def _events(nodes):
    v = _Events()
    for n in nodes:
        v.visit(n)
    return v.ev


def _has_await(nodes):
    for n in nodes:
        for x in ast.walk(n):
            if isinstance(x, (ast.Await, ast.AsyncFor, ast.AsyncWith)):
                return True
    return False


def do_extract_function(path, text, l1, c1, l2, c2, name, diff):
    if not valid_ident(name):
        raise Fail('invalid identifier: %r' % name)
    parse_strict(text)
    an = Analyzer(path, text)
    tree = an.tree
    src = Src(text)
    s, e = _norm_sel(src, l1, c1, l2, c2)
    _, sel = _select_stmts(src, tree.body, s, e)
    first_stmt, last_stmt = sel[0], sel[-1]
    start_line = first_stmt.lineno
    for d in getattr(first_stmt, 'decorator_list', []) or []:
        start_line = min(start_line, d.lineno)
    end_line = last_stmt.end_lineno
    # enclosing function chain
    par = _parents(tree)
    chain = []
    cur = first_stmt
    while id(cur) in par:
        cur = par[id(cur)]
        chain.append(cur)
    func = next((x for x in chain if isinstance(x, FUNC_NODES)), None)
    if any(isinstance(x, (ast.Return, ast.Yield, ast.YieldFrom)) for st in sel
           for x in ast.walk(st)) and func is not None:
        for st in sel:
            for x in ast.walk(st):
                if isinstance(x, (ast.Yield, ast.YieldFrom)):
                    raise Fail('cannot extract code containing yield')
    sel_ev = _events(sel)
    sel_lines = (start_line, end_line)

    def inside(b):
        return sel_lines[0] <= b.line <= sel_lines[1]
    if func is not None:
        fscope = an.scopes.get(id(func))
        outer = set()
        for b in (fscope.bindings if fscope else []):
            if not inside(b) and b.kind not in ('star', 'starname'):
                outer.add(b.name)
        for st in ast.walk(func):
            if isinstance(st, (ast.Global, ast.Nonlocal)):
                for nm in st.names:
                    outer.discard(nm)
        after_nodes = []
        body_all = func.body
    else:
        outer = set()
        for b in an.module_scope.bindings:
            if inside(b) or b.kind in ('def', 'class', 'import', 'from', 'star',
                                       'starname'):
                continue
            outer.add(b.name)
        body_all = tree.body
    # parameters
    params = []
    written = set()
    for k, nm, node in sel_ev:
        if k == 'r':
            if nm not in written and nm in outer and nm not in params:
                params.append(nm)
        else:
            written.add(nm)
    # return values: assigned in selection and read after it
    after_reads = set()
    for st in body_all:
        for x in ast.walk(st):
            if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load) and \
                    (x.lineno > end_line):
                after_reads.add(x.id)
    # loop-carried uses: if selection sits inside a loop in the function, reads
    # before the selection inside that loop also count
    for x in chain:
        if x is func:
            break
        if isinstance(x, (ast.For, ast.AsyncFor, ast.While)):
            for y in ast.walk(x):
                if isinstance(y, ast.Name) and isinstance(y.ctx, ast.Load) and \
                        y.lineno < start_line:
                    after_reads.add(y.id)
    rets = []
    for k, nm, node in sel_ev:
        if k == 'w' and nm in after_reads and nm not in rets:
            rets.append(nm)
    firstpos = {}
    for k, nm, node in sel_ev:
        p = (getattr(node, 'lineno', 0), getattr(node, 'col_offset', 0))
        if nm not in firstpos or p < firstpos[nm]:
            firstpos[nm] = p
    params.sort(key=lambda nm: firstpos.get(nm, (0, 0)))
    wpos = {}
    for k, nm, node in sel_ev:
        if k == 'w':
            p = (getattr(node, 'lineno', 0), getattr(node, 'col_offset', 0))
            if nm not in wpos or p < wpos[nm]:
                wpos[nm] = p
    rets.sort(key=lambda nm: wpos.get(nm, (0, 0)))
    is_async = _has_await(sel)
    # placement
    if func is not None:
        anchor = func
        for x in chain[chain.index(func) + 1:]:
            if isinstance(x, ast.ClassDef):
                anchor = x
            else:
                break
        ins_line = anchor.lineno
        for d in anchor.decorator_list:
            ins_line = min(ins_line, d.lineno)
        al = src.line(anchor.lineno)
        def_indent = al[:len(al) - len(al.lstrip())]
    else:
        ins_line = start_line
        def_indent = ''
    fl = src.line(start_line)
    body_indent = fl[:len(fl) - len(fl.lstrip())]
    inner_indent = def_indent + '    '
    body = []
    for ln in range(start_line, end_line + 1):
        l = src.line(ln)
        if not l.strip():
            body.append('')
        elif l.startswith(body_indent):
            body.append(inner_indent + l[len(body_indent):])
        else:
            body.append(inner_indent + l.lstrip())
    if rets:
        body.append(inner_indent + 'return ' + ', '.join(rets))
    header = def_indent + ('async def ' if is_async else 'def ') + name + \
        '(' + ', '.join(params) + '):'
    blank = '\n\n' if not def_indent else '\n'
    fdef = header + '\n' + '\n'.join(body) + '\n' + blank
    call = name + '(' + ', '.join(params) + ')'
    if is_async:
        call = 'await ' + call
    if rets:
        call = ', '.join(rets) + ' = ' + call
    call_text = body_indent + call
    sel_start = src.line_start(start_line)
    sel_end = src.off(end_line, len(src.line(end_line)))
    if ins_line == start_line:
        edits = [(sel_start, sel_end, fdef + call_text)]
    else:
        edits = [(src.line_start(ins_line), src.line_start(ins_line), fdef),
                 (sel_start, sel_end, call_text)]
    new = apply_edits(text, edits)
    fmt_result({os.path.abspath(path): (text, new, os.path.abspath(path))}, {}, diff)


# -- errors --------------------------------------------------------------------

def _syntax_error_entry(e, lines):
    ln = e.lineno or 1
    off = e.offset or 1
    col = max(off - 1, 0)
    eln = getattr(e, 'end_lineno', None) or ln
    eoff = getattr(e, 'end_offset', None)
    if eoff is None or eoff <= 0:
        ecol = col
    else:
        ecol = max(eoff - 1, 0)
    if (eln, ecol) < (ln, col):
        eln, ecol = ln, col
    return {'line': ln, 'column': col, 'until_line': eln, 'until_column': ecol,
            'message': e.msg}


def find_errors(text):
    errs = []
    cur = text
    last = 0
    for _ in range(50):
        try:
            compile(cur, '<file>', 'exec', ast.PyCF_ONLY_AST, dont_inherit=True)
            break
        except SyntaxError as e:
            lines = cur.split('\n')
            ent = _syntax_error_entry(e, lines)
            if ent['line'] <= last or ent['line'] > len(lines):
                if not errs:
                    errs.append(ent)
                break
            errs.append(ent)
            last = max(ent['line'], ent['until_line'] if ent['until_line'] <=
                       len(lines) else ent['line'])
            # blank the offending lines and retry to find further errors
            a, b = ent['line'], min(last, len(lines))
            for i in range(a - 1, b):
                l = lines[i]
                ind = l[:len(l) - len(l.lstrip())]
                nxt = ''
                for j in range(i + 1, len(lines)):
                    if lines[j].strip():
                        nxt = lines[j]
                        break
                nind = nxt[:len(nxt) - len(nxt.lstrip())]
                if l.strip() == '':
                    continue
                if len(nind) > len(ind) and i == b - 1:
                    lines[i] = ind + 'if 1:'
                else:
                    lines[i] = ind + 'pass'
            cur = '\n'.join(lines)
        except (ValueError, TypeError) as e:
            errs.append({'line': 1, 'column': 0, 'until_line': 1, 'until_column': 0,
                         'message': str(e)})
            break
    return errs


# ---------------------------------------------------------------------------
# Environments
# ---------------------------------------------------------------------------

_ENV_SCRIPT = (
    "import sys, json, platform\n"
    "base = getattr(sys, 'base_prefix', getattr(sys, 'real_prefix', sys.prefix))\n"
    "venv = sys.prefix != base or hasattr(sys, 'real_prefix')\n"
    "print(json.dumps({'version': platform.python_version(), 'prefix': sys.prefix,\n"
    "                  'is_virtualenv': bool(venv), 'executable': sys.executable,\n"
    "                  'sys_path': [p for p in sys.path if p]}))\n")

_ENV_CACHE = {}


def query_env(exe):
    """Run `exe` to collect environment details; None if not a usable Python."""
    import subprocess
    exe = os.path.abspath(exe)
    if exe in _ENV_CACHE:
        return _ENV_CACHE[exe]
    res = None
    if os.path.isfile(exe) and os.access(exe, os.X_OK):
        try:
            p = subprocess.run([exe, '-c', _ENV_SCRIPT], stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                               timeout=20, cwd=os.path.dirname(exe) or None)
            if p.returncode == 0:
                d = json.loads(p.stdout.decode('utf-8', 'replace').strip().splitlines()[-1])
                if isinstance(d, dict) and isinstance(d.get('version'), str):
                    res = d
        except Exception:
            res = None
    _ENV_CACHE[exe] = res
    return res


def _version_key(v):
    parts = []
    for x in re.split(r'[.+-]', v or ''):
        m = re.match(r'(\d+)', x)
        parts.append(int(m.group(1)) if m else -1)
    return parts


def env_record(exe, info, full=False):
    rec = {'executable': os.path.abspath(exe), 'version': info['version'],
           'is_virtualenv': bool(info.get('is_virtualenv'))}
    if full:
        rec['prefix'] = info.get('prefix', '')
        rec['sys_path'] = list(info.get('sys_path') or [])
    return rec


def collect_envs(exes):
    out = []
    seen = set()
    for exe in exes:
        if not exe:
            continue
        exe = os.path.abspath(exe)
        info = query_env(exe)
        if info is None:
            continue
        key = (os.path.realpath(exe), os.path.realpath(info.get('prefix') or ''))
        if key in seen:
            continue
        seen.add(key)
        out.append(env_record(exe, info))
    out.sort(key=lambda r: ([-x for x in _version_key(r['version'])], r['executable']))
    return out


def _venv_python(d):
    for rel in (('bin', 'python'), ('bin', 'python3'), ('Scripts', 'python.exe')):
        p = os.path.join(d, *rel)
        if os.path.isfile(p):
            return p
    return None


def system_pythons():
    exes = []
    pat = re.compile(r'^python(\d+(\.\d+)?)?(\.exe)?$')
    seen_dirs = set()
    for d in os.environ.get('PATH', '').split(os.pathsep):
        if not d:
            continue
        d = os.path.abspath(d)
        if d in seen_dirs:
            continue
        seen_dirs.add(d)
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            if pat.match(n):
                p = os.path.join(d, n)
                if os.path.isfile(p) and os.access(p, os.X_OK):
                    exes.append(p)
    if sys.executable:
        exes.append(sys.executable)
    ve = os.environ.get('VIRTUAL_ENV')
    if ve:
        exes.append(_venv_python(ve))
    return exes


def find_virtualenvs(path=None):
    cands = []
    if path is not None:
        try:
            for n in sorted(os.listdir(path)):
                d = os.path.join(path, n)
                if os.path.isdir(d):
                    cands.append(_venv_python(d))
        except OSError:
            pass
    home = os.path.join(os.path.expanduser('~'), '.virtualenvs')
    if os.path.isdir(home):
        try:
            for n in sorted(os.listdir(home)):
                cands.append(_venv_python(os.path.join(home, n)))
        except OSError:
            pass
    roots = [os.getcwd()]
    if ROOT[0] and ROOT[0] not in roots:
        roots.append(ROOT[0])
    for r in roots:
        for n in ('.venv', 'venv'):
            d = os.path.join(r, n)
            if os.path.isdir(d):
                cands.append(_venv_python(d))
    envs = collect_envs([c for c in cands if c])
    return [e for e in envs if e['is_virtualenv']]


def env_info(exe):
    if exe is None:
        exe = PROJECT_CFG.get('environment_path') or None
    if exe is None:
        import shutil
        exe = shutil.which('python3') or sys.executable
    import shutil
    if not os.path.exists(exe) and os.sep not in exe:
        w = shutil.which(exe)
        if w:
            exe = w
    info = query_env(exe)
    if info is None:
        raise Fail('not a valid Python executable: %s' % exe)
    return env_record(exe, info, full=True)


# ---------------------------------------------------------------------------
# Project configuration
# ---------------------------------------------------------------------------

def _defaults_cfg():
    return {'environment_path': '', 'sys_path': [], 'added_sys_path': [],
            'smart_sys_path': True}


def load_project_config(root):
    """Load <root>/.sith/project.json into PROJECT_CFG; returns raw dict or None."""
    p = os.path.join(root, '.sith', 'project.json')
    if not os.path.isfile(p):
        return None
    try:
        with open(p, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    cfg = _defaults_cfg()
    ep = data.get('environment_path')
    cfg['environment_path'] = ep if isinstance(ep, str) else ''
    for k in ('sys_path', 'added_sys_path'):
        v = data.get(k)
        if isinstance(v, str):
            v = [v]
        cfg[k] = [x for x in v if isinstance(x, str)] if isinstance(v, list) else []
    if isinstance(data.get('smart_sys_path'), bool):
        cfg['smart_sys_path'] = data['smart_sys_path']
    PROJECT_CFG.update(cfg)
    for k in SETTINGS:
        v = data.get(k)
        if isinstance(v, bool):
            SETTINGS[k] = v
        elif isinstance(v, str) and v.lower() in ('true', 'false'):
            SETTINGS[k] = v.lower() == 'true'
    settings = data.get('settings')
    if isinstance(settings, dict):
        for k, v in settings.items():
            if k in SETTINGS and isinstance(v, bool):
                SETTINGS[k] = v
    return data


def _split_paths(v):
    return [p for p in (x.strip() for x in v.split(',')) if p]


def project_init(d, opts):
    d = os.path.abspath(d)
    if not os.path.isdir(d):
        raise Fail('directory not found: %s' % d)
    sd = os.path.join(d, '.sith')
    p = os.path.join(sd, 'project.json')
    cfg = _defaults_cfg()
    if os.path.isfile(p):
        try:
            with open(p, 'r', encoding='utf-8') as f:
                old = json.load(f)
        except (OSError, ValueError):
            old = None
        if isinstance(old, dict):
            cfg.update(old)
    if '--environment' in opts:
        cfg['environment_path'] = opts['--environment']
    if '--sys-path' in opts:
        cfg['sys_path'] = _split_paths(opts['--sys-path'])
    if '--added-sys-path' in opts:
        cfg['added_sys_path'] = _split_paths(opts['--added-sys-path'])
    if '--smart-sys-path' in opts:
        cfg['smart_sys_path'] = opts['--smart-sys-path']
    try:
        os.makedirs(sd, exist_ok=True)
        with open(p, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, indent=2)
            f.write('\n')
    except OSError as e:
        raise Fail('cannot write project config: %s' % e)
    return {'path': p, 'config': cfg}


# ---------------------------------------------------------------------------
# Scope context
# ---------------------------------------------------------------------------

def scope_context(path, text, line, col):
    lines = text.split('\n')
    cur_line = lines[line - 1]
    before = cur_line[:col]
    blank_before = not before.strip()
    indent = len(before) if blank_before else indent_of(cur_line)
    an = Analyzer(path, text)
    scope = find_cursor_scope(an, CursorInfo(line, col, indent, blank_before))
    out = []
    s = scope
    while s is not None:
        n = s.node
        if isinstance(n, SCOPE_DEF_NODES):
            out.append({'name': n.name,
                        'type': 'class' if isinstance(n, ast.ClassDef) else 'function',
                        'line': n.lineno, 'column': def_name_col(an, n)})
        s = s.parent
    out.reverse()
    return out


# ---------------------------------------------------------------------------
# Interpreter namespaces
# ---------------------------------------------------------------------------

def load_namespaces(path):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except OSError as e:
        raise Fail('cannot read namespaces file: %s' % e)
    except ValueError as e:
        raise Fail('invalid namespaces JSON: %s' % e)
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise Fail('namespaces file must contain a JSON array of objects')
    out = []
    for ns in data:
        if not isinstance(ns, dict):
            raise Fail('namespaces file must contain a JSON array of objects')
        d = {}
        for k, v in ns.items():
            if not isinstance(k, str):
                continue
            if isinstance(v, dict):
                e = dict(v)
                if not isinstance(e.get('type'), str) or not e.get('type'):
                    e['type'] = 'object'
            else:
                e = {'type': type(v).__name__ if v is not None else 'NoneType',
                     'value': v if isinstance(v, str) else json.dumps(v)}
            d[k] = e
        out.append(d)
    return out


def parse_setting(kv):
    if '=' not in kv:
        raise Fail('invalid setting (expected key=value): %s' % kv)
    k, v = kv.split('=', 1)
    k = k.strip()
    if k not in SETTINGS:
        raise Fail('unknown setting: %s' % k)
    lv = v.strip().lower()
    if lv not in ('true', 'false'):
        raise Fail('invalid value for setting %s: %s' % (k, v))
    return k, lv == 'true'


COMMANDS = ('complete', 'infer', 'goto', 'signatures', 'references', 'search', 'names',
            'rename', 'inline', 'extract-variable', 'extract-function', 'errors',
            'context', 'env', 'project')
USAGE = ('usage: sith.py {complete,infer,goto,signatures,references} <file> <line> <col> '
         '| search <query> | names <file> [--all-scopes] | errors <file> '
         '| rename <file> <line> <col> --new-name NAME [--diff] '
         '| inline <file> <line> <col> [--diff] '
         '| extract-variable|extract-function <file> <line> <col> --until L:C --name NAME '
         '[--diff] | context <file> <line> <col> '
         '| env list|find-virtualenvs [--path DIR]|info [EXE] '
         '| project init [DIR] [--environment EXE] [--sys-path P,...] '
         '[--added-sys-path P,...] '
         '[--interpreter --namespaces FILE] [--setting key=value] '
         '[--fuzzy] [--follow-imports] [--scope file|project] [--project DIR]')


def emit(key, val):
    sys.stdout.write(json.dumps({key: val}, separators=(',', ':')) + '\n')


def emit_obj(obj):
    sys.stdout.write(json.dumps(obj, separators=(',', ':')) + '\n')


def main(argv):
    args = argv[1:]
    fuzzy = False
    project = None
    scope = 'file'
    all_scopes = False
    diff = False
    opts = {}
    pos = []
    interpreter = False
    namespaces = None
    cli_settings = []
    valued = ('--new-name', '--name', '--until', '--environment', '--sys-path',
              '--added-sys-path', '--path', '--smart-sys-path')
    i = 0
    while i < len(args):
        a = args[i]
        if a == '--interpreter':
            interpreter = True
        elif a in ('--namespaces', '--setting'):
            if i + 1 >= len(args):
                raise Fail('%s requires a value' % a)
            if a == '--namespaces':
                namespaces = args[i + 1]
            else:
                cli_settings.append(parse_setting(args[i + 1]))
            i += 1
        elif a.startswith('--namespaces='):
            namespaces = a.split('=', 1)[1]
        elif a.startswith('--setting='):
            cli_settings.append(parse_setting(a.split('=', 1)[1]))
        elif a == '--fuzzy':
            fuzzy = True
        elif a == '--follow-imports':
            FOLLOW[0] = True
        elif a == '--all-scopes':
            all_scopes = True
        elif a == '--diff':
            diff = True
        elif a in valued:
            if i + 1 >= len(args):
                raise Fail('%s requires a value' % a)
            opts[a] = args[i + 1]
            i += 1
        elif a.split('=', 1)[0] in valued and '=' in a:
            k, v = a.split('=', 1)
            opts[k] = v
        elif a in ('--project', '--scope'):
            if i + 1 >= len(args):
                raise Fail('%s requires a value' % a)
            if a == '--project':
                project = args[i + 1]
            else:
                scope = args[i + 1]
            i += 1
        elif a.startswith('--project='):
            project = a.split('=', 1)[1]
        elif a.startswith('--scope='):
            scope = a.split('=', 1)[1]
        else:
            pos.append(a)
        i += 1
    if not pos or pos[0] not in COMMANDS:
        raise Fail(USAGE)
    cmd = pos[0]
    if scope not in ('file', 'project'):
        raise Fail('--scope must be "file" or "project"')
    if namespaces is not None and not interpreter:
        raise Fail('--namespaces requires --interpreter')
    if '--smart-sys-path' in opts:
        v = opts['--smart-sys-path'].strip().lower()
        if v not in ('true', 'false'):
            raise Fail('--smart-sys-path must be true or false')
        opts['--smart-sys-path'] = v == 'true'
    if cmd == 'env':
        if len(pos) < 2 or pos[1] not in ('list', 'find-virtualenvs', 'info'):
            raise Fail('usage: sith.py env list|find-virtualenvs [--path DIR]|info [EXE]')
        sub = pos[1]
        if (sub == 'info' and len(pos) > 3) or (sub != 'info' and len(pos) != 2):
            raise Fail(USAGE)
    elif cmd == 'project':
        if len(pos) < 2 or pos[1] != 'init' or len(pos) > 3:
            raise Fail('usage: sith.py project init [DIR] [--environment EXE] '
                       '[--sys-path P,...] [--added-sys-path P,...]')
    else:
        nargs = {'search': 2, 'names': 2, 'errors': 2}.get(cmd, 4)
        if len(pos) != nargs:
            raise Fail(USAGE)
    if project is not None:
        if not os.path.isdir(project):
            raise Fail('project directory not found: %s' % project)
        ROOT[0] = os.path.abspath(project)

    def apply_settings():
        load_project_config(ROOT[0] or os.getcwd())
        for k, v in cli_settings:
            SETTINGS[k] = v

    if cmd == 'project':
        d = pos[2] if len(pos) > 2 else (project or os.getcwd())
        emit_obj(project_init(d, opts))
        return 0
    if cmd == 'env':
        apply_settings()
        sub = pos[1]
        if sub == 'list':
            emit('environments', collect_envs(system_pythons()))
        elif sub == 'find-virtualenvs':
            p = opts.get('--path')
            if p is not None and not os.path.isdir(p):
                raise Fail('directory not found: %s' % p)
            emit('environments', find_virtualenvs(p))
        else:
            emit('environment', env_info(pos[2] if len(pos) > 2 else None))
        return 0
    if interpreter and namespaces is not None and \
            cmd in ('complete', 'infer', 'goto', 'signatures'):
        NAMESPACES[:] = load_namespaces(namespaces)
    # avoid importing from the tool's own directory
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if p and os.path.abspath(p) != here]
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
    if cmd == 'search':
        if ROOT[0] is None:
            ROOT[0] = os.path.abspath(os.getcwd())
        apply_settings()
        emit('results', search(pos[1]))
        return 0
    path = pos[1]
    if cmd == 'rename':
        if '--new-name' not in opts:
            raise Fail('rename requires --new-name')
        if not valid_ident(opts['--new-name']):
            raise Fail('invalid identifier: %r' % opts['--new-name'])
    if cmd in ('extract-variable', 'extract-function'):
        if '--name' not in opts:
            raise Fail('%s requires --name' % cmd)
        if not valid_ident(opts['--name']):
            raise Fail('invalid identifier: %r' % opts['--name'])
        until = parse_until(opts.get('--until'))
    if cmd == 'errors':
        apply_settings()
    text = read_source(path)
    if cmd == 'errors':
        emit('errors', find_errors(text))
        return 0
    if ROOT[0] is None:
        ROOT[0] = os.path.dirname(os.path.abspath(path))
    apply_settings()
    MAIN_PATH[0] = os.path.abspath(path)
    if cmd == 'names':
        emit('names', list_names(path, text, all_scopes))
        return 0
    try:
        line = int(pos[2])
        col = int(pos[3])
    except ValueError:
        raise Fail('line and column must be integers')
    lines = text.split('\n')
    if line < 1 or line > len(lines):
        raise Fail('line out of range')
    if col < 0 or col > len(lines[line - 1]):
        raise Fail('column out of range')
    if cmd == 'rename':
        do_rename(path, text, line, col, opts['--new-name'], diff)
        return 0
    if cmd == 'inline':
        do_inline(path, text, line, col, diff)
        return 0
    if cmd == 'extract-variable':
        do_extract_variable(path, text, line, col, until[0], until[1], opts['--name'],
                            diff)
        return 0
    if cmd == 'extract-function':
        do_extract_function(path, text, line, col, until[0], until[1], opts['--name'],
                            diff)
        return 0
    if cmd == 'complete':
        comps = complete(path, text, line, col, fuzzy)
        emit('completions', comps)
        return 0
    if cmd == 'context':
        emit('context', scope_context(path, text, line, col))
        return 0
    if cmd == 'signatures':
        DYNAMIC[0] = SETTINGS['dynamic_params']
        emit('signatures', signatures(path, text, line, col))
        return 0
    if cmd == 'references':
        emit('references', references(path, text, line, col, scope))
        return 0
    if cmd == 'infer':
        DYNAMIC[0] = SETTINGS['dynamic_params']
    defs = navigate(path, text, line, col, cmd)
    emit('definitions', defs)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv))
    except Fail as e:
        sys.stderr.write('error: %s\n' % e)
        sys.exit(1)
