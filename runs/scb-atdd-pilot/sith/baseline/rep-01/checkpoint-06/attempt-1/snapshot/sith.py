#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool.

Usage:
    python sith.py complete <file> <line> <col> [--fuzzy]
    python sith.py infer <file> <line> <col> [--project <dir>]
    python sith.py goto <file> <line> <col> [--project <dir>] [--follow-imports]
    python sith.py signatures <file> <line> <col> [--project <dir>]
    python sith.py references <file> <line> <col> [--scope file|project]
    python sith.py search <query> [--project <dir>]
    python sith.py names <file> [--all-scopes] [--project <dir>]
    python sith.py context <file> <line> <col> [--project <dir>]
    python sith.py env list | find-virtualenvs [--path <dir>] | info [<exe>]
    python sith.py project init [<dir>] [--environment <exe>]
        [--sys-path <p>,...] [--added-sys-path <p>,...]

Analysis commands accept --interpreter [--namespaces <file>]; all commands
accept --setting key=value.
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
        self.nsdir = None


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


class StarRef(object):
    """A name made visible through a star import."""

    def __init__(self, binding, name, item):
        self.binding = binding
        self.name = name
        self.item = item


class InstanceVal(object):
    def __init__(self, cls):
        self.cls = cls


class RtAttr(object):
    """Lazy reference to a runtime attribute."""

    def __init__(self, owner, name):
        self.owner = owner
        self.name = name


class NsVal(object):
    """A value coming from an interpreter namespace."""

    def __init__(self, key, entry):
        self.key = key
        self.entry = entry
        self.type = str(entry.get('type') or 'object')
        self.name = entry.get('name') or key


class NsAttr(object):
    """An attribute listed in a namespace entry's `attributes`."""

    def __init__(self, owner, name):
        self.owner = owner
        self.name = name


def ns_lookup(name):
    for ns in NAMESPACES or ():
        if name in ns:
            e = ns[name]
            return NsVal(name, e if isinstance(e, dict) else {})
    return None


def ns_names():
    res = {}
    for ns in NAMESPACES or ():
        for k, e in ns.items():
            if k not in res:
                res[k] = NsVal(k, e if isinstance(e, dict) else {})
    return res


def ns_full_name(v):
    mod = v.entry.get('module')
    if v.type == 'module':
        return mod or v.name
    if mod:
        return '%s.%s' % (mod, v.name)
    return v.name


def ns_def(v, goto=False):
    if isinstance(v, NsAttr):
        return mkdef(v.name, 'attribute', ns_full_name(v.owner) + '.' + v.name,
                     '', 0, 0, 'attribute (runtime)', '')
    nm = v.key if goto else v.name
    return mkdef(nm, v.type, ns_full_name(v), '', 0, 0,
                 '%s (runtime)' % v.type, str(v.entry.get('value') or ''))


def ns_attrs(v):
    res = {}
    attrs = v.entry.get('attributes')
    if isinstance(attrs, list):
        for a in attrs:
            if isinstance(a, str) and a not in res:
                res[a] = NsAttr(v, a)
    extra = {}
    if v.type == 'module':
        mv = None
        for cand in (v.entry.get('module'), v.name, v.key):
            if cand:
                try:
                    mv = resolve_module_val(cand, None)
                except Exception:
                    mv = None
                if mv is not None:
                    break
        if mv is not None:
            extra = public_items(get_attrs(mv))
    else:
        t = getattr(builtins, v.type, None)
        if isinstance(t, type):
            extra = rt_dir(t)
        elif v.type == 'function':
            extra = rt_dir(types.FunctionType)
    for n, it in extra.items():
        if n not in res:
            res[n] = it
    return res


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
        self._index = None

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
        self.cur = None

    def add(self, name, kind, node, lineno, col=0, **data):
        if 'stmt' not in data:
            data['stmt'] = self.cur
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
                         n.target.col_offset, path=(), value=n.value, expr=n)

    def walk_body(self, stmts):
        for st in stmts:
            self.walk_stmt(st)

    def walk_stmt(self, st):
        prev = self.cur
        self.cur = st
        try:
            self._walk_stmt(st)
        finally:
            self.cur = prev

    def _walk_stmt(self, st):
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
                                     type=x.type, stmt=x)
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
        self.lines = list(lines)
        self.tree, self.patched = tolerant_parse(lines, cursor_line)
        self.scope = Scope(self.tree, None, 'module', self)
        self._all = False

    @property
    def is_package(self):
        return os.path.basename(self.path) in ('__init__.py', '__init__.pyi')

    @property
    def stub(self):
        if not hasattr(self, '_stub'):
            self._stub = None
            p = stub_path_for(self)
            if p is not None:
                self._stub = load_local(p)
        return self._stub


_local_cache = {}
_rt_cache = {}
_ns_cache = {}


def read_lines(path, strict=False):
    with open(path, 'rb') as f:
        data = f.read()
    text = data.decode('utf-8', 'strict' if strict else 'replace')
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


def project_root():
    return ROOT or os.getcwd()


SETTINGS = {'case_insensitive': True, 'dynamic_params': True,
            'smart_sys_path': True, 'add_bracket': False}
CLI_SETTINGS = {}
PROJECT_CFG = None
NAMESPACES = None


def search_paths():
    root = os.path.abspath(project_root())
    cfg = PROJECT_CFG or {}

    def norm(ps):
        out = []
        for x in ps or []:
            if isinstance(x, str) and x:
                out.append(os.path.abspath(os.path.join(root, os.path.expanduser(x))))
        return out
    explicit = norm(cfg.get('sys_path'))
    added = norm(cfg.get('added_sys_path'))
    if explicit:
        base = explicit
    elif SETTINGS.get('smart_sys_path', True):
        base = [root]
    else:
        base = []
    out = []
    for x in base + added:
        if x not in out:
            out.append(x)
    return out


def within_root(path):
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(project_root()))
    except ValueError:
        return False
    return not (rel == '..' or rel.startswith('..' + os.sep))


def find_in_dir(name, base):
    """Locate module `name` (single part) in `base`.

    Returns ('file', path), ('ns', dir) or None."""
    if not name.isidentifier():
        return None
    d = os.path.join(base, name)
    init = os.path.join(d, '__init__.py')
    if os.path.isfile(init):
        return ('file', init)
    f = os.path.join(base, name + '.py')
    if os.path.isfile(f):
        return ('file', f)
    initi = os.path.join(d, '__init__.pyi')
    if os.path.isfile(initi):
        return ('file', initi)
    fi = os.path.join(base, name + '.pyi')
    if os.path.isfile(fi):
        return ('file', fi)
    if os.path.isdir(d):
        return ('ns', d)
    return None


def find_local(dotted, base):
    parts = [p for p in dotted.split('.') if p]
    if not parts:
        init = os.path.join(base, '__init__.py')
        if os.path.isfile(init):
            return ('file', init)
        return ('ns', base) if os.path.isdir(base) else None
    path = base
    for i, p in enumerate(parts):
        r = find_in_dir(p, path)
        if r is None:
            return None
        if i == len(parts) - 1:
            return r
        if r[0] == 'file':
            if os.path.basename(r[1]) != '__init__.py':
                return None
            path = os.path.dirname(r[1])
        else:
            path = r[1]
    return None


_stdlib_dir = None


def stdlib_dir():
    global _stdlib_dir
    if _stdlib_dir is None:
        _stdlib_dir = os.path.dirname(os.path.abspath(os.__file__))
    return _stdlib_dir


_stdlib_names = None


def stdlib_names():
    global _stdlib_names
    if _stdlib_names is None:
        names = set(sys.builtin_module_names)
        base = stdlib_dir()
        for sub in (base, os.path.join(base, 'lib-dynload')):
            try:
                entries = os.listdir(sub)
            except OSError:
                continue
            for e in entries:
                full = os.path.join(sub, e)
                if e.endswith('.py'):
                    n = e[:-3]
                elif os.path.isdir(full) and os.path.isfile(
                        os.path.join(full, '__init__.py')):
                    n = e
                elif e.endswith(('.so', '.pyd')):
                    n = e.split('.')[0]
                else:
                    continue
                if n.isidentifier() and n not in ('site-packages', 'test') \
                        and n != 'this' and n != 'antigravity':
                    names.add(n)
        _stdlib_names = names
    return _stdlib_names


def is_stdlib(name):
    top = name.split('.')[0]
    return top in stdlib_names() or top in ('this', 'antigravity')


def import_rt(name):
    if not name or not is_stdlib(name):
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


def found_val(found, name, ctx=None):
    if found is None:
        return None
    if found[0] == 'file':
        if ctx is not None and os.path.abspath(found[1]) == ctx.path:
            return ModuleVal(name, ctx=ctx)
        lc = load_local(found[1])
        if lc is not None:
            return ModuleVal(name, ctx=lc)
        return None
    d = os.path.abspath(found[1])
    mv = ModuleVal(name)
    mv.nsdir = d
    return mv


def relative_base(ctx, level):
    base = ctx.dir
    for _ in range(level - 1):
        base = os.path.dirname(base)
    if not within_root(base):
        return None
    return base


def resolve_module_val(dotted, ctx, level=0):
    if level > 0:
        base = relative_base(ctx, level)
        if base is None:
            return None
        found = find_local(dotted, base)
        nm = dotted.split('.')[-1] if dotted else os.path.basename(base)
        return found_val(found, nm, ctx)
    if not dotted:
        return None
    for sp in search_paths():
        found = find_local(dotted, sp)
        if found is not None:
            return found_val(found, dotted, ctx)
    sd = stubs_dir()
    if sd is not None:
        found = find_local(dotted, sd)
        if found is not None and found[0] == 'file':
            return found_val(found, dotted, ctx)
    rt = import_rt(dotted)
    if rt is not None:
        return ModuleVal(dotted, rt=rt)
    return None


def module_pkgdir(mv):
    """Directory holding submodules of module value `mv` (or None)."""
    if mv is None:
        return None
    if getattr(mv, 'nsdir', None):
        return mv.nsdir
    if mv.ctx is not None and mv.ctx.is_package:
        return mv.ctx.dir
    return None


def submodule_val(mv, name):
    d = module_pkgdir(mv)
    if d is not None:
        return found_val(find_in_dir(name, d), name)
    if mv is not None and mv.rt is not None and hasattr(mv.rt, '__path__'):
        rt = import_rt(mv.rt.__name__ + '.' + name)
        if rt is not None:
            return ModuleVal(rt.__name__, rt=rt)
    return None


# ---------------------------------------------------------------------------
# Stub files
# ---------------------------------------------------------------------------

def stubs_dir():
    d = os.path.join(project_root(), 'stubs')
    return d if os.path.isdir(d) else None


def stub_path_for(ctx):
    p = ctx.path
    if not p.endswith('.py'):
        return None
    adj = p + 'i'
    if os.path.isfile(adj):
        return adj
    sd = stubs_dir()
    if sd is None:
        return None
    rel = os.path.relpath(p, os.path.abspath(project_root()))
    if rel.startswith('..'):
        return None
    parts = rel[:-3].split(os.sep)
    if parts and parts[-1] == '__init__':
        parts = parts[:-1]
    if not parts or parts[0] == 'stubs':
        return None
    for cand in (os.path.join(sd, *parts) + '.pyi',
                 os.path.join(sd, *(parts + ['__init__.pyi']))):
        if os.path.isfile(cand):
            return cand
    return None


_stub_scope_cache = {}


def stub_scope(scope):
    """Scope in the stub file that corresponds to `scope` (or None)."""
    if scope is None:
        return None
    key = id(scope)
    if key in _stub_scope_cache:
        return _stub_scope_cache[key]
    _stub_scope_cache[key] = None
    res = None
    if scope.kind == 'module':
        st = scope.ctx.stub
        res = st.scope if st is not None else None
    elif scope.kind in ('class', 'function'):
        ps = stub_scope(scope.parent)
        if ps is not None:
            want = 'class' if scope.kind == 'class' else 'def'
            for b in reversed(ps.bindings):
                if b.name == scope.node.name and b.kind == want:
                    res = get_scope(b.node, ps, scope.kind)
                    break
    _stub_scope_cache[key] = res
    return res


def has_overload(node):
    for d in getattr(node, 'decorator_list', ()):
        n = d.attr if isinstance(d, ast.Attribute) else getattr(d, 'id', None)
        if n == 'overload':
            return True
    return False


def overload_group(scope, name):
    """Def nodes named `name` in `scope`: overloads if any, else the last."""
    defs = [b.node for b in scope.bindings if b.kind == 'def' and b.name == name]
    ov = [d for d in defs if has_overload(d)]
    if ov:
        return ov
    return defs[-1:]


def stub_defs(f):
    """(stub def nodes, stub parent scope) for FuncVal `f`."""
    node = f.node
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or \
            f.scope is None:
        return [], None
    ss = stub_scope(f.scope)
    if ss is None:
        return [], None
    return overload_group(ss, node.name), ss


def stub_param_annotation(b):
    fn = b.scope.node
    if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None
    sdefs, ss = stub_defs(FuncVal(fn.name, node=fn, scope=b.scope.parent))
    for sd in sdefs:
        a = sd.args
        for arg in list(getattr(a, 'posonlyargs', [])) + list(a.args) + \
                list(a.kwonlyargs) + [x for x in (a.vararg, a.kwarg) if x]:
            if arg.arg == b.name and arg.annotation is not None:
                return arg.annotation, ss
    return None


def stub_binding_values(b):
    scope = b.data.get('owner') or b.scope
    if scope is None or scope.kind not in ('module', 'class'):
        return None
    if b.data.get('owner') is None and b.scope.kind not in ('module', 'class'):
        return None
    ss = stub_scope(scope)
    if ss is None:
        return None
    out = []
    for sb in ss.bindings:
        if sb.name == b.name and sb.kind in ('annassign', 'assign'):
            out.extend(infer_binding(sb))
    return dedupe(out) or None


class LazyMod(object):
    """A module name for completion listings (not loaded)."""

    def __init__(self, name):
        self.name = name


def list_modules_in(d):
    out = set()
    try:
        entries = os.listdir(d)
    except OSError:
        return out
    for e in entries:
        full = os.path.join(d, e)
        if e.endswith('.py') and os.path.isfile(full):
            n = e[:-3]
            if n != '__init__' and n.isidentifier():
                out.add(n)
        elif e.isidentifier() and e != '__pycache__' and os.path.isdir(full):
            try:
                sub = os.listdir(full)
            except OSError:
                continue
            if '__init__.py' in sub or any(
                    s.endswith('.py') or (s.isidentifier() and s != '__pycache__'
                                          and os.path.isdir(os.path.join(full, s)))
                    for s in sub):
                out.add(e)
    return out


def submodule_names(mv):
    d = module_pkgdir(mv)
    if d is not None:
        return list_modules_in(d)
    out = set()
    if mv is not None and mv.rt is not None:
        if hasattr(mv.rt, '__path__'):
            try:
                import pkgutil
                out.update(m.name for m in pkgutil.iter_modules(mv.rt.__path__))
            except Exception:
                pass
        pre = mv.rt.__name__ + '.'
        for k in list(sys.modules):
            if k.startswith(pre) and '.' not in k[len(pre):]:
                out.add(k[len(pre):])
    return out


def top_level_modules():
    names = set()
    for sp in search_paths():
        names.update(list_modules_in(sp))
    names.update(stdlib_names())
    return names


def static_all(ctx):
    """Names listed in a module's static __all__, or None."""
    if ctx._all is not False:
        return ctx._all
    res = None

    def strs(node):
        if isinstance(node, (ast.List, ast.Tuple)):
            return [e.value for e in node.elts
                    if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return strs(node.left) + strs(node.right)
        return []

    def walk(stmts):
        nonlocal res
        for st in stmts:
            if isinstance(st, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == '__all__'
                    for t in st.targets):
                res = strs(st.value)
            elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name) \
                    and st.target.id == '__all__' and st.value is not None:
                res = strs(st.value)
            elif isinstance(st, ast.AugAssign) and isinstance(st.target, ast.Name) \
                    and st.target.id == '__all__':
                res = (res or []) + strs(st.value)
            elif isinstance(st, ast.Expr) and isinstance(st.value, ast.Call) and \
                    isinstance(st.value.func, ast.Attribute) and \
                    isinstance(st.value.func.value, ast.Name) and \
                    st.value.func.value.id == '__all__' and st.value.args:
                a = st.value.args[0]
                if st.value.func.attr == 'extend':
                    res = (res or []) + strs(a)
                elif st.value.func.attr == 'append' and \
                        isinstance(a, ast.Constant) and isinstance(a.value, str):
                    res = (res or []) + [a.value]
            elif isinstance(st, (ast.If, ast.Try)) or \
                    type(st).__name__ == 'TryStar':
                for f in ('body', 'orelse', 'finalbody'):
                    walk(getattr(st, f, []) or [])
                for h in getattr(st, 'handlers', []) or []:
                    walk(h.body)

    walk(ctx.tree.body)
    ctx._all = res
    return res


def module_all(mv):
    if mv is None:
        return None
    if mv.ctx is not None:
        return static_all(mv.ctx)
    if mv.rt is not None:
        a = getattr(mv.rt, '__all__', None)
        if isinstance(a, (list, tuple)):
            return [x for x in a if isinstance(x, str)]
    return None


def module_exports(mv):
    """Public names of a module (star-import semantics)."""
    if mv is None:
        return {}
    items = get_attrs(mv)
    names = module_all(mv)
    if names is None:
        return public_items(items)
    res = {}
    for n in names:
        if n in items:
            res[n] = items[n]
        else:
            sv = submodule_val(mv, n)
            if sv is not None:
                res[n] = sv
    return res


def resolve_from(module, level, attr, ctx):
    mv = resolve_module_val(module, ctx, level)
    if mv is not None:
        items = get_attrs(mv)
        if attr in items:
            return item_values(items[attr])
        return submodule_val(mv, attr)
    return None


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
                    for n, it in module_exports(mv).items():
                        res[n] = StarRef(b, n, it)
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
    add(ns_names())
    return res


# ---------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------

END = (10 ** 9, 0)

_infer_cache = {}
_infer_progress = set()
_reach_cache = {}


def node_pos(n):
    return (n.lineno, n.col_offset)


def val_key(v):
    if isinstance(v, ModuleVal):
        if v.rt is not None:
            return ('m', id(v.rt))
        if v.ctx is not None:
            return ('m', v.ctx.path)
        if v.nsdir:
            return ('m', v.nsdir)
        return ('m', v.name)
    if isinstance(v, ClassVal):
        return ('c', id(v.rt) if v.rt is not None else id(v.node))
    if isinstance(v, InstanceVal):
        return ('i',) + val_key(v.cls)[1:]
    if isinstance(v, FuncVal):
        return ('f', id(v.rt) if v.rt is not None else id(v.node))
    return ('?', id(v))


