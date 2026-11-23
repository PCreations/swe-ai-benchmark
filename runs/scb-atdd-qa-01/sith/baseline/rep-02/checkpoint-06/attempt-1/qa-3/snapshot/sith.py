#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool.

Usage:
    python sith.py complete <file> <line> <col> [--fuzzy] [--project <dir>]
    python sith.py infer <file> <line> <col> [--project <dir>]
    python sith.py goto <file> <line> <col> [--follow-imports] [--project <dir>]
    python sith.py signatures <file> <line> <col> [--project <dir>]
    python sith.py references <file> <line> <col> [--scope file|project] [--project <dir>]
    python sith.py search <query> [--project <dir>]
    python sith.py names <file> [--all-scopes] [--project <dir>]
    python sith.py context <file> <line> <col> [--project <dir>]
    python sith.py env list | env find-virtualenvs [--path <dir>] | env info [<exe>]
    python sith.py project init [<dir>] [--environment <exe>] [--sys-path ...]
                                [--added-sys-path ...]

Analysis commands accept --interpreter [--namespaces <file>]; every command
accepts --setting key=value.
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
import re as _re
import types

# Keep the tool's own directory from shadowing modules during dynamic imports.
_SELF_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path[:] = [p for p in sys.path
               if p not in ("", ".") and os.path.abspath(p) != _SELF_DIR]

# Global runtime settings (overridden by project config and --setting flags).
DEFAULT_SETTINGS = {"case_insensitive": True, "dynamic_params": True,
                    "smart_sys_path": True, "add_bracket": False}
SETTINGS = dict(DEFAULT_SETTINGS)
# Import-resolution configuration from .sith/project.json.
CONF = {"sys_path": [], "added_sys_path": [], "file": None, "root": None}
# Interpreter namespaces (list of dicts) or None when not in interpreter mode.
NAMESPACES = None

KEYWORDS = sorted(k for k in keyword.kwlist if not k.startswith("_"))
KEYWORD_SET = set(KEYWORDS)


STDLIB_NAMES = set(getattr(sys, "stdlib_module_names", ())) | set(sys.builtin_module_names)
STDLIB_NAMES -= {"__main__", "antigravity", "this"}
if not getattr(sys, "stdlib_module_names", None):  # pragma: no cover - old Pythons
    import pkgutil as _pkgutil
    STDLIB_NAMES |= {m.name for m in _pkgutil.iter_modules()}


class SithError(Exception):
    pass


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

class Val(object):
    kind = None

    def type_name(self):
        return ""


class PyVal(Val):
    """A real Python object obtained by introspection."""

    def __init__(self, obj):
        self.obj = obj
        try:
            if inspect.ismodule(obj):
                self.kind = "module"
            elif inspect.isclass(obj):
                self.kind = "class"
            elif callable(obj):
                self.kind = "function"
            else:
                self.kind = "instance"
        except Exception:
            self.kind = "instance"

    def type_name(self):
        if self.kind == "class":
            return getattr(self.obj, "__name__", "")
        return type(self.obj).__name__


class UnknownModule(Val):
    kind = "module"

    def __init__(self, name):
        self.name = name


class AstModule(Val):
    kind = "module"

    def __init__(self, ctx):
        self.ctx = ctx


class AstClass(Val):
    kind = "class"

    def __init__(self, node, scope):
        self.node = node
        self.scope = scope  # defining scope

    def type_name(self):
        return self.node.name


class AstFunc(Val):
    kind = "function"

    def __init__(self, node, scope):
        self.node = node
        self.scope = scope


class Instance(Val):
    kind = "instance"

    def __init__(self, cls):
        self.cls = cls  # AstClass or PyVal(class)

    def type_name(self):
        return self.cls.type_name()


def py_instance(tp):
    return Instance(PyVal(tp))


def same_type(a, b):
    if not isinstance(a, Instance) or not isinstance(b, Instance):
        return False
    ca, cb = a.cls, b.cls
    if isinstance(ca, PyVal) and isinstance(cb, PyVal):
        return ca.obj is cb.obj
    if isinstance(ca, AstClass) and isinstance(cb, AstClass):
        return ca.node is cb.node
    return False


# ---------------------------------------------------------------------------
# Scopes and bindings
# ---------------------------------------------------------------------------

class Binding(object):
    __slots__ = ("name", "line", "kind", "data", "scope", "node", "stmt", "owner")

    def __init__(self, name, line, kind, data, scope, node=None, stmt=None, owner=None):
        self.name = name
        self.line = line
        self.kind = kind
        self.data = data
        self.scope = scope
        self.node = node
        self.stmt = stmt
        self.owner = owner if owner is not None else scope


FUNC_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)


class Scope(object):
    def __init__(self, an, node, parent, ctx):
        self.an = an
        self.node = node
        self.parent = parent
        self.ctx = ctx
        self._bindings = None
        self._index = None
        self._by_stmt = {}
        self._cur = None
        self._decl = None
        if isinstance(node, ast.ClassDef):
            self.kind = "class"
        elif isinstance(node, FUNC_TYPES) or isinstance(node, ast.Lambda):
            self.kind = "function"
        else:
            self.kind = "module"

    def bindings(self):
        if self._bindings is None:
            self._bindings = []
            self._index = {}
            try:
                self._collect_all()
            except RecursionError:
                pass
            for b in self._bindings:
                self._index.setdefault(b.name, []).append(b)
        return self._bindings

    def find(self, name, line=None):
        self.bindings()
        res = None
        for b in self._index.get(name, ()):
            if line is None or b.line <= line:
                res = b
        return res

    def add(self, name, line, kind, data, node=None):
        if self._decl and name in self._decl and kind != "param":
            return
        b = Binding(name, line, kind, data, self, node, self._cur)
        self._bindings.append(b)
        self._by_stmt.setdefault(id(self._cur), []).append(b)

    def _collect_all(self):
        node = self.node
        self._decl = set()
        if self.kind == "function" and not isinstance(node, ast.Lambda):
            for st in node.body:
                for sub in _walk_no_scopes(st):
                    if isinstance(sub, (ast.Global, ast.Nonlocal)):
                        self._decl.update(sub.names)
        if self.kind == "function":
            self._collect_params(node)
            if isinstance(node, ast.Lambda):
                return
        self._collect(getattr(node, "body", []))

    def _collect_params(self, node):
        a = node.args
        posonly = list(getattr(a, "posonlyargs", []))
        positional = posonly + list(a.args)
        defaults = [None] * (len(positional) - len(a.defaults)) + list(a.defaults)
        for i, arg in enumerate(positional):
            self.add(arg.arg, 0, "param", (node, arg, i, "arg", defaults[i]), arg)
        if a.vararg:
            self.add(a.vararg.arg, 0, "param", (node, a.vararg, -1, "vararg", None), a.vararg)
        for arg, d in zip(a.kwonlyargs, a.kw_defaults):
            self.add(arg.arg, 0, "param", (node, arg, -1, "kwonly", d), arg)
        if a.kwarg:
            self.add(a.kwarg.arg, 0, "param", (node, a.kwarg, -1, "kwarg", None), a.kwarg)

    def _add_target(self, target, line, kind, value, path=()):
        if isinstance(target, ast.Name):
            self.add(target.id, line, kind, (value, path), target)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for i, elt in enumerate(target.elts):
                if isinstance(elt, ast.Starred):
                    self._add_target(elt.value, line, "statement", None)
                else:
                    self._add_target(elt, line, kind, value, path + (i,))
        elif isinstance(target, ast.Starred):
            self._add_target(target.value, line, "statement", None)

    def _walrus(self, node):
        for sub in _walk_no_scopes(node):
            if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                self.add(sub.target.id, sub.lineno, "assign", (sub.value, ()), sub.target)

    def _collect(self, stmts):
        for s in stmts:
            self._cur = s
            line = s.lineno
            if isinstance(s, FUNC_TYPES):
                self.add(s.name, line, "def", s, s)
            elif isinstance(s, ast.ClassDef):
                self.add(s.name, line, "class", s, s)
            elif isinstance(s, ast.Import):
                for alias in s.names:
                    name = alias.asname or alias.name.split(".")[0]
                    self.add(name, line, "import", alias, alias)
            elif isinstance(s, ast.ImportFrom):
                for alias in s.names:
                    if alias.name == "*":
                        mod = self.an.resolve_module(s.module or "", s.level, self.ctx)
                        if mod is not None:
                            for n in self.an.star_names(mod):
                                self.add(n, line, "star", (mod, n))
                    else:
                        self.add(alias.asname or alias.name, line, "importfrom", (s, alias), alias)
            elif isinstance(s, ast.Assign):
                self._walrus(s.value)
                for t in s.targets:
                    self._add_target(t, line, "assign", s.value)
            elif isinstance(s, ast.AnnAssign):
                if s.value is not None:
                    self._walrus(s.value)
                if isinstance(s.target, ast.Name):
                    self.add(s.target.id, line, "annassign", (s.annotation, s.value), s.target)
            elif isinstance(s, ast.AugAssign):
                if isinstance(s.target, ast.Name) and self.find(s.target.id) is None:
                    self.add(s.target.id, line, "statement", None, s.target)
            elif isinstance(s, (ast.For, ast.AsyncFor)):
                self._walrus(s.iter)
                self._add_target(s.target, line, "for", s.iter)
                self._collect(s.body)
                self._collect(s.orelse)
            elif isinstance(s, (ast.While, ast.If)):
                self._walrus(s.test)
                self._collect(s.body)
                self._collect(s.orelse)
            elif isinstance(s, (ast.With, ast.AsyncWith)):
                for item in s.items:
                    self._walrus(item.context_expr)
                    if item.optional_vars is not None:
                        self._add_target(item.optional_vars, line, "statement",
                                         ("__with__", item.context_expr))
                self._collect(s.body)
            elif isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
                self._collect(s.body)
                for h in s.handlers:
                    self._cur = h
                    if h.name:
                        self.add(h.name, h.lineno, "except", h.type, h)
                    self._collect(h.body)
                self._collect(s.orelse)
                self._collect(s.finalbody)
            elif type(s).__name__ == "Match":
                for case in s.cases:
                    self._cur = case
                    for sub in ast.walk(case.pattern):
                        n = getattr(sub, "name", None)
                        if isinstance(n, str):
                            self.add(n, case.pattern.lineno, "statement", None)
                    self._collect(case.body)
            elif isinstance(s, (ast.Global, ast.Nonlocal)):
                pass
            else:
                self._walrus(s)


def _walk_no_scopes(node):
    stack = [node]
    while stack:
        n = stack.pop()
        yield n
        for child in ast.iter_child_nodes(n):
            if isinstance(child, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef,
                                  ast.ClassDef, ast.ListComp, ast.SetComp,
                                  ast.DictComp, ast.GeneratorExp)):
                continue
            stack.append(child)


class ModuleCtx(object):
    def __init__(self, an, path, tree, root, pkg_dir=None, src=""):
        self.src = src
        self.lines = src.split("\n")
        self.path = path
        self.tree = tree
        self.root = root
        self.dir = os.path.dirname(path) if path else pkg_dir
        self.pkg_dir = pkg_dir  # set if this module is a package
        self.scope = Scope(an, tree, None, self) if tree is not None else None


# ---------------------------------------------------------------------------
# Robust parsing
# ---------------------------------------------------------------------------

def _indent_of(text):
    return text[:len(text) - len(text.lstrip())]


def _next_nonblank(work, idx):
    for j in range(idx + 1, len(work)):
        t = work[j]
        if t.strip() and not t.strip().startswith("#"):
            return j
    return None


def _replacement(work, idx, orig):
    text = work[idx]
    indent = _indent_of(text)
    nxt = _next_nonblank(work, idx)
    opens_block = nxt is not None and len(_indent_of(work[nxt])) > len(indent)
    if opens_block:
        stripped = orig.strip()
        import re
        m = re.match(r"(?:async\s+)?def\s+([A-Za-z_]\w*)", stripped)
        if m:
            return indent + "def %s():" % m.group(1)
        m = re.match(r"class\s+([A-Za-z_]\w*)", stripped)
        if m:
            return indent + "class %s:" % m.group(1)
        return indent + "if 1:"
    return indent + "pass"


def robust_parse(source, cursor_line=None):
    try:
        return ast.parse(source)
    except (SyntaxError, ValueError):
        pass
    orig = source.split("\n")
    work = list(orig)
    modified = set()
    if cursor_line is not None and 1 <= cursor_line <= len(work):
        idx = cursor_line - 1
        if work[idx].strip():
            work[idx] = _replacement(work, idx, orig[idx])
            modified.add(idx)
    last_err = None
    for _ in range(3 * len(work) + 20):
        try:
            return ast.parse("\n".join(work))
        except (SyntaxError, ValueError) as e:
            ln = getattr(e, "lineno", None) or len(work)
            idx = min(max(ln - 1, 0), len(work) - 1)
            # move to a non-blank line
            while idx > 0 and not work[idx].strip():
                idx -= 1
            msg = str(getattr(e, "msg", ""))
            if "expected an indented block" in msg:
                # find the header line and append a body to it
                j = idx
                while j >= 0 and not work[j].rstrip().endswith(":"):
                    j -= 1
                if j >= 0 and (j, "body") not in modified:
                    work[j] = work[j].rstrip() + " pass"
                    modified.add((j, "body"))
                    continue
            if idx in modified or last_err == ln:
                # walk back to the nearest unmodified non-blank line
                j = idx - 1
                while j >= 0 and (j in modified or not work[j].strip()
                                  or work[j].strip().startswith("#")):
                    j -= 1
                if j < 0:
                    # give up on everything after idx
                    for k in range(idx, len(work)):
                        work[k] = ""
                    continue
                work[j] = _replacement(work, j, orig[j])
                modified.add(j)
            else:
                work[idx] = _replacement(work, idx, orig[idx])
                modified.add(idx)
            last_err = ln
    try:
        return ast.parse("")
    except Exception:
        return ast.Module(body=[], type_ignores=[])


# ---------------------------------------------------------------------------
# Analyzer
# ---------------------------------------------------------------------------

def _is_ident_char(c):
    return c == "_" or c.isalnum() or (ord(c) > 127 and ("a" + c).isidentifier())


INF = 10 ** 9


def _future_annotations(scope):
    """True if the module of `scope` uses `from __future__ import annotations`."""
    ctx = getattr(scope, "ctx", None)
    tree = getattr(ctx, "tree", None)
    if tree is None:
        return False
    cached = getattr(ctx, "_future_ann", None)
    if cached is None:
        cached = any(isinstance(n, ast.ImportFrom) and n.module == "__future__" and
                     any(a.name == "annotations" for a in n.names)
                     for n in getattr(tree, "body", []))
        ctx._future_ann = cached
    return cached
MAXV = 30


def _vkey(v):
    if isinstance(v, Instance):
        return ("i",) + _vkey(v.cls)
    if isinstance(v, PyVal):
        return ("p", id(v.obj))
    if isinstance(v, (AstClass, AstFunc)):
        return ("n", id(v.node))
    if isinstance(v, AstModule):
        return ("m", id(v.ctx))
    if isinstance(v, UnknownModule):
        return ("u", v.name)
    return ("x", id(v))


def uniq(vals):
    seen = set()
    out = []
    for v in vals:
        if v is None:
            continue
        k = _vkey(v)
        if k in seen:
            continue
        seen.add(k)
        out.append(v)
        if len(out) >= MAXV:
            break
    return out


def is_none_val(v):
    return isinstance(v, Instance) and isinstance(v.cls, PyVal) and v.cls.obj is type(None)


def _merge(*states):
    live = [s for s in states if s is not None]
    if not live:
        return None
    out = {}
    for st in live:
        for n, ents in st.items():
            cur = out.get(n, ())
            out[n] = cur + tuple(e for e in ents if e not in cur)
    for n in list(out):
        if "." in n and any(n not in st for st in live):
            if (None, ()) not in out[n]:
                out[n] = out[n] + ((None, ()),)
    return out


def _dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _assigned_paths(s):
    out = []
    targets = []
    if isinstance(s, ast.Assign):
        targets = list(s.targets)
    elif isinstance(s, (ast.AugAssign, ast.AnnAssign)):
        targets = [s.target]
    elif isinstance(s, (ast.For, ast.AsyncFor)):
        targets = [s.target]
    elif isinstance(s, (ast.With, ast.AsyncWith)):
        targets = [i.optional_vars for i in s.items if i.optional_vars is not None]
    while targets:
        t = targets.pop()
        if isinstance(t, (ast.Tuple, ast.List)):
            targets.extend(t.elts)
        elif isinstance(t, ast.Starred):
            targets.append(t.value)
        else:
            d = _dotted(t)
            if d:
                out.append(d)
    return out


def _has_fids(ents, fids):
    return any(id(x) in fids for _, f in ents or () for x in f)


def _strip_filters(state, fids, names=None):
    out = {}
    for n, ents in state.items():
        if names is not None and n not in names:
            out[n] = ents
            continue
        new = []
        for b, f in ents:
            e = (b, tuple(x for x in f if id(x) not in fids))
            if e not in new:
                new.append(e)
        if all(b is None and not f for b, f in new):
            continue
        out[n] = tuple(new)
    return out


def _decorator_names(node):
    names = set()
    for d in getattr(node, "decorator_list", []):
        if isinstance(d, ast.Call):
            d = d.func
        if isinstance(d, ast.Name):
            names.add(d.id)
        elif isinstance(d, ast.Attribute):
            names.add(d.attr)
    return names


_NONE_T = type(None)
_PATTERN_RETURNS = {}
for _a in ("match", "search", "fullmatch"):
    _PATTERN_RETURNS[(_re.Pattern, _a)] = (_re.Match, _NONE_T)
for _a, _t in (("findall", list), ("split", list), ("sub", str), ("subn", tuple)):
    _PATTERN_RETURNS[(_re.Pattern, _a)] = (_t,)
for _a, _t in (("groups", tuple), ("groupdict", dict), ("start", int), ("end", int),
               ("span", tuple), ("expand", str)):
    _PATTERN_RETURNS[(_re.Match, _a)] = (_t,)
_STDLIB_RETURNS = None


def _stdlib_returns(obj):
    """Return types of a few common stdlib functions (incl. Optional ones)."""
    global _STDLIB_RETURNS
    if _STDLIB_RETURNS is None:
        import os as _os, shutil as _sh
        tbl = []
        for f in (_re.match, _re.search, _re.fullmatch):
            tbl.append((f, (_re.Match, _NONE_T)))
        tbl += [(_re.compile, (_re.Pattern,)), (_re.findall, (list,)), (_re.split, (list,)),
                (_re.sub, (str,)), (_re.escape, (str,)),
                (_os.getenv, (str, _NONE_T)), (_sh.which, (str, _NONE_T)),
                (_os.getcwd, (str,)), (_os.listdir, (list,))]
        for n in ("join", "basename", "dirname", "abspath", "normpath", "realpath",
                  "expanduser", "relpath"):
            tbl.append((getattr(_os.path, n), (str,)))
        for n in ("exists", "isfile", "isdir", "isabs"):
            tbl.append((getattr(_os.path, n), (bool,)))
        _STDLIB_RETURNS = tbl
    for f, tps in _STDLIB_RETURNS:
        if obj is f:
            return tps
    try:
        import os as _os
        if getattr(obj, "__self__", None) is _os.environ and \
                getattr(obj, "__name__", "") == "get":
            return (str, _NONE_T)
    except Exception:
        pass
    return None


def _elem_func_kind(obj):
    """Functions returning an element of their (first) iterable argument."""
    if obj is builtins.max or obj is builtins.min:
        return "minmax"
    try:
        import random as _random
        fn = getattr(obj, "__func__", obj)
        if fn is _random.Random.choice:
            return "choice"
    except Exception:
        pass
    return None


BUILTIN_RETURNS = {
    "len": int, "abs": None, "repr": str, "ascii": str, "chr": str, "ord": int,
    "hash": int, "id": int, "input": str, "isinstance": bool, "issubclass": bool,
    "callable": bool, "sorted": list, "hex": str, "oct": str, "bin": str,
    "format": str, "any": bool, "all": bool, "dir": list, "vars": dict,
    "globals": dict, "locals": dict, "round": int,
}


def _abs_conf_path(p, base):
    p = os.path.expanduser(p)
    if not os.path.isabs(p):
        p = os.path.join(base, p)
    return os.path.normpath(os.path.abspath(p))


def _within_dir(path, base):
    try:
        rel = os.path.relpath(os.path.abspath(path), base)
    except ValueError:
        return False
    return not (rel == ".." or rel.startswith(".." + os.sep))


_PKG_SCAN_SKIP = {"__pycache__", "node_modules", "site-packages", "venv", "env",
                  "build", "dist"}
_PKG_DIR_CACHE = {}


def _project_package_dirs(root, max_depth=4, limit=200):
    """Directories inside the project that contain an __init__.py."""
    if root in _PKG_DIR_CACHE:
        return _PKG_DIR_CACHE[root]
    out = []
    stack = [(root, 0)]
    while stack and len(out) < limit:
        d, depth = stack.pop(0)
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            if n.startswith(".") or n in _PKG_SCAN_SKIP:
                continue
            p = os.path.join(d, n)
            if not os.path.isdir(p) or os.path.islink(p):
                continue
            if os.path.isfile(os.path.join(p, "pyvenv.cfg")):
                continue
            if os.path.isfile(os.path.join(p, "__init__.py")):
                out.append(p)
            if depth + 1 < max_depth:
                stack.append((p, depth + 1))
    _PKG_DIR_CACHE[root] = out
    return out


def compute_search_roots(root):
    """Ordered list of directories searched for absolute imports."""
    root = os.path.abspath(root)
    base = CONF.get("root") or root
    roots = []

    def add(d):
        if d and d not in roots:
            roots.append(d)

    explicit = [_abs_conf_path(p, base) for p in CONF.get("sys_path") or []]
    if explicit:
        for d in explicit:
            add(d)
    elif SETTINGS.get("smart_sys_path", True):
        add(root)
        f = CONF.get("file")
        if f:
            d = os.path.dirname(os.path.abspath(f))
            top = None
            while os.path.isfile(os.path.join(d, "__init__.py")):
                top = d
                nd = os.path.dirname(d)
                if nd == d:
                    break
                d = nd
            if top is not None:
                add(os.path.dirname(top))
            # Parent directories of the file up to the project root
            # (outermost first), skipping package directories.
            traversed = []
            d = os.path.dirname(os.path.abspath(f))
            while True:
                if d == root or not _within_dir(d, root):
                    break
                if not os.path.isfile(os.path.join(d, "__init__.py")):
                    traversed.append(d)
                nd = os.path.dirname(d)
                if nd == d:
                    break
                d = nd
            for d in reversed(traversed):
                add(d)
            # Package directories along the file's path (the spec's
            # "directories containing __init__.py").
            d = os.path.dirname(os.path.abspath(f))
            while _within_dir(d, root):
                if os.path.isfile(os.path.join(d, "__init__.py")):
                    add(d)
                nd = os.path.dirname(d)
                if nd == d or d == root:
                    break
                d = nd
        for d in _project_package_dirs(root):
            add(d)
    for p in CONF.get("added_sys_path") or []:
        add(_abs_conf_path(p, base))
    return roots


