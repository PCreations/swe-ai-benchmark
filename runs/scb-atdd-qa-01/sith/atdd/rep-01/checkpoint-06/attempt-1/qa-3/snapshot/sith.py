#!/usr/bin/env python3
"""sith - a small static Python code-intelligence tool.

Usage:
    python sith.py complete <file> <line> <col> [--fuzzy]
    python sith.py infer <file> <line> <col>
    python sith.py goto <file> <line> <col>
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
import shutil
import subprocess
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
        self.dir = None  # package directory (regular or namespace package)


class ClassVal:
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope  # scope in which the class is defined


class InstanceVal:
    def __init__(self, cls):
        self.cls = cls


class FuncVal:
    def __init__(self, node, scope=None):
        self.node = node
        self.scope = scope  # scope in which the function is defined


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
    def __init__(self, path, tree, lines=None):
        self.path = path
        self.lines = lines or []
        self._qualmap = None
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
        if text.startswith("\ufeff"):
            text = text[1:]
        flines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        tree = tolerant_parse(flines)
    except (OSError, UnicodeDecodeError):
        return None
    ctx = FileCtx(path, tree, flines)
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
                    mp = getattr(self.ctx, "path", None)
                    if mp:
                        CUR_MOD.append(os.path.abspath(mp))
                    try:
                        names = star_names(mod)
                    finally:
                        if mp:
                            CUR_MOD.pop()
                    for n, val in names.items():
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


# ---------------------------------------------------------------------------
# Module resolution
# ---------------------------------------------------------------------------


SETTINGS = {"case_insensitive": True, "dynamic_params": True,
            "smart_sys_path": True, "add_bracket": False}
PROJECT_CFG = {"environment_path": "", "sys_path": [], "added_sys_path": []}
NAMESPACES = [None]


def _cfg_paths(key):
    out = []
    for p in PROJECT_CFG.get(key) or []:
        if not isinstance(p, str) or not p:
            continue
        if not os.path.isabs(p):
            p = os.path.join(_project_root(), p)
        out.append(os.path.abspath(p))
    return out


def _extra_paths():
    """Explicitly configured import roots, in search order."""
    paths = []
    for p in _cfg_paths("sys_path") + _cfg_paths("added_sys_path"):
        if p not in paths and os.path.isdir(p):
            paths.append(p)
    return paths


def _smart_paths():
    """With smart_sys_path, the analyzed file's ancestor directories below
    the project root are import roots too (innermost first)."""
    if not SETTINGS["smart_sys_path"] or not ROOT_FILE[0] or PROJECT_CFG["sys_path"]:
        return []
    root = _project_root()
    out = []
    d = os.path.dirname(os.path.abspath(ROOT_FILE[0]))
    while _within_root(d) and os.path.normcase(d) != os.path.normcase(root):
        out.append(d)
        nd = os.path.dirname(d)
        if nd == d:
            break
        d = nd
    # The parent of the outermost package containing the analyzed file is an
    # import root too (``pkg/main.py`` can import ``pkg.sibling``).
    d = os.path.dirname(os.path.abspath(ROOT_FILE[0]))
    if os.path.isfile(os.path.join(d, "__init__.py")):
        while os.path.isfile(os.path.join(d, "__init__.py")):
            nd = os.path.dirname(d)
            if nd == d:
                break
            d = nd
        if d not in out and os.path.normcase(d) != os.path.normcase(root):
            out.append(d)
    return out


_PKG_DIR_CACHE = {}


def _package_dir_paths():
    """With smart_sys_path, directories of the project containing an
    ``__init__.py`` are (lowest-priority) import roots too."""
    if not SETTINGS["smart_sys_path"] or PROJECT_CFG["sys_path"]:
        return []
    root = _project_root()
    if root in _PKG_DIR_CACHE:
        return _PKG_DIR_CACHE[root]
    out = []
    skip = {"__pycache__", "node_modules", "site-packages", "dist-packages",
            "venv", "env"}
    stack = [(root, 0)]
    visited = 0
    while stack and visited < 2000:
        d, depth = stack.pop()
        visited += 1
        try:
            entries = sorted(os.listdir(d))
        except OSError:
            continue
        if d != root and "__init__.py" in entries:
            out.append(d)
        if depth >= 8 or os.path.isfile(os.path.join(d, "pyvenv.cfg")):
            continue
        for e in reversed(entries):
            if e.startswith(".") or e in skip:
                continue
            full = os.path.join(d, e)
            if os.path.isdir(full) and not os.path.islink(full):
                stack.append((full, depth + 1))
    _PKG_DIR_CACHE[root] = out
    return out


def _root_searchable():
    if SETTINGS["smart_sys_path"]:
        return True
    root = _project_root()
    return any(os.path.normcase(p) == os.path.normcase(root) for p in _extra_paths())


def _project_root():
    return os.path.abspath(PROJECT_ROOT[0] or os.getcwd())


def _within_root(path):
    root = _project_root()
    try:
        return os.path.commonpath([os.path.abspath(path), root]) == root
    except ValueError:
        return False


def _find_local(base, parts):
    """Locate module `parts` under directory `base`.

    Returns ("file", path) for modules / regular packages, ("ns", dir) for
    namespace packages, or None."""
    d = base
    for i, part in enumerate(parts):
        cand = os.path.join(d, part)
        if i == len(parts) - 1:
            init = os.path.join(cand, "__init__.py")
            if os.path.isfile(init):
                return ("file", init)
            if os.path.isfile(cand + ".py"):
                return ("file", cand + ".py")
            # Module available only as a type stub (no runtime source).
            sinit = os.path.join(cand, "__init__.pyi")
            if os.path.isfile(sinit):
                return ("stub", sinit)
            if os.path.isfile(cand + ".pyi"):
                return ("stub", cand + ".pyi")
            if os.path.isdir(cand) and part.isidentifier():
                return ("ns", cand)
            return None
        if not os.path.isdir(cand):
            return None
        d = cand
    return None


def _local_module_path(base, parts):
    found = _find_local(base, parts)
    if found and found[0] == "file":
        return found[1]
    return None


def _dir_modname(path):
    """Qualified module name for a file or directory, based on the project root."""
    ap = os.path.abspath(path)
    rel = os.path.relpath(ap, _project_root()) if _within_root(ap) else None
    if rel is None or rel == "." or rel.startswith(".."):
        base = os.path.basename(ap)
        if base == "__init__.py":
            return os.path.basename(os.path.dirname(ap))
        if base == "__init__.pyi":
            return os.path.basename(os.path.dirname(ap))
        if base.endswith(".pyi"):
            return base[:-4]
        return base[:-3] if base.endswith(".py") else base
    parts = rel.replace(os.sep, "/").split("/")
    if parts[-1].endswith(".pyi"):
        parts[-1] = parts[-1][:-4]
    elif parts[-1].endswith(".py"):
        parts[-1] = parts[-1][:-3]
    if parts[-1] == "__init__" and len(parts) > 1:
        parts.pop()
    elif parts[-1] == "__init__":
        return os.path.basename(os.path.dirname(ap))
    return ".".join(parts)


def _module_from(found, modname=None):
    kind, p = found
    if kind == "stub":
        sctx = load_local(p)
        if sctx is None:
            return None
        name = modname or _dir_modname(p)
        sctx.modname_override = name
        mod = ModuleVal(name, ctx=sctx)
        mod.stub_only = True
        if os.path.basename(p) == "__init__.pyi":
            mod.dir = os.path.dirname(os.path.abspath(p))
        return mod
    if kind == "ns":
        mod = ModuleVal(_dir_modname(p))
        mod.dir = p
        return mod
    local = load_local(p)
    if local is None:
        return None
    mod = ModuleVal(_dir_modname(p), ctx=local)
    stub = _find_stub(p)
    if stub is not None:
        sctx = load_local(stub)
        if sctx is not None:
            sctx.modname_override = _dir_modname(p)
            STUB_SRC[os.path.abspath(stub)] = os.path.abspath(p)
            mod.src_ctx = local
            mod.ctx = sctx
    if os.path.basename(p) == "__init__.py":
        mod.dir = os.path.dirname(os.path.abspath(p))
    return mod


STUB_SRC = {}  # abs stub path -> abs runtime source path


def _find_stub(p):
    """Type stub (.pyi) for the module implemented by file `p`, or None."""
    ap = os.path.abspath(p)
    if not ap.endswith(".py"):
        return None
    cand = ap[:-3] + ".pyi"
    if os.path.isfile(cand):
        return cand
    if not _within_root(ap):
        return None
    parts = _dir_modname(ap).split(".")
    sdir = os.path.join(_project_root(), "stubs")
    if not parts or not os.path.isdir(sdir):
        return None
    for cand in (os.path.join(sdir, *parts) + ".pyi",
                 os.path.join(sdir, *parts, "__init__.pyi")):
        if os.path.isfile(cand) and os.path.abspath(cand) != ap:
            return cand
    return None


def _is_stdlib(name):
    top = name.split(".")[0]
    names = getattr(sys, "stdlib_module_names", None)
    if names is None:
        return True
    return top in names or top in sys.builtin_module_names


def runtime_import(name):
    if not _is_stdlib(name):
        return None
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
        if not _within_root(base):
            return None
        if not parts:
            found = ("file", os.path.join(base, "__init__.py"))
            if not os.path.isfile(found[1]):
                found = ("ns", base) if os.path.isdir(base) else None
        else:
            found = _find_local(base, parts)
        if found is None:
            return None
        if found[0] in ("file", "stub") and os.path.abspath(found[1]) == os.path.abspath(ctx.path):
            return None
        return _module_from(found)
    if not parts:
        return None
    found = _find_local(_project_root(), parts) if _root_searchable() else None
    if found is not None and found[0] != "ns":
        if not (found[0] in ("file", "stub") and os.path.abspath(found[1]) == os.path.abspath(ctx.path)):
            mod = _module_from(found, ".".join(parts))
            if mod is not None:
                return mod
        else:
            return None
    # Module only available as a stub in the project's `stubs/` directory.
    sfound = _find_local(os.path.join(_project_root(), "stubs"), parts)
    if sfound is not None and sfound[0] == "stub" and \
            os.path.abspath(sfound[1]) != os.path.abspath(ctx.path):
        mod = _module_from(sfound, ".".join(parts))
        if mod is not None:
            return mod
    if found is not None:
        mod = _module_from(found)
        if mod is not None:
            return mod
    for extra in _smart_paths() + _extra_paths():
        efound = _find_local(extra, parts)
        if efound is None or (efound[0] in ("file", "stub") and
                              os.path.abspath(efound[1]) == os.path.abspath(ctx.path)):
            continue
        mod = _module_from(efound, ".".join(parts))
        if mod is not None:
            return mod
    mod = runtime_import(name)
    if mod is not None:
        return ModuleVal(name, obj=mod)
    for extra in _package_dir_paths():
        efound = _find_local(extra, parts)
        if efound is None or efound[0] == "ns" or (
                efound[0] in ("file", "stub") and
                os.path.abspath(efound[1]) == os.path.abspath(ctx.path)):
            continue
        mod = _module_from(efound, ".".join(parts))
        if mod is not None:
            return mod
    return None


ROOT_FILE = [None]
_CUT_CACHE = {}
_REACH_CACHE = {}


def _stmt_import_paths(stmt, ctx):
    """Absolute file paths of local modules imported by an import statement."""
    mods = []
    if isinstance(stmt, ast.Import):
        for alias in stmt.names:
            parts = alias.name.split(".")
            for i in range(1, len(parts) + 1):
                mods.append(resolve_module(".".join(parts[:i]), ctx))
    elif isinstance(stmt, ast.ImportFrom):
        modname = stmt.module or ""
        level = stmt.level or 0
        if not level and modname:
            # Importing a submodule first executes its parent packages.
            parts = modname.split(".")
            for i in range(1, len(parts)):
                mods.append(resolve_module(".".join(parts[:i]), ctx))
        mods.append(resolve_module(modname, ctx, level))
        for alias in stmt.names:
            if alias.name != "*":
                sub = (modname + "." + alias.name) if modname else alias.name
                if level or modname:
                    mods.append(resolve_module(sub, ctx, level))
    out = []
    for m in mods:
        if m is not None and m.ctx is not None:
            out.append(os.path.abspath(m.ctx.path))
    return out


def _import_stmts(ctx):
    stmts = [s for s in walk_stmts(ctx.tree.body)
             if isinstance(s, (ast.Import, ast.ImportFrom))]
    stmts.sort(key=_pos)
    return stmts


def _reaches_root(path, seen):
    """True if the module at `path` (transitively) imports the analyzed file."""
    root = ROOT_FILE[0]
    if root is None:
        return False
    if path == root:
        return True
    if path in _REACH_CACHE:
        return _REACH_CACHE[path]
    if path in seen:
        return False
    seen.add(path)
    ctx = load_local(path)
    res = False
    if ctx is not None:
        for stmt in _import_stmts(ctx):
            if any(_reaches_root(p, seen) for p in _stmt_import_paths(stmt, ctx)):
                res = True
                break
    if res or not seen - {path}:
        _REACH_CACHE[path] = res
    return res


CUR_MOD = []          # stack of module paths whose code is being evaluated
_PAIR_CUTS = [None]   # {(importer path, imported path): cut position}


def _pair_cuts():
    """Simulate Python's import execution order starting from the analyzed
    file. When module M imports module P while P is still executing (circular
    import), M only sees P's names bound before P's in-flight import."""
    if _PAIR_CUTS[0] is not None:
        return _PAIR_CUTS[0]
    cuts = {}
    _PAIR_CUTS[0] = cuts
    root = ROOT_FILE[0]
    if root is None:
        return cuts
    status = {}
    current = {}

    def visit(path, depth):
        if depth > 200:
            return
        status[path] = 1
        ctx = load_local(path)
        if ctx is not None:
            for stmt in _import_stmts(ctx):
                current[path] = _pos(stmt)
                for p in _stmt_import_paths(stmt, ctx):
                    if p == path:
                        continue
                    st = status.get(p)
                    if st == 1:
                        prev = cuts.get((path, p), (INF, INF))
                        cuts[(path, p)] = min(prev, current[p])
                    elif st is None:
                        visit(p, depth + 1)
        status[path] = 2

    try:
        visit(root, 0)
    except RecursionError:
        pass
    return cuts


def module_cut(ctx):
    """Position in module `ctx` from which its names are not yet defined when
    seen from the module currently being evaluated (circular import).

    From the analyzed file, a module that (transitively) imports the analyzed
    file is cut at that import. From any other module, the cut follows the
    simulated import execution order."""
    root = ROOT_FILE[0]
    if ctx is None or root is None:
        return (INF, INF)
    path = os.path.abspath(ctx.path)
    if path == root:
        return (INF, INF)
    importer = CUR_MOD[-1] if CUR_MOD else root
    if importer != root:
        return _pair_cuts().get((importer, path), (INF, INF))
    if path in _CUT_CACHE:
        return _CUT_CACHE[path]
    _CUT_CACHE[path] = (INF, INF)
    cut = (INF, INF)
    try:
        for stmt in _import_stmts(ctx):
            if any(_reaches_root(p, {path}) for p in _stmt_import_paths(stmt, ctx)):
                cut = _pos(stmt)
                break
    except RecursionError:
        cut = (INF, INF)
    _CUT_CACHE[path] = cut
    return cut


def module_defs(ctx):
    """Module-level defs of `ctx` visible from the analyzed file."""
    cut = module_cut(ctx)
    return ctx.module_scope.defs(cut[0] - 1 if cut[0] != INF else INF)


def module_state(ctx):
    state, _ = flow_state(ctx.module_scope, module_cut(ctx))
    return state


def _literal_all(ctx):
    """Names listed in a module's literal __all__, or None."""
    names = None
    for stmt in ctx.tree.body:
        if isinstance(stmt, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "__all__" for t in stmt.targets):
            value, names = stmt.value, []
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) \
                and stmt.target.id == "__all__" and stmt.value is not None:
            value, names = stmt.value, []
        elif isinstance(stmt, ast.AugAssign) and isinstance(stmt.target, ast.Name) \
                and stmt.target.id == "__all__" and names is not None:
            value = stmt.value
        else:
            continue
        if isinstance(value, (ast.List, ast.Tuple)):
            for e in value.elts:
                if isinstance(e, ast.Constant) and isinstance(e.value, str) \
                        and e.value not in names:
                    names.append(e.value)
    return names


def submodule_names(mod):
    out = []
    d = getattr(mod, "dir", None)
    if d is None and mod.obj is not None:
        paths = getattr(mod.obj, "__path__", None)
        if paths:
            import pkgutil
            try:
                return sorted({m.name for m in pkgutil.iter_modules(list(paths))})
            except Exception:
                return []
        return []
    if d is None:
        return out
    try:
        entries = sorted(os.listdir(d))
    except OSError:
        return out
    for e in entries:
        full = os.path.join(d, e)
        if e.endswith(".py") and os.path.isfile(full):
            n = e[:-3]
            if n.isidentifier() and n != "__init__":
                out.append(n)
        elif os.path.isdir(full) and e.isidentifier() and e != "__pycache__" \
                and _looks_like_package(full):
            out.append(e)
    return out


def _looks_like_package(d):
    try:
        for e in os.listdir(d):
            if e.endswith(".py") or (os.path.isdir(os.path.join(d, e)) and e.isidentifier()
                                     and e != "__pycache__"):
                return True
    except OSError:
        pass
    return False


def exported_names(mod):
    """name -> value for names exported by `from mod import *`."""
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
                sub = get_attr(mod, n)
                if sub is not None:
                    out[n] = sub
    elif mod.ctx is not None:
        all_names = _literal_all(mod.ctx)
        defs = module_defs(mod.ctx)
        if all_names is None:
            for n, d in defs.items():
                if not n.startswith("_"):
                    out[n] = infer_def(d)
        else:
            for n in all_names:
                if n in defs:
                    out[n] = infer_def(defs[n])
                else:
                    sub = get_attr(mod, n)
                    if sub is not None:
                        out[n] = sub
    return out


def star_names(mod):
    return exported_names(mod)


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
_FLOW_CACHE = {}
NONE_TYPE = type(None)


def _pos(node):
    return (node.lineno, node.col_offset)


def _end(node):
    return (node.end_lineno, node.end_col_offset)


def _norm_pos(pos):
    if isinstance(pos, tuple):
        return pos
    return (pos, INF)


def _val_key(v):
    if isinstance(v, InstanceVal):
        return ("inst", id(v.cls.node))
    if isinstance(v, ClassVal):
        return ("cls", id(v.node))
    if isinstance(v, FuncVal):
        return ("func", id(v.node))
    if isinstance(v, RtInst):
        return ("rti", v.cls)
    if isinstance(v, RtVal):
        return ("rt", id(v.obj))
    if isinstance(v, ModuleVal):
        return ("mod", v.name, v.ctx.path if v.ctx else None)
    return ("other", id(v))


def _dedupe(vals):
    out, seen = [], set()
    for v in vals:
        if v is None:
            continue
        k = _val_key(v)
        if k not in seen:
            seen.add(k)
            out.append(v)
    return out


# ----- flow analysis -------------------------------------------------------


def _merge(*states):
    out = {}
    for st in states:
        for n, ds in st.items():
            cur = out.get(n)
            if cur is None:
                out[n] = ds
            elif cur is not ds:
                merged = list(cur)
                for d in ds:
                    if all(d is not e for e in merged):
                        merged.append(d)
                out[n] = merged
    return out


def _bind_stmt(scope, stmt, state):
    tmp = {}
    scope._add_stmt(stmt, tmp)
    if not tmp:
        return state
    state = dict(state)
    for n, d in tmp.items():
        state[n] = [d]
    return state


def _apply_body(scope, body, state):
    for stmt in body:
        state = _apply(scope, stmt, state)
    return state


def _apply(scope, stmt, state):
    state = _bind_stmt(scope, stmt, state)
    if isinstance(stmt, ast.If):
        return _merge(_apply_body(scope, stmt.body, state),
                      _apply_body(scope, stmt.orelse, state))
    if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
        merged = _merge(state, _apply_body(scope, stmt.body, state))
        return _apply_body(scope, stmt.orelse, merged)
    if isinstance(stmt, (ast.With, ast.AsyncWith)):
        return _apply_body(scope, stmt.body, state)
    if isinstance(stmt, (ast.Try, getattr(ast, "TryStar", ast.Try))):
        sb = _apply_body(scope, stmt.body, state)
        pre = _merge(state, sb)
        hs = [_apply_body(scope, h.body, pre) for h in stmt.handlers]
        so = _apply_body(scope, stmt.orelse, sb)
        return _apply_body(scope, stmt.finalbody, _merge(so, *hs))
    if isinstance(stmt, getattr(ast, "Match", ())):
        return _merge(state, *[_apply_body(scope, c.body, state) for c in stmt.cases])
    return state


def _test_constraints(test, positive):
    out = []
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return _test_constraints(test.operand, not positive)
    if isinstance(test, ast.BoolOp):
        if (isinstance(test.op, ast.And) and positive) or \
                (isinstance(test.op, ast.Or) and not positive):
            for v in test.values:
                out.extend(_test_constraints(v, positive))
        return out
    if isinstance(test, ast.Call) and isinstance(test.func, ast.Name) \
            and test.func.id == "isinstance" and len(test.args) == 2 \
            and _cons_key(test.args[0]) is not None:
        out.append((_cons_key(test.args[0]), positive, "isinstance", test.args[1]))
    elif isinstance(test, ast.Compare) and len(test.ops) == 1 \
            and _cons_key(test.left) is not None \
            and isinstance(test.ops[0], (ast.Is, ast.IsNot)) \
            and isinstance(test.comparators[0], ast.Constant) \
            and test.comparators[0].value is None:
        pos = positive if isinstance(test.ops[0], ast.Is) else not positive
        out.append((_cons_key(test.left), pos, "none", None))
    elif isinstance(test, ast.Compare) and len(test.ops) == 1 \
            and isinstance(test.left, ast.Constant) and test.left.value is None \
            and isinstance(test.ops[0], (ast.Is, ast.IsNot)) \
            and _cons_key(test.comparators[0]) is not None:
        pos = positive if isinstance(test.ops[0], ast.Is) else not positive
        out.append((_cons_key(test.comparators[0]), pos, "none", None))
    return out


def _cons_key(expr):
    """Narrowing key for a name or a dotted attribute chain (e.g. 'a.b')."""
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.NamedExpr) and isinstance(expr.target, ast.Name):
        return expr.target.id
    if isinstance(expr, ast.Attribute):
        base = _cons_key(expr.value)
        return base + "." + expr.attr if base is not None else None
    return None


