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
import json
import os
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

SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
COMP_NODES = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


class SithError(Exception):
    pass


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

class ModuleVal(object):
    def __init__(self, name, rt=None, ctx=None):
        self.name = name
        self.rt = rt
        self.ctx = ctx


class ClassVal(object):
    def __init__(self, name, node=None, scope=None, rt=None):
        self.name = name
        self.node = node
        self.scope = scope
        self.rt = rt


class FuncVal(object):
    def __init__(self, name, node=None, scope=None, rt=None):
        self.name = name
        self.node = node
        self.scope = scope
        self.rt = rt


class InstanceVal(object):
    def __init__(self, cls):
        self.cls = cls


class RtAttr(object):
    """Lazy reference to a runtime attribute."""

    def __init__(self, owner, name):
        self.owner = owner
        self.name = name


def inst_rt(t):
    return InstanceVal(ClassVal(t.__name__, rt=t))


def rt_value(obj):
    try:
        if inspect.ismodule(obj):
            return ModuleVal(obj.__name__, rt=obj)
        if inspect.isclass(obj):
            return ClassVal(getattr(obj, '__name__', '?'), rt=obj)
        if inspect.isroutine(obj) or isinstance(
                obj, (types.MethodWrapperType, types.BuiltinMethodType)):
            return FuncVal(getattr(obj, '__name__', '?'), rt=obj)
        if inspect.isdatadescriptor(obj):
            return None
        return inst_rt(type(obj))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Tolerant parsing
# ---------------------------------------------------------------------------

def indent_len(line):
    return len(line) - len(line.lstrip(' \t'))


def logical_groups(lines):
    """Group physical lines into logical lines (start, end, unclosed)."""
    groups = []
    depth = 0
    in_str = None
    start = 0
    start_indent = 0
    for idx, line in enumerate(lines):
        if idx == start:
            start_indent = indent_len(line)
        elif depth > 0 and in_str is None:
            st = line.strip()
            if st and not st.startswith('#'):
                ind = indent_len(line)
                if ind <= start_indent and st[0] not in ')]}':
                    groups.append((start, idx - 1, True))
                    depth = 0
                    start = idx
                    start_indent = ind
        j = 0
        cont = False
        n = len(line)
        rlen = len(line.rstrip())
        while j < n:
            c = line[j]
            if in_str:
                if c == '\\':
                    j += 2
                    continue
                if line.startswith(in_str, j):
                    j += len(in_str)
                    in_str = None
                    continue
                j += 1
                continue
            if c == '#':
                break
            if c in '"\'':
                if line.startswith(c * 3, j):
                    in_str = c * 3
                    j += 3
                    continue
                k = j + 1
                while k < n:
                    if line[k] == '\\':
                        k += 2
                        continue
                    if line[k] == c:
                        break
                    k += 1
                j = k + 1
                continue
            if c in '([{':
                depth += 1
            elif c in ')]}':
                depth = max(0, depth - 1)
            elif c == '\\' and j == rlen - 1:
                cont = True
            j += 1
        if in_str is None and depth == 0 and not cont:
            groups.append((start, idx, False))
            start = idx + 1
    if start < len(lines):
        groups.append((start, len(lines) - 1, True))
    return groups


_DEF_RE = re.compile(r'^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)')
_CLASS_RE = re.compile(r'^\s*class\s+([A-Za-z_]\w*)')


def tolerant_parse(lines, cursor_line=None):
    src = '\n'.join(lines)
    try:
        return ast.parse(src), list(lines)
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        pass
    groups = logical_groups(lines)
    line_group = [0] * len(lines)
    for gi, (s, e, _) in enumerate(groups):
        for k in range(s, e + 1):
            line_group[k] = gi
    patched = list(lines)
    done = set()

    def next_indent(after):
        for k in range(after + 1, len(lines)):
            st = lines[k].strip()
            if st and not st.startswith('#'):
                return indent_len(lines[k])
        return -1

    def patch(gi):
        done.add(gi)
        s, e, _ = groups[gi]
        first = lines[s]
        ind = first[:indent_len(first)]
        block = next_indent(e) > len(ind)
        m = _DEF_RE.match(first)
        mc = _CLASS_RE.match(first)
        if m:
            rep = ind + 'def %s():' % m.group(1) + ('' if block else ' pass')
        elif mc:
            rep = ind + 'class %s:' % mc.group(1) + ('' if block else ' pass')
        elif not first.strip():
            rep = first
        else:
            rep = ind + ('if 1:' if block else 'pass')
        patched[s] = rep
        for k in range(s + 1, e + 1):
            patched[k] = ''

    for gi, g in enumerate(groups):
        if g[2]:
            patch(gi)
    for _ in range(300):
        try:
            return ast.parse('\n'.join(patched)), patched
        except SyntaxError as e:
            ln = e.lineno
        except Exception:
            break
        if not ln:
            ln = len(patched)
        idx = min(max(ln - 1, 0), len(patched) - 1)
        gi = line_group[idx]
        while gi >= 0:
            s, e, _ = groups[gi]
            if gi in done:
                gi -= 1
                continue
            if all((not lines[k].strip()) or lines[k].strip().startswith('#')
                   for k in range(s, e + 1)):
                gi -= 1
                continue
            break
        if gi < 0:
            break
        patch(gi)
    return ast.parse(''), patched


