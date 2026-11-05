#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool.

Subcommands: complete, infer, goto.
"""

import ast
import builtins
import importlib
import inspect
import json
import keyword
import os
import re
import sys
import types

# Project root used for module paths / module names (set in main).
ROOT = os.getcwd()

# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------


class Value:
    """Base class for inferred values."""


class PyObj(Value):
    """A real runtime object (module, class, function, constant...)."""

    def __init__(self, obj, name=None):
        self.obj = obj
        self.name = name


class PyInst(Value):
    """An instance of a runtime class (e.g. a str literal)."""

    def __init__(self, cls):
        self.cls = cls


class LocalModule(Value):
    def __init__(self, ctx, name):
        self.ctx = ctx
        self.name = name


class LocalClass(Value):
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope  # scope in which the class is defined


class LocalInst(Value):
    def __init__(self, cls):
        self.cls = cls


class LocalFunc(Value):
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope


NONE_INST = PyInst(type(None))


def vkey(v):
    if isinstance(v, LocalInst):
        return ("i", id(v.cls.node))
    if isinstance(v, LocalClass):
        return ("c", id(v.node))
    if isinstance(v, LocalFunc):
        return ("f", id(v.node))
    if isinstance(v, LocalModule):
        return ("m", os.path.abspath(v.ctx.path))
    if isinstance(v, PyInst):
        return ("pi", id(v.cls))
    if isinstance(v, PyObj):
        return ("po", id(v.obj))
    return ("?", id(v))


def dedupe(vals):
    out, seen = [], set()
    for v in vals:
        if v is None:
            continue
        k = vkey(v)
        if k not in seen:
            seen.add(k)
            out.append(v)
    return out


def union(*lists):
    out = []
    for lst in lists:
        for x in lst:
            if not any(x is y for y in out):
                out.append(x)
    return out


class B(tuple):
    """A binding: (kind, data) plus name, position and defining statement."""

    def __new__(cls, kind, data, name=None, pos=None, stmt=None):
        self = tuple.__new__(cls, (kind, data))
        self.name = name
        self.pos = pos
        self.stmt = stmt
        self.owner = None  # scope used for full_name (instance attributes)
        return self


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------


def _indent_of(line):
    return line[: len(line) - len(line.lstrip(" \t"))]


def tolerant_parse(source, replace_line=None):
    """Parse source, neutralising broken lines until it parses."""
    lines = source.split("\n")
    state = [0] * len(lines)

    def bump(idx):
        state[idx] += 1
        if state[idx] == 1:
            lines[idx] = _indent_of(lines[idx]) + "pass"
        else:
            lines[idx] = ""

    if replace_line is not None and 0 <= replace_line < len(lines):
        lines[replace_line] = _indent_of(lines[replace_line]) + "pass"
        state[replace_line] = 1

    for _ in range(3 * len(lines) + 10):
        try:
            return ast.parse("\n".join(lines))
        except (SyntaxError, ValueError) as e:
            lineno = getattr(e, "lineno", None)
            if not lineno or lineno < 1:
                break
            idx = min(lineno, len(lines)) - 1
            if state[idx] < 2 and lines[idx].strip():
                bump(idx)
                continue
            j = idx
            while j >= 0 and (state[j] >= 2 or not lines[j].strip()):
                j -= 1
            if j < 0:
                break
            bump(j)
        except Exception:
            break
    return ast.Module(body=[], type_ignores=[])


def _line_text(ctx, lineno):
    if ctx is not None and 1 <= lineno <= len(ctx.lines):
        return ctx.lines[lineno - 1]
    return ""


def def_name_pos(ctx, node):
    """(line, col) of the name identifier of a def/class statement."""
    text = _line_text(ctx, node.lineno)
    m = re.compile(r"(?:async\s+)?(?:def|class)\s+").match(text, node.col_offset)
    if m and text.startswith(node.name, m.end()):
        return (node.lineno, m.end())
    idx = text.find(node.name, node.col_offset)
    return (node.lineno, idx if idx >= 0 else node.col_offset)


def word_pos(ctx, lineno, word, start=0):
    text = _line_text(ctx, lineno)
    m = re.compile(r"(?<![\w])" + re.escape(word) + r"(?![\w])").search(text, start)
    return (lineno, m.start() if m else start)


def stmt_text(ctx, stmt):
    if isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Import, ast.ImportFrom)):
        try:
            return ast.unparse(stmt)
        except Exception:
            pass
    if stmt is None:
        return ""
    return _line_text(ctx, stmt.lineno).strip()


# ---------------------------------------------------------------------------
# Scopes
# ---------------------------------------------------------------------------

FUNC_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPE_TYPES = FUNC_TYPES + (ast.ClassDef,)
INF = float("inf")


def func_params(node):
    a = node.args
    params = list(getattr(a, "posonlyargs", [])) + list(a.args) + list(a.kwonlyargs)
    if a.vararg:
        params.append(a.vararg)
    if a.kwarg:
        params.append(a.kwarg)
    return params


class Scope:
    def __init__(self, node, parent, ctx):
        self.node = node
        self.parent = parent
        self.ctx = ctx
        self.kind = (
            "module" if isinstance(node, ast.Module)
            else "class" if isinstance(node, ast.ClassDef)
            else "function"
        )
        self.bindings = {}  # name -> list of (line, binding)
        self.by_stmt = {}  # stmt id -> list of bindings created by it directly
        self.children = {}  # node id -> Scope
        self._collect()

    def add(self, name, line, binding, pos=None, stmt=None):
        if not isinstance(binding, B):
            binding = B(binding[0], binding[1])
        binding.name = name
        if pos is not None:
            binding.pos = pos
        if stmt is not None:
            binding.stmt = stmt
            self.by_stmt.setdefault(id(stmt), []).append(binding)
        self.bindings.setdefault(name, []).append((line, binding))

    def lookup_here(self, name, line=INF):
        best = None
        for bline, binding in self.bindings.get(name, ()):
            if bline <= line and (best is None or bline >= best[0]):
                best = (bline, binding)
        return best

    def visible(self, line=INF):
        out = {}
        for name, entries in self.bindings.items():
            best = None
            for bline, binding in entries:
                if bline <= line and (best is None or bline >= best[0]):
                    best = (bline, binding)
            if best is not None:
                out[name] = best
        return out

    def walk(self):
        yield self
        for c in self.children.values():
            yield from c.walk()

    # -- collection --------------------------------------------------------

    def _collect(self):
        node = self.node
        if isinstance(node, FUNC_TYPES):
            for i, p in enumerate(func_params(node)):
                self.add(p.arg, node.lineno, B("param", (node, i)),
                         (p.lineno, p.col_offset), node)
        self._stmts(node.body)

    def _stmts(self, stmts):
        for s in stmts:
            self._stmt(s)

    def _target(self, t, line, value, stmt, kind="assign"):
        if isinstance(t, ast.Name):
            self.add(t.id, line, B(kind, value), (t.lineno, t.col_offset), stmt)
        elif isinstance(t, (ast.Tuple, ast.List)):
            for e in t.elts:
                self._target(e, line, None, stmt)
        elif isinstance(t, ast.Starred):
            self._target(t.value, line, None, stmt)

    def _stmt(self, s):
        line = s.lineno
        ctx = self.ctx
        if isinstance(s, FUNC_TYPES):
            self.add(s.name, line, B("def", s), def_name_pos(ctx, s), s)
            self.children[id(s)] = Scope(s, self, self.ctx)
        elif isinstance(s, ast.ClassDef):
            self.add(s.name, line, B("class", s), def_name_pos(ctx, s), s)
            self.children[id(s)] = Scope(s, self, self.ctx)
        elif isinstance(s, ast.Assign):
            for t in s.targets:
                self._target(t, line, s.value, s)
        elif isinstance(s, ast.AnnAssign):
            if s.value is not None:
                self._target(s.target, line, s.value, s)
            else:
                self._target(s.target, line, s.annotation, s, kind="annot")
        elif isinstance(s, ast.AugAssign):
            if isinstance(s.target, ast.Name) and not self.lookup_here(s.target.id):
                self._target(s.target, line, None, s)
        elif isinstance(s, ast.Import):
            text = _line_text(ctx, line)
            start = text.find("import", s.col_offset)
            start = start + 6 if start >= 0 else 0
            for alias in s.names:
                if alias.asname:
                    p = word_pos(ctx, line, alias.asname, start)
                    self.add(alias.asname, line, B("import", alias.name), p, s)
                else:
                    top = alias.name.split(".")[0]
                    p = word_pos(ctx, line, top, start)
                    self.add(top, line, B("import", top), p, s)
                start = p[1] + 1
        elif isinstance(s, ast.ImportFrom):
            mod = s.module or ""
            text = _line_text(ctx, line)
            start = text.find(" import", s.col_offset)
            start = start + 7 if start >= 0 else 0
            for alias in s.names:
                if alias.name == "*":
                    for name, binding in star_bindings(self.ctx, mod, s.level):
                        self.add(name, line, binding, (line, s.col_offset), s)
                else:
                    bound = alias.asname or alias.name
                    p = word_pos(ctx, line, bound, start)
                    if alias.asname:
                        p = word_pos(ctx, line, bound, word_pos(ctx, line, alias.name, start)[1] + 1)
                    self.add(bound, line, B("from", (mod, alias.name, s.level)), p, s)
                    start = p[1] + 1
        elif isinstance(s, (ast.For, ast.AsyncFor)):
            self._target(s.target, line, None, s)
            self._stmts(s.body)
            self._stmts(s.orelse)
        elif isinstance(s, (ast.While, ast.If)):
            self._stmts(s.body)
            self._stmts(s.orelse)
        elif isinstance(s, (ast.With, ast.AsyncWith)):
            for item in s.items:
                if item.optional_vars is not None:
                    self._target(item.optional_vars, line, None, s)
            self._stmts(s.body)
        elif isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
            self._stmts(s.body)
            for h in s.handlers:
                if h.name:
                    self.add(h.name, h.lineno, B("assign", None),
                             word_pos(ctx, h.lineno, h.name, h.col_offset), h)
                self._stmts(h.body)
            self._stmts(s.orelse)
            self._stmts(s.finalbody)
        elif type(s).__name__ == "Match":
            for case in s.cases:
                self._stmts(case.body)


# ---------------------------------------------------------------------------
# Module context and module resolution
# ---------------------------------------------------------------------------

_LOCAL_CACHE = {}


class ModuleCtx:
    def __init__(self, path, tree, source=""):
        self.path = path
        self.dir = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
        self.tree = tree
        self.lines = source.split("\n")
        self.scope = None

    def build(self):
        self.scope = Scope(self.tree, None, self)
        return self


def find_local_module(base_dir, dotted):
    parts = [p for p in dotted.split(".") if p]
    if not parts:
        init = os.path.join(base_dir, "__init__.py")
        return init if os.path.isfile(init) else None
    p = os.path.join(base_dir, *parts)
    if os.path.isfile(p + ".py"):
        return p + ".py"
    if os.path.isdir(p):
        init = os.path.join(p, "__init__.py")
        return init if os.path.isfile(init) else p
    return None


def load_local_module(path, name):
    key = os.path.abspath(path)
    if key in _LOCAL_CACHE:
        return _LOCAL_CACHE[key]
    if os.path.isdir(path):
        ctx = ModuleCtx(os.path.join(path, "__init__.py"), ast.Module(body=[], type_ignores=[]))
    else:
        try:
            with open(path, "rb") as f:
                src = f.read().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            src = ""
        src = src.replace("\r\n", "\n").replace("\r", "\n")
        ctx = ModuleCtx(path, tolerant_parse(src), src)
    mod = LocalModule(ctx, name)
    _LOCAL_CACHE[key] = mod
    ctx.build()
    return mod


_STDLIB = None


def stdlib_names():
    """Top-level module names of the standard library of this runtime."""
    global _STDLIB
    if _STDLIB is None:
        import pkgutil
        import sysconfig
        names = set(sys.builtin_module_names)
        dirs = []
        for key in ("stdlib", "platstdlib"):
            d = sysconfig.get_paths().get(key)
            if d:
                dirs.extend([d, os.path.join(d, "lib-dynload")])
        dirs = [d for d in dirs if os.path.isdir(d)]
        try:
            for info in pkgutil.iter_modules(dirs):
                names.add(info.name)
        except Exception:
            pass
        names.update(getattr(sys, "stdlib_module_names", ()))
        names.discard("__main__")
        _STDLIB = {n for n in names if n.isidentifier()}
    return _STDLIB


def _within_root(path):
    try:
        root = os.path.abspath(ROOT)
        return os.path.commonpath([root, os.path.abspath(path)]) == root
    except ValueError:
        return False


def relative_base(ctx, level):
    """Directory a relative import of `level` dots starts from, or None."""
    base = ctx.dir
    for _ in range(level - 1):
        base = os.path.dirname(base)
    return base if _within_root(base) else None


def import_stdlib(dotted):
    if not dotted or dotted.split(".")[0] not in stdlib_names():
        return None
    try:
        return PyObj(importlib.import_module(dotted), dotted)
    except BaseException:
        return None


def resolve_module(ctx, dotted, level=0):
    if level > 0:
        base = relative_base(ctx, level)
        if base is None:
            return None
        path = find_local_module(base, dotted)
        return load_local_module(path, dotted) if path else None
    if not dotted:
        return None
    path = find_local_module(ROOT, dotted)
    if path:
        return load_local_module(path, dotted)
    return import_stdlib(dotted)


def literal_all(scope):
    """Names listed in a module's literal `__all__`, or None."""
    if scope is None or "__all__" not in scope.bindings:
        return None
    names = None
    for st in scope.node.body:
        value = None
        if isinstance(st, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "__all__" for t in st.targets):
            value, names = st.value, []
        elif (isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name)
              and st.target.id == "__all__" and st.value is not None):
            value, names = st.value, []
        elif (isinstance(st, ast.AugAssign) and isinstance(st.target, ast.Name)
              and st.target.id == "__all__"):
            value = st.value
            names = names or []
        if isinstance(value, (ast.List, ast.Tuple)):
            for e in value.elts:
                if isinstance(e, ast.Constant) and isinstance(e.value, str):
                    names.append(e.value)
    return names


