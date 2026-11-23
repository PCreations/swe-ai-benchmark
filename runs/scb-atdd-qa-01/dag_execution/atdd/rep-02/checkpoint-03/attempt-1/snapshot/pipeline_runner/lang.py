"""Tokenizer and parser for the expression language used in params,
success and requires blocks."""
import re
from dataclasses import dataclass, field

from .errors import PipeSyntaxError

OPS = [
    "==", "!=", "<=", ">=", "&&", "||", "++", "--", "+=", "-=", "*=", "/=", "%=",
    "+", "-", "*", "/", "%", "<", ">", "=", "!", "(", ")", "{", "}", "[", "]",
    ",", ";", ":", ".",
]

ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "\\": "\\", '"': '"', "'": "'"}


@dataclass
class Tok:
    kind: str  # NUM, STR, IDENT, VAR, ENV, OP, EOF
    value: object
    line: int


def tokenize(text, line_offset=0):
    toks = []
    i = 0
    n = len(text)
    line = 1 + line_offset
    while i < n:
        c = text[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c.isspace():
            i += 1
            continue
        if text.startswith("//", i) or c == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            if j < 0:
                raise PipeSyntaxError(f"unterminated comment at line {line}")
            line += text.count("\n", i, j)
            i = j + 2
            continue
        if c.isdigit():
            m = re.match(r"\d+(\.\d*)?([eE][+-]?\d+)?", text[i:])
            s = m.group(0)
            val = float(s) if ("." in s or "e" in s or "E" in s) else int(s)
            toks.append(Tok("NUM", val, line))
            i += len(s)
            continue
        if c.isalpha() or c == "_":
            m = re.match(r"[A-Za-z_][A-Za-z0-9_]*", text[i:])
            toks.append(Tok("IDENT", m.group(0), line))
            i += len(m.group(0))
            continue
        if c in "\"'":
            q = c
            i += 1
            buf = []
            while True:
                if i >= n:
                    raise PipeSyntaxError(f"unterminated string at line {line}")
                ch = text[i]
                if ch == "\\" and i + 1 < n:
                    nxt = text[i + 1]
                    if nxt == "$":
                        buf.append("\\$")
                    else:
                        buf.append(ESCAPES.get(nxt, nxt))
                    i += 2
                    continue
                if ch == q:
                    i += 1
                    break
                if ch == "\n":
                    line += 1
                buf.append(ch)
                i += 1
            toks.append(Tok("STR", "".join(buf), line))
            continue
        if c == "$":
            if i + 1 < n and text[i + 1] == "{":
                j = text.find("}", i + 2)
                if j < 0:
                    raise PipeSyntaxError(f"unterminated ${{ at line {line}")
                toks.append(Tok("VAR", text[i + 2:j].strip(), line))
                i = j + 1
                continue
            m = re.match(r"\$([A-Za-z_][A-Za-z0-9_]*)", text[i:])
            if not m:
                raise PipeSyntaxError(f"invalid '$' at line {line}")
            toks.append(Tok("ENV", m.group(1), line))
            i += len(m.group(0))
            continue
        for op in OPS:
            if text.startswith(op, i):
                toks.append(Tok("OP", op, line))
                i += len(op)
                break
        else:
            raise PipeSyntaxError(f"unexpected character {c!r} at line {line}")
    toks.append(Tok("EOF", None, line))
    return toks


# ---------------------------------------------------------------- AST
# Expressions are tuples: ("num", v), ("str", s), ("bool", b), ("list", [..]),
# ("var", name), ("dvar", content) for ${...}, ("env", name), ("special", name)
# ("unary", op, e), ("bin", op, a, b), ("call", name, args, kwargs),
# ("index", e, idx)
# Statements: ("decl", type, name, expr|None), ("assign", target, op, expr),
# ("incdec", target, op), ("if", [(cond, body)], else_body|None),
# ("for", init, cond, step, body), ("while", cond, body), ("break",),
# ("continue",), ("return", expr|None), ("expr", expr)

TYPE_NAMES = {"int", "float", "string", "bool", "list"}
ASSIGN_OPS = {"=", "+=", "-=", "*=", "/=", "%="}


class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.pos = 0

    # helpers
    def peek(self, k=0):
        return self.toks[min(self.pos + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.pos]
        if t.kind != "EOF":
            self.pos += 1
        return t

    def at(self, kind, value=None, k=0):
        t = self.peek(k)
        return t.kind == kind and (value is None or t.value == value)

    def at_op(self, value, k=0):
        return self.at("OP", value, k)

    def accept_op(self, value):
        if self.at_op(value):
            self.next()
            return True
        return False

    def expect_op(self, value):
        t = self.next()
        if t.kind != "OP" or t.value != value:
            raise PipeSyntaxError(f"expected '{value}' but got {t.value!r} at line {t.line}")
        return t

    def expect_ident(self):
        t = self.next()
        if t.kind != "IDENT":
            raise PipeSyntaxError(f"expected identifier but got {t.value!r} at line {t.line}")
        return t.value

    def at_eof(self):
        return self.peek().kind == "EOF"

    # types
    def parse_type(self):
        name = self.expect_ident()
        if name not in TYPE_NAMES:
            raise PipeSyntaxError(f"unknown type {name!r}")
        if name == "list":
            self.expect_op("[")
            inner = self.parse_type()
            self.expect_op("]")
            return ("list", inner)
        return name

    # statements
    def parse_block(self):
        self.expect_op("{")
        stmts = []
        while not self.at_op("}"):
            if self.at_eof():
                raise PipeSyntaxError("unterminated block")
            stmts.append(self.parse_statement())
        self.expect_op("}")
        return stmts

    def parse_statements_until_eof(self):
        stmts = []
        while not self.at_eof():
            stmts.append(self.parse_statement())
        return stmts

    def is_decl(self):
        t = self.peek()
        if t.kind != "IDENT" or t.value not in TYPE_NAMES:
            return False
        if t.value == "list":
            return self.at_op("[", 1)
        return self.at("IDENT", None, 1)

    def is_cached_decl(self):
        return (self.at("IDENT") and self.at("IDENT", None, 1) and self.at_op("=", 2)
                and self.at("IDENT", "CachedTask", 3) and self.at_op("(", 4))

    def parse_cached_decl(self):
        """<task> <var> = CachedTask(opt=value, a.b=value, c={k: v}, ...)"""
        task = self.expect_ident()
        var = self.expect_ident()
        self.expect_op("=")
        self.expect_ident()
        self.expect_op("(")
        overrides = []
        while not self.at_op(")"):
            path = [self.expect_ident()]
            while self.accept_op("."):
                path.append(self.expect_ident())
            self.expect_op("=")
            if any(p == path for p, _ in overrides):
                raise PipeSyntaxError(f"duplicate CachedTask option {'.'.join(path)!r}")
            overrides.append((path, self.parse_option_value()))
            if not self.accept_op(","):
                break
        self.expect_op(")")
        return ("cached_decl", task, var, overrides)

    def parse_option_value(self):
        if self.at_op("{"):
            self.next()
            items = []
            while not self.at_op("}"):
                t = self.next()
                if t.kind not in ("IDENT", "STR"):
                    raise PipeSyntaxError(f"expected key but got {t.value!r} at line {t.line}")
                if not self.accept_op(":"):
                    self.expect_op("=")
                items.append((t.value, self.parse_option_value()))
                if not (self.accept_op(",") or self.accept_op(";")):
                    break
            self.expect_op("}")
            return ("dict", items)
        return self.parse_expr()

    def parse_simple(self):
        """decl / assignment / incdec / expression (no trailing ';')."""
        if self.is_cached_decl():
            return self.parse_cached_decl()
        if self.is_decl():
            typ = self.parse_type()
            name = self.expect_ident()
            expr = None
            if self.accept_op("="):
                expr = self.parse_expr()
            return ("decl", typ, name, expr)
        if self.at("IDENT"):
            # possible assignment target: IDENT ([expr])*
            save = self.pos
            name = self.next().value
            target = ("var", name)
            try:
                while self.at_op("["):
                    self.next()
                    idx = self.parse_expr()
                    self.expect_op("]")
                    target = ("index", target, idx)
            except PipeSyntaxError:
                self.pos = save
            else:
                t = self.peek()
                if t.kind == "OP" and t.value in ASSIGN_OPS:
                    self.next()
                    return ("assign", target, t.value, self.parse_expr())
                if t.kind == "OP" and t.value in ("++", "--"):
                    self.next()
                    return ("incdec", target, t.value)
            self.pos = save
        if self.at_op("++") or self.at_op("--"):
            op = self.next().value
            name = self.expect_ident()
            return ("incdec", ("var", name), op)
        return ("expr", self.parse_expr())

    def parse_statement(self):
        t = self.peek()
        if t.kind == "OP" and t.value == ";":
            self.next()
            return ("nop",)
        if t.kind == "IDENT":
            kw = t.value
            if kw == "if":
                return self.parse_if()
            if kw == "while":
                self.next()
                self.expect_op("(")
                cond = self.parse_expr()
                self.expect_op(")")
                body = self.parse_block()
                return ("while", cond, body)
            if kw == "for":
                return self.parse_for()
            if kw == "break":
                self.next()
                self.accept_op(";")
                return ("break",)
            if kw == "continue":
                self.next()
                self.accept_op(";")
                return ("continue",)
            if kw == "return":
                self.next()
                expr = None
                if not (self.at_op(";") or self.at_op("}") or self.at_eof()):
                    expr = self.parse_expr()
                self.accept_op(";")
                return ("return", expr)
        st = self.parse_simple()
        self.accept_op(";")
        return st

    def parse_if(self):
        self.next()  # if
        branches = []
        self.expect_op("(")
        cond = self.parse_expr()
        self.expect_op(")")
        branches.append((cond, self.parse_block()))
        else_body = None
        while True:
            if self.at("IDENT", "elif") or (self.at("IDENT", "else") and self.at("IDENT", "if", 1)):
                if self.at("IDENT", "else"):
                    self.next()
                self.next()
                self.expect_op("(")
                c = self.parse_expr()
                self.expect_op(")")
                branches.append((c, self.parse_block()))
                continue
            if self.at("IDENT", "else"):
                self.next()
                else_body = self.parse_block()
            break
        return ("if", branches, else_body)

    def parse_for(self):
        self.next()  # for
        if self.at_op("("):
            close = ")"
        elif self.at_op("{"):
            close = "}"
        else:
            raise PipeSyntaxError(f"expected '(' after for at line {self.peek().line}")
        self.next()
        init = None if self.at_op(";") else self.parse_simple()
        self.expect_op(";")
        cond = None if self.at_op(";") else self.parse_expr()
        self.expect_op(";")
        step = None if self.at_op(close) else self.parse_simple()
        self.expect_op(close)
        self.accept_op(";")
        body = self.parse_block()
        return ("for", init, cond, step, body)

    # expressions
    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        left = self.parse_and()
        while self.at_op("||") or self.at("IDENT", "or"):
            self.next()
            left = ("bin", "||", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_eq()
        while self.at_op("&&") or self.at("IDENT", "and"):
            self.next()
            left = ("bin", "&&", left, self.parse_eq())
        return left

    def parse_eq(self):
        left = self.parse_cmp()
        while self.at_op("==") or self.at_op("!="):
            op = self.next().value
            left = ("bin", op, left, self.parse_cmp())
        return left

    def parse_cmp(self):
        left = self.parse_concat()
        while any(self.at_op(o) for o in ("<", ">", "<=", ">=")):
            op = self.next().value
            left = ("bin", op, left, self.parse_concat())
        return left

    def parse_concat(self):
        left = self.parse_add()
        while self.at_op("%"):
            self.next()
            left = ("bin", "%", left, self.parse_add())
        return left

    def parse_add(self):
        left = self.parse_mul()
        while self.at_op("+") or self.at_op("-"):
            op = self.next().value
            left = ("bin", op, left, self.parse_mul())
        return left

    def parse_mul(self):
        left = self.parse_unary()
        while self.at_op("*") or self.at_op("/"):
            op = self.next().value
            left = ("bin", op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.at_op("!") or self.at("IDENT", "not"):
            self.next()
            return ("unary", "!", self.parse_unary())
        if self.at_op("-"):
            self.next()
            return ("unary", "-", self.parse_unary())
        if self.at_op("+"):
            self.next()
            return self.parse_unary()
        return self.parse_postfix()

    def parse_postfix(self):
        e = self.parse_primary()
        while self.at_op("["):
            self.next()
            idx = self.parse_expr()
            self.expect_op("]")
            e = ("index", e, idx)
        return e

    def parse_args(self):
        self.expect_op("(")
        args, kwargs = [], []
        while not self.at_op(")"):
            if self.at("IDENT") and self.at_op("=", 1):
                name = self.next().value
                self.next()
                if any(k == name for k, _ in kwargs):
                    raise PipeSyntaxError(f"duplicate keyword argument {name!r}")
                kwargs.append((name, self.parse_expr()))
            else:
                if kwargs:
                    raise PipeSyntaxError("positional argument follows keyword argument")
                args.append(self.parse_expr())
            if not self.accept_op(","):
                break
        self.expect_op(")")
        return args, kwargs

    def parse_primary(self):
        t = self.peek()
        if t.kind == "NUM":
            self.next()
            return ("num", t.value)
        if t.kind == "STR":
            self.next()
            return ("str", t.value)
        if t.kind == "VAR":
            self.next()
            return ("dvar", t.value)
        if t.kind == "ENV":
            self.next()
            return ("env", t.value)
        if t.kind == "OP" and t.value == "(":
            self.next()
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if t.kind == "OP" and t.value == "[":
            self.next()
            items = []
            while not self.at_op("]"):
                items.append(self.parse_expr())
                if not self.accept_op(","):
                    break
            self.expect_op("]")
            return ("list", items)
        if t.kind == "IDENT":
            self.next()
            name = t.value
            if name in ("TRUE", "true", "True"):
                return ("bool", True)
            if name in ("FALSE", "false", "False"):
                return ("bool", False)
            if name == "exit" and self.at("IDENT", "code"):
                self.next()
                return ("special", "exit_code")
            if self.at_op("("):
                args, kwargs = self.parse_args()
                return ("call", name, args, kwargs)
            if name in ("stdout", "stderr", "exit_code"):
                return ("special", name)
            return ("var", name)
        raise PipeSyntaxError(f"unexpected token {t.value!r} at line {t.line}")


def parse_statements(text, line_offset=0):
    p = Parser(tokenize(text, line_offset))
    return p.parse_statements_until_eof()


def parse_single_expr(text):
    p = Parser(tokenize(text))
    e = p.parse_expr()
    p.accept_op(";")
    if not p.at_eof():
        raise PipeSyntaxError(f"unexpected trailing input {p.peek().value!r}")
    return e


def contains_return(stmts):
    for s in stmts:
        k = s[0]
        if k == "return":
            return True
        if k == "if":
            if any(contains_return(b) for _, b in s[1]) or (s[2] and contains_return(s[2])):
                return True
        if k in ("for",) and contains_return(s[4]):
            return True
        if k == "while" and contains_return(s[2]):
            return True
    return False


def walk_stmts(stmts):
    """Yield every statement (recursively)."""
    for s in stmts:
        yield s
        k = s[0]
        if k == "if":
            for _, b in s[1]:
                yield from walk_stmts(b)
            yield from walk_stmts(s[2] or [])
        elif k == "for":
            yield from walk_stmts([x for x in (s[1], s[3]) if x])
            yield from walk_stmts(s[4])
        elif k == "while":
            yield from walk_stmts(s[2])


def walk_exprs(stmts):
    """Yield every expression node in statements (recursively)."""
    def ex(e):
        if not isinstance(e, tuple):
            return
        yield e
        k = e[0]
        if k == "unary":
            yield from ex(e[2])
        elif k == "bin":
            yield from ex(e[2])
            yield from ex(e[3])
        elif k == "call":
            for a in e[2]:
                yield from ex(a)
            for _, a in e[3]:
                yield from ex(a)
        elif k == "index":
            yield from ex(e[1])
            yield from ex(e[2])
        elif k == "list":
            for a in e[1]:
                yield from ex(a)
        elif k == "dict":
            for _, a in e[1]:
                yield from ex(a)

    def st(s):
        k = s[0]
        if k == "decl" and s[3] is not None:
            yield from ex(s[3])
        elif k == "assign":
            yield from ex(s[1])
            yield from ex(s[3])
        elif k in ("expr",):
            yield from ex(s[1])
        elif k == "cached_decl":
            for _, a in s[3]:
                yield from ex(a)
        elif k == "return" and s[1] is not None:
            yield from ex(s[1])
        elif k == "if":
            for c, b in s[1]:
                yield from ex(c)
                for x in b:
                    yield from st(x)
            for x in s[2] or []:
                yield from st(x)
        elif k == "for":
            for part in (s[1], s[3]):
                if part:
                    yield from st(part)
            if s[2]:
                yield from ex(s[2])
            for x in s[4]:
                yield from st(x)
        elif k == "while":
            yield from ex(s[1])
            for x in s[2]:
                yield from st(x)

    for s in stmts:
        yield from st(s)


@dataclass
class Param:
    name: str
    type: object
    default_expr: object = None
    has_default: bool = False
    default: object = None


def parse_params(text, line_offset=0):
    p = Parser(tokenize(text, line_offset))
    params = []
    seen_default = False
    while not p.at_eof():
        if p.accept_op(";") or p.accept_op(","):
            continue
        name = p.expect_ident()
        p.expect_op(":")
        typ = p.parse_type()
        prm = Param(name, typ)
        if p.accept_op("="):
            prm.default_expr = p.parse_expr()
            prm.has_default = True
            seen_default = True
        elif seen_default:
            raise PipeSyntaxError(f"parameter {name!r} without default follows parameter with default")
        if any(x.name == name for x in params):
            raise PipeSyntaxError(f"duplicate parameter {name!r}")
        params.append(prm)
        if not (p.accept_op(";") or p.accept_op(",") or p.at_eof() or p.at("IDENT")):
            raise PipeSyntaxError(f"unexpected token {p.peek().value!r} in params")
    return params


def parse_success(text, line_offset=0):
    p = Parser(tokenize(text, line_offset))
    criteria = []
    while not p.at_eof():
        if p.accept_op(";") or p.accept_op(","):
            continue
        t = p.next()
        if t.kind not in ("IDENT", "STR"):
            raise PipeSyntaxError(f"expected success criterion name at line {t.line}")
        name = t.value
        p.expect_op(":")
        if p.at_op("{"):
            body = p.parse_block()
            # a block consisting of a single expression acts as that expression
            if len(body) == 1 and body[0][0] == "expr":
                criteria.append((name, "expr", body[0][1]))
            else:
                if not contains_return(body):
                    raise PipeSyntaxError(f"multiline success criterion {name!r} has no return")
                criteria.append((name, "block", body))
        else:
            criteria.append((name, "expr", p.parse_expr()))
        p.accept_op(";")
    return criteria