def dedupe(vals):
    out = []
    seen = set()
    for v in vals:
        if v is None:
            continue
        k = val_key(v)
        if k in seen:
            continue
        seen.add(k)
        out.append(v)
    return out


def none_inst():
    return inst_rt(type(None))


def is_none_val(v):
    return isinstance(v, InstanceVal) and v.cls.rt is type(None)


def first(vals):
    return vals[0] if vals else None


# --- flow analysis ---------------------------------------------------------

def scope_index(scope):
    if scope._index is None:
        idx = {}
        for b in scope.bindings:
            st = b.data.get('stmt')
            idx.setdefault(id(st), {}).setdefault(b.name, []).append(b)
        scope._index = idx
    return scope._index


def union(*states):
    res = None
    seen = set()
    for st in states:
        if st is None:
            continue
        if res is None:
            res = []
        for e in st:
            k = (id(e[0]), e[1])
            if k not in seen:
                seen.add(k)
                res.append(e)
    return res


def is_simple(st):
    return not any(isinstance(getattr(st, f, None), list)
                   for f in ('body', 'handlers', 'orelse', 'finalbody'))


def contains(st, pos):
    if node_pos(st) > pos:
        return False
    end = (st.end_lineno, st.end_col_offset)
    if is_simple(st):
        return pos <= end
    return pos[0] <= st.end_lineno


class Flow(object):
    def __init__(self, scope, name):
        self.scope = scope
        self.name = name
        self.idx = scope_index(scope)

    def own(self, st):
        d = self.idx.get(id(st))
        if not d:
            return None
        res = None
        bs = [b for b in d.get(self.name, ()) if b.kind != 'aug']
        if bs:
            res = [(bs[-1], ())]
        for sb in d.get('*', ()):
            mv = resolve_module_val(sb.data['module'], self.scope.ctx,
                                    sb.data['level'])
            if mv is not None:
                items = module_exports(mv)
                if self.name in items:
                    res = [(StarRef(sb, self.name, items[self.name]), ())]
        return res

    def apply(self, st, state):
        o = self.own(st)
        if o is None:
            return state
        return o

    def initial(self):
        if self.scope.kind == 'function':
            bs = [b for b in self.idx.get(id(None), {}).get(self.name, ())]
            if bs:
                return [(bs[-1], ())]
        return []

    # conditions -------------------------------------------------------
    def cond(self, test, positive):
        name = self.name
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            return self.cond(test.operand, not positive)
        if isinstance(test, ast.BoolOp):
            if isinstance(test.op, ast.And) and positive:
                out = []
                for v in test.values:
                    out.extend(self.cond(v, True))
                return out
            if isinstance(test.op, ast.Or) and not positive:
                out = []
                for v in test.values:
                    out.extend(self.cond(v, False))
                return out
            return []
        if isinstance(test, ast.NamedExpr):
            return self.cond(test.target, positive)
        if isinstance(test, ast.Call) and isinstance(test.func, ast.Name) \
                and test.func.id == 'isinstance' and len(test.args) == 2 \
                and isinstance(test.args[0], ast.Name) \
                and test.args[0].id == name:
            return [('isinst' if positive else 'notisinst', test.args[1],
                     self.scope)]
        if isinstance(test, ast.Compare) and len(test.ops) == 1 \
                and isinstance(test.left, ast.Name) and test.left.id == name \
                and isinstance(test.comparators[0], ast.Constant) \
                and test.comparators[0].value is None:
            op = test.ops[0]
            if isinstance(op, (ast.Is, ast.Eq)):
                is_none = positive
            elif isinstance(op, (ast.IsNot, ast.NotEq)):
                is_none = not positive
            else:
                return []
            return [('none',) if is_none else ('notnone',)]
        if isinstance(test, ast.Name) and test.id == name and positive:
            return [('notnone',)]
        return []

    def narrow(self, state, test, positive):
        if state is None:
            return None
        fs = self.cond(test, positive)
        if not fs:
            return state
        return [(it, flt + tuple(fs)) for it, flt in state]

    # transfer -----------------------------------------------------------
    def body(self, stmts, state):
        for st in stmts:
            if state is None:
                break
            state = self.transfer(st, state)
        return state

    def transfer(self, st, state):
        if state is None:
            return None
        if isinstance(st, (ast.Return, ast.Raise)):
            return None
        if isinstance(st, ast.If):
            s = self.apply(st, state)
            a = self.body(st.body, self.narrow(s, st.test, True))
            b = self.body(st.orelse, self.narrow(s, st.test, False))
            return union(a, b)
        if isinstance(st, ast.While):
            s = self.apply(st, state)
            a = self.body(st.body, self.narrow(s, st.test, True))
            loop = union(s, a)
            return self.body(st.orelse, self.narrow(loop, st.test, False))
        if isinstance(st, (ast.For, ast.AsyncFor)):
            a = self.body(st.body, self.apply(st, state))
            loop = union(state, a)
            return self.body(st.orelse, loop)
        if isinstance(st, (ast.With, ast.AsyncWith)):
            return self.body(st.body, self.apply(st, state))
        if isinstance(st, ast.Try) or type(st).__name__ == 'TryStar':
            a = self.body(st.body, state)
            h_in = union(state, a)
            hs = [self.body(h.body, self.apply(h, h_in)) for h in st.handlers]
            o = self.body(st.orelse, a)
            res = union(o, *hs)
            if st.finalbody:
                f = self.body(st.finalbody, res if res is not None else h_in)
                return f if res is not None else None
            return res
        if type(st).__name__ == 'Match':
            outs = [self.body(c.body, state) for c in st.cases]
            return union(state, *outs)
        return self.apply(st, state)

    def find(self, stmts, state, pos):
        for st in stmts:
            if node_pos(st) > pos:
                return state, True
            if contains(st, pos):
                return self.enter(st, state, pos), True
            ns = self.transfer(st, state)
            if ns is not None:
                state = ns
        return state, False

    def enter(self, st, state, pos):
        if isinstance(st, (ast.If, ast.While)):
            if not st.body or pos < node_pos(st.body[0]) and \
                    pos[0] == st.lineno:
                return state
            s = self.apply(st, state)
            if isinstance(st, ast.While):
                a = self.body(st.body, self.narrow(s, st.test, True))
                s = union(s, a)
            if st.orelse and pos[0] > st.body[-1].end_lineno:
                return self.find(st.orelse, self.narrow(s, st.test, False),
                                 pos)[0]
            return self.find(st.body, self.narrow(s, st.test, True), pos)[0]
        if isinstance(st, (ast.For, ast.AsyncFor)):
            if not st.body or pos < node_pos(st.body[0]) and \
                    pos[0] == st.lineno:
                return state
            a = self.body(st.body, self.apply(st, state))
            loop = union(state, a)
            if st.orelse and pos[0] > st.body[-1].end_lineno:
                return self.find(st.orelse, loop, pos)[0]
            return self.find(st.body, self.apply(st, loop), pos)[0]
        if isinstance(st, (ast.With, ast.AsyncWith)):
            if not st.body or pos < node_pos(st.body[0]) and \
                    pos[0] == st.lineno:
                return state
            return self.find(st.body, self.apply(st, state), pos)[0]
        if isinstance(st, ast.Try) or type(st).__name__ == 'TryStar':
            a = self.body(st.body, state)
            if st.finalbody and pos >= node_pos(st.finalbody[0]):
                hs = [self.body(h.body, self.apply(h, union(state, a)))
                      for h in st.handlers]
                o = self.body(st.orelse, a)
                res = union(o, *hs) or union(state, a)
                return self.find(st.finalbody, res, pos)[0]
            if st.orelse and pos >= node_pos(st.orelse[0]):
                return self.find(st.orelse, a or state, pos)[0]
            for h in st.handlers:
                if node_pos(h) <= pos and pos[0] <= h.end_lineno:
                    return self.find(h.body, self.apply(h, union(state, a)),
                                     pos)[0]
            return self.find(st.body, state, pos)[0]
        if type(st).__name__ == 'Match':
            for c in st.cases:
                if c.body and node_pos(c.pattern) <= pos and \
                        pos[0] <= c.body[-1].end_lineno:
                    return self.find(c.body, state, pos)[0]
            return state
        return state

    def run(self, pos):
        node = self.scope.node
        body = getattr(node, 'body', None)
        if not isinstance(body, list):
            return []
        state = self.initial()
        if pos >= END:
            res = self.body(body, state)
            if res is None:
                # every path terminates: approximate with all bindings
                res = self.find(body, state, END)[0]
            return res or []
        res, _ = self.find(body, state, pos)
        return res or []


def reaching(scope, name, pos):
    key = (id(scope), name, pos)
    if key in _reach_cache:
        return _reach_cache[key]
    _reach_cache[key] = []
    names = set(scope_index(scope).get(id(None), {}))
    has = any(b.name == name or b.name == '*' for b in scope.bindings)
    res = Flow(scope, name).run(pos) if has or name in names else []
    _reach_cache[key] = res
    return res


def lookup_entries(name, scope, pos):
    """Return list of (item, filters) reaching `name` at `pos`."""
    s = scope
    first_scope = True
    filt = True
    while s is not None:
        if s.kind in ('comp', 'lambda'):
            items = [b for b in s.bindings if b.name == name]
            if items:
                return [(items[-1], ())]
            s = s.parent
            continue
        if s.kind == 'class' and not first_scope:
            s = s.parent
            continue
        res = reaching(s, name, pos if filt else END)
        if res:
            return res
        if s.kind == 'function':
            filt = False
        first_scope = False
        s = s.parent
    it = builtin_items().get(name)
    if it is None:
        it = ns_lookup(name)
    return [(it, ())] if it is not None else []


def lookup(name, scope, line):
    """Single-item lookup (compat)."""
    res = lookup_entries(name, scope, (line, 10 ** 6) if line else END)
    return res[-1][0] if res else None


def class_values(e, scope, ov=None):
    if isinstance(e, ast.Tuple):
        out = []
        for el in e.elts:
            out.extend(class_values(el, scope, ov))
        return dedupe(out)
    return [v for v in infer_values(e, scope, ov) if isinstance(v, ClassVal)]


def apply_filters(vals, filters):
    for f in filters:
        if f[0] == 'isinst':
            classes = class_values(f[1], f[2])
            if classes:
                vals = [InstanceVal(c) for c in classes]
        elif f[0] == 'notisinst':
            keys = set(val_key(c) for c in class_values(f[1], f[2]))
            vals = [v for v in vals if not (isinstance(v, InstanceVal) and
                                            val_key(v.cls) in keys)]
        elif f[0] == 'none':
            vals = [none_inst()]
        elif f[0] == 'notnone':
            vals = [v for v in vals if not is_none_val(v)]
    return vals


def entries_values(entries):
    out = []
    for item, flt in entries:
        out.extend(apply_filters(item_values(item), flt))
    return dedupe(out)


def item_values(item):
    if item is None:
        return []
    if isinstance(item, StarRef):
        return item_values(item.item)
    if isinstance(item, LazyMod):
        return []
    if isinstance(item, Binding):
        return infer_binding(item)
    if isinstance(item, RtAttr):
        try:
            obj = getattr(item.owner, item.name)
        except Exception:
            return []
        v = rt_value(obj)
        return [v] if v is not None else []
    return [item]


def item_value(item):
    return first(item_values(item))


def infer_binding(b):
    key = id(b)
    if key in _infer_cache:
        return _infer_cache[key]
    if key in _infer_progress:
        return []
    _infer_progress.add(key)
    try:
        v = dedupe(_infer_binding(b) or [])
    except RecursionError:
        v = []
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
        return [FuncVal(b.name, node=b.node, scope=s)]
    if k == 'class':
        return [ClassVal(b.name, node=b.node, scope=s)]
    if k == 'import':
        if d['full'] != d['module']:
            resolve_module_val(d['full'], s.ctx)
        mv = resolve_module_val(d['module'], s.ctx)
        return [mv] if mv is not None else []
    if k == 'from':
        v = resolve_from(d['module'], d['level'], d['attr'], s.ctx)
        return v if isinstance(v, list) else ([v] if v is not None else [])
    if k in ('assign', 'annassign', 'aug'):
        sv = stub_binding_values(b)
        if sv:
            return sv
    if k == 'assign':
        e = unpack(d['value'], d.get('path', ()))
        if e is None:
            return []
        return infer_values(e, s)
    if k == 'annassign':
        v = infer_annotation(d.get('annotation'), s)
        if v:
            return v
        if d.get('value') is not None:
            return infer_values(d['value'], s)
        return []
    if k == 'param':
        return infer_param(b)
    sv = stub_binding_values(b)
    if sv:
        return sv
    if k == 'for':
        if d.get('path'):
            return []
        return infer_iter_elem(d['iter'], s)
    if k == 'with':
        if d.get('path'):
            return []
        out = []
        for v in infer_values(d['ctx'], s):
            if isinstance(v, InstanceVal) and v.cls.node is not None:
                ent = attr_entries(v, '__enter__')
                fvals = entries_values(ent)
                done = False
                for f in fvals:
                    if isinstance(f, FuncVal) and f.node is not None:
                        out.extend(call_return(f))
                        done = True
                if done:
                    continue
            out.append(v)
        return out
    if k == 'except':
        t = d.get('type')
        if t is None:
            return []
        return [InstanceVal(c) for c in class_values(t, s)]
    return []


def infer_param(b):
    d = b.data
    fn = b.scope.node
    parent = b.scope.parent
    star = d.get('star')
    if star == '*':
        return [inst_rt(tuple)]
    if star == '**':
        return [inst_rt(dict)]
    arg = d['arg']
    sp = stub_param_annotation(b)
    if sp is not None:
        v = infer_annotation(sp[0], sp[1])
        if v:
            return v
    if arg.annotation is not None:
        v = infer_annotation(arg.annotation, parent)
        if v:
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
                return [cv]
            return [InstanceVal(cv)]
    if d.get('default') is not None and parent is not None:
        v = infer_values(d['default'], parent)
        if v and not all(is_none_val(x) for x in v):
            return v
        return dedupe(v + dynamic_param(b))
    return dynamic_param(b)


_calls_cache = {}


def calls_with_scopes(ctx):
    """List of (Call node, scope) for every call in a module."""
    key = ctx.path
    if key in _calls_cache and _calls_cache[key][0] is ctx:
        return _calls_cache[key][1]
    out = []

    def walk(node, scope):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for x in node.decorator_list + list(node.args.defaults) + \
                    [k for k in node.args.kw_defaults if k]:
                walk(x, scope)
            fs = get_scope(node, scope, 'function')
            for st in node.body:
                walk(st, fs)
            return
        if isinstance(node, ast.ClassDef):
            for x in node.decorator_list + node.bases:
                walk(x, scope)
            cs = get_scope(node, scope, 'class')
            for st in node.body:
                walk(st, cs)
            return
        if isinstance(node, ast.Lambda):
            walk(node.body, get_scope(node, scope, 'lambda'))
            return
        if isinstance(node, COMP_NODES):
            cs = get_scope(node, scope, 'comp')
            for ch in ast.iter_child_nodes(node):
                walk(ch, cs)
            return
        if isinstance(node, ast.Call):
            out.append((node, scope))
        for ch in ast.iter_child_nodes(node):
            walk(ch, scope)

    for st in ctx.tree.body:
        walk(st, ctx.scope)
    _calls_cache[key] = (ctx, out)
    return out


def dynamic_param(b):
    if not SETTINGS.get('dynamic_params', True):
        return []
    """Infer a parameter from the arguments passed at call sites."""
    d = b.data
    fn = b.scope.node
    parent = b.scope.parent
    if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or \
            parent is None or d.get('star'):
        return []
    key = ('dyn', id(b))
    if key in _infer_progress:
        return []
    _infer_progress.add(key)
    try:
        offset = 0
        if parent.kind == 'class':
            decos = set(getattr(x, 'id', getattr(x, 'attr', None))
                        for x in fn.decorator_list)
            if 'staticmethod' not in decos:
                offset = 1
            if fn.name == '__init__':
                target = parent.node.name
            else:
                target = fn.name
        else:
            target = fn.name
        index = d.get('index', -1)
        out = []
        ctxs = []
        for c in [b.scope.ctx]:
            if c is not None and all(c is not x for x in ctxs):
                ctxs.append(c)
        for c in ctxs:
            for call, sc in calls_with_scopes(c):
                f = call.func
                fname = f.id if isinstance(f, ast.Name) else \
                    f.attr if isinstance(f, ast.Attribute) else None
                if fname != target:
                    continue
                expr = None
                for kw in call.keywords:
                    if kw.arg == b.name:
                        expr = kw.value
                if expr is None and index >= offset:
                    i = index - offset
                    if any(isinstance(a, ast.Starred) for a in call.args[:i + 1]):
                        continue
                    if i < len(call.args):
                        expr = call.args[i]
                if expr is None:
                    continue
                fvals = infer_values(f, sc)
                ok = False
                for fv in fvals:
                    if isinstance(fv, FuncVal) and fv.node is fn:
                        ok = True
                    elif isinstance(fv, ClassVal) and fv.node is not None and \
                            fn.name == '__init__' and \
                            any(c2.node is parent.node for c2 in local_mro(fv)):
                        ok = True
                if not ok:
                    continue
                out.extend(infer_values(expr, sc))
        return dedupe(out)
    finally:
        _infer_progress.discard(key)


def infer_annotation(ann, scope, ov=None):
    if ann is None or scope is None:
        return []
    if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
        try:
            ann = ast.parse(ann.value.strip(), mode='eval').body
        except SyntaxError:
            return []
        ov = END
    if isinstance(ann, ast.Constant) and ann.value is None:
        return [none_inst()]
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        return dedupe(infer_annotation(ann.left, scope, ov) +
                      infer_annotation(ann.right, scope, ov))
    if isinstance(ann, ast.Subscript):
        base = ann.value
        bname = base.attr if isinstance(base, ast.Attribute) else \
            getattr(base, 'id', None)
        sl = ann.slice
        if hasattr(ast, 'Index') and isinstance(sl, getattr(ast, 'Index')):
            sl = sl.value
        if bname == 'Optional':
            return dedupe(infer_annotation(sl, scope, ov) + [none_inst()])
        if bname == 'Union':
            elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
            out = []
            for el in elts:
                out.extend(infer_annotation(el, scope, ov))
            return dedupe(out)
        if bname in ('ClassVar', 'Final', 'Annotated'):
            el = sl.elts[0] if isinstance(sl, ast.Tuple) else sl
            return infer_annotation(el, scope, ov)
        ann = base
    if isinstance(ann, (ast.Name, ast.Attribute)):
        if isinstance(ann, ast.Name) and ann.id in _TYPING_ALIASES:
            return [inst_rt(_TYPING_ALIASES[ann.id])]
        out = []
        for v in infer_values(ann, scope, ov):
            if isinstance(v, ClassVal):
                rt = _TYPING_ALIASES.get(v.name) if v.rt is not None and \
                    getattr(v.rt, '__module__', '') == 'typing' else None
                out.append(inst_rt(rt) if rt else InstanceVal(v))
        if not out and ov is None:
            # forward reference
            for v in infer_values(ann, scope, END):
                if isinstance(v, ClassVal):
                    out.append(InstanceVal(v))
        return dedupe(out)
    return []