def submodule_names(value):
    """Names of submodules of a package value (local or runtime)."""
    out = []
    if isinstance(value, LocalModule):
        d = value.ctx.dir
        if not (value.ctx.path.endswith("__init__.py")):
            return out
        try:
            entries = sorted(os.listdir(d))
        except OSError:
            return out
        for e in entries:
            full = os.path.join(d, e)
            if e.endswith(".py") and e != "__init__.py" and os.path.isfile(full):
                n = e[:-3]
            elif os.path.isdir(full) and _is_package_dir(full):
                n = e
            else:
                continue
            if n.isidentifier() and n not in out:
                out.append(n)
    elif isinstance(value, PyObj) and inspect.ismodule(value.obj):
        paths = getattr(value.obj, "__path__", None)
        if paths:
            import pkgutil
            try:
                out = [i.name for i in pkgutil.iter_modules(list(paths))]
            except Exception:
                pass
    return out


def _is_package_dir(path):
    """Regular package (has __init__.py) or namespace package (contains Python code)."""
    if os.path.isfile(os.path.join(path, "__init__.py")):
        return True
    try:
        for e in os.listdir(path):
            full = os.path.join(path, e)
            if e.endswith(".py") and os.path.isfile(full):
                return True
            if os.path.isdir(full) and os.path.isfile(os.path.join(full, "__init__.py")):
                return True
    except OSError:
        pass
    return False


