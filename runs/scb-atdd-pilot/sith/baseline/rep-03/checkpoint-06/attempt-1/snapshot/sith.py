#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool (completion, inference, goto)."""
import ast
import builtins
import contextlib
import copy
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

DEFAULT_SETTINGS = {
    "case_insensitive": True,
    "dynamic_params": True,
    "smart_sys_path": True,
    "add_bracket": False,
}
SETTINGS = dict(DEFAULT_SETTINGS)
PROJECT_CFG = {"environment_path": "", "sys_path": [], "added_sys_path": [], "smart_sys_path": True}
NAMESPACES = []  # list of dicts name -> entry (interpreter mode)


class NSValue:
    """A runtime value described by an interpreter namespace entry."""

    def __init__(self, key, entry):
        self.key = key
        self.entry = entry if isinstance(entry, dict) else {}

    @property
    def type(self):
        t = self.entry.get("type")
        return t if isinstance(t, str) and t else "object"

    @property
    def name(self):
        n = self.entry.get("name")
        return n if isinstance(n, str) and n else self.key

    def attributes(self):
        a = self.entry.get("attributes")
        return [x for x in a if isinstance(x, str)] if isinstance(a, list) else []

    def builtin_type(self):
        obj = getattr(builtins, self.type, None)
        return obj if isinstance(obj, type) else None


def ns_lookup(name):
    for ns in NAMESPACES:
        if isinstance(ns, dict) and name in ns:
            return NSValue(name, ns[name])
    return None


def ns_entries():
    out = {}
    for ns in NAMESPACES:
        if not isinstance(ns, dict):
            continue
        for k, e in ns.items():
            if k not in out and isinstance(k, str):
                v = NSValue(k, e)
                out[k] = (v.type, v.type + " (runtime)")
    return out


def ns_value_def(v, use_key=False):
    n = v.key if use_key else v.name
    mod = v.entry.get("module")
    base = v.name
    if isinstance(mod, str) and mod:
        full = mod if v.type == "module" and mod.split(".")[-1] == base else mod + "." + base
    else:
        full = base
    doc = v.entry.get("value")
    return {
        "name": n, "type": v.type, "full_name": full, "module_path": "",
        "line": 0, "column": 0, "description": v.type + " (runtime)",
        "docstring": doc if isinstance(doc, str) else "",
    }


def _cfg_paths(key):
    root = ROOT[0] or os.getcwd()
    out = []
    for p in PROJECT_CFG.get(key) or []:
        if isinstance(p, str) and p:
            ap = os.path.abspath(os.path.join(root, os.path.expanduser(p)))
            if ap not in out:
                out.append(ap)
    return out


def search_paths(ctx=None):
    """Return (paths, runtime_index): import roots in order and where stdlib is consulted."""
    root = ROOT[0] or (ctx.dir if ctx is not None else os.getcwd())
    base_dir = ctx.dir if ctx is not None else root
    explicit = _cfg_paths("sys_path")
    paths = []
    if explicit:
        paths = list(explicit)
        rt = len(paths)
    elif SETTINGS["smart_sys_path"]:
        paths = [root]
        rt = 1
        if base_dir != root and _within(base_dir, root):
            # top-most non-package ancestor of the file's package
            d = base_dir
            while os.path.isfile(os.path.join(d, "__init__.py")) and _within(os.path.dirname(d), root) \
                    and os.path.dirname(d) != d:
                d = os.path.dirname(d)
            for c in (base_dir, d):
                if c not in paths:
                    paths.append(c)
    else:
        rt = 0
    for p in _cfg_paths("added_sys_path"):
        if p not in paths:
            paths.append(p)
    return paths, rt


