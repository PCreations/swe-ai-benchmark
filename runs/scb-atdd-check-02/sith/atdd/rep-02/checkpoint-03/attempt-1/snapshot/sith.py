#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool (autocompletion, inference, navigation)."""

import argparse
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
import types
import warnings

KEYWORDS = list(keyword.kwlist)
KEYWORD_SET = set(KEYWORDS)
MAX_DEPTH = 30


class SithError(Exception):
    pass


STDLIB_NAMES = set(getattr(sys, "stdlib_module_names", ())) | set(sys.builtin_module_names)


# --------------------------------------------------------------------------- parsing


def _indent_of(line):
    return line[: len(line) - len(line.lstrip(" \t"))]


def parse_tolerant(lines, cursor_line=None):
    """Parse a list of source lines, repairing syntax errors line by line.

    ``cursor_line`` (1-based), if given, is replaced by a ``pass`` statement
    with the same indentation so that partially typed code does not break
    the parse and the enclosing block is preserved.
    """
    lines = list(lines)
    if cursor_line is not None and 1 <= cursor_line <= len(lines):
        lines[cursor_line - 1] = _indent_of(lines[cursor_line - 1]) + "pass"
    attempts = {}
    for _ in range(200):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                return ast.parse("\n".join(lines))
        except (SyntaxError, ValueError) as exc:
            lineno = getattr(exc, "lineno", None)
            if not lineno or lineno < 1 or lineno > len(lines):
                break
            idx = lineno - 1
            count = attempts.get(idx, 0)
            attempts[idx] = count + 1
            if count == 0:
                lines[idx] = _indent_of(lines[idx]) + "pass"
            elif count == 1:
                lines[idx] = ""
            else:
                # Give up on everything from this line onwards.
                lines = lines[:idx]
    # Fallback: only the code before the cursor, then progressively less.
    limit = (cursor_line - 1) if cursor_line else len(lines)
    lines = lines[:limit]
    while lines:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                return ast.parse("\n".join(lines))
        except (SyntaxError, ValueError):
            lines = lines[:-1]
    return ast.parse("")


# --------------------------------------------------------------------------- model

SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
FUNC_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)


class Binding:
    """A name binding found in source or at runtime."""

    __slots__ = ("kind", "node", "ctx", "value", "lineno", "extra", "name", "pos")

    def __init__(self, kind, node=None, ctx=None, value=None, lineno=0, extra=None, name=None, pos=None):
        self.kind = kind  # def, class, assign, import, importfrom, param, runtime, star, keyword
        self.node = node
        self.ctx = ctx
        self.value = value
        self.lineno = lineno
        self.extra = extra
        self.name = name
        self.pos = pos  # (line, col) of the bound identifier


class Val:
    """An inferred value."""

    __slots__ = ("kind", "obj", "ctx")

    def __init__(self, kind, obj, ctx=None):
        # kinds: module_rt, module_static, class_rt, class_static,
        #        instance_rt, instance_static, function_rt, function_static
        self.kind = kind
        self.obj = obj
        self.ctx = ctx

    def key(self):
        return (self.kind, id(self.obj))


def _annotate(node, scope):
    for child in ast.iter_child_nodes(node):
        child._sith_scope = scope
        _annotate(child, child if isinstance(child, SCOPE_NODES) else scope)


class ModuleCtx:
    def __init__(self, tree, path, analyzer, lines=None):
        self.tree = tree
        self.path = path
        self.directory = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
        self.analyzer = analyzer
        self.lines = lines or []
        self._globals = None
        self._all_bindings = None
        tree._sith_scope = None
        _annotate(tree, tree)

    def globals(self, limit=None):
        if limit is None:
            if self._globals is None:
                self._globals = {}
                collect_body(self.tree.body, self, self._globals, None)
            return self._globals
        out = {}
        collect_body(self.tree.body, self, out, limit)
        return out

    def line_text(self, lineno):
        if 1 <= lineno <= len(self.lines):
            return self.lines[lineno - 1]
        return ""

    # ---- naming

    def rel_path(self):
        root = self.analyzer.root
        p = os.path.abspath(self.path)
        try:
            rel = os.path.relpath(p, root)
        except ValueError:
            return p.replace(os.sep, "/")
        return rel.replace(os.sep, "/")

    def module_name(self):
        rel = self.rel_path()
        if rel.startswith(".."):
            rel = os.path.basename(rel)
        if rel.endswith(".py"):
            rel = rel[:-3]
        parts = [p for p in rel.replace("\\", "/").split("/") if p]
        if len(parts) > 1 and parts[-1] == "__init__":
            parts = parts[:-1]
        return ".".join(parts)

    def qualname(self, scope):
        """Qualified name of a scope node (module, class, function)."""
        names = []
        while scope is not None and not isinstance(scope, ast.Module):
            names.append(scope.name)
            scope = getattr(scope, "_sith_scope", None)
        names.append(self.module_name())
        return ".".join(reversed(names))

    def all_bindings(self):
        if self._all_bindings is None:
            out = []
            for node in ast.walk(self.tree):
                if isinstance(node, ast.stmt):
                    d = {}
                    collect_stmt(node, self, d, None, recurse=False, keep_aug=True)
                    out.extend(d.values())
                    for case in getattr(node, "cases", None) or []:
                        out.extend(_pattern_bindings(case.pattern, node, self).values())
                if isinstance(node, FUNC_NODES) or isinstance(node, ast.Lambda):
                    out.extend(collect_params(node, self, {}).values())
                if isinstance(node, ast.ExceptHandler) and node.name:
                    out.append(_handler_binding(node, self))
            self._all_bindings = out
        return self._all_bindings


def val_from_obj(obj):
    if inspect.ismodule(obj):
        return Val("module_rt", obj)
    if inspect.isclass(obj):
        return Val("class_rt", obj)
    if inspect.isroutine(obj):
        return Val("function_rt", obj)
    return Val("instance_rt", type(obj))


# --------------------------------------------------------------------------- collecting


def _target_names(target):
    if isinstance(target, ast.Name):
        yield target
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            yield from _target_names(elt)
    elif isinstance(target, ast.Starred):
        yield from _target_names(target.value)


def _bind(out, name, binding):
    binding.name = name
    out[name] = binding


def _find_word(ctx, lineno, word, start, pattern=None):
    text = ctx.line_text(lineno) if ctx is not None else ""
    if pattern is None:
        pattern = r"(?<![\w])(" + re.escape(word) + r")(?![\w])"
    m = re.compile(pattern).search(text, start)
    if m:
        return (lineno, m.start(1))
    return None


def _def_name_pos(ctx, node):
    kw = "class" if isinstance(node, ast.ClassDef) else "def"
    pat = r"\b" + kw + r"\s+(" + re.escape(node.name) + r")\b"
    for ln in range(node.lineno, (node.end_lineno or node.lineno) + 1):
        p = _find_word(ctx, ln, node.name, node.col_offset if ln == node.lineno else 0, pat)
        if p:
            return p
        if ctx is None or not ctx.lines:
            break
    return (node.lineno, node.col_offset)


def _alias_pos(alias, ctx, bound_name):
    if getattr(alias, "lineno", None) is None:
        return None
    if alias.asname:
        if alias.end_lineno == alias.lineno:
            return (alias.end_lineno, alias.end_col_offset - len(alias.asname))
        return _find_word(ctx, alias.end_lineno, alias.asname, 0)
    return (alias.lineno, alias.col_offset)


def _handler_binding(handler, ctx):
    pos = None
    for ln in range(handler.lineno, (handler.end_lineno or handler.lineno) + 1):
        pos = _find_word(ctx, ln, handler.name, 0, r"\bas\s+(" + re.escape(handler.name) + r")\b")
        if pos:
            break
    b = Binding("assign", handler, ctx, lineno=handler.lineno, pos=pos or (handler.lineno, handler.col_offset))
    b.name = handler.name
    return b


def _pattern_bindings(pattern, stmt, ctx):
    out = {}
    for sub in ast.walk(pattern):
        name = getattr(sub, "name", None)
        if isinstance(name, str):
            pos = _find_word(ctx, sub.lineno, name, sub.col_offset) or (sub.lineno, sub.col_offset)
            _bind(out, name, Binding("assign", stmt, ctx, lineno=sub.lineno, pos=pos))
        rest = getattr(sub, "rest", None)
        if isinstance(rest, str):
            pos = _find_word(ctx, sub.lineno, rest, sub.col_offset) or (sub.lineno, sub.col_offset)
            _bind(out, rest, Binding("assign", stmt, ctx, lineno=sub.lineno, pos=pos))
    return out


