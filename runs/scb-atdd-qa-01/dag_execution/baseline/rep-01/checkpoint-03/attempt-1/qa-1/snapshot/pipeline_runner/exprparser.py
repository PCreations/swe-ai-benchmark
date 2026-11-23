"""Tokenizer and recursive-descent parser for the expression language.

AST nodes are tuples:
  expressions: ('num', v) ('str', s) ('bool', b) ('list', [e]) ('var', name)
               ('dollar', inner) ('env', name) ('call', name, [args], [(k, e)])
               ('index', e, i) ('unary', op, e) ('bin', op, l, r)
  statements:  ('decl', type, name, e) ('assign', target, op, e)
               ('incr', target, delta) ('expr', e) ('if', [(cond, body)], else)
               ('for', init, cond, update, body) ('while', cond, body)
               ('break',) ('continue',) ('return', e)
"""
from .errors import PipeSyntaxError

TYPE_KEYWORDS = ("string", "int", "float", "bool", "list")
THREE_OPS = ()
TWO_OPS = ("++", "--", "+=", "-=", "*=", "/=", "%=", "==", "!=", "<=", ">=",
           "&&", "||")
ONE_OPS = "+-*/%<>=!()[]{},;:."
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "\\": "\\", '"': '"',
           "'": "'", "$": "$"}


def tokenize(text):
    toks = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
            continue
        if text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            if j < 0:
                raise PipeSyntaxError("unterminated comment")
            i = j + 2
            continue
        if c == "$":
            if i + 1 < n and text[i + 1] == "{":
                j = text.find("}", i + 2)
                if j < 0:
                    raise PipeSyntaxError("unterminated ${...}")
                toks.append(("dollar", text[i + 2:j].strip(), i))
                i = j + 1
                continue
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            if j == i + 1:
                raise PipeSyntaxError("unexpected '$'")
            toks.append(("env", text[i + 1:j], i))
            i = j
            continue
        if c in "\"'":
            q = c
            j = i + 1
            buf = []
            while True:
                if j >= n:
                    raise PipeSyntaxError("unterminated string")
                ch = text[j]
                if ch == "\\":
                    if j + 1 >= n:
                        raise PipeSyntaxError("unterminated string")
                    nx = text[j + 1]
                    if nx in ESCAPES:
                        buf.append(ESCAPES[nx] if nx != "$" else "\\$")
                    else:
                        buf.append("\\" + nx)
                    j += 2
                    continue
                if ch == q:
                    break
                buf.append(ch)
                j += 1
            toks.append(("str", "".join(buf), i))
            i = j + 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and text[i + 1].isdigit()):
            j = i
            while j < n and text[j].isdigit():
                j += 1
            is_float = False
            if j < n and text[j] == "." and (j + 1 >= n or text[j + 1] != "."):
                is_float = True
                j += 1
                while j < n and text[j].isdigit():
                    j += 1
            if j < n and text[j] in "eE":
                k = j + 1
                if k < n and text[k] in "+-":
                    k += 1
                if k < n and text[k].isdigit():
                    is_float = True
                    j = k
                    while j < n and text[j].isdigit():
                        j += 1
            lit = text[i:j]
            if j < n and (text[j].isalpha() or text[j] == "_"):
                raise PipeSyntaxError("invalid number literal near %r" % text[i:j + 1])
            toks.append(("num", float(lit) if is_float else int(lit), i))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            toks.append(("id", text[i:j], i))
            i = j
            continue
        two = text[i:i + 2]
        if two in TWO_OPS:
            toks.append(("op", two, i))
            i += 2
            continue
        if c in ONE_OPS:
            toks.append(("op", c, i))
            i += 1
            continue
        raise PipeSyntaxError("unexpected character %r" % c)
    toks.append(("eof", None, n))
    return toks


ASSIGN_OPS = ("=", "+=", "-=", "*=", "/=", "%=")
KEYWORDS = ("if", "elif", "else", "for", "while", "break", "continue", "return")


