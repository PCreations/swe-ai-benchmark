#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool (autocompletion)."""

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
import types

KEYWORDS = sorted(k for k in keyword.kwlist if not k.startswith("__"))
KEYWORD_SET = set(KEYWORDS)
BLOCKED_IMPORTS = {"antigravity", "this", "__hello__", "__phello__"}
MAX_DEPTH = 40


class SithError(Exception):
    pass


# ---------------------------------------------------------------------------
# Tolerant parsing
# ---------------------------------------------------------------------------

def _indent_of(line):
    return len(line) - len(line.lstrip(" \t"))


def _is_blank(line):
    s = line.strip()
    return not s or s.startswith("#")


def _next_nonblank(lines, idx):
    for j in range(idx + 1, len(lines)):
        if not _is_blank(lines[j]):
            return j
    return None


_DEF_RE = re.compile(r"^(\s*)(async\s+def|def)\s+([A-Za-z_]\w*)")
_CLASS_RE = re.compile(r"^(\s*)class\s+([A-Za-z_]\w*)")


def _patch_line(lines, idx):
    """Replace line idx with something syntactically harmless."""
    line = lines[idx]
    ind = line[: _indent_of(line)]
    stripped = line.strip()
    nxt = _next_nonblank(lines, idx)
    has_body = nxt is not None and _indent_of(lines[nxt]) > len(ind)
    if has_body:
        m = _DEF_RE.match(line)
        if m:
            kw = "async def" if m.group(2).startswith("async") else "def"
            return ind + "%s %s(*args, **kwargs):" % (kw, m.group(3))
        m = _CLASS_RE.match(line)
        if m:
            return ind + "class %s:" % m.group(2)
        if stripped.endswith(":") or stripped.split(" ")[0] in (
            "if", "elif", "else", "for", "while", "try", "except", "finally",
            "with", "async",
        ):
            return ind + "if True:"
        return ind + "pass"
    if not stripped:
        return ""
    return ind + "pass"


def _line_depths(lines):
    """Bracket depth at the start of each line (strings/comments skipped)."""
    depths = []
    depth = 0
    quote = None
    for line in lines:
        depths.append(depth if quote is None else max(depth, 1))
        i = 0
        n = len(line)
        while i < n:
            c = line[i]
            if quote:
                if c == "\\":
                    i += 2
                    continue
                if line.startswith(quote, i):
                    i += len(quote)
                    quote = None
                    continue
                i += 1
                continue
            if c == "#":
                break
            if c in "\"'":
                if line.startswith(c * 3, i):
                    quote = c * 3
                    i += 3
                else:
                    quote = c
                    i += 1
                continue
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth = max(0, depth - 1)
            i += 1
        if quote is not None and len(quote) == 1:
            quote = None
    return depths


def tolerant_parse(source):
    try:
        return ast.parse(source)
    except (SyntaxError, ValueError):
        pass
    except Exception:
        pass
    lines = source.split("\n")
    patched = set()
    for _ in range(max(50, len(lines) * 3)):
        try:
            return ast.parse("\n".join(lines))
        except SyntaxError as e:
            lineno = e.lineno
            msg = (e.msg or "").lower()
            if lineno is None or lineno < 1:
                break
            idx = min(lineno, len(lines)) - 1
            depths = _line_depths(lines)
            if depths[idx] > 0:
                j = idx
                while j > 0 and depths[j] > 0:
                    j -= 1
                if (j, "patch") not in patched:
                    patched.add((j, "patch"))
                    lines[j] = _patch_line(lines, j)
                    continue
            if "expected an indented block" in msg:
                # find opener before idx and give it an inline body
                j = idx - 1
                while j >= 0 and _is_blank(lines[j]):
                    j -= 1
                if j >= 0 and (j, "body") not in patched:
                    patched.add((j, "body"))
                    lines[j] = lines[j].rstrip() + " pass"
                    continue
            if "unexpected indent" in msg or "unindent" in msg:
                if (idx, "blank") not in patched:
                    patched.add((idx, "blank"))
                    lines[idx] = ""
                    continue
            if (idx, "patch") not in patched:
                patched.add((idx, "patch"))
                new = _patch_line(lines, idx)
                if new != lines[idx]:
                    lines[idx] = new
                    continue
            if (idx, "blank") not in patched:
                patched.add((idx, "blank"))
                if lines[idx] != "":
                    lines[idx] = ""
                    continue
            # error persists on this line: patch the previous non-blank line
            j = idx - 1
            while j >= 0 and (lines[j].strip() == "" or (j, "patch") in patched):
                j -= 1
            if j < 0:
                break
            patched.add((j, "patch"))
            lines[j] = _patch_line(lines, j)
        except (ValueError, Exception):
            break
    # last resort: progressively shorter prefixes
    orig = source.split("\n")
    n = len(orig)
    while n > 0:
        n -= 1
        try:
            return ast.parse("\n".join(orig[:n]))
        except Exception:
            continue
    return ast.parse("")


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