def _npos(n):
    return (n.lineno, n.col_offset)


def collect_stmt(stmt, ctx, out, limit, recurse=True, keep_aug=False):
    if limit is not None and stmt.lineno > limit:
        return
    if isinstance(stmt, SCOPE_NODES):
        kind = "class" if isinstance(stmt, ast.ClassDef) else "def"
        _bind(out, stmt.name, Binding(kind, stmt, ctx, lineno=stmt.lineno, pos=_def_name_pos(ctx, stmt)))
        return
    if isinstance(stmt, ast.Assign):
        for target in stmt.targets:
            if isinstance(target, ast.Name):
                _bind(out, target.id, Binding("assign", stmt, ctx, value=stmt.value, lineno=stmt.lineno, pos=_npos(target)))
            else:
                for n in _target_names(target):
                    _bind(out, n.id, Binding("assign", stmt, ctx, lineno=stmt.lineno, pos=_npos(n)))
    elif isinstance(stmt, ast.AnnAssign):
        if isinstance(stmt.target, ast.Name):
            _bind(out, stmt.target.id,
                  Binding("assign", stmt, ctx, value=stmt.value, lineno=stmt.lineno, pos=_npos(stmt.target)))
    elif isinstance(stmt, ast.AugAssign):
        if isinstance(stmt.target, ast.Name) and (keep_aug or stmt.target.id not in out):
            _bind(out, stmt.target.id, Binding("assign", stmt, ctx, lineno=stmt.lineno, pos=_npos(stmt.target)))
    elif isinstance(stmt, (ast.For, ast.AsyncFor)):
        for n in _target_names(stmt.target):
            _bind(out, n.id, Binding("assign", stmt, ctx, lineno=stmt.lineno, pos=_npos(n)))
    elif isinstance(stmt, (ast.With, ast.AsyncWith)):
        for item in stmt.items:
            if item.optional_vars is not None:
                for n in _target_names(item.optional_vars):
                    _bind(out, n.id, Binding("assign", stmt, ctx, lineno=stmt.lineno, pos=_npos(n)))
    elif isinstance(stmt, ast.Import):
        for alias in stmt.names:
            if alias.asname:
                _bind(out, alias.asname, Binding("import", stmt, ctx, lineno=stmt.lineno, extra=(alias.name, True),
                                                 pos=_alias_pos(alias, ctx, alias.asname)))
            else:
                top = alias.name.split(".")[0]
                _bind(out, top, Binding("import", stmt, ctx, lineno=stmt.lineno, extra=(top, False),
                                        pos=_alias_pos(alias, ctx, top)))
    elif isinstance(stmt, ast.ImportFrom):
        for alias in stmt.names:
            if alias.name == "*":
                for name, b in ctx.analyzer.star_bindings(stmt, ctx).items():
                    _bind(out, name, b)
            else:
                _bind(
                    out,
                    alias.asname or alias.name,
                    Binding("importfrom", stmt, ctx, lineno=stmt.lineno, extra=(stmt.module, stmt.level, alias.name),
                            pos=_alias_pos(alias, ctx, alias.asname or alias.name)),
                )
    # Walrus targets inside expressions of this statement (not nested bodies).
    for field, value in ast.iter_fields(stmt):
        if field in ("body", "orelse", "finalbody", "handlers", "cases"):
            continue
        nodes = value if isinstance(value, list) else [value]
        for node in nodes:
            if isinstance(node, ast.AST):
                for sub in ast.walk(node):
                    if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                        _bind(out, sub.target.id,
                              Binding("assign", stmt, ctx, value=sub.value, lineno=stmt.lineno, pos=_npos(sub.target)))
    if not recurse:
        return
    # Recurse into compound statement bodies.
    for field in ("body", "orelse", "finalbody"):
        sub = getattr(stmt, field, None)
        if isinstance(sub, list):
            collect_body(sub, ctx, out, limit)
    for handler in getattr(stmt, "handlers", None) or []:
        if limit is not None and handler.lineno > limit:
            continue
        if handler.name:
            _bind(out, handler.name, _handler_binding(handler, ctx))
        collect_body(handler.body, ctx, out, limit)
    for case in getattr(stmt, "cases", None) or []:
        for name, b in _pattern_bindings(case.pattern, stmt, ctx).items():
            _bind(out, name, b)
        collect_body(case.body, ctx, out, limit)


def collect_body(body, ctx, out, limit):
    for stmt in body:
        if isinstance(stmt, ast.stmt):
            collect_stmt(stmt, ctx, out, limit)
    return out


def collect_params(func, ctx, out):
    args = func.args
    all_args = list(getattr(args, "posonlyargs", [])) + list(args.args)
    if args.vararg:
        all_args.append(args.vararg)
    all_args += list(args.kwonlyargs)
    if args.kwarg:
        all_args.append(args.kwarg)
    for a in all_args:
        _bind(out, a.arg, Binding("param", a, ctx, lineno=func.lineno, extra=func, pos=(a.lineno, a.col_offset)))
    return out


def _param_default(func, arg):
    args = func.args
    positional = list(getattr(args, "posonlyargs", [])) + list(args.args)
    if arg in positional:
        idx = positional.index(arg) - (len(positional) - len(args.defaults))
        if idx >= 0:
            return args.defaults[idx]
    if arg in args.kwonlyargs:
        return args.kw_defaults[args.kwonlyargs.index(arg)]
    return None


def _decorator_names(node):
    out = []
    for d in getattr(node, "decorator_list", []):
        if isinstance(d, ast.Call):
            d = d.func
        if isinstance(d, ast.Name):
            out.append(d.id)
        elif isinstance(d, ast.Attribute):
            out.append(d.attr)
    return out


def _pos_le(a, b):
    return a <= b


def _contains(node, stop):
    return (node.lineno, node.col_offset) <= stop and stop[0] <= (node.end_lineno or node.lineno)


def _block_contains(block, stop):
    stmts = [s for s in block if isinstance(s, ast.stmt)]
    if not stmts:
        return False
    return (stmts[0].lineno, stmts[0].col_offset) <= stop and stop[0] <= (stmts[-1].end_lineno or stmts[-1].lineno)


def _merge(*states):
    out = []
    seen = set()
    for st in states:
        for b in st:
            if id(b) not in seen:
                seen.add(id(b))
                out.append(b)
    return out


def _uniq_vals(vals):
    out = []
    seen = set()
    for v in vals:
        if v is None:
            continue
        k = v.key()
        if k not in seen:
            seen.add(k)
            out.append(v)
    return out


def _iter_returns(body):
    """Yield return/yield nodes of a function body, not descending into nested scopes."""
    stack = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(node, (ast.Return, ast.Yield, ast.YieldFrom)):
            yield node
        stack.extend(ast.iter_child_nodes(node))


# --------------------------------------------------------------------------- analyzer


