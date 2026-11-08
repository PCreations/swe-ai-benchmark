#!/usr/bin/env python3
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

sys.setrecursionlimit(10000)

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
# Never let the tool's own directory shadow real modules while importing.
sys.path[:] = [p for p in sys.path
               if os.path.abspath(p or os.getcwd()) != _SCRIPT_DIR]

KEYWORDS = sorted(keyword.kwlist)
_KEYWORD_SET = set(KEYWORDS)
_BUILTIN_SKIP = {'_', 'True', 'False', 'None'}
_UNSET = object()


class SithError(Exception):
    pass


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

def split_lines(text):
    return re.split(r'\r\n|\r|\n', text)


def is_ident_char(c):
    return c == '_' or c.isalnum() or ('a' + c).isidentifier()


def leading_ws(s):
    return len(s) - len(s.lstrip(' \t\f'))


CODE, STR, COM = 0, 1, 2
_STR_PREFIXES = {'r', 'u', 'b', 'f', 'br', 'rb', 'fr', 'rf'}


class ScanResult:
    def __init__(self, mask, spans, in_string, in_comment):
        self.mask = mask
        self.spans = spans
        self.in_string = in_string
        self.in_comment = in_comment

    def span_start(self, idx):
        for s, e, _ in reversed(self.spans):
            if s <= idx < e:
                return s
        return None


def scan_code(text):
    """Classify every character of text as code, string or comment."""
    n = len(text)
    mask = bytearray(n)
    spans = []
    in_string = in_comment = False
    i = 0
    while i < n:
        c = text[i]
        if c == '#':
            j = text.find('\n', i)
            if j == -1:
                j = n
                in_comment = True
            for k in range(i, j):
                mask[k] = COM
            i = j
            continue
        if c in '"\'':
            start = i
            p = i
            while p > 0 and i - p < 2 and text[p - 1].isalpha():
                p -= 1
            while p < i:
                pref = text[p:i]
                if pref.lower() in _STR_PREFIXES and (p == 0 or not is_ident_char(text[p - 1])):
                    start = p
                    break
                p += 1
            q = c * 3 if text.startswith(c * 3, i) else c
            j = i + len(q)
            closed = False
            while j < n:
                ch = text[j]
                if ch == '\\':
                    j += 2
                    continue
                if text.startswith(q, j):
                    j += len(q)
                    closed = True
                    break
                if len(q) == 1 and ch == '\n':
                    break
                j += 1
            j = min(j, n)
            for k in range(start, j):
                mask[k] = STR
            spans.append((start, j, closed))
            if not closed and j >= n:
                in_string = True
            i = j
            continue
        i += 1
    return ScanResult(mask, spans, in_string, in_comment)


# ---------------------------------------------------------------------------
# Tolerant parsing
# ---------------------------------------------------------------------------

_OPEN = {'(': ')', '[': ']', '{': '}'}
_CLOSE = {')': '(', ']': '[', '}': '{'}


def _try_parse(lines):
    try:
        return ast.parse('\n'.join(lines)), None
    except SyntaxError as e:
        return None, e
    except (ValueError, MemoryError, RecursionError, TypeError):
        return None, False


def _unclosed_bracket_line(lines):
    text = '\n'.join(lines)
    sc = scan_code(text)
    stack = []
    for i, c in enumerate(text):
        if sc.mask[i] != CODE:
            continue
        if c in _OPEN:
            stack.append(i)
        elif c in _CLOSE:
            if stack and text[stack[-1]] == _CLOSE[c]:
                stack.pop()
            else:
                return text.count('\n', 0, i) + 1
    if stack:
        return text.count('\n', 0, stack[0]) + 1
    return None


def _repair(lines, max_iter=None):
    lines = list(lines)
    tried = {}
    limit = max_iter if max_iter is not None else 3 * len(lines) + 20
    for _ in range(limit):
        tree, err = _try_parse(lines)
        if tree is not None:
            return tree
        if err is False or err is None:
            return None
        target = _unclosed_bracket_line(lines)
        if target is None or tried.get(target - 1, 0) >= 3:
            target = err.lineno or len(lines)
        idx = min(max(target, 1), len(lines)) - 1
        while idx >= 0 and tried.get(idx, 0) >= 3:
            idx -= 1
        if idx < 0:
            return None
        state = tried.get(idx, 0)
        if state == 0 and isinstance(err, IndentationError) and 'unexpected indent' in str(err.msg):
            state = 1
        line = lines[idx]
        if state == 0:
            lines[idx] = line[:leading_ws(line)] + 'pass'
        elif state == 1:
            prev = ''
            for k in range(idx - 1, -1, -1):
                if lines[k].strip() and not lines[k].lstrip().startswith('#'):
                    prev = lines[k]
                    break
            ind = prev[:leading_ws(prev)]
            if prev.rstrip().endswith(':'):
                ind += '    '
            lines[idx] = ind + 'pass'
        else:
            lines[idx] = ''
        tried[idx] = state + 1
    return None


def tolerant_parse(lines, cursor_line=None):
    tree, err = _try_parse(lines)
    if tree is not None:
        return tree
    tree = _repair(lines)
    if tree is not None:
        return tree
    n = len(lines)
    start = min(cursor_line or n, n)
    for k in range(start, -1, -1):
        cand = lines[:k] + [''] * (n - k)
        tree = _repair(cand, max_iter=2 * k + 10)
        if tree is not None:
            return tree
    return ast.Module(body=[], type_ignores=[])


# ---------------------------------------------------------------------------
# Scopes and definitions
# ---------------------------------------------------------------------------

