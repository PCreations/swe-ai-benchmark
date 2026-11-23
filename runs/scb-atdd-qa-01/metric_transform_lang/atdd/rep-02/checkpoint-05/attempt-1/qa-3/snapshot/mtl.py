#!/usr/bin/env python3
"""MTL: a tiny metric transformation language over CSV sales events."""
import argparse
import csv
import glob as globmod
import gzip
import hashlib
import os
import json
import math
import re
import shutil
import sys
import time
import uuid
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


class ConfigErr(MTLError):
    kind = "config_error"
    code = 5


class TypeErr(MTLError):
    kind = "type_error"
    code = 2


class IOErr(MTLError):
    kind = "bad_io"
    code = 3


class RuntimeErr(MTLError):
    kind = "runtime_error"
    code = 4


class ArtifactErr(MTLError):
    kind = "artifact_error"
    code = 6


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
  | (?P<id>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)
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
        self.schemas = {}
        self.multi = None  # MultiSpec when the pipeline uses sources/joins
        self.name = "default"  # pipeline name (legacy programs: "default")
        self.using = None  # schema name


def parse_body(lines, prog, require_agg=True):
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
    if prog.aggs is None and require_agg:
        raise DSLError("exactly one aggregate statement is required")
    return prog


IDENT = r"[A-Za-z_]\w*"
SCHEMA_HDR = re.compile(rf"schema\s+({IDENT})(?:\s+extends\s+({IDENT}))?\s*(\{{)?")
PIPE_HDR = re.compile(rf"pipeline\s+({IDENT})\s+using\s+({IDENT})\s*(\{{)?")
PARAMS_HDR = re.compile(r"params\s*(\{)?")