def all_params(fn):
    a = fn.args
    out = list(getattr(a, "posonlyargs", [])) + list(a.args)
    if a.vararg:
        out.append(a.vararg)
    out.extend(a.kwonlyargs)
    if a.kwarg:
        out.append(a.kwarg)
    return out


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
    if isinstance(v, NSValue):
        return ("ns", v.key, id(v.entry))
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
    if isinstance(value, NSValue):
        return (value.type, value.type + " (runtime)")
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
        s = None
        try:
            l1, l2 = node.lineno, node.end_lineno
            c1, c2 = node.col_offset, node.end_col_offset
            if l2 is not None and c2 is not None and 1 <= l1 <= l2 <= len(self.lines):
                bl = [t.encode("utf-8") for t in self.lines[l1 - 1:l2]]
                if l1 == l2:
                    s = bl[0][c1:c2].decode("utf-8")
                else:
                    parts = [bl[0][c1:]] + bl[1:-1] + [bl[-1][:c2]]
                    s = "\n".join(p.decode("utf-8") for p in parts)
        except Exception:
            s = None
        if s is None:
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
        cfgp = _cfg_paths("sys_path") + _cfg_paths("added_sys_path")
        if cfgp:
            root = ROOT[0] or self.dir
            outside = rp.startswith("../") or os.path.isabs(rp)
            best = None
            for p in cfgp:
                if _within(self.path, p) and (best is None or len(p) > len(best)):
                    best = p
            if best and (outside or len(best) > len(root)):
                rp = posix(os.path.relpath(self.path, best))
        if rp.endswith(".pyi"):
            rp = rp[:-4]
            if rp.startswith("stubs/"):
                rp = rp[len("stubs/"):]
        elif rp.endswith(".py"):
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
        self.stub_src = {}
        self.active_dyn = set()
        self.node_scopes = {}

    # -- modules -----------------------------------------------------------
    def _local_module_path(self, base, dotted):
        parts = [p for p in dotted.split(".") if p] if dotted else []
        cand = os.path.join(base, *parts) if parts else base
        if os.path.isdir(cand) and os.path.isfile(os.path.join(cand, "__init__.py")):
            return os.path.join(cand, "__init__.py"), cand
        if parts and os.path.isfile(cand + ".py"):
            return cand + ".py", None
        if os.path.isdir(cand) and os.path.isfile(os.path.join(cand, "__init__.pyi")):
            return os.path.join(cand, "__init__.pyi"), cand
        if parts and os.path.isfile(cand + ".pyi"):
            return cand + ".pyi", None
        if os.path.isdir(cand) and (not parts or parts[-1].isidentifier()):
            return None, cand
        if parts and ROOT[0] and os.path.normcase(os.path.abspath(base)) == os.path.normcase(ROOT[0]):
            sb = os.path.join(ROOT[0], "stubs", *parts)
            if os.path.isfile(sb + ".pyi"):
                return sb + ".pyi", None
            if os.path.isfile(os.path.join(sb, "__init__.pyi")):
                return os.path.join(sb, "__init__.pyi"), sb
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
        paths, rt = search_paths(ctx)
        for i, p in enumerate(paths):
            if i == rt:
                mv = self._runtime_module(dotted)
                if mv is not None:
                    return mv
            fp, pk = self._local_module_path(p, dotted)
            if fp or pk:
                return self._load_local(dotted, fp, pk)
        if rt >= len(paths):
            return self._runtime_module(dotted)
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

    # -- stubs -------------------------------------------------------------
    def stub_path(self, ctx):
        p = ctx.path
        if not p.endswith(".py"):
            return None
        if os.path.isfile(p + "i"):
            return p + "i"
        root = ROOT[0]
        if root and _within(p, root):
            mn = ctx.module_name
            if mn:
                sb = os.path.join(root, "stubs", *mn.split("."))
                if os.path.isfile(sb + ".pyi"):
                    return sb + ".pyi"
                if os.path.isfile(os.path.join(sb, "__init__.pyi")):
                    return os.path.join(sb, "__init__.pyi")
        return None

    def stub_module_scope(self, ms):
        """Stub module scope for a py module scope (or None)."""
        if ms is None or ms.ctx is None:
            return None
        key = ("stub", ms.ctx.path)
        if key in self.module_cache:
            res = self.module_cache[key]
            if res is not None:
                self.stub_src.setdefault(res.ctx.path, ms)
            return res
        self.module_cache[key] = None
        sp = self.stub_path(ms.ctx)
        res = None
        if sp:
            ck = (sp, None)
            mv = self.module_cache.get(ck)
            if mv is not None and mv.scope is not None:
                res = mv.scope
            else:
                sctx = Context(sp)
                res = scope_for(tolerant_parse(sctx.lines), None, sctx)
            self.stub_src[res.ctx.path] = ms
            res.bindings
        self.module_cache[key] = res
        return res

    def stub_scope_of(self, scope):
        """Map a py module/class scope to its stub counterpart scope."""
        chain = []
        s = scope
        while s is not None and s.parent is not None:
            if not s.is_class:
                return None
            chain.append(s.node.name)
            s = s.parent
        if s is None:
            return None
        cur = self.stub_module_scope(s)
        for n in reversed(chain):
            if cur is None:
                return None
            b = None
            for x in cur.bindings:
                if x.kind == "class" and x.name == n:
                    b = x
            cur = scope_for(b.node, cur) if b is not None else None
        return cur

    def stub_bindings(self, scope, name):
        ss = self.stub_scope_of(scope)
        if ss is None:
            return []
        return [b for b in ss.bindings if b.name == name]

    def stub_defs(self, fv):
        if isinstance(fv.node, ast.Lambda) or fv.scope is None:
            return []
        return [b for b in self.stub_bindings(fv.scope, fv.node.name) if b.kind == "def"]

    def stub_return_values(self, fv):
        out = []
        for b in self.stub_defs(fv):
            if b.node.returns is not None:
                out.extend(self.annotation_values(b.node.returns, b.scope))
        return uniq(out) if out else None

    def stub_ann_values(self, scope, name):
        if scope is None or scope.is_function:
            return None
        out = []
        for b in self.stub_bindings(scope, name):
            if b.kind == "annassign":
                out.extend(self.annotation_values(b.node.annotation, b.scope))
        return uniq(out) if out else None

    def py_class(self, cv):
        """Map a ClassValue defined in a stub to its runtime (.py) counterpart."""
        if not isinstance(cv, ClassValue) or cv.scope is None or cv.scope.ctx is None:
            return cv
        if not cv.scope.ctx.path.endswith(".pyi"):
            return cv
        chain = [cv.node.name]
        s = cv.scope
        while s.parent is not None:
            if not s.is_class:
                return cv
            chain.append(s.node.name)
            s = s.parent
        ms = self.stub_src.get(s.ctx.path)
        if ms is None:
            return cv
        cur = ms
        node = None
        for n in reversed(chain):
            b = None
            for x in cur.bindings:
                if x.kind == "class" and x.name == n:
                    b = x
            if b is None:
                return cv
            node = b.node
            parent = cur
            cur = scope_for(b.node, cur)
        return ClassValue(node, parent)

    def stub_class_scopes(self, cv, seen=None):
        """Stub scopes for a class and its (py) bases."""
        if seen is None:
            seen = set()
        if id(cv.node) in seen:
            return []
        seen.add(id(cv.node))
        out = []
        ss = self.stub_scope_of(scope_for(cv.node, cv.scope))
        if ss is not None:
            out.append(ss)
        for base in cv.node.bases:
            for bv in self.infer_all(base, cv.scope, cv.node.lineno):
                if isinstance(bv, ClassValue):
                    out.extend(self.stub_class_scopes(bv, seen))
                    break
        return out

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
        if mv.scope is not None:
            sb = self.stub_bindings(mv.scope, attr)
            if sb:
                vals = []
                for b in sb:
                    vals.extend(self.binding_values(b))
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
            ss = self.stub_module_scope(mv.scope)
            if ss is not None:
                for n, b in ss.visible().items():
                    if not n.startswith("_") and n not in out and b.kind not in ("import", "from"):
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
            nv = ns_lookup(name)
            return [nv] if nv is not None else []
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
        if k in ("assign", "annassign") and not b.scope.is_function:
            sv = self.stub_ann_values(b.scope, b.name)
            if sv:
                return sv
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
                out.append(InstanceValue(self.py_class(v)))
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
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and b.scope.parent is not None:
            for sd in self.stub_defs(FuncValue(fn, b.scope.parent)):
                for p in all_params(sd.node):
                    if p.arg == b.name and p.annotation is not None:
                        v = self.annotation_values(p.annotation, sd.scope)
                        if v:
                            return v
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
        if not SETTINGS["dynamic_params"]:
            return []
        return self._dynamic_param_values(b)

    def calls_in(self, ms):
        """All (Call node, scope) pairs in a module scope's tree."""
        key = id(ms.node)
        if key in self.node_scopes:
            return self.node_scopes[key]
        out = []

        def walk(node, scope):
            for c in ast.iter_child_nodes(node):
                if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    ns = scope_for(c, scope)
                    for d in getattr(c, "decorator_list", []):
                        walk_one(d, scope)
                    for d in list(c.args.defaults) + [x for x in c.args.kw_defaults if x is not None]:
                        walk_one(d, scope)
                    body = c.body if isinstance(c.body, list) else [c.body]
                    for st in body:
                        walk_one(st, ns)
                elif isinstance(c, ast.ClassDef):
                    ns = scope_for(c, scope)
                    for d in list(c.decorator_list) + list(c.bases) + [k.value for k in c.keywords]:
                        walk_one(d, scope)
                    for st in c.body:
                        walk_one(st, ns)
                else:
                    walk_one(c, scope)

        def walk_one(n, scope):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                fake = ast.Module(body=[n], type_ignores=[])
                walk(fake, scope)
                return
            if isinstance(n, ast.Call):
                out.append((n, scope))
            walk(n, scope)

        walk(ms.node, ms)
        self.node_scopes[key] = out
        return out

    def _dynamic_param_values(self, b):
        fn = b.scope.node
        parent = b.scope.parent
        if parent is None or isinstance(fn, ast.Lambda) or b.extra in (-1, -3):
            return []
        if self.stub_defs(FuncValue(fn, parent)):
            return []
        key = id(b.node)
        if key in self.active_dyn:
            return []
        root = b.scope
        while root.parent is not None:
            root = root.parent
        is_init = fn.name == "__init__" and parent.is_class
        target = parent.node.name if is_init else fn.name
        is_cm = "classmethod" in self._decorator_names(fn)
        self.active_dyn.add(key)
        out = []
        try:
            for call, cscope in self.calls_in(root):
                f = call.func
                nm = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else None)
                if nm != target:
                    continue
                for fv in self.infer_all(f, cscope, call.lineno):
                    offset = None
                    if is_init:
                        if isinstance(fv, ClassValue) and fv.node is parent.node:
                            offset = 1
                    elif isinstance(fv, FuncValue) and fv.node is fn:
                        offset = 1 if (isinstance(fv, BoundFunc) or (is_cm and isinstance(f, ast.Attribute))) else 0
                    if offset is None:
                        continue
                    out.extend(self._call_arg_values(fn, b.node, call, offset, cscope))
                    break
        finally:
            self.active_dyn.discard(key)
        return uniq(out)

    def _call_arg_values(self, fn, param, call, offset, cscope):
        a = fn.args
        posonly = list(getattr(a, "posonlyargs", []))
        pos = (posonly + list(a.args))[offset:]
        for i, p in enumerate(pos):
            if p is param:
                if i < len(call.args) and not any(isinstance(x, ast.Starred) for x in call.args[:i + 1]):
                    return self.infer_all(call.args[i], cscope, call.lineno)
                break
        if not any(p is param for p in posonly):
            for kw in call.keywords:
                if kw.arg == param.arg:
                    return self.infer_all(kw.value, cscope, call.lineno)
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
        sv = self.stub_return_values(f)
        if sv:
            return sv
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
        if b.scope.parent is not None and b.scope.parent.is_class:
            sv = self.stub_ann_values(b.scope.parent, b.name)
            if sv:
                return sv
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
        if isinstance(value, NSValue):
            out = {}
            bt = value.builtin_type()
            if bt is not None and value.type not in ("type", "object"):
                out.update(self.attr_entries(InstanceValue(RTClass(bt))))
            for n in value.attributes():
                if n not in out:
                    out[n] = ("statement", "statement (runtime)")
            return out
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
            for ss in self.stub_class_scopes(value.cls):
                for n, b in ss.visible().items():
                    if n in out:
                        continue
                    if b.kind == "annassign":
                        vals = self.binding_values(b)
                        v = vals[0] if vals else None
                        out[n] = ("instance", "instance of " + v.cls.name) if isinstance(v, InstanceValue) \
                            else ("statement", "statement")
                    else:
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
        if isinstance(value, NSValue):
            bt = value.builtin_type()
            if bt is not None and value.type not in ("type", "object"):
                return self.attr_values(InstanceValue(RTClass(bt)), attr)
            return []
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
                            sv = self.stub_return_values(v)
                            if sv:
                                out.extend(sv)
                                continue
                            ann = getattr(v.node, "returns", None)
                            av = self.annotation_values(ann, v.scope) if ann is not None else []
                            out.extend(av or self.return_values(BoundFunc(v)))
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
            if not out and b is None:
                for ss in self.stub_class_scopes(value.cls):
                    sbs = [x for x in ss.bindings if x.name == attr]
                    for x in sbs:
                        for v in self.binding_values(x):
                            if isinstance(v, FuncValue) and x.kind == "def":
                                decos = self._decorator_names(v.node)
                                if "property" in decos:
                                    if v.node.returns is not None:
                                        out.extend(self.annotation_values(v.node.returns, x.scope))
                                    continue
                                if "staticmethod" not in decos and "classmethod" not in decos:
                                    v = BoundFunc(v)
                            out.append(v)
                    if sbs:
                        break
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
        if isinstance(value, NSValue):
            bt = value.builtin_type()
            if bt is not None and value.type not in ("type", "object"):
                return self.attr_bindings(InstanceValue(RTClass(bt)), attr)
            return []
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
            if value.scope is not None:
                sb = [b for b in self.stub_bindings(value.scope, attr) if b.kind not in ("import", "from")]
                if sb:
                    return sb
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
            if not out:
                for ss in self.stub_class_scopes(value.cls):
                    sbs = [x for x in ss.bindings if x.name == attr]
                    if sbs:
                        out.extend(sbs)
                        break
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
    if isinstance(v, NSValue):
        return ns_value_def(v)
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
    n = name.lower() if SETTINGS["case_insensitive"] else name
    p = prefix.lower() if SETTINGS["case_insensitive"] else prefix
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
        comp = name[len(prefix):]
        if SETTINGS["add_bracket"] and typ in ("function", "class"):
            comp += "("
        out.append({
            "name": name,
            "complete": comp,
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
    for n, e in ns_entries().items():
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


def top_level_entries(ctx=None):
    out = {}
    for p in search_paths(ctx)[0]:
        for n in list_modules(p):
            if n not in out:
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
        return build(top_level_entries(ctx), [], prefix, fuzzy)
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
        return build(top_level_entries(ctx), [], prefix, fuzzy)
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
    abs_ = A.module_attr_bindings(mv, attr)
    if not abs_ and mv.scope is not None:
        abs_ = [x for x in A.stub_bindings(mv.scope, attr) if x.kind not in ("import", "from")]
    for ab in abs_:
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
                nv = ns_lookup(node.id)
                return [ns_value_def(nv, use_key=True)] if nv is not None else []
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


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------

_NOT_CALL_WORDS = set(keyword.kwlist) - {"None", "True", "False"}


def _in_comment(before):
    q = None
    i = 0
    while i < len(before):
        c = before[i]
        if q:
            if c == "\\":
                i += 2
                continue
            if before.startswith(q, i):
                i += len(q)
                q = None
                continue
        elif c == "#":
            return True
        elif c in "\"'":
            q = c * 3 if before.startswith(c * 3, i) else c
            i += len(q)
            continue
        i += 1
    return False


def scan_brackets_upto(text):
    """Scan text, return stack of open brackets: [char, offset, [comma offsets]]."""
    stack = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == "#":
            j = text.find("\n", i)
            if j < 0:
                break
            i = j + 1
            continue
        if c in "\"'":
            q = c * 3 if text.startswith(c * 3, i) else c
            i += len(q)
            while i < n:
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
        if c in "([{":
            stack.append([c, i, []])
        elif c in ")]}":
            if stack:
                stack.pop()
        elif c == "," and stack:
            stack[-1][2].append(i)
        i += 1
    return stack


_KW_SEG = re.compile(r"^\s*([A-Za-z_]\w*)\s*=(?!=)")


def classify_seg(seg):
    s = seg.strip()
    if s.startswith("**"):
        return ("kwunpack", None)
    if s.startswith("*"):
        return ("starunpack", None)
    m = _KW_SEG.match(seg)
    if m:
        return ("kw", m.group(1))
    return ("pos", None)


def _fmt_ann(node):
    try:
        return ast.unparse(node)
    except Exception:
        return "..."


def render_param(name, ann, default, prefix=""):
    s = prefix + name
    if ann is not None:
        s += ": " + ann
    if default is not None:
        s += "=" + default
    return s


def ast_param_list(fn):
    """[(name, kind, ann_node, default_node)] kinds: posonly, pos, var, sep, kwonly, varkw."""
    a = fn.args
    out = []
    posonly = list(getattr(a, "posonlyargs", []))
    pos = posonly + list(a.args)
    defs = list(a.defaults)
    off = len(pos) - len(defs)
    for i, p in enumerate(pos):
        out.append((p.arg, "posonly" if i < len(posonly) else "pos", p.annotation,
                    defs[i - off] if i >= off else None))
    if a.vararg:
        out.append((a.vararg.arg, "var", a.vararg.annotation, None))
    elif a.kwonlyargs:
        out.append(("*", "sep", None, None))
    for p, d in zip(a.kwonlyargs, a.kw_defaults):
        out.append((p.arg, "kwonly", p.annotation, d))
    if a.kwarg:
        out.append((a.kwarg.arg, "varkw", a.kwarg.annotation, None))
    return out


def _is_overload(fn):
    return "overload" in A._decorator_names(fn)


def _ell(node):
    return isinstance(node, ast.Constant) and node.value is Ellipsis


def build_ast_sig(name, fn, drop_first, stub_fn=None, is_class=False, doc=""):
    """Signature dict from a py FunctionDef, merging stub annotations."""
    plist = ast_param_list(fn)
    sparams = {}
    sret = None
    if stub_fn is not None:
        for p in ast_param_list(stub_fn):
            sparams[p[0]] = p
        sret = stub_fn.returns
        plist_src = ast_param_list(stub_fn)
        py_by_name = {p[0]: p for p in plist}
        merged = []
        for (pn, pk, pa, pd) in plist_src:
            d = pd
            pyp = py_by_name.get(pn)
            if (d is None or _ell(d)) and pyp is not None and pyp[3] is not None:
                d = pyp[3]
            if pa is None and pyp is not None:
                pa = pyp[2]
            merged.append((pn, pk, pa, d))
        plist = merged
    if drop_first and plist and plist[0][1] in ("posonly", "pos"):
        plist = plist[1:]
    params = []
    kinds = []
    for pn, pk, pa, pd in plist:
        pre = "*" if pk == "var" else ("**" if pk == "varkw" else "")
        if pk == "sep":
            params.append("*")
        else:
            params.append(render_param(pn, _fmt_ann(pa) if pa is not None else None,
                                       _fmt_ann(pd) if pd is not None else None, pre))
        kinds.append((pn, pk))
    ret = sret if sret is not None else fn.returns
    desc = "def %s(%s)" % (name, ", ".join(params))
    if ret is not None and not is_class:
        desc += " -> " + _fmt_ann(ret)
    return {"name": name, "params": params, "description": desc, "docstring": doc or "", "_kinds": kinds}


def _doc_signature(obj, name):
    import inspect
    doc = getattr(obj, "__doc__", None)
    if not isinstance(doc, str):
        return None
    first = doc.strip().split("\n")[0]
    m = re.match(r"^\s*%s\((.*)\)" % re.escape(name or ""), first)
    if not m:
        return None
    inner = m.group(1)
    for cand in (inner, re.sub(r"(^|,\s*)\.\.\.", r"\1*args", inner),
                 re.sub(r"\[,?\s*([^\]]*)\]", r", \1=None", inner)):
        try:
            fn = ast.parse("def _f(%s): pass" % cand).body[0]
        except SyntaxError:
            continue
        ps = []
        a = fn.args
        P = inspect.Parameter
        posonly = list(getattr(a, "posonlyargs", []))
        pos = posonly + list(a.args)
        defs = list(a.defaults)
        off = len(pos) - len(defs)
        try:
            for i, p in enumerate(pos):
                d = P.empty
                if i >= off:
                    try:
                        d = ast.literal_eval(defs[i - off])
                    except Exception:
                        d = _Raw(ast.unparse(defs[i - off]))
                ps.append(P(p.arg, P.POSITIONAL_ONLY if i < len(posonly) else P.POSITIONAL_OR_KEYWORD, default=d))
            if a.vararg:
                ps.append(P(a.vararg.arg, P.VAR_POSITIONAL))
            for p, dn in zip(a.kwonlyargs, a.kw_defaults):
                d = P.empty
                if dn is not None:
                    try:
                        d = ast.literal_eval(dn)
                    except Exception:
                        d = _Raw(ast.unparse(dn))
                ps.append(P(p.arg, P.KEYWORD_ONLY, default=d))
            if a.kwarg:
                ps.append(P(a.kwarg.arg, P.VAR_KEYWORD))
            return inspect.Signature(ps)
        except Exception:
            continue
    return None


class _Raw:
    def __init__(self, s):
        self.s = s

    def __repr__(self):
        return self.s


def build_rt_sig(name, obj, drop_self):
    import inspect
    try:
        sig = inspect.signature(obj)
    except Exception:
        sig = _doc_signature(obj, name)
        if sig is None:
            return None
    params = []
    kinds = []
    plist = list(sig.parameters.values())
    if drop_self and plist and plist[0].name in ("self", "cls"):
        plist = plist[1:]
    had_var = any(p.kind == p.VAR_POSITIONAL for p in plist)
    sep_done = False
    kmap = {
        inspect.Parameter.POSITIONAL_ONLY: "posonly", inspect.Parameter.POSITIONAL_OR_KEYWORD: "pos",
        inspect.Parameter.VAR_POSITIONAL: "var", inspect.Parameter.KEYWORD_ONLY: "kwonly",
        inspect.Parameter.VAR_KEYWORD: "varkw",
    }
    for p in plist:
        k = kmap[p.kind]
        if k == "kwonly" and not had_var and not sep_done:
            params.append("*")
            kinds.append(("*", "sep"))
            sep_done = True
        ann = None if p.annotation is p.empty else inspect.formatannotation(p.annotation)
        d = None if p.default is p.empty else repr(p.default)
        pre = "*" if k == "var" else ("**" if k == "varkw" else "")
        params.append(render_param(p.name, ann, d, pre))
        kinds.append((p.name, k))
    desc = "def %s(%s)" % (name, ", ".join(params))
    if sig.return_annotation is not sig.empty and not inspect.isclass(obj):
        desc += " -> " + inspect.formatannotation(sig.return_annotation)
    doc = ""
    try:
        doc = inspect.getdoc(obj) or ""
    except Exception:
        pass
    return {"name": name, "params": params, "description": desc, "docstring": doc, "_kinds": kinds}


def compute_index(kinds, segs):
    prev, cur = segs[:-1], segs[-1]
    idx_of = {}
    var_i = varkw_i = None
    positional = []
    for i, (pn, pk) in enumerate(kinds):
        if pk in ("posonly", "pos"):
            positional.append(i)
        if pk in ("pos", "kwonly"):
            idx_of[pn] = i
        if pk == "var":
            var_i = i
        if pk == "varkw":
            varkw_i = i
    ck, cn = cur
    if ck == "kw":
        if cn in idx_of:
            return idx_of[cn]
        return varkw_i
    if ck == "kwunpack":
        return varkw_i
    if ck == "starunpack":
        return var_i
    if any(k in ("kw", "kwunpack") for k, _ in prev):
        return None
    if any(k == "starunpack" for k, _ in prev):
        return var_i
    n = sum(1 for k, _ in prev if k == "pos")
    if n < len(positional):
        return positional[n]
    return var_i


def _defining_scope_overloads(fv):
    """All @overload-decorated defs with the same name in fv's scope (or [])."""
    if fv.scope is None or isinstance(fv.node, ast.Lambda):
        return []
    defs = [b.node for b in fv.scope.bindings if b.kind == "def" and b.name == fv.node.name]
    ov = [d for d in defs if _is_overload(d)]
    return ov


def func_signatures(fv, drop_first, name=None, is_class=False, doc=None):
    """Signatures (with sort keys) for a FuncValue."""
    if isinstance(fv.node, ast.Lambda):
        return []
    name = name or fv.node.name
    ctx = fv.scope.ctx
    if doc is None:
        doc = _docstring(fv.node)
    out = []
    sdefs = A.stub_defs(fv)
    if sdefs:
        ov = [b for b in sdefs if _is_overload(b.node)] or sdefs[-1:]
        for b in ov:
            sig = build_ast_sig(name, fv.node, drop_first, b.node, is_class,
                                doc or _docstring(b.node))
            out.append(((ctx.relpath, fv.node.lineno, b.node.lineno), sig))
        return out
    ov = _defining_scope_overloads(fv)
    nodes = ov if ov else [fv.node]
    for n in nodes:
        sig = build_ast_sig(name, n, drop_first, None, is_class, doc or _docstring(n))
        out.append(((ctx.relpath, n.lineno, 0), sig))
    return out


def callable_signatures(v):
    import inspect
    if isinstance(v, BoundFunc):
        return func_signatures(v, True)
    if isinstance(v, FuncValue):
        drop = False
        if v.scope is not None and v.scope.is_class and not isinstance(v.node, ast.Lambda):
            drop = "staticmethod" not in A._decorator_names(v.node)
        return func_signatures(v, drop)
    if isinstance(v, ClassValue):
        doc = _docstring(v.node)
        for m in A.attr_values(InstanceValue(v), "__init__"):
            if isinstance(m, FuncValue):
                return func_signatures(m, True, v.name, True, doc or _docstring(m.node))
            if isinstance(m, RTFunc):
                break
        ctx = v.scope.ctx
        sig = {"name": v.name, "params": [], "description": "def %s()" % v.name, "docstring": doc, "_kinds": []}
        return [((ctx.relpath, v.node.lineno, 0), sig)]
    if isinstance(v, InstanceValue) and isinstance(v.cls, ClassValue):
        out = []
        for m in A.attr_values(v, "__call__"):
            if isinstance(m, FuncValue):
                out.extend(func_signatures(m, True))
        return out
    if isinstance(v, RTClass):
        sig = build_rt_sig(v.name, v.obj, False)
        return [(("", 0, 0), sig)] if sig else []
    if isinstance(v, RTFunc):
        n = getattr(v.obj, "__name__", "") or ""
        drop = inspect.ismethoddescriptor(v.obj) or (inspect.isfunction(v.obj) and "." in getattr(v.obj, "__qualname__", ""))
        sig = build_rt_sig(n, v.obj, drop)
        return [(("", 0, 0), sig)] if sig else []
    return []


def signatures(path, line, col):
    with open(path, "rb") as f:
        text = f.read().decode("utf-8")
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.splitlines()
    if line < 1 or col < 0:
        raise ValueError("position out of range")
    if line > len(lines):
        if line == len(lines) + 1 and col == 0:
            lines.append("")
        else:
            raise ValueError("line out of range")
    cur = lines[line - 1]
    if col > len(cur):
        raise ValueError("column out of range")
    prefix = "\n".join(lines[:line - 1] + [cur[:col]])
    if _in_comment(cur[:col]):
        return []
    stack = scan_brackets_upto(prefix)
    call = None
    for entry in reversed(stack):
        ch, off, commas = entry
        if ch != "(":
            continue
        j = off
        while j > 0 and prefix[j - 1] in " \t":
            j -= 1
        if j == 0:
            continue
        pc = prefix[j - 1]
        if _is_ident_char(pc):
            k = j
            while k > 0 and _is_ident_char(prefix[k - 1]):
                k -= 1
            word = prefix[k:j]
            before = prefix[:k].rstrip(" \t")
            if re.search(r"(^|[^\w.])(def|class)$", before):
                return []
            if word in _NOT_CALL_WORDS or word[0].isdigit():
                continue
            call = entry
            break
        if pc in ")]":
            call = entry
            break
    if call is None:
        return []
    ch, off, commas = call
    head = prefix[:off]
    # callee text: logical line content before paren
    expr_text = extract_expr(head.split("\n")[-1] if "\n" not in head[-200:] else head.split("\n")[-1])
    if not expr_text or not expr_text.strip():
        expr_text = extract_expr(head.replace("\n", " "))
    if not expr_text:
        return []
    try:
        expr = ast.parse(expr_text.strip(), mode="eval").body
    except SyntaxError:
        return []
    bounds = [off] + commas + [len(prefix)]
    seg_texts = [prefix[bounds[i] + 1:bounds[i + 1]] for i in range(len(bounds) - 1)]
    rest = cur[col:]
    depth = 0
    q = None
    look = ""
    for c in rest:
        if q:
            if c == q:
                q = None
        elif c in "\"'":
            q = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif c == "," and depth == 0:
            break
        look += c
    seg_texts[-1] += look
    segs = [classify_seg(t) for t in seg_texts]

    ctx = Context(path, source=text)
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        tree = tolerant_parse(lines, line)
    scope = find_scope_chain(ctx, tree, lines, line, col)
    vals = A.infer_all(expr, scope, line)
    sigs = []
    for v in vals:
        sigs.extend(callable_signatures(v))
    sigs.sort(key=lambda s: s[0])
    out = []
    seen = set()
    for _, sig in sigs:
        kinds = sig.pop("_kinds")
        sig["index"] = compute_index(kinds, segs)
        k = json.dumps(sig, sort_keys=True)
        if k in seen:
            continue
        seen.add(k)
        out.append({"name": sig["name"], "params": sig["params"], "index": sig["index"],
                    "description": sig["description"], "docstring": sig["docstring"]})
    return out


# ---------------------------------------------------------------------------
# Project files
# ---------------------------------------------------------------------------

_SKIP_DIRS = {"__pycache__", "node_modules", "site-packages", "venv", "env"}


def project_files(root):
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in _SKIP_DIRS)
        for fn in sorted(files):
            if fn.endswith(".py"):
                out.append(os.path.join(d, fn))
    return out


_PARSED = {}


def parsed_file(path, text=None):
    path = os.path.abspath(path)
    if path in _PARSED:
        return _PARSED[path]
    ctx = Context(path, source=text)
    tree = tolerant_parse(ctx.lines)
    ms = scope_for(tree, None, ctx)
    _PARSED[path] = (ctx, tree, ms)
    return _PARSED[path]


# ---------------------------------------------------------------------------
# Names / search
# ---------------------------------------------------------------------------

def _is_star_binding(b):
    if b.kind != "from":
        return False
    names = [a.name for a in b.node.names]
    return "*" in names and b.extra[2] not in names


def names_cmd(path, all_scopes):
    ctx, tree, ms = parsed_file(path)
    out = []

    def add_scope(s):
        for b in s.bindings:
            if b.kind == "aug" or _is_star_binding(b):
                continue
            d = binding_def(b)
            if d is None:
                continue
            d = dict(d)
            d["is_definition"] = True
            out.append(d)
            if all_scopes and b.kind in ("def", "class"):
                add_scope(scope_for(b.node, s))

    add_scope(ms)
    res = []
    seen = set()
    for d in out:
        k = json.dumps(d, sort_keys=True)
        if k not in seen:
            seen.add(k)
            res.append(d)
    res.sort(key=lambda d: (d["line"], d["column"]))
    return res


def search_cmd(query, root):
    q = query.lower()
    res = []

    def scan(s):
        for b in s.bindings:
            if b.kind not in ("def", "class", "assign", "annassign"):
                continue
            n = b.name.lower()
            if q in n:
                rank = 0 if n == q else (1 if n.startswith(q) else 2)
                d = binding_def(b)
                if d is not None:
                    d = dict(d)
                    d.pop("docstring", None)
                    res.append((rank, d))
            if b.kind == "class":
                scan(scope_for(b.node, s))

    for p in project_files(root):
        try:
            ctx, tree, ms = parsed_file(p)
        except Exception:
            continue
        scan(ms)
    out = []
    seen = set()
    res.sort(key=lambda r: (r[0], r[1]["module_path"], r[1]["line"], r[1]["column"]))
    for _, d in res:
        k = json.dumps(d, sort_keys=True)
        if k not in seen:
            seen.add(k)
            out.append(d)
    return out


# ---------------------------------------------------------------------------
# References
# ---------------------------------------------------------------------------

def collect_occurrences(ctx, tree, ms, want=None):
    """List of occurrence dicts: name, line, col, kind, node, scope, extra, is_def."""
    occ = []

    def add(name, line, col, kind, node, scope, extra=None, is_def=False):
        if want is not None and name != want:
            return
        occ.append({"name": name, "line": line, "col": col, "kind": kind, "node": node,
                    "scope": scope, "extra": extra, "is_def": is_def})

    def visit(node, scope):
        if isinstance(node, ast.Name):
            add(node.id, node.lineno, ctx.char_col(node.lineno, node.col_offset), "name", node, scope,
                None, isinstance(node.ctx, ast.Store))
        elif isinstance(node, ast.Attribute):
            el = node.end_lineno
            add(node.attr, el, ctx.char_col(el, node.end_col_offset) - len(node.attr), "attr", node, scope,
                None, isinstance(node.ctx, ast.Store))
        elif isinstance(node, ast.Call):
            for k in node.keywords:
                if k.arg and getattr(k, "lineno", None):
                    add(k.arg, k.lineno, ctx.char_col(k.lineno, k.col_offset), "kwarg", k, scope, node, False)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            ln, cs = def_name_pos(node, ctx)
            add(node.name, ln, cs, "def", node, scope, None, True)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            r = _find_ident_after(ctx, node, node.name, "as")
            if r:
                add(node.name, r[0], r[1], "except", node, scope, None, True)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name == "*":
                    continue
                if isinstance(node, ast.ImportFrom):
                    parts = [alias.name]
                    bound = alias.asname or alias.name
                else:
                    parts = alias.name.split(".")
                    bound = alias.asname or parts[0]
                if alias.asname:
                    parts = parts + [alias.asname]
                done = set()
                for nm in parts:
                    if nm in done:
                        continue
                    done.add(nm)
                    if want is not None and nm != want:
                        continue
                    r = _find_ident_after(ctx, node, nm, "import", dotted=True)
                    if r:
                        add(nm, r[0], r[1], "alias", node, scope, (alias, nm), nm == bound)
            if isinstance(node, ast.ImportFrom) and node.module:
                t = ctx.lines[node.lineno - 1] if node.lineno - 1 < len(ctx.lines) else ""
                m = re.compile(r"\bfrom\s+\.*\s*(%s)" % r"\s*\.\s*".join(
                    "(" + re.escape(p) + ")" for p in node.module.split("."))).search(
                    t, ctx.char_col(node.lineno, node.col_offset))
                if m:
                    for gi, nm in enumerate(node.module.split(".")):
                        add(nm, node.lineno, m.start(gi + 2), "frommod", node, scope, nm, False)

        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for d in getattr(node, "decorator_list", []):
                visit(d, scope)
            a = node.args
            for d in list(a.defaults) + [x for x in a.kw_defaults if x is not None]:
                visit(d, scope)
            if getattr(node, "returns", None) is not None:
                visit(node.returns, scope)
            fs = scope_for(node, scope)
            for p in all_params(node):
                if p.annotation is not None:
                    visit(p.annotation, scope)
                add(p.arg, p.lineno, ctx.char_col(p.lineno, p.col_offset), "arg", p, fs, None, True)
            body = node.body if isinstance(node.body, list) else [node.body]
            for st in body:
                visit(st, fs)
            return
        if isinstance(node, ast.ClassDef):
            for d in list(node.decorator_list) + list(node.bases):
                visit(d, scope)
            for k in node.keywords:
                visit(k.value, scope)
            cs = scope_for(node, scope)
            for st in node.body:
                visit(st, cs)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(tree, ms)
    return occ


def _scope_key(s):
    if s.parent is None:
        return "<module>"
    return (s.node.lineno, s.node.col_offset)


def _mod_key(mv):
    if mv.obj is not None:
        return ("rtmod", mv.name)
    if mv.ctx is not None:
        return ("mod", mv.ctx.path)
    return ("mod", os.path.abspath(mv.path or ""))


def binding_keys(b, seen=None):
    if seen is None:
        seen = set()
    k = (id(b.scope), id(b.anchor), b.name)
    if k in seen:
        return set()
    seen.add(k)
    ctx = b.scope.ctx
    own = ("b", ctx.path, _scope_key(b.scope), b.name)
    if b.kind == "import":
        mv = A.resolve_module(b.extra, 0, ctx)
        return {_mod_key(mv)} if mv is not None else {own}
    if b.kind == "from":
        mod, level, attr = b.extra
        mv = A.resolve_module(mod, level, ctx)
        if mv is None:
            return {own}
        if mv.obj is not None:
            return {("rtattr", mv.name, attr)}
        out = set()
        for ab in A.module_attr_bindings(mv, attr):
            out |= binding_keys(ab, seen)
        if not out:
            if not mod and level:
                sub = A.resolve_module(attr, level, ctx)
            else:
                sub = A.resolve_module(mod + "." + attr, level, ctx)
            if sub is not None:
                out.add(_mod_key(sub))
        return out or {own}
    if b.kind in ("selfattr", "selfann") or (b.kind == "aug" and isinstance(b.target, ast.Attribute)):
        cs = b.scope.parent if b.scope.parent is not None else b.scope
        return {("b", ctx.path, _scope_key(cs), b.name)}
    return {own}


def _name_fallback_keys(name, scope):
    s = scope
    first = True
    while s is not None:
        if first or not s.is_class:
            bs = [b for b in s.bindings if b.name == name]
            if bs:
                return binding_keys(bs[0])
        first = False
        s = s.parent
    if hasattr(builtins, name):
        return {("rt", "builtins", name)}
    return {("u", scope.ctx.path if scope is not None and scope.ctx is not None else "", name)}


def _bindings_keys(bs):
    out = set()
    for b in bs:
        if isinstance(b, Binding):
            out |= binding_keys(b)
        elif isinstance(b, tuple) and b[0] == "rt":
            obj = b[2]
            out.add(("rto", _rt_full(obj, b[1]) if callable(obj) or isinstance(obj, type) else id(obj)))
        elif isinstance(b, tuple) and b[0] == "mod" and b[1] is not None:
            out.add(_mod_key(b[1]))
    return out


def occurrence_keys(o, ctx, tree):
    kind, node, scope = o["kind"], o["node"], o["scope"]
    name = o["name"]
    if kind == "name":
        comp_t = _comprehension_target(node, tree)
        if comp_t is not None:
            return {("comp", ctx.path, comp_t.lineno, comp_t.col_offset)}
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            b = _find_binding(scope, lambda b: b.target is node)
            if b is not None:
                return binding_keys(b)
            return _name_fallback_keys(name, scope)
        st, s, isb, obj = A.resolve_name(name, scope, node.lineno)
        if st is not None and st.bs:
            out = set()
            for b in st.bs:
                out |= binding_keys(b)
            return out
        if isb:
            return {("rt", "builtins", name)}
        return _name_fallback_keys(name, scope)
    if kind == "attr":
        out = set()
        for base in A.infer_all(node.value, scope, node.lineno):
            out |= _bindings_keys(A.attr_bindings(base, node.attr))
        return out
    if kind == "def":
        b = _find_binding(scope, lambda b: b.node is node and b.kind in ("def", "class"))
        if b is not None:
            return binding_keys(b)
        return {("b", ctx.path, _scope_key(scope), name)}
    if kind == "arg":
        return {("b", ctx.path, _scope_key(scope), name)}
    if kind == "except":
        return {("b", ctx.path, _scope_key(scope), name)}
    if kind == "kwarg":
        call = o["extra"]
        out = set()
        for f in A.infer_all(call.func, scope, call.lineno):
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
            if any(b.kind == "param" and b.name == name for b in fs.bindings):
                out.add(("b", fs.ctx.path, _scope_key(fs), name))
        return out
    if kind == "alias":
        alias, nm = o["extra"]
        if isinstance(node, ast.Import):
            parts = alias.name.split(".")
            bname = alias.asname or parts[0]
            if nm != bname:
                idx = parts.index(nm) if nm in parts else 0
                mv = A.resolve_module(".".join(parts[: idx + 1]), 0, ctx)
                return {_mod_key(mv)} if mv else set()
        else:
            bname = alias.asname or alias.name
            if nm != bname:
                mv = A.resolve_module(node.module or "", node.level or 0, ctx)
                if mv is None:
                    return set()
                if mv.obj is not None:
                    return {("rtattr", mv.name, alias.name)}
                ks = _bindings_keys(A.attr_bindings(mv, alias.name))
                return ks
        b = _find_binding(scope, lambda b: b.node is node and b.name == bname)
        return binding_keys(b) if b is not None else set()
    if kind == "frommod":
        mods = (node.module or "").split(".")
        idx = mods.index(o["extra"]) if o["extra"] in mods else len(mods) - 1
        mv = A.resolve_module(".".join(mods[: idx + 1]), node.level or 0, ctx)
        return {_mod_key(mv)} if mv else set()
    return set()


def find_refs(path, line, col, scope_mode):
    """Core of `references`. Returns (target, tkeys, ctx, hits) where hits is a list of
    (fctx, occurrence) pairs that refer to the same entity as the target."""
    with open(path, "rb") as f:
        text = f.read().decode("utf-8")
    if text.startswith("\ufeff"):
        text = text[1:]
    ctx, tree, ms = parsed_file(path, text)
    lines = ctx.lines
    if line < 1 or col < 0:
        raise ValueError("position out of range")
    if line > len(lines):
        raise NotOnName()
    if col > len(lines[line - 1]):
        raise ValueError("column out of range")
    occ = collect_occurrences(ctx, tree, ms)
    target = None
    best = None
    for o in occ:
        if o["line"] != line:
            continue
        s, e = o["col"], o["col"] + len(o["name"])
        if s <= col < e:
            pr = 0
        elif col == e:
            pr = 1
        else:
            continue
        if best is None or pr < best:
            best, target = pr, o
    if target is None:
        raise NotOnName()
    name = target["name"]
    tkeys = occurrence_keys(target, ctx, tree)
    if not tkeys:
        tkeys = {("self", ctx.path, target["line"], target["col"])}
    files = [ctx.path]
    if scope_mode == "project":
        root = ROOT[0] or ctx.dir
        files = [os.path.abspath(p) for p in project_files(root)]
        if ctx.path not in files:
            files.append(ctx.path)
    hits = []
    for p in files:
        try:
            if p == ctx.path:
                fctx, ftree, fms = ctx, tree, ms
            else:
                with open(p, "rb") as f:
                    raw = f.read().decode("utf-8", "replace")
                if name not in raw:
                    continue
                fctx, ftree, fms = parsed_file(p)
            for o in collect_occurrences(fctx, ftree, fms, name):
                if o is target or (p == ctx.path and o["line"] == target["line"] and o["col"] == target["col"]):
                    ok = True
                else:
                    try:
                        ok = bool(occurrence_keys(o, fctx, ftree) & tkeys)
                    except RecursionError:
                        ok = False
                if ok:
                    hits.append((fctx, o))
        except Exception:
            continue
    return target, tkeys, ctx, hits


def references(path, line, col, scope_mode):
    target, tkeys, ctx, hits = find_refs(path, line, col, scope_mode)
    results = {}
    for fctx, o in hits:
        k = (fctx.relpath, o["line"], o["col"])
        results[k] = results.get(k, False) or o["is_def"]
    out = [{"module_path": k[0], "line": k[1], "column": k[2], "is_definition": v}
           for k, v in results.items()]
    out.sort(key=lambda r: (r["module_path"], r["line"], r["column"]))
    return out


# ---------------------------------------------------------------------------
# Refactoring
# ---------------------------------------------------------------------------

class RefactorError(Exception):
    pass


def valid_identifier(name):
    return isinstance(name, str) and name.isidentifier() and not keyword.iskeyword(name)


class SourceFile:
    """Raw text of a file plus helpers to map (line, char col) <-> offsets."""

    def __init__(self, path, text=None):
        self.path = os.path.abspath(path)
        if text is None:
            with open(self.path, "rb") as f:
                text = f.read().decode("utf-8")
        self.bom = text.startswith("﻿")
        if self.bom:
            text = text[1:]
        self.text = text
        self.lines = text.splitlines()
        self.starts = [0]
        for ln in text.splitlines(True):
            self.starts.append(self.starts[-1] + len(ln))

    def off(self, line, col):
        if line < 1:
            return 0
        if line > len(self.lines):
            return len(self.text)
        return self.starts[line - 1] + min(col, len(self.lines[line - 1]))

    def char_col(self, line, bytecol):
        if 1 <= line <= len(self.lines):
            return len(self.lines[line - 1].encode("utf-8")[:bytecol].decode("utf-8", "ignore"))
        return bytecol

    def node_start(self, node):
        return self.off(node.lineno, self.char_col(node.lineno, node.col_offset))

    def node_end(self, node):
        return self.off(node.end_lineno, self.char_col(node.end_lineno, node.end_col_offset))

    def line_start(self, line):
        return self.starts[max(0, min(line - 1, len(self.starts) - 1))]

    def line_end(self, line, keepends=True):
        """Offset after the end of `line` (including newline if keepends)."""
        if line < 1:
            return 0
        if line > len(self.lines):
            return len(self.text)
        if keepends:
            return self.starts[line]
        return self.starts[line - 1] + len(self.lines[line - 1])

    def indent_of_line(self, line):
        t = self.lines[line - 1] if 1 <= line <= len(self.lines) else ""
        return t[: len(t) - len(t.lstrip(" \t"))]

    def output(self, new_text):
        return ("﻿" if self.bom else "") + new_text


def apply_edits(text, edits):
    """edits: list of (start, end, replacement). Non-overlapping."""
    edits = sorted(set(edits), key=lambda e: (e[0], e[1]))
    out = []
    pos = 0
    for s, e, r in edits:
        if s < pos:
            raise RefactorError("conflicting edits")
        out.append(text[pos:s])
        out.append(r)
        pos = e
    out.append(text[pos:])
    return "".join(out)


def _strict_parse(text):
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError):
        return None


