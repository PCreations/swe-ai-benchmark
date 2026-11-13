#!/usr/bin/env python3
"""MTL: a tiny metric transformation language over CSV sales events."""
import argparse
import csv
import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------
class MTLError(Exception):
    kind = "runtime_error"
    code = 4

    def __init__(self, msg):
        super().__init__(msg)
        self.msg = msg


class DSLError(MTLError):
    kind = "bad_dsl"
    code = 1


class TypeErr(MTLError):
    kind = "type_error"
    code = 2


class IOErr(MTLError):
    kind = "bad_io"
    code = 3


class RuntimeErr(MTLError):
    kind = "runtime_error"
    code = 4


# --------------------------------------------------------------------------
# Types
# --------------------------------------------------------------------------
INT, FLOAT, STRING, TIMESTAMP, BOOL = "int", "float", "string", "timestamp", "bool"
NUMERIC = (INT, FLOAT)

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
REQUIRED = {
    "timestamp": TIMESTAMP,
    "location": STRING,
    "item": STRING,
    "price": FLOAT,
    "quantity": FLOAT,
    "unit": STRING,
    "category": STRING,
}


def check_finite(v):
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("non-finite numeric result")
    return v


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------
NUM_RE = re.compile(r"(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?")
WORD_RE = re.compile(r"[A-Za-z0-9_]*")
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
INT_RE = re.compile(r"\d+")
FLOAT_FULL_RE = re.compile(r"^(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")
DURATION_RE = re.compile(r"^(\d+)([mhd])$")
OPS = ["<=", ">=", "==", "!=", "<", ">", "&", "|", "!", "(", ")", "[", "]",
       ",", "+", "-", "*", "/", "{", "}", ":", "=", "@"]


class Tok:
    __slots__ = ("kind", "value", "line")

    def __init__(self, kind, value, line):
        self.kind = kind
        self.value = value
        self.line = line

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.value)


def tokenize(text):
    toks = []
    i = 0
    n = len(text)
    line = 1
    depth = 0

    def emit_newline():
        if not toks:
            return
        last = toks[-1]
        if last.kind == "NL":
            return
        if last.kind == "OP" and last.value == ",":
            return
        if depth > 0:
            return
        # 'aggregate' alone on its line: continue to next line
        if (last.kind == "IDENT" and last.value == "aggregate"
                and (len(toks) == 1 or toks[-2].kind == "NL")):
            return
        toks.append(Tok("NL", None, line))

    while i < n:
        c = text[i]
        if c == "\n":
            emit_newline()
            line += 1
            i += 1
            continue
        if c in " \t\r\f\v":
            i += 1
            continue
        if c == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c in "'\"":
            q = c
            j = i + 1
            while j < n and text[j] != q:
                if text[j] == "\n":
                    raise DSLError("unterminated string literal on line %d" % line)
                if text[j] == "\\":
                    raise DSLError("escape sequences are not allowed in strings (line %d)" % line)
                j += 1
            if j >= n:
                raise DSLError("unterminated string literal on line %d" % line)
            toks.append(Tok("STRING", text[i + 1:j], line))
            i = j + 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and text[i + 1].isdigit()):
            m = NUM_RE.match(text, i)
            j = m.end()
            w = WORD_RE.match(text, j)
            if w.end() > j:
                j = w.end()
            raw = text[i:j]
            if FLOAT_FULL_RE.match(raw):
                if INT_RE.fullmatch(raw):
                    toks.append(Tok("NUMBER", int(raw), line))
                else:
                    toks.append(Tok("NUMBER", float(raw), line))
            elif DURATION_RE.match(raw):
                toks.append(Tok("DURATION", raw, line))
            else:
                raise DSLError("invalid numeric literal '%s' on line %d" % (raw, line))
            i = j
            continue
        if c.isalpha() or c == "_":
            m = IDENT_RE.match(text, i)
            toks.append(Tok("IDENT", m.group(0), line))
            i = m.end()
            continue
        for op in OPS:
            if text.startswith(op, i):
                if op in ("(", "["):
                    depth += 1
                elif op in (")", "]"):
                    depth = max(0, depth - 1)
                toks.append(Tok("OP", op, line))
                i += len(op)
                break
        else:
            raise DSLError("unexpected character %r on line %d" % (c, line))
    emit_newline()
    # Drop newlines directly followed by a ',' (leading-comma continuation)
    out = []
    for k, t in enumerate(toks):
        if t.kind == "NL" and k + 1 < len(toks) and toks[k + 1].kind == "OP" \
                and toks[k + 1].value == ",":
            continue
        out.append(t)
    return out


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------
class Lit:
    def __init__(self, value, typ):
        self.value = value
        self.typ = typ


class Col:
    def __init__(self, name):
        self.name = name


class Unary:
    def __init__(self, op, operand):
        self.op = op
        self.operand = operand


class Binary:
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right


class Call:
    def __init__(self, name, args):
        self.name = name
        self.args = args


class Cast:
    def __init__(self, expr, typ):
        self.expr = expr
        self.typ = typ


FUNCS = {"len": (1, 1), "day": (1, 1), "month": (1, 1), "year": (1, 1), "round": (1, 2),
         "coalesce": (2, 2), "starts_with": (2, 2), "ends_with": (2, 2),
         "contains": (2, 2), "lag": (2, 2), "lead": (2, 2), "param": (1, 1)}
STR_FUNCS = ("starts_with", "ends_with", "contains")
AGG_FUNCS = {"average", "median", "sum", "count", "std", "var", "min", "max"}
RESERVED = {"true", "false", "in", "as"}
CMP_OPS = {"<", "<=", ">", ">=", "==", "!="}
TYPES = (STRING, INT, FLOAT, BOOL, TIMESTAMP)
STAGES = ("pre", "post_agg")


def walk(node):
    yield node
    if isinstance(node, Unary):
        yield from walk(node.operand)
    elif isinstance(node, Binary):
        yield from walk(node.left)
        yield from walk(node.right)
    elif isinstance(node, Call):
        for a in node.args:
            yield from walk(a)
    elif isinstance(node, Cast):
        yield from walk(node.expr)


def col_names(node):
    return [n.name for n in walk(node) if isinstance(n, Col)]


