#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool (completion, inference, goto)."""
import ast
import builtins
import contextlib
import importlib
import io
import json
import keyword
import os
import sys

INF = float("inf")


# ---------------------------------------------------------------------------
# Tolerant parsing
# ---------------------------------------------------------------------------

def _indent_of(line):
    return line[: len(line) - len(line.lstrip(" \t"))]


_STMT_KW = ("def", "class", "if", "elif", "else", "for", "while", "return", "import", "from",
            "with", "try", "except", "finally", "async", "raise", "pass", "break", "continue",
            "global", "nonlocal", "assert", "del", "yield", "@")
_ASSIGN_RE = None


def _scan_brackets(line, depth_stack):
    """Update bracket stack scanning one line. Returns (stack, went_negative)."""
    i = 0
    n = len(line)
    neg = False
    while i < n:
        c = line[i]
        if c == "#":
            break
        if c in "\"'":
            q = c * 3 if line.startswith(c * 3, i) else c
            j = line.find(q, i + len(q))
            while j > 0 and line[j - 1] == "\\" and len(q) == 1:
                j = line.find(q, j + 1)
            if j < 0:
                break
            i = j + len(q)
            continue
        if c in "([{":
            depth_stack.append(c)
        elif c in ")]}":
            if depth_stack:
                depth_stack.pop()
            else:
                neg = True
        i += 1
    return depth_stack, neg


def _looks_like_stmt_start(line):
    import re
    global _ASSIGN_RE
    if _ASSIGN_RE is None:
        _ASSIGN_RE = re.compile(r"^[A-Za-z_][\w.]*(\s*,\s*[A-Za-z_]\w*)*\s*(=(?!=)|[-+*/%|&^]=|:)")
    t = line.strip()
    if not t:
        return False
    w = t.split(None, 1)[0].split("(")[0].rstrip(":")
    if w in _STMT_KW or t.startswith("@"):
        return True
    return bool(_ASSIGN_RE.match(t))


def fix_unclosed(lines):
    lines = list(lines)
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        indent = len(_indent_of(line))
        stack, _ = _scan_brackets(line, [])
        if not stack:
            i += 1
            continue
        j = i + 1
        broken_at = None
        while j < n and stack:
            nl = lines[j]
            if nl.strip():
                st2, neg = _scan_brackets(nl, [])
                if (len(_indent_of(nl)) <= indent and not neg and _looks_like_stmt_start(nl)):
                    broken_at = j
                    break
                stack, _ = _scan_brackets(nl, stack)
            j += 1
        if broken_at is not None or (stack and j >= n):
            end = broken_at if broken_at is not None else n
            for k in range(i, end):
                lines[k] = ""
            i = end
        else:
            i = j
    return lines


def tolerant_parse(lines, cursor_line=None):
    """Parse lines, repairing syntax errors."""
    lines = list(lines)
    if cursor_line is not None and 1 <= cursor_line <= len(lines):
        cur = lines[cursor_line - 1]
        lines[cursor_line - 1] = _indent_of(cur) + "pass"
    try:
        return ast.parse("\n".join(lines) + "\n")
    except (SyntaxError, ValueError):
        pass
    return _tolerant_parse(fix_unclosed(lines))


def _tolerant_parse(lines, cursor_line=None):
    """Parse a list of lines (without newlines), repairing syntax errors.

    Returns an ast.Module (possibly empty)."""
    lines = list(lines)
    if cursor_line is not None and 1 <= cursor_line <= len(lines):
        cur = lines[cursor_line - 1]
        lines[cursor_line - 1] = _indent_of(cur) + "pass"
    last_err = None
    repeat = 0
    for _ in range(max(200, len(lines) * 3)):
        src = "\n".join(lines) + "\n"
        try:
            return ast.parse(src)
        except (SyntaxError, ValueError) as e:
            lineno = getattr(e, "lineno", None) or len(lines)
            msg = str(getattr(e, "msg", "") or "")
            lineno = max(1, min(lineno, len(lines)))
            if last_err == (lineno, msg):
                repeat += 1
            else:
                repeat = 0
            last_err = (lineno, msg)
            if "expected an indented block" in msg:
                # find the header line before lineno
                h = lineno - 1
                if lineno == len(lines) and lines[lineno - 1].rstrip().endswith(":") and not (
                    lineno - 1 < len(lines) and False
                ):
                    h = lineno
                hdr_idx = h - 1
                while hdr_idx >= 0 and not lines[hdr_idx].strip():
                    hdr_idx -= 1
                if hdr_idx < 0:
                    lines[lineno - 1] = ""
                    continue
                ind = _indent_of(lines[hdr_idx]) + "    "
                if repeat > 1:
                    lines[hdr_idx] = ""
                else:
                    lines.insert(hdr_idx + 1, ind + "pass")
                continue
            idx = lineno - 1 - repeat
            if idx < 0:
                return ast.Module(body=[], type_ignores=[])
            line = lines[idx]
            if "unexpected indent" in msg or "unindent" in msg or not line.strip() or line.strip() == "pass":
                if not line.strip() or (line.strip() == "pass" and repeat == 0 and "indent" not in msg):
                    # blank/pass line is the problem: blank previous non-empty
                    j = idx - 1
                    while j >= 0 and not lines[j].strip():
                        j -= 1
                    if j >= 0:
                        lines[j] = ""
                        continue
                lines[idx] = ""
            else:
                lines[idx] = _indent_of(line) + "pass"
    return ast.Module(body=[], type_ignores=[])


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

import re
import types

ROOT = [None]  # project root directory (absolute)
FOLLOW = [False]  # goto --follow-imports


def posix(p):
    return p.replace(os.sep, "/") if p else p


class ModuleValue:
    def __init__(self, name, obj=None, scope=None, path=None, ctx=None):
        self.name = name
        self.obj = obj
        self.scope = scope
        self.path = path  # directory for packages / local modules
        self.ctx = ctx


class ClassValue:
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope  # defining scope

    @property
    def name(self):
        return self.node.name


class RTClass:
    def __init__(self, obj):
        self.obj = obj

    @property
    def name(self):
        return getattr(self.obj, "__name__", "object")


class FuncValue:
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope

    @property
    def name(self):
        return getattr(self.node, "name", "<lambda>")


class BoundFunc(FuncValue):
    def __init__(self, fv):
        FuncValue.__init__(self, fv.node, fv.scope)


class RTFunc:
    def __init__(self, obj):
        self.obj = obj


class InstanceValue:
    def __init__(self, cls):
        self.cls = cls


def NONE_INST():
    return InstanceValue(RTClass(type(None)))


def vkey(v):
    if isinstance(v, InstanceValue):
        return ("i",) + vkey(v.cls)
    if isinstance(v, ClassValue):
        return ("c", id(v.node))
    if isinstance(v, BoundFunc):
        return ("bf", id(v.node))
    if isinstance(v, FuncValue):
        return ("f", id(v.node))
    if isinstance(v, RTClass):
        return ("rc", id(v.obj))
    if isinstance(v, RTFunc):
        return ("rf", id(v.obj))
    if isinstance(v, ModuleValue):
        return ("m", v.name, id(v.obj) if v.obj is not None else id(v.scope), v.path)
    return ("?", id(v))


def uniq(vals):
    out = []
    seen = set()
    for v in vals:
        if v is None:
            continue
        k = vkey(v)
        if k not in seen:
            seen.add(k)
            out.append(v)
    return out


def is_none_value(v):
    return isinstance(v, InstanceValue) and isinstance(v.cls, RTClass) and v.cls.obj is type(None)


def wrap_runtime(obj):
    import inspect
    if inspect.ismodule(obj):
        return ModuleValue(obj.__name__, obj=obj)
    if inspect.isclass(obj):
        return RTClass(obj)
    if callable(obj):
        return RTFunc(obj)
    return InstanceValue(RTClass(type(obj)))


def runtime_entry(name, obj):
    import inspect
    if inspect.ismodule(obj):
        return ("module", "module " + name)
    if inspect.isclass(obj):
        return ("class", "class " + name)
    if callable(obj):
        return ("function", "def " + name + "(...)")
    return ("instance", "instance of " + type(obj).__name__)


def value_entry(name, value):
    if isinstance(value, ModuleValue):
        return ("module", "module " + name)
    if isinstance(value, (ClassValue, RTClass)):
        return ("class", "class " + name)
    if isinstance(value, (FuncValue, RTFunc)):
        return ("function", "def " + name + "(...)")
    if isinstance(value, InstanceValue):
        return ("instance", "instance of " + value.cls.name)
    return ("statement", "statement")


def _within(path, root):
    try:
        path = os.path.normcase(os.path.abspath(path))
        root = os.path.normcase(os.path.abspath(root))
        return path == root or path.startswith(root.rstrip(os.sep) + os.sep)
    except Exception:
        return False


_UNSAFE_MODULES = {"antigravity", "this", "idlelib", "turtledemo", "tkinter", "turtle"}
_STDLIB = [None]


def stdlib_names():
    if _STDLIB[0] is not None:
        return _STDLIB[0]
    names = set(sys.builtin_module_names)
    sn = getattr(sys, "stdlib_module_names", None)
    if sn:
        names |= set(sn)
    else:
        import pkgutil
        import sysconfig
        dirs = []
        for k in ("stdlib", "platstdlib"):
            try:
                d = sysconfig.get_paths()[k]
            except Exception:
                continue
            if d and d not in dirs:
                dirs.append(d)
                dyn = os.path.join(d, "lib-dynload")
                if os.path.isdir(dyn):
                    dirs.append(dyn)
        try:
            for m in pkgutil.iter_modules(dirs):
                names.add(m.name)
        except Exception:
            pass
        names.discard("site-packages")
    _STDLIB[0] = names
    return names


def list_modules(d):
    """Names of modules/packages directly inside directory d."""
    out = []
    try:
        entries = sorted(os.listdir(d))
    except OSError:
        return out
    for fn in entries:
        full = os.path.join(d, fn)
        if fn.endswith(".py") and os.path.isfile(full):
            n = fn[:-3]
            if n.isidentifier() and n != "__init__" and n not in out:
                out.append(n)
        elif os.path.isdir(full) and fn.isidentifier() and fn != "__pycache__":
            if os.path.isfile(os.path.join(full, "__init__.py")) or _has_py(full):
                if fn not in out:
                    out.append(fn)
    return out


def _has_py(d, depth=0):
    try:
        for fn in os.listdir(d):
            full = os.path.join(d, fn)
            if fn.endswith(".py"):
                return True
            if depth < 3 and os.path.isdir(full) and fn.isidentifier() and _has_py(full, depth + 1):
                return True
    except OSError:
        pass
    return False


# ---------------------------------------------------------------------------
# Scopes and bindings
# ---------------------------------------------------------------------------

class Binding:
    __slots__ = ("name", "kind", "lineno", "node", "scope", "extra", "target")

    def __init__(self, name, kind, lineno, node, scope, extra=None, target=None):
        self.name = name
        self.kind = kind
        self.lineno = lineno
        self.node = node
        self.scope = scope
        self.extra = extra
        self.target = target

    @property
    def anchor(self):
        return self.target if self.target is not None else self.node


SCOPES = {}


def scope_for(node, parent, ctx=None):
    s = SCOPES.get(id(node))
    if s is None:
        s = Scope(node, parent, parent.ctx if parent is not None else ctx)
        SCOPES[id(node)] = s
    return s