# ---------------------------------------------------------------------------
# Scopes and bindings
# ---------------------------------------------------------------------------

class Binding(object):
    __slots__ = ('name', 'kind', 'node', 'lineno', 'col', 'scope', 'data')

    def __init__(self, name, kind, node, lineno, scope, col=0, **data):
        self.name = name
        self.kind = kind
        self.node = node
        self.lineno = lineno
        self.col = col
        self.scope = scope
        self.data = data


class Scope(object):
    def __init__(self, node, parent, kind, ctx):
        self.node = node
        self.parent = parent
        self.kind = kind  # module, class, function, lambda, comp
        self.ctx = ctx
        self._bindings = None

    @property
    def bindings(self):
        if self._bindings is None:
            self._bindings = BindingCollector(self).collect()
        return self._bindings


_scope_cache = {}


def get_scope(node, parent, kind):
    key = id(node)
    sc = _scope_cache.get(key)
    if sc is None:
        sc = Scope(node, parent, kind, parent.ctx)
        _scope_cache[key] = sc
    return sc


def iter_nodes(roots):
    """DFS over nodes, not descending into nested scopes."""
    stack = list(reversed(list(roots)))
    while stack:
        n = stack.pop()
        yield n
        if isinstance(n, SCOPE_NODES):
            continue
        children = list(ast.iter_child_nodes(n))
        stack.extend(reversed(children))


class BindingCollector(object):
    def __init__(self, scope):
        self.scope = scope
        self.out = []
        self.names = set()

    def add(self, name, kind, node, lineno, col=0, **data):
        self.out.append(Binding(name, kind, node, lineno, self.scope, col, **data))
        self.names.add(name)

    def collect(self):
        sc = self.scope
        node = sc.node
        if sc.kind in ('function', 'lambda'):
            self.add_params(node)
            if sc.kind == 'function':
                self.walk_body(node.body)
        elif sc.kind in ('class', 'module'):
            self.walk_body(node.body)
        elif sc.kind == 'comp':
            for gen in node.generators:
                self.add_target(gen.target, 'for', (), iter=gen.iter)
        self.out.sort(key=lambda b: (b.lineno, b.col))
        return self.out

    def add_params(self, fn):
        a = fn.args
        pos = list(getattr(a, 'posonlyargs', [])) + list(a.args)
        defaults = list(a.defaults)
        dstart = len(pos) - len(defaults)
        line = fn.lineno
        for i, arg in enumerate(pos):
            d = defaults[i - dstart] if i >= dstart else None
            self.add(arg.arg, 'param', arg, line, index=i, arg=arg, default=d)
        if a.vararg:
            self.add(a.vararg.arg, 'param', a.vararg, line, index=-1,
                     arg=a.vararg, star='*')
        for arg, d in zip(a.kwonlyargs, a.kw_defaults):
            self.add(arg.arg, 'param', arg, line, index=-1, arg=arg, default=d)
        if a.kwarg:
            self.add(a.kwarg.arg, 'param', a.kwarg, line, index=-1,
                     arg=a.kwarg, star='**')

    def add_target(self, t, kind, path, **data):
        if isinstance(t, ast.Name):
            self.add(t.id, kind, t, t.lineno, t.col_offset, path=path, **data)
        elif isinstance(t, (ast.Tuple, ast.List)):
            for i, e in enumerate(t.elts):
                self.add_target(e, kind, path + (i,), **data)
        elif isinstance(t, ast.Starred):
            self.add_target(t.value, kind, path + ('*',), **data)

    def scan_walrus(self, nodes):
        for n in iter_nodes([x for x in nodes if x is not None]):
            if isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name):
                self.add(n.target.id, 'assign', n.target, n.target.lineno,
                         n.target.col_offset, path=(), value=n.value)

    def walk_body(self, stmts):
        for st in stmts:
            self.walk_stmt(st)

    def walk_stmt(self, st):
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self.add(st.name, 'def', st, st.lineno, st.col_offset)
        elif isinstance(st, ast.ClassDef):
            self.add(st.name, 'class', st, st.lineno, st.col_offset)
        elif isinstance(st, ast.Assign):
            for t in st.targets:
                self.add_target(t, 'assign', (), value=st.value)
            self.scan_walrus([st.value])
        elif isinstance(st, ast.AnnAssign):
            if isinstance(st.target, ast.Name):
                self.add(st.target.id, 'annassign', st.target, st.target.lineno,
                         st.target.col_offset, value=st.value,
                         annotation=st.annotation)
        elif isinstance(st, ast.AugAssign):
            if isinstance(st.target, ast.Name) and st.target.id not in self.names:
                self.add(st.target.id, 'aug', st.target, st.target.lineno,
                         st.target.col_offset)
        elif isinstance(st, (ast.For, ast.AsyncFor)):
            self.scan_walrus([st.iter])
            self.add_target(st.target, 'for', (), iter=st.iter)
            self.walk_body(st.body)
            self.walk_body(st.orelse)
        elif isinstance(st, (ast.With, ast.AsyncWith)):
            for item in st.items:
                self.scan_walrus([item.context_expr])
                if item.optional_vars is not None:
                    self.add_target(item.optional_vars, 'with', (),
                                    ctx=item.context_expr)
            self.walk_body(st.body)
        elif isinstance(st, ast.Import):
            for a in st.names:
                if a.asname:
                    self.add(a.asname, 'import', st, st.lineno, st.col_offset,
                             module=a.name, full=a.name)
                else:
                    self.add(a.name.split('.')[0], 'import', st, st.lineno,
                             st.col_offset, module=a.name.split('.')[0],
                             full=a.name)
        elif isinstance(st, ast.ImportFrom):
            for a in st.names:
                if a.name == '*':
                    self.add('*', 'star', st, st.lineno, st.col_offset,
                             module=st.module or '', level=st.level or 0)
                else:
                    self.add(a.asname or a.name, 'from', st, st.lineno,
                             st.col_offset, module=st.module or '',
                             level=st.level or 0, attr=a.name)
        elif isinstance(st, (ast.If, ast.While)):
            self.scan_walrus([st.test])
            self.walk_body(st.body)
            self.walk_body(st.orelse)
        elif isinstance(st, (ast.Global, ast.Nonlocal)):
            pass
        else:
            handled = False
            for field in ('body', 'handlers', 'orelse', 'finalbody', 'cases'):
                sub = getattr(st, field, None)
                if not isinstance(sub, list):
                    continue
                handled = True
                for x in sub:
                    if isinstance(x, ast.stmt):
                        self.walk_stmt(x)
                    elif isinstance(x, ast.ExceptHandler):
                        if x.name:
                            self.add(x.name, 'except', x, x.lineno, x.col_offset,
                                     type=x.type)
                        self.walk_body(x.body)
                    elif hasattr(x, 'body'):
                        self.walk_body(x.body)
            if not handled:
                self.scan_walrus([st])