def _add_cons(cons, scope, test, positive):
    for name, pos_flag, kind, expr in _test_constraints(test, positive):
        cons.setdefault(name, []).append((pos_flag, kind, expr, scope, _pos(test)))


def _flow_body(scope, body, pos, state, cons):
    for stmt in body:
        if _pos(stmt) > pos:
            return state
        if _end(stmt) < pos:
            new = _apply(scope, stmt, state)
            for n in list(cons):
                b = n.split(".")[0]
                if new.get(b) is not state.get(b) or \
                        ("." in n and _assigns_attr(stmt, n)):
                    del cons[n]
            state = new
            continue
        return _descend(scope, stmt, pos, state, cons)
    return state


def _descend(scope, stmt, pos, state, cons):
    def in_block(block):
        return bool(block) and pos >= _pos(block[0])

    if isinstance(stmt, (ast.If, ast.While)):
        state = _bind_stmt(scope, stmt, state)
        if in_block(stmt.orelse):
            _add_cons(cons, scope, stmt.test, False)
            return _flow_body(scope, stmt.orelse, pos, state, cons)
        if in_block(stmt.body):
            _add_cons(cons, scope, stmt.test, True)
            return _flow_body(scope, stmt.body, pos, state, cons)
        return state
    if isinstance(stmt, (ast.For, ast.AsyncFor)):
        if in_block(stmt.orelse):
            merged = _merge(state, _apply_body(scope, stmt.body, _bind_stmt(scope, stmt, state)))
            return _flow_body(scope, stmt.orelse, pos, merged, cons)
        if in_block(stmt.body):
            return _flow_body(scope, stmt.body, pos, _bind_stmt(scope, stmt, state), cons)
        return state
    if isinstance(stmt, (ast.With, ast.AsyncWith)):
        if in_block(stmt.body):
            return _flow_body(scope, stmt.body, pos, _bind_stmt(scope, stmt, state), cons)
        return state
    if isinstance(stmt, (ast.Try, getattr(ast, "TryStar", ast.Try))):
        if in_block(stmt.finalbody):
            return _flow_body(scope, stmt.finalbody, pos,
                              _merge(state, _apply(scope, stmt, state)), cons)
        if in_block(stmt.orelse):
            sb = _apply_body(scope, stmt.body, state)
            return _flow_body(scope, stmt.orelse, pos, sb, cons)
        for h in reversed(stmt.handlers):
            if pos >= _pos(h):
                pre = _merge(state, _apply_body(scope, stmt.body, state))
                if h.name:
                    pre = dict(pre)
                    pre[h.name] = [Def(h.name, "assign", h, scope, None)]
                return _flow_body(scope, h.body, pos, pre, cons)
        return _flow_body(scope, stmt.body, pos, state, cons)
    if isinstance(stmt, getattr(ast, "Match", ())):
        for c in stmt.cases:
            if in_block(c.body) and pos <= _end(c.body[-1]):
                return _flow_body(scope, c.body, pos, state, cons)
        return state
    return state


def _assigns_attr(stmt, key):
    for node in ast.walk(stmt):
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets = [node.target]
        for t in targets:
            for sub in ast.walk(t):
                if isinstance(sub, ast.Attribute) and _cons_key(sub) == key:
                    return True
    return False


def attr_constraints(expr, scope, pos):
    """Narrowing constraints applying to a dotted attribute expression."""
    key = _cons_key(expr)
    if key is None or "." not in key:
        return []
    _, cons = flow_state(scope, pos)
    return cons.get(key, [])


def flow_state(scope, pos):
    pos = _norm_pos(pos)
    key = (id(scope.node), pos)
    hit = _FLOW_CACHE.get(key)
    if hit is not None and hit[0] is scope.node:
        return hit[1], hit[2]
    state = {}
    if scope.is_function:
        tmp = {}
        scope._add_params(tmp)
        state = {n: [d] for n, d in tmp.items()}
    cons = {}
    body = scope.node.body if isinstance(scope.node.body, list) else []
    state = _flow_body(scope, body, pos, state, cons)
    _FLOW_CACHE[key] = (scope.node, state, cons)
    return state, cons


def lookup_all(name, scope, pos):
    """Return (defs, constraints) for name at pos."""
    pos = _norm_pos(pos)
    s = scope
    innermost = True
    inner_cons = []
    while s is not None:
        if not s.is_class or innermost:
            d = s.defs(pos[0]).get(name)
            if d is not None:
                state, cons = flow_state(s, pos)
                return (state.get(name) or [d]), cons.get(name, []) + inner_cons
            if s.is_function:
                # Narrowing tests on a free variable inside a nested scope
                # (closure / global read in a function) still apply.
                _, icons = flow_state(s, pos)
                inner_cons = icons.get(name, []) + inner_cons
        innermost = False
        s = s.parent
    return [], []


def lookup(name, scope, line):
    defs, _ = lookup_all(name, scope, line)
    return defs[-1] if defs else None


# ----- narrowing -----------------------------------------------------------


def _is_subclass(c, t, depth=0):
    if c.node is t.node:
        return True
    if depth > 20:
        return False
    for b in c.node.bases:
        for bv in infer_expr_all(b, c.scope, _pos(c.node), depth + 1):
            if isinstance(bv, ClassVal) and _is_subclass(bv, t, depth + 1):
                return True
    return False


def _matches_type(v, t):
    if isinstance(t, ClassVal):
        return isinstance(v, InstanceVal) and _is_subclass(v.cls, t)
    if isinstance(t, RtVal) and isinstance(t.obj, type):
        if t.obj is object:
            return True
        if isinstance(v, RtInst):
            try:
                return issubclass(v.cls, t.obj)
            except TypeError:
                return False
    return False


def _instantiate(t):
    if isinstance(t, ClassVal):
        return InstanceVal(t)
    if isinstance(t, RtVal) and isinstance(t.obj, type):
        return RtInst(t.obj)
    return None


def _narrow(vals, c, depth=0):
    positive, kind, expr, scope, pos = c
    if kind == "none":
        is_none = [v for v in vals if isinstance(v, RtInst) and v.cls is NONE_TYPE]
        if positive:
            return [RtInst(NONE_TYPE)]
        return [v for v in vals if not any(v is n for n in is_none)]
    exprs = expr.elts if isinstance(expr, ast.Tuple) else [expr]
    targets = []
    for e in exprs:
        for t in infer_expr_all(e, scope, pos, depth + 1):
            if isinstance(t, ClassVal) or (isinstance(t, RtVal) and isinstance(t.obj, type)):
                targets.append(t)
    if not targets:
        return vals
    matched = [v for v in vals if any(_matches_type(v, t) for t in targets)]
    if positive:
        return matched or _dedupe([_instantiate(t) for t in targets])
    return [v for v in vals if all(v is not m for m in matched)]


def _comp_binding(name, scope, pos):
    """Innermost comprehension (inside `scope`) whose generator targets bind
    `name` and whose span contains `pos`, with the binding generator."""
    if not isinstance(pos, tuple) or pos[1] == INF:
        return None
    root = scope.node
    best = None
    stack = list(ast.iter_child_nodes(root))
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        stack.extend(ast.iter_child_nodes(n))
        if not isinstance(n, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            continue
        if not (_pos(n) <= pos <= _end(n)):
            continue
        first_iter = n.generators[0].iter
        if _pos(first_iter) <= pos <= _end(first_iter):
            continue
        gen = None
        for g in n.generators:
            if _pos(g.iter) <= pos <= _end(g.iter):
                break
            if name in set(_target_names(g.target)):
                gen = g
        if gen is None:
            continue
        if best is None or _pos(n) >= _pos(best[0]):
            best = (n, gen)
    return best


def _comp_vals(name, scope, pos, depth):
    found = _comp_binding(name, scope, pos)
    if found is None:
        return None
    comp, gen = found
    vals = _dedupe(_target_vals(gen.target, name, gen.iter, scope, _pos(gen.iter),
                                depth + 1))
    first = _pos(comp.generators[0].target)
    for g in comp.generators:
        for test in g.ifs:
            if not (pos < first or _end(test) <= pos):
                continue
            for key, positive, kind, expr in _test_constraints(test, True):
                if key == name:
                    vals = _narrow(vals, (positive, kind, expr, scope, _pos(test)),
                                   depth + 1)
    return vals


def _target_vals(target, name, it, scope, pos, depth=0):
    """Values bound to `name` by `for <target> in <it>`."""
    if isinstance(target, ast.Name):
        return _iter_elems(it, scope, pos, depth) if target.id == name else []
    if not isinstance(target, (ast.Tuple, ast.List)) or len(target.elts) != 2:
        return []
    idx = None
    for i, e in enumerate(target.elts):
        if isinstance(e, ast.Name) and e.id == name:
            idx = i
    if idx is None:
        return []
    if isinstance(it, ast.Call) and isinstance(it.func, ast.Attribute) \
            and it.func.attr == "items" and not it.args:
        if idx == 1:
            return _dict_value_vals(it.func.value, scope, pos, depth + 1)
        return []
    if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) \
            and it.func.id == "enumerate" and it.args:
        if idx == 0:
            return [RtInst(int)]
        return _iter_elems(it.args[0], scope, pos, depth + 1)
    return []


def infer_name_all(name, scope, pos, depth=0):
    comp = _comp_vals(name, scope, pos, depth)
    if comp is not None:
        return comp
    defs, cons = lookup_all(name, scope, pos)
    if not defs:
        if hasattr(builtins, name):
            w = wrap(getattr(builtins, name))
            return [w] if w is not None else []
        return []
    vals = []
    for d in defs:
        vals.extend(infer_def_all(d, depth + 1))
    vals = _dedupe(vals)
    narrowed = vals
    for c in cons:
        narrowed = _narrow(narrowed, c, depth + 1)
    if not narrowed and _excludes_none(cons) and not _FALLBACK[0]:
        def again():
            out = []
            for d in list(defs) + _global_assign_defs(defs, name):
                out.extend(infer_def_all(d, depth + 1))
            out = _dedupe(out)
            for c in cons:
                out = _narrow(out, c, depth + 1)
            return out
        narrowed = _with_fallback(again)
    return narrowed


# When an `is not None` narrowing removes every known possibility, inference
# is retried in a "fallback" mode which also considers declared annotations of
# assignments, argument values from call sites, and attribute assignments made
# outside of the class body.
_FALLBACK = [False]


def _global_assign_defs(defs, name):
    """Assignments to module-level `name` made inside functions through a
    `global name` declaration (considered by the narrowing fallback only)."""
    mod_scope = None
    for d in defs:
        sc = getattr(d, "scope", None)
        if sc is not None and sc.parent is None and isinstance(sc.node, ast.Module):
            mod_scope = sc
            break
    if mod_scope is None:
        return []
    out = []
    for fn in ast.walk(mod_scope.node):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        declared = any(isinstance(st, ast.Global) and name in st.names
                       for st in walk_stmts(fn.body))
        if not declared:
            continue
        fscope = Scope(fn, mod_scope, mod_scope.ctx)
        gd = fscope.defs().get(name)
        if gd is not None and gd.kind == "assign":
            out.append(gd)
    return out


def _excludes_none(cons):
    return any(c[1] == "none" and not c[0] for c in cons)


def _with_fallback(fn):
    _FALLBACK[0] = True
    saved = set(_in_progress)
    _in_progress.clear()
    try:
        return fn()
    finally:
        _FALLBACK[0] = False
        _in_progress.clear()
        _in_progress.update(saved)


# ----- inference -----------------------------------------------------------


def infer_def_all(d, depth=0):
    if d is None or depth > MAX_DEPTH:
        return []
    key = ("def", id(d.node), d.name, d.kind)
    if key in _in_progress:
        return []
    _in_progress.add(key)
    mp = _scope_path(d.scope)
    if mp is not None:
        CUR_MOD.append(mp)
    try:
        return _dedupe(_infer_def_all(d, depth))
    except RecursionError:
        return []
    finally:
        if mp is not None:
            CUR_MOD.pop()
        _in_progress.discard(key)


def infer_def(d, depth=0):
    vals = infer_def_all(d, depth)
    return vals[0] if vals else None


def _infer_def_all(d, depth):
    if d.kind == "def":
        return [FuncVal(d.node, d.scope)]
    if d.kind == "class":
        return [ClassVal(d.node, d.scope)]
    if d.kind == "param" and d.extra is None:
        out = _param_default(d, depth)
        if _FALLBACK[0] or not _has_annotations(d.scope.node):
            out = out + _callsite_args(d, depth)
        return out
    if d.kind in ("value", "param"):
        return [d.extra] if d.extra is not None else []
    if d.kind == "import":
        mod = resolve_module(d.extra, d.scope.ctx)
        return [mod] if mod is not None else []
    if d.kind == "importfrom":
        modname, level, attr = d.extra
        mod = resolve_module(modname, d.scope.ctx, level)
        if mod is None:
            return []
        vals = get_attr_all(mod, attr, depth + 1)
        if not vals:
            sub = (modname + "." + attr) if modname else attr
            m = resolve_module(sub, d.scope.ctx, level)
            vals = [m] if m is not None else []
        return vals
    if d.kind == "assign":
        if d.extra is None:
            node = d.node
            if isinstance(node, ast.ExceptHandler) and node.type is not None:
                exprs = node.type.elts if isinstance(node.type, ast.Tuple) else [node.type]
                out = []
                for e in exprs:
                    out.extend(_instantiate(t) for t in
                               infer_expr_all(e, d.scope, _pos(node), depth + 1))
                return out
            if isinstance(node, ast.AnnAssign) and node.annotation is not None:
                return _ann_vals(node.annotation, d.scope, _pos(node), depth + 1)
            if isinstance(node, (ast.For, ast.AsyncFor)):
                return _target_vals(node.target, d.name, node.iter, d.scope,
                                    _pos(node), depth + 1)
            if isinstance(node, ast.With):
                out = []
                for item in node.items:
                    ov = item.optional_vars
                    if isinstance(ov, ast.Name) and ov.id == d.name:
                        call = _WITH_ENTER.get(id(item))
                        if call is None:
                            call = ast.Call(func=ast.Attribute(
                                value=item.context_expr, attr="__enter__",
                                ctx=ast.Load()), args=[], keywords=[])
                            ast.copy_location(call.func, item.context_expr)
                            ast.copy_location(call, item.context_expr)
                            _WITH_ENTER[id(item)] = call
                            _WITH_KEEP.append((item, call))
                        try:
                            out = infer_expr_all(call, d.scope, _pos(node), depth + 1)
                        except RecursionError:
                            out = []
                return out
            return []
        out = infer_expr_all(d.extra, d.scope, _pos(d.node), depth + 1)
        if _FALLBACK[0] and isinstance(d.node, ast.AnnAssign) and d.node.annotation is not None:
            out = out + _ann_vals(d.node.annotation, d.scope, _pos(d.node), depth + 1)
        return out
    return []


_WITH_ENTER = {}
_WITH_KEEP = []


_TYPING_FORMS = ("Optional", "Union", "Annotated", "Final", "ClassVar")


def _typing_form_name(head, scope, pos, depth=0):
    """Canonical name of a typing special form referenced under another name
    (e.g. ``from typing import Optional as Opt``)."""
    import typing
    try:
        vals = infer_expr_all(head, scope, pos, depth + 1)
    except RecursionError:
        return None
    for v in vals:
        if isinstance(v, RtVal):
            for form in _TYPING_FORMS:
                obj = getattr(typing, form, None)
                if obj is not None and v.obj is obj:
                    return form
    return None


def _ann_vals(ann, scope, pos, depth=0):
    """Instance values described by a type annotation expression."""
    if ann is None or depth > MAX_DEPTH:
        return []
    if isinstance(ann, ast.Constant):
        if ann.value is None:
            return [RtInst(NONE_TYPE)]
        if isinstance(ann.value, str):
            try:
                parsed = ast.parse(ann.value.strip(), mode="eval").body
            except SyntaxError:
                return []
            return _ann_vals(parsed, scope, pos, depth + 1)
        return []
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        return _dedupe(_ann_vals(ann.left, scope, pos, depth + 1)
                       + _ann_vals(ann.right, scope, pos, depth + 1))
    if isinstance(ann, ast.Subscript):
        head = ann.value
        hname = head.id if isinstance(head, ast.Name) else \
            head.attr if isinstance(head, ast.Attribute) else None
        if hname not in _TYPING_FORMS:
            alias = _typing_form_name(head, scope, pos, depth + 1)
            if alias is not None:
                hname = alias
        sl = ann.slice
        if isinstance(sl, getattr(ast, "Index", ())):  # Python < 3.9
            sl = sl.value
        if hname == "Optional":
            return _dedupe(_ann_vals(sl, scope, pos, depth + 1) + [RtInst(NONE_TYPE)])
        if hname == "Union":
            elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
            out = []
            for e in elts:
                out.extend(_ann_vals(e, scope, pos, depth + 1))
            return _dedupe(out)
        if hname in ("Annotated", "Final", "ClassVar"):
            first = sl.elts[0] if isinstance(sl, ast.Tuple) and sl.elts else sl
            return _ann_vals(first, scope, pos, depth + 1)
        ann = head
    out = []
    for t in infer_expr_all(ann, scope, pos, depth + 1):
        if isinstance(t, RtInst) and t.cls is NONE_TYPE:
            out.append(t)
        else:
            out.append(_instantiate(t))
    return _dedupe(out)


_ITER_ELEM = {range: int, str: str, bytes: int, bytearray: int}


def _container_literals(expr, scope, pos, depth=0, seen=None):
    """(literal node, scope, pos) for list/tuple/set displays that `expr`
    statically evaluates to (directly or through simple name assignments)."""
    if depth > MAX_DEPTH or expr is None:
        return []
    if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        return [(expr, scope, pos)]
    if not isinstance(expr, ast.Name):
        return []
    if seen is None:
        seen = set()
    defs, _ = lookup_all(expr.id, scope, pos)
    out = []
    for d in defs:
        if d.kind == "param" and id(d.node) not in seen:
            seen.add(id(d.node))
            try:
                for value, cscope, cpos in _callsite_arg_exprs(d, depth + 1):
                    out.extend(_container_literals(value, cscope, cpos, depth + 1, seen))
            except RecursionError:
                pass
            continue
        if d.kind != "assign" or d.extra is None or id(d.extra) in seen:
            continue
        seen.add(id(d.extra))
        out.extend(_container_literals(d.extra, d.scope, _pos(d.node), depth + 1, seen))
    return out


def _literal_elem_vals(lit, scope, pos, depth, index=None):
    elts = lit.elts
    if any(isinstance(e, ast.Starred) for e in elts):
        index = None
    if index is not None and not isinstance(lit, ast.Set):
        try:
            elts = [elts[index]]
        except IndexError:
            return []
    out = []
    for e in elts:
        if not isinstance(e, ast.Starred):
            out.extend(infer_expr_all(e, scope, pos, depth + 1))
    return out


def _subscript_vals(expr, scope, pos, depth=0):
    sl = expr.slice
    if isinstance(sl, getattr(ast, "Index", ())):  # Python < 3.9
        sl = sl.value
    if isinstance(sl, ast.Slice):
        return []
    index = None
    if isinstance(sl, ast.Constant) and type(sl.value) is int:
        index = sl.value
    elif isinstance(sl, ast.UnaryOp) and isinstance(sl.op, ast.USub) \
            and isinstance(sl.operand, ast.Constant) and type(sl.operand.value) is int:
        index = -sl.operand.value
    out = []
    for lit, lscope, lpos in _container_literals(expr.value, scope, pos, depth + 1):
        if isinstance(lit, ast.Set):
            continue
        out.extend(_literal_elem_vals(lit, lscope, lpos, depth + 1, index))
    if not out and isinstance(expr.value, ast.Name):
        out.extend(_ann_elem_vals(expr.value.id, scope, pos, depth + 1))
    return _dedupe(out)


_SEQ_GENERICS = {"List", "list", "Sequence", "MutableSequence", "Iterable",
                 "Iterator", "Collection", "Set", "set", "FrozenSet", "frozenset",
                 "AbstractSet", "MutableSet", "Deque", "deque", "Generator",
                 "AsyncIterable", "AsyncIterator", "Reversible"}


def _ann_elem_vals(name, scope, pos, depth=0):
    """Element values for iterating a name whose definition carries a generic
    container annotation such as ``List[Optional[int]]``."""
    if depth > MAX_DEPTH:
        return []
    try:
        defs, _ = lookup_all(name, scope, pos)
    except RecursionError:
        return []
    out = []
    for d in defs:
        ann = None
        if d.kind == "param" and d.extra is None:
            ann = getattr(d.node, "annotation", None)
        elif d.kind == "assign" and isinstance(d.node, ast.AnnAssign):
            ann = d.node.annotation
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value.strip(), mode="eval").body
            except SyntaxError:
                ann = None
        if not isinstance(ann, ast.Subscript):
            continue
        head = ann.value
        hname = head.id if isinstance(head, ast.Name) else \
            head.attr if isinstance(head, ast.Attribute) else None
        sl = ann.slice
        if isinstance(sl, getattr(ast, "Index", ())):
            sl = sl.value
        if hname in _SEQ_GENERICS:
            elem = sl.elts[0] if isinstance(sl, ast.Tuple) and sl.elts else sl
            out.extend(_ann_vals(elem, d.scope, _pos(d.node), depth + 1))
        elif hname in ("Tuple", "tuple") and isinstance(sl, ast.Tuple):
            elts = [e for e in sl.elts if not (isinstance(e, ast.Constant)
                                                and e.value is Ellipsis)]
            for e in elts:
                out.extend(_ann_vals(e, d.scope, _pos(d.node), depth + 1))
    return out


_MAP_GENERICS = {"Dict", "dict", "Mapping", "MutableMapping", "DefaultDict",
                 "defaultdict", "OrderedDict", "Counter", "ChainMap"}


def _dict_literals(expr, scope, pos, depth=0, seen=None):
    """(dict display node, scope, pos) that `expr` statically evaluates to."""
    if depth > MAX_DEPTH or expr is None:
        return []
    if isinstance(expr, ast.Dict):
        return [(expr, scope, pos)]
    if not isinstance(expr, ast.Name):
        return []
    if seen is None:
        seen = set()
    try:
        defs, _ = lookup_all(expr.id, scope, pos)
    except RecursionError:
        return []
    out = []
    for d in defs:
        if d.kind == "param" and id(d.node) not in seen:
            seen.add(id(d.node))
            try:
                for value, cscope, cpos in _callsite_arg_exprs(d, depth + 1):
                    out.extend(_container_literals(value, cscope, cpos, depth + 1, seen))
            except RecursionError:
                pass
            continue
        if d.kind != "assign" or d.extra is None or id(d.extra) in seen:
            continue
        seen.add(id(d.extra))
        out.extend(_dict_literals(d.extra, d.scope, _pos(d.node), depth + 1, seen))
    return out


