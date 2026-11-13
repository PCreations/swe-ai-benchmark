#!/usr/bin/env python3
"""MTL: a small metric transformation language over CSV sales events."""
import argparse
import csv
import glob
import gzip
import io
import json
import math
import os
import re
import sys
import zlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover
    ZoneInfo = None
    ZoneInfoNotFoundError = Exception


# ---------------------------------------------------------------- errors

class MTLError(Exception):
    kind = "runtime_error"
    code = 4


class BadDSL(MTLError):
    kind = "bad_dsl"
    code = 1


class TypeErr(MTLError):
    kind = "type_error"
    code = 2


class BadIO(MTLError):
    kind = "bad_io"
    code = 3


class RuntimeErr(MTLError):
    kind = "runtime_error"
    code = 4


class ConfigErr(MTLError):
    kind = "config_error"
    code = 5


class ArtifactErr(MTLError):
    kind = "artifact_error"
    code = 6


# ---------------------------------------------------------------- types

INT, FLOAT, STR, TS, BOOL = "int", "float", "string", "timestamp", "bool"
NUMERIC = (INT, FLOAT)


def kind_of(t):
    return "number" if t in NUMERIC else t


# ---------------------------------------------------------------- lexer

TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<num>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|==|!=|<|>|=|&|\||!|\(|\)|\[|\]|\{|\}|,|\*|\+|-|/|:|@|\.)
""", re.VERBOSE)


class Tok:
    __slots__ = ("type", "value", "pos")

    def __init__(self, type_, value, pos):
        self.type, self.value, self.pos = type_, value, pos

    def __repr__(self):
        return f"{self.type}:{self.value!r}"


def tokenize(text):
    toks = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in ("'", '"'):
            j = text.find(c, i + 1)
            if j < 0:
                raise BadDSL(f"unterminated string literal at position {i}")
            s = text[i + 1:j]
            if "\\" in s:
                raise BadDSL("escape sequences are not allowed in string literals")
            toks.append(Tok("str" if c == "'" else "dstr", s, i))
            i = j + 1
            continue
        m = TOKEN_RE.match(text, i)
        if not m:
            raise BadDSL(f"unexpected character {c!r} at position {i}")
        kind = m.lastgroup
        val = m.group(kind)
        if kind == "num":
            # a number immediately followed by an identifier char is malformed
            end = m.end()
            if end < n and (text[end].isalnum() or text[end] == "_"):
                raise BadDSL(f"malformed number near {text[i:end + 1]!r}")
            if re.fullmatch(r"\d+", val):
                toks.append(Tok("int", int(val), i))
            else:
                toks.append(Tok("float", float(val), i))
        elif kind == "ident":
            if val in ("true", "false"):
                toks.append(Tok("bool", val == "true", i))
            else:
                toks.append(Tok("ident", val, i))
        elif kind == "op":
            toks.append(Tok("op", val, i))
        i = m.end()
    toks.append(Tok("eof", None, n))
    return toks


# ---------------------------------------------------------------- AST

class Lit:
    def __init__(self, value, type_):
        self.value, self.type = value, type_


class Col:
    def __init__(self, name):
        self.name = name


class Unary:
    def __init__(self, op, operand):
        self.op, self.operand = op, operand


class Binary:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Call:
    def __init__(self, name, args):
        self.name, self.args = name, args


class Param:
    def __init__(self, name):
        self.name = name


class Cast:
    def __init__(self, expr, type_):
        self.expr, self.type = expr, type_


TYPE_NAMES = {STR, INT, FLOAT, BOOL, TS}
STR_FUNCS = {"starts_with", "ends_with", "contains"}
WINDOW_FUNCS = {"lag", "lead"}
TRANSFORMS = {"len", "day", "month", "year", "round", "coalesce"} | STR_FUNCS | WINDOW_FUNCS
AGG_FUNCS = {"average", "median", "sum", "count", "std", "var", "min", "max"}
CMP_OPS = {"<", "<=", ">", ">=", "==", "!="}


class Parser:
    def __init__(self, text, qualified=False):
        self.toks = tokenize(text)
        self.i = 0
        self.qualified = qualified

    def peek(self, k=0):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def is_op(self, v, k=0):
        t = self.peek(k)
        return t.type == "op" and t.value == v

    def is_ident(self, v=None, k=0):
        t = self.peek(k)
        return t.type == "ident" and (v is None or t.value == v)

    def expect_op(self, v):
        t = self.next()
        if t.type != "op" or t.value != v:
            raise BadDSL(f"expected {v!r} but found {self._desc(t)}")
        return t

    def expect_colname(self):
        """A column name: bare identifier or quoted string literal."""
        t = self.peek()
        if t.type in ("str", "dstr"):
            self.next()
            if not re.fullmatch(r"[A-Za-z_]\w*", t.value):
                raise BadDSL(f"invalid column name {t.value!r}")
            return t.value
        return self.expect_ident("column name")

    def expect_ident(self, what="identifier"):
        t = self.next()
        if t.type != "ident":
            raise BadDSL(f"expected {what} but found {self._desc(t)}")
        return t.value

    def expect_type(self):
        t = self.next()
        if t.type != "ident" or t.value not in TYPE_NAMES:
            raise BadDSL(f"unknown type {self._desc(t)}")
        return t.value

    def parse_literal(self):
        t = self.next()
        neg = False
        if t.type == "op" and t.value == "-":
            neg = True
            t = self.next()
            if t.type not in ("int", "float"):
                raise BadDSL("expected a numeric literal after '-'")
        if t.type == "int":
            return Lit(-t.value if neg else t.value, INT)
        if t.type == "float":
            return Lit(-t.value if neg else t.value, FLOAT)
        if t.type in ("str", "dstr"):
            return Lit(t.value, STR)
        if t.type == "bool":
            return Lit(t.value, BOOL)
        raise BadDSL(f"expected a literal but found {self._desc(t)}")

    def expect_eof(self):
        t = self.peek()
        if t.type != "eof":
            raise BadDSL(f"unexpected trailing input {self._desc(t)}")

    @staticmethod
    def _desc(t):
        if t.type == "eof":
            return "end of statement"
        return repr(t.value)

    # expression grammar: or > and > not > comparison > additive > mult > unary minus > primary
    def parse_expr(self):
        left = self.parse_and()
        while self.is_op("|"):
            self.next()
            left = Binary("|", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_not()
        while self.is_op("&"):
            self.next()
            left = Binary("&", left, self.parse_not())
        return left

    def parse_not(self):
        if self.is_op("!"):
            self.next()
            return Unary("!", self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self):
        left = self.parse_add()
        t = self.peek()
        if t.type == "op" and t.value in CMP_OPS:
            self.next()
            right = self.parse_add()
            left = Binary(t.value, left, right)
        elif self.is_ident("in"):
            self.next()
            right = self.parse_add()
            left = Binary("in", left, right)
        elif self.peek().type == "ident" and self.peek().value in STR_FUNCS:
            fn = self.next().value
            right = self.parse_add()
            left = Call(fn, [left, right])
        t = self.peek()
        if ((t.type == "op" and t.value in CMP_OPS) or self.is_ident("in")
                or (t.type == "ident" and t.value in STR_FUNCS)):
            raise BadDSL("chained comparisons are not allowed")
        return left

    def parse_add(self):
        left = self.parse_mul()
        while self.is_op("+") or self.is_op("-"):
            op = self.next().value
            left = Binary(op, left, self.parse_mul())
        return left

    def parse_mul(self):
        left = self.parse_neg()
        while self.is_op("*") or self.is_op("/"):
            op = self.next().value
            left = Binary(op, left, self.parse_neg())
        return left

    def parse_neg(self):
        if self.is_op("-"):
            self.next()
            operand = self.parse_neg()
            if isinstance(operand, Lit) and operand.type in NUMERIC:
                return Lit(-operand.value, operand.type)
            return Unary("-", operand)
        return self.parse_primary()

    def parse_primary(self):
        t = self.next()
        if t.type == "int":
            return Lit(t.value, INT)
        if t.type == "float":
            return Lit(t.value, FLOAT)
        if t.type == "str":
            return Lit(t.value, STR)
        if t.type == "bool":
            return Lit(t.value, BOOL)
        if t.type == "op" and t.value == "(":
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if t.type == "ident":
            if t.value == "in":
                raise BadDSL("unexpected keyword 'in'")
            if t.value == "param" and self.is_op("("):
                self.next()
                nt = self.next()
                if nt.type not in ("str", "dstr"):
                    raise BadDSL("param() requires a quoted parameter name")
                self.expect_op(")")
                return Param(nt.value)
            if t.value == "cast" and self.is_op("("):
                self.next()
                inner = self.parse_expr()
                if not self.is_ident("as"):
                    raise BadDSL("cast() requires 'as <type>'")
                self.next()
                ty = self.expect_type()
                self.expect_op(")")
                return Cast(inner, ty)
            if self.is_op("("):
                if t.value not in TRANSFORMS:
                    raise BadDSL(f"unknown function {t.value!r}")
                self.next()
                args = []
                if not self.is_op(")"):
                    args.append(self.parse_expr())
                    while self.is_op(","):
                        self.next()
                        args.append(self.parse_expr())
                self.expect_op(")")
                return Call(t.value, args)
            if self.qualified and self.is_op("."):
                self.next()
                field = self.expect_ident("field name after '.'")
                return Col(f"{t.value}.{field}")
            return Col(t.value)
        raise BadDSL(f"unexpected {self._desc(t)} in expression")


# ---------------------------------------------------------------- statements

STATEMENT_KEYWORDS = ("filter", "apply", "group_by", "window", "aggregate", "calc")
DURATION_RE = re.compile(r"\s*(\d+)\s*([A-Za-z]+)\s*")
UNIT_SECONDS = {"m": 60, "h": 3600, "d": 86400}
STAGES = ("pre", "post_agg")


def strip_comment(line):
    """Remove a # comment that is outside of a string literal."""
    quote = None
    for idx, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "#":
            return line[:idx]
    return line


def paren_depth(text):
    depth = 0
    quote = None
    for ch in text:
        if quote:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
    return depth, quote is not None


def split_statements(text):
    lines = [strip_comment(l).strip() for l in text.splitlines()]
    stmts = []
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line:
            continue
        stmt = line
        while True:
            depth, in_str = paren_depth(stmt)
            if in_str:
                raise BadDSL("unterminated string literal")
            if depth <= 0 and not stmt.endswith(","):
                break
            # continuation needed: find next non-empty line
            while i < len(lines) and not lines[i]:
                i += 1
            if i >= len(lines):
                break
            stmt = stmt + " " + lines[i]
            i += 1
        stmts.append(stmt)
    return stmts


class Program:
    def __init__(self):
        self.pipeline = []      # ("filter", expr) | ("apply", expr, name)
        self.group_by = None
        self.window = None
        self.aggregate = None
        self.calcs = []         # (name, expr, type, stage)
        self.params = {}        # name -> (type, default Lit or None)
        self.schema = None      # list of (name, type, expr or None) or None
        self.schemas = {}       # all resolved schemas by name
        self.sources = None     # list of (source name, alias) for multi-source pipelines
        self.withs = {}         # alias -> list of ("calc", name, expr, type) | ("filter", expr)
        self.joins = []         # list of join dicts
        self.name = "pipeline"  # pipeline name (state file name)
        self.schema_name = None
        self.window_text = None
        self.version = (1, 5)


def col_refs(e, out=None):
    if out is None:
        out = set()
    if isinstance(e, Col):
        out.add(e.name)
    elif isinstance(e, Unary):
        col_refs(e.operand, out)
    elif isinstance(e, Binary):
        col_refs(e.left, out)
        col_refs(e.right, out)
    elif isinstance(e, Call):
        for a in e.args:
            col_refs(a, out)
    elif isinstance(e, Cast):
        col_refs(e.expr, out)
    return out


def parse_statement(stmt, prog):
    m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)", stmt)
    kw = m.group(1) if m else None
    if kw not in STATEMENT_KEYWORDS:
        raise BadDSL(f"unknown statement: {stmt!r}")
    if kw == "window":
        if prog.window is not None:
            raise BadDSL("multiple window statements")
        wm = re.fullmatch(r"window\s*\((.*)\)\s*", stmt)
        if not wm:
            raise BadDSL(f"malformed window statement: {stmt!r}")
        dm = DURATION_RE.fullmatch(wm.group(1))
        if not dm:
            raise BadDSL(f"invalid duration literal: {wm.group(1).strip()!r}")
        unit = dm.group(2)
        if unit not in UNIT_SECONDS:
            raise BadDSL(f"invalid duration unit {unit!r} (allowed: m, h, d)")
        secs = int(dm.group(1)) * UNIT_SECONDS[unit]
        if secs <= 0:
            raise BadDSL("window duration must be positive")
        prog.window = secs
        prog.window_text = f"{int(dm.group(1))}{unit}"
        return
    p = Parser(stmt)
    p.next()  # keyword
    if kw == "filter":
        p.expect_op("(")
        e = p.parse_expr()
        p.expect_op(")")
        p.expect_eof()
        prog.pipeline.append(("filter", e))
    elif kw == "apply":
        p.expect_op("(")
        e = p.parse_expr()
        p.expect_op(",")
        name = p.expect_ident("new column name")
        p.expect_op(")")
        p.expect_eof()
        prog.pipeline.append(("apply", e, name))
    elif kw == "calc":
        name = p.expect_ident("calc name")
        p.expect_op("=")
        e = p.parse_expr()
        p.expect_op(":")
        ty = p.expect_type()
        p.expect_op("@")
        if p.expect_ident("'stage'") != "stage":
            raise BadDSL("expected @stage(...)")
        p.expect_op("(")
        stage = p.expect_ident("stage name")
        if stage not in STAGES:
            raise BadDSL(f"unknown stage {stage!r} (allowed: pre, post_agg)")
        p.expect_op(")")
        p.expect_eof()
        if any(c[0] == name for c in prog.calcs):
            raise BadDSL(f"duplicate calc name {name!r}")
        prog.calcs.append((name, e, ty, stage))
    elif kw == "group_by":
        if prog.group_by is not None:
            raise BadDSL("multiple group_by statements")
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
        p.expect_eof()
        if len(set(cols)) != len(cols):
            raise BadDSL("duplicate column in group_by")
        prog.group_by = cols
    elif kw == "aggregate":
        if prog.aggregate is not None:
            raise BadDSL("multiple aggregate statements")
        aggs = []
        while True:
            fn = p.expect_ident("aggregate function")
            if fn not in AGG_FUNCS:
                raise BadDSL(f"unknown aggregate function {fn!r}")
            p.expect_op("(")
            if p.is_op("*"):
                p.next()
                col = None
                if fn != "count":
                    raise BadDSL(f"{fn}(*) is not allowed; only count(*)")
            else:
                col = p.expect_ident("column name")
            p.expect_op(")")
            if not p.is_ident("as"):
                raise BadDSL(f"missing alias for {fn}(...)")
            p.next()
            alias = p.expect_ident("alias")
            aggs.append((fn, col, alias))
            if p.is_op(","):
                p.next()
                continue
            break
        p.expect_eof()
        aliases = [a[2] for a in aggs]
        if len(set(aliases)) != len(aliases):
            raise BadDSL("duplicate aggregate alias")
        prog.aggregate = aggs


