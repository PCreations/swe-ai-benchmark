#!/usr/bin/env python3
"""sith - a small static Python code intelligence tool.

Usage:
    python sith.py complete <file> <line> <col> [--fuzzy]
    python sith.py infer <file> <line> <col>
    python sith.py goto <file> <line> <col> [--follow-imports]
    python sith.py signatures <file> <line> <col>
    python sith.py references <file> <line> <col> [--scope file|project]
    python sith.py search <query>
    python sith.py names <file> [--all-scopes]
    python sith.py rename <file> <line> <col> --new-name <name> [--diff]
    python sith.py inline <file> <line> <col> [--diff]
    python sith.py extract-variable <file> <line> <col> --until <l>:<c> --name <n> [--diff]
    python sith.py extract-function <file> <line> <col> --until <l>:<c> --name <n> [--diff]
    python sith.py errors <file>

An optional ``--project <dir>`` sets the project root (default: the
directory containing <file>).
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
import tokenize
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

SETTING_DEFAULTS = {"case_insensitive": True, "dynamic_params": True,
                    "smart_sys_path": True, "add_bracket": False}
# Global run configuration (settings, project config, interpreter namespaces).
CONFIG = {"settings": dict(SETTING_DEFAULTS), "sys_path": [], "added_sys_path": [],
          "file": None, "namespaces": None, "environment_path": ""}


def setting(name):
    return CONFIG["settings"].get(name, SETTING_DEFAULTS[name])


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

def byte_col(line, c):
    return len(line[:c].encode("utf-8"))


def char_col(line, b):
    return len(line.encode("utf-8")[:b].decode("utf-8", "ignore"))


def line_char_col(lines, lineno, bcol):
    if 1 <= lineno <= len(lines):
        return char_col(lines[lineno - 1], bcol)
    return bcol


DEFNAME_RE = re.compile(r"(?:async\s+)?def\s+|class\s+")


def def_name_pos(lines, s):
    if not (1 <= s.lineno <= len(lines)):
        return None
    line = lines[s.lineno - 1]
    m = DEFNAME_RE.match(line, char_col(line, s.col_offset))
    if m and line[m.end():].startswith(s.name):
        return (s.lineno, m.end())
    return None


def except_name_pos(lines, h):
    if not (1 <= h.lineno <= len(lines)):
        return None
    end = getattr(h.type, "end_lineno", None) or h.lineno
    for ln in range(h.lineno, min(end, len(lines)) + 1):
        line = lines[ln - 1]
        start = char_col(line, h.col_offset) if ln == h.lineno else 0
        m = re.compile(r"\bas\s+(%s)\b" % re.escape(h.name)).search(line, start)
        if m:
            return (ln, m.start(1))
    return None


def import_info(lines, stmt):
    """Token positions (char columns) of the names in an import statement."""
    first = stmt.lineno - 1
    last = (getattr(stmt, "end_lineno", None) or stmt.lineno) - 1
    seg = lines[first:last + 1]
    if not seg:
        return None
    c0 = char_col(seg[0], stmt.col_offset)
    seg = [" " * c0 + seg[0][c0:]] + seg[1:]
    toks = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO("\n".join(seg) + "\n").readline):
            if tok.type == tokenize.NAME or (tok.type == tokenize.OP and
                                             tok.string in (".", "...", ",", ";", "(", ")")):
                if tok.string == ";":
                    break
                toks.append((tok.string, first + tok.start[0], tok.start[1]))
            elif tok.type in (tokenize.NEWLINE,):
                break
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    info = {"module": [], "level": 0, "groups": []}
    i = 0
    if isinstance(stmt, ast.ImportFrom):
        if not toks or toks[0][0] != "from":
            return None
        i = 1
        while i < len(toks) and toks[i][0] != "import":
            t = toks[i]
            if t[0] == ".":
                info["level"] += 1
            elif t[0] == "...":
                info["level"] += 3
            else:
                info["module"].append(t)
            i += 1
    while i < len(toks) and toks[i][0] != "import":
        i += 1
    i += 1
    cur = {"parts": [], "as": None}
    after_as = False
    while i < len(toks):
        t = toks[i]
        i += 1
        if t[0] in ("(", ")", "."):
            continue
        if t[0] == ",":
            if cur["parts"]:
                info["groups"].append(cur)
            cur = {"parts": [], "as": None}
            after_as = False
            continue
        if t[0] == "as":
            after_as = True
            continue
        if after_as:
            cur["as"] = t
        else:
            cur["parts"].append(t)
    if cur["parts"]:
        info["groups"].append(cur)
    return info


class Binding(object):
    __slots__ = ("name", "line", "col", "kind", "node", "scope", "data",
                 "alias_pos", "stmt", "owner")

    def __init__(self, name, line, col, kind, node, scope, data=None):
        self.name = name
        self.line = line
        self.col = col
        self.kind = kind
        self.node = node
        self.scope = scope
        self.data = data
        self.alias_pos = None
        self.stmt = None
        self.owner = None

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
    def __init__(self, path, tree, is_package=False, directory=None, text=None):
        self.path = path
        self.dir = directory or os.path.dirname(os.path.abspath(path))
        self.is_package = is_package
        self.node_scope = {}
        self.tree = tree
        self.lines = text.split("\n") if text is not None else []
        self.import_info = {}
        self.is_stub = path.endswith(".pyi")
        self.runtime = None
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
        self.cur = None

    def add(self, scope, b):
        if b.stmt is None:
            b.stmt = self.cur
        scope.add(b)
        return b

    def body(self, stmts, scope):
        for s in stmts:
            self.stmt(s, scope)

    def stmt(self, s, scope):
        prev = self.cur
        self.cur = s
        try:
            self._stmt(s, scope)
        finally:
            self.cur = prev

    def args_exprs(self, args, scope):
        for d in list(args.defaults) + [d for d in args.kw_defaults if d is not None]:
            self.expr(d, scope)

    def params(self, args, fscope, fnode):
        posargs = list(getattr(args, "posonlyargs", [])) + list(args.args)
        defaults = [None] * (len(posargs) - len(args.defaults)) + list(args.defaults)
        idx = 0
        for a, d in zip(posargs, defaults):
            self.add(fscope, Binding(a.arg, a.lineno, a.col_offset, "param", a, fscope,
                               {"func": fnode, "index": idx, "default": d,
                                "annotation": a.annotation, "star": None}))
            idx += 1
        if args.vararg is not None:
            a = args.vararg
            self.add(fscope, Binding(a.arg, a.lineno, a.col_offset, "param", a, fscope,
                               {"func": fnode, "index": idx, "default": None,
                                "annotation": None, "star": "*"}))
            idx += 1
        for a, d in zip(args.kwonlyargs, args.kw_defaults):
            self.add(fscope, Binding(a.arg, a.lineno, a.col_offset, "param", a, fscope,
                               {"func": fnode, "index": idx, "default": d,
                                "annotation": a.annotation, "star": None}))
            idx += 1
        if args.kwarg is not None:
            a = args.kwarg
            self.add(fscope, Binding(a.arg, a.lineno, a.col_offset, "param", a, fscope,
                               {"func": fnode, "index": idx, "default": None,
                                "annotation": None, "star": "**"}))

    def target(self, t, value, scope, kind=None):
        if isinstance(t, ast.Name):
            k = kind or ("assign" if value is not None else "stmt")
            self.add(scope, Binding(t.id, t.lineno, t.col_offset, k, value, scope))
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

    def _stmt(self, s, scope):
        if isinstance(s, FUNC_NODES):
            for d in s.decorator_list:
                self.expr(d, scope)
            self.args_exprs(s.args, scope)
            b = self.add(scope, Binding(s.name, s.lineno, s.col_offset, "function", s, scope))
            b.alias_pos = def_name_pos(self.mod.lines, s)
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
            b = self.add(scope, Binding(s.name, s.lineno, s.col_offset, "class", s, scope))
            b.alias_pos = def_name_pos(self.mod.lines, s)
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
                self.add(scope, Binding(s.target.id, s.target.lineno, s.target.col_offset,
                                  "assign", s.value, scope, {"annotation": s.annotation}))
            else:
                self.expr(s.target, scope)
            self.expr(s.value, scope)
            return
        if isinstance(s, ast.AugAssign):
            if isinstance(s.target, ast.Name):
                if not any(b.name == s.target.id for b in scope.bindings):
                    self.add(scope, Binding(s.target.id, s.target.lineno,
                                      s.target.col_offset, "stmt", None, scope))
            else:
                self.expr(s.target, scope)
            self.expr(s.value, scope)
            return
        if isinstance(s, (ast.For, ast.AsyncFor)):
            self.expr(s.iter, scope)
            if isinstance(s.target, ast.Name):
                self.add(scope, Binding(s.target.id, s.target.lineno, s.target.col_offset,
                                        "for", s.iter, scope))
            else:
                self.target(s.target, None, scope)
            self.body(s.body, scope)
            self.body(s.orelse, scope)
            return
        if isinstance(s, (ast.With, ast.AsyncWith)):
            for item in s.items:
                self.expr(item.context_expr, scope)
                ov = item.optional_vars
                if isinstance(ov, ast.Name):
                    self.add(scope, Binding(ov.id, ov.lineno, ov.col_offset, "with",
                                            item.context_expr, scope))
                elif ov is not None:
                    self.target(ov, None, scope)
            self.body(s.body, scope)
            return
        if isinstance(s, (ast.Import, ast.ImportFrom)):
            info = import_info(self.mod.lines, s)
            self.mod.import_info[id(s)] = info
            groups = info["groups"] if info and len(info["groups"]) == len(s.names) else None
        if isinstance(s, ast.Import):
            for i, a in enumerate(s.names):
                if a.asname:
                    b = self.add(scope, Binding(a.asname, s.lineno, s.col_offset, "import",
                                                None, scope, (a.name, True)))
                else:
                    b = self.add(scope, Binding(a.name.split(".")[0], s.lineno, s.col_offset,
                                                "import", None, scope, (a.name, False)))
                if groups:
                    g = groups[i]
                    t = g["as"] or (g["parts"][0] if g["parts"] else None)
                    if t:
                        b.alias_pos = (t[1], t[2])
            return
        if isinstance(s, ast.ImportFrom):
            for i, a in enumerate(s.names):
                if a.name == "*":
                    self.add(scope, Binding("*", s.lineno, s.col_offset, "star", None,
                                            scope, (s.module or "", s.level or 0)))
                else:
                    b = self.add(scope, Binding(a.asname or a.name, s.lineno, s.col_offset,
                                                "importfrom", None, scope,
                                                (s.module or "", s.level or 0, a.name)))
                    if groups:
                        g = groups[i]
                        t = g["as"] or (g["parts"][0] if g["parts"] else None)
                        if t:
                            b.alias_pos = (t[1], t[2])
            return
        if isinstance(s, (ast.Global, ast.Nonlocal)):
            return
        if isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
            self.body(s.body, scope)
            for h in s.handlers:
                if h.type is not None:
                    self.expr(h.type, scope)
                if h.name:
                    b = Binding(h.name, h.lineno, h.col_offset, "except", h.type, scope)
                    b.stmt = h
                    b.alias_pos = except_name_pos(self.mod.lines, h)
                    self.add(scope, b)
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
                self.add(scope, Binding(name, node.lineno, node.col_offset, "stmt", None, scope))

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
                if isinstance(g.target, ast.Name):
                    self.add(cs, Binding(g.target.id, g.target.lineno, g.target.col_offset,
                                         "for", g.iter, cs))
                else:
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
            b = Binding(node.target.id, node.target.lineno, node.target.col_offset,
                        "assign", node.value, s)
            b.stmt = node
            self.add(s, b)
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

    def __init__(self, cls, elts=None, ekind=None, gen=None):
        self.cls = cls
        self.elts = elts
        self.ekind = ekind
        self.gen = gen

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

_STDLIB_DIRS = None


def stdlib_dirs():
    global _STDLIB_DIRS
    if _STDLIB_DIRS is None:
        import sysconfig
        ds = set()
        for k in ("stdlib", "platstdlib"):
            try:
                v = sysconfig.get_paths().get(k)
            except Exception:
                v = None
            if v:
                ds.add(os.path.realpath(v))
        for d in list(ds):
            ds.add(os.path.join(d, "lib-dynload"))
        _STDLIB_DIRS = sorted(ds)
    return _STDLIB_DIRS


def stdlib_top_names():
    import pkgutil
    names = set(n for n in sys.builtin_module_names)
    try:
        for mi in pkgutil.iter_modules(stdlib_dirs()):
            names.add(mi.name)
    except Exception:
        pass
    return sorted(n for n in names if n.isidentifier() and n not in
                  ("site-packages", "__pycache__", "this", "antigravity"))


class Analyzer(object):
    def __init__(self, main_dir):
        self.main_dir = main_dir
        self.static_cache = {}
        self.runtime_cache = {}
        self.guard = set()
        self.depth = 0
        self.exclude = None  # predicate on bindings (cursor token)
        self.self_attr_cache = {}
        self.flow_cache = {}
        self.main_mod = None
        self.stdlib_cache = {}
        self._roots = None

    def search_roots(self):
        """Import roots, in order (auto-detected / configured)."""
        if self._roots is not None:
            return self._roots
        main = os.path.abspath(self.main_dir)

        def absol(p):
            p = os.path.expanduser(p)
            return os.path.abspath(p if os.path.isabs(p) else os.path.join(main, p))
        roots = []
        if CONFIG["sys_path"]:
            roots += [absol(p) for p in CONFIG["sys_path"]]
        elif setting("smart_sys_path"):
            roots.append(main)
            f = CONFIG.get("file")
            if f:
                d = os.path.dirname(os.path.abspath(f))
                while os.path.isfile(os.path.join(d, "__init__.py")) and \
                        os.path.dirname(d) != d:
                    d = os.path.dirname(d)
                roots.append(d)
        roots += [absol(p) for p in CONFIG["added_sys_path"]]
        out = []
        for r in roots:
            if r not in out:
                out.append(r)
        self._roots = out
        return out

    def root_of(self, path):
        """The import root under which *path* lives (main_dir preferred)."""
        path = os.path.abspath(path)
        cands = [os.path.abspath(self.main_dir)] + self.search_roots()
        best = None
        for r in cands:
            rel = os.path.relpath(path, r)
            if not rel.startswith("..") and (best is None or len(r) > len(best)):
                best = r
        return best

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
                             is_package=os.path.basename(path) in ("__init__.py",
                                                                   "__init__.pyi"),
                             text=text)
        self.static_cache[path] = mod
        return mod

    def find_local(self, base, parts):
        path = base
        for i, p in enumerate(parts):
            if not p or not p.isidentifier():
                return None
            cand = os.path.join(path, p)
            if i == len(parts) - 1:
                init = os.path.join(cand, "__init__.py")
                if os.path.isfile(init):
                    return init
                f = cand + ".py"
                if os.path.isfile(f):
                    return f
                init = os.path.join(cand, "__init__.pyi")
                if os.path.isfile(init):
                    return init
                f = cand + ".pyi"
                if os.path.isfile(f):
                    return f
                if os.path.isdir(cand):
                    return cand
                return None
            if os.path.isdir(cand):
                path = cand
            else:
                return None
        return None

    def is_stdlib(self, name):
        top = name.split(".")[0]
        if top in self.stdlib_cache:
            return self.stdlib_cache[top]
        ok = False
        if top in sys.builtin_module_names:
            ok = True
        elif top.isidentifier():
            try:
                import importlib.util
                spec = importlib.util.find_spec(top)
            except BaseException:
                spec = None
            if spec is not None:
                locs = []
                if spec.origin and spec.origin not in ("built-in", "frozen"):
                    locs.append(spec.origin)
                elif spec.origin in ("built-in", "frozen"):
                    ok = True
                locs += list(spec.submodule_search_locations or [])
                for loc in locs:
                    loc = os.path.realpath(loc)
                    if "site-packages" in loc or "dist-packages" in loc:
                        continue
                    if any(loc.startswith(d + os.sep) for d in stdlib_dirs()):
                        ok = True
                        break
        self.stdlib_cache[top] = ok
        return ok

    def runtime_import(self, name):
        if name in self.runtime_cache:
            return self.runtime_cache[name]
        self.runtime_cache[name] = None
        if not self.is_stdlib(name):
            return None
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
        stubs = os.path.join(self.main_dir, "stubs")
        for base in self.search_roots() + [stubs]:
            p = self.find_local(base, parts)
            if p and (base != stubs or p.endswith(".pyi")):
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
            if not self.in_project(d):
                return None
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

    def in_project(self, d):
        root = os.path.abspath(self.main_dir)
        d = os.path.abspath(d)
        return d == root or d.startswith(root.rstrip(os.sep) + os.sep)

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

    def lookup_all(self, name, scope, pos):
        """Return list of (Binding-or-Value, constraints) reaching ``pos``."""
        passed_func = False
        for s, filt in self.layers(scope):
            if passed_func:
                filt = False
            if s.kind in ("function", "lambda"):
                passed_func = True
            r = None
            if s.kind in ("module", "function", "class"):
                r = self.reaching(s, name, pos if filt else None)
            if r is None:
                found = None
                for b in s.get_bindings(self):
                    if b.name == name and self.visible(b, filt, pos):
                        found = b
                r = [(found, ())] if found is not None else []
            if r:
                return r
        if name not in KEYWORD_SET and hasattr(builtins, name):
            return [(wrap(getattr(builtins, name)), ())]
        return []

    def reaching(self, s, name, pos):
        cands = [b for b in s.get_bindings(self)
                 if b.name == name and self.visible(b, False, None)]
        if not cands:
            return []
        key = (id(s), name, pos)
        if key in self.flow_cache:
            return self.flow_cache[key]
        try:
            r = Flow(s, cands, pos).result()
        except RecursionError:
            r = None
        self.flow_cache[key] = r
        return r

    def scope_of(self, node, module):
        return module.node_scope.get(node)

    # -- stubs -------------------------------------------------------------
    def module_parts(self, mod):
        root = self.root_of(mod.path)
        if root is None:
            return None
        rel = os.path.relpath(mod.path, root)
        if rel.startswith(".."):
            return None
        parts = [p for p in rel.split(os.sep) if p and p != "."]
        if not parts:
            return None
        last = parts[-1]
        for ext in (".pyi", ".py"):
            if last.endswith(ext):
                parts[-1] = last[:-len(ext)]
                break
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if mod.is_stub and parts and parts[0] == "stubs":
            parts = parts[1:]
        return parts

    def stub_module(self, mod):
        if mod is None or mod.is_stub:
            return None
        cache = self.__dict__.setdefault("stub_cache", {})
        if mod.path in cache:
            return cache[mod.path]
        cache[mod.path] = None
        cands = []
        if mod.path.endswith(".py"):
            cands.append(mod.path[:-3] + ".pyi")
        elif mod.is_package and os.path.isdir(mod.path):
            cands.append(os.path.join(mod.path, "__init__.pyi"))
        parts = self.module_parts(mod)
        if parts:
            base = os.path.join(self.main_dir, "stubs", *parts)
            cands += [base + ".pyi", os.path.join(base, "__init__.pyi")]
        for c in cands:
            if os.path.isfile(c):
                sm = self.load_static(c)
                if sm is not None:
                    sm.runtime = mod
                    cache[mod.path] = sm
                    return sm
        return None

    def _mirror(self, scope, root_fn):
        if scope is None:
            return None
        if scope.kind == "module":
            m = root_fn(scope.module)
            return m.scope if m is not None else None
        if scope.kind not in ("class", "function"):
            return None
        ps = self._mirror(scope.parent, root_fn)
        if ps is None:
            return None
        kind = scope.kind
        found = None
        for b in ps.bindings:
            if b.name == scope.node.name and b.kind == kind:
                found = b
        if found is None:
            return None
        return self.scope_of(found.node, ps.module)

    def stub_scope(self, scope):
        if scope is None or scope.module.is_stub:
            return None
        return self._mirror(scope, self.stub_module)

    def runtime_scope(self, scope):
        if scope is None or not scope.module.is_stub:
            return None
        return self._mirror(scope, lambda m: m.runtime)

    def stub_bindings(self, scope, name):
        ss = self.stub_scope(scope)
        if ss is None:
            return []
        return [b for b in ss.bindings if b.name == name and b.kind != "star"]

    def unstub(self, vals):
        out = []
        for v in vals:
            if isinstance(v, SClassV) and v.scope.module.is_stub:
                rs = self.runtime_scope(v.scope)
                if rs is not None:
                    v = SClassV(rs)
            elif isinstance(v, InstanceV) and isinstance(v.cls, SClassV) and \
                    v.cls.scope.module.is_stub:
                rs = self.runtime_scope(v.cls.scope)
                if rs is not None:
                    v = InstanceV(SClassV(rs), v.elts, v.ekind, v.gen)
            out.append(v)
        return out

    def stub_binding_values(self, b):
        """Type information for ``b`` coming from a stub, or None."""
        if b.scope.module.is_stub:
            return None
        if b.kind not in ("assign", "stmt", "for", "with", "except"):
            return None
        owner = b.owner
        if owner is None and b.scope.kind not in ("module", "class"):
            return None
        sbs = self.stub_bindings(owner or b.scope, b.name)
        if not sbs:
            return None
        sb = sbs[-1]
        if sb.kind == "assign":
            ann = sb.data.get("annotation") if isinstance(sb.data, dict) else None
            if ann is not None:
                vals = self.unstub(self.ann_values(ann, sb.scope, None))
                if vals:
                    return vals
            return None
        if sb.kind in ("function", "class"):
            return self.infer_binding(sb)
        return None

    def stub_func(self, f):
        """Stub FunctionDef scope corresponding to SFuncV ``f``."""
        if f.scope is None or f.scope.kind != "function":
            return None
        return self.stub_scope(f.scope)

    def module_bindings_stub(self, mod, name):
        bs = self.module_bindings(mod, name)
        if bs:
            return bs
        sm = self.stub_module(mod)
        if sm is not None:
            return self.module_bindings(sm, name)
        return []

    def class_members_stub(self, cv):
        members = self.class_members(cv)
        ss = self.stub_scope(cv.scope)
        if ss is not None:
            for k, b in self.class_members(SClassV(ss)).items():
                members.setdefault(k, b)
        return members

    # -- inference ---------------------------------------------------------
    def infer_binding(self, b):
        key = ("b", id(b))
        if key in self.guard or self.depth > 60:
            return []
        self.guard.add(key)
        self.depth += 1
        try:
            sv = self.stub_binding_values(b)
            if sv:
                return dedupe(sv)
            return dedupe(self._infer_binding(b) or [])
        except RecursionError:
            return []
        finally:
            self.guard.discard(key)
            self.depth -= 1

    def infer_binding1(self, b):
        vals = self.infer_binding(b)
        return vals[0] if vals else None

    def _infer_binding(self, b):
        k = b.kind
        mod = b.scope.module
        if k == "function":
            return [SFuncV(b.node, self.scope_of(b.node, mod))]
        if k == "class":
            cs = self.scope_of(b.node, mod)
            return [SClassV(cs)] if cs is not None else []
        if k == "import":
            modname, has_as = b.data
            if has_as:
                return opt(self.resolve_module(modname, mod))
            first = modname.split(".")[0]
            if first != modname:
                self.resolve_module(modname, mod)
            return opt(self.resolve_module(first, mod))
        if k == "importfrom":
            modname, level, name = b.data
            mv = self.resolve_import(modname, level, mod)
            if mv is None:
                return []
            v = self.getattr_values(mv, name)
            if not v and isinstance(mv, RModuleV):
                full = mv.obj.__name__ + "." + name
                m = self.runtime_import(full)
                if m is not None:
                    v = [RModuleV(m)]
            return v
        if k == "assign":
            ann = b.data.get("annotation") if isinstance(b.data, dict) else None
            if ann is not None:
                vals = self.ann_values(ann, b.scope, b.pos)
                if vals:
                    return vals
            if b.node is not None:
                return self.infer(b.node, b.scope, b.pos)
            return []
        if k == "param":
            return self.param_values(b)
        if k == "except":
            if b.node is None:
                return []
            t = b.node
            elts = t.elts if isinstance(t, ast.Tuple) else [t]
            out = []
            for e in elts:
                out += self.instance_of(self.infer(e, b.scope, b.pos))
            return out
        if k == "starname":
            mv, name = b.data
            return self.getattr_values(mv, name)
        if k == "for":
            return self.iter_values(self.infer(b.node, b.scope, b.pos))
        if k == "with":
            out = []
            for v in self.infer(b.node, b.scope, b.pos):
                if isinstance(v, InstanceV) and isinstance(v.cls, SClassV):
                    m = self.class_members(v.cls).get("__enter__")
                    if m is not None and m.kind == "function":
                        out += self.return_values(SFuncV(m.node, self.scope_of(m.node, m.scope.module)))
                        continue
                out.append(v)
            return out
        return []

    def instance_of(self, vals):
        out = []
        for v in vals:
            if v is None:
                continue
            if v.kind == "class":
                out.append(InstanceV(v))
            elif isinstance(v, RObjV):
                origin = getattr(v.obj, "__origin__", None)
                if inspect.isclass(origin):
                    out.append(InstanceV(RObjV(origin)))
        return out

    def ann_values(self, ann, scope, pos):
        if ann is None:
            return []
        if isinstance(ann, ast.Constant):
            if ann.value is None:
                return [none_v()]
            if isinstance(ann.value, str):
                try:
                    node = ast.parse(ann.value.strip(), mode="eval").body
                except SyntaxError:
                    return []
                return self.ann_values(node, scope, pos)
            return []
        if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
            return dedupe(self.ann_values(ann.left, scope, pos) +
                          self.ann_values(ann.right, scope, pos))
        if isinstance(ann, ast.Subscript):
            base = ann.value
            bname = base.attr if isinstance(base, ast.Attribute) else \
                getattr(base, "id", None)
            sl = ann.slice
            if bname == "Optional":
                return dedupe(self.ann_values(sl, scope, pos) + [none_v()])
            if bname == "Union":
                elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
                out = []
                for e in elts:
                    out += self.ann_values(e, scope, pos)
                return dedupe(out)
            if bname in ("Type", "type"):
                return dedupe([v for v in self.infer(sl, scope, pos) if v.kind == "class"])
            return self.ann_values(base, scope, pos)
        return dedupe(self.instance_of(self.infer(ann, scope, pos)))

    def method_kind(self, func):
        decos = set()
        for dec in func.decorator_list:
            if isinstance(dec, ast.Name):
                decos.add(dec.id)
            elif isinstance(dec, ast.Attribute):
                decos.add(dec.attr)
        if "staticmethod" in decos:
            return "static"
        if "classmethod" in decos or func.name == "__new__":
            return "class"
        return "instance"

    def param_values(self, b):
        d = b.data
        if d["star"] == "*":
            return [InstanceV(RObjV(tuple))]
        if d["star"] == "**":
            return [InstanceV(RObjV(dict))]
        func = d["func"]
        fscope = b.scope
        outer = fscope.parent
        if d["index"] == 0 and isinstance(func, FUNC_NODES) and outer is not None \
                and outer.kind == "class":
            mk = self.method_kind(func)
            if mk != "static":
                cv = SClassV(outer)
                if mk == "class":
                    return [cv]
                return [InstanceV(cv)]
        fpos = (func.lineno, func.col_offset)
        if isinstance(func, FUNC_NODES):
            ss = self.stub_scope(fscope)
            if ss is not None:
                for sb in ss.bindings:
                    if sb.kind == "param" and sb.name == b.name and \
                            sb.data.get("annotation") is not None and ss.parent is not None:
                        vals = self.unstub(self.ann_values(sb.data["annotation"],
                                                           ss.parent, None))
                        if vals:
                            return vals
        ann = d["annotation"]
        if ann is not None and outer is not None:
            vals = self.ann_values(ann, outer, None)
            if vals:
                return vals
        out = []
        if d["default"] is not None and outer is not None:
            out += self.infer(d["default"], outer, fpos)
        if not fscope.module.is_stub:
            out += self.callsite_values(b)
        return dedupe(out)

    def callsite_values(self, b):
        d = b.data
        func = d["func"]
        if not isinstance(func, FUNC_NODES) or d["star"] or not setting("dynamic_params"):
            return []
        key = ("cs", id(b))
        if key in self.guard or self.depth > 40:
            return []
        self.guard.add(key)
        try:
            outer = b.scope.parent
            is_method = outer is not None and outer.kind == "class" and \
                self.method_kind(func) != "static"
            names = {func.name}
            if is_method and func.name == "__init__":
                names = {outer.node.name}
            nposargs = len(getattr(func.args, "posonlyargs", [])) + len(func.args.args)
            mods = [b.scope.module]
            out = []
            count = 0
            for m in mods:
                for c in ast.walk(m.tree):
                    if not isinstance(c, ast.Call):
                        continue
                    fn = c.func
                    if not ((isinstance(fn, ast.Name) and fn.id in names) or
                            (isinstance(fn, ast.Attribute) and fn.attr in names)):
                        continue
                    count += 1
                    if count > 30:
                        break
                    cpos = (c.lineno, c.col_offset)
                    cscope = find_scope(m.scope, cpos)
                    fvals = self.infer(fn, cscope, cpos)
                    if not any((isinstance(v, SFuncV) and v.node is func) or
                               (isinstance(v, SClassV) and outer is not None and
                                v.node is outer.node and func.name == "__init__")
                               for v in fvals):
                        continue
                    idx = d["index"] - (1 if is_method else 0)
                    arg = None
                    if 0 <= idx < len(c.args) and d["index"] < nposargs and \
                            not any(isinstance(a, ast.Starred) for a in c.args[:idx + 1]):
                        arg = c.args[idx]
                    if arg is None:
                        for kw in c.keywords:
                            if kw.arg == b.name:
                                arg = kw.value
                    if arg is not None:
                        out += self.infer(arg, cscope, cpos)
            return out
        finally:
            self.guard.discard(key)

    def infer(self, node, scope, pos):
        if node is None or scope is None:
            return []
        self.depth += 1
        try:
            if self.depth > 80:
                return []
            return dedupe(self._infer(node, scope, pos) or [])
        except RecursionError:
            return []
        finally:
            self.depth -= 1

    def infer1(self, node, scope, pos):
        vals = self.infer(node, scope, pos)
        return vals[0] if vals else None

    def _infer(self, node, scope, pos):
        if isinstance(node, ast.Name):
            if node.id == PLACEHOLDER:
                return []
            out = []
            for item, cons in self.lookup_all(node.id, scope, pos):
                vals = self.infer_binding(item) if isinstance(item, Binding) else [item]
                if cons:
                    vals = self.apply_cons(vals, cons)
                out.extend(vals)
            return out
        if isinstance(node, ast.Attribute):
            out = []
            for base in self.infer(node.value, scope, pos):
                out += self.getattr_values(base, node.attr)
            return out
        if isinstance(node, ast.Call):
            out = []
            for f in self.infer(node.func, scope, pos):
                out += self.call_values(f, node, scope, pos)
            return out
        if isinstance(node, ast.Constant):
            return [InstanceV(RObjV(type(node.value)))]
        if isinstance(node, ast.JoinedStr):
            return [InstanceV(RObjV(str))]
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            t = {ast.List: list, ast.Tuple: tuple, ast.Set: set}[type(node)]
            return [InstanceV(RObjV(t), elts=[(e, scope, pos) for e in node.elts
                                              if not isinstance(e, ast.Starred)],
                              ekind="seq")]
        if isinstance(node, ast.ListComp):
            return [InstanceV(RObjV(list))]
        if isinstance(node, ast.Dict):
            return [InstanceV(RObjV(dict), elts=[(k, v, scope, pos) for k, v in
                                                 zip(node.keys, node.values) if k is not None],
                              ekind="dict")]
        if isinstance(node, ast.DictComp):
            return [InstanceV(RObjV(dict))]
        if isinstance(node, ast.SetComp):
            return [InstanceV(RObjV(set))]
        if isinstance(node, ast.GeneratorExp):
            return [InstanceV(RObjV(types.GeneratorType))]
        if isinstance(node, ast.Lambda):
            return [SFuncV(node, self.scope_of(node, scope.module))]
        if isinstance(node, ast.BinOp):
            out = []
            for left in self.infer(node.left, scope, pos):
                if isinstance(left, InstanceV) and isinstance(left.cls, RObjV) and \
                        left.cls.obj in SAMPLE_TYPES:
                    if left.cls.obj is bool:
                        out.append(InstanceV(RObjV(int)))
                    else:
                        out.append(InstanceV(left.cls))
                elif isinstance(left, InstanceV) and isinstance(left.cls, SClassV):
                    dn = BINOP_DUNDERS.get(type(node.op))
                    m = self.class_members(left.cls).get(dn) if dn else None
                    if m is not None and m.kind == "function":
                        out += self.return_values(SFuncV(m.node, self.scope_of(m.node, m.scope.module)))
            return out
        if isinstance(node, ast.BoolOp):
            out = []
            for v in node.values:
                out += self.infer(v, scope, pos)
            return out
        if isinstance(node, ast.IfExp):
            return self.infer(node.body, scope, pos) + self.infer(node.orelse, scope, pos)
        if isinstance(node, ast.Compare):
            return [InstanceV(RObjV(bool))]
        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not):
                return [InstanceV(RObjV(bool))]
            return self.infer(node.operand, scope, pos)
        if isinstance(node, ast.Subscript):
            return self.subscript_values(node, scope, pos)
        if isinstance(node, getattr(ast, "NamedExpr", ())):
            return self.infer(node.value, scope, pos)
        return []

    def subscript_values(self, node, scope, pos):
        out = []
        sl = node.slice
        for base in self.infer(node.value, scope, pos):
            if not isinstance(base, InstanceV):
                continue
            cls = base.cls
            if isinstance(cls, RObjV) and cls.obj in (str, bytes, bytearray):
                out.append(base)
            elif base.ekind == "seq":
                if isinstance(sl, ast.Slice):
                    out.append(base)
                elif isinstance(sl, ast.Constant) and isinstance(sl.value, int) and \
                        cls.obj is tuple and -len(base.elts) <= sl.value < len(base.elts):
                    n, s, p = base.elts[sl.value]
                    out += self.infer(n, s, p)
                else:
                    for n, s, p in base.elts:
                        out += self.infer(n, s, p)
            elif base.ekind == "dict":
                matched = []
                if isinstance(sl, ast.Constant):
                    matched = [e for e in base.elts if isinstance(e[0], ast.Constant)
                               and e[0].value == sl.value]
                for k, v, s, p in (matched or base.elts):
                    out += self.infer(v, s, p)
            elif isinstance(cls, RObjV) and cls.obj in (list, tuple) and \
                    isinstance(sl, ast.Slice):
                out.append(base)
            elif isinstance(cls, SClassV):
                m = self.class_members(cls).get("__getitem__")
                if m is not None and m.kind == "function":
                    out += self.return_values(SFuncV(m.node, self.scope_of(m.node, m.scope.module)))
        return out

    def iter_values(self, vals):
        out = []
        for v in vals:
            if not isinstance(v, InstanceV):
                continue
            if v.ekind == "seq":
                for n, s, p in v.elts:
                    out += self.infer(n, s, p)
            elif v.ekind == "dict":
                for k, _v, s, p in v.elts:
                    out += self.infer(k, s, p)
            elif v.ekind == "gen":
                f = v.gen
                for y in walk_no_nested(f.node.body):
                    if isinstance(y, ast.Yield) and y.value is not None:
                        out += self.infer(y.value, f.scope, (y.lineno, y.col_offset))
            elif isinstance(v.cls, RObjV):
                if v.cls.obj is str:
                    out.append(InstanceV(RObjV(str)))
                elif v.cls.obj in (bytes, bytearray, range):
                    out.append(InstanceV(RObjV(int)))
            elif isinstance(v.cls, SClassV):
                m = self.class_members(v.cls).get("__iter__")
                if m is not None and m.kind == "function":
                    its = self.return_values(SFuncV(m.node, self.scope_of(m.node, m.scope.module)))
                    for it in its:
                        if isinstance(it, InstanceV) and it.ekind == "gen":
                            out += self.iter_values([it])
                        elif isinstance(it, InstanceV) and isinstance(it.cls, SClassV):
                            nx = self.class_members(it.cls).get("__next__")
                            if nx is not None and nx.kind == "function":
                                out += self.return_values(
                                    SFuncV(nx.node, self.scope_of(nx.node, nx.scope.module)))
        return dedupe(out)

    def call_values(self, f, node=None, scope=None, pos=None):
        if f is None:
            return []
        if f.kind == "class":
            if isinstance(f, RObjV) and f.obj is type:
                if node is not None and len(node.args) == 1:
                    out = []
                    for v in self.infer(node.args[0], scope, pos):
                        if isinstance(v, InstanceV):
                            out.append(v.cls)
                    return out
                return []
            return [InstanceV(f)]
        if isinstance(f, SFuncV):
            return self.return_values(f)
        if isinstance(f, RObjV) and f.kind == "function":
            return builtin_call_values(f.obj)
        return []

    def return_values(self, f):
        key = ("r", id(f.node))
        if key in self.guard:
            return []
        self.guard.add(key)
        try:
            node = f.node
            if isinstance(node, ast.Lambda):
                return self.infer(node.body, f.scope, None)
            if f.scope is None:
                return []
            ss = self.stub_func(f)
            if ss is not None and getattr(ss.node, "returns", None) is not None:
                vals = self.unstub(self.ann_values(ss.node.returns, ss.parent, None))
                if vals:
                    return vals
            if f.scope.module.is_stub:
                if getattr(node, "returns", None) is not None and f.scope.parent is not None:
                    return self.unstub(self.ann_values(node.returns, f.scope.parent, None))
                return []
            rets = []
            has_yield = False
            for r in walk_no_nested(node.body):
                if isinstance(r, (ast.Yield, ast.YieldFrom)):
                    has_yield = True
                elif isinstance(r, ast.Return):
                    rets.append(r)
            if has_yield:
                return [InstanceV(RObjV(types.GeneratorType), ekind="gen", gen=f)]
            if not rets:
                return [none_v()]
            out = []
            for r in rets:
                if r.value is None:
                    out.append(none_v())
                else:
                    out += self.infer(r.value, f.scope, (r.lineno, r.col_offset))
            return dedupe(out)
        finally:
            self.guard.discard(key)

    def return_value(self, f):
        vals = self.return_values(f)
        return vals[0] if vals else None

    # -- narrowing -----------------------------------------------------------
    def class_targets(self, node, scope):
        elts = node.elts if isinstance(node, ast.Tuple) else [node]
        out = []
        for e in elts:
            for v in self.infer(e, scope, (e.lineno, e.col_offset)):
                if v.kind == "class":
                    out.append(v)
        return out

    def is_subclass(self, c, k, seen=None):
        if vkey(c) == vkey(k):
            return True
        if isinstance(c, RObjV) and isinstance(k, RObjV):
            try:
                return issubclass(c.obj, k.obj)
            except Exception:
                return False
        if isinstance(c, SClassV):
            seen = seen or set()
            if id(c.node) in seen:
                return False
            seen.add(id(c.node))
            return any(self.is_subclass(b, k, seen) for b in self.class_bases(c))
        return False

    def apply_cons(self, vals, cons):
        for c in cons:
            kind = c[0]
            if kind == "none":
                vals = [v for v in vals if is_none_v(v)] or [none_v()]
            elif kind == "notnone":
                vals = [v for v in vals if not is_none_v(v)]
            elif kind in ("isinst", "notinst"):
                classes = self.class_targets(c[1], c[2])
                if not classes:
                    continue

                def match(v):
                    return isinstance(v, InstanceV) and \
                        any(self.is_subclass(v.cls, k) for k in classes)
                if kind == "isinst":
                    vals = [v for v in vals if match(v)] or [InstanceV(k) for k in classes]
                else:
                    vals = [v for v in vals if not match(v)]
        return vals

    # -- attributes ---------------------------------------------------------
    def class_bases(self, cv):
        out = []
        node = cv.node
        outer = cv.scope.parent
        for bexpr in node.bases:
            for bv in self.infer(bexpr, outer, (node.lineno, node.col_offset)):
                if isinstance(bv, SClassV) and bv.node is not node:
                    out.append(bv)
                    break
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
        """name -> list of bindings (preferred first)."""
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
        init_res = {}
        other_res = {}
        self.self_attr_cache[key] = {}
        for meth in cv.node.body:
            if not isinstance(meth, FUNC_NODES) or self.method_kind(meth) != "instance":
                continue
            fscope = self.scope_of(meth, cv.scope.module)
            args = list(getattr(meth.args, "posonlyargs", [])) + list(meth.args.args)
            if not args or fscope is None:
                continue
            self.collect_self_attrs(meth, fscope, args[0].arg, cv.scope,
                                    init_res if meth.name == "__init__" else other_res)
        result = {}
        for name, bs in init_res.items():
            result[name] = list(reversed(bs))
        for name, bs in other_res.items():
            result.setdefault(name, []).extend(bs)
        self.self_attr_cache[key] = result
        return result

    def collect_self_attrs(self, meth, fscope, selfname, owner, result):
        def is_self_attr(t):
            return isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                and t.value.id == selfname

        def add(t, kind, value, stmt, data=None):
            b = Binding(t.attr, t.end_lineno, t.end_col_offset - len(t.attr.encode("utf-8")),
                        kind, value, fscope, data)
            b.stmt = stmt
            b.owner = owner
            result.setdefault(t.attr, []).append(b)

        for n in walk_no_nested(meth.body):
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    if is_self_attr(t):
                        add(t, "assign", n.value, n)
                    elif isinstance(t, (ast.Tuple, ast.List)):
                        for e in t.elts:
                            if isinstance(e, ast.Starred):
                                e = e.value
                            if is_self_attr(e):
                                add(e, "stmt", None, n)
            elif isinstance(n, ast.AnnAssign) and is_self_attr(n.target):
                add(n.target, "assign", n.value, n, {"annotation": n.annotation})
            elif isinstance(n, (ast.AugAssign, ast.For, ast.AsyncFor)) and \
                    is_self_attr(n.target):
                if n.target.attr not in result:
                    add(n.target, "stmt", None, n)
            elif isinstance(n, ast.withitem) and is_self_attr(n.optional_vars):
                add(n.optional_vars, "stmt", None, meth)

    def module_binding(self, mod, name):
        found = None
        for b in mod.scope.get_bindings(self):
            if b.name == name and b.kind != "star":
                found = b
        return found

    def module_bindings(self, mod, name):
        r = self.reaching(mod.scope, name, None)
        if r is None:
            b = self.module_binding(mod, name)
            return [b] if b is not None else []
        return [b for b, _c in r]

    def member_values(self, b):
        if b.kind == "function" and is_property(b.node):
            return self.return_values(SFuncV(b.node, self.scope_of(b.node, b.scope.module)))
        return self.infer_binding(b)

    def getattr_values(self, v, name):
        if v is None:
            return []
        if isinstance(v, SModuleV):
            bs = self.module_bindings(v.mod, name)
            if bs:
                out = []
                for b in bs:
                    out += self.infer_binding(b)
                return dedupe(out)
            if v.mod.is_package:
                p = self.find_local(v.mod.dir, [name])
                if p:
                    m = self.load_static(p)
                    return [SModuleV(m)] if m else []
            sm = self.stub_module(v.mod)
            if sm is not None:
                return self.unstub(self.getattr_values(SModuleV(sm), name))
            return []
        if isinstance(v, RModuleV):
            ok, obj = safe_getattr(v.obj, name)
            if ok:
                return [wrap(obj)]
            m = self.runtime_import(getattr(v.obj, "__name__", "") + "." + name)
            return [RModuleV(m)] if m is not None else []
        if isinstance(v, SClassV):
            b = self.class_members_stub(v).get(name)
            return self.unstub(self.infer_binding(b)) if b is not None else []
        if isinstance(v, InstanceV):
            if isinstance(v.cls, SClassV):
                sb = None
                if not v.cls.scope.module.is_stub:
                    ss = self.stub_scope(v.cls.scope)
                    if ss is not None:
                        sb = self.class_members(SClassV(ss)).get(name)
                if sb is not None and sb.kind == "assign" and \
                        isinstance(sb.data, dict) and sb.data.get("annotation") is not None:
                    vals = self.unstub(self.ann_values(sb.data["annotation"], sb.scope, None))
                    if vals:
                        return vals
                out = []
                for b in self.self_attrs(v.cls).get(name, []):
                    out += self.infer_binding(b)
                m = self.class_members(v.cls).get(name)
                if m is not None:
                    out += self.member_values(m)
                elif sb is not None and not out:
                    out += self.unstub(self.member_values(sb))
                return dedupe(out)
            if isinstance(v.cls, RObjV):
                ok, obj = safe_getattr(sample_of(v.cls.obj), name)
                return [wrap(obj)] if ok else []
            return []
        if isinstance(v, RObjV):
            ok, obj = safe_getattr(v.obj, name)
            return [wrap(obj)] if ok else []
        if isinstance(v, SFuncV):
            ok, obj = safe_getattr(_dummy_function, name)
            return [wrap(obj)] if ok else []
        return []

    def getattr_value(self, v, name):
        vals = self.getattr_values(v, name)
        return vals[0] if vals else None

    def attributes(self, v):
        """Return dict name -> callable producing (type, description)."""
        out = {}
        if isinstance(v, SModuleV):
            for b in v.mod.scope.get_bindings(self):
                if b.kind == "star" or b.name == PLACEHOLDER or b.name.startswith("_"):
                    continue
                out[b.name] = b
            if v.mod.is_package:
                for sub in list_submodules(v.mod.dir):
                    if not sub.startswith("_") and sub not in out:
                        out[sub] = ("submod", v.mod.dir, sub)
            sm = self.stub_module(v.mod)
            if sm is not None:
                for k, item in self.attributes(SModuleV(sm)).items():
                    out.setdefault(k, item)
            return out
        if isinstance(v, RModuleV):
            for n in safe_dir(v.obj):
                if not n.startswith("_"):
                    out[n] = ("rt", v.obj, n)
            return out
        if isinstance(v, SClassV):
            return dict(self.class_members_stub(v))
        if isinstance(v, InstanceV):
            if isinstance(v.cls, SClassV):
                out = dict(self.class_members(v.cls))
                for n, bs in self.self_attrs(v.cls).items():
                    if bs:
                        out[n] = bs[0]
                ss = self.stub_scope(v.cls.scope)
                if ss is not None:
                    for n, b in self.class_members(SClassV(ss)).items():
                        if n in out and isinstance(out[n], Binding) and \
                                out[n].kind not in ("function", "class") and \
                                b.kind == "assign":
                            out[n] = b
                        else:
                            out.setdefault(n, b)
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
        if isinstance(item, tuple) and item and item[0] in ("submod", "modname"):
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
        if k in ("stmt", "for", "with"):
            return "statement", "statement"
        try:
            v = self.infer_binding1(b)
        except Exception:
            v = None
        if v is None:
            return "statement", "statement"
        return describe_value(b.name, v)


def opt(v):
    return [v] if v is not None else []


def vkey(v):
    if isinstance(v, SModuleV):
        return ("m", v.mod.path)
    if isinstance(v, RModuleV):
        return ("rm", id(v.obj))
    if isinstance(v, (SClassV, SFuncV)):
        return (type(v).__name__, id(v.node))
    if isinstance(v, RObjV):
        return ("r", id(v.obj))
    if isinstance(v, InstanceV):
        return ("i", vkey(v.cls))
    return ("o", id(v))


def dedupe(vals):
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


def none_v():
    return InstanceV(RObjV(type(None)))


def is_none_v(v):
    return isinstance(v, InstanceV) and isinstance(v.cls, RObjV) and v.cls.obj is type(None)


def is_property(node):
    for dec in getattr(node, "decorator_list", []):
        n = dec.id if isinstance(dec, ast.Name) else \
            dec.attr if isinstance(dec, ast.Attribute) else None
        if n in ("property", "cached_property"):
            return True
    return False


BINOP_DUNDERS = {ast.Add: "__add__", ast.Sub: "__sub__", ast.Mult: "__mul__",
                 ast.Div: "__truediv__", ast.FloorDiv: "__floordiv__", ast.Mod: "__mod__",
                 ast.Pow: "__pow__", ast.MatMult: "__matmul__", ast.BitAnd: "__and__",
                 ast.BitOr: "__or__", ast.BitXor: "__xor__", ast.LShift: "__lshift__",
                 ast.RShift: "__rshift__"}

_NONE = type(None)
BUILTIN_FUNC_RETURNS = {
    "len": int, "repr": str, "input": str, "sorted": list, "isinstance": bool,
    "issubclass": bool, "hasattr": bool, "callable": bool, "id": int, "hash": int,
    "ord": int, "chr": str, "hex": str, "oct": str, "bin": str, "format": str,
    "ascii": str, "any": bool, "all": bool, "dir": list, "vars": dict,
    "globals": dict, "locals": dict, "print": _NONE, "setattr": _NONE, "delattr": _NONE,
}
_STR_RET = {}
for _n in ("capitalize casefold center expandtabs format format_map join ljust lower "
           "lstrip replace rjust rstrip strip swapcase title translate upper zfill "
           "removeprefix removesuffix").split():
    _STR_RET[_n] = "same"
for _n in "split rsplit splitlines".split():
    _STR_RET[_n] = list
for _n in "partition rpartition".split():
    _STR_RET[_n] = tuple
for _n in ("startswith endswith isalnum isalpha isascii isdecimal isdigit isidentifier "
           "islower isnumeric isprintable isspace istitle isupper").split():
    _STR_RET[_n] = bool
for _n in "count find index rfind rindex".split():
    _STR_RET[_n] = int
_STR_RET["encode"] = bytes
METHOD_RETURNS = {
    str: _STR_RET,
    list: {"copy": "same", "count": int, "index": int, "append": _NONE, "extend": _NONE,
           "insert": _NONE, "remove": _NONE, "reverse": _NONE, "sort": _NONE,
           "clear": _NONE},
    dict: {"copy": "same", "clear": _NONE, "update": _NONE},
    set: {"union": "same", "intersection": "same", "difference": "same",
          "symmetric_difference": "same", "copy": "same", "add": _NONE,
          "discard": _NONE, "remove": _NONE, "clear": _NONE, "update": _NONE,
          "issubset": bool, "issuperset": bool, "isdisjoint": bool},
}


def builtin_call_values(obj):
    name = getattr(obj, "__name__", None)
    owner = getattr(obj, "__self__", None)
    t = None
    if owner is builtins:
        t = BUILTIN_FUNC_RETURNS.get(name)
    elif type(owner) in METHOD_RETURNS:
        t = METHOD_RETURNS[type(owner)].get(name)
        if t == "same":
            t = type(owner)
    if t is None:
        return []
    return [InstanceV(RObjV(t))]


class _Found(Exception):
    def __init__(self, state):
        Exception.__init__(self)
        self.state = state


class Flow(object):
    """Reaching-definitions analysis of a single name within one scope."""

    def __init__(self, scope, cands, pos):
        self.scope = scope
        self.cands = cands
        self.name = cands[0].name
        self.pos = pos

    def result(self):
        try:
            params = [b for b in self.cands if b.kind == "param"]
            init = [(params[-1], ())] if params else []
            st = self.run(getattr(self.scope.node, "body", []), init, self.pos)
        except _Found as f:
            st = f.state
        if st is None:
            return None
        return sorted(st, key=lambda e: e[0].pos, reverse=True)

    def defs(self, start, end):
        return [b for b in self.cands if start <= b.pos <= end]

    def rng(self, n):
        return self.defs((n.lineno, n.col_offset), (n.end_lineno, n.end_col_offset))

    @staticmethod
    def define(st, bs):
        if st is None or not bs:
            return st
        return [(bs[-1], ())]

    @staticmethod
    def union(a, b):
        if a is None:
            return b
        if b is None:
            return a
        out = list(a)
        for e in b:
            if not any(e[0] is x[0] and e[1] == x[1] for x in out):
                out.append(e)
        return out

    def cancel(self, b, e, tc, fc):
        """Entries narrowed complementarily in both branches become unnarrowed."""
        def ends(c, cons):
            n = len(cons)
            return n and c[-n:] == tuple(cons)
        bb = set(id(x) for x, c in b if ends(c, tc))
        eb = set(id(x) for x, c in e if ends(c, fc))
        both = bb & eb
        if not both:
            return b, e
        b = [(x, c[:-len(tc)]) if id(x) in both and ends(c, tc) else (x, c) for x, c in b]
        e = [(x, c[:-len(fc)]) if id(x) in both and ends(c, fc) else (x, c) for x, c in e]
        return b, e

    @staticmethod
    def strip(st, cons):
        n = len(cons)
        if not n:
            return st
        cons = tuple(cons)
        return [(b, c[:-n]) if c[-n:] == cons else (b, c) for b, c in st]

    @staticmethod
    def narrow(st, cons):
        if st is None or not cons:
            return st
        return [(b, c + tuple(cons)) for b, c in st]

    def run(self, stmts, st, pos):
        for s in stmts:
            start = (s.lineno, s.col_offset)
            for d in getattr(s, "decorator_list", []) or []:
                start = min(start, (d.lineno, max(d.col_offset - 1, 0)))
            if pos is not None and pos < start:
                raise _Found(st)
            end = (s.end_lineno, s.end_col_offset)
            inside = pos is not None and pos <= end
            st = self.stmt(s, st, pos if inside else None)
        return st

    def stmt(self, s, st, pos):
        if isinstance(s, (ast.If, ast.While)):
            t = s.test
            if pos is not None and pos <= (t.end_lineno, t.end_col_offset):
                raise _Found(st)
            st = self.define(st, self.rng(t))
            tc, fc = self.conds(t)
            if isinstance(s, ast.If):
                b = self.run(s.body, self.narrow(st, tc), pos)
                e = self.run(s.orelse, self.narrow(st, fc), pos)
                if b is not None and e is not None:
                    b, e = self.cancel(b, e, tc, fc)
                return self.union(b, e)
            b0 = self.run(s.body, self.narrow(st, tc), None)
            entry = self.union(st, b0)
            b = self.run(s.body, self.narrow(entry, tc), pos)
            e = self.run(s.orelse, self.narrow(entry, fc), pos)
            return self.union(e, b)
        if isinstance(s, (ast.For, ast.AsyncFor)):
            it = s.iter
            if pos is not None and pos <= (it.end_lineno, it.end_col_offset):
                raise _Found(st)
            tdefs = self.rng(s.target)
            h = self.define(st, tdefs)
            b0 = self.run(s.body, h, None)
            entry = self.union(h, self.define(b0, tdefs))
            b = self.run(s.body, entry, pos)
            return self.run(s.orelse, self.union(st, b), pos)
        if isinstance(s, (ast.With, ast.AsyncWith)):
            last = s.items[-1]
            e = last.optional_vars or last.context_expr
            hend = (e.end_lineno, e.end_col_offset)
            if pos is not None and pos <= hend:
                raise _Found(st)
            st = self.define(st, self.defs((s.lineno, s.col_offset), hend))
            return self.run(s.body, st, pos)
        if isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
            b = self.run(s.body, st, pos)
            hstart = self.union(st, b)
            ends = []
            for h in s.handlers:
                hs = hstart
                if pos is not None and pos < (h.body[0].lineno, h.body[0].col_offset) \
                        and pos >= (h.lineno, h.col_offset):
                    raise _Found(hstart)
                if h.name:
                    hs = self.define(hs, [x for x in self.cands if x.stmt is h])
                ends.append(self.run(h.body, hs, pos))
            ends.append(self.run(s.orelse, b, pos))
            out = None
            for e in ends:
                out = self.union(out, e)
            if s.finalbody:
                res = self.run(s.finalbody, out if out is not None else hstart, pos)
                return res if out is not None else None
            return out
        if isinstance(s, FUNC_NODES + (ast.ClassDef,)):
            if pos is not None:
                raise _Found(st)
            return self.define(st, [b for b in self.cands if b.node is s])
        if isinstance(s, (ast.Return, ast.Raise)):
            if pos is not None:
                raise _Found(st)
            return None
        if isinstance(s, ast.Assert):
            if pos is not None:
                raise _Found(st)
            return self.narrow(st, self.conds(s.test)[0])
        if pos is not None:
            raise _Found(st)
        return self.define(st, self.rng(s))

    def conds(self, t):
        n = self.name
        if isinstance(t, ast.UnaryOp) and isinstance(t.op, ast.Not):
            a, b = self.conds(t.operand)
            return b, a
        if isinstance(t, ast.BoolOp):
            parts = [self.conds(v) for v in t.values]
            if isinstance(t.op, ast.And):
                return [c for p in parts for c in p[0]], []
            return [], [c for p in parts for c in p[1]]
        if isinstance(t, ast.Call) and isinstance(t.func, ast.Name) and \
                t.func.id == "isinstance" and len(t.args) == 2 and \
                isinstance(t.args[0], ast.Name) and t.args[0].id == n:
            return [("isinst", t.args[1], self.scope)], [("notinst", t.args[1], self.scope)]
        if isinstance(t, ast.Compare) and len(t.ops) == 1:
            left, right = t.left, t.comparators[0]
            if isinstance(right, ast.Name) and right.id == n:
                left, right = right, left
            if isinstance(left, ast.Name) and left.id == n and \
                    isinstance(right, ast.Constant) and right.value is None:
                op = t.ops[0]
                if isinstance(op, (ast.Is, ast.Eq)):
                    return [("none",)], [("notnone",)]
                if isinstance(op, (ast.IsNot, ast.NotEq)):
                    return [("notnone",)], [("none",)]
        if isinstance(t, ast.Name) and t.id == n:
            return [("notnone",)], []
        return [], []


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
    if setting("case_insensitive"):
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


def list_submodules(d):
    """Importable module/package names directly inside directory ``d``."""
    out = []
    try:
        entries = sorted(os.listdir(d))
    except OSError:
        return out
    for e in entries:
        full = os.path.join(d, e)
        name = None
        if e.endswith(".py") and os.path.isfile(full):
            name = e[:-3]
            if name == "__init__":
                continue
        elif os.path.isdir(full) and e.isidentifier() and e != "__pycache__":
            if os.path.isfile(os.path.join(full, "__init__.py")) or has_python(full):
                name = e
        if name and name.isidentifier() and name not in out:
            out.append(name)
    return out


def has_python(d, depth=0):
    if depth > 3:
        return False
    try:
        entries = os.listdir(d)
    except OSError:
        return False
    for e in entries:
        full = os.path.join(d, e)
        if e.endswith(".py") and os.path.isfile(full):
            return True
    for e in entries:
        full = os.path.join(d, e)
        if e.isidentifier() and e != "__pycache__" and os.path.isdir(full) \
                and has_python(full, depth + 1):
            return True
    return False


IMPORT_RE = re.compile(r"import\s+(.*)", re.S)
FROM_MOD_RE = re.compile(r"from\s+(\.*)\s*([\w.]*)", re.S)
FROM_KW_RE = re.compile(r"from\s+(\.*)\s*([\w.]*)\s+(\w*)", re.S)
FROM_IMPORT_RE = re.compile(r"from\s+(\.*)\s*([\w.]*)\s+import\s+(.*)", re.S)


def import_context(lines, line, col):
    """Return the text of the import statement up to the cursor, or None."""
    upto = "\n".join(lines[:line - 1] + [lines[line - 1][:col]])
    _, stack = lex(upto)
    start = stack[0][1] if stack else line
    while start > 1 and lines[start - 2].rstrip().endswith("\\"):
        start -= 1
        _, st2 = lex("\n".join(lines[:start - 1]))
        if st2:
            start = st2[0][1]
    seg = lines[start - 1:line - 1] + [lines[line - 1][:col]]
    txt = "\n".join(seg)
    txt = txt.split(";")[-1]
    txt = txt.replace("\\\n", " ").replace("(", " ").replace(")", " ")
    txt = re.sub(r"\s+", " ", txt).lstrip()
    if not (txt.startswith("import ") or txt.startswith("from ")):
        return None
    return txt


def import_completions(analyzer, mod, ctx):
    """Return (prefix, {name: item}) for an import context, or None."""
    an = analyzer

    def top_level():
        out = {}
        for r in an.search_roots():
            for n in list_submodules(r):
                out.setdefault(n, ("modname", n))
        for n in stdlib_top_names():
            out.setdefault(n, ("modname", n))
        return out

    def submods(mv):
        out = {}
        if isinstance(mv, SModuleV) and mv.mod.is_package:
            for n in list_submodules(mv.mod.dir):
                out[n] = ("modname", n)
        elif isinstance(mv, RModuleV):
            path = getattr(mv.obj, "__path__", None)
            if path:
                import pkgutil
                try:
                    for mi in pkgutil.iter_modules(list(path)):
                        if mi.name.isidentifier():
                            out[mi.name] = ("modname", mi.name)
                except Exception:
                    pass
            else:
                for n in safe_dir(mv.obj):
                    ok, v = safe_getattr(mv.obj, n)
                    if ok and isinstance(v, types.ModuleType) and \
                            getattr(v, "__name__", "") == mv.obj.__name__ + "." + n or \
                            (ok and isinstance(v, types.ModuleType) and n == "path"):
                        out[n] = ("modname", n)
        return out

    def module_names(mv, prefix):
        out = {}
        if mv is None:
            return out
        if isinstance(mv, SModuleV):
            bs = mv.mod.scope.get_bindings(an)
            allnames = None
            for b in reversed(bs):
                if b.name == "__all__" and b.kind == "assign" and \
                        isinstance(b.node, (ast.List, ast.Tuple)):
                    allnames = [e.value for e in b.node.elts
                                if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                    break
            byname = {}
            for b in bs:
                if b.kind != "star" and b.name != PLACEHOLDER:
                    byname[b.name] = b
            subs = submods(mv)
            if allnames is not None:
                for n in allnames:
                    out[n] = byname.get(n) or subs.get(n) or ("modname", n)
            else:
                for n, b in byname.items():
                    if not n.startswith("_"):
                        out[n] = b
                for n, it in subs.items():
                    if not n.startswith("_"):
                        out.setdefault(n, it)
            if prefix.startswith("_"):
                for n, b in byname.items():
                    out.setdefault(n, b)
                for n, it in subs.items():
                    out.setdefault(n, it)
            return out
        if isinstance(mv, RModuleV):
            ok, al = safe_getattr(mv.obj, "__all__")
            names = safe_dir(mv.obj)
            if ok and isinstance(al, (list, tuple)) and all(isinstance(x, str) for x in al):
                exported = list(al)
            else:
                exported = [n for n in names if not n.startswith("_")]
            for n in exported:
                out[n] = ("rt", mv.obj, n)
            subs = submods(mv)
            if not (ok and isinstance(al, (list, tuple))):
                for n, it in subs.items():
                    if not n.startswith("_"):
                        out.setdefault(n, it)
            if prefix.startswith("_"):
                for n in names:
                    out.setdefault(n, ("rt", mv.obj, n))
                for n, it in subs.items():
                    out.setdefault(n, it)
        return out

    def dotted(level, path):
        """Complete a (possibly relative) dotted module path."""
        parts = path.split(".")
        prefix = parts[-1]
        parent = parts[:-1]
        if not level and not parent:
            return prefix, top_level()
        if level:
            base = an.resolve_import(".".join(parent), level, mod)
        else:
            base = an.resolve_module(".".join(parent), mod)
        return prefix, submods(base)

    m = FROM_IMPORT_RE.fullmatch(ctx)
    if m:
        level, modname, rest = len(m.group(1)), m.group(2), m.group(3)
        piece = rest.split(",")[-1].strip()
        if not re.fullmatch(r"\w*", piece):
            return "", {}
        if modname.endswith(".") or (not modname and not level):
            return "", {}
        mv = an.resolve_import(modname, level, mod)
        return piece, module_names(mv, piece)
    m = FROM_KW_RE.fullmatch(ctx)
    if m:
        if not (m.group(1) or m.group(2)):
            return "", {}
        kw = m.group(3)
        return kw, ({"import": None} if "import".startswith(kw) else {})
    m = FROM_MOD_RE.fullmatch(ctx)
    if m:
        level, path = len(m.group(1)), m.group(2)
        return dotted(level, path)
    m = IMPORT_RE.fullmatch(ctx)
    if m:
        piece = m.group(1).split(",")[-1].strip()
        if not re.fullmatch(r"[\w.]*", piece) or ".." in piece or piece.startswith("."):
            return "", {}
        return dotted(0, piece)
    return None


def complete(path, text, line, col, fuzzy, project=None):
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
    main_dir = os.path.abspath(project) if project else os.path.dirname(os.path.abspath(path))
    analyzer = Analyzer(main_dir)
    mod = ModuleInfo(os.path.abspath(path), tree, text=text)
    analyzer.static_cache[os.path.abspath(path)] = mod
    analyzer.main_mod = mod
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

    ictx = import_context(lines, line, col)
    if ictx is not None:
        r = import_completions(analyzer, mod, ictx)
        if r is not None:
            _pfx, items = r
            if _pfx != prefix:
                return []
            for name, item in items.items():
                if matches(name, prefix, fuzzy):
                    add(name, item, kw=(name == "import" and item is None))
            results.sort(key=sort_key)
            return finish_completions(results)

    if attr_expr is not None:
        try:
            enode = ast.parse(attr_expr.strip(), mode="eval").body
        except SyntaxError:
            return []
        if isinstance(enode, ast.Constant) and isinstance(enode.value, (int, float, complex)) \
                and not isinstance(enode.value, bool) and attr_expr == attr_expr.strip():
            return []
        vals = analyzer.infer(enode, scope, pos)
        if not vals:
            ent = ns_lookup(attr_expr.strip())
            if ent is None:
                return []
            for name, item in ns_attributes(analyzer, ent).items():
                if matches(name, prefix, fuzzy):
                    if isinstance(item, str):
                        results.append({"name": name, "complete": name[len(prefix):],
                                        "type": item, "description": "%s (runtime)" % item})
                    else:
                        add(name, item)
            results.sort(key=sort_key)
            return finish_completions(results)
        attrs = {}
        for v in vals:
            for n, item in analyzer.attributes(v).items():
                attrs.setdefault(n, item)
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
        for n, ent in ns_items():
            if n in seen or n in KEYWORD_SET or hasattr(builtins, n):
                continue
            seen[n] = ent
            if matches(n, prefix, fuzzy):
                t = ns_type(ent)
                results.append({"name": n, "complete": n[len(prefix):], "type": t,
                                "description": "%s (runtime)" % t})

    results.sort(key=sort_key)
    return finish_completions(results)


def finish_completions(results):
    if setting("add_bracket"):
        for r in results:
            if r["type"] in ("function", "class"):
                r["complete"] += "("
    return results


# ---------------------------------------------------------------------------
# Navigation: infer / goto
# ---------------------------------------------------------------------------

class NotAName(SithError):
    pass


def collapse(txt):
    txt = re.sub(r"#[^\n]*", " ", txt)
    return re.sub(r"\s+", " ", txt).strip()


def segment(mod, start, end):
    """Source text between two (line, byte col) positions."""
    lines = mod.lines
    (l1, c1), (l2, c2) = start, end
    if not lines or not (1 <= l1 <= len(lines)) or not (1 <= l2 <= len(lines)):
        return None
    if l1 == l2:
        L = lines[l1 - 1]
        return L[char_col(L, c1):char_col(L, c2)]
    parts = [lines[l1 - 1][char_col(lines[l1 - 1], c1):]]
    parts.extend(lines[l1:l2 - 1])
    parts.append(lines[l2 - 1][:char_col(lines[l2 - 1], c2)])
    return "\n".join(parts)


def node_text(mod, node):
    txt = None
    try:
        txt = segment(mod, (node.lineno, node.col_offset),
                      (node.end_lineno, node.end_col_offset))
    except (AttributeError, TypeError):
        txt = None
    if not txt:
        try:
            txt = ast.unparse(node)
        except Exception:
            txt = ""
    return collapse(txt)


def header_text(mod, s):
    body = getattr(s, "body", None)
    if not body:
        return node_text(mod, s)
    txt = segment(mod, (s.lineno, s.col_offset), (body[0].lineno, body[0].col_offset))
    if txt is None:
        return node_text(mod, s)
    txt = collapse(txt)
    if txt.endswith(":"):
        txt = txt[:-1].rstrip()
    return txt


def safe_unparse(node):
    try:
        return ast.unparse(node)
    except Exception:
        return ""


def func_desc(node):
    if isinstance(node, ast.Lambda):
        return "lambda %s" % safe_unparse(node.args)
    return "def %s(%s)" % (node.name, safe_unparse(node.args))


def get_doc(node):
    try:
        return ast.get_docstring(node) or ""
    except Exception:
        return ""


def scope_chain(scope):
    names = []
    s = scope
    while s is not None and s.kind != "module":
        if s.kind in ("function", "class"):
            names.append(s.node.name)
        s = s.parent
    return list(reversed(names))


IMPORT_KINDS = ("import", "importfrom", "starname")


class Navigator(object):
    def __init__(self, analyzer, follow=False):
        self.an = analyzer
        self.follow = follow

    # -- module naming ------------------------------------------------------
    def mod_file(self, mod):
        if mod.is_package and os.path.isdir(mod.path):
            return mod.dir
        return mod.path

    def mod_path(self, mod):
        rel = os.path.relpath(self.mod_file(mod), self.an.main_dir)
        return rel.replace(os.sep, "/")

    def mod_dotted(self, mod):
        root = self.an.root_of(self.mod_file(mod)) or self.an.main_dir
        rel = os.path.relpath(self.mod_file(mod), root)
        if rel.startswith(".."):
            return mod.name
        parts = self.an.module_parts(mod) if not os.path.isdir(mod.path) else None
        if parts is None:
            if rel.endswith(".py"):
                rel = rel[:-3]
            parts = [p for p in rel.split(os.sep) if p and p != "."]
            if parts and parts[-1] == "__init__":
                parts = parts[:-1]
        return ".".join(parts) or mod.name

    def full(self, mod, chain):
        return ".".join([self.mod_dotted(mod)] + chain)

    # -- definitions from bindings ------------------------------------------
    def binding_def(self, b):
        mod = b.scope.module
        if b.alias_pos:
            line, col = b.alias_pos
        else:
            line, col = b.line, line_char_col(mod.lines, b.line, b.col)
        k = b.kind
        chain = scope_chain(b.owner or b.scope) + [b.name]
        full = self.full(mod, chain)
        doc = ""
        if k == "function":
            typ, desc, doc = "function", func_desc(b.node), get_doc(b.node)
        elif k == "class":
            typ, desc, doc = "class", "class %s" % b.name, get_doc(b.node)
        elif k in ("import", "importfrom", "starname"):
            typ = "module"
            desc = node_text(mod, b.stmt) if b.stmt is not None else "import %s" % b.name
            full = self.import_full_name(b) or full
        elif k == "param":
            typ = "param"
            desc = "param " + self.param_text(b)
        else:
            typ = "statement"
            desc = self.stmt_desc(b)
        return {"name": b.name, "type": typ, "full_name": full,
                "module_path": self.mod_path(mod), "line": line, "column": col,
                "description": desc, "docstring": doc}

    def import_full_name(self, b):
        if b.kind == "import":
            modname, has_as = b.data
            return modname if has_as else b.name
        if b.kind == "importfrom":
            modname, level, name = b.data
            if level:
                mv = self.an.resolve_import(modname, level, b.scope.module)
                if isinstance(mv, SModuleV):
                    return self.mod_dotted(mv.mod) + "." + name
                return None
            return (modname + "." + name) if modname else name
        if b.kind == "starname":
            mv, name = b.data
            if isinstance(mv, SModuleV):
                return self.mod_dotted(mv.mod) + "." + name
            if isinstance(mv, RModuleV):
                return mv.obj.__name__ + "." + name
        return None

    def param_text(self, b):
        d = b.data or {}
        a = b.node
        txt = b.name
        if d.get("star"):
            txt = d["star"] + txt
        ann = getattr(a, "annotation", None)
        if ann is not None:
            txt += ": " + safe_unparse(ann)
        if d.get("default") is not None:
            txt += "=" + safe_unparse(d["default"])
        return txt

    def stmt_desc(self, b):
        mod = b.scope.module
        s = b.stmt
        if s is None:
            return b.name
        if isinstance(s, ast.Assign):
            return node_text(mod, s.value)
        if isinstance(s, ast.AnnAssign):
            return node_text(mod, s.value) if s.value is not None else node_text(mod, s)
        if isinstance(s, getattr(ast, "NamedExpr", ())):
            return node_text(mod, s.value)
        if isinstance(s, (ast.For, ast.AsyncFor, ast.With, ast.AsyncWith, ast.While,
                          ast.If, ast.ExceptHandler, ast.Try) + FUNC_NODES + (ast.ClassDef,)):
            return header_text(mod, s)
        return node_text(mod, s)

    # -- definitions from values --------------------------------------------
    def value_def(self, v):
        if isinstance(v, SFuncV):
            node = v.node
            scope = v.scope
            if scope is None:
                return None
            mod = scope.module
            pos = def_name_pos(mod.lines, node) if not isinstance(node, ast.Lambda) else None
            line, col = pos or (node.lineno, line_char_col(mod.lines, node.lineno,
                                                           node.col_offset))
            name = getattr(node, "name", "<lambda>")
            chain = scope_chain(scope)
            if isinstance(node, ast.Lambda):
                chain = scope_chain(scope.parent) + [name]
            return {"name": name, "type": "function", "full_name": self.full(mod, chain),
                    "module_path": self.mod_path(mod), "line": line, "column": col,
                    "description": func_desc(node), "docstring": get_doc(node)
                    if not isinstance(node, ast.Lambda) else ""}
        if isinstance(v, SClassV):
            node = v.node
            mod = v.scope.module
            pos = def_name_pos(mod.lines, node)
            line, col = pos or (node.lineno, line_char_col(mod.lines, node.lineno,
                                                           node.col_offset))
            return {"name": node.name, "type": "class",
                    "full_name": self.full(mod, scope_chain(v.scope)),
                    "module_path": self.mod_path(mod), "line": line, "column": col,
                    "description": "class %s" % node.name, "docstring": get_doc(node)}
        if isinstance(v, InstanceV):
            if isinstance(v.cls, RObjV):
                return builtin_instance_def(v.cls.obj)
            d = self.value_def(v.cls)
            if d is None:
                return None
            d["type"] = "instance"
            d["description"] = "instance of %s" % d["name"]
            return d
        if isinstance(v, SModuleV):
            mod = v.mod
            dotted = self.mod_dotted(mod)
            return {"name": dotted.split(".")[-1], "type": "module", "full_name": dotted,
                    "module_path": self.mod_path(mod), "line": 1, "column": 0,
                    "description": "module %s" % dotted.split(".")[-1],
                    "docstring": get_doc(mod.tree) if mod.tree is not None else ""}
        if isinstance(v, RModuleV):
            n = getattr(v.obj, "__name__", "")
            return {"name": n.split(".")[-1], "type": "module", "full_name": n,
                    "module_path": "", "line": 0, "column": 0,
                    "description": "module %s" % n.split(".")[-1], "docstring": ""}
        if isinstance(v, RObjV):
            obj = v.obj
            if v.kind == "class":
                return runtime_def(obj, "class", "class %s" % obj.__name__)
            if v.kind == "function":
                name = getattr(obj, "__name__", "function")
                return runtime_def(obj, "function", "def %s%s" % (name, runtime_sig(obj)))
            return builtin_instance_def(type(obj))
        return None

    def values_defs(self, vals):
        return [d for d in (self.value_def(v) for v in vals) if d is not None]

    # -- goto helpers -----------------------------------------------------------
    def goto_item(self, item):
        if isinstance(item, Binding):
            if self.follow and item.kind in IMPORT_KINDS:
                r = self.follow_binding(item, set())
                return r if r else [self.binding_def(item)]
            if item.kind == "starname":
                mv, name = item.data
                if isinstance(mv, SModuleV):
                    bs = self.an.module_bindings(mv.mod, name)
                    if bs:
                        return [self.binding_def(b) for b in bs]
                return self.values_defs(self.an.getattr_values(mv, name))
            return [self.binding_def(item)]
        return self.values_defs([item])

    def follow_binding(self, b, seen):
        """Follow an import binding to its final definition(s).

        Returns None when the chain cannot be resolved to project source."""
        key = id(b)
        if key in seen or len(seen) > 100:
            return None
        seen = seen | {key}
        an = self.an
        mod = b.scope.module
        if b.kind == "import":
            modname, has_as = b.data
            if not has_as:
                modname = modname.split(".")[0]
            mv = an.resolve_module(modname, mod)
            if isinstance(mv, SModuleV):
                d = self.value_def(mv)
                return [d] if d else None
            return None
        if b.kind == "importfrom":
            modname, level, name = b.data
            mv = an.resolve_import(modname, level, mod)
        elif b.kind == "starname":
            mv, name = b.data
        else:
            return [self.binding_def(b)]
        if not isinstance(mv, SModuleV):
            return None
        bs = an.module_bindings_stub(mv.mod, name)
        if bs:
            out = []
            for x in bs:
                if x.kind in IMPORT_KINDS:
                    r = self.follow_binding(x, seen)
                    if r is None:
                        return None
                    out += r
                else:
                    out.append(self.binding_def(x))
            return out or None
        if mv.mod.is_package:
            p = an.find_local(mv.mod.dir, [name])
            if p:
                m = an.load_static(p)
                if m is not None:
                    d = self.value_def(SModuleV(m))
                    return [d] if d else None
        return None

    def attr_goto(self, bases, attr):
        out = []
        an = self.an
        for base in bases:
            if isinstance(base, SModuleV):
                bs = an.module_bindings_stub(base.mod, attr)
                if bs:
                    for b in bs:
                        out += self.goto_item(b)
                    continue
                out += self.values_defs(an.getattr_values(base, attr))
            elif isinstance(base, SClassV):
                m = an.class_members_stub(base).get(attr)
                if m is not None:
                    out += self.goto_item(m)
            elif isinstance(base, InstanceV) and isinstance(base.cls, SClassV):
                sa = an.self_attrs(base.cls).get(attr) or []
                if sa:
                    out += [self.binding_def(b) for b in sa]
                else:
                    m = an.class_members_stub(base.cls).get(attr)
                    if m is not None:
                        out += self.goto_item(m)
            else:
                out += self.values_defs(an.getattr_values(base, attr))
        return out


def runtime_sig(obj):
    try:
        sig = inspect.signature(obj)
        sig = sig.replace(return_annotation=inspect.Signature.empty)
        return str(sig)
    except (TypeError, ValueError):
        return "(...)"


def runtime_def(obj, typ, desc):
    name = getattr(obj, "__name__", type(obj).__name__)
    modname = getattr(obj, "__module__", None) or "builtins"
    qual = getattr(obj, "__qualname__", name)
    return {"name": name, "type": typ, "full_name": "%s.%s" % (modname, qual),
            "module_path": "", "line": 0, "column": 0, "description": desc,
            "docstring": ""}


def builtin_instance_def(cls):
    if cls is type(None):
        name, full = "None", "builtins.None"
    else:
        name = getattr(cls, "__name__", "object")
        full = "%s.%s" % (getattr(cls, "__module__", None) or "builtins",
                          getattr(cls, "__qualname__", name))
    return {"name": name, "type": "instance", "full_name": full, "module_path": "",
            "line": 0, "column": 0, "description": "instance of %s" % name,
            "docstring": ""}


def all_bindings(scope):
    for b in scope.bindings:
        yield b
    for c in scope.children:
        for b in all_bindings(c):
            yield b


def navigate(path, text, line, col, mode, project=None, follow=False, an=None):
    lines = text.split("\n")
    if line < 1 or line > len(lines):
        raise SithError("line %d out of range (file has %d lines)" % (line, len(lines)))
    L = lines[line - 1]
    if col < 0 or col > len(L):
        raise SithError("column %d out of range (line has %d characters)" % (col, len(L)))
    if col < len(L) and is_ident_char(L[col]):
        s = col
    elif col > 0 and is_ident_char(L[col - 1]):
        s = col - 1
    else:
        raise NotAName("cursor is not on a name")
    while s > 0 and is_ident_char(L[s - 1]):
        s -= 1
    e = s
    while e < len(L) and is_ident_char(L[e]):
        e += 1
    word = L[s:e]
    if word[0].isdigit() or (s > 0 and L[s - 1].isdigit()):
        raise NotAName("cursor is not on a name")
    upto = "\n".join(lines[:line - 1] + [L[:s]])
    state, _ = lex(upto)
    if state is not None:
        raise NotAName("cursor is not on a name")
    if keyword.iskeyword(word) and word not in ("None", "True", "False"):
        raise NotAName("cursor is on a keyword")

    abspath = os.path.abspath(path)
    main_dir = os.path.abspath(project) if project else os.path.dirname(abspath)
    if an is not None and abspath in an.static_cache:
        mod = an.static_cache[abspath]
        tree = mod.tree
    else:
        tree = repair_parse(lines)
        if tree is None:
            tree = ast.Module(body=[], type_ignores=[])
        if an is None:
            an = Analyzer(main_dir)
        mod = ModuleInfo(abspath, tree, text=text)
        an.static_cache[abspath] = mod
        an.main_mod = mod
    nav = Navigator(an, follow=follow and mode == "goto")
    bs, be = byte_col(L, s), byte_col(L, e)
    pos = (line, bs)
    scope = find_scope(mod.scope, pos)
    goto = mode == "goto"

    def binding_result(b):
        if goto:
            return nav.goto_item(b)
        return nav.values_defs(an.infer_binding(b))

    def find_binding(pred):
        for b in all_bindings(mod.scope):
            if b.name == word and pred(b):
                return b
        return None

    def name_lookup():
        items = an.lookup_all(word, scope, pos)
        if goto:
            out = []
            for item, _c in items:
                out += nav.goto_item(item)
            return out
        return nav.values_defs(an.infer(ast.Name(id=word, ctx=ast.Load()), scope, pos))

    def compute():
        parent = getattr(mod, "parent_map", None)
        if parent is None:
            parent = {}
            for node in ast.walk(tree):
                for child in ast.iter_child_nodes(node):
                    parent[child] = node
            mod.parent_map = parent
        # import statements
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            if not (node.lineno <= line <= (node.end_lineno or node.lineno)):
                continue
            info = mod.import_info.get(id(node))
            if not info:
                continue
            for i, t in enumerate(info["module"]):
                if (t[1], t[2]) == (line, s):
                    modname = ".".join(x[0] for x in info["module"][:i + 1])
                    mv = an.resolve_import(modname, info["level"], mod)
                    return nav.values_defs(opt(mv))
            groups = info["groups"]
            for gi, g in enumerate(groups):
                bound = g["as"] or (g["parts"][0] if g["parts"] else None)
                b = None
                if bound is not None:
                    b = find_binding(lambda x: x.stmt is node and x.alias_pos ==
                                     (bound[1], bound[2]))
                if g["as"] is not None and (g["as"][1], g["as"][2]) == (line, s):
                    return binding_result(b) if b else []
                for pi, t in enumerate(g["parts"]):
                    if (t[1], t[2]) != (line, s):
                        continue
                    if isinstance(node, ast.ImportFrom):
                        if g["as"] is None and b is not None:
                            return binding_result(b)
                        if gi < len(node.names):
                            src_mv = an.resolve_import(node.module or "", node.level or 0, mod)
                            vals = an.getattr_values(src_mv, node.names[gi].name) \
                                if src_mv is not None else []
                            if goto and isinstance(src_mv, SModuleV):
                                bs_ = an.module_bindings_stub(src_mv.mod,
                                                              node.names[gi].name)
                                if bs_:
                                    out_ = []
                                    for x in bs_:
                                        out_ += nav.goto_item(x)
                                    return out_
                            return nav.values_defs(vals)
                        return []
                    if pi == 0 and g["as"] is None and b is not None:
                        return binding_result(b)
                    modname = ".".join(x[0] for x in g["parts"][:pi + 1])
                    return nav.values_defs(opt(an.resolve_module(modname, mod)))
        for node in ast.walk(tree):
            if isinstance(node, FUNC_NODES + (ast.ClassDef,)) and node.name == word and \
                    def_name_pos(lines, node) == (line, s):
                b = find_binding(lambda x: x.node is node)
                if b is not None:
                    return binding_result(b)
            if isinstance(node, ast.ExceptHandler) and node.name == word and \
                    except_name_pos(lines, node) == (line, s):
                b = find_binding(lambda x: x.stmt is node and x.kind == "except")
                if b is not None:
                    return binding_result(b)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == word and \
                    (node.lineno, node.col_offset) == (line, bs):
                if isinstance(node.ctx, (ast.Store, ast.Del)):
                    b = find_binding(lambda x: x.pos == (line, bs) and
                                     x.kind not in ("import", "importfrom"))
                    if b is not None:
                        return binding_result(b)
                if word in ("None", "True", "False"):
                    break
                return name_lookup()
            if isinstance(node, ast.arg) and node.arg == word and \
                    (node.lineno, node.col_offset) == (line, bs):
                b = find_binding(lambda x: x.node is node)
                if b is not None:
                    return binding_result(b)
                return []
            if isinstance(node, ast.Attribute) and node.attr == word and \
                    node.end_lineno == line and node.end_col_offset == be:
                bases = an.infer(node.value, scope, pos)
                if isinstance(node.ctx, ast.Store):
                    for base in bases:
                        if isinstance(base, InstanceV) and isinstance(base.cls, SClassV):
                            for b in an.self_attrs(base.cls).get(word, []):
                                if b.pos == (line, bs) and b.scope.module is mod:
                                    return binding_result(b)
                if goto:
                    return nav.attr_goto(bases, word)
                out = []
                for base in bases:
                    out += an.getattr_values(base, word)
                return nav.values_defs(dedupe(out))
            if isinstance(node, ast.keyword) and node.arg == word and \
                    getattr(node, "lineno", None) == line and node.col_offset == bs:
                call = parent.get(node)
                if not isinstance(call, ast.Call):
                    return []
                out = []
                for f in an.infer(call.func, scope, pos):
                    fnode = None
                    owner = None
                    if isinstance(f, SFuncV):
                        fnode = f.node
                    elif isinstance(f, SClassV):
                        m = an.class_members(f).get("__init__")
                        if m is not None and m.kind == "function":
                            fnode = m.node
                        else:
                            owner = f
                    if fnode is not None:
                        fs = an.scope_of(fnode, f.scope.module if isinstance(f, SFuncV)
                                         else m.scope.module)
                        if fs is not None:
                            for b in fs.bindings:
                                if b.kind == "param" and b.name == word:
                                    out += binding_result(b)
                    elif owner is not None:
                        m = an.class_members(owner).get(word)
                        if m is not None:
                            out += binding_result(m)
                return out
            if isinstance(node, (ast.Global, ast.Nonlocal)) and word in node.names and \
                    node.lineno <= line <= node.end_lineno:
                items = an.lookup_all(word, mod.scope, None) if isinstance(node, ast.Global) \
                    else an.lookup_all(word, scope.parent or scope, None)
                if goto:
                    out = []
                    for item, _c in items:
                        out += nav.goto_item(item)
                    return out
                out = []
                for item, _c in items:
                    out += an.infer_binding(item) if isinstance(item, Binding) else [item]
                return nav.values_defs(dedupe(out))
        if word in ("None", "True", "False"):
            if goto:
                return []
            return [builtin_instance_def(type({"None": None, "True": True,
                                               "False": False}[word]))]
        return name_lookup()

    defs = compute() or []
    if not defs and CONFIG["namespaces"]:
        defs = ns_navigate(L, s, word)
    out = []
    seen = set()
    for d in defs:
        k = json.dumps(d, sort_keys=True)
        if k not in seen:
            seen.add(k)
            out.append(d)
    out.sort(key=lambda d: (d["module_path"], d["line"], d["column"]))
    return out


# ---------------------------------------------------------------------------
# Shared helpers for the project-level commands
# ---------------------------------------------------------------------------

SKIP_DIRS = {"__pycache__", "node_modules", "site-packages", "venv", "env", "stubs"}


def project_files(main_dir):
    out = []
    for root, dirs, files in os.walk(main_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS)
        for f in sorted(files):
            if f.endswith(".py"):
                out.append(os.path.abspath(os.path.join(root, f)))
    out.sort(key=lambda p: os.path.relpath(p, main_dir).replace(os.sep, "/"))
    return out


def read_text(path):
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    text = data.decode("utf-8", errors="replace")
    if text.startswith("\ufeff"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


def load_module(an, path, text=None):
    path = os.path.abspath(path)
    if path in an.static_cache:
        return an.static_cache[path]
    if text is None:
        return an.load_static(path)
    mod = ModuleInfo(path, parse_source(text), text=text)
    an.static_cache[path] = mod
    return mod


def check_pos(lines, line, col):
    if line < 1 or line > len(lines):
        raise SithError("line %d out of range (file has %d lines)" % (line, len(lines)))
    L = lines[line - 1]
    if col < 0 or col > len(L):
        raise SithError("column %d out of range (line has %d characters)" % (col, len(L)))


def binding_char_pos(b):
    mod = b.scope.module
    if b.alias_pos:
        return b.alias_pos
    return (b.line, line_char_col(mod.lines, b.line, b.col))


# ---------------------------------------------------------------------------
# signatures
# ---------------------------------------------------------------------------

def scan_open(src):
    """Return (state, [(char, index)]) of unclosed brackets at end of src."""
    i = 0
    n = len(src)
    stack = []
    while i < n:
        c = src[i]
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
                j = i + 3
                while True:
                    if j >= n:
                        return "string", stack
                    if src[j] == "\\":
                        j += 2
                        continue
                    if src.startswith(c * 3, j):
                        j += 3
                        break
                    j += 1
            else:
                j = i + 1
                while True:
                    if j >= n:
                        return "string", stack
                    if src[j] == "\\":
                        j += 2
                        continue
                    if src[j] == "\n" or src[j] == c:
                        j += 1
                        break
                    j += 1
            i = j
            continue
        if c in OPENERS:
            stack.append((c, i))
        elif c in CLOSERS:
            if stack and stack[-1][0] == CLOSERS[c]:
                stack.pop()
        i += 1
    return None, stack


def split_args(s):
    parts = []
    depth = 0
    cur = 0
    i = 0
    n = len(s)
    while i < n:
        c = s[i]
        if c == "#":
            j = s.find("\n", i)
            i = n if j == -1 else j
            continue
        if c in "\"'":
            if s.startswith(c * 3, i):
                j = s.find(c * 3, i + 3)
                i = n if j == -1 else j + 3
                continue
            j = i + 1
            while j < n and s[j] != c and s[j] != "\n":
                if s[j] == "\\":
                    j += 1
                j += 1
            i = j + 1
            continue
        if c in OPENERS:
            depth += 1
        elif c in CLOSERS:
            depth -= 1
        elif c == "," and depth == 0:
            parts.append(s[cur:i])
            cur = i + 1
        i += 1
    parts.append(s[cur:])
    return parts


KWARG_RE = re.compile(r"([^\W\d]\w*)\s*=(?!=)")


def classify_arg(t):
    t = re.sub(r"#[^\n]*", "", t).strip()
    if t.startswith("**"):
        return "dstar", None
    if t.startswith("*"):
        return "star", None
    m = KWARG_RE.match(t)
    if m and not keyword.iskeyword(m.group(1)):
        return "kw", m.group(1)
    return "pos", None


def call_context(text, offset):
    upto = text[:offset]
    state, stack = scan_open(upto)
    if state == "comment":
        return None
    for ch, idx in reversed(stack):
        if ch != "(":
            continue
        prev = upto[:idx].rstrip(" \t")
        if not prev or not (is_ident_char(prev[-1]) or prev[-1] in ")]"):
            continue
        start = scan_expr_back(prev, len(prev))
        if start is None:
            continue
        callee = prev[start:]
        if not callee or callee[0].isdigit():
            continue
        if keyword.iskeyword(callee) or (re.fullmatch(r"\w+", callee) and
                                         callee in KEYWORD_SET):
            continue
        before = prev[:start].rstrip()
        if re.search(r"(^|[^\w])(def|class)$", before):
            return None
        return callee, upto[idx + 1:], idx
    return None


def fn_params(fnode):
    """List of param records for a FunctionDef/Lambda node."""
    a = fnode.args
    out = []
    posonly = list(getattr(a, "posonlyargs", []))
    posargs = posonly + list(a.args)
    defaults = [None] * (len(posargs) - len(a.defaults)) + list(a.defaults)
    for i, (p, d) in enumerate(zip(posargs, defaults)):
        out.append({"name": p.arg, "kind": "posonly" if i < len(posonly) else "pos",
                    "ann": p.annotation, "default": d})
    if a.vararg is not None:
        out.append({"name": a.vararg.arg, "kind": "var", "ann": a.vararg.annotation,
                    "default": None})
    for p, d in zip(a.kwonlyargs, a.kw_defaults):
        out.append({"name": p.arg, "kind": "kwonly", "ann": p.annotation, "default": d})
    if a.kwarg is not None:
        out.append({"name": a.kwarg.arg, "kind": "varkw", "ann": a.kwarg.annotation,
                    "default": None})
    return out


def render_param(p):
    if p["name"] == "...":
        return "..."
    txt = {"var": "*", "varkw": "**"}.get(p["kind"], "") + p["name"]
    ann = p.get("ann_text")
    if ann is None and p.get("ann") is not None:
        ann = safe_unparse(p["ann"])
    if ann:
        txt += ": " + ann
    d = p.get("default_text")
    if d is None and p.get("default") is not None:
        d = safe_unparse(p["default"])
    if d is not None:
        txt += "=" + d
    return txt


def is_overload(node):
    for dec in getattr(node, "decorator_list", []):
        n = dec.id if isinstance(dec, ast.Name) else \
            dec.attr if isinstance(dec, ast.Attribute) else None
        if n == "overload":
            return True
    return False


def compute_index(params, args):
    if not args:
        args = [""]
    done = [classify_arg(t) for t in args[:-1]]
    cur = classify_arg(args[-1])
    var = [i for i, p in enumerate(params) if p["kind"] == "var"]
    varkw = [i for i, p in enumerate(params) if p["kind"] == "varkw"]
    if cur[0] == "kw":
        for i, p in enumerate(params):
            if p["name"] == cur[1] and p["kind"] in ("pos", "kwonly"):
                return i
        return varkw[0] if varkw else None
    if cur[0] == "dstar":
        return varkw[0] if varkw else None
    if any(k == "star" for k, _ in done):
        return None
    npos = sum(1 for k, _ in done if k == "pos")
    pos_params = [i for i, p in enumerate(params) if p["kind"] in ("posonly", "pos")]
    if npos < len(pos_params):
        return pos_params[npos]
    return var[0] if var else None


def merge_stub_params(params, stub_params):
    by_name = {p["name"]: p for p in stub_params}
    for p in params:
        sp = by_name.get(p["name"])
        if sp is not None and sp.get("ann") is not None:
            p["ann"] = sp["ann"]
    return params


def doc_signatures(obj, name):
    """Signatures parsed from the leading lines of a builtin's docstring."""
    doc = getattr(obj, "__doc__", None)
    if not isinstance(doc, str):
        return []
    out = []
    for ln in doc.strip().split("\n"):
        m = re.match(r"\s*%s\((.*?)\)\s*(?:->.*)?$" % re.escape(name), ln)
        if not m:
            if out and not ln.strip():
                break
            continue
        params = []
        inner = m.group(1).strip()
        for t in (split_args(inner) if inner else []):
            t = t.strip().strip("[]").strip()
            if not t or t in ("/",):
                continue
            if t.startswith("**"):
                params.append({"name": t[2:], "kind": "varkw", "ann": None, "default": None})
            elif t.startswith("*") or t == "...":
                if t == "*":
                    continue
                params.append({"name": t if t == "..." else t.lstrip("*"), "kind": "var",
                               "ann": None,
                               "default": None})
            else:
                rec = {"name": t, "kind": "pos", "ann": None, "default": None}
                if "=" in t:
                    n, d = t.split("=", 1)
                    rec["name"] = n.strip()
                    rec["default_text"] = d.strip()
                params.append(rec)
        out.append({"name": name, "params": params, "ret": None, "doc": doc.strip(),
                    "key": ("", 0)})
    return out