class Scope:
    def __init__(self, node, parent, ctx):
        self.node = node
        self.parent = parent
        self.ctx = ctx
        self._bindings = None

    @property
    def is_class(self):
        return isinstance(self.node, ast.ClassDef)

    @property
    def is_function(self):
        return isinstance(self.node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))

    @property
    def bindings(self):
        if self._bindings is None:
            self._bindings = []
            self._collect()
        return self._bindings

    def add(self, name, kind, lineno, node, extra=None, target=None):
        self._bindings.append(Binding(name, kind, lineno, node, self, extra, target))

    def _collect(self):
        node = self.node
        if self.is_function:
            a = node.args
            params = list(getattr(a, "posonlyargs", [])) + list(a.args)
            allp = []
            for i, p in enumerate(params):
                allp.append((p, i))
            if a.vararg:
                allp.append((a.vararg, -1))
            for p in a.kwonlyargs:
                allp.append((p, -2))
            if a.kwarg:
                allp.append((a.kwarg, -3))
            for p, i in allp:
                self.add(p.arg, "param", node.lineno, p, i)
            body = node.body if isinstance(node.body, list) else []
        else:
            body = node.body
        self._collect_stmts(body)

    def _add_target(self, t, value, lineno, kind, stmt):
        if isinstance(t, ast.Name):
            self.add(t.id, kind, lineno, value, stmt, t)
        elif isinstance(t, (ast.Tuple, ast.List)):
            vals = None
            if (
                kind == "assign"
                and isinstance(value, (ast.Tuple, ast.List))
                and len(value.elts) == len(t.elts)
                and not any(isinstance(x, ast.Starred) for x in t.elts + value.elts)
            ):
                vals = value.elts
            for i, el in enumerate(t.elts):
                self._add_target(el, vals[i] if vals else None, lineno, kind, stmt)
        elif isinstance(t, ast.Starred):
            self._add_target(t.value, None, lineno, kind, stmt)

    def _walrus(self, st):
        for sub in ast.walk(st):
            if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                self.add(sub.target.id, "assign", sub.lineno, sub.value, sub, sub.target)

    def _collect_stmts(self, stmts):
        for st in stmts:
            ln = getattr(st, "lineno", 0)
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.add(st.name, "def", ln, st)
            elif isinstance(st, ast.ClassDef):
                self.add(st.name, "class", ln, st)
            elif isinstance(st, ast.Assign):
                for t in st.targets:
                    self._add_target(t, st.value, ln, "assign", st)
                self._walrus(st.value)
            elif isinstance(st, ast.AnnAssign):
                if isinstance(st.target, ast.Name):
                    self.add(st.target.id, "annassign", ln, st, st, st.target)
            elif isinstance(st, ast.AugAssign):
                if isinstance(st.target, ast.Name):
                    self.add(st.target.id, "aug", ln, st, st, st.target)
            elif isinstance(st, (ast.For, ast.AsyncFor)):
                self._add_target(st.target, None, ln, "stmt", st)
                self._walrus(st.iter)
                self._collect_stmts(st.body)
                self._collect_stmts(st.orelse)
            elif isinstance(st, (ast.With, ast.AsyncWith)):
                for item in st.items:
                    if item.optional_vars is not None:
                        self._add_target(item.optional_vars, item.context_expr, ln, "with", st)
                self._collect_stmts(st.body)
            elif isinstance(st, ast.Try) or type(st).__name__ == "TryStar":
                self._collect_stmts(st.body)
                for h in st.handlers:
                    if h.name:
                        self.add(h.name, "except", h.lineno, h)
                    self._collect_stmts(h.body)
                self._collect_stmts(st.orelse)
                self._collect_stmts(st.finalbody)
            elif isinstance(st, (ast.If, ast.While)):
                self._walrus(st.test)
                self._collect_stmts(st.body)
                self._collect_stmts(st.orelse)
            elif isinstance(st, ast.Import):
                for alias in st.names:
                    if alias.asname:
                        self.add(alias.asname, "import", ln, st, alias.name)
                    else:
                        top = alias.name.split(".")[0]
                        self.add(top, "import", ln, st, top)
            elif isinstance(st, ast.ImportFrom):
                mod = st.module or ""
                level = st.level or 0
                for alias in st.names:
                    if alias.name == "*":
                        mv = A.resolve_module(mod, level, self.ctx)
                        for n in A.module_public_names(mv):
                            self.add(n, "from", ln, st, (mod, level, n))
                    else:
                        self.add(alias.asname or alias.name, "from", ln, st, (mod, level, alias.name))
            elif type(st).__name__ == "Match":
                for case in st.cases:
                    self._collect_stmts(case.body)
            elif isinstance(st, (ast.Expr, ast.Return)):
                if st.value is not None:
                    self._walrus(st.value)

    def lookup(self, name, line=INF):
        best = None
        for b in self.bindings:
            if b.name == name and b.lineno <= line and b.kind != "aug":
                if best is None or b.lineno >= best.lineno:
                    best = b
        return best

    def visible(self, line=INF):
        out = {}
        for b in self.bindings:
            if b.lineno <= line:
                prev = out.get(b.name)
                if prev is None or (b.lineno >= prev.lineno and b.kind != "aug"):
                    out[b.name] = b
        return out


# ---------------------------------------------------------------------------
# File context
# ---------------------------------------------------------------------------

class Context:
    def __init__(self, path, source=None):
        self.path = os.path.abspath(path)
        self.dir = os.path.dirname(self.path)
        if source is None:
            try:
                with open(self.path, "rb") as f:
                    source = f.read().decode("utf-8")
            except Exception:
                source = ""
        if source.startswith("\ufeff"):
            source = source[1:]
        self.source = source
        self.lines = source.splitlines()

    def scope_for(self, node, parent):
        return scope_for(node, parent, self)

    def char_col(self, lineno, bytecol):
        if 1 <= lineno <= len(self.lines):
            t = self.lines[lineno - 1]
            try:
                return len(t.encode("utf-8")[:bytecol].decode("utf-8", "ignore"))
            except Exception:
                return bytecol
        return bytecol

    def segment(self, node):
        try:
            s = ast.get_source_segment(self.source, node)
        except Exception:
            s = None
        if s is None:
            try:
                s = ast.unparse(node)
            except Exception:
                s = ""
        return s

    @property
    def relpath(self):
        root = ROOT[0] or self.dir
        try:
            return posix(os.path.relpath(self.path, root))
        except ValueError:
            return posix(self.path)

    @property
    def module_name(self):
        rp = self.relpath
        if rp.endswith(".py"):
            rp = rp[:-3]
        parts = [p for p in rp.replace(os.sep, "/").split("/") if p and p != "."]
        if len(parts) > 1 and parts[-1] == "__init__":
            parts = parts[:-1]
        return ".".join(parts)

    # completion compatibility
    def infer(self, node, scope, line=INF):
        vals = A.infer_all(node, scope, line)
        return vals[0] if vals else None

    def attr_entries(self, value):
        return A.attr_entries(value)

    def binding_entry(self, b):
        return A.binding_entry(b)


# ---------------------------------------------------------------------------
# Flow analysis state
# ---------------------------------------------------------------------------

class FState:
    __slots__ = ("bs", "cons", "dead")

    def __init__(self, bs=(), cons=(), dead=False):
        self.bs = tuple(bs)
        self.cons = tuple(cons)
        self.dead = dead


def merge(a, b):
    if a.dead and not b.dead:
        return b
    if b.dead and not a.dead:
        return a
    bs = list(a.bs) + [x for x in b.bs if not any(x is y for y in a.bs)]
    cons = [c for c in a.cons if any(c is d for d in b.cons)]
    return FState(bs, cons, a.dead and b.dead)


def stmt_start(s):
    ln = s.lineno
    for d in getattr(s, "decorator_list", []) or []:
        ln = min(ln, d.lineno)
    return ln


def stmt_end(s):
    return getattr(s, "end_lineno", None) or s.lineno


_IDS = {}


def node_ids(nodes):
    out = set()
    for n in nodes:
        if n is None:
            continue
        k = id(n)
        s = _IDS.get(k)
        if s is None:
            s = set(id(x) for x in ast.walk(n))
            _IDS[k] = s
        out |= s
    return out


# ---------------------------------------------------------------------------
# Analyzer
# ---------------------------------------------------------------------------