_TYPING_ALIASES = {'List': list, 'Dict': dict, 'Set': set, 'Tuple': tuple,
                   'FrozenSet': frozenset, 'Type': type}


def infer_iter_elem(it, scope):
    if isinstance(it, (ast.List, ast.Tuple, ast.Set)) and it.elts:
        out = []
        for e in it.elts:
            out.extend(infer_values(e, scope))
        return dedupe(out)
    if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) \
            and it.func.id in ('range', 'enumerate', 'zip'):
        v = first(infer_values(it.func, scope))
        if it.func.id == 'range':
            if isinstance(v, ClassVal) and v.rt is range:
                return [inst_rt(int)]
        elif isinstance(v, ClassVal) and v.rt in (enumerate, zip):
            return [inst_rt(tuple)]
        return []
    if isinstance(it, ast.Dict) and it.keys:
        out = []
        for k in it.keys:
            if k is not None:
                out.extend(infer_values(k, scope))
        return dedupe(out)
    out = []
    if isinstance(it, ast.Name):
        for item, _ in lookup_entries(it.id, scope, node_pos(it)):
            if isinstance(item, Binding) and item.kind in ('assign', 'annassign') \
                    and not item.data.get('path') and \
                    isinstance(item.data.get('value'),
                               (ast.List, ast.Tuple, ast.Set, ast.Dict)):
                key = ('iter', id(item))
                if key in _infer_progress:
                    continue
                _infer_progress.add(key)
                try:
                    out.extend(infer_iter_elem(item.data['value'], item.scope))
                finally:
                    _infer_progress.discard(key)
        if out:
            return dedupe(out)
    for v in infer_values(it, scope):
        if isinstance(v, InstanceVal) and v.cls.rt is str:
            out.append(inst_rt(str))
        elif isinstance(v, InstanceVal) and v.cls.rt is bytes:
            out.append(inst_rt(int))
    return out


def type_key(v):
    if isinstance(v, InstanceVal):
        return ('i', id(v.cls.rt) if v.cls.rt is not None else id(v.cls.node))
    return None


def infer_return(f):
    node = f.node
    if isinstance(node, ast.Lambda):
        sc = get_scope(node, f.scope, 'lambda')
        return infer_values(node.body, sc)
    sc = get_scope(node, f.scope, 'function')
    sdefs, sscope = stub_defs(f)
    out = []
    for sd in sdefs:
        if sd.returns is not None:
            out.extend(infer_annotation(sd.returns, sscope))
    if out:
        return dedupe(out)
    if node.returns is not None:
        v = infer_annotation(node.returns, f.scope)
        if v:
            return v
    if f.scope.ctx.path.endswith('.pyi'):
        return []
    vals = []
    has_value = False
    bare = False
    gen = False
    for n in iter_nodes(node.body):
        if isinstance(n, ast.Return):
            if n.value is None:
                bare = True
            else:
                has_value = True
                vals.extend(infer_values(n.value, sc))
        elif isinstance(n, (ast.Yield, ast.YieldFrom)):
            gen = True
    if gen:
        return [inst_rt(types.GeneratorType)]
    if bare or not has_value:
        vals.append(none_inst())
    return dedupe(vals)


_RT_RETURNS = {
    'len': int, 'hash': int, 'id': int, 'ord': int, 'abs': None,
    'repr': str, 'chr': str, 'format': str, 'input': str, 'ascii': str,
    'hex': str, 'oct': str, 'bin': str, 'sorted': list,
    'isinstance': bool, 'issubclass': bool, 'callable': bool,
    'hasattr': bool, 'all': bool, 'any': bool,
}


def call_return(f):
    if f.node is not None:
        key = ('ret', id(f.node))
        if key in _infer_progress:
            return []
        _infer_progress.add(key)
        try:
            return infer_return(f)
        finally:
            _infer_progress.discard(key)
    if f.rt is not None and getattr(f.rt, '__module__', None) == 'builtins' \
            and getattr(f.rt, '__self__', None) in (None, builtins):
        t = _RT_RETURNS.get(getattr(f.rt, '__name__', ''))
        if t is not None:
            return [inst_rt(t)]
    return []


def infer_values(e, scope, ov=None):
    try:
        return dedupe(_infer_values(e, scope, ov))
    except RecursionError:
        return []


def infer_expr(e, scope, line=None):
    """Single-value compat wrapper."""
    return first(infer_values(e, scope))


def _binop(l, r, e):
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


def _infer_values(e, scope, ov):
    if isinstance(e, ast.Constant):
        return [inst_rt(type(e.value))]
    if isinstance(e, ast.JoinedStr):
        return [inst_rt(str)]
    if isinstance(e, (ast.List, ast.ListComp)):
        return [inst_rt(list)]
    if isinstance(e, ast.Tuple):
        return [inst_rt(tuple)]
    if isinstance(e, (ast.Dict, ast.DictComp)):
        return [inst_rt(dict)]
    if isinstance(e, (ast.Set, ast.SetComp)):
        return [inst_rt(set)]
    if isinstance(e, ast.GeneratorExp):
        return [inst_rt(types.GeneratorType)]
    if isinstance(e, ast.Compare):
        return [inst_rt(bool)]
    if isinstance(e, ast.Name):
        pos = ov if ov is not None else node_pos(e)
        return entries_values(lookup_entries(e.id, scope, pos))
    if isinstance(e, ast.Attribute):
        out = []
        for base in infer_values(e.value, scope, ov):
            out.extend(entries_values(attr_entries(base, e.attr)))
        return out
    if isinstance(e, ast.Call):
        out = []
        for f in infer_values(e.func, scope, ov):
            if isinstance(f, ClassVal):
                if f.rt is type and len(e.args) == 1:
                    for v in infer_values(e.args[0], scope, ov):
                        if isinstance(v, InstanceVal):
                            out.append(v.cls)
                    continue
                out.append(InstanceVal(f))
            elif isinstance(f, FuncVal):
                out.extend(call_return(f))
        return out
    if isinstance(e, ast.BinOp):
        l = first(infer_values(e.left, scope, ov))
        r = first(infer_values(e.right, scope, ov))
        v = _binop(l, r, e)
        return [v] if v is not None else []
    if isinstance(e, ast.UnaryOp):
        if isinstance(e.op, ast.Not):
            return [inst_rt(bool)]
        out = []
        for v in infer_values(e.operand, scope, ov):
            if isinstance(v, InstanceVal) and v.cls.rt is bool:
                out.append(inst_rt(int))
            else:
                out.append(v)
        return out
    if isinstance(e, ast.BoolOp):
        out = []
        for v in e.values:
            out.extend(infer_values(v, scope, ov))
        return out
    if isinstance(e, ast.IfExp):
        return infer_values(e.body, scope, ov) + infer_values(e.orelse, scope, ov)
    if isinstance(e, ast.NamedExpr):
        return infer_values(e.value, scope, ov)
    if isinstance(e, ast.Await):
        return []
    if isinstance(e, ast.Lambda):
        return [FuncVal('<lambda>', node=e, scope=scope)]
    if isinstance(e, ast.Subscript):
        out = []
        for v in infer_values(e.value, scope, ov):
            if isinstance(v, InstanceVal) and v.cls.rt in (str, bytes, list, tuple):
                if isinstance(e.slice, ast.Slice) or v.cls.rt is str:
                    out.append(v)
                elif v.cls.rt is bytes:
                    out.append(inst_rt(int))
        return out
    return []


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
        for bv in infer_values(base, cv.scope):
            if isinstance(bv, ClassVal):
                if bv.rt is not None:
                    if bv.rt is not object:
                        res.update(rt_dir(bv.rt))
                else:
                    res.update(class_attrs(bv, seen))
                break
    cls_scope = get_scope(cv.node, cv.scope, 'class')
    ss = stub_scope(cls_scope)
    if ss is not None:
        res.update(visible_items(ss, None))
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
        for bv in infer_values(base, cv.scope):
            if isinstance(bv, ClassVal) and bv.node is not None:
                out.extend(local_mro(bv, seen))
                break
    return out


_self_attr_cache = {}


def method_nodes(cv):
    return [st for st in cv.node.body
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))]


def init_attrs(cv):
    """name -> first binding of self.<name> assigned in __init__."""
    res = {}
    for c in local_mro(cv):
        meths = [m for m in method_nodes(c) if m.name == '__init__']
        for m in meths[-1:]:
            for n, bs in self_assignments(c, m).items():
                if n not in res:
                    res[n] = bs[0]
    return res


def instance_attr_bindings(cv, name):
    out = []
    for c in local_mro(cv):
        for m in method_nodes(c):
            out.extend(self_assignments(c, m).get(name, ()))
        if out:
            break
    return out


def self_assignments(cv, init):
    key = id(init)
    if key in _self_attr_cache:
        return _self_attr_cache[key]
    res = {}
    _self_attr_cache[key] = res
    args = list(getattr(init.args, 'posonlyargs', [])) + list(init.args.args)
    if not args:
        return res
    for dec in init.decorator_list:
        if isinstance(dec, ast.Name) and dec.id in ('staticmethod', 'classmethod'):
            return res
    selfname = args[0].arg
    cls_scope = get_scope(cv.node, cv.scope, 'class')
    fscope = get_scope(init, cls_scope, 'function')

    def add(t, kind, stmt, **data):
        res.setdefault(t.attr, []).append(
            Binding(t.attr, kind, t, t.lineno, fscope, t.col_offset,
                    stmt=stmt, owner=cls_scope, **data))

    def handle(t, value, path, kind, stmt):
        if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                and t.value.id == selfname:
            add(t, kind, stmt, value=value, path=path)
        elif isinstance(t, (ast.Tuple, ast.List)):
            for i, el in enumerate(t.elts):
                handle(el, value, path + (i,), kind, stmt)

    for n in iter_nodes(init.body):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                handle(t, n.value, (), 'assign', n)
        elif isinstance(n, ast.AnnAssign):
            t = n.target
            if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                    and t.value.id == selfname:
                add(t, 'annassign', n, value=n.value, annotation=n.annotation)
        elif isinstance(n, ast.AugAssign):
            handle(n.target, None, (), 'aug', n)
    return res


def attr_entries(val, name):
    """List of (item, filters) for attribute `name` of `val`."""
    if isinstance(val, ModuleVal) and val.ctx is not None and val.rt is None:
        res = reaching(val.ctx.scope, name, END)
        if res:
            return res
        st = val.ctx.stub
        if st is not None:
            res = reaching(st.scope, name, END)
            if res:
                return res
    if isinstance(val, (InstanceVal, ClassVal)):
        cv = val.cls if isinstance(val, InstanceVal) else val
        if cv.node is not None:
            if isinstance(val, InstanceVal):
                bs = instance_attr_bindings(cv, name)
                bs = [b for b in bs if b.kind != 'aug'] or bs
                if bs:
                    in_class = False
                    for c in local_mro(cv):
                        cs = get_scope(c.node, c.scope, 'class')
                        if any(b.name == name and b.kind in ('def', 'class')
                               for b in cs.bindings):
                            in_class = True
                        break
                    if not in_class:
                        return [(b, ()) for b in bs]
            for c in local_mro(cv):
                cs = get_scope(c.node, c.scope, 'class')
                res = reaching(cs, name, END)
                if res:
                    return res
                ss = stub_scope(cs)
                if ss is not None:
                    res = reaching(ss, name, END)
                    if res:
                        return res
    it = get_attrs(val).get(name)
    if it is None and isinstance(val, ModuleVal):
        it = submodule_val(val, name)
    return [(it, ())] if it is not None else []


def get_attrs(val):
    if val is None:
        return {}
    if isinstance(val, NsVal):
        return ns_attrs(val)
    if isinstance(val, ModuleVal):
        if val.rt is not None:
            return rt_dir(val.rt)
        if val.ctx is not None:
            res = {}
            st = val.ctx.stub
            if st is not None:
                res.update(visible_items(st.scope, None))
            res.update(visible_items(val.ctx.scope, None))
            return res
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


def get_attrs_union(vals):
    res = {}
    for v in vals:
        for n, it in get_attrs(v).items():
            if n not in res:
                res[n] = it
    return res


# ---------------------------------------------------------------------------
# Completion
# ---------------------------------------------------------------------------

def describe(name, item):
    if isinstance(item, NsVal):
        return item.type, '%s (runtime)' % item.type
    if isinstance(item, NsAttr):
        return 'attribute', 'attribute (runtime)'
    if isinstance(item, LazyMod):
        return 'module', 'module ' + name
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
    if SETTINGS.get('case_insensitive', True):
        n = name.lower()
        p = prefix.lower()
    else:
        n, p = name, prefix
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

    def import_completion(self, full_before, prefix):
        """Handle completion inside import statements.

        Returns (candidates, keywords) or None when not in an import."""
        blines = full_before.split('\n')
        groups = logical_groups(blines)
        if not groups:
            return None
        start = groups[-1][0]
        text = '\n'.join(blines[start:])
        text = re.sub(r'\\\n', ' ', text).replace('\n', ' ')
        if ';' in text:
            text = text.rsplit(';', 1)[1]
        pre = text[:len(text) - len(prefix)] if prefix else text
        pre = pre.lstrip()
        if not re.match(r'(import|from)\s', pre):
            return None
        ctx = self.ctx
        m = re.match(r'^import\s+(?:[\w.]+(?:\s+as\s+\w+)?\s*,\s*)*'
                     r'((?:\w+\s*\.\s*)*)$', pre)
        if m:
            base = re.sub(r'\s+', '', m.group(1)).rstrip('.')
            return self.module_names(base, 0), []
        m = re.match(r'^from\s+(\.*)\s*((?:\w+\s*\.\s*)*)$', pre)
        if m:
            dots = len(m.group(1))
            base = re.sub(r'\s+', '', m.group(2)).rstrip('.')
            res = self.module_names(base, dots)
            kws = ['import'] if dots and not base and \
                (not prefix or pre[-1:].isspace()) else []
            return res, kws
        m = re.match(r'^from\s+(\.*)\s*([\w.]*)\s+import\s+\(?\s*'
                     r'(?:\w+(?:\s+as\s+\w+)?\s*,\s*)*$', pre)
        if m and (m.group(1) or m.group(2)):
            mv = resolve_module_val(m.group(2), ctx, len(m.group(1)))
            if mv is None:
                return {}, []
            res = dict(module_exports(mv))
            if module_all(mv) is None:
                for n in submodule_names(mv):
                    if n not in res and not n.startswith('_'):
                        res[n] = LazyMod(n)
            return res, []
        m = re.match(r'^from\s+(\.*)\s*([\w.]*)\s+$', pre)
        if m and (m.group(1) or m.group(2)):
            return {}, ['import']
        return {}, []

    def module_names(self, base, level):
        if not base and not level:
            return dict((n, LazyMod(n)) for n in top_level_modules())
        mv = resolve_module_val(base, self.ctx, level)
        if mv is None:
            return {}
        return dict((n, LazyMod(n)) for n in submodule_names(mv))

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
        imp = self.import_completion(full_before, prefix)
        if imp is not None:
            candidates, kws = imp
            entries = [(n, False) for n in candidates
                       if matches(n, prefix, self.fuzzy)]
            entries += [(k, True) for k in kws if matches(k, prefix, self.fuzzy)]
            return self.format(entries, candidates, prefix)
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
            bcol = len(cur[:col].encode('utf-8'))
            vals = infer_values(node, scope, (L, bcol))
            items = {}
            for val in vals:
                its = get_attrs(val)
                if isinstance(val, ModuleVal):
                    its = public_items(its)
                    for n in submodule_names(val):
                        if n not in its and not n.startswith('_'):
                            its[n] = LazyMod(n)
                for n, it in its.items():
                    if n not in items:
                        items[n] = it
            candidates = items
        else:
            if re.match(r'^\s*(async\s+)?def\s+$', pre) or \
                    re.match(r'^\s*class\s+$', pre):
                return []
            if re.match(r'^\s*(import|from)\s', pre):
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
        return self.format(entries, candidates, prefix)

    def format(self, entries, candidates, prefix):
        entries.sort(key=sort_key)
        out = []
        for name, is_kw in entries:
            if is_kw:
                typ, desc = 'keyword', name
            else:
                typ, desc = describe(name, candidates[name])
            comp = name[len(prefix):]
            if SETTINGS.get('add_bracket') and typ in ('function', 'class'):
                comp += '('
            out.append({
                'name': name,
                'complete': comp,
                'type': typ,
                'description': desc,
            })
        return out


# ---------------------------------------------------------------------------
# Navigation (infer / goto)
# ---------------------------------------------------------------------------

ROOT = None


def rel_path(path):
    root = ROOT or os.path.dirname(os.path.abspath(path))
    rel = os.path.relpath(os.path.abspath(path), root)
    if rel.startswith('..'):
        rel = os.path.basename(path)
    return rel.replace(os.sep, '/')


def module_name_of(ctx):
    rel = rel_path(ctx.path)
    root = os.path.abspath(ROOT or ctx.dir)
    if PROJECT_CFG:
        best = None
        for sp in search_paths():
            if sp == root:
                continue
            try:
                r = os.path.relpath(ctx.path, sp)
            except ValueError:
                continue
            if r.startswith('..'):
                continue
            if best is None or len(r) < len(best):
                best = r
        if best is not None and (rel.startswith('..') or
                                 PROJECT_CFG.get('sys_path') or
                                 len(best) < len(rel)):
            rel = best.replace(os.sep, '/')
    if rel.endswith('.pyi'):
        rel = rel[:-4]
        if rel.startswith('stubs/'):
            rel = rel[6:]
    elif rel.endswith('.py'):
        rel = rel[:-3]
    parts = rel.split('/')
    if parts and parts[-1] == '__init__' and len(parts) > 1:
        parts = parts[:-1]
    return '.'.join(parts)