class ModuleVal:
    def __init__(self, name, real=None, info=None):
        self.name = name
        self.real = real
        self.info = info


class ClassVal:
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope  # defining scope

    @property
    def name(self):
        return self.node.name


class PyClassVal:
    def __init__(self, cls):
        self.cls = cls

    @property
    def name(self):
        return getattr(self.cls, "__name__", "object")


class InstanceVal:
    def __init__(self, cls):
        self.cls = cls


class FuncVal:
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope


class PyFuncVal:
    def __init__(self, obj):
        self.obj = obj


def wrap_pyobj(obj):
    if isinstance(obj, types.ModuleType):
        return ModuleVal(obj.__name__, real=obj)
    if inspect.isclass(obj):
        return PyClassVal(obj)
    if inspect.isroutine(obj):
        return PyFuncVal(obj)
    return InstanceVal(PyClassVal(type(obj)))


def describe_value(name, val):
    if isinstance(val, ModuleVal):
        return "module", "module %s" % name
    if isinstance(val, (ClassVal, PyClassVal)):
        return "class", "class %s" % name
    if isinstance(val, (FuncVal, PyFuncVal)):
        return "function", "def %s(...)" % name
    if isinstance(val, InstanceVal):
        return "instance", "instance of %s" % val.cls.name
    return "statement", "statement"


# ---------------------------------------------------------------------------
# Scopes and bindings
# ---------------------------------------------------------------------------

class Binding:
    __slots__ = ("name", "lineno", "kind", "node", "data", "scope")

    def __init__(self, name, lineno, kind, node, data, scope):
        self.name = name
        self.lineno = lineno
        self.kind = kind
        self.node = node
        self.data = data
        self.scope = scope


class Scope:
    def __init__(self, kind, node, parent, module):
        self.kind = kind  # 'module' | 'function' | 'class'
        self.node = node
        self.parent = parent
        self.module = module
        self._bindings = None

    @property
    def bindings(self):
        if self._bindings is None:
            self._bindings = []
            BindingCollector(self).collect()
        return self._bindings

    def add(self, name, lineno, kind, node, data=None):
        self._bindings.append(Binding(name, lineno, kind, node, data, self))

    def end_line(self):
        return getattr(self.node, "end_lineno", None) or 10 ** 9


class BindingCollector:
    def __init__(self, scope):
        self.scope = scope

    def add(self, *a, **k):
        self.scope.add(*a, **k)

    def collect(self):
        node = self.scope.node
        if self.scope.kind == "function":
            args = node.args
            allargs = list(getattr(args, "posonlyargs", [])) + list(args.args)
            for i, a in enumerate(allargs):
                self.add(a.arg, node.lineno, "param", a, ("pos", i))
            if args.vararg:
                self.add(args.vararg.arg, node.lineno, "param", args.vararg, ("var", 0))
            for a in args.kwonlyargs:
                self.add(a.arg, node.lineno, "param", a, ("kw", 0))
            if args.kwarg:
                self.add(args.kwarg.arg, node.lineno, "param", args.kwarg, ("kwarg", 0))
        self.visit_body(node.body)

    def visit_body(self, body):
        for s in body:
            self.visit_stmt(s)

    def walrus(self, node):
        stack = [node]
        while stack:
            n = stack.pop()
            if isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name):
                self.add(n.target.id, n.lineno, "assign", n, n.value)
            if isinstance(n, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef,
                              ast.ClassDef)):
                continue
            for c in ast.iter_child_nodes(n):
                if isinstance(c, ast.expr) or isinstance(c, ast.comprehension):
                    stack.append(c)

    def target(self, t, value, kind, lineno):
        if isinstance(t, ast.Name):
            self.add(t.id, lineno, kind, t, value)
        elif isinstance(t, (ast.Tuple, ast.List)):
            vals = None
            if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(t.elts) \
                    and not any(isinstance(e, ast.Starred) for e in t.elts):
                vals = value.elts
            for i, e in enumerate(t.elts):
                self.target(e, vals[i] if vals else None, kind, lineno)
        elif isinstance(t, ast.Starred):
            self.target(t.value, None, kind, lineno)

    def visit_stmt(self, s):
        ln = s.lineno
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self.add(s.name, ln, "def", s)
            return
        if isinstance(s, ast.ClassDef):
            self.add(s.name, ln, "class", s)
            return
        if isinstance(s, ast.Import):
            for a in s.names:
                if a.asname:
                    self.add(a.asname, ln, "import", s, a.name)
                else:
                    self.add(a.name.split(".")[0], ln, "import", s, a.name.split(".")[0])
            return
        if isinstance(s, ast.ImportFrom):
            for a in s.names:
                if a.name == "*":
                    self.add("*", ln, "star", s, (s.module, s.level or 0))
                else:
                    self.add(a.asname or a.name, ln, "from", s,
                             (s.module, s.level or 0, a.name))
            return
        if isinstance(s, ast.Assign):
            self.walrus(s.value)
            for t in s.targets:
                self.target(t, s.value, "assign", ln)
            return
        if isinstance(s, ast.AnnAssign):
            if s.value is not None:
                self.walrus(s.value)
            if isinstance(s.target, ast.Name):
                self.add(s.target.id, ln, "annassign", s, (s.value, s.annotation))
            return
        if isinstance(s, ast.AugAssign):
            if isinstance(s.target, ast.Name):
                name = s.target.id
                if not any(b.name == name for b in self.scope._bindings):
                    self.add(name, ln, "statement", s)
            return
        if isinstance(s, (ast.For, ast.AsyncFor)):
            self.walrus(s.iter)
            self.target(s.target, None, "statement", ln)
            self.visit_body(s.body)
            self.visit_body(s.orelse)
            return
        if isinstance(s, (ast.While, ast.If)):
            self.walrus(s.test)
            self.visit_body(s.body)
            self.visit_body(s.orelse)
            return
        if isinstance(s, (ast.With, ast.AsyncWith)):
            for it in s.items:
                self.walrus(it.context_expr)
                if it.optional_vars is not None:
                    self.target(it.optional_vars, None, "statement", ln)
            self.visit_body(s.body)
            return
        if isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
            self.visit_body(s.body)
            for h in s.handlers:
                if h.name:
                    self.add(h.name, h.lineno, "except", h, h.type)
                self.visit_body(h.body)
            self.visit_body(s.orelse)
            self.visit_body(s.finalbody)
            return
        if type(s).__name__ == "Match":
            self.walrus(s.subject)
            for c in s.cases:
                for n in ast.walk(c.pattern):
                    nm = getattr(n, "name", None)
                    if isinstance(nm, str):
                        self.add(nm, c.pattern.lineno, "statement", n)
                self.visit_body(c.body)
            return
        if isinstance(s, (ast.Expr, ast.Return)):
            if s.value is not None:
                self.walrus(s.value)
            return