def runtime_signature(obj, name=None):
    try:
        sig = inspect.signature(obj)
    except (TypeError, ValueError):
        return None
    params = []
    kinds = {inspect.Parameter.POSITIONAL_ONLY: "posonly",
             inspect.Parameter.POSITIONAL_OR_KEYWORD: "pos",
             inspect.Parameter.VAR_POSITIONAL: "var",
             inspect.Parameter.KEYWORD_ONLY: "kwonly",
             inspect.Parameter.VAR_KEYWORD: "varkw"}
    for p in sig.parameters.values():
        rec = {"name": p.name, "kind": kinds[p.kind], "ann": None, "default": None}
        if p.annotation is not inspect.Parameter.empty:
            rec["ann_text"] = inspect.formatannotation(p.annotation)
        if p.default is not inspect.Parameter.empty:
            rec["default_text"] = repr(p.default)
        params.append(rec)
    ret = None
    if sig.return_annotation is not inspect.Signature.empty:
        ret = inspect.formatannotation(sig.return_annotation)
    name = name or getattr(obj, "__name__", "function")
    try:
        doc = inspect.getdoc(obj) or ""
    except Exception:
        doc = ""
    return {"name": name, "params": params, "ret": ret, "doc": doc, "key": ("", 0)}


def signatures(path, text, line, col, project=None):
    lines = text.split("\n")
    check_pos(lines, line, col)
    offset = sum(len(l) + 1 for l in lines[:line - 1]) + col
    ctx = call_context(text, offset)
    if ctx is None:
        return []
    callee, argtext, _idx = ctx
    try:
        enode = ast.parse("(" + callee + ")", mode="eval").body
    except SyntaxError:
        return []
    abspath = os.path.abspath(path)
    main_dir = os.path.abspath(project) if project else os.path.dirname(abspath)
    tree = build_tree(lines, line, col, col)
    an = Analyzer(main_dir)
    mod = ModuleInfo(abspath, tree, text=text)
    an.static_cache[abspath] = mod
    an.main_mod = mod
    nav = Navigator(an)
    pos = (line, byte_col(lines[line - 1], col))
    scope = find_scope(mod.scope, pos)
    vals = an.infer(enode, scope, pos)
    sigs = []

    def func_entries(fnode, fscope):
        """[(node, stub_node_or_None, module)] for a static function."""
        parent = fscope.parent if fscope is not None else None
        if parent is not None:
            sib = [b.node for b in parent.bindings
                   if b.kind == "function" and b.name == fnode.name]
            ovs = [n for n in sib if is_overload(n)]
        else:
            ovs = []
        ss = an.stub_scope(fscope) if fscope is not None else None
        if ss is not None and ss.parent is not None:
            ssib = [b.node for b in ss.parent.bindings
                    if b.kind == "function" and b.name == fnode.name]
            sovs = [n for n in ssib if is_overload(n)]
            if sovs:
                return [(n, None, ss.module) for n in sovs]
        if ovs:
            return [(n, None, fscope.module) for n in ovs]
        return [(fnode, ss.node if ss is not None else None, fscope.module)]

    def static_sig(fnode, fscope, name=None, drop_self=None, doc=None):
        out = []
        if fscope is None:
            return out
        parent = fscope.parent
        if drop_self is None:
            drop_self = parent is not None and parent.kind == "class" and \
                an.method_kind(fnode) != "static"
        for node, stub, m in func_entries(fnode, fscope):
            params = fn_params(node)
            if stub is not None:
                params = merge_stub_params(params, fn_params(stub))
            if drop_self and params and params[0]["kind"] in ("posonly", "pos"):
                params = params[1:]
            ret = None
            rnode = getattr(stub, "returns", None) if stub is not None else None
            if rnode is None:
                rnode = getattr(node, "returns", None)
            if rnode is not None:
                ret = safe_unparse(rnode)
            d = doc if doc is not None else get_doc(node)
            if not d and stub is not None:
                d = get_doc(stub)
            out.append({"name": name or node.name, "params": params, "ret": ret,
                        "doc": d, "key": (nav.mod_path(m), node.lineno)})
        return out

    def class_sig(cv):
        members = an.class_members_stub(cv)
        init = members.get("__init__")
        cdoc = get_doc(cv.node)
        if init is not None and init.kind == "function":
            fs = an.scope_of(init.node, init.scope.module)
            res = static_sig(init.node, fs, name=cv.name, drop_self=True,
                             doc=cdoc or get_doc(init.node))
            for r in res:
                r["ret"] = None
                r["key"] = (nav.mod_path(cv.scope.module), cv.node.lineno)
            return res
        params = []
        if any((isinstance(d, ast.Name) and d.id == "dataclass") or
               (isinstance(d, ast.Attribute) and d.attr == "dataclass") or
               (isinstance(d, ast.Call) and getattr(d.func, "id", getattr(d.func, "attr", None))
                == "dataclass") for d in cv.node.decorator_list):
            for s in cv.node.body:
                if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name) and \
                        "ClassVar" not in safe_unparse(s.annotation):
                    params.append({"name": s.target.id, "kind": "pos", "ann": s.annotation,
                                   "default": s.value})
        return [{"name": cv.name, "params": params, "ret": None, "doc": cdoc,
                 "key": (nav.mod_path(cv.scope.module), cv.node.lineno)}]

    for v in vals:
        if isinstance(v, SFuncV):
            if isinstance(v.node, ast.Lambda):
                params = fn_params(v.node)
                sigs.append({"name": "<lambda>", "params": params, "ret": None, "doc": "",
                             "key": (nav.mod_path(v.scope.module) if v.scope else "",
                                     v.node.lineno)})
            else:
                sigs += static_sig(v.node, v.scope)
        elif isinstance(v, SClassV):
            sigs += class_sig(v)
        elif isinstance(v, InstanceV) and isinstance(v.cls, SClassV):
            m = an.class_members_stub(v.cls).get("__call__")
            if m is not None and m.kind == "function":
                sigs += static_sig(m.node, an.scope_of(m.node, m.scope.module))
        elif isinstance(v, RObjV) and v.kind in ("function", "class"):
            r = runtime_signature(v.obj)
            if r is not None:
                sigs.append(r)
            else:
                sigs += doc_signatures(v.obj, getattr(v.obj, "__name__", ""))
    args = split_args(argtext)
    rest_args = split_args(text[offset:])
    tail = rest_args[0]
    _st, _stk = scan_open(tail)
    if _stk:
        tail = tail[:_stk[0][1]]
    # cut the tail at the closing paren of the call
    depth = 0
    for i, ch in enumerate(tail):
        if ch in OPENERS:
            depth += 1
        elif ch in CLOSERS:
            depth -= 1
            if depth < 0:
                tail = tail[:i]
                break
    if tail.strip().startswith("=") or (tail and is_ident_char(tail[0])):
        args[-1] = args[-1] + tail
    out = []
    seen = set()
    for s in sorted(sigs, key=lambda s: s["key"]):
        ptexts = [render_param(p) for p in s["params"]]
        desc = "def %s(%s)" % (s["name"], ", ".join(ptexts))
        if s["ret"]:
            desc += " -> " + s["ret"]
        item = {"name": s["name"], "params": ptexts,
                "index": compute_index(s["params"], args),
                "description": desc, "docstring": s["doc"] or ""}
        k = json.dumps(item, sort_keys=True) + repr(s["key"])
        if k in seen:
            continue
        seen.add(k)
        out.append(item)
    return out