def _dict_value_vals(base, scope, pos, depth=0):
    """Value types of the mapping that expression `base` evaluates to."""
    if depth > MAX_DEPTH:
        return []
    out = []
    for lit, lscope, lpos in _dict_literals(base, scope, pos, depth + 1):
        for v in lit.values:
            if v is not None:
                out.extend(infer_expr_all(v, lscope, lpos, depth + 1))
    if isinstance(base, ast.Name):
        try:
            defs, _ = lookup_all(base.id, scope, pos)
        except RecursionError:
            defs = []
        for d in defs:
            ann = None
            if d.kind == "param" and d.extra is None:
                ann = getattr(d.node, "annotation", None)
            elif d.kind == "assign" and isinstance(d.node, ast.AnnAssign):
                ann = d.node.annotation
            if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
                try:
                    ann = ast.parse(ann.value.strip(), mode="eval").body
                except SyntaxError:
                    ann = None
            if not isinstance(ann, ast.Subscript):
                continue
            head = ann.value
            hname = head.id if isinstance(head, ast.Name) else \
                head.attr if isinstance(head, ast.Attribute) else None
            sl = ann.slice
            if isinstance(sl, getattr(ast, "Index", ())):
                sl = sl.value
            if hname in _MAP_GENERICS and isinstance(sl, ast.Tuple) and len(sl.elts) == 2:
                out.extend(_ann_vals(sl.elts[1], d.scope, _pos(d.node), depth + 1))
    return _dedupe(out)


_STDLIB_RETURNS = None


def _stdlib_returns(obj):
    """Declared return types (as in typeshed) of a few common standard
    library functions whose result is often narrowed (`X | None`)."""
    global _STDLIB_RETURNS
    if _STDLIB_RETURNS is None:
        import os as _os
        import re as _re
        import shutil as _shutil
        table = [
            (_os.getenv, (str, NONE_TYPE)),
            (_shutil.which, (str, NONE_TYPE)),
            (_os.getcwd, (str,)),
            (_re.match, (_re.Match, NONE_TYPE)),
            (_re.search, (_re.Match, NONE_TYPE)),
            (_re.fullmatch, (_re.Match, NONE_TYPE)),
            (_re.compile, (_re.Pattern,)),
        ]
        _STDLIB_RETURNS = []
        for fn, types in table:
            _STDLIB_RETURNS.append((fn, types))
    for fn, types in _STDLIB_RETURNS:
        try:
            if obj is fn:
                return types
        except Exception:
            pass
    return ()


def _is_random_choice(obj):
    """`random.choice` (also bound to a Random instance)."""
    import random as _random
    try:
        if obj is _random.choice:
            return True
        return getattr(obj, "__func__", None) is _random.Random.choice
    except Exception:
        return False


def _runtime_mapping_get(f, call, scope, pos, depth=0):
    """`.get(key[, default])` on os.environ / os.environb: the value type
    (str / bytes) plus the default, or None when no default is given."""
    if f.attr != "get":
        return []
    import os as _os
    bases = infer_expr_all(f.value, scope, pos, depth + 1)
    if not any(isinstance(v, RtInst) and v.cls is type(_os.environ) for v in bases):
        return []
    tail = f.value.attr if isinstance(f.value, ast.Attribute) else \
        f.value.id if isinstance(f.value, ast.Name) else ""
    out = [RtInst(bytes if tail == "environb" else str)]
    if len(call.args) >= 2:
        out.extend(infer_expr_all(call.args[1], scope, pos, depth + 1))
    else:
        out.append(RtInst(NONE_TYPE))
    return _dedupe(out)


def _iter_elems(it, scope, pos, depth=0):
    """Element values produced by iterating over expression `it`."""
    if depth > MAX_DEPTH:
        return []
    lit_out = []
    if isinstance(it, ast.Name):
        for lit, lscope, lpos in _container_literals(it, scope, pos, depth + 1):
            lit_out.extend(_literal_elem_vals(lit, lscope, lpos, depth + 1))
    if isinstance(it, (ast.List, ast.Tuple, ast.Set)):
        out = []
        for e in it.elts:
            if not isinstance(e, ast.Starred):
                out.extend(infer_expr_all(e, scope, pos, depth + 1))
        return _dedupe(out)
    if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) \
            and it.func.id == "enumerate":
        return [RtInst(tuple)]
    out = lit_out
    if isinstance(it, ast.Name):
        out = out + _ann_elem_vals(it.id, scope, pos, depth + 1)
    for v in infer_expr_all(it, scope, pos, depth + 1):
        if isinstance(v, RtInst) and v.cls in _ITER_ELEM:
            out.append(RtInst(_ITER_ELEM[v.cls]))
    return _dedupe(out)


def _has_annotations(fn):
    if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return True
    a = fn.args
    allargs = list(a.posonlyargs) + list(a.args) + list(a.kwonlyargs) + \
        [x for x in (a.vararg, a.kwarg) if x is not None]
    return fn.returns is not None or any(x.annotation is not None for x in allargs)


def _param_default(d, depth):
    fn = d.scope.node
    if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        return []
    ann = getattr(d.node, "annotation", None)
    if ann is not None and d.scope.parent is not None \
            and d.node is not fn.args.vararg and d.node is not fn.args.kwarg:
        vals = _ann_vals(ann, d.scope.parent, _pos(fn), depth + 1)
        if vals:
            return vals + _param_default_only(d, depth)
    return _param_default_only(d, depth)


def _param_default_only(d, depth):
    fn = d.scope.node
    args = fn.args
    positional = list(args.posonlyargs) + list(args.args)
    default = None
    for a, dflt in zip(positional[len(positional) - len(args.defaults):], args.defaults):
        if a is d.node:
            default = dflt
    for a, dflt in zip(args.kwonlyargs, args.kw_defaults):
        if a is d.node and dflt is not None:
            default = dflt
    if default is None or d.scope.parent is None:
        return []
    return infer_expr_all(default, d.scope.parent, _pos(fn), depth + 1)


def _outside_attr_assigns(expr, scope, pos, depth):
    """Values assigned to the dotted expression (e.g. `n.next = ...`) in the
    current scope before `pos`."""
    key = _cons_key(expr)
    out = []
    if key is None:
        return out
    pos = _norm_pos(pos)
    body = scope.node.body if isinstance(scope.node.body, list) else []
    for n in _func_walk_body(body):
        if isinstance(n, ast.Assign):
            targets, value = n.targets, n.value
        elif isinstance(n, ast.AnnAssign) and n.value is not None:
            targets, value = [n.target], n.value
        else:
            continue
        if _pos(n) >= pos:
            continue
        for t in targets:
            if isinstance(t, ast.Attribute) and _cons_key(t) == key:
                out.extend(infer_expr_all(value, scope, _pos(n), depth + 1))
    return out


def _external_instance_attr_assigns(expr, scope, pos, depth):
    """Values assigned to attribute `expr.attr` of instances of the classes
    `expr.value` evaluates to, anywhere in the module (e.g. `a.v = 2` seen
    from `self.v` inside a method)."""
    if depth > MAX_DEPTH or not isinstance(expr, ast.Attribute):
        return []
    classes = [b.cls.node for b in infer_expr_all(expr.value, scope, pos, depth + 1)
               if isinstance(b, InstanceVal)]
    ctx = scope.ctx
    if not classes or ctx is None or not isinstance(ctx.tree, ast.Module):
        return []
    key = ("extattr", tuple(id(c) for c in classes), expr.attr)
    if key in _in_progress:
        return []
    _in_progress.add(key)
    try:
        parents = None
        out = []
        for n in ast.walk(ctx.tree):
            if isinstance(n, ast.Assign):
                targets, value = n.targets, n.value
            elif isinstance(n, ast.AnnAssign) and n.value is not None:
                targets, value = [n.target], n.value
            else:
                continue
            for t in targets:
                if not (isinstance(t, ast.Attribute) and t.attr == expr.attr):
                    continue
                if isinstance(t.value, ast.Name) and t.value.id in ("self", "cls"):
                    continue
                if parents is None:
                    parents = _parents(ctx.tree)
                tscope = _scope_for(ctx, n, parents)
                bases = infer_expr_all(t.value, tscope, _pos(n), depth + 1)
                if any(isinstance(b, InstanceVal) and b.cls.node in classes for b in bases):
                    out.extend(infer_expr_all(value, tscope, _pos(n), depth + 1))
        return _dedupe(out)
    finally:
        _in_progress.discard(key)


def _func_walk_body(body):
    stack = list(body)
    while stack:
        n = stack.pop()
        yield n
        for child in ast.iter_child_nodes(n):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            stack.append(child)


def _callsite_args(d, depth):
    """Argument values passed for parameter `d` at call sites in its module."""
    out = []
    for value, cscope, cpos in _callsite_arg_exprs(d, depth):
        out.extend(infer_expr_all(value, cscope, cpos, depth + 1))
    return _dedupe(out)


def _callsite_arg_exprs(d, depth):
    """(argument expression, scope, pos) passed for parameter `d` at call
    sites in its module."""
    if not SETTINGS["dynamic_params"]:
        return []
    fn = d.scope.node
    if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or depth > MAX_DEPTH:
        return []
    ctx = d.scope.ctx
    if ctx is None or not isinstance(ctx.tree, ast.Module):
        return []
    key = ("callsite", id(d.node))
    if key in _in_progress:
        return []
    _in_progress.add(key)
    try:
        args = fn.args
        positional = list(args.posonlyargs) + list(args.args)
        idx = next((i for i, a in enumerate(positional) if a is d.node), None)
        owner = d.scope.parent
        is_method = owner is not None and owner.is_class
        names = {fn.name}
        if is_method and fn.name == "__init__":
            names.add(owner.node.name)
        parents = None
        out = []
        for call in ast.walk(ctx.tree):
            if not isinstance(call, ast.Call):
                continue
            f = call.func
            fname = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
            if fname not in names:
                continue
            if parents is None:
                parents = _parents(ctx.tree)
            cscope = _scope_for(ctx, call, parents)
            offset = None
            for fv in infer_expr_all(f, cscope, _pos(call), depth + 1):
                if isinstance(fv, FuncVal) and fv.node is fn:
                    offset = 1 if (is_method and isinstance(f, ast.Attribute)) else 0
                elif isinstance(fv, ClassVal) and is_method and fn.name == "__init__" \
                        and fv.node is owner.node:
                    offset = 1
                if offset is not None:
                    break
            if offset is None:
                continue
            value = None
            if idx is not None and idx - offset >= 0:
                pargs = call.args
                if idx - offset < len(pargs) and \
                        not any(isinstance(a, ast.Starred) for a in pargs[:idx - offset + 1]):
                    value = pargs[idx - offset]
            for kw in call.keywords:
                if kw.arg == d.node.arg:
                    value = kw.value
            if value is not None:
                out.append((value, cscope, _pos(call)))
        return out
    finally:
        _in_progress.discard(key)


def _func_walk(node):
    stack = list(node.body)
    while stack:
        n = stack.pop()
        yield n
        for child in ast.iter_child_nodes(n):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            stack.append(child)


def returns_of(fv, depth=0):
    node = fv.node
    if fv.scope is None or isinstance(node, ast.Lambda):
        return []
    key = ("ret", id(node))
    if key in _in_progress or depth > MAX_DEPTH:
        return []
    _in_progress.add(key)
    try:
        fscope = Scope(node, fv.scope, fv.scope.ctx)
        rets = []
        for n in _func_walk(node):
            if isinstance(n, (ast.Yield, ast.YieldFrom)):
                return []
            if isinstance(n, ast.Return):
                rets.append(n)
        if isinstance(node, ast.AsyncFunctionDef):
            return []
        rets.sort(key=_pos)
        out = []
        ann = getattr(node, "returns", None)
        if not rets or all(r.value is None for r in rets):
            if ann is not None:
                av = _dedupe(_ann_vals(ann, fv.scope, _pos(node), depth + 1))
                if av:
                    return av
            return [RtInst(NONE_TYPE)]
        for r in rets:
            if r.value is None:
                out.append(RtInst(NONE_TYPE))
            else:
                out.extend(infer_expr_all(r.value, fscope, _pos(r), depth + 1))
        out = _dedupe(out)
        ann = getattr(node, "returns", None)
        if ann is not None and (_FALLBACK[0] or not out):
            out = _dedupe(out + _ann_vals(ann, fv.scope, _pos(node), depth + 1))
        return out
    finally:
        _in_progress.discard(key)


_RT_RESULT_TYPES = (int, float, complex, str, bytes, list, tuple, dict, set, bool)


def _scope_path(scope):
    ctx = getattr(scope, "ctx", None)
    path = getattr(ctx, "path", None)
    return os.path.abspath(path) if path else None


def infer_expr_all(expr, scope, pos, depth=0):
    if depth > MAX_DEPTH or expr is None:
        return []
    mp = _scope_path(scope)
    if mp is None:
        return _infer_expr_all(expr, scope, pos, depth)
    CUR_MOD.append(mp)
    try:
        return _infer_expr_all(expr, scope, pos, depth)
    finally:
        CUR_MOD.pop()


def _infer_expr_all(expr, scope, pos, depth=0):
    pos = _norm_pos(pos)
    if isinstance(expr, ast.Constant):
        return [RtInst(type(expr.value))]
    for node_type, py_type in _LITERAL_TYPES.items():
        if isinstance(expr, node_type):
            return [RtInst(py_type)]
    if isinstance(expr, ast.Name):
        return infer_name_all(expr.id, scope, pos, depth + 1)
    if isinstance(expr, ast.Attribute):
        out = []
        for base in infer_expr_all(expr.value, scope, pos, depth + 1):
            out.extend(get_attr_all(base, expr.attr, depth + 1))
        out = _dedupe(out)
        acons = attr_constraints(expr, scope, pos)
        narrowed = out
        for c in acons:
            narrowed = _narrow(narrowed, c, depth + 1)
        if not narrowed and _excludes_none(acons) and not _FALLBACK[0]:
            def again():
                res = []
                for base in infer_expr_all(expr.value, scope, pos, depth + 1):
                    res.extend(get_attr_all(base, expr.attr, depth + 1))
                res.extend(_outside_attr_assigns(expr, scope, pos, depth + 1))
                res.extend(_external_instance_attr_assigns(expr, scope, pos, depth + 1))
                res = _dedupe(res)
                for c in acons:
                    res = _narrow(res, c, depth + 1)
                return res
            narrowed = _with_fallback(again)
        return narrowed
    if isinstance(expr, ast.Call):
        out = []
        f = expr.func
        if isinstance(f, ast.Attribute) and f.attr in ("get", "pop", "setdefault") \
                and expr.args and not expr.keywords:
            vals = _dict_value_vals(f.value, scope, pos, depth + 1)
            if vals:
                if len(expr.args) >= 2:
                    vals = vals + infer_expr_all(expr.args[1], scope, pos, depth + 1)
                elif f.attr == "get":
                    vals = vals + [RtInst(NONE_TYPE)]
                return _dedupe(vals)
            rt = _runtime_mapping_get(f, expr, scope, pos, depth + 1)
            if rt:
                return rt
        if isinstance(f, ast.Name) and f.id == "next" and expr.args \
                and len(expr.args) <= 2 and not expr.keywords:
            funcs = infer_expr_all(f, scope, pos, depth + 1)
            if any(isinstance(v, RtVal) and v.obj is next for v in funcs):
                it = expr.args[0]
                if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) \
                        and it.func.id == "iter" and len(it.args) == 1:
                    it = it.args[0]
                vals = _iter_elems(it, scope, pos, depth + 1)
                if len(expr.args) == 2:
                    vals = vals + infer_expr_all(expr.args[1], scope, pos, depth + 1)
                return _dedupe(vals)
        for func in infer_expr_all(expr.func, scope, pos, depth + 1):
            if isinstance(func, ClassVal):
                out.append(InstanceVal(func))
            elif isinstance(func, RtVal) and isinstance(func.obj, type):
                if func.obj is type:
                    continue
                out.append(RtInst(func.obj))
            elif isinstance(func, FuncVal):
                out.extend(returns_of(func, depth + 1))
            elif isinstance(func, RtVal):
                if _is_random_choice(func.obj) and len(expr.args) == 1 \
                        and not expr.keywords:
                    out.extend(_iter_elems(expr.args[0], scope, pos, depth + 1))
                    continue
                out.extend(RtInst(t) for t in _stdlib_returns(func.obj))
        return _dedupe(out)
    if isinstance(expr, ast.IfExp):
        return _dedupe(infer_expr_all(expr.body, scope, pos, depth + 1)
                       + infer_expr_all(expr.orelse, scope, pos, depth + 1))
    if isinstance(expr, ast.BoolOp):
        out = []
        for v in expr.values:
            out.extend(infer_expr_all(v, scope, pos, depth + 1))
        return _dedupe(out)
    if isinstance(expr, ast.Compare):
        return [RtInst(bool)]
    if isinstance(expr, ast.UnaryOp):
        if isinstance(expr.op, ast.Not):
            return [RtInst(bool)]
        return [v for v in infer_expr_all(expr.operand, scope, pos, depth + 1)
                if isinstance(v, RtInst) and v.cls in _RT_RESULT_TYPES]
    if isinstance(expr, ast.BinOp):
        left = [v for v in infer_expr_all(expr.left, scope, pos, depth + 1)
                if isinstance(v, RtInst) and v.cls in _RT_RESULT_TYPES]
        return left
    if isinstance(expr, ast.NamedExpr):
        return infer_expr_all(expr.value, scope, pos, depth + 1)
    if isinstance(expr, ast.Subscript):
        out = _subscript_vals(expr, scope, pos, depth + 1)
        if not out:
            sl = expr.slice
            if not isinstance(sl, ast.Slice):
                out = _dict_value_vals(expr.value, scope, pos, depth + 1)
        return out
    return []


def infer_expr(expr, scope, line, depth=0):
    vals = infer_expr_all(expr, scope, line, depth)
    return vals[0] if vals else None


def _self_attr_defs(func, class_scope, name):
    args = list(func.args.posonlyargs) + list(func.args.args)
    if not args:
        return []
    decos = {getattr(d, "id", None) for d in func.decorator_list}
    if "staticmethod" in decos or "classmethod" in decos:
        return []
    self_name = args[0].arg
    fscope = Scope(func, class_scope, class_scope.ctx)
    out = []
    for node in ast.walk(func):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        elif isinstance(node, ast.AugAssign):
            targets, value = [node.target], None
        else:
            continue
        for t in targets:
            if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                    and t.value.id == self_name and t.attr == name:
                out.append(Def(name, "assign", node, fscope, value))
    out.sort(key=lambda d: _pos(d.node))
    return out


def attr_defs(cls, name, instance, seen=None):
    """Definitions (Def objects or values) of attribute `name` on a class."""
    if seen is None:
        seen = set()
    if id(cls.node) in seen or len(seen) > MAX_DEPTH:
        return []
    seen.add(id(cls.node))
    class_scope = Scope(cls.node, cls.scope, cls.scope.ctx)
    state, _ = flow_state(class_scope, (INF, INF))
    out = list(state.get(name, []))
    if instance:
        selfdefs = []
        for stmt in cls.node.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                selfdefs.extend(_self_attr_defs(stmt, class_scope, name))
        valued = [d for d in selfdefs if d.extra is not None or isinstance(d.node, ast.AnnAssign)]
        out.extend(valued or selfdefs)
    if out:
        return out
    for base_expr in cls.node.bases:
        for base in infer_expr_all(base_expr, cls.scope, _pos(cls.node)):
            if isinstance(base, ClassVal):
                res = attr_defs(base, name, instance, seen)
                if res:
                    return res
            elif isinstance(base, RtVal) and isinstance(base.obj, type) \
                    and base.obj is not object and hasattr(base.obj, name):
                try:
                    w = wrap(getattr(base.obj, name))
                except Exception:
                    w = None
                if w is not None:
                    return [w]
    return []


def get_attr_all(val, name, depth=0):
    if val is None or depth > MAX_DEPTH:
        return []
    if isinstance(val, (ClassVal, InstanceVal)):
        cls = val.cls if isinstance(val, InstanceVal) else val
        out = []
        for m in attr_defs(cls, name, isinstance(val, InstanceVal)):
            if isinstance(m, Def):
                out.extend(infer_def_all(m, depth + 1))
            else:
                out.append(m)
        return _dedupe(out)
    if isinstance(val, ModuleVal) and val.ctx is not None:
        state = module_state(val.ctx)
        defs = state.get(name)
        if defs:
            out = []
            for d in defs:
                out.extend(infer_def_all(d, depth + 1))
            return _dedupe(out)
    v = get_attr(val, name, depth)
    return [v] if v is not None else []


def get_attr(val, name, depth=0):
    if val is None or depth > MAX_DEPTH:
        return None
    if isinstance(val, (ClassVal, InstanceVal)):
        vals = get_attr_all(val, name, depth)
        return vals[0] if vals else None
    if isinstance(val, ModuleVal):
        if val.obj is not None:
            if hasattr(val.obj, name):
                try:
                    return wrap(getattr(val.obj, name))
                except Exception:
                    return None
            sub = runtime_import(val.obj.__name__ + "." + name)
            return ModuleVal(val.obj.__name__ + "." + name, obj=sub) if sub is not None else None
        if val.ctx is not None:
            d = module_defs(val.ctx).get(name)
            if d is not None:
                return infer_def(d, depth + 1)
        if val.dir is not None:
            found = _find_local(val.dir, [name])
            if found is not None:
                return _module_from(found, (val.name + "." + name)
                                    if getattr(val, "name", None) else None)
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
        else:
            if val.ctx is not None:
                for n, d in module_defs(val.ctx).items():
                    if not n.startswith("_"):
                        out[n] = describe(n, infer_def(d))
            for n in submodule_names(val):
                if not n.startswith("_"):
                    out.setdefault(n, ("module", "module %s" % n))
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
    if SETTINGS["case_insensitive"]:
        n = name.lower()
        p = prefix.lower()
    else:
        n, p = name, prefix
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


def _read_source(path):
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
    return lines


_IMPORT_RE = re.compile(r"^\s*import\s+(?:[\w.]+(?:\s+as\s+\w+)?\s*,\s*)*([\w.]*)$")
_FROM_MOD_RE = re.compile(r"^\s*from\s+(\.*)([\w.]*)$")
_FROM_IMPORT_RE = re.compile(
    r"^\s*from\s+(\.*)([\w.]*)\s+import\s+\(?\s*"
    r"(?:\w+(?:\s+as\s+\w+)?\s*,\s*)*$")