# ---------------------------------------------------------------------------
# Module contexts and resolution
# ---------------------------------------------------------------------------

class ModuleCtx(object):
    def __init__(self, path, lines, cursor_line=None):
        self.path = os.path.abspath(path)
        self.dir = os.path.dirname(self.path)
        self.tree, self.patched = tolerant_parse(lines, cursor_line)
        self.scope = Scope(self.tree, None, 'module', self)


_local_cache = {}
_rt_cache = {}


def read_lines(path):
    with open(path, 'rb') as f:
        data = f.read()
    text = data.decode('utf-8')
    if text.startswith('\ufeff'):
        text = text[1:]
    lines = text.split('\n')
    return [l[:-1] if l.endswith('\r') else l for l in lines]


def load_local(path):
    path = os.path.abspath(path)
    if path in _local_cache:
        return _local_cache[path]
    _local_cache[path] = None
    try:
        ctx = ModuleCtx(path, read_lines(path))
    except Exception:
        ctx = None
    _local_cache[path] = ctx
    return ctx


def find_local(dotted, base):
    parts = [p for p in dotted.split('.') if p]
    if not parts:
        init = os.path.join(base, '__init__.py')
        return init if os.path.isfile(init) else None
    path = base
    for i, p in enumerate(parts):
        if i == len(parts) - 1:
            f = os.path.join(path, p + '.py')
            if os.path.isfile(f):
                return f
            d = os.path.join(path, p, '__init__.py')
            if os.path.isfile(d):
                return d
            return None
        nxt = os.path.join(path, p)
        if not os.path.isdir(nxt):
            return None
        path = nxt
    return None


def import_rt(name):
    if not name:
        return None
    if name in _rt_cache:
        return _rt_cache[name]
    _rt_cache[name] = None
    mod = None
    try:
        with contextlib.redirect_stdout(sys.stderr):
            mod = importlib.import_module(name)
    except BaseException:
        mod = None
    _rt_cache[name] = mod
    return mod


def resolve_module_val(dotted, ctx, level=0):
    if level > 0:
        base = ctx.dir
        for _ in range(level - 1):
            base = os.path.dirname(base)
        path = find_local(dotted, base)
        if path:
            lc = load_local(path)
            if lc is not None:
                return ModuleVal(dotted.split('.')[-1] if dotted else
                                 os.path.basename(base), ctx=lc)
        return None
    if not dotted:
        return None
    path = find_local(dotted, ctx.dir)
    if path:
        if os.path.abspath(path) == ctx.path:
            return ModuleVal(dotted, ctx=ctx)
        lc = load_local(path)
        if lc is not None:
            return ModuleVal(dotted, ctx=lc)
    rt = import_rt(dotted)
    if rt is not None:
        return ModuleVal(dotted, rt=rt)
    return None


def resolve_from(module, level, attr, ctx):
    mv = resolve_module_val(module, ctx, level)
    if mv is not None:
        items = get_attrs(mv)
        if attr in items:
            return item_value(items[attr])
    sub = (module + '.' + attr) if module else attr
    return resolve_module_val(sub, ctx, level)


# ---------------------------------------------------------------------------
# Visibility / lookup
# ---------------------------------------------------------------------------

_visible_cache = {}
_visible_progress = set()


def public_items(items):
    return dict((n, v) for n, v in items.items() if not n.startswith('_'))