class Analyzer(object):
    def __init__(self, root):
        self.root = root
        self.module_cache = {}
        self.local_cache = {}
        self.scope_cache = {}
        self.class_cache = {}
        self.binding_cache = {}
        self._keep = []  # keep objects whose id() is used as a cache key alive
        self.reach_cache = {}
        self.selfattr_cache = {}
        self.callsite = False
        self.arg_overlay = {}
        self.prefer_stubs = True
        self.stub_src = {}  # stub path -> (py path, pkg_dir)
        self.in_progress = set()
        self.loading = set()
        # module path -> line of the module-level import currently being
        # executed in it (circular import: later names are not yet visible)
        self.import_limits = {}
        self.limit_hits = 0
        self.search_roots = compute_search_roots(root)

    # -- module resolution -------------------------------------------------

    def _load_local(self, path, pkg_dir=None):
        key = (path, pkg_dir)
        if key in self.local_cache:
            return self.local_cache[key]
        tree = None
        src = ""
        if path:
            try:
                with open(path, "rb") as f:
                    src = f.read().decode("utf-8", errors="replace")
                src = src.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")
                tree = robust_parse(src)
            except Exception:
                tree = ast.Module(body=[], type_ignores=[])
        else:
            tree = ast.Module(body=[], type_ignores=[])
        val = AstModule(ModuleCtx(self, path, tree, self.root, pkg_dir, src))
        self.local_cache[key] = val
        return val

    def find_stub(self, pdir):
        """Locate a .pyi stub for the module whose path (sans extension) is pdir."""
        cands = [pdir + ".pyi", os.path.join(pdir, "__init__.pyi")]
        if self._within_root(pdir):
            rel = os.path.relpath(os.path.abspath(pdir), self.root)
            if rel != "." and not rel.replace(os.sep, "/").startswith("stubs/") and rel != "stubs":
                sdir = os.path.join(self.root, "stubs", rel)
                cands += [sdir + ".pyi", os.path.join(sdir, "__init__.pyi")]
        for c in cands:
            if os.path.isfile(c):
                return c
        return None

    def stub_ctx_for(self, ctx):
        path = getattr(ctx, "path", None)
        if not self.prefer_stubs or not path or not path.endswith(".py"):
            return None
        key = ("stubctx", path)
        if key in self.binding_cache:
            return self.binding_cache[key]
        res = None
        try:
            if os.path.basename(path) == "__init__.py" and ctx.pkg_dir:
                base = ctx.pkg_dir
            else:
                base = path[:-3]
            stub = self.find_stub(base)
            if stub:
                res = self._load_stub(stub, path, ctx.pkg_dir).ctx
        except Exception:
            res = None
        self.binding_cache[key] = res
        return res

    def stub_counterpart(self, node, scope):
        if scope is None or isinstance(node, ast.Lambda):
            return None
        sctx = self.stub_ctx_for(scope.ctx)
        if sctx is None:
            return None
        try:
            return find_counterpart(self, node, scope, sctx)
        except Exception:
            return None

    def _load_stub(self, stub, py_path, pkg_dir):
        v = self._load_local(stub, pkg_dir)
        if py_path:
            self.stub_src.setdefault(os.path.abspath(stub), (py_path, pkg_dir))
        return v

    def _find_local(self, base, parts):
        cur = base
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            pdir = os.path.join(cur, part)
            if last:
                f = pdir + ".py"
                stub = self.find_stub(pdir)
                if os.path.isfile(f):
                    if stub and self.prefer_stubs:
                        return self._load_stub(stub, f, None)
                    return self._load_local(f)
                init = os.path.join(pdir, "__init__.py")
                if os.path.isfile(init):
                    if stub and self.prefer_stubs:
                        return self._load_stub(stub, init, pdir)
                    return self._load_local(init, pdir)
                if stub:
                    return self._load_stub(stub, None, pdir if os.path.isdir(pdir) else None)
                if os.path.isdir(pdir) and part.isidentifier():
                    return self._load_local(None, pdir)
                return None
            if not os.path.isdir(pdir):
                if base == self.root and cur == self.root:
                    sdir = os.path.join(self.root, "stubs")
                    if os.path.isdir(os.path.join(sdir, part)):
                        return self._find_local(sdir, parts)
                return None
            cur = pdir
        return None

    def resolve_module(self, name, level=0, ctx=None):
        if level:
            base = ctx.dir if ctx is not None and ctx.dir else self.root
            for _ in range(level - 1):
                base = os.path.dirname(base)
            if not self._within_root(base):
                return None
            if not name:
                init = os.path.join(base, "__init__.py")
                if os.path.isfile(init):
                    return self._load_local(init, base)
                return self._load_local(None, base)
            return self._find_local(base, name.split("."))
        if not name:
            return None
        for sroot in self.search_roots:
            local = self._find_local(sroot, name.split("."))
            if local is not None:
                top = os.path.join(sroot, name.split(".")[0])
                if not os.path.isfile(top + ".py") and \
                        not os.path.isfile(os.path.join(top, "__init__.py")):
                    # local namespace package: a regular stdlib module wins
                    real = self._import_real(name)
                    if real is not None:
                        return real
                return local
        return self._import_real(name)

    def _within(self, path, base):
        try:
            rel = os.path.relpath(os.path.abspath(path), base)
        except ValueError:
            return False
        return not (rel == ".." or rel.startswith(".." + os.sep))

    def _within_root(self, path):
        try:
            rel = os.path.relpath(os.path.abspath(path), self.root)
        except ValueError:
            return False
        return not (rel == ".." or rel.startswith(".." + os.sep))

    def _import_real(self, name):
        top = name.split(".")[0]
        if top not in STDLIB_NAMES:
            return None
        if name in self.module_cache:
            return self.module_cache[name]
        val = None
        try:
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                mod = importlib.import_module(name)
            val = PyVal(mod)
        except BaseException:
            val = None
        self.module_cache[name] = val
        return val

    def star_names(self, mod):
        if isinstance(mod, PyVal):
            allv = getattr(mod.obj, "__all__", None)
            if isinstance(allv, (list, tuple)):
                return [n for n in allv if isinstance(n, str)]
            return [n for n in _safe_dir(mod.obj) if not n.startswith("_")]
        if isinstance(mod, AstModule):
            ctx = mod.ctx
            if ctx.scope is None or id(ctx) in self.loading:
                return []
            self.loading.add(id(ctx))
            try:
                b = ctx.scope.find("__all__")
                if b is not None and b.kind == "assign":
                    value, path = b.data
                    if not path and isinstance(value, (ast.List, ast.Tuple)):
                        return [e.value for e in value.elts
                                if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                seen = []
                for b in ctx.scope.bindings():
                    if not b.name.startswith("_") and b.name not in seen:
                        seen.append(b.name)
                return seen
            finally:
                self.loading.discard(id(ctx))
        return []

    # -- scopes --------------------------------------------------------------

    def get_scope(self, node, parent, ctx):
        key = id(node)
        s = self.scope_cache.get(key)
        if s is None:
            self._keep.append(node)
            s = Scope(self, node, parent, ctx)
            self.scope_cache[key] = s
        return s

    def class_val(self, node, scope):
        key = id(node)
        v = self.class_cache.get(key)
        if v is None:
            self._keep.append(node)
            v = AstClass(node, scope)
            self.class_cache[key] = v
        return v

    def lookup(self, scope, name, line, filter_outer=False):
        s = scope
        first = True
        while s is not None:
            if first or s.kind != "class":
                b = s.find(name, line if (first or filter_outer) else None)
                if b is not None:
                    return b
            first = False
            s = s.parent
        if name in KEYWORD_SET:
            if name == "None":
                return None
        if hasattr(builtins, name):
            return Binding(name, 0, "builtin", getattr(builtins, name), None)
        return None

    # -- flow analysis -------------------------------------------------------

    def reach_state(self, scope, line):
        key = (id(scope), line)
        if key in self.reach_cache:
            return self.reach_cache[key]
        self.reach_cache[key] = None
        self._keep.append(scope)
        scope.bindings()
        state = {}
        if scope.kind == "function":
            for b in scope._bindings:
                if b.kind == "param":
                    state[b.name] = ((b, ()),)
        node = scope.node
        if isinstance(node, ast.Lambda):
            st = state
        else:
            saved = getattr(self, "_jumps", [])
            saved_lh = getattr(self, "_in_loop_head", False)
            self._jumps = []
            self._in_loop_head = False
            try:
                st, _ = self._reach(scope, getattr(node, "body", []), state, line)
            except RecursionError:
                st = None
            finally:
                self._jumps = saved
                self._in_loop_head = saved_lh
        self.reach_cache[key] = st
        return st

    def _apply(self, scope, s, state):
        for b in scope._by_stmt.get(id(s), ()):
            if b.kind == "statement" and isinstance(s, ast.AugAssign) and b.name in state:
                continue
            state[b.name] = ((b, ()),)
        if any("." in k for k in state):
            killed = [b.name for b in scope._by_stmt.get(id(s), ())]
            if not isinstance(s, (ast.If, ast.While)):
                killed += _assigned_paths(s)
            for k in [k for k in state if "." in k]:
                if any(k == p or k.startswith(p + ".") for p in killed):
                    del state[k]

    def _reach(self, scope, stmts, state, line):
        if state is not None:
            state = dict(state)
        for s in stmts:
            if state is None:
                if (stmts[-1].end_lineno or stmts[-1].lineno) < line:
                    return None, False
                state = {}
            if s.lineno > line:
                return state, True
            end = s.end_lineno or s.lineno
            inside = line <= end
            if isinstance(s, (ast.If, ast.While)):
                self._apply(scope, s, state)
                body_start = s.body[0].lineno if s.body else end + 1
                if inside and line < body_start:
                    return state, True
                if isinstance(s, ast.While) and s.body:
                    state = self._loop_head(scope, s, state, None)
                pos = self._narrow(scope, state, s.test, True)
                neg = self._narrow(scope, state, s.test, False)
                if inside:
                    if s.body and line <= (s.body[-1].end_lineno or s.body[-1].lineno):
                        if isinstance(s, ast.While):
                            return self._loop_body(scope, s.body, pos, line)[0], True
                        return self._reach(scope, s.body, pos, line)[0], True
                    return self._reach(scope, s.orelse, neg, line)[0], True
                brk = None
                if isinstance(s, ast.While):
                    b, brk = self._loop_body(scope, s.body, pos)
                else:
                    b, _ = self._reach(scope, s.body, pos, INF)
                e, _ = self._reach(scope, s.orelse, neg, INF)
                if b is not None and e is not None:
                    fids = self._filter_ids(pos, neg, state)
                    if fids:
                        names = {n for n in set(b) | set(e)
                                 if _has_fids(b.get(n), fids) and _has_fids(e.get(n), fids)}
                        b = _strip_filters(b, fids, names)
                        e = _strip_filters(e, fids, names)
                        neg = _strip_filters(neg, fids, names)
                if isinstance(s, ast.While):
                    state = _merge(neg, b, e, brk)
                else:
                    state = _merge(b, e)
            elif isinstance(s, (ast.For, ast.AsyncFor)):
                before = state
                state = dict(state)
                self._apply(scope, s, state)
                if s.body:
                    state = self._loop_head(scope, s, before, state)
                body_start = s.body[0].lineno if s.body else end + 1
                if inside:
                    if line < body_start:
                        return before, True
                    if s.body and line <= (s.body[-1].end_lineno or s.body[-1].lineno):
                        return self._loop_body(scope, s.body, state, line)[0], True
                    b, _ = self._loop_body(scope, s.body, state)
                    return self._reach(scope, s.orelse, _merge(state, b), line)[0], True
                b, brk = self._loop_body(scope, s.body, state)
                state = _merge(state, b)
                if s.orelse:
                    state, _ = self._reach(scope, s.orelse, state, INF)
                state = _merge(state, brk)
            elif isinstance(s, (ast.With, ast.AsyncWith)):
                self._apply(scope, s, state)
                if inside:
                    if s.body and line >= s.body[0].lineno:
                        return self._reach(scope, s.body, state, line)[0], True
                    return state, True
                state, _ = self._reach(scope, s.body, state, INF)
            elif isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
                if inside:
                    if s.body and s.body[0].lineno <= line <= (s.body[-1].end_lineno or 0):
                        return self._reach(scope, s.body, state, line)[0], True
                    b, _ = self._reach(scope, s.body, state, INF)
                    pre = _merge(state, b) or {}
                    for h in s.handlers:
                        if h.lineno <= line <= (h.end_lineno or h.lineno):
                            hs = dict(pre)
                            self._apply(scope, h, hs)
                            return self._reach(scope, h.body, hs, line)[0], True
                    if s.orelse and s.orelse[0].lineno <= line <= (s.orelse[-1].end_lineno or 0):
                        return self._reach(scope, s.orelse, b, line)[0], True
                    st = self._try_state(scope, s, state)
                    return self._reach(scope, s.finalbody, st if st is not None else pre,
                                       line)[0], True
                state = self._try_state(scope, s, state)
                if s.finalbody:
                    state, _ = self._reach(scope, s.finalbody, state, INF)
            elif type(s).__name__ == "Match":
                if inside:
                    for case in s.cases:
                        cend = case.body[-1].end_lineno if case.body else case.pattern.lineno
                        if case.pattern.lineno <= line <= cend:
                            cs = dict(state)
                            self._apply(scope, case, cs)
                            return self._reach(scope, case.body, cs, line)[0], True
                    return state, True
                res = [state]
                for case in s.cases:
                    cs = dict(state)
                    self._apply(scope, case, cs)
                    res.append(self._reach(scope, case.body, cs, INF)[0])
                state = _merge(*res)
            else:
                if inside:
                    return state, True
                self._apply(scope, s, state)
                if isinstance(s, (ast.Continue, ast.Break)):
                    jumps = getattr(self, "_jumps", None)
                    if jumps:
                        jumps[-1][0 if isinstance(s, ast.Continue) else 1].append(state)
                    state = None
                elif isinstance(s, (ast.Return, ast.Raise)):
                    state = None
                elif isinstance(s, ast.Assert):
                    state = self._narrow(scope, state, s.test, True)
        return state, False

    def _loop_body(self, scope, body, st, line=INF):
        """Reach through a loop body. Returns (state at end of body merged with
        `continue` states, merged `break` states)."""
        if not hasattr(self, "_jumps"):
            self._jumps = []
        key = None
        if line >= INF and body and st is not None:
            try:
                key = (id(scope), id(body[0]), frozenset(st.items()))
                hash(key)
            except TypeError:
                key = None
            if key is not None:
                memo = self.__dict__.setdefault("_loop_memo", {})
                if key in memo:
                    return memo[key]
        res = self._loop_body_raw(scope, body, st, line)
        if key is not None:
            self._loop_memo[key] = res
        return res

    def _loop_body_raw(self, scope, body, st, line):
        frame = ([], [])
        self._jumps.append(frame)
        try:
            b, _ = self._reach(scope, body, st, line)
        finally:
            self._jumps.pop()
        if line < INF:
            return b, None
        return _merge(b, *frame[0]), (_merge(*frame[1]) if frame[1] else None)

    def _loop_head(self, scope, s, entry, start):
        """Approximate the loop-head state by merging the entry state with the
        state flowing back from the end of the loop body (back edge)."""
        cur = start if start is not None else entry
        if getattr(self, "_in_loop_head", False):
            return cur
        self._in_loop_head = True
        try:
            return self._loop_head_raw(scope, s, entry, cur)
        finally:
            self._in_loop_head = False

    def _loop_head_raw(self, scope, s, entry, cur):
        for _ in range(2):
            if isinstance(s, ast.While):
                body_in = self._narrow(scope, cur, s.test, True)
            else:
                body_in = cur
            b, _ = self._loop_body(scope, s.body, body_in)
            if b is None:
                break
            head = _merge(entry, b)
            if head is None:
                break
            head = dict(head)
            self._apply(scope, s, head)
            if head == cur:
                break
            cur = head
        return cur

    def _try_state(self, scope, s, state):
        b, _ = self._reach(scope, s.body, state, INF)
        pre = _merge(state, b) or {}
        res = []
        for h in s.handlers:
            hs = dict(pre)
            self._apply(scope, h, hs)
            res.append(self._reach(scope, h.body, hs, INF)[0])
        o = self._reach(scope, s.orelse, b, INF)[0] if b is not None else None
        return _merge(o, *res)

    def _filter_ids(self, pos, neg, state):
        ids = set()
        for st in (pos, neg):
            for n, ents in st.items():
                if ents is state.get(n):
                    continue
                for b, f in ents:
                    for x in f:
                        ids.add(id(x))
        for n, ents in state.items():
            for b, f in ents:
                for x in f:
                    ids.discard(id(x))
        return ids

    def _test_filters(self, scope, test, positive):
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            return self._test_filters(scope, test.operand, not positive)
        if isinstance(test, ast.BoolOp):
            if (isinstance(test.op, ast.And) and positive) or \
                    (isinstance(test.op, ast.Or) and not positive):
                out = []
                for v in test.values:
                    out.extend(self._test_filters(scope, v, positive))
                return out
            return []
        if isinstance(test, ast.Call) and isinstance(test.func, ast.Name) and \
                test.func.id == "isinstance" and len(test.args) == 2 and \
                _dotted(test.args[0]):
            return [(_dotted(test.args[0]), ("isinstance", test.args[1], positive, scope,
                                       test.lineno))]
        if isinstance(test, ast.Compare) and len(test.ops) == 1:
            op = test.ops[0]
            left, right = test.left, test.comparators[0]
            if isinstance(left, ast.Constant) and left.value is None:
                left, right = right, left
            if isinstance(left, ast.NamedExpr) and isinstance(left.target, ast.Name):
                left = left.target
            if not _dotted(left):
                return []
            test = ast.Compare(left=left, ops=[op], comparators=[right])
            if isinstance(right, ast.Constant) and right.value is None:
                if isinstance(op, (ast.Is, ast.Eq)):
                    return [(_dotted(test.left), ("none", positive))]
                if isinstance(op, (ast.IsNot, ast.NotEq)):
                    return [(_dotted(test.left), ("none", not positive))]
        if positive:
            t = test
            if isinstance(t, ast.NamedExpr) and isinstance(t.target, ast.Name):
                t = t.target
            if isinstance(t, (ast.Name, ast.Attribute)) and _dotted(t):
                return [(_dotted(t), ("none", False))]
        return []

    def _narrow(self, scope, state, test, positive):
        st = dict(state)
        for name, filt in self._test_filters(scope, test, positive):
            ents = st.get(name)
            if ents is None:
                ents = ((None, ()),)
            st[name] = tuple((b, f + (filt,)) for b, f in ents)
        return st

    expr_guards = {}

    def register_expr_guards(self, tree):
        """Record expression-level guards (IfExp / and / or / comprehension ifs)
        that apply to each Name/Attribute node of `tree`."""
        guards = {}

        def mark(region, test, positive):
            for sub in ast.walk(region):
                if isinstance(sub, (ast.Name, ast.Attribute)):
                    guards.setdefault(id(sub), []).append((test, positive))

        for n in ast.walk(tree):
            if isinstance(n, ast.IfExp):
                mark(n.body, n.test, True)
                mark(n.orelse, n.test, False)
            elif isinstance(n, ast.BoolOp):
                pos = isinstance(n.op, ast.And)
                for i, v in enumerate(n.values[1:], 1):
                    for prev in n.values[:i]:
                        mark(v, prev, pos)
            elif isinstance(n, _COMPS):
                tests = []
                for g in n.generators:
                    for t in tests:
                        mark(g.iter, t, True)
                    for k, t in enumerate(g.ifs):
                        for prev in tests:
                            mark(t, prev, True)
                        tests.append(t)
                if isinstance(n, ast.DictComp):
                    elts = [n.key, n.value]
                else:
                    elts = [n.elt]
                for e in elts:
                    for t in tests:
                        mark(e, t, True)
        old = getattr(self, "expr_guards", None)
        if old:
            old.update(guards)
            guards = old
        self.expr_guards = guards
        self._keep.append(tree)

    def apply_expr_filters(self, node, scope, vals):
        gs = self.expr_guards.get(id(node))
        if not gs or not vals:
            return vals
        key = _dotted(node)
        if not key:
            return vals
        for test, positive in gs:
            for name, filt in self._test_filters(scope, test, positive):
                if name == key:
                    vals = self._apply_filter(vals, filt)
        return uniq(vals)

    def _narrow_attr(self, node, scope, line, vals):
        key = _dotted(node)
        if not key or scope is None or line >= INF:
            return vals
        try:
            st = self.reach_state(scope, line)
        except RecursionError:
            return vals
        ents = st.get(key) if st else None
        if not ents:
            return vals
        out = []
        for _, filters in ents:
            vs = vals
            for f in filters:
                vs = self._apply_filter(vs, f)
            out.extend(vs)
        return uniq(out)

    def global_bindings(self, mscope, name):
        """Bindings of `name` made inside functions declaring it `global`."""
        cache = getattr(mscope, "_globals_cache", None)
        if cache is None:
            cache = {}
            try:
                self._collect_globals(mscope, mscope.node, mscope, cache)
            except RecursionError:
                pass
            mscope._globals_cache = cache
        return cache.get(name, [])

    def _collect_globals(self, mscope, node, parent, cache):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, FUNC_TYPES + (ast.ClassDef,)):
                sc = self.get_scope(child, parent, mscope.ctx)
                if isinstance(child, FUNC_TYPES):
                    names = set()
                    for sub in _walk_no_scopes(child):
                        if isinstance(sub, ast.Global):
                            names.update(sub.names)
                    if names:
                        for b in sc.bindings():
                            if b.name in names and b.kind != "param":
                                cache.setdefault(b.name, []).append(b)
                self._collect_globals(mscope, child, sc, cache)
            elif not isinstance(child, (ast.Lambda,)):
                self._collect_globals(mscope, child, parent, cache)

    def lookup_entries(self, scope, name, line, first=True):
        s = scope
        while s is not None:
            if first or s.kind != "class":
                bs = s.bindings()
                ln = line if first else INF
                st = self.reach_state(s, ln)
                ents = st.get(name) if st else None
                extra = []
                if not first and s.kind == "module" and self.use_globals:
                    extra = [(gb, ()) for gb in self.global_bindings(s, name)]
                if ents:
                    out = []
                    for b, f in ents:
                        if b is None:
                            for ob, of in self.lookup_entries(s.parent, name, INF, False):
                                out.append((ob, of + f))
                        else:
                            out.append((b, f))
                    return out + extra
                b = s.find(name, ln)
                if b is not None:
                    return [(b, ())] + extra
                if extra:
                    return extra
            first = False
            s = s.parent
        if name in KEYWORD_SET:
            return []
        if hasattr(builtins, name):
            return [(Binding(name, 0, "builtin", getattr(builtins, name), None), ())]
        return []

    use_globals = False

    def lookup_values(self, scope, name, line):
        out = []
        prev = self.use_globals
        self.use_globals = True
        try:
            ents = self.lookup_entries(scope, name, line)
        finally:
            self.use_globals = prev
        for b, filters in ents:
            vals = self.infer_binding(b)
            for f in filters:
                vals = self._apply_filter(vals, f)
            out.extend(vals)
        return uniq(out)

    def _apply_filter(self, vals, f):
        if f[0] == "none":
            if f[1]:
                return [py_instance(type(None))]
            return [v for v in vals if not is_none_val(v)]
        _, cls_node, positive, scope, line = f
        nodes = cls_node.elts if isinstance(cls_node, ast.Tuple) else [cls_node]
        classes = []
        for n in nodes:
            classes.extend(c for c in self.infer(n, scope, line) if c.kind == "class")
        if not classes:
            return vals

        def match(v):
            return isinstance(v, Instance) and any(self.issub(v.cls, c) for c in classes)
        if positive:
            m = [v for v in vals if match(v)]
            return m or [Instance(c) for c in classes]
        return [v for v in vals if not match(v)]

    def issub(self, a, b, depth=0):
        if depth > 20:
            return False
        if _vkey(a) == _vkey(b):
            return True
        if isinstance(b, PyVal) and b.obj is object:
            return True
        if isinstance(a, PyVal) and isinstance(b, PyVal):
            try:
                return issubclass(a.obj, b.obj)
            except Exception:
                return False
        if isinstance(a, AstClass):
            return any(self.issub(x, b, depth + 1) for x in self.class_bases(a))
        return False

    # -- inference -----------------------------------------------------------

    def infer_binding(self, b):
        if b is None:
            return []
        key = id(b)
        if key in self.binding_cache:
            return self.binding_cache[key]
        if key in self.in_progress or len(self.in_progress) > 60:
            return []
        self.in_progress.add(key)
        hits = self.limit_hits
        try:
            v = uniq(self._infer_binding(b) or [])
        except RecursionError:
            v = []
        except Exception:
            v = []
        finally:
            self.in_progress.discard(key)
        if self.limit_hits == hits:
            self._keep.append(b)
            self.binding_cache[key] = v
        return v

    def _infer_binding(self, b):
        k = b.kind
        sc = b.scope
        if k == "builtin":
            return [PyVal(b.data)]
        if k == "py":
            return [PyVal(b.data)]
        if k == "def":
            return [AstFunc(b.data, sc)]
        if k == "class":
            return [self.class_val(b.data, sc)]
        if k == "import":
            alias = b.data
            name = alias.name if alias.asname else alias.name.split(".")[0]
            if not alias.asname and "." in alias.name:
                self.resolve_module(alias.name, 0, sc.ctx)
            m = self.resolve_module(name, 0, sc.ctx)
            if isinstance(m, AstModule):
                m = self.limited_module(m, sc.ctx)
            return [m if m is not None else UnknownModule(name)]
        if k in ("importfrom", "star"):
            path = getattr(sc.ctx, "path", None)
            pushed = False
            if sc is sc.ctx.scope and path is not None and path not in self.import_limits:
                self.import_limits[path] = b.line
                pushed = True
            try:
                if k == "importfrom":
                    stmt, alias = b.data
                    return self.import_from_values(stmt, alias.name, sc.ctx)
                mod, name = b.data
                return self.get_attr(mod, name)
            finally:
                if pushed:
                    del self.import_limits[path]
        if k in ("assign", "for"):
            value, path = b.data
            node = value
            if k == "for":
                return self.iter_values(value, sc, b.line, path)
            for i in path:
                if isinstance(node, (ast.Tuple, ast.List)) and i < len(node.elts) and \
                        not any(isinstance(e, ast.Starred) for e in node.elts):
                    node = node.elts[i]
                else:
                    return []
            return self.infer(node, sc, b.line)
        if k == "annassign":
            ann, value = b.data
            v = []
            if value is not None:
                v = self.infer(value, sc, b.line)
            if not v:
                v = self.infer_annotation(ann, sc, b.line)
            elif all(is_none_val(x) for x in v):
                # e.g. ``x: Optional[Foo] = None`` -> Foo | None
                v = uniq(self.infer_annotation(ann, sc, b.line) + v)
            return v
        if k == "except":
            if b.data is None:
                return []
            nodes = b.data.elts if isinstance(b.data, ast.Tuple) else [b.data]
            out = []
            for n in nodes:
                out.extend(Instance(c) for c in self.infer(n, sc, b.line) if c.kind == "class")
            return out
        if k == "param":
            return self._infer_param(b)
        if k == "statement" and isinstance(b.data, tuple) and b.data and \
                isinstance(b.data[0], tuple) and b.data[0][:1] == ("__with__",) and \
                not b.data[1]:
            return self._with_values(b.data[0][1], sc, b.line)
        return []

    def _with_values(self, expr, sc, line):
        out = []
        try:
            for v in self.infer(expr, sc, line):
                if isinstance(v, Instance) and isinstance(v.cls, AstClass):
                    ents = [m for m in self.get_attr(v, "__enter__")
                            if isinstance(m, AstFunc)]
                    got = []
                    for m in ents:
                        node = m.node
                        rets = [r for r in _walk_no_scopes(ast.Module(body=node.body,
                                                                      type_ignores=[]))
                                if isinstance(r, ast.Return) and r.value is not None]
                        if node.returns is None and rets and all(
                                isinstance(r.value, ast.Name) and node.args.args and
                                r.value.id == node.args.args[0].arg for r in rets):
                            got.append(v)
                        else:
                            got.extend(self.call_result(m, None, sc, line, 0) or [])
                    out.extend(got if ents else [v])
                else:
                    out.append(v)
        except Exception:
            return out
        return uniq(out)

    def _toplevel_imports(self, ctx):
        """(line, [resolved module values]) for module-level imports of ctx."""
        key = ("imports", id(ctx))
        if key in self.local_cache:
            return self.local_cache[key]
        self.local_cache[key] = []
        out = []
        stack = list(getattr(ctx.tree, "body", []) or [])
        stmts = []
        while stack:
            s = stack.pop(0)
            if isinstance(s, (ast.Import, ast.ImportFrom)):
                stmts.append(s)
            elif isinstance(s, (ast.If, ast.Try, ast.With)):
                for fld in ("body", "orelse", "finalbody"):
                    stack.extend(getattr(s, fld, None) or [])
                for h in getattr(s, "handlers", None) or []:
                    stack.extend(h.body)
        for s in stmts:
            mods = []
            try:
                if isinstance(s, ast.Import):
                    for a in s.names:
                        m = self.resolve_module(a.name, 0, ctx)
                        if m is not None:
                            mods.append(m)
                else:
                    m = self.resolve_module(s.module or "", s.level, ctx)
                    if m is not None:
                        mods.append(m)
                    base = ((s.module + ".") if s.module else "")
                    for a in s.names:
                        if a.name != "*":
                            sm = self.resolve_module(base + a.name, s.level, ctx) \
                                if (s.module or s.level) else None
                            if isinstance(sm, AstModule):
                                mods.append(sm)
            except Exception:
                pass
            out.append((s.lineno, [m for m in mods if isinstance(m, AstModule)]))
        out.sort(key=lambda t: t[0])
        self.local_cache[key] = out
        return out

    def _reaches(self, ctx, target_path, seen):
        path = getattr(ctx, "path", None) or getattr(ctx, "pkg_dir", None)
        if path in seen:
            return False
        seen.add(path)
        for _, mods in self._toplevel_imports(ctx):
            for m in mods:
                mp = m.ctx.path or m.ctx.pkg_dir
                if mp == target_path or self._reaches(m.ctx, target_path, seen):
                    return True
        return False

    def cycle_limit(self, mod, importer_ctx):
        """If module `mod` (imported from importer_ctx) imports the importer
        back (directly or transitively) at module level, return the line of
        that import: names defined at/after it are not visible."""
        if not isinstance(mod, AstModule) or importer_ctx is None:
            return None
        ipath = getattr(importer_ctx, "path", None)
        if not ipath or not mod.ctx.path or mod.ctx.path == ipath:
            return None
        for line, mods in self._toplevel_imports(mod.ctx):
            for m in mods:
                mp = m.ctx.path or m.ctx.pkg_dir
                if mp == ipath or self._reaches(m.ctx, ipath, {mod.ctx.path}):
                    return line
        return None

    def limited_module(self, mod, importer_ctx):
        limit = self.cycle_limit(mod, importer_ctx)
        if limit is None:
            return mod
        view = AstModule(mod.ctx)
        view.limit = limit
        return view

    def import_from_values(self, stmt, name, ctx):
        mod = self.resolve_module(stmt.module or "", stmt.level, ctx)
        v = []
        if mod is not None:
            v = self.get_attr(self.limited_module(mod, ctx)
                              if isinstance(mod, AstModule) else mod, name)
        if not v:
            full = ((stmt.module + ".") if stmt.module else "") + name
            m = self.resolve_module(full, stmt.level, ctx)
            if m is not None:
                v = [m]
        return v

    def iter_values(self, node, scope, line, path=()):
        elems = self._iter_elems(node, scope, line, 0)
        if path:
            out = []
            for e in elems:
                if isinstance(e, ast.AST):
                    n = e
                    ok = True
                    for i in path:
                        if isinstance(n, (ast.Tuple, ast.List)) and i < len(n.elts):
                            n = n.elts[i]
                        else:
                            ok = False
                            break
                    if ok:
                        out.extend(self.infer(n, scope, line))
            return uniq(out)
        out = []
        for e in elems:
            if isinstance(e, ast.AST):
                out.extend(self.infer(e, scope, line))
            else:
                out.append(e)
        return uniq(out)

    def _iter_elems(self, node, scope, line, depth):
        if depth > 10:
            return []
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return [e for e in node.elts if not isinstance(e, ast.Starred)]
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and \
                node.func.id == "range":
            return [py_instance(int)]
        if isinstance(node, ast.Name):
            out = []
            for b, _ in self.lookup_entries(scope, node.id, line):
                if b is None:
                    continue
                if b.kind == "assign" and not b.data[1]:
                    out.extend(self._iter_elems(b.data[0], b.scope, b.line, depth + 1))
                elif b.kind in ("annassign", "param"):
                    if b.kind == "annassign":
                        ann, asc, al = b.data[0], b.scope, b.line
                    else:
                        ann = b.data[1].annotation
                        asc = b.scope.parent
                        al = getattr(b.data[0], "lineno", b.line)
                    if ann is not None:
                        out.extend(self._annotation_items(ann, asc, al, "iter"))
                    elif b.kind == "param" and self.callsite and \
                            b.data[3] in ("arg", "kwonly") and \
                            isinstance(b.data[0], FUNC_TYPES):
                        func, arg, index, pkind, _ = b.data
                        try:
                            sites = self._callsite_nodes(b, func, arg, index, pkind,
                                                         b.scope.parent)
                        except RecursionError:
                            sites = []
                        for vn, vs, vl in sites:
                            for e in self._iter_elems(vn, vs, vl, depth + 1):
                                if isinstance(e, ast.AST):
                                    out.extend(self.infer(e, vs, vl))
                                else:
                                    out.append(e)
            if out:
                return out
        if isinstance(node, ast.Call):
            out = []
            try:
                for f in self.infer(node.func, scope, line):
                    if isinstance(f, AstFunc) and isinstance(f.node, (ast.FunctionDef,)) \
                            and f.node.returns is None:
                        fs = self.get_scope(f.node, f.scope, f.scope.ctx)
                        for sub in _walk_no_scopes(ast.Module(body=f.node.body,
                                                              type_ignores=[])):
                            if isinstance(sub, ast.Yield):
                                if sub.value is None:
                                    out.append(py_instance(type(None)))
                                else:
                                    out.extend(self.infer(sub.value, fs, sub.lineno))
            except Exception:
                out = []
            if out:
                return out
        out = []
        for v in self.infer(node, scope, line):
            if isinstance(v, Instance) and isinstance(v.cls, PyVal) and v.cls.obj in (str,):
                out.append(v)
            elif isinstance(v, Instance) and isinstance(v.cls, PyVal) and v.cls.obj is bytes:
                out.append(py_instance(int))
        return out

    def infer_annotation(self, ann, scope, line, depth=0):
        if ann is None or depth > 10:
            return []
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value, mode="eval").body
            except SyntaxError:
                return []
            # string annotations are evaluated lazily: forward references
            # may name things defined later in the scope
            line = INF
        elif depth == 0 and line < INF and scope is not None and \
                _future_annotations(scope):
            line = INF
        if isinstance(ann, ast.Constant) and ann.value is None:
            return [py_instance(type(None))]
        if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
            return uniq(self.infer_annotation(ann.left, scope, line, depth + 1) +
                        self.infer_annotation(ann.right, scope, line, depth + 1))
        if isinstance(ann, ast.Subscript):
            base = ann.value
            bname = base.attr if isinstance(base, ast.Attribute) else \
                getattr(base, "id", None)
            sl = ann.slice
            if bname == "Optional":
                return uniq(self.infer_annotation(sl, scope, line, depth + 1) +
                            [py_instance(type(None))])
            if bname == "Union":
                elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
                out = []
                for e in elts:
                    out.extend(self.infer_annotation(e, scope, line, depth + 1))
                return uniq(out)
            if bname in ("ClassVar", "Final", "Annotated"):
                first = sl.elts[0] if isinstance(sl, ast.Tuple) else sl
                return self.infer_annotation(first, scope, line, depth + 1)
            if bname in ("List", "Dict", "Set", "Tuple", "FrozenSet", "Type"):
                m = {"List": list, "Dict": dict, "Set": set, "Tuple": tuple,
                     "FrozenSet": frozenset, "Type": type}
                if bname == "Type":
                    first = sl.elts[0] if isinstance(sl, ast.Tuple) else sl
                    return [c for c in self.infer(first, scope, line) if c.kind == "class"]
                return [py_instance(m[bname])]
            ann = base
        out = []
        for c in self.infer(ann, scope, line):
            if c.kind == "class":
                out.append(Instance(c))
        return out

    def _infer_param(self, b):
        func, arg, index, pkind, default = b.data
        fs = b.scope
        outer = fs.parent
        if pkind == "vararg":
            return [py_instance(tuple)]
        if pkind == "kwarg":
            return [py_instance(dict)]
        if index == 0 and outer is not None and outer.kind == "class" \
                and isinstance(func, FUNC_TYPES):
            decos = _decorator_names(func)
            cls = self.class_val(outer.node, outer.parent)
            if "staticmethod" in decos:
                pass
            elif "classmethod" in decos:
                return [cls]
            else:
                return [Instance(cls)]
        cp = self.stub_counterpart(func, outer) if isinstance(func, FUNC_TYPES) else None
        if cp is not None and isinstance(cp[0], FUNC_TYPES):
            sa = cp[0].args
            for sarg in list(getattr(sa, "posonlyargs", [])) + list(sa.args) + list(sa.kwonlyargs):
                if sarg.arg == arg.arg and sarg.annotation is not None:
                    v = self.infer_annotation(sarg.annotation, cp[1], cp[0].lineno)
                    if v:
                        return v
        if arg.annotation is not None:
            v = self.infer_annotation(arg.annotation, outer, func.lineno)
            if v:
                return v
        ov = self.arg_overlay.get(id(func))
        if ov is not None and arg.arg in ov:
            return ov[arg.arg]
        v = []
        if default is not None:
            v = [x for x in self.infer(default, outer, func.lineno) if not is_none_val(x)]
        if self.callsite and pkind in ("arg", "kwonly") and isinstance(func, FUNC_TYPES):
            try:
                v = uniq(v + self._callsite_param(b, func, arg, index, pkind, outer))
            except RecursionError:
                pass
        return v

    def _callsite_param(self, b, func, arg, index, pkind, outer):
        out = []
        for valnode, scope, ln in self._callsite_nodes(b, func, arg, index, pkind, outer):
            out.extend(self.infer(valnode, scope, ln))
        return out

    def _callsite_nodes(self, b, func, arg, index, pkind, outer):
        is_method = outer is not None and outer.kind == "class" and \
            "staticmethod" not in _decorator_names(func)
        name = func.name
        if is_method and name == "__init__":
            name = outer.node.name
        pos = index - (1 if is_method else 0) if pkind == "arg" else -1
        out = []
        count = 0
        # Only the function's own file is searched for call sites.
        own = b.scope.ctx if b.scope is not None else None
        ctxs = [own] if own is not None and own.tree is not None else []
        for ctx in ctxs:
            for node in ast.walk(ctx.tree):
                if not isinstance(node, ast.Call):
                    continue
                f = node.func
                fname = f.id if isinstance(f, ast.Name) else \
                    (f.attr if isinstance(f, ast.Attribute) else None)
                if fname != name:
                    continue
                valnode = None
                for kw in node.keywords:
                    if kw.arg == arg.arg:
                        valnode = kw.value
                if valnode is None and 0 <= pos < len(node.args):
                    if not any(isinstance(a, ast.Starred) for a in node.args[:pos + 1]):
                        valnode = node.args[pos]
                if valnode is None:
                    continue
                count += 1
                if count > 10:
                    return out
                try:
                    scope = find_scope_chain(self, ctx, node.lineno, node.col_offset, ctx.lines)
                except Exception:
                    scope = ctx.scope
                ok = False
                for c in self.infer(f, scope, node.lineno):
                    if isinstance(c, AstFunc) and c.node is func:
                        ok = True
                    elif isinstance(c, AstClass) and is_method and c.node is outer.node:
                        ok = True
                    elif isinstance(c, AstClass) and is_method:
                        init = self.class_members(c).get("__init__")
                        if init is not None and init.data is func:
                            ok = True
                if ok:
                    out.append((valnode, scope, node.lineno))
        return out

    def infer(self, node, scope, line, depth=0):
        if depth > 40 or node is None:
            return []
        try:
            return uniq(self._infer(node, scope, line, depth) or [])
        except RecursionError:
            return []
        except Exception:
            return []

    def _infer(self, node, scope, line, depth):
        d = depth + 1
        if isinstance(node, ast.Constant):
            return [py_instance(type(node.value))]
        if isinstance(node, ast.JoinedStr):
            return [py_instance(str)]
        if isinstance(node, (ast.List, ast.ListComp)):
            return [py_instance(list)]
        if isinstance(node, ast.Tuple):
            return [py_instance(tuple)]
        if isinstance(node, (ast.Dict, ast.DictComp)):
            return [py_instance(dict)]
        if isinstance(node, (ast.Set, ast.SetComp)):
            return [py_instance(set)]
        if isinstance(node, ast.GeneratorExp):
            return [py_instance(types.GeneratorType)]
        if isinstance(node, ast.Lambda):
            return [AstFunc(node, scope)]
        if isinstance(node, ast.Name):
            return self.apply_expr_filters(node, scope,
                                           self.lookup_values(scope, node.id, line))
        if isinstance(node, ast.Attribute):
            out = []
            for v in self.infer(node.value, scope, line, d):
                out.extend(self.get_attr(v, node.attr))
            return self.apply_expr_filters(
                node, scope, self._narrow_attr(node, scope, line, uniq(out)))
        if isinstance(node, ast.Call):
            out = []
            if isinstance(node.func, ast.Attribute):
                bm = self._builtin_method_call(node, scope, line, d)
                if bm is not None:
                    return uniq(bm)
            for f in self.infer(node.func, scope, line, d):
                out.extend(self.call_result(f, node, scope, line, d))
            return out
        if isinstance(node, ast.Await):
            return []
        if isinstance(node, ast.Compare):
            return [py_instance(bool)]
        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not):
                return [py_instance(bool)]
            return self.infer(node.operand, scope, line, d)
        if isinstance(node, ast.BoolOp):
            out = []
            for v in node.values:
                out.extend(self.infer(v, scope, line, d))
            return out
        if isinstance(node, ast.BinOp):
            ls = self.infer(node.left, scope, line, d)
            rs = self.infer(node.right, scope, line, d)
            out = []
            for l in ls:
                for r in rs:
                    v = self._binop(node, l, r)
                    if v is not None:
                        out.append(v)
            return out
        if isinstance(node, ast.IfExp):
            return self.infer(node.body, scope, line, d) + \
                self.infer(node.orelse, scope, line, d)
        if isinstance(node, ast.NamedExpr):
            return self.infer(node.value, scope, line, d)
        if isinstance(node, ast.Subscript):
            out = []
            for v in self.infer(node.value, scope, line, d):
                if isinstance(v, Instance) and isinstance(v.cls, PyVal) and \
                        v.cls.obj in (str, bytes, list, tuple) and isinstance(node.slice, ast.Slice):
                    out.append(v)
                elif isinstance(v, Instance) and isinstance(v.cls, PyVal) and \
                        v.cls.obj in (str, bytes) and not isinstance(node.slice, ast.Slice):
                    out.append(v if v.cls.obj is str else py_instance(int))
                elif isinstance(v, Instance) and isinstance(v.cls, PyVal) and \
                        v.cls.obj in (list, tuple, dict) and not isinstance(node.slice, ast.Slice):
                    out.extend(self._container_items(node.value, scope, line, d, v.cls.obj,
                                                     node.slice))
            return uniq(out)
        return []

    def _container_nodes(self, node, scope, line, depth=0):
        """Literal container AST nodes that `node` may evaluate to."""
        if depth > 10:
            return []
        if isinstance(node, (ast.List, ast.Tuple, ast.Set, ast.Dict)):
            return [(node, scope, line)]
        if isinstance(node, ast.Name):
            out = []
            try:
                ents = self.lookup_entries(scope, node.id, line)
            except RecursionError:
                return []
            for b, _ in ents:
                if b.kind == "assign" and not b.data[1]:
                    out.extend(self._container_nodes(b.data[0], b.scope, b.line, depth + 1))
                elif b.kind == "annassign" and b.data[1] is not None:
                    out.extend(self._container_nodes(b.data[1], b.scope, b.line, depth + 1))
                elif b.kind == "param" and self.callsite and \
                        b.data[3] in ("arg", "kwonly") and isinstance(b.data[0], FUNC_TYPES):
                    func, arg, index, pkind, _ = b.data
                    try:
                        sites = self._callsite_nodes(b, func, arg, index, pkind,
                                                     b.scope.parent)
                    except RecursionError:
                        sites = []
                    for vn, vs, vl in sites:
                        out.extend(self._container_nodes(vn, vs, vl, depth + 1))
            return out
        return []

    def _container_items(self, node, scope, line, d, kind, index=None):
        """Inferred element (or dict value) types of the container `node`."""
        out = []
        for c, cscope, cline in self._container_nodes(node, scope, line):
            if isinstance(c, ast.Dict):
                if kind is not dict:
                    continue
                for k, v in zip(c.keys, c.values):
                    if k is None:
                        continue
                    if isinstance(index, ast.Constant) and isinstance(k, ast.Constant) and \
                            k.value != index.value:
                        continue
                    out.extend(self.infer(v, cscope, cline, d + 1))
            elif kind in (list, tuple, set):
                elts = [e for e in c.elts if not isinstance(e, ast.Starred)]
                if isinstance(c, ast.Tuple) and isinstance(index, ast.Constant) and \
                        isinstance(index.value, int) and len(elts) == len(c.elts):
                    try:
                        elts = [elts[index.value]]
                    except IndexError:
                        elts = []
                for e in elts:
                    out.extend(self.infer(e, cscope, cline, d + 1))
        if isinstance(node, ast.Name):
            try:
                ents = self.lookup_entries(scope, node.id, line)
            except RecursionError:
                ents = []
            for b, _ in ents:
                if b is None:
                    continue
                ann, ascope, aline = None, b.scope, b.line
                if b.kind == "annassign":
                    ann = b.data[0]
                elif b.kind == "param":
                    func, arg = b.data[0], b.data[1]
                    ann = arg.annotation
                    ascope = b.scope.parent
                    aline = getattr(func, "lineno", b.line)
                if ann is not None:
                    out.extend(self._annotation_items(ann, ascope, aline, kind, index))
        return uniq(out)

    _MAP_NAMES = ("dict", "Dict", "Mapping", "MutableMapping", "DefaultDict",
                  "defaultdict", "OrderedDict")
    _SEQ_NAMES = ("list", "List", "set", "Set", "frozenset", "FrozenSet", "Sequence",
                  "MutableSequence", "Iterable", "Collection", "AbstractSet", "MutableSet",
                  "Iterator", "Deque", "deque")

    def _annotation_items(self, ann, scope, line, kind, index=None, depth=0):
        if depth > 5 or ann is None:
            return []
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value, mode="eval").body
            except SyntaxError:
                return []
        if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
            return self._annotation_items(ann.left, scope, line, kind, index, depth + 1) + \
                self._annotation_items(ann.right, scope, line, kind, index, depth + 1)
        if not isinstance(ann, ast.Subscript):
            return []
        base = ann.value
        bname = base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", None)
        sl = ann.slice
        elts = list(sl.elts) if isinstance(sl, ast.Tuple) else [sl]
        if bname in ("Optional", "Union", "Final", "Annotated", "ClassVar"):
            if bname in ("Final", "Annotated", "ClassVar"):
                elts = elts[:1]
            out = []
            for e in elts:
                out.extend(self._annotation_items(e, scope, line, kind, index, depth + 1))
            return out
        if kind == "iter":
            if bname in self._MAP_NAMES and len(elts) == 2:
                return self.infer_annotation(elts[0], scope, line)
            if bname in self._SEQ_NAMES and elts:
                return self.infer_annotation(elts[0], scope, line)
            if bname in ("tuple", "Tuple") and elts:
                out = []
                for e in elts:
                    if not (isinstance(e, ast.Constant) and e.value is Ellipsis):
                        out.extend(self.infer_annotation(e, scope, line))
                return out
            return []
        if kind is dict and bname in self._MAP_NAMES and len(elts) == 2:
            return self.infer_annotation(elts[1], scope, line)
        if kind in (list, set, frozenset) and bname in self._SEQ_NAMES and elts:
            return self.infer_annotation(elts[0], scope, line)
        if kind is tuple and bname in ("tuple", "Tuple") and elts:
            if len(elts) == 2 and isinstance(elts[1], ast.Constant) and \
                    elts[1].value is Ellipsis:
                return self.infer_annotation(elts[0], scope, line)
            if isinstance(index, ast.Constant) and isinstance(index.value, int):
                try:
                    return self.infer_annotation(elts[index.value], scope, line)
                except IndexError:
                    return []
            out = []
            for e in elts:
                out.extend(self.infer_annotation(e, scope, line))
            return out
        return []

    def _builtin_method_call(self, node, scope, line, d):
        """Return types for methods of builtin containers/str, or None if n/a."""
        attr = node.func.attr
        recv = self.infer(node.func.value, scope, line, d)
        if not recv:
            return None
        out = []
        handled = False
        for v in recv:
            if not (isinstance(v, Instance) and isinstance(v.cls, PyVal)):
                continue
            tp = v.cls.obj
            r = None
            if tp is dict:
                if attr in ("get", "pop", "setdefault"):
                    r = self._container_items(node.func.value, scope, line, d, dict)
                    if len(node.args) > 1:
                        r = r + self.infer(node.args[1], scope, line, d)
                    elif attr == "get":
                        r = r + [py_instance(type(None))]
                elif attr in ("keys", "values", "items", "copy"):
                    r = [py_instance(type(getattr({}, attr)()))] if attr != "copy" else [v]
            elif tp in (list, set):
                if attr == "pop":
                    r = self._container_items(node.func.value, scope, line, d, tp)
                elif attr == "copy":
                    r = [v]
                elif attr in ("index", "count"):
                    r = [py_instance(int)]
                elif attr in ("append", "extend", "insert", "remove", "clear", "sort",
                              "reverse", "add", "discard", "update"):
                    r = [py_instance(type(None))]
            elif tp in (_re.Pattern, _re.Match):
                tps = _PATTERN_RETURNS.get((tp, attr))
                if tps:
                    r = [py_instance(t) for t in tps]
            elif tp is tuple and attr in ("index", "count"):
                r = [py_instance(int)]
            elif isinstance(tp, type) and issubclass(tp, io.IOBase) and \
                    attr in ("read", "readline", "readlines", "write", "tell", "seek",
                             "close", "flush", "readable", "writable", "seekable", "fileno",
                             "isatty", "getvalue"):
                text = issubclass(tp, io.TextIOBase)
                chunk = str if text else bytes
                r = [py_instance({"read": chunk, "readline": chunk, "getvalue": chunk,
                                  "readlines": list, "write": int, "tell": int,
                                  "seek": int, "fileno": int, "close": type(None),
                                  "flush": type(None)}.get(attr, bool))]
            elif tp in (str, bytes):
                fn = getattr(tp, attr, None)
                if fn is not None:
                    try:
                        if attr in ("join",):
                            res = tp()
                        elif attr in ("split", "rsplit", "splitlines"):
                            res = []
                        elif attr in ("partition", "rpartition"):
                            res = ()
                        elif attr == "encode":
                            res = b""
                        elif attr == "decode":
                            res = ""
                        elif attr in ("format", "format_map", "replace", "center", "ljust",
                                      "rjust", "zfill", "expandtabs", "removeprefix",
                                      "removesuffix", "translate"):
                            res = tp()
                        elif attr in ("find", "rfind", "index", "rindex", "count"):
                            res = 0
                        elif attr == "maketrans":
                            res = {}
                        else:
                            res = fn(tp())
                        r = [py_instance(type(res))]
                    except Exception:
                        r = None
            if r is not None:
                handled = True
                out.extend(r)
        return out if handled else None

    def call_result(self, f, node, scope, line, d):
        if f.kind == "class":
            if isinstance(f, PyVal) and f.obj is type:
                if len(node.args) == 1:
                    return [v.cls for v in self.infer(node.args[0], scope, line, d)
                            if isinstance(v, Instance)]
                return []
            return [Instance(f)]
        if isinstance(f, AstFunc):
            if isinstance(node, ast.Call):
                try:
                    res = self._return_with_args(f, node, scope, line, d)
                except RecursionError:
                    res = None
                if res:
                    return res
            return self.infer_return(f, d)
        if isinstance(f, PyVal) and f.kind == "function":
            obj = f.obj
            ek = _elem_func_kind(obj)
            if ek and node.args and not node.keywords or ek == "minmax" and node.args:
                if ek == "minmax" and len(node.args) > 1:
                    out = []
                    for a in node.args:
                        out.extend(self.infer(a, scope, line, d + 1))
                    return uniq(out)
                out = []
                try:
                    for e in self._iter_elems(node.args[0], scope, line, 0):
                        if isinstance(e, ast.AST):
                            out.extend(self.infer(e, scope, line, d + 1))
                        else:
                            out.append(e)
                except RecursionError:
                    pass
                if out:
                    return uniq(out)
            if obj is builtins.open and isinstance(node, ast.Call):
                mode = None
                if len(node.args) > 1:
                    mode = node.args[1]
                for kw in node.keywords:
                    if kw.arg == "mode":
                        mode = kw.value
                if mode is None or isinstance(mode, ast.Constant) and \
                        isinstance(mode.value, str):
                    m = mode.value if mode is not None else "r"
                    if "b" not in m:
                        return [py_instance(io.TextIOWrapper)]
                    if "+" in m:
                        return [py_instance(io.BufferedRandom)]
                    if "r" in m:
                        return [py_instance(io.BufferedReader)]
                    return [py_instance(io.BufferedWriter)]
            if getattr(obj, "__self__", None) is builtins or \
                    getattr(obj, "__module__", None) == "builtins":
                nm = getattr(obj, "__name__", "")
                if obj is builtins.next and node.args:
                    it = node.args[0]
                    if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and \
                            it.func.id == "iter" and it.args:
                        it = it.args[0]
                    out = []
                    try:
                        for e in self._iter_elems(it, scope, line, 0):
                            if isinstance(e, ast.AST):
                                out.extend(self.infer(e, scope, line, d + 1))
                            else:
                                out.append(e)
                    except RecursionError:
                        pass
                    if len(node.args) > 1:
                        out.extend(self.infer(node.args[1], scope, line, d + 1))
                    return uniq(out)
                tp = BUILTIN_RETURNS.get(nm)
                if tp is not None and getattr(builtins, nm, None) is obj:
                    return [py_instance(tp)]
            tps = _stdlib_returns(obj)
            if tps:
                return [py_instance(t) for t in tps]
        return []

    def _binop(self, node, l, r):
        if isinstance(l, Instance) and isinstance(l.cls, PyVal):
            if l.cls.obj is str and isinstance(node.op, ast.Mod):
                return l
            if isinstance(r, Instance) and isinstance(r.cls, PyVal):
                a, b = l.cls.obj, r.cls.obj
                if a is b and a is not bool:
                    if a is int and isinstance(node.op, ast.Div):
                        return py_instance(float)
                    return l
                nums = {int, float, complex, bool}
                if a in nums and b in nums:
                    if complex in (a, b):
                        return py_instance(complex)
                    if float in (a, b) or isinstance(node.op, ast.Div):
                        return py_instance(float)
                    return py_instance(int)
                if a in (list, tuple, str, bytes) and b is int and isinstance(node.op, ast.Mult):
                    return l
                if b in (list, tuple, str, bytes) and a is int and isinstance(node.op, ast.Mult):
                    return r
        if same_type(l, r):
            return l
        return None

    def _return_with_args(self, f, call, scope, line, d):
        """Infer a call's result with the call's actual arguments bound to
        the function's (unannotated) parameters."""
        func = f.node
        if not isinstance(func, FUNC_TYPES) or func.returns is not None or f.scope is None:
            return None
        if d > 20 or len(self.arg_overlay) > 4 or id(func) in self.arg_overlay:
            return None
        if any(isinstance(a, ast.Starred) for a in call.args) or \
                any(k.arg is None for k in call.keywords):
            return None
        a = func.args
        pos = list(getattr(a, "posonlyargs", [])) + list(a.args)
        outer = f.scope
        if outer.kind == "class":
            decos = _decorator_names(func)
            if "staticmethod" not in decos and pos:
                pos = pos[1:]
        cands = {x.arg: x for x in pos + list(a.kwonlyargs) if x.annotation is None}
        if not cands:
            return None
        used = set()
        for sub in _walk_no_scopes(ast.Module(body=func.body, type_ignores=[])):
            if isinstance(sub, ast.Name) and sub.id in cands:
                used.add(sub.id)
        if not used:
            return None
        cp = self.stub_counterpart(func, outer)
        if cp is not None and isinstance(cp[0], FUNC_TYPES) and cp[0].returns is not None:
            return None
        bound = {}
        for i, an in enumerate(call.args):
            if i < len(pos):
                bound[pos[i].arg] = an
        names = {x.arg for x in pos + list(a.kwonlyargs)}
        for k in call.keywords:
            if k.arg in names:
                bound[k.arg] = k.value
        ov = {}
        for name, vnode in bound.items():
            if name in used and name in cands:
                ov[name] = uniq(self.infer(vnode, scope, line, d + 1))
        if not ov:
            return None
        saved = self.binding_cache
        self.binding_cache = {}
        self.arg_overlay[id(func)] = ov
        try:
            res = uniq(self._infer_return(f, d) or [])
        except RecursionError:
            res = None
        except Exception:
            res = None
        finally:
            del self.arg_overlay[id(func)]
            self.binding_cache = saved
        return res

    def infer_return(self, f, depth=0):
        node = f.node
        key = ("ret", id(node))
        if key in self.binding_cache:
            return self.binding_cache[key]
        if key in self.in_progress:
            return []
        self.in_progress.add(key)
        try:
            res = uniq(self._infer_return(f, depth) or [])
        except Exception:
            res = []
        finally:
            self.in_progress.discard(key)
        self._keep.append(node)
        self.binding_cache[key] = res
        return res

    def _infer_return(self, f, depth):
        node = f.node
        if isinstance(node, ast.Lambda):
            fs = self.get_scope(node, f.scope, f.scope.ctx if f.scope else None)
            return self.infer(node.body, fs, node.lineno, depth)
        cp = self.stub_counterpart(node, f.scope)
        if cp is not None and isinstance(cp[0], FUNC_TYPES) and cp[0].returns is not None:
            v = self.infer_annotation(cp[0].returns, cp[1], cp[0].lineno)
            if v:
                return v
        if node.returns is not None:
            v = self.infer_annotation(node.returns, f.scope, node.lineno)
            if v:
                return v
        fs = self.get_scope(node, f.scope, f.scope.ctx)
        rets = []
        is_gen = False
        for sub in _walk_no_scopes(ast.Module(body=node.body, type_ignores=[])):
            if isinstance(sub, (ast.Yield, ast.YieldFrom)):
                is_gen = True
            elif isinstance(sub, ast.Return):
                rets.append(sub)
        if is_gen:
            return [py_instance(types.GeneratorType)]
        if isinstance(node, ast.AsyncFunctionDef):
            return [py_instance(types.CoroutineType)]
        if not rets:
            if (getattr(f.scope.ctx, "path", None) or "").endswith(".pyi"):
                return []
            return [py_instance(type(None))]
        vals = []
        for r in rets:
            if r.value is None:
                vals.append(py_instance(type(None)))
            else:
                vals.extend(self.infer(r.value, fs, r.lineno, depth + 1))
        return vals

    # -- attributes ------------------------------------------------------------

    def class_bases(self, cls):
        res = []
        for base in cls.node.bases:
            for v in self.infer(base, cls.scope, cls.node.lineno):
                if v.kind == "class":
                    res.append(v)
        return res

    def class_members(self, cls, seen=None):
        """Ordered dict name -> Binding for an AstClass, including bases."""
        if seen is None:
            seen = set()
        if id(cls.node) in seen:
            return {}
        seen.add(id(cls.node))
        result = {}
        for base in reversed(self.class_bases(cls)):
            if isinstance(base, AstClass):
                result.update(self.class_members(base, seen))
            elif isinstance(base, PyVal) and base.obj is not object:
                for n in _safe_dir(base.obj):
                    try:
                        result[n] = Binding(n, 0, "py", getattr(base.obj, n), None)
                    except Exception:
                        pass
        cs = self.get_scope(cls.node, cls.scope, cls.scope.ctx)
        for b in cs.bindings():
            result[b.name] = b
        return result

    def self_attrs(self, cls, seen=None):
        """dict name -> [Binding] of attributes assigned through self in methods."""
        top = seen is None
        if top and id(cls.node) in self.selfattr_cache:
            return self.selfattr_cache[id(cls.node)]
        if seen is None:
            seen = set()
        if id(cls.node) in seen:
            return {}
        seen.add(id(cls.node))
        result = {}
        for base in reversed(self.class_bases(cls)):
            if isinstance(base, AstClass):
                for n, bs in self.self_attrs(base, seen).items():
                    result[n] = list(bs)
        cs = self.get_scope(cls.node, cls.scope, cls.scope.ctx)
        methods = [s for s in cls.node.body if isinstance(s, FUNC_TYPES)
                   and "staticmethod" not in _decorator_names(s)]
        methods.sort(key=lambda m: 0 if m.name == "__init__" else 1)
        own = {}
        for meth in methods:
            args = list(getattr(meth.args, "posonlyargs", [])) + list(meth.args.args)
            if not args:
                continue
            selfname = args[0].arg
            fs = self.get_scope(meth, cs, cs.ctx)

            def is_self_attr(t):
                return isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                    and t.value.id == selfname

            def add(t, kind, data, stmt):
                own.setdefault(t.attr, []).append(
                    Binding(t.attr, stmt.lineno, kind, data, fs, t, stmt, cs))

            def add_target(t, value, stmt, path=()):
                if is_self_attr(t):
                    add(t, "assign" if value is not None else "statement", (value, path), stmt)
                elif isinstance(t, (ast.Tuple, ast.List)):
                    for i, e in enumerate(t.elts):
                        add_target(e, value, stmt, path + (i,))

            for sub in _walk_no_scopes(ast.Module(body=meth.body, type_ignores=[])):
                if isinstance(sub, ast.Assign):
                    for t in sub.targets:
                        add_target(t, sub.value, sub)
                elif isinstance(sub, ast.AnnAssign) and is_self_attr(sub.target):
                    add(sub.target, "annassign", (sub.annotation, sub.value), sub)
                elif isinstance(sub, ast.AugAssign):
                    t = sub.target
                    if is_self_attr(t) and t.attr not in own and t.attr not in result:
                        add(t, "statement", None, sub)
                elif isinstance(sub, (ast.For, ast.AsyncFor)):
                    if is_self_attr(sub.target):
                        add(sub.target, "for", (sub.iter, ()), sub)
                elif isinstance(sub, (ast.With, ast.AsyncWith)):
                    for item in sub.items:
                        if is_self_attr(item.optional_vars):
                            add(item.optional_vars, "statement", None, sub)
        for n, bs in own.items():
            result[n] = bs
        if top:
            self.selfattr_cache[id(cls.node)] = result
        return result

    def instance_members(self, cls):
        members = dict(self.class_members(cls))
        for name, bs in self.self_attrs(cls).items():
            old = members.get(name)
            if old is not None and old.kind in ("def", "class"):
                continue
            members[name] = bs[0]
        return members

    def attr_bindings(self, val, name):
        """Bindings defining attribute `name` on val, or None if not source-based."""
        if isinstance(val, AstModule):
            ctx = val.ctx
            if ctx.scope is None:
                return None
            limit = self.import_limits.get(getattr(ctx, "path", None))
            vl = getattr(val, "limit", None)
            if vl is not None and (limit is None or vl < limit):
                limit = vl
            if limit is not None:
                self.limit_hits += 1
                st = self.reach_state(ctx.scope, limit)
                ents = st.get(name) if st else None
                bs = [b for b, _ in ents if b is not None and b.line < limit] if ents else []
                return uniq_bindings(bs) or None
            st = self.reach_state(ctx.scope, INF)
            ents = st.get(name) if st else None
            if ents:
                return uniq_bindings([b for b, _ in ents if b is not None])
            b = ctx.scope.find(name)
            if b is not None:
                return [b]
            return None
        if isinstance(val, AstClass):
            b = self.class_members(val).get(name)
            if b is not None and b.kind in ("def", "class"):
                return [b]
            out = [b] if b is not None else []
            for sb in self.self_attrs(val).get(name, ()):
                if "classmethod" in _decorator_names(sb.scope.node):
                    out.append(sb)
            return out or None
        if isinstance(val, Instance) and isinstance(val.cls, AstClass):
            cm = self.class_members(val.cls).get(name)
            if cm is not None and cm.kind in ("def", "class"):
                return [cm]
            sa = self.self_attrs(val.cls).get(name)
            if sa:
                return sa
            if cm is not None:
                return [cm]
            return None
        return None

    def get_attr(self, val, name):
        try:
            return uniq(self._get_attr(val, name))
        except Exception:
            return []

    def _get_attr(self, val, name):
        if isinstance(val, PyVal):
            obj = val.obj
            if val.kind == "module":
                try:
                    return [PyVal(getattr(obj, name))]
                except AttributeError:
                    m = self._import_real(obj.__name__ + "." + name)
                    return [m] if m is not None else []
            return [PyVal(getattr(obj, name))]
        bs = self.attr_bindings(val, name)
        if bs:
            out = []
            for b in bs:
                out.extend(self.infer_binding(b))
            return out
        if isinstance(val, AstModule):
            if val.ctx.pkg_dir:
                m = self._find_local(val.ctx.pkg_dir, [name])
                if m is not None:
                    return [m]
            src = self.stub_src.get(os.path.abspath(val.ctx.path)) if val.ctx.path else None
            if src is not None:
                pyv = self._load_local(src[0], src[1])
                if pyv is not val:
                    return self._get_attr(pyv, name)
            return []
        if isinstance(val, Instance) and isinstance(val.cls, PyVal):
            return [PyVal(getattr(val.cls.obj, name))]
        if isinstance(val, AstFunc):
            return [PyVal(getattr(types.FunctionType, name))]
        return []

    def attr_entries(self, val):
        """Return list of (name, type, description)."""
        out = []
        if isinstance(val, PyVal):
            obj = val.obj
            names = _safe_dir(obj)
            if val.kind == "module":
                names = [n for n in names if not n.startswith("_")]
            for n in names:
                out.append((n,) + self.describe_py(obj, n))
        elif isinstance(val, AstModule):
            ctx = val.ctx
            seen = {}
            if ctx.scope is not None:
                for b in ctx.scope.bindings():
                    if not b.name.startswith("_"):
                        seen[b.name] = b
            for n, b in seen.items():
                out.append((n,) + self.describe_binding(b))
        elif isinstance(val, AstClass):
            for n, b in self.class_members(val).items():
                out.append((n,) + self.describe_binding(b))
        elif isinstance(val, Instance):
            if isinstance(val.cls, AstClass):
                for n, b in self.instance_members(val.cls).items():
                    out.append((n,) + self.describe_binding(b))
            elif isinstance(val.cls, PyVal):
                obj = val.cls.obj
                for n in _safe_dir(obj):
                    out.append((n,) + self.describe_py(obj, n))
        elif isinstance(val, AstFunc):
            for n in _safe_dir(types.FunctionType):
                out.append((n,) + self.describe_py(types.FunctionType, n))
        return out

    # -- descriptions -------------------------------------------------------

    def describe_py(self, obj, name):
        try:
            v = PyVal(getattr(obj, name))
        except Exception:
            return ("statement", "statement")
        return describe_val(name, v)

    def describe_binding(self, b):
        name = b.name
        if b.kind == "param":
            return ("param", "param %s" % name)
        if b.kind == "def":
            return ("function", "def %s(...)" % name)
        if b.kind == "class":
            return ("class", "class %s" % name)
        if b.kind == "import":
            return ("module", "module %s" % name)
        vs = self.infer_binding(b)
        return describe_val(name, vs[0] if vs else None)


