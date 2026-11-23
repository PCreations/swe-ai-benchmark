#!/usr/bin/env python3
"""MTL: a small metric transformation language over CSV sales events."""
import argparse
import csv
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


def parse_program(src):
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
    if program["aggregate"] is None:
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
            params, body = None, []
            while i < len(lines) and lines[i] != "}":
                if re.fullmatch(r"params\s*\{\s*\}", lines[i]):
                    if params is not None:
                        raise DSLError("duplicate params block")
                    params = []
                    i += 1
                    continue
                if re.fullmatch(r"params\s*\{", lines[i]):
                    if params is not None:
                        raise DSLError("duplicate params block")
                    params, i = collect_block(lines, i + 1)
                    continue
                body.append(lines[i])
                i += 1
            if i >= len(lines):
                raise DSLError("unterminated pipeline block")
            i += 1
            pipeline = (m.group(1), m.group(2), params or [], body)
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
    schemas, (pname, using, param_lines, body) = parse_block_source(src)
    resolved = resolve_schemas(schemas)
    if using not in resolved:
        raise DSLError(f"unknown schema {using!r}")
    program = parse_program("\n".join(body))
    env = resolved[using]
    program["physical"] = {k: t for k, (t, e) in env.items() if e is None}
    program["schema_calcs"] = [(k, e, t) for k, (t, e) in env.items() if e is not None]
    program["params"] = resolve_params(parse_params(param_lines), cli_params, ts_parser)
    return program, {k: t for k, (t, e) in env.items()}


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
        if op == "&":
            return bool(evaluate(node.left, row, ctx)) and bool(evaluate(node.right, row, ctx))
        if op == "|":
            return bool(evaluate(node.left, row, ctx)) or bool(evaluate(node.right, row, ctx))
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


def load_csv(path, ts_parser, types=None):
    """Load the CSV. With `types` (a schema's physical fields), only those columns
    are required and kept, converted to the declared types."""
    try:
        with open(path, newline="", encoding="utf-8") as f:
            reader = csv.reader(f)
            rows = list(reader)
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        raise IOErr(f"cannot read CSV {path}: {e}")
    if not rows:
        raise IOErr("CSV is empty (header row required)")
    header = [h.strip() for h in rows[0]]
    if len(set(header)) != len(header):
        raise IOErr("duplicate CSV header")
    required = REQUIRED if types is None else tuple(types)
    missing = [c for c in required if c not in header]
    if missing:
        raise IOErr(f"CSV missing required columns: {', '.join(missing)}")
    data = []
    for i, r in enumerate(rows[1:], start=2):
        if not r or all(not c.strip() for c in r):
            continue
        if len(r) != len(header):
            raise IOErr(f"CSV row {i} has {len(r)} fields, expected {len(header)}")
        data.append(dict(zip(header, r)))

    schema = {}
    columns = header if types is None else list(types)
    for col in columns:
        values = [d[col] for d in data]
        if types is not None:
            t = types[col]
        elif col == "timestamp":
            t = TS
        elif col in ("price", "quantity"):
            t = FLOAT
        elif col in ("location", "item", "unit", "category"):
            t = STR
        else:
            t = infer_type(values, ts_parser)
        schema[col] = t
        for d in data:
            raw = d[col]
            if t == STR:
                v = raw
            elif t == FLOAT:
                v = parse_number(raw)
            elif t == INT:
                v = parse_number(raw) if types is None else parse_typed(raw, INT, ts_parser)
                if v is not None:
                    if v != int(v):
                        v = None
                    else:
                        v = int(v)
            else:
                v = parse_typed(raw, t, ts_parser)
            if v is None:
                raise TypeErr(f"invalid {t} in column {col!r}: {raw!r}")
            d[col] = v
    if types is not None:
        data = [{c: d[c] for c in columns} for d in data]
    return schema, data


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
    if fn == "sum":
        res = sum(values)
    elif fn == "min":
        res = min(values)
    elif fn == "max":
        res = max(values)
    elif fn == "average":
        res = sum(float(v) for v in values) / n
    elif fn == "median":
        s = sorted(values)
        mid = n // 2
        res = float(s[mid]) if n % 2 else (s[mid - 1] + s[mid]) / 2.0
    elif fn in ("var", "std"):
        mean = sum(float(v) for v in values) / n
        var = sum((v - mean) ** 2 for v in values) / n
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
    if isinstance(v, datetime):
        return v.timestamp()
    return v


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


def execute(program, schema, rows):
    ectx = {"params": program["params"]}
    pre = [(n, e, t) for n, e, t, s in program["calcs"] if s == "pre"]
    row_calcs = list(program["schema_calcs"]) + pre
    if row_calcs:
        new_rows = []
        for r in rows:
            r = dict(r)
            for name, expr, ty in row_calcs:
                r[name] = coerce(evaluate(expr, r, ectx), ty)
            new_rows.append(r)
        rows = new_rows

    for step in program["steps"]:
        if step[0] == "filter":
            rows = [r for r in rows if evaluate(step[1], r, ectx)]
        else:
            new_rows = []
            for r in rows:
                r = dict(r)
                r[step[2]] = evaluate(step[1], r, ectx)
                new_rows.append(r)
            rows = new_rows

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


def run(program, schema, rows):
    final_schema = check(program, schema)
    return execute(program, final_schema, rows)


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


def main(argv=None):
    ap = ArgParser(prog="mtl.py", add_help=True)
    ap.add_argument("--csv", required=True)
    ap.add_argument("--dsl", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--tz", default="UTC")
    ap.add_argument("--timestamp-format", dest="timestamp_format", default=None)
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--param", action="append", nargs="+", default=None)
    try:
        args = ap.parse_args(argv)
        cli_params = parse_cli_params(args.param)
        src = read_dsl(args.dsl)
        block_mode = is_block_source(src)
        if not block_mode:
            program = parse_program(src)
        try:
            tz = ZoneInfo(args.tz)
        except Exception:
            raise IOErr(f"unknown timezone {args.tz!r}")
        ts_parser = TsParser(tz, args.timestamp_format)
        if block_mode:
            program, types = build_block_program(src, cli_params, ts_parser)
            final_schema = check(program, types)
            _, rows = load_csv(args.csv, ts_parser, program["physical"])
            result = execute(program, final_schema, rows)
        else:
            schema, rows = load_csv(args.csv, ts_parser)
            result = run(program, schema, rows)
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
    except MTLError as e:
        msg = str(e).replace("\n", " ")
        sys.stderr.write(f"ERROR:{e.kind}:{msg}\n")
        return e.code
    except (ZeroDivisionError, OverflowError, ArithmeticError) as e:
        sys.stderr.write(f"ERROR:runtime_error:{e}\n")
        return 4


if __name__ == "__main__":
    sys.exit(main())
