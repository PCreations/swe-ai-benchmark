"""Tokenizer, parser and value helpers for the pipeline expression language."""
import re

from .errors import PipeSyntaxError, InvalidPipe

BASE_TYPES = ("string", "int", "float", "bool")

OPS = sorted(
    ["++", "--", "+=", "-=", "*=", "/=", "%=", "==", "!=", "<=", ">=", "&&", "||",
     "+", "-", "*", "/", "%", "<", ">", "=", "!", "(", ")", "{", "}", "[", "]",
     ",", ";", ":", "."],
    key=len, reverse=True)

ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "0": "\0"}

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUM = re.compile(r"(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?")


class Tok:
    __slots__ = ("kind", "val", "line")

    def __init__(self, kind, val, line):
        self.kind, self.val, self.line = kind, val, line

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.val)


def read_string(src, i):
    """Read a quoted string starting at src[i]; returns (value, new_index)."""
    q = src[i]
    i += 1
    out = []
    n = len(src)
    while i < n:
        c = src[i]
        if c == "\\" and i + 1 < n:
            nx = src[i + 1]
            if nx in ESCAPES:
                out.append(ESCAPES[nx])
            else:
                out.append("\\" + nx)
            i += 2
            continue
        if c == q:
            return "".join(out), i + 1
        out.append(c)
        i += 1
    raise PipeSyntaxError("unterminated string literal")