_INFERRING = set()


class Definition:
    def __init__(self, name, kind, scope, pos, node=None, value=None, extra=None):
        self.name = name
        self.kind = kind
        self.scope = scope
        self.pos = pos
        self.node = node
        self.value = value
        self.extra = extra
        self._cache = _UNSET
        self._star = _UNSET

    def infer(self):
        if self._cache is not _UNSET:
            return self._cache
        if self in _INFERRING:
            return None
        _INFERRING.add(self)
        try:
            result = _infer_definition(self)
        except Exception:
            result = None
        finally:
            _INFERRING.discard(self)
        self._cache = result
        return result

    def star_module(self):
        if self._star is _UNSET:
            self._star = None
            if self in _INFERRING:
                return None
            _INFERRING.add(self)
            try:
                mod, level = self.extra
                self._star = resolve_module(mod or '', self.scope.ctx, level)
            except Exception:
                self._star = None
            finally:
                _INFERRING.discard(self)
        return self._star


class BuiltinEntry:
    kind = 'builtin'

    def __init__(self, name):
        self.name = name

    def infer(self):
        try:
            return wrap_real(getattr(builtins, self.name))
        except Exception:
            return None


class RealAttr:
    kind = 'real'

    def __init__(self, owner, name, class_only=False):
        self.owner = owner
        self.name = name
        self.class_only = class_only

    def infer(self):
        try:
            if self.class_only:
                try:
                    static = inspect.getattr_static(self.owner, self.name)
                except AttributeError:
                    static = None
                if static is not None and inspect.isdatadescriptor(static) \
                        and not inspect.isclass(static):
                    return None
            with _quiet():
                obj = getattr(self.owner, self.name)
            return wrap_real(obj)
        except BaseException:
            return None


class Scope:
    def __init__(self, node, parent, kind, ctx):
        self.node = node
        self.parent = parent
        self.kind = kind
        self.ctx = ctx
        self.children = []
        self.defs = []
        if parent is not None:
            parent.children.append(self)
        ctx.scope_of[node] = self

    def add(self, d):
        self.defs.append(d)

    def finalize(self):
        self.defs.sort(key=lambda d: d.pos)
        for c in self.children:
            c.finalize()

    def find(self, name, pos):
        aug = None
        for d in reversed(self.defs):
            if pos is not None and not d.pos < pos:
                continue
            if d.kind == 'star':
                if name.startswith('_'):
                    continue
                m = d.star_module()
                if m is not None:
                    e = m.names().get(name)
                    if e is not None:
                        return e
                continue
            if d.name != name:
                continue
            if d.kind == 'aug':
                aug = aug or d
                continue
            return d
        return aug

    def visible(self, pos):
        out = {}
        for d in self.defs:
            if pos is not None and not d.pos < pos:
                continue
            if d.kind == 'star':
                m = d.star_module()
                if m is not None:
                    for n, e in m.names().items():
                        if not n.startswith('_'):
                            out[n] = e
                continue
            if d.kind == 'aug' and d.name in out:
                continue
            out[d.name] = d
        return out


def iter_target_leaves(t, path):
    if isinstance(t, (ast.Tuple, ast.List)):
        for i, e in enumerate(t.elts):
            if isinstance(e, ast.Starred):
                yield from iter_target_leaves(e.value, path + [None])
            else:
                yield from iter_target_leaves(e, path + [i])
    elif isinstance(t, ast.Starred):
        yield from iter_target_leaves(t.value, path + [None])
    else:
        yield t, path