def uniq_bindings(bs):
    seen = set()
    out = []
    for b in bs:
        if id(b) not in seen:
            seen.add(id(b))
            out.append(b)
    return out


def describe_val(name, v):
    if v is None:
        return ("statement", "statement")
    if v.kind == "module":
        return ("module", "module %s" % name)
    if v.kind == "class":
        return ("class", "class %s" % name)
    if v.kind == "function":
        return ("function", "def %s(...)" % name)
    if v.kind == "instance":
        tn = v.type_name()
        if tn:
            return ("instance", "instance of %s" % tn)
    return ("statement", "statement")


def _safe_dir(obj):
    try:
        return [n for n in dir(obj) if isinstance(n, str)]
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Cursor context
# ---------------------------------------------------------------------------

def in_string_or_comment(before):
    i = 0
    n = len(before)
    quote = None
    while i < n:
        c = before[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if before.startswith(quote, i):
                i += len(quote)
                quote = None
                continue
            i += 1
            continue
        if c == "#":
            return True
        if c in "\"'":
            if before.startswith(c * 3, i):
                quote = c * 3
                i += 3
            else:
                quote = c
                i += 1
            continue
        i += 1
    return quote is not None


def _match_string_start(s, q):
    ch = s[q]
    if q >= 2 and s[q - 2:q + 1] == ch * 3:
        k = s.rfind(ch * 3, 0, q - 2)
        return k if k >= 0 else None
    k = q - 1
    while k >= 0:
        if s[k] == ch:
            bs = 0
            m = k - 1
            while m >= 0 and s[m] == "\\":
                bs += 1
                m -= 1
            if bs % 2 == 0:
                return k
        k -= 1
    return None


def _match_open(s, close_idx):
    pairs = {")": "(", "]": "[", "}": "{"}
    stack = []
    k = close_idx
    while k >= 0:
        c = s[k]
        if c in pairs:
            stack.append(pairs[c])
        elif c in "([{":
            if not stack or stack[-1] != c:
                return None
            stack.pop()
            if not stack:
                return k
        elif c in "\"'":
            st = _match_string_start(s, k)
            if st is None:
                return None
            k = st
        k -= 1
    return None


def scan_receiver(s, end):
    """Return start index of the primary expression ending at s[end]."""
    j = end
    while j > 0:
        c = s[j - 1]
        if _is_ident_char(c):
            while j > 0 and _is_ident_char(s[j - 1]):
                j -= 1
        elif c in ")]}":
            k = _match_open(s, j - 1)
            if k is None:
                return None
            j = k
            if c in ")]" and j > 0 and (_is_ident_char(s[j - 1]) or s[j - 1] in ")]}\"'"):
                continue
        elif c in "\"'":
            k = _match_string_start(s, j - 1)
            if k is None:
                return None
            j = k
            while j > 0 and s[j - 1] in "rRbBfFuU":
                j -= 1
        else:
            break
        while j > 0 and s[j - 1] in " \t":
            j -= 1
        if j > 0 and s[j - 1] == ".":
            j -= 1
            while j > 0 and s[j - 1] in " \t":
                j -= 1
            continue
        break
    return j


# ---------------------------------------------------------------------------
# Scope location
# ---------------------------------------------------------------------------

def _scope_children(stmts):
    """Yield def/class nodes in statements (not descending into them)."""
    for s in stmts:
        if isinstance(s, FUNC_TYPES + (ast.ClassDef,)):
            yield s
            continue
        for field in ("body", "orelse", "finalbody"):
            sub = getattr(s, field, None)
            if isinstance(sub, list):
                for x in _scope_children(sub):
                    yield x
        for h in getattr(s, "handlers", []) or []:
            for x in _scope_children(h.body):
                yield x
        for case in getattr(s, "cases", []) or []:
            for x in _scope_children(case.body):
                yield x


def _contains(node, L, col, cur_indent, lines):
    if not node.body:
        return False
    b0 = node.body[0]
    if L < node.lineno:
        return False
    if L == node.lineno:
        # single-line body, e.g. "def f(): return x"
        if not (b0.lineno == L and col >= b0.col_offset):
            return False
    elif L < b0.lineno:
        # between header and body (header continuation or blank lines)
        hdr_end = None
        # only inside if past the header (header lines end before body)
        last_hdr = b0.lineno
        for d in getattr(node, "decorator_list", []):
            pass
        if hdr_end is None and L < last_hdr:
            # Is the line part of the signature? Treat lines with indent > def as inside.
            if cur_indent <= node.col_offset:
                return False
    end = getattr(node, "end_lineno", None) or node.lineno
    if L <= end:
        return True
    # after the end of the node: inside if all lines in between are blank or
    # indented deeper, and the cursor indentation is deeper.
    if cur_indent <= node.col_offset:
        return False
    for k in range(end, L - 1):
        t = lines[k]
        if not t.strip() or t.strip().startswith("#"):
            continue
        if len(_indent_of(t)) <= node.col_offset:
            return False
    return True


def find_scope_chain(an, ctx, L, col, lines):
    line_text = lines[L - 1]
    stripped = line_text.lstrip()
    if stripped.strip():
        cur_indent = len(line_text) - len(stripped)
    else:
        cur_indent = col
    scope = ctx.scope
    node = ctx.tree
    while True:
        found = None
        for child in _scope_children(getattr(node, "body", [])):
            if _contains(child, L, col, cur_indent, lines):
                found = child
        if found is None:
            break
        scope = an.get_scope(found, scope, ctx)
        node = found
    return scope


# ---------------------------------------------------------------------------
# Completion
# ---------------------------------------------------------------------------

def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    if SETTINGS.get("case_insensitive", True):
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
    name, is_kw = item[0], item[3]
    if is_kw:
        group = 3
    elif name.startswith("__") and name.endswith("__") and len(name) > 4:
        group = 2
    elif name.startswith("_"):
        group = 1
    else:
        group = 0
    return (group, name.lower(), name)


def complete(path, line, col, fuzzy, project=None):
    if not os.path.exists(path) or not os.path.isfile(path):
        raise SithError("file not found or not a regular file: %s" % path)
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise SithError("cannot read file: %s" % e)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SithError("file is not valid UTF-8")
    if text.startswith("﻿"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if line < 1 or line > len(lines):
        raise SithError("line out of range")
    line_text = lines[line - 1]
    if col < 0 or col > len(line_text):
        raise SithError("column out of range")

    before = line_text[:col]
    root = os.path.abspath(project) if project else os.path.dirname(os.path.abspath(path))
    an = Analyzer(root)
    tree = robust_parse(text, line)
    an.register_expr_guards(tree)
    ctx = ModuleCtx(an, os.path.abspath(path), tree, root, None, text)
    an.local_cache[(os.path.abspath(path), None)] = AstModule(ctx)

    if in_string_or_comment(before) or _in_multiline_string(tree, line, col):
        return []

    i = col
    while i > 0 and _is_ident_char(before[i - 1]):
        i -= 1
    prefix = before[i:]
    if prefix and prefix[0].isdigit():
        return []

    imp = import_context(lines, line, before, i)
    if imp is not None:
        results = [r for r in import_completions(an, ctx, imp)
                   if matches(r[0], prefix, fuzzy)]
        return _complete_out(results, prefix, False)

    scope = find_scope_chain(an, ctx, line, col, lines)

    j = i
    while j > 0 and before[j - 1] in " \t":
        j -= 1
    results = []  # (name, type, desc, is_kw)
    if j > 0 and before[j - 1] == ".":
        dot = j - 1
        start = scan_receiver(before, dot)
        if start is None:
            return []
        expr_text = before[start:dot].strip()
        if not expr_text or expr_text[0].isdigit() or expr_text.endswith("."):
            return []
        try:
            expr = ast.parse(expr_text, mode="eval").body
        except SyntaxError:
            return []
        vals = _infer_receiver(an, expr, scope, line)
        if not vals:
            ent = ns_lookup_expr(expr) if isinstance(expr, (ast.Name, ast.Attribute)) else None
            if ent is None:
                return []
            ot = ns_type(ent)
            for aname in ns_attributes(ent):
                if matches(aname, prefix, fuzzy):
                    results.append((aname, ot, "%s (runtime)" % ot, False))
            return _complete_out(results, prefix)
        entries = []
        for val in vals:
            entries.extend(an.attr_entries(val))
        seen = {}
        for name, typ, desc in entries:
            if not matches(name, prefix, fuzzy):
                continue
            if name in seen:
                idx = seen[name]
                old = results[idx]
                if (old[1], old[2]) == (typ, desc) and typ != "instance":
                    continue
                # Name contributed by several union members: merge into a
                # single candidate (function wins, otherwise a statement).
                if old[1] == "function":
                    continue
                if typ == "function":
                    results[idx] = (name, typ, desc, False)
                else:
                    results[idx] = (name, "statement", "statement", False)
                continue
            seen[name] = len(results)
            results.append((name, typ, desc, False))
    else:
        if j > 0 and _is_ident_char(before[j - 1]) and before[j:i].strip() == "" and j != i:
            # e.g. "import os" + space: still plain name completion
            pass
        names = {}
        s = scope
        first = True
        while s is not None:
            if first or s.kind != "class":
                local = {}
                for b in s.bindings():
                    if b.line <= line:
                        local[b.name] = b
                for n, b in local.items():
                    names.setdefault(n, b)
            first = False
            s = s.parent
        for name, b in names.items():
            if name in KEYWORD_SET or not matches(name, prefix, fuzzy):
                continue
            typ, desc = an.describe_binding(b)
            results.append((name, typ, desc, False))
        for name in _safe_dir(builtins):
            if name in names or name in KEYWORD_SET or not matches(name, prefix, fuzzy):
                continue
            typ, desc = an.describe_py(builtins, name)
            results.append((name, typ, desc, False))
        static = set(names) | set(_safe_dir(builtins)) | KEYWORD_SET
        for name, ent in ns_names():
            if name in static or not matches(name, prefix, fuzzy):
                continue
            t = ns_type(ent)
            results.append((name, t, "%s (runtime)" % t, False))
        for kw in KEYWORDS:
            if matches(kw, prefix, fuzzy):
                results.append((kw, "keyword", kw, True))

    return _complete_out(results, prefix)


def _complete_out(results, prefix, brackets=True):
    results.sort(key=sort_key)
    out = []
    plen = len(prefix)
    for name, typ, desc, _ in results:
        comp = name[plen:]
        if brackets and SETTINGS.get("add_bracket") and typ in ("function", "class"):
            comp += "("
        out.append({"name": name, "complete": comp, "type": typ,
                    "description": desc})
    return out


# ---------------------------------------------------------------------------
# Interpreter namespaces
# ---------------------------------------------------------------------------

def ns_names():
    """(name, entry) pairs from all namespaces; first match wins."""
    out = []
    seen = set()
    for ns in NAMESPACES or []:
        for name, ent in ns.items():
            if name in seen:
                continue
            seen.add(name)
            out.append((name, ent))
    return out


def ns_lookup(name):
    for ns in NAMESPACES or []:
        if name in ns:
            return ns[name]
    return None


def ns_type(ent):
    t = ent.get("type") if isinstance(ent, dict) else None
    return t if isinstance(t, str) and t else "statement"


def ns_attributes(ent):
    attrs = ent.get("attributes") if isinstance(ent, dict) else None
    if not isinstance(attrs, list):
        return []
    out = []
    for a in attrs:
        if isinstance(a, str) and a not in out:
            out.append(a)
    return out


def ns_lookup_expr(expr):
    """Namespace entry for a Name, or a pseudo-entry for Name.attr chains."""
    if isinstance(expr, ast.Name):
        return ns_lookup(expr.id)
    if isinstance(expr, ast.Attribute):
        base = ns_lookup_expr(expr.value)
        if base is not None and expr.attr in ns_attributes(base):
            return {"type": "statement"}
    return None


def ns_definition(name, ent, full=None):
    t = ns_type(ent)
    if full is None:
        orig = ent.get("name") if isinstance(ent.get("name"), str) and ent.get("name") else name
        mod = ent.get("module") if isinstance(ent.get("module"), str) else ""
        full = "%s.%s" % (mod, orig) if mod else orig
    doc = ent.get("value") if isinstance(ent.get("value"), str) else ""
    return {"name": name, "type": t, "full_name": full, "module_path": "",
            "line": 0, "column": 0, "description": "%s (runtime)" % t,
            "docstring": doc}


def ns_fallback_defs(path, line, col):
    """Namespace-derived definitions for the name at the cursor."""
    if not NAMESPACES:
        return []
    try:
        text, lines = read_source(path)
    except SithError:
        return []
    if line < 1 or line > len(lines):
        return []
    lt = lines[line - 1]
    w = _word_at(lt, col)
    if w is None:
        return []
    a, e, word = w
    if word[0].isdigit() or word in KEYWORD_SET:
        return []
    j = a
    while j > 0 and lt[j - 1] in " \t":
        j -= 1
    if j > 0 and lt[j - 1] == ".":
        start = scan_receiver(lt, j - 1)
        if start is None:
            return []
        rtext = lt[start:j - 1].strip()
        try:
            expr = ast.parse(rtext, mode="eval").body
        except SyntaxError:
            return []
        base = ns_lookup_expr(expr) if isinstance(expr, (ast.Name, ast.Attribute)) else None
        if base is None or word not in ns_attributes(base):
            return []
        bfull = rtext.replace(" ", "")
        return [ns_definition(word, {"type": ns_type(base)}, bfull + "." + word)]
    ent = ns_lookup(word)
    if ent is None:
        return []
    return [ns_definition(word, ent)]


def load_namespaces(path):
    try:
        with open(path, "rb") as f:
            data = json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError) as e:
        raise SithError("cannot read namespaces file: %s" % e)
    if not isinstance(data, list):
        raise SithError("namespaces file must contain a JSON array")
    out = []
    for ns in data:
        if not isinstance(ns, dict):
            raise SithError("each namespace must be a JSON object")
        clean = {}
        for k, v in ns.items():
            if not isinstance(v, dict):
                raise SithError("namespace value for %r must be an object" % k)
            if "type" in v and not isinstance(v["type"], str):
                raise SithError("namespace type for %r must be a string" % k)
            clean[k] = v
        out.append(clean)
    return out


_RE_IMPORT = _re.compile(r"^\s*import\s+(.*)$")
_RE_FROM_MOD = _re.compile(r"^\s*from\s*(\.*)\s*([\w.]*)$")
_RE_FROM_NAMES = _re.compile(r"^\s*from\s*(\.*)\s*([\w.]*)\s+import(\s+.*|\s*\(.*)$")
_RE_FROM_PAREN = _re.compile(r"^\s*from\s*(\.*)\s*([\w.]*)\s+import\s*\(")


def import_context(lines, line, before, pstart):
    """Detect an import statement context at the cursor.

    Returns ("modules", level, [parts]) for module-name completion or
    ("names", level, module) for ``from X import`` name completion, or None.
    """
    head = before[:pstart]
    m = _RE_FROM_NAMES.match(before)
    if m:
        rest = m.group(3)
        seg = rest.split(",")[-1]
        if _re.search(r"\bas\b", seg):
            return ("none", 0)
        if "." in seg or ")" in rest:
            return None
        return ("names", len(m.group(1)), m.group(2))
    m = _RE_FROM_MOD.match(before)
    if m and (m.group(1) or before.lstrip().startswith("from ")):
        if before.strip() == "from" or (not m.group(1) and not _re.match(r"^\s*from\s", before)):
            return None
        dotted = m.group(2)
        parts = dotted.split(".")
        return ("modules", len(m.group(1)), parts[:-1])
    m = _RE_IMPORT.match(before)
    if m:
        seg = m.group(1).split(",")[-1]
        if _re.search(r"\bas\b", seg):
            return ("none", 0)
        if "(" in m.group(1):
            return None
        seg = seg.strip()
        if seg and not _re.match(r"^[\w.]*$", seg):
            return None
        parts = seg.split(".")
        return ("modules", 0, parts[:-1])
    # multi-line parenthesized ``from X import (``
    if not head.strip() or head.rstrip().endswith(","):
        if ")" in before:
            return None
        for k in range(line - 1, max(0, line - 40), -1):
            txt = lines[k - 1]
            if ")" in txt:
                return None
            pm = _RE_FROM_PAREN.match(txt)
            if pm:
                return ("names", len(pm.group(1)), pm.group(2))
            if not txt.strip() or txt.rstrip().endswith(",") or txt.rstrip().endswith("("):
                continue
            if _re.match(r"^\s*[\w\s,]*$", txt):
                continue
            return None
    return None


def _is_ns_dir(path, depth=0):
    try:
        entries = os.listdir(path)
    except OSError:
        return False
    for e in entries:
        full = os.path.join(path, e)
        if e.endswith(".py") and os.path.isfile(full):
            return True
    if depth < 3:
        for e in entries:
            full = os.path.join(path, e)
            if e.isidentifier() and e != "__pycache__" and os.path.isdir(full) and \
                    _is_ns_dir(full, depth + 1):
                return True
    return False


def _dir_modules(path):
    out = []
    try:
        entries = sorted(os.listdir(path))
    except OSError:
        return out
    for e in entries:
        full = os.path.join(path, e)
        if e.endswith(".py") and os.path.isfile(full):
            stem = e[:-3]
            if stem.isidentifier() and stem != "__init__" and not keyword.iskeyword(stem):
                out.append(stem)
        elif os.path.isdir(full) and e.isidentifier() and e != "__pycache__" and \
                not keyword.iskeyword(e):
            if os.path.isfile(os.path.join(full, "__init__.py")) or _is_ns_dir(full):
                out.append(e)
    return out


def _submodule_names(an, mod):
    if isinstance(mod, AstModule):
        d = mod.ctx.pkg_dir
        return _dir_modules(d) if d else []
    if isinstance(mod, PyVal) and mod.kind == "module":
        paths = getattr(mod.obj, "__path__", None)
        if paths:
            try:
                import pkgutil
                return sorted({m.name for m in pkgutil.iter_modules(list(paths))})
            except Exception:
                return []
        out = []
        for n in _safe_dir(mod.obj):
            try:
                if inspect.ismodule(getattr(mod.obj, n)) and not n.startswith("_"):
                    out.append(n)
            except Exception:
                pass
        return out
    return []


def import_completions(an, ctx, imp):
    out = {}

    def add_mod(n):
        if n not in out:
            out[n] = (n, "module", "module %s" % n, False)

    kind, level = imp[0], imp[1]
    if kind == "none":
        return []
    if kind == "modules":
        parts = imp[2]
        if level:
            base = an.resolve_module(".".join(parts), level, ctx) if parts else \
                an.resolve_module("", level, ctx)
            if base is None:
                return []
            for n in _submodule_names(an, base):
                add_mod(n)
            return list(out.values())
        if parts:
            base = an.resolve_module(".".join(parts), 0, ctx)
            if base is None:
                return []
            for n in _submodule_names(an, base):
                add_mod(n)
            return list(out.values())
        for sroot in an.search_roots:
            for n in _dir_modules(sroot):
                add_mod(n)
        for n in STDLIB_NAMES:
            add_mod(n)
        return list(out.values())
    modname = imp[2]
    if not modname and not level:
        return []
    mod = an.resolve_module(modname, level, ctx)
    if mod is None:
        return []
    has_all = _has_all(an, mod)
    for n in an.star_names(mod):
        if n in out:
            continue
        if isinstance(mod, PyVal):
            try:
                t, d = an.describe_py(mod.obj, n)
            except Exception:
                t, d = "statement", "statement"
            out[n] = (n, t, d, False)
        else:
            b = mod.ctx.scope.find(n) if mod.ctx.scope is not None else None
            if b is not None:
                t, d = an.describe_binding(b)
            elif mod.ctx.pkg_dir and an._find_local(mod.ctx.pkg_dir, [n]) is not None:
                t, d = "module", "module %s" % n
            else:
                t, d = "statement", "statement"
            out[n] = (n, t, d, False)
    if not has_all:
        for n in _submodule_names(an, mod):
            if not n.startswith("_"):
                add_mod(n)
    return list(out.values())


def _has_all(an, mod):
    if isinstance(mod, PyVal):
        return isinstance(getattr(mod.obj, "__all__", None), (list, tuple))
    if isinstance(mod, AstModule) and mod.ctx.scope is not None:
        b = mod.ctx.scope.find("__all__")
        if b is not None and b.kind == "assign":
            value, path = b.data
            return not path and isinstance(value, (ast.List, ast.Tuple))
    return False


def _infer_receiver(an, expr, scope, line):
    return an.infer(expr, scope, line)


def _in_multiline_string(tree, line, col):
    for node in ast.walk(tree):
        if isinstance(node, (ast.Constant, ast.JoinedStr)) and \
                (isinstance(node, ast.JoinedStr) or isinstance(node.value, (str, bytes))):
            end = getattr(node, "end_lineno", None)
            if end is None or end == node.lineno:
                continue
            if (node.lineno, node.col_offset) < (line, col) < (end, node.end_col_offset):
                return True
    return False


# ---------------------------------------------------------------------------
# Definitions (infer / goto)
# ---------------------------------------------------------------------------

class NotAName(Exception):
    pass


def _norm_code(txt):
    txt = _re.sub(r"#[^\n]*", " ", txt)
    return _re.sub(r"\s+", " ", txt).strip()


def find_counterpart(an, node, scope, pctx):
    """Find the def/class matching (node, scope) by qualified name in pctx."""
    chain = [node.name]
    s = scope
    while s is not None and s.kind != "module":
        nm = getattr(s.node, "name", None)
        if nm is None or not isinstance(s.node, ast.ClassDef):
            return None
        chain.append(nm)
        s = s.parent
    chain.reverse()
    if pctx is None or pctx.tree is None:
        return None
    pscope = pctx.scope
    body = pctx.tree.body
    found = None
    for i, nm in enumerate(chain):
        found = None
        for st in body:
            if isinstance(st, FUNC_TYPES + (ast.ClassDef,)) and st.name == nm:
                if found is None or "overload" not in _decorator_names(st):
                    found = st
        if found is None:
            return None
        if i < len(chain) - 1:
            if not isinstance(found, ast.ClassDef):
                return None
            pscope = an.get_scope(found, pscope, pctx)
            body = found.body
    if isinstance(node, ast.ClassDef) != isinstance(found, ast.ClassDef):
        return None
    return found, pscope


class DefBuilder(object):
    def __init__(self, an, follow=False):
        self.an = an
        self.follow = follow
        self.relocate = True
        self._following = set()

    # -- import following ----------------------------------------------------

    def _follow_targets(self, b):
        """Resolve one import step of binding b.

        Returns a list of bindings / values, or None when unresolvable."""
        an = self.an
        k = b.kind
        if k == "star":
            mod, name = b.data
            bs = an.attr_bindings(mod, name)
            return list(bs) if bs else None
        ctx = b.scope.ctx
        if k == "import":
            alias = b.data
            name = alias.name if alias.asname else alias.name.split(".")[0]
            m = an.resolve_module(name, 0, ctx)
            return [m] if isinstance(m, AstModule) else None
        if k == "importfrom":
            stmt, alias = b.data
            mod = an.resolve_module(stmt.module or "", stmt.level, ctx)
            if not isinstance(mod, AstModule):
                return None
            bs = an.attr_bindings(mod, alias.name)
            if bs:
                return list(bs)
            full = ((stmt.module + ".") if stmt.module else "") + alias.name
            m = an.resolve_module(full, stmt.level, ctx)
            return [m] if isinstance(m, AstModule) else None
        return None

    def _follow_defs(self, b):
        """Follow binding b to its final definitions; None if unresolvable."""
        if b.kind not in ("import", "importfrom", "star"):
            return self._plain_binding(b)
        key = id(b)
        if key in self._following or len(self._following) > 100:
            return None
        self._following.add(key)
        try:
            targets = self._follow_targets(b)
            if not targets:
                return None
            out = []
            for t in targets:
                if isinstance(t, Binding):
                    r = self._follow_defs(t)
                    if r is None:
                        return None
                    out.extend(r)
                else:
                    out.append(self.from_val(t))
            return out
        finally:
            self._following.discard(key)

    # -- helpers -----------------------------------------------------------

    def module_name(self, ctx):
        p = ctx.path or ctx.pkg_dir
        if not p:
            return ""
        base = self.an.root
        in_root = self.an._within(p, base)
        pkg_base = None
        for sroot in getattr(self.an, "search_roots", ()):
            if not self.an._within(p, sroot) or \
                    os.path.normcase(os.path.abspath(p)) == \
                    os.path.normcase(os.path.abspath(sroot)):
                continue
            # A package directory used as a search root would name the
            # package's own modules without their package prefix (and the
            # package itself as ""); prefer a non-package root.
            if os.path.isfile(os.path.join(sroot, "__init__.py")):
                if pkg_base is None or len(sroot) > len(pkg_base):
                    pkg_base = sroot
                continue
            if len(sroot) > len(base) or not in_root:
                base = sroot
                in_root = True
        if not in_root and pkg_base is not None:
            base = pkg_base
        rel = os.path.relpath(p, base)
        if rel.startswith(".."):
            rel = os.path.basename(p)
        if rel.endswith(".pyi"):
            rel = rel[:-4]
            if rel.replace("\\", "/").startswith("stubs/"):
                rel = rel[6:]
        elif rel.endswith(".py"):
            rel = rel[:-3]
        parts = [x for x in rel.replace("\\", "/").split("/") if x and x != "."]
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        return ".".join(parts)

    def module_path(self, ctx):
        p = ctx.path or ctx.pkg_dir
        if not p:
            return ""
        rel = os.path.relpath(p, self.an.root)
        if rel.startswith(".."):
            return os.path.abspath(p).replace(os.sep, "/")
        return rel.replace(os.sep, "/")

    def qual(self, scope, name):
        parts = [name]
        s = scope
        while s is not None and s.kind != "module":
            parts.append(getattr(s.node, "name", None) or "<lambda>")
            s = s.parent
        ctx = scope.ctx if scope is not None else None
        mod = self.module_name(ctx) if ctx is not None else ""
        if mod:
            parts.append(mod)
        return ".".join(reversed(parts))

    def name_col(self, ctx, node, kw):
        line = ctx.lines[node.lineno - 1] if 0 < node.lineno <= len(ctx.lines) else ""
        m = _re.compile(r"\b%s\s+(%s)\b" % (kw, _re.escape(node.name))).search(
            line, node.col_offset)
        if m:
            return node.lineno, m.start(1)
        # header may span lines (decorators handled by lineno already)
        for k in range(node.lineno, min(node.lineno + 3, len(ctx.lines))):
            m = _re.compile(r"\b%s\s+(%s)\b" % (kw, _re.escape(node.name))).search(ctx.lines[k])
            if m:
                return k + 1, m.start(1)
        return node.lineno, node.col_offset

    def stmt_text(self, ctx, stmt):
        if stmt is None:
            return ""
        simple = not hasattr(stmt, "body") and not isinstance(stmt, ast.match_case)
        if simple:
            seg = None
            try:
                seg = ast.get_source_segment(ctx.src, stmt)
            except Exception:
                seg = None
            if seg:
                return _norm_code(seg)
        ln = getattr(stmt, "lineno", None) or getattr(getattr(stmt, "pattern", None), "lineno", 0)
        if 0 < ln <= len(ctx.lines):
            return _norm_code(ctx.lines[ln - 1])
        return ""

    def base(self, name, typ, full, path, line, col, desc, doc):
        return {"name": name, "type": typ, "full_name": full, "module_path": path,
                "line": line, "column": col, "description": desc, "docstring": doc or ""}

    # -- from values ---------------------------------------------------------

    def _counterpart(self, node, scope):
        """For a def/class in a stub, the matching (node, scope) in the .py source."""
        ctx = scope.ctx if scope is not None else None
        path = getattr(ctx, "path", None)
        if not path or not path.endswith(".pyi"):
            return None
        src = self.an.stub_src.get(os.path.abspath(path))
        if not src:
            return None
        try:
            pyv = self.an._load_local(src[0], src[1])
        except Exception:
            return None
        return find_counterpart(self.an, node, scope, pyv.ctx)

    def _relocate(self, d, node, scope):
        cp = self._counterpart(node, scope)
        if cp is None:
            return d
        pnode, pscope = cp
        if isinstance(pnode, ast.ClassDef):
            d2 = self.class_def(self.an.class_val(pnode, pscope))
        else:
            d2 = self.func_def(pnode, pscope)
        for k in ("module_path", "line", "column", "full_name"):
            d[k] = d2[k]
        if not d.get("docstring"):
            d["docstring"] = d2.get("docstring", "")
        return d

    def func_def(self, node, scope):
        if not isinstance(node, ast.Lambda) and self.relocate:
            return self._relocate(self._func_def(node, scope), node, scope)
        return self._func_def(node, scope)

    def _func_def(self, node, scope):
        ctx = scope.ctx
        if isinstance(node, ast.Lambda):
            return self.base("<lambda>", "function", self.qual(scope, "<lambda>"),
                             self.module_path(ctx), node.lineno, node.col_offset,
                             "lambda", "")
        line, col = self.name_col(ctx, node, "def")
        try:
            params = ast.unparse(node.args)
        except Exception:
            params = ""
        return self.base(node.name, "function", self.qual(scope, node.name),
                         self.module_path(ctx), line, col,
                         "def %s(%s)" % (node.name, params), ast.get_docstring(node) or "")

    def class_def(self, cls):
        if self.relocate:
            return self._relocate(self._class_def(cls), cls.node, cls.scope)
        return self._class_def(cls)

    def _class_def(self, cls):
        node, scope = cls.node, cls.scope
        ctx = scope.ctx
        line, col = self.name_col(ctx, node, "class")
        return self.base(node.name, "class", self.qual(scope, node.name),
                         self.module_path(ctx), line, col, "class %s" % node.name,
                         ast.get_docstring(node) or "")

    def module_def(self, mv):
        ctx = mv.ctx
        name = self.module_name(ctx)
        short = name.split(".")[-1] if name else ""
        doc = ""
        if ctx.tree is not None:
            try:
                doc = ast.get_docstring(ctx.tree) or ""
            except Exception:
                doc = ""
        return self.base(short, "module", name, self.module_path(ctx), 1, 0,
                         "module %s" % short, doc)

    def py_def(self, obj, kind):
        if kind == "module":
            name = getattr(obj, "__name__", "")
            return self.base(name.split(".")[-1], "module", name, "", 0, 0,
                             "module %s" % name.split(".")[-1], "")
        if kind == "class":
            name = getattr(obj, "__name__", "")
            mod = getattr(obj, "__module__", "builtins") or "builtins"
            q = getattr(obj, "__qualname__", name)
            return self.base(name, "class", "%s.%s" % (mod, q), "", 0, 0,
                             "class %s" % name, "")
        if kind == "function":
            name = getattr(obj, "__name__", "") or ""
            mod = getattr(obj, "__module__", None)
            if mod is None:
                s = getattr(obj, "__self__", None)
                mod = getattr(s, "__name__", None) if inspect.ismodule(s) else None
                if mod is None and s is not None:
                    mod = getattr(type(s), "__module__", "builtins")
            q = getattr(obj, "__qualname__", name) or name
            try:
                sig = str(inspect.signature(obj))
            except Exception:
                sig = "(...)"
            return self.base(name, "function", "%s.%s" % (mod or "builtins", q), "", 0, 0,
                             "def %s%s" % (name, sig), "")
        tp = type(obj)
        return self.instance_py(tp)

    def instance_py(self, tp):
        if tp is type(None):
            return self.base("None", "instance", "builtins.None", "", 0, 0,
                             "instance of None", "")
        name = getattr(tp, "__name__", "")
        mod = getattr(tp, "__module__", "builtins") or "builtins"
        q = getattr(tp, "__qualname__", name)
        return self.base(name, "instance", "%s.%s" % (mod, q), "", 0, 0,
                         "instance of %s" % name, "")

    def from_val(self, v):
        if isinstance(v, Instance):
            c = v.cls
            if isinstance(c, AstClass):
                d = self.class_def(c)
                d["type"] = "instance"
                d["description"] = "instance of %s" % c.node.name
                return d
            if isinstance(c, PyVal):
                return self.instance_py(c.obj)
            return None
        if isinstance(v, AstClass):
            return self.class_def(v)
        if isinstance(v, AstFunc):
            return self.func_def(v.node, v.scope)
        if isinstance(v, AstModule):
            return self.module_def(v)
        if isinstance(v, UnknownModule):
            return self.base(v.name.split(".")[-1], "module", v.name, "", 0, 0,
                             "module %s" % v.name, "")
        if isinstance(v, PyVal):
            return self.py_def(v.obj, v.kind)
        return None

    # -- from bindings ------------------------------------------------------

    def from_binding(self, b):
        if self.follow and b.kind in ("import", "importfrom", "star"):
            r = self._follow_defs(b)
            if r:
                return r
            if b.kind != "star":
                return self._plain_binding(b)
        return self._plain_binding(b)

    def _plain_binding(self, b):
        k = b.kind
        if k in ("builtin", "py"):
            return [self.from_val(PyVal(b.data))]
        if k == "def":
            return [self.func_def(b.data, b.scope)]
        if k == "class":
            return [self.class_def(self.an.class_val(b.data, b.scope))]
        if k == "star":
            mod, name = b.data
            bs = self.an.attr_bindings(mod, name)
            if bs:
                out = []
                for x in bs:
                    out.extend(self.from_binding(x))
                return out
            return [self.from_val(v) for v in self.an.get_attr(mod, name)]
        ctx = b.scope.ctx
        node = b.node
        line, col = b.line, 0
        if node is not None:
            line = getattr(node, "lineno", line)
            col = getattr(node, "col_offset", 0)
        if isinstance(node, ast.Attribute):
            line = node.end_lineno
            col = node.end_col_offset - len(node.attr)
        elif isinstance(node, ast.alias):
            text = ctx.lines[line - 1] if 0 < line <= len(ctx.lines) else ""
            if node.asname:
                m = _re.compile(r"\bas\s+(%s)\b" % _re.escape(node.asname)).search(text, col)
                if m:
                    col = m.start(1)
        elif isinstance(node, ast.ExceptHandler):
            text = ctx.lines[line - 1] if 0 < line <= len(ctx.lines) else ""
            m = _re.compile(r"\bas\s+(%s)\b" % _re.escape(b.name)).search(text, col)
            if m:
                col = m.start(1)
        full = self.qual(b.owner, b.name)
        if k == "param":
            return [self.base(b.name, "param", full, self.module_path(ctx), line, col,
                              "param %s" % b.name, "")]
        if k in ("import", "importfrom"):
            typ = "module"
            try:
                vals = self.an.infer_binding(b)
            except Exception:
                vals = []
            if vals:
                typ = describe_val(b.name, vals[0])[0]
            return [self.base(b.name, typ, full, self.module_path(ctx), line, col,
                              self.stmt_text(ctx, b.stmt), "")]
        return [self.base(b.name, "statement", full, self.module_path(ctx), line, col,
                          self.stmt_text(ctx, b.stmt), "")]


def finalize(defs):
    seen = set()
    out = []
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


def _word_at(line_text, col):
    n = len(line_text)
    if col < n and _is_ident_char(line_text[col]):
        s = col
    elif col > 0 and col - 1 < n and _is_ident_char(line_text[col - 1]):
        s = col - 1
    else:
        return None
    a = s
    while a > 0 and _is_ident_char(line_text[a - 1]):
        a -= 1
    e = s
    while e < n and _is_ident_char(line_text[e]):
        e += 1
    return a, e, line_text[a:e]


def _find_target(tree, lines, line, col):
    line_text = lines[line - 1]
    w = _word_at(line_text, col)
    if w is not None:
        a, e, word = w
        parents = {}
        for node in ast.walk(tree):
            for ch in ast.iter_child_nodes(node):
                parents[id(ch)] = node
        for node in ast.walk(tree):
            ln = getattr(node, "lineno", None)
            if isinstance(node, ast.Name) and ln == line and node.col_offset == a \
                    and node.id == word:
                return ("name", node, parents)
            if isinstance(node, ast.Attribute) and node.end_lineno == line and \
                    node.end_col_offset == e and node.attr == word:
                return ("attr", node, parents)
            if isinstance(node, ast.arg) and ln == line and node.col_offset == a and \
                    node.arg == word:
                return ("arg", node, parents)
            if isinstance(node, (FUNC_TYPES + (ast.ClassDef,))) and node.name == word:
                kw = "class" if isinstance(node, ast.ClassDef) else "def"
                for k in range(node.lineno, min(node.lineno + 3, len(lines) + 1)):
                    m = _re.compile(r"\b%s\s+(%s)\b" % (kw, _re.escape(word))).search(lines[k - 1])
                    if m:
                        if k == line and m.start(1) == a:
                            return ("def", node, parents)
                        break
            if isinstance(node, ast.keyword) and node.arg == word and ln == line and \
                    node.col_offset == a:
                return ("kwarg", node, parents)
            if isinstance(node, ast.alias) and ln == line and \
                    node.col_offset <= a and e <= node.end_col_offset:
                return ("alias", node, parents, a, word)
            if isinstance(node, ast.ImportFrom) and ln == line and node.module:
                m = _re.match(r"\s*from\s+(\.*)\s*([\w.]+)", line_text[node.col_offset:])
                if m:
                    ms = node.col_offset + m.start(2)
                    me = node.col_offset + m.end(2)
                    if ms <= a and e <= me:
                        upto = line_text[ms:e]
                        return ("frommod", node, parents, upto)
            if isinstance(node, (ast.Global, ast.Nonlocal)) and ln == line and \
                    word in node.names:
                return ("textname", word)
            if isinstance(node, ast.ExceptHandler) and node.name == word and ln == line:
                return ("except", node, parents)
        if word in KEYWORD_SET and word not in ("True", "False", "None"):
            raise NotAName()
    before = line_text[:col]
    if in_string_or_comment(before):
        # comment -> not a name; string literal -> handled below
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)) and \
                    (node.lineno, node.col_offset) <= (line, col) < \
                    (node.end_lineno, node.end_col_offset):
                return ("literal", node)
        raise NotAName()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Constant, ast.JoinedStr)) and \
                getattr(node, "lineno", None) is not None and \
                (node.lineno, node.col_offset) <= (line, col) < \
                (node.end_lineno, node.end_col_offset):
            return ("literal", node)
    if w is None:
        raise NotAName()
    a, e, word = w
    if word[0].isdigit():
        raise NotAName()
    j = a
    while j > 0 and line_text[j - 1] in " \t":
        j -= 1
    if j > 0 and line_text[j - 1] == ".":
        start = scan_receiver(line_text, j - 1)
        if start is not None:
            rtext = line_text[start:j - 1].strip()
            if rtext:
                return ("textattr", rtext, word)
    return ("textname", word)