class Program:
    def __init__(self):
        self.stmts = []
        self.schemas = {}          # name -> (base, [(name, type, expr, line)])
        self.schema_name = None
        self.pipeline_name = None
        self.params = {}           # name -> (type or None, default Lit or None)
        self.schema_fields = None  # resolved: list of (name, type, expr)
        self.param_values = {}     # name -> (type, value)


class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.pos = 0

    def peek(self, off=0):
        p = self.pos + off
        return self.toks[p] if p < len(self.toks) else None

    def next(self):
        t = self.peek()
        if t is None:
            raise DSLError("unexpected end of input")
        self.pos += 1
        return t

    def is_op(self, v, off=0):
        t = self.peek(off)
        return t is not None and t.kind == "OP" and t.value == v

    def is_ident(self, v=None, off=0):
        t = self.peek(off)
        return t is not None and t.kind == "IDENT" and (v is None or t.value == v)

    def expect_op(self, v):
        t = self.peek()
        if t is None or t.kind != "OP" or t.value != v:
            raise DSLError("expected '%s' %s" % (v, self._where(t)))
        self.pos += 1
        return t

    def expect_ident(self, what="identifier"):
        t = self.peek()
        if t is None or t.kind != "IDENT" or t.value in RESERVED:
            raise DSLError("expected %s %s" % (what, self._where(t)))
        self.pos += 1
        return t.value

    @staticmethod
    def _where(t):
        if t is None:
            return "at end of input"
        if t.kind == "NL":
            return "at end of line %d" % t.line
        return "near %r on line %d" % (t.value, t.line)

    # ---- program ----
    def skip_nl(self):
        while self.peek() is not None and self.peek().kind == "NL":
            self.pos += 1

    def end_of_item(self, closer="}"):
        """After a block item: require NL or the closing brace."""
        t = self.peek()
        if t is None:
            raise DSLError("unexpected end of input (missing '%s')" % closer)
        if t.kind == "NL":
            self.pos += 1
            return
        if t.kind == "OP" and t.value == closer:
            return
        raise DSLError("unexpected token %s" % self._where(t))

    def parse_program(self):
        self.skip_nl()
        if self.is_ident("schema") or self.is_ident("pipeline"):
            return self.parse_blocks()
        prog = Program()
        stmts = []
        while self.peek() is not None:
            if self.peek().kind == "NL":
                self.pos += 1
                continue
            stmts.append(self.parse_statement())
            t = self.peek()
            if t is not None:
                if t.kind != "NL":
                    raise DSLError("unexpected token %s" % self._where(t))
                self.pos += 1
        prog.stmts = stmts
        return prog

    def parse_type(self):
        t = self.peek()
        if t is None or t.kind != "IDENT" or t.value not in TYPES:
            raise DSLError("expected type (string, int, float, bool, timestamp) %s"
                           % self._where(t))
        self.pos += 1
        return t.value

    def parse_blocks(self):
        prog = Program()
        npipes = 0
        while True:
            self.skip_nl()
            t = self.peek()
            if t is None:
                break
            if self.is_ident("schema"):
                self.pos += 1
                name = self.expect_ident("schema name")
                if name in prog.schemas:
                    raise DSLError("duplicate schema '%s'" % name)
                base = None
                if self.is_ident("extends"):
                    self.pos += 1
                    base = self.expect_ident("base schema name")
                    if self.is_op(","):
                        raise DSLError("multiple inheritance is not allowed (schema '%s')" % name)
                self.skip_nl()
                self.expect_op("{")
                fields = []
                seen = set()
                while True:
                    self.skip_nl()
                    if self.is_op("}"):
                        self.pos += 1
                        break
                    ft = self.peek()
                    if ft is None:
                        raise DSLError("unterminated schema block '%s'" % name)
                    fname = self.expect_ident("field name")
                    if fname in seen:
                        raise DSLError("duplicate field '%s' in schema '%s'" % (fname, name))
                    seen.add(fname)
                    self.expect_op(":")
                    ftyp = self.parse_type()
                    expr = None
                    if self.is_op("="):
                        self.pos += 1
                        expr = self.parse_expr()
                    fields.append((fname, ftyp, expr, ft.line))
                    self.end_of_item()
                prog.schemas[name] = (base, fields)
            elif self.is_ident("pipeline"):
                self.pos += 1
                npipes += 1
                if npipes > 1:
                    raise DSLError("exactly one pipeline block is allowed")
                prog.pipeline_name = self.expect_ident("pipeline name")
                if not self.is_ident("using"):
                    raise DSLError("expected 'using <SchemaName>' %s" % self._where(self.peek()))
                self.pos += 1
                prog.schema_name = self.expect_ident("schema name")
                self.skip_nl()
                self.expect_op("{")
                nparams = 0
                while True:
                    self.skip_nl()
                    if self.is_op("}"):
                        self.pos += 1
                        break
                    if self.peek() is None:
                        raise DSLError("unterminated pipeline block")
                    if self.is_ident("params") and not self.is_op("(", 1):
                        nparams += 1
                        if nparams > 1:
                            raise DSLError("at most one params block is allowed")
                        self.pos += 1
                        self.skip_nl()
                        self.expect_op("{")
                        self.parse_params(prog)
                        self.end_of_item()
                        continue
                    prog.stmts.append(self.parse_statement())
                    self.end_of_item()
            else:
                raise DSLError("expected 'schema' or 'pipeline' block %s" % self._where(t))
            t = self.peek()
            if t is not None and t.kind != "NL":
                raise DSLError("unexpected token %s" % self._where(t))
        if npipes != 1:
            raise DSLError("exactly one pipeline block is required")
        return prog

    def parse_literal(self):
        t = self.peek()
        neg = False
        if self.is_op("-"):
            neg = True
            self.pos += 1
            t = self.peek()
        if t is None:
            raise DSLError("expected literal at end of input")
        if t.kind == "NUMBER":
            self.pos += 1
            v = -t.value if neg else t.value
            return Lit(v, INT if isinstance(v, int) else FLOAT)
        if neg:
            raise DSLError("expected numeric literal %s" % self._where(t))
        if t.kind == "STRING":
            self.pos += 1
            return Lit(t.value, STRING)
        if self.is_ident("true") or self.is_ident("false"):
            self.pos += 1
            return Lit(t.value == "true", BOOL)
        raise DSLError("expected literal %s" % self._where(t))

    def parse_params(self, prog):
        while True:
            self.skip_nl()
            if self.is_op("}"):
                self.pos += 1
                return
            if self.peek() is None:
                raise DSLError("unterminated params block")
            name = self.expect_ident("parameter name")
            if name in prog.params:
                raise DSLError("duplicate parameter '%s'" % name)
            typ = None
            default = None
            if self.is_op(":"):
                self.pos += 1
                typ = self.parse_type()
            if self.is_op("="):
                self.pos += 1
                default = self.parse_literal()
            prog.params[name] = (typ, default)
            self.end_of_item()

    def parse_statement(self):
        t = self.peek()
        if t.kind != "IDENT":
            raise DSLError("expected statement %s" % self._where(t))
        kw = t.value
        self.pos += 1
        if kw == "calc":
            name = self.expect_ident("calc name")
            self.expect_op("=")
            e = self.parse_expr()
            self.expect_op(":")
            typ = self.parse_type()
            stage = "pre"
            if self.is_op("@"):
                self.pos += 1
                if not self.is_ident("stage"):
                    raise DSLError("expected '@stage(...)' %s" % self._where(self.peek()))
                self.pos += 1
                self.expect_op("(")
                st = self.peek()
                if st is None or st.kind != "IDENT" or st.value not in STAGES:
                    raise DSLError("expected stage 'pre' or 'post_agg' %s" % self._where(st))
                self.pos += 1
                stage = st.value
                self.expect_op(")")
            return ("calc", (name, e, typ, stage), t.line)
        if kw == "filter":
            self.expect_op("(")
            e = self.parse_expr()
            self.expect_op(")")
            return ("filter", e, t.line)
        if kw == "apply":
            self.expect_op("(")
            e = self.parse_expr()
            self.expect_op(",")
            name = self.expect_ident("column name")
            self.expect_op(")")
            return ("apply", (e, name), t.line)
        if kw == "group_by":
            self.expect_op("(")
            cols = []

            def gcol():
                st = self.peek()
                if st is not None and st.kind == "STRING":
                    if not IDENT_RE.fullmatch(st.value):
                        raise DSLError("invalid column name %r in group_by" % st.value)
                    self.pos += 1
                    return st.value
                return self.expect_ident("column name")
            if self.is_op("["):
                self.pos += 1
                cols.append(gcol())
                while self.is_op(","):
                    self.pos += 1
                    cols.append(gcol())
                self.expect_op("]")
            else:
                cols.append(gcol())
            self.expect_op(")")
            if len(set(cols)) != len(cols):
                raise DSLError("duplicate column in group_by")
            return ("group_by", cols, t.line)
        if kw == "window":
            self.expect_op("(")
            d = self.next()
            if d.kind != "DURATION":
                raise DSLError("expected duration literal (e.g. 10m, 1h, 7d) %s" % self._where(d))
            m = DURATION_RE.match(d.value)
            amount = int(m.group(1))
            if amount <= 0:
                raise DSLError("window duration must be positive")
            mult = {"m": 60, "h": 3600, "d": 86400}[m.group(2)]
            self.expect_op(")")
            return ("window", amount * mult, t.line)
        if kw == "aggregate":
            aggs = [self.parse_agg_item()]
            while self.is_op(","):
                self.pos += 1
                aggs.append(self.parse_agg_item())
            aliases = [a[2] for a in aggs]
            if len(set(aliases)) != len(aliases):
                raise DSLError("duplicate aggregate alias")
            return ("aggregate", aggs, t.line)
        raise DSLError("unknown statement '%s' on line %d" % (kw, t.line))

    def parse_agg_item(self):
        t = self.peek()
        if t is None or t.kind != "IDENT" or t.value not in AGG_FUNCS:
            raise DSLError("expected aggregate function %s" % self._where(t))
        fn = t.value
        self.pos += 1
        self.expect_op("(")
        if self.is_op("*"):
            self.pos += 1
            if fn != "count":
                raise DSLError("only count may take '*'")
            col = None
        else:
            col = self.expect_ident("column name")
        self.expect_op(")")
        if not self.is_ident("as"):
            raise DSLError("expected 'as <alias>' %s" % self._where(self.peek()))
        self.pos += 1
        alias = self.expect_ident("alias")
        return (fn, col, alias)

    # ---- expressions ----
    def parse_expr(self):
        left = self.parse_and()
        while self.is_op("|"):
            self.pos += 1
            left = Binary("|", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_not()
        while self.is_op("&"):
            self.pos += 1
            left = Binary("&", left, self.parse_not())
        return left

    def parse_not(self):
        if self.is_op("!"):
            self.pos += 1
            return Unary("!", self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self):
        left = self.parse_add()
        t = self.peek()
        if t is not None and t.kind == "OP" and t.value in CMP_OPS:
            self.pos += 1
            right = self.parse_add()
            node = Binary(t.value, left, right)
        elif self.is_ident("in"):
            self.pos += 1
            right = self.parse_add()
            node = Binary("in", left, right)
        elif t is not None and t.kind == "IDENT" and t.value in STR_FUNCS \
                and not self.is_op("(", 1):
            self.pos += 1
            right = self.parse_add()
            node = Call(t.value, [left, right])
        else:
            return left
        t = self.peek()
        if (t is not None and t.kind == "OP" and t.value in CMP_OPS) or self.is_ident("in") \
                or (t is not None and t.kind == "IDENT" and t.value in STR_FUNCS):
            raise DSLError("chained comparisons are not allowed %s" % self._where(t))
        return node

    def parse_add(self):
        left = self.parse_mul()
        while self.is_op("+") or self.is_op("-"):
            op = self.next().value
            left = Binary(op, left, self.parse_mul())
        return left

    def parse_mul(self):
        left = self.parse_unary()
        while self.is_op("*") or self.is_op("/"):
            op = self.next().value
            left = Binary(op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.is_op("-"):
            self.pos += 1
            operand = self.parse_unary()
            if isinstance(operand, Lit) and operand.typ in NUMERIC:
                return Lit(-operand.value, operand.typ)
            return Unary("-", operand)
        if self.is_op("+"):
            self.pos += 1
            return Unary("+", self.parse_unary())
        return self.parse_primary()

    def parse_primary(self):
        t = self.peek()
        if t is None or t.kind == "NL":
            raise DSLError("expected expression %s" % self._where(t))
        if t.kind == "NUMBER":
            self.pos += 1
            return Lit(t.value, INT if isinstance(t.value, int) else FLOAT)
        if t.kind == "STRING":
            self.pos += 1
            return Lit(t.value, STRING)
        if t.kind == "OP" and t.value == "(":
            self.pos += 1
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if t.kind == "IDENT":
            if t.value == "true":
                self.pos += 1
                return Lit(True, BOOL)
            if t.value == "false":
                self.pos += 1
                return Lit(False, BOOL)
            if t.value in RESERVED:
                raise DSLError("unexpected keyword %s" % self._where(t))
            self.pos += 1
            if t.value == "cast" and self.is_op("("):
                self.pos += 1
                e = self.parse_expr()
                if not self.is_ident("as"):
                    raise DSLError("expected 'as <type>' in cast %s" % self._where(self.peek()))
                self.pos += 1
                typ = self.parse_type()
                self.expect_op(")")
                return Cast(e, typ)
            if self.is_op("("):
                if t.value not in FUNCS:
                    raise DSLError("unknown function '%s' on line %d" % (t.value, t.line))
                self.pos += 1
                args = []
                if not self.is_op(")"):
                    args.append(self.parse_expr())
                    while self.is_op(","):
                        self.pos += 1
                        args.append(self.parse_expr())
                self.expect_op(")")
                lo, hi = FUNCS[t.value]
                if not (lo <= len(args) <= hi):
                    raise DSLError("wrong number of arguments to %s()" % t.value)
                if t.value == "param" and not (isinstance(args[0], Lit)
                                               and args[0].typ == STRING):
                    raise DSLError("param() requires a quoted parameter name")
                return Call(t.value, args)
            return Col(t.value)
        raise DSLError("unexpected token %s" % self._where(t))


def parse_dsl(text):
    prog = Parser(tokenize(text)).parse_program()
    stmts = prog.stmts
    counts = {}
    names = set()
    for kind, payload, _ in stmts:
        if kind == "calc":
            if payload[0] in names:
                raise DSLError("duplicate calc '%s'" % payload[0])
            names.add(payload[0])
    for kind, _, _ in stmts:
        counts[kind] = counts.get(kind, 0) + 1
    if counts.get("aggregate", 0) != 1:
        raise DSLError("exactly one aggregate statement is required (found %d)"
                       % counts.get("aggregate", 0))
    if counts.get("group_by", 0) > 1:
        raise DSLError("at most one group_by statement is allowed")
    if counts.get("window", 0) > 1:
        raise DSLError("at most one window statement is allowed")
    return prog


def legal_override(old, new):
    return old == new or (old == INT and new == FLOAT)


def resolve_schema(prog, name, stack=()):
    if name not in prog.schemas:
        raise DSLError("unknown schema '%s'" % name)
    if name in stack:
        raise DSLError("circular schema inheritance: %s" % " -> ".join(stack + (name,)))
    base, own = prog.schemas[name]
    fields = []
    if base is not None:
        fields = [list(f) for f in resolve_schema(prog, base, stack + (name,))]
    idx = {f[0]: i for i, f in enumerate(fields)}
    for fname, ftyp, expr, _ in own:
        if fname in idx:
            f = fields[idx[fname]]
            if not legal_override(f[1], ftyp):
                raise TypeErr("illegal type override of '%s' in schema '%s': %s -> %s"
                              % (fname, name, f[1], ftyp))
            f[1] = ftyp
            if expr is not None:
                f[2] = expr
        else:
            idx[fname] = len(fields)
            fields.append([fname, ftyp, expr])
    return [tuple(f) for f in fields]


def calc_type_ok(inferred, declared):
    return inferred == declared or (inferred == INT and declared == FLOAT)


def validate_schema_fields(fields):
    env = {}
    names = [f[0] for f in fields]
    for i, (fname, ftyp, expr) in enumerate(fields):
        if expr is not None:
            for c in col_names(expr):
                if c not in env:
                    if c in names:
                        raise DSLError("schema field '%s' references '%s' before it is declared"
                                       % (fname, c))
                    raise DSLError("schema field '%s' references unknown field '%s'" % (fname, c))
            t = typecheck(expr, env, "row")
            if not calc_type_ok(t, ftyp):
                raise TypeErr("calculated field '%s' declared %s but expression is %s"
                              % (fname, ftyp, t))
        env[fname] = ftyp


INT_PARAM_RE = re.compile(r"^[+-]?\d+$")


def parse_param_value(name, typ, raw, tz):
    s = raw.strip()
    try:
        if typ == STRING:
            return raw
        if typ == INT:
            if not INT_PARAM_RE.match(s):
                raise ValueError()
            return int(s)
        if typ == FLOAT:
            return parse_float(s)
        if typ == BOOL:
            if s.lower() not in ("true", "false"):
                raise ValueError()
            return s.lower() == "true"
        if typ == TIMESTAMP:
            return parse_iso(s, tz)
    except (ValueError, OverflowError):
        pass
    raise TypeErr("parameter '%s' value %r is not a valid %s" % (name, raw, typ))


def resolve_params(prog, cli, tz):
    values = {}
    for name, (typ, default) in prog.params.items():
        if typ is None:
            typ = default.typ if default is not None else STRING
        if name in cli:
            values[name] = (typ, parse_param_value(name, typ, cli[name], tz))
        elif default is not None:
            v = default.value
            if typ == default.typ:
                pass
            elif typ == FLOAT and default.typ == INT:
                v = float(v)
            elif typ == TIMESTAMP and default.typ == STRING:
                v = parse_param_value(name, typ, v, tz)
            else:
                raise TypeErr("parameter '%s' default is %s, declared %s"
                              % (name, default.typ, typ))
            values[name] = (typ, v)
        else:
            raise DSLError("parameter '%s' has no default and was not provided" % name)
    return values


def subst_params(node, params):
    if isinstance(node, Call) and node.name == "param":
        name = node.args[0].value
        if name not in params:
            raise DSLError("unknown parameter '%s'" % name)
        typ, v = params[name]
        lit = Lit(v, typ)
        lit.from_param = True
        return lit
    if isinstance(node, Unary):
        return Unary(node.op, subst_params(node.operand, params))
    if isinstance(node, Binary):
        return Binary(node.op, subst_params(node.left, params), subst_params(node.right, params))
    if isinstance(node, Call):
        return Call(node.name, [subst_params(a, params) for a in node.args])
    if isinstance(node, Cast):
        return Cast(subst_params(node.expr, params), node.typ)
    return node


def prepare(prog, cli_params, tz):
    """Resolve schemas and params; substitute params into all expressions."""
    params = resolve_params(prog, cli_params, tz)
    prog.param_values = params

    def sub(e):
        return subst_params(e, params) if e is not None else None

    for sname in list(prog.schemas):
        base, own = prog.schemas[sname]
        prog.schemas[sname] = (base, [(f, t, sub(e), ln) for f, t, e, ln in own])
    new = []
    for kind, payload, line in prog.stmts:
        if kind in ("filter",):
            payload = sub(payload)
        elif kind == "apply":
            payload = (sub(payload[0]), payload[1])
        elif kind == "calc":
            n, e, t, st = payload
            payload = (n, sub(e), t, st)
        new.append((kind, payload, line))
    prog.stmts = new
    if prog.schema_name is not None:
        # Resolve every schema (detects cycles / illegal overrides everywhere)
        for sname in prog.schemas:
            resolve_schema(prog, sname)
        prog.schema_fields = resolve_schema(prog, prog.schema_name)
        for sname in prog.schemas:
            validate_schema_fields(resolve_schema(prog, sname))


# --------------------------------------------------------------------------
# Type checking
# --------------------------------------------------------------------------
def typecheck(node, schema, stage="row"):
    if isinstance(node, Lit):
        return node.typ
    if isinstance(node, Col):
        if node.name not in schema:
            raise TypeErr("unknown column '%s'" % node.name)
        return schema[node.name]
    if isinstance(node, Unary):
        t = typecheck(node.operand, schema, stage)
        if node.op == "!":
            if t != BOOL:
                raise TypeErr("'!' requires a boolean operand, got %s" % t)
            return BOOL
        if t not in NUMERIC:
            raise TypeErr("unary '%s' requires a numeric operand, got %s" % (node.op, t))
        return t
    if isinstance(node, Binary):
        op = node.op
        if op == "in":
            if not (isinstance(node.left, Lit) and node.left.typ == STRING):
                raise TypeErr("left side of 'in' must be a string literal")
            if not isinstance(node.right, Col):
                raise TypeErr("right side of 'in' must be a string column")
            rt = typecheck(node.right, schema, stage)
            if rt != STRING:
                raise TypeErr("right side of 'in' must be a string column, got %s" % rt)
            return BOOL
        lt = typecheck(node.left, schema, stage)
        rt = typecheck(node.right, schema, stage)
        if op in ("&", "|"):
            if lt != BOOL or rt != BOOL:
                raise TypeErr("'%s' requires boolean operands, got %s and %s" % (op, lt, rt))
            return BOOL
        if op in CMP_OPS:
            if lt in NUMERIC and rt in NUMERIC:
                return BOOL
            if lt == rt and lt in (STRING, TIMESTAMP):
                return BOOL
            if lt == rt == BOOL and op in ("==", "!="):
                return BOOL
            raise TypeErr("cannot compare %s with %s using '%s'" % (lt, rt, op))
        if op in ("+", "-", "*", "/"):
            if lt not in NUMERIC or rt not in NUMERIC:
                raise TypeErr("'%s' requires numeric operands, got %s and %s" % (op, lt, rt))
            if op == "/":
                return FLOAT
            return INT if (lt == INT and rt == INT) else FLOAT
        raise TypeErr("unknown operator '%s'" % op)
    if isinstance(node, Cast):
        src = typecheck(node.expr, schema, stage)
        dst = node.typ
        ok = (src == dst or dst == STRING or src == STRING
              or (src in NUMERIC and dst in NUMERIC)
              or (src == BOOL and dst in NUMERIC) or (src in NUMERIC and dst == BOOL))
        if not ok:
            raise TypeErr("cannot cast %s to %s" % (src, dst))
        return dst
    if isinstance(node, Call) and node.name in ("lag", "lead"):
        if stage != "post":
            raise DSLError("%s() is only allowed in @stage(post_agg) calcs" % node.name)
        k = node.args[1]
        if not isinstance(k, Lit):
            raise DSLError("%s() offset must be an integer literal or int param" % node.name)
        if k.typ != INT:
            raise TypeErr("%s() offset must be an int, got %s" % (node.name, k.typ))
        if k.value <= 0:
            if getattr(k, "from_param", False):
                raise RuntimeErr("%s() offset must be positive, got %d" % (node.name, k.value))
            raise DSLError("%s() offset must be a positive integer" % node.name)
        return typecheck(node.args[0], schema, stage)
    if isinstance(node, Call) and node.name == "param":
        raise DSLError("unknown parameter '%s'" % node.args[0].value)
    if isinstance(node, Call):
        ats = [typecheck(a, schema, stage) for a in node.args]
        if node.name == "coalesce":
            a, b = ats
            if a == b:
                return a
            if a in NUMERIC and b in NUMERIC:
                return FLOAT
            raise TypeErr("coalesce() arguments must have the same type, got %s and %s" % (a, b))
        if node.name in STR_FUNCS:
            if ats[0] != STRING or ats[1] != STRING:
                raise TypeErr("%s() requires string arguments, got %s and %s"
                              % (node.name, ats[0], ats[1]))
            return BOOL
        if node.name == "len":
            if ats[0] != STRING:
                raise TypeErr("len() requires a string argument, got %s" % ats[0])
            return INT
        if node.name in ("day", "month", "year"):
            if ats[0] != TIMESTAMP:
                raise TypeErr("%s() requires a timestamp argument, got %s" % (node.name, ats[0]))
            return INT
        if node.name == "round":
            if ats[0] not in NUMERIC:
                raise TypeErr("round() requires a numeric argument, got %s" % ats[0])
            if len(ats) > 1 and ats[1] != INT:
                raise TypeErr("round() digits must be an integer, got %s" % ats[1])
            return FLOAT
    raise TypeErr("invalid expression")


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------
def round_half_away(x, digits):
    if x is None:
        return None
    d = Decimal(repr(float(x)))
    q = Decimal(1).scaleb(-digits)
    try:
        r = d.quantize(q, rounding=ROUND_HALF_UP)
    except Exception:
        return float(x)
    return check_finite(float(r))


def evaluate(node, row, ctx=None):
    if isinstance(node, Lit):
        return node.value
    if isinstance(node, Col):
        return row.get(node.name)
    if isinstance(node, Unary):
        v = evaluate(node.operand, row, ctx)
        if node.op == "!":
            return None if v is None else (not v)
        if v is None:
            return None
        return -v if node.op == "-" else v
    if isinstance(node, Binary):
        op = node.op
        if op == "&":
            l = evaluate(node.left, row, ctx)
            if not l:
                return False
            return bool(evaluate(node.right, row, ctx))
        if op == "|":
            l = evaluate(node.left, row, ctx)
            if l:
                return True
            return bool(evaluate(node.right, row, ctx))
        l = evaluate(node.left, row, ctx)
        r = evaluate(node.right, row, ctx)
        if op == "in":
            if l is None or r is None:
                return False
            return l in r
        if op in CMP_OPS:
            if l is None or r is None:
                if op == "==":
                    return l is None and r is None
                if op == "!=":
                    return not (l is None and r is None)
                return False
            if op == "<":
                return l < r
            if op == "<=":
                return l <= r
            if op == ">":
                return l > r
            if op == ">=":
                return l >= r
            if op == "==":
                return l == r
            return l != r
        if l is None or r is None:
            return None
        try:
            if op == "+":
                res = l + r
            elif op == "-":
                res = l - r
            elif op == "*":
                res = l * r
            else:
                if r == 0:
                    raise RuntimeErr("division by zero")
                res = l / r
        except OverflowError:
            raise RuntimeErr("numeric overflow")
        return check_finite(res)
    if isinstance(node, Cast):
        return do_cast(evaluate(node.expr, row, ctx), node.typ)
    if isinstance(node, Call) and node.name in ("lag", "lead"):
        if ctx is None:
            return None
        rows, idx = ctx
        k = node.args[1].value
        j = idx - k if node.name == "lag" else idx + k
        if j < 0 or j >= len(rows):
            return None
        return evaluate(node.args[0], rows[j], (rows, j))
    if isinstance(node, Call) and node.name == "coalesce":
        a = evaluate(node.args[0], row, ctx)
        if a is None or (isinstance(a, float) and math.isnan(a)):
            return evaluate(node.args[1], row, ctx)
        return a
    if isinstance(node, Call):
        args = [evaluate(a, row, ctx) for a in node.args]
        v = args[0]
        if node.name in STR_FUNCS:
            w = args[1]
            if v is None or w is None:
                return False
            if node.name == "starts_with":
                return v.startswith(w)
            if node.name == "ends_with":
                return v.endswith(w)
            return w in v
        if v is None:
            return None
        if node.name == "len":
            return len(v)
        if node.name == "day":
            return v.astimezone(timezone.utc).day
        if node.name == "month":
            return v.astimezone(timezone.utc).month
        if node.name == "year":
            return v.astimezone(timezone.utc).year
        if node.name == "round":
            digits = args[1] if len(args) > 1 else 0
            if digits is None:
                return None
            return round_half_away(v, int(digits))
    raise RuntimeErr("cannot evaluate expression")


DEFAULT_TZ = [timezone.utc]


def do_cast(v, typ):
    if v is None:
        return None
    try:
        if typ == STRING:
            if isinstance(v, bool):
                return "true" if v else "false"
            if isinstance(v, datetime):
                return fmt_ts(v)
            return str(v)
        if typ == INT:
            if isinstance(v, str):
                s = v.strip()
                if INT_PARAM_RE.match(s):
                    return int(s)
                return int(parse_float(s))
            return int(v)
        if typ == FLOAT:
            if isinstance(v, str):
                return parse_float(v.strip())
            return check_finite(float(v))
        if typ == BOOL:
            if isinstance(v, str):
                s = v.strip().lower()
                if s not in ("true", "false"):
                    raise ValueError()
                return s == "true"
            return bool(v)
        if typ == TIMESTAMP:
            if isinstance(v, datetime):
                return v
            return parse_iso(str(v), DEFAULT_TZ[0])
    except (ValueError, OverflowError):
        pass
    raise RuntimeErr("cannot cast %r to %s" % (v, typ))


# --------------------------------------------------------------------------
# Timestamps
# --------------------------------------------------------------------------
ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})"
    r"(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?)?"
    r"\s*(Z|z|[+-]\d{2}(?::?\d{2})?)?$"
)