class Analyzer:
    def __init__(self, path, project=None):
        self.path = os.path.abspath(path)
        self.directory = os.path.dirname(self.path)
        self.root = os.path.abspath(project) if project else self.directory
        self.static_modules = {}
        self.rt_modules = {}
        self._star_guard = set()
        self._active = set()
        self._bound_cache = {}
        self._own_cache = {}
        self.depth = 0

    # ---- module resolution

    def _find_local_module_file(self, base_dir, dotted):
        parts = dotted.split(".") if dotted else []
        cur = base_dir
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            pkg = os.path.join(cur, part)
            if last:
                init = os.path.join(pkg, "__init__.py")
                if os.path.isfile(init):
                    return init
                f = pkg + ".py"
                if os.path.isfile(f):
                    return f
                if os.path.isdir(pkg):
                    return pkg  # namespace package
                return None
            if os.path.isdir(pkg):
                cur = pkg
            else:
                return None
        init = os.path.join(cur, "__init__.py")
        if os.path.isfile(init):
            return init
        return cur if os.path.isdir(cur) else None

    def _within_root(self, path):
        try:
            return os.path.commonpath([os.path.abspath(path), self.root]) == self.root
        except ValueError:
            return False

    def static_module(self, filename):
        filename = os.path.abspath(filename)
        if filename in self.static_modules:
            return self.static_modules[filename]
        self.static_modules[filename] = None
        if os.path.isdir(filename):
            ctx = ModuleCtx(ast.parse(""), os.path.join(filename, "__init__.py"), self, [])
            ctx.namespace = True
            self.static_modules[filename] = ctx
            return ctx
        try:
            with open(filename, "rb") as fh:
                text = fh.read().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        if text.startswith("﻿"):
            text = text[1:]
        lines = [l.rstrip("\r") for l in text.split("\n")]
        tree = parse_tolerant(lines)
        ctx = ModuleCtx(tree, filename, self, lines)
        self.static_modules[filename] = ctx
        return ctx

    def runtime_module(self, dotted):
        if dotted in self.rt_modules:
            return self.rt_modules[dotted]
        if dotted.split(".")[0] not in STDLIB_NAMES:
            self.rt_modules[dotted] = None
            return None
        mod = None
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    mod = importlib.import_module(dotted)
        except BaseException:  # noqa: BLE001 - anything can happen on import
            mod = None
        self.rt_modules[dotted] = mod
        return mod

    def resolve_module(self, dotted, level=0, ctx=None):
        """Return a Val for a module, or None."""
        if level:
            base_dir = ctx.directory if ctx is not None else self.directory
            for _ in range(level - 1):
                base_dir = os.path.dirname(base_dir)
            if not self._within_root(base_dir):
                return None
            f = self._find_local_module_file(base_dir, dotted or "")
            if f:
                m = self.static_module(f)
                return Val("module_static", m) if m else None
            return None
        if not dotted:
            return None
        f = self._find_local_module_file(self.root, dotted)
        if f:
            m = self.static_module(f)
            if m:
                return Val("module_static", m)
        mod = self.runtime_module(dotted)
        if mod is not None:
            return Val("module_rt", mod)
        return None

    def star_bindings(self, stmt, ctx):
        key = (ctx.path, stmt.lineno, stmt.module, stmt.level)
        if key in self._star_guard:
            return {}
        self._star_guard.add(key)
        try:
            mval = self.resolve_module(stmt.module, stmt.level, ctx)
            out = {}
            if mval is None:
                return out
            if mval.kind == "module_static":
                g = mval.obj.globals()
                allowed = _static_all(mval.obj)
                for name, b in g.items():
                    if (allowed is not None and name in allowed) or (allowed is None and not name.startswith("_")):
                        out[name] = Binding("star", stmt, ctx, lineno=stmt.lineno, extra=b, pos=b.pos)
            else:
                mod = mval.obj
                allowed = getattr(mod, "__all__", None)
                if allowed is None:
                    names = [n for n in dir(mod) if not n.startswith("_")]
                else:
                    names = [n for n in allowed if isinstance(n, str)]
                for name in names:
                    try:
                        obj = getattr(mod, name)
                    except Exception:  # noqa: BLE001
                        continue
                    out[name] = Binding("star", stmt, ctx, lineno=stmt.lineno,
                                        extra=Binding("runtime", value=obj, name=name), pos=(stmt.lineno, stmt.col_offset))
            return out
        finally:
            self._star_guard.discard(key)

    # ---- flow analysis

    def _own(self, stmt, ctx):
        key = id(stmt)
        if key not in self._own_cache:
            d = {}
            collect_stmt(stmt, ctx, d, None, recurse=False)
            self._own_cache[key] = d
        return self._own_cache[key]

    def bound_names(self, scope, ctx):
        key = id(scope)
        if key not in self._bound_cache:
            if isinstance(scope, ast.Module):
                d = dict(ctx.globals())
            elif isinstance(scope, ast.ClassDef):
                d = collect_body(scope.body, ctx, {}, None)
            else:
                d = collect_params(scope, ctx, {})
                collect_body(scope.body, ctx, d, None)
            self._bound_cache[key] = d
        return self._bound_cache[key]

    def _walk(self, stmts, name, ctx, state, stop, narrow):
        early = []  # narrowings implied by earlier guard clauses (``if x is None: return``)
        for stmt in stmts:
            if not isinstance(stmt, ast.stmt):
                continue
            if stop is not None:
                if (stmt.lineno, stmt.col_offset) > stop:
                    narrow.extend(early)
                    return state, True
                if stop[0] <= (stmt.end_lineno or stmt.lineno):
                    narrow.extend(early)
                    return self._enter(stmt, name, ctx, state, stop, narrow), True
            new_state = self._apply(stmt, name, ctx, state)
            if stop is not None:
                if new_state != state:
                    early = []
                if (
                    isinstance(stmt, ast.If)
                    and not stmt.orelse
                    and stmt.body
                    and isinstance(stmt.body[-1], (ast.Return, ast.Raise, ast.Continue, ast.Break))
                ):
                    early.extend(self._narrowings(stmt.test, name, ctx, stmt, False))
            state = new_state
        if stop is not None:
            narrow.extend(early)
        return state, False

    def _own_state(self, stmt, name, ctx, state):
        own = self._own(stmt, ctx)
        if name in own and not isinstance(stmt, ast.AugAssign):
            return [own[name]]
        return state

    def _apply(self, stmt, name, ctx, state):
        state = self._own_state(stmt, name, ctx, state)
        if isinstance(stmt, SCOPE_NODES):
            return state
        w = lambda body, st: self._walk(body, name, ctx, st, None, None)[0]  # noqa: E731
        if isinstance(stmt, ast.If):
            return _merge(w(stmt.body, state), w(stmt.orelse, state))
        if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
            s = _merge(state, w(stmt.body, state))
            return w(stmt.orelse, s)
        if isinstance(stmt, ast.Try) or type(stmt).__name__ == "TryStar":
            sb = w(stmt.body, state)
            se = w(stmt.orelse, sb)
            base = _merge(state, sb)
            hs = []
            for h in stmt.handlers:
                hst = [_handler_binding(h, ctx)] if h.name == name else base
                hs.append(w(h.body, hst))
            res = _merge(se, *hs)
            if stmt.finalbody:
                res = w(stmt.finalbody, res)
            return res
        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            return w(stmt.body, state)
        if isinstance(stmt, ast.Match):
            results = [state]
            for case in stmt.cases:
                pb = _pattern_bindings(case.pattern, stmt, ctx)
                cs = [pb[name]] if name in pb else state
                results.append(w(case.body, cs))
            return _merge(*results)
        return state

    def _enter(self, stmt, name, ctx, state, stop, narrow):
        if isinstance(stmt, SCOPE_NODES):
            return state
        w = lambda body, st: self._walk(body, name, ctx, st, stop, narrow)[0]  # noqa: E731
        full = lambda body, st: self._walk(body, name, ctx, st, None, None)[0]  # noqa: E731
        if isinstance(stmt, ast.If):
            if _block_contains(stmt.body, stop):
                state = self._own_state(stmt, name, ctx, state)
                narrow.extend(self._narrowings(stmt.test, name, ctx, stmt, True))
                return w(stmt.body, state)
            if _block_contains(stmt.orelse, stop):
                state = self._own_state(stmt, name, ctx, state)
                narrow.extend(self._narrowings(stmt.test, name, ctx, stmt, False))
                return w(stmt.orelse, state)
            return state
        if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
            if _block_contains(stmt.body, stop):
                state = self._own_state(stmt, name, ctx, state)
                if isinstance(stmt, ast.While):
                    narrow.extend(self._narrowings(stmt.test, name, ctx, stmt, True))
                return w(stmt.body, state)
            if _block_contains(stmt.orelse, stop):
                s = self._own_state(stmt, name, ctx, state)
                return w(stmt.orelse, _merge(state, full(stmt.body, s)))
            return state
        if isinstance(stmt, ast.Try) or type(stmt).__name__ == "TryStar":
            if _block_contains(stmt.body, stop):
                return w(stmt.body, state)
            sb = full(stmt.body, state)
            for h in stmt.handlers:
                if _contains(h, stop):
                    hst = [_handler_binding(h, ctx)] if h.name == name else _merge(state, sb)
                    return w(h.body, hst)
            if _block_contains(stmt.orelse, stop):
                return w(stmt.orelse, sb)
            if _block_contains(stmt.finalbody, stop):
                se = full(stmt.orelse, sb)
                hs = [full(h.body, _merge(state, sb)) for h in stmt.handlers]
                return w(stmt.finalbody, _merge(se, *hs))
            return state
        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            if _block_contains(stmt.body, stop):
                return w(stmt.body, self._own_state(stmt, name, ctx, state))
            return state
        if isinstance(stmt, ast.Match):
            for case in stmt.cases:
                if _block_contains(case.body, stop):
                    pb = _pattern_bindings(case.pattern, stmt, ctx)
                    return w(case.body, [pb[name]] if name in pb else state)
            return state
        return state

    def _narrowings(self, test, name, ctx, stmt, positive):
        pos = (stmt.lineno, stmt.col_offset)
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            return self._narrowings(test.operand, name, ctx, stmt, not positive)
        if isinstance(test, ast.BoolOp):
            if (isinstance(test.op, ast.And) and positive) or (isinstance(test.op, ast.Or) and not positive):
                out = []
                for v in test.values:
                    out.extend(self._narrowings(v, name, ctx, stmt, positive))
                return out
            return []
        if (
            isinstance(test, ast.Call)
            and isinstance(test.func, ast.Name)
            and test.func.id == "isinstance"
            and len(test.args) == 2
            and isinstance(test.args[0], ast.Name)
            and test.args[0].id == name
        ):
            return [("isinstance" if positive else "not_isinstance", test.args[1], ctx, pos)]
        if (
            isinstance(test, ast.Compare)
            and len(test.ops) == 1
            and isinstance(test.left, ast.Name)
            and test.left.id == name
            and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value is None
        ):
            op = test.ops[0]
            if isinstance(op, (ast.Is, ast.Eq)):
                return [("none" if positive else "notnone",)]
            if isinstance(op, (ast.IsNot, ast.NotEq)):
                return [("notnone" if positive else "none",)]
        if isinstance(test, ast.Name) and test.id == name and positive:
            return [("notnone",)]
        return []

    def _apply_narrowing(self, vals, narrow):
        for n in narrow:
            if n[0] in ("isinstance", "not_isinstance"):
                _, cls_expr, ctx, pos = n
                exprs = cls_expr.elts if isinstance(cls_expr, ast.Tuple) else [cls_expr]
                classes = []
                for e in exprs:
                    classes.extend(v for v in self.infer_all(e, ctx, pos) if v.kind in ("class_static", "class_rt"))
                if not classes:
                    continue
                if n[0] == "isinstance":
                    vals = _uniq_vals(self.to_instance(c) for c in classes)
                else:
                    ids = {id(c.obj) for c in classes}
                    vals = [v for v in vals if not (v.kind in ("instance_static", "instance_rt") and id(v.obj) in ids)]
            elif n[0] == "notnone":
                vals = [v for v in vals if not (v.kind == "instance_rt" and v.obj is type(None))]
            elif n[0] == "none":
                vals = [Val("instance_rt", type(None))]
        return vals

    def reaching(self, scope, name, ctx, stop):
        init = []
        if isinstance(scope, FUNC_NODES):
            params = collect_params(scope, ctx, {})
            if name in params:
                init = [params[name]]
        narrow = []
        state, _ = self._walk(scope.body, name, ctx, init, stop, narrow)
        return state, narrow

    def resolve_name(self, name, ctx, pos):
        """Return (bindings, narrowings) for ``name`` used at ``pos`` in ``ctx``."""
        path = find_scope_path(ctx.tree.body, pos[0]) if pos else []
        chain = []
        for idx, node in enumerate(path):
            if isinstance(node, ast.ClassDef) and idx != len(path) - 1:
                continue
            chain.append(node)
        chain.reverse()
        chain.append(ctx.tree)
        narrow_all = []
        for i, scope in enumerate(chain):
            stop = pos if i == 0 else None
            bound = name in self.bound_names(scope, ctx)
            if stop is not None or bound:
                state, narrow = self.reaching(scope, name, ctx, stop)
                narrow_all = narrow + narrow_all
                if bound:
                    if not state and stop is not None:
                        state, _ = self.reaching(scope, name, ctx, None)
                    if state:
                        return state, narrow_all
        if hasattr(builtins, name):
            return [Binding("runtime", value=getattr(builtins, name), name=name)], narrow_all
        return [], narrow_all

    # ---- inference

    def to_instance(self, v):
        if v.kind == "class_static":
            return Val("instance_static", v.obj, v.ctx)
        if v.kind == "class_rt":
            return Val("instance_rt", v.obj)
        return None

    def annotation_values(self, ann, ctx, pos):
        if ann is None:
            return []
        if isinstance(ann, ast.Constant):
            if ann.value is None:
                return [Val("instance_rt", type(None))]
            if isinstance(ann.value, str):
                try:
                    ann = ast.parse(ann.value, mode="eval").body
                except SyntaxError:
                    return []
        if isinstance(ann, ast.Subscript):
            base = ann.value
            if isinstance(base, (ast.Name, ast.Attribute)) and (getattr(base, "id", None) or base.attr) == "Optional":
                return self.annotation_values(ann.slice, ctx, pos) + [Val("instance_rt", type(None))]
            if isinstance(base, (ast.Name, ast.Attribute)) and (getattr(base, "id", None) or base.attr) == "Union":
                elts = ann.slice.elts if isinstance(ann.slice, ast.Tuple) else [ann.slice]
                out = []
                for e in elts:
                    out.extend(self.annotation_values(e, ctx, pos))
                return _uniq_vals(out)
            ann = base
        if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
            return _uniq_vals(self.annotation_values(ann.left, ctx, pos) + self.annotation_values(ann.right, ctx, pos))
        return _uniq_vals(self.to_instance(v) for v in self.infer_all(ann, ctx, pos))

    def binding_values(self, b):
        if b is None or self.depth > MAX_DEPTH:
            return []
        self.depth += 1
        try:
            return _uniq_vals(self._binding_values(b))
        except RecursionError:
            return []
        finally:
            self.depth -= 1

    def _binding_values(self, b):
        k = b.kind
        if k == "def":
            return [Val("function_static", b.node, b.ctx)]
        if k == "class":
            return [Val("class_static", b.node, b.ctx)]
        if k == "runtime":
            return [val_from_obj(b.value)]
        if k == "star":
            return self.binding_values(b.extra)
        if k == "import":
            dotted, _ = b.extra
            v = self.resolve_module(dotted, 0, b.ctx)
            return [v] if v else []
        if k == "importfrom":
            module, level, name = b.extra
            mval = self.resolve_module(module, level, b.ctx)
            if mval is not None:
                attr = self.attribute_values(mval, name)
                if attr:
                    return attr
            sub = (module + "." + name) if module else name
            v = self.resolve_module(sub, level, b.ctx)
            return [v] if v else []
        if k == "param":
            return self._param_values(b)
        if k == "assign":
            node = b.node
            if node is None:
                return []
            key = (id(node), b.name, id(b.value))
            if key in self._active:
                return []
            self._active.add(key)
            try:
                pos = (node.lineno, node.col_offset)
                if b.value is not None:
                    return self.infer_all(b.value, b.ctx, pos)
                if isinstance(node, ast.AnnAssign):
                    return self.annotation_values(node.annotation, b.ctx, pos)
                if isinstance(node, ast.ExceptHandler) and node.type is not None:
                    exprs = node.type.elts if isinstance(node.type, ast.Tuple) else [node.type]
                    out = []
                    for e in exprs:
                        out.extend(self.to_instance(v) for v in self.infer_all(e, b.ctx, pos))
                    return out
            finally:
                self._active.discard(key)
            return []
        return []

    def _param_values(self, b):
        func, arg, ctx = b.extra, b.node, b.ctx
        if not isinstance(func, FUNC_NODES):
            return []
        positional = list(getattr(func.args, "posonlyargs", [])) + list(func.args.args)
        parent = getattr(func, "_sith_scope", None)
        decos = _decorator_names(func)
        if positional and positional[0] is arg and isinstance(parent, ast.ClassDef) and "staticmethod" not in decos:
            cls = Val("class_static", parent, ctx)
            if "classmethod" in decos or func.name == "__new__":
                return [cls]
            return [Val("instance_static", parent, ctx)]
        pos = (func.lineno, func.col_offset)
        if arg.annotation is not None:
            vals = self.annotation_values(arg.annotation, ctx, pos)
            if vals:
                return vals
        default = _param_default(func, arg)
        if default is not None:
            return self.infer_all(default, ctx, pos)
        return []

    def infer_all(self, expr, ctx, pos, depth=0):
        if expr is None or self.depth > MAX_DEPTH:
            return []
        self.depth += 1
        try:
            return _uniq_vals(self._infer(expr, ctx, pos))
        except RecursionError:
            return []
        finally:
            self.depth -= 1

    def _infer(self, expr, ctx, pos):
        if isinstance(expr, ast.Constant):
            return [Val("instance_rt", type(expr.value))]
        if isinstance(expr, ast.JoinedStr):
            return [Val("instance_rt", str)]
        if isinstance(expr, (ast.List, ast.ListComp)):
            return [Val("instance_rt", list)]
        if isinstance(expr, (ast.Dict, ast.DictComp)):
            return [Val("instance_rt", dict)]
        if isinstance(expr, (ast.Set, ast.SetComp)):
            return [Val("instance_rt", set)]
        if isinstance(expr, ast.Tuple):
            return [Val("instance_rt", tuple)]
        if isinstance(expr, ast.GeneratorExp):
            return [Val("instance_rt", types.GeneratorType)]
        if isinstance(expr, ast.Lambda):
            return [Val("function_rt", (lambda: None))]
        if isinstance(expr, ast.NamedExpr):
            return self.infer_all(expr.value, ctx, pos)
        if isinstance(expr, ast.IfExp):
            return self.infer_all(expr.body, ctx, pos) + self.infer_all(expr.orelse, ctx, pos)
        if isinstance(expr, ast.BoolOp):
            out = []
            for v in expr.values:
                out.extend(self.infer_all(v, ctx, pos))
            return out
        if isinstance(expr, ast.Await):
            return []
        if isinstance(expr, ast.Name):
            bindings, narrow = self.resolve_name(expr.id, ctx, pos)
            vals = []
            for b in bindings:
                vals.extend(self.binding_values(b))
            return self._apply_narrowing(_uniq_vals(vals), narrow)
        if isinstance(expr, ast.Attribute):
            out = []
            for base in self.infer_all(expr.value, ctx, pos):
                out.extend(self.attribute_values(base, expr.attr))
            return out
        if isinstance(expr, ast.Call):
            out = []
            for func in self.infer_all(expr.func, ctx, pos):
                out.extend(self.call_values(func))
            return out
        if isinstance(expr, ast.BinOp):
            left = self.infer_all(expr.left, ctx, pos)
            right = self.infer_all(expr.right, ctx, pos)
            out = []
            for l in left:
                for r in right:
                    if l.kind == r.kind == "instance_rt" and l.obj is r.obj:
                        if l.obj in (str, int, float, list, tuple, bytes, complex, set):
                            out.append(l)
                    elif l.kind == r.kind == "instance_rt" and {l.obj, r.obj} <= {int, float}:
                        out.append(Val("instance_rt", float))
            if isinstance(expr.op, ast.Mod):
                out.extend(l for l in left if l.kind == "instance_rt" and l.obj in (str, bytes))
            return out
        if isinstance(expr, ast.Compare):
            return [Val("instance_rt", bool)]
        if isinstance(expr, ast.UnaryOp):
            if isinstance(expr.op, ast.Not):
                return [Val("instance_rt", bool)]
            return [v for v in self.infer_all(expr.operand, ctx, pos) if v.kind == "instance_rt" and v.obj in (int, float, complex, bool)]
        return []

    def call_values(self, func):
        if func.kind == "class_static":
            return [Val("instance_static", func.obj, func.ctx)]
        if func.kind == "class_rt":
            if func.obj is type:
                return []
            return [Val("instance_rt", func.obj)]
        if func.kind == "function_static":
            return self.return_values(func.obj, func.ctx)
        return []

    def return_values(self, fn, ctx):
        key = ("ret", id(fn))
        if key in self._active:
            return []
        self._active.add(key)
        try:
            rets = list(_iter_returns(fn.body))
            if any(isinstance(r, (ast.Yield, ast.YieldFrom)) for r in rets):
                return [Val("instance_rt", types.GeneratorType)]
            out = []
            has_none = not rets
            for r in rets:
                if r.value is None:
                    has_none = True
                else:
                    out.extend(self.infer_all(r.value, ctx, (r.lineno, r.col_offset)))
            # Falling off the end of the function implicitly returns None.
            last = fn.body[-1] if fn.body else None
            if rets and last is not None and not isinstance(last, (ast.Return, ast.Raise)) and not out:
                has_none = True
            if has_none:
                out.append(Val("instance_rt", type(None)))
            if not out and fn.returns is not None:
                out = self.annotation_values(fn.returns, ctx, (fn.lineno, fn.col_offset))
            return _uniq_vals(out)
        finally:
            self._active.discard(key)

    # ---- members

    def class_members(self, cls_node, ctx, depth=0, seen=None):
        seen = seen or set()
        key = (id(cls_node),)
        if key in seen or depth > MAX_DEPTH:
            return {}
        seen.add(key)
        members = {}
        has_rt_base = False
        pos = (cls_node.lineno, cls_node.col_offset)
        for base in reversed(cls_node.bases):
            for bval in self.infer_all(base, ctx, pos)[:1]:
                if bval.kind == "class_static":
                    members.update(self.class_members(bval.obj, bval.ctx, depth + 1, seen))
                    has_rt_base = True
                elif bval.kind == "class_rt":
                    members.update(_runtime_members(bval.obj))
                    has_rt_base = True
        if not has_rt_base:
            base_members = _runtime_members(object)
            base_members.update(members)
            members = base_members
        own = {}
        collect_body(cls_node.body, ctx, own, None)
        members.update(own)
        return members

    def instance_attrs(self, cls_node, ctx, depth=0, seen=None):
        seen = seen or set()
        if id(cls_node) in seen or depth > MAX_DEPTH:
            return {}
        seen.add(id(cls_node))
        attrs = {}
        pos = (cls_node.lineno, cls_node.col_offset)
        for base in reversed(cls_node.bases):
            for bval in self.infer_all(base, ctx, pos)[:1]:
                if bval.kind == "class_static":
                    attrs.update(self.instance_attrs(bval.obj, bval.ctx, depth + 1, seen))
        for stmt in cls_node.body:
            if isinstance(stmt, FUNC_NODES) and stmt.name == "__init__":
                params = list(getattr(stmt.args, "posonlyargs", [])) + list(stmt.args.args)
                if not params:
                    continue
                self_name = params[0].arg
                for sub in ast.walk(stmt):
                    targets = []
                    value = None
                    if isinstance(sub, ast.Assign):
                        targets, value = sub.targets, sub.value
                    elif isinstance(sub, (ast.AnnAssign, ast.AugAssign)):
                        targets, value = [sub.target], getattr(sub, "value", None)
                        if isinstance(sub, ast.AugAssign):
                            value = None
                    for t in targets:
                        for node in ast.walk(t):
                            if (
                                isinstance(node, ast.Attribute)
                                and isinstance(node.value, ast.Name)
                                and node.value.id == self_name
                            ):
                                v = value if t is node else None
                                apos = (node.end_lineno, node.end_col_offset - len(node.attr))
                                if node.attr not in attrs or attrs[node.attr].extra[1] is not cls_node:
                                    b = Binding("assign", sub, ctx, value=v, lineno=sub.lineno,
                                                extra=("attr", cls_node), pos=apos)
                                    b.name = node.attr
                                    attrs[node.attr] = b
        return attrs

    def members(self, val, depth=0):
        """Return dict name -> Binding for the attributes of a value."""
        k = val.kind
        if k == "module_rt":
            return {n: b for n, b in _runtime_members(val.obj).items() if not n.startswith("_")}
        if k == "module_static":
            return {n: b for n, b in val.obj.globals().items() if not n.startswith("_")}
        if k == "class_static":
            return self.class_members(val.obj, val.ctx, depth)
        if k == "instance_static":
            m = self.class_members(val.obj, val.ctx, depth)
            for n, b in self.instance_attrs(val.obj, val.ctx, depth).items():
                if n not in m or m[n].kind == "assign":
                    m[n] = b
            return m
        if k in ("class_rt", "instance_rt"):
            return _runtime_members(val.obj)
        if k in ("function_rt", "function_static"):
            return _runtime_members(types.FunctionType)
        return {}

    def member_bindings(self, val, name):
        """Bindings (definition sites) of attribute ``name`` of ``val``."""
        if val.kind == "module_static":
            m = val.obj
            if name in m.globals():
                state, _ = self.reaching(m.tree, name, m, None)
                return state or [m.globals()[name]]
            sub = self.resolve_module(name, 1, m) if os.path.basename(m.path) == "__init__.py" else None
            return [Binding("module", value=sub, name=name)] if sub else []
        if val.kind in ("module_rt", "class_rt", "instance_rt"):
            try:
                obj = getattr(val.obj, name)
            except Exception:  # noqa: BLE001
                if val.kind == "module_rt":
                    sub = self.runtime_module(val.obj.__name__ + "." + name)
                    if sub is not None:
                        return [Binding("runtime", value=sub, name=name)]
                return []
            return [Binding("runtime", value=obj, name=name)]
        b = self.members(val).get(name)
        return [b] if b is not None else []

    def attribute_values(self, val, name):
        if self.depth > MAX_DEPTH:
            return []
        if val.kind == "module_rt":
            try:
                obj = getattr(val.obj, name)
            except Exception:  # noqa: BLE001
                sub = self.runtime_module(val.obj.__name__ + "." + name)
                return [Val("module_rt", sub)] if sub is not None else []
            return [val_from_obj(obj)]
        if val.kind in ("class_rt", "instance_rt"):
            try:
                obj = getattr(val.obj, name)
            except Exception:  # noqa: BLE001
                return []
            return [val_from_obj(obj)]
        out = []
        for b in self.member_bindings(val, name):
            if b.kind == "module":
                out.append(b.value)
                continue
            vals = self.binding_values(b)
            if val.kind == "instance_static":
                res = []
                for v in vals:
                    if v.kind == "function_static" and "property" in _decorator_names(v.obj):
                        res.extend(self.return_values(v.obj, v.ctx))
                    else:
                        res.append(v)
                vals = res
            out.extend(vals)
        return _uniq_vals(out)

    # ---- describing

    def binding_value(self, b):
        vals = self.binding_values(b)
        return vals[0] if vals else None

    def describe(self, name, b, scopes=None):
        if b.kind == "param":
            return "param", "param " + name
        if b.kind == "keyword":
            return "keyword", name
        if b.kind == "def":
            return "function", "def %s(...)" % name
        if b.kind == "class":
            return "class", "class %s" % name
        if b.kind == "import":
            return "module", "module %s" % name
        if b.kind == "runtime":
            return describe_val(name, val_from_obj(b.value))
        val = self.binding_value(b)
        if val is None:
            return "statement", "statement"
        return describe_val(name, val)