def _parse_for_refactor(sf):
    tree = _strict_parse(sf.text)
    if tree is None:
        tree = tolerant_parse(sf.lines)
    return tree


def _parent_map(tree):
    par = {}
    for n in ast.walk(tree):
        for c in ast.iter_child_nodes(n):
            par[id(c)] = n
    return par


def _relpath(p):
    root = ROOT[0] or os.path.dirname(p)
    try:
        return posix(os.path.relpath(p, root))
    except ValueError:
        return posix(p)


class Refactoring:
    def __init__(self):
        self.files = {}  # abs path -> (SourceFile, new_text)
        self.renames = []  # (abs old, abs new)

    def set(self, sf, new_text):
        self.files[sf.path] = (sf, new_text)

    def changed(self):
        out = []
        for p in sorted(self.files):
            sf, new = self.files[p]
            if new != sf.text:
                out.append((p, sf, new))
        return out

    def _new_path(self, p):
        for old, new in self.renames:
            if p == old:
                return new
            if p.startswith(old + os.sep):
                return new + p[len(old):]
        return p

    def to_json(self):
        return {"changed_files": {_relpath(p): sf.output(new) for p, sf, new in self.changed()},
                "renames": {_relpath(o): _relpath(n) for o, n in self.renames}}

    def to_diff(self):
        import difflib
        parts = []
        for o, n in self.renames:
            parts.append("rename from %s\nrename to %s\n" % (_relpath(o), _relpath(n)))
        for p, sf, new in self.changed():
            a = sf.text.splitlines(True)
            b = new.splitlines(True)
            if a and not a[-1].endswith(("\n", "\r")):
                a[-1] += "\n"
            if b and not b[-1].endswith(("\n", "\r")):
                b[-1] += "\n"
            d = "".join(difflib.unified_diff(a, b, fromfile=_relpath(p), tofile=_relpath(self._new_path(p))))
            if d:
                parts.append(d if d.endswith("\n") else d + "\n")
        return "".join(parts)