class Builder:
    def __init__(self, ctx):
        self.ctx = ctx

    def build(self, tree):
        s = Scope(tree, None, 'module', self.ctx)
        self.stmts(tree.body, s)
        s.finalize()
        return s

    def stmts(self, body, scope):
        for st in body:
            self.stmt(st, scope)

    def target(self, t, scope, kind, value, pos_override=None):
        for leaf, path in iter_target_leaves(t, []):
            if isinstance(leaf, ast.Name):
                pos = pos_override or (leaf.lineno, leaf.col_offset)
                scope.add(Definition(leaf.id, kind, scope, pos, node=leaf,
                                     value=value, extra=path))
            else:
                self.expr(leaf, scope)

    def args_exprs(self, args, scope):
        for d in list(args.defaults) + [d for d in args.kw_defaults if d is not None]:
            self.expr(d, scope)
        allargs = list(getattr(args, 'posonlyargs', [])) + list(args.args) + list(args.kwonlyargs)
        for a in allargs + [x for x in (args.vararg, args.kwarg) if x is not None]:
            if a.annotation is not None:
                self.expr(a.annotation, scope)

    def add_params(self, args, scope, func):
        pos = (func.lineno, func.col_offset)
        positional = list(getattr(args, 'posonlyargs', [])) + list(args.args)
        defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
        for i, a in enumerate(positional):
            scope.add(Definition(a.arg, 'param', scope, pos, node=a,
                                 extra=(func, i, defaults[i], 'normal')))
        if args.vararg is not None:
            scope.add(Definition(args.vararg.arg, 'param', scope, pos, node=args.vararg,
                                 extra=(func, -1, None, 'vararg')))
        for a, d in zip(args.kwonlyargs, args.kw_defaults):
            scope.add(Definition(a.arg, 'param', scope, pos, node=a,
                                 extra=(func, -1, d, 'kwonly')))
        if args.kwarg is not None:
            scope.add(Definition(args.kwarg.arg, 'param', scope, pos, node=args.kwarg,
                                 extra=(func, -1, None, 'kwarg')))

    def handler(self, h, scope):
        if h.type is not None:
            self.expr(h.type, scope)
        if h.name:
            scope.add(Definition(h.name, 'except', scope, (h.lineno, h.col_offset),
                                 node=h, value=h.type))
        self.stmts(h.body, scope)

    def stmt(self, st, scope):
        ctx = self.ctx
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in st.decorator_list:
                self.expr(d, scope)
            self.args_exprs(st.args, scope)
            if st.returns is not None:
                self.expr(st.returns, scope)
            scope.add(Definition(st.name, 'def', scope, (st.lineno, st.col_offset), node=st))
            fs = Scope(st, scope, 'function', ctx)
            self.add_params(st.args, fs, st)
            self.stmts(st.body, fs)
        elif isinstance(st, ast.ClassDef):
            for d in st.decorator_list:
                self.expr(d, scope)
            for b in st.bases:
                self.expr(b, scope)
            for k in st.keywords:
                self.expr(k.value, scope)
            scope.add(Definition(st.name, 'class', scope, (st.lineno, st.col_offset), node=st))
            cs = Scope(st, scope, 'class', ctx)
            self.stmts(st.body, cs)
        elif isinstance(st, ast.Assign):
            self.expr(st.value, scope)
            for t in st.targets:
                self.target(t, scope, 'assign', st.value)
        elif isinstance(st, ast.AnnAssign):
            self.expr(st.annotation, scope)
            if st.value is not None:
                self.expr(st.value, scope)
            if isinstance(st.target, ast.Name):
                scope.add(Definition(st.target.id, 'assign', scope,
                                     (st.target.lineno, st.target.col_offset),
                                     node=st.target, value=st.value, extra=[],
                                     ))
                scope.defs[-1].annotation = st.annotation
            else:
                self.expr(st.target, scope)
        elif isinstance(st, ast.AugAssign):
            self.expr(st.value, scope)
            if isinstance(st.target, ast.Name):
                scope.add(Definition(st.target.id, 'aug', scope,
                                     (st.target.lineno, st.target.col_offset), node=st.target))
            else:
                self.expr(st.target, scope)
        elif isinstance(st, (ast.For, ast.AsyncFor)):
            self.expr(st.iter, scope)
            self.target(st.target, scope, 'for', st.iter)
            self.stmts(st.body, scope)
            self.stmts(st.orelse, scope)
        elif isinstance(st, (ast.With, ast.AsyncWith)):
            for item in st.items:
                self.expr(item.context_expr, scope)
                if item.optional_vars is not None:
                    self.target(item.optional_vars, scope, 'with', item.context_expr)
            self.stmts(st.body, scope)
        elif isinstance(st, ast.Import):
            for a in st.names:
                if a.asname:
                    scope.add(Definition(a.asname, 'import', scope, (st.lineno, st.col_offset),
                                         node=st, extra=a.name))
                else:
                    first = a.name.split('.')[0]
                    scope.add(Definition(first, 'import', scope, (st.lineno, st.col_offset),
                                         node=st, extra=first))
        elif isinstance(st, ast.ImportFrom):
            for a in st.names:
                if a.name == '*':
                    scope.add(Definition('*', 'star', scope, (st.lineno, st.col_offset),
                                         node=st, extra=(st.module, st.level or 0)))
                else:
                    scope.add(Definition(a.asname or a.name, 'importfrom', scope,
                                         (st.lineno, st.col_offset), node=st,
                                         extra=(st.module, st.level or 0, a.name)))
        else:
            for child in ast.iter_child_nodes(st):
                if isinstance(child, ast.stmt):
                    self.stmt(child, scope)
                elif isinstance(child, ast.ExceptHandler):
                    self.handler(child, scope)
                elif type(child).__name__ == 'match_case':
                    self.expr(child.pattern, scope)
                    if child.guard is not None:
                        self.expr(child.guard, scope)
                    self.stmts(child.body, scope)
                else:
                    self.expr(child, scope)

    def expr(self, node, scope):
        if node is None:
            return
        ctx = self.ctx
        if isinstance(node, ast.Lambda):
            self.args_exprs(node.args, scope)
            ls = Scope(node, scope, 'lambda', ctx)
            self.add_params(node.args, ls, node)
            self.expr(node.body, ls)
            return
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            cs = Scope(node, scope, 'comp', ctx)
            for i, g in enumerate(node.generators):
                self.expr(g.iter, scope if i == 0 else cs)
                self.target(g.target, cs, 'for', g.iter,
                            pos_override=(node.lineno, node.col_offset))
                for c in g.ifs:
                    self.expr(c, cs)
            if isinstance(node, ast.DictComp):
                self.expr(node.key, cs)
                self.expr(node.value, cs)
            else:
                self.expr(node.elt, cs)
            return
        if isinstance(node, ast.NamedExpr):
            self.expr(node.value, scope)
            s = scope
            while s.kind == 'comp' and s.parent is not None:
                s = s.parent
            if isinstance(node.target, ast.Name):
                s.add(Definition(node.target.id, 'assign', s,
                                 (node.target.lineno, node.target.col_offset),
                                 node=node.target, value=node.value, extra=[]))
            return
        tname = type(node).__name__
        if tname in ('MatchAs', 'MatchStar') and getattr(node, 'name', None):
            scope.add(Definition(node.name, 'statement', scope,
                                 (node.lineno, node.col_offset), node=node))
        elif tname == 'MatchMapping' and getattr(node, 'rest', None):
            scope.add(Definition(node.rest, 'statement', scope,
                                 (node.lineno, node.col_offset), node=node))
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, ast.stmt):
                self.stmt(ch, scope)
            else:
                self.expr(ch, scope)