def _top_level_modules():
    names = set()
    root = _project_root()
    try:
        entries = os.listdir(root)
    except OSError:
        entries = []
    for e in entries:
        full = os.path.join(root, e)
        if e.endswith(".py") and os.path.isfile(full):
            if e[:-3].isidentifier():
                names.add(e[:-3])
        elif os.path.isdir(full) and e.isidentifier() and e != "__pycache__" \
                and _looks_like_package(full):
            names.add(e)
    for extra in _extra_paths():
        try:
            entries = os.listdir(extra)
        except OSError:
            continue
        for e in entries:
            full = os.path.join(extra, e)
            if e.endswith(".py") and os.path.isfile(full) and e[:-3].isidentifier():
                names.add(e[:-3])
            elif os.path.isdir(full) and e.isidentifier() and e != "__pycache__" \
                    and _looks_like_package(full):
                names.add(e)
    std = getattr(sys, "stdlib_module_names", None) or ()
    names.update(n for n in std if n.isidentifier())
    names.update(n for n in sys.builtin_module_names if n.isidentifier())
    return names


def _module_items(rel_dots, dotted, ctx):
    """Submodule names of the (possibly relative) package `dotted`."""
    level = len(rel_dots)
    if not dotted and not level:
        return {n: ("module", "module %s" % n) for n in _top_level_modules()}
    mod = resolve_module(dotted, ctx, level)
    if mod is None:
        return {}
    return {n: ("module", "module %s" % n) for n in submodule_names(mod)}


def _from_import_items(rel_dots, dotted, ctx):
    mod = resolve_module(dotted, ctx, len(rel_dots))
    if mod is None:
        return {}
    out = {}
    all_names = None
    if mod.ctx is not None:
        all_names = _literal_all(mod.ctx)
    elif mod.obj is not None:
        a = getattr(mod.obj, "__all__", None)
        if isinstance(a, (list, tuple)):
            all_names = [n for n in a if isinstance(n, str)]
    if all_names is not None:
        for n in all_names:
            vals = get_attr_all(mod, n)
            out[n] = describe(n, vals[0]) if vals else ("statement", "statement")
    else:
        out.update(list_attributes(mod))
    for n in submodule_names(mod):
        if all_names is None and n.startswith("_"):
            continue
        out.setdefault(n, ("module", "module %s" % n))
    return out


def _import_completions(ctx, rest, prefix, fuzzy):
    """Completions in an import statement context, or None if not in one."""
    items = None
    m = _IMPORT_RE.match(rest)
    if m:
        dotted = m.group(1)
        if dotted.endswith("."):
            items = _module_items("", dotted[:-1], ctx)
        elif dotted == "":
            items = _module_items("", "", ctx)
        else:
            return []
    if items is None:
        m = _FROM_MOD_RE.match(rest)
        if m:
            dots, dotted = m.group(1), m.group(2)
            if dotted.endswith("."):
                items = _module_items(dots, dotted[:-1], ctx)
            elif dotted == "":
                items = _module_items(dots, "", ctx)
            else:
                return []
    if items is None:
        m = _FROM_IMPORT_RE.match(rest)
        if m:
            items = _from_import_items(m.group(1), m.group(2), ctx)
    if items is None:
        return None
    out = []
    for name, (typ, desc) in items.items():
        if _matches(name, prefix, fuzzy):
            out.append({"name": name, "complete": name[len(prefix):],
                        "type": typ, "description": desc})
    return out


def complete(path, line, col, fuzzy):
    results = _complete(path, line, col, fuzzy)
    if SETTINGS["add_bracket"]:
        for r in results:
            if r.get("type") in ("function", "class"):
                r["complete"] += "("
    return results


def _namespace_items():
    """(name, info) pairs from the interpreter namespaces; first match wins."""
    out = []
    seen = set()
    for ns in NAMESPACES[0] or []:
        for name, info in ns.items():
            if name in seen:
                continue
            seen.add(name)
            out.append((name, info))
    return out


def _namespace_attributes(root, scope, line):
    """Attributes of the runtime namespace value `root` (fallback only)."""
    try:
        if root in visible(scope, line):
            return {}
    except Exception:
        pass
    for name, info in _namespace_items():
        if name != root:
            continue
        attrs = {}
        listed = info.get("attributes")
        if isinstance(listed, list):
            for a in listed:
                if isinstance(a, str) and a:
                    attrs.setdefault(a, (info["type"], "%s (runtime)" % info["type"]))
        mod = info.get("module") if isinstance(info.get("module"), str) else None
        orig = info.get("name") if isinstance(info.get("name"), str) else name
        obj = None
        try:
            if info["type"] == "module":
                obj = runtime_import(mod or orig)
            elif mod:
                m = runtime_import(mod)
                if m is not None:
                    obj = getattr(m, orig, None)
        except Exception:
            obj = None
        if obj is not None:
            try:
                for a, td in list_attributes(wrap(obj) if info["type"] != "module"
                                             else ModuleVal(mod or orig, obj=obj)).items():
                    attrs.setdefault(a, td)
            except Exception:
                pass
        return attrs
    return {}


def _complete(path, line, col, fuzzy):
    lines = _read_source(path)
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
    ctx = FileCtx(path, tree, lines)
    _FILE_CACHE[os.path.abspath(path)] = ctx
    scope = _find_scope(ctx.module_scope, line, len(_indent_of(before)), lines)

    results = []
    if prefix and prefix[0].isdigit():
        return results

    imp = _import_completions(ctx, rest, prefix, fuzzy)
    if imp is not None:
        imp.sort(key=_sort_key)
        return imp

    if rest.endswith("."):
        receiver = _scan_receiver(rest[:-1])
        if not receiver or receiver[0].isdigit() and "." not in receiver:
            return results
        try:
            expr = ast.parse(receiver, mode="eval").body
        except SyntaxError:
            return results
        attrs = {}
        # Keep the inference position within the stand-in cursor line so the
        # cursor is still considered inside its enclosing block (narrowing).
        ipos = (line, max(len(indent), min(col, len(work[line - 1]))))
        for val in infer_expr_all(expr, scope, ipos):
            for name, td in list_attributes(val).items():
                attrs.setdefault(name, td)
        if not attrs and NAMESPACES[0] and isinstance(expr, ast.Name):
            attrs = _namespace_attributes(expr.id, scope, line)
        for name, (typ, desc) in attrs.items():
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
        for name, info in _namespace_items():
            if name in seen or hasattr(builtins, name) or name in KEYWORD_SET \
                    or not _matches(name, prefix, fuzzy):
                continue
            seen.add(name)
            typ = info["type"]
            results.append({"name": name, "complete": name[len(prefix):],
                            "type": typ, "description": "%s (runtime)" % typ})
        for kw in KEYWORDS:
            if _matches(kw, prefix, fuzzy):
                results.append({"name": kw, "complete": kw[len(prefix):],
                                "type": "keyword", "description": kw})
    results.sort(key=_sort_key)
    return results


# ---------------------------------------------------------------------------
# Definitions output (infer / goto)
# ---------------------------------------------------------------------------

PROJECT_ROOT = [None]


def _rel(path):
    root = PROJECT_ROOT[0] or os.getcwd()
    if PROJECT_CFG["sys_path"] or PROJECT_CFG["added_sys_path"]:
        ap = os.path.abspath(path)
        if not _within_root(ap):
            for extra in _extra_paths():
                try:
                    if os.path.commonpath([ap, extra]) == extra:
                        return ap.replace(os.sep, "/")
                except ValueError:
                    pass
    try:
        out = os.path.relpath(os.path.abspath(path), root)
    except ValueError:
        out = os.path.abspath(path)
    return out.replace(os.sep, "/")


def _modname(ctx):
    return getattr(ctx, "modname_override", None) or _dir_modname(ctx.path)


def _qualmap(ctx):
    if ctx._qualmap is None:
        qm = {}

        def visit(body, prefix):
            for stmt in walk_stmts(body):
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    q = prefix + [stmt.name]
                    qm[id(stmt)] = ".".join(q)
                    visit(stmt.body, q)
        visit(ctx.tree.body, [])
        ctx._qualmap = qm
    return ctx._qualmap


def _scope_qual(scope):
    ctx = scope.ctx
    mod = _modname(ctx)
    if isinstance(scope.node, ast.Module):
        return mod
    q = _qualmap(ctx).get(id(scope.node))
    return mod + "." + q if q else mod


def _line_text(ctx, lineno):
    if ctx is not None and 1 <= lineno <= len(ctx.lines):
        return ctx.lines[lineno - 1]
    return ""


def _char_col(ctx, lineno, byte_col):
    text = _line_text(ctx, lineno)
    try:
        return len(text.encode("utf-8")[:byte_col].decode("utf-8", errors="ignore"))
    except Exception:
        return byte_col


def _byte_col(text, char_col):
    return len(text[:char_col].encode("utf-8"))


_DEF_RE = re.compile(r"(?:async\s+)?(?:def|class)\s+")


def _defname_col(ctx, node):
    text = _line_text(ctx, node.lineno)
    start = _char_col(ctx, node.lineno, node.col_offset)
    m = _DEF_RE.match(text, start)
    if m:
        return m.end()
    idx = text.find(node.name, start)
    return idx if idx >= 0 else start


def _stmt_text(ctx, node):
    text = _line_text(ctx, node.lineno)
    start = _char_col(ctx, node.lineno, node.col_offset)
    if node.end_lineno == node.lineno:
        seg = text[start:_char_col(ctx, node.lineno, node.end_col_offset)]
    else:
        seg = text[start:]
    seg = seg.strip()
    if isinstance(node, ast.stmt) and hasattr(node, "body") and seg.endswith(":"):
        seg = seg[:-1].rstrip()
    return seg


def _entry(name, typ, full_name, module_path, line, column, description, docstring):
    return {"name": name, "type": typ, "full_name": full_name,
            "module_path": module_path, "line": line, "column": column,
            "description": description, "docstring": docstring or ""}


def _doc(node):
    try:
        return ast.get_docstring(node) or ""
    except TypeError:
        return ""


def _func_desc(node):
    try:
        args = ast.unparse(node.args)
    except Exception:
        args = "..."
    return "def %s(%s)" % (node.name, args)


def _rt_name(obj):
    return getattr(obj, "__name__", None) or type(obj).__name__


def _rt_full(obj):
    mod = getattr(obj, "__module__", None) or "builtins"
    qual = getattr(obj, "__qualname__", None) or _rt_name(obj)
    return "%s.%s" % (mod, qual)


def value_entry(val):
    if isinstance(val, (ClassVal, InstanceVal)):
        cls = val.cls if isinstance(val, InstanceVal) else val
        ctx = cls.scope.ctx
        node = cls.node
        inst = isinstance(val, InstanceVal)
        return _entry(node.name, "instance" if inst else "class",
                      _scope_qual(cls.scope) + "." + node.name, _rel(ctx.path),
                      node.lineno, _defname_col(ctx, node),
                      ("instance of %s" if inst else "class %s") % node.name, _doc(node))
    if isinstance(val, FuncVal):
        node = val.node
        if val.scope is None or isinstance(node, ast.Lambda):
            return None
        ctx = val.scope.ctx
        return _entry(node.name, "function", _scope_qual(val.scope) + "." + node.name,
                      _rel(ctx.path), node.lineno, _defname_col(ctx, node),
                      _func_desc(node), _doc(node))
    if isinstance(val, ModuleVal):
        short = val.name.split(".")[-1] if val.name else ""
        if val.ctx is not None:
            return _entry(short, "module", val.name, _rel(val.ctx.path), 1, 0,
                          "module %s" % short, _doc(val.ctx.tree))
        if val.dir is not None:
            return _entry(short, "module", val.name, _rel(val.dir), 0, 0,
                          "module %s" % short, "")
        doc = inspect.getdoc(val.obj) if val.obj is not None else ""
        return _entry(short, "module", val.name, "", 0, 0, "module %s" % short, doc or "")
    if isinstance(val, RtInst):
        if val.cls is NONE_TYPE:
            return _entry("None", "instance", "builtins.None", "", 0, 0, "instance of None", "")
        name = _rt_name(val.cls)
        return _entry(name, "instance", _rt_full(val.cls), "", 0, 0,
                      "instance of %s" % name, "")
    if isinstance(val, RtVal):
        obj = val.obj
        name = _rt_name(obj)
        if isinstance(obj, type):
            return _entry(name, "class", _rt_full(obj), "", 0, 0, "class %s" % name, "")
        typ, desc = describe(name, val)
        try:
            desc = "def %s%s" % (name, inspect.signature(obj))
        except (TypeError, ValueError):
            pass
        return _entry(name, typ, _rt_full(obj), "", 0, 0, desc, "")
    return None


def _alias_col(ctx, stmt, alias, bound):
    lineno = getattr(alias, "lineno", stmt.lineno)
    text = _line_text(ctx, lineno)
    start = _char_col(ctx, lineno, getattr(alias, "col_offset", stmt.col_offset))
    if alias.asname and alias.asname == bound:
        m = re.compile(r"\bas\s+(%s)\b" % re.escape(bound)).search(text, start)
        if m:
            return lineno, m.start(1)
    else:
        idx = text.find(bound, start)
        if idx >= 0:
            return lineno, idx
    return lineno, start


def _target_pos(d):
    """(line, char col) of the name being bound by assignment Def d."""
    ctx = d.scope.ctx
    node = d.node
    if isinstance(node, ast.ExceptHandler):
        text = _line_text(ctx, node.lineno)
        m = re.compile(r"\bas\s+(%s)\b" % re.escape(d.name)).search(text)
        if m:
            return node.lineno, m.start(1)
        return node.lineno, _char_col(ctx, node.lineno, node.col_offset)
    cands = []
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and n.id == d.name and isinstance(n.ctx, ast.Store):
            cands.append((n.lineno, n.col_offset))
        elif isinstance(n, ast.Attribute) and n.attr == d.name and isinstance(n.ctx, ast.Store):
            cands.append((n.end_lineno, n.end_col_offset - len(n.attr.encode("utf-8"))))
    if cands:
        ln, c = min(cands)
        return ln, _char_col(ctx, ln, c)
    return node.lineno, _char_col(ctx, node.lineno, node.col_offset)


def def_entry(d):
    """Entry describing where Def d binds its name (for goto)."""
    ctx = d.scope.ctx
    path = _rel(ctx.path)
    full = _scope_qual(d.scope) + "." + d.name
    if d.kind == "def":
        return value_entry(FuncVal(d.node, d.scope))
    if d.kind == "class":
        return value_entry(ClassVal(d.node, d.scope))
    if d.kind == "param":
        return _entry(d.name, "param", full, path, d.node.lineno,
                      _char_col(ctx, d.node.lineno, d.node.col_offset),
                      "param %s" % d.name, "")
    if d.kind in ("import", "importfrom"):
        stmt = d.node
        alias = None
        for a in stmt.names:
            bound = a.asname or (a.name.split(".")[0] if d.kind == "import" else a.name)
            if bound == d.name:
                alias = a
                break
        if alias is None:
            return None
        ln, col = _alias_col(ctx, stmt, alias, d.name)
        if d.kind == "import":
            typ = "module"
            fname = alias.name if alias.asname else d.name
        else:
            modname, level, attr = d.extra
            fname = (modname + "." + attr) if modname else attr
            vals = infer_def_all(d)
            typ = describe(d.name, vals[0])[0] if vals else "statement"
            if vals:
                e = value_entry(vals[0])
                if e is not None and e["full_name"]:
                    fname = e["full_name"]
        return _entry(d.name, typ, fname, path, ln, col, _stmt_text(ctx, stmt), "")
    if d.kind == "value":
        return value_entry(d.extra) if d.extra is not None else None
    ln, col = _target_pos(d)
    return _entry(d.name, "statement", full, path, ln, col, _stmt_text(ctx, d.node), "")


# ---------------------------------------------------------------------------
# Cursor resolution
# ---------------------------------------------------------------------------


def _parents(tree):
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    return parents


def _scope_for(ctx, node, parents):
    chain = []
    c, p = node, parents.get(node)
    while p is not None:
        if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                and any(c is b for b in p.body):
            chain.append(p)
        c, p = p, parents.get(p)
    s = ctx.module_scope
    for n in reversed(chain):
        s = Scope(n, s, ctx)
    return s


def _enclosing_stmt(node, parents):
    n = node
    while n is not None and not isinstance(n, ast.stmt):
        n = parents.get(n)
    return n


def _token_is_name(text, line, col):
    import tokenize
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            (sl, sc), (el, ec) = tok.start, tok.end
            if (sl, sc) <= (line, col) < (el, ec) or ((sl, sc) <= (line, col) <= (el, ec)
                                                       and tok.type == tokenize.NAME):
                if tok.type == tokenize.NAME:
                    return True
                if tok.type in (tokenize.STRING, tokenize.COMMENT) or \
                        tok.type == getattr(tokenize, "FSTRING_MIDDLE", -1):
                    return False
            if (sl, sc) > (line, col):
                break
    except (tokenize.TokenError, SyntaxError, IndentationError):
        pass
    return None


def _find_target(ctx, line, bcol, word):
    for node in ast.walk(ctx.tree):
        if isinstance(node, ast.Name):
            if node.lineno == line and node.col_offset == bcol and node.id == word:
                return ("name", node)
        elif isinstance(node, ast.Attribute):
            if node.attr == word and node.end_lineno == line and \
                    node.end_col_offset - len(word.encode("utf-8")) == bcol:
                return ("attr", node)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.lineno == line and node.name == word:
                text = _line_text(ctx, line)
                if _byte_col(text, _defname_col(ctx, node)) == bcol:
                    return ("defname", node)
        elif isinstance(node, ast.arg):
            if node.lineno == line and node.col_offset == bcol and node.arg == word:
                return ("arg", node)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if not (node.lineno <= line <= node.end_lineno):
                continue
            for a in node.names:
                if getattr(a, "lineno", node.lineno) != line:
                    continue
                if a.asname == word:
                    bound = word
                elif word in a.name.split("."):
                    bound = a.asname or (a.name.split(".")[0] if isinstance(node, ast.Import)
                                         else a.name)
                else:
                    continue
                ln, c = _alias_col(ctx, node, a, word)
                if ln == line and _byte_col(_line_text(ctx, line), c) == bcol:
                    return ("alias", (node, a, bound))
            if isinstance(node, ast.ImportFrom) and node.module and node.lineno == line:
                parts = node.module.split(".")
                if word in parts:
                    text = _line_text(ctx, line)
                    m = re.compile(r"from\s+\.*").match(text, _char_col(ctx, line, node.col_offset))
                    if m:
                        c = m.end()
                        for i, part in enumerate(parts):
                            if part == word and _byte_col(text, c) == bcol:
                                return ("frommod", (node, ".".join(parts[:i + 1])))
                            c = text.find(".", c) + 1 if i + 1 < len(parts) else c
    return None


FOLLOW = [False]


def _module_attr_defs(mod, name):
    """(defs, vals) for attribute `name` of a module value."""
    if mod.ctx is not None:
        state = module_state(mod.ctx)
        defs = state.get(name)
        if defs:
            return list(defs), []
    v = get_attr(mod, name)
    return [], ([v] if v is not None else [])


def follow_def(d, seen=None, depth=0):
    """Entries for the final definition reached by following an import Def.
    Returns None when the chain cannot be followed to a source definition."""
    if seen is None:
        seen = set()
    key = (id(d.node), d.name)
    if key in seen or depth > MAX_DEPTH:
        return None
    seen.add(key)
    if d.kind == "import":
        mod = resolve_module(d.extra, d.scope.ctx)
        if mod is None or mod.obj is not None:
            return None
        e = value_entry(mod)
        return [e] if e else None
    if d.kind != "importfrom":
        e = def_entry(d)
        return [e] if e else None
    modname, level, attr = d.extra
    mod = resolve_module(modname, d.scope.ctx, level)
    if mod is None or mod.obj is not None:
        return None
    defs, vals = _module_attr_defs(mod, attr)
    out = []
    for sub in defs:
        if sub.kind in ("import", "importfrom"):
            r = follow_def(sub, seen, depth + 1)
            if r is None:
                e = def_entry(sub)
                r = [e] if e else []
            out.extend(r)
        else:
            e = def_entry(sub)
            if e:
                out.append(e)
    for v in vals:
        if isinstance(v, ModuleVal) and v.obj is not None:
            continue
        e = value_entry(v)
        if e and e["module_path"]:
            out.append(e)
    return out or None


def _stub_backed_import(d):
    """True when `d` is a from-import whose source module has a .pyi stub."""
    if d.kind != "importfrom":
        return False
    try:
        modname, level, _attr = d.extra
        mod = resolve_module(modname, d.scope.ctx, level)
    except Exception:
        return False
    return mod is not None and (getattr(mod, "src_ctx", None) is not None
                                or getattr(mod, "stub_only", False))


def goto_entries(d):
    if d.kind in ("import", "importfrom") and (FOLLOW[0] or _stub_backed_import(d)):
        r = follow_def(d)
        if r:
            return r
    e = def_entry(d)
    return [e] if e else []


def _entries_from_vals(vals):
    return [e for e in (value_entry(v) for v in _dedupe(vals)) if e is not None]


def _attr_goto(base_vals, name):
    out = []
    for base in base_vals:
        if isinstance(base, (ClassVal, InstanceVal)):
            cls = base.cls if isinstance(base, InstanceVal) else base
            for m in attr_defs(cls, name, isinstance(base, InstanceVal)):
                out.append(def_entry(m) if isinstance(m, Def) else value_entry(m))
        elif isinstance(base, ModuleVal) and base.ctx is not None:
            state = module_state(base.ctx)
            defs = state.get(name)
            if defs:
                for d in defs:
                    out.extend(goto_entries(d))
            else:
                out.extend(value_entry(v) for v in get_attr_all(base, name))
        else:
            out.extend(value_entry(v) for v in get_attr_all(base, name))
    return [e for e in out if e is not None]