def tokenize(src, base_line=1):
    toks = []
    i, n, line = 0, len(src), base_line
    while i < n:
        c = src[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c.isspace():
            i += 1
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            if j < 0:
                raise PipeSyntaxError("unterminated comment (line %d)" % line)
            line += src.count("\n", i, j)
            i = j + 2
            continue
        if c == "$":
            if i + 1 < n and src[i + 1] == "{":
                j = src.find("}", i + 2)
                if j < 0:
                    raise PipeSyntaxError("unterminated ${ reference (line %d)" % line)
                toks.append(Tok("REF", src[i + 2:j].strip(), line))
                i = j + 1
                continue
            m = _IDENT.match(src, i + 1)
            if not m:
                raise PipeSyntaxError("invalid '$' usage (line %d)" % line)
            toks.append(Tok("ENV", m.group(0), line))
            i = m.end()
            continue
        if c in "\"'":
            val, j = read_string(src, i)
            line += src.count("\n", i, j)
            toks.append(Tok("STR", val, line))
            i = j
            continue
        if c.isdigit() or (c == "." and i + 1 < n and src[i + 1].isdigit()):
            m = _NUM.match(src, i)
            txt = m.group(0)
            if "." in txt or "e" in txt or "E" in txt:
                toks.append(Tok("NUM", float(txt), line))
            else:
                toks.append(Tok("NUM", int(txt), line))
            i = m.end()
            if i < n and (src[i].isalpha() or src[i] == "_"):
                raise PipeSyntaxError("invalid number literal (line %d)" % line)
            continue
        m = _IDENT.match(src, i)
        if m:
            word = m.group(0)
            # merge `exit code` into a single identifier
            if word == "exit":
                m2 = re.compile(r"[ \t]+code\b").match(src, m.end())
                if m2:
                    toks.append(Tok("ID", "exit_code", line))
                    i = m2.end()
                    continue
            toks.append(Tok("ID", word, line))
            i = m.end()
            continue
        for op in OPS:
            if src.startswith(op, i):
                toks.append(Tok("OP", op, line))
                i += len(op)
                break
        else:
            raise PipeSyntaxError("unexpected character %r (line %d)" % (c, line))
    toks.append(Tok("EOF", None, line))
    return toks


ASSIGN_OPS = ("=", "+=", "-=", "*=", "/=", "%=")


class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    # -- helpers ----------------------------------------------------------
    def peek(self, k=0):
        j = min(self.i + k, len(self.toks) - 1)
        return self.toks[j]

    def next(self):
        t = self.toks[self.i]
        if t.kind != "EOF":
            self.i += 1
        return t

    def is_op(self, val, k=0):
        t = self.peek(k)
        return t.kind == "OP" and t.val == val

    def is_id(self, val, k=0):
        t = self.peek(k)
        return t.kind == "ID" and t.val == val

    def accept_op(self, val):
        if self.is_op(val):
            self.i += 1
            return True
        return False

    def expect_op(self, val):
        if not self.accept_op(val):
            self.fail("expected '%s'" % val)

    def expect_id(self):
        t = self.peek()
        if t.kind != "ID":
            self.fail("expected identifier")
        self.i += 1
        return t.val

    def fail(self, msg):
        t = self.peek()
        got = "end of input" if t.kind == "EOF" else repr(t.val)
        raise PipeSyntaxError("%s, got %s (line %d)" % (msg, got, t.line))

    def at_end(self):
        return self.peek().kind == "EOF"

    # -- types ------------------------------------------------------------
    def parse_type(self):
        t = self.peek()
        if t.kind != "ID":
            self.fail("expected type")
        if t.val in BASE_TYPES:
            self.i += 1
            return t.val
        if t.val == "list":
            self.i += 1
            self.expect_op("[")
            inner = self.parse_type()
            self.expect_op("]")
            return "list[%s]" % inner
        self.fail("unknown type")

    def try_decl(self):
        """Attempt to parse `<type> <name> = <expr>`; restore on failure."""
        t = self.peek()
        if t.kind != "ID" or (t.val not in BASE_TYPES and t.val != "list"):
            return None
        save = self.i
        try:
            typ = self.parse_type()
        except PipeSyntaxError:
            self.i = save
            return None
        if self.peek().kind != "ID":
            self.i = save
            return None
        name = self.next().val
        if self.accept_op("="):
            return ("decl", typ, name, self.parse_expr())
        return ("decl", typ, name, None)

    # -- statements -------------------------------------------------------
    def parse_program(self):
        stmts = []
        while not self.at_end():
            if self.accept_op(";"):
                continue
            stmts.append(self.parse_stmt())
        return stmts

    def parse_block(self):
        if self.accept_op("{"):
            stmts = []
            while not self.is_op("}"):
                if self.at_end():
                    self.fail("expected '}'")
                if self.accept_op(";"):
                    continue
                stmts.append(self.parse_stmt())
            self.expect_op("}")
            return stmts
        return [self.parse_stmt()]

    def try_cached_decl(self):
        """Parse `<task> <var> = CachedTask(k=v, a.b=v, a={...})`."""
        t, t1, t2 = self.peek(), self.peek(1), self.peek(2)
        if not (t.kind == "ID" and t.val not in BASE_TYPES and t.val != "list"
                and t1.kind == "ID" and t2.kind == "OP" and t2.val == "="):
            return None
        if not (self.is_id("CachedTask", 3) and self.is_op("(", 4)):
            return None
        self.i += 5
        kwargs = []
        if not self.accept_op(")"):
            while True:
                if self.peek().kind != "ID":
                    self.fail("expected cache parameter name in CachedTask()")
                path = [self.next().val]
                while self.accept_op("."):
                    path.append(self.expect_id())
                self.expect_op("=")
                kwargs.append((".".join(path), self.parse_cache_value()))
                if self.accept_op(","):
                    if self.accept_op(")"):
                        break
                    continue
                self.expect_op(")")
                break
        return ("cached_decl", t.val, t1.val, kwargs)

    def parse_cache_value(self):
        if self.accept_op("{"):
            items = []
            while True:
                if self.accept_op("}"):
                    return ("dict", items)
                if self.accept_op(",") or self.accept_op(";"):
                    continue
                k = self.next()
                if k.kind not in ("ID", "STR"):
                    self.i -= 1
                    self.fail("expected key")
                self.expect_op(":")
                if any(n == k.val for n, _ in items):
                    raise PipeSyntaxError("duplicate key %r" % k.val)
                items.append((k.val, self.parse_cache_value()))
        if self.peek().kind == "ID" and self.peek().val.lower() in ("true", "false", "null", "none") \
                and not self.is_op("(", 1):
            v = self.next().val.lower()
            return ("lit", {"true": True, "false": False}.get(v))
        return self.parse_expr()

    def parse_simple(self):
        c = self.try_cached_decl()
        if c is not None:
            return c
        d = self.try_decl()
        if d is not None:
            return d
        t = self.peek()
        if t.kind == "OP" and t.val in ("++", "--"):
            self.i += 1
            name = self.expect_id()
            return ("incr", name, 1 if t.val == "++" else -1)
        if t.kind == "ID":
            nt = self.peek(1)
            if nt.kind == "OP" and nt.val in ASSIGN_OPS:
                self.i += 2
                return ("assign", t.val, nt.val, self.parse_expr())
            if nt.kind == "OP" and nt.val in ("++", "--"):
                self.i += 2
                return ("incr", t.val, 1 if nt.val == "++" else -1)
        return ("expr", self.parse_expr())

    def parse_stmt(self):
        t = self.peek()
        if t.kind == "OP" and t.val == "{":
            return ("block", self.parse_block())
        if t.kind == "ID":
            if t.val == "if":
                self.i += 1
                branches = [(self.parse_expr(), self.parse_block())]
                else_b = None
                while True:
                    if self.is_id("elif"):
                        self.i += 1
                        branches.append((self.parse_expr(), self.parse_block()))
                    elif self.is_id("else"):
                        self.i += 1
                        if self.is_id("if"):
                            self.i += 1
                            branches.append((self.parse_expr(), self.parse_block()))
                        else:
                            else_b = self.parse_block()
                            break
                    else:
                        break
                return ("if", branches, else_b)
            if t.val == "while":
                self.i += 1
                cond = self.parse_expr()
                return ("while", cond, self.parse_block())
            if t.val == "for":
                self.i += 1
                if self.accept_op("("):
                    close = ")"
                elif self.accept_op("{"):
                    close = "}"
                else:
                    self.fail("expected '(' after for")
                init = None if self.is_op(";") else self.parse_simple()
                self.expect_op(";")
                cond = None if self.is_op(";") else self.parse_expr()
                self.expect_op(";")
                step = None if self.is_op(close) else self.parse_simple()
                self.expect_op(close)
                self.accept_op(";")
                return ("for", init, cond, step, self.parse_block())
            if t.val in ("break", "continue"):
                self.i += 1
                self.accept_op(";")
                return (t.val,)
            if t.val == "return":
                self.i += 1
                nt = self.peek()
                if nt.kind == "EOF" or (nt.kind == "OP" and nt.val in (";", "}")):
                    val = None
                else:
                    val = self.parse_expr()
                self.accept_op(";")
                return ("return", val)
        s = self.parse_simple()
        self.accept_op(";")
        return s

    # -- expressions ------------------------------------------------------
    def parse_expr(self):
        return self.parse_or()

    def _binary(self, sub, ops):
        left = sub()
        while True:
            t = self.peek()
            op = None
            if t.kind == "OP" and t.val in ops:
                op = t.val
            elif t.kind == "ID" and t.val in ops:
                op = t.val
            if op is None:
                return left
            self.i += 1
            left = ("bin", {"or": "||", "and": "&&"}.get(op, op), left, sub())

    def parse_or(self):
        return self._binary(self.parse_and, ("||", "or"))

    def parse_and(self):
        return self._binary(self.parse_eq, ("&&", "and"))

    def parse_eq(self):
        return self._binary(self.parse_cmp, ("==", "!="))

    def parse_cmp(self):
        return self._binary(self.parse_concat, ("<", ">", "<=", ">="))

    def parse_concat(self):
        return self._binary(self.parse_add, ("%",))

    def parse_add(self):
        return self._binary(self.parse_mul, ("+", "-"))

    def parse_mul(self):
        return self._binary(self.parse_unary, ("*", "/"))

    def parse_unary(self):
        t = self.peek()
        if (t.kind == "OP" and t.val in ("!", "-", "+")) or (t.kind == "ID" and t.val == "not"):
            self.i += 1
            op = "!" if t.val == "not" else t.val
            return ("un", op, self.parse_unary())
        return self.parse_postfix()

    def parse_postfix(self):
        e = self.parse_primary()
        while True:
            if self.is_op("["):
                self.i += 1
                idx = self.parse_expr()
                self.expect_op("]")
                e = ("idx", e, idx)
            elif self.is_op("(") and e[0] == "var":
                self.i += 1
                args, kwargs = self.parse_args()
                e = ("call", e[1], args, kwargs)
            else:
                return e

    def parse_args(self):
        args, kwargs = [], []
        if self.accept_op(")"):
            return args, kwargs
        while True:
            t, nt = self.peek(), self.peek(1)
            if t.kind == "ID" and nt.kind == "OP" and nt.val == "=":
                self.i += 2
                if any(k == t.val for k, _ in kwargs):
                    raise PipeSyntaxError("duplicate keyword argument %r" % t.val)
                kwargs.append((t.val, self.parse_expr()))
            else:
                if kwargs:
                    self.fail("positional argument after keyword argument")
                args.append(self.parse_expr())
            if self.accept_op(","):
                continue
            self.expect_op(")")
            return args, kwargs

    def parse_primary(self):
        t = self.next()
        if t.kind == "NUM":
            return ("lit", t.val)
        if t.kind == "STR":
            return ("lit", t.val)
        if t.kind == "REF":
            return ("ref", t.val)
        if t.kind == "ENV":
            return ("env", t.val)
        if t.kind == "ID":
            if t.val == "TRUE":
                return ("lit", True)
            if t.val == "FALSE":
                return ("lit", False)
            return ("var", t.val)
        if t.kind == "OP" and t.val == "(":
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if t.kind == "OP" and t.val == "[":
            items = []
            if not self.accept_op("]"):
                while True:
                    items.append(self.parse_expr())
                    if self.accept_op(","):
                        if self.accept_op("]"):
                            break
                        continue
                    self.expect_op("]")
                    break
            return ("list", items)
        self.i -= 1 if t.kind != "EOF" else 0
        self.fail("expected expression")


def contains_return(stmts):
    for s in stmts:
        k = s[0]
        if k == "return":
            return True
        if k == "block" and contains_return(s[1]):
            return True
        if k == "if":
            if any(contains_return(b) for _, b in s[1]):
                return True
            if s[2] and contains_return(s[2]):
                return True
        if k in ("while",) and contains_return(s[2]):
            return True
        if k == "for" and contains_return(s[4]):
            return True
    return False


# ---------------------------------------------------------------------------
# Values and types
# ---------------------------------------------------------------------------

def type_name(v):
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "list"
    return type(v).__name__


def parse_bool_str(s):
    t = s.strip().lower()
    if t in ("true", "1", "yes", "y", "on"):
        return True
    if t in ("false", "0", "no", "n", "off", ""):
        return False
    raise InvalidPipe("cannot convert %r to bool" % s)


def coerce(value, typ, from_env=False, what="value"):
    """Type-check (and cast where allowed) a value against a declared type."""
    if typ.startswith("list["):
        inner = typ[5:-1]
        if from_env or not isinstance(value, list):
            raise InvalidPipe("type mismatch for %s: expected %s, got %s" % (what, typ, type_name(value)))
        return [coerce(x, inner, False, what) for x in value]
    if from_env and isinstance(value, str):
        s = value.strip()
        try:
            if typ == "int":
                try:
                    return int(s)
                except ValueError:
                    f = float(s)
                    if f.is_integer():
                        return int(f)
                    raise
            if typ == "float":
                return float(s)
        except ValueError:
            raise InvalidPipe("cannot convert %r to %s for %s" % (value, typ, what))
        if typ == "bool":
            return parse_bool_str(s)
        if typ == "string":
            return value
    if typ == "int":
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    elif typ == "float":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    elif typ == "bool":
        if isinstance(value, bool):
            return value
    elif typ == "string":
        if isinstance(value, str):
            return value
    else:
        raise InvalidPipe("unknown type %s" % typ)
    raise InvalidPipe("type mismatch for %s: expected %s, got %s" % (what, typ, type_name(value)))


def fmt(v, for_shell=False):
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, list):
        if for_shell:
            return " ".join(fmt(x, True) for x in v)
        raise InvalidPipe("lists cannot be converted to a string")
    if v is None:
        return ""
    return str(v)
