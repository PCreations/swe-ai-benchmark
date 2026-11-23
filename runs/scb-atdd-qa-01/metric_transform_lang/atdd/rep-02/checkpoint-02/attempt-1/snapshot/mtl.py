#!/usr/bin/env python3
"""MTL: a tiny metric transformation language over CSV sales events."""
import argparse
import csv
import json
import math
import re
import sys
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------


class MTLError(Exception):
    kind = "runtime_error"
    code = 4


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


# Types
INT, FLOAT, STR, TS, BOOL = "int", "float", "string", "timestamp", "bool"
NUMERIC = (INT, FLOAT)


def kind_of(t):
    return "number" if t in NUMERIC else t


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<num>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
  | (?P<str>'[^']*'|"[^"]*")
  | (?P<id>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|==|!=|<|>|=|&|\||!|\(|\)|,|\[|\]|\*|\+|-|/|:|@|\{|\})
    """,
    re.VERBOSE,
)


class Tok:
    __slots__ = ("type", "value")

    def __init__(self, type_, value):
        self.type = type_
        self.value = value

    def __repr__(self):
        return f"{self.type}:{self.value!r}"


def tokenize(text):
    toks = []
    pos = 0
    while pos < len(text):
        m = TOKEN_RE.match(text, pos)
        if not m:
            raise DSLError(f"unexpected character {text[pos]!r}")
        pos = m.end()
        kind = m.lastgroup
        val = m.group()
        if kind == "ws":
            continue
        if kind == "str":
            inner = val[1:-1]
            if "\\" in inner:
                raise DSLError("escape sequences are not allowed in strings")
            toks.append(Tok("str", inner))
        elif kind == "num":
            if re.fullmatch(r"\d+", val):
                toks.append(Tok("int", int(val)))
            else:
                toks.append(Tok("float", float(val)))
        elif kind == "id":
            toks.append(Tok("id", val))
        else:
            toks.append(Tok("op", val))
    toks.append(Tok("eof", None))
    return toks


# --------------------------------------------------------------------------
# Expression AST
# --------------------------------------------------------------------------

FUNCS = {
    "len": (1, 1), "day": (1, 1), "month": (1, 1), "year": (1, 1), "round": (1, 2),
    "starts_with": (2, 2), "ends_with": (2, 2), "contains": (2, 2),
    "coalesce": (2, 2), "param": (1, 1), "lag": (2, 2), "lead": (2, 2),
}
STR_FUNCS = ("starts_with", "ends_with", "contains")
KEYWORDS = {"true", "false", "in", "as"}
TYPE_NAMES = {"string": STR, "int": INT, "float": FLOAT, "bool": BOOL, "timestamp": TS}


class Lit:
    def __init__(self, value, type_):
        self.value = value
        self.type = type_


class Col:
    def __init__(self, name):
        self.name = name


class Not:
    def __init__(self, e):
        self.e = e


class Neg:
    def __init__(self, e):
        self.e = e


class BinLogic:
    def __init__(self, op, l, r):
        self.op, self.l, self.r = op, l, r


class Arith:
    def __init__(self, op, l, r):
        self.op, self.l, self.r = op, l, r


class Cmp:
    def __init__(self, op, l, r):
        self.op, self.l, self.r = op, l, r


class In:
    def __init__(self, l, r):
        self.l, self.r = l, r


class Call:
    def __init__(self, name, args):
        self.name, self.args = name, args


class Param:
    def __init__(self, name):
        self.name = name


class Cast:
    def __init__(self, e, type_):
        self.e, self.type = e, type_


def walk(e):
    yield e
    for attr in ("e", "l", "r"):
        sub = getattr(e, attr, None)
        if sub is not None and not isinstance(sub, str):
            yield from walk(sub)
    for a in getattr(e, "args", None) or []:
        yield from walk(a)


class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i]

    def next(self):
        t = self.toks[self.i]
        if t.type != "eof":
            self.i += 1
        return t

    def is_op(self, v):
        t = self.peek()
        return t.type == "op" and t.value == v

    def is_id(self, v):
        t = self.peek()
        return t.type == "id" and t.value == v

    def expect_op(self, v):
        t = self.next()
        if t.type != "op" or t.value != v:
            raise DSLError(f"expected '{v}'")
        return t

    def expect_ident(self):
        t = self.next()
        if t.type != "id" or t.value in KEYWORDS:
            raise DSLError("expected identifier")
        return t.value

    def expect_type(self):
        t = self.next()
        if t.type != "id" or t.value not in TYPE_NAMES:
            raise DSLError(f"unknown type {t.value!r}")
        return TYPE_NAMES[t.value]

    def at_end(self):
        return self.peek().type == "eof"

    def expect_end(self):
        if not self.at_end():
            raise DSLError(f"unexpected token {self.peek().value!r}")

    # grammar
    def expr(self):
        left = self.and_expr()
        while self.is_op("|"):
            self.next()
            left = BinLogic("|", left, self.and_expr())
        return left

    def and_expr(self):
        left = self.not_expr()
        while self.is_op("&"):
            self.next()
            left = BinLogic("&", left, self.not_expr())
        return left

    def not_expr(self):
        if self.is_op("!"):
            self.next()
            return Not(self.not_expr())
        return self.cmp_expr()

    def cmp_expr(self):
        left = self.add_expr()
        t = self.peek()
        if t.type == "op" and t.value in ("<", "<=", ">", ">=", "==", "!="):
            self.next()
            return Cmp(t.value, left, self.add_expr())
        if t.type == "id" and t.value == "in":
            self.next()
            return In(left, self.add_expr())
        if t.type == "id" and t.value in STR_FUNCS:
            self.next()
            return Call(t.value, [left, self.add_expr()])
        return left

    def add_expr(self):
        left = self.mul_expr()
        while self.is_op("+") or self.is_op("-"):
            op = self.next().value
            left = Arith(op, left, self.mul_expr())
        return left

    def mul_expr(self):
        left = self.unary()
        while self.is_op("*") or self.is_op("/"):
            op = self.next().value
            left = Arith(op, left, self.unary())
        return left

    def unary(self):
        if self.is_op("-"):
            self.next()
            e = self.unary()
            if isinstance(e, Lit) and e.type in NUMERIC:
                return Lit(-e.value, e.type)
            return Neg(e)
        return self.primary()

    def primary(self):
        t = self.next()
        if t.type == "op" and t.value == "(":
            e = self.expr()
            self.expect_op(")")
            return e
        if t.type == "int":
            return Lit(t.value, INT)
        if t.type == "float":
            return Lit(t.value, FLOAT)
        if t.type == "str":
            return Lit(t.value, STR)
        if t.type == "id":
            if t.value == "true":
                return Lit(True, BOOL)
            if t.value == "false":
                return Lit(False, BOOL)
            if t.value in KEYWORDS:
                raise DSLError(f"unexpected keyword {t.value!r}")
            if self.is_op("("):
                if t.value == "cast":
                    self.next()
                    e = self.expr()
                    if not self.is_id("as"):
                        raise DSLError("cast requires 'as <type>'")
                    self.next()
                    ty = self.expect_type()
                    self.expect_op(")")
                    return Cast(e, ty)
                if t.value not in FUNCS:
                    raise DSLError(f"unknown function {t.value!r}")
                self.next()
                args = []
                if not self.is_op(")"):
                    args.append(self.expr())
                    while self.is_op(","):
                        self.next()
                        args.append(self.expr())
                self.expect_op(")")
                lo, hi = FUNCS[t.value]
                if not lo <= len(args) <= hi:
                    raise DSLError(f"wrong number of arguments to {t.value}")
                if t.value == "param":
                    if not (isinstance(args[0], Lit) and args[0].type == STR):
                        raise DSLError("param() requires a string literal name")
                    return Param(args[0].value)
                return Call(t.value, args)
            return Col(t.value)
        raise DSLError(f"unexpected token {t.value!r}" if t.type != "eof" else "unexpected end of expression")


def parse_expr_text(text):
    p = Parser(tokenize(text))
    e = p.expr()
    p.expect_end()
    return e


# --------------------------------------------------------------------------
# DSL program parsing
# --------------------------------------------------------------------------

AGG_FUNCS = {"average", "median", "sum", "count", "std", "var", "min", "max"}
STATEMENT_KW = ("filter", "apply", "group_by", "window", "aggregate", "calc")


def strip_comment(line):
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "#":
            return line[:i]
    return line


def paren_depth(s):
    depth = 0
    quote = None
    for ch in s:
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
    return depth


def split_statements(lines):
    stmts = []
    for raw in lines:
        line = strip_comment(raw).strip()
        if not line:
            continue
        if stmts:
            prev = stmts[-1]
            first = re.match(r"[A-Za-z_]\w*", line)
            starts_kw = first is not None and first.group() in STATEMENT_KW
            if prev.rstrip().endswith(",") or (paren_depth(prev) > 0 and not starts_kw) or line.startswith(","):
                stmts[-1] = prev + " " + line
                continue
        stmts.append(line)
    return stmts


class SchemaField:
    def __init__(self, name, type_, expr=None):
        self.name, self.type, self.expr = name, type_, expr


class ParamDecl:
    def __init__(self, name, type_, default):
        self.name, self.type, self.default = name, type_, default


class Program:
    def __init__(self):
        self.steps = []  # ("filter", expr) / ("apply", expr, name)
        self.group_by = None
        self.window = None  # seconds
        self.aggs = None  # list of (fn, col or None, alias)
        self.pre_calcs = []  # (name, expr, type)
        self.post_calcs = []  # (name, expr, type)
        self.schema_fields = None  # list of SchemaField (resolved) or None
        self.params = None  # dict name -> ParamDecl, or None (legacy)


def parse_body(lines, prog):
    for stmt in split_statements(lines):
        m = re.match(r"([A-Za-z_]\w*)", stmt)
        if not m:
            raise DSLError(f"invalid statement: {stmt}")
        kw = m.group(1)
        rest = stmt[m.end():]
        if kw == "filter":
            p = Parser(tokenize(rest))
            p.expect_op("(")
            e = p.expr()
            p.expect_op(")")
            p.expect_end()
            prog.steps.append(("filter", e))
        elif kw == "apply":
            p = Parser(tokenize(rest))
            p.expect_op("(")
            e = p.expr()
            p.expect_op(",")
            name = p.expect_ident()
            p.expect_op(")")
            p.expect_end()
            prog.steps.append(("apply", e, name))
        elif kw == "calc":
            p = Parser(tokenize(rest))
            name = p.expect_ident()
            p.expect_op("=")
            e = p.expr()
            p.expect_op(":")
            ty = p.expect_type()
            stage = "pre"
            if p.is_op("@"):
                p.next()
                if p.expect_ident() != "stage":
                    raise DSLError("expected @stage(...)")
                p.expect_op("(")
                stage = p.expect_ident()
                p.expect_op(")")
                if stage not in ("pre", "post_agg"):
                    raise DSLError(f"unknown stage {stage!r}")
            p.expect_end()
            existing = [c[0] for c in prog.pre_calcs + prog.post_calcs]
            if name in existing:
                raise DSLError(f"duplicate calc {name!r}")
            (prog.pre_calcs if stage == "pre" else prog.post_calcs).append((name, e, ty))
        elif kw == "group_by":
            if prog.group_by is not None:
                raise DSLError("multiple group_by statements")
            p = Parser(tokenize(rest))
            p.expect_op("(")

            def gcol():
                t = p.peek()
                if t.type == "str":
                    p.next()
                    if not re.fullmatch(r"[A-Za-z_]\w*", t.value):
                        raise DSLError("invalid group_by column")
                    return t.value
                return p.expect_ident()
            cols = []
            if p.is_op("["):
                p.next()
                cols.append(gcol())
                while p.is_op(","):
                    p.next()
                    cols.append(gcol())
                p.expect_op("]")
            else:
                cols.append(gcol())
            p.expect_op(")")
            p.expect_end()
            if len(set(cols)) != len(cols):
                raise DSLError("duplicate group_by column")
            prog.group_by = cols
        elif kw == "window":
            if prog.window is not None:
                raise DSLError("multiple window statements")
            wm = re.fullmatch(r"\s*\(\s*(\d+)\s*([mhd])\s*\)\s*", rest)
            if not wm:
                raise DSLError(f"invalid window: {stmt}")
            n = int(wm.group(1))
            if n <= 0:
                raise DSLError("window duration must be positive")
            prog.window = n * {"m": 60, "h": 3600, "d": 86400}[wm.group(2)]
        elif kw == "aggregate":
            if prog.aggs is not None:
                raise DSLError("multiple aggregate statements")
            if not rest[:1].isspace():
                raise DSLError("invalid aggregate statement")
            p = Parser(tokenize(rest))
            aggs = []
            while True:
                t = p.next()
                if t.type != "id" or t.value not in AGG_FUNCS:
                    raise DSLError(f"unknown aggregate function {t.value!r}")
                fn = t.value
                p.expect_op("(")
                if p.is_op("*"):
                    p.next()
                    col = None
                    if fn != "count":
                        raise DSLError(f"{fn}(*) is not allowed")
                else:
                    col = p.expect_ident()
                p.expect_op(")")
                t = p.next()
                if t.type != "id" or t.value != "as":
                    raise DSLError("aggregate requires 'as <alias>'")
                alias = p.expect_ident()
                aggs.append((fn, col, alias))
                if p.is_op(","):
                    p.next()
                    continue
                p.expect_end()
                break
            aliases = [a[2] for a in aggs]
            if len(set(aliases)) != len(aliases):
                raise DSLError("duplicate aggregate alias")
            prog.aggs = aggs
        else:
            raise DSLError(f"unknown statement {kw!r}")
    if prog.aggs is None:
        raise DSLError("exactly one aggregate statement is required")
    return prog


IDENT = r"[A-Za-z_]\w*"
SCHEMA_HDR = re.compile(rf"schema\s+({IDENT})(?:\s+extends\s+({IDENT}))?\s*(\{{)?")
PIPE_HDR = re.compile(rf"pipeline\s+({IDENT})\s+using\s+({IDENT})\s*(\{{)?")
PARAMS_HDR = re.compile(r"params\s*(\{)?")


def collect_block(lines, i, has_brace):
    """lines: stripped lines; i: index after header. Returns (body_lines, next_index)."""
    if not has_brace:
        while i < len(lines) and not lines[i]:
            i += 1
        if i >= len(lines) or lines[i] != "{":
            raise DSLError("expected '{'")
        i += 1
    body = []
    depth = 0
    while i < len(lines):
        ln = lines[i]
        if ln == "}" and depth == 0:
            return body, i + 1
        if re.fullmatch(r"params\s*\{?", ln) or ln == "{":
            depth += 1 if ln.endswith("{") else 0
        elif ln == "}":
            depth -= 1
        body.append(ln)
        i += 1
    raise DSLError("unterminated block (missing '}')")


def parse_literal_text(text):
    p = Parser(tokenize(text))
    e = p.unary()
    p.expect_end()
    if not isinstance(e, Lit):
        raise DSLError("parameter default must be a literal")
    return e


def parse_params(lines):
    params = {}
    for ln in lines:
        if not ln:
            continue
        m = re.fullmatch(rf"({IDENT})\s*(?::\s*({IDENT}))?\s*(?:=\s*(.+))?", ln)
        if not m:
            raise DSLError(f"invalid parameter declaration: {ln}")
        name, tname, deftext = m.groups()
        if name in params:
            raise DSLError(f"duplicate parameter {name!r}")
        ty = None
        if tname is not None:
            if tname not in TYPE_NAMES:
                raise DSLError(f"unknown type {tname!r}")
            ty = TYPE_NAMES[tname]
        default = None
        if deftext is not None:
            lit = parse_literal_text(deftext)
            if ty is None:
                ty = lit.type
            if lit.type == ty:
                default = lit.value
            elif ty == FLOAT and lit.type == INT:
                default = float(lit.value)
            elif ty == TS and lit.type == STR:
                default = ("__ts__", lit.value)
            else:
                raise TypeErr(f"default for parameter {name!r} is not {ty}")
        params[name] = ParamDecl(name, ty or STR, default)
    return params


def resolve_schema(name, schemas, seen=()):
    if name not in schemas:
        raise DSLError(f"unknown schema {name!r}")
    if name in seen:
        raise DSLError(f"circular schema inheritance involving {name!r}")
    base, fields = schemas[name]
    out = []
    if base is not None:
        out = list(resolve_schema(base, schemas, seen + (name,)))
    for f in fields:
        idx = next((i for i, g in enumerate(out) if g.name == f.name), None)
        if idx is None:
            out.append(f)
            continue
        old = out[idx]
        if not (old.type == f.type or (old.type == INT and f.type == FLOAT)):
            raise TypeErr(f"illegal override of {f.name!r}: {old.type} -> {f.type}")
        out[idx] = f
    return out


def check_cycles(schemas):
    for name in schemas:
        seen = set()
        cur = name
        while cur is not None:
            if cur in seen:
                raise DSLError(f"circular schema inheritance involving {cur!r}")
            seen.add(cur)
            if cur not in schemas:
                raise DSLError(f"unknown base schema {cur!r}")
            cur = schemas[cur][0]


def parse_program(text):
    raw_lines = text.splitlines()
    lines = [strip_comment(l).strip() for l in raw_lines]
    first = next((l for l in lines if l), "")
    if not re.match(r"(schema|pipeline)\b", first):
        return parse_body(raw_lines, Program())

    schemas = {}
    pipeline = None
    i = 0
    while i < len(lines):
        ln = lines[i]
        if not ln:
            i += 1
            continue
        m = SCHEMA_HDR.fullmatch(ln)
        if m:
            name, base, brace = m.groups()
            if name in schemas:
                raise DSLError(f"duplicate schema {name!r}")
            body, i = collect_block(lines, i + 1, brace is not None)
            fields = []
            for fl in body:
                if not fl:
                    continue
                fm = re.fullmatch(rf"({IDENT})\s*:\s*({IDENT})\s*(?:=\s*(.+))?", fl)
                if not fm:
                    raise DSLError(f"invalid schema field: {fl}")
                fname, tname, etext = fm.groups()
                if tname not in TYPE_NAMES:
                    raise DSLError(f"unknown type {tname!r}")
                if any(f.name == fname for f in fields):
                    raise DSLError(f"duplicate field {fname!r} in schema {name!r}")
                expr = parse_expr_text(etext) if etext is not None else None
                fields.append(SchemaField(fname, TYPE_NAMES[tname], expr))
            schemas[name] = (base, fields)
            continue
        m = PIPE_HDR.fullmatch(ln)
        if m:
            if pipeline is not None:
                raise DSLError("only one pipeline block is allowed")
            pname, using, brace = m.groups()
            body, i = collect_block(lines, i + 1, brace is not None)
            pipeline = (pname, using, body)
            continue
        raise DSLError(f"unexpected statement outside of a block: {ln}")
    if pipeline is None:
        raise DSLError("exactly one pipeline block is required")
    check_cycles(schemas)
    _, using, body = pipeline

    params = {}
    stmt_lines = []
    j = 0
    while j < len(body):
        m = PARAMS_HDR.fullmatch(body[j])
        if m:
            if params:
                raise DSLError("multiple params blocks")
            pbody, j = collect_block(body, j + 1, m.group(1) is not None)
            params = parse_params(pbody) or {}
            continue
        stmt_lines.append(body[j])
        j += 1
    prog = parse_body(stmt_lines, Program())
    prog.params = params
    prog.schema_fields = resolve_schema(using, schemas)
    return prog


# --------------------------------------------------------------------------
# Type checking
# --------------------------------------------------------------------------


class TypeCtx:
    def __init__(self, env, params, stage="pre", unknown=TypeErr):
        self.env = env
        self.params = params  # name -> (type, value)
        self.stage = stage
        self.unknown = unknown


def num_result(a, b):
    return INT if a == INT and b == INT else FLOAT


def typeof(e, schema, ctx=None):
    if ctx is None:
        ctx = TypeCtx(schema, {})
    t = _typeof(e, ctx)
    return t


def _typeof(e, ctx):
    schema = ctx.env
    if isinstance(e, Lit):
        return e.type
    if isinstance(e, Col):
        if e.name not in schema:
            raise ctx.unknown(f"unknown column {e.name!r}")
        return schema[e.name]
    if isinstance(e, Param):
        if e.name not in ctx.params:
            raise DSLError(f"unknown parameter {e.name!r}")
        return ctx.params[e.name][0]
    if isinstance(e, Not):
        if _typeof(e.e, ctx) != BOOL:
            raise TypeErr("'!' requires a boolean operand")
        return BOOL
    if isinstance(e, Neg):
        t = _typeof(e.e, ctx)
        if t not in NUMERIC:
            raise TypeErr("unary '-' requires a number")
        return t
    if isinstance(e, BinLogic):
        if _typeof(e.l, ctx) != BOOL or _typeof(e.r, ctx) != BOOL:
            raise TypeErr(f"'{e.op}' requires boolean operands")
        return BOOL
    if isinstance(e, Arith):
        lt, rt = _typeof(e.l, ctx), _typeof(e.r, ctx)
        if e.op == "+" and lt == STR and rt == STR:
            return STR
        if lt not in NUMERIC or rt not in NUMERIC:
            raise TypeErr(f"'{e.op}' requires numeric operands")
        if e.op == "/":
            return FLOAT
        return num_result(lt, rt)
    if isinstance(e, Cmp):
        lt, rt = _typeof(e.l, ctx), _typeof(e.r, ctx)
        if kind_of(lt) != kind_of(rt):
            raise TypeErr(f"cannot compare {lt} with {rt}")
        if lt == BOOL and e.op not in ("==", "!="):
            raise TypeErr("booleans only support == and !=")
        return BOOL
    if isinstance(e, In):
        if not (isinstance(e.l, Lit) and e.l.type == STR):
            raise TypeErr("'in' requires a string literal on the left")
        if not isinstance(e.r, Col) or _typeof(e.r, ctx) != STR:
            raise TypeErr("'in' requires a string column on the right")
        return BOOL
    if isinstance(e, Cast):
        src = _typeof(e.e, ctx)
        dst = e.type
        ok = (src == dst or dst == STR or (src in NUMERIC and dst in NUMERIC)
              or src == STR or (src == BOOL and dst in NUMERIC))
        if not ok or (src == STR and dst not in (STR, INT, FLOAT, BOOL, TS)):
            raise TypeErr(f"cannot cast {src} to {dst}")
        return dst
    if isinstance(e, Call):
        if e.name in ("lag", "lead"):
            if ctx.stage != "post_agg":
                raise DSLError(f"{e.name} is only allowed in @stage(post_agg) calcs")
            k = e.args[1]
            if isinstance(k, Lit):
                if k.type != INT or k.value <= 0:
                    raise DSLError(f"{e.name} offset must be a positive integer")
            elif isinstance(k, Param):
                if _typeof(k, ctx) != INT:
                    raise TypeErr(f"{e.name} offset parameter must be int")
            else:
                raise DSLError(f"{e.name} offset must be an integer literal or int param")
            return _typeof(e.args[0], ctx)
        ats = [_typeof(a, ctx) for a in e.args]
        if e.name == "len":
            if ats[0] != STR:
                raise TypeErr("len requires a string")
            return INT
        if e.name in ("day", "month", "year"):
            if ats[0] != TS:
                raise TypeErr(f"{e.name} requires a timestamp")
            return INT
        if e.name == "round":
            if ats[0] not in NUMERIC:
                raise TypeErr("round requires a number")
            if len(ats) > 1 and ats[1] != INT:
                raise TypeErr("round digits must be an integer")
            return FLOAT
        if e.name in STR_FUNCS:
            if ats[0] != STR or ats[1] != STR:
                raise TypeErr(f"{e.name} requires string arguments")
            return BOOL
        if e.name == "coalesce":
            a, b = ats
            if a == b:
                return a
            if a in NUMERIC and b in NUMERIC:
                return FLOAT
            raise TypeErr("coalesce arguments must have the same type")
    raise TypeErr("invalid expression")


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------


def round_half_away(x, digits):
    if not math.isfinite(x):
        raise RuntimeErr("round of non-finite value")
    try:
        q = Decimal(1).scaleb(-digits)
        r = Decimal(repr(float(x))).quantize(q, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise RuntimeErr("round failed")
    return float(r)


CMP_OPS = {
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
}


class EvalCtx:
    def __init__(self, params=None, rows=None, idx=0):
        self.params = params or {}
        self.rows = rows
        self.idx = idx


EMPTY_CTX = EvalCtx()


def check_finite(v):
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("arithmetic produced a non-finite value")
    return v


def do_cast(v, dst):
    if v is None:
        return None
    try:
        if dst == STR:
            if isinstance(v, bool):
                return "true" if v else "false"
            if isinstance(v, datetime):
                return v.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            return str(v)
        if dst == INT:
            if isinstance(v, str):
                s = v.strip()
                if INT_RE.fullmatch(s):
                    return int(s)
                if FLOAT_RE.fullmatch(s):
                    return int(float(s))
                raise RuntimeErr(f"cannot cast {v!r} to int")
            if isinstance(v, float) and not math.isfinite(v):
                raise RuntimeErr("cannot cast non-finite value to int")
            return int(v)
        if dst == FLOAT:
            if isinstance(v, str):
                s = v.strip()
                if not FLOAT_RE.fullmatch(s):
                    raise RuntimeErr(f"cannot cast {v!r} to float")
                return check_finite(float(s))
            return float(v)
        if dst == BOOL:
            if isinstance(v, str):
                s = v.strip().lower()
                if s not in ("true", "false"):
                    raise RuntimeErr(f"cannot cast {v!r} to bool")
                return s == "true"
            return bool(v)
        if dst == TS:
            if isinstance(v, str):
                try:
                    return parse_timestamp(v, timezone.utc, None)
                except TypeErr as ex:
                    raise RuntimeErr(str(ex))
            return v
    except (ValueError, OverflowError) as ex:
        raise RuntimeErr(f"cast failed: {ex}")
    return v


def evaluate(e, row, ctx=EMPTY_CTX):
    if isinstance(e, Lit):
        return e.value
    if isinstance(e, Col):
        return row[e.name]
    if isinstance(e, Param):
        return ctx.params[e.name][1]
    if isinstance(e, Not):
        return not evaluate(e.e, row, ctx)
    if isinstance(e, Neg):
        v = evaluate(e.e, row, ctx)
        return None if v is None else -v
    if isinstance(e, BinLogic):
        if e.op == "&":
            return evaluate(e.l, row, ctx) and evaluate(e.r, row, ctx)
        return evaluate(e.l, row, ctx) or evaluate(e.r, row, ctx)
    if isinstance(e, Arith):
        a, b = evaluate(e.l, row, ctx), evaluate(e.r, row, ctx)
        if a is None or b is None:
            return None
        try:
            if e.op == "+":
                return check_finite(a + b)
            if e.op == "-":
                return check_finite(a - b)
            if e.op == "*":
                return check_finite(a * b)
            if b == 0:
                raise RuntimeErr("division by zero")
            return check_finite(a / b)
        except OverflowError:
            raise RuntimeErr("arithmetic overflow")
    if isinstance(e, Cmp):
        a, b = evaluate(e.l, row, ctx), evaluate(e.r, row, ctx)
        if a is None or b is None:
            return False
        return CMP_OPS[e.op](a, b)
    if isinstance(e, In):
        v = evaluate(e.r, row, ctx)
        return v is not None and e.l.value in v
    if isinstance(e, Cast):
        return do_cast(evaluate(e.e, row, ctx), e.type)
    if isinstance(e, Call):
        if e.name in ("lag", "lead"):
            k = evaluate(e.args[1], row, ctx)
            if not isinstance(k, int) or k <= 0:
                raise RuntimeErr(f"{e.name} offset must be a positive integer")
            j = ctx.idx - k if e.name == "lag" else ctx.idx + k
            if ctx.rows is None or j < 0 or j >= len(ctx.rows):
                return None
            return evaluate(e.args[0], ctx.rows[j], EvalCtx(ctx.params, ctx.rows, j))
        if e.name == "coalesce":
            a = evaluate(e.args[0], row, ctx)
            if a is not None and not (isinstance(a, float) and not math.isfinite(a)):
                return a
            return evaluate(e.args[1], row, ctx)
        args = [evaluate(a, row, ctx) for a in e.args]
        if e.name in STR_FUNCS:
            if args[0] is None or args[1] is None:
                return False
            if e.name == "starts_with":
                return args[0].startswith(args[1])
            if e.name == "ends_with":
                return args[0].endswith(args[1])
            return args[1] in args[0]
        if args[0] is None:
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
    raise RuntimeErr("invalid expression")


# --------------------------------------------------------------------------
# CSV loading
# --------------------------------------------------------------------------

BASE_TYPES = {
    "timestamp": TS,
    "location": STR,
    "item": STR,
    "price": FLOAT,
    "quantity": FLOAT,
    "unit": STR,
    "category": STR,
}

INT_RE = re.compile(r"[+-]?\d+")
FLOAT_RE = re.compile(r"[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?")


def load_tz(name):
    if name.upper() in ("UTC", "Z"):
        return timezone.utc
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        raise IOErr(f"unknown timezone {name!r}")


def parse_timestamp(s, tz, fmt):
    s = s.strip()
    try:
        if fmt:
            dt = datetime.strptime(s, fmt)
        else:
            if s.endswith("z") or s.endswith("Z"):
                s = s[:-1] + "+00:00"
            dt = datetime.fromisoformat(s)
    except ValueError:
        raise TypeErr(f"invalid timestamp {s!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc)


def parse_float(s, col):
    t = s.strip()
    if not FLOAT_RE.fullmatch(t):
        raise TypeErr(f"invalid number {s!r} in column {col!r}")
    v = float(t)
    if not math.isfinite(v):
        raise RuntimeErr(f"non-finite number in column {col!r}")
    return v


def load_csv(path, tz, fmt, declared=None):
    if declared is None:
        declared = BASE_TYPES
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            try:
                header = next(reader)
            except StopIteration:
                raise IOErr("CSV file is empty (header row required)")
            raw_rows = [r for r in reader if r and any(c.strip() for c in r)]
    except IOErr:
        raise
    except (OSError, UnicodeDecodeError, csv.Error) as ex:
        raise IOErr(f"cannot read CSV {path!r}: {ex}")
    header = [h.strip() for h in header]
    if len(set(header)) != len(header):
        raise IOErr("duplicate column names in CSV header")
    missing = [c for c in declared if c not in header]
    if missing:
        raise IOErr(f"missing required columns: {', '.join(missing)}")
    for i, r in enumerate(raw_rows):
        if len(r) != len(header):
            raise IOErr(f"row {i + 2} has {len(r)} fields, expected {len(header)}")

    schema = {}
    for idx, col in enumerate(header):
        if col in declared:
            schema[col] = declared[col]
            continue
        vals = [r[idx].strip() for r in raw_rows]
        if vals and all(INT_RE.fullmatch(v) for v in vals):
            schema[col] = INT
        elif vals and all(FLOAT_RE.fullmatch(v) for v in vals):
            schema[col] = FLOAT
        elif vals and all(v.lower() in ("true", "false") for v in vals):
            schema[col] = BOOL
        else:
            schema[col] = STR

    rows = []
    for r in raw_rows:
        row = {}
        for idx, col in enumerate(header):
            v = r[idx]
            t = schema[col]
            if t == TS:
                row[col] = parse_timestamp(v, tz, fmt)
            elif t == FLOAT:
                row[col] = parse_float(v, col)
            elif t == INT:
                if not INT_RE.fullmatch(v.strip()):
                    raise TypeErr(f"invalid integer {v!r} in column {col!r}")
                row[col] = int(v.strip())
            elif t == BOOL:
                if v.strip().lower() not in ("true", "false"):
                    raise TypeErr(f"invalid boolean {v!r} in column {col!r}")
                row[col] = v.strip().lower() == "true"
            else:
                row[col] = v
        rows.append(row)
    return schema, rows


# --------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------


def finite(v):
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("aggregate produced a non-finite value")
    return v


def compute_agg(fn, col, rows):
    if fn == "count":
        if col is None:
            return len(rows)
        return sum(1 for r in rows if r[col] is not None)
    vals = [r[col] for r in rows if r[col] is not None]
    if not vals:
        return None
    n = len(vals)
    try:
        if fn == "sum":
            if all(isinstance(v, int) for v in vals):
                return sum(vals)
            return finite(math.fsum(vals))
        if fn == "min":
            return finite(min(vals))
        if fn == "max":
            return finite(max(vals))
        if fn == "average":
            return finite(math.fsum(vals) / n)
        if fn == "median":
            s = sorted(vals)
            mid = n // 2
            if n % 2:
                return finite(float(s[mid]) if isinstance(s[mid], float) else s[mid])
            return finite((s[mid - 1] + s[mid]) / 2)
        if fn in ("var", "std"):
            mean = finite(math.fsum(vals) / n)
            var = finite(math.fsum((v - mean) ** 2 for v in vals) / n)
            return var if fn == "var" else finite(math.sqrt(var))
    except (OverflowError, ValueError, ZeroDivisionError) as ex:
        raise RuntimeErr(f"error computing {fn}: {ex}")
    raise RuntimeErr(f"unknown aggregate {fn}")


def iso_utc(epoch_seconds):
    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def json_value(v):
    if isinstance(v, datetime):
        return v.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("non-finite value in output")
    return v


def sort_key(v):
    if v is None:
        return (0, 0)
    if isinstance(v, datetime):
        return (1, v.timestamp())
    if isinstance(v, bool):
        return (1, int(v))
    return (1, v)


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------


def agg_type(fn, col_type):
    if fn == "count":
        return INT
    if fn in ("sum", "min", "max"):
        return col_type
    return FLOAT


def coerce_declared(v, ty):
    if ty == FLOAT and isinstance(v, int) and not isinstance(v, bool):
        return float(v)
    return v


def check_calc_type(name, inferred, declared):
    if inferred == declared or (inferred == INT and declared == FLOAT):
        return
    raise TypeErr(f"calc {name!r} declared {declared} but expression is {inferred}")


def resolve_params(prog, cli_params, tz):
    """Returns dict name -> (type, value)."""
    out = {}
    if prog.params is None:
        for k, v in cli_params.items():
            out[k] = (STR, v)
        return out
    for name, decl in prog.params.items():
        if name in cli_params:
            out[name] = (decl.type, parse_param_value(name, cli_params[name], decl.type, tz))
        elif decl.default is not None:
            d = decl.default
            if isinstance(d, tuple) and d and d[0] == "__ts__":
                d = parse_param_value(name, d[1], TS, tz)
            out[name] = (decl.type, d)
        else:
            raise DSLError(f"parameter {name!r} has no default and was not provided")
    return out


def parse_param_value(name, text, ty, tz):
    s = text.strip()
    if ty == STR:
        return text
    if ty == INT:
        if not INT_RE.fullmatch(s):
            raise TypeErr(f"parameter {name!r} expects int, got {text!r}")
        return int(s)
    if ty == FLOAT:
        if not FLOAT_RE.fullmatch(s) or not math.isfinite(float(s)):
            raise TypeErr(f"parameter {name!r} expects float, got {text!r}")
        return float(s)
    if ty == BOOL:
        if s.lower() not in ("true", "false"):
            raise TypeErr(f"parameter {name!r} expects bool, got {text!r}")
        return s.lower() == "true"
    if ty == TS:
        return parse_timestamp(s, tz, None)
    return text


def run(prog, schema, rows, params=None):
    params = params or {}
    schema = dict(schema)
    ectx = EvalCtx(params)

    # schema-level calcs (in declaration order)
    schema_calcs = []
    for f in prog.schema_fields or []:
        if f.expr is None:
            continue
        t = typeof(f.expr, None, TypeCtx(schema, params, "pre", DSLError))
        check_calc_type(f.name, t, f.type)
        schema[f.name] = f.type
        schema_calcs.append((f.name, f.expr, f.type))
    # pipeline pre calcs
    for name, e, ty in prog.pre_calcs:
        if name in schema:
            raise DSLError(f"calc {name!r} collides with an existing field")
        t = typeof(e, None, TypeCtx(schema, params, "pre", DSLError))
        check_calc_type(name, t, ty)
        schema[name] = ty
    all_pre = schema_calcs + list(prog.pre_calcs)

    # type-check pipeline
    for step in prog.steps:
        tctx = TypeCtx(schema, params)
        if step[0] == "filter":
            if typeof(step[1], None, tctx) != BOOL:
                raise TypeErr("filter expression must be boolean")
        else:
            t = typeof(step[1], None, tctx)
            schema[step[2]] = t
    gb = prog.group_by or []
    for c in gb:
        if c not in schema:
            raise TypeErr(f"unknown group_by column {c!r}")
    post_env = {}
    if prog.window is not None:
        post_env["window_start"] = TS
        post_env["window_end"] = TS
    for c in gb:
        post_env[c] = schema[c]
    for fn, col, alias in prog.aggs:
        if col is None:
            post_env[alias] = INT
            continue
        if col not in schema:
            raise TypeErr(f"unknown column {col!r} in aggregate")
        if schema[col] not in NUMERIC:
            raise TypeErr(f"{fn}({col}) requires a numeric column")
        post_env[alias] = agg_type(fn, schema[col])
    for fn, col, alias in prog.aggs:
        if alias in gb or alias in ("window_start", "window_end") and prog.window is not None:
            raise DSLError(f"aggregate alias {alias!r} collides with a key")
    for name, e, ty in prog.post_calcs:
        if name in post_env:
            raise DSLError(f"calc {name!r} collides with an existing output key")
        t = typeof(e, None, TypeCtx(post_env, params, "post_agg", TypeErr))
        check_calc_type(name, t, ty)
        post_env[name] = ty

    # materialize pre calcs
    if all_pre:
        new = []
        for r in rows:
            r = dict(r)
            for name, e, ty in all_pre:
                r[name] = coerce_declared(evaluate(e, r, ectx), ty)
            new.append(r)
        rows = new

    # execute pipeline
    for step in prog.steps:
        if step[0] == "filter":
            rows = [r for r in rows if evaluate(step[1], r, ectx) is True]
        else:
            new = []
            for r in rows:
                r = dict(r)
                r[step[2]] = evaluate(step[1], r, ectx)
                new.append(r)
            rows = new

    aggs_sorted = sorted(prog.aggs, key=lambda a: a[2])

    def agg_obj(group_rows):
        return {alias: compute_agg(fn, col, group_rows) for fn, col, alias in aggs_sorted}

    if not gb and prog.window is None:
        out = [agg_obj(rows)]
    else:
        groups = {}
        for r in rows:
            if prog.window is not None:
                ts = r["timestamp"]
                if not isinstance(ts, datetime):
                    raise TypeErr("window requires a timestamp column")
                epoch = int(ts.timestamp() // 1)
                wstart = (epoch // prog.window) * prog.window
            else:
                wstart = None
            key = (wstart, tuple(r[c] for c in gb))
            groups.setdefault(key, []).append(r)

        def full_key(k):
            return (k[0] if k[0] is not None else 0, tuple(sort_key(v) for v in k[1]))

        out = []
        for key in sorted(groups, key=full_key):
            obj = {}
            if prog.window is not None:
                obj["window_start"] = datetime.fromtimestamp(key[0], tz=timezone.utc)
                obj["window_end"] = datetime.fromtimestamp(key[0] + prog.window, tz=timezone.utc)
            for c, v in zip(gb, key[1]):
                obj[c] = v
            obj.update(agg_obj(groups[key]))
            out.append(obj)

    # post-aggregation calcs, column by column in declaration order
    post_sorted = sorted(prog.post_calcs, key=lambda c: c[0])
    for name, e, ty in prog.post_calcs:
        vals = [coerce_declared(evaluate(e, o, EvalCtx(params, out, i)), ty) for i, o in enumerate(out)]
        for o, v in zip(out, vals):
            o[name] = v
    result = []
    for o in out:
        ordered = {}
        for k in o:
            if k not in post_env or not any(k == c[0] for c in prog.post_calcs):
                ordered[k] = json_value(o[k])
        for name, _, _ in post_sorted:
            ordered[name] = json_value(o[name])
        result.append(ordered)

    if not gb and prog.window is None:
        return result[0]
    return result


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise IOErr(f"invalid arguments: {message}")


def main(argv=None):
    ap = ArgParser(prog="mtl.py", add_help=True)
    ap.add_argument("--csv", required=True)
    ap.add_argument("--dsl", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--tz", default="UTC")
    ap.add_argument("--timestamp-format", default=None)
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--param", action="append", default=[])
    try:
        args = ap.parse_args(argv)
        cli_params = {}
        for p in args.param:
            if "=" not in p:
                raise IOErr(f"invalid --param {p!r} (expected key=value)")
            k, v = p.split("=", 1)
            k = k.strip()
            if not re.fullmatch(IDENT, k):
                raise IOErr(f"invalid --param name {k!r}")
            cli_params[k] = v
        if args.dsl == "-":
            try:
                dsl_text = sys.stdin.read()
            except (OSError, UnicodeDecodeError) as ex:
                raise IOErr(f"cannot read DSL from stdin: {ex}")
        else:
            try:
                with open(args.dsl, encoding="utf-8") as f:
                    dsl_text = f.read()
            except (OSError, UnicodeDecodeError) as ex:
                raise IOErr(f"cannot read DSL {args.dsl!r}: {ex}")
        prog = parse_program(dsl_text)
        tz = load_tz(args.tz)
        params = resolve_params(prog, cli_params, tz)
        for e in iter_exprs(prog):
            for node in walk(e):
                if isinstance(node, Param) and node.name not in params:
                    raise DSLError(f"unknown parameter {node.name!r}")
        declared = None
        if prog.schema_fields is not None:
            declared = {f.name: f.type for f in prog.schema_fields if f.expr is None}
        schema, rows = load_csv(args.csv, tz, args.timestamp_format, declared)
        result = run(prog, schema, rows, params)
        try:
            text = json.dumps(result, ensure_ascii=False, allow_nan=False)
        except ValueError as ex:
            raise RuntimeErr(f"non-finite value in output: {ex}")
        if args.out and args.out != "-":
            try:
                with open(args.out, "w", encoding="utf-8") as f:
                    f.write(text + "\n")
            except OSError as ex:
                raise IOErr(f"cannot write output {args.out!r}: {ex}")
        else:
            sys.stdout.write(text + "\n")
        return 0
    except MTLError as ex:
        msg = " ".join(str(ex).split())
        sys.stderr.write(f"ERROR:{ex.kind}:{msg}\n")
        return ex.code
    except RecursionError:
        sys.stderr.write("ERROR:bad_dsl:expression too deeply nested\n")
        return 1
    except Exception as ex:  # pragma: no cover - safety net
        msg = " ".join(str(ex).split())
        sys.stderr.write(f"ERROR:runtime_error:{msg}\n")
        return 4


def iter_exprs(prog):
    for f in prog.schema_fields or []:
        if f.expr is not None:
            yield f.expr
    for c in prog.pre_calcs + prog.post_calcs:
        yield c[1]
    for s in prog.steps:
        yield s[1]


if __name__ == "__main__":
    sys.exit(main())
