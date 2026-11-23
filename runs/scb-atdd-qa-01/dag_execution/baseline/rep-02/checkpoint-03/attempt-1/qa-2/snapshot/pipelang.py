"""Parsing of .pipe files and the expression language."""
from __future__ import annotations

import re
import textwrap


class PipeError(Exception):
    """kind is 'SYNTAX_ERROR' or 'INVALID_PIPE'."""

    def __init__(self, kind, msg):
        super().__init__(msg)
        self.kind = kind
        self.msg = msg


def syntax(msg):
    return PipeError("SYNTAX_ERROR", msg)


def invalid(msg):
    return PipeError("INVALID_PIPE", msg)


TYPE_NAMES = ("string", "int", "float", "bool", "list")
DOLLAR_SENTINEL = "\x00"

# ---------------------------------------------------------------------------
# Lexer for the expression / params language
# ---------------------------------------------------------------------------

OPS = ["++", "--", "+=", "-=", "*=", "/=", "%=", "==", "!=", "<=", ">=", "&&", "||", "**",
       "+", "-", "*", "/", "%", "<", ">", "=", "!", "(", ")", "{", "}", "[", "]", ",", ";", ":", "."]

NUM_RE = re.compile(r"(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?")
NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "\\": "\\", '"': '"', "'": "'",
           "$": DOLLAR_SENTINEL}


class Tok:
    __slots__ = ("kind", "val", "extra")

    def __init__(self, kind, val, extra=None):
        self.kind = kind
        self.val = val
        self.extra = extra

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.val)


def tokenize(src):
    toks = []
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        if c in " \t\r\n":
            i += 1
            continue
        if src.startswith("//", i) or c == "#":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            if j < 0:
                raise syntax("unterminated comment")
            i = j + 2
            continue
        if c in "\"'":
            q = c
            i += 1
            buf = []
            while True:
                if i >= n:
                    raise syntax("unterminated string literal")
                ch = src[i]
                if ch == "\\":
                    if i + 1 >= n:
                        raise syntax("unterminated string literal")
                    nx = src[i + 1]
                    if nx in ESCAPES:
                        buf.append(ESCAPES[nx])
                    else:
                        buf.append("\\" + nx)
                    i += 2
                    continue
                if ch == q:
                    i += 1
                    break
                buf.append(ch)
                i += 1
            toks.append(Tok("str", "".join(buf), q == '"'))
            continue
        if c == "$":
            if src.startswith("${", i):
                j = src.find("}", i)
                if j < 0:
                    raise syntax("unterminated ${")
                toks.append(Tok("dref", src[i + 2:j].strip()))
                i = j + 1
                continue
            m = NAME_RE.match(src, i + 1)
            if not m:
                raise syntax("invalid '$' usage")
            toks.append(Tok("env", m.group(0)))
            i = m.end()
            continue
        if c.isdigit() or (c == "." and i + 1 < n and src[i + 1].isdigit()):
            m = NUM_RE.match(src, i)
            txt = m.group(0)
            if NAME_RE.match(src, m.end()):
                raise syntax("invalid number literal %r" % src[i:m.end() + 1])
            if "." in txt or "e" in txt.lower():
                toks.append(Tok("num", float(txt)))
            else:
                toks.append(Tok("num", int(txt)))
            i = m.end()
            continue
        m = NAME_RE.match(src, i)
        if m:
            toks.append(Tok("name", m.group(0)))
            i = m.end()
            continue
        for op in OPS:
            if src.startswith(op, i):
                toks.append(Tok("op", op))
                i += len(op)
                break
        else:
            raise syntax("unexpected character %r" % c)
    toks.append(Tok("eof", None))
    return toks


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

ASSIGN_OPS = ("=", "+=", "-=", "*=", "/=", "%=")