def navigate(cmd, path, line, col):
    lines = _read_source(path)
    if line < 1 or line > len(lines):
        raise SithError("line out of range")
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise SithError("column out of range")
    s = col
    if not (s < len(cur) and _is_ident_char(cur[s])):
        if s > 0 and _is_ident_char(cur[s - 1]):
            s -= 1
        else:
            raise SithError("cursor is not on a name")
    while s > 0 and _is_ident_char(cur[s - 1]):
        s -= 1
    e = s
    while e < len(cur) and _is_ident_char(cur[e]):
        e += 1
    word = cur[s:e]
    if not word or word[0].isdigit() or not word.isidentifier():
        raise SithError("cursor is not on a name")
    if keyword.iskeyword(word) and word not in ("True", "False", "None"):
        raise SithError("cursor is not on a name")
    if _token_is_name("\n".join(lines) + "\n", line, s) is False:
        raise SithError("cursor is not on a name")
    if word in ("True", "False", "None"):
        if cmd == "goto":
            return []
        return _entries_from_vals([RtInst(type(eval(word)))])

    tree = tolerant_parse(lines)
    ctx = FileCtx(path, tree, lines)
    _FILE_CACHE[os.path.abspath(path)] = ctx
    bcol = _byte_col(cur, s)
    target = _find_target(ctx, line, bcol, word)
    if target is None:
        return []
    kind, node = target
    parents = _parents(tree)
    if kind == "name":
        scope = _scope_for(ctx, node, parents)
        if isinstance(node.ctx, ast.Store):
            stmt = _enclosing_stmt(node, parents)
            tmp = {}
            if stmt is not None:
                scope._add_stmt(stmt, tmp)
            d = tmp.get(word)
            if d is None or d.kind != "assign":
                d = Def(word, "assign", stmt or node, scope, None)
            if cmd == "goto":
                e = def_entry(d)
                e["line"], e["column"] = line, s
                return [e]
            return _entries_from_vals(infer_def_all(d))
        if cmd == "goto":
            defs, _ = lookup_all(word, scope, _pos(node))
            if not defs:
                if hasattr(builtins, word):
                    return _entries_from_vals([wrap(getattr(builtins, word))])
                return []
            return [e for d in defs for e in goto_entries(d)]
        return _entries_from_vals(infer_name_all(word, scope, _pos(node)))
    if kind == "attr":
        scope = _scope_for(ctx, node, parents)
        bases = infer_expr_all(node.value, scope, _pos(node))
        if cmd == "goto":
            return _attr_goto(bases, word)
        return _entries_from_vals(infer_expr_all(node, scope, _pos(node)))
    if kind == "defname":
        scope = _scope_for(ctx, node, parents)
        if isinstance(node, ast.ClassDef):
            return _entries_from_vals([ClassVal(node, scope)])
        return _entries_from_vals([FuncVal(node, scope)])
    if kind == "arg":
        fn = parents.get(parents.get(node))
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return []
        fscope = Scope(fn, _scope_for(ctx, fn, parents), ctx)
        tmp = {}
        fscope._add_params(tmp)
        d = tmp.get(word) or Def(word, "param", node, fscope)
        if cmd == "goto":
            return [def_entry(d)]
        return _entries_from_vals(infer_def_all(d))
    if kind == "alias":
        stmt, alias, bound = node
        scope = _scope_for(ctx, stmt, parents)
        if isinstance(stmt, ast.Import) and not alias.asname and word != bound:
            parts = alias.name.split(".")
            mod = resolve_module(".".join(parts[:parts.index(word) + 1]), ctx)
            return _entries_from_vals([mod] if mod else [])
        kind_ = "import" if isinstance(stmt, ast.Import) else "importfrom"
        extra = (alias.name if alias.asname else bound) if kind_ == "import" else \
            (stmt.module or "", stmt.level, alias.name)
        d = Def(bound, kind_, stmt, scope, extra)
        if cmd == "goto":
            return goto_entries(d)
        return _entries_from_vals(infer_def_all(d))
    if kind == "frommod":
        stmt, modname = node
        mod = resolve_module(modname, ctx, stmt.level)
        return _entries_from_vals([mod] if mod else [])
    return []


def _sort_defs(entries):
    out, seen = [], set()
    for e in entries:
        k = json.dumps(e, sort_keys=True)
        if k not in seen:
            seen.add(k)
            out.append(e)
    out.sort(key=lambda e: (e["module_path"], e["line"], e["column"]))
    return out


# ---------------------------------------------------------------------------
# Stub -> source remapping (goto)
# ---------------------------------------------------------------------------


def _unstub_entry(e):
    """Map a goto entry located in a stub file to the runtime source, when
    the definition exists there."""
    if not e or not e.get("module_path"):
        return e
    for stub, src in STUB_SRC.items():
        if _rel(stub) != e["module_path"]:
            continue
        sctx = load_local(src)
        if sctx is None:
            return e
        if e["type"] == "module":
            out = dict(e)
            out["module_path"] = _rel(src)
            return out
        mod = _dir_modname(src)
        full = e.get("full_name") or ""
        if not full.startswith(mod + "."):
            return e
        parts = full[len(mod) + 1:].split(".")
        scope = sctx.module_scope
        for p in parts[:-1]:
            d = scope.defs().get(p)
            if d is None or d.kind not in ("def", "class"):
                return e
            scope = Scope(d.node, scope, sctx)
        d = scope.defs().get(parts[-1])
        if d is None:
            return e
        try:
            r = def_entry(d)
        except Exception:
            r = None
        return r or e
    return e


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------


def _scan_code(text, start, end, on_char):
    """Scan text[start:end] skipping strings and comments, calling
    on_char(index, char) for each code character."""
    i = start
    while i < end:
        c = text[i]
        if c == "#":
            j = text.find("\n", i)
            i = end if j < 0 else j
            continue
        if c in "'\"":
            q = text[i:i + 3] if text[i:i + 3] in ("'''", '"""') else c
            i += len(q)
            while i < end:
                if text[i] == "\\":
                    i += 2
                    continue
                if text.startswith(q, i):
                    i += len(q)
                    break
                if len(q) == 1 and text[i] == "\n":
                    i += 1
                    break
                i += 1
            continue
        on_char(i, c)
        i += 1


def _open_brackets(text, end):
    stack = []

    def on(i, c):
        if c in "([{":
            stack.append(i)
        elif c in ")]}":
            if stack:
                stack.pop()
    _scan_code(text, 0, end, on)
    return stack


def _callee_text(text, p):
    j = p
    while j > 0 and text[j - 1] in " \t":
        j -= 1
    end = j
    while j > 0:
        c = text[j - 1]
        if _is_ident_char(c) or c == ".":
            j -= 1
        elif c in ")]":
            depth, k = 0, j - 1
            while k >= 0:
                if text[k] in ")]}":
                    depth += 1
                elif text[k] in "([{":
                    depth -= 1
                    if depth == 0:
                        break
                k -= 1
            if k < 0:
                break
            j = k
        else:
            break
    return text[j:end].strip()


def _split_args(text, start, end):
    parts = []
    depth = [0]
    last = [start]

    def on(i, c):
        if c in "([{":
            depth[0] += 1
        elif c in ")]}":
            depth[0] -= 1
        elif c == "," and depth[0] == 0:
            parts.append(text[last[0]:i])
            last[0] = i + 1
    _scan_code(text, start, end, on)
    parts.append(text[last[0]:end])
    return parts


_KW_ARG_RE = re.compile(r"^\s*([A-Za-z_]\w*)\s*=(?!=)")


def _is_decorated(node, name):
    for d in getattr(node, "decorator_list", []):
        n = d.func if isinstance(d, ast.Call) else d
        if (isinstance(n, ast.Name) and n.id == name) or \
                (isinstance(n, ast.Attribute) and n.attr == name):
            return True
    return False


def _unparse(node):
    try:
        return ast.unparse(node)
    except Exception:
        return "..."


def _ast_params(fn, drop_first):
    """List of (rendered, kind, name) for a function node."""
    a = fn.args
    positional = list(a.posonlyargs) + list(a.args)
    defaults = [None] * (len(positional) - len(a.defaults)) + list(a.defaults)
    pairs = list(zip(positional, defaults))
    if drop_first and pairs:
        pairs = pairs[1:]

    def render(arg, default, prefix=""):
        s = prefix + arg.arg
        if arg.annotation is not None:
            s += ": " + _unparse(arg.annotation)
        if default is not None:
            s += "=" + _unparse(default)
        return s
    out = []
    nposonly = len(a.posonlyargs) - (1 if drop_first and a.posonlyargs else 0)
    for i, (arg, dflt) in enumerate(pairs):
        out.append((render(arg, dflt), "posonly" if i < nposonly else "pos", arg.arg))
    if a.vararg is not None:
        out.append((render(a.vararg, None, "*"), "vararg", a.vararg.arg))
    elif a.kwonlyargs:
        out.append(("*", "sep", None))
    for arg, dflt in zip(a.kwonlyargs, a.kw_defaults):
        out.append((render(arg, dflt), "kwonly", arg.arg))
    if a.kwarg is not None:
        out.append((render(a.kwarg, None, "**"), "varkw", a.kwarg.arg))
    return out


def _rt_params(obj):
    try:
        sig = inspect.signature(obj)
    except (TypeError, ValueError):
        return None
    out = []
    for p in sig.parameters.values():
        if p.kind == p.VAR_POSITIONAL:
            out.append(("*" + p.name, "vararg", p.name))
        elif p.kind == p.VAR_KEYWORD:
            out.append(("**" + p.name, "varkw", p.name))
        else:
            s = p.name
            if p.default is not p.empty:
                s += "=" + repr(p.default)
            kind = {p.POSITIONAL_ONLY: "posonly", p.KEYWORD_ONLY: "kwonly"}.get(p.kind, "pos")
            out.append((s, kind, p.name))
    return out


def _param_index(params, prev, cur):
    """Index of the parameter bound by the current argument."""
    for kind, _ in prev:
        if kind in ("star", "dstar"):
            return None
    m = _KW_ARG_RE.match(cur)
    if m:
        name = m.group(1)
        for i, (_, k, n) in enumerate(params):
            if n == name and k in ("pos", "kwonly"):
                return i
        for i, (_, k, n) in enumerate(params):
            if k == "varkw":
                return i
        return None
    if cur.strip().startswith("*"):
        return None
    if any(kind == "kw" for kind, _ in prev):
        return None
    npos = sum(1 for kind, _ in prev if kind == "pos")
    positional = [i for i, (_, k, _) in enumerate(params) if k in ("posonly", "pos")]
    if npos < len(positional):
        return positional[npos]
    for i, (_, k, _) in enumerate(params):
        if k == "vararg":
            return i
    return None


def _overloads(fv):
    scope = fv.scope
    node = fv.node
    if scope is None or not hasattr(scope.node, "body"):
        return [fv]
    sibs = [s for s in walk_stmts(scope.node.body)
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and s.name == node.name
            and _is_decorated(s, "overload")]
    if not sibs:
        return [fv]
    return [FuncVal(s, scope) for s in sibs]


def _dataclass_fields(cls, seen=None):
    """Ordered {name: (rendered, kw_only)} of dataclass init fields, or None
    when `cls` is not a dataclass."""
    if seen is None:
        seen = set()
    if id(cls.node) in seen or len(seen) > MAX_DEPTH:
        return None
    seen.add(id(cls.node))
    fields = {}
    is_dc = _is_decorated(cls.node, "dataclass")
    kw_only_all = False
    for d in cls.node.decorator_list:
        if isinstance(d, ast.Call):
            for k in d.keywords:
                if k.arg == "kw_only" and isinstance(k.value, ast.Constant) \
                        and k.value.value is True:
                    kw_only_all = True
    for base_expr in reversed(cls.node.bases):
        try:
            bases = infer_expr_all(base_expr, cls.scope, _pos(cls.node))
        except Exception:
            bases = []
        for base in bases:
            if isinstance(base, ClassVal):
                sub = _dataclass_fields(base, seen)
                if sub:
                    for k, v in sub.items():
                        fields.pop(k, None)
                        fields[k] = v
                break
    if not is_dc:
        return fields or None
    kw_only = kw_only_all
    for stmt in cls.node.body:
        if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
            continue
        ann = _unparse(stmt.annotation)
        if ann.split("[")[0].split(".")[-1] == "KW_ONLY":
            kw_only = True
            continue
        if ann.split("[")[0].split(".")[-1] == "ClassVar":
            continue
        default = stmt.value
        if isinstance(default, ast.Call):
            fn = default.func
            fname = fn.id if isinstance(fn, ast.Name) else \
                fn.attr if isinstance(fn, ast.Attribute) else None
            if fname == "field":
                init = True
                new_default = None
                for k in default.keywords:
                    if k.arg == "init" and isinstance(k.value, ast.Constant) \
                            and k.value.value is False:
                        init = False
                    elif k.arg == "default":
                        new_default = k.value
                    elif k.arg == "default_factory":
                        new_default = ast.Call(func=k.value, args=[], keywords=[])
                if not init:
                    fields.pop(stmt.target.id, None)
                    continue
                default = new_default
        s = stmt.target.id + ": " + ann
        if default is not None:
            s += "=" + _unparse(default)
        name = stmt.target.id
        if name in fields:
            fields[name] = (s, kw_only)
        else:
            fields[name] = (s, kw_only)
    return fields


def _dataclass_params(cls):
    fields = _dataclass_fields(cls)
    if fields is None:
        return None
    pos = [(s, "pos", n) for n, (s, kw) in fields.items() if not kw]
    kws = [(s, "kwonly", n) for n, (s, kw) in fields.items() if kw]
    if kws:
        return pos + [("*", "sep", None)] + kws
    return pos


def _sig_entries(val):
    """[(sort key, signature dict without index, params)]"""
    out = []
    if isinstance(val, FuncVal) and val.scope is not None and \
            not isinstance(val.node, ast.Lambda):
        for fv in _overloads(val):
            node = fv.node
            drop = fv.scope.is_class and not _is_decorated(node, "staticmethod")
            params = _ast_params(node, drop)
            desc = "def %s(%s)" % (node.name, ", ".join(p[0] for p in params))
            if node.returns is not None:
                desc += " -> " + _unparse(node.returns)
            out.append(((_rel(fv.scope.ctx.path), node.lineno),
                        {"name": node.name, "description": desc, "docstring": _doc(node)},
                        params))
    elif isinstance(val, ClassVal):
        cls = val
        inits = [m for m in attr_defs(cls, "__init__", False)
                 if isinstance(m, Def) and m.kind == "def"]
        doc = _doc(cls.node)
        own_init = any(isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))
                       and s.name == "__init__" for s in cls.node.body)
        dc_params = None if own_init else _dataclass_params(cls)
        if dc_params is not None and _is_decorated(cls.node, "dataclass"):
            desc = "def %s(%s)" % (cls.node.name, ", ".join(p[0] for p in dc_params))
            out.append(((_rel(cls.scope.ctx.path), cls.node.lineno),
                        {"name": cls.node.name, "description": desc,
                         "docstring": doc}, dc_params))
        elif inits:
            for fv in _overloads(FuncVal(inits[0].node, inits[0].scope)):
                params = _ast_params(fv.node, True)
                desc = "def %s(%s)" % (cls.node.name, ", ".join(p[0] for p in params))
                out.append(((_rel(fv.scope.ctx.path), fv.node.lineno),
                            {"name": cls.node.name, "description": desc,
                             "docstring": doc or _doc(fv.node)}, params))
        else:
            out.append(((_rel(cls.scope.ctx.path), cls.node.lineno),
                        {"name": cls.node.name, "description": "def %s()" % cls.node.name,
                         "docstring": doc}, []))
    elif isinstance(val, RtVal) and callable(val.obj):
        params = _rt_params(val.obj)
        if params is not None:
            name = _rt_name(val.obj)
            out.append((("", 0), {"name": name,
                                  "description": "def %s(%s)" % (name, ", ".join(p[0] for p in params)),
                                  "docstring": inspect.getdoc(val.obj) or ""}, params))
    return out


def signatures(path, line, col):
    lines = _read_source(path)
    if line < 1 or line > len(lines):
        raise SithError("line out of range")
    if col < 0 or col > len(lines[line - 1]):
        raise SithError("column out of range")
    text = "\n".join(lines)
    offset = sum(len(x) + 1 for x in lines[:line - 1]) + col
    stack = _open_brackets(text, offset)
    paren = callee = None
    for p in reversed(stack):
        if text[p] != "(":
            continue
        c = _callee_text(text, p)
        if not c or c[0].isdigit():
            continue
        try:
            expr = ast.parse(c, mode="eval").body
        except SyntaxError:
            continue
        paren, callee = p, expr
        break
    if paren is None:
        return []
    pline = text.count("\n", 0, paren) + 1
    pcol = paren - (text.rfind("\n", 0, paren) + 1)
    tree = tolerant_parse(lines)
    ctx = FileCtx(path, tree, lines)
    _FILE_CACHE[os.path.abspath(path)] = ctx
    pl = lines[pline - 1]
    scope = _find_scope(ctx.module_scope, pline, len(_indent_of(pl)), lines)
    args = _split_args(text, paren + 1, offset)
    prev = []
    for a in args[:-1]:
        st = a.strip()
        if st.startswith("**"):
            prev.append(("dstar", st))
        elif st.startswith("*"):
            prev.append(("star", st))
        elif _KW_ARG_RE.match(st):
            prev.append(("kw", st))
        else:
            prev.append(("pos", st))
    cur = args[-1]
    results, seen = [], set()
    for val in infer_expr_all(callee, scope, (pline, pcol)):
        for key, sig, params in _sig_entries(val):
            ident = (key, sig["description"])
            if ident in seen:
                continue
            seen.add(ident)
            out = {"name": sig["name"], "params": [p[0] for p in params],
                   "index": _param_index(params, prev, cur),
                   "description": sig["description"], "docstring": sig["docstring"]}
            results.append((key, out))
    results.sort(key=lambda r: r[0])
    return [r[1] for r in results]


# ---------------------------------------------------------------------------
# Project helpers, references, search, names
# ---------------------------------------------------------------------------


def _reset_state(root_file):
    _FILE_CACHE.clear()
    _CUT_CACHE.clear()
    _REACH_CACHE.clear()
    _FLOW_CACHE.clear()
    _PAIR_CUTS[0] = None
    _in_progress.clear()
    ROOT_FILE[0] = os.path.abspath(root_file)


def _project_files():
    root = _project_root()
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames
                             if not d.startswith(".") and d != "__pycache__")
        for f in sorted(filenames):
            if f.endswith(".py"):
                out.append(os.path.join(dirpath, f))
    out.sort(key=lambda p: _rel(p))
    return out


def _name_tokens(text, word):
    import tokenize
    out = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.NAME and tok.string == word:
                out.append(tok.start)
    except (tokenize.TokenError, SyntaxError, IndentationError):
        pass
    return out


def _identity(path, line, col):
    try:
        entries = navigate("goto", path, line, col)
    except (SithError, RecursionError):
        return set()
    ids = set()
    for e in entries:
        if not e:
            continue
        e = _unstub_entry(e)
        ids.add(e.get("full_name") or (e["module_path"], e["line"], e["column"]))
    return ids


def _is_def_occurrence(ctx, line, col, word, parents):
    bcol = _byte_col(_line_text(ctx, line), col)
    t = _find_target(ctx, line, bcol, word)
    if t is None:
        return None
    kind, node = t
    if kind in ("defname", "arg", "alias"):
        return True
    if kind in ("name", "attr"):
        return isinstance(node.ctx, ast.Store)
    return None


def _file_refs(path, word, target_ids):
    _reset_state(path)
    lines = _read_source(path)
    text = "\n".join(lines) + "\n"
    out = []
    toks = _name_tokens(text, word)
    if not toks:
        return out
    ctx = FileCtx(path, tolerant_parse(lines), lines)
    parents = _parents(ctx.tree)
    for (ln, c) in toks:
        is_def = _is_def_occurrence(ctx, ln, c, word, parents)
        if is_def is None:
            continue
        ids = _identity(path, ln, c)
        if ids & target_ids:
            out.append({"module_path": _rel(path), "line": ln, "column": c,
                        "is_definition": bool(is_def)})
    return out


def references(path, line, col, scope):
    lines = _read_source(path)
    if line < 1 or line > len(lines):
        raise SithError("line out of range")
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise SithError("column out of range")
    s = col
    if not (s < len(cur) and _is_ident_char(cur[s])):
        if s > 0 and _is_ident_char(cur[s - 1]):
            s -= 1
        else:
            return []
    while s > 0 and _is_ident_char(cur[s - 1]):
        s -= 1
    e = s
    while e < len(cur) and _is_ident_char(cur[e]):
        e += 1
    word = cur[s:e]
    if not word.isidentifier():
        return []
    _reset_state(path)
    target = _identity(path, line, s)
    if not target:
        return []
    files = [os.path.abspath(path)]
    if scope == "project":
        files = _project_files()
        if os.path.abspath(path) not in files:
            files.append(os.path.abspath(path))
    out = []
    for f in files:
        if f != os.path.abspath(path):
            try:
                with open(f, encoding="utf-8") as fh:
                    if word not in fh.read():
                        continue
            except (OSError, UnicodeDecodeError):
                continue
        out.extend(_file_refs(f, word, target))
    uniq = {(r["module_path"], r["line"], r["column"]): r for r in out}
    return sorted(uniq.values(), key=lambda r: (r["module_path"], r["line"], r["column"]))


def _name_entries(ctx, body, scope, all_scopes, out, top=True):
    """Collect definition entries for names bound in `body` of `scope`."""
    for stmt in walk_stmts(body):
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            kind = "class" if isinstance(stmt, ast.ClassDef) else "def"
            e = def_entry(Def(stmt.name, kind, stmt, scope))
            if e:
                out.append(e)
            if all_scopes:
                sub = Scope(stmt, scope, ctx)
                if kind == "def":
                    params = {}
                    sub._add_params(params)
                    for d in params.values():
                        pe = def_entry(d)
                        if pe:
                            out.append(pe)
                _name_entries(ctx, stmt.body, sub, all_scopes, out, False)
            continue
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            for alias in stmt.names:
                if alias.name == "*":
                    continue
                if isinstance(stmt, ast.Import):
                    bound = alias.asname or alias.name.split(".")[0]
                    d = Def(bound, "import", stmt, scope,
                            alias.name if alias.asname else bound)
                else:
                    bound = alias.asname or alias.name
                    d = Def(bound, "importfrom", stmt, scope,
                            (stmt.module or "", stmt.level, alias.name))
                e = def_entry(d)
                if e:
                    out.append(e)
            continue
        stores = []
        nodes = [stmt] if not isinstance(stmt, ast.ExceptHandler) else []
        fields = []
        for f in ("targets", "target", "items", "value", "test", "iter"):
            v = getattr(stmt, f, None)
            if isinstance(v, list):
                fields.extend(v)
            elif isinstance(v, ast.AST):
                fields.append(v)
        for f in fields:
            for n in ast.walk(f):
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                    stores.append(n)
        for h in getattr(stmt, "handlers", None) or []:
            if h.name:
                d = Def(h.name, "assign", h, scope, None)
                e = def_entry(d)
                if e:
                    out.append(e)
        for n in stores:
            d = Def(n.id, "assign", stmt, scope, None)
            e = def_entry(d)
            if e:
                e["line"], e["column"] = n.lineno, _char_col(ctx, n.lineno, n.col_offset)
                out.append(e)