# ---------------------------------------------------------------------------
# Analyzer
# ---------------------------------------------------------------------------

class ModuleInfo:
    def __init__(self, analyzer, path, source, tree, name):
        self.analyzer = analyzer
        self.path = path
        self.dir = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
        self.source = source
        self.tree = tree
        self.name = name
        self.scope = Scope("module", tree, None, self)
        self.scopes = {id(tree): self.scope}

    def scope_for(self, node, parent):
        sc = self.scopes.get(id(node))
        if sc is None:
            kind = "class" if isinstance(node, ast.ClassDef) else "function"
            sc = Scope(kind, node, parent, self)
            self.scopes[id(node)] = sc
        return sc


class Analyzer:
    def __init__(self):
        self.static_modules = {}
        self.guard = set()
        self.depth = 0

    # ---------------- module loading ----------------
    def load_static(self, path, name):
        path = os.path.abspath(path)
        if path in self.static_modules:
            return self.static_modules[path]
        try:
            with open(path, "rb") as f:
                src = f.read().decode("utf-8-sig")
        except Exception:
            return None
        info = ModuleInfo(self, path, src, tolerant_parse(src), name)
        self.static_modules[path] = info
        return info

    def find_local(self, base_dir, dotted):
        parts = [p for p in dotted.split(".") if p]
        if not parts:
            init = os.path.join(base_dir, "__init__.py")
            return init if os.path.isfile(init) else None
        p = os.path.join(base_dir, *parts)
        if os.path.isfile(p + ".py"):
            return p + ".py"
        init = os.path.join(p, "__init__.py")
        if os.path.isfile(init):
            return init
        return None

    def load_module(self, name, level, from_module):
        """Return ModuleVal or None."""
        base_dir = from_module.dir if from_module else os.getcwd()
        if level and level > 0:
            d = base_dir
            for _ in range(level - 1):
                d = os.path.dirname(d)
            path = self.find_local(d, name or "")
            if path:
                info = self.load_static(path, name or os.path.basename(d))
                if info:
                    return ModuleVal(name or os.path.basename(d), info=info)
            return None
        if not name:
            return None
        path = self.find_local(base_dir, name)
        if path:
            info = self.load_static(path, name)
            if info:
                return ModuleVal(name, info=info)
        return self.import_real(name)

    def import_real(self, name):
        if name.split(".")[0] in BLOCKED_IMPORTS:
            return None
        if name in sys.modules and sys.modules[name] is not None:
            return ModuleVal(name, real=sys.modules[name])
        try:
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                mod = importlib.import_module(name)
            return ModuleVal(name, real=mod)
        except BaseException:
            return None

    # ---------------- scope chain ----------------
    def chain(self, scope, line):
        """List of (scope, line_limit or None)."""
        res = [(scope, line)]
        p = scope.parent
        while p is not None:
            if p.kind == "module":
                res.append((p, line))
            elif p.kind == "function":
                res.append((p, None))
            p = p.parent
        return res

    @staticmethod
    def visible_bindings(scope, limit):
        """name -> last binding (respecting limit); star bindings listed separately."""
        named = {}
        stars = []
        for b in scope.bindings:
            if limit is not None and b.lineno > limit:
                continue
            if b.kind == "star":
                stars.append(b)
            else:
                named[b.name] = b
        return named, stars

    def lookup(self, name, scope, line):
        for sc, limit in self.chain(scope, line):
            named, stars = self.visible_bindings(sc, limit)
            cand = [b for b in sc.bindings if b.name == name and b.kind != "star"
                    and (limit is None or b.lineno <= limit)]
            cand = [b for b in cand if id(b) not in self.guard]
            if cand:
                return cand[-1]
            for st in reversed(stars):
                mod = self.load_module(st.data[0], st.data[1], sc.module)
                if mod is not None and not name.startswith("_"):
                    v = self.module_attr(mod, name)
                    if v is not None:
                        return v
        if hasattr(builtins, name):
            return wrap_pyobj(getattr(builtins, name))
        return None

    # ---------------- inference ----------------
    def infer_binding(self, b):
        if not isinstance(b, Binding):
            return b
        if id(b) in self.guard or self.depth > MAX_DEPTH:
            return None
        self.guard.add(id(b))
        self.depth += 1
        try:
            return self._infer_binding(b)
        except Exception:
            return None
        finally:
            self.depth -= 1
            self.guard.discard(id(b))

    def _infer_binding(self, b):
        sc = b.scope
        mod = sc.module
        if b.kind == "def":
            return FuncVal(b.node, sc)
        if b.kind == "class":
            return ClassVal(b.node, sc)
        if b.kind == "import":
            v = self.load_module(b.data, 0, mod)
            return v if v is not None else ModuleVal(b.data)
        if b.kind == "from":
            modname, level, attr = b.data
            m = self.load_module(modname, level, mod)
            if m is None:
                return None
            v = self.module_attr(m, attr)
            if v is None:
                full = ((modname + ".") if modname else "") + attr
                v = self.load_module(full, level, mod)
            return v
        if b.kind == "assign":
            if b.data is None:
                return None
            return self.infer(b.data, sc, b.lineno)
        if b.kind == "annassign":
            value, ann = b.data
            if value is not None:
                v = self.infer(value, sc, b.lineno)
                if v is not None:
                    return v
            return self.from_annotation(ann, sc, b.lineno)
        if b.kind == "except":
            if b.data is None:
                return None
            t = self.infer(b.data, sc, b.lineno)
            if isinstance(t, (ClassVal, PyClassVal)):
                return InstanceVal(t)
            return None
        if b.kind == "param":
            return self.infer_param(b)
        return None

    def from_annotation(self, ann, sc, line):
        if ann is None:
            return None
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value, mode="eval").body
            except Exception:
                return None
        t = self.infer(ann, sc, line)
        if isinstance(t, (ClassVal, PyClassVal)):
            return InstanceVal(t)
        return None

    def infer_param(self, b):
        fsc = b.scope
        fn = fsc.node
        kind, idx = b.data
        if kind == "pos" and idx == 0 and fsc.parent is not None \
                and fsc.parent.kind == "class":
            decos = [d.id if isinstance(d, ast.Name) else getattr(d, "attr", "")
                     for d in fn.decorator_list]
            if "staticmethod" not in decos:
                cls = ClassVal(fsc.parent.node, fsc.parent.parent)
                if "classmethod" in decos or fn.name == "__new__":
                    return cls
                return InstanceVal(cls)
        if b.node.annotation is not None:
            v = self.from_annotation(b.node.annotation, fsc.parent or fsc, fn.lineno)
            if v is not None:
                return v
        if kind == "var":
            return InstanceVal(PyClassVal(tuple))
        if kind == "kwarg":
            return InstanceVal(PyClassVal(dict))
        if kind in ("pos", "kw"):
            args = fn.args
            default = None
            if kind == "pos":
                allargs = list(getattr(args, "posonlyargs", [])) + list(args.args)
                off = len(allargs) - len(args.defaults)
                if idx >= off:
                    default = args.defaults[idx - off]
            else:
                i = args.kwonlyargs.index(b.node)
                default = args.kw_defaults[i]
            if default is not None and not (isinstance(default, ast.Constant)
                                            and default.value is None):
                return self.infer(default, fsc.parent or fsc, fn.lineno)
        return None

    def infer(self, e, scope, line):
        if self.depth > MAX_DEPTH:
            return None
        self.depth += 1
        try:
            return self._infer(e, scope, line)
        except Exception:
            return None
        finally:
            self.depth -= 1

    def _infer(self, e, scope, line):
        if isinstance(e, ast.Constant):
            return InstanceVal(PyClassVal(type(e.value)))
        if isinstance(e, ast.JoinedStr):
            return InstanceVal(PyClassVal(str))
        if isinstance(e, (ast.List, ast.ListComp)):
            return InstanceVal(PyClassVal(list))
        if isinstance(e, (ast.Dict, ast.DictComp)):
            return InstanceVal(PyClassVal(dict))
        if isinstance(e, (ast.Set, ast.SetComp)):
            return InstanceVal(PyClassVal(set))
        if isinstance(e, ast.Tuple):
            return InstanceVal(PyClassVal(tuple))
        if isinstance(e, ast.GeneratorExp):
            return InstanceVal(PyClassVal(types.GeneratorType))
        if isinstance(e, ast.Lambda):
            return InstanceVal(PyClassVal(types.FunctionType))
        if isinstance(e, ast.Compare):
            return InstanceVal(PyClassVal(bool))
        if isinstance(e, ast.UnaryOp):
            if isinstance(e.op, ast.Not):
                return InstanceVal(PyClassVal(bool))
            return self.infer(e.operand, scope, line)
        if isinstance(e, ast.BinOp):
            left = self.infer(e.left, scope, line)
            if isinstance(left, InstanceVal) and isinstance(left.cls, PyClassVal):
                right = self.infer(e.right, scope, line)
                if isinstance(e.op, ast.Div) and left.cls.cls is int:
                    return InstanceVal(PyClassVal(float))
                if isinstance(right, InstanceVal) and isinstance(right.cls, PyClassVal) \
                        and left.cls.cls is int and right.cls.cls in (float, complex):
                    return right
                if isinstance(e.op, ast.Mod) and left.cls.cls in (str, bytes):
                    return left
                return left
            return left if isinstance(left, InstanceVal) else None
        if isinstance(e, ast.BoolOp):
            return self.infer(e.values[0], scope, line)
        if isinstance(e, ast.IfExp):
            return self.infer(e.body, scope, line)
        if isinstance(e, ast.NamedExpr):
            return self.infer(e.value, scope, line)
        if isinstance(e, ast.Await):
            return None
        if isinstance(e, ast.Name):
            return self.infer_binding(self.lookup(e.id, scope, line))
        if isinstance(e, ast.Attribute):
            base = self.infer(e.value, scope, line)
            if base is None:
                return None
            return self.get_attr(base, e.attr)
        if isinstance(e, ast.Call):
            f = self.infer(e.func, scope, line)
            return self.call(f)
        return None

    def call(self, f):
        if isinstance(f, ClassVal):
            return InstanceVal(f)
        if isinstance(f, PyClassVal):
            if f.cls is type:
                return None
            return InstanceVal(f)
        if isinstance(f, FuncVal):
            return self.infer_return(f)
        return None

    def infer_return(self, f):
        key = ("ret", id(f.node))
        if key in self.guard:
            return None
        self.guard.add(key)
        try:
            fsc = f.scope.module.scope_for(f.node, f.scope)
            if f.node.returns is not None:
                v = self.from_annotation(f.node.returns, f.scope, f.node.lineno)
                if v is not None:
                    return v
            end = 10 ** 9
            for r in self._returns(f.node.body):
                if r.value is None:
                    continue
                v = self.infer(r.value, fsc, end)
                if v is not None:
                    return v
            return None
        finally:
            self.guard.discard(key)

    def _returns(self, body):
        stack = list(reversed(body))
        while stack:
            n = stack.pop()
            if isinstance(n, ast.Return):
                yield n
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                              ast.Lambda)):
                continue
            children = [c for c in ast.iter_child_nodes(n) if isinstance(c, ast.stmt)
                        or isinstance(c, ast.excepthandler)
                        or type(c).__name__ == "match_case"]
            stack.extend(reversed(children))

    # ---------------- attributes ----------------
    def module_attr(self, mod, name):
        if mod.real is not None:
            try:
                return wrap_pyobj(getattr(mod.real, name))
            except Exception:
                return self.import_real(mod.real.__name__ + "." + name)
        if mod.info is not None:
            sc = mod.info.scope
            cand = [b for b in sc.bindings if b.name == name and b.kind != "star"]
            if cand:
                return self.infer_binding(cand[-1])
            if not name.startswith("_"):
                for st in reversed([b for b in sc.bindings if b.kind == "star"]):
                    key = ("star", id(st), name)
                    if key in self.guard:
                        continue
                    self.guard.add(key)
                    try:
                        m = self.load_module(st.data[0], st.data[1], mod.info)
                        if m is not None:
                            v = self.module_attr(m, name)
                            if v is not None:
                                return v
                    finally:
                        self.guard.discard(key)
            if os.path.basename(mod.info.path) == "__init__.py":
                path = self.find_local(os.path.dirname(mod.info.path), name)
                if path:
                    info = self.load_static(path, name)
                    if info:
                        return ModuleVal(name, info=info)
        return None

    def class_bases(self, cls):
        res = []
        for be in cls.node.bases:
            v = self.infer(be, cls.scope, cls.node.lineno)
            if isinstance(v, (ClassVal, PyClassVal)):
                res.append(v)
        return res

    def class_scope(self, cls):
        return cls.scope.module.scope_for(cls.node, cls.scope)

    def class_attr(self, cls, name, seen=None):
        seen = seen or set()
        if isinstance(cls, PyClassVal):
            try:
                raw = getattr(cls.cls, name)
                sample = _sample_instance(cls.cls)
                if sample is not None and (inspect.isgetsetdescriptor(raw)
                                           or inspect.ismemberdescriptor(raw)):
                    raw = getattr(sample, name)
                return wrap_pyobj(raw)
            except Exception:
                return None
        if id(cls.node) in seen:
            return None
        seen.add(id(cls.node))
        sc = self.class_scope(cls)
        cand = [b for b in sc.bindings if b.name == name and b.kind != "star"]
        if cand:
            return self.infer_binding(cand[-1])
        for base in self.class_bases(cls):
            if isinstance(base, PyClassVal) and base.cls is object:
                continue
            v = self.class_attr(base, name, seen)
            if v is not None:
                return v
        return None

    def self_attrs(self, cls, seen=None):
        """name -> (ast value or None, init scope, lineno) from __init__ self.x = ..."""
        seen = seen or set()
        res = {}
        if not isinstance(cls, ClassVal) or id(cls.node) in seen:
            return res
        seen.add(id(cls.node))
        for base in reversed(self.class_bases(cls)):
            res.update(self.self_attrs(base, seen))
        sc = self.class_scope(cls)
        init = None
        for s in cls.node.body:
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and s.name == "__init__":
                init = s
        if init is None:
            return res
        allargs = list(getattr(init.args, "posonlyargs", [])) + list(init.args.args)
        if not allargs:
            return res
        selfname = allargs[0].arg
        fsc = cls.scope.module.scope_for(init, sc)
        for n in ast.walk(init):
            targets = []
            value = None
            if isinstance(n, ast.Assign):
                targets, value = n.targets, n.value
            elif isinstance(n, ast.AnnAssign):
                targets, value = [n.target], n.value
            elif isinstance(n, ast.AugAssign):
                targets, value = [n.target], None
            for t in targets:
                for tt in self._flatten(t):
                    if isinstance(tt, ast.Attribute) and isinstance(tt.value, ast.Name) \
                            and tt.value.id == selfname:
                        v = value if isinstance(t, ast.Attribute) else None
                        if tt.attr not in res or v is not None:
                            res[tt.attr] = (v, fsc, 10 ** 9)
        return res

    def _flatten(self, t):
        if isinstance(t, (ast.Tuple, ast.List)):
            out = []
            for e in t.elts:
                out.extend(self._flatten(e))
            return out
        if isinstance(t, ast.Starred):
            return self._flatten(t.value)
        return [t]

    def get_attr(self, val, name):
        if isinstance(val, ModuleVal):
            return self.module_attr(val, name)
        if isinstance(val, (ClassVal, PyClassVal)):
            return self.class_attr(val, name)
        if isinstance(val, InstanceVal):
            if isinstance(val.cls, ClassVal):
                attrs = self.self_attrs(val.cls)
                if name in attrs:
                    value, fsc, ln = attrs[name]
                    if value is not None:
                        return self.infer(value, fsc, ln)
                    return None
            return self.class_attr(val.cls, name)
        if isinstance(val, PyFuncVal):
            try:
                return wrap_pyobj(getattr(val.obj, name))
            except Exception:
                return None
        if isinstance(val, FuncVal):
            try:
                return wrap_pyobj(getattr(_sample_function, name))
            except Exception:
                return None
        return None

    # ---------------- listing ----------------
    def describe_binding(self, b):
        if b.kind == "def":
            return "function", "def %s(...)" % b.name
        if b.kind == "class":
            return "class", "class %s" % b.name
        if b.kind == "import":
            return "module", "module %s" % b.name
        if b.kind == "param":
            return "param", "param %s" % b.name
        if b.kind == "from":
            v = self.infer_binding(b)
            return describe_value(b.name, v)
        if b.kind in ("assign", "annassign", "except"):
            v = self.infer_binding(b)
            if isinstance(v, InstanceVal):
                return describe_value(b.name, v)
            return "statement", "statement"
        return "statement", "statement"

    def module_members(self, mod, seen=None):
        """name -> (type, description); public names only."""
        out = {}
        if mod.real is not None:
            try:
                names = dir(mod.real)
            except Exception:
                names = []
            for n in names:
                if n.startswith("_"):
                    continue
                try:
                    v = wrap_pyobj(getattr(mod.real, n))
                except Exception:
                    v = None
                out[n] = describe_value(n, v)
            return out
        if mod.info is not None:
            seen = seen or set()
            if mod.info.path in seen:
                return out
            seen.add(mod.info.path)
            sc = mod.info.scope
            for b in sc.bindings:
                if b.kind == "star":
                    m = self.load_module(b.data[0], b.data[1], mod.info)
                    if m is not None:
                        for k, v in self.module_members(m, seen).items():
                            out[k] = v
                elif not b.name.startswith("_"):
                    out[b.name] = b
            for k, v in list(out.items()):
                if isinstance(v, Binding):
                    out[k] = self.describe_binding(v)
        return out

    def pyclass_members(self, cls):
        out = {}
        sample = _sample_instance(cls)
        try:
            names = dir(cls)
        except Exception:
            names = []
        for n in names:
            try:
                raw = getattr(cls, n)
                if sample is not None and (inspect.isgetsetdescriptor(raw)
                                           or inspect.ismemberdescriptor(raw)):
                    raw = getattr(sample, n)
                v = wrap_pyobj(raw)
            except Exception:
                v = None
            out[n] = describe_value(n, v)
        return out

    def class_members(self, cls, seen=None):
        if isinstance(cls, PyClassVal):
            if cls.cls is object:
                return {}
            return self.pyclass_members(cls.cls)
        seen = seen or set()
        if id(cls.node) in seen:
            return {}
        seen.add(id(cls.node))
        out = {}
        for base in reversed(self.class_bases(cls)):
            out.update(self.class_members(base, seen))
        sc = self.class_scope(cls)
        last = {}
        for b in sc.bindings:
            if b.kind != "star":
                last[b.name] = b
        for n, b in last.items():
            out[n] = self.describe_binding(b)
        return out

    def members(self, val):
        if isinstance(val, ModuleVal):
            return self.module_members(val)
        if isinstance(val, (ClassVal, PyClassVal)):
            if isinstance(val, PyClassVal):
                return self.pyclass_members(val.cls)
            return self.class_members(val)
        if isinstance(val, InstanceVal):
            if isinstance(val.cls, PyClassVal):
                return self.pyclass_members(val.cls.cls)
            out = self.class_members(val.cls)
            for n, (value, fsc, ln) in self.self_attrs(val.cls).items():
                if n in out and out[n][0] in ("function", "class"):
                    continue
                v = self.infer(value, fsc, ln) if value is not None else None
                if isinstance(v, InstanceVal):
                    out[n] = describe_value(n, v)
                else:
                    out[n] = ("statement", "statement")
            return out
        if isinstance(val, PyFuncVal):
            return self.pyclass_members(type(val.obj))
        if isinstance(val, FuncVal):
            return self.pyclass_members(types.FunctionType)
        return {}

    def visible_names(self, scope, line):
        out = {}
        for sc, limit in self.chain(scope, line):
            named, stars = self.visible_bindings(sc, limit)
            local = {}
            for st in stars:
                m = self.load_module(st.data[0], st.data[1], sc.module)
                if m is not None:
                    for k, v in self.module_members(m).items():
                        local[k] = (st.lineno, v)
            for k, b in named.items():
                if k in local and local[k][0] > b.lineno:
                    continue
                local[k] = (b.lineno, b)
            for k, (_, v) in local.items():
                if k in out:
                    continue
                out[k] = self.describe_binding(v) if isinstance(v, Binding) else v
        for n in dir(builtins):
            if n in out or n in KEYWORD_SET:
                continue
            try:
                v = wrap_pyobj(getattr(builtins, n))
            except Exception:
                v = None
            out[n] = describe_value(n, v)
        return out