def describe_val(name, val):
    k = val.kind
    if k in ("module_rt", "module_static"):
        return "module", "module %s" % name
    if k in ("class_rt", "class_static"):
        return "class", "class %s" % name
    if k in ("function_rt", "function_static"):
        return "function", "def %s(...)" % name
    if k == "instance_rt":
        return "instance", "instance of %s" % val.obj.__name__
    if k == "instance_static":
        return "instance", "instance of %s" % val.obj.name
    return "statement", "statement"


def _static_all(ctx):
    for stmt in ctx.tree.body:
        if isinstance(stmt, ast.Assign):
            for t in stmt.targets:
                if isinstance(t, ast.Name) and t.id == "__all__" and isinstance(stmt.value, (ast.List, ast.Tuple)):
                    vals = set()
                    for elt in stmt.value.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            vals.add(elt.value)
                    return vals
    return None


def _runtime_members(obj):
    out = {}
    try:
        names = dir(obj)
    except Exception:  # noqa: BLE001
        return out
    for n in names:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                value = getattr(obj, n)
        except Exception:  # noqa: BLE001
            out[n] = Binding("assign", name=n)
            continue
        out[n] = Binding("runtime", value=value, name=n)
    return out


# --------------------------------------------------------------------------- cursor analysis


def _is_ident_char(ch):
    return ch == "_" or ch.isalnum()