# ---------------------------------------------------------------------------
# Module contexts and resolution
# ---------------------------------------------------------------------------

_CONTEXTS = {}
PROJECT_DIR = None


class ModuleContext:
    def __init__(self, path, text, cursor_line=None, is_package=False):
        self.path = os.path.abspath(path)
        self.dir = os.path.dirname(self.path)
        self.is_package = is_package
        self.lines = split_lines(text)
        self.scope_of = {}
        self.tree = tolerant_parse(self.lines, cursor_line)
        self.module_scope = Builder(self).build(self.tree)
        self.self_attr_cache = {}
        _CONTEXTS[self.path] = self


def load_context(path, is_package=False):
    ap = os.path.abspath(path)
    if ap in _CONTEXTS:
        return _CONTEXTS[ap]
    try:
        with open(ap, 'rb') as f:
            data = f.read()
        text = data.decode('utf-8', errors='replace')
        if text.startswith('\ufeff'):
            text = text[1:]
    except OSError:
        return None
    return ModuleContext(ap, text, is_package=is_package)


def find_static(base, parts):
    path = base
    for i, p in enumerate(parts):
        last = i == len(parts) - 1
        pkg_dir = os.path.join(path, p)
        init = os.path.join(pkg_dir, '__init__.py')
        if last:
            f = os.path.join(path, p + '.py')
            if os.path.isfile(f):
                c = load_context(f)
                return StaticModule(c, '.'.join(parts)) if c else None
            if os.path.isfile(init):
                c = load_context(init, is_package=True)
                return StaticModule(c, '.'.join(parts)) if c else None
            return None
        if not os.path.isdir(pkg_dir):
            return None
        path = pkg_dir
    return None


@contextlib.contextmanager
def _quiet():
    out, err = sys.stdout, sys.stderr
    sys.stdout = io.StringIO()
    sys.stderr = io.StringIO()
    try:
        yield
    finally:
        sys.stdout, sys.stderr = out, err


_REAL_CACHE = {}


def import_real(name):
    if not name:
        return None
    if name in _REAL_CACHE:
        return _REAL_CACHE[name]
    mod = None
    try:
        with _quiet():
            mod = importlib.import_module(name)
    except BaseException:
        mod = None
    v = RealModule(mod) if mod is not None else None
    _REAL_CACHE[name] = v
    return v


def resolve_module(dotted, ctx, level=0):
    parts = [p for p in dotted.split('.') if p] if dotted else []
    if level > 0:
        base = ctx.dir
        for _ in range(level - 1):
            base = os.path.dirname(base)
        if not parts:
            init = os.path.join(base, '__init__.py')
            if os.path.isfile(init):
                c = load_context(init, is_package=True)
                return StaticModule(c, os.path.basename(base)) if c else None
            return StaticModule(None, os.path.basename(base), pkg_dir=base)
        return find_static(base, parts)
    if not parts:
        return None
    for base in (ctx.dir, PROJECT_DIR):
        if base:
            m = find_static(base, parts)
            if m is not None:
                return m
    return import_real(dotted)


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

class Value:
    kind = None
    type_name = None

    def names(self):
        return {}

    def get_attr(self, name):
        e = self.names().get(name)
        return e.infer() if e is not None else None

    def call(self):
        return None


def _safe_dir(obj):
    try:
        return [n for n in dir(obj) if isinstance(n, str)]
    except Exception:
        return []


class RealModule(Value):
    kind = 'module'

    def __init__(self, obj):
        self.obj = obj

    def names(self):
        return {n: RealAttr(self.obj, n) for n in _safe_dir(self.obj) if not n.startswith('_')}

    def get_attr(self, name):
        try:
            with _quiet():
                return wrap_real(getattr(self.obj, name))
        except BaseException:
            pass
        modname = getattr(self.obj, '__name__', None)
        if isinstance(modname, str):
            return import_real(modname + '.' + name)
        return None


_CONSTRUCTIBLE = (str, bytes, int, float, complex, bool, list, dict, set,
                  frozenset, tuple, bytearray)


class RealClass(Value):
    kind = 'class'

    def __init__(self, obj):
        self.obj = obj

    def names(self):
        return {n: RealAttr(self.obj, n) for n in _safe_dir(self.obj)}

    def get_attr(self, name):
        try:
            return wrap_real(getattr(self.obj, name))
        except Exception:
            return None

    def call(self):
        if self.obj in _CONSTRUCTIBLE:
            try:
                return RealInstance(self.obj, self.obj())
            except Exception:
                pass
        return RealInstance(self.obj)


class RealInstance(Value):
    kind = 'instance'

    def __init__(self, cls, obj=_UNSET):
        self.cls = cls
        self.obj = obj
        self.type_name = getattr(cls, '__name__', 'object')

    def names(self):
        if self.obj is not _UNSET:
            return {n: RealAttr(self.obj, n) for n in _safe_dir(self.obj)}
        return {n: RealAttr(self.cls, n, class_only=True) for n in _safe_dir(self.cls)}


class RealFunction(Value):
    kind = 'function'

    def __init__(self, obj):
        self.obj = obj

    def names(self):
        return {n: RealAttr(self.obj, n) for n in _safe_dir(self.obj)}