# ---------------------------------------------------------------------------
# references
# ---------------------------------------------------------------------------

def name_tokens(text, word):
    out = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.NAME and tok.string == word:
                out.append(tok.start)
        return out
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    out = []
    pat = re.compile(r"(?<![\w])%s(?![\w])" % re.escape(word))
    lines = text.split("\n")
    for i, L in enumerate(lines):
        for m in pat.finditer(L):
            upto = "\n".join(lines[:i] + [L[:m.start()]])
            if lex(upto)[0] is None:
                out.append((i + 1, m.start()))
    return out


def definition_positions(mod):
    if getattr(mod, "def_positions", None) is not None:
        return mod.def_positions
    pos = set()
    for b in all_bindings(mod.scope):
        if b.kind == "star" or b.name == PLACEHOLDER:
            continue
        pos.add(binding_char_pos(b))
    for node in ast.walk(mod.tree):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
            ln = node.end_lineno
            c = line_char_col(mod.lines, ln, node.end_col_offset) - len(node.attr)
            pos.add((ln, c))
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            pos.add((node.lineno, line_char_col(mod.lines, node.lineno, node.col_offset)))
    mod.def_positions = pos
    return pos


def cursor_word(lines, line, col):
    L = lines[line - 1]
    if col < len(L) and is_ident_char(L[col]):
        s = col
    elif col > 0 and is_ident_char(L[col - 1]):
        s = col - 1
    else:
        raise NotAName("cursor is not on a name")
    while s > 0 and is_ident_char(L[s - 1]):
        s -= 1
    e = s
    while e < len(L) and is_ident_char(L[e]):
        e += 1
    return L[s:e], s