def find_scope_path(body, line):
    """Return list of def/class nodes enclosing the given line (outermost first)."""
    path = []
    current = body
    while True:
        found = None
        for node in _iter_stmts(current):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.lineno < line <= (node.end_lineno or node.lineno):
                    found = node
        if found is None:
            return path
        path.append(found)
        current = found.body


def _iter_stmts(body):
    for stmt in body:
        yield stmt
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for field in ("body", "orelse", "finalbody"):
            sub = getattr(stmt, field, None)
            if isinstance(sub, list):
                yield from _iter_stmts(sub)
        for handler in getattr(stmt, "handlers", None) or []:
            yield from _iter_stmts(handler.body)
        for case in getattr(stmt, "cases", None) or []:
            yield from _iter_stmts(case.body)


def _match_back(text, end, open_ch, close_ch):
    """text[end] == close_ch; return index of matching open bracket or -1."""
    depth = 0
    i = end
    while i >= 0:
        ch = text[i]
        if ch in "\"'":
            j = text.rfind(ch, 0, i)
            if j < 0:
                return -1
            i = j - 1
            continue
        if ch in ")]}":
            depth += 1
        elif ch in "([{":
            depth -= 1
            if depth == 0:
                return i
        i -= 1
    return -1


def receiver_expression(text):
    """Extract the expression immediately preceding the end of ``text``."""
    i = len(text)
    pairs = {")": "(", "]": "[", "}": "{"}
    while i > 0:
        ch = text[i - 1]
        if _is_ident_char(ch):
            j = i
            while j > 0 and _is_ident_char(text[j - 1]):
                j -= 1
            i = j
        elif ch in pairs:
            j = _match_back(text, i - 1, pairs[ch], ch)
            if j < 0:
                break
            i = j
            if i > 0 and (_is_ident_char(text[i - 1]) or text[i - 1] in ")]}"):
                continue
        elif ch in "\"'":
            j = text.rfind(ch, 0, i - 1)
            if j < 0:
                break
            i = j
            while i > 0 and text[i - 1].lower() in "rbfu" and (i < 2 or not _is_ident_char(text[i - 2])):
                i -= 1
            break
        else:
            break
        if i > 0 and text[i - 1] == ".":
            i -= 1
            continue
        break
    return text[i:]