def _func_of_arg(tree, arg):
    for node in ast.walk(tree):
        if isinstance(node, FUNC_TYPES + (ast.Lambda,)):
            a = node.args
            allargs = list(a.posonlyargs) + list(a.args) + list(a.kwonlyargs)
            if a.vararg:
                allargs.append(a.vararg)
            if a.kwarg:
                allargs.append(a.kwarg)
            if any(x is arg for x in allargs):
                return node
    return None


def _scope_binding(scope, pred):
    for b in scope.bindings():
        if pred(b):
            return b
    return None


def read_source(path):
    if not os.path.exists(path) or not os.path.isfile(path):
        raise SithError("file not found or not a regular file: %s" % path)
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise SithError("cannot read file: %s" % e)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SithError("file is not valid UTF-8")
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text, text.split("\n")


def check_pos(lines, line, col):
    if line < 1 or line > len(lines):
        raise SithError("line out of range")
    if col < 0 or col > len(lines[line - 1]):
        raise SithError("column out of range")


def make_analyzer(root, prefer_stubs=True):
    an = Analyzer(root)
    an.callsite = bool(SETTINGS.get("dynamic_params", True))
    an.prefer_stubs = prefer_stubs
    return an


def setup_file(an, apath, text, cursor_line=None):
    tree = robust_parse(text, cursor_line) if cursor_line else robust_parse(text)
    an.register_expr_guards(tree)
    ctx = ModuleCtx(an, apath, tree, an.root, None, text)
    an.local_cache[(apath, None)] = AstModule(ctx)
    return ctx