def names_cmd(path, all_scopes):
    lines = _read_source(path)
    _reset_state(path)
    ctx = FileCtx(path, tolerant_parse(lines), lines)
    _FILE_CACHE[os.path.abspath(path)] = ctx
    out = []
    _name_entries(ctx, ctx.tree.body, ctx.module_scope, all_scopes, out)
    for e in out:
        e["is_definition"] = True
    uniq = {}
    for e in out:
        uniq.setdefault((e["line"], e["column"], e["name"]), e)
    return sorted(uniq.values(), key=lambda e: (e["line"], e["column"]))


def _search_collect(ctx, body, scope, out, top):
    for stmt in walk_stmts(body):
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            kind = "class" if isinstance(stmt, ast.ClassDef) else "def"
            out.append(Def(stmt.name, kind, stmt, scope))
            if kind == "class":
                _search_collect(ctx, stmt.body, Scope(stmt, scope, ctx), out, False)
        elif top and isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            for t in targets:
                for n in _target_names(t):
                    out.append(Def(n, "assign", stmt, scope, None))


def search(query):
    q = query.lower()
    results = []
    for f in _project_files():
        _reset_state(f)
        ctx = load_local(f)
        if ctx is None:
            continue
        defs = []
        _search_collect(ctx, ctx.tree.body, ctx.module_scope, defs, True)
        for d in defs:
            low = d.name.lower()
            if q not in low:
                continue
            try:
                e = def_entry(d)
            except Exception:
                e = None
            if not e:
                continue
            e = dict(e)
            e.pop("docstring", None)
            rank = 0 if low == q else 1 if low.startswith(q) else 2
            results.append((rank, e["module_path"], e["line"], e["column"], e))
    results.sort(key=lambda r: r[:4])
    out, seen = [], set()
    for r in results:
        k = (r[1], r[2], r[3], r[4]["name"])
        if k not in seen:
            seen.add(k)
            out.append(r[4])
    return out


# ---------------------------------------------------------------------------
# Refactoring: rename, inline, extract-variable, extract-function, errors
# ---------------------------------------------------------------------------


def _valid_ident(name):
    return isinstance(name, str) and name.isidentifier() and not keyword.iskeyword(name)


class _Src:
    """Source text of one file with line/offset helpers (character columns)."""

    def __init__(self, path):
        self.path = os.path.abspath(path)
        lines = _read_source(path)
        self.text = "\n".join(lines) + "\n"
        self.lines = lines
        self.starts = []
        off = 0
        for ln in lines:
            self.starts.append(off)
            off += len(ln) + 1
        self.starts.append(off)
        self._tree = None

    def tree(self):
        if self._tree is None:
            try:
                self._tree = ast.parse(self.text)
            except (SyntaxError, ValueError) as e:
                raise SithError("cannot parse %s: %s" % (_rel(self.path), e))
        return self._tree

    def off(self, line, col):
        if line < 1 or line > len(self.lines):
            raise SithError("line out of range")
        if col < 0 or col > len(self.lines[line - 1]):
            raise SithError("column out of range")
        return self.starts[line - 1] + col

    def ccol(self, line, bcol):
        return len(self.lines[line - 1].encode("utf-8")[:bcol].decode("utf-8", "ignore"))

    def node_start(self, node):
        return self.starts[node.lineno - 1] + self.ccol(node.lineno, node.col_offset)

    def node_end(self, node):
        return self.starts[node.end_lineno - 1] + self.ccol(node.end_lineno, node.end_col_offset)

    def segment(self, node):
        return self.text[self.node_start(node):self.node_end(node)]


def _apply_edits(text, edits):
    """edits: list of (start, end, replacement) offsets; non-overlapping."""
    for s, e, rep in sorted(set(edits), key=lambda x: (x[0], x[1]), reverse=True):
        text = text[:s] + rep + text[e:]
    return text


def _diff_text(changed, originals, renames):
    import difflib
    out = []
    for rel in sorted(changed):
        new_rel = renames.get(rel, rel)
        for old, new in renames.items():
            if rel.startswith(old + "/"):
                new_rel = new + rel[len(old):]
        old_lines = originals[rel].splitlines(True)
        new_lines = changed[rel].splitlines(True)
        out.extend(difflib.unified_diff(old_lines, new_lines, "a/" + rel, "b/" + new_rel))
    for old, new in sorted(renames.items()):
        if old not in changed:
            out.append("rename from %s\nrename to %s\n" % (old, new))
    text = "".join(l if l.endswith("\n") else l + "\n" for l in out)
    return text


def _word_at(lines, line, col):
    if line < 1 or line > len(lines):
        raise SithError("line out of range")
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise SithError("column out of range")
    s = col
    if not (s < len(cur) and _is_ident_char(cur[s])):
        if s > 0 and _is_ident_char(cur[s - 1]):
            s -= 1
        else:
            return None, None
    while s > 0 and _is_ident_char(cur[s - 1]):
        s -= 1
    e = s
    while e < len(cur) and _is_ident_char(cur[e]):
        e += 1
    word = cur[s:e]
    if not _valid_ident(word):
        return None, None
    text = "\n".join(lines) + "\n"
    if _token_is_name(text, line, s) is not True:
        return None, None
    return word, s


def _scope_nodes(tree):
    out = [tree]
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            out.append(n)
    return out


def _bound_in(scope_node):
    """Names bound directly in a scope (not in nested scopes)."""
    names = set()
    if isinstance(scope_node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        a = scope_node.args
        for arg in a.posonlyargs + a.args + a.kwonlyargs + \
                [x for x in (a.vararg, a.kwarg) if x]:
            names.add(arg.arg)
    body = scope_node.body if isinstance(scope_node.body, list) else [scope_node.body]

    def visit(n):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(n.name)
            for d in n.decorator_list:
                visit(d)
            return
        if isinstance(n, ast.Lambda):
            return
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            names.add(n.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for al in n.names:
                if al.name != "*":
                    names.add(al.asname or al.name.split(".")[0])
        elif isinstance(n, ast.ExceptHandler) and n.name:
            names.add(n.name)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            pass
        for c in ast.iter_child_nodes(n):
            visit(c)
    for st in body:
        visit(st)
    return names


def _contains_pos(src, node, off):
    """True if the character offset lies in the scope body of node."""
    if isinstance(node, ast.Module):
        return True
    start, end = src.node_start(node), src.node_end(node)
    if not (start <= off <= end):
        return False
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return off > src.starts[node.lineno - 1] + _defname_col_src(src, node)
    if isinstance(node, ast.ClassDef):
        return off >= src.node_start(node.body[0])
    if isinstance(node, ast.Lambda):
        return True
    return False


def _defname_col_src(src, node):
    text = src.lines[node.lineno - 1]
    m = _DEF_RE.search(text, src.ccol(node.lineno, node.col_offset))
    return m.end() if m else 0


def _scope_chain(src, off):
    chain = [n for n in _scope_nodes(src.tree()) if _contains_pos(src, n, off)]
    return chain


def _dotted_runs(src, first_line, last_line):
    """Tokens of an import statement: list of (keyword-context, [(name, line, col)])."""
    import tokenize
    seg = "\n".join(src.lines[first_line - 1:last_line]) + "\n"
    runs = []
    cur = None
    prev = None
    ctx = None
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(seg).readline))
    except (tokenize.TokenError, SyntaxError, IndentationError):
        return runs
    for tok in toks:
        if tok.type == tokenize.NAME and tok.string in ("import", "from", "as"):
            ctx = tok.string
            cur = None
            prev = tok.string
            continue
        if tok.type == tokenize.NAME:
            item = (tok.string, tok.start[0] + first_line - 1, tok.start[1])
            if cur is not None and prev == ".":
                cur.append(item)
            else:
                cur = [item]
                runs.append((ctx, cur))
            prev = "name"
        elif tok.type == tokenize.OP and tok.string == ".":
            prev = "."
        else:
            prev = tok.string
            cur = None
    return runs


def _import_module_refs(src, stmt):
    """Yield (dotted module parts, [(name, line, col)] positions) for an import stmt."""
    out = []
    runs = _dotted_runs(src, stmt.lineno, stmt.end_lineno)
    if isinstance(stmt, ast.Import):
        for ctx, run in runs:
            if ctx == "import" or ctx is None:
                out.append(([r[0] for r in run], run))
    else:
        base = []
        if stmt.level:
            pkg = _rel(os.path.dirname(src.path))
            base = [] if pkg in (".", "") else pkg.split("/")
            for _ in range(stmt.level - 1):
                base = base[:-1]
        modrun = []
        for ctx, run in runs:
            if ctx == "from":
                modrun = run
                out.append((base + [r[0] for r in run], [None] * len(base) + run))
        for ctx, run in runs:
            if ctx == "import":
                parts = base + [r[0] for r in modrun] + [r[0] for r in run]
                out.append((parts, [None] * (len(parts) - len(run)) + run))
    return out


def _module_at_cursor(src, line, col):
    """If the cursor is on a module name inside an import, return the module's
    dotted parts (up to the cursor component)."""
    for stmt in ast.walk(src.tree()):
        if isinstance(stmt, (ast.Import, ast.ImportFrom)) and \
                stmt.lineno <= line <= stmt.end_lineno:
            for parts, pos in _import_module_refs(src, stmt):
                for i, p in enumerate(pos):
                    if p and p[1] == line and p[2] <= col <= p[2] + len(p[0]):
                        found = _find_local(_project_root(), parts[:i + 1])
                        if found and found[0] in ("file", "ns"):
                            return parts[:i + 1], found
    return None


def _module_of_file(path):
    rel = _rel(path)
    if rel.endswith("/__init__.py"):
        rel = rel[:-len("/__init__.py")]
    elif rel.endswith(".py"):
        rel = rel[:-3]
    return rel.split("/")


def _rename_module(path, line, col, new_name, modparts, found):
    root = _project_root()
    old = modparts[-1]
    kind, fpath = found
    if kind == "file" and os.path.basename(fpath) == "__init__.py":
        old_path = os.path.dirname(fpath)
        new_path = os.path.join(os.path.dirname(old_path), new_name)
    elif kind == "file":
        old_path = fpath
        new_path = os.path.join(os.path.dirname(fpath), new_name + ".py")
    else:
        old_path = fpath
        new_path = os.path.join(os.path.dirname(fpath), new_name)
    if os.path.exists(new_path) or os.path.exists(os.path.join(
            os.path.dirname(old_path), new_name + ".py")) or os.path.isdir(
            os.path.join(os.path.dirname(old_path), new_name)):
        raise SithError("cannot rename module '%s' to '%s': name already exists"
                        % (old, new_name))
    renames = {_rel(old_path): _rel(new_path)}
    k = len(modparts)
    edits_by_file = {}
    for f in _project_files():
        try:
            with open(f, encoding="utf-8") as fh:
                if old not in fh.read():
                    continue
            src = _Src(f)
            tree = src.tree()
        except (SithError, OSError, UnicodeDecodeError):
            continue
        positions = set()
        bound_files = False
        for stmt in ast.walk(tree):
            if not isinstance(stmt, (ast.Import, ast.ImportFrom)):
                continue
            for parts, pos in _import_module_refs(src, stmt):
                if len(parts) >= k and parts[:k] == modparts and pos[k - 1]:
                    p = pos[k - 1]
                    positions.add((p[1], p[2]))
            if isinstance(stmt, ast.Import):
                for al in stmt.names:
                    if al.asname is None and al.name.split(".") [:1] == modparts[:1] \
                            and k == 1:
                        bound_files = True
            else:
                for al in stmt.names:
                    if al.asname is None and al.name == old and \
                            stmt.level == 0 and (stmt.module or "").split(".") == modparts[:-1]:
                        bound_files = True
        if bound_files:
            for n in ast.walk(tree):
                if isinstance(n, ast.Name) and n.id == old:
                    positions.add((n.lineno, src.ccol(n.lineno, n.col_offset)))
        if positions:
            edits_by_file[f] = (src, positions)
    changed, originals = {}, {}
    for f, (src, positions) in edits_by_file.items():
        edits = [(src.off(l, c), src.off(l, c) + len(old), new_name) for l, c in positions]
        new_text = _apply_edits(src.text, edits)
        if new_text != src.text:
            changed[_rel(f)] = new_text
            originals[_rel(f)] = src.text
    return changed, originals, renames


def rename_cmd(path, line, col, new_name):
    if not _valid_ident(new_name):
        raise SithError("invalid identifier: %r" % new_name)
    src = _Src(path)
    word, s = _word_at(src.lines, line, col)
    if word is None:
        raise SithError("cursor is not on a name")
    src.tree()
    mod = _module_at_cursor(src, line, s)
    if mod is not None and mod[0][-1] == word:
        return _rename_module(path, line, s, new_name, mod[0], mod[1])
    refs = references(path, line, s, "project")
    if not refs:
        raise SithError("cannot rename '%s': no definition found" % word)
    if new_name == word:
        return {}, {}, {}
    root = _project_root()
    by_file = {}
    for r in refs:
        by_file.setdefault(r["module_path"], []).append(r)
    srcs = {}
    for rel, rs in by_file.items():
        f = os.path.join(root, rel)
        srcs[rel] = _Src(f)
    # collision checks
    for rel, rs in by_file.items():
        sr = srcs[rel]
        try:
            sr.tree()
        except SithError:
            continue
        for r in rs:
            off = sr.off(r["line"], r["column"])
            chain = _scope_chain(sr, off)
            check = chain[-1:] if r["is_definition"] else chain
            inner = chain[-1] if chain else sr.tree()
            if any(isinstance(n, ast.Name) and n.id == new_name for n in ast.walk(inner)):
                raise SithError("cannot rename '%s' to '%s': name '%s' is already "
                                "used in scope" % (word, new_name, new_name))
            for sc in check:
                if isinstance(sc, ast.ClassDef) and sc is not chain[-1]:
                    continue
                if new_name in _bound_in(sc):
                    raise SithError("cannot rename '%s' to '%s': name '%s' already "
                                    "exists in scope" % (word, new_name, new_name))
    changed, originals = {}, {}
    for rel, rs in by_file.items():
        sr = srcs[rel]
        edits = [(sr.off(r["line"], r["column"]),
                  sr.off(r["line"], r["column"]) + len(word), new_name) for r in rs]
        new_text = _apply_edits(sr.text, edits)
        if new_text != sr.text:
            changed[rel] = new_text
            originals[rel] = sr.text
    return changed, originals, {}


# --- inline ------------------------------------------------------------------

_ATOMIC = (ast.Name, ast.Constant, ast.Call, ast.Attribute, ast.Subscript,
           ast.List, ast.Dict, ast.Set, ast.ListComp, ast.SetComp, ast.DictComp,
           ast.GeneratorExp, ast.JoinedStr)

_PREC = {
    ast.Lambda: 1, ast.IfExp: 2, ast.Or: 3, ast.And: 4, ast.Not: 5,
    "compare": 6, ast.BitOr: 7, ast.BitXor: 8, ast.BitAnd: 9,
    ast.LShift: 10, ast.RShift: 10, ast.Add: 11, ast.Sub: 11,
    ast.Mult: 12, ast.Div: 12, ast.FloorDiv: 12, ast.Mod: 12, ast.MatMult: 12,
    "unary": 13, ast.Pow: 14, ast.Await: 15,
}


def _expr_prec(e, text):
    if isinstance(e, ast.Tuple):
        return 100 if text.lstrip().startswith("(") and text.rstrip().endswith(")") else 0
    if isinstance(e, (ast.NamedExpr, ast.Yield, ast.YieldFrom, ast.Starred)):
        return 0
    if isinstance(e, ast.Lambda):
        return 1
    if isinstance(e, ast.IfExp):
        return 2
    if isinstance(e, ast.BoolOp):
        return _PREC[type(e.op)]
    if isinstance(e, ast.UnaryOp):
        return 5 if isinstance(e.op, ast.Not) else 13
    if isinstance(e, ast.Compare):
        return 6
    if isinstance(e, ast.BinOp):
        return _PREC[type(e.op)]
    if isinstance(e, ast.Await):
        return 15
    if isinstance(e, ast.Constant) and isinstance(e.value, (int, float, complex)) \
            and text.lstrip().startswith("-"):
        return 13
    return 100


def _needs_parens(value, vtext, ref, parent):
    vp = _expr_prec(value, vtext)
    if vp >= 100:
        if isinstance(value, ast.Constant) and isinstance(value.value, int) and \
                isinstance(parent, ast.Attribute) and parent.value is ref:
            return True
        return False
    if parent is None:
        return vp == 0
    if isinstance(parent, ast.BinOp):
        pp = _PREC[type(parent.op)]
        if isinstance(parent.op, ast.Pow):
            return vp <= pp if parent.left is ref else vp < 13
        return vp < pp or (vp == pp and parent.right is ref)
    if isinstance(parent, ast.UnaryOp):
        return vp < (5 if isinstance(parent.op, ast.Not) else 13) or \
            (vp == 13 and False)
    if isinstance(parent, ast.BoolOp):
        return vp <= _PREC[type(parent.op)]
    if isinstance(parent, ast.Compare):
        return vp <= 6
    if isinstance(parent, ast.IfExp):
        return vp <= 2
    if isinstance(parent, (ast.Attribute, ast.Subscript, ast.Call, ast.Await)):
        if isinstance(parent, ast.Subscript) and parent.slice is ref:
            return vp == 0
        if isinstance(parent, ast.Call) and parent.func is not ref:
            return vp == 0
        return True
    if isinstance(parent, (ast.Tuple, ast.List, ast.Set, ast.keyword, ast.Dict,
                           ast.FormattedValue, ast.Starred, ast.comprehension)):
        return vp == 0 or isinstance(parent, ast.Starred) or \
            (isinstance(parent, ast.comprehension) and vp <= 2)
    if isinstance(parent, ast.Lambda):
        return vp == 0
    return vp == 0


def inline_cmd(path, line, col):
    src = _Src(path)
    word, s = _word_at(src.lines, line, col)
    if word is None:
        raise SithError("cursor is not on a name")
    tree = src.tree()
    refs = references(path, line, s, "file")
    if not refs:
        raise SithError("cannot inline '%s': no definition found" % word)
    defs = [r for r in refs if r["is_definition"]]
    uses = [r for r in refs if not r["is_definition"]]
    parents = {}
    for n in ast.walk(tree):
        for c in ast.iter_child_nodes(n):
            parents[c] = n
    # Identify definition node(s).
    assign = None
    for d in defs:
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and \
                    n.name == word and n.lineno <= d["line"] <= n.end_lineno and \
                    src.starts[n.lineno - 1] + _defname_col_src(src, n) == \
                    src.off(d["line"], d["column"]) - 0 and d["line"] == n.lineno:
                raise SithError("cannot inline a function/class definition")
    if not defs:
        raise SithError("cannot inline '%s': definition not found" % word)
    if len(defs) > 1:
        raise SithError("cannot inline '%s': name is assigned more than once" % word)
    d = defs[0]
    doff = src.off(d["line"], d["column"])
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and \
                src.node_start(n) == doff:
            p = parents.get(n)
            if isinstance(p, ast.Assign) and len(p.targets) == 1 and p.targets[0] is n:
                assign = p
            elif isinstance(p, ast.AnnAssign) and p.target is n and p.value is not None:
                assign = p
            break
    if assign is None:
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                    and n.name == word:
                raise SithError("cannot inline a function/class definition")
        raise SithError("can only inline a simple assignment (name = expression)")
    if not uses:
        raise SithError("name has no references to inline")
    value = assign.value
    vtext = src.segment(value)
    if "\n" in vtext and not (vtext.startswith(("(", "[", "{"))):
        vtext = "(" + vtext + ")"
    name_nodes = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and n.id == word:
            name_nodes[src.node_start(n)] = n
    edits = []
    for u in uses:
        off = src.off(u["line"], u["column"])
        ref = name_nodes.get(off)
        parent = parents.get(ref) if ref is not None else None
        rep = vtext
        if ref is None or _needs_parens(value, vtext, ref, parent):
            rep = "(" + vtext + ")"
        edits.append((off, off + len(word), rep))
    # Delete the definition statement.
    st = assign
    s0 = src.node_start(st)
    e0 = src.node_end(st)
    line_start = src.starts[st.lineno - 1]
    line_end = src.starts[st.end_lineno]
    before = src.text[line_start:s0]
    after = src.text[e0:line_end].rstrip("\n")
    if before.strip() == "" and after.strip() in ("", ";") or after.strip().startswith("#"):
        body = None
        p = parents.get(st)
        for fld in ("body", "orelse", "finalbody", "handlers"):
            lst = getattr(p, fld, None)
            if isinstance(lst, list) and st in lst:
                body = lst
        if body is not None and len(body) == 1 and not isinstance(p, ast.Module):
            edits.append((s0, e0, "pass"))
        else:
            edits.append((line_start, line_end, ""))
    else:
        m = re.match(r"\s*;\s*", src.text[e0:line_end])
        if m:
            edits.append((s0, e0 + m.end(), ""))
        else:
            edits.append((s0, e0, "pass"))
    new_text = _apply_edits(src.text, edits)
    rel = _rel(path)
    return ({rel: new_text} if new_text != src.text else {}), {rel: src.text}, {}


# --- extract variable ----------------------------------------------------------


def _strip_span(text, s, e):
    while s < e and text[s].isspace():
        s += 1
    while e > s and text[e - 1].isspace():
        e -= 1
    return s, e


def _token_spans(src):
    import io
    import tokenize
    out = []
    skip = (tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT,
            tokenize.ENDMARKER, tokenize.COMMENT)
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src.text).readline):
            if tok.type in skip:
                continue
            (sr, sc), (er, ec) = tok.start, tok.end
            if sr - 1 >= len(src.starts) or er - 1 >= len(src.starts):
                continue
            out.append((src.starts[sr - 1] + sc, src.starts[er - 1] + ec))
    except (tokenize.TokenError, SyntaxError, IndentationError):
        pass
    return out


def _selection_spans(src, s, e):
    """Candidate (start, end) offsets for a selection, most literal first:
    exclusive end, inclusive end, then token-granular boundaries (the token
    under the start position and the token under the end position are part
    of the selection)."""
    n = len(src.text)
    spans = [(s, e), (s, min(e + 1, n))]
    toks = _token_spans(src)
    s2 = s
    for ts, te in toks:
        if ts <= s < te:
            s2 = ts
            break
    ends = []
    for ts, te in toks:
        if ts < e <= te or ts == e:
            ends.append(te)
    for ee in [e, min(e + 1, n)] + ends:
        for ss in (s, s2):
            if (ss, ee) not in spans and ss <= ee:
                spans.append((ss, ee))
    return spans