# ----------------------------- rename --------------------------------------

def _occ_span(sf, o):
    s = sf.off(o["line"], o["col"])
    return s, s + len(o["name"])


def rename_cmd(path, line, col, new_name):
    if not valid_identifier(new_name):
        raise RefactorError("invalid identifier: %r" % new_name)
    target, tkeys, ctx, hits = find_refs(path, line, col, "project")
    old = target["name"]
    ref = Refactoring()
    root = ROOT[0] or ctx.dir
    if any(k[0] in ("rt", "rto", "rtattr", "rtmod") for k in tkeys):
        raise RefactorError("cannot rename '%s': it is defined outside the project" % old)

    # Local alias (`import x as old`): restrict to this file.
    local_alias = False
    for fctx, o in hits:
        if fctx.path == ctx.path and o["kind"] == "alias" and o["extra"][0].asname == old:
            local_alias = True
    if local_alias:
        hits = [h for h in hits if h[0].path == ctx.path]

    # Module rename?
    mod_path = None
    if not local_alias:
        for k in tkeys:
            if k[0] != "mod" or not k[1]:
                continue
            mp = os.path.abspath(k[1])
            base = os.path.basename(mp)
            if base in ("__init__.py", "__init__.pyi"):
                stem = os.path.basename(os.path.dirname(mp))
            else:
                stem = base.rsplit(".", 1)[0]
            if stem == old:
                mod_path = mp
                break
    if old == new_name:
        return ref
    if mod_path is not None:
        if not _within(mod_path, root):
            raise RefactorError("cannot rename module '%s': it is outside the project" % old)
        base = os.path.basename(mod_path)
        if base in ("__init__.py", "__init__.pyi"):
            src = os.path.dirname(mod_path)
            dst = os.path.join(os.path.dirname(src), new_name)
        else:
            src = mod_path
            dst = os.path.join(os.path.dirname(src), new_name + "." + base.rsplit(".", 1)[1])
        if os.path.exists(dst) or (not dst.endswith(".py") or os.path.exists(dst[:-3])) and \
                os.path.exists(os.path.join(os.path.dirname(src), new_name + ".py")):
            raise RefactorError("cannot rename module '%s' to '%s': '%s' already exists"
                                % (old, new_name, _relpath(dst)))
        if os.path.isdir(os.path.join(os.path.dirname(src), new_name)):
            raise RefactorError("cannot rename module '%s' to '%s': a package with that name already exists"
                                % (old, new_name))
        ref.renames.append((src, dst))
    else:
        _check_collisions(hits, old, new_name)

    by_file = {}
    for fctx, o in hits:
        by_file.setdefault(fctx.path, []).append(o)
    for p, occs in by_file.items():
        sf = SourceFile(p)
        edits = set()
        for o in occs:
            s, e = _occ_span(sf, o)
            if sf.text[s:e] != old:
                continue
            edits.add((s, e, new_name))
        ref.set(sf, apply_edits(sf.text, list(edits)))
    return ref