def visible_items(scope, line):
    """name -> item for bindings in `scope` (filtered by line if given)."""
    key = (id(scope), line)
    if key in _visible_cache:
        return _visible_cache[key]
    if key in _visible_progress:
        return {}
    _visible_progress.add(key)
    res = {}
    try:
        for b in scope.bindings:
            if line is not None and b.lineno > line:
                continue
            if b.kind == 'star':
                mv = resolve_module_val(b.data['module'], scope.ctx,
                                        b.data['level'])
                if mv is not None:
                    res.update(public_items(get_attrs(mv)))
                continue
            res[b.name] = b
    finally:
        _visible_progress.discard(key)
    _visible_cache[key] = res
    return res


_builtin_items = None


def builtin_items():
    global _builtin_items
    if _builtin_items is None:
        _builtin_items = dict((n, RtAttr(builtins, n)) for n in dir(builtins)
                              if n not in KEYWORD_SET)
    return _builtin_items


def lookup(name, scope, line):
    """Inference-time lookup (position filter reset after first function)."""
    s = scope
    first = True
    filt = True
    while s is not None:
        if s.kind in ('comp', 'lambda'):
            items = visible_items(s, None)
            if name in items:
                return items[name]
            s = s.parent
            continue
        if s.kind == 'class' and not first:
            s = s.parent
            continue
        items = visible_items(s, line if filt else None)
        if name in items:
            return items[name]
        if s.kind == 'function':
            filt = False
        first = False
        s = s.parent
    return builtin_items().get(name)


def completion_names(scope, line):
    """Visible names at cursor following the spec's scope rules."""
    res = {}

    def add(items):
        for n, it in items.items():
            if n not in res:
                res[n] = it

    s = scope
    while s is not None and s.kind in ('comp', 'lambda'):
        add(visible_items(s, None))
        s = s.parent
    if s is not None:
        add(visible_items(s, line))
        p = s.parent
        while p is not None:
            if p.kind == 'module':
                add(visible_items(p, line))
            elif p.kind in ('function', 'lambda', 'comp'):
                add(visible_items(p, None))
            p = p.parent
    add(builtin_items())
    return res


# ---------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------

_infer_cache = {}
_infer_progress = set()


def item_value(item):
    if item is None:
        return None
    if isinstance(item, Binding):
        return infer_binding(item)
    if isinstance(item, RtAttr):
        try:
            obj = getattr(item.owner, item.name)
        except Exception:
            return None
        return rt_value(obj)
    return item


def infer_binding(b):
    key = id(b)
    if key in _infer_cache:
        return _infer_cache[key]
    if key in _infer_progress:
        return None
    _infer_progress.add(key)
    try:
        v = _infer_binding(b)
    except RecursionError:
        v = None
    finally:
        _infer_progress.discard(key)
    _infer_cache[key] = v
    return v


def unpack(expr, path):
    for p in path:
        if p == '*' or not isinstance(expr, (ast.Tuple, ast.List)):
            return None
        if any(isinstance(e, ast.Starred) for e in expr.elts):
            return None
        if p >= len(expr.elts):
            return None
        expr = expr.elts[p]
    return expr


def class_of_scope(scope):
    return ClassVal(scope.node.name, node=scope.node, scope=scope.parent)


def _infer_binding(b):
    k = b.kind
    s = b.scope
    d = b.data
    if k == 'def':
        return FuncVal(b.name, node=b.node, scope=s)
    if k == 'class':
        return ClassVal(b.name, node=b.node, scope=s)
    if k == 'import':
        if d['full'] != d['module']:
            resolve_module_val(d['full'], s.ctx)
        mv = resolve_module_val(d['module'], s.ctx)
        return mv if mv is not None else ModuleVal(d['module'])
    if k == 'from':
        return resolve_from(d['module'], d['level'], d['attr'], s.ctx)
    if k == 'assign':
        e = unpack(d['value'], d.get('path', ()))
        if e is None:
            return None
        return infer_expr(e, s, b.lineno)
    if k == 'annassign':
        if d.get('value') is not None:
            v = infer_expr(d['value'], s, b.lineno)
            if v is not None:
                return v
        return infer_annotation(d.get('annotation'), s, b.lineno)
    if k == 'param':
        return infer_param(b)
    if k == 'for':
        if d.get('path'):
            return None
        return infer_iter_elem(d['iter'], s, b.lineno)
    if k == 'except':
        t = d.get('type')
        if t is None:
            return None
        cv = infer_expr(t, s, b.lineno)
        if isinstance(cv, ClassVal):
            return InstanceVal(cv)
        return None
    return None


def infer_param(b):
    d = b.data
    fn = b.scope.node
    parent = b.scope.parent
    star = d.get('star')
    if star == '*':
        return inst_rt(tuple)
    if star == '**':
        return inst_rt(dict)
    arg = d['arg']
    if arg.annotation is not None:
        v = infer_annotation(arg.annotation, parent, fn.lineno)
        if v is not None:
            return v
    if (d.get('index') == 0 and isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
            and parent is not None and parent.kind == 'class'):
        decos = set()
        for dec in fn.decorator_list:
            if isinstance(dec, ast.Name):
                decos.add(dec.id)
            elif isinstance(dec, ast.Attribute):
                decos.add(dec.attr)
        if 'staticmethod' not in decos:
            cv = class_of_scope(parent)
            if 'classmethod' in decos:
                return cv
            return InstanceVal(cv)
    if d.get('default') is not None and parent is not None:
        return infer_expr(d['default'], parent, fn.lineno)
    return None


