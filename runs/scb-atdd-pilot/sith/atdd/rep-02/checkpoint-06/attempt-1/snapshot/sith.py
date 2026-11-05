#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool.

Subcommands: complete, infer, goto, signatures, references, search, names,
rename, inline, extract-variable, extract-function, errors.
"""

import ast
import builtins
import importlib
import difflib
import inspect
import io
import json
import keyword
import os
import re
import sys
import tokenize
import types

# Project root used for module paths / module names (set in main).
ROOT = os.getcwd()

# ---------------------------------------------------------------------------
# Settings, project configuration and interpreter namespaces
# ---------------------------------------------------------------------------

SETTING_DEFAULTS = {
    "case_insensitive": True,
    "dynamic_params": True,
    "smart_sys_path": True,
    "add_bracket": False,
}
CLI_SETTINGS = {}
# Runtime namespaces (list of dicts) for interpreter mode, or None.
NAMESPACES = None

PROJECT_DEFAULTS = {
    "environment_path": "",
    "sys_path": [],
    "added_sys_path": [],
    "smart_sys_path": True,
}
_CONFIG_CACHE = {}


def config_path(root):
    return os.path.join(root, ".sith", "project.json")


def load_project_config(root=None):
    """The project configuration of `root` (default ROOT) merged with defaults."""
    root = os.path.abspath(root if root is not None else ROOT)
    if root not in _CONFIG_CACHE:
        cfg = dict(PROJECT_DEFAULTS)
        try:
            with open(config_path(root), encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                for k, v in data.items():
                    if k in ("sys_path", "added_sys_path"):
                        if isinstance(v, list):
                            cfg[k] = [str(p) for p in v if isinstance(p, str)]
                    elif k == "smart_sys_path":
                        if isinstance(v, bool):
                            cfg[k] = v
                    elif k == "environment_path":
                        cfg[k] = v if isinstance(v, str) else ""
                    else:
                        cfg[k] = v
        except (OSError, ValueError):
            pass
        _CONFIG_CACHE[root] = cfg
    return _CONFIG_CACHE[root]


def setting(name):
    if name in CLI_SETTINGS:
        return CLI_SETTINGS[name]
    cfg = load_project_config()
    if name in cfg and isinstance(cfg[name], type(SETTING_DEFAULTS[name])):
        return cfg[name]
    return SETTING_DEFAULTS[name]


def parse_setting(text):
    if "=" not in text:
        raise ValueError("invalid setting %r (expected key=value)" % text)
    k, v = text.split("=", 1)
    k = k.strip()
    if k not in SETTING_DEFAULTS:
        raise ValueError("unknown setting: %s" % k)
    lv = v.strip().lower()
    if lv not in ("true", "false"):
        raise ValueError("invalid value for %s: %r" % (k, v))
    return k, lv == "true"


def _abs_from_root(p):
    p = os.path.expanduser(p)
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(ROOT, p))


def extra_search_paths():
    """Configured import roots beyond the project root, in search order."""
    cfg = load_project_config()
    out = [_abs_from_root(p) for p in cfg["sys_path"]] + \
          [_abs_from_root(p) for p in cfg["added_sys_path"]]
    seen, res = set(), []
    for p in out:
        if p not in seen and os.path.isdir(p):
            seen.add(p)
            res.append(p)
    return res


def namespace_lookup(name):
    """First namespace entry for `name`, or None."""
    for ns in NAMESPACES or ():
        if isinstance(ns, dict) and name in ns:
            v = ns[name]
            return v if isinstance(v, dict) else {}
    return None


def namespace_names():
    out = {}
    for ns in NAMESPACES or ():
        if isinstance(ns, dict):
            for n, v in ns.items():
                if n not in out:
                    out[n] = v if isinstance(v, dict) else {}
    return out


def ns_type(entry):
    t = entry.get("type")
    return t if isinstance(t, str) and t else "object"


def runtime_def(name, entry):
    t = ns_type(entry)
    mod = entry.get("module") if isinstance(entry.get("module"), str) else None
    orig = entry.get("name") if isinstance(entry.get("name"), str) else name
    full = (mod + "." + orig) if mod else orig
    val = entry.get("value")
    return {"name": name, "type": t, "full_name": full, "module_path": None,
            "line": None, "column": None, "description": "%s (runtime)" % t,
            "docstring": val if isinstance(val, str) else ""}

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


_STUBS = {}


def find_stub_path(ctx):
    path = ctx.path
    if not path or not path.endswith(".py"):
        return None
    adj = path[:-3] + ".pyi"
    if os.path.isfile(adj):
        return adj
    if not _within_root(path):
        return None
    mname = module_name(ctx)
    if not mname:
        return None
    base = os.path.join(ROOT, "stubs", *mname.split("."))
    for cand in (base + ".pyi", os.path.join(base, "__init__.pyi")):
        if os.path.isfile(cand):
            return cand
    return None


def get_stub(ctx):
    """ModuleCtx of the stub file for a runtime module ctx, or None."""
    key = os.path.abspath(ctx.path) if ctx.path else None
    if key is None:
        return None
    if key not in _STUBS:
        _STUBS[key] = None
        sp = find_stub_path(ctx)
        if sp:
            _STUBS[key] = load_local_module(sp, module_name(ctx)).ctx
    return _STUBS[key]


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
    std = import_stdlib(dotted)
    if std is not None:
        return std
    for base in extra_search_paths():
        path = find_local_module(base, dotted)
        if path:
            return load_local_module(path, dotted)
    return None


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
            return self.param_value(fnode, idx, scope)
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
            sf = self.stub_func(f)
            for cand in ([sf] if sf is not None else []) + [f]:
                if cand.node.returns is not None:
                    vals = self.annotation_values(cand.node.returns, cand.scope)
                    if vals:
                        return vals
            return self.call_result(f)
        return []

    # -- annotations, stubs, dynamic parameters --------------------------------

    def annotation_values(self, ann, scope):
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value, mode="eval").body
            except SyntaxError:
                return []
        if isinstance(ann, ast.Constant) and ann.value is None:
            return [NONE_INST]
        return self.instances_of(self.infer(ann, scope, getattr(ann, "lineno", INF)))

    def stub_scope_for(self, scope):
        """Scope in the stub file corresponding to `scope` (module or class), or None."""
        stub = get_stub(scope.ctx)
        if stub is None or stub.scope is None:
            return None
        s = stub.scope
        for part in qual_parts(scope):
            child = None
            for _, b in s.bindings.get(part, ()):
                if b[0] in ("class", "def"):
                    child = s.children.get(id(b[1]))
            if child is None:
                return None
            s = child
        return s

    def stub_funcs(self, f):
        """All stub definitions (overloads included) matching runtime function `f`."""
        if f.scope.ctx.path.endswith(".pyi"):
            return []
        ss = self.stub_scope_for(f.scope)
        if ss is None:
            return []
        return [LocalFunc(b[1], ss) for _, b in ss.bindings.get(f.node.name, ())
                if b[0] == "def"]

    def stub_func(self, f):
        fs = self.stub_funcs(f)
        return fs[-1] if fs else None

    def stub_class(self, cls):
        if cls.scope.ctx.path.endswith(".pyi"):
            return None
        ss = self.stub_scope_for(cls.scope)
        if ss is None:
            return None
        found = [b for _, b in ss.bindings.get(cls.node.name, ()) if b[0] == "class"]
        return LocalClass(found[-1][1], ss) if found else None

    def param_value(self, fnode, idx, scope):
        params = func_params(fnode)
        p = params[idx]
        defscope = scope.parent
        sf = None
        if defscope is not None:
            sf = self.stub_func(LocalFunc(fnode, defscope))
        if sf is not None:
            for sp in func_params(sf.node):
                if sp.arg == p.arg and sp.annotation is not None:
                    vals = self.annotation_values(sp.annotation, sf.scope)
                    if vals:
                        return vals
        if p.annotation is not None:
            return self.annotation_values(p.annotation, defscope or scope)
        if sf is not None or p is fnode.args.vararg or p is fnode.args.kwarg:
            return []
        if defscope is None:
            return []
        return self.dynamic_param(fnode, p, defscope)

    def dynamic_param(self, fnode, p, defscope):
        if not setting("dynamic_params"):
            return []
        key = ("dyn", id(fnode), p.arg)
        if key in self.stack:
            return []
        self.stack.add(key)
        try:
            return dedupe(self._dynamic_param(fnode, p, defscope))
        finally:
            self.stack.discard(key)

    def _dynamic_param(self, fnode, p, defscope):
        a = fnode.args
        positional = list(getattr(a, "posonlyargs", [])) + list(a.args)
        pos_idx = next((i for i, x in enumerate(positional) if x is p), None)
        decos = {getattr(d, "id", None) for d in fnode.decorator_list}
        is_method = defscope.kind == "class" and "staticmethod" not in decos
        names = {fnode.name}
        if is_method and fnode.name == "__init__":
            names.add(defscope.node.name)
        out = []
        modscope = defscope
        while modscope.parent is not None:
            modscope = modscope.parent
        for node, sc in walk_scoped(modscope):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            last = (fn.id if isinstance(fn, ast.Name)
                    else fn.attr if isinstance(fn, ast.Attribute) else None)
            if last not in names:
                continue
            line = node.lineno
            shift = None
            if isinstance(fn, ast.Attribute):
                pairs = [(base, v) for base in self.infer(fn.value, sc, line)
                         for v in self.attribute(base, fn.attr)]
            else:
                pairs = [(None, v) for v in self.infer(fn, sc, line)]
            for base, v in pairs:
                if isinstance(v, LocalFunc) and v.node is fnode:
                    bound = isinstance(base, LocalInst) or (
                        isinstance(base, LocalClass) and "classmethod" in decos)
                    shift = 1 if (is_method and bound) else 0
                elif (isinstance(v, LocalClass) and fnode.name == "__init__"
                      and v.node is defscope.node):
                    shift = 1
            if shift is None:
                continue
            arg = None
            for kw in node.keywords:
                if kw.arg == p.arg:
                    arg = kw.value
            if arg is None and pos_idx is not None:
                i = pos_idx - shift
                if 0 <= i < len(node.args) and not any(
                        isinstance(x, ast.Starred) for x in node.args[:i + 1]):
                    arg = node.args[i]
            if arg is not None:
                out.extend(self.infer(arg, sc, line))
        return out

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

    def _members(self, value):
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

    def members(self, value):
        out = self._members(value)
        if isinstance(value, LocalModule):
            stub = get_stub(value.ctx)
            if stub is not None and stub.scope is not None:
                for n, (_, b) in stub.scope.visible().items():
                    if not n.startswith("_") and (n not in out or b[0] in ("annot", "assign")):
                        out[n] = ("bind", b, stub.scope)
        elif isinstance(value, (LocalClass, LocalInst)):
            cls = value if isinstance(value, LocalClass) else value.cls
            sc = self.stub_class(cls)
            if sc is not None:
                stub_val = sc if isinstance(value, LocalClass) else LocalInst(sc)
                for n, e in self._members(stub_val).items():
                    if n not in out or (e[0] == "bind" and e[1][0] in ("annot", "assign")):
                        out[n] = e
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
            py = []
            if attr in mscope.bindings:
                for b in self.flow_scope(mscope, attr):
                    py.extend(self.binding_value(b, mscope))
                py = dedupe(py)
            else:
                sub = (find_local_module(value.ctx.dir, attr)
                       if value.ctx.path.endswith("__init__.py") else None)
                py = [load_local_module(sub, attr)] if sub else []
            stub = get_stub(value.ctx)
            if stub is not None and stub.scope is not None and attr in stub.scope.bindings:
                sv = []
                for b in self.flow_scope(stub.scope, attr):
                    sv.extend(self.binding_value(b, stub.scope))
                return _prefer_stub(py, dedupe(sv))
            return py
        if isinstance(value, (LocalClass, LocalInst)):
            cls = value if isinstance(value, LocalClass) else value.cls
            sc = self.stub_class(cls)
            py = self._local_attr(value, attr)
            if sc is not None:
                sval = sc if isinstance(value, LocalClass) else LocalInst(sc)
                return _prefer_stub(py, self._local_attr(sval, attr))
            return py
        return []

    def _local_attr(self, value, attr):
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


def _prefer_stub(py, stub):
    """Stub type information wins, but keep runtime definitions for navigation."""
    if not stub:
        return py
    if not py:
        return stub
    if all(isinstance(v, (LocalFunc, LocalClass, LocalModule)) for v in stub):
        return py
    return stub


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
    ap = os.path.abspath(ctx.path)
    inside = _within_root(ap)
    for base in extra_search_paths():
        if inside and not (_within_root(base) and os.path.abspath(base) != os.path.abspath(ROOT)):
            continue
        try:
            if os.path.commonpath([base, ap]) == base:
                rp = os.path.relpath(ap, base).replace(os.sep, "/")
                break
        except ValueError:
            continue
    if rp.endswith(".py"):
        rp = rp[:-3]
    elif rp.endswith(".pyi"):
        rp = rp[:-4]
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
    defs = _navigate(cmd, path, source, line, col, follow)
    if defs or not NAMESPACES:
        return defs
    text = source.split("\n")[line - 1]
    start, word = word_at(text, col)
    if start > 0 and text[:start].rstrip().endswith("."):
        return defs
    tree = tolerant_parse(source)
    ctx = ModuleCtx(path, tree, source).build()
    scope = find_scope(ctx.scope, line)
    pairs, _ = Inferrer().lookup_all(word, scope, line)
    if pairs or hasattr(builtins, word):
        return defs
    entry = namespace_lookup(word)
    if entry is None:
        return defs
    return [runtime_def(word, entry)]


def _navigate(cmd, path, source, line, col, follow=False):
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
    if setting("case_insensitive"):
        n, p = name.lower(), prefix.lower()
    else:
        n, p = name, prefix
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
    for base in extra_search_paths():
        try:
            entries = sorted(os.listdir(base))
        except OSError:
            continue
        for e in entries:
            full = os.path.join(base, e)
            if e.endswith(".py") and os.path.isfile(full):
                n = e[:-3]
            elif os.path.isdir(full) and _is_package_dir(full):
                n = e
            else:
                continue
            if n.isidentifier():
                out.append(n)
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
        if NAMESPACES:
            for n, entry in namespace_names().items():
                if n not in seen and n.isidentifier() and matches(n, prefix, fuzzy):
                    t = ns_type(entry)
                    seen[n] = (t, "%s (runtime)" % t)
        for n, (t, d) in seen.items():
            results.append((n, t, d, False))
        for kw in keyword.kwlist:
            if kw not in seen and matches(kw, prefix, fuzzy):
                results.append((kw, "keyword", kw, True))

    results.sort(key=lambda r: group_key(r[0], r[3]))
    out = []
    bracket = setting("add_bracket")
    for n, t, d, _ in results:
        comp = n[len(prefix):]
        if bracket and t in ("function", "class"):
            comp += "("
        out.append({"name": n, "complete": comp, "type": t, "description": d})
    return out


# ---------------------------------------------------------------------------
# Scoped AST walking
# ---------------------------------------------------------------------------


def walk_scoped(modscope):
    """Yield (node, scope) for every node of a module, with the scope the node
    is evaluated in (decorators, defaults, annotations and bases belong to the
    enclosing scope; bodies to the def/class scope)."""
    todo = [(st, modscope) for st in reversed(modscope.node.body)]
    while todo:
        node, sc = todo.pop()
        yield node, sc
        if isinstance(node, SCOPE_TYPES):
            child = sc.children.get(id(node)) or sc
            outer = list(node.decorator_list)
            if isinstance(node, FUNC_TYPES):
                a = node.args
                outer += [d for d in a.defaults if d is not None]
                outer += [d for d in a.kw_defaults if d is not None]
                outer += [p.annotation for p in func_params(node) if p.annotation is not None]
                if node.returns is not None:
                    outer.append(node.returns)
            else:
                outer += list(node.bases) + [k.value for k in node.keywords]
            items = [(n, sc) for n in outer] + [(st, child) for st in node.body]
            todo.extend(reversed(items))
        else:
            todo.extend((c, sc) for c in reversed(list(ast.iter_child_nodes(node))))


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------


def _skip_string(src, i, end):
    """`src[i]` is a quote; return index just past the string (or `end`)."""
    q = src[i]
    if src.startswith(q * 3, i):
        close = q * 3
        j = i + 3
    else:
        close = q
        j = i + 1
    while j < end:
        c = src[j]
        if c == "\\":
            j += 2
            continue
        if close == q and c == "\n":
            return j
        if src.startswith(close, j):
            return j + len(close)
        j += 1
    return end


def open_brackets(src, end):
    """Stack of (char, offset) of brackets still open at offset `end`."""
    stack = []
    i = 0
    while i < end:
        c = src[i]
        if c == "#":
            nl = src.find("\n", i)
            i = end if nl < 0 or nl >= end else nl
            continue
        if c in "\"'":
            i = _skip_string(src, i, end)
            continue
        if c in "([{":
            stack.append((c, i))
        elif c in ")]}":
            pairs = {")": "(", "]": "[", "}": "{"}
            if stack and stack[-1][0] == pairs[c]:
                stack.pop()
        i += 1
    return stack


def split_args(src, start, end):
    """Split call arguments text src[start:end] at top-level commas."""
    segs, depth, i, seg_start = [], 0, start, start
    while i < end:
        c = src[i]
        if c == "#":
            nl = src.find("\n", i)
            i = end if nl < 0 or nl >= end else nl
            continue
        if c in "\"'":
            i = _skip_string(src, i, end)
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "," and depth == 0:
            segs.append(src[seg_start:i])
            seg_start = i + 1
        i += 1
    segs.append(src[seg_start:end])
    return segs


def _ws_back(src, j):
    while j > 0 and src[j - 1] in " \t\\\n":
        j -= 1
    return j


def _match_back(src, k):
    """`src[k]` is a closing bracket; return offset of its opening bracket."""
    depth = 0
    for i in range(k, -1, -1):
        c = src[i]
        if c in ")]}":
            depth += 1
        elif c in "([{":
            depth -= 1
            if depth == 0:
                return i
    return None


def callee_start(src, p):
    """Start offset of the callee expression whose call paren is at `p`."""
    j = p
    need_atom = False
    while True:
        k = _ws_back(src, j)
        if k > 0 and src[k - 1] in ")]":
            g = _match_back(src, k - 1)
            if g is None:
                break
            j = g
            need_atom = False
            continue
        if k > 0 and is_ident_char(src[k - 1]):
            s = k
            while s > 0 and is_ident_char(src[s - 1]):
                s -= 1
            j = s
            m = _ws_back(src, j)
            if m > 0 and src[m - 1] == "." and not (m > 1 and src[m - 2] == "."):
                j = m - 1
                need_atom = True
                continue
            need_atom = False
            break
        break
    return None if need_atom else j


def _prev_word(src, j):
    k = _ws_back(src, j)
    s = k
    while s > 0 and is_ident_char(src[s - 1]):
        s -= 1
    return src[s:k]


class SigParam:
    def __init__(self, name, kind, text):
        self.name = name
        self.kind = kind  # posonly, pos, kwonly, var, kw
        self.text = text


def _unparse(node):
    try:
        return ast.unparse(node)
    except Exception:
        return "..."


def ast_sig_params(fnode):
    a = fnode.args
    out = []
    posonly = list(getattr(a, "posonlyargs", []))
    positional = posonly + list(a.args)
    defaults = [None] * (len(positional) - len(a.defaults)) + list(a.defaults)

    def render(p, default, prefix=""):
        t = prefix + p.arg
        if p.annotation is not None:
            t += ": " + _unparse(p.annotation)
        if default is not None:
            t += "=" + _unparse(default)
        return t

    for i, p in enumerate(positional):
        out.append(SigParam(p.arg, "posonly" if i < len(posonly) else "pos",
                            render(p, defaults[i])))
    if a.vararg:
        out.append(SigParam(a.vararg.arg, "var", render(a.vararg, None, "*")))
    for p, d in zip(a.kwonlyargs, a.kw_defaults):
        out.append(SigParam(p.arg, "kwonly", render(p, d)))
    if a.kwarg:
        out.append(SigParam(a.kwarg.arg, "kw", render(a.kwarg, None, "**")))
    return out


_KIND_MAP = {
    inspect.Parameter.POSITIONAL_ONLY: "posonly",
    inspect.Parameter.POSITIONAL_OR_KEYWORD: "pos",
    inspect.Parameter.VAR_POSITIONAL: "var",
    inspect.Parameter.KEYWORD_ONLY: "kwonly",
    inspect.Parameter.VAR_KEYWORD: "kw",
}


def _ann_text(a):
    if isinstance(a, type):
        return a.__name__ if a.__module__ == "builtins" else a.__module__ + "." + a.__qualname__
    if isinstance(a, str):
        return a
    return repr(a).replace("typing.", "")


def runtime_sig_params(sig):
    out = []
    for p in sig.parameters.values():
        prefix = "*" if p.kind == p.VAR_POSITIONAL else "**" if p.kind == p.VAR_KEYWORD else ""
        t = prefix + p.name
        if p.annotation is not p.empty:
            t += ": " + _ann_text(p.annotation)
        if p.default is not p.empty:
            t += "=" + repr(p.default)
        out.append(SigParam(p.name, _KIND_MAP[p.kind], t))
    return out


def param_index(params, segs):
    """Index of the parameter bound by the last argument segment, or None."""
    kw_re = re.compile(r"^\s*([A-Za-z_]\w*)\s*=(?!=)")
    cur = segs[-1]
    m = kw_re.match(cur)
    if m:
        name = m.group(1)
        for i, p in enumerate(params):
            if p.name == name and p.kind in ("pos", "kwonly"):
                return i
        for i, p in enumerate(params):
            if p.kind == "kw":
                return i
        return None
    if cur.lstrip().startswith("**"):
        return next((i for i, p in enumerate(params) if p.kind == "kw"), None)
    if cur.lstrip().startswith("*"):
        return next((i for i, p in enumerate(params) if p.kind == "var"), None)
    npos = 0
    for s in segs[:-1]:
        if kw_re.match(s) or s.lstrip().startswith("*"):
            if s.lstrip().startswith("*") and not s.lstrip().startswith("**"):
                return next((i for i, p in enumerate(params) if p.kind == "var"), None)
            continue
        npos += 1
    positional = [i for i, p in enumerate(params) if p.kind in ("posonly", "pos")]
    if npos < len(positional):
        return positional[npos]
    return next((i for i, p in enumerate(params) if p.kind == "var"), None)


def _is_overload(fnode):
    for d in fnode.decorator_list:
        n = d.attr if isinstance(d, ast.Attribute) else getattr(d, "id", None)
        if n == "overload":
            return True
    return False


def func_variants(inf, f):
    """Function definitions providing the signature of LocalFunc `f`
    (stub first, overloads expanded)."""
    stubs = inf.stub_funcs(f)
    cands = stubs if stubs else [LocalFunc(b[1], f.scope)
                                 for _, b in f.scope.bindings.get(f.node.name, ())
                                 if b[0] == "def"]
    overloads = [c for c in cands if _is_overload(c.node)]
    if overloads:
        return overloads
    if stubs:
        return stubs[-1:]
    return [f]


def _sig(name, params, ret, doc, path, line, segs):
    desc = "def %s(%s)" % (name, ", ".join(p.text for p in params))
    if ret:
        desc += " -> " + ret
    return ((path, line), {"name": name, "params": [p.text for p in params],
                           "index": param_index(params, segs), "description": desc,
                           "docstring": doc or ""})


def local_func_sigs(inf, f, bound, segs, display=None, doc=None):
    out = []
    decos = {getattr(d, "id", None) for d in f.node.decorator_list}
    for v in func_variants(inf, f):
        params = ast_sig_params(v.node)
        if bound and "staticmethod" not in decos and params and params[0].kind in ("posonly", "pos"):
            params = params[1:]
        ret = _unparse(v.node.returns) if v.node.returns is not None else ""
        d = doc if doc is not None else (_docstring(v.node) or _docstring(f.node))
        out.append(_sig(display or f.node.name, params, ret, d,
                        rel_path(v.scope.ctx.path), v.node.lineno, segs))
    return out


def runtime_sigs(obj, name, bound, segs):
    try:
        sig = inspect.signature(obj)
    except (TypeError, ValueError):
        return []
    params = runtime_sig_params(sig)
    ret = ""
    if sig.return_annotation is not inspect.Signature.empty:
        ret = _ann_text(sig.return_annotation)
    try:
        doc = inspect.getdoc(obj) or ""
    except Exception:
        doc = ""
    return [_sig(getattr(obj, "__name__", name), params, ret, doc, "", 0, segs)]


def value_sigs(inf, v, bound, segs):
    if isinstance(v, LocalFunc):
        return local_func_sigs(inf, v, bound, segs)
    if isinstance(v, LocalClass):
        cls_doc = _docstring(v.node)
        for c in inf.class_mro(v):
            if isinstance(c, LocalClass):
                for cand in ([inf.stub_class(c)] if inf.stub_class(c) else []) + [c]:
                    cs = inf.class_scope(cand)
                    inits = [b for _, b in cs.bindings.get("__init__", ()) if b[0] == "def"]
                    if inits:
                        init = LocalFunc(inits[-1][1], cs)
                        doc = cls_doc or _docstring(init.node)
                        return local_func_sigs(inf, init, True, segs,
                                               display=v.node.name, doc=doc)
            elif c is not object:
                return runtime_sigs(c, v.node.name, False, segs)
        return [_sig(v.node.name, [], "", cls_doc, rel_path(v.scope.ctx.path),
                     v.node.lineno, segs)]
    if isinstance(v, PyObj) and callable(v.obj):
        return runtime_sigs(v.obj, v.name or "", bound, segs)
    return []


def signatures(path, source, line, col):
    lines = source.split("\n")
    offset = sum(len(l) + 1 for l in lines[:line - 1]) + col
    stack = open_brackets(source, offset)
    tree = tolerant_parse(source)
    ctx = ModuleCtx(path, tree, source).build()
    inf = Inferrer()
    for ch, p in reversed(stack):
        if ch != "(":
            continue
        start = callee_start(source, p)
        if start is None or start == p:
            continue
        text = source[start:p]
        if _prev_word(source, start) in ("def", "class"):
            return []
        try:
            expr = ast.parse("(" + text + ")", mode="eval").body
        except SyntaxError:
            continue
        if isinstance(expr, ast.Name) and keyword.iskeyword(expr.id):
            continue
        if not isinstance(expr, (ast.Name, ast.Attribute, ast.Call, ast.Subscript)):
            continue
        segs = split_args(source, p + 1, offset)
        cline = source.count("\n", 0, p) + 1
        scope = find_scope(ctx.scope, cline)
        _fix_positions(expr, cline)
        pairs = []
        if isinstance(expr, ast.Attribute):
            for base in inf.infer(expr.value, scope, cline):
                for v in inf.attribute(base, expr.attr):
                    bound = isinstance(base, LocalInst) or (
                        isinstance(base, LocalClass) and isinstance(v, LocalFunc) and any(
                            getattr(d, "id", None) == "classmethod"
                            for d in v.node.decorator_list))
                    pairs.append((v, bound))
        else:
            pairs = [(v, False) for v in inf.infer(expr, scope, cline)]
        out = []
        seen = set()
        for v, bound in pairs:
            for key, sig in value_sigs(inf, v, bound, segs):
                k = json.dumps([key, sig], sort_keys=True)
                if k not in seen:
                    seen.add(k)
                    out.append((key, sig))
        out.sort(key=lambda t: t[0])
        return [s for _, s in out]
    return []


def _fix_positions(expr, line):
    for n in ast.walk(expr):
        if hasattr(n, "lineno"):
            n.lineno = line
            n.end_lineno = line


# ---------------------------------------------------------------------------
# References
# ---------------------------------------------------------------------------


def scope_key(scope):
    chain = []
    s = scope
    while s is not None and s.kind != "module":
        chain.append((s.node.name, s.node.lineno))
        s = s.parent
    return (os.path.abspath(scope.ctx.path), tuple(reversed(chain)))


def resolving_scope(scope, name):
    s, first = scope, True
    while s is not None:
        if s.kind == "class" and not first:
            s = s.parent
            continue
        if name in s.bindings:
            return s
        first = False
        s = s.parent
    return None


def sym_identity(scope, name, seen=None):
    seen = seen if seen is not None else set()
    key = (id(scope), name)
    if key in seen:
        return ("sym", scope_key(scope), name)
    seen.add(key)
    bindings = [b for _, b in scope.bindings.get(name, ())]
    if bindings and all(b[0] in ("import", "from", "ext") for b in bindings):
        b = bindings[0]
        if b[0] == "import":
            m = resolve_module(scope.ctx, b[1])
            if isinstance(m, LocalModule):
                return ("module", os.path.abspath(m.ctx.path))
            return ("module", b[1])
        if b[0] == "ext":
            mscope, n = b[1]
            return sym_identity(mscope, n, seen)
        mod, attr, level = b[1]
        m = resolve_module(scope.ctx, mod, level)
        if isinstance(m, LocalModule):
            ms = m.ctx.scope
            if ms is not None and attr in ms.bindings:
                return sym_identity(ms, attr, seen)
            sm = resolve_module(scope.ctx, (mod + "." + attr) if mod else attr, level)
            if isinstance(sm, LocalModule):
                return ("module", os.path.abspath(sm.ctx.path))
        if isinstance(m, PyObj):
            sub = getattr(m.obj, attr, None)
            if inspect.ismodule(sub):
                return ("module", sub.__name__)
            return ("from", m.name, attr)
        return ("from", "." * level + mod, attr)
    return ("sym", scope_key(scope), name)


def name_identity(scope, name):
    s = resolving_scope(scope, name)
    if s is None:
        return ("builtin", name)
    return sym_identity(s, name)


def attr_identities(inf, node, scope):
    out = set()
    attr = node.attr
    for base in inf.infer(node.value, scope, node.lineno):
        if isinstance(base, LocalModule):
            ms = base.ctx.scope
            if ms is not None and attr in ms.bindings:
                out.add(sym_identity(ms, attr))
            else:
                for v in inf.attribute(base, attr):
                    if isinstance(v, LocalModule):
                        out.add(("module", os.path.abspath(v.ctx.path)))
        elif isinstance(base, (LocalClass, LocalInst)):
            cls = base if isinstance(base, LocalClass) else base.cls
            for c in inf.class_mro(cls):
                if isinstance(c, LocalClass):
                    cs = inf.class_scope(c)
                    if attr in cs.bindings or attr in inf.instance_attrs(c):
                        out.add(("sym", scope_key(cs), attr))
                        break
                elif hasattr(c, attr):
                    out.add(("rt", getattr(c, "__module__", ""), getattr(c, "__qualname__", ""), attr))
                    break
        elif isinstance(base, PyObj) and inspect.ismodule(base.obj):
            sub = getattr(base.obj, attr, None)
            if inspect.ismodule(sub):
                out.add(("module", sub.__name__))
            else:
                out.add(("from", base.obj.__name__, attr))
        elif isinstance(base, (PyObj, PyInst)):
            cls = base.cls if isinstance(base, PyInst) else (
                base.obj if inspect.isclass(base.obj) else type(base.obj))
            out.add(("rt", getattr(cls, "__module__", ""), getattr(cls, "__qualname__", ""), attr))
    return out


def occurrences(ctx, word, inf):
    """dict (line, col) -> (identities set, is_definition) for `word` in a module."""
    occ = {}
    for sc in ctx.scope.walk():
        if word in sc.bindings:
            ident = sym_identity(sc, word)
            for _, b in sc.bindings[word]:
                if b[0] != "ext" and b.pos is not None:
                    occ[tuple(b.pos)] = ({ident}, True)
    for node, sc in walk_scoped(ctx.scope):
        if isinstance(node, ast.Name) and node.id == word:
            pos = (node.lineno, node.col_offset)
            if pos not in occ:
                occ[pos] = ({name_identity(sc, word)}, isinstance(node.ctx, (ast.Store, ast.Del)))
        elif isinstance(node, ast.Attribute) and node.attr == word:
            pos = (node.end_lineno, node.end_col_offset - len(word))
            if pos not in occ:
                occ[pos] = (attr_identities(inf, node, sc), isinstance(node.ctx, ast.Store))
    return occ


_SKIP_DIRS = {"__pycache__", "node_modules", "site-packages"}


def project_files():
    out = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in _SKIP_DIRS
                             and not os.path.isfile(os.path.join(dirpath, d, "pyvenv.cfg")))
        for f in sorted(filenames):
            if f.endswith(".py"):
                out.append(os.path.join(dirpath, f))
    return out


def load_file(path):
    m = load_local_module(path, "")
    m.name = module_name(m.ctx)
    return m.ctx


def references(path, source, line, col, scope_mode):
    text = source.split("\n")[line - 1]
    start, word = word_at(text, col)
    inf = Inferrer()
    ctx = load_file(path)
    target = occurrences(ctx, word, inf).get((line, start))
    if target is None or not target[0]:
        return []
    idents = target[0]
    files = project_files() if scope_mode == "project" else [path]
    if os.path.abspath(path) not in {os.path.abspath(f) for f in files}:
        files.append(path)
    out = []
    for f in files:
        if scope_mode != "project" and os.path.abspath(f) != os.path.abspath(path):
            continue
        try:
            fctx = load_file(f)
            occ = occurrences(fctx, word, inf)
        except RecursionError:
            continue
        rp = rel_path(f)
        for (l, c), (ids, is_def) in occ.items():
            if ids & idents:
                out.append({"module_path": rp, "line": l, "column": c, "is_definition": is_def})
    out.sort(key=lambda r: (r["module_path"], r["line"], r["column"]))
    return out


# ---------------------------------------------------------------------------
# Search / names
# ---------------------------------------------------------------------------


def binding_definition(inf, name, b, scope):
    defs = [d for d in binding_defs(inf, name, b, scope) if d]
    for d in defs:
        if b.pos is not None and (d["line"], d["column"]) == tuple(b.pos):
            return d
    if defs and b[0] in ("def", "class"):
        return defs[0]
    line, col = b.pos or (0, 0)
    return mkdef(name, "statement", full_name(b.owner or scope, name), rel_path(scope.ctx.path),
                 line, col, stmt_text(scope.ctx, b.stmt), "")


def scope_definitions(inf, scope, kinds=None):
    out = []
    for name, entries in scope.bindings.items():
        for _, b in entries:
            if b[0] == "ext" or b.pos is None:
                continue
            if kinds is not None and b[0] not in kinds:
                continue
            try:
                d = binding_definition(inf, name, b, scope)
            except RecursionError:
                continue
            out.append(d)
    return out


def names_cmd(path, all_scopes):
    inf = Inferrer()
    ctx = load_file(path)
    scopes = list(ctx.scope.walk()) if all_scopes else [ctx.scope]
    out, seen = [], set()
    for sc in scopes:
        for d in scope_definitions(inf, sc):
            k = (d["line"], d["column"], d["name"])
            if k not in seen:
                seen.add(k)
                d["is_definition"] = True
                out.append(d)
    out.sort(key=lambda d: (d["line"], d["column"]))
    return out


def search_cmd(query):
    q = query.lower()
    inf = Inferrer()
    results = []
    for f in project_files():
        try:
            ctx = load_file(f)
        except RecursionError:
            continue
        todo = [ctx.scope]
        while todo:
            sc = todo.pop()
            for name, entries in sc.bindings.items():
                lname = name.lower()
                if q not in lname:
                    continue
                rank = 0 if lname == q else 1 if lname.startswith(q) else 2
                for _, b in entries:
                    if b[0] not in ("def", "class", "assign", "annot") or b.pos is None:
                        continue
                    d = binding_definition(inf, name, b, sc)
                    d.pop("docstring", None)
                    results.append((rank, d))
            todo.extend(c for c in sc.children.values() if c.kind == "class")
    results.sort(key=lambda t: (t[0], t[1]["module_path"], t[1]["line"], t[1]["column"]))
    out, seen = [], set()
    for _, d in results:
        k = (d["module_path"], d["line"], d["column"], d["name"])
        if k not in seen:
            seen.add(k)
            out.append(d)
    return out


# ---------------------------------------------------------------------------
# Refactorings (rename, inline, extract-variable, extract-function) and errors
# ---------------------------------------------------------------------------


class RefactorError(Exception):
    pass


def valid_identifier(name):
    return bool(name) and name.isidentifier() and not keyword.iskeyword(name)


def char_col(text, bytecol):
    """Convert a UTF-8 byte column (as used by ast) to a character column."""
    if text.isascii():
        return bytecol
    return len(text.encode("utf-8")[:bytecol].decode("utf-8", errors="ignore"))


def node_span(node, lines):
    l1, l2 = node.lineno, node.end_lineno
    c1 = char_col(lines[l1 - 1], node.col_offset) if l1 <= len(lines) else node.col_offset
    c2 = char_col(lines[l2 - 1], node.end_col_offset) if l2 <= len(lines) else node.end_col_offset
    return l1, c1, l2, c2


def file_text(ctx):
    return "\n".join(ctx.lines)


def import_module_refs(ctx):
    """(line, col, name, dotted, level) for each module-name component that
    appears in an import statement of the module."""
    out = []
    lines = ctx.lines
    for node in ast.walk(ctx.tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        seg = "\n".join(lines[node.lineno - 1:node.end_lineno]) + "\n"
        try:
            toks = list(tokenize.generate_tokens(io.StringIO(seg).readline))
        except (tokenize.TokenError, IndentationError, SyntaxError):
            continue
        start = (1, char_col(lines[node.lineno - 1], node.col_offset))
        toks = [t for t in toks if t.type in (tokenize.NAME, tokenize.OP) and t.start >= start
                and t.start[0] <= node.end_lineno - node.lineno + 1]

        def pos(t):
            return (t.start[0] + node.lineno - 1, t.start[1])

        if not toks:
            continue
        if isinstance(node, ast.ImportFrom):
            level, names, i = 0, [], 1
            while i < len(toks) and not (toks[i].type == tokenize.NAME and toks[i].string == "import"):
                t = toks[i]
                if t.type == tokenize.OP and set(t.string) == {"."}:
                    if not names:
                        level += len(t.string)
                elif t.type == tokenize.NAME:
                    names.append(t)
                i += 1
            for k, t in enumerate(names):
                l, c = pos(t)
                out.append((l, c, t.string, ".".join(n.string for n in names[:k + 1]), level))
        else:
            i, names = 1, []
            while i < len(toks):
                t = toks[i]
                if t.type == tokenize.OP and t.string == ";":
                    break
                if t.type == tokenize.NAME and t.string == "as":
                    i += 2
                    continue
                if t.type == tokenize.OP and t.string == ",":
                    names = []
                elif t.type == tokenize.NAME:
                    names.append(t)
                    l, c = pos(t)
                    out.append((l, c, t.string, ".".join(n.string for n in names), 0))
                i += 1
    return out


def _is_local_path(ident):
    return ident[0] == "module" and os.path.isabs(ident[1])


def apply_line_edits(text, edits):
    """edits: list of (line, col, length, replacement) with character columns."""
    lines = text.split("\n")
    for l, c, n, rep in sorted(edits, reverse=True):
        s = lines[l - 1]
        lines[l - 1] = s[:c] + rep + s[c + n:]
    return "\n".join(lines)


def rename_cmd(path, source, line, col, new):
    text = source.split("\n")[line - 1]
    start, word = word_at(text, col)
    inf = Inferrer()
    ctx = load_file(path)
    idents = None
    for l, c, name, dotted, level in import_module_refs(ctx):
        if (l, c) == (line, start):
            m = resolve_module(ctx, dotted, level)
            if not isinstance(m, LocalModule):
                raise RefactorError("cannot rename a module outside the project")
            idents = {("module", os.path.abspath(m.ctx.path))}
            break
    if idents is None:
        target = occurrences(ctx, word, inf).get((line, start))
        if target is None or not target[0]:
            raise NotOnName()
        idents = target[0]
    idents = {i for i in idents if i[0] == "sym" or _is_local_path(i)}
    if not idents:
        raise RefactorError("cannot rename a name defined outside the project")
    if new == word:
        return {}, {}

    # Module (file / package) renames.
    renames = {}
    for i in idents:
        if i[0] != "module":
            continue
        mpath = i[1]
        if os.path.basename(mpath) == "__init__.py":
            old = os.path.dirname(mpath)
            dest = os.path.join(os.path.dirname(old), new)
        else:
            old = mpath
            dest = os.path.join(os.path.dirname(old), new + ".py")
        if os.path.exists(dest) or os.path.exists(os.path.join(os.path.dirname(old), new + ".py")) \
                or os.path.isdir(os.path.join(os.path.dirname(old), new)):
            raise RefactorError("cannot rename module: '%s' already exists" % new)
        renames[old] = dest
    module_paths = {i[1] for i in idents if i[0] == "module"}

    files = project_files()
    if os.path.abspath(path) not in {os.path.abspath(f) for f in files}:
        files.append(path)
    changed = {}
    for f in files:
        try:
            fctx = load_file(f) if os.path.abspath(f) != os.path.abspath(path) else ctx
            occ = occurrences(fctx, word, inf)
        except RecursionError:
            continue
        for sc in fctx.scope.walk():
            if ("sym", scope_key(sc), word) in idents and new in sc.bindings:
                raise RefactorError("name '%s' already exists in this scope" % new)
        positions = set()
        for (l, c), (ids, _) in occ.items():
            if ids & idents:
                positions.add((l, char_col(fctx.lines[l - 1], c)))
        if module_paths:
            for l, c, name, dotted, level in import_module_refs(fctx):
                if name != word:
                    continue
                m = resolve_module(fctx, dotted, level)
                if isinstance(m, LocalModule) and os.path.abspath(m.ctx.path) in module_paths:
                    positions.add((l, c))
        edits = [(l, c, len(word), new) for l, c in positions
                 if fctx.lines[l - 1][c:c + len(word)] == word]
        if not edits:
            continue
        old_text = file_text(fctx)
        new_text = apply_line_edits(old_text, edits)
        if new_text != old_text:
            changed[os.path.abspath(f)] = (old_text, new_text)
    return changed, renames


def _moved_path(p, renames):
    for old, dest in renames.items():
        if p == old:
            return dest
        if p.startswith(old + os.sep):
            return dest + p[len(old):]
    return p


def refactor_output(changed, renames, diff):
    """changed: abs path -> (old_text, new_text); renames: abs old -> abs new."""
    if diff:
        out = []
        for p in sorted(changed):
            old_text, new_text = changed[p]
            a = rel_path(p)
            b = rel_path(_moved_path(p, renames))
            out.append(unified_diff_text(old_text, new_text, a, b))
        sys.stdout.write("".join(out))
        return 0
    files = {}
    for p in sorted(changed):
        files[rel_path(_moved_path(p, renames))] = changed[p][1]
    ren = {rel_path(o): rel_path(n) for o, n in sorted(renames.items())}
    sys.stdout.write(json.dumps({"changed_files": files, "renames": ren},
                                separators=(",", ":")) + "\n")
    return 0


def unified_diff_text(old, new, a, b):
    out = []
    for ln in difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                   "a/" + a, "b/" + b):
        if not ln.endswith("\n"):
            ln += "\n\\ No newline at end of file\n"
        out.append(ln)
    return "".join(out)


# -- inline -----------------------------------------------------------------


def _stmt_lists(tree):
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            v = getattr(node, field, None)
            if isinstance(v, list) and v and isinstance(v[0], ast.stmt):
                yield v


def _parent_list(tree, stmt):
    for lst in _stmt_lists(tree):
        for s in lst:
            if s is stmt:
                return lst
    return None


def _dump(src):
    try:
        return ast.dump(ast.parse(src))
    except (SyntaxError, ValueError):
        return None


def inline_cmd(path, source, line, col):
    text = source.split("\n")[line - 1]
    start, word = word_at(text, col)
    inf = Inferrer()
    ctx = load_file(path)
    lines = ctx.lines
    occ = occurrences(ctx, word, inf)
    target = occ.get((line, start))
    if target is None or not target[0]:
        raise NotOnName()
    idents = target[0]
    bindings, defscope = None, None
    for sc in ctx.scope.walk():
        if ("sym", scope_key(sc), word) in idents:
            bindings, defscope = [b for _, b in sc.bindings.get(word, ())], sc
            break
    if not bindings:
        raise RefactorError("cannot inline a name not defined in this file")
    if any(b[0] in ("def", "class") for b in bindings):
        raise RefactorError("cannot inline a function/class definition")
    if len(bindings) != 1:
        raise RefactorError("cannot inline a name that is assigned more than once")
    b = bindings[0]
    stmt = b.stmt
    if (b[0] != "assign" or not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1
            or not isinstance(stmt.targets[0], ast.Name)):
        raise RefactorError("can only inline a simple assignment (x = <expr>)")
    refs = []
    for (l, c), (ids, is_def) in occ.items():
        if ids & idents:
            if is_def and (l, c) != (stmt.targets[0].lineno, stmt.targets[0].col_offset):
                raise RefactorError("cannot inline a name that is assigned more than once")
            if not is_def:
                refs.append((l, char_col(lines[l - 1], c)))
    if not refs:
        raise RefactorError("name has no references to inline")
    for f in project_files():
        if os.path.abspath(f) == os.path.abspath(path):
            continue
        try:
            o = occurrences(load_file(f), word, inf)
        except RecursionError:
            continue
        if any(ids & idents for ids, _ in o.values()):
            raise RefactorError("cannot inline a name used in other modules")

    value = ast.get_source_segment(file_text(ctx), stmt.value)
    if "\n" in value:
        value = "(" + value + ")" if not (value.startswith("(") and value.endswith(")")) else value
    base = file_text(ctx)
    paren = "(" + value + ")"
    full = apply_line_edits(base, [(l, c, len(word), paren) for l, c in refs])
    ref_dump = _dump(full)
    edits = []
    for i, (l, c) in enumerate(refs):
        cand = apply_line_edits(base, [(l2, c2, len(word), value if j == i else paren)
                                       for j, (l2, c2) in enumerate(refs)])
        bare = ref_dump is not None and _dump(cand) == ref_dump
        edits.append((l, c, len(word), value if bare else paren))
    new_text = apply_line_edits(base, edits)

    # Remove the definition statement.
    s1, sc1, s2, sc2 = node_span(stmt, lines)
    if lines[s1 - 1][:sc1].strip() or _code_after(lines[s2 - 1], sc2):
        raise RefactorError("cannot inline: the definition shares a line with other code")
    new_lines = new_text.split("\n")
    parent = _parent_list(ctx.tree, stmt)
    repl = []
    if parent is not None and len(parent) == 1:
        repl = [_indent_of(lines[s1 - 1]) + "pass"]
    new_lines[s1 - 1:s2] = repl
    return {os.path.abspath(path): (base, "\n".join(new_lines))}


def _code_after(text, col):
    rest = text[col:].strip()
    return bool(rest) and not rest.startswith("#")


# -- extract variable -------------------------------------------------------


def _parse_until(spec):
    m = re.match(r"^(\d+):(\d+)$", spec or "")
    if not m:
        raise RefactorError("--until must be <line>:<col>")
    return int(m.group(1)), int(m.group(2))


def _check_range(lines, l, c):
    if l < 1 or l > len(lines) or c < 0 or c > len(lines[l - 1]):
        raise RefactorError("position out of range")


def _trim_selection(lines, l1, c1, l2, c2):
    def at(l, c):
        return lines[l - 1][c] if c < len(lines[l - 1]) else "\n"
    while (l1, c1) < (l2, c2) and at(l1, c1).isspace():
        if c1 >= len(lines[l1 - 1]):
            l1, c1 = l1 + 1, 0
        else:
            c1 += 1
    while (l1, c1) < (l2, c2):
        if c2 == 0:
            l2, c2 = l2 - 1, len(lines[l2 - 2])
        elif lines[l2 - 1][c2 - 1].isspace():
            c2 -= 1
        else:
            break
    return l1, c1, l2, c2


def _selected_text(lines, l1, c1, l2, c2):
    if l1 == l2:
        return lines[l1 - 1][c1:c2]
    return "\n".join([lines[l1 - 1][c1:]] + lines[l1:l2 - 1] + [lines[l2 - 1][:c2]])


def extract_variable_cmd(path, source, l1, c1, l2, c2, name):
    lines = source.split("\n")
    tree = ast.parse(source)
    sel = _trim_selection(lines, l1, c1, l2, c2)
    candidates = [sel]
    txt = _selected_text(lines, *sel)
    if txt.startswith("(") and txt.endswith(")"):
        a, b, c, d = sel
        inner = _trim_selection(lines, a, b + 1, c, d - 1) if (a, b + 1) < (c, d - 1) else None
        if inner:
            candidates.append(inner)
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node
    expr = None
    for cand in candidates:
        for node in ast.walk(tree):
            if (isinstance(node, ast.expr) and not isinstance(node, (ast.Starred, ast.Slice))
                    and not isinstance(getattr(node, "ctx", None), (ast.Store, ast.Del))
                    and node_span(node, lines) == cand):
                p = parents.get(id(node))
                if isinstance(p, ast.comprehension) and p.target is node:
                    continue
                expr = node
                break
        if expr is not None:
            sel = candidates[0]
            break
    if expr is None:
        raise RefactorError("selection is not a complete expression")
    # Innermost statement containing the expression.
    stmt = None
    p = parents.get(id(expr))
    while p is not None:
        if isinstance(p, ast.stmt):
            stmt = p
            break
        p = parents.get(id(p))
    if stmt is None:
        raise RefactorError("selection is not a complete expression")
    q = parents.get(id(expr))
    while q is not None and q is not stmt:
        if isinstance(q, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            raise RefactorError("cannot extract an expression from a lambda or comprehension")
        q = parents.get(id(q))
    head = lines[stmt.lineno - 1]
    if head.lstrip().startswith("elif"):
        raise RefactorError("cannot extract from an elif condition")
    text = _selected_text(lines, *sel)
    indent = _indent_of(head)
    a, b, c, d = sel
    new_lines = list(lines)
    if a == c:
        new_lines[a - 1] = lines[a - 1][:b] + name + lines[a - 1][d:]
    else:
        new_lines[a - 1:c] = [lines[a - 1][:b] + name + lines[c - 1][d:]]
    new_lines.insert(stmt.lineno - 1, indent + name + " = " + text)
    return {os.path.abspath(path): (source, "\n".join(new_lines))}


# -- extract function -------------------------------------------------------


_NESTED_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
                  ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _scope_nodes(root):
    """Nodes evaluated in the scope of `root` (not descending into nested scopes)."""
    todo = list(ast.iter_child_nodes(root))
    while todo:
        n = todo.pop()
        yield n
        if isinstance(n, _NESTED_SCOPES):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                todo.extend(n.decorator_list)
            continue
        todo.extend(ast.iter_child_nodes(n))


def _bound_names(root, in_selection, variables_only=False):
    """{name} bound in scope `root` outside the selection."""
    out = set()
    if isinstance(root, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        for p in func_params(root):
            out.add(p.arg)
    for n in _scope_nodes(root):
        if in_selection(n):
            continue
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            out.add(n.id)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            out.add(n.name)
        elif variables_only:
            continue
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(n.name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for al in n.names:
                if al.name != "*":
                    out.add(al.asname or al.name.split(".")[0])
    return out


def _stored(stmt):
    out = []
    nodes = [stmt] + list(_scope_nodes(stmt))
    for n in nodes:
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            out.append((n.lineno, n.col_offset, n.id))
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n is not stmt or (
                n is stmt and isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))):
            out.append((n.lineno, n.col_offset, n.name))
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for al in n.names:
                if al.name != "*":
                    out.append((n.lineno, n.col_offset, al.asname or al.name.split(".")[0]))
        elif isinstance(n, ast.ExceptHandler) and n.name:
            out.append((n.lineno, n.col_offset, n.name))
    return [x[2] for x in sorted(out)]


def _loads(node):
    out = [n for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)]
    out.sort(key=lambda n: (n.lineno, n.col_offset))
    return [n.id for n in out]


def extract_function_cmd(path, source, l1, c1, l2, c2, name):
    lines = source.split("\n")
    tree = ast.parse(source)
    l1, c1, l2, c2 = _trim_selection(lines, l1, c1, l2, c2)
    best = None
    for lst in _stmt_lists(tree):
        i = next((k for k, s in enumerate(lst) if s.lineno == l1), None)
        if i is None:
            continue
        first = lst[i]
        if hasattr(first, "decorator_list") and first.decorator_list:
            continue
        j = next((k for k in range(i, len(lst)) if lst[k].end_lineno == l2), None)
        if j is None:
            continue
        fl, fc, _, _ = node_span(first, lines)
        _, _, ll, lc = node_span(lst[j], lines)
        if c1 > fc or lines[l1 - 1][:fc].strip() or c2 < lc or _code_after(lines[l2 - 1], lc):
            continue
        if best is None or fc < best[3]:
            best = (lst, i, j, fc)
    if best is None:
        raise RefactorError("selection must span one or more complete statements")
    lst, i, j, _ = best
    sel_stmts = lst[i:j + 1]
    # Decorated statements start at their first decorator.
    for k, s in enumerate(sel_stmts):
        decs = getattr(s, "decorator_list", None)
        if k == 0 and decs:
            raise RefactorError("selection must span one or more complete statements")
    for s in sel_stmts:
        for n in [s] + list(_scope_nodes(s)):
            if isinstance(n, (ast.Return, ast.Yield, ast.YieldFrom)):
                raise RefactorError("cannot extract code containing return/yield")

    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node
    chain = []  # enclosing def/class nodes, innermost first
    p = parents.get(id(sel_stmts[0]))
    while p is not None:
        if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            chain.append(p)
        p = parents.get(id(p))
    funcs = [n for n in chain if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]

    def in_selection(n):
        ln = getattr(n, "lineno", None)
        return ln is not None and l1 <= ln <= l2

    if funcs:
        outside = set()
        for fn in funcs:
            outside |= _bound_names(fn, in_selection)
        scope_root = funcs[0]
    else:
        outside = _bound_names(tree, in_selection, variables_only=True)
        scope_root = tree

    params, assigned, stores = [], set(), []
    for s in sel_stmts:
        for nm in _loads(s):
            if nm not in assigned and nm in outside and nm not in params:
                params.append(nm)
        for nm in _stored(s):
            assigned.add(nm)
            if nm not in stores:
                stores.append(nm)
    after = set()
    for n in ast.walk(scope_root):
        if (isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
                and (n.lineno > l2)):
            after.add(n.id)
    if funcs:
        fn = funcs[0]
        if fn.end_lineno is not None:
            after = {nm for nm in after}
    rets = [nm for nm in stores if nm in after]

    sel_indent = _indent_of(lines[l1 - 1])
    if chain:
        top = chain[-1]
        start = min([top.lineno] + [d.lineno for d in top.decorator_list])
        ins = start - 1
        base = _indent_of(lines[start - 1])
    else:
        ins = l1 - 1
        base = sel_indent
    body = []
    for ln in lines[l1 - 1:l2]:
        if not ln.strip():
            body.append("")
        elif ln.startswith(sel_indent):
            body.append(base + "    " + ln[len(sel_indent):])
        else:
            body.append(base + "    " + ln.lstrip())
    func = [base + "def %s(%s):" % (name, ", ".join(params))] + body
    if rets:
        func.append(base + "    return " + ", ".join(rets))
    func += [""] * (2 if not base else 1)
    call = "%s(%s)" % (name, ", ".join(params))
    if rets:
        call = ", ".join(rets) + " = " + call
    call = sel_indent + call
    new_lines = lines[:ins] + func + lines[ins:l1 - 1] + [call] + lines[l2:]
    return {os.path.abspath(path): (source, "\n".join(new_lines))}


# -- errors -----------------------------------------------------------------


def syntax_errors(path, source):
    lines = source.split("\n")
    work = list(lines)
    errs, touched = [], set()
    for _ in range(100):
        try:
            compile("\n".join(work), path, "exec", dont_inherit=True)
            break
        except (SyntaxError, ValueError) as e:
            ln = getattr(e, "lineno", None) or 1
            ln = min(max(ln, 1), len(lines))
            text = lines[ln - 1]
            off = getattr(e, "offset", None) or 1
            colm = min(max(off - 1, 0), len(text))
            el = getattr(e, "end_lineno", None)
            eo = getattr(e, "end_offset", None)
            if el and eo and el >= 1 and el <= len(lines):
                ecol = min(max(eo - 1, 0), len(lines[el - 1]))
                if (el, ecol) < (ln, colm):
                    el, ecol = ln, colm
            else:
                el, ecol = ln, min(colm + 1, len(text)) if colm < len(text) else colm
            msg = getattr(e, "msg", None) or str(e) or "invalid syntax"
            idx = ln - 1
            if (errs and (ln, colm) <= (errs[-1]["line"], errs[-1]["column"])) or idx in touched:
                # No progress: neutralise an earlier line (e.g. an unclosed bracket).
                idx = next((k for k in range(min(ln - 1, len(work)) - 1, -1, -1)
                            if k not in touched and work[k].strip()), None)
                if idx is None:
                    break
            else:
                errs.append({"line": ln, "column": colm, "until_line": el,
                             "until_column": ecol, "message": msg})
            touched.add(idx)
            stripped = work[idx].strip()
            ind = _indent_of(work[idx])
            work[idx] = ind + ("if 1:" if stripped.endswith(":") else "pass")
    errs.sort(key=lambda e: (e["line"], e["column"]))
    return errs


REFACTOR_CMDS = ("rename", "inline", "extract-variable", "extract-function", "errors")


def refactor_main(argv):
    global ROOT
    args, opts, diff = [], {}, False
    valued = ("--project", "--new-name", "--until", "--name")
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--diff":
            diff = True
        elif a in valued:
            if i + 1 >= len(argv):
                fail(USAGE)
            opts[a] = argv[i + 1]
            i += 1
        elif a.startswith("--") and "=" in a and a.split("=", 1)[0] in valued:
            k, v = a.split("=", 1)
            opts[k] = v
        elif a.startswith("--") and len(a) > 2:
            fail(USAGE)
        else:
            args.append(a)
        i += 1
    cmd = args[0]
    allowed = {
        "rename": {"--project", "--new-name"},
        "inline": {"--project"},
        "extract-variable": {"--project", "--until", "--name"},
        "extract-function": {"--project", "--until", "--name"},
        "errors": {"--project"},
    }[cmd]
    if set(opts) - allowed or (diff and cmd == "errors"):
        fail(USAGE)
    project = opts.get("--project")
    if project is not None and not os.path.isdir(project):
        fail("not a directory: %s" % project)
    script_dir = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if p not in ("", ".", script_dir)]

    if cmd == "errors":
        if len(args) != 2:
            fail(USAGE)
        source = read_source(args[1])
        return emit("errors", syntax_errors(args[1], source))

    if len(args) != 4:
        fail(USAGE)
    if cmd == "rename":
        if "--new-name" not in opts:
            fail("--new-name is required")
        if not valid_identifier(opts["--new-name"]):
            fail("invalid identifier: %r" % opts["--new-name"])
    if cmd.startswith("extract"):
        if "--until" not in opts or "--name" not in opts:
            fail("--until and --name are required")
        if not valid_identifier(opts["--name"]):
            fail("invalid identifier: %r" % opts["--name"])
    path = args[1]
    source = read_source(path)
    ROOT = os.path.abspath(project) if project is not None else os.path.dirname(os.path.abspath(path))
    try:
        line, col = int(args[2]), int(args[3])
    except ValueError:
        fail("line and column must be integers")
    lines = source.split("\n")
    try:
        _check_range(lines, line, col)
        if cmd == "rename":
            changed, renames = rename_cmd(path, source, line, col, opts["--new-name"])
        elif cmd == "inline":
            changed, renames = inline_cmd(path, source, line, col), {}
        else:
            l2, c2 = _parse_until(opts["--until"])
            _check_range(lines, l2, c2)
            if (l2, c2) <= (line, col):
                raise RefactorError("selection is empty")
            try:
                ast.parse(source)
            except (SyntaxError, ValueError):
                raise RefactorError("file has syntax errors")
            fn = extract_variable_cmd if cmd == "extract-variable" else extract_function_cmd
            changed, renames = fn(path, source, line, col, l2, c2, opts["--name"]), {}
    except NotOnName:
        fail("cursor is not on a name")
    except RefactorError as e:
        fail(str(e))
    except RecursionError:
        fail("recursion limit reached while analysing the project")
    changed = {p: v for p, v in changed.items() if v[0] != v[1]}
    return refactor_output(changed, renames, diff)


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
         "sith.py context <file> <line> <col> [--project <dir>] | "
         "sith.py env list | sith.py env find-virtualenvs [--path <dir>] | "
         "sith.py env info [<executable>] | "
         "sith.py project init [<dir>] [--environment <exe>] [--sys-path <p,...>] "
         "[--added-sys-path <p,...>]; analysis commands also accept "
         "[--interpreter [--namespaces <file>]] and all commands [--setting key=value]")

POSITIONAL_CMDS = ("complete", "infer", "goto", "signatures", "references")


def fail(msg):
    sys.stderr.write("error: %s\n" % msg)
    sys.exit(1)


def emit(key, value):
    sys.stdout.write(json.dumps({key: value}, separators=(",", ":")) + "\n")
    return 0


def read_source(path):
    if not os.path.isfile(path):
        fail("not a regular file: %s" % path)
    try:
        with open(path, "rb") as f:
            source = f.read().decode("utf-8")
    except UnicodeDecodeError:
        fail("file is not valid UTF-8: %s" % path)
    except OSError as e:
        fail("cannot read %s: %s" % (path, e))
    return source.replace("\r\n", "\n").replace("\r", "\n")


INTERP_CMDS = ("complete", "infer", "goto", "signatures")


def main(argv):
    global NAMESPACES
    # Global options: --setting key=value, --interpreter, --namespaces <file>.
    rest, interp, ns_file = [], False, None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--setting" or a.startswith("--setting="):
            if a == "--setting":
                if i + 1 >= len(argv):
                    fail("--setting requires key=value")
                val = argv[i + 1]
                i += 1
            else:
                val = a[len("--setting="):]
            try:
                k, v = parse_setting(val)
            except ValueError as e:
                fail(str(e))
            CLI_SETTINGS[k] = v
        elif a == "--interpreter":
            interp = True
        elif a == "--namespaces" or a.startswith("--namespaces="):
            if a == "--namespaces":
                if i + 1 >= len(argv):
                    fail("--namespaces requires a file")
                ns_file = argv[i + 1]
                i += 1
            else:
                ns_file = a[len("--namespaces="):]
        else:
            rest.append(a)
        i += 1
    cmd = rest[0] if rest else None
    if (interp or ns_file is not None) and cmd not in INTERP_CMDS:
        fail("--interpreter/--namespaces are only valid for: " + ", ".join(INTERP_CMDS))
    if ns_file is not None:
        if not interp:
            fail("--namespaces requires --interpreter")
        NAMESPACES = load_namespaces(ns_file)
    if cmd in REFACTOR_CMDS:
        return refactor_main(rest)
    if cmd == "env":
        return env_main(rest[1:])
    if cmd == "project":
        return project_main(rest[1:])
    return analysis_main(rest)


def load_namespaces(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except OSError as e:
        fail("cannot read namespaces file %s: %s" % (path, e))
    except ValueError as e:
        fail("invalid namespaces JSON in %s: %s" % (path, e))
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or not all(isinstance(d, dict) for d in data):
        fail("namespaces file must be a JSON array of objects")
    return data


# ---------------------------------------------------------------------------
# context
# ---------------------------------------------------------------------------


def _blank_between(lines, start, end):
    """True if lines start..end (1-based, inclusive) are blank/comment-only."""
    for k in range(start, end + 1):
        if k - 1 >= len(lines):
            break
        t = lines[k - 1].strip()
        if t and not t.startswith("#"):
            return False
    return True


def _scope_contains(node, lines, line, col):
    body = getattr(node, "body", None) or []
    if not body:
        return False
    first = body[0]
    if (line, col) < (first.lineno, first.col_offset):
        # Between header colon and first body statement (e.g. blank lines).
        hdr_end = node.lineno
        if line <= hdr_end:
            return False
        return col > node.col_offset or _blank_between(lines, line, line)
    end = getattr(node, "end_lineno", None) or node.lineno
    end_col = getattr(node, "end_col_offset", None)
    if line < end or (line == end and (end_col is None or col <= end_col)):
        return True
    # Indented continuation of the block after its last statement.
    if line > end and col > node.col_offset and _blank_between(lines, end + 1, line - 1):
        cur = lines[line - 1] if line - 1 < len(lines) else ""
        indent = len(cur) - len(cur.lstrip())
        if not cur.strip() or indent > node.col_offset:
            return True
    return False


def context_cmd(source, line, col):
    tree = tolerant_parse(source)
    lines = source.split("\n")
    out = []
    nodes = tree.body
    while True:
        found = None
        for st in _iter_scope_nodes(nodes):
            if _scope_contains(st, lines, line, col):
                found = st
        if found is None:
            break
        out.append({"name": found.name,
                    "type": "class" if isinstance(found, ast.ClassDef) else "function",
                    "line": found.lineno, "column": found.col_offset})
        nodes = found.body
    return out


def _iter_scope_nodes(stmts):
    """Class/function definitions directly in `stmts`, looking through compound statements."""
    for st in stmts:
        if isinstance(st, SCOPE_TYPES):
            yield st
        elif isinstance(st, ast.stmt):
            for field in ("body", "orelse", "finalbody", "handlers", "cases"):
                sub = getattr(st, field, None)
                if isinstance(sub, list):
                    yield from _iter_scope_nodes(
                        [x for s2 in sub for x in ([s2] if isinstance(s2, ast.stmt) else
                                                   getattr(s2, "body", []))])


# ---------------------------------------------------------------------------
# env
# ---------------------------------------------------------------------------

_PROBE = ("import sys, json, platform; print(json.dumps({'version': platform.python_version(), "
          "'prefix': sys.prefix, 'base_prefix': getattr(sys, 'base_prefix', sys.prefix), "
          "'real_prefix': getattr(sys, 'real_prefix', None), 'sys_path': sys.path}))")


def probe_python(exe):
    """Run `exe` and return its environment information, or None."""
    import subprocess
    if not exe or not os.path.isfile(exe) or not os.access(exe, os.X_OK):
        return None
    try:
        res = subprocess.run([exe, "-c", _PROBE], capture_output=True, text=True, timeout=20,
                             stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if res.returncode != 0:
        return None
    try:
        data = json.loads(res.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("version"), str):
        return None
    venv = data["prefix"] != data["base_prefix"] or bool(data.get("real_prefix"))
    if not venv:
        d = os.path.dirname(os.path.dirname(os.path.abspath(exe)))
        venv = os.path.isfile(os.path.join(d, "pyvenv.cfg"))
    return {"executable": os.path.abspath(exe), "version": data["version"],
            "is_virtualenv": bool(venv), "prefix": data["prefix"],
            "sys_path": [p for p in data.get("sys_path", []) if isinstance(p, str) and p]}


def _env_entry(info):
    return {"executable": info["executable"], "version": info["version"],
            "is_virtualenv": info["is_virtualenv"]}


def _version_key(v):
    return tuple(int(p) if p.isdigit() else 0 for p in v.split("."))


def sort_envs(envs):
    return sorted(envs, key=lambda e: (tuple(-x for x in _version_key(e["version"])),
                                       e["executable"]))


def _python_candidates():
    names = re.compile(r"^python(\d+(\.\d+)?)?(\.exe)?$")
    out = []
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d or not os.path.isdir(d):
            continue
        try:
            entries = sorted(os.listdir(d))
        except OSError:
            continue
        for e in entries:
            if names.match(e):
                out.append(os.path.join(os.path.abspath(d), e))
    if sys.executable:
        out.append(os.path.abspath(sys.executable))
    return out


def _collect(cands, dedup_resolved=True):
    seen, envs = set(), []
    for exe in cands:
        if not os.path.isfile(exe):
            continue
        key = os.path.realpath(exe) if dedup_resolved else os.path.abspath(exe)
        if key in seen:
            continue
        info = probe_python(exe)
        if info is None:
            continue
        seen.add(key)
        envs.append(_env_entry(info))
    return envs


def _venv_python(d):
    for rel in (("bin", "python"), ("bin", "python3"), ("Scripts", "python.exe")):
        p = os.path.join(d, *rel)
        if os.path.isfile(p):
            return p
    return None


def find_virtualenvs(path, project):
    dirs = []
    if path is not None:
        try:
            for e in sorted(os.listdir(path)):
                full = os.path.join(path, e)
                if os.path.isdir(full):
                    dirs.append(full)
        except OSError:
            pass
    home = os.path.expanduser("~/.virtualenvs")
    if os.path.isdir(home):
        try:
            for e in sorted(os.listdir(home)):
                full = os.path.join(home, e)
                if os.path.isdir(full):
                    dirs.append(full)
        except OSError:
            pass
    roots = [os.getcwd()]
    if project is not None:
        roots.append(project)
    for r in roots:
        for n in (".venv", "venv"):
            dirs.append(os.path.join(r, n))
    seen, envs = set(), []
    for d in dirs:
        exe = _venv_python(os.path.abspath(d))
        if exe is None:
            continue
        key = os.path.realpath(os.path.dirname(os.path.dirname(exe)))
        if key in seen:
            continue
        info = probe_python(exe)
        if info is None or not info["is_virtualenv"]:
            continue
        seen.add(key)
        envs.append(_env_entry(info))
    return sort_envs(envs)


def _resolve_exe(name):
    import shutil
    if os.sep in name or (os.altsep and os.altsep in name):
        return os.path.abspath(name)
    found = shutil.which(name)
    return os.path.abspath(found) if found else None


def env_main(argv):
    if not argv:
        fail(USAGE)
    sub, rest = argv[0], argv[1:]
    opts, args = {}, []
    i = 0
    while i < len(rest):
        a = rest[i]
        if a in ("--path", "--project"):
            if i + 1 >= len(rest):
                fail(USAGE)
            opts[a] = rest[i + 1]
            i += 1
        elif a.startswith("--path=") or a.startswith("--project="):
            k, v = a.split("=", 1)
            opts[k] = v
        elif a.startswith("--") and len(a) > 2:
            fail(USAGE)
        else:
            args.append(a)
        i += 1
    project = opts.get("--project")
    if project is not None and not os.path.isdir(project):
        fail("not a directory: %s" % project)
    if sub == "list":
        if args or "--path" in opts:
            fail(USAGE)
        return emit("environments", sort_envs(_collect(_python_candidates())))
    if sub == "find-virtualenvs":
        if args:
            fail(USAGE)
        path = opts.get("--path")
        if path is not None and not os.path.isdir(path):
            fail("not a directory: %s" % path)
        return emit("environments", find_virtualenvs(path, project))
    if sub == "info":
        if len(args) > 1 or "--path" in opts:
            fail(USAGE)
        if args:
            exe = _resolve_exe(args[0])
        else:
            root = project if project is not None else os.getcwd()
            env_path = load_project_config(root).get("environment_path") or ""
            exe = _resolve_exe(env_path) if env_path else _resolve_exe("python3")
            if exe is None and not env_path:
                exe = os.path.abspath(sys.executable)
        if exe is None or not os.path.isfile(exe):
            fail("python executable not found: %s" % (args[0] if args else "python3"))
        info = probe_python(exe)
        if info is None:
            fail("not a valid python executable: %s" % exe)
        sys.stdout.write(json.dumps(info, separators=(",", ":")) + "\n")
        return 0
    fail(USAGE)


# ---------------------------------------------------------------------------
# project
# ---------------------------------------------------------------------------


def _split_paths(v):
    return [p for p in (x.strip() for x in v.split(",")) if p]


def project_main(argv):
    if not argv or argv[0] != "init":
        fail(USAGE)
    rest = argv[1:]
    valued = ("--environment", "--sys-path", "--added-sys-path")
    opts, args = {}, []
    i = 0
    while i < len(rest):
        a = rest[i]
        if a in valued:
            if i + 1 >= len(rest):
                fail(USAGE)
            opts[a] = rest[i + 1]
            i += 1
        elif a.startswith("--") and "=" in a and a.split("=", 1)[0] in valued:
            k, v = a.split("=", 1)
            opts[k] = v
        elif a.startswith("--") and len(a) > 2:
            fail(USAGE)
        else:
            args.append(a)
        i += 1
    if len(args) > 1:
        fail(USAGE)
    root = args[0] if args else os.getcwd()
    if not os.path.isdir(root):
        fail("not a directory: %s" % root)
    root = os.path.abspath(root)
    path = config_path(root)
    cfg = {}
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg = data
        except (OSError, ValueError):
            cfg = {}
    for k, v in PROJECT_DEFAULTS.items():
        cfg.setdefault(k, list(v) if isinstance(v, list) else v)
    if "--environment" in opts:
        cfg["environment_path"] = opts["--environment"]
    if "--sys-path" in opts:
        cfg["sys_path"] = _split_paths(opts["--sys-path"])
    if "--added-sys-path" in opts:
        cfg["added_sys_path"] = _split_paths(opts["--added-sys-path"])
    if "smart_sys_path" in CLI_SETTINGS:
        cfg["smart_sys_path"] = CLI_SETTINGS["smart_sys_path"]
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")
    except OSError as e:
        fail("cannot write %s: %s" % (path, e))
    return emit("project", dict(cfg, path=path))


def analysis_main(argv):
    global ROOT
    args, flags, project, scope_mode = [], set(), None, None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--fuzzy", "--follow-imports", "--all-scopes"):
            flags.add(a)
        elif a in ("--project", "--scope"):
            if i + 1 >= len(argv):
                fail(USAGE)
            if a == "--project":
                project = argv[i + 1]
            else:
                scope_mode = argv[i + 1]
            i += 1
        elif a.startswith("--project="):
            project = a[len("--project="):]
        elif a.startswith("--scope="):
            scope_mode = a[len("--scope="):]
        elif a.startswith("--") and len(a) > 2:
            fail(USAGE)
        else:
            args.append(a)
        i += 1
    if not args:
        fail(USAGE)
    cmd = args[0]
    allowed = {"complete": {"--fuzzy"}, "goto": {"--follow-imports"}, "names": {"--all-scopes"}}
    if cmd in POSITIONAL_CMDS:
        if len(args) != 4:
            fail(USAGE)
    elif cmd in ("search", "names"):
        if len(args) != 2:
            fail(USAGE)
    elif cmd == "context":
        if len(args) != 4:
            fail(USAGE)
    else:
        fail(USAGE)
    if flags - allowed.get(cmd, set()):
        fail(USAGE)
    if scope_mode is not None and (cmd != "references" or scope_mode not in ("file", "project")):
        fail(USAGE)
    if project is not None and not os.path.isdir(project):
        fail("not a directory: %s" % project)
    # Avoid local files shadowing stdlib modules when importing.
    script_dir = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if p not in ("", ".", script_dir)]

    if cmd == "search":
        ROOT = os.path.abspath(project) if project is not None else os.getcwd()
        try:
            res = search_cmd(args[1])
        except RecursionError:
            res = []
        return emit("definitions", res)

    path = args[1]
    source = read_source(path)
    ROOT = os.path.abspath(project) if project is not None else os.path.dirname(os.path.abspath(path))
    if cmd == "names":
        try:
            res = names_cmd(path, "--all-scopes" in flags)
        except RecursionError:
            res = []
        return emit("definitions", res)

    try:
        line, col = int(args[2]), int(args[3])
    except ValueError:
        fail("line and column must be integers")
    lines = source.split("\n")
    if line < 1 or line > len(lines):
        fail("line out of range")
    if col < 0 or col > len(lines[line - 1]):
        fail("column out of range")
    if cmd == "context":
        return emit("context", context_cmd(source, line, col))
    if cmd == "complete":
        try:
            comps = complete(path, source, line, col, "--fuzzy" in flags)
        except RecursionError:
            comps = []
        return emit("completions", comps)
    if cmd == "signatures":
        try:
            sigs = signatures(path, source, line, col)
        except RecursionError:
            sigs = []
        return emit("signatures", sigs)
    if cmd == "references":
        try:
            refs = references(path, source, line, col, scope_mode or "file")
        except NotOnName:
            fail("cursor is not on a name")
        except RecursionError:
            refs = []
        return emit("references", refs)
    try:
        defs = navigate(cmd, path, source, line, col, "--follow-imports" in flags)
    except NotOnName:
        fail("cursor is not on a name")
    except RecursionError:
        defs = []
    return emit("definitions", defs)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