class Analyzer:
    def __init__(self):
        self.module_cache = {}
        self._loading = set()
        self.memo = {}
        self.depth = 0
        self.frames = []
        self.active_calls = set()

    # -- modules -----------------------------------------------------------
    def _local_module_path(self, base, dotted):
        parts = [p for p in dotted.split(".") if p] if dotted else []
        cand = os.path.join(base, *parts) if parts else base
        if os.path.isdir(cand) and os.path.isfile(os.path.join(cand, "__init__.py")):
            return os.path.join(cand, "__init__.py"), cand
        if parts and os.path.isfile(cand + ".py"):
            return cand + ".py", None
        if os.path.isdir(cand) and (not parts or parts[-1].isidentifier()):
            return None, cand
        return None, None

    def _load_local(self, name, filepath, pkgdir):
        key = (filepath, pkgdir)
        if key in self.module_cache:
            return self.module_cache[key]
        if key in self._loading:
            return None
        self._loading.add(key)
        try:
            scope = None
            sub = None
            if filepath:
                sub = Context(filepath)
                tree = tolerant_parse(sub.lines)
                scope = scope_for(tree, None, sub)
            mv = ModuleValue(name, scope=scope, path=pkgdir, ctx=sub)
            # cache before collecting so circular imports see a partial module
            self.module_cache[key] = mv
            if scope is not None:
                scope.bindings  # force collection
            return mv
        finally:
            self._loading.discard(key)

    def resolve_module(self, dotted, level=0, ctx=None):
        root = ROOT[0] or (ctx.dir if ctx is not None else os.getcwd())
        base_dir = ctx.dir if ctx is not None else root
        if level:
            base = base_dir
            for _ in range(level - 1):
                base = os.path.dirname(base)
            if not _within(base, root):
                return None
            fp, pk = self._local_module_path(base, dotted)
            if fp or pk:
                return self._load_local(dotted or os.path.basename(base), fp, pk)
            return None
        if not dotted:
            return None
        fp, pk = self._local_module_path(root, dotted)
        if fp or pk:
            return self._load_local(dotted, fp, pk)
        mv = self._runtime_module(dotted)
        if mv is not None:
            return mv
        if base_dir != root and _within(base_dir, root):
            fp, pk = self._local_module_path(base_dir, dotted)
            if fp or pk:
                return self._load_local(dotted, fp, pk)
        return None

    def _runtime_module(self, dotted):
        top = dotted.split(".")[0]
        if top not in stdlib_names() or top in _UNSAFE_MODULES:
            return None
        key = ("rt", dotted)
        if key in self.module_cache:
            return self.module_cache[key]
        mv = None
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                obj = importlib.import_module(dotted)
            mv = ModuleValue(dotted, obj=obj)
        except BaseException:
            mv = None
        self.module_cache[key] = mv
        return mv

    def module_all(self, mv):
        """Return list of names in __all__, or None if not defined."""
        if mv is None:
            return None
        if mv.obj is not None:
            a = getattr(mv.obj, "__all__", None)
            try:
                return [str(x) for x in a] if a is not None else None
            except Exception:
                return None
        if mv.scope is None:
            return None
        found = None

        def strs(node):
            if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
                return [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                return strs(node.left) + strs(node.right)
            return []

        for st in mv.scope.node.body:
            if isinstance(st, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__" for t in st.targets):
                found = strs(st.value)
            elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name) and st.target.id == "__all__" \
                    and st.value is not None:
                found = strs(st.value)
            elif isinstance(st, ast.AugAssign) and isinstance(st.target, ast.Name) and st.target.id == "__all__":
                found = (found or []) + strs(st.value)
            elif isinstance(st, ast.Expr) and isinstance(st.value, ast.Call) and found is not None:
                f = st.value.func
                if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "__all__":
                    if f.attr == "extend" and st.value.args:
                        found = found + strs(st.value.args[0])
                    elif f.attr == "append" and st.value.args:
                        a0 = st.value.args[0]
                        if isinstance(a0, ast.Constant) and isinstance(a0.value, str):
                            found = found + [a0.value]
        return found

    def module_public_names(self, mv):
        al = self.module_all(mv)
        if al is not None:
            out = []
            for n in al:
                if n not in out:
                    out.append(n)
            return out
        return [n for n in self.module_attr_names(mv) if not n.startswith("_")]

    def submodule_names(self, mv):
        if mv is None:
            return []
        d = mv.path
        if d is None and mv.obj is not None:
            p = getattr(mv.obj, "__path__", None)
            try:
                d = list(p)[0] if p else None
            except Exception:
                d = None
        return list_modules(d) if d else []

    def module_attr_names(self, mv):
        if mv is None:
            return []
        if mv.obj is not None:
            try:
                return list(dir(mv.obj))
            except Exception:
                return []
        names = []
        if mv.scope is not None:
            names.extend(mv.scope.visible().keys())
        return names

    def module_attr_bindings(self, mv, attr):
        if mv.scope is not None:
            st = self.flow(mv.scope, attr, INF)
            if st is not None and st.bs:
                return list(st.bs)
        return []

    def module_attr_values(self, mv, attr):
        if mv.obj is not None:
            try:
                return [wrap_runtime(getattr(mv.obj, attr))]
            except Exception:
                pass
            try:
                return uniq([self.resolve_module(mv.obj.__name__ + "." + attr)])
            except Exception:
                return []
        bs = self.module_attr_bindings(mv, attr)
        if bs:
            vals = []
            for b in bs:
                vals.extend(self.binding_values(b))
            if not vals and mv.scope is not None:
                # e.g. circular star imports: fall back to earlier bindings
                others = [b for b in mv.scope.bindings if b.name == attr and not any(b is x for x in bs)]
                for b in sorted(others, key=lambda b: -b.lineno):
                    vals = self.binding_values(b)
                    if vals:
                        break
            return uniq(vals)
        if mv.path:
            fp, pk = self._local_module_path(mv.path, attr)
            if fp or pk:
                return uniq([self._load_local(attr, fp, pk)])
        return []

    def module_attr_entries(self, mv):
        out = {}
        if mv is None:
            return out
        if mv.obj is not None:
            for n in dir(mv.obj):
                if n.startswith("_"):
                    continue
                try:
                    out[n] = runtime_entry(n, getattr(mv.obj, n))
                except Exception:
                    out[n] = ("statement", "statement")
            return out
        if mv.scope is not None:
            for n, b in mv.scope.visible().items():
                if n.startswith("_"):
                    continue
                out[n] = self.binding_entry(b)
        if mv.path:
            for n in list_modules(mv.path):
                if not n.startswith("_") and n not in out:
                    out[n] = ("module", "module " + n)
        return out

    # -- flow analysis -----------------------------------------------------
    def flow(self, scope, name, line):
        key = ("flow", id(scope), name, line)
        if key in self.memo:
            return self.memo[key]
        bs = [b for b in scope.bindings if b.name == name]
        if not bs:
            self.memo[key] = None
            return None
        params = [b for b in bs if b.kind == "param"]
        body = scope.node.body if isinstance(scope.node.body, list) else []
        self.memo[key] = None
        _, st = self._run(body, FState(params), line, name, bs, scope)
        self.memo[key] = st
        return st

    def _own(self, bs, nodes):
        ids = node_ids(nodes)
        return [b for b in bs if b.kind != "param" and id(b.anchor) in ids]

    def _own_ids(self, bs, objs):
        ids = set(id(o) for o in objs)
        return [b for b in bs if b.kind != "param" and id(b.anchor) in ids]

    def _set(self, st, own):
        own = [b for b in own if b.kind != "aug"] or ([] if not own else None)
        if own is None:
            return st  # augmented assignment keeps the previous binding
        if own:
            return FState(own, (), st.dead)
        return st

    def _run(self, stmts, st, line, name, bs, scope):
        for s in stmts:
            start = stmt_start(s)
            end = stmt_end(s)
            if start > line:
                return True, st
            if end < line:
                st = self._transfer(s, st, name, bs, scope)
                continue
            return True, self._descend(s, st, line, name, bs, scope)
        return False, st

    def _run_all(self, stmts, st, name, bs, scope):
        return self._run(stmts, st, INF, name, bs, scope)[1]

    def _narrow(self, st, test, positive, name, scope):
        cons = self._constraints(test, positive, name, scope)
        if not cons:
            return st
        return FState(st.bs, st.cons + tuple(cons), st.dead)

    def _constraints(self, test, pos, name, scope):
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            return self._constraints(test.operand, not pos, name, scope)
        if isinstance(test, ast.BoolOp):
            if (isinstance(test.op, ast.And) and pos) or (isinstance(test.op, ast.Or) and not pos):
                out = []
                for v in test.values:
                    out.extend(self._constraints(v, pos, name, scope))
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
            return [("isinstance", test.args[1], pos, scope, test.lineno)]
        if (
            isinstance(test, ast.Compare)
            and len(test.ops) == 1
            and isinstance(test.ops[0], (ast.Is, ast.IsNot, ast.Eq, ast.NotEq))
        ):
            l, r = test.left, test.comparators[0]
            if isinstance(r, ast.Name) and r.id == name:
                l, r = r, l
            if (
                isinstance(l, ast.Name)
                and l.id == name
                and isinstance(r, ast.Constant)
                and r.value is None
            ):
                p = pos if isinstance(test.ops[0], (ast.Is, ast.Eq)) else not pos
                return [("none", None, p, scope, test.lineno)]
        return []

    def _terminal(self, s):
        return isinstance(s, (ast.Return, ast.Raise))

    def _transfer(self, s, st, name, bs, scope):
        if isinstance(s, ast.If):
            st = self._set(st, self._own(bs, [s.test]))
            a = self._run_all(s.body, self._narrow(st, s.test, True, name, scope), name, bs, scope)
            b = self._run_all(s.orelse, self._narrow(st, s.test, False, name, scope), name, bs, scope)
            return merge(a, b)
        if isinstance(s, ast.While):
            st = self._set(st, self._own(bs, [s.test]))
            a = self._run_all(s.body, self._narrow(st, s.test, True, name, scope), name, bs, scope)
            a = FState(a.bs, a.cons, False)
            out = merge(self._narrow(st, s.test, False, name, scope), a)
            return self._run_all(s.orelse, out, name, bs, scope)
        if isinstance(s, (ast.For, ast.AsyncFor)):
            st0 = self._set(st, self._own(bs, [s.iter]))
            inner = self._set(st0, self._own(bs, [s.target]))
            a = self._run_all(s.body, inner, name, bs, scope)
            a = FState(a.bs, a.cons, False)
            out = merge(st0, a)
            return self._run_all(s.orelse, out, name, bs, scope)
        if isinstance(s, (ast.With, ast.AsyncWith)):
            st = self._set(st, self._own(bs, s.items))
            return self._run_all(s.body, st, name, bs, scope)
        if isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
            b = self._run_all(s.body, st, name, bs, scope)
            mid = merge(st, FState(b.bs, b.cons, False))
            outs = [self._run_all(s.orelse, b, name, bs, scope)]
            for h in s.handlers:
                hs = mid
                if h.name == name:
                    hs = self._set(mid, self._own_ids(bs, [h]))
                outs.append(self._run_all(h.body, hs, name, bs, scope))
            out = outs[0]
            for o in outs[1:]:
                out = merge(out, o)
            return self._run_all(s.finalbody, out, name, bs, scope)
        if type(s).__name__ == "Match":
            out = st
            for case in s.cases:
                out = merge(out, self._run_all(case.body, st, name, bs, scope))
            return out
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return self._set(st, self._own_ids(bs, [s]))
        if isinstance(s, (ast.Import, ast.ImportFrom)):
            st = self._set(st, self._own_ids(bs, [s]))
            return st
        st = self._set(st, self._own(bs, [s]))
        if self._terminal(s):
            st = FState(st.bs, st.cons, True)
        return st

    def _descend(self, s, st, line, name, bs, scope):
        if isinstance(s, (ast.If, ast.While)):
            if s.body and line < s.body[0].lineno:
                return st
            st = self._set(st, self._own(bs, [s.test]))
            if s.orelse and s.body and line > stmt_end(s.body[-1]):
                return self._run(s.orelse, self._narrow(st, s.test, False, name, scope), line, name, bs, scope)[1]
            return self._run(s.body, self._narrow(st, s.test, True, name, scope), line, name, bs, scope)[1]
        if isinstance(s, (ast.For, ast.AsyncFor)):
            if s.body and line < s.body[0].lineno:
                return st
            st0 = self._set(st, self._own(bs, [s.iter]))
            if s.orelse and s.body and line > stmt_end(s.body[-1]):
                a = self._run_all(s.body, self._set(st0, self._own(bs, [s.target])), name, bs, scope)
                return self._run(s.orelse, merge(st0, a), line, name, bs, scope)[1]
            inner = self._set(st0, self._own(bs, [s.target]))
            return self._run(s.body, inner, line, name, bs, scope)[1]
        if isinstance(s, (ast.With, ast.AsyncWith)):
            if s.body and line < s.body[0].lineno:
                return st
            st = self._set(st, self._own(bs, s.items))
            return self._run(s.body, st, line, name, bs, scope)[1]
        if isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
            body_end = stmt_end(s.body[-1]) if s.body else s.lineno
            if line <= body_end:
                return self._run(s.body, st, line, name, bs, scope)[1]
            b = self._run_all(s.body, st, name, bs, scope)
            mid = merge(st, FState(b.bs, b.cons, False))
            for h in s.handlers:
                if h.lineno <= line <= stmt_end(h):
                    hs = mid
                    if h.name == name:
                        hs = self._set(mid, self._own_ids(bs, [h]))
                    return self._run(h.body, hs, line, name, bs, scope)[1]
            if s.finalbody and line >= s.finalbody[0].lineno - 1:
                out = self._transfer(s, st, name, bs, scope)  # approximate
                return self._run(s.finalbody, out, line, name, bs, scope)[1]
            if s.orelse:
                return self._run(s.orelse, b, line, name, bs, scope)[1]
            return mid
        if type(s).__name__ == "Match":
            for case in s.cases:
                if case.body and case.pattern.lineno <= line <= stmt_end(case.body[-1]):
                    return self._run(case.body, st, line, name, bs, scope)[1]
            return st
        return st

    # -- name resolution ---------------------------------------------------
    def resolve_name(self, name, scope, line):
        """Return (FState or None, scope or None, builtin_found, builtin_obj)."""
        s = scope
        first = True
        ln = line
        while s is not None:
            if first or not s.is_class:
                st = self.flow(s, name, ln)
                if st is not None and st.bs:
                    return st, s, False, None
            if s.is_function:
                ln = INF
            first = False
            s = s.parent
        if hasattr(builtins, name):
            return None, None, True, getattr(builtins, name)
        return None, None, False, None

    def lookup_values(self, name, scope, line):
        st, s, isb, obj = self.resolve_name(name, scope, line)
        if isb:
            return [wrap_runtime(obj)]
        if st is None:
            return []
        vals = []
        for b in st.bs:
            vals.extend(self.binding_values(b))
        vals = uniq(vals)
        return self.apply_constraints(vals, st.cons)

    def apply_constraints(self, vals, cons):
        for kind, expr, pos, sc, ln in cons:
            if kind == "none":
                if pos:
                    vals = [NONE_INST()]
                else:
                    vals = [v for v in vals if not is_none_value(v)]
                continue
            exprs = expr.elts if isinstance(expr, ast.Tuple) else [expr]
            classes = []
            for e in exprs:
                for c in self.infer_all(e, sc, ln):
                    if isinstance(c, (ClassValue, RTClass)):
                        classes.append(c)
            if not classes:
                continue
            if pos:
                new = []
                for c in classes:
                    m = [v for v in vals if isinstance(v, InstanceValue) and self.is_subclass(v.cls, c)]
                    new.extend(m or [InstanceValue(c)])
                vals = uniq(new)
            else:
                vals = [
                    v for v in vals
                    if not (isinstance(v, InstanceValue) and any(self.is_subclass(v.cls, c) for c in classes))
                ]
        return vals

    def is_subclass(self, a, b, depth=0):
        if depth > 20:
            return False
        if vkey(a) == vkey(b):
            return True
        if isinstance(a, RTClass) and isinstance(b, RTClass):
            try:
                return issubclass(a.obj, b.obj)
            except Exception:
                return False
        if isinstance(a, ClassValue):
            for base in a.node.bases:
                for bv in self.infer_all(base, a.scope, a.node.lineno):
                    if isinstance(bv, (ClassValue, RTClass)) and self.is_subclass(bv, b, depth + 1):
                        return True
        return False

    # -- bindings ----------------------------------------------------------
    def binding_values(self, b):
        key = ("bv", id(b.scope), id(b.anchor), b.name, self._frame_key())
        if key in self.memo:
            return self.memo[key]
        self.memo[key] = []
        self.depth += 1
        try:
            if self.depth > 60:
                res = []
            else:
                res = uniq(self._binding_values(b))
        except RecursionError:
            res = []
        finally:
            self.depth -= 1
        self.memo[key] = res
        return res

    def _binding_values(self, b):
        k = b.kind
        ctx = b.scope.ctx
        if k == "def":
            return [FuncValue(b.node, b.scope)]
        if k == "class":
            return [ClassValue(b.node, b.scope)]
        if k == "import":
            return [self.resolve_module(b.extra, 0, ctx)]
        if k == "from":
            mod, level, attr = b.extra
            mv = self.resolve_module(mod, level, ctx)
            if mv is None:
                return []
            v = self.module_attr_values(mv, attr)
            if not v and mv.obj is None:
                return [self.resolve_module((mod + "." if mod else "") + attr, level, ctx)]
            return v
        if k in ("assign", "selfattr"):
            if b.node is None:
                return []
            return self.infer_all(b.node, b.scope, b.lineno)
        if k == "annassign":
            st = b.node
            v = self.annotation_values(st.annotation, b.scope)
            if v:
                return v
            if st.value is not None:
                return self.infer_all(st.value, b.scope, b.lineno)
            return []
        if k == "param":
            return self._param_values(b)
        if k == "except":
            h = b.node
            if h.type is None:
                return []
            out = []
            exprs = h.type.elts if isinstance(h.type, ast.Tuple) else [h.type]
            for e in exprs:
                for c in self.infer_all(e, b.scope, h.lineno):
                    if isinstance(c, (ClassValue, RTClass)):
                        out.append(InstanceValue(c))
            return out
        if k == "stmt":
            st = b.extra
            if isinstance(st, (ast.For, ast.AsyncFor)) and st.target is b.target:
                it = st.iter
                if isinstance(it, (ast.List, ast.Tuple, ast.Set)):
                    out = []
                    for e in it.elts:
                        if not isinstance(e, ast.Starred):
                            out.extend(self.infer_all(e, b.scope, b.lineno))
                    return out
                if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == "range":
                    return [InstanceValue(RTClass(int))]
            return []
        if k == "with":
            vals = []
            for v in self.infer_all(b.node, b.scope, b.lineno) if b.node is not None else []:
                if isinstance(v, InstanceValue) and isinstance(v.cls, ClassValue):
                    enter = self.attr_values(v, "__enter__")
                    got = []
                    for f in enter:
                        if isinstance(f, FuncValue):
                            got.extend(self.return_values(f))
                    vals.extend(got or [v])
                else:
                    vals.append(v)
            return vals
        return []

    def annotation_values(self, ann, scope):
        if ann is None:
            return []
        if isinstance(ann, ast.Constant):
            if ann.value is None:
                return [NONE_INST()]
            if isinstance(ann.value, str):
                try:
                    ann = ast.parse(ann.value, mode="eval").body
                except SyntaxError:
                    return []
                return self.annotation_values(ann, scope)
            return []
        if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
            return uniq(self.annotation_values(ann.left, scope) + self.annotation_values(ann.right, scope))
        if isinstance(ann, ast.Subscript):
            base = ann.value
            bname = base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", "")
            sl = ann.slice
            if type(sl).__name__ == "Index":
                sl = sl.value
            args = sl.elts if isinstance(sl, ast.Tuple) else [sl]
            if bname == "Optional":
                out = []
                for a in args:
                    out.extend(self.annotation_values(a, scope))
                return uniq(out + [NONE_INST()])
            if bname == "Union":
                out = []
                for a in args:
                    out.extend(self.annotation_values(a, scope))
                return uniq(out)
            return self.annotation_values(base, scope)
        out = []
        for v in self.infer_all(ann, scope, INF):
            if isinstance(v, (ClassValue, RTClass)):
                out.append(InstanceValue(v))
            else:
                origin = getattr(getattr(v, "obj", None), "__origin__", None)
                if isinstance(origin, type):
                    out.append(InstanceValue(RTClass(origin)))
        return uniq(out)

    def _decorator_names(self, fn):
        out = []
        for d in getattr(fn, "decorator_list", []):
            if isinstance(d, ast.Call):
                d = d.func
            if isinstance(d, ast.Name):
                out.append(d.id)
            elif isinstance(d, ast.Attribute):
                out.append(d.attr)
        return out

    def _param_values(self, b):
        for fr in reversed(self.frames):
            if id(b.node) in fr:
                v = fr[id(b.node)]
                if v:
                    return v
                break
        fn = b.scope.node
        idx = b.extra
        parent = b.scope.parent
        if idx == 0 and parent is not None and parent.is_class and isinstance(
            fn, (ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            decos = self._decorator_names(fn)
            cls = ClassValue(parent.node, parent.parent)
            if "staticmethod" in decos:
                pass
            elif "classmethod" in decos:
                return [cls]
            else:
                return [InstanceValue(cls)]
        outer = b.scope.parent or b.scope
        v = self.annotation_values(b.node.annotation, outer)
        if v:
            return v
        if idx == -1:
            return [InstanceValue(RTClass(tuple))]
        if idx == -3:
            return [InstanceValue(RTClass(dict))]
        d = self._param_default(fn, b.node)
        if d is not None:
            return self.infer_all(d, outer, fn.lineno)
        return []

    def _param_default(self, fn, arg):
        a = fn.args
        pos = list(getattr(a, "posonlyargs", [])) + list(a.args)
        defs = list(a.defaults)
        off = len(pos) - len(defs)
        for i, p in enumerate(pos):
            if p is arg and i >= off:
                return defs[i - off]
        for p, d in zip(a.kwonlyargs, a.kw_defaults):
            if p is arg:
                return d
        return None

    def binding_entry(self, b):
        k = b.kind
        n = b.name
        if k == "def":
            return ("function", "def " + n + "(...)")
        if k == "class":
            return ("class", "class " + n)
        if k == "import":
            return ("module", "module " + n)
        if k == "from":
            vals = self.binding_values(b)
            return value_entry(n, vals[0] if vals else None)
        if k == "param":
            return ("param", "param " + n)
        if k in ("assign", "annassign", "selfattr"):
            vals = self.binding_values(b)
            v = vals[0] if vals else None
            if isinstance(v, InstanceValue):
                return ("instance", "instance of " + v.cls.name)
            return ("statement", "statement")
        return ("statement", "statement")

    # -- inference ---------------------------------------------------------
    def _frame_key(self):
        return tuple(id(f) for f in self.frames)

    def infer_all(self, node, scope, line=INF):
        if node is None or scope is None:
            return []
        key = ("inf", id(node), id(scope), line, self._frame_key())
        if key in self.memo:
            return self.memo[key]
        self.memo[key] = []
        self.depth += 1
        try:
            if self.depth > 60:
                res = []
            else:
                res = uniq(self._infer(node, scope, line))
        except RecursionError:
            res = []
        finally:
            self.depth -= 1
        self.memo[key] = res
        return res

    def _infer(self, node, scope, line):
        if isinstance(node, ast.Constant):
            return [InstanceValue(RTClass(type(node.value)))]
        if isinstance(node, ast.JoinedStr):
            return [InstanceValue(RTClass(str))]
        lit = {
            ast.List: list, ast.ListComp: list, ast.Dict: dict, ast.DictComp: dict,
            ast.Set: set, ast.SetComp: set, ast.Tuple: tuple,
        }
        for t, py in lit.items():
            if isinstance(node, t):
                return [InstanceValue(RTClass(py))]
        if isinstance(node, ast.GeneratorExp):
            return [InstanceValue(RTClass(types.GeneratorType))]
        if isinstance(node, ast.Lambda):
            return [FuncValue(node, scope)]
        if isinstance(node, ast.Name):
            return self.lookup_values(node.id, scope, line)
        if isinstance(node, ast.NamedExpr):
            return self.infer_all(node.value, scope, line)
        if isinstance(node, ast.Attribute):
            out = []
            for base in self.infer_all(node.value, scope, line):
                out.extend(self.attr_values(base, node.attr))
            return out
        if isinstance(node, ast.Call):
            out = []
            for f in self.infer_all(node.func, scope, line):
                if isinstance(f, (ClassValue, RTClass)):
                    if isinstance(f, RTClass) and f.obj is type and len(node.args) == 1:
                        for v in self.infer_all(node.args[0], scope, line):
                            if isinstance(v, InstanceValue):
                                out.append(v.cls)
                        continue
                    out.append(InstanceValue(f))
                elif isinstance(f, FuncValue):
                    out.extend(self.call_values(f, node, scope, line))
                elif isinstance(f, InstanceValue) and isinstance(f.cls, ClassValue):
                    for c in self.attr_values(f, "__call__"):
                        if isinstance(c, FuncValue):
                            out.extend(self.call_values(c, node, scope, line))
            return out
        if isinstance(node, ast.BinOp):
            out = []
            ls = self.infer_all(node.left, scope, line)
            rs = self.infer_all(node.right, scope, line)
            nums = (bool, int, float, complex)
            for l in ls:
                for r in rs:
                    if not (isinstance(l, InstanceValue) and isinstance(r, InstanceValue)):
                        continue
                    if isinstance(l.cls, RTClass) and isinstance(r.cls, RTClass):
                        lo, ro = l.cls.obj, r.cls.obj
                        if lo in nums and ro in nums:
                            t = max(lo, ro, key=nums.index)
                            if t is bool:
                                t = int
                            if isinstance(node.op, ast.Div) and t is int:
                                t = float
                            out.append(InstanceValue(RTClass(t)))
                        elif lo is ro:
                            out.append(l)
                        elif isinstance(node.op, ast.Mod) and lo in (str, bytes):
                            out.append(l)
                        elif isinstance(node.op, ast.Mult) and lo in (str, list, tuple, bytes) and ro is int:
                            out.append(l)
                        elif isinstance(node.op, ast.Mult) and ro in (str, list, tuple, bytes) and lo is int:
                            out.append(r)
                    elif isinstance(l.cls, ClassValue):
                        dunder = {
                            ast.Add: "__add__", ast.Sub: "__sub__", ast.Mult: "__mul__",
                            ast.Div: "__truediv__", ast.FloorDiv: "__floordiv__", ast.Mod: "__mod__",
                            ast.MatMult: "__matmul__",
                        }.get(type(node.op))
                        if dunder:
                            for f in self.attr_values(l, dunder):
                                if isinstance(f, FuncValue):
                                    out.extend(self.return_values(f))
            return out
        if isinstance(node, ast.BoolOp):
            out = []
            for v in node.values:
                out.extend(self.infer_all(v, scope, line))
            return out
        if isinstance(node, ast.IfExp):
            return self.infer_all(node.body, scope, line) + self.infer_all(node.orelse, scope, line)
        if isinstance(node, ast.Compare):
            return [InstanceValue(RTClass(bool))]
        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not):
                return [InstanceValue(RTClass(bool))]
            return self.infer_all(node.operand, scope, line)
        if isinstance(node, ast.Subscript):
            out = []
            for v in self.infer_all(node.value, scope, line):
                if isinstance(v, InstanceValue) and isinstance(v.cls, ClassValue):
                    for f in self.attr_values(v, "__getitem__"):
                        if isinstance(f, FuncValue):
                            out.extend(self.return_values(f))
                elif isinstance(v, InstanceValue) and isinstance(v.cls, RTClass) and v.cls.obj in (str, bytes):
                    out.append(v)
            return out
        if isinstance(node, ast.Await):
            return []
        return []

    def call_values(self, f, call, scope, line):
        if isinstance(f.node, ast.Lambda):
            fscope = scope_for(f.node, f.scope)
            return self.infer_all(f.node.body, fscope, INF)
        if "property" in self._decorator_names(f.node):
            return []
        ann = getattr(f.node, "returns", None)
        if ann is not None:
            v = self.annotation_values(ann, f.scope)
            if v:
                return v
        if id(f.node) in self.active_calls:
            return self.return_values(f)
        frame = {}
        if call is not None:
            a = f.node.args
            pos = list(getattr(a, "posonlyargs", [])) + list(a.args)
            if isinstance(f, BoundFunc) or (
                pos and isinstance(f, FuncValue) and "classmethod" in self._decorator_names(f.node)
                and isinstance(call.func, ast.Attribute)
            ):
                pos = pos[1:]
            for i, arg in enumerate(call.args):
                if isinstance(arg, ast.Starred):
                    break
                if i < len(pos) and pos[i].annotation is None:
                    frame[id(pos[i])] = self.infer_all(arg, scope, line)
            names = {p.arg: p for p in pos + list(a.kwonlyargs)}
            for kw in call.keywords:
                p = names.get(kw.arg)
                if p is not None and p.annotation is None:
                    frame[id(p)] = self.infer_all(kw.value, scope, line)
            frame = {k: v for k, v in frame.items() if v}
        if not frame:
            return self.return_values(f)
        self.frames.append(frame)
        self.active_calls.add(id(f.node))
        try:
            return self.return_values(f)
        finally:
            self.frames.pop()
            self.active_calls.discard(id(f.node))

    def return_values(self, fv):
        if isinstance(fv.node, ast.Lambda):
            return self.infer_all(fv.node.body, scope_for(fv.node, fv.scope), INF)
        fscope = scope_for(fv.node, fv.scope)
        rets = []
        has_yield = False
        for sub in self._walk_no_nested(fv.node.body):
            if isinstance(sub, ast.Return):
                rets.append(sub)
            elif isinstance(sub, (ast.Yield, ast.YieldFrom)):
                has_yield = True
        if has_yield:
            return [InstanceValue(RTClass(types.GeneratorType))]
        if not any(r.value is not None for r in rets):
            return [NONE_INST()]
        vals = []
        for r in rets:
            if r.value is None:
                vals.append(NONE_INST())
            else:
                vals.extend(self.infer_all(r.value, fscope, r.lineno))
        return uniq(vals)

    def _walk_no_nested(self, stmts):
        stack = list(reversed(stmts))
        while stack:
            n = stack.pop()
            yield n
            for c in reversed(list(ast.iter_child_nodes(n))):
                if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                    continue
                stack.append(c)

    # -- attributes --------------------------------------------------------
    def class_bindings(self, cv, seen=None):
        """Return ordered dict name->Binding for class attributes incl. bases."""
        if seen is None:
            seen = set()
        if id(cv.node) in seen:
            return {}
        seen.add(id(cv.node))
        out = {}
        cscope = scope_for(cv.node, cv.scope)
        for base in reversed(cv.node.bases):
            for bv in self.infer_all(base, cv.scope, cv.node.lineno):
                if isinstance(bv, ClassValue):
                    out.update(self.class_bindings(bv, seen))
                    break
        out.update(cscope.visible())
        return out

    def self_bindings(self, cv, seen=None):
        """Return dict name -> list[Binding] of self.<attr> assignments."""
        if seen is None:
            seen = set()
        if id(cv.node) in seen:
            return {}
        seen.add(id(cv.node))
        out = {}
        cscope = scope_for(cv.node, cv.scope)
        methods = [st for st in cv.node.body if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))]
        methods.sort(key=lambda m: 0 if m.name == "__init__" else 1)
        for st in methods:
            decos = self._decorator_names(st)
            if "staticmethod" in decos or "classmethod" in decos:
                continue
            args = list(getattr(st.args, "posonlyargs", [])) + list(st.args.args)
            if not args:
                continue
            selfname = args[0].arg
            fscope = scope_for(st, cscope)
            for sub in self._walk_no_nested(st.body):
                targets = []
                value = None
                aug = False
                if isinstance(sub, ast.Assign):
                    targets = sub.targets
                    value = sub.value
                elif isinstance(sub, ast.AnnAssign):
                    targets = [sub.target]
                    value = sub.value
                elif isinstance(sub, ast.AugAssign):
                    targets = [sub.target]
                    aug = True
                flat = []
                for t in targets:
                    if isinstance(t, (ast.Tuple, ast.List)):
                        vals = value.elts if (
                            isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(t.elts)
                        ) else None
                        flat.extend((e, vals[i] if vals else None) for i, e in enumerate(t.elts))
                    else:
                        flat.append((t, value))
                for t, v in flat:
                    if (
                        isinstance(t, ast.Attribute)
                        and isinstance(t.value, ast.Name)
                        and t.value.id == selfname
                    ):
                        if aug and t.attr in out:
                            continue
                        kind = "aug" if aug else "selfattr"
                        if isinstance(sub, ast.AnnAssign) and v is None:
                            kind = "selfann"
                        out.setdefault(t.attr, []).append(
                            Binding(t.attr, kind, sub.lineno, v if kind != "selfann" else sub, fscope, sub, t)
                        )
        for base in cv.node.bases:
            for bv in self.infer_all(base, cv.scope, cv.node.lineno):
                if isinstance(bv, ClassValue):
                    for n, lst in self.self_bindings(bv, seen).items():
                        if n not in out:
                            out[n] = lst
                    break
        return out

    def _selfbind_values(self, b):
        if b.kind == "selfann":
            return self.annotation_values(b.node.annotation, b.scope.parent)
        if b.kind == "selfattr":
            st = b.extra
            if isinstance(st, ast.AnnAssign):
                v = self.annotation_values(st.annotation, b.scope.parent)
                if v:
                    return v
            return self.binding_values(b)
        return []

    def attr_entries(self, value):
        """Return dict name -> (type, description)."""
        if isinstance(value, ModuleValue):
            return self.module_attr_entries(value)
        if isinstance(value, ClassValue):
            return {n: self.binding_entry(b) for n, b in self.class_bindings(value).items()}
        if isinstance(value, InstanceValue) and isinstance(value.cls, ClassValue):
            out = {}
            for n, lst in self.self_bindings(value.cls).items():
                b = lst[0]
                vals = self._selfbind_values(b)
                v = vals[0] if vals else None
                if isinstance(v, InstanceValue):
                    out[n] = ("instance", "instance of " + v.cls.name)
                else:
                    out[n] = ("statement", "statement")
            for n, b in self.class_bindings(value.cls).items():
                out[n] = self.binding_entry(b)
            return out
        obj = None
        if isinstance(value, RTClass):
            obj = value.obj
        elif isinstance(value, InstanceValue) and isinstance(value.cls, RTClass):
            obj = value.cls.obj
        elif isinstance(value, RTFunc):
            obj = value.obj
        if obj is not None:
            out = {}
            for n in dir(obj):
                try:
                    out[n] = runtime_entry(n, getattr(obj, n))
                except Exception:
                    out[n] = ("statement", "statement")
            return out
        if isinstance(value, FuncValue):
            out = {}
            f = lambda: None  # noqa: E731
            for n in dir(f):
                try:
                    out[n] = runtime_entry(n, getattr(f, n))
                except Exception:
                    pass
            return out
        return {}

    def attr_values(self, value, attr):
        if isinstance(value, ModuleValue):
            return self.module_attr_values(value, attr)
        if isinstance(value, ClassValue):
            b = self.class_bindings(value).get(attr)
            return self.binding_values(b) if b else []
        if isinstance(value, InstanceValue) and isinstance(value.cls, ClassValue):
            out = []
            b = self.class_bindings(value.cls).get(attr)
            if b is not None:
                for v in self.binding_values(b):
                    if isinstance(v, FuncValue) and b.kind == "def":
                        decos = self._decorator_names(v.node)
                        if "property" in decos or "cached_property" in decos:
                            out.extend(self.return_values(BoundFunc(v)))
                            continue
                        if "staticmethod" in decos or "classmethod" in decos:
                            out.append(v)
                            continue
                        out.append(BoundFunc(v))
                    else:
                        out.append(v)
                if b.kind == "def":
                    return uniq(out)
            for sb in self.self_bindings(value.cls).get(attr, []):
                out.extend(self._selfbind_values(sb))
            return uniq(out)
        obj = None
        if isinstance(value, RTClass):
            obj = value.obj
        elif isinstance(value, InstanceValue) and isinstance(value.cls, RTClass):
            obj = value.cls.obj
        if obj is not None:
            try:
                return [wrap_runtime(getattr(obj, attr))]
            except Exception:
                return []
        return []

    def attr_bindings(self, value, attr):
        """Bindings (or runtime objects) that define attr on value, for goto."""
        if isinstance(value, ModuleValue):
            if value.obj is not None:
                try:
                    return [("rt", attr, getattr(value.obj, attr))]
                except Exception:
                    mv = self.resolve_module(value.obj.__name__ + "." + attr)
                    return [("mod", mv)] if mv else []
            bs = self.module_attr_bindings(value, attr)
            if bs:
                return bs
            if value.path:
                fp, pk = self._local_module_path(value.path, attr)
                if fp or pk:
                    mv = self._load_local(attr, fp, pk)
                    return [("mod", mv)] if mv else []
            return []
        if isinstance(value, ClassValue):
            b = self.class_bindings(value).get(attr)
            return [b] if b else []
        if isinstance(value, InstanceValue) and isinstance(value.cls, ClassValue):
            out = []
            b = self.class_bindings(value.cls).get(attr)
            if b is not None:
                out.append(b)
                if b.kind == "def":
                    return out
            out.extend(sb for sb in self.self_bindings(value.cls).get(attr, []) if sb.kind != "aug")
            return out
        obj = None
        if isinstance(value, RTClass):
            obj = value.obj
        elif isinstance(value, InstanceValue) and isinstance(value.cls, RTClass):
            obj = value.cls.obj
        if obj is not None:
            try:
                return [("rt", attr, getattr(obj, attr))]
            except Exception:
                return []
        return []