def parse_statements(stmts, prog):
    for stmt in stmts:
        parse_statement(stmt, prog)
    if prog.aggregate is None:
        raise BadDSL("missing aggregate statement")

    # structural checks on calcs
    aliases = {a[2] for a in prog.aggregate}
    post_names = {c[0] for c in prog.calcs if c[1] is not None and c[3] == "post_agg"}
    reserved_post = set(aliases) | set(prog.group_by or [])
    if prog.window is not None:
        reserved_post |= {"window_start", "window_end"}
    for name, e, ty, stage in prog.calcs:
        if name in aliases:
            raise BadDSL(f"calc {name!r} collides with an aggregate alias")
        if stage == "pre":
            bad = col_refs(e) & (aliases | post_names)
            if bad:
                raise BadDSL(f"pre-stage calc {name!r} references post-aggregation "
                             f"name(s): {', '.join(sorted(bad))}")
        elif name in reserved_post:
            raise BadDSL(f"post_agg calc {name!r} collides with an output key")
    return prog


def find_block_end(text, start):
    """text[start] == '{'; return index of the matching '}'."""
    depth = 0
    quote = None
    for idx in range(start, len(text)):
        ch = text[idx]
        if quote:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return idx
    raise BadDSL("unterminated block: missing '}'")


SCHEMA_HDR = re.compile(r"schema\s+([A-Za-z_]\w*)(?:\s+extends\s+([A-Za-z_]\w*))?\s*\{")
PIPE_HDR = re.compile(r"pipeline\s+([A-Za-z_]\w*)\s+using\s+([A-Za-z_]\w*)\s*\{")
PARAMS_HDR = re.compile(r"(?:^|\n)[ \t]*params\s*\{")


def parse_schema_body(body):
    fields = []
    for line in body.split("\n"):
        line = line.strip()
        if not line:
            continue
        p = Parser(line)
        name = p.expect_ident("field name")
        p.expect_op(":")
        ty = p.expect_type()
        expr = None
        if p.is_op("="):
            p.next()
            expr = p.parse_expr()
        p.expect_eof()
        if any(f[0] == name for f in fields):
            raise BadDSL(f"duplicate field {name!r} in schema")
        fields.append((name, ty, expr))
    return fields


def parse_params_body(body):
    params = {}
    p = Parser(body)
    while p.peek().type != "eof":
        name = p.expect_ident("parameter name")
        ty = None
        default = None
        if p.is_op(":"):
            p.next()
            ty = p.expect_type()
        if p.is_op("="):
            p.next()
            default = p.parse_literal()
        if p.is_op(","):
            p.next()
        if name in params:
            raise BadDSL(f"duplicate parameter {name!r}")
        if ty is None:
            ty = default.type if default is not None else STR
        if default is not None:
            if ty == TS and default.type == STR:
                pass  # parsed later with the run's timestamp settings
            elif ty == FLOAT and default.type == INT:
                default = Lit(float(default.value), FLOAT)
            elif default.type != ty:
                raise TypeErr(f"default for parameter {name!r} is {default.type}, declared {ty}")
        params[name] = (ty, default)
    return params


def is_legal_override(old, new):
    return old == new or (old == INT and new == FLOAT)


def resolve_schemas(raw):
    resolved = {}

    def resolve(name, stack):
        if name in resolved:
            return resolved[name]
        if name not in raw:
            raise BadDSL(f"unknown schema {name!r}")
        if name in stack:
            raise BadDSL(f"circular schema inheritance involving {name!r}")
        base, fields = raw[name]
        out = list(resolve(base, stack + [name])) if base else []
        for fname, ty, expr in fields:
            idx = next((i for i, f in enumerate(out) if f[0] == fname), None)
            if expr is not None:
                env = TypeEnv({f[0]: f[1] for f in out}, {}, stage="schema")
                unknown = col_refs(expr) - set(env.cols)
                if unknown:
                    raise BadDSL(f"schema field {fname!r} references unknown or later "
                                 f"field(s): {', '.join(sorted(unknown))}")
                inferred = type_of(expr, env)
                if not (inferred == ty or (inferred == INT and ty == FLOAT)):
                    raise TypeErr(f"schema field {fname!r} declared {ty} but expression is {inferred}")
            if idx is not None:
                if not is_legal_override(out[idx][1], ty):
                    raise TypeErr(f"illegal override of field {fname!r}: {out[idx][1]} -> {ty}")
                out[idx] = (fname, ty, expr)
            else:
                out.append((fname, ty, expr))
        resolved[name] = out
        return out

    for n in raw:
        resolve(n, [])
    return resolved


def parse_dsl(text):
    clean = "\n".join(strip_comment(l) for l in text.splitlines())
    first = re.match(r"\s*([A-Za-z_]\w*)", clean)
    if not first or first.group(1) not in ("schema", "pipeline"):
        return parse_statements(split_statements(text), Program())

    schemas = {}
    pipe = None
    pos = 0
    n = len(clean)
    while True:
        while pos < n and clean[pos].isspace():
            pos += 1
        if pos >= n:
            break
        m = SCHEMA_HDR.match(clean, pos)
        if m:
            end = find_block_end(clean, m.end() - 1)
            if m.group(1) in schemas:
                raise BadDSL(f"duplicate schema {m.group(1)!r}")
            schemas[m.group(1)] = (m.group(2), parse_schema_body(clean[m.end():end]))
            pos = end + 1
            continue
        m = PIPE_HDR.match(clean, pos)
        if m:
            if pipe is not None:
                raise BadDSL("only one pipeline block is allowed")
            end = find_block_end(clean, m.end() - 1)
            pipe = (m.group(1), m.group(2), clean[m.end():end])
            pos = end + 1
            continue
        snippet = clean[pos:].split("\n", 1)[0]
        raise BadDSL(f"unexpected top-level content: {snippet!r}")
    if pipe is None:
        raise BadDSL("missing pipeline block")

    resolved = resolve_schemas(schemas)
    _, using, body = pipe
    if using not in resolved:
        raise BadDSL(f"unknown schema {using!r} in pipeline 'using'")
    prog = Program()
    prog.name = pipe[0]
    prog.schema_name = using
    prog.schema = resolved[using]
    prog.schemas = resolved
    pm = PARAMS_HDR.search(body)
    if pm:
        brace = body.index("{", pm.start())
        end = find_block_end(body, brace)
        prog.params = parse_params_body(body[brace + 1:end])
        body = body[:pm.start()] + "\n" + body[end + 1:]
        if PARAMS_HDR.search(body):
            raise BadDSL("multiple params blocks")
    if SOURCES_HDR.match(body):
        body = parse_multi_prefix(body, prog)
    return parse_statements(split_statements(body), prog)


# ---------------------------------------------------------------- DSL versioning

SUPPORTED_MAJOR = 1
SUPPORTED_MINOR = 5
VERSION_HDR_RE = re.compile(r"mtl_version\s+(\d+)\.(\d+)")


def extract_version(text):
    """Validate and strip the mandatory version header; return ((major, minor), text)."""
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        t = strip_comment(line).strip()
        if not t:
            continue
        m = VERSION_HDR_RE.fullmatch(t)
        if not m:
            if re.match(r"mtl_version\b", t):
                raise BadDSL(f"invalid version header {t!r} (expected 'mtl_version <MAJOR>.<MINOR>')")
            raise BadDSL("missing 'mtl_version <MAJOR>.<MINOR>' header (must be the first "
                         "non-comment line)")
        major, minor = int(m.group(1)), int(m.group(2))
        if major != SUPPORTED_MAJOR:
            raise ArtifactErr(f"unsupported DSL major version {major}.{minor} (this runtime "
                              f"supports {SUPPORTED_MAJOR}.x)")
        lines[idx] = ""
        return (major, minor), "\n".join(lines)
    raise BadDSL("missing 'mtl_version <MAJOR>.<MINOR>' header")


def iter_exprs(e):
    yield e
    if isinstance(e, Unary):
        yield from iter_exprs(e.operand)
    elif isinstance(e, Binary):
        yield from iter_exprs(e.left)
        yield from iter_exprs(e.right)
    elif isinstance(e, Call):
        for a in e.args:
            yield from iter_exprs(a)
    elif isinstance(e, Cast):
        yield from iter_exprs(e.expr)


def program_exprs(prog):
    for st in prog.pipeline:
        yield st[1]
    for c in prog.calcs:
        yield c[1]
    for sch in prog.schemas.values():
        for _, _, e in sch:
            if e is not None:
                yield e
    for ops in prog.withs.values():
        for op in ops:
            yield op[2] if op[0] == "calc" else op[1]
    for j in prog.joins:
        yield j["on"]
        for e, _ in j["project"]:
            yield e


def check_feature_gates(prog, version):
    """Reject constructs that require a newer minor version than declared."""
    needed = []
    if prog.schema is not None:
        needed.append(((1, 2), "schema/pipeline blocks"))
    if prog.params:
        needed.append(((1, 2), "params blocks"))
    if prog.calcs:
        needed.append(((1, 2), "calc statements"))
    for root in program_exprs(prog):
        for e in iter_exprs(root):
            if isinstance(e, Param):
                needed.append(((1, 2), "param()"))
            elif isinstance(e, Call) and e.name in WINDOW_FUNCS:
                needed.append(((1, 2), f"{e.name}()"))
    if any(fn == "count" and col is not None for fn, col, _ in prog.aggregate or []):
        needed.append(((1, 3), "count(<column>)"))
    if prog.sources is not None or prog.joins or prog.withs:
        needed.append(((1, 4), "sources/with/join"))
    for req, what in needed:
        if version < req:
            raise BadDSL(f"{what} requires mtl_version {req[0]}.{req[1]} or later "
                         f"(declared {version[0]}.{version[1]})")


def parse_versioned_dsl(text):
    version, body = extract_version(text)
    prog = parse_dsl(body)
    check_feature_gates(prog, version)
    prog.version = version
    return prog


def expr_text(e):
    if isinstance(e, Col):
        return e.name
    if isinstance(e, Lit):
        if e.type == STR:
            return "'" + str(e.value) + "'"
        if e.type == BOOL:
            return "true" if e.value else "false"
        return str(e.value)
    if isinstance(e, Param):
        return f'param("{e.name}")'
    if isinstance(e, Unary):
        return f"{e.op}{_sub_text(e.operand)}"
    if isinstance(e, Binary):
        op = f" {e.op} " if e.op == "in" else e.op
        return f"{_sub_text(e.left)}{op}{_sub_text(e.right)}"
    if isinstance(e, Call):
        return f"{e.name}(" + ",".join(expr_text(a) for a in e.args) + ")"
    if isinstance(e, Cast):
        return f"cast({expr_text(e.expr)} as {e.type})"
    return repr(e)


def _sub_text(e):
    t = expr_text(e)
    return f"({t})" if isinstance(e, Binary) else t


# ---------------------------------------------------------------- multi-source DSL

SOURCES_HDR = re.compile(r"\s*sources\s*\{")
WITH_HDR = re.compile(r"with\s+([A-Za-z_]\w*)\s*\{")
JOIN_HDR = re.compile(r"join\s+([A-Za-z_]\w*)\s+with\s+([A-Za-z_]\w*)\s+on\s*\(")
JOIN_TYPES = ("inner", "left", "right", "full")
WITHIN_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
INLINE_KW_RE = re.compile(r"\b(calc|filter|apply|group_by|window|aggregate)\b")


def find_paren_end(text, start):
    """text[start] == '('; return index of the matching ')'."""
    depth = 0
    quote = None
    for idx in range(start, len(text)):
        ch = text[idx]
        if quote:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return idx
    raise BadDSL("unterminated parenthesis in join condition")


def split_inline(stmt):
    """Split a line holding several statements (e.g. inside a one-line with block)."""
    parts, start = [], 0
    for m in INLINE_KW_RE.finditer(stmt):
        if m.start() == 0:
            continue
        depth, in_str = paren_depth(stmt[:m.start()])
        if depth == 0 and not in_str:
            parts.append(stmt[start:m.start()].strip())
            start = m.start()
    parts.append(stmt[start:].strip())
    return [p for p in parts if p]


def parse_with_body(text):
    ops = []
    for stmt in split_statements(text):
        for part in split_inline(stmt):
            m = re.match(r"([A-Za-z_]\w*)", part)
            kw = m.group(1) if m else None
            if kw not in ("calc", "filter"):
                raise BadDSL(f"only pre-stage calc and filter statements are allowed in "
                             f"'with' blocks, got {part!r}")
            tmp = Program()
            parse_statement(part, tmp)
            if kw == "calc":
                name, e, ty, stage = tmp.calcs[0]
                if stage != "pre":
                    raise TypeErr(f"calc {name!r} in a 'with' block must be @stage(pre)")
                ops.append(("calc", name, e, ty))
            else:
                ops.append(("filter", tmp.pipeline[0][1]))
    return ops


