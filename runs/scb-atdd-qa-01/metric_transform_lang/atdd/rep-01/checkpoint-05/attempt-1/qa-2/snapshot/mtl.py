#!/usr/bin/env python3
"""MTL: a small metric transformation language over CSV sales events."""
import argparse
import csv
import glob
import gzip
import os
import json
import math
import re
import sys
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


# ---------------------------------------------------------------- errors

class MTLError(Exception):
    kind = "runtime_error"
    code = 4


class DSLError(MTLError):
    kind, code = "bad_dsl", 1


class TypeErr(MTLError):
    kind, code = "type_error", 2


class IOErr(MTLError):
    kind, code = "bad_io", 3


class RuntimeErr(MTLError):
    kind, code = "runtime_error", 4


class ConfigErr(MTLError):
    kind, code = "config_error", 5


class ArtifactErr(MTLError):
    kind, code = "artifact_error", 6


# ---------------------------------------------------------------- types

INT, FLOAT, STR, TS, BOOL = "int", "float", "string", "timestamp", "bool"
NUMERIC = (INT, FLOAT)
TYPES = (STR, INT, FLOAT, BOOL, TS)


def kind_of(t):
    return "number" if t in NUMERIC else t


def assignable(declared, actual):
    """Can a value of type `actual` be stored in a slot of type `declared`?"""
    return declared == actual or (declared == FLOAT and actual == INT)


# ---------------------------------------------------------------- tokenizer

TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<string>'[^'\\]*')
  | (?P<dstring>"[^"\\]*")
  | (?P<number>(?:\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?))
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|==|!=|<|>|&|\||!|\(|\)|,|\[|\]|\*|\+|-|/)
""", re.VERBOSE)


class Tok:
    __slots__ = ("type", "value")

    def __init__(self, type_, value):
        self.type = type_
        self.value = value

    def __repr__(self):
        return f"{self.type}:{self.value}"


def tokenize(text):
    pos, out = 0, []
    while pos < len(text):
        m = TOKEN_RE.match(text, pos)
        if not m:
            raise DSLError(f"unexpected character {text[pos]!r}")
        pos = m.end()
        kind = m.lastgroup
        if kind == "ws":
            continue
        val = m.group(kind)
        if kind == "ident" and val in ("true", "false", "in"):
            kind = "kw"
        out.append(Tok(kind, val))
    out.append(Tok("eof", None))
    return out


# ---------------------------------------------------------------- AST

class Lit:
    def __init__(self, value, type_):
        self.value, self.type = value, type_


class Col:
    def __init__(self, name):
        self.name = name


class Call:
    def __init__(self, fn, args, target=None):
        self.fn, self.args, self.target = fn, args, target
        self.src_type = None


class BinOp:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Not:
    def __init__(self, operand):
        self.operand = operand


TRANSFORMS = ("len", "day", "month", "year", "round")
STR_FNS = ("starts_with", "ends_with", "contains")
FUNCTIONS = TRANSFORMS + STR_FNS + ("lag", "lead", "coalesce", "cast", "param")
CMP_OPS = ("<", "<=", ">", ">=", "==", "!=")
ARITH_OPS = ("+", "-", "*", "/")


class Parser:
    def __init__(self, tokens):
        self.toks = tokens
        self.i = 0

    def peek(self, offset=0):
        return self.toks[min(self.i + offset, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        if t.type != "eof":
            self.i += 1
        return t

    def expect(self, type_, value=None):
        t = self.next()
        if t.type != type_ or (value is not None and t.value != value):
            raise DSLError(f"expected {value or type_}, got {t.value!r}")
        return t

    def at(self, type_, value=None):
        t = self.peek()
        return t.type == type_ and (value is None or t.value == value)

    def expr(self):
        node = self.and_expr()
        while self.at("op", "|"):
            self.next()
            node = BinOp("|", node, self.and_expr())
        return node

    def and_expr(self):
        node = self.not_expr()
        while self.at("op", "&"):
            self.next()
            node = BinOp("&", node, self.not_expr())
        return node

    def not_expr(self):
        if self.at("op", "!"):
            self.next()
            return Not(self.not_expr())
        return self.cmp_expr()

    def cmp_expr(self):
        left = self.additive()
        t = self.peek()
        if t.type == "op" and t.value in CMP_OPS:
            self.next()
            return BinOp(t.value, left, self.additive())
        if t.type == "kw" and t.value == "in":
            self.next()
            return BinOp("in", left, self.additive())
        if t.type == "ident" and t.value in STR_FNS and not (
                self.peek(1).type == "op" and self.peek(1).value == "("):
            self.next()
            return Call(t.value, [left, self.additive()])
        return left

    def additive(self):
        node = self.term()
        while self.at("op", "+") or self.at("op", "-"):
            op = self.next().value
            node = BinOp(op, node, self.term())
        return node

    def term(self):
        node = self.unary()
        while self.at("op", "*") or self.at("op", "/"):
            op = self.next().value
            node = BinOp(op, node, self.unary())
        return node

    def unary(self):
        if self.at("op", "-"):
            self.next()
            operand = self.unary()
            if isinstance(operand, Lit) and operand.type in NUMERIC:
                return Lit(-operand.value, operand.type)
            return BinOp("-", Lit(0, INT), operand)
        return self.primary()

    def primary(self):
        t = self.next()
        if t.type == "string":
            return Lit(t.value[1:-1], STR)
        if t.type == "number":
            if re.fullmatch(r"\d+", t.value):
                return Lit(int(t.value), INT)
            return Lit(float(t.value), FLOAT)
        if t.type == "kw" and t.value in ("true", "false"):
            return Lit(t.value == "true", BOOL)
        if t.type == "op" and t.value == "(":
            node = self.expr()
            self.expect("op", ")")
            return node
        if t.type == "ident":
            if self.at("op", "("):
                fn = t.value
                if fn not in FUNCTIONS:
                    raise DSLError(f"unknown function {fn!r}")
                self.next()
                if fn == "cast":
                    e = self.expr()
                    self.expect("ident", "as")
                    target = self.expect("ident").value
                    if target not in TYPES:
                        raise DSLError(f"unknown type {target!r}")
                    self.expect("op", ")")
                    return Call("cast", [e], target)
                if fn == "param":
                    tok = self.next()
                    if tok.type not in ("string", "dstring"):
                        raise DSLError("param() requires a quoted name")
                    self.expect("op", ")")
                    return Call("param", [Lit(tok.value[1:-1], STR)])
                args = []
                if not self.at("op", ")"):
                    args.append(self.expr())
                    while self.at("op", ","):
                        self.next()
                        args.append(self.expr())
                self.expect("op", ")")
                return Call(fn, args)
            return Col(t.value)
        raise DSLError(f"unexpected token {t.value!r}")


def parse_expr(text):
    p = Parser(tokenize(text))
    e = p.expr()
    p.expect("eof")
    return e


def col_refs(node, out=None):
    if out is None:
        out = []
    if isinstance(node, Col):
        out.append(node.name)
    elif isinstance(node, Call):
        if node.fn != "param":
            for a in node.args:
                col_refs(a, out)
    elif isinstance(node, BinOp):
        col_refs(node.left, out)
        col_refs(node.right, out)
    elif isinstance(node, Not):
        col_refs(node.operand, out)
    return out


# ---------------------------------------------------------------- statements

AGG_FNS = ("average", "median", "sum", "count", "std", "var", "min", "max")
STMT_START = re.compile(r"^(filter|apply|group_by|window|aggregate|calc)(?![A-Za-z0-9_])")
IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
CALC_RE = re.compile(r"calc\s+(" + IDENT + r")\s*=(?!=)\s*(.+?)\s*:\s*(" + IDENT +
                     r")\s*@\s*stage\s*\(\s*(" + IDENT + r")\s*\)\s*", re.S)


def strip_comment(line):
    in_str = None
    for i, ch in enumerate(line):
        if in_str:
            if ch == in_str:
                in_str = None
        elif ch in "'\"":
            in_str = ch
        elif ch == "#":
            return line[:i]
    return line


def paren_depth(text):
    depth, in_str = 0, False
    for ch in text:
        if ch == "'":
            in_str = not in_str
        elif not in_str:
            if ch in "([":
                depth += 1
            elif ch in ")]":
                depth -= 1
    return depth


def split_statements(src):
    stmts = []
    cur = None
    for raw in src.splitlines():
        line = strip_comment(raw).strip()
        if not line:
            continue
        continuing = cur is not None and (
            paren_depth(cur) > 0 or cur.rstrip().endswith(",") or line.startswith(",")
            or not STMT_START.match(line))
        if continuing:
            cur = cur + " " + line
        else:
            if not STMT_START.match(line):
                raise DSLError(f"unknown statement: {line}")
            if cur is not None:
                stmts.append(cur)
            cur = line
    if cur is not None:
        stmts.append(cur)
    return stmts


def split_top_level(text, sep=","):
    parts, depth, in_str, buf = [], 0, False, []
    for ch in text:
        if ch == "'":
            in_str = not in_str
        elif not in_str:
            if ch in "([":
                depth += 1
            elif ch in ")]":
                depth -= 1
            elif ch == sep and depth == 0:
                parts.append("".join(buf))
                buf = []
                continue
        buf.append(ch)
    parts.append("".join(buf))
    return parts


def parse_group_col(c):
    c = c.strip()
    m = re.fullmatch(r"'(" + IDENT + r")'|\"(" + IDENT + r")\"|(" + IDENT + r")", c)
    if not m:
        raise DSLError(f"invalid group_by column: {c}")
    return next(g for g in m.groups() if g)


def parse_program(src, require_agg=True):
    program = {"steps": [], "group_by": None, "window": None, "aggregate": None,
               "calcs": [], "schema_calcs": [], "params": {}, "physical": None}
    for stmt in split_statements(src):
        kw = STMT_START.match(stmt).group(1)
        rest = stmt[len(kw):].strip()
        if kw == "aggregate":
            if program["aggregate"] is not None:
                raise DSLError("multiple aggregate statements")
            program["aggregate"] = parse_aggregate(rest)
        elif kw == "window":
            if program["window"] is not None:
                raise DSLError("multiple window statements")
            m = re.fullmatch(r"\(\s*(\d+)\s*([mhd])\s*\)", rest)
            if not m:
                raise DSLError(f"invalid window: {rest}")
            n = int(m.group(1))
            if n <= 0:
                raise DSLError("window duration must be positive")
            program["window"] = n * {"m": 60, "h": 3600, "d": 86400}[m.group(2)]
            program["window_text"] = f"{n}{m.group(2)}"
        elif kw == "group_by":
            if program["group_by"] is not None:
                raise DSLError("multiple group_by statements")
            m = re.fullmatch(r"\(\s*\[(.*)\]\s*\)", rest)
            if m:
                cols = [parse_group_col(c) for c in m.group(1).split(",")]
            else:
                m = re.fullmatch(r"\((.*)\)", rest)
                if not m:
                    raise DSLError(f"invalid group_by: {rest}")
                cols = [parse_group_col(m.group(1))]
            if len(set(cols)) != len(cols):
                raise DSLError("duplicate group_by column")
            program["group_by"] = cols
        elif kw == "filter":
            p = Parser(tokenize(rest))
            p.expect("op", "(")
            e = p.expr()
            p.expect("op", ")")
            p.expect("eof")
            program["steps"].append(("filter", e))
        elif kw == "apply":
            p = Parser(tokenize(rest))
            p.expect("op", "(")
            e = p.expr()
            p.expect("op", ",")
            name = p.expect("ident").value
            p.expect("op", ")")
            p.expect("eof")
            program["steps"].append(("apply", e, name))
        elif kw == "calc":
            m = CALC_RE.fullmatch(stmt)
            if not m:
                raise DSLError(f"invalid calc statement: {stmt}")
            name, expr_text, ty, stage = m.groups()
            if ty not in TYPES:
                raise DSLError(f"unknown type {ty!r}")
            if stage not in ("pre", "post_agg"):
                raise DSLError(f"unknown stage {stage!r}")
            program["calcs"].append((name, parse_expr(expr_text), ty, stage))
    if program["aggregate"] is None and require_agg:
        raise DSLError("missing aggregate statement")
    return program


def parse_aggregate(rest):
    if not rest:
        raise DSLError("empty aggregate list")
    aggs, seen = [], set()
    for part in split_top_level(rest):
        m = re.fullmatch(r"\s*(" + IDENT + r")\s*\(\s*(\*|" + IDENT + r")\s*\)\s+as\s+(" + IDENT + r")\s*",
                         part)
        if not m:
            raise DSLError(f"invalid aggregate entry: {part.strip()}")
        fn, col, alias = m.groups()
        if fn not in AGG_FNS:
            raise DSLError(f"unknown aggregate function {fn!r}")
        if col == "*" and fn != "count":
            raise DSLError(f"{fn}(*) is not allowed")
        if alias in seen:
            raise DSLError(f"duplicate alias {alias!r}")
        seen.add(alias)
        aggs.append((fn, col, alias))
    return aggs


# ---------------------------------------------------------------- blocks (schemas / pipeline)

BLOCK_START = re.compile(r"^\s*(schema|pipeline)(?![A-Za-z0-9_])", re.M)
SCHEMA_HDR = re.compile(r"schema\s+(" + IDENT + r")(?:\s+extends\s+(" + IDENT + r"))?\s*\{")
PIPE_HDR = re.compile(r"pipeline\s+(" + IDENT + r")\s+using\s+(" + IDENT + r")\s*\{")
FIELD_RE = re.compile(r"(" + IDENT + r")\s*:\s*(" + IDENT + r")\s*(?:=(?!=)\s*(.+))?", re.S)
PARAM_RE = re.compile(r"(" + IDENT + r")\s*(?::\s*(" + IDENT + r"))?\s*(?:=\s*(.+))?", re.S)


def is_block_source(src):
    for raw in src.splitlines():
        line = strip_comment(raw).strip()
        if line and BLOCK_START.match(line):
            return True
    return False


def collect_block(lines, i):
    """lines[i] is the first line after an opening '{'. Returns (body, next_index)."""
    body = []
    while i < len(lines) and lines[i] != "}":
        body.append(lines[i])
        i += 1
    if i >= len(lines):
        raise DSLError("unterminated block")
    return body, i + 1


def parse_block_source(src):
    lines = [strip_comment(l).strip() for l in src.splitlines()]
    lines = [l for l in lines if l]
    schemas, pipeline = {}, None
    i = 0
    while i < len(lines):
        line = lines[i]
        m = SCHEMA_HDR.fullmatch(line)
        if m:
            name, base = m.groups()
            if name in schemas:
                raise DSLError(f"duplicate schema {name!r}")
            body, i = collect_block(lines, i + 1)
            schemas[name] = (base, body)
            continue
        m = PIPE_HDR.fullmatch(line)
        if m:
            if pipeline is not None:
                raise DSLError("only one pipeline block is allowed")
            i += 1
            depth, inner = 1, []
            while i < len(lines):
                d = brace_delta(lines[i])
                if depth + d <= 0:
                    if lines[i] != "}":
                        raise DSLError(f"unexpected line: {lines[i]}")
                    depth = 0
                    break
                depth += d
                inner.append(lines[i])
                i += 1
            if depth != 0:
                raise DSLError("unterminated pipeline block")
            i += 1
            params, body, multi = split_pipeline_body(inner)
            pipeline = (m.group(1), m.group(2), params or [], body, multi)
            continue
        raise DSLError(f"unexpected line: {line}")
    if pipeline is None:
        raise DSLError("missing pipeline block")
    return schemas, pipeline


def resolve_schemas(schemas):
    resolved = {}

    def res(name, stack):
        if name in resolved:
            return resolved[name]
        if name not in schemas:
            raise DSLError(f"unknown schema {name!r}")
        if name in stack:
            raise DSLError(f"circular schema inheritance involving {name!r}")
        base, body = schemas[name]
        env = dict(res(base, stack + [name])) if base else {}
        declared_here = set()
        for line in body:
            m = FIELD_RE.fullmatch(line)
            if not m:
                raise DSLError(f"invalid schema field: {line}")
            fname, ftype, expr_text = m.groups()
            if ftype not in TYPES:
                raise DSLError(f"unknown type {ftype!r}")
            if fname in declared_here:
                raise DSLError(f"duplicate field {fname!r} in schema {name!r}")
            declared_here.add(fname)
            if fname in env:
                old = env[fname][0]
                if not (old == ftype or (old == INT and ftype == FLOAT)):
                    raise TypeErr(f"illegal override of {fname!r}: {old} -> {ftype}")
            expr = None
            if expr_text is not None:
                expr = parse_expr(expr_text)
                available = {k: v[0] for k, v in env.items() if k != fname}
                for ref in col_refs(expr):
                    if ref not in available:
                        raise DSLError(f"schema field {fname!r} references unknown field {ref!r}")
                t = typecheck(expr, available, Ctx(stage="pre", unknown=DSLError))
                if not assignable(ftype, t):
                    raise TypeErr(f"field {fname!r} declared {ftype} but expression is {t}")
            env[fname] = (ftype, expr)
        resolved[name] = env
        return env

    for n in schemas:
        res(n, [])
    return resolved


def parse_literal(text):
    p = Parser(tokenize(text))
    e = p.unary()
    p.expect("eof")
    if not isinstance(e, Lit):
        raise DSLError(f"param default must be a literal: {text}")
    return e


def parse_params(lines):
    decls = {}
    for line in lines:
        m = PARAM_RE.fullmatch(line)
        if not m:
            raise DSLError(f"invalid param declaration: {line}")
        name, ty, default = m.groups()
        if name in decls:
            raise DSLError(f"duplicate param {name!r}")
        if ty is not None and ty not in TYPES:
            raise DSLError(f"unknown type {ty!r}")
        lit = parse_literal(default) if default is not None else None
        if ty is None:
            ty = lit.type if lit is not None else STR
        decls[name] = (ty, lit)
    return decls


def parse_bool(s):
    v = s.strip().lower()
    if v in ("true", "1"):
        return True
    if v in ("false", "0"):
        return False
    return None


def parse_typed(raw, ty, ts_parser):
    """Parse a raw string into a value of the given type, or return None on failure."""
    if ty == STR:
        return raw
    if ty == INT:
        s = raw.strip()
        return int(s) if INT_RE.fullmatch(s) else None
    if ty == FLOAT:
        return parse_number(raw)
    if ty == BOOL:
        return parse_bool(raw)
    if ty == TS:
        return ts_parser(raw)
    return None


def resolve_params(decls, cli, ts_parser):
    values = {}
    for name, (ty, lit) in decls.items():
        if name in cli:
            v = parse_typed(cli[name], ty, ts_parser)
            if v is None:
                raise TypeErr(f"param {name!r}: cannot parse {cli[name]!r} as {ty}")
        elif lit is not None:
            if lit.type == STR and ty == TS:
                v = ts_parser(lit.value)
                if v is None:
                    raise TypeErr(f"param {name!r}: invalid timestamp default")
            elif assignable(ty, lit.type):
                v = float(lit.value) if ty == FLOAT else lit.value
            else:
                raise TypeErr(f"param {name!r}: default is not of type {ty}")
        else:
            raise DSLError(f"param {name!r} has no default and was not provided")
        values[name] = (ty, v)
    return values


def build_block_program(src, cli_params, ts_parser):
    schemas, (pname, using, param_lines, body, multi) = parse_block_source(src)
    resolved = resolve_schemas(schemas)
    if using not in resolved:
        raise DSLError(f"unknown schema {using!r}")
    program = parse_program("\n".join(body))
    env = resolved[using]
    program["physical"] = {k: t for k, (t, e) in env.items() if e is None}
    program["schema_calcs"] = [(k, e, t) for k, (t, e) in env.items() if e is not None]
    program["params"] = resolve_params(parse_params(param_lines), cli_params, ts_parser)
    program["multi"] = multi
    program["resolved"] = resolved
    program["using"] = using
    program["name"] = pname
    return program, {k: t for k, (t, e) in env.items()}


# ---------------------------------------------------------------- pipeline body (sources / with / join)

def brace_delta(text):
    d, in_str = 0, None
    for ch in text:
        if in_str:
            if ch == in_str:
                in_str = None
        elif ch in "'\"":
            in_str = ch
        elif ch == "{":
            d += 1
        elif ch == "}":
            d -= 1
    return d


def collect_balanced(lines, i):
    """lines[i] opens a '{'. Returns (inner_text, trailing_text, next_index)."""
    text = lines[i]
    depth = brace_delta(text)
    while depth > 0:
        i += 1
        if i >= len(lines):
            raise DSLError("unterminated block")
        text += "\n" + lines[i]
        depth += brace_delta(lines[i])
    start, end = text.index("{"), text.rindex("}")
    return text[start + 1:end], text[end + 1:].strip(), i + 1


BODY_KW = re.compile(r"^(params|sources|with|join)(?![A-Za-z0-9_])")
JOIN_TYPES = ("inner", "left", "right", "full")


def split_pipeline_body(lines):
    params, rest = None, []
    multi = {"sources": None, "withs": [], "joins": []}
    seen_other = False
    i = 0
    while i < len(lines):
        line = lines[i]
        m = BODY_KW.match(line)
        kw = m.group(1) if m else None
        if kw == "params" and re.match(r"params\s*\{", line):
            if params is not None:
                raise DSLError("duplicate params block")
            inner, trail, i = collect_balanced(lines, i)
            if trail:
                raise DSLError(f"unexpected text after params block: {trail}")
            params = [l.strip() for l in inner.splitlines() if l.strip()]
            continue
        if kw == "sources" and re.match(r"sources\s*\{", line):
            if multi["sources"] is not None:
                raise DSLError("duplicate sources block")
            if seen_other:
                raise DSLError("sources {} must appear before any other statement")
            inner, trail, i = collect_balanced(lines, i)
            if trail:
                raise DSLError(f"unexpected text after sources block: {trail}")
            multi["sources"] = parse_sources_block(inner)
            continue
        if kw == "with":
            mw = re.match(r"with\s+(" + IDENT + r")\s*\{", line)
            if not mw:
                raise DSLError(f"invalid with block: {line}")
            inner, trail, i = collect_balanced(lines, i)
            if trail:
                raise DSLError(f"unexpected text after with block: {trail}")
            multi["withs"].append((mw.group(1), parse_with_block(inner)))
            seen_other = True
            continue
        if kw == "join":
            text, i = collect_join(lines, i)
            multi["joins"].append(parse_join(text))
            seen_other = True
            continue
        rest.append(line)
        seen_other = True
        i += 1
    if multi["sources"] is not None and not multi["joins"]:
        raise DSLError("multi-source pipeline requires at least one join")
    if multi["joins"] and multi["sources"] is None:
        raise DSLError("join requires a sources {} block")
    if multi["withs"] and multi["sources"] is None:
        raise DSLError("with blocks require a sources {} block")
    return params, rest, multi


def parse_sources_block(inner):
    entries = [e.strip() for e in re.split(r"[,\n]", inner) if e.strip()]
    if not entries:
        raise DSLError("empty sources block")
    out, aliases = [], set()
    for e in entries:
        m = re.fullmatch(r"(" + IDENT + r")(?:\s+as\s+(" + IDENT + r"))?", e)
        if not m:
            raise DSLError(f"invalid source binding: {e}")
        name, alias = m.group(1), m.group(2) or m.group(1)
        if alias in aliases or alias == "_":
            raise DSLError(f"duplicate source alias {alias!r}")
        aliases.add(alias)
        out.append((name, alias))
    return out


def parse_with_block(inner):
    text = re.sub(r"\)\s+(?=(?:filter|apply|calc|group_by|window|aggregate)(?![A-Za-z0-9_]))",
                  ")\n", inner)
    prog = parse_program(text, require_agg=False)
    if prog["aggregate"] is not None or prog["group_by"] is not None or prog["window"] is not None:
        raise DSLError("with blocks only accept pre-stage calcs and filters")
    for name, _, _, stage in prog["calcs"]:
        if stage != "pre":
            raise TypeErr(f"calc {name!r}: only @stage(pre) calcs are allowed in with blocks")
    return prog


def collect_join(lines, i):
    parts = [lines[i]]
    i += 1
    while True:
        text = "\n".join(parts)
        pm = re.search(r"(?<![A-Za-z0-9_])project\s*\{", text)
        if pm and brace_delta(text) == 0:
            if i < len(lines) and re.fullmatch(r"as\s+" + IDENT, lines[i]) and \
                    text.rstrip().endswith("}"):
                parts.append(lines[i])
                i += 1
            return "\n".join(parts), i
        if i >= len(lines):
            if not pm:
                raise DSLError("join without project {}")
            raise DSLError("unterminated join statement")
        nxt = lines[i]
        if not pm and (STMT_START.match(nxt) or BODY_KW.match(nxt)):
            raise DSLError("join without project {}")
        parts.append(nxt)
        i += 1


def find_paren(text, start):
    """text[start] == '('; return index of the matching ')'."""
    depth, in_str = 0, None
    for j in range(start, len(text)):
        ch = text[j]
        if in_str:
            if ch == in_str:
                in_str = None
        elif ch in "'\"":
            in_str = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return j
    raise DSLError("unbalanced parentheses")


DOT = "__dot__"
QUAL_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z_][A-Za-z0-9_]*)\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)")


def qualify(text):
    """Rewrite `A.col` into a single identifier, outside of string literals."""
    out, buf, in_str = [], [], None
    for ch in text:
        if in_str:
            buf.append(ch)
            if ch == in_str:
                out.append("".join(buf))
                buf, in_str = [], None
        elif ch in "'\"":
            out.append(QUAL_RE.sub(r"\1" + DOT + r"\2", "".join(buf)))
            buf, in_str = [ch], ch
        else:
            buf.append(ch)
    tail = "".join(buf)
    out.append(tail if in_str else QUAL_RE.sub(r"\1" + DOT + r"\2", tail))
    return "".join(out)


DUR_UNITS = {"ms": 0.001, "s": 1, "m": 60, "min": 60, "h": 3600, "d": 86400}


def parse_rel_ref(text, pos):
    m = re.compile(r"\s*").match(text, pos)
    pos = m.end()
    if pos < len(text) and text[pos] == "(":
        end = find_paren(text, pos)
        inner = text[pos + 1:end].strip()
        return (inner if re.fullmatch(IDENT, inner) else "_"), end + 1
    m = re.compile(IDENT).match(text, pos)
    if not m:
        raise DSLError("join: expected a source or join alias")
    return m.group(0), m.end()


def parse_join(text):
    text = " ".join(text.split("\n"))
    m = re.match(r"join\s+", text)
    left, pos = parse_rel_ref(text, m.end())
    m = re.compile(r"\s+with\s+").match(text, pos)
    if not m:
        raise DSLError("join: expected 'with'")
    right, pos = parse_rel_ref(text, m.end())
    on_expr, within, jtype = None, None, None
    within_text, on_text = None, None
    while True:
        m = re.compile(r"\s*").match(text, pos)
        pos = m.end()
        if text.startswith("project", pos):
            break
        m = re.compile(r"on\s*\(").match(text, pos)
        if m:
            if on_expr is not None:
                raise DSLError("join: duplicate on clause")
            start = m.end() - 1
            end = find_paren(text, start)
            on_text = text[start + 1:end]
            on_expr = parse_expr(qualify(on_text))
            pos = end + 1
            continue
        m = re.compile(r"within\s+(\d+(?:\.\d+)?)\s*(ms|min|s|m|h|d)(?![A-Za-z0-9_])").match(text, pos)
        if m:
            if within is not None:
                raise DSLError("join: duplicate within clause")
            within = float(m.group(1)) * DUR_UNITS[m.group(2)]
            within_text = m.group(1) + m.group(2)
            pos = m.end()
            continue
        m = re.compile(r"type\s+(" + IDENT + r")").match(text, pos)
        if m:
            if jtype is not None:
                raise DSLError("join: duplicate type clause")
            jtype = m.group(1)
            if jtype not in JOIN_TYPES:
                raise DSLError(f"unknown join type {jtype!r}")
            pos = m.end()
            continue
        raise DSLError(f"invalid join clause near: {text[pos:pos + 30]!r}")
    if on_expr is None:
        raise DSLError("join requires an on (...) predicate")
    m = re.compile(r"project\s*\{").match(text, pos)
    if not m:
        raise DSLError("join without project {}")
    close = text.rindex("}")
    body = text[m.end():close]
    trail = text[close + 1:].strip()
    alias = None
    if trail:
        ma = re.fullmatch(r"as\s+(" + IDENT + r")", trail)
        if not ma:
            raise DSLError(f"unexpected text after project: {trail}")
        alias = ma.group(1)
    entries, names = [], set()
    for part in split_top_level(body):
        part = part.strip()
        if not part:
            continue
        mp = re.fullmatch(r"(.+?)\s+as\s+(" + IDENT + r")", part, re.S)
        if mp:
            expr_text, name = mp.group(1), mp.group(2)
        else:
            expr_text = part
            mc = re.fullmatch(r"(?:" + IDENT + r"\s*\.\s*)?(" + IDENT + r")", part)
            if not mc:
                raise DSLError(f"project entry needs an alias: {part}")
            name = mc.group(1)
        if name in names:
            raise DSLError(f"duplicate column {name!r} in project")
        names.add(name)
        entries.append((name, parse_expr(qualify(expr_text))))
    if not entries:
        raise DSLError("empty project {}")
    return {"left": left, "right": right, "on": on_expr, "within": within,
            "type": jtype or "inner", "project": entries, "alias": alias,
            "within_text": within_text, "on_text": on_text}


# ---------------------------------------------------------------- type checking

class Ctx:
    def __init__(self, params=None, stage=None, unknown=TypeErr):
        self.params = params or {}
        self.stage = stage
        self.unknown = unknown


DEFAULT_CTX = Ctx()
CASTABLE = {
    STR: TYPES,
    INT: (STR, INT, FLOAT, BOOL),
    FLOAT: (STR, INT, FLOAT, BOOL),
    BOOL: (STR, INT, FLOAT, BOOL),
    TS: (STR, TS),
}


def typecheck(node, schema, ctx=DEFAULT_CTX):
    if isinstance(node, Lit):
        return node.type
    if isinstance(node, Col):
        if node.name not in schema:
            raise ctx.unknown(f"unknown column {node.name!r}")
        return schema[node.name]
    if isinstance(node, Not):
        if typecheck(node.operand, schema, ctx) != BOOL:
            raise TypeErr("'!' requires a boolean operand")
        return BOOL
    if isinstance(node, Call):
        fn = node.fn
        if fn == "param":
            name = node.args[0].value
            if name not in ctx.params:
                raise DSLError(f"unknown param {name!r}")
            return ctx.params[name][0]
        if fn in ("lag", "lead"):
            if ctx.stage != "post":
                raise DSLError(f"{fn}() is only allowed in @stage(post_agg) calcs")
            if len(node.args) != 2:
                raise DSLError(f"{fn}() takes 2 arguments")
            inner = typecheck(node.args[0], schema, ctx)
            k = node.args[1]
            if isinstance(k, Lit):
                if k.type != INT:
                    raise TypeErr(f"{fn}() offset must be an int")
                if k.value <= 0:
                    raise DSLError(f"{fn}() offset must be positive")
            elif isinstance(k, Call) and k.fn == "param":
                kt = typecheck(k, schema, ctx)
                if kt != INT:
                    raise TypeErr(f"{fn}() offset param must be an int")
                if ctx.params[k.args[0].value][1] <= 0:
                    raise TypeErr(f"{fn}() offset must be positive")
            else:
                typecheck(k, schema, ctx)
                raise TypeErr(f"{fn}() offset must be an int literal or int param")
            return inner
        args = [typecheck(a, schema, ctx) for a in node.args]
        if fn == "len":
            if len(args) != 1 or args[0] != STR:
                raise TypeErr("len() requires a string argument")
            return INT
        if fn in ("day", "month", "year"):
            if len(args) != 1 or args[0] != TS:
                raise TypeErr(f"{fn}() requires a timestamp argument")
            return INT
        if fn == "round":
            if len(args) not in (1, 2) or args[0] not in NUMERIC:
                raise TypeErr("round() requires a numeric argument")
            if len(args) == 2 and not (isinstance(node.args[1], Lit) and node.args[1].type == INT):
                raise TypeErr("round() digits must be an integer literal")
            return FLOAT
        if fn in STR_FNS:
            if len(args) != 2 or args[0] != STR or args[1] != STR:
                raise TypeErr(f"{fn}() requires two string arguments")
            return BOOL
        if fn == "coalesce":
            if len(args) != 2:
                raise DSLError("coalesce() takes 2 arguments")
            if args[0] == args[1]:
                return args[0]
            if args[0] in NUMERIC and args[1] in NUMERIC:
                return FLOAT
            raise TypeErr(f"coalesce() type mismatch: {args[0]} vs {args[1]}")
        if fn == "cast":
            src = args[0]
            if src not in CASTABLE[node.target]:
                raise TypeErr(f"cannot cast {src} to {node.target}")
            node.src_type = src
            return node.target
        raise DSLError(f"unknown function {fn!r}")
    if isinstance(node, BinOp):
        lt = typecheck(node.left, schema, ctx)
        rt = typecheck(node.right, schema, ctx)
        op = node.op
        if op in ("&", "|"):
            if lt != BOOL or rt != BOOL:
                raise TypeErr(f"'{op}' requires boolean operands")
            return BOOL
        if op in ARITH_OPS:
            if lt not in NUMERIC or rt not in NUMERIC:
                raise TypeErr(f"'{op}' requires numeric operands")
            if op == "/":
                return FLOAT
            return INT if lt == INT and rt == INT else FLOAT
        if op == "in":
            if not (isinstance(node.left, Lit) and lt == STR):
                raise TypeErr("left side of 'in' must be a string literal")
            if isinstance(node.right, Lit) or rt != STR:
                raise TypeErr("right side of 'in' must be a string column")
            return BOOL
        if kind_of(lt) != kind_of(rt):
            raise TypeErr(f"cannot compare {lt} with {rt}")
        if lt == BOOL and op not in ("==", "!="):
            raise TypeErr("booleans only support == and !=")
        return BOOL
    raise DSLError("invalid expression")


# ---------------------------------------------------------------- evaluation

def round_half_away(x, digits):
    if not math.isfinite(x):
        raise RuntimeErr("non-finite value in round()")
    # decimal on the shortest repr avoids binary artifacts (e.g. 1.25 -> 1.3)
    d = Decimal(repr(abs(x))).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    r = float(d)
    r = math.copysign(r, x) if r != 0 else 0.0
    if not math.isfinite(r):
        raise RuntimeErr("non-finite result in round()")
    return r


def do_cast(v, src, target):
    if v is None:
        return None
    if target == STR:
        if isinstance(v, datetime):
            return fmt_ts(v)
        if isinstance(v, bool):
            return "true" if v else "false"
        return str(v)
    if src == STR:
        r = parse_typed(v, target, TsParser(timezone.utc, None))
        if r is None:
            raise RuntimeErr(f"cannot cast {v!r} to {target}")
        return r
    if target == INT:
        if isinstance(v, float) and not math.isfinite(v):
            raise RuntimeErr("cannot cast non-finite value to int")
        return int(v)
    if target == FLOAT:
        return float(v)
    if target == BOOL:
        return bool(v)
    return v


def check_finite(v):
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("non-finite arithmetic result")
    return v


def evaluate(node, row, ctx=None):
    if isinstance(node, Lit):
        return node.value
    if isinstance(node, Col):
        return row[node.name]
    if isinstance(node, Not):
        v = evaluate(node.operand, row, ctx)
        return None if v is None else not v
    if isinstance(node, Call):
        fn = node.fn
        if fn == "param":
            return ctx["params"][node.args[0].value][1]
        if fn in ("lag", "lead"):
            k = evaluate(node.args[1], row, ctx)
            idx = ctx["idx"]
            j = idx - k if fn == "lag" else idx + k
            rows = ctx["rows"]
            if 0 <= j < len(rows):
                return evaluate(node.args[0], rows[j], dict(ctx, idx=j))
            return None
        if fn == "coalesce":
            v = evaluate(node.args[0], row, ctx)
            if v is None or (isinstance(v, float) and not math.isfinite(v)):
                return evaluate(node.args[1], row, ctx)
            return v
        args = [evaluate(a, row, ctx) for a in node.args]
        if fn == "cast":
            return do_cast(args[0], node.src_type, node.target)
        if any(a is None for a in args):
            return None
        if fn == "len":
            return len(args[0])
        if fn == "day":
            return args[0].astimezone(timezone.utc).day
        if fn == "month":
            return args[0].astimezone(timezone.utc).month
        if fn == "year":
            return args[0].astimezone(timezone.utc).year
        if fn == "round":
            return round_half_away(float(args[0]), args[1] if len(args) > 1 else 0)
        if fn == "starts_with":
            return args[0].startswith(args[1])
        if fn == "ends_with":
            return args[0].endswith(args[1])
        if fn == "contains":
            return args[1] in args[0]
    if isinstance(node, BinOp):
        op = node.op
        if op in ("&", "|"):
            a = evaluate(node.left, row, ctx)
            short = (op == "&" and a is False) or (op == "|" and a is True)
            if short:
                return a
            b = evaluate(node.right, row, ctx)
            if op == "&":
                if b is False:
                    return False
                return None if (a is None or b is None) else True
            if b is True:
                return True
            return None if (a is None or b is None) else False
        a = evaluate(node.left, row, ctx)
        b = evaluate(node.right, row, ctx)
        if a is None or b is None:
            return None
        if op == "+":
            return check_finite(a + b)
        if op == "-":
            return check_finite(a - b)
        if op == "*":
            return check_finite(a * b)
        if op == "/":
            if b == 0:
                raise RuntimeErr("division by zero")
            return check_finite(a / b)
        if op == "in":
            return a in b
        if op == "<":
            return a < b
        if op == "<=":
            return a <= b
        if op == ">":
            return a > b
        if op == ">=":
            return a >= b
        if op == "==":
            return a == b
        if op == "!=":
            return a != b
    raise RuntimeErr("invalid expression")


# ---------------------------------------------------------------- CSV loading

REQUIRED = ("timestamp", "location", "item", "price", "quantity", "unit", "category")
INT_RE = re.compile(r"[+-]?\d+")


def parse_number(s):
    s = s.strip()
    try:
        v = float(s)
    except ValueError:
        return None
    if not math.isfinite(v):
        return None
    return v


class TsParser:
    def __init__(self, tz, fmt):
        self.tz = tz
        self.fmt = fmt

    def __call__(self, s):
        s = s.strip()
        try:
            if self.fmt:
                dt = datetime.strptime(s, self.fmt)
            else:
                dt = datetime.fromisoformat(s)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=self.tz)
        return dt.astimezone(timezone.utc)


# ---------------------------------------------------------------- input discovery

TEXT_EXTS = ((".csv.gz", "csv", True), (".tsv.gz", "tsv", True), (".csv", "csv", False),
             (".tsv", "tsv", False), (".parquet", "parquet", False))
NULL_DEFAULTS = ("null", "NULL", "NaN")


def detect_format(path, forced):
    """Return (format, gzipped) for a path, or None if the extension is unsupported."""
    low = path.lower()
    for ext, fmt, gz in TEXT_EXTS:
        if low.endswith(ext):
            return fmt, gz
    if forced and forced != "auto":
        return forced, low.endswith(".gz")
    return None


def expand_inputs(specs, recursive, forced):
    """Resolve --input arguments into a sorted, de-duplicated list of (path, fmt, gz)."""
    found = {}

    def add(p, explicit):
        det = detect_format(p, forced)
        if det is None:
            # An explicitly named file must be readable; files discovered by
            # directory traversal or glob expansion that are not data files
            # (README.md, _SUCCESS markers, ...) are simply not part of the set.
            if explicit:
                raise IOErr(f"cannot determine format of {p} (use --format csv|tsv|parquet)")
            return
        real = os.path.realpath(p)
        if real not in found or p < found[real][0]:
            found[real] = (p, det[0], det[1])

    def walk_dir(d):
        for root, dirs, files in os.walk(d):
            dirs.sort()
            for name in sorted(files):
                if name.startswith("."):
                    continue
                add(os.path.normpath(os.path.join(root, name)), False)
            if not recursive:
                dirs[:] = []

    for spec in specs:
        if os.path.isdir(spec):
            walk_dir(spec)
        elif os.path.isfile(spec):
            add(os.path.normpath(spec), True)
        elif glob.has_magic(spec):
            # A glob matching nothing contributes nothing to the union; the
            # overall input set must still be non-empty (checked below).
            matches = sorted(glob.glob(spec, recursive=True))
            for m in matches:
                if os.path.isdir(m):
                    walk_dir(m)
                elif os.path.isfile(m):
                    add(os.path.normpath(m), False)
        else:
            raise IOErr(f"input not found: {spec}")
    if not found:
        raise IOErr("no input files found")
    return sorted(found.values())


# ---------------------------------------------------------------- record reading

class BadRecord(Exception):
    def __init__(self, cls, message, column=None, value=None):
        super().__init__(message)
        self.cls = cls
        self.column = column
        self.value = value


class Source:
    """Records from one file: header list plus (line, row_index, {col: raw}) tuples.
    For Parquet, raw values are (value, dsl_type_or_None) pairs."""

    def __init__(self, path, fmt, header, records):
        self.path = path
        self.fmt = fmt
        self.header = header
        self.records = records


def read_text(path, fmt, gz):
    delim = "\t" if fmt == "tsv" else ","
    try:
        if gz:
            f = gzip.open(path, "rt", encoding="utf-8-sig", newline="")
        else:
            f = open(path, "r", encoding="utf-8-sig", newline="")
        with f:
            reader = csv.reader(f, delimiter=delim, quotechar='"', doublequote=True)
            rows = []
            prev = 0
            for r in reader:
                rows.append((prev + 1, r))
                prev = reader.line_num
    except (OSError, UnicodeDecodeError, csv.Error, EOFError, gzip.BadGzipFile) as e:
        raise IOErr(f"cannot read {path}: {e}")
    if not rows:
        raise IOErr(f"{path}: empty file (header row required)")
    header = [h.strip() for h in rows[0][1]]
    if len(set(header)) != len(header):
        raise IOErr(f"{path}: duplicate header")
    records = []
    for idx, (line, r) in enumerate(rows[1:], start=1):
        if not r or (len(r) == 1 and not r[0].strip()):
            continue
        if len(r) != len(header):
            records.append((line, idx, BadRecord(
                "PARSE_TYPE_MISMATCH", f"row has {len(r)} fields, expected {len(header)}")))
            continue
        records.append((line, idx, dict(zip(header, r))))
    return Source(path, fmt, header, records)


def arrow_dsl_type(pa, t):
    if pa.types.is_dictionary(t):
        t = t.value_type
    if pa.types.is_boolean(t):
        return BOOL
    if pa.types.is_integer(t):
        return INT
    if pa.types.is_floating(t):
        return FLOAT
    if pa.types.is_string(t) or pa.types.is_large_string(t) or pa.types.is_binary(t) \
            or pa.types.is_large_binary(t):
        return STR
    if pa.types.is_timestamp(t):
        return TS
    return None


TS_UNITS = {"s": 1_000_000, "ms": 1_000, "us": 1, "ns": None}


def read_parquet(path, tz):
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        raise IOErr("reading Parquet requires the 'pyarrow' package")
    try:
        table = pq.read_table(path)
    except Exception as e:
        raise IOErr(f"cannot read Parquet {path}: {e}")
    header = list(table.column_names)
    cols = {}
    for name in header:
        col = table.column(name)
        t = col.type
        if pa.types.is_dictionary(t):
            col = col.cast(t.value_type)
            t = t.value_type
        dt = arrow_dsl_type(pa, t)
        try:
            if dt == TS:
                raw = col.cast(pa.int64()).to_pylist()
                unit = t.unit
                vals = []
                for v in raw:
                    if v is None:
                        vals.append(None)
                        continue
                    us = v // 1000 if unit == "ns" else v * TS_UNITS[unit]
                    if t.tz is None:
                        local = datetime(1970, 1, 1) + timedelta(microseconds=us)
                        vals.append(local.replace(tzinfo=tz).astimezone(timezone.utc))
                    else:
                        vals.append(EPOCH + timedelta(microseconds=us))
            else:
                vals = col.to_pylist()
                if dt == STR:
                    vals = [v.decode("utf-8", "replace") if isinstance(v, (bytes, bytearray)) else v
                            for v in vals]
                elif dt == FLOAT:
                    vals = [None if v is not None and not math.isfinite(v) else v for v in vals]
                elif dt is None:
                    vals = [None if v is None else repr(v) for v in vals]
        except Exception as e:
            raise IOErr(f"cannot read Parquet column {name!r} in {path}: {e}")
        cols[name] = (vals, dt)
    records = []
    for i in range(table.num_rows):
        records.append((None, i + 1, {n: (cols[n][0][i], cols[n][1]) for n in header}))
    return Source(path, "parquet", header, records)


def read_sources(files, tz, source="default"):
    return [load_file(path, fmt, gz, tz, source) for path, fmt, gz in files]


# ---------------------------------------------------------------- conversion

def convert_text(raw, ty, nulls, ts_parser):
    if raw == "" or raw in nulls:
        return None
    if ty != STR and not raw.strip():
        return None
    v = parse_typed(raw, ty, ts_parser)
    if v is None:
        if ty == TS:
            raise BadRecord("TIMESTAMP_PARSE_ERROR", f"cannot parse timestamp {raw!r}")
        raise BadRecord("PARSE_TYPE_MISMATCH", f"cannot parse {raw!r} as {ty}")
    if ty == FLOAT:
        v = float(v)
    return v


def convert_parquet(cell, ty):
    v, src = cell
    if v is None:
        return None
    if src == ty:
        return v
    if ty == FLOAT and src == INT:
        return float(v)
    raise BadRecord("PARQUET_TYPE_MISMATCH",
                    f"Parquet column of type {src or 'unsupported'} cannot be read as {ty}")


def infer_legacy_types(sources, ts_parser, nulls):
    """Column types for the schema-less (Part 1) mode."""
    fixed = {"timestamp": TS, "price": FLOAT, "quantity": FLOAT,
             "location": STR, "item": STR, "unit": STR, "category": STR}
    for s in sources:
        missing = [c for c in REQUIRED if c not in s.header]
        if missing:
            raise IOErr(f"{s.path}: missing required columns: {', '.join(missing)}")
    types = dict(fixed)
    extras = []
    for s in sources:
        for h in s.header:
            if h not in types and h not in extras:
                extras.append(h)
    for col in extras:
        text_vals, pq_types = [], set()
        for s in sources:
            if col not in s.header:
                continue
            for _, _, rec in s.records:
                if isinstance(rec, BadRecord):
                    continue
                v = rec[col]
                if s.fmt == "parquet":
                    if v[1] is not None:
                        pq_types.add(v[1])
                elif v != "" and v not in nulls:
                    text_vals.append(v)
        if text_vals:
            types[col] = infer_type(text_vals, ts_parser)
        elif len(pq_types) == 1:
            types[col] = pq_types.pop()
        elif pq_types <= {INT, FLOAT} and pq_types:
            types[col] = FLOAT
        else:
            types[col] = STR
    return types


def build_rows(sources, types, nulls, ts_parser, strict, bad):
    """Convert raw records to typed rows. Returns list of (row, meta)."""
    out = []
    for s in sources:
        absent = [c for c in types if c not in s.header]
        if absent and strict:
            raise TypeErr(f"{s.path}: missing column(s): {', '.join(absent)}")
        for line, idx, rec in s.records:
            meta = (s.path, line, idx)
            try:
                if isinstance(rec, BadRecord):
                    raise rec
                row = {}
                for col, ty in types.items():
                    if col not in rec:
                        row[col] = None
                        continue
                    try:
                        if s.fmt == "parquet":
                            row[col] = convert_parquet(rec[col], ty)
                        else:
                            row[col] = convert_text(rec[col], ty, nulls, ts_parser)
                    except BadRecord as b:
                        b.column = col
                        b.value = rec[col][0] if s.fmt == "parquet" else rec[col]
                        raise
            except BadRecord as b:
                report_bad(bad, strict, meta, b.cls, str(b), b.column, b.value)
                continue
            out.append((row, meta))
    note_rows(out)
    return out


BAD_CODES = {"RUNTIME_ERROR": RuntimeErr}


def report_bad(bad, strict, meta, cls, message, column=None, value=None):
    path, line, idx = meta
    if strict:
        err = BAD_CODES.get(cls, TypeErr)
        where = f"{path}:{line}" if line is not None else f"{path}#row{idx}"
        raise err(f"{cls} at {where}: {message}")
    if isinstance(value, datetime):
        value = fmt_ts(value)
    elif value is not None and not isinstance(value, (str, int, float, bool)):
        value = repr(value)
    if isinstance(value, float) and not math.isfinite(value):
        value = repr(value)
    bad.append({
        "file": path,
        "line": line,
        "row": idx,
        "error": cls,
        "message": message,
        "context": {"column": column, "value": value},
    })


def write_bad(path, bad):
    if not path or not bad:
        return
    bad = sorted(bad, key=lambda b: (b["file"], b["line"] if b["line"] is not None else b["row"],
                                     b["row"]))
    try:
        with open(path, "w", encoding="utf-8") as f:
            for b in bad:
                b = {k: v for k, v in b.items() if not k.startswith("_")}
                f.write(json.dumps(b, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError as e:
        raise IOErr(f"cannot write bad records {path}: {e}")



def infer_type(values, ts_parser):
    vals = [v.strip() for v in values]
    if vals and all(INT_RE.fullmatch(v) for v in vals):
        return INT
    if vals and all(parse_number(v) is not None for v in vals):
        return FLOAT
    if vals and all(re.match(r"\d", v) and ts_parser(v) is not None for v in vals):
        return TS
    return STR


# ---------------------------------------------------------------- aggregation

def compute_agg(fn, values, col_type, n_rows):
    if fn == "count":
        return n_rows if values is None else len(values)
    if not values:
        return None
    n = len(values)
    floats = any(isinstance(v, float) for v in values)
    if fn == "sum":
        res = math.fsum(values) if floats else sum(values)
    elif fn == "min":
        res = min(values)
    elif fn == "max":
        res = max(values)
    elif fn == "average":
        res = math.fsum(float(v) for v in values) / n
    elif fn == "median":
        s = sorted(values)
        mid = n // 2
        res = float(s[mid]) if n % 2 else (s[mid - 1] + s[mid]) / 2.0
    elif fn in ("var", "std"):
        mean = math.fsum(float(v) for v in values) / n
        var = math.fsum((v - mean) ** 2 for v in sorted(values)) / n
        res = var if fn == "var" else math.sqrt(var)
    else:
        raise DSLError(f"unknown aggregate {fn}")
    if isinstance(res, float) and not math.isfinite(res):
        raise RuntimeErr(f"{fn} produced a non-finite value")
    return res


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
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("non-finite value in output")
    return v


def sort_key_value(v):
    if v is None:
        return (0, 0)
    if isinstance(v, datetime):
        return (1, v.timestamp())
    return (1, v)


def coerce(v, ty):
    if ty == FLOAT and isinstance(v, int) and not isinstance(v, bool):
        return float(v)
    return v


# ---------------------------------------------------------------- main pipeline

def check(program, types):
    """Static checks. Returns the row schema after pre-processing steps."""
    params = program["params"]
    schema = dict(types)
    calcs = program["calcs"]
    names = [c[0] for c in calcs]
    if len(set(names)) != len(names):
        raise DSLError("duplicate calc name")
    pre_ctx = Ctx(params, "pre", DSLError)
    for name, expr, ty, stage in calcs:
        if stage != "pre":
            continue
        if name in schema:
            raise DSLError(f"calc {name!r} collides with an existing field")
        for ref in col_refs(expr):
            if ref not in schema:
                raise DSLError(f"calc {name!r} references unknown field {ref!r}")
        t = typecheck(expr, schema, pre_ctx)
        if not assignable(ty, t):
            raise TypeErr(f"calc {name!r} declared {ty} but expression is {t}")
        schema[name] = ty

    row_ctx = Ctx(params, "pre", TypeErr)
    for step in program["steps"]:
        if step[0] == "filter":
            if typecheck(step[1], schema, row_ctx) != BOOL:
                raise TypeErr("filter expression must be boolean")
        else:
            schema[step[2]] = typecheck(step[1], schema, row_ctx)
    group_cols = program["group_by"] or []
    for c in group_cols:
        if c not in schema:
            raise TypeErr(f"unknown group_by column {c!r}")
    if program["window"] is not None and schema.get("timestamp") != TS:
        raise TypeErr("window requires a timestamp field named 'timestamp'")
    for fn, col, alias in program["aggregate"]:
        if col == "*":
            continue
        if col not in schema:
            raise TypeErr(f"unknown column {col!r} in aggregate")
        if fn != "count" and schema[col] not in NUMERIC:
            raise TypeErr(f"{fn}({col}) requires a numeric column, got {schema[col]}")
    if program["group_by"] is not None or program["window"] is not None:
        for alias in [a for _, _, a in program["aggregate"]]:
            if alias in group_cols or alias in ("window_start", "window_end") and program["window"]:
                raise DSLError(f"alias {alias!r} collides with an output key")

    post_env = {}
    if program["window"] is not None:
        post_env["window_start"] = TS
        post_env["window_end"] = TS
    for c in group_cols:
        post_env[c] = schema[c]
    for fn, col, alias in program["aggregate"]:
        post_env[alias] = agg_type(fn, None if col == "*" else schema[col])
    post_ctx = Ctx(params, "post", TypeErr)
    for name, expr, ty, stage in calcs:
        if stage != "post_agg":
            continue
        if name in post_env:
            raise DSLError(f"calc {name!r} collides with an output key")
        t = typecheck(expr, post_env, post_ctx)
        if not assignable(ty, t):
            raise TypeErr(f"calc {name!r} declared {ty} but expression is {t}")
        post_env[name] = ty
    return schema


def row_stage(program, ectx, r):
    """Pre-aggregation processing of one row; returns the row or None if filtered."""
    pre = [(n, e, t) for n, e, t, s in program["calcs"] if s == "pre"]
    r = dict(r)
    for name, expr, ty in list(program.get("schema_calcs", [])) + pre:
        r[name] = coerce(evaluate(expr, r, ectx), ty)
    for step in program["steps"]:
        if step[0] == "filter":
            if evaluate(step[1], r, ectx) is not True:
                return None
        else:
            r[step[2]] = evaluate(step[1], r, ectx)
    return r


def execute(program, schema, rows, strict=True, bad=None):
    """`rows` is a list of (row, meta) pairs."""
    ectx = {"params": program["params"]}
    kept = []
    for r, meta in rows:
        try:
            out = row_stage(program, ectx, r)
        except (RuntimeErr, ArithmeticError, ValueError) as e:
            report_bad(bad, strict, meta, "RUNTIME_ERROR", str(e))
            continue
        except TypeError as e:
            report_bad(bad, strict, meta, "TYPE_ERROR", str(e))
            continue
        if out is not None:
            if program["window"] is not None and out.get("timestamp") is None:
                report_bad(bad, strict, meta, "MISSING_REQUIRED_FIELD",
                           "row has no timestamp and cannot be windowed", "timestamp", None)
                continue
            kept.append(out)
    rows = kept

    group_cols = program["group_by"] or []
    width = program["window"]
    buckets = {}
    order = []
    for r in rows:
        key = []
        if width is not None:
            secs = (r["timestamp"] - EPOCH) // timedelta(seconds=1)
            key.append(secs // width * width)
        key.extend(r[c] for c in group_cols)
        key = tuple(key)
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(r)

    aggs = sorted(program["aggregate"], key=lambda a: a[2])

    def make_aggs(bucket_rows):
        out = {}
        for fn, col, alias in aggs:
            if col == "*":
                out[alias] = compute_agg(fn, None, None, len(bucket_rows))
            else:
                vals = [r[col] for r in bucket_rows if r[col] is not None]
                out[alias] = compute_agg(fn, vals, schema[col], len(bucket_rows))
        return out

    single = width is None and not group_cols
    objs = []
    if single:
        objs.append(make_aggs(rows))
    else:
        keys = sorted(order, key=lambda k: tuple(sort_key_value(v) for v in k))
        for key in keys:
            obj = {}
            idx = 0
            if width is not None:
                start = EPOCH + timedelta(seconds=key[0])
                obj["window_start"] = start
                obj["window_end"] = start + timedelta(seconds=width)
                idx = 1
            for c, v in zip(group_cols, key[idx:]):
                obj[c] = v
            obj.update(make_aggs(buckets[key]))
            objs.append(obj)

    post = [(n, e, t) for n, e, t, s in program["calcs"] if s == "post_agg"]
    for name, expr, ty in post:
        for i, obj in enumerate(objs):
            ctx = dict(ectx, rows=objs, idx=i)
            obj[name] = coerce(evaluate(expr, obj, ctx), ty)
    post_names = sorted(n for n, _, _ in post)

    result = []
    for obj in objs:
        out = {}
        base_keys = [k for k in obj if k not in post_names]
        for k in base_keys + post_names:
            out[k] = to_json_value(obj[k])
        result.append(out)
    return result[0] if single else result




# ---------------------------------------------------------------- ingest config

def _yaml_scalar(tok):
    t = tok.strip()
    if t == "" or t in ("~", "null", "Null", "NULL"):
        return None
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "'\"":
        if t[0] == '"':
            try:
                return json.loads(t)
            except ValueError:
                raise ConfigErr(f"invalid quoted string {t}")
        return t[1:-1].replace("''", "'")
    if t in ("true", "True", "TRUE", "yes", "Yes"):
        return True
    if t in ("false", "False", "FALSE", "no", "No"):
        return False
    if re.fullmatch(r"[+-]?\d+", t):
        return int(t)
    if re.fullmatch(r"[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?", t):
        return float(t)
    if t[0] in "[{":
        return _yaml_flow(t)
    return t


def _split_flow(text):
    parts, depth, in_str, buf = [], 0, None, []
    for ch in text:
        if in_str:
            if ch == in_str:
                in_str = None
        elif ch in "'\"":
            in_str = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    if in_str or depth:
        raise ConfigErr("malformed flow collection")
    parts.append("".join(buf))
    if parts and not parts[-1].strip():
        parts.pop()
    return parts


def _split_key(text):
    """Split 'key: value' at the first top-level ': ' (or trailing ':')."""
    in_str = None
    depth = 0
    for j, ch in enumerate(text):
        if in_str:
            if ch == in_str:
                in_str = None
        elif ch in "'\"":
            in_str = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == ":" and depth == 0 and (j + 1 == len(text) or text[j + 1] in " \t"):
            return _yaml_scalar(text[:j]), text[j + 1:].strip()
    return None


def _yaml_flow(t):
    t = t.strip()
    if t[0] == "[":
        if not t.endswith("]"):
            raise ConfigErr("malformed flow sequence")
        return [_yaml_scalar(p) for p in _split_flow(t[1:-1])]
    if not t.endswith("}"):
        raise ConfigErr("malformed flow mapping")
    out = {}
    for p in _split_flow(t[1:-1]):
        kv = _split_key(p.strip())
        if kv is None:
            raise ConfigErr(f"malformed flow mapping entry {p.strip()!r}")
        out[kv[0]] = _yaml_scalar(kv[1])
    return out


def _strip_yaml_comment(line):
    in_str = None
    for j, ch in enumerate(line):
        if in_str:
            if ch == in_str:
                in_str = None
        elif ch in "'\"":
            in_str = ch
        elif ch == "#" and (j == 0 or line[j - 1] in " \t"):
            return line[:j]
    return line


def _flow_depth(text):
    in_str, depth = None, 0
    for ch in text:
        if in_str:
            if ch == in_str:
                in_str = None
        elif ch in "'\"":
            in_str = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
    return depth


def mini_yaml(text):
    """A small YAML subset: block mappings/sequences, flow collections, scalars."""
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = []
    pending = None  # (indent, content, depth) of an unterminated flow collection
    for raw in text.splitlines():
        line = _strip_yaml_comment(raw).rstrip()
        if pending is not None:
            if line.strip():
                ind, content, _ = pending
                content = content + " " + line.strip()
                depth = _flow_depth(content)
                pending = (ind, content, depth)
                if depth <= 0:
                    lines.append((ind, content))
                    pending = None
            continue
        if "\t" in raw[:len(raw) - len(raw.lstrip())]:
            raise ConfigErr("tabs are not allowed for YAML indentation")
        if not line.strip() or line.strip() in ("---", "..."):
            continue
        ind, content = len(line) - len(line.lstrip(" ")), line.strip()
        depth = _flow_depth(content)
        if depth > 0:
            pending = (ind, content, depth)
            continue
        lines.append((ind, content))
    if pending is not None:
        raise ConfigErr("unterminated flow collection")
    pos = [0]

    def parse_block(indent):
        if pos[0] >= len(lines):
            return None
        ind, content = lines[pos[0]]
        if ind < indent:
            return None
        if content.startswith("- ") or content == "-":
            return parse_seq(ind)
        return parse_map(ind)

    def parse_value(rest, parent_indent):
        if rest == "":
            if pos[0] < len(lines) and lines[pos[0]][0] > parent_indent:
                return parse_block(lines[pos[0]][0])
            if pos[0] < len(lines) and lines[pos[0]][0] == parent_indent and \
                    lines[pos[0]][1].startswith("-"):
                return parse_seq(parent_indent)
            return None
        return _yaml_scalar(rest)

    def parse_map(indent):
        out = {}
        while pos[0] < len(lines):
            ind, content = lines[pos[0]]
            if ind < indent:
                break
            if ind > indent or content.startswith("- "):
                raise ConfigErr(f"bad indentation near {content!r}")
            kv = _split_key(content)
            if kv is None:
                raise ConfigErr(f"expected 'key: value' near {content!r}")
            pos[0] += 1
            out[kv[0]] = parse_value(kv[1], indent)
        return out

    def parse_seq(indent):
        out = []
        while pos[0] < len(lines):
            ind, content = lines[pos[0]]
            if ind < indent or not (content.startswith("- ") or content == "-"):
                if ind > indent:
                    raise ConfigErr(f"bad indentation near {content!r}")
                break
            if ind > indent:
                raise ConfigErr(f"bad indentation near {content!r}")
            item = content[1:].strip()
            if item == "":
                pos[0] += 1
                out.append(parse_value("", indent))
                continue
            kv = _split_key(item) if item[0] not in "[{" else None
            if kv is None:
                pos[0] += 1
                out.append(_yaml_scalar(item))
                continue
            # mapping starting inline after "- "
            child = indent + (len(content) - len(item))
            lines[pos[0]] = (child, item)
            out.append(parse_map(child))
        return out

    if not lines:
        return None
    if lines[0][1][0] in "[{":
        return _yaml_flow(" ".join(c for _, c in lines))
    result = parse_block(lines[0][0])
    if pos[0] != len(lines):
        raise ConfigErr(f"unexpected content near {lines[pos[0]][1]!r}")
    return result


def load_ingest_config(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            text = f.read()
    except FileNotFoundError:
        raise ConfigErr(f"ingest config not found: {path}")
    except (OSError, UnicodeDecodeError) as e:
        raise IOErr(f"cannot read ingest config {path}: {e}")
    low = path.lower()
    data = None
    if low.endswith(".json") or text.lstrip().startswith(("{", "[")) and not low.endswith((".yaml", ".yml")):
        try:
            data = json.loads(text)
        except ValueError as e:
            raise ConfigErr(f"malformed ingest config {path}: {e}")
    else:
        try:
            import yaml  # optional
        except ImportError:
            yaml = None
        if yaml is not None:
            try:
                data = yaml.safe_load(text)
            except Exception as e:
                raise ConfigErr(f"malformed ingest config {path}: {e}")
        else:
            data = mini_yaml(text)
    return validate_config(data, os.path.dirname(os.path.abspath(path)))


TYPE_ALIASES = {"int": INT, "integer": INT, "float": FLOAT, "double": FLOAT, "number": FLOAT,
                "string": STR, "str": STR, "bool": BOOL, "boolean": BOOL, "timestamp": TS}
SOURCE_KEYS = {"name", "inputs", "recursive", "format", "schema", "precedence", "tz", "nulls",
               "mapping", "required"}


def _str_list(v, what):
    if isinstance(v, str):
        return [v]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ConfigErr(f"{what} must be a list of strings")
    return list(v)


def validate_config(data, base_dir):
    if not isinstance(data, dict) or not isinstance(data.get("sources"), list) or not data["sources"]:
        raise ConfigErr("ingest config must contain a non-empty 'sources' list")
    out, names = [], set()
    for s in data["sources"]:
        if not isinstance(s, dict):
            raise ConfigErr("each source must be a mapping")
        name = s.get("name")
        if not isinstance(name, str) or not re.fullmatch(IDENT, name):
            raise ConfigErr(f"invalid source name {name!r}")
        if name in names:
            raise ConfigErr(f"duplicate source name {name!r}")
        names.add(name)
        if "inputs" not in s:
            raise ConfigErr(f"source {name!r}: missing 'inputs'")
        inputs = _str_list(s["inputs"], f"source {name!r}: inputs")
        if not inputs:
            raise ConfigErr(f"source {name!r}: inputs must not be empty")
        fmt = s.get("format", "auto") or "auto"
        if fmt not in ("auto", "csv", "tsv", "parquet"):
            raise ConfigErr(f"source {name!r}: unknown format {fmt!r}")
        prec = s.get("precedence", 0)
        if isinstance(prec, bool) or not isinstance(prec, (int, float)):
            raise ConfigErr(f"source {name!r}: precedence must be a number")
        rec = s.get("recursive", None)
        if rec is not None and not isinstance(rec, bool):
            raise ConfigErr(f"source {name!r}: recursive must be a boolean")
        schema = s.get("schema")
        if schema is not None and not isinstance(schema, str):
            raise ConfigErr(f"source {name!r}: schema must be a name")
        tz = None
        if s.get("tz") is not None:
            try:
                tz = ZoneInfo(str(s["tz"]))
            except Exception:
                raise ConfigErr(f"source {name!r}: unknown timezone {s['tz']!r}")
        nulls = None
        if s.get("nulls") is not None:
            nv = s["nulls"]
            if isinstance(nv, str):
                nulls = {m.strip() for m in nv.split(",") if m.strip() != ""}
            else:
                nulls = set(_str_list(nv, f"source {name!r}: nulls"))
        mapping = s.get("mapping") or {}
        if not isinstance(mapping, dict):
            raise ConfigErr(f"source {name!r}: mapping must be a mapping")
        unknown = set(mapping) - {"rename", "cast", "defaults", "drop"}
        if unknown:
            raise ConfigErr(f"source {name!r}: unknown mapping directive(s): {', '.join(sorted(map(str, unknown)))}")
        rename = mapping.get("rename") or {}
        cast = mapping.get("cast") or {}
        defaults = mapping.get("defaults") or {}
        if not isinstance(rename, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                   for k, v in rename.items()):
            raise ConfigErr(f"source {name!r}: rename must map column names to column names")
        if len(set(rename.values())) != len(rename):
            raise ConfigErr(f"source {name!r}: rename targets must be unique")
        if not isinstance(cast, dict):
            raise ConfigErr(f"source {name!r}: cast must be a mapping")
        casts = {}
        for k, v in cast.items():
            if not isinstance(k, str) or not isinstance(v, str) or v.strip().lower() not in TYPE_ALIASES:
                raise ConfigErr(f"source {name!r}: cannot cast {k!r} to unknown type {v!r}")
            casts[k] = TYPE_ALIASES[v.strip().lower()]
        if not isinstance(defaults, dict) or not all(isinstance(k, str) for k in defaults):
            raise ConfigErr(f"source {name!r}: defaults must be a mapping")
        for k, v in defaults.items():
            if isinstance(v, (list, dict)):
                raise ConfigErr(f"source {name!r}: default for {k!r} must be a scalar")
        drop = _str_list(mapping.get("drop") or [], f"source {name!r}: drop")
        required = _str_list(s.get("required") or [], f"source {name!r}: required")
        out.append({"name": name, "inputs": inputs, "format": fmt, "precedence": prec,
                    "recursive": rec, "schema": schema, "tz": tz, "nulls": nulls,
                    "rename": rename, "cast": casts, "defaults": dict(defaults), "drop": drop,
                    "required": required})
    return {"sources": out, "base_dir": base_dir}


def convert_default(v, ty, ts_parser, where):
    if v is None:
        return None
    if ty == STR:
        if isinstance(v, bool):
            return "true" if v else "false"
        return str(v)
    if ty == INT:
        if isinstance(v, int) and not isinstance(v, bool):
            return v
        if isinstance(v, float) and v.is_integer():
            return int(v)
        if isinstance(v, str) and INT_RE.fullmatch(v.strip()):
            return int(v.strip())
    elif ty == FLOAT:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
        if isinstance(v, str) and parse_number(v) is not None:
            return parse_number(v)
    elif ty == BOOL:
        if isinstance(v, bool):
            return v
        if isinstance(v, str) and parse_bool(v) is not None:
            return parse_bool(v)
    elif ty == TS:
        if isinstance(v, datetime):
            return (v if v.tzinfo else v.replace(tzinfo=ts_parser.tz)).astimezone(timezone.utc)
        if isinstance(v, str):
            r = ts_parser(v)
            if r is not None:
                return r
    raise ConfigErr(f"{where}: default {v!r} is not a valid {ty}")


# ---------------------------------------------------------------- source file discovery

def discover_source_files(cfg, wanted, cli_recursive=False):
    claims = {}
    base = cfg["base_dir"]
    for s in cfg["sources"]:
        rec = s["recursive"] if s["recursive"] is not None else bool(cli_recursive)

        def add(p, explicit, s=s):
            if s["format"] != "auto":
                det = (s["format"], p.lower().endswith(".gz"))
            else:
                det = detect_format(p, None)
            if det is None:
                if explicit:
                    raise IOErr(f"cannot determine format of {p}")
                return
            real = os.path.realpath(p)
            claims.setdefault(real, {})
            claims[real].setdefault(s["name"], (s["precedence"], os.path.abspath(p), det[0], det[1]))

        def walk(d):
            for root, dirs, files in os.walk(d):
                dirs.sort()
                for name in sorted(files):
                    if not name.startswith("."):
                        add(os.path.join(root, name), False)
                if not rec:
                    dirs[:] = []

        for spec in s["inputs"]:
            cands = [spec] if os.path.isabs(spec) else [spec, os.path.join(base, spec)]
            handled = False
            for c in cands:
                if os.path.isdir(c):
                    walk(c)
                elif os.path.isfile(c):
                    add(c, True)
                elif glob.has_magic(c):
                    matches = sorted(glob.glob(c, recursive=rec or "**" in c))
                    if not matches:
                        continue
                    for mt in matches:
                        if os.path.isdir(mt):
                            walk(mt)
                        elif os.path.isfile(mt):
                            add(mt, False)
                else:
                    continue
                handled = True
                break
            if not handled and not glob.has_magic(spec) and s["name"] in wanted:
                raise IOErr(f"source {s['name']!r}: input not found: {spec}")
    assigned = {s["name"]: [] for s in cfg["sources"]}
    for real in sorted(claims):
        by_src = claims[real]
        best = min(v[0] for v in by_src.values())
        winners = sorted(n for n, v in by_src.items() if v[0] == best)
        if len(winners) > 1:
            raise ConfigErr(f"file {real} matches sources {', '.join(winners)} with equal precedence {best}")
        _, absp, fmt, gz = by_src[winners[0]]
        assigned[winners[0]].append((absp, fmt, gz))
    for n in assigned:
        assigned[n].sort()
    return assigned


# ---------------------------------------------------------------- per-source ingestion

def cell_to_type(cell, ty, nulls, ts_parser):
    kind, v = cell[0], cell[1]
    if kind == "t":
        return convert_text(v, ty, nulls, ts_parser)
    if kind == "p":
        return convert_parquet(v, ty)
    vty = cell[2]
    if v is None:
        return None
    if vty == ty:
        return v
    if vty == INT and ty == FLOAT:
        return float(v)
    raise BadRecord("PARSE_TYPE_MISMATCH", f"value of type {vty} cannot be used as {ty}")


def cast_cell(cell, ty, nulls, ts_parser):
    kind, v = cell[0], cell[1]
    if kind == "t":
        return ("v", convert_text(v, ty, nulls, ts_parser), ty)
    if kind == "p":
        val, src = v
    else:
        val, src = v, cell[2]
    if val is None:
        return ("v", None, ty)
    if src == ty:
        return ("v", val, ty)
    if src is None or ty not in CASTABLE or src not in CASTABLE[ty]:
        raise BadRecord("PARSE_TYPE_MISMATCH", f"cannot cast {src or 'unsupported'} to {ty}")
    try:
        if src == STR:
            r = convert_text(val, ty, nulls, ts_parser)
        else:
            r = do_cast(val, src, ty)
            if ty == FLOAT:
                r = float(r)
    except RuntimeErr as e:
        raise BadRecord("PARSE_TYPE_MISMATCH", str(e))
    return ("v", r, ty)


def ingest_source(scfg, files, phys, cli_tz, cli_nulls, ts_fmt, strict, bad):
    tz = scfg["tz"] or cli_tz
    nulls = scfg["nulls"] if scfg["nulls"] is not None else cli_nulls
    ts_parser = TsParser(tz, ts_fmt)
    defaults = {}
    for col, v in scfg["defaults"].items():
        if col in phys:
            defaults[col] = convert_default(v, phys[col], ts_parser,
                                            f"source {scfg['name']!r}, field {col!r}")
    rename, drop, casts = scfg["rename"], set(scfg["drop"]), scfg["cast"]
    rows = []
    for path, fmt, gz in files:
        s = load_file(path, fmt, gz, tz, scfg["name"])
        header = [rename.get(h, h) for h in s.header if h not in drop]
        absent = [c for c in phys if c not in header and c not in defaults]
        if absent and strict:
            raise TypeErr(f"{path}: missing column(s): {', '.join(absent)}")
        for line, idx, rec in s.records:
            meta = (path, line, idx)
            try:
                if isinstance(rec, BadRecord):
                    raise rec
                kind = "p" if s.fmt == "parquet" else "t"
                cells = {}
                for k, v in rec.items():
                    if k in drop:
                        continue
                    cells[rename.get(k, k)] = (kind, v)
                for col, ty in casts.items():
                    if col in cells:
                        try:
                            cells[col] = cast_cell(cells[col], ty, nulls, ts_parser)
                        except BadRecord as b:
                            b.column, b.value = col, cells[col][1] if kind == "t" else None
                            raise
                row = {}
                for col, ty in phys.items():
                    if col not in cells:
                        row[col] = None
                    else:
                        try:
                            row[col] = cell_to_type(cells[col], ty, nulls, ts_parser)
                        except BadRecord as b:
                            c = cells[col]
                            b.column = col
                            b.value = c[1] if c[0] == "t" else (c[1][0] if c[0] == "p" else c[1])
                            raise
                    if row[col] is None and col in defaults:
                        row[col] = defaults[col]
                for f in scfg["required"]:
                    if f in phys:
                        missing = row[f] is None
                    else:
                        c = cells.get(f)
                        missing = c is None or (c[0] == "t" and (c[1] == "" or c[1] in nulls)) or \
                            (c[0] == "p" and c[1][0] is None) or (c[0] == "v" and c[1] is None)
                    if missing:
                        raise BadRecord("MISSING_REQUIRED_FIELD", f"required field {f!r} is null",
                                        f, None)
            except BadRecord as b:
                report_bad(bad, strict, meta, b.cls, str(b), b.column, b.value)
                continue
            rows.append((row, meta))
    note_rows(rows)
    return rows


def run_pre_stage(mini, rows, strict, bad):
    ectx = {"params": mini["params"]}
    out = []
    for r, meta in rows:
        try:
            res = row_stage(mini, ectx, r)
        except (RuntimeErr, ArithmeticError, ValueError) as e:
            report_bad(bad, strict, meta, "RUNTIME_ERROR", str(e))
            continue
        except TypeError as e:
            report_bad(bad, strict, meta, "TYPE_ERROR", str(e))
            continue
        if res is not None:
            out.append((res, meta))
    return out


def check_pre_block(prog, schema, params):
    schema = dict(schema)
    ctx_def = Ctx(params, "pre", DSLError)
    names = [c[0] for c in prog["calcs"]]
    if len(set(names)) != len(names):
        raise DSLError("duplicate calc name")
    for name, expr, ty, stage in prog["calcs"]:
        if name in schema:
            raise DSLError(f"calc {name!r} collides with an existing field")
        for ref in col_refs(expr):
            if ref not in schema:
                raise DSLError(f"calc {name!r} references unknown field {ref!r}")
        t = typecheck(expr, schema, ctx_def)
        if not assignable(ty, t):
            raise TypeErr(f"calc {name!r} declared {ty} but expression is {t}")
        schema[name] = ty
    row_ctx = Ctx(params, "pre", TypeErr)
    for step in prog["steps"]:
        if step[0] == "filter":
            if typecheck(step[1], schema, row_ctx) != BOOL:
                raise TypeErr("filter expression must be boolean")
        else:
            schema[step[2]] = typecheck(step[1], schema, row_ctx)
    return schema


# ---------------------------------------------------------------- joins

def side_env_names(alias, schema, other_schema):
    names = {alias + DOT + c: c for c in schema}
    for c in schema:
        if c not in other_schema:
            names[c] = c
    return names


def make_env(names, row):
    if row is None:
        return {k: None for k in names}
    return {k: row.get(c) for k, c in names.items()}


def plan_join(j, rels, params, final):
    """Static checks for one join. Returns (plan, output_schema)."""
    for ref in (j["left"], j["right"]):
        if ref not in rels:
            raise DSLError(f"join references unknown alias {ref!r}")
    if j["left"] == j["right"]:
        raise DSLError("cannot join an alias with itself")
    lname = j["left"] if j["left"] != "_" else "_"
    rname = j["right"]
    ls, rs = rels[j["left"]]["schema"], rels[j["right"]]["schema"]
    lnames = side_env_names(lname, ls, rs)
    rnames = side_env_names(rname, rs, ls)
    env_types = {k: ls[c] for k, c in lnames.items()}
    env_types.update({k: rs[c] for k, c in rnames.items()})
    ctx = Ctx(params, "pre", TypeErr)
    if typecheck(j["on"], env_types, ctx) != BOOL:
        raise TypeErr("join on predicate must be boolean")
    if j["within"] is not None:
        if ls.get("timestamp") != TS or rs.get("timestamp") != TS:
            raise DSLError("within requires a timestamp field on both sides of the join")
    out_schema, project = {}, list(j["project"])
    for name, expr in project:
        out_schema[name] = typecheck(expr, env_types, ctx)
    if "timestamp" in out_schema:
        if out_schema["timestamp"] != TS:
            raise TypeErr(f"projected timestamp must be of type timestamp, got {out_schema['timestamp']}")
    else:
        lt, rt = ls.get("timestamp") == TS, rs.get("timestamp") == TS
        if lt and rt:
            raise TypeErr("ambiguous timestamp: both join sides have a timestamp; project one explicitly")
        if lt or rt:
            src = lname if lt else rname
            project.append(("timestamp", Col(src + DOT + "timestamp")))
            out_schema["timestamp"] = TS
        elif final:
            raise TypeErr("missing timestamp after project")
    # equi-join keys for hashing
    keys = []
    conj = [j["on"]]
    while conj:
        n = conj.pop()
        if isinstance(n, BinOp) and n.op == "&":
            conj += [n.left, n.right]
        elif isinstance(n, BinOp) and n.op == "==" and isinstance(n.left, Col) and isinstance(n.right, Col):
            a, b = n.left.name, n.right.name
            if a in lnames and a not in rnames and b in rnames and b not in lnames:
                keys.append((a, b))
            elif b in lnames and b not in rnames and a in rnames and a not in lnames:
                keys.append((b, a))
    plan = {"lnames": lnames, "rnames": rnames, "project": project, "keys": keys,
            "lts": lname + DOT + "timestamp", "rts": rname + DOT + "timestamp"}
    return plan, out_schema


def exec_join(j, plan, lrows, rrows, params, strict, bad):
    ectx = {"params": params}
    lnames, rnames = plan["lnames"], plan["rnames"]
    lenvs = [make_env(lnames, r) for r, _ in lrows]
    renvs = [make_env(rnames, r) for r, _ in rrows]
    keys = plan["keys"]
    within = j["within"]
    index = None
    if keys:
        index = {}
        for ri, env in enumerate(renvs):
            k = tuple(env[b] for _, b in keys)
            if any(v is None for v in k):
                continue
            index.setdefault(k, []).append(ri)
    out = []
    rmatched = [False] * len(rrows)
    jt = j["type"]

    def emit(lenv, renv, meta):
        env = dict(lenv)
        env.update(renv)
        try:
            row = {}
            for name, expr in plan["project"]:
                row[name] = evaluate(expr, env, ectx)
        except (RuntimeErr, ArithmeticError, ValueError) as e:
            report_bad(bad, strict, meta, "RUNTIME_ERROR", str(e))
            return
        except TypeError as e:
            report_bad(bad, strict, meta, "TYPE_ERROR", str(e))
            return
        out.append((row, meta))

    rnull, lnull = make_env(rnames, None), make_env(lnames, None)
    for li, lenv in enumerate(lenvs):
        if index is not None:
            k = tuple(lenv[a] for a, _ in keys)
            cands = [] if any(v is None for v in k) else index.get(k, [])
        else:
            cands = range(len(renvs))
        matched = False
        for ri in cands:
            renv = renvs[ri]
            if within is not None:
                a, b = lenv.get(plan["lts"]), renv.get(plan["rts"])
                if a is None or b is None or abs((a - b).total_seconds()) > within:
                    continue
            env = dict(lenv)
            env.update(renv)
            try:
                ok = evaluate(j["on"], env, ectx)
            except (RuntimeErr, ArithmeticError, ValueError, TypeError) as e:
                report_bad(bad, strict, lrows[li][1], "RUNTIME_ERROR", str(e))
                continue
            if ok is True:
                matched = True
                rmatched[ri] = True
                emit(lenv, renv, lrows[li][1])
        if not matched and jt in ("left", "full"):
            emit(lenv, rnull, lrows[li][1])
    if jt in ("right", "full"):
        for ri, renv in enumerate(renvs):
            if not rmatched[ri]:
                emit(lnull, renv, rrows[ri][1])
    return out


def run_multi(program, args, cli_tz, nulls, ts_parser, bad):
    multi = program["multi"]
    resolved = program["resolved"]
    params = program["params"]
    if not args.ingest_config:
        raise ConfigErr("--ingest-config is required for multi-source pipelines")
    cfg = load_ingest_config(args.ingest_config)
    by_name = {s["name"]: s for s in cfg["sources"]}
    for s in cfg["sources"]:
        if s["schema"] is not None and s["schema"] not in resolved:
            raise ConfigErr(f"source {s['name']!r}: schema {s['schema']!r} is not defined in the DSL")
    bindings = multi["sources"]
    for name, alias in bindings:
        if name not in by_name:
            raise ConfigErr(f"unknown source {name!r} (not declared in ingest config)")
    alias_src = {alias: name for name, alias in bindings}

    def schema_env(sname):
        sch = by_name[sname]["schema"] or program["using"]
        return resolved[sch]

    # static checks
    rels = {}
    withs = {}
    for alias, prog in multi["withs"]:
        if alias not in alias_src:
            raise DSLError(f"with block references unknown alias {alias!r}")
        withs.setdefault(alias, []).append(prog)
    for alias, sname in alias_src.items():
        env = schema_env(sname)
        schema = {k: t for k, (t, e) in env.items()}
        for prog in withs.get(alias, []):
            schema = check_pre_block(prog, schema, params)
        rels[alias] = {"schema": schema}
    plans = []
    for n, j in enumerate(multi["joins"]):
        final = n == len(multi["joins"]) - 1
        plan, out_schema = plan_join(j, rels, params, final)
        plans.append(plan)
        rels["_"] = {"schema": out_schema}
        if j["alias"]:
            if j["alias"] in rels and j["alias"] != "_":
                raise DSLError(f"duplicate alias {j['alias']!r}")
            rels[j["alias"]] = {"schema": out_schema}
    final_types = rels["_"]["schema"]
    program["physical"] = dict(final_types)
    program["schema_calcs"] = []
    final_schema = check(program, final_types)

    # ingestion
    files = discover_source_files(cfg, set(alias_src.values()), args.recursive)
    data = {}
    for alias, sname in alias_src.items():
        scfg = by_name[sname]
        env = schema_env(sname)
        phys = {k: t for k, (t, e) in env.items() if e is None}
        if not files[sname]:
            raise IOErr(f"source {sname!r}: no input files found")
        rows = ingest_source(scfg, files[sname], phys, cli_tz, nulls, args.timestamp_format,
                             args.strict, bad)
        mini_calcs = []
        mini_steps = []
        for prog in withs.get(alias, []):
            mini_calcs += prog["calcs"]
            mini_steps += prog["steps"]
        # schema-derived fields first, then the alias-scoped calcs/filters in order
        rows = run_pre_stage({"params": params, "calcs": [],
                              "schema_calcs": [(k, e, t) for k, (t, e) in env.items() if e is not None],
                              "steps": []}, rows, args.strict, bad)
        for prog in withs.get(alias, []):
            rows = run_pre_stage({"params": params, "calcs": prog["calcs"], "schema_calcs": [],
                                  "steps": prog["steps"]}, rows, args.strict, bad)
        data[alias] = rows
    n_pre_join = len(bad)
    for j, plan in zip(multi["joins"], plans):
        res = exec_join(j, plan, data[j["left"]], data[j["right"]], params, args.strict, bad)
        data["_"] = res
        if j["alias"]:
            data[j["alias"]] = res
    joined = []
    for r, meta in data["_"]:
        if r.get("timestamp") is None:
            report_bad(bad, strict_flag(args), meta, "MISSING_REQUIRED_FIELD",
                       "joined row has no timestamp", "timestamp", None)
            continue
        joined.append((r, meta))
    data["_"] = joined
    try:
        return execute(program, final_schema, data["_"], args.strict, bad)
    finally:
        # Rows produced by a join are not records of any single input file:
        # their rejection does not count against per-file ingestion stats.
        for b in bad[n_pre_join:]:
            b["_post_join"] = True


def strict_flag(args):
    return args.strict


def read_dsl(path):
    try:
        if path == "-":
            return sys.stdin.read()
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise IOErr(f"cannot read DSL {path}: {e}")


class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise IOErr(f"invalid arguments: {message}")


def parse_cli_params(groups):
    params = {}
    for group in groups or []:
        for item in group:
            if "=" not in item:
                raise IOErr(f"invalid --param {item!r}: expected key=value")
            k, v = item.split("=", 1)
            k = k.strip()
            if not re.fullmatch(IDENT, k):
                raise IOErr(f"invalid --param name {k!r}")
            params[k] = v
    return params


def emit_result(result, args):
    try:
        text = json.dumps(result, ensure_ascii=False, allow_nan=False)
    except ValueError:
        raise RuntimeErr("non-finite number in output")
    if args.out and args.out != "-":
        try:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(text + "\n")
        except OSError as e:
            raise IOErr(f"cannot write output {args.out}: {e}")
    else:
        sys.stdout.write(text + "\n")
    return 0


def run_config_single(program, types, args, cli_tz, nulls, ts_parser, bad):
    """--ingest-config without a sources {} block: union of all configured sources."""
    final_schema = check(program, types)
    cfg = load_ingest_config(args.ingest_config)
    resolved = program["resolved"]
    for s in cfg["sources"]:
        if s["schema"] is not None and s["schema"] not in resolved:
            raise ConfigErr(f"source {s['name']!r}: schema {s['schema']!r} is not defined in the DSL")
    files = discover_source_files(cfg, {s["name"] for s in cfg["sources"]}, args.recursive)
    if not any(files.values()):
        raise IOErr("no input files found")
    rows = []
    for s in cfg["sources"]:
        env = resolved[s["schema"] or program["using"]]
        phys = {k: t for k, (t, e) in env.items() if e is None}
        src_rows = ingest_source(s, files[s["name"]], phys, cli_tz, nulls, args.timestamp_format,
                                 args.strict, bad)
        src_rows = run_pre_stage({"params": program["params"], "calcs": [], "steps": [],
                                  "schema_calcs": [(k, e, t) for k, (t, e) in env.items()
                                                   if e is not None]}, src_rows, args.strict, bad)
        for r, meta in src_rows:
            rows.append(({k: r.get(k) for k in program["physical"]}, meta))
    return execute(program, final_schema, rows, args.strict, bad)


def run_config_legacy(program, args, cli_tz, nulls, ts_parser, bad):
    """Schema-less (Part 1) DSL with --ingest-config: union of all configured sources,
    column types inferred as in Part 1; per-source tz/nulls overrides apply."""
    cfg = load_ingest_config(args.ingest_config)
    for s in cfg["sources"]:
        if s["schema"] is not None:
            raise ConfigErr(f"source {s['name']!r}: schema {s['schema']!r} is not defined in the DSL")
    files = discover_source_files(cfg, {s["name"] for s in cfg["sources"]}, args.recursive)
    if not any(files.values()):
        raise IOErr("no input files found")
    per = []
    for s in cfg["sources"]:
        if not files[s["name"]]:
            continue
        tz = s["tz"] or cli_tz
        per.append((s, tz, read_sources(files[s["name"]], tz, s["name"])))
    phys = infer_legacy_types([x for _, _, ss in per for x in ss], ts_parser, nulls)
    program["physical"] = phys
    program.setdefault("schema_calcs", [])
    final_schema = check(program, phys)
    rows = []
    for s, tz, srcs in per:
        snulls = s["nulls"] if s["nulls"] is not None else nulls
        rows += build_rows(srcs, phys, snulls, TsParser(tz, args.timestamp_format),
                           args.strict, bad)
    return execute(program, final_schema, rows, args.strict, bad)


# ---------------------------------------------------------------- Part 5: versions, resume, metadata

RUNTIME_VERSION = "1.5.0"
SUPPORTED_MAJOR = 1
SUPPORTED_MINOR = 5
VERSION_LINE = re.compile(r"mtl_version(?![A-Za-z0-9_])")
VERSION_FULL = re.compile(r"mtl_version\s+(\d+)\.(\d+)")
BASE_BAD_CODES = ("PARSE_TYPE_MISMATCH", "TIMESTAMP_PARSE_ERROR", "RUNTIME_ERROR", "TYPE_ERROR",
                  "MISSING_REQUIRED_FIELD", "PARQUET_TYPE_MISMATCH")


def split_version(src):
    """Validate and strip the mtl_version header (first non-comment line)."""
    lines = src.split("\n")
    for i, raw in enumerate(lines):
        s = strip_comment(raw).strip()
        if not s:
            continue
        if not VERSION_LINE.match(s):
            break
        m = VERSION_FULL.fullmatch(s)
        if not m:
            raise DSLError(f"invalid version header: {s}")
        major, minor = int(m.group(1)), int(m.group(2))
        if major > SUPPORTED_MAJOR:
            raise ArtifactErr(f"unsupported mtl_version {major}.{minor} "
                              f"(supported: {SUPPORTED_MAJOR}.x)")
        if major < SUPPORTED_MAJOR:
            raise ArtifactErr(f"unsupported mtl_version {major}.{minor}")
        lines[i] = ""
        return (major, minor), "\n".join(lines)
    raise ArtifactErr("missing mtl_version header (expected 'mtl_version <MAJOR>.<MINOR>' "
                      "as the first non-comment line)")


def check_features(program, version, block_mode):
    _, minor = version

    def need(m, what):
        if minor < m:
            raise DSLError(f"{what} requires mtl_version 1.{m} (declared 1.{minor})")

    if block_mode:
        need(2, "schema/pipeline blocks")
    for fn, col, _ in program.get("aggregate") or []:
        if fn == "count" and col != "*":
            need(3, "count(column)")
    multi = program.get("multi")
    if multi and (multi.get("sources") is not None or multi.get("joins") or multi.get("withs")):
        need(4, "sources/with/join")


# ---- xxhash64 (pure Python fallback)

_M64 = (1 << 64) - 1
_P1, _P2, _P3 = 0x9E3779B185EBCA87, 0xC2B2AE3D27D4EB4F, 0x165667B19E3779F9
_P4, _P5 = 0x85EBCA77C2B2AE63, 0x27D4EB2F165667C5


def _rotl(x, r):
    return ((x << r) | (x >> (64 - r))) & _M64


def _xround(acc, lane):
    acc = (acc + lane * _P2) & _M64
    return (_rotl(acc, 31) * _P1) & _M64


def xxhash64(data, seed=0):
    try:
        import xxhash
        return xxhash.xxh64_intdigest(data, seed)
    except ImportError:
        pass
    n = len(data)
    p = 0
    if n >= 32:
        v1 = (seed + _P1 + _P2) & _M64
        v2 = (seed + _P2) & _M64
        v3 = seed & _M64
        v4 = (seed - _P1) & _M64
        unpack = __import__("struct").Struct("<4Q").unpack_from
        limit = n - 32
        while p <= limit:
            a, b, c, d = unpack(data, p)
            v1 = _xround(v1, a)
            v2 = _xround(v2, b)
            v3 = _xround(v3, c)
            v4 = _xround(v4, d)
            p += 32
        h = (_rotl(v1, 1) + _rotl(v2, 7) + _rotl(v3, 12) + _rotl(v4, 18)) & _M64
        for v in (v1, v2, v3, v4):
            h ^= _xround(0, v)
            h = (h * _P1 + _P4) & _M64
    else:
        h = (seed + _P5) & _M64
    h = (h + n) & _M64
    while p + 8 <= n:
        k = int.from_bytes(data[p:p + 8], "little")
        h ^= _xround(0, k)
        h = (_rotl(h, 27) * _P1 + _P4) & _M64
        p += 8
    if p + 4 <= n:
        h ^= (int.from_bytes(data[p:p + 4], "little") * _P1) & _M64
        h = (_rotl(h, 23) * _P2 + _P3) & _M64
        p += 4
    while p < n:
        h ^= (data[p] * _P5) & _M64
        h = (_rotl(h, 11) * _P1) & _M64
        p += 1
    h ^= h >> 33
    h = (h * _P2) & _M64
    h ^= h >> 29
    h = (h * _P3) & _M64
    h ^= h >> 32
    return h


def fingerprint(path, scheme):
    try:
        st = os.stat(path)
        if scheme == "xxhash64":
            if path.lower().endswith(".gz"):
                with gzip.open(path, "rb") as f:
                    data = f.read()
            else:
                with open(path, "rb") as f:
                    data = f.read()
            return {"scheme": "xxhash64", "hash": format(xxhash64(data), "016x"),
                    "size_bytes": st.st_size}
    except (OSError, EOFError, gzip.BadGzipFile) as e:
        raise IOErr(f"cannot fingerprint {path}: {e}")
    return {"scheme": "mtime_size", "mtime_epoch_ms": st.st_mtime_ns // 1_000_000,
            "size_bytes": st.st_size}


# ---- raw record cache (exactly-once per file across resumed runs)

def _enc_val(v):
    if isinstance(v, datetime):
        d = v.astimezone(timezone.utc) - EPOCH
        return {"ts_us": (d.days * 86400 + d.seconds) * 1_000_000 + d.microseconds}
    return v


def _dec_val(v):
    if isinstance(v, dict):
        return EPOCH + timedelta(microseconds=v["ts_us"])
    return v


def encode_source(s):
    recs = []
    for line, idx, rec in s.records:
        if isinstance(rec, BadRecord):
            r = {"bad": [rec.cls, str(rec)]}
        elif s.fmt == "parquet":
            r = {"p": {k: [_enc_val(v[0]), v[1]] for k, v in rec.items()}}
        else:
            r = {"t": rec}
        recs.append([line, idx, r])
    return {"fmt": s.fmt, "header": s.header, "records": recs}


def decode_source(path, d):
    recs = []
    for line, idx, r in d["records"]:
        if "bad" in r:
            rec = BadRecord(r["bad"][0], r["bad"][1])
        elif "p" in r:
            rec = {k: (_dec_val(v[0]), v[1]) for k, v in r["p"].items()}
        else:
            rec = r["t"]
        recs.append((line, idx, rec))
    return Source(path, d["fmt"], d["header"], recs)


class RunState:
    def __init__(self):
        self.scheme = "mtime_size"
        self.files = {}        # canonical path -> info
        self.prior = {}        # canonical path -> cached entry from previous state
        self.watermarks = {}
        self.nulls = set(NULL_DEFAULTS)
        self.path_canon = {}

    def canon(self, path):
        c = self.path_canon.get(path)
        if c is None:
            c = os.path.realpath(path)
            self.path_canon[path] = c
        return c


RUN = RunState()


def load_file(path, fmt, gz, tz, source):
    canon = RUN.canon(path)
    fp = fingerprint(path, RUN.scheme)
    tzkey = str(tz) if fmt == "parquet" else None
    prev = RUN.prior.get(canon)
    s = None
    reused = False
    if prev is not None and prev.get("status") == "done" and prev.get("fingerprint") == fp \
            and prev.get("tz") == tzkey and prev.get("data", {}).get("fmt") == fmt:
        try:
            s = decode_source(path, prev["data"])
            reused = True
        except (KeyError, TypeError, ValueError, IndexError, OverflowError):
            s = None
    if s is None:
        s = read_parquet(path, tz) if fmt == "parquet" else read_text(path, fmt, gz)
    if canon not in RUN.files:
        RUN.files[canon] = {"source": source, "path": canon, "fingerprint": fp, "format": fmt,
                            "rows_read": len(s.records), "tz": tzkey, "reused": reused,
                            "data": prev["data"] if reused else encode_source(s)}
    return s


def note_rows(rows):
    for r, meta in rows:
        ts = r.get("timestamp")
        if not isinstance(ts, datetime):
            continue
        info = RUN.files.get(RUN.canon(meta[0]))
        src = info["source"] if info else "default"
        cur = RUN.watermarks.get(src)
        if cur is None or ts > cur:
            RUN.watermarks[src] = ts


def iso_now(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + \
        f"{dt.microsecond // 1000:03d}Z"


def sha256_hex(data):
    import hashlib
    return hashlib.sha256(data).hexdigest()


def atomic_write(path, text, what):
    d = os.path.dirname(os.path.abspath(path)) or "."
    import tempfile
    try:
        fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", suffix=".tmp", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as e:
        raise IOErr(f"cannot write {what} {path}: {e}")


def pipeline_name_of(src):
    for raw in src.splitlines():
        m = re.match(r"\s*pipeline\s+(" + IDENT + r")\s+using", strip_comment(raw))
        if m:
            return m.group(1)
    return "default"


def load_state(path, dsl_sha, cfg_sha):
    if not os.path.isfile(path):
        raise ArtifactErr(f"cannot resume: state file not found: {path}")
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        files = st["last_run"]["files"]
        if not isinstance(files, list) or "dsl_sha256" not in st or \
                "ingest_config_sha256" not in st:
            raise ValueError("missing fields")
        cache = st.get("cache") or {}
        if not isinstance(cache, dict):
            raise ValueError("bad cache")
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise ArtifactErr(f"cannot resume: malformed state file {path}: {e}")
    if st["dsl_sha256"] != dsl_sha:
        raise ArtifactErr("cannot resume: breaking change (DSL content differs from saved state)")
    if st["ingest_config_sha256"] != cfg_sha:
        raise ArtifactErr("cannot resume: breaking change (ingest config differs from saved state)")
    prior = {}
    for f in files:
        try:
            canon = f["path"]
            ent = cache.get(canon)
            if ent is None:
                continue
            prior[canon] = {"status": f.get("status"), "fingerprint": f.get("fingerprint"),
                            "tz": ent.get("tz"), "data": ent.get("data")}
        except (KeyError, TypeError, AttributeError):
            raise ArtifactErr(f"cannot resume: malformed state file {path}")
    return st, prior


def file_bad_counts(bad):
    counts = {}
    for b in bad:
        if b.get("_post_join"):
            continue
        c = RUN.canon(b["file"]) if b.get("file") else None
        counts[c] = counts.get(c, 0) + 1
    return counts


def build_state(name, version, dsl_sha, cfg_sha, created_at, run_id, completed_at):
    files, cache = [], {}
    for canon in sorted(RUN.files):
        info = RUN.files[canon]
        files.append({"source": info["source"], "path": canon, "fingerprint": info["fingerprint"],
                      "status": "done"})
        cache[canon] = {"tz": info["tz"], "data": info["data"]}
    sources = sorted({info["source"] for info in RUN.files.values()})
    watermarks = {}
    for s in sources:
        ts = RUN.watermarks.get(s)
        watermarks[s] = {"max_timestamp_utc": fmt_ts(ts) if ts is not None else None}
    return {
        "pipeline": name,
        "dsl_version": version,
        "dsl_sha256": dsl_sha,
        "ingest_config_sha256": cfg_sha,
        "created_at": created_at,
        "last_run": {"run_id": run_id, "completed_at": completed_at, "files": files,
                     "watermarks": watermarks},
        "cache": cache,
    }


def meta_value(v):
    if isinstance(v, datetime):
        return fmt_ts(v)
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


def on_keys_of(text):
    if text is None:
        return []
    out = []
    for part in split_top_level(text, "&"):
        p = re.sub(r"\s+", "", part)
        while p.startswith("(") and p.endswith(")") and find_paren(p, 0) == len(p) - 1:
            p = p[1:-1]
        if p:
            out.append(p)
    return out


def build_meta(args, program, result, bad, run_info, version, dsl_sha, cfg_sha, name):
    counts = file_bad_counts(bad)
    by_src = {}
    for canon in sorted(RUN.files):
        info = RUN.files[canon]
        nb = min(counts.get(canon, 0), info["rows_read"])
        by_src.setdefault(info["source"], []).append({
            "path": canon,
            "fingerprint": info["fingerprint"],
            "format": info["format"],
            "rows_read": info["rows_read"],
            "rows_valid": info["rows_read"] - nb,
            "rows_bad": nb,
        })
    sources = [{"name": s, "files": by_src[s]} for s in sorted(by_src)]
    params = {}
    for k, v in sorted((program.get("params") or {}).items()):
        if isinstance(v, (tuple, list)) and len(v) == 2 and v[0] in TYPES:
            v = v[1]
        params[k] = meta_value(v)
    window = None
    if program.get("window"):
        window = {"duration": program.get("window_text"), "aligned_to_epoch": True}
    aggs = sorted(a for _, _, a in (program.get("aggregate") or []))
    posts = sorted(c[0] for c in program.get("calcs") or [] if c[3] == "post_agg")
    joins = []
    multi = program.get("multi") or {}
    for j in multi.get("joins") or []:
        joins.append({"left": j["left"], "right": j["right"], "type": j["type"],
                      "temporal_within": j.get("within_text"),
                      "on_keys": on_keys_of(j.get("on_text"))})
    bcounts = {c: 0 for c in BASE_BAD_CODES}
    for b in bad:
        bcounts[b["error"]] = bcounts.get(b["error"], 0) + 1
    group_by = list(program.get("group_by") or [])
    if isinstance(result, list):
        shape, row_count = "array", len(result)
    else:
        shape, row_count = "object", 1
    return {
        "run": run_info,
        "versions": {"mtl_runtime": RUNTIME_VERSION, "dsl_version": version,
                     "dsl_sha256": dsl_sha, "ingest_config_sha256": cfg_sha},
        "inputs": {"sources": sources, "params": params, "tz": args.tz,
                   "timestamp_format": args.timestamp_format,
                   "null_markers": sorted(set(RUN.nulls) | {""})},
        "pipeline": {"name": name, "schema": program.get("using"), "group_by": group_by,
                     "window": window, "aggregates": aggs, "post_agg_calcs": posts,
                     "joins": joins},
        "udfs": [],
        "quality": {"strict": bool(args.strict), "bad_record_counts": bcounts},
        "output": {"shape": shape, "row_count": row_count,
                   "ordering": {"primary": "window_start" if program.get("window") else None,
                                "secondary": group_by},
                   "key_ordering": {"window_keys_first": True, "aggregate_aliases_lex": True,
                                    "post_agg_calcs_lex": True}},
    }


def run_main(args):
    import uuid
    import time
    # Run timestamps have whole-second resolution and duration_ms is derived
    # from them, so metadata of identical runs is stable apart from the
    # run_id / timestamps (sub-millisecond scheduling jitter must not leak
    # into the metadata).
    started = datetime.now(timezone.utc).replace(microsecond=0)
    t0 = time.monotonic()
    if args.resume and not args.state_dir:
        raise ArtifactErr("--resume requires --state-dir")
    RUN.scheme = args.fingerprint
    cli_params = parse_cli_params(args.param)
    raw = read_dsl_bytes(args.dsl)
    try:
        src = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise IOErr(f"cannot read DSL {args.dsl}: {e}")
    if src.startswith("﻿"):
        src = src[1:]
    vtuple, body = split_version(src)
    version = f"{vtuple[0]}.{vtuple[1]}"
    dsl_sha = sha256_hex(raw)
    cfg_sha = None
    if args.ingest_config:
        try:
            with open(args.ingest_config, "rb") as f:
                cfg_sha = sha256_hex(f.read())
        except OSError:
            cfg_sha = None
    name = pipeline_name_of(body)
    state_path = None
    prev_state = None
    if args.state_dir:
        state_path = os.path.join(args.state_dir, f"{name}.state.json")
        if args.resume:
            if os.path.exists(args.state_dir) and not os.path.isdir(args.state_dir):
                raise ArtifactErr(f"state dir is not a directory: {args.state_dir}")
            prev_state, RUN.prior = load_state(state_path, dsl_sha, cfg_sha)
    RUN.version = vtuple
    result, bad, program = run_cli(args, body, cli_params)
    write_bad(args.bad_records_out, bad)
    emit_result(result, args)
    run_id = str(uuid.uuid4())
    elapsed_s = max(0, int(time.monotonic() - t0))
    completed = started + timedelta(seconds=elapsed_s)
    if args.meta_out:
        run_info = {"run_id": run_id, "started_at": iso_now(started),
                    "completed_at": iso_now(completed),
                    "duration_ms": elapsed_s * 1000,
                    "resume": bool(args.resume)}
        meta = build_meta(args, program, result, bad, run_info, version, dsl_sha, cfg_sha, name)
        atomic_write(args.meta_out, json.dumps(meta, indent=2, ensure_ascii=False) + "\n",
                     "metadata")
    if state_path:
        if os.path.exists(args.state_dir) and not os.path.isdir(args.state_dir):
            raise ArtifactErr(f"state dir is not a directory: {args.state_dir}")
        try:
            os.makedirs(args.state_dir, exist_ok=True)
        except OSError as e:
            raise ArtifactErr(f"cannot create state dir {args.state_dir}: {e}")
        created = prev_state.get("created_at") if prev_state else None
        if not isinstance(created, str):
            created = iso_now(started)
        st = build_state(name, version, dsl_sha, cfg_sha, created, run_id, iso_now(completed))
        atomic_write(state_path, json.dumps(st, ensure_ascii=False) + "\n", "state")
    return 0


def read_dsl_bytes(path):
    try:
        if path == "-":
            return sys.stdin.buffer.read()
        with open(path, "rb") as f:
            return f.read()
    except OSError as e:
        raise IOErr(f"cannot read DSL {path}: {e}")


def run_cli(args, src, cli_params):
    block_mode = is_block_source(src)
    if not block_mode:
        program = parse_program(src)
        check_features(program, RUN.version, False)
    try:
        tz = ZoneInfo(args.tz)
    except Exception:
        raise IOErr(f"unknown timezone {args.tz!r}")
    ts_parser = TsParser(tz, args.timestamp_format)
    nulls = set(NULL_DEFAULTS)
    if args.nulls is not None:
        nulls = {m.strip() for m in args.nulls.split(",") if m.strip() != ""}
    RUN.nulls = nulls
    specs = [p for group in (args.input or []) + (args.csv or []) for p in group]
    if block_mode:
        program, types = build_block_program(src, cli_params, ts_parser)
        check_features(program, RUN.version, True)
        if program["multi"]["sources"] is not None or (args.ingest_config and not specs):
            bad = []
            if program["multi"]["sources"] is None:
                result = run_config_single(program, types, args, tz, nulls, ts_parser, bad)
            else:
                result = run_multi(program, args, tz, nulls, ts_parser, bad)
            return result, bad, program
        final_schema = check(program, types)
    elif args.ingest_config and not specs:
        # Explicit --input/--csv files take precedence for DSLs that do not
        # reference named sources; the ingest config is only used otherwise.
        bad = []
        result = run_config_legacy(program, args, tz, nulls, ts_parser, bad)
        return result, bad, program
    if not specs:
        raise IOErr("invalid arguments: --input is required")
    files = expand_inputs(specs, args.recursive, args.format)
    sources = read_sources(files, tz)
    if block_mode:
        phys = program["physical"]
    else:
        phys = infer_legacy_types(sources, ts_parser, nulls)
        program["physical"] = phys
        program.setdefault("schema_calcs", [])
        final_schema = check(program, phys)
    bad = []
    rows = build_rows(sources, phys, nulls, ts_parser, args.strict, bad)
    result = execute(program, final_schema, rows, args.strict, bad)
    return result, bad, program


def main(argv=None):
    ap = ArgParser(prog="mtl.py", add_help=True)
    ap.add_argument("--input", action="append", nargs="+", default=None)
    ap.add_argument("--csv", action="append", nargs="+", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--recursive", action="store_true")
    ap.add_argument("--format", default="auto", choices=["auto", "csv", "tsv", "parquet"])
    ap.add_argument("--nulls", default=None)
    ap.add_argument("--bad-records-out", dest="bad_records_out", default=None)
    ap.add_argument("--dsl", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--tz", default="UTC")
    ap.add_argument("--timestamp-format", dest="timestamp_format", default=None)
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--param", action="append", nargs="+", default=None)
    ap.add_argument("--ingest-config", dest="ingest_config", default=None)
    ap.add_argument("--meta-out", dest="meta_out", default=None)
    ap.add_argument("--state-dir", dest="state_dir", default=None)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--fingerprint", default="mtime_size", choices=["mtime_size", "xxhash64"])
    ap.add_argument("--checkpoint-granularity", dest="checkpoint_granularity", default="file",
                    choices=["file", "rowgroup", "line"])
    ap.add_argument("--udf", action="append", nargs="+", default=None)
    try:
        args = ap.parse_args(argv)
        return run_main(args)
    except MTLError as e:
        msg = str(e).replace("\n", " ").replace(DOT, ".")
        sys.stderr.write(f"ERROR:{e.kind}:{msg}\n")
        return e.code
    except (ZeroDivisionError, OverflowError, ArithmeticError) as e:
        sys.stderr.write(f"ERROR:runtime_error:{e}\n")
        return 4


if __name__ == "__main__":
    sys.exit(main())
