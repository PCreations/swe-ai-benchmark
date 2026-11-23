#!/usr/bin/env python3
"""MTL - Metric Transform Language CLI.

Reads CSV/TSV(.gz)/Parquet inputs and a DSL pipeline, emits deterministic JSON.
"""
import argparse
import csv
import glob
import gzip
import os
import zlib
import io
import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, Context, InvalidOperation

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class MTLError(Exception):
    kind = "runtime_error"
    code = 4

    def __init__(self, message):
        super().__init__(message)
        self.message = message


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


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------

INT = "int"
FLOAT = "float"
STRING = "string"
BOOL = "bool"
TIMESTAMP = "timestamp"
NUMERIC = (INT, FLOAT)

UTC = timezone.utc
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def is_numeric(t):
    return t in NUMERIC


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

class Tok:
    __slots__ = ("kind", "value", "line", "col", "raw")

    def __init__(self, kind, value, line, col, raw=None):
        self.kind = kind
        self.value = value
        self.line = line
        self.col = col
        self.raw = raw

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.value)


NUM_RE = re.compile(r"(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?")
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
OPS = ["<=", ">=", "==", "!=", "<", ">", "&", "|", "!", "(", ")", "[", "]",
       ",", "+", "-", "*", "/", "{", "}", ":", "=", "@"]


def tokenize(text):
    toks = []
    i = 0
    n = len(text)
    line = 1
    line_start = 0
    while i < n:
        c = text[i]
        col = i - line_start + 1
        if c == "\n":
            toks.append(Tok("NL", None, line, col))
            i += 1
            line += 1
            line_start = i
            continue
        if c in " \t\r\f\v":
            i += 1
            continue
        if c == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c == "'" or c == '"':
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                if text[j] == "\\":
                    raise DSLError("escape sequences are not allowed in string literals (line %d)" % line)
                j += 1
            if j >= n or text[j] != c:
                raise DSLError("unterminated string literal (line %d)" % line)
            toks.append(Tok("STR", text[i + 1:j], line, col))
            i = j + 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and text[i + 1].isdigit()):
            m = NUM_RE.match(text, i)
            end = m.end()
            if end < n and (text[end].isalnum() or text[end] == "_"):
                # duration literal such as 10m (or garbage)
                j = end
                while j < n and (text[j].isalnum() or text[j] == "_"):
                    j += 1
                toks.append(Tok("DUR", text[i:j], line, col))
                i = j
                continue
            raw = m.group(0)
            if m.group(2) is None and "." not in raw:
                toks.append(Tok("NUM", int(raw), line, col, raw))
            else:
                toks.append(Tok("NUM", float(raw), line, col, raw))
            i = end
            continue
        if c.isalpha() or c == "_":
            m = IDENT_RE.match(text, i)
            toks.append(Tok("ID", m.group(0), line, col))
            i = m.end()
            continue
        for op in OPS:
            if text.startswith(op, i):
                toks.append(Tok("OP", op, line, col))
                i += len(op)
                break
        else:
            raise DSLError("unexpected character %r at line %d col %d" % (c, line, col))
    return toks


def split_statements(toks):
    """Split token list into statements (lists of tokens)."""
    stmts = []
    cur = []
    depth = 0
    idx = 0
    n = len(toks)
    while idx < n:
        t = toks[idx]
        if t.kind == "NL":
            if depth > 0:
                idx += 1
                continue
            if cur and cur[-1].kind == "OP" and cur[-1].value == ",":
                idx += 1
                continue
            if len(cur) == 1 and cur[0].kind == "ID" and cur[0].value == "aggregate":
                idx += 1
                continue
            # look ahead: next significant token is a comma -> continuation
            j = idx + 1
            while j < n and toks[j].kind == "NL":
                j += 1
            if cur and j < n and toks[j].kind == "OP" and toks[j].value == ",":
                idx = j
                continue
            if cur:
                stmts.append(cur)
                cur = []
            idx += 1
            continue
        if t.kind == "OP" and t.value in ("(", "["):
            depth += 1
        elif t.kind == "OP" and t.value in (")", "]"):
            depth -= 1
            if depth < 0:
                raise DSLError("unbalanced closing %r at line %d" % (t.value, t.line))
        cur.append(t)
        idx += 1
    if depth != 0:
        raise DSLError("unbalanced parentheses")
    if cur:
        stmts.append(cur)
    return stmts


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

RESERVED = {"true", "false", "in"}
FUNCS = {"len": 1, "day": 1, "month": 1, "year": 1, "round": (1, 2),
         "lag": 2, "lead": 2, "coalesce": 2,
         "starts_with": 2, "ends_with": 2, "contains": 2}
STR_OPS = {"starts_with", "ends_with", "contains"}
TYPE_NAMES = {"string": STRING, "int": INT, "float": FLOAT, "bool": BOOL, "timestamp": TIMESTAMP}
AGG_FUNCS = {"average", "median", "sum", "count", "std", "var", "min", "max"}
STATEMENTS = {"filter", "apply", "group_by", "window", "aggregate", "calc"}
CMP_OPS = {"<", "<=", ">", ">=", "==", "!="}


class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.pos = 0

    def peek(self, off=0):
        p = self.pos + off
        if p < len(self.toks):
            return self.toks[p]
        return None

    def at_end(self):
        return self.pos >= len(self.toks)

    def next(self):
        t = self.peek()
        if t is None:
            raise DSLError("unexpected end of statement")
        self.pos += 1
        return t

    def is_op(self, val, off=0):
        t = self.peek(off)
        return t is not None and t.kind == "OP" and t.value == val

    def expect_op(self, val):
        t = self.peek()
        if t is None or t.kind != "OP" or t.value != val:
            raise DSLError("expected %r but found %s" % (val, self.describe(t)))
        self.pos += 1
        return t

    def expect_colname(self):
        t = self.peek()
        if t is not None and t.kind == "STR" and IDENT_RE.fullmatch(t.value):
            self.pos += 1
            return t.value
        return self.expect_ident("column name")

    def expect_ident(self, what="identifier"):
        t = self.peek()
        if t is None or t.kind != "ID":
            raise DSLError("expected %s but found %s" % (what, self.describe(t)))
        self.pos += 1
        return t.value

    def expect_end(self):
        if not self.at_end():
            raise DSLError("unexpected trailing %s" % self.describe(self.peek()))

    @staticmethod
    def describe(t):
        if t is None:
            return "end of statement"
        if t.kind == "STR":
            return "'%s' at line %d" % (t.value, t.line)
        return "%r at line %d" % (t.raw or t.value, t.line)

    # expression grammar ---------------------------------------------------
    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        left = self.parse_and()
        while self.is_op("|"):
            self.next()
            right = self.parse_and()
            left = ("or", left, right)
        return left

    def parse_and(self):
        left = self.parse_not()
        while self.is_op("&"):
            self.next()
            right = self.parse_not()
            left = ("and", left, right)
        return left

    def parse_not(self):
        if self.is_op("!"):
            self.next()
            return ("not", self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self):
        left = self.parse_add()
        t = self.peek()
        if t is not None and t.kind == "OP" and t.value in CMP_OPS:
            self.next()
            right = self.parse_add()
            node = ("cmp", t.value, left, right)
        elif t is not None and t.kind == "ID" and t.value == "in":
            self.next()
            right = self.parse_add()
            node = ("in", left, right)
        elif t is not None and t.kind == "ID" and t.value in STR_OPS:
            self.next()
            right = self.parse_add()
            node = ("strop", t.value, left, right)
        else:
            return left
        t2 = self.peek()
        if t2 is not None and ((t2.kind == "OP" and t2.value in CMP_OPS) or
                               (t2.kind == "ID" and (t2.value == "in" or t2.value in STR_OPS))):
            raise DSLError("chained comparisons are not allowed (line %d)" % t2.line)
        return node

    def parse_add(self):
        left = self.parse_mul()
        while self.is_op("+") or self.is_op("-"):
            op = self.next().value
            right = self.parse_mul()
            left = ("arith", op, left, right)
        return left

    def parse_mul(self):
        left = self.parse_unary()
        while self.is_op("*") or self.is_op("/"):
            op = self.next().value
            right = self.parse_unary()
            left = ("arith", op, left, right)
        return left

    def parse_unary(self):
        if self.is_op("-"):
            self.next()
            return ("neg", self.parse_unary())
        if self.is_op("+"):
            self.next()
            return ("pos", self.parse_unary())
        return self.parse_primary()

    def parse_primary(self):
        t = self.peek()
        if t is None:
            raise DSLError("unexpected end of expression")
        if t.kind == "NUM":
            self.next()
            return ("lit", t.value, INT if isinstance(t.value, int) else FLOAT)
        if t.kind == "STR":
            self.next()
            return ("lit", t.value, STRING)
        if t.kind == "DUR":
            raise DSLError("invalid literal %r at line %d" % (t.value, t.line))
        if t.kind == "ID":
            if t.value == "true":
                self.next()
                return ("lit", True, BOOL)
            if t.value == "false":
                self.next()
                return ("lit", False, BOOL)
            if t.value == "in":
                raise DSLError("unexpected 'in' at line %d" % t.line)
            self.next()
            if self.is_op("("):
                return self.parse_call(t)
            return ("col", t.value)
        if t.kind == "OP" and t.value == "(":
            self.next()
            e = self.parse_expr()
            self.expect_op(")")
            return e
        raise DSLError("unexpected %s" % self.describe(t))

    def parse_type(self):
        t = self.peek()
        if t is None or t.kind != "ID" or t.value not in TYPE_NAMES:
            raise DSLError("expected a type name but found %s" % self.describe(t))
        self.pos += 1
        return TYPE_NAMES[t.value]

    def parse_call(self, name_tok):
        name = name_tok.value
        if name == "param":
            self.expect_op("(")
            t = self.peek()
            if t is None or t.kind not in ("STR", "ID"):
                raise DSLError("param() expects a quoted parameter name at line %d" % name_tok.line)
            self.next()
            self.expect_op(")")
            return ("param", t.value)
        if name == "cast":
            self.expect_op("(")
            e = self.parse_expr()
            as_kw = self.expect_ident("'as'")
            if as_kw != "as":
                raise DSLError("expected 'as' in cast() at line %d" % name_tok.line)
            ty = self.parse_type()
            self.expect_op(")")
            return ("cast", e, ty)
        if name not in FUNCS:
            raise DSLError("unknown function %r at line %d" % (name, name_tok.line))
        self.expect_op("(")
        args = []
        if not self.is_op(")"):
            args.append(self.parse_expr())
            while self.is_op(","):
                self.next()
                args.append(self.parse_expr())
        self.expect_op(")")
        arity = FUNCS[name]
        if isinstance(arity, tuple):
            ok = arity[0] <= len(args) <= arity[1]
        else:
            ok = len(args) == arity
        if not ok:
            raise DSLError("wrong number of arguments for %s() at line %d" % (name, name_tok.line))
        return ("call", name, args)