def references(path, text, line, col, scope_mode="file", project=None):
    lines = text.split("\n")
    check_pos(lines, line, col)
    abspath = os.path.abspath(path)
    main_dir = os.path.abspath(project) if project else os.path.dirname(abspath)
    an = Analyzer(main_dir)
    nav = Navigator(an)
    word, _s = cursor_word(lines, line, col)
    targets = navigate(path, text, line, col, "goto", project, follow=True, an=an)
    keys = set(d["full_name"] for d in targets)
    if scope_mode == "project":
        files = project_files(main_dir)
        if abspath not in files:
            files.append(abspath)
    else:
        files = [abspath]
    results = {}
    for f in files:
        ftext = text if f == abspath else read_text(f)
        if ftext is None or word not in ftext:
            continue
        mod = load_module(an, f, ftext)
        if mod is None:
            continue
        defpos = definition_positions(mod)
        mpath = nav.mod_path(mod)
        for (ln, c) in name_tokens(ftext, word):
            try:
                ds = navigate(f, ftext, ln, c, "goto", project or main_dir, follow=True, an=an)
            except SithError:
                continue
            except RecursionError:
                continue
            if keys:
                if not any(d["full_name"] in keys for d in ds):
                    continue
            elif ds or f != abspath:
                continue
            results[(mpath, ln, c)] = {"module_path": mpath, "line": ln, "column": c,
                                       "is_definition": (ln, c) in defpos}
        an.main_mod = None
    for d in targets:
        if not d["module_path"] or d["line"] <= 0:
            continue
        k = (d["module_path"], d["line"], d["column"])
        dp = os.path.abspath(os.path.join(main_dir, d["module_path"]))
        in_scope = dp in files or (scope_mode == "project" and dp.endswith(".pyi")
                                   and an.in_project(dp))
        if in_scope and k not in results and d["name"] == word:
            results[k] = {"module_path": d["module_path"], "line": d["line"],
                          "column": d["column"], "is_definition": True}
    return [results[k] for k in sorted(results)]