def module_exports(value):
    """Public names of a module: its `__all__`, else names not starting with `_`.

    Returns a list of (name, binding_or_None, scope_or_None)."""
    out = []
    if isinstance(value, LocalModule):
        scope = value.ctx.scope
        if scope is None:  # circular import still being built
            return out
        vis = scope.visible()
        names = literal_all(scope)
        if names is None:
            names = [n for n in vis if not n.startswith("_")]
        for n in names:
            out.append((n, vis[n][1] if n in vis else None, scope))
    elif isinstance(value, PyObj):
        names = getattr(value.obj, "__all__", None)
        if not isinstance(names, (list, tuple)):
            names = [n for n in dir(value.obj) if not n.startswith("_")]
        for n in names:
            if isinstance(n, str):
                out.append((n, None, None))
    return out


def star_bindings(ctx, mod, level):
    m = resolve_module(ctx, mod, level)
    out = []
    if isinstance(m, LocalModule):
        for name, binding, scope in module_exports(m):
            if binding is not None:
                out.append((name, B("ext", (scope, name))))
    elif isinstance(m, PyObj):
        for name, _, _ in module_exports(m):
            try:
                out.append((name, B("value", PyObj(getattr(m.obj, name), name))))
            except Exception:
                pass
    return out


# ---------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------

_LITERAL_TYPES = {
    ast.List: list, ast.ListComp: list,
    ast.Dict: dict, ast.DictComp: dict,
    ast.Set: set, ast.SetComp: set,
    ast.Tuple: tuple, ast.JoinedStr: str,
    ast.GeneratorExp: types.GeneratorType,
}


def _in_block(stmts, line):
    return bool(stmts) and stmts[0].lineno <= line <= getattr(stmts[-1], "end_lineno", INF)


def _own(scope, stmt, name):
    return [b for b in scope.by_stmt.get(id(stmt), ()) if b.name == name]


def _walk_func(body):
    """Yield nodes in a function body, not descending into nested scopes."""
    todo = list(body)
    while todo:
        n = todo.pop()
        yield n
        for c in ast.iter_child_nodes(n):
            if not isinstance(c, SCOPE_TYPES + (ast.Lambda,)):
                todo.append(c)


