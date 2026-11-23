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
"""
import ast
import collections.abc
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

MAX_DEPTH = 40
KEYWORDS = sorted(k for k in keyword.kwlist if not k.startswith('_'))
KEYWORD_SET = set(KEYWORDS)

SAFE_SAMPLE_TYPES = (str, bytes, int, float, complex, bool, list, dict, set,
                     frozenset, tuple, bytearray, type(None), range)
FUNC_TYPE_NAMES = {'method-wrapper', 'wrapper_descriptor', 'method_descriptor',
                   'classmethod_descriptor', 'builtin_function_or_method',
                   'function', 'method'}


class UsageError(Exception):
    pass


# ---------------------------------------------------------------------------
# Parsing (error tolerant)
# ---------------------------------------------------------------------------

def _indent_of(line):
    return line[:len(line) - len(line.lstrip(' \t'))]


def _placeholder(line):
    """A no-op statement spanning the same columns as `line` (keeps positions
    on that line inside the enclosing block)."""
    ind = _indent_of(line)
    width = len(line.rstrip('\r\n')) - len(ind)
    if width < 4:
        return ind + 'pass'
    return ind + '0' * width


def _try_parse(lines):
    src = '\n'.join(lines)
    try:
        return ast.parse(src), None
    except SyntaxError as e:
        return None, e
    except (ValueError, MemoryError, RecursionError) as e:  # null bytes etc.
        return None, SyntaxError(str(e))


def _unclosed_bracket_line(lines, upto):
    """Index of the line opening the outermost bracket still open before line `upto`."""
    stack = []
    quote = None
    for li in range(min(upto, len(lines))):
        line = lines[li]
        i = 0
        n = len(line)
        while i < n:
            c = line[i]
            if quote:
                if c == '\\':
                    i += 2
                    continue
                if line.startswith(quote, i):
                    i += len(quote)
                    quote = None
                    continue
                i += 1
                continue
            if c == '#':
                break
            if c in '\'"':
                q = line[i:i + 3] if line[i:i + 3] in ('"""', "\'\'\'") else c
                quote = q
                i += len(q)
                continue
            if c in '([{':
                stack.append(li)
            elif c in ')]}':
                if stack:
                    stack.pop()
            i += 1
        if quote and len(quote) == 1:
            quote = None
    return stack[0] if stack else None


def _repair(lines, max_iter=None):
    """Iteratively neutralise lines that cause syntax errors."""
    lines = list(lines)
    state = {}  # line index -> 'pass' | 'blank'
    if max_iter is None:
        max_iter = 3 * len(lines) + 20
    for _ in range(max_iter):
        tree, err = _try_parse(lines)
        if tree is not None:
            return tree, lines
        lineno = getattr(err, 'lineno', None)
        if not lineno or lineno < 1:
            return None, lines
        idx = min(lineno, len(lines)) - 1
        # skip blank lines when pointing past real code
        while idx > 0 and not lines[idx].strip() and state.get(idx) is None:
            idx -= 1
        ub = _unclosed_bracket_line(lines, idx + 1)
        if ub is not None and ub < idx and state.get(ub) is None:
            idx = ub
        st = state.get(idx)
        if st is None:
            if lines[idx].strip() == 'pass':
                state[idx] = 'pass'
                lines[idx] = ''
                state[idx] = 'blank'
            else:
                lines[idx] = _placeholder(lines[idx])
                state[idx] = 'pass'
        elif st == 'pass':
            lines[idx] = ''
            state[idx] = 'blank'
        else:
            # Find a previous line that is still original and neutralise it.
            j = idx - 1
            while j >= 0 and (state.get(j) is not None or not lines[j].strip()
                              or lines[j].lstrip().startswith('#')):
                j -= 1
            if j < 0:
                return None, lines
            lines[j] = _placeholder(lines[j])
            state[j] = 'pass'
    return None, lines


def parse_tolerant(lines, cursor_line=None):
    tree, _ = _try_parse(lines)
    if tree is not None:
        return tree
    attempts = [list(lines)]
    if cursor_line is not None and 1 <= cursor_line <= len(lines):
        l2 = list(lines)
        cl = l2[cursor_line - 1]
        if cl.strip():
            l2[cursor_line - 1] = _placeholder(cl)
            attempts.append(l2)
    best = None
    for att in attempts:
        tree, fixed = _repair(att)
        if tree is not None:
            changed = sum(1 for a, b in zip(lines, fixed) if a != b)
            if best is None or changed < best[0]:
                best = (changed, tree)
    if best is not None:
        return best[1]
    # Truncation fallback
    if cursor_line is not None:
        l3 = list(lines[:cursor_line - 1])
        tree, _ = _repair(l3)
        if tree is not None:
            return tree
    n = len(lines)
    while n > 0:
        n -= 1
        tree, _ = _try_parse(lines[:n])
        if tree is not None:
            return tree
    return ast.parse('')


# ---------------------------------------------------------------------------
# Scopes and bindings
# ---------------------------------------------------------------------------

class Binding(object):
    __slots__ = ('name', 'line', 'kind', 'node', 'data', 'scope')

    def __init__(self, name, line, kind, node, scope, **data):
        self.name = name
        self.line = line
        self.kind = kind
        self.node = node
        self.scope = scope
        self.data = data


class Scope(object):
    def __init__(self, node, parent, ctx, kind):
        self.node = node
        self.parent = parent
        self.ctx = ctx
        self.kind = kind  # 'module' | 'function' | 'class'
        self.bindings = {}
        self.stars = []  # list of (line, ImportFrom node)
        self.global_extra = {}  # name -> bindings made via `global` in functions

    def add(self, name, line, kind, node, **data):
        self.bindings.setdefault(name, []).append(
            Binding(name, line, kind, node, self, **data))


FUNC_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _deco_names(fn):
    out = []
    for d in getattr(fn, 'decorator_list', []):
        if isinstance(d, ast.Call):
            d = d.func
        out.append(d.id if isinstance(d, ast.Name) else
                   (d.attr if isinstance(d, ast.Attribute) else None))
    return out


def _is_overload(fn):
    return 'overload' in _deco_names(fn)


class ModuleCtx(object):
    def __init__(self, path, tree, lines):
        self.path = path
        self.dir = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
        self.is_package = bool(path) and os.path.basename(path) in ('__init__.py', '__init__.pyi')
        self.tree = tree
        self.lines = lines
        self.scopes = {}
        self.root = Scope(tree, None, self, 'module')
        self.scopes[tree] = self.root
        _collect(tree.body, self.root)


def _collect_walrus(expr, scope):
    if expr is None:
        return
    for n in ast.walk(expr):
        if isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name):
            scope.add(n.target.id, n.lineno, 'assign', n, value=n.value, target=n.target,
                      vis=_endpos(n))


def _endpos(n):
    return (getattr(n, 'end_lineno', None) or n.lineno,
            getattr(n, 'end_col_offset', None) or n.col_offset)


def _startpos(n):
    return (n.lineno, n.col_offset)


def _add_target(scope, target, line, kind, node, value=None, vis=None):
    if vis is None:
        vis = _endpos(node)
    if isinstance(target, ast.Name):
        scope.add(target.id, line, kind, node, value=value, target=target, vis=vis)
    elif isinstance(target, (ast.Tuple, ast.List)):
        vals = None
        if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(target.elts) \
                and not any(isinstance(e, ast.Starred) for e in target.elts):
            vals = value.elts
        for i, elt in enumerate(target.elts):
            _add_target(scope, elt, line, kind, node, vals[i] if vals else None, vis)
    elif isinstance(target, ast.Starred):
        _add_target(scope, target.value, line, kind, node, None, vis)


def _make_function_scope(st, scope):
    fs = Scope(st, scope, scope.ctx, 'function')
    scope.ctx.scopes[st] = fs
    a = st.args
    positional = list(getattr(a, 'posonlyargs', [])) + list(a.args)
    ndef = len(a.defaults)
    for i, arg in enumerate(positional):
        d = None
        j = i - (len(positional) - ndef)
        if j >= 0:
            d = a.defaults[j]
        fs.add(arg.arg, 0, 'param', st, index=i, annotation=arg.annotation, default=d,
               arg=arg, vis=(0, 0))
    if a.vararg:
        fs.add(a.vararg.arg, 0, 'param', st, index=-1, annotation=None, default=None,
               star='tuple', arg=a.vararg, vis=(0, 0))
    for i, arg in enumerate(a.kwonlyargs):
        d = a.kw_defaults[i] if i < len(a.kw_defaults) else None
        fs.add(arg.arg, 0, 'param', st, index=-1, annotation=arg.annotation, default=d,
               arg=arg, vis=(0, 0))
    if a.kwarg:
        fs.add(a.kwarg.arg, 0, 'param', st, index=-1, annotation=None, default=None,
               star='dict', arg=a.kwarg, vis=(0, 0))
    _collect(st.body, fs)
    gnames = set()
    stack = list(st.body)
    while stack:
        n = stack.pop()
        if isinstance(n, ast.Global):
            gnames.update(n.names)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        stack.extend(ast.iter_child_nodes(n))
    if gnames:
        mod = fs
        while mod.parent is not None:
            mod = mod.parent
        for name in gnames:
            for b in fs.bindings.get(name, []):
                if b.kind != 'param':
                    mod.global_extra.setdefault(name, []).append(b)
    return fs


def _collect(stmts, scope):
    for st in stmts:
        line = getattr(st, 'lineno', 0)
        if isinstance(st, FUNC_NODES):
            scope.add(st.name, line, 'def', st, vis=_startpos(st))
            _make_function_scope(st, scope)
        elif isinstance(st, ast.ClassDef):
            scope.add(st.name, line, 'class', st, vis=_startpos(st))
            cs = Scope(st, scope, scope.ctx, 'class')
            scope.ctx.scopes[st] = cs
            _collect(st.body, cs)
        elif isinstance(st, ast.Import):
            for al in st.names:
                if al.asname:
                    scope.add(al.asname, line, 'import', st, modname=al.name, full=True,
                              alias=al, vis=_endpos(st))
                else:
                    scope.add(al.name.split('.')[0], line, 'import', st,
                              modname=al.name.split('.')[0], fullname=al.name,
                              alias=al, vis=_endpos(st))
        elif isinstance(st, ast.ImportFrom):
            for al in st.names:
                if al.name == '*':
                    scope.stars.append((line, st))
                else:
                    scope.add(al.asname or al.name, line, 'importfrom', st,
                              module=st.module, attr=al.name, level=st.level or 0,
                              alias=al, vis=_endpos(st))
        elif isinstance(st, ast.Assign):
            _collect_walrus(st.value, scope)
            for t in st.targets:
                _add_target(scope, t, line, 'assign', st, st.value)
        elif isinstance(st, ast.AnnAssign):
            _collect_walrus(st.value, scope)
            if isinstance(st.target, ast.Name):
                scope.add(st.target.id, line, 'annassign', st, value=st.value,
                          annotation=st.annotation, target=st.target, vis=_endpos(st))
        elif isinstance(st, ast.AugAssign):
            if isinstance(st.target, ast.Name) and st.target.id not in scope.bindings:
                scope.add(st.target.id, line, 'assign', st, value=None, target=st.target,
                          vis=_endpos(st))
        elif isinstance(st, (ast.For, ast.AsyncFor)):
            _collect_walrus(st.iter, scope)
            _add_target(scope, st.target, line, 'for', st, None, _endpos(st.target))
            _collect(st.body, scope)
            _collect(st.orelse, scope)
        elif isinstance(st, (ast.While, ast.If)):
            _collect_walrus(st.test, scope)
            _collect(st.body, scope)
            _collect(st.orelse, scope)
        elif isinstance(st, (ast.With, ast.AsyncWith)):
            for item in st.items:
                _collect_walrus(item.context_expr, scope)
                if item.optional_vars is not None:
                    _add_target(scope, item.optional_vars, line, 'with', st, None,
                                _endpos(item.optional_vars))
            _collect(st.body, scope)
        elif isinstance(st, ast.Try) or type(st).__name__ == 'TryStar':
            _collect(st.body, scope)
            for h in st.handlers:
                if h.name:
                    scope.add(h.name, h.lineno, 'except', h, type=h.type,
                              vis=(h.lineno, h.col_offset + 1))
                _collect(h.body, scope)
            _collect(st.orelse, scope)
            _collect(st.finalbody, scope)
        elif type(st).__name__ == 'Match':
            for case in st.cases:
                _collect(case.body, scope)
        elif isinstance(st, (ast.Expr, ast.Return)):
            _collect_walrus(st.value, scope)


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

class Val(object):
    __slots__ = ('kind', 'obj', 'node', 'scope', 'ctx', 'cls', 'sample', 'has_sample', 'name',
                 'elems', 'keys', 'items')

    def __init__(self, kind, obj=None, node=None, scope=None, ctx=None, cls=None,
                 sample=None, has_sample=False, name=None, elems=None, keys=None, items=None):
        self.elems = elems  # thunk -> element (or dict value) Vals
        self.keys = keys    # thunk -> dict key Vals
        self.items = items  # list of per-index thunks (tuples)
        self.kind = kind  # module | class | instance | function
        self.obj = obj
        self.node = node
        self.scope = scope
        self.ctx = ctx
        self.cls = cls
        self.sample = sample
        self.has_sample = has_sample
        self.name = name


def from_obj(obj):
    if inspect.ismodule(obj):
        return Val('module', obj=obj)
    if inspect.isclass(obj):
        return Val('class', obj=obj)
    if inspect.isroutine(obj) or type(obj).__name__ in FUNC_TYPE_NAMES:
        return Val('function', obj=obj)
    return Val('instance', cls=Val('class', obj=type(obj)), sample=obj, has_sample=True)


def instance_of(cls_val):
    if cls_val is None or cls_val.kind != 'class':
        return None
    return Val('instance', cls=cls_val)


def class_name(cls_val):
    if cls_val.obj is not None:
        return getattr(cls_val.obj, '__name__', 'object')
    if cls_val.node is not None:
        return cls_val.node.name
    return 'object'


def describe_val(v, name):
    if v is None:
        return 'statement', 'statement'
    if v.kind == 'module':
        return 'module', 'module %s' % name
    if v.kind == 'class':
        return 'class', 'class %s' % name
    if v.kind == 'function':
        return 'function', 'def %s(...)' % name
    if v.kind == 'instance':
        return 'instance', 'instance of %s' % class_name(v.cls)
    return 'statement', 'statement'


def _vkey(v):
    if v.kind == 'instance' and v.cls is not None:
        c = v.cls
        return ('i', id(c.obj) if c.obj is not None else None,
                id(c.node) if c.node is not None else None)
    return (v.kind, id(v.obj) if v.obj is not None else None,
            id(v.node) if v.node is not None else None,
            id(v.ctx) if v.ctx is not None else None, v.name)


def _dedup(vals):
    seen = {}
    res = []
    for v in vals:
        if v is None:
            continue
        k = _vkey(v)
        if k in seen:
            prev = seen[k]
            if v.elems is not None or v.keys is not None:
                res[prev] = _merge_containers(res[prev], v)
            continue
        seen[k] = len(res)
        res.append(v)
    return res


def _dotted(n):
    parts = []
    while isinstance(n, ast.Attribute):
        parts.append(n.attr)
        n = n.value
    if not isinstance(n, ast.Name):
        return None
    parts.append(n.id)
    return '.'.join(reversed(parts))