def parse_project_body(text):
    p = Parser(text, qualified=True)
    entries = []
    while p.peek().type != "eof":
        e = p.parse_expr()
        if not p.is_ident("as"):
            raise BadDSL("project entries must have the form '<expr> as <name>'")
        p.next()
        name = p.expect_colname()
        entries.append((e, name))
        if p.is_op(","):
            p.next()
        elif p.peek().type != "eof":
            raise BadDSL(f"expected ',' between project entries, found {p._desc(p.peek())}")
    if not entries:
        raise BadDSL("project {} must declare at least one column")
    names = [n for _, n in entries]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        raise BadDSL(f"duplicate column name(s) in project: {', '.join(dup)}")
    return entries


def parse_multi_prefix(body, prog):
    """Parse sources {...}, with blocks and joins; return the remaining body text."""
    m = SOURCES_HDR.match(body)
    end = find_block_end(body, m.end() - 1)
    p = Parser(body[m.end():end])
    bindings = []
    while p.peek().type != "eof":
        name = p.expect_ident("source name")
        if not p.is_ident("as"):
            raise BadDSL(f"expected 'as <alias>' after source {name!r}")
        p.next()
        alias = p.expect_ident("source alias")
        bindings.append((name, alias))
        if p.is_op(","):
            p.next()
        elif p.peek().type != "eof":
            raise BadDSL(f"expected ',' between source bindings, found {p._desc(p.peek())}")
    if not bindings:
        raise BadDSL("sources {} must bind at least one source")
    aliases = [a for _, a in bindings]
    if len(set(aliases)) != len(aliases):
        raise BadDSL("duplicate source alias in sources {}")
    if "_" in aliases:
        raise BadDSL("'_' is reserved and cannot be used as a source alias")
    prog.sources = bindings
    names_seen = set(aliases)
    pos = end + 1
    n = len(body)
    while True:
        while pos < n and body[pos].isspace():
            pos += 1
        if pos >= n:
            break
        wm = WITH_HDR.match(body, pos)
        if wm:
            alias = wm.group(1)
            if alias not in aliases:
                raise BadDSL(f"'with' block references unknown source alias {alias!r}")
            if alias in prog.withs:
                raise BadDSL(f"multiple 'with' blocks for alias {alias!r}")
            bend = find_block_end(body, wm.end() - 1)
            prog.withs[alias] = parse_with_body(body[wm.end():bend])
            pos = bend + 1
            continue
        if re.match(r"join\b", body[pos:pos + 5]):
            jm = JOIN_HDR.match(body, pos)
            if not jm:
                raise BadDSL("malformed join: expected 'join <A> with <B> on (<expr>)'")
            pend = find_paren_end(body, jm.end() - 1)
            ep = Parser(body[jm.end():pend], qualified=True)
            on = ep.parse_expr()
            ep.expect_eof()
            pos = pend + 1
            within = None
            within_text = None
            wt = re.compile(r"\s*within\b\s*(\d+)\s*([A-Za-z]+)\b").match(body, pos)
            if wt:
                unit = wt.group(2)
                if unit not in WITHIN_UNITS:
                    raise BadDSL(f"invalid duration unit {unit!r} in within")
                within = int(wt.group(1)) * WITHIN_UNITS[unit]
                within_text = f"{int(wt.group(1))}{unit}"
                pos = wt.end()
            elif re.compile(r"\s*within\b").match(body, pos):
                raise BadDSL("malformed within clause: expected a duration literal")
            tt = re.compile(r"\s*type\s+([A-Za-z_]\w*)\b").match(body, pos)
            if not tt:
                raise BadDSL("join requires 'type <inner|left|right|full>'")
            jtype = tt.group(1)
            if jtype not in JOIN_TYPES:
                raise BadDSL(f"invalid join type {jtype!r} (allowed: inner, left, right, full)")
            pos = tt.end()
            pm = re.compile(r"\s*project\s*\{").match(body, pos)
            if not pm:
                raise BadDSL("join requires a project { ... } clause")
            bend = find_block_end(body, pm.end() - 1)
            project = parse_project_body(body[pm.end():bend])
            pos = bend + 1
            jalias = None
            am = re.compile(r"\s*as\s+([A-Za-z_]\w*)\b").match(body, pos)
            if am:
                jalias = am.group(1)
                if jalias in names_seen or jalias == "_":
                    raise BadDSL(f"join alias {jalias!r} is already in use")
                names_seen.add(jalias)
                pos = am.end()
            left, right = jm.group(1), jm.group(2)
            if left == right:
                raise BadDSL(f"cannot join {left!r} with itself")
            prog.joins.append({"left": left, "right": right, "on": on, "within": within,
                               "type": jtype, "project": project, "alias": jalias,
                               "within_text": within_text})
            continue
        break
    if not prog.joins:
        raise BadDSL("multi-source pipelines must combine sources with at least one join")
    return body[pos:]


# ---------------------------------------------------------------- type checking

class TypeEnv:
    """Typing environment: column types, parameter types and evaluation stage.

    stage is one of 'schema', 'pre', 'row' (filter/apply) or 'post'.
    """

    def __init__(self, cols, params, stage="row"):
        self.cols, self.params, self.stage = cols, params, stage

    def __contains__(self, name):
        return name in self.cols

    def __getitem__(self, name):
        return self.cols[name]


def as_env(schema):
    return schema if isinstance(schema, TypeEnv) else TypeEnv(schema, {})


def type_of(e, schema):
    env = as_env(schema)
    if isinstance(e, Lit):
        return e.type
    if isinstance(e, Col):
        if e.name not in env.cols:
            raise TypeErr(f"unknown column {e.name!r}")
        return env.cols[e.name]
    if isinstance(e, Param):
        if e.name not in env.params:
            raise BadDSL(f"unknown parameter {e.name!r}")
        return env.params[e.name]
    if isinstance(e, Cast):
        src = type_of(e.expr, env)
        ok = {
            STR: {STR, INT, FLOAT, BOOL, TS},
            INT: {INT, FLOAT, STR, BOOL},
            FLOAT: {INT, FLOAT, STR},
            BOOL: {BOOL, STR, INT},
            TS: {TS, STR},
        }
        if src not in ok[e.type]:
            raise TypeErr(f"cannot cast {src} to {e.type}")
        return e.type
    if isinstance(e, Unary):
        t = type_of(e.operand, env)
        if e.op == "!":
            if t != BOOL:
                raise TypeErr(f"'!' requires boolean operand, got {t}")
            return BOOL
        if t not in NUMERIC:
            raise TypeErr(f"unary '-' requires numeric operand, got {t}")
        return t
    if isinstance(e, Binary):
        if e.op == "in":
            if not (isinstance(e.left, Lit) and e.left.type == STR):
                raise TypeErr("'in' requires a string literal on the left")
            if isinstance(e.right, Lit):
                raise TypeErr("'in' requires a string column on the right")
            rt = type_of(e.right, env)
            if rt != STR:
                raise TypeErr(f"'in' requires a string column on the right, got {rt}")
            return BOOL
        lt = type_of(e.left, env)
        rt = type_of(e.right, env)
        if e.op in ("&", "|"):
            if lt != BOOL or rt != BOOL:
                raise TypeErr(f"{e.op!r} requires boolean operands, got {lt} and {rt}")
            return BOOL
        if e.op in CMP_OPS:
            if kind_of(lt) != kind_of(rt):
                raise TypeErr(f"cannot compare {lt} with {rt}")
            if lt == BOOL and e.op not in ("==", "!="):
                raise TypeErr("booleans only support == and !=")
            return BOOL
        # arithmetic
        if lt not in NUMERIC or rt not in NUMERIC:
            raise TypeErr(f"arithmetic {e.op!r} requires numeric operands, got {lt} and {rt}")
        if e.op == "/":
            return FLOAT
        return INT if (lt == INT and rt == INT) else FLOAT
    if isinstance(e, Call):
        if e.name in WINDOW_FUNCS:
            if env.stage != "post":
                raise BadDSL(f"{e.name}() is only allowed in @stage(post_agg) calcs")
            if len(e.args) != 2:
                raise BadDSL(f"{e.name}() takes exactly two arguments")
            k = e.args[1]
            if isinstance(k, Lit):
                if k.type != INT or k.value <= 0:
                    raise BadDSL(f"{e.name}() offset must be a positive integer literal")
            elif isinstance(k, Param):
                if type_of(k, env) != INT:
                    raise TypeErr(f"{e.name}() offset parameter must be int")
            else:
                raise BadDSL(f"{e.name}() offset must be an integer literal or int param")
            return type_of(e.args[0], env)
        args = [type_of(a, env) for a in e.args]
        if e.name == "len":
            if len(args) != 1:
                raise TypeErr("len() takes exactly one argument")
            if args[0] != STR:
                raise TypeErr(f"len() requires a string argument, got {args[0]}")
            return INT
        if e.name in ("day", "month", "year"):
            if len(args) != 1:
                raise TypeErr(f"{e.name}() takes exactly one argument")
            if args[0] != TS:
                raise TypeErr(f"{e.name}() requires a timestamp argument, got {args[0]}")
            return INT
        if e.name == "round":
            if len(args) not in (1, 2):
                raise TypeErr("round() takes one or two arguments")
            if args[0] not in NUMERIC:
                raise TypeErr(f"round() requires a numeric argument, got {args[0]}")
            if len(args) == 2 and args[1] != INT:
                raise TypeErr(f"round() digits must be an integer, got {args[1]}")
            return FLOAT
        if e.name in STR_FUNCS:
            if len(args) != 2:
                raise TypeErr(f"{e.name}() takes exactly two arguments")
            if args[0] != STR or args[1] != STR:
                raise TypeErr(f"{e.name}() requires string arguments, got {args[0]} and {args[1]}")
            return BOOL
        if e.name == "coalesce":
            if len(args) != 2:
                raise TypeErr("coalesce() takes exactly two arguments")
            a, b = args
            if a == b:
                return a
            if a in NUMERIC and b in NUMERIC:
                return FLOAT
            raise TypeErr(f"coalesce() arguments must have the same type, got {a} and {b}")
    raise TypeErr("invalid expression")


# ---------------------------------------------------------------- evaluation

def round_half_away(x, digits):
    if not math.isfinite(x):
        raise RuntimeErr("cannot round non-finite number")
    d = Decimal(repr(float(x)))
    q = Decimal(1).scaleb(-digits)
    try:
        r = d.quantize(q, rounding=ROUND_HALF_UP)
    except Exception:
        r = d
    return float(r)


class EvalCtx:
    def __init__(self, params=None, rows=None, idx=0, ts_parse=None):
        self.params = params or {}
        self.rows, self.idx, self.ts_parse = rows, idx, ts_parse


EMPTY_CTX = EvalCtx()


def do_cast(v, ty, ctx):
    if v is None:
        return None
    try:
        if ty == STR:
            if isinstance(v, bool):
                return "true" if v else "false"
            if isinstance(v, datetime):
                return fmt_ts(v)
            return str(v)
        if ty == INT:
            if isinstance(v, str):
                s = v.strip()
                if INT_RE.fullmatch(s):
                    return int(s)
                f = parse_float(s)
                if f is None:
                    raise ValueError(v)
                return int(f)
            return int(v)
        if ty == FLOAT:
            if isinstance(v, str):
                f = parse_float(v.strip())
                if f is None:
                    raise ValueError(v)
                return f
            return float(v)
        if ty == BOOL:
            if isinstance(v, str):
                s = v.strip().lower()
                if s in ("true", "false"):
                    return s == "true"
                raise ValueError(v)
            return bool(v)
        if ty == TS:
            if isinstance(v, datetime):
                return v
            parse = ctx.ts_parse or make_ts_parser(timezone.utc, None)
            return parse(v)
    except (ValueError, OverflowError, BadIO):
        raise RuntimeErr(f"cannot cast {v!r} to {ty}")
    raise RuntimeErr(f"invalid cast to {ty}")


def evaluate(e, row, ctx=EMPTY_CTX):
    if isinstance(e, Lit):
        return e.value
    if isinstance(e, Col):
        return row[e.name]
    if isinstance(e, Param):
        return ctx.params[e.name]
    if isinstance(e, Cast):
        return do_cast(evaluate(e.expr, row, ctx), e.type, ctx)
    if isinstance(e, Unary):
        v = evaluate(e.operand, row, ctx)
        if v is None:
            return None
        return (not v) if e.op == "!" else -v
    if isinstance(e, Binary):
        op = e.op
        if op in ("&", "|"):
            lv = evaluate(e.left, row, ctx)
            short = op == "|"  # value that decides the result on its own
            if lv is not None and bool(lv) == short:
                return short
            rv = evaluate(e.right, row, ctx)
            if rv is not None and bool(rv) == short:
                return short
            if lv is None or rv is None:
                return None
            return not short
        lv = evaluate(e.left, row, ctx)
        rv = evaluate(e.right, row, ctx)
        if lv is None or rv is None:
            return None
        if op == "in":
            return lv in rv
        if op == "==":
            return lv == rv
        if op == "!=":
            return lv != rv
        if op == "<":
            return lv < rv
        if op == "<=":
            return lv <= rv
        if op == ">":
            return lv > rv
        if op == ">=":
            return lv >= rv
        if op == "+":
            r = lv + rv
        elif op == "-":
            r = lv - rv
        elif op == "*":
            r = lv * rv
        elif op == "/":
            if rv == 0:
                raise RuntimeErr("division by zero")
            r = lv / rv
        else:
            raise RuntimeErr(f"unknown operator {op}")
        if isinstance(r, float) and not math.isfinite(r):
            raise RuntimeErr("non-finite result in expression")
        return r
    if isinstance(e, Call):
        if e.name in WINDOW_FUNCS:
            k = evaluate(e.args[1], row, ctx)
            if not isinstance(k, int) or isinstance(k, bool) or k <= 0:
                raise RuntimeErr(f"{e.name}() offset must be a positive integer, got {k!r}")
            rows = ctx.rows or []
            j = ctx.idx - k if e.name == "lag" else ctx.idx + k
            if 0 <= j < len(rows):
                sub = EvalCtx(ctx.params, rows, j, ctx.ts_parse)
                return evaluate(e.args[0], rows[j], sub)
            return None
        if e.name == "coalesce":
            a = evaluate(e.args[0], row, ctx)
            if a is None or (isinstance(a, float) and not math.isfinite(a)):
                return evaluate(e.args[1], row, ctx)
            return a
        args = [evaluate(a, row, ctx) for a in e.args]
        if any(a is None for a in args):
            return None
        if e.name == "len":
            return len(args[0])
        if e.name == "day":
            return args[0].day
        if e.name == "month":
            return args[0].month
        if e.name == "year":
            return args[0].year
        if e.name == "round":
            digits = args[1] if len(args) > 1 else 0
            return round_half_away(args[0], digits)
        if e.name == "starts_with":
            return args[0].startswith(args[1])
        if e.name == "ends_with":
            return args[0].endswith(args[1])
        if e.name == "contains":
            return args[1] in args[0]
    raise RuntimeErr("invalid expression")