def qual(scope):
    if scope is None:
        return ''
    if scope.kind == 'module':
        return module_name_of(scope.ctx)
    if scope.kind in ('class', 'function'):
        return qual(scope.parent) + '.' + scope.node.name
    return qual(scope.parent)


def char_col(ctx, line, bcol):
    lines = ctx.patched
    if not (1 <= line <= len(lines)):
        return bcol
    try:
        return len(lines[line - 1].encode('utf-8')[:bcol].decode('utf-8', 'ignore'))
    except Exception:
        return bcol


def src_line(ctx, line):
    if 1 <= line <= len(ctx.lines):
        return ctx.lines[line - 1]
    return ''


def def_name_pos(ctx, node):
    """(line, char col) of the name identifier of a def/class."""
    line = node.lineno
    text = src_line(ctx, line)
    c = char_col(ctx, line, node.col_offset)
    if isinstance(node, ast.ClassDef):
        rx = r'class\s+(%s)\b' % re.escape(node.name)
    else:
        rx = r'(?:async\s+)?def\s+(%s)\b' % re.escape(node.name)
    m = re.compile(rx).search(text, c)
    if m:
        return line, m.start(1)
    return line, c


def find_word_after(ctx, line, ccol, word):
    text = src_line(ctx, line)
    m = re.compile(r'(?<![\w])%s(?![\w])' % re.escape(word)).search(text, ccol)
    if m:
        return line, m.start()
    return line, ccol


def stmt_tokens(ctx, st):
    toks = []
    for ln in range(st.lineno, (st.end_lineno or st.lineno) + 1):
        text = src_line(ctx, ln)
        start = char_col(ctx, ln, st.col_offset) if ln == st.lineno else 0
        seg = text
        if ln == st.end_lineno and st.end_col_offset is not None:
            seg = text[:char_col(ctx, ln, st.end_col_offset)]
        hashpos = seg.find('#', start)
        if hashpos != -1:
            seg = seg[:hashpos]
        for m in re.finditer(r'[A-Za-z_]\w*', seg[start:]):
            toks.append((m.group(0), ln, start + m.start()))
    return toks


def import_positions(ctx, st):
    """Returns (module_parts, [alias info]) with (line, col) positions."""
    toks = stmt_tokens(ctx, st)
    i = 0
    mod_parts = []
    if isinstance(st, ast.ImportFrom):
        i = 1
        while i < len(toks) and toks[i][0] != 'import':
            mod_parts.append(toks[i])
            i += 1
    i += 1
    aliases = []
    for a in st.names:
        info = {'parts': [], 'as': None}
        if a.name == '*':
            aliases.append(info)
            continue
        for part in a.name.split('.'):
            if i < len(toks) and toks[i][0] == part:
                info['parts'].append(toks[i])
                i += 1
        if a.asname and i + 1 < len(toks) and toks[i][0] == 'as':
            info['as'] = toks[i + 1]
            i += 2
        aliases.append(info)
    return mod_parts, aliases


def norm_text(t):
    t = re.sub(r'#[^\n]*', ' ', t)
    return re.sub(r'\s+', ' ', t).strip()


def segment(ctx, node, end=None):
    src = '\n'.join(ctx.patched)
    try:
        if end is None:
            t = ast.get_source_segment(src, node)
        else:
            lines = ctx.patched
            sl, sc = node.lineno, node.col_offset
            el, ec = end
            chunk = [l.encode('utf-8') for l in lines[sl - 1:el]]
            if len(chunk) == 1:
                t = chunk[0][sc:ec].decode('utf-8', 'ignore')
            else:
                parts = [chunk[0][sc:]] + chunk[1:-1] + [chunk[-1][:ec]]
                t = b'\n'.join(parts).decode('utf-8', 'ignore')
    except Exception:
        t = None
    return norm_text(t or '')


def stmt_description(b):
    st = b.data.get('stmt')
    ctx = b.scope.ctx
    if b.data.get('expr') is not None:
        return segment(ctx, b.data['expr'])
    if st is None:
        return b.name
    if isinstance(st, ast.ExceptHandler):
        if st.body:
            return segment(ctx, st, (st.body[0].lineno, st.body[0].col_offset)
                           ).rstrip(':').strip()
        return segment(ctx, st)
    body = getattr(st, 'body', None)
    if isinstance(body, list) and body:
        t = segment(ctx, st, (body[0].lineno, body[0].col_offset))
        return t.rstrip().rstrip(':').strip()
    return segment(ctx, st)


def rt_full_name(obj):
    mod = getattr(obj, '__module__', None) or 'builtins'
    qn = getattr(obj, '__qualname__', None) or getattr(obj, '__name__', '?')
    return '%s.%s' % (mod, qn)


def rt_signature(obj, name):
    try:
        sig = str(inspect.signature(obj))
    except Exception:
        sig = '(...)'
    return 'def %s%s' % (name, sig)


def mkdef(name, typ, full_name, module_path, line, column, description,
          docstring=''):
    return {'name': name, 'type': typ, 'full_name': full_name,
            'module_path': module_path, 'line': line, 'column': column,
            'description': description, 'docstring': docstring or ''}


def func_params(node):
    try:
        return ast.unparse(node.args)
    except Exception:
        return '...'


def value_def(v, name=None):
    if isinstance(v, (NsVal, NsAttr)):
        return ns_def(v)
    if isinstance(v, ModuleVal):
        nm = name or v.name.split('.')[-1]
        if v.ctx is not None:
            doc = ast.get_docstring(v.ctx.tree) or ''
            return mkdef(nm, 'module', module_name_of(v.ctx),
                         rel_path(v.ctx.path), 1, 0, 'module ' + nm, doc)
        if v.nsdir:
            return mkdef(nm, 'module', v.name, rel_path(v.nsdir), 1, 0,
                         'module ' + nm, '')
        fn = getattr(v.rt, '__name__', v.name) if v.rt is not None else v.name
        return mkdef(nm, 'module', fn, '', 0, 0, 'module ' + nm, '')
    if isinstance(v, (ClassVal, InstanceVal)):
        inst = isinstance(v, InstanceVal)
        cv = v.cls if inst else v
        typ = 'instance' if inst else 'class'
        if cv.node is not None:
            ctx = cv.scope.ctx
            line, col = def_name_pos(ctx, cv.node)
            cs = get_scope(cv.node, cv.scope, 'class')
            desc = ('instance of ' if inst else 'class ') + cv.name
            return mkdef(cv.name, typ, qual(cs), rel_path(ctx.path), line, col,
                         desc, ast.get_docstring(cv.node) or '')
        rt = cv.rt
        nm = getattr(rt, '__name__', cv.name)
        desc = ('instance of ' if inst else 'class ') + nm
        return mkdef(nm, typ, rt_full_name(rt), '', 0, 0, desc, '')
    if isinstance(v, FuncVal):
        if v.node is not None:
            ctx = v.scope.ctx
            if isinstance(v.node, ast.Lambda):
                return mkdef('<lambda>', 'function', qual(v.scope) + '.<lambda>',
                             rel_path(ctx.path), v.node.lineno,
                             char_col(ctx, v.node.lineno, v.node.col_offset),
                             'lambda', '')
            line, col = def_name_pos(ctx, v.node)
            fs = get_scope(v.node, v.scope, 'function')
            return mkdef(v.node.name, 'function', qual(fs), rel_path(ctx.path),
                         line, col, 'def %s(%s)' % (v.node.name,
                                                    func_params(v.node)),
                         ast.get_docstring(v.node) or '')
        nm = getattr(v.rt, '__name__', v.name)
        return mkdef(nm, 'function', rt_full_name(v.rt), '', 0, 0,
                     rt_signature(v.rt, nm), '')
    return None


def binding_def(b):
    k = b.kind
    ctx = b.scope.ctx
    if k == 'def':
        return value_def(FuncVal(b.name, node=b.node, scope=b.scope))
    if k == 'class':
        return value_def(ClassVal(b.name, node=b.node, scope=b.scope))
    path = rel_path(ctx.path)
    if k == 'param':
        arg = b.data['arg']
        return mkdef(b.name, 'param', qual(b.scope) + '.' + b.name, path,
                     arg.lineno, char_col(ctx, arg.lineno, arg.col_offset),
                     'param ' + b.name, '')
    if k in ('import', 'from', 'star'):
        st = b.node
        line, col = b.lineno, char_col(ctx, b.lineno, st.col_offset)
        try:
            _, aliases = import_positions(ctx, st)
            for a, info in zip(st.names, aliases):
                nm = a.asname or a.name.split('.')[0]
                if nm != b.name:
                    continue
                if a.asname and info['as']:
                    line, col = info['as'][1], info['as'][2]
                elif info['parts']:
                    line, col = info['parts'][0][1], info['parts'][0][2]
                break
        except Exception:
            pass
        if k == 'import':
            typ = 'module'
            full = b.data['module']
        else:
            vals = infer_binding(b)
            typ = 'module'
            if vals:
                d = value_def(vals[0])
                if d:
                    typ = d['type']
            full = (b.data['module'] + '.' if b.data.get('module') else '') + \
                b.data.get('attr', b.name)
        return mkdef(b.name, typ, full, path, line, col, segment(ctx, st), '')
    owner = b.data.get('owner')
    fq = (qual(owner) if owner is not None else qual(b.scope)) + '.' + b.name
    if k == 'except':
        h = b.node
        line, col = h.lineno, char_col(ctx, h.lineno, h.col_offset)
        m = re.compile(r'\bas\s+(%s)\b' % re.escape(b.name)).search(
            src_line(ctx, line), col)
        if m:
            col = m.start(1)
        return mkdef(b.name, 'statement', fq, path, line, col,
                     stmt_description(b), '')
    n = b.node
    if isinstance(n, ast.Attribute):
        line = n.end_lineno
        col = char_col(ctx, line, n.end_col_offset) - len(n.attr)
    else:
        line, col = n.lineno, char_col(ctx, n.lineno, n.col_offset)
    return mkdef(b.name, 'statement', fq, path, line, col,
                 stmt_description(b), '')


def local_module_def(mv):
    if mv is None or (mv.ctx is None and not mv.nsdir):
        return None
    return [value_def(mv)]


def follow_item(item, seen=None):
    """Follow an import chain to final definitions (list) or None."""
    if seen is None:
        seen = set()
    if isinstance(item, StarRef):
        return follow_item(item.item, seen)
    if isinstance(item, ModuleVal):
        return local_module_def(item)
    if not (isinstance(item, Binding) and item.kind in ('import', 'from')):
        d = item_def(item)
        return [d] if d else None
    if id(item) in seen:
        return None
    seen.add(id(item))
    ctx = item.scope.ctx
    d = item.data
    if item.kind == 'import':
        return local_module_def(resolve_module_val(d['module'], ctx))
    mv = resolve_module_val(d['module'], ctx, d['level'])
    if mv is None:
        return None
    if mv.ctx is not None:
        ents = reaching(mv.ctx.scope, d['attr'], END)
        if ents:
            out = []
            for it, _ in ents:
                r = follow_item(it, seen)
                if r:
                    out.extend(r)
            return out or None
    if mv.ctx is not None or mv.nsdir:
        return local_module_def(submodule_val(mv, d['attr']))
    return None


def item_def(item, follow=False):
    if follow:
        r = follow_item(item)
        if r:
            return r[0] if len(r) == 1 else r
    if isinstance(item, StarRef):
        d = binding_def(item.binding)
        if d is not None:
            d['name'] = item.name
            mod = item.binding.data.get('module') or ''
            d['full_name'] = (mod + '.' if mod else '') + item.name
            v = item_value(item)
            vd = value_def(v) if v is not None else None
            if vd:
                d['type'] = vd['type']
        return d
    if isinstance(item, LazyMod):
        return None
    if isinstance(item, (NsVal, NsAttr)):
        return ns_def(item, goto=True)
    if isinstance(item, Binding):
        return binding_def(item)
    if isinstance(item, RtAttr):
        v = item_value(item)
        if v is None:
            return None
        d = value_def(v)
        if d is not None and isinstance(v, InstanceVal):
            d['name'] = item.name
        return d
    return value_def(item)


def find_word(lines, line, col):
    text = lines[line - 1]
    if col < len(text) and is_ident_char(text[col]):
        s = col
    elif 0 < col <= len(text) and is_ident_char(text[col - 1]):
        s = col - 1
    else:
        return None
    start = s
    while start > 0 and is_ident_char(text[start - 1]):
        start -= 1
    end = s
    while end < len(text) and is_ident_char(text[end]):
        end += 1
    word = text[start:end]
    if not word.isidentifier():
        return None
    if word in KEYWORD_SET and word not in ('True', 'False', 'None'):
        return None
    if in_string_or_comment('\n'.join(lines[:line - 1] + [text[:start]])):
        return None
    return word, start


class Locator(object):
    def __init__(self, ctx, line, ccol, word):
        self.ctx = ctx
        self.line = line
        self.ccol = ccol
        self.word = word
        self.hit = None

    def at(self, line, bcol):
        return line == self.line and char_col(self.ctx, line, bcol) == self.ccol

    def at_c(self, line, ccol):
        return line == self.line and ccol == self.ccol

    def found(self, *hit):
        if self.hit is None:
            self.hit = hit

    def run(self):
        for st in self.ctx.tree.body:
            self.walk(st, self.ctx.scope)
        return self.hit

    def walk_args(self, args, outer, inner):
        for d in list(args.defaults) + [x for x in args.kw_defaults if x]:
            self.walk(d, outer)
        allargs = list(getattr(args, 'posonlyargs', [])) + list(args.args) + \
            ([args.vararg] if args.vararg else []) + list(args.kwonlyargs) + \
            ([args.kwarg] if args.kwarg else [])
        for a in allargs:
            if a.annotation is not None:
                self.walk(a.annotation, outer)
            if a.arg == self.word and self.at(a.lineno, a.col_offset):
                self.found('param', a, inner)

    def walk(self, node, scope):
        if self.hit is not None:
            return
        w = self.word
        ctx = self.ctx
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in node.decorator_list:
                self.walk(d, scope)
            if node.returns is not None:
                self.walk(node.returns, scope)
            if node.name == w:
                l, c = def_name_pos(ctx, node)
                if self.at_c(l, c):
                    self.found('def', node, scope)
            fs = get_scope(node, scope, 'function')
            self.walk_args(node.args, scope, fs)
            for st in node.body:
                self.walk(st, fs)
            return
        if isinstance(node, ast.ClassDef):
            for d in node.decorator_list:
                self.walk(d, scope)
            for b in node.bases:
                self.walk(b, scope)
            for k in node.keywords:
                self.walk(k.value, scope)
            if node.name == w:
                l, c = def_name_pos(ctx, node)
                if self.at_c(l, c):
                    self.found('def', node, scope)
            cs = get_scope(node, scope, 'class')
            for st in node.body:
                self.walk(st, cs)
            return
        if isinstance(node, ast.Lambda):
            ls = get_scope(node, scope, 'lambda')
            self.walk_args(node.args, scope, ls)
            self.walk(node.body, ls)
            return
        if isinstance(node, COMP_NODES):
            cs = get_scope(node, scope, 'comp')
            for ch in ast.iter_child_nodes(node):
                self.walk(ch, cs)
            return
        if isinstance(node, ast.Name):
            if node.id == w and self.at(node.lineno, node.col_offset):
                self.found('name', node, scope)
            return
        if isinstance(node, ast.Attribute):
            self.walk(node.value, scope)
            if node.attr == w and node.end_lineno == self.line:
                c = char_col(ctx, node.end_lineno, node.end_col_offset) - len(w)
                if c == self.ccol:
                    self.found('attr', node, scope)
            return
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            try:
                mod_parts, aliases = import_positions(ctx, node)
            except Exception:
                return
            if isinstance(node, ast.ImportFrom):
                for i, t in enumerate(mod_parts):
                    if t[0] == w and self.at_c(t[1], t[2]):
                        dotted = '.'.join(x[0] for x in mod_parts[:i + 1])
                        self.found('modpart', node, scope, dotted,
                                   node.level or 0)
                        return
            for a, info in zip(node.names, aliases):
                if info['as'] and info['as'][0] == w and \
                        self.at_c(info['as'][1], info['as'][2]):
                    self.found('alias', node, scope, a.asname)
                    return
                for i, t in enumerate(info['parts']):
                    if t[0] == w and self.at_c(t[1], t[2]):
                        if isinstance(node, ast.ImportFrom):
                            if a.asname:
                                self.found('fromname', node, scope, a.name)
                            else:
                                self.found('alias', node, scope, a.name)
                        elif i == 0 and not a.asname:
                            self.found('alias', node, scope, w)
                        else:
                            dotted = '.'.join(x[0] for x in info['parts'][:i + 1])
                            self.found('modpart', node, scope, dotted, 0)
                        return
            return
        if isinstance(node, ast.ExceptHandler):
            if node.type is not None:
                self.walk(node.type, scope)
            if node.name == w and node.lineno == self.line:
                m = re.compile(r'\bas\s+(%s)\b' % re.escape(w)).search(
                    src_line(ctx, node.lineno))
                if m and m.start(1) == self.ccol:
                    self.found('except', node, scope)
            for st in node.body:
                self.walk(st, scope)
            return
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            if w in node.names and node.lineno == self.line:
                self.found('global', node, scope)
            return
        for ch in ast.iter_child_nodes(node):
            self.walk(ch, scope)


def binding_for_node(scope, node, name=None):
    for b in scope.bindings:
        if b.node is node and (name is None or b.name == name):
            return b
    return None


def global_lookup(word, scope, ctx):
    s = scope
    while s is not None and s.kind != 'module':
        s = s.parent
    return lookup_entries(word, s or ctx.scope, END)


def self_binding_for(node, scope):
    """Binding for `self.attr = ...` target node within a method scope."""
    s = scope
    while s is not None and s.kind != 'function':
        s = s.parent
    if s is None or s.parent is None or s.parent.kind != 'class':
        return None
    cv = class_of_scope(s.parent)
    for bs in self_assignments(cv, s.node).values():
        for b in bs:
            if b.node is node:
                return b
    return None


