#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool (completion)."""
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

class ModuleValue:
    def __init__(self, name, obj=None, scope=None, path=None):
        self.name = name
        self.obj = obj
        self.scope = scope
        self.path = path  # directory for packages / local modules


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


class RTFunc:
    def __init__(self, obj):
        self.obj = obj


class InstanceValue:
    def __init__(self, cls):
        self.cls = cls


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


# ---------------------------------------------------------------------------
# Scopes and bindings
# ---------------------------------------------------------------------------

class Binding:
    __slots__ = ("name", "kind", "lineno", "node", "scope", "extra")

    def __init__(self, name, kind, lineno, node, scope, extra=None):
        self.name = name
        self.kind = kind
        self.lineno = lineno
        self.node = node
        self.scope = scope
        self.extra = extra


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

    def add(self, name, kind, lineno, node, extra=None):
        self._bindings.append(Binding(name, kind, lineno, node, self, extra))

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

    def _add_target(self, t, value, lineno, kind="assign"):
        if isinstance(t, ast.Name):
            self.add(t.id, kind, lineno, value)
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
                self._add_target(el, vals[i] if vals else None, lineno, kind)
        elif isinstance(t, ast.Starred):
            self._add_target(t.value, None, lineno, kind)

    def _walrus(self, st):
        for sub in ast.walk(st):
            if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                self.add(sub.target.id, "assign", sub.lineno, sub.value)

    def _collect_stmts(self, stmts):
        for st in stmts:
            ln = getattr(st, "lineno", 0)
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.add(st.name, "def", ln, st)
            elif isinstance(st, ast.ClassDef):
                self.add(st.name, "class", ln, st)
            elif isinstance(st, ast.Assign):
                for t in st.targets:
                    self._add_target(t, st.value, ln)
                self._walrus(st.value)
            elif isinstance(st, ast.AnnAssign):
                if isinstance(st.target, ast.Name):
                    self.add(st.target.id, "annassign", ln, st)
            elif isinstance(st, ast.AugAssign):
                if isinstance(st.target, ast.Name):
                    if not any(b.name == st.target.id for b in self._bindings):
                        self.add(st.target.id, "assign", ln, None)
            elif isinstance(st, (ast.For, ast.AsyncFor)):
                self._add_target(st.target, None, ln, "stmt")
                self._walrus(st.iter)
                self._collect_stmts(st.body)
                self._collect_stmts(st.orelse)
            elif isinstance(st, (ast.With, ast.AsyncWith)):
                for item in st.items:
                    if item.optional_vars is not None:
                        self._add_target(item.optional_vars, None, ln, "stmt")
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
                        mv = self.ctx.resolve_module(mod, level)
                        for n in self.ctx.module_public_names(mv):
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
            if b.name == name and b.lineno <= line:
                if best is None or b.lineno >= best.lineno:
                    best = b
        return best

    def visible(self, line=INF):
        out = {}
        for b in self.bindings:
            if b.lineno <= line:
                prev = out.get(b.name)
                if prev is None or b.lineno >= prev.lineno:
                    out[b.name] = b
        return out


# ---------------------------------------------------------------------------
# Analysis context
# ---------------------------------------------------------------------------