def infer_annotation(ann, scope, line):
    if ann is None:
        return None
    if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
        try:
            ann = ast.parse(ann.value, mode='eval').body
        except SyntaxError:
            return None
    if isinstance(ann, ast.Constant) and ann.value is None:
        return inst_rt(type(None))
    if isinstance(ann, (ast.Name, ast.Attribute)):
        v = infer_expr(ann, scope, line)
        if isinstance(v, ClassVal):
            return InstanceVal(v)
    return None


def infer_iter_elem(it, scope, line):
    if isinstance(it, (ast.List, ast.Tuple, ast.Set)) and it.elts:
        vals = [infer_expr(e, scope, line) for e in it.elts]
        names = set(type_key(v) for v in vals)
        if len(names) == 1 and None not in names:
            return vals[0]
        return None
    if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) \
            and it.func.id in ('range', 'enumerate', 'zip'):
        if it.func.id == 'range':
            v = infer_expr(it.func, scope, line)
            if isinstance(v, ClassVal) and v.rt is range:
                return inst_rt(int)
        if it.func.id in ('enumerate', 'zip'):
            return inst_rt(tuple)
        return None
    v = infer_expr(it, scope, line)
    if isinstance(v, InstanceVal) and v.cls.rt in (str,):
        return inst_rt(str)
    if isinstance(v, InstanceVal) and v.cls.rt in (bytes,):
        return inst_rt(int)
    return None


def type_key(v):
    if isinstance(v, InstanceVal):
        return ('i', id(v.cls.rt) if v.cls.rt is not None else id(v.cls.node))
    return None


def infer_return(f):
    node = f.node
    if isinstance(node, ast.Lambda):
        sc = get_scope(node, f.scope, 'lambda')
        return infer_expr(node.body, sc, node.lineno)
    sc = get_scope(node, f.scope, 'function')
    for n in iter_nodes(node.body):
        if isinstance(n, ast.Return) and n.value is not None:
            v = infer_expr(n.value, sc, n.lineno)
            if v is not None:
                return v
    return None


def infer_expr(e, scope, line):
    try:
        return _infer_expr(e, scope, line)
    except RecursionError:
        return None


def _infer_expr(e, scope, line):
    if isinstance(e, ast.Constant):
        return inst_rt(type(e.value))
    if isinstance(e, ast.JoinedStr):
        return inst_rt(str)
    if isinstance(e, (ast.List, ast.ListComp)):
        return inst_rt(list)
    if isinstance(e, ast.Tuple):
        return inst_rt(tuple)
    if isinstance(e, (ast.Dict, ast.DictComp)):
        return inst_rt(dict)
    if isinstance(e, (ast.Set, ast.SetComp)):
        return inst_rt(set)
    if isinstance(e, ast.GeneratorExp):
        return inst_rt(types.GeneratorType)
    if isinstance(e, ast.Compare):
        return inst_rt(bool)
    if isinstance(e, ast.Name):
        return item_value(lookup(e.id, scope, line))
    if isinstance(e, ast.Attribute):
        base = infer_expr(e.value, scope, line)
        if base is None:
            return None
        return item_value(get_attrs(base).get(e.attr))
    if isinstance(e, ast.Call):
        f = infer_expr(e.func, scope, line)
        if isinstance(f, ClassVal):
            if f.rt is type and len(e.args) == 1:
                v = infer_expr(e.args[0], scope, line)
                if isinstance(v, InstanceVal):
                    return v.cls
                return None
            return InstanceVal(f)
        if isinstance(f, FuncVal) and f.node is not None:
            key = ('ret', id(f.node))
            if key in _infer_progress:
                return None
            _infer_progress.add(key)
            try:
                return infer_return(f)
            finally:
                _infer_progress.discard(key)
        return None
    if isinstance(e, ast.BinOp):
        l = infer_expr(e.left, scope, line)
        r = infer_expr(e.right, scope, line)
        if isinstance(l, InstanceVal) and l.cls.rt is not None:
            if isinstance(r, InstanceVal) and r.cls.rt is not None:
                lt, rtp = l.cls.rt, r.cls.rt
                if lt is rtp:
                    if lt in (int, bool) and isinstance(e.op, ast.Div):
                        return inst_rt(float)
                    return l
                if {lt, rtp} <= {int, float, bool}:
                    return inst_rt(float)
                if {lt, rtp} <= {int, float, complex, bool}:
                    return inst_rt(complex)
                if lt in (str, bytes) and isinstance(e.op, ast.Mod):
                    return l
                if isinstance(e.op, ast.Mult) and lt in (str, list, tuple, bytes) \
                        and rtp in (int, bool):
                    return l
                if isinstance(e.op, ast.Mult) and rtp in (str, list, tuple, bytes) \
                        and lt in (int, bool):
                    return r
            elif l.cls.rt in (str, bytes) and isinstance(e.op, ast.Mod):
                return l
        return None
    if isinstance(e, ast.UnaryOp):
        if isinstance(e.op, ast.Not):
            return inst_rt(bool)
        v = infer_expr(e.operand, scope, line)
        if isinstance(v, InstanceVal) and v.cls.rt is bool:
            return inst_rt(int)
        return v
    if isinstance(e, ast.BoolOp):
        vals = [infer_expr(v, scope, line) for v in e.values]
        keys = set(type_key(v) for v in vals)
        if len(keys) == 1 and None not in keys:
            return vals[0]
        return None
    if isinstance(e, ast.IfExp):
        v = infer_expr(e.body, scope, line)
        return v if v is not None else infer_expr(e.orelse, scope, line)
    if isinstance(e, ast.NamedExpr):
        return infer_expr(e.value, scope, line)
    if isinstance(e, ast.Lambda):
        return FuncVal('<lambda>', node=e, scope=scope)
    if isinstance(e, ast.Subscript):
        v = infer_expr(e.value, scope, line)
        if isinstance(v, InstanceVal) and v.cls.rt in (str, bytes, list, tuple):
            if isinstance(e.slice, ast.Slice) or v.cls.rt is str:
                return v
            if v.cls.rt is bytes:
                return inst_rt(int)
        return None
    return None