def project_root(path, project):
    return os.path.abspath(project) if project else os.path.dirname(os.path.abspath(path))


def navigate(cmd, path, line, col, project=None, follow=False):
    text, lines = read_source(path)
    check_pos(lines, line, col)
    apath = os.path.abspath(path)
    root = project_root(path, project)
    if cmd == "goto":
        an = make_analyzer(root, False)
        ctx = setup_file(an, apath, text)
        defs = nav_core(an, ctx, cmd, line, col, follow)
        stubbed = _stubbed_import_defs(root, apath, text, ctx, defs)
        if stubbed:
            # The name comes from a module that has a stub: navigate through
            # the import to the .py source (or the stub if only defined there).
            if not follow:
                fdefs = nav_core(an, ctx, cmd, line, col, True)
                if fdefs and not _stubbed_import_defs(root, apath, text, ctx, fdefs):
                    return fdefs
            an2 = make_analyzer(root, True)
            ctx2 = setup_file(an2, apath, text)
            sdefs = nav_core(an2, ctx2, cmd, line, col, True)
            if sdefs and not _stubbed_import_defs(root, apath, text, ctx2, sdefs):
                return sdefs
            return defs
        if defs:
            return defs
    an = make_analyzer(root, True)
    ctx = setup_file(an, apath, text)
    return nav_core(an, ctx, cmd, line, col, follow)