def _check_collisions(hits, old, new_name):
    checked = set()
    for fctx, o in hits:
        kind = o["kind"]
        if kind in ("attr", "kwarg") and not o["is_def"]:
            continue
        scope = o["scope"]
        if scope is None:
            continue
        if kind == "attr":
            # self.x = ... : collisions are checked on the class scope
            s = scope
            if s.is_function and s.parent is not None and s.parent.is_class:
                scope = s.parent
            else:
                continue
        key = id(scope)
        if key in checked:
            continue
        checked.add(key)
        if any(b.name == new_name for b in scope.bindings):
            raise RefactorError("cannot rename '%s' to '%s': name '%s' already exists in scope"
                                % (old, new_name, new_name))
        if kind != "attr" and not scope.is_class:
            # The renamed binding would shadow (or be shadowed by) a name used in this scope.
            node = scope.node
            for n in _walk_own_scope(node) if node is not None else ():
                if isinstance(n, ast.Name) and n.id == new_name:
                    raise RefactorError("cannot rename '%s' to '%s': name '%s' is already used in scope"
                                        % (old, new_name, new_name))


def _walk_own_scope(node):
    """Walk nodes of a scope without descending into nested function/class bodies."""
    stack = list(ast.iter_child_nodes(node))
    while stack:
        n = stack.pop()
        yield n
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            a = n.args
            stack.extend(list(getattr(n, "decorator_list", [])) + list(a.defaults) +
                         [x for x in a.kw_defaults if x is not None])
            continue
        if isinstance(n, ast.ClassDef):
            stack.extend(list(n.decorator_list) + list(n.bases))
            continue
        stack.extend(ast.iter_child_nodes(n))


# ----------------------------- inline --------------------------------------

_ATOMIC = (ast.Name, ast.Constant, ast.Call, ast.Attribute, ast.Subscript, ast.List, ast.Dict,
           ast.Set, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.JoinedStr)


class _Replace(ast.NodeTransformer):
    def __init__(self, pos, value):
        self.pos = pos
        self.value = value

    def visit_Name(self, node):
        if (node.lineno, node.col_offset, node.end_lineno, node.end_col_offset) == self.pos:
            return copy.deepcopy(self.value)
        return node


def _needs_parens(sf, tree, node, s, e, expr_text, value):
    """Check whether substituting expr_text at [s, e) preserves the intended AST."""
    if tree is None:
        if isinstance(value, _ATOMIC) and not (isinstance(value, ast.Constant) and
                                               isinstance(value.value, (int, float, complex)) and
                                               expr_text.lstrip().startswith("-")):
            return "\n" in expr_text
        return True
    expected = _Replace((node.lineno, node.col_offset, node.end_lineno, node.end_col_offset),
                        value).visit(copy.deepcopy(tree))
    want = ast.dump(expected)
    cand = sf.text[:s] + expr_text + sf.text[e:]
    got = _strict_parse(cand)
    if got is not None and ast.dump(got) == want:
        return False
    return True


def _stmt_delete_edit(sf, stmt, parent):
    s = sf.node_start(stmt)
    e = sf.node_end(stmt)
    ls = sf.line_start(stmt.lineno)
    before = sf.text[ls:s]
    le = sf.line_end(stmt.end_lineno, keepends=False)
    after = sf.text[e:le]
    body = None
    if parent is not None:
        for fld in ("body", "orelse", "finalbody"):
            lst = getattr(parent, fld, None)
            if isinstance(lst, list) and any(x is stmt for x in lst):
                body = lst
    if not before.strip() and re.match(r"^\s*(#.*)?$", after):
        if body is not None and len(body) == 1 and not isinstance(parent, ast.Module):
            return (ls, le, before + "pass")
        return (ls, sf.line_end(stmt.end_lineno, keepends=True), "")
    m = re.match(r"^\s*;[ \t]*", after)
    if m:
        return (s, e + m.end(), "")
    i = before.rfind(";")
    if i >= 0:
        return (ls + i, e, "")
    return (s, e, "")


def inline_cmd(path, line, col):
    target, tkeys, ctx, hits = find_refs(path, line, col, "project")
    name = target["name"]
    defs = [(c, o) for c, o in hits if o["is_def"]]
    refs = [(c, o) for c, o in hits if not o["is_def"]]
    for c, o in hits:
        if o["kind"] == "def" or (o["kind"] == "alias" and o["is_def"] and any(
                d["kind"] == "def" for _, d in hits)):
            raise RefactorError("cannot inline a function/class definition")
    if any(o["kind"] == "def" for _, o in defs):
        raise RefactorError("cannot inline a function/class definition")
    if any(o["kind"] in ("arg",) for _, o in defs):
        raise RefactorError("cannot inline a parameter")
    if any(o["kind"] == "alias" for _, o in hits):
        raise RefactorError("cannot inline an imported name")
    if not defs:
        raise RefactorError("cannot find the definition of '%s'" % name)
    if len(defs) > 1:
        raise RefactorError("cannot inline '%s': it is assigned more than once" % name)
    dctx, do = defs[0]
    dsf = SourceFile(dctx.path)
    dtree = _strict_parse(dsf.text)
    if dtree is None:
        raise RefactorError("cannot inline: file has syntax errors")
    par = _parent_map(dtree)
    dnode = None
    for n in ast.walk(dtree):
        if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Store) and \
                n.lineno == do["line"] and dsf.char_col(n.lineno, n.col_offset) == do["col"]:
            dnode = n
    if dnode is None:
        raise RefactorError("cannot inline '%s': not a simple assignment" % name)
    stmt = par.get(id(dnode))
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and stmt.targets[0] is dnode:
        value = stmt.value
    elif isinstance(stmt, ast.AnnAssign) and stmt.target is dnode and stmt.value is not None:
        value = stmt.value
    else:
        raise RefactorError("cannot inline '%s': not a simple assignment" % name)
    if not refs:
        raise RefactorError("name has no references to inline")
    for c, o in refs:
        if o["kind"] != "name":
            raise RefactorError("cannot inline '%s': unsupported reference" % name)
        if isinstance(o["node"].ctx, ast.Del):
            raise RefactorError("cannot inline '%s': it is deleted with 'del'" % name)
    expr_text = dsf.text[dsf.node_start(value):dsf.node_end(value)]
    ref = Refactoring()
    by_file = {}
    for c, o in refs:
        by_file.setdefault(c.path, []).append(o)
    if dctx.path not in by_file:
        by_file[dctx.path] = []
    for p, occs in by_file.items():
        sf = dsf if p == dsf.path else SourceFile(p)
        tree = dtree if p == dsf.path else _strict_parse(sf.text)
        edits = []
        for o in occs:
            node = o["node"]
            s, e = sf.node_start(node), sf.node_end(node)
            txt = expr_text
            if _needs_parens(sf, tree, node, s, e, txt, value):
                txt = "(" + expr_text + ")"
            edits.append((s, e, txt))
        if p == dsf.path:
            edits.append(_stmt_delete_edit(dsf, stmt, par.get(id(stmt))))
        ref.set(sf, apply_edits(sf.text, edits))
    return ref


# ----------------------------- extract helpers -------------------------------

def _sel_offsets(sf, line, col, uline, ucol):
    if line < 1 or line > len(sf.lines) or uline < 1 or uline > len(sf.lines) + 1 or col < 0 or ucol < 0:
        raise RefactorError("selection out of range")
    s = sf.off(line, col)
    e = sf.off(uline, ucol)
    if e < s:
        s, e = e, s
    return s, e


def _strip_ws(text, s, e):
    while s < e and text[s].isspace():
        s += 1
    while e > s and text[e - 1].isspace():
        e -= 1
    return s, e