class Inferrer:
    def __init__(self):
        self.stack = set()

    # -- flow analysis -------------------------------------------------------

    def run(self, scope, stmts, name, state):
        for s in stmts:
            state = self.effect(scope, s, name, state)
        return state

    def effect(self, scope, s, name, state):
        """State after statement `s` has been fully executed."""
        if isinstance(s, ast.If):
            return union(self.run(scope, s.body, name, state),
                         self.run(scope, s.orelse, name, state))
        if isinstance(s, (ast.For, ast.AsyncFor)):
            st = _own(scope, s, name)[-1:] or state
            body = self.run(scope, s.body, name, st)
            return self.run(scope, s.orelse, name, union(state, st, body))
        if isinstance(s, ast.While):
            body = self.run(scope, s.body, name, state)
            return self.run(scope, s.orelse, name, union(state, body))
        if isinstance(s, (ast.With, ast.AsyncWith)):
            return self.run(scope, s.body, name, _own(scope, s, name)[-1:] or state)
        if isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
            sb = self.run(scope, s.body, name, state)
            hs = []
            for h in s.handlers:
                hs.append(self.run(scope, h.body, name,
                                   _own(scope, h, name)[-1:] or union(state, sb)))
            so = self.run(scope, s.orelse, name, sb)
            return self.run(scope, s.finalbody, name, union(so, *hs))
        if type(s).__name__ == "Match":
            return union(state, *[self.run(scope, c.body, name, state) for c in s.cases])
        own = _own(scope, s, name)
        return own[-1:] if own else state

    def flow_to(self, scope, stmts, name, line, state, narrows):
        for s in stmts:
            if s.lineno > line:
                return state
            if line > getattr(s, "end_lineno", s.lineno):
                state = self.effect(scope, s, name, state)
                continue
            return self.descend(scope, s, name, line, state, narrows)
        return state

    def descend(self, scope, s, name, line, state, narrows):
        if isinstance(s, (ast.If, ast.While)):
            if _in_block(s.body, line):
                narrows.append((s.test, True))
                if isinstance(s, ast.While):
                    state = union(state, self.run(scope, s.body, name, state))
                return self.flow_to(scope, s.body, name, line, state, narrows)
            if _in_block(s.orelse, line):
                narrows.append((s.test, False))
                if isinstance(s, ast.If):
                    return self.flow_to(scope, s.orelse, name, line, state, narrows)
                st = union(state, self.run(scope, s.body, name, state))
                return self.flow_to(scope, s.orelse, name, line, st, narrows)
            return state
        if isinstance(s, (ast.For, ast.AsyncFor)):
            st = _own(scope, s, name)[-1:] or state
            if _in_block(s.body, line):
                st = union(st, self.run(scope, s.body, name, st))
                return self.flow_to(scope, s.body, name, line, st, narrows)
            if _in_block(s.orelse, line):
                st = union(state, st, self.run(scope, s.body, name, st))
                return self.flow_to(scope, s.orelse, name, line, st, narrows)
            return state
        if isinstance(s, (ast.With, ast.AsyncWith)):
            if _in_block(s.body, line):
                st = _own(scope, s, name)[-1:] or state
                return self.flow_to(scope, s.body, name, line, st, narrows)
            return state
        if isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
            if _in_block(s.body, line):
                return self.flow_to(scope, s.body, name, line, state, narrows)
            sb = self.run(scope, s.body, name, state)
            for h in s.handlers:
                if _in_block(h.body, line):
                    st = _own(scope, h, name)[-1:] or union(state, sb)
                    return self.flow_to(scope, h.body, name, line, st, narrows)
            if _in_block(s.orelse, line):
                return self.flow_to(scope, s.orelse, name, line, sb, narrows)
            if _in_block(s.finalbody, line):
                st = union(state, sb, *[self.run(scope, h.body, name, union(state, sb))
                                        for h in s.handlers])
                return self.flow_to(scope, s.finalbody, name, line, st, narrows)
            return state
        if type(s).__name__ == "Match":
            for c in s.cases:
                if _in_block(c.body, line):
                    return self.flow_to(scope, c.body, name, line, state, narrows)
            return state
        return state

    def flow_scope(self, scope, name, line=INF, narrows=None):
        """Bindings of `name` in `scope` that may reach `line`."""
        init = [b for _, b in scope.bindings.get(name, ()) if b[0] == "param"]
        if line == INF:
            return self.run(scope, scope.node.body, name, init)
        return self.flow_to(scope, scope.node.body, name, line, init,
                            narrows if narrows is not None else [])

    def lookup_all(self, name, scope, line=INF):
        """Return ([(binding, scope_or_None)], narrows)."""
        s = scope
        first = True
        while s is not None:
            if s.kind == "class" and not first:
                s = s.parent
                continue
            if name in s.bindings:
                narrows = []
                state = self.flow_scope(s, name, line if first else INF, narrows)
                if state:
                    return [(b, s) for b in state], (narrows if first else [])
            first = False
            s = s.parent
        if hasattr(builtins, name):
            return [(B("value", PyObj(getattr(builtins, name), name), name), None)], []
        return [], []

    def lookup(self, name, scope, line=INF):
        pairs, _ = self.lookup_all(name, scope, line)
        return pairs[-1] if pairs else (None, None)

    # -- bindings ----------------------------------------------------------

    def binding_value(self, binding, scope):
        """List of values a binding may evaluate to."""
        kind, data = binding
        if scope is None:
            return [data] if kind == "value" else []
        key = (id(binding), id(scope))
        if key in self.stack:
            return []
        self.stack.add(key)
        try:
            return dedupe(self._binding_value(kind, data, scope))
        except RecursionError:
            raise
        except Exception:
            return []
        finally:
            self.stack.discard(key)

    def _binding_value(self, kind, data, scope):
        if kind == "value":
            return [data]
        if kind == "def":
            return [LocalFunc(data, scope)]
        if kind == "class":
            return [LocalClass(data, scope)]
        if kind == "import":
            return [resolve_module(scope.ctx, data)]
        if kind == "from":
            mod, attr, level = data
            m = resolve_module(scope.ctx, mod, level)
            if m is None:
                return []
            v = self.attribute(m, attr)
            if not v and isinstance(m, LocalModule):
                sub = (mod + "." + attr) if mod else attr
                return [resolve_module(scope.ctx, sub, level)]
            return v
        if kind == "ext":
            mscope, name = data
            out = []
            for b in self.flow_scope(mscope, name):
                out.extend(self.binding_value(b, mscope))
            return out
        if kind == "param":
            fnode, idx = data
            decos = {getattr(d, "id", None) for d in fnode.decorator_list}
            cls_scope = scope.parent
            if (idx == 0 and cls_scope is not None and cls_scope.kind == "class"
                    and "staticmethod" not in decos):
                cls = LocalClass(cls_scope.node, cls_scope.parent)
                return [cls if "classmethod" in decos else LocalInst(cls)]
            return []
        if kind == "assign":
            if data is None:
                return []
            return self.infer(data, scope, getattr(data, "lineno", INF))
        if kind == "annot":
            return self.instances_of(self.infer(data, scope, getattr(data, "lineno", INF)))
        return []

    def instances_of(self, vals):
        out = []
        for v in vals:
            if isinstance(v, LocalClass):
                out.append(LocalInst(v))
            elif isinstance(v, PyObj) and inspect.isclass(v.obj):
                out.append(PyInst(v.obj))
            elif isinstance(v, PyObj) and v.obj is None:
                out.append(NONE_INST)
        return out

    # -- expressions ---------------------------------------------------------

    def infer(self, expr, scope, line=INF):
        try:
            return dedupe(self._infer(expr, scope, line))
        except RecursionError:
            raise
        except Exception:
            return []

    def _infer(self, expr, scope, line):
        if expr is None:
            return []
        if isinstance(expr, ast.Constant):
            return [PyInst(type(expr.value))]
        for t, cls in _LITERAL_TYPES.items():
            if isinstance(expr, t):
                return [PyInst(cls)]
        if isinstance(expr, ast.Name):
            pairs, narrows = self.lookup_all(expr.id, scope, line)
            vals = []
            for b, s in pairs:
                vals.extend(self.binding_value(b, s))
            vals = dedupe(vals)
            for test, positive in narrows:
                vals = self.narrow(vals, expr.id, test, positive, scope, line)
            return vals
        if isinstance(expr, ast.Attribute):
            out = []
            for base in self.infer(expr.value, scope, line):
                out.extend(self.attribute(base, expr.attr))
            return out
        if isinstance(expr, ast.Call):
            out = []
            for f in self.infer(expr.func, scope, line):
                out.extend(self.call(f))
            return out
        if isinstance(expr, ast.BinOp):
            left = self.infer(expr.left, scope, line)
            right = self.infer(expr.right, scope, line)
            if left and all(isinstance(v, PyInst) for v in left + right):
                if {v.cls for v in left} == {v.cls for v in right} or not right:
                    return left
            return []
        if isinstance(expr, ast.IfExp):
            return self.infer(expr.body, scope, line) + self.infer(expr.orelse, scope, line)
        if isinstance(expr, ast.Compare):
            return [PyInst(bool)]
        if isinstance(expr, ast.Await):
            return []
        return []

    def call(self, f):
        if isinstance(f, LocalClass):
            return [LocalInst(f)]
        if isinstance(f, PyObj) and inspect.isclass(f.obj):
            return [PyInst(f.obj)]
        if isinstance(f, LocalFunc):
            return self.call_result(f)
        return []

    def call_result(self, f):
        key = ("call", id(f.node))
        if key in self.stack:
            return []
        self.stack.add(key)
        try:
            fscope = f.scope.children.get(id(f.node))
            if fscope is None:
                return []
            rets = []
            for n in _walk_func(f.node.body):
                if isinstance(n, (ast.Yield, ast.YieldFrom)):
                    return [PyInst(types.GeneratorType)]
                if isinstance(n, ast.Return):
                    rets.append(n)
            rets.sort(key=lambda r: (r.lineno, r.col_offset))
            if not any(r.value is not None for r in rets):
                return [NONE_INST]
            out = []
            for r in rets:
                if r.value is None:
                    out.append(NONE_INST)
                else:
                    out.extend(self.infer(r.value, fscope, r.lineno))
            return dedupe(out)
        finally:
            self.stack.discard(key)

    # -- narrowing -----------------------------------------------------------

    def narrow(self, vals, name, test, positive, scope, line):
        while isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            test, positive = test.operand, not positive
        if (isinstance(test, ast.Call) and isinstance(test.func, ast.Name)
                and test.func.id == "isinstance" and len(test.args) == 2
                and isinstance(test.args[0], ast.Name) and test.args[0].id == name):
            spec = test.args[1]
            elts = spec.elts if isinstance(spec, ast.Tuple) else [spec]
            classes = []
            for e in elts:
                classes.extend(v for v in self.infer(e, scope, line)
                               if isinstance(v, LocalClass)
                               or (isinstance(v, PyObj) and inspect.isclass(v.obj)))
            if not classes:
                return vals
            if positive:
                kept = [v for v in vals if self.is_instance(v, classes)]
                return kept or self.instances_of(classes)
            return [v for v in vals if not self.is_instance(v, classes)]
        if (isinstance(test, ast.Compare) and len(test.ops) == 1
                and isinstance(test.ops[0], (ast.Is, ast.IsNot))
                and isinstance(test.left, ast.Name) and test.left.id == name
                and isinstance(test.comparators[0], ast.Constant)
                and test.comparators[0].value is None):
            want_none = positive == isinstance(test.ops[0], ast.Is)
            is_none = lambda v: isinstance(v, PyInst) and v.cls is type(None)
            if want_none:
                return [NONE_INST]
            return [v for v in vals if not is_none(v)]
        if isinstance(test, ast.Name) and test.id == name and not positive:
            return vals
        return vals

    def is_instance(self, v, classes):
        if isinstance(v, LocalInst):
            mro = self.class_mro(v.cls)
            nodes = {id(c.node) for c in mro if isinstance(c, LocalClass)}
            rt = [c for c in mro if not isinstance(c, LocalClass)]
            for c in classes:
                if isinstance(c, LocalClass) and id(c.node) in nodes:
                    return True
                if isinstance(c, PyObj) and (c.obj is object or any(
                        _safe_subclass(r, c.obj) for r in rt)):
                    return True
            return False
        if isinstance(v, PyInst):
            return any(isinstance(c, PyObj) and _safe_subclass(v.cls, c.obj) for c in classes)
        return False

    # -- attributes ---------------------------------------------------------

    def class_mro(self, cls, seen=None):
        """Return LocalClass or runtime classes in MRO-ish order."""
        seen = seen if seen is not None else set()
        if id(cls.node) in seen:
            return []
        seen.add(id(cls.node))
        out = [cls]
        for b in cls.node.bases:
            for bv in self.infer(b, cls.scope, cls.node.lineno):
                if isinstance(bv, LocalClass):
                    out.extend(self.class_mro(bv, seen))
                elif isinstance(bv, PyObj) and inspect.isclass(bv.obj) and bv.obj is not object:
                    out.append(bv.obj)
        return out

    def class_scope(self, cls):
        return cls.scope.children.get(id(cls.node)) or Scope(cls.node, cls.scope, cls.scope.ctx)

    def instance_attrs(self, cls):
        """Return dict name -> (binding, scope) for self.X assignments in __init__."""
        out = {}
        cscope = self.class_scope(cls)
        for st in cls.node.body:
            if isinstance(st, FUNC_TYPES) and st.name == "__init__":
                args = list(getattr(st.args, "posonlyargs", [])) + list(st.args.args)
                if not args:
                    continue
                selfname = args[0].arg
                fscope = cscope.children.get(id(st)) or Scope(st, cscope, cscope.ctx)
                found = []
                for n in ast.walk(st):
                    targets = []
                    value = None
                    if isinstance(n, ast.Assign):
                        targets, value = n.targets, n.value
                    elif isinstance(n, (ast.AnnAssign, ast.AugAssign)):
                        targets, value = [n.target], n.value
                    for t in targets:
                        elts = t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t]
                        for e in elts:
                            if (isinstance(e, ast.Attribute) and isinstance(e.value, ast.Name)
                                    and e.value.id == selfname):
                                v = value if len(elts) == 1 else None
                                b = B("assign", v, e.attr,
                                      (e.end_lineno, e.end_col_offset - len(e.attr)), n)
                                b.owner = cscope
                                found.append(b)
                found.sort(key=lambda b: b.pos)
                for b in found:
                    out.setdefault(b.name, (b, fscope))
        return out

    def members(self, value):
        """Return dict name -> entry ("pyattr", obj, n) or ("bind", binding, scope)."""
        out = {}
        if isinstance(value, PyObj):
            obj = value.obj
            is_mod = inspect.ismodule(obj)
            try:
                names = dir(obj)
            except Exception:
                names = []
            for n in names:
                if is_mod and n.startswith("_"):
                    continue
                out[n] = ("pyattr", obj, n)
        elif isinstance(value, PyInst):
            try:
                names = dir(value.cls)
            except Exception:
                names = []
            for n in names:
                out[n] = ("pyattr", value.cls, n)
        elif isinstance(value, LocalModule):
            if value.ctx.scope is None:
                return out
            for n, (_, b) in value.ctx.scope.visible().items():
                if not n.startswith("_"):
                    out[n] = ("bind", b, value.ctx.scope)
            for n in submodule_names(value):
                if n not in out:
                    sub = find_local_module(value.ctx.dir, n)
                    if sub:
                        out[n] = ("module", load_local_module(sub, n), None)
        elif isinstance(value, (LocalClass, LocalInst)):
            cls = value if isinstance(value, LocalClass) else value.cls
            mro = self.class_mro(cls)
            if isinstance(value, LocalInst):
                for c in mro:
                    if isinstance(c, LocalClass):
                        for n, (b, s) in self.instance_attrs(c).items():
                            out.setdefault(n, ("bind", b, s))
            for c in mro:
                if isinstance(c, LocalClass):
                    cs = self.class_scope(c)
                    for n, (_, b) in cs.visible().items():
                        out.setdefault(n, ("bind", b, cs))
                else:
                    for n in dir(c):
                        out.setdefault(n, ("pyattr", c, n))
        return out

    def union_members(self, vals):
        out = {}
        for v in vals:
            for n, e in self.members(v).items():
                out.setdefault(n, e)
        return out

    def member_value(self, entry):
        if entry[0] == "module":
            return [entry[1]]
        if entry[0] == "pyattr":
            _, obj, n = entry
            try:
                return [PyObj(getattr(obj, n), n)]
            except Exception:
                return []
        _, b, s = entry
        if s.kind == "class" and b[0] not in ("param",):
            # Class attribute: consider every reaching assignment at class end.
            vals = []
            for bb in self.flow_scope(s, b.name) or [b]:
                vals.extend(self.binding_value(bb, s))
            return dedupe(vals)
        return self.binding_value(b, s)

    def attribute(self, value, attr):
        if isinstance(value, PyObj):
            try:
                return [PyObj(getattr(value.obj, attr), attr)]
            except Exception:
                return []
        if isinstance(value, PyInst):
            try:
                return [PyObj(getattr(value.cls, attr), attr)]
            except Exception:
                return []
        if isinstance(value, LocalModule):
            mscope = value.ctx.scope
            if mscope is None:
                return []
            if attr in mscope.bindings:
                out = []
                for b in self.flow_scope(mscope, attr):
                    out.extend(self.binding_value(b, mscope))
                return dedupe(out)
            sub = find_local_module(value.ctx.dir, attr) if value.ctx.path.endswith("__init__.py") else None
            return [load_local_module(sub, attr)] if sub else []
        if isinstance(value, (LocalClass, LocalInst)):
            entry = self.members(value).get(attr)
            if not entry:
                return []
            vals = self.member_value(entry)
            if isinstance(value, LocalInst):
                out = []
                for v in vals:
                    if isinstance(v, LocalFunc) and any(
                            getattr(d, "id", None) == "property" for d in v.node.decorator_list):
                        out.extend(self.call_result(v))
                    else:
                        out.append(v)
                return dedupe(out)
            return vals
        return []