def parse_duration(tok):
    if tok.kind == "DUR":
        m = re.fullmatch(r"(\d+)([mhd])", tok.value)
        if m:
            amount = int(m.group(1))
            if amount <= 0:
                raise DSLError("window duration must be positive")
            mult = {"m": 60, "h": 3600, "d": 86400}[m.group(2)]
            return amount * mult, tok.value
    raise DSLError("invalid duration literal %s" % Parser.describe(tok))


def parse_program(text):
    """Backward-compatible entry: Part 1 flat program."""
    return parse_body(tokenize(text))


def parse_body(toks):
    for t in toks:
        if t.kind == "OP" and t.value in ("{", "}"):
            raise DSLError("unexpected %r at line %d" % (t.value, t.line))
    stmts = split_statements(toks)
    program = []
    seen = {"group_by": 0, "window": 0, "aggregate": 0}
    for st in stmts:
        p = Parser(st)
        head = p.next()
        if head.kind != "ID" or head.value not in STATEMENTS:
            raise DSLError("unknown statement %s" % Parser.describe(head))
        kw = head.value
        if kw == "filter":
            p.expect_op("(")
            e = p.parse_expr()
            p.expect_op(")")
            p.expect_end()
            program.append(("filter", e))
        elif kw == "apply":
            p.expect_op("(")
            e = p.parse_expr()
            p.expect_op(",")
            name = p.expect_ident("new column name")
            if name in RESERVED:
                raise DSLError("invalid column name %r" % name)
            p.expect_op(")")
            p.expect_end()
            program.append(("apply", e, name))
        elif kw == "group_by":
            seen["group_by"] += 1
            if seen["group_by"] > 1:
                raise DSLError("multiple group_by statements")
            p.expect_op("(")
            cols = []
            if p.is_op("["):
                p.next()
                cols.append(p.expect_colname())
                while p.is_op(","):
                    p.next()
                    cols.append(p.expect_colname())
                p.expect_op("]")
            else:
                cols.append(p.expect_colname())
            p.expect_op(")")
            p.expect_end()
            for c in cols:
                if c in RESERVED:
                    raise DSLError("invalid column name %r" % c)
            if len(set(cols)) != len(cols):
                raise DSLError("duplicate column in group_by")
            program.append(("group_by", cols))
        elif kw == "window":
            seen["window"] += 1
            if seen["window"] > 1:
                raise DSLError("multiple window statements")
            p.expect_op("(")
            nt = p.peek()
            if nt is not None and nt.kind == "ID" and nt.value == "param":
                e = p.parse_expr()
                if e[0] != "param":
                    raise DSLError("invalid window duration")
                secs = ("param", e[1])
            else:
                secs, raw = parse_duration(p.next())
            p.expect_op(")")
            p.expect_end()
            program.append(("window", secs))
        elif kw == "calc":
            name = p.expect_ident("calc name")
            if name in RESERVED:
                raise DSLError("invalid calc name %r" % name)
            p.expect_op("=")
            e = p.parse_expr()
            p.expect_op(":")
            ty = p.parse_type()
            stage = "pre"
            if p.is_op("@"):
                p.next()
                kw2 = p.expect_ident("'stage'")
                if kw2 != "stage":
                    raise DSLError("expected @stage(...) but found @%s" % kw2)
                p.expect_op("(")
                stage = p.expect_ident("stage name")
                if stage not in ("pre", "post_agg"):
                    raise DSLError("unknown stage %r" % stage)
                p.expect_op(")")
            p.expect_end()
            program.append(("calc", name, e, ty, stage))
        elif kw == "aggregate":
            seen["aggregate"] += 1
            if seen["aggregate"] > 1:
                raise DSLError("multiple aggregate statements")
            aggs = []
            aliases = set()
            while True:
                fn = p.expect_ident("aggregate function")
                if fn not in AGG_FUNCS:
                    raise DSLError("unknown aggregate function %r" % fn)
                p.expect_op("(")
                if p.is_op("*"):
                    p.next()
                    if fn != "count":
                        raise DSLError("only count(*) may use '*'")
                    col = None
                else:
                    col = p.expect_colname()
                    if col in RESERVED:
                        raise DSLError("invalid column name %r" % col)
                p.expect_op(")")
                as_kw = p.expect_ident("'as'")
                if as_kw != "as":
                    raise DSLError("expected 'as' but found %r" % as_kw)
                alias = p.expect_ident("alias")
                if alias in RESERVED:
                    raise DSLError("invalid alias %r" % alias)
                if alias in aliases:
                    raise DSLError("duplicate alias %r" % alias)
                aliases.add(alias)
                aggs.append((fn, col, alias))
                if p.at_end():
                    break
                p.expect_op(",")
            program.append(("aggregate", aggs))
    if seen["aggregate"] != 1:
        raise DSLError("exactly one aggregate statement is required")
    # static checks on calc names
    calc_names = set()
    aliases = set()
    group_cols = []
    windowed = False
    for st in program:
        if st[0] == "aggregate":
            aliases = {a[2] for a in st[1]}
        elif st[0] == "group_by":
            group_cols = st[1]
        elif st[0] == "window":
            windowed = True
    for st in program:
        if st[0] != "calc":
            continue
        name, stage = st[1], st[4]
        if name in calc_names:
            raise DSLError("duplicate calc name %r" % name)
        calc_names.add(name)
        if stage == "post_agg":
            if name in aliases or name in group_cols or \
                    (windowed and name in ("window_start", "window_end")):
                raise DSLError("calc name %r collides with an existing output field" % name)
        else:
            if expr_has_func(st[2], ("lag", "lead")):
                raise DSLError("lag/lead are only allowed in @stage(post_agg) calcs")
            if name in aliases:
                raise DSLError("calc name %r collides with an aggregate alias" % name)
    for st in program:
        if st[0] in ("filter", "apply") and expr_has_func(st[1], ("lag", "lead")):
            raise DSLError("lag/lead are only allowed in @stage(post_agg) calcs")
    return program


def expr_has_func(node, names):
    if not isinstance(node, tuple):
        return False
    if node[0] == "call" and node[1] in names:
        return True
    for ch in node[1:]:
        if isinstance(ch, tuple) and ch and isinstance(ch[0], str):
            if expr_has_func(ch, names):
                return True
        elif isinstance(ch, list):
            for c in ch:
                if expr_has_func(c, names):
                    return True
    return False


def expr_columns(node, out=None):
    if out is None:
        out = []
    if not isinstance(node, tuple):
        return out
    if node[0] == "col":
        out.append(node[1])
        return out
    for ch in node[1:]:
        if isinstance(ch, tuple) and ch and isinstance(ch[0], str):
            expr_columns(ch, out)
        elif isinstance(ch, list):
            for c in ch:
                expr_columns(c, out)
    return out


# ---------------------------------------------------------------------------
# Structured DSL: schema blocks + pipeline block
# ---------------------------------------------------------------------------

def _skip_nl(toks, i):
    while i < len(toks) and toks[i].kind == "NL":
        i += 1
    return i


def _expect_id_at(toks, i, what):
    i = _skip_nl(toks, i)
    if i >= len(toks) or toks[i].kind != "ID":
        raise DSLError("expected %s but found %s" % (what, Parser.describe(toks[i] if i < len(toks) else None)))
    return toks[i].value, i + 1