def _sample_function():
    pass


_SAFE_SAMPLES = (int, float, complex, str, bytes, bytearray, list, dict, set,
                 frozenset, tuple, bool, type(None))


def _sample_instance(cls):
    if cls in _SAFE_SAMPLES:
        try:
            return cls()
        except Exception:
            return None
    return None


# ---------------------------------------------------------------------------
# Cursor context
# ---------------------------------------------------------------------------

def _is_ident_char(c):
    return c == "_" or c.isalnum()


def line_state(text):
    """Return 'comment', 'string' or None for the text before the cursor."""
    i = 0
    n = len(text)
    quote = None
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
        if c == "#":
            return "comment"
        if c in "\"'":
            if text.startswith(c * 3, i):
                quote = c * 3
                i += 3
            else:
                quote = c
                i += 1
            continue
        i += 1
    return "string" if quote else None


def extract_receiver(text):
    """text ends with '.', return expression string before it (or None)."""
    j = len(text) - 2
    closers = {")": "(", "]": "[", "}": "{"}
    while j >= 0:
        c = text[j]
        if _is_ident_char(c):
            while j >= 0 and _is_ident_char(text[j]):
                j -= 1
        elif c in closers:
            depth = 0
            while j >= 0:
                ch = text[j]
                if ch in closers:
                    depth += 1
                elif ch in "([{":
                    depth -= 1
                    if depth == 0:
                        break
                elif ch in "\"'":
                    k = text.rfind(ch, 0, j)
                    if k < 0:
                        return None
                    j = k
                j -= 1
            if j < 0:
                return None
            j -= 1
        elif c in "\"'":
            if j >= 2 and text[j - 2:j + 1] == c * 3:
                k = text.rfind(c * 3, 0, j - 2)
                if k < 0:
                    return None
                j = k - 1
            else:
                k = j - 1
                while k >= 0:
                    if text[k] == c and (k == 0 or text[k - 1] != "\\"):
                        break
                    k -= 1
                if k < 0:
                    return None
                j = k - 1
        elif c == ".":
            j -= 1
            continue
        else:
            break
        if j >= 0 and text[j] == ".":
            j -= 1
            continue
        if j >= 0 and (_is_ident_char(text[j]) or text[j] in ")]}\"'"):
            continue
        break
    expr = text[j + 1:len(text) - 1].strip()
    return expr or None