# ---------------------------------------------------------------------------
# search / names
# ---------------------------------------------------------------------------

def searchable_bindings(scope):
    for b in scope.bindings:
        if b.name == PLACEHOLDER or b.kind == "star":
            continue
        if b.kind in ("function", "class"):
            yield b
        elif b.kind in ("assign", "stmt") and isinstance(
                b.stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            yield b
    for c in scope.children:
        if c.kind == "class":
            for b in searchable_bindings(c):
                yield b


def search(query, project=None):
    main_dir = os.path.abspath(project) if project else os.getcwd()
    an = Analyzer(main_dir)
    nav = Navigator(an)
    q = query.lower()
    out = []
    for f in project_files(main_dir):
        mod = an.load_static(f)
        if mod is None:
            continue
        for b in searchable_bindings(mod.scope):
            n = b.name.lower()
            if q not in n:
                continue
            group = 0 if n == q else 1 if n.startswith(q) else 2
            d = nav.binding_def(b)
            d.pop("docstring", None)
            out.append((group, d["module_path"], d["line"], d["column"], d))
    out.sort(key=lambda t: t[:4])
    return [t[4] for t in out]


def names(path, text, all_scopes=False, project=None):
    abspath = os.path.abspath(path)
    main_dir = os.path.abspath(project) if project else os.path.dirname(abspath)
    an = Analyzer(main_dir)
    mod = load_module(an, abspath, text)
    an.main_mod = mod
    nav = Navigator(an)
    bs = all_bindings(mod.scope) if all_scopes else mod.scope.bindings
    out = []
    seen = set()
    for b in bs:
        if b.name == PLACEHOLDER or b.kind == "star":
            continue
        d = nav.binding_def(b)
        d["is_definition"] = True
        k = (d["line"], d["column"], d["name"])
        if k in seen:
            continue
        seen.add(k)
        out.append(d)
    out.sort(key=lambda d: (d["line"], d["column"]))
    return out


# ---------------------------------------------------------------------------
# Refactoring
# ---------------------------------------------------------------------------

import copy
import difflib


def valid_identifier(name):
    return bool(name) and name.isidentifier() and not keyword.iskeyword(name)


def check_identifier(name):
    if name is None:
        raise SithError("missing new name")
    if not valid_identifier(name):
        raise SithError("invalid identifier: %r" % name)


def line_offsets(text):
    offs = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            offs.append(i + 1)
    return offs


def pos_to_offset(text, offs, line, col):
    """(1-based line, 0-based char col) -> absolute offset."""
    if line < 1 or line > len(offs):
        raise SithError("line %d out of range" % line)
    start = offs[line - 1]
    end = offs[line] - 1 if line < len(offs) else len(text)
    if col < 0 or col > end - start:
        raise SithError("column %d out of range" % col)
    return start + col


def node_offsets(text, offs, lines, node):
    s = offs[node.lineno - 1] + char_col(lines[node.lineno - 1], node.col_offset)
    e = offs[node.end_lineno - 1] + char_col(lines[node.end_lineno - 1], node.end_col_offset)
    return s, e


def apply_edits(text, edits):
    """edits: list of (start, end, replacement) on absolute offsets."""
    edits = sorted(edits, key=lambda t: (t[0], t[1]))
    out = []
    last = 0
    for s, e, rep in edits:
        if s < last:
            raise SithError("overlapping edits")
        out.append(text[last:s])
        out.append(rep)
        last = e
    out.append(text[last:])
    return "".join(out)


def strict_parse(text):
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError) as e:
        raise SithError("file has syntax errors: %s" % getattr(e, "msg", e))