def _merge_thunks(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return lambda: list(a()) + list(b())


def _merge_containers(a, b):
    if a.kind != 'instance':
        return a
    return Val('instance', cls=a.cls, sample=a.sample, has_sample=a.has_sample,
               elems=_merge_thunks(a.elems, b.elems), keys=_merge_thunks(a.keys, b.keys),
               items=a.items if a.items is not None and b.items is None else
               (b.items if a.items is None else None))


class Src(object):
    """A lazily evaluated source of a name: a binding or a value thunk."""
    __slots__ = ('binding', 'thunk', 'alts')

    def __init__(self, binding=None, thunk=None):
        self.binding = binding
        self.thunk = thunk
        self.alts = None


@contextlib.contextmanager
def _silenced():
    out, err = sys.stdout, sys.stderr
    sys.stdout = io.StringIO()
    sys.stderr = io.StringIO()
    try:
        yield
    finally:
        sys.stdout, sys.stderr = out, err


_STDLIB_CACHE = {}


def _is_stdlib(top):
    """True if top-level module `top` belongs to the standard library."""
    if top in _STDLIB_CACHE:
        return _STDLIB_CACHE[top]
    res = False
    if top in sys.builtin_module_names:
        res = True
    else:
        try:
            import importlib.util
            import sysconfig
            spec = importlib.util.find_spec(top)
        except BaseException:
            spec = None
        if spec is not None:
            origin = spec.origin
            if origin in (None, 'built-in', 'frozen'):
                locs = list(spec.submodule_search_locations or [])
                origin = locs[0] if locs else origin
            if origin in ('built-in', 'frozen'):
                res = True
            elif origin:
                origin = os.path.realpath(origin)
                stdlib_dirs = set()
                for key in ('stdlib', 'platstdlib'):
                    try:
                        stdlib_dirs.add(os.path.realpath(sysconfig.get_paths()[key]))
                    except Exception:
                        pass
                for d in stdlib_dirs:
                    if origin.startswith(d + os.sep) and \
                            'site-packages' not in origin[len(d):] and \
                            'dist-packages' not in origin[len(d):]:
                        res = True
    _STDLIB_CACHE[top] = res
    return res


def _within(path, root):
    try:
        return os.path.commonpath([os.path.abspath(path), os.path.abspath(root)]) == \
            os.path.abspath(root)
    except ValueError:
        return False


def module_all(ctx):
    """Names listed in a module's ``__all__`` (or None when not defined)."""
    names = None

    def strs(node):
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return [e.value for e in node.elts
                    if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return strs(node.left) + strs(node.right)
        return []

    def walk(stmts):
        nonlocal names
        for st in stmts:
            if isinstance(st, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == '__all__' for t in st.targets):
                names = strs(st.value)
            elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name) and \
                    st.target.id == '__all__' and st.value is not None:
                names = strs(st.value)
            elif isinstance(st, ast.AugAssign) and isinstance(st.target, ast.Name) and \
                    st.target.id == '__all__':
                names = (names or []) + strs(st.value)
            elif isinstance(st, ast.Expr) and isinstance(st.value, ast.Call) and \
                    isinstance(st.value.func, ast.Attribute) and \
                    isinstance(st.value.func.value, ast.Name) and \
                    st.value.func.value.id == '__all__' and st.value.args:
                if st.value.func.attr == 'extend':
                    names = (names or []) + strs(st.value.args[0])
                elif st.value.func.attr == 'append':
                    a = st.value.args[0]
                    if isinstance(a, ast.Constant) and isinstance(a.value, str):
                        names = (names or []) + [a.value]
            elif isinstance(st, (ast.If, ast.Try)):
                walk(st.body)
                walk(st.orelse)
                for h in getattr(st, 'handlers', []):
                    walk(h.body)
                walk(getattr(st, 'finalbody', []))
    walk(ctx.tree.body)
    return names


class Engine(object):
    def __init__(self, root=None):
        self.root = os.path.abspath(root) if root else None
        self.ctx_cache = {}
        self.in_progress = set()
        self.depth = 0
        self.attr_cache = {}
        self.listing = set()
        self.param_over = []
        self.import_stack = {}
        self.entry = None
        self._views = None

    # -- circular import simulation --------------------------------------
    def _import_targets(self, st, ctx):
        res = []
        if isinstance(st, ast.Import):
            for a in st.names:
                parts = a.name.split('.')
                for i in range(1, len(parts) + 1):
                    res.append(self.resolve_module('.'.join(parts[:i]), ctx))
        elif isinstance(st, ast.ImportFrom):
            mod = st.module or ''
            if st.level:
                mv = self.resolve_from_module(mod, st.level, ctx)
                if mod:
                    parts = mod.split('.')
                    for i in range(1, len(parts)):
                        res.append(self.resolve_from_module(
                            '.'.join(parts[:i]), st.level, ctx))
            else:
                parts = mod.split('.')
                for i in range(1, len(parts)):
                    res.append(self.resolve_module('.'.join(parts[:i]), ctx))
                mv = self.resolve_module(mod, ctx)
            res.append(mv)
            if mv is not None and mv.ctx is not None and \
                    os.path.basename(mv.ctx.path) == '__init__.py':
                for a in st.names:
                    if a.name != '*' and a.name not in mv.ctx.root.bindings:
                        res.append(self.resolve_local(mv.ctx.dir, a.name))
        out = []
        for v in res:
            if v is not None and v.ctx is not None and v.ctx is not ctx:
                out.append(v.ctx)
        return out

    def _module_imports(self, ctx):
        found = []

        def walk(stmts):
            for st in stmts:
                if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef,
                                   ast.ClassDef)):
                    continue
                if isinstance(st, (ast.Import, ast.ImportFrom)):
                    found.append(st)
                    continue
                for field in ('body', 'orelse', 'finalbody'):
                    sub = getattr(st, field, None)
                    if isinstance(sub, list):
                        walk(sub)
                for h in getattr(st, 'handlers', None) or []:
                    walk(h.body)
                for c in getattr(st, 'cases', None) or []:
                    walk(c.body)
        walk(ctx.tree.body if ctx.tree is not None else [])
        found.sort(key=lambda n: n.lineno)
        return found

    def views(self):
        """viewer path -> {target path: max visible line} for modules that
        were only partially initialised when the viewer's module-level code
        ran (simulated execution starting at the entry file)."""
        if self._views is not None:
            return self._views
        self._views = {}
        if not self.entry:
            return self._views
        entry = self.ctx_cache.get(self.entry) or self.load_ctx(self.entry)
        if entry is None:
            return self._views
        visited = set()
        stack = {}

        def setlim(viewer, target, lim):
            v = self._views.setdefault(viewer, {})
            if target not in v or lim < v[target]:
                v[target] = lim

        def run(ctx, depth):
            visited.add(ctx.path)
            if depth > 200:
                return
            for st in self._module_imports(ctx):
                try:
                    targets = self._import_targets(st, ctx)
                except Exception:
                    targets = []
                for t in targets:
                    if t.path in stack:
                        setlim(ctx.path, t.path, stack[t.path] - 1)
                        if t.path == entry.path and ctx.path != entry.path:
                            # the entry file, re-imported by a module in the
                            # cycle, only sees the partially initialised
                            # modules of the chain
                            setlim(entry.path, ctx.path, st.lineno - 1)
                            for p, ln in stack.items():
                                if p != entry.path:
                                    setlim(entry.path, p, ln - 1)
                    elif t.path not in visited:
                        stack[ctx.path] = st.lineno
                        try:
                            run(t, depth + 1)
                        finally:
                            del stack[ctx.path]
        try:
            run(entry, 0)
        except RecursionError:
            pass
        return self._views

    def partial_limit(self, scope, mctx):
        """Visible-line limit of module mctx as seen from module-level code
        in scope, or None if fully visible."""
        # class bodies execute at import time, like module-level code
        while scope is not None and scope.kind == 'class':
            scope = scope.parent
        if mctx is None or scope is None or scope.kind != 'module':
            return None
        ctx = scope.ctx
        if ctx is None or not ctx.path or mctx is ctx:
            return None
        return self.views().get(ctx.path, {}).get(mctx.path)

    def partial_attr(self, mctx, attr, limit):
        src = self.get_in_scope(mctx.root, attr, limit)
        if src is not None:
            return self.infer_src_multi(src)
        if attr in mctx.root.bindings or attr in self.star_names(mctx.root, None):
            return []
        # not a module-level name (e.g. a submodule): use the normal lookup
        return self.get_attr_multi(Val('module', ctx=mctx), attr)

    # -- modules ----------------------------------------------------------
    def load_ctx(self, path):
        path = os.path.abspath(path)
        if path in self.ctx_cache:
            return self.ctx_cache[path]
        self.ctx_cache[path] = None
        try:
            with open(path, 'rb') as f:
                text = f.read().decode('utf-8', errors='replace')
        except OSError:
            return None
        lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
        tree = parse_tolerant(lines)
        ctx = ModuleCtx(path, tree, lines)
        self.ctx_cache[path] = ctx
        return ctx

    # -- stubs ------------------------------------------------------------
    def _stubs_dir_candidates(self, parts):
        if not self.root or not parts:
            return []
        sd = os.path.join(self.root, 'stubs')
        return [os.path.join(sd, *parts) + '.pyi', os.path.join(sd, *(parts + ['__init__.pyi']))]

    def stub_path_for(self, path):
        if not path or not path.endswith('.py'):
            return None
        cand = path[:-3] + '.pyi'
        if os.path.isfile(cand):
            return cand
        if self.root:
            try:
                rel = os.path.relpath(path, self.root)
            except ValueError:
                rel = os.path.basename(path)
            if rel.startswith('..'):
                rel = os.path.basename(path)
            parts = [p for p in rel[:-3].replace(os.sep, '/').split('/') if p]
            if parts and parts[-1] == '__init__':
                parts = parts[:-1]
            if parts and parts[0] == 'stubs':
                return None
            for c in self._stubs_dir_candidates(parts):
                if os.path.isfile(c):
                    return c
        return None

    def stub_ctx(self, ctx):
        if ctx is None or not ctx.path or not ctx.path.endswith('.py'):
            return None
        cache = self.__dict__.setdefault('_stub_cache', {})
        if ctx.path in cache:
            return cache[ctx.path]
        cache[ctx.path] = None
        sp = self.stub_path_for(ctx.path)
        sc = self.load_ctx(sp) if sp else None
        if sc is not None:
            self.__dict__.setdefault('_stub_origin', {})[sc.path] = ctx
        cache[ctx.path] = sc
        return sc

    def stub_only_module(self, dotted, bases):
        parts = dotted.split('.')
        cands = []
        for base in bases:
            cands.append(os.path.join(base, *parts) + '.pyi')
            cands.append(os.path.join(base, *(parts + ['__init__.pyi'])))
        cands.extend(self._stubs_dir_candidates(parts))
        for c in cands:
            if os.path.isfile(c):
                ctx = self.load_ctx(c)
                if ctx is not None:
                    return Val('module', ctx=ctx, name=parts[-1])
        return None

    @staticmethod
    def _scope_path(scope):
        parts = []
        s = scope
        while s is not None and s.kind != 'module':
            parts.append((s.kind, getattr(s.node, 'name', None)))
            s = s.parent
        return list(reversed(parts))

    @staticmethod
    def _find_scope(ctx, path):
        s = ctx.root
        for kind, name in path:
            if name is None:
                return None
            nxt = None
            for b in s.bindings.get(name, []):
                if b.kind in ('def', 'class'):
                    sc = ctx.scopes.get(b.node)
                    if sc is not None and sc.kind == kind:
                        nxt = sc
            if nxt is None:
                return None
            s = nxt
        return s

    def stub_scope(self, scope):
        if scope is None:
            return None
        sc = self.stub_ctx(scope.ctx)
        if sc is None:
            return None
        return self._find_scope(sc, self._scope_path(scope))

    def stub_funcs(self, fscope):
        """Stub function scopes (all overloads) corresponding to a function scope."""
        if fscope is None or fscope.kind != 'function' or \
                not isinstance(fscope.node, FUNC_NODES):
            return []
        sc = self.stub_ctx(fscope.ctx)
        if sc is None:
            return []
        parent = self._find_scope(sc, self._scope_path(fscope)[:-1])
        if parent is None:
            return []
        res = [sc.scopes.get(b.node) for b in parent.bindings.get(fscope.node.name, [])
               if b.kind == 'def']
        res = [r for r in res if r is not None]
        ovs = [r for r in res if _is_overload(r.node)]
        return ovs or res[-1:]

    def py_overloads(self, fscope):
        """@overload-decorated siblings of a function defined in source."""
        if fscope is None or fscope.parent is None or not isinstance(fscope.node, FUNC_NODES):
            return []
        res = []
        for b in fscope.parent.bindings.get(fscope.node.name, []):
            if b.kind == 'def' and _is_overload(b.node):
                sc = fscope.ctx.scopes.get(b.node)
                if sc is not None:
                    res.append(sc)
        return res

    def unstub(self, v):
        """Map a value defined in a stub back to its runtime-source counterpart."""
        if v is None:
            return v
        if v.kind == 'instance' and v.cls is not None and v.cls.obj is None:
            c = self.unstub(v.cls)
            return v if c is v.cls else Val('instance', cls=c)
        if v.kind in ('class', 'function') and v.obj is None and v.node is not None and \
                v.scope is not None and isinstance(v.node, SCOPE_NODES):
            origin = self.__dict__.get('_stub_origin', {}).get(v.scope.ctx.path)
            if origin is not None:
                sc = self._find_scope(origin, self._scope_path(v.scope))
                if sc is not None:
                    return Val(v.kind, node=sc.node, scope=sc)
        return v

    def _stub_binding(self, b):
        if b.kind in ('def', 'class', 'import', 'importfrom', 'param'):
            return None
        scope = b.scope.parent if b.data.get('selfattr') else b.scope
        if scope is None or scope.kind == 'function':
            return None
        ss = self.stub_scope(scope)
        if ss is None:
            return None
        cands = [x for x in ss.bindings.get(b.name, [])
                 if x.kind in ('annassign', 'assign', 'def', 'class')]
        return cands[-1] if cands else None

    def _stub_names(self, scope, public_only):
        """Names defined only in the stub of scope (name -> Src)."""
        ss = self.stub_scope(scope)
        if ss is None:
            return {}
        res = {}
        for n, bl in ss.bindings.items():
            if public_only and n.startswith('_'):
                continue
            b = bl[-1]
            if b.kind in ('import', 'importfrom'):
                al = b.data.get('alias')
                if al is None or al.asname != al.name.split('.')[-1]:
                    continue
            res[n] = Src(binding=b)
        return res

    def _local_module_path(self, base_dir, name):
        cand = os.path.join(base_dir, name + '.py')
        if os.path.isfile(cand):
            return cand
        cand = os.path.join(base_dir, name, '__init__.py')
        if os.path.isfile(cand):
            return cand
        if os.path.isdir(os.path.join(base_dir, name)) and name.isidentifier():
            return os.path.join(base_dir, name, '__init__.py')  # namespace pkg
        return None

    def local_module_val(self, path):
        if not os.path.isfile(path):
            # namespace package: empty module
            return Val('module', name=os.path.basename(os.path.dirname(path)),
                       ctx=None, node=path)
        ctx = self.load_ctx(path)
        if ctx is None:
            return None
        return Val('module', ctx=ctx, name=os.path.splitext(os.path.basename(path))[0])

    def resolve_local(self, base_dir, dotted):
        parts = dotted.split('.')
        cur_dir = base_dir
        val = None
        for p in parts:
            path = self._local_module_path(cur_dir, p)
            if path is None:
                return None
            val = self.local_module_val(path)
            cur_dir = os.path.dirname(path)
        return val

    def import_real(self, dotted):
        if not dotted or not _is_stdlib(dotted.split('.')[0]):
            return None
        try:
            with _silenced():
                mod = importlib.import_module(dotted)
        except BaseException:
            return None
        return Val('module', obj=mod)

    def resolve_module(self, dotted, ctx):
        if not dotted:
            return None
        bases = []
        if self.root:
            bases.append(self.root)
        base = ctx.dir if ctx else os.getcwd()
        if base not in bases:
            bases.append(base)
        top = dotted.split('.')[0]
        ns_only = True
        for base in bases:
            if self._local_module_path(base, top) is not None and \
                    os.path.isfile(self._local_module_path(base, top)):
                ns_only = False
        if ns_only and _is_stdlib(top):
            # a plain directory (namespace portion) never shadows a regular
            # stdlib module/package found later on the search path
            real = self.import_real(dotted)
            if real is not None:
                return real
        for base in bases:
            v = self.resolve_local(base, dotted)
            if v is not None:
                if ctx is not None and v.ctx is ctx:
                    # a module importing "itself" by a stdlib name: prefer stdlib
                    real = self.import_real(dotted)
                    if real is not None:
                        return real
                return v
        real = self.import_real(dotted)
        if real is not None:
            return real
        return self.stub_only_module(dotted, bases)

    def resolve_from_module(self, module, level, ctx):
        if level:
            base = ctx.dir if ctx else os.getcwd()
            for _ in range(level - 1):
                base = os.path.dirname(base)
            if self.root and not _within(base, self.root):
                return None
            if module:
                return self.resolve_local(base, module)
            init = os.path.join(base, '__init__.py')
            if os.path.isfile(init):
                return self.local_module_val(init)
            return Val('module', name=os.path.basename(base), node=init)
        return self.resolve_module(module, ctx)

    # -- scope lookup -----------------------------------------------------
    def star_names(self, scope, maxline):
        """name -> (line, Src) for star imports visible in scope."""
        res = {}
        for line, st in scope.stars:
            if maxline is not None and line > maxline:
                continue
            key = ('star', id(st))
            if key in self.listing:
                continue
            self.listing.add(key)
            try:
                mv = self.resolve_from_module(st.module, st.level or 0, scope.ctx)
                if mv is None:
                    continue
                attrs = self.module_exports(mv)
                limit = self.partial_limit(scope, mv.ctx) if mv.ctx is not None else None
                if limit is not None:
                    # partially initialised module: only names bound so far
                    part = {}
                    for n in attrs:
                        s2 = self.get_in_scope(mv.ctx.root, n, limit)
                        if s2 is not None:
                            part[n] = s2
                    attrs = part
            finally:
                self.listing.discard(key)
            for n, src in attrs.items():
                res[n] = (line, src)
        return res

    def module_exports(self, mv):
        """Public names of a module: ``__all__`` if defined, else non-underscore names."""
        allnames = None
        if mv.ctx is not None:
            allnames = module_all(mv.ctx)
        elif mv.obj is not None:
            a = getattr(mv.obj, '__all__', None)
            if isinstance(a, (list, tuple)):
                allnames = [x for x in a if isinstance(x, str)]
        if allnames is None:
            return self.list_attrs(mv, public_only=True)
        full = self.list_attrs(mv, public_only=False)
        res = {}
        for n in allnames:
            if n in full:
                res[n] = full[n]
            elif mv.ctx is not None and mv.ctx.is_package:
                path = self._local_module_path(mv.ctx.dir, n)
                if path is not None:
                    res[n] = Src(thunk=lambda p=path: self.local_module_val(p))
        return res

    def scope_names(self, scope, maxline):
        res = {}
        for name, bl in scope.bindings.items():
            cands = [b for b in bl if (maxline is None or b.line <= maxline)]
            if cands:
                b = cands[-1]
                res[name] = (b.line, Src(binding=b))
        if scope.stars:
            for n, (line, src) in self.star_names(scope, maxline).items():
                if n not in res or res[n][0] < line:
                    res[n] = (line, src)
        return res

    def get_in_scope(self, scope, name, maxline):
        best = None
        bl = scope.bindings.get(name)
        if bl:
            cands = [b for b in bl if (maxline is None or b.line <= maxline)
                     and id(b) not in self.in_progress]
            if cands:
                best = (cands[-1].line, Src(binding=cands[-1]))
        if scope.stars:
            sn = self.star_names(scope, maxline)
            if name in sn and (best is None or sn[name][0] > best[0]):
                best = sn[name]
        return best[1] if best else None

    def lookup(self, name, scope, line):
        s = scope
        first = True
        while s is not None:
            if first or s.kind != 'class':
                if s.kind == 'function' and not first:
                    src = self.get_in_scope(s, name, None)
                else:
                    src = self.get_in_scope(s, name, line)
                    if src is None:
                        src = self.get_in_scope(s, name, None)
                if src is not None:
                    return src
            first = False
            s = s.parent
        if hasattr(builtins, name) and name not in KEYWORD_SET:
            obj = getattr(builtins, name)
            return Src(thunk=lambda: from_obj(obj))
        if name in ('None', 'True', 'False'):
            obj = {'None': None, 'True': True, 'False': False}[name]
            return Src(thunk=lambda: from_obj(obj))
        return None

    # -- flow sensitivity -------------------------------------------------
    def _block_children(self, st):
        """Yield (branch_key, stmts, start, end) for compound statements."""
        if isinstance(st, ast.If):
            yield ('body', st.body)
            if st.orelse:
                yield ('orelse', st.orelse)
        elif isinstance(st, (ast.For, ast.AsyncFor, ast.While)):
            yield ('loop', st.body)
            if st.orelse:
                yield ('loopelse', st.orelse)
        elif isinstance(st, ast.Try) or type(st).__name__ == 'TryStar':
            yield ('try', st.body)
            for i, h in enumerate(st.handlers):
                yield ('h%d' % i, [h])
            if st.orelse:
                yield ('tryelse', st.orelse)
            if st.finalbody:
                yield (None, st.finalbody)
        elif isinstance(st, ast.ExceptHandler):
            yield (None, st.body)
        elif isinstance(st, (ast.With, ast.AsyncWith)):
            yield (None, st.body)
        elif type(st).__name__ == 'Match':
            for i, c in enumerate(st.cases):
                yield ('case%d' % i, c.body)

    def path_at(self, scope, pos):
        if pos is None:
            return ()
        node = scope.node
        stmts = node.body if hasattr(node, 'body') else []
        path = []
        while stmts:
            found = None
            for st in stmts:
                if _startpos(st) <= pos <= _endpos(st):
                    found = st
                    break
            if found is None or isinstance(found, SCOPE_NODES):
                break
            nxt = None
            blocks = list(self._block_children(found))
            for key, blk in reversed(blocks):
                if not blk:
                    continue
                first = blk[0]
                start = (first.lineno, 0) if not isinstance(first, ast.ExceptHandler) \
                    else _startpos(first)
                if pos >= start:
                    nxt = (key, blk)
                    break
            if nxt is None:
                break
            if nxt[0] is not None:
                path.append((found, nxt[0]))
            stmts = nxt[1]
        return tuple(path)

    def _bpath(self, b):
        p = b.data.get('_path')
        if p is None:
            if b.kind == 'param':
                p = ()
            else:
                n = b.node
                p = self.path_at(b.scope, _startpos(n)) if hasattr(n, 'lineno') else ()
            b.data['_path'] = p
        return p

    @staticmethod
    def _is_prefix(a, b):
        if len(a) > len(b):
            return False
        return all(x[0] is y[0] and x[1] == y[1] for x, y in zip(a, b))

    @staticmethod
    def _exclusive(a, b):
        for x, y in zip(a, b):
            if x[0] is not y[0]:
                return False
            if x[1] != y[1]:
                node = x[0]
                if isinstance(node, ast.If) or type(node).__name__ == 'Match':
                    return True
                if isinstance(node, ast.Try) or type(node).__name__ == 'TryStar':
                    return 'try' not in (x[1], y[1])
                return False
        return False

    def reaching(self, scope, name, pos):
        """Bindings of `name` in `scope` that may reach position `pos`."""
        bl = scope.bindings.get(name) or []
        cands = [b for b in bl if id(b) not in self.in_progress and
                 (pos is None or b.data.get('vis', (b.line, 0)) <= pos)]
        cands.sort(key=lambda b: b.data.get('vis', (b.line, 0)))
        cur = self.path_at(scope, pos)
        live = []
        for b in cands:
            bp = self._bpath(b)
            if self._exclusive(bp, cur):
                continue
            if self._is_prefix(bp, cur):
                live = [b]
            else:
                live = [a for a in live if not self._is_prefix(bp, self._bpath(a))]
                live.append(b)
        if pos is not None:
            # loop back-edges: bindings later in an enclosing loop body reach
            # the cursor on the next iteration unless killed in between
            for node, key in cur:
                if key != 'loop':
                    continue
                lstart = _startpos(node)
                if any(b.data.get('vis', (b.line, 0)) >= lstart and
                       self._is_prefix(self._bpath(b), cur) for b in live):
                    continue
                for b in bl:
                    vis = b.data.get('vis', (b.line, 0))
                    if vis > pos and lstart <= vis <= _endpos(node) and \
                            id(b) not in self.in_progress and b not in live:
                        live.append(b)
        res = [Src(binding=b) for b in live]
        if scope.kind == 'module':
            for b in scope.global_extra.get(name, []):
                if id(b) not in self.in_progress:
                    res.append(Src(binding=b))
        if scope.stars:
            maxline = None if pos is None else pos[0]
            sn = self.star_names(scope, maxline)
            if name in sn:
                sline, ssrc = sn[name]
                if not live or max(b.line for b in live) < sline:
                    res = [ssrc]
        return res

    def lookup_multi(self, name, scope, pos):
        """Return (list of Src, scope found in)."""
        s = scope
        first = True
        while s is not None:
            if first or s.kind != 'class':
                if first:
                    srcs = self.reaching(s, name, pos)
                    if not srcs:
                        srcs = self.reaching(s, name, None)
                else:
                    srcs = self.reaching(s, name, None)
                if srcs:
                    return srcs
            first = False
            s = s.parent
        if name in ('None', 'True', 'False'):
            obj = {'None': None, 'True': True, 'False': False}[name]
            return [Src(thunk=lambda: from_obj(obj))]
        if hasattr(builtins, name) and name not in KEYWORD_SET:
            obj = getattr(builtins, name)
            return [Src(thunk=lambda: from_obj(obj), )]
        return []

    def _narrow_tests(self, test, name, positive):
        """Yield ('isinstance', classes_expr, positive) / ('none', None, positive)."""
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            for t in self._narrow_tests(test.operand, name, not positive):
                yield t
            return
        if isinstance(test, ast.BoolOp):
            if (isinstance(test.op, ast.And) and positive) or \
                    (isinstance(test.op, ast.Or) and not positive):
                for v in test.values:
                    for t in self._narrow_tests(v, name, positive):
                        yield t
            return
        if isinstance(test, ast.Call) and isinstance(test.func, ast.Name) and \
                test.func.id == 'isinstance' and len(test.args) == 2 and \
                _dotted(test.args[0]) == name:
            yield ('isinstance', test.args[1], positive)
            return
        if isinstance(test, ast.Compare) and len(test.ops) == 1:
            l, r = test.left, test.comparators[0]
            op = test.ops[0]
            isnone = lambda n: isinstance(n, ast.Constant) and n.value is None
            isname = lambda n: _dotted(n.target if isinstance(n, ast.NamedExpr) else n) == name
            if (isname(l) and isnone(r)) or (isnone(l) and isname(r)):
                if isinstance(op, (ast.Is, ast.Eq)):
                    yield ('none', None, positive)
                elif isinstance(op, (ast.IsNot, ast.NotEq)):
                    yield ('none', None, not positive)
            return
        if isinstance(test, ast.Name) and test.id == name and not positive:
            # `if not x:` -> nothing certain; `else` of `if x:` may be None
            return

    @staticmethod
    def _terminates(stmts):
        if not stmts:
            return False
        last = stmts[-1]
        if isinstance(last, (ast.Return, ast.Raise, ast.Continue, ast.Break)):
            return True
        if isinstance(last, ast.Expr) and isinstance(last.value, ast.Call):
            f = last.value.func
            fname = f.id if isinstance(f, ast.Name) else (
                f.attr if isinstance(f, ast.Attribute) else None)
            if fname in ('exit', '_exit', 'abort'):
                return True
        if isinstance(last, ast.If):
            return Engine._terminates(last.body) and Engine._terminates(last.orelse)
        return False

    def _expr_conditions(self, root, pos, out):
        """Conditions from `and`/`or`/ternary expressions enclosing pos."""
        stack = [root]
        while stack:
            n = stack.pop()
            if isinstance(n, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef,
                              ast.ClassDef)) and n is not root:
                continue
            if isinstance(n, ast.expr) and hasattr(n, 'lineno'):
                if not (_startpos(n) <= pos <= _endpos(n)):
                    continue
                if isinstance(n, ast.BoolOp):
                    for v in n.values:
                        if _startpos(v) <= pos <= _endpos(v):
                            break
                        out.append((v, isinstance(n.op, ast.And), n))
                elif isinstance(n, (ast.ListComp, ast.SetComp, ast.GeneratorExp,
                                    ast.DictComp)):
                    heads = [n.key, n.value] if isinstance(n, ast.DictComp) else [n.elt]
                    in_head = any(_startpos(h) <= pos <= _endpos(h) for h in heads)
                    for g in n.generators:
                        for cond in g.ifs:
                            if in_head or _endpos(cond) < pos:
                                out.append((cond, True, cond))
                elif isinstance(n, ast.IfExp):
                    if _startpos(n.body) <= pos <= _endpos(n.body):
                        out.append((n.test, True, n))
                    elif _startpos(n.orelse) <= pos <= _endpos(n.orelse):
                        out.append((n.test, False, n))
            if isinstance(n, ast.stmt) and n is not root:
                continue
            stack.extend(ast.iter_child_nodes(n))

    def _conditions(self, scope, pos):
        """List of (test_expr, positive, anchor_node), outermost first."""
        out = []
        node = scope.node
        stmts = node.body if hasattr(node, 'body') else []
        while stmts:
            found = None
            for st in stmts:
                if _startpos(st) <= pos <= _endpos(st):
                    found = st
                    break
                if _endpos(st) < pos and isinstance(st, ast.Assert):
                    out.append((st.test, True, st))
                if _endpos(st) < pos and isinstance(st, ast.If):
                    be = self._terminates(st.body)
                    ee = self._terminates(st.orelse)
                    if be and not ee:
                        out.append((st.test, False, st))
                    elif ee and not be:
                        out.append((st.test, True, st))
            if found is None or isinstance(found, SCOPE_NODES):
                break
            nxt = None
            for key, blk in reversed(list(self._block_children(found))):
                if not blk:
                    continue
                first = blk[0]
                start = (first.lineno, 0) if not isinstance(first, ast.ExceptHandler) \
                    else _startpos(first)
                if pos >= start:
                    nxt = (key, blk)
                    break
            if nxt is None:
                # cursor in the header of a compound statement or a simple stmt
                self._expr_conditions(found, pos, out)
                break
            if isinstance(found, ast.If):
                out.append((found.test, nxt[0] == 'body', found))
            elif isinstance(found, ast.While) and nxt[0] == 'loop':
                out.append((found.test, True, found))
            stmts = nxt[1]
        return out

    def narrow(self, name, scope, pos, vals, srcs):
        if pos is None or scope is None:
            return vals
        try:
            conds = self._conditions(scope, pos)
        except Exception:
            return vals
        bpos = [s.binding.data.get('vis', (s.binding.line, 0)) for s in srcs
                if s.binding is not None and s.binding.scope is scope
                and s.binding.kind != 'param']
        for test, positive, anchor in conds:
            # skip if the name is rebound after the condition starts
            if any(_startpos(anchor) < bp < pos and not bp <= _endpos(test)
                   for bp in bpos):
                continue
            for kind, expr, pos_ in self._narrow_tests(test, name, positive):
                if kind == 'isinstance':
                    exprs = expr.elts if isinstance(expr, ast.Tuple) else [expr]
                    classes = []
                    for e in exprs:
                        for c in self.infer_multi(e, scope.parent if scope.kind == 'class'
                                                  else scope, _startpos(anchor)):
                            if c.kind == 'class':
                                classes.append(c)
                    if not classes:
                        continue
                    ckeys = set(_vkey(c) for c in classes)
                    if pos_:
                        vals = [instance_of(c) for c in classes]
                    else:
                        rest = [v for v in vals if not (v.kind == 'instance' and
                                                        _vkey(v.cls) in ckeys)]
                        vals = rest
                elif kind == 'none':
                    if pos_:
                        vals = [from_obj(None)]
                    else:
                        vals = [v for v in vals if not (v.kind == 'instance' and
                                                        v.cls.obj is type(None))]
        return _dedup(vals)

    def narrow_attr(self, dn, scope, pos, vals):
        if pos is None or scope is None:
            return vals
        try:
            conds = self._conditions(scope, pos)
        except Exception:
            return vals
        if not conds:
            return vals
        root = dn.split('.')[0]
        cache = self.__dict__.setdefault('_assign_cache', {})
        tlist = cache.get(id(scope.node))
        if tlist is None:
            tlist = []
            for n in ast.walk(scope.node):
                tgts = []
                if isinstance(n, ast.Assign):
                    tgts = n.targets
                elif isinstance(n, (ast.AugAssign, ast.AnnAssign)):
                    tgts = [n.target]
                elif isinstance(n, (ast.For, ast.AsyncFor)):
                    tgts = [n.target]
                elif isinstance(n, ast.NamedExpr):
                    tgts = [n.target]
                for t in tgts:
                    for sub in ast.walk(t):
                        d = _dotted(sub)
                        if d is not None:
                            tlist.append((d, _startpos(n)))
            cache[id(scope.node)] = tlist
        assigned = [ap for d, ap in tlist
                    if d == root or dn == d or dn.startswith(d + '.')]
        for test, positive, anchor in conds:
            a0 = _startpos(anchor)
            if any(a0 < ap < pos for ap in assigned):
                continue
            for kind, expr, pos_ in self._narrow_tests(test, dn, positive):
                if kind == 'none':
                    if pos_:
                        vals = [from_obj(None)]
                    else:
                        vals = [v for v in vals if not (v.kind == 'instance' and
                                                        v.cls.obj is type(None))]
                elif kind == 'isinstance' and pos_:
                    exprs = expr.elts if isinstance(expr, ast.Tuple) else [expr]
                    classes = []
                    for e in exprs:
                        for c in self.infer_multi(e, scope.parent if scope.kind == 'class'
                                                  else scope, a0):
                            if c.kind == 'class':
                                classes.append(c)
                    if classes:
                        vals = [instance_of(c) for c in classes]
        return _dedup(vals)

    # -- sources ----------------------------------------------------------
    def infer_src_multi(self, src):
        if src is None:
            return []
        if src.binding is not None:
            res = list(self.infer_binding(src.binding))
            if src.alts:
                for alt in src.alts:
                    res.extend(self.infer_binding(alt.binding))
                res = _dedup(res)
            return res
        try:
            v = src.thunk()
        except Exception:
            return []
        return [v] if v is not None else []

    def infer_src(self, src):
        r = self.infer_src_multi(src)
        return r[0] if r else None

    def describe_src(self, src, name):
        b = src.binding
        if b is not None:
            if b.kind == 'param':
                return 'param', 'param %s' % name
            if b.kind == 'import':
                return 'module', 'module %s' % name
            if b.kind == 'def':
                return 'function', 'def %s(...)' % name
            if b.kind == 'class':
                return 'class', 'class %s' % name
        try:
            v = self.infer_src(src)
        except RecursionError:
            v = None
        return describe_val(v, name)

    # -- inference --------------------------------------------------------
    def infer_binding(self, b):
        key = id(b)
        if key in self.in_progress or self.depth > MAX_DEPTH:
            return []
        self.in_progress.add(key)
        self.depth += 1
        try:
            return _dedup(self._infer_binding(b))
        except RecursionError:
            return []
        finally:
            self.depth -= 1
            self.in_progress.discard(key)

    def _infer_binding(self, b):
        k = b.kind
        scope = b.scope
        ctx = scope.ctx
        pos = _startpos(b.node) if hasattr(b.node, 'lineno') else (b.line, 0)
        sb = self._stub_binding(b)
        if sb is not None:
            if sb.kind == 'annassign' and sb.data.get('annotation') is not None:
                r = self.infer_annotation_multi(sb.data['annotation'], sb.scope, sb.line)
            else:
                r = [self.unstub(x) for x in self.infer_binding(sb)]
            if r:
                return r
        if k == 'def':
            return [Val('function', node=b.node, scope=ctx.scopes.get(b.node))]
        if k == 'class':
            return [Val('class', node=b.node, scope=ctx.scopes.get(b.node))]
        if k == 'import':
            modname = b.data.get('modname')
            if b.data.get('full'):
                v = self.resolve_module(modname, ctx)
            else:
                fullname = b.data.get('fullname') or modname
                v = self.resolve_module(modname, ctx)
                if fullname != modname and v is not None and v.obj is not None:
                    self.import_real(fullname)
            if v is None:
                return []
            return [v]
        if k == 'importfrom':
            mv = self.resolve_from_module(b.data['module'], b.data['level'], ctx)
            if mv is None:
                return []
            attr = b.data['attr']
            if scope.kind not in ('module', 'class') or not ctx.path:
                return self.get_attr_multi(mv, attr)
            limit = self.partial_limit(scope, mv.ctx)
            if limit is not None:
                return self.partial_attr(mv.ctx, attr, limit)
            return self.get_attr_multi(mv, attr)
        if k == 'assign':
            val = b.data.get('value')
            if val is None:
                return []
            if isinstance(b.node, ast.NamedExpr):
                pos = _startpos(val)
            return self.infer_multi(val, scope, pos)
        if k == 'annassign':
            v = []
            if b.data.get('value') is not None:
                v = self.infer_multi(b.data['value'], scope, pos)
            if b.data.get('annotation') is not None:
                ann = self.infer_annotation_multi(b.data['annotation'], scope, pos)
                v = _dedup(v + ann) if v else ann
            return v
        if k == 'for' and isinstance(b.node, (ast.For, ast.AsyncFor)) and \
                isinstance(b.node.target, ast.Name):
            it = b.node.iter
            if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and \
                    it.func.id == 'range':
                return [self._builtin_instance(int)]
            res = []
            for v in self.infer_multi(it, scope, pos):
                res.extend(self.iter_elems(v))
            return res
        if k == 'with' and isinstance(b.node, (ast.With, ast.AsyncWith)):
            for item in b.node.items:
                if isinstance(item.optional_vars, ast.Name) and item.optional_vars.id == b.name:
                    res = []
                    for v in self.infer_multi(item.context_expr, scope, pos):
                        if v.kind == 'instance' and v.cls is not None and v.cls.node is not None:
                            ent = self.get_attr_multi(v, '__enter__')
                            if ent and ent[0].kind == 'function' and ent[0].node is not None:
                                bound = self.infer_return(ent[0])
                                res.extend(bound)
                                continue
                        res.append(v)
                    return res
            return []
        if k == 'except':
            t = b.data.get('type')
            if t is None:
                return []
            elts = t.elts if isinstance(t, ast.Tuple) else [t]
            res = []
            for e in elts:
                for c in self.infer_multi(e, scope, pos):
                    if c.kind == 'class':
                        res.append(instance_of(c))
            return res
        if k == 'param':
            if self.param_over:
                ov = self.param_over[-1].get((id(b.node), b.name))
                if ov:
                    return list(ov)
            v = self.infer_param(b)
            if isinstance(v, list):
                return v
            return [v] if v is not None else []
        return []

    def infer_param(self, b):
        fn = b.node
        fscope = b.scope
        star = b.data.get('star')
        if star == 'tuple':
            return Val('instance', cls=Val('class', obj=tuple))
        if star == 'dict':
            return Val('instance', cls=Val('class', obj=dict))
        parent = fscope.parent
        if b.data.get('index') == 0 and parent is not None and parent.kind == 'class':
            decos = [d.id if isinstance(d, ast.Name) else
                     (d.attr if isinstance(d, ast.Attribute) else None)
                     for d in fn.decorator_list]
            cls_val = Val('class', node=parent.node, scope=parent)
            if 'staticmethod' not in decos:
                if 'classmethod' in decos or fn.name in ('__new__', '__init_subclass__',
                                                          '__class_getitem__'):
                    return cls_val
                return Val('instance', cls=cls_val)
        outer = fscope.parent
        sres = []
        for s in self.stub_funcs(fscope):
            for sb in s.bindings.get(b.name, []):
                if sb.kind == 'param' and sb.data.get('annotation') is not None:
                    sres.extend(self.infer_annotation_multi(sb.data['annotation'], s.parent,
                                                            s.node.lineno))
        if sres:
            return _dedup(sres)
        if b.data.get('annotation') is not None:
            v = self.infer_annotation_multi(b.data['annotation'], outer, fn.lineno)
            if v:
                return v
        res = []
        d = b.data.get('default')
        if d is not None:
            res.extend(self.infer_multi(d, outer, fn.lineno))
        if b.data.get('index', -1) >= 0 or d is not None:
            res.extend(self._callsite_param(b))
        return _dedup(res) if res else None

    def _callsite_param(self, b):
        """Infer a parameter from call sites of its function in the same module."""
        fn = b.node
        if isinstance(fn, ast.Lambda):
            return []
        key = ('callsite', id(fn), b.name)
        if key in self.in_progress or self.depth > MAX_DEPTH // 2:
            return []
        fscope = b.scope
        ctx = fscope.ctx
        parent = fscope.parent
        a = fn.args
        positional = [x.arg for x in list(getattr(a, 'posonlyargs', [])) + list(a.args)]
        is_method = parent is not None and parent.kind == 'class'
        if is_method:
            decos = [d.id if isinstance(d, ast.Name) else
                     (d.attr if isinstance(d, ast.Attribute) else None)
                     for d in fn.decorator_list]
            if 'staticmethod' not in decos and positional:
                positional = positional[1:]
        idx = positional.index(b.name) if b.name in positional else -1
        ccache = self.__dict__.setdefault('_call_cache', {})
        byname = ccache.get(id(ctx))
        if byname is None:
            byname = {}
            stack = [(ctx.tree, ctx.root)]
            while stack:
                n, sc = stack.pop()
                sc = ctx.scopes.get(n, sc)
                if isinstance(n, ast.Call):
                    f = n.func
                    fname = f.id if isinstance(f, ast.Name) else (
                        f.attr if isinstance(f, ast.Attribute) else None)
                    if fname is not None:
                        byname.setdefault(fname, []).append(
                            (n, sc, isinstance(f, ast.Name)))
                for c in ast.iter_child_nodes(n):
                    stack.append((c, sc))
            for lst in byname.values():
                lst.sort(key=lambda t: _startpos(t[0]))
            ccache[id(ctx)] = byname
        calls = [(n, sc) for n, sc, _ in byname.get(fn.name, [])]
        if is_method and fn.name == '__init__':
            calls += [(n, sc) for n, sc, isname in byname.get(parent.node.name, []) if isname]
        if not calls or len(calls) > 50:
            return []
        self.in_progress.add(key)
        res = []
        try:
            for call, sc in calls:
                expr = None
                for kw in call.keywords:
                    if kw.arg == b.name:
                        expr = kw.value
                if expr is None and idx >= 0 and idx < len(call.args):
                    if any(isinstance(x, ast.Starred) for x in call.args[:idx + 1]):
                        continue
                    expr = call.args[idx]
                if expr is None:
                    continue
                pos = _startpos(call)
                ok = False
                for fv in self.infer_multi(call.func, sc, pos):
                    if fv.node is fn:
                        ok = True
                    elif fv.kind == 'class' and fv.scope is parent:
                        ok = True
                if ok:
                    res.extend(self.infer_multi(expr, sc, pos))
        finally:
            self.in_progress.discard(key)
        return res

    def infer_annotation(self, ann, scope, line):
        r = self.infer_annotation_multi(ann, scope, line)
        return r[0] if r else None

    def infer_annotation_multi(self, ann, scope, line, depth=0):
        if ann is None or depth > 10:
            return []
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value, mode='eval').body
            except SyntaxError:
                return []
        if isinstance(ann, ast.Constant) and ann.value is None:
            return [from_obj(None)]
        if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
            return _dedup(self.infer_annotation_multi(ann.left, scope, line, depth + 1) +
                          self.infer_annotation_multi(ann.right, scope, line, depth + 1))
        if isinstance(ann, ast.Subscript):
            head = ann.value
            hname = head.attr if isinstance(head, ast.Attribute) else \
                (head.id if isinstance(head, ast.Name) else None)
            sl = ann.slice
            if isinstance(sl, ast.Index):  # py<3.9 compat
                sl = sl.value
            if hname in ('Optional', 'Union'):
                elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
                res = []
                for e in elts:
                    res.extend(self.infer_annotation_multi(e, scope, line, depth + 1))
                if hname == 'Optional':
                    res.append(from_obj(None))
                return _dedup(res)
            if hname in ('Annotated', 'Final', 'ClassVar'):
                first = sl.elts[0] if isinstance(sl, ast.Tuple) and sl.elts else sl
                return self.infer_annotation_multi(first, scope, line, depth + 1)
            base = self.infer_annotation_multi(head, scope, line, depth + 1)
            args = list(sl.elts) if isinstance(sl, ast.Tuple) else [sl]
            return [self._parametrize(v, args, scope, line, depth) for v in base]
        res = []
        for v in self.infer_multi(ann, scope, line):
            if v.kind == 'class':
                res.append(instance_of(self.unstub(v)))
            elif v.kind == 'instance' and v.has_sample:
                # typing aliases such as typing.List -> list
                origin = getattr(v.sample, '__origin__', None)
                if inspect.isclass(origin):
                    res.append(instance_of(Val('class', obj=origin)))
        return res

    def _parametrize(self, v, args, scope, line, depth):
        """Attach element types of a subscripted generic annotation
        (list[int], Dict[str, int], tuple[int, str], ...) to instance v."""
        if v is None or v.kind != 'instance' or v.cls is None or not args:
            return v
        typ = v.cls.obj
        if not inspect.isclass(typ):
            return v

        def th(a):
            return lambda: self.infer_annotation_multi(a, scope, line, depth + 1)
        try:
            is_map = issubclass(typ, collections.abc.Mapping)
            is_iter = issubclass(typ, collections.abc.Iterable)
        except TypeError:
            return v
        if typ in (str, bytes, bytearray, range):
            return v
        if is_map:
            if len(args) >= 2:
                return Val('instance', cls=v.cls, keys=th(args[0]), elems=th(args[1]))
            return Val('instance', cls=v.cls, keys=th(args[0]))
        if typ is tuple:
            if len(args) == 2 and isinstance(args[1], ast.Constant) and args[1].value is Ellipsis:
                return Val('instance', cls=v.cls, elems=th(args[0]))
            if len(args) == 1 and isinstance(args[0], ast.Tuple) and not args[0].elts:
                return v
            items = [th(a) for a in args]

            def allth():
                out = []
                for t in items:
                    out.extend(t())
                return _dedup(out)
            return Val('instance', cls=v.cls, elems=allth, items=items)
        if is_iter:
            return Val('instance', cls=v.cls, elems=th(args[0]))
        return v

    def infer(self, node, scope, line):
        r = self.infer_multi(node, scope, line)
        return r[0] if r else None

    def infer_multi(self, node, scope, pos):
        if isinstance(pos, int):
            pos = (pos, 10 ** 9)
        if self.depth > MAX_DEPTH:
            return []
        self.depth += 1
        try:
            return _dedup(self._infer(node, scope, pos))
        except RecursionError:
            return []
        finally:
            self.depth -= 1

    def _expr_thunk(self, e, scope, pos):
        def thunk():
            if isinstance(e, ast.Starred):
                res = []
                for v in self.infer_multi(e.value, scope, pos):
                    res.extend(self.iter_elems(v))
                return res
            return self.infer_multi(e, scope, pos)
        return thunk

    def _exprs_thunk(self, exprs, scope, pos):
        thunks = [self._expr_thunk(e, scope, pos) for e in exprs]

        def thunk():
            res = []
            for t in thunks:
                res.extend(t())
            return _dedup(res)
        return thunk

    def _run_thunk(self, t):
        if t is None:
            return []
        key = ('thunk', id(t))
        if key in self.in_progress or self.depth > MAX_DEPTH:
            return []
        self.in_progress.add(key)
        self.depth += 1
        try:
            return [v for v in t() if v is not None]
        except RecursionError:
            return []
        finally:
            self.depth -= 1
            self.in_progress.discard(key)

    def iter_elems(self, v):
        """Values produced by iterating over v."""
        if v.kind != 'instance' or v.cls is None:
            return []
        if v.cls.obj is dict or v.keys is not None:
            return self._run_thunk(v.keys)
        if v.elems is not None:
            return self._run_thunk(v.elems)
        if v.cls.obj in (str, bytes):
            return [self._builtin_instance(v.cls.obj if v.cls.obj is str else int)]
        if v.cls.obj is range:
            return [self._builtin_instance(int)]
        return []

    def _subscript(self, node, scope, pos):
        sl = node.slice
        if isinstance(sl, ast.Index):  # py<3.9 compat
            sl = sl.value
        res = []
        for base in self.infer_multi(node.value, scope, pos):
            if base.kind != 'instance' or base.cls is None:
                continue
            typ = base.cls.obj
            if isinstance(sl, ast.Slice):
                if typ in (list, tuple, str, bytes):
                    res.append(Val('instance', cls=base.cls, elems=base.elems))
                continue
            if typ is dict:
                res.extend(self._run_thunk(base.elems))
            elif typ is tuple and base.items is not None and \
                    isinstance(sl, ast.Constant) and type(sl.value) is int:
                i = sl.value
                if -len(base.items) <= i < len(base.items):
                    res.extend(self._run_thunk(base.items[i]))
            elif typ in (list, tuple):
                res.extend(self._run_thunk(base.elems))
            elif typ is str:
                res.append(self._builtin_instance(str))
            elif typ is bytes:
                res.append(self._builtin_instance(int))
        return res

    def _container_call(self, node, scope, pos):
        attr = node.func.attr
        bases = self.infer_multi(node.func.value, scope, pos)
        if not bases or not all(b.kind == 'instance' and b.cls is not None and
                                b.cls.obj in (list, dict, set, tuple) for b in bases):
            return False, []
        res = []
        handled = False
        for b in bases:
            typ = b.cls.obj
            if typ is dict and attr in ('get', 'pop', 'setdefault'):
                handled = True
                res.extend(self._run_thunk(b.elems))
                if len(node.args) >= 2:
                    res.extend(self.infer_multi(node.args[1], scope, pos))
                elif attr == 'get':
                    res.append(from_obj(None))
            elif typ is dict and attr in ('values', 'keys'):
                handled = True
                t = b.elems if attr == 'values' else b.keys
                res.append(Val('instance', cls=Val('class', obj=list), elems=t))
            elif typ is dict and attr == 'copy':
                handled = True
                res.append(b)
            elif typ in (list, set) and attr == 'pop':
                handled = True
                res.extend(self._run_thunk(b.elems))
            elif typ in (list, set) and attr == 'copy':
                handled = True
                res.append(b)
        return handled, res

    def _builtin_instance(self, typ):
        return Val('instance', cls=Val('class', obj=typ))

    def _infer(self, node, scope, pos):
        if isinstance(node, ast.Constant):
            return [from_obj(node.value)]
        if isinstance(node, ast.JoinedStr):
            return [self._builtin_instance(str)]
        if isinstance(node, (ast.List, ast.Set, ast.Tuple)):
            typ = list if isinstance(node, ast.List) else (
                set if isinstance(node, ast.Set) else tuple)
            elts = node.elts[:50]
            items = None
            if typ is tuple and not any(isinstance(e, ast.Starred) for e in elts):
                items = [self._expr_thunk(e, scope, pos) for e in elts]
            return [Val('instance', cls=Val('class', obj=typ),
                        elems=self._exprs_thunk(elts, scope, pos), items=items)]
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            typ = list if isinstance(node, ast.ListComp) else (
                set if isinstance(node, ast.SetComp) else None)
            cscope = scope.ctx.scopes.get(node, scope) if scope is not None else scope
            el = self._exprs_thunk([node.elt], cscope, _startpos(node.elt))
            if typ is None:
                return [Val('instance', cls=Val('class', obj=list), elems=el)]
            return [Val('instance', cls=Val('class', obj=typ), elems=el)]
        if isinstance(node, ast.Dict):
            ks = [k for k in node.keys[:50] if k is not None]
            vs = [v for k, v in zip(node.keys[:50], node.values[:50]) if k is not None]
            return [Val('instance', cls=Val('class', obj=dict),
                        elems=self._exprs_thunk(vs, scope, pos),
                        keys=self._exprs_thunk(ks, scope, pos))]
        if isinstance(node, ast.DictComp):
            cscope = scope.ctx.scopes.get(node, scope) if scope is not None else scope
            return [Val('instance', cls=Val('class', obj=dict),
                        elems=self._exprs_thunk([node.value], cscope, _startpos(node.value)),
                        keys=self._exprs_thunk([node.key], cscope, _startpos(node.key)))]
        if isinstance(node, ast.Subscript):
            return self._subscript(node, scope, pos)
        if isinstance(node, ast.Name):
            comp = self._comp_infer(node.id, scope, pos)
            if comp is not None:
                return self.narrow(node.id, scope, pos, comp, [])
            srcs = self.lookup_multi(node.id, scope, pos)
            res = []
            for s in srcs:
                res.extend(self.infer_src_multi(s))
            return self.narrow(node.id, scope, pos, res, srcs)
        if isinstance(node, ast.Attribute):
            res = []
            for base in self.infer_multi(node.value, scope, pos):
                limit = None
                if base.kind == 'module' and base.ctx is not None:
                    limit = self.partial_limit(scope, base.ctx)
                if limit is not None:
                    res.extend(self.partial_attr(base.ctx, node.attr, limit))
                else:
                    res.extend(self.get_attr_multi(base, node.attr))
            dn = _dotted(node)
            if dn is not None and res:
                res = self.narrow_attr(dn, scope, pos, res)
            return res
        if isinstance(node, ast.Call):
            res = []
            if isinstance(node.func, ast.Attribute):
                handled, cres = self._container_call(node, scope, pos)
                if handled:
                    return cres
            for f in self.infer_multi(node.func, scope, pos):
                if f.kind == 'class':
                    if f.obj is type and len(node.args) == 1:
                        for v in self.infer_multi(node.args[0], scope, pos):
                            if v.kind == 'instance':
                                res.append(v.cls)
                        continue
                    res.append(instance_of(f))
                elif f.kind == 'function' and f.node is not None:
                    res.extend(self._call_return(f, node, scope, pos))
            return res
        if isinstance(node, ast.Lambda):
            return [Val('function', node=node, scope=scope)]
        if isinstance(node, ast.BinOp):
            left = self.infer(node.left, scope, pos)
            right = self.infer(node.right, scope, pos)
            if left is not None and right is not None and left.kind == 'instance' \
                    and right.kind == 'instance' and left.cls.obj in (int, bool) \
                    and right.cls.obj in (float, complex):
                return [right]
            if left is not None and left.kind == 'instance' and left.cls.obj is bool \
                    and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult)):
                return [self._builtin_instance(int)]
            if left is not None and left.kind == 'instance' and left.cls.obj is int \
                    and isinstance(node.op, ast.Div):
                return [self._builtin_instance(float)]
            if left is not None and left.kind == 'instance':
                return [Val('instance', cls=left.cls)]
            return []
        if isinstance(node, ast.BoolOp):
            res = []
            for v in node.values:
                res.extend(self.infer_multi(v, scope, pos))
            return res
        if isinstance(node, ast.IfExp):
            res = []
            for branch, positive in ((node.body, True), (node.orelse, False)):
                vals = self.infer_multi(branch, scope, pos)
                dn = _dotted(branch)
                if dn is not None:
                    for kind, _e, pos_ in self._narrow_tests(node.test, dn, positive):
                        if kind != 'none':
                            continue
                        if pos_:
                            vals = [from_obj(None)]
                        else:
                            vals = [v for v in vals if not (
                                v.kind == 'instance' and v.cls is not None and
                                v.cls.obj is type(None))]
                res.extend(vals)
            return res
        if isinstance(node, ast.Compare):
            return [self._builtin_instance(bool)]
        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not):
                return [self._builtin_instance(bool)]
            return [Val('instance', cls=v.cls) for v in self.infer_multi(node.operand, scope, pos)
                    if v.kind == 'instance']
        if isinstance(node, ast.NamedExpr):
            return self.infer_multi(node.value, scope, pos)
        if isinstance(node, ast.Await):
            return []
        return []

    def _comp_infer(self, name, scope, pos):
        """Values of `name` when bound by a comprehension enclosing pos."""
        if scope is None or pos is None or not hasattr(scope.node, 'body') and \
                not isinstance(scope.node, ast.Lambda):
            return None
        cache = self.__dict__.setdefault('_comp_cache', {})
        comps = cache.get(id(scope.node))
        if comps is None:
            comps = []
            root = scope.node
            stack = list(ast.iter_child_nodes(root))
            while stack:
                n = stack.pop()
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef,
                                  ast.ClassDef, ast.Lambda)):
                    continue
                if isinstance(n, (ast.ListComp, ast.SetComp, ast.GeneratorExp,
                                  ast.DictComp)) and hasattr(n, 'lineno'):
                    comps.append(n)
                stack.extend(ast.iter_child_nodes(n))
            cache[id(scope.node)] = comps
        best = None
        for c in comps:
            if not (_startpos(c) <= pos <= _endpos(c)):
                continue
            for i, g in enumerate(c.generators):
                if isinstance(g.target, ast.Name) and g.target.id == name and \
                        not (_startpos(g.iter) <= pos <= _endpos(g.iter)):
                    if best is None or _startpos(c) >= _startpos(best[0]):
                        best = (c, g)
        if best is None:
            return None
        c, g = best
        key = ('comp', id(g))
        if key in self.in_progress:
            return []
        self.in_progress.add(key)
        try:
            res = []
            it = g.iter
            if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and \
                    it.func.id == 'range':
                return [self._builtin_instance(int)]
            for v in self.infer_multi(it, scope, _startpos(it)):
                res.extend(self.iter_elems(v))
            return _dedup(res)
        finally:
            self.in_progress.discard(key)

    def _call_return(self, f, call, scope, pos):
        fn = f.node
        if not isinstance(fn, FUNC_NODES) or f.scope is None:
            return self.infer_return(f)
        a = fn.args
        params = [x.arg for x in list(getattr(a, 'posonlyargs', [])) + list(a.args)]
        parent = f.scope.parent
        if params and parent is not None and parent.kind == 'class' and \
                isinstance(call.func, ast.Attribute):
            decos = [d.id if isinstance(d, ast.Name) else
                     (d.attr if isinstance(d, ast.Attribute) else None)
                     for d in fn.decorator_list]
            if 'staticmethod' not in decos:
                params = params[1:]
        bound = {}
        for i, arg in enumerate(call.args):
            if isinstance(arg, ast.Starred):
                break
            if i < len(params):
                bound[params[i]] = arg
        for kw in call.keywords:
            if kw.arg:
                bound[kw.arg] = kw.value
        over = {}
        for pname, expr in bound.items():
            vals = self.infer_multi(expr, scope, pos)
            if vals:
                over[(id(fn), pname)] = vals
        if not any(isinstance(x, ast.Starred) for x in call.args) and \
                not any(kw.arg is None for kw in call.keywords):
            allpos = [x.arg for x in list(getattr(a, 'posonlyargs', [])) + list(a.args)]
            defaults = {}
            for p_, d_ in zip(allpos[len(allpos) - len(a.defaults):], a.defaults):
                defaults[p_] = d_
            for arg_, d_ in zip(a.kwonlyargs, a.kw_defaults):
                if d_ is not None:
                    defaults[arg_.arg] = d_
            for pname, d_ in defaults.items():
                if pname not in bound:
                    vals = self.infer_multi(d_, f.scope.parent, fn.lineno)
                    if vals:
                        over[(id(fn), pname)] = vals
        cstack = self.__dict__.setdefault('call_stack', [])
        cstack.append((fn, call, scope, pos))
        try:
            if not over:
                return self.infer_return(f)
            self.param_over.append(over)
            try:
                return self.infer_return(f)
            finally:
                self.param_over.pop()
        finally:
            cstack.pop()

    @staticmethod
    def _cls_match(av, tv):
        if av.kind != 'instance' or tv.kind != 'instance' or av.cls is None or tv.cls is None:
            return True
        a, t = av.cls, tv.cls
        if a.obj is not None and t.obj is not None:
            try:
                return a.obj is t.obj or (issubclass(a.obj, t.obj) and t.obj is not bool) or \
                    (t.obj is float and a.obj is int)
            except TypeError:
                return True
        if a.node is not None and t.node is not None:
            return a.node is t.node or a.node.name == t.node.name
        if t.obj is object:
            return True
        return False

    def _pick_overloads(self, ovs):
        cstack = self.__dict__.get('call_stack') or []
        if len(ovs) < 2 or not cstack:
            return ovs
        fn, call, scope, pos = cstack[-1]
        if not any(getattr(s.node, 'name', None) == getattr(fn, 'name', None) for s in ovs):
            return ovs
        if any(isinstance(x, ast.Starred) for x in call.args) or \
                any(kw.arg is None for kw in call.keywords):
            return ovs
        argv = [self.infer_multi(x, scope, pos) for x in call.args]
        kwv = {kw.arg: self.infer_multi(kw.value, scope, pos) for kw in call.keywords}
        matched = []
        for s in ovs:
            a = s.node.args
            params = list(getattr(a, 'posonlyargs', [])) + list(a.args)
            if params and s.parent is not None and s.parent.kind == 'class' and \
                    'staticmethod' not in _deco_names(s.node):
                params = params[1:]
            byname = {p.arg: p for p in params + list(a.kwonlyargs)}
            ok = True
            pairs = []
            if len(argv) > len(params) and a.vararg is None:
                ok = False
            for i, vals in enumerate(argv):
                if i < len(params):
                    pairs.append((params[i], vals))
            for k, vals in kwv.items():
                if k in byname:
                    pairs.append((byname[k], vals))
                elif a.kwarg is None:
                    ok = False
            required = [p for p in params[:len(params) - len(a.defaults)]]
            if len(argv) < len(required) and not all(p.arg in kwv for p in required[len(argv):]):
                ok = False
            for p, vals in pairs:
                if not ok:
                    break
                if p.annotation is None or not vals:
                    continue
                tvs = self.infer_annotation_multi(p.annotation, s.parent, s.node.lineno)
                if tvs and not any(self._cls_match(av, tv) for av in vals for tv in tvs):
                    ok = False
            if ok:
                matched.append(s)
        return matched[:1] if matched else ovs

    def infer_return(self, fval):
        fn = fval.node
        if isinstance(fn, ast.Lambda):
            return self.infer_multi(fn.body, fval.scope, _startpos(fn.body))
        fscope = fval.scope
        if fscope is None:
            return []
        if isinstance(fn, ast.AsyncFunctionDef):
            return []
        key = ('ret', id(fn))
        if key in self.in_progress:
            return []
        self.in_progress.add(key)
        try:
            ovs = self.stub_funcs(fscope)
            if not ovs:
                ovs = self.py_overloads(fscope)
            if ovs:
                chosen = self._pick_overloads(ovs)
                sres = []
                for s in chosen:
                    if s.node.returns is not None:
                        sres.extend(self.infer_annotation_multi(s.node.returns, s.parent,
                                                                s.node.lineno))
                if sres:
                    return _dedup(sres)
            if fn.returns is not None:
                v = self.infer_annotation_multi(fn.returns, fscope.parent, fn.lineno)
                if v:
                    return v
            if fscope.ctx.path and fscope.ctx.path.endswith('.pyi'):
                return []
            rets = list(self._returns(fn.body))
            if not rets:
                for n in self._walk_stmts(fn.body):
                    for sub in ast.walk(n) if isinstance(n, ast.Expr) else ():
                        if isinstance(sub, (ast.Yield, ast.YieldFrom)):
                            return []
                return [from_obj(None)]
            res = []
            for r in rets:
                if r.value is None:
                    res.append(from_obj(None))
                else:
                    res.extend(self.infer_multi(r.value, fscope, _startpos(r)))
            return res
        finally:
            self.in_progress.discard(key)

    def _returns(self, stmts):
        stack = list(reversed(stmts))
        while stack:
            n = stack.pop()
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(n, ast.Return):
                yield n
                continue
            if isinstance(n, ast.stmt) or isinstance(n, (ast.excepthandler,)) \
                    or type(n).__name__ == 'match_case':
                for child in reversed(list(ast.iter_child_nodes(n))):
                    if isinstance(child, (ast.stmt, ast.excepthandler)) or \
                            type(child).__name__ == 'match_case':
                        stack.append(child)

    # -- attributes -------------------------------------------------------
    def get_attr_src(self, v, name):
        attrs = self.list_attrs(v, public_only=False)
        return attrs.get(name)

    def get_attr_multi(self, v, name):
        src = self.get_attr_src(v, name)
        if src is not None:
            res = self.infer_src_multi(src)
            if v.kind == 'module' and v.ctx is not None and \
                    name in v.ctx.root.global_extra:
                for b in v.ctx.root.global_extra[name]:
                    if b is not src.binding and id(b) not in self.in_progress:
                        res = res + self.infer_src_multi(Src(binding=b))
                res = _dedup(res)
            return res
        if v.kind == 'module' and v.ctx is not None and name in v.ctx.root.global_extra:
            res = []
            for b in v.ctx.root.global_extra[name]:
                if id(b) not in self.in_progress:
                    res.extend(self.infer_src_multi(Src(binding=b)))
            if res:
                return _dedup(res)
        if v.kind == 'module' and v.obj is not None:
            sub = self.import_real('%s.%s' % (v.obj.__name__, name))
            return [sub] if sub is not None else []
        return []

    def get_attr(self, v, name):
        r = self.get_attr_multi(v, name)
        return r[0] if r else None

    def _real_attrs(self, holder, public_only):
        res = {}
        try:
            names = dir(holder)
        except Exception:
            return res
        for n in names:
            if public_only and n.startswith('_'):
                continue

            def thunk(n=n):
                try:
                    return from_obj(getattr(holder, n))
                except Exception:
                    return None
            res[n] = Src(thunk=thunk)
        return res

    def _real_class_attrs(self, cls):
        res = {}
        try:
            names = dir(cls)
        except Exception:
            return res
        for n in names:
            def thunk(n=n):
                try:
                    obj = inspect.getattr_static(cls, n)
                except Exception:
                    try:
                        obj = getattr(cls, n)
                    except Exception:
                        return None
                if isinstance(obj, (staticmethod, classmethod)):
                    return Val('function', obj=obj)
                if isinstance(obj, property) or type(obj).__name__ in (
                        'getset_descriptor', 'member_descriptor'):
                    return None
                try:
                    return from_obj(getattr(cls, n))
                except Exception:
                    return None
            res[n] = Src(thunk=thunk)
        return res

    def list_attrs(self, v, public_only=False):
        key = (id(v.obj) if v.obj is not None else None, id(v.node) if v.node is not None else None,
               id(v.ctx) if v.ctx is not None else None, v.kind,
               id(v.cls.obj) if (v.cls is not None and v.cls.obj is not None) else
               (id(v.cls.node) if v.cls is not None else None), public_only,
               id(v.sample) if v.has_sample else None)
        if key in self.attr_cache:
            return self.attr_cache[key]
        if key in self.listing:
            return {}
        self.listing.add(key)
        try:
            res = self._list_attrs(v, public_only)
        finally:
            self.listing.discard(key)
        self.attr_cache[key] = res
        # keep v alive so ids stay unique
        self.attr_cache[('keep', id(v))] = v
        return res

    def _list_attrs(self, v, public_only):
        if v.kind == 'module':
            if v.obj is not None:
                return self._real_attrs(v.obj, public_only)
            if v.ctx is not None:
                res = {}
                for n, (line, src) in self.scope_names(v.ctx.root, None).items():
                    if public_only and n.startswith('_'):
                        continue
                    res[n] = src
                for n, src in self._stub_names(v.ctx.root, public_only).items():
                    res.setdefault(n, src)
                if v.ctx.is_package:
                    self._add_submodules(res, v.ctx.dir, public_only)
                return res
            if isinstance(v.node, str):  # namespace package
                res = {}
                self._add_submodules(res, os.path.dirname(v.node), public_only)
                return res
            return {}
        if v.kind == 'class':
            if v.obj is not None:
                return self._real_class_attrs(v.obj)
            return self._ast_class_attrs(v, set())
        if v.kind == 'instance':
            cls = v.cls
            if cls is None:
                return {}
            if cls.obj is not None:
                if v.has_sample:
                    return self._real_attrs(v.sample, False)
                if cls.obj in SAFE_SAMPLE_TYPES:
                    try:
                        sample = cls.obj()
                        return self._real_attrs(sample, False)
                    except Exception:
                        pass
                return self._real_class_attrs(cls.obj)
            res = self._ast_class_attrs(cls, set())
            res = dict(res)
            res.update(self._init_attrs(cls, set()))
            return res
        if v.kind == 'function':
            if v.obj is not None:
                return self._real_attrs(v.obj, False)
            return self._real_attrs(_sample_function, False)
        return {}

    def _add_submodules(self, res, pkg_dir, public_only):
        try:
            entries = os.listdir(pkg_dir)
        except OSError:
            return
        for e in entries:
            full = os.path.join(pkg_dir, e)
            if e.endswith('.py') and e != '__init__.py' and os.path.isfile(full):
                n = e[:-3]
            elif os.path.isdir(full) and os.path.isfile(os.path.join(full, '__init__.py')):
                n = e
            else:
                continue
            if not n.isidentifier() or (public_only and n.startswith('_')) or n in res:
                continue
            path = self._local_module_path(pkg_dir, n)
            res[n] = Src(thunk=lambda p=path: self.local_module_val(p))

    def _class_bases(self, cls):
        node = cls.node
        scope = cls.scope
        outer = scope.parent if scope is not None else None
        bases = []
        for bexpr in node.bases:
            bv = self.infer(bexpr, outer, node.lineno) if outer is not None else None
            if bv is not None and bv.kind == 'class':
                bases.append(bv)
        return bases

    def _ast_class_attrs(self, cls, seen):
        if id(cls.node) in seen or cls.scope is None:
            return {}
        seen.add(id(cls.node))
        res = {}
        for n, (line, src) in self.scope_names(cls.scope, None).items():
            res[n] = src
        for n, src in self._stub_names(cls.scope, False).items():
            res.setdefault(n, src)
        for bv in self._class_bases(cls):
            if bv.obj is not None:
                if bv.obj is object:
                    continue
                battrs = self._real_class_attrs(bv.obj)
            else:
                battrs = self._ast_class_attrs(bv, seen)
            for n, src in battrs.items():
                if n not in res:
                    res[n] = src
        return res

    def _init_attrs(self, cls, seen):
        if id(cls.node) in seen or cls.scope is None:
            return {}
        seen.add(id(cls.node))
        res = {}
        methods = [st for st in cls.node.body if isinstance(st, FUNC_NODES)]
        methods.sort(key=lambda m: 0 if m.name == '__init__' else 1)
        for init in methods:
            decos = [d.id if isinstance(d, ast.Name) else
                     (d.attr if isinstance(d, ast.Attribute) else None)
                     for d in init.decorator_list]
            if 'staticmethod' in decos or 'classmethod' in decos:
                continue
            fscope = cls.scope.ctx.scopes.get(init)
            args = list(getattr(init.args, 'posonlyargs', [])) + list(init.args.args)
            if args and fscope is not None:
                selfname = args[0].arg
                for st in self._walk_stmts(init.body):
                    targets = []
                    value = None
                    if isinstance(st, ast.Assign):
                        targets, value = st.targets, st.value
                    elif isinstance(st, ast.AnnAssign):
                        targets, value = [st.target], st.value
                    elif isinstance(st, ast.AugAssign):
                        targets, value = [st.target], None
                    flat = []
                    for t in targets:
                        if isinstance(t, (ast.Tuple, ast.List)):
                            vals = value.elts if isinstance(value, (ast.Tuple, ast.List)) and \
                                len(value.elts) == len(t.elts) else [None] * len(t.elts)
                            flat.extend(zip(t.elts, vals))
                        else:
                            flat.append((t, value))
                    for t, val in flat:
                        if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                                and t.value.id == selfname:
                            if isinstance(st, ast.AugAssign) and t.attr in res:
                                continue
                            ann = st.annotation if isinstance(st, ast.AnnAssign) else None
                            b = Binding(t.attr, st.lineno, 'annassign', st, fscope,
                                        value=val, annotation=ann, target=t,
                                        vis=_endpos(st), selfattr=True)
                            if t.attr in res:
                                first = res[t.attr]
                                if first.alts is None:
                                    first.alts = []
                                first.alts.append(Src(binding=b))
                                continue
                            res[t.attr] = Src(binding=b)
        for bv in self._class_bases(cls):
            if bv.obj is None:
                for n, src in self._init_attrs(bv, seen).items():
                    if n not in res:
                        res[n] = src
        return res

    def _walk_stmts(self, stmts):
        stack = list(reversed(stmts))
        while stack:
            n = stack.pop()
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            yield n
            for field in ('body', 'orelse', 'finalbody', 'handlers', 'cases'):
                sub = getattr(n, field, None)
                if isinstance(sub, list):
                    for c in reversed(sub):
                        if isinstance(c, ast.AST):
                            stack.append(c)