# ---------------------------------------------------------------------------
# Attributes
# ---------------------------------------------------------------------------

def rt_dir(obj):
    try:
        return dict((n, RtAttr(obj, n)) for n in dir(obj))
    except Exception:
        return {}


def class_attrs(cv, seen=None):
    if cv.rt is not None:
        return rt_dir(cv.rt)
    if seen is None:
        seen = set()
    if id(cv.node) in seen or cv.node is None:
        return {}
    seen.add(id(cv.node))
    res = {}
    for base in reversed(cv.node.bases):
        bv = infer_expr(base, cv.scope, cv.node.lineno)
        if isinstance(bv, ClassVal):
            if bv.rt is not None:
                if bv.rt is not object:
                    res.update(rt_dir(bv.rt))
            else:
                res.update(class_attrs(bv, seen))
    cls_scope = get_scope(cv.node, cv.scope, 'class')
    res.update(visible_items(cls_scope, None))
    return res


def local_mro(cv, seen=None):
    if seen is None:
        seen = set()
    if cv.node is None or id(cv.node) in seen:
        return []
    seen.add(id(cv.node))
    out = [cv]
    for base in cv.node.bases:
        bv = infer_expr(base, cv.scope, cv.node.lineno)
        if isinstance(bv, ClassVal) and bv.node is not None:
            out.extend(local_mro(bv, seen))
    return out


_self_attr_cache = {}


def init_attrs(cv):
    res = {}
    for c in local_mro(cv):
        init = None
        for st in c.node.body:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                    and st.name == '__init__':
                init = st
        if init is None:
            continue
        for n, b in self_assignments(c, init).items():
            if n not in res:
                res[n] = b
    return res


def self_assignments(cv, init):
    key = id(init)
    if key in _self_attr_cache:
        return _self_attr_cache[key]
    res = {}
    _self_attr_cache[key] = res
    args = list(getattr(init.args, 'posonlyargs', [])) + list(init.args.args)
    if not args:
        return res
    selfname = args[0].arg
    cls_scope = get_scope(cv.node, cv.scope, 'class')
    fscope = get_scope(init, cls_scope, 'function')

    def handle(t, value, path, kind):
        if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                and t.value.id == selfname:
            if t.attr not in res:
                res[t.attr] = Binding(t.attr, kind, t, t.lineno, fscope,
                                      t.col_offset, value=value, path=path)
        elif isinstance(t, (ast.Tuple, ast.List)):
            for i, el in enumerate(t.elts):
                handle(el, value, path + (i,), kind)

    for n in iter_nodes(init.body):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                handle(t, n.value, (), 'assign')
        elif isinstance(n, ast.AnnAssign):
            if n.value is not None:
                handle(n.target, n.value, (), 'assign')
            elif isinstance(n.target, ast.Attribute):
                t = n.target
                if isinstance(t.value, ast.Name) and t.value.id == selfname \
                        and t.attr not in res:
                    res[t.attr] = Binding(t.attr, 'annassign', t, t.lineno,
                                          fscope, value=None,
                                          annotation=n.annotation)
        elif isinstance(n, ast.AugAssign):
            handle(n.target, None, (), 'aug')
    return res


def get_attrs(val):
    if val is None:
        return {}
    if isinstance(val, ModuleVal):
        if val.rt is not None:
            return rt_dir(val.rt)
        if val.ctx is not None:
            return dict(visible_items(val.ctx.scope, None))
        return {}
    if isinstance(val, ClassVal):
        return class_attrs(val)
    if isinstance(val, InstanceVal):
        cv = val.cls
        if cv.rt is not None:
            return rt_dir(cv.rt)
        res = class_attrs(cv)
        res.update(init_attrs(cv))
        return res
    if isinstance(val, FuncVal):
        if val.rt is not None:
            return rt_dir(val.rt)
        return rt_dir(types.FunctionType)
    return {}


