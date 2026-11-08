#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool.

Usage:
    python sith.py complete <file> <line> <col> [--fuzzy]
    python sith.py infer <file> <line> <col>
    python sith.py goto <file> <line> <col> [--follow-imports]
    python sith.py signatures <file> <line> <col>
    python sith.py references <file> <line> <col> [--scope file|project]
    python sith.py search <query>
    python sith.py names <file> [--all-scopes]

Type information is also read from .pyi stubs (adjacent or under <project>/stubs).

All commands accept --project <dir> (default: the directory containing <file>).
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

    def infer_all(self):
        if self._cache is not _UNSET:
            return self._cache
        if self in _INFERRING:
            return []
        _INFERRING.add(self)
        try:
            result = _dedup_values(_infer_definition(self))
        except RecursionError:
            raise
        except Exception:
            result = []
        finally:
            _INFERRING.discard(self)
        self._cache = result
        return result

    def infer(self):
        vals = self.infer_all()
        return vals[0] if vals else None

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

    def infer_all(self):
        v = self.infer()
        return [v] if v is not None else []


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

    def infer_all(self):
        v = self.infer()
        return [v] if v is not None else []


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
                m = d.star_module()
                if m is not None:
                    e = m.star_names().get(name)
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
                    for n, e in m.star_names().items():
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
        self.is_stub = self.path.endswith('.pyi')
        self.py_path = None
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
            if os.path.isfile(init):
                c = load_context(init, is_package=True)
                return StaticModule(c, '.'.join(parts)) if c else None
            f = os.path.join(path, p + '.py')
            if os.path.isfile(f):
                c = load_context(f)
                return StaticModule(c, '.'.join(parts)) if c else None
            for f in (os.path.join(pkg_dir, '__init__.pyi'), os.path.join(path, p + '.pyi')):
                if os.path.isfile(f):
                    c = load_context(f, is_package=f.endswith('__init__.pyi'))
                    return StaticModule(c, '.'.join(parts)) if c else None
            if os.path.isdir(pkg_dir) and p.isidentifier():
                return StaticModule(None, '.'.join(parts), pkg_dir=pkg_dir)
            return None
        if not os.path.isdir(pkg_dir):
            return None
        path = pkg_dir
    return None


def list_submodules(d):
    """Names of modules / packages directly inside directory d."""
    out = {}
    try:
        items = os.listdir(d)
    except OSError:
        return out
    for it in items:
        full = os.path.join(d, it)
        if it.endswith('.py') and os.path.isfile(full):
            n = it[:-3]
            if n.isidentifier() and n != '__init__':
                out.setdefault(n, True)
        elif os.path.isdir(full) and it.isidentifier() and it != '__pycache__':
            if os.path.isfile(os.path.join(full, '__init__.py')) or _has_py(full):
                out[it] = True
    return sorted(out)


def _has_py(d, depth=0):
    if depth > 3:
        return False
    try:
        for it in os.listdir(d):
            full = os.path.join(d, it)
            if it.endswith('.py') and os.path.isfile(full):
                return True
            if os.path.isdir(full) and it.isidentifier() and _has_py(full, depth + 1):
                return True
    except OSError:
        pass
    return False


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
    if not is_stdlib(name.split('.')[0]):
        _REAL_CACHE[name] = None
        return None
    mod = None
    try:
        with _quiet():
            mod = importlib.import_module(name)
    except BaseException:
        mod = None
    v = RealModule(mod) if mod is not None else None
    _REAL_CACHE[name] = v
    return v


_STDLIB_CACHE = {}


def _stdlib_dirs():
    import sysconfig
    dirs = set()
    for key in ('stdlib', 'platstdlib'):
        try:
            d = sysconfig.get_paths().get(key)
        except Exception:
            d = None
        if d:
            dirs.add(os.path.realpath(d))
    return dirs


def is_stdlib(top):
    if not top or not top.isidentifier():
        return False
    if top in _STDLIB_CACHE:
        return _STDLIB_CACHE[top]
    names = getattr(sys, 'stdlib_module_names', None)
    if names is not None:
        r = top in names
    elif top in sys.builtin_module_names:
        r = True
    else:
        r = False
        try:
            import importlib.util
            spec = importlib.util.find_spec(top)
        except BaseException:
            spec = None
        if spec is not None:
            origin = spec.origin
            if origin in ('built-in', 'frozen'):
                r = True
            else:
                locs = []
                if origin:
                    locs.append(origin)
                locs.extend(spec.submodule_search_locations or [])
                for loc in locs:
                    rp = os.path.realpath(loc)
                    if 'site-packages' in rp or 'dist-packages' in rp:
                        continue
                    if any(rp.startswith(d + os.sep) for d in _stdlib_dirs()):
                        r = True
                        break
    _STDLIB_CACHE[top] = r
    return r


def _within_root(path):
    root = PROJECT_DIR
    if not root:
        return True
    root = os.path.abspath(root)
    path = os.path.abspath(path)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def resolve_module(dotted, ctx, level=0):
    parts = [p for p in dotted.split('.') if p] if dotted else []
    if level > 0:
        base = ctx.dir
        for _ in range(level - 1):
            base = os.path.dirname(base)
        if not _within_root(base):
            return None
        if not parts:
            init = os.path.join(base, '__init__.py')
            if os.path.isfile(init):
                c = load_context(init, is_package=True)
                return StaticModule(c, os.path.basename(base)) if c else None
            return StaticModule(None, os.path.basename(base), pkg_dir=base)
        return find_static(base, parts)
    if not parts:
        return None
    base = PROJECT_DIR or ctx.dir
    m = find_static(base, parts)
    if m is not None:
        if m.ctx is None and len(parts) == 1:
            r = import_real(dotted)
            if r is not None:
                return r
        return m
    r = import_real(dotted)
    if r is not None:
        return r
    sroot = os.path.join(PROJECT_ROOT or PROJECT_DIR or ctx.dir, 'stubs')
    if os.path.isdir(sroot):
        m = find_static(sroot, parts)
        if m is not None and m.ctx is not None:
            return m
    return None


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

    def get_attr_all(self, name):
        v = self.get_attr(name)
        return [v] if v is not None else []

    def call_all(self):
        v = self.call()
        return [v] if v is not None else []

    def attr_entries(self, name):
        e = self.names().get(name)
        return [e] if e is not None else []

    def star_names(self):
        return {n: e for n, e in self.names().items() if not n.startswith('_')}

    def export_names(self):
        return self.star_names()


class ValueEntry:
    """An entry wrapping an already-known value (e.g. a submodule)."""
    kind = 'value'

    def __init__(self, value):
        self.value = value

    def infer(self):
        return self.value

    def infer_all(self):
        return [self.value] if self.value is not None else []


def _value_key(v):
    if isinstance(v, (UserClass, UserFunction)):
        return (type(v).__name__, id(v.node))
    if isinstance(v, UserInstance):
        return ('UI', id(v.cls.node))
    if isinstance(v, StaticModule):
        return ('SM', v.ctx.path if v.ctx else v.pkg_dir)
    if isinstance(v, RealInstance):
        return ('RI', id(v.cls))
    if isinstance(v, (RealClass, RealFunction, RealModule)):
        return (type(v).__name__, id(v.obj))
    return ('X', id(v))


def _dedup_values(vals):
    out = []
    seen = set()
    for v in vals or []:
        if v is None:
            continue
        k = _value_key(v)
        if k in seen:
            continue
        seen.add(k)
        out.append(v)
    return out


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

    def star_names(self):
        al = getattr(self.obj, '__all__', None)
        if isinstance(al, (list, tuple)):
            return {n: RealAttr(self.obj, n) for n in al if isinstance(n, str)}
        return Value.star_names(self)

    def export_names(self):
        out = self.star_names()
        if getattr(self.obj, '__all__', None) is None:
            paths = getattr(self.obj, '__path__', None)
            if paths:
                try:
                    import pkgutil
                    modname = self.obj.__name__
                    for mi in pkgutil.iter_modules(list(paths)):
                        if not mi.name.startswith('_') and mi.name not in out:
                            out[mi.name] = _LazyRealEntry(modname + '.' + mi.name)
                except Exception:
                    pass
        return out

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

    def _key(self):
        return self.ctx.path if self.ctx is not None else self.pkg_dir

    def submodules(self):
        if not self.pkg_dir:
            return {}
        out = {}
        for n in list_submodules(self.pkg_dir):
            out[n] = _SubmoduleEntry(self.pkg_dir, n)
        return out

    def names(self):
        key = ('names', self._key())
        if key in _MODULE_GUARD:
            return {}
        _MODULE_GUARD.add(key)
        try:
            out = {}
            if self.ctx is not None:
                out.update(self.ctx.module_scope.visible(None))
                st = stub_ctx_for(self.ctx)
                if st is not None:
                    for n, e in st.module_scope.visible(None).items():
                        if e.kind not in ('import', 'importfrom'):
                            out.setdefault(n, e)
            for n, e in self.submodules().items():
                out.setdefault(n, e)
            return out
        finally:
            _MODULE_GUARD.discard(key)

    def all_list(self):
        if self.ctx is None:
            return None
        return module_all(self.ctx.tree)

    def star_names(self):
        key = ('star', self._key())
        if key in _MODULE_GUARD:
            return {}
        _MODULE_GUARD.add(key)
        try:
            al = self.all_list()
            if al is None:
                out = {}
                if self.ctx is not None:
                    for n, e in self.ctx.module_scope.visible(None).items():
                        if not n.startswith('_'):
                            out[n] = e
                return out
            out = {}
            vis = self.ctx.module_scope.visible(None)
            subs = self.submodules()
            for n in al:
                e = vis.get(n) or subs.get(n)
                if e is not None:
                    out[n] = e
            return out
        finally:
            _MODULE_GUARD.discard(key)

    def export_names(self):
        al = self.all_list()
        out = self.star_names()
        if al is None:
            for n, e in self.submodules().items():
                if not n.startswith('_'):
                    out.setdefault(n, e)
        return out

    def get_attr(self, name):
        vals = self.get_attr_all(name)
        return vals[0] if vals else None

    def attr_entries(self, name):
        if self.ctx is not None:
            pairs = lookup_all(name, self.ctx.module_scope, None, local_only=True)
            if pairs:
                return [e for e, _ in pairs]
            st = stub_ctx_for(self.ctx)
            if st is not None:
                pairs = lookup_all(name, st.module_scope, None, local_only=True)
                if pairs:
                    return [e for e, _ in pairs]
        if self.pkg_dir and find_static(self.pkg_dir, [name]) is not None:
            return [_SubmoduleEntry(self.pkg_dir, name)]
        return []

    def get_attr_all(self, name):
        if self.ctx is not None:
            pairs = lookup_all(name, self.ctx.module_scope, None, local_only=True)
            vals = _pairs_values(pairs)
            if vals:
                return vals
            st = stub_ctx_for(self.ctx)
            if st is not None:
                pairs = lookup_all(name, st.module_scope, None, local_only=True)
                vals = _unstub(_pairs_values(pairs))
                if vals:
                    return vals
        if self.pkg_dir:
            m = find_static(self.pkg_dir, [name])
            return [m] if m is not None else []
        return []


_MODULE_GUARD = set()


class _SubmoduleEntry:
    kind = 'submodule'

    def __init__(self, base, name):
        self.base = base
        self.name = name

    def infer(self):
        return find_static(self.base, [self.name])

    def infer_all(self):
        v = self.infer()
        return [v] if v is not None else []


class _LazyRealEntry:
    kind = 'submodule'

    def __init__(self, name):
        self.name = name

    def infer(self):
        return import_real(self.name)

    def infer_all(self):
        v = self.infer()
        return [v] if v is not None else []


def _str_list(node):
    if isinstance(node, (ast.List, ast.Tuple)):
        out = []
        for e in node.elts:
            if isinstance(e, ast.Constant) and isinstance(e.value, str):
                out.append(e.value)
        return out
    return None