def wrap_real(obj):
    if inspect.ismodule(obj):
        return RealModule(obj)
    if inspect.isclass(obj):
        return RealClass(obj)
    if inspect.isroutine(obj):
        return RealFunction(obj)
    return RealInstance(type(obj), obj)


class StaticModule(Value):
    kind = 'module'

    def __init__(self, ctx, name, pkg_dir=None):
        self.ctx = ctx
        self.name = name
        if pkg_dir is None and ctx is not None and ctx.is_package:
            pkg_dir = ctx.dir
        self.pkg_dir = pkg_dir

    def names(self):
        if self.ctx is None:
            return {}
        return {n: e for n, e in self.ctx.module_scope.visible(None).items()
                if not n.startswith('_')}

    def get_attr(self, name):
        if self.ctx is not None:
            e = self.ctx.module_scope.find(name, None)
            if e is not None:
                v = e.infer()
                if v is not None:
                    return v
        if self.pkg_dir:
            return find_static(self.pkg_dir, [name])
        return None


def _iter_nodes_no_scopes(body):
    stack = list(body)
    while stack:
        n = stack.pop(0)
        yield n
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        stack.extend(ast.iter_child_nodes(n))


class UserFunction(Value):
    kind = 'function'

    def __init__(self, node, fscope):
        self.node = node
        self.fscope = fscope

    def call(self):
        if self.fscope is None:
            return None
        for n in _iter_nodes_no_scopes(self.node.body):
            if isinstance(n, ast.Return) and n.value is not None:
                try:
                    v = infer_expr(n.value, self.fscope, (n.lineno, n.col_offset))
                except Exception:
                    v = None
                if v is not None:
                    return v
        return None


class UserClass(Value):
    kind = 'class'

    def __init__(self, node, cscope):
        self.node = node
        self.cscope = cscope
        self.type_name = node.name
        self._bases = None

    def bases(self):
        if self._bases is None:
            self._bases = []
            pos = (self.node.lineno, self.node.col_offset)
            for b in self.node.bases:
                try:
                    v = infer_expr(b, self.cscope.parent, pos)
                except Exception:
                    v = None
                if isinstance(v, UserClass) and v.node is not self.node:
                    self._bases.append(v)
                elif isinstance(v, RealClass) and v.obj is not object:
                    self._bases.append(v)
        return self._bases

    def mro(self):
        out = []
        seen = set()

        def visit(c, depth):
            key = id(c.node) if isinstance(c, UserClass) else id(c.obj)
            if key in seen or depth > 50:
                return
            seen.add(key)
            out.append(c)
            if isinstance(c, UserClass):
                for b in c.bases():
                    visit(b, depth + 1)
        visit(self, 0)
        return out

    def names(self):
        out = {}
        for c in self.mro():
            if isinstance(c, UserClass):
                for n, e in c.cscope.visible(None).items():
                    out.setdefault(n, e)
            else:
                for n in _safe_dir(c.obj):
                    out.setdefault(n, RealAttr(c.obj, n, class_only=True))
        return out

    def call(self):
        return UserInstance(self)

    def self_attrs(self):
        ctx = self.cscope.ctx
        key = id(self.node)
        if key in ctx.self_attr_cache:
            return ctx.self_attr_cache[key]
        out = {}
        ctx.self_attr_cache[key] = out
        init = None
        for d in self.cscope.defs:
            if d.kind == 'def' and d.name == '__init__':
                init = d
        if init is None:
            return out
        fnode = init.node
        fscope = ctx.scope_of.get(fnode)
        params = list(getattr(fnode.args, 'posonlyargs', [])) + list(fnode.args.args)
        if not params or fscope is None:
            return out
        selfname = params[0].arg
        for n in _iter_nodes_no_scopes(fnode.body):
            if isinstance(n, ast.Assign):
                targets, value, kind = n.targets, n.value, 'assign'
            elif isinstance(n, ast.AnnAssign):
                targets, value, kind = [n.target], n.value, 'assign'
            elif isinstance(n, ast.AugAssign):
                targets, value, kind = [n.target], None, 'aug'
            else:
                continue
            for t in targets:
                for leaf, path in iter_target_leaves(t, []):
                    if isinstance(leaf, ast.Attribute) and isinstance(leaf.value, ast.Name) \
                            and leaf.value.id == selfname:
                        if kind == 'aug' and leaf.attr in out:
                            continue
                        d = Definition(leaf.attr, kind, fscope, (leaf.lineno, leaf.col_offset),
                                       node=leaf, value=value, extra=path)
                        if isinstance(n, ast.AnnAssign):
                            d.annotation = n.annotation
                        out[leaf.attr] = d
        return out


class UserInstance(Value):
    kind = 'instance'

    def __init__(self, cls):
        self.cls = cls
        self.type_name = cls.node.name

    def names(self):
        out = {}
        for c in self.cls.mro():
            if isinstance(c, UserClass):
                for n, e in c.self_attrs().items():
                    out.setdefault(n, e)
        for n, e in self.cls.names().items():
            out.setdefault(n, e)
        return out


# ---------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------

def builtin_names():
    return [n for n in dir(builtins) if n not in _BUILTIN_SKIP]


def lookup(name, scope, pos):
    s = scope
    first = True
    p = pos
    while s is not None:
        if s.kind == 'class' and not first:
            s = s.parent
            continue
        e = s.find(name, p)
        if e is not None:
            return e
        if s.kind in ('function', 'lambda'):
            p = None
        first = False
        s = s.parent
    if name not in _BUILTIN_SKIP and hasattr(builtins, name):
        return BuiltinEntry(name)
    return None