def _stubbed_import_defs(root, apath, text, ctx, defs):
    """True when every def is an import statement in the current file whose
    source module has a .pyi stub."""
    if not defs:
        return False
    try:
        rel = os.path.relpath(apath, root).replace(os.sep, "/")
    except ValueError:
        return False
    stmts = {}
    for node in ast.walk(ctx.tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for ln in range(node.lineno, (getattr(node, "end_lineno", None) or node.lineno) + 1):
                stmts.setdefault(ln, node)
    an = None
    for d in defs:
        if d.get("module_path") != rel:
            return False
        stmt = stmts.get(d.get("line"))
        if stmt is None:
            return False
        if an is None:
            an = make_analyzer(root, True)
            sctx = setup_file(an, apath, text)
        if not isinstance(stmt, ast.ImportFrom):
            return False
        names = [(stmt.module or "", stmt.level)]
        found = False
        for name, level in names:
            try:
                m = an.resolve_module(name, level, sctx)
            except Exception:
                m = None
            p = getattr(getattr(m, "ctx", None), "path", None)
            if p and p.endswith(".pyi"):
                found = True
        if not found:
            return False
    return True


def nav_core(an, ctx, cmd, line, col, follow=False, db=None):
    tree, lines, text = ctx.tree, ctx.lines, ctx.src
    if db is None:
        db = DefBuilder(an, follow and cmd == "goto")

    target = _find_target(tree, lines, line, col)
    scope = find_scope_chain(an, ctx, line, col, lines)
    goto = cmd == "goto"
    kind = target[0]
    defs = []

    def vals_defs(vals):
        return [db.from_val(v) for v in vals]

    def bindings_defs(bs):
        out = []
        for b in bs:
            out.extend(db.from_binding(b))
        return out

    def name_lookup(name, node=None):
        if node is not None and isinstance(node.ctx, (ast.Store, ast.Del)):
            b = None
            s = scope
            b = _scope_binding(s, lambda x: x.node is node)
            if b is None:
                comp = _comp_target(tree, node)
                if comp is not None:
                    return [] if not goto else [db.base(
                        name, "statement", db.qual(scope, name), db.module_path(ctx),
                        node.lineno, node.col_offset, _norm_code(
                            ast.get_source_segment(text, comp) or ""), "")]
            if b is not None:
                return bindings_defs([b]) if goto else vals_defs(an.infer_binding(b))
        if node is not None:
            comp = _comp_binding(tree, node)
            if comp is not None:
                tnode, gen, cnode = comp
                if goto:
                    return [db.base(name, "statement", db.qual(scope, name),
                                    db.module_path(ctx), tnode.lineno, tnode.col_offset,
                                    _norm_code(ast.get_source_segment(text, cnode) or ""), "")]
                out = []
                for e in an._iter_elems(gen.iter, scope, line, 0):
                    out.extend(an.infer(e, scope, line) if isinstance(e, ast.AST) else [e])
                out = an.apply_expr_filters(node, scope, uniq(out))
                return vals_defs(uniq(out)) if gen.target is tnode else []
        if goto:
            ents = an.lookup_entries(scope, name, line)
            return bindings_defs(uniq_bindings([b for b, _ in ents]))
        vals = an.lookup_values(scope, name, line)
        if node is not None:
            vals = an.apply_expr_filters(node, scope, vals)
        return vals_defs(vals)

    def attr_lookup(recv_vals, attr, node=None):
        out = []
        for v in recv_vals:
            if goto:
                bs = an.attr_bindings(v, attr)
                if bs:
                    if node is not None:
                        own = [b for b in bs if b.node is node]
                        if own:
                            bs = own
                    out.extend(bindings_defs(bs))
                else:
                    out.extend(vals_defs(an.get_attr(v, attr)))
            else:
                out.extend(vals_defs(an.get_attr(v, attr)))
        return out

    if kind == "literal":
        defs = [] if goto else vals_defs(an.infer(target[1], scope, line))
    elif kind == "name":
        node = target[1]
        if node.id in ("True", "False", "None"):
            defs = [] if goto else vals_defs(an.infer(ast.Constant(value=eval(node.id)), scope, line))
        else:
            defs = name_lookup(node.id, node)
    elif kind == "textname":
        word = target[1]
        if word in ("True", "False", "None"):
            defs = [] if goto else vals_defs([py_instance(type(eval(word)))])
        else:
            defs = name_lookup(word)
    elif kind == "attr":
        node = target[1]
        if goto:
            defs = attr_lookup(an.infer(node.value, scope, line), node.attr, node)
        else:
            defs = vals_defs(an.infer(node, scope, line))
    elif kind == "textattr":
        try:
            expr = ast.parse(target[1], mode="eval").body
            recv = an.infer(expr, scope, line)
        except SyntaxError:
            recv = []
        defs = attr_lookup(recv, target[2])
    elif kind == "def":
        node = target[1]
        if isinstance(node, ast.ClassDef):
            b = _scope_binding(scope, lambda x: x.node is node)
            defs = [db.class_def(an.class_val(node, b.scope if b else scope))]
        else:
            b = _scope_binding(scope, lambda x: x.node is node)
            defs = [db.func_def(node, b.scope if b else scope)]
    elif kind == "arg":
        arg = target[1]
        func = _func_of_arg(tree, arg)
        defs = []
        if func is not None:
            outer = scope
            fs = an.get_scope(func, outer, ctx)
            if fs.parent is not outer and an.scope_cache.get(id(func)) is fs:
                outer = fs.parent
            b = _scope_binding(fs, lambda x: x.kind == "param" and x.node is arg)
            if b is not None:
                defs = bindings_defs([b]) if goto else vals_defs(an.infer_binding(b))
    elif kind == "kwarg":
        kw = target[1]
        call = target[2].get(id(kw))
        defs = []
        if isinstance(call, ast.Call):
            for f in an.infer(call.func, scope, line):
                fn = None
                if isinstance(f, AstFunc):
                    fn = f
                elif isinstance(f, AstClass):
                    init = an.class_members(f).get("__init__")
                    if init is not None and init.kind == "def":
                        fn = AstFunc(init.data, init.scope)
                if fn is None or fn.scope is None:
                    continue
                fs = an.get_scope(fn.node, fn.scope, fn.scope.ctx)
                b = _scope_binding(fs, lambda x: x.kind == "param" and x.name == kw.arg)
                if b is not None:
                    defs.extend(bindings_defs([b]) if goto else vals_defs(an.infer_binding(b)))
    elif kind == "except":
        node = target[1]
        b = _scope_binding(scope, lambda x: x.node is node)
        if b is not None:
            defs = bindings_defs([b]) if goto else vals_defs(an.infer_binding(b))
    elif kind == "alias":
        alias, parents, a, word = target[1], target[2], target[3], target[4]
        stmt = parents.get(id(alias))
        lt = lines[line - 1]
        in_asname = alias.asname is not None and word == alias.asname and \
            lt[alias.col_offset:].find(" as ") >= 0 and \
            a >= alias.col_offset + lt[alias.col_offset:].find(" as ")
        if isinstance(stmt, ast.Import):
            if in_asname:
                full = alias.name
            else:
                upto = lt[alias.col_offset:a + len(word)]
                full = upto.replace(" ", "")
            m = an.resolve_module(full, 0, ctx)
            defs = vals_defs([m]) if m is not None else []
        elif isinstance(stmt, ast.ImportFrom):
            mod = an.resolve_module(stmt.module or "", stmt.level, ctx)
            bs = an.attr_bindings(mod, alias.name) if mod is not None else None
            own = _scope_binding(ctx.scope, lambda x: x.node is alias) if goto else None
            if own is None and goto:
                own = _scope_binding(scope, lambda x: x.node is alias)
            if own is not None:
                if follow:
                    defs = db._follow_defs(own) or db._plain_binding(own)
                else:
                    defs = db._plain_binding(own)
            elif goto and bs:
                defs = bindings_defs(bs)
            else:
                defs = vals_defs(an.import_from_values(stmt, alias.name, ctx))
        if not defs and goto and follow:
            b = _scope_binding(scope, lambda x: x.node is alias)
            if b is None:
                b = _scope_binding(ctx.scope, lambda x: x.node is alias)
            if b is not None:
                defs = db._plain_binding(b)
    elif kind == "frommod":
        stmt, upto = target[1], target[3]
        m = an.resolve_module(upto, stmt.level, ctx)
        defs = vals_defs([m]) if m is not None else []
    return finalize(defs)


_COMPS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _comp_target(tree, node):
    for c in ast.walk(tree):
        if isinstance(c, _COMPS):
            for g in c.generators:
                for t in ast.walk(g.target):
                    if t is node:
                        return c
    return None


def _comp_binding(tree, node):
    """If Name node is a use of a comprehension variable, return (target, generator)."""
    best = None
    for c in ast.walk(tree):
        if not isinstance(c, _COMPS):
            continue
        if not ((c.lineno, c.col_offset) <= (node.lineno, node.col_offset) and
                (node.end_lineno, node.end_col_offset) <= (c.end_lineno, c.end_col_offset)):
            continue
        for g in c.generators:
            for t in ast.walk(g.target):
                if isinstance(t, ast.Name) and t.id == node.id:
                    best = (t, g, c)
    return best


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------

_NONCALL_KW = KEYWORD_SET - {"True", "False", "None"}


def _scan_brackets(text, end):
    """Bracket stack (char, offset) for text[:end], skipping strings/comments.
    Returns None when end lies inside a string or comment."""
    stack = []
    i = 0
    quote = None
    while i < end:
        c = text[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if text.startswith(quote, i):
                i += len(quote)
                quote = None
                continue
            if c == "\n" and len(quote) == 1:
                quote = None
            i += 1
            continue
        if c == "#":
            j = text.find("\n", i)
            if j < 0 or j >= end:
                break
            i = j
            continue
        if c in "\"'":
            if text.startswith(c * 3, i):
                quote = c * 3
                i += 3
            else:
                quote = c
                i += 1
            continue
        if c in "([{":
            stack.append((c, i))
        elif c in ")]}":
            if stack:
                stack.pop()
        i += 1
    return stack


def _arg_tail(text, end):
    """Text of the current argument from the cursor up to its end."""
    depth = 0
    quote = None
    i = end
    n = min(len(text), end + 4000)
    while i < n:
        c = text[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if text.startswith(quote, i):
                i += len(quote)
                quote = None
                continue
            i += 1
            continue
        if c in "\"'":
            quote = c * 3 if text.startswith(c * 3, i) else c
            i += len(quote)
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif c == "," and depth == 0:
            break
        elif c == "\n" and depth == 0 and text[end:i].strip() == "":
            pass
        i += 1
    return text[end:i]


def _split_args(s):
    """Split call-argument text on top-level commas."""
    parts = []
    depth = 0
    quote = None
    cur = []
    i = 0
    while i < len(s):
        c = s[i]
        if quote:
            cur.append(c)
            if c == "\\" and i + 1 < len(s):
                cur.append(s[i + 1])
                i += 2
                continue
            if s.startswith(quote, i):
                if len(quote) == 3:
                    cur.append(s[i + 1:i + 3])
                    i += 3
                    quote = None
                    continue
                quote = None
            i += 1
            continue
        if c in "\"'":
            quote = c * 3 if s.startswith(c * 3, i) else c
            cur.append(s[i:i + len(quote)])
            i += len(quote)
            continue
        if c == "#":
            j = s.find("\n", i)
            if j < 0:
                break
            i = j
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        if c == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    parts.append("".join(cur))
    return parts


def find_call(text, lines, line, col):
    """Locate the call enclosing the cursor.

    Returns (callee_text, call_line, args_parts) or None."""
    offs = 0
    for k in range(line - 1):
        offs += len(lines[k]) + 1
    end = offs + col
    stack = _scan_brackets(text, end)
    if not stack:
        return None
    for ch, pos in reversed(stack):
        if ch != "(":
            continue
        ls = text.rfind("\n", 0, pos) + 1
        lt = text[ls:text.find("\n", pos) if text.find("\n", pos) >= 0 else len(text)]
        pc = pos - ls
        j = pc
        while j > 0 and lt[j - 1] in " \t":
            j -= 1
        if j == 0 or not (_is_ident_char(lt[j - 1]) or lt[j - 1] in ")]"):
            continue  # grouping parenthesis / tuple
        start = scan_receiver(lt, j)
        if start is None:
            return None
        callee = lt[start:j].strip()
        if not callee:
            continue
        before = lt[:start].rstrip()
        m = _re.search(r"(\w+)$", before)
        if m and m.group(1) in ("def", "class"):
            return None
        if callee in _NONCALL_KW:
            continue
        first = _re.match(r"\w+", callee)
        if first and first.group(0) in _NONCALL_KW:
            continue
        call_line = text.count("\n", 0, pos) + 1
        parts = _split_args(text[pos + 1:end])
        parts[-1] = parts[-1] + _arg_tail(text, end)
        return callee, call_line, parts
    return None


def _ann_text(node):
    try:
        return ast.unparse(node)
    except Exception:
        return ""


def _ast_params(args, skip_first):
    """[(name, kind, text)] and description parts for an ast.arguments."""
    posonly = list(getattr(args, "posonlyargs", []))
    regular = list(args.args)
    positional = posonly + regular
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    items = []
    desc = []

    def fmt(a, d, star=""):
        t = star + a.arg
        if a.annotation is not None:
            t += ": " + _ann_text(a.annotation)
        if d is not None:
            t += "=" + _ann_text(d)
        return t

    for i, a in enumerate(positional):
        if skip_first and i == 0:
            continue
        kind = "posonly" if i < len(posonly) else "arg"
        t = fmt(a, defaults[i])
        items.append((a.arg, kind, t))
        desc.append(t)
        if kind == "posonly" and i == len(posonly) - 1:
            desc.append("/")
    if args.vararg is not None:
        t = fmt(args.vararg, None, "*")
        items.append((args.vararg.arg, "vararg", t))
        desc.append(t)
    elif args.kwonlyargs:
        desc.append("*")
    for a, d in zip(args.kwonlyargs, args.kw_defaults):
        t = fmt(a, d)
        items.append((a.arg, "kwonly", t))
        desc.append(t)
    if args.kwarg is not None:
        t = fmt(args.kwarg, None, "**")
        items.append((args.kwarg.arg, "kwarg", t))
        desc.append(t)
    return items, desc


def _py_params(obj):
    try:
        sig = inspect.signature(obj)
    except Exception:
        return None
    items = []
    desc = []
    plist = list(sig.parameters.values())
    seen_star = False
    for i, p in enumerate(plist):
        K = inspect.Parameter
        t = p.name
        if p.kind == K.VAR_POSITIONAL:
            t = "*" + t
            seen_star = True
        elif p.kind == K.VAR_KEYWORD:
            t = "**" + t
        elif p.kind == K.KEYWORD_ONLY and not seen_star:
            desc.append("*")
            seen_star = True
        if p.annotation is not K.empty:
            t += ": " + inspect.formatannotation(p.annotation)
        if p.default is not K.empty:
            t += "=" + repr(p.default)
        kind = {K.POSITIONAL_ONLY: "posonly", K.POSITIONAL_OR_KEYWORD: "arg",
                K.VAR_POSITIONAL: "vararg", K.KEYWORD_ONLY: "kwonly",
                K.VAR_KEYWORD: "kwarg"}[p.kind]
        items.append((p.name, kind, t))
        desc.append(t)
        if kind == "posonly" and (i + 1 == len(plist) or
                                  plist[i + 1].kind != K.POSITIONAL_ONLY):
            desc.append("/")
    ret = None
    if sig.return_annotation is not inspect.Signature.empty:
        ret = inspect.formatannotation(sig.return_annotation)
    return items, desc, ret


def param_index(items, parts):
    done, cur = parts[:-1], parts[-1]
    npos = 0
    star = False
    had_kw = False
    for a in done:
        a = a.strip()
        if a.startswith("**"):
            had_kw = True
        elif a.startswith("*"):
            star = True
        elif _re.match(r"[A-Za-z_]\w*\s*=(?!=)", a):
            had_kw = True
        elif a:
            npos += 1
    c = cur.strip()
    kinds = [k for _, k, _ in items]
    kwarg_i = kinds.index("kwarg") if "kwarg" in kinds else None
    vararg_i = kinds.index("vararg") if "vararg" in kinds else None
    m = _re.match(r"([A-Za-z_]\w*)\s*=(?!=)", c)
    if c.startswith("**"):
        return kwarg_i
    if m:
        k = m.group(1)
        for i, (n, kind, _) in enumerate(items):
            if n == k and kind in ("arg", "kwonly"):
                return i
        return kwarg_i
    if c.startswith("*"):
        return vararg_i
    if star or had_kw:
        return None
    pos = [i for i, k in enumerate(kinds) if k in ("posonly", "arg")]
    if npos < len(pos):
        return pos[npos]
    return vararg_i


def _overloads(an, f):
    node, scope = f.node, f.scope
    if scope is None or isinstance(node, ast.Lambda):
        return [f]
    try:
        bs = [b for b in scope.bindings() if b.kind == "def" and b.name == node.name]
    except Exception:
        return [f]
    ovs = [b for b in bs if "overload" in _decorator_names(b.data)]
    if not ovs:
        return [f]
    return [AstFunc(b.data, b.scope) for b in ovs]


def signatures(path, line, col, project=None):
    text, lines = read_source(path)
    check_pos(lines, line, col)
    apath = os.path.abspath(path)
    an = make_analyzer(project_root(path, project), True)
    ctx = setup_file(an, apath, text, line)
    found = find_call(text, lines, line, col)
    if found is None:
        return []
    callee, cline, parts = found
    try:
        expr = ast.parse(callee, mode="eval").body
    except SyntaxError:
        return []
    scope = find_scope_chain(an, ctx, line, col, lines)
    try:
        vals = an.infer(expr, scope, cline)
    except Exception:
        vals = []
    db = DefBuilder(an)
    recv_is_class = False
    if isinstance(expr, ast.Attribute):
        try:
            recv_is_class = any(isinstance(v, AstClass) for v in an.infer(expr.value, scope, cline))
        except Exception:
            pass
    sigs = []  # (module_path, line, dict)

    def ast_sig(fn, name, skip, doc=None, key_node=None):
        fallback = ""
        cp = an.stub_counterpart(fn.node, fn.scope)
        if cp is not None and isinstance(cp[0], FUNC_TYPES):
            if not isinstance(fn.node, ast.Lambda):
                fallback = ast.get_docstring(fn.node) or ""
            fn = AstFunc(cp[0], cp[1])
        node = fn.node
        if isinstance(node, ast.Lambda):
            items, desc = _ast_params(node.args, skip)
            ret = None
            ln = node.lineno
            d = ""
        else:
            items, desc = _ast_params(node.args, skip)
            ret = _ann_text(node.returns) if node.returns is not None else None
            ln = node.lineno
            d = ast.get_docstring(node) or ""
        if doc:
            d = doc
        d = d or fallback
        description = "def %s(%s)" % (name, ", ".join(desc))
        if ret:
            description += " -> " + ret
        kn = key_node if key_node is not None else node
        mp = db.module_path(fn.scope.ctx) if fn.scope is not None else ""
        sigs.append((mp, getattr(kn, "lineno", ln), {
            "name": name, "params": [t for _, _, t in items],
            "index": param_index(items, parts), "description": description,
            "docstring": d}))

    def method_skip(fn, bound):
        if fn.scope is None or fn.scope.kind != "class" or isinstance(fn.node, ast.Lambda):
            return False
        decos = _decorator_names(fn.node)
        if "staticmethod" in decos:
            return False
        if "classmethod" in decos:
            return True
        return bound

    def py_sig(obj, name):
        r = _py_params(obj)
        if r is None:
            return
        items, desc, ret = r
        description = "def %s(%s)" % (name, ", ".join(desc))
        if ret:
            description += " -> " + ret
        try:
            doc = inspect.getdoc(obj) or ""
        except Exception:
            doc = ""
        sigs.append(("", 0, {"name": name, "params": [t for _, _, t in items],
                             "index": param_index(items, parts),
                             "description": description, "docstring": doc}))

    def class_sig(c):
        cname = c.node.name
        cdoc = ast.get_docstring(c.node) or ""
        init = an.class_members(c).get("__init__")
        if init is not None and init.kind == "def":
            for fn in _overloads(an, AstFunc(init.data, init.scope)):
                ast_sig(fn, cname, True, cdoc, c.node)
            return
        if "dataclass" in _decorator_names(c.node):
            fields = []
            for s in c.node.body:
                if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name):
                    fields.append(s)
            args = ast.arguments(posonlyargs=[], args=[
                ast.arg(arg=s.target.id, annotation=s.annotation) for s in fields],
                vararg=None, kwonlyargs=[], kw_defaults=[], kwarg=None,
                defaults=[])
            dflt = [s.value for s in fields]
            k = 0
            while k < len(dflt) and dflt[k] is None:
                k += 1
            args.defaults = [d for d in dflt[k:] if d is not None]
            items, desc = _ast_params(args, False)
            mp = db.module_path(c.scope.ctx)
            sigs.append((mp, c.node.lineno, {
                "name": cname, "params": [t for _, _, t in items],
                "index": param_index(items, parts),
                "description": "def %s(%s)" % (cname, ", ".join(desc)),
                "docstring": cdoc}))
            return
        for b in an.class_bases(c):
            if isinstance(b, PyVal) and b.obj is not object:
                py_sig(b.obj, cname)
                return
        mp = db.module_path(c.scope.ctx)
        sigs.append((mp, c.node.lineno, {
            "name": cname, "params": [], "index": None,
            "description": "def %s()" % cname, "docstring": cdoc}))

    for v in vals:
        try:
            if isinstance(v, AstFunc):
                name = getattr(v.node, "name", "<lambda>")
                for fn in _overloads(an, v):
                    ast_sig(fn, name, method_skip(fn, not recv_is_class))
            elif isinstance(v, AstClass):
                class_sig(v)
            elif isinstance(v, Instance) and isinstance(v.cls, AstClass):
                call = an.class_members(v.cls).get("__call__")
                if call is not None and call.kind == "def":
                    ast_sig(AstFunc(call.data, call.scope), "__call__", True)
            elif isinstance(v, PyVal) and v.kind in ("function", "class"):
                py_sig(v.obj, getattr(v.obj, "__name__", "") or "")
        except Exception:
            continue
    out = []
    seen = set()
    sigs.sort(key=lambda t: (t[0], t[1]))
    for _, _, d in sigs:
        k = json.dumps(d, sort_keys=True)
        if k in seen:
            continue
        seen.add(k)
        out.append(d)
    return out


# ---------------------------------------------------------------------------
# Project files, references, search, names
# ---------------------------------------------------------------------------

_SKIP_DIRS = {"__pycache__", "node_modules", "site-packages", "venv", "env"}


def project_files(root):
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in _SKIP_DIRS)
        for f in files:
            if f.endswith(".py"):
                out.append(os.path.join(d, f))
    out.sort(key=lambda p: os.path.relpath(p, root).replace(os.sep, "/"))
    return out


def _load_ctx(an, path, cache):
    ap = os.path.abspath(path)
    if ap in cache:
        return cache[ap]
    ctx = None
    try:
        mv = an._load_local(ap)
        ctx = mv.ctx
        if ctx.tree is not None:
            an.register_expr_guards(ctx.tree)
    except Exception:
        ctx = None
    cache[ap] = ctx
    return ctx


def _safe_nav(an, ctx, line, col, follow):
    try:
        return nav_core(an, ctx, "goto", line, col, follow)
    except (NotAName, SithError):
        return []
    except Exception:
        return []


def _identity(an, ctx, line, col):
    ids = set()
    for d in _safe_nav(an, ctx, line, col, True):
        if d.get("full_name"):
            ids.add(("n", d["full_name"]))
        else:
            ids.add(("p", d["module_path"], d["line"], d["column"]))
    return ids


def _occurrences(ctx, word):
    out = []
    pat = _re.compile(r"(?<![\w])%s(?![\w])" % _re.escape(word))
    for i, lt in enumerate(ctx.lines):
        if word not in lt:
            continue
        for m in pat.finditer(lt):
            c = m.start()
            if c > 0 and lt[c - 1].isdigit():
                continue
            if in_string_or_comment(lt[:c]):
                continue
            try:
                if ctx.tree is not None and _in_multiline_string(ctx.tree, i + 1, c):
                    continue
            except Exception:
                pass
            out.append((i + 1, c))
    return out


def _def_positions(ctx):
    pos = set()
    if ctx.tree is None:
        return pos
    lines = ctx.lines

    def name_pos(ln, start, name, kw=None):
        for k in range(ln, min(ln + 3, len(lines) + 1)):
            t = lines[k - 1]
            pat = (r"\b%s\s+(%s)\b" % (kw, _re.escape(name))) if kw else \
                (r"\b(%s)\b" % _re.escape(name))
            m = _re.compile(pat).search(t, start if k == ln else 0)
            if m:
                pos.add((k, m.start(1)))
                return

    for n in ast.walk(ctx.tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            pos.add((n.lineno, n.col_offset))
        elif isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store):
            pos.add((n.end_lineno, n.end_col_offset - len(n.attr)))
        elif isinstance(n, ast.arg):
            pos.add((n.lineno, n.col_offset))
        elif isinstance(n, FUNC_TYPES):
            name_pos(n.lineno, n.col_offset, n.name, "def")
        elif isinstance(n, ast.ClassDef):
            name_pos(n.lineno, n.col_offset, n.name, "class")
        elif isinstance(n, ast.alias) and getattr(n, "lineno", None):
            if n.asname:
                t = lines[n.lineno - 1] if n.lineno <= len(lines) else ""
                m = _re.compile(r"\bas\s+(%s)\b" % _re.escape(n.asname)).search(t, n.col_offset)
                if m:
                    pos.add((n.lineno, m.start(1)))
            elif n.name != "*":
                pos.add((n.lineno, n.col_offset))
        elif isinstance(n, ast.ExceptHandler) and n.name:
            t = lines[n.lineno - 1] if n.lineno <= len(lines) else ""
            m = _re.compile(r"\bas\s+(%s)\b" % _re.escape(n.name)).search(t, n.col_offset)
            if m:
                pos.add((n.lineno, m.start(1)))
    return pos


def references(path, line, col, scope_mode="file", project=None):
    text, lines = read_source(path)
    check_pos(lines, line, col)
    apath = os.path.abspath(path)
    root = project_root(path, project)
    an = make_analyzer(root, False)
    ctx = setup_file(an, apath, text)
    _find_target(ctx.tree, lines, line, col)  # raises NotAName when appropriate
    w = _word_at(lines[line - 1], col)
    if w is None or w[2][0].isdigit() or (w[2] in KEYWORD_SET and
                                          w[2] not in ("True", "False", "None")):
        raise NotAName()
    word = w[2]
    ident = _identity(an, ctx, line, col)
    if not ident:
        import builtins as _bi
        if not hasattr(_bi, word):
            # Unresolved name: nothing to reference.
            return []
    cache = {apath: ctx}
    if scope_mode == "project":
        files = project_files(root)
        if apath not in [os.path.abspath(f) for f in files]:
            files.append(apath)
    else:
        files = [apath]
    db = DefBuilder(an)
    out = []
    seen = set()
    for f in files:
        fctx = _load_ctx(an, f, cache)
        if fctx is None:
            continue
        mp = db.module_path(fctx)
        dpos = _def_positions(fctx)
        for (l, c) in _occurrences(fctx, word):
            if ident:
                ids = _identity(an, fctx, l, c)
                if not (ids & ident):
                    continue
            elif fctx is not ctx or _identity(an, fctx, l, c):
                continue
            own = _safe_nav(an, fctx, l, c, False)
            is_def = (l, c) in dpos or any(
                d["module_path"] == mp and d["line"] == l and d["column"] == c for d in own)
            key = (mp, l, c)
            if key in seen:
                continue
            seen.add(key)
            out.append({"module_path": mp, "line": l, "column": c, "is_definition": is_def})
    out.sort(key=lambda d: (d["module_path"], d["line"], d["column"]))
    return out


_SEARCH_KINDS = ("def", "class", "assign", "annassign")


def _search_bindings(an, scope):
    out = []
    for b in scope.bindings():
        if b.kind not in _SEARCH_KINDS:
            continue
        out.append(b)
        if b.kind == "class":
            cs = an.get_scope(b.data, scope, scope.ctx)
            out.extend(_search_bindings(an, cs))
    return out


def search(query, project=None):
    root = os.path.abspath(project) if project else os.getcwd()
    an = make_analyzer(root, False)
    db = DefBuilder(an)
    db.relocate = False
    q = query.lower()
    res = []
    cache = {}
    for f in project_files(root):
        ctx = _load_ctx(an, f, cache)
        if ctx is None or ctx.scope is None:
            continue
        try:
            bs = _search_bindings(an, ctx.scope)
        except Exception:
            continue
        for b in bs:
            n = b.name.lower()
            if q not in n:
                continue
            group = 0 if n == q else (1 if n.startswith(q) else 2)
            try:
                ds = db._plain_binding(b)
            except Exception:
                continue
            for d in ds:
                if not d:
                    continue
                d = dict(d)
                d.pop("docstring", None)
                res.append((group, d))
    seen = set()
    out = []
    res.sort(key=lambda t: (t[0], t[1]["module_path"], t[1]["line"], t[1]["column"]))
    for _, d in res:
        k = json.dumps(d, sort_keys=True)
        if k in seen:
            continue
        seen.add(k)
        out.append(d)
    return out


def _names_bindings(an, scope, all_scopes):
    out = []
    for b in scope.bindings():
        if b.kind == "star":
            continue
        out.append(b)
        if not all_scopes:
            continue
        if b.kind in ("def", "class") and b.node is b.data:
            cs = an.get_scope(b.data, scope, scope.ctx)
            out.extend(_names_bindings(an, cs, True))
            if b.kind == "class":
                try:
                    cls = an.class_val(b.data, scope)
                    for bs in an.self_attrs(cls).values():
                        for sb in bs:
                            if sb.owner is cs:
                                out.append(sb)
                except Exception:
                    pass
    return out


def names(path, all_scopes=False, project=None):
    text, lines = read_source(path)
    apath = os.path.abspath(path)
    an = make_analyzer(project_root(path, project), False)
    ctx = setup_file(an, apath, text)
    db = DefBuilder(an)
    db.relocate = False
    out = []
    if ctx.scope is None:
        return out
    for b in _names_bindings(an, ctx.scope, all_scopes):
        try:
            ds = db._plain_binding(b)
        except Exception:
            continue
        for d in ds:
            if d:
                d = dict(d)
                d["is_definition"] = True
                out.append(d)
    seen = set()
    res = []
    for d in out:
        k = json.dumps(d, sort_keys=True)
        if k not in seen:
            seen.add(k)
            res.append(d)
    res.sort(key=lambda d: (d["line"], d["column"]))
    return res


# ---------------------------------------------------------------------------
# Refactoring
# ---------------------------------------------------------------------------

import difflib as _difflib


def _valid_ident(name):
    return isinstance(name, str) and name.isidentifier() and not keyword.iskeyword(name)


def _char_col(line_text, byte_col):
    try:
        return len(line_text.encode("utf-8")[:byte_col].decode("utf-8", "replace"))
    except Exception:
        return byte_col


def _line_offsets(text):
    offs = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            offs.append(i + 1)
    return offs


class _Src(object):
    def __init__(self, text):
        self.text = text
        self.lines = text.split("\n")
        self.offs = _line_offsets(text)

    def off(self, line, col):
        if line < 1:
            return 0
        if line > len(self.offs):
            return len(self.text)
        return min(self.offs[line - 1] + col, len(self.text))

    def node_start(self, node):
        lt = self.lines[node.lineno - 1]
        return self.off(node.lineno, _char_col(lt, node.col_offset))

    def node_end(self, node):
        lt = self.lines[node.end_lineno - 1]
        return self.off(node.end_lineno, _char_col(lt, node.end_col_offset))

    def seg(self, node):
        return self.text[self.node_start(node):self.node_end(node)]


def _apply_edits(text, edits):
    """edits: list of (start, end, replacement) on absolute offsets."""
    for s, e, r in sorted(edits, key=lambda t: (t[0], t[1]), reverse=True):
        text = text[:s] + r + text[e:]
    return text


def _rel(root, path):
    return os.path.relpath(path, root).replace(os.sep, "/")


def _file_diff(old, new, from_name, to_name):
    a = old.splitlines(True)
    b = new.splitlines(True)
    if a and not a[-1].endswith("\n"):
        a[-1] += "\n"
    if b and not b[-1].endswith("\n"):
        b[-1] += "\n"
    return "".join(_difflib.unified_diff(a, b, fromfile=from_name, tofile=to_name))


def _refactor_result(root, originals, changed, renames, diff):
    """originals/changed: {relpath: text}; renames: {old_rel: new_rel}."""
    changed = dict((k, v) for k, v in changed.items() if originals.get(k) != v)
    if not diff:
        return {"changed_files": dict(sorted(changed.items())),
                "renames": dict(sorted(renames.items()))}
    out = ""
    for o, n in sorted(renames.items()):
        out += "rename from %s\nrename to %s\n" % (o, n)
    for k in sorted(changed):
        to = k
        for o, n in renames.items():
            if k == o:
                to = n
            elif k.startswith(o + "/"):
                to = n + k[len(o):]
        out += _file_diff(originals[k], changed[k], k, to)
    return out


def _parse_strict(text):
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError) as e:
        raise SithError("cannot refactor a file with syntax errors: %s" % getattr(e, "msg", e))


def _parent_map(tree):
    parents = {}
    for node in ast.walk(tree):
        for ch in ast.iter_child_nodes(node):
            parents[id(ch)] = node
    return parents


# ----------------------------- rename --------------------------------------

def _visible_binding(an, fctx, l, c, name):
    try:
        scope = find_scope_chain(an, fctx, l, c, fctx.lines)
    except Exception:
        return None
    first = True
    s = scope
    while s is not None:
        if s.kind != "class" or first:
            try:
                b = s.find(name)
            except Exception:
                b = None
            if b is not None:
                return b
        first = False
        s = s.parent
    return None


def rename_refactor(path, line, col, new_name, project=None, diff=False):
    text, lines = read_source(path)
    check_pos(lines, line, col)
    if not _valid_ident(new_name):
        raise SithError("invalid identifier: %r" % new_name)
    apath = os.path.abspath(path)
    root = project_root(path, project)
    an = make_analyzer(root, False)
    ctx = setup_file(an, apath, text)
    target = _find_target(ctx.tree, lines, line, col)
    if target[0] == "literal":
        raise NotAName()
    w = _word_at(lines[line - 1], col)
    if w is None or w[2][0].isdigit() or w[2] in KEYWORD_SET:
        raise NotAName()
    old = w[2]
    refs = references(path, line, col, "project", project)
    if not refs:
        raise SithError("cannot rename %r: no definition found" % old)
    if old == new_name:
        return _refactor_result(root, {}, {}, {}, diff)
    # Module rename?
    renames = {}
    mod_defs = []
    try:
        for d in navigate("goto", path, line, col, project, True):
            if d.get("type") == "module" and d.get("name") == old and d.get("module_path"):
                mp = os.path.join(root, d["module_path"])
                if os.path.isfile(mp) and an._within_root(mp):
                    mod_defs.append(os.path.abspath(mp))
    except (NotAName, SithError):
        pass
    except Exception:
        pass
    for mp in sorted(set(mod_defs)):
        base = os.path.basename(mp)
        if base in ("__init__.py", "__init__.pyi"):
            src = os.path.dirname(mp)
            dst = os.path.join(os.path.dirname(src), new_name)
        else:
            src = mp
            dst = os.path.join(os.path.dirname(mp), new_name + os.path.splitext(base)[1])
        if os.path.basename(src).split(".")[0] != old:
            continue
        if os.path.exists(dst) or os.path.exists(os.path.join(os.path.dirname(src), new_name + ".py")) \
                or os.path.isdir(os.path.join(os.path.dirname(src), new_name)):
            raise SithError("cannot rename module %r to %r: %s already exists"
                            % (old, new_name, _rel(root, dst)))
        renames[_rel(root, src)] = _rel(root, dst)
        if src == mp:
            stub = os.path.splitext(mp)[0] + ".pyi"
            if os.path.isfile(stub):
                renames[_rel(root, stub)] = _rel(root, os.path.join(os.path.dirname(mp), new_name + ".pyi"))
    # Collision checks
    cache = {apath: ctx}
    by_file = {}
    for r in refs:
        by_file.setdefault(r["module_path"], []).append((r["line"], r["column"]))
    for rel, poss in by_file.items():
        fpath = os.path.join(root, rel)
        fctx = _load_ctx(an, fpath, cache)
        if fctx is None:
            continue
        for (l, c) in poss:
            lt = fctx.lines[l - 1] if l <= len(fctx.lines) else ""
            j = c
            while j > 0 and lt[j - 1] in " \t":
                j -= 1
            if j > 0 and lt[j - 1] == ".":
                continue  # attribute access
            if _re.match(r"\s*from\s", lt) and not _re.search(r"\bimport\b", lt[:c]):
                continue  # module part of a from-import
            b = _visible_binding(an, fctx, l, c, new_name)
            if b is not None:
                raise SithError("cannot rename %r to %r: name %r already exists in scope (%s:%d)"
                                % (old, new_name, new_name, rel, b.line or l))
    originals = {}
    changed = {}
    for rel, poss in by_file.items():
        fpath = os.path.join(root, rel)
        try:
            ftext, _ = read_source(fpath)
        except SithError:
            continue
        src = _Src(ftext)
        edits = []
        for (l, c) in set(poss):
            o = src.off(l, c)
            if ftext[o:o + len(old)] == old:
                edits.append((o, o + len(old), new_name))
        if edits:
            originals[rel] = ftext
            changed[rel] = _apply_edits(ftext, edits)
    return _refactor_result(root, originals, changed, renames, diff)


# ----------------------------- inline --------------------------------------

def _ast_eq(a, b):
    try:
        return ast.dump(ast.parse(a)) == ast.dump(ast.parse(b))
    except (SyntaxError, ValueError):
        return False


def _is_bracketed(t):
    t = t.strip()
    if not t or t[0] not in "([{" or {"(": ")", "[": "]", "{": "}"}[t[0]] != t[-1]:
        return False
    try:
        e = ast.parse(t, mode="eval").body
    except SyntaxError:
        return False
    # make sure the outer brackets belong together
    depth = 0
    for i, ch in enumerate(t):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0 and i != len(t) - 1:
                return False
    return e is not None


def _stmt_line_span(src, stmt):
    """Return (start, end) offsets to delete a statement, whole lines when possible."""
    s = src.node_start(stmt)
    e = src.node_end(stmt)
    ls = src.offs[stmt.lineno - 1]
    before = src.text[ls:s]
    le = src.text.find("\n", e)
    le = len(src.text) if le == -1 else le
    after = src.text[e:le]
    if not before.strip() and (not after.strip() or after.strip().startswith("#")):
        return ls, min(le + 1, len(src.text)), True
    # part of a line with ';'
    m = _re.match(r"\s*;\s*", after)
    if m:
        return s, e + m.end(), False
    m = _re.search(r";\s*$", before)
    if m:
        return ls + m.start(), e, False
    return s, e, False