def _sample_function():
    pass


# ---------------------------------------------------------------------------
# Cursor analysis
# ---------------------------------------------------------------------------

def _lex_state(text, end):
    """Return 'code', 'string' or 'comment' for the position `end` in text."""
    i = 0
    n = end
    while i < n:
        c = text[i]
        if c == '#':
            j = text.find('\n', i)
            if j == -1 or j >= n:
                return 'comment'
            i = j + 1
            continue
        if c in '\'"':
            # string prefix check is not necessary for state tracking
            triple = text[i:i + 3] in ('"""', "'''")
            q = text[i:i + 3] if triple else c
            # raw strings: look back at prefix
            k = i - 1
            prefix = ''
            while k >= 0 and text[k].isalpha() and len(prefix) < 3:
                prefix = text[k] + prefix
                k -= 1
            raw = 'r' in prefix.lower() and all(ch in 'rRbBuUfF' for ch in prefix)
            i += len(q)
            closed = False
            while i < n:
                ch = text[i]
                if ch == '\\' and not raw:
                    i += 2
                    continue
                if ch == '\\' and raw:
                    i += 2
                    continue
                if not triple and ch == '\n':
                    closed = True
                    i += 1
                    break
                if text.startswith(q, i):
                    i += len(q)
                    closed = True
                    break
                i += 1
            if not closed and i >= n:
                return 'string'
            continue
        i += 1
    return 'code'