def parent_map(tree):
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    return parents


def rel_path(main_dir, p):
    return os.path.relpath(os.path.abspath(p), main_dir).replace(os.sep, "/")


def make_diff(changes, renames):
    """changes: list of (old_rel, new_rel, old_text, new_text)."""
    out = []
    for a, b in renames:
        out.append("rename from %s\nrename to %s\n" % (a, b))
    for old_rel, new_rel, old, new in changes:
        ol = old.splitlines(True)
        nl = new.splitlines(True)
        if ol and not ol[-1].endswith("\n"):
            ol[-1] += "\n"
        if nl and not nl[-1].endswith("\n"):
            nl[-1] += "\n"
        out.append("".join(difflib.unified_diff(ol, nl, fromfile=old_rel, tofile=new_rel)))
    return "".join(out)


class Refactoring(object):
    def __init__(self, main_dir):
        self.main_dir = main_dir
        self.files = {}      # abspath -> (old, new)
        self.renames = []    # (old_abs, new_abs)

    def set(self, path, old, new):
        path = os.path.abspath(path)
        if path in self.files:
            old = self.files[path][0]
        self.files[path] = (old, new)

    def new_path(self, path):
        for a, b in self.renames:
            if path == a:
                return b
            if path.startswith(a + os.sep):
                return b + path[len(a):]
        return path

    def result(self, diff):
        changed = [(p, o, n) for p, (o, n) in sorted(self.files.items()) if o != n]
        ren = [(rel_path(self.main_dir, a), rel_path(self.main_dir, b))
               for a, b in self.renames]
        if diff:
            return make_diff([(rel_path(self.main_dir, p),
                               rel_path(self.main_dir, self.new_path(p)), o, n)
                              for p, o, n in changed], ren)
        return {"changed_files": dict((rel_path(self.main_dir, p), n) for p, o, n in changed),
                "renames": dict(ren)}


def project_dir(path, project):
    return os.path.abspath(project) if project else os.path.dirname(os.path.abspath(path))


# -- rename -----------------------------------------------------------------

def token_at(text_lines, line, col, word):
    if not (1 <= line <= len(text_lines)):
        return False
    L = text_lines[line - 1]
    if L[col:col + len(word)] != word:
        return False
    if col > 0 and is_ident_char(L[col - 1]):
        return False
    e = col + len(word)
    if e < len(L) and is_ident_char(L[e]):
        return False
    return True


def rename(path, text, line, col, new_name, project=None, diff=False):
    lines = text.split("\n")
    check_pos(lines, line, col)
    word, _s = cursor_word(lines, line, col)
    if keyword.iskeyword(word):
        raise NotAName("cursor is on a keyword")
    check_identifier(new_name)
    main_dir = project_dir(path, project)
    abspath = os.path.abspath(path)
    if new_name == word:
        return Refactoring(main_dir).result(diff)
    an = Analyzer(main_dir)
    targets = navigate(path, text, line, col, "goto", project, follow=True, an=an)
    refs = references(path, text, line, col, "project", project)
    rf = Refactoring(main_dir)
    texts = {}
    by_file = {}
    for r in refs:
        fp = os.path.abspath(os.path.join(main_dir, r["module_path"]))
        if fp not in texts:
            texts[fp] = text if fp == abspath else read_text(fp)
        t = texts[fp]
        if t is None:
            continue
        if not token_at(t.split("\n"), r["line"], r["column"], word):
            continue
        by_file.setdefault(fp, set()).add((r["line"], r["column"]))
    if not by_file:
        by_file[abspath] = {(line, _s)}
        texts[abspath] = text
    # Module / package renames.
    for d in targets:
        if d.get("type") != "module" or not d.get("module_path"):
            continue
        mp = os.path.abspath(os.path.join(main_dir, d["module_path"]))
        if not an.in_project(mp) and not mp.startswith(main_dir + os.sep):
            continue
        base = os.path.basename(mp)
        if base in (word + ".py", word + ".pyi"):
            src = mp
            dst = os.path.join(os.path.dirname(mp), new_name + base[len(word):])
        elif base in ("__init__.py", "__init__.pyi") and \
                os.path.basename(os.path.dirname(mp)) == word:
            src = os.path.dirname(mp)
            dst = os.path.join(os.path.dirname(src), new_name)
        else:
            continue
        if any(a == src for a, _b in rf.renames):
            continue
        if os.path.exists(dst):
            raise SithError("cannot rename module: %s already exists"
                            % rel_path(main_dir, dst))
        if base.endswith(".py") and os.path.isdir(os.path.join(os.path.dirname(mp), new_name)) \
                and base != "__init__.py":
            raise SithError("cannot rename module: package %s already exists" % new_name)
        rf.renames.append((src, dst))
    # Collision detection.
    for fp, poss in by_file.items():
        t = texts[fp]
        tl = t.split("\n")
        try:
            mod = load_module(an, fp, t)
        except Exception:
            mod = None
        if mod is None:
            continue
        for (ln, c) in poss:
            before = tl[ln - 1][:c].rstrip()
            if before.endswith("."):
                continue
            sc = find_scope(mod.scope, (ln, byte_col(tl[ln - 1], c)))
            found = an.lookup(new_name, sc, None)
            if isinstance(found, Binding):
                raise SithError("name %r already exists in scope (%s:%d)"
                                % (new_name, rel_path(main_dir, fp), found.line))
    for fp, poss in by_file.items():
        t = texts[fp]
        offs = line_offsets(t)
        edits = []
        for (ln, c) in poss:
            o = offs[ln - 1] + c
            edits.append((o, o + len(word), new_name))
        rf.set(fp, t, apply_edits(t, edits))
    return rf.result(diff)


# -- inline -----------------------------------------------------------------

class _Replace(ast.NodeTransformer):
    def __init__(self, target, value):
        self.target = target
        self.value = value

    def visit(self, node):
        if node is self.target:
            return copy.deepcopy(self.value)
        return ast.NodeTransformer.visit(self, node)


def _same_tree(a, b):
    return ast.dump(a) == ast.dump(b)


def statement_removal(text, offs, lines, stmt, parents):
    """Return an edit (s, e, rep) removing ``stmt``."""
    s, e = node_offsets(text, offs, lines, stmt)
    first = lines[stmt.lineno - 1]
    last = lines[stmt.end_lineno - 1]
    prefix = first[:char_col(first, stmt.col_offset)]
    suffix = last[char_col(last, stmt.end_col_offset):]
    parent = parents.get(stmt)
    body = None
    if parent is not None:
        for field in ("body", "orelse", "finalbody", "handlers"):
            lst = getattr(parent, field, None)
            if isinstance(lst, list) and stmt in lst:
                body = lst
    if body is not None and len(body) == 1:
        if not isinstance(parent, ast.Module):
            return (s, e, "pass")
    if not prefix.strip() and (not suffix.strip() or suffix.strip().startswith("#")):
        ls = offs[stmt.lineno - 1]
        le = offs[stmt.end_lineno] if stmt.end_lineno < len(offs) else len(text)
        return (ls, le, "")
    if suffix.lstrip().startswith(";"):
        k = len(suffix) - len(suffix.lstrip()) + 1
        rest = suffix[k:]
        k += len(rest) - len(rest.lstrip())
        return (s, e + k, "")
    if prefix.rstrip().endswith(";"):
        p = prefix.rstrip()
        return (s - (len(prefix) - len(p) + 1), e, "")
    return (s, e, "pass")


def inline(path, text, line, col, project=None, diff=False):
    lines = text.split("\n")
    check_pos(lines, line, col)
    word, wstart = cursor_word(lines, line, col)
    if keyword.iskeyword(word):
        raise NotAName("cursor is on a keyword")
    main_dir = project_dir(path, project)
    abspath = os.path.abspath(path)
    tree = strict_parse(text)
    parents = parent_map(tree)
    offs = line_offsets(text)
    an = Analyzer(main_dir)
    defs = navigate(path, text, line, col, "goto", project, follow=False, an=an)
    relp = rel_path(main_dir, abspath)
    defs = [d for d in defs if d.get("module_path") == relp and d.get("line", 0) > 0]
    if not defs:
        raise SithError("cannot inline: definition not found in this file")
    d = defs[0]
    dl, dc = d["line"], d["column"]
    stmt = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if def_name_pos(lines, node) == (dl, dc):
                raise SithError("cannot inline a function/class definition")
        if isinstance(node, ast.Name) and node.id == word and \
                node.lineno == dl and line_char_col(lines, dl, node.col_offset) == dc:
            p = parents.get(node)
            if isinstance(p, ast.Assign) and len(p.targets) == 1 and p.targets[0] is node:
                stmt = p
            elif isinstance(p, ast.AnnAssign) and p.target is node and p.value is not None:
                stmt = p
            else:
                raise SithError("cannot inline: %r is not defined by a simple assignment"
                                % word)
    if stmt is None:
        if d.get("type") in ("function", "class"):
            raise SithError("cannot inline a function/class definition")
        raise SithError("cannot inline: %r is not defined by a simple assignment" % word)
    value = stmt.value
    vs, ve = node_offsets(text, offs, lines, value)
    vtext = text[vs:ve]
    refs = references(path, text, line, col, "file", project)
    uses = []
    for r in refs:
        if r["module_path"] != relp:
            continue
        if (r["line"], r["column"]) == (dl, dc):
            continue
        if r["is_definition"]:
            raise SithError("cannot inline: %r is assigned more than once" % word)
        uses.append((r["line"], r["column"]))
    if not uses:
        raise SithError("name has no references to inline")
    name_nodes = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == word:
            name_nodes[(node.lineno, line_char_col(lines, node.lineno, node.col_offset))] = node
    edits = []
    for pos in uses:
        node = name_nodes.get(pos)
        if node is None or not isinstance(node.ctx, ast.Load):
            raise SithError("cannot inline: unsupported reference at line %d" % pos[0])
        o = offs[pos[0] - 1] + pos[1]
        tcopy = strict_parse(text)
        target = [n for n in ast.walk(tcopy) if isinstance(n, ast.Name) and n.id == word
                  and (n.lineno, line_char_col(lines, n.lineno, n.col_offset)) == pos][0]
        valcopy = [n for n in ast.walk(tcopy) if n.__class__ is value.__class__
                   and getattr(n, "lineno", None) == value.lineno
                   and n.col_offset == value.col_offset
                   and n.end_lineno == value.end_lineno
                   and n.end_col_offset == value.end_col_offset][0]
        expected = _Replace(target, valcopy).visit(tcopy)
        rep = vtext
        cand = text[:o] + vtext + text[o + len(word):]
        ok = False
        try:
            ok = _same_tree(ast.parse(cand), expected)
        except (SyntaxError, ValueError):
            ok = False
        if not ok:
            rep = "(" + vtext + ")"
        edits.append((o, o + len(word), rep))
    edits.append(statement_removal(text, offs, lines, stmt, parents))
    rf = Refactoring(main_dir)
    rf.set(abspath, text, apply_edits(text, edits))
    return rf.result(diff)


# -- extract variable -------------------------------------------------------

def _parse_until(s):
    m = re.fullmatch(r"\s*([+-]?\d+)\s*[:,]\s*([+-]?\d+)\s*", s or "")
    if not m:
        raise SithError("invalid --until position: %r (expected <line>:<col>)" % s)
    return int(m.group(1)), int(m.group(2))


def _depth_ok(t):
    depth = 0
    for i, ch in enumerate(t):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0 and i != len(t) - 1:
                return False
    return depth == 0


def enclosing_stmt(node, parents):
    n = node
    while n is not None and not isinstance(n, ast.stmt):
        n = parents.get(n)
    # An ``elif`` is an If nested in the orelse of another If.
    while isinstance(n, ast.If):
        p = parents.get(n)
        if isinstance(p, ast.If) and p.orelse and p.orelse[0] is n and \
                n.lineno != p.lineno and len(p.orelse) == 1:
            n = p
        else:
            break
    return n


