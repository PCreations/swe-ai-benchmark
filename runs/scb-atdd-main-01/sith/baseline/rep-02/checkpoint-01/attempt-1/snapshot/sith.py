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

class Value(object):
    pass


class ModuleVal(Value):
    def __init__(self, name, obj=None, analysis=None, path=None):
        self.name = name
        self.obj = obj
        self.analysis = analysis
        self.path = path  # directory for packages


class ClassVal(Value):
    def __init__(self, node, analysis):
        self.node = node
        self.analysis = analysis


class InstanceVal(Value):
    def __init__(self, cls):
        self.cls = cls


class FuncVal(Value):
    def __init__(self, node, analysis):
        self.node = node
        self.analysis = analysis


class BClass(Value):
    def __init__(self, t):
        self.t = t


class BInst(Value):
    def __init__(self, t):
        self.t = t


class BFunc(Value):
    def __init__(self, obj):
        self.obj = obj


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
    if v is None:
        return 'statement', 'statement'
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
    __slots__ = ('name', 'line', 'kind', 'data')

    def __init__(self, name, line, kind, data=None):
        self.name = name
        self.line = line
        self.kind = kind
        self.data = data


class Scope(object):
    def __init__(self, node, parent, kind):
        self.node = node
        self.parent = parent
        self.kind = kind
        self.bindings = []
        self.children = []

    def find(self, name, limit):
        best = None
        for b in self.bindings:
            if b.name != name:
                continue
            if limit is not None and b.line > limit:
                continue
            best = b
        return best


COMPOUND = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With,
            ast.AsyncWith, ast.Try)