def _is_ident_char(c):
    return c == '_' or c.isalnum()


def _match_bracket_back(s, i):
    """s[i] is a closing bracket; return index of matching opener or -1."""
    pairs = {')': '(', ']': '[', '}': '{'}
    stack = [s[i]]
    i -= 1
    while i >= 0:
        c = s[i]
        if c in '\'"':
            j = i - 1
            while j >= 0 and not (s[j] == c and (j == 0 or s[j - 1] != '\\')):
                j -= 1
            if j < 0:
                return -1
            i = j - 1
            continue
        if c in ')]}':
            stack.append(c)
        elif c in '([{':
            if not stack or pairs[stack[-1]] != c:
                return -1
            stack.pop()
            if not stack:
                return i
        i -= 1
    return -1


def extract_expr(s):
    """Return the primary expression that ends at the end of s ('' if none)."""
    end = len(s)
    i = end - 1
    while i >= 0 and s[i] in ' \t':
        i -= 1
    if i < 0:
        return ''
    stop = i + 1
    while i >= 0:
        c = s[i]
        if c in ')]}':
            j = _match_bracket_back(s, i)
            if j < 0:
                return ''
            i = j - 1
            if c in ')]' and i >= 0 and (_is_ident_char(s[i]) or s[i] in ')]\'"'):
                continue
            break
        elif c in '\'"':
            j = i - 1
            while j >= 0 and not (s[j] == c and (j == 0 or s[j - 1] != '\\')):
                j -= 1
            if j < 0:
                return ''
            i = j - 1
            while i >= 0 and s[i] in 'rRbBuUfF':
                i -= 1
            break
        elif _is_ident_char(c):
            while i >= 0 and _is_ident_char(s[i]):
                i -= 1
            if i >= 0 and s[i] == '.':
                i -= 1
                continue
            break
        else:
            return ''
    return s[i + 1:stop].strip()