def fuzzy_match(query, name):
    q = query.lower()
    n = name.lower()
    pos = 0
    for ch in q:
        pos = n.find(ch, pos)
        if pos < 0:
            return False
        pos += 1
    return True


def sort_key(item):
    name, is_kw = item[0], item[1]
    if is_kw:
        group = 3
    elif name.startswith("__") and name.endswith("__"):
        group = 2
    elif name.startswith("_"):
        group = 1
    else:
        group = 0
    return (group, name.lower(), name)


def read_source(path):
    if not os.path.exists(path):
        raise SithError("file does not exist: %s" % path)
    if not os.path.isfile(path):
        raise SithError("not a regular file: %s" % path)
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise SithError("cannot read file: %s" % exc)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SithError("file is not valid UTF-8: %s" % path)
    if text.startswith("﻿"):
        text = text[1:]
    return [l.rstrip("\r") for l in text.split("\n")]


def _has_python(dirpath, depth=0):
    try:
        entries = os.listdir(dirpath)
    except OSError:
        return False
    for e in entries:
        full = os.path.join(dirpath, e)
        if e.endswith(".py") and os.path.isfile(full):
            return True
        if depth < 2 and e.isidentifier() and os.path.isdir(full) and _has_python(full, depth + 1):
            return True
    return False


def _list_modules(dirpath):
    """Module / package names directly inside ``dirpath``."""
    out = set()
    try:
        entries = os.listdir(dirpath)
    except OSError:
        return out
    for e in entries:
        full = os.path.join(dirpath, e)
        if e.endswith(".py") and os.path.isfile(full):
            name = e[:-3]
            if name.isidentifier() and name != "__init__" and not keyword.iskeyword(name):
                out.add(name)
        elif e.isidentifier() and not keyword.iskeyword(e) and e != "__pycache__" and os.path.isdir(full):
            if os.path.isfile(os.path.join(full, "__init__.py")) or _has_python(full):
                out.add(e)
    return out


def _rt_submodules(mod):
    paths = getattr(mod, "__path__", None)
    if not paths:
        return set()
    try:
        import pkgutil
        return {m.name for m in pkgutil.iter_modules(list(paths)) if m.name.isidentifier()}
    except Exception:  # noqa: BLE001
        return set()


def _submodule_names(val):
    if val is None:
        return set()
    if val.kind == "module_static":
        if os.path.basename(val.obj.path) == "__init__.py":
            return _list_modules(val.obj.directory)
        return set()
    if val.kind == "module_rt":
        return _rt_submodules(val.obj)
    return set()


def _import_statement_text(lines, line, before):
    """Return the text of the import statement ending at the cursor, or None."""
    for k in range(line, max(0, line - 30), -1):
        first = lines[k - 1] if k < line else before
        stripped = first.lstrip()
        if not (stripped.startswith("from ") or stripped.startswith("import ") or stripped in ("from", "import")):
            continue
        if k == line:
            return stripped
        middle = lines[k - 1:line - 1]
        joined = " ".join(l.rstrip().rstrip("\\") for l in middle) + " " + before
        joined = joined.lstrip()
        backslashed = all(l.rstrip().endswith("\\") for l in middle)
        if backslashed or (joined.count("(") > joined.count(")") and joined.startswith("from ")):
            return joined
        return None
    return None