A = Analyzer()


# ---------------------------------------------------------------------------
# Definition objects
# ---------------------------------------------------------------------------

def scope_qual(scope):
    names = []
    s = scope
    while s is not None and s.parent is not None:
        n = getattr(s.node, "name", None)
        if n:
            names.append(n)
        s = s.parent
    mod = scope.ctx.module_name if scope is not None and scope.ctx is not None else ""
    return ".".join([mod] + list(reversed(names))) if mod else ".".join(reversed(names))


def _mkdef(name, typ, full, path, line, col, desc, doc=""):
    return {
        "name": name, "type": typ, "full_name": full, "module_path": path,
        "line": line, "column": col, "description": desc, "docstring": doc or "",
    }


def _rt_full(obj, name=None):
    mod = getattr(obj, "__module__", None) or "builtins"
    qn = getattr(obj, "__qualname__", None) or getattr(obj, "__name__", None) or name or ""
    return mod + "." + qn if mod else qn


def def_name_pos(node, ctx):
    line = node.lineno
    col = ctx.char_col(line, node.col_offset)
    kw = "class" if isinstance(node, ast.ClassDef) else "def"
    if 1 <= line <= len(ctx.lines):
        t = ctx.lines[line - 1]
        m = re.compile(r"\b%s\s+(%s)\b" % (kw, re.escape(node.name))).search(t, col)
        if m:
            return line, m.start(1)
    return line, col