def visible_names(scope, pos):
    out = {}
    s = scope
    first = True
    while s is not None:
        if s.kind == 'class' and not first:
            s = s.parent
            continue
        for n, e in s.visible(pos).items():
            out.setdefault(n, e)
        first = False
        s = s.parent
    for n in builtin_names():
        out.setdefault(n, BuiltinEntry(n))
    return out


def _class_value_for_scope(cscope):
    return UserClass(cscope.node, cscope)


def _as_instance(v):
    if v is None:
        return None
    if v.kind == 'class':
        return v.call()
    return None


def _infer_definition(d):
    k = d.kind
    ctx = d.scope.ctx
    if k == 'def':
        return UserFunction(d.node, ctx.scope_of.get(d.node))
    if k == 'class':
        cs = ctx.scope_of.get(d.node)
        return UserClass(d.node, cs) if cs is not None else None
    if k == 'import':
        return resolve_module(d.extra, ctx)
    if k == 'importfrom':
        mod, level, attr = d.extra
        m = resolve_module(mod or '', ctx, level)
        if m is not None:
            v = m.get_attr(attr)
            if v is not None:
                return v
        full = ((mod + '.') if mod else '') + attr
        return resolve_module(full, ctx, level)
    if k == 'assign':
        node = d.value
        if node is None:
            ann = getattr(d, 'annotation', None)
            if ann is not None:
                return _as_instance(infer_expr(ann, d.scope, d.pos))
            return None
        for idx in d.extra or []:
            if isinstance(node, (ast.Tuple, ast.List)) and idx is not None \
                    and idx < len(node.elts) \
                    and not any(isinstance(e, ast.Starred) for e in node.elts):
                node = node.elts[idx]
            else:
                return None
        return infer_expr(node, d.scope, d.pos)
    if k == 'for':
        it = d.value
        elem = None
        if isinstance(it, (ast.List, ast.Tuple, ast.Set)) and it.elts \
                and not isinstance(it.elts[0], ast.Starred):
            elem = it.elts[0]
        elif isinstance(it, ast.Dict) and it.keys and it.keys[0] is not None:
            elem = it.keys[0]
        if elem is not None:
            for idx in d.extra or []:
                if isinstance(elem, (ast.Tuple, ast.List)) and idx is not None \
                        and idx < len(elem.elts):
                    elem = elem.elts[idx]
                else:
                    return None
            return infer_expr(elem, d.scope, d.pos)
        if d.extra:
            return None
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == 'range':
            return RealInstance(int, 0)
        v = infer_expr(it, d.scope, d.pos)
        if isinstance(v, RealInstance) and v.cls in (str,):
            return RealInstance(str, '')
        if isinstance(v, RealInstance) and v.cls in (bytes, bytearray):
            return RealInstance(int, 0)
        return None
    if k == 'except':
        t = d.value
        if t is None:
            return None
        if isinstance(t, ast.Tuple):
            if not t.elts:
                return None
            t = t.elts[0]
        return _as_instance(infer_expr(t, d.scope, d.pos))
    if k == 'param':
        return _infer_param(d)
    return None


def _infer_param(d):
    func, index, default, pkind = d.extra
    if pkind == 'vararg':
        return RealInstance(tuple, ())
    if pkind == 'kwarg':
        return RealInstance(dict, {})
    fscope = d.scope
    outer = fscope.parent
    if index == 0 and isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) \
            and outer is not None and outer.kind == 'class':
        decos = set()
        for dec in func.decorator_list:
            if isinstance(dec, ast.Name):
                decos.add(dec.id)
            elif isinstance(dec, ast.Attribute):
                decos.add(dec.attr)
        cls = _class_value_for_scope(outer)
        if 'classmethod' in decos:
            return cls
        if 'staticmethod' not in decos:
            return cls.call()
    ann = d.node.annotation if d.node is not None else None
    if ann is not None and outer is not None:
        try:
            v = infer_expr(ann, outer, (func.lineno, func.col_offset))
        except Exception:
            v = None
        inst = _as_instance(v)
        if inst is not None:
            return inst
    if default is not None and outer is not None:
        if isinstance(default, ast.Constant) and default.value is None:
            return None
        return infer_expr(default, outer, (func.lineno, func.col_offset))
    return None


_SEQ_TYPES = (str, bytes, list, tuple, bytearray)