def parse_iso(s, default_tz):
    m = ISO_RE.match(s.strip())
    if not m:
        raise ValueError("invalid ISO 8601 timestamp: %r" % s)
    y, mo, d, hh, mi, ss, frac, off = m.groups()
    micro = 0
    if frac:
        micro = int((frac + "000000")[:6])
    dt = datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0), int(ss or 0), micro)
    if off is None:
        return attach_tz(dt, default_tz)
    if off in ("Z", "z"):
        return dt.replace(tzinfo=timezone.utc)
    sign = 1 if off[0] == "+" else -1
    body = off[1:].replace(":", "")
    oh = int(body[:2])
    om = int(body[2:4]) if len(body) > 2 else 0
    return dt.replace(tzinfo=timezone(sign * timedelta(hours=oh, minutes=om)))


def attach_tz(dt, tz):
    if tz is timezone.utc:
        return dt.replace(tzinfo=timezone.utc)
    return dt.replace(tzinfo=tz)


def make_ts_parser(fmt, tz):
    if fmt is None:
        return lambda s: parse_iso(s, tz)

    def p(s):
        dt = datetime.strptime(s.strip(), fmt)
        if dt.tzinfo is None:
            dt = attach_tz(dt, tz)
        return dt
    return p


def fmt_ts(dt):
    u = dt.astimezone(timezone.utc)
    s = u.strftime("%Y-%m-%dT%H:%M:%S")
    if u.microsecond:
        s += (".%06d" % u.microsecond).rstrip("0")
    return s + "Z"