class Analysis(object):
    def __init__(self, path, text, cursor_line=None, project=None):
        self.path = path
        self.dir = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
        self.text = text
        self.lines = text.split('\n')
        self.project = project
        self.tree = parse_tolerant(text, cursor_line)
        self.scopes = {}
        self.module_scope = self._build_scope(self.tree, None, 'module')

    # -- building --------------------------------------------------------
    def _build_scope(self, node, parent, kind):
        scope = Scope(node, parent, kind)
        self.scopes[node] = scope
        if parent is not None:
            parent.children.append(scope)
        if kind == 'function':
            self._bind_params(node, scope)
        self._collect(node.body, scope)
        return scope

    def _bind_params(self, node, scope):
        a = node.args
        line = node.lineno
        pos = list(getattr(a, 'posonlyargs', [])) + list(a.args)
        idx = 0
        for arg in pos:
            scope.bindings.append(Binding(arg.arg, line, 'param', (node, arg, idx, 'pos')))
            idx += 1
        if a.vararg:
            scope.bindings.append(Binding(a.vararg.arg, line, 'param', (node, a.vararg, -1, 'var')))
        for arg in a.kwonlyargs:
            scope.bindings.append(Binding(arg.arg, line, 'param', (node, arg, -1, 'kwonly')))
        if a.kwarg:
            scope.bindings.append(Binding(a.kwarg.arg, line, 'param', (node, a.kwarg, -1, 'kw')))

    def _bind_target(self, t, value, scope, line):
        if isinstance(t, ast.Name):
            scope.bindings.append(Binding(t.id, line, 'assign', (value, None)))
        elif isinstance(t, (ast.Tuple, ast.List)):
            vals = None
            if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(t.elts) \
                    and not any(isinstance(e, ast.Starred) for e in t.elts + value.elts):
                vals = value.elts
            for i, e in enumerate(t.elts):
                self._bind_target(e, vals[i] if vals else None, scope, line)
        elif isinstance(t, ast.Starred):
            if isinstance(t.value, ast.Name):
                scope.bindings.append(Binding(t.value.id, line, 'assign', (ast.List(elts=[], ctx=ast.Load()), None)))
            else:
                self._bind_target(t.value, None, scope, line)

    def _walrus(self, node, scope):
        for sub in ast.walk(node):
            if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                scope.bindings.append(Binding(sub.target.id, sub.lineno, 'assign', (sub.value, None)))

    def _collect(self, stmts, scope):
        for s in stmts:
            line = getattr(s, 'lineno', 0)
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scope.bindings.append(Binding(s.name, line, 'def', s))
                self._build_scope(s, scope, 'function')
            elif isinstance(s, ast.ClassDef):
                scope.bindings.append(Binding(s.name, line, 'class', s))
                self._build_scope(s, scope, 'class')
            elif isinstance(s, ast.Import):
                for al in s.names:
                    if al.asname:
                        scope.bindings.append(Binding(al.asname, line, 'import', al.name))
                    else:
                        first = al.name.split('.')[0]
                        scope.bindings.append(Binding(first, line, 'import', first))
            elif isinstance(s, ast.ImportFrom):
                for al in s.names:
                    if al.name == '*':
                        scope.bindings.append(Binding('*', line, 'star', (s.module, s.level)))
                    else:
                        scope.bindings.append(Binding(al.asname or al.name, line, 'importfrom',
                                                      (s.module, al.name, s.level)))
            elif isinstance(s, ast.Assign):
                self._walrus(s.value, scope)
                for t in s.targets:
                    self._bind_target(t, s.value, scope, line)
            elif isinstance(s, ast.AnnAssign):
                if s.value is not None:
                    self._walrus(s.value, scope)
                if isinstance(s.target, ast.Name):
                    scope.bindings.append(Binding(s.target.id, line, 'assign', (s.value, s.annotation)))
            elif isinstance(s, (ast.For, ast.AsyncFor)):
                self._walrus(s.iter, scope)
                self._bind_stmt_target(s.target, scope, line)
                self._collect(s.body, scope)
                self._collect(s.orelse, scope)
            elif isinstance(s, (ast.While, ast.If)):
                self._walrus(s.test, scope)
                self._collect(s.body, scope)
                self._collect(s.orelse, scope)
            elif isinstance(s, (ast.With, ast.AsyncWith)):
                for item in s.items:
                    self._walrus(item.context_expr, scope)
                    if item.optional_vars is not None:
                        self._bind_stmt_target(item.optional_vars, scope, line)
                self._collect(s.body, scope)
            elif isinstance(s, ast.Try):
                self._collect(s.body, scope)
                for h in s.handlers:
                    if h.name:
                        scope.bindings.append(Binding(h.name, h.lineno, 'stmt'))
                    self._collect(h.body, scope)
                self._collect(s.orelse, scope)
                self._collect(s.finalbody, scope)
            elif isinstance(s, (ast.Expr, ast.Return, ast.AugAssign)):
                if getattr(s, 'value', None) is not None:
                    self._walrus(s.value, scope)
            else:
                # Generic handling (e.g. match statements on newer Pythons)
                for field in ('body', 'orelse', 'finalbody'):
                    sub = getattr(s, field, None)
                    if isinstance(sub, list) and sub and isinstance(sub[0], ast.stmt):
                        self._collect(sub, scope)
                cases = getattr(s, 'cases', None)
                if isinstance(cases, list):
                    for c in cases:
                        for sub in ast.walk(c.pattern):
                            nm = getattr(sub, 'name', None)
                            if isinstance(nm, str):
                                scope.bindings.append(Binding(nm, getattr(c.pattern, 'lineno', line), 'stmt'))
                        self._collect(c.body, scope)
                handlers = getattr(s, 'handlers', None)
                if isinstance(handlers, list):
                    for h in handlers:
                        if getattr(h, 'name', None):
                            scope.bindings.append(Binding(h.name, h.lineno, 'stmt'))
                        self._collect(h.body, scope)

    def _bind_stmt_target(self, t, scope, line):
        if isinstance(t, ast.Name):
            scope.bindings.append(Binding(t.id, line, 'stmt'))
        elif isinstance(t, (ast.Tuple, ast.List)):
            for e in t.elts:
                self._bind_stmt_target(e, scope, line)
        elif isinstance(t, ast.Starred):
            self._bind_stmt_target(t.value, scope, line)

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

    # -- inference -------------------------------------------------------
    def lookup(self, name, scope, line, depth=0):
        if depth > 30:
            return None
        s = scope
        first = True
        while s is not None:
            if s.kind == 'class' and not first:
                s = s.parent
                continue
            limit = line if line is not None else None
            b = self._find_with_star(s, name, limit)
            if b is None and not first and line is not None:
                b = self._find_with_star(s, name, None)
            if b is not None:
                return self.binding_value(b, s, depth + 1)
            first = False
            s = s.parent
        if hasattr(builtins, name):
            return classify(getattr(builtins, name))
        return None

    def _find_with_star(self, scope, name, limit):
        best = None
        for b in scope.bindings:
            if limit is not None and b.line > limit:
                continue
            if b.name == name:
                best = b
            elif b.kind == 'star':
                mod = self.project.resolve_module(b.data[0], b.data[1], self.dir)
                if mod is not None and name in self.project.star_names(mod):
                    best = Binding(name, b.line, 'starname', mod)
        return best

    def binding_value(self, b, scope, depth=0):
        if depth > 30:
            return None
        k = b.kind
        try:
            if k == 'def':
                return FuncVal(b.data, self)
            if k == 'class':
                return ClassVal(b.data, self)
            if k == 'import':
                return self.project.resolve_module(b.data, 0, self.dir) or \
                    ModuleVal(b.data)
            if k == 'importfrom':
                modname, attr, level = b.data
                mod = self.project.resolve_module(modname, level, self.dir)
                if mod is None:
                    return None
                return self.project.get_attr(mod, attr, depth + 1)
            if k == 'starname':
                return self.project.get_attr(b.data, b.name, depth + 1)
            if k == 'assign':
                value, ann = b.data
                v = None
                if value is not None:
                    v = self.infer(value, scope, b.line, depth + 1)
                if v is None and ann is not None:
                    v = self._instance_of(self.infer(ann, scope, b.line, depth + 1))
                return v
            if k == 'param':
                return self._param_value(b, scope, depth + 1)
        except RecursionError:
            return None
        return None

    def _instance_of(self, v):
        if isinstance(v, ClassVal):
            return InstanceVal(v)
        if isinstance(v, BClass):
            return BInst(v.t)
        return None

    def _param_value(self, b, scope, depth):
        func, arg, idx, kind = b.data
        if kind == 'var':
            return BInst(tuple)
        if kind == 'kw':
            return BInst(dict)
        if idx == 0 and scope.parent is not None and scope.parent.kind == 'class':
            decos = [d.id if isinstance(d, ast.Name) else getattr(d, 'attr', None)
                     for d in func.decorator_list]
            if 'staticmethod' not in decos:
                cls = ClassVal(scope.parent.node, self)
                if 'classmethod' in decos:
                    return cls
                return InstanceVal(cls)
        if arg.annotation is not None:
            v = self._instance_of(self.infer(arg.annotation, scope.parent, func.lineno, depth))
            if v is not None:
                return v
        # default values
        a = func.args
        pos = list(getattr(a, 'posonlyargs', [])) + list(a.args)
        if arg in pos:
            i = pos.index(arg)
            off = len(pos) - len(a.defaults)
            if i >= off:
                d = a.defaults[i - off]
                if not (isinstance(d, ast.Constant) and d.value is None):
                    return self.infer(d, scope.parent, func.lineno, depth)
        elif arg in a.kwonlyargs:
            d = a.kw_defaults[a.kwonlyargs.index(arg)]
            if d is not None and not (isinstance(d, ast.Constant) and d.value is None):
                return self.infer(d, scope.parent, func.lineno, depth)
        return None

    def infer(self, e, scope, line, depth=0):
        if depth > 30 or e is None:
            return None
        if isinstance(e, ast.Constant):
            if e.value is Ellipsis:
                return BInst(type(Ellipsis))
            return BInst(type(e.value))
        if isinstance(e, ast.JoinedStr):
            return BInst(str)
        if isinstance(e, (ast.List, ast.ListComp)):
            return BInst(list)
        if isinstance(e, (ast.Dict, ast.DictComp)):
            return BInst(dict)
        if isinstance(e, (ast.Set, ast.SetComp)):
            return BInst(set)
        if isinstance(e, ast.Tuple):
            return BInst(tuple)
        if isinstance(e, ast.GeneratorExp):
            return BInst(types.GeneratorType)
        if isinstance(e, ast.Lambda):
            return BFunc(lambda: None)
        if isinstance(e, ast.Compare):
            return BInst(bool)
        if isinstance(e, ast.Name):
            return self.lookup(e.id, scope, line, depth + 1)
        if isinstance(e, ast.NamedExpr):
            return self.infer(e.value, scope, line, depth + 1)
        if isinstance(e, ast.Attribute):
            base = self.infer(e.value, scope, line, depth + 1)
            if base is None:
                return None
            return self.project.get_attr(base, e.attr, depth + 1)
        if isinstance(e, ast.Call):
            f = self.infer(e.func, scope, line, depth + 1)
            return self.call_result(f, depth + 1)
        if isinstance(e, ast.UnaryOp):
            if isinstance(e.op, ast.Not):
                return BInst(bool)
            return self.infer(e.operand, scope, line, depth + 1)
        if isinstance(e, ast.BinOp):
            l = self.infer(e.left, scope, line, depth + 1)
            r = self.infer(e.right, scope, line, depth + 1)
            if isinstance(l, BInst) and isinstance(r, BInst):
                if l.t is r.t and l.t in (int, float, complex, str, bytes, list, tuple, set):
                    if l.t is int and isinstance(e.op, ast.Div):
                        return BInst(float)
                    return l
                nums = (bool, int, float, complex)
                if l.t in nums and r.t in nums:
                    order = {bool: 0, int: 1, float: 2, complex: 3}
                    t = l.t if order[l.t] >= order[r.t] else r.t
                    if t is bool:
                        t = int
                    return BInst(t)
                if l.t in (str, bytes) and isinstance(e.op, ast.Mod):
                    return l
                if l.t in (str, list, tuple, bytes) and r.t in (int, bool) and isinstance(e.op, ast.Mult):
                    return l
            return None
        if isinstance(e, ast.IfExp):
            return self.infer(e.body, scope, line, depth + 1)
        if isinstance(e, ast.BoolOp):
            return self.infer(e.values[-1], scope, line, depth + 1)
        if isinstance(e, ast.Subscript):
            base = self.infer(e.value, scope, line, depth + 1)
            sl = e.slice
            if isinstance(base, BInst) and base.t in (str, bytes, list, tuple) and \
                    isinstance(sl, ast.Slice):
                return base
            if isinstance(base, BInst) and base.t in (str, bytes) and not isinstance(sl, ast.Slice):
                return BInst(str) if base.t is str else BInst(int)
            return None
        return None

    def call_result(self, f, depth):
        if f is None or depth > 30:
            return None
        if isinstance(f, ClassVal):
            return InstanceVal(f)
        if isinstance(f, BClass):
            if f.t is type:
                return None
            return BInst(f.t)
        if isinstance(f, FuncVal):
            node = f.node
            an = f.analysis
            fscope = an.scopes.get(node)
            if fscope is None:
                return None
            if node.returns is not None:
                v = an._instance_of(an.infer(node.returns, fscope.parent, node.lineno, depth + 1))
                if v is not None:
                    return v
            for sub in _walk_no_nested(node):
                if isinstance(sub, ast.Return) and sub.value is not None:
                    v = an.infer(sub.value, fscope, sub.lineno, depth + 1)
                    if v is not None:
                        return v
            return None
        return None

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
                bv = an.infer(base, parent, cls.node.lineno, 1)
            except RecursionError:
                bv = None
            if isinstance(bv, ClassVal):
                for c in self.class_mro(bv, seen):
                    out.append(c)
        return out