def _matching_paren(text, s, e):
    """True if text[s] == '(' and text[e-1] == ')' close each other."""
    if e - s < 2 or text[s] != "(" or text[e - 1] != ")":
        return False
    depth = 0
    for i in range(s, e):
        c = text[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0 and i != e - 1:
                return False
    return depth == 0


def _enclosing_stmt(node, par):
    n = node
    while n is not None and not isinstance(n, ast.stmt):
        n = par.get(id(n))
    return n


def _stmt_first_line(stmt):
    ln = stmt.lineno
    for d in getattr(stmt, "decorator_list", []) or []:
        ln = min(ln, d.lineno)
    return ln


# ----------------------------- extract-variable ------------------------------

def extract_variable_cmd(path, line, col, uline, ucol, name):
    if not valid_identifier(name):
        raise RefactorError("invalid identifier: %r" % name)
    sf = SourceFile(path)
    tree = _strict_parse(sf.text)
    if tree is None:
        raise RefactorError("cannot extract: file has syntax errors")
    s, e = _sel_offsets(sf, line, col, uline, ucol)
    s, e = _strip_ws(sf.text, s, e)
    if s >= e:
        raise RefactorError("selection is not a complete expression")
    ranges = [(s, e)]
    ps, pe = s, e
    while _matching_paren(sf.text, ps, pe):
        ps, pe = _strip_ws(sf.text, ps + 1, pe - 1)
        ranges.append((ps, pe))
    par = _parent_map(tree)
    found = None
    for n in ast.walk(tree):
        if not isinstance(n, ast.expr) or not hasattr(n, "end_lineno"):
            continue
        if isinstance(n, (ast.Starred, ast.Slice)) or isinstance(getattr(n, "ctx", None), (ast.Store, ast.Del)):
            continue
        p = par.get(id(n))
        if isinstance(p, (ast.FormattedValue, ast.JoinedStr)) or isinstance(n, ast.FormattedValue):
            continue
        if isinstance(p, ast.Constant):
            continue
        ns, ne = sf.node_start(n), sf.node_end(n)
        for rs, re_ in ranges:
            if (ns, ne) == (rs, re_):
                if found is None:
                    found = (n, s, e)
                break
        if found is not None:
            break
    if found is None:
        raise RefactorError("selection is not a complete expression")
    node, rs, re_ = found
    stmt = _enclosing_stmt(node, par)
    if stmt is None:
        raise RefactorError("selection is not a complete expression")
    # `elif` conditions: insert before the outermost `if`.
    while True:
        p = par.get(id(stmt))
        if isinstance(stmt, ast.If) and isinstance(p, ast.If) and len(p.orelse) == 1 and p.orelse[0] is stmt \
                and sf.lines[stmt.lineno - 1].lstrip().startswith("elif"):
            stmt = p
            continue
        break
    first = _stmt_first_line(stmt)
    indent = sf.indent_of_line(first)
    ns, ne = sf.node_start(node), sf.node_end(node)
    expr_text = sf.text[ns:ne]
    if "\n" in expr_text or "\r" in expr_text:
        if _strict_parse(name + " = " + expr_text) is None:
            expr_text = "(" + expr_text + ")"
    nl = "\r\n" if "\r\n" in sf.text else "\n"
    ins = sf.line_start(first)
    edits = [(ins, ins, indent + name + " = " + expr_text + nl), (rs, re_, name)]
    ref = Refactoring()
    ref.set(sf, apply_edits(sf.text, edits))
    return ref


# ----------------------------- extract-function ------------------------------

_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
_COMP_NODES = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _stmt_lists(tree):
    for n in ast.walk(tree):
        for fld in ("body", "orelse", "finalbody"):
            lst = getattr(n, fld, None)
            if isinstance(lst, list) and lst and isinstance(lst[0], ast.stmt):
                yield n, lst
        if isinstance(n, ast.Try):
            for h in n.handlers:
                pass  # handlers are visited by ast.walk themselves


def _only_ws_comments(text):
    return re.match(r"^(\s|#[^\n]*)*$", text) is not None


def _stmt_start_off(sf, st):
    first = _stmt_first_line(st)
    if first != st.lineno:
        t = sf.lines[first - 1]
        return sf.line_start(first) + len(t) - len(t.lstrip())
    return sf.node_start(st)


def _bound_names_in_scope(node):
    """Names bound directly in a function/class/module scope (not nested scopes)."""
    out = {}
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        for a in all_params(node):
            out.setdefault(a.arg, "param")
        body = node.body if isinstance(node.body, list) else [node.body]
    else:
        body = node.body

    def visit(n):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.setdefault(n.name, "def")
            for d in n.decorator_list:
                visit(d)
            return
        if isinstance(n, ast.Lambda) or isinstance(n, _COMP_NODES):
            return
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                if a.name != "*":
                    out.setdefault(a.asname or a.name.split(".")[0], "import")
            return
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            out.setdefault(n.id, "var")
        if isinstance(n, ast.ExceptHandler) and n.name:
            out.setdefault(n.name, "var")
        for c in ast.iter_child_nodes(n):
            visit(c)

    for st in body:
        visit(st)
    return out


def _names_in_order(stmts):
    """Yield (name, 'load'|'store', node) in (approximate) evaluation order,
    ignoring names bound in nested scopes."""
    out = []

    def visit(n, shadow):
        if isinstance(n, ast.Name):
            if n.id in shadow:
                return
            out.append((n.id, "store" if isinstance(n.ctx, (ast.Store, ast.Del)) else "load", n))
            return
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in n.decorator_list:
                visit(d, shadow)
            a = n.args
            for d in list(a.defaults) + [x for x in a.kw_defaults if x is not None]:
                visit(d, shadow)
            inner = shadow | set(_bound_names_in_scope(n))
            for st in n.body:
                visit(st, inner)
            out.append((n.name, "store", n))
            return
        if isinstance(n, ast.ClassDef):
            for d in n.decorator_list + n.bases + [k.value for k in n.keywords]:
                visit(d, shadow)
            inner = shadow | set(_bound_names_in_scope(n))
            for st in n.body:
                visit(st, inner)
            out.append((n.name, "store", n))
            return
        if isinstance(n, ast.Lambda):
            a = n.args
            for d in list(a.defaults) + [x for x in a.kw_defaults if x is not None]:
                visit(d, shadow)
            visit(n.body, shadow | {p.arg for p in all_params(n)})
            return
        if isinstance(n, _COMP_NODES):
            inner = set(shadow)
            for g in n.generators:
                for t in ast.walk(g.target):
                    if isinstance(t, ast.Name):
                        inner.add(t.id)
            for i, g in enumerate(n.generators):
                visit(g.iter, shadow if i == 0 else inner)
                for c in g.ifs:
                    visit(c, inner)
            if isinstance(n, ast.DictComp):
                visit(n.key, inner)
                visit(n.value, inner)
            else:
                visit(n.elt, inner)
            return
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                if a.name != "*":
                    out.append((a.asname or a.name.split(".")[0], "store", n))
            return
        if isinstance(n, ast.Assign):
            visit(n.value, shadow)
            for t in n.targets:
                visit(t, shadow)
            return
        if isinstance(n, ast.AugAssign):
            visit(n.value, shadow)
            if isinstance(n.target, ast.Name):
                out.append((n.target.id, "load", n.target))
                out.append((n.target.id, "store", n.target))
            else:
                visit(n.target, shadow)
            return
        if isinstance(n, ast.AnnAssign):
            if n.value is not None:
                visit(n.value, shadow)
            visit(n.annotation, shadow)
            if n.value is not None or not isinstance(n.target, ast.Name):
                visit(n.target, shadow)
            return
        if isinstance(n, ast.NamedExpr):
            visit(n.value, shadow)
            visit(n.target, shadow)
            return
        if isinstance(n, (ast.For, ast.AsyncFor)):
            visit(n.iter, shadow)
            visit(n.target, shadow)
            for st in n.body + n.orelse:
                visit(st, shadow)
            return
        if isinstance(n, ast.ExceptHandler):
            if n.type is not None:
                visit(n.type, shadow)
            if n.name:
                out.append((n.name, "store", n))
            for st in n.body:
                visit(st, shadow)
            return
        for c in ast.iter_child_nodes(n):
            visit(c, shadow)

    for st in stmts:
        visit(st, frozenset())
    return out


def _contains(node, types, stop=_SCOPE_NODES):
    for c in ast.iter_child_nodes(node):
        if isinstance(c, types):
            return True
        if isinstance(c, stop):
            continue
        if _contains(c, types, stop):
            return True
    return False


def _dedent_lines(lines, n):
    out = []
    for ln in lines:
        k = 0
        while k < n and k < len(ln) and ln[k] in " \t":
            k += 1
        out.append(ln[k:])
    return out


def extract_function_cmd(path, line, col, uline, ucol, name):
    if not valid_identifier(name):
        raise RefactorError("invalid identifier: %r" % name)
    sf = SourceFile(path)
    tree = _strict_parse(sf.text)
    if tree is None:
        raise RefactorError("cannot extract: file has syntax errors")
    s, e = _sel_offsets(sf, line, col, uline, ucol)
    par = _parent_map(tree)
    sel = None
    for owner, lst in _stmt_lists(tree):
        idx = [i for i, st in enumerate(lst) if _stmt_start_off(sf, st) >= s and sf.node_end(st) <= e]
        if not idx:
            continue
        i, j = idx[0], idx[-1]
        if idx != list(range(i, j + 1)):
            continue
        if not _only_ws_comments(sf.text[s:_stmt_start_off(sf, lst[i])]):
            continue
        if not _only_ws_comments(sf.text[sf.node_end(lst[j]):e]):
            continue
        sel = (owner, lst, i, j)
        break
    if sel is None:
        raise RefactorError("selection must span one or more complete statements")
    owner, lst, i, j = sel
    stmts = lst[i:j + 1]
    first_line = _stmt_first_line(stmts[0])
    last_line = stmts[-1].end_lineno
    fs = _stmt_start_off(sf, stmts[0])
    if sf.text[sf.line_start(first_line):fs].strip():
        raise RefactorError("selection must span one or more complete statements")
    after = sf.text[sf.node_end(stmts[-1]):sf.line_end(last_line, keepends=False)]
    if not re.match(r"^\s*(#.*)?$", after):
        raise RefactorError("selection must span one or more complete statements")

    # Enclosing scope
    scope_node = owner
    while scope_node is not None and not isinstance(scope_node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                                                  ast.ClassDef, ast.Module)):
        scope_node = par.get(id(scope_node))
    if scope_node is None:
        scope_node = tree
    at_module = isinstance(scope_node, ast.Module)

    bound = _bound_names_in_scope(scope_node)
    if at_module:
        candidates = {n for n, k in bound.items() if k == "var"}
    else:
        candidates = set(bound)
    declared_global = set()
    for n in ast.walk(scope_node):
        if isinstance(n, (ast.Global, ast.Nonlocal)):
            declared_global.update(n.names)
    if not at_module:
        candidates -= declared_global

    seq = _names_in_order(stmts)
    assigned = set()
    inputs = {}
    outputs_order = []
    for nm, kind, node in seq:
        if kind == "load":
            if nm not in assigned and nm in candidates and nm not in inputs:
                inputs[nm] = (getattr(node, "lineno", 0), getattr(node, "col_offset", 0))
        else:
            assigned.add(nm)
            if nm not in outputs_order:
                outputs_order.append(nm)
    params = sorted(inputs, key=lambda k: inputs[k])

    # Outputs: assigned in selection and used after it.
    sel_end = sf.node_end(stmts[-1])
    used_after = set()
    for n in ast.walk(scope_node):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and sf.node_start(n) >= sel_end:
            used_after.add(n.id)
    # Loops: a variable assigned in the selection may be read earlier in an enclosing loop.
    p = owner
    while p is not None and p is not scope_node:
        if isinstance(p, (ast.For, ast.AsyncFor, ast.While)):
            for n in ast.walk(p):
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                    ns = sf.node_start(n)
                    if ns < fs:
                        used_after.add(n.id)
        p = par.get(id(p))
    outputs = [nm for nm in outputs_order if nm in used_after and nm not in declared_global]
    if at_module:
        # module-level definitions stay global unless needed after; keep vars only
        outputs = [nm for nm in outputs if nm in bound]

    ends_with_return = isinstance(stmts[-1], ast.Return)
    is_async = any(_contains(st, (ast.Await, ast.AsyncFor, ast.AsyncWith)) or
                   isinstance(st, (ast.AsyncFor, ast.AsyncWith)) for st in stmts)

    # Where to insert the new function, and in what form.
    self_name = None
    if at_module:
        ins_line = first_line
        ins_indent = ""
    else:
        func = scope_node
        target = func
        if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fpar = par.get(id(func))
            decos = set()
            for d in func.decorator_list:
                if isinstance(d, ast.Name):
                    decos.add(d.id)
                elif isinstance(d, ast.Attribute):
                    decos.add(d.attr)
            if isinstance(fpar, ast.ClassDef):
                if "staticmethod" in decos or "classmethod" in decos:
                    # cannot call a plain function nested in a class body: move to module level
                    t = func
                    while not isinstance(par.get(id(t)), ast.Module):
                        t = par.get(id(t))
                    target = t
                else:
                    ps = list(getattr(func.args, "posonlyargs", [])) + list(func.args.args)
                    if ps:
                        self_name = ps[0].arg
        ins_line = _stmt_first_line(target)
        ins_indent = sf.indent_of_line(ins_line)

    if self_name is not None:
        params = [p for p in params if p != self_name]
        def_params = [self_name] + params
        callee = "%s.%s" % (self_name, name)
    else:
        def_params = params
        callee = name

    nl = "\r\n" if "\r\n" in sf.text else "\n"
    body_indent = ins_indent + "    "
    sel_lines = sf.lines[first_line - 1:last_line]
    sel_indent = len(sf.indent_of_line(first_line))
    body = []
    for ln in _dedent_lines(sel_lines, sel_indent):
        body.append(body_indent + ln if ln.strip() else "")
    if outputs and not ends_with_return:
        body.append(body_indent + "return " + ", ".join(outputs))
    header = "%s%sdef %s(%s):" % (ins_indent, "async " if is_async else "", name, ", ".join(def_params))
    func_text = nl.join([header] + body) + nl
    blank = nl * (2 if ins_indent == "" else 1)

    call = "%s(%s)" % (callee, ", ".join(params))
    if is_async:
        call = "await " + call
    stmt_indent = sf.indent_of_line(first_line)
    if ends_with_return:
        call_line = stmt_indent + "return " + call
    elif outputs:
        call_line = stmt_indent + ", ".join(outputs) + " = " + call
    else:
        call_line = stmt_indent + call
    rs = sf.line_start(first_line)
    re_ = sf.line_end(last_line, keepends=False)
    edits = []
    if at_module:
        edits.append((rs, re_, func_text + blank + call_line))
    else:
        ins = sf.line_start(ins_line)
        edits.append((ins, ins, func_text + blank))
        edits.append((rs, re_, call_line))
    ref = Refactoring()
    ref.set(sf, apply_edits(sf.text, edits))
    return ref


