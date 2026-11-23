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


class ConfigErr(MTLError):
    kind = "config_error"
    code = 5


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
       ",", "+", "-", "*", "/", "{", "}", ":", "=", "@", ".", "\u22c8"]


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
            if self.is_op("."):
                nt = self.peek(1)
                if nt is None or nt.kind != "ID":
                    raise DSLError("expected column name after '%s.' at line %d" % (t.value, t.line))
                self.pos += 2
                return ("col", t.value + "." + nt.value)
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
            pipeline = extract_pipeline_parts(body)
            pipeline["name"] = pname
            pipeline["schema"] = sname
        else:
            raise DSLError("expected 'schema' or 'pipeline' but found %s" % Parser.describe(t))
    if pipeline is None:
        raise DSLError("missing pipeline block")
    fields = resolve_schema(schemas, pipeline["schema"])
    if pipeline["sources"] is not None and not pipeline["joins"]:
        raise DSLError("multi-source pipeline declares sources {} but no join")
    if pipeline["joins"] and pipeline["sources"] is None:
        raise DSLError("join requires a sources {} block")
    if pipeline["withs"] and pipeline["sources"] is None:
        raise DSLError("with blocks require a sources {} block")
    return {"program": pipeline["program"], "schema": fields, "params": pipeline["params"],
            "schemas": schemas, "sources": pipeline["sources"], "withs": pipeline["withs"],
            "joins": pipeline["joins"], "using": pipeline["schema"], "name": pipeline["name"]}


def _is_id(t, val=None):
    return t is not None and t.kind == "ID" and (val is None or t.value == val)


def _is_op_tok(t, val):
    return t is not None and t.kind == "OP" and t.value == val


def extract_pipeline_parts(body):
    params = None
    sources = None
    withs = []
    joins = []
    rest = []
    seen_stmt = False
    k = 0
    n = len(body)
    while k < n:
        bt = body[k]
        at_start = not rest or rest[-1].kind == "NL"
        if at_start and _is_id(bt):
            k2 = _skip_nl(body, k + 1)
            nxt = body[k2] if k2 < n else None
            if bt.value == "params" and _is_op_tok(nxt, "{"):
                if params is not None:
                    raise DSLError("multiple params blocks")
                inner, k = _block(body, k2)
                params = parse_params_block(inner)
                rest.append(Tok("NL", None, bt.line, bt.col))
                continue
            if bt.value == "sources" and _is_op_tok(nxt, "{"):
                if sources is not None:
                    raise DSLError("multiple sources blocks")
                if seen_stmt:
                    raise DSLError("sources {} must appear before any other statement (line %d)" % bt.line)
                inner, k = _block(body, k2)
                sources = parse_sources_block(inner)
                rest.append(Tok("NL", None, bt.line, bt.col))
                continue
            if bt.value == "with" and _is_id(nxt):
                k3 = _skip_nl(body, k2 + 1)
                if not (k3 < n and _is_op_tok(body[k3], "{")):
                    raise DSLError("expected '{' after with %s (line %d)" % (nxt.value, bt.line))
                inner, k = _block(body, k3)
                withs.append((nxt.value, parse_with_block(inner)))
                seen_stmt = True
                rest.append(Tok("NL", None, bt.line, bt.col))
                continue
            if bt.value == "join":
                k = parse_join(body, k, joins)
                seen_stmt = True
                rest.append(Tok("NL", None, bt.line, bt.col))
                continue
            if bt.value in ("sources", "with", "project"):
                raise DSLError("malformed %s at line %d" % (bt.value, bt.line))
        if bt.kind != "NL":
            seen_stmt = True
        rest.append(bt)
        k += 1
    return {"params": params or {}, "sources": sources, "withs": withs, "joins": joins,
            "program": parse_body(rest)}


def parse_sources_block(toks):
    toks = [t for t in toks if t.kind != "NL"]
    p = Parser(toks)
    out = []
    aliases = set()
    if p.at_end():
        raise DSLError("empty sources {} block")
    while True:
        name = p.expect_ident("source name")
        kw = p.expect_ident("'as'")
        if kw != "as":
            raise DSLError("expected 'as' in sources block but found %r" % kw)
        alias = p.expect_ident("source alias")
        if alias in aliases or alias == "_":
            raise DSLError("duplicate or invalid source alias %r" % alias)
        aliases.add(alias)
        out.append((name, alias))
        if p.at_end():
            break
        p.expect_op(",")
        if p.at_end():
            break
    return out


def parse_with_block(toks):
    for t in toks:
        if _is_op_tok(t, "{") or _is_op_tok(t, "}"):
            raise DSLError("unexpected %r at line %d" % (t.value, t.line))
    stmts = []
    for st in split_statements(toks):
        head = st[0]
        if not _is_id(head) or head.value not in ("calc", "filter"):
            raise DSLError("only pre-stage calc and filter statements are allowed in with {} (found %s)"
                           % Parser.describe(head))
        p = Parser(st)
        p.next()
        if head.value == "filter":
            p.expect_op("(")
            e = p.parse_expr()
            p.expect_op(")")
            p.expect_end()
            if expr_has_func(e, ("lag", "lead")):
                raise DSLError("lag/lead are only allowed in @stage(post_agg) calcs")
            stmts.append(("filter", e))
            continue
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
        if stage != "pre":
            raise TypeErr("post-aggregation calc '%s' is not allowed inside with {}" % name)
        if expr_has_func(e, ("lag", "lead")):
            raise DSLError("lag/lead are only allowed in @stage(post_agg) calcs")
        stmts.append(("calc", name, e, ty))
    return stmts


JOIN_TYPES = ("inner", "left", "right", "full")
JOIN_STOP = {"join", "window", "group_by", "aggregate", "calc", "filter", "apply",
             "sources", "params"}


def parse_join(body, k, joins):
    start_tok = body[k]
    n = len(body)
    j = k + 1
    depth = 0
    header = []
    while True:
        if j >= n:
            raise DSLError("join without project {} (line %d)" % start_tok.line)
        t = body[j]
        if t.kind == "OP" and t.value in ("(", "["):
            depth += 1
        elif t.kind == "OP" and t.value in (")", "]"):
            depth -= 1
        if depth == 0 and _is_id(t, "project"):
            break
        if depth == 0 and _is_id(t) and t.value in JOIN_STOP:
            raise DSLError("join without project {} (line %d)" % start_tok.line)
        if _is_op_tok(t, "{") or _is_op_tok(t, "}"):
            raise DSLError("join without project {} (line %d)" % start_tok.line)
        if t.kind != "NL":
            header.append(t)
        j += 1
    inner, j = _block(body, j + 1)
    alias = None
    j2 = _skip_nl(body, j)
    if j2 < n and _is_id(body[j2], "as"):
        alias, j = _expect_id_at(body, j2 + 1, "join alias")
        if alias == "_":
            raise DSLError("invalid join alias '_'")
    p = Parser(header)

    def operand():
        if p.is_op("("):
            p.next()
            a = p.expect_ident("join operand")
            if not (p.is_op("⋈") or _is_id(p.peek(), "join")):
                raise DSLError("expected '⋈' in join operand")
            p.next()
            b = p.expect_ident("join operand")
            p.expect_op(")")
            return ("pair", a, b)
        return p.expect_ident("join operand")

    left = operand()
    kw = p.expect_ident("'with'")
    if kw != "with":
        raise DSLError("expected 'with' in join but found %r" % kw)
    right = operand()
    on = None
    within = None
    within_raw = None
    jtype = None
    jtype_raw = None
    while not p.at_end():
        kw = p.expect_ident("join clause")
        if kw == "on" and on is None:
            on = p.parse_expr()
        elif kw == "within" and within is None:
            t = p.next()
            m = re.fullmatch(r"(\d+)(ms|s|m|h|d)", t.value if t.kind == "DUR" else "")
            if not m:
                raise DSLError("invalid duration literal %s" % Parser.describe(t))
            within = int(m.group(1)) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
            within_raw = t.value
        elif kw == "type" and jtype is None:
            jt = p.expect_ident("join type")
            jtype_raw = jt
            jt = {"outer": "full", "full_outer": "full", "left_outer": "left",
                  "right_outer": "right"}.get(jt, jt)
            nt = p.peek()
            if jt in ("left", "right", "full") and nt is not None and nt.kind == "ID" and nt.value == "outer":
                p.next()
                jtype_raw = jtype_raw + "_outer"
            if jt not in JOIN_TYPES:
                raise DSLError("unknown join type %r" % jt)
            jtype = jt
        else:
            raise DSLError("unexpected %r in join clause" % kw)
    if on is None:
        raise DSLError("join requires an on (...) predicate (line %d)" % start_tok.line)
    if expr_has_func(on, ("lag", "lead")):
        raise DSLError("lag/lead are not allowed in join predicates")
    project = parse_project_block(inner)
    joins.append({"left": left, "right": right, "on": on, "within": within,
                  "type": jtype or "inner", "project": project, "alias": alias,
                  "type_raw": jtype_raw or "inner", "within_raw": within_raw,
                  "line": start_tok.line})
    return j