def epoch_us(dt):
    return (dt - EPOCH) // timedelta(microseconds=1)


# --------------------------------------------------------------------------
# CSV loading
# --------------------------------------------------------------------------
INT_VAL_RE = re.compile(r"^[+-]?\d+$")


def parse_float(s):
    v = float(s)
    if not math.isfinite(v):
        raise ValueError("non-finite")
    return v


def infer_type(values):
    vals = [v.strip() for v in values if v.strip() != ""]
    if not vals:
        return STRING
    if all(INT_VAL_RE.match(v) for v in vals):
        return INT
    try:
        for v in vals:
            parse_float(v)
        return FLOAT
    except ValueError:
        pass
    if all(v.lower() in ("true", "false") for v in vals):
        return BOOL
    return STRING


def load_csv(path, ts_parser, declared=None):
    declared = declared or {}
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            try:
                header = next(reader)
            except StopIteration:
                raise IOErr("CSV file is empty (header row required)")
            raw_rows = list(reader)
    except IOErr:
        raise
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        raise IOErr("cannot read CSV '%s': %s" % (path, e))
    header = [h.strip() for h in header]
    if len(set(header)) != len(header):
        raise IOErr("duplicate column names in CSV header")
    missing = [c for c in REQUIRED if c not in header]
    missing += [c for c in declared if c not in header and c not in REQUIRED]
    if missing:
        raise IOErr("CSV is missing required column(s): %s" % ", ".join(missing))
    rows_raw = []
    for lineno, r in enumerate(raw_rows, start=2):
        if not r or (len(r) == 1 and r[0].strip() == ""):
            continue
        if len(r) != len(header):
            raise IOErr("CSV row %d has %d fields, expected %d" % (lineno, len(r), len(header)))
        rows_raw.append((lineno, r))

    schema = {}
    for idx, h in enumerate(header):
        if h in declared:
            schema[h] = declared[h]
        elif h in REQUIRED:
            schema[h] = REQUIRED[h]
        else:
            schema[h] = infer_type([r[idx] for _, r in rows_raw])

    rows = []
    for lineno, r in rows_raw:
        row = {}
        for idx, h in enumerate(header):
            s = r[idx]
            t = schema[h]
            st = s.strip()
            try:
                if t == STRING:
                    v = s
                elif st == "":
                    if h in REQUIRED:
                        raise ValueError("empty value")
                    v = None
                elif t == TIMESTAMP:
                    v = ts_parser(st)
                elif t == FLOAT:
                    v = parse_float(st)
                elif t == INT:
                    v = int(st)
                elif t == BOOL:
                    v = st.lower() == "true"
                else:
                    v = s
            except (ValueError, OverflowError) as e:
                raise TypeErr("invalid %s value %r in column '%s' at CSV line %d"
                              % (t, s, h, lineno))
            row[h] = v
        rows.append(row)
    return schema, rows