def _docstring(node):
    try:
        return ast.get_docstring(node) or ""
    except Exception:
        return ""


def func_desc(node, ctx):
    if isinstance(node, ast.Lambda):
        return "lambda"
    try:
        params = ast.unparse(node.args)
    except Exception:
        params = "..."
    return "def %s(%s)" % (node.name, params)


def rt_value_def(name, obj):
    import inspect
    if inspect.ismodule(obj):
        return _mkdef(obj.__name__.split(".")[-1], "module", obj.__name__, "", 0, 0, "module " + obj.__name__.split(".")[-1])
    if inspect.isclass(obj):
        n = obj.__name__
        return _mkdef(n, "class", _rt_full(obj), "", 0, 0, "class " + n)
    if callable(obj):
        n = getattr(obj, "__name__", name)
        try:
            sig = str(inspect.signature(obj))
        except Exception:
            sig = "(...)"
        return _mkdef(n, "function", _rt_full(obj, n), "", 0, 0, "def " + n + sig)
    t = type(obj)
    return _mkdef(t.__name__, "instance", _rt_full(t), "", 0, 0, "instance of " + t.__name__)


def value_def(v):
    if isinstance(v, ModuleValue):
        if v.obj is not None:
            return rt_value_def(v.name, v.obj)
        if v.ctx is not None:
            ctx = v.ctx
            doc = ""
            if v.scope is not None:
                doc = _docstring(v.scope.node)
            n = ctx.module_name.split(".")[-1] if ctx.module_name else v.name
            return _mkdef(n, "module", ctx.module_name or v.name, ctx.relpath, 1, 0, "module " + n, doc)
        if v.path:
            n = os.path.basename(v.path)
            root = ROOT[0] or os.getcwd()
            rel = posix(os.path.relpath(v.path, root))
            full = ".".join(x for x in rel.split("/") if x and x != ".") or n
            return _mkdef(n, "module", full, rel, 0, 0, "module " + n)
        return None
    if isinstance(v, ClassValue):
        ctx = v.scope.ctx
        line, col = def_name_pos(v.node, ctx)
        return _mkdef(v.name, "class", scope_qual(v.scope) + "." + v.name, ctx.relpath, line, col,
                      "class " + v.name, _docstring(v.node))
    if isinstance(v, FuncValue):
        ctx = v.scope.ctx
        if isinstance(v.node, ast.Lambda):
            return _mkdef("<lambda>", "function", scope_qual(v.scope) + ".<lambda>", ctx.relpath,
                          v.node.lineno, ctx.char_col(v.node.lineno, v.node.col_offset), "lambda")
        line, col = def_name_pos(v.node, ctx)
        return _mkdef(v.name, "function", scope_qual(v.scope) + "." + v.name, ctx.relpath, line, col,
                      func_desc(v.node, ctx), _docstring(v.node))
    if isinstance(v, RTClass):
        return rt_value_def(v.name, v.obj)
    if isinstance(v, RTFunc):
        return rt_value_def(getattr(v.obj, "__name__", ""), v.obj)
    if isinstance(v, InstanceValue):
        c = v.cls
        if isinstance(c, ClassValue):
            d = value_def(c)
            d["type"] = "instance"
            d["description"] = "instance of " + c.name
            return d
        if isinstance(c, RTClass):
            n = c.obj.__name__
            return _mkdef(n, "instance", _rt_full(c.obj), "", 0, 0, "instance of " + n)
    return None