def _safe_subclass(a, b):
    try:
        return issubclass(a, b)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Describing values (completion)
# ---------------------------------------------------------------------------


def describe_value(name, value):
    if isinstance(value, LocalModule):
        return "module", "module " + value.name
    if isinstance(value, LocalClass):
        return "class", "class " + value.node.name
    if isinstance(value, LocalFunc):
        return "function", "def %s(...)" % value.node.name
    if isinstance(value, LocalInst):
        return "instance", "instance of " + value.cls.node.name
    if isinstance(value, PyInst):
        return "instance", "instance of " + getattr(value.cls, "__name__", "object")
    if isinstance(value, PyObj):
        obj = value.obj
        if inspect.ismodule(obj):
            return "module", "module " + (value.name or name)
        if inspect.isclass(obj):
            return "class", "class " + name
        if inspect.isroutine(obj) or callable(obj):
            return "function", "def %s(...)" % name
        return "instance", "instance of " + type(obj).__name__
    return "statement", "statement"


def _first(vals):
    return vals[0] if vals else None


def describe_binding(inf, name, binding, scope):
    kind = binding[0]
    if kind == "param":
        return "param", "param " + name
    if kind == "import":
        v = _first(inf.binding_value(binding, scope))
        if v is None:
            return "module", "module " + binding[1]
        t, d = describe_value(name, v)
        return (t, "module " + binding[1]) if t == "module" else (t, d)
    v = _first(inf.binding_value(binding, scope)) if scope is not None else binding[1]
    return describe_value(name, v)