def parse_project_block(toks):
    toks = [t for t in toks if t.kind != "NL"]
    if not toks:
        raise DSLError("empty project {} block")
    p = Parser(toks)
    out = []
    names = set()
    while True:
        e = p.parse_expr()
        if _is_id(p.peek(), "as"):
            p.next()
            name = p.expect_ident("projected column name")
        elif e[0] == "col":
            name = e[1].split(".")[-1]
        else:
            raise DSLError("project entry requires 'as <name>'")
        if name in RESERVED or "." in name:
            raise DSLError("invalid projected column name %r" % name)
        if name in names:
            raise DSLError("duplicate column %r in project {}" % name)
        if expr_has_func(e, ("lag", "lead")):
            raise DSLError("lag/lead are not allowed in project {}")
        names.add(name)
        out.append((e, name))
        if p.at_end():
            break
        p.expect_op(",")
        if p.at_end():
            break
    return out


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
        self.ingesting = False
        self.ingest_ids = set()   # ids of records raised while ingesting files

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
        if self.ingesting:
            self.ingest_ids.add(id(rec))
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

    if list(inputs) == ["-"]:
        return ["-"]
    for spec in inputs:
        if spec == "-":
            continue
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
            matches = set(glob.glob(spec, recursive=True))
            if recursive and "**" not in spec:
                d, b = os.path.split(spec)
                matches.update(glob.glob(os.path.join(d, "**", b) if d else os.path.join("**", b),
                                         recursive=True))
            matches = sorted(matches)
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


_READ_OVERRIDE = {}   # canonical path -> cached bytes (resume)
_FILE_STATS = {}      # canonical path -> {"format": .., "rows_read": ..}
_FILE_MAXTS = {}      # canonical path -> max event timestamp (UTC datetime)


def note_rows(rows):
    """Record the maximum event timestamp observed per input file."""
    cache = {}
    for r in rows:
        meta = r.get(META)
        ts = r.get("timestamp")
        if not meta or not isinstance(ts, datetime) or meta[0] in (None, "-"):
            continue
        f = meta[0]
        c = cache.get(f)
        if c is None:
            c = cache[f] = canon_path(f)
        cur = _FILE_MAXTS.get(c)
        if cur is None or ts > cur:
            _FILE_MAXTS[c] = ts


def canon_path(p):
    return os.path.realpath(os.path.abspath(p))


def _stat_key(p):
    return "-" if p == "-" else canon_path(p)


def read_bytes(path):
    if path != "-" and _READ_OVERRIDE:
        cached = _READ_OVERRIDE.get(canon_path(path))
        if cached is not None:
            return cached
    if path == "-":
        try:
            return sys.stdin.buffer.read()
        except (OSError, ValueError) as e:
            raise IOErr("cannot read input from stdin: %s" % e)
    try:
        with open(path, "rb") as f:
            data = f.read()
        if _READ_ORIG[0] is not None:
            _READ_ORIG[0][canon_path(path)] = data
        return data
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
            kind = sniff_format(data, gz)
    return kind, gz


def sniff_format(data, gz):
    """Guess the format of an explicitly named file without a known extension.
    Parquet is recognised by its magic bytes; otherwise the file is delimited
    text (CSV by default, TSV when the header uses tabs but no commas)."""
    head = data
    if gz:
        try:
            head = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(data, 65536)
        except zlib.error:
            head = b""
    if head[:4] == b"PAR1":
        return "parquet"
    first = head.split(b"\n", 1)[0]
    if b"\t" in first and b"," not in first:
        return "tsv"
    return "csv"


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


def read_parquet_columns(source, default_tz, path=None):
    if path is None:
        path = source
    try:
        import pyarrow.parquet as pq
    except ImportError:  # pragma: no cover
        raise IOErr("parquet support requires pyarrow")
    try:
        table = pq.read_table(source)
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
            sf.columns, sf.nrows = read_parquet_columns(io.BytesIO(data), default_tz, p)
            _FILE_STATS[_stat_key(p)] = {"format": "parquet", "rows_read": sf.nrows}
        else:
            sf = SourceFile(p, "text")
            if len(paths) > 1 and not data.decode("utf-8", "replace").lstrip("\ufeff").strip():
                # A completely empty file among many contributes no rows.
                sf.header, sf.records, sf.empty = [], [], True
                _FILE_STATS[_stat_key(p)] = {"format": kind, "rows_read": 0}
                out.append(sf)
                continue
            sf.header, sf.records = read_text_records(p, data, "\t" if kind == "tsv" else ",")
            sf.nrows = len(sf.records)
            _FILE_STATS[_stat_key(p)] = {"format": kind, "rows_read": sf.nrows}
        out.append(sf)
    return out


def numeric_agg_columns(program):
    """Columns used as the argument of a numeric (non-count) aggregate."""
    out = set()
    for st in program:
        if st[0] == "aggregate":
            for fn, col, _alias in st[1]:
                if col is not None and fn != "count":
                    out.add(col)
        elif st[0] in ("filter", "apply"):
            _numeric_expr_columns(st[1], out)
        elif st[0] == "calc" and st[4] == "pre":
            _numeric_expr_columns(st[2], out)
    return out


def _numeric_expr_columns(node, out):
    """Columns used directly as operands of arithmetic, or compared with a
    numeric literal (a numeric context)."""
    if not isinstance(node, tuple) or not node:
        return
    k = node[0]
    if k == "arith":
        for ch in node[2:4]:
            if isinstance(ch, tuple) and ch and ch[0] == "col":
                out.add(ch[1])
    elif k in ("neg", "pos"):
        ch = node[1]
        if isinstance(ch, tuple) and ch and ch[0] == "col":
            out.add(ch[1])
    elif k == "cmp" and node[1] in ("<", "<=", ">", ">=", "==", "!="):
        a, b = node[2], node[3]
        for x, y in ((a, b), (b, a)):
            if isinstance(x, tuple) and x and x[0] == "col" and isinstance(y, tuple) and y \
                    and y[0] == "lit" and y[2] in (INT, FLOAT):
                out.add(x[1])
    for ch in node[1:]:
        if isinstance(ch, tuple):
            _numeric_expr_columns(ch, out)
        elif isinstance(ch, list):
            for c in ch:
                _numeric_expr_columns(c, out)


def load_inputs(paths, forced, default_tz, ts_format, nulls, schema_types,
                required, bad, needed=None, numeric_hint=None):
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
                    if not texts and numeric_hint and n in numeric_hint:
                        # an all-null column aggregated numerically: its
                        # aggregates are simply null, not a type error
                        cands.append(FLOAT)
                    else:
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
    note_rows(rows)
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
        self.ambiguous = set()

    def derive(self, types=None, col_errors=None, **kw):
        s = Schema(self.types if types is None else types,
                   self.col_errors if col_errors is None else col_errors,
                   self.params, self.allow_lag, self.unknown_exc, self.dsl_names)
        for k, v in kw.items():
            setattr(s, k, v)
        return s

    def lookup(self, name):
        if name in self.ambiguous:
            raise DSLError("ambiguous column reference '%s'; qualify it with a source alias" % name)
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
                v = bf(row)
            if rtype == FLOAT and v is not None and not isinstance(v, (float, bool)):
                v = float(v)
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


def apply_schema_calcs(rows, types, col_errors, schema_fields, base, bad):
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
    return rows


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
        rows = apply_schema_calcs(rows, types, col_errors, schema_fields, base, bad)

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
        if fn != "count" and not is_numeric(t):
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
            out[alias] = to_json_value(conv_decl(res, post_types[alias]))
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
# Multi-source ingestion (ingest config) and joins
# ---------------------------------------------------------------------------

SOURCE_KEYS = {"name", "inputs", "recursive", "format", "schema", "precedence", "tz",
               "nulls", "mapping", "required", "timestamp_format", "timestamp-format"}
MAPPING_KEYS = {"rename", "cast", "defaults", "drop"}


def _parse_tz(name, err_cls):
    if not isinstance(name, str) or not name.strip():
        raise err_cls("invalid timezone %r" % (name,))
    if name.upper() in ("UTC", "Z"):
        return UTC
    try:
        return ZoneInfo(name)
    except Exception:
        raise err_cls("unknown timezone: %s" % name)


def _str_list(v, what):
    if isinstance(v, str):
        return [v]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ConfigErr("%s must be a list of strings" % what)
    return list(v)


def _str_map(v, what):
    if v is None:
        return {}
    if not isinstance(v, dict) or not all(isinstance(k, str) for k in v):
        raise ConfigErr("%s must be a mapping" % what)
    return v


def load_ingest_config(path):
    if os.path.isdir(path):
        raise IOErr("cannot read ingest config %s: is a directory" % path)
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            text = f.read()
    except FileNotFoundError:
        raise IOErr("ingest config not found: %s" % path)
    except (OSError, UnicodeDecodeError) as e:
        raise IOErr("cannot read ingest config %s: %s" % (path, e))
    low = path.lower()
    data = None
    if low.endswith(".json"):
        try:
            data = json.loads(text)
        except ValueError as e:
            raise ConfigErr("malformed JSON ingest config: %s" % e)
    else:
        try:
            data = json.loads(text)
        except ValueError:
            try:
                import yaml
            except ImportError:  # pragma: no cover
                raise ConfigErr("YAML ingest config requires PyYAML")
            try:
                data = yaml.safe_load(text)
            except Exception as e:
                raise ConfigErr("malformed YAML ingest config: %s" % " ".join(str(e).splitlines()))
    return validate_ingest_config(data)