def module_all(tree):
    """Names listed in a module's __all__, or None if not defined."""
    result = None
    for st in getattr(tree, 'body', []):
        nodes = [st]
        if isinstance(st, (ast.If, ast.Try)):
            nodes = list(ast.walk(st))
        for n in nodes:
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == '__all__'
                                                 for t in n.targets):
                v = _str_list(n.value)
                result = v if v is not None else (result or [])
            elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) \
                    and n.target.id == '__all__' and n.value is not None:
                v = _str_list(n.value)
                result = v if v is not None else (result or [])
            elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name) \
                    and n.target.id == '__all__':
                v = _str_list(n.value)
                if v is not None:
                    result = (result or []) + v
            elif isinstance(n, ast.Expr) and isinstance(n.value, ast.Call) \
                    and isinstance(n.value.func, ast.Attribute) \
                    and isinstance(n.value.func.value, ast.Name) \
                    and n.value.func.value.id == '__all__' and n.value.args:
                meth = n.value.func.attr
                arg = n.value.args[0]
                if meth == 'extend':
                    v = _str_list(arg)
                    if v is not None:
                        result = (result or []) + v
                elif meth == 'append' and isinstance(arg, ast.Constant) \
                        and isinstance(arg.value, str):
                    result = (result or []) + [arg.value]
    if result is None:
        return None
    seen = []
    for n in result:
        if n not in seen:
            seen.append(n)
    return seen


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
        vals = self.call_all()
        return vals[0] if vals else None

    def call_all(self):
        if self.fscope is None:
            return []
        if self in _INFERRING_CALLS:
            return []
        _INFERRING_CALLS.add(self)
        try:
            svals = _stub_return_values(self)
            if svals is not None:
                return svals
            out = []
            has_yield = False
            bare = False
            any_return = False
            for n in _iter_nodes_no_scopes(self.node.body):
                if isinstance(n, (ast.Yield, ast.YieldFrom)):
                    has_yield = True
                if isinstance(n, ast.Return):
                    any_return = True
                    if n.value is None:
                        bare = True
                        continue
                    try:
                        out.extend(infer_multi(n.value, self.fscope, (n.lineno, n.col_offset)))
                    except RecursionError:
                        raise
                    except Exception:
                        pass
            if has_yield:
                return []
            if bare or not any_return:
                out.append(RealInstance(type(None), None))
            return _dedup_values(out)
        finally:
            _INFERRING_CALLS.discard(self)

    def __hash__(self):
        return hash(id(self.node))

    def __eq__(self, other):
        return isinstance(other, UserFunction) and other.node is self.node


