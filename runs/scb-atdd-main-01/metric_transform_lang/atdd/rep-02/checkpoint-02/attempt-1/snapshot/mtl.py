#!/usr/bin/env python3
"""MTL: a small metric transformation language over CSV sales events."""
import argparse
import csv
import io
import json
import math
import re
import sys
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
  | (?P<op><=|>=|==|!=|<|>|=|&|\||!|\(|\)|\[|\]|\{|\}|,|\*|\+|-|/|:|@)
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
    def __init__(self, text):
        self.toks = tokenize(text)
        self.i = 0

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


def parse_statements(stmts, prog):
    for stmt in stmts:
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
            continue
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
    prog.schema = resolved[using]
    pm = PARAMS_HDR.search(body)
    if pm:
        brace = body.index("{", pm.start())
        end = find_block_end(body, brace)
        prog.params = parse_params_body(body[brace + 1:end])
        body = body[:pm.start()] + "\n" + body[end + 1:]
        if PARAMS_HDR.search(body):
            raise BadDSL("multiple params blocks")
    return parse_statements(split_statements(body), prog)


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
        if op == "&":
            return bool(evaluate(e.left, row, ctx)) and bool(evaluate(e.right, row, ctx))
        if op == "|":
            return bool(evaluate(e.left, row, ctx)) or bool(evaluate(e.right, row, ctx))
        lv = evaluate(e.left, row, ctx)
        rv = evaluate(e.right, row, ctx)
        if lv is None or rv is None:
            if op == "==":
                return lv is rv
            if op == "!=":
                return lv is not rv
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


def load_csv(text, tz, fmt, declared=None):
    """Load CSV rows. `declared` maps physical column names to declared types
    (schema mode); otherwise Part 1 fixed columns + inference are used."""
    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration:
        raise BadIO("CSV is empty (header row required)")
    except csv.Error as ex:
        raise BadIO(f"malformed CSV: {ex}")
    header = [h.strip() for h in header]
    if len(set(header)) != len(header):
        raise BadIO("duplicate column names in CSV header")
    required = list(declared) if declared is not None else REQUIRED_COLUMNS
    missing = [c for c in required if c not in header]
    if missing:
        raise BadIO(f"CSV missing required columns: {', '.join(missing)}")
    raw = []
    try:
        for lineno, rec in enumerate(reader, start=2):
            if not rec or all(not f.strip() for f in rec):
                continue
            if len(rec) != len(header):
                raise BadIO(f"CSV line {lineno}: expected {len(header)} fields, got {len(rec)}")
            raw.append(rec)
    except csv.Error as ex:
        raise BadIO(f"malformed CSV: {ex}")

    # determine schema
    schema = {}
    for idx, name in enumerate(header):
        if declared is not None and name in declared:
            schema[name] = declared[name]
        elif declared is None and name == "timestamp":
            schema[name] = TS
        elif declared is None and name in ("price", "quantity"):
            schema[name] = FLOAT
        elif declared is None and name in ("location", "item", "unit", "category"):
            schema[name] = STR
        else:
            vals = [r[idx].strip() for r in raw]
            if vals and all(INT_RE.fullmatch(v) for v in vals):
                schema[name] = INT
            elif vals and all(parse_float(v) is not None for v in vals):
                schema[name] = FLOAT
            else:
                schema[name] = STR

    ts_parse = make_ts_parser(tz, fmt)
    rows = []
    for rec in raw:
        row = {}
        for idx, name in enumerate(header):
            v = rec[idx]
            t = schema[name]
            if t == TS:
                row[name] = ts_parse(v)
            elif t == FLOAT:
                f = parse_float(v.strip())
                if f is None:
                    raise BadIO(f"invalid number {v!r} in column {name!r}")
                row[name] = f
            elif t == INT:
                if not INT_RE.fullmatch(v.strip()):
                    raise BadIO(f"invalid integer {v!r} in column {name!r}")
                row[name] = int(v.strip())
            elif t == BOOL:
                s = v.strip().lower()
                if s not in ("true", "false"):
                    raise BadIO(f"invalid boolean {v!r} in column {name!r}")
                row[name] = s == "true"
            else:
                row[name] = v
        rows.append(row)
    return schema, rows