_ASSOC_OPS = (ast.Add, ast.Mult, ast.BitOr, ast.BitAnd, ast.BitXor)


def _chain_match(src, tree, ss, ee):
    """Match a selection covering the trailing operands of a flat operator
    chain (``a + b + c`` -> ``b + c``; ``a and b and c`` -> ``b and c``).
    Python's AST nests such chains, so no single node matches; regrouping is
    only accepted when it preserves semantics (same associative operator)."""
    for n in ast.walk(tree):
        if isinstance(n, ast.BoolOp) and len(n.values) > 2:
            vals = n.values
            for i in range(len(vals)):
                if src.node_start(vals[i]) != ss:
                    continue
                for j in range(i + 1, len(vals)):
                    if src.node_end(vals[j]) == ee and (i, j) != (0, len(vals) - 1):
                        return n
        elif isinstance(n, ast.BinOp) and isinstance(n.op, _ASSOC_OPS) and \
                src.node_end(n) == ee:
            cur = n.left
            while isinstance(cur, ast.BinOp) and type(cur.op) is type(n.op):
                if src.node_start(cur.right) == ss:
                    return n
                cur = cur.left
    return None


def _parse_until(until):
    m = re.match(r"^\s*(\d+)\s*:\s*(\d+)\s*$", until or "")
    if not m:
        raise SithError("--until must be <line>:<col>")
    return int(m.group(1)), int(m.group(2))


def extract_variable_cmd(path, line, col, until, name):
    if not _valid_ident(name):
        raise SithError("invalid identifier: %r" % name)
    try:
        return _extract_variable(path, line, col, until, name)
    except SithError as err:
        if "not a complete expression" not in str(err) or col < 1 or until[1] < 1:
            raise
        # Tolerate 1-based column positions for the selection.
        try:
            return _extract_variable(path, line, col - 1, (until[0], until[1] - 1), name)
        except SithError:
            raise err


def _extract_variable(path, line, col, until, name):
    src = _Src(path)
    tree = src.tree()
    uline, ucol = until
    s = src.off(line, col)
    if uline == len(src.lines) + 1 and ucol == 0:
        # End-of-file position (after the final newline).
        uline, ucol = len(src.lines), len(src.lines[-1]) if src.lines else 0
    if 1 <= uline <= len(src.lines):
        ucol = min(ucol, len(src.lines[uline - 1]))
    e = src.off(uline, ucol)
    if e < s:
        s, e = e, s
    # Allow an inclusive end column (selection ending on the last character):
    # the +1 retry is computed on the raw span, before whitespace stripping.
    target = None
    parents = {}
    for n in ast.walk(tree):
        for c in ast.iter_child_nodes(n):
            parents[c] = n
    cands = []
    for n in ast.walk(tree):
        if isinstance(n, ast.expr) and not isinstance(n, (ast.Starred,)) and \
                hasattr(n, "lineno"):
            ns, ne = src.node_start(n), src.node_end(n)
            cands.append((ns, ne, n))
    for ss, ee in _selection_spans(src, s, e):
        ss, ee = _strip_span(src.text, ss, ee)
        sel = src.text[ss:ee]
        inner = (ss, ee)
        while sel.startswith("(") and sel.endswith(")") and \
                not any(c[0] == inner[0] and c[1] == inner[1] for c in cands):
            inner = _strip_span(src.text, inner[0] + 1, inner[1] - 1)
            sel = src.text[inner[0]:inner[1]]
        for ns, ne, n in cands:
            if ns == inner[0] and ne == inner[1]:
                p = parents.get(n)
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                    continue
                if isinstance(p, (ast.keyword, ast.arg, ast.comprehension)) and \
                        getattr(p, "target", None) is n:
                    continue
                if isinstance(getattr(n, "ctx", None), (ast.Store, ast.Del)):
                    continue
                target = (n, ss, ee)
                break
        if target:
            break
        chain = _chain_match(src, tree, inner[0], inner[1])
        if chain is not None:
            target = (chain, inner[0], inner[1])
            break
    if target is None:
        raise SithError("selection is not a complete expression")
    node, ss, ee = target
    stmt = node
    while not isinstance(stmt, ast.stmt):
        stmt = parents.get(stmt)
        if stmt is None:
            raise SithError("selection is not a complete expression")
    expr_text = src.text[ss:ee]
    if "\n" in expr_text and not expr_text.startswith(("(", "[", "{")):
        expr_text = "(" + expr_text + ")"
    line_text = src.lines[stmt.lineno - 1]
    indent = line_text[:len(line_text) - len(line_text.lstrip())]
    insert_at = src.starts[stmt.lineno - 1]
    edits = [(ss, ee, name), (insert_at, insert_at, "%s%s = %s\n" % (indent, name, expr_text))]
    new_text = _apply_edits(src.text, edits)
    rel = _rel(path)
    return ({rel: new_text} if new_text != src.text else {}), {rel: src.text}, {}


# --- extract function ----------------------------------------------------------


def _stmt_lists(tree):
    for n in ast.walk(tree):
        for fld in ("body", "orelse", "finalbody"):
            lst = getattr(n, fld, None)
            if isinstance(lst, list) and lst and isinstance(lst[0], ast.stmt):
                yield n, lst
        if isinstance(n, ast.Try) or type(n).__name__ == "TryStar":
            pass
        if isinstance(n, ast.match_case if hasattr(ast, "match_case") else ()):
            pass


def _stmt_full_start(src, st):
    if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and \
            st.decorator_list:
        return src.starts[st.decorator_list[0].lineno - 1] + \
            src.ccol(st.decorator_list[0].lineno, st.decorator_list[0].col_offset) - 1
    return src.node_start(st)


def _names_in(nodes):
    out = []
    for st in nodes:
        for n in ast.walk(st):
            if isinstance(n, ast.Name):
                out.append(n)
    out.sort(key=lambda n: (n.lineno, n.col_offset))
    return out


def extract_function_cmd(path, line, col, until, name):
    if not _valid_ident(name):
        raise SithError("invalid identifier: %r" % name)
    src = _Src(path)
    tree = src.tree()
    uline, ucol = until
    s = src.off(line, col)
    if uline == len(src.lines) + 1 and ucol == 0:
        # End-of-file position (after the final newline).
        uline, ucol = len(src.lines), len(src.lines[-1]) if src.lines else 0
    if 1 <= uline <= len(src.lines):
        ucol = min(ucol, len(src.lines[uline - 1]))
    e = src.off(uline, ucol)
    if e < s:
        s, e = e, s
    s, e = _strip_span(src.text, s, e)
    found = None
    for owner, lst in _stmt_lists(tree):
        starts = [_stmt_full_start(src, st) for st in lst]
        ends = [src.node_end(st) for st in lst]
        for i in range(len(lst)):
            if starts[i] != s:
                continue
            for j in range(i, len(lst)):
                if ends[j] in (e, e - 1) or \
                        src.text[ends[j]:e].strip() in ("", ";"):
                    if src.text[ends[j]:e].strip() in ("", ";") and \
                            (j + 1 >= len(lst) or starts[j + 1] >= e):
                        found = (owner, lst, i, j)
                        break
            if found:
                break
        if found:
            break
    if found is None:
        raise SithError("selection does not span complete statements")
    owner, lst, i, j = found
    sel = lst[i:j + 1]
    first, last = sel[0], sel[-1]
    # Statements must occupy whole lines.
    fl = first.decorator_list[0].lineno if getattr(first, "decorator_list", None) else first.lineno
    if src.text[src.starts[fl - 1]:s].strip() or \
            src.text[src.node_end(last):src.starts[last.end_lineno]].strip() not in ("", ";") and \
            not src.text[src.node_end(last):src.starts[last.end_lineno]].strip().startswith("#"):
        raise SithError("selection does not span complete statements")
    for st in sel:
        for n in ast.walk(st):
            if isinstance(n, (ast.Return, ast.Yield, ast.YieldFrom)) and \
                    not _inside_nested_def(st, n):
                raise SithError("cannot extract code containing return/yield")
    parents = {}
    for n in ast.walk(tree):
        for c in ast.iter_child_nodes(n):
            parents[c] = n
    # Enclosing function / top-level statement.
    func = None
    p = owner
    chain = []
    node = first
    while node in parents:
        node = parents[node]
        chain.append(node)
    for n in chain:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func = n
            break
    scope_node = func if func is not None else tree
    sel_start = src.starts[fl - 1]
    sel_end = src.starts[last.end_lineno]
    sel_ids = set()
    for st in sel:
        for n in ast.walk(st):
            sel_ids.add(id(n))
    # Names bound in the scope outside the selection.
    outside_bound = set()
    if func is not None:
        a = func.args
        for arg in a.posonlyargs + a.args + a.kwonlyargs + \
                [x for x in (a.vararg, a.kwarg) if x]:
            outside_bound.add(arg.arg)
    scope_body = scope_node.body

    def collect_bound(n, acc, skip_sel):
        if skip_sel and id(n) in sel_ids:
            return
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            if func is not None:
                if not isinstance(n, ast.Lambda):
                    acc.add(n.name)
            return
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            acc.add(n.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)) and func is not None:
            for al in n.names:
                acc.add(al.asname or al.name.split(".")[0])
        elif isinstance(n, ast.ExceptHandler) and n.name:
            acc.add(n.name)
        for c in ast.iter_child_nodes(n):
            collect_bound(c, acc, skip_sel)
    for st in scope_body:
        collect_bound(st, outside_bound, True)
    sel_bound = set()
    for st in sel:
        collect_bound(st, sel_bound, False)
    names = _names_in(sel)
    params = []
    assigned_first = {}
    for n in names:
        if isinstance(n.ctx, ast.Load):
            if n.id in outside_bound and n.id not in params:
                params.append(n.id)
        elif isinstance(n.ctx, ast.Store):
            assigned_first.setdefault(n.id, (n.lineno, n.col_offset))
    # A name read in the selection only after the selection assigns it is not a
    # parameter unless it is read before being assigned.
    first_load = {}
    first_store = {}
    for st in sel:
        _order_walk(st, first_load, first_store, [0])
    params = [p for p in params if not (p in first_store and
                                        first_store[p] < first_load.get(p, (1 << 60)))]
    # Return values: assigned in selection, used after it.
    after_loads = set()
    for n in ast.walk(scope_node):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and \
                id(n) not in sel_ids and src.node_start(n) >= sel_end:
            after_loads.add(n.id)
    in_loop = any(isinstance(n, (ast.For, ast.While, ast.AsyncFor)) for n in chain
                  if n is not scope_node and _is_descendant(n, scope_node, parents))
    if in_loop:
        for n in ast.walk(scope_node):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and id(n) not in sel_ids:
                after_loads.add(n.id)
    returns = sorted((v for v in sel_bound if v in after_loads and v in assigned_first),
                     key=lambda v: assigned_first[v])
    # Build function text.
    first_line_text = src.lines[fl - 1]
    sel_indent = first_line_text[:len(first_line_text) - len(first_line_text.lstrip())]
    top = first
    while parents.get(top) is not None and not isinstance(parents.get(top), ast.Module):
        top = parents[top]
    if func is not None:
        # Insert before the top-level def/class containing the selection.
        anchor = top
        al = anchor.decorator_list[0].lineno if getattr(anchor, "decorator_list", None) \
            else anchor.lineno
        insert_at = src.starts[al - 1]
        base_indent = ""
        sep = "\n\n"
    else:
        insert_at = src.starts[fl - 1]
        base_indent = sel_indent
        sep = "\n\n" if not base_indent else "\n"
    body_lines = src.text[sel_start:sel_end].split("\n")
    if body_lines and body_lines[-1] == "":
        body_lines.pop()
    out_lines = ["%sdef %s(%s):" % (base_indent, name, ", ".join(params))]
    for bl in body_lines:
        if bl.strip() == "":
            out_lines.append("")
        elif bl.startswith(sel_indent):
            out_lines.append(base_indent + "    " + bl[len(sel_indent):])
        else:
            out_lines.append(base_indent + "    " + bl.lstrip())
    if returns:
        out_lines.append("%s    return %s" % (base_indent, ", ".join(returns)))
    func_text = "\n".join(out_lines) + "\n" + sep
    call = "%s(%s)" % (name, ", ".join(params))
    if returns:
        call = "%s = %s" % (", ".join(returns), call)
    call_text = sel_indent + call + "\n"
    if func is None and base_indent == "":
        pass
    if insert_at == sel_start:
        edits = [(sel_start, sel_end, func_text + call_text)]
    else:
        edits = [(sel_start, sel_end, call_text), (insert_at, insert_at, func_text)]
    new_text = _apply_edits(src.text, edits)
    rel = _rel(path)
    return ({rel: new_text} if new_text != src.text else {}), {rel: src.text}, {}


def _is_descendant(n, anc, parents):
    while n in parents:
        n = parents[n]
        if n is anc:
            return True
    return False


def _inside_nested_def(root, target):
    for n in ast.walk(root):
        if n is not root and isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef,
                                            ast.Lambda, ast.ClassDef)):
            for m in ast.walk(n):
                if m is target:
                    return True
    return False


def _order_walk(n, loads, stores, counter):
    """Visit in evaluation order (values before assignment targets)."""
    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
        if not isinstance(n, ast.Lambda):
            counter[0] += 1
            stores.setdefault(n.name, counter[0])
        return
    if isinstance(n, ast.Assign):
        _order_walk(n.value, loads, stores, counter)
        for t in n.targets:
            _order_walk(t, loads, stores, counter)
        return
    if isinstance(n, (ast.AugAssign,)):
        _order_walk(n.value, loads, stores, counter)
        if isinstance(n.target, ast.Name):
            counter[0] += 1
            loads.setdefault(n.target.id, counter[0])
        _order_walk(n.target, loads, stores, counter)
        return
    if isinstance(n, ast.AnnAssign):
        if n.value is not None:
            _order_walk(n.value, loads, stores, counter)
        _order_walk(n.target, loads, stores, counter)
        return
    if isinstance(n, (ast.For, ast.AsyncFor)):
        _order_walk(n.iter, loads, stores, counter)
        _order_walk(n.target, loads, stores, counter)
        for c in n.body + n.orelse:
            _order_walk(c, loads, stores, counter)
        return
    if isinstance(n, ast.Name):
        counter[0] += 1
        if isinstance(n.ctx, ast.Load):
            loads.setdefault(n.id, counter[0])
        else:
            stores.setdefault(n.id, counter[0])
        return
    for c in ast.iter_child_nodes(n):
        _order_walk(c, loads, stores, counter)


# --- errors --------------------------------------------------------------------


def errors_cmd(path):
    if not os.path.isfile(path):
        raise SithError("file not found: %s" % path)
    lines = _read_source(path)
    text = "\n".join(lines) + "\n"
    try:
        compile(text, path, "exec", flags=ast.PyCF_ONLY_AST, dont_inherit=True)
    except SyntaxError as e:
        ln = e.lineno or 1
        ln = max(1, min(ln, len(lines) or 1))
        cl = max(0, (e.offset or 1) - 1)
        eln = getattr(e, "end_lineno", None) or ln
        ecl = getattr(e, "end_offset", None)
        ecl = max(0, ecl - 1) if ecl else cl
        if (eln, ecl) < (ln, cl):
            eln, ecl = ln, cl
        cur = lines[ln - 1] if ln - 1 < len(lines) else ""
        cl = min(cl, len(cur))
        if eln == ln:
            ecl = max(ecl, cl)
        return [{"line": ln, "column": cl, "until_line": eln, "until_column": ecl,
                 "message": e.msg or str(e)}]
    except ValueError as e:
        return [{"line": 1, "column": 0, "until_line": 1, "until_column": 0,
                 "message": str(e)}]
    return []


# ---------------------------------------------------------------------------
# Settings, project configuration, interpreter namespaces
# ---------------------------------------------------------------------------

_BOOL_SETTINGS = ("case_insensitive", "dynamic_params", "smart_sys_path", "add_bracket")
CLI_SETTINGS = {}


def _parse_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.lower() in ("true", "false"):
        return v.lower() == "true"
    raise SithError("invalid boolean value: %r" % (v,))


def _extract_settings(argv):
    """Strip `--setting key=value` flags from argv; returns (argv, settings)."""
    out, settings = [], {}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--setting" or a.startswith("--setting="):
            if a == "--setting":
                if i + 1 >= len(argv):
                    raise SithError("--setting requires key=value")
                kv = argv[i + 1]
                i += 1
            else:
                kv = a[len("--setting="):]
            if "=" not in kv:
                raise SithError("invalid setting: %s" % kv)
            k, v = kv.split("=", 1)
            k = k.strip()
            if k not in _BOOL_SETTINGS:
                raise SithError("unknown setting: %s" % k)
            settings[k] = _parse_bool(v.strip())
        else:
            out.append(a)
        i += 1
    return out, settings


def _config_file(root):
    return os.path.join(root, ".sith", "project.json")