_INFERRING_CALLS = set()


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
                sc = _stub_class_scope(c)
                if sc is not None:
                    for n, e in sc.visible(None).items():
                        out.setdefault(n, e)
            else:
                for n in _safe_dir(c.obj):
                    out.setdefault(n, RealAttr(c.obj, n, class_only=True))
        return out

    def get_attr_all(self, name):
        e = self.names().get(name)
        return e.infer_all() if e is not None else []

    def call(self):
        return UserInstance(self)

    def self_attrs(self):
        return {n: ds[0] for n, ds in self.self_attr_defs().items()}

    def self_attr_defs(self):
        ctx = self.cscope.ctx
        key = id(self.node)
        if key in ctx.self_attr_cache:
            return ctx.self_attr_cache[key]
        out = {}
        ctx.self_attr_cache[key] = out
        methods = []
        for d in self.cscope.defs:
            if d.kind == 'def' and isinstance(d.node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                decos = set()
                for dec in d.node.decorator_list:
                    if isinstance(dec, ast.Name):
                        decos.add(dec.id)
                    elif isinstance(dec, ast.Attribute):
                        decos.add(dec.attr)
                if decos & {'staticmethod', 'classmethod'}:
                    continue
                methods.append(d)
        # __init__ first so its assignments take precedence
        methods.sort(key=lambda d: (d.name != '__init__', d.pos))
        for m in methods:
            fnode = m.node
            fscope = ctx.scope_of.get(fnode)
            params = list(getattr(fnode.args, 'posonlyargs', [])) + list(fnode.args.args)
            if not params or fscope is None:
                continue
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
                            d = Definition(leaf.attr, kind, fscope,
                                           (leaf.lineno, leaf.col_offset),
                                           node=leaf, value=value, extra=path)
                            d.owner_scope = self.cscope
                            if isinstance(n, ast.AnnAssign):
                                d.annotation = n.annotation
                            lst = out.setdefault(leaf.attr, [])
                            if kind == 'aug' and lst:
                                continue
                            lst.append(d)
        return out

    def is_dataclass(self):
        for dec in self.node.decorator_list:
            target = dec.func if isinstance(dec, ast.Call) else dec
            try:
                v = infer_expr(target, self.cscope.parent, (self.node.lineno, self.node.col_offset))
            except Exception:
                v = None
            if isinstance(v, RealFunction) and getattr(v.obj, '__name__', '') == 'dataclass':
                return True
            name = target.attr if isinstance(target, ast.Attribute) else \
                getattr(target, 'id', None)
            if name == 'dataclass':
                return True
        return False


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

    def attr_entries(self, name):
        for c in self.cls.mro():
            if isinstance(c, UserClass):
                ds = c.self_attr_defs().get(name)
                if ds:
                    return list(ds)
        e = self.cls.names().get(name)
        return [e] if e is not None else []

    def get_attr(self, name):
        vals = self.get_attr_all(name)
        return vals[0] if vals else None

    def get_attr_all(self, name):
        for c in self.cls.mro():
            if isinstance(c, UserClass):
                vals = _stub_attr_values(c, name)
                if vals:
                    return vals
        for c in self.cls.mro():
            if isinstance(c, UserClass):
                ds = c.self_attr_defs().get(name)
                if ds:
                    vals = []
                    for d in ds:
                        vals.extend(d.infer_all())
                    vals = _dedup_values(vals)
                    if vals:
                        return vals
                    break
        e = self.cls.names().get(name)
        return e.infer_all() if e is not None else []


# ---------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------

def builtin_names():
    return [n for n in dir(builtins) if n not in _BUILTIN_SKIP]


def _stmt_start(st):
    return (st.lineno, st.col_offset)


def _stmt_end_line(st):
    return getattr(st, 'end_lineno', None) or st.lineno


def _union(a, b):
    if a is None:
        return None if b is None else list(b)
    if b is None:
        return list(a)
    out = list(a)
    keys = {(id(e), ops) for e, ops in out}
    for e, ops in b:
        if (id(e), ops) not in keys:
            keys.add((id(e), ops))
            out.append((e, ops))
    return out


def _narrow_ops(test, name, scope, positive):
    """Narrowing operations implied by `test` being truthy (or falsy)."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return _narrow_ops(test.operand, name, scope, not positive)
    if isinstance(test, ast.BoolOp):
        if isinstance(test.op, ast.And) and positive:
            ops = ()
            for v in test.values:
                ops += _narrow_ops(v, name, scope, True)
            return ops
        if isinstance(test.op, ast.Or) and not positive:
            ops = ()
            for v in test.values:
                ops += _narrow_ops(v, name, scope, False)
            return ops
        return ()
    if isinstance(test, ast.Call) and isinstance(test.func, ast.Name) \
            and test.func.id == 'isinstance' and len(test.args) == 2 \
            and isinstance(test.args[0], ast.Name) and test.args[0].id == name:
        p = (test.lineno, test.col_offset)
        return (('isinstance' if positive else 'not_isinstance', test.args[1], scope, p),)
    if isinstance(test, ast.Compare) and len(test.ops) == 1 \
            and isinstance(test.left, ast.Name) and test.left.id == name \
            and isinstance(test.comparators[0], ast.Constant) \
            and test.comparators[0].value is None:
        op = test.ops[0]
        if isinstance(op, (ast.Is, ast.Eq)):
            return (('none',),) if positive else (('not_none',),)
        if isinstance(op, (ast.IsNot, ast.NotEq)):
            return (('not_none',),) if positive else (('none',),)
        return ()
    if isinstance(test, ast.Name) and test.id == name and positive:
        return (('not_none',),)
    return ()


def _narrow_state(state, ops):
    if state is None or not ops:
        return state
    return [(e, tuple(o) + tuple(ops)) for e, o in state]


class _Flow:
    def __init__(self, scope, name, pos):
        self.scope = scope
        self.name = name
        self.pos = pos
        self.defs = [d for d in scope.defs
                     if d.name == name and d.kind not in ('param', 'star')]
        self.stars = [d for d in scope.defs if d.kind == 'star']

    def _rel(self, st):
        if self.pos is None:
            return 'before'
        if self.pos < _stmt_start(st):
            return 'after'
        if self.pos[0] <= _stmt_end_line(st):
            return 'contains'
        return 'before'

    def _defs_between(self, start, end):
        best = None
        for d in self.defs:
            if start <= d.pos and (end is None or d.pos < end):
                if d.kind == 'aug':
                    continue
                if best is None or d.pos >= best.pos:
                    best = d
        return best

    def _apply_defs(self, state, start, end):
        d = self._defs_between(start, end)
        if d is not None:
            return [(d, ())]
        if self.stars:
            for s in self.stars:
                if start <= s.pos and (end is None or s.pos < end):
                    m = s.star_module()
                    if m is not None:
                        e = m.star_names().get(self.name)
                        if e is not None:
                            return [(e, ())]
        return state

    def block(self, stmts, state):
        """Returns (out_state, found). found is not None once pos is reached."""
        for st in stmts:
            rel = self._rel(st)
            if rel == 'after':
                return state, (state or [])
            if rel == 'contains':
                return None, self.inside(st, state)
            state = self.apply(st, state)
        return state, None

    def _sub(self, stmts, state):
        out, found = self.block(stmts, state)
        return found if found is not None else (out or [])

    @staticmethod
    def _body_start(st, body):
        return _stmt_start(body[0]) if body else (float('inf'), 0)

    def _in_block(self, stmts):
        if not stmts or self.pos is None:
            return False
        return _stmt_start(stmts[0]) <= self.pos and \
            self.pos[0] <= _stmt_end_line(stmts[-1])

    def _header(self, st, state, body):
        return self._apply_defs(state, _stmt_start(st), self._body_start(st, body))

    def inside(self, st, state):
        pos = self.pos
        if isinstance(st, ast.If):
            if pos < self._body_start(st, st.body):
                return state or []
            state = self._header(st, state, st.body)
            if self._in_block(st.body) or not st.orelse:
                return self._sub(st.body, _narrow_state(
                    state, _narrow_ops(st.test, self.name, self.scope, True)))
            return self._sub(st.orelse, _narrow_state(
                state, _narrow_ops(st.test, self.name, self.scope, False)))
        if isinstance(st, (ast.For, ast.AsyncFor, ast.While)):
            if pos < self._body_start(st, st.body):
                return state or []
            hdr = self._header(st, state, st.body)
            ops_t = ops_f = ()
            if isinstance(st, ast.While):
                ops_t = _narrow_ops(st.test, self.name, self.scope, True)
                ops_f = _narrow_ops(st.test, self.name, self.scope, False)
            if self._in_block(st.body) or not st.orelse:
                return self._sub(st.body, _narrow_state(hdr, ops_t))
            body_out, _ = self.block(st.body, _narrow_state(hdr, ops_t))
            return self._sub(st.orelse, _narrow_state(_union(hdr, body_out), ops_f))
        if isinstance(st, (ast.With, ast.AsyncWith)):
            if pos < self._body_start(st, st.body):
                return state or []
            return self._sub(st.body, self._header(st, state, st.body))
        if isinstance(st, ast.Try):
            if self._in_block(st.body):
                return self._sub(st.body, state)
            body_out, _ = self.block(st.body, state)
            exc_in = _union(state, body_out)
            for h in st.handlers:
                if self._in_block(h.body) or (pos < self._body_start(h, h.body)
                                             and pos >= _stmt_start(h)):
                    if pos < self._body_start(h, h.body):
                        return exc_in or []
                    return self._sub(h.body, self._header(h, exc_in, h.body))
            if self._in_block(st.orelse):
                return self._sub(st.orelse, body_out)
            all_out = self._try_out(st, state, body_out, exc_in, include_final=False)
            if self._in_block(st.finalbody):
                return self._sub(st.finalbody, _union(all_out, state))
            return all_out or []
        return state or []

    def _try_out(self, st, state, body_out, exc_in, include_final=True):
        out = body_out
        if st.orelse:
            out, _ = self.block(st.orelse, body_out)
        for h in st.handlers:
            hs = self._header(h, exc_in, h.body)
            ho, _ = self.block(h.body, hs)
            out = _union(out, ho)
        if include_final and st.finalbody:
            out2, _ = self.block(st.finalbody, out if out is not None else state)
            if out is None:
                return None
            out = out2
        return out

    def apply(self, st, state):
        if isinstance(st, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
            return None
        if isinstance(st, ast.If):
            state = self._header(st, state, st.body)
            ops_t = _narrow_ops(st.test, self.name, self.scope, True)
            ops_f = _narrow_ops(st.test, self.name, self.scope, False)
            t, _ = self.block(st.body, _narrow_state(state, ops_t))
            fs = _narrow_state(state, ops_f)
            f, _ = self.block(st.orelse, fs) if st.orelse else (fs, None)
            if t is not None and f is not None and (ops_t or ops_f):
                added = set(ops_t) | set(ops_f)
                t = [(e, tuple(o for o in ops if o not in added)) for e, ops in t]
                f = [(e, tuple(o for o in ops if o not in added)) for e, ops in f]
            return _union(t, f)
        if isinstance(st, (ast.For, ast.AsyncFor, ast.While)):
            hdr = self._header(st, state, st.body)
            ops_t = ops_f = ()
            if isinstance(st, ast.While):
                ops_t = _narrow_ops(st.test, self.name, self.scope, True)
                ops_f = _narrow_ops(st.test, self.name, self.scope, False)
                if isinstance(st.test, ast.Constant) and st.test.value:
                    body_out, _ = self.block(st.body, hdr)
                    # infinite loop: only exits via break
                    return _union(hdr, body_out)
            body_out, _ = self.block(st.body, _narrow_state(hdr, ops_t))
            out = _narrow_state(_union(hdr, body_out), ops_f)
            if st.orelse:
                out, _ = self.block(st.orelse, out)
            return out
        if isinstance(st, (ast.With, ast.AsyncWith)):
            out, _ = self.block(st.body, self._header(st, state, st.body))
            return out
        if isinstance(st, ast.Try):
            body_out, _ = self.block(st.body, state)
            exc_in = _union(state, body_out)
            return self._try_out(st, state, body_out, exc_in)
        end = (getattr(st, 'end_lineno', None) or st.lineno,
               getattr(st, 'end_col_offset', None) or st.col_offset)
        return self._apply_defs(state, _stmt_start(st), (end[0], end[1] + 1))


_FLOW_CACHE = {}


def _flow_lookup(scope, name, pos):
    if scope.kind not in ('module', 'function', 'class'):
        return None
    if not any(d.name == name or d.kind == 'star' for d in scope.defs):
        return None
    key = (id(scope), name, pos)
    hit = _FLOW_CACHE.get(key)
    if hit is not None and hit[0] is scope:
        return hit[1]
    res = _flow_lookup_uncached(scope, name, pos)
    _FLOW_CACHE[key] = (scope, res)
    return res


def _flow_lookup_uncached(scope, name, pos):
    init = []
    if scope.kind == 'function':
        init = [(d, ()) for d in scope.defs if d.kind == 'param' and d.name == name][-1:]
    fl = _Flow(scope, name, pos)
    body = getattr(scope.node, 'body', [])
    try:
        out, found = fl.block(body, init)
    except RecursionError:
        raise
    except Exception:
        return None
    res = found if found is not None else out
    return res or None


def lookup_all(name, scope, pos, local_only=False):
    """Returns a list of (entry, narrowing_ops) pairs."""
    s = scope
    first = True
    p = pos
    while s is not None:
        if s.kind == 'class' and not first:
            s = s.parent
            continue
        res = _flow_lookup(s, name, p)
        if res:
            return res
        e = s.find(name, p)
        if e is not None:
            return [(e, ())]
        if local_only:
            return []
        if s.kind in ('function', 'lambda'):
            p = None
        first = False
        s = s.parent
    if name not in _BUILTIN_SKIP and hasattr(builtins, name):
        return [(BuiltinEntry(name), ())]
    return []


def lookup(name, scope, pos):
    pairs = lookup_all(name, scope, pos)
    return pairs[0][0] if pairs else None


def _value_matches_class(v, cls):
    if isinstance(v, UserInstance) and isinstance(cls, UserClass):
        return any(isinstance(c, UserClass) and c.node is cls.node for c in v.cls.mro())
    if isinstance(v, RealInstance) and isinstance(cls, RealClass):
        try:
            return issubclass(v.cls, cls.obj)
        except Exception:
            return False
    return False


def _apply_ops(vals, ops):
    for op in ops:
        kind = op[0]
        if kind == 'none':
            vals = [RealInstance(type(None), None)]
        elif kind == 'not_none':
            vals = [v for v in vals if not (isinstance(v, RealInstance) and v.cls is type(None))]
        elif kind in ('isinstance', 'not_isinstance'):
            _, cnode, cscope, cpos = op
            elts = cnode.elts if isinstance(cnode, ast.Tuple) else [cnode]
            classes = []
            for el in elts:
                try:
                    classes.extend(c for c in infer_multi(el, cscope, cpos) if c.kind == 'class')
                except RecursionError:
                    raise
                except Exception:
                    pass
            if kind == 'isinstance':
                if classes:
                    keep = [v for v in vals if any(_value_matches_class(v, c) for c in classes)]
                    covered = [c for c in classes
                               if not any(_value_matches_class(v, c) for v in keep)]
                    vals = keep + [c.call() for c in covered]
            else:
                vals = [v for v in vals if not any(_value_matches_class(v, c) for c in classes)]
    return _dedup_values(vals)


def _pairs_values(pairs):
    out = []
    for e, ops in pairs or []:
        try:
            vals = e.infer_all()
        except RecursionError:
            raise
        except Exception:
            vals = []
        out.extend(_apply_ops(list(vals), ops) if ops else vals)
    return _dedup_values(out)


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


_NONE_NAMES = {'None', 'NoneType'}


def annotation_values(ann, scope, pos):
    """Instances described by a type annotation."""
    if ann is None:
        return []
    if isinstance(ann, ast.Constant):
        if ann.value is None:
            return [RealInstance(type(None), None)]
        if isinstance(ann.value, str):
            try:
                node = ast.parse(ann.value.strip(), mode='eval').body
            except SyntaxError:
                return []
            return annotation_values(node, scope, pos)
        return []
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        return _dedup_values(annotation_values(ann.left, scope, pos) +
                             annotation_values(ann.right, scope, pos))
    if isinstance(ann, ast.Subscript):
        base = ann.value
        bname = base.attr if isinstance(base, ast.Attribute) else getattr(base, 'id', None)
        sl = ann.slice
        if isinstance(sl, ast.Index):  # pragma: no cover (py<3.9)
            sl = sl.value
        if bname == 'Optional':
            return _dedup_values(annotation_values(sl, scope, pos) +
                                 [RealInstance(type(None), None)])
        if bname == 'Union':
            elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
            out = []
            for e in elts:
                out.extend(annotation_values(e, scope, pos))
            return _dedup_values(out)
        if bname in ('ClassVar', 'Final', 'Annotated'):
            first = sl.elts[0] if isinstance(sl, ast.Tuple) and sl.elts else sl
            return annotation_values(first, scope, pos)
        mapping = {'List': list, 'list': list, 'Dict': dict, 'dict': dict,
                   'Set': set, 'set': set, 'Tuple': tuple, 'tuple': tuple,
                   'FrozenSet': frozenset, 'frozenset': frozenset}
        if bname in mapping:
            c = mapping[bname]
            return [RealInstance(c, c())]
        return annotation_values(base, scope, pos)
    try:
        vals = infer_multi(ann, scope, pos)
    except RecursionError:
        raise
    except Exception:
        vals = []
    out = []
    for v in vals:
        if v.kind == 'class':
            r = v.call()
            if r is not None:
                out.append(r)
        elif isinstance(v, RealInstance) and v.cls is type(None):
            out.append(v)
    return _dedup_values(out)


def _index_into(node, path):
    for idx in path or []:
        if isinstance(node, (ast.Tuple, ast.List)) and idx is not None \
                and idx < len(node.elts) \
                and not any(isinstance(e, ast.Starred) for e in node.elts):
            node = node.elts[idx]
        else:
            return None
    return node


def _infer_definition(d):
    k = d.kind
    ctx = d.scope.ctx
    if k == 'def':
        return [UserFunction(d.node, ctx.scope_of.get(d.node))]
    if k == 'class':
        cs = ctx.scope_of.get(d.node)
        return [UserClass(d.node, cs)] if cs is not None else []
    if k == 'import':
        m = resolve_module(d.extra, ctx)
        return [m] if m is not None else []
    if k == 'importfrom':
        mod, level, attr = d.extra
        m = resolve_module(mod or '', ctx, level)
        if m is not None:
            vals = m.get_attr_all(attr)
            if vals:
                return vals
        full = ((mod + '.') if mod else '') + attr
        m = resolve_module(full, ctx, level)
        return [m] if m is not None else []
    if k == 'assign':
        owner = getattr(d, 'owner_scope', None) or d.scope
        if not ctx.is_stub and owner.kind in ('module', 'class'):
            for sd in _stub_lookup(owner.ctx, _scope_chain(owner) + [d.name]):
                sann = getattr(sd, 'annotation', None)
                if sd.kind == 'assign' and sann is not None:
                    vals = _unstub(annotation_values(sann, sd.scope, None))
                    if vals:
                        return vals
        ann = getattr(d, 'annotation', None)
        if ann is not None:
            vals = annotation_values(ann, d.scope, d.pos)
            if vals:
                return vals
        node = d.value
        if node is None:
            return []
        node = _index_into(node, d.extra)
        if node is None:
            return []
        return infer_multi(node, d.scope, d.pos)
    if k == 'with':
        node = d.value
        if d.extra:
            return []
        vals = infer_multi(node, d.scope, d.pos)
        out = []
        for v in vals:
            enter = v.get_attr('__enter__') if isinstance(v, UserInstance) else None
            if isinstance(enter, UserFunction):
                r = enter.call_all()
                out.extend(r if r else [v])
            else:
                out.append(v)
        return out
    if k == 'for':
        it = d.value
        elem = None
        if isinstance(it, (ast.List, ast.Tuple, ast.Set)) and it.elts \
                and not isinstance(it.elts[0], ast.Starred):
            out = []
            for el in it.elts:
                if isinstance(el, ast.Starred):
                    continue
                el = _index_into(el, d.extra)
                if el is not None:
                    out.extend(infer_multi(el, d.scope, d.pos))
            return out
        elif isinstance(it, ast.Dict) and it.keys and it.keys[0] is not None:
            elem = it.keys[0]
        if elem is not None:
            elem = _index_into(elem, d.extra)
            return infer_multi(elem, d.scope, d.pos) if elem is not None else []
        if d.extra:
            return []
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == 'range':
            return [RealInstance(int, 0)]
        out = []
        for v in infer_multi(it, d.scope, d.pos):
            if isinstance(v, RealInstance) and v.cls in (str,):
                out.append(RealInstance(str, ''))
            elif isinstance(v, RealInstance) and v.cls in (bytes, bytearray):
                out.append(RealInstance(int, 0))
        return out
    if k == 'except':
        t = d.value
        if t is None:
            return []
        elts = t.elts if isinstance(t, ast.Tuple) else [t]
        out = []
        for el in elts:
            for v in infer_multi(el, d.scope, d.pos):
                inst = _as_instance(v)
                if inst is not None:
                    out.append(inst)
        return out
    if k == 'param':
        return _infer_param(d)
    return []


def _infer_param(d):
    func, index, default, pkind = d.extra
    if pkind == 'vararg':
        return [RealInstance(tuple, ())]
    if pkind == 'kwarg':
        return [RealInstance(dict, {})]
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
            return [cls]
        if 'staticmethod' not in decos:
            return [cls.call()]
    ann = d.node.annotation if d.node is not None else None
    fpos = (func.lineno, func.col_offset)
    has_stub = False
    if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) and not fscope.ctx.is_stub:
        for sd in _stub_func_defs(fscope):
            has_stub = True
            sa = _ast_param_annotation(sd.node, d.name)
            if sa is not None:
                vals = _unstub(annotation_values(sa, sd.scope, None))
                if vals:
                    return vals
    if ann is not None and outer is not None:
        vals = annotation_values(ann, outer, fpos)
        if vals:
            return vals
    if default is not None and outer is not None:
        if isinstance(default, ast.Constant) and default.value is None:
            return []
        return infer_multi(default, outer, fpos)
    if ann is None and not has_stub and pkind in ('normal', 'kwonly') \
            and isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
        try:
            return _callsite_param_values(d)
        except RecursionError:
            raise
        except Exception:
            return []
    return []


_SEQ_TYPES = (str, bytes, list, tuple, bytearray)


def infer_expr(node, scope, pos):
    vals = infer_multi(node, scope, pos)
    return vals[0] if vals else None


def infer_multi(node, scope, pos):
    return _dedup_values(_infer_multi(node, scope, pos))


def _infer_multi(node, scope, pos):
    if node is None:
        return []
    if isinstance(node, ast.Constant):
        return [RealInstance(type(node.value), node.value)]
    if isinstance(node, ast.JoinedStr):
        return [RealInstance(str, '')]
    if isinstance(node, (ast.List, ast.ListComp)):
        return [RealInstance(list, [])]
    if isinstance(node, ast.Tuple):
        return [RealInstance(tuple, ())]
    if isinstance(node, (ast.Dict, ast.DictComp)):
        return [RealInstance(dict, {})]
    if isinstance(node, (ast.Set, ast.SetComp)):
        return [RealInstance(set, set())]
    if isinstance(node, ast.Name):
        return _pairs_values(lookup_all(node.id, scope, pos))
    if isinstance(node, ast.Attribute):
        out = []
        for v in infer_multi(node.value, scope, pos):
            try:
                out.extend(v.get_attr_all(node.attr))
            except RecursionError:
                raise
            except Exception:
                pass
        return out
    if isinstance(node, ast.Call):
        out = []
        for v in infer_multi(node.func, scope, pos):
            try:
                out.extend(v.call_all())
            except RecursionError:
                raise
            except Exception:
                pass
        return out
    if isinstance(node, ast.BinOp):
        out = []
        for left in infer_multi(node.left, scope, pos):
            if isinstance(left, RealInstance) and left.cls in (str, bytes, list, tuple, int,
                                                                 float, complex, set, dict):
                if isinstance(node.op, ast.Mod) and left.cls in (str, bytes):
                    out.append(RealInstance(left.cls, left.cls()))
                    continue
                for right in infer_multi(node.right, scope, pos):
                    if isinstance(right, RealInstance):
                        try:
                            a = left.obj if left.obj is not _UNSET else left.cls()
                            b = right.obj if right.obj is not _UNSET else right.cls()
                            if isinstance(a, (str, bytes)) and isinstance(b, int):
                                b = 1
                            r = _apply_binop(node.op, a, b)
                            out.append(RealInstance(type(r), r))
                        except Exception:
                            pass
        return out
    if isinstance(node, ast.Subscript):
        out = []
        for v in infer_multi(node.value, scope, pos):
            if isinstance(v, RealInstance) and v.cls in _SEQ_TYPES:
                sl = node.slice
                if isinstance(sl, ast.Slice) or v.cls is str:
                    out.append(RealInstance(v.cls, v.cls()))
        return out
    if isinstance(node, ast.BoolOp):
        out = []
        for v in node.values:
            out.extend(infer_multi(v, scope, pos))
        return out
    if isinstance(node, ast.IfExp):
        return infer_multi(node.body, scope, pos) + infer_multi(node.orelse, scope, pos)
    if isinstance(node, ast.Compare):
        return [RealInstance(bool, False)]
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.Not):
            return [RealInstance(bool, False)]
        return infer_multi(node.operand, scope, pos)
    if isinstance(node, ast.NamedExpr):
        return infer_multi(node.value, scope, pos)
    if isinstance(node, ast.Await):
        return infer_multi(node.value, scope, pos)
    return []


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
# Stub files (.pyi)
# ---------------------------------------------------------------------------

_STUB_CACHE = {}


def _module_parts_for(path):
    root = PROJECT_ROOT or PROJECT_DIR
    if not root:
        return [os.path.splitext(os.path.basename(path))[0]]
    try:
        rel = os.path.relpath(os.path.abspath(path), root)
    except ValueError:
        return []
    if rel.startswith('..'):
        return []
    rel = os.path.splitext(rel)[0]
    parts = [p for p in rel.replace(os.sep, '/').split('/') if p]
    if parts and parts[-1] == '__init__':
        parts = parts[:-1]
    return parts


def stub_ctx_for(ctx):
    """The stub module context providing type information for ctx, if any."""
    if ctx is None or ctx.is_stub:
        return None
    if ctx.path in _STUB_CACHE:
        return _STUB_CACHE[ctx.path]
    _STUB_CACHE[ctx.path] = None
    cands = [os.path.splitext(ctx.path)[0] + '.pyi']
    parts = _module_parts_for(ctx.path)
    root = PROJECT_ROOT or PROJECT_DIR
    if root and parts:
        sroot = os.path.join(root, 'stubs')
        cands.append(os.path.join(sroot, *parts) + '.pyi')
        cands.append(os.path.join(sroot, *(parts + ['__init__.pyi'])))
    res = None
    for c in cands:
        if os.path.isfile(c):
            try:
                res = load_context(c, is_package=c.endswith('__init__.pyi'))
            except Exception:
                res = None
            if res is not None:
                res.py_path = ctx.path
                break
    _STUB_CACHE[ctx.path] = res
    return res


def _find_chain(module_scope, chain, kinds):
    if not chain:
        return []
    ctx = module_scope.ctx
    scope = module_scope
    for n in chain[:-1]:
        nxt = None
        for d in scope.defs:
            if d.name == n and d.kind == 'class':
                nxt = ctx.scope_of.get(d.node)
        if nxt is None:
            return []
        scope = nxt
    return [d for d in scope.defs if d.name == chain[-1] and d.kind in kinds]


def _stub_lookup(ctx, chain):
    st = stub_ctx_for(ctx)
    if st is None:
        return []
    return _find_chain(st.module_scope, chain, ('def', 'class', 'assign'))


def _decorator_names(node):
    out = set()
    for dec in getattr(node, 'decorator_list', []):
        t = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(t, ast.Name):
            out.add(t.id)
        elif isinstance(t, ast.Attribute):
            out.add(t.attr)
    return out


def _is_overload(node):
    return 'overload' in _decorator_names(node)


def _pick_overloads(defs):
    defs = [d for d in defs if d.kind == 'def']
    ov = [d for d in defs if _is_overload(d.node)]
    return ov or defs[-1:]


def _stub_func_defs(fscope):
    if fscope is None or fscope.ctx.is_stub:
        return []
    return _pick_overloads(_stub_lookup(fscope.ctx, _scope_chain(fscope)))


def _stub_class_scope(cls):
    ctx = cls.cscope.ctx
    if ctx.is_stub:
        return None
    for d in _stub_lookup(ctx, _scope_chain(cls.cscope)):
        if d.kind == 'class':
            return d.scope.ctx.scope_of.get(d.node)
    return None


def _stub_attr_values(cls, name):
    sc = _stub_class_scope(cls)
    if sc is None:
        return []
    for d in reversed(sc.defs):
        if d.name == name and d.kind == 'assign' and getattr(d, 'annotation', None) is not None:
            return _unstub(annotation_values(d.annotation, sc, None))
    return []


def _stub_return_values(func):
    fs = func.fscope
    if fs is None:
        return None
    if fs.ctx.is_stub:
        if func.node.returns is None:
            return []
        return _unstub(annotation_values(func.node.returns, fs.parent, None))
    defs = _stub_func_defs(fs)
    out = []
    found = False
    for sd in defs:
        if sd.node.returns is not None:
            found = True
            out.extend(annotation_values(sd.node.returns, sd.scope, None))
    if not found:
        return None
    return _unstub(_dedup_values(out))


def _unstub(vals):
    out = []
    for v in vals or []:
        cls = v.cls if isinstance(v, UserInstance) else (v if isinstance(v, UserClass) else None)
        if cls is not None and cls.cscope.ctx.is_stub and cls.cscope.ctx.py_path:
            pyctx = load_context(cls.cscope.ctx.py_path)
            if pyctx is not None:
                ds = _find_chain(pyctx.module_scope, _scope_chain(cls.cscope), ('class',))
                if ds:
                    cs = pyctx.scope_of.get(ds[-1].node)
                    if cs is not None:
                        pc = UserClass(ds[-1].node, cs)
                        v = UserInstance(pc) if isinstance(v, UserInstance) else pc
        out.append(v)
    return _dedup_values(out)


def _ast_all_params(args):
    return (list(getattr(args, 'posonlyargs', [])) + list(args.args) + list(args.kwonlyargs)
            + [a for a in (args.vararg, args.kwarg) if a is not None])


def _ast_param_annotation(fnode, name):
    for a in _ast_all_params(fnode.args):
        if a.arg == name:
            return a.annotation
    return None


def _callsite_param_values(d):
    func, index, default, pkind = d.extra
    fscope = d.scope
    ctx = fscope.ctx
    outer = fscope.parent
    decos = _decorator_names(func)
    is_method = outer is not None and outer.kind == 'class' and 'staticmethod' not in decos
    is_init = is_method and func.name == '__init__'
    targets = {outer.node.name} if is_init else {func.name}
    out = []
    for call in ast.walk(ctx.tree):
        if not isinstance(call, ast.Call):
            continue
        f = call.func
        fname = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute)
                                                     else None)
        if fname not in targets:
            continue
        cpos = (call.lineno, call.col_offset)
        cscope = find_scope(ctx.module_scope, call.lineno, call.col_offset, ctx.lines)
        ok = False
        offset = 0
        for cv in infer_multi(f, cscope, cpos):
            if is_init and isinstance(cv, UserClass) and cv.node is outer.node:
                ok, offset = True, 1
            elif isinstance(cv, UserFunction) and cv.node is func:
                ok = True
                if is_method:
                    offset = 1
                    if 'classmethod' not in decos and isinstance(f, ast.Attribute) and any(
                            isinstance(x, UserClass) for x in infer_multi(f.value, cscope, cpos)):
                        offset = 0
        if not ok:
            continue
        expr = None
        pi = index - offset if index >= 0 else -1
        if 0 <= pi < len(call.args) and not any(isinstance(a, ast.Starred)
                                                for a in call.args[:pi + 1]):
            expr = call.args[pi]
        else:
            for kw in call.keywords:
                if kw.arg == d.name:
                    expr = kw.value
        if expr is not None:
            out.extend(infer_multi(expr, cscope, cpos))
    return _dedup_values(out)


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
    if k in ('import', 'submodule'):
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


def _statement_prefix(before, sc):
    """Text of the logical statement containing the end of `before`."""
    stack = []
    for i, c in enumerate(before):
        if sc.mask[i] != CODE:
            continue
        if c in _OPEN:
            stack.append(i)
        elif c in _CLOSE and stack:
            stack.pop()
    anchor = stack[0] if stack else len(before)
    ls = before.rfind('\n', 0, anchor) + 1
    while ls > 0:
        pls = before.rfind('\n', 0, ls - 1) + 1
        if before[pls:ls - 1].rstrip(' \t').endswith('\\'):
            ls = pls
        else:
            break
    text = before[ls:]
    # keep only code after the last semicolon
    for k in range(len(before) - 1, ls - 1, -1):
        if before[k] == ';' and sc.mask[k] == CODE:
            text = before[k + 1:]
            break
    text = re.sub(r'#[^\n]*', ' ', text)
    text = text.replace('\\\n', ' ').replace('\n', ' ')
    return text.lstrip()


_ID = r'[^\W\d]\w*'


def _import_context(before, sc):
    t = _statement_prefix(before, sc)
    if not (t.startswith('import') or t.startswith('from')):
        return None
    m = re.match(r'import\s+(.*)$', t, re.S)
    if m:
        piece = m.group(1).split(',')[-1].strip()
        piece = re.sub(r'\s*\.\s*', '.', piece)
        if not re.fullmatch(r'(%s\.)*\w*' % _ID, piece):
            return ('none',)
        if '.' in piece:
            return ('submods', piece[:piece.rfind('.')], 0)
        return ('top',)
    m = re.match(r'from\s*((?:\.\s*)*)((?:%s\s*\.\s*)*\w*)$' % _ID, t, re.S)
    if m and (m.group(1) or t[4:5].isspace()):
        level = m.group(1).count('.')
        mod = re.sub(r'\s+', '', m.group(2))
        if '.' in mod:
            return ('submods', mod[:mod.rfind('.')], level)
        if level:
            return ('submods', '', level)
        return ('top',)
    m = re.match(r'from\s*((?:\.\s*)*)((?:%s\s*\.\s*)*%s)?\s*import\b\s*\(?(.*)$' % (_ID, _ID),
                 t, re.S)
    if m and (m.group(1) or m.group(2)):
        level = m.group(1).count('.')
        mod = re.sub(r'\s+', '', m.group(2) or '')
        piece = m.group(3).split(',')[-1].strip().lstrip('(').strip()
        if not re.fullmatch(r'\w*', piece):
            return ('none',)
        return ('names', mod, level)
    m = re.match(r'from\s*((?:\.\s*)*)((?:%s\s*\.\s*)*%s)?\s+(\w*)$' % (_ID, _ID), t, re.S)
    if m and (m.group(1) or m.group(2)):
        return ('kw_import',)
    return ('none',)


def _real_submodules(m):
    out = {}
    base = getattr(m.obj, '__name__', '')
    for n in _safe_dir(m.obj):
        if n.startswith('__'):
            continue
        try:
            v = getattr(m.obj, n)
        except Exception:
            continue
        if inspect.ismodule(v) and (getattr(v, '__name__', '') == base + '.' + n
                                    or n == 'path'):
            out[n] = RealAttr(m.obj, n)
    paths = getattr(m.obj, '__path__', None)
    if not paths:
        return out
    try:
        import pkgutil
        for mi in pkgutil.iter_modules(list(paths)):
            out[mi.name] = _LazyRealEntry(m.obj.__name__ + '.' + mi.name)
    except Exception:
        pass
    return out


def _import_entries(imp, ctx):
    kind = imp[0]
    if kind == 'none':
        return {}, []
    if kind == 'kw_import':
        return {}, ['import']
    if kind == 'top':
        root = PROJECT_DIR or ctx.dir
        return {n: _SubmoduleEntry(root, n) for n in list_submodules(root)}, []
    _, mod, level = imp
    if not mod and not level:
        return {}, []
    try:
        m = resolve_module(mod, ctx, level)
    except Exception:
        m = None
    if m is None:
        return {}, []
    if kind == 'submods':
        if isinstance(m, StaticModule):
            return m.submodules(), []
        if isinstance(m, RealModule):
            return _real_submodules(m), []
        return {}, []
    try:
        return m.export_names(), []
    except Exception:
        return {}, []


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
    PROJECT_DIR = PROJECT_ROOT or os.path.dirname(os.path.abspath(path))
    ctx = ModuleContext(path, text, cursor_line=line)
    scope = find_scope(ctx.module_scope, line, col, lines)
    pos = (line, col)

    imp = _import_context(before, sc)
    if imp is not None:
        entries, kws = _import_entries(imp, ctx)
    elif attribute:
        recv = extract_receiver(norm, j - 1, sc)
        if recv is None:
            return []
        try:
            vals = infer_multi(recv, scope, pos)
        except Exception:
            vals = []
        if not vals:
            return []
        entries = {}
        for v in vals:
            try:
                for n, e in v.names().items():
                    entries.setdefault(n, e)
            except Exception:
                continue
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


# ---------------------------------------------------------------------------
# Navigation: infer / goto
# ---------------------------------------------------------------------------

PROJECT_ROOT = None


def _root_for(path):
    return PROJECT_ROOT or PROJECT_DIR or os.path.dirname(os.path.abspath(path))


def _rel_path(path):
    try:
        r = os.path.relpath(os.path.abspath(path), _root_for(path))
    except ValueError:
        return path
    return r.replace(os.sep, '/')


def _module_name_for(path):
    rel = _rel_path(path)
    if rel.startswith('..'):
        rel = os.path.basename(path)
    if rel.endswith('.py'):
        rel = rel[:-3]
    elif rel.endswith('.pyi'):
        rel = rel[:-4]
        if rel.startswith('stubs/'):
            rel = rel[6:]
    parts = [p for p in rel.split('/') if p]
    if len(parts) > 1 and parts[-1] == '__init__':
        parts = parts[:-1]
    return '.'.join(parts)


def _scope_chain(scope):
    names = []
    s = scope
    while s is not None and s.kind != 'module':
        if s.kind in ('function', 'class'):
            names.append(s.node.name)
        s = s.parent
    return list(reversed(names))


def _full_name(ctx, scope, name):
    parts = [_module_name_for(ctx.path)] + _scope_chain(scope) + [name]
    return '.'.join(p for p in parts if p)


def _collapse(s):
    s = re.sub(r'#[^\n]*', ' ', s)
    return re.sub(r'\s+', ' ', s).strip()


def _source_segment(lines, node):
    try:
        l1, l2 = node.lineno - 1, node.end_lineno - 1
        c1, c2 = node.col_offset, node.end_col_offset
    except AttributeError:
        return None
    if l1 < 0 or l2 >= len(lines) or c1 is None or c2 is None:
        return None
    if l1 == l2:
        return lines[l1].encode()[c1:c2].decode(errors='replace')
    first = lines[l1].encode()[c1:].decode(errors='replace')
    last = lines[l2].encode()[:c2].decode(errors='replace')
    return '\n'.join([first] + lines[l1 + 1:l2] + [last])


def _source(ctx, node):
    try:
        seg = _source_segment(ctx.lines, node)
    except Exception:
        seg = None
    if seg is None:
        try:
            seg = ast.unparse(node)
        except Exception:
            seg = ''
    return seg


def _defname_pos(ctx, node):
    kw = 'class' if isinstance(node, ast.ClassDef) else 'def'
    pat = re.compile(r'\b' + kw + r'\s+(' + re.escape(node.name) + r')\b')
    for ln in range(node.lineno, min(node.lineno + 3, len(ctx.lines) + 1)):
        line = ctx.lines[ln - 1]
        m = pat.search(line, node.col_offset if ln == node.lineno else 0)
        if m:
            return ln, m.start(1)
    return node.lineno, node.col_offset


def _offset_to_pos(seg, off, l0, c0):
    nl = seg.count('\n', 0, off)
    if nl == 0:
        return l0, c0 + off
    return l0 + nl, off - seg.rfind('\n', 0, off) - 1


def _import_positions(ctx, st):
    """For each alias: dict(alias, spans=[(line, start, end)], bound=(line, col))."""
    seg = _source(ctx, st)
    if not seg:
        return []
    clean = re.sub(r'#[^\n]*', lambda m: ' ' * len(m.group(0)), seg)
    l0, c0 = st.lineno, st.col_offset
    cur = 0
    if isinstance(st, ast.ImportFrom):
        m = re.compile(r'\bimport\b').search(clean, 4)
        if not m:
            return []
        cur = m.end()
    else:
        cur = 6
    out = []
    for a in st.names:
        if a.name == '*':
            continue
        parts = a.name.split('.')
        pat = re.compile(r'(?<![\w.])' + r'\s*\.\s*'.join(re.escape(p) for p in parts) + r'(?!\w)')
        m = pat.search(clean, cur)
        if not m:
            continue
        spans = []
        # each dotted part is its own span
        pos = m.start()
        for p in parts:
            k = clean.index(p, pos)
            ln, c = _offset_to_pos(seg, k, l0, c0)
            spans.append((ln, c, c + len(p)))
            pos = k + len(p)
        bound = spans[0][:2]
        cur = m.end()
        if a.asname:
            m2 = re.compile(r'\bas\s+(' + re.escape(a.asname) + r')\b').search(clean, cur)
            if m2:
                ln, c = _offset_to_pos(seg, m2.start(1), l0, c0)
                spans.append((ln, c, c + len(a.asname)))
                bound = (ln, c)
                cur = m2.end()
        out.append({'alias': a, 'spans': spans, 'bound': bound,
                    'bound_name': a.asname or (a.name if isinstance(st, ast.ImportFrom)
                                               else parts[0])})
    return out


def _frommod_spans(ctx, st):
    seg = _source(ctx, st)
    if not seg:
        return []
    m = re.match(r'from(\s+)([.\s]*)([\w.\s]*?)\s*\bimport\b', seg)
    if not m:
        return []
    out = []
    l0, c0 = st.lineno, st.col_offset
    parts = [p for p in (st.module or '').split('.') if p]
    pos = m.start(3)
    for i, p in enumerate(parts):
        k = seg.find(p, pos)
        if k < 0 or k > m.end(3):
            break
        ln, c = _offset_to_pos(seg, k, l0, c0)
        out.append((ln, c, c + len(p), 'frommod', st, ('.'.join(parts[:i + 1]), st.level or 0)))
        pos = k + len(p)
    return out


def _except_name_pos(ctx, h):
    pat = re.compile(r'\bas\s+(' + re.escape(h.name) + r')\b')
    for ln in range(h.lineno, min(h.lineno + 5, len(ctx.lines) + 1)):
        m = pat.search(ctx.lines[ln - 1], h.col_offset if ln == h.lineno else 0)
        if m:
            return ln, m.start(1)
    return h.lineno, h.col_offset


def _def_location(d):
    ctx = d.scope.ctx
    node = d.node
    k = d.kind
    if k in ('def', 'class'):
        return _defname_pos(ctx, node)
    if k in ('import', 'importfrom'):
        for info in _import_positions(ctx, node):
            if info['bound_name'] == d.name:
                return info['bound']
        return d.pos
    if k == 'param':
        return node.lineno, node.col_offset
    if k == 'except':
        return _except_name_pos(ctx, node)
    if isinstance(node, ast.Attribute):
        el = getattr(node, 'end_lineno', None) or node.lineno
        ec = getattr(node, 'end_col_offset', None)
        if ec is not None:
            return el, ec - len(node.attr)
    if isinstance(node, ast.Name):
        return node.lineno, node.col_offset
    return d.pos


def _value_type(v):
    k = getattr(v, 'kind', None)
    return k if k in ('module', 'class', 'function', 'instance') else 'statement'


def _func_desc(node):
    try:
        args = ast.unparse(node.args)
    except Exception:
        args = '...'
    return 'def %s(%s)' % (node.name, args)


def _def_description(d):
    ctx = d.scope.ctx
    k = d.kind
    node = d.node
    if k == 'def':
        return _func_desc(node)
    if k == 'class':
        return 'class ' + node.name
    if k in ('import', 'importfrom', 'star'):
        return _collapse(_source(ctx, node))
    if k == 'param':
        return 'param ' + d.name
    if k == 'assign':
        if d.value is not None:
            return _collapse(_source(ctx, d.value))
        ann = getattr(d, 'annotation', None)
        if ann is not None:
            return '%s: %s' % (_collapse(_source(ctx, node)), _collapse(_source(ctx, ann)))
        return d.name
    if k in ('for', 'with'):
        if d.value is not None:
            return _collapse(_source(ctx, d.value))
        return d.name
    if k == 'except':
        t = _collapse(_source(ctx, d.value)) if d.value is not None else ''
        return ('except %s as %s' % (t, d.name)) if t else d.name
    if k == 'aug':
        return _collapse(_source(ctx, node))
    return d.name


def _def_docstring(node):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
        try:
            return ast.get_docstring(node) or ''
        except Exception:
            return ''
    return ''


def _definition_dict(d):
    ctx = d.scope.ctx
    k = d.kind
    if k == 'def':
        typ = 'function'
    elif k == 'class':
        typ = 'class'
    elif k == 'param':
        typ = 'param'
    elif k == 'import':
        typ = 'module'
    elif k == 'importfrom':
        vals = d.infer_all()
        typ = _value_type(vals[0]) if vals else 'module'
    else:
        typ = 'statement'
    owner = getattr(d, 'owner_scope', None)
    line, col = _def_location(d)
    return {
        'name': d.name,
        'type': typ,
        'full_name': _full_name(ctx, owner if owner is not None else d.scope, d.name),
        'module_path': _rel_path(ctx.path),
        'line': line,
        'column': col,
        'description': _def_description(d),
        'docstring': _def_docstring(d.node) if k in ('def', 'class') else '',
    }


def _real_full_name(obj, fallback):
    mod = getattr(obj, '__module__', None)
    qn = getattr(obj, '__qualname__', None) or getattr(obj, '__name__', None) or fallback
    if not isinstance(mod, str):
        oc = getattr(obj, '__objclass__', None) or getattr(obj, '__self__', None)
        if oc is not None and not inspect.ismodule(oc):
            if not inspect.isclass(oc):
                oc = type(oc)
            mod = getattr(oc, '__module__', None)
        elif inspect.ismodule(oc):
            mod = oc.__name__
            qn = getattr(obj, '__name__', fallback)
    if not isinstance(mod, str):
        mod = 'builtins'
    return '%s.%s' % (mod, qn)


def _builtin_dict(name, typ, full, desc):
    return {'name': name, 'type': typ, 'full_name': full, 'module_path': '',
            'line': 0, 'column': 0, 'description': desc, 'docstring': ''}


def _class_location_dict(cls, typ):
    node = cls.node
    ctx = cls.cscope.ctx
    line, col = _defname_pos(ctx, node)
    return {
        'name': node.name,
        'type': typ,
        'full_name': _full_name(ctx, cls.cscope.parent, node.name),
        'module_path': _rel_path(ctx.path),
        'line': line,
        'column': col,
        'description': ('class ' if typ == 'class' else 'instance of ') + node.name,
        'docstring': _def_docstring(node),
    }


def _value_dict(v):
    if isinstance(v, UserClass):
        return _class_location_dict(v, 'class')
    if isinstance(v, UserInstance):
        return _class_location_dict(v.cls, 'instance')
    if isinstance(v, UserFunction):
        if v.fscope is None:
            return None
        node = v.node
        ctx = v.fscope.ctx
        line, col = _defname_pos(ctx, node)
        return {
            'name': node.name, 'type': 'function',
            'full_name': _full_name(ctx, v.fscope.parent, node.name),
            'module_path': _rel_path(ctx.path), 'line': line, 'column': col,
            'description': _func_desc(node), 'docstring': _def_docstring(node),
        }
    if isinstance(v, StaticModule):
        if v.ctx is not None:
            path = v.ctx.path
            doc = _def_docstring(v.ctx.tree)
        else:
            path = v.pkg_dir
            doc = ''
        full = _module_name_for(path) if not _rel_path(path).startswith('..') else v.name
        name = full.split('.')[-1] if full else v.name
        return {'name': name, 'type': 'module', 'full_name': full,
                'module_path': _rel_path(path), 'line': 1, 'column': 0,
                'description': 'module ' + name, 'docstring': doc}
    if isinstance(v, RealModule):
        full = getattr(v.obj, '__name__', '') or ''
        name = full.split('.')[-1]
        return _builtin_dict(name, 'module', full, 'module ' + name)
    if isinstance(v, RealInstance):
        if v.cls is type(None):
            return _builtin_dict('None', 'instance', 'builtins.None', 'instance of None')
        name = getattr(v.cls, '__name__', 'object')
        return _builtin_dict(name, 'instance', _real_full_name(v.cls, name),
                             'instance of ' + name)
    if isinstance(v, RealClass):
        name = getattr(v.obj, '__name__', 'object')
        return _builtin_dict(name, 'class', _real_full_name(v.obj, name), 'class ' + name)
    if isinstance(v, RealFunction):
        name = getattr(v.obj, '__name__', None) or 'function'
        try:
            sig = str(inspect.signature(v.obj))
        except Exception:
            sig = '(...)'
        return _builtin_dict(name, 'function', _real_full_name(v.obj, name),
                             'def %s%s' % (name, sig))
    return None


def _entry_dicts(e):
    if isinstance(e, Definition):
        if e.kind == 'star':
            return []
        return [_definition_dict(e)]
    try:
        vals = e.infer_all()
    except Exception:
        vals = []
    return [x for x in (_value_dict(v) for v in vals) if x is not None]


def _finish(dicts):
    seen = set()
    out = []
    for d in dicts:
        if d is None:
            continue
        key = tuple(sorted(d.items()))
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    out.sort(key=lambda d: (d['module_path'], d['line'], d['column']))
    return out


def _all_scopes(scope):
    yield scope
    for c in scope.children:
        yield from _all_scopes(c)


def _find_def(ctx, node, name=None, kinds=None):
    for s in _all_scopes(ctx.module_scope):
        for d in s.defs:
            if d.node is node and (name is None or d.name == name) \
                    and (kinds is None or d.kind in kinds):
                return d
    return None


def _name_occurrences(ctx):
    occ = []
    lines = ctx.lines
    for node in ast.walk(ctx.tree):
        try:
            if isinstance(node, ast.Name):
                occ.append((node.lineno, node.col_offset, node.col_offset + len(node.id),
                            'name', node, None))
            elif isinstance(node, ast.Attribute):
                el = node.end_lineno
                ec = node.end_col_offset
                if lines[el - 1][ec - len(node.attr):ec] == node.attr:
                    occ.append((el, ec - len(node.attr), ec, 'attr', node, None))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                ln, c = _defname_pos(ctx, node)
                occ.append((ln, c, c + len(node.name), 'defname', node, None))
            elif isinstance(node, ast.arg):
                occ.append((node.lineno, node.col_offset, node.col_offset + len(node.arg),
                            'arg', node, None))
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                if isinstance(node, ast.ImportFrom):
                    for sp in _frommod_spans(ctx, node):
                        occ.append(sp)
                for info in _import_positions(ctx, node):
                    for ln, s, e in info['spans']:
                        occ.append((ln, s, e, 'import', node, info))
            elif isinstance(node, ast.ExceptHandler) and node.name:
                ln, c = _except_name_pos(ctx, node)
                occ.append((ln, c, c + len(node.name), 'except', node, None))
            elif isinstance(node, ast.keyword) and node.arg and hasattr(node, 'lineno'):
                occ.append((node.lineno, node.col_offset, node.col_offset + len(node.arg),
                            'kwarg', node, None))
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                line = lines[node.lineno - 1]
                for n in node.names:
                    m = re.compile(r'\b' + re.escape(n) + r'\b').search(line, node.col_offset)
                    if m:
                        occ.append((node.lineno, m.start(), m.end(), 'global', node, n))
        except Exception:
            continue
    return occ


def _parent_map(tree):
    parents = {}
    for p in ast.walk(tree):
        for c in ast.iter_child_nodes(p):
            parents[c] = p
    return parents


def _find_occurrence(ctx, line, col):
    occ = [o for o in _name_occurrences(ctx) if o[0] == line]
    for o in occ:
        if o[1] <= col < o[2]:
            return o
    for o in occ:
        if o[1] <= col <= o[2]:
            return o
    return None


def _attr_store_defs(node, scope, pos):
    out = []
    for v in infer_multi(node.value, scope, pos):
        if isinstance(v, UserInstance):
            for c in v.cls.mro():
                if isinstance(c, UserClass):
                    for d in c.self_attr_defs().get(node.attr, []):
                        if d.node is node:
                            out.append(d)
    return out


def _follow_entry(e, depth=0):
    """Follow an import chain. Returns a list of Definitions / Values, or None
    if the chain cannot be resolved to a project source."""
    if depth > 50:
        return None
    if not isinstance(e, Definition):
        if isinstance(e, (_SubmoduleEntry, _LazyRealEntry, ValueEntry)):
            v = e.infer()
            return [v] if isinstance(v, StaticModule) else None
        return [e]
    if e.kind not in ('import', 'importfrom'):
        return [e]
    ctx = e.scope.ctx
    if e.kind == 'import':
        m = resolve_module(e.extra, ctx)
        return [m] if isinstance(m, StaticModule) else None
    mod, level, attr = e.extra
    m = resolve_module(mod or '', ctx, level)
    if isinstance(m, StaticModule):
        entries = []
        if m.ctx is not None:
            pairs = lookup_all(attr, m.ctx.module_scope, None, local_only=True)
            entries = [x for x, _ in pairs]
            if not entries:
                st = stub_ctx_for(m.ctx)
                if st is not None:
                    pairs = lookup_all(attr, st.module_scope, None, local_only=True)
                    entries = [x for x, _ in pairs]
        out = []
        for x in entries:
            if x is e:
                continue
            r = _follow_entry(x, depth + 1)
            if r:
                out.extend(r)
        if out:
            return out
        if entries:
            return None
    full = ((mod + '.') if mod else '') + attr
    sub = resolve_module(full, ctx, level)
    if isinstance(sub, StaticModule):
        return [sub]
    return None


def navigate(path, text, line, col, mode, follow=False):
    lines = split_lines(text)
    if line < 1 or line > len(lines):
        raise SithError('line %d out of range (1-%d)' % (line, len(lines)))
    if col < 0 or col > len(lines[line - 1]):
        raise SithError('column %d out of range (0-%d)' % (col, len(lines[line - 1])))
    global PROJECT_DIR
    PROJECT_DIR = PROJECT_ROOT or os.path.dirname(os.path.abspath(path))
    ctx = ModuleContext(path, text, cursor_line=line)
    o = _find_occurrence(ctx, line, col)
    if o is None:
        return None
    results = []
    for tag, x in _navigate_raw(ctx, o, line, col, mode == 'goto', follow):
        if tag == 'value':
            results.append(_value_dict(x))
        else:
            results.extend(_entry_dicts(x))
    return _finish(results)


def _navigate_raw(ctx, o, line, col, goto, follow):
    oline, ocol, _, kind, node, extra = o
    scope = find_scope(ctx.module_scope, oline, ocol, ctx.lines)
    pos = (oline, ocol)
    results = []

    def from_entries(entries):
        for e in entries:
            if follow and goto:
                r = _follow_entry(e)
                if r:
                    for x in r:
                        results.append(('value' if isinstance(x, Value) else 'entry', x))
                    continue
            results.append(('entry', e))

    def from_values(vals):
        for v in vals:
            results.append(('value', v))

    if kind in ('name', 'global'):
        name = node.id if kind == 'name' else extra
        d = None
        if kind == 'name' and isinstance(node.ctx, ast.Store):
            d = _find_def(ctx, node, name)
        if kind == 'global':
            scope = ctx.module_scope
            pos = None
        if d is not None:
            if goto:
                from_entries([d])
            elif d.kind == 'aug':
                from_values(infer_multi(ast.Name(id=name, ctx=ast.Load()), scope, pos))
            else:
                from_values(d.infer_all())
        else:
            pairs = lookup_all(name, scope, pos)
            if goto:
                from_entries(_unique_entries(pairs))
            else:
                from_values(_pairs_values(pairs))
    elif kind == 'attr':
        if goto:
            entries = []
            if isinstance(node.ctx, ast.Store):
                entries = _attr_store_defs(node, scope, pos)
            if not entries:
                for v in infer_multi(node.value, scope, pos):
                    try:
                        entries.extend(v.attr_entries(node.attr))
                    except Exception:
                        pass
            from_entries(_unique_entries([(e, ()) for e in entries]))
        else:
            vals = []
            if isinstance(node.ctx, ast.Store):
                for d in _attr_store_defs(node, scope, pos):
                    vals.extend(d.infer_all())
            if not vals:
                vals = infer_multi(node, scope, pos)
            from_values(_dedup_values(vals))
    elif kind == 'defname':
        d = _find_def(ctx, node, node.name, ('def', 'class'))
        if d is not None:
            from_entries([d]) if goto else from_values(d.infer_all())
    elif kind == 'arg':
        d = _find_def(ctx, node, node.arg, ('param',))
        if d is not None:
            from_entries([d]) if goto else from_values(d.infer_all())
    elif kind == 'import':
        d = _find_def(ctx, node, extra['bound_name'], ('import', 'importfrom'))
        if d is not None:
            if goto:
                from_entries([d])
            else:
                vals = d.infer_all()
                if d.kind == 'import' and not extra['alias'].asname:
                    # cursor on a dotted part: resolve that prefix
                    parts = extra['alias'].name.split('.')
                    for i, (ln, s, e) in enumerate(extra['spans'][:len(parts)]):
                        if ln == line and s <= col <= e:
                            m = resolve_module('.'.join(parts[:i + 1]), ctx)
                            vals = [m] if m is not None else []
                            break
                from_values(vals)
    elif kind == 'frommod':
        m = resolve_module(extra[0], ctx, extra[1])
        if m is not None:
            from_values([m])
    elif kind == 'except':
        d = _find_def(ctx, node, node.name, ('except',))
        if d is not None:
            from_entries([d]) if goto else from_values(d.infer_all())
    elif kind == 'kwarg':
        call = _parent_map(ctx.tree).get(node)
        if isinstance(call, ast.Call):
            for f in infer_multi(call.func, scope, pos):
                target = f
                if isinstance(f, UserClass):
                    init = f.names().get('__init__')
                    target = init.infer() if init is not None else None
                if isinstance(target, UserFunction) and target.fscope is not None:
                    for d in target.fscope.defs:
                        if d.kind == 'param' and d.name == node.arg:
                            from_entries([d]) if goto else from_values(d.infer_all())
    return results


def _unique_entries(pairs):
    out = []
    seen = set()
    for e, _ in pairs:
        if id(e) in seen:
            continue
        seen.add(id(e))
        out.append(e)
    return out


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------

class _Param:
    def __init__(self, name, kind, text):
        self.name = name
        self.kind = kind  # posonly, normal, vararg, kwonly, kwarg
        self.text = text


def _unparse(node):
    try:
        return ast.unparse(node)
    except Exception:
        return '...'


def _ast_params(fnode, drop_first):
    args = fnode.args
    out = []
    posonly = list(getattr(args, 'posonlyargs', []))
    normal = list(args.args)
    positional = posonly + normal
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)

    def render(a, default, prefix=''):
        s = prefix + a.arg
        if a.annotation is not None:
            s += ': ' + _unparse(a.annotation)
        if default is not None:
            s += '=' + _unparse(default)
        return s

    for i, a in enumerate(positional):
        if drop_first and i == 0:
            continue
        out.append(_Param(a.arg, 'posonly' if i < len(posonly) else 'normal',
                          render(a, defaults[i])))
    if args.vararg is not None:
        out.append(_Param(args.vararg.arg, 'vararg', render(args.vararg, None, '*')))
    for a, d in zip(args.kwonlyargs, args.kw_defaults):
        out.append(_Param(a.arg, 'kwonly', render(a, d)))
    if args.kwarg is not None:
        out.append(_Param(args.kwarg.arg, 'kwarg', render(args.kwarg, None, '**')))
    return out


def _is_method_def(fnode, container_scope):
    return container_scope is not None and container_scope.kind == 'class' \
        and 'staticmethod' not in _decorator_names(fnode)


class _Sig:
    def __init__(self, name, params, returns, docstring, sort_key):
        self.name = name
        self.params = params
        self.returns = returns
        self.docstring = docstring or ''
        self.sort_key = sort_key


def _sig_from_ast(fnode, container_scope, name=None, with_return=True, doc=None):
    ctx = container_scope.ctx if container_scope is not None else None
    params = _ast_params(fnode, _is_method_def(fnode, container_scope))
    ret = _unparse(fnode.returns) if (with_return and fnode.returns is not None) else None
    key = (_rel_path(ctx.path) if ctx else '', fnode.lineno)
    return _Sig(name or fnode.name, params, ret,
                doc if doc is not None else _def_docstring(fnode), key)


def _function_sigs(fnode, fscope, name=None, with_return=True, doc=None):
    container = fscope.parent if fscope is not None else None
    own_doc = _def_docstring(fnode)
    if fscope is not None and not fscope.ctx.is_stub:
        sdefs = _stub_func_defs(fscope)
        if sdefs:
            out = []
            for sd in sdefs:
                d = doc if doc is not None else (own_doc or _def_docstring(sd.node))
                out.append(_sig_from_ast(sd.node, sd.scope, name, with_return, d))
            return out
    if container is not None:
        ovs = [d for d in container.defs
               if d.kind == 'def' and d.name == fnode.name and _is_overload(d.node)]
        if ovs and not _is_overload(fnode) or len(ovs) > 1:
            return [_sig_from_ast(d.node, container, name, with_return,
                                  doc if doc is not None else (own_doc or _def_docstring(d.node)))
                    for d in ovs]
    return [_sig_from_ast(fnode, container, name, with_return, doc)]


def _dataclass_params(cls):
    out = []
    for c in reversed(cls.mro()):
        if not isinstance(c, UserClass) or not c.is_dataclass():
            continue
        for st in c.node.body:
            if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
                ann = _unparse(st.annotation)
                if ann.startswith('ClassVar') or ann.startswith('typing.ClassVar'):
                    continue
                s = st.target.id + ': ' + ann
                if st.value is not None:
                    s += '=' + _unparse(st.value)
                out = [p for p in out if p.name != st.target.id]
                out.append(_Param(st.target.id, 'normal', s))
    return out


def _class_sigs(cls):
    name = cls.node.name
    cdoc = _def_docstring(cls.node)
    init = None
    for c in cls.mro():
        if isinstance(c, UserClass):
            e = c.cscope.find('__init__', None)
            if e is None:
                sc = _stub_class_scope(c)
                if sc is not None:
                    e = sc.find('__init__', None)
            if e is not None and getattr(e, 'kind', None) == 'def':
                init = e
                break
            if c.is_dataclass():
                break
        else:
            break
    if init is not None:
        fscope = init.scope.ctx.scope_of.get(init.node)
        idoc = cdoc or _def_docstring(init.node)
        return _function_sigs(init.node, fscope, name, False, idoc)
    ctx = cls.cscope.ctx
    params = _dataclass_params(cls) if cls.is_dataclass() else []
    return [_Sig(name, params, None, cdoc, (_rel_path(ctx.path), cls.node.lineno))]


def _sig_from_real(obj):
    try:
        sig = inspect.signature(obj)
    except Exception:
        return _sig_from_doc(obj)
    params = []
    for p in sig.parameters.values():
        prefix = ''
        kind = 'normal'
        if p.kind == p.POSITIONAL_ONLY:
            kind = 'posonly'
        elif p.kind == p.VAR_POSITIONAL:
            kind, prefix = 'vararg', '*'
        elif p.kind == p.KEYWORD_ONLY:
            kind = 'kwonly'
        elif p.kind == p.VAR_KEYWORD:
            kind, prefix = 'kwarg', '**'
        s = prefix + p.name
        if p.annotation is not p.empty:
            s += ': ' + inspect.formatannotation(p.annotation)
        if p.default is not p.empty:
            s += '=' + repr(p.default)
        params.append(_Param(p.name, kind, s))
    ret = None
    if sig.return_annotation is not sig.empty and not inspect.isclass(obj):
        ret = inspect.formatannotation(sig.return_annotation)
    name = getattr(obj, '__name__', None) or 'function'
    try:
        doc = inspect.getdoc(obj) or ''
    except Exception:
        doc = ''
    return _Sig(name, params, ret, doc, ('', 0))


def _sig_from_doc(obj):
    name = getattr(obj, '__name__', None)
    if not isinstance(name, str):
        return None
    try:
        doc = inspect.getdoc(obj) or ''
    except Exception:
        doc = ''
    first = doc.split('\n', 1)[0].strip()
    params = []
    m = re.match(re.escape(name) + r'\((.*)\)', first)
    if m:
        inner = m.group(1).replace('...', '*args').replace('[', '').replace(']', '')
        try:
            fn = ast.parse('def _f(%s): pass' % inner).body[0]
            params = _ast_params(fn, False)
        except SyntaxError:
            params = []
        rest = doc.split('\n', 1)
        doc = rest[1].strip() if len(rest) > 1 else ''
    return _Sig(name, params, None, doc, ('', 0))


def _value_sigs(v):
    if isinstance(v, UserFunction):
        return _function_sigs(v.node, v.fscope)
    if isinstance(v, UserClass):
        return _class_sigs(v)
    if isinstance(v, UserInstance):
        e = v.cls.names().get('__call__')
        f = e.infer() if e is not None else None
        if isinstance(f, UserFunction):
            return _function_sigs(f.node, f.fscope)
        return []
    if isinstance(v, (RealFunction, RealClass)):
        s = _sig_from_real(v.obj)
        return [s] if s is not None else []
    return []


def _call_at(before, sc):
    stack = []
    for i, c in enumerate(before):
        if sc.mask[i] != CODE:
            continue
        if c in _OPEN:
            stack.append(i)
        elif c in _CLOSE and stack:
            stack.pop()
    for oi in reversed(stack):
        if before[oi] != '(':
            continue
        k = _skip_ws_back(before, oi)
        if k == 0 or sc.mask[k - 1] != CODE:
            continue
        pc = before[k - 1]
        if is_ident_char(pc):
            m = k
            while m > 0 and is_ident_char(before[m - 1]):
                m -= 1
            word = before[m:k]
            if word in _KEYWORD_SET and word not in ('None', 'True', 'False'):
                continue
            if re.search(r'\b(def|class)\s+$', before[:m]):
                continue
        elif pc not in ')]':
            continue
        recv = extract_receiver(before, oi, sc)
        if recv is None:
            continue
        return oi, recv
    return None


def _split_args(before, start, sc):
    segs = []
    depth = 0
    cur = start
    for i in range(start, len(before)):
        if sc.mask[i] == COM:
            continue
        if sc.mask[i] != CODE:
            continue
        c = before[i]
        if c in _OPEN:
            depth += 1
        elif c in _CLOSE:
            depth -= 1
        elif c == ',' and depth == 0:
            segs.append(before[cur:i])
            cur = i + 1
    segs.append(before[cur:])
    return segs


def _classify_arg(seg):
    s = re.sub(r'#[^\n]*', ' ', seg).strip()
    if s.startswith('**'):
        return 'kwunpack', None
    if s.startswith('*'):
        return 'star', None
    m = re.match(r'([^\W\d]\w*)\s*=(?!=)', s)
    if m:
        return 'kw', m.group(1)
    return 'pos', None


def _param_index(params, prev, cur):
    kind, name = cur

    def first(k):
        for i, p in enumerate(params):
            if p.kind == k:
                return i
        return None

    if kind == 'kw':
        for i, p in enumerate(params):
            if p.name == name and p.kind in ('normal', 'kwonly'):
                return i
        return first('kwarg')
    if kind == 'kwunpack':
        return first('kwarg')
    if kind == 'star':
        return first('vararg')
    if any(k in ('star', 'kwunpack') for k, _ in prev):
        return None
    npos = sum(1 for k, _ in prev if k == 'pos')
    positional = [i for i, p in enumerate(params) if p.kind in ('posonly', 'normal')]
    if npos < len(positional):
        return positional[npos]
    return first('vararg')


def compute_signatures(path, text, line, col):
    lines = split_lines(text)
    if line < 1 or line > len(lines):
        raise SithError('line %d out of range (1-%d)' % (line, len(lines)))
    if col < 0 or col > len(lines[line - 1]):
        raise SithError('column %d out of range (0-%d)' % (col, len(lines[line - 1])))
    norm = '\n'.join(lines)
    offset = sum(len(x) + 1 for x in lines[:line - 1]) + col
    before = norm[:offset]
    sc = scan_code(before)
    if sc.in_comment:
        return []
    found = _call_at(before, sc)
    if found is None:
        return []
    oi, recv = found
    global PROJECT_DIR
    PROJECT_DIR = PROJECT_ROOT or os.path.dirname(os.path.abspath(path))
    ctx = ModuleContext(path, text, cursor_line=line)
    cl = before.count('\n', 0, oi) + 1
    cc = oi - (before.rfind('\n', 0, oi) + 1)
    scope = find_scope(ctx.module_scope, cl, cc, lines)
    try:
        vals = infer_multi(recv, scope, (cl, cc))
    except RecursionError:
        raise
    except Exception:
        vals = []
    sigs = []
    for v in vals:
        try:
            sigs.extend(_value_sigs(v))
        except RecursionError:
            raise
        except Exception:
            continue
    segs = _split_args(before, oi + 1, sc)
    prev = [_classify_arg(s) for s in segs[:-1]]
    tail = ''
    try:
        full_sc = scan_code(norm)
        depth = 0
        k = offset
        while k < len(norm):
            ch = norm[k]
            if full_sc.mask[k] == CODE:
                if ch in _OPEN:
                    depth += 1
                elif ch in _CLOSE:
                    if depth == 0:
                        break
                    depth -= 1
                elif ch == ',' and depth == 0:
                    break
            if ch == '\n':
                break
            k += 1
        tail = norm[offset:k]
    except Exception:
        tail = ''
    cur_seg = segs[-1]
    if not cur_seg.strip() or re.match(r'\s*[\w*]*$', cur_seg):
        cur_seg = cur_seg + tail
    cur = _classify_arg(cur_seg)
    out = []
    seen = set()
    for s in sorted(sigs, key=lambda s: s.sort_key):
        texts = [p.text for p in s.params]
        desc = 'def %s(%s)' % (s.name, ', '.join(texts))
        if s.returns:
            desc += ' -> ' + s.returns
        key = (desc, s.sort_key)
        if key in seen:
            continue
        seen.add(key)
        out.append({'name': s.name, 'params': texts,
                    'index': _param_index(s.params, prev, cur),
                    'description': desc, 'docstring': s.docstring})
    return out


# ---------------------------------------------------------------------------
# References, search, names
# ---------------------------------------------------------------------------

_SKIP_DIRS = {'__pycache__', 'node_modules', 'site-packages'}


def _project_files(root):
    out = []
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if not d.startswith('.') and d not in _SKIP_DIRS
                        and not os.path.isfile(os.path.join(dp, d, 'pyvenv.cfg')))
        for f in sorted(fns):
            if f.endswith('.py'):
                out.append(os.path.abspath(os.path.join(dp, f)))
    return out


def _scope_key(scope):
    n = scope.node
    return (scope.ctx.path, scope.kind, getattr(n, 'lineno', 0), getattr(n, 'col_offset', 0))


def _value_keys(v):
    if isinstance(v, UserClass):
        return {('N', _scope_key(v.cscope.parent), v.node.name)}
    if isinstance(v, UserFunction):
        if v.fscope is None:
            return set()
        return {('N', _scope_key(v.fscope.parent), v.node.name)}
    if isinstance(v, UserInstance):
        return {('I',) + k for k in _value_keys(v.cls)}
    if isinstance(v, StaticModule):
        return {('M', v._key())}
    if isinstance(v, RealInstance):
        return {('RI', id(v.cls))}
    if isinstance(v, (RealModule, RealClass, RealFunction)):
        return {('R', id(v.obj))}
    return set()


def _ref_keys(tag, x):
    if tag == 'value':
        return _value_keys(x)
    if isinstance(x, Definition):
        if x.kind == 'star':
            return set()
        if x.kind in ('import', 'importfrom'):
            ks = set()
            try:
                vals = x.infer_all()
            except Exception:
                vals = []
            for v in vals:
                if isinstance(v, (RealModule, RealClass, RealFunction, StaticModule)):
                    ks |= _value_keys(v)
            if ks:
                return ks
        owner = getattr(x, 'owner_scope', None) or x.scope
        return {('N', _scope_key(owner), x.name)}
    try:
        vals = x.infer_all()
    except Exception:
        vals = []
    ks = set()
    for v in vals:
        ks |= _value_keys(v)
    return ks


def _occ_keys(ctx, o):
    try:
        raw = _navigate_raw(ctx, o, o[0], o[1], True, True)
    except RecursionError:
        return set()
    except Exception:
        return set()
    ks = set()
    for tag, x in raw:
        try:
            ks |= _ref_keys(tag, x)
        except Exception:
            continue
    return ks


def _occ_is_definition(o):
    kind, node = o[3], o[4]
    if kind in ('defname', 'arg', 'import', 'except'):
        return True
    if kind in ('name', 'attr'):
        return isinstance(getattr(node, 'ctx', None), ast.Store)
    return False


def _occ_text(ctx, o):
    try:
        return ctx.lines[o[0] - 1][o[1]:o[2]]
    except IndexError:
        return ''


def compute_references(path, text, line, col, scope_mode):
    lines = split_lines(text)
    if line < 1 or line > len(lines):
        raise SithError('line %d out of range (1-%d)' % (line, len(lines)))
    if col < 0 or col > len(lines[line - 1]):
        raise SithError('column %d out of range (0-%d)' % (col, len(lines[line - 1])))
    global PROJECT_DIR
    PROJECT_DIR = PROJECT_ROOT or os.path.dirname(os.path.abspath(path))
    ctx = ModuleContext(path, text, cursor_line=line)
    o = _find_occurrence(ctx, line, col)
    if o is None:
        return None
    name = _occ_text(ctx, o)
    keys = _occ_keys(ctx, o)
    files = [ctx.path]
    if scope_mode == 'project':
        files = _project_files(PROJECT_DIR)
        if ctx.path not in files:
            files.append(ctx.path)
    results = {}
    if not keys:
        results[(ctx.path, o[0], o[1])] = _occ_is_definition(o)
    for f in files:
        c = ctx if f == ctx.path else load_context(f)
        if c is None:
            continue
        for occ in _name_occurrences(c):
            if _occ_text(c, occ) != name:
                continue
            k = (c.path, occ[0], occ[1])
            if k in results:
                continue
            if keys and _occ_keys(c, occ) & keys:
                results[k] = _occ_is_definition(occ)
    out = [{'module_path': _rel_path(p), 'line': ln, 'column': cl, 'is_definition': isdef}
           for (p, ln, cl), isdef in results.items()]
    out.sort(key=lambda d: (d['module_path'], d['line'], d['column']))
    return out


def _searchable_defs(scope):
    ctx = scope.ctx
    for d in scope.defs:
        if d.kind in ('def', 'class', 'assign'):
            yield d
        if d.kind == 'class':
            cs = ctx.scope_of.get(d.node)
            if cs is not None:
                yield from _searchable_defs(cs)


def compute_search(query):
    global PROJECT_DIR
    root = PROJECT_ROOT or os.getcwd()
    PROJECT_DIR = root
    q = query.lower()
    res = []
    for f in _project_files(root):
        c = load_context(f)
        if c is None:
            continue
        for d in _searchable_defs(c.module_scope):
            n = d.name.lower()
            if q not in n:
                continue
            rank = 0 if n == q else (1 if n.startswith(q) else 2)
            try:
                dd = _definition_dict(d)
            except Exception:
                continue
            dd.pop('docstring', None)
            res.append((rank, dd['module_path'], dd['line'], dd['column'], dd))
    res.sort(key=lambda r: r[:4])
    seen = set()
    out = []
    for r in res:
        key = (r[1], r[2], r[3], r[4]['name'])
        if key in seen:
            continue
        seen.add(key)
        out.append(r[4])
    return out


def compute_names(path, text, all_scopes):
    global PROJECT_DIR
    PROJECT_DIR = PROJECT_ROOT or os.path.dirname(os.path.abspath(path))
    ctx = ModuleContext(path, text)
    scopes = list(_all_scopes(ctx.module_scope)) if all_scopes else [ctx.module_scope]
    out = []
    seen = set()
    for s in scopes:
        for d in s.defs:
            if d.kind in ('star', 'aug'):
                continue
            try:
                dd = _definition_dict(d)
            except Exception:
                continue
            key = (dd['line'], dd['column'], dd['name'])
            if key in seen:
                continue
            seen.add(key)
            dd['is_definition'] = True
            out.append(dd)
    out.sort(key=lambda d: (d['line'], d['column']))
    return out


def _fail(msg):
    sys.stderr.write('error: %s\n' % msg)
    sys.exit(1)


_USAGE = ('usage: python sith.py complete <file> <line> <col> [--fuzzy]\n'
          '       python sith.py infer <file> <line> <col>\n'
          '       python sith.py goto <file> <line> <col> [--follow-imports]\n'
          '       python sith.py signatures <file> <line> <col>\n'
          '       python sith.py references <file> <line> <col> [--scope file|project]\n'
          '       python sith.py search <query>\n'
          '       python sith.py names <file> [--all-scopes]\n'
          '  (all commands accept --project <dir>)')

_POS_CMDS = ('complete', 'infer', 'goto', 'signatures', 'references')


def _read_source(path):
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
    return text


def _emit(payload):
    out = json.dumps(payload, separators=(',', ':'))
    sys.stdout.write(out + '\n')
    sys.stdout.flush()
    return 0


def main(argv):
    global PROJECT_ROOT
    args = list(argv)
    fuzzy = False
    follow = False
    all_scopes = False
    scope_mode = 'file'
    rest = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == '--follow-imports':
            follow = True
        elif a == '--fuzzy':
            fuzzy = True
        elif a == '--all-scopes':
            all_scopes = True
        elif a in ('--project', '--scope'):
            if i + 1 >= len(args):
                _fail(_USAGE)
            if a == '--project':
                PROJECT_ROOT = os.path.abspath(args[i + 1])
            else:
                scope_mode = args[i + 1]
            i += 2
            continue
        elif a.startswith('--project='):
            PROJECT_ROOT = os.path.abspath(a.split('=', 1)[1])
        elif a.startswith('--scope='):
            scope_mode = a.split('=', 1)[1]
        else:
            rest.append(a)
        i += 1
    args = rest
    if scope_mode not in ('file', 'project'):
        _fail('invalid --scope value: %s (expected file or project)' % scope_mode)
    if PROJECT_ROOT is not None and not os.path.isdir(PROJECT_ROOT):
        _fail('project directory not found: %s' % PROJECT_ROOT)
    if not args:
        _fail(_USAGE)
    cmd = args[0]
    if cmd == 'search':
        if len(args) != 2:
            _fail(_USAGE)
        try:
            res = compute_search(args[1])
        except RecursionError:
            res = []
        return _emit({'definitions': res})
    if cmd == 'names':
        if len(args) != 2:
            _fail(_USAGE)
        text = _read_source(args[1])
        try:
            res = compute_names(args[1], text, all_scopes)
        except RecursionError:
            res = []
        return _emit({'names': res})
    if cmd not in _POS_CMDS or len(args) != 4:
        _fail(_USAGE)
    cmd, path, line_s, col_s = args
    try:
        line = int(line_s)
        col = int(col_s)
    except ValueError:
        _fail('line and column must be integers')
    text = _read_source(path)
    if cmd == 'complete':
        try:
            completions = compute_completions(path, text, line, col, fuzzy)
        except SithError as e:
            _fail(str(e))
        except RecursionError:
            completions = []
        payload = {'completions': completions}
    elif cmd == 'signatures':
        try:
            sigs = compute_signatures(path, text, line, col)
        except SithError as e:
            _fail(str(e))
        except RecursionError:
            sigs = []
        payload = {'signatures': sigs}
    elif cmd == 'references':
        try:
            refs = compute_references(path, text, line, col, scope_mode)
        except SithError as e:
            _fail(str(e))
        except RecursionError:
            refs = []
        if refs is None:
            _fail('no name at cursor position')
        payload = {'references': refs}
    else:
        try:
            defs = navigate(path, text, line, col, cmd, follow=follow)
        except SithError as e:
            _fail(str(e))
        except RecursionError:
            defs = []
        if defs is None:
            _fail('no name at cursor position')
        payload = {'definitions': defs}
    return _emit(payload)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