def validate_ingest_config(data):
    if not isinstance(data, dict) or "sources" not in data:
        raise ConfigErr("ingest config must be a mapping with a 'sources' list")
    srcs = data["sources"]
    if not isinstance(srcs, list) or not srcs:
        raise ConfigErr("'sources' must be a non-empty list")
    out = []
    names = set()
    for i, s in enumerate(srcs):
        if not isinstance(s, dict):
            raise ConfigErr("sources[%d] must be a mapping" % i)
        name = s.get("name")
        if not isinstance(name, str) or not IDENT_RE.fullmatch(name):
            raise ConfigErr("sources[%d].name must be an identifier" % i)
        if name in names:
            raise ConfigErr("duplicate source name %r" % name)
        names.add(name)
        unknown = set(s) - SOURCE_KEYS
        if unknown:
            raise ConfigErr("source %r: unknown key(s) %s" % (name, ", ".join(sorted(map(str, unknown)))))
        if "inputs" not in s:
            raise ConfigErr("source %r: missing 'inputs'" % name)
        inputs = _str_list(s["inputs"], "source %r inputs" % name)
        if not inputs:
            raise ConfigErr("source %r: 'inputs' is empty" % name)
        recursive = s.get("recursive", None)
        if recursive is not None and not isinstance(recursive, bool):
            raise ConfigErr("source %r: 'recursive' must be a boolean" % name)
        fmt = s.get("format", None)
        if fmt is not None:
            if not isinstance(fmt, str) or fmt.lower() not in ("auto", "csv", "tsv", "parquet"):
                raise ConfigErr("source %r: invalid format %r" % (name, fmt))
            fmt = fmt.lower()
        schema = s.get("schema")
        if schema is not None and (not isinstance(schema, str) or not schema):
            raise ConfigErr("source %r: invalid 'schema'" % name)
        prec = s.get("precedence", 0)
        if isinstance(prec, bool) or not isinstance(prec, (int, float)):
            raise ConfigErr("source %r: 'precedence' must be a number" % name)
        tz = None
        if s.get("tz") is not None:
            tz = _parse_tz(s["tz"], ConfigErr)
        nulls = None
        if "nulls" in s and s["nulls"] is not None:
            raw_nulls = s["nulls"]
            if isinstance(raw_nulls, str):
                raw_nulls = [m.strip() for m in raw_nulls.split(",")]
            if not isinstance(raw_nulls, list):
                raise ConfigErr("source %r: 'nulls' must be a list" % name)
            nulls = [""]
            for x in raw_nulls:
                if x is None:
                    nulls.extend(["null", "NULL", "Null", "~"])
                elif isinstance(x, (dict, list)):
                    raise ConfigErr("source %r: invalid null marker %r" % (name, x))
                elif isinstance(x, bool):
                    nulls.append("true" if x else "false")
                else:
                    nulls.append(str(x))
        tsf = s.get("timestamp_format", s.get("timestamp-format"))
        if tsf is not None and not isinstance(tsf, str):
            raise ConfigErr("source %r: invalid timestamp_format" % name)
        mapping = s.get("mapping") or {}
        if not isinstance(mapping, dict):
            raise ConfigErr("source %r: 'mapping' must be a mapping" % name)
        bad_keys = set(mapping) - MAPPING_KEYS
        if bad_keys:
            raise ConfigErr("source %r: invalid mapping directive(s) %s"
                            % (name, ", ".join(sorted(map(str, bad_keys)))))
        rename = _str_map(mapping.get("rename"), "source %r mapping.rename" % name)
        for k, v in rename.items():
            if not isinstance(v, str) or not v:
                raise ConfigErr("source %r: invalid rename target for %r" % (name, k))
        if len(set(rename.values())) != len(rename):
            raise ConfigErr("source %r: rename maps several columns to the same name" % name)
        cast = _str_map(mapping.get("cast"), "source %r mapping.cast" % name)
        cast_t = {}
        for k, v in cast.items():
            if not isinstance(v, str) or v not in TYPE_NAMES:
                raise ConfigErr("source %r: cannot cast %r to unknown type %r" % (name, k, v))
            cast_t[k] = TYPE_NAMES[v]
        defaults = _str_map(mapping.get("defaults"), "source %r mapping.defaults" % name)
        for k, v in defaults.items():
            if isinstance(v, (dict, list)):
                raise ConfigErr("source %r: invalid default for %r" % (name, k))
        drop = mapping.get("drop") or []
        drop = _str_list(drop, "source %r mapping.drop" % name)
        required = s.get("required") or []
        required = _str_list(required, "source %r required" % name)
        out.append({"name": name, "inputs": inputs, "recursive": recursive, "format": fmt,
                    "schema": schema, "precedence": prec, "tz": tz, "nulls": nulls,
                    "timestamp_format": tsf, "rename": rename, "cast": cast_t,
                    "defaults": defaults, "drop": drop, "required": required})
    return out


def _expand_pattern(pat, recursive, fmt, base_dir):
    cands = [pat]
    if not os.path.isabs(pat) and base_dir and os.path.abspath(base_dir) != os.getcwd():
        cands.append(os.path.join(base_dir, pat))
    last_err = None
    for c in cands:
        specs = [c]
        if recursive and glob.has_magic(c) and "**" not in c:
            d, b = os.path.split(c)
            specs.append(os.path.join(d, "**", b) if d else os.path.join("**", b))
        try:
            found = set()
            first_err = None
            for sp in specs:
                try:
                    found.update(os.path.abspath(p) for p in resolve_inputs([sp], recursive, fmt))
                except IOErr as e:
                    if "no input files found" not in e.message and "input not found" not in e.message:
                        raise
                    if first_err is None:
                        first_err = e
            if not found and first_err is not None:
                raise first_err
            return sorted(found)
        except IOErr as e:
            last_err = e
    if last_err is not None and "no input files found" in last_err.message:
        return []
    raise last_err


def assign_files(sources, cli_fmt, base_dir, cli_recursive=False):
    owners = {}  # abs path -> {source name: precedence}
    for s in sources:
        fmt = s["format"] or cli_fmt
        for pat in s["inputs"]:
            for p in _expand_pattern(pat, cli_recursive if s["recursive"] is None else s["recursive"], fmt, base_dir):
                owners.setdefault(p, {})[s["name"]] = s["precedence"]
    files = {s["name"]: [] for s in sources}
    for p in sorted(owners):
        cand = owners[p]
        best = min(cand.values())
        winners = sorted(n for n, pr in cand.items() if pr == best)
        if len(winners) > 1:
            raise ConfigErr("file %s matches sources %s with equal precedence %s"
                            % (p, ", ".join(winners), best))
        files[winners[0]].append(p)
    return files


def _default_cell(v):
    if v is None:
        return (None, None)
    if isinstance(v, bool):
        return (v, BOOL)
    if isinstance(v, int):
        return (v, INT)
    if isinstance(v, float):
        return (v, FLOAT)
    if isinstance(v, datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=UTC)
        return (v.astimezone(UTC), TIMESTAMP)
    if hasattr(v, "year") and hasattr(v, "month") and hasattr(v, "day"):
        return (datetime(v.year, v.month, v.day, tzinfo=UTC), TIMESTAMP)
    return (str(v), None)


def _convert_typed(v, src, dst, tz, nulls, tsf):
    if isinstance(v, BadValue):
        raise v
    if src == dst:
        return v
    if src == STRING:
        return parse_text_value(v, dst, nulls, tz, tsf)
    if src == INT and dst == FLOAT:
        return float(v)
    if dst == TIMESTAMP or src == TIMESTAMP and dst != STRING or src is None:
        raise BadValue("PARSE_TYPE_MISMATCH", "cannot cast %s value %r to %s" % (src or "unsupported", v, dst))
    r = _cast_value(v, src, dst)
    if r is None:
        raise BadValue("PARSE_TYPE_MISMATCH", "cannot cast %s value %r to %s" % (src, v, dst))
    return r