def infer_expr(node, scope, pos):
    if node is None:
        return None
    if isinstance(node, ast.Constant):
        return RealInstance(type(node.value), node.value)
    if isinstance(node, ast.JoinedStr):
        return RealInstance(str, '')
    if isinstance(node, (ast.List, ast.ListComp)):
        return RealInstance(list, [])
    if isinstance(node, ast.Tuple):
        return RealInstance(tuple, ())
    if isinstance(node, (ast.Dict, ast.DictComp)):
        return RealInstance(dict, {})
    if isinstance(node, (ast.Set, ast.SetComp)):
        return RealInstance(set, set())
    if isinstance(node, ast.Name):
        e = lookup(node.id, scope, pos)
        return e.infer() if e is not None else None
    if isinstance(node, ast.Attribute):
        v = infer_expr(node.value, scope, pos)
        return v.get_attr(node.attr) if v is not None else None
    if isinstance(node, ast.Call):
        v = infer_expr(node.func, scope, pos)
        return v.call() if v is not None else None
    if isinstance(node, ast.BinOp):
        left = infer_expr(node.left, scope, pos)
        if isinstance(left, RealInstance) and left.cls in (str, bytes, list, tuple, int,
                                                             float, complex, set, dict):
            right = infer_expr(node.right, scope, pos)
            if isinstance(node.op, ast.Mod) and left.cls in (str, bytes):
                return RealInstance(left.cls, left.cls())
            if isinstance(right, RealInstance):
                try:
                    a = left.obj if left.obj is not _UNSET else left.cls()
                    b = right.obj if right.obj is not _UNSET else right.cls()
                    if isinstance(a, (str, bytes)) and isinstance(b, int):
                        b = 1
                    r = _apply_binop(node.op, a, b)
                    return RealInstance(type(r), r)
                except Exception:
                    pass
            return None
        return None
    if isinstance(node, ast.Subscript):
        v = infer_expr(node.value, scope, pos)
        if isinstance(v, RealInstance) and v.cls in _SEQ_TYPES:
            sl = node.slice
            if isinstance(sl, ast.Slice) or v.cls is str:
                return RealInstance(v.cls, v.cls())
        return None
    if isinstance(node, ast.BoolOp):
        return infer_expr(node.values[0], scope, pos)
    if isinstance(node, ast.IfExp):
        return infer_expr(node.body, scope, pos) or infer_expr(node.orelse, scope, pos)
    if isinstance(node, ast.Compare):
        return RealInstance(bool, False)
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.Not):
            return RealInstance(bool, False)
        return infer_expr(node.operand, scope, pos)
    if isinstance(node, ast.NamedExpr):
        return infer_expr(node.value, scope, pos)
    return None


def _apply_binop(op, a, b):
    import operator
    table = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
             ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
             ast.Mod: operator.mod, ast.Pow: operator.pow,
             ast.BitOr: operator.or_, ast.BitAnd: operator.and_,
             ast.BitXor: operator.xor}
    f = table.get(type(op))
    if f is None:
        raise ValueError
    if isinstance(op, (ast.Div, ast.FloorDiv, ast.Mod)) and not b:
        b = 1
    if isinstance(op, ast.Pow):
        b = 1
    return f(a, b)


# ---------------------------------------------------------------------------
# Cursor scope
# ---------------------------------------------------------------------------

def _block_contains(node, L, C, lines):
    if not node.body:
        return False
    body0 = node.body[0]
    if L < node.lineno:
        return False
    if L == node.lineno or L < body0.lineno:
        return L == body0.lineno and C >= body0.col_offset
    end = getattr(node, 'end_lineno', None) or node.lineno
    if L <= end:
        return True
    indent = node.col_offset
    for ln in range(end + 1, L):
        s = lines[ln - 1] if ln - 1 < len(lines) else ''
        st = s.strip()
        if not st or st.startswith('#'):
            continue
        if leading_ws(s) <= indent:
            return False
    line = lines[L - 1] if L - 1 < len(lines) else ''
    cur = line[:C]
    eff = len(cur) if cur.strip() == '' else leading_ws(line)
    return eff > indent


def _range_contains(node, L, C, inclusive_end):
    start = (node.lineno, node.col_offset)
    end = (getattr(node, 'end_lineno', None) or node.lineno,
           getattr(node, 'end_col_offset', None) or node.col_offset)
    cur = (L, C)
    if not start < cur:
        return False
    return cur <= end if inclusive_end else cur < end


def _scope_contains(scope, L, C, lines):
    node = scope.node
    if scope.kind in ('function', 'class'):
        return _block_contains(node, L, C, lines)
    if scope.kind == 'lambda':
        return _range_contains(node, L, C, True)
    if scope.kind == 'comp':
        return _range_contains(node, L, C, False)
    return False


def find_scope(scope, L, C, lines):
    for ch in scope.children:
        try:
            if _scope_contains(ch, L, C, lines):
                return find_scope(ch, L, C, lines)
        except Exception:
            continue
    return scope


# ---------------------------------------------------------------------------
# Receiver extraction
# ---------------------------------------------------------------------------

def _match_open(text, idx, mask):
    stack = [text[idx]]
    k = idx - 1
    while k >= 0:
        if mask[k] == CODE:
            c = text[k]
            if c in _CLOSE:
                stack.append(c)
            elif c in _OPEN:
                if not stack or _CLOSE[stack[-1]] != c:
                    return None
                stack.pop()
                if not stack:
                    return k
        k -= 1
    return None


def _skip_ws_back(text, k):
    while k > 0 and text[k - 1] in ' \t':
        k -= 1
    return k


def extract_receiver(text, dot, sc):
    mask = sc.mask
    k = _skip_ws_back(text, dot)
    end = k
    start = None
    while k > 0:
        c = text[k - 1]
        if mask[k - 1] == STR:
            s = sc.span_start(k - 1)
            if s is None:
                return None
            start = s
            break
        if mask[k - 1] != CODE:
            break
        if is_ident_char(c):
            m = k
            while m > 0 and mask[m - 1] == CODE and is_ident_char(text[m - 1]):
                m -= 1
            word = text[m:k]
            if word in _KEYWORD_SET and word not in ('None', 'True', 'False'):
                break
            k = m
            start = k
            p = _skip_ws_back(text, k)
            if p > 0 and text[p - 1] == '.' and mask[p - 1] == CODE:
                k = _skip_ws_back(text, p - 1)
                continue
            break
        elif c in _CLOSE:
            o = _match_open(text, k - 1, mask)
            if o is None:
                return None
            k = o
            start = k
            p = _skip_ws_back(text, k)
            if text[o] in '([' and p > 0 and mask[p - 1] in (CODE, STR):
                pc = text[p - 1]
                if mask[p - 1] == STR or pc in ')]':
                    k = p
                    continue
                if is_ident_char(pc):
                    m = p
                    while m > 0 and is_ident_char(text[m - 1]):
                        m -= 1
                    if text[m:p] in _KEYWORD_SET and text[m:p] not in ('None', 'True', 'False'):
                        break
                    k = p
                    continue
            break
        else:
            break
    if start is None:
        return None
    expr = text[start:end]
    if not expr.strip():
        return None
    node = None
    for src in (expr.strip(), '(' + expr + ')'):
        try:
            node = ast.parse(src, mode='eval').body
            break
        except (SyntaxError, ValueError):
            continue
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, complex)) \
            and not isinstance(node.value, bool) and text[end - 1].isdigit() and end == dot:
        # e.g. "1." is a float literal being typed, not attribute access
        if '.' not in expr and 'e' not in expr.lower():
            return None
    return node