def import_context_completions(analyzer, path, lines, line, before, prefix, fuzzy):
    """Completions for import statements; None if the cursor is not in one."""
    text = _import_statement_text(lines, line, before)
    if text is None:
        return None
    text = text.split(";")[-1].lstrip()
    ctx = ModuleCtx(ast.parse(""), path, analyzer, lines)
    entries = {}  # name -> (type, description)

    def add_modules(dotted, level):
        if level == 0 and not dotted:
            names = _list_modules(analyzer.root) | {n for n in STDLIB_NAMES if "." not in n}
        else:
            names = _submodule_names(analyzer.resolve_module(dotted, level, ctx))
        for n in names:
            entries[n] = ("module", "module %s" % n)

    m = re.match(r"^import\s+(.*)$", text, re.S)
    if m:
        last = m.group(1).split(",")[-1].strip()
        mm = re.fullmatch(r"((?:\w+\s*\.\s*)*)(\w*)", last)
        if not mm:
            return []
        add_modules(re.sub(r"\s+", "", mm.group(1)).rstrip("."), 0)
    elif re.match(r"^from\s+\.*[\w.]*$", text):
        mm = re.match(r"^from\s+(\.*)([\w.]*)$", text)
        level, dotted = len(mm.group(1)), mm.group(2)
        pkg = dotted.rsplit(".", 1)[0] if "." in dotted else ""
        add_modules(pkg, level)
    elif re.match(r"^from\s+\.*[\w.]*\s+\w*$", text):
        entries["import"] = ("keyword", "import")
    else:
        mm = re.match(r"^from\s+(\.*)([\w.]*)\s+import\s*\(?(.*)$", text, re.S)
        if not mm:
            return []
        last = mm.group(3).split(",")[-1].strip().lstrip("(").strip()
        if not re.fullmatch(r"\w*", last):
            return []
        level, dotted = len(mm.group(1)), mm.group(2)
        mval = analyzer.resolve_module(dotted, level, ctx) if (dotted or level) else None
        if mval is None:
            return []
        if mval.kind == "module_static":
            g = mval.obj.globals()
            allowed = _static_all(mval.obj)
            for name, b in g.items():
                if (name in allowed) if allowed is not None else not name.startswith("_"):
                    try:
                        entries[name] = analyzer.describe(name, b)
                    except RecursionError:
                        entries[name] = ("statement", "statement")
        else:
            mod = mval.obj
            allowed = getattr(mod, "__all__", None)
            if allowed is None:
                names = [n for n in dir(mod) if not n.startswith("_")]
            else:
                names = [n for n in allowed if isinstance(n, str)]
            for name in names:
                try:
                    obj = getattr(mod, name)
                except Exception:  # noqa: BLE001
                    continue
                entries[name] = describe_val(name, val_from_obj(obj))
        for n in _submodule_names(mval):
            entries.setdefault(n, ("module", "module %s" % n))

    if prefix and not fuzzy:
        # Prefer exact-case prefix matches; fall back to case-insensitive ones.
        exact = {n: e for n, e in entries.items() if n.startswith(prefix)}
        entries = exact or {n: e for n, e in entries.items() if n.lower().startswith(prefix.lower())}
    results = []
    for name, (typ, desc) in entries.items():
        if prefix and fuzzy and not fuzzy_match(prefix, name):
            continue
        results.append((name, typ == "keyword", typ, desc))
    results.sort(key=sort_key)
    return [{"name": n, "complete": n[len(prefix):], "type": t, "description": d} for n, _, t, d in results]


def complete(path, line, col, fuzzy=False, project=None):
    lines = read_source(path)
    if line < 1 or line > len(lines):
        raise SithError("line out of range: %d" % line)
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise SithError("column out of range: %d" % col)

    before = cur[:col]
    start = col
    while start > 0 and _is_ident_char(before[start - 1]):
        start -= 1
    prefix = before[start:]
    if prefix and prefix[0].isdigit():
        return []
    attribute = start > 0 and before[start - 1] == "."

    analyzer = Analyzer(path, project)
    imp = import_context_completions(analyzer, path, lines, line, before, prefix, fuzzy)
    if imp is not None:
        return imp
    tree = parse_tolerant(lines, cursor_line=line)
    ctx = ModuleCtx(tree, path, analyzer, lines)
    analyzer.static_modules[os.path.abspath(path)] = ctx

    candidates = {}  # name -> (binding, is_keyword)
    if attribute:
        expr_text = receiver_expression(before[: start - 1]).strip()
        vals = []
        if expr_text:
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    expr = ast.parse(expr_text, mode="eval").body
            except (SyntaxError, ValueError):
                expr = None
            if expr is not None:
                vals = analyzer.infer_all(expr, ctx, (line, col))
        for val in vals:
            try:
                members = analyzer.members(val)
            except RecursionError:
                members = {}
            for name, b in members.items():
                candidates.setdefault(name, (b, False))
    else:
        scopes = _scope_chain(tree, ctx, line)
        layers = list(scopes) + [ctx.globals(line)]
        for name in dir(builtins):
            if name in KEYWORD_SET:
                continue
            candidates[name] = (Binding("runtime", value=getattr(builtins, name)), False)
        for layer in reversed(layers):
            for name, b in layer.items():
                candidates[name] = (b, False)
        for kw in KEYWORDS:
            candidates.setdefault(kw, (Binding("keyword"), True))

    results = []
    for name, (b, is_kw) in candidates.items():
        if prefix:
            if fuzzy:
                if not fuzzy_match(prefix, name):
                    continue
            elif not name.lower().startswith(prefix.lower()):
                continue
        results.append((name, is_kw, b))
    results.sort(key=sort_key)

    out = []
    for name, is_kw, b in results:
        if is_kw:
            typ, desc = "keyword", name
        else:
            try:
                typ, desc = analyzer.describe(name, b)
            except RecursionError:
                typ, desc = "statement", "statement"
        out.append({"name": name, "complete": name[len(prefix):], "type": typ, "description": desc})
    return out


def _scope_chain(tree, ctx, line):
    """Return local scopes (innermost first) visible at ``line``."""
    path = find_scope_path(tree.body, line)
    scopes = []
    for idx, node in enumerate(path):
        innermost = idx == len(path) - 1
        if isinstance(node, ast.ClassDef):
            if innermost:
                scopes.append(collect_body(node.body, ctx, {}, line))
            continue
        scope = collect_params(node, ctx, {})
        collect_body(node.body, ctx, scope, line)
        scopes.append(scope)
    scopes.reverse()
    return scopes


# --------------------------------------------------------------------------- navigation


def _doc(node):
    try:
        return ast.get_docstring(node) or ""
    except TypeError:
        return ""


def _rt_doc(obj):
    try:
        return inspect.getdoc(obj) or ""
    except Exception:  # noqa: BLE001
        return ""


def _rt_full_name(obj):
    mod = getattr(obj, "__module__", None)
    qual = getattr(obj, "__qualname__", None) or getattr(obj, "__name__", None) or ""
    if inspect.ismodule(obj):
        return obj.__name__
    if mod:
        return "%s.%s" % (mod, qual)
    return qual


def _def_entry(name, typ, full_name, module_path, line, column, description, docstring):
    return {
        "name": name,
        "type": typ,
        "full_name": full_name,
        "module_path": module_path,
        "line": line,
        "column": column,
        "description": description,
        "docstring": docstring,
    }


def _func_description(node):
    try:
        params = ast.unparse(node.args)
    except Exception:  # noqa: BLE001
        params = "..."
    return "def %s(%s)" % (node.name, params)


def val_definition(val, name=None):
    k = val.kind
    if k in ("class_static", "instance_static", "function_static"):
        node, ctx = val.obj, val.ctx
        line, col = _def_name_pos(ctx, node)
        full = ctx.qualname(getattr(node, "_sith_scope", None)) + "." + node.name
        if k == "class_static":
            typ, desc = "class", "class %s" % node.name
        elif k == "instance_static":
            typ, desc = "instance", "instance of %s" % node.name
        else:
            typ, desc = "function", _func_description(node)
        return _def_entry(node.name, typ, full, ctx.rel_path(), line, col, desc, _doc(node))
    if k == "module_static":
        ctx = val.obj
        mname = ctx.module_name()
        return _def_entry(mname.split(".")[-1], "module", mname, ctx.rel_path(), 1, 0,
                          "module %s" % mname.split(".")[-1], _doc(ctx.tree))
    if k == "module_rt":
        mod = val.obj
        short = mod.__name__.split(".")[-1]
        return _def_entry(short, "module", mod.__name__, "", 0, 0, "module %s" % short, _rt_doc(mod))
    obj = val.obj
    oname = getattr(obj, "__name__", None) or name or ""
    if k == "instance_rt":
        return _def_entry(oname, "instance", _rt_full_name(obj), "", 0, 0, "instance of %s" % oname, _rt_doc(obj))
    if k == "class_rt":
        return _def_entry(oname, "class", _rt_full_name(obj), "", 0, 0, "class %s" % oname, _rt_doc(obj))
    if k == "function_rt":
        try:
            sig = str(inspect.signature(obj))
        except (TypeError, ValueError):
            sig = "(...)"
        return _def_entry(oname, "function", _rt_full_name(obj), "", 0, 0, "def %s%s" % (oname, sig), _rt_doc(obj))
    return None


