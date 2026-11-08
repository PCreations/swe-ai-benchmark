"""sith - a small static Python code intelligence tool.

Subcommands:
    complete <file> <line> <col> [--fuzzy] [--project <dir>]
    infer    <file> <line> <col> [--project <dir>]
    goto     <file> <line> <col> [--follow-imports] [--project <dir>]
    signatures <file> <line> <col> [--project <dir>]
    references <file> <line> <col> [--scope file|project] [--project <dir>]
    search   <query> [--project <dir>]
    names    <file> [--all-scopes] [--project <dir>]
    rename   <file> <line> <col> --new-name <name> [--diff] [--project <dir>]
    inline   <file> <line> <col> [--diff] [--project <dir>]
    extract-variable <file> <line> <col> --until <l>:<c> --name <name> [--diff]
    extract-function <file> <line> <col> --until <l>:<c> --name <name> [--diff]
    errors   <file>
    context  <file> <line> <col> [--project <dir>]
    env list | env find-virtualenvs [--path <dir>] | env info [<executable>]
    project init [<dir>] [--environment <exe>] [--sys-path <p,...>] [--added-sys-path <p,...>]

complete/infer/goto/signatures accept --interpreter [--namespaces <file>];
every command accepts repeated --setting key=value.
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
import tokenize
import types

KEYWORDS = sorted(keyword.kwlist, key=str.lower)
KEYWORD_SET = set(keyword.kwlist)
NoneType = type(None)

PROJECT_ROOT = None
_LINES = {}  # absolute path -> list of source lines


class UsageError(Exception):
    pass


def rel_module_path(path):
    if not path:
        return ""
    root = PROJECT_ROOT or os.path.dirname(path)
    try:
        rel = os.path.relpath(path, root)
    except ValueError:
        rel = path
    return rel.replace(os.sep, "/")


def module_name_for(path):
    if not path:
        return ""
    rel = rel_module_path(path)
    if rel.startswith("../") or rel == "..":
        rel = os.path.basename(path)
    if rel.endswith(".pyi"):
        rel = rel[:-4]
    elif rel.endswith(".py"):
        rel = rel[:-3]
    parts = [p for p in rel.split("/") if p and p != "."]
    if len(parts) > 1 and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def read_lines(path):
    if path in _LINES:
        return _LINES[path]
    try:
        with open(path, encoding="utf-8") as f:
            src = f.read()
    except (OSError, UnicodeDecodeError):
        src = ""
    if src.startswith("﻿"):
        src = src[1:]
    lines = [l[:-1] if l.endswith("\r") else l for l in src.split("\n")]
    _LINES[path] = lines
    return lines


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

class Value:
    pass


class RuntimeObj(Value):
    """A real Python object obtained by importing/introspection."""

    def __init__(self, obj):
        self.obj = obj


class AstModule(Value):
    def __init__(self, path, name, modname=None):
        self.path = path
        self.name = name
        self.modname = modname
        self._scope = None
        self.tree = None

    @property
    def scope(self):
        if self._scope is None:
            lines = read_lines(self.path)
            self.tree = tolerant_parse(lines)
            self._scope = Scope("module", self.tree, None, os.path.dirname(self.path),
                                path=self.path, modname=self.modname)
        return self._scope


class AstClass(Value):
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope  # scope in which the class is defined
        self._body = None

    @property
    def name(self):
        return self.node.name

    @property
    def body_scope(self):
        if self._body is None:
            self._body = Scope("class", self.node, self.scope, self.scope.base_dir)
        return self._body


class AstFunction(Value):
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope

    @property
    def name(self):
        return self.node.name


class Instance(Value):
    def __init__(self, cls):
        self.cls = cls  # RuntimeObj(type) or AstClass


def builtin_instance(t):
    return Instance(RuntimeObj(t))


def _vkey(v):
    if isinstance(v, Instance):
        return ("i",) + _vkey(v.cls)
    if isinstance(v, AstClass):
        return ("c", id(v.node))
    if isinstance(v, AstFunction):
        return ("f", id(v.node))
    if isinstance(v, AstModule):
        return ("m", v.path)
    if isinstance(v, RuntimeObj):
        return ("r", id(v.obj))
    return ("o", id(v))


def dedupe(values):
    out, seen = [], set()
    for v in values:
        if v is None:
            continue
        k = _vkey(v)
        if k in seen:
            continue
        seen.add(k)
        out.append(v)
    return out


def describe_value(name, value):
    if value is None:
        return "statement", "statement"
    if isinstance(value, (AstModule,)):
        return "module", "module " + name
    if isinstance(value, AstClass):
        return "class", "class " + name
    if isinstance(value, AstFunction):
        return "function", "def %s(...)" % name
    if isinstance(value, Instance):
        cls = value.cls
        if isinstance(cls, AstClass):
            return "instance", "instance of " + cls.name
        return "instance", "instance of " + getattr(cls.obj, "__name__", "object")
    if isinstance(value, RuntimeObj):
        obj = value.obj
        if inspect.ismodule(obj):
            return "module", "module " + name
        if inspect.isclass(obj):
            return "class", "class " + name
        if inspect.isroutine(obj) or isinstance(obj, (types.MethodType,)):
            return "function", "def %s(...)" % name
        return "instance", "instance of " + type(obj).__name__
    return "statement", "statement"


def runtime_to_value(obj):
    if inspect.isclass(obj) or inspect.ismodule(obj) or inspect.isroutine(obj):
        return RuntimeObj(obj)
    return Instance(RuntimeObj(type(obj)))


# ---------------------------------------------------------------------------
# Bindings & scopes
# ---------------------------------------------------------------------------

_IN_PROGRESS = set()


class Binding:
    def __init__(self, kind, scope, node=None, extra=None, name=None,
                 name_node=None, stmt=None, full_name=None):
        self.kind = kind
        self.scope = scope
        self.node = node
        self.extra = extra
        self.name = name
        self.name_node = name_node
        self.stmt = stmt
        self.full_name = full_name
        self._resolved = False
        self._values = []

    def values(self):
        if self._resolved:
            return self._values
        key = id(self)
        if key in _IN_PROGRESS:
            return []
        _IN_PROGRESS.add(key)
        try:
            v = dedupe(self._compute())
        except Exception:
            v = []
        finally:
            _IN_PROGRESS.discard(key)
        self._values = v
        self._resolved = True
        return v

    def value(self):
        vs = self.values()
        return vs[0] if vs else None

    def _compute(self):
        k = self.kind
        if k == "def":
            return [AstFunction(self.node, self.scope)]
        if k == "class":
            return [AstClass(self.node, self.scope)]
        if k == "import":
            dotted, asname = self.extra
            target = dotted if asname else dotted.split(".")[0]
            m = resolve_module(target, 0, self.scope.base_dir)
            return [m] if m is not None else []
        if k == "from":
            module, level, name = self.extra
            mod = resolve_module(module or "", level, self.scope.base_dir)
            if mod is None:
                return []
            v = get_attr_all(mod, name)
            if not v:
                sub = (module + "." + name) if module else name
                m = resolve_module(sub, level, self.scope.base_dir)
                v = [m] if m is not None else []
            return v
        if k == "assign":
            return infer_all(self.node, self.scope)
        if k == "annot":
            return annotation_instances(self.node, self.scope)
        if k == "exc":
            return [Instance(c) for c in class_values(self.node, self.scope)]
        if k == "value":
            return [self.extra] if self.extra is not None else []
        if k == "param":
            return self._param_values()
        if k == "union":
            out = []
            for b in self.extra:
                out.extend(b.values())
            return out
        if k == "narrow":
            inner, fn = self.extra
            vals = []
            for b in inner:
                vals.extend(b.values())
            return fn(dedupe(vals))
        return []

    def _param_values(self):
        info = self.extra or {}
        star = info.get("star")
        if star == "*":
            return [builtin_instance(tuple)]
        if star == "**":
            return [builtin_instance(dict)]
        scope = self.scope
        fn = scope.node
        if info.get("index") == 0 and scope.parent is not None \
                and scope.parent.kind == "class":
            decos = {_deco_name(d) for d in fn.decorator_list}
            if "staticmethod" not in decos:
                cls_scope = scope.parent
                cls = AstClass(cls_scope.node, cls_scope.parent)
                if "classmethod" in decos:
                    return [cls]
                return [Instance(cls)]
        arg = self.name_node
        outer = scope.parent
        out = []
        if outer is not None and arg is not None:
            sa = stub_param_annotation(fn, outer, arg.arg)
            if sa is not None:
                return annotation_instances(sa[0], sa[1])
        if arg is not None and arg.annotation is not None and outer is not None:
            out.extend(annotation_instances(arg.annotation, outer))
            return out
        default = info.get("default")
        if default is not None and outer is not None:
            out.extend(infer_all(default, outer))
        if arg is not None:
            out.extend(call_site_values(scope, arg.arg, info.get("index")))
        return out

    def describe(self, name):
        if self.kind == "param":
            return "param", "param " + name
        if self.kind == "def":
            return "function", "def %s(...)" % name
        if self.kind == "class":
            return "class", "class " + name
        if self.kind == "import":
            return "module", "module " + name
        if self.kind == "union" and self.extra:
            return self.extra[-1].describe(name)
        if self.kind == "stmt":
            return "statement", "statement"
        return describe_value(name, self.value())


_CALLSITE_PROGRESS = set()


def call_site_values(fscope, arg_name, index):
    """Infer a parameter's values from call sites in the same file."""
    if not SETTINGS["dynamic_params"]:
        return []
    fn = fscope.node
    key = (id(fn), arg_name)
    if key in _CALLSITE_PROGRESS:
        return []
    root = fscope
    while root.parent is not None:
        root = root.parent
    tree = root.node
    if not isinstance(tree, ast.Module):
        return []
    _CALLSITE_PROGRESS.add(key)
    out = []
    try:
        is_method = fscope.parent is not None and fscope.parent.kind == "class" and \
            "staticmethod" not in {_deco_name(d) for d in fn.decorator_list}
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call):
                continue
            f = call.func
            if not ((isinstance(f, ast.Name) and f.id == fn.name)
                    or (isinstance(f, ast.Attribute) and f.attr == fn.name)):
                continue
            cscope = find_scope(tree, call.lineno, root.base_dir, root.path)
            if not any(isinstance(v, AstFunction) and v.node is fn
                       for v in infer_all(f, cscope)):
                continue
            for kw in call.keywords:
                if kw.arg == arg_name:
                    out.extend(infer_all(kw.value, cscope))
            if index is not None:
                pi = index - (1 if is_method and isinstance(f, ast.Attribute) else 0)
                args = call.args
                if 0 <= pi < len(args) and not any(isinstance(a, ast.Starred)
                                                   for a in args[:pi + 1]):
                    out.extend(infer_all(args[pi], cscope))
    except Exception:
        pass
    finally:
        _CALLSITE_PROGRESS.discard(key)
    return out


def _deco_name(d):
    if isinstance(d, ast.Call):
        d = d.func
    if isinstance(d, ast.Name):
        return d.id
    if isinstance(d, ast.Attribute):
        return d.attr
    return None


def _pos_start(n):
    return (n.lineno, n.col_offset)


def _pos_end(n):
    return (getattr(n, "end_lineno", None) or n.lineno, getattr(n, "end_col_offset", None) or 0)


def _terminates(block):
    return bool(block) and isinstance(block[-1], (ast.Return, ast.Raise, ast.Continue, ast.Break))


def _merge(a, b):
    out = {}
    for name in list(a.keys()) + [k for k in b.keys() if k not in a]:
        la = a.get(name, [])
        lb = b.get(name, [])
        merged = list(la)
        for x in lb:
            if not any(x is y for y in merged):
                merged.append(x)
        out[name] = merged
    return out


