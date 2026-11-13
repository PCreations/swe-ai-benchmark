"""Lexer and parser for the expression language used in requires/success/params.

AST nodes are tuples whose first element is the node kind.
Expressions:
  ('num', v) ('str', s) ('bool', b) ('list', [e]) ('ref', name) ('env', name)
  ('var', name) ('call', name, [args], [(kw, e)]) ('index', e, i)
  ('unary', op, e) ('bin', op, a, b)
Statements:
  ('decl', type, name, e|None) ('assign', name, op, e|None) ('expr', e)
  ('variant', base_task, name, [(path_list, value_node)])  -- CachedTask(...)
    value_node may be ('dict', [(key, node)]) for block literals
  ('if', [(cond, body)], else_body|None) ('for', init, cond, update, body)
  ('while', cond, body) ('return', e|None) ('break',) ('continue',)
Types: ('int',) ('float',) ('string',) ('bool',) ('list', inner)
"""
import re

from .errors import PipeSyntaxError

TOKEN_SPEC = [
    ("WS", r"\s+"),
    ("LCOMMENT", r"//[^\n]*"),
    ("BCOMMENT", r"/\*.*?\*/"),
    ("NUM", r"\d+\.\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?|\d+(?:[eE][+-]?\d+)?"),
    ("STR", r"\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'"),
    ("REF", r"\$\{[^}]*\}"),
    ("ENV", r"\$[A-Za-z_]\w*"),
    ("ID", r"[A-Za-z_]\w*"),
    ("OP", r"\+\+|--|\+=|-=|\*=|/=|==|!=|<=|>=|&&|\|\||[!<>+\-*/%=(){}\[\];,:.]"),
]
MASTER = re.compile("|".join(f"(?P<{n}>{p})" for n, p in TOKEN_SPEC), re.S)

ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0"}

BASE_TYPES = ("string", "int", "float", "bool")


def unescape(s):
    out = []
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            nxt = s[i + 1]
            out.append(ESCAPES.get(nxt, nxt))
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def tokenize(text):
    toks = []
    pos = 0
    n = len(text)
    while pos < n:
        m = MASTER.match(text, pos)
        if not m:
            raise PipeSyntaxError(f"unexpected character {text[pos]!r} at offset {pos}")
        kind = m.lastgroup
        val = m.group()
        pos = m.end()
        if kind in ("WS", "LCOMMENT", "BCOMMENT"):
            continue
        if kind == "STR":
            val = unescape(val[1:-1])
        elif kind == "REF":
            val = val[2:-1].strip()
        elif kind == "ENV":
            val = val[1:]
        elif kind == "NUM":
            if re.fullmatch(r"\d+", val):
                val = int(val)
            else:
                val = float(val)
        toks.append((kind, val, m.start()))
    return toks


EOF = ("EOF", None, -1)


