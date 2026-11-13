#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool.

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
import types

PLACEHOLDER = "__sith__"
KEYWORDS = sorted(k for k in keyword.kwlist if not k.startswith("__"))
KEYWORD_SET = set(keyword.kwlist)
COMP_NODES = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
FUNC_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
SAMPLE_TYPES = (str, int, float, complex, bool, bytes, bytearray, list, tuple,
                dict, set, frozenset)
OPENERS = {"(": ")", "[": "]", "{": "}"}
CLOSERS = {")": "(", "]": "[", "}": "{"}


class SithError(Exception):
    pass


# ---------------------------------------------------------------------------
# Lexical helpers
# ---------------------------------------------------------------------------

def is_ident_char(c):
    return c == "_" or c.isalnum()


def lex(src):
    """Scan source; return (state, bracket_stack) at the end of ``src``.

    state is None, 'comment' or 'string'. bracket_stack is a list of
    (char, line) for unclosed brackets.
    """
    i = 0
    n = len(src)
    line = 1
    stack = []
    while i < n:
        c = src[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c == "#":
            j = src.find("\n", i)
            if j == -1:
                return "comment", stack
            i = j
            continue
        if c == "\\":
            i += 2
            continue
        if c in "\"'":
            if src.startswith(c * 3, i):
                q = c * 3
                i += 3
                while True:
                    if i >= n:
                        return "string", stack
                    ch = src[i]
                    if ch == "\\":
                        if i + 1 < n and src[i + 1] == "\n":
                            line += 1
                        i += 2
                        continue
                    if ch == "\n":
                        line += 1
                    if src.startswith(q, i):
                        i += 3
                        break
                    i += 1
            else:
                i += 1
                while True:
                    if i >= n:
                        return "string", stack
                    ch = src[i]
                    if ch == "\\":
                        if i + 1 < n and src[i + 1] == "\n":
                            line += 1
                        i += 2
                        continue
                    if ch == "\n":
                        break  # unterminated string; ends at newline
                    if ch == c:
                        i += 1
                        break
                    i += 1
            continue
        if c in OPENERS:
            stack.append((c, line))
        elif c in CLOSERS:
            if stack and stack[-1][0] == CLOSERS[c]:
                stack.pop()
        i += 1
    return None, stack


def match_back(s, i):
    """s[i] is a closing bracket; return index of matching opener or None."""
    depth = 0
    while i >= 0:
        c = s[i]
        if c in "\"'":
            j = string_start_back(s, i)
            if j is None:
                return None
            i = j - 1
            continue
        if c in CLOSERS:
            depth += 1
        elif c in OPENERS:
            depth -= 1
            if depth == 0:
                return i
        i -= 1
    return None


def string_start_back(s, i):
    """s[i] is a closing quote; return the start index of the literal."""
    q = s[i]
    if i >= 2 and s[i - 2:i + 1] == q * 3:
        j = s.rfind(q * 3, 0, i - 2)
        if j == -1:
            return None
        start = j
    else:
        j = i - 1
        while j >= 0:
            if s[j] == q:
                k = j - 1
                bs = 0
                while k >= 0 and s[k] == "\\":
                    bs += 1
                    k -= 1
                if bs % 2 == 0:
                    break
            j -= 1
        if j < 0:
            return None
        start = j
    while start > 0 and s[start - 1] in "rRbBuUfF":
        start -= 1
    return start


def scan_expr_back(s, dot):
    """s[dot] == '.'; return the start index of the expression before it."""
    j = dot
    while True:
        k = j
        if k > 0 and s[k - 1] in CLOSERS:
            k = match_back(s, k - 1)
            if k is None:
                return None
            if s[k] in "([" and k > 0 and (is_ident_char(s[k - 1]) or
                                           s[k - 1] in ")]}\"'"):
                j = k
                continue
        elif k > 0 and s[k - 1] in "\"'":
            k = string_start_back(s, k - 1)
            if k is None:
                return None
        elif k > 0 and is_ident_char(s[k - 1]):
            while k > 0 and is_ident_char(s[k - 1]):
                k -= 1
        else:
            return None
        if k > 0 and s[k - 1] == ".":
            j = k - 1
            continue
        return k


def leading_ws(line):
    return line[:len(line) - len(line.lstrip())]


# ---------------------------------------------------------------------------
# Error tolerant parsing
# ---------------------------------------------------------------------------

HEADER_RE = re.compile(r"(async\s+)?(def|class|if|elif|else|for|while|with|try|"
                       r"except|finally)\b")
DEF_RE = re.compile(r"(?:async\s+)?def\s+([^\W\d]\w*)")
ASSIGN_RE = re.compile(r"([^\W\d]\w*)\s*(?::[^=]*)?=(?!=)")
CLASS_RE = re.compile(r"class\s+([^\W\d]\w*)")


def _next_nonblank(lines, idx):
    for j in range(idx + 1, len(lines)):
        if lines[j].strip() and not lines[j].strip().startswith("#"):
            return j
    return None


def neutralize(lines, idx):
    line = lines[idx]
    ws = leading_ws(line)
    s = line.strip()
    nxt = _next_nonblank(lines, idx)
    has_body = nxt is not None and len(leading_ws(lines[nxt])) > len(ws)
    m = DEF_RE.match(s)
    if m:
        return ws + "def %s(*args, **kwargs):%s" % (m.group(1), "" if has_body else " pass")
    m = CLASS_RE.match(s)
    if m:
        return ws + "class %s:%s" % (m.group(1), "" if has_body else " pass")
    if has_body and HEADER_RE.match(s):
        return ws + "if True:"
    m = ASSIGN_RE.match(s)
    if m and not HEADER_RE.match(s) and not keyword.iskeyword(m.group(1)):
        return ws + m.group(1) + " = " + PLACEHOLDER
    return ""


def repair_parse(lines, protect=None, max_iter=None):
    lines = list(lines)
    fixed = set()
    if max_iter is None:
        max_iter = len(lines) + 30
    for _ in range(max_iter):
        src = "\n".join(lines)
        try:
            return ast.parse(src)
        except SyntaxError as e:
            msg = str(e.msg or "")
            L = e.lineno
        except (ValueError, TypeError, MemoryError, RecursionError):
            return None
        n = len(lines)
        if "expected an indented block" in msg and L:
            j = min(L, n) - 2
            while j >= 0 and not lines[j].strip():
                j -= 1
            if j >= 0 and (j + 1) not in fixed and (j + 1) != protect:
                lines[j] = lines[j].rstrip() + " pass"
                fixed.add(j + 1)
                continue
        if L is None or L < 1 or L > n or "EOF" in msg or "never closed" in msg:
            _, stack = lex(src)
            if stack and "never closed" not in msg:
                L = stack[0][1]
            elif L is None or L < 1 or L > n:
                L = n
        if 1 <= L <= n:
            # An error inside a bracket opened on an earlier line is usually
            # caused by that unclosed bracket.
            _, stack = lex("\n".join(lines[:L - 1]))
            if stack:
                opener = stack[0][1]
                if opener not in fixed and opener != protect:
                    L = opener
        if 1 <= L <= n and L in fixed and lines[L - 1].strip():
            lines[L - 1] = ""
            continue
        while L >= 1 and (L in fixed or not lines[L - 1].strip()):
            L -= 1
        if L < 1:
            return None
        if L == protect:
            return None
        lines[L - 1] = neutralize(lines, L - 1)
        fixed.add(L)
    return None


def parse_source(text):
    lines = text.split("\n")
    tree = repair_parse(lines)
    if tree is None:
        tree = ast.Module(body=[], type_ignores=[])
    return tree


# ---------------------------------------------------------------------------
# Scopes and bindings
# ---------------------------------------------------------------------------

class Binding(object):
    __slots__ = ("name", "line", "col", "kind", "node", "scope", "data")

    def __init__(self, name, line, col, kind, node, scope, data=None):
        self.name = name
        self.line = line
        self.col = col
        self.kind = kind
        self.node = node
        self.scope = scope
        self.data = data

    @property
    def pos(self):
        return (self.line, self.col)


class Scope(object):
    def __init__(self, kind, node, parent, module):
        self.kind = kind
        self.node = node
        self.parent = parent
        self.module = module
        self.bindings = []
        self.children = []
        self._expanded = None
        self._expanding = False
        if parent is not None:
            parent.children.append(self)
        module.node_scope[node] = self

    def add(self, b):
        self.bindings.append(b)

    def finalize(self):
        self.bindings.sort(key=lambda b: (b.line, b.col))
        for c in self.children:
            c.finalize()

    def get_bindings(self, analyzer):
        if self._expanded is not None:
            return self._expanded
        if self._expanding:
            return [b for b in self.bindings if b.kind != "star"]
        self._expanding = True
        try:
            out = []
            for b in self.bindings:
                if b.kind != "star":
                    out.append(b)
                    continue
                modname, level = b.data
                mv = analyzer.resolve_import(modname, level, self.module)
                if mv is None:
                    continue
                for name in analyzer.star_names(mv):
                    out.append(Binding(name, b.line, b.col, "starname", None,
                                       self, (mv, name)))
            self._expanded = out
        finally:
            self._expanding = False
        return out


class ModuleInfo(object):
    def __init__(self, path, tree, is_package=False, directory=None):
        self.path = path
        self.dir = directory or os.path.dirname(os.path.abspath(path))
        self.is_package = is_package
        self.node_scope = {}
        self.scope = Scope("module", tree, None, self)
        Collector(self).body(tree.body, self.scope)
        self.scope.finalize()

    @property
    def name(self):
        if self.is_package:
            return os.path.basename(self.dir)
        return os.path.splitext(os.path.basename(self.path))[0]


class Collector(object):
    def __init__(self, module):
        self.mod = module

    def body(self, stmts, scope):
        for s in stmts:
            self.stmt(s, scope)

    def args_exprs(self, args, scope):
        for d in list(args.defaults) + [d for d in args.kw_defaults if d is not None]:
            self.expr(d, scope)

    def params(self, args, fscope, fnode):
        posargs = list(getattr(args, "posonlyargs", [])) + list(args.args)
        defaults = [None] * (len(posargs) - len(args.defaults)) + list(args.defaults)
        idx = 0
        for a, d in zip(posargs, defaults):
            fscope.add(Binding(a.arg, a.lineno, a.col_offset, "param", a, fscope,
                               {"func": fnode, "index": idx, "default": d,
                                "annotation": a.annotation, "star": None}))
            idx += 1
        if args.vararg is not None:
            a = args.vararg
            fscope.add(Binding(a.arg, a.lineno, a.col_offset, "param", a, fscope,
                               {"func": fnode, "index": idx, "default": None,
                                "annotation": None, "star": "*"}))
            idx += 1
        for a, d in zip(args.kwonlyargs, args.kw_defaults):
            fscope.add(Binding(a.arg, a.lineno, a.col_offset, "param", a, fscope,
                               {"func": fnode, "index": idx, "default": d,
                                "annotation": a.annotation, "star": None}))
            idx += 1
        if args.kwarg is not None:
            a = args.kwarg
            fscope.add(Binding(a.arg, a.lineno, a.col_offset, "param", a, fscope,
                               {"func": fnode, "index": idx, "default": None,
                                "annotation": None, "star": "**"}))

    def target(self, t, value, scope, kind=None):
        if isinstance(t, ast.Name):
            k = kind or ("assign" if value is not None else "stmt")
            scope.add(Binding(t.id, t.lineno, t.col_offset, k, value, scope))
        elif isinstance(t, (ast.Tuple, ast.List)):
            if (isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(t.elts)
                    and not any(isinstance(e, ast.Starred) for e in t.elts + value.elts)):
                for e, v in zip(t.elts, value.elts):
                    self.target(e, v, scope)
            else:
                for e in t.elts:
                    self.target(e, None, scope)
        elif isinstance(t, ast.Starred):
            self.target(t.value, None, scope)
        else:
            self.expr(t, scope)

    def stmt(self, s, scope):
        if isinstance(s, FUNC_NODES):
            for d in s.decorator_list:
                self.expr(d, scope)
            self.args_exprs(s.args, scope)
            scope.add(Binding(s.name, s.lineno, s.col_offset, "function", s, scope))
            fs = Scope("function", s, scope, self.mod)
            self.params(s.args, fs, s)
            self.body(s.body, fs)
            return
        if isinstance(s, ast.ClassDef):
            for d in s.decorator_list:
                self.expr(d, scope)
            for b in s.bases:
                self.expr(b, scope)
            for kw in s.keywords:
                self.expr(kw.value, scope)
            scope.add(Binding(s.name, s.lineno, s.col_offset, "class", s, scope))
            cs = Scope("class", s, scope, self.mod)
            self.body(s.body, cs)
            return
        if isinstance(s, ast.Assign):
            for t in s.targets:
                self.target(t, s.value, scope)
            self.expr(s.value, scope)
            return
        if isinstance(s, ast.AnnAssign):
            if isinstance(s.target, ast.Name):
                scope.add(Binding(s.target.id, s.target.lineno, s.target.col_offset,
                                  "assign", s.value, scope, {"annotation": s.annotation}))
            else:
                self.expr(s.target, scope)
            self.expr(s.value, scope)
            return
        if isinstance(s, ast.AugAssign):
            if isinstance(s.target, ast.Name):
                if not any(b.name == s.target.id for b in scope.bindings):
                    scope.add(Binding(s.target.id, s.target.lineno,
                                      s.target.col_offset, "stmt", None, scope))
            else:
                self.expr(s.target, scope)
            self.expr(s.value, scope)
            return
        if isinstance(s, (ast.For, ast.AsyncFor)):
            self.expr(s.iter, scope)
            self.target(s.target, None, scope)
            self.body(s.body, scope)
            self.body(s.orelse, scope)
            return
        if isinstance(s, (ast.With, ast.AsyncWith)):
            for item in s.items:
                self.expr(item.context_expr, scope)
                if item.optional_vars is not None:
                    self.target(item.optional_vars, None, scope)
            self.body(s.body, scope)
            return
        if isinstance(s, ast.Import):
            for a in s.names:
                if a.asname:
                    scope.add(Binding(a.asname, s.lineno, s.col_offset, "import",
                                      None, scope, (a.name, True)))
                else:
                    scope.add(Binding(a.name.split(".")[0], s.lineno, s.col_offset,
                                      "import", None, scope, (a.name, False)))
            return
        if isinstance(s, ast.ImportFrom):
            for a in s.names:
                if a.name == "*":
                    scope.add(Binding("*", s.lineno, s.col_offset, "star", None,
                                      scope, (s.module or "", s.level or 0)))
                else:
                    scope.add(Binding(a.asname or a.name, s.lineno, s.col_offset,
                                      "importfrom", None, scope,
                                      (s.module or "", s.level or 0, a.name)))
            return
        if isinstance(s, (ast.Global, ast.Nonlocal)):
            return
        if isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
            self.body(s.body, scope)
            for h in s.handlers:
                if h.type is not None:
                    self.expr(h.type, scope)
                if h.name:
                    scope.add(Binding(h.name, h.lineno, h.col_offset, "except",
                                      h.type, scope))
                self.body(h.body, scope)
            self.body(s.orelse, scope)
            self.body(s.finalbody, scope)
            return
        # Generic statement handling (If, While, Expr, Return, Match, ...)
        for _field, val in ast.iter_fields(s):
            if isinstance(val, list):
                for item in val:
                    if isinstance(item, ast.stmt):
                        self.stmt(item, scope)
                    elif isinstance(item, ast.AST):
                        if hasattr(item, "body") and hasattr(item, "pattern"):
                            self.pattern(item.pattern, scope)
                            if getattr(item, "guard", None) is not None:
                                self.expr(item.guard, scope)
                            self.body(item.body, scope)
                        else:
                            self.expr(item, scope)
            elif isinstance(val, ast.AST):
                self.expr(val, scope)

    def pattern(self, p, scope):
        for node in ast.walk(p):
            name = None
            cls = type(node).__name__
            if cls in ("MatchAs", "MatchStar"):
                name = getattr(node, "name", None)
            elif cls == "MatchMapping":
                name = getattr(node, "rest", None)
            if name:
                scope.add(Binding(name, node.lineno, node.col_offset, "stmt", None, scope))

    def expr(self, node, scope):
        if node is None:
            return
        if isinstance(node, ast.Lambda):
            self.args_exprs(node.args, scope)
            ls = Scope("lambda", node, scope, self.mod)
            self.params(node.args, ls, node)
            self.expr(node.body, ls)
            return
        if isinstance(node, COMP_NODES):
            cs = Scope("comp", node, scope, self.mod)
            first = True
            for g in node.generators:
                self.expr(g.iter, scope if first else cs)
                first = False
                self.target(g.target, None, cs)
                for cond in g.ifs:
                    self.expr(cond, cs)
            if isinstance(node, ast.DictComp):
                self.expr(node.key, cs)
                self.expr(node.value, cs)
            else:
                self.expr(node.elt, cs)
            return
        if isinstance(node, getattr(ast, "NamedExpr", ())) and isinstance(node.target, ast.Name):
            s = scope
            while s.kind == "comp" and s.parent is not None:
                s = s.parent
            s.add(Binding(node.target.id, node.target.lineno, node.target.col_offset,
                          "assign", node.value, s))
            self.expr(node.value, scope)
            return
        for child in ast.iter_child_nodes(node):
            self.expr(child, scope)


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

class Value(object):
    kind = "instance"


class SModuleV(Value):
    kind = "module"

    def __init__(self, mod):
        self.mod = mod


class RModuleV(Value):
    kind = "module"

    def __init__(self, obj):
        self.obj = obj


class SClassV(Value):
    kind = "class"

    def __init__(self, scope):
        self.scope = scope
        self.node = scope.node

    @property
    def name(self):
        return self.node.name


class SFuncV(Value):
    kind = "function"

    def __init__(self, node, scope):
        self.node = node
        self.scope = scope


class RObjV(Value):
    def __init__(self, obj):
        self.obj = obj
        if inspect.isclass(obj):
            self.kind = "class"
        elif is_routine(obj):
            self.kind = "function"
        else:
            self.kind = "instance"

    @property
    def name(self):
        return getattr(self.obj, "__name__", type(self.obj).__name__)


class InstanceV(Value):
    kind = "instance"

    def __init__(self, cls):
        self.cls = cls

    @property
    def type_name(self):
        return self.cls.name


def is_routine(obj):
    try:
        if inspect.isroutine(obj):
            return True
        return type(obj).__name__ in ("method-wrapper", "builtin_function_or_method",
                                      "wrapper_descriptor", "method_descriptor",
                                      "classmethod_descriptor")
    except Exception:
        return False


def _dummy_function():
    pass


def safe_dir(obj):
    try:
        return [n for n in dir(obj) if isinstance(n, str)]
    except Exception:
        return []


def safe_getattr(obj, name):
    try:
        return True, getattr(obj, name)
    except BaseException:
        return False, None


# ---------------------------------------------------------------------------
# Analyzer
# ---------------------------------------------------------------------------

class Analyzer(object):
    def __init__(self, main_dir):
        self.main_dir = main_dir
        self.static_cache = {}
        self.runtime_cache = {}
        self.guard = set()
        self.depth = 0
        self.exclude = None  # predicate on bindings (cursor token)
        self.self_attr_cache = {}

    # -- modules -----------------------------------------------------------
    def load_static(self, path):
        path = os.path.abspath(path)
        if path in self.static_cache:
            return self.static_cache[path]
        if os.path.isdir(path):
            mod = ModuleInfo(path, ast.Module(body=[], type_ignores=[]),
                             is_package=True, directory=path)
        else:
            try:
                with open(path, "rb") as f:
                    text = f.read().decode("utf-8", errors="replace")
            except OSError:
                return None
            text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
            tree = parse_source(text)
            mod = ModuleInfo(path, tree,
                             is_package=os.path.basename(path) == "__init__.py")
        self.static_cache[path] = mod
        return mod

    def find_local(self, base, parts):
        path = base
        for i, p in enumerate(parts):
            if not p:
                return None
            cand = os.path.join(path, p)
            if i == len(parts) - 1:
                f = cand + ".py"
                if os.path.isfile(f):
                    return f
                init = os.path.join(cand, "__init__.py")
                if os.path.isfile(init):
                    return init
                if os.path.isdir(cand):
                    try:
                        if any(x.endswith(".py") for x in os.listdir(cand)):
                            return cand
                    except OSError:
                        pass
                return None
            if os.path.isdir(cand):
                path = cand
            else:
                return None
        return None

    def runtime_import(self, name):
        if name in self.runtime_cache:
            return self.runtime_cache[name]
        self.runtime_cache[name] = None
        m = None
        try:
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                m = importlib.import_module(name)
        except BaseException:
            m = None
        self.runtime_cache[name] = m
        return m

    def resolve_module(self, modname, from_mod):
        if not modname:
            return None
        parts = modname.split(".")
        bases = [self.main_dir]
        if from_mod is not None and from_mod.dir not in bases:
            bases.append(from_mod.dir)
        for base in bases:
            p = self.find_local(base, parts)
            if p:
                m = self.load_static(p)
                if m is not None:
                    return SModuleV(m)
        m = self.runtime_import(modname)
        if m is not None:
            return RModuleV(m)
        return None

    def resolve_import(self, modname, level, from_mod):
        if level:
            d = from_mod.dir if from_mod is not None else self.main_dir
            for _ in range(level - 1):
                d = os.path.dirname(d)
            if not modname:
                init = os.path.join(d, "__init__.py")
                m = self.load_static(init if os.path.isfile(init) else d)
                return SModuleV(m) if m else None
            p = self.find_local(d, modname.split("."))
            if p:
                m = self.load_static(p)
                return SModuleV(m) if m else None
            return None
        return self.resolve_module(modname, from_mod)

    def star_names(self, mv):
        if isinstance(mv, RModuleV):
            ok, al = safe_getattr(mv.obj, "__all__")
            if ok and isinstance(al, (list, tuple)) and all(isinstance(x, str) for x in al):
                return list(al)
            return [n for n in safe_dir(mv.obj) if not n.startswith("_")]
        if isinstance(mv, SModuleV):
            bs = mv.mod.scope.get_bindings(self)
            for b in reversed(bs):
                if b.name == "__all__" and b.kind == "assign" and \
                        isinstance(b.node, (ast.List, ast.Tuple)):
                    names = [e.value for e in b.node.elts
                             if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                    return names
            seen = []
            for b in bs:
                if not b.name.startswith("_") and b.name not in seen and b.name != PLACEHOLDER:
                    seen.append(b.name)
            return seen
        return []

    # -- scopes ------------------------------------------------------------
    def layers(self, scope):
        out = []
        seen_local = False
        seen_func = False
        s = scope
        while s is not None:
            if s.kind == "module":
                out.append((s, True))
            elif s.kind in ("comp", "lambda"):
                out.append((s, False))
                seen_func = True
            elif s.kind == "class":
                if not seen_local and not seen_func:
                    out.append((s, True))
                    seen_local = True
            else:
                if not seen_local:
                    out.append((s, True))
                    seen_local = True
                else:
                    out.append((s, False))
                seen_func = True
            s = s.parent
        return out

    def visible(self, b, filt, pos):
        if b.name == PLACEHOLDER or b.kind == "star":
            return False
        if filt and pos is not None and not (b.pos < pos):
            return False
        if self.exclude is not None and self.exclude(b):
            return False
        return True

    def lookup(self, name, scope, pos):
        passed_func = False
        for s, filt in self.layers(scope):
            if passed_func:
                filt = False
            if s.kind in ("function", "lambda"):
                passed_func = True
            found = None
            for b in s.get_bindings(self):
                if b.name == name and self.visible(b, filt, pos):
                    found = b
            if found is not None:
                return found
        if name not in KEYWORD_SET and hasattr(builtins, name):
            return wrap(getattr(builtins, name))
        return None

    def scope_of(self, node, module):
        return module.node_scope.get(node)

    # -- inference ---------------------------------------------------------
    def infer_binding(self, b):
        key = ("b", id(b))
        if key in self.guard or self.depth > 60:
            return None
        self.guard.add(key)
        self.depth += 1
        try:
            return self._infer_binding(b)
        except RecursionError:
            return None
        finally:
            self.guard.discard(key)
            self.depth -= 1

    def _infer_binding(self, b):
        k = b.kind
        mod = b.scope.module
        if k == "function":
            return SFuncV(b.node, self.scope_of(b.node, mod))
        if k == "class":
            cs = self.scope_of(b.node, mod)
            return SClassV(cs) if cs is not None else None
        if k == "import":
            modname, has_as = b.data
            if has_as:
                return self.resolve_module(modname, mod)
            first = modname.split(".")[0]
            if first != modname:
                self.resolve_module(modname, mod)
            return self.resolve_module(first, mod)
        if k == "importfrom":
            modname, level, name = b.data
            mv = self.resolve_import(modname, level, mod)
            if mv is None:
                return None
            v = self.getattr_value(mv, name)
            if v is None and isinstance(mv, RModuleV):
                full = mv.obj.__name__ + "." + name
                m = self.runtime_import(full)
                if m is not None:
                    v = RModuleV(m)
            return v
        if k == "assign":
            if b.node is not None:
                return self.infer(b.node, b.scope, b.pos)
            ann = (b.data or {}).get("annotation")
            if ann is not None:
                return self.instance_of(self.infer(ann, b.scope, b.pos))
            return None
        if k == "param":
            return self.param_value(b)
        if k == "except":
            if b.node is None:
                return None
            t = b.node
            if isinstance(t, ast.Tuple) and t.elts:
                t = t.elts[0]
            return self.instance_of(self.infer(t, b.scope, b.pos))
        if k == "starname":
            mv, name = b.data
            return self.getattr_value(mv, name)
        return None

    def instance_of(self, v):
        if v is not None and v.kind == "class":
            return InstanceV(v)
        return None

    def param_value(self, b):
        d = b.data
        if d["star"] == "*":
            return InstanceV(RObjV(tuple))
        if d["star"] == "**":
            return InstanceV(RObjV(dict))
        func = d["func"]
        fscope = b.scope
        outer = fscope.parent
        if d["index"] == 0 and isinstance(func, FUNC_NODES) and outer is not None \
                and outer.kind == "class":
            decos = set()
            for dec in func.decorator_list:
                if isinstance(dec, ast.Name):
                    decos.add(dec.id)
                elif isinstance(dec, ast.Attribute):
                    decos.add(dec.attr)
            if "staticmethod" not in decos:
                cv = SClassV(outer)
                if "classmethod" in decos or func.name == "__new__":
                    return cv
                return InstanceV(cv)
        fpos = (func.lineno, func.col_offset)
        ann = d["annotation"]
        if ann is not None and outer is not None:
            if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
                try:
                    ann = ast.parse(ann.value.strip(), mode="eval").body
                except SyntaxError:
                    ann = None
            if ann is not None:
                v = self.instance_of(self.infer(ann, outer, None))
                if v is not None:
                    return v
        if d["default"] is not None and outer is not None:
            v = self.infer(d["default"], outer, fpos)
            if v is not None and not (isinstance(v, InstanceV) and
                                      isinstance(v.cls, RObjV) and v.cls.obj is type(None)):
                return v
        return None

    def infer(self, node, scope, pos):
        if node is None or scope is None:
            return None
        self.depth += 1
        try:
            if self.depth > 80:
                return None
            return self._infer(node, scope, pos)
        except RecursionError:
            return None
        finally:
            self.depth -= 1

    def _infer(self, node, scope, pos):
        if isinstance(node, ast.Name):
            if node.id == PLACEHOLDER:
                return None
            r = self.lookup(node.id, scope, pos)
            if isinstance(r, Binding):
                return self.infer_binding(r)
            return r
        if isinstance(node, ast.Attribute):
            base = self.infer(node.value, scope, pos)
            if base is None:
                return None
            return self.getattr_value(base, node.attr)
        if isinstance(node, ast.Call):
            f = self.infer(node.func, scope, pos)
            return self.call_value(f)
        if isinstance(node, ast.Constant):
            return InstanceV(RObjV(type(node.value)))
        if isinstance(node, ast.JoinedStr):
            return InstanceV(RObjV(str))
        if isinstance(node, (ast.List, ast.ListComp)):
            return InstanceV(RObjV(list))
        if isinstance(node, ast.Tuple):
            return InstanceV(RObjV(tuple))
        if isinstance(node, (ast.Dict, ast.DictComp)):
            return InstanceV(RObjV(dict))
        if isinstance(node, (ast.Set, ast.SetComp)):
            return InstanceV(RObjV(set))
        if isinstance(node, ast.GeneratorExp):
            return InstanceV(RObjV(types.GeneratorType))
        if isinstance(node, ast.Lambda):
            return SFuncV(node, self.scope_of(node, scope.module))
        if isinstance(node, ast.BinOp):
            left = self.infer(node.left, scope, pos)
            if isinstance(left, InstanceV) and isinstance(left.cls, RObjV) and \
                    left.cls.obj in SAMPLE_TYPES:
                if left.cls.obj is bool:
                    return InstanceV(RObjV(int))
                return left
            return None
        if isinstance(node, ast.BoolOp):
            return self.infer(node.values[0], scope, pos)
        if isinstance(node, ast.IfExp):
            return self.infer(node.body, scope, pos)
        if isinstance(node, ast.Compare):
            return InstanceV(RObjV(bool))
        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not):
                return InstanceV(RObjV(bool))
            return self.infer(node.operand, scope, pos)
        if isinstance(node, ast.Subscript):
            base = self.infer(node.value, scope, pos)
            if isinstance(base, InstanceV) and isinstance(base.cls, RObjV) and \
                    base.cls.obj in (str, bytes, bytearray):
                return base
            if isinstance(base, InstanceV) and isinstance(base.cls, RObjV) and \
                    base.cls.obj in (list, tuple) and isinstance(node.slice, ast.Slice):
                return base
            return None
        if isinstance(node, getattr(ast, "NamedExpr", ())):
            return self.infer(node.value, scope, pos)
        return None

    def call_value(self, f):
        if f is None:
            return None
        if f.kind == "class":
            if isinstance(f, RObjV) and f.obj is type:
                return None
            return InstanceV(f)
        if isinstance(f, SFuncV):
            return self.return_value(f)
        return None

    def return_value(self, f):
        key = ("r", id(f.node))
        if key in self.guard:
            return None
        self.guard.add(key)
        try:
            node = f.node
            if isinstance(node, ast.Lambda):
                return self.infer(node.body, f.scope, None)
            if f.scope is None:
                return None
            for r in walk_no_nested(node.body):
                if isinstance(r, ast.Return) and r.value is not None:
                    v = self.infer(r.value, f.scope, (r.lineno, r.col_offset))
                    if v is not None:
                        return v
            return None
        finally:
            self.guard.discard(key)

    # -- attributes ---------------------------------------------------------
    def class_bases(self, cv):
        out = []
        node = cv.node
        outer = cv.scope.parent
        for bexpr in node.bases:
            bv = self.infer(bexpr, outer, (node.lineno, node.col_offset))
            if isinstance(bv, SClassV) and bv.node is not node:
                out.append(bv)
        return out

    def class_members(self, cv, seen=None):
        if seen is None:
            seen = set()
        if id(cv.node) in seen:
            return {}
        seen.add(id(cv.node))
        result = {}
        for base in reversed(self.class_bases(cv)):
            result.update(self.class_members(base, seen))
        for b in cv.scope.get_bindings(self):
            if b.name != PLACEHOLDER and b.kind != "star":
                result[b.name] = b
        return result

    def self_attrs(self, cv, seen=None):
        if seen is None:
            seen = set()
        if id(cv.node) in seen:
            return {}
        seen.add(id(cv.node))
        result = {}
        for base in reversed(self.class_bases(cv)):
            result.update(self.self_attrs(base, seen))
        result.update(self.own_self_attrs(cv))
        return result

    def own_self_attrs(self, cv):
        key = id(cv.node)
        if key in self.self_attr_cache:
            return self.self_attr_cache[key]
        result = {}
        self.self_attr_cache[key] = result
        init = None
        for s in cv.node.body:
            if isinstance(s, FUNC_NODES) and s.name == "__init__":
                init = s
        if init is None:
            return result
        fscope = self.scope_of(init, cv.scope.module)
        args = list(getattr(init.args, "posonlyargs", [])) + list(init.args.args)
        if not args or fscope is None:
            return result
        selfname = args[0].arg

        def is_self_attr(t):
            return isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                and t.value.id == selfname

        for n in walk_no_nested(init.body):
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    if is_self_attr(t):
                        result[t.attr] = Binding(t.attr, t.lineno, t.col_offset,
                                                 "assign", n.value, fscope)
                    elif isinstance(t, (ast.Tuple, ast.List)):
                        for e in t.elts:
                            if isinstance(e, ast.Starred):
                                e = e.value
                            if is_self_attr(e):
                                result[e.attr] = Binding(e.attr, e.lineno, e.col_offset,
                                                         "stmt", None, fscope)
            elif isinstance(n, ast.AnnAssign) and is_self_attr(n.target):
                t = n.target
                result[t.attr] = Binding(t.attr, t.lineno, t.col_offset, "assign",
                                         n.value, fscope, {"annotation": n.annotation})
            elif isinstance(n, (ast.AugAssign, ast.For, ast.AsyncFor)) and \
                    is_self_attr(n.target):
                t = n.target
                if t.attr not in result:
                    result[t.attr] = Binding(t.attr, t.lineno, t.col_offset, "stmt",
                                             None, fscope)
            elif isinstance(n, ast.withitem) and is_self_attr(n.optional_vars):
                t = n.optional_vars
                result[t.attr] = Binding(t.attr, t.lineno, t.col_offset, "stmt",
                                         None, fscope)
        return result

    def module_binding(self, mod, name):
        found = None
        for b in mod.scope.get_bindings(self):
            if b.name == name and b.kind != "star":
                found = b
        return found

    def getattr_value(self, v, name):
        if v is None:
            return None
        if isinstance(v, SModuleV):
            b = self.module_binding(v.mod, name)
            if b is not None:
                return self.infer_binding(b)
            if v.mod.is_package:
                p = self.find_local(v.mod.dir, [name])
                if p:
                    m = self.load_static(p)
                    return SModuleV(m) if m else None
            return None
        if isinstance(v, RModuleV):
            ok, obj = safe_getattr(v.obj, name)
            if ok:
                return wrap(obj)
            m = self.runtime_import(getattr(v.obj, "__name__", "") + "." + name)
            return RModuleV(m) if m is not None else None
        if isinstance(v, SClassV):
            b = self.class_members(v).get(name)
            return self.infer_binding(b) if b is not None else None
        if isinstance(v, InstanceV):
            if isinstance(v.cls, SClassV):
                b = self.self_attrs(v.cls).get(name)
                if b is None:
                    b = self.class_members(v.cls).get(name)
                return self.infer_binding(b) if b is not None else None
            if isinstance(v.cls, RObjV):
                ok, obj = safe_getattr(sample_of(v.cls.obj), name)
                return wrap(obj) if ok else None
            return None
        if isinstance(v, RObjV):
            ok, obj = safe_getattr(v.obj, name)
            return wrap(obj) if ok else None
        if isinstance(v, SFuncV):
            ok, obj = safe_getattr(_dummy_function, name)
            return wrap(obj) if ok else None
        return None

    def attributes(self, v):
        """Return dict name -> callable producing (type, description)."""
        out = {}
        if isinstance(v, SModuleV):
            for b in v.mod.scope.get_bindings(self):
                if b.kind == "star" or b.name == PLACEHOLDER or b.name.startswith("_"):
                    continue
                out[b.name] = b
            if v.mod.is_package:
                try:
                    entries = sorted(os.listdir(v.mod.dir))
                except OSError:
                    entries = []
                for e in entries:
                    full = os.path.join(v.mod.dir, e)
                    sub = None
                    if e.endswith(".py") and e != "__init__.py" and os.path.isfile(full):
                        sub = e[:-3]
                    elif os.path.isfile(os.path.join(full, "__init__.py")):
                        sub = e
                    if sub and sub.isidentifier() and not sub.startswith("_") \
                            and sub not in out:
                        out[sub] = ("submod", v.mod.dir, sub)
            return out
        if isinstance(v, RModuleV):
            for n in safe_dir(v.obj):
                if not n.startswith("_"):
                    out[n] = ("rt", v.obj, n)
            return out
        if isinstance(v, SClassV):
            return dict(self.class_members(v))
        if isinstance(v, InstanceV):
            if isinstance(v.cls, SClassV):
                out = dict(self.class_members(v.cls))
                out.update(self.self_attrs(v.cls))
                return out
            if isinstance(v.cls, RObjV):
                obj = sample_of(v.cls.obj)
                for n in safe_dir(obj):
                    out[n] = ("rt", obj, n)
                return out
            return out
        if isinstance(v, RObjV):
            for n in safe_dir(v.obj):
                out[n] = ("rt", v.obj, n)
            return out
        if isinstance(v, SFuncV):
            for n in safe_dir(_dummy_function):
                out[n] = ("rt", _dummy_function, n)
            return out
        return out

    # -- descriptions --------------------------------------------------------
    def describe(self, name, item):
        if isinstance(item, Binding):
            return self.describe_binding(item)
        if isinstance(item, tuple) and item and item[0] == "rt":
            ok, obj = safe_getattr(item[1], item[2])
            if not ok:
                return "statement", "statement"
            return describe_value(name, wrap(obj))
        if isinstance(item, tuple) and item and item[0] == "submod":
            return "module", "module %s" % name
        if isinstance(item, Value):
            return describe_value(name, item)
        return "statement", "statement"

    def describe_binding(self, b):
        k = b.kind
        if k == "function":
            return "function", "def %s(...)" % b.name
        if k == "class":
            return "class", "class %s" % b.name
        if k == "import":
            return "module", "module %s" % b.name
        if k == "param":
            return "param", "param %s" % b.name
        if k == "stmt":
            return "statement", "statement"
        try:
            v = self.infer_binding(b)
        except Exception:
            v = None
        if v is None:
            return "statement", "statement"
        return describe_value(b.name, v)


def sample_of(cls):
    if cls in SAMPLE_TYPES or (inspect.isclass(cls) and
                               getattr(cls, "__module__", None) == "builtins"):
        try:
            return cls()
        except Exception:
            return cls
    return cls


def wrap(obj):
    if inspect.ismodule(obj):
        return RModuleV(obj)
    return RObjV(obj)


def describe_value(name, v):
    k = v.kind
    if k == "module":
        return "module", "module %s" % name
    if k == "class":
        return "class", "class %s" % name
    if k == "function":
        return "function", "def %s(...)" % name
    if isinstance(v, InstanceV):
        return "instance", "instance of %s" % v.type_name
    if isinstance(v, RObjV):
        return "instance", "instance of %s" % type(v.obj).__name__
    return "statement", "statement"


def walk_no_nested(stmts):
    stack = list(reversed(stmts))
    while stack:
        n = stack.pop()
        yield n
        children = [c for c in ast.iter_child_nodes(n)
                    if not isinstance(c, FUNC_NODES + (ast.ClassDef, ast.Lambda))]
        stack.extend(reversed(children))


# ---------------------------------------------------------------------------
# Completion
# ---------------------------------------------------------------------------

def scope_contains(scope, pos):
    n = scope.node
    if scope.kind in ("function", "class"):
        if not n.body:
            return False
        start = (n.body[0].lineno, n.body[0].col_offset)
        end_line = getattr(n, "end_lineno", None) or n.body[-1].lineno
        return start <= pos and pos[0] <= end_line
    if scope.kind == "lambda":
        start = (n.body.lineno, n.body.col_offset)
        end = (n.end_lineno, n.end_col_offset)
        return start <= pos <= end
    if scope.kind == "comp":
        start = (n.lineno, n.col_offset)
        end = (n.end_lineno, n.end_col_offset)
        return start < pos < end
    return False


def find_scope(scope, pos):
    for child in scope.children:
        try:
            if scope_contains(child, pos):
                return find_scope(child, pos)
        except (AttributeError, TypeError):
            continue
    return scope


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


def sort_key(item):
    name = item["name"]
    if item["type"] == "keyword":
        group = 3
    elif name.startswith("__") and name.endswith("__") and len(name) > 4:
        group = 2
    elif name.startswith("_"):
        group = 1
    else:
        group = 0
    return (group, name.lower(), name)


def build_tree(lines, line, col, cstart):
    """Parse the file tolerantly, patching the cursor line."""
    L = lines[line - 1]
    before = L[:col]
    cands = []
    if not L.strip():
        indents = [before]
        for j in range(line - 2, -1, -1):
            pl = lines[j]
            if pl.strip() and not pl.strip().startswith("#"):
                ws = leading_ws(pl)
                if len(ws) < len(indents[-1]) or (len(ws) <= len(before) and ws not in indents):
                    if ws not in indents:
                        indents.append(ws)
                if not ws:
                    break
        if "" not in indents:
            indents.append("")
        for ws in indents:
            cands.append(ws + "pass")
    else:
        head = L[:cstart]
        _, stack = lex(head)
        closers = "".join(OPENERS[c] for c, _l in reversed(stack))
        cands.append(L)
        cands.append(head + PLACEHOLDER + closers)
        cands.append(head + PLACEHOLDER + closers + ":pass")
        cands.append(leading_ws(L) + "pass")
    for cand in cands:
        new = list(lines)
        new[line - 1] = cand
        tree = repair_parse(new, protect=line)
        if tree is not None:
            return tree
    new = list(lines)
    new[line - 1] = cands[-1]
    tree = repair_parse(new)
    if tree is not None:
        return tree
    tree = repair_parse(new[:line])
    if tree is not None:
        return tree
    return ast.Module(body=[], type_ignores=[])


def complete(path, text, line, col, fuzzy):
    lines = text.split("\n")
    if line < 1 or line > len(lines):
        raise SithError("line %d out of range (file has %d lines)" % (line, len(lines)))
    L = lines[line - 1]
    if col < 0 or col > len(L):
        raise SithError("column %d out of range (line has %d characters)" % (col, len(L)))

    upto = "\n".join(lines[:line - 1] + [L[:col]])
    state, _ = lex(upto)
    if state is not None:
        return []

    before = L[:col]
    p = col
    while p > 0 and is_ident_char(before[p - 1]):
        p -= 1
    prefix = before[p:]
    if prefix and prefix[0].isdigit():
        return []
    q = col
    while q < len(L) and is_ident_char(L[q]):
        q += 1
    cursor_ident = prefix + L[col:q]

    attr_expr = None
    cstart = p
    if p > 0 and before[p - 1] == ".":
        start = scan_expr_back(before, p - 1)
        if start is None:
            return []
        attr_expr = before[start:p - 1]
        if not attr_expr.strip() or attr_expr.strip().isdigit():
            return []
        cstart = start

    tree = build_tree(lines, line, col, cstart)
    main_dir = os.path.dirname(os.path.abspath(path))
    analyzer = Analyzer(main_dir)
    mod = ModuleInfo(os.path.abspath(path), tree)
    analyzer.static_cache[os.path.abspath(path)] = mod
    pos = (line, col)

    def exclude(b):
        if b.scope.module is not mod or b.line != line or b.name != cursor_ident:
            return False
        if b.kind in ("import", "importfrom"):
            return True
        return b.col <= col <= b.col + len(b.name)

    analyzer.exclude = exclude
    scope = find_scope(mod.scope, pos)
    results = []

    def add(name, item, kw=False):
        if kw:
            typ, desc = "keyword", name
        else:
            try:
                typ, desc = analyzer.describe(name, item)
            except Exception:
                typ, desc = "statement", "statement"
        results.append({"name": name, "complete": name[len(prefix):],
                        "type": typ, "description": desc})

    if attr_expr is not None:
        try:
            enode = ast.parse(attr_expr.strip(), mode="eval").body
        except SyntaxError:
            return []
        if isinstance(enode, ast.Constant) and isinstance(enode.value, (int, float, complex)) \
                and not isinstance(enode.value, bool) and attr_expr == attr_expr.strip():
            return []
        v = analyzer.infer(enode, scope, pos)
        if v is None:
            return []
        attrs = analyzer.attributes(v)
        for name, item in attrs.items():
            if matches(name, prefix, fuzzy):
                add(name, item)
    else:
        seen = {}
        for s, filt in analyzer.layers(scope):
            local = {}
            for b in s.get_bindings(analyzer):
                if analyzer.visible(b, filt, pos):
                    local[b.name] = b
            for n, b in local.items():
                if n not in seen:
                    seen[n] = b
        for n, b in seen.items():
            if matches(n, prefix, fuzzy):
                add(n, b)
        for n in dir(builtins):
            if n in seen or n in KEYWORD_SET:
                continue
            if matches(n, prefix, fuzzy):
                add(n, wrap(getattr(builtins, n)))
        for k in KEYWORDS:
            if matches(k, prefix, fuzzy):
                add(k, None, kw=True)

    results.sort(key=sort_key)
    return results


def parse_int(s, what):
    if not re.fullmatch(r"[+-]?\d+", s or ""):
        raise SithError("invalid %s: %r" % (what, s))
    return int(s)


def main(argv):
    try:
        if not argv or argv[0] != "complete":
            raise SithError("usage: sith.py complete <file> <line> <col> [--fuzzy]")
        args = argv[1:]
        fuzzy = "--fuzzy" in args
        rest = [a for a in args if a != "--fuzzy"]
        if len(rest) != 3:
            raise SithError("usage: sith.py complete <file> <line> <col> [--fuzzy]")
        path, line_s, col_s = rest
        line = parse_int(line_s, "line")
        col = parse_int(col_s, "column")
        if not os.path.isfile(path):
            raise SithError("file not found or not a regular file: %s" % path)
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            raise SithError("cannot read file: %s" % e)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as e:
            raise SithError("file is not valid UTF-8: %s" % e)
        if text.startswith("﻿"):
            text = text[1:]
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        # Avoid importing modules from this tool's own directory.
        here = os.path.dirname(os.path.abspath(__file__))
        sys.path[:] = [p for p in sys.path
                       if os.path.abspath(p or os.getcwd()) != here]
        old_limit = sys.getrecursionlimit()
        sys.setrecursionlimit(max(old_limit, 5000))
        comps = complete(path, text, line, col, fuzzy)
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    out = json.dumps({"completions": comps}, separators=(",", ":"))
    sys.stdout.write(out + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
