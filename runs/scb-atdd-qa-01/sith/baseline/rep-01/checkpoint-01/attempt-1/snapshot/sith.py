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
                lines[idx] = _indent_of(lines[idx]) + 'pass'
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
            lines[j] = _indent_of(lines[j]) + 'pass'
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
            l2[cursor_line - 1] = _indent_of(cl) + 'pass'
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

    def add(self, name, line, kind, node, **data):
        self.bindings.setdefault(name, []).append(
            Binding(name, line, kind, node, self, **data))


FUNC_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


class ModuleCtx(object):
    def __init__(self, path, tree, lines):
        self.path = path
        self.dir = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
        self.is_package = bool(path) and os.path.basename(path) == '__init__.py'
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
            scope.add(n.target.id, n.lineno, 'assign', n, value=n.value)


def _add_target(scope, target, line, kind, node, value=None):
    if isinstance(target, ast.Name):
        scope.add(target.id, line, kind, node, value=value)
    elif isinstance(target, (ast.Tuple, ast.List)):
        vals = None
        if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(target.elts) \
                and not any(isinstance(e, ast.Starred) for e in target.elts):
            vals = value.elts
        for i, elt in enumerate(target.elts):
            _add_target(scope, elt, line, kind, node, vals[i] if vals else None)
    elif isinstance(target, ast.Starred):
        _add_target(scope, target.value, line, kind, node, None)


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
        fs.add(arg.arg, 0, 'param', st, index=i, annotation=arg.annotation, default=d)
    if a.vararg:
        fs.add(a.vararg.arg, 0, 'param', st, index=-1, annotation=None, default=None,
               star='tuple')
    for i, arg in enumerate(a.kwonlyargs):
        d = a.kw_defaults[i] if i < len(a.kw_defaults) else None
        fs.add(arg.arg, 0, 'param', st, index=-1, annotation=arg.annotation, default=d)
    if a.kwarg:
        fs.add(a.kwarg.arg, 0, 'param', st, index=-1, annotation=None, default=None,
               star='dict')
    _collect(st.body, fs)
    return fs


def _collect(stmts, scope):
    for st in stmts:
        line = getattr(st, 'lineno', 0)
        if isinstance(st, FUNC_NODES):
            scope.add(st.name, line, 'def', st)
            _make_function_scope(st, scope)
        elif isinstance(st, ast.ClassDef):
            scope.add(st.name, line, 'class', st)
            cs = Scope(st, scope, scope.ctx, 'class')
            scope.ctx.scopes[st] = cs
            _collect(st.body, cs)
        elif isinstance(st, ast.Import):
            for al in st.names:
                if al.asname:
                    scope.add(al.asname, line, 'import', st, modname=al.name, full=True)
                else:
                    scope.add(al.name.split('.')[0], line, 'import', st,
                              modname=al.name.split('.')[0], fullname=al.name)
        elif isinstance(st, ast.ImportFrom):
            for al in st.names:
                if al.name == '*':
                    scope.stars.append((line, st))
                else:
                    scope.add(al.asname or al.name, line, 'importfrom', st,
                              module=st.module, attr=al.name, level=st.level or 0)
        elif isinstance(st, ast.Assign):
            _collect_walrus(st.value, scope)
            for t in st.targets:
                _add_target(scope, t, line, 'assign', st, st.value)
        elif isinstance(st, ast.AnnAssign):
            _collect_walrus(st.value, scope)
            if isinstance(st.target, ast.Name):
                scope.add(st.target.id, line, 'annassign', st, value=st.value,
                          annotation=st.annotation)
        elif isinstance(st, ast.AugAssign):
            if isinstance(st.target, ast.Name) and st.target.id not in scope.bindings:
                scope.add(st.target.id, line, 'assign', st, value=None)
        elif isinstance(st, (ast.For, ast.AsyncFor)):
            _collect_walrus(st.iter, scope)
            _add_target(scope, st.target, line, 'for', st, None)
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
                    _add_target(scope, item.optional_vars, line, 'with', st, None)
            _collect(st.body, scope)
        elif isinstance(st, ast.Try) or type(st).__name__ == 'TryStar':
            _collect(st.body, scope)
            for h in st.handlers:
                if h.name:
                    scope.add(h.name, h.lineno, 'except', h, type=h.type)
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
    __slots__ = ('kind', 'obj', 'node', 'scope', 'ctx', 'cls', 'sample', 'has_sample', 'name')

    def __init__(self, kind, obj=None, node=None, scope=None, ctx=None, cls=None,
                 sample=None, has_sample=False, name=None):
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


class Src(object):
    """A lazily evaluated source of a name: a binding or a value thunk."""
    __slots__ = ('binding', 'thunk')

    def __init__(self, binding=None, thunk=None):
        self.binding = binding
        self.thunk = thunk