# ---------------------------------------------------------------------------
# Definitions (infer / goto)
# ---------------------------------------------------------------------------


def rel_path(path):
    try:
        rp = os.path.relpath(os.path.abspath(path), ROOT)
    except ValueError:
        rp = path
    return rp.replace(os.sep, "/")


def module_name(ctx):
    rp = rel_path(ctx.path)
    if rp.endswith(".py"):
        rp = rp[:-3]
    parts = [p for p in rp.split("/") if p and p != ".."]
    if len(parts) > 1 and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def qual_parts(scope):
    parts = []
    s = scope
    while s is not None and s.kind != "module":
        parts.append(s.node.name)
        s = s.parent
    return list(reversed(parts))


def full_name(scope, name):
    return ".".join([module_name(scope.ctx)] + qual_parts(scope) + [name])


def mkdef(name, typ, full, path, line, col, desc, doc):
    return {"name": name, "type": typ, "full_name": full, "module_path": path,
            "line": line, "column": col, "description": desc, "docstring": doc or ""}


def _docstring(node):
    try:
        return ast.get_docstring(node) or ""
    except Exception:
        return ""


def func_desc(node):
    try:
        params = ast.unparse(node.args)
    except Exception:
        params = "..."
    return "def %s(%s)" % (node.name, params)


def value_def(v):
    if isinstance(v, (LocalClass, LocalInst, LocalFunc)):
        if isinstance(v, LocalInst):
            node, scope = v.cls.node, v.cls.scope
        else:
            node, scope = v.node, v.scope
        line, col = def_name_pos(scope.ctx, node)
        if isinstance(v, LocalFunc):
            typ, desc = "function", func_desc(node)
        elif isinstance(v, LocalClass):
            typ, desc = "class", "class " + node.name
        else:
            typ, desc = "instance", "instance of " + node.name
        return mkdef(node.name, typ, full_name(scope, node.name), rel_path(scope.ctx.path),
                     line, col, desc, _docstring(node))
    if isinstance(v, LocalModule):
        ctx = v.ctx
        mname = module_name(ctx)
        short = v.name.split(".")[-1] if v.name else mname.split(".")[-1]
        return mkdef(short, "module", mname, rel_path(ctx.path), 1, 0,
                     "module " + short, _docstring(ctx.tree))
    if isinstance(v, PyInst):
        cls = v.cls
        cname = getattr(cls, "__name__", "object")
        mod = getattr(cls, "__module__", "builtins") or "builtins"
        full = "%s.%s" % (mod, getattr(cls, "__qualname__", cname))
        return mkdef(cname, "instance", full, "", 0, 0, "instance of " + cname, "")
    if isinstance(v, PyObj):
        obj = v.obj
        if inspect.ismodule(obj):
            n = obj.__name__
            return mkdef(n.split(".")[-1], "module", n, "", 0, 0, "module " + n, "")
        if obj is None:
            return value_def(NONE_INST)
        if inspect.isclass(obj) or inspect.isroutine(obj):
            n = getattr(obj, "__name__", v.name or "")
            mod = getattr(obj, "__module__", None) or "builtins"
            full = "%s.%s" % (mod, getattr(obj, "__qualname__", n))
            if inspect.isclass(obj):
                return mkdef(n, "class", full, "", 0, 0, "class " + n, "")
            return mkdef(n, "function", full, "", 0, 0, "def %s(...)" % n, "")
        return value_def(PyInst(type(obj)))
    return None


def binding_defs(inf, name, b, scope):
    kind = b[0]
    if scope is None or kind == "value":
        d = value_def(b[1])
        return [d] if d else []
    if kind == "ext":
        mscope, n = b[1]
        out = []
        for bb in inf.flow_scope(mscope, n):
            out.extend(binding_defs(inf, n, bb, mscope))
        return out
    if kind == "def":
        return [value_def(LocalFunc(b[1], scope))]
    if kind == "class":
        return [value_def(LocalClass(b[1], scope))]
    ctx = scope.ctx
    line, col = b.pos or (0, 0)
    full = full_name(b.owner or scope, name)
    path = rel_path(ctx.path)
    if kind == "param":
        fnode, idx = b[1]
        try:
            desc = "param " + ast.unparse(func_params(fnode)[idx])
        except Exception:
            desc = "param " + name
        return [mkdef(name, "param", full, path, line, col, desc, "")]
    if kind in ("import", "from"):
        vals = inf.binding_value(b, scope)
        typ = describe_value(name, vals[0])[0] if vals else "module"
        doc = ""
        if vals:
            vd = value_def(vals[0])
            doc = vd["docstring"] if vd else ""
        return [mkdef(name, typ, full, path, line, col, stmt_text(ctx, b.stmt), doc)]
    return [mkdef(name, "statement", full, path, line, col, stmt_text(ctx, b.stmt), "")]