def ingest_source(src, files, schema_fields, cli, bad, params):
    tz = src["tz"] or cli["tz"]
    nulls = set(src["nulls"] if src["nulls"] is not None else cli["nulls"])
    fmt = src["format"] or cli["format"]
    tsf = src["timestamp_format"] or cli["timestamp_format"]
    base_fields = [(n, t) for n, t, e in schema_fields if e is None]
    schema_names = {n for n, _, _ in schema_fields}
    rows = []
    loaded = load_sources(files, fmt, tz) if files else []

    def process(raw, meta, raw_ctx):
        try:
            for d in src["drop"]:
                raw.pop(d, None)
            if src["rename"]:
                raw2 = {}
                for k, v in raw.items():
                    if k not in src["rename"] and k in raw2:
                        continue
                    raw2[src["rename"].get(k, k)] = v
                raw = raw2
            for col, ty in src["cast"].items():
                if col in raw and raw[col][0] is not None:
                    v, k = raw[col]
                    try:
                        if k is None:
                            nv = parse_text_value(v, ty, nulls, tz, tsf)
                        else:
                            nv = _convert_typed(v, k, ty, tz, nulls, tsf)
                    except BadValue as e:
                        raise BadValue(e.kind, "column '%s': %s" % (col, e.message))
                    raw[col] = (nv, ty)
            for col, dv in src["defaults"].items():
                if col not in raw or raw[col][0] is None:
                    raw[col] = _default_cell(dv)
            row = {META: meta}
            for n, ty in base_fields:
                v, k = raw.get(n, (None, None))
                if v is None:
                    row[n] = None
                    continue
                try:
                    if k is None:
                        row[n] = parse_text_value(v, ty, nulls, tz, tsf)
                    else:
                        row[n] = _convert_typed(v, k, ty, tz, nulls, tsf)
                except BadValue as e:
                    raise BadValue(e.kind, "column '%s': %s" % (n, e.message))
            for r in src["required"]:
                val = row.get(r) if r in schema_names else raw.get(r, (None, None))[0]
                if val is None:
                    raise BadValue("MISSING_REQUIRED_FIELD", "required field '%s' is null or missing" % r)
            return row
        except BadValue as e:
            bad.report(meta[0], meta[1], e.kind, e.message, {"source": src["name"], "raw": raw_ctx})
            return None

    for sf in loaded:
        if sf.kind == "text":
            idx = {}
            for i, h in enumerate(sf.header):
                idx.setdefault(h, i)
            for line, cells in sf.records:
                raw = {}
                for h, i in idx.items():
                    if i < len(cells):
                        c = cells[i]
                        if c.strip() == "" or c in nulls or c.strip() in nulls:
                            raw[h] = (None, None)
                        else:
                            raw[h] = (c, None)
                row = process(raw, (sf.path, line), cells)
                if row is not None:
                    rows.append(row)
        else:
            for r in range(sf.nrows):
                raw = {}
                for name, (st, vals) in sf.columns.items():
                    v = vals[r]
                    raw[name] = (v, st) if v is not None else (None, None)
                row = process(raw, (sf.path, r + 1), None)
                if row is not None:
                    rows.append(row)
    types = {n: t for n, t, e in schema_fields}
    base_types = {n: t for n, t in base_fields}
    rows = apply_schema_calcs(rows, base_types, {}, schema_fields, Schema(base_types, {}, params=params), bad)
    note_rows(rows)
    return types, rows


class RelPlan:
    def __init__(self, qual, types):
        self.qual = qual
        self.types = types  # ordered name -> type


def _join_env(lp, rp, params):
    types = {}
    owner = {}
    ambiguous = set()
    for side, plan in (("L", lp), ("R", rp)):
        for c, t in plan.types.items():
            types[plan.qual + "." + c] = t
            owner[plan.qual + "." + c] = side
    lnames = set(lp.types)
    rnames = set(rp.types)
    for c, t in list(lp.types.items()) + list(rp.types.items()):
        if c in lnames and c in rnames:
            ambiguous.add(c)
        else:
            types[c] = t
            owner[c] = "L" if c in lnames else "R"
    env = Schema(types, {}, params=params)
    env.ambiguous = ambiguous
    return env, owner


def _conjuncts(e, out):
    if e[0] == "and":
        _conjuncts(e[1], out)
        _conjuncts(e[2], out)
    else:
        out.append(e)
    return out


def plan_multi(parsed, config, params):
    """Static checks + compilation of with blocks and joins. Returns a plan."""
    schemas = parsed["schemas"]
    by_name = {s["name"]: s for s in config}
    source_types = {}
    for s in config:
        if s["schema"] not in schemas:
            raise ConfigErr("source %r references unknown schema %r" % (s["name"], s["schema"]))
    for s in config:
        source_types[s["name"]] = resolve_schema(schemas, s["schema"])
    alias_src = {}
    for name, alias in parsed["sources"]:
        if name not in by_name:
            raise ConfigErr("unknown source %r (not declared in ingest config)" % name)
        alias_src[alias] = name
    # with blocks
    alias_types = {a: {n: t for n, t, e in source_types[s]} for a, s in alias_src.items()}
    with_steps = {a: [] for a in alias_src}
    for alias, stmts in parsed["withs"]:
        if alias not in alias_src:
            raise DSLError("with block references unknown source alias %r" % alias)
        types = alias_types[alias]
        for st in stmts:
            env = Schema(types, {}, params=params)
            if st[0] == "filter":
                t, f = compile_expr(st[1], env)
                if t != BOOL:
                    raise TypeErr("filter expression must be boolean, got %s" % type_name(t))
                with_steps[alias].append(("filter", None, None, f))
            else:
                _, name, e, ty = st
                if name in types:
                    raise DSLError("calc name '%s' collides with an existing field" % name)
                t, f = compile_expr(e, env)
                check_decl(name, t, ty)
                types[name] = ty
                with_steps[alias].append(("calc", name, ty, f))
    # joins
    rels = {a: RelPlan(a, alias_types[a]) for a in alias_src}
    join_plans = []
    current = None
    pairs = {}
    for idx, j in enumerate(parsed["joins"]):
        def resolve(op):
            if isinstance(op, tuple):
                key = (op[1], op[2])
                if key not in pairs:
                    raise DSLError("no prior join of %s with %s" % key)
                return pairs[key]
            if op == "_":
                if current is None:
                    raise DSLError("'_' used before any join")
                return current
            if op not in rels:
                raise DSLError("unknown source or join alias %r" % op)
            return op
        lref = resolve(j["left"])
        rref = resolve(j["right"])
        lp = rels[lref]
        rp = rels[rref]
        lq = "_" if j["left"] == "_" else (j["left"] if isinstance(j["left"], str) else lp.qual)
        rq = "_" if j["right"] == "_" else (j["right"] if isinstance(j["right"], str) else rp.qual)
        if lq == rq:
            raise DSLError("join operands must have distinct aliases (line %d)" % j["line"])
        lp = RelPlan(lq, lp.types)
        rp = RelPlan(rq, rp.types)
        env, owner = _join_env(lp, rp, params)
        ot, on_f = compile_expr(j["on"], env)
        if ot != BOOL:
            raise TypeErr("join predicate must be boolean, got %s" % type_name(ot))
        if j["within"] is not None:
            if lp.types.get("timestamp") != TIMESTAMP or rp.types.get("timestamp") != TIMESTAMP:
                raise DSLError("temporal join 'within' requires a timestamp field on both sides (line %d)"
                               % j["line"])
        # equi-join keys for hashing
        lkeys, rkeys = [], []
        for c in _conjuncts(j["on"], []):
            if c[0] != "cmp" or c[1] != "==":
                continue
            sa = {owner.get(x) for x in expr_columns(c[2])}
            sb = {owner.get(x) for x in expr_columns(c[3])}
            if sa == {"L"} and sb == {"R"}:
                a, b = c[2], c[3]
            elif sa == {"R"} and sb == {"L"}:
                a, b = c[3], c[2]
            else:
                continue
            lkeys.append(compile_expr(a, env)[1])
            rkeys.append(compile_expr(b, env)[1])
        # projection
        proj = []
        out_types = {}
        for e, name in j["project"]:
            t, f = compile_expr(e, env)
            proj.append((name, f))
            out_types[name] = t
        if "timestamp" not in out_types:
            lt = "timestamp" in lp.types
            rt = "timestamp" in rp.types
            if lt and rt:
                raise TypeErr("ambiguous timestamp after project: both join sides have 'timestamp' "
                              "(line %d)" % j["line"])
            if not lt and not rt:
                raise TypeErr("missing timestamp after project (line %d)" % j["line"])
            q = lp.qual if lt else rp.qual
            t, f = compile_expr(("col", q + ".timestamp"), env)
            proj.append(("timestamp", f))
            out_types["timestamp"] = t
        if out_types["timestamp"] != TIMESTAMP:
            raise TypeErr("'timestamp' after project must be a timestamp, got %s"
                          % type_name(out_types["timestamp"]))
        name = j["alias"] or ("\x00join%d" % idx)
        if j["alias"] is not None and j["alias"] in rels:
            raise DSLError("join alias %r is already defined" % j["alias"])
        rels[name] = RelPlan(name, out_types)
        current = name
        if isinstance(j["left"], str) and isinstance(j["right"], str):
            pairs[(j["left"], j["right"])] = name
        join_plans.append({"left": lref, "right": rref, "lp": lp, "rp": rp, "on": on_f,
                           "within": j["within"], "type": j["type"], "lkeys": lkeys,
                           "rkeys": rkeys, "proj": proj, "out": name, "types": out_types})
    return {"alias_src": alias_src, "with_steps": with_steps, "joins": join_plans,
            "final": current, "source_types": source_types, "by_name": by_name}


def _half(plan, row, ambiguous_names):
    h = {}
    if META in row:
        h[META] = row[META]
    for c in plan.types:
        v = row.get(c)
        h[plan.qual + "." + c] = v
        if c not in ambiguous_names:
            h[c] = v
    return h