def _body_start(node):
    if node.body:
        b = node.body[0]
        return (b.lineno, b.col_offset)
    return (node.lineno + 1, 0)


def _contains(node, line, col, lines):
    start = _body_start(node)
    if (line, col) < start:
        # one-liner bodies: allow cursor anywhere after the body start
        return False
    text = lines[line - 1] if line - 1 < len(lines) else ''
    if start[0] == node.lineno and line == node.lineno:
        return True
    if text.strip():
        eff = len(text) - len(text.lstrip(' \t'))
    else:
        eff = col
    if eff <= node.col_offset:
        return False
    end = getattr(node, 'end_lineno', None) or node.lineno
    if line <= end:
        return True
    for k in range(end, line - 1):
        t = lines[k].strip() if k < len(lines) else ''
        if t and not t.startswith('#'):
            return False
    return True


def scope_chain(ctx, line, col):
    nodes = []
    for n in ast.walk(ctx.tree):
        if isinstance(n, SCOPE_NODES) and n in ctx.scopes:
            if _contains(n, line, col, ctx.lines):
                nodes.append(n)
    nodes.sort(key=lambda n: (n.lineno, n.col_offset))
    chain = [ctx.root]
    for n in nodes:
        sc = ctx.scopes[n]
        # ensure proper nesting
        if sc.parent is chain[-1] or _is_ancestor(chain[-1], sc):
            chain.append(sc)
    return chain


def _is_ancestor(a, s):
    p = s.parent
    while p is not None:
        if p is a:
            return True
        p = p.parent
    return False


# ---------------------------------------------------------------------------
# Matching / output
# ---------------------------------------------------------------------------

def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    nl = name.lower()
    pl = prefix.lower()
    if not fuzzy:
        return nl.startswith(pl)
    it = iter(nl)
    return all(ch in it for ch in pl)


def sort_key(item):
    name, is_kw = item['name'], item['type'] == 'keyword'
    if is_kw:
        group = 3
    elif name.startswith('__') and name.endswith('__') and len(name) >= 4:
        group = 2
    elif name.startswith('_'):
        group = 1
    else:
        group = 0
    return (group, name.lower(), name)