def inline_refactor(path, line, col, project=None, diff=False):
    text, lines = read_source(path)
    check_pos(lines, line, col)
    apath = os.path.abspath(path)
    root = project_root(path, project)
    tree = _parse_strict(text)
    an = make_analyzer(root, False)
    ctx = setup_file(an, apath, text)
    target = _find_target(ctx.tree, lines, line, col)
    if target[0] == "literal":
        raise NotAName()
    if target[0] == "def":
        raise SithError("cannot inline a function/class definition")
    w = _word_at(lines[line - 1], col)
    if w is None or w[2][0].isdigit() or w[2] in KEYWORD_SET:
        raise NotAName()
    word = w[2]
    refs = [r for r in references(path, line, col, "file", project)]
    rel = _rel(root, apath)
    refs = [r for r in refs if r["module_path"] == rel] or refs
    src = _Src(text)
    # map definitions
    assigns = {}
    funcdefs = set()
    others = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            t = n.targets[0]
            assigns[(t.lineno, _char_col(lines[t.lineno - 1], t.col_offset))] = n
        elif isinstance(n, ast.AnnAssign) and n.value is not None and isinstance(n.target, ast.Name):
            t = n.target
            assigns[(t.lineno, _char_col(lines[t.lineno - 1], t.col_offset))] = n
        elif isinstance(n, FUNC_TYPES + (ast.ClassDef,)):
            kw = "class" if isinstance(n, ast.ClassDef) else "def"
            for k in range(n.lineno, min(n.lineno + 3, len(lines) + 1)):
                m = _re.compile(r"\b%s\s+(%s)\b" % (kw, _re.escape(n.name))).search(lines[k - 1])
                if m:
                    funcdefs.add((k, m.start(1)))
                    break
    defs = [r for r in refs if r["is_definition"]]
    uses = [r for r in refs if not r["is_definition"]]
    if not defs:
        # Fall back: the cursor is on the assignment target itself.
        for n in ast.walk(tree):
            if isinstance(n, ast.Name) and n.id == word and isinstance(n.ctx, ast.Store):
                defs.append({"line": n.lineno, "column": _char_col(lines[n.lineno - 1], n.col_offset)})
    for d in defs:
        if (d["line"], d["column"]) in funcdefs:
            raise SithError("cannot inline a function/class definition")
    if not defs:
        raise SithError("cannot inline: definition of %r not found" % word)
    if len(defs) > 1:
        raise SithError("cannot inline %r: name is assigned more than once" % word)
    d = defs[0]
    stmt = assigns.get((d["line"], d["column"]))
    if stmt is None:
        raise SithError("cannot inline %r: not a simple assignment (x = <expr>)" % word)
    # Uses must be plain loads (not attribute names, keywords, ...)
    use_pos = []
    loads = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and n.id == word:
            loads[(n.lineno, _char_col(lines[n.lineno - 1], n.col_offset))] = n
    for u in uses:
        n = loads.get((u["line"], u["column"]))
        if n is None:
            continue
        if not isinstance(n.ctx, ast.Load):
            raise SithError("cannot inline %r: name is reassigned or deleted" % word)
        use_pos.append(n)
    if not use_pos:
        raise SithError("name has no references to inline")
    expr = src.seg(stmt.value)
    if "\n" in expr and not _is_bracketed(expr):
        expr = "(" + expr + ")"
    ds, de, whole = _stmt_line_span(src, stmt)
    del_edit = (ds, de, "")
    # If the statement is the only one in its block, keep the block valid.
    parents = _parent_map(tree)
    par = parents.get(id(stmt))
    for field in ("body", "orelse", "finalbody"):
        lst = getattr(par, field, None)
        if isinstance(lst, list) and len(lst) == 1 and lst[0] is stmt:
            if whole:
                ind = _indent_of(lines[stmt.lineno - 1])
                del_edit = (ds, de, ind + "pass\n")
            else:
                del_edit = (src.node_start(stmt), src.node_end(stmt), "pass")
    use_spans = [(src.node_start(n), src.node_end(n)) for n in use_pos]
    paren = [True] * len(use_spans)

    def build(flags):
        edits = [del_edit]
        for (s, e), p in zip(use_spans, flags):
            edits.append((s, e, "(" + expr + ")" if p else expr))
        return _apply_edits(text, edits)

    base = build(paren)
    if _is_bracketed(expr) or _re.match(r"^[\w.]+$", expr.strip()):
        paren = [False] * len(paren)
    else:
        for i in range(len(paren)):
            trial = list(paren)
            trial[i] = False
            if _ast_eq(build(trial), base):
                paren = trial
    new = build(paren)
    return _refactor_result(root, {rel: text}, {rel: new}, {}, diff)


# ----------------------------- extract variable ----------------------------

def _parse_until(s):
    m = _re.match(r"^\s*(\d+)\s*[:,]\s*(\d+)\s*$", s or "")
    if not m:
        raise SithError("--until must be <line>:<col>")
    return int(m.group(1)), int(m.group(2))


def _check_range(lines, line, col):
    if line < 1 or line > len(lines):
        raise SithError("line out of range")
    if col < 0 or col > len(lines[line - 1]):
        raise SithError("column out of range")


def _is_ident_char(c):
    return c.isalnum() or c == "_"


def _match_expr(tree, src, text, s, e):
    if s >= e:
        return None
    for n in ast.walk(tree):
        if not isinstance(n, ast.expr) or getattr(n, "lineno", None) is None:
            continue
        if (src.node_start(n), src.node_end(n)) == (s, e):
            return n
    for n in ast.walk(tree):
        if isinstance(n, ast.GeneratorExp) and getattr(n, "lineno", None) is not None:
            ns, ne = src.node_start(n), src.node_end(n)
            if text[ns:ns + 1] == "(" and text[ne - 1:ne] == ")" and ns < s and e < ne \
                    and not text[ns + 1:s].strip() and not text[e:ne - 1].strip():
                return n
    inner = text[s:e]
    k = s
    while k > 0 and text[k - 1] in " \t":
        k -= 1
    call_paren = False
    if k > 0 and (_is_ident_char(text[k - 1]) or text[k - 1] in ")]\"'"):
        w = k
        while w > 0 and _is_ident_char(text[w - 1]):
            w -= 1
        call_paren = text[w:k] not in KEYWORD_SET
    if inner.startswith("(") and inner.endswith(")") and _is_bracketed(inner) \
            and not call_paren:
        for n in ast.walk(tree):
            if isinstance(n, ast.expr) and getattr(n, "lineno", None) is not None:
                ns, ne = src.node_start(n), src.node_end(n)
                if s < ns and ne < e and not text[s + 1:ns].strip("( \t\n") \
                        and not text[ne:e - 1].strip(") \t\n"):
                    return n
    return None


_PREC_CLASSES = ((ast.Add, ast.Sub), (ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.MatMult),
                 (ast.BitOr,), (ast.BitAnd,), (ast.BitXor,), (ast.LShift, ast.RShift))


def _prec_class(op):
    for i, c in enumerate(_PREC_CLASSES):
        if isinstance(op, c):
            return i
    return None


def _chain_operands(node, src):
    """Flatten a left-associative chain of same-precedence binary operators
    (or a BoolOp) into its operand nodes."""
    if isinstance(node, ast.BoolOp):
        return list(node.values)
    if not isinstance(node, ast.BinOp) or _prec_class(node.op) is None:
        return None
    cls = _prec_class(node.op)
    out = [node.right]
    cur = node
    while True:
        left = cur.left
        if isinstance(left, ast.BinOp) and _prec_class(left.op) == cls and \
                src.node_start(left) == src.node_start(cur):
            out.append(left.right)
            cur = left
        else:
            out.append(left)
            break
    out.reverse()
    return out


def _match_operand_chain(tree, src, text, s, e):
    """Selection covering several consecutive operands of one operator chain
    (e.g. ``b + c`` in ``a + b + c``): return the chain node, else None."""
    if s >= e:
        return None
    best = None
    for n in ast.walk(tree):
        if not isinstance(n, (ast.BinOp, ast.BoolOp)) or getattr(n, "lineno", None) is None:
            continue
        ns, ne = src.node_start(n), src.node_end(n)
        if not (ns <= s and e <= ne) or (ns, ne) == (s, e):
            continue
        ops = _chain_operands(n, src)
        if not ops or len(ops) < 3:
            continue
        starts = [src.node_start(o) for o in ops]
        ends = [src.node_end(o) for o in ops]
        if s in starts and e in ends and starts.index(s) < ends.index(e):
            if best is None or (ne - ns) < (src.node_end(best) - src.node_start(best)):
                best = n
    return best


def _token_spans(text, src):
    import tokenize
    spans = []
    skip = (tokenize.NEWLINE, tokenize.NL, tokenize.INDENT, tokenize.DEDENT,
            tokenize.COMMENT, tokenize.ENDMARKER)
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type in skip:
                continue
            a = src.off(tok.start[0], tok.start[1])
            b = src.off(tok.end[0], tok.end[1])
            if b > a:
                spans.append((a, b))
    except Exception:
        return []
    return spans


def extract_variable(path, line, col, until, name, project=None, diff=False):
    text, lines = read_source(path)
    if not _valid_ident(name):
        raise SithError("invalid identifier: %r" % name)
    ul, uc = until
    _check_range(lines, line, col)
    if 1 <= ul <= len(lines):
        uc = min(uc, len(lines[ul - 1]))
    _check_range(lines, ul, uc)
    root = project_root(path, project)
    apath = os.path.abspath(path)
    tree = _parse_strict(text)
    src = _Src(text)
    s = src.off(line, col)
    e = src.off(ul, uc)
    if e < s:
        s, e = e, s
    raw_s, raw_e = s, e

    def _trim(a, b):
        while a < b and text[a].isspace():
            a += 1
        while b > a and text[b - 1].isspace():
            b -= 1
        return a, b

    s, e = _trim(s, e)
    if s >= e and raw_s == raw_e and raw_s < len(text) and \
            not text[raw_s].isspace():
        # zero-width selection with an inclusive end column: select the
        # token starting at the cursor
        for a, b in _token_spans(text, src):
            if a <= raw_s < b:
                s, e = a, b
                raw_s, raw_e = a, b
                break
    if s >= e:
        raise SithError("selection is not a complete expression")
    parents = _parent_map(tree)
    found = None
    cands = [(s, e)]
    # snap the selection to whole tokens (a position inside a token selects it)
    toks = _token_spans(text, src)
    if toks:
        st = [t for t in toks if t[1] > raw_s]
        en = [t for t in toks if t[0] < raw_e]
        if st and en:
            ts, te = st[0][0], en[-1][1]
            if ts < te and (ts, te) not in cands:
                cands.append((ts, te))
            # inclusive end column: the token starting exactly at the end
            inc = [t for t in toks if t[0] == raw_e]
            if inc and (ts, inc[0][1]) not in cands:
                cands.append((ts, inc[0][1]))
    if raw_e < len(text) and not text[raw_e].isspace() and text[raw_e] != "#":
        cands.append((s, raw_e + 1))  # tolerate an inclusive end column
    for cs, ce in cands:
        found = _match_expr(tree, src, text, cs, ce)
        if found is not None:
            s, e = cs, ce
            break
    if found is None and toks:
        # Lenient: drop unbalanced surrounding punctuation tokens
        # (e.g. a trailing ')' or ',' caught by an inclusive end column).
        sel = [t for t in toks if t[1] > raw_s and t[0] < raw_e]
        if raw_e < len(text):
            sel += [t for t in toks if t[0] == raw_e and t not in sel]
        opens, closes = "([{", ")]}"
        def _bal(ts):
            depth = 0
            for a, b in ts:
                tt = text[a:b]
                if tt in opens:
                    depth += 1
                elif tt in closes:
                    depth -= 1
                    if depth < 0:
                        return False
            return depth == 0
        tried = 0
        while sel and tried < 8 and found is None:
            tried += 1
            changed = False
            while sel and text[sel[-1][0]:sel[-1][1]] in (",", ";", ":") + tuple(closes) \
                    and not _bal(sel):
                sel = sel[:-1]
                changed = True
            while sel and text[sel[-1][0]:sel[-1][1]] in (",", ";"):
                sel = sel[:-1]
                changed = True
            while sel and text[sel[0][0]:sel[0][1]] in ("(", "[", "{", ",", "=") \
                    and not _bal(sel):
                sel = sel[1:]
                changed = True
            while sel and text[sel[0][0]:sel[0][1]] in (",", "="):
                sel = sel[1:]
                changed = True
            if sel:
                cs, ce = sel[0][0], sel[-1][1]
                found = _match_expr(tree, src, text, cs, ce)
                if found is not None:
                    s, e = cs, ce
                    break
            if not changed and len(sel) > 2 and \
                    text[sel[0][0]:sel[0][1]] + text[sel[-1][0]:sel[-1][1]] in ("()", "[]", "{}") \
                    and _bal(sel[1:-1]):
                sel = sel[1:-1]
                changed = True
            if not changed:
                break
    if found is None:
        spans = [(s, e)] + [c for c in cands if c != (s, e)]
        for cs, ce in spans:
            found = _match_operand_chain(tree, src, text, cs, ce)
            if found is not None:
                s, e = cs, ce
                break
    if found is None:
        raise SithError("selection is not a complete expression")
    if isinstance(found, (ast.Starred, ast.Slice)) or \
            getattr(found, "ctx", None) is not None and not isinstance(found.ctx, ast.Load):
        raise SithError("selection is not a complete expression")
    par = parents.get(id(found))
    if isinstance(par, (ast.keyword, ast.arg, ast.comprehension)) and False:
        pass
    if isinstance(par, ast.JoinedStr) or isinstance(found, ast.FormattedValue):
        raise SithError("selection is not a complete expression")
    stmt = found
    while stmt is not None and not isinstance(stmt, ast.stmt):
        stmt = parents.get(id(stmt))
    if stmt is None:
        raise SithError("selection is not a complete expression")
    # An ``elif`` test is evaluated as part of the enclosing ``if`` chain:
    # the assignment must go before the top-level ``if``.
    while isinstance(stmt, ast.If):
        p = parents.get(id(stmt))
        if isinstance(p, ast.If) and p.orelse and p.orelse[0] is stmt and \
                src.lines[stmt.lineno - 1][_char_col(src.lines[stmt.lineno - 1],
                                                     stmt.col_offset):].startswith("elif"):
            stmt = p
        else:
            break
    expr = text[s:e]
    if isinstance(found, ast.GeneratorExp) and not _is_bracketed(expr):
        expr = "(" + expr + ")"
    elif "\n" in expr and not _is_bracketed(expr):
        try:
            ast.parse("%s = %s\n" % (name, expr))
        except SyntaxError:
            expr = "(" + expr + ")"
    first = getattr(stmt, "decorator_list", None)
    sline = min([stmt.lineno] + [d.lineno for d in (first or [])])
    if sline != stmt.lineno and found.lineno >= stmt.lineno:
        sline = stmt.lineno if False else sline
    ind = _indent_of(lines[sline - 1])
    ins = src.offs[sline - 1]
    new = _apply_edits(text, [(s, e, name), (ins, ins, "%s%s = %s\n" % (ind, name, expr))])
    rel = _rel(root, apath)
    return _refactor_result(root, {rel: text}, {rel: new}, {}, diff)


# ----------------------------- extract function ----------------------------

_STMT_LIST_FIELDS = ("body", "orelse", "finalbody")


def _stmt_lists(node):
    for f in _STMT_LIST_FIELDS:
        v = getattr(node, f, None)
        if isinstance(v, list) and v and isinstance(v[0], ast.stmt):
            yield v
    for h in getattr(node, "handlers", None) or []:
        yield h.body
    for c in getattr(node, "cases", None) or []:
        yield c.body


def _stmt_start_line(st):
    return min([st.lineno] + [d.lineno for d in getattr(st, "decorator_list", []) or []])


def _find_stmt_selection(tree, src, line, col, ul, uc):
    """Return (stmts, ancestors) or None."""
    lines = src.lines
    # normalize end: selection ending at column 0 of the next line
    end_line, end_col = ul, uc
    if end_col == 0 and end_line > line:
        end_line -= 1
        end_col = len(lines[end_line - 1])
    if line == end_line and col >= end_col:
        return None
    if lines[line - 1][:col].strip():
        return None
    if lines[end_line - 1][end_col:].strip() and \
            not lines[end_line - 1][end_col:].strip().startswith("#"):
        return None

    best = []

    def visit(node, anc):
        for lst in _stmt_lists(node):
            for i, st in enumerate(lst):
                if _stmt_start_line(st) == line:
                    for j in range(i, len(lst)):
                        last = lst[j]
                        if last.end_lineno == end_line and \
                                _char_col(lines[end_line - 1], last.end_col_offset) <= end_col and \
                                lines[end_line - 1][_char_col(lines[end_line - 1], last.end_col_offset):end_col].strip(" \t;")[:1] in ("", "#"):
                            best.append((lst[i:j + 1], anc + [node]))
                            return True
                        if last.end_lineno > end_line:
                            break
            for st in lst:
                if _stmt_start_line(st) <= line and st.end_lineno >= end_line:
                    if visit(st, anc + [node]):
                        return True
        return False

    visit(tree, [])
    return best[0] if best else None


def _bound_in(nodes, include_defs=True):
    """Names bound by statements in nodes (not descending into nested scopes)."""
    out = set()
    for st in nodes:
        for n in _walk_no_scopes(st):
            if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
                out.add(n.id)
            elif isinstance(n, ast.ExceptHandler) and n.name:
                out.add(n.name)
            elif include_defs and isinstance(n, FUNC_TYPES + (ast.ClassDef,)):
                out.add(n.name)
            elif include_defs and isinstance(n, (ast.Import, ast.ImportFrom)):
                for a in n.names:
                    if a.name != "*":
                        out.add(a.asname or a.name.split(".")[0])
            if include_defs and isinstance(n, ast.stmt):
                for ch in ast.iter_child_nodes(n):
                    if isinstance(ch, FUNC_TYPES + (ast.ClassDef,)):
                        out.add(ch.name)
    return out


def _func_locals(fn):
    a = fn.args
    out = set(x.arg for x in list(a.posonlyargs) + list(a.args) + list(a.kwonlyargs))
    if a.vararg:
        out.add(a.vararg.arg)
    if a.kwarg:
        out.add(a.kwarg.arg)
    out |= _bound_in(fn.body)
    decl = set()
    for st in fn.body:
        for n in _walk_no_scopes(st):
            if isinstance(n, (ast.Global, ast.Nonlocal)):
                decl.update(n.names)
    return out - decl


class _FlowVisitor(object):
    """Visit names in evaluation order, tracking reads before assignment."""

    def __init__(self):
        self.assigned = set()
        self.reads = []         # (name, pos) read before assigned in selection
        self.stores = []        # (name, pos) in order
        self.local_scopes = []  # sets of names local to nested scopes

    def local(self, name):
        return any(name in s for s in self.local_scopes)

    def read(self, n):
        if self.local(n.id):
            return
        if n.id not in self.assigned:
            self.reads.append((n.id, (n.lineno, n.col_offset)))

    def store(self, name, pos):
        if self.local(name):
            return
        self.assigned.add(name)
        self.stores.append((name, pos))

    def visit(self, node):
        if node is None:
            return
        if isinstance(node, list):
            for x in node:
                self.visit(x)
            return
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                self.read(node)
            else:
                self.store(node.id, (node.lineno, node.col_offset))
            return
        if isinstance(node, ast.Assign):
            self.visit(node.value)
            self.visit(node.targets)
            return
        if isinstance(node, ast.AugAssign):
            self.visit(node.value)
            if isinstance(node.target, ast.Name):
                self.read(node.target)
                self.store(node.target.id, (node.target.lineno, node.target.col_offset))
            else:
                self.visit(node.target)
            return
        if isinstance(node, ast.AnnAssign):
            self.visit(node.value)
            self.visit(node.target)
            return
        if isinstance(node, ast.NamedExpr):
            self.visit(node.value)
            self.visit(node.target)
            return
        if isinstance(node, (ast.For, ast.AsyncFor)):
            self.visit(node.iter)
            self.visit(node.target)
            self.visit(node.body)
            self.visit(node.orelse)
            return
        if isinstance(node, FUNC_TYPES):
            self.visit(node.decorator_list)
            a = node.args
            self.visit(a.defaults)
            self.visit([d for d in a.kw_defaults if d is not None])
            self.store(node.name, (node.lineno, node.col_offset))
            self.local_scopes.append(_func_locals(node))
            self.visit(node.body)
            self.local_scopes.pop()
            return
        if isinstance(node, ast.Lambda):
            a = node.args
            self.visit(a.defaults)
            names = set(x.arg for x in list(a.posonlyargs) + list(a.args) + list(a.kwonlyargs))
            if a.vararg:
                names.add(a.vararg.arg)
            if a.kwarg:
                names.add(a.kwarg.arg)
            self.local_scopes.append(names)
            self.visit(node.body)
            self.local_scopes.pop()
            return
        if isinstance(node, ast.ClassDef):
            self.visit(node.decorator_list)
            self.visit(node.bases)
            self.visit(node.keywords)
            self.store(node.name, (node.lineno, node.col_offset))
            self.local_scopes.append(_bound_in(node.body))
            self.visit(node.body)
            self.local_scopes.pop()
            return
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            names = set()
            for g in node.generators:
                for n in ast.walk(g.target):
                    if isinstance(n, ast.Name):
                        names.add(n.id)
            if node.generators:
                self.visit(node.generators[0].iter)
            self.local_scopes.append(names)
            for k, g in enumerate(node.generators):
                if k:
                    self.visit(g.iter)
                self.visit(g.ifs)
            if isinstance(node, ast.DictComp):
                self.visit(node.key)
                self.visit(node.value)
            else:
                self.visit(node.elt)
            self.local_scopes.pop()
            return
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                if a.name != "*":
                    self.store(a.asname or a.name.split(".")[0], (node.lineno, node.col_offset))
            return
        if isinstance(node, ast.ExceptHandler):
            self.visit(node.type)
            if node.name:
                self.store(node.name, (node.lineno, node.col_offset))
            self.visit(node.body)
            return
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            return
        for ch in ast.iter_child_nodes(node):
            self.visit(ch)


def _module_var_names(tree, exclude):
    """Module-level names bound as variables (not def/class/import)."""
    out = set()
    for st in tree.body:
        if any(st is x for x in exclude):
            continue
        out |= _bound_in([st], include_defs=False)
    return out


def _has_return(stmts):
    for st in stmts:
        for n in _walk_no_scopes(st):
            if isinstance(n, ast.Return):
                return True
    return False


def extract_function(path, line, col, until, name, project=None, diff=False):
    text, lines = read_source(path)
    if not _valid_ident(name):
        raise SithError("invalid identifier: %r" % name)
    ul, uc = until
    _check_range(lines, line, col)
    if 1 <= ul <= len(lines):
        uc = min(uc, len(lines[ul - 1]))
    _check_range(lines, ul, uc)
    if (ul, uc) < (line, col):
        line, col, ul, uc = ul, uc, line, col
    root = project_root(path, project)
    apath = os.path.abspath(path)
    tree = _parse_strict(text)
    src = _Src(text)
    sel = _find_stmt_selection(tree, src, line, col, ul, uc)
    if sel is None:
        raise SithError("selection must span one or more complete statements")
    stmts, anc = sel
    first, last = stmts[0], stmts[-1]
    sel_start = _stmt_start_line(first)
    sel_end = last.end_lineno
    # enclosing function / class
    container = None
    container_parent = None
    for i in range(len(anc) - 1, -1, -1):
        if isinstance(anc[i], FUNC_TYPES + (ast.ClassDef,)):
            container = anc[i]
            container_parent = anc[i - 1] if i > 0 else None
            break
    enclosing_funcs = [a for a in anc if isinstance(a, FUNC_TYPES)]
    # analysis
    fv = _FlowVisitor()
    fv.visit(stmts)
    if container is not None and isinstance(container, FUNC_TYPES):
        outer_locals = set()
        for fn in enclosing_funcs:
            outer_locals |= _func_locals(fn)
        scope_body_owner = container
    else:
        outer_locals = None
        scope_body_owner = container if container is not None else tree
    if container is None:
        defined_outside = _module_var_names(tree, ())
        # names bound at module level only inside the selection don't count
        outside = set()
        for st in tree.body:
            if any(st is x for x in stmts):
                continue
            if _stmt_start_line(st) >= sel_start and st.end_lineno <= sel_end:
                continue
            outside |= _bound_in([st], include_defs=False)
        # names bound in compound statements surrounding the selection
        for a in anc:
            if a is tree:
                continue
        for st in ast.walk(tree):
            pass
        defined_outside = outside | _outer_bound(anc, stmts)
    elif isinstance(container, ast.ClassDef):
        defined_outside = _bound_in([s for s in container.body if not any(s is x for x in stmts)])
        if enclosing_funcs:
            for fn in enclosing_funcs:
                defined_outside |= _func_locals(fn)
    else:
        defined_outside = outer_locals
    params = []
    for nm, pos in sorted(fv.reads, key=lambda t: t[1]):
        if nm in defined_outside and nm not in params:
            params.append(nm)
    # outputs: assigned in selection and read after it
    after_reads = set()
    for n in ast.walk(scope_body_owner):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and \
                (n.lineno, n.col_offset) > (sel_end, last.end_col_offset):
            after_reads.add(n.id)
    # loops: names read anywhere in an enclosing loop body also count
    for a in anc:
        if isinstance(a, (ast.For, ast.AsyncFor, ast.While)):
            for n in ast.walk(a):
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and \
                        n.lineno < sel_start:
                    after_reads.add(n.id)
    outputs = []
    for nm, pos in fv.stores:
        if nm in after_reads and nm not in outputs:
            outputs.append(nm)
    ends_with_return = isinstance(last, ast.Return)
    if ends_with_return:
        outputs = []
    # method handling
    is_method = isinstance(container, FUNC_TYPES) and isinstance(container_parent, ast.ClassDef)
    decorator = ""
    call_prefix = ""
    fparams = list(params)
    if is_method:
        decos = [_dotted(d) if not isinstance(d, ast.Call) else None for d in container.decorator_list]
        allargs = list(container.args.posonlyargs) + list(container.args.args)
        if "staticmethod" in decos or not allargs:
            decorator = "@staticmethod"
            call_prefix = container_parent.name + "."
        else:
            selfname = allargs[0].arg
            if "classmethod" in decos:
                decorator = "@classmethod"
            fparams = [selfname] + [p for p in params if p != selfname]
            params = [p for p in params if p != selfname]
            call_prefix = selfname + "."
    # body text
    body_lines = lines[sel_start - 1:sel_end]
    sel_indent = _indent_of(lines[sel_start - 1])
    if container is not None:
        ins_line = _stmt_start_line(container)
        f_indent = _indent_of(lines[ins_line - 1])
    else:
        ins_line = sel_start
        f_indent = sel_indent
    unit = "    "
    new_body = []
    for bl in body_lines:
        if not bl.strip():
            new_body.append("")
        elif bl.startswith(sel_indent):
            new_body.append(f_indent + unit + bl[len(sel_indent):])
        else:
            new_body.append(f_indent + unit + bl.lstrip())
    if outputs:
        new_body.append(f_indent + unit + "return " + ", ".join(outputs))
    func_lines = []
    if decorator:
        func_lines.append(f_indent + decorator)
    func_lines.append("%sdef %s(%s):" % (f_indent, name, ", ".join(fparams)))
    func_lines.extend(new_body)
    blank = 2 if not f_indent else 1
    func_text = "\n".join(func_lines) + "\n" + "\n" * blank
    call = "%s%s(%s)" % (call_prefix, name, ", ".join(params))
    if ends_with_return:
        call_stmt = "return " + call
    elif outputs:
        call_stmt = "%s = %s" % (", ".join(outputs), call)
    else:
        call_stmt = call
    s_off = src.offs[sel_start - 1]
    e_off = src.offs[sel_end] if sel_end < len(src.offs) else len(text)
    trailing_nl = text[e_off - 1:e_off] == "\n" if e_off > s_off else False
    call_text = sel_indent + call_stmt + ("\n" if trailing_nl else "")
    ins_off = src.offs[ins_line - 1]
    if ins_off == s_off:
        new = text[:s_off] + func_text + call_text + text[e_off:]
    else:
        new = _apply_edits(text, [(s_off, e_off, call_text), (ins_off, ins_off, func_text)])
    rel = _rel(root, apath)
    return _refactor_result(root, {rel: text}, {rel: new}, {}, diff)


def _outer_bound(anc, stmts):
    """Names bound in module-level compound statements around the selection
    (outside of the selected statements)."""
    out = set()
    sel_ids = set(id(s) for s in stmts)
    for a in anc:
        if isinstance(a, ast.Module) or isinstance(a, FUNC_TYPES + (ast.ClassDef,)):
            continue
        for n in _walk_no_scopes(a):
            if id(n) in sel_ids:
                continue
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                inside = any(s.lineno <= n.lineno <= s.end_lineno for s in stmts)
                if not inside:
                    out.add(n.id)
    return out


# ----------------------------- errors --------------------------------------