class Parser:
    def __init__(self, src):
        self.toks = tokenize(src)
        self.p = 0

    # helpers
    def peek(self, k=0):
        return self.toks[min(self.p + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.p]
        if t.kind != "eof":
            self.p += 1
        return t

    def is_op(self, v, k=0):
        t = self.peek(k)
        return t.kind == "op" and t.val == v

    def is_name(self, v, k=0):
        t = self.peek(k)
        return t.kind == "name" and t.val == v

    def accept_op(self, v):
        if self.is_op(v):
            self.p += 1
            return True
        return False

    def expect_op(self, v):
        t = self.next()
        if not (t.kind == "op" and t.val == v):
            raise syntax("expected %r but found %r" % (v, t.val))
        return t

    def expect_name(self):
        t = self.next()
        if t.kind != "name":
            raise syntax("expected identifier but found %r" % (t.val,))
        return t.val

    def at_eof(self):
        return self.peek().kind == "eof"

    # types
    def parse_type(self):
        name = self.expect_name()
        if name not in TYPE_NAMES:
            raise syntax("unknown type %r" % name)
        if name == "list":
            self.expect_op("[")
            inner = self.parse_type()
            self.expect_op("]")
            return ("list", inner)
        return (name,)

    def looks_like_decl(self):
        t = self.peek()
        if t.kind != "name" or t.val not in TYPE_NAMES:
            return False
        if t.val == "list":
            return self.is_op("[", 1)
        return self.peek(1).kind == "name"

    # params block
    def parse_params(self):
        params = []
        seen = set()
        had_default = False
        while not self.at_eof():
            if self.accept_op(";") or self.accept_op(","):
                continue
            name = self.expect_name()
            if name in seen:
                raise syntax("duplicate parameter %r" % name)
            seen.add(name)
            self.expect_op(":")
            typ = self.parse_type()
            default = None
            if self.accept_op("="):
                default = self.parse_expr()
                had_default = True
            elif had_default:
                raise syntax("parameter %r without default follows parameter with default" % name)
            params.append((name, typ, default))
            if not (self.accept_op(";") or self.accept_op(",")):
                if not self.at_eof() and self.peek().kind != "name":
                    raise syntax("unexpected token %r in params" % (self.peek().val,))
        return params

    # success block
    def parse_success(self):
        crit = []
        seen = set()
        while not self.at_eof():
            if self.accept_op(";") or self.accept_op(","):
                continue
            name = self.expect_name()
            if name in seen:
                raise syntax("duplicate success criteria %r" % name)
            seen.add(name)
            self.expect_op(":")
            if self.is_op("{"):
                body = self.parse_block()
                if not has_return(body):
                    raise syntax("multiline success criteria %r must have a return" % name)
                crit.append((name, "block", body))
            else:
                e = self.parse_expr()
                crit.append((name, "expr", e))
            self.accept_op(";")
        return crit

    def parse_program(self):
        stmts = []
        while not self.at_eof():
            s = self.parse_stmt()
            if s is not None:
                stmts.append(s)
        return stmts

    def parse_block(self):
        if self.is_op("{"):
            self.next()
            stmts = []
            while not self.is_op("}"):
                if self.at_eof():
                    raise syntax("unterminated block")
                s = self.parse_stmt()
                if s is not None:
                    stmts.append(s)
            self.next()
            return stmts
        s = self.parse_stmt()
        return [s] if s is not None else []

    def parse_stmt(self):
        t = self.peek()
        if t.kind == "op" and t.val == ";":
            self.next()
            return None
        if t.kind == "op" and t.val == "{":
            return ("block", self.parse_block())
        if t.kind == "name":
            kw = t.val
            if kw == "if":
                return self.parse_if()
            if kw == "for":
                return self.parse_for()
            if kw == "while":
                self.next()
                cond = self.parse_expr()
                body = self.parse_block()
                return ("while", cond, body)
            if kw in ("break", "continue"):
                self.next()
                self.accept_op(";")
                return (kw,)
            if kw == "return":
                self.next()
                if self.is_op(";") or self.is_op("}") or self.at_eof():
                    self.accept_op(";")
                    return ("return", None)
                e = self.parse_expr()
                self.accept_op(";")
                return ("return", e)
            if kw in ("elif", "else"):
                raise syntax("%r without if" % kw)
        s = self.parse_simple()
        self.accept_op(";")
        return s

    def looks_like_cached_decl(self):
        return (self.peek().kind == "name" and self.peek(1).kind == "name"
                and self.is_op("=", 2) and self.is_name("CachedTask", 3)
                and self.is_op("(", 4))

    def parse_cached_decl(self):
        task_name = self.expect_name()
        var = self.expect_name()
        self.expect_op("=")
        self.expect_name()  # CachedTask
        self.expect_op("(")
        overrides = []
        while not self.is_op(")"):
            if self.at_eof():
                raise syntax("unterminated CachedTask(...)")
            t = self.next()
            if t.kind not in ("name", "str"):
                raise syntax("expected cache option name in CachedTask but found %r" % (t.val,))
            path = [t.val]
            while self.accept_op("."):
                path.append(self.expect_name())
            if not (self.accept_op("=") or self.accept_op(":")):
                raise syntax("expected '=' after CachedTask option %r" % ".".join(path))
            if self.is_op("{") or self.is_op("["):
                overrides.append((tuple(path), "const", _cache_value(self)))
            else:
                overrides.append((tuple(path), "ast", self.parse_expr()))
            if not self.accept_op(","):
                break
        self.expect_op(")")
        return ("cached", task_name, var, overrides)

    def parse_simple(self):
        if self.looks_like_cached_decl():
            return self.parse_cached_decl()
        if self.looks_like_decl():
            typ = self.parse_type()
            name = self.expect_name()
            if self.accept_op("="):
                e = self.parse_expr()
            else:
                e = None
            return ("decl", typ, name, e)
        if self.is_op("++") or self.is_op("--"):
            op = self.next().val
            target = self.parse_postfix()
            if target[0] not in ("var", "idx"):
                raise syntax("invalid increment target")
            return ("incr", target, 1 if op == "++" else -1)
        e = self.parse_expr()
        t = self.peek()
        if t.kind == "op" and t.val in ASSIGN_OPS:
            if e[0] not in ("var", "idx"):
                raise syntax("invalid assignment target")
            self.next()
            rhs = self.parse_expr()
            return ("assign", e, t.val, rhs)
        if t.kind == "op" and t.val in ("++", "--"):
            if e[0] not in ("var", "idx"):
                raise syntax("invalid increment target")
            self.next()
            return ("incr", e, 1 if t.val == "++" else -1)
        return ("expr", e)

    def parse_if(self):
        self.next()  # if
        branches = []
        cond = self.parse_expr()
        body = self.parse_block()
        branches.append((cond, body))
        els = None
        while True:
            if self.is_name("elif"):
                self.next()
                cond = self.parse_expr()
                branches.append((cond, self.parse_block()))
                continue
            if self.is_name("else"):
                self.next()
                if self.is_name("if"):
                    self.next()
                    cond = self.parse_expr()
                    branches.append((cond, self.parse_block()))
                    continue
                els = self.parse_block()
            break
        return ("if", branches, els)

    def parse_for(self):
        self.next()  # for
        if self.is_op("("):
            closer = ")"
        elif self.is_op("{"):
            closer = "}"
        else:
            raise syntax("expected '(' after for")
        self.next()
        # for-in form
        k = 0
        typ = None
        if self.looks_like_decl():
            save = self.p
            typ = self.parse_type()
            if self.peek().kind == "name" and self.is_name("in", 1):
                name = self.next().val
                self.next()
                it = self.parse_expr()
                self.expect_op(closer)
                self.accept_op(";")
                return ("forin", typ, name, it, self.parse_block())
            self.p = save
        if self.peek().kind == "name" and self.is_name("in", 1):
            name = self.next().val
            self.next()
            it = self.parse_expr()
            self.expect_op(closer)
            self.accept_op(";")
            return ("forin", None, name, it, self.parse_block())
        del k, typ
        init = None if self.is_op(";") else self.parse_simple()
        self.expect_op(";")
        cond = None if self.is_op(";") else self.parse_expr()
        self.expect_op(";")
        update = None if self.is_op(closer) else self.parse_simple()
        self.expect_op(closer)
        self.accept_op(";")
        body = self.parse_block()
        return ("for", init, cond, update, body)

    # expressions (precedence climbing)
    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        left = self.parse_and()
        while self.is_op("||") or self.is_name("or"):
            self.next()
            left = ("or", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_cmp()
        while self.is_op("&&") or self.is_name("and"):
            self.next()
            left = ("and", left, self.parse_cmp())
        return left

    def parse_cmp(self):
        left = self.parse_concat()
        while True:
            t = self.peek()
            if t.kind == "op" and t.val in ("==", "!=", "<", "<=", ">", ">="):
                self.next()
                left = ("bin", t.val, left, self.parse_concat())
            else:
                return left

    def parse_concat(self):
        left = self.parse_add()
        while self.is_op("%"):
            self.next()
            left = ("bin", "%", left, self.parse_add())
        return left

    def parse_add(self):
        left = self.parse_mul()
        while True:
            t = self.peek()
            if t.kind == "op" and t.val in ("+", "-"):
                self.next()
                left = ("bin", t.val, left, self.parse_mul())
            else:
                return left

    def parse_mul(self):
        left = self.parse_unary()
        while True:
            t = self.peek()
            if t.kind == "op" and t.val in ("*", "/"):
                self.next()
                left = ("bin", t.val, left, self.parse_unary())
            else:
                return left

    def parse_unary(self):
        t = self.peek()
        if t.kind == "op" and t.val in ("!", "-", "+"):
            self.next()
            return ("un", t.val, self.parse_unary())
        if t.kind == "name" and t.val == "not":
            self.next()
            return ("un", "!", self.parse_unary())
        return self.parse_pow()

    def parse_pow(self):
        base = self.parse_postfix()
        if self.is_op("**"):
            self.next()
            return ("bin", "**", base, self.parse_unary())
        return base

    def parse_postfix(self):
        e = self.parse_primary()
        while True:
            if self.is_op("["):
                self.next()
                idx = self.parse_expr()
                self.expect_op("]")
                e = ("idx", e, idx)
            elif self.is_op("(") and e[0] == "var":
                self.next()
                args, kwargs = [], []
                while not self.is_op(")"):
                    if self.peek().kind == "name" and self.is_op("=", 1):
                        k = self.next().val
                        self.next()
                        kwargs.append((k, self.parse_expr()))
                    else:
                        if kwargs:
                            raise syntax("positional argument after keyword argument")
                        args.append(self.parse_expr())
                    if not self.accept_op(","):
                        break
                self.expect_op(")")
                e = ("call", e[1], args, kwargs)
            else:
                return e

    def parse_primary(self):
        t = self.next()
        if t.kind == "num":
            return ("lit", t.val)
        if t.kind == "str":
            return ("str", t.val, t.extra)
        if t.kind == "dref":
            return ("dref", t.val)
        if t.kind == "env":
            return ("env", t.val)
        if t.kind == "name":
            if t.val in ("TRUE", "true", "True"):
                return ("lit", True)
            if t.val in ("FALSE", "false", "False"):
                return ("lit", False)
            if t.val in ("if", "for", "while", "elif", "else", "return", "break", "continue"):
                raise syntax("unexpected keyword %r" % t.val)
            return ("var", t.val)
        if t.kind == "op" and t.val == "(":
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if t.kind == "op" and t.val == "[":
            items = []
            while not self.is_op("]"):
                items.append(self.parse_expr())
                if not self.accept_op(","):
                    break
            self.expect_op("]")
            return ("list", items)
        raise syntax("unexpected token %r" % (t.val,))


def has_return(stmts):
    for s in stmts:
        k = s[0]
        if k == "return":
            return True
        if k == "block" and has_return(s[1]):
            return True
        if k == "if":
            for _, b in s[1]:
                if has_return(b):
                    return True
            if s[2] and has_return(s[2]):
                return True
        if k in ("while",) and has_return(s[2]):
            return True
        if k == "for" and has_return(s[4]):
            return True
        if k == "forin" and has_return(s[4]):
            return True
    return False


# ---------------------------------------------------------------------------
# Top-level .pipe file scanner
# ---------------------------------------------------------------------------

class Task:
    def __init__(self, name):
        self.name = name
        self.params = []      # list of (name, type, default_ast)
        self.defaults = {}    # name -> evaluated default
        self.run = None       # raw text
        self.success = []     # list of (name, kind, ast)
        self.requires = None  # list of stmts
        self.output = None    # raw string
        self.timeout = None
        self.inputs = None    # list of expr asts or None
        self.cache = None     # raw parsed dict or None
        self.fields = set()


FIELDS = ("params", "run", "success", "requires", "output", "timeout", "inputs", "cache")


class FileScanner:
    def __init__(self, text):
        self.s = text
        self.i = 0

    def skip_ws(self):
        s = self.s
        n = len(s)
        while self.i < n:
            c = s[self.i]
            if c in " \t\r\n":
                self.i += 1
            elif s.startswith("//", self.i) or c == "#":
                while self.i < n and s[self.i] != "\n":
                    self.i += 1
            elif s.startswith("/*", self.i):
                j = s.find("*/", self.i + 2)
                if j < 0:
                    raise syntax("unterminated comment")
                self.i = j + 2
            else:
                break

    def eof(self):
        self.skip_ws()
        return self.i >= len(self.s)

    def ident(self):
        self.skip_ws()
        m = NAME_RE.match(self.s, self.i)
        if not m:
            raise syntax("expected identifier at offset %d" % self.i)
        self.i = m.end()
        return m.group(0)

    def char(self, c):
        self.skip_ws()
        if self.i < len(self.s) and self.s[self.i] == c:
            self.i += 1
            return True
        return False

    def expect(self, c):
        if not self.char(c):
            got = self.s[self.i:self.i + 10] if self.i < len(self.s) else "EOF"
            raise syntax("expected %r near %r" % (c, got))

    def braced(self, shell=False):
        """Assumes current char is '{' (already checked). Returns inner text."""
        self.skip_ws()
        if self.i >= len(self.s) or self.s[self.i] != "{":
            raise syntax("expected '{'")
        s = self.s
        n = len(s)
        i = self.i + 1
        start = i
        depth = 1
        quote = None
        line_start = True
        while i < n:
            c = s[i]
            if quote:
                if c == "\\" and quote != "'":
                    i += 2
                    continue
                if c == "\\" and quote == "'" and not shell:
                    i += 2
                    continue
                if c == quote:
                    quote = None
                i += 1
                continue
            if c == "\\":
                i += 2
                continue
            if s.startswith("//", i) and (not shell or line_start or s[i - 1] in " \t"):
                while i < n and s[i] != "\n":
                    i += 1
                continue
            if c == "#" and (not shell and True or (line_start or s[i - 1] in " \t;")):
                if not shell or not s.startswith("#{", i):
                    while i < n and s[i] != "\n":
                        i += 1
                    continue
            if c in "\"'" or (shell and c == "`"):
                quote = c
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    self.i = i + 1
                    return s[start:i]
            if c == "\n":
                line_start = True
            elif c not in " \t":
                line_start = False
            i += 1
        raise syntax("unterminated '{' block")

    def bracketed(self):
        """Reads a '[ ... ]' list (quote aware); returns the inner text."""
        self.skip_ws()
        s = self.s
        n = len(s)
        if self.i >= n or s[self.i] != "[":
            raise syntax("expected '['")
        i = self.i + 1
        start = i
        depth = 1
        quote = None
        while i < n:
            c = s[i]
            if quote:
                if c == "\\":
                    i += 2
                    continue
                if c == quote:
                    quote = None
                i += 1
                continue
            if s.startswith("//", i) or c == "#":
                while i < n and s[i] != "\n":
                    i += 1
                continue
            if c in "\"'":
                quote = c
            elif c == "[":
                depth += 1
            elif c == "]":
                depth -= 1
                if depth == 0:
                    self.i = i + 1
                    return s[start:i]
            i += 1
        raise syntax("unterminated '[' list")

    def scalar(self):
        """Read a value for output/timeout: quoted string or bare text to EOL."""
        self.skip_ws()
        s = self.s
        if self.i < len(s) and s[self.i] in "\"'":
            q = s[self.i]
            i = self.i + 1
            buf = []
            while True:
                if i >= len(s) or s[i] == "\n":
                    raise syntax("unterminated string")
                if s[i] == "\\" and i + 1 < len(s):
                    nx = s[i + 1]
                    buf.append(ESCAPES.get(nx, "\\" + nx) if nx != "$" else "$")
                    i += 2
                    continue
                if s[i] == q:
                    break
                buf.append(s[i])
                i += 1
            self.i = i + 1
            self.char(";")
            return "".join(buf), True
        j = self.i
        depth = 0
        while j < len(s) and s[j] != "\n" and not s.startswith("//", j):
            if s.startswith("${", j):
                depth += 1
                j += 2
                continue
            if s[j] == "}":
                if depth == 0:
                    break
                depth -= 1
            elif s[j] == ";" and depth == 0:
                break
            j += 1
        val = s[self.i:j].strip()
        self.i = j
        self.char(";")
        if not val:
            raise syntax("missing value")
        return val, False


def strip_run_comments(text):
    lines = []
    for ln in text.split("\n"):
        if ln.strip().startswith("//"):
            continue
        lines.append(ln)
    body = "\n".join(lines)
    # strip leading/trailing blank lines then dedent
    body = textwrap.dedent(body).strip("\n")
    return body


def parse_pipeline(text):
    sc = FileScanner(text)
    tasks = {}
    order = []
    while not sc.eof():
        kw = sc.ident()
        if kw != "task":
            raise syntax("expected 'task' but found %r" % kw)
        name = sc.ident()
        task = Task(name)
        sc.expect("{")
        while True:
            if sc.char("}"):
                break
            if sc.eof():
                raise syntax("unterminated task %r" % name)
            key = sc.ident()
            if key not in FIELDS:
                raise syntax("unknown field %r in task %r" % (key, name))
            if key in task.fields:
                raise syntax("duplicate field %r in task %r" % (key, name))
            task.fields.add(key)
            sc.char(":")
            if key == "run":
                task.run = strip_run_comments(sc.braced(shell=True))
                sc.char(";")
            elif key == "params":
                task.params = Parser(sc.braced()).parse_params()
                sc.char(";")
            elif key == "success":
                task.success = Parser(sc.braced()).parse_success()
                sc.char(";")
            elif key == "requires":
                task.requires = Parser(sc.braced()).parse_program()
                sc.char(";")
            elif key == "output":
                val, _ = sc.scalar()
                task.output = val
            elif key == "inputs":
                task.inputs = parse_inputs(sc.bracketed())
                sc.char(";")
            elif key == "cache":
                task.cache = parse_cache_block(sc.braced())
                sc.char(";")
            elif key == "timeout":
                val, _ = sc.scalar()
                try:
                    t = float(val)
                except ValueError:
                    raise syntax("invalid timeout %r" % val)
                if t != t or t < 0:
                    raise syntax("invalid timeout %r" % val)
                task.timeout = t
        if "run" not in task.fields and "requires" not in task.fields:
            raise syntax("task %r must have a run or requires field" % name)
        if name in tasks:
            raise syntax("duplicate task %r" % name)
        tasks[name] = task
        order.append(name)
    return tasks


def parse_inputs(text):
    try:
        return _parse_inputs_strict(text)
    except PipeError:
        pass
    return _parse_inputs_lenient(text)


def _parse_inputs_strict(text):
    p = Parser(text)
    items = []
    while not p.at_eof():
        if p.accept_op(",") or p.accept_op(";"):
            continue
        items.append(p.parse_expr())
        if not (p.accept_op(",") or p.accept_op(";")) and not p.at_eof():
            raise syntax("expected ',' in inputs list")
    return items


def _split_input_chunks(text):
    chunks = []
    buf = []
    depth = 0
    quote = None
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if quote:
            buf.append(c)
            if c == "\\" and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        prev_ws = (not buf) or buf[-1] in " \t\r\n,"
        if prev_ws and (text.startswith("//", i) or c == "#"):
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c in "\"'":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif depth == 0 and c in ",;\n":
            chunks.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(c)
        i += 1
    chunks.append("".join(buf))
    return [c.strip() for c in chunks if c.strip()]


def _parse_inputs_lenient(text):
    items = []
    for chunk in _split_input_chunks(text):
        try:
            p = Parser(chunk)
            seq = [p.parse_expr()]
            while not p.at_eof():
                seq.append(p.parse_expr())
            if len(seq) > 1 and not all(x[0] == "str" for x in seq):
                raise syntax("trailing tokens")
            items.extend(seq)
            continue
        except PipeError:
            esc = chunk.replace("\\", "\\\\").replace('"', '\\"')
            try:
                e = Parser('"' + esc + '"').parse_expr()
            except PipeError:
                raise syntax("expected ',' in inputs list")
        items.append(e)
    return items


def parse_cache_block(text):
    p = Parser(text)
    return _cache_dict(p, None)


def _cache_value(p):
    t = p.peek()
    if t.kind == "op" and t.val == "{":
        p.next()
        return _cache_dict(p, "}")
    if t.kind == "op" and t.val == "[":
        p.next()
        items = []
        while not p.is_op("]"):
            if p.at_eof():
                raise syntax("unterminated list in cache block")
            items.append(_cache_value(p))
            if not p.accept_op(","):
                break
        p.expect_op("]")
        return items
    if t.kind == "op" and t.val == "-":
        p.next()
        v = p.next()
        if v.kind != "num":
            raise syntax("invalid value in cache block")
        return -v.val
    t = p.next()
    if t.kind == "num":
        return t.val
    if t.kind == "str":
        return t.val.replace(DOLLAR_SENTINEL, "$")
    if t.kind == "name":
        if t.val in ("true", "TRUE", "True"):
            return True
        if t.val in ("false", "FALSE", "False"):
            return False
        if t.val in ("null", "none", "None", "NULL"):
            return None
        return t.val
    raise syntax("invalid value %r in cache block" % (t.val,))


def _cache_dict(p, closer):
    out = {}
    while True:
        if closer is None and p.at_eof():
            break
        if closer is not None and p.is_op(closer):
            p.next()
            break
        if p.at_eof():
            raise syntax("unterminated '{' in cache block")
        if p.accept_op(",") or p.accept_op(";"):
            continue
        t = p.next()
        if t.kind not in ("name", "str"):
            raise syntax("expected key in cache block but found %r" % (t.val,))
        key = t.val
        if key in out:
            raise syntax("duplicate key %r in cache block" % key)
        p.expect_op(":")
        out[key] = _cache_value(p)
    return out
