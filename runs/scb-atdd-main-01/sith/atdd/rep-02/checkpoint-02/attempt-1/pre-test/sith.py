"""sith - a small static Python code-completion tool.

Usage: python sith.py complete <file> <line> <col> [--fuzzy]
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

KEYWORDS = list(keyword.kwlist)
KEYWORD_SET = set(KEYWORDS)

# Avoid importing things from the directory containing this script.
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != _SCRIPT_DIR]


class SithError(Exception):
    pass


# --------------------------------------------------------------------------- values


class RtVal:
    """A runtime (imported) Python object."""

    def __init__(self, obj):
        self.obj = obj


class AstModule:
    def __init__(self, name, scope):
        self.name = name
        self.scope = scope


class AstClass:
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope  # scope in which the class is defined
        self.name = node.name


class AstFunc:
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope


class Instance:
    def __init__(self, cls):
        self.cls = cls  # RtVal (class) or AstClass

    @property
    def cls_name(self):
        if isinstance(self.cls, AstClass):
            return self.cls.name
        return getattr(self.cls.obj, "__name__", "object")


def is_class_val(v):
    return isinstance(v, AstClass) or (isinstance(v, RtVal) and inspect.isclass(v.obj))


def describe_val(name, v):
    if isinstance(v, AstModule):
        return "module", "module %s" % v.name
    if isinstance(v, AstClass):
        return "class", "class %s" % name
    if isinstance(v, AstFunc):
        return "function", "def %s(...)" % name
    if isinstance(v, Instance):
        return "instance", "instance of %s" % v.cls_name
    if isinstance(v, RtVal):
        obj = v.obj
        if inspect.ismodule(obj):
            return "module", "module %s" % obj.__name__
        if inspect.isclass(obj):
            return "class", "class %s" % name
        if callable(obj) or inspect.isroutine(obj) or inspect.ismethoddescriptor(obj):
            return "function", "def %s(...)" % name
        return "instance", "instance of %s" % type(obj).__name__
    return "statement", "statement"


# --------------------------------------------------------------------------- bindings


class Binding:
    def __init__(self, name, kind, node, scope, value_expr=None, modname=None,
                 import_full=None, level=0, attr=None):
        self.name = name
        self.kind = kind  # def, class, import, importfrom, assign, param, other
        self.node = node
        self.scope = scope
        self.value_expr = value_expr
        self.modname = modname
        self.import_full = import_full
        self.level = level
        self.attr = attr
        self.self_value = None
        self._cache = None
        self._computing = False
        self._done = False

    def value(self):
        if self._done:
            return self._cache
        if self._computing:
            return None
        self._computing = True
        try:
            v = self._compute()
        except Exception:
            v = None
        self._computing = False
        self._cache = v
        self._done = True
        return v

    def _compute(self):
        k = self.kind
        if k == "def":
            return AstFunc(self.node, self.scope)
        if k == "class":
            return AstClass(self.node, self.scope)
        if k == "import":
            if self.import_full and self.import_full != self.modname:
                resolve_module(self.import_full, 0, self.scope.ctx_dir)
            return resolve_module(self.modname, 0, self.scope.ctx_dir)
        if k == "importfrom":
            mod = resolve_module(self.modname, self.level, self.scope.ctx_dir)
            if mod is not None:
                b = get_attr(mod, self.attr)
                if b is not None:
                    return b.value()
            full = ((self.modname + ".") if self.modname else "") + self.attr
            return resolve_module(full, self.level, self.scope.ctx_dir)
        if k == "assign":
            if self.value_expr is None:
                return None
            return infer(self.value_expr, self.scope)
        if k == "param":
            return self.self_value
        return None

    def describe(self):
        k = self.kind
        if k == "def":
            return "function", "def %s(...)" % self.name
        if k == "class":
            return "class", "class %s" % self.name
        if k == "import":
            return "module", "module %s" % self.modname
        if k == "param":
            return "param", "param %s" % self.name
        v = self.value()
        if v is None:
            return "statement", "statement"
        return describe_val(self.name, v)


class RtBinding:
    def __init__(self, name, container):
        self.name = name
        self.container = container
        self.kind = "rt"

    def value(self):
        try:
            return RtVal(getattr(self.container, self.name))
        except Exception:
            return None

    def describe(self):
        v = self.value()
        if v is None:
            return "statement", "statement"
        return describe_val(self.name, v)


class ValBinding:
    def __init__(self, name, val):
        self.name = name
        self.val = val
        self.kind = "val"

    def value(self):
        return self.val

    def describe(self):
        return describe_val(self.name, self.val)


# --------------------------------------------------------------------------- scopes


class Scope:
    def __init__(self, kind, parent, ctx_dir, node=None):
        self.kind = kind  # module, function, class, builtins
        self.parent = parent
        self.ctx_dir = ctx_dir
        self.node = node
        self.names = {}

    def add(self, b):
        self.names[b.name] = b

    def lookup(self, name):
        s = self
        first = True
        while s is not None:
            if first or s.kind != "class":
                b = s.names.get(name)
                if b is not None:
                    return b
            first = False
            s = s.parent
        return BUILTINS.names.get(name)


def _make_builtins():
    s = Scope("builtins", None, None)
    for n in dir(builtins):
        if n in KEYWORD_SET:
            continue
        s.add(RtBinding(n, builtins))
    return s


BUILTINS = _make_builtins()

COMPOUND_BODIES = ("body", "orelse", "finalbody")


def iter_stmts(body):
    for s in body:
        yield s
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for field in COMPOUND_BODIES:
            sub = getattr(s, field, None)
            if isinstance(sub, list) and sub and isinstance(sub[0], ast.stmt):
                yield from iter_stmts(sub)
        for h in getattr(s, "handlers", None) or []:
            yield h
            yield from iter_stmts(h.body)
        for c in getattr(s, "cases", None) or []:
            yield from iter_stmts(c.body)


def target_names(t):
    if isinstance(t, ast.Name):
        yield t.id
    elif isinstance(t, (ast.Tuple, ast.List)):
        for e in t.elts:
            yield from target_names(e)
    elif isinstance(t, ast.Starred):
        yield from target_names(t.value)


def collect(scope, body, limit):
    for stmt in iter_stmts(body):
        if limit is not None and getattr(stmt, "lineno", 0) > limit:
            continue
        add_stmt(scope, stmt)


def add_stmt(scope, stmt):
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
        scope.add(Binding(stmt.name, "def", stmt, scope))
    elif isinstance(stmt, ast.ClassDef):
        scope.add(Binding(stmt.name, "class", stmt, scope))
    elif isinstance(stmt, ast.Import):
        for a in stmt.names:
            if a.asname:
                scope.add(Binding(a.asname, "import", stmt, scope, modname=a.name,
                                  import_full=a.name))
            else:
                first = a.name.split(".")[0]
                scope.add(Binding(first, "import", stmt, scope, modname=first,
                                  import_full=a.name))
    elif isinstance(stmt, ast.ImportFrom):
        for a in stmt.names:
            if a.name == "*":
                star_import(scope, stmt.module or "", stmt.level or 0)
            else:
                scope.add(Binding(a.asname or a.name, "importfrom", stmt, scope,
                                  modname=stmt.module or "", level=stmt.level or 0,
                                  attr=a.name))
    elif isinstance(stmt, ast.Assign):
        for t in stmt.targets:
            if isinstance(t, ast.Name):
                scope.add(Binding(t.id, "assign", stmt, scope, value_expr=stmt.value))
            else:
                for n in target_names(t):
                    scope.add(Binding(n, "assign", stmt, scope))
    elif isinstance(stmt, ast.AnnAssign):
        if isinstance(stmt.target, ast.Name):
            scope.add(Binding(stmt.target.id, "assign", stmt, scope, value_expr=stmt.value))
    elif isinstance(stmt, ast.AugAssign):
        if isinstance(stmt.target, ast.Name) and stmt.target.id not in scope.names:
            scope.add(Binding(stmt.target.id, "assign", stmt, scope))
    elif isinstance(stmt, (ast.For, ast.AsyncFor)):
        for n in target_names(stmt.target):
            scope.add(Binding(n, "other", stmt, scope))
    elif isinstance(stmt, (ast.With, ast.AsyncWith)):
        for item in stmt.items:
            if item.optional_vars is not None:
                for n in target_names(item.optional_vars):
                    scope.add(Binding(n, "other", stmt, scope))
    elif isinstance(stmt, ast.ExceptHandler):
        if stmt.name:
            scope.add(Binding(stmt.name, "other", stmt, scope))


def star_import(scope, modname, level):
    mod = resolve_module(modname, level, scope.ctx_dir)
    if mod is None:
        return
    if isinstance(mod, AstModule):
        for n, b in list(mod.scope.names.items()):
            if not n.startswith("_"):
                scope.names[n] = b
    elif isinstance(mod, RtVal):
        obj = mod.obj
        names = getattr(obj, "__all__", None)
        if not isinstance(names, (list, tuple)):
            names = [n for n in dir(obj) if not n.startswith("_")]
        for n in names:
            if isinstance(n, str) and hasattr(obj, n):
                scope.add(RtBinding(n, obj))


def function_scope(node, parent, limit=None):
    s = Scope("function", parent, parent.ctx_dir, node)
    a = node.args
    params = list(a.posonlyargs) + list(a.args)
    allp = params + ([a.vararg] if a.vararg else []) + list(a.kwonlyargs) + \
        ([a.kwarg] if a.kwarg else [])
    for i, p in enumerate(allp):
        b = Binding(p.arg, "param", p, s)
        if i == 0 and params and p is params[0] and parent.kind == "class" \
                and isinstance(parent.node, ast.ClassDef):
            decos = [d.id for d in node.decorator_list if isinstance(d, ast.Name)]
            if "staticmethod" not in decos:
                cls = AstClass(parent.node, parent.parent)
                b.self_value = cls if "classmethod" in decos else Instance(cls)
        s.add(b)
    collect(s, node.body, limit)
    return s


def class_scope(node, parent, limit=None):
    s = Scope("class", parent, parent.ctx_dir, node)
    collect(s, node.body, limit)
    return s


# --------------------------------------------------------------------------- modules

_MODULE_CACHE = {}


def _find_local(name, base_dir):
    if not base_dir:
        return None
    parts = name.split(".") if name else []
    p = os.path.join(base_dir, *parts)
    for cand in (p + ".py", os.path.join(p, "__init__.py")):
        if parts and os.path.isfile(cand):
            return cand
    if not parts:
        cand = os.path.join(base_dir, "__init__.py")
        if os.path.isfile(cand):
            return cand
    return None


def load_local_module(path, name):
    path = os.path.abspath(path)
    if path in _MODULE_CACHE:
        return _MODULE_CACHE[path]
    scope = Scope("module", None, os.path.dirname(path))
    mod = AstModule(name, scope)
    _MODULE_CACHE[path] = mod
    try:
        with open(path, "rb") as f:
            src = f.read().decode("utf-8", errors="replace")
        tree = tolerant_parse(src.split("\n"))
        collect(scope, tree.body, None)
    except Exception:
        pass
    return mod


def resolve_module(name, level, ctx_dir):
    key = ("mod", name, level, ctx_dir)
    if key in _MODULE_CACHE:
        return _MODULE_CACHE[key]
    _MODULE_CACHE[key] = None
    result = None
    if level:
        base = ctx_dir
        for _ in range(level - 1):
            base = os.path.dirname(base) if base else base
        path = _find_local(name, base)
        if path:
            result = load_local_module(path, name or os.path.basename(base or ""))
    elif name:
        path = _find_local(name, ctx_dir)
        if path:
            result = load_local_module(path, name)
        else:
            try:
                with contextlib.redirect_stdout(io.StringIO()), \
                        contextlib.redirect_stderr(io.StringIO()):
                    result = RtVal(importlib.import_module(name))
            except BaseException:
                result = None
    _MODULE_CACHE[key] = result
    return result


# --------------------------------------------------------------------------- inference

LITERAL_TYPES = {
    ast.List: list, ast.ListComp: list, ast.Dict: dict, ast.DictComp: dict,
    ast.Set: set, ast.SetComp: set, ast.Tuple: tuple, ast.JoinedStr: str,
    ast.GeneratorExp: type(x for x in ()),
}


def infer(node, scope):
    if isinstance(node, ast.Constant):
        return Instance(RtVal(type(node.value)))
    for t, py in LITERAL_TYPES.items():
        if isinstance(node, t):
            return Instance(RtVal(py))
    if isinstance(node, ast.Name):
        b = scope.lookup(node.id)
        return b.value() if b is not None else None
    if isinstance(node, ast.Attribute):
        v = infer(node.value, scope)
        if v is None:
            return None
        b = get_attr(v, node.attr)
        return b.value() if b is not None else None
    if isinstance(node, ast.Call):
        f = infer(node.func, scope)
        if is_class_val(f):
            return Instance(f)
        return None
    if isinstance(node, ast.BinOp):
        left = infer(node.left, scope)
        right = infer(node.right, scope)
        if isinstance(left, Instance) and isinstance(right, Instance) and \
                isinstance(left.cls, RtVal) and left.cls.obj in (str, list, tuple, bytes) \
                and isinstance(right.cls, RtVal) and left.cls.obj is right.cls.obj:
            return left
        return None
    return None


_CLASS_SCOPES = {}


def _class_scope_for(c):
    key = id(c.node)
    if key not in _CLASS_SCOPES:
        _CLASS_SCOPES[key] = (c.node, class_scope(c.node, c.scope))
    return _CLASS_SCOPES[key][1]


def _self_attrs(c, cscope):
    out = {}
    for stmt in c.node.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == "__init__":
            args = stmt.args.posonlyargs + stmt.args.args
            if not args:
                continue
            selfname = args[0].arg
            fscope = function_scope(stmt, cscope)
            for n in ast.walk(stmt):
                targets = []
                value = None
                if isinstance(n, ast.Assign):
                    targets, value = n.targets, n.value
                elif isinstance(n, ast.AnnAssign):
                    targets, value = [n.target], n.value
                elif isinstance(n, ast.AugAssign):
                    targets = [n.target]
                for t in targets:
                    if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                            and t.value.id == selfname and t.attr not in out:
                        out[t.attr] = Binding(t.attr, "assign", n, fscope, value_expr=value)
    return out


def class_attrs(c, instance, seen=None):
    if seen is None:
        seen = set()
    result = {}
    if id(c.node) in seen:
        return result
    seen.add(id(c.node))
    cscope = _class_scope_for(c)
    for n, b in cscope.names.items():
        result.setdefault(n, b)
    if instance:
        for n, b in _self_attrs(c, cscope).items():
            result.setdefault(n, b)
    for base in c.node.bases:
        try:
            bv = infer(base, c.scope)
        except Exception:
            bv = None
        if isinstance(bv, AstClass):
            for n, b in class_attrs(bv, instance, seen).items():
                result.setdefault(n, b)
        elif isinstance(bv, RtVal) and inspect.isclass(bv.obj):
            for n in dir(bv.obj):
                result.setdefault(n, RtBinding(n, bv.obj))
    return result


def list_attrs(v):
    """Return dict name -> binding for all attributes of value v."""
    if isinstance(v, AstModule):
        return dict(v.scope.names)
    if isinstance(v, AstClass):
        r = class_attrs(v, False)
        for n in dir(type):
            if n in dir(object):
                r.setdefault(n, RtBinding(n, object))
        return r
    if isinstance(v, Instance):
        if isinstance(v.cls, AstClass):
            r = class_attrs(v.cls, True)
            for n in dir(object):
                r.setdefault(n, RtBinding(n, object))
            return r
        obj = v.cls.obj
        return {n: RtBinding(n, obj) for n in dir(obj)}
    if isinstance(v, AstFunc):
        def _f():
            pass
        return {n: RtBinding(n, _f) for n in dir(_f)}
    if isinstance(v, RtVal):
        try:
            names = dir(v.obj)
        except Exception:
            names = []
        return {n: RtBinding(n, v.obj) for n in names if isinstance(n, str)}
    return {}


def get_attr(v, name):
    if isinstance(v, RtVal) and inspect.ismodule(v.obj):
        if hasattr(v.obj, name):
            return RtBinding(name, v.obj)
        sub = resolve_module(v.obj.__name__ + "." + name, 0, None)
        return ValBinding(name, sub) if sub is not None else None
    b = list_attrs(v).get(name)
    if b is None and isinstance(v, AstModule):
        sub = resolve_module(name, 1, v.scope.ctx_dir)
        if sub is not None:
            return ValBinding(name, sub)
    return b


def is_module_val(v):
    return isinstance(v, AstModule) or (isinstance(v, RtVal) and inspect.ismodule(v.obj))


# --------------------------------------------------------------------------- parsing


def _indent(s):
    return len(s) - len(s.lstrip(" \t"))


def tolerant_parse(lines):
    lines = list(lines)
    for _ in range(len(lines) + 20):
        src = "\n".join(lines)
        try:
            return ast.parse(src)
        except SyntaxError as e:
            ln = e.lineno
            if ln is None or ln > len(lines) or ln < 1:
                ln = None
                for i in range(len(lines) - 1, -1, -1):
                    if lines[i].strip():
                        ln = i + 1
                        break
                if ln is None:
                    break
            if not lines[ln - 1].strip():
                # Error on blank line: blank last non-blank line before it.
                found = False
                for i in range(ln - 2, -1, -1):
                    if lines[i].strip():
                        lines[i] = ""
                        found = True
                        break
                if not found:
                    break
            else:
                lines[ln - 1] = ""
        except Exception:
            break
    return ast.Module(body=[], type_ignores=[])


def parse_with_sentinel(prev_lines, cursor_indent):
    """Parse lines before the cursor, plus a sentinel 'pass' at the cursor indent."""
    lines = list(prev_lines)
    sent_idx = len(lines)
    lines.append(" " * cursor_indent + "pass")
    for _ in range(len(lines) + 20):
        try:
            return ast.parse("\n".join(lines))
        except SyntaxError as e:
            ln = e.lineno
            if ln == sent_idx + 1:
                if isinstance(e, IndentationError) and "expected" not in (e.msg or ""):
                    # Wrong indentation of the sentinel: align it with the last code line.
                    ind = 0
                    for i in range(sent_idx - 1, -1, -1):
                        if lines[i].strip():
                            ind = _indent(lines[i])
                            if lines[i].rstrip().endswith(":"):
                                ind += 4
                            break
                    newl = " " * ind + "pass"
                    if newl != lines[sent_idx]:
                        lines[sent_idx] = newl
                        continue
                ln = None
            if ln is None or ln < 1 or ln > sent_idx:
                ln = None
                for i in range(sent_idx - 1, -1, -1):
                    if lines[i].strip():
                        ln = i + 1
                        break
                if ln is None:
                    break
            if not lines[ln - 1].strip():
                found = False
                for i in range(ln - 2, -1, -1):
                    if lines[i].strip():
                        lines[i] = ""
                        found = True
                        break
                if not found:
                    break
            else:
                lines[ln - 1] = ""
        except Exception:
            break
    return ast.Module(body=[], type_ignores=[])


def _contains(node, L, cursor_indent, lines):
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return False
    if node.lineno >= L or cursor_indent <= node.col_offset:
        return False
    end = getattr(node, "end_lineno", node.lineno) or node.lineno
    for ln in range(end + 1, L):
        s = lines[ln - 1]
        st = s.strip()
        if not st or st.startswith("#"):
            continue
        if _indent(s) <= node.col_offset:
            return False
    return True


def build_cursor_scope(lines, L, cursor_indent, ctx_dir):
    tree = parse_with_sentinel(lines[:L - 1], cursor_indent)
    module = Scope("module", None, ctx_dir)
    collect(module, tree.body, L - 1)
    cur = module
    body = tree.body
    while True:
        cand = None
        for s in iter_stmts(body):
            if _contains(s, L, cursor_indent, lines):
                if cand is None or s.lineno > cand.lineno:
                    cand = s
        if cand is None:
            break
        if isinstance(cand, ast.ClassDef):
            cur = class_scope(cand, cur, L - 1)
        else:
            cur = function_scope(cand, cur, L - 1)
        body = cand.body
    return cur


# --------------------------------------------------------------------------- completion

ALLOWED_RECEIVERS = (ast.Name, ast.Attribute, ast.Call, ast.Subscript, ast.Constant,
                     ast.List, ast.Dict, ast.Set, ast.JoinedStr, ast.ListComp,
                     ast.DictComp, ast.SetComp, ast.GeneratorExp, ast.Tuple)


def _is_ident_char(c):
    return c == "_" or c.isalnum()


def parse_receiver(text):
    text = text.rstrip()
    for i in range(len(text)):
        if i > 0 and _is_ident_char(text[i - 1]) and _is_ident_char(text[i]):
            continue
        s = text[i:].strip()
        if not s:
            continue
        try:
            node = ast.parse(s, mode="eval").body
        except Exception:
            continue
        if not isinstance(node, ALLOWED_RECEIVERS):
            continue
        if isinstance(node, ast.Tuple) and not s.startswith("("):
            continue
        return node
    return None


def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    n = name.lower()
    p = prefix.lower()
    if not fuzzy:
        return n.startswith(p)
    it = iter(n)
    return all(ch in it for ch in p)


def group_of(name):
    if name.startswith("__") and name.endswith("__"):
        return 2
    if name.startswith("_"):
        return 1
    return 0


def complete(path, line, col, fuzzy):
    if not os.path.exists(path):
        raise SithError("file not found: %s" % path)
    if not os.path.isfile(path):
        raise SithError("not a regular file: %s" % path)
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        raise SithError("cannot read file: %s" % e)
    try:
        source = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SithError("file is not valid UTF-8: %s" % path)
    if source.startswith("\ufeff"):
        source = source[1:]
    lines = [ln[:-1] if ln.endswith("\r") else ln for ln in source.split("\n")]
    if line < 1 or line > len(lines):
        raise SithError("line out of range: %d" % line)
    text = lines[line - 1]
    if col < 0 or col > len(text):
        raise SithError("column out of range: %d" % col)

    before = text[:col]
    i = col
    while i > 0 and _is_ident_char(before[i - 1]):
        i -= 1
    prefix = before[i:]
    head = before[:i]
    cursor_indent = _indent(before) if before.strip() else len(before.expandtabs(4))
    ctx_dir = os.path.dirname(os.path.abspath(path))

    scope = build_cursor_scope(lines, line, cursor_indent, ctx_dir)

    results = []
    stripped = head.rstrip()
    if stripped.endswith(".") and not stripped.endswith(".."):
        recv = parse_receiver(stripped[:-1])
        if recv is None:
            return []
        try:
            v = infer(recv, scope)
        except Exception:
            v = None
        if v is None:
            return []
        attrs = list_attrs(v)
        module_like = is_module_val(v)
        for n, b in attrs.items():
            if module_like and n.startswith("_"):
                continue
            if matches(n, prefix, fuzzy):
                results.append((n, b))
        keywords = []
    else:
        if prefix and prefix[0].isdigit():
            return []
        seen = {}
        s = scope
        first = True
        while s is not None:
            if first or s.kind != "class":
                for n, b in s.names.items():
                    if n not in seen:
                        seen[n] = b
            first = False
            s = s.parent
        for n, b in BUILTINS.names.items():
            if n not in seen:
                seen[n] = b
        for n, b in seen.items():
            if n in KEYWORD_SET:
                continue
            if matches(n, prefix, fuzzy):
                results.append((n, b))
        keywords = [k for k in KEYWORDS if matches(k, prefix, fuzzy)]

    results.sort(key=lambda nb: (group_of(nb[0]), nb[0].lower(), nb[0]))
    keywords.sort(key=lambda k: (k.lower(), k))
    out = []
    plen = len(prefix)
    for n, b in results:
        try:
            typ, desc = b.describe()
        except Exception:
            typ, desc = "statement", "statement"
        out.append({"name": n, "complete": n[plen:], "type": typ, "description": desc})
    for k in keywords:
        out.append({"name": k, "complete": k[plen:], "type": "keyword", "description": k})
    return out


def main(argv):
    args = [a for a in argv if a != "--fuzzy"]
    fuzzy = len(args) != len(argv)
    if len(args) != 4 or args[0] != "complete":
        sys.stderr.write("usage: sith.py complete <file> <line> <col> [--fuzzy]\n")
        return 1
    try:
        line = int(args[2])
        col = int(args[3])
    except ValueError:
        sys.stderr.write("error: line and column must be integers\n")
        return 1
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            comps = complete(args[1], line, col, fuzzy)
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    sys.stdout.write(json.dumps({"completions": comps}, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