# ---------------------------------------------------------------- CSV loading

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
INT_RE = re.compile(r"[+-]?\d+")
REQUIRED_COLUMNS = ["timestamp", "location", "item", "price", "quantity", "unit", "category"]


def parse_float(s):
    try:
        v = float(s)
    except ValueError:
        return None
    if not math.isfinite(v):
        return None
    return v


def make_ts_parser(tz, fmt):
    def parse(s):
        s = s.strip()
        try:
            if fmt:
                dt = datetime.strptime(s, fmt)
            else:
                iso = s[:-1] + "+00:00" if s[-1:] in ("Z", "z") else s
                dt = datetime.fromisoformat(iso)
        except ValueError:
            raise BadIO(f"invalid timestamp {s!r}")
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(timezone.utc)
    return parse


# ---------------------------------------------------------------- input discovery

DEFAULT_NULLS = ("null", "NULL", "NaN")
EXT_FORMATS = [(".csv.gz", "csv", True), (".tsv.gz", "tsv", True), (".csv", "csv", False),
               (".tsv", "tsv", False), (".parquet", "parquet", False)]
GLOB_CHARS = set("*?[")


def detect_format(path):
    low = os.path.basename(path).lower()
    for ext, fmt, gz in EXT_FORMATS:
        if low.endswith(ext):
            return fmt, gz
    return None


def classify_file(path, forced, explicit):
    det = detect_format(path)
    if det is not None:
        return det
    if forced in ("csv", "tsv", "parquet"):
        gz = forced != "parquet" and os.path.basename(path).lower().endswith(".gz")
        return forced, gz
    if explicit:
        raise BadIO(f"cannot detect format of {path!r} (use --format)")
    return None


def expand_inputs(inputs, recursive, forced, allow_empty=False):
    found = {}

    def add(path, explicit):
        info = classify_file(path, forced, explicit)
        if info is None:
            return
        key = os.path.realpath(path)
        if key not in found:
            found[key] = (os.path.abspath(path), info[0], info[1])

    def add_dir(d):
        if recursive:
            for root, dirs, files in os.walk(d):
                dirs[:] = sorted(x for x in dirs if not x.startswith("."))
                for name in sorted(files):
                    if not name.startswith("."):
                        add(os.path.join(root, name), False)
        else:
            for name in sorted(os.listdir(d)):
                p = os.path.join(d, name)
                if not name.startswith(".") and os.path.isfile(p):
                    add(p, False)

    for spec in inputs:
        if os.path.isdir(spec):
            try:
                add_dir(spec)
            except OSError as ex:
                raise BadIO(f"cannot list directory {spec!r}: {ex}")
        elif os.path.isfile(spec):
            add(spec, True)
        elif GLOB_CHARS & set(spec):
            matches = sorted(glob.glob(spec, recursive=recursive))
            if not matches and not allow_empty:
                raise BadIO(f"input pattern {spec!r} matched no files")
            for m in matches:
                if os.path.isdir(m):
                    add_dir(m)
                elif os.path.isfile(m):
                    add(m, True)
        else:
            raise BadIO(f"input path {spec!r} does not exist")
    if not found and not allow_empty:
        raise BadIO("no input files found")
    return sorted(found.values())


# ---------------------------------------------------------------- reading sources

class PQ:
    """A typed value read from Parquet: kind is a DSL type or ('ts', unit, tz) or 'other'."""
    __slots__ = ("kind", "value")

    def __init__(self, kind, value):
        self.kind, self.value = kind, value


class SourceRecord:
    __slots__ = ("file", "line", "row", "cells", "columns")

    def __init__(self, file, line, row, cells, columns):
        self.file, self.line, self.row, self.cells, self.columns = file, line, row, cells, columns


class BadRecord(Exception):
    def __init__(self, code, message, column=None, value=None, expected=None):
        super().__init__(message)
        self.code, self.message = code, message
        self.column, self.value, self.expected = column, value, expected


STRICT_EXC = {
    "PARSE_TYPE_MISMATCH": BadIO,
    "TIMESTAMP_PARSE_ERROR": BadIO,
    "MISSING_REQUIRED_FIELD": TypeErr,
    "TYPE_ERROR": TypeErr,
    "PARQUET_TYPE_MISMATCH": TypeErr,
    "RUNTIME_ERROR": RuntimeErr,
}


class BadLog:
    def __init__(self, strict):
        self.strict = strict
        self.records = []

    def report(self, src, err):
        where = src.file + (f" line {src.line}" if src.line is not None else f" row {src.row}")
        if self.strict:
            raise STRICT_EXC[err.code](f"{where}: {err.message}")
        ctx = {"column": err.column, "expected_type": err.expected,
               "value": err.value if isinstance(err.value, (str, int, float, bool, list))
               or err.value is None
               else repr(err.value),
               "record_index": src.row}
        self.records.append({"file": src.file, "line": src.line, "row": src.row,
                             "error_type": err.code, "message": err.message, "context": ctx})

    def write(self, path):
        if not path or not self.records:
            return
        recs = sorted(self.records, key=lambda r: (r["file"], r["line"] or 0, r["row"] or 0))
        try:
            with open(path, "w", encoding="utf-8") as f:
                for r in recs:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
        except OSError as ex:
            raise BadIO(f"cannot write bad records {path!r}: {ex}")


READ_STATS = {}  # path -> (format, data rows read)


def max_timestamp(rows):
    best = None
    for _, row in rows:
        if isinstance(row, dict):
            ts = row.get("timestamp")
            if isinstance(ts, datetime) and (best is None or ts > best):
                best = ts
    return best


def read_textual(path, fmt, gz, log):
    try:
        with open(path, "rb") as f:
            data = f.read()
        if gz:
            data = gzip.decompress(data)
        text = data.decode("utf-8-sig")
    except (OSError, EOFError, UnicodeDecodeError, gzip.BadGzipFile, zlib.error) as ex:
        raise BadIO(f"cannot read input {path!r}: {ex}")
    reader = csv.reader(io.StringIO(text, newline=""), delimiter="\t" if fmt == "tsv" else ",",
                        quotechar='"', doublequote=True)
    try:
        header = next(reader)
    except StopIteration:
        raise BadIO(f"input {path!r} is empty (header row required)")
    except csv.Error as ex:
        raise BadIO(f"malformed {fmt.upper()} {path!r}: {ex}")
    header = [h.strip() for h in header]
    if len(set(header)) != len(header):
        raise BadIO(f"duplicate column names in header of {path!r}")
    columns = frozenset(header)
    out = []
    prev = reader.line_num
    n = 0
    try:
        for rec in reader:
            line = prev + 1
            prev = reader.line_num
            if not rec or all(not f.strip() for f in rec):
                continue
            n += 1
            src = SourceRecord(path, line, n, None, columns)
            if len(rec) != len(header):
                code = "MISSING_REQUIRED_FIELD" if len(rec) < len(header) else "PARSE_TYPE_MISMATCH"
                src.cells = BadRecord(code, f"expected {len(header)} fields, got {len(rec)}",
                                      value=rec)
            else:
                src.cells = dict(zip(header, rec))
            out.append(src)
    except csv.Error as ex:
        raise BadIO(f"malformed {fmt.upper()} {path!r}: {ex}")
    READ_STATS[path] = (fmt, n)
    return columns, out


def read_parquet(path):
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        raise BadIO("reading Parquet requires the 'pyarrow' package")
    try:
        table = pq.read_table(path)
    except Exception as ex:  # noqa: BLE001
        raise BadIO(f"cannot read Parquet {path!r}: {ex}")
    names = table.column_names
    if len(set(names)) != len(names):
        raise BadIO(f"duplicate column names in Parquet {path!r}")
    cols = {}
    try:
        for i, name in enumerate(names):
            col = table.column(i)
            t = col.type
            if pa.types.is_dictionary(t):
                col = col.cast(t.value_type)
                t = t.value_type
            if pa.types.is_timestamp(t):
                kind = ("ts", t.unit, t.tz)
                vals = col.cast(pa.int64()).to_pylist()
            else:
                if pa.types.is_boolean(t):
                    kind = BOOL
                elif pa.types.is_integer(t):
                    kind = INT
                elif pa.types.is_floating(t):
                    kind = FLOAT
                elif pa.types.is_string(t) or pa.types.is_large_string(t):
                    kind = STR
                elif pa.types.is_binary(t) or pa.types.is_large_binary(t):
                    kind = "binary"
                else:
                    kind = "other:" + str(t)
                vals = col.to_pylist()
            cols[name] = (kind, vals)
    except Exception as ex:  # noqa: BLE001
        raise BadIO(f"cannot decode Parquet {path!r}: {ex}")
    columns = frozenset(names)
    out = []
    for r in range(table.num_rows):
        cells = {name: PQ(kind, vals[r]) for name, (kind, vals) in cols.items()}
        out.append(SourceRecord(path, None, r + 1, cells, columns))
    READ_STATS[path] = ("parquet", table.num_rows)
    return columns, out, {name: kind for name, (kind, _) in cols.items()}


TS_UNIT_US = {"s": (1_000_000, 1), "ms": (1000, 1), "us": (1, 1), "ns": (1, 1000)}


class Converter:
    def __init__(self, nulls, ts_parse, tz):
        self.nulls, self.ts_parse, self.tz = nulls, ts_parse, tz

    def is_null_text(self, s):
        st = s.strip()
        return st == "" or s in self.nulls or st in self.nulls

    def text(self, s, ty, name, code=None):
        if self.is_null_text(s):
            return None
        st = s.strip()
        if ty == STR:
            return s
        if ty == TS:
            try:
                return self.ts_parse(s)
            except BadIO:
                raise BadRecord(code or "TIMESTAMP_PARSE_ERROR",
                                f"invalid timestamp {s!r} in column {name!r}", name, s, ty)
        if ty == FLOAT:
            f = parse_float(st)
            if f is not None:
                return f
        elif ty == INT:
            if INT_RE.fullmatch(st):
                return int(st)
        elif ty == BOOL:
            if st.lower() in ("true", "false"):
                return st.lower() == "true"
        raise BadRecord(code or "PARSE_TYPE_MISMATCH",
                        f"invalid {ty} value {s!r} in column {name!r}", name, s, ty)

    def typed(self, cell, ty, name):
        kind, v = cell.kind, cell.value
        if v is None:
            return None
        if kind == "binary":
            try:
                v = v.decode("utf-8")
            except UnicodeDecodeError:
                raise BadRecord("PARQUET_TYPE_MISMATCH", f"column {name!r} holds non-UTF-8 bytes",
                                name, repr(v), ty)
            kind = STR
        if kind == FLOAT and isinstance(v, float) and not math.isfinite(v):
            if math.isnan(v):
                return None
            raise BadRecord("PARQUET_TYPE_MISMATCH", f"non-finite float in column {name!r}",
                            name, repr(v), ty)
        if kind == STR:
            return self.text(v, ty, name, None if ty == STR else "PARQUET_TYPE_MISMATCH")
        if ty == kind or (ty == FLOAT and kind == INT):
            return float(v) if ty == FLOAT else v
        if ty == TS and isinstance(kind, tuple):
            _, unit, tzname = kind
            mul, div = TS_UNIT_US[unit]
            us = (v * mul) // div
            if tzname:
                return EPOCH + timedelta(microseconds=us)
            naive = datetime(1970, 1, 1) + timedelta(microseconds=us)
            return naive.replace(tzinfo=self.tz).astimezone(timezone.utc)
        kname = "timestamp" if isinstance(kind, tuple) else kind
        raise BadRecord("PARQUET_TYPE_MISMATCH",
                        f"Parquet column {name!r} of type {kname} cannot be read as {ty}",
                        name, v if isinstance(v, (int, float, bool, str)) else repr(v), ty)

    def convert(self, cell, ty, name):
        if isinstance(cell, PQ):
            return self.typed(cell, ty, name)
        return self.text(cell, ty, name)


def infer_text_type(values):
    if values and all(INT_RE.fullmatch(v) for v in values):
        return INT
    if values and all(parse_float(v) is not None for v in values):
        return FLOAT
    return STR