def find_scope(info, lines, line, col):
    cur = lines[line - 1]
    before = cur[:col]
    if before.strip() == "":
        cindent = len(before)
    else:
        cindent = _indent_of(cur)

    def contains(d):
        if line <= d.lineno:
            return False
        if cindent <= d.col_offset:
            return False
        end = getattr(d, "end_lineno", None) or d.lineno
        if line <= end:
            return True
        for k in range(end + 1, line):
            ln = lines[k - 1]
            if _is_blank(ln):
                continue
            if _indent_of(ln) <= d.col_offset:
                return False
        return True

    scope = info.scope

    def search(body, scope):
        for s in body:
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if contains(s):
                    inner = info.scope_for(s, scope)
                    return search(s.body, inner) or inner
            else:
                for field in ("body", "orelse", "finalbody", "handlers", "cases"):
                    sub = getattr(s, field, None)
                    if isinstance(sub, list) and sub:
                        items = []
                        for x in sub:
                            if isinstance(x, ast.stmt):
                                items.append(x)
                            elif hasattr(x, "body"):
                                items.extend(x.body)
                        r = search(items, scope)
                        if r is not None:
                            return r
        return None

    return search(info.tree.body, scope) or scope


def fuzzy_match(query, name):
    q = query.lower()
    n = name.lower()
    i = 0
    for ch in n:
        if i < len(q) and ch == q[i]:
            i += 1
    return i == len(q)