def navigate(ctx, lines, line, col, mode, follow=False):
    w = find_word(lines, line, col)
    if w is None:
        raise SithError('no name at cursor')
    word, ccol = w
    hit = Locator(ctx, line, ccol, word).run()
    entries = None   # list of (item, filters)
    values = None
    if hit is None:
        if word in ('True', 'False', 'None'):
            values = [inst_rt(type(ast.literal_eval(word)))]
            entries = []
        else:
            sc = Completer(ctx.path, lines, line, col, False)
            sc._ctx = ctx
            scope = sc.cursor_scope()
            bcol = len(lines[line - 1][:ccol].encode('utf-8'))
            entries = lookup_entries(word, scope, (line, bcol))
    else:
        kind, node, scope = hit[0], hit[1], hit[2]
        if kind == 'name':
            if word in ('True', 'False', 'None'):
                entries = []
                values = [inst_rt(type(ast.literal_eval(word)))]
            elif isinstance(node.ctx, ast.Load):
                entries = lookup_entries(word, scope, node_pos(node))
            else:
                b = binding_for_node(scope, node)
                if b is not None:
                    entries = [(b, ())]
                else:
                    entries = global_lookup(word, scope, ctx)
        elif kind == 'param':
            b = binding_for_node(scope, node)
            entries = [(b, ())] if b is not None else []
        elif kind == 'def':
            b = binding_for_node(scope, node)
            entries = [(b, ())] if b is not None else []
        elif kind == 'attr':
            entries = []
            if not isinstance(node.ctx, ast.Load):
                b = self_binding_for(node, scope)
                if b is not None:
                    entries = [(b, ())]
            if not entries:
                for base in infer_values(node.value, scope):
                    entries.extend(attr_entries(base, node.attr))
        elif kind == 'alias':
            b = None
            for x in scope.bindings:
                if x.node is node and x.name == hit[3]:
                    b = x
            entries = [(b, ())] if b is not None else []
        elif kind == 'fromname':
            b = None
            for x in scope.bindings:
                if x.node is node and x.data.get('attr') == hit[3]:
                    b = x
            entries = [(b, ())] if b is not None else []
            if mode == 'goto':
                values = None
        elif kind == 'modpart':
            mv = resolve_module_val(hit[3], ctx, hit[4])
            entries = []
            values = [mv] if mv is not None else []
            if mode == 'goto':
                defs = [value_def(v) for v in values]
                return finish(defs)
        elif kind == 'except':
            b = binding_for_node(scope, node, word)
            entries = [(b, ())] if b is not None else []
        elif kind == 'global':
            entries = global_lookup(word, scope, ctx)
        else:
            entries = []
    if mode == 'goto':
        defs = []
        for item, _ in entries:
            d = item_def(item, follow)
            if isinstance(d, list):
                defs.extend(d)
            else:
                defs.append(d)
        if values and not entries:
            defs.extend(value_def(v) for v in values)
        return finish(defs)
    if values is None:
        values = entries_values(entries)
    return finish([value_def(v) for v in values])


def finish(defs):
    out = []
    seen = set()
    for d in defs:
        if not d:
            continue
        k = json.dumps(d, sort_keys=True)
        if k in seen:
            continue
        seen.add(k)
        out.append(d)
    out.sort(key=lambda d: (d['module_path'], d['line'], d['column']))
    return out


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------

_STMT_START = re.compile(r'^\s*(def|class|import|from|return|if|elif|while|'
                         r'for|with|try|except|raise|@)\b')


def open_brackets(text):
    """Forward scan; return stack of (char, pos) of unclosed brackets."""
    stack = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == '#':
            j = text.find('\n', i)
            if j == -1:
                break
            i = j
            continue
        if c == '\n':
            if stack and _STMT_START.match(text[i + 1:text.find('\n', i + 1)
                                                if text.find('\n', i + 1) != -1
                                                else n]):
                stack = []
            i += 1
            continue
        if c in '"\'':
            triple = text.startswith(c * 3, i)
            q = c * 3 if triple else c
            i += len(q)
            while i < n:
                ch = text[i]
                if ch == '\\':
                    i += 2
                    continue
                if not triple and ch == '\n':
                    break
                if text.startswith(q, i):
                    i += len(q) - 1
                    break
                i += 1
            i += 1
            continue
        if c in '([{':
            stack.append((c, i))
        elif c in ')]}':
            if stack:
                stack.pop()
        i += 1
    return stack


def split_args(s):
    parts = []
    depth = 0
    start = 0
    i = 0
    n = len(s)
    while i < n:
        c = s[i]
        if c in '"\'':
            triple = s.startswith(c * 3, i)
            q = c * 3 if triple else c
            i += len(q)
            while i < n:
                if s[i] == '\\':
                    i += 2
                    continue
                if s.startswith(q, i):
                    i += len(q)
                    break
                i += 1
            continue
        if c == '#':
            j = s.find('\n', i)
            i = n if j == -1 else j
            continue
        if c in '([{':
            depth += 1
        elif c in ')]}':
            depth -= 1
        elif c == ',' and depth == 0:
            parts.append(s[start:i])
            start = i + 1
        i += 1
    parts.append(s[start:])
    return parts


def classify_arg(a):
    a = a.strip()
    if a.startswith('**'):
        return ('dstar', None)
    if a.startswith('*'):
        return ('star', None)
    m = re.match(r'^([A-Za-z_]\w*)\s*=(?!=)', a)
    if m:
        return ('kw', m.group(1))
    return ('pos', None)


def find_call(lines, line, col):
    """Return (callee expr text, open paren offset, args text, full text)."""
    text = '\n'.join(lines[:line - 1] + [lines[line - 1][:col]])
    if in_string_or_comment(text):
        return None
    stack = open_brackets(text)
    for ch, pos in reversed(stack):
        if ch != '(':
            continue
        j = pos
        while j > 0 and text[j - 1] in ' \t':
            j -= 1
        if j == 0 or not (is_ident_char(text[j - 1]) or text[j - 1] in ')]'):
            continue
        expr = scan_expr(text, pos)
        if not expr or not expr.strip():
            continue
        e = expr.strip()
        if e in KEYWORD_SET and e not in ('True', 'False', 'None'):
            continue
        if re.match(r'^\d', e):
            continue
        before = text[:pos - len(expr)] if text[:pos].endswith(expr) else ''
        bl = before.split('\n')[-1]
        if re.search(r'\b(def|class)\s*$', bl):
            return None
        rest = '\n'.join([lines[line - 1][col:]] + lines[line:])
        return e, pos, text[pos + 1:] + arg_tail(rest), text
    return None


def arg_tail(s):
    """Text of the current argument following the cursor."""
    depth = 0
    for i, c in enumerate(s):
        if c in '([{':
            depth += 1
        elif c in ')]}':
            if depth == 0:
                return s[:i]
            depth -= 1
        elif c == ',' and depth == 0:
            return s[:i]
        elif c in '"\'#\n' and depth == 0:
            return s[:i]
    return s


def ann_text(a):
    try:
        return ast.unparse(a)
    except Exception:
        return '...'


def node_params(node, skip_first):
    """List of (text, kind, name) for a def node."""
    a = node.args
    posonly = list(getattr(a, 'posonlyargs', []))
    pos = posonly + list(a.args)
    defaults = list(a.defaults)
    dstart = len(pos) - len(defaults)
    out = []

    def render(arg, prefix='', default=None):
        t = prefix + arg.arg
        if arg.annotation is not None:
            t += ': ' + ann_text(arg.annotation)
        if default is not None:
            t += '=' + ann_text(default)
        return t

    for i, arg in enumerate(pos):
        d = defaults[i - dstart] if i >= dstart else None
        kind = 'posonly' if i < len(posonly) else 'pos'
        out.append((render(arg, '', d), kind, arg.arg))
    if skip_first and out:
        out = out[1:]
    if a.vararg:
        out.append((render(a.vararg, '*'), 'varpos', a.vararg.arg))
    for arg, d in zip(a.kwonlyargs, a.kw_defaults):
        out.append((render(arg, '', d), 'kwonly', arg.arg))
    if a.kwarg:
        out.append((render(a.kwarg, '**'), 'varkw', a.kwarg.arg))
    return out


_RT_KIND = {
    inspect.Parameter.POSITIONAL_ONLY: 'posonly',
    inspect.Parameter.POSITIONAL_OR_KEYWORD: 'pos',
    inspect.Parameter.VAR_POSITIONAL: 'varpos',
    inspect.Parameter.KEYWORD_ONLY: 'kwonly',
    inspect.Parameter.VAR_KEYWORD: 'varkw',
}


def rt_params(sig, skip_self):
    out = []
    for p in sig.parameters.values():
        kind = _RT_KIND[p.kind]
        t = p.name
        if kind == 'varpos':
            t = '*' + t
        elif kind == 'varkw':
            t = '**' + t
        if p.annotation is not inspect.Parameter.empty:
            t += ': ' + inspect.formatannotation(p.annotation)
        if p.default is not inspect.Parameter.empty:
            t += '=' + repr(p.default)
        out.append((t, kind, p.name))
    if skip_self and out and out[0][2] in ('self', 'cls') and \
            out[0][1] in ('pos', 'posonly'):
        out = out[1:]
    return out


def param_index(params, before, current):
    """Python-style binding of the argument at the cursor."""
    idx = dict((p[2], i) for i, p in enumerate(params)
               if p[1] in ('pos', 'kwonly'))
    varpos = [i for i, p in enumerate(params) if p[1] == 'varpos']
    varkw = [i for i, p in enumerate(params) if p[1] == 'varkw']
    positional = [i for i, p in enumerate(params) if p[1] in ('posonly', 'pos')]
    kind, name = current
    if kind == 'kw':
        if name in idx:
            return idx[name]
        return varkw[0] if varkw else None
    if kind == 'dstar':
        return varkw[0] if varkw else None
    if kind == 'star':
        return varpos[0] if varpos else None
    used_kw = set(n for k, n in before if k == 'kw')
    if any(k == 'star' for k, _ in before):
        return varpos[0] if varpos else None
    npos = sum(1 for k, _ in before if k == 'pos')
    avail = [i for i in positional if params[i][2] not in used_kw or
             params[i][1] == 'posonly']
    if npos < len(avail):
        return avail[npos]
    return varpos[0] if varpos else None


def is_method_def(fv):
    node = fv.node
    if fv.scope is None or fv.scope.kind != 'class' or \
            not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    for d in node.decorator_list:
        if getattr(d, 'id', None) == 'staticmethod':
            return False
    return True


def make_sig(name, params, ret, doc, path, line):
    desc = 'def %s(%s)' % (name, ', '.join(p[0] for p in params))
    if ret:
        desc += ' -> ' + ret
    return {'name': name, 'params': params, 'description': desc,
            'docstring': doc or '', '_key': (path, line)}


def func_sigs(fv, name=None, skip=None, doc=None):
    node = fv.node
    if isinstance(node, ast.Lambda):
        ps = node_params(node, False)
        return [make_sig(name or '<lambda>', ps, None, doc,
                         rel_path(fv.scope.ctx.path), node.lineno)]
    if skip is None:
        skip = is_method_def(fv)
    nm = name or node.name
    if doc is None:
        doc = ast.get_docstring(node) or ''
    sdefs, ss = stub_defs(fv)
    if sdefs:
        ctx = ss.ctx
        nodes = sdefs
        if not doc:
            doc = ast.get_docstring(sdefs[-1]) or ''
    else:
        ctx = fv.scope.ctx
        nodes = overload_group(fv.scope, node.name) if fv.scope is not None \
            else [node]
        if node not in nodes and not any(has_overload(n) for n in nodes):
            nodes = [node]
    out = []
    for n in nodes:
        ret = ann_text(n.returns) if n.returns is not None else None
        out.append(make_sig(nm, node_params(n, skip), ret, doc,
                            rel_path(ctx.path), n.lineno))
    return out


def dataclass_params(cv):
    decos = [getattr(d, 'id', getattr(d, 'attr', None)) for d in
             cv.node.decorator_list] + \
        [getattr(getattr(d, 'func', None), 'id', None) for d in
         cv.node.decorator_list] + \
        [getattr(getattr(d, 'func', None), 'attr', None) for d in
         cv.node.decorator_list]
    if 'dataclass' not in decos:
        return None
    out = []
    for c in reversed(local_mro(cv)):
        for st in c.node.body:
            if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
                t = st.target.id + ': ' + ann_text(st.annotation)
                if st.value is not None:
                    t += '=' + ann_text(st.value)
                out = [p for p in out if p[2] != st.target.id]
                out.append((t, 'pos', st.target.id))
    return out


def rt_sigs(obj, name, skip_self):
    ps = []
    ret = None
    try:
        sig = inspect.signature(obj)
    except Exception:
        sig = None
    if sig is not None:
        ps = rt_params(sig, skip_self)
        if sig.return_annotation is not inspect.Signature.empty:
            ret = inspect.formatannotation(sig.return_annotation)
    try:
        doc = inspect.getdoc(obj) or ''
    except Exception:
        doc = ''
    return [make_sig(name, ps, ret, doc, '', 0)]


def value_sigs(v, via_instance):
    if isinstance(v, FuncVal):
        if v.node is not None:
            return func_sigs(v)
        if v.rt is not None:
            return rt_sigs(v.rt, getattr(v.rt, '__name__', v.name),
                           via_instance)
        return []
    if isinstance(v, ClassVal):
        if v.node is not None:
            doc = ast.get_docstring(v.node) or ''
            out = []
            for f in entries_values(attr_entries(v, '__init__')):
                if isinstance(f, FuncVal) and f.node is not None:
                    for s in func_sigs(f, v.name, True,
                                       doc or ast.get_docstring(f.node)):
                        s['description'] = s['description'].split(' -> ')[0]
                        out.append(s)
            if out:
                return out
            dp = dataclass_params(v)
            ctx = v.scope.ctx
            return [make_sig(v.name, dp or [], None, doc, rel_path(ctx.path),
                             v.node.lineno)]
        if v.rt is not None:
            return rt_sigs(v.rt, getattr(v.rt, '__name__', v.name), False)
        return []
    if isinstance(v, InstanceVal):
        out = []
        for f in entries_values(attr_entries(v, '__call__')):
            if isinstance(f, FuncVal) and f.node is not None:
                out.extend(func_sigs(f))
        return out
    return []


def signatures(ctx, lines, line, col):
    fc = find_call(lines, line, col)
    if fc is None:
        return []
    expr, pos, args_text, text = fc
    try:
        node = ast.parse(expr, mode='eval').body
    except (SyntaxError, ValueError):
        return []
    sc = Completer(ctx.path, lines, line, col, False)
    sc._ctx = ctx
    scope = sc.cursor_scope()
    pl = text.count('\n', 0, pos) + 1
    pline = text[:pos].split('\n')[-1]
    pcol = len(pline.encode('utf-8'))
    vals = infer_values(node, scope, (pl, pcol))
    via_instance = isinstance(node, ast.Attribute) and any(
        isinstance(b, InstanceVal) for b in infer_values(node.value, scope,
                                                         (pl, pcol)))
    parts = split_args(args_text)
    before = [classify_arg(p) for p in parts[:-1]]
    current = classify_arg(parts[-1])
    sigs = []
    for v in vals:
        sigs.extend(value_sigs(v, via_instance))
    out = []
    seen = set()
    for s in sigs:
        params = s.pop('params')
        s['params'] = [p[0] for p in params]
        s['index'] = param_index(params, before, current)
        key = s.pop('_key')
        k = json.dumps(s, sort_keys=True) + repr(key)
        if k in seen:
            continue
        seen.add(k)
        out.append((key, s))
    out.sort(key=lambda x: x[0])
    return [dict((f, s[f]) for f in ('name', 'params', 'index', 'description',
                                     'docstring')) for _, s in out]


# ---------------------------------------------------------------------------
# Project files, references, search, names
# ---------------------------------------------------------------------------

_SKIP_DIRS = ('__pycache__', 'node_modules', 'site-packages', 'venv', 'env')


def project_files():
    root = os.path.abspath(project_root())
    out = []
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if not d.startswith('.') and
                        d not in _SKIP_DIRS)
        for f in sorted(fns):
            if f.endswith('.py'):
                out.append(os.path.join(dp, f))
    return out


def occurrences(ctx, word):
    """All (line, ccol, is_def, kind, node, scope) of identifier `word`."""
    out = []

    def add(line, col, is_def, kind='name', node=None, scope=None):
        out.append((line, col, is_def, kind, node, scope))

    def walk_args(args, outer, inner):
        for d in list(args.defaults) + [x for x in args.kw_defaults if x]:
            walk(d, outer)
        allargs = list(getattr(args, 'posonlyargs', [])) + list(args.args) + \
            ([args.vararg] if args.vararg else []) + list(args.kwonlyargs) + \
            ([args.kwarg] if args.kwarg else [])
        for a in allargs:
            if a.annotation is not None:
                walk(a.annotation, outer)
            if a.arg == word:
                add(a.lineno, char_col(ctx, a.lineno, a.col_offset), True)

    def walk(node, scope):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for d in node.decorator_list:
                walk(d, scope)
            if isinstance(node, ast.ClassDef):
                for b in node.bases:
                    walk(b, scope)
                for k in node.keywords:
                    walk(k.value, scope)
            elif node.returns is not None:
                walk(node.returns, scope)
            if node.name == word:
                l, c = def_name_pos(ctx, node)
                add(l, c, True)
            if isinstance(node, ast.ClassDef):
                inner = get_scope(node, scope, 'class')
            else:
                inner = get_scope(node, scope, 'function')
                walk_args(node.args, scope, inner)
            for st in node.body:
                walk(st, inner)
            return
        if isinstance(node, ast.Lambda):
            ls = get_scope(node, scope, 'lambda')
            walk_args(node.args, scope, ls)
            walk(node.body, ls)
            return
        if isinstance(node, COMP_NODES):
            cs = get_scope(node, scope, 'comp')
            for ch in ast.iter_child_nodes(node):
                walk(ch, cs)
            return
        if isinstance(node, ast.Name):
            if node.id == word:
                add(node.lineno, char_col(ctx, node.lineno, node.col_offset),
                    not isinstance(node.ctx, ast.Load))
            return
        if isinstance(node, ast.Attribute):
            walk(node.value, scope)
            if node.attr == word:
                c = char_col(ctx, node.end_lineno, node.end_col_offset) - len(word)
                add(node.end_lineno, c, not isinstance(node.ctx, ast.Load))
            return
        if isinstance(node, ast.Call):
            walk(node.func, scope)
            for a in node.args:
                walk(a, scope)
            for k in node.keywords:
                if k.arg == word and getattr(k, 'lineno', None):
                    add(k.lineno, char_col(ctx, k.lineno, k.col_offset), False,
                        'kwarg', node, scope)
                walk(k.value, scope)
            return
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            try:
                mod_parts, aliases = import_positions(ctx, node)
            except Exception:
                return
            if isinstance(node, ast.ImportFrom):
                for t in mod_parts:
                    if t[0] == word:
                        add(t[1], t[2], False)
            for a, info in zip(node.names, aliases):
                for i, t in enumerate(info['parts']):
                    if t[0] == word:
                        is_def = not a.asname and (
                            isinstance(node, ast.ImportFrom) or i == 0)
                        add(t[1], t[2], is_def)
                if info['as'] and info['as'][0] == word:
                    add(info['as'][1], info['as'][2], True)
            return
        if isinstance(node, ast.ExceptHandler):
            if node.type is not None:
                walk(node.type, scope)
            if node.name == word:
                m = re.compile(r'\bas\s+(%s)\b' % re.escape(word)).search(
                    src_line(ctx, node.lineno))
                if m:
                    add(node.lineno, m.start(1), True)
            for st in node.body:
                walk(st, scope)
            return
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            if word in node.names:
                l, c = find_word_after(ctx, node.lineno,
                                       char_col(ctx, node.lineno,
                                                node.col_offset) + 6, word)
                add(l, c, False)
            return
        for ch in ast.iter_child_nodes(node):
            walk(ch, scope)

    for st in ctx.tree.body:
        walk(st, ctx.scope)
    return out