class Scope:
    def __init__(self, kind, node, parent, base_dir, path=None, modname=None):
        self.modname = modname
        self.kind = kind
        self.node = node
        self.parent = parent
        self.base_dir = base_dir
        self.path = path if path is not None else (parent.path if parent is not None else None)
        self._flow_cache = {}
        self._in_flow = set()
        self._by_node = {}
        self._bindings = None

    @property
    def qualname(self):
        if self.parent is None:
            if self.modname is not None:
                return self.modname
            return module_name_for(self.path)
        return self.parent.qualname + "." + self.node.name

    # -- public API ---------------------------------------------------------

    @property
    def bindings(self):
        if self._bindings is None:
            out = {}
            for name, lst in self.flow_state(None).items():
                if not lst:
                    continue
                if len(lst) == 1:
                    out[name] = lst[0]
                else:
                    out[name] = Binding("union", self, extra=list(lst), name=name)
            self._bindings = out
        return self._bindings

    def binding_for_node(self, node):
        self.flow_state(None)
        return self._by_node.get(id(node))

    def flow_state(self, pos=None):
        if pos in self._flow_cache:
            return self._flow_cache[pos]
        if pos in self._in_flow:
            return {}
        self._in_flow.add(pos)
        state = {}
        try:
            if self.kind == "function":
                self._bind_params(state)
            self._flow(self.node.body, state, pos)
        except Exception:
            pass
        finally:
            self._in_flow.discard(pos)
        self._flow_cache[pos] = state
        return state

    # -- binding construction --------------------------------------------------

    def _mk(self, kind, name, name_node, **kw):
        key = id(name_node) if name_node is not None else None
        if key is not None:
            b = self._by_node.get(key)
            if b is not None and b.kind == kind:
                return b
        b = Binding(kind, self, name=name, name_node=name_node, **kw)
        if key is not None:
            self._by_node[key] = b
        return b

    def _bind_params(self, state):
        a = self.node.args
        positional = a.posonlyargs + a.args
        defaults = [None] * (len(positional) - len(a.defaults)) + list(a.defaults)
        for i, (arg, d) in enumerate(zip(positional, defaults)):
            state[arg.arg] = [self._mk("param", arg.arg, arg,
                                       extra={"index": i, "default": d})]
        for arg, d in zip(a.kwonlyargs, a.kw_defaults):
            state[arg.arg] = [self._mk("param", arg.arg, arg, extra={"default": d})]
        if a.vararg:
            state[a.vararg.arg] = [self._mk("param", a.vararg.arg, a.vararg,
                                            extra={"star": "*"})]
        if a.kwarg:
            state[a.kwarg.arg] = [self._mk("param", a.kwarg.arg, a.kwarg,
                                           extra={"star": "**"})]

    def _bind_target(self, t, value, state, stmt):
        if isinstance(t, ast.Name):
            kind = "assign" if value is not None else "stmt"
            state[t.id] = [self._mk(kind, t.id, t, node=value, stmt=stmt)]
        elif isinstance(t, (ast.Tuple, ast.List)):
            if (isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(t.elts)
                    and not any(isinstance(e, ast.Starred) for e in t.elts)):
                for te, ve in zip(t.elts, value.elts):
                    self._bind_target(te, ve, state, stmt)
            else:
                for te in t.elts:
                    self._bind_target(te, None, state, stmt)
        elif isinstance(t, ast.Starred):
            self._bind_target(t.value, None, state, stmt)

    def _walrus(self, expr, state):
        if expr is None:
            return
        for n in ast.walk(expr):
            if isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name):
                state[n.target.id] = [self._mk("assign", n.target.id, n.target,
                                               node=n.value, stmt=n)]

    def _star_import(self, module, level, state):
        mod = resolve_module(module or "", level, self.base_dir)
        if mod is None:
            return
        for name, ref in star_names(mod).items():
            if isinstance(ref, Binding):
                state[name] = [ref]
            else:
                state[name] = [Binding("value", self, extra=ref, name=name)]

    # -- flow analysis -----------------------------------------------------------

    def _flow(self, stmts, state, pos):
        for st in stmts:
            if pos is None:
                self._apply(st, state)
                continue
            if pos >= _pos_end(st):
                self._apply(st, state)
                continue
            if pos >= _pos_start(st):
                self._enter(st, state, pos)
            return True
        return False

    def _flow_full(self, stmts, state):
        self._flow(stmts, state, None)

    def _branch(self, stmts, state):
        s = dict(state)
        self._flow_full(stmts, s)
        return s

    def _replace(self, state, new):
        state.clear()
        state.update(new)

    def _apply(self, st, state):
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
            state[st.name] = [self._mk("def", st.name, st, node=st, stmt=st)]
        elif isinstance(st, ast.ClassDef):
            state[st.name] = [self._mk("class", st.name, st, node=st, stmt=st)]
        elif isinstance(st, ast.Assign):
            self._walrus(st.value, state)
            for t in st.targets:
                self._bind_target(t, st.value, state, st)
        elif isinstance(st, ast.AnnAssign):
            if isinstance(st.target, ast.Name):
                if st.value is not None:
                    self._bind_target(st.target, st.value, state, st)
                else:
                    state[st.target.id] = [self._mk("annot", st.target.id, st.target,
                                                    node=st.annotation, stmt=st)]
        elif isinstance(st, ast.AugAssign):
            if isinstance(st.target, ast.Name) and not state.get(st.target.id):
                state[st.target.id] = [self._mk("stmt", st.target.id, st.target, stmt=st)]
        elif isinstance(st, (ast.For, ast.AsyncFor)):
            s = dict(state)
            self._bind_target(st.target, None, s, st)
            self._flow_full(st.body, s)
            merged = _merge(state, s)
            self._flow_full(st.orelse, merged)
            self._replace(state, merged)
        elif isinstance(st, ast.While):
            self._walrus(st.test, state)
            s = self._branch(st.body, state)
            merged = _merge(state, s)
            self._flow_full(st.orelse, merged)
            self._replace(state, merged)
        elif isinstance(st, ast.If):
            self._walrus(st.test, state)
            s1 = dict(state)
            self._narrow(st.test, True, s1)
            self._flow_full(st.body, s1)
            s2 = dict(state)
            self._narrow(st.test, False, s2)
            self._flow_full(st.orelse, s2)
            t1, t2 = _terminates(st.body), _terminates(st.orelse)
            if t1 and not t2:
                new = s2
            elif t2 and not t1:
                new = s1
            else:
                new = _merge(s1, s2)
            if not (t1 and not t2):
                # Undo narrowing-only changes in the merged result where possible.
                pass
            self._replace(state, new)
        elif isinstance(st, (ast.With, ast.AsyncWith)):
            for item in st.items:
                if item.optional_vars is not None:
                    self._bind_target(item.optional_vars, None, state, st)
            self._flow_full(st.body, state)
        elif isinstance(st, (ast.Try, getattr(ast, "TryStar", ast.Try))):
            before = dict(state)
            self._flow_full(st.body, state)
            merged = _merge(before, state)
            results = [dict(state)]
            for h in st.handlers:
                s = dict(merged)
                self._bind_handler(h, s)
                self._flow_full(h.body, s)
                if not _terminates(h.body):
                    results.append(s)
            self._flow_full(st.orelse, results[0])
            new = results[0]
            for r in results[1:]:
                new = _merge(new, r)
            self._flow_full(st.finalbody, new)
            self._replace(state, new)
        elif isinstance(st, ast.Match):
            results = []
            for case in st.cases:
                s = dict(state)
                self._bind_pattern(case.pattern, s)
                self._flow_full(case.body, s)
                results.append(s)
            new = dict(state)
            for r in results:
                new = _merge(new, r)
            self._replace(state, new)
        elif isinstance(st, ast.Import):
            for alias in st.names:
                bound = alias.asname or alias.name.split(".")[0]
                state[bound] = [self._mk("import", bound, alias,
                                         extra=(alias.name, alias.asname), stmt=st)]
        elif isinstance(st, ast.ImportFrom):
            for alias in st.names:
                if alias.name == "*":
                    self._star_import(st.module, st.level, state)
                else:
                    bound = alias.asname or alias.name
                    state[bound] = [self._mk("from", bound, alias,
                                             extra=(st.module, st.level, alias.name), stmt=st)]
        elif isinstance(st, (ast.Expr, ast.Return)):
            self._walrus(st.value, state)

    def _bind_handler(self, h, state):
        if h.name:
            if h.type is not None:
                state[h.name] = [self._mk("exc", h.name, h, node=h.type, stmt=h)]
            else:
                state[h.name] = [self._mk("stmt", h.name, h, stmt=h)]

    def _bind_pattern(self, pattern, state):
        for n in ast.walk(pattern):
            name = getattr(n, "name", None)
            if isinstance(name, str):
                state[name] = [self._mk("stmt", name, n, stmt=n)]
            rest = getattr(n, "rest", None)
            if isinstance(rest, str):
                state[rest] = [self._mk("stmt", rest, n, stmt=n)]

    def _enter(self, st, state, pos):
        """Statement `st` contains `pos`: descend into the right block."""
        if isinstance(st, ast.If):
            if st.orelse and pos > _pos_end(st.body[-1]):
                self._walrus(st.test, state)
                self._narrow(st.test, False, state)
                self._flow(st.orelse, state, pos)
            elif st.body and pos >= _pos_start(st.body[0]):
                self._walrus(st.test, state)
                self._narrow(st.test, True, state)
                self._flow(st.body, state, pos)
            return
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return
        if isinstance(st, ast.While) and st.body and pos >= _pos_start(st.body[0]) \
                and pos <= _pos_end(st.body[-1]):
            self._walrus(st.test, state)
            self._narrow(st.test, True, state)
            self._flow(st.body, state, pos)
            return
        blocks = []
        if isinstance(st, (ast.For, ast.AsyncFor)):
            blocks.append((st.body, lambda s: self._bind_target(st.target, None, s, st)))
        elif isinstance(st, (ast.With, ast.AsyncWith)):
            def bind_with(s):
                for item in st.items:
                    if item.optional_vars is not None:
                        self._bind_target(item.optional_vars, None, s, st)
            blocks.append((st.body, bind_with))
        else:
            blocks.append((getattr(st, "body", None), None))
        for h in getattr(st, "handlers", []) or []:
            blocks.append((h.body, lambda s, h=h: self._bind_handler(h, s)))
        for c in getattr(st, "cases", []) or []:
            blocks.append((c.body, lambda s, c=c: self._bind_pattern(c.pattern, s)))
        blocks.append((getattr(st, "orelse", None), None))
        blocks.append((getattr(st, "finalbody", None), None))
        for block, pre in blocks:
            if not isinstance(block, list) or not block:
                continue
            if pos >= _pos_end(block[-1]):
                if pre:
                    pre(state)
                self._flow_full(block, state)
                continue
            if pos >= _pos_start(block[0]):
                if pre:
                    pre(state)
                self._flow(block, state, pos)
            return

    def _outer_bindings(self, name):
        s = self.parent
        while s is not None and s.kind == "class":
            s = s.parent
        return lookup_bindings(name, s, None)

    def _narrow(self, test, positive, state):
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            self._narrow(test.operand, not positive, state)
            return
        if isinstance(test, ast.BoolOp):
            if (isinstance(test.op, ast.And) and positive) or \
                    (isinstance(test.op, ast.Or) and not positive):
                for v in test.values:
                    self._narrow(v, positive, state)
            return
        name = None
        fn = None
        if (isinstance(test, ast.Call) and isinstance(test.func, ast.Name)
                and test.func.id == "isinstance" and len(test.args) == 2
                and isinstance(test.args[0], ast.Name)):
            name = test.args[0].id
            cls_node = test.args[1]
            scope = self

            def fn(values, cls_node=cls_node, positive=positive):
                classes = []
                nodes = cls_node.elts if isinstance(cls_node, ast.Tuple) else [cls_node]
                for n in nodes:
                    classes.extend(class_values(n, scope))
                if not classes:
                    return values
                if positive:
                    kept = [v for v in values if _is_instance_of(v, classes)]
                    return kept if kept else [Instance(c) for c in classes]
                return [v for v in values if not _is_instance_of(v, classes)]
        elif (isinstance(test, ast.Compare) and len(test.ops) == 1
              and isinstance(test.left, ast.Name)
              and isinstance(test.comparators[0], ast.Constant)
              and test.comparators[0].value is None
              and isinstance(test.ops[0], (ast.Is, ast.IsNot, ast.Eq, ast.NotEq))):
            name = test.left.id
            want_none = positive == isinstance(test.ops[0], (ast.Is, ast.Eq))

            def fn(values, want_none=want_none):
                is_none = [v for v in values if _is_none(v)]
                if want_none:
                    return is_none if is_none else [builtin_instance(NoneType)]
                return [v for v in values if not _is_none(v)]
        elif isinstance(test, ast.Name):
            name = test.id

            def fn(values, positive=positive):
                if positive:
                    return [v for v in values if not _is_none(v)]
                return values
        if name is None:
            return
        inner = state.get(name) or self._outer_bindings(name)
        if not inner:
            return
        state[name] = [Binding("narrow", self, extra=(list(inner), fn), name=name)]


def _is_none(v):
    return isinstance(v, Instance) and isinstance(v.cls, RuntimeObj) and v.cls.obj is NoneType


def _class_ancestor_keys(cls, seen=None):
    if seen is None:
        seen = set()
    k = _vkey(cls)
    if k in seen:
        return seen
    seen.add(k)
    if isinstance(cls, AstClass):
        for b in cls.node.bases:
            for base in infer_all(b, cls.scope):
                if isinstance(base, (AstClass, RuntimeObj)):
                    _class_ancestor_keys(base, seen)
    elif isinstance(cls, RuntimeObj) and inspect.isclass(cls.obj):
        for t in getattr(cls.obj, "__mro__", ()):
            seen.add(("r", id(t)))
    return seen


def _is_instance_of(v, classes):
    if not isinstance(v, Instance):
        return False
    keys = _class_ancestor_keys(v.cls)
    return any(_vkey(c) in keys for c in classes)


def lookup_bindings(name, scope, pos=None):
    s = scope
    first = True
    while s is not None:
        if first or s.kind != "class":
            if first and pos is not None:
                st = s.flow_state(pos)
                if st.get(name):
                    return st[name]
            st = s.flow_state(None)
            if st.get(name):
                return st[name]
        first = False
        s = s.parent
    if hasattr(builtins, name) and name not in KEYWORD_SET:
        return [Binding("value", None, extra=runtime_to_value(getattr(builtins, name)),
                        name=name)]
    return []


def visible_names(scope):
    result = {}
    s = scope
    first = True
    while s is not None:
        if first or s.kind != "class":
            for name, b in s.bindings.items():
                result.setdefault(name, b)
        first = False
        s = s.parent
    for name in dir(builtins):
        if name in KEYWORD_SET:
            continue
        if name not in result:
            result[name] = RuntimeObj(getattr(builtins, name))
    return result


# ---------------------------------------------------------------------------
# Module resolution
# ---------------------------------------------------------------------------

_MODULE_CACHE = {}


def _find_local(parts, base_dir):
    path = base_dir
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        pkg = os.path.join(path, part)
        if last:
            f = pkg + ".py"
            if os.path.isfile(f):
                return f
            init = os.path.join(pkg, "__init__.py")
            if os.path.isfile(init):
                return init
            if os.path.isdir(pkg) and part.isidentifier():
                return pkg  # namespace package
            return None
        if not os.path.isdir(pkg):
            return None
        path = pkg
    return None


def _project_root():
    return PROJECT_ROOT or os.getcwd()


# Import search roots (absolute directories), set from project config/settings.
SEARCH_ROOTS = None
SETTINGS = {"case_insensitive": True, "dynamic_params": True,
            "smart_sys_path": True, "add_bracket": False}


def _search_roots():
    if SEARCH_ROOTS is not None:
        return SEARCH_ROOTS
    return [_project_root()]


def _within_root(d):
    root = os.path.normcase(os.path.abspath(_project_root()))
    d = os.path.normcase(os.path.abspath(d))
    try:
        return os.path.commonpath([root, d]) == root
    except ValueError:
        return False


def is_stdlib_module(dotted):
    top = dotted.split(".")[0]
    names = getattr(sys, "stdlib_module_names", None) or ()
    return top in names or top in sys.builtin_module_names


def package_dir(mod):
    """Directory holding the submodules of an AST module, or None."""
    if not isinstance(mod, AstModule):
        return None
    if os.path.isdir(mod.path):
        return mod.path
    if os.path.basename(mod.path) == "__init__.py":
        return os.path.dirname(mod.path)
    return None


def resolve_module(dotted, level, base_dir):
    roots = tuple(_search_roots())
    key = (dotted, level, base_dir if level > 0 else roots)
    if key in _MODULE_CACHE:
        return _MODULE_CACHE[key]
    _MODULE_CACHE[key] = None
    result = None
    parts = [p for p in dotted.split(".") if p] if dotted else []
    if level > 0:
        if base_dir is not None:
            d = base_dir
            for _ in range(level - 1):
                d = os.path.dirname(d)
            if _within_root(d):
                if parts:
                    path = _find_local(parts, d)
                else:
                    init = os.path.join(d, "__init__.py")
                    path = init if os.path.isfile(init) else d
                if path:
                    result = AstModule(path, dotted or os.path.basename(d))
    elif parts:
        path = None
        for root in roots:
            path = _find_local(parts, root)
            if path:
                break
        if path:
            result = AstModule(path, dotted)
        elif is_stdlib_module(dotted):
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    mod = importlib.import_module(dotted)
                result = RuntimeObj(mod)
            except BaseException:
                result = None
    _MODULE_CACHE[key] = result
    return result


def star_names(mod):
    """Names exported by `from mod import *`."""
    out = {}
    if isinstance(mod, AstModule):
        bindings = mod.scope.bindings
        all_names = _ast_all(mod.scope)
        for name, b in bindings.items():
            if all_names is not None:
                if name in all_names:
                    out[name] = b
            elif not name.startswith("_"):
                out[name] = b
    elif isinstance(mod, RuntimeObj) and inspect.ismodule(mod.obj):
        m = mod.obj
        names = getattr(m, "__all__", None)
        if not isinstance(names, (list, tuple)):
            names = [n for n in dir(m) if not n.startswith("_")]
        for n in names:
            try:
                out[n] = runtime_to_value(getattr(m, n))
            except Exception:
                continue
    return out


def _ast_all(scope):
    b = scope.bindings.get("__all__")
    if b is None or b.kind != "assign":
        return None
    node = b.node
    if isinstance(node, (ast.List, ast.Tuple)):
        vals = [e.value for e in node.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        return set(vals)
    return None


# ---------------------------------------------------------------------------
# Stub files (.pyi)
# ---------------------------------------------------------------------------

_STUB_CACHE = {}


def stub_path_for(path):
    if not path or not path.endswith(".py") or not os.path.isfile(path):
        return None
    adj = path[:-3] + ".pyi"
    if os.path.isfile(adj):
        return adj
    mod = module_name_for(path)
    if mod:
        base = os.path.join(_project_root(), "stubs", *mod.split("."))
        for cand in (base + ".pyi", os.path.join(base, "__init__.pyi")):
            if os.path.isfile(cand):
                return cand
    return None


def stub_module_for(path):
    if path in _STUB_CACHE:
        return _STUB_CACHE[path]
    _STUB_CACHE[path] = None
    sp = stub_path_for(path)
    result = None
    if sp is not None:
        modname = module_name_for(path)
        result = AstModule(sp, modname.split(".")[-1] if modname else "", modname=modname)
    _STUB_CACHE[path] = result
    return result


def _stub_scope_for(scope):
    """The stub counterpart of a module/class scope, or None."""
    chain = []
    s = scope
    while s.parent is not None:
        if s.kind != "class":
            return None
        chain.append(s.node.name)
        s = s.parent
    stub = stub_module_for(s.path)
    if stub is None:
        return None
    cur = stub.scope
    for name in reversed(chain):
        b = cur.bindings.get(name)
        if b is None or b.kind != "class":
            return None
        cur = AstClass(b.node, cur).body_scope
    return cur


def stub_functions(fn):
    """All stub definitions (overloads included) matching AST function `fn`."""
    try:
        sscope = _stub_scope_for(fn.scope)
    except Exception:
        return []
    if sscope is None:
        return []
    return [AstFunction(st, sscope) for st in sscope.node.body
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)) and st.name == fn.name]


def stub_return_values(fn):
    """Return values given by stub annotations, or None when unavailable."""
    cands = stub_functions(fn)
    if not cands and fn.scope.path and fn.scope.path.endswith(".pyi"):
        cands = [fn]
    anns = [c for c in cands if c.node.returns is not None]
    if not anns:
        return None
    out = []
    for c in anns:
        out.extend(annotation_instances(c.node.returns, c.scope))
    return dedupe(out)


def _stub_class_overlay(cls, out):
    try:
        sscope = _stub_scope_for(cls.body_scope)
    except Exception:
        sscope = None
    if sscope is None:
        return
    for k, b in sscope.bindings.items():
        if k not in out or b.kind in ("annot", "assign"):
            out[k] = b


def stub_param_annotation(fn_node, fn_parent_scope, arg_name):
    """(annotation node, scope) for a parameter from the stub, or None."""
    for sf in stub_functions(AstFunction(fn_node, fn_parent_scope)):
        a = sf.node.args
        for arg in a.posonlyargs + a.args + a.kwonlyargs + [a.vararg, a.kwarg]:
            if arg is not None and arg.arg == arg_name and arg.annotation is not None:
                return arg.annotation, sf.scope
    return None


# ---------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------

def infer_all(node, scope):
    try:
        return dedupe(_infer(node, scope))
    except RecursionError:
        return []


def infer(node, scope):
    vals = infer_all(node, scope)
    return vals[0] if vals else None


_SIMPLE_BINOP_TYPES = (int, float, complex, str, bytes, list, tuple)


def _infer(node, scope):
    if isinstance(node, ast.Constant):
        return [builtin_instance(type(node.value))]
    if isinstance(node, (ast.List, ast.ListComp)):
        return [builtin_instance(list)]
    if isinstance(node, (ast.Dict, ast.DictComp)):
        return [builtin_instance(dict)]
    if isinstance(node, (ast.Set, ast.SetComp)):
        return [builtin_instance(set)]
    if isinstance(node, ast.Tuple):
        return [builtin_instance(tuple)]
    if isinstance(node, ast.JoinedStr):
        return [builtin_instance(str)]
    if isinstance(node, ast.GeneratorExp):
        return [builtin_instance(types.GeneratorType)]
    if isinstance(node, ast.Lambda):
        return [builtin_instance(types.FunctionType)]
    if isinstance(node, ast.Compare):
        return [builtin_instance(bool)]
    if isinstance(node, ast.NamedExpr):
        return _infer(node.value, scope)
    if isinstance(node, ast.IfExp):
        return _infer(node.body, scope) + _infer(node.orelse, scope)
    if isinstance(node, ast.BoolOp):
        out = []
        for v in node.values:
            out.extend(_infer(v, scope))
        return out
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.Not):
            return [builtin_instance(bool)]
        return [v for v in _infer(node.operand, scope)
                if isinstance(v, Instance) and isinstance(v.cls, RuntimeObj)
                and v.cls.obj in (int, float, complex, bool)]
    if isinstance(node, ast.BinOp):
        left = infer_all(node.left, scope)
        right = infer_all(node.right, scope)
        out = []
        for l in left:
            for r in right:
                if (isinstance(l, Instance) and isinstance(r, Instance)
                        and isinstance(l.cls, RuntimeObj) and isinstance(r.cls, RuntimeObj)
                        and l.cls.obj is r.cls.obj and l.cls.obj in _SIMPLE_BINOP_TYPES):
                    out.append(l)
        return out
    if isinstance(node, ast.Name):
        pos = _pos_start(node) if hasattr(node, "lineno") else None
        out = []
        for b in lookup_bindings(node.id, scope, pos):
            out.extend(b.values())
        return out
    if isinstance(node, ast.Attribute):
        out = []
        for base in infer_all(node.value, scope):
            out.extend(get_attr_all(base, node.attr))
        return out
    if isinstance(node, ast.Call):
        out = []
        for func in infer_all(node.func, scope):
            if isinstance(func, AstClass):
                out.append(Instance(func))
            elif isinstance(func, RuntimeObj) and inspect.isclass(func.obj):
                if func.obj is not type:
                    out.append(Instance(func))
            elif isinstance(func, AstFunction):
                out.extend(return_values(func))
        return out
    if isinstance(node, ast.Await):
        return []
    return []