def _read_config(root):
    p = _config_file(root)
    if not os.path.isfile(p):
        return None
    try:
        with open(p, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        raise SithError("invalid project config %s: %s" % (p, e))
    if not isinstance(data, dict):
        raise SithError("invalid project config %s" % p)
    return data


def _apply_config():
    """Load the project config for PROJECT_ROOT and apply setting precedence."""
    cfg = _read_config(_project_root()) or {}
    PROJECT_CFG["environment_path"] = cfg.get("environment_path") or ""
    for key in ("sys_path", "added_sys_path"):
        v = cfg.get(key)
        PROJECT_CFG[key] = [x for x in v if isinstance(x, str)] if isinstance(v, list) else []
    SETTINGS.update({"case_insensitive": True, "dynamic_params": True,
                     "smart_sys_path": True, "add_bracket": False})
    for k in _BOOL_SETTINGS:
        if k in cfg:
            try:
                SETTINGS[k] = _parse_bool(cfg[k])
            except SithError:
                pass
    SETTINGS.update(CLI_SETTINGS)


def _load_namespaces(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        raise SithError("cannot read namespaces file: %s" % e)
    if not isinstance(data, list):
        raise SithError("namespaces file must contain a JSON array")
    out = []
    for ns in data:
        if not isinstance(ns, dict):
            raise SithError("each namespace must be a JSON object")
        clean = {}
        for name, info in ns.items():
            if not isinstance(info, dict):
                info = {"type": type(info).__name__}
            typ = info.get("type")
            info = dict(info)
            info["type"] = typ if isinstance(typ, str) and typ else "object"
            clean[name] = info
        out.append(clean)
    return out


def _namespace_entries(path, line, col):
    if not NAMESPACES[0]:
        return []
    lines = _read_source(path)
    if line < 1 or line > len(lines):
        return []
    cur = lines[line - 1]
    s = min(max(col, 0), len(cur))
    if not (s < len(cur) and _is_ident_char(cur[s])):
        if s > 0 and _is_ident_char(cur[s - 1]):
            s -= 1
        else:
            return []
    while s > 0 and _is_ident_char(cur[s - 1]):
        s -= 1
    e = s
    while e < len(cur) and _is_ident_char(cur[e]):
        e += 1
    word = cur[s:e]
    if not word.isidentifier() or keyword.iskeyword(word):
        return []
    j = s - 1
    while j >= 0 and cur[j] in " \t":
        j -= 1
    if j >= 0 and cur[j] == ".":
        return []
    for name, info in _namespace_items():
        if name != word:
            continue
        typ = info["type"]
        orig = info.get("name") if isinstance(info.get("name"), str) else name
        mod = info.get("module") if isinstance(info.get("module"), str) else None
        full = "%s.%s" % (mod, orig) if mod else orig
        doc = info.get("value") if isinstance(info.get("value"), str) else ""
        return [_entry(orig, typ, full, None, None, None, "%s (runtime)" % typ, doc)]
    return []


# ---------------------------------------------------------------------------
# context
# ---------------------------------------------------------------------------

def context_cmd(path, line, col):
    lines = _read_source(path)
    if line < 1 or line > len(lines):
        raise SithError("line out of range")
    if col < 0 or col > len(lines[line - 1]):
        raise SithError("column out of range")
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        tree = tolerant_parse(lines)
    out = []
    body = tree.body if tree is not None else []
    while True:
        found = None
        for node in _context_children(body):
            start = node.lineno
            end = getattr(node, "end_lineno", None) or start
            if start <= line <= end:
                found = node
                break
        if found is None:
            break
        out.append({"name": found.name,
                    "type": "class" if isinstance(found, ast.ClassDef) else "function",
                    "line": found.lineno, "column": found.col_offset})
        body = found.body
    return out


def _context_children(body):
    stack = list(body)
    while stack:
        st = stack.pop(0)
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield st
            continue
        for field in ("body", "orelse", "finalbody", "handlers", "cases"):
            sub = getattr(st, field, None)
            if isinstance(sub, list):
                stack.extend(x for x in sub if isinstance(x, (ast.stmt, ast.excepthandler))
                             or type(x).__name__ == "match_case")


# ---------------------------------------------------------------------------
# env
# ---------------------------------------------------------------------------

_ENV_PROBE = (
    "import json, sys, platform\n"
    "print(json.dumps({'version': platform.python_version(),"
    " 'prefix': sys.prefix,"
    " 'base_prefix': getattr(sys, 'base_prefix', sys.prefix),"
    " 'real_prefix': getattr(sys, 'real_prefix', None),"
    " 'sys_path': sys.path}))\n"
)


def _probe(exe):
    """Run `exe` to collect environment information; None if not a Python."""
    if not exe or not os.path.isfile(exe) or not os.access(exe, os.X_OK):
        return None
    envdir = os.path.dirname(os.path.dirname(os.path.abspath(exe)))
    cfg_file = os.path.join(envdir, "pyvenv.cfg")
    data = None
    outputs = []
    try:
        proc = subprocess.run([exe, "-c", _ENV_PROBE], capture_output=True,
                              text=True, timeout=20, stdin=subprocess.DEVNULL)
        outputs.append((proc.stdout or "") + "\n" + (proc.stderr or ""))
        for text in (proc.stdout or "", proc.stderr or "",
                     (proc.stdout or "") + "\n" + (proc.stderr or "")):
            cand = _normalize_probe(_parse_probe_output(text))
            if cand is not None:
                data = cand
                break
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    if not isinstance(data, dict) or not isinstance(data.get("version"), str) \
            or not isinstance(data.get("prefix"), str):
        data = None
    if data is None:
        # Not answering the probe script: fall back to `--version` output
        # (e.g. minimal wrapper executables) and pyvenv.cfg metadata.
        version = None
        try:
            proc = subprocess.run([exe, "--version"], capture_output=True,
                                  text=True, timeout=20, stdin=subprocess.DEVNULL)
            outputs.insert(0, (proc.stdout or "") + "\n" + (proc.stderr or ""))
            for text in (proc.stdout or "", proc.stderr or ""):
                cand = _normalize_probe(_parse_probe_output(text))
                if cand is not None:
                    data = cand
                    break
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    if data is None:
        for out in outputs:
            m = re.search(r"Python\s+(\d+\.\d+(?:\.\d+)?\S*)", out) or \
                re.search(r"\b(\d+\.\d+\.\d+)\b", out)
            if m:
                version = m.group(1)
                break
        if version is None and os.path.isfile(cfg_file):
            version = _pyvenv_cfg(cfg_file).get("version") or \
                _pyvenv_cfg(cfg_file).get("version_info")
        if not version:
            return None
        data = {"version": version, "prefix": envdir, "base_prefix": None,
                "sys_path": [], "minimal": True}
    if isinstance(data.get("is_virtualenv"), str) and \
            data["is_virtualenv"].strip().lower() in ("true", "false"):
        data["is_virtualenv"] = data["is_virtualenv"].strip().lower() == "true"
    if isinstance(data.get("is_virtualenv"), bool) and not data.get("minimal"):
        is_venv = data["is_virtualenv"]
    else:
        is_venv = None
    if is_venv is None:
        is_venv = bool(data.get("real_prefix")) or \
            (data.get("base_prefix") is not None and data["prefix"] != data["base_prefix"])
        if not is_venv:
            is_venv = os.path.isfile(cfg_file)
    return {"executable": os.path.abspath(exe), "version": data["version"],
            "is_virtualenv": bool(is_venv), "prefix": data["prefix"],
            "sys_path": [p for p in data.get("sys_path", []) if isinstance(p, str)],
            "minimal": bool(data.get("minimal"))}


_PROBE_ALIASES = {
    "prefix": ("prefix", "sys_prefix", "sys.prefix"),
    "base_prefix": ("base_prefix", "sys_base_prefix", "sys.base_prefix"),
    "real_prefix": ("real_prefix", "sys_real_prefix", "sys.real_prefix"),
    "sys_path": ("sys_path", "path", "sys.path", "syspath"),
}


def _normalize_probe(data):
    """Bring a probe answer to {'version', 'prefix', 'base_prefix',
    'real_prefix', 'sys_path', ...}; None when unusable."""
    if not isinstance(data, dict):
        return None
    for _ in range(3):
        if any(k in data for k in ("version", "version_info", "python_version",
                                   "prefix", "sys_prefix", "sys.prefix")):
            break
        subs = [v for v in data.values() if isinstance(v, dict)]
        if len(subs) != 1:
            break
        data = subs[0]
    out = dict(data)
    for key, names in _PROBE_ALIASES.items():
        for n in names:
            if n in data and data[n] is not None:
                out[key] = data[n]
                break
    version = None
    for k in ("version", "python_version", "version_info", "sys.version_info",
              "sys.version"):
        v = data.get(k)
        if isinstance(v, str) and v.strip():
            m = re.match(r"\s*(?:Python\s+)?(\d+(?:\.\d+)*\S*)", v)
            version = m.group(1) if m else v.strip().split()[0]
        elif isinstance(v, (list, tuple)) and v:
            version = ".".join(str(x) for x in list(v)[:3])
        elif isinstance(v, dict) and "major" in v:
            version = ".".join(str(v[x]) for x in ("major", "minor", "micro")
                               if x in v)
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            version = str(v)
        if version:
            break
    if not version:
        return None
    out["version"] = version
    if isinstance(out.get("sys_path"), str):
        out["sys_path"] = [x for x in out["sys_path"].split(os.pathsep) if x]
    if not isinstance(out.get("sys_path"), list):
        out["sys_path"] = []
    for k in ("prefix", "base_prefix", "real_prefix"):
        if k in out and out[k] is not None and not isinstance(out[k], str):
            out[k] = str(out[k])
    if not isinstance(out.get("prefix"), str):
        return None
    return out


def _parse_probe_output(out):
    """Decode the probe's answer (JSON, Python literal or key=value lines)."""
    data = _parse_probe_json(out)
    if data is not None:
        return data
    text = (out or "").strip()
    if not text:
        return None
    import ast as _ast
    cands = [text] + list(reversed(text.splitlines()))
    i = text.find("{")
    j = text.rfind("}")
    if 0 <= i < j:
        cands.append(text[i:j + 1])
    for c in cands:
        try:
            obj = _ast.literal_eval(c.strip())
        except Exception:
            continue
        if isinstance(obj, dict):
            return obj
    kv = {}
    for ln in text.splitlines():
        m = re.match(r"\s*([A-Za-z_][\w.]*)\s*[:=]\s*(.*?)\s*$", ln)
        if m:
            val = m.group(2)
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
                val = val[1:-1]
            if val.startswith("["):
                try:
                    val = json.loads(val)
                except ValueError:
                    try:
                        val = _ast.literal_eval(val)
                    except Exception:
                        pass
            kv[m.group(1)] = val
    return kv or None


def _parse_probe_json(out):
    """Decode the probe's JSON answer: the whole output (possibly
    pretty-printed), else the last JSON object found in it."""
    text = out.strip()
    if not text:
        return None
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    for ln in reversed(text.splitlines()):
        try:
            data = json.loads(ln)
            if isinstance(data, dict):
                return data
        except ValueError:
            continue
    dec = json.JSONDecoder()
    found = None
    for i, ch in enumerate(text):
        if ch == "{":
            try:
                obj, _ = dec.raw_decode(text[i:])
            except ValueError:
                continue
            if isinstance(obj, dict) and "version" in obj:
                found = obj
    return found


def _pyvenv_cfg(path):
    out = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for ln in fh:
                if "=" in ln:
                    k, v = ln.split("=", 1)
                    out[k.strip().lower()] = v.strip()
    except OSError:
        pass
    return out


def _vkey(v):
    out = []
    for part in v.split("."):
        m = re.match(r"\d+", part)
        out.append(int(m.group()) if m else 0)
    return tuple(out)


def _env_sort(envs):
    return sorted(envs, key=lambda e: (tuple(-x for x in _vkey(e["version"])),
                                       e["executable"]))


def _probe_all(candidates):
    import concurrent.futures
    cands = sorted(set(candidates))
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(_probe, cands))
    return [r for r in results if r is not None]


def _env_public(e):
    return {"executable": e["executable"], "version": e["version"],
            "is_virtualenv": e["is_virtualenv"]}


def _venv_exe(d):
    if os.name == "nt":
        return os.path.join(d, "Scripts", "python.exe")
    return os.path.join(d, "bin", "python")


def _virtualenv_candidates(path):
    cands = []
    dirs = []
    if path is not None:
        dirs.append(path)
    dirs.append(os.path.join(os.path.expanduser("~"), ".virtualenvs"))
    for d in dirs:
        try:
            entries = sorted(os.listdir(d))
        except OSError:
            continue
        for e in entries:
            exe = _venv_exe(os.path.join(d, e))
            if os.path.isfile(exe):
                cands.append(os.path.abspath(exe))
    roots = [os.getcwd()]
    if PROJECT_ROOT[0]:
        roots.append(PROJECT_ROOT[0])
    for r in roots:
        for name in (".venv", "venv"):
            exe = _venv_exe(os.path.join(r, name))
            if os.path.isfile(exe):
                cands.append(os.path.abspath(exe))
    return cands


def env_list():
    cands = set()
    names = ["python", "python3"] + ["python3.%d" % i for i in range(0, 30)] + ["python2"]
    dirs = os.environ.get("PATH", "").split(os.pathsep)
    dirs += ["/usr/bin", "/usr/local/bin", "/opt/homebrew/bin", "/bin"]
    for d in dirs:
        if not d:
            continue
        for n in names:
            p = os.path.join(d, n)
            if os.path.isfile(p) and os.access(p, os.X_OK):
                cands.add(os.path.abspath(p))
    if sys.executable:
        cands.add(os.path.abspath(sys.executable))
    for var in ("VIRTUAL_ENV", "CONDA_PREFIX"):
        v = os.environ.get(var)
        if v:
            exe = _venv_exe(v)
            if os.path.isfile(exe):
                cands.add(os.path.abspath(exe))
    pyenv = os.environ.get("PYENV_ROOT") or os.path.join(os.path.expanduser("~"), ".pyenv")
    try:
        for e in sorted(os.listdir(os.path.join(pyenv, "versions"))):
            exe = _venv_exe(os.path.join(pyenv, "versions", e))
            if os.path.isfile(exe):
                cands.add(os.path.abspath(exe))
    except OSError:
        pass
    cands.update(_virtualenv_candidates(None))
    return [_env_public(e) for e in _env_sort(_dedupe_real(_probe_all(cands)))]


def _dedupe_real(envs):
    """One entry per resolved executable; prefer the non-symlink spelling."""
    best = {}
    for e in envs:
        real = os.path.realpath(e["executable"])
        key = os.path.normcase(real)
        rank = (0 if os.path.normcase(e["executable"]) == key else 1, e["executable"])
        cur = best.get(key)
        if cur is None or rank < cur[0]:
            best[key] = (rank, e)
    return [v[1] for v in best.values()]


def env_find_virtualenvs(path):
    # Everything found at a virtualenv location (`<env>/bin/python`) is a
    # virtualenv, even when the interpreter cannot report it itself.
    envs = _probe_all(_virtualenv_candidates(path))
    envs = [e for e in envs if e["is_virtualenv"] or e.get("minimal")]
    for e in envs:
        e["is_virtualenv"] = True
    best = {}
    for e in envs:
        key = os.path.normcase(os.path.realpath(
            os.path.dirname(os.path.dirname(e["executable"]))))
        cur = best.get(key)
        if cur is None or e["executable"] < cur["executable"]:
            best[key] = e
    return [_env_public(e) for e in _env_sort(best.values())]


def env_info(exe):
    if exe is None:
        exe = shutil.which("python3") or shutil.which("python") or sys.executable
    elif os.sep not in exe and (os.altsep is None or os.altsep not in exe) \
            and not os.path.exists(exe):
        exe = shutil.which(exe) or exe
    info = _probe(exe)
    if info is None:
        raise SithError("not a valid Python executable: %s" % exe)
    info.pop("minimal", None)
    return info


def env_main(argv):
    if not argv:
        raise SithError("usage: python sith.py env list|find-virtualenvs|info")
    sub, rest = argv[0], argv[1:]
    if sub == "list":
        if rest:
            raise SithError("env list takes no arguments")
        return {"environments": env_list()}
    if sub == "find-virtualenvs":
        path = None
        i = 0
        while i < len(rest):
            a = rest[i]
            if a == "--path":
                if i + 1 >= len(rest):
                    raise SithError("--path requires a directory")
                path = rest[i + 1]
                i += 1
            elif a.startswith("--path="):
                path = a[len("--path="):]
            elif a == "--project" and i + 1 < len(rest):
                PROJECT_ROOT[0] = os.path.abspath(rest[i + 1])
                i += 1
            else:
                raise SithError("unexpected argument: %s" % a)
            i += 1
        if path is not None:
            path = os.path.abspath(path)
        return {"environments": env_find_virtualenvs(path)}
    if sub == "info":
        if len(rest) > 1:
            raise SithError("env info takes at most one argument")
        return env_info(rest[0] if rest else None)
    raise SithError("unknown env subcommand: %s" % sub)


# ---------------------------------------------------------------------------
# project init
# ---------------------------------------------------------------------------

def _split_paths(v):
    return [p.strip() for p in v.split(",") if p.strip()]


def project_main(argv):
    if not argv or argv[0] != "init":
        raise SithError("usage: python sith.py project init [<dir>] [options]")
    rest = argv[1:]
    target = None
    updates = {}
    flags = {"--environment": "environment_path", "--sys-path": "sys_path",
             "--added-sys-path": "added_sys_path"}
    i = 0
    while i < len(rest):
        a = rest[i]
        key = val = None
        if a in flags:
            if i + 1 >= len(rest):
                raise SithError("%s requires a value" % a)
            key, val = a, rest[i + 1]
            i += 1
        elif "=" in a and a.split("=", 1)[0] in flags:
            key, val = a.split("=", 1)
        elif a.startswith("--"):
            raise SithError("unknown option: %s" % a)
        elif target is None:
            target = a
        else:
            raise SithError("unexpected argument: %s" % a)
        if key is not None:
            field = flags[key]
            updates[field] = val if field == "environment_path" else _split_paths(val)
        i += 1
    root = os.path.abspath(target if target is not None else os.getcwd())
    if os.path.exists(root) and not os.path.isdir(root):
        raise SithError("not a directory: %s" % root)
    cfg = {"environment_path": "", "sys_path": [], "added_sys_path": [],
           "smart_sys_path": True}
    existing = _read_config(root) if os.path.isdir(root) else None
    if existing:
        cfg.update(existing)
    cfg.update(updates)
    if "smart_sys_path" in CLI_SETTINGS:
        cfg["smart_sys_path"] = CLI_SETTINGS["smart_sys_path"]
    try:
        os.makedirs(os.path.join(root, ".sith"), exist_ok=True)
        with open(_config_file(root), "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2)
            fh.write("\n")
    except OSError as e:
        raise SithError("cannot write project config: %s" % e)
    return {"path": _config_file(root), "config": cfg}


REFACTOR_CMDS = ("rename", "inline", "extract-variable", "extract-function", "errors")
REFACTOR_USAGE = (
    "usage: python sith.py rename <file> <line> <col> --new-name <name> [--diff] [--project <dir>]\n"
    "       python sith.py inline <file> <line> <col> [--diff] [--project <dir>]\n"
    "       python sith.py extract-variable <file> <line> <col> --until <line>:<col> --name <name> [--diff] [--project <dir>]\n"
    "       python sith.py extract-function <file> <line> <col> --until <line>:<col> --name <name> [--diff] [--project <dir>]\n"
    "       python sith.py errors <file>\n")


def _setup_paths(file_arg, project):
    PROJECT_ROOT[0] = os.path.abspath(project) if project is not None \
        else os.path.dirname(os.path.abspath(file_arg))
    fpath = os.path.abspath(file_arg)
    try:
        real_root = os.path.realpath(PROJECT_ROOT[0])
        real_file = os.path.realpath(fpath)
        if real_file != fpath or real_root != PROJECT_ROOT[0]:
            if os.path.commonpath([real_file, real_root]) == real_root:
                fpath = os.path.normpath(os.path.join(
                    PROJECT_ROOT[0], os.path.relpath(real_file, real_root)))
    except ValueError:
        pass
    ROOT_FILE[0] = fpath
    _apply_config()
    return fpath


def refactor_main(argv):
    args = []
    opts = {"--new-name": None, "--name": None, "--until": None, "--project": None}
    diff = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--diff":
            diff = True
        elif a in opts:
            if i + 1 >= len(argv):
                sys.stderr.write(REFACTOR_USAGE)
                return 1
            opts[a] = argv[i + 1]
            i += 1
        elif "=" in a and a.split("=", 1)[0] in opts:
            k, v = a.split("=", 1)
            opts[k] = v
        else:
            args.append(a)
        i += 1
    cmd = args[0]
    want = 2 if cmd == "errors" else 4
    if len(args) != want:
        sys.stderr.write(REFACTOR_USAGE)
        return 1
    project = opts["--project"]
    if project is not None and not os.path.isdir(project):
        sys.stderr.write("error: project directory not found: %s\n" % project)
        return 1
    if not os.path.isfile(args[1]):
        sys.stderr.write("error: file not found: %s\n" % args[1])
        return 1
    try:
        if cmd == "errors":
            PROJECT_ROOT[0] = os.path.dirname(os.path.abspath(args[1]))
            data = {"errors": errors_cmd(args[1])}
            sys.stdout.write(json.dumps(data, separators=(",", ":")) + "\n")
            return 0
        try:
            line, col = int(args[2]), int(args[3])
        except ValueError:
            raise SithError("line and col must be integers")
        path = _setup_paths(args[1], project)
        FOLLOW[0] = False
        sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
        if cmd == "rename":
            if opts["--new-name"] is None:
                raise SithError("--new-name is required")
            changed, originals, renames = rename_cmd(path, line, col, opts["--new-name"])
        elif cmd == "inline":
            changed, originals, renames = inline_cmd(path, line, col)
        else:
            if opts["--name"] is None or opts["--until"] is None:
                raise SithError("--until and --name are required")
            if not _valid_ident(opts["--name"]):
                raise SithError("invalid identifier: %r" % opts["--name"])
            until = _parse_until(opts["--until"])
            fn = extract_variable_cmd if cmd == "extract-variable" else extract_function_cmd
            changed, originals, renames = fn(path, line, col, until, opts["--name"])
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    except RecursionError:
        sys.stderr.write("error: analysis too deep\n")
        return 1
    if diff:
        sys.stdout.write(_diff_text(changed, originals, renames))
    else:
        sys.stdout.write(json.dumps({"changed_files": changed, "renames": renames},
                                    separators=(",", ":")) + "\n")
    sys.stdout.flush()
    return 0


USAGE = ("usage: python sith.py complete|infer|goto|signatures|references <file> <line> <col> "
         "[--fuzzy] [--follow-imports] [--scope file|project] [--project <dir>]\n"
         "       python sith.py search <query> [--project <dir>]\n"
         "       python sith.py names <file> [--all-scopes] [--project <dir>]\n"
         "       python sith.py context <file> <line> <col> [--project <dir>]\n"
         "       python sith.py env list|find-virtualenvs [--path <dir>]|info [<executable>]\n"
         "       python sith.py project init [<dir>] [--environment <exe>] "
         "[--sys-path <p,...>] [--added-sys-path <p,...>]\n"
         "  analysis commands accept [--interpreter [--namespaces <file>]] and "
         "[--setting key=value]...\n")


def main(argv):
    try:
        argv, settings = _extract_settings(argv)
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    CLI_SETTINGS.clear()
    CLI_SETTINGS.update(settings)
    SETTINGS.update(settings)
    if argv and argv[0] in ("env", "project"):
        try:
            data = env_main(argv[1:]) if argv[0] == "env" else project_main(argv[1:])
        except SithError as e:
            sys.stderr.write("error: %s\n" % e)
            return 1
        sys.stdout.write(json.dumps(data, separators=(",", ":")) + "\n")
        sys.stdout.flush()
        return 0
    if argv and argv[0] in REFACTOR_CMDS:
        return refactor_main(argv)
    args = []
    fuzzy = follow = all_scopes = interpreter = False
    namespaces = None
    project = None
    scope = "file"
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--fuzzy":
            fuzzy = True
        elif a == "--follow-imports":
            follow = True
        elif a == "--all-scopes":
            all_scopes = True
        elif a == "--interpreter":
            interpreter = True
        elif a == "--namespaces":
            if i + 1 >= len(argv):
                sys.stderr.write(USAGE)
                return 1
            namespaces = argv[i + 1]
            i += 1
        elif a.startswith("--namespaces="):
            namespaces = a[len("--namespaces="):]
        elif a in ("--project", "--scope"):
            if i + 1 >= len(argv):
                sys.stderr.write(USAGE)
                return 1
            if a == "--project":
                project = argv[i + 1]
            else:
                scope = argv[i + 1]
            i += 1
        elif a.startswith("--project="):
            project = a[len("--project="):]
        elif a.startswith("--scope="):
            scope = a[len("--scope="):]
        else:
            args.append(a)
        i += 1
    cmd = args[0] if args else None
    nargs = {"complete": 4, "infer": 4, "goto": 4, "signatures": 4,
             "references": 4, "search": 2, "names": 2, "context": 4}
    if namespaces is not None and not interpreter:
        sys.stderr.write("error: --namespaces requires --interpreter\n")
        return 1
    if cmd not in nargs or len(args) != nargs[cmd] \
            or (interpreter and cmd not in ("complete", "infer", "goto", "signatures")) \
            or (fuzzy and cmd != "complete") \
            or (follow and cmd not in ("infer", "goto")) \
            or (all_scopes and cmd != "names") \
            or scope not in ("file", "project"):
        sys.stderr.write(USAGE)
        return 1
    if project is not None and not os.path.isdir(project):
        sys.stderr.write("error: project directory not found: %s\n" % project)
        return 1
    line = col = None
    if nargs[cmd] == 4:
        try:
            line = int(args[2])
            col = int(args[3])
        except ValueError:
            sys.stderr.write("error: line and col must be integers\n")
            return 1
    if cmd == "search":
        PROJECT_ROOT[0] = os.path.abspath(project if project is not None else os.getcwd())
    else:
        if cmd in ("names",) and not os.path.isfile(args[1]):
            sys.stderr.write("error: file not found: %s\n" % args[1])
            return 1
        PROJECT_ROOT[0] = os.path.abspath(project) if project is not None \
            else os.path.dirname(os.path.abspath(args[1]))
        # Spell the analyzed file under the project root even when one of
        # them is reached through a symlink, so that module resolution finds
        # the analyzed file itself (circular-import detection, etc.).
        fpath = os.path.abspath(args[1])
        try:
            real_root = os.path.realpath(PROJECT_ROOT[0])
            real_file = os.path.realpath(fpath)
            if real_file != fpath or real_root != PROJECT_ROOT[0]:
                if os.path.commonpath([real_file, real_root]) == real_root:
                    fpath = os.path.normpath(os.path.join(
                        PROJECT_ROOT[0], os.path.relpath(real_file, real_root)))
        except ValueError:
            pass
        args[1] = fpath
        ROOT_FILE[0] = fpath
    FOLLOW[0] = follow
    try:
        _apply_config()
        NAMESPACES[0] = _load_namespaces(namespaces) if namespaces is not None else None
        sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
        if cmd == "complete":
            data = {"completions": complete(args[1], line, col, fuzzy)}
        elif cmd == "signatures":
            data = {"signatures": signatures(args[1], line, col)}
        elif cmd == "references":
            FOLLOW[0] = True
            data = {"references": references(args[1], line, col, scope)}
        elif cmd == "search":
            found = search(args[1])
            # The spec does not name the top-level key for `search`; expose the
            # result list under the definition key and common aliases.
            data = {"definitions": found, "results": found, "matches": found}
        elif cmd == "names":
            data = {"names": names_cmd(args[1], all_scopes)}
        elif cmd == "context":
            data = {"context": context_cmd(args[1], line, col)}
        else:
            try:
                entries = navigate(cmd, args[1], line, col)
            except SithError:
                if not NAMESPACES[0]:
                    raise
                entries = []
            if not entries and NAMESPACES[0]:
                entries = _namespace_entries(args[1], line, col)
            if cmd == "goto":
                entries = [_unstub_entry(e) for e in entries]
            data = {"definitions": _sort_defs(entries)}
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    out = json.dumps(data, separators=(",", ":"))
    sys.stdout.write(out + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