def execute_join(jp, lrows, rrows, bad):
    lp, rp = jp["lp"], jp["rp"]
    amb = set(lp.types) & set(rp.types)
    lh = [_half(lp, r, amb) for r in lrows]
    rh = [_half(rp, r, amb) for r in rrows]
    lnull = _half(lp, {}, amb)
    rnull = _half(rp, {}, amb)
    on_f = jp["on"]
    within = jp["within"]
    lts = lp.qual + ".timestamp"
    rts = rp.qual + ".timestamp"
    lkeys, rkeys = jp["lkeys"], jp["rkeys"]
    index = None
    if lkeys:
        index = {}
        for i, r in enumerate(rh):
            k = tuple(f(r) for f in rkeys)
            if any(v is None for v in k):
                continue
            index.setdefault(k, []).append(i)
    matched_r = set()
    out = []
    jtype = jp["type"]

    def test(row):
        try:
            return on_f(row) is True
        except RuntimeErr as e:
            bad.report_row(row, "RUNTIME_ERROR", "join predicate: %s" % e.message)
            return False

    for l in lh:
        if index is not None:
            k = tuple(f(l) for f in lkeys)
            cands = [] if any(v is None for v in k) else index.get(k, [])
        else:
            cands = range(len(rh))
        hit = False
        for i in cands:
            r = rh[i]
            if within is not None:
                a, b = l.get(lts), r.get(rts)
                if a is None or b is None or abs((a - b).total_seconds()) > within:
                    continue
            row = dict(r)
            row.update(l)
            if test(row):
                out.append(row)
                hit = True
                matched_r.add(i)
        if not hit and jtype in ("left", "full"):
            row = dict(rnull)
            row.update(l)
            out.append(row)
    if jtype in ("right", "full"):
        for i, r in enumerate(rh):
            if i not in matched_r:
                row = dict(r)
                row.update(lnull)
                if META in r:
                    row[META] = r[META]
                out.append(row)

    def project(row):
        o = {}
        if META in row:
            o[META] = row[META]
        for name, f in jp["proj"]:
            o[name] = f(row)
        return o
    return map_rows(out, project, bad, "project")


def _ingest_phase(fn):
    """Mark bad records raised by `fn` as ingestion-time (per-file validity)."""
    def wrapper(*a, **kw):
        bad = next((x for x in list(a) + list(kw.values()) if isinstance(x, BadRecords)), None)
        if bad is None:
            return fn(*a, **kw)
        prev = bad.ingesting
        bad.ingesting = True
        try:
            return fn(*a, **kw)
        finally:
            bad.ingesting = prev
    return wrapper


load_inputs = _ingest_phase(load_inputs)
ingest_source = _ingest_phase(ingest_source)


def run_multi(parsed, config, files, cli, params, bad):
    plan = plan_multi(parsed, config, params)
    loaded = {}

    def load(name):
        if name not in loaded:
            src = plan["by_name"][name]
            loaded[name] = ingest_source(src, files[name], plan["source_types"][name], cli, bad, params)
        return loaded[name]

    data = {}
    for alias, sname in plan["alias_src"].items():
        _types, rows = load(sname)
        for kind, name, ty, f in plan["with_steps"][alias]:
            if kind == "filter":
                rows = map_rows(rows, lambda r, f=f: r if f(r) is True else _DROP, bad,
                                "with %s filter" % alias)
            else:
                rows = map_rows(rows, lambda r, f=f, name=name, ty=ty: dict(r, **{name: conv_decl(f(r), ty)}),
                                bad, "with %s calc '%s'" % (alias, name))
        data[alias] = rows
    for jp in plan["joins"]:
        data[jp["out"]] = execute_join(jp, data[jp["left"]], data[jp["right"]], bad)
    final = plan["joins"][-1]
    rows = data[final["out"]]
    types = final["types"]
    return finish_multi(parsed, types, rows, params, bad)


def finish_multi(parsed, types, rows, params, bad):
    program = parsed["program"]
    if any(st[0] == "window" for st in program):
        kept = []
        for r in rows:
            if r.get("timestamp") is None:
                bad.report_row(r, "MISSING_REQUIRED_FIELD", "row has no timestamp after project; cannot be windowed",
                               {"column": "timestamp", "value": None})
                continue
            kept.append(r)
        rows = kept
    ds = Dataset(list(types), dict(types), rows, {})
    return run(program, ds, None, params, bad)


def legacy_requirements(parsed):
    program = parsed["program"]
    schema_fields = parsed["schema"]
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
    return schema_types, required, needed


def run_config_legacy(parsed, config, files, cli, params, bad):
    """Ingest config for a pipeline without per-source schemas: each source is
    loaded exactly like plain --input files (with its own overrides)."""
    schema_types, required, needed = legacy_requirements(parsed)
    if not any(files[s["name"]] for s in config):
        raise IOErr("no input files found")
    datasets = []
    for s in config:
        paths = files[s["name"]]
        if not paths:
            continue
        tz = s["tz"] or cli["tz"]
        nulls = s["nulls"] if s["nulls"] is not None else cli["nulls"]
        fmt = s["format"] or cli["format"]
        tsf = s["timestamp_format"] or cli["timestamp_format"]
        ds = load_inputs(paths, fmt, tz, tsf, nulls, schema_types, required, bad, needed,
                         numeric_agg_columns(parsed["program"]))
        if s["defaults"] or s["required"]:
            kept = []
            for r in ds.rows:
                for col, dv in s["defaults"].items():
                    if r.get(col) is None and col in ds.types:
                        v, _k = _default_cell(dv)
                        if v is not None and ds.types[col] == FLOAT and isinstance(v, int):
                            v = float(v)
                        r[col] = v
                miss = [c for c in s["required"] if r.get(c) is None]
                if miss:
                    meta = r.get(META, (None, None))
                    bad.report(meta[0], meta[1], "MISSING_REQUIRED_FIELD",
                               "required field '%s' is null or missing" % miss[0], {"source": s["name"]})
                    continue
                kept.append(r)
            ds.rows = kept
        datasets.append(ds)
    if len(datasets) == 1:
        ds = datasets[0]
    else:
        names, types, rows = [], {}, []
        for d in datasets:
            for n in d.columns:
                if n not in types:
                    names.append(n)
                    types[n] = d.types[n]
                elif types[n] != d.types[n]:
                    types[n] = combine_types([types[n], d.types[n]])
        for d in datasets:
            for r in d.rows:
                for n in names:
                    v = r.get(n)
                    if v is not None and n in d.types and d.types[n] != types[n]:
                        if types[n] == FLOAT:
                            v = float(v)
                        elif types[n] == STRING:
                            v = _cast_value(v, d.types[n], STRING)
                    r[n] = v
                rows.append(r)
        ds = Dataset(names, types, rows, {})
    return run(parsed["program"], ds, parsed["schema"], params, bad)


def run_config_union(parsed, config, files, cli, params, bad):
    """Ingest config without a sources {} block: concatenate all sources."""
    schemas = parsed.get("schemas") or {}
    types = {}
    rows = []
    for s in config:
        if s["schema"] not in schemas:
            raise ConfigErr("source %r references unknown schema %r" % (s["name"], s["schema"]))
    for s in config:
        fields = resolve_schema(schemas, s["schema"])
        t, r = ingest_source(s, files[s["name"]], fields, cli, bad, params)
        for n, ty in t.items():
            if n in types and types[n] != ty:
                if {types[n], ty} == {INT, FLOAT}:
                    types[n] = FLOAT
                    continue
                raise TypeErr("column '%s' has conflicting types across sources (%s vs %s)"
                              % (n, types[n], ty))
            types.setdefault(n, ty)
        rows.extend(r)
    for r in rows:
        for n, ty in types.items():
            v = r.setdefault(n, None)
            if ty == FLOAT and isinstance(v, int) and not isinstance(v, bool):
                r[n] = float(v)
    ds = Dataset(list(types), types, rows, {})
    return run(parsed["program"], ds, None, params, bad)


# ---------------------------------------------------------------------------
# Part 5: DSL versioning, resumable state, metadata
# ---------------------------------------------------------------------------

MTL_RUNTIME_VERSION = "1.5.0"
SUPPORTED_MAJOR = 1
SUPPORTED_MINOR = 5
FINGERPRINT_SCHEMES = ("mtime_size", "xxhash64")
CHECKPOINT_GRANULARITIES = ("file", "rowgroup", "line")


class ArtifactErr(MTLError):
    kind = "artifact_error"
    code = 6


VERSION_RE = re.compile(r"mtl_version[ \t]+(\d+)\.(\d+)[ \t]*(#.*)?")