# --------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------
def compute_agg(fn, values, nrows):
    if fn == "count":
        return nrows if values is None else len(values)
    if not values:
        return None
    n = len(values)
    if fn == "sum":
        res = sum(values)
    elif fn == "average":
        res = sum(values) / n
    elif fn == "median":
        s = sorted(values)
        mid = n // 2
        res = s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2
    elif fn in ("var", "std"):
        mean = sum(values) / n
        res = sum((v - mean) ** 2 for v in values) / n
        if fn == "std":
            res = math.sqrt(res)
    elif fn == "min":
        res = min(values)
    elif fn == "max":
        res = max(values)
    else:
        raise RuntimeErr("unknown aggregate %s" % fn)
    return check_finite(res)


def sort_key_value(v):
    if v is None:
        return (0, 0)
    if isinstance(v, datetime):
        return (1, epoch_us(v))
    if isinstance(v, bool):
        return (1, int(v))
    return (1, v)


def json_value(v):
    if isinstance(v, datetime):
        return fmt_ts(v)
    if isinstance(v, float):
        check_finite(v)
    return v


# --------------------------------------------------------------------------
# Pipeline
# --------------------------------------------------------------------------
def agg_result_type(fn, coltype):
    if fn == "count":
        return INT
    if fn in ("sum", "min", "max"):
        return coltype
    return FLOAT