class Parser:
    def __init__(self, text):
        self.toks = tokenize(text)
        self.i = 0

    # -- helpers
    def peek(self, k=0):
        j = self.i + k
        return self.toks[j] if j < len(self.toks) else EOF

    def at(self, kind, val=None, k=0):
        t = self.peek(k)
        return t[0] == kind and (val is None or t[1] == val)

    def at_op(self, v, k=0):
        return self.at("OP", v, k)

    def eof(self):
        return self.i >= len(self.toks)

    def next(self):
        t = self.peek()
        if t is EOF:
            raise PipeSyntaxError("unexpected end of input")
        self.i += 1
        return t

    def expect_op(self, v):
        t = self.peek()
        if not (t[0] == "OP" and t[1] == v):
            raise PipeSyntaxError(f"expected {v!r} but found {t[1]!r}")
        self.i += 1
        return t

    def expect_id(self):
        t = self.peek()
        if t[0] != "ID":
            raise PipeSyntaxError(f"expected identifier but found {t[1]!r}")
        self.i += 1
        return t[1]

    # -- types
    def parse_type(self):
        name = self.expect_id()
        if name in BASE_TYPES:
            return (name,)
        if name == "list":
            self.expect_op("[")
            inner = self.parse_type()
            self.expect_op("]")
            return ("list", inner)
        raise PipeSyntaxError(f"unknown type {name!r}")

    def at_type_decl(self):
        t = self.peek()
        if t[0] != "ID":
            return False
        if t[1] in BASE_TYPES and self.at("ID", k=1):
            return True
        if t[1] == "list" and self.at_op("[", 1):
            # list[T] name
            depth = 0
            k = 1
            while True:
                tk = self.peek(k)
                if tk is EOF:
                    return False
                if tk[0] == "OP" and tk[1] == "[":
                    depth += 1
                elif tk[0] == "OP" and tk[1] == "]":
                    depth -= 1
                    if depth == 0:
                        return self.at("ID", k=k + 1)
                k += 1
        return False

    # -- statements
    def parse_program(self):
        stmts = []
        while not self.eof():
            s = self.parse_stmt()
            if s is not None:
                stmts.append(s)
        return stmts

    def parse_block(self):
        self.expect_op("{")
        stmts = []
        while not self.at_op("}"):
            if self.eof():
                raise PipeSyntaxError("unclosed block")
            s = self.parse_stmt()
            if s is not None:
                stmts.append(s)
        self.expect_op("}")
        return stmts

    def end_stmt(self):
        if self.at_op(";"):
            self.i += 1

    def parse_stmt(self):
        if self.at_op(";"):
            self.i += 1
            return None
        t = self.peek()
        if t[0] == "ID":
            v = t[1]
            if v == "if":
                return self.parse_if()
            if v == "for":
                return self.parse_for()
            if v == "while":
                self.i += 1
                cond = self.parse_expr()
                body = self.parse_block()
                return ("while", cond, body)
            if v == "return":
                self.i += 1
                if self.eof() or self.at_op(";") or self.at_op("}"):
                    e = None
                else:
                    e = self.parse_expr()
                self.end_stmt()
                return ("return", e)
            if v in ("break", "continue"):
                self.i += 1
                self.end_stmt()
                return (v,)
        s = self.parse_simple()
        self.end_stmt()
        return s

    def at_variant_decl(self):
        return (self.at("ID") and self.at("ID", k=1) and self.at_op("=", 2)
                and self.at("ID", "CachedTask", 3) and self.at_op("(", 4))

    def parse_variant(self):
        base = self.next()[1]
        name = self.next()[1]
        self.i += 3  # '=' 'CachedTask' '('
        overrides = []
        while not self.at_op(")"):
            if self.eof():
                raise PipeSyntaxError("unclosed CachedTask(...)")
            path = [self.expect_id()]
            while self.at_op("."):
                self.i += 1
                path.append(self.expect_id())
            self.expect_op("=")
            overrides.append((path, self.parse_value()))
            if self.at_op(","):
                self.i += 1
            elif not self.at_op(")"):
                raise PipeSyntaxError(f"expected ',' or ')' but found {self.peek()[1]!r}")
        self.expect_op(")")
        return ("variant", base, name, overrides)

    def parse_value(self):
        """An expression or a {key: value, ...} block literal."""
        if not self.at_op("{"):
            return self.parse_expr()
        self.i += 1
        items = []
        while not self.at_op("}"):
            if self.eof():
                raise PipeSyntaxError("unclosed block literal")
            t = self.next()
            if t[0] not in ("ID", "STR"):
                raise PipeSyntaxError(f"expected key but found {t[1]!r}")
            self.expect_op(":")
            items.append((t[1], self.parse_value()))
            if self.at_op(",") or self.at_op(";"):
                self.i += 1
        self.i += 1
        return ("dict", items)

    def parse_simple(self):
        if self.at_variant_decl():
            return self.parse_variant()
        if self.at_type_decl():
            typ = self.parse_type()
            name = self.expect_id()
            e = None
            if self.at_op("="):
                self.i += 1
                e = self.parse_expr()
            return ("decl", typ, name, e)
        t = self.peek()
        if t[0] == "ID":
            nxt = self.peek(1)
            if nxt[0] == "OP" and nxt[1] in ("=", "+=", "-=", "*=", "/="):
                self.i += 2
                return ("assign", t[1], nxt[1], self.parse_expr())
            if nxt[0] == "OP" and nxt[1] in ("++", "--"):
                self.i += 2
                return ("assign", t[1], nxt[1], None)
        if self.at_op("++") or self.at_op("--"):
            op = self.next()[1]
            name = self.expect_id()
            return ("assign", name, op, None)
        return ("expr", self.parse_expr())

    def parse_if(self):
        self.i += 1  # 'if'
        branches = []
        cond = self.parse_expr()
        branches.append((cond, self.parse_block()))
        else_body = None
        while True:
            if self.at("ID", "elif"):
                self.i += 1
                cond = self.parse_expr()
                branches.append((cond, self.parse_block()))
            elif self.at("ID", "else") and self.at("ID", "if", 1):
                self.i += 2
                cond = self.parse_expr()
                branches.append((cond, self.parse_block()))
            elif self.at("ID", "else"):
                self.i += 1
                else_body = self.parse_block()
                break
            else:
                break
        return ("if", branches, else_body)

    def parse_for(self):
        self.i += 1  # 'for'
        if self.at_op("("):
            close = ")"
        elif self.at_op("{"):
            close = "}"
        else:
            raise PipeSyntaxError("expected '(' after for")
        self.i += 1
        init = None if self.at_op(";") else self.parse_simple()
        self.expect_op(";")
        cond = None if self.at_op(";") else self.parse_expr()
        self.expect_op(";")
        update = None if self.at_op(close) else self.parse_simple()
        self.expect_op(close)
        if self.at_op(";"):
            self.i += 1
        body = self.parse_block()
        return ("for", init, cond, update, body)

    # -- expressions
    def parse_expr(self):
        return self.parse_or()

    def _binary(self, sub, ops):
        left = sub()
        while self.peek()[0] == "OP" and self.peek()[1] in ops:
            op = self.next()[1]
            right = sub()
            left = ("bin", op, left, right)
        return left

    def parse_or(self):
        return self._binary(self.parse_and, ("||",))

    def parse_and(self):
        return self._binary(self.parse_eq, ("&&",))

    def parse_eq(self):
        return self._binary(self.parse_rel, ("==", "!="))

    def parse_rel(self):
        return self._binary(self.parse_add, ("<", ">", "<=", ">="))

    def parse_add(self):
        return self._binary(self.parse_mul, ("+", "-", "%"))

    def parse_mul(self):
        return self._binary(self.parse_unary, ("*", "/"))

    def parse_unary(self):
        if self.peek()[0] == "OP" and self.peek()[1] in ("!", "-", "+"):
            op = self.next()[1]
            return ("unary", op, self.parse_unary())
        return self.parse_postfix()

    def parse_postfix(self):
        e = self.parse_primary()
        while True:
            if self.at_op("["):
                self.i += 1
                idx = self.parse_expr()
                self.expect_op("]")
                e = ("index", e, idx)
            elif self.at_op("(") and e[0] == "var":
                self.i += 1
                args, kwargs = self.parse_args()
                e = ("call", e[1], args, kwargs)
            else:
                return e

    def parse_args(self):
        args, kwargs = [], []
        while not self.at_op(")"):
            if self.eof():
                raise PipeSyntaxError("unclosed call")
            if self.at("ID") and self.at_op("=", 1):
                name = self.next()[1]
                self.i += 1
                kwargs.append((name, self.parse_expr()))
            else:
                if kwargs:
                    raise PipeSyntaxError("positional argument after keyword argument")
                args.append(self.parse_expr())
            if self.at_op(","):
                self.i += 1
            elif not self.at_op(")"):
                raise PipeSyntaxError(f"expected ',' or ')' but found {self.peek()[1]!r}")
        self.expect_op(")")
        return args, kwargs

    def parse_primary(self):
        t = self.peek()
        k, v = t[0], t[1]
        if k == "NUM":
            self.i += 1
            return ("num", v)
        if k == "STR":
            self.i += 1
            return ("str", v)
        if k == "REF":
            self.i += 1
            return ("ref", v)
        if k == "ENV":
            self.i += 1
            return ("env", v)
        if k == "ID":
            self.i += 1
            if v in ("TRUE", "true", "True"):
                return ("bool", True)
            if v in ("FALSE", "false", "False"):
                return ("bool", False)
            return ("var", v)
        if k == "OP" and v == "(":
            self.i += 1
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if k == "OP" and v == "[":
            self.i += 1
            items = []
            while not self.at_op("]"):
                if self.eof():
                    raise PipeSyntaxError("unclosed list")
                items.append(self.parse_expr())
                if self.at_op(","):
                    self.i += 1
                elif not self.at_op("]"):
                    raise PipeSyntaxError("expected ',' or ']' in list")
            self.i += 1
            return ("list", items)
        if t is EOF:
            raise PipeSyntaxError("unexpected end of expression")
        raise PipeSyntaxError(f"unexpected token {v!r}")


def parse_expression(text):
    p = Parser(text)
    e = p.parse_expr()
    if p.at_op(";"):
        p.i += 1
    if not p.eof():
        raise PipeSyntaxError(f"unexpected token {p.peek()[1]!r} in expression {text!r}")
    return e


def walk(node):
    """Yield every tuple node nested in node (including itself)."""
    if isinstance(node, tuple):
        if node and isinstance(node[0], str):
            yield node
            rest = node[1:]
        else:
            rest = node
        for c in rest:
            yield from walk(c)
    elif isinstance(node, list):
        for c in node:
            yield from walk(c)


def find_calls(node):
    for n in walk(node):
        if n and n[0] == "call" and len(n) == 4:
            yield n


def has_return(stmts):
    return any(n and n[0] == "return" for n in walk(stmts))