def extract_version(text):
    """Return (major, minor, text-without-header). The header line is blanked
    so that line numbers in later diagnostics are preserved."""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        st = line.lstrip("﻿").strip()
        if not st or st.startswith("#"):
            continue
        m = VERSION_RE.fullmatch(st)
        if m:
            lines[i] = ""
            major, minor = int(m.group(1)), int(m.group(2))
            if major != SUPPORTED_MAJOR:
                raise ArtifactErr("unsupported mtl_version %d.%d (supported: %d.x)"
                                  % (major, minor, SUPPORTED_MAJOR))
            return major, minor, "\n".join(lines)
        if re.match(r"mtl_version\b", st):
            if re.fullmatch(r"mtl_version[ \t]+(\d+)(\.\d+)*[ \t]*(#.*)?", st):
                nums = re.findall(r"\d+", st.split("#")[0])
                if int(nums[0]) != SUPPORTED_MAJOR:
                    raise ArtifactErr("unsupported mtl_version %s" % st.split()[1])
            raise DSLError("invalid version header %r (expected 'mtl_version <MAJOR>.<MINOR>') at line %d"
                           % (st, i + 1))
        raise ArtifactErr("missing mtl_version header (must be the first non-comment line)")
    raise ArtifactErr("missing mtl_version header (must be the first non-comment line)")


def _walk_nodes(obj, out):
    if isinstance(obj, tuple):
        if obj and isinstance(obj[0], str):
            out.append(obj)
        for ch in obj:
            if isinstance(ch, (tuple, list, dict)):
                _walk_nodes(ch, out)
    elif isinstance(obj, list):
        for ch in obj:
            _walk_nodes(ch, out)
    elif isinstance(obj, dict):
        for ch in obj.values():
            _walk_nodes(ch, out)
    return out


def used_features(parsed):
    """List of ((major, minor), description) for version-gated constructs."""
    feats = []
    if "schemas" in parsed:
        feats.append(((1, 2), "schema/pipeline blocks"))
    if parsed.get("params"):
        feats.append(((1, 2), "params block"))
    if parsed.get("sources") is not None:
        feats.append(((1, 4), "sources block"))
    if parsed.get("joins"):
        feats.append(((1, 4), "join"))
    if parsed.get("withs"):
        feats.append(((1, 4), "with block"))
    program = parsed["program"]
    for st in program:
        if st[0] == "calc":
            feats.append(((1, 2), "calc"))
        elif st[0] == "window" and isinstance(st[1], tuple):
            feats.append(((1, 2), "param()"))
    nodes = _walk_nodes([program, parsed.get("schema"), parsed.get("schemas"),
                         parsed.get("withs"), parsed.get("joins")], [])
    for nd in nodes:
        if nd[0] == "param" and len(nd) == 2:
            feats.append(((1, 2), "param()"))
        elif nd[0] == "call" and len(nd) == 3 and isinstance(nd[2], list):
            if nd[1] in ("lag", "lead"):
                feats.append(((1, 2), "%s()" % nd[1]))
            elif nd[1] == "coalesce":
                feats.append(((1, 3), "coalesce()"))
    return feats


def check_version_gates(parsed, version):
    major, minor = version
    worst = None
    for req, desc in used_features(parsed):
        if req > (major, minor) and (worst is None or req > worst[0]):
            worst = (req, desc)
    if worst is not None:
        raise DSLError("%s requires mtl_version %d.%d or later (declared %d.%d)"
                       % (worst[1], worst[0][0], worst[0][1], major, minor))
    if (major, minor) < (1, 3) and any(
            st[0] == "aggregate" and any(fn == "count" and col is not None for fn, col, _a in st[1])
            for st in parsed["program"]):
        return ("WARNING:version:DSL declares mtl_version %d.%d; count(column) null semantics "
                "differ in 1.3+, behavior follows the declared version" % (major, minor))
    if (major, minor) < (1, 3) and any(st[0] in ("filter", "apply") for st in parsed["program"]):
        return ("WARNING:version:DSL declares mtl_version %d.%d; null handling (three-valued logic) "
                "differs in 1.3+, behavior follows the declared version" % (major, minor))
    return None


def sha256_hex(data):
    import hashlib
    return hashlib.sha256(data).hexdigest()