# ---------------------------------------------------------------------------
# Completion
# ---------------------------------------------------------------------------

def describe_value(name, v):
    if v is None:
        return 'statement', 'statement'
    k = v.kind
    if k == 'module':
        return 'module', 'module ' + name
    if k == 'class':
        return 'class', 'class ' + name
    if k == 'function':
        return 'function', 'def ' + name + '(...)'
    if k == 'instance':
        return 'instance', 'instance of ' + (v.type_name or 'object')
    return 'statement', 'statement'


def describe(name, entry):
    k = getattr(entry, 'kind', None)
    if k == 'param':
        return 'param', 'param ' + name
    if k == 'import':
        return 'module', 'module ' + name
    try:
        v = entry.infer()
    except Exception:
        v = None
    return describe_value(name, v)


def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    n = name.lower()
    p = prefix.lower()
    if fuzzy:
        i = 0
        for ch in n:
            if i < len(p) and ch == p[i]:
                i += 1
        return i == len(p)
    return n.startswith(p)


def _group(name, is_kw):
    if is_kw:
        return 3
    if name.startswith('__') and name.endswith('__') and len(name) > 4:
        return 2
    if name.startswith('_'):
        return 1
    return 0


def compute_completions(path, text, line, col, fuzzy):
    lines = split_lines(text)
    if line < 1 or line > len(lines):
        raise SithError('line %d out of range (1-%d)' % (line, len(lines)))
    if col < 0 or col > len(lines[line - 1]):
        raise SithError('column %d out of range (0-%d)' % (col, len(lines[line - 1])))
    norm = '\n'.join(lines)
    offset = sum(len(x) + 1 for x in lines[:line - 1]) + col
    before = norm[:offset]
    sc = scan_code(before)
    if sc.in_string or sc.in_comment:
        return []
    i = offset
    while i > 0 and is_ident_char(norm[i - 1]):
        i -= 1
    prefix = norm[i:offset]
    if prefix and prefix[0].isdigit():
        return []
    j = _skip_ws_back(norm, i)
    attribute = j > 0 and norm[j - 1] == '.' and sc.mask[j - 1] == CODE

    global PROJECT_DIR
    PROJECT_DIR = os.path.dirname(os.path.abspath(path))
    ctx = ModuleContext(path, text, cursor_line=line)
    scope = find_scope(ctx.module_scope, line, col, lines)
    pos = (line, col)

    if attribute:
        recv = extract_receiver(norm, j - 1, sc)
        if recv is None:
            return []
        try:
            v = infer_expr(recv, scope, pos)
        except Exception:
            v = None
        if v is None:
            return []
        entries = v.names()
        kws = []
    else:
        entries = visible_names(scope, pos)
        kws = KEYWORDS

    results = []
    plen = len(prefix)
    for name, entry in entries.items():
        if not matches(name, prefix, fuzzy):
            continue
        typ, desc = describe(name, entry)
        results.append((_group(name, False), name.lower(), name,
                        {'name': name, 'complete': name[plen:], 'type': typ,
                         'description': desc}))
    for kw in kws:
        if not matches(kw, prefix, fuzzy):
            continue
        results.append((3, kw.lower(), kw,
                        {'name': kw, 'complete': kw[plen:], 'type': 'keyword',
                         'description': kw}))
    results.sort(key=lambda r: (r[0], r[1], r[2]))
    return [r[3] for r in results]


def _fail(msg):
    sys.stderr.write('error: %s\n' % msg)
    sys.exit(1)


def main(argv):
    args = list(argv)
    fuzzy = False
    if '--fuzzy' in args:
        fuzzy = True
        args = [a for a in args if a != '--fuzzy']
    if not args or args[0] != 'complete' or len(args) != 4:
        _fail('usage: python sith.py complete <file> <line> <col> [--fuzzy]')
    _, path, line_s, col_s = args
    try:
        line = int(line_s)
        col = int(col_s)
    except ValueError:
        _fail('line and column must be integers')
    if not os.path.exists(path):
        _fail('file not found: %s' % path)
    if not os.path.isfile(path):
        _fail('not a regular file: %s' % path)
    try:
        with open(path, 'rb') as f:
            data = f.read()
    except OSError as e:
        _fail('cannot read file: %s' % e)
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        _fail('file is not valid UTF-8: %s' % path)
    if text.startswith('\ufeff'):
        text = text[1:]
    try:
        completions = compute_completions(path, text, line, col, fuzzy)
    except SithError as e:
        _fail(str(e))
    except RecursionError:
        completions = []
    out = json.dumps({'completions': completions}, separators=(',', ':'))
    sys.stdout.write(out + '\n')
    sys.stdout.flush()
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