class Context:
    def __init__(self, path):
        self.path = os.path.abspath(path)
        self.dir = os.path.dirname(self.path)
        self.scopes = {}
        self.module_cache = {}
        self._loading = set()
        self._infer_depth = 0

    def scope_for(self, node, parent):
        key = id(node)
        s = self.scopes.get(key)
        if s is None:
            s = Scope(node, parent, self)
            self.scopes[key] = s
        return s

    # -- modules -----------------------------------------------------------
    def _local_module_path(self, base, dotted):
        parts = [p for p in dotted.split(".") if p] if dotted else []
        cand = os.path.join(base, *parts) if parts else base
        if parts and os.path.isfile(cand + ".py"):
            return cand + ".py", None
        if os.path.isdir(cand) and os.path.isfile(os.path.join(cand, "__init__.py")):
            return os.path.join(cand, "__init__.py"), cand
        if not parts and os.path.isdir(cand):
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
            if filepath:
                try:
                    with open(filepath, "rb") as f:
                        text = f.read().decode("utf-8")
                except Exception:
                    text = ""
                tree = tolerant_parse(text.splitlines())
                sub = Context(filepath)
                sub.module_cache = self.module_cache
                sub._loading = self._loading
                scope = Scope(tree, None, sub)
                scope.bindings  # force collection while guard active
            mv = ModuleValue(name, scope=scope, path=pkgdir)
            self.module_cache[key] = mv
            return mv
        finally:
            self._loading.discard(key)

    def resolve_module(self, dotted, level=0):
        if level:
            base = self.dir
            for _ in range(level - 1):
                base = os.path.dirname(base)
            fp, pk = self._local_module_path(base, dotted)
            if fp or pk:
                return self._load_local(dotted or os.path.basename(base), fp, pk)
            return None
        if not dotted:
            return None
        fp, pk = self._local_module_path(self.dir, dotted)
        if fp or pk:
            return self._load_local(dotted, fp, pk)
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

    def module_public_names(self, mv):
        return [n for n in self.module_attr_names(mv) if not n.startswith("_")]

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

    def module_attr_value(self, mv, attr):
        if mv.obj is not None:
            try:
                return wrap_runtime(getattr(mv.obj, attr))
            except Exception:
                pass
            try:
                return self.resolve_module(mv.obj.__name__ + "." + attr)
            except Exception:
                return None
        if mv.scope is not None:
            b = mv.scope.lookup(attr)
            if b is not None:
                return b.scope.ctx.binding_value(b)
        if mv.path:
            fp, pk = self._local_module_path(mv.path, attr)
            if fp or pk:
                return self._load_local(attr, fp, pk)
        return None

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
                out[n] = b.scope.ctx.binding_entry(b)
        if mv.path:
            try:
                for fn in os.listdir(mv.path):
                    if fn.endswith(".py") and fn != "__init__.py":
                        n = fn[:-3]
                        if n.isidentifier() and not n.startswith("_") and n not in out:
                            out[n] = ("module", "module " + n)
            except OSError:
                pass
        return out

    # -- bindings ----------------------------------------------------------
    def binding_value(self, b):
        self._infer_depth += 1
        try:
            if self._infer_depth > 40:
                return None
            k = b.kind
            if k == "def":
                return FuncValue(b.node, b.scope)
            if k == "class":
                return ClassValue(b.node, b.scope)
            if k == "import":
                return self.resolve_module(b.extra)
            if k == "from":
                mod, level, attr = b.extra
                mv = self.resolve_module(mod, level)
                if mv is None:
                    return None
                v = self.module_attr_value(mv, attr)
                if v is None and (mv.obj is None):
                    sub = self.resolve_module((mod + "." if mod else "") + attr, level)
                    return sub
                return v
            if k == "assign" or k == "selfattr":
                if b.node is None:
                    return None
                return self.infer(b.node, b.scope)
            if k == "annassign":
                st = b.node
                if st.value is not None:
                    v = self.infer(st.value, b.scope)
                    if v is not None:
                        return v
                return self._instance_from_annotation(st.annotation, b.scope)
            if k == "param":
                return self._param_value(b)
            return None
        finally:
            self._infer_depth -= 1

    def _instance_from_annotation(self, ann, scope):
        if ann is None:
            return None
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value, mode="eval").body
            except SyntaxError:
                return None
        v = self.infer(ann, scope)
        if isinstance(v, (ClassValue, RTClass)):
            return InstanceValue(v)
        return None

    def _param_value(self, b):
        fn = b.scope.node
        idx = b.extra
        parent = b.scope.parent
        if idx == 0 and parent is not None and parent.is_class and isinstance(
            fn, (ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            decos = [d.id for d in fn.decorator_list if isinstance(d, ast.Name)]
            cls = ClassValue(parent.node, parent.parent)
            if "staticmethod" in decos:
                pass
            elif "classmethod" in decos:
                return cls
            else:
                return InstanceValue(cls)
        v = self._instance_from_annotation(b.node.annotation, b.scope.parent or b.scope)
        if v is not None:
            return v
        if idx == -1:
            return InstanceValue(RTClass(tuple))
        if idx == -3:
            return InstanceValue(RTClass(dict))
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
            return value_entry(n, self.binding_value(b))
        if k == "param":
            return ("param", "param " + n)
        if k in ("assign", "annassign", "selfattr"):
            v = self.binding_value(b)
            if isinstance(v, InstanceValue):
                return ("instance", "instance of " + v.cls.name)
            return ("statement", "statement")
        return ("statement", "statement")

    # -- name lookup -------------------------------------------------------
    def lookup_name(self, name, scope, line=INF):
        first = True
        s = scope
        while s is not None:
            if first or not s.is_class:
                b = s.lookup(name, line)
                if b is not None:
                    return s.ctx.binding_value(b)
            first = False
            s = s.parent
        if hasattr(builtins, name):
            return wrap_runtime(getattr(builtins, name))
        return None

    # -- inference ---------------------------------------------------------
    def infer(self, node, scope, line=INF):
        self._infer_depth += 1
        try:
            if self._infer_depth > 40:
                return None
            return self._infer(node, scope, line)
        except RecursionError:
            return None
        finally:
            self._infer_depth -= 1

    def _infer(self, node, scope, line):
        if isinstance(node, ast.Constant):
            return InstanceValue(RTClass(type(node.value)))
        if isinstance(node, ast.JoinedStr):
            return InstanceValue(RTClass(str))
        lit = {
            ast.List: list, ast.ListComp: list, ast.Dict: dict, ast.DictComp: dict,
            ast.Set: set, ast.SetComp: set, ast.Tuple: tuple,
        }
        for t, py in lit.items():
            if isinstance(node, t):
                return InstanceValue(RTClass(py))
        if isinstance(node, ast.GeneratorExp):
            return InstanceValue(RTClass(type(x for x in ())))
        if isinstance(node, ast.Lambda):
            return RTFunc(lambda: None)
        if isinstance(node, ast.Name):
            return self.lookup_name(node.id, scope, line)
        if isinstance(node, ast.NamedExpr):
            return self.infer(node.value, scope, line)
        if isinstance(node, ast.Attribute):
            base = self.infer(node.value, scope, line)
            if base is None:
                return None
            return self.attr_value(base, node.attr)
        if isinstance(node, ast.Call):
            f = self.infer(node.func, scope, line)
            if isinstance(f, (ClassValue, RTClass)):
                return InstanceValue(f)
            if isinstance(f, FuncValue):
                return self._infer_return(f)
            return None
        if isinstance(node, ast.BinOp):
            l = self.infer(node.left, scope, line)
            r = self.infer(node.right, scope, line)
            if isinstance(l, InstanceValue) and isinstance(r, InstanceValue):
                if isinstance(l.cls, RTClass) and isinstance(r.cls, RTClass):
                    if l.cls.obj is r.cls.obj:
                        if isinstance(node.op, ast.Div) and l.cls.obj is int:
                            return InstanceValue(RTClass(float))
                        return l
                    nums = (bool, int, float, complex)
                    if l.cls.obj in nums and r.cls.obj in nums:
                        return InstanceValue(RTClass(max(l.cls.obj, r.cls.obj, key=nums.index)))
            return None
        if isinstance(node, ast.BoolOp):
            return None
        if isinstance(node, ast.Compare):
            return InstanceValue(RTClass(bool))
        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not):
                return InstanceValue(RTClass(bool))
            return self.infer(node.operand, scope, line)
        return None

    def _infer_return(self, fv):
        fscope = self.scope_for(fv.node, fv.scope)
        for sub in self._walk_no_nested(fv.node.body):
            if isinstance(sub, ast.Return) and sub.value is not None:
                v = fscope.ctx.infer(sub.value, fscope)
                if v is not None:
                    return v
        ann = getattr(fv.node, "returns", None)
        if ann is not None:
            return self._instance_from_annotation(ann, fv.scope)
        return None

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
        cscope = self.scope_for(cv.node, cv.scope)
        for base in reversed(cv.node.bases):
            bv = cv.scope.ctx.infer(base, cv.scope)
            if isinstance(bv, ClassValue):
                out.update(bv.scope.ctx.class_bindings(bv, seen))
        out.update(cscope.visible())
        return out

    def self_bindings(self, cv, seen=None):
        if seen is None:
            seen = set()
        if id(cv.node) in seen:
            return {}
        seen.add(id(cv.node))
        out = {}
        for base in reversed(cv.node.bases):
            bv = cv.scope.ctx.infer(base, cv.scope)
            if isinstance(bv, ClassValue):
                out.update(bv.scope.ctx.self_bindings(bv, seen))
        cscope = self.scope_for(cv.node, cv.scope)
        for st in cv.node.body:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)) and st.name == "__init__":
                args = list(getattr(st.args, "posonlyargs", [])) + list(st.args.args)
                if not args:
                    continue
                selfname = args[0].arg
                fscope = self.scope_for(st, cscope)
                for sub in self._walk_no_nested(st.body):
                    targets = []
                    value = None
                    if isinstance(sub, ast.Assign):
                        targets = sub.targets
                        value = sub.value
                    elif isinstance(sub, ast.AnnAssign):
                        targets = [sub.target]
                        value = sub.value
                    elif isinstance(sub, ast.AugAssign):
                        targets = [sub.target]
                    flat = []
                    for t in targets:
                        if isinstance(t, (ast.Tuple, ast.List)):
                            flat.extend((e, None) for e in t.elts)
                        else:
                            flat.append((t, value))
                    for t, v in flat:
                        if (
                            isinstance(t, ast.Attribute)
                            and isinstance(t.value, ast.Name)
                            and t.value.id == selfname
                        ):
                            if t.attr not in out or out[t.attr].scope is not fscope:
                                out[t.attr] = Binding(t.attr, "selfattr", sub.lineno, v, fscope)
        return out

    def attr_entries(self, value):
        """Return dict name -> (type, description)."""
        if isinstance(value, ModuleValue):
            return self.module_attr_entries(value)
        if isinstance(value, ClassValue):
            return {n: b.scope.ctx.binding_entry(b) for n, b in self.class_bindings(value).items()}
        if isinstance(value, InstanceValue) and isinstance(value.cls, ClassValue):
            out = {}
            for n, b in self.self_bindings(value.cls).items():
                out[n] = b.scope.ctx.binding_entry(b)
            for n, b in self.class_bindings(value.cls).items():
                out[n] = b.scope.ctx.binding_entry(b)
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

    def attr_value(self, value, attr):
        if isinstance(value, ModuleValue):
            return self.module_attr_value(value, attr)
        if isinstance(value, ClassValue):
            b = self.class_bindings(value).get(attr)
            return b.scope.ctx.binding_value(b) if b else None
        if isinstance(value, InstanceValue) and isinstance(value.cls, ClassValue):
            b = self.class_bindings(value.cls).get(attr)
            if b is None:
                b = self.self_bindings(value.cls).get(attr)
            if b is None:
                return None
            v = b.scope.ctx.binding_value(b)
            if isinstance(v, FuncValue) and b.kind == "def":
                return BoundFunc(v)
            return v
        obj = None
        if isinstance(value, RTClass):
            obj = value.obj
        elif isinstance(value, InstanceValue) and isinstance(value.cls, RTClass):
            obj = value.cls.obj
        if obj is not None:
            try:
                return wrap_runtime(getattr(obj, attr))
            except Exception:
                return None
        return None


class BoundFunc(FuncValue):
    def __init__(self, fv):
        FuncValue.__init__(self, fv.node, fv.scope)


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

    ctx = Context(path)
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
        value = ctx.infer(expr, scope, line)
        if value is None:
            return []
        entries = ctx.attr_entries(value)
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


def main(argv):
    args = [a for a in argv if a != "--fuzzy"]
    fuzzy = len(args) != len(argv)
    if len(args) != 4 or args[0] != "complete":
        sys.stderr.write("usage: sith.py complete <file> <line> <col> [--fuzzy]\n")
        return 1
    _, path, line_s, col_s = args
    try:
        line = int(line_s)
        col = int(col_s)
    except ValueError:
        sys.stderr.write("error: line and column must be integers\n")
        return 1
    if not os.path.isfile(path):
        sys.stderr.write("error: file not found: %s\n" % path)
        return 1
    try:
        comps = complete(path, line, col, fuzzy)
    except UnicodeDecodeError:
        sys.stderr.write("error: file is not valid UTF-8\n")
        return 1
    except (ValueError, OSError) as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    sys.stdout.write(json.dumps({"completions": comps}, separators=(",", ":"), ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.setrecursionlimit(10000)
    sys.exit(main(sys.argv[1:]))