@contextlib.contextmanager
def _silenced():
    out, err = sys.stdout, sys.stderr
    sys.stdout = io.StringIO()
    sys.stderr = io.StringIO()
    try:
        yield
    finally:
        sys.stdout, sys.stderr = out, err


class Engine(object):
    def __init__(self):
        self.ctx_cache = {}
        self.in_progress = set()
        self.depth = 0
        self.attr_cache = {}
        self.listing = set()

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
        try:
            with _silenced():
                mod = importlib.import_module(dotted)
        except BaseException:
            return None
        return Val('module', obj=mod)

    def resolve_module(self, dotted, ctx):
        if not dotted:
            return None
        base = ctx.dir if ctx else os.getcwd()
        v = self.resolve_local(base, dotted)
        if v is not None:
            return v
        return self.import_real(dotted)

    def resolve_from_module(self, module, level, ctx):
        if level:
            base = ctx.dir if ctx else os.getcwd()
            for _ in range(level - 1):
                base = os.path.dirname(base)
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
                attrs = self.list_attrs(mv, public_only=True)
            finally:
                self.listing.discard(key)
            for n, src in attrs.items():
                res[n] = (line, src)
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

    # -- sources ----------------------------------------------------------
    def infer_src(self, src):
        if src is None:
            return None
        if src.binding is not None:
            return self.infer_binding(src.binding)
        try:
            return src.thunk()
        except Exception:
            return None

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
            return None
        self.in_progress.add(key)
        self.depth += 1
        try:
            return self._infer_binding(b)
        except RecursionError:
            return None
        finally:
            self.depth -= 1
            self.in_progress.discard(key)

    def _infer_binding(self, b):
        k = b.kind
        scope = b.scope
        ctx = scope.ctx
        if k == 'def':
            return Val('function', node=b.node, scope=ctx.scopes.get(b.node))
        if k == 'class':
            return Val('class', node=b.node, scope=ctx.scopes.get(b.node))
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
                return Val('module', name=modname)
            return v
        if k == 'importfrom':
            mv = self.resolve_from_module(b.data['module'], b.data['level'], ctx)
            if mv is None:
                return None
            return self.get_attr(mv, b.data['attr'])
        if k == 'assign':
            val = b.data.get('value')
            if val is None:
                return None
            return self.infer(val, scope, b.line)
        if k == 'annassign':
            v = None
            if b.data.get('value') is not None:
                v = self.infer(b.data['value'], scope, b.line)
            if v is None and b.data.get('annotation') is not None:
                v = self.infer_annotation(b.data['annotation'], scope, b.line)
            return v
        if k == 'except':
            t = b.data.get('type')
            if t is None:
                return None
            if isinstance(t, ast.Tuple) and t.elts:
                t = t.elts[0]
            return instance_of(self.infer(t, scope, b.line))
        if k == 'param':
            return self.infer_param(b)
        return None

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
        if b.data.get('annotation') is not None:
            v = self.infer_annotation(b.data['annotation'], outer, fn.lineno)
            if v is not None:
                return v
        d = b.data.get('default')
        if d is not None and not (isinstance(d, ast.Constant) and d.value is None):
            return self.infer(d, outer, fn.lineno)
        return None

    def infer_annotation(self, ann, scope, line):
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value, mode='eval').body
            except SyntaxError:
                return None
        if isinstance(ann, ast.Subscript):
            ann = ann.value
        v = self.infer(ann, scope, line)
        if v is not None and v.kind == 'class':
            return instance_of(v)
        return None

    def infer(self, node, scope, line):
        if self.depth > MAX_DEPTH:
            return None
        self.depth += 1
        try:
            return self._infer(node, scope, line)
        except RecursionError:
            return None
        finally:
            self.depth -= 1

    def _builtin_instance(self, typ):
        return Val('instance', cls=Val('class', obj=typ))

    def _infer(self, node, scope, line):
        if isinstance(node, ast.Constant):
            return from_obj(node.value)
        if isinstance(node, ast.JoinedStr):
            return self._builtin_instance(str)
        if isinstance(node, (ast.List, ast.ListComp)):
            return self._builtin_instance(list)
        if isinstance(node, (ast.Dict, ast.DictComp)):
            return self._builtin_instance(dict)
        if isinstance(node, (ast.Set, ast.SetComp)):
            return self._builtin_instance(set)
        if isinstance(node, ast.Tuple):
            return self._builtin_instance(tuple)
        if isinstance(node, ast.Name):
            return self.infer_src(self.lookup(node.id, scope, line))
        if isinstance(node, ast.Attribute):
            base = self.infer(node.value, scope, line)
            if base is None:
                return None
            return self.get_attr(base, node.attr)
        if isinstance(node, ast.Call):
            f = self.infer(node.func, scope, line)
            if f is None:
                return None
            if f.kind == 'class':
                if f.obj is type and len(node.args) == 1:
                    v = self.infer(node.args[0], scope, line)
                    if v is not None and v.kind == 'instance':
                        return v.cls
                    return None
                return instance_of(f)
            if f.kind == 'function' and f.node is not None:
                return self.infer_return(f)
            return None
        if isinstance(node, ast.Lambda):
            return Val('function', node=node, scope=scope)
        if isinstance(node, ast.BinOp):
            left = self.infer(node.left, scope, line)
            right = self.infer(node.right, scope, line)
            if left is not None and right is not None and left.kind == 'instance' \
                    and right.kind == 'instance' and left.cls.obj in (int, bool) \
                    and right.cls.obj in (float, complex):
                return right
            if left is not None and left.kind == 'instance' and left.cls.obj is bool \
                    and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult)):
                return self._builtin_instance(int)
            if left is not None and left.kind == 'instance' and left.cls.obj is int \
                    and isinstance(node.op, ast.Div):
                return self._builtin_instance(float)
            if left is not None and left.kind == 'instance':
                return Val('instance', cls=left.cls)
            return None
        if isinstance(node, ast.BoolOp):
            return self.infer(node.values[0], scope, line)
        if isinstance(node, ast.IfExp):
            return self.infer(node.body, scope, line)
        if isinstance(node, ast.Compare):
            return self._builtin_instance(bool)
        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not):
                return self._builtin_instance(bool)
            v = self.infer(node.operand, scope, line)
            if v is not None and v.kind == 'instance':
                return Val('instance', cls=v.cls)
            return None
        if isinstance(node, ast.NamedExpr):
            return self.infer(node.value, scope, line)
        if isinstance(node, ast.GeneratorExp):
            return None
        return None

    def infer_return(self, fval):
        fn = fval.node
        if isinstance(fn, ast.Lambda):
            return self.infer(fn.body, fval.scope, fn.lineno)
        fscope = fval.scope
        if fscope is None:
            return None
        if isinstance(fn, ast.AsyncFunctionDef):
            return None
        if fn.returns is not None:
            v = self.infer_annotation(fn.returns, fscope.parent, fn.lineno)
            if v is not None:
                return v
        for r in self._returns(fn.body):
            v = self.infer(r.value, fscope, r.lineno)
            if v is not None:
                return v
        return None

    def _returns(self, stmts):
        stack = list(reversed(stmts))
        while stack:
            n = stack.pop()
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(n, ast.Return) and n.value is not None:
                yield n
                continue
            if isinstance(n, ast.stmt) or isinstance(n, (ast.excepthandler,)) \
                    or type(n).__name__ == 'match_case':
                for child in reversed(list(ast.iter_child_nodes(n))):
                    if isinstance(child, (ast.stmt, ast.excepthandler)) or \
                            type(child).__name__ == 'match_case':
                        stack.append(child)

    # -- attributes -------------------------------------------------------
    def get_attr(self, v, name):
        attrs = self.list_attrs(v, public_only=False)
        src = attrs.get(name)
        if src is not None:
            return self.infer_src(src)
        if v.kind == 'module' and v.obj is not None:
            sub = self.import_real('%s.%s' % (v.obj.__name__, name))
            return sub
        return None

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
        init = None
        for st in cls.node.body:
            if isinstance(st, FUNC_NODES) and st.name == '__init__':
                init = st
        if init is not None:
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
                        if value is None:
                            value = None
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
                            if t.attr in res and isinstance(st, ast.AugAssign):
                                continue
                            ann = st.annotation if isinstance(st, ast.AnnAssign) else None
                            b = Binding(t.attr, st.lineno, 'annassign', st, fscope,
                                        value=val, annotation=ann)
                            if t.attr not in res:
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