_RET_CACHE = {}
_RET_PROGRESS = set()


def _walk_function_body(stmts):
    stack = list(stmts)
    while stack:
        n = stack.pop()
        yield n
        for c in ast.iter_child_nodes(n):
            if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            stack.append(c)


def return_values(fn):
    key = id(fn.node)
    if key in _RET_CACHE:
        return _RET_CACHE[key][1]
    if key in _RET_PROGRESS:
        return []
    _RET_PROGRESS.add(key)
    try:
        stub_vals = stub_return_values(fn)
        if stub_vals is not None:
            _RET_CACHE[key] = (fn, stub_vals)
            return stub_vals
        fscope = Scope("function", fn.node, fn.scope, fn.scope.base_dir)
        returns = []
        is_gen = False
        for n in _walk_function_body(fn.node.body):
            if isinstance(n, ast.Return):
                returns.append(n)
            elif isinstance(n, (ast.Yield, ast.YieldFrom)):
                is_gen = True
        if is_gen:
            vals = [builtin_instance(types.GeneratorType)]
        else:
            vals = []
            returns.sort(key=_pos_start)
            has_none = not returns
            for r in returns:
                if r.value is None:
                    has_none = True
                else:
                    vals.extend(infer_all(r.value, fscope))
            if has_none:
                vals.append(builtin_instance(NoneType))
        vals = dedupe(vals)
    except Exception:
        vals = []
    finally:
        _RET_PROGRESS.discard(key)
    _RET_CACHE[key] = (fn, vals)
    return vals


def class_values(node, scope):
    out = []
    for v in infer_all(node, scope):
        if isinstance(v, AstClass) or (isinstance(v, RuntimeObj) and inspect.isclass(v.obj)):
            out.append(v)
    return out


def _strip_positions(expr):
    for n in ast.walk(expr):
        for attr in ("lineno", "col_offset", "end_lineno", "end_col_offset"):
            if attr in n._attributes:
                try:
                    delattr(n, attr)
                except AttributeError:
                    pass
    return expr


def annotation_instances(ann, scope):
    if ann is None:
        return []
    if isinstance(ann, ast.Constant):
        if ann.value is None:
            return [builtin_instance(NoneType)]
        if isinstance(ann.value, str):
            try:
                expr = _strip_positions(ast.parse(ann.value, mode="eval").body)
            except SyntaxError:
                return []
            return annotation_instances(expr, scope)
        return []
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        return annotation_instances(ann.left, scope) + annotation_instances(ann.right, scope)
    if isinstance(ann, ast.Subscript):
        base = _deco_name(ann.value)
        sl = ann.slice
        elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
        if base == "Optional":
            return annotation_instances(elts[0], scope) + [builtin_instance(NoneType)]
        if base == "Union":
            out = []
            for e in elts:
                out.extend(annotation_instances(e, scope))
            return out
        return annotation_instances(ann.value, scope)
    return [Instance(c) for c in class_values(ann, scope)]


def _ref_values(ref):
    if isinstance(ref, Binding):
        return ref.values()
    return [ref] if ref is not None else []


def _is_property(fn):
    return any(_deco_name(d) in ("property", "cached_property") for d in fn.node.decorator_list)


def get_attr_all(value, name):
    if isinstance(value, AstModule):
        ref = value.scope.bindings.get(name)
    else:
        ref = attributes(value).get(name)
    if ref is None:
        if isinstance(value, AstModule):
            stub = stub_module_for(value.path)
            if stub is not None:
                sref = stub.scope.bindings.get(name)
                if sref is not None:
                    return _ref_values(sref)
            # Submodule of a local package.
            pdir = package_dir(value)
            if pdir is not None:
                m = resolve_module(name, 1, pdir)
                return [m] if m is not None else []
        return []
    vals = _ref_values(ref)
    if isinstance(value, Instance):
        out = []
        for v in vals:
            if isinstance(v, AstFunction) and _is_property(v):
                out.extend(return_values(v))
            else:
                out.append(v)
        return out
    return vals


def get_attr(value, name):
    vals = get_attr_all(value, name)
    return vals[0] if vals else None


def _runtime_attrs(obj, public_only=False):
    out = {}
    try:
        names = dir(obj)
    except Exception:
        return out
    for n in names:
        if public_only and n.startswith("_"):
            continue
        try:
            out[n] = runtime_to_value(getattr(obj, n))
        except Exception:
            out[n] = None
    return out


def _class_attrs(cls, seen=None):
    """Attributes of an AST class, including inherited ones."""
    if seen is None:
        seen = set()
    if id(cls.node) in seen:
        return {}
    seen.add(id(cls.node))
    out = {}
    for base_node in cls.node.bases:
        for base in class_values(base_node, cls.scope):
            if isinstance(base, AstClass):
                for k, v in _class_attrs(base, seen).items():
                    out.setdefault(k, v)
            else:
                for k, v in _runtime_attrs(base.obj).items():
                    out.setdefault(k, v)
    for k, v in _runtime_attrs(object).items():
        out.setdefault(k, v)
    # Own attributes override inherited ones.
    for k, v in cls.body_scope.bindings.items():
        out[k] = v
    _stub_class_overlay(cls, out)
    return out


_INST_ATTR_CACHE = {}


def _instance_attrs(cls, seen=None):
    top = seen is None
    if top and id(cls.node) in _INST_ATTR_CACHE:
        return _INST_ATTR_CACHE[id(cls.node)][1]
    if seen is None:
        seen = set()
    if id(cls.node) in seen:
        return {}
    seen.add(id(cls.node))
    out = {}
    for base_node in cls.node.bases:
        for base in class_values(base_node, cls.scope):
            if isinstance(base, AstClass):
                out.update(_instance_attrs(base, seen))
    cls_qual = cls.body_scope.qualname
    methods = [st for st in cls.node.body
               if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))]
    # __init__ is processed last so that its assignments take precedence.
    methods.sort(key=lambda st: st.name == "__init__")
    own = {}
    for st in methods:
        params = st.args.posonlyargs + st.args.args
        if not params:
            continue
        if any(_deco_name(d) in ("staticmethod", "classmethod") for d in st.decorator_list):
            continue
        self_name = params[0].arg
        fscope = Scope("function", st, cls.body_scope, cls.scope.base_dir)
        found = {}
        for n in sorted((n for n in _walk_function_body(st.body)
                         if isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign))),
                        key=_pos_start):
            if isinstance(n, ast.Assign):
                targets, value = n.targets, n.value
            elif isinstance(n, ast.AnnAssign):
                targets, value = [n.target], n.value
            else:
                targets, value = [n.target], None
            for t in targets:
                if (isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name)
                        and t.value.id == self_name):
                    if value is not None:
                        b = Binding("assign", fscope, node=value, name=t.attr, name_node=t,
                                    stmt=n, full_name=cls_qual + "." + t.attr)
                    elif isinstance(n, ast.AnnAssign):
                        b = Binding("annot", fscope, node=n.annotation, name=t.attr,
                                    name_node=t, stmt=n, full_name=cls_qual + "." + t.attr)
                    else:
                        if t.attr in found:
                            continue
                        b = Binding("stmt", fscope, name=t.attr, name_node=t, stmt=n,
                                    full_name=cls_qual + "." + t.attr)
                    found.setdefault(t.attr, b)
        if st.name == "__init__":
            own.update(found)
        else:
            for k, b in found.items():
                own.setdefault(k, b)
    out.update(own)
    if top:
        _INST_ATTR_CACHE[id(cls.node)] = (cls, out)
    return out


def attributes(value):
    """Mapping of attribute name -> Binding | Value | None."""
    if value is None:
        return {}
    if isinstance(value, AstModule):
        return {k: v for k, v in value.scope.bindings.items() if not k.startswith("_")}
    if isinstance(value, AstClass):
        return _class_attrs(value)
    if isinstance(value, AstFunction):
        return _runtime_attrs(types.FunctionType)
    if isinstance(value, Instance):
        cls = value.cls
        if isinstance(cls, AstClass):
            out = dict(_class_attrs(cls))
            for k, v in _instance_attrs(cls).items():
                cur = out.get(k)
                if cur is None:
                    out[k] = v
                elif isinstance(cur, Binding) and cur.kind not in ("def", "class") \
                        and cur.scope is not None and cur.scope.kind == "class" \
                        and cur.scope.node is cls.node:
                    out[k] = Binding("union", cur.scope, extra=[cur, v], name=k)
            _stub_class_overlay(cls, out)
            return out
        return _runtime_attrs(cls.obj)
    if isinstance(value, RuntimeObj):
        obj = value.obj
        if inspect.ismodule(obj):
            return _runtime_attrs(obj, public_only=True)
        return _runtime_attrs(obj)
    return {}


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

_INDENT_RE = re.compile(r"expected an indented block.*on line (\d+)")


def _indent_of(line):
    return line[: len(line) - len(line.lstrip(" \t"))]


def tolerant_parse(lines):
    lines = list(lines)
    for _ in range(len(lines) * 2 + 20):
        try:
            return ast.parse("\n".join(lines))
        except SyntaxError as e:
            ln = e.lineno
            msg = e.msg or ""
            m = _INDENT_RE.search(msg)
            if m:
                head = int(m.group(1))
                if 1 <= head <= len(lines):
                    # Keep line numbering stable: append the placeholder body
                    # to the header line itself (dropping a trailing comment).
                    hdr = re.sub(r"#[^'\"]*$", "", lines[head - 1]).rstrip()
                    if not hdr.endswith(" pass"):
                        lines[head - 1] = hdr + " pass"
                        continue
                    lines[head - 1] = ""
                    continue
            if ln is None or ln < 1 or ln > len(lines):
                # Blank the last non-empty line.
                for i in range(len(lines) - 1, -1, -1):
                    if lines[i].strip():
                        lines[i] = ""
                        break
                else:
                    break
                continue
            if not lines[ln - 1].strip():
                # Error reported on a blank line: blank the previous non-empty line.
                for i in range(ln - 2, -1, -1):
                    if lines[i].strip():
                        lines[i] = ""
                        break
                else:
                    break
                continue
            lines[ln - 1] = ""
        except Exception:
            break
    return ast.Module(body=[], type_ignores=[])


def find_scope(tree, line, base_dir, path=None):
    module_scope = Scope("module", tree, None, base_dir, path=path)
    scope = module_scope

    def contains(st):
        end = getattr(st, "end_lineno", None) or st.lineno
        return st.lineno <= line <= end

    def descend(stmts, scope):
        for st in stmts:
            if not hasattr(st, "lineno") or not contains(st):
                continue
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if st.body and st.body[0].lineno <= line or st.lineno < line:
                    inner = Scope("function", st, scope, base_dir)
                    return descend(st.body, inner)
                return scope
            if isinstance(st, ast.ClassDef):
                if st.lineno < line:
                    inner = Scope("class", st, scope, base_dir)
                    return descend(st.body, inner)
                return scope
            for field in ("body", "orelse", "finalbody"):
                sub = getattr(st, field, None)
                if isinstance(sub, list):
                    r = descend(sub, scope)
                    if r is not scope:
                        return r
            for h in getattr(st, "handlers", []) or []:
                r = descend(h.body, scope)
                if r is not scope:
                    return r
            for c in getattr(st, "cases", []) or []:
                r = descend(c.body, scope)
                if r is not scope:
                    return r
            return scope
        return scope

    return descend(tree.body, scope)


# ---------------------------------------------------------------------------
# Interpreter namespaces
# ---------------------------------------------------------------------------

NAMESPACES = []  # list of dicts: name -> entry


