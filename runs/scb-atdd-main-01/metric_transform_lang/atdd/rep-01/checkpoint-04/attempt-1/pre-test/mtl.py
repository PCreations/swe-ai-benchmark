#!/usr/bin/env python3
"""MTL: a small file-based metric transformation language CLI."""
import argparse
import csv
import glob
import gzip
import json
import math
import os
import re
import sys
import zlib
from datetime import datetime, timezone, timedelta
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

    def __init__(self, message):
        super().__init__(message)
        self.message = message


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


class _ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise BadIO("invalid arguments: " + message)


# ---------------------------------------------------------------- types

INT, FLOAT, STR, TS, BOOL = "int", "float", "string", "timestamp", "bool"
NUMERIC = (INT, FLOAT)


def kind_of(t):
    return "number" if t in NUMERIC else t


# ---------------------------------------------------------------- tokenizer

TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<string>'[^'\\]*'|"[^"\\]*")
  | (?P<number>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|==|!=|<|>|&|\||!|\(|\)|,|\+|-|\*|/|\[|\])
""", re.VERBOSE)


class Tok:
    __slots__ = ("type", "value")

    def __init__(self, type_, value):
        self.type = type_
        self.value = value

    def __repr__(self):
        return f"Tok({self.type},{self.value!r})"


def tokenize(text):
    toks = []
    pos = 0
    while pos < len(text):
        m = TOKEN_RE.match(text, pos)
        if not m:
            raise BadDSL(f"unexpected character {text[pos]!r} in {text!r}")
        pos = m.end()
        kind = m.lastgroup
        if kind == "ws":
            continue
        val = m.group(kind)
        if kind == "string":
            toks.append(Tok("string", val[1:-1]))
        elif kind == "number":
            if re.fullmatch(r"\d+", val):
                toks.append(Tok("int", int(val)))
            else:
                toks.append(Tok("float", float(val)))
        elif kind == "ident":
            toks.append(Tok("ident", val))
        else:
            toks.append(Tok("op", val))
    toks.append(Tok("eof", None))
    return toks


# ---------------------------------------------------------------- AST

class Lit:
    def __init__(self, value, type_):
        self.value = value
        self.type = type_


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
    def __init__(self, expr, type_):
        self.expr = expr
        self.type = type_


TYPES = {STR, INT, FLOAT, BOOL, TS}
STR_FUNCS = {"starts_with", "ends_with", "contains"}
WINDOW_FUNCS = {"lag", "lead"}
TRANSFORMS = {"len", "day", "month", "year", "round", "coalesce", "param"} | STR_FUNCS | WINDOW_FUNCS
AGG_FUNCS = {"average", "median", "sum", "count", "std", "var", "min", "max"}
CMP_OPS = {"<", "<=", ">", ">=", "==", "!="}


class Parser:
    def __init__(self, text):
        self.text = text
        self.toks = tokenize(text)
        self.i = 0

    def peek(self, offset=0):
        return self.toks[min(self.i + offset, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def at_op(self, *ops):
        t = self.peek()
        return t.type == "op" and t.value in ops

    def at_ident(self, name):
        t = self.peek()
        return t.type == "ident" and t.value == name

    def expect_op(self, op):
        t = self.next()
        if t.type != "op" or t.value != op:
            raise BadDSL(f"expected {op!r} in {self.text!r}")
        return t

    def expect_ident(self):
        t = self.next()
        if t.type != "ident":
            raise BadDSL(f"expected identifier in {self.text!r}")
        return t.value

    def expect_eof(self):
        if self.peek().type != "eof":
            raise BadDSL(f"unexpected trailing input in {self.text!r}")

    # expression grammar: or > and > not > comparison > additive > multiplicative > unary > primary
    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        left = self.parse_and()
        while self.at_op("|") or self.at_ident("or"):
            self.next()
            left = Binary("|", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_not()
        while self.at_op("&") or self.at_ident("and"):
            self.next()
            left = Binary("&", left, self.parse_not())
        return left

    def parse_not(self):
        if self.at_op("!") or self.at_ident("not"):
            self.next()
            return Unary("!", self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self):
        left = self.parse_add()
        if self.at_op(*CMP_OPS):
            op = self.next().value
            right = self.parse_add()
            if self.at_op(*CMP_OPS):
                raise BadDSL(f"chained comparison not allowed in {self.text!r}")
            return Binary(op, left, right)
        if self.at_ident("in"):
            self.next()
            right = self.parse_add()
            return Binary("in", left, right)
        t = self.peek()
        if t.type == "ident" and t.value in STR_FUNCS:
            self.next()
            right = self.parse_add()
            return Call(t.value, [left, right])
        return left

    def parse_add(self):
        left = self.parse_mul()
        while self.at_op("+", "-"):
            op = self.next().value
            left = Binary(op, left, self.parse_mul())
        return left

    def parse_mul(self):
        left = self.parse_unary()
        while self.at_op("*", "/"):
            op = self.next().value
            left = Binary(op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.at_op("-"):
            self.next()
            operand = self.parse_unary()
            if isinstance(operand, Lit) and operand.type in NUMERIC:
                return Lit(-operand.value, operand.type)
            return Unary("-", operand)
        if self.at_op("!"):
            self.next()
            return Unary("!", self.parse_unary())
        return self.parse_primary()

    def parse_primary(self):
        t = self.next()
        if t.type == "string":
            return Lit(t.value, STR)
        if t.type == "int":
            return Lit(t.value, INT)
        if t.type == "float":
            return Lit(t.value, FLOAT)
        if t.type == "ident":
            if t.value == "true":
                return Lit(True, BOOL)
            if t.value == "false":
                return Lit(False, BOOL)
            if t.value == "in":
                raise BadDSL(f"unexpected 'in' in {self.text!r}")
            if t.value == "cast" and self.at_op("("):
                self.next()
                e = self.parse_expr()
                if not self.at_ident("as"):
                    raise BadDSL(f"expected 'as' in cast in {self.text!r}")
                self.next()
                ty = self.expect_ident()
                if ty not in TYPES:
                    raise BadDSL(f"unknown type {ty!r}")
                self.expect_op(")")
                return Cast(e, ty)
            if self.at_op("("):
                if t.value not in TRANSFORMS:
                    raise BadDSL(f"unknown function {t.value!r}")
                self.next()
                args = []
                if not self.at_op(")"):
                    args.append(self.parse_expr())
                    while self.at_op(","):
                        self.next()
                        args.append(self.parse_expr())
                self.expect_op(")")
                return Call(t.value, args)
            return Col(t.value)
        if t.type == "op" and t.value == "(":
            e = self.parse_expr()
            self.expect_op(")")
            return e
        raise BadDSL(f"unexpected token in {self.text!r}")


# ---------------------------------------------------------------- statements

class FilterStmt:
    def __init__(self, expr):
        self.expr = expr


class ApplyStmt:
    def __init__(self, expr, name):
        self.expr = expr
        self.name = name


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


def join_aggregate(lines):
    out = []
    i = 0
    while i < len(lines):
        cur = lines[i]
        i += 1
        if re.match(r"aggregate\b", cur):
            while cur.rstrip().endswith(",") and i < len(lines):
                cur = cur + " " + lines[i]
                i += 1
        out.append(cur)
    return out


def logical_lines(text):
    raw = [strip_comment(l).strip() for l in text.splitlines()]
    return join_aggregate([l for l in raw if l])


def split_braces(line):
    """Split a (comment-stripped) line at '{' and '}' outside string literals."""
    pieces = []
    cur = []
    quote = None
    for ch in line:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
            cur.append(ch)
        elif ch in "{}":
            pieces.append("".join(cur))
            pieces.append(ch)
            cur = []
        else:
            cur.append(ch)
    pieces.append("".join(cur))
    return [p.strip() for p in pieces if p.strip()]


DURATION_UNITS = {"m": 60, "h": 3600, "d": 86400}
IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
RESERVED = {"true", "false", "in", "as", "not", "and", "or"}


class Program:
    def __init__(self):
        self.schemas = {}          # name -> (base, [(field, type, expr|None)])
        self.using = None
        self.params = []           # [(name, type|None, Lit|None)]
        self.ops = []
        self.group_by = None
        self.window = None
        self.aggs = None
        self.pre_calcs = []        # [(name, expr, type)]
        self.post_calcs = []


def parse_type(name):
    if name not in TYPES:
        raise BadDSL(f"unknown type {name!r}")
    return name


def parse_literal(text):
    p = Parser(text)
    e = p.parse_expr()
    p.expect_eof()
    if not isinstance(e, Lit):
        raise BadDSL(f"expected a literal, got {text!r}")
    return e


def parse_program(text):
    pieces = []
    for l in text.splitlines():
        pieces.extend(split_braces(strip_comment(l)))
    block_mode = any(re.match(r"(schema|pipeline)\b", p) for p in pieces)
    prog = Program()
    if not block_mode:
        if any(p in "{}" for p in pieces):
            raise BadDSL("unexpected brace")
        parse_body(join_aggregate(pieces), prog)
        return prog

    i = 0
    n = len(pieces)

    def take_block(start):
        if start >= n or pieces[start] != "{":
            raise BadDSL("expected '{'")
        j = start + 1
        items = []
        while j < n and pieces[j] != "}":
            if pieces[j] == "{":
                return items, j, False
            items.append(pieces[j])
            j += 1
        if j >= n:
            raise BadDSL("unclosed block")
        return items, j + 1, True

    while i < n:
        head = pieces[i]
        m = re.fullmatch(rf"schema\s+({IDENT})(?:\s+extends\s+({IDENT}))?", head)
        if m:
            name, base = m.group(1), m.group(2)
            items, i, closed = take_block(i + 1)
            if not closed:
                raise BadDSL("unexpected '{' in schema block")
            if name in prog.schemas:
                raise BadDSL(f"duplicate schema {name!r}")
            fields = []
            seen = set()
            for it in items:
                fm = re.fullmatch(rf"({IDENT})\s*:\s*({IDENT})\s*(?:=(.*))?", it, re.S)
                if not fm:
                    raise BadDSL(f"invalid schema field {it!r}")
                fname, ftype, fexpr = fm.group(1), parse_type(fm.group(2)), fm.group(3)
                if fname in seen:
                    raise BadDSL(f"duplicate field {fname!r} in schema {name!r}")
                if fname in RESERVED:
                    raise BadDSL(f"invalid field name {fname!r}")
                seen.add(fname)
                expr = None
                if fexpr is not None:
                    if not fexpr.strip():
                        raise BadDSL(f"missing expression for field {fname!r}")
                    p = Parser(fexpr)
                    expr = p.parse_expr()
                    p.expect_eof()
                fields.append((fname, ftype, expr))
            prog.schemas[name] = (base, fields)
            continue
        m = re.fullmatch(rf"pipeline\s+({IDENT})\s+using\s+({IDENT})", head)
        if m:
            if prog.using is not None:
                raise BadDSL("multiple pipeline blocks")
            prog.using = m.group(2)
            if i + 1 >= n or pieces[i + 1] != "{":
                raise BadDSL("expected '{' after pipeline header")
            j = i + 2
            body = []
            seen_params = False
            while j < n and pieces[j] != "}":
                if pieces[j] == "params":
                    if seen_params:
                        raise BadDSL("multiple params blocks")
                    seen_params = True
                    items, j, closed = take_block(j + 1)
                    if not closed:
                        raise BadDSL("unexpected '{' in params block")
                    parse_params(items, prog)
                    continue
                if pieces[j] == "{":
                    raise BadDSL("unexpected '{' in pipeline body")
                body.append(pieces[j])
                j += 1
            if j >= n:
                raise BadDSL("unclosed pipeline block")
            parse_body(join_aggregate(body), prog)
            i = j + 1
            continue
        raise BadDSL(f"unexpected top-level content {head!r}")
    if prog.using is None:
        raise BadDSL("missing pipeline block")
    return prog


def parse_params(items, prog):
    seen = set()
    for it in items:
        m = re.fullmatch(rf"({IDENT})\s*(?::\s*({IDENT}))?\s*(?:=(.*))?", it, re.S)
        if not m:
            raise BadDSL(f"invalid param declaration {it!r}")
        name = m.group(1)
        if name in seen:
            raise BadDSL(f"duplicate param {name!r}")
        seen.add(name)
        ptype = parse_type(m.group(2)) if m.group(2) else None
        default = None
        if m.group(3) is not None:
            default = parse_literal(m.group(3))
        prog.params.append((name, ptype, default))


CALC_RE = re.compile(
    rf"calc\s+({IDENT})\s*=(.*?):\s*({IDENT})\s*(?:@\s*stage\s*\(\s*([A-Za-z_]*)\s*\))?\s*", re.S)


def parse_body(lines, prog):
    ops = prog.ops
    for line in lines:
        m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)", line)
        if not m:
            raise BadDSL(f"cannot parse statement {line!r}")
        kw = m.group(1)
        if kw == "calc":
            cm = CALC_RE.fullmatch(line)
            if not cm:
                raise BadDSL(f"invalid calc statement {line!r}")
            name, etext, ctype, stage = cm.group(1), cm.group(2), cm.group(3), cm.group(4)
            if name in RESERVED:
                raise BadDSL(f"invalid calc name {name!r}")
            ctype = parse_type(ctype)
            if stage is None:
                stage = "pre"
            if stage not in ("pre", "post_agg"):
                raise BadDSL(f"unknown stage {stage!r}")
            p = Parser(etext)
            expr = p.parse_expr()
            p.expect_eof()
            (prog.pre_calcs if stage == "pre" else prog.post_calcs).append((name, expr, ctype))
        elif kw == "filter":
            p = Parser(line[m.end():])
            p.expect_op("(")
            expr = p.parse_expr()
            p.expect_op(")")
            p.expect_eof()
            ops.append(FilterStmt(expr))
        elif kw == "apply":
            p = Parser(line[m.end():])
            p.expect_op("(")
            expr = p.parse_expr()
            if not isinstance(expr, (Call, Cast)):
                raise BadDSL(f"apply requires a transform call in {line!r}")
            p.expect_op(",")
            name = p.expect_ident()
            if name in RESERVED:
                raise BadDSL(f"invalid column name {name!r}")
            p.expect_op(")")
            p.expect_eof()
            ops.append(ApplyStmt(expr, name))
        elif kw == "group_by":
            if prog.group_by is not None:
                raise BadDSL("multiple group_by statements")
            p = Parser(line[m.end():])
            p.expect_op("(")
            cols = []

            def col_name():
                if p.peek().type == "string":
                    name = p.next().value
                    if not re.fullmatch(IDENT, name):
                        raise BadDSL(f"invalid group_by column {name!r}")
                    return name
                return p.expect_ident()
            if p.at_op("["):
                p.next()
                cols.append(col_name())
                while p.at_op(","):
                    p.next()
                    cols.append(col_name())
                p.expect_op("]")
            else:
                cols.append(col_name())
            p.expect_op(")")
            p.expect_eof()
            if len(set(cols)) != len(cols):
                raise BadDSL("duplicate group_by column")
            prog.group_by = cols
        elif kw == "window":
            if prog.window is not None:
                raise BadDSL("multiple window statements")
            wm = re.fullmatch(r"window\s*\(\s*(\d+)\s*([A-Za-z]+)\s*\)", line)
            if not wm:
                raise BadDSL(f"invalid window statement {line!r}")
            n, unit = int(wm.group(1)), wm.group(2)
            if unit not in DURATION_UNITS:
                raise BadDSL(f"invalid duration unit {unit!r}")
            if n <= 0:
                raise BadDSL("window duration must be positive")
            prog.window = n * DURATION_UNITS[unit]
        elif kw == "aggregate":
            if prog.aggs is not None:
                raise BadDSL("multiple aggregate statements")
            prog.aggs = parse_agg_list(line[m.end():])
        else:
            raise BadDSL(f"unknown statement {kw!r}")
    if prog.aggs is None:
        raise BadDSL("missing aggregate statement")


def parse_agg_list(text):
    p = Parser(text)
    aggs = []
    seen = set()
    while True:
        fn = p.expect_ident()
        if fn not in AGG_FUNCS:
            raise BadDSL(f"unknown aggregate function {fn!r}")
        p.expect_op("(")
        if p.at_op("*"):
            p.next()
            col = "*"
            if fn != "count":
                raise BadDSL(f"{fn}(*) is not allowed")
        else:
            col = p.expect_ident()
        p.expect_op(")")
        if not p.at_ident("as"):
            raise BadDSL(f"aggregate {fn} requires an alias")
        p.next()
        alias = p.expect_ident()
        if alias in seen:
            raise BadDSL(f"duplicate alias {alias!r}")
        seen.add(alias)
        aggs.append((fn, col, alias))
        if p.at_op(","):
            p.next()
            continue
        p.expect_eof()
        break
    return aggs


# ---------------------------------------------------------------- type checking

PARAMS = {}  # name -> (type, value); constants for the run


def col_refs(expr, out=None):
    """Collect column names referenced by an expression."""
    if out is None:
        out = []
    if isinstance(expr, Col):
        out.append(expr.name)
    elif isinstance(expr, Unary):
        col_refs(expr.operand, out)
    elif isinstance(expr, Binary):
        col_refs(expr.left, out)
        col_refs(expr.right, out)
    elif isinstance(expr, Cast):
        col_refs(expr.expr, out)
    elif isinstance(expr, Call) and expr.name != "param":
        for a in expr.args:
            col_refs(a, out)
    return out


def param_name(expr):
    if len(expr.args) != 1 or not (isinstance(expr.args[0], Lit) and expr.args[0].type == STR):
        raise BadDSL("param() takes a single string literal")
    name = expr.args[0].value
    if name not in PARAMS:
        raise BadDSL(f"unknown param {name!r}")
    return name


def unify(a, b, what):
    if a == b:
        return a
    if a in NUMERIC and b in NUMERIC:
        return FLOAT
    raise TypeErr(f"{what}: incompatible types {a} and {b}")


def compatible(declared, actual):
    return declared == actual or (declared == FLOAT and actual == INT)


CASTS = {
    INT: {INT, FLOAT, STR, BOOL},
    FLOAT: {INT, FLOAT, STR, BOOL},
    STR: {INT, FLOAT, STR, BOOL, TS},
    BOOL: {INT, FLOAT, STR, BOOL},
    TS: {STR, TS},
}


def type_of(expr, schema, post=False):
    if isinstance(expr, Lit):
        return expr.type
    if isinstance(expr, Col):
        if expr.name not in schema:
            raise TypeErr(f"unknown column {expr.name!r}")
        return schema[expr.name]
    if isinstance(expr, Cast):
        t = type_of(expr.expr, schema, post)
        if t not in CASTS[expr.type]:
            raise TypeErr(f"cannot cast {t} to {expr.type}")
        return expr.type
    if isinstance(expr, Unary):
        t = type_of(expr.operand, schema, post)
        if expr.op == "!":
            if t != BOOL:
                raise TypeErr("'!' requires a boolean operand")
            return BOOL
        if t not in NUMERIC:
            raise TypeErr("unary '-' requires a numeric operand")
        return t
    if isinstance(expr, Binary):
        op = expr.op
        if op == "in":
            if not (isinstance(expr.left, Lit) and expr.left.type == STR):
                raise TypeErr("left side of 'in' must be a string literal")
            if not isinstance(expr.right, Col) or type_of(expr.right, schema, post) != STR:
                raise TypeErr("right side of 'in' must be a string column")
            return BOOL
        lt = type_of(expr.left, schema, post)
        rt = type_of(expr.right, schema, post)
        if op in ("&", "|"):
            if lt != BOOL or rt != BOOL:
                raise TypeErr(f"'{op}' requires boolean operands")
            return BOOL
        if op in CMP_OPS:
            if kind_of(lt) != kind_of(rt):
                raise TypeErr(f"cannot compare {lt} with {rt}")
            if lt == BOOL and op not in ("==", "!="):
                raise TypeErr("booleans support only == and !=")
            return BOOL
        # arithmetic
        if lt not in NUMERIC or rt not in NUMERIC:
            raise TypeErr(f"'{op}' requires numeric operands")
        if op == "/":
            return FLOAT
        return INT if (lt == INT and rt == INT) else FLOAT
    if isinstance(expr, Call):
        name, args = expr.name, expr.args
        if name == "param":
            return PARAMS[param_name(expr)][0]
        if name in WINDOW_FUNCS:
            if not post:
                raise BadDSL(f"{name}() is only allowed in @stage(post_agg) calcs")
            if len(args) != 2:
                raise BadDSL(f"{name} takes exactly 2 arguments")
            k = args[1]
            if isinstance(k, Lit):
                if k.type != INT:
                    raise TypeErr(f"{name} offset must be an int")
                if k.value <= 0:
                    raise TypeErr(f"{name} offset must be positive")
            elif isinstance(k, Call) and k.name == "param":
                ptype, pval = PARAMS[param_name(k)]
                if ptype != INT:
                    raise TypeErr(f"{name} offset param must be an int")
                if pval <= 0:
                    raise TypeErr(f"{name} offset must be positive")
            else:
                raise TypeErr(f"{name} offset must be an int literal or int param")
            return type_of(args[0], schema, post)
        if name == "coalesce":
            if len(args) != 2:
                raise BadDSL("coalesce takes exactly 2 arguments")
            return unify(type_of(args[0], schema, post), type_of(args[1], schema, post),
                         "coalesce")
        if name in STR_FUNCS:
            if len(args) != 2:
                raise BadDSL(f"{name} takes exactly 2 arguments")
            for a in args:
                if type_of(a, schema, post) != STR:
                    raise TypeErr(f"{name} requires string arguments")
            return BOOL
        if name == "round":
            if len(args) not in (1, 2):
                raise BadDSL("round takes 1 or 2 arguments")
            t = type_of(args[0], schema, post)
            if t not in NUMERIC:
                raise TypeErr("round requires a numeric argument")
            if len(args) == 2:
                d = args[1]
                if not (isinstance(d, Lit) and d.type == INT):
                    raise TypeErr("round digits must be an integer literal")
            return FLOAT if t == FLOAT else INT
        if len(args) != 1:
            raise BadDSL(f"{name} takes exactly 1 argument")
        t = type_of(args[0], schema, post)
        if name == "len":
            if t != STR:
                raise TypeErr("len requires a string argument")
            return INT
        if t != TS:
            raise TypeErr(f"{name} requires a timestamp argument")
        return INT
    raise TypeErr("invalid expression")  # pragma: no cover


# ---------------------------------------------------------------- evaluation

def round_half_away(x, digits):
    if not math.isfinite(x):
        raise RuntimeErr("cannot round non-finite value")
    d = Decimal(repr(float(x)))
    q = Decimal(1).scaleb(-digits)
    r = d.quantize(q, rounding=ROUND_HALF_UP)
    return float(r)


def check_finite(v):
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("non-finite numeric result")
    return v


def do_cast(v, t):
    if v is None:
        return None
    try:
        if t == STR:
            if isinstance(v, datetime):
                return iso_z(v)
            if isinstance(v, bool):
                return "true" if v else "false"
            if isinstance(v, float) and v.is_integer():
                return str(int(v))
            return str(v)
        if t == BOOL:
            if isinstance(v, str):
                s = v.strip().lower()
                if s in ("true", "1"):
                    return True
                if s in ("false", "0"):
                    return False
                raise ValueError(v)
            return bool(v)
        if t == INT:
            if isinstance(v, str):
                n = parse_number(v)
                if n is None:
                    raise ValueError(v)
                v = n
            if isinstance(v, float) and not math.isfinite(v):
                raise ValueError(v)
            return int(v)
        if t == FLOAT:
            if isinstance(v, str):
                n = parse_number(v)
                if n is None:
                    raise ValueError(v)
                return n
            return float(v)
        if t == TS:
            if isinstance(v, datetime):
                return v
            return make_ts_parser(None, timezone.utc)(v)
    except (ValueError, OverflowError, BadIO):
        raise RuntimeErr(f"cannot cast {v!r} to {t}")
    return v  # pragma: no cover


def evaluate(expr, row, ctx=None):
    if isinstance(expr, Lit):
        return expr.value
    if isinstance(expr, Col):
        return row[expr.name]
    if isinstance(expr, Cast):
        return do_cast(evaluate(expr.expr, row, ctx), expr.type)
    if isinstance(expr, Unary):
        v = evaluate(expr.operand, row, ctx)
        if v is None:
            return None
        return (not v) if expr.op == "!" else -v
    if isinstance(expr, Binary):
        op = expr.op
        if op in ("&", "|"):
            # three-valued (Kleene) logic with short-circuit on the dominant value
            dominant = op == "|"
            a = evaluate(expr.left, row, ctx)
            if a is dominant:
                return dominant
            b = evaluate(expr.right, row, ctx)
            if b is dominant:
                return dominant
            if a is None or b is None:
                return None
            return not dominant
        a = evaluate(expr.left, row, ctx)
        b = evaluate(expr.right, row, ctx)
        if a is None or b is None:
            return None
        if op == "in":
            return a in b
        if op == "==":
            return a == b
        if op == "!=":
            return a != b
        if op == "<":
            return a < b
        if op == "<=":
            return a <= b
        if op == ">":
            return a > b
        if op == ">=":
            return a >= b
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
    if isinstance(expr, Call):
        name = expr.name
        if name == "param":
            return PARAMS[expr.args[0].value][1]
        if name in WINDOW_FUNCS:
            rows, idx = ctx
            k = evaluate(expr.args[1], row, ctx)
            j = idx - k if name == "lag" else idx + k
            if j < 0 or j >= len(rows):
                return None
            return evaluate(expr.args[0], rows[j], (rows, j))
        if name == "coalesce":
            a = evaluate(expr.args[0], row, ctx)
            return a if a is not None else evaluate(expr.args[1], row, ctx)
        vals = [evaluate(a, row, ctx) for a in expr.args]
        if vals[0] is None or (len(vals) > 1 and vals[1] is None):
            return None
        if name == "starts_with":
            return vals[0].startswith(vals[1])
        if name == "ends_with":
            return vals[0].endswith(vals[1])
        if name == "contains":
            return vals[1] in vals[0]
        if name == "len":
            return len(vals[0])
        if name == "day":
            return vals[0].day
        if name == "month":
            return vals[0].month
        if name == "year":
            return vals[0].year
        if name == "round":
            digits = vals[1] if len(vals) > 1 else 0
            r = round_half_away(vals[0], digits)
            if isinstance(vals[0], int):
                return int(r)
            return r
    raise RuntimeErr("invalid expression")  # pragma: no cover


# ---------------------------------------------------------------- input loading

REQUIRED = {
    "timestamp": TS, "location": STR, "item": STR, "price": FLOAT,
    "quantity": FLOAT, "unit": STR, "category": STR,
}

NUM_RE = re.compile(r"[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?")
INT_RE = re.compile(r"[+-]?\d+")

SRC = "\x00src"  # hidden per-row key holding (file, line)

PARSE_TYPE_MISMATCH = "PARSE_TYPE_MISMATCH"
TIMESTAMP_PARSE_ERROR = "TIMESTAMP_PARSE_ERROR"
RUNTIME_ERROR = "RUNTIME_ERROR"
TYPE_ERROR = "TYPE_ERROR"
MISSING_REQUIRED_FIELD = "MISSING_REQUIRED_FIELD"
PARQUET_TYPE_MISMATCH = "PARQUET_TYPE_MISMATCH"

STRICT_ERRORS = {
    PARSE_TYPE_MISMATCH: BadIO,
    TIMESTAMP_PARSE_ERROR: BadIO,
    RUNTIME_ERROR: RuntimeErr,
    TYPE_ERROR: TypeErr,
    MISSING_REQUIRED_FIELD: TypeErr,
    PARQUET_TYPE_MISMATCH: TypeErr,
}


class BadValue(Exception):
    def __init__(self, cls, message):
        super().__init__(message)
        self.cls = cls
        self.message = message


class Quality:
    """Collects rejected rows (non-strict) or aborts on the first one (strict)."""

    def __init__(self, strict):
        self.strict = strict
        self.bad = []

    def reject(self, src, cls, message, context=None):
        if self.strict:
            raise STRICT_ERRORS[cls](f"{src[0]}:{src[1]}: {message}")
        rec = {"file": src[0], "line": src[1], "error": cls, "message": message,
               "context": context or {}}
        self.bad.append(rec)

    def write(self, path):
        if not self.bad or not path:
            return
        recs = sorted(self.bad, key=lambda r: (r["file"], r["line"]))
        try:
            with open(path, "w", encoding="utf-8") as f:
                for r in recs:
                    f.write(json.dumps(r, sort_keys=True, ensure_ascii=False,
                                       default=str) + "\n")
        except OSError as e:
            raise BadIO(f"cannot write bad records {path}: {e}")


def parse_number(s):
    s = s.strip()
    if not NUM_RE.fullmatch(s):
        return None
    return float(s)


def make_ts_parser(fmt, tz):
    def parse(s):
        s = s.strip()
        try:
            if fmt:
                dt = datetime.strptime(s, fmt)
            else:
                v = s
                if v.endswith("z"):
                    v = v[:-1] + "Z"
                dt = datetime.fromisoformat(v)
        except ValueError:
            raise BadIO(f"invalid timestamp {s!r}")
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(timezone.utc)
    return parse


def parse_cell(v, t, h, parse_ts):
    if t == TS:
        try:
            return parse_ts(v)
        except BadIO as e:
            raise BadValue(TIMESTAMP_PARSE_ERROR, f"{e.message} in column {h!r}")
    if t == STR:
        return v
    if t == BOOL:
        s = v.strip().lower()
        if s in ("true", "1"):
            return True
        if s in ("false", "0"):
            return False
        raise BadValue(PARSE_TYPE_MISMATCH, f"invalid boolean {v!r} in column {h!r}")
    if t == INT:
        if not INT_RE.fullmatch(v.strip()):
            raise BadValue(PARSE_TYPE_MISMATCH, f"invalid integer {v!r} in column {h!r}")
        return int(v.strip())
    n = parse_number(v)
    if n is None or not math.isfinite(n):
        raise BadValue(PARSE_TYPE_MISMATCH, f"invalid number {v!r} in column {h!r}")
    return n


# ---- discovery

GLOB_CHARS = set("*?[")
EXTENSIONS = [
    (".csv.gz", "csv", True), (".tsv.gz", "tsv", True),
    (".csv", "csv", False), (".tsv", "tsv", False), (".parquet", "parquet", False),
]


def detect_format(path, forced):
    low = os.path.basename(path).lower()
    for ext, fmt, gz in EXTENSIONS:
        if low.endswith(ext):
            return fmt, gz
    if forced and forced != "auto":
        gz = low.endswith(".gz")
        if not gz and forced != "parquet":
            try:
                with open(path, "rb") as f:
                    gz = f.read(2) == b"\x1f\x8b"
            except OSError:
                gz = False
        return forced, gz
    return None


def discover(inputs, recursive, forced):
    found = {}  # realpath -> (display, fmt, gz)

    def add_file(p, explicit):
        det = detect_format(p, forced)
        if det is None:
            if explicit:
                raise BadIO(f"cannot determine format of {p} (use --format)")
            return
        real = os.path.realpath(p)
        if real not in found:
            found[real] = (os.path.abspath(p), det[0], det[1])

    def add_dir(d):
        try:
            if recursive:
                for root, dirs, names in os.walk(d):
                    dirs[:] = sorted(x for x in dirs if not x.startswith("."))
                    for nme in sorted(names):
                        if not nme.startswith("."):
                            add_file(os.path.join(root, nme), False)
            else:
                for nme in sorted(os.listdir(d)):
                    p = os.path.join(d, nme)
                    if not nme.startswith(".") and os.path.isfile(p):
                        add_file(p, False)
        except OSError as e:
            raise BadIO(f"cannot list directory {d}: {e}")

    for spec in inputs:
        if os.path.isdir(spec):
            add_dir(spec)
        elif os.path.isfile(spec):
            add_file(spec, True)
        elif GLOB_CHARS & set(spec):
            matches = sorted(glob.glob(spec, recursive=recursive))
            if not matches:
                raise BadIO(f"no files match {spec!r}")
            for m in matches:
                if os.path.isdir(m):
                    add_dir(m)
                elif os.path.isfile(m):
                    add_file(m, True)
        else:
            raise BadIO(f"input not found: {spec}")
    if not found:
        raise BadIO("no input files found")
    return sorted(found.values())


# ---- raw readers

class Source:
    """One input file, read but not yet converted to typed rows."""

    def __init__(self, path, fmt, gz):
        self.path, self.fmt, self.gz = path, fmt, gz
        self.header = []
        self.records = []   # text: [(line, [cells])]
        self.table = None   # parquet: pyarrow.Table


def read_source(path, fmt, gz):
    src = Source(path, fmt, gz)
    if fmt == "parquet":
        try:
            import pyarrow.parquet as pq
        except ImportError:  # pragma: no cover
            raise BadIO("parquet support requires pyarrow")
        try:
            src.table = pq.read_table(path)
        except Exception as e:  # pyarrow raises various error types
            raise BadIO(f"cannot read parquet {path}: {e}")
        src.header = list(src.table.column_names)
        return src
    delim = "\t" if fmt == "tsv" else ","
    try:
        if gz:
            f = gzip.open(path, "rt", encoding="utf-8-sig", newline="")
        else:
            f = open(path, encoding="utf-8-sig", newline="")
        with f:
            reader = csv.reader(f, delimiter=delim, quotechar='"', doublequote=True)
            records = []
            prev = 0
            for rec in reader:
                records.append((prev + 1, rec))
                prev = reader.line_num
    except (OSError, UnicodeDecodeError, csv.Error, EOFError, zlib.error) as e:
        raise BadIO(f"cannot read {path}: {e}")
    if not records:
        raise BadIO(f"{path} is empty (header row required)")
    header = [h.strip() for h in records[0][1]]
    if len(set(header)) != len(header):
        raise BadIO(f"duplicate column names in {path}")
    src.header = header
    src.records = [(ln, r) for ln, r in records[1:] if any(c.strip() for c in r)]
    return src


def arrow_kind(t):
    import pyarrow as pa
    if pa.types.is_dictionary(t):
        t = t.value_type
    if pa.types.is_boolean(t):
        return BOOL
    if pa.types.is_integer(t):
        return INT
    if pa.types.is_floating(t) or pa.types.is_decimal(t):
        return FLOAT
    if pa.types.is_timestamp(t):
        return TS
    if pa.types.is_string(t) or pa.types.is_large_string(t):
        return STR
    return None


def infer_plain_schema(sources, nulls):
    """Plain mode: fixed required columns plus inferred extra columns."""
    kinds = {}
    for s in sources:
        if s.fmt == "parquet":
            for fld in s.table.schema:
                if fld.name not in REQUIRED:
                    kinds.setdefault(fld.name, set()).add(arrow_kind(fld.type) or STR)
            continue
        for i, h in enumerate(s.header):
            if h in REQUIRED:
                continue
            ks = kinds.setdefault(h, set())
            for _, r in s.records:
                if i >= len(r) or len(r) != len(s.header):
                    continue
                v = r[i]
                if is_null(v, nulls):
                    continue
                ks.add(FLOAT if parse_number(v) is not None else STR)
    schema = dict(REQUIRED)
    for h in sorted(kinds):
        ks = kinds[h]
        if not ks:
            schema[h] = STR
        elif ks <= {INT, FLOAT}:
            schema[h] = FLOAT
        elif len(ks) == 1:
            schema[h] = next(iter(ks))
        else:
            schema[h] = STR
    return schema


def is_null(v, nulls):
    s = v.strip()
    return s == "" or v in nulls or s in nulls


# ---- conversion to typed rows

def text_rows(src, schema, nulls, parse_ts, quality):
    cols = [(src.header.index(h) if h in src.header else None, h, t) for h, t in schema.items()]
    width = len(src.header)
    rows = []
    for line, rec in src.records:
        where = (src.path, line)
        if len(rec) != width:
            quality.reject(where, PARSE_TYPE_MISMATCH,
                           f"row has {len(rec)} fields, header has {width}",
                           {"format": src.fmt, "expected_fields": width,
                            "actual_fields": len(rec)})
            continue
        row = {}
        try:
            for i, h, t in cols:
                if i is None:
                    row[h] = None
                    continue
                v = rec[i]
                row[h] = None if is_null(v, nulls) else parse_cell(v, t, h, parse_ts)
        except BadValue as e:
            quality.reject(where, e.cls, e.message,
                           {"format": src.fmt, "column": h, "expected_type": t,
                            "value": rec[i]})
            continue
        row[SRC] = where
        rows.append(row)
    return rows


def parquet_column(col, t, tz):
    """Convert a pyarrow ChunkedArray to python values for DSL type t.

    Returns (values, ok) where ok=False means the column type cannot be reconciled."""
    import pyarrow as pa
    at = col.type
    if pa.types.is_dictionary(at):
        col = pa.chunked_array([c.dictionary_decode() for c in col.chunks], at.value_type)
        at = col.type
    kind = arrow_kind(at)
    if t == TS and kind == TS:
        scale = {"s": 1_000_000, "ms": 1000, "us": 1, "ns": None}[at.unit]
        ints = col.cast(pa.int64()).to_pylist()
        naive = at.tz is None
        out = []
        base = datetime(1970, 1, 1)
        for v in ints:
            if v is None:
                out.append(None)
                continue
            us = v // 1000 if scale is None else v * scale
            dt = base + timedelta(microseconds=us)
            if naive:
                dt = dt.replace(tzinfo=tz).astimezone(timezone.utc)
            else:
                dt = dt.replace(tzinfo=timezone.utc)
            out.append(dt)
        return out, True
    if t == INT and kind == INT:
        return col.to_pylist(), True
    if t == FLOAT and kind in (INT, FLOAT):
        out = []
        for v in col.to_pylist():
            if v is None:
                out.append(None)
            else:
                f = float(v)
                out.append(f if math.isfinite(f) else None)
        return out, True
    if t == BOOL and kind == BOOL:
        return col.to_pylist(), True
    if t == STR and kind == STR:
        return col.to_pylist(), True
    return col.to_pylist(), False


def parquet_rows(src, schema, tz, quality):
    table = src.table
    n = table.num_rows
    columns = {}
    bad = {}  # row index -> (column, arrow type, value)
    for h, t in schema.items():
        if h not in src.header:
            columns[h] = [None] * n
            continue
        col = table.column(h)
        vals, ok = parquet_column(col, t, tz)
        if not ok:
            for i, v in enumerate(vals):
                if v is not None and i not in bad:
                    bad[i] = (h, t, str(col.type), v)
            vals = [None] * n
        columns[h] = vals
    rows = []
    names = list(schema)
    for i in range(n):
        where = (src.path, i + 1)
        if i in bad:
            h, t, at, v = bad[i]
            quality.reject(where, PARQUET_TYPE_MISMATCH,
                           f"parquet column {h!r} of type {at} cannot be read as {t}",
                           {"format": "parquet", "column": h, "expected_type": t,
                            "parquet_type": at, "value": repr(v), "row_index": i})
            continue
        row = {h: columns[h][i] for h in names}
        row[SRC] = where
        rows.append(row)
    return rows


def load_rows(sources, schema, nulls, fmt, tz, quality):
    parse_ts = make_ts_parser(fmt, tz)
    rows = []
    for src in sources:
        missing = [h for h in schema if h not in src.header]
        if missing and quality.strict:
            raise TypeErr(f"{src.path}: missing columns: {', '.join(missing)}")
        if src.fmt == "parquet":
            rows.extend(parquet_rows(src, schema, tz, quality))
        else:
            rows.extend(text_rows(src, schema, nulls, parse_ts, quality))
    return rows


# ---------------------------------------------------------------- schemas & params

def resolve_schema(schemas, name, visiting=()):
    if name not in schemas:
        raise BadDSL(f"unknown schema {name!r}")
    if name in visiting:
        raise BadDSL(f"circular schema inheritance involving {name!r}")
    base, fields = schemas[name]
    resolved = {}  # field -> (type, expr|None), insertion ordered
    if base is not None:
        resolved = dict(resolve_schema(schemas, base, visiting + (name,)))
    for fname, ftype, expr in fields:
        if fname in resolved:
            old = resolved[fname][0]
            if not (old == ftype or (old == INT and ftype == FLOAT)):
                raise TypeErr(f"illegal override of {fname!r} in schema {name!r}: {old} -> {ftype}")
        resolved[fname] = (ftype, expr)
    return resolved


def typecheck_schema(resolved):
    types = {}
    for fname, (ftype, expr) in resolved.items():
        if expr is not None:
            for ref in col_refs(expr):
                if ref not in types:
                    raise BadDSL(f"calculated field {fname!r} references unknown or later field {ref!r}")
            t = type_of(expr, types)
            if not compatible(ftype, t):
                raise TypeErr(f"calculated field {fname!r} declared {ftype} but is {t}")
        types[fname] = ftype


def parse_param_value(text, t, tz):
    s = text.strip()
    if t == STR:
        return text
    if t == INT:
        if not re.fullmatch(r"[+-]?\d+", s):
            raise TypeErr(f"invalid int param value {text!r}")
        return int(s)
    if t == FLOAT:
        n = parse_number(s)
        if n is None:
            raise TypeErr(f"invalid float param value {text!r}")
        return n
    if t == BOOL:
        if s.lower() == "true":
            return True
        if s.lower() == "false":
            return False
        raise TypeErr(f"invalid bool param value {text!r}")
    try:
        return make_ts_parser(None, tz)(s)
    except BadIO:
        raise TypeErr(f"invalid timestamp param value {text!r}")


def resolve_params(decls, cli, tz):
    PARAMS.clear()
    for name, ptype, default in decls:
        if ptype is None:
            ptype = default.type if default is not None else STR
        if name in cli:
            value = parse_param_value(cli[name], ptype, tz)
        elif default is not None:
            if ptype == TS and default.type == STR:
                value = parse_param_value(default.value, TS, tz)
            elif compatible(ptype, default.type):
                value = float(default.value) if ptype == FLOAT else default.value
            else:
                raise TypeErr(f"default for param {name!r} is not a {ptype}")
        else:
            raise BadDSL(f"param {name!r} has no default and was not provided")
        PARAMS[name] = (ptype, value)


# ---------------------------------------------------------------- aggregation

def compute_agg(fn, values, n_rows):
    if values is not None:
        values = [v for v in values if v is not None]
    if fn == "count":
        return n_rows if values is None else len(values)
    if not values:
        return None
    n = len(values)
    all_int = all(isinstance(v, int) for v in values)
    if fn == "sum":
        return sum(values) if all_int else math.fsum(values)
    if fn == "min":
        return min(values)
    if fn == "max":
        return max(values)
    if fn == "average":
        return (sum(values) if all_int else math.fsum(values)) / n
    if fn == "median":
        s = sorted(values)
        mid = n // 2
        if n % 2:
            return s[mid]
        return (s[mid - 1] + s[mid]) / 2
    mean = math.fsum(values) / n
    var = math.fsum((v - mean) ** 2 for v in values) / n
    if fn == "var":
        return var
    return math.sqrt(var)


def agg_type(fn, col_type):
    if fn == "count":
        return INT
    if fn in ("sum", "min", "max"):
        return col_type
    return FLOAT


def iso_z(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_json_value(v):
    if isinstance(v, datetime):
        return iso_z(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            raise RuntimeErr("non-finite numeric result")
        if v.is_integer() and abs(v) < 2 ** 53:
            return int(v)
    return v


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


ROW_ERRORS = (RuntimeErr, ArithmeticError, ValueError)


def row_error(quality, r, e, what):
    msg = e.message if isinstance(e, MTLError) else str(e)
    quality.reject(r[SRC], RUNTIME_ERROR, f"{what}: {msg}", {"stage": "pre", "expression": what})


def materialize(rows, name, expr, ctype, quality):
    out = []
    for r in rows:
        try:
            v = check_finite(evaluate(expr, r))
        except ROW_ERRORS as e:
            row_error(quality, r, e, name)
            continue
        r = dict(r)
        if ctype == FLOAT and isinstance(v, int) and not isinstance(v, bool):
            v = float(v)
        r[name] = v
        out.append(r)
    return out


def apply_filter(rows, expr, quality):
    out = []
    for r in rows:
        try:
            keep = evaluate(expr, r)
        except ROW_ERRORS as e:
            row_error(quality, r, e, "filter")
            continue
        if keep is True:
            out.append(r)
    return out


def null_key(key):
    return tuple((v is not None, v) for v in key)


def run(prog, schema, get_rows, schema_calcs=(), quality=None):
    ops, group_by, window, aggs = prog.ops, prog.group_by, prog.window, prog.aggs
    schema = dict(schema)
    base_fields = set(schema) | {n for n, _, _ in schema_calcs}
    for name, expr, ctype in schema_calcs:
        schema[name] = ctype
    aliases = {a[2] for a in aggs}
    post_names = {n for n, _, _ in prog.post_calcs}

    # pre-stage calcs
    calc_names = set()
    for name, expr, ctype in prog.pre_calcs:
        if name in base_fields or name in calc_names:
            raise BadDSL(f"calc name {name!r} collides with an existing field")
        calc_names.add(name)
        for ref in col_refs(expr):
            if ref not in schema and (ref in aliases or ref in post_names):
                raise BadDSL(f"pre-stage calc {name!r} cannot reference {ref!r}")
        t = type_of(expr, schema)
        if not compatible(ctype, t):
            raise TypeErr(f"calc {name!r} declared {ctype} but is {t}")
        schema[name] = ctype

    # static type checking
    for op in ops:
        if isinstance(op, FilterStmt):
            if type_of(op.expr, schema) != BOOL:
                raise TypeErr("filter expression must be boolean")
        else:
            schema[op.name] = type_of(op.expr, schema)
    for c in group_by or []:
        if c not in schema:
            raise TypeErr(f"unknown group_by column {c!r}")
    for fn, col, alias in aggs:
        if col == "*":
            continue
        if col not in schema:
            raise TypeErr(f"unknown column {col!r} in aggregate")
        if fn != "count" and schema[col] not in NUMERIC:
            raise TypeErr(f"aggregate {fn} requires a numeric column, got {schema[col]}")
    if window is not None and schema.get("timestamp") != TS:
        raise TypeErr("window requires a timestamp column")

    # post-agg typing environment
    post_env = {}
    if window is not None:
        post_env["window_start"] = TS
        post_env["window_end"] = TS
    for c in group_by or []:
        post_env[c] = schema[c]
    for fn, col, alias in aggs:
        if alias in post_env:
            raise BadDSL(f"aggregate alias {alias!r} collides with a key")
        post_env[alias] = agg_type(fn, INT if col == "*" else schema[col])
    for name, expr, ctype in prog.post_calcs:
        if name in post_env or name in calc_names:
            raise BadDSL(f"calc name {name!r} collides with an existing field")
        calc_names.add(name)
        t = type_of(expr, post_env, post=True)
        if not compatible(ctype, t):
            raise TypeErr(f"calc {name!r} declared {ctype} but is {t}")
        post_env[name] = ctype

    # execution
    rows = get_rows()
    for name, expr, ctype in schema_calcs:
        rows = materialize(rows, name, expr, ctype, quality)
    for name, expr, ctype in prog.pre_calcs:
        rows = materialize(rows, name, expr, ctype, quality)
    for op in ops:
        if isinstance(op, FilterStmt):
            rows = apply_filter(rows, op.expr, quality)
        else:
            rows = materialize(rows, op.name, op.expr, None, quality)

    if window is not None:
        kept = []
        for r in rows:
            if r["timestamp"] is None:
                quality.reject(r[SRC], MISSING_REQUIRED_FIELD,
                               "null timestamp cannot be assigned to a window",
                               {"column": "timestamp"})
            else:
                kept.append(r)
        rows = kept

    groups = {}
    for r in rows:
        key = []
        if window is not None:
            secs = (r["timestamp"] - EPOCH) // timedelta(seconds=1)
            key.append((secs // window) * window)
        for c in group_by or []:
            key.append(r[c])
        groups.setdefault(tuple(key), []).append(r)

    sorted_aliases = sorted(aggs, key=lambda a: a[2])

    def agg_obj(grp_rows, obj):
        for fn, col, alias in sorted_aliases:
            vals = None if col == "*" else [r[col] for r in grp_rows]
            obj[alias] = check_finite(compute_agg(fn, vals, len(grp_rows)))
        return obj

    single = window is None and not group_by
    if single:
        out = [agg_obj(rows, {})]
    else:
        out = []
        for key in sorted(groups, key=null_key):
            obj = {}
            idx = 0
            if window is not None:
                start = EPOCH + timedelta(seconds=key[0])
                obj["window_start"] = start
                obj["window_end"] = start + timedelta(seconds=window)
                idx = 1
            for c in group_by or []:
                obj[c] = key[idx]
                idx += 1
            out.append(agg_obj(groups[key], obj))

    # post-aggregation calcs, in declaration order over the sorted result
    for name, expr, ctype in prog.post_calcs:
        vals = [check_finite(evaluate(expr, r, (out, i))) for i, r in enumerate(out)]
        for r, v in zip(out, vals):
            r[name] = v

    post_order = sorted(n for n, _, _ in prog.post_calcs)
    final = []
    for r in out:
        obj = {}
        for k in r:
            if k not in post_names:
                obj[k] = to_json_value(r[k])
        for k in post_order:
            obj[k] = to_json_value(r[k])
        final.append(obj)
    return final[0] if single else final


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = _ArgParser(prog="mtl.py", add_help=True)
    ap.add_argument("--input", "--csv", dest="input", action="append", default=[])
    ap.add_argument("--dsl", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--tz", default="UTC")
    ap.add_argument("--timestamp-format", default=None)
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--param", action="append", default=[])
    ap.add_argument("--recursive", action="store_true")
    ap.add_argument("--format", default="auto", type=str.lower,
                    choices=["auto", "csv", "tsv", "parquet"])
    ap.add_argument("--nulls", default=None)
    ap.add_argument("--bad-records-out", default=None)
    args = ap.parse_args(argv)
    if not args.input:
        raise BadIO("invalid arguments: the following arguments are required: --input")
    if args.nulls is None:
        nulls = {"null", "NULL", "NaN"}
    else:
        nulls = {m for m in args.nulls.split(",") if m != ""}

    cli_params = {}
    for p in args.param:
        if "=" not in p:
            raise BadIO(f"invalid --param {p!r} (expected key=value)")
        k, v = p.split("=", 1)
        k = k.strip()
        if not k:
            raise BadIO(f"invalid --param {p!r} (empty key)")
        cli_params[k] = v

    if args.dsl == "-":
        try:
            dsl_text = sys.stdin.read()
        except (OSError, UnicodeDecodeError) as e:
            raise BadIO(f"cannot read DSL from stdin: {e}")
    else:
        try:
            with open(args.dsl, encoding="utf-8") as f:
                dsl_text = f.read()
        except (OSError, UnicodeDecodeError) as e:
            raise BadIO(f"cannot read DSL {args.dsl}: {e}")

    try:
        if args.tz.upper() == "UTC":
            tz = timezone.utc
        else:
            tz = ZoneInfo(args.tz)
    except (ZoneInfoNotFoundError, ValueError, TypeError, OSError):
        raise BadIO(f"unknown timezone {args.tz!r}")

    prog = parse_program(dsl_text)
    resolve_params(prog.params, cli_params, tz)
    files = discover(args.input, args.recursive, args.format)
    sources = [read_source(*f) for f in files]
    quality = Quality(args.strict)
    if prog.using is not None:
        for sname in prog.schemas:
            resolve_schema(prog.schemas, sname)
        resolved = resolve_schema(prog.schemas, prog.using)
        typecheck_schema(resolved)
        schema = {f: t for f, (t, e) in resolved.items() if e is None}
        schema_calcs = [(f, e, t) for f, (t, e) in resolved.items() if e is not None]
    else:
        schema = infer_plain_schema(sources, nulls)
        schema_calcs = []

    def get_rows():
        return load_rows(sources, schema, nulls, args.timestamp_format, tz, quality)
    result = run(prog, schema, get_rows, schema_calcs, quality)
    quality.write(args.bad_records_out)
    text = json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n"

    if args.out and args.out != "-" and args.out.lower() != "stdout":
        try:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError as e:
            raise BadIO(f"cannot write output {args.out}: {e}")
    else:
        sys.stdout.write(text)
    return 0


def entry():
    try:
        code = main()
    except MTLError as e:
        msg = " ".join(str(e.message).split())
        sys.stderr.write(f"ERROR:{e.kind}:{msg}\n")
        code = e.code
    except RecursionError:
        sys.stderr.write("ERROR:bad_dsl:expression too deeply nested\n")
        code = 1
    except (ZeroDivisionError, OverflowError, ArithmeticError) as e:
        sys.stderr.write(f"ERROR:runtime_error:{e}\n")
        code = 4
    sys.exit(code)


if __name__ == "__main__":
    entry()