def complete(path, line, col, fuzzy, project=None):
    if not os.path.exists(path) or not os.path.isfile(path):
        raise UsageError('file not found or not a regular file: %s' % path)
    try:
        with open(path, 'rb') as f:
            raw = f.read()
    except OSError as e:
        raise UsageError('cannot read file: %s' % e)
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        raise UsageError('file is not valid UTF-8')
    if text.startswith('\ufeff'):
        text = text[1:]
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    lines = text.split('\n')
    if line < 1 or line > len(lines):
        raise UsageError('line out of range')
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise UsageError('column out of range')

    offset = sum(len(l) + 1 for l in lines[:line - 1]) + col
    if _lex_state(text, offset) != 'code':
        return []

    before = cur[:col]
    i = col
    while i > 0 and _is_ident_char(before[i - 1]):
        i -= 1
    prefix = before[i:]
    if prefix and prefix[0].isdigit():
        return []
    head = before[:i]
    j = len(head) - 1
    while j >= 0 and head[j] in ' \t':
        j -= 1
    is_attr = j >= 0 and head[j] == '.'

    root = os.path.abspath(project) if project else os.path.dirname(os.path.abspath(path))
    imp = _import_context(lines, line, col, i)
    if imp is not None:
        tree = parse_tolerant(lines, line)
        ctx = ModuleCtx(os.path.abspath(path), tree, lines)
        engine = Engine(root)
        engine.ctx_cache[ctx.path] = ctx
        engine.entry = ctx.path
        return _import_completions(engine, ctx, imp, prefix, fuzzy)

    tree = parse_tolerant(lines, line)
    ctx = ModuleCtx(os.path.abspath(path), tree, lines)
    engine = Engine(root)
    engine.ctx_cache[ctx.path] = ctx
    engine.entry = ctx.path
    chain = scope_chain(ctx, line, col)
    inner = chain[-1]

    results = []
    if is_attr:
        expr_text = extract_expr(head[:j])
        if not expr_text:
            return []
        if expr_text.isdigit():
            return []
        try:
            expr = ast.parse(expr_text, mode='eval').body
        except SyntaxError:
            return []
        try:
            vals = engine.infer_multi(expr, inner, (line, col))
        except RecursionError:
            vals = []
        if not vals:
            return []
        attrs = {}
        for val in vals:
            public_only = val.kind == 'module'
            for n, src in engine.list_attrs(val, public_only=public_only).items():
                attrs.setdefault(n, src)
        for n, src in attrs.items():
            if not matches(n, prefix, fuzzy):
                continue
            t, d = engine.describe_src(src, n)
            results.append(_item(n, prefix, t, d))
    else:
        visible = {}
        # innermost scope
        for n, (l, src) in engine.scope_names(inner, line).items():
            visible[n] = src
        # enclosing function scopes
        for sc in reversed(chain[1:-1]):
            if sc.kind != 'function':
                continue
            for n, (l, src) in engine.scope_names(sc, None).items():
                visible.setdefault(n, src)
        if inner is not ctx.root:
            for n, (l, src) in engine.scope_names(ctx.root, line).items():
                visible.setdefault(n, src)
        for n in dir(builtins):
            if n in KEYWORD_SET:
                continue
            if n not in visible:
                obj = getattr(builtins, n)
                visible[n] = Src(thunk=lambda obj=obj: from_obj(obj))
        for n, src in visible.items():
            if n in KEYWORD_SET or not matches(n, prefix, fuzzy):
                continue
            t, d = engine.describe_src(src, n)
            results.append(_item(n, prefix, t, d))
        for kw in KEYWORDS:
            if matches(kw, prefix, fuzzy):
                results.append(_item(kw, prefix, 'keyword', kw))
    results.sort(key=sort_key)
    return results


def _logical_head(lines, line, start):
    """Text of the (possibly bracket/backslash continued) statement up to `start`."""
    text = lines[line - 1][:start]
    li = line - 1
    for _ in range(200):
        ub = _unclosed_bracket_line(lines, li) if li > 0 else None
        if ub is not None and ub < li:
            text = ' '.join(re.sub(r'#.*$', '', l) for l in lines[ub:li]) + ' ' + text
            li = ub
            continue
        if li > 0 and lines[li - 1].rstrip().endswith('\\'):
            text = lines[li - 1].rstrip()[:-1] + ' ' + text
            li -= 1
            continue
        break
    if ';' in text:
        text = text.rsplit(';', 1)[1]
    return text


def _import_context(lines, line, col, start):
    """Detect an import statement context at the cursor.

    Returns ('module', parent_dotted, level) or ('name', module, level) or None.
    """
    h = _logical_head(lines, line, start).replace('(', ' ').replace(')', ' ')
    m = re.match(r'^\s*from\s+', h)
    if m:
        rest = h[m.end():]
        dots = re.match(r'^[.\s]*', rest).group(0)
        if dots.strip() and dots[-1].isspace():
            dots = dots.rstrip()
        level = dots.count('.')
        rest = rest[len(dots):]
        if level:
            mi = re.match(r'^\s*import\s+(.*)$', rest, re.S)
            if mi is not None:
                return None if mi.group(1).split(',')[-1].strip() else ('name', '', level)
        mm = re.match(r'^([\w.]*)', rest)
        mod = mm.group(1)
        after = rest[mm.end():]
        if after == '':
            if mod and not mod.endswith('.'):
                return None
            return ('module', mod[:-1] if mod else '', level)
        m2 = re.match(r'^\s+import\s+(.*)$', after, re.S)
        if m2 is None:
            return None
        if mod.endswith('.') or not mod:
            return None
        last = m2.group(1).split(',')[-1]
        if last.strip():
            return None
        return ('name', mod, level)
    m = re.match(r'^\s*import\s+(.*)$', h, re.S)
    if m:
        last = m.group(1).split(',')[-1].strip()
        if not last:
            return ('module', '', 0)
        if last.endswith('.') and re.match(r'^[\w.]+$', last):
            return ('module', last[:-1], 0)
        return None
    return None


def _module_entry_names(base_dir):
    """Top-level module names available in a directory."""
    res = set()
    try:
        entries = os.listdir(base_dir)
    except OSError:
        return res
    for e in entries:
        full = os.path.join(base_dir, e)
        if e.endswith('.py') and os.path.isfile(full):
            n = e[:-3]
        elif os.path.isdir(full):
            n = e
        else:
            continue
        if n.isidentifier() and n != '__init__' and n not in KEYWORD_SET and \
                not n.startswith('.') and n != '__pycache__':
            res.add(n)
    return res


_STDLIB_TOP = None


def _stdlib_top_names():
    global _STDLIB_TOP
    if _STDLIB_TOP is None:
        names = set(sys.builtin_module_names)
        try:
            import pkgutil
            import sysconfig
            d = sysconfig.get_paths()['stdlib']
            for mi in pkgutil.iter_modules([d, os.path.join(d, 'lib-dynload')]):
                names.add(mi.name)
        except Exception:
            pass
        _STDLIB_TOP = set(n for n in names if n.isidentifier() and n != '__main__'
                          and not n.startswith('test') or n in ('this',))
    return _STDLIB_TOP


def _import_completions(engine, ctx, imp, prefix, fuzzy):
    kind, mod, level = imp
    entries = {}  # name -> (type, description) | Src
    if kind == 'module':
        if level or mod:
            if level:
                pv = engine.resolve_from_module(mod or None, level, ctx)
            else:
                pv = engine.resolve_module(mod, ctx)
            if pv is None:
                return []
            pkg_dir = None
            if pv.ctx is not None and pv.ctx.is_package:
                pkg_dir = pv.ctx.dir
            elif pv.ctx is None and isinstance(pv.node, str):
                pkg_dir = os.path.dirname(pv.node)
            if pkg_dir is not None:
                for n in _module_entry_names(pkg_dir):
                    p = engine._local_module_path(pkg_dir, n)
                    if p is not None:
                        entries[n] = ('module', 'module %s' % n)
            elif pv.obj is not None and hasattr(pv.obj, '__path__'):
                try:
                    import pkgutil
                    for mi in pkgutil.iter_modules(pv.obj.__path__):
                        entries[mi.name] = ('module', 'module %s' % mi.name)
                except Exception:
                    pass
        else:
            bases = []
            if engine.root:
                bases.append(engine.root)
            for base in bases:
                for n in _module_entry_names(base):
                    if engine._local_module_path(base, n) is not None:
                        entries.setdefault(n, ('module', 'module %s' % n))
            for n in _stdlib_top_names():
                entries.setdefault(n, ('module', 'module %s' % n))
    else:
        if level:
            mv = engine.resolve_from_module(mod or None, level, ctx)
        else:
            mv = engine.resolve_module(mod, ctx) if mod else None
        if mv is None:
            return []
        attrs = engine.module_exports(mv)
        if mv.ctx is not None and mv.ctx.is_package and module_all(mv.ctx) is None:
            attrs = dict(attrs)
            engine._add_submodules(attrs, mv.ctx.dir, True)
        for n, src in attrs.items():
            entries[n] = src
    results = []
    for n, e in entries.items():
        if n in KEYWORD_SET or not matches(n, prefix, fuzzy):
            continue
        if isinstance(e, tuple):
            t, d = e
        else:
            try:
                t, d = engine.describe_src(e, n)
            except RecursionError:
                t, d = 'statement', 'statement'
        results.append(_item(n, prefix, t, d))
    results.sort(key=sort_key)
    return results


def _item(name, prefix, typ, desc):
    return {'name': name, 'complete': name[len(prefix):], 'type': typ, 'description': desc}


# ---------------------------------------------------------------------------
# infer / goto
# ---------------------------------------------------------------------------

import re
import tokenize

_DEF_RE = re.compile(r'(?:async\s+)?def\s+|class\s+')


def _byte_to_char(text, bcol):
    try:
        return len(text.encode('utf-8')[:bcol].decode('utf-8', errors='ignore'))
    except Exception:
        return bcol


def _char_to_byte(text, ccol):
    return len(text[:ccol].encode('utf-8'))


def _seg(lines, node):
    try:
        l1, c1, l2, c2 = node.lineno, node.col_offset, node.end_lineno, node.end_col_offset
    except AttributeError:
        return ''
    if l1 == l2:
        t = lines[l1 - 1].encode('utf-8')
        out = t[c1:c2].decode('utf-8', errors='replace')
    else:
        parts = [lines[l1 - 1].encode('utf-8')[c1:].decode('utf-8', errors='replace')]
        parts.extend(lines[l1:l2 - 1])
        parts.append(lines[l2 - 1].encode('utf-8')[:c2].decode('utf-8', errors='replace'))
        out = '\n'.join(parts)
    return re.sub(r'\s+', ' ', out).strip()


def _first_line(lines, node):
    t = lines[node.lineno - 1].encode('utf-8')[node.col_offset:].decode('utf-8', 'replace')
    t = re.sub(r'#.*$', '', t)
    return re.sub(r'\s+', ' ', t).strip()


def _name_col(ctx, node):
    """Column (char) of the name of a def/class node."""
    text = ctx.lines[node.lineno - 1] if node.lineno - 1 < len(ctx.lines) else ''
    c = _byte_to_char(text, node.col_offset)
    m = _DEF_RE.match(text, c)
    return m.end() if m else c


def _import_tokens(ctx, st):
    """List of NAME tokens (string, line, col) in an import statement."""
    lines = ctx.lines[st.lineno - 1:st.end_lineno]
    if not lines:
        return []
    first = lines[0]
    c0 = _byte_to_char(first, st.col_offset)
    src = '\n'.join([' ' * c0 + first[c0:]] + lines[1:]) + '\n'
    toks = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type == tokenize.NAME:
                toks.append((tok.string, st.lineno + tok.start[0] - 1, tok.start[1]))
            elif tok.type == tokenize.OP and tok.string == '.':
                toks.append(('.', st.lineno + tok.start[0] - 1, tok.start[1]))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    return toks


def import_layout(ctx, st):
    """Return (module_parts, alias_entries).

    module_parts: list of (dotted_prefix, line, col) for `from X` module names.
    alias_entries: list of (alias, [(dotted_prefix, line, col)...], asname_pos).
    """
    toks = _import_tokens(ctx, st)
    i = 0
    mod_parts = []
    if isinstance(st, ast.ImportFrom):
        if i < len(toks) and toks[i][0] == 'from':
            i += 1
        dotted = ''
        while i < len(toks) and toks[i][0] != 'import':
            s, l, c = toks[i]
            if s != '.':
                dotted = (dotted + '.' + s) if dotted else s
                mod_parts.append((dotted, l, c))
            i += 1
    while i < len(toks) and toks[i][0] != 'import':
        i += 1
    i += 1
    entries = []
    for al in st.names:
        parts = []
        if al.name == '*':
            entries.append((al, parts, None))
            continue
        dotted = ''
        for p in al.name.split('.'):
            while i < len(toks) and toks[i][0] == '.':
                i += 1
            if i >= len(toks):
                break
            s, l, c = toks[i]
            dotted = (dotted + '.' + s) if dotted else s
            parts.append((dotted, l, c))
            i += 1
        asn = None
        if al.asname:
            if i < len(toks) and toks[i][0] == 'as':
                i += 1
            if i < len(toks):
                asn = (toks[i][1], toks[i][2])
                i += 1
        entries.append((al, parts, asn))
    return mod_parts, entries


class Navigator(object):
    def __init__(self, engine, ctx, root, follow=False):
        self.engine = engine
        self.ctx = ctx
        self.root = root
        self.follow = follow

    # -- import following ---------------------------------------------------
    def follow_binding(self, b, seen=None):
        """Follow an import binding to its final definition (None if unresolvable)."""
        if seen is None:
            seen = set()
        if id(b) in seen or len(seen) > MAX_DEPTH:
            return None
        seen.add(id(b))
        engine = self.engine
        ctx = b.scope.ctx
        try:
            if b.kind == 'import':
                v = engine.resolve_module(b.data.get('modname'), ctx)
                if v is not None and v.ctx is not None:
                    d = self.val_def(v)
                    return [d] if d else None
                return None
            if b.kind != 'importfrom':
                return None
            mv = engine.resolve_from_module(b.data['module'], b.data['level'], ctx)
            if mv is None or mv.obj is not None:
                return None
            src = engine.get_attr_src(mv, b.data['attr'])
            if src is None:
                return None
            return self._follow_src(src, seen)
        except RecursionError:
            return None

    def _stubbed_import(self, b):
        """True if a from-import binding targets a module backed by a .pyi stub."""
        if b.kind != 'importfrom':
            return False
        try:
            mv = self.engine.resolve_from_module(b.data['module'], b.data['level'],
                                                 b.scope.ctx)
        except Exception:
            return False
        if mv is None or mv.ctx is None or not mv.ctx.path:
            return False
        p = mv.ctx.path
        if p.endswith('.pyi'):
            return True
        return self.engine.stub_ctx(mv.ctx) is not None

    def _follow_src(self, src, seen):
        if src.binding is not None:
            nb = src.binding
            if nb.kind in ('import', 'importfrom'):
                return self.follow_binding(nb, seen)
            d = self.binding_def(nb)
            return [d] if d else None
        defs = []
        for v in self.engine.infer_src_multi(src):
            if v.kind == 'module' and v.ctx is None:
                continue
            d = self.val_def(v)
            if d and d.get('module_path'):
                defs.append(d)
        return defs or None

    # -- naming -----------------------------------------------------------
    def rel(self, path):
        if not path:
            return ''
        try:
            r = os.path.relpath(path, self.root)
        except ValueError:
            r = path
        return r.replace(os.sep, '/').replace('\\', '/')

    def modname(self, ctx):
        if ctx is None or not ctx.path:
            return ''
        r = self.rel(ctx.path)
        if r.startswith('..'):
            r = os.path.basename(r)
        if r.endswith('.pyi'):
            r = r[:-4]
            if r.startswith('stubs/'):
                r = r[len('stubs/'):]
        r = r[:-3] if r.endswith('.py') else r
        parts = [p for p in r.replace('\\', '/').split('/') if p]
        if parts and parts[-1] == '__init__' and len(parts) > 1:
            parts = parts[:-1]
        return '.'.join(parts)

    def qual(self, scope, name):
        parts = [name]
        s = scope
        while s is not None and s.kind != 'module':
            parts.append(s.node.name)
            s = s.parent
        mod = self.modname(scope.ctx if scope is not None else None)
        if mod:
            parts.append(mod)
        return '.'.join(reversed(parts))

    @staticmethod
    def _mk(name, typ, full, path, line, col, desc, doc):
        return {'name': name, 'type': typ, 'full_name': full, 'module_path': path,
                'line': line, 'column': col, 'description': desc, 'docstring': doc or ''}

    # -- definitions from values -----------------------------------------
    def func_desc(self, node):
        if isinstance(node, ast.Lambda):
            return 'lambda %s' % ast.unparse(node.args) if hasattr(ast, 'unparse') else 'lambda'
        try:
            args = ast.unparse(node.args)
        except Exception:
            args = '...'
        return 'def %s(%s)' % (node.name, args)

    def obj_fullname(self, obj):
        mod = getattr(obj, '__module__', None) or 'builtins'
        qn = getattr(obj, '__qualname__', None) or getattr(obj, '__name__', '?')
        return '%s.%s' % (mod, qn)

    def val_def(self, v):
        if v.kind == 'instance':
            c = v.cls
            if c is None:
                return None
            if c.node is not None and c.scope is not None:
                d = self.class_node_def(c)
                d['type'] = 'instance'
                d['description'] = 'instance of %s' % c.node.name
                return d
            if c.obj is type(None):
                return self._mk('None', 'instance', 'builtins.None', '', 0, 0,
                                'instance of None', '')
            if c.obj is not None:
                n = getattr(c.obj, '__name__', 'object')
                return self._mk(n, 'instance', self.obj_fullname(c.obj), '', 0, 0,
                                'instance of %s' % n, '')
            return None
        if v.kind == 'class':
            if v.node is not None and v.scope is not None:
                return self.class_node_def(v)
            if v.obj is not None:
                n = getattr(v.obj, '__name__', 'object')
                return self._mk(n, 'class', self.obj_fullname(v.obj), '', 0, 0,
                                'class %s' % n, '')
            return None
        if v.kind == 'function':
            if v.node is not None:
                node = v.node
                scope = v.scope
                if isinstance(node, ast.Lambda):
                    ctx = scope.ctx if scope else self.ctx
                    return self._mk('<lambda>', 'function', self.qual(scope, '<lambda>')
                                    if scope else '<lambda>', self.rel(ctx.path), node.lineno,
                                    _byte_to_char(ctx.lines[node.lineno - 1], node.col_offset),
                                    self.func_desc(node), '')
                fscope = scope.parent if scope is not None else None
                ctx = scope.ctx if scope is not None else self.ctx
                return self._mk(node.name, 'function',
                                self.qual(fscope, node.name) if fscope else node.name,
                                self.rel(ctx.path), node.lineno, _name_col(ctx, node),
                                self.func_desc(node), ast.get_docstring(node) or '')
            if v.obj is not None:
                obj = v.obj
                if isinstance(obj, (staticmethod, classmethod)):
                    obj = obj.__func__
                n = getattr(obj, '__name__', '?')
                try:
                    sig = str(inspect.signature(obj))
                except Exception:
                    sig = '(...)'
                return self._mk(n, 'function', self.obj_fullname(obj), '', 0, 0,
                                'def %s%s' % (n, sig), '')
            return None
        if v.kind == 'module':
            if v.ctx is not None:
                mn = self.modname(v.ctx)
                doc = ast.get_docstring(v.ctx.tree) or ''
                return self._mk(mn.split('.')[-1] if mn else (v.name or ''), 'module', mn,
                                self.rel(v.ctx.path), 1, 0, 'module %s' % (v.name or mn), doc)
            if v.obj is not None:
                n = v.obj.__name__
                return self._mk(n.split('.')[-1], 'module', n, '', 0, 0, 'module %s' % n, '')
            n = v.name or ''
            return self._mk(n, 'module', n, '', 0, 0, 'module %s' % n, '')
        return None

    def class_node_def(self, c):
        node = c.node
        scope = c.scope
        outer = scope.parent
        ctx = scope.ctx
        return self._mk(node.name, 'class', self.qual(outer, node.name), self.rel(ctx.path),
                        node.lineno, _name_col(ctx, node), 'class %s' % node.name,
                        ast.get_docstring(node) or '')

    # -- definitions from bindings ---------------------------------------
    def binding_def(self, b):
        ctx = b.scope.ctx
        k = b.kind
        node = b.node
        full = self.qual(b.scope, b.name)
        path = self.rel(ctx.path)
        if k in ('def', 'class'):
            v = self.engine.infer_binding(b)
            if v:
                d = self.val_def(v[0])
                if d is not None:
                    return d
        if k == 'param':
            arg = b.data.get('arg')
            line = arg.lineno if arg is not None else node.lineno
            col = _byte_to_char(ctx.lines[line - 1], arg.col_offset) if arg is not None else 0
            return self._mk(b.name, 'param', full, path, line, col, 'param %s' % b.name, '')
        if k in ('import', 'importfrom'):
            line, col = node.lineno, _byte_to_char(ctx.lines[node.lineno - 1], node.col_offset)
            al = b.data.get('alias')
            fulln = full
            try:
                _, entries = import_layout(ctx, node)
                for a, parts, asn in entries:
                    if a is al:
                        if asn is not None:
                            line, col = asn
                        elif parts:
                            line, col = parts[0][1], parts[0][2]
            except Exception:
                pass
            if k == 'import':
                typ = 'module'
                fulln = b.data.get('modname') if b.data.get('full') else b.name
            else:
                typ = 'module'
                vals = self.engine.infer_binding(b)
                if vals:
                    typ = describe_val(vals[0], b.name)[0]
                mod = b.data.get('module') or ''
                fulln = (mod + '.' + b.data['attr']) if mod else b.data['attr']
                if b.data.get('level'):
                    try:
                        mv = self.engine.resolve_from_module(b.data['module'], b.data['level'],
                                                             ctx)
                        mn = self.modname(mv.ctx) if mv is not None and mv.ctx else ''
                        if mn:
                            fulln = mn + '.' + b.data['attr']
                    except Exception:
                        pass
            return self._mk(b.name, typ, fulln, path, line, col,
                            re.sub(r'\s+', ' ', _seg(ctx.lines, node)), '')
        target = b.data.get('target')
        if b.data.get('selfattr') and target is not None:
            cls_scope = b.scope.parent
            full = self.qual(cls_scope, b.name) if cls_scope is not None else b.name
            line = target.end_lineno
            col = _byte_to_char(ctx.lines[line - 1], target.end_col_offset) - len(b.name)
        elif target is not None:
            line = target.lineno
            col = _byte_to_char(ctx.lines[line - 1], target.col_offset)
        elif k == 'except':
            line = node.lineno
            text = ctx.lines[line - 1]
            m = re.search(r'\bas\s+(%s)\b' % re.escape(b.name), text)
            col = m.start(1) if m else _byte_to_char(text, node.col_offset)
        else:
            line = getattr(node, 'lineno', 0)
            col = 0
        if k in ('assign', 'annassign') and isinstance(node, (ast.Assign, ast.AnnAssign,
                                                               ast.NamedExpr)) \
                and node.value is not None:
            desc = _seg(ctx.lines, node.value)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.Assign)):
            desc = _seg(ctx.lines, node)
        else:
            desc = _first_line(ctx.lines, node)
        return self._mk(b.name, 'statement', full, path, line, col, desc, '')

    def src_defs(self, src):
        if src.binding is not None:
            if src.binding.kind in ('import', 'importfrom') and \
                    (self.follow or self._stubbed_import(src.binding)):
                r = self.follow_binding(src.binding)
                if r:
                    return r
            d = self.binding_def(src.binding)
            return [d] if d else []
        return [d for d in (self.val_def(v) for v in self.engine.infer_src_multi(src)) if d]

    def vals_defs(self, vals):
        return [d for d in (self.val_def(v) for v in vals) if d]