def _block(toks, i):
    """toks[i] must be '{' (after newlines). Return (inner tokens, index after '}')."""
    i = _skip_nl(toks, i)
    if i >= len(toks) or not (toks[i].kind == "OP" and toks[i].value == "{"):
        raise DSLError("expected '{' but found %s" % Parser.describe(toks[i] if i < len(toks) else None))
    depth = 0
    start = i + 1
    j = i
    while j < len(toks):
        t = toks[j]
        if t.kind == "OP" and t.value == "{":
            depth += 1
        elif t.kind == "OP" and t.value == "}":
            depth -= 1
            if depth == 0:
                return toks[start:j], j + 1
        j += 1
    raise DSLError("unterminated block: missing '}'")


def parse_literal(p):
    t = p.peek()
    if t is None:
        raise DSLError("expected a literal")
    neg = False
    if t.kind == "OP" and t.value in ("-", "+"):
        neg = t.value == "-"
        p.next()
        t = p.peek()
        if t is None or t.kind != "NUM":
            raise DSLError("expected a number literal")
    p.next()
    if t.kind == "NUM":
        v = -t.value if neg else t.value
        return v, (INT if isinstance(t.value, int) else FLOAT)
    if t.kind == "STR":
        return t.value, STRING
    if t.kind == "ID" and t.value in ("true", "false"):
        return t.value == "true", BOOL
    raise DSLError("invalid literal %s" % Parser.describe(t))


def parse_params_block(toks):
    params = {}
    for st in split_statements(toks):
        p = Parser(st)
        name = p.expect_ident("parameter name")
        if name in params:
            raise DSLError("duplicate parameter %r" % name)
        ty = None
        default = None
        has_default = False
        if p.is_op(":"):
            p.next()
            ty = p.parse_type()
        if p.is_op("="):
            p.next()
            default, lt = parse_literal(p)
            has_default = True
            if ty is None:
                ty = lt
            else:
                default = coerce_literal(default, lt, ty)
        p.expect_end()
        params[name] = {"type": ty or STRING, "default": default, "has_default": has_default}
    return params


def coerce_literal(v, lt, ty):
    if lt == ty:
        return v
    if lt == INT and ty == FLOAT:
        return float(v)
    if lt == STRING and ty == TIMESTAMP:
        try:
            return parse_iso(v, UTC)
        except ValueError:
            raise TypeErr("invalid timestamp default %r" % v)
    raise TypeErr("default value of type %s does not match declared type %s" % (lt, ty))


def parse_schema_body(toks):
    fields = []
    seen = set()
    for st in split_statements(toks):
        p = Parser(st)
        name = p.expect_ident("field name")
        if name in RESERVED:
            raise DSLError("invalid field name %r" % name)
        if name in seen:
            raise DSLError("duplicate field %r in schema" % name)
        seen.add(name)
        p.expect_op(":")
        ty = p.parse_type()
        expr = None
        if p.is_op("="):
            p.next()
            expr = p.parse_expr()
        p.expect_end()
        if expr is not None and expr_has_func(expr, ("lag", "lead")):
            raise DSLError("lag/lead are not allowed in schema fields")
        fields.append((name, ty, expr))
    return fields


def is_structured(toks):
    sig = [t for t in toks if t.kind != "NL"][:2]
    return (len(sig) == 2 and sig[0].kind == "ID" and sig[0].value in ("schema", "pipeline")
            and sig[1].kind == "ID")


def parse_dsl(text):
    toks = tokenize(text)
    if not is_structured(toks):
        return {"program": parse_body(toks), "schema": None, "params": {}}
    schemas = {}
    pipeline = None
    i = 0
    n = len(toks)
    while True:
        i = _skip_nl(toks, i)
        if i >= n:
            break
        t = toks[i]
        if t.kind == "ID" and t.value == "schema":
            name, i = _expect_id_at(toks, i + 1, "schema name")
            if name in schemas:
                raise DSLError("duplicate schema %r" % name)
            base = None
            j = _skip_nl(toks, i)
            if j < n and toks[j].kind == "ID" and toks[j].value == "extends":
                base, i = _expect_id_at(toks, j + 1, "base schema name")
            body, i = _block(toks, i)
            schemas[name] = {"base": base, "fields": parse_schema_body(body)}
        elif t.kind == "ID" and t.value == "pipeline":
            if pipeline is not None:
                raise DSLError("only one pipeline block is allowed")
            pname, i = _expect_id_at(toks, i + 1, "pipeline name")
            kw, i = _expect_id_at(toks, i, "'using'")
            if kw != "using":
                raise DSLError("expected 'using' but found %r" % kw)
            sname, i = _expect_id_at(toks, i, "schema name")
            body, i = _block(toks, i)
            # extract params block
            params = None
            rest = []
            k = 0
            while k < len(body):
                bt = body[k]
                if bt.kind == "ID" and bt.value == "params":
                    k2 = _skip_nl(body, k + 1)
                    if k2 < len(body) and body[k2].kind == "OP" and body[k2].value == "{":
                        if params is not None:
                            raise DSLError("multiple params blocks")
                        inner, k = _block(body, k2)
                        params = parse_params_block(inner)
                        rest.append(Tok("NL", None, bt.line, bt.col))
                        continue
                rest.append(bt)
                k += 1
            pipeline = {"name": pname, "schema": sname, "params": params or {},
                        "program": parse_body(rest)}
        else:
            raise DSLError("expected 'schema' or 'pipeline' but found %s" % Parser.describe(t))
    if pipeline is None:
        raise DSLError("missing pipeline block")
    fields = resolve_schema(schemas, pipeline["schema"])
    return {"program": pipeline["program"], "schema": fields, "params": pipeline["params"]}


def resolve_schema(schemas, name):
    for sname in schemas:
        seen = set()
        cur = sname
        while cur is not None:
            if cur in seen:
                raise DSLError("circular schema inheritance involving %r" % cur)
            if cur not in schemas:
                raise DSLError("unknown base schema %r" % cur)
            seen.add(cur)
            cur = schemas[cur]["base"]
    if name not in schemas:
        raise DSLError("unknown schema %r" % name)
    chain = []
    seen = set()
    cur = name
    while cur is not None:
        if cur in seen:
            raise DSLError("circular schema inheritance involving %r" % cur)
        if cur not in schemas:
            raise DSLError("unknown base schema %r" % cur)
        seen.add(cur)
        chain.append(cur)
        cur = schemas[cur]["base"]
    fields = {}  # name -> (type, expr); insertion order preserved
    for sname in reversed(chain):
        for fname, ty, expr in schemas[sname]["fields"]:
            if fname in fields:
                old_ty, old_expr = fields[fname]
                if not (old_ty == ty or (old_ty == INT and ty == FLOAT)):
                    raise TypeErr("illegal override of field '%s' in schema %s: %s -> %s"
                                  % (fname, sname, old_ty, ty))
                if expr is not None:
                    del fields[fname]
                    fields[fname] = (ty, expr)
                else:
                    fields[fname] = (ty, old_expr)
            else:
                fields[fname] = (ty, expr)
    result = [(k, v[0], v[1]) for k, v in fields.items()]
    # static scope check for calculated fields: only earlier-declared fields
    earlier = set()
    for fname, ty, expr in result:
        if expr is not None:
            for c in expr_columns(expr):
                if c not in earlier:
                    raise DSLError("schema field '%s' references unknown or later field '%s'" % (fname, c))
        earlier.add(fname)
    return result


# ---------------------------------------------------------------------------
# Timestamp parsing
# ---------------------------------------------------------------------------

ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})"
    r"(?:[Tt ](\d{2})(?::(\d{2})(?::(\d{2})(?:[.,](\d+))?)?)?)?"
    r"\s*(Z|z|[+-]\d{2}(?::?\d{2})?)?$"
)


def make_tz_offset(s):
    if s in ("Z", "z"):
        return UTC
    sign = 1 if s[0] == "+" else -1
    body = s[1:].replace(":", "")
    hh = int(body[:2])
    mm = int(body[2:4]) if len(body) > 2 else 0
    if hh > 23 or mm > 59:
        raise ValueError("bad offset")
    return timezone(sign * timedelta(hours=hh, minutes=mm))


def parse_iso(s, default_tz):
    m = ISO_RE.match(s.strip())
    if not m:
        raise ValueError("invalid ISO 8601 timestamp %r" % s)
    y, mo, d, hh, mi, ss, frac, off = m.groups()
    us = 0
    if frac:
        us = int((frac + "000000")[:6])
    dt = datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0), int(ss or 0), us)
    if off:
        dt = dt.replace(tzinfo=make_tz_offset(off))
    else:
        dt = dt.replace(tzinfo=default_tz)
    return dt.astimezone(UTC)


def parse_with_format(s, fmt, default_tz):
    dt = datetime.strptime(s.strip(), fmt)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt.astimezone(UTC)


def format_ts(dt):
    dt = dt.astimezone(UTC)
    if dt.microsecond:
        frac = ("%06d" % dt.microsecond).rstrip("0")
        return dt.strftime("%Y-%m-%dT%H:%M:%S") + "." + frac + "Z"
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def epoch_us(dt):
    return (dt - EPOCH) // timedelta(microseconds=1)