def load_sources(files, conv, declared, strict, log):
    """Read all files and produce typed rows (each row paired with its source)."""
    per_file = []
    pq_kinds = {}
    for path, fmt, gz in files:
        if fmt == "parquet":
            columns, recs, kinds = read_parquet(path)
            for k, v in kinds.items():
                pq_kinds.setdefault(k, v)
        else:
            columns, recs = read_textual(path, fmt, gz, log)
        per_file.append((path, columns, recs))

    if declared is not None:
        schema = dict(declared)
    else:
        schema = {"timestamp": TS, "price": FLOAT, "quantity": FLOAT,
                  "location": STR, "item": STR, "unit": STR, "category": STR}
        extra = sorted(set().union(*(c for _, c, _ in per_file)) - set(schema))
        for name in extra:
            texts = [r.cells[name].strip() for _, cols, recs in per_file if name in cols
                     for r in recs if not isinstance(r.cells[name], PQ)
                     and not conv.is_null_text(r.cells[name])]
            if texts or name not in pq_kinds:
                schema[name] = infer_text_type(texts)
            else:
                k = pq_kinds[name]
                schema[name] = TS if isinstance(k, tuple) else (k if k in (INT, FLOAT, BOOL) else STR)

    rows = []
    for path, columns, recs in per_file:
        missing = [c for c in schema if c not in columns]
        if missing and strict:
            raise TypeErr(f"input {path!r} is missing schema field(s): {', '.join(missing)}")
        for src in recs:
            row = {}
            try:
                if isinstance(src.cells, BadRecord):
                    raise src.cells
                for name, ty in schema.items():
                    row[name] = None if name in missing else conv.convert(src.cells[name], ty, name)
            except BadRecord as br:
                row = br  # reported by the caller, in input order
            rows.append((src, row))
    return schema, rows


# ---------------------------------------------------------------- aggregation

def check_finite(v):
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("aggregate produced a non-finite number")
    return v


def compute_agg(fn, values, n_rows, counts_rows=False):
    if fn == "count":
        return n_rows if counts_rows else sum(1 for v in values if v is not None)
    values = [v for v in values if v is not None]
    if not values:
        return None
    n = len(values)
    try:
        return _agg(fn, values, n)
    except OverflowError:
        raise RuntimeErr("aggregate produced a non-finite number")


def exact_sum(values):
    """Order-independent sum: exact for ints, correctly rounded for floats."""
    if all(isinstance(v, int) for v in values):
        return sum(values)
    return math.fsum(values)


def _agg(fn, values, n):
    if fn == "sum":
        return check_finite(exact_sum(values))
    if fn == "min":
        return min(values)
    if fn == "max":
        return max(values)
    if fn == "average":
        s = check_finite(float(exact_sum(values)))
        return check_finite(s / n)
    if fn == "median":
        sv = sorted(values)
        mid = n // 2
        if n % 2:
            return sv[mid]
        return check_finite((sv[mid - 1] + sv[mid]) / 2)
    if fn in ("var", "std"):
        mean = check_finite(float(exact_sum(values)) / n)
        var = check_finite(math.fsum((v - mean) ** 2 for v in values) / n)
        return var if fn == "var" else check_finite(math.sqrt(var))
    raise RuntimeErr(f"unknown aggregate {fn}")


def agg_type(fn, col_type):
    if fn == "count":
        return INT
    if fn in ("sum", "min", "max"):
        return col_type
    return FLOAT