def def_key(d):
    if d.get('description', '').startswith(('import ', 'from ')) or \
            d.get('type') == 'module':
        return ('#', d['full_name'])
    return (d['module_path'], d['full_name'])


def occurrence_keys(ctx, occ, word):
    line, col, is_def, kind, node, scope = occ
    keys = set()
    try:
        if kind == 'kwarg':
            for v in infer_values(node.func, scope):
                fvs = [v]
                if isinstance(v, ClassVal) and v.node is not None:
                    fvs = entries_values(attr_entries(v, '__init__'))
                for f in fvs:
                    if isinstance(f, FuncVal) and isinstance(
                            f.node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        fs = get_scope(f.node, f.scope, 'function')
                        if any(b.name == word and b.kind == 'param'
                               for b in fs.bindings):
                            keys.add((rel_path(f.scope.ctx.path),
                                      qual(fs) + '.' + word))
            return keys
        for d in navigate(ctx, ctx.lines, line, col, 'goto', True):
            keys.add(def_key(d))
    except SithError:
        pass
    except RecursionError:
        pass
    return keys


def references(ctx, lines, line, col, scope_mode):
    w = find_word(lines, line, col)
    if w is None:
        raise SithError('no name at cursor')
    word, ccol = w
    occs = occurrences(ctx, word)
    target = None
    for o in occs:
        if o[0] == line and o[1] == ccol:
            target = occurrence_keys(ctx, o, word)
            break
    if target is None:
        target = set(def_key(d) for d in navigate(ctx, lines, line, col,
                                                  'goto', True))
    if scope_mode == 'project':
        files = project_files()
        if ctx.path not in [os.path.abspath(f) for f in files]:
            files.append(ctx.path)
    else:
        files = [ctx.path]
    out = []
    seen = set()
    for f in files:
        f = os.path.abspath(f)
        c = ctx if f == ctx.path else load_local(f)
        if c is None:
            continue
        if f != ctx.path and not any(word in l for l in c.lines):
            continue
        for o in occurrences(c, word):
            if c is ctx and o[0] == line and o[1] == ccol:
                ok = True
            else:
                ks = occurrence_keys(c, o, word)
                ok = bool(ks & target) if target else (
                    not ks and c is ctx)
            if not ok:
                continue
            k = (rel_path(c.path), o[0], o[1])
            if k in seen:
                continue
            seen.add(k)
            out.append({'module_path': k[0], 'line': o[0], 'column': o[1],
                        'is_definition': bool(o[2])})
    out.sort(key=lambda r: (r['module_path'], r['line'], r['column']))
    return out


def child_scopes(scope):
    """Direct nested scopes (functions, classes, lambdas, comprehensions)."""
    out = []

    def walk(node, sc):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for x in node.decorator_list + list(node.args.defaults) + \
                    [k for k in node.args.kw_defaults if k]:
                walk(x, sc)
            out.append(get_scope(node, sc, 'function'))
            return
        if isinstance(node, ast.ClassDef):
            for x in node.decorator_list + node.bases:
                walk(x, sc)
            out.append(get_scope(node, sc, 'class'))
            return
        if isinstance(node, ast.Lambda):
            out.append(get_scope(node, sc, 'lambda'))
            return
        if isinstance(node, COMP_NODES):
            out.append(get_scope(node, sc, 'comp'))
            return
        for ch in ast.iter_child_nodes(node):
            walk(ch, sc)

    n = scope.node
    if scope.kind == 'lambda':
        roots = [n.body]
    elif scope.kind == 'comp':
        roots = list(ast.iter_child_nodes(n))
    else:
        roots = n.body
    for r in roots:
        if scope.kind == 'comp' and isinstance(r, COMP_NODES):
            pass
        walk(r, scope)
    return out


def all_scopes(scope):
    res = [scope]
    for c in child_scopes(scope):
        res.extend(all_scopes(c))
    return res


def names_cmd(ctx, every):
    scopes = all_scopes(ctx.scope) if every else [ctx.scope]
    out = []
    for s in scopes:
        for b in s.bindings:
            if b.kind == 'star':
                continue
            d = binding_def(b)
            if d is None:
                continue
            d['is_definition'] = True
            out.append(d)
    out = finish(out)
    out.sort(key=lambda d: (d['line'], d['column']))
    return out


def search_cmd(query):
    q = query.lower()
    out = []
    seen = set()

    def visit(scope):
        for b in scope.bindings:
            if b.kind not in ('def', 'class', 'assign', 'annassign'):
                continue
            if b.kind == 'class':
                visit(get_scope(b.node, scope, 'class'))
            n = b.name.lower()
            if q not in n:
                continue
            d = binding_def(b)
            if d is None:
                continue
            d.pop('docstring', None)
            k = (d['module_path'], d['line'], d['column'])
            if k in seen:
                continue
            seen.add(k)
            rank = 0 if n == q else 1 if n.startswith(q) else 2
            out.append((rank, d))

    for f in project_files():
        c = load_local(f)
        if c is None:
            continue
        try:
            visit(c.scope)
        except RecursionError:
            continue
    out.sort(key=lambda x: (x[0], x[1]['module_path'], x[1]['line'],
                            x[1]['column']))
    return [d for _, d in out]


def write_json(obj):
    data = json.dumps(obj, separators=(',', ':'), ensure_ascii=False)
    out = getattr(sys.stdout, 'buffer', None)
    if out is not None:
        out.write((data + '\n').encode('utf-8'))
        out.flush()
    else:
        sys.stdout.write(data + '\n')


# ---------------------------------------------------------------------------
# Refactoring (rename, inline, extract-variable, extract-function) and errors
# ---------------------------------------------------------------------------

import difflib
import keyword
import warnings


def valid_identifier(name):
    return bool(name) and name.isidentifier() and not keyword.iskeyword(name)


class Src(object):
    """Source text with char/byte position helpers and a strict AST."""

    def __init__(self, lines, path=None):
        self.lines = list(lines)
        self.text = '\n'.join(self.lines)
        self.path = path
        self.starts = []
        off = 0
        for l in self.lines:
            self.starts.append(off)
            off += len(l) + 1

    def parse(self):
        try:
            return ast.parse(self.text)
        except (SyntaxError, ValueError) as e:
            raise SithError('cannot refactor a file with syntax errors: %s'
                            % (getattr(e, 'msg', None) or e))

    def ccol(self, line, bcol):
        if not (1 <= line <= len(self.lines)):
            return bcol
        return len(self.lines[line - 1].encode('utf-8')[:bcol].decode(
            'utf-8', 'ignore'))

    def start(self, node):
        return (node.lineno, self.ccol(node.lineno, node.col_offset))

    def end(self, node):
        return (node.end_lineno, self.ccol(node.end_lineno,
                                           node.end_col_offset))

    def offset(self, pos):
        line, col = pos
        line = max(1, min(line, len(self.lines)))
        col = max(0, min(col, len(self.lines[line - 1])))
        return self.starts[line - 1] + col

    def get(self, a, b):
        return self.text[self.offset(a):self.offset(b)]

    def pos_of(self, off):
        lo = 0
        for i, s in enumerate(self.starts):
            if s <= off:
                lo = i
            else:
                break
        return (lo + 1, off - self.starts[lo])


def apply_edits(text, edits):
    """edits: list of (start_off, end_off, replacement)."""
    edits = sorted(edits, key=lambda e: (e[0], e[1]))
    out = []
    last = 0
    for s, e, r in edits:
        if s < last:
            raise SithError('overlapping edits')
        out.append(text[last:s])
        out.append(r)
        last = e
    out.append(text[last:])
    return ''.join(out)


def _split_keep(text):
    lines = text.split('\n')
    res = [l + '\n' for l in lines[:-1]]
    if lines[-1] != '':
        res.append(lines[-1] + '\n')
    return res


def emit_refactor(changes, renames, diff):
    """changes: {abs_path: (old_text, new_text)}; renames: [(old, new)]."""
    root = os.path.abspath(project_root())

    def rp(p):
        try:
            r = os.path.relpath(os.path.abspath(p), root)
        except ValueError:
            r = p
        return r.replace(os.sep, '/')

    def moved(p):
        p = os.path.abspath(p)
        for old, new in renames:
            old = os.path.abspath(old)
            if p == old:
                return os.path.abspath(new)
            if p.startswith(old + os.sep):
                return os.path.abspath(new) + p[len(old):]
        return p

    changed = {}
    for p in sorted(changes):
        old, new = changes[p]
        if old != new:
            changed[p] = (old, new)
    if diff:
        out = []
        for old, new in renames:
            out.append('rename from %s\nrename to %s\n' % (rp(old), rp(new)))
        for p in sorted(changed):
            old, new = changed[p]
            d = difflib.unified_diff(_split_keep(old), _split_keep(new),
                                     fromfile=rp(p), tofile=rp(moved(p)))
            out.append(''.join(d))
        text = ''.join(out)
        stream = getattr(sys.stdout, 'buffer', None)
        if stream is not None:
            stream.write(text.encode('utf-8'))
            stream.flush()
        else:
            sys.stdout.write(text)
        return 0
    write_json({'changed_files': dict((rp(moved(p)), changed[p][1])
                                      for p in sorted(changed)),
                'renames': dict((rp(o), rp(n)) for o, n in renames)})
    return 0


# -- scopes for collision checks ---------------------------------------------

def scope_chain_at(ctx, line, col):
    """Innermost scope (by sith Scope objects) containing (line, col)."""
    src = Src(ctx.lines)
    scope = ctx.scope

    def inside(node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            s = def_name_pos(ctx, node)
            s = (s[0], s[1] + len(node.name))
        else:
            s = src.start(node)
        return s < (line, col) <= src.end(node)

    def walk(node, sc):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef,
                               ast.ClassDef, ast.Lambda)) and inside(ch):
                kind = 'class' if isinstance(ch, ast.ClassDef) else (
                    'lambda' if isinstance(ch, ast.Lambda) else 'function')
                return walk(ch, get_scope(ch, sc, kind))
            if isinstance(ch, COMP_NODES) and inside(ch):
                return walk(ch, get_scope(ch, sc, 'comp'))
            if hasattr(ch, 'lineno') and isinstance(ch, ast.stmt) and \
                    src.start(ch) <= (line, col) <= src.end(ch):
                return walk(ch, sc)
            if not isinstance(ch, ast.stmt):
                r = walk(ch, sc)
                if r is not sc:
                    return r
        return sc

    try:
        return walk(ctx.tree, scope)
    except Exception:
        return scope


def visible_binding_names(sc):
    names = set()
    first = True
    while sc is not None:
        if first or sc.kind != 'class':
            try:
                names.update(b.name for b in sc.bindings)
            except Exception:
                pass
        first = False
        sc = sc.parent
    return names


# -- rename ------------------------------------------------------------------

def module_target(ctx, lines, line, col):
    """If the cursor is on a local module, return its file path."""
    try:
        defs = navigate(ctx, lines, line, col, 'goto', True)
    except SithError:
        return None
    root = os.path.abspath(project_root())
    for d in defs:
        if d.get('type') != 'module' or not d.get('module_path'):
            continue
        p = os.path.join(root, d['module_path'])
        if os.path.isfile(p) and within_root(p) and \
                os.path.splitext(p)[1] in ('.py', '.pyi'):
            return os.path.abspath(p)
    return None


def rename_cmd(ctx, lines, line, col, new_name, diff):
    if not valid_identifier(new_name):
        raise SithError('invalid identifier: %r' % new_name)
    w = find_word(lines, line, col)
    if w is None:
        raise SithError('cursor is not on a name')
    word, ccol = w
    if word in ('True', 'False', 'None'):
        raise SithError('cannot rename a keyword')
    mod_path = module_target(ctx, lines, line, col)
    refs = references(ctx, lines, line, col, 'project')
    if not any(r['module_path'] == rel_path(ctx.path) and r['line'] == line
               and r['column'] == ccol for r in refs):
        refs.append({'module_path': rel_path(ctx.path), 'line': line,
                     'column': ccol, 'is_definition': False})
    if mod_path is None:
        try:
            defs = navigate(ctx, lines, line, col, 'goto', True)
        except SithError:
            defs = []
        root = os.path.abspath(project_root())
        if defs and not any(
                d.get('module_path') and
                os.path.isfile(os.path.join(root, d['module_path'])) and
                within_root(os.path.join(root, d['module_path']))
                for d in defs):
            raise SithError('cannot rename %r: it is defined outside the '
                            'project' % word)
    if new_name == word:
        return emit_refactor({}, [], diff)
    root = os.path.abspath(project_root())
    by_file = {}
    for r in refs:
        by_file.setdefault(os.path.abspath(os.path.join(root,
                                                         r['module_path'])),
                           []).append(r)
    changes = {}
    for p, rs in by_file.items():
        c = ctx if p == ctx.path else load_local(p)
        if c is None:
            continue
        src = Src(c.lines)
        edits = []
        for r in rs:
            l, cc = r['line'], r['column']
            if src.lines[l - 1][cc:cc + len(word)] != word:
                continue
            is_attr = cc > 0 and src.lines[l - 1][:cc].rstrip().endswith('.')
            in_import = re.match(r'\s*(from|import)\b', src.lines[l - 1])
            if mod_path is None or not in_import:
                sc = scope_chain_at(c, l, cc)
                if not is_attr and new_name in visible_binding_names(sc):
                    raise SithError('name %r already exists in scope'
                                    % new_name)
                if is_attr or (r['is_definition'] and sc.kind == 'class'):
                    if sc.kind == 'class' and new_name in set(
                            b.name for b in sc.bindings):
                        raise SithError('name %r already exists in class'
                                        % new_name)
            o = src.offset((l, cc))
            edits.append((o, o + len(word), new_name))
        changes[p] = (src.text, apply_edits(src.text, edits))
    renames = []
    if mod_path is not None:
        base = os.path.basename(mod_path)
        if base in ('__init__.py', '__init__.pyi'):
            old = os.path.dirname(mod_path)
            new = os.path.join(os.path.dirname(old), new_name)
        else:
            old = mod_path
            new = os.path.join(os.path.dirname(old),
                               new_name + os.path.splitext(old)[1])
        if os.path.exists(new):
            raise SithError('cannot rename module: %s already exists'
                            % rel_path(new))
        renames.append((old, new))
    return emit_refactor(changes, renames, diff)


# -- inline ------------------------------------------------------------------