# ----------------------------- errors ---------------------------------------

def _token_end(text, col):
    if col >= len(text):
        return max(col, len(text))
    m = re.match(r"[A-Za-z_0-9\u0080-￿]+", text[col:])
    if m:
        return col + m.end()
    return col + 1


def _next_more_indented(lines, ln, ind):
    for t in lines[ln:]:
        if t.split("#", 1)[0].strip():
            nind = t[: len(t) - len(t.lstrip(" \t"))]
            return len(nind.expandtabs()) > len(ind.expandtabs())
    return False


def errors_cmd(path):
    with open(path, "rb") as f:
        raw = f.read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as ex:
        return [{"line": 1, "column": 0, "until_line": 1, "until_column": 0,
                 "message": "file is not valid UTF-8: %s" % ex.reason}]
    if text.startswith("﻿"):
        text = text[1:]
    lines = text.split("\n")
    out = []
    seen = set()
    fixed = set()
    for _ in range(50):
        src = "\n".join(lines)
        try:
            compile(src, path, "exec", ast.PyCF_ONLY_AST, dont_inherit=True)
            break
        except SyntaxError as ex:
            ln = ex.lineno or 1
            if ln > len(lines):
                ln = len(lines)
            ln = max(ln, 1)
            ltxt = lines[ln - 1].rstrip("\r") if lines else ""
            col = (ex.offset or 1) - 1
            if ex.text is not None and ex.offset:
                # offset is relative to ex.text; map onto the real line
                col = max(0, min(col, len(ltxt)))
            col = max(0, min(col, len(ltxt)))
            end_ln = getattr(ex, "end_lineno", None)
            end_off = getattr(ex, "end_offset", None)
            if end_ln and end_off and (end_ln, end_off - 1) > (ln, col):
                ucol = end_off - 1
                uline = end_ln
            else:
                uline = ln
                ucol = _token_end(ltxt, col)
                if ucol <= col:
                    ucol = col
            msg = ex.msg or "invalid syntax"
            key = (ln, col)
            if key in seen:
                break
            seen.add(key)
            out.append({"line": ln, "column": col, "until_line": uline, "until_column": ucol,
                        "message": msg})
            # Neutralize the offending line and look for further errors.
            if not lines or ln in fixed:
                break
            fixed.add(ln)
            t = lines[ln - 1]
            ind = t[: len(t) - len(t.lstrip(" \t"))]
            stripped = t.split("#", 1)[0].rstrip()
            if isinstance(ex, IndentationError) and "expected an indented block" in msg:
                prev = ln - 2
                while prev >= 0 and not lines[prev].split("#", 1)[0].strip():
                    prev -= 1
                if prev < 0:
                    break
                lines[prev] = lines[prev].split("#", 1)[0].rstrip() + " pass"
                fixed.add(prev + 1)
                continue
            if isinstance(ex, IndentationError):
                lines[ln - 1] = ""
            elif stripped.endswith(":") or _next_more_indented(lines, ln, ind):
                lines[ln - 1] = ind + "if 1:"
            elif stripped:
                lines[ln - 1] = ind + "pass"
            else:
                lines[ln - 1] = ""
        except ValueError as ex:
            out.append({"line": 1, "column": 0, "until_line": 1, "until_column": 0, "message": str(ex)})
            break
    out.sort(key=lambda d: (d["line"], d["column"]))
    return out


REFACTOR_CMDS = ("rename", "inline", "extract-variable", "extract-function")


def _parse_pos(s):
    m = re.match(r"^\s*(-?\d+)\s*[:,]\s*(-?\d+)\s*$", s or "")
    if not m:
        raise ValueError("--until must be <line>:<col>")
    return int(m.group(1)), int(m.group(2))


def refactor_main(cmd, args, opts, as_diff):
    def fail(msg):
        sys.stderr.write("error: %s\n" % msg)
        return 1

    if cmd == "errors":
        if len(args) != 2:
            return fail("usage: sith.py errors <file>")
        path = args[1]
        if not os.path.isfile(path):
            return fail("file not found: %s" % path)
        try:
            out = {"errors": errors_cmd(path)}
        except OSError as e:
            return fail(str(e))
        sys.stdout.write(json.dumps(out, separators=(",", ":"), ensure_ascii=False) + "\n")
        return 0
    if len(args) != 4:
        return fail("usage: sith.py %s <file> <line> <col> [options]" % cmd)
    path = args[1]
    try:
        line = int(args[2])
        col = int(args[3])
    except ValueError:
        return fail("line and column must be integers")
    if not os.path.isfile(path):
        return fail("file not found: %s" % path)
    project = opts["--project"]
    if project:
        if not os.path.isdir(project):
            return fail("project directory not found: %s" % project)
        ROOT[0] = os.path.abspath(project)
    else:
        ROOT[0] = os.path.dirname(os.path.abspath(path))
    apply_config()
    try:
        if cmd == "rename":
            nn = opts["--new-name"]
            if nn is None:
                return fail("--new-name is required")
            if not valid_identifier(nn):
                return fail("invalid identifier: %r" % nn)
            ref = rename_cmd(path, line, col, nn)
        elif cmd == "inline":
            ref = inline_cmd(path, line, col)
        else:
            nm = opts["--name"]
            if nm is None:
                return fail("--name is required")
            if not valid_identifier(nm):
                return fail("invalid identifier: %r" % nm)
            if opts["--until"] is None:
                return fail("--until is required")
            ul, uc = _parse_pos(opts["--until"])
            if cmd == "extract-variable":
                ref = extract_variable_cmd(path, line, col, ul, uc, nm)
            else:
                ref = extract_function_cmd(path, line, col, ul, uc, nm)
    except NotOnName:
        return fail("cursor is not on a name")
    except RefactorError as e:
        return fail(str(e))
    except UnicodeDecodeError:
        return fail("file is not valid UTF-8")
    except (ValueError, OSError) as e:
        return fail(str(e))
    if as_diff:
        sys.stdout.write(ref.to_diff())
    else:
        sys.stdout.write(json.dumps(ref.to_json(), separators=(",", ":"), ensure_ascii=False) + "\n")
    return 0


# ---------------------------------------------------------------------------
# context / environments / project configuration
# ---------------------------------------------------------------------------

def context_cmd(path, line, col):
    with open(path, "rb") as f:
        text = f.read().decode("utf-8")
    ctx = Context(path, source=text)
    lines = list(ctx.lines)
    if line < 1 or col < 0:
        raise ValueError("position out of range")
    if line > len(lines):
        if line == len(lines) + 1 and col == 0:
            lines.append("")
        else:
            raise ValueError("line out of range")
    if col > len(lines[line - 1]):
        raise ValueError("column out of range")
    tree = tolerant_parse(lines, line)
    scope = find_scope_chain(ctx, tree, lines, line, col)
    out = []
    s = scope
    while s is not None and s.parent is not None:
        node = s.node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            ln, c = def_name_pos(node, ctx)
            out.append({
                "name": node.name,
                "type": "class" if isinstance(node, ast.ClassDef) else "function",
                "line": ln,
                "column": c,
            })
        s = s.parent
    out.reverse()
    return out


_ENV_PROBE = (
    "import json, os, platform, sys\n"
    "print(json.dumps({'version': platform.python_version(), 'prefix': sys.prefix,"
    " 'base_prefix': getattr(sys, 'base_prefix', getattr(sys, 'real_prefix', sys.prefix)),"
    " 'real_prefix': getattr(sys, 'real_prefix', None), 'sys_path': sys.path}))\n"
)


def probe_python(exe):
    import subprocess
    try:
        r = subprocess.run([exe, "-c", _ENV_PROBE], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           stdin=subprocess.DEVNULL, timeout=20)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    try:
        data = json.loads(r.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
    except Exception:
        return None
    if not isinstance(data, dict) or "version" not in data:
        return None
    venv = bool(data.get("real_prefix")) or \
        os.path.normcase(os.path.realpath(data.get("prefix") or "")) != \
        os.path.normcase(os.path.realpath(data.get("base_prefix") or ""))
    return {
        "executable": os.path.abspath(exe),
        "version": data["version"],
        "is_virtualenv": venv,
        "prefix": data.get("prefix") or "",
        "sys_path": [p for p in data.get("sys_path") or [] if isinstance(p, str)],
    }


def _version_key(v):
    parts = []
    for x in re.split(r"[.]", v):
        m = re.match(r"\d+", x)
        parts.append(int(m.group(0)) if m else 0)
    return tuple(parts)


def _env_public(info):
    return {"executable": info["executable"], "version": info["version"], "is_virtualenv": info["is_virtualenv"]}


def _collect_envs(cands, only_venv=False):
    seen = set()
    out = []
    for c in cands:
        if not c:
            continue
        c = os.path.abspath(c)
        if not (os.path.isfile(c) and os.access(c, os.X_OK)):
            continue
        key = os.path.normcase(os.path.realpath(c))
        # virtualenv interpreters are usually symlinks to the base interpreter; keep them distinct
        vdir = os.path.dirname(os.path.dirname(c))
        is_venv_dir = os.path.isfile(os.path.join(vdir, "pyvenv.cfg"))
        if is_venv_dir:
            key = ("venv", os.path.normcase(os.path.realpath(vdir)))
        if key in seen:
            continue
        info = probe_python(c)
        if info is None:
            continue
        seen.add(key)
        if only_venv and not (info["is_virtualenv"] or is_venv_dir):
            continue
        if is_venv_dir:
            info["is_virtualenv"] = True
        out.append(info)
    out.sort(key=lambda e: e["executable"])
    out.sort(key=lambda e: _version_key(e["version"]), reverse=True)
    return out


def _venv_python(d):
    if os.name == "nt":
        p = os.path.join(d, "Scripts", "python.exe")
    else:
        p = os.path.join(d, "bin", "python")
        if not os.path.exists(p):
            p3 = os.path.join(d, "bin", "python3")
            if os.path.exists(p3):
                p = p3
    return p if os.path.isfile(p) else None


def env_list():
    import glob
    cands = [sys.executable]
    pat = re.compile(r"^python(\d(\.\d+)?)?(\.exe)?$")
    dirs = [d for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    dirs += ["/usr/bin", "/usr/local/bin", "/opt/homebrew/bin", "/opt/local/bin"]
    seen_dirs = set()
    for d in dirs:
        nd = os.path.normcase(os.path.abspath(d))
        if nd in seen_dirs:
            continue
        seen_dirs.add(nd)
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            if pat.match(n):
                cands.append(os.path.join(d, n))
    home = os.path.expanduser("~")
    for g in (os.path.join(home, ".pyenv", "versions", "*", "bin", "python"),
              "/Library/Frameworks/Python.framework/Versions/*/bin/python3"):
        cands.extend(sorted(glob.glob(g)))
    return [_env_public(e) for e in _collect_envs(cands)]


def env_find_virtualenvs(path=None):
    cands = []
    dirs = []
    if path:
        try:
            for n in sorted(os.listdir(path)):
                full = os.path.join(path, n)
                if os.path.isdir(full):
                    dirs.append(full)
        except OSError:
            pass
    wh = os.path.join(os.path.expanduser("~"), ".virtualenvs")
    try:
        for n in sorted(os.listdir(wh)):
            full = os.path.join(wh, n)
            if os.path.isdir(full):
                dirs.append(full)
    except OSError:
        pass
    bases = [os.getcwd()]
    if ROOT[0] and ROOT[0] not in bases:
        bases.append(ROOT[0])
    for b in bases:
        for n in (".venv", "venv"):
            full = os.path.join(b, n)
            if os.path.isdir(full):
                dirs.append(full)
    for d in dirs:
        p = _venv_python(d)
        if p:
            cands.append(p)
    return [_env_public(e) for e in _collect_envs(cands, only_venv=True)]


def env_info(exe=None):
    import shutil
    if not exe:
        exe = shutil.which("python3") or shutil.which("python")
        if not exe:
            return None
    elif not os.path.exists(exe):
        w = shutil.which(exe) if os.sep not in exe else None
        if not w:
            return None
        exe = w
    if os.path.isdir(exe):
        p = _venv_python(exe)
        if not p:
            return None
        exe = p
    info = probe_python(exe)
    if info is None:
        return None
    if os.path.isfile(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(exe))), "pyvenv.cfg")):
        info["is_virtualenv"] = True
    return info