def _finish(defs):
    seen = set()
    out = []
    for d in defs:
        k = json.dumps(d, sort_keys=True)
        if k in seen:
            continue
        seen.add(k)
        out.append(d)
    out.sort(key=lambda d: (d['module_path'], d['line'], d['column'], d['name']))
    return out


def _binding_index(ctx):
    idx = {}
    for scope in ctx.scopes.values():
        for bl in scope.bindings.values():
            for b in bl:
                for key in ('target', 'arg'):
                    n = b.data.get(key)
                    if n is not None:
                        idx[id(n)] = b
                if b.kind in ('def', 'class'):
                    idx[('def', id(b.node))] = b
    return idx


def _read_source(path):
    if not os.path.exists(path) or not os.path.isfile(path):
        raise UsageError('file not found or not a regular file: %s' % path)
    try:
        with open(path, 'rb') as f:
            raw = f.read()
    except OSError as e:
        raise UsageError('cannot read file: %s' % e)
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        raise UsageError('file is not valid UTF-8')
    if text.startswith('﻿'):
        text = text[1:]
    return text.replace('\r\n', '\n').replace('\r', '\n')


def navigate(mode, path, line, col, project=None, follow=False):
    text = _read_source(path)
    lines = text.split('\n')
    if line < 1 or line > len(lines):
        raise UsageError('line out of range')
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise UsageError('column out of range')
    s = col
    while s > 0 and _is_ident_char(cur[s - 1]):
        s -= 1
    e = col
    while e < len(cur) and _is_ident_char(cur[e]):
        e += 1
    word = cur[s:e]
    if not word or word[0].isdigit() or not word.isidentifier():
        raise UsageError('cursor is not on a name')
    offset = sum(len(l) + 1 for l in lines[:line - 1]) + s
    if _lex_state(text, offset) != 'code':
        raise UsageError('cursor is not on a name')
    if word in KEYWORD_SET and word not in ('None', 'True', 'False'):
        raise UsageError('cursor is not on a name')

    root = os.path.abspath(project) if project else os.path.dirname(os.path.abspath(path))
    tree = parse_tolerant(lines, line)
    ctx = ModuleCtx(os.path.abspath(path), tree, lines)
    engine = Engine(root)
    engine.ctx_cache[ctx.path] = ctx
    engine.entry = ctx.path
    nav = Navigator(engine, ctx, root, follow=(mode == 'goto' and follow))
    return _resolve_at(mode, engine, ctx, nav, line, s, e, word)


def _resolve_at(mode, engine, ctx, nav, line, s, e, word):
    tree = ctx.tree
    cur = ctx.lines[line - 1]
    bs = _char_to_byte(cur, s)
    be = _char_to_byte(cur, e)
    pos = (line, bs)
    chain = scope_chain(ctx, line, s)
    inner = chain[-1]

    if word in ('None', 'True', 'False'):
        if mode == 'goto':
            return []
        return _finish(nav.vals_defs([from_obj({'None': None, 'True': True,
                                                'False': False}[word])]))

    idx = _binding_index(ctx)
    found = None
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and n.lineno == line and n.col_offset == bs:
            found = ('name', n)
            break
        if isinstance(n, ast.Attribute) and getattr(n, 'end_lineno', None) == line and \
                n.end_col_offset == be and n.attr == word:
            found = ('attr', n)
            break
        if isinstance(n, SCOPE_NODES) and n.lineno == line and n.name == word and \
                _name_col(ctx, n) == s:
            found = ('def', n)
            break
        if isinstance(n, ast.arg) and n.lineno == line and n.col_offset == bs:
            found = ('arg', n)
            break
        if isinstance(n, (ast.Import, ast.ImportFrom)) and n.lineno <= line <= n.end_lineno:
            r = _import_hit(nav, n, line, s)
            if r is not None:
                found = ('import', n, r)
                break
        if isinstance(n, ast.ExceptHandler) and n.name == word and n.lineno == line:
            found = ('except', n)
            break
        if isinstance(n, ast.Call):
            for kw in n.keywords:
                if kw.arg == word and getattr(kw, 'lineno', None) == line and \
                        kw.col_offset == bs:
                    found = ('kwarg', n)
                    break
            if found is not None:
                break

    defs = []
    if found is None:
        # fallback: name or attribute reference in broken code
        head = cur[:s].rstrip()
        if head.endswith('.'):
            expr_text = extract_expr(head[:-1])
            try:
                base = ast.parse(expr_text, mode='eval').body if expr_text else None
            except SyntaxError:
                base = None
            if base is None:
                return []
            found = ('attr', ast.Attribute(value=base, attr=word, ctx=ast.Load()))
        else:
            found = ('name', ast.Name(id=word, ctx=ast.Load()))

    kind = found[0]
    node = found[1]
    if kind == 'name':
        b = idx.get(id(node))
        if b is not None and not isinstance(node.ctx, ast.Load):
            if mode == 'goto':
                defs = [nav.binding_def(b)]
            else:
                defs = nav.vals_defs(engine.infer_binding(b))
        else:
            if isinstance(node.ctx, ast.Load) and hasattr(node, 'lineno'):
                lpos = pos
            else:
                lpos = (line, 10 ** 9) if hasattr(node, 'lineno') else pos
            if mode == 'goto':
                for src in engine.lookup_multi(word, inner, lpos):
                    defs.extend(nav.src_defs(src))
            else:
                defs = nav.vals_defs(engine.infer_multi(ast.Name(id=word, ctx=ast.Load()),
                                                        inner, lpos))
    elif kind == 'attr':
        bases = engine.infer_multi(node.value, inner, pos)
        for bv in bases:
            if mode == 'goto':
                src = engine.get_attr_src(bv, word)
                if src is not None:
                    defs.extend(nav.src_defs(src))
                else:
                    defs.extend(nav.vals_defs(engine.get_attr_multi(bv, word)))
        if mode != 'goto':
            vals = []
            for bv in bases:
                limit = None
                if bv.kind == 'module' and bv.ctx is not None:
                    limit = engine.partial_limit(inner, bv.ctx)
                if limit is not None:
                    vals.extend(engine.partial_attr(bv.ctx, word, limit))
                else:
                    vals.extend(engine.get_attr_multi(bv, word))
            dn = _dotted(node)
            if dn is not None and vals and isinstance(node.ctx, ast.Load):
                vals = engine.narrow_attr(dn, inner, pos, vals)
            defs = nav.vals_defs(vals)
    elif kind == 'def':
        b = idx.get(('def', id(node)))
        if b is not None:
            if mode == 'goto':
                defs = [nav.binding_def(b)]
            else:
                defs = nav.vals_defs(engine.infer_binding(b))
    elif kind == 'arg':
        b = idx.get(id(node))
        if b is not None:
            if mode == 'goto':
                defs = [nav.binding_def(b)]
            else:
                defs = nav.vals_defs(engine.infer_binding(b))
    elif kind == 'kwarg':
        for fv in engine.infer_multi(node.func, inner, pos):
            if fv.kind == 'class' and fv.node is not None and fv.scope is not None:
                inits = engine.get_attr_multi(fv, '__init__')
                fv = inits[0] if inits else None
            if fv is None or fv.kind != 'function' or fv.node is None or fv.scope is None \
                    or not isinstance(fv.node, FUNC_NODES):
                continue
            for b in fv.scope.bindings.get(word, []):
                if b.kind == 'param':
                    if mode == 'goto':
                        defs.append(nav.binding_def(b))
                    else:
                        defs.extend(nav.vals_defs(engine.infer_binding(b)))
    elif kind == 'except':
        for b in inner.bindings.get(word, []):
            if b.node is node:
                if mode == 'goto':
                    defs = [nav.binding_def(b)]
                else:
                    defs = nav.vals_defs(engine.infer_binding(b))
    elif kind == 'import':
        r = found[2]
        if r[0] == 'binding':
            b = r[1]
            if mode == 'goto' and nav.follow:
                defs = nav.follow_binding(b) or [nav.binding_def(b)]
            elif mode == 'goto':
                defs = [nav.binding_def(b)]
            else:
                defs = nav.vals_defs(engine.infer_binding(b))
        else:
            mv = r[1]
            defs = nav.vals_defs([mv] if mv is not None else [])
    return _finish(defs)


def _import_hit(nav, st, line, col):
    ctx = nav.ctx
    engine = nav.engine
    try:
        mod_parts, entries = import_layout(ctx, st)
    except Exception:
        return None
    for dotted, l, c in mod_parts:
        name = dotted.split('.')[-1]
        if l == line and c <= col <= c + len(name):
            return ('module', engine.resolve_from_module(dotted, st.level or 0, ctx))
    scope = None
    for sc in ctx.scopes.values():
        for bl in sc.bindings.values():
            for b in bl:
                if b.node is st:
                    scope = sc
    for al, parts, asn in entries:
        bound = al.asname or (al.name.split('.')[0] if isinstance(st, ast.Import) else al.name)
        binding = None
        if scope is not None:
            for b in scope.bindings.get(bound, []):
                if b.node is st and b.data.get('alias') is al:
                    binding = b
        if asn is not None and asn[0] == line and asn[1] <= col <= asn[1] + len(al.asname):
            return ('binding', binding) if binding else None
        for k, (dotted, l, c) in enumerate(parts):
            name = dotted.split('.')[-1]
            if l == line and c <= col <= c + len(name):
                if isinstance(st, ast.Import):
                    if k == 0 and binding is not None and not al.asname:
                        return ('binding', binding)
                    return ('module', engine.resolve_module(dotted, ctx))
                if binding is not None:
                    return ('binding', binding)
    return None


# ---------------------------------------------------------------------------
# Shared helpers for the newer subcommands
# ---------------------------------------------------------------------------

SKIP_DIRS = {'__pycache__', 'node_modules', 'site-packages'}


def _project_root(path, project):
    if project:
        return os.path.abspath(project)
    if path:
        return os.path.dirname(os.path.abspath(path))
    return os.getcwd()


def _project_files(root):
    out = []
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if not d.startswith('.') and d not in SKIP_DIRS)
        for f in sorted(fns):
            if f.endswith('.py'):
                out.append(os.path.join(dp, f))
    return out


def _load_lines(path, line=None, col=None):
    text = _read_source(path)
    lines = text.split('\n')
    if line is not None:
        if line < 1 or line > len(lines):
            raise UsageError('line out of range')
        if col is not None and (col < 0 or col > len(lines[line - 1])):
            raise UsageError('column out of range')
    return text, lines


def _setup(path, lines, root, cursor_line=None):
    tree = parse_tolerant(lines, cursor_line)
    ctx = ModuleCtx(os.path.abspath(path), tree, lines)
    engine = Engine(root)
    engine.ctx_cache[ctx.path] = ctx
    engine.entry = ctx.path
    return engine, ctx


def _word_at(text, lines, line, col):
    cur = lines[line - 1]
    s = col
    while s > 0 and _is_ident_char(cur[s - 1]):
        s -= 1
    e = col
    while e < len(cur) and _is_ident_char(cur[e]):
        e += 1
    word = cur[s:e]
    if not word or word[0].isdigit() or not word.isidentifier():
        raise UsageError('cursor is not on a name')
    offset = sum(len(l) + 1 for l in lines[:line - 1]) + s
    if _lex_state(text, offset) != 'code':
        raise UsageError('cursor is not on a name')
    if word in KEYWORD_SET and word not in ('None', 'True', 'False'):
        raise UsageError('cursor is not on a name')
    return word, s, e


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------

_STR_PREFIX = set('rRbBuUfFtT')


def _code_scan(text, start, end):
    """Yield (index, char) for code characters of text[start:end]; strings
    yield a single (index, '"') marker and comments are skipped."""
    i = start
    while i < end:
        c = text[i]
        if c == '#':
            j = text.find('\n', i)
            if j == -1:
                return
            i = j
            continue
        if c in '\'"':
            triple = text[i:i + 3] in ('"""', "'''")
            q = text[i:i + 3] if triple else c
            k = i - 1
            prefix = ''
            while k >= 0 and text[k] in _STR_PREFIX and len(prefix) < 3:
                prefix = text[k] + prefix
                k -= 1
            raw = 'r' in prefix.lower()
            yield i, '"'
            i += len(q)
            while i < end:
                ch = text[i]
                if ch == '\\':
                    i += 2
                    continue
                if not triple and ch == '\n':
                    break
                if text.startswith(q, i):
                    i += len(q)
                    break
                i += 1
            del raw
            continue
        yield i, c
        i += 1


def _call_context(text, offset):
    stack = []
    for i, c in _code_scan(text, 0, offset):
        if c in '([{':
            stack.append(i)
        elif c in ')]}':
            if stack:
                stack.pop()
    for k in range(len(stack) - 1, -1, -1):
        p = stack[k]
        if text[p] != '(':
            continue
        ls = text.rfind('\n', 0, p) + 1
        head = text[ls:p]
        callee = extract_expr(head)
        if not callee:
            continue
        stripped = head.rstrip()
        before = stripped[:len(stripped) - len(callee)]
        if re.search(r'(^|[^\w.])(def|class)\s+$', before) or \
                re.search(r'(^|\W)lambda\b[^:]*$', before):
            return None
        first = re.match(r'[A-Za-z_]\w*', callee)
        if callee in KEYWORD_SET or (first and first.group(0) in KEYWORD_SET and
                                     first.group(0) not in ('None', 'True', 'False')):
            continue
        return p, callee
    return None


def _split_args(text, p, offset):
    """Raw argument texts from the '(' at p up to (and through) the current argument."""
    segs = []
    start = p + 1
    depth = 0
    for i, c in _code_scan(text, p + 1, offset):
        if c in '([{':
            depth += 1
        elif c in ')]}':
            depth -= 1
        elif c == ',' and depth == 0:
            segs.append(text[start:i])
            start = i + 1
    # extend the current argument to its end on the cursor line
    le = text.find('\n', offset)
    if le == -1:
        le = len(text)
    end = le
    depth = 0
    for i, c in _code_scan(text, offset, le):
        if c in '([{':
            depth += 1
        elif c in ')]}':
            if depth == 0:
                end = i
                break
            depth -= 1
        elif c == ',' and depth == 0:
            end = i
            break
    segs.append(text[start:end])
    return segs


def _classify_arg(seg):
    t = seg.strip()
    if t.startswith('**'):
        return ('dstar', None)
    if t.startswith('*'):
        return ('star', None)
    m = re.match(r'([A-Za-z_]\w*)\s*=(?!=)', t)
    if m:
        return ('kw', m.group(1))
    return ('pos', None)


def _param_index(params, args):
    pos_params = [i for i, p in enumerate(params) if p[0] in ('posonly', 'pos')]
    var = next((i for i, p in enumerate(params) if p[0] == 'var'), None)
    kwv = next((i for i, p in enumerate(params) if p[0] == 'kw'), None)
    npos = 0
    star_seen = False
    r = None
    for kind, name in args:
        if kind == 'pos':
            if star_seen:
                r = None
            elif npos < len(pos_params):
                r = pos_params[npos]
            else:
                r = var
            npos += 1
        elif kind == 'star':
            r = pos_params[npos] if (not star_seen and npos < len(pos_params)) else var
            star_seen = True
        elif kind == 'dstar':
            r = kwv
        else:
            m = [i for i, p in enumerate(params) if p[1] == name and p[0] in ('pos', 'kwonly')]
            r = m[0] if m else kwv
    return r


def _unparse(n):
    try:
        return ast.unparse(n)
    except Exception:
        return '...'