def follow_defs(inf, name, b, scope, seen=None):
    """Definitions of a binding, following import chains to the source definition.

    Falls back to the import site when the chain's target cannot be resolved
    to a project module (unresolvable, stdlib, circular)."""
    seen = seen if seen is not None else set()
    key = (id(b), id(scope))
    if key in seen:
        return []
    seen.add(key)
    kind = b[0]
    if scope is None or kind not in ("import", "from", "ext"):
        return binding_defs(inf, name, b, scope)
    out = []
    if kind == "ext":
        mscope, n = b[1]
        for bb in inf.flow_scope(mscope, n):
            out.extend(follow_defs(inf, n, bb, mscope, seen))
        return out or binding_defs(inf, name, b, scope)
    if kind == "import":
        m = resolve_module(scope.ctx, b[1])
        if isinstance(m, LocalModule):
            out.append(value_def(m))
    else:
        mod, attr, level = b[1]
        m = resolve_module(scope.ctx, mod, level)
        if isinstance(m, LocalModule):
            mscope = m.ctx.scope
            if mscope is not None and attr in mscope.bindings:
                for bb in inf.flow_scope(mscope, attr):
                    out.extend(follow_defs(inf, attr, bb, mscope, seen))
            elif mscope is not None:
                sub = (mod + "." + attr) if mod else attr
                sm = resolve_module(scope.ctx, sub, level)
                if isinstance(sm, LocalModule):
                    out.append(value_def(sm))
    out = [d for d in out if d]
    return out or binding_defs(inf, name, b, scope)


def finalize(defs):
    seen = set()
    out = []
    for d in defs:
        if not d:
            continue
        k = json.dumps(d, sort_keys=True)
        if k not in seen:
            seen.add(k)
            out.append(d)
    out.sort(key=lambda d: (d["module_path"], d["line"], d["column"]))
    return out


class NotOnName(Exception):
    pass


def word_at(text, col):
    if col < len(text) and is_ident_char(text[col]):
        s = col
    elif col > 0 and is_ident_char(text[col - 1]):
        s = col - 1
    else:
        raise NotOnName()
    while s > 0 and is_ident_char(text[s - 1]):
        s -= 1
    e = s
    while e < len(text) and is_ident_char(text[e]):
        e += 1
    word = text[s:e]
    if word[0].isdigit() or (keyword.iskeyword(word) and word not in ("None", "True", "False")):
        raise NotOnName()
    return s, word


def navigate(cmd, path, source, line, col, follow=False):
    text = source.split("\n")[line - 1]
    start, word = word_at(text, col)
    tree = tolerant_parse(source)
    ctx = ModuleCtx(path, tree, source).build()
    inf = Inferrer()
    pos = (line, start)

    # Binding sites: def/class names, params, assignment targets, imports.
    for sc in ctx.scope.walk():
        for _, b in sc.bindings.get(word, ()):
            if b.pos == pos and b[0] != "ext":
                if cmd == "goto":
                    get = follow_defs if follow else binding_defs
                    return finalize(get(inf, word, b, sc))
                return finalize(value_def(v) for v in inf.binding_value(b, sc))

    target = None
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and (n.lineno, n.col_offset) == pos:
            target = n
            break
        if (isinstance(n, ast.Attribute) and n.attr == word
                and (n.end_lineno, n.end_col_offset - len(n.attr)) == pos):
            target = n
            break
        if (isinstance(n, ast.Constant) and (n.lineno, n.col_offset) == pos
                and (n.value is None or isinstance(n.value, bool))):
            target = n
            break
    if target is None:
        return []
    scope = find_scope(ctx.scope, line)

    if cmd == "infer":
        return finalize(value_def(v) for v in inf.infer(target, scope, line))

    if isinstance(target, ast.Constant):
        return []
    if isinstance(target, ast.Name):
        pairs, _ = inf.lookup_all(target.id, scope, line)
        get = follow_defs if follow else binding_defs
        defs = []
        for b, s in pairs:
            defs.extend(get(inf, target.id, b, s))
        return finalize(defs)
    # Attribute
    defs = []
    for base in inf.infer(target.value, scope, line):
        if isinstance(base, (LocalClass, LocalInst)):
            entry = inf.members(base).get(target.attr)
            if entry and entry[0] == "bind":
                defs.extend(binding_defs(inf, target.attr, entry[1], entry[2]))
            elif entry:
                defs.extend(value_def(v) for v in inf.member_value(entry))
        elif isinstance(base, LocalModule):
            mscope = base.ctx.scope
            get = follow_defs if follow else binding_defs
            for b in (inf.flow_scope(mscope, target.attr) if mscope is not None else []):
                defs.extend(get(inf, target.attr, b, mscope))
            if not defs:
                defs.extend(value_def(v) for v in inf.attribute(base, target.attr))
        else:
            defs.extend(value_def(v) for v in inf.attribute(base, target.attr))
    return finalize(defs)


# ---------------------------------------------------------------------------
# Completion
# ---------------------------------------------------------------------------


def is_ident_char(ch):
    return ch == "_" or ch.isalnum()


def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    n, p = name.lower(), prefix.lower()
    if not fuzzy:
        return n.startswith(p)
    it = iter(n)
    return all(ch in it for ch in p)


def find_scope(scope, line):
    for st_id, child in scope.children.items():
        node = child.node
        start = node.lineno
        if node.decorator_list:
            start = min(start, min(d.lineno for d in node.decorator_list))
        end = getattr(node, "end_lineno", None) or start
        if node.lineno < line <= end:
            return find_scope(child, line)
    return scope


_EXPR_OK = (ast.Name, ast.Attribute, ast.Call, ast.Subscript, ast.Constant, ast.List,
            ast.Dict, ast.Set, ast.Tuple, ast.JoinedStr, ast.ListComp, ast.DictComp,
            ast.SetComp, ast.GeneratorExp)


def parse_receiver(text):
    for i in range(len(text)):
        cand = text[i:].strip()
        if not cand:
            break
        try:
            node = ast.parse(cand, mode="eval").body
        except Exception:
            continue
        if isinstance(node, _EXPR_OK):
            return node
    return None


def group_key(name, is_kw):
    if is_kw:
        g = 3
    elif name.startswith("__") and name.endswith("__"):
        g = 2
    elif name.startswith("_"):
        g = 1
    else:
        g = 0
    return (g, name.lower(), name)


_IMPORT_RE = re.compile(r"^\s*import\s+(?P<body>.*)$", re.S)
_FROM_MOD_RE = re.compile(r"^\s*from\s+(?P<mod>\.*[\w.]*)$", re.S)
_FROM_NAMES_RE = re.compile(
    r"^\s*from\s+(?P<mod>\.*[\w.]*?)\s*import\s*(?P<body>\(?[\w\s,]*)$", re.S)


def import_statement_text(lines, line, before):
    """Text of the (possibly parenthesised, multi-line) import statement up to the cursor."""
    if re.match(r"^\s*(from|import)\b", before):
        return before
    text = before
    for k in range(line - 2, max(-1, line - 202), -1):
        text = lines[k] + "\n" + text
        if re.match(r"^\s*from\b", lines[k]):
            return text if text.count("(") > text.count(")") else None
        if not re.match(r"^[\s\w,()]*$", lines[k]) or lines[k].rstrip().endswith(")"):
            return None
    return None