# ---------------------------------------------------------------------------
# CSV loading
# ---------------------------------------------------------------------------

KNOWN_TYPES = {
    "timestamp": TIMESTAMP,
    "location": STRING,
    "item": STRING,
    "price": FLOAT,
    "quantity": FLOAT,
    "unit": STRING,
    "category": STRING,
}

INT_RE = re.compile(r"^[+-]?\d+$")


def parse_float(s):
    v = float(s)
    if not math.isfinite(v):
        raise ValueError("non-finite number")
    return v


def infer_type(values):
    nonempty = [v.strip() for v in values if v is not None and v.strip() != ""]
    if not nonempty:
        return STRING
    if all(INT_RE.match(v) for v in nonempty):
        return INT
    try:
        for v in nonempty:
            parse_float(v)
        return FLOAT
    except ValueError:
        pass
    if all(v.lower() in ("true", "false") for v in nonempty):
        return BOOL
    return STRING


class Dataset:
    def __init__(self, columns, types, rows, col_errors):
        self.columns = columns
        self.types = types          # col -> type
        self.rows = rows            # list of dicts
        self.col_errors = col_errors  # col -> message


def parse_int_value(sv):
    if INT_RE.match(sv):
        return int(sv)
    f = parse_float(sv)
    if f != int(f):
        raise ValueError("not an integer")
    return int(f)


def parse_bool_value(sv):
    low = sv.lower()
    if low in ("true", "1"):
        return True
    if low in ("false", "0"):
        return False
    raise ValueError("not a boolean")


# ---------------------------------------------------------------------------
# Multi-file / multi-format ingestion
# ---------------------------------------------------------------------------

META = "\x00meta"   # per-row metadata key (file, line); not a valid identifier

BAD_EXIT = {
    "PARSE_TYPE_MISMATCH": TypeErr,
    "TIMESTAMP_PARSE_ERROR": TypeErr,
    "TYPE_ERROR": TypeErr,
    "MISSING_REQUIRED_FIELD": TypeErr,
    "PARQUET_TYPE_MISMATCH": TypeErr,
    "RUNTIME_ERROR": RuntimeErr,
}

DEFAULT_NULLS = ["", "null", "NULL", "NaN"]
NAN_TEXTS = {"nan", "+nan", "-nan"}


class BadValue(Exception):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind
        self.message = message


class BadRecords:
    """Collects rejected rows; in strict mode the first one aborts the run."""

    def __init__(self, strict):
        self.strict = strict
        self.records = []

    def report(self, file, line, kind, message, context=None):
        rec = {
            "file": file,
            "line": line,
            "error": kind,
            "error_type": kind,
            "message": message,
            "context": context or {},
        }
        if context:
            for k in ("column", "value"):
                if k in context:
                    rec[k] = context[k]
        self.records.append(rec)
        if self.strict:
            raise BAD_EXIT.get(kind, RuntimeErr)(
                "%s:%s: %s: %s" % (file, line if line is not None else "-", kind, message))

    def report_row(self, row, kind, message, context=None):
        meta = row.get(META) or (None, None)
        self.report(meta[0], meta[1], kind, message, context)

    def sorted_records(self):
        def key(r):
            return (r["file"] or "", r["line"] if r["line"] is not None else -1)
        return sorted(self.records, key=key)

    def write(self, path):
        if not path or not self.records:
            return
        lines = [json.dumps(r, ensure_ascii=False, sort_keys=True, default=str)
                 for r in self.sorted_records()]
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except OSError as e:
            raise IOErr("cannot write bad records file %s: %s" % (path, e))


def split_ext(path):
    """Return (format or None, gz flag) based on the file extension."""
    low = os.path.basename(path).lower()
    gz = False
    if low.endswith(".gz"):
        gz = True
        low = low[:-3]
    for ext, fmt in ((".csv", "csv"), (".tsv", "tsv"), (".parquet", "parquet")):
        if low.endswith(ext):
            return fmt, gz
    return None, gz


def has_extension(path):
    base = os.path.basename(path)
    return "." in base.lstrip(".")


def resolve_inputs(inputs, recursive, fmt):
    files = {}

    def add(p):
        p = os.path.normpath(p)
        key = os.path.realpath(p)
        if key not in files or p < files[key]:
            files[key] = p

    def eligible(p):
        # Used while expanding directories/globs: files whose format cannot
        # be determined are skipped rather than aborting the whole run.
        name = os.path.basename(p)
        if name.startswith("."):
            return False
        kind, gz = split_ext(p)
        if kind is not None:
            return True
        if fmt == "auto" or name.startswith("_"):
            return False
        base = name[:-3] if gz else name
        if not has_extension(base):
            return True
        return base.rsplit(".", 1)[-1].lower() in ("txt", "dat", "data")

    for spec in inputs:
        if os.path.isdir(spec):
            if recursive:
                for root, dirs, names in os.walk(spec):
                    dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                    for n in sorted(names):
                        p = os.path.join(root, n)
                        if os.path.isfile(p) and eligible(p):
                            add(p)
            else:
                for n in sorted(os.listdir(spec)):
                    p = os.path.join(spec, n)
                    if os.path.isfile(p) and eligible(p):
                        add(p)
        elif os.path.isfile(spec):
            add(spec)
        elif glob.has_magic(spec):
            matches = sorted(glob.glob(spec, recursive=True))
            for m in matches:
                if os.path.isfile(m):
                    if eligible(m):
                        add(m)
                elif os.path.isdir(m):
                    try:
                        sub = resolve_inputs([m], recursive, fmt)
                    except IOErr as e:
                        if "no input files found" in e.message:
                            continue
                        raise
                    for s in sub:
                        add(s)
        else:
            raise IOErr("input not found: %s" % spec)
    if not files:
        raise IOErr("no input files found")
    return sorted(files.values())