def _stmt_at_name(ctx, tree, src, line, col, word):
    """Statement defining `word` at char position (line, col)."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)) and node.name == word:
            if def_name_pos(ctx, node) == (line, col):
                return node
        elif isinstance(node, ast.stmt) and not isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if src.start(node) <= (line, col) < src.end(node):
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Name) and sub.id == word and \
                            src.start(sub) == (line, col):
                        best = node
                        # innermost statement containing the name
                        for inner in ast.walk(node):
                            if isinstance(inner, ast.stmt) and inner is not \
                                    node and src.start(inner) <= (line, col) \
                                    < src.end(inner):
                                best = inner
                        return best
                if isinstance(node, (ast.Import, ast.ImportFrom)) and \
                        node.lineno <= line <= node.end_lineno:
                    return node
    return None


def _strip_dump(tree):
    return ast.dump(tree, annotate_fields=False, include_attributes=False)


def statement_removal(src, node):
    """(start_off, end_off) to delete statement `node`."""
    s, e = src.start(node), src.end(node)
    before = src.lines[s[0] - 1][:s[1]]
    after = src.lines[e[0] - 1][e[1]:]
    if not before.strip() and (not after.strip() or
                               after.strip().startswith('#')):
        a = src.starts[s[0] - 1]
        b = src.starts[e[0]] if e[0] < len(src.lines) else len(src.text)
        return a, b
    m = re.match(r'\s*;\s*', after)
    if m:
        return src.offset(s), src.offset(e) + m.end()
    m = re.search(r';\s*$', before)
    if m:
        return src.offset((s[0], m.start())), src.offset(e)
    return src.offset(s), src.offset(e)


def inline_cmd(ctx, lines, line, col, diff):
    w = find_word(lines, line, col)
    if w is None:
        raise SithError('cursor is not on a name')
    word, ccol = w
    refs = references(ctx, lines, line, col, 'project')
    root = os.path.abspath(project_root())
    defs = [r for r in refs if r['is_definition']]
    uses = [r for r in refs if not r['is_definition']]
    if not defs:
        try:
            nd = navigate(ctx, lines, line, col, 'goto', False)
        except SithError:
            nd = []
        if any(d.get('type') in ('function', 'class') for d in nd):
            raise SithError('cannot inline a function/class definition')
        raise SithError('cannot find the definition to inline')
    def_nodes = []
    for d in defs:
        p = os.path.abspath(os.path.join(root, d['module_path']))
        c = ctx if p == ctx.path else load_local(p)
        if c is None:
            raise SithError('cannot read %s' % d['module_path'])
        src = Src(c.lines)
        tree = src.parse()
        st = _stmt_at_name(c, tree, src, d['line'], d['column'], word)
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef,
                           ast.ClassDef)):
            raise SithError('cannot inline a function/class definition')
        def_nodes.append((p, c, src, tree, st))
    if len(def_nodes) != 1:
        raise SithError('cannot inline a name with multiple definitions')
    p, c, src, tree, st = def_nodes[0]
    if isinstance(st, (ast.Import, ast.ImportFrom)):
        raise SithError('cannot inline an import')
    if not (isinstance(st, ast.Assign) and len(st.targets) == 1 and
            isinstance(st.targets[0], ast.Name) and
            st.targets[0].id == word) and not (
                isinstance(st, ast.AnnAssign) and st.value is not None and
                isinstance(st.target, ast.Name) and st.target.id == word):
        raise SithError('can only inline a simple assignment (x = <expr>)')
    if not uses:
        raise SithError('name has no references to inline')
    value = st.value
    expr = src.get(src.start(value), src.end(value))
    if isinstance(value, ast.Tuple) and not expr.startswith('('):
        expr = '(' + expr + ')'
    try:
        ast.parse('(' + expr + ')', mode='eval')
        if '\n' in expr:
            ast.parse(expr, mode='eval')
    except SyntaxError:
        expr = '(' + expr + ')'
    by_file = {}
    for u in uses:
        up = os.path.abspath(os.path.join(root, u['module_path']))
        by_file.setdefault(up, []).append(u)
    changes = {}
    files = set(by_file) | {p}
    for f in sorted(files):
        fc = ctx if f == ctx.path else (c if f == p else load_local(f))
        fsrc = src if f == p else Src(fc.lines)
        ftree = fsrc.parse()
        base_dump = None
        edits = []
        for u in by_file.get(f, []):
            l, cc = u['line'], u['column']
            if fsrc.lines[l - 1][cc:cc + len(word)] != word:
                continue
            if re.match(r'\s*(from|import)\b', fsrc.lines[l - 1]) or (
                    cc > 0 and fsrc.lines[l - 1][:cc].rstrip().endswith('.')):
                raise SithError('cannot inline a name used via import or '
                                'attribute access')
            o = fsrc.offset((l, cc))
            bare = apply_edits(fsrc.text, [(o, o + len(word), expr)])
            wrapped = apply_edits(fsrc.text,
                                  [(o, o + len(word), '(' + expr + ')')])
            rep = expr
            try:
                if _strip_dump(ast.parse(bare)) != _strip_dump(
                        ast.parse(wrapped)):
                    rep = '(' + expr + ')'
            except SyntaxError:
                rep = '(' + expr + ')'
            edits.append((o, o + len(word), rep))
        if f == p:
            a, b = statement_removal(fsrc, st)
            edits.append((a, b, ''))
        changes[f] = (fsrc.text, apply_edits(fsrc.text, edits))
    return emit_refactor(changes, [], diff)


# -- extract variable ----------------------------------------------------------

def _parents(tree):
    par = {}
    for node in ast.walk(tree):
        for ch in ast.iter_child_nodes(node):
            par[ch] = node
    return par


def _trim_selection(src, s, e):
    a, b = src.offset(s), src.offset(e)
    if b < a:
        a, b = b, a
    while a < b and src.text[a] in ' \t\r\n\\':
        a += 1
    while b > a and src.text[b - 1] in ' \t\r\n':
        b -= 1
    return a, b


def parse_until(s):
    m = re.match(r'^\s*(\d+)\s*[:,]\s*(\d+)\s*$', s or '')
    if not m:
        raise SithError('--until must be <line>:<col>')
    return int(m.group(1)), int(m.group(2))


def extract_variable_cmd(ctx, lines, line, col, until, name, diff):
    if not valid_identifier(name):
        raise SithError('invalid identifier: %r' % name)
    src = Src(lines)
    tree = src.parse()
    a, b = _trim_selection(src, (line, col), until)
    if a >= b:
        raise SithError('selection is not a complete expression')
    par = _parents(tree)
    spans = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.expr) and not isinstance(
                getattr(node, 'ctx', None), (ast.Store, ast.Del)) and \
                not isinstance(node, (ast.Starred, ast.Slice)) and \
                hasattr(node, 'end_lineno'):
            k = (src.offset(src.start(node)), src.offset(src.end(node)))
            spans.setdefault(k, node)
    node = None
    sa, sb = a, b
    while True:
        node = spans.get((sa, sb))
        if node is not None:
            break
        if src.text[sa] == '(' and src.text[sb - 1] == ')' and sb - sa > 2:
            sa += 1
            sb -= 1
            while sa < sb and src.text[sa] in ' \t\r\n':
                sa += 1
            while sb > sa and src.text[sb - 1] in ' \t\r\n':
                sb -= 1
            continue
        raise SithError('selection is not a complete expression')
    p = node
    while p is not None and not isinstance(p, ast.stmt):
        if isinstance(p, (ast.JoinedStr, ast.FormattedValue)) and p is not node:
            raise SithError('selection is not a complete expression')
        if isinstance(p, ast.keyword):
            pass
        p = par.get(p)
    stmt = p
    if stmt is None:
        raise SithError('selection is not a complete expression')
    # elif: move to the outermost if of the chain
    while isinstance(stmt, ast.If) and isinstance(par.get(stmt), ast.If) and \
            par[stmt].orelse == [stmt] and \
            src.lines[stmt.lineno - 1].lstrip().startswith('elif'):
        stmt = par[stmt]
    text = src.text[sa:sb]
    if src.text[a] == '(' and (sa, sb) != (a, b):
        text = src.text[a:b]
    rhs = text
    try:
        ast.parse('%s = %s' % (name, rhs))
    except SyntaxError:
        rhs = '(' + rhs + ')'
    sline = src.lines[stmt.lineno - 1]
    indent = sline[:len(sline) - len(sline.lstrip())]
    ins = src.starts[stmt.lineno - 1]
    edits = [(ins, ins, '%s%s = %s\n' % (indent, name, rhs)),
             (a, b, name)]
    new = apply_edits(src.text, edits)
    return emit_refactor({ctx.path: (src.text, new)}, [], diff)


# -- extract function ----------------------------------------------------------

_BODY_FIELDS = ('body', 'orelse', 'finalbody', 'handlers', 'cases')


def _stmt_span(src, st):
    s = src.start(st)
    decos = getattr(st, 'decorator_list', None)
    if decos:
        d = min(src.start(x) for x in decos)
        s = min(s, (d[0], 0))
    return s, src.end(st)


def _find_selection(src, tree, S, E):
    """Return (stmts, ancestors) for the statements selected."""
    body = tree.body
    ancestors = []
    while True:
        over = []
        for st in body:
            s, e = _stmt_span(src, st)
            if s < E and e > S:
                over.append(st)
        if not over:
            raise SithError('selection does not span complete statements')
        contained = [st for st in over
                     if _stmt_span(src, st)[0] >= S and
                     _stmt_span(src, st)[1] <= E]
        if len(contained) == len(over):
            return over, ancestors
        if len(over) != 1 or contained:
            raise SithError('selection does not span complete statements')
        st = over[0]
        found = None
        lists = []
        for f in _BODY_FIELDS:
            v = getattr(st, f, None)
            if isinstance(v, list):
                for x in v:
                    if isinstance(x, ast.stmt):
                        lists.append(v)
                        break
                    if hasattr(x, 'body'):
                        lists.append(x.body)
        for lst in lists:
            if not lst:
                continue
            a = _stmt_span(src, lst[0])[0]
            b = _stmt_span(src, lst[-1])[1]
            if a < E and b > S:
                found = lst
                break
        if found is None:
            raise SithError('selection does not span complete statements')
        ancestors.append(st)
        body = found


class _Events(object):
    """Collect name reads/writes in evaluation order."""

    def __init__(self, src):
        self.src = src
        self.events = []  # (kind, name, pos)
        self.returns = []
        self.yields = False

    def add(self, kind, node, name=None):
        self.events.append((kind, name or node.id,
                            (node.lineno, node.col_offset)))

    def stmts(self, sts):
        for s in sts:
            self.visit(s)

    def visit(self, node, bound=frozenset()):
        if node is None:
            return
        if isinstance(node, list):
            for x in node:
                self.visit(x, bound)
            return
        if isinstance(node, ast.Name):
            if node.id in bound:
                return
            if isinstance(node.ctx, ast.Load):
                self.add('r', node)
            else:
                self.add('w', node)
            return
        if isinstance(node, ast.Assign):
            self.visit(node.value, bound)
            self.visit(node.targets, bound)
            return
        if isinstance(node, ast.AugAssign):
            if isinstance(node.target, ast.Name):
                self.add('r', node.target)
                self.visit(node.value, bound)
                self.add('w', node.target)
            else:
                self.visit(node.target, bound)
                self.visit(node.value, bound)
            return
        if isinstance(node, ast.AnnAssign):
            self.visit(node.value, bound)
            self.visit(node.target, bound)
            return
        if isinstance(node, (ast.For, ast.AsyncFor)):
            self.visit(node.iter, bound)
            self.visit(node.target, bound)
            self.visit(node.body, bound)
            self.visit(node.orelse, bound)
            return
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                n = a.asname or a.name.split('.')[0]
                if n != '*':
                    self.events.append(('w', n, (node.lineno,
                                                 node.col_offset)))
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            self.visit(node.decorator_list, bound)
            if isinstance(node, ast.ClassDef):
                self.visit(node.bases, bound)
                self.visit([k.value for k in node.keywords], bound)
                inner = bound
            else:
                self.visit(list(node.args.defaults) +
                           [d for d in node.args.kw_defaults if d], bound)
                inner = bound | set(_fn_locals(node))
            self.events.append(('w', node.name, (node.lineno,
                                                 node.col_offset)))
            sub = _Events(self.src)
            sub.visit(node.body, inner)
            self.events.extend(e for e in sub.events if e[0] == 'r')
            return
        if isinstance(node, ast.Lambda):
            args = node.args
            names = [a.arg for a in list(getattr(args, 'posonlyargs', [])) +
                     list(args.args) + list(args.kwonlyargs)]
            if args.vararg:
                names.append(args.vararg.arg)
            if args.kwarg:
                names.append(args.kwarg.arg)
            self.visit(list(args.defaults) +
                       [d for d in args.kw_defaults if d], bound)
            self.visit(node.body, bound | set(names))
            return
        if isinstance(node, COMP_NODES):
            names = set()
            for g in node.generators:
                for t in ast.walk(g.target):
                    if isinstance(t, ast.Name):
                        names.add(t.id)
            for i, g in enumerate(node.generators):
                self.visit(g.iter, bound if i == 0 else bound | names)
                for x in g.ifs:
                    self.visit(x, bound | names)
            if isinstance(node, ast.DictComp):
                self.visit([node.key, node.value], bound | names)
            else:
                self.visit(node.elt, bound | names)
            return
        if isinstance(node, ast.Return):
            self.returns.append(node)
        if isinstance(node, (ast.Yield, ast.YieldFrom, ast.Await)):
            self.yields = True
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            return
        for f, v in ast.iter_fields(node):
            if isinstance(v, ast.AST) or isinstance(v, list):
                self.visit(v, bound)
        if isinstance(node, ast.ExceptHandler) and node.name:
            self.events.append(('w', node.name, (node.lineno,
                                                 node.col_offset)))


def _fn_locals(fn):
    args = fn.args
    names = [a.arg for a in list(getattr(args, 'posonlyargs', [])) +
             list(args.args) + list(args.kwonlyargs)]
    if args.vararg:
        names.append(args.vararg.arg)
    if args.kwarg:
        names.append(args.kwarg.arg)
    ev = _Events(None)
    ev.visit(fn.body)
    glob = set()
    for n in ast.walk(fn):
        if isinstance(n, (ast.Global, ast.Nonlocal)):
            glob.update(n.names)
    names.extend(e[1] for e in ev.events if e[0] == 'w')
    return [n for n in names if n not in glob]


def _module_vars(tree):
    ev = _Events(None)
    for st in tree.body:
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef,
                           ast.ClassDef, ast.Import, ast.ImportFrom)):
            continue
        sub = _Events(None)
        sub.visit(st)
        ev.events.extend(e for e in sub.events if e[0] == 'w')

    out = set(e[1] for e in ev.events)
    # names defined only by def/class/import are not variables
    return out


def _dedent_block(text_lines, n):
    out = []
    for l in text_lines:
        k = len(l) - len(l.lstrip(' \t'))
        out.append(l[min(k, n):])
    return out


def extract_function_cmd(ctx, lines, line, col, until, name, diff):
    if not valid_identifier(name):
        raise SithError('invalid identifier: %r' % name)
    src = Src(lines)
    tree = src.parse()
    S = (line, col)
    E = until
    if E < S:
        S, E = E, S
    # Normalise: a selection ending at column 0 of a line ends the line before
    stmts, ancestors = _find_selection(src, tree, S, E)
    first, last = stmts[0], stmts[-1]
    fs, _ = _stmt_span(src, first)
    _, le = _stmt_span(src, last)
    if src.get(S, fs).strip() or src.get(le, E).strip().lstrip(';').strip() \
            and not src.get(le, E).strip().startswith('#'):
        raise SithError('selection does not span complete statements')
    if src.lines[fs[0] - 1][:fs[1]].strip():
        raise SithError('selection does not span complete statements')
    rest = src.lines[le[0] - 1][le[1]:].strip()
    if rest and not rest.startswith('#'):
        raise SithError('selection does not span complete statements')
    encl = None
    encl_parent = None
    for i in range(len(ancestors) - 1, -1, -1):
        if isinstance(ancestors[i], (ast.FunctionDef, ast.AsyncFunctionDef,
                                     ast.ClassDef)):
            encl = ancestors[i]
            encl_parent = ancestors[i - 1] if i > 0 else None
            break
    if isinstance(encl, ast.ClassDef):
        raise SithError('cannot extract statements from a class body')
    ev = _Events(src)
    ev.stmts(stmts)
    if ev.yields:
        raise SithError('cannot extract code containing yield/await')
    final_return = False
    if ev.returns:
        if len(ev.returns) == 1 and ev.returns[0] is last:
            final_return = True
        else:
            raise SithError('cannot extract code containing return '
                            'statements')
    self_name = None
    if encl is not None:
        outer = set(_fn_locals(encl))
        if isinstance(encl_parent, ast.ClassDef):
            decos = [d.id if isinstance(d, ast.Name) else
                     getattr(d, 'attr', None) for d in encl.decorator_list]
            allargs = list(getattr(encl.args, 'posonlyargs', [])) + \
                list(encl.args.args)
            if 'staticmethod' not in decos and allargs:
                self_name = allargs[0].arg
    else:
        outer = _module_vars(tree)
    first_event = {}
    first_pos = {}
    for kind, n, pos in ev.events:
        first_event.setdefault(n, kind)
        cpos = (pos[0], src.ccol(pos[0], pos[1]))
        if n not in first_pos or cpos < first_pos[n]:
            first_pos[n] = cpos
    params = [n for n in first_event if first_event[n] == 'r' and n in outer
              and n != self_name]
    params.sort(key=lambda n: first_pos[n])
    written = []
    for kind, n, pos in ev.events:
        if kind == 'w' and n not in written:
            written.append(n)
    # names used after the selection
    region = encl.body if encl is not None else tree.body
    after = set()
    for st in region:
        for node in ast.walk(st):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) \
                    and src.start(node) >= le:
                after.add(node.id)
    if encl is None:
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) \
                    and src.start(node) >= le:
                after.add(node.id)
    if final_return:
        rets = []
    else:
        rets = [n for n in written if n in after]
        wpos = {}
        for kind, n, pos in ev.events:
            if kind == 'w' and n not in wpos:
                wpos[n] = (pos[0], src.ccol(pos[0], pos[1]))
        rets.sort(key=lambda n: wpos[n])
    # indentation
    sline = src.lines[fs[0] - 1]
    stmt_indent = sline[:len(sline) - len(sline.lstrip())]
    if encl is not None:
        es, _ = _stmt_span(src, encl)
        eline = src.lines[es[0] - 1]
        def_indent = eline[:len(eline) - len(eline.lstrip())]
        ins_line = es[0]
        unit = _indent_unit(src, encl, def_indent)
    else:
        def_indent = stmt_indent
        ins_line = fs[0]
        unit = '    '
    body_lines = src.lines[fs[0] - 1:le[0]]
    body_lines = _dedent_block(body_lines, len(stmt_indent))
    body_ind = def_indent + unit
    out = []
    plist = ([self_name] if self_name else []) + params
    out.append('%sdef %s(%s):' % (def_indent, name, ', '.join(plist)))
    for bl in body_lines:
        out.append(body_ind + bl if bl.strip() else '')
    if rets:
        out.append('%sreturn %s' % (body_ind, ', '.join(rets)))
    blank = 2 if not def_indent else 1
    new_def = '\n'.join(out) + '\n' + '\n' * blank
    callee = name
    if self_name:
        callee = '%s.%s' % (self_name, name)
    call = '%s(%s)' % (callee, ', '.join(params))
    if final_return:
        call_line = 'return ' + call
    elif rets:
        call_line = '%s = %s' % (', '.join(rets), call)
    else:
        call_line = call
    a = src.starts[fs[0] - 1]
    b = src.starts[le[0]] if le[0] < len(src.lines) else len(src.text)
    tail = '\n' if le[0] < len(src.lines) else ''
    edits = [(a, b, stmt_indent + call_line + tail)]
    ia = src.starts[ins_line - 1]
    if ia == a:
        edits = [(a, b, new_def + stmt_indent + call_line + tail)]
    else:
        edits.append((ia, ia, new_def))
    new = apply_edits(src.text, edits)
    return emit_refactor({ctx.path: (src.text, new)}, [], diff)


def _indent_unit(src, fn, def_indent):
    first = fn.body[0]
    l = src.lines[first.lineno - 1]
    ind = l[:len(l) - len(l.lstrip())]
    if ind.startswith(def_indent) and len(ind) > len(def_indent):
        return ind[len(def_indent):]
    return '    '


# -- errors ----------------------------------------------------------------------

def errors_cmd(path):
    if not os.path.isfile(path):
        raise SithError('file not found: %s' % path)
    try:
        with open(path, 'rb') as f:
            data = f.read()
    except OSError as e:
        raise SithError('cannot read file: %s' % e)
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError as e:
        return [{'line': 1, 'column': 0, 'until_line': 1, 'until_column': 0,
                 'message': 'file is not valid UTF-8: %s' % e}]
    if text.startswith('\ufeff'):
        text = text[1:]
    lines = text.split('\n')
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        try:
            compile(text, path, 'exec', ast.PyCF_ONLY_AST, dont_inherit=True)
            return []
        except SyntaxError as e:
            err = e
        except ValueError as e:
            return [{'line': 1, 'column': 0, 'until_line': 1,
                     'until_column': 0, 'message': str(e)}]
    line = err.lineno or 1
    line = max(1, min(line, len(lines)))
    text_line = lines[line - 1] if lines else ''
    off = err.offset or 1
    # offset may be byte-based or char-based depending on version; clamp
    col = max(0, min(off - 1, len(text_line)))
    eline = getattr(err, 'end_lineno', None) or line
    eoff = getattr(err, 'end_offset', None)
    if eoff is None or eoff <= 0:
        eline = line
        ecol = col
        if col < len(text_line):
            if is_ident_char(text_line[col]):
                while ecol < len(text_line) and is_ident_char(text_line[ecol]):
                    ecol += 1
            elif not text_line[col].isspace():
                ecol = col + 1
    else:
        eline = max(1, min(eline, len(lines)))
        ecol = max(0, min(eoff - 1, len(lines[eline - 1])))
    if (eline, ecol) < (line, col):
        eline, ecol = line, col
    msg = err.msg or 'invalid syntax'
    return [{'line': line, 'column': col, 'until_line': eline,
             'until_column': ecol, 'message': msg}]


USAGE = ('usage: sith.py complete|infer|goto|signatures|references <file> '
         '<line> <col> [--fuzzy] [--project <dir>] [--follow-imports] '
         '[--scope file|project]\n'
         '       sith.py search <query> [--project <dir>]\n'
         '       sith.py names <file> [--all-scopes] [--project <dir>]\n'
         '       sith.py rename <file> <line> <col> --new-name <name> [--diff]\n'
         '       sith.py inline <file> <line> <col> [--diff]\n'
         '       sith.py extract-variable|extract-function <file> <line> '
         '<col> --until <line>:<col> --name <name> [--diff]\n'
         '       sith.py errors <file>')

POS_CMDS = ('complete', 'infer', 'goto', 'signatures', 'references')
REFACTOR_CMDS = ('rename', 'inline', 'extract-variable', 'extract-function')


def refactor_main(cmd, args, opts, diff, project):
    global ROOT
    if len(args) != 4:
        raise SithError(USAGE)
    path = args[1]
    try:
        line = int(args[2])
        col = int(args[3])
    except ValueError:
        raise SithError('line and column must be integers')
    if cmd == 'rename':
        new_name = opts.get('--new-name')
        if new_name is None:
            raise SithError('--new-name is required')
        if not valid_identifier(new_name):
            raise SithError('invalid identifier: %r' % new_name)
    elif cmd.startswith('extract'):
        name = opts.get('--name')
        if name is None:
            raise SithError('--name is required')
        if not valid_identifier(name):
            raise SithError('invalid identifier: %r' % name)
        if '--until' not in opts:
            raise SithError('--until is required')
        until = parse_until(opts['--until'])
    lines = load_file(path)
    if line < 1 or line > len(lines):
        raise SithError('line out of range')
    if col < 0 or col > len(lines[line - 1]):
        raise SithError('column out of range')
    if project and os.path.isdir(project):
        ROOT = os.path.abspath(project)
    elif project:
        raise SithError('project directory not found: %s' % project)
    else:
        ROOT = os.path.dirname(os.path.abspath(path))
    configure()
    ctx = ModuleCtx(path, lines)
    _local_cache[ctx.path] = ctx
    if cmd == 'rename':
        return rename_cmd(ctx, lines, line, col, new_name, diff)
    if cmd == 'inline':
        return inline_cmd(ctx, lines, line, col, diff)
    if until[0] < 1 or until[0] > len(lines):
        raise SithError('--until line out of range')
    if cmd == 'extract-variable':
        return extract_variable_cmd(ctx, lines, line, col, until, name, diff)
    return extract_function_cmd(ctx, lines, line, col, until, name, diff)


DEFAULT_SETTINGS = dict(SETTINGS)
BOOL_SETTINGS = ('case_insensitive', 'dynamic_params', 'smart_sys_path',
                 'add_bracket')


def parse_bool(v):
    if isinstance(v, bool):
        return v
    t = str(v).strip().lower()
    if t == 'true':
        return True
    if t == 'false':
        return False
    raise SithError('invalid boolean value: %r' % v)


def parse_settings(items):
    out = {}
    for it in items:
        if '=' not in it:
            raise SithError('invalid setting: %r (expected key=value)' % it)
        k, v = it.split('=', 1)
        k = k.strip()
        if k not in BOOL_SETTINGS:
            raise SithError('unknown setting: %s' % k)
        out[k] = parse_bool(v)
    return out


def load_namespaces(path):
    global NAMESPACES
    try:
        with open(path, 'rb') as f:
            data = json.loads(f.read().decode('utf-8'))
    except OSError as e:
        raise SithError('cannot read namespaces file: %s' % e)
    except ValueError as e:
        raise SithError('invalid namespaces file: %s' % e)
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or \
            not all(isinstance(ns, dict) for ns in data):
        raise SithError('namespaces file must be a JSON array of objects')
    NAMESPACES = data


def set_root(project, path):
    global ROOT
    if project and os.path.isdir(project):
        ROOT = os.path.abspath(project)
    elif project:
        raise SithError('project directory not found: %s' % project)
    else:
        ROOT = os.path.dirname(os.path.abspath(path))
    configure()


def config_path(root):
    return os.path.join(root, '.sith', 'project.json')


def read_project_config(root):
    p = config_path(root)
    if not os.path.isfile(p):
        return None
    try:
        with open(p, 'rb') as f:
            data = json.loads(f.read().decode('utf-8'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def configure():
    """Load project config from ROOT and compute effective settings."""
    global PROJECT_CFG
    PROJECT_CFG = read_project_config(os.path.abspath(project_root()))
    SETTINGS.clear()
    SETTINGS.update(DEFAULT_SETTINGS)
    for k in BOOL_SETTINGS:
        if PROJECT_CFG and k in PROJECT_CFG:
            try:
                SETTINGS[k] = parse_bool(PROJECT_CFG[k])
            except SithError:
                pass
    SETTINGS.update(CLI_SETTINGS)


def context_cmd(ctx, lines, line, col):
    sc = Completer(ctx.path, lines, line, col, False)
    sc._ctx = ctx
    scope = sc.cursor_scope()
    chain = []
    s = scope
    while s is not None:
        if s.kind in ('class', 'function') and isinstance(
                s.node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            ln, c = def_name_pos(ctx, s.node)
            chain.append({'name': s.node.name, 'type': s.kind,
                          'line': ln, 'column': c})
        s = s.parent
    chain.reverse()
    return chain


# ---------------------------------------------------------------------------
# Python environments
# ---------------------------------------------------------------------------

_PROBE = ('import json, sys, platform\n'
          'print(json.dumps({"executable": sys.executable, '
          '"version": platform.python_version(), '
          '"prefix": sys.prefix, '
          '"base_prefix": getattr(sys, "base_prefix", sys.prefix), '
          '"real_prefix": getattr(sys, "real_prefix", None), '
          '"sys_path": sys.path}))\n')


def probe_python(exe):
    import subprocess
    if not exe or not os.path.isfile(exe) or not os.access(exe, os.X_OK):
        return None
    try:
        r = subprocess.run([exe, '-c', _PROBE], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                           timeout=15, cwd=os.path.dirname(os.path.abspath(exe)))
    except Exception:
        return None
    if r.returncode != 0:
        return None
    try:
        info = json.loads(r.stdout.decode('utf-8', 'replace').strip()
                          .splitlines()[-1])
    except Exception:
        return None
    if not isinstance(info, dict) or 'version' not in info:
        return None
    exe_abs = os.path.abspath(exe)
    venv = bool(info.get('real_prefix')) or \
        info.get('prefix') != info.get('base_prefix') or \
        os.path.isfile(os.path.join(os.path.dirname(os.path.dirname(exe_abs)),
                                    'pyvenv.cfg'))
    return {'executable': exe_abs, 'version': info['version'],
            'is_virtualenv': venv, 'prefix': info.get('prefix') or '',
            'sys_path': [p for p in info.get('sys_path') or []
                         if isinstance(p, str)]}


def version_key(v):
    parts = []
    for x in re.split(r'[.+-]', v):
        m = re.match(r'(\d+)', x)
        parts.append(int(m.group(1)) if m else -1)
    return parts


def sort_envs(envs):
    envs.sort(key=lambda e: e['executable'])
    envs.sort(key=lambda e: version_key(e['version']), reverse=True)
    return envs


def collect_envs(candidates, only_venv=False):
    out = []
    seen = set()
    for exe in candidates:
        if not exe:
            continue
        exe = os.path.abspath(os.path.expanduser(exe))
        if not os.path.isfile(exe):
            continue
        info = probe_python(exe)
        if info is None:
            continue
        if only_venv and not info['is_virtualenv']:
            continue
        key = (os.path.realpath(exe), os.path.realpath(info['prefix'] or exe))
        if key in seen:
            continue
        seen.add(key)
        out.append({'executable': info['executable'],
                    'version': info['version'],
                    'is_virtualenv': info['is_virtualenv']})
    return sort_envs(out)


_PY_NAME = re.compile(r'^python(\d+(\.\d+)?)?(\.exe)?$')


def system_python_candidates():
    dirs = []
    for d in os.environ.get('PATH', '').split(os.pathsep):
        if d and d not in dirs:
            dirs.append(d)
    for d in ('/usr/bin', '/usr/local/bin', '/opt/homebrew/bin',
              '/opt/local/bin', '/Library/Frameworks/Python.framework/'
              'Versions/Current/bin'):
        if d not in dirs:
            dirs.append(d)
    cands = [sys.executable]
    for d in dirs:
        try:
            entries = sorted(os.listdir(d))
        except OSError:
            continue
        for e in entries:
            if _PY_NAME.match(e):
                cands.append(os.path.join(d, e))
    return cands


def venv_python(d):
    for rel in (os.path.join('bin', 'python'),
                os.path.join('Scripts', 'python.exe'),
                os.path.join('bin', 'python3')):
        p = os.path.join(d, rel)
        if os.path.isfile(p):
            return p
    return None


def subdir_venvs(base):
    out = []
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return out
    for e in entries:
        d = os.path.join(base, e)
        if os.path.isdir(d):
            p = venv_python(d)
            if p:
                out.append(p)
    return out


def env_main(args, multi, project):
    if len(args) < 2:
        raise SithError('usage: sith.py env list|find-virtualenvs|info')
    sub = args[1]
    if sub == 'list':
        if len(args) != 2:
            raise SithError('usage: sith.py env list')
        write_json({'environments': collect_envs(system_python_candidates())})
        return 0
    if sub == 'find-virtualenvs':
        if len(args) != 2:
            raise SithError('usage: sith.py env find-virtualenvs [--path <dir>]')
        cands = []
        for p in multi.get('--path', []):
            if not os.path.isdir(p):
                raise SithError('directory not found: %s' % p)
            cands.extend(subdir_venvs(p))
        cands.extend(subdir_venvs(os.path.expanduser('~/.virtualenvs')))
        bases = [os.getcwd()]
        if project:
            bases.append(project)
        for b in bases:
            for n in ('.venv', 'venv'):
                p = venv_python(os.path.join(b, n))
                if p:
                    cands.append(p)
        write_json({'environments': collect_envs(cands, only_venv=True)})
        return 0
    if sub == 'info':
        if len(args) > 3:
            raise SithError('usage: sith.py env info [<executable>]')
        import shutil
        exe = args[2] if len(args) == 3 else 'python3'
        if len(args) == 2 and project and os.path.isdir(project):
            cfg = read_project_config(os.path.abspath(project)) or {}
            ep = cfg.get('environment_path')
            if isinstance(ep, str) and ep:
                exe = os.path.join(os.path.abspath(project),
                                   os.path.expanduser(ep))
        path = exe
        if not os.path.isfile(path):
            path = shutil.which(exe)
        if not path:
            raise SithError('python executable not found: %s' % exe)
        info = probe_python(path)
        if info is None:
            raise SithError('not a valid python executable: %s' % exe)
        write_json(info)
        return 0
    raise SithError('unknown env command: %s' % sub)


def split_paths(vals):
    out = []
    for v in vals:
        out.extend(x for x in v.split(',') if x)
    return out


def project_main(args, multi):
    if len(args) < 2 or args[1] != 'init' or len(args) > 3:
        raise SithError('usage: sith.py project init [<dir>] '
                        '[--environment <exe>] [--sys-path <p>,...] '
                        '[--added-sys-path <p>,...]')
    d = args[2] if len(args) == 3 else os.getcwd()
    if os.path.exists(d) and not os.path.isdir(d):
        raise SithError('not a directory: %s' % d)
    d = os.path.abspath(d)
    cfg = {'environment_path': '', 'sys_path': [], 'added_sys_path': [],
           'smart_sys_path': True}
    existing = None
    p = config_path(d)
    if os.path.isfile(p):
        try:
            with open(p, 'rb') as f:
                existing = json.loads(f.read().decode('utf-8'))
        except (OSError, ValueError):
            existing = None
    if isinstance(existing, dict):
        cfg.update(existing)
    if '--environment' in multi:
        cfg['environment_path'] = multi['--environment'][-1]
    if '--sys-path' in multi:
        cfg['sys_path'] = split_paths(multi['--sys-path'])
    if '--added-sys-path' in multi:
        cfg['added_sys_path'] = split_paths(multi['--added-sys-path'])
    if 'smart_sys_path' in CLI_SETTINGS:
        cfg['smart_sys_path'] = CLI_SETTINGS['smart_sys_path']
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w') as f:
            json.dump(cfg, f, indent=2)
            f.write('\n')
    except OSError as e:
        raise SithError('cannot write project config: %s' % e)
    write_json(cfg)
    return 0


def load_file(path):
    if not os.path.isfile(path):
        raise SithError('file not found: %s' % path)
    try:
        return read_lines(path, True)
    except UnicodeDecodeError:
        raise SithError('file is not valid UTF-8: %s' % path)
    except OSError as e:
        raise SithError('cannot read file: %s' % e)


def main(argv):
    global ROOT
    args = []
    fuzzy = False
    follow = False
    every = False
    project = None
    scope_mode = 'file'
    diff = False
    opts = {}
    multi = {}
    interpreter = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ('--namespaces', '--setting', '--environment', '--sys-path',
                 '--added-sys-path', '--path'):
            if i + 1 >= len(argv):
                raise SithError('missing value for %s' % a)
            multi.setdefault(a, []).append(argv[i + 1])
            i += 2
            continue
        if '=' in a and a.split('=', 1)[0] in (
                '--namespaces', '--setting', '--environment', '--sys-path',
                '--added-sys-path', '--path'):
            k, v = a.split('=', 1)
            multi.setdefault(k, []).append(v)
            i += 1
            continue
        if a == '--interpreter':
            interpreter = True
            i += 1
            continue
        if a in ('--new-name', '--name', '--until'):
            if i + 1 >= len(argv):
                raise SithError('missing value for %s' % a)
            opts[a] = argv[i + 1]
            i += 2
            continue
        if a.split('=', 1)[0] in ('--new-name', '--name', '--until') and \
                '=' in a:
            k, v = a.split('=', 1)
            opts[k] = v
            i += 1
            continue
        if a == '--diff':
            diff = True
        elif a == '--fuzzy':
            fuzzy = True
        elif a == '--follow-imports':
            follow = True
        elif a == '--all-scopes':
            every = True
        elif a in ('--project', '--scope'):
            if i + 1 >= len(argv):
                raise SithError(USAGE)
            if a == '--project':
                project = argv[i + 1]
            else:
                scope_mode = argv[i + 1]
            i += 1
        elif a.startswith('--project='):
            project = a.split('=', 1)[1]
        elif a.startswith('--scope='):
            scope_mode = a.split('=', 1)[1]
        else:
            args.append(a)
        i += 1
    if not args:
        raise SithError(USAGE)
    cmd = args[0]
    if scope_mode not in ('file', 'project'):
        raise SithError('invalid scope: %s' % scope_mode)
    CLI_SETTINGS.clear()
    CLI_SETTINGS.update(parse_settings(multi.get('--setting', [])))
    SETTINGS.update(DEFAULT_SETTINGS)
    SETTINGS.update(CLI_SETTINGS)
    if '--namespaces' in multi:
        if not interpreter:
            raise SithError('--namespaces requires --interpreter')
        load_namespaces(multi['--namespaces'][-1])
    if cmd == 'env':
        return env_main(args, multi, project)
    if cmd == 'project':
        return project_main(args, multi)
    if cmd == 'context':
        if len(args) != 4:
            raise SithError(USAGE)
        path = args[1]
        try:
            line = int(args[2])
            col = int(args[3])
        except ValueError:
            raise SithError('line and column must be integers')
        lines = load_file(path)
        if line < 1 or line > len(lines):
            raise SithError('line out of range')
        if col < 0 or col > len(lines[line - 1]):
            raise SithError('column out of range')
        set_root(project, path)
        ctx = ModuleCtx(path, lines, line)
        _local_cache[ctx.path] = ctx
        write_json({'context': context_cmd(ctx, lines, line, col)})
        return 0
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
    if cmd == 'search':
        if len(args) != 2:
            raise SithError(USAGE)
        if project and os.path.isdir(project):
            ROOT = os.path.abspath(project)
        elif project:
            raise SithError('project directory not found: %s' % project)
        else:
            ROOT = os.path.abspath(os.getcwd())
        configure()
        write_json({'results': search_cmd(args[1])})
        return 0
    if cmd == 'names':
        if len(args) != 2:
            raise SithError(USAGE)
        path = args[1]
        lines = load_file(path)
        if project and os.path.isdir(project):
            ROOT = os.path.abspath(project)
        else:
            ROOT = os.path.dirname(os.path.abspath(path))
        configure()
        ctx = ModuleCtx(path, lines)
        _local_cache[ctx.path] = ctx
        write_json({'names': names_cmd(ctx, every)})
        return 0
    if cmd == 'errors':
        if len(args) != 2:
            raise SithError(USAGE)
        write_json({'errors': errors_cmd(args[1])})
        return 0
    if cmd in REFACTOR_CMDS:
        return refactor_main(cmd, args, opts, diff, project)
    if len(args) != 4 or cmd not in POS_CMDS:
        raise SithError(USAGE)
    path = args[1]
    try:
        line = int(args[2])
        col = int(args[3])
    except ValueError:
        raise SithError('line and column must be integers')
    lines = load_file(path)
    if line < 1 or line > len(lines):
        raise SithError('line out of range')
    if col < 0 or col > len(lines[line - 1]):
        raise SithError('column out of range')
    if project and os.path.isdir(project):
        ROOT = os.path.abspath(project)
    else:
        ROOT = os.path.dirname(os.path.abspath(path))
    configure()
    if cmd == 'complete':
        comps = Completer(path, lines, line, col, fuzzy).run()
        write_json({'completions': comps})
        return 0
    ctx = ModuleCtx(path, lines, line)
    _local_cache[ctx.path] = ctx
    if cmd == 'signatures':
        write_json({'signatures': signatures(ctx, lines, line, col)})
        return 0
    if cmd == 'references':
        write_json({'references': references(ctx, lines, line, col,
                                             scope_mode)})
        return 0
    defs = navigate(ctx, lines, line, col, cmd, follow)
    write_json({'definitions': defs})
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except SithError as exc:
        sys.stderr.write('error: %s\n' % exc)
        sys.exit(1)