def _ast_params(fn, skip_first, py_fn=None):
    a = fn.args
    posonly = list(getattr(a, 'posonlyargs', []))
    allpos = posonly + list(a.args)
    defs = [None] * (len(allpos) - len(a.defaults)) + list(a.defaults)
    pydef, pyann = {}, {}
    if py_fn is not None:
        pa = py_fn.args
        pp = list(getattr(pa, 'posonlyargs', [])) + list(pa.args)
        for p_, d_ in zip(pp[len(pp) - len(pa.defaults):], pa.defaults):
            pydef[p_.arg] = d_
        for p_, d_ in zip(pa.kwonlyargs, pa.kw_defaults):
            if d_ is not None:
                pydef[p_.arg] = d_
        for p_ in pp + list(pa.kwonlyargs) + [x for x in (pa.vararg, pa.kwarg) if x]:
            if p_.annotation is not None:
                pyann[p_.arg] = p_.annotation

    def fmt(p, d, star=''):
        t = star + p.arg
        ann = p.annotation if p.annotation is not None else pyann.get(p.arg)
        if ann is not None:
            t += ': ' + _unparse(ann)
        if d is not None and isinstance(d, ast.Constant) and d.value is Ellipsis and \
                p.arg in pydef:
            d = pydef[p.arg]
        if d is not None:
            t += '=' + _unparse(d)
        return t

    out = []
    for i, (p, d) in enumerate(zip(allpos, defs)):
        if i == 0 and skip_first:
            continue
        out.append(('posonly' if i < len(posonly) else 'pos', p.arg, fmt(p, d)))
    if a.vararg:
        out.append(('var', a.vararg.arg, fmt(a.vararg, None, '*')))
    for p, d in zip(a.kwonlyargs, a.kw_defaults):
        out.append(('kwonly', p.arg, fmt(p, d)))
    if a.kwarg:
        out.append(('kw', a.kwarg.arg, fmt(a.kwarg, None, '**')))
    return out


def _mk_sig(name, params, returns, doc, key):
    desc = 'def %s(%s)' % (name, ', '.join(p[2] for p in params))
    if returns:
        desc += ' -> ' + returns
    return {'key': key, 'name': name, 'params': params, 'description': desc,
            'docstring': doc or ''}


def _real_sig(obj, name, is_class=False):
    try:
        sig = inspect.signature(obj)
    except Exception:
        return None
    kinds = {inspect.Parameter.POSITIONAL_ONLY: 'posonly',
             inspect.Parameter.POSITIONAL_OR_KEYWORD: 'pos',
             inspect.Parameter.VAR_POSITIONAL: 'var',
             inspect.Parameter.KEYWORD_ONLY: 'kwonly',
             inspect.Parameter.VAR_KEYWORD: 'kw'}
    params = []
    for p in sig.parameters.values():
        k = kinds[p.kind]
        t = ('*' if k == 'var' else '**' if k == 'kw' else '') + p.name
        if p.annotation is not p.empty:
            t += ': ' + (p.annotation if isinstance(p.annotation, str)
                         else inspect.formatannotation(p.annotation))
        if p.default is not p.empty:
            t += '=' + repr(p.default)
        params.append((k, p.name, t))
    ret = None
    if not is_class and sig.return_annotation is not sig.empty:
        ra = sig.return_annotation
        ret = ra if isinstance(ra, str) else inspect.formatannotation(ra)
    try:
        doc = inspect.getdoc(obj) or ''
    except Exception:
        doc = ''
    return _mk_sig(name, params, ret, doc, ('', 0, 0))


def _func_sigs(engine, nav, fv, name=None, doc=None, is_class=False):
    node = fv.node
    if isinstance(node, ast.Lambda):
        ctx = fv.scope.ctx if fv.scope else nav.ctx
        return [_mk_sig('<lambda>', _ast_params(node, False), None, '',
                        (nav.rel(ctx.path), node.lineno, node.col_offset))]
    fscope = fv.scope
    if fscope is None or not isinstance(node, FUNC_NODES):
        return []
    parent = fscope.parent
    skip = parent is not None and parent.kind == 'class' and \
        'staticmethod' not in _deco_names(node)
    stubs = engine.stub_funcs(fscope)
    if stubs:
        entries = [(s.node, node, s.ctx) for s in stubs]
    else:
        ovs = engine.py_overloads(fscope)
        entries = [(o.node, None, o.ctx) for o in ovs] or [(node, None, fscope.ctx)]
    if doc is None:
        doc = ast.get_docstring(node) or ''
        if not doc:
            for sn, _, _ in entries:
                doc = ast.get_docstring(sn) or doc
    out = []
    for sn, pyn, sctx in entries:
        params = _ast_params(sn, skip, pyn)
        rnode = sn.returns if sn.returns is not None else (pyn.returns if pyn is not None
                                                            else None)
        ret = None if is_class or rnode is None else _unparse(rnode)
        out.append(_mk_sig(name or sn.name, params, ret, doc,
                           (nav.rel(fscope.ctx.path), sn.lineno, sn.col_offset)))
    return out


def _dataclass_params(engine, cls, seen=None):
    seen = seen if seen is not None else set()
    if cls.node is None or cls.scope is None or id(cls.node) in seen:
        return []
    seen.add(id(cls.node))
    params = []
    for bv in reversed(engine._class_bases(cls)):
        if bv.node is not None and 'dataclass' in _deco_names(bv.node):
            for p in _dataclass_params(engine, bv, seen):
                params = [x for x in params if x[1] != p[1]] + [p]
    for st in cls.node.body:
        if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
            if 'ClassVar' in _unparse(st.annotation):
                continue
            t = '%s: %s' % (st.target.id, _unparse(st.annotation))
            if st.value is not None:
                v = st.value
                if isinstance(v, ast.Call) and _dotted(v.func) in ('field', 'dataclasses.field'):
                    dv = next((k.value for k in v.keywords if k.arg == 'default'), None)
                    df = next((k.value for k in v.keywords if k.arg == 'default_factory'),
                              None)
                    if dv is not None:
                        t += '=' + _unparse(dv)
                    elif df is not None:
                        t += '=<factory>'
                else:
                    t += '=' + _unparse(v)
            params = [x for x in params if x[1] != st.target.id] + \
                [('pos', st.target.id, t)]
    return params


def _val_sigs(engine, nav, v):
    if v.kind == 'function':
        if v.node is not None:
            return _func_sigs(engine, nav, v)
        if v.obj is not None:
            obj = v.obj
            if isinstance(obj, (staticmethod, classmethod)):
                obj = obj.__func__
            s = _real_sig(obj, getattr(obj, '__name__', '?'))
            return [s] if s else []
        return []
    if v.kind == 'class':
        if v.node is not None and v.scope is not None:
            name = v.node.name
            cdoc = ast.get_docstring(v.node) or ''
            path = nav.rel(v.scope.ctx.path)
            for fv in engine.get_attr_multi(v, '__init__'):
                if fv.kind == 'function' and fv.node is not None and \
                        isinstance(fv.node, FUNC_NODES):
                    doc = cdoc or ast.get_docstring(fv.node) or ''
                    return _func_sigs(engine, nav, fv, name=name, doc=doc, is_class=True)
            if 'dataclass' in _deco_names(v.node):
                return [_mk_sig(name, _dataclass_params(engine, v), None, cdoc,
                                (path, v.node.lineno, v.node.col_offset))]
            for fv in engine.get_attr_multi(v, '__new__'):
                if fv.kind == 'function' and fv.node is not None and \
                        isinstance(fv.node, FUNC_NODES):
                    return _func_sigs(engine, nav, fv, name=name, doc=cdoc, is_class=True)
            return [_mk_sig(name, [], None, cdoc, (path, v.node.lineno, v.node.col_offset))]
        if v.obj is not None:
            s = _real_sig(v.obj, getattr(v.obj, '__name__', '?'), is_class=True)
            return [s] if s else []
        return []
    if v.kind == 'instance' and v.cls is not None:
        if v.cls.obj is not None and not v.has_sample:
            return []
        res = []
        for fv in engine.get_attr_multi(v, '__call__'):
            if fv.kind == 'function' and fv.node is not None:
                res.extend(_func_sigs(engine, nav, fv))
        return res
    return []


def signatures(path, line, col, project=None):
    text, lines = _load_lines(path, line, col)
    offset = sum(len(l) + 1 for l in lines[:line - 1]) + col
    if _lex_state(text, offset) == 'comment':
        return []
    cc = _call_context(text, offset)
    if cc is None:
        return []
    p, callee = cc
    pl = text.count('\n', 0, p) + 1
    pc = p - (text.rfind('\n', 0, p) + 1)
    root = _project_root(path, project)
    engine, ctx = _setup(path, lines, root, line)
    nav = Navigator(engine, ctx, root)
    try:
        expr = ast.parse(callee, mode='eval').body
    except SyntaxError:
        return []
    inner = scope_chain(ctx, pl, pc)[-1]
    try:
        vals = engine.infer_multi(expr, inner, (pl, _char_to_byte(lines[pl - 1], pc)))
    except RecursionError:
        vals = []
    args = [_classify_arg(s) for s in _split_args(text, p, offset)]
    sigs = []
    seen = set()
    for v in vals:
        try:
            for s in _val_sigs(engine, nav, v):
                k = (s['key'], s['description'])
                if k in seen:
                    continue
                seen.add(k)
                sigs.append(s)
        except RecursionError:
            continue
    sigs.sort(key=lambda s: s['key'][:2])
    out = []
    for s in sigs:
        out.append({'name': s['name'], 'params': [x[2] for x in s['params']],
                    'index': _param_index(s['params'], args),
                    'description': s['description'], 'docstring': s['docstring']})
    return out


# ---------------------------------------------------------------------------
# References
# ---------------------------------------------------------------------------

def _occurrences(ctx, word):
    out = {}
    lines = ctx.lines
    wb = len(word.encode('utf-8'))

    def add(line, col, isdef, is_byte=True):
        if line < 1 or line > len(lines):
            return
        text = lines[line - 1]
        c = _byte_to_char(text, col) if is_byte else col
        if text[c:c + len(word)] != word:
            return
        key = (line, c)
        out[key] = out.get(key, False) or isdef

    for n in ast.walk(ctx.tree):
        if isinstance(n, ast.Name):
            if n.id == word:
                add(n.lineno, n.col_offset, isinstance(n.ctx, ast.Store))
        elif isinstance(n, ast.Attribute):
            if n.attr == word and getattr(n, 'end_lineno', None):
                add(n.end_lineno, n.end_col_offset - wb, isinstance(n.ctx, ast.Store))
        elif isinstance(n, SCOPE_NODES):
            if n.name == word:
                try:
                    add(n.lineno, _name_col(ctx, n), True, False)
                except Exception:
                    pass
        elif isinstance(n, ast.arg):
            if n.arg == word:
                add(n.lineno, n.col_offset, True)
        elif isinstance(n, ast.keyword):
            if n.arg == word and getattr(n, 'lineno', None):
                add(n.lineno, n.col_offset, False)
        elif isinstance(n, ast.ExceptHandler):
            if n.name == word:
                text = lines[n.lineno - 1]
                m = re.search(r'\bas\s+(%s)\b' % re.escape(word), text)
                if m:
                    add(n.lineno, m.start(1), True, False)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            try:
                mod_parts, entries = import_layout(ctx, n)
            except Exception:
                continue
            for dotted, l, c in mod_parts:
                if dotted.split('.')[-1] == word:
                    add(l, c, False, False)
            for al, parts, asn in entries:
                if asn is not None and al.asname == word:
                    add(asn[0], asn[1], True, False)
                for k, (dotted, l, c) in enumerate(parts):
                    if dotted.split('.')[-1] != word:
                        continue
                    if isinstance(n, ast.Import):
                        isdef = k == 0 and not al.asname
                    else:
                        isdef = not al.asname
                    add(l, c, isdef, False)
    return out


def _ref_key(d):
    if d.get('full_name'):
        return (d.get('module_path', ''), d['full_name'])
    return (d.get('module_path', ''), d.get('line'), d.get('column'))


def references(path, line, col, scope='file', project=None):
    text, lines = _load_lines(path, line, col)
    word, s, e = _word_at(text, lines, line, col)
    root = _project_root(path, project)
    engine, ctx = _setup(path, lines, root, line)
    nav = Navigator(engine, ctx, root, follow=True)
    try:
        tdefs = _resolve_at('goto', engine, ctx, nav, line, s, e, word)
    except RecursionError:
        tdefs = []
    keys = set(_ref_key(d) for d in tdefs)
    if not keys:
        return []
    files = [ctx.path]
    if scope == 'project':
        for f in _project_files(root):
            f = os.path.abspath(f)
            if f != ctx.path:
                files.append(f)
    results = {}
    pat = re.compile(r'\b%s\b' % re.escape(word))
    for f in files:
        if f == ctx.path:
            fctx = ctx
        else:
            try:
                with open(f, 'rb') as fh:
                    if not pat.search(fh.read().decode('utf-8', errors='replace')):
                        continue
            except OSError:
                continue
            fctx = engine.load_ctx(f)
            if fctx is None:
                continue
        if not keys and fctx is not ctx:
            continue
        fnav = Navigator(engine, fctx, root, follow=True)
        for (l, c), isdef in _occurrences(fctx, word).items():
            if fctx is ctx and l == line and c == s:
                ok = True
            else:
                try:
                    ds = _resolve_at('goto', engine, fctx, fnav, l, c, c + len(word), word)
                except Exception:
                    continue
                dk = set(_ref_key(d) for d in ds)
                ok = bool(keys & dk) if keys else not dk
            if ok:
                mp = nav.rel(fctx.path)
                results[(mp, l, c)] = {'module_path': mp, 'line': l, 'column': c,
                                       'is_definition': isdef}
    if (nav.rel(ctx.path), line, s) not in results:
        occ = _occurrences(ctx, word)
        mp = nav.rel(ctx.path)
        results[(mp, line, s)] = {'module_path': mp, 'line': line, 'column': s,
                                  'is_definition': occ.get((line, s), False)}
    return [results[k] for k in sorted(results)]


# ---------------------------------------------------------------------------
# Search / names
# ---------------------------------------------------------------------------

def _searchable(ctx):
    out = []

    def walk(scope, top):
        for bl in scope.bindings.values():
            for b in bl:
                if b.kind in ('def', 'class'):
                    out.append(b)
                    sub = ctx.scopes.get(b.node)
                    if b.kind == 'class' and sub is not None:
                        walk(sub, False)
                elif top and b.kind in ('assign', 'annassign'):
                    out.append(b)
    walk(ctx.root, True)
    return out


def search(query, project=None):
    root = _project_root(None, project)
    engine = Engine(root)
    q = query.lower()
    res = {}
    for f in _project_files(root):
        ctx = engine.load_ctx(f)
        if ctx is None:
            continue
        nav = Navigator(engine, ctx, root)
        for b in _searchable(ctx):
            nl = b.name.lower()
            if q not in nl:
                continue
            rank = 0 if nl == q else (1 if nl.startswith(q) else 2)
            try:
                d = nav.binding_def(b)
            except RecursionError:
                continue
            if d is None:
                continue
            d = dict(d)
            d.pop('docstring', None)
            k = (d['module_path'], d['line'], d['column'], d['name'])
            if k not in res:
                res[k] = (rank, d)
    items = sorted(res.values(), key=lambda t: (t[0], t[1]['module_path'], t[1]['line'],
                                                t[1]['column']))
    return [d for _, d in items]


def names(path, all_scopes=False, project=None):
    text, lines = _load_lines(path)
    root = _project_root(path, project)
    engine, ctx = _setup(path, lines, root)
    nav = Navigator(engine, ctx, root)
    scopes = list(ctx.scopes.values()) if all_scopes else [ctx.root]
    res = {}
    for sc in scopes:
        for bl in sc.bindings.values():
            for b in bl:
                try:
                    d = nav.binding_def(b)
                except RecursionError:
                    continue
                if d is None:
                    continue
                d = dict(d)
                d['is_definition'] = True
                k = (d['line'], d['column'], d['name'])
                res.setdefault(k, d)
    return [res[k] for k in sorted(res)]


USAGE = (
    'usage: python sith.py complete <file> <line> <col> [--fuzzy] [--project DIR]\n'
    '       python sith.py infer <file> <line> <col> [--project DIR]\n'
    '       python sith.py goto <file> <line> <col> [--follow-imports] [--project DIR]\n'
    '       python sith.py signatures <file> <line> <col> [--project DIR]\n'
    '       python sith.py references <file> <line> <col> [--scope file|project] '
    '[--project DIR]\n'
    '       python sith.py search <query> [--project DIR]\n'
    '       python sith.py names <file> [--all-scopes] [--project DIR]\n')

ARITY = {'complete': 4, 'infer': 4, 'goto': 4, 'signatures': 4, 'references': 4,
         'search': 2, 'names': 2}


def main(argv):
    args = list(argv)
    project = None
    fuzzy = False
    follow = False
    all_scopes = False
    scope = 'file'
    rest = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ('--project', '--scope') and i + 1 < len(args):
            if a == '--project':
                project = args[i + 1]
            else:
                scope = args[i + 1]
            i += 2
            continue
        if a.startswith('--project='):
            project = a.split('=', 1)[1]
        elif a.startswith('--scope='):
            scope = a.split('=', 1)[1]
        elif a == '--fuzzy':
            fuzzy = True
        elif a == '--follow-imports':
            follow = True
        elif a == '--all-scopes':
            all_scopes = True
        else:
            rest.append(a)
        i += 1
    if not rest or rest[0] not in ARITY or len(rest) != ARITY[rest[0]] or \
            scope not in ('file', 'project'):
        sys.stderr.write(USAGE)
        return 1
    mode = rest[0]
    line = col = None
    if ARITY[mode] == 4:
        try:
            line = int(rest[2])
            col = int(rest[3])
        except ValueError:
            sys.stderr.write('error: line and column must be integers\n')
            return 1
    if project is not None and not os.path.isdir(project):
        sys.stderr.write('error: project directory not found: %s\n' % project)
        return 1
    try:
        if mode == 'complete':
            out = {'completions': complete(rest[1], line, col, fuzzy, project)}
        elif mode == 'signatures':
            out = {'signatures': signatures(rest[1], line, col, project)}
        elif mode == 'references':
            out = {'references': references(rest[1], line, col, scope, project)}
        elif mode == 'search':
            out = {'results': search(rest[1], project)}
        elif mode == 'names':
            out = {'names': names(rest[1], all_scopes, project)}
        else:
            out = {'definitions': navigate(mode, rest[1], line, col, project, follow)}
    except UsageError as e:
        sys.stderr.write('error: %s\n' % e)
        return 1
    sys.__stdout__.write(json.dumps(out, separators=(',', ':')) + '\n')
    sys.__stdout__.flush()
    return 0


if __name__ == '__main__':
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
    _stdout = sys.stdout
    try:
        code = main(sys.argv[1:])
    except Exception as exc:  # pragma: no cover - last resort
        sys.stdout = _stdout
        sys.stderr.write('error: %s\n' % exc)
        code = 1
    sys.exit(code)