def brace_delta(s, chars="{}"):
    depth = 0
    quote = None
    for ch in s:
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch in chars[: len(chars) // 2]:
            depth += 1
        elif ch in chars[len(chars) // 2:]:
            depth -= 1
    return depth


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
        if ln == "{":
            depth += 1
        elif ln == "}":
            depth -= 1
        else:
            depth += brace_delta(ln)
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


INLINE_HDR = re.compile(
    rf"((?:schema\s+{IDENT}(?:\s+extends\s+{IDENT})?|pipeline\s+{IDENT}\s+using\s+{IDENT}"
    rf"|params)\s*\{{)\s*(\S.*)")


def _split_top_commas(s):
    parts, depth, quote, cur = [], 0, None, ""
    for ch in s:
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch in ",;" and depth == 0:
            parts.append(cur.strip())
            cur = ""
            continue
        cur += ch
    parts.append(cur.strip())
    return [x for x in parts if x]


def _split_inline_blocks(lines):
    """Allow block headers with inline content and closing braces at the end
    of a content line, e.g. ``pipeline P using S { aggregate count(*) as n }``
    or ``schema S { a: int, b: string }``."""
    out = []
    stack = []  # kinds of open top-level structural blocks: 'schema' / 'params' / 'other'

    def emit_content(ln):
        if stack and stack[-1] in ("schema", "params") and ln != "}":
            out.extend(_split_top_commas(ln))
        else:
            out.append(ln)

    def handle(ln):
        if not ln:
            out.append(ln)
            return
        m = INLINE_HDR.fullmatch(ln)
        if m:
            hdr, rest = m.group(1), m.group(2)
            out.append(hdr)
            stack.append(hdr.split()[0] if hdr.split()[0] in ("schema", "params") else "other")
            handle(rest)
            return
        m2 = re.fullmatch(r"(schema|pipeline|params)\b.*\{", ln)
        if m2:
            out.append(ln)
            stack.append(m2.group(1) if m2.group(1) in ("schema", "params") else "other")
            return
        if ln == "}":
            out.append(ln)
            if stack:
                stack.pop()
            return
        d = brace_delta(ln)
        if d < 0 and ln.endswith("}") and stack:
            inner = ln[:-1].strip()
            if inner:
                handle(inner)
            out.append("}")
            stack.pop()
            return
        if d > 0:
            stack.append("other")
        emit_content(ln)

    for ln in lines:
        handle(ln)
    return out


def parse_program(text):
    raw_lines = text.splitlines()
    lines = [strip_comment(l).strip() for l in raw_lines]
    first = next((l for l in lines if l), "")
    if not re.match(r"(schema|pipeline)\b", first):
        return parse_body(raw_lines, Program())
    lines = _split_inline_blocks(lines)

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
            if base is not None and base not in schemas:
                if base == name:
                    raise DSLError(f"schema {name!r} cannot extend itself")
                raise DSLError(
                    f"schema {name!r} extends {base!r}, which is not declared before it")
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
    pname, using, body = pipeline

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
    multi, stmt_lines = extract_multi(stmt_lines)
    prog = parse_body(stmt_lines, Program())
    prog.params = params
    prog.schemas = schemas
    prog.multi = multi
    prog.schema_fields = resolve_schema(using, schemas)
    prog.name = pname
    prog.using = using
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
        v = evaluate(e.e, row, ctx)
        return None if v is None else (not v)
    if isinstance(e, Neg):
        v = evaluate(e.e, row, ctx)
        return None if v is None else -v
    if isinstance(e, BinLogic):
        a = evaluate(e.l, row, ctx)
        if e.op == "&":
            if a is False:
                return False
            b = evaluate(e.r, row, ctx)
            if b is False:
                return False
            return None if (a is None or b is None) else True
        if a is True:
            return True
        b = evaluate(e.r, row, ctx)
        if b is True:
            return True
        return None if (a is None or b is None) else False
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
            return None
        return CMP_OPS[e.op](a, b)
    if isinstance(e, In):
        v = evaluate(e.r, row, ctx)
        return None if v is None else e.l.value in v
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
                return None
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


# --------------------------------------------------------------------------
# Input discovery & loading (CSV / TSV / gz / Parquet)
# --------------------------------------------------------------------------

META = "\x00meta"  # private per-row key: (file, line, row_index)

DEFAULT_NULLS = ("null", "NULL", "NaN")
GLOB_CHARS = set("*?[")


class BadRecord(Exception):
    def __init__(self, cls, message, column=None, value=None):
        super().__init__(message)
        self.cls = cls
        self.message = message
        self.column = column
        self.value = value


STRICT_ERRORS = {
    "PARSE_TYPE_MISMATCH": TypeErr,
    "TIMESTAMP_PARSE_ERROR": TypeErr,
    "TYPE_ERROR": TypeErr,
    "MISSING_REQUIRED_FIELD": TypeErr,
    "PARQUET_TYPE_MISMATCH": TypeErr,
    "RUNTIME_ERROR": RuntimeErr,
}


class BadSink:
    """Collects rejected rows; raises immediately in strict mode."""

    def __init__(self, strict):
        self.strict = strict
        self.records = []

    def add(self, meta, cls, message, column=None, value=None):
        file, line, idx = meta
        rec = {
            "file": file,
            "line": line,
            "row_index": idx,
            "error_type": cls,
            "message": message,
            "context": {"column": column, "value": value},
        }
        self.records.append(rec)
        if self.strict:
            loc = f"{file}:{line}" if line is not None else f"{file} row {idx}"
            raise STRICT_ERRORS.get(cls, RuntimeErr)(f"{loc}: {message}")

    def sorted_records(self):
        return sorted(self.records, key=lambda r: (r["file"], r["row_index"]))


def detect_format(path, forced):
    name = os.path.basename(path).lower()
    gz = name.endswith(".gz")
    base = name[:-3] if gz else name
    if base.endswith(".csv"):
        return "csv", gz
    if base.endswith(".tsv"):
        return "tsv", gz
    if base.endswith(".parquet") and not gz:
        return "parquet", False
    if forced and forced != "auto":
        if forced == "parquet" and gz:
            return None, gz
        return forced, gz
    if os.path.isfile(path) and path in _EXPLICIT_FILES:
        return _sniff_format(path, gz)
    return None, gz


# Files named explicitly on the command line / in the config (not discovered
# via directory walks or globs).  With --format auto and an unrecognised
# extension their format is sniffed from content (checkpoint 1 accepted any
# explicitly named file as CSV).
_EXPLICIT_FILES = set()


def _sniff_format(path, gz):
    try:
        if gz:
            with gzip.open(_real(path), "rb") as fh:
                head = fh.read(4096)
        else:
            with open(_real(path), "rb") as fh:
                head = fh.read(4096)
    except OSError:
        return "csv", gz
    if head[:4] == b"PAR1" and not gz:
        return "parquet", False
    first = head.split(b"\n", 1)[0]
    if b"\t" in first and b"," not in first:
        return "tsv", gz
    return "csv", gz


def is_supported(path, forced):
    return detect_format(path, forced)[0] is not None


def _walk_dir(d, recursive):
    out = []
    if recursive:
        for root, dirs, files in os.walk(d):
            dirs.sort()
            for f in files:
                out.append(os.path.join(root, f))
    else:
        for f in os.listdir(d):
            p = os.path.join(d, f)
            if os.path.isfile(p):
                out.append(p)
    return out


def resolve_inputs(specs, recursive, forced):
    found = {}

    def add(p, explicit):
        if not explicit and detect_format(p, "auto")[0] is None:
            name = os.path.basename(p)
            if forced in (None, "auto") or "." in name.lstrip("."):
                return
        real = os.path.realpath(p)
        ap_ = os.path.abspath(p)
        if real not in found or ap_ < found[real]:
            found[real] = ap_

    for spec in specs:
        if os.path.isdir(spec):
            for p in _walk_dir(spec, recursive):
                add(p, False)
        elif os.path.isfile(spec):
            _EXPLICIT_FILES.add(os.path.abspath(spec))
            add(spec, True)
        elif GLOB_CHARS & set(spec):
            # a glob matching nothing contributes nothing to the union
            matches = sorted(globmod.glob(spec, recursive=True))
            for m in matches:
                if os.path.isdir(m):
                    if "**" not in spec:
                        for p in _walk_dir(m, recursive):
                            add(p, False)
                elif os.path.isfile(m):
                    # glob matches are filtered like directory entries:
                    # files with unsupported extensions are skipped
                    add(m, False)
        else:
            raise IOErr(f"input not found: {spec!r}")
    files = sorted(found.values())
    if not files:
        raise IOErr("no input files found")
    for f in files:
        if detect_format(f, forced)[0] is None:
            raise IOErr(f"cannot determine format of {f!r} (use --format)")
    return files


def read_text_file(path, fmt, gz):
    """Returns (header, [(line_no, fields)])."""
    delim = "\t" if fmt == "tsv" else ","
    try:
        if gz:
            raw = gzip.open(_real(path), "rt", encoding="utf-8-sig", newline="")
        else:
            raw = open(_real(path), encoding="utf-8-sig", newline="")
        with raw as f:
            reader = csv.reader(f, delimiter=delim, quotechar='"', doublequote=True)
            try:
                header = next(reader)
            except StopIteration:
                # a completely empty file holds no rows: contributes nothing
                return None, []
            records = []
            prev_end = reader.line_num
            for r in reader:
                start = prev_end + 1
                prev_end = reader.line_num
                if not r or not any(c.strip() for c in r):
                    continue
                records.append((start, r))
    except IOErr:
        raise
    except (OSError, UnicodeDecodeError, csv.Error, EOFError, gzip.BadGzipFile) as ex:
        raise IOErr(f"cannot read {path!r}: {ex}")
    header = [h.strip() for h in header]
    if len(set(header)) != len(header):
        raise IOErr(f"duplicate column names in header of {path!r}")
    return header, records


def read_parquet_file(path, tz):
    """Returns (columns {name: arrow_type_kind}, [(row_index, {name: value})])."""
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        raise IOErr("reading Parquet requires the 'pyarrow' package")
    try:
        table = pq.read_table(_real(path))
    except Exception as ex:
        raise IOErr(f"cannot read Parquet {path!r}: {ex}")
    kinds = {}
    cols = {}
    for name in table.column_names:
        col = table.column(name)
        t = col.type
        if pa.types.is_timestamp(t):
            kind = "timestamp"
            col = col.cast(pa.timestamp("us", tz=t.tz), safe=False)
            vals = col.to_pylist()
            conv = []
            for v in vals:
                if v is not None:
                    if v.tzinfo is None:
                        v = v.replace(tzinfo=tz)
                    v = v.astimezone(timezone.utc)
                conv.append(v)
            vals = conv
        else:
            if pa.types.is_boolean(t):
                kind = "bool"
            elif pa.types.is_integer(t):
                kind = "int"
            elif pa.types.is_floating(t) or pa.types.is_decimal(t):
                kind = "float"
            elif pa.types.is_string(t) or pa.types.is_large_string(t):
                kind = "string"
            elif pa.types.is_binary(t) or pa.types.is_large_binary(t):
                kind = "binary"
            else:
                kind = str(t)
            try:
                vals = col.to_pylist()
            except Exception as ex:
                raise IOErr(f"cannot read column {name!r} of {path!r}: {ex}")
        kinds[name] = kind
        cols[name] = vals
    n = table.num_rows
    names = table.column_names
    rows = [(i, {c: cols[c][i] for c in names}) for i in range(n)]
    return kinds, rows


def convert_text(v, ty, col, tz, fmt):
    s = v.strip()
    if ty == STR:
        return v
    if ty == TS:
        try:
            return parse_timestamp(v, tz, fmt)
        except TypeErr as ex:
            raise BadRecord("TIMESTAMP_PARSE_ERROR", str(ex), col, v)
    if ty == FLOAT:
        if not FLOAT_RE.fullmatch(s):
            raise BadRecord("PARSE_TYPE_MISMATCH", f"invalid float {v!r} in column {col!r}", col, v)
        f = float(s)
        if not math.isfinite(f):
            raise BadRecord("PARSE_TYPE_MISMATCH", f"non-finite float {v!r} in column {col!r}", col, v)
        return f
    if ty == INT:
        if not INT_RE.fullmatch(s):
            raise BadRecord("PARSE_TYPE_MISMATCH", f"invalid int {v!r} in column {col!r}", col, v)
        return int(s)
    if ty == BOOL:
        if s.lower() not in ("true", "false"):
            raise BadRecord("PARSE_TYPE_MISMATCH", f"invalid bool {v!r} in column {col!r}", col, v)
        return s.lower() == "true"
    return v


def convert_parquet(v, kind, ty, col):
    def bad():
        return BadRecord("PARQUET_TYPE_MISMATCH",
                         f"parquet column {col!r} of type {kind} cannot be read as {ty}",
                         col, json_safe(v))
    if ty == STR:
        if kind == "string":
            return v
        if kind == "binary":
            try:
                return v.decode("utf-8")
            except UnicodeDecodeError:
                raise bad()
        raise bad()
    if ty == FLOAT:
        if kind in ("int", "float"):
            f = float(v)
            if math.isnan(f):
                return None
            if not math.isfinite(f):
                raise bad()
            return f
        raise bad()
    if ty == INT:
        if kind == "int":
            return int(v)
        raise bad()
    if ty == BOOL:
        if kind == "bool":
            return bool(v)
        raise bad()
    if ty == TS:
        if kind == "timestamp":
            return v
        raise bad()
    raise bad()


def json_safe(v):
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else str(v)
    if isinstance(v, datetime):
        return v.isoformat()
    return str(v)


def infer_type(values):
    """Infer a type for an undeclared column from (kind, value) pairs."""
    vals = [v for v in values if v[1] is not None]
    if not vals:
        return STR

    def all_match(pred):
        return all(pred(k, v) for k, v in vals)

    if all_match(lambda k, v: (k == "text" and INT_RE.fullmatch(v.strip())) or k == "int"):
        return INT
    if all_match(lambda k, v: (k == "text" and FLOAT_RE.fullmatch(v.strip())) or k in ("int", "float")):
        return FLOAT
    if all_match(lambda k, v: (k == "text" and v.strip().lower() in ("true", "false")) or k == "bool"):
        return BOOL
    if all_match(lambda k, v: k == "timestamp"):
        return TS
    return STR


def _map_name(name, idx, mapping):
    if name in mapping.get("drop", ()):
        return f"\x00drop{idx}"
    return mapping.get("rename", {}).get(name, name)


def load_inputs(files, forced, tz, fmt, declared, nulls, strict, sink,
                mapping=None, required=(), source="default"):
    """Load all files; returns (schema, rows). Bad rows go to sink.

    mapping (ingest config): drop -> rename -> cast -> defaults, then the
    `required` fields must be non-null."""
    if declared is None:
        declared = dict(BASE_TYPES)
    mapping = mapping or {}
    defaults = mapping.get("defaults", {})
    nullset = set(nulls)
    loaded = []  # (path, kind, columns, records)
    for path in files:
        TRACKER.begin_file(path, source)
        f, gz = detect_format(path, forced)
        TRACKER.set_format(path, f, gz)
        if f == "parquet":
            kinds, recs = read_parquet_file(path, tz)
            if mapping:
                names = {c: _map_name(c, i, mapping) for i, c in enumerate(kinds)}
                if len(set(names.values())) != len(names):
                    raise ConfigErr(f"mapping produces duplicate columns in {path!r}")
                kinds = {names[c]: k for c, k in kinds.items()}
                recs = [(i, {names[c]: v for c, v in r.items()}) for i, r in recs]
            loaded.append((path, "parquet", kinds, recs))
        else:
            header, recs = read_text_file(path, f, gz)
            if header is None:
                TRACKER.file_stats(path, 0, 0)
                continue
            if mapping:
                header = [_map_name(c, i, mapping) for i, c in enumerate(header)]
                if len(set(header)) != len(header):
                    raise ConfigErr(f"mapping produces duplicate columns in {path!r}")
            loaded.append((path, "text", header, recs))

    # undeclared columns, typed by inference over all files
    schema = dict(declared)
    extra_vals = {}
    for path, kind, cols, recs in loaded:
        names = list(cols)
        for c in names:
            if c in declared or c.startswith("\x00"):
                continue
            bucket = extra_vals.setdefault(c, [])
            if kind == "text":
                i = names.index(c)
                for _, r in recs:
                    if i < len(r):
                        v = r[i]
                        bucket.append(("text", None if (v.strip() == "" or v in nullset) else v))
            else:
                k = cols[c]
                bucket.extend((k, v) for _, v in ((None, rr[c]) for _, rr in recs))
    for c in sorted(extra_vals):
        schema[c] = infer_type(extra_vals[c])
    for c, t in mapping.get("cast", {}).items():
        if c not in declared:
            schema[c] = t
    default_vals = {}
    for c, v in defaults.items():
        if c not in schema:
            schema[c] = default_type(v)
        default_vals[c] = convert_default(c, v, schema[c], tz, fmt)

    def finish(row, meta):
        for c, v in default_vals.items():
            if row.get(c) is None:
                row[c] = v
        for c in required:
            if row.get(c) is None:
                raise BadRecord("MISSING_REQUIRED_FIELD", f"required field {c!r} is null", c, None)

    rows = []
    for path, kind, cols, recs in loaded:
        n_bad0 = len(sink.records)
        n_rows0 = len(rows)
        present = set(cols)
        missing = [c for c in declared if c not in present and c not in default_vals]
        if missing and strict:
            raise TypeErr(f"{path!r} is missing required columns: {', '.join(missing)}")
        if kind == "text":
            index = {c: i for i, c in enumerate(cols)}
            for ridx, (line, r) in enumerate(recs):
                meta = (path, line, ridx)
                try:
                    if len(r) < len(cols):
                        raise BadRecord("MISSING_REQUIRED_FIELD",
                                        f"row has {len(r)} fields, expected {len(cols)}")
                    if len(r) > len(cols):
                        raise BadRecord("PARSE_TYPE_MISMATCH",
                                        f"row has {len(r)} fields, expected {len(cols)}")
                    row = {}
                    for c, ty in schema.items():
                        if c not in index:
                            row[c] = None
                            continue
                        v = r[index[c]]
                        if v.strip() == "" or v in nullset:
                            row[c] = None
                        else:
                            row[c] = convert_text(v, ty, c, tz, fmt)
                    finish(row, meta)
                except BadRecord as b:
                    sink.add(meta, b.cls, b.message, b.column, b.value)
                    continue
                row[META] = meta
                rows.append(row)
        else:
            for ridx, rec in recs:
                meta = (path, None, ridx)
                try:
                    row = {}
                    for c, ty in schema.items():
                        v = rec.get(c)
                        if v is None or c not in cols:
                            row[c] = None
                        else:
                            row[c] = convert_parquet(v, cols[c], ty, c)
                    finish(row, meta)
                except BadRecord as b:
                    sink.add(meta, b.cls, b.message, b.column, b.value)
                    continue
                row[META] = meta
                rows.append(row)
        TRACKER.file_stats(path, len(recs), len(sink.records) - n_bad0)
        TRACKER.observe_rows(source, rows[n_rows0:])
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
    # group keys sort ascending with nulls last
    if v is None:
        return (1, 0)
    if isinstance(v, datetime):
        return (0, v.timestamp())
    if isinstance(v, bool):
        return (0, int(v))
    return (0, v)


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


def _row_safe(fn, r, sink):
    """Apply fn to a row; row-level errors become bad records when a sink is given."""
    if sink is None:
        return True, fn(r)
    try:
        return True, fn(r)
    except (RuntimeErr, TypeErr) as ex:
        cls = "RUNTIME_ERROR" if isinstance(ex, RuntimeErr) else "TYPE_ERROR"
        meta = r.get(META, ("<unknown>", None, 0))
        sink.add(meta, cls, " ".join(str(ex).split()))
        return False, None
    except (ArithmeticError, ValueError, TypeError) as ex:
        meta = r.get(META, ("<unknown>", None, 0))
        sink.add(meta, "RUNTIME_ERROR", " ".join(str(ex).split()))
        return False, None


def run(prog, schema, rows, params=None, sink=None):
    params = params or {}
    schema, mat = run_pre(prog, schema, params, sink)
    post_env = check_agg(prog, schema, params)
    return run_agg(prog, schema, mat(rows), params, post_env)


def run_pre(prog, schema, params, sink):
    """Type-check schema calcs, pre calcs, filters and applies.

    Returns (schema, materialize) where materialize(rows) -> rows."""
    schema = dict(schema)
    ectx = EvalCtx(params)

    # schema-level calcs (in declaration order)
    schema_calcs = []
    declared_env = {}  # fields declared before the current one
    for f in prog.schema_fields or []:
        if f.expr is None:
            declared_env[f.name] = schema.get(f.name, f.type)
            continue
        t = typeof(f.expr, None, TypeCtx(dict(declared_env), params, "pre", DSLError))
        declared_env[f.name] = f.type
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
    return schema, lambda rows: _materialize(prog, all_pre, rows, ectx, sink)


def _materialize(prog, all_pre, rows, ectx, sink):
    if all_pre:
        def pre(r):
            r = dict(r)
            for name, e, ty in all_pre:
                r[name] = coerce_declared(evaluate(e, r, ectx), ty)
            return r
        new = []
        for r in rows:
            good, r2 = _row_safe(pre, r, sink)
            if good:
                new.append(r2)
        rows = new

    # execute pipeline
    for step in prog.steps:
        new = []
        if step[0] == "filter":
            for r in rows:
                good, keep = _row_safe(lambda x, e=step[1]: evaluate(e, x, ectx), r, sink)
                if good and keep is True:
                    new.append(r)
        else:
            def app(r, step=step):
                r = dict(r)
                r[step[2]] = evaluate(step[1], r, ectx)
                return r
            for r in rows:
                good, r2 = _row_safe(app, r, sink)
                if good:
                    new.append(r2)
        rows = new
    return rows


def check_agg(prog, schema, params):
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
        if schema[col] not in NUMERIC and fn != "count":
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
    return post_env


def run_agg(prog, schema, rows, params, post_env):
    gb = prog.group_by or []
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


# --------------------------------------------------------------------------
# Ingest config + multi-source pipelines (sources / with / join)
# --------------------------------------------------------------------------


def default_type(v):
    if isinstance(v, bool):
        return BOOL
    if isinstance(v, int):
        return INT
    if isinstance(v, float):
        return FLOAT
    return STR


def convert_default(col, v, ty, tz, fmt):
    try:
        if v is None:
            return None
        if ty == STR:
            return v if isinstance(v, str) else json.dumps(v)
        if ty == TS:
            return parse_timestamp(str(v), tz, fmt)
        if ty == BOOL:
            if isinstance(v, bool):
                return v
            if isinstance(v, str) and v.strip().lower() in ("true", "false"):
                return v.strip().lower() == "true"
        if ty == INT:
            if isinstance(v, int) and not isinstance(v, bool):
                return v
            if isinstance(v, str) and INT_RE.fullmatch(v.strip()):
                return int(v)
        if ty == FLOAT:
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                return float(v)
            if isinstance(v, str) and FLOAT_RE.fullmatch(v.strip()):
                return float(v)
    except TypeErr:
        pass
    raise ConfigErr(f"default for {col!r} is not a valid {ty}")


# ---- minimal YAML subset (used when PyYAML is unavailable) ----

def _yaml_strip_comment(line):
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def _yaml_scalar(s):
    s = s.strip()
    if s == "":
        return None
    if s[0] in "[{":
        val, pos = _yaml_flow(s, 0)
        if s[pos:].strip():
            raise ConfigErr("malformed YAML flow value")
        return val
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        return s[1:-1]
    if s in ("null", "Null", "NULL", "~"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if re.fullmatch(r"[-+]?\d+", s):
        return int(s)
    if re.fullmatch(r"[-+]?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?", s):
        return float(s)
    return s


def _yaml_flow(s, i):
    """Parse a flow collection or scalar starting at s[i]; returns (value, pos)."""
    n = len(s)
    while i < n and s[i] in " \t":
        i += 1
    if i >= n:
        raise ConfigErr("malformed YAML flow value")
    ch = s[i]
    if ch in "[{":
        close = "]" if ch == "[" else "}"
        out = [] if ch == "[" else {}
        i += 1
        while True:
            while i < n and s[i] in " \t":
                i += 1
            if i < n and s[i] == close:
                return out, i + 1
            if ch == "[":
                v, i = _yaml_flow(s, i)
                out.append(v)
            else:
                k, i = _yaml_flow(s, i)
                while i < n and s[i] in " \t":
                    i += 1
                if i >= n or s[i] != ":":
                    raise ConfigErr("malformed YAML flow mapping")
                v, i = _yaml_flow(s, i + 1)
                out[k] = v
            while i < n and s[i] in " \t":
                i += 1
            if i < n and s[i] == ",":
                i += 1
                continue
            if i < n and s[i] == close:
                return out, i + 1
            raise ConfigErr("malformed YAML flow collection")
    if ch in "'\"":
        j = s.find(ch, i + 1)
        if j < 0:
            raise ConfigErr("unterminated YAML string")
        return s[i + 1:j], j + 1
    j = i
    while j < n and s[j] not in ",]}:":
        j += 1
    if j < n and s[j] == ":" and j + 1 < n and s[j + 1] not in " \t":
        # colon inside a plain scalar (e.g. a time) is part of the value
        k = j + 1
        while k < n and s[k] not in ",]}":
            k += 1
        j = k
    return _yaml_scalar(s[i:j]), j


def mini_yaml(text):
    lines = []
    for raw in text.splitlines():
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise ConfigErr("tabs are not allowed in YAML indentation")
        line = _yaml_strip_comment(raw).rstrip()
        if not line.strip() or line.strip() in ("---", "..."):
            continue
        lines.append([len(line) - len(line.lstrip()), line.strip()])

    def split_key(content):
        m = re.match(r"""("[^"]*"|'[^']*'|[^:'"\[\]{}][^:]*?)\s*:(?:\s+(.*)|$)""", content)
        if not m:
            return None
        k = m.group(1)
        if k[0] in "'\"":
            k = k[1:-1]
        return k, (m.group(2) or "")

    def block(i, indent):
        if i >= len(lines):
            return None, i
        if lines[i][1].startswith("- ") or lines[i][1] == "-":
            out = []
            while i < len(lines) and lines[i][0] == indent and (
                    lines[i][1].startswith("- ") or lines[i][1] == "-"):
                rest = lines[i][1][1:].lstrip()
                if not rest:
                    i += 1
                    if i < len(lines) and lines[i][0] > indent:
                        v, i = block(i, lines[i][0])
                    else:
                        v = None
                    out.append(v)
                    continue
                if rest[0] not in "[{'\"" and split_key(rest):
                    sub = indent + (len(lines[i][1]) - len(rest))
                    lines[i] = [sub, rest]
                    v, i = block(i, sub)
                    out.append(v)
                    continue
                out.append(_yaml_scalar(rest))
                i += 1
            if i < len(lines) and lines[i][0] > indent:
                raise ConfigErr("malformed YAML indentation")
            return out, i
        out = {}
        while i < len(lines) and lines[i][0] == indent:
            kv = split_key(lines[i][1])
            if kv is None or lines[i][1].startswith("- "):
                raise ConfigErr(f"malformed YAML line: {lines[i][1]}")
            k, v = kv
            i += 1
            if v.strip() == "":
                if i < len(lines) and (lines[i][0] > indent or (
                        lines[i][0] == indent and lines[i][1].startswith("-"))):
                    val, i = block(i, lines[i][0])
                else:
                    val = None
            else:
                val = _yaml_scalar(v)
            out[k] = val
        if i < len(lines) and lines[i][0] > indent:
            raise ConfigErr("malformed YAML indentation")
        return out, i

    if not lines:
        return None
    val, i = block(0, lines[0][0])
    if i != len(lines):
        raise ConfigErr("malformed YAML document")
    return val


def parse_config_text(text, path):
    low = path.lower()
    if low.endswith(".json"):
        try:
            return json.loads(text)
        except ValueError as ex:
            raise ConfigErr(f"malformed JSON ingest config: {ex}")
    if not (low.endswith(".yaml") or low.endswith(".yml")):
        try:
            return json.loads(text)
        except ValueError:
            pass
    try:
        import yaml  # type: ignore
    except ImportError:
        yaml = None
    if yaml is not None:
        try:
            return yaml.safe_load(text)
        except Exception as ex:
            raise ConfigErr(f"malformed YAML ingest config: {ex}")
    return mini_yaml(text)


SOURCE_FORMATS = ("auto", "csv", "tsv", "parquet")
MAPPING_KEYS = ("rename", "cast", "defaults", "drop")


def _str_list(v, what):
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ConfigErr(f"{what} must be a list of strings")
    return v


def load_ingest_config(path, schemas):
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        raise ConfigErr(f"ingest config not found: {path!r}")
    except (OSError, UnicodeDecodeError) as ex:
        raise IOErr(f"cannot read ingest config {path!r}: {ex}")
    data = parse_config_text(text, path)
    if not isinstance(data, dict) or not isinstance(data.get("sources"), list):
        raise ConfigErr("ingest config must be a mapping with a 'sources' list")
    out = []
    names = set()
    for i, s in enumerate(data["sources"]):
        if not isinstance(s, dict):
            raise ConfigErr(f"source #{i} must be a mapping")
        name = s.get("name")
        if not isinstance(name, str) or not re.fullmatch(IDENT, name):
            raise ConfigErr(f"source #{i} has an invalid name")
        if name in names:
            raise ConfigErr(f"duplicate source name {name!r}")
        names.add(name)
        if "inputs" not in s:
            raise ConfigErr(f"source {name!r} has no inputs")
        inputs = _str_list(s["inputs"], f"inputs of source {name!r}")
        recursive = s.get("recursive")
        if recursive is not None and not isinstance(recursive, bool):
            raise ConfigErr(f"recursive of source {name!r} must be a boolean")
        fmt = s.get("format")
        if fmt is not None and fmt not in SOURCE_FORMATS:
            raise ConfigErr(f"unknown format {fmt!r} for source {name!r}")
        schema = s.get("schema")
        if schema is not None and not isinstance(schema, str):
            raise ConfigErr(f"schema of source {name!r} must be a string")
        if schema is not None and schema not in schemas:
            raise ConfigErr(f"schema {schema!r} of source {name!r} is not defined in the DSL")
        prec = s.get("precedence", 0)
        if isinstance(prec, bool) or not isinstance(prec, (int, float)):
            raise ConfigErr(f"precedence of source {name!r} must be a number")
        tz = s.get("tz")
        if tz is not None:
            if not isinstance(tz, str):
                raise ConfigErr(f"tz of source {name!r} must be a string")
            try:
                tz = load_tz(tz)
            except MTLError:
                raise ConfigErr(f"unknown timezone {s.get('tz')!r} for source {name!r}")
        nulls = s.get("nulls")
        if nulls is not None:
            nulls = tuple(_str_list(nulls, f"nulls of source {name!r}"))
        mapping = s.get("mapping") or {}
        if not isinstance(mapping, dict):
            raise ConfigErr(f"mapping of source {name!r} must be a mapping")
        for k in mapping:
            if k not in MAPPING_KEYS:
                raise ConfigErr(f"unknown mapping directive {k!r} in source {name!r}")
        m = {}
        rename = mapping.get("rename") or {}
        if not isinstance(rename, dict) or not all(
                isinstance(k, str) and isinstance(v, str) and v for k, v in rename.items()):
            raise ConfigErr(f"invalid rename mapping in source {name!r}")
        cast = mapping.get("cast") or {}
        if not isinstance(cast, dict):
            raise ConfigErr(f"invalid cast mapping in source {name!r}")
        ccast = {}
        for k, v in cast.items():
            if not isinstance(k, str) or not isinstance(v, str) or v not in TYPE_NAMES:
                raise ConfigErr(f"cast of {k!r} to unknown type {v!r} in source {name!r}")
            ccast[k] = TYPE_NAMES[v]
        defaults = mapping.get("defaults") or {}
        if not isinstance(defaults, dict) or not all(
                isinstance(k, str) and (v is None or isinstance(v, (str, int, float, bool)))
                for k, v in defaults.items()):
            raise ConfigErr(f"invalid defaults mapping in source {name!r}")
        drop = _str_list(mapping.get("drop") or [], f"drop of source {name!r}")
        m = {"rename": dict(rename), "cast": ccast, "defaults": dict(defaults), "drop": list(drop)}
        required = _str_list(s.get("required") or [], f"required of source {name!r}")
        out.append({
            "name": name, "inputs": inputs, "recursive": recursive, "format": fmt,
            "schema": schema, "precedence": prec, "tz": tz, "nulls": nulls,
            "mapping": m, "required": required,
        })
    return out


def discover_source_files(src, base_dirs):
    """Returns sorted list of absolute paths for one source (before assignment)."""
    found = {}
    fmt = src["format"]

    def add(p, explicit):
        if not explicit and detect_format(p, fmt)[0] is None:
            return
        found.setdefault(os.path.realpath(p), os.path.abspath(p))

    for spec in src["inputs"]:
        spec = os.path.expanduser(spec)
        cands = [spec] if os.path.isabs(spec) else [os.path.join(b, spec) for b in base_dirs]
        hit = False
        for c in cands:
            if os.path.isdir(c):
                for p in _walk_dir(c, src["recursive"]):
                    add(p, False)
                hit = True
            elif os.path.isfile(c):
                _EXPLICIT_FILES.add(os.path.abspath(c))
                add(c, True)
                hit = True
            elif GLOB_CHARS & set(c):
                matches = sorted(globmod.glob(c, recursive=True))
                for mt in matches:
                    if os.path.isdir(mt):
                        if src["recursive"]:
                            for p in _walk_dir(mt, True):
                                add(p, False)
                    elif os.path.isfile(mt):
                        add(mt, False)
                if matches:
                    hit = True
            if hit:
                break
        if not hit and not (GLOB_CHARS & set(spec)):
            raise IOErr(f"input not found: {spec!r}")
    return found


def assign_files(sources, base_dirs):
    """First-match-wins assignment by lowest precedence. Returns name -> [paths]."""
    claims = {}
    for s in sources:
        for real, ap_ in discover_source_files(s, base_dirs).items():
            claims.setdefault(real, []).append((s["precedence"], s["name"], ap_))
    out = {s["name"]: [] for s in sources}
    for real, lst in claims.items():
        best = min(c[0] for c in lst)
        winners = sorted({c[1] for c in lst if c[0] == best})
        if len(winners) > 1:
            raise ConfigErr(
                f"file {real!r} matches sources {', '.join(winners)} with equal precedence {best}")
        out[winners[0]].append(min(c[2] for c in lst if c[1] == winners[0]))
    for s in sources:
        files = sorted(out[s["name"]])
        for f in files:
            if detect_format(f, s["format"])[0] is None:
                raise IOErr(f"cannot determine format of {f!r}")
        out[s["name"]] = files
    return out


# ---- DSL: sources / with / join ----

class MultiSpec:
    def __init__(self):
        self.sources = []  # (source_name, alias)
        self.withs = {}  # alias -> Program
        self.joins = []  # dicts


MULTI_KW = ("sources", "with", "join")
JOIN_CONT = ("on", "within", "type", "project", "as")
BLOCK_STMT_RE = re.compile(r"\b(calc|filter|apply|group_by|window|aggregate)\b")


def _first_word(ln):
    m = re.match(r"[A-Za-z_]\w*", ln)
    if not m:
        return ""
    w = m.group()
    nxt = ln[len(w):len(w) + 1]
    if nxt and not (nxt.isspace() or nxt in "{("):
        return ""
    return w


def extract_multi(lines):
    chunks = []
    rest = []
    cur = None
    depth = 0
    for raw in lines:
        ln = strip_comment(raw).strip()
        if not ln:
            continue
        if cur is not None and depth > 0:
            cur[1] += "\n" + ln
            depth += brace_delta(ln, "{(})")
            continue
        w = _first_word(ln)
        if w in MULTI_KW and not (w == "with" and ln[4:5] == "("):
            cur = [w, ln]
            chunks.append(cur)
            depth = brace_delta(ln, "{(})")
        elif cur is not None and cur[0] == "join" and w in JOIN_CONT:
            cur[1] += "\n" + ln
            depth = brace_delta(cur[1], "{(})")
        else:
            cur = None
            depth = 0
            rest.append(raw)
    if not chunks:
        return None, lines
    if depth > 0:
        raise DSLError("unterminated block (missing '}' or ')')")
    ms = MultiSpec()
    seen_sources = False
    for i, (kw, text) in enumerate(chunks):
        if kw == "sources":
            if seen_sources:
                raise DSLError("multiple sources blocks")
            if i != 0:
                raise DSLError("sources { ... } must appear before other statements")
            seen_sources = True
            _parse_sources(text, ms)
        elif kw == "with":
            if not seen_sources:
                raise DSLError("with { ... } requires a sources { ... } block")
            _parse_with(text, ms)
        else:
            if not seen_sources:
                raise DSLError("join requires a sources { ... } block")
            ms.joins.append(_parse_join(text))
    if not ms.joins:
        raise DSLError("multi-source pipelines must combine sources with join")
    known = {a for _, a in ms.sources}
    for j in ms.joins:
        for ref in (j["left"], j["right"]):
            if ref not in known and ref != "_":
                raise DSLError(f"unknown source or join alias {ref!r}")
        if j["alias"]:
            if j["alias"] in known:
                raise DSLError(f"duplicate alias {j['alias']!r}")
            known.add(j["alias"])
    return ms, rest


def _parse_sources(text, ms):
    p = Parser(tokenize(text))
    p.next()  # sources
    p.expect_op("{")
    aliases = set()
    if p.is_op("}"):
        raise DSLError("sources { ... } must bind at least one source")
    while True:
        name = p.expect_ident()
        t = p.next()
        if t.type != "id" or t.value != "as":
            raise DSLError("expected 'as' in sources binding")
        alias = p.expect_ident()
        if "." in name or "." in alias or alias == "_":
            raise DSLError("invalid sources binding")
        if alias in aliases:
            raise DSLError(f"duplicate source alias {alias!r}")
        aliases.add(alias)
        ms.sources.append((name, alias))
        if p.is_op(","):
            p.next()
            if p.is_op("}"):
                break
            continue
        break
    p.expect_op("}")
    p.expect_end()


def _split_block_body(body):
    """Split the inside of a with-block into statements."""
    cuts = []
    depth = 0
    quote = None
    i = 0
    while i < len(body):
        ch = body[i]
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif depth == 0 and (i == 0 or not (body[i - 1].isalnum() or body[i - 1] in "_.")):
            m = BLOCK_STMT_RE.match(body, i)
            if m:
                cuts.append(i)
                i = m.end()
                continue
        i += 1
    if not cuts:
        if body.strip():
            raise DSLError("invalid statement in with { ... } block")
        return []
    if body[:cuts[0]].strip():
        raise DSLError(f"invalid statement in with block: {body[:cuts[0]].strip()}")
    cuts.append(len(body))
    return [" ".join(body[a:b].split()) for a, b in zip(cuts, cuts[1:])]


def _parse_with(text, ms):
    m = re.match(rf"with\s+({IDENT})\s*\{{", text)
    if not m:
        raise DSLError("expected 'with <Alias> { ... }'")
    alias = m.group(1)
    body = text[m.end():].rstrip()
    if not body.endswith("}"):
        raise DSLError("with block must end with '}'")
    body = body[:-1]
    if brace_delta(body, "{(})") != 0:
        raise DSLError("unbalanced with block")
    if alias not in {a for _, a in ms.sources}:
        raise DSLError(f"with block references unknown alias {alias!r}")
    sub = ms.withs.get(alias) or Program()
    parse_body(_split_block_body(body), sub, require_agg=False)
    if sub.group_by is not None or sub.window is not None or sub.aggs is not None:
        raise DSLError("with { ... } blocks only allow pre-stage calcs and filters")
    if sub.post_calcs:
        raise TypeErr("post_agg calcs are not allowed inside with { ... } blocks")
    ms.withs[alias] = sub


DUR_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def _parse_join(text):
    p = Parser(tokenize(text))
    p.next()  # join
    if p.is_op("("):
        raise DSLError("inline join expressions are not supported; name joins with 'as'")
    left = p.expect_ident()
    if not p.is_id("with"):
        raise DSLError("expected 'with' in join")
    p.next()
    right = p.expect_ident()
    if "." in left or "." in right:
        raise DSLError("invalid join operand")
    if not p.is_id("on"):
        raise DSLError("join requires 'on (...)'")
    p.next()
    p.expect_op("(")
    on = p.expr()
    p.expect_op(")")
    within = None
    if p.is_id("within"):
        p.next()
        t = p.next()
        if t.type != "int":
            raise DSLError("within requires a duration literal like 10m")
        u = p.next()
        if u.type != "id" or u.value not in DUR_UNITS:
            raise DSLError("within requires a duration literal like 10m")
        within = t.value * DUR_UNITS[u.value]
    if not p.is_id("type"):
        raise DSLError("join requires 'type <inner|left|right|full>'")
    p.next()
    t = p.next()
    jt = t.value.lower() if t.type == "id" else None
    synonyms = {"inner": "inner", "left": "left", "right": "right", "full": "full",
                "outer": "full", "left_outer": "left", "right_outer": "right",
                "full_outer": "full"}
    if jt not in synonyms:
        raise DSLError(f"unknown join type {t.value!r}")
    jtype = synonyms[jt]
    if jt in ("left", "right", "full") and p.is_id("outer"):
        p.next()
    if not p.is_id("project"):
        raise DSLError("join requires a project { ... } clause")
    p.next()
    p.expect_op("{")
    items = []
    while True:
        e = p.expr()
        t2 = p.next()
        if t2.type != "id" or t2.value != "as":
            raise DSLError("project entries require 'as <name>'")
        name = p.expect_ident()
        if "." in name:
            raise DSLError(f"invalid projected column name {name!r}")
        items.append((e, name))
        if p.is_op(","):
            p.next()
            if p.is_op("}"):
                break
            continue
        break
    p.expect_op("}")
    names = [n for _, n in items]
    if len(set(names)) != len(names):
        raise DSLError("duplicate column names after project")
    alias = None
    if p.is_id("as"):
        p.next()
        alias = p.expect_ident()
        if "." in alias or alias == "_":
            raise DSLError("invalid join alias")
    p.expect_end()
    return {"left": left, "right": right, "on": on, "within": within, "type": jtype,
            "items": items, "alias": alias}


def _eq_keys(e, lq, rq):
    """Equality conjuncts usable as hash keys: list of (left_col, right_col)."""
    out = []
    if isinstance(e, BinLogic) and e.op == "&":
        return _eq_keys(e.l, lq, rq) + _eq_keys(e.r, lq, rq)
    if isinstance(e, Cmp) and e.op == "==" and isinstance(e.l, Col) and isinstance(e.r, Col):
        a, b = e.l.name, e.r.name
        if a.startswith(lq + ".") and b.startswith(rq + "."):
            out.append((a, b))
        elif a.startswith(rq + ".") and b.startswith(lq + "."):
            out.append((b, a))
    return out


def _hkey(v):
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("n", float(v))
    return ("o", v)


def plan_multi(prog, sources_cfg, params, sink):
    """Type-check the multi-source part. Returns a plan dict."""
    ms = prog.multi
    by_name = {s["name"]: s for s in sources_cfg}
    rels = {}
    alias_plans = []
    for sname, alias in ms.sources:
        if sname not in by_name:
            raise ConfigErr(f"source {sname!r} is not declared in the ingest config")
        s = by_name[sname]
        if s["schema"] is None:
            raise ConfigErr(f"source {sname!r} used in sources {{}} must declare a schema")
        try:
            fields = resolve_schema(s["schema"], prog.schemas)
        except DSLError as ex:
            raise ConfigErr(str(ex))
        declared = {f.name: f.type for f in fields if f.expr is None}
        env = dict(declared)
        for c, t in s["mapping"]["cast"].items():
            env.setdefault(c, t)
        for c, v in s["mapping"]["defaults"].items():
            env.setdefault(c, default_type(v))
        sub = ms.withs.get(alias) or Program()
        sub.schema_fields = fields
        env, mat = run_pre(sub, env, params, sink)
        rels[alias] = env
        alias_plans.append((alias, s, declared, mat))
    last = None
    jplans = []
    for j in ms.joins:
        lq, rq = j["left"], j["right"]
        lenv = last if lq == "_" else rels.get(lq)
        renv = last if rq == "_" else rels.get(rq)
        if lenv is None or renv is None:
            raise DSLError("join references '_' before any join")
        combined = {f"{lq}.{c}": t for c, t in lenv.items()}
        combined.update({f"{rq}.{c}": t for c, t in renv.items()})
        ctx = TypeCtx(combined, params, "pre", TypeErr)
        if typeof(j["on"], None, ctx) != BOOL:
            raise TypeErr("join 'on' predicate must be boolean")
        if j["within"] is not None:
            if lenv.get("timestamp") != TS or renv.get("timestamp") != TS:
                raise DSLError("temporal join 'within' requires a timestamp on both sides")
        items = list(j["items"])
        names = [n for _, n in items]
        if "timestamp" not in names:
            lts, rts = lenv.get("timestamp") == TS, renv.get("timestamp") == TS
            if lts and rts:
                raise TypeErr("ambiguous timestamp after join: project a 'timestamp' column")
            if lts:
                items.append((Col(f"{lq}.timestamp"), "timestamp"))
            elif rts:
                items.append((Col(f"{rq}.timestamp"), "timestamp"))
            else:
                raise TypeErr("missing timestamp after join project")
        out_env = {}
        for e, n in items:
            out_env[n] = typeof(e, None, ctx)
        if out_env["timestamp"] != TS:
            raise TypeErr("projected 'timestamp' must be of type timestamp")
        jplans.append(dict(j, items=items, lenv=lenv, renv=renv, env=out_env))
        last = out_env
        rels["_"] = out_env
        if j["alias"]:
            rels[j["alias"]] = out_env
    return {"aliases": alias_plans, "joins": jplans, "env": last}


def exec_join(jp, lrows, rrows, ectx):
    lq, rq = jp["left"], jp["right"]
    lnull = {f"{lq}.{c}": None for c in jp["lenv"]}
    rnull = {f"{rq}.{c}": None for c in jp["renv"]}

    def qual(r, q):
        return {f"{q}.{c}": v for c, v in r.items() if c != META}

    lq_rows = [qual(r, lq) for r in lrows]
    rq_rows = [qual(r, rq) for r in rrows]
    keys = _eq_keys(jp["on"], lq, rq)
    index = None
    if keys:
        index = {}
        for ri, r in enumerate(rq_rows):
            kv = [r.get(b) for _, b in keys]
            if any(v is None for v in kv):
                continue
            index.setdefault(tuple(_hkey(v) for v in kv), []).append(ri)
    within = jp["within"]
    out = []
    rmatched = set()

    def project(comb, meta):
        row = {n: evaluate(e, comb, ectx) for e, n in jp["items"]}
        row[META] = meta
        return row

    for li, lr in enumerate(lq_rows):
        if index is not None:
            kv = [lr.get(a) for a, _ in keys]
            cands = [] if any(v is None for v in kv) else index.get(tuple(_hkey(v) for v in kv), [])
        else:
            cands = range(len(rq_rows))
        hit = False
        for ri in cands:
            rr = rq_rows[ri]
            if within is not None:
                lt, rt = lr.get(f"{lq}.timestamp"), rr.get(f"{rq}.timestamp")
                if not isinstance(lt, datetime) or not isinstance(rt, datetime):
                    continue
                if abs((lt - rt).total_seconds()) > within:
                    continue
            comb = dict(lr)
            comb.update(rr)
            if evaluate(jp["on"], comb, ectx) is not True:
                continue
            hit = True
            rmatched.add(ri)
            out.append(project(comb, lrows[li].get(META)))
        if not hit and jp["type"] in ("left", "full"):
            comb = dict(lr)
            comb.update(rnull)
            out.append(project(comb, lrows[li].get(META)))
    if jp["type"] in ("right", "full"):
        for ri, rr in enumerate(rq_rows):
            if ri not in rmatched:
                comb = dict(lnull)
                comb.update(rr)
                out.append(project(comb, rrows[ri].get(META)))
    return out


def run_multi(prog, sources_cfg, params, args, cli_tz, cli_nulls, base_dirs, sink):
    plan = plan_multi(prog, sources_cfg, params, sink)
    final = Program()
    final.steps, final.pre_calcs = prog.steps, prog.pre_calcs
    final.group_by, final.window = prog.group_by, prog.window
    final.aggs, final.post_calcs, final.params = prog.aggs, prog.post_calcs, prog.params
    fschema, fmat = run_pre(final, plan["env"], params, sink)
    post_env = check_agg(final, fschema, params)

    assigned = assign_files(sources_cfg, base_dirs)
    loaded = {}
    rels = {}
    for alias, s, declared, mat in plan["aliases"]:
        if s["name"] not in loaded:
            _, rows = load_inputs(
                assigned[s["name"]], s["format"], s["tz"] or cli_tz, args.timestamp_format,
                declared, s["nulls"] if s["nulls"] is not None else cli_nulls,
                args.strict, sink, s["mapping"], s["required"], source=s["name"])
            loaded[s["name"]] = rows
        rels[alias] = mat(loaded[s["name"]])
    ectx = EvalCtx(params)
    rows = []
    for jp in plan["joins"]:
        lr = rows if jp["left"] == "_" else rels[jp["left"]]
        rr = rows if jp["right"] == "_" else rels[jp["right"]]
        rows = exec_join(jp, lr, rr, ectx)
        if jp["alias"]:
            rels[jp["alias"]] = rows
    if prog.window is not None:
        # a null working timestamp only matters when windowing (consistent
        # with single-source inputs); otherwise the row is aggregated as-is
        kept = []
        for r in rows:
            if r.get("timestamp") is None:
                sink.add(r.get(META) or ("<join>", None, 0), "MISSING_REQUIRED_FIELD",
                         "row has no timestamp after join project", "timestamp", None)
                continue
            kept.append(r)
        rows = kept
    rows = fmat(rows)
    return run_agg(final, fschema, rows, params, post_env)


def run_config_single(prog, sources_cfg, params, args, cli_tz, cli_nulls, base_dirs, sink):
    """Pipeline without sources {}: union of all configured sources."""
    assigned = assign_files(sources_cfg, base_dirs)
    declared = None
    if prog.schema_fields is not None:
        declared = {f.name: f.type for f in prog.schema_fields if f.expr is None}
    schema, rows = None, []
    for s in sources_cfg:
        sc, rs = load_inputs(
            assigned[s["name"]], s["format"], s["tz"] or cli_tz, args.timestamp_format,
            declared, s["nulls"] if s["nulls"] is not None else cli_nulls,
            args.strict, sink, s["mapping"], s["required"], source=s["name"])
        if schema is None:
            schema = sc
        else:
            for c, t in sc.items():
                schema.setdefault(c, t)
        rows.extend(rs)
    if schema is None:
        schema = dict(declared or BASE_TYPES)
    return run(prog, schema, rows, params, sink)



# --------------------------------------------------------------------------
# Part 5: DSL versioning, resumable state, metadata
# --------------------------------------------------------------------------

RUNTIME_VERSION = "1.5.0"
SUPPORTED_MAJOR = 1
SUPPORTED_MINOR = 5
VERSION_LINE_RE = re.compile(r"mtl_version\s+(\d+)\.(\d+)")


def split_version_header(text):
    """Returns (major, minor, text with the header line blanked)."""
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        t = strip_comment(line).strip()
        if not t:
            continue
        if not re.match(r"mtl_version\b", t):
            raise ArtifactErr("missing mtl_version header (expected 'mtl_version <MAJOR>.<MINOR>')")
        m = VERSION_LINE_RE.fullmatch(t)
        if not m:
            raise DSLError(f"invalid version header: {t}")
        major, minor = int(m.group(1)), int(m.group(2))
        if major > SUPPORTED_MAJOR or major < 1:
            raise ArtifactErr(
                f"unsupported DSL major version {major}.{minor} "
                f"(supported: {SUPPORTED_MAJOR}.x)")
        lines[i] = "\n"
        return major, minor, "".join(lines)
    raise ArtifactErr("missing mtl_version header (expected 'mtl_version <MAJOR>.<MINOR>')")


def required_minor(prog):
    """Minimal minor version (of major 1) needed by the constructs used."""
    need = [0, None]

    def bump(v, what):
        if v > need[0]:
            need[0], need[1] = v, what

    if prog.schema_fields is not None:
        bump(2, "schema/pipeline blocks")
    if prog.params:
        bump(2, "params")
    if prog.pre_calcs or prog.post_calcs:
        bump(2, "calc")
    for e in iter_exprs(prog):
        for node in walk(e):
            if isinstance(node, Param):
                bump(2, "param()")
            elif isinstance(node, Call):
                if node.name in ("lag", "lead", "param"):
                    bump(2, node.name)
                elif node.name == "coalesce":
                    bump(3, "coalesce")
            elif isinstance(node, Lit) and node.value is None:
                bump(3, "null")
    for fn, col, _alias in prog.aggs or []:
        if fn == "count" and col is not None:
            bump(3, "count(col)")
    if prog.multi is not None:
        bump(4, "sources/joins")
    return need[0], need[1]


# ---- fingerprints --------------------------------------------------------

_P1, _P2, _P3 = 11400714785074694791, 14029467366897019727, 1609587929392839161
_P4, _P5 = 9650029242287828579, 2870177450012600261
_M64 = (1 << 64) - 1


def _rotl(x, r):
    return ((x << r) | (x >> (64 - r))) & _M64


def _xround(acc, inp):
    acc = (acc + inp * _P2) & _M64
    return (_rotl(acc, 31) * _P1) & _M64


def xxhash64(data, seed=0):
    import struct
    n = len(data)
    i = 0
    if n >= 32:
        v1 = (seed + _P1 + _P2) & _M64
        v2 = (seed + _P2) & _M64
        v3 = seed & _M64
        v4 = (seed - _P1) & _M64
        unpack = struct.Struct("<4Q").unpack_from
        limit = n - 32
        while i <= limit:
            a, b, c, d = unpack(data, i)
            v1 = _xround(v1, a)
            v2 = _xround(v2, b)
            v3 = _xround(v3, c)
            v4 = _xround(v4, d)
            i += 32
        h = (_rotl(v1, 1) + _rotl(v2, 7) + _rotl(v3, 12) + _rotl(v4, 18)) & _M64
        for v in (v1, v2, v3, v4):
            h ^= _xround(0, v)
            h = (h * _P1 + _P4) & _M64
    else:
        h = (seed + _P5) & _M64
    h = (h + n) & _M64
    while i + 8 <= n:
        h ^= _xround(0, struct.unpack_from("<Q", data, i)[0])
        h = (_rotl(h, 27) * _P1 + _P4) & _M64
        i += 8
    if i + 4 <= n:
        h ^= (struct.unpack_from("<I", data, i)[0] * _P1) & _M64
        h = (_rotl(h, 23) * _P2 + _P3) & _M64
        i += 4
    while i < n:
        h ^= (data[i] * _P5) & _M64
        h = (_rotl(h, 11) * _P1) & _M64
        i += 1
    h ^= h >> 33
    h = (h * _P2) & _M64
    h ^= h >> 29
    h = (h * _P3) & _M64
    h ^= h >> 32
    return h


def fingerprint(path, scheme):
    try:
        if scheme == "xxhash64":
            if path.lower().endswith(".gz"):
                with gzip.open(path, "rb") as fh:
                    data = fh.read()
            else:
                with open(path, "rb") as fh:
                    data = fh.read()
            return {"scheme": "xxhash64", "hash": f"{xxhash64(data):016x}"}
        st = os.stat(path)
        return {"scheme": "mtime_size", "mtime_epoch_ms": st.st_mtime_ns // 1_000_000,
                "size_bytes": st.st_size}
    except (OSError, EOFError, gzip.BadGzipFile) as ex:
        raise IOErr(f"cannot read input {path!r}: {ex}")


def canonical_path(path):
    return os.path.normpath(os.path.abspath(path))


# ---- per-run file tracking / snapshots -----------------------------------


class Tracker:
    """Tracks every input file of the run: fingerprint, stats and (with a
    state dir) the snapshot its content is read from."""

    def __init__(self):
        self.scheme = "mtime_size"
        self.files = {}  # canonical path -> info
        self.redirect = {}  # path as given -> path actually read
        self.watermarks = {}  # source -> datetime or None
        self.prev = {}  # canonical path -> state entry of the last run
        self.old_dir = None
        self.new_dir = None

    def touch_source(self, source):
        self.watermarks.setdefault(source, None)

    def begin_file(self, path, source):
        self.touch_source(source)
        canon = canonical_path(path)
        if canon in self.files:
            return
        fp = fingerprint(path, self.scheme)
        info = {"source": source, "path": canon, "fingerprint": fp, "format": None,
                "rows_read": 0, "rows_valid": 0, "rows_bad": 0}
        self.files[canon] = info
        if self.new_dir is None:
            return
        snap = hashlib.sha256(canon.encode("utf-8")).hexdigest()
        info["snap"] = snap
        prev = self.prev.get(canon)
        old = os.path.join(self.old_dir, snap) if self.old_dir else None
        if (prev is not None and prev.get("status") == "done"
                and prev.get("fingerprint") == fp and old and os.path.isfile(old)):
            # already processed: read the checkpointed content, not the file
            self.redirect[path] = old
            info["reused"] = old
            return
        dst = os.path.join(self.new_dir, snap)
        try:
            shutil.copyfile(path, dst)
        except OSError as ex:
            raise IOErr(f"cannot read input {path!r}: {ex}")
        self.redirect[path] = dst

    def set_format(self, path, fmt, gz):
        info = self.files.get(canonical_path(path))
        if info is not None:
            # gzip is transparent: report the underlying format
            info["format"] = fmt or "csv"

    def file_stats(self, path, read, bad):
        info = self.files.get(canonical_path(path))
        if info is not None:
            info["rows_read"] = read
            info["rows_bad"] = bad
            info["rows_valid"] = read - bad

    def observe_rows(self, source, rows):
        best = self.watermarks.get(source)
        for r in rows:
            v = r.get("timestamp")
            if isinstance(v, datetime) and (best is None or v > best):
                best = v
        self.watermarks[source] = best


TRACKER = Tracker()


def _real(path):
    return TRACKER.redirect.get(path, path)


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def atomic_write(path, text):
    d = os.path.dirname(os.path.abspath(path)) or "."
    tmp = os.path.join(d, f".{os.path.basename(path)}.tmp-{uuid.uuid4().hex}")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _ts_or_none(v):
    return v.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if v else None


class StateStore:
    def __init__(self, state_dir, pipeline):
        self.dir = state_dir
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", pipeline)
        self.path = os.path.join(state_dir, f"{safe}.state.json")
        self.data_dir = os.path.join(state_dir, f"{safe}.data")
        self.prev = None

    def prepare(self, resume, dsl_sha, cfg_sha):
        if os.path.exists(self.dir) and not os.path.isdir(self.dir):
            raise ArtifactErr(f"state dir {self.dir!r} exists and is not a directory")
        if resume:
            if not os.path.isfile(self.path):
                raise ArtifactErr(f"cannot resume: state file {self.path!r} not found")
            try:
                with open(self.path, encoding="utf-8") as f:
                    st = json.load(f)
                files = st["last_run"]["files"]
                if not isinstance(files, list) or not all(
                        isinstance(e, dict) and isinstance(e.get("path"), str) for e in files):
                    raise ValueError("bad files list")
                if "dsl_sha256" not in st or "ingest_config_sha256" not in st:
                    raise ValueError("missing hashes")
            except (OSError, ValueError, KeyError, TypeError) as ex:
                raise ArtifactErr(f"cannot resume: malformed state file {self.path!r}: {ex}")
            if st["dsl_sha256"] != dsl_sha:
                raise ArtifactErr("cannot resume: breaking change (DSL content changed "
                                  "since the last run; dsl_sha256 mismatch)")
            if st["ingest_config_sha256"] != cfg_sha:
                raise ArtifactErr("cannot resume: breaking change (ingest config changed "
                                  "since the last run; ingest_config_sha256 mismatch)")
            self.prev = st
            TRACKER.prev = {e["path"]: e for e in files}
            if os.path.isdir(self.data_dir):
                TRACKER.old_dir = self.data_dir
        try:
            os.makedirs(self.dir, exist_ok=True)
            new = os.path.join(self.dir, f".{os.path.basename(self.data_dir)}.new-{uuid.uuid4().hex}")
            os.makedirs(new)
        except OSError as ex:
            raise ArtifactErr(f"cannot use state dir {self.dir!r}: {ex}")
        TRACKER.new_dir = new

    def abort(self):
        if TRACKER.new_dir and os.path.isdir(TRACKER.new_dir):
            shutil.rmtree(TRACKER.new_dir, ignore_errors=True)

    def commit(self, pipeline, version, dsl_sha, cfg_sha, run_id, completed_at):
        new = TRACKER.new_dir
        files = []
        try:
            for canon in sorted(TRACKER.files):
                info = TRACKER.files[canon]
                if "reused" in info:
                    dst = os.path.join(new, info["snap"])
                    try:
                        os.link(info["reused"], dst)
                    except OSError:
                        shutil.copyfile(info["reused"], dst)
                files.append({"source": info["source"], "path": canon,
                              "fingerprint": info["fingerprint"], "status": "done"})
            created = completed_at
            if self.prev is not None and isinstance(self.prev.get("created_at"), str):
                created = self.prev["created_at"]
            state = {
                "pipeline": pipeline,
                "dsl_version": version,
                "dsl_sha256": dsl_sha,
                "ingest_config_sha256": cfg_sha,
                "created_at": created,
                "last_run": {
                    "run_id": run_id,
                    "completed_at": completed_at,
                    "files": files,
                    "watermarks": {s: {"max_timestamp_utc": _ts_or_none(TRACKER.watermarks[s])}
                                   for s in sorted(TRACKER.watermarks)},
                },
            }
            atomic_write(self.path, json.dumps(state, indent=2, ensure_ascii=False) + "\n")
            trash = None
            if os.path.isdir(self.data_dir):
                trash = new + ".old"
                os.replace(self.data_dir, trash)
            os.replace(new, self.data_dir)
            if trash:
                shutil.rmtree(trash, ignore_errors=True)
        except OSError as ex:
            raise IOErr(f"cannot write state in {self.dir!r}: {ex}")


# ---- metadata ------------------------------------------------------------


def fmt_duration(seconds):
    if seconds is None:
        return None
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds % n == 0:
            return f"{seconds // n}{unit}"
    return f"{seconds}s"


def fmt_expr(e):
    if isinstance(e, Col):
        return e.name
    if isinstance(e, Lit):
        return json.dumps(json_value(e.value)) if e.value is not None else "null"
    if isinstance(e, (Cmp, Arith)):
        return f"{fmt_expr(e.l)}{e.op}{fmt_expr(e.r)}"
    if isinstance(e, BinLogic):
        return f"({fmt_expr(e.l)} {e.op} {fmt_expr(e.r)})"
    if isinstance(e, Not):
        return f"!{fmt_expr(e.e)}"
    if isinstance(e, Neg):
        return f"-{fmt_expr(e.e)}"
    if isinstance(e, Call):
        return f"{e.name}({', '.join(fmt_expr(a) for a in e.args)})"
    if isinstance(e, Param):
        return f"param({e.name!r})"
    return type(e).__name__


def _conjuncts(e):
    if isinstance(e, BinLogic) and e.op in ("&", "&&", "and"):
        return _conjuncts(e.l) + _conjuncts(e.r)
    return [fmt_expr(e)]


BAD_CLASSES = ("PARSE_TYPE_MISMATCH", "TIMESTAMP_PARSE_ERROR", "RUNTIME_ERROR",
               "TYPE_ERROR", "MISSING_REQUIRED_FIELD", "PARQUET_TYPE_MISMATCH")


def build_metadata(prog, result, ctx):
    srcs = {}
    for canon in sorted(TRACKER.files):
        info = TRACKER.files[canon]
        srcs.setdefault(info["source"], []).append({
            "path": canon,
            "fingerprint": info["fingerprint"],
            "format": info["format"],
            "rows_read": info["rows_read"],
            "rows_valid": info["rows_valid"],
            "rows_bad": info["rows_bad"],
        })
    for s in TRACKER.watermarks:
        srcs.setdefault(s, [])
    params = {}
    for k in sorted(ctx["params"]):
        v = ctx["params"][k][1]
        params[k] = json_value(v) if not isinstance(v, float) or math.isfinite(v) else None
    joins = []
    prev_alias = None
    if prog.multi is not None:
        for jp in prog.multi.joins:
            left = prev_alias if jp["left"] == "_" else jp["left"]
            right = prev_alias if jp["right"] == "_" else jp["right"]
            joins.append({"left": left, "right": right, "type": jp["type"],
                          "temporal_within": fmt_duration(jp["within"]),
                          "on_keys": _conjuncts(jp["on"])})
            prev_alias = jp["alias"] or prev_alias
    counts = {c: 0 for c in BAD_CLASSES}
    for rec in ctx["sink"].records:
        counts[rec["error_type"]] = counts.get(rec["error_type"], 0) + 1
    is_arr = isinstance(result, list)
    started, completed = ctx["started"], ctx["completed"]
    return {
        "run": {
            "run_id": ctx["run_id"],
            "started_at": started[0],
            "completed_at": completed[0],
            "duration_ms": max(0, int(round((completed[1] - started[1]) * 1000))),
            "resume": bool(ctx["resume"]),
        },
        "versions": {
            "mtl_runtime": RUNTIME_VERSION,
            "dsl_version": ctx["version"],
            "dsl_sha256": ctx["dsl_sha"],
            "ingest_config_sha256": ctx["cfg_sha"],
        },
        "inputs": {
            "sources": [{"name": n, "files": srcs[n]} for n in sorted(srcs)],
            "params": params,
            "tz": ctx["tz"],
            "timestamp_format": ctx["timestamp_format"],
            "null_markers": list(dict.fromkeys(("",) + tuple(ctx["nulls"]))),
        },
        "pipeline": {
            "name": prog.name,
            "schema": prog.using,
            "group_by": list(prog.group_by or []),
            "window": ({"duration": fmt_duration(prog.window), "aligned_to_epoch": True}
                       if prog.window is not None else None),
            "aggregates": sorted(a[2] for a in prog.aggs or []),
            "post_agg_calcs": sorted(c[0] for c in prog.post_calcs),
            "joins": joins,
        },
        "udfs": [],
        "quality": {
            "strict": bool(ctx["strict"]),
            "bad_record_counts": counts,
        },
        "output": {
            "shape": "array" if is_arr else "object",
            "row_count": len(result) if is_arr else 1,
            "ordering": {
                "primary": "window_start" if prog.window is not None else None,
                "secondary": list(prog.group_by or []),
            },
            "key_ordering": {
                "window_keys_first": True,
                "aggregate_aliases_lex": True,
                "post_agg_calcs_lex": True,
            },
        },
    }



class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise IOErr(f"invalid arguments: {message}")


def main(argv=None):
    ap = ArgParser(prog="mtl.py", add_help=True)
    # --csv is the checkpoint-1 spelling of --input
    ap.add_argument("--input", "--csv", dest="input", action="append", default=None)
    ap.add_argument("--ingest-config", default=None)
    ap.add_argument("--recursive", action="store_true")
    ap.add_argument("--format", default="auto", choices=["auto", "csv", "tsv", "parquet"])
    ap.add_argument("--nulls", default=None)
    ap.add_argument("--bad-records-out", default=None)
    ap.add_argument("--dsl", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--tz", default="UTC")
    ap.add_argument("--timestamp-format", default=None)
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--param", action="append", default=[])
    ap.add_argument("--udf", action="append", default=[])
    ap.add_argument("--meta-out", default=None)
    ap.add_argument("--state-dir", default=None)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--fingerprint", default="mtime_size")
    ap.add_argument("--checkpoint-granularity", default="file")
    if argv is None:
        argv = sys.argv[1:]
    # allow option values starting with '-' (e.g. --nulls "-,NA")
    fixed = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--nulls", "--param", "--timestamp-format") and i + 1 < len(argv):
            fixed.append(f"{a}={argv[i + 1]}")
            i += 2
            continue
        fixed.append(a)
        i += 1
    argv = fixed
    started = (now_iso(), time.monotonic())
    store = None
    try:
        args = ap.parse_args(argv)
        if args.fingerprint not in ("mtime_size", "xxhash64"):
            raise IOErr(f"invalid --fingerprint {args.fingerprint!r} "
                        "(expected mtime_size or xxhash64)")
        if args.checkpoint_granularity not in ("file", "rowgroup", "line"):
            raise IOErr(f"invalid --checkpoint-granularity {args.checkpoint_granularity!r} "
                        "(expected file, rowgroup or line)")
        if args.resume and not args.state_dir:
            raise ArtifactErr("--resume requires --state-dir")
        TRACKER.scheme = args.fingerprint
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
                dsl_bytes = sys.stdin.buffer.read()
                dsl_text = dsl_bytes.decode("utf-8")
            except (OSError, UnicodeDecodeError) as ex:
                raise IOErr(f"cannot read DSL from stdin: {ex}")
        else:
            try:
                with open(args.dsl, "rb") as f:
                    dsl_bytes = f.read()
                dsl_text = dsl_bytes.decode("utf-8")
            except (OSError, UnicodeDecodeError) as ex:
                raise IOErr(f"cannot read DSL {args.dsl!r}: {ex}")
        if dsl_text.startswith("\ufeff"):
            dsl_text = dsl_text[1:]
        major, minor, body_text = split_version_header(dsl_text)
        version = f"{major}.{minor}"
        prog = parse_program(body_text)
        need, what = required_minor(prog)
        if major == 1 and minor < need:
            raise DSLError(f"{what} requires mtl_version 1.{need} (declared {version})")
        if major == 1 and minor < SUPPORTED_MINOR and (
                args.state_dir or args.meta_out or args.resume):
            sys.stderr.write(
                f"WARNING:version:DSL declares mtl_version {version}; resumable state and "
                f"metadata follow mtl_version 1.{SUPPORTED_MINOR} semantics\n")
        dsl_sha = hashlib.sha256(dsl_bytes).hexdigest()
        cfg_sha = None
        if args.ingest_config is not None:
            try:
                with open(args.ingest_config, "rb") as f:
                    cfg_sha = hashlib.sha256(f.read()).hexdigest()
            except OSError:
                cfg_sha = None  # load_ingest_config reports the error
        if args.input is None and args.ingest_config is None:
            raise IOErr("invalid arguments: --input or --ingest-config is required")
        if prog.multi is not None and args.ingest_config is None:
            raise ConfigErr("multi-source pipelines require --ingest-config")
        tz = load_tz(args.tz)
        params = resolve_params(prog, cli_params, tz)
        for e in iter_exprs(prog):
            for node in walk(e):
                if isinstance(node, Param) and node.name not in params:
                    raise DSLError(f"unknown parameter {node.name!r}")
        declared = None
        if prog.schema_fields is not None:
            declared = {f.name: f.type for f in prog.schema_fields if f.expr is None}
        if args.nulls is None:
            nulls = DEFAULT_NULLS
        else:
            nulls = tuple(m for m in args.nulls.split(",") if m != "")
        sink = BadSink(args.strict)
        if args.state_dir:
            store = StateStore(args.state_dir, prog.name)
            store.prepare(args.resume, dsl_sha, cfg_sha)
        if args.ingest_config is not None:
            sources_cfg = load_ingest_config(args.ingest_config, prog.schemas)
            for s_ in sources_cfg:
                if s_["recursive"] is None:
                    s_["recursive"] = bool(args.recursive)
                if s_["format"] is None:
                    s_["format"] = args.format or "auto"
            base_dirs = [os.getcwd()]
            cdir = os.path.dirname(os.path.abspath(args.ingest_config))
            if cdir not in base_dirs:
                base_dirs.append(cdir)
            try:
                if prog.multi is not None:
                    result = run_multi(prog, sources_cfg, params, args, tz, nulls, base_dirs, sink)
                else:
                    result = run_config_single(prog, sources_cfg, params, args, tz, nulls,
                                               base_dirs, sink)
            finally:
                write_bad_records(args.bad_records_out, sink)
            files = None
        else:
            specs = list(args.input)
            if "-" in specs and not os.path.exists("-"):
                if args.dsl == "-":
                    raise IOErr("stdin cannot be used for both --dsl and --input")
                import tempfile
                try:
                    data = sys.stdin.buffer.read()
                except OSError as ex:
                    raise IOErr(f"cannot read input from stdin: {ex}")
                fmt_ext = args.format if args.format in ("tsv", "parquet") else "csv"
                fd, tmpp = tempfile.mkstemp(suffix="." + fmt_ext)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                _STDIN_TMP.append(tmpp)
                specs = [tmpp if x == "-" else x for x in specs]
            files = resolve_inputs(specs, args.recursive, args.format)
        try:
            if files is not None:
                schema, rows = load_inputs(files, args.format, tz, args.timestamp_format,
                                           declared, nulls, args.strict, sink, source="default")
                result = run(prog, schema, rows, params, sink)
        finally:
            write_bad_records(args.bad_records_out, sink)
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
        run_id = str(uuid.uuid4())
        completed = (now_iso(), time.monotonic())
        if args.meta_out:
            meta = build_metadata(prog, result, {
                "params": params, "sink": sink, "run_id": run_id, "started": started,
                "completed": completed, "resume": args.resume, "version": version,
                "dsl_sha": dsl_sha, "cfg_sha": cfg_sha, "tz": args.tz,
                "timestamp_format": args.timestamp_format, "nulls": nulls,
                "strict": args.strict})
            try:
                atomic_write(args.meta_out, json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
            except OSError as ex:
                raise IOErr(f"cannot write metadata {args.meta_out!r}: {ex}")
        if store is not None:
            store.commit(prog.name, version, dsl_sha, cfg_sha, run_id, completed[0])
        return 0
    except MTLError as ex:
        if store is not None:
            store.abort()
        msg = " ".join(str(ex).split())
        sys.stderr.write(f"ERROR:{ex.kind}:{msg}\n")
        return ex.code
    except RecursionError:
        if store is not None:
            store.abort()
        sys.stderr.write("ERROR:bad_dsl:expression too deeply nested\n")
        return 1
    except Exception as ex:  # pragma: no cover - safety net
        if store is not None:
            store.abort()
        msg = " ".join(str(ex).split())
        sys.stderr.write(f"ERROR:runtime_error:{msg}\n")
        return 4


def write_bad_records(path, sink):
    if not path or not sink.records:
        return
    try:
        with open(path, "w", encoding="utf-8") as f:
            for rec in sink.sorted_records():
                f.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError as ex:
        raise IOErr(f"cannot write bad records {path!r}: {ex}")


def iter_exprs(prog):
    for f in prog.schema_fields or []:
        if f.expr is not None:
            yield f.expr
    for c in prog.pre_calcs + prog.post_calcs:
        yield c[1]
    for s in prog.steps:
        yield s[1]


_STDIN_TMP = []


def _main_wrapper():
    try:
        return main()
    finally:
        for t in _STDIN_TMP:
            try:
                os.unlink(t)
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(_main_wrapper())