def read_bytes(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        raise IOErr("input file not found: %s" % path)
    except OSError as e:
        raise IOErr("cannot read input file %s: %s" % (path, e))


def detect_format(path, data, forced):
    kind, gz = split_ext(path)
    if data[:2] == b"\x1f\x8b":
        gz = True
    if kind is None:
        if forced != "auto":
            kind = forced
        else:
            raise IOErr("cannot determine format of %s from its extension; use --format" % path)
    return kind, gz


def read_text_records(path, data, delim):
    """Return (header, [(line_no, cells)])."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise IOErr("input file %s is not valid UTF-8: %s" % (path, e))
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim, quotechar='"',
                        doublequote=True, strict=False)
    header = None
    records = []
    prev = 0
    try:
        for cells in reader:
            start = prev + 1
            prev = reader.line_num
            if not cells or all(c == "" for c in cells):
                continue
            if header is None:
                header = [h.strip() for h in cells]
                continue
            records.append((start, cells))
    except csv.Error as e:
        raise IOErr("malformed input file %s: %s" % (path, e))
    if header is None:
        raise IOErr("input file %s is empty (header row required)" % path)
    return header, records


def _arrow_column(path, col, default_tz):
    """Convert a pyarrow array to (dsl_type or None, python values)."""
    import pyarrow as pa
    t = col.type
    if pa.types.is_dictionary(t):
        col = col.dictionary_decode()
        t = col.type
    if pa.types.is_boolean(t):
        return BOOL, col.to_pylist()
    if pa.types.is_integer(t):
        return INT, col.to_pylist()
    if pa.types.is_floating(t):
        vals = [None if (v is None or (isinstance(v, float) and math.isnan(v))) else float(v)
                for v in col.to_pylist()]
        return FLOAT, vals
    if pa.types.is_decimal(t):
        return FLOAT, [None if v is None else float(v) for v in col.to_pylist()]
    if pa.types.is_string(t) or pa.types.is_large_string(t):
        return STRING, col.to_pylist()
    if pa.types.is_binary(t) or pa.types.is_large_binary(t) or pa.types.is_fixed_size_binary(t):
        vals = []
        for v in col.to_pylist():
            if v is None:
                vals.append(None)
            else:
                try:
                    vals.append(v.decode("utf-8"))
                except UnicodeDecodeError:
                    vals.append(BadValue("PARQUET_TYPE_MISMATCH", "binary value is not valid UTF-8"))
        return STRING, vals
    if pa.types.is_timestamp(t):
        div = {"s": None, "ms": None, "us": None, "ns": 1000}[t.unit]
        mul = {"s": 1000000, "ms": 1000, "us": 1, "ns": 1}[t.unit]
        ints = col.cast(pa.int64()).to_pylist()
        vals = []
        for v in ints:
            if v is None:
                vals.append(None)
                continue
            us = v // div if div else v * mul
            try:
                if t.tz is None:
                    naive = datetime(1970, 1, 1) + timedelta(microseconds=us)
                    vals.append(naive.replace(tzinfo=default_tz).astimezone(UTC))
                else:
                    vals.append(EPOCH + timedelta(microseconds=us))
            except (OverflowError, ValueError):
                vals.append(BadValue("TIMESTAMP_PARSE_ERROR", "timestamp out of range"))
        return TIMESTAMP, vals
    if pa.types.is_date(t):
        vals = []
        for v in col.to_pylist():
            if v is None:
                vals.append(None)
            else:
                vals.append(datetime(v.year, v.month, v.day, tzinfo=default_tz).astimezone(UTC))
        return TIMESTAMP, vals
    try:
        return None, col.to_pylist()
    except Exception:
        return None, [None] * len(col)


def read_parquet_columns(path, default_tz):
    try:
        import pyarrow.parquet as pq
    except ImportError:  # pragma: no cover
        raise IOErr("parquet support requires pyarrow")
    try:
        table = pq.read_table(path)
    except Exception as e:
        raise IOErr("cannot read parquet file %s: %s" % (path, " ".join(str(e).splitlines())))
    cols = {}
    for i, name in enumerate(table.column_names):
        if name in cols:
            continue
        arr = table.column(i).combine_chunks()
        cols[name] = _arrow_column(path, arr, default_tz)
    return cols, table.num_rows


def parse_text_value(raw, ty, nulls, default_tz, ts_format):
    """Parse a textual cell. Returns python value or None; raises BadValue."""
    sv = raw.strip()
    if sv == "" or raw in nulls or sv in nulls:
        return None
    if ty == STRING:
        return raw
    if ty in NUMERIC and sv.lower() in NAN_TEXTS:
        return None
    if ty == INT:
        if INT_RE.match(sv):
            return int(sv)
        raise BadValue("PARSE_TYPE_MISMATCH", "cannot parse %r as int" % raw)
    if ty == FLOAT:
        try:
            return parse_float(sv)
        except (ValueError, OverflowError):
            raise BadValue("PARSE_TYPE_MISMATCH", "cannot parse %r as float" % raw)
    if ty == BOOL:
        low = sv.lower()
        if low == "true":
            return True
        if low == "false":
            return False
        raise BadValue("PARSE_TYPE_MISMATCH", "cannot parse %r as bool" % raw)
    if ty == TIMESTAMP:
        try:
            if ts_format:
                return parse_with_format(sv, ts_format, default_tz)
            return parse_iso(sv, default_tz)
        except (ValueError, OverflowError):
            raise BadValue("TIMESTAMP_PARSE_ERROR", "cannot parse %r as timestamp%s"
                           % (raw, (" with format %r" % ts_format) if ts_format else ""))
    return raw


def reconcile_parquet_value(v, src, dst, default_tz, legacy):
    if v is None:
        return None
    if isinstance(v, BadValue):
        raise v
    if src == dst:
        return v
    if src == INT and dst == FLOAT:
        return float(v)
    if src == STRING and dst == TIMESTAMP:
        try:
            return parse_iso(v, default_tz)
        except (ValueError, OverflowError):
            raise BadValue("TIMESTAMP_PARSE_ERROR", "cannot parse %r as timestamp" % v)
    if legacy and dst == STRING and src is not None:
        return _cast_value(v, src, STRING)
    raise BadValue("PARQUET_TYPE_MISMATCH", "parquet type %s cannot be reconciled with %s"
                   % (src or "unsupported", dst))


def combine_types(ts):
    ts = set(ts)
    if len(ts) == 1:
        return ts.pop()
    if ts == {INT, FLOAT}:
        return FLOAT
    return STRING


class SourceFile:
    def __init__(self, path, kind):
        self.path = path
        self.kind = kind          # "text" or "parquet"
        self.header = None        # text: header list
        self.records = None       # text: [(line, cells)]
        self.columns = None       # parquet: name -> (type, values)
        self.nrows = 0
        self.empty = False

    def names(self):
        if self.kind == "text":
            seen = []
            for h in self.header:
                if h not in seen:
                    seen.append(h)
            return seen
        return list(self.columns.keys())


def load_sources(paths, forced, default_tz):
    out = []
    for p in paths:
        data = read_bytes(p)
        kind, gz = detect_format(p, data, forced)
        if gz:
            try:
                data = gzip.decompress(data)
            except (OSError, EOFError, zlib.error) as e:
                raise IOErr("cannot decompress %s: %s" % (p, e))
        if kind == "parquet":
            sf = SourceFile(p, "parquet")
            if gz:
                tmp = io.BytesIO(data)
                sf.columns, sf.nrows = read_parquet_columns(tmp, default_tz)
            else:
                sf.columns, sf.nrows = read_parquet_columns(p, default_tz)
        else:
            sf = SourceFile(p, "text")
            if len(paths) > 1 and not data.decode("utf-8", "replace").lstrip("\ufeff").strip():
                # A completely empty file among many contributes no rows.
                sf.header, sf.records, sf.empty = [], [], True
                out.append(sf)
                continue
            sf.header, sf.records = read_text_records(p, data, "\t" if kind == "tsv" else ",")
            sf.nrows = len(sf.records)
        out.append(sf)
    return out


def load_inputs(paths, forced, default_tz, ts_format, nulls, schema_types,
                required, bad, needed=None):
    """Build a Dataset from all input files.

    schema_types: dict name->type (schema mode) or None (legacy mode).
    required: set of column names whose parse failures reject the row.
    needed: set of column names referenced by the pipeline; only their
    physical absence is an error (strict) / bad record.
    """
    if needed is None:
        needed = required
    sources = load_sources(paths, forced, default_tz)
    legacy = schema_types is None
    null_set = set(nulls)

    # determine column types
    if legacy:
        all_names = []
        for sf in sources:
            for n in sf.names():
                if n not in all_names:
                    all_names.append(n)
        types = {}
        for n in all_names:
            if n in KNOWN_TYPES:
                types[n] = KNOWN_TYPES[n]
                continue
            cands = []
            texts = []
            has_text = False
            for sf in sources:
                if sf.kind == "parquet":
                    if n in sf.columns and sf.columns[n][0] is not None:
                        cands.append(sf.columns[n][0])
                elif n in sf.header:
                    has_text = True
                    idx = sf.header.index(n)
                    for _, cells in sf.records:
                        if idx < len(cells):
                            v = cells[idx]
                            if v.strip() != "" and v not in null_set and v.strip() not in null_set:
                                texts.append(v)
            if has_text:
                if texts or not cands:
                    cands.append(infer_type(texts))
            types[n] = combine_types(cands) if cands else STRING
        names = all_names
    else:
        types = dict(schema_types)
        names = list(schema_types.keys())

    rows = []
    for sf in sources:
        present = set(sf.names())
        absent = [n for n in names if n not in present]
        absent_required = [n for n in absent if n in needed]
        if absent_required and not sf.empty:
            if bad.strict:
                bad.report(sf.path, None, "MISSING_REQUIRED_FIELD",
                           "column(s) missing from input: %s" % ", ".join(absent_required),
                           {"columns": absent_required})
        if sf.kind == "text":
            idx = {}
            for i, h in enumerate(sf.header):
                idx.setdefault(h, i)
            for line, cells in sf.records:
                row = {META: (sf.path, line)}
                err = None
                for n in names:
                    i = idx.get(n)
                    if i is None:
                        row[n] = None
                        continue
                    if i >= len(cells):
                        row[n] = None
                        if n in needed and err is None:
                            err = ("MISSING_REQUIRED_FIELD",
                                   "row has %d field(s); column '%s' is missing" % (len(cells), n),
                                   {"column": n, "value": None, "expected_type": types[n]})
                        continue
                    raw = cells[i]
                    try:
                        row[n] = parse_text_value(raw, types[n], null_set, default_tz, ts_format)
                    except BadValue as e:
                        row[n] = None
                        if n in required and err is None:
                            err = (e.kind, "column '%s': %s" % (n, e.message),
                                   {"column": n, "value": raw, "expected_type": types[n]})
                if err is not None:
                    ctx = dict(err[2])
                    ctx["raw"] = cells
                    bad.report(sf.path, line, err[0], err[1], ctx)
                    continue
                rows.append(row)
        else:
            for r in range(sf.nrows):
                row = {META: (sf.path, r + 1)}
                err = None
                for n in names:
                    if n not in sf.columns:
                        row[n] = None
                        continue
                    src, vals = sf.columns[n]
                    v = vals[r]
                    try:
                        row[n] = reconcile_parquet_value(v, src, types[n], default_tz, legacy)
                    except BadValue as e:
                        row[n] = None
                        if n in required and err is None:
                            err = (e.kind, "column '%s': %s" % (n, e.message),
                                   {"column": n, "value": v if isinstance(v, (str, int, float, bool)) else str(v),
                                    "expected_type": types[n], "source_type": src or "unsupported",
                                    "row_index": r})
                if err is not None:
                    bad.report(sf.path, r + 1, err[0], err[1], err[2])
                    continue
                rows.append(row)
    return Dataset(names, types, rows, {})


# ---------------------------------------------------------------------------
# Compilation (type checking) of expressions
# ---------------------------------------------------------------------------

def check_finite(v):
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("numeric operation produced a non-finite value")
    return v


def round_half_away(x, digits):
    if x is None:
        return None
    try:
        d = Decimal(repr(float(x)))
        q = Decimal(1).scaleb(-digits)
        ctx = Context(prec=1000)
        r = d.quantize(q, rounding=ROUND_HALF_UP, context=ctx)
        return check_finite(float(r))
    except (InvalidOperation, OverflowError) as e:
        raise RuntimeErr("round failed: %s" % e)


def const_int(node):
    if node[0] == "lit" and node[2] == INT:
        return node[1]
    if node[0] == "neg":
        v = const_int(node[1])
        return None if v is None else -v
    if node[0] == "pos":
        return const_int(node[1])
    return None


class Schema:
    def __init__(self, types, col_errors, params=None, allow_lag=False,
                 unknown_exc=None, dsl_names=()):
        self.types = dict(types)
        self.col_errors = dict(col_errors)
        self.params = params or {}
        self.allow_lag = allow_lag
        self.unknown_exc = unknown_exc or TypeErr
        self.dsl_names = set(dsl_names)

    def derive(self, types=None, col_errors=None, **kw):
        s = Schema(self.types if types is None else types,
                   self.col_errors if col_errors is None else col_errors,
                   self.params, self.allow_lag, self.unknown_exc, self.dsl_names)
        for k, v in kw.items():
            setattr(s, k, v)
        return s

    def lookup(self, name):
        if name not in self.types:
            if name in self.dsl_names:
                raise DSLError("'%s' cannot be referenced here" % name)
            raise self.unknown_exc("unknown column '%s'" % name)
        if name in self.col_errors:
            raise TypeErr(self.col_errors[name])
        return self.types[name]


def type_name(t):
    return "number" if t in NUMERIC else t


def compile_expr(node, schema):
    kind = node[0]
    if kind == "lit":
        v = node[1]
        return node[2], (lambda row, v=v: v)
    if kind == "col":
        name = node[1]
        t = schema.lookup(name)
        return t, (lambda row, name=name: row.get(name))
    if kind in ("neg", "pos"):
        t, f = compile_expr(node[1], schema)
        if not is_numeric(t):
            raise TypeErr("unary %s requires a number, got %s" % ("-" if kind == "neg" else "+", type_name(t)))
        if kind == "pos":
            return t, f

        def neg(row, f=f):
            v = f(row)
            return None if v is None else -v
        return t, neg
    if kind == "arith":
        op = node[1]
        lt, lf = compile_expr(node[2], schema)
        rt, rf = compile_expr(node[3], schema)
        if not is_numeric(lt) or not is_numeric(rt):
            raise TypeErr("operator '%s' requires numbers, got %s and %s" % (op, type_name(lt), type_name(rt)))
        if op == "/":
            rtype = FLOAT
        elif lt == INT and rt == INT:
            rtype = INT
        else:
            rtype = FLOAT

        def arith(row, op=op, lf=lf, rf=rf):
            a = lf(row)
            b = rf(row)
            if a is None or b is None:
                return None
            try:
                if op == "+":
                    r = a + b
                elif op == "-":
                    r = a - b
                elif op == "*":
                    r = a * b
                else:
                    if b == 0:
                        raise RuntimeErr("division by zero")
                    r = a / b
            except OverflowError:
                raise RuntimeErr("numeric overflow")
            return check_finite(r)
        return rtype, arith
    if kind == "cmp":
        op = node[1]
        lt, lf = compile_expr(node[2], schema)
        rt, rf = compile_expr(node[3], schema)
        compatible = (is_numeric(lt) and is_numeric(rt)) or (lt == rt and lt in (STRING, TIMESTAMP, BOOL))
        if not compatible:
            raise TypeErr("cannot compare %s with %s using '%s'" % (type_name(lt), type_name(rt), op))
        if lt == BOOL and op not in ("==", "!="):
            raise TypeErr("booleans only support == and !=")
        cmpf = {
            "<": lambda a, b: a < b,
            "<=": lambda a, b: a <= b,
            ">": lambda a, b: a > b,
            ">=": lambda a, b: a >= b,
            "==": lambda a, b: a == b,
            "!=": lambda a, b: a != b,
        }[op]

        def cmp(row, lf=lf, rf=rf, cmpf=cmpf):
            a = lf(row)
            b = rf(row)
            if a is None or b is None:
                return None
            return cmpf(a, b)
        return BOOL, cmp
    if kind == "param":
        name = node[1]
        if name not in schema.params:
            raise DSLError("unknown parameter '%s'" % name)
        pt, pv = schema.params[name]
        return pt, (lambda row, pv=pv: pv)
    if kind == "strop":
        op = node[1]
        lt, lf = compile_expr(node[2], schema)
        rt, rf = compile_expr(node[3], schema)
        if lt != STRING or rt != STRING:
            raise TypeErr("%s requires strings, got %s and %s" % (op, type_name(lt), type_name(rt)))
        fn = {"starts_with": lambda a, b: a.startswith(b),
              "ends_with": lambda a, b: a.endswith(b),
              "contains": lambda a, b: b in a}[op]

        def strop(row, lf=lf, rf=rf, fn=fn):
            a = lf(row)
            b = rf(row)
            if a is None or b is None:
                return None
            return fn(a, b)
        return BOOL, strop
    if kind == "cast":
        return compile_cast(node, schema)
    if kind == "in":
        left, right = node[1], node[2]
        if left[0] == "param" and compile_expr(left, schema)[0] == STRING:
            left = ("lit", schema.params[left[1]][1], STRING)
        if not (left[0] == "lit" and left[2] == STRING):
            raise TypeErr("left operand of 'in' must be a string literal")
        if right[0] != "col":
            raise TypeErr("right operand of 'in' must be a string column")
        rt, rf = compile_expr(right, schema)
        if rt != STRING:
            raise TypeErr("right operand of 'in' must be a string column, got %s" % type_name(rt))
        lit = left[1]

        def inf(row, lit=lit, rf=rf):
            v = rf(row)
            if v is None:
                return None
            return lit in v
        return BOOL, inf
    if kind in ("and", "or"):
        lt, lf = compile_expr(node[1], schema)
        rt, rf = compile_expr(node[2], schema)
        if lt != BOOL or rt != BOOL:
            raise TypeErr("operator '%s' requires booleans, got %s and %s"
                          % ("&" if kind == "and" else "|", type_name(lt), type_name(rt)))
        if kind == "and":
            def andf(row, lf=lf, rf=rf):
                a = lf(row)
                if a is False:
                    return False
                b = rf(row)
                if a is None or b is None:
                    return False if b is False else None
                return bool(b)
            return BOOL, andf

        def orf(row, lf=lf, rf=rf):
            a = lf(row)
            if a is True:
                return True
            b = rf(row)
            if b is True:
                return True
            if a is None or b is None:
                return None
            return False
        return BOOL, orf
    if kind == "not":
        t, f = compile_expr(node[1], schema)
        if t != BOOL:
            raise TypeErr("operator '!' requires a boolean, got %s" % type_name(t))

        def notf(row, f=f):
            v = f(row)
            return None if v is None else (not v)
        return BOOL, notf
    if kind == "call" and node[1] in STR_OPS:
        return compile_expr(("strop", node[1], node[2][0], node[2][1]), schema)
    if kind == "call" and node[1] in ("lag", "lead"):
        return compile_lag(node, schema)
    if kind == "call" and node[1] == "coalesce":
        at, af = compile_expr(node[2][0], schema)
        bt, bf = compile_expr(node[2][1], schema)
        if at == bt:
            rtype = at
        elif is_numeric(at) and is_numeric(bt):
            rtype = FLOAT
        else:
            raise TypeErr("coalesce() arguments must have the same type, got %s and %s"
                          % (type_name(at), type_name(bt)))

        def coalesce(row, af=af, bf=bf):
            v = af(row)
            if v is None or (isinstance(v, float) and not math.isfinite(v)):
                return bf(row)
            return v
        return rtype, coalesce
    if kind == "call":
        name, args = node[1], node[2]
        at, af = compile_expr(args[0], schema)
        if name == "len":
            if at != STRING:
                raise TypeErr("len() requires a string, got %s" % type_name(at))
            return INT, (lambda row, af=af: None if af(row) is None else len(af(row)))
        if name in ("day", "month", "year"):
            if at != TIMESTAMP:
                raise TypeErr("%s() requires a timestamp, got %s" % (name, type_name(at)))

            def part(row, af=af, name=name):
                v = af(row)
                if v is None:
                    return None
                return getattr(v, name)
            return INT, part
        if name == "round":
            if not is_numeric(at):
                raise TypeErr("round() requires a number, got %s" % type_name(at))
            digits = 0
            if len(args) == 2:
                dt, _ = compile_expr(args[1], schema)
                if dt != INT:
                    raise TypeErr("round() digits must be an integer, got %s" % type_name(dt))
                digits = const_int(args[1])
                if digits is None:
                    raise TypeErr("round() digits must be an integer literal")
                if abs(digits) > 400:
                    raise RuntimeErr("round() digits out of range")
            return FLOAT, (lambda row, af=af, d=digits: round_half_away(af(row), d))
    raise DSLError("unsupported expression")


class PostRow(dict):
    """Output row used during post-aggregation calc evaluation."""
    __slots__ = ("all_rows", "idx")


def compile_lag(node, schema):
    name, args = node[1], node[2]
    if not schema.allow_lag:
        raise DSLError("%s() is only allowed in @stage(post_agg) calcs" % name)
    et, ef = compile_expr(args[0], schema)
    knode = args[1]
    if knode[0] == "param":
        kt, kf = compile_expr(knode, schema)
        if kt != INT:
            raise TypeErr("%s() offset parameter must be an int, got %s" % (name, type_name(kt)))
        k = kf(None)
        if k is None or k <= 0:
            raise RuntimeErr("%s() offset must be a positive integer, got %r" % (name, k))
    else:
        kt, _ = compile_expr(knode, schema)
        if kt != INT:
            raise TypeErr("%s() offset must be an int, got %s" % (name, type_name(kt)))
        k = const_int(knode)
        if k is None:
            raise DSLError("%s() offset must be an integer literal or int parameter" % name)
        if k <= 0:
            raise DSLError("%s() offset must be a positive integer" % name)
    step = -k if name == "lag" else k

    def lagf(row, ef=ef, step=step):
        rows = getattr(row, "all_rows", None)
        if rows is None:
            return None
        j = row.idx + step
        if j < 0 or j >= len(rows):
            return None
        return ef(rows[j])
    return et, lagf


def _cast_value(v, src, dst, schema_tz=UTC):
    if v is None:
        return None
    if dst == STRING:
        if src == TIMESTAMP:
            return format_ts(v)
        if src == BOOL:
            return "true" if v else "false"
        if src == FLOAT:
            return repr(float(v))
        return str(v)
    if dst == INT:
        if src == BOOL:
            return int(v)
        if src in NUMERIC:
            if isinstance(v, float) and not math.isfinite(v):
                raise RuntimeErr("cannot cast non-finite value to int")
            return int(v)
        try:
            return parse_int_value(v.strip())
        except (ValueError, OverflowError):
            return None
    if dst == FLOAT:
        if src in NUMERIC or src == BOOL:
            return float(v)
        try:
            return parse_float(v.strip())
        except ValueError:
            return None
    if dst == BOOL:
        if src == BOOL:
            return v
        if src in NUMERIC:
            return v != 0
        try:
            return parse_bool_value(v.strip())
        except ValueError:
            return None
    if dst == TIMESTAMP:
        if src == TIMESTAMP:
            return v
        try:
            return parse_iso(v, UTC)
        except (ValueError, OverflowError):
            return None
    return None


def compile_cast(node, schema):
    et, ef = compile_expr(node[1], schema)
    dst = node[2]
    ok = (et == dst or dst == STRING or et == STRING or
          (dst in NUMERIC + (BOOL,) and et in NUMERIC + (BOOL,)))
    if not ok:
        raise TypeErr("cannot cast %s to %s" % (type_name(et), dst))
    return dst, (lambda row, ef=ef, et=et, dst=dst: _cast_value(ef(row), et, dst))


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------

def exact_sum(values):
    if all(isinstance(v, int) and not isinstance(v, bool) for v in values):
        return sum(values)
    return math.fsum(values)


def agg_compute(fn, values, count_all):
    if fn == "count":
        return count_all if values is None else len(values)
    n = len(values)
    if n == 0:
        return None
    if fn == "sum":
        return exact_sum(values)
    if fn == "min":
        return min(values)
    if fn == "max":
        return max(values)
    if fn == "average":
        return exact_sum(values) / n
    if fn == "median":
        sv = sorted(values)
        mid = n // 2
        if n % 2 == 1:
            return sv[mid]
        return (sv[mid - 1] + sv[mid]) / 2
    if fn in ("var", "std"):
        mean = exact_sum(values) / n
        var = math.fsum((v - mean) * (v - mean) for v in values) / n
        if fn == "var":
            return var
        return math.sqrt(var)
    raise DSLError("unknown aggregate %s" % fn)


def to_json_value(v):
    if isinstance(v, datetime):
        return format_ts(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            raise RuntimeErr("result is not a finite number")
        return v
    return v


def sort_key_value(v):
    if v is None:
        return (0, 0)
    if isinstance(v, bool):
        return (1, int(v))
    return (1, v)


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def check_decl(name, inferred, declared):
    if inferred == declared or (inferred == INT and declared == FLOAT):
        return
    raise TypeErr("calc '%s' declared as %s but expression has type %s"
                  % (name, declared, inferred))


def conv_decl(v, declared):
    if v is not None and declared == FLOAT and not isinstance(v, float) and not isinstance(v, bool):
        return float(v)
    return v


def agg_type(fn, col_type):
    if fn == "count":
        return INT
    if fn in ("sum", "min", "max"):
        return INT if col_type == INT else FLOAT
    return FLOAT


def map_rows(rows, fn, bad, label):
    """Apply fn to each row; rows raising runtime errors are rejected."""
    out = []
    for r in rows:
        try:
            v = fn(r)
        except RuntimeErr as e:
            if bad is None:
                raise
            bad.report_row(r, "RUNTIME_ERROR", "%s: %s" % (label, e.message), {"stage": "pre", "expr": label, "row": row_context(r)})
            continue
        except TypeErr as e:
            if bad is None:
                raise
            bad.report_row(r, "TYPE_ERROR", "%s: %s" % (label, e.message), {"stage": "pre", "expr": label, "row": row_context(r)})
            continue
        if v is not _DROP:
            out.append(v)
    return out


_DROP = object()


def row_context(r):
    out = {}
    for k in sorted(k for k in r if k != META):
        v = r[k]
        if isinstance(v, datetime):
            v = format_ts(v)
        elif isinstance(v, float) and not math.isfinite(v):
            v = None
        out[k] = v
    return out


def run(program, ds, schema_fields=None, params=None, bad=None):
    params = params or {}
    rows = ds.rows
    types = dict(ds.types)
    col_errors = dict(ds.col_errors)

    aliases = set()
    post_names = set()
    for st in program:
        if st[0] == "aggregate":
            aliases = {a[2] for a in st[1]}
        elif st[0] == "calc" and st[4] == "post_agg":
            post_names.add(st[1])
    base = Schema(types, col_errors, params=params)

    # --- schema-level calculated fields (stage pre) ---
    if schema_fields:
        for fname, fty, expr in schema_fields:
            if expr is None:
                continue
            earlier = {}
            for n2, t2, e2 in schema_fields:
                if n2 == fname:
                    break
                earlier[n2] = types[n2] if n2 in types else t2
            env = base.derive(types=earlier, unknown_exc=DSLError)
            t, f = compile_expr(expr, env)
            check_decl(fname, t, fty)
            rows = map_rows(rows, lambda r, f=f, fname=fname, fty=fty: dict(r, **{fname: conv_decl(f(r), fty)}),
                            bad, "schema field '%s'" % fname)
            types[fname] = fty
            col_errors.pop(fname, None)

    # --- pipeline-level pre calcs ---
    for st in program:
        if st[0] != "calc" or st[4] != "pre":
            continue
        _, name, expr, ty, _stage = st
        if name in types:
            raise DSLError("calc name '%s' collides with an existing field" % name)
        env = base.derive(types=types, col_errors=col_errors,
                          dsl_names=aliases | post_names)
        t, f = compile_expr(expr, env)
        check_decl(name, t, ty)
        rows = map_rows(rows, lambda r, f=f, name=name, ty=ty: dict(r, **{name: conv_decl(f(r), ty)}),
                        bad, "calc '%s'" % name)
        types[name] = ty

    schema = base.derive(types=types, col_errors=col_errors)
    group_cols = None
    window_secs = None
    aggs = None
    post_calcs = []
    for st in program:
        kind = st[0]
        if kind == "filter":
            t, f = compile_expr(st[1], schema)
            if t != BOOL:
                raise TypeErr("filter expression must be boolean, got %s" % type_name(t))
            rows = map_rows(rows, lambda r, f=f: r if f(r) is True else _DROP, bad, "filter")
        elif kind == "apply":
            t, f = compile_expr(st[1], schema)
            schema.types[st[2]] = t
            schema.col_errors.pop(st[2], None)
            name = st[2]
            rows = map_rows(rows, lambda r, f=f, name=name: dict(r, **{name: f(r)}), bad, "apply '%s'" % name)
        elif kind == "group_by":
            group_cols = st[1]
        elif kind == "window":
            window_secs = st[1]
        elif kind == "aggregate":
            aggs = st[1]
        elif kind == "calc" and st[4] == "post_agg":
            post_calcs.append(st)

    if isinstance(window_secs, tuple):
        pname = window_secs[1]
        if pname not in params:
            raise DSLError("unknown parameter '%s'" % pname)
        pt, pv = params[pname]
        if pt != STRING:
            raise TypeErr("window parameter must be a duration string")
        window_secs, _ = parse_duration(Tok("DUR", pv, 0, 0))

    # validate group/window/aggregate against final schema
    post_types = {}
    if window_secs is not None:
        t = schema.lookup("timestamp")
        if t != TIMESTAMP:
            raise TypeErr("window requires 'timestamp' to be a timestamp column")
        post_types["window_start"] = TIMESTAMP
        post_types["window_end"] = TIMESTAMP
    if group_cols:
        for c in group_cols:
            post_types[c] = schema.lookup(c)
    for fn, col, alias in aggs:
        if col is None:
            post_types[alias] = INT
            continue
        t = schema.lookup(col)
        if not is_numeric(t):
            raise TypeErr("%s(%s) requires a numeric column, got %s" % (fn, col, type_name(t)))
        post_types[alias] = agg_type(fn, t)

    # compile post-agg calcs (type checking before running)
    compiled_post = []
    for _, name, expr, ty, _stage in post_calcs:
        if name in post_types:
            raise DSLError("calc name '%s' collides with an existing output field" % name)
        env = Schema(post_types, {}, params=params, allow_lag=True)
        t, f = compile_expr(expr, env)
        check_decl(name, t, ty)
        post_types[name] = ty
        compiled_post.append((name, ty, f))

    def compute(group_rows):
        out = {}
        for fn, col, alias in sorted(aggs, key=lambda a: a[2]):
            if col is None:
                vals = None
            else:
                vals = [r.get(col) for r in group_rows]
                vals = [v for v in vals if v is not None]
            try:
                res = agg_compute(fn, vals, len(group_rows))
            except OverflowError:
                raise RuntimeErr("numeric overflow in aggregate")
            out[alias] = to_json_value(res)
        return out

    result = []
    if not group_cols and window_secs is None:
        obj = PostRow()
        obj.update(compute(rows))
        result.append(obj)
    else:
        width_us = window_secs * 1000000 if window_secs is not None else None
        buckets = {}
        for r in rows:
            if width_us is not None:
                ts = r.get("timestamp")
                if ts is None:
                    continue
                ws = (epoch_us(ts) // width_us) * width_us
            else:
                ws = None
            gk = tuple(r.get(c) for c in group_cols) if group_cols else ()
            buckets.setdefault((ws, gk), []).append(r)

        def key(k):
            ws, gk = k
            return (ws if ws is not None else 0, tuple(sort_key_value(v) for v in gk))

        for k in sorted(buckets.keys(), key=key):
            ws, gk = k
            obj = PostRow()
            if ws is not None:
                start = EPOCH + timedelta(microseconds=ws)
                obj["window_start"] = start
                obj["window_end"] = start + timedelta(microseconds=width_us)
            if group_cols:
                for c, v in zip(group_cols, gk):
                    obj[c] = v
            obj.update(compute(buckets[k]))
            result.append(obj)

    # post-aggregation calcs, evaluated column-wise over the sorted result
    for i, obj in enumerate(result):
        obj.all_rows = result
        obj.idx = i
    for name, ty, f in compiled_post:
        vals = [conv_decl(f(obj), ty) for obj in result]
        for obj, v in zip(result, vals):
            obj[name] = v

    post_order = sorted(n for n, _, _ in compiled_post)
    out = []
    for obj in result:
        o = {}
        if window_secs is not None:
            o["window_start"] = format_ts(obj["window_start"])
            o["window_end"] = format_ts(obj["window_end"])
        if group_cols:
            for c in group_cols:
                o[c] = to_json_value(obj[c])
        for a in sorted(x[2] for x in aggs):
            o[a] = obj[a]
        for n in post_order:
            o[n] = to_json_value(obj[n])
        out.append(o)
    if not group_cols and window_secs is None:
        return out[0]
    return out



# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def referenced_columns(program):
    cols = []
    for st in program:
        if st[0] in ("filter", "apply"):
            expr_columns(st[1], cols)
        elif st[0] == "calc" and st[4] == "pre":
            expr_columns(st[2], cols)
        elif st[0] == "group_by":
            cols.extend(st[1])
        elif st[0] == "window":
            cols.append("timestamp")
        elif st[0] == "aggregate":
            cols.extend(a[1] for a in st[1] if a[1] is not None)
    return cols


def parse_param_value(name, raw, ty, tz):
    s = raw.strip()
    try:
        if ty == STRING:
            return raw
        if ty == INT:
            if not INT_RE.match(s):
                raise ValueError
            return int(s)
        if ty == FLOAT:
            return parse_float(s)
        if ty == BOOL:
            low = s.lower()
            if low not in ("true", "false"):
                raise ValueError
            return low == "true"
        if ty == TIMESTAMP:
            return parse_iso(s, tz)
    except (ValueError, OverflowError):
        pass
    raise TypeErr("parameter '%s': cannot parse %r as %s" % (name, raw, ty))


def resolve_params(decls, cli_params, tz):
    out = {}
    for name, d in decls.items():
        ty = d["type"]
        if name in cli_params:
            out[name] = (ty, parse_param_value(name, cli_params[name], ty, tz))
        elif d["has_default"]:
            out[name] = (ty, d["default"])
        else:
            raise DSLError("parameter '%s' has no default and was not provided" % name)
    return out


class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise IOErr("invalid arguments: %s" % message)


def main(argv=None):
    ap = ArgParser(prog="mtl.py", add_help=True)
    ap.add_argument("--input", action="extend", nargs="+", default=[])
    ap.add_argument("--csv", action="extend", nargs="+", default=[])
    ap.add_argument("--recursive", action="store_true", default=False)
    ap.add_argument("--format", default="auto")
    ap.add_argument("--nulls", default=None)
    ap.add_argument("--bad-records-out", dest="bad_records_out", default=None)
    ap.add_argument("--dsl", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--tz", default="UTC")
    ap.add_argument("--timestamp-format", dest="timestamp_format", default=None)
    ap.add_argument("--strict", action="store_true", default=False)
    ap.add_argument("--param", action="append", default=[])
    bad = None
    bad_out = None
    try:
        args = ap.parse_args(argv)
        inputs = list(args.input or []) + list(args.csv or [])
        if not inputs:
            raise IOErr("invalid arguments: --input is required")
        fmt = (args.format or "auto").lower()
        if fmt not in ("auto", "csv", "tsv", "parquet"):
            raise IOErr("invalid --format %r" % args.format)
        if args.nulls is None:
            nulls = list(DEFAULT_NULLS)
        else:
            nulls = [""] + [m.strip() for m in args.nulls.split(",")]
        bad_out = args.bad_records_out
        bad = BadRecords(args.strict)

        # read DSL
        if args.dsl == "-":
            try:
                dsl_text = sys.stdin.read()
            except (OSError, UnicodeDecodeError) as e:
                raise IOErr("cannot read DSL from stdin: %s" % e)
        else:
            try:
                with open(args.dsl, "r", encoding="utf-8-sig") as f:
                    dsl_text = f.read()
            except FileNotFoundError:
                raise IOErr("DSL file not found: %s" % args.dsl)
            except (OSError, UnicodeDecodeError) as e:
                raise IOErr("cannot read DSL file %s: %s" % (args.dsl, e))

        cli_params = {}
        for item in args.param or []:
            if "=" not in item:
                raise IOErr("invalid --param %r (expected key=value)" % item)
            k, v = item.split("=", 1)
            k = k.strip()
            if not IDENT_RE.fullmatch(k):
                raise IOErr("invalid --param name %r" % k)
            cli_params[k] = v

        parsed = parse_dsl(dsl_text)
        program = parsed["program"]
        schema_fields = parsed["schema"]

        # timezone
        if args.tz.upper() in ("UTC", "Z"):
            tz = UTC
        else:
            try:
                tz = ZoneInfo(args.tz)
            except Exception:
                raise IOErr("unknown timezone: %s" % args.tz)

        params = resolve_params(parsed["params"], cli_params, tz)

        if schema_fields:
            schema_types = {n: t for n, t, e in schema_fields if e is None}
            required = set(schema_types)
            needed = set(referenced_columns(program))
            for _n, _t, e in schema_fields:
                if e is not None:
                    needed.update(expr_columns(e))
            needed &= required
        else:
            schema_types = None
            required = set(referenced_columns(program))
            needed = required
        paths = resolve_inputs(inputs, args.recursive, fmt)
        ds = load_inputs(paths, fmt, tz, args.timestamp_format, nulls,
                         schema_types, required, bad, needed)
        result = run(program, ds, schema_fields, params, bad)
        bad.write(bad_out)
        bad_out = None

        try:
            text = json.dumps(result, ensure_ascii=False, allow_nan=False)
        except ValueError as e:
            raise RuntimeErr("result is not finite: %s" % e)
        text += "\n"
        if args.out is None or args.out == "-":
            sys.stdout.write(text)
            sys.stdout.flush()
        else:
            try:
                with open(args.out, "w", encoding="utf-8") as f:
                    f.write(text)
            except OSError as e:
                raise IOErr("cannot write output %s: %s" % (args.out, e))
        return 0
    except MTLError as e:
        if bad is not None and bad_out:
            try:
                bad.write(bad_out)
            except MTLError:
                pass
        msg = " ".join(str(e.message).splitlines())
        sys.stderr.write("ERROR:%s:%s\n" % (e.kind, msg))
        return e.code
    except RecursionError:
        sys.stderr.write("ERROR:bad_dsl:expression nested too deeply\n")
        return 1
    except Exception as e:  # unexpected
        sys.stderr.write("ERROR:runtime_error:%s\n" % (" ".join(str(e).splitlines()) or type(e).__name__))
        return 4


if __name__ == "__main__":
    sys.exit(main())