# ---------------------------------------------------------------------------
# Completion
# ---------------------------------------------------------------------------

def describe(name, item):
    if isinstance(item, Binding):
        if item.kind == 'param':
            return 'param', 'param ' + name
        if item.kind == 'import':
            return 'module', 'module ' + name
    val = item_value(item)
    if isinstance(val, ModuleVal):
        return 'module', 'module ' + name
    if isinstance(val, ClassVal):
        return 'class', 'class ' + name
    if isinstance(val, FuncVal):
        return 'function', 'def %s(...)' % name
    if isinstance(val, InstanceVal):
        return 'instance', 'instance of ' + val.cls.name
    return 'statement', 'statement'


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


def sort_key(entry):
    name, is_kw = entry
    if is_kw:
        group = 3
    elif name.startswith('__') and name.endswith('__') and len(name) > 4:
        group = 2
    elif name.startswith('_'):
        group = 1
    else:
        group = 0
    return (group, name.lower(), name)


def in_string_or_comment(text):
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == '#':
            j = text.find('\n', i)
            if j == -1:
                return True
            i = j + 1
            continue
        if c in '"\'':
            triple = text.startswith(c * 3, i)
            q = c * 3 if triple else c
            i += len(q)
            while True:
                if i >= n:
                    return True
                ch = text[i]
                if ch == '\\':
                    i += 2
                    continue
                if not triple and ch == '\n':
                    i += 1
                    break
                if text.startswith(q, i):
                    i += len(q)
                    break
                i += 1
            continue
        i += 1
    return False


def is_ident_char(c):
    return c == '_' or c.isalnum()


def match_bracket_back(s, i):
    """s[i] is a closing bracket; return index of its opener or None."""
    pairs = {')': '(', ']': '[', '}': '{'}
    stack = []
    j = i
    while j >= 0:
        c = s[j]
        if c in pairs:
            stack.append(pairs[c])
        elif c in '([{':
            if not stack or stack[-1] != c:
                return None
            stack.pop()
            if not stack:
                return j
        elif c in '"\'':
            k = s.rfind(c, 0, j)
            if k == -1:
                return None
            j = k
        j -= 1
    return None


def match_string_back(s, i):
    """s[i] is a closing quote; return start index (including prefix)."""
    q = s[i]
    if i >= 2 and s[i - 2:i + 1] == q * 3:
        k = s.rfind(q * 3, 0, i - 2)
        if k == -1:
            return None
        j = k
    else:
        k = i - 1
        while k >= 0:
            if s[k] == q and not (k > 0 and s[k - 1] == '\\'):
                break
            k -= 1
        if k < 0:
            return None
        j = k
    while j > 0 and s[j - 1] in 'rRbBuUfF':
        j -= 1
    return j


def scan_expr(s, dot):
    """Extract the primary expression text ending right before s[dot]."""
    i = dot
    while i > 0 and s[i - 1] in ' \t':
        i -= 1
    end = i
    while i > 0:
        c = s[i - 1]
        if c in ')]}':
            j = match_bracket_back(s, i - 1)
            if j is None:
                return None
            i = j
            if s[i] in '([' and i > 0 and (is_ident_char(s[i - 1]) or
                                           s[i - 1] in ')]"\''):
                continue
            break
        elif c in '"\'':
            j = match_string_back(s, i - 1)
            if j is None:
                return None
            i = j
            break
        elif is_ident_char(c):
            j = i
            while j > 0 and is_ident_char(s[j - 1]):
                j -= 1
            i = j
            k = i
            while k > 0 and s[k - 1] in ' \t':
                k -= 1
            if k > 0 and s[k - 1] == '.':
                i = k - 1
                while i > 0 and s[i - 1] in ' \t':
                    i -= 1
                continue
            break
        else:
            break
    return s[i:end]