class Parser:
    def __init__(self, text):
        self.toks = tokenize(text)
        self.i = 0

    # -- helpers -------------------------------------------------------
    def peek(self, k=0):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        if t[0] != "eof":
            self.i += 1
        return t

    def is_op(self, v, k=0):
        t = self.peek(k)
        return t[0] == "op" and t[1] == v

    def is_id(self, v=None, k=0):
        t = self.peek(k)
        return t[0] == "id" and (v is None or t[1] == v)

    def accept_op(self, v):
        if self.is_op(v):
            self.next()
            return True
        return False

    def expect_op(self, v):
        t = self.next()
        if t[0] != "op" or t[1] != v:
            raise PipeSyntaxError("expected %r but found %s" % (v, self.desc(t)))
        return t

    def expect_id(self):
        t = self.next()
        if t[0] != "id":
            raise PipeSyntaxError("expected identifier but found %s" % self.desc(t))
        return t[1]

    @staticmethod
    def desc(t):
        if t[0] == "eof":
            return "end of input"
        return repr(t[1])

    def at_eof(self):
        return self.peek()[0] == "eof"

    # -- types ----------------------------------------------------------
    def parse_type(self):
        name = self.expect_id()
        if name == "list":
            if self.accept_op("["):
                inner = self.parse_type()
                self.expect_op("]")
                return ("list", inner)
            return ("list", None)
        if name not in TYPE_KEYWORDS:
            raise PipeSyntaxError("unknown type %r" % name)
        return name

    def looks_like_decl(self):
        t = self.peek()
        if t[0] != "id" or t[1] not in TYPE_KEYWORDS:
            return False
        if t[1] == "list" and self.is_op("[", 1):
            # list[T] name
            depth = 0
            k = 1
            while True:
                tk = self.peek(k)
                if tk[0] == "eof":
                    return False
                if tk[0] == "op" and tk[1] == "[":
                    depth += 1
                elif tk[0] == "op" and tk[1] == "]":
                    depth -= 1
                    if depth == 0:
                        break
                k += 1
            return self.peek(k + 1)[0] == "id"
        return self.peek(1)[0] == "id"

    # -- statements -----------------------------------------------------
    def parse_program(self):
        stmts = self.parse_statements(None)
        if not self.at_eof():
            raise PipeSyntaxError("unexpected %s" % self.desc(self.peek()))
        return stmts

    def parse_statements(self, closer):
        stmts = []
        while True:
            if self.accept_op(";"):
                continue
            if closer is not None and self.is_op(closer):
                return stmts
            if self.at_eof():
                if closer is not None:
                    raise PipeSyntaxError("expected %r but found end of input" % closer)
                return stmts
            stmts.append(self.parse_statement())

    def parse_body(self):
        if self.accept_op("{"):
            body = self.parse_statements("}")
            self.expect_op("}")
            return body
        return [self.parse_statement()]

    def parse_statement(self):
        t = self.peek()
        if t[0] == "id":
            kw = t[1]
            if kw == "if":
                return self.parse_if()
            if kw == "for":
                return self.parse_for()
            if kw == "while":
                self.next()
                self.expect_op("(")
                cond = self.parse_expr()
                self.expect_op(")")
                return ("while", cond, self.parse_body())
            if kw == "break":
                self.next()
                return ("break",)
            if kw == "continue":
                self.next()
                return ("continue",)
            if kw == "return":
                self.next()
                if self.is_op(";") or self.is_op("}") or self.at_eof():
                    return ("return", None)
                return ("return", self.parse_expr())
            if kw in ("elif", "else"):
                raise PipeSyntaxError("unexpected %r" % kw)
        return self.parse_simple()

    def parse_if(self):
        self.next()  # if
        branches = []
        self.expect_op("(")
        cond = self.parse_expr()
        self.expect_op(")")
        branches.append((cond, self.parse_body()))
        else_body = None
        while True:
            if self.is_id("elif") or (self.is_id("else") and self.is_id("if", 1)):
                if self.is_id("else"):
                    self.next()
                self.next()
                self.expect_op("(")
                cond = self.parse_expr()
                self.expect_op(")")
                branches.append((cond, self.parse_body()))
                continue
            if self.is_id("else"):
                self.next()
                else_body = self.parse_body()
            break
        return ("if", branches, else_body)

    def parse_for(self):
        self.next()  # for
        if self.accept_op("("):
            closer = ")"
        elif self.accept_op("{"):
            closer = "}"
        else:
            raise PipeSyntaxError("expected '(' after for")
        init = None
        if not self.is_op(";"):
            init = self.parse_simple()
        self.expect_op(";")
        cond = None
        if not self.is_op(";"):
            cond = self.parse_expr()
        self.expect_op(";")
        update = None
        if not self.is_op(closer):
            update = self.parse_simple()
        self.expect_op(closer)
        self.accept_op(";")
        return ("for", init, cond, update, self.parse_body())

    def looks_like_cached_decl(self):
        t = self.peek()
        return (t[0] == "id" and t[1] not in TYPE_KEYWORDS and t[1] not in KEYWORDS
                and self.peek(1)[0] == "id" and self.is_op("=", 2)
                and self.is_id("CachedTask", 3) and self.is_op("(", 4))

    def parse_cached_decl(self):
        task = self.expect_id()
        name = self.expect_id()
        self.expect_op("=")
        self.next()  # CachedTask
        self.expect_op("(")
        overrides, positional = [], 0
        if self.accept_op(")"):
            return ("cached_decl", task, name, overrides, positional)
        while True:
            if self.peek()[0] == "id" and (self.is_op("=", 1) or self.is_op(".", 1)):
                path = [self.expect_id()]
                while self.accept_op("."):
                    path.append(self.expect_id())
                self.expect_op("=")
                overrides.append((path, self.parse_cache_value()))
            else:
                self.parse_cache_value()
                positional += 1
            if self.accept_op(","):
                if self.accept_op(")"):
                    break
                continue
            self.expect_op(")")
            break
        return ("cached_decl", task, name, overrides, positional)

    def parse_cache_value(self):
        if not self.accept_op("{"):
            return self.parse_expr()
        items = []
        while not self.accept_op("}"):
            t = self.next()
            if t[0] not in ("id", "str"):
                raise PipeSyntaxError("expected key but found %s" % self.desc(t))
            if not self.accept_op("="):
                self.expect_op(":")
            items.append((t[1], self.parse_cache_value()))
            self.accept_op(",")
        return ("dict", items)

    def parse_simple(self):
        if self.looks_like_cached_decl():
            return self.parse_cached_decl()
        if self.looks_like_decl():
            typ = self.parse_type()
            name = self.expect_id()
            self.expect_op("=")
            return ("decl", typ, name, self.parse_expr())
        if self.is_op("++") or self.is_op("--"):
            op = self.next()[1]
            target = self.parse_postfix()
            self._check_target(target)
            return ("incr", target, 1 if op == "++" else -1)
        e = self.parse_expr()
        t = self.peek()
        if t[0] == "op" and t[1] in ASSIGN_OPS:
            self._check_target(e)
            self.next()
            return ("assign", e, t[1], self.parse_expr())
        if t[0] == "op" and t[1] in ("++", "--"):
            self._check_target(e)
            self.next()
            return ("incr", e, 1 if t[1] == "++" else -1)
        return ("expr", e)

    @staticmethod
    def _check_target(e):
        if e[0] not in ("var", "index"):
            raise PipeSyntaxError("invalid assignment target")

    # -- expressions ----------------------------------------------------
    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        left = self.parse_and()
        while self.is_op("||") or self.is_id("or"):
            self.next()
            left = ("bin", "||", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_equality()
        while self.is_op("&&") or self.is_id("and"):
            self.next()
            left = ("bin", "&&", left, self.parse_equality())
        return left

    def parse_equality(self):
        left = self.parse_comparison()
        while self.is_op("==") or self.is_op("!="):
            op = self.next()[1]
            left = ("bin", op, left, self.parse_comparison())
        return left

    def parse_comparison(self):
        left = self.parse_concat()
        while any(self.is_op(o) for o in ("<", ">", "<=", ">=")):
            op = self.next()[1]
            left = ("bin", op, left, self.parse_concat())
        return left

    def parse_concat(self):
        left = self.parse_additive()
        while self.is_op("%"):
            self.next()
            left = ("bin", "%", left, self.parse_additive())
        return left

    def parse_additive(self):
        left = self.parse_mult()
        while self.is_op("+") or self.is_op("-"):
            op = self.next()[1]
            left = ("bin", op, left, self.parse_mult())
        return left

    def parse_mult(self):
        left = self.parse_unary()
        while self.is_op("*") or self.is_op("/"):
            op = self.next()[1]
            left = ("bin", op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.is_op("!") or self.is_id("not"):
            self.next()
            return ("unary", "!", self.parse_unary())
        if self.is_op("-") or self.is_op("+"):
            op = self.next()[1]
            operand = self.parse_unary()
            if op == "-" and operand[0] == "num":
                return ("num", -operand[1])
            return ("unary", op, operand)
        return self.parse_postfix()

    def parse_postfix(self):
        e = self.parse_primary()
        while True:
            if self.is_op("(") and e[0] == "var":
                self.next()
                args, kwargs = self.parse_args()
                e = ("call", e[1], args, kwargs)
            elif self.is_op("["):
                self.next()
                idx = self.parse_expr()
                self.expect_op("]")
                e = ("index", e, idx)
            else:
                return e

    def parse_args(self):
        args, kwargs = [], []
        seen = set()
        if self.accept_op(")"):
            return args, kwargs
        while True:
            if self.peek()[0] == "id" and self.is_op("=", 1):
                name = self.next()[1]
                self.next()
                if name in seen:
                    raise PipeSyntaxError("duplicate keyword argument %r" % name)
                seen.add(name)
                kwargs.append((name, self.parse_expr()))
            else:
                if kwargs:
                    raise PipeSyntaxError("positional argument follows keyword argument")
                args.append(self.parse_expr())
            if self.accept_op(","):
                if self.is_op(")"):
                    self.next()
                    return args, kwargs
                continue
            self.expect_op(")")
            return args, kwargs

    def parse_primary(self):
        t = self.next()
        k, v = t[0], t[1]
        if k == "num":
            return ("num", v)
        if k == "str":
            return ("str", v)
        if k == "dollar":
            return ("dollar", v)
        if k == "env":
            return ("env", v)
        if k == "id":
            if v in ("TRUE", "true", "True"):
                return ("bool", True)
            if v in ("FALSE", "false", "False"):
                return ("bool", False)
            if v in KEYWORDS:
                raise PipeSyntaxError("unexpected keyword %r" % v)
            return ("var", v)
        if k == "op" and v == "(":
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if k == "op" and v == "[":
            items = []
            if self.accept_op("]"):
                return ("list", items)
            while True:
                items.append(self.parse_expr())
                if self.accept_op(","):
                    if self.accept_op("]"):
                        break
                    continue
                self.expect_op("]")
                break
            return ("list", items)
        raise PipeSyntaxError("unexpected %s" % self.desc(t))


def parse_program(text):
    return Parser(text).parse_program()


def parse_expression(text):
    p = Parser(text)
    e = p.parse_expr()
    if not p.at_eof():
        raise PipeSyntaxError("unexpected %s" % p.desc(p.peek()))
    return e


def contains_return(stmts):
    for s in stmts:
        k = s[0]
        if k == "return":
            return True
        if k == "if":
            for _, body in s[1]:
                if contains_return(body):
                    return True
            if s[2] and contains_return(s[2]):
                return True
        elif k == "for" and contains_return(s[4]):
            return True
        elif k == "while" and contains_return(s[2]):
            return True
    return False


def walk_exprs(node):
    """Yield every expression node within a statement list / node."""
    if isinstance(node, list):
        for x in node:
            for y in walk_exprs(x):
                yield y
        return
    if not isinstance(node, tuple) or not node:
        return
    k = node[0]
    if k in ("num", "str", "bool", "var", "dollar", "env"):
        yield node
    elif k == "list":
        yield node
        for x in walk_exprs(node[1]):
            yield x
    elif k == "call":
        yield node
        for a in node[2]:
            for y in walk_exprs(a):
                yield y
        for _, a in node[3]:
            for y in walk_exprs(a):
                yield y
    elif k == "index":
        yield node
        for y in walk_exprs(node[1]):
            yield y
        for y in walk_exprs(node[2]):
            yield y
    elif k == "unary":
        yield node
        for y in walk_exprs(node[2]):
            yield y
    elif k == "bin":
        yield node
        for y in walk_exprs(node[2]):
            yield y
        for y in walk_exprs(node[3]):
            yield y
    elif k == "dict":
        for _, v in node[1]:
            for y in walk_exprs(v):
                yield y
    elif k == "cached_decl":
        for _, v in node[3]:
            for y in walk_exprs(v):
                yield y
    elif k == "decl":
        for y in walk_exprs(node[3]):
            yield y
    elif k == "assign":
        for y in walk_exprs(node[1]):
            yield y
        for y in walk_exprs(node[3]):
            yield y
    elif k == "incr":
        for y in walk_exprs(node[1]):
            yield y
    elif k == "expr":
        for y in walk_exprs(node[1]):
            yield y
    elif k == "return":
        if node[1] is not None:
            for y in walk_exprs(node[1]):
                yield y
    elif k == "if":
        for cond, body in node[1]:
            for y in walk_exprs(cond):
                yield y
            for y in walk_exprs(body):
                yield y
        if node[2]:
            for y in walk_exprs(node[2]):
                yield y
    elif k == "for":
        for part in node[1:4]:
            if part is not None:
                for y in walk_exprs(part):
                    yield y
        for y in walk_exprs(node[4]):
            yield y
    elif k == "while":
        for y in walk_exprs(node[1]):
            yield y
        for y in walk_exprs(node[2]):
            yield y


def walk_stmts(stmts):
    """Yield every statement (recursively) in a statement list."""
    for s in stmts or []:
        if not isinstance(s, tuple) or not s:
            continue
        yield s
        k = s[0]
        if k == "if":
            for _, body in s[1]:
                for y in walk_stmts(body):
                    yield y
            if s[2]:
                for y in walk_stmts(s[2]):
                    yield y
        elif k == "for":
            for y in walk_stmts([x for x in (s[1], s[3]) if x is not None]):
                yield y
            for y in walk_stmts(s[4]):
                yield y
        elif k == "while":
            for y in walk_stmts(s[2]):
                yield y