def stmt_start_line(stmt, lines):
    ln = stmt.lineno
    for dec in getattr(stmt, "decorator_list", None) or []:
        ln = min(ln, dec.lineno)
    return ln


def extract_variable(path, text, line, col, until, name, project=None, diff=False):
    lines = text.split("\n")
    check_identifier(name)
    el, ec = _parse_until(until)
    check_pos(lines, line, col)
    check_pos(lines, el, ec)
    main_dir = project_dir(path, project)
    tree = strict_parse(text)
    parents = parent_map(tree)
    offs = line_offsets(text)
    s = pos_to_offset(text, offs, line, col)
    e = pos_to_offset(text, offs, el, ec)
    if e < s:
        s, e = e, s
    while s < e and text[s].isspace():
        s += 1
    while e > s and text[e - 1].isspace():
        e -= 1
    if s >= e:
        raise SithError("selection is not a complete expression")
    spans = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.expr) and hasattr(node, "end_lineno"):
            spans.setdefault(node_offsets(text, offs, lines, node), []).append(node)
    found = None
    cs, ce = s, e
    while True:
        cands = spans.get((cs, ce))
        if cands:
            found = cands[0]
            for c in cands:
                if parents.get(c) is not None and parents[c] in cands:
                    continue
                found = c
                break
            break
        t = text[cs:ce]
        if t.startswith("(") and t.endswith(")") and _depth_ok(t):
            cs += 1
            ce -= 1
            while cs < ce and text[cs].isspace():
                cs += 1
            while ce > cs and text[ce - 1].isspace():
                ce -= 1
            continue
        break
    if found is None:
        raise SithError("selection is not a complete expression")
    # The outermost node with this span.
    while parents.get(found) is not None and isinstance(parents[found], ast.expr) and \
            node_offsets(text, offs, lines, parents[found]) == (cs, ce):
        found = parents[found]
    if isinstance(getattr(found, "ctx", None), (ast.Store, ast.Del)):
        raise SithError("selection is not a complete expression")
    p = parents.get(found)
    if isinstance(found, ast.Starred) or isinstance(p, (ast.JoinedStr, ast.FormattedValue)) \
            or isinstance(found, ast.FormattedValue):
        raise SithError("selection is not a complete expression")
    stmt = enclosing_stmt(found, parents)
    if stmt is None:
        raise SithError("selection is not a complete expression")
    ins_line = stmt_start_line(stmt, lines)
    indent = leading_ws(lines[ins_line - 1])
    etext = text[cs:ce]
    assign = name + " = " + etext
    try:
        ast.parse(assign)
    except SyntaxError:
        assign = name + " = (" + etext + ")"
    edits = [(offs[ins_line - 1], offs[ins_line - 1], indent + assign + "\n"),
             (s, e, name)]
    rf = Refactoring(main_dir)
    abspath = os.path.abspath(path)
    rf.set(abspath, text, apply_edits(text, edits))
    return rf.result(diff)


# -- extract function -------------------------------------------------------

STMT_LISTS = ("body", "orelse", "finalbody")


def _stmt_lists(node):
    for f in STMT_LISTS:
        lst = getattr(node, f, None)
        if isinstance(lst, list) and lst and isinstance(lst[0], ast.stmt):
            yield lst
    for h in getattr(node, "handlers", None) or []:
        yield h.body


def _gap_ok(t):
    for L in t.split("\n"):
        L = L.strip()
        if L and not L.startswith("#"):
            return False
    return True


def find_selected_stmts(text, offs, lines, tree, s, e):
    body = tree.body
    owner = tree
    while True:
        inside = []
        partial = []
        for st in body:
            a, b = node_offsets(text, offs, lines, st)
            a = offs[stmt_start_line(st, lines) - 1] + len(leading_ws(lines[stmt_start_line(st, lines) - 1])) \
                if getattr(st, "decorator_list", None) else a
            if b <= s or a >= e:
                continue
            if s <= a and b <= e:
                inside.append((st, a, b))
            else:
                partial.append((st, a, b))
        if inside:
            if partial:
                raise SithError("selection does not span complete statements")
            if not _gap_ok(text[s:inside[0][1]]) or not _gap_ok(text[inside[-1][2]:e]):
                raise SithError("selection does not span complete statements")
            return owner, body, [t[0] for t in inside]
        if len(partial) == 1:
            st, a, b = partial[0]
            nxt = None
            for lst in _stmt_lists(st):
                la = node_offsets(text, offs, lines, lst[0])[0]
                lb = node_offsets(text, offs, lines, lst[-1])[1]
                if la < e and s < lb:
                    nxt = lst
                    break
            if nxt is None:
                raise SithError("selection does not span complete statements")
            body = nxt
            owner = st
            continue
        raise SithError("selection does not span complete statements")


class NameOrder(ast.NodeVisitor):
    """Collect (name, kind, node) in evaluation order; kind is 'load'/'store'.

    Names local to nested scopes are skipped."""

    def __init__(self):
        self.events = []
        self.nested_bound = []
        self.returns = []
        self.flow = []
        self.loop_depth = 0
        self.func_depth = 0

    def bound(self, n):
        return any(n in b for b in self.nested_bound)

    def visit_Name(self, node):
        if self.bound(node.id):
            return
        kind = "load" if isinstance(node.ctx, ast.Load) else "store"
        self.events.append((node.id, kind, node))

    def visit_Assign(self, node):
        self.visit(node.value)
        for t in node.targets:
            self.visit(t)

    def visit_AugAssign(self, node):
        self.visit(node.value)
        if isinstance(node.target, ast.Name) and not self.bound(node.target.id):
            self.events.append((node.target.id, "load", node.target))
        self.visit(node.target)

    def visit_AnnAssign(self, node):
        if node.value is not None:
            self.visit(node.value)
        self.visit(node.annotation)
        self.visit(node.target)

    def visit_NamedExpr(self, node):
        self.visit(node.value)
        self.visit(node.target)

    def _loop(self, node, is_for):
        if is_for:
            self.visit(node.iter)
            self.visit(node.target)
        else:
            self.visit(node.test)
        self.loop_depth += 1
        for st in node.body:
            self.visit(st)
        self.loop_depth -= 1
        for st in node.orelse:
            self.visit(st)

    def visit_For(self, node):
        self._loop(node, True)

    visit_AsyncFor = visit_For

    def visit_While(self, node):
        self._loop(node, False)

    def visit_Break(self, node):
        if self.loop_depth == 0 and self.func_depth == 0:
            self.flow.append(node)

    visit_Continue = visit_Break

    def visit_Return(self, node):
        if self.func_depth == 0:
            self.returns.append(node)
        self.generic_visit(node)

    def visit_Yield(self, node):
        if self.func_depth == 0:
            self.flow.append(node)
        self.generic_visit(node)

    visit_YieldFrom = visit_Yield

    def visit_Global(self, node):
        if self.func_depth == 0:
            self.flow.append(node)

    visit_Nonlocal = visit_Global

    def _func(self, node, is_def):
        if is_def:
            for dec in node.decorator_list:
                self.visit(dec)
        args = node.args
        for dflt in list(args.defaults) + [k for k in args.kw_defaults if k is not None]:
            self.visit(dflt)
        names = set()
        allargs = list(getattr(args, "posonlyargs", [])) + args.args + args.kwonlyargs
        if args.vararg:
            allargs.append(args.vararg)
        if args.kwarg:
            allargs.append(args.kwarg)
        for a in allargs:
            names.add(a.arg)
        body = node.body if is_def else [node.body]
        for st in body:
            for n in ast.walk(st):
                if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load):
                    names.add(n.id)
                elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    names.add(n.name)
                elif isinstance(n, (ast.Import, ast.ImportFrom)):
                    for al in n.names:
                        names.add((al.asname or al.name).split(".")[0])
        if is_def:
            self.events.append((node.name, "store", node))
        self.nested_bound.append(names)
        self.func_depth += 1
        saved = self.loop_depth
        self.loop_depth = 0
        for st in body:
            self.visit(st)
        self.loop_depth = saved
        self.func_depth -= 1
        self.nested_bound.pop()

    def visit_FunctionDef(self, node):
        self._func(node, True)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node):
        self._func(node, False)

    def visit_ClassDef(self, node):
        for x in node.decorator_list + node.bases + [k.value for k in node.keywords]:
            self.visit(x)
        self.events.append((node.name, "store", node))
        names = set()
        for st in node.body:
            for n in ast.walk(st):
                if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load):
                    names.add(n.id)
        self.nested_bound.append(names)
        for st in node.body:
            self.visit(st)
        self.nested_bound.pop()

    def _comp(self, node, elts):
        names = set()
        for g in node.generators:
            for n in ast.walk(g.target):
                if isinstance(n, ast.Name):
                    names.add(n.id)
        first = True
        for g in node.generators:
            if first:
                self.visit(g.iter)
                self.nested_bound.append(names)
            else:
                self.visit(g.iter)
            for c in g.ifs:
                self.visit(c)
            first = False
        for x in elts:
            self.visit(x)
        self.nested_bound.pop()

    def visit_ListComp(self, node):
        self._comp(node, [node.elt])

    visit_SetComp = visit_ListComp
    visit_GeneratorExp = visit_ListComp

    def visit_DictComp(self, node):
        self._comp(node, [node.key, node.value])

    def visit_Import(self, node):
        for al in node.names:
            self.events.append(((al.asname or al.name).split(".")[0], "store", node))

    visit_ImportFrom = visit_Import

    def visit_ExceptHandler(self, node):
        if node.type is not None:
            self.visit(node.type)
        if node.name:
            self.events.append((node.name, "store", node))
        for st in node.body:
            self.visit(st)


def scope_bound_names(node, is_module):
    """Names bound directly in a function/module scope -> kind."""
    out = {}
    if not is_module:
        args = node.args
        allargs = list(getattr(args, "posonlyargs", [])) + args.args + args.kwonlyargs
        if args.vararg:
            allargs.append(args.vararg)
        if args.kwarg:
            allargs.append(args.kwarg)
        for a in allargs:
            out[a.arg] = "param"
    body = node.body if isinstance(node.body, list) else [node.body]
    stack = list(body)
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.setdefault(n.name, "def")
            for dec in n.decorator_list:
                stack.append(dec)
            continue
        if isinstance(n, ast.Lambda) or isinstance(n, COMP_NODES):
            continue
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for al in n.names:
                out.setdefault((al.asname or al.name).split(".")[0], "import")
            continue
        if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load):
            out[n.id] = "var" if out.get(n.id) in (None, "var", "import", "def") \
                and out.get(n.id) != "param" else out[n.id]
        if isinstance(n, ast.ExceptHandler) and n.name:
            out[n.name] = "var"
        if isinstance(n, ast.Global) or isinstance(n, ast.Nonlocal):
            for g in n.names:
                out[g] = "global"
        stack.extend(ast.iter_child_nodes(n))
    return out


def _names_bound_outside(scope_node, sel, is_module):
    """Like scope_bound_names but ignoring bindings inside the selection."""
    if is_module:
        fake = ast.Module(body=[s for s in scope_node.body if s not in sel], type_ignores=[])
        return scope_bound_names(fake, True)
    return scope_bound_names(scope_node, False)


def extract_function(path, text, line, col, until, name, project=None, diff=False):
    lines = text.split("\n")
    check_identifier(name)
    el, ec = _parse_until(until)
    check_pos(lines, line, col)
    check_pos(lines, el, ec)
    main_dir = project_dir(path, project)
    tree = strict_parse(text)
    parents = parent_map(tree)
    offs = line_offsets(text)
    s = pos_to_offset(text, offs, line, col)
    e = pos_to_offset(text, offs, el, ec)
    if e < s:
        s, e = e, s
    owner, body, sel = find_selected_stmts(text, offs, lines, tree, s, e)
    # Enclosing function (if any).
    func = None
    n = owner if not isinstance(owner, ast.Module) else None
    chain = []
    while n is not None:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            chain.append(n)
            if func is None:
                func = n
        n = parents.get(n)
    if func is not None and isinstance(owner, ast.ClassDef) and \
            stmt_start_line(owner, lines) > func.lineno:
        func = None
    # Classes between the function and the selection make it a class body.
    if func is not None:
        k = owner
        while k is not None and k is not func:
            if isinstance(k, ast.ClassDef):
                raise SithError("cannot extract a function from a class body")
            k = parents.get(k)
    elif owner is not tree:
        k = owner
        while k is not None:
            if isinstance(k, ast.ClassDef):
                raise SithError("cannot extract a function from a class body")
            k = parents.get(k)
    v = NameOrder()
    for st in sel:
        v.visit(st)
    if v.flow:
        raise SithError("selection contains control flow that cannot be extracted")
    sel_end = node_offsets(text, offs, lines, sel[-1])[1]
    last_is_return = isinstance(sel[-1], ast.Return)
    if v.returns and not (last_is_return and len(v.returns) >= 1 and
                          all(r is sel[-1] for r in v.returns)):
        raise SithError("selection contains a return statement that cannot be extracted")
    # Available outside names.
    if func is not None:
        avail = {}
        for f in reversed(chain):
            for k2, kind in scope_bound_names(f, False).items():
                avail[k2] = kind
        local = scope_bound_names(func, False)
        avail.update(local)
        avail = dict((k2, kd) for k2, kd in avail.items() if kd != "global")
    else:
        avail = _names_bound_outside(tree, sel, True)
        avail = dict((k2, kd) for k2, kd in avail.items() if kd in ("var",))
    assigned = set()
    params = {}
    stores = []
    for nm, kind, node in v.events:
        if kind == "load":
            if nm not in assigned and nm in avail and nm not in params:
                params[nm] = (node.lineno, node.col_offset)
        else:
            assigned.add(nm)
            if nm not in stores:
                stores.append(nm)
    param_list = [p for p, _ in sorted(params.items(), key=lambda t: t[1])]
    # Outputs: assigned in the selection and read after it.
    scope_node = func if func is not None else tree
    later = set()
    for node in ast.walk(scope_node):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node_offsets(text, offs, lines, node)[0] >= sel_end:
                later.add(node.id)
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            if node_offsets(text, offs, lines, node)[0] >= sel_end:
                later.add(node.target.id)
    # Loops: values assigned in a loop body may be read again at the loop top.
    k = owner
    while k is not None and k is not scope_node:
        if isinstance(k, (ast.For, ast.AsyncFor, ast.While)):
            for node in ast.walk(k):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                    if node_offsets(text, offs, lines, node)[0] < node_offsets(
                            text, offs, lines, sel[0])[0]:
                        later.add(node.id)
        k = parents.get(k)
    outputs = [nm for nm in stores if nm in later] if not last_is_return else []
    # Method handling.
    is_method = func is not None and isinstance(parents.get(func), ast.ClassDef)
    self_name = None
    deco_names = []
    if is_method:
        deco_names = [d.id for d in func.decorator_list if isinstance(d, ast.Name)]
        fargs = list(getattr(func.args, "posonlyargs", [])) + func.args.args
        if "staticmethod" not in deco_names and fargs:
            self_name = fargs[0].arg
    def_params = list(param_list)
    call_args = list(param_list)
    callee = name
    deco = ""
    if is_method:
        if self_name is not None:
            if self_name in def_params:
                def_params.remove(self_name)
                call_args.remove(self_name)
            def_params.insert(0, self_name)
            callee = self_name + "." + name
            if "classmethod" in deco_names:
                deco = "@classmethod"
        else:
            deco = "@staticmethod"
            callee = parents[func].name + "." + name
    # Build the function text.
    first_line = stmt_start_line(sel[0], lines)
    last_line = sel[-1].end_lineno
    base_indent = leading_ws(lines[first_line - 1])
    if func is not None:
        ins_line = stmt_start_line(func, lines)
        fn_indent = leading_ws(lines[ins_line - 1])
    else:
        ins_line = first_line
        fn_indent = base_indent
    unit = "    "
    body_lines = []
    for L in lines[first_line - 1:last_line]:
        if L.startswith(base_indent):
            L = L[len(base_indent):]
        body_lines.append((fn_indent + unit + L) if L.strip() else "")
    if outputs:
        body_lines.append(fn_indent + unit + "return " + ", ".join(outputs))
    head = []
    if deco:
        head.append(fn_indent + deco)
    is_async = any(isinstance(n2, ast.Await) for st in sel for n2 in ast.walk(st))
    head.append(fn_indent + ("async def " if is_async else "def ") + name +
                "(" + ", ".join(def_params) + "):")
    blank = "\n\n" if not fn_indent else "\n"
    func_text = "\n".join(head + body_lines) + "\n" + blank
    call = callee + "(" + ", ".join(call_args) + ")"
    if is_async:
        call = "await " + call
    if last_is_return:
        call = "return " + call
    elif outputs:
        call = ", ".join(outputs) + " = " + call
    sel_start = node_offsets(text, offs, lines, sel[0])[0]
    if getattr(sel[0], "decorator_list", None):
        sel_start = offs[first_line - 1] + len(base_indent)
    edits = [(sel_start, sel_end, call)]
    ins_off = offs[ins_line - 1]
    if func is None:
        # Insert right before the first selected line; the call goes after.
        edits = [(offs[first_line - 1], sel_end,
                  func_text + base_indent + call)]
    else:
        edits.append((ins_off, ins_off, func_text))
    rf = Refactoring(main_dir)
    abspath = os.path.abspath(path)
    rf.set(abspath, text, apply_edits(text, edits))
    return rf.result(diff)


# -- errors -----------------------------------------------------------------

def _syntax_error_info(e, lines):
    ln = e.lineno or 1
    off = e.offset if e.offset is not None else 1
    n = len(lines)
    if ln > n:
        ln = n
        off = len(lines[n - 1]) + 1 if n else 1
    if ln < 1:
        ln = 1
    L = lines[ln - 1] if 1 <= ln <= n else ""
    c = max(0, (off or 1) - 1)
    if c > len(L):
        c = len(L)
    el = getattr(e, "end_lineno", None)
    eo = getattr(e, "end_offset", None)
    if el is not None and eo is not None and el >= 1 and eo >= 1 and \
            (el, eo - 1) > (ln, c):
        ul, uc = el, eo - 1
        if ul > n:
            ul = n
            uc = len(lines[n - 1]) if n else 0
    else:
        ul, uc = ln, c
        if c < len(L):
            if is_ident_char(L[c]):
                while uc < len(L) and is_ident_char(L[uc]):
                    uc += 1
            else:
                uc = c + 1
    msg = e.msg or "invalid syntax"
    return {"line": ln, "column": c, "until_line": ul, "until_column": uc,
            "message": msg}


def syntax_errors(text):
    lines = text.split("\n")
    out = []
    work = list(lines)
    fixed = set()
    for _ in range(50):
        try:
            compile("\n".join(work), "<file>", "exec", ast.PyCF_ONLY_AST, dont_inherit=True)
            break
        except SyntaxError as e:
            info = _syntax_error_info(e, lines)
            msg = str(e.msg or "")
        except (ValueError, TypeError) as e:
            out.append({"line": 1, "column": 0, "until_line": 1, "until_column": 0,
                        "message": str(e)})
            break
        if out and info["line"] <= out[-1]["line"]:
            # Cascading error from our own repairs; stop.
            break
        out.append(info)
        if "EOF" in msg or "never closed" in msg or "unterminated" in msg.lower() \
                or "unexpected indent" in msg or "unindent" in msg:
            break
        L = info["line"]
        if "expected an indented block" in msg:
            j = L - 2
            while j >= 0 and not work[j].strip():
                j -= 1
            if j < 0 or (j + 1) in fixed:
                break
            work[j] = work[j].rstrip() + " pass"
            fixed.add(j + 1)
            continue
        _st, stack = lex("\n".join(work[:L - 1]))
        if stack:
            break
        if L in fixed:
            break
        rep = neutralize(work, L - 1)
        if not rep:
            ws = leading_ws(work[L - 1])
            rep = ws + "pass" if work[L - 1].strip() else ""
        work[L - 1] = rep
        fixed.add(L)
    return out


# ---------------------------------------------------------------------------
# Interpreter mode: namespace fallback
# ---------------------------------------------------------------------------

def ns_items():
    """(name, entry) pairs from the namespaces, first match wins."""
    out = []
    seen = set()
    for ns in CONFIG["namespaces"] or []:
        for k, v in ns.items():
            if k in seen:
                continue
            seen.add(k)
            out.append((k, v))
    return out


def ns_lookup(name):
    for ns in CONFIG["namespaces"] or []:
        if name in ns:
            return ns[name]
    return None


def ns_type(ent):
    t = ent.get("type") if isinstance(ent, dict) else None
    return t if isinstance(t, str) and t else "statement"