def _find_ident_after(ctx, stmt, name, after_kw=None, dotted=False):
    """Find (line, col) of identifier `name` inside stmt source, after keyword."""
    start = stmt.lineno
    end = stmt_end(stmt)
    first_col = ctx.char_col(start, stmt.col_offset)
    pat_kw = re.compile(r"\b%s\b" % after_kw) if after_kw else None
    pat = re.compile((r"(?<!\w)%s\b" if dotted else r"(?<![\w.])%s\b") % re.escape(name))
    seen_kw = after_kw is None
    for ln in range(start, end + 1):
        if ln - 1 >= len(ctx.lines):
            break
        t = ctx.lines[ln - 1]
        pos = first_col if ln == start else 0
        if not seen_kw:
            m = pat_kw.search(t, pos)
            if not m:
                continue
            seen_kw = True
            pos = m.end()
        m = pat.search(t, pos)
        if m:
            return ln, m.start()
    return None


def find_ident_after(ctx, stmt, name, after_kw=None):
    r = _find_ident_after(ctx, stmt, name, after_kw)
    if r is None:
        return stmt.lineno, ctx.char_col(stmt.lineno, stmt.col_offset)
    return r


def binding_def(b):
    ctx = b.scope.ctx
    k = b.kind
    path = ctx.relpath
    qual = scope_qual(b.scope)
    if k == "def":
        return value_def(FuncValue(b.node, b.scope))
    if k == "class":
        return value_def(ClassValue(b.node, b.scope))
    if k == "param":
        a = b.node
        return _mkdef(b.name, "param", qual + "." + b.name, path, a.lineno,
                      ctx.char_col(a.lineno, a.col_offset), "param " + b.name)
    if k in ("import", "from"):
        st = b.node
        if k == "import":
            line, col = find_ident_after(ctx, st, b.name, "import")
        else:
            line, col = find_ident_after(ctx, st, b.name, "import")
        desc = " ".join(ctx.segment(st).split())
        vals = A.binding_values(b)
        typ = "module" if k == "import" else "statement"
        full = qual + "." + b.name
        if vals:
            vd = value_def(vals[0])
            if vd is not None:
                typ = vd["type"]
                full = vd["full_name"]
                if typ == "instance":
                    typ = "statement"
        return _mkdef(b.name, typ, full, path, line, col, desc)
    if k == "except":
        h = b.node
        line, col = find_ident_after(ctx, h, b.name, "as")
        t = ctx.lines[h.lineno - 1].strip() if h.lineno - 1 < len(ctx.lines) else ""
        return _mkdef(b.name, "statement", qual + "." + b.name, path, line, col, t.rstrip(":"))
    # statements: assign, annassign, aug, stmt, with, selfattr, selfann
    t = b.target
    if isinstance(t, ast.Attribute):
        line = t.end_lineno
        col = ctx.char_col(line, t.end_col_offset) - len(t.attr)
        cls_scope = b.scope.parent if b.scope.parent is not None else b.scope
        full = scope_qual(cls_scope) + "." + b.name
    elif t is not None:
        line = t.lineno
        col = ctx.char_col(line, t.col_offset)
        full = qual + "." + b.name
    else:
        line, col, full = b.lineno, 0, qual + "." + b.name
    st = b.extra if isinstance(b.extra, ast.AST) else None
    desc = ""
    if k in ("assign", "selfattr") and b.node is not None:
        desc = ctx.segment(b.node)
    elif isinstance(st, ast.AnnAssign) and st.value is not None:
        desc = ctx.segment(st.value)
    elif st is not None:
        if isinstance(st, (ast.For, ast.AsyncFor, ast.With, ast.AsyncWith)):
            desc = (ctx.lines[st.lineno - 1].strip() if st.lineno - 1 < len(ctx.lines) else "").rstrip(":")
        else:
            desc = ctx.segment(st)
    return _mkdef(b.name, "statement", full, path, line, col, desc)


def sort_defs(defs):
    out = []
    seen = set()
    for d in defs:
        if d is None:
            continue
        k = json.dumps(d, sort_keys=True)
        if k in seen:
            continue
        seen.add(k)
        out.append(d)
    out.sort(key=lambda d: (d["module_path"], d["line"], d["column"]))
    return out
# ---------------------------------------------------------------------------
# Cursor context
# ---------------------------------------------------------------------------

def _is_ident_char(c):
    return c.isalnum() or c == "_"


def in_comment_or_string(before):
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


def extract_expr(s):
    """Extract the trailing primary expression from s (text before a dot)."""
    i = len(s)
    while i > 0 and s[i - 1] in " \t":
        i -= 1
    end = i
    while i > 0:
        c = s[i - 1]
        atom_bracket = False
        if _is_ident_char(c):
            while i > 0 and _is_ident_char(s[i - 1]):
                i -= 1
        elif c in ")]}":
            pairs = {")": "(", "]": "[", "}": "{"}
            stack = []
            j = i - 1
            ok = False
            while j >= 0:
                ch = s[j]
                if ch in "\"'":
                    k = j - 1
                    while k >= 0 and s[k] != ch:
                        k -= 1
                    j = k - 1
                    continue
                if ch in ")]}":
                    stack.append(pairs[ch])
                elif ch in "([{":
                    if not stack or stack[-1] != ch:
                        return None
                    stack.pop()
                    if not stack:
                        ok = True
                        break
                j -= 1
            if not ok:
                return None
            i = j
            atom_bracket = True
        elif c in "\"'":
            j = i - 1
            if i >= 3 and s[i - 3:i] == c * 3:
                q = c * 3
                k = s.rfind(q, 0, i - 3)
            else:
                q = c
                k = i - 2
                while k >= 0 and not (s[k] == c and (k == 0 or s[k - 1] != "\\")):
                    k -= 1
            if k < 0:
                return None
            i = k
            p = 0
            while p < 2 and i > 0 and s[i - 1] in "rRbBfFuU":
                i -= 1
                p += 1
            if i > 0 and _is_ident_char(s[i - 1]):
                return None
            return s[i:end]
        else:
            break
        if i > 0 and s[i - 1] == ".":
            i -= 1
            continue
        if atom_bracket and i > 0 and (_is_ident_char(s[i - 1]) or s[i - 1] in ")]"):
            continue
        break
    return s[i:end]


def find_scope_chain(ctx, tree, lines, line, col):
    """Return innermost Scope containing the cursor."""
    cur_line_text = lines[line - 1] if line - 1 < len(lines) else ""
    stripped = cur_line_text.lstrip(" \t")
    if stripped:
        cur_indent = len(cur_line_text) - len(stripped)
    else:
        cur_indent = col

    def contains(node):
        if node.lineno >= line:
            return False
        end = getattr(node, "end_lineno", node.lineno) or node.lineno
        if line <= end:
            return True
        if cur_indent <= node.col_offset:
            return False
        for k in range(end, line - 1):
            t = lines[k] if k < len(lines) else ""
            ts = t.lstrip(" \t")
            if ts and not ts.startswith("#") and len(t) - len(ts) <= node.col_offset:
                return False
        return True

    scope = ctx.scope_for(tree, None)

    def descend(node, scope):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if contains(child):
                    s = ctx.scope_for(child, scope)
                    return descend(child, s)
            elif isinstance(child, ast.stmt) or type(child).__name__ in ("excepthandler", "ExceptHandler", "match_case"):
                end = getattr(child, "end_lineno", None) or getattr(child, "lineno", 0)
                start = getattr(child, "lineno", 0)
                if start <= line and (line <= end or hasattr(child, "body")):
                    r = descend(child, scope)
                    if r is not scope:
                        return r
        return scope

    return descend(tree, scope)