def coerce_calc(v, typ):
    if typ == FLOAT and isinstance(v, int) and not isinstance(v, bool):
        return float(v)
    return v


def run(prog, schema, rows):
    stmts = prog.stmts
    schema = dict(schema)
    group_cols = None
    window_secs = None
    aggs = None
    for kind, payload, _ in stmts:
        if kind == "group_by":
            group_cols = payload
        elif kind == "window":
            window_secs = payload
        elif kind == "aggregate":
            aggs = payload
    agg_aliases = {a[2] for a in aggs}
    apply_names = {p[1] for k, p, _ in stmts if k == "apply"}

    row_ops = []
    # 1) schema-level calculated fields (stage pre)
    for fname, ftyp, expr in (prog.schema_fields or []):
        if expr is not None:
            schema[fname] = ftyp
            row_ops.append(("calc", (expr, fname, ftyp)))
    # 2) pipeline-level pre calcs
    post_calcs = []
    for kind, payload, _ in stmts:
        if kind != "calc":
            continue
        name, expr, typ, stage = payload
        if stage == "post_agg":
            post_calcs.append(payload)
            continue
        if name in schema or name in apply_names:
            raise DSLError("calc '%s' collides with an existing field" % name)
        for c in col_names(expr):
            if c not in schema and c in agg_aliases:
                raise DSLError("pre-stage calc '%s' cannot reference aggregate alias '%s'"
                               % (name, c))
        t = typecheck(expr, schema, "row")
        if not calc_type_ok(t, typ):
            raise TypeErr("calc '%s' declared %s but expression is %s" % (name, typ, t))
        schema[name] = typ
        row_ops.append(("calc", (expr, name, typ)))
    # 3) filter / apply in order
    for kind, payload, _ in stmts:
        if kind == "filter":
            t = typecheck(payload, schema, "row")
            if t != BOOL:
                raise TypeErr("filter expression must be boolean, got %s" % t)
            row_ops.append(("filter", payload))
        elif kind == "apply":
            expr, name = payload
            t = typecheck(expr, schema, "row")
            schema[name] = t
            row_ops.append(("apply", (expr, name)))

    if group_cols:
        for c in group_cols:
            if c not in schema:
                raise TypeErr("unknown group_by column '%s'" % c)
    if window_secs is not None:
        if schema.get("timestamp") != TIMESTAMP:
            raise TypeErr("window requires a 'timestamp' column of type timestamp")
    for fn, col, alias in aggs:
        if col is None:
            continue
        if col not in schema:
            raise TypeErr("unknown aggregate column '%s'" % col)
        if fn != "count" and schema[col] not in NUMERIC:
            raise TypeErr("%s() requires a numeric column, '%s' is %s" % (fn, col, schema[col]))

    # Post-aggregation typing environment
    post_env = {}
    if window_secs is not None:
        post_env["window_start"] = TIMESTAMP
        post_env["window_end"] = TIMESTAMP
    for c in (group_cols or []):
        post_env[c] = schema[c]
    for fn, col, alias in aggs:
        post_env[alias] = agg_result_type(fn, schema.get(col))
    for name, expr, typ, stage in post_calcs:
        if name in post_env or name in ("window_start", "window_end"):
            raise DSLError("post_agg calc '%s' collides with an existing output field" % name)
        t = typecheck(expr, post_env, "post")
        if not calc_type_ok(t, typ):
            raise TypeErr("calc '%s' declared %s but expression is %s" % (name, typ, t))
        post_env[name] = typ

    # Row-level pipeline
    out_rows = []
    for row in rows:
        row = dict(row)
        keep = True
        for kind, p in row_ops:
            if kind == "filter":
                if not evaluate(p, row):
                    keep = False
                    break
            elif kind == "calc":
                expr, name, typ = p
                row[name] = coerce_calc(evaluate(expr, row), typ)
            else:
                expr, name = p
                row[name] = evaluate(expr, row)
        if keep:
            out_rows.append(row)

    win_us = window_secs * 1000000 if window_secs is not None else None
    buckets = {}
    for row in out_rows:
        key = []
        if win_us is not None:
            ts = row.get("timestamp")
            if ts is None:
                continue
            key.append((epoch_us(ts) // win_us) * win_us)
        if group_cols:
            for c in group_cols:
                key.append(row.get(c))
        buckets.setdefault(tuple(key), []).append(row)

    sorted_aggs = sorted(aggs, key=lambda a: a[2])

    def agg_obj(brows):
        obj = {}
        for fn, col, alias in sorted_aggs:
            if col is None:
                vals = None
            else:
                vals = [r.get(col) for r in brows if r.get(col) is not None]
            obj[alias] = compute_agg(fn, vals, len(brows))
        return obj

    single = win_us is None and not group_cols
    objs = []
    if single:
        objs.append(agg_obj(out_rows))
    else:
        def bkey(k):
            return tuple(sort_key_value(v) for v in k)

        for key in sorted(buckets, key=bkey):
            obj = {}
            rest = list(key)
            if win_us is not None:
                start_us = rest.pop(0)
                start = EPOCH + timedelta(microseconds=start_us)
                obj["window_start"] = start
                obj["window_end"] = start + timedelta(microseconds=win_us)
            if group_cols:
                for c, v in zip(group_cols, rest):
                    obj[c] = v
            obj.update(agg_obj(buckets[key]))
            objs.append(obj)

    # Post-aggregation calcs, evaluated calc-by-calc over the sorted result
    for name, expr, typ, stage in post_calcs:
        vals = [coerce_calc(evaluate(expr, objs[i], (objs, i)), typ) for i in range(len(objs))]
        for o, v in zip(objs, vals):
            o[name] = v
    post_names = sorted(p[0] for p in post_calcs)

    result = []
    for o in objs:
        out = {}
        if win_us is not None:
            out["window_start"] = o["window_start"]
            out["window_end"] = o["window_end"]
        for c in (group_cols or []):
            out[c] = o[c]
        for _, _, alias in sorted_aggs:
            out[alias] = o[alias]
        for n in post_names:
            out[n] = o[n]
        result.append({k: json_value(v) for k, v in out.items()})
    return result[0] if single else result


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise IOErr("invalid arguments: %s" % message)


def resolve_tz(name):
    if name in ("UTC", "Z", "utc", "Etc/UTC"):
        return timezone.utc
    if ZoneInfo is None:
        raise IOErr("timezone support unavailable")
    try:
        return ZoneInfo(name)
    except Exception:
        raise IOErr("unknown timezone '%s'" % name)


def main(argv=None):
    ap = ArgParser(prog="mtl.py", add_help=True)
    ap.add_argument("--csv", required=True)
    ap.add_argument("--dsl", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--tz", default="UTC")
    ap.add_argument("--timestamp-format", dest="timestamp_format", default=None)
    ap.add_argument("--strict", action="store_true", default=False)
    ap.add_argument("--param", action="append", nargs="+", default=[])
    args = ap.parse_args(argv)
    cli_params = {}
    for group in args.param:
        for kv in group:
            if "=" not in kv:
                raise IOErr("invalid --param %r (expected key=value)" % kv)
            k, v = kv.split("=", 1)
            k = k.strip()
            if not IDENT_RE.fullmatch(k):
                raise IOErr("invalid --param name %r" % k)
            cli_params[k] = v

    # Read DSL
    if args.dsl == "-":
        try:
            dsl_text = sys.stdin.read()
        except (OSError, UnicodeDecodeError) as e:
            raise IOErr("cannot read DSL from stdin: %s" % e)
    else:
        try:
            with open(args.dsl, "r", encoding="utf-8-sig") as f:
                dsl_text = f.read()
        except (OSError, UnicodeDecodeError) as e:
            raise IOErr("cannot read DSL '%s': %s" % (args.dsl, e))

    prog = parse_dsl(dsl_text)
    tz = resolve_tz(args.tz)
    DEFAULT_TZ[0] = tz
    prepare(prog, cli_params, tz)
    declared = {}
    if prog.schema_fields is not None:
        declared = {n: t for n, t, e in prog.schema_fields if e is None}
    schema, rows = load_csv(args.csv, make_ts_parser(args.timestamp_format, tz), declared)
    result = run(prog, schema, rows)

    try:
        text = json.dumps(result, ensure_ascii=False, allow_nan=False)
    except ValueError:
        raise RuntimeErr("non-finite numeric result")
    if args.out and args.out not in ("-", "stdout"):
        try:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(text + "\n")
        except OSError as e:
            raise IOErr("cannot write output '%s': %s" % (args.out, e))
    else:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
    return 0


def entry():
    try:
        code = main()
    except MTLError as e:
        msg = " ".join(str(e.msg).splitlines())
        sys.stderr.write("ERROR:%s:%s\n" % (e.kind, msg))
        code = e.code
    except RecursionError:
        sys.stderr.write("ERROR:bad_dsl:expression nesting too deep\n")
        code = 1
    sys.exit(code)


if __name__ == "__main__":
    entry()