def _stmt_text(ctx, node):
    try:
        text = ast.unparse(node)
    except Exception:  # noqa: BLE001
        text = ctx.line_text(node.lineno).strip()
    return text.split("\n")[0].strip()


def binding_definition(analyzer, b):
    k = b.kind
    if k in ("def", "class"):
        kind = "class_static" if k == "class" else "function_static"
        return [val_definition(Val(kind, b.node, b.ctx))]
    if k == "runtime":
        d = val_definition(val_from_obj(b.value), b.name)
        return [d] if d else []
    if k == "module":
        return [val_definition(b.value)] if b.value is not None else []
    if k == "star":
        return binding_definition(analyzer, b.extra)
    ctx = b.ctx
    if ctx is None or b.node is None:
        return []
    line, col = b.pos or (b.node.lineno, b.node.col_offset)
    name = b.name or ""
    if k == "param":
        full = ctx.qualname(b.extra) + "." + name
        return [_def_entry(name, "param", full, ctx.rel_path(), line, col, "param %s" % name, "")]
    if isinstance(b.extra, tuple) and b.extra and b.extra[0] == "attr":
        scope = b.extra[1]
    else:
        scope = getattr(b.node, "_sith_scope", None)
    full = ctx.qualname(scope) + "." + name
    if k in ("import", "importfrom"):
        typ = "module"
        if k == "importfrom":
            v = analyzer.binding_value(b)
            if v is not None:
                typ = describe_val(name, v)[0]
        return [_def_entry(name, typ, full, ctx.rel_path(), line, col, _stmt_text(ctx, b.node), "")]
    if isinstance(b.node, ast.ExceptHandler):
        desc = ctx.line_text(b.node.lineno).strip()
    elif isinstance(b.node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        desc = _stmt_text(ctx, b.node)
    else:
        desc = ctx.line_text(b.node.lineno).strip().rstrip(":")
    return [_def_entry(name, "statement", full, ctx.rel_path(), line, col, desc, "")]


def _word_at(text, col):
    if col < 0 or col > len(text):
        return None
    if col < len(text) and _is_ident_char(text[col]):
        s = col
    elif col > 0 and _is_ident_char(text[col - 1]):
        s = col - 1
    else:
        return None
    while s > 0 and _is_ident_char(text[s - 1]):
        s -= 1
    e = s
    while e < len(text) and _is_ident_char(text[e]):
        e += 1
    word = text[s:e]
    if not word or word[0].isdigit():
        return None
    if keyword.iskeyword(word) and word not in ("True", "False", "None"):
        return None
    return word, s


def _find_target(ctx, word, line, start):
    for b in ctx.all_bindings():
        if b.name == word and b.pos == (line, start):
            return ("binding", b)
    for node in ast.walk(ctx.tree):
        if isinstance(node, ast.Name) and node.id == word and (node.lineno, node.col_offset) == (line, start):
            return ("name", node)
        if (
            isinstance(node, ast.Attribute)
            and node.attr == word
            and node.end_lineno == line
            and node.end_col_offset - len(word) == start
        ):
            return ("attr", node)
        if isinstance(node, ast.Constant) and (node.lineno, node.col_offset) == (line, start) and word in (
            "True", "False", "None"
        ):
            return ("const", node)
    return (None, None)


def follow_binding(analyzer, b, seen=None):
    """Follow an import binding to its final definitions.

    Returns a list of Bindings / Vals (static definitions), or None if the
    chain cannot be resolved to project source.
    """
    seen = set() if seen is None else seen
    k = b.kind
    if k == "star":
        extra = b.extra
        if extra is None or extra.kind == "runtime":
            return None
        return follow_binding(analyzer, extra, seen)
    if k not in ("import", "importfrom"):
        return [b]
    key = (id(b.node), b.name)
    if key in seen:
        return None
    seen.add(key)
    ctx = b.ctx
    if k == "import":
        dotted, _ = b.extra
        v = analyzer.resolve_module(dotted, 0, ctx)
        return [v] if v is not None and v.kind == "module_static" else None
    module, level, name = b.extra
    mval = analyzer.resolve_module(module, level, ctx)
    if mval is None or mval.kind != "module_static":
        return None
    m = mval.obj
    if name in m.globals():
        out = []
        for b2 in analyzer.member_bindings(mval, name):
            if b2.kind == "module":
                if b2.value is not None and b2.value.kind == "module_static":
                    out.append(b2.value)
                continue
            r = follow_binding(analyzer, b2, seen)
            if r:
                out.extend(r)
        return out or None
    sub = (module + "." + name) if module else name
    v = analyzer.resolve_module(sub, level, ctx)
    return [v] if v is not None and v.kind == "module_static" else None


def _followed_definitions(analyzer, b):
    r = follow_binding(analyzer, b)
    if r is None:
        return binding_definition(analyzer, b)
    out = []
    for item in r:
        if isinstance(item, Val):
            d = val_definition(item)
            if d:
                out.append(d)
        else:
            out.extend(d for d in binding_definition(analyzer, item) if d)
    return out


def navigate(command, path, line, col, follow=False, project=None):
    lines = read_source(path)
    if line < 1 or line > len(lines):
        raise SithError("line out of range: %d" % line)
    found = _word_at(lines[line - 1], col)
    if found is None:
        raise SithError("cursor is not on a name")
    word, start = found
    analyzer = Analyzer(path, project)
    tree = parse_tolerant(lines)
    ctx = ModuleCtx(tree, path, analyzer, lines)
    analyzer.static_modules[os.path.abspath(path)] = ctx
    pos = (line, start)
    kind, target = _find_target(ctx, word, line, start)

    defs = []
    if command == "goto":
        bindings = []
        if kind == "binding":
            bindings = [target]
        elif kind == "name":
            bindings, _ = analyzer.resolve_name(word, ctx, pos)
        elif kind == "attr":
            for base in analyzer.infer_all(target.value, ctx, pos):
                bindings.extend(analyzer.member_bindings(base, word))
        elif kind == "const":
            defs.extend(filter(None, [val_definition(v) for v in analyzer.infer_all(target, ctx, pos)]))
        for b in bindings:
            if follow:
                defs.extend(_followed_definitions(analyzer, b))
            else:
                defs.extend(d for d in binding_definition(analyzer, b) if d)
    else:
        vals = []
        if kind == "binding":
            vals = analyzer.binding_values(target)
        elif kind in ("name", "const"):
            vals = analyzer.infer_all(target, ctx, pos)
        elif kind == "attr":
            for base in analyzer.infer_all(target.value, ctx, pos):
                vals.extend(analyzer.attribute_values(base, word))
        defs = [d for d in (val_definition(v) for v in _uniq_vals(vals)) if d]

    unique = []
    seen = set()
    for d in defs:
        key = json.dumps(d, sort_keys=True)
        if key not in seen:
            seen.add(key)
            unique.append(d)
    unique.sort(key=lambda d: (d["module_path"], d["line"], d["column"]))
    return unique


# --------------------------------------------------------------------------- CLI


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write("error: %s\n" % message)
        sys.exit(1)


def main(argv=None):
    parser = _Parser(prog="sith", description="Python code intelligence tool")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("complete", help="autocomplete at a cursor position")
    p.add_argument("file")
    p.add_argument("line", type=int)
    p.add_argument("col", type=int)
    p.add_argument("--fuzzy", action="store_true")
    p.add_argument("--project")
    for cmd, help_text in (("infer", "infer what the name at the cursor evaluates to"),
                           ("goto", "go to where the name at the cursor is defined")):
        p = sub.add_parser(cmd, help=help_text)
        p.add_argument("file")
        p.add_argument("line", type=int)
        p.add_argument("col", type=int)
        p.add_argument("--project")
        if cmd == "goto":
            p.add_argument("--follow-imports", dest="follow_imports", action="store_true")
    args = parser.parse_args(argv)
    if args.command not in ("complete", "infer", "goto"):
        parser.print_usage(sys.stderr)
        return 1
    # Avoid shadowing user/stdlib modules by this script's own directory.
    script_dir = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != script_dir]
    try:
        if getattr(args, "project", None) and not os.path.isdir(args.project):
            raise SithError("project directory does not exist: %s" % args.project)
        sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
        if args.command == "complete":
            result = {"completions": complete(args.file, args.line, args.col, fuzzy=args.fuzzy,
                                               project=args.project)}
        else:
            result = {"definitions": navigate(args.command, args.file, args.line, args.col,
                                               follow=getattr(args, "follow_imports", False),
                                               project=args.project)}
    except SithError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    sys.stdout.write(json.dumps(result, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