def ns_attributes(an, ent, key=None):
    """{attr: item-or-typestring} for a namespace entry."""
    out = {}
    t = ns_type(ent)
    vals = []
    try:
        if t == "module":
            for cand in (ent.get("name"), ent.get("module"), key):
                if isinstance(cand, str) and cand:
                    mv = an.resolve_module(cand, None)
                    if mv is not None:
                        vals = [mv]
                        break
        elif t in ("class", "function") and isinstance(ent.get("module"), str):
            mv = an.resolve_module(ent["module"], None)
            nm = ent.get("name") or key
            if mv is not None and isinstance(nm, str):
                vals = an.getattr_values(mv, nm)
        else:
            cls = getattr(builtins, t, None)
            if isinstance(cls, type):
                vals = [InstanceV(RObjV(cls))]
        for v in vals:
            for n, item in an.attributes(v).items():
                out.setdefault(n, item)
    except Exception:
        pass
    attrs = ent.get("attributes")
    if isinstance(attrs, list):
        for a in attrs:
            if isinstance(a, str) and a not in out:
                out[a] = "statement"
    return out


def ns_def(name, ent, full=None):
    t = ns_type(ent)
    if full is None:
        orig = ent.get("name") if isinstance(ent.get("name"), str) and ent.get("name") \
            else name
        mod = ent.get("module")
        if t != "module" and isinstance(mod, str) and mod:
            full = "%s.%s" % (mod, orig)
        else:
            full = orig
    val = ent.get("value")
    return {"name": name, "type": t, "full_name": full, "module_path": "",
            "line": 0, "column": 0, "description": "%s (runtime)" % t,
            "docstring": val if isinstance(val, str) else ""}


def ns_navigate(L, s, word):
    i = s
    while i > 0 and L[i - 1] in " \t":
        i -= 1
    if i > 0 and L[i - 1] == ".":
        start = scan_expr_back(L, i - 1)
        if start is None:
            return []
        base = L[start:i - 1].strip()
        ent = ns_lookup(base) if base.isidentifier() else None
        if ent is None:
            return []
        attrs = ent.get("attributes")
        if isinstance(attrs, list) and word in attrs:
            bdef = ns_def(base, ent)
            return [{"name": word, "type": "statement",
                     "full_name": "%s.%s" % (bdef["full_name"], word), "module_path": "",
                     "line": 0, "column": 0, "description": "statement (runtime)",
                     "docstring": ""}]
        return []
    ent = ns_lookup(word)
    if ent is None:
        return []
    return [ns_def(word, ent)]


def load_namespaces(path):
    if not os.path.isfile(path):
        raise SithError("namespaces file not found: %s" % path)
    try:
        with open(path, "rb") as f:
            data = json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError) as e:
        raise SithError("invalid namespaces file: %s" % e)
    if not isinstance(data, list):
        raise SithError("namespaces file must contain a JSON array")
    out = []
    for ns in data:
        if not isinstance(ns, dict):
            raise SithError("each namespace must be a JSON object")
        clean = {}
        for k, v in ns.items():
            if isinstance(v, str):
                v = {"type": v}
            if not isinstance(v, dict):
                raise SithError("invalid namespace entry for %r" % k)
            clean[k] = v
        out.append(clean)
    return out


# ---------------------------------------------------------------------------
# Settings and project configuration
# ---------------------------------------------------------------------------

def parse_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.lower() in ("true", "false"):
        return v.lower() == "true"
    raise SithError("invalid boolean value: %r" % (v,))


def parse_settings(items):
    out = {}
    for it in items:
        if "=" not in it:
            raise SithError("invalid setting (expected key=value): %r" % it)
        k, v = it.split("=", 1)
        k = k.strip()
        if k not in SETTING_DEFAULTS:
            raise SithError("unknown setting: %r" % k)
        try:
            out[k] = parse_bool(v.strip())
        except SithError:
            raise SithError("invalid value for setting %s: %r" % (k, v))
    return out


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


def str_list(v):
    if isinstance(v, str):
        return [v] if v else []
    if isinstance(v, list):
        return [x for x in v if isinstance(x, str) and x]
    return []


def apply_config(root, cli_settings):
    settings = dict(SETTING_DEFAULTS)
    cfg = read_project_config(root) if root else None
    if cfg:
        for k in SETTING_DEFAULTS:
            if k in cfg and isinstance(cfg[k], bool):
                settings[k] = cfg[k]
        CONFIG["sys_path"] = str_list(cfg.get("sys_path"))
        CONFIG["added_sys_path"] = str_list(cfg.get("added_sys_path"))
        ep = cfg.get("environment_path")
        CONFIG["environment_path"] = ep if isinstance(ep, str) else ""
    settings.update(cli_settings)
    CONFIG["settings"] = settings


def split_paths(v):
    return [p for p in (x.strip() for x in v.split(",")) if p]


def project_init(args):
    env = take_option(args, ("--environment",))
    sp = take_option(args, ("--sys-path",))
    asp = take_option(args, ("--added-sys-path",))
    for a in args:
        if a.startswith("-"):
            raise SithError("unknown option: %s" % a)
    if len(args) > 1:
        raise SithError("usage: sith.py project init [<dir>] [--environment <exe>] "
                        "[--sys-path <paths>] [--added-sys-path <paths>]")
    d = args[0] if args else os.getcwd()
    if not os.path.isdir(d):
        raise SithError("directory not found: %s" % d)
    cfg = dict((k, list(v) if isinstance(v, list) else v)
               for k, v in PROJECT_DEFAULTS.items())
    p = project_config_path(d)
    if os.path.exists(p):
        try:
            with open(p, "rb") as f:
                old = json.loads(f.read().decode("utf-8"))
        except (OSError, ValueError) as e:
            raise SithError("invalid existing project config: %s" % e)
        if not isinstance(old, dict):
            raise SithError("invalid existing project config")
        cfg.update(old)
    if env is not None:
        cfg["environment_path"] = env
    if sp is not None:
        cfg["sys_path"] = split_paths(sp)
    if asp is not None:
        cfg["added_sys_path"] = split_paths(asp)
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")
    except OSError as e:
        raise SithError("cannot write project config: %s" % e)
    return cfg


# ---------------------------------------------------------------------------
# Environment discovery
# ---------------------------------------------------------------------------

ENV_PROBE = ("import sys, json; print(json.dumps({'version': '%d.%d.%d' % "
             "tuple(sys.version_info[:3]), 'prefix': sys.prefix, "
             "'base_prefix': getattr(sys, 'base_prefix', getattr(sys, 'real_prefix', "
             "sys.prefix)), 'real_prefix': hasattr(sys, 'real_prefix'), "
             "'executable': sys.executable, 'sys_path': sys.path}))")


def probe_python(exe):
    import subprocess
    if not exe or not os.path.isfile(exe) or not os.access(exe, os.X_OK):
        return None
    try:
        r = subprocess.run([exe, "-c", ENV_PROBE], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                           timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    try:
        data = json.loads(r.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    if not isinstance(data, dict) or "version" not in data:
        return None
    data["is_virtualenv"] = bool(data.get("real_prefix")) or \
        os.path.realpath(data.get("prefix", "")) != \
        os.path.realpath(data.get("base_prefix", ""))
    return data


def env_record(exe, data, venv=None):
    return {"executable": os.path.abspath(exe), "version": data["version"],
            "is_virtualenv": data["is_virtualenv"] if venv is None else venv}


def version_key(v):
    out = []
    for p in re.split(r"[.]", v):
        m = re.match(r"\d+", p)
        out.append(int(m.group(0)) if m else 0)
    return tuple(out)


def sort_envs(envs):
    envs.sort(key=lambda e: e["executable"])
    envs.sort(key=lambda e: version_key(e["version"]), reverse=True)
    return envs


PY_NAME = re.compile(r"^python(\d+(\.\d+)?)?(\.exe)?$")


def candidate_pythons():
    dirs = os.environ.get("PATH", "").split(os.pathsep)
    dirs += ["/usr/bin", "/usr/local/bin", "/opt/homebrew/bin", "/opt/local/bin"]
    out = []
    if sys.executable:
        out.append(sys.executable)
    seen_dirs = set()
    for d in dirs:
        if not d or d in seen_dirs or not os.path.isdir(d):
            continue
        seen_dirs.add(d)
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            if PY_NAME.match(n):
                out.append(os.path.join(d, n))
    return out


def env_list():
    envs = []
    seen = set()
    cands = []
    for exe in candidate_pythons():
        exe = os.path.abspath(exe)
        if not os.path.isfile(exe):
            continue
        real = os.path.realpath(exe)
        if real in seen:
            continue
        seen.add(real)
        cands.append(exe)
    for exe in cands:
        data = probe_python(exe)
        if data is not None:
            envs.append(env_record(exe, data))
    return sort_envs(envs)


def venv_python(d):
    for rel in (("bin", "python"), ("bin", "python3"), ("Scripts", "python.exe")):
        p = os.path.join(d, *rel)
        if os.path.isfile(p):
            return p
    return None


def find_virtualenvs(path=None, project=None):
    dirs = []
    if path is not None:
        if not os.path.isdir(path):
            raise SithError("directory not found: %s" % path)
        for n in sorted(os.listdir(path)):
            dirs.append(os.path.join(path, n))
    home = os.path.expanduser("~/.virtualenvs")
    if os.path.isdir(home):
        try:
            for n in sorted(os.listdir(home)):
                dirs.append(os.path.join(home, n))
        except OSError:
            pass
    roots = [os.getcwd()]
    if project:
        roots.append(project)
    for r in roots:
        for n in (".venv", "venv"):
            dirs.append(os.path.join(r, n))
    envs = []
    seen = set()
    for d in dirs:
        if not os.path.isdir(d):
            continue
        exe = venv_python(d)
        if exe is None:
            continue
        key = os.path.join(os.path.realpath(d), os.path.relpath(exe, d))
        if key in seen:
            continue
        seen.add(key)
        data = probe_python(exe)
        if data is None:
            continue
        if not (data["is_virtualenv"] or os.path.isfile(os.path.join(d, "pyvenv.cfg"))):
            continue
        envs.append(env_record(exe, data, venv=True))
    return sort_envs(envs)


def env_info(exe):
    import shutil
    if not exe:
        exe = CONFIG.get("environment_path") or "python3"
    path = exe
    if os.sep not in exe and not os.path.exists(exe):
        path = shutil.which(exe)
        if path is None:
            raise SithError("python executable not found: %s" % exe)
    elif os.path.isdir(exe):
        p = venv_python(exe)
        if p is None:
            raise SithError("not a python executable: %s" % exe)
        path = p
    if not os.path.isfile(path):
        raise SithError("python executable not found: %s" % exe)
    data = probe_python(path)
    if data is None:
        raise SithError("not a valid python executable: %s" % exe)
    rec = env_record(path, data)
    rec["prefix"] = data.get("prefix", "")
    rec["sys_path"] = [p for p in data.get("sys_path", []) if isinstance(p, str)]
    return rec


def env_command(args, project):
    if not args:
        raise SithError("usage: sith.py env list|find-virtualenvs|info")
    sub = args[0]
    rest = args[1:]
    if sub == "list":
        if rest:
            raise SithError("usage: sith.py env list")
        return {"environments": env_list()}
    if sub == "find-virtualenvs":
        path = take_option(rest, ("--path",))
        if rest:
            raise SithError("usage: sith.py env find-virtualenvs [--path <dir>]")
        return {"environments": find_virtualenvs(path, project)}
    if sub == "info":
        if len(rest) > 1 or any(a.startswith("--") for a in rest):
            raise SithError("usage: sith.py env info [<executable>]")
        return env_info(rest[0] if rest else None)
    raise SithError("unknown env subcommand: %s" % sub)


# ---------------------------------------------------------------------------
# context
# ---------------------------------------------------------------------------

def last_code_pos(text):
    lines = text.split("\n")
    for i in range(len(lines) - 1, -1, -1):
        t = lines[i].strip()
        if t and not t.startswith("#"):
            L = lines[i]
            return (i + 1, byte_col(L, len(L.rstrip())))
    return (1, 0)


def context(path, text, line, col):
    lines = text.split("\n")
    check_pos(lines, line, col)
    tree = repair_parse(lines)
    if tree is None:
        return []
    pos = (line, byte_col(lines[line - 1], col))
    last = last_code_pos(text)
    if pos > last:
        pos = last
    out = []

    def visit(nodes):
        for node in nodes:
            if isinstance(node, FUNC_NODES + (ast.ClassDef,)):
                start = (node.lineno, node.col_offset)
                end = (getattr(node, "end_lineno", None) or node.lineno,
                       getattr(node, "end_col_offset", None) or 0)
                if start < pos <= end:
                    np_ = def_name_pos(lines, node)
                    if np_ is None:
                        np_ = (node.lineno, line_char_col(lines, node.lineno,
                                                          node.col_offset))
                    out.append({"name": node.name,
                                "type": "class" if isinstance(node, ast.ClassDef)
                                else "function",
                                "line": np_[0], "column": np_[1]})
                    visit(ast.iter_child_nodes(node))
            else:
                visit(ast.iter_child_nodes(node))
    visit(tree.body)
    return out


def parse_int(s, what):
    if not re.fullmatch(r"[+-]?\d+", s or ""):
        raise SithError("invalid %s: %r" % (what, s))
    return int(s)


USAGE = ("usage: sith.py complete <file> <line> <col> [--fuzzy]\n"
         "       sith.py infer <file> <line> <col>\n"
         "       sith.py goto <file> <line> <col> [--follow-imports]\n"
         "       sith.py signatures <file> <line> <col>\n"
         "       sith.py references <file> <line> <col> [--scope file|project]\n"
         "       sith.py search <query>\n"
         "       sith.py names <file> [--all-scopes]\n"
         "       sith.py rename <file> <line> <col> --new-name <name> [--diff]\n"
         "       sith.py inline <file> <line> <col> [--diff]\n"
         "       sith.py extract-variable <file> <line> <col> --until <line>:<col> "
         "--name <name> [--diff]\n"
         "       sith.py extract-function <file> <line> <col> --until <line>:<col> "
         "--name <name> [--diff]\n"
         "       sith.py errors <file>\n"
         "       sith.py context <file> <line> <col>\n"
         "       sith.py env list | find-virtualenvs [--path <dir>] | info [<exe>]\n"
         "       sith.py project init [<dir>] [--environment <exe>] "
         "[--sys-path <p,...>] [--added-sys-path <p,...>]\n"
         "  (all commands accept --project <dir> and --setting key=value;\n"
         "   complete/infer/goto/signatures accept --interpreter --namespaces <file>)")

COMMANDS = ("complete", "infer", "goto", "signatures", "references", "search", "names",
            "rename", "inline", "extract-variable", "extract-function", "errors",
            "context")
REFACTOR_COMMANDS = ("rename", "inline", "extract-variable", "extract-function")
FLAGS = {"complete": ("--fuzzy",), "goto": ("--follow-imports",),
         "names": ("--all-scopes",), "rename": ("--diff",), "inline": ("--diff",),
         "extract-variable": ("--diff",), "extract-function": ("--diff",)}


def take_option(args, names):
    val = None
    for flag in names:
        while flag in args:
            i = args.index(flag)
            if i + 1 >= len(args):
                raise SithError(USAGE)
            val = args[i + 1]
            del args[i:i + 2]
        for a in list(args):
            if a.startswith(flag + "="):
                val = a.split("=", 1)[1]
                args.remove(a)
    return val


def read_source(path):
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
    return text.replace("\r\n", "\n").replace("\r", "\n")


def take_all(args, flag):
    vals = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == flag:
            if i + 1 >= len(args):
                raise SithError("missing value for %s" % flag)
            vals.append(args[i + 1])
            del args[i:i + 2]
        elif a.startswith(flag + "="):
            vals.append(a.split("=", 1)[1])
            del args[i]
        else:
            i += 1
    return vals


def main(argv):
    try:
        if not argv or argv[0] not in COMMANDS + ("env", "project"):
            raise SithError(USAGE)
        cmd = argv[0]
        args = list(argv[1:])
        cli_settings = parse_settings(take_all(args, "--setting"))
        interpreter = "--interpreter" in args
        args = [a for a in args if a != "--interpreter"]
        ns_file = take_option(args, ("--namespaces",))
        if ns_file is not None and not interpreter:
            raise SithError("--namespaces requires --interpreter")
        if cmd == "project":
            if not args or args[0] != "init":
                raise SithError("usage: sith.py project init [<dir>] ...")
            result = project_init(args[1:])
            sys.stdout.write(json.dumps(result, separators=(",", ":")) + "\n")
            sys.stdout.flush()
            return 0
        project = take_option(args, ("--project", "-p"))
        if project is not None and not os.path.isdir(project):
            raise SithError("project directory not found: %s" % project)
        if cmd == "env":
            apply_config(os.path.abspath(project) if project else os.getcwd(), cli_settings)
            result = env_command(args, project)
            sys.stdout.write(json.dumps(result, separators=(",", ":")) + "\n")
            sys.stdout.flush()
            return 0
        if ns_file is not None:
            CONFIG["namespaces"] = load_namespaces(ns_file)
        scope_mode = "file"
        if cmd == "references":
            sm = take_option(args, ("--scope",))
            if sm is not None:
                if sm not in ("file", "project"):
                    raise SithError("invalid scope: %r (expected file or project)" % sm)
                scope_mode = sm
        new_name = until = None
        if cmd == "rename":
            new_name = take_option(args, ("--new-name",))
            if new_name is None:
                raise SithError("missing --new-name")
        elif cmd in ("extract-variable", "extract-function"):
            new_name = take_option(args, ("--name",))
            until = take_option(args, ("--until",))
            if new_name is None:
                raise SithError("missing --name")
            if until is None:
                raise SithError("missing --until")
        if project is not None and not os.path.isdir(project):
            raise SithError("project directory not found: %s" % project)
        flags = FLAGS.get(cmd, ())
        present = set(a for a in args if a in flags)
        rest = [a for a in args if a not in flags]
        nargs = {"search": 1, "names": 1, "errors": 1}.get(cmd, 3)
        if len(rest) != nargs:
            raise SithError(USAGE)
        if cmd == "search":
            root = os.path.abspath(project) if project else os.getcwd()
        else:
            root = os.path.abspath(project) if project else \
                os.path.dirname(os.path.abspath(rest[0]))
            CONFIG["file"] = os.path.abspath(rest[0])
        apply_config(root, cli_settings)
        # Avoid importing modules from this tool's own directory.
        here = os.path.dirname(os.path.abspath(__file__))
        sys.path[:] = [p for p in sys.path
                       if os.path.abspath(p or os.getcwd()) != here]
        old_limit = sys.getrecursionlimit()
        sys.setrecursionlimit(max(old_limit, 5000))
        if cmd == "search":
            result = {"definitions": search(rest[0], project)}
        elif cmd == "errors":
            text = read_source(rest[0])
            result = {"errors": syntax_errors(text)}
        elif cmd == "context":
            text = read_source(rest[0])
            result = {"context": context(rest[0], text, parse_int(rest[1], "line"),
                                         parse_int(rest[2], "column"))}
        elif cmd in REFACTOR_COMMANDS:
            path = rest[0]
            line = parse_int(rest[1], "line")
            col = parse_int(rest[2], "column")
            text = read_source(path)
            diff = "--diff" in present
            if cmd == "rename":
                result = rename(path, text, line, col, new_name, project, diff)
            elif cmd == "inline":
                result = inline(path, text, line, col, project, diff)
            elif cmd == "extract-variable":
                result = extract_variable(path, text, line, col, until, new_name,
                                          project, diff)
            else:
                result = extract_function(path, text, line, col, until, new_name,
                                          project, diff)
            if diff:
                sys.stdout.write(result)
                sys.stdout.flush()
                return 0
        else:
            path = rest[0]
            if cmd == "names":
                text = read_source(path)
                result = {"names": names(path, text, "--all-scopes" in present, project)}
            else:
                line = parse_int(rest[1], "line")
                col = parse_int(rest[2], "column")
                text = read_source(path)
                if cmd == "complete":
                    result = {"completions": complete(path, text, line, col,
                                                      "--fuzzy" in present, project)}
                elif cmd == "signatures":
                    result = {"signatures": signatures(path, text, line, col, project)}
                elif cmd == "references":
                    result = {"references": references(path, text, line, col, scope_mode,
                                                       project)}
                else:
                    result = {"definitions": navigate(path, text, line, col, cmd, project,
                                                      "--follow-imports" in present)}
    except SithError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    out = json.dumps(result, separators=(",", ":"))
    sys.stdout.write(out + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