def _walk_no_nested(node):
    stack = list(node.body)
    while stack:
        n = stack.pop(0)
        yield n
        for child in ast.iter_child_nodes(n):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            stack.append(child)


# ---------------------------------------------------------------------------
# Project: module resolution and attribute access
# ---------------------------------------------------------------------------

class Project(object):
    def __init__(self):
        self.analyses = {}
        self.real_cache = {}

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
            elif os.path.isdir(pkg) and i != len(parts) - 1:
                mod = ModuleVal('.'.join(parts[:i + 1]), path=pkg)
                d = pkg
            else:
                return None
        return mod

    def _real_module(self, name):
        if name in self.real_cache:
            return self.real_cache[name]
        mod = None
        try:
            with contextlib.redirect_stdout(sys.stderr):
                obj = importlib.import_module(name)
            mod = ModuleVal(name, obj=obj)
        except BaseException:
            mod = None
        self.real_cache[name] = mod
        return mod

    def resolve_module(self, name, level, from_dir):
        if level:
            d = from_dir
            for _ in range(level - 1):
                d = os.path.dirname(d)
            if not name:
                return ModuleVal(os.path.basename(d), path=d,
                                 analysis=self.analysis_for(os.path.join(d, '__init__.py'))
                                 if os.path.isfile(os.path.join(d, '__init__.py')) else None)
            return self._local_module(name, d)
        if not name:
            return None
        local = self._local_module(name, from_dir)
        if local is not None:
            return local
        return self._real_module(name)

    def _submodule(self, mod, attr):
        if mod.path:
            m = self._local_module(attr, mod.path)
            if m is not None:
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
        return list(names)

    def star_names(self, mod):
        key = ('star', id(mod.obj) if mod.obj is not None else
               (mod.analysis.path if mod.analysis else mod.path))
        cache = getattr(self, '_star_cache', None)
        if cache is None:
            cache = self._star_cache = {}
        if key in cache:
            return cache[key]
        cache[key] = set()
        result = None
        if mod.obj is not None:
            al = getattr(mod.obj, '__all__', None)
            if isinstance(al, (list, tuple)):
                result = set(n for n in al if isinstance(n, str))
        elif mod.analysis is not None:
            for s in mod.analysis.tree.body:
                if isinstance(s, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id == '__all__' for t in s.targets):
                    if isinstance(s.value, (ast.List, ast.Tuple)):
                        result = set(e.value for e in s.value.elts
                                     if isinstance(e, ast.Constant) and isinstance(e.value, str))
        if result is None:
            result = set(n for n in self.module_names(mod) if not n.startswith('_'))
        cache[key] = result
        return result

    def get_attr(self, v, name, depth=0):
        if depth > 30 or v is None:
            return None
        try:
            if isinstance(v, ModuleVal):
                if v.obj is not None:
                    try:
                        with contextlib.redirect_stdout(sys.stderr):
                            return classify(getattr(v.obj, name))
                    except Exception:
                        return self._submodule(v, name)
                if v.analysis is not None:
                    an = v.analysis
                    b = an._find_with_star(an.module_scope, name, None)
                    if b is not None:
                        return an.binding_value(b, an.module_scope, depth + 1)
                return self._submodule(v, name)
            if isinstance(v, ClassVal):
                m = self.class_members(v, False)
                if name in m:
                    return m[name]()
                return None
            if isinstance(v, InstanceVal):
                m = self.class_members(v.cls, True)
                if name in m:
                    return m[name]()
                return None
            if isinstance(v, BInst):
                target = _SAMPLES.get(v.t, v.t)
                return classify(getattr(target, name))
            if isinstance(v, BClass):
                return classify(getattr(v.t, name))
            if isinstance(v, BFunc):
                return classify(getattr(v.obj, name))
        except RecursionError:
            return None
        except Exception:
            return None
        return None

    def class_members(self, cls, instance):
        """Ordered dict name -> thunk returning Value."""
        out = {}
        an0 = cls.analysis
        for c in an0.class_mro(cls):
            an = c.analysis
            scope = an.scopes.get(c.node)
            if scope is None:
                continue
            if instance:
                init = None
                for b in scope.bindings:
                    if b.kind == 'def' and b.name == '__init__':
                        init = b.data
                if init is not None:
                    iscope = an.scopes.get(init)
                    params = list(getattr(init.args, 'posonlyargs', [])) + list(init.args.args)
                    if params and iscope is not None:
                        selfname = params[0].arg
                        for sub in _walk_no_nested(init):
                            targets = []
                            val = None
                            if isinstance(sub, ast.Assign):
                                targets = sub.targets
                                val = sub.value
                            elif isinstance(sub, (ast.AnnAssign, ast.AugAssign)):
                                targets = [sub.target]
                                val = sub.value if isinstance(sub, ast.AnnAssign) else None
                            flat = []
                            for t in targets:
                                if isinstance(t, (ast.Tuple, ast.List)):
                                    flat.extend(t.elts)
                                    val_use = None
                                else:
                                    flat.append(t)
                            for t in flat:
                                if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                                        and t.value.id == selfname and t.attr not in out:
                                    vv = val if len(flat) == len(targets) else None
                                    out[t.attr] = (lambda an=an, vv=vv, iscope=iscope, ln=sub.lineno:
                                                   an.infer(vv, iscope, ln, 1) if vv is not None else None)
            last = {}
            for b in scope.bindings:
                if b.kind == 'star':
                    continue
                last[b.name] = b
            for n, b in last.items():
                if n not in out:
                    out[n] = (lambda an=an, b=b, scope=scope: an.binding_value(b, scope, 1))
        return out

    def list_attrs(self, v):
        """Return dict name -> thunk returning Value."""
        out = {}
        if isinstance(v, ModuleVal):
            for n in self.module_names(v):
                if not n.startswith('_'):
                    out[n] = (lambda n=n: self.get_attr(v, n))
            return out
        if isinstance(v, ClassVal):
            return self.class_members(v, False)
        if isinstance(v, InstanceVal):
            return self.class_members(v.cls, True)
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
        return out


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