# ---------------------------------------------------------------- aggregation

def check_finite(v):
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("aggregate produced a non-finite number")
    return v


def compute_agg(fn, values, n_rows):
    if fn == "count":
        return n_rows
    values = [v for v in values if v is not None]
    if not values:
        return None
    n = len(values)
    if fn == "sum":
        return check_finite(sum(values))
    if fn == "min":
        return min(values)
    if fn == "max":
        return max(values)
    if fn == "average":
        s = check_finite(float(sum(values)))
        return check_finite(s / n)
    if fn == "median":
        sv = sorted(values)
        mid = n // 2
        if n % 2:
            return sv[mid]
        return check_finite((sv[mid - 1] + sv[mid]) / 2)
    if fn in ("var", "std"):
        mean = check_finite(float(sum(values)) / n)
        var = check_finite(sum((v - mean) ** 2 for v in values) / n)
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


def run(dsl_text, csv_text, tz, fmt, cli_params=None):
    prog = parse_dsl(dsl_text)
    ts_parse = make_ts_parser(tz, fmt)
    param_types, param_values = resolve_params(prog, cli_params or {}, ts_parse)
    ctx = EvalCtx(param_values, ts_parse=ts_parse)

    declared = None
    schema_calcs = []
    if prog.schema is not None:
        declared = {n: t for n, t, e in prog.schema if e is None}
        schema_calcs = [(n, t, e) for n, t, e in prog.schema if e is not None]
    schema, rows = load_csv(csv_text, tz, fmt, declared)
    for n, t, e in schema_calcs:
        schema[n] = t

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
    for row in rows:
        for n, t, e in schema_calcs:
            row[n] = coerce_declared(evaluate(e, row, ctx), t)
        for name, e, ty, _ in pre_calcs:
            row[name] = coerce_declared(evaluate(e, row, ctx), ty)
    out_rows = []
    for row in rows:
        keep = True
        for st in prog.pipeline:
            if st[0] == "filter":
                if not evaluate(st[1], row, ctx):
                    keep = False
                    break
            else:
                row[st[2]] = evaluate(st[1], row, ctx)
        if keep:
            out_rows.append(row)

    def agg_record(members):
        rec = {}
        for fn, col, alias in sorted(aggs, key=lambda a: a[2]):
            values = [] if col is None else [r[col] for r in members]
            rec[alias] = compute_agg(fn, values, len(members))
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


# ---------------------------------------------------------------- CLI

class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise BadIO(f"invalid arguments: {message}")


def read_text(path, what):
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            return f.read()
    except (OSError, UnicodeDecodeError) as ex:
        raise BadIO(f"cannot read {what} {path!r}: {ex}")


def main(argv=None):
    try:
        ap = ArgParser(prog="mtl.py", add_help=True)
        ap.add_argument("--csv", required=True)
        ap.add_argument("--dsl", required=True)
        ap.add_argument("--out")
        ap.add_argument("--tz", default="UTC")
        ap.add_argument("--timestamp-format", dest="timestamp_format")
        ap.add_argument("--strict", action="store_true")
        ap.add_argument("--param", action="append", default=[])
        args = ap.parse_args(argv)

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
        else:
            dsl_text = read_text(args.dsl, "DSL file")
        csv_text = read_text(args.csv, "CSV file")

        if args.tz.upper() == "UTC":
            tz = timezone.utc
        else:
            try:
                tz = ZoneInfo(args.tz)
            except (ZoneInfoNotFoundError, ValueError, OSError) as ex:
                raise BadIO(f"unknown timezone {args.tz!r}: {ex}")

        result = run(dsl_text, csv_text, tz, args.timestamp_format, cli_params)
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