def syntax_errors(path):
    text, lines = read_source(path)
    work = list(lines)
    errors = []
    seen = set()
    for _ in range(50):
        try:
            compile("\n".join(work), path, "exec", ast.PyCF_ONLY_AST)
            break
        except (SyntaxError, ValueError) as e:
            if not isinstance(e, SyntaxError):
                errors.append({"line": 1, "column": 0, "until_line": 1, "until_column": 0,
                               "message": str(e)})
                break
            ln = e.lineno or len(work)
            ln = min(max(ln, 1), len(work))
            off = (e.offset or 1) - 1
            lt = lines[ln - 1] if ln <= len(lines) else ""
            c = max(0, min(_char_col(lt, off) if off >= 0 else 0, len(lt)))
            el = getattr(e, "end_lineno", None) or ln
            eo = getattr(e, "end_offset", None)
            if el < ln:
                el = ln
            el = min(el, len(lines))
            elt = lines[el - 1] if el >= 1 else ""
            ec = c if eo is None or eo <= 0 else max(0, min(_char_col(elt, eo - 1), len(elt)))
            if (el, ec) < (ln, c):
                el, ec = ln, c
            key = (ln, c, e.msg)
            if key in seen:
                break
            seen.add(key)
            errors.append({"line": ln, "column": c, "until_line": el, "until_column": ec,
                           "message": e.msg})
            # neutralize the offending line(s) and keep going
            idx = ln - 1
            while idx > 0 and not work[idx].strip():
                idx -= 1
            before = list(work)
            work[idx] = _replacement(work, idx, work[idx])
            if work == before:
                break
    errors.sort(key=lambda d: (d["line"], d["column"]))
    return errors


# ---------------------------------------------------------------------------
# Scope context
# ---------------------------------------------------------------------------

def scope_context(path, line, col):
    text, lines = read_source(path)
    check_pos(lines, line, col)
    tree = robust_parse(text, line)
    line_text = lines[line - 1]
    stripped = line_text.lstrip()
    cur_indent = len(line_text) - len(stripped) if stripped.strip() else col
    out = []
    node = tree
    while True:
        found = None
        for child in _scope_children(getattr(node, "body", [])):
            if _contains(child, line, col, cur_indent, lines):
                found = child
        if found is None:
            break
        out.append({"name": found.name,
                    "type": "class" if isinstance(found, ast.ClassDef) else "function",
                    "line": found.lineno, "column": found.col_offset})
        node = found
    return out


# ---------------------------------------------------------------------------
# Python environments
# ---------------------------------------------------------------------------

_ENV_PROBE = ("import sys, json\n"
              "print(json.dumps({'version': '%d.%d.%d' % tuple(sys.version_info[:3]),"
              " 'prefix': sys.prefix,"
              " 'base_prefix': getattr(sys, 'base_prefix', getattr(sys, 'real_prefix', sys.prefix)),"
              " 'real_prefix': getattr(sys, 'real_prefix', None),"
              " 'executable': sys.executable,"
              " 'sys_path': [p for p in sys.path if p]}))\n")


def _pyvenv_cfg(exe):
    """Return (venv_dir, cfg_dict) if a pyvenv.cfg sits next to/above exe."""
    d = os.path.dirname(os.path.abspath(exe))
    for cand in (os.path.dirname(d), d):
        cfg = os.path.join(cand, "pyvenv.cfg")
        if os.path.isfile(cfg):
            out = {}
            try:
                with open(cfg, "r", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        if "=" in line:
                            k, v = line.split("=", 1)
                            out[k.strip().lower()] = v.strip()
            except OSError:
                pass
            return cand, out
    return None, None


_VER_RE1 = _re.compile(r"Python\s+(\d+\.\d+(?:\.\d+)?)")
_VER_RE2 = _re.compile(r"(?<![\d.])(\d+\.\d+\.\d+)(?![\d])")
_VER_RE3 = _re.compile(r"(?<![\d.])(\d+\.\d+)(?![\d.])")


def _parse_version_text(text):
    for rx in (_VER_RE1, _VER_RE2):
        m = rx.search(text or "")
        if m:
            return m.group(1)
    return None


def _run_capture(argv):
    import subprocess
    try:
        r = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           stdin=subprocess.DEVNULL, timeout=20,
                           cwd=os.path.dirname(os.path.abspath(argv[0])) or None)
    except Exception:
        return None, "", ""
    return (r.returncode, r.stdout.decode("utf-8", "replace"),
            r.stderr.decode("utf-8", "replace"))


_PREFIX_KEYS = ("prefix", "sys_prefix", "sys.prefix")
_PATH_KEYS = ("sys_path", "path", "sys.path", "syspath")


def _parse_probe_output(out):
    """Extract a dict describing the interpreter from probe output; tolerant of
    pretty-printed JSON, noise around it and simple key=value text."""
    text = (out or "").strip()
    if not text:
        return None
    cands = []
    try:
        cands.append(json.loads(text))
    except Exception:
        pass
    for line in reversed(text.splitlines()):
        try:
            cands.append(json.loads(line))
        except Exception:
            pass
    dec = json.JSONDecoder()
    i = text.find("{")
    while i != -1 and len(cands) < 50:
        try:
            v, _ = dec.raw_decode(text[i:])
            cands.append(v)
        except Exception:
            pass
        i = text.find("{", i + 1)
    for c in cands:
        if isinstance(c, dict) and any(k in c for k in ("version", "version_info")):
            return dict(c)
    kv = {}
    for line in text.splitlines():
        m = _re.match(r"\s*([A-Za-z_.]+)\s*[:=]\s*(.*\S)\s*$", line)
        if m:
            kv[m.group(1).lower()] = m.group(2)
    if "version" in kv and any(k in kv for k in _PREFIX_KEYS):
        return kv
    return None


def _normalize_probe(info, exe):
    v = info.get("version")
    if v is None:
        v = info.get("version_info")
    if isinstance(v, (list, tuple)):
        v = ".".join(str(x) for x in v[:3])
    v = str(v) if v is not None else ""
    pv = _parse_version_text("Python " + v) or _parse_version_text(v)
    if not pv:
        m = _VER_RE3.search(v)
        pv = m.group(1) if m else None
    if not pv:
        return None
    info["version"] = pv
    if not info.get("prefix"):
        for k in _PREFIX_KEYS:
            if info.get(k):
                info["prefix"] = info[k]
                break
    sp = None
    for k in _PATH_KEYS:
        if isinstance(info.get(k), list):
            sp = info[k]
            break
        if isinstance(info.get(k), str) and info.get(k).startswith("["):
            try:
                sp = json.loads(info[k])
                break
            except Exception:
                pass
    info["sys_path"] = [str(p) for p in (sp or []) if p]
    if "base_prefix" not in info:
        info["base_prefix"] = info.get("prefix")
    return info


def _text_prefix(out, exe):
    exe_abs = os.path.abspath(exe)
    for line in (out or "").splitlines():
        s = line.strip()
        if s and os.path.isabs(s) and s != exe_abs and " " not in s \
                and not s.startswith("{"):
            return s
    return None


def _probe_python(exe):
    if not (os.path.isfile(exe) and os.access(exe, os.X_OK)):
        return None
    venv_dir, cfg = _pyvenv_cfg(exe)
    info = None
    rc, out, err = _run_capture([exe, "-c", _ENV_PROBE])
    if rc == 0:
        info = _parse_probe_output(out)
    if info is None:
        info = _parse_probe_output(out + "\n" + err)
    if info is not None:
        info = _normalize_probe(info, exe)
    if info is not None:
        info["is_virtualenv"] = bool(info.get("real_prefix")) or \
            os.path.normcase(os.path.abspath(info.get("prefix") or "")) != \
            os.path.normcase(os.path.abspath(info.get("base_prefix") or "")) or \
            venv_dir is not None or _looks_like_venv(exe)
        for k in ("is_virtualenv", "is_venv", "virtualenv", "venv"):
            if k in info and k != "is_virtualenv_computed":
                try:
                    if _parse_bool(info[k] if not isinstance(info[k], str)
                                   else info[k].strip()):
                        info["is_virtualenv"] = True
                except ValueError:
                    pass
        info["version"] = str(info["version"])
        return info
    # Fallback: minimal / fake interpreters that only report a version.
    version = None
    texts = [out + "\n" + err]
    rc2, out2, err2 = _run_capture([exe, "--version"])
    if rc2 is not None:
        texts.insert(0, out2 + "\n" + err2)
    for t in texts:
        version = _parse_version_text(t)
        if version:
            break
    if version is None and cfg:
        version = cfg.get("version") or cfg.get("version_info")
        if version:
            version = _parse_version_text("Python " + version) or version
    if not version:
        return None
    prefix = _text_prefix(out, exe)
    sp = []
    if prefix is None:
        p_rc, p_out, p_err = _run_capture([exe, "-c", "import sys; print(sys.prefix)"])
        if p_rc == 0:
            prefix = _text_prefix(p_out, exe)
    if prefix is not None:
        s_rc, s_out, _ = _run_capture(
            [exe, "-c", "import sys, json; print(json.dumps(sys.path))"])
        if s_rc == 0:
            try:
                v = json.loads(s_out.strip().splitlines()[-1])
                if isinstance(v, list):
                    sp = [str(x) for x in v if x]
            except Exception:
                pass
    if prefix is None and cfg:
        for k in ("prefix", "sys_prefix", "sys.prefix"):
            if cfg.get(k):
                prefix = cfg[k]
                break
    if prefix is None:
        if venv_dir is not None:
            prefix = venv_dir
        else:
            prefix = os.path.dirname(os.path.dirname(os.path.abspath(exe)))
    return {"version": version, "prefix": prefix, "base_prefix": prefix,
            "real_prefix": None, "executable": exe, "sys_path": sp,
            "is_virtualenv": venv_dir is not None or _looks_like_venv(exe),
            "_fallback": True}


def _looks_like_venv(exe):
    d = os.path.dirname(os.path.abspath(exe))
    if os.environ.get("VIRTUAL_ENV"):
        ve = os.path.normcase(os.path.abspath(os.environ["VIRTUAL_ENV"]))
        if os.path.normcase(os.path.dirname(d)) == ve:
            return True
    for n in ("activate", "activate.bat", "Activate.ps1"):
        if os.path.isfile(os.path.join(d, n)):
            return True
    return False


def _resolve_exe(exe):
    import shutil
    if os.sep in exe or (os.altsep and os.altsep in exe):
        p = os.path.abspath(os.path.expanduser(exe))
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
        return None
    w = shutil.which(exe)
    return os.path.abspath(w) if w else None


def _env_record(exe, info):
    return {"executable": exe, "version": info["version"],
            "is_virtualenv": bool(info["is_virtualenv"])}


def _version_key(v):
    out = []
    for part in str(v).split("."):
        m = _re.match(r"\d+", part)
        out.append(int(m.group(0)) if m else 0)
    return tuple(out)


def _sort_envs(envs):
    envs.sort(key=lambda e: e["executable"])
    envs.sort(key=lambda e: _version_key(e["version"]), reverse=True)
    return envs


_PY_NAME = _re.compile(r"^python(\d+(\.\d+)?)?(\.exe)?$")


def _venv_python(d):
    for rel in (os.path.join("bin", "python"), os.path.join("Scripts", "python.exe"),
                os.path.join("bin", "python3")):
        p = os.path.join(d, rel)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return os.path.abspath(p)
    return None


def _subdirs(d):
    try:
        return [os.path.join(d, n) for n in sorted(os.listdir(d))
                if os.path.isdir(os.path.join(d, n))]
    except OSError:
        return []


def _dedupe_candidates(cands):
    """Group candidates by resolved path; prefer the candidate that is itself
    the resolved path, else the first one seen."""
    order = []
    groups = {}
    for exe in cands:
        try:
            real = os.path.realpath(exe)
        except OSError:
            real = exe
        key = os.path.normcase(real)
        if key not in groups:
            groups[key] = []
            order.append(key)
        if exe not in groups[key]:
            groups[key].append(exe)
    out = []
    for key in order:
        g = groups[key]
        pick = g[0]
        for e in g:
            if os.path.normcase(e) == key:
                pick = e
                break
        out.append(pick)
    return out


def _default_venv_dirs(path=None, project=None):
    dirs = []
    if path is not None:
        dirs.append(os.path.abspath(path))
        dirs.extend(_subdirs(os.path.abspath(path)))
    venv_env = os.environ.get("VIRTUAL_ENV")
    if venv_env:
        dirs.append(os.path.abspath(venv_env))
    for base in {os.path.expanduser("~"), os.environ.get("HOME") or ""}:
        if base:
            dirs.extend(_subdirs(os.path.join(base, ".virtualenvs")))
    bases = [os.getcwd()]
    if project:
        bases.append(os.path.abspath(project))
    else:
        root = _guess_project_root(os.getcwd())
        if root:
            bases.append(root)
    for b in bases:
        for n in (".venv", "venv"):
            dirs.append(os.path.join(b, n))
    return dirs


def _guess_project_root(start):
    d = os.path.abspath(start)
    markers = (".sith", ".git", "pyproject.toml", "setup.py", "setup.cfg")
    while True:
        if any(os.path.exists(os.path.join(d, m)) for m in markers):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def env_list():
    cands = []
    for d in (os.environ.get("PATH") or "").split(os.pathsep):
        if not d or not os.path.isdir(d):
            continue
        try:
            entries = sorted(os.listdir(d))
        except OSError:
            continue
        for n in entries:
            if _PY_NAME.match(n):
                p = os.path.abspath(os.path.join(d, n))
                if os.path.isfile(p) and os.access(p, os.X_OK):
                    cands.append(p)
    venv_cands = set()
    for d in _default_venv_dirs():
        exe = _venv_python(d)
        if exe:
            cands.append(exe)
            venv_cands.add(exe)
    if sys.executable:
        cands.append(os.path.abspath(sys.executable))
    envs = []
    for exe in _dedupe_candidates(cands):
        info = _probe_python(exe)
        if info is None:
            continue
        rec = _env_record(exe, info)
        if info.get("_fallback") and exe in venv_cands:
            rec["is_virtualenv"] = True
        envs.append(rec)
    return _sort_envs(envs)


def find_virtualenvs(path=None, project=None):
    if path is not None and not os.path.isdir(path):
        raise SithError("directory not found: %s" % path)
    cands = []
    for d in _default_venv_dirs(path, project):
        exe = _venv_python(d)
        if exe is not None:
            cands.append(exe)
    seen = set()
    envs = []
    for exe in cands:
        key = os.path.normcase(os.path.abspath(exe))
        if key in seen:
            continue
        seen.add(key)
        info = _probe_python(exe)
        if info is None:
            continue
        if not info["is_virtualenv"] and not info.get("_fallback"):
            continue
        rec = _env_record(exe, info)
        rec["is_virtualenv"] = True
        envs.append(rec)
    return _sort_envs(envs)


def env_info(exe=None):
    if exe is None:
        exe = "python3"
    p = _resolve_exe(exe)
    if p is None:
        raise SithError("python executable not found: %s" % exe)
    info = _probe_python(p)
    if info is None:
        raise SithError("not a valid python executable: %s" % exe)
    rec = _env_record(p, info)
    rec["prefix"] = info.get("prefix") or ""
    rec["sys_path"] = list(info.get("sys_path") or [])
    return rec


# ---------------------------------------------------------------------------
# Project configuration
# ---------------------------------------------------------------------------

PROJECT_DEFAULTS = {"environment_path": "", "sys_path": [], "added_sys_path": [],
                    "smart_sys_path": True}


def project_config_path(root):
    return os.path.join(root, ".sith", "project.json")


def read_project_config(root):
    p = project_config_path(root)
    if not os.path.isfile(p):
        return None
    try:
        with open(p, "rb") as f:
            data = json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _parse_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        if v.lower() == "true":
            return True
        if v.lower() == "false":
            return False
    raise ValueError(v)


def _str_list(v):
    if isinstance(v, str):
        return [v] if v else []
    if isinstance(v, list):
        return [x for x in v if isinstance(x, str) and x]
    return []


def apply_project_config(root, file_path=None):
    root = os.path.abspath(root)
    CONF["root"] = root
    CONF["file"] = os.path.abspath(file_path) if file_path else None
    cfg = read_project_config(root)
    if not cfg:
        return None
    CONF["sys_path"] = _str_list(cfg.get("sys_path"))
    CONF["added_sys_path"] = _str_list(cfg.get("added_sys_path"))
    for k in DEFAULT_SETTINGS:
        if k in cfg:
            try:
                SETTINGS[k] = _parse_bool(cfg[k])
            except ValueError:
                pass
    return cfg


def project_init(d, updates):
    d = os.path.abspath(d)
    if not os.path.isdir(d):
        raise SithError("directory not found: %s" % d)
    sdir = os.path.join(d, ".sith")
    path = os.path.join(sdir, "project.json")
    cfg = dict(PROJECT_DEFAULTS)
    cfg["sys_path"] = []
    cfg["added_sys_path"] = []
    if os.path.isfile(path):
        existing = read_project_config(d)
        if existing:
            cfg.update(existing)
    cfg.update(updates)
    try:
        os.makedirs(sdir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")
    except OSError as e:
        raise SithError("cannot write project config: %s" % e)
    return cfg


USAGE = ("usage: sith.py complete <file> <line> <col> [--fuzzy] [--project <dir>]\n"
         "       sith.py infer <file> <line> <col> [--project <dir>]\n"
         "       sith.py goto <file> <line> <col> [--follow-imports] [--project <dir>]\n"
         "       sith.py signatures <file> <line> <col> [--project <dir>]\n"
         "       sith.py references <file> <line> <col> [--scope file|project] [--project <dir>]\n"
         "       sith.py search <query> [--project <dir>]\n"
         "       sith.py names <file> [--all-scopes] [--project <dir>]\n"
         "       sith.py rename <file> <line> <col> --new-name <name> [--diff] [--project <dir>]\n"
         "       sith.py inline <file> <line> <col> [--diff] [--project <dir>]\n"
         "       sith.py extract-variable <file> <line> <col> --until <line>:<col> --name <name>"
         " [--diff] [--project <dir>]\n"
         "       sith.py extract-function <file> <line> <col> --until <line>:<col> --name <name>"
         " [--diff] [--project <dir>]\n"
         "       sith.py errors <file>\n"
         "       sith.py context <file> <line> <col> [--project <dir>]\n"
         "       sith.py env list | env find-virtualenvs [--path <dir>] | env info [<exe>]\n"
         "       sith.py project init [<dir>] [--environment <exe>] [--sys-path <p,...>]"
         " [--added-sys-path <p,...>]\n"
         "  (all commands accept --setting key=value; analysis commands accept"
         " --interpreter [--namespaces <file>])\n")

COMMANDS = ("complete", "infer", "goto", "signatures", "references", "search", "names",
            "rename", "inline", "extract-variable", "extract-function", "errors")
REFACTOR_COMMANDS = ("rename", "inline", "extract-variable", "extract-function")


def _emit(obj):
    data = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
    out = getattr(sys.stdout, "buffer", None)
    if out is not None:
        out.write((data + "\n").encode("utf-8"))
        out.flush()
    else:
        sys.stdout.write(data + "\n")


def _run_refactor(cmd, path, line, col, opts, diff, project):
    if cmd == "rename":
        if "--new-name" not in opts:
            raise SithError("--new-name is required")
        res = rename_refactor(path, line, col, opts["--new-name"], project, diff)
    elif cmd == "inline":
        res = inline_refactor(path, line, col, project, diff)
    else:
        if "--name" not in opts:
            raise SithError("--name is required")
        if "--until" not in opts:
            raise SithError("--until is required")
        if not _valid_ident(opts["--name"]):
            raise SithError("invalid identifier: %r" % opts["--name"])
        until = _parse_until(opts["--until"])
        fn = extract_variable if cmd == "extract-variable" else extract_function
        res = fn(path, line, col, until, opts["--name"], project, diff)
    if diff:
        out = getattr(sys.stdout, "buffer", None)
        if out is not None:
            out.write(res.encode("utf-8"))
            out.flush()
        else:
            sys.stdout.write(res)
    else:
        _emit(res)
    return 0


ANALYSIS_COMMANDS = ("complete", "infer", "goto", "signatures")


def _extract_globals(args, cmd):
    """Strip --setting/--interpreter/--namespaces; returns (rest, settings, interp, ns)."""
    rest = []
    settings = []
    interp = False
    ns = None
    i = 0
    while i < len(args):
        a = args[i]
        oname = a.split("=", 1)[0]
        if oname == "--setting":
            if "=" in a and a.startswith("--setting="):
                settings.append(a.split("=", 1)[1])
            elif i + 1 < len(args):
                settings.append(args[i + 1])
                i += 1
            else:
                raise SithError("--setting requires a value")
        elif a == "--interpreter" and cmd in ANALYSIS_COMMANDS:
            interp = True
        elif oname == "--namespaces" and cmd in ANALYSIS_COMMANDS:
            if a.startswith("--namespaces="):
                ns = a.split("=", 1)[1]
            elif i + 1 < len(args):
                ns = args[i + 1]
                i += 1
            else:
                raise SithError("--namespaces requires a value")
        else:
            rest.append(a)
        i += 1
    parsed = {}
    for st in settings:
        if "=" not in st:
            raise SithError("invalid setting (expected key=value): %s" % st)
        k, v = st.split("=", 1)
        k = k.strip()
        if k not in DEFAULT_SETTINGS:
            raise SithError("unknown setting: %s" % k)
        try:
            parsed[k] = _parse_bool(v.strip())
        except ValueError:
            raise SithError("invalid value for setting %s: %s" % (k, v))
    return rest, parsed, interp, ns


def _split_paths(v):
    return [x for x in (p.strip() for p in v.split(",")) if x]


def _main_env(args):
    if not args:
        raise SithError("usage: sith.py env list|find-virtualenvs|info")
    sub, rest = args[0], args[1:]
    if sub == "list":
        if rest:
            raise SithError("unexpected argument: %s" % rest[0])
        _emit({"environments": env_list()})
        return 0
    if sub == "find-virtualenvs":
        path = None
        project = None
        i = 0
        while i < len(rest):
            a = rest[i]
            if a in ("--path", "--project") and i + 1 < len(rest):
                if a == "--path":
                    path = rest[i + 1]
                else:
                    project = rest[i + 1]
                i += 1
            elif a.startswith("--path="):
                path = a.split("=", 1)[1]
            elif a.startswith("--project="):
                project = a.split("=", 1)[1]
            else:
                raise SithError("unexpected argument: %s" % a)
            i += 1
        _emit({"environments": find_virtualenvs(path, project)})
        return 0
    if sub == "info":
        exe = None
        for a in rest:
            if a.startswith("--"):
                raise SithError("unknown option %s" % a)
            if exe is not None:
                raise SithError("unexpected argument: %s" % a)
            exe = a
        if exe is None:
            cfg = read_project_config(os.getcwd())
            envp = cfg.get("environment_path") if cfg else None
            if isinstance(envp, str) and envp:
                exe = envp
        _emit(env_info(exe))
        return 0
    raise SithError("unknown env subcommand: %s" % sub)


def _main_project(args):
    if not args or args[0] != "init":
        raise SithError("usage: sith.py project init [<dir>] [--environment <exe>]"
                        " [--sys-path <p>[,<p>...]] [--added-sys-path <p>[,<p>...]]")
    rest = args[1:]
    d = None
    updates = {}
    i = 0
    flags = {"--environment": "environment_path", "--sys-path": "sys_path",
             "--added-sys-path": "added_sys_path"}
    while i < len(rest):
        a = rest[i]
        oname = a.split("=", 1)[0]
        if oname in flags:
            if "=" in a:
                v = a.split("=", 1)[1]
            elif i + 1 < len(rest):
                v = rest[i + 1]
                i += 1
            else:
                raise SithError("%s requires a value" % a)
            key = flags[oname]
            if key == "environment_path":
                updates[key] = v
            else:
                updates.setdefault(key, [])
                updates[key].extend(_split_paths(v))
        elif a.startswith("--"):
            raise SithError("unknown option %s" % a)
        elif d is None:
            d = a
        else:
            raise SithError("unexpected argument: %s" % a)
        i += 1
    cfg = project_init(d if d is not None else os.getcwd(), updates)
    _emit(cfg)
    return 0


def main(argv):
    if len(argv) < 1 or argv[0] not in COMMANDS + ("env", "project", "context"):
        sys.stderr.write(USAGE)
        return 1
    cmd = argv[0]
    try:
        args, cli_settings, interp, ns_path = _extract_globals(argv[1:], cmd)
        if ns_path is not None and not interp:
            raise SithError("--namespaces requires --interpreter")
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    global NAMESPACES
    SETTINGS.update(cli_settings)
    if cmd in ("env", "project"):
        try:
            return _main_env(args) if cmd == "env" else _main_project(args)
        except SithError as e:
            sys.stderr.write("error: %s\n" % e)
            return 1
    if interp and ns_path is not None:
        try:
            NAMESPACES = load_namespaces(ns_path)
        except SithError as e:
            sys.stderr.write("error: %s\n" % e)
            return 1
    fuzzy = False
    project = None
    follow = False
    all_scopes = False
    scope_mode = "file"
    diff = False
    opts = {}
    pos = []
    i = 0
    while i < len(args):
        a = args[i]
        oname = a.split("=", 1)[0]
        if a == "--diff" and cmd in REFACTOR_COMMANDS:
            diff = True
        elif (oname == "--new-name" and cmd == "rename") or \
                (oname in ("--until", "--name") and cmd in ("extract-variable", "extract-function")):
            if "=" in a:
                opts[oname] = a.split("=", 1)[1]
            elif i + 1 < len(args):
                opts[oname] = args[i + 1]
                i += 1
            else:
                sys.stderr.write("error: %s requires a value\n" % a)
                return 1
        elif a == "--fuzzy" and cmd == "complete":
            fuzzy = True
        elif a == "--follow-imports":
            follow = True
        elif a == "--all-scopes" and cmd == "names":
            all_scopes = True
        elif a == "--scope" and cmd == "references" and i + 1 < len(args):
            scope_mode = args[i + 1]
            i += 1
        elif a.startswith("--scope=") and cmd == "references":
            scope_mode = a.split("=", 1)[1]
        elif a == "--project" and i + 1 < len(args):
            project = args[i + 1]
            i += 1
        elif a.startswith("--project="):
            project = a.split("=", 1)[1]
        elif a.startswith("--") and len(a) > 2:
            sys.stderr.write("error: unknown option %s\n" % a)
            sys.stderr.write(USAGE)
            return 1
        else:
            pos.append(a)
        i += 1
    if scope_mode not in ("file", "project"):
        sys.stderr.write("error: --scope must be 'file' or 'project'\n")
        return 1
    need = {"search": 1, "names": 1, "errors": 1}.get(cmd, 3)
    if len(pos) != need:
        sys.stderr.write(USAGE)
        return 1
    if project is not None and not os.path.isdir(project):
        sys.stderr.write("error: project directory not found: %s\n" % project)
        return 1
    # Project config: CLI --setting overrides project config overrides defaults.
    fpath = pos[0] if cmd != "search" else None
    if project is not None:
        croot = project
    elif fpath is not None:
        croot = os.path.dirname(os.path.abspath(fpath))
    else:
        croot = os.getcwd()
    apply_project_config(croot, fpath)
    SETTINGS.update(cli_settings)
    line = col = 0
    if need == 3:
        try:
            line = int(pos[1])
            col = int(pos[2])
        except ValueError:
            sys.stderr.write("error: line and column must be integers\n")
            return 1
    try:
        if cmd == "context":
            _emit({"context": scope_context(pos[0], line, col)})
            return 0
        if cmd == "errors":
            _emit({"errors": syntax_errors(pos[0])})
            return 0
        if cmd in REFACTOR_COMMANDS:
            return _run_refactor(cmd, pos[0], line, col, opts, diff, project)
        if cmd == "complete":
            _emit({"completions": complete(pos[0], line, col, fuzzy, project)})
        elif cmd in ("infer", "goto"):
            try:
                defs = navigate(cmd, pos[0], line, col, project, follow)
            except (NotAName, SithError):
                raise
            except RecursionError:
                defs = []
            except Exception:
                defs = []
            if not defs and NAMESPACES:
                defs = ns_fallback_defs(pos[0], line, col)
            _emit({"definitions": defs})
        elif cmd == "signatures":
            try:
                sigs = signatures(pos[0], line, col, project)
            except SithError:
                raise
            except Exception:
                sigs = []
            _emit({"signatures": sigs})
        elif cmd == "references":
            try:
                refs = references(pos[0], line, col, scope_mode, project)
            except (NotAName, SithError):
                raise
            except Exception:
                refs = []
            _emit({"references": refs})
        elif cmd == "search":
            try:
                res = search(pos[0], project)
            except SithError:
                raise
            except Exception:
                res = []
            _emit({"results": res})
        elif cmd == "names":
            try:
                res = names(pos[0], all_scopes, project)
            except SithError:
                raise
            except Exception:
                res = []
            _emit({"names": res})
    except NotAName:
        sys.stderr.write("error: cursor is not on a name\n")
        return 1
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
    sys.exit(main(sys.argv[1:]))
