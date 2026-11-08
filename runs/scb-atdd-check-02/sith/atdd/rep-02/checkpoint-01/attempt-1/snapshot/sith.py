#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool (autocompletion)."""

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
import sys
import types
import warnings

KEYWORDS = list(keyword.kwlist)
KEYWORD_SET = set(KEYWORDS)
MAX_DEPTH = 30


class SithError(Exception):
    pass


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


class Binding:
    """A name binding found in source or at runtime."""

    __slots__ = ("kind", "node", "ctx", "value", "lineno", "extra")

    def __init__(self, kind, node=None, ctx=None, value=None, lineno=0, extra=None):
        self.kind = kind  # def, class, assign, import, importfrom, param, runtime, star
        self.node = node
        self.ctx = ctx
        self.value = value
        self.lineno = lineno
        self.extra = extra


class Val:
    """An inferred value."""

    __slots__ = ("kind", "obj", "ctx")

    def __init__(self, kind, obj, ctx=None):
        # kinds: module_rt, module_static, class_rt, class_static,
        #        instance_rt, instance_static, function_rt, function_static
        self.kind = kind
        self.obj = obj
        self.ctx = ctx


class ModuleCtx:
    def __init__(self, tree, path, analyzer):
        self.tree = tree
        self.path = path
        self.directory = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
        self.analyzer = analyzer
        self._globals = None

    def globals(self, limit=None):
        if limit is None:
            if self._globals is None:
                self._globals = {}
                collect_body(self.tree.body, self, self._globals, None)
            return self._globals
        out = {}
        collect_body(self.tree.body, self, out, limit)
        return out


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
    out[name] = binding