def iso_now(dt=None):
    dt = (dt or datetime.now(UTC)).astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (dt.microsecond // 1000)


def _xxh64(data):
    try:
        import xxhash
        return xxhash.xxh64(data).hexdigest()
    except ImportError:
        pass
    M = 0xFFFFFFFFFFFFFFFF
    P1, P2, P3, P4, P5 = (11400714785074694791, 14029467366897019727, 1609587929392839161,
                          9650029242287828579, 2870177450012600261)

    def rotl(x, r):
        return ((x << r) | (x >> (64 - r))) & M

    def rnd(acc, inp):
        acc = (acc + inp * P2) & M
        return (rotl(acc, 31) * P1) & M

    def merge(acc, val):
        acc ^= rnd(0, val)
        return (acc * P1 + P4) & M

    n = len(data)
    i = 0
    if n >= 32:
        v1, v2, v3, v4 = (P1 + P2) & M, P2, 0, (-P1) & M
        while i + 32 <= n:
            v1 = rnd(v1, int.from_bytes(data[i:i + 8], "little"))
            v2 = rnd(v2, int.from_bytes(data[i + 8:i + 16], "little"))
            v3 = rnd(v3, int.from_bytes(data[i + 16:i + 24], "little"))
            v4 = rnd(v4, int.from_bytes(data[i + 24:i + 32], "little"))
            i += 32
        h = (rotl(v1, 1) + rotl(v2, 7) + rotl(v3, 12) + rotl(v4, 18)) & M
        for v in (v1, v2, v3, v4):
            h = merge(h, v)
    else:
        h = P5
    h = (h + n) & M
    while i + 8 <= n:
        h ^= rnd(0, int.from_bytes(data[i:i + 8], "little"))
        h = (rotl(h, 27) * P1 + P4) & M
        i += 8
    if i + 4 <= n:
        h ^= (int.from_bytes(data[i:i + 4], "little") * P1) & M
        h = (rotl(h, 23) * P2 + P3) & M
        i += 4
    while i < n:
        h ^= (data[i] * P5) & M
        h = (rotl(h, 11) * P1) & M
        i += 1
    h ^= h >> 33
    h = (h * P2) & M
    h ^= h >> 29
    h = (h * P3) & M
    h ^= h >> 32
    return "%016x" % h


def compute_fingerprint(path, scheme):
    try:
        if scheme == "mtime_size":
            st = os.stat(path)
            return {"scheme": "mtime_size", "mtime_epoch_ms": st.st_mtime_ns // 1000000,
                    "size_bytes": st.st_size}
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        raise IOErr("cannot read input file %s: %s" % (path, e))
    if path.lower().endswith(".gz") or data[:2] == b"\x1f\x8b":
        try:
            data = gzip.decompress(data)
        except (OSError, EOFError, zlib.error):
            pass
    return {"scheme": "xxhash64", "hash": _xxh64(data)}


def _atomic_write(path, data):
    d = os.path.dirname(os.path.abspath(path))
    tmp = os.path.join(d, ".%s.tmp-%d" % (os.path.basename(path), os.getpid()))
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


STATE_FIELDS = ("pipeline", "dsl_version", "dsl_sha256", "ingest_config_sha256", "created_at", "last_run")


class RunState:
    """Persistent resumable state for one pipeline (file-level checkpoints)."""

    def __init__(self, state_dir, pipeline, dsl_version, dsl_sha, cfg_sha, resume, scheme):
        self.state_dir = state_dir
        self.pipeline = pipeline
        self.dsl_version = dsl_version
        self.dsl_sha = dsl_sha
        self.cfg_sha = cfg_sha
        self.resume = resume
        self.scheme = scheme
        self.prev = None
        self.prev_files = {}
        self.files = []        # [(source, canonical path, original path, fingerprint)]
        self.skipped = set()
        self._read_log = {}
        if state_dir is None:
            return
        if os.path.exists(state_dir) and not os.path.isdir(state_dir):
            raise ArtifactErr("state dir %s exists and is not a directory" % state_dir)
        self.path = os.path.join(state_dir, "%s.state.json" % pipeline)
        self.cache_dir = os.path.join(state_dir, "%s.cache" % pipeline)
        if resume:
            self._load()

    def _load(self):
        if not os.path.isfile(self.path):
            raise ArtifactErr("cannot resume: state file %s not found" % self.path)
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, ValueError, UnicodeDecodeError) as e:
            raise ArtifactErr("cannot resume: malformed state file %s: %s" % (self.path, e))
        if not isinstance(st, dict) or any(k not in st for k in STATE_FIELDS) \
                or not isinstance(st["last_run"], dict) \
                or not isinstance(st["last_run"].get("files"), list):
            raise ArtifactErr("cannot resume: malformed state file %s" % self.path)
        if st["pipeline"] != self.pipeline:
            raise ArtifactErr("cannot resume: state belongs to pipeline %r, not %r"
                              % (st["pipeline"], self.pipeline))
        if st["dsl_sha256"] != self.dsl_sha or st["ingest_config_sha256"] != self.cfg_sha:
            what = "DSL" if st["dsl_sha256"] != self.dsl_sha else "ingest config"
            raise ArtifactErr("cannot resume: breaking change detected (%s content differs from the saved state)"
                              % what)
        for ent in st["last_run"]["files"]:
            if not isinstance(ent, dict) or not isinstance(ent.get("path"), str) \
                    or not isinstance(ent.get("fingerprint"), dict):
                raise ArtifactErr("cannot resume: malformed file entry in state file %s" % self.path)
            if ent.get("status") == "done":
                self.prev_files[ent["path"]] = ent
        self.prev = st

    def _cache_file(self, cpath, fp):
        key = sha256_hex((cpath + "\x00" + json.dumps(fp, sort_keys=True)).encode("utf-8"))
        return os.path.join(self.cache_dir, key + ".bin")

    def discover(self, by_source):
        """by_source: {source name: [paths]} of files discovered for this run."""
        global _READ_ORIG
        seen = set()
        for source in sorted(by_source):
            for p in by_source[source]:
                if p == "-":
                    continue
                c = canon_path(p)
                if c in seen:
                    continue
                seen.add(c)
                fp = compute_fingerprint(p, self.scheme)
                self.files.append((source, c, p, fp))
                prev = self.prev_files.get(c)
                if self.resume and prev is not None and prev.get("fingerprint") == fp:
                    cf = self._cache_file(c, fp)
                    try:
                        with open(cf, "rb") as f:
                            _READ_OVERRIDE[c] = f.read()
                    except OSError:
                        pass  # no cached copy: re-read the (unchanged) file
                    self.skipped.add(c)
        self.files.sort(key=lambda x: (x[1], x[0]))
        if self.state_dir is not None:
            _READ_ORIG[0] = self._read_log

    def watermarks(self):
        out = {}
        for source, c, _p, _fp in self.files:
            ts = _FILE_MAXTS.get(c)
            cur = out.get(source)
            if ts is not None and (cur is None or ts > cur):
                out[source] = ts
            else:
                out.setdefault(source, cur)
        return {s: {"max_timestamp_utc": format_ts(out[s]) if out[s] is not None else None}
                for s in sorted(out)}

    def commit(self, run_id, completed_at):
        if self.state_dir is None:
            return
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            keep = set()
            for _s, c, _p, fp in self.files:
                cf = self._cache_file(c, fp)
                keep.add(os.path.basename(cf))
                data = _READ_OVERRIDE.get(c)
                if data is None:
                    data = self._read_log.get(c)
                if data is None:
                    if os.path.exists(cf):
                        continue
                    continue
                if not os.path.exists(cf):
                    _atomic_write(cf, data)
            created = self.prev["created_at"] if (self.resume and self.prev) else completed_at
            state = {
                "pipeline": self.pipeline,
                "dsl_version": self.dsl_version,
                "dsl_sha256": self.dsl_sha,
                "ingest_config_sha256": self.cfg_sha,
                "created_at": created,
                "last_run": {
                    "run_id": run_id,
                    "completed_at": completed_at,
                    "files": [{"source": s, "path": c, "fingerprint": fp, "status": "done"}
                              for s, c, _p, fp in self.files],
                    "watermarks": self.watermarks(),
                },
            }
            _atomic_write(self.path, (json.dumps(state, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
            for name in os.listdir(self.cache_dir):
                if name not in keep:
                    try:
                        os.unlink(os.path.join(self.cache_dir, name))
                    except OSError:
                        pass
        except OSError as e:
            raise ArtifactErr("cannot write state in %s: %s" % (self.state_dir, e))


_READ_ORIG = [None]   # optional dict collecting bytes read per canonical path


def format_duration(secs):
    if secs is None:
        return None
    if isinstance(secs, float) and not secs.is_integer():
        ms = int(round(secs * 1000))
        return "%dms" % ms
    secs = int(secs)
    for unit, mult in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if secs % mult == 0 and secs >= mult:
            return "%d%s" % (secs // mult, unit)
    return "%ds" % secs


def expr_to_str(e):
    k = e[0]
    if k == "col":
        return e[1]
    if k == "lit":
        if e[2] == STRING:
            return "'%s'" % e[1]
        if e[2] == BOOL:
            return "true" if e[1] else "false"
        return repr(e[1])
    if k == "param":
        return "param('%s')" % e[1]
    if k == "cmp":
        return "%s%s%s" % (expr_to_str(e[2]), e[1], expr_to_str(e[3]))
    if k in ("and", "or"):
        return "(%s %s %s)" % (expr_to_str(e[1]), "&" if k == "and" else "|", expr_to_str(e[2]))
    if k == "not":
        return "!" + expr_to_str(e[1])
    if k == "arith":
        return "(%s%s%s)" % (expr_to_str(e[2]), e[1], expr_to_str(e[3]))
    if k == "neg":
        return "-" + expr_to_str(e[1])
    if k == "pos":
        return expr_to_str(e[1])
    if k == "call":
        return "%s(%s)" % (e[1], ",".join(expr_to_str(a) for a in e[2]))
    if k == "cast":
        return "cast(%s as %s)" % (expr_to_str(e[1]), e[2])
    if k == "in":
        return "%s in %s" % (expr_to_str(e[1]), expr_to_str(e[2]))
    if k == "strop":
        return "%s %s %s" % (expr_to_str(e[2]), e[1], expr_to_str(e[3]))
    return str(e)


def _operand_str(o):
    if isinstance(o, tuple):
        return "(%s⋈%s)" % (o[1], o[2])
    return o


def pipeline_metadata(parsed, params):
    program = parsed["program"]
    group_by, window, aggs, post = [], None, [], []
    for st in program:
        if st[0] == "group_by":
            group_by = list(st[1])
        elif st[0] == "window":
            secs = st[1]
            if isinstance(secs, tuple):
                pv = params.get(secs[1], (None, None))[1]
                dur = pv if isinstance(pv, str) else format_duration(pv)
            else:
                dur = format_duration(secs)
            window = {"duration": dur, "aligned_to_epoch": True}
        elif st[0] == "aggregate":
            aggs = sorted(a[2] for a in st[1])
        elif st[0] == "calc" and st[4] == "post_agg":
            post.append(st[1])
    joins = []
    for j in parsed.get("joins") or []:
        conj = []
        _conjuncts(j["on"], conj)
        keys = [expr_to_str(c) for c in conj
                if c[0] == "cmp" and c[1] == "==" and c[2][0] == "col" and c[3][0] == "col"]
        joins.append({"left": _operand_str(j["left"]), "right": _operand_str(j["right"]),
                      "type": j.get("type_raw") or j["type"],
                      "temporal_within": j.get("within_raw") or format_duration(j["within"]),
                      "on_keys": keys})
    return {"name": parsed.get("name") or "default", "schema": parsed.get("using"),
            "group_by": group_by, "window": window, "aggregates": aggs,
            "post_agg_calcs": sorted(post), "joins": joins}


BAD_KINDS_ORDER = ("PARSE_TYPE_MISMATCH", "TIMESTAMP_PARSE_ERROR", "RUNTIME_ERROR", "TYPE_ERROR",
                   "MISSING_REQUIRED_FIELD", "PARQUET_TYPE_MISMATCH")


def build_metadata(ctx):
    rs = ctx["state"]
    bad = ctx["bad"]
    bad_by_file = {}
    counts = {k: 0 for k in BAD_KINDS_ORDER}
    cache = {}
    for r in bad.records:
        counts[r["error"]] = counts.get(r["error"], 0) + 1
        f = r.get("file")
        if id(r) not in bad.ingest_ids:
            continue
        if f and f != "-":
            c = cache.get(f)
            if c is None:
                c = cache[f] = canon_path(f)
            bad_by_file[c] = bad_by_file.get(c, 0) + 1
    extra = sorted(k for k in counts if k not in BAD_KINDS_ORDER)
    counts = {k: counts[k] for k in list(BAD_KINDS_ORDER) + extra}
    sources = {}
    for s in ctx["source_names"]:
        sources.setdefault(s, [])
    for source, c, p, fp in rs.files:
        stats = _FILE_STATS.get(c)
        fmt = stats["format"] if stats else (split_ext(p)[0] or ctx["format_hint"])
        rows_read = stats["rows_read"] if stats else 0
        nbad = bad_by_file.get(c, 0)
        sources.setdefault(source, []).append({
            "path": c, "fingerprint": fp, "format": fmt, "rows_read": rows_read,
            "rows_valid": max(rows_read - nbad, 0), "rows_bad": nbad})
    if ctx.get("stdin"):
        stats = ctx.get("stdin_stats") or {}
        nbad = sum(1 for r in bad.records if r.get("file") == "-" and id(r) in bad.ingest_ids)
        rr = stats.get("rows_read", 0)
        sources.setdefault("default", []).append({
            "path": "-", "fingerprint": None, "format": stats.get("format"),
            "rows_read": rr, "rows_valid": max(rr - nbad, 0), "rows_bad": nbad})
    src_list = [{"name": n, "files": sorted(sources[n], key=lambda x: x["path"])} for n in sorted(sources)]
    params = {}
    for k in sorted(ctx["params"]):
        params[k] = to_json_value(ctx["params"][k][1])
    result = ctx["result"]
    is_array = isinstance(result, list)
    pm = pipeline_metadata(ctx["parsed"], ctx["params"])
    windowed = pm["window"] is not None
    started, completed = ctx["started"], ctx["completed"]
    return {
        "run": {
            "run_id": ctx["run_id"],
            "started_at": iso_now(started),
            "completed_at": iso_now(completed),
            "duration_ms": max(int((completed - started).total_seconds() * 1000), 0),
            "resume": bool(ctx["resume"]),
        },
        "versions": {
            "mtl_runtime": MTL_RUNTIME_VERSION,
            "dsl_version": ctx["dsl_version"],
            "dsl_sha256": ctx["dsl_sha"],
            "ingest_config_sha256": ctx["cfg_sha"],
        },
        "inputs": {
            "sources": src_list,
            "params": params,
            "tz": ctx["tz_name"],
            "timestamp_format": ctx["timestamp_format"],
            "null_markers": list(ctx["nulls"]),
        },
        "pipeline": pm,
        "udfs": [],
        "quality": {
            "strict": bool(bad.strict),
            "bad_record_counts": counts,
        },
        "output": {
            "shape": "array" if is_array else "object",
            "row_count": len(result) if is_array else 1,
            "ordering": {
                "primary": "window_start" if windowed else None,
                "secondary": list(pm["group_by"]),
            },
            "key_ordering": {
                "window_keys_first": windowed,
                "aggregate_aliases_lex": True,
                "post_agg_calcs_lex": True,
            },
        },
    }


def write_metadata(meta, path):
    try:
        text = json.dumps(meta, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    except ValueError as e:
        raise RuntimeErr("metadata is not finite: %s" % e)
    try:
        _atomic_write(path, text.encode("utf-8"))
    except OSError as e:
        raise IOErr("cannot write metadata %s: %s" % (path, e))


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


def write_result(result, out_path):
    try:
        text = json.dumps(result, ensure_ascii=False, allow_nan=False)
    except ValueError as e:
        raise RuntimeErr("result is not finite: %s" % e)
    text += "\n"
    if out_path is None or out_path == "-":
        sys.stdout.write(text)
        sys.stdout.flush()
    else:
        try:
            with open(out_path, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError as e:
            raise IOErr("cannot write output %s: %s" % (out_path, e))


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
    ap.add_argument("--ingest-config", dest="ingest_config", default=None)
    ap.add_argument("--meta-out", dest="meta_out", default=None)
    ap.add_argument("--state-dir", dest="state_dir", default=None)
    ap.add_argument("--resume", action="store_true", default=False)
    ap.add_argument("--fingerprint", default="mtime_size")
    ap.add_argument("--checkpoint-granularity", dest="checkpoint_granularity", default="file")
    ap.add_argument("--udf", action="append", default=[])
    bad = None
    bad_out = None
    started = datetime.now(UTC)
    try:
        args = ap.parse_args(argv)
        if args.resume and not args.state_dir:
            raise ArtifactErr("--resume requires --state-dir")
        if args.fingerprint not in FINGERPRINT_SCHEMES:
            raise IOErr("invalid arguments: --fingerprint must be one of %s" % ", ".join(FINGERPRINT_SCHEMES))
        if args.checkpoint_granularity not in CHECKPOINT_GRANULARITIES:
            raise IOErr("invalid arguments: --checkpoint-granularity must be one of %s"
                        % ", ".join(CHECKPOINT_GRANULARITIES))
        if args.state_dir and os.path.exists(args.state_dir) and not os.path.isdir(args.state_dir):
            raise ArtifactErr("state dir %s exists and is not a directory" % args.state_dir)
        for u in args.udf or []:
            if not os.path.isfile(u):
                raise ConfigErr("UDF file not found: %s" % u)
        inputs = list(args.input or []) + list(args.csv or [])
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
                dsl_bytes = sys.stdin.buffer.read()
            except (OSError, ValueError) as e:
                raise IOErr("cannot read DSL from stdin: %s" % e)
        else:
            try:
                with open(args.dsl, "rb") as f:
                    dsl_bytes = f.read()
            except FileNotFoundError:
                raise IOErr("DSL file not found: %s" % args.dsl)
            except OSError as e:
                raise IOErr("cannot read DSL file %s: %s" % (args.dsl, e))
        try:
            dsl_text = dsl_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as e:
            raise IOErr("cannot read DSL file %s: %s" % (args.dsl, e))
        dsl_sha = sha256_hex(dsl_bytes)
        v_major, v_minor, dsl_text = extract_version(dsl_text)
        dsl_version = "%d.%d" % (v_major, v_minor)

        cli_params = {}
        for item in args.param or []:
            if "=" not in item:
                raise IOErr("invalid --param %r (expected key=value)" % item)
            k, v = item.split("=", 1)
            k = k.strip()
            if not IDENT_RE.fullmatch(k):
                raise IOErr("invalid --param name %r" % k)
            cli_params[k] = v

        if not inputs and not args.ingest_config:
            try:
                pre = parse_dsl(dsl_text)
            except MTLError:
                pre = None
            if pre is not None and pre.get("sources") is not None:
                raise ConfigErr("--ingest-config is required for multi-source pipelines")
            try:
                tty = sys.stdin is None or sys.stdin.isatty()
            except (OSError, ValueError):
                tty = True
            if args.dsl == "-" or tty:
                if pre is None:
                    parse_dsl(dsl_text)
                raise IOErr("invalid arguments: --input is required")
            inputs = ["-"]
        parsed = parse_dsl(dsl_text)
        program = parsed["program"]
        schema_fields = parsed["schema"]
        warning = check_version_gates(parsed, (v_major, v_minor))
        cfg_sha = None
        if args.ingest_config and os.path.isfile(args.ingest_config):
            try:
                with open(args.ingest_config, "rb") as f:
                    cfg_sha = sha256_hex(f.read())
            except OSError:
                cfg_sha = None
        pname = parsed.get("name") or "default"
        track = bool(args.state_dir or args.meta_out)
        rstate = RunState(args.state_dir, pname, dsl_version, dsl_sha, cfg_sha, args.resume, args.fingerprint)

        def finish(result, source_names, stdin=False):
            bad.write(bad_out)
            write_result(result, args.out)
            completed = datetime.now(UTC)
            import uuid
            run_id = str(uuid.uuid4())
            if args.meta_out:
                meta = build_metadata({
                    "state": rstate, "bad": bad, "source_names": source_names, "format_hint": fmt,
                    "stdin": stdin, "stdin_stats": _FILE_STATS.get("-"), "params": params,
                    "result": result, "parsed": parsed, "started": started, "completed": completed,
                    "run_id": run_id, "resume": args.resume, "dsl_version": dsl_version,
                    "dsl_sha": dsl_sha, "cfg_sha": cfg_sha, "tz_name": args.tz,
                    "timestamp_format": args.timestamp_format, "nulls": nulls})
                write_metadata(meta, args.meta_out)
            rstate.commit(run_id, iso_now(completed))
            if warning:
                sys.stderr.write(warning + "\n")
            return 0

        # timezone
        if args.tz.upper() in ("UTC", "Z"):
            tz = UTC
        else:
            try:
                tz = ZoneInfo(args.tz)
            except Exception:
                raise IOErr("unknown timezone: %s" % args.tz)

        params = resolve_params(parsed["params"], cli_params, tz)

        if args.ingest_config:
            config = load_ingest_config(args.ingest_config)
            if parsed.get("sources") is not None:
                names = {s["name"] for s in config}
                for sname, _alias in parsed["sources"]:
                    if sname not in names:
                        raise ConfigErr("unknown source %r (not declared in ingest config)" % sname)
            schemas = parsed.get("schemas") or {}
            multi = parsed.get("sources") is not None
            # Legacy (schema-less) ingestion: the DSL declares no schemas, or
            # a single-stream pipeline whose sources do not name a schema.
            legacy_cfg = not multi and (not schemas or any(s["schema"] is None for s in config))
            if not multi and not legacy_cfg and all(
                    s["schema"] == parsed.get("using") and not (s["rename"] or s["cast"] or s["drop"])
                    for s in config):
                legacy_cfg = True
            if not legacy_cfg:
                for s in config:
                    if s["schema"] is None:
                        raise ConfigErr("source %r: missing 'schema'" % s["name"])
                    if s["schema"] not in schemas:
                        raise ConfigErr("source %r references unknown schema %r" % (s["name"], s["schema"]))
            cli = {"tz": tz, "nulls": nulls, "format": fmt, "timestamp_format": args.timestamp_format}
            if multi:
                plan_multi(parsed, config, params)  # static checks before touching data
            files = assign_files(config, fmt, os.path.dirname(os.path.abspath(args.ingest_config)), args.recursive)
            if track:
                rstate.discover(files)
            if multi:
                result = run_multi(parsed, config, files, cli, params, bad)
            elif legacy_cfg:
                result = run_config_legacy(parsed, config, files, cli, params, bad)
            else:
                result = run_config_union(parsed, config, files, cli, params, bad)
            return finish(result, [s["name"] for s in config])
        elif parsed.get("sources") is not None:
            raise ConfigErr("--ingest-config is required for multi-source pipelines")

        schema_types, required, needed = legacy_requirements(parsed)
        paths = resolve_inputs(inputs, args.recursive, fmt)
        if track:
            rstate.discover({"default": paths})
        ds = load_inputs(paths, fmt, tz, args.timestamp_format, nulls,
                         schema_types, required, bad, needed, numeric_agg_columns(program))
        result = run(program, ds, schema_fields, params, bad)
        return finish(result, ["default"], stdin="-" in paths)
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