FROM_IMPORT_RE = re.compile(r'^\s*from\s+(\.*)([\w.]*)\s+import\s+\(?[\w\s,]*$')


def cursor_context(line_text, col):
    before = line_text[:col]
    i = col
    while i > 0 and _is_ident_char(before[i - 1]):
        i -= 1
    prefix = before[i:]
    if prefix and prefix[0].isdigit():
        return ('none', prefix, None)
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


def complete(path, text, line, col, fuzzy):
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

    project = Project()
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
            v = an.infer(expr, scope, line)
        except RecursionError:
            v = None
        if v is None:
            return []
        for n, th in project.list_attrs(v).items():
            if matches(n, prefix, fuzzy):
                entries[n] = (lambda n=n, th=th: describe(n, _safe(th)), False)
    elif kind == 'fromimport':
        modname, level = extra
        mod = project.resolve_module(modname, level, an.dir)
        if mod is None:
            return []
        for n, th in project.list_attrs(mod).items():
            if matches(n, prefix, fuzzy):
                entries[n] = (lambda n=n, th=th: describe(n, _safe(th)), False)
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

    names = sorted(entries, key=lambda n: (group_of(n, entries[n][1]), n.lower(), n))
    result = []
    for n in names:
        th, is_kw = entries[n]
        try:
            typ, desc = th()
        except Exception:
            typ, desc = 'statement', 'statement'
        result.append({
            'name': n,
            'complete': n[len(prefix):],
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
    if b.kind == 'stmt':
        return 'statement', 'statement'
    if b.kind == 'import':
        return 'module', 'module %s' % n
    try:
        v = an.binding_value(b, scope)
    except Exception:
        v = None
    return describe(n, v)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

USAGE = 'usage: python sith.py complete <file> <line> <col> [--fuzzy]'


def main(argv):
    args = list(argv)
    fuzzy = False
    if '--fuzzy' in args:
        fuzzy = True
        args = [a for a in args if a != '--fuzzy']
    if len(args) != 4 or args[0] != 'complete':
        raise SithError(USAGE)
    _, path, line_s, col_s = args
    try:
        line = int(line_s)
        col = int(col_s)
    except ValueError:
        raise SithError('line and col must be integers')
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
    text = text.replace('\r\n', '\n')
    comps = complete(path, text, line, col, fuzzy)
    sys.stdout.write(json.dumps({'completions': comps}, separators=(',', ':')) + '\n')
    sys.stdout.flush()
    return 0


if __name__ == '__main__':
    sys.setrecursionlimit(5000)
    try:
        sys.exit(main(sys.argv[1:]))
    except SithError as e:
        sys.stderr.write('error: %s\n' % e)
        sys.exit(1)