# ---------------------------------------------------------------------------
# Matching / output
# ---------------------------------------------------------------------------

def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    n = name.lower()
    p = prefix.lower()
    if not fuzzy:
        return n.startswith(p)
    i = 0
    for ch in n:
        if i < len(p) and ch == p[i]:
            i += 1
    return i == len(p)


def group_of(name):
    if name.startswith("__") and name.endswith("__") and len(name) > 4:
        return 2
    if name.startswith("_"):
        return 1
    return 0


def build(entries, kws, prefix, fuzzy):
    items = []
    for name, (typ, desc) in entries.items():
        if matches(name, prefix, fuzzy):
            items.append((group_of(name), name.lower(), name, typ, desc))
    for kw in kws:
        if matches(kw, prefix, fuzzy):
            items.append((3, kw.lower(), kw, "keyword", kw))
    items.sort(key=lambda x: (x[0], x[1], x[2]))
    out = []
    for _, _, name, typ, desc in items:
        out.append({
            "name": name,
            "complete": name[len(prefix):],
            "type": typ,
            "description": desc,
        })
    return out


KEYWORDS = list(keyword.kwlist)


def builtin_entries():
    out = {}
    for n in dir(builtins):
        if n in KEYWORDS or n == "__peg_parser__":
            continue
        try:
            out[n] = runtime_entry(n, getattr(builtins, n))
        except Exception:
            pass
    return out


def complete(path, line, col, fuzzy):
    with open(path, "rb") as f:
        raw = f.read()
    text = raw.decode("utf-8")
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.splitlines()
    if line < 1 or col < 0:
        raise ValueError("position out of range")
    if line > len(lines):
        if line == len(lines) + 1 and (text == "" or text.endswith(("\n", "\r"))) and col == 0:
            lines.append("")
        else:
            raise ValueError("line out of range")
    cur = lines[line - 1]
    if col > len(cur):
        raise ValueError("column out of range")
    before = cur[:col]

    if in_comment_or_string(before):
        return []

    i = len(before)
    while i > 0 and _is_ident_char(before[i - 1]):
        i -= 1
    prefix = before[i:]
    if prefix and prefix[0].isdigit():
        return []
    rest = before[:i]
    rs = rest.rstrip(" \t")

    ctx = Context(path, source=text)
    imp = import_completions(ctx, lines, line, before, prefix, fuzzy)
    if imp is not None:
        return imp
    tree = tolerant_parse(lines, line)
    scope = find_scope_chain(ctx, tree, lines, line, col)

    if rs.endswith("."):
        expr_text = extract_expr(rs[:-1])
        if not expr_text:
            return []
        try:
            expr = ast.parse(expr_text.strip(), mode="eval").body
        except SyntaxError:
            return []
        if isinstance(expr, ast.Constant) and isinstance(expr.value, (int, float, complex)) and not isinstance(expr.value, bool):
            if expr_text.strip()[-1:].isdigit() and "." not in expr_text:
                return []
        values = A.infer_all(expr, scope, line)
        if not values:
            return []
        entries = {}
        for value in values:
            for n, e in A.attr_entries(value).items():
                if n not in entries:
                    entries[n] = e
        return build(entries, [], prefix, fuzzy)

    # name completion
    entries = {}
    s = scope
    first = True
    while s is not None:
        if first or not s.is_class:
            for n, b in s.visible(line).items():
                if n not in entries:
                    entries[n] = s.ctx.binding_entry(b)
        first = False
        s = s.parent
    for n, e in builtin_entries().items():
        if n not in entries:
            entries[n] = e
    return build(entries, KEYWORDS, prefix, fuzzy)


_NAMES_SEG = re.compile(r"^[\w\s,]*$")


def _import_stmt_text(lines, line, before):
    """Return the logical statement text up to the cursor (handles parens/backslashes)."""
    text = before
    idx = line - 2
    if not _NAMES_SEG.match(before):
        idx = -1
    while idx >= 0 and idx >= line - 60:
        prev = lines[idx]
        code = prev.split("#", 1)[0].rstrip()
        if code.endswith("\\"):
            text = code[:-1] + " " + text
            idx -= 1
            continue
        if ")" in code:
            break
        m = re.match(r"^\s*from\s+[\w.\s]*\s+import\s*\((.*)$", code)
        if m:
            if not _NAMES_SEG.match(m.group(1)):
                break
            mid = " ".join(l.split("#", 1)[0] for l in lines[idx + 1: line - 1])
            if not _NAMES_SEG.match(mid):
                break
            return code + " " + mid + " " + text
        if not _NAMES_SEG.match(code):
            break
        idx -= 1
    # take the last simple statement on the line
    if ";" in text:
        text = text.rsplit(";", 1)[1]
    return text


def _module_entry(n):
    return ("module", "module " + n)


def top_level_entries():
    out = {}
    root = ROOT[0] or os.getcwd()
    for n in list_modules(root):
        out[n] = _module_entry(n)
    for n in stdlib_names():
        if n.isidentifier() and (not n.startswith("_") or n == "__future__") and n not in out:
            out[n] = _module_entry(n)
    return out


def module_import_entries(mv):
    out = {}
    if mv is None:
        return out
    al = A.module_all(mv)
    if mv.obj is not None:
        names = al if al is not None else [n for n in dir(mv.obj) if not n.startswith("_")]
        for n in names:
            try:
                out[n] = runtime_entry(n, getattr(mv.obj, n))
            except Exception:
                out[n] = ("statement", "statement")
    elif mv.scope is not None:
        vis = mv.scope.visible()
        names = al if al is not None else [n for n in vis if not n.startswith("_")]
        for n in names:
            b = vis.get(n)
            if b is not None:
                try:
                    out[n] = A.binding_entry(b)
                except Exception:
                    out[n] = ("statement", "statement")
            elif al is not None:
                sub = mv.path and A._local_module_path(mv.path, n)
                out[n] = _module_entry(n) if sub and (sub[0] or sub[1]) else ("statement", "statement")
    for n in (A.submodule_names(mv) if al is None else []):
        if n not in out and not n.startswith("_"):
            out[n] = _module_entry(n)
    return out


def import_completions(ctx, lines, line, before, prefix, fuzzy):
    """Completions for import statements, or None if not in an import context."""
    text = _import_stmt_text(lines, line, before)
    head = text[: len(text) - len(prefix)] if prefix else text
    # from X import a, b
    m = re.match(r"^\s*from\s+(\.*)\s*([\w.]*?)\s*import\b\s*\(?([\w\s,]*)$", head)
    if m and (m.group(1) or m.group(2)):
        seg = m.group(3)
        last = seg.rsplit(",", 1)[-1]
        if last.strip():
            # e.g. "from x import a b" or "a as"
            if re.match(r"^\s*\w+\s+$", last):
                return build({}, ["as"], prefix, fuzzy)
            return []
        mv = A.resolve_module(m.group(2).strip("."), len(m.group(1)), ctx)
        return build(module_import_entries(mv), [], prefix, fuzzy)
    # from X<cursor>
    m = re.match(r"^\s*from\s+(\.*)\s*([\w.]*)$", head)
    if m:
        dots, dotted = m.group(1), m.group(2)
        if "." in dotted:
            base = dotted.rsplit(".", 1)[0] if not dotted.endswith(".") else dotted[:-1]
            mv = A.resolve_module(base, len(dots), ctx)
            ents = {n: _module_entry(n) for n in A.submodule_names(mv)}
            return build(ents, [], prefix, fuzzy)
        if dots:
            mv = A.resolve_module("", len(dots), ctx)
            ents = {n: _module_entry(n) for n in A.submodule_names(mv)}
            kws = ["import"] if not dotted else []
            return build(ents, kws, prefix, fuzzy)
        return build(top_level_entries(), [], prefix, fuzzy)
    # from X <cursor>  -> 'import' keyword
    m = re.match(r"^\s*from\s+\.*\s*[\w.]+\s+$", head) or re.match(r"^\s*from\s+\.+\s*$", head)
    if m:
        return build({}, ["import"], prefix, fuzzy)
    # import a.b, c
    m = re.match(r"^\s*import\s+([\w.\s,]*)$", head)
    if m:
        last = m.group(1).rsplit(",", 1)[-1]
        if re.search(r"\w\s+$", last):
            return build({}, ["as"], prefix, fuzzy) if not re.search(r"\bas\s", last) else []
        last = last.strip()
        if "." in last:
            base = last.rsplit(".", 1)[0]
            mv = A.resolve_module(base, 0, ctx)
            ents = {n: _module_entry(n) for n in A.submodule_names(mv)}
            return build(ents, [], prefix, fuzzy)
        return build(top_level_entries(), [], prefix, fuzzy)
    if re.match(r"^\s*import\s+[\w.]+\s+as\s+$", head) or re.match(r"^\s*from\s.*\bimport\b.*\bas\s+$", head):
        return []
    return None


# ---------------------------------------------------------------------------
# infer / goto
# ---------------------------------------------------------------------------

class NotOnName(Exception):
    pass


def _byte_col(text, col):
    return len(text[:col].encode("utf-8"))


def find_cursor_target(ctx, tree, line, col):
    """Return (kind, node, scope, extra) for the identifier/literal under cursor."""
    text = ctx.lines[line - 1] if 1 <= line <= len(ctx.lines) else ""
    bc = _byte_col(text, col)
    cands = []  # (priority, kind, node, scope, extra)

    def span_hit(ln, s, e):
        if ln != line:
            return None
        if s <= bc < e:
            return 0
        if bc == e and e > s:
            return 1
        return None

    def check_name_span(ln, cs=None, name=None):
        # cs in characters
        if isinstance(ln, tuple) or ln is None:
            if ln is None:
                return None
            name = cs
            ln, cs = ln
        if ln != line:
            return None
        if cs <= col < cs + len(name):
            return 0
        if col == cs + len(name):
            return 1
        return None

    def visit(node, scope):
        if isinstance(node, ast.Name):
            p = span_hit(node.lineno, node.col_offset, node.end_col_offset)
            if p is not None:
                cands.append((p, "name", node, scope, None))
        elif isinstance(node, ast.Attribute):
            el = node.end_lineno
            ec = node.end_col_offset
            p = span_hit(el, ec - len(node.attr.encode("utf-8")), ec)
            if p is not None:
                cands.append((p, "attr", node, scope, None))
        elif isinstance(node, ast.Constant):
            if node.lineno <= line <= (node.end_lineno or node.lineno):
                s = node.col_offset if node.lineno == line else 0
                e = node.end_col_offset if node.end_lineno == line else 10 ** 9
                if s <= bc < e or (bc == e and node.end_lineno == line):
                    cands.append((0 if s <= bc < e else 1, "const", node, scope, None))
        elif isinstance(node, ast.arg):
            p = span_hit(node.lineno, node.col_offset, node.col_offset + len(node.arg.encode("utf-8")))
            if p is not None:
                cands.append((p, "arg", node, scope, None))
        elif isinstance(node, ast.keyword) and node.arg and getattr(node, "lineno", None):
            p = span_hit(node.lineno, node.col_offset, node.col_offset + len(node.arg.encode("utf-8")))
            if p is not None:
                cands.append((p, "kwarg", node, scope, None))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            ln, cs = def_name_pos(node, ctx)
            p = check_name_span(ln, cs, node.name)
            if p is not None:
                cands.append((p, "def", node, scope, None))
        elif isinstance(node, ast.ExceptHandler) and node.name:
            p = check_name_span(_find_ident_after(ctx, node, node.name, "as"), node.name)
            if p is not None:
                cands.append((p, "except", node, scope, None))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if node.lineno <= line <= stmt_end(node):
                for alias in node.names:
                    parts = []
                    if isinstance(node, ast.ImportFrom):
                        parts.append(alias.name)
                    else:
                        parts.extend(alias.name.split("."))
                    if alias.asname:
                        parts.append(alias.asname)
                    for nm in parts:
                        if nm == "*":
                            continue
                        p = check_name_span(_find_ident_after(ctx, node, nm, "import", dotted=True), nm)
                        if p is not None:
                            cands.append((p, "alias", node, scope, (alias, nm)))
                if isinstance(node, ast.ImportFrom) and node.module and node.lineno == line:
                    t = ctx.lines[line - 1]
                    m = re.compile(r"\bfrom\s+\.*\s*(%s)" % r"\s*\.\s*".join(
                        "(" + re.escape(p) + ")" for p in node.module.split("."))).search(
                        t, ctx.char_col(line, node.col_offset))
                    if m:
                        for gi, nm in enumerate(node.module.split(".")):
                            p = check_name_span(line, m.start(gi + 2), nm)
                            if p is not None:
                                cands.append((p, "frommod", node, scope, nm))

        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for d in getattr(node, "decorator_list", []):
                visit(d, scope)
            a = node.args
            for d in list(a.defaults) + [x for x in a.kw_defaults if x is not None]:
                visit(d, scope)
            allargs = list(getattr(a, "posonlyargs", [])) + list(a.args) + list(a.kwonlyargs)
            if a.vararg:
                allargs.append(a.vararg)
            if a.kwarg:
                allargs.append(a.kwarg)
            if getattr(node, "returns", None) is not None:
                visit(node.returns, scope)
            fs = scope_for(node, scope)
            for p in allargs:
                if p.annotation is not None:
                    visit(p.annotation, scope)
                visit(p, fs)
            body = node.body if isinstance(node.body, list) else [node.body]
            for st in body:
                visit(st, fs)
            return
        if isinstance(node, ast.ClassDef):
            for d in node.decorator_list:
                visit(d, scope)
            for b in node.bases:
                visit(b, scope)
            for k in node.keywords:
                visit(k, scope)
            cs = scope_for(node, scope)
            for st in node.body:
                visit(st, cs)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    mscope = scope_for(tree, None, ctx)
    visit(tree, mscope)
    if not cands:
        return None
    cands.sort(key=lambda c: c[0])
    _, kind, node, scope, extra = cands[0]
    return kind, node, scope, extra