def collect_stmt(stmt, ctx, out, limit):
    if limit is not None and stmt.lineno > limit:
        return
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
        _bind(out, stmt.name, Binding("def", stmt, ctx, lineno=stmt.lineno))
        return
    if isinstance(stmt, ast.ClassDef):
        _bind(out, stmt.name, Binding("class", stmt, ctx, lineno=stmt.lineno))
        return
    if isinstance(stmt, ast.Assign):
        for target in stmt.targets:
            if isinstance(target, ast.Name):
                _bind(out, target.id, Binding("assign", stmt, ctx, value=stmt.value, lineno=stmt.lineno))
            else:
                for n in _target_names(target):
                    _bind(out, n.id, Binding("assign", stmt, ctx, lineno=stmt.lineno))
    elif isinstance(stmt, ast.AnnAssign):
        if isinstance(stmt.target, ast.Name):
            _bind(out, stmt.target.id, Binding("assign", stmt, ctx, value=stmt.value, lineno=stmt.lineno))
    elif isinstance(stmt, ast.AugAssign):
        if isinstance(stmt.target, ast.Name) and stmt.target.id not in out:
            _bind(out, stmt.target.id, Binding("assign", stmt, ctx, lineno=stmt.lineno))
    elif isinstance(stmt, (ast.For, ast.AsyncFor)):
        for n in _target_names(stmt.target):
            _bind(out, n.id, Binding("assign", stmt, ctx, lineno=stmt.lineno))
    elif isinstance(stmt, (ast.With, ast.AsyncWith)):
        for item in stmt.items:
            if item.optional_vars is not None:
                for n in _target_names(item.optional_vars):
                    _bind(out, n.id, Binding("assign", stmt, ctx, lineno=stmt.lineno))
    elif isinstance(stmt, ast.Import):
        for alias in stmt.names:
            if alias.asname:
                _bind(out, alias.asname, Binding("import", stmt, ctx, lineno=stmt.lineno, extra=(alias.name, True)))
            else:
                top = alias.name.split(".")[0]
                _bind(out, top, Binding("import", stmt, ctx, lineno=stmt.lineno, extra=(top, False)))
    elif isinstance(stmt, ast.ImportFrom):
        for alias in stmt.names:
            if alias.name == "*":
                for name, b in ctx.analyzer.star_bindings(stmt, ctx).items():
                    _bind(out, name, b)
            else:
                _bind(
                    out,
                    alias.asname or alias.name,
                    Binding("importfrom", stmt, ctx, lineno=stmt.lineno, extra=(stmt.module, stmt.level, alias.name)),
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
                        _bind(out, sub.target.id, Binding("assign", stmt, ctx, value=sub.value, lineno=stmt.lineno))
    # Recurse into compound statement bodies.
    for field in ("body", "orelse", "finalbody"):
        sub = getattr(stmt, field, None)
        if isinstance(sub, list):
            collect_body(sub, ctx, out, limit)
    for handler in getattr(stmt, "handlers", None) or []:
        if limit is not None and handler.lineno > limit:
            continue
        if handler.name:
            _bind(out, handler.name, Binding("assign", handler, ctx, lineno=handler.lineno))
        collect_body(handler.body, ctx, out, limit)
    for case in getattr(stmt, "cases", None) or []:
        for sub in ast.walk(case.pattern):
            name = getattr(sub, "name", None)
            if isinstance(name, str):
                _bind(out, name, Binding("assign", stmt, ctx, lineno=stmt.lineno))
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
        out[a.arg] = Binding("param", a, ctx, lineno=func.lineno)
    return out


# --------------------------------------------------------------------------- analyzer


class Analyzer:
    def __init__(self, path):
        self.path = os.path.abspath(path)
        self.directory = os.path.dirname(self.path)
        self.static_modules = {}
        self.rt_modules = {}
        self._star_guard = set()

    # ---- module resolution

    def _find_local_module_file(self, base_dir, dotted):
        parts = dotted.split(".") if dotted else []
        cur = base_dir
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            pkg = os.path.join(cur, part)
            if last:
                f = pkg + ".py"
                if os.path.isfile(f):
                    return f
                init = os.path.join(pkg, "__init__.py")
                if os.path.isfile(init):
                    return init
                return None
            if os.path.isdir(pkg):
                cur = pkg
            else:
                return None
        init = os.path.join(cur, "__init__.py")
        return init if os.path.isfile(init) else None

    def static_module(self, filename):
        filename = os.path.abspath(filename)
        if filename in self.static_modules:
            return self.static_modules[filename]
        self.static_modules[filename] = None
        try:
            with open(filename, "rb") as fh:
                text = fh.read().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        if text.startswith("﻿"):
            text = text[1:]
        tree = parse_tolerant([l.rstrip("\r") for l in text.split("\n")])
        ctx = ModuleCtx(tree, filename, self)
        self.static_modules[filename] = ctx
        return ctx

    def runtime_module(self, dotted):
        if dotted in self.rt_modules:
            return self.rt_modules[dotted]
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
        base_dir = ctx.directory if ctx is not None else self.directory
        if level:
            for _ in range(level - 1):
                base_dir = os.path.dirname(base_dir)
            f = self._find_local_module_file(base_dir, dotted or "")
            if f:
                m = self.static_module(f)
                return Val("module_static", m) if m else None
            return None
        if not dotted:
            return None
        f = self._find_local_module_file(base_dir, dotted)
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
                        out[name] = Binding("star", stmt, ctx, lineno=stmt.lineno, extra=b)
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
                    out[name] = Binding("star", stmt, ctx, lineno=stmt.lineno, extra=Binding("runtime", value=obj))
            return out
        finally:
            self._star_guard.discard(key)

    # ---- inference

    def binding_value(self, b, depth=0, scopes=None):
        if b is None or depth > MAX_DEPTH:
            return None
        k = b.kind
        if k == "def":
            return Val("function_static", b.node, b.ctx)
        if k == "class":
            return Val("class_static", b.node, b.ctx)
        if k == "runtime":
            return val_from_obj(b.value)
        if k == "star":
            return self.binding_value(b.extra, depth + 1)
        if k == "import":
            dotted, _ = b.extra
            return self.resolve_module(dotted, 0, b.ctx)
        if k == "importfrom":
            module, level, name = b.extra
            mval = self.resolve_module(module, level, b.ctx)
            if mval is not None:
                attr = self.attribute_value(mval, name, depth + 1)
                if attr is not None:
                    return attr
            sub = (module + "." + name) if module else name
            return self.resolve_module(sub, level, b.ctx)
        if k == "assign":
            if b.value is None:
                return None
            return self.infer(b.value, b.ctx, depth + 1, scopes)
        return None

    def lookup(self, name, ctx, scopes=None):
        for scope in scopes or []:
            if name in scope:
                return scope[name]
        g = ctx.globals()
        if name in g:
            return g[name]
        if hasattr(builtins, name):
            return Binding("runtime", value=getattr(builtins, name))
        return None

    def infer(self, expr, ctx, depth=0, scopes=None):
        if depth > MAX_DEPTH or expr is None:
            return None
        if isinstance(expr, ast.Constant):
            return Val("instance_rt", type(expr.value))
        if isinstance(expr, ast.JoinedStr):
            return Val("instance_rt", str)
        if isinstance(expr, (ast.List, ast.ListComp)):
            return Val("instance_rt", list)
        if isinstance(expr, (ast.Dict, ast.DictComp)):
            return Val("instance_rt", dict)
        if isinstance(expr, (ast.Set, ast.SetComp)):
            return Val("instance_rt", set)
        if isinstance(expr, ast.Tuple):
            return Val("instance_rt", tuple)
        if isinstance(expr, ast.GeneratorExp):
            return Val("instance_rt", types.GeneratorType)
        if isinstance(expr, ast.Lambda):
            return Val("function_rt", (lambda: None))
        if isinstance(expr, ast.NamedExpr):
            return self.infer(expr.value, ctx, depth + 1, scopes)
        if isinstance(expr, ast.Name):
            b = self.lookup(expr.id, ctx, scopes)
            return self.binding_value(b, depth + 1, scopes if b is not None and b.kind == "assign" else None)
        if isinstance(expr, ast.Attribute):
            base = self.infer(expr.value, ctx, depth + 1, scopes)
            if base is None:
                return None
            return self.attribute_value(base, expr.attr, depth + 1)
        if isinstance(expr, ast.Call):
            func = self.infer(expr.func, ctx, depth + 1, scopes)
            if func is None:
                return None
            if func.kind == "class_static":
                return Val("instance_static", func.obj, func.ctx)
            if func.kind == "class_rt":
                if func.obj is type:
                    return None
                return Val("instance_rt", func.obj)
            return None
        if isinstance(expr, ast.BinOp):
            left = self.infer(expr.left, ctx, depth + 1, scopes)
            right = self.infer(expr.right, ctx, depth + 1, scopes)
            if left and right and left.kind == right.kind == "instance_rt" and left.obj is right.obj:
                if left.obj in (str, int, float, list, tuple, bytes, complex, set):
                    return left
            return None
        if isinstance(expr, ast.BoolOp) or isinstance(expr, ast.Compare):
            if isinstance(expr, ast.Compare):
                return Val("instance_rt", bool)
            return None
        if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
            return Val("instance_rt", bool)
        return None

    # ---- members

    def class_members(self, cls_node, ctx, depth=0, seen=None):
        seen = seen or set()
        key = (id(cls_node),)
        if key in seen or depth > MAX_DEPTH:
            return {}
        seen.add(key)
        members = {}
        has_rt_base = False
        for base in reversed(cls_node.bases):
            bval = self.infer(base, ctx, depth + 1)
            if bval is None:
                continue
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
        for base in reversed(cls_node.bases):
            bval = self.infer(base, ctx, depth + 1)
            if bval is not None and bval.kind == "class_static":
                attrs.update(self.instance_attrs(bval.obj, bval.ctx, depth + 1, seen))
        for stmt in cls_node.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == "__init__":
                params = list(getattr(stmt.args, "posonlyargs", [])) + list(stmt.args.args)
                if not params:
                    continue
                self_name = params[0].arg
                local_scope = collect_params(stmt, ctx, {})
                collect_body(stmt.body, ctx, local_scope, None)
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
                                attrs.setdefault(
                                    node.attr,
                                    Binding("assign", sub, ctx, value=v, lineno=sub.lineno, extra=local_scope),
                                )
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
                m.setdefault(n, b)
            return m
        if k in ("class_rt", "instance_rt"):
            return _runtime_members(val.obj)
        if k in ("function_rt", "function_static"):
            return _runtime_members(types.FunctionType)
        return {}

    def attribute_value(self, val, name, depth=0):
        if depth > MAX_DEPTH:
            return None
        if val.kind == "module_rt":
            try:
                obj = getattr(val.obj, name)
            except Exception:  # noqa: BLE001
                sub = self.runtime_module(val.obj.__name__ + "." + name)
                return Val("module_rt", sub) if sub is not None else None
            return val_from_obj(obj)
        if val.kind == "module_static":
            g = val.obj.globals()
            if name in g:
                return self.binding_value(g[name], depth + 1)
            return None
        if val.kind in ("class_rt", "instance_rt"):
            try:
                obj = getattr(val.obj, name)
            except Exception:  # noqa: BLE001
                return None
            return val_from_obj(obj)
        m = self.members(val, depth + 1)
        b = m.get(name)
        if b is None:
            return None
        return self.binding_value(b, depth + 1, [b.extra] if b.kind == "assign" and isinstance(b.extra, dict) else None)

    # ---- describing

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
        local_scopes = scopes
        if b.kind == "assign" and isinstance(b.extra, dict):
            local_scopes = [b.extra]
        try:
            val = self.binding_value(b, 0, local_scopes)
        except RecursionError:
            val = None
        if val is None:
            return "statement", "statement"
        if b.kind == "assign" and val.kind not in ("instance_rt", "instance_static"):
            # Aliases of modules/classes/functions keep their kind.
            return describe_val(name, val)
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
            out[n] = Binding("assign")
            continue
        out[n] = Binding("runtime", value=value)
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


def complete(path, line, col, fuzzy=False):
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
    lines = [l.rstrip("\r") for l in text.split("\n")]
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

    analyzer = Analyzer(path)
    tree = parse_tolerant(lines, cursor_line=line)
    ctx = ModuleCtx(tree, path, analyzer)
    analyzer.static_modules[os.path.abspath(path)] = ctx

    candidates = {}  # name -> (binding, is_keyword)
    scopes = []
    if attribute:
        expr_text = receiver_expression(before[: start - 1]).strip()
        val = None
        if expr_text:
            # Build the scope chain for name lookup at the cursor.
            scopes = _scope_chain(tree, ctx, line)
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    expr = ast.parse(expr_text, mode="eval").body
            except (SyntaxError, ValueError):
                expr = None
            if expr is not None:
                try:
                    val = analyzer.infer(expr, ctx, 0, scopes)
                except RecursionError:
                    val = None
        if val is not None:
            for name, b in analyzer.members(val).items():
                candidates[name] = (b, False)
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
                typ, desc = analyzer.describe(name, b, scopes)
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
    args = parser.parse_args(argv)
    if args.command != "complete":
        parser.print_usage(sys.stderr)
        return 1
    # Avoid shadowing user/stdlib modules by this script's own directory.
    script_dir = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != script_dir]
    try:
        sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
        comps = complete(args.file, args.line, args.col, fuzzy=args.fuzzy)
    except SithError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    sys.stdout.write(json.dumps({"completions": comps}, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