def fmt_ts(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_json_value(v):
    if isinstance(v, datetime):
        return fmt_ts(v)
    return v


def check_declared(name, declared, inferred):
    if not (inferred == declared or (inferred == INT and declared == FLOAT)):
        raise TypeErr(f"calc {name!r} declared {declared} but expression is {inferred}")


def coerce_declared(v, declared):
    if declared == FLOAT and isinstance(v, int) and not isinstance(v, bool):
        return float(v)
    return v


def parse_param_value(name, ty, s, ts_parse):
    if ty == STR:
        return s
    if ty == INT:
        if INT_RE.fullmatch(s.strip()):
            return int(s.strip())
    elif ty == FLOAT:
        f = parse_float(s.strip())
        if f is not None:
            return f
    elif ty == BOOL:
        if s.strip().lower() in ("true", "false"):
            return s.strip().lower() == "true"
    elif ty == TS:
        try:
            return ts_parse(s)
        except BadIO:
            pass
    raise TypeErr(f"parameter {name!r}: cannot parse {s!r} as {ty}")


def resolve_params(prog, cli_params, ts_parse):
    values = {}
    types = {}
    for name, (ty, default) in prog.params.items():
        types[name] = ty
        if name in cli_params:
            values[name] = parse_param_value(name, ty, cli_params[name], ts_parse)
        elif default is not None:
            if ty == TS and default.type == STR:
                values[name] = parse_param_value(name, ty, default.value, ts_parse)
            else:
                values[name] = default.value
        else:
            raise BadDSL(f"parameter {name!r} has no default and was not provided via --param")
    return types, values


def sort_key(key):
    return tuple((v is None, 0 if v is None else v) for v in key)


def run(prog, files, tz, fmt, cli_params=None, strict=False, nulls=DEFAULT_NULLS,
        bad_out=None, info=None):
    info = {} if info is None else info
    ts_parse = make_ts_parser(tz, fmt)
    param_types, param_values = resolve_params(prog, cli_params or {}, ts_parse)
    ctx = EvalCtx(param_values, ts_parse=ts_parse)

    declared = None
    schema_calcs = []
    if prog.schema is not None:
        declared = {n: t for n, t, e in prog.schema if e is None}
        schema_calcs = [(n, t, e) for n, t, e in prog.schema if e is not None]
    log = BadLog(strict)
    conv = Converter(frozenset(nulls), ts_parse, tz)
    info.update(log=log, params=param_values, sources=[("default", files)])
    schema, sourced = load_sources(files, conv, declared, strict, log)
    info["watermarks"] = {"default": max_timestamp(sourced)}
    for n, t, e in schema_calcs:
        schema[n] = t
    return run_core(prog, schema, schema_calcs, sourced, ctx, param_types, param_values,
                    ts_parse, log, bad_out)


def run_core(prog, schema, schema_calcs, sourced, ctx, param_types, param_values, ts_parse,
             log, bad_out, null_ts_bad=False):
    group_by, window, aggs = prog.group_by, prog.window, prog.aggregate
    pre_calcs = [c for c in prog.calcs if c[3] == "pre"]
    post_calcs = [c for c in prog.calcs if c[3] == "post_agg"]

    # static type checking: pre-stage calcs
    schema = dict(schema)
    for name, e, ty, _ in pre_calcs:
        if name in schema:
            raise BadDSL(f"calc {name!r} collides with an existing field")
        check_declared(name, ty, type_of(e, TypeEnv(schema, param_types, "pre")))
        schema[name] = ty
    # row pipeline
    row_env = TypeEnv(schema, param_types, "row")
    for st in prog.pipeline:
        if st[0] == "filter":
            t = type_of(st[1], row_env)
            if t != BOOL:
                raise TypeErr(f"filter expression must be boolean, got {t}")
        else:
            schema[st[2]] = type_of(st[1], row_env)
    for col in group_by or []:
        if col not in schema:
            raise TypeErr(f"unknown group_by column {col!r}")
    if window is not None and schema.get("timestamp") != TS:
        raise TypeErr("window requires a timestamp column 'timestamp'")
    for fn, col, alias in aggs:
        if col is None:
            continue
        if col not in schema:
            raise TypeErr(f"unknown column {col!r} in aggregate")
        if fn != "count" and schema[col] not in NUMERIC:
            raise TypeErr(f"{fn}() requires a numeric column, {col!r} is {schema[col]}")
    # post-agg calcs
    post_cols = {}
    if window is not None:
        post_cols["window_start"] = TS
        post_cols["window_end"] = TS
    for col in group_by or []:
        post_cols[col] = schema[col]
    for fn, col, alias in aggs:
        post_cols[alias] = agg_type(fn, schema.get(col))
    for name, e, ty, _ in post_calcs:
        if name in post_cols:
            raise BadDSL(f"post_agg calc {name!r} collides with an output key")
        check_declared(name, ty, type_of(e, TypeEnv(dict(post_cols), param_types, "post")))
        post_cols[name] = ty

    # execute: schema calcs and pre calcs on every row, then the pipeline
    out_rows = []
    runtime_failures = []
    evaluated = 0
    for src, row in sourced:
        if isinstance(row, BadRecord):
            log.report(src, row)
            continue
        evaluated += 1
        try:
            try:
                for n, t, e in schema_calcs:
                    row[n] = coerce_declared(evaluate(e, row, ctx), t)
                for name, e, ty, _ in pre_calcs:
                    row[name] = coerce_declared(evaluate(e, row, ctx), ty)
                keep = True
                for st in prog.pipeline:
                    if st[0] == "filter":
                        if evaluate(st[1], row, ctx) is not True:
                            keep = False
                            break
                    else:
                        row[st[2]] = evaluate(st[1], row, ctx)
            except RuntimeErr as ex:
                raise BadRecord("RUNTIME_ERROR", str(ex))
            except (TypeErr, TypeError) as ex:
                raise BadRecord("TYPE_ERROR", f"type error during evaluation: {ex}")
            except (ValueError, OverflowError, ArithmeticError) as ex:
                raise BadRecord("RUNTIME_ERROR", f"{type(ex).__name__}: {ex}")
        except BadRecord as br:
            if br.code == "RUNTIME_ERROR":
                runtime_failures.append(br)
            log.report(src, br)
            continue
        if keep and null_ts_bad and window is not None and row.get("timestamp") is None:
            log.report(src, BadRecord("MISSING_REQUIRED_FIELD",
                                      "row has a null timestamp and cannot be windowed",
                                      "timestamp", None, TS))
            continue
        if keep:
            out_rows.append(row)
    if evaluated and len(runtime_failures) == evaluated:
        # every row failed the same evaluation: the computation itself is broken
        raise RuntimeErr(runtime_failures[0].message)
    log.write(bad_out)

    def agg_record(members):
        rec = {}
        for fn, col, alias in sorted(aggs, key=lambda a: a[2]):
            values = [] if col is None else [r[col] for r in members]
            rec[alias] = compute_agg(fn, values, len(members), counts_rows=col is None)
        return rec

    single = group_by is None and window is None
    result = []
    if single:
        result.append(agg_record(out_rows))
    else:
        width_us = window * 1_000_000 if window is not None else None
        groups = {}
        for row in out_rows:
            key = []
            if window is not None:
                if row["timestamp"] is None:
                    continue
                delta = row["timestamp"] - EPOCH
                us = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
                key.append(us // width_us)
            for col in group_by or []:
                key.append(row[col])
            groups.setdefault(tuple(key), []).append(row)
        for key in sorted(groups.keys(), key=sort_key):
            rec = {}
            k = list(key)
            if window is not None:
                idx = k.pop(0)
                start = EPOCH + timedelta(microseconds=idx * width_us)
                rec["window_start"] = start
                rec["window_end"] = start + timedelta(seconds=window)
            for col, val in zip(group_by or [], k):
                rec[col] = val
            rec.update(agg_record(groups[key]))
            result.append(rec)

    # post-aggregation calcs, evaluated calc-by-calc over the sorted result
    for name, e, ty, _ in post_calcs:
        values = []
        for i, rec in enumerate(result):
            sub = EvalCtx(param_values, result, i, ts_parse)
            values.append(coerce_declared(evaluate(e, rec, sub), ty))
        for rec, v in zip(result, values):
            rec[name] = v

    post_order = sorted(c[0] for c in post_calcs)
    final = []
    for rec in result:
        out = {k: to_json_value(v) for k, v in rec.items() if k not in post_order}
        for name in post_order:
            out[name] = to_json_value(rec[name])
        final.append(out)
    return final[0] if single else final


# ---------------------------------------------------------------- ingest config

class YAMLSubsetError(ValueError):
    pass


def _yaml_strip_comment(line):
    quote = None
    for idx, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "#" and (idx == 0 or line[idx - 1] in " \t"):
            return line[:idx]
    return line


def _yaml_scalar(tok, quoted):
    if quoted:
        return tok
    t = tok.strip()
    if t in ("", "~", "null", "Null", "NULL"):
        return None
    if t in ("true", "True", "TRUE"):
        return True
    if t in ("false", "False", "FALSE"):
        return False
    if re.fullmatch(r"[-+]?\d+", t):
        return int(t)
    if re.fullmatch(r"[-+]?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?", t):
        return float(t)
    return t


class _FlowParser:
    def __init__(self, text):
        self.s, self.i = text, 0

    def ws(self):
        while self.i < len(self.s) and self.s[self.i] in " \t":
            self.i += 1

    def quoted(self):
        q = self.s[self.i]
        self.i += 1
        out = []
        while True:
            if self.i >= len(self.s):
                raise YAMLSubsetError("unterminated quoted string")
            ch = self.s[self.i]
            if q == "'" and ch == "'":
                if self.s[self.i + 1:self.i + 2] == "'":
                    out.append("'")
                    self.i += 2
                    continue
                self.i += 1
                return "".join(out)
            if q == '"' and ch == "\\":
                nxt = self.s[self.i + 1:self.i + 2]
                out.append({"n": "\n", "t": "\t", '"': '"', "\\": "\\", "/": "/"}.get(nxt, nxt))
                self.i += 2
                continue
            if q == '"' and ch == '"':
                self.i += 1
                return "".join(out)
            out.append(ch)
            self.i += 1

    def value(self, stops):
        self.ws()
        if self.i >= len(self.s):
            return None
        ch = self.s[self.i]
        if ch == "[":
            self.i += 1
            items = []
            self.ws()
            if self.s[self.i:self.i + 1] == "]":
                self.i += 1
                return items
            while True:
                items.append(self.value(",]"))
                self.ws()
                c = self.s[self.i:self.i + 1]
                self.i += 1
                if c == "]":
                    return items
                if c != ",":
                    raise YAMLSubsetError("malformed flow sequence")
        if ch == "{":
            self.i += 1
            out = {}
            self.ws()
            if self.s[self.i:self.i + 1] == "}":
                self.i += 1
                return out
            while True:
                key = self.value(":,}")
                self.ws()
                if self.s[self.i:self.i + 1] != ":":
                    raise YAMLSubsetError("malformed flow mapping")
                self.i += 1
                out[key] = self.value(",}")
                self.ws()
                c = self.s[self.i:self.i + 1]
                self.i += 1
                if c == "}":
                    return out
                if c != ",":
                    raise YAMLSubsetError("malformed flow mapping")
        if ch in ("'", '"'):
            return self.quoted()
        start = self.i
        while self.i < len(self.s) and self.s[self.i] not in stops:
            self.i += 1
        return _yaml_scalar(self.s[start:self.i], False)


def _yaml_inline(text):
    text = text.strip()
    if not text:
        return None
    if text[0] in "[{'\"":
        fp = _FlowParser(text)
        v = fp.value("")
        fp.ws()
        if fp.i != len(text):
            raise YAMLSubsetError(f"unexpected trailing content {text[fp.i:]!r}")
        return v
    if text[0] in "&*!|>%@`":
        raise YAMLSubsetError(f"unsupported YAML construct {text!r}")
    return _yaml_scalar(text, False)


def _yaml_split_key(content):
    quote = None
    for idx, ch in enumerate(content):
        if quote:
            if ch == quote:
                quote = None
        elif ch in ("'", '"') and idx == 0:
            quote = ch
        elif ch == ":" and (idx + 1 == len(content) or content[idx + 1] in " \t"):
            key = content[:idx].strip()
            if key[:1] in ("'", '"'):
                key = _yaml_inline(key)
            if not key:
                return None, None
            return key, content[idx + 1:].strip()
    return None, None


def yaml_subset_load(text):
    lines = []
    for raw in text.splitlines():
        stripped = _yaml_strip_comment(raw).rstrip()
        if not stripped.strip() or stripped.strip() in ("---", "..."):
            continue
        body = stripped.lstrip(" ")
        if body.startswith("\t"):
            raise YAMLSubsetError("tabs are not allowed for indentation")
        lines.append([len(stripped) - len(body), body])
    if not lines:
        return None
    state = {"pos": 0}

    def is_item(c):
        return c == "-" or c.startswith("- ")

    def block(indent):
        if is_item(lines[state["pos"]][1]):
            return seq(indent)
        key, _ = _yaml_split_key(lines[state["pos"]][1])
        if key is None:
            v = _yaml_inline(lines[state["pos"]][1])
            state["pos"] += 1
            return v
        return mapping(indent)

    def seq(indent):
        out = []
        while state["pos"] < len(lines):
            ind, c = lines[state["pos"]]
            if ind != indent or not is_item(c):
                break
            rest = c[1:].lstrip(" ")
            if not rest:
                state["pos"] += 1
                if state["pos"] < len(lines) and lines[state["pos"]][0] > indent:
                    out.append(block(lines[state["pos"]][0]))
                else:
                    out.append(None)
                continue
            key, _ = _yaml_split_key(rest) if rest[0] not in "[{'\"" else (None, None)
            if key is not None or is_item(rest):
                new_ind = indent + (len(c) - len(rest))
                lines[state["pos"]] = [new_ind, rest]
                out.append(block(new_ind))
            else:
                out.append(_yaml_inline(rest))
                state["pos"] += 1
        return out

    def mapping(indent):
        out = {}
        while state["pos"] < len(lines):
            ind, c = lines[state["pos"]]
            if ind < indent:
                break
            if ind > indent:
                raise YAMLSubsetError(f"unexpected indentation at {c!r}")
            if is_item(c):
                break
            key, rest = _yaml_split_key(c)
            if key is None:
                raise YAMLSubsetError(f"expected 'key: value', got {c!r}")
            state["pos"] += 1
            if rest:
                val = _yaml_inline(rest)
            elif state["pos"] < len(lines) and lines[state["pos"]][0] > indent:
                val = block(lines[state["pos"]][0])
            elif (state["pos"] < len(lines) and lines[state["pos"]][0] == indent
                  and is_item(lines[state["pos"]][1])):
                val = seq(indent)
            else:
                val = None
            if key in out:
                raise YAMLSubsetError(f"duplicate key {key!r}")
            out[key] = val
        return out

    result = block(lines[0][0])
    if state["pos"] != len(lines):
        raise YAMLSubsetError(f"unexpected content {lines[state['pos']][1]!r}")
    return result


def load_yaml(text):
    try:
        import yaml  # type: ignore
    except ImportError:
        yaml = None
    if yaml is not None:
        try:
            return yaml.safe_load(text)
        except yaml.YAMLError as ex:
            raise ConfigErr(f"malformed YAML ingest config: {ex}")
    try:
        return yaml_subset_load(text)
    except (YAMLSubsetError, IndexError) as ex:
        raise ConfigErr(f"malformed YAML ingest config: {ex}")


class SourceCfg:
    def __init__(self):
        self.name = None
        self.inputs = []
        self.recursive = False
        self.format = "auto"
        self.schema = None
        self.precedence = 0
        self.tz = None
        self.nulls = None
        self.rename = {}
        self.cast = {}
        self.defaults = {}
        self.drop = []
        self.required = []


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _str_list(v, what):
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ConfigErr(f"{what} must be a list of strings")
    return list(v)


def _str_map(v, what):
    if not isinstance(v, dict) or not all(isinstance(k, str) for k in v):
        raise ConfigErr(f"{what} must be a mapping")
    return v


def load_ingest_config(path, cli_recursive, cli_format):
    text = read_text(path, "ingest config")
    low = path.lower()
    if low.endswith(".json"):
        try:
            data = json.loads(text)
        except ValueError as ex:
            raise ConfigErr(f"malformed JSON ingest config: {ex}")
    elif low.endswith((".yaml", ".yml")):
        data = load_yaml(text)
    else:
        try:
            data = json.loads(text)
        except ValueError:
            data = load_yaml(text)
    if not isinstance(data, dict) or "sources" not in data:
        raise ConfigErr("ingest config must be a mapping with a 'sources' list")
    raw_sources = data["sources"]
    if not isinstance(raw_sources, list) or not raw_sources:
        raise ConfigErr("'sources' must be a non-empty list")
    out = []
    names = set()
    for i, rs in enumerate(raw_sources):
        if not isinstance(rs, dict):
            raise ConfigErr(f"sources[{i}] must be a mapping")
        sc = SourceCfg()
        name = rs.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_]\w*", name):
            raise ConfigErr(f"sources[{i}].name must be an identifier")
        if name in names:
            raise ConfigErr(f"duplicate source name {name!r}")
        names.add(name)
        sc.name = name
        if "inputs" not in rs:
            raise ConfigErr(f"source {name!r} has no 'inputs'")
        sc.inputs = _str_list(rs["inputs"], f"source {name!r} inputs")
        if not sc.inputs:
            raise ConfigErr(f"source {name!r} has empty 'inputs'")
        rec = rs.get("recursive", cli_recursive)
        if not isinstance(rec, bool):
            raise ConfigErr(f"source {name!r}: 'recursive' must be a boolean")
        sc.recursive = rec
        fmt = rs.get("format", cli_format)
        if not isinstance(fmt, str) or fmt.lower() not in ("auto", "csv", "tsv", "parquet"):
            raise ConfigErr(f"source {name!r}: invalid format {fmt!r}")
        sc.format = fmt.lower()
        schema = rs.get("schema")
        if not isinstance(schema, str) or not schema:
            raise ConfigErr(f"source {name!r} must declare a 'schema'")
        sc.schema = schema
        prec = rs.get("precedence", 0)
        if not _is_int(prec):
            raise ConfigErr(f"source {name!r}: 'precedence' must be an integer")
        sc.precedence = prec
        if rs.get("tz") is not None:
            tzs = rs["tz"]
            if not isinstance(tzs, str):
                raise ConfigErr(f"source {name!r}: 'tz' must be a string")
            try:
                sc.tz = timezone.utc if tzs.upper() == "UTC" else ZoneInfo(tzs)
            except (ZoneInfoNotFoundError, ValueError, OSError):
                raise ConfigErr(f"source {name!r}: unknown timezone {tzs!r}")
        if rs.get("nulls") is not None:
            sc.nulls = tuple(_str_list(rs["nulls"], f"source {name!r} nulls"))
        mapping = rs.get("mapping")
        if mapping is not None:
            mapping = _str_map(mapping, f"source {name!r} mapping")
            unknown = set(mapping) - {"rename", "cast", "defaults", "drop"}
            if unknown:
                raise ConfigErr(f"source {name!r}: unknown mapping directive(s): "
                                f"{', '.join(sorted(unknown))}")
            ren = _str_map(mapping.get("rename") or {}, f"source {name!r} mapping.rename")
            if not all(isinstance(v, str) and v for v in ren.values()):
                raise ConfigErr(f"source {name!r}: rename targets must be strings")
            sc.rename = dict(ren)
            cast = _str_map(mapping.get("cast") or {}, f"source {name!r} mapping.cast")
            for k, v in cast.items():
                if v not in TYPE_NAMES:
                    raise ConfigErr(f"source {name!r}: cannot cast {k!r} to unknown type {v!r}")
            sc.cast = dict(cast)
            defaults = _str_map(mapping.get("defaults") or {}, f"source {name!r} mapping.defaults")
            for k, v in defaults.items():
                if not (v is None or isinstance(v, (str, int, float, bool))):
                    raise ConfigErr(f"source {name!r}: default for {k!r} must be a scalar")
            sc.defaults = dict(defaults)
            sc.drop = _str_list(mapping.get("drop") or [], f"source {name!r} mapping.drop")
        if rs.get("required") is not None:
            sc.required = _str_list(rs["required"], f"source {name!r} required")
        out.append(sc)
    return out


def assign_files(sources):
    """Expand each source's inputs and assign every file to exactly one source."""
    claims = {}
    for sc in sources:
        for abspath, fmt, gz in expand_inputs(sc.inputs, sc.recursive, sc.format,
                                              allow_empty=True):
            key = os.path.realpath(abspath)
            claims.setdefault(key, []).append((sc.precedence, sc.name, (abspath, fmt, gz)))
    per = {sc.name: [] for sc in sources}
    for key, cl in claims.items():
        best = min(c[0] for c in cl)
        winners = sorted({c[1] for c in cl if c[0] == best})
        if len(winners) > 1:
            raise ConfigErr(f"file {key!r} matches sources {', '.join(winners)} with equal "
                            f"precedence {best}")
        info = next(c[2] for c in cl if c[1] == winners[0])
        per[winners[0]].append(info)
    for name in per:
        per[name].sort(key=lambda f: f[0])
    return per


# ---------------------------------------------------------------- per-source loading

def _cell_is_null(v, conv):
    if v is None:
        return True
    if isinstance(v, str):
        return conv.is_null_text(v)
    if isinstance(v, PQ):
        return v.value is None or (isinstance(v.value, float) and math.isnan(v.value))
    return False


def _cast_cell(v, ty, conv, name):
    if _cell_is_null(v, conv):
        return None
    if isinstance(v, str):
        return conv.text(v, ty, name)
    if isinstance(v, PQ):
        try:
            return conv.typed(v, ty, name)
        except BadRecord:
            try:
                return do_cast(v.value, ty, EvalCtx(ts_parse=conv.ts_parse))
            except RuntimeErr:
                raise BadRecord("PARSE_TYPE_MISMATCH",
                                f"cannot cast column {name!r} value {v.value!r} to {ty}",
                                name, v.value if isinstance(v.value, (int, float, str, bool))
                                else repr(v.value), ty)
    return v


def _typed_value(v, ty, conv, name):
    if _cell_is_null(v, conv):
        return None
    if isinstance(v, PQ):
        return conv.typed(v, ty, name)
    if isinstance(v, str):
        return conv.text(v, ty, name)
    if ty == FLOAT and isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if ty == INT and _is_int(v):
        return v
    if ty == BOOL and isinstance(v, bool):
        return v
    if ty == TS and isinstance(v, datetime):
        return v
    raise BadRecord("TYPE_ERROR", f"value {v!r} in column {name!r} is not of type {ty}",
                    name, v if isinstance(v, (int, float, str, bool)) else repr(v), ty)


def load_source(sc, files, schema_fields, ctx, conv, strict, log):
    """Load one configured source; returns [(SourceRecord, row dict)] of valid rows."""
    declared = [(n, t) for n, t, e in schema_fields if e is None]
    computed = [(n, t, e) for n, t, e in schema_fields if e is not None]
    out = []
    src_ctx = EvalCtx(ctx.params, ts_parse=conv.ts_parse)
    for path, fmt, gz in files:
        if fmt == "parquet":
            columns, recs, _ = read_parquet(path)
        else:
            columns, recs = read_textual(path, fmt, gz, log)
        cols = set(columns) - set(sc.drop)
        for old, new in sc.rename.items():
            if old in cols:
                cols.discard(old)
                cols.add(new)
        cols |= set(sc.defaults)
        missing = [n for n, _ in declared if n not in cols]
        if missing and strict:
            raise TypeErr(f"input {path!r} (source {sc.name!r}) is missing schema field(s): "
                          f"{', '.join(missing)}")
        for src in recs:
            try:
                if isinstance(src.cells, BadRecord):
                    raise src.cells
                d = dict(src.cells)
                for k in sc.drop:
                    d.pop(k, None)
                for old, new in sc.rename.items():
                    if old in d:
                        d[new] = d.pop(old)
                for k, ty in sc.cast.items():
                    if k in d:
                        d[k] = _cast_cell(d[k], ty, conv, k)
                for k, v in sc.defaults.items():
                    if k not in d or _cell_is_null(d[k], conv):
                        d[k] = v
                row = {}
                for n, ty in declared:
                    row[n] = _typed_value(d.get(n), ty, conv, n)
                for n in sc.required:
                    val = row[n] if n in row else (None if _cell_is_null(d.get(n), conv)
                                                   else d.get(n))
                    if val is None:
                        raise BadRecord("MISSING_REQUIRED_FIELD",
                                        f"required field {n!r} is null or missing", n, None)
                try:
                    for n, ty, e in computed:
                        row[n] = coerce_declared(evaluate(e, row, src_ctx), ty)
                except RuntimeErr as ex:
                    raise BadRecord("RUNTIME_ERROR", str(ex))
                except (TypeError, ValueError, OverflowError, ArithmeticError) as ex:
                    raise BadRecord("RUNTIME_ERROR", f"{type(ex).__name__}: {ex}")
            except BadRecord as br:
                log.report(src, br)
                continue
            out.append((src, row))
    return out


def apply_with_ops(ops, rows, ctx, log):
    out = []
    for src, row in rows:
        try:
            try:
                keep = True
                for op in ops:
                    if op[0] == "calc":
                        row[op[1]] = coerce_declared(evaluate(op[2], row, ctx), op[3])
                    elif evaluate(op[1], row, ctx) is not True:
                        keep = False
                        break
            except RuntimeErr as ex:
                raise BadRecord("RUNTIME_ERROR", str(ex))
            except (TypeError, ValueError, OverflowError, ArithmeticError) as ex:
                raise BadRecord("RUNTIME_ERROR", f"{type(ex).__name__}: {ex}")
        except BadRecord as br:
            log.report(src, br)
            continue
        if keep:
            out.append((src, row))
    return out


# ---------------------------------------------------------------- joins

def _conjuncts(e):
    if isinstance(e, Binary) and e.op == "&":
        return _conjuncts(e.left) + _conjuncts(e.right)
    return [e]


def join_scope(lname, lfields, rname, rfields):
    cols, lcols, rcols = {}, {}, {}
    for f, t in lfields.items():
        lcols[f"{lname}.{f}"] = t
    for f, t in rfields.items():
        rcols[f"{rname}.{f}"] = t
    amb = {f for f in lfields if f in rfields}
    for f, t in lfields.items():
        if f not in amb:
            lcols[f] = t
    for f, t in rfields.items():
        if f not in amb:
            rcols[f] = t
    cols.update(lcols)
    cols.update(rcols)
    return cols, lcols, rcols, amb


def check_join_refs(e, cols, amb, lname, rname, where):
    for ref in sorted(col_refs(e)):
        if "." in ref:
            q = ref.split(".", 1)[0]
            if q not in (lname, rname):
                raise BadDSL(f"unknown alias {q!r} in {where} (expected {lname} or {rname})")
            if ref not in cols:
                raise TypeErr(f"unknown column {ref!r} in {where}")
        elif ref in amb:
            raise BadDSL(f"ambiguous column {ref!r} in {where}; qualify it with "
                         f"{lname}. or {rname}.")
        elif ref not in cols:
            raise TypeErr(f"unknown column {ref!r} in {where}")


def plan_join(j, lfields, rfields, param_types):
    """Static checks for one join; returns (project entries, output field types)."""
    lname, rname = j["left"], j["right"]
    cols, lcols, rcols, amb = join_scope(lname, lfields, rname, rfields)
    env = TypeEnv(cols, param_types, "row")
    check_join_refs(j["on"], cols, amb, lname, rname, "join condition")
    t = type_of(j["on"], env)
    if t != BOOL:
        raise TypeErr(f"join condition must be boolean, got {t}")
    if j["within"] is not None:
        if lfields.get("timestamp") != TS or rfields.get("timestamp") != TS:
            raise BadDSL("'within' requires a timestamp column on both sides of the join")
    project = list(j["project"])
    names = [n for _, n in project]
    if "timestamp" not in names:
        lt, rt = "timestamp" in lfields, "timestamp" in rfields
        if lt and rt:
            raise TypeErr("ambiguous timestamp: both join sides have 'timestamp'; "
                          "project one of them as timestamp")
        if not lt:
            raise TypeErr("missing timestamp after project")
        project.append((Col(f"{lname}.timestamp"), "timestamp"))
    out = {}
    for e, name in project:
        check_join_refs(e, cols, amb, lname, rname, f"project entry {name!r}")
        out[name] = type_of(e, env)
    if out["timestamp"] != TS:
        raise TypeErr(f"projected 'timestamp' must be of type timestamp, got {out['timestamp']}")
    return project, out, lcols, rcols


def execute_join(j, plan, left_rows, right_rows, ctx, log):
    project, out_types, lcols, rcols = plan
    lname, rname = j["left"], j["right"]

    def scoped(row, side_cols, name):
        d = {}
        for k in side_cols:
            d[k] = row.get(k[len(name) + 1:]) if k.startswith(name + ".") else row.get(k)
        return d

    lq = [scoped(r, lcols, lname) for _, r in left_rows]
    rq = [scoped(r, rcols, rname) for _, r in right_rows]
    lnull = {k: None for k in lcols}
    rnull = {k: None for k in rcols}

    # hash on equality conjuncts that split cleanly between the two sides
    lkeys, rkeys = [], []
    for c in _conjuncts(j["on"]):
        if isinstance(c, Binary) and c.op == "==":
            a, b = col_refs(c.left), col_refs(c.right)
            if a and b and a <= set(lcols) and b <= set(rcols):
                lkeys.append(c.left)
                rkeys.append(c.right)
            elif a and b and a <= set(rcols) and b <= set(lcols):
                lkeys.append(c.right)
                rkeys.append(c.left)

    def key_of(exprs, row):
        try:
            k = tuple(evaluate(e, row, ctx) for e in exprs)
        except (MTLError, TypeError, ValueError, ArithmeticError):
            return None
        return None if any(v is None for v in k) else k

    index = {}
    for jdx, r in enumerate(rq):
        k = key_of(rkeys, r)
        if k is not None:
            index.setdefault(k, []).append(jdx)

    within = j["within"]
    pairs = []
    matched_r = set()
    for i, l in enumerate(lq):
        cands = index.get(key_of(lkeys, l), []) if lkeys else range(len(rq))
        found = False
        for jdx in cands:
            r = rq[jdx]
            if within is not None:
                lt, rt = left_rows[i][1].get("timestamp"), right_rows[jdx][1].get("timestamp")
                if lt is None or rt is None or abs((lt - rt).total_seconds()) > within:
                    continue
            combined = {**l, **r}
            try:
                ok = evaluate(j["on"], combined, ctx) is True
            except (MTLError, TypeError, ValueError, ArithmeticError):
                ok = False
            if ok:
                found = True
                matched_r.add(jdx)
                pairs.append(combined)
        if not found and j["type"] in ("left", "full"):
            pairs.append({**l, **rnull})
    if j["type"] in ("right", "full"):
        for jdx, r in enumerate(rq):
            if jdx not in matched_r:
                pairs.append({**lnull, **r})

    label = f"<join {j['alias'] or lname + '*' + rname}>"
    out = []
    for n, combined in enumerate(pairs, 1):
        src = SourceRecord(label, None, n, None, None)
        try:
            try:
                row = {}
                for e, name in project:
                    row[name] = coerce_declared(evaluate(e, combined, ctx), out_types[name])
            except RuntimeErr as ex:
                raise BadRecord("RUNTIME_ERROR", str(ex))
            except (TypeError, ValueError, OverflowError, ArithmeticError) as ex:
                raise BadRecord("RUNTIME_ERROR", f"{type(ex).__name__}: {ex}")
        except BadRecord as br:
            log.report(src, br)
            continue
        out.append((src, row))
    return out


def run_ingest(prog, config_path, tz, fmt, cli_params=None, strict=False,
               nulls=DEFAULT_NULLS, bad_out=None, cli_recursive=False, cli_format="auto",
               info=None):
    info = {} if info is None else info
    sources = load_ingest_config(config_path, cli_recursive, cli_format)
    by_name = {sc.name: sc for sc in sources}
    for sc in sources:
        if sc.schema not in prog.schemas:
            raise ConfigErr(f"source {sc.name!r} references schema {sc.schema!r}, "
                            f"which is not defined in the DSL")
    bindings = prog.sources
    if bindings is None:
        # no sources {} block: union of every configured source under the pipeline schema
        if prog.schema is None:
            raise ConfigErr("an ingest config requires a DSL with schemas and a pipeline")
        bindings = [(sc.name, sc.name) for sc in sources]
    for name, _ in bindings:
        if name not in by_name:
            raise ConfigErr(f"unknown source {name!r} (not declared in the ingest config)")

    ts_parse = make_ts_parser(tz, fmt)
    param_types, param_values = resolve_params(prog, cli_params or {}, ts_parse)
    ctx = EvalCtx(param_values, ts_parse=ts_parse)

    # static checks: source relation types, with blocks, joins
    fields = {}
    for name, alias in bindings:
        sch = prog.schemas[by_name[name].schema]
        f = {n: t for n, t, _ in sch}
        for op in prog.withs.get(alias, []):
            env = TypeEnv(dict(f), param_types, "pre")
            if op[0] == "calc":
                if op[1] in f:
                    raise BadDSL(f"calc {op[1]!r} collides with an existing field of {alias}")
                check_declared(op[1], op[3], type_of(op[2], env))
                f[op[1]] = op[3]
            else:
                t = type_of(op[1], env)
                if t != BOOL:
                    raise TypeErr(f"filter expression must be boolean, got {t}")
        fields[alias] = f

    if prog.sources is None:
        target = {n: t for n, t, _ in prog.schema}
        for alias, f in fields.items():
            for n, t in target.items():
                if n in f and not (f[n] == t or (f[n] == INT and t == FLOAT)):
                    raise TypeErr(f"source {alias!r} field {n!r} is {f[n]}, pipeline schema "
                                  f"declares {t}")
        work_schema = target
    else:
        plans = []
        rel_fields = dict(fields)
        last = None
        for j in prog.joins:
            for side in ("left", "right"):
                nm = j[side]
                if nm == "_":
                    if last is None:
                        raise BadDSL("'_' used before any join result exists")
                elif nm not in rel_fields:
                    raise BadDSL(f"unknown relation {nm!r} in join")
            lf = rel_fields[last] if j["left"] == "_" else rel_fields[j["left"]]
            rf = rel_fields[last] if j["right"] == "_" else rel_fields[j["right"]]
            plan = plan_join(j, lf, rf, param_types)
            plans.append(plan)
            key = j["alias"] or f"\0join{len(plans)}"
            rel_fields[key] = plan[1]
            last = key
        work_schema = dict(rel_fields[last])

    # load data
    log = BadLog(strict)
    assigned = assign_files(sources)
    bound = sorted({name for name, _ in bindings})
    info.update(log=log, params=param_values,
                sources=[(name, assigned[name]) for name in bound])
    info["watermarks"] = {}
    rels = {}
    global_nulls = frozenset(nulls)
    for name, alias in bindings:
        sc = by_name[name]
        stz = sc.tz or tz
        conv = Converter(frozenset(sc.nulls) if sc.nulls is not None else global_nulls,
                         make_ts_parser(stz, fmt), stz)
        rows = load_source(sc, assigned[name], prog.schemas[sc.schema], ctx, conv, strict, log)
        wm = max_timestamp(rows)
        prev = info["watermarks"].get(name)
        info["watermarks"][name] = wm if prev is None or (wm is not None and wm > prev) else prev
        rels[alias] = apply_with_ops(prog.withs.get(alias, []), rows, ctx, log)

    if prog.sources is None:
        sourced = []
        for alias in rels:
            for src, row in rels[alias]:
                sourced.append((src, {n: coerce_declared(row.get(n), t)
                                      for n, t in work_schema.items()}))
        sourced.sort(key=lambda p: (p[0].file, p[0].line or 0, p[0].row or 0))
    else:
        last = None
        for j, plan in zip(prog.joins, plans):
            left = rels[last] if j["left"] == "_" else rels[j["left"]]
            right = rels[last] if j["right"] == "_" else rels[j["right"]]
            res = execute_join(j, plan, left, right, ctx, log)
            key = j["alias"] or f"\0join{prog.joins.index(j) + 1}"
            rels[key] = res
            last = key
        sourced = rels[last]
    return run_core(prog, work_schema, [], sourced, ctx, param_types, param_values, ts_parse,
                    log, bad_out, null_ts_bad=True)


# ---------------------------------------------------------------- resumable state / metadata

MTL_RUNTIME_VERSION = "1.5.0"
BAD_CODES = ("PARSE_TYPE_MISMATCH", "TIMESTAMP_PARSE_ERROR", "RUNTIME_ERROR", "TYPE_ERROR",
             "MISSING_REQUIRED_FIELD", "PARQUET_TYPE_MISMATCH")
_M64 = (1 << 64) - 1
_P1, _P2, _P3 = 11400714785074694791, 14029467366897019727, 1609587929392839161
_P4, _P5 = 9650029242287828579, 2870177450012600261


def _rotl(x, r):
    return ((x << r) | (x >> (64 - r))) & _M64


def _xround(acc, v):
    return (_rotl((acc + v * _P2) & _M64, 31) * _P1) & _M64


def xxhash64(data, seed=0):
    """Pure-Python XXH64 (uses the xxhash package when available)."""
    try:
        import xxhash  # type: ignore
        return xxhash.xxh64(data, seed=seed).intdigest()
    except ImportError:
        pass
    import struct
    n = len(data)
    i = 0
    if n >= 32:
        v1 = (seed + _P1 + _P2) & _M64
        v2 = (seed + _P2) & _M64
        v3 = seed & _M64
        v4 = (seed - _P1) & _M64
        limit = n - 32
        unpack = struct.Struct("<4Q").unpack_from
        while i <= limit:
            a, b, c, d = unpack(data, i)
            v1 = _xround(v1, a)
            v2 = _xround(v2, b)
            v3 = _xround(v3, c)
            v4 = _xround(v4, d)
            i += 32
        h = (_rotl(v1, 1) + _rotl(v2, 7) + _rotl(v3, 12) + _rotl(v4, 18)) & _M64
        for v in (v1, v2, v3, v4):
            h = ((h ^ _xround(0, v)) * _P1 + _P4) & _M64
    else:
        h = (seed + _P5) & _M64
    h = (h + n) & _M64
    while i + 8 <= n:
        (k,) = struct.unpack_from("<Q", data, i)
        h = (_rotl(h ^ _xround(0, k), 27) * _P1 + _P4) & _M64
        i += 8
    if i + 4 <= n:
        (k,) = struct.unpack_from("<I", data, i)
        h = (_rotl(h ^ ((k * _P1) & _M64), 23) * _P2 + _P3) & _M64
        i += 4
    while i < n:
        h = (_rotl(h ^ ((data[i] * _P5) & _M64), 11) * _P1) & _M64
        i += 1
    h ^= h >> 33
    h = (h * _P2) & _M64
    h ^= h >> 29
    h = (h * _P3) & _M64
    h ^= h >> 32
    return h


def fingerprint(path, scheme, gz):
    try:
        st = os.stat(path)
        if scheme == "mtime_size":
            return {"scheme": "mtime_size", "mtime_epoch_ms": st.st_mtime_ns // 1_000_000,
                    "size_bytes": st.st_size}
        with open(path, "rb") as f:
            data = f.read()
        if gz:
            data = gzip.decompress(data)
    except (OSError, EOFError, gzip.BadGzipFile, zlib.error) as ex:
        raise BadIO(f"cannot fingerprint input {path!r}: {ex}")
    return {"scheme": "xxhash64", "hash": f"{xxhash64(data):016x}", "size_bytes": st.st_size}


def iso_now(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def state_path(state_dir, prog):
    return os.path.join(state_dir, f"{prog.name}.state.json")


def load_state(state_dir, prog):
    path = state_path(state_dir, prog)
    if not os.path.isfile(path):
        raise ArtifactErr(f"cannot resume: state file {path!r} not found")
    try:
        with open(path, "r", encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError, UnicodeDecodeError) as ex:
        raise ArtifactErr(f"cannot resume: malformed state file {path!r}: {ex}")
    ok = (isinstance(st, dict) and isinstance(st.get("pipeline"), str)
          and isinstance(st.get("dsl_sha256"), str)
          and "ingest_config_sha256" in st
          and (st["ingest_config_sha256"] is None or isinstance(st["ingest_config_sha256"], str))
          and isinstance(st.get("last_run"), dict)
          and isinstance(st["last_run"].get("files"), list)
          and all(isinstance(f, dict) and isinstance(f.get("path"), str)
                  for f in st["last_run"]["files"]))
    if not ok:
        raise ArtifactErr(f"cannot resume: malformed state file {path!r}")
    if st["pipeline"] != prog.name:
        raise ArtifactErr(f"cannot resume: state file {path!r} belongs to pipeline "
                          f"{st['pipeline']!r}")
    return st


def atomic_write(path, text, err=BadIO):
    d = os.path.dirname(os.path.abspath(path))
    tmp = os.path.join(d, f".{os.path.basename(path)}.tmp-{os.getpid()}")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError as ex:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise err(f"cannot write {path!r}: {ex}")


def discovered_files(info, scheme):
    """[(source, canonical path, abspath, fmt, gz, fingerprint)] sorted by canonical path."""
    out = []
    for name, files in info.get("sources", []):
        for abspath, fmt, gz in files:
            out.append((name, os.path.realpath(abspath), abspath, fmt, gz,
                        fingerprint(abspath, scheme, gz)))
    out.sort(key=lambda f: (f[1], f[0]))
    return out


def build_state(prog, dsl_sha, cfg_sha, created_at, run_id, completed_at, files, info):
    wm = {}
    for name in sorted(info.get("watermarks", {})):
        v = info["watermarks"][name]
        wm[name] = {"max_timestamp_utc": fmt_ts(v) if v is not None else None}
    return {
        "pipeline": prog.name,
        "dsl_version": f"{prog.version[0]}.{prog.version[1]}",
        "dsl_sha256": dsl_sha,
        "ingest_config_sha256": cfg_sha,
        "created_at": created_at,
        "last_run": {
            "run_id": run_id,
            "completed_at": completed_at,
            "files": [{"source": f[0], "path": f[1], "fingerprint": f[5], "status": "done"}
                      for f in files],
            "watermarks": wm,
        },
    }


def build_meta(prog, args, run_info, files, info, result, nulls, cli_params):
    log = info.get("log")
    records = log.records if log is not None else []
    bad_by_file = {}
    counts = {c: 0 for c in BAD_CODES}
    for r in records:
        bad_by_file[r["file"]] = bad_by_file.get(r["file"], 0) + 1
        counts[r["error_type"]] = counts.get(r["error_type"], 0) + 1
    sources = []
    for name, _ in info.get("sources", []):
        flist = []
        for f in files:
            if f[0] != name:
                continue
            fmt, read = READ_STATS.get(f[2], (f[3], 0))
            bad = bad_by_file.get(f[2], 0)
            flist.append({"path": f[1], "fingerprint": f[5], "format": fmt, "rows_read": read,
                          "rows_valid": max(read - bad, 0), "rows_bad": bad})
        sources.append({"name": name, "files": flist})
    params = {k: v for k, v in cli_params.items() if k not in prog.params}
    params.update({k: to_json_value(v) for k, v in info.get("params", {}).items()})
    joins = []
    for j in prog.joins:
        joins.append({"left": j["left"], "right": j["right"], "type": j["type"],
                      "temporal_within": j.get("within_text"),
                      "on_keys": [expr_text(c) for c in _conjuncts(j["on"])]})
    single = isinstance(result, dict)
    return {
        "run": run_info,
        "versions": {
            "mtl_runtime": MTL_RUNTIME_VERSION,
            "dsl_version": f"{prog.version[0]}.{prog.version[1]}",
            "dsl_sha256": info["dsl_sha256"],
            "ingest_config_sha256": info["ingest_config_sha256"],
        },
        "inputs": {
            "sources": sources,
            "params": {k: params[k] for k in sorted(params)},
            "tz": args.tz,
            "timestamp_format": args.timestamp_format,
            "null_markers": list(nulls),
        },
        "pipeline": {
            "name": prog.name,
            "schema": prog.schema_name,
            "group_by": list(prog.group_by or []),
            "window": ({"duration": prog.window_text, "aligned_to_epoch": True}
                       if prog.window is not None else None),
            "aggregates": sorted(a[2] for a in prog.aggregate),
            "post_agg_calcs": sorted(c[0] for c in prog.calcs if c[3] == "post_agg"),
            "joins": joins,
        },
        "udfs": [],
        "quality": {"strict": bool(args.strict), "bad_record_counts": counts},
        "output": {
            "shape": "object" if single else "array",
            "row_count": 1 if single else len(result),
            "ordering": {"primary": "window_start" if prog.window is not None else None,
                         "secondary": list(prog.group_by or [])},
            "key_ordering": {"window_keys_first": True, "aggregate_aliases_lex": True,
                             "post_agg_calcs_lex": True},
        },
    }


# ---------------------------------------------------------------- CLI

class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise BadIO(f"invalid arguments: {message}")


def read_bytes(path, what):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError as ex:
        raise BadIO(f"cannot read {what} {path!r}: {ex}")


def read_text(path, what):
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            return f.read()
    except (OSError, UnicodeDecodeError) as ex:
        raise BadIO(f"cannot read {what} {path!r}: {ex}")


def main(argv=None):
    import hashlib
    import time
    import uuid
    started = datetime.now(timezone.utc)
    t0 = time.monotonic()
    try:
        ap = ArgParser(prog="mtl.py", add_help=True)
        ap.add_argument("--input", action="append")
        ap.add_argument("--ingest-config", dest="ingest_config")
        ap.add_argument("--dsl", required=True)
        ap.add_argument("--out")
        ap.add_argument("--tz", default="UTC")
        ap.add_argument("--timestamp-format", dest="timestamp_format")
        ap.add_argument("--strict", action="store_true")
        ap.add_argument("--param", action="append", default=[])
        ap.add_argument("--recursive", action="store_true")
        ap.add_argument("--format", default="auto", choices=["auto", "csv", "tsv", "parquet"],
                        type=str.lower)
        ap.add_argument("--nulls")
        ap.add_argument("--bad-records-out", dest="bad_records_out")
        ap.add_argument("--meta-out", dest="meta_out")
        ap.add_argument("--state-dir", dest="state_dir")
        ap.add_argument("--resume", action="store_true")
        ap.add_argument("--fingerprint", default="mtime_size", type=str.lower,
                        choices=["mtime_size", "xxhash64"])
        ap.add_argument("--checkpoint-granularity", dest="granularity", default="file",
                        type=str.lower, choices=["file", "rowgroup", "line"])
        ap.add_argument("--udf", action="append", default=[])
        argv = list(sys.argv[1:] if argv is None else argv)
        # allow option values that start with '-' (e.g. --nulls "-,NA")
        fixed = []
        i = 0
        while i < len(argv):
            if argv[i] in ("--nulls", "--param") and i + 1 < len(argv):
                fixed.append(f"{argv[i]}={argv[i + 1]}")
                i += 2
            else:
                fixed.append(argv[i])
                i += 1
        args = ap.parse_args(fixed)
        if args.resume and not args.state_dir:
            raise ArtifactErr("--resume requires --state-dir")
        if args.state_dir and os.path.exists(args.state_dir) and not os.path.isdir(args.state_dir):
            raise ArtifactErr(f"--state-dir {args.state_dir!r} exists and is not a directory")
        if args.udf:
            raise ConfigErr("UDF registration (--udf) is not supported by this runtime")

        cli_params = {}
        for item in args.param:
            if "=" not in item:
                raise BadIO(f"invalid --param {item!r}: expected key=value")
            key, value = item.split("=", 1)
            key = key.strip()
            if not re.fullmatch(r"[A-Za-z_]\w*", key):
                raise BadIO(f"invalid --param name {key!r}")
            cli_params[key] = value

        if args.dsl == "-":
            try:
                dsl_text = sys.stdin.read()
            except (OSError, UnicodeDecodeError) as ex:
                raise BadIO(f"cannot read DSL from stdin: {ex}")
            dsl_sha = hashlib.sha256(dsl_text.encode("utf-8")).hexdigest()
        else:
            dsl_text = read_text(args.dsl, "DSL file")
            dsl_sha = hashlib.sha256(read_bytes(args.dsl, "DSL file")).hexdigest()
        if not args.input and not args.ingest_config:
            raise BadIO("invalid arguments: the following arguments are required: --input "
                        "(or --ingest-config)")
        if args.nulls is None:
            nulls = DEFAULT_NULLS
        else:
            nulls = tuple(m for m in args.nulls.split(",") if m != "")

        if args.tz.upper() == "UTC":
            tz = timezone.utc
        else:
            try:
                tz = ZoneInfo(args.tz)
            except (ZoneInfoNotFoundError, ValueError, OSError) as ex:
                raise BadIO(f"unknown timezone {args.tz!r}: {ex}")

        prog = parse_versioned_dsl(dsl_text)
        cfg_sha = None
        if args.ingest_config:
            cfg_sha = hashlib.sha256(read_bytes(args.ingest_config, "ingest config")).hexdigest()
        state = None
        if args.resume:
            state = load_state(args.state_dir, prog)
            if state["dsl_sha256"] != dsl_sha:
                raise ArtifactErr("cannot resume: breaking change, the DSL differs from the "
                                  "one recorded in the state (dsl_sha256 mismatch)")
            if state["ingest_config_sha256"] != cfg_sha:
                raise ArtifactErr("cannot resume: breaking change, the ingest config differs "
                                  "from the one recorded in the state "
                                  "(ingest_config_sha256 mismatch)")

        info = {"dsl_sha256": dsl_sha, "ingest_config_sha256": cfg_sha}
        if args.ingest_config:
            result = run_ingest(prog, args.ingest_config, tz, args.timestamp_format,
                                cli_params, strict=args.strict, nulls=nulls,
                                bad_out=args.bad_records_out, cli_recursive=args.recursive,
                                cli_format=args.format, info=info)
        else:
            files = expand_inputs(args.input, args.recursive, args.format)
            result = run(prog, files, tz, args.timestamp_format, cli_params,
                         strict=args.strict, nulls=nulls, bad_out=args.bad_records_out,
                         info=info)
        try:
            payload = json.dumps(result, ensure_ascii=False, allow_nan=False)
        except ValueError:
            raise RuntimeErr("result contains non-finite numbers")

        if args.out and args.out != "-":
            try:
                with open(args.out, "w", encoding="utf-8") as f:
                    f.write(payload + "\n")
            except OSError as ex:
                raise BadIO(f"cannot write output {args.out!r}: {ex}")
        else:
            sys.stdout.write(payload + "\n")

        if args.meta_out or args.state_dir:
            files = discovered_files(info, args.fingerprint)
            run_id = str(uuid.uuid4())
            completed = datetime.now(timezone.utc)
            completed_at = iso_now(completed)
            if args.meta_out:
                run_info = {"run_id": run_id, "started_at": iso_now(started),
                            "completed_at": completed_at,
                            "duration_ms": max(int((time.monotonic() - t0) * 1000), 0),
                            "resume": bool(args.resume)}
                meta = build_meta(prog, args, run_info, files, info, result, nulls, cli_params)
                atomic_write(args.meta_out, json.dumps(meta, ensure_ascii=False, indent=2,
                                                       allow_nan=False) + "\n")
            if args.state_dir:
                created_at = completed_at
                if state is not None and isinstance(state.get("created_at"), str):
                    created_at = state["created_at"]
                st = build_state(prog, dsl_sha, cfg_sha, created_at, run_id, completed_at,
                                 files, info)
                try:
                    os.makedirs(args.state_dir, exist_ok=True)
                except OSError as ex:
                    raise ArtifactErr(f"cannot create state dir {args.state_dir!r}: {ex}")
                atomic_write(state_path(args.state_dir, prog),
                             json.dumps(st, ensure_ascii=False, indent=2) + "\n",
                             err=ArtifactErr)
        return 0
    except MTLError as ex:
        msg = str(ex).replace("\n", " ")
        sys.stderr.write(f"ERROR:{ex.kind}:{msg}\n")
        return ex.code
    except RecursionError:
        sys.stderr.write("ERROR:bad_dsl:expression nesting too deep\n")
        return 1
    except Exception as ex:  # noqa: BLE001
        msg = f"{type(ex).__name__}: {ex}".replace("\n", " ")
        sys.stderr.write(f"ERROR:runtime_error:{msg}\n")
        return 4


if __name__ == "__main__":
    sys.exit(main())