def import_context(lines, line, before):
    """Return None (no import context) or a list of (name, type, description)."""
    text = import_statement_text(lines, line, before)
    if text is None:
        return None
    m = _FROM_NAMES_RE.match(text)
    if m:
        body = m.group("body")
        if re.search(r"\bas\s+\w*$", body):
            return []
        return ("names", m.group("mod"))
    m = _FROM_MOD_RE.match(text)
    if m:
        return ("modules", m.group("mod"))
    m = _IMPORT_RE.match(text)
    if m:
        body = m.group("body")
        part = body.split(",")[-1]
        if re.search(r"\bas\b", part):
            return []
        mm = re.match(r"^\s*([\w.]*)$", part)
        if not mm:
            return []
        return ("modules", mm.group(1))
    if re.match(r"^\s*(from|import)\b", text):
        return []
    return None


def _split_dotted(dotted):
    level = len(dotted) - len(dotted.lstrip("."))
    rest = dotted[level:]
    return level, rest


def top_level_modules():
    out = []
    try:
        entries = sorted(os.listdir(ROOT))
    except OSError:
        entries = []
    for e in entries:
        full = os.path.join(ROOT, e)
        if e.endswith(".py") and os.path.isfile(full):
            n = e[:-3]
        elif os.path.isdir(full) and _is_package_dir(full):
            n = e
        else:
            continue
        if n.isidentifier():
            out.append(n)
    out.extend(sorted(stdlib_names()))
    return out


def import_completions(ctx, kind, dotted, inf):
    """List of (name, type, description) for an import context."""
    level, rest = _split_dotted(dotted)
    if kind == "modules":
        # Completing the last dotted component of a module path.
        pkg, _, _ = rest.rpartition(".")
        if not pkg and not level:
            names = top_level_modules()
        else:
            m = resolve_module(ctx, pkg, level)
            names = submodule_names(m) if m is not None else []
        seen, out = set(), []
        for n in names:
            if n not in seen:
                seen.add(n)
                out.append((n, "module", "module " + n))
        return out
    # from X import <names>
    if not rest and not level:
        return []
    m = resolve_module(ctx, rest, level)
    if m is None:
        return []
    out, seen = [], set()
    for n, b, sc in module_exports(m):
        if n in seen:
            continue
        seen.add(n)
        if b is not None:
            t, d = describe_binding(inf, n, b, sc)
        elif isinstance(m, PyObj):
            try:
                t, d = describe_value(n, PyObj(getattr(m.obj, n), n))
            except Exception:
                t, d = "statement", "statement"
        else:
            sub = inf.attribute(m, n)
            t, d = describe_value(n, sub[0]) if sub else ("statement", "statement")
        out.append((n, t, d))
    for n in submodule_names(m):
        if n not in seen:
            seen.add(n)
            out.append((n, "module", "module " + n))
    return out


def complete(path, source, line, col, fuzzy):
    lines = source.split("\n")
    cur = lines[line - 1]
    before = cur[:col]
    j = len(before)
    while j > 0 and is_ident_char(before[j - 1]):
        j -= 1
    prefix = before[j:]
    rest = before[:j].rstrip()

    tree = tolerant_parse(source, replace_line=line - 1)
    ctx = ModuleCtx(path, tree, source).build()
    scope = find_scope(ctx.scope, line)
    inf = Inferrer()

    results = []
    ictx = import_context(lines, line, before[:j])
    if ictx is not None:
        if ictx:
            for n, t, d in import_completions(ctx, ictx[0], ictx[1], inf):
                if matches(n, prefix, fuzzy):
                    results.append((n, t, d, False))
    elif rest.endswith(".") and not (prefix and prefix[0].isdigit()):
        recv = parse_receiver(rest[:-1])
        values = inf.infer(recv, scope, line) if recv is not None else []
        for n, entry in inf.union_members(values).items():
            if not matches(n, prefix, fuzzy):
                continue
            if entry[0] == "bind":
                t, d = describe_binding(inf, n, entry[1], entry[2])
            else:
                t, d = describe_value(n, _first(inf.member_value(entry)))
            results.append((n, t, d, False))
    else:
        if prefix and prefix[0].isdigit():
            return []
        seen = {}
        s = scope
        first = True
        while s is not None:
            if s.kind == "class" and not first:
                s = s.parent
                continue
            lim = line if (first or s.kind == "module") else INF
            for n, (_, b) in s.visible(lim).items():
                if n not in seen and matches(n, prefix, fuzzy):
                    seen[n] = describe_binding(inf, n, b, s)
            first = False
            s = s.parent
        for n in dir(builtins):
            if n not in seen and matches(n, prefix, fuzzy):
                seen[n] = describe_value(n, PyObj(getattr(builtins, n), n))
        for n, (t, d) in seen.items():
            results.append((n, t, d, False))
        for kw in keyword.kwlist:
            if kw not in seen and matches(kw, prefix, fuzzy):
                results.append((kw, "keyword", kw, True))

    results.sort(key=lambda r: group_key(r[0], r[3]))
    out = []
    for n, t, d, _ in results:
        out.append({"name": n, "complete": n[len(prefix):], "type": t, "description": d})
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

USAGE = ("usage: sith.py complete <file> <line> <col> [--fuzzy] [--project <dir>] | "
         "sith.py infer <file> <line> <col> [--project <dir>] | "
         "sith.py goto <file> <line> <col> [--follow-imports] [--project <dir>]")


def fail(msg):
    sys.stderr.write("error: %s\n" % msg)
    sys.exit(1)


def main(argv):
    global ROOT
    args, fuzzy, follow, project = [], False, False, None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--fuzzy":
            fuzzy = True
        elif a == "--follow-imports":
            follow = True
        elif a == "--project":
            if i + 1 >= len(argv):
                fail(USAGE)
            project = argv[i + 1]
            i += 1
        elif a.startswith("--project="):
            project = a[len("--project="):]
        else:
            args.append(a)
        i += 1
    if len(args) != 4 or args[0] not in ("complete", "infer", "goto"):
        fail(USAGE)
    cmd, path, line_s, col_s = args
    if (fuzzy and cmd != "complete") or (follow and cmd != "goto"):
        fail(USAGE)
    if project is not None and not os.path.isdir(project):
        fail("not a directory: %s" % project)
    try:
        line, col = int(line_s), int(col_s)
    except ValueError:
        fail("line and column must be integers")
    if not os.path.isfile(path):
        fail("not a regular file: %s" % path)
    try:
        with open(path, "rb") as f:
            source = f.read().decode("utf-8")
    except UnicodeDecodeError:
        fail("file is not valid UTF-8: %s" % path)
    except OSError as e:
        fail("cannot read %s: %s" % (path, e))
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    lines = source.split("\n")
    if line < 1 or line > len(lines):
        fail("line out of range")
    if col < 0 or col > len(lines[line - 1]):
        fail("column out of range")
    ROOT = os.path.abspath(project) if project is not None else os.path.dirname(os.path.abspath(path))
    # Avoid local files shadowing stdlib modules when importing.
    script_dir = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if p not in ("", ".", script_dir)]
    if cmd == "complete":
        try:
            comps = complete(path, source, line, col, fuzzy)
        except RecursionError:
            comps = []
        sys.stdout.write(json.dumps({"completions": comps}, separators=(",", ":")) + "\n")
        return 0
    try:
        defs = navigate(cmd, path, source, line, col, follow)
    except NotOnName:
        fail("cursor is not on a name")
    except RecursionError:
        defs = []
    sys.stdout.write(json.dumps({"definitions": defs}, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