PROJECT_DEFAULTS = {"environment_path": "", "sys_path": [], "added_sys_path": [], "smart_sys_path": True}


def _split_paths(v):
    return [p.strip() for p in v.split(",") if p.strip()]


def load_project_config(root):
    """Load <root>/.sith/project.json into PROJECT_CFG; returns setting overrides found in it."""
    PROJECT_CFG.clear()
    PROJECT_CFG.update(copy.deepcopy(PROJECT_DEFAULTS))
    overrides = {}
    if not root:
        return overrides
    p = os.path.join(root, ".sith", "project.json")
    if not os.path.isfile(p):
        return overrides
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return overrides
    if not isinstance(data, dict):
        return overrides
    ep = data.get("environment_path")
    if ep is None or isinstance(ep, str):
        PROJECT_CFG["environment_path"] = ep or ""
    for k in ("sys_path", "added_sys_path"):
        v = data.get(k)
        if isinstance(v, str):
            v = _split_paths(v)
        if isinstance(v, list):
            PROJECT_CFG[k] = [x for x in v if isinstance(x, str)]
    for k in DEFAULT_SETTINGS:
        v = data.get(k)
        if isinstance(v, bool):
            overrides[k] = v
        elif isinstance(v, str) and v.lower() in ("true", "false"):
            overrides[k] = v.lower() == "true"
    if "smart_sys_path" in overrides:
        PROJECT_CFG["smart_sys_path"] = overrides["smart_sys_path"]
    return overrides


def project_init(d, environment=None, sys_path=None, added=None):
    sd = os.path.join(d, ".sith")
    p = os.path.join(sd, "project.json")
    cfg = copy.deepcopy(PROJECT_DEFAULTS)
    if os.path.isfile(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                old = json.load(f)
            if isinstance(old, dict):
                cfg.update(old)
        except Exception:
            pass
    if environment is not None:
        cfg["environment_path"] = environment
    if sys_path is not None:
        cfg["sys_path"] = _split_paths(sys_path)
    if added is not None:
        cfg["added_sys_path"] = _split_paths(added)
    os.makedirs(sd, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    return cfg


def parse_setting(kv):
    if "=" not in kv:
        raise ValueError("invalid setting (expected key=value): %s" % kv)
    k, v = kv.split("=", 1)
    k = k.strip()
    if k not in DEFAULT_SETTINGS:
        raise ValueError("unknown setting: %s" % k)
    lv = v.strip().lower()
    if lv not in ("true", "false"):
        raise ValueError("invalid value for %s: %s" % (k, v))
    return k, lv == "true"


def load_namespaces(p):
    with open(p, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
        raise ValueError("namespaces file must be a JSON array of objects")
    return data


def _out(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n")


def env_main(args, opts):
    def fail(msg):
        sys.stderr.write("error: %s\n" % msg)
        return 1
    if len(args) < 2:
        return fail("usage: sith.py env (list|find-virtualenvs|info) ...")
    sub = args[1]
    if sub == "list":
        if len(args) != 2:
            return fail("usage: sith.py env list")
        _out({"environments": env_list()})
        return 0
    if sub == "find-virtualenvs":
        if len(args) != 2:
            return fail("usage: sith.py env find-virtualenvs [--path <dir>]")
        p = opts.get("--path")
        if p is not None and not os.path.isdir(p):
            return fail("directory not found: %s" % p)
        proj = opts.get("--project")
        if proj and os.path.isdir(proj):
            ROOT[0] = os.path.abspath(proj)
        _out({"environments": env_find_virtualenvs(p)})
        return 0
    if sub == "info":
        if len(args) > 3:
            return fail("usage: sith.py env info [<executable>]")
        exe = args[2] if len(args) == 3 else None
        if exe is None:
            proj = opts.get("--project")
            root = os.path.abspath(proj) if proj and os.path.isdir(proj) else None
            if root:
                ROOT[0] = root
                load_project_config(root)
                if PROJECT_CFG.get("environment_path"):
                    exe = _cfg_env_path()
        info = env_info(exe)
        if info is None:
            return fail("not a valid Python executable: %s" % (exe or "python3"))
        _out(info)
        return 0
    return fail("unknown env subcommand: %s" % sub)


def _cfg_env_path():
    ep = PROJECT_CFG.get("environment_path") or ""
    if not ep:
        return None
    if os.sep in ep or ep.startswith("."):
        return os.path.abspath(os.path.join(ROOT[0] or os.getcwd(), os.path.expanduser(ep)))
    return ep


def project_main(args, opts):
    def fail(msg):
        sys.stderr.write("error: %s\n" % msg)
        return 1
    if len(args) < 2 or args[1] != "init" or len(args) > 3:
        return fail("usage: sith.py project init [<dir>] [--environment <exe>] [--sys-path <p>] [--added-sys-path <p>]")
    d = args[2] if len(args) == 3 else os.getcwd()
    if os.path.exists(d) and not os.path.isdir(d):
        return fail("not a directory: %s" % d)
    if not os.path.isdir(d):
        return fail("directory not found: %s" % d)
    try:
        cfg = project_init(d, opts.get("--environment"), opts.get("--sys-path"), opts.get("--added-sys-path"))
    except OSError as e:
        return fail(str(e))
    _out(cfg)
    return 0


USAGE = ("usage: sith.py (complete|infer|goto|signatures|references) <file> <line> <col> [options]\n"
         "       sith.py search <query> [--project <dir>]\n"
         "       sith.py names <file> [--all-scopes] [--project <dir>]\n"
         "       sith.py rename <file> <line> <col> --new-name <name> [--diff] [--project <dir>]\n"
         "       sith.py inline <file> <line> <col> [--diff] [--project <dir>]\n"
         "       sith.py (extract-variable|extract-function) <file> <line> <col> --until <l>:<c> --name <name>\n"
         "       sith.py errors <file>\n"
         "       sith.py context <file> <line> <col> [--project <dir>]\n"
         "       sith.py env (list|find-virtualenvs [--path <dir>]|info [<executable>])\n"
         "       sith.py project init [<dir>] [--environment <exe>] [--sys-path <p,...>] [--added-sys-path <p,...>]\n"
         "  analysis commands accept --interpreter [--namespaces <file>]; all accept --setting key=value\n")


CLI_SETTINGS = {}


def apply_config():
    """Load project config for ROOT[0] and compute effective settings."""
    over = load_project_config(ROOT[0])
    SETTINGS.clear()
    SETTINGS.update(DEFAULT_SETTINGS)
    SETTINGS.update(over)
    SETTINGS.update(CLI_SETTINGS)


def main(argv):
    args = list(argv)
    CLI_SETTINGS.clear()
    del NAMESPACES[:]
    rest = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--setting":
            if i + 1 >= len(args):
                sys.stderr.write("error: --setting requires key=value\n")
                return 1
            kv = args[i + 1]
            i += 2
        elif a.startswith("--setting="):
            kv = a.split("=", 1)[1]
            i += 1
        else:
            rest.append(a)
            i += 1
            continue
        try:
            k, v = parse_setting(kv)
        except ValueError as e:
            sys.stderr.write("error: %s\n" % e)
            return 1
        CLI_SETTINGS[k] = v
    args = rest
    interpreter = "--interpreter" in args
    args = [a for a in args if a != "--interpreter"]
    SETTINGS.clear()
    SETTINGS.update(DEFAULT_SETTINGS)
    SETTINGS.update(CLI_SETTINGS)
    fuzzy = "--fuzzy" in args
    FOLLOW[0] = "--follow-imports" in args
    all_scopes = "--all-scopes" in args
    as_diff = "--diff" in args
    args = [a for a in args if a not in ("--fuzzy", "--follow-imports", "--all-scopes", "--diff")]
    opts = {"--project": None, "--scope": None, "--new-name": None, "--until": None, "--name": None,
            "--namespaces": None, "--path": None, "--environment": None, "--sys-path": None,
            "--added-sys-path": None}
    for opt in list(opts):
        while opt in args:
            i = args.index(opt)
            if i + 1 < len(args):
                opts[opt] = args[i + 1]
                del args[i:i + 2]
            else:
                del args[i]
        for a in list(args):
            if a.startswith(opt + "="):
                opts[opt] = a.split("=", 1)[1]
                args.remove(a)
    project = opts["--project"]
    scope_mode = opts["--scope"] or "file"
    if not args:
        sys.stderr.write(USAGE)
        return 1
    cmd = args[0]
    if opts["--namespaces"] is not None:
        if not interpreter:
            sys.stderr.write("error: --namespaces requires --interpreter\n")
            return 1
        try:
            NAMESPACES.extend(load_namespaces(opts["--namespaces"]))
        except (OSError, ValueError) as e:
            sys.stderr.write("error: invalid namespaces file: %s\n" % e)
            return 1
    if cmd == "env":
        return env_main(args, opts)
    if cmd == "project":
        return project_main(args, opts)
    if cmd in REFACTOR_CMDS or cmd == "errors":
        return refactor_main(cmd, args, opts, as_diff)
    pos_cmds = ("complete", "infer", "goto", "signatures", "references", "context")
    if cmd in pos_cmds:
        if len(args) != 4:
            sys.stderr.write(USAGE)
            return 1
    elif cmd in ("search", "names"):
        if len(args) != 2:
            sys.stderr.write(USAGE)
            return 1
    else:
        sys.stderr.write(USAGE)
        return 1
    if scope_mode not in ("file", "project"):
        sys.stderr.write("error: --scope must be 'file' or 'project'\n")
        return 1
    if cmd == "search":
        if project and os.path.isdir(project):
            ROOT[0] = os.path.abspath(project)
        elif project:
            sys.stderr.write("error: project directory not found: %s\n" % project)
            return 1
        else:
            ROOT[0] = os.path.abspath(os.getcwd())
        apply_config()
        out = {"definitions": search_cmd(args[1], ROOT[0])}
        sys.stdout.write(json.dumps(out, separators=(",", ":"), ensure_ascii=False) + "\n")
        return 0
    path = args[1]
    line = col = 0
    if cmd in pos_cmds:
        try:
            line = int(args[2])
            col = int(args[3])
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
    apply_config()
    try:
        if cmd == "context":
            out = {"context": context_cmd(path, line, col)}
        elif cmd == "complete":
            out = {"completions": complete(path, line, col, fuzzy)}
        elif cmd == "signatures":
            out = {"signatures": signatures(path, line, col)}
        elif cmd == "references":
            out = {"references": references(path, line, col, scope_mode)}
        elif cmd == "names":
            out = {"names": names_cmd(path, all_scopes)}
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