def complete(path, line, col, fuzzy):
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

    tree = parse_tolerant(lines, line)
    ctx = ModuleCtx(os.path.abspath(path), tree, lines)
    engine = Engine()
    engine.ctx_cache[ctx.path] = ctx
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
            val = engine.infer(expr, inner, line)
        except RecursionError:
            val = None
        if val is None:
            return []
        public_only = val.kind == 'module'
        attrs = engine.list_attrs(val, public_only=public_only)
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


def _item(name, prefix, typ, desc):
    return {'name': name, 'complete': name[len(prefix):], 'type': typ, 'description': desc}


def main(argv):
    args = list(argv)
    fuzzy = False
    if '--fuzzy' in args:
        fuzzy = True
        args = [a for a in args if a != '--fuzzy']
    if len(args) != 4 or args[0] != 'complete':
        sys.stderr.write('usage: python sith.py complete <file> <line> <col> [--fuzzy]\n')
        return 1
    try:
        line = int(args[2])
        col = int(args[3])
    except ValueError:
        sys.stderr.write('error: line and column must be integers\n')
        return 1
    try:
        res = complete(args[1], line, col, fuzzy)
    except UsageError as e:
        sys.stderr.write('error: %s\n' % e)
        return 1
    real_stdout = sys.stdout
    real_stdout.write(json.dumps({'completions': res}, separators=(',', ':')) + '\n')
    real_stdout.flush()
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