class Completer(object):
    def __init__(self, path, lines, line, col, fuzzy):
        self.path = path
        self.lines = lines
        self.line = line
        self.col = col
        self.fuzzy = fuzzy
        self._ctx = None

    @property
    def ctx(self):
        if self._ctx is None:
            self._ctx = ModuleCtx(self.path, self.lines, self.line)
            _local_cache[self._ctx.path] = self._ctx
        return self._ctx

    def cursor_scope(self):
        ctx = self.ctx
        L = self.line
        cur = self.lines[L - 1]
        bcol = len(cur[:self.col].encode('utf-8'))
        if not cur[:self.col].strip():
            cindent = self.col
        else:
            cindent = indent_len(cur)
        patched = ctx.patched

        def contains(node):
            if L < node.lineno:
                return False
            if not node.body:
                return False
            b0 = node.body[0]
            if L == node.lineno:
                return b0.lineno == node.lineno and bcol >= b0.col_offset
            end = getattr(node, 'end_lineno', None) or node.lineno
            if L <= end:
                return True
            for k in range(end + 1, L):
                st = patched[k - 1].strip()
                if st and not st.startswith('#'):
                    return False
            return cindent > node.col_offset

        def find_def(stmts):
            for st in stmts:
                if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if contains(st):
                        return st
                    continue
                children = []
                for field in ('body', 'handlers', 'orelse', 'finalbody', 'cases'):
                    sub = getattr(st, field, None)
                    if not isinstance(sub, list):
                        continue
                    for x in sub:
                        if isinstance(x, ast.stmt):
                            children.append(x)
                        elif hasattr(x, 'body'):
                            children.extend(x.body)
                r = find_def(children)
                if r is not None:
                    return r
            return None

        scope = ctx.scope
        stmts = ctx.tree.body
        while True:
            d = find_def(stmts)
            if d is None:
                break
            kind = 'class' if isinstance(d, ast.ClassDef) else 'function'
            scope = get_scope(d, scope, kind)
            stmts = d.body

        # expression scopes (lambdas / comprehensions) containing the cursor
        pos = (L, bcol)
        found = []
        roots = scope.node.body if not isinstance(scope.node, ast.Lambda) else []
        for n in iter_nodes(roots):
            if isinstance(n, ast.Lambda):
                b = n.body
                if (b.lineno, b.col_offset) <= pos <= (n.end_lineno, n.end_col_offset):
                    found.append(n)
            elif isinstance(n, COMP_NODES):
                if (n.lineno, n.col_offset) < pos < (n.end_lineno, n.end_col_offset):
                    found.append(n)
        found.sort(key=lambda n: (n.lineno, n.col_offset))
        for n in found:
            scope = get_scope(n, scope, 'lambda' if isinstance(n, ast.Lambda) else 'comp')
        return scope

    def run(self):
        L, col = self.line, self.col
        cur = self.lines[L - 1]
        before_line = cur[:col]
        full_before = '\n'.join(self.lines[:L - 1] + [before_line])
        if in_string_or_comment(full_before):
            return []
        prefix = re.search(r'\w*$', before_line).group(0)
        if prefix and prefix[0].isdigit():
            return []
        pre = before_line[:col - len(prefix)]
        stripped = pre.rstrip(' \t')
        candidates = {}
        keywords = False
        if stripped.endswith('.'):
            if stripped.endswith('..'):
                return []
            dot = len(full_before) - len(before_line) + len(stripped) - 1
            expr = scan_expr(full_before, dot)
            if not expr or not expr.strip():
                return []
            if re.match(r'^\d+$', expr) and full_before[dot - 1].isdigit():
                return []
            try:
                node = ast.parse(expr.strip(), mode='eval').body
            except (SyntaxError, ValueError):
                return []
            scope = self.cursor_scope()
            val = infer_expr(node, scope, L)
            items = get_attrs(val)
            if isinstance(val, ModuleVal):
                items = public_items(items)
            candidates = items
        else:
            if re.match(r'^\s*(async\s+)?def\s+$', pre) or \
                    re.match(r'^\s*class\s+$', pre):
                return []
            m = re.match(r'^\s*from\s+(\.*)([\w.]*)\s+import\s+\(?\s*'
                         r'(?:\w+(?:\s+as\s+\w+)?\s*,\s*)*$', pre)
            if m and (m.group(1) or m.group(2)):
                mv = resolve_module_val(m.group(2), self.ctx, len(m.group(1)))
                candidates = public_items(get_attrs(mv))
            elif re.match(r'^\s*(import|from)\s', pre):
                candidates = {}
                keywords = False
            else:
                scope = self.cursor_scope()
                candidates = completion_names(scope, L)
                keywords = True
        entries = []
        for name in candidates:
            if matches(name, prefix, self.fuzzy):
                entries.append((name, False))
        if keywords:
            for kw in KEYWORDS:
                if matches(kw, prefix, self.fuzzy):
                    entries.append((kw, True))
        entries.sort(key=sort_key)
        out = []
        for name, is_kw in entries:
            if is_kw:
                typ, desc = 'keyword', name
            else:
                typ, desc = describe(name, candidates[name])
            out.append({
                'name': name,
                'complete': name[len(prefix):],
                'type': typ,
                'description': desc,
            })
        return out


def main(argv):
    fuzzy = '--fuzzy' in argv
    args = [a for a in argv if a != '--fuzzy']
    if len(args) != 4 or args[0] != 'complete':
        raise SithError('usage: sith.py complete <file> <line> <col> [--fuzzy]')
    path = args[1]
    try:
        line = int(args[2])
        col = int(args[3])
    except ValueError:
        raise SithError('line and column must be integers')
    if not os.path.isfile(path):
        raise SithError('file not found: %s' % path)
    try:
        lines = read_lines(path)
    except UnicodeDecodeError:
        raise SithError('file is not valid UTF-8: %s' % path)
    except OSError as e:
        raise SithError('cannot read file: %s' % e)
    if line < 1 or line > len(lines):
        raise SithError('line out of range')
    if col < 0 or col > len(lines[line - 1]):
        raise SithError('column out of range')
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
    comps = Completer(path, lines, line, col, fuzzy).run()
    data = json.dumps({'completions': comps}, separators=(',', ':'),
                      ensure_ascii=False)
    out = getattr(sys.stdout, 'buffer', None)
    if out is not None:
        out.write((data + '\n').encode('utf-8'))
        out.flush()
    else:
        sys.stdout.write(data + '\n')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except SithError as exc:
        sys.stderr.write('error: %s\n' % exc)
        sys.exit(1)