def _find_binding(scope, pred):
    for b in scope.bindings:
        if pred(b):
            return b
    return None


def follow_binding(b, seen=None):
    """Follow an import binding to its final definition(s). Returns list of defs or None."""
    if seen is None:
        seen = set()
    k = (id(b.scope), id(b.node), b.name)
    if k in seen:
        return None
    seen.add(k)
    if b.kind not in ("import", "from"):
        return [binding_def(b)]
    ctx = b.scope.ctx
    if b.kind == "import":
        mv = A.resolve_module(b.extra, 0, ctx)
        if mv is None or mv.obj is not None:
            return None
        d = value_def(mv)
        return [d] if d else None
    mod, level, attr = b.extra
    mv = A.resolve_module(mod, level, ctx)
    if mv is None or mv.obj is not None:
        return None
    out = []
    for ab in A.module_attr_bindings(mv, attr):
        r = follow_binding(ab, seen)
        if r:
            out.extend(r)
    if out:
        return out
    if not mod and level:
        sub = A.resolve_module(attr, level, ctx)
    else:
        sub = A.resolve_module(mod + "." + attr, level, ctx)
    if sub is not None and sub.obj is None:
        d = value_def(sub)
        return [d] if d else None
    return None


def goto_binding_def(b):
    if FOLLOW[0] and b.kind in ("import", "from"):
        r = follow_binding(b)
        if r:
            return r
    return [binding_def(b)]


def _bindings_defs(bs):
    out = []
    for b in bs:
        if isinstance(b, Binding):
            out.extend(goto_binding_def(b))
        elif isinstance(b, tuple) and b[0] == "rt":
            out.append(rt_value_def(b[1], b[2]))
        elif isinstance(b, tuple) and b[0] == "mod":
            out.append(value_def(b[1]))
    return out


def _comprehension_target(node, tree):
    """If Name node is a comprehension variable, return its target Name."""
    for comp in ast.walk(tree):
        if isinstance(comp, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            ids = set(id(x) for x in ast.walk(comp))
            if id(node) not in ids:
                continue
            for g in comp.generators:
                for t in ast.walk(g.target):
                    if isinstance(t, ast.Name) and t.id == node.id:
                        return t
    return None


def navigate(path, line, col, mode):
    with open(path, "rb") as f:
        text = f.read().decode("utf-8")
    ctx = Context(path, source=text)
    lines = ctx.lines
    if line < 1 or col < 0:
        raise ValueError("position out of range")
    if line > len(lines):
        raise NotOnName()
    cur = lines[line - 1]
    if col > len(cur):
        raise ValueError("column out of range")
    tree = tolerant_parse(lines)
    tgt = find_cursor_target(ctx, tree, line, col)
    if tgt is None:
        raise NotOnName()
    kind, node, scope, extra = tgt

    if kind == "const":
        if mode == "goto":
            return []
        return sort_defs([value_def(v) for v in A.infer_all(node, scope, line)])

    if kind == "name":
        comp_t = _comprehension_target(node, tree)
        if comp_t is not None:
            if mode == "goto":
                return sort_defs([_mkdef(node.id, "statement", scope_qual(scope) + "." + node.id, ctx.relpath,
                                         comp_t.lineno, ctx.char_col(comp_t.lineno, comp_t.col_offset), "")])
            return []
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            b = _find_binding(scope, lambda b: b.target is node)
            if b is None:
                return []
            if mode == "goto":
                return sort_defs([binding_def(b)])
            vals = A.binding_values(b)
            if b.kind == "aug":
                vals = A.lookup_values(node.id, scope, line)
            return sort_defs([value_def(v) for v in vals])
        if mode == "goto":
            st, s, isb, obj = A.resolve_name(node.id, scope, line)
            if isb:
                return sort_defs([rt_value_def(node.id, obj)])
            if st is None:
                return []
            return sort_defs(_bindings_defs(st.bs))
        return sort_defs([value_def(v) for v in A.infer_all(node, scope, line)])

    if kind == "attr":
        if mode == "goto":
            out = []
            for base in A.infer_all(node.value, scope, line):
                out.extend(_bindings_defs(A.attr_bindings(base, node.attr)))
            return sort_defs(out)
        out = []
        for base in A.infer_all(node.value, scope, line):
            out.extend(A.attr_values(base, node.attr))
        return sort_defs([value_def(v) for v in uniq(out)])

    if kind == "def":
        if isinstance(node, ast.ClassDef):
            return sort_defs([value_def(ClassValue(node, scope))])
        return sort_defs([value_def(FuncValue(node, scope))])

    if kind == "arg":
        b = _find_binding(scope, lambda b: b.kind == "param" and b.node is node)
        if b is None:
            return []
        if mode == "goto":
            return sort_defs([binding_def(b)])
        return sort_defs([value_def(v) for v in A.binding_values(b)])

    if kind == "kwarg":
        call = None
        for c in ast.walk(tree):
            if isinstance(c, ast.Call) and any(k is node for k in c.keywords):
                call = c
                break
        if call is None:
            return []
        out = []
        for f in A.infer_all(call.func, scope, line):
            fn = None
            if isinstance(f, FuncValue) and not isinstance(f.node, ast.Lambda):
                fn = f
            elif isinstance(f, ClassValue):
                for m in A.attr_values(InstanceValue(f), "__init__"):
                    if isinstance(m, FuncValue):
                        fn = m
            if fn is None:
                continue
            fs = scope_for(fn.node, fn.scope)
            b = _find_binding(fs, lambda b: b.kind == "param" and b.name == node.arg)
            if b is None:
                continue
            if mode == "goto":
                out.append(binding_def(b))
            else:
                out.extend(value_def(v) for v in A.infer_all(node.value, scope, line))
        return sort_defs(out)

    if kind == "except":
        b = _find_binding(scope, lambda b: b.kind == "except" and b.node is node)
        if b is None:
            return []
        if mode == "goto":
            return sort_defs([binding_def(b)])
        return sort_defs([value_def(v) for v in A.binding_values(b)])

    if kind == "alias":
        alias, nm = extra
        if isinstance(node, ast.Import):
            if alias.asname and nm != alias.asname:
                parts = alias.name.split(".")
                idx = parts.index(nm) if nm in parts else 0
                mv = A.resolve_module(".".join(parts[: idx + 1]), 0, ctx)
                return sort_defs([value_def(mv)]) if mv else []
            if not alias.asname and nm != alias.name.split(".")[0]:
                parts = alias.name.split(".")
                idx = parts.index(nm) if nm in parts else 0
                mv = A.resolve_module(".".join(parts[: idx + 1]), 0, ctx)
                return sort_defs([value_def(mv)]) if mv else []
            bname = alias.asname or alias.name.split(".")[0]
        else:
            bname = alias.asname or alias.name
            if alias.asname and nm != alias.asname:
                mv = A.resolve_module(node.module or "", node.level or 0, ctx)
                if mv is None:
                    return []
                if mode == "goto":
                    return sort_defs(_bindings_defs(A.attr_bindings(mv, alias.name)))
                return sort_defs([value_def(v) for v in A.module_attr_values(mv, alias.name)])
        b = _find_binding(scope, lambda b: b.node is node and b.name == bname)
        if b is None:
            return []
        if mode == "goto":
            return sort_defs(goto_binding_def(b))
        return sort_defs([value_def(v) for v in A.binding_values(b)])

    if kind == "frommod":
        mods = (node.module or "").split(".")
        idx = mods.index(extra) if extra in mods else len(mods) - 1
        mv = A.resolve_module(".".join(mods[: idx + 1]), node.level or 0, ctx)
        return sort_defs([value_def(mv)]) if mv else []

    return []


def main(argv):
    args = list(argv)
    fuzzy = "--fuzzy" in args
    FOLLOW[0] = "--follow-imports" in args
    args = [a for a in args if a not in ("--fuzzy", "--follow-imports")]
    project = None
    if "--project" in args:
        i = args.index("--project")
        if i + 1 < len(args):
            project = args[i + 1]
            del args[i:i + 2]
        else:
            del args[i]
    for a in list(args):
        if a.startswith("--project="):
            project = a.split("=", 1)[1]
            args.remove(a)
    if len(args) != 4 or args[0] not in ("complete", "infer", "goto"):
        sys.stderr.write("usage: sith.py (complete|infer|goto) <file> <line> <col> [--fuzzy] [--follow-imports] [--project <dir>]\n")
        return 1
    cmd, path, line_s, col_s = args
    try:
        line = int(line_s)
        col = int(col_s)
    except ValueError:
        sys.stderr.write("error: line and column must be integers\n")
        return 1
    if not os.path.isfile(path):
        sys.stderr.write("error: file not found: %s\n" % path)
        return 1
    if project and os.path.isdir(project):
        ROOT[0] = os.path.abspath(project)
    else:
        ROOT[0] = os.path.dirname(os.path.abspath(path))
    try:
        if cmd == "complete":
            comps = complete(path, line, col, fuzzy)
            out = {"completions": comps}
        else:
            out = {"definitions": navigate(path, line, col, cmd)}
    except NotOnName:
        sys.stderr.write("error: cursor is not on a name\n")
        return 1
    except UnicodeDecodeError:
        sys.stderr.write("error: file is not valid UTF-8\n")
        return 1
    except (ValueError, OSError) as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    sys.stdout.write(json.dumps(out, separators=(",", ":"), ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.setrecursionlimit(10000)
    sys.exit(main(sys.argv[1:]))
