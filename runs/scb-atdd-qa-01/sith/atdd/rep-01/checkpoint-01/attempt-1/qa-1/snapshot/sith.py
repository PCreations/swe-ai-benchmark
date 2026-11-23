#!/usr/bin/env python3
"""sith - a small static Python code-intelligence tool.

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

INF = float("inf")
MAX_DEPTH = 40
KEYWORDS = list(keyword.kwlist)
KEYWORD_SET = set(KEYWORDS)


class SithError(Exception):
    pass


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------


class ModuleVal:
    def __init__(self, name, obj=None, ctx=None):
        self.name = name
        self.obj = obj  # runtime module
        self.ctx = ctx  # FileCtx for local modules


class ClassVal:
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope  # scope in which the class is defined


class InstanceVal:
    def __init__(self, cls):
        self.cls = cls


class FuncVal:
    def __init__(self, node):
        self.node = node


class RtVal:
    """A runtime object (class, function, or other object)."""

    def __init__(self, obj):
        self.obj = obj


class RtInst:
    """An instance of a runtime class."""

    def __init__(self, cls):
        self.cls = cls


def wrap(obj):
    if inspect.isdatadescriptor(obj) and not isinstance(obj, type):
        return None  # e.g. getset/member descriptors: value unknown statically
    if inspect.ismodule(obj):
        return ModuleVal(getattr(obj, "__name__", "?"), obj=obj)
    if isinstance(obj, type) or inspect.isroutine(obj):
        return RtVal(obj)
    if callable(obj) and not isinstance(obj, (str, bytes, int, float)):
        return RtVal(obj)
    return RtInst(type(obj))


def describe(name, val):
    if isinstance(val, ModuleVal):
        return "module", "module %s" % name
    if isinstance(val, ClassVal):
        return "class", "class %s" % name
    if isinstance(val, FuncVal):
        return "function", "def %s(...)" % name
    if isinstance(val, InstanceVal):
        return "instance", "instance of %s" % val.cls.node.name
    if isinstance(val, RtInst):
        return "instance", "instance of %s" % val.cls.__name__
    if isinstance(val, RtVal):
        obj = val.obj
        if isinstance(obj, type):
            return "class", "class %s" % name
        if inspect.isroutine(obj) or callable(obj):
            return "function", "def %s(...)" % name
        return "instance", "instance of %s" % type(obj).__name__
    return "statement", "statement"


# ---------------------------------------------------------------------------
# Files, scopes, definitions
# ---------------------------------------------------------------------------


class Def:
    def __init__(self, name, kind, node, scope, extra=None):
        self.name = name
        self.kind = kind
        self.node = node
        self.scope = scope
        self.extra = extra


class FileCtx:
    def __init__(self, path, tree):
        self.path = path
        self.dir = os.path.dirname(os.path.abspath(path))
        self.tree = tree
        self.module_scope = Scope(tree, None, self)


_FILE_CACHE = {}


def load_local(path):
    path = os.path.abspath(path)
    if path in _FILE_CACHE:
        return _FILE_CACHE[path]
    _FILE_CACHE[path] = None  # cycle guard
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        tree = tolerant_parse(text.replace("\r\n", "\n").split("\n"))
    except (OSError, UnicodeDecodeError):
        return None
    ctx = FileCtx(path, tree)
    _FILE_CACHE[path] = ctx
    return ctx


def walk_stmts(body):
    for stmt in body:
        yield stmt
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for field in ("body", "orelse", "finalbody"):
            sub = getattr(stmt, field, None)
            if isinstance(sub, list):
                yield from walk_stmts(sub)
        for h in getattr(stmt, "handlers", None) or []:
            yield from walk_stmts(h.body)
        for case in getattr(stmt, "cases", None) or []:
            yield from walk_stmts(case.body)


def _target_names(target):
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            yield from _target_names(elt)
    elif isinstance(target, ast.Starred):
        yield from _target_names(target.value)


class Scope:
    def __init__(self, node, parent, ctx):
        self.node = node
        self.parent = parent
        self.ctx = ctx
        self._cache = {}

    @property
    def is_class(self):
        return isinstance(self.node, ast.ClassDef)

    @property
    def is_function(self):
        return isinstance(self.node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))

    def defs(self, upto=INF):
        if upto in self._cache:
            return self._cache[upto]
        result = {}
        self._cache[upto] = result
        if self.is_function:
            self._add_params(result)
        for stmt in walk_stmts(self.node.body):
            if stmt.lineno > upto:
                continue
            self._add_stmt(stmt, result)
        return result

    def _add_params(self, result):
        args = self.node.args
        all_args = list(args.posonlyargs) + list(args.args)
        first = all_args[0].arg if all_args else None
        for a in all_args + list(args.kwonlyargs):
            result[a.arg] = Def(a.arg, "param", a, self)
        for a in (args.vararg, args.kwarg):
            if a is not None:
                result[a.arg] = Def(a.arg, "param", a, self)
        if first and self.parent is not None and self.parent.is_class:
            decos = {getattr(d, "id", None) for d in self.node.decorator_list}
            if "staticmethod" not in decos:
                cls = ClassVal(self.parent.node, self.parent.parent)
                val = cls if "classmethod" in decos else InstanceVal(cls)
                result[first] = Def(first, "param", all_args[0], self, extra=val)

    def _add_stmt(self, stmt, result):
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            result[stmt.name] = Def(stmt.name, "def", stmt, self)
        elif isinstance(stmt, ast.ClassDef):
            result[stmt.name] = Def(stmt.name, "class", stmt, self)
        elif isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.asname:
                    result[alias.asname] = Def(alias.asname, "import", stmt, self, alias.name)
                else:
                    first = alias.name.split(".")[0]
                    result[first] = Def(first, "import", stmt, self, first)
        elif isinstance(stmt, ast.ImportFrom):
            for alias in stmt.names:
                if alias.name == "*":
                    mod = resolve_module(stmt.module or "", self.ctx, stmt.level)
                    for n, val in star_names(mod).items():
                        result[n] = Def(n, "value", stmt, self, val)
                else:
                    bound = alias.asname or alias.name
                    result[bound] = Def(bound, "importfrom", stmt, self,
                                        (stmt.module or "", stmt.level, alias.name))
        elif isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                self._add_assign(target, stmt.value, stmt, result)
        elif isinstance(stmt, ast.AnnAssign):
            if isinstance(stmt.target, ast.Name):
                result[stmt.target.id] = Def(stmt.target.id, "assign", stmt, self, stmt.value)
        elif isinstance(stmt, ast.AugAssign):
            if isinstance(stmt.target, ast.Name) and stmt.target.id not in result:
                result[stmt.target.id] = Def(stmt.target.id, "assign", stmt, self, None)
        elif isinstance(stmt, (ast.For, ast.AsyncFor)):
            for n in _target_names(stmt.target):
                result[n] = Def(n, "assign", stmt, self, None)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                if item.optional_vars is not None:
                    for n in _target_names(item.optional_vars):
                        result[n] = Def(n, "assign", stmt, self, None)
        if isinstance(stmt, (ast.Try, getattr(ast, "TryStar", ast.Try))):
            for h in stmt.handlers:
                if h.name and h.lineno <= INF:
                    result[h.name] = Def(h.name, "assign", h, self, None)
        # walrus expressions in simple statements
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for field in ("value", "test", "iter"):
                sub = getattr(stmt, field, None)
                if isinstance(sub, ast.AST):
                    for node in ast.walk(sub):
                        if isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
                            result[node.target.id] = Def(node.target.id, "assign", stmt,
                                                         self, node.value)

    def _add_assign(self, target, value, stmt, result):
        if isinstance(target, ast.Name):
            result[target.id] = Def(target.id, "assign", stmt, self, value)
        elif isinstance(target, (ast.Tuple, ast.List)):
            if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(target.elts) \
                    and not any(isinstance(e, ast.Starred) for e in target.elts):
                for t, v in zip(target.elts, value.elts):
                    self._add_assign(t, v, stmt, result)
            else:
                for n in _target_names(target):
                    result[n] = Def(n, "assign", stmt, self, None)
        elif isinstance(target, ast.Starred):
            for n in _target_names(target):
                result[n] = Def(n, "assign", stmt, self, None)


def visible(scope, line):
    """Visible names (innermost first wins) excluding builtins."""
    result = {}
    s = scope
    innermost = True
    while s is not None:
        if not s.is_class or innermost:
            for name, d in s.defs(line).items():
                result.setdefault(name, d)
        innermost = False
        s = s.parent
    return result


def lookup(name, scope, line):
    s = scope
    innermost = True
    while s is not None:
        if not s.is_class or innermost:
            d = s.defs(line).get(name)
            if d is not None:
                return d
        innermost = False
        s = s.parent
    return None


# ---------------------------------------------------------------------------
# Module resolution
# ---------------------------------------------------------------------------


def _local_module_path(base, parts):
    p = os.path.join(base, *parts)
    if os.path.isfile(p + ".py"):
        return p + ".py"
    init = os.path.join(p, "__init__.py")
    if os.path.isfile(init):
        return init
    return None


def runtime_import(name):
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return importlib.import_module(name)
    except BaseException:
        return None


def resolve_module(name, ctx, level=0):
    parts = [p for p in name.split(".") if p]
    if level > 0:
        base = ctx.dir
        for _ in range(level - 1):
            base = os.path.dirname(base)
        if not parts:
            path = os.path.join(base, "__init__.py")
        else:
            path = _local_module_path(base, parts)
        if path and os.path.isfile(path):
            local = load_local(path)
            if local is not None:
                return ModuleVal(name or os.path.basename(base), ctx=local)
        return None
    if not parts:
        return None
    path = _local_module_path(ctx.dir, parts)
    if path and os.path.abspath(path) != os.path.abspath(ctx.path):
        local = load_local(path)
        if local is not None:
            return ModuleVal(name, ctx=local)
    mod = runtime_import(name)
    if mod is not None:
        return ModuleVal(name, obj=mod)
    return None


def star_names(mod):
    out = {}
    if mod is None:
        return out
    if mod.obj is not None:
        names = getattr(mod.obj, "__all__", None)
        if not isinstance(names, (list, tuple)):
            names = [n for n in dir(mod.obj) if not n.startswith("_")]
        for n in names:
            try:
                out[n] = wrap(getattr(mod.obj, n))
            except Exception:
                pass
    elif mod.ctx is not None:
        for n, d in mod.ctx.module_scope.defs().items():
            if not n.startswith("_"):
                out[n] = infer_def(d)
    return out


# ---------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------

_LITERAL_TYPES = {
    ast.List: list, ast.ListComp: list,
    ast.Dict: dict, ast.DictComp: dict,
    ast.Set: set, ast.SetComp: set,
    ast.Tuple: tuple, ast.JoinedStr: str,
}

_in_progress = set()


def infer_def(d, depth=0):
    if d is None or depth > MAX_DEPTH:
        return None
    key = id(d)
    if key in _in_progress:
        return None
    _in_progress.add(key)
    try:
        return _infer_def(d, depth)
    except RecursionError:
        return None
    finally:
        _in_progress.discard(key)


def _infer_def(d, depth):
    if d.kind == "def":
        return FuncVal(d.node)
    if d.kind == "class":
        return ClassVal(d.node, d.scope)
    if d.kind == "value":
        return d.extra
    if d.kind == "param":
        return d.extra
    if d.kind == "import":
        mod = resolve_module(d.extra, d.scope.ctx)
        return mod if mod is not None else ModuleVal(d.extra)
    if d.kind == "importfrom":
        modname, level, attr = d.extra
        mod = resolve_module(modname, d.scope.ctx, level)
        if mod is None:
            return None
        val = get_attr(mod, attr, depth + 1)
        if val is None:
            sub = (modname + "." + attr) if modname else attr
            val = resolve_module(sub, d.scope.ctx, level)
        return val
    if d.kind == "assign":
        if d.extra is None:
            return None
        return infer_expr(d.extra, d.scope, d.node.lineno - 1, depth + 1)
    return None


def infer_expr(expr, scope, line, depth=0):
    if depth > MAX_DEPTH or expr is None:
        return None
    if isinstance(expr, ast.Constant):
        return RtInst(type(expr.value))
    for node_type, py_type in _LITERAL_TYPES.items():
        if isinstance(expr, node_type):
            return RtInst(py_type)
    if isinstance(expr, ast.Name):
        d = lookup(expr.id, scope, line)
        if d is not None:
            return infer_def(d, depth + 1)
        if hasattr(builtins, expr.id):
            return wrap(getattr(builtins, expr.id))
        return None
    if isinstance(expr, ast.Attribute):
        base = infer_expr(expr.value, scope, line, depth + 1)
        return get_attr(base, expr.attr, depth + 1)
    if isinstance(expr, ast.Call):
        func = infer_expr(expr.func, scope, line, depth + 1)
        if isinstance(func, ClassVal):
            return InstanceVal(func)
        if isinstance(func, RtVal) and isinstance(func.obj, type):
            return RtInst(func.obj)
        return None
    return None


def get_attr(val, name, depth=0):
    if val is None or depth > MAX_DEPTH:
        return None
    if isinstance(val, (ClassVal, InstanceVal)):
        members = class_members(val.cls if isinstance(val, InstanceVal) else val,
                                instance=isinstance(val, InstanceVal))
        m = members.get(name)
        if m is None:
            return None
        return m if not isinstance(m, Def) else infer_def(m, depth + 1)
    if isinstance(val, ModuleVal):
        if val.obj is not None:
            if hasattr(val.obj, name):
                try:
                    return wrap(getattr(val.obj, name))
                except Exception:
                    return None
            sub = runtime_import(val.obj.__name__ + "." + name)
            return ModuleVal(name, obj=sub) if sub is not None else None
        if val.ctx is not None:
            d = val.ctx.module_scope.defs().get(name)
            if d is not None:
                return infer_def(d, depth + 1)
            if os.path.basename(val.ctx.path) == "__init__.py":
                path = _local_module_path(val.ctx.dir, [name])
                if path:
                    local = load_local(path)
                    if local is not None:
                        return ModuleVal(name, ctx=local)
        return None
    if isinstance(val, RtVal):
        try:
            return wrap(getattr(val.obj, name))
        except Exception:
            return None
    if isinstance(val, RtInst):
        try:
            return wrap(getattr(val.cls, name))
        except Exception:
            return None
    return None


def class_members(cls, instance=False, seen=None):
    """Return dict name -> Def or value for a statically known class."""
    if seen is None:
        seen = set()
    if id(cls.node) in seen or len(seen) > MAX_DEPTH:
        return {}
    seen.add(id(cls.node))
    out = {}
    # bases first, so that own members override
    for base_expr in reversed(cls.node.bases):
        base = infer_expr(base_expr, cls.scope, cls.node.lineno - 1)
        if isinstance(base, ClassVal):
            out.update(class_members(base, instance, seen))
        elif isinstance(base, RtVal) and isinstance(base.obj, type) and base.obj is not object:
            for n in dir(base.obj):
                try:
                    out[n] = wrap(getattr(base.obj, n))
                except Exception:
                    pass
    class_scope = Scope(cls.node, cls.scope, cls.scope.ctx)
    if instance:
        for stmt in cls.node.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == "__init__":
                out.update(_self_attrs(stmt, class_scope))
    out.update(class_scope.defs())
    return out


def _self_attrs(func, class_scope):
    args = list(func.args.posonlyargs) + list(func.args.args)
    if not args:
        return {}
    self_name = args[0].arg
    fscope = Scope(func, class_scope, class_scope.ctx)
    out = {}
    for node in ast.walk(func):
        targets = []
        value = None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets, value = [node.target], getattr(node, "value", None)
        for t in targets:
            if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                    and t.value.id == self_name:
                if t.attr not in out or value is not None:
                    out[t.attr] = Def(t.attr, "assign", node, fscope,
                                      value if not isinstance(node, ast.AugAssign) else None)
    return out


def list_attributes(val):
    """Return dict name -> (type, description)."""
    out = {}
    if val is None:
        return out
    if isinstance(val, (ClassVal, InstanceVal)):
        cls = val.cls if isinstance(val, InstanceVal) else val
        for n, m in class_members(cls, instance=isinstance(val, InstanceVal)).items():
            v = infer_def(m) if isinstance(m, Def) else m
            out[n] = describe(n, v)
        return out
    if isinstance(val, ModuleVal):
        if val.obj is not None:
            for n in dir(val.obj):
                if n.startswith("_"):
                    continue
                try:
                    out[n] = describe(n, wrap(getattr(val.obj, n)))
                except Exception:
                    out[n] = ("statement", "statement")
        elif val.ctx is not None:
            for n, d in val.ctx.module_scope.defs().items():
                if not n.startswith("_"):
                    out[n] = describe(n, infer_def(d))
        return out
    obj = val.obj if isinstance(val, RtVal) else val.cls
    for n in dir(obj):
        try:
            out[n] = describe(n, wrap(getattr(obj, n)))
        except Exception:
            out[n] = ("statement", "statement")
    return out


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _indent_of(line):
    return line[: len(line) - len(line.lstrip(" \t"))]


_BLOCK_RE = re.compile(r"expected an indented block after .* on line (\d+)")


def tolerant_parse(lines):
    lines = list(lines)
    patched = set()
    replaced = set()
    for _ in range(len(lines) * 3 + 10):
        try:
            return ast.parse("\n".join(lines))
        except SyntaxError as e:
            ln = e.lineno
            m = _BLOCK_RE.search(str(e.msg or ""))
            if m:
                hdr = int(m.group(1))
                if 1 <= hdr <= len(lines) and hdr not in patched \
                        and lines[hdr - 1].rstrip().endswith(":"):
                    patched.add(hdr)
                    lines[hdr - 1] = lines[hdr - 1].rstrip() + " pass"
                    continue
            if ln is not None and 1 <= ln <= len(lines) and lines[ln - 1].strip() \
                    and ln not in replaced and ln not in patched:
                replaced.add(ln)
                lines[ln - 1] = _indent_of(lines[ln - 1]) + "pass"
                continue
            if ln is None or ln < 1 or ln > len(lines) or lines[ln - 1].strip() == "":
                # Find the last non-blank line and drop it.
                idx = None
                for i in range(min(len(lines), ln or len(lines)) - 1, -1, -1):
                    if lines[i].strip():
                        idx = i
                        break
                if idx is None:
                    for i in range(len(lines) - 1, -1, -1):
                        if lines[i].strip():
                            idx = i
                            break
                if idx is None:
                    break
                lines[idx] = ""
            else:
                lines[ln - 1] = ""
        except (ValueError, RecursionError):
            break
    return ast.Module(body=[], type_ignores=[])


# ---------------------------------------------------------------------------
# Completion
# ---------------------------------------------------------------------------


def _is_ident_char(ch):
    return ch == "_" or ch.isalnum()


def _scan_receiver(text):
    """Scan backwards from the end of text to find a receiver expression."""
    i = len(text) - 1
    closing = {")": "(", "]": "[", "}": "{"}
    while i >= 0:
        ch = text[i]
        if _is_ident_char(ch) or ch == ".":
            i -= 1
        elif ch in closing:
            depth = 0
            while i >= 0:
                c = text[i]
                if c in closing:
                    depth += 1
                elif c in "([{":
                    depth -= 1
                    if depth == 0:
                        break
                elif c in "\"'":
                    j = text.rfind(c, 0, i)
                    if j < 0:
                        return ""
                    i = j
                i -= 1
            if i < 0:
                return ""
            i -= 1
        elif ch in "\"'":
            j = text.rfind(ch, 0, i)
            if j < 0:
                return ""
            i = j - 1
            while i >= 0 and text[i].isalpha():  # string prefixes like f, r, b
                i -= 1
        else:
            break
    return text[i + 1:].strip()


def _matches(name, prefix, fuzzy):
    if not prefix:
        return True
    n = name.lower()
    p = prefix.lower()
    if not fuzzy:
        return n.startswith(p)
    it = iter(n)
    return all(ch in it for ch in p)


def _find_scope(scope, line, cursor_indent, lines):
    for stmt in walk_stmts(scope.node.body):
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if stmt.lineno >= line:
            continue
        inside = line <= stmt.end_lineno
        if not inside and cursor_indent > stmt.col_offset:
            inside = True
            for ln in range(stmt.end_lineno + 1, line):
                text = lines[ln - 1]
                if text.strip() and len(_indent_of(text)) <= stmt.col_offset:
                    inside = False
                    break
        if inside:
            return _find_scope(Scope(stmt, scope, scope.ctx), line, cursor_indent, lines)
    return scope


def _sort_key(item):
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


def _parses_standalone(text):
    text = text.strip()
    if not text:
        return False
    try:
        ast.parse(text)
    except (SyntaxError, ValueError):
        return False
    return True


def _cursor_line_replacement(cur, rest, prefix, indent):
    """Pick a parseable stand-in for the cursor line that keeps whatever
    definitions it holds (names are visible from their definition line)."""
    is_attr = rest.endswith(".")
    if not prefix and not is_attr and _parses_standalone(cur):
        return indent + cur.strip()
    head = rest
    if is_attr:
        head = rest[:-1]
        receiver = _scan_receiver(head)
        head = head.rstrip()
        if receiver and head.endswith(receiver):
            head = head[: len(head) - len(receiver)]
    if _parses_standalone(head):
        return indent + head.strip()
    return (indent + "pass") if (indent or cur.strip()) else ""


def complete(path, line, col, fuzzy):
    if not os.path.isfile(path):
        raise SithError("not a regular file: %s" % path)
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SithError("file is not valid UTF-8: %s" % path)
    except OSError as e:
        raise SithError("cannot read file: %s" % e)
    if text.startswith("﻿"):
        text = text[1:]
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if len(lines) > 1 and lines[-1] == "":
        lines.pop()
    if line < 1 or line > len(lines):
        raise SithError("line out of range")
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise SithError("column out of range")

    before = cur[:col]
    i = len(before)
    while i > 0 and _is_ident_char(before[i - 1]):
        i -= 1
    prefix = before[i:]
    rest = before[:i]

    # Build a parseable version of the source.
    work = list(lines)
    indent = _indent_of(cur)
    work[line - 1] = _cursor_line_replacement(cur, rest, prefix, indent)
    tree = tolerant_parse(work)
    ctx = FileCtx(path, tree)
    _FILE_CACHE[os.path.abspath(path)] = ctx
    scope = _find_scope(ctx.module_scope, line, len(_indent_of(before)), lines)

    results = []
    if prefix and prefix[0].isdigit():
        return results

    if rest.endswith("."):
        receiver = _scan_receiver(rest[:-1])
        if not receiver or receiver[0].isdigit() and "." not in receiver:
            return results
        try:
            expr = ast.parse(receiver, mode="eval").body
        except SyntaxError:
            return results
        val = infer_expr(expr, scope, line)
        for name, (typ, desc) in list_attributes(val).items():
            if _matches(name, prefix, fuzzy):
                results.append({"name": name, "complete": name[len(prefix):],
                                "type": typ, "description": desc})
    else:
        seen = set()
        for name, d in visible(scope, line).items():
            seen.add(name)
            if not _matches(name, prefix, fuzzy):
                continue
            if d.kind == "param":
                typ, desc = "param", "param %s" % name
            else:
                typ, desc = describe(name, infer_def(d))
            results.append({"name": name, "complete": name[len(prefix):],
                            "type": typ, "description": desc})
        for name in dir(builtins):
            if name in seen or name in KEYWORD_SET or not _matches(name, prefix, fuzzy):
                continue
            typ, desc = describe(name, wrap(getattr(builtins, name)))
            results.append({"name": name, "complete": name[len(prefix):],
                            "type": typ, "description": desc})
        for kw in KEYWORDS:
            if _matches(kw, prefix, fuzzy):
                results.append({"name": kw, "complete": kw[len(prefix):],
                                "type": "keyword", "description": kw})
    results.sort(key=_sort_key)
    return results


def main(argv):
    args = [a for a in argv if a != "--fuzzy"]
    fuzzy = len(args) != len(argv)
    if len(args) != 4 or args[0] != "complete":
        sys.stderr.write("usage: python sith.py complete <file> <line> <col> [--fuzzy]\n")
        return 1
    try:
        line = int(args[2])
        col = int(args[3])
    except ValueError:
        sys.stderr.write("error: line and col must be integers\n")
        return 1
    try:
        sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
        comps = complete(args[1], line, col, fuzzy)
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    out = json.dumps({"completions": comps}, separators=(",", ":"))
    sys.stdout.write(out + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