def load_namespaces(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise UsageError("cannot read namespaces file %s: %s" % (path, e))
    if not isinstance(data, list) or not all(isinstance(ns, dict) for ns in data):
        raise UsageError("namespaces file must be a JSON array of objects")
    out = []
    for ns in data:
        clean = {}
        for k, v in ns.items():
            if not isinstance(k, str) or not k.isidentifier():
                continue
            clean[k] = v if isinstance(v, dict) else {}
        out.append(clean)
    return out


def ns_lookup(name):
    for ns in NAMESPACES:
        if name in ns:
            return ns[name]
    return None


def ns_type(entry):
    t = entry.get("type")
    return t if isinstance(t, str) and t else "object"


def ns_def(name, entry):
    t = ns_type(entry)
    mod = entry.get("module")
    orig = entry.get("name") if isinstance(entry.get("name"), str) else name
    full = "%s.%s" % (mod, orig) if isinstance(mod, str) and mod and t != "module" else \
        (mod if t == "module" and isinstance(mod, str) and mod else orig)
    value = entry.get("value")
    return mkdef(name, t, full, "", 0, 0, "%s (runtime)" % t,
                 value if isinstance(value, str) else "")


# ---------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------

def context_cmd(source, path, line, col):
    lines = [l[:-1] if l.endswith("\r") else l for l in source.split("\n")]
    if line < 1 or line > len(lines):
        raise UsageError("line %d out of range (file has %d lines)" % (line, len(lines)))
    if col < 0 or col > len(lines[line - 1]):
        raise UsageError("column %d out of range" % col)
    tree = tolerant_parse(lines)
    out = []

    def char_col(lno, bcol):
        try:
            return len(lines[lno - 1].encode("utf-8")[:bcol].decode("utf-8", "replace"))
        except Exception:
            return bcol

    def inside_def(st):
        end = getattr(st, "end_lineno", st.lineno) or st.lineno
        if line > end:
            return False
        if line == end and col > len(lines[end - 1]):
            return False
        if line > st.lineno:
            return True
        body = st.body
        if body and body[0].lineno == line:
            return col >= char_col(line, body[0].col_offset)
        return False

    def descend(stmts):
        for st in stmts:
            if not hasattr(st, "lineno"):
                continue
            end = getattr(st, "end_lineno", st.lineno) or st.lineno
            if not (st.lineno <= line <= end):
                continue
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if inside_def(st):
                    out.append({"name": st.name,
                                "type": "class" if isinstance(st, ast.ClassDef) else "function",
                                "line": st.lineno,
                                "column": char_col(st.lineno, st.col_offset)})
                    descend(st.body)
                return
            for field in ("body", "orelse", "finalbody"):
                sub = getattr(st, field, None)
                if isinstance(sub, list):
                    descend(sub)
            for h in getattr(st, "handlers", []) or []:
                descend(h.body)
            for c in getattr(st, "cases", []) or []:
                descend(c.body)
            return

    descend(tree.body)
    return out


# ---------------------------------------------------------------------------
# Completion
# ---------------------------------------------------------------------------

_ID_CHARS = re.compile(r"\w")

_PRIMARY_NODES = (ast.Name, ast.Attribute, ast.Call, ast.Subscript, ast.Constant,
                  ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp,
                  ast.SetComp, ast.JoinedStr, ast.GeneratorExp, ast.Tuple)


def extract_receiver(text):
    """Find the expression immediately before the trailing '.' in `text`."""
    for start in range(len(text)):
        candidate = text[start:].strip()
        if not candidate:
            continue
        if start > 0 and _ID_CHARS.match(text[start - 1]) and _ID_CHARS.match(text[start]):
            continue
        try:
            expr = ast.parse(candidate, mode="eval").body
        except Exception:
            continue
        if not isinstance(expr, _PRIMARY_NODES):
            continue
        if isinstance(expr, ast.Tuple) and not candidate.startswith("("):
            continue
        return expr
    return None


def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    if SETTINGS["case_insensitive"]:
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


def sort_key(item):
    name = item["name"]
    if item["type"] == "keyword":
        group = 3
    elif name.startswith("__") and name.endswith("__"):
        group = 2
    elif name.startswith("_"):
        group = 1
    else:
        group = 0
    return (group, name.lower(), name)


def make_item(name, ref, prefix):
    if isinstance(ref, Binding):
        kind, desc = ref.describe(name)
    else:
        kind, desc = describe_value(name, ref)
    return {"name": name, "complete": name[len(prefix):], "type": kind, "description": desc}


_IMPORT_RE = re.compile(r"^\s*import\s+(.*)$")
_FROM_MOD_RE = re.compile(r"^\s*from\s+(\.*[\w.]*)$")
_FROM_IMPORT_RE = re.compile(r"(?:^|[\n;])\s*from\s+(\.*[\w.]*)\s+import\s*(\(?)([^()]*)$")


def _module_item(name, prefix):
    return {"name": name, "complete": name[len(prefix):], "type": "module",
            "description": "module " + name}


def _dir_modules(d):
    """Module/package names directly inside directory `d`."""
    out = set()
    try:
        entries = os.listdir(d)
    except OSError:
        return out
    for e in entries:
        full = os.path.join(d, e)
        if e.endswith(".py") and os.path.isfile(full):
            n = e[:-3]
            if n.isidentifier() and n != "__init__":
                out.add(n)
        elif e.isidentifier() and e != "__pycache__" and os.path.isdir(full):
            out.add(e)
    return out


def _runtime_submodules(obj):
    out = set()
    paths = getattr(obj, "__path__", None)
    if not paths:
        return out
    try:
        import pkgutil
        for info in pkgutil.iter_modules(list(paths)):
            out.add(info.name)
    except Exception:
        pass
    return out


def submodule_names(mod):
    if isinstance(mod, AstModule):
        d = package_dir(mod)
        return _dir_modules(d) if d else set()
    if isinstance(mod, RuntimeObj) and inspect.ismodule(mod.obj):
        out = _runtime_submodules(mod.obj)
        # Module-valued attributes such as `os.path` are importable too.
        prefix = mod.obj.__name__ + "."
        for n, v in list(vars(mod.obj).items()):
            if inspect.ismodule(v) and (getattr(v, "__name__", "").startswith(prefix)
                                        or sys.modules.get(prefix + n) is v):
                out.add(n)
        return out
    return set()


def top_level_modules():
    names = set()
    for root in _search_roots():
        names.update(_dir_modules(root))
    names.update(n for n in getattr(sys, "stdlib_module_names", ()) if "." not in n)
    names.update(sys.builtin_module_names)
    return names


def _complete_module_path(dotted_prefix, level, base_dir, prefix, fuzzy):
    """Completions for the last component of a (possibly dotted) module path."""
    parts = dotted_prefix.split(".")[:-1]
    if level == 0 and not parts:
        names = top_level_modules()
    else:
        mod = resolve_module(".".join(parts), level, base_dir)
        names = submodule_names(mod)
    return [_module_item(n, prefix) for n in names if matches(n, prefix, fuzzy)]


def importable_names(mod):
    """Mapping name -> Binding | Value of names importable from `mod`."""
    out = {}
    if isinstance(mod, AstModule):
        bindings = mod.scope.bindings
        all_names = _ast_all(mod.scope)
        if all_names is not None:
            for n in all_names:
                if n in bindings:
                    out[n] = bindings[n]
        else:
            for n, b in bindings.items():
                if not n.startswith("_"):
                    out[n] = b
    elif isinstance(mod, RuntimeObj) and inspect.ismodule(mod.obj):
        m = mod.obj
        names = getattr(m, "__all__", None)
        if not isinstance(names, (list, tuple)):
            names = [n for n in dir(m) if not n.startswith("_")]
        for n in names:
            try:
                out[n] = runtime_to_value(getattr(m, n))
            except Exception:
                continue
    else:
        return out
    for n in submodule_names(mod):
        if n not in out and not n.startswith("_"):
            sub = get_attr(mod, n) if isinstance(mod, AstModule) else None
            out[n] = sub if sub is not None else AstModule("", n)
    return out


def import_completions(lines, line, before, prefix, fuzzy, base_dir):
    """Completions in an import context, or None if not in one."""
    head = before[: len(before) - len(prefix)]
    # `from X import a, b, <prefix>` (possibly parenthesized over several lines).
    ctx = "\n".join(lines[max(0, line - 30): line - 1] + [before])
    m = _FROM_IMPORT_RE.search(ctx)
    if m and (m.group(2) or "\n" not in ctx[m.start():].lstrip("\n;")):
        names_part = m.group(3)[: len(m.group(3)) - len(prefix)]
        last = names_part.split(",")[-1]
        if last.strip() or "#" in names_part:
            return []
        modname = m.group(1)
        level = len(modname) - len(modname.lstrip("."))
        mod = resolve_module(modname.lstrip("."), level, base_dir)
        if mod is None:
            return []
        items = []
        for n, ref in importable_names(mod).items():
            if matches(n, prefix, fuzzy):
                try:
                    if isinstance(ref, AstModule) and not ref.path:
                        items.append(_module_item(n, prefix))
                    else:
                        items.append(make_item(n, ref, prefix))
                except Exception:
                    items.append({"name": n, "complete": n[len(prefix):],
                                  "type": "statement", "description": "statement"})
        return items
    m = _FROM_MOD_RE.match(before)
    if m:
        spec = m.group(1)
        level = len(spec) - len(spec.lstrip("."))
        return _complete_module_path(spec.lstrip("."), level, base_dir, prefix, fuzzy)
    m = _IMPORT_RE.match(before)
    if m and ";" not in head:
        last = m.group(1).split(",")[-1].lstrip()
        if re.fullmatch(r"[\w.]*", last) is None:
            return []
        return _complete_module_path(last, 0, base_dir, prefix, fuzzy)
    if re.match(r"^\s*from\s+\.*[\w.]*\s+\w*$", before) and not before.rstrip().endswith("import"):
        # `from X imp|` -> only the `import` keyword makes sense.
        return [{"name": "import", "complete": "import"[len(prefix):], "type": "keyword",
                 "description": "import"}] if matches("import", prefix, fuzzy) and \
            re.match(r"^\s*from\s+\.*[\w.]*\s+$", head) else []
    return None


def complete(source, line, col, fuzzy, base_dir, path=None):
    lines = source.split("\n")
    lines = [l[:-1] if l.endswith("\r") else l for l in lines]
    if line < 1 or line > len(lines):
        raise UsageError("line %d out of range (file has %d lines)" % (line, len(lines)))
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise UsageError("column %d out of range (line has %d characters)" % (col, len(cur)))
    before = cur[:col]
    i = col
    while i > 0 and _ID_CHARS.match(before[i - 1]):
        i -= 1
    prefix = before[i:]
    head = before[:i]
    attr_ctx = head.rstrip(" \t").endswith(".") if head.endswith(".") else False

    # Parse only the code before the cursor; replace the cursor line by a placeholder.
    indent = _indent_of(cur)
    parse_lines = lines[: line - 1] + [indent + "pass"]
    tree = tolerant_parse(parse_lines)
    scope = find_scope(tree, line, base_dir, path)

    imp = import_completions(lines, line, before, prefix, fuzzy, base_dir)
    if imp is not None:
        imp.sort(key=sort_key)
        return imp

    items = []
    if attr_ctx:
        receiver = extract_receiver(head[:-1])
        if receiver is not None:
            bcol = len(indent.encode("utf-8"))
            for n in ast.walk(receiver):
                if "lineno" in n._attributes:
                    n.lineno = n.end_lineno = line
                    n.col_offset = n.end_col_offset = bcol
            try:
                values = infer_all(receiver, scope)
            except Exception:
                values = []
            merged = {}
            for value in values:
                try:
                    attrs = attributes(value)
                except Exception:
                    attrs = {}
                for name, ref in attrs.items():
                    merged.setdefault(name, ref)
            if not values and isinstance(receiver, ast.Name) and NAMESPACES \
                    and not lookup_bindings(receiver.id, scope):
                entry = ns_lookup(receiver.id)
                if entry is not None:
                    for attr in entry.get("attributes") or []:
                        if isinstance(attr, str) and attr not in merged \
                                and matches(attr, prefix, fuzzy):
                            items.append({"name": attr, "complete": attr[len(prefix):],
                                          "type": "statement",
                                          "description": "statement (runtime)"})
            for name, ref in merged.items():
                if matches(name, prefix, fuzzy):
                    try:
                        items.append(make_item(name, ref, prefix))
                    except Exception:
                        items.append({"name": name, "complete": name[len(prefix):],
                                      "type": "statement", "description": "statement"})
    else:
        if prefix and prefix[0].isdigit():
            return []
        static_names = visible_names(scope)
        for name, ref in static_names.items():
            if matches(name, prefix, fuzzy):
                try:
                    items.append(make_item(name, ref, prefix))
                except Exception:
                    items.append({"name": name, "complete": name[len(prefix):],
                                  "type": "statement", "description": "statement"})
        seen_rt = set()
        for ns in NAMESPACES:
            for name, entry in ns.items():
                if name in static_names or name in seen_rt or name in KEYWORD_SET:
                    continue
                seen_rt.add(name)
                if matches(name, prefix, fuzzy):
                    t = ns_type(entry)
                    items.append({"name": name, "complete": name[len(prefix):],
                                  "type": t, "description": "%s (runtime)" % t})
        for kw in KEYWORDS:
            if matches(kw, prefix, fuzzy):
                items.append({"name": kw, "complete": kw[len(prefix):],
                              "type": "keyword", "description": kw})
    if SETTINGS["add_bracket"]:
        for it in items:
            if it["type"] in ("function", "class"):
                it["complete"] += "("
    items.sort(key=sort_key)
    return items


# ---------------------------------------------------------------------------
# Definitions (infer / goto)
# ---------------------------------------------------------------------------

_DEF_RE = re.compile(r"(?:async\s+)?def\s+|class\s+")


def _line_text(path, line):
    lines = _LINES.get(path) if path else None
    if lines and 1 <= line <= len(lines):
        return lines[line - 1]
    return None


def _char_col(path, line, bcol):
    text = _line_text(path, line)
    if text is None:
        return bcol
    try:
        return len(text.encode("utf-8")[:bcol].decode("utf-8", "ignore"))
    except Exception:
        return bcol


def name_pos(node, path):
    """(line, char column) of the identifier introduced/used by `node`."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        line = node.lineno
        col = _char_col(path, line, node.col_offset)
        text = _line_text(path, line)
        if text is not None:
            m = _DEF_RE.match(text, col)
            if m:
                return line, m.end()
        if isinstance(node, ast.ClassDef):
            return line, col + 6
        if isinstance(node, ast.AsyncFunctionDef):
            return line, col + 10
        return line, col + 4
    if isinstance(node, ast.Attribute):
        line = node.end_lineno
        end = _char_col(path, line, node.end_col_offset)
        return line, end - len(node.attr)
    if isinstance(node, ast.alias):
        line = node.lineno
        col = _char_col(path, line, node.col_offset)
        if node.asname:
            text = _line_text(path, line)
            if text is not None:
                m = re.compile(r"\bas\s+(" + re.escape(node.asname) + r")\b").search(text, col)
                if m:
                    return line, m.start(1)
        return line, col
    if isinstance(node, ast.ExceptHandler) and node.name:
        line = node.lineno
        text = _line_text(path, line)
        if text is not None:
            m = re.compile(r"\bas\s+(" + re.escape(node.name) + r")\b").search(text)
            if m:
                return line, m.start(1)
        return line, _char_col(path, line, node.col_offset)
    if hasattr(node, "lineno"):
        return node.lineno, _char_col(path, node.lineno, node.col_offset)
    return 0, 0


def mkdef(name, type_, full_name, module_path, line, column, description, docstring):
    return {"name": name, "type": type_, "full_name": full_name,
            "module_path": module_path, "line": line, "column": column,
            "description": description, "docstring": docstring or ""}


def _doc(node):
    try:
        return ast.get_docstring(node) or ""
    except Exception:
        return ""


def _runtime_full_name(obj):
    mod = getattr(obj, "__module__", None) or "builtins"
    qn = getattr(obj, "__qualname__", None) or getattr(obj, "__name__", "")
    return "%s.%s" % (mod, qn)


def value_def(v):
    if isinstance(v, Instance):
        cls = v.cls
        if isinstance(cls, AstClass):
            d = value_def(cls)
            d["type"] = "instance"
            d["description"] = "instance of " + cls.name
            return d
        t = cls.obj
        name = "None" if t is NoneType else getattr(t, "__name__", "object")
        if getattr(t, "__module__", None) == "builtins" or t is NoneType:
            full = "builtins." + name
        else:
            full = _runtime_full_name(t)
        return mkdef(name, "instance", full, "", 0, 0, "instance of " + name, "")
    if isinstance(v, AstClass):
        path = v.scope.path
        line, col = name_pos(v.node, path)
        return mkdef(v.name, "class", v.scope.qualname + "." + v.name, rel_module_path(path),
                     line, col, "class " + v.name, _doc(v.node))
    if isinstance(v, AstFunction):
        path = v.scope.path
        line, col = name_pos(v.node, path)
        try:
            params = ast.unparse(v.node.args)
        except Exception:
            params = "..."
        return mkdef(v.name, "function", v.scope.qualname + "." + v.name,
                     rel_module_path(path), line, col,
                     "def %s(%s)" % (v.name, params), _doc(v.node))
    if isinstance(v, AstModule):
        full = module_name_for(v.path)
        name = full.split(".")[-1] if full else v.name
        tree = v.scope.node
        return mkdef(name, "module", full, rel_module_path(v.path), 1, 0,
                     "module " + name, _doc(tree))
    if isinstance(v, RuntimeObj):
        obj = v.obj
        if inspect.ismodule(obj):
            full = obj.__name__
            name = full.split(".")[-1]
            return mkdef(name, "module", full, "", 0, 0, "module " + name, "")
        name = getattr(obj, "__name__", None) or type(obj).__name__
        if inspect.isclass(obj):
            return mkdef(name, "class", _runtime_full_name(obj), "", 0, 0, "class " + name, "")
        if inspect.isroutine(obj):
            return mkdef(name, "function", _runtime_full_name(obj), "", 0, 0,
                         "def %s(...)" % name, "")
        return value_def(Instance(RuntimeObj(type(obj))))
    return None


def _stmt_desc(stmt, name):
    try:
        if stmt is None:
            return name
        if isinstance(stmt, (ast.For, ast.AsyncFor)):
            return "for %s in %s" % (ast.unparse(stmt.target), ast.unparse(stmt.iter))
        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            return "with " + ", ".join(ast.unparse(i) for i in stmt.items)
        if isinstance(stmt, ast.ExceptHandler):
            t = ast.unparse(stmt.type) if stmt.type is not None else ""
            return ("except %s as %s" % (t, stmt.name)).replace("except  ", "except ")
        if isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr,
                             ast.Import, ast.ImportFrom)):
            return ast.unparse(stmt)
    except Exception:
        pass
    return name


def follow_import_defs(b, seen):
    """Definitions at the end of the import chain of `b`, or None."""
    k = b.kind
    if k == "import":
        dotted, asname = b.extra
        target = dotted if asname else dotted.split(".")[0]
        m = resolve_module(target, 0, None)
        if isinstance(m, AstModule):
            return [value_def(m)]
        return None
    if k == "from":
        module, level, orig = b.extra
        mod = resolve_module(module or "", level, b.scope.base_dir)
        if not isinstance(mod, AstModule):
            return None
        ref = mod.scope.bindings.get(orig)
        if ref is None:
            stub = stub_module_for(mod.path)
            if stub is not None:
                ref = stub.scope.bindings.get(orig)
        if ref is not None:
            defs = [d for d in binding_defs(ref, orig, True, seen) if d]
            return defs or None
        pdir = package_dir(mod)
        if pdir is not None:
            sub = resolve_module(orig, 1, pdir)
            if isinstance(sub, AstModule):
                return [value_def(sub)]
        return None
    return None


def binding_defs(b, name, follow=False, seen=None):
    k = b.kind
    if k == "union":
        out = []
        for x in b.extra:
            out.extend(binding_defs(x, name, follow, seen))
        return out
    if k == "narrow":
        out = []
        for x in b.extra[0]:
            out.extend(binding_defs(x, name, follow, seen))
        return out
    if follow and k in ("import", "from") and b.scope is not None:
        if seen is None:
            seen = set()
        if id(b) not in seen:
            seen.add(id(b))
            try:
                r = follow_import_defs(b, seen)
            except RecursionError:
                r = None
            if r:
                return r
    if k in ("def", "class"):
        return [value_def(v) for v in b.values()]
    if k == "value" or b.scope is None or b.name_node is None:
        return [d for d in (value_def(v) for v in b.values()) if d]
    path = b.scope.path
    line, col = name_pos(b.name_node, path)
    bname = b.name or name
    full = b.full_name
    if full is None:
        if k == "import":
            dotted, asname = b.extra
            full = dotted if asname else dotted.split(".")[0]
        elif k == "from":
            module, level, orig = b.extra
            full = ((module + ".") if module else "") + orig
        else:
            full = b.scope.qualname + "." + bname
    if k == "import":
        type_ = "module"
    elif k == "from":
        v = b.value()
        type_ = describe_value(bname, v)[0] if v is not None else "statement"
    elif k == "param":
        type_ = "param"
    else:
        type_ = "statement"
    if k == "param":
        desc = "param " + bname
    else:
        desc = _stmt_desc(b.stmt, bname)
    return [mkdef(bname, type_, full, rel_module_path(path), line, col, desc, "")]


def finalize(defs):
    out, seen = [], set()
    for d in defs:
        if not d:
            continue
        key = json.dumps(d, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    out.sort(key=lambda d: (d["module_path"], d["line"], d["column"]))
    return out


def name_token_at(source, lines, line, col):
    """Return (start_col, text) of the NAME token under the cursor, or None."""
    toks = []
    reached = False
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.start[0] > line:
                reached = True
                break
            if tok.end[0] >= line:
                reached = True
            if tok.type == tokenize.NAME and tok.start[0] == line:
                toks.append((tok.start[1], tok.end[1], tok.string))
    except (tokenize.TokenError, SyntaxError):
        pass
    if not reached and not toks:
        # Tokenizer failed before the cursor line: fall back to a regex scan.
        text = lines[line - 1]
        code = text.split("#", 1)[0]
        for m in re.finditer(r"[^\W\d]\w*", code):
            toks.append((m.start(), m.end(), m.group()))
    for s, e, t in toks:
        if s <= col < e:
            return s, t
    for s, e, t in toks:
        if e == col:
            return s, t
    return None


def _ident_of(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.arg):
        return node.arg
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.name
    if isinstance(node, ast.alias):
        return node.asname or node.name.split(".")[0]
    return None


def find_node(tree, path, line, col, text):
    parents = {}
    found = None
    for n in ast.walk(tree):
        for c in ast.iter_child_nodes(n):
            parents[id(c)] = n
        if found is not None:
            continue
        if not isinstance(n, (ast.Name, ast.Attribute, ast.arg, ast.FunctionDef,
                              ast.AsyncFunctionDef, ast.ClassDef, ast.alias)):
            continue
        if _ident_of(n) == text and name_pos(n, path) == (line, col):
            found = n
        elif (isinstance(n, ast.alias) and n.name.split(".")[0] == text
              and (n.lineno, _char_col(path, n.lineno, n.col_offset)) == (line, col)):
            found = n
    return found, parents


def scope_for_node(tree, node, parents, base_dir, path, cache=None):
    chain = []
    cur = node
    while id(cur) in parents:
        p = parents[id(cur)]
        if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                and any(cur is s for s in p.body):
            chain.append(p)
        cur = p
    key = tuple(id(d) for d in chain)
    if cache is not None and key in cache:
        return cache[key]
    scope = Scope("module", tree, None, base_dir, path=path)
    for d in reversed(chain):
        kind = "class" if isinstance(d, ast.ClassDef) else "function"
        scope = Scope(kind, d, scope, base_dir)
    if cache is not None:
        cache[key] = scope
    return scope


def definitions(cmd, source, path, line, col, follow=False):
    lines = [l[:-1] if l.endswith("\r") else l for l in source.split("\n")]
    if line < 1 or line > len(lines):
        raise UsageError("line %d out of range (file has %d lines)" % (line, len(lines)))
    if col < 0 or col > len(lines[line - 1]):
        raise UsageError("column %d out of range" % col)
    tok = name_token_at(source, lines, line, col)
    if tok is None:
        raise UsageError("no name at cursor position")
    start, text = tok
    if text in KEYWORD_SET:
        if text in ("True", "False", "None"):
            if cmd == "infer":
                return [value_def(builtin_instance(type(ast.literal_eval(text))))]
            return []
        raise UsageError("no name at cursor position (keyword %r)" % text)
    _LINES[path] = lines
    base_dir = os.path.dirname(path)
    tree = tolerant_parse(lines)
    node, parents = find_node(tree, path, line, start, text)
    if node is None:
        return []
    return node_defs(cmd, tree, parents, node, path, text, follow)


def node_defs(cmd, tree, parents, node, path, text, follow=False, scope_cache=None):
    base_dir = os.path.dirname(path)
    scope = scope_for_node(tree, node, parents, base_dir, path, scope_cache)

    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return [value_def(AstFunction(node, scope))]
    if isinstance(node, ast.ClassDef):
        return [value_def(AstClass(node, scope))]

    bindings = None
    if isinstance(node, ast.arg):
        fn = parents.get(id(parents.get(id(node))))
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return []
        fscope = Scope("function", fn, scope, base_dir)
        b = fscope.binding_for_node(node)
        bindings = [b] if b is not None else []
    elif isinstance(node, ast.alias):
        b = scope.binding_for_node(node)
        bindings = [b] if b is not None else []
    elif isinstance(node, ast.Name):
        if isinstance(node.ctx, ast.Store):
            b = scope.binding_for_node(node)
            bindings = [b] if b is not None else []
        else:
            bindings = lookup_bindings(node.id, scope, _pos_start(node))
            if not bindings and NAMESPACES:
                entry = ns_lookup(node.id)
                if entry is not None:
                    return [ns_def(node.id, entry)]
    elif isinstance(node, ast.Attribute):
        if cmd == "infer":
            return [value_def(v) for v in infer_all(node, scope)]
        out = []
        for base in infer_all(node.value, scope):
            if isinstance(base, AstModule):
                ref = base.scope.bindings.get(node.attr)
            else:
                ref = attributes(base).get(node.attr)
            if isinstance(ref, Binding):
                out.extend(binding_defs(ref, node.attr, follow))
            elif ref is not None:
                out.append(value_def(ref))
            else:
                out.extend(value_def(v) for v in get_attr_all(base, node.attr))
        return out
    if bindings is None:
        return []
    if cmd == "goto":
        out = []
        for b in bindings:
            out.extend(binding_defs(b, text, follow))
        return out
    vals = []
    for b in bindings:
        vals.extend(b.values())
    return [value_def(v) for v in dedupe(vals)]


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------

_SKIP_TOKS = (tokenize.NL, tokenize.NEWLINE, tokenize.COMMENT, tokenize.ENDMARKER,
              tokenize.INDENT, tokenize.DEDENT)


def _fmt_param(name, ann, default):
    s = name
    if ann:
        s += ": " + ann
    if default is not None:
        s += "=" + default
    return s


def _unparse(node):
    try:
        return ast.unparse(node)
    except Exception:
        return "..."


def ast_params(node, skip_first):
    """List of (rendered, kind, name) for an AST function definition."""
    a = node.args
    positional = a.posonlyargs + a.args
    defaults = [None] * (len(positional) - len(a.defaults)) + list(a.defaults)
    kinds = ["posonly"] * len(a.posonlyargs) + ["pos"] * len(a.args)
    items = list(zip(positional, defaults, kinds))
    if skip_first and items:
        items = items[1:]
    out = []
    for arg, d, k in items:
        out.append((_fmt_param(arg.arg, arg.annotation and _unparse(arg.annotation),
                               None if d is None else _unparse(d)), k, arg.arg))
    if any(k == "posonly" for _, _, k in items):
        last = max(i for i, (_, _, k) in enumerate(items) if k == "posonly")
        out.insert(last + 1, ("/", "sep", None))
    if a.vararg:
        v = a.vararg
        out.append(("*" + _fmt_param(v.arg, v.annotation and _unparse(v.annotation), None),
                    "var", v.arg))
    elif a.kwonlyargs:
        out.append(("*", "sep", None))
    for arg, d in zip(a.kwonlyargs, a.kw_defaults):
        out.append((_fmt_param(arg.arg, arg.annotation and _unparse(arg.annotation),
                               None if d is None else _unparse(d)), "kwonly", arg.arg))
    if a.kwarg:
        v = a.kwarg
        out.append(("**" + _fmt_param(v.arg, v.annotation and _unparse(v.annotation), None),
                    "varkw", v.arg))
    return out


def runtime_params(obj):
    sig = inspect.signature(obj)
    out = []
    P = inspect.Parameter
    kinds = {P.POSITIONAL_ONLY: "posonly", P.POSITIONAL_OR_KEYWORD: "pos",
             P.VAR_POSITIONAL: "var", P.KEYWORD_ONLY: "kwonly", P.VAR_KEYWORD: "varkw"}
    seen_star = False
    params = list(sig.parameters.values())
    for i, p in enumerate(params):
        k = kinds[p.kind]
        if k == "kwonly" and not seen_star:
            out.append(("*", "sep", None))
            seen_star = True
        ann = None if p.annotation is P.empty else inspect.formatannotation(p.annotation)
        default = None if p.default is P.empty else repr(p.default)
        r = _fmt_param(p.name, ann, default)
        if k == "var":
            r, seen_star = "*" + r, True
        elif k == "varkw":
            r = "**" + r
        out.append((r, k, p.name))
        if k == "posonly" and (i + 1 == len(params) or kinds[params[i + 1].kind] != "posonly"):
            out.append(("/", "sep", None))
    ret = None if sig.return_annotation is P.empty else \
        inspect.formatannotation(sig.return_annotation)
    return out, ret


def param_index(params, call):
    n_pos, kw_seen, star, cur_kw = call
    if star:
        return None
    if cur_kw is not None:
        for i, (_, k, n) in enumerate(params):
            if n == cur_kw and k in ("pos", "kwonly"):
                return i
        for i, (_, k, _) in enumerate(params):
            if k == "varkw":
                return i
        return None
    if kw_seen:
        return None
    pos = [i for i, (_, k, _) in enumerate(params) if k in ("posonly", "pos")]
    if n_pos < len(pos):
        return pos[n_pos]
    for i, (_, k, _) in enumerate(params):
        if k == "var":
            return i
    return None


def _call_context(lines, line, col):
    """(paren_line, paren_col, call_info) of the innermost open call, or None."""
    text = "\n".join(lines[: line - 1] + [lines[line - 1][:col]])
    toks = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            toks.append(tok)
    except (tokenize.TokenError, SyntaxError):
        pass
    toks = [t for t in toks if t.type not in _SKIP_TOKS]
    stack = []
    for i, t in enumerate(toks):
        if t.type == tokenize.OP:
            if t.string in "([{":
                stack.append(i)
            elif t.string in ")]}" and stack:
                stack.pop()
    if not stack:
        return None
    oi = stack[-1]
    if toks[oi].string != "(" or oi == 0:
        return None
    prev = toks[oi - 1]
    if prev.type == tokenize.NAME:
        if prev.string in KEYWORD_SET:
            return None
        if oi >= 2 and toks[oi - 2].string in ("def", "class"):
            return None
    elif prev.string not in (")", "]"):
        return None
    segs, cur, depth = [], [], 0
    for t in toks[oi + 1:]:
        if t.type == tokenize.OP and t.string in "([{":
            depth += 1
        elif t.type == tokenize.OP and t.string in ")]}":
            depth -= 1
        elif depth == 0 and t.type == tokenize.OP and t.string == ",":
            segs.append(cur)
            cur = []
            continue
        cur.append(t)
    n_pos, kw_seen, star = 0, False, False
    for seg in segs:
        if len(seg) >= 2 and seg[0].type == tokenize.NAME and seg[1].string == "=":
            kw_seen = True
        elif seg and seg[0].string in ("*", "**"):
            star = True
        elif seg:
            n_pos += 1
    cur_kw = None
    if len(cur) >= 2 and cur[0].type == tokenize.NAME and cur[1].string == "=":
        cur_kw = cur[0].string
    elif cur and cur[0].string in ("*", "**"):
        star = True
    return toks[oi].start[0], toks[oi].start[1], (n_pos, kw_seen, star, cur_kw)


def _is_bound_method(fn):
    return fn.scope.kind == "class" and \
        "staticmethod" not in {_deco_name(d) for d in fn.node.decorator_list}


def _sig_from_ast(name, fn, call, is_class, docstring):
    params = ast_params(fn.node, _is_bound_method(fn) or is_class)
    desc = "def %s(%s)" % (name, ", ".join(r for r, _, _ in params))
    if fn.node.returns is not None and not is_class:
        desc += " -> " + _unparse(fn.node.returns)
    return {"name": name, "params": [r for r, _, _ in params],
            "index": param_index(params, call), "description": desc,
            "docstring": docstring}, (rel_module_path(fn.scope.path), fn.node.lineno)


def _function_sigs(name, fn, call, is_class=False, docstring=None):
    cands = stub_functions(fn) or [fn]
    out = []
    for c in cands:
        doc = docstring if docstring is not None else (_doc(fn.node) or _doc(c.node))
        out.append(_sig_from_ast(name, c, call, is_class, doc))
    return out


def value_signatures(v, call):
    if isinstance(v, AstFunction):
        return _function_sigs(v.name, v, call)
    if isinstance(v, AstClass):
        init = _class_attrs(v).get("__init__")
        doc = _doc(v.node)
        if isinstance(init, Binding):
            for f in init.values():
                if isinstance(f, AstFunction):
                    return _function_sigs(v.name, f, call, True, doc or _doc(f.node))
        empty = {"name": v.name, "params": [], "index": param_index([], call),
                 "description": "def %s()" % v.name, "docstring": doc}
        return [(empty, (rel_module_path(v.scope.path), v.node.lineno))]
    if isinstance(v, RuntimeObj) and (inspect.isroutine(v.obj) or inspect.isclass(v.obj)):
        try:
            params, ret = runtime_params(v.obj)
        except (TypeError, ValueError):
            return []
        name = getattr(v.obj, "__name__", "")
        desc = "def %s(%s)" % (name, ", ".join(r for r, _, _ in params))
        if ret and not inspect.isclass(v.obj):
            desc += " -> " + ret
        try:
            doc = inspect.getdoc(v.obj) or ""
        except Exception:
            doc = ""
        return [({"name": name, "params": [r for r, _, _ in params],
                  "index": param_index(params, call), "description": desc,
                  "docstring": doc}, ("", 0))]
    return []


def signatures(source, path, line, col):
    lines = [l[:-1] if l.endswith("\r") else l for l in source.split("\n")]
    if line < 1 or line > len(lines):
        raise UsageError("line %d out of range (file has %d lines)" % (line, len(lines)))
    if col < 0 or col > len(lines[line - 1]):
        raise UsageError("column %d out of range" % col)
    _LINES[path] = lines
    ctx = _call_context(lines, line, col)
    if ctx is None:
        return []
    pl, pc, call = ctx
    receiver = extract_receiver(lines[pl - 1][:pc])
    if receiver is None:
        return []
    base_dir = os.path.dirname(path)
    indent = _indent_of(lines[pl - 1])
    tree = tolerant_parse(lines[: pl - 1] + [indent + "pass"] + lines[pl:])
    scope = find_scope(tree, pl, base_dir, path)
    bcol = len(indent.encode("utf-8"))
    for n in ast.walk(receiver):
        if "lineno" in n._attributes:
            n.lineno = n.end_lineno = pl
            n.col_offset = n.end_col_offset = bcol
    out = []
    for v in infer_all(receiver, scope):
        try:
            out.extend(value_signatures(v, call))
        except Exception:
            continue
    out.sort(key=lambda t: t[1])
    result, seen = [], set()
    for sig, _ in out:
        k = json.dumps(sig, sort_keys=True)
        if k not in seen:
            seen.add(k)
            result.append(sig)
    return result


# ---------------------------------------------------------------------------
# References
# ---------------------------------------------------------------------------

_SKIP_DIRS = {"__pycache__", "node_modules", "site-packages", "venv", "env"}


def project_files(root):
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in _SKIP_DIRS)
        for f in files:
            if f.endswith(".py"):
                out.append(os.path.join(d, f))
    return sorted(out)


def _parents_map(tree):
    parents = {}
    for n in ast.walk(tree):
        for c in ast.iter_child_nodes(n):
            parents[id(c)] = n
    return parents


def _is_def_occurrence(node):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                         ast.alias, ast.arg)):
        return True
    if isinstance(node, (ast.Name, ast.Attribute)):
        return isinstance(node.ctx, (ast.Store, ast.Del))
    return False


def _def_keys(defs):
    return {d["full_name"] for d in defs if d and d.get("full_name")}


def references(source, path, line, col, scope_kind):
    lines = [l[:-1] if l.endswith("\r") else l for l in source.split("\n")]
    if line < 1 or line > len(lines):
        raise UsageError("line %d out of range (file has %d lines)" % (line, len(lines)))
    if col < 0 or col > len(lines[line - 1]):
        raise UsageError("column %d out of range" % col)
    tok = name_token_at(source, lines, line, col)
    if tok is None:
        raise UsageError("no name at cursor position")
    start, text = tok
    if text in KEYWORD_SET:
        raise UsageError("no name at cursor position (keyword %r)" % text)
    _LINES[path] = lines
    tree = tolerant_parse(lines)
    node, parents = find_node(tree, path, line, start, text)
    if node is None:
        return []
    cache = {}
    try:
        target = _def_keys(node_defs("goto", tree, parents, node, path, text, False, cache))
    except Exception:
        target = set()
    if not target:
        return [{"module_path": rel_module_path(path), "line": line, "column": start,
                 "is_definition": _is_def_occurrence(node)}]
    if scope_kind == "project":
        files = project_files(_project_root())
        if os.path.abspath(path) not in [os.path.abspath(f) for f in files]:
            files.append(path)
    else:
        files = [path]
    out = []
    for f in files:
        f = os.path.abspath(f)
        if f == path:
            ftree, fparents, fcache = tree, parents, cache
        else:
            flines = read_lines(f)
            if not any(text in l for l in flines):
                continue
            ftree = tolerant_parse(flines)
            fparents = _parents_map(ftree)
            fcache = {}
        for n in ast.walk(ftree):
            if not isinstance(n, (ast.Name, ast.Attribute, ast.arg, ast.FunctionDef,
                                  ast.AsyncFunctionDef, ast.ClassDef, ast.alias)):
                continue
            if _ident_of(n) != text:
                continue
            try:
                keys = _def_keys(node_defs("goto", ftree, fparents, n, f, text, False, fcache))
            except Exception:
                continue
            if not (keys & target):
                continue
            ln, c = name_pos(n, f)
            out.append({"module_path": rel_module_path(f), "line": ln, "column": c,
                        "is_definition": _is_def_occurrence(n)})
    result, seen = [], set()
    for r in sorted(out, key=lambda r: (r["module_path"], r["line"], r["column"])):
        k = (r["module_path"], r["line"], r["column"])
        if k not in seen:
            seen.add(k)
            result.append(r)
    return result


# ---------------------------------------------------------------------------
# Names / search
# ---------------------------------------------------------------------------

def _target_names(t):
    if isinstance(t, ast.Name):
        return [t]
    if isinstance(t, (ast.Tuple, ast.List)):
        out = []
        for e in t.elts:
            out.extend(_target_names(e))
        return out
    if isinstance(t, ast.Starred):
        return _target_names(t.value)
    return []


def collect_defs(tree, path, functions, class_bodies, imports, params):
    """Definition dicts for names defined in `tree`."""
    base_dir = os.path.dirname(path)
    out = []

    def name_def(scope, node, name):
        try:
            b = scope.binding_for_node(node)
            if b is not None:
                ds = binding_defs(b, name)
                if ds and ds[0]:
                    d = dict(ds[0])
                    d["line"], d["column"] = name_pos(node, path)
                    return d
        except Exception:
            pass
        ln, c = name_pos(node, path)
        return mkdef(name, "statement", scope.qualname + "." + name,
                     rel_module_path(path), ln, c, name, "")

    def block(stmts, scope):
        for st in stmts:
            stmt(st, scope)

    def stmt(st, scope):
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(value_def(AstFunction(st, scope)))
            if functions:
                fscope = Scope("function", st, scope, base_dir)
                if params:
                    a = st.args
                    for arg in a.posonlyargs + a.args + a.kwonlyargs + \
                            [x for x in (a.vararg, a.kwarg) if x is not None]:
                        out.append(name_def(fscope, arg, arg.arg))
                block(st.body, fscope)
        elif isinstance(st, ast.ClassDef):
            out.append(value_def(AstClass(st, scope)))
            if class_bodies:
                block(st.body, Scope("class", st, scope, base_dir))
        elif isinstance(st, (ast.Import, ast.ImportFrom)):
            if imports:
                for alias in st.names:
                    if alias.name != "*":
                        out.append(name_def(scope, alias, _ident_of(alias)))
        elif isinstance(st, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = st.targets if isinstance(st, ast.Assign) else [st.target]
            for t in targets:
                for n in _target_names(t):
                    out.append(name_def(scope, n, n.id))
        else:
            if isinstance(st, (ast.For, ast.AsyncFor)):
                for n in _target_names(st.target):
                    out.append(name_def(scope, n, n.id))
            if isinstance(st, (ast.With, ast.AsyncWith)):
                for item in st.items:
                    if item.optional_vars is not None:
                        for n in _target_names(item.optional_vars):
                            out.append(name_def(scope, n, n.id))
            for field in ("body", "orelse", "finalbody"):
                sub = getattr(st, field, None)
                if isinstance(sub, list):
                    block(sub, scope)
            for h in getattr(st, "handlers", []) or []:
                if h.name:
                    out.append(name_def(scope, h, h.name))
                block(h.body, scope)
            for c in getattr(st, "cases", []) or []:
                block(c.body, scope)

    block(tree.body, Scope("module", tree, None, base_dir, path=path))
    return [d for d in out if d]


def names_cmd(source, path, all_scopes):
    lines = [l[:-1] if l.endswith("\r") else l for l in source.split("\n")]
    _LINES[path] = lines
    tree = tolerant_parse(lines)
    defs = collect_defs(tree, path, all_scopes, all_scopes, True, all_scopes)
    out, seen = [], set()
    for d in sorted(defs, key=lambda d: (d["line"], d["column"])):
        k = (d["name"], d["line"], d["column"])
        if k in seen:
            continue
        seen.add(k)
        d = dict(d)
        d["is_definition"] = True
        out.append(d)
    return out


def search_cmd(query):
    q = query.lower()
    results = []
    for f in project_files(_project_root()):
        f = os.path.abspath(f)
        lines = read_lines(f)
        if not any(q in l.lower() for l in lines):
            continue
        tree = tolerant_parse(lines)
        for d in collect_defs(tree, f, False, True, False, False):
            n = d["name"].lower()
            if q not in n:
                continue
            rank = 0 if n == q else (1 if n.startswith(q) else 2)
            d = {k: v for k, v in d.items() if k != "docstring"}
            results.append(((rank, d["module_path"], d["line"], d["column"]), d))
    results.sort(key=lambda t: t[0])
    out, seen = [], set()
    for k, d in results:
        if k in seen:
            continue
        seen.add(k)
        out.append(d)
    return out


# ---------------------------------------------------------------------------
# Refactoring
# ---------------------------------------------------------------------------

def _valid_identifier(name):
    return bool(name) and name.isidentifier() and not keyword.iskeyword(name)


class _Doc:
    """Source text with helpers converting between positions and offsets."""

    def __init__(self, path, text):
        self.path = path
        self.text = text
        self.lines = text.split("\n")
        self.starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                self.starts.append(i + 1)

    def check_pos(self, line, col):
        if line < 1 or line > len(self.lines):
            raise UsageError("line %d out of range (file has %d lines)"
                             % (line, len(self.lines)))
        if col < 0 or col > len(self.lines[line - 1].rstrip("\r")):
            raise UsageError("column %d out of range" % col)

    def offset(self, line, col):
        return self.starts[line - 1] + col

    def char_col(self, line, bcol):
        text = self.lines[line - 1]
        return len(text.encode("utf-8")[:bcol].decode("utf-8", "replace"))

    def span(self, n):
        s = self.offset(n.lineno, self.char_col(n.lineno, n.col_offset))
        e = self.offset(n.end_lineno, self.char_col(n.end_lineno, n.end_col_offset))
        return s, e

    def segment(self, n):
        s, e = self.span(n)
        return self.text[s:e]

    def line_start(self, line):
        return self.starts[line - 1]

    def line_end(self, line):
        """Offset of the end of `line` (before its newline / carriage return)."""
        return self.starts[line - 1] + len(self.lines[line - 1].rstrip("\r"))

    def indent(self, line):
        text = self.lines[line - 1]
        return text[:len(text) - len(text.lstrip(" \t"))]


def _apply_edits(text, edits):
    for s, e, new in sorted(edits, key=lambda t: (t[0], t[1]), reverse=True):
        text = text[:s] + new + text[e:]
    return text


def _change(text, edits):
    return (text, _apply_edits(text, edits), list(edits))


def _line_opcodes(old, new, edits):
    """Line-level opcodes derived from the character edits (or None)."""
    import bisect
    doc = _Doc("", old)
    starts = doc.starts
    start_set = set(starts)

    def line_of(off):
        return bisect.bisect_right(starts, off) - 1

    regions = []
    for s, e, rep in sorted(edits, key=lambda t: (t[0], t[1])):
        if s == e and s in start_set and rep.endswith("\n"):
            rs = re_ = s
        else:
            rs = starts[line_of(s)]
            if e in start_set and e > s:
                re_ = e
            else:
                k = line_of(e)
                re_ = starts[k + 1] if k + 1 < len(starts) else len(old)
        if regions and (rs < regions[-1][1] or (rs == re_ == regions[-1][0] == regions[-1][1])):
            r = regions[-1]
            r[1] = max(r[1], re_)
            r[2].append((s, e, rep))
        else:
            regions.append([rs, re_, [(s, e, rep)]])
    ops = []
    i = j = 0
    pieces = []
    pos = 0
    for rs, re_, eds in regions:
        if rs < pos:
            return None
        pieces.append(old[pos:rs])
        seg_new = _apply_edits(old[rs:re_], [(s - rs, e - rs, t) for s, e, t in eds])
        pieces.append(seg_new)
        pos = re_
        ri1 = len(old[:rs].splitlines(True))
        ri2 = ri1 + len(old[rs:re_].splitlines(True))
        nl = len(seg_new.splitlines(True))
        if ri1 > i:
            ops.append(("equal", i, ri1, j, j + ri1 - i))
            j += ri1 - i
        if ri2 > ri1 or nl:
            tag = "replace" if ri2 > ri1 and nl else ("delete" if ri2 > ri1 else "insert")
            ops.append((tag, ri1, ri2, j, j + nl))
        i, j = ri2, j + nl
    pieces.append(old[pos:])
    if "".join(pieces) != new:
        return None
    a, b = old.splitlines(True), new.splitlines(True)
    if len(a) > i:
        ops.append(("equal", i, len(a), j, len(b)))
    if not ops or ops[-1][2] != len(a) or ops[-1][4] != len(b):
        return None
    return ops


def _parse_strict(doc):
    try:
        return ast.parse(doc.text)
    except (SyntaxError, ValueError) as e:
        raise UsageError("cannot refactor a file with syntax errors: %s" % e)


def _rel(path):
    return rel_module_path(os.path.abspath(path))


def _unified_diff(old_rel, new_rel, old, new, edits=None):
    import difflib
    a = old.splitlines(True)
    b = new.splitlines(True)
    ops = _line_opcodes(old, new, edits) if edits else None

    class _Matcher(difflib.SequenceMatcher):
        def get_opcodes(self):
            return ops if ops is not None else super().get_opcodes()

    def rng(start, stop):
        length = stop - start
        beginning = start + 1
        if length == 1:
            return str(beginning)
        if not length:
            beginning -= 1
        return "%d,%d" % (beginning, length)

    out = []
    for group in _Matcher(None, a, b).get_grouped_opcodes(3):
        if not out:
            out.append("--- a/%s\n+++ b/%s\n" % (old_rel, new_rel))
        first, last = group[0], group[-1]
        out.append("@@ -%s +%s @@\n" % (rng(first[1], last[2]), rng(first[3], last[4])))
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                out.extend(" " + l for l in a[i1:i2])
                continue
            out.extend("-" + l for l in a[i1:i2])
            out.extend("+" + l for l in b[j1:j2])
    text = []
    for l in out:
        if not l.endswith("\n"):
            l += "\n\\ No newline at end of file\n"
        text.append(l)
    return "".join(text)


def _emit_refactor(changes, renames, diff):
    """changes: abs path -> (old, new); renames: abs old path -> abs new path."""

    def moved(p):
        for old, new in renames.items():
            if p == old:
                return new
            if p.startswith(old + os.sep):
                return new + p[len(old):]
        return p

    rel_changes = {}
    for p, ch in changes.items():
        if ch[0] != ch[1]:
            rel_changes[p] = ch
    if not diff:
        out = {
            "changed_files": {_rel(moved(p)): rel_changes[p][1]
                              for p in sorted(rel_changes, key=lambda x: _rel(moved(x)))},
            "renames": {_rel(o): _rel(n) for o, n in sorted(renames.items())},
        }
        return json.dumps(out, separators=(",", ":")) + "\n"
    parts = []
    for o, n in sorted(renames.items()):
        parts.append("rename from %s\nrename to %s\n" % (_rel(o), _rel(n)))
    for p in sorted(rel_changes, key=lambda x: _rel(moved(x))):
        old, new, edits = rel_changes[p]
        parts.append(_unified_diff(_rel(p), _rel(moved(p)), old, new, edits))
    return "".join(parts)


# ----------------------------------------------------------------- rename

def _import_components(doc, tree):
    """Module-name components appearing in import statements.

    Each component is a dict with keys line, col (char), name, parts (dotted
    prefix up to and including the component), level, kind, index, asname.
    """
    toks = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(doc.text).readline):
            if tok.type in (tokenize.NAME, tokenize.OP):
                toks.append(tok)
    except (tokenize.TokenError, SyntaxError):
        pass
    out = []
    for st in ast.walk(tree):
        if not isinstance(st, (ast.Import, ast.ImportFrom)):
            continue
        s, e = (st.lineno, doc.char_col(st.lineno, st.col_offset)), \
            (st.end_lineno, doc.char_col(st.end_lineno, st.end_col_offset))
        ts = [t for t in toks if s <= t.start and t.end <= e]
        if not ts:
            continue
        i = 1
        if isinstance(st, ast.ImportFrom):
            level = 0
            while i < len(ts) and ts[i].string in (".", "..."):
                level += len(ts[i].string)
                i += 1
            mparts = []
            while i < len(ts) and ts[i].string != "import":
                if ts[i].type == tokenize.NAME:
                    mparts.append(ts[i].string)
                    out.append({"line": ts[i].start[0], "col": ts[i].start[1],
                                "name": ts[i].string, "parts": list(mparts),
                                "level": level, "kind": "from_module",
                                "index": len(mparts) - 1, "asname": None})
                i += 1
            i += 1
            names = []
            while i < len(ts):
                t = ts[i]
                if t.type == tokenize.NAME and t.string != "as":
                    if i > 0 and ts[i - 1].string == "as":
                        if names:
                            names[-1]["asname"] = t.string
                    else:
                        names.append({"line": t.start[0], "col": t.start[1],
                                      "name": t.string, "parts": mparts + [t.string],
                                      "level": level, "kind": "from_name",
                                      "index": len(mparts), "asname": None})
                i += 1
            out.extend(names)
        else:
            parts = []
            group = []
            while i < len(ts):
                t = ts[i]
                if t.string == ",":
                    parts, group = [], []
                elif t.string == "as":
                    if i + 1 < len(ts):
                        for g in group:
                            g["asname"] = ts[i + 1].string
                    i += 2
                    continue
                elif t.type == tokenize.NAME:
                    parts.append(t.string)
                    c = {"line": t.start[0], "col": t.start[1], "name": t.string,
                         "parts": list(parts), "level": 0, "kind": "import",
                         "index": len(parts) - 1, "asname": None}
                    group.append(c)
                    out.append(c)
                i += 1
    return out


def _module_identity(comp, base_dir):
    mod = resolve_module(".".join(comp["parts"]), comp["level"], base_dir)
    if not isinstance(mod, AstModule):
        return None
    p = os.path.abspath(mod.path)
    if os.path.basename(p) == "__init__.py":
        p = os.path.dirname(p)
    if not _within_root(p):
        return None
    return p


def _project_sources(extra=None):
    files = [os.path.abspath(f) for f in project_files(_project_root())]
    if extra is not None and os.path.abspath(extra) not in files:
        files.append(os.path.abspath(extra))
    out = {}
    for f in files:
        try:
            out[f] = read_source(f)
        except UsageError:
            continue
    return out


def _replace_name_edits(doc, positions, old, new):
    edits = []
    for line, col in positions:
        if line < 1 or line > len(doc.lines):
            continue
        s = doc.offset(line, col)
        if doc.text[s:s + len(old)] == old:
            edits.append((s, s + len(old), new))
    return edits


def _rename_module(path, comp, target, new_name, sources):
    if os.path.isdir(target):
        new_target = os.path.join(os.path.dirname(target), new_name)
    else:
        new_target = os.path.join(os.path.dirname(target), new_name + ".py")
    if os.path.exists(new_target) or (not os.path.isdir(target) and os.path.isdir(
            os.path.join(os.path.dirname(target), new_name))):
        raise UsageError("cannot rename module: %r already exists" % _rel(new_target))
    old = comp["name"]
    changes = {}
    for f, text in sources.items():
        if old not in text:
            continue
        doc = _Doc(f, text)
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            continue
        base_dir = os.path.dirname(f)
        edits = []
        for c in _import_components(doc, tree):
            if c["name"] != old or _module_identity(c, base_dir) != target:
                continue
            edits.extend(_replace_name_edits(doc, [(c["line"], c["col"])], old, new_name))
            binds = (c["kind"] == "import" and c["index"] == 0) or c["kind"] == "from_name"
            if binds and not c["asname"]:
                lines = [l[:-1] if l.endswith("\r") else l for l in text.split("\n")]
                _LINES[f] = lines
                try:
                    refs = references(text, f, c["line"], c["col"], "file")
                except Exception:
                    refs = []
                pos = [(r["line"], r["column"]) for r in refs
                       if (r["line"], r["column"]) != (c["line"], c["col"])]
                edits.extend(_replace_name_edits(doc, pos, old, new_name))
        if edits:
            uniq = {(s, e): n for s, e, n in edits}
            changes[f] = _change(text, [(s, e, n) for (s, e), n in uniq.items()])
    return changes, {target: new_target}


def _check_collision(defs_by_file, old, new_name):
    for f, positions in defs_by_file.items():
        lines = read_lines(f)
        tree = tolerant_parse(lines)
        base_dir = os.path.dirname(f)
        for line, col in positions:
            node, parents = find_node(tree, f, line, col, old)
            if node is None:
                continue
            scope = scope_for_node(tree, node, parents, base_dir, f)
            if isinstance(node, ast.arg):
                fn = parents.get(id(parents.get(id(node))))
                if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    a = fn.args
                    names = {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs +
                             [x for x in (a.vararg, a.kwarg) if x is not None]}
                    if new_name in names:
                        raise UsageError("name %r already exists in scope" % new_name)
                    scope = Scope("function", fn, scope, base_dir)
            if isinstance(node, ast.Attribute):
                continue
            try:
                bound = new_name in scope.bindings
            except Exception:
                bound = False
            if bound:
                raise UsageError("name %r already exists in scope %s"
                                 % (new_name, scope.qualname or "<module>"))


def rename_cmd(source, path, line, col, new_name):
    if not new_name or not _valid_identifier(new_name):
        raise UsageError("invalid identifier: %r" % (new_name,))
    doc = _Doc(path, source)
    doc.check_pos(line, col)
    lines = [l[:-1] if l.endswith("\r") else l for l in source.split("\n")]
    tok = name_token_at(source, lines, line, col)
    if tok is None or tok[1] in KEYWORD_SET:
        raise UsageError("cursor is not on a name")
    start, old = tok
    if old == new_name:
        raise UsageError("new name is identical to the old name")
    tree = _parse_strict(doc)
    _LINES[path] = lines
    sources = _project_sources(path)
    sources[path] = source

    # Module rename?
    for c in _import_components(doc, tree):
        if (c["line"], c["col"]) == (line, start) and c["name"] == old:
            target = _module_identity(c, os.path.dirname(path))
            if target is not None:
                changes, renames = _rename_module(path, c, target, new_name, sources)
                return changes, renames
            if c["kind"] != "from_name":
                raise UsageError("cannot rename module %r: not part of the project" % old)

    refs = references(source, path, line, col, "project")
    if not any(r["is_definition"] for r in refs):
        raise UsageError("cannot rename %r: no definition found in the project" % old)
    root = _project_root()
    by_file, defs_by_file = {}, {}
    for r in refs:
        f = os.path.abspath(os.path.join(root, r["module_path"]))
        by_file.setdefault(f, []).append((r["line"], r["column"]))
        if r["is_definition"]:
            defs_by_file.setdefault(f, []).append((r["line"], r["column"]))
    _check_collision(defs_by_file, old, new_name)
    changes = {}
    for f, positions in by_file.items():
        text = sources.get(f)
        if text is None:
            text = read_source(f)
        d = _Doc(f, text)
        edits = _replace_name_edits(d, positions, old, new_name)
        if edits:
            changes[f] = _change(text, edits)
    return changes, {}


# ----------------------------------------------------------------- inline

(_P_NAMED, _P_TUPLE, _P_YIELD, _P_TEST, _P_OR, _P_AND, _P_NOT, _P_CMP, _P_BOR,
 _P_BXOR, _P_BAND, _P_SHIFT, _P_ARITH, _P_TERM, _P_FACTOR, _P_POWER, _P_AWAIT,
 _P_ATOM) = range(18)

_BINOP_PREC = {
    ast.Add: _P_ARITH, ast.Sub: _P_ARITH, ast.Mult: _P_TERM, ast.Div: _P_TERM,
    ast.FloorDiv: _P_TERM, ast.Mod: _P_TERM, ast.MatMult: _P_TERM,
    ast.LShift: _P_SHIFT, ast.RShift: _P_SHIFT, ast.BitOr: _P_BOR,
    ast.BitXor: _P_BXOR, ast.BitAnd: _P_BAND, ast.Pow: _P_POWER,
}


def _expr_prec(node, text):
    if isinstance(node, ast.BinOp):
        return _BINOP_PREC[type(node.op)]
    if isinstance(node, ast.UnaryOp):
        return _P_NOT if isinstance(node.op, ast.Not) else _P_FACTOR
    if isinstance(node, ast.BoolOp):
        return _P_AND if isinstance(node.op, ast.And) else _P_OR
    if isinstance(node, ast.Compare):
        return _P_CMP
    if isinstance(node, (ast.IfExp, ast.Lambda)):
        return _P_TEST
    if isinstance(node, ast.NamedExpr):
        return _P_NAMED
    if isinstance(node, (ast.Yield, ast.YieldFrom)):
        return _P_YIELD
    if isinstance(node, ast.Await):
        return _P_AWAIT
    if isinstance(node, ast.Tuple):
        return _P_ATOM if text.lstrip().startswith("(") else _P_TUPLE
    if isinstance(node, ast.Starred):
        return _P_BOR
    return _P_ATOM


def _required_prec(parent, child):
    if isinstance(parent, ast.BinOp):
        p = _BINOP_PREC[type(parent.op)]
        if child is parent.left:
            return p + 1 if isinstance(parent.op, ast.Pow) else p
        return _P_FACTOR if isinstance(parent.op, ast.Pow) else p + 1
    if isinstance(parent, ast.UnaryOp):
        return _P_NOT if isinstance(parent.op, ast.Not) else _P_FACTOR
    if isinstance(parent, ast.BoolOp):
        return (_P_AND if isinstance(parent.op, ast.And) else _P_OR) + 1
    if isinstance(parent, ast.Compare):
        return _P_CMP + 1
    if isinstance(parent, (ast.Attribute, ast.Subscript)) and child is parent.value:
        return _P_ATOM
    if isinstance(parent, ast.Call) and child is parent.func:
        return _P_ATOM
    if isinstance(parent, ast.Await):
        return _P_ATOM
    if isinstance(parent, ast.IfExp):
        return _P_TEST if child is parent.orelse else _P_TEST + 1
    if isinstance(parent, ast.Starred):
        return _P_BOR
    if isinstance(parent, ast.comprehension) and child is not parent.target:
        return _P_OR
    return _P_TEST


def _needs_parens(value, text, parent, child):
    if "\n" in text:
        return True
    if isinstance(value, (ast.NamedExpr, ast.Yield, ast.YieldFrom)):
        return True
    if (isinstance(parent, ast.Attribute) and child is parent.value
            and isinstance(value, ast.Constant)
            and isinstance(value.value, (int, float, complex))
            and not isinstance(value.value, bool)):
        return True
    return _expr_prec(value, text) < _required_prec(parent, child)


def _containing_block(parents, stmt):
    p = parents.get(id(stmt))
    if p is None:
        return None
    for field in ("body", "orelse", "finalbody"):
        lst = getattr(p, field, None)
        if isinstance(lst, list) and any(s is stmt for s in lst):
            return lst
    return None


def inline_cmd(source, path, line, col):
    doc = _Doc(path, source)
    doc.check_pos(line, col)
    lines = [l[:-1] if l.endswith("\r") else l for l in source.split("\n")]
    tok = name_token_at(source, lines, line, col)
    if tok is None or tok[1] in KEYWORD_SET:
        raise UsageError("cursor is not on a name")
    start, name = tok
    tree = _parse_strict(doc)
    _LINES[path] = lines
    node, parents = find_node(tree, path, line, start, name)
    if node is None:
        raise UsageError("cursor is not on a name")
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        raise UsageError("cannot inline a function/class definition")
    try:
        defs = node_defs("goto", tree, parents, node, path, name)
    except Exception:
        defs = []
    if any(d and d.get("type") in ("function", "class") for d in defs):
        raise UsageError("cannot inline a function/class definition")
    refs = references(source, path, line, col, "project")
    root = _project_root()
    def_refs = [r for r in refs if r["is_definition"]]
    use_refs = [r for r in refs if not r["is_definition"]]
    here = rel_module_path(path)
    def_nodes = []
    for r in def_refs:
        if r["module_path"] != here:
            raise UsageError("cannot inline: definition is in another module")
        n, _ = find_node(tree, path, r["line"], r["column"], name)
        def_nodes.append(n)
    if any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
           for n in def_nodes):
        raise UsageError("cannot inline a function/class definition")
    if len(def_nodes) != 1:
        raise UsageError("can only inline a name with exactly one simple assignment")
    target = def_nodes[0]
    assign = parents.get(id(target))
    if not (isinstance(target, ast.Name) and isinstance(assign, ast.Assign)
            and len(assign.targets) == 1 and assign.targets[0] is target):
        raise UsageError("can only inline a simple assignment (name = expression)")
    if not use_refs:
        raise UsageError("name has no references to inline")
    if any(r["module_path"] != here for r in use_refs):
        raise UsageError("cannot inline: name is used in other modules")

    value = assign.value
    vtext = doc.segment(value)
    edits = []
    for r in use_refs:
        n, _ = find_node(tree, path, r["line"], r["column"], name)
        if not isinstance(n, ast.Name) or not isinstance(n.ctx, ast.Load):
            raise UsageError("cannot inline: unsupported use of %r at line %d"
                             % (name, r["line"]))
        parent = parents.get(id(n))
        rep = "(%s)" % vtext if _needs_parens(value, vtext, parent, n) else vtext
        s, e = doc.span(n)
        edits.append((s, e, rep))

    # Remove the definition.
    s, e = doc.span(assign)
    before = doc.text[doc.line_start(assign.lineno):s]
    after = doc.text[e:doc.line_end(assign.end_lineno)]
    block = _containing_block(parents, assign)
    if block is not None and len(block) == 1:
        edits.append((s, e, "pass"))
    elif not before.strip() and (not after.strip() or after.strip().startswith("#")):
        end = doc.line_end(assign.end_lineno)
        if end < len(doc.text):
            end = doc.starts[assign.end_lineno] if assign.end_lineno < len(doc.starts) \
                else len(doc.text)
        edits.append((doc.line_start(assign.lineno), end, ""))
    else:
        m = re.match(r"\s*;\s*", after)
        if m:
            e += m.end()
        edits.append((s, e, ""))
    return {path: _change(source, edits)}, {}


# ----------------------------------------------------------------- extract

def _parse_until(until):
    m = re.fullmatch(r"\s*(\d+)\s*:\s*(\d+)\s*", until or "")
    if not m:
        raise UsageError("--until must be <line>:<col>")
    return int(m.group(1)), int(m.group(2))


def extract_variable_cmd(source, path, line, col, until, name):
    if not _valid_identifier(name or ""):
        raise UsageError("invalid identifier: %r" % (name,))
    doc = _Doc(path, source)
    ul, uc = _parse_until(until)
    doc.check_pos(line, col)
    doc.check_pos(ul, uc)
    s, e = doc.offset(line, col), doc.offset(ul, uc)
    if e <= s:
        raise UsageError("selection is not a complete expression")
    while s < e and doc.text[s].isspace():
        s += 1
    while e > s and doc.text[e - 1].isspace():
        e -= 1
    tree = _parse_strict(doc)
    parents = _parents_map(tree)
    found = None
    rs, re_ = s, e
    for n in ast.walk(tree):
        if not isinstance(n, ast.expr) or isinstance(getattr(n, "ctx", None), (ast.Store, ast.Del)):
            continue
        if isinstance(n, ast.Starred):
            continue
        ns, ne = doc.span(n)
        if (ns, ne) == (s, e):
            found = n
            break
    if found is None:
        sel = doc.text[s:e]
        if sel.startswith("(") and sel.endswith(")"):
            for n in ast.walk(tree):
                if isinstance(n, ast.expr) and not isinstance(
                        getattr(n, "ctx", None), (ast.Store, ast.Del)):
                    ns, ne = doc.span(n)
                    if ns > s and ne < e and not doc.text[s + 1:ns].strip("( \t\n") \
                            and not doc.text[ne:e - 1].strip(") \t\n"):
                        found = n
                        break
    if found is None:
        raise UsageError("selection is not a complete expression")
    cur = found
    while cur is not None and not isinstance(cur, ast.stmt):
        cur = parents.get(id(cur))
    if cur is None:
        raise UsageError("selection is not a complete expression")
    stmt = cur
    indent = doc.indent(stmt.lineno)
    expr_text = doc.text[rs:re_]
    insert = "%s%s = %s\n" % (indent, name, expr_text)
    edits = [(doc.line_start(stmt.lineno), doc.line_start(stmt.lineno), insert),
             (rs, re_, name)]
    return {path: _change(source, edits)}, {}


def _child_blocks(st):
    out = []
    for field in ("body", "orelse", "finalbody"):
        lst = getattr(st, field, None)
        if isinstance(lst, list) and lst and isinstance(lst[0], ast.stmt):
            out.append(lst)
    for h in getattr(st, "handlers", None) or []:
        out.append(h.body)
    for c in getattr(st, "cases", None) or []:
        out.append(c.body)
    return out


def _stmt_first_line(st):
    lines = [st.lineno] + [d.lineno for d in getattr(st, "decorator_list", None) or []]
    return min(lines)


def _find_stmts(block, l1, l2, chain):
    overl = [s for s in block if s.end_lineno >= l1 and _stmt_first_line(s) <= l2]
    if not overl:
        return None
    if all(_stmt_first_line(s) >= l1 and s.end_lineno <= l2 for s in overl):
        return overl, chain
    if len(overl) == 1:
        st = overl[0]
        for sub in _child_blocks(st):
            if sub and _stmt_first_line(sub[0]) <= l2 and sub[-1].end_lineno >= l1:
                res = _find_stmts(sub, l1, l2, chain + [st])
                if res is not None:
                    return res
    return None


class _NameFlow:
    """Name loads/stores of a code fragment, in (approximate) evaluation order."""

    def __init__(self):
        self.events = []
        self.local = []

    def _bound(self, name):
        return any(name in s for s in self.local)

    def visit(self, node):
        m = getattr(self, "v_" + type(node).__name__, None)
        if m is not None:
            m(node)
        else:
            for c in ast.iter_child_nodes(node):
                self.visit(c)

    def visit_all(self, nodes):
        for n in nodes:
            if n is not None:
                self.visit(n)

    def v_Name(self, n):
        if isinstance(n.ctx, ast.Load):
            if not self._bound(n.id):
                self.events.append(("load", n.id, n))
        elif self.local:
            self.local[-1].add(n.id)
        else:
            self.events.append(("store", n.id, n))

    def _store(self, name, node):
        if self.local:
            self.local[-1].add(name)
        else:
            self.events.append(("store", name, node))

    def v_Assign(self, n):
        self.visit(n.value)
        self.visit_all(n.targets)

    def v_AnnAssign(self, n):
        self.visit_all([n.value, n.target])

    def v_AugAssign(self, n):
        self.visit(n.value)
        if isinstance(n.target, ast.Name):
            if not self._bound(n.target.id):
                self.events.append(("load", n.target.id, n.target))
            self._store(n.target.id, n.target)
        else:
            self.visit(n.target)

    def v_NamedExpr(self, n):
        self.visit(n.value)
        if isinstance(n.target, ast.Name):
            # walrus binds in the enclosing (non-comprehension) scope
            self.events.append(("store", n.target.id, n.target))

    def v_For(self, n):
        self.visit(n.iter)
        self.visit(n.target)
        self.visit_all(n.body)
        self.visit_all(n.orelse)

    v_AsyncFor = v_For

    def _comp(self, n, elts):
        gens = n.generators
        self.visit(gens[0].iter)
        self.local.append(set())
        for i, g in enumerate(gens):
            if i:
                self.visit(g.iter)
            for t in ast.walk(g.target):
                if isinstance(t, ast.Name):
                    self.local[-1].add(t.id)
            self.visit_all(g.ifs)
        self.visit_all(elts)
        self.local.pop()

    def v_ListComp(self, n):
        self._comp(n, [n.elt])

    v_SetComp = v_GeneratorExp = v_ListComp

    def v_DictComp(self, n):
        self._comp(n, [n.key, n.value])

    def _args_names(self, a):
        return {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs +
                [x for x in (a.vararg, a.kwarg) if x is not None]}

    def v_Lambda(self, n):
        self.visit_all(n.args.defaults + [d for d in n.args.kw_defaults if d is not None])
        self.local.append(self._args_names(n.args))
        self.visit(n.body)
        self.local.pop()

    def v_FunctionDef(self, n):
        self.visit_all(n.decorator_list)
        self.visit_all(n.args.defaults + [d for d in n.args.kw_defaults if d is not None])
        self._store(n.name, n)
        names = self._args_names(n.args)
        for x in ast.walk(n):
            if isinstance(x, ast.Name) and not isinstance(x.ctx, ast.Load):
                names.add(x.id)
        self.local.append(names)
        self.visit_all(n.body)
        self.local.pop()

    v_AsyncFunctionDef = v_FunctionDef

    def v_ClassDef(self, n):
        self.visit_all(n.decorator_list + n.bases + [k.value for k in n.keywords])
        self._store(n.name, n)
        self.local.append(set())
        self.visit_all(n.body)
        self.local.pop()

    def v_Import(self, n):
        for a in n.names:
            if a.name != "*":
                self._store(a.asname or a.name.split(".")[0], n)

    v_ImportFrom = v_Import

    def v_ExceptHandler(self, n):
        self.visit_all([n.type])
        if n.name:
            self._store(n.name, n)
        self.visit_all(n.body)


def _scope_bound_names(node):
    """Names bound directly in the scope of `node` (function or module)."""
    names = set()
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        names |= _NameFlow()._args_names(node.args)

    def walk(n):
        for c in ast.iter_child_nodes(n):
            if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(c.name)
                for d in c.decorator_list:
                    walk(d)
                continue
            if isinstance(c, (ast.Lambda, ast.ListComp, ast.SetComp, ast.GeneratorExp,
                              ast.DictComp)):
                continue
            if isinstance(c, ast.Name) and not isinstance(c.ctx, ast.Load):
                names.add(c.id)
            elif isinstance(c, (ast.Import, ast.ImportFrom)):
                for a in c.names:
                    if a.name != "*":
                        names.add(a.asname or a.name.split(".")[0])
            elif isinstance(c, ast.ExceptHandler) and c.name:
                names.add(c.name)
            walk(c)

    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        for st in node.body:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(st.name)
            else:
                walk(ast.Module(body=[st], type_ignores=[]))
    else:
        walk(node)
    return names


def _check_jumps(stmts):
    def visit(n, in_loop):
        for c in ast.iter_child_nodes(n):
            if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                              ast.Lambda)):
                continue
            if isinstance(c, ast.Return):
                raise UsageError("cannot extract code containing a return statement")
            if isinstance(c, (ast.Yield, ast.YieldFrom)):
                raise UsageError("cannot extract code containing yield")
            if isinstance(c, (ast.Break, ast.Continue)) and not in_loop:
                raise UsageError("cannot extract break/continue outside its loop")
            visit(c, in_loop or isinstance(c, (ast.For, ast.AsyncFor, ast.While)))
    visit(ast.Module(body=list(stmts), type_ignores=[]), False)


def extract_function_cmd(source, path, line, col, until, name):
    if not _valid_identifier(name or ""):
        raise UsageError("invalid identifier: %r" % (name,))
    doc = _Doc(path, source)
    ul, uc = _parse_until(until)
    doc.check_pos(line, col)
    doc.check_pos(ul, uc)
    if (ul, uc) <= (line, col):
        raise UsageError("selection must span one or more complete statements")
    first_text = doc.lines[line - 1]
    last_text = doc.lines[ul - 1].rstrip("\r")
    if first_text[:col].strip():
        raise UsageError("selection must span one or more complete statements")
    rest = last_text[uc:].strip()
    if rest and not rest.startswith("#"):
        raise UsageError("selection must span one or more complete statements")
    tree = _parse_strict(doc)
    res = _find_stmts(tree.body, line, ul, [])
    if res is None:
        raise UsageError("selection must span one or more complete statements")
    stmts, chain = res
    first, last = stmts[0], stmts[-1]
    if col > doc.char_col(first.lineno, first.col_offset) and _stmt_first_line(first) == line:
        raise UsageError("selection must span one or more complete statements")
    _check_jumps(stmts)

    func = None
    for st in reversed(chain):
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func = st
            break
    funcs = [st for st in chain if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))]

    flow = _NameFlow()
    flow.visit_all(stmts)
    if funcs:
        outside = set()
        for f in funcs:
            outside |= _scope_bound_names(f)
    else:
        outside = _scope_bound_names(tree)
    assigned, params = set(), []
    stored_order = []
    for kind, n, _node in flow.events:
        if kind == "store":
            assigned.add(n)
            if n not in stored_order:
                stored_order.append(n)
        elif n not in assigned and n not in params and n in outside:
            params.append(n)
    first_pos = {}
    for kind, n, node in flow.events:
        if kind == "load" and n in params and hasattr(node, "lineno"):
            p = (node.lineno, node.col_offset)
            if n not in first_pos or p < first_pos[n]:
                first_pos[n] = p
    params.sort(key=lambda n: first_pos.get(n, (0, 0)))

    first_line = _stmt_first_line(first)
    sel_end = (last.end_lineno, last.end_col_offset)
    scope_node = func if func is not None else tree
    used_after = set()
    for n in ast.walk(scope_node):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) \
                and (n.lineno, n.col_offset) >= sel_end:
            used_after.add(n.id)
    # Names read again on a later loop iteration also count as used after.
    for st in chain:
        if isinstance(st, (ast.For, ast.AsyncFor, ast.While)):
            for n in ast.walk(st):
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) \
                        and n.lineno < first_line:
                    used_after.add(n.id)
    returns = [n for n in stored_order if n in used_after]

    is_async = any(isinstance(n, ast.Await) for st in stmts for n in ast.walk(st))
    body_indent = doc.indent(first.lineno)

    # Insertion point.
    if func is not None:
        anchor = func
        idx = chain.index(func)
        while idx > 0 and isinstance(chain[idx - 1], ast.ClassDef):
            idx -= 1
            anchor = chain[idx]
        ins_line = _stmt_first_line(anchor)
        def_indent = doc.indent(ins_line)
        sep = "\n\n" if not def_indent else "\n"
    else:
        ins_line = first_line
        def_indent = body_indent
        sep = "\n\n" if not def_indent else "\n"

    new_indent = def_indent + "    "
    body_lines = []
    for i in range(first_line, last.end_lineno + 1):
        text = doc.lines[i - 1].rstrip("\r")
        if text.startswith(body_indent):
            text = text[len(body_indent):]
        elif not text.strip():
            text = ""
        else:
            text = text.lstrip()
        body_lines.append(new_indent + text if text else "")
    if returns:
        body_lines.append(new_indent + "return " + ", ".join(returns))
    header = "%s%sdef %s(%s):" % (def_indent, "async " if is_async else "", name,
                                  ", ".join(params))
    def_text = "\n".join([header] + body_lines) + "\n" + sep

    call = "%s(%s)" % (name, ", ".join(params))
    if is_async:
        call = "await " + call
    if returns:
        call = ", ".join(returns) + " = " + call
    call_text = body_indent + call

    edits = [
        (doc.line_start(first_line), doc.line_end(last.end_lineno), call_text),
        (doc.line_start(ins_line), doc.line_start(ins_line), def_text),
    ]
    return {path: _change(source, edits)}, {}


# ----------------------------------------------------------------- errors

_SPURIOUS_PREFIX_ERRORS = ("never closed", "unexpected EOF", "expected an indented block",
                           "unterminated triple-quoted", "incomplete input")


def _compile_error(text, path):
    """Return an error dict for the first error the compiler reports, or None."""
    try:
        compile(text, path, "exec", dont_inherit=True)
        return None
    except SyntaxError as e:
        lines = text.split("\n")
        line = e.lineno if isinstance(e.lineno, int) and e.lineno > 0 else 1
        line = min(line, max(len(lines), 1))
        col = (e.offset - 1) if isinstance(e.offset, int) and e.offset > 0 else 0
        end_line = e.end_lineno if isinstance(getattr(e, "end_lineno", None), int) \
            and e.end_lineno > 0 else line
        end_col = (e.end_offset - 1) if isinstance(getattr(e, "end_offset", None), int) \
            and e.end_offset > 0 else col
        if (end_line, end_col) < (line, col):
            end_line, end_col = line, col
        return {"line": line, "column": col, "until_line": end_line,
                "until_column": end_col, "message": e.msg or "invalid syntax"}
    except ValueError as e:
        return {"line": 1, "column": 0, "until_line": 1, "until_column": 0,
                "message": str(e) or "invalid source"}


def _first_error(lines, path):
    err = _compile_error("\n".join(lines), path)
    while err is not None and err["line"] > 1:
        prefix = lines[:err["line"] - 1]
        perr = _compile_error("\n".join(prefix) + "\n", path)
        if perr is None or perr["line"] >= err["line"] or \
                any(s in perr["message"] for s in _SPURIOUS_PREFIX_ERRORS):
            break
        err = perr
    return err


def errors_cmd(source, path):
    lines = source.split("\n")
    found = []
    last = 0
    for _ in range(50):
        err = _first_error(lines, path)
        if err is None or err["line"] <= last:
            break
        found.append(err)
        last = max(err["line"], err["until_line"])
        if last > len(lines):
            break
        # Neutralise the offending line(s) and look for further errors.
        indent = lines[err["line"] - 1][:len(lines[err["line"] - 1])
                                         - len(lines[err["line"] - 1].lstrip())]
        nxt = next((l for l in lines[last:] if l.strip()), "")
        nind = len(nxt) - len(nxt.lstrip())
        filler = indent + ("if 1:" if nind > len(indent) else "pass")
        for i in range(err["line"] - 1, last):
            lines[i] = filler if i == err["line"] - 1 else ""
    found.sort(key=lambda e: (e["line"], e["column"]))
    return found


# ---------------------------------------------------------------------------
# Environments
# ---------------------------------------------------------------------------

_ENV_SCRIPT = (
    "import json, sys, platform\n"
    "print(json.dumps({'version': platform.python_version(),"
    " 'is_virtualenv': sys.prefix != getattr(sys, 'base_prefix', sys.prefix),"
    " 'prefix': sys.prefix, 'sys_path': [p for p in sys.path if isinstance(p, str)]}))\n"
)


def query_env(executable):
    """Run `executable` to collect environment details; None if not a Python."""
    import subprocess
    if not executable or not os.path.isfile(executable) or not os.access(executable, os.X_OK):
        return None
    try:
        r = subprocess.run([executable, "-c", _ENV_SCRIPT], capture_output=True, text=True,
                           timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if r.returncode != 0:
        return None
    try:
        info = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    if not isinstance(info, dict) or not isinstance(info.get("version"), str):
        return None
    info["executable"] = os.path.abspath(executable)
    return info


def _env_record(info):
    return {"executable": info["executable"], "version": info["version"],
            "is_virtualenv": bool(info["is_virtualenv"])}


def _version_key(v):
    nums = [int(x) for x in re.findall(r"\d+", v)[:3]]
    return tuple(nums + [0] * (3 - len(nums)))


def _sort_envs(envs):
    envs.sort(key=lambda e: (tuple(-x for x in _version_key(e["version"])), e["executable"]))
    return envs


def _python_candidates():
    names = ["python", "python3"] + ["python3.%d" % i for i in range(0, 30)]
    dirs = []
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if d and d not in dirs:
            dirs.append(d)
    for d in ("/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"):
        if d not in dirs:
            dirs.append(d)
    out = [sys.executable] if sys.executable else []
    for d in dirs:
        for n in names:
            for exe in (n, n + ".exe") if os.name == "nt" else (n,):
                p = os.path.join(d, exe)
                if os.path.isfile(p):
                    out.append(p)
    return out


def env_list_cmd():
    seen = set()
    envs = []
    for cand in _python_candidates():
        try:
            real = os.path.normcase(os.path.realpath(cand))
        except OSError:
            continue
        if real in seen:
            continue
        seen.add(real)
        info = query_env(real)
        if info is None:
            continue
        info["executable"] = os.path.realpath(cand)
        envs.append(_env_record(info))
    return _sort_envs(envs)


def _venv_python(d):
    if os.name == "nt":
        p = os.path.join(d, "Scripts", "python.exe")
    else:
        p = os.path.join(d, "bin", "python")
    return p if os.path.isfile(p) else None


def find_virtualenvs_cmd(path=None, project=None):
    candidates = []

    def subdirs(d):
        try:
            entries = sorted(os.listdir(d))
        except OSError:
            return []
        return [os.path.join(d, e) for e in entries if os.path.isdir(os.path.join(d, e))]

    if path is not None:
        candidates.extend(subdirs(path))
    candidates.extend(subdirs(os.path.join(os.path.expanduser("~"), ".virtualenvs")))
    for base in (os.getcwd(), project or os.getcwd()):
        for n in (".venv", "venv"):
            candidates.append(os.path.join(base, n))
    seen = set()
    envs = []
    for d in candidates:
        exe = _venv_python(d)
        if exe is None:
            continue
        key = os.path.normcase(os.path.join(os.path.realpath(d), os.path.relpath(exe, d)))
        if key in seen:
            continue
        seen.add(key)
        info = query_env(exe)
        if info is None or not info["is_virtualenv"]:
            continue
        envs.append(_env_record(info))
    return _sort_envs(envs)


def env_info_cmd(executable=None):
    import shutil
    if executable is None:
        executable = shutil.which("python3") or shutil.which("python") or sys.executable
    elif not os.path.isfile(executable) and os.sep not in executable:
        executable = shutil.which(executable) or executable
    info = query_env(executable)
    if info is None:
        raise UsageError("not a valid Python executable: %s" % executable)
    rec = _env_record(info)
    rec["prefix"] = info.get("prefix", "")
    rec["sys_path"] = info.get("sys_path", [])
    return rec


# ---------------------------------------------------------------------------
# Project configuration
# ---------------------------------------------------------------------------

CONFIG_DEFAULTS = {"environment_path": "", "sys_path": [], "added_sys_path": [],
                   "smart_sys_path": True}


def _config_path(root):
    return os.path.join(root, ".sith", "project.json")


def load_project_config(root):
    p = _config_path(root)
    if not os.path.isfile(p):
        return {}
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _split_paths(v):
    return [x for x in v.split(",") if x != ""]


def project_init_cmd(root, opts):
    if not os.path.isdir(root):
        raise UsageError("not a directory: %s" % root)
    cfg = dict(CONFIG_DEFAULTS)
    cfg.update(load_project_config(root))
    if "environment" in opts:
        cfg["environment_path"] = opts["environment"]
    if "sys_path" in opts:
        cfg["sys_path"] = _split_paths(opts["sys_path"])
    if "added_sys_path" in opts:
        cfg["added_sys_path"] = _split_paths(opts["added_sys_path"])
    d = os.path.join(root, ".sith")
    try:
        os.makedirs(d, exist_ok=True)
        with open(_config_path(root), "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")
    except OSError as e:
        raise UsageError("cannot write project config: %s" % e)
    return cfg


def _parse_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.lower() in ("true", "false"):
        return v.lower() == "true"
    raise UsageError("invalid boolean value: %r" % (v,))


def parse_settings(items):
    out = {}
    for it in items:
        if "=" not in it:
            raise UsageError("invalid --setting %r (expected key=value)" % it)
        k, v = it.split("=", 1)
        k = k.strip()
        if k not in SETTINGS:
            raise UsageError("unknown setting: %s" % k)
        out[k] = _parse_bool(v.strip())
    return out


def configure(root, cli_settings):
    """Apply defaults < project config < CLI settings; compute import roots."""
    global SEARCH_ROOTS
    cfg = load_project_config(root)
    for k in SETTINGS:
        if k in cfg:
            try:
                SETTINGS[k] = _parse_bool(cfg[k])
            except UsageError:
                pass
    SETTINGS.update(cli_settings)

    def paths(v):
        if not isinstance(v, list):
            return []
        return [os.path.abspath(os.path.join(root, os.path.expanduser(p)))
                for p in v if isinstance(p, str) and p]

    explicit = paths(cfg.get("sys_path"))
    added = paths(cfg.get("added_sys_path"))
    if explicit:
        roots = explicit
    elif SETTINGS["smart_sys_path"]:
        roots = [os.path.abspath(root)]
    else:
        roots = []
    result = []
    for r in roots + added:
        if r not in result:
            result.append(r)
    SEARCH_ROOTS = result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

USAGE = ("usage: sith.py complete <file> <line> <col> [--fuzzy] [--project <dir>] | "
         "sith.py infer <file> <line> <col> [--project <dir>] | "
         "sith.py goto <file> <line> <col> [--follow-imports] [--project <dir>] | "
         "sith.py signatures <file> <line> <col> [--project <dir>] | "
         "sith.py references <file> <line> <col> [--scope file|project] [--project <dir>] | "
         "sith.py search <query> [--project <dir>] | "
         "sith.py names <file> [--all-scopes] [--project <dir>] | "
         "sith.py rename <file> <line> <col> --new-name <name> [--diff] [--project <dir>] | "
         "sith.py inline <file> <line> <col> [--diff] [--project <dir>] | "
         "sith.py extract-variable <file> <line> <col> --until <line>:<col> --name <name> "
         "[--diff] [--project <dir>] | "
         "sith.py extract-function <file> <line> <col> --until <line>:<col> --name <name> "
         "[--diff] [--project <dir>] | "
         "sith.py errors <file> | "
         "sith.py context <file> <line> <col> [--project <dir>] | "
         "sith.py env list | sith.py env find-virtualenvs [--path <dir>] | "
         "sith.py env info [<executable>] | "
         "sith.py project init [<dir>] [--environment <exe>] [--sys-path <p,...>] "
         "[--added-sys-path <p,...>]  "
         "(analysis commands accept --interpreter [--namespaces <file>]; "
         "all accept --setting key=value)")

_REFACTOR_CMDS = ("rename", "inline", "extract-variable", "extract-function")
_POS_CMDS = ("complete", "infer", "goto", "signatures", "references",
             "context") + _REFACTOR_CMDS
_INTERP = {"interpreter", "namespaces"}
_ALLOWED_FLAGS = {
    "complete": {"fuzzy"} | _INTERP, "infer": set(_INTERP), "goto": {"follow"} | _INTERP,
    "signatures": set(_INTERP), "context": set(),
    "references": {"scope"}, "search": set(), "names": {"all_scopes"},
    "rename": {"new_name", "diff"}, "inline": {"diff"},
    "extract-variable": {"until", "name", "diff"},
    "extract-function": {"until", "name", "diff"},
    "errors": set(),
}


def read_source(path):
    if not os.path.isfile(path):
        raise UsageError("not a regular file: %s" % path)
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        raise UsageError("cannot read %s: %s" % (path, e))
    try:
        source = data.decode("utf-8")
    except UnicodeDecodeError:
        raise UsageError("file is not valid UTF-8: %s" % path)
    if source.startswith("﻿"):
        source = source[1:]
    return source


def parse_args(argv):
    opts = {}
    args = []
    i = 0
    flags = {"--fuzzy": "fuzzy", "--follow-imports": "follow", "--all-scopes": "all_scopes",
             "--diff": "diff", "--interpreter": "interpreter"}
    valued = {"--project": "project", "--scope": "scope", "--new-name": "new_name",
              "--until": "until", "--name": "name", "--namespaces": "namespaces",
              "--path": "path", "--environment": "environment", "--sys-path": "sys_path",
              "--added-sys-path": "added_sys_path"}
    settings = []
    while i < len(argv):
        a = argv[i]
        if a == "--setting":
            if i + 1 >= len(argv):
                raise UsageError(USAGE)
            settings.append(argv[i + 1])
            i += 2
            continue
        if a in valued:
            if i + 1 >= len(argv):
                raise UsageError(USAGE)
            opts[valued[a]] = argv[i + 1]
            i += 2
            continue
        if a in flags:
            opts[flags[a]] = True
        else:
            args.append(a)
        i += 1
    if settings:
        opts["setting"] = settings
    return args, opts


def _emit(out):
    sys.stdout.write(json.dumps(out, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def env_main(args, opts):
    extra = {k for k in opts if k not in ("setting", "project", "path")}
    sub = args[1] if len(args) > 1 else None
    if sub == "list" and len(args) == 2 and not extra and "path" not in opts:
        _emit({"environments": env_list_cmd()})
    elif sub == "find-virtualenvs" and len(args) == 2 and not extra:
        path = opts.get("path")
        if path is not None and not os.path.isdir(path):
            raise UsageError("not a directory: %s" % path)
        project = opts.get("project")
        _emit({"environments": find_virtualenvs_cmd(
            os.path.abspath(path) if path else None,
            os.path.abspath(project) if project else None)})
    elif sub == "info" and len(args) in (2, 3) and not extra and "path" not in opts:
        _emit(env_info_cmd(args[2] if len(args) == 3 else None))
    else:
        raise UsageError(USAGE)


def project_main(args, opts):
    allowed = {"environment", "sys_path", "added_sys_path", "setting"}
    if len(args) < 2 or args[1] != "init" or len(args) > 3 or set(opts) - allowed:
        raise UsageError(USAGE)
    root = os.path.abspath(args[2] if len(args) == 3 else os.getcwd())
    _emit({"config": project_init_cmd(root, opts)})


def main(argv):
    global PROJECT_ROOT
    global NAMESPACES
    args, opts = parse_args(list(argv))
    cli_settings = parse_settings(opts.get("setting", []))
    if "namespaces" in opts and not opts.get("interpreter"):
        raise UsageError("--namespaces requires --interpreter")
    if args and args[0] == "env":
        return env_main(args, opts)
    if args and args[0] == "project":
        return project_main(args, opts)
    if not args or args[0] not in _ALLOWED_FLAGS:
        raise UsageError(USAGE)
    cmd = args[0]
    used = {k for k in opts if k not in ("project", "setting")}
    if used - _ALLOWED_FLAGS[cmd]:
        raise UsageError(USAGE)
    nargs = 4 if cmd in _POS_CMDS else 2
    if len(args) != nargs:
        raise UsageError(USAGE)
    project = opts.get("project")
    if project is not None and not os.path.isdir(project):
        raise UsageError("project root is not a directory: %s" % project)
    scope_kind = opts.get("scope", "file")
    if scope_kind not in ("file", "project"):
        raise UsageError("--scope must be 'file' or 'project'")

    if opts.get("interpreter") and "namespaces" in opts:
        NAMESPACES = load_namespaces(opts["namespaces"])

    if cmd == "search":
        PROJECT_ROOT = os.path.abspath(project) if project else os.getcwd()
        configure(PROJECT_ROOT, cli_settings)
        out = {"definitions": search_cmd(args[1])}
    else:
        path = args[1]
        line = col = None
        if nargs == 4:
            try:
                line = int(args[2])
                col = int(args[3])
            except ValueError:
                raise UsageError("line and col must be integers")
        source = read_source(path)
        abspath = os.path.abspath(path)
        base_dir = os.path.dirname(abspath)
        PROJECT_ROOT = os.path.abspath(project) if project else base_dir
        configure(PROJECT_ROOT, cli_settings)
        if cmd in _REFACTOR_CMDS:
            if cmd == "rename":
                if "new_name" not in opts:
                    raise UsageError("rename requires --new-name")
                changes, renames = rename_cmd(source, abspath, line, col, opts["new_name"])
            elif cmd == "inline":
                changes, renames = inline_cmd(source, abspath, line, col)
            else:
                if "until" not in opts or "name" not in opts:
                    raise UsageError("%s requires --until and --name" % cmd)
                fn = extract_variable_cmd if cmd == "extract-variable" else extract_function_cmd
                changes, renames = fn(source, abspath, line, col, opts["until"], opts["name"])
            text = _emit_refactor(changes, renames, opts.get("diff", False))
            sys.stdout.write(text)
            sys.stdout.flush()
            return
        if cmd == "errors":
            out = {"errors": errors_cmd(source, abspath)}
        elif cmd == "context":
            out = {"context": context_cmd(source, abspath, line, col)}
        elif cmd == "complete":
            out = {"completions": complete(source, line, col, opts.get("fuzzy", False),
                                           base_dir, abspath)}
        elif cmd in ("infer", "goto"):
            out = {"definitions": finalize(definitions(cmd, source, abspath, line, col,
                                                       opts.get("follow", False)))}
        elif cmd == "signatures":
            out = {"signatures": signatures(source, abspath, line, col)}
        elif cmd == "references":
            out = {"references": references(source, abspath, line, col, scope_kind)}
        else:
            out = {"definitions": names_cmd(source, abspath, opts.get("all_scopes", False))}
    _emit(out)


if __name__ == "__main__":
    # Do not let the tool's own directory shadow standard-library modules.
    _here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path
                   if os.path.abspath(p or os.getcwd()) != _here]
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
    try:
        main(sys.argv[1:])
    except UsageError as e:
        sys.stderr.write("error: %s\n" % e)
        sys.exit(1)
    sys.exit(0)