def sort_key(item):
    name, is_kw = item
    if is_kw:
        group = 3
    elif name.startswith("__") and name.endswith("__") and len(name) > 4:
        group = 2
    elif name.startswith("_"):
        group = 1
    else:
        group = 0
    return (group, name.lower(), name)


def complete(path, line, col, fuzzy):
    if not os.path.isfile(path):
        raise SithError("file not found or not a regular file: %s" % path)
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise SithError("cannot read file: %s" % e)
    try:
        source = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SithError("file is not valid UTF-8")
    if source.startswith("\ufeff"):
        source = source[1:]
    lines = re.split(r"\r\n|\r|\n", source)
    if line < 1 or line > len(lines):
        raise SithError("line out of range")
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise SithError("column out of range")

    before = cur[:col]
    if line_state(before) is not None:
        return []
    k = len(before)
    while k > 0 and _is_ident_char(before[k - 1]):
        k -= 1
    prefix = before[k:]
    if prefix and prefix[0].isdigit():
        return []

    norm_source = "\n".join(lines)
    analyzer = Analyzer()
    tree = tolerant_parse(norm_source)
    info = ModuleInfo(analyzer, os.path.abspath(path), norm_source, tree,
                      os.path.splitext(os.path.basename(path))[0])
    scope = find_scope(info, lines, line, col)

    head = before[:k]
    attr_ctx = head.endswith(".")
    if attr_ctx:
        expr = extract_receiver(head)
        if not expr:
            return []
        if re.fullmatch(r"\d+", expr):
            return []
        try:
            node = ast.parse(expr, mode="eval").body
        except SyntaxError:
            return []
        val = analyzer.infer(node, scope, line)
        if val is None:
            return []
        members = analyzer.members(val)
        entries = [(n, t, d, False) for n, (t, d) in members.items()]
    else:
        names = analyzer.visible_names(scope, line)
        entries = [(n, t, d, False) for n, (t, d) in names.items()]
        entries += [(kw, "keyword", kw, True) for kw in KEYWORDS]

    results = []
    pl = prefix.lower()
    for n, t, d, is_kw in entries:
        if prefix:
            if fuzzy:
                if not fuzzy_match(prefix, n):
                    continue
            elif not n.lower().startswith(pl):
                continue
        results.append((n, t, d, is_kw))
    results.sort(key=lambda r: sort_key((r[0], r[3])))
    return [{"name": n, "complete": n[len(prefix):], "type": t, "description": d}
            for n, t, d, _ in results]


def main(argv):
    args = list(argv)
    fuzzy = False
    if "--fuzzy" in args:
        fuzzy = True
        args = [a for a in args if a != "--fuzzy"]
    if len(args) != 4 or args[0] != "complete":
        sys.stderr.write("usage: sith.py complete <file> <line> <col> [--fuzzy]\n")
        return 1
    try:
        line = int(args[2])
        col = int(args[3])
    except ValueError:
        sys.stderr.write("error: line and col must be integers\n")
        return 1
    try:
        comps = complete(args[1], line, col, fuzzy)
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    except RecursionError:
        comps = []
    sys.stdout.write(json.dumps({"completions": comps}, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    sys.setrecursionlimit(10000)
    sys.exit(main(sys.argv[1:]))
