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


class ConfigErr(MTLError):
    kind = "config_error"
    code = 5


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


QUAL_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*")


def tokenize(text, qualified=False):
    toks = []
    pos = 0
    while pos < len(text):
        if qualified:
            qm = QUAL_RE.match(text, pos)
            if qm and (pos == 0 or not (text[pos - 1].isalnum() or text[pos - 1] in "_.")):
                toks.append(Tok("ident", qm.group(0)))
                pos = qm.end()
                continue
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
    def __init__(self, text, qualified=False):
        self.text = text
        self.toks = tokenize(text, qualified)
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
        self.sources = None        # [(source_name, alias)]
        self.withs = {}            # alias -> [("calc", name, expr, type) | ("filter", expr)]
        self.joins = []            # [JoinSpec]
        self.name = None
        self.window_text = None


JOIN_TYPES = {"inner", "left", "right", "full"}
WITHIN_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


class JoinSpec:
    def __init__(self, left, right, on, within, jtype, project, alias):
        self.left, self.right, self.on = left, right, on
        self.within, self.type, self.project, self.alias = within, jtype, project, alias


def parse_sources_block(items):
    text = " ".join(items)
    entries = [e.strip() for e in text.split(",")]
    if entries and entries[-1] == "":
        entries.pop()
    out = []
    aliases = set()
    for e in entries:
        m = re.fullmatch(rf"({IDENT})\s+as\s+({IDENT})", e)
        if not m:
            raise BadDSL(f"invalid sources entry {e!r}")
        if m.group(2) in aliases or m.group(2) == "_":
            raise BadDSL(f"duplicate source alias {m.group(2)!r}")
        aliases.add(m.group(2))
        out.append((m.group(1), m.group(2)))
    if not out:
        raise BadDSL("empty sources block")
    return out


def parse_with_block(items):
    ops = []
    for line in items:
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
            stage = stage or "pre"
            if stage == "post_agg":
                raise TypeErr(f"post_agg calc {name!r} is not allowed inside a with block")
            if stage != "pre":
                raise BadDSL(f"unknown stage {stage!r}")
            p = Parser(etext)
            expr = p.parse_expr()
            p.expect_eof()
            ops.append(("calc", name, expr, ctype))
        elif kw == "filter":
            p = Parser(line[m.end():])
            p.expect_op("(")
            expr = p.parse_expr()
            p.expect_op(")")
            p.expect_eof()
            ops.append(("filter", expr))
        else:
            raise BadDSL(f"statement {kw!r} is not allowed inside a with block")
    return ops


def parse_join_header(text):
    p = Parser(text, qualified=True)

    def kw(word):
        if not p.at_ident(word):
            raise BadDSL(f"expected {word!r} in join statement {text!r}")
        p.next()
    kw("join")
    left = p.expect_ident()
    kw("with")
    right = p.expect_ident()
    if not re.fullmatch(IDENT, left) or not re.fullmatch(IDENT, right):
        raise BadDSL(f"invalid join operands in {text!r}")
    if left == right:
        raise BadDSL(f"cannot join {left!r} with itself")
    kw("on")
    p.expect_op("(")
    on = p.parse_expr()
    p.expect_op(")")
    within = None
    within_text = None
    if p.at_ident("within"):
        p.next()
        t = p.next()
        if t.type != "int":
            raise BadDSL(f"invalid within duration in {text!r}")
        u = p.next()
        if u.type != "ident" or u.value not in WITHIN_UNITS:
            raise BadDSL(f"invalid within duration unit in {text!r}")
        within = t.value * WITHIN_UNITS[u.value]
        within_text = f"{t.value}{u.value}"
    kw("type")
    jt = p.expect_ident()
    if jt not in JOIN_TYPES:
        raise BadDSL(f"invalid join type {jt!r}")
    if not p.at_ident("project"):
        raise BadDSL("join requires a project { ... } block")
    p.next()
    p.expect_eof()
    return left, right, on, within, jt, within_text


def parse_project_block(items):
    text = " ".join(items)
    p = Parser(text, qualified=True)
    out = []
    seen = set()
    while p.peek().type != "eof":
        expr = p.parse_expr()
        if not p.at_ident("as"):
            raise BadDSL("project entries require 'as <name>'")
        p.next()
        name = p.expect_ident()
        if not re.fullmatch(IDENT, name) or name in RESERVED:
            raise BadDSL(f"invalid project column name {name!r}")
        if name in seen:
            raise BadDSL(f"duplicate column {name!r} in project")
        seen.add(name)
        out.append((expr, name))
        if p.at_op(","):
            p.next()
            continue
        p.expect_eof()
    if not out:
        raise BadDSL("empty project block")
    return out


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
            prog.name = m.group(1)
            if i + 1 >= n or pieces[i + 1] != "{":
                raise BadDSL("expected '{' after pipeline header")
            j = i + 2
            body = []
            seen_params = False
            while j < n and pieces[j] != "}":
                head_j = pieces[j]
                if head_j == "sources" and j + 1 < n and pieces[j + 1] == "{":
                    if prog.sources is not None:
                        raise BadDSL("multiple sources blocks")
                    if body or prog.withs or prog.joins:
                        raise BadDSL("sources block must appear before other statements")
                    items, j, closed = take_block(j + 1)
                    if not closed:
                        raise BadDSL("unexpected '{' in sources block")
                    prog.sources = parse_sources_block(items)
                    continue
                wm = re.fullmatch(rf"with\s+({IDENT})", head_j)
                if wm and j + 1 < n and pieces[j + 1] == "{":
                    if prog.sources is None:
                        raise BadDSL("with block requires a sources block")
                    if body or prog.joins:
                        raise BadDSL("with blocks must appear before joins and other statements")
                    alias = wm.group(1)
                    if alias not in {a for _, a in prog.sources}:
                        raise BadDSL(f"unknown source alias {alias!r} in with block")
                    items, j, closed = take_block(j + 1)
                    if not closed:
                        raise BadDSL("unexpected '{' in with block")
                    prog.withs.setdefault(alias, []).extend(parse_with_block(items))
                    continue
                if re.match(r"join\b", head_j):
                    if prog.sources is None:
                        raise BadDSL("join requires a sources block")
                    if body:
                        raise BadDSL("joins must appear before other pipeline statements")
                    hdr = []
                    while j < n and pieces[j] not in ("{", "}"):
                        hdr.append(pieces[j])
                        j += 1
                    if j >= n or pieces[j] != "{":
                        raise BadDSL("join requires a project { ... } block")
                    left, right, on, within, jt, wtext = parse_join_header(" ".join(hdr))
                    items, j, closed = take_block(j)
                    if not closed:
                        raise BadDSL("unexpected '{' in project block")
                    project = parse_project_block(items)
                    alias = None
                    if j < n:
                        am = re.fullmatch(rf"as\s+({IDENT})", pieces[j])
                        if am:
                            alias = am.group(1)
                            j += 1
                    js = JoinSpec(left, right, on, within, jt, project, alias)
                    js.within_text = wtext
                    prog.joins.append(js)
                    continue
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
            if prog.sources is not None and not prog.joins:
                raise BadDSL("multi-source pipelines must combine sources with join")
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
            prog.window_text = f"{n}{unit}"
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


# ---------------------------------------------------------------- ingest config

class _YamlError(Exception):
    pass


def _yaml_scalar(text):
    s = text.strip()
    if s == "" or s in ("~", "null", "Null", "NULL"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if re.fullmatch(r"[+-]?\d+", s):
        return int(s)
    if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?", s):
        return float(s)
    return s


def _yaml_quoted(text, i):
    q = text[i]
    j = i + 1
    out = []
    while j < len(text):
        ch = text[j]
        if q == "'" and ch == "'":
            if j + 1 < len(text) and text[j + 1] == "'":
                out.append("'")
                j += 2
                continue
            return "".join(out), j + 1
        if q == '"' and ch == "\\":
            if j + 1 >= len(text):
                break
            esc = text[j + 1]
            out.append({"n": "\n", "t": "\t", "\\": "\\", '"': '"', "/": "/", "0": "\0",
                        "r": "\r"}.get(esc, "\\" + esc))
            j += 2
            continue
        if q == '"' and ch == '"':
            return "".join(out), j + 1
        out.append(ch)
        j += 1
    raise _YamlError("unterminated string")


def _yaml_flow(text):
    """Parse a flow-style value ([...], {...}, quoted or plain scalar)."""
    pos = [0]

    def ws():
        while pos[0] < len(text) and text[pos[0]] in " \t":
            pos[0] += 1

    def value(stops):
        ws()
        if pos[0] >= len(text):
            return None
        ch = text[pos[0]]
        if ch == "[":
            pos[0] += 1
            out = []
            ws()
            if pos[0] < len(text) and text[pos[0]] == "]":
                pos[0] += 1
                return out
            while True:
                out.append(value(",]"))
                ws()
                if pos[0] >= len(text):
                    raise _YamlError("unterminated sequence")
                c = text[pos[0]]
                pos[0] += 1
                if c == "]":
                    return out
                if c != ",":
                    raise _YamlError("expected ',' in sequence")
                ws()
                if pos[0] < len(text) and text[pos[0]] == "]":
                    pos[0] += 1
                    return out
        if ch == "{":
            pos[0] += 1
            out = {}
            ws()
            if pos[0] < len(text) and text[pos[0]] == "}":
                pos[0] += 1
                return out
            while True:
                k = value(":,}")
                ws()
                if pos[0] >= len(text) or text[pos[0]] != ":":
                    raise _YamlError("expected ':' in mapping")
                pos[0] += 1
                out[k] = value(",}")
                ws()
                if pos[0] >= len(text):
                    raise _YamlError("unterminated mapping")
                c = text[pos[0]]
                pos[0] += 1
                if c == "}":
                    return out
                if c != ",":
                    raise _YamlError("expected ',' in mapping")
                ws()
                if pos[0] < len(text) and text[pos[0]] == "}":
                    pos[0] += 1
                    return out
        if ch in "'\"":
            v, pos[0] = _yaml_quoted(text, pos[0])
            return v
        j = pos[0]
        while j < len(text):
            c = text[j]
            if c in stops and stops != "":
                if c != ":" or j + 1 >= len(text) or text[j + 1] in " \t,}]":
                    break
            j += 1
        v = _yaml_scalar(text[pos[0]:j])
        pos[0] = j
        return v

    v = value("")
    ws()
    if pos[0] != len(text):
        raise _YamlError(f"unexpected trailing content {text[pos[0]:]!r}")
    return v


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


def _yaml_split_key(content):
    """Split 'key: value' at the first mapping colon outside quotes; None if not a mapping."""
    if content[:1] in "'\"":
        try:
            k, j = _yaml_quoted(content, 0)
        except _YamlError:
            return None
        rest = content[j:].lstrip()
        if rest.startswith(":") and (len(rest) == 1 or rest[1] in " \t"):
            return k, rest[1:].strip()
        return None
    if content[:1] in "[{":
        return None
    m = re.match(r"([^:#]*?):(?:[ \t]+|$)(.*)$", content)
    if not m:
        return None
    return _yaml_scalar(m.group(1)), m.group(2).strip()


def parse_yaml(text):
    lines = []
    for raw in text.splitlines():
        if raw.strip() in ("---",):
            continue
        if "\t" in raw[:len(raw) - len(raw.lstrip())]:
            raise _YamlError("tabs are not allowed for indentation")
        line = _yaml_strip_comment(raw).rstrip()
        if line.strip():
            lines.append([len(line) - len(line.lstrip(" ")), line.strip()])
    pos = [0]

    def block(indent):
        if pos[0] >= len(lines):
            return None
        ind, content = lines[pos[0]]
        if content.startswith("- ") or content == "-":
            return seq(ind)
        return mapping(ind)

    def nested(parent_indent, allow_same_seq=False):
        if pos[0] < len(lines):
            ind, content = lines[pos[0]]
            if ind > parent_indent or (allow_same_seq and ind == parent_indent
                                       and (content.startswith("- ") or content == "-")):
                return block(ind)
        return None

    def seq(indent):
        out = []
        while pos[0] < len(lines):
            ind, content = lines[pos[0]]
            if ind != indent or not (content.startswith("- ") or content == "-"):
                if ind > indent:
                    raise _YamlError("bad indentation")
                break
            rest = content[1:].strip()
            if rest == "":
                pos[0] += 1
                out.append(nested(indent))
                continue
            kv = _yaml_split_key(rest)
            if kv is not None:
                # inline mapping item: re-interpret this line at the column of `rest`
                lines[pos[0]] = [indent + (len(content) - len(content[1:].lstrip())), rest]
                out.append(mapping(lines[pos[0]][0]))
            else:
                pos[0] += 1
                out.append(_yaml_flow(rest))
        return out

    def mapping(indent):
        out = {}
        while pos[0] < len(lines):
            ind, content = lines[pos[0]]
            if ind < indent:
                break
            if ind > indent:
                raise _YamlError("bad indentation")
            if content.startswith("- "):
                break
            kv = _yaml_split_key(content)
            if kv is None:
                raise _YamlError(f"expected 'key: value', got {content!r}")
            k, v = kv
            pos[0] += 1
            if k in out:
                raise _YamlError(f"duplicate key {k!r}")
            if v == "":
                out[k] = nested(indent, allow_same_seq=True)
            else:
                out[k] = _yaml_flow(v)
        return out

    if not lines:
        return None
    if len(lines) == 1 and lines[0][1][:1] in "[{\"'":
        return _yaml_flow(lines[0][1])
    result = block(lines[0][0])
    if pos[0] != len(lines):
        raise _YamlError("unexpected content")
    return result


def load_config_text(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise BadIO(f"cannot read ingest config {path}: {e}")
    low = path.lower()
    if low.endswith(".json"):
        try:
            return json.loads(text)
        except ValueError as e:
            raise ConfigErr(f"malformed ingest config {path}: {e}")
    try:
        return json.loads(text)
    except ValueError:
        pass
    try:
        import yaml  # optional
    except ImportError:
        yaml = None
    if yaml is not None:
        try:
            return yaml.safe_load(text)
        except Exception as e:  # yaml.YAMLError and friends
            raise ConfigErr(f"malformed ingest config {path}: {e}")
    try:
        return parse_yaml(text)
    except _YamlError as e:
        raise ConfigErr(f"malformed ingest config {path}: {e}")


class SourceCfg:
    pass


def parse_tz(name, err):
    if not isinstance(name, str) or not name:
        raise err(f"invalid timezone {name!r}")
    try:
        if name.upper() == "UTC":
            return timezone.utc
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, TypeError, OSError):
        raise err(f"unknown timezone {name!r}")


def _str_list(v, what):
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ConfigErr(f"{what} must be a list of strings")
    return list(v)


def _str_map(v, what):
    if not isinstance(v, dict) or not all(isinstance(k, str) and isinstance(x, str)
                                          for k, x in v.items()):
        raise ConfigErr(f"{what} must be a mapping of strings")
    return dict(v)


def parse_config(data, schemas):
    if not isinstance(data, dict) or "sources" not in data:
        raise ConfigErr("ingest config must be a mapping with a 'sources' list")
    raw = data["sources"]
    if not isinstance(raw, list) or not raw:
        raise ConfigErr("'sources' must be a non-empty list")
    out = []
    names = set()
    for i, s in enumerate(raw):
        if not isinstance(s, dict):
            raise ConfigErr(f"source #{i + 1} must be a mapping")
        c = SourceCfg()
        c.name = s.get("name")
        if not isinstance(c.name, str) or not re.fullmatch(IDENT, c.name):
            raise ConfigErr(f"source #{i + 1} has an invalid name {c.name!r}")
        if c.name in names:
            raise ConfigErr(f"duplicate source name {c.name!r}")
        names.add(c.name)
        what = f"source {c.name!r}"
        if "inputs" not in s:
            raise ConfigErr(f"{what} has no inputs")
        c.inputs = _str_list(s["inputs"], f"{what} inputs")
        if not c.inputs:
            raise ConfigErr(f"{what} has no inputs")
        c.recursive = s.get("recursive", False)
        if not isinstance(c.recursive, bool):
            raise ConfigErr(f"{what} recursive must be a boolean")
        fmt = s.get("format", "auto")
        if not isinstance(fmt, str) or fmt.lower() not in ("auto", "csv", "tsv", "parquet"):
            raise ConfigErr(f"{what} has invalid format {fmt!r}")
        c.format = fmt.lower()
        c.schema = s.get("schema")
        if not isinstance(c.schema, str):
            raise ConfigErr(f"{what} must declare a schema")
        if c.schema not in schemas:
            raise ConfigErr(f"{what} references unknown schema {c.schema!r}")
        prec = s.get("precedence", 0)
        if isinstance(prec, bool) or not isinstance(prec, (int, float)):
            raise ConfigErr(f"{what} precedence must be a number")
        c.precedence = prec
        c.tz = parse_tz(s["tz"], ConfigErr) if s.get("tz") is not None else None
        c.nulls = set(_str_list(s["nulls"], f"{what} nulls")) if s.get("nulls") is not None else None
        tf = s.get("timestamp_format", s.get("timestamp-format"))
        if tf is not None and not isinstance(tf, str):
            raise ConfigErr(f"{what} timestamp_format must be a string")
        c.timestamp_format = tf
        mapping = s.get("mapping") or {}
        if not isinstance(mapping, dict):
            raise ConfigErr(f"{what} mapping must be a mapping")
        unknown = set(mapping) - {"rename", "cast", "defaults", "drop"}
        if unknown:
            raise ConfigErr(f"{what} has unknown mapping directive(s): {', '.join(sorted(map(str, unknown)))}")
        c.drop = _str_list(mapping.get("drop") or [], f"{what} mapping.drop")
        c.rename = _str_map(mapping.get("rename") or {}, f"{what} mapping.rename")
        if len(set(c.rename.values())) != len(c.rename):
            raise ConfigErr(f"{what} mapping.rename has duplicate targets")
        c.cast = _str_map(mapping.get("cast") or {}, f"{what} mapping.cast")
        for col, t in c.cast.items():
            if t not in TYPES:
                raise ConfigErr(f"{what} casts {col!r} to unknown type {t!r}")
        c.defaults = mapping.get("defaults") or {}
        if not isinstance(c.defaults, dict) or not all(isinstance(k, str) for k in c.defaults):
            raise ConfigErr(f"{what} mapping.defaults must be a mapping")
        for k, v in c.defaults.items():
            if isinstance(v, (list, dict)):
                raise ConfigErr(f"{what} default for {k!r} must be a scalar")
        c.required = _str_list(s.get("required") or [], f"{what} required")
        out.append(c)
    return out


def expand_inputs(inputs, recursive):
    """Return {realpath: abspath} for every file matched by the input specs."""
    found = {}

    def add(p):
        found.setdefault(os.path.realpath(p), os.path.abspath(p))

    def add_dir(d):
        try:
            if recursive:
                for root, dirs, names in os.walk(d):
                    dirs[:] = sorted(x for x in dirs if not x.startswith("."))
                    for nme in names:
                        if not nme.startswith("."):
                            add(os.path.join(root, nme))
            else:
                for nme in os.listdir(d):
                    p = os.path.join(d, nme)
                    if not nme.startswith(".") and os.path.isfile(p):
                        add(p)
        except OSError as e:
            raise BadIO(f"cannot list directory {d}: {e}")

    for spec in inputs:
        spec = os.path.expanduser(spec)
        if os.path.isdir(spec):
            add_dir(spec)
        elif os.path.isfile(spec):
            add(spec)
        elif GLOB_CHARS & set(spec):
            for m in glob.glob(spec, recursive=recursive):
                if os.path.isdir(m):
                    add_dir(m)
                elif os.path.isfile(m):
                    add(m)
        else:
            raise BadIO(f"input not found: {spec}")
    return found


def assign_files(cfgs):
    owner = {}  # realpath -> (precedence, cfg, abspath, tie)
    for c in cfgs:
        for real, absp in expand_inputs(c.inputs, c.recursive).items():
            cur = owner.get(real)
            if cur is None or c.precedence < cur[0]:
                owner[real] = [c.precedence, c, absp, None]
            elif c.precedence == cur[0]:
                cur[3] = c
    files = {c.name: [] for c in cfgs}
    for real, (prec, c, absp, tie) in owner.items():
        if tie is not None:
            raise ConfigErr(f"file {absp} matches sources {c.name!r} and {tie.name!r} "
                            f"with equal precedence {prec}")
        files[c.name].append(absp)
    for c in cfgs:
        files[c.name].sort()
    return files


# ---- per-source ingestion

def _raw_rows(src, nulls):
    """Yield (where, {column: value|None}) with raw (string or typed) values."""
    if src.fmt == "parquet":
        import pyarrow as pa
        table = src.table
        cols = {}
        for h in src.header:
            col = table.column(h)
            at = col.type
            if pa.types.is_dictionary(at):
                col = pa.chunked_array([ch.dictionary_decode() for ch in col.chunks], at.value_type)
                at = col.type
            if pa.types.is_timestamp(at):
                cols[h] = ("ts", col)
            else:
                vals = col.to_pylist()
                vals = [None if isinstance(v, float) and not math.isfinite(v) else v for v in vals]
                cols[h] = ("v", vals)
        n = table.num_rows
        return cols, n
    return None, None


def coerce_value(v, t, h, parse_ts):
    if v is None:
        return None
    if isinstance(v, str):
        return parse_cell(v, t, h, parse_ts)
    if isinstance(v, bool):
        if t == BOOL:
            return v
        if t == STR:
            return "true" if v else "false"
    elif isinstance(v, int):
        if t == INT:
            return v
        if t == FLOAT:
            return float(v)
        if t == STR:
            return str(v)
    elif isinstance(v, float):
        if t == FLOAT:
            return v
        if t == STR:
            return do_cast(v, STR)
    elif isinstance(v, datetime):
        if t == TS:
            return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
        if t == STR:
            return iso_z(v)
    raise BadValue(PARSE_TYPE_MISMATCH, f"value {v!r} in column {h!r} is not a {t}")


def cast_value(v, t, h, parse_ts):
    if v is None:
        return None
    if isinstance(v, str):
        return parse_cell(v, t, h, parse_ts)
    try:
        return do_cast(v, t)
    except RuntimeErr:
        raise BadValue(PARSE_TYPE_MISMATCH, f"cannot cast {v!r} in column {h!r} to {t}")


def ingest_source(cfg, srcs, schema, required, cli, quality):
    """Read files of one source, apply mapping, validate against its schema."""
    nulls = cfg.nulls if cfg.nulls is not None else cli["nulls"]
    tz = cfg.tz if cfg.tz is not None else cli["tz"]
    fmt = cfg.timestamp_format if cfg.timestamp_format is not None else cli["timestamp_format"]
    parse_ts = make_ts_parser(fmt, tz)
    drop = set(cfg.drop)
    rows = []
    for src in srcs:
        # column presence after mapping
        cols_after = [cfg.rename.get(h, h) for h in src.header if h not in drop]
        present = set(cols_after) | set(cfg.defaults)
        missing = [h for h in schema if h not in present]
        if missing and quality.strict:
            raise TypeErr(f"{src.path}: missing columns: {', '.join(missing)}")

        def records():
            if src.fmt == "parquet":
                pcols, n = _raw_rows(src, nulls)
                conv = {}
                for h, (kind, data) in pcols.items():
                    if kind == "ts":
                        conv[h] = parquet_column(data, TS, tz)[0]
                    else:
                        conv[h] = data
                for i in range(n):
                    yield (src.path, i + 1), {h: conv[h][i] for h in src.header}, None
                return
            width = len(src.header)
            for line, rec in src.records:
                where = (src.path, line)
                if len(rec) != width:
                    yield where, None, rec
                    continue
                yield where, {h: (None if is_null(v, nulls) else v)
                              for h, v in zip(src.header, rec)}, None

        for where, raw, bad_rec in records():
            if raw is None:
                quality.reject(where, PARSE_TYPE_MISMATCH,
                               f"row has {len(bad_rec)} fields, header has {len(src.header)}",
                               {"format": src.fmt, "source": cfg.name,
                                "expected_fields": len(src.header),
                                "actual_fields": len(bad_rec)})
                continue
            rec = {}
            for h, v in raw.items():
                if h in drop:
                    continue
                rec[cfg.rename.get(h, h)] = v
            h = None
            try:
                for h, t in cfg.cast.items():
                    if h in rec:
                        rec[h] = cast_value(rec[h], t, h, parse_ts)
                for h, v in cfg.defaults.items():
                    if rec.get(h) is None:
                        rec[h] = v
                row = {}
                for h, t in schema.items():
                    row[h] = coerce_value(rec.get(h), t, h, parse_ts)
            except BadValue as e:
                quality.reject(where, e.cls, e.message,
                               {"format": src.fmt, "source": cfg.name, "column": h,
                                "value": None if rec.get(h) is None else str(rec.get(h))})
                continue
            nulls_req = [h for h in required if row.get(h) is None]
            if nulls_req:
                quality.reject(where, MISSING_REQUIRED_FIELD,
                               f"required field(s) null: {', '.join(nulls_req)}",
                               {"source": cfg.name, "columns": nulls_req})
                continue
            row[SRC] = where
            rows.append(row)
    return rows


# ---- join planning & execution

def qualify(expr, resolve):
    """Return a copy of expr with column names rewritten by resolve(name)."""
    if isinstance(expr, Col):
        return Col(resolve(expr.name))
    if isinstance(expr, Unary):
        return Unary(expr.op, qualify(expr.operand, resolve))
    if isinstance(expr, Binary):
        return Binary(expr.op, qualify(expr.left, resolve), qualify(expr.right, resolve))
    if isinstance(expr, Cast):
        return Cast(qualify(expr.expr, resolve), expr.type)
    if isinstance(expr, Call):
        if expr.name == "param":
            return expr
        return Call(expr.name, [qualify(a, resolve) for a in expr.args])
    return expr


def plan_with_ops(alias, schema, ops):
    schema = dict(schema)
    for op in ops:
        if op[0] == "calc":
            _, name, expr, ctype = op
            if name in schema:
                raise BadDSL(f"calc name {name!r} collides with an existing field of {alias}")
            t = type_of(expr, schema)
            if not compatible(ctype, t):
                raise TypeErr(f"calc {name!r} declared {ctype} but is {t}")
            schema[name] = ctype
        else:
            if type_of(op[1], schema) != BOOL:
                raise TypeErr("filter expression must be boolean")
    return schema


def exec_with_ops(rows, ops, quality):
    for op in ops:
        if op[0] == "calc":
            rows = materialize(rows, op[1], op[2], op[3], quality)
        else:
            rows = apply_filter(rows, op[1], quality)
    return rows


def plan_join(j, lname, lschema, rname, rschema):
    combined = {}
    for c, t in lschema.items():
        combined[f"{lname}.{c}"] = t
    for c, t in rschema.items():
        combined[f"{rname}.{c}"] = t

    def resolve(name):
        if "." in name:
            a, c = name.split(".", 1)
            if a not in (lname, rname):
                raise BadDSL(f"unknown relation alias {a!r} in {name!r}")
            sch = lschema if a == lname else rschema
            if c not in sch:
                raise TypeErr(f"unknown column {name!r}")
            return name
        inl, inr = name in lschema, name in rschema
        if inl and inr:
            raise BadDSL(f"ambiguous column {name!r}: qualify it as {lname}.{name} or {rname}.{name}")
        if inl:
            return f"{lname}.{name}"
        if inr:
            return f"{rname}.{name}"
        raise TypeErr(f"unknown column {name!r}")

    on = qualify(j.on, resolve)
    if type_of(on, combined) != BOOL:
        raise TypeErr("join 'on' predicate must be boolean")
    if j.within is not None:
        if lschema.get("timestamp") != TS or rschema.get("timestamp") != TS:
            raise BadDSL("within requires a timestamp column on both join sides")
    project = []
    out_schema = {}
    for expr, name in j.project:
        q = qualify(expr, resolve)
        out_schema[name] = type_of(q, combined)
        project.append((q, name))
    if "timestamp" not in out_schema:
        lt, rt = "timestamp" in lschema, "timestamp" in rschema
        if lt and rt:
            raise TypeErr("ambiguous timestamp: both join sides have a timestamp; "
                          "project one as timestamp")
        if not lt and not rt:
            raise TypeErr("missing timestamp after project")
        side = lname if lt else rname
        project.append((Col(f"{side}.timestamp"), "timestamp"))
        out_schema["timestamp"] = (lschema if lt else rschema)["timestamp"]
    if out_schema["timestamp"] != TS:
        raise TypeErr("projected timestamp must be of type timestamp")
    return on, project, out_schema


def exec_join(j, on, project, lname, lschema, lrows, rname, rschema, rrows, quality):
    lnull = {f"{lname}.{c}": None for c in lschema}
    rnull = {f"{rname}.{c}": None for c in rschema}
    lq = [({f"{lname}.{c}": r[c] for c in lschema}, r) for r in lrows]
    rq = [({f"{rname}.{c}": r[c] for c in rschema}, r) for r in rrows]
    within = j.within
    pairs = []
    rmatched = [False] * len(rq)
    for lv, lr in lq:
        matched = False
        for ri, (rv, rr) in enumerate(rq):
            if within is not None:
                a, b = lr.get("timestamp"), rr.get("timestamp")
                if a is None or b is None or abs((a - b).total_seconds()) > within:
                    continue
            row = dict(lv)
            row.update(rv)
            try:
                ok = evaluate(on, row)
            except ROW_ERRORS as e:
                row[SRC] = lr[SRC]
                row_error(quality, row, e, "join on")
                continue
            if ok is True:
                matched = True
                rmatched[ri] = True
                row[SRC] = lr[SRC]
                pairs.append(row)
        if not matched and j.type in ("left", "full"):
            row = dict(lv)
            row.update(rnull)
            row[SRC] = lr[SRC]
            pairs.append(row)
    if j.type in ("right", "full"):
        for ri, (rv, rr) in enumerate(rq):
            if not rmatched[ri]:
                row = dict(lnull)
                row.update(rv)
                row[SRC] = rr[SRC]
                pairs.append(row)
    out = []
    for row in pairs:
        new = {}
        try:
            for expr, name in project:
                new[name] = check_finite(evaluate(expr, row))
        except ROW_ERRORS as e:
            row_error(quality, row, e, "project")
            continue
        new[SRC] = row[SRC]
        out.append(new)
    return out


def source_types(prog, schema_name):
    resolved = resolve_schema(prog.schemas, schema_name)
    typecheck_schema(resolved)
    base = {f: t for f, (t, e) in resolved.items() if e is None}
    calcs = [(f, e, t) for f, (t, e) in resolved.items() if e is not None]
    full = dict(base)
    for f, e, t in calcs:
        full[f] = t
    return base, calcs, full


def build_ingest(prog, cfg_path, cli, quality, info=None):
    """Returns (schema, get_rows) of the working relation for run()."""
    data = load_config_text(cfg_path)
    cfgs = parse_config(data, prog.schemas)
    by_name = {c.name: c for c in cfgs}
    bindings = prog.sources
    if bindings is None:
        if len(cfgs) != 1:
            raise BadDSL("pipelines over multiple configured sources need sources { ... } and join")
        bindings = [(cfgs[0].name, None)]
    for sname, alias in bindings:
        if sname not in by_name:
            raise ConfigErr(f"unknown source {sname!r} (not declared in ingest config)")
    files = assign_files(cfgs)

    # schemas per bound source
    rels = {}  # alias -> dict(schema=..., load=callable)
    for sname, alias in bindings:
        c = by_name[sname]
        base, calcs, full = source_types(prog, c.schema)
        for r in c.required:
            if r not in base:
                raise ConfigErr(f"source {sname!r} requires unknown field {r!r}")
        srcs = []
        for path in files[sname]:
            det = detect_format(path, c.format)
            if det is None:
                raise BadIO(f"cannot determine format of {path} (set format in ingest config)")
            srcs.append(read_source(path, det[0], det[1]))
        rels[alias] = {"cfg": c, "base": base, "calcs": calcs, "schema": full, "srcs": srcs}
        if info is not None:
            info.add_sources(sname, srcs)

    def load(rel):
        rows = ingest_source(rel["cfg"], rel["srcs"], rel["base"], rel["cfg"].required,
                             cli, quality)
        if info is not None:
            info.observe(rel["cfg"].name, rows)
        for f, e, t in rel["calcs"]:
            rows = materialize(rows, f, e, t, quality)
        return rows

    if prog.sources is None:
        rel = rels[None]
        return rel["schema"], lambda: load(rel)

    # static planning
    for alias, ops in prog.withs.items():
        rels[alias]["schema"] = plan_with_ops(alias, rels[alias]["schema"], ops)
    schemas = {a: rels[a]["schema"] for a in rels}
    steps = []
    for k, j in enumerate(prog.joins):
        for side in (j.left, j.right):
            if side not in schemas:
                raise BadDSL(f"unknown relation {side!r} in join")
        on, project, out_schema = plan_join(j, j.left, schemas[j.left], j.right, schemas[j.right])
        key = f"\x00join{k}"
        steps.append((j, on, project, key))
        schemas[key] = out_schema
        schemas["_"] = out_schema
        if j.alias is not None:
            if j.alias in schemas:
                raise BadDSL(f"join alias {j.alias!r} is already in use")
            schemas[j.alias] = out_schema
    final_key = steps[-1][3]

    def get_rows():
        rows = {}
        for alias, rel in rels.items():
            rows[alias] = exec_with_ops(load(rel), prog.withs.get(alias, []), quality)
        names = {a: a for a in rels}
        for j, on, project, key in steps:
            lk, rk = names[j.left], names[j.right]
            res = exec_join(j, on, project, j.left, schemas[lk], rows[lk],
                            j.right, schemas[rk], rows[rk], quality)
            rows[key] = res
            names["_"] = key
            if j.alias is not None:
                names[j.alias] = key
        return rows[final_key]

    return schemas[final_key], get_rows


# ---------------------------------------------------------------- versioning

RUNTIME_VERSION = "1.5.0"
SUPPORTED_MAJOR = 1
SUPPORTED_MINOR = 5


class ArtifactErr(MTLError):
    kind = "artifact_error"
    code = 6


VERSION_RE = re.compile(r"mtl_version\s+(\d+)\.(\d+)")


def split_version_header(text):
    """Return ((major, minor), text_without_header). Header must be first non-comment line."""
    lines = text.splitlines(keepends=True)
    for idx, line in enumerate(lines):
        stripped = strip_comment(line).strip()
        if not stripped:
            continue
        if not re.match(r"mtl_version\b", stripped):
            raise BadDSL("missing 'mtl_version <MAJOR>.<MINOR>' header (must be the first statement)")
        m = VERSION_RE.fullmatch(stripped)
        if not m:
            raise BadDSL(f"invalid version header {stripped!r} (expected 'mtl_version <MAJOR>.<MINOR>')")
        ver = (int(m.group(1)), int(m.group(2)))
        rest = "".join(lines[:idx]) + "\n" + "".join(lines[idx + 1:])
        return ver, rest
    raise BadDSL("missing 'mtl_version <MAJOR>.<MINOR>' header")


def walk_expr(expr):
    stack = [expr]
    while stack:
        e = stack.pop()
        if e is None:
            continue
        yield e
        if isinstance(e, Unary):
            stack.append(e.operand)
        elif isinstance(e, Binary):
            stack.extend([e.left, e.right])
        elif isinstance(e, Call):
            stack.extend(e.args)
        elif isinstance(e, Cast):
            stack.append(e.expr)


def program_exprs(prog):
    for op in prog.ops:
        yield op.expr
    for _, e, _ in prog.pre_calcs + prog.post_calcs:
        yield e
    for _, fields in prog.schemas.values():
        for _, _, e in fields:
            if e is not None:
                yield e
    for ops in prog.withs.values():
        for op in ops:
            yield op[2] if op[0] == "calc" else op[1]
    for j in prog.joins:
        yield j.on
        for e, _ in j.project:
            yield e


def gate_features(prog, version):
    major, minor = version
    if major > SUPPORTED_MAJOR:
        raise ArtifactErr(f"unsupported DSL major version {major}.{minor} "
                          f"(this runtime supports {SUPPORTED_MAJOR}.x)")
    if major < 1:
        raise ArtifactErr(f"unsupported DSL version {major}.{minor}")

    def need(min_minor, what):
        if minor < min_minor:
            raise BadDSL(f"{what} requires mtl_version 1.{min_minor} (declared {major}.{minor})")
    if prog.schemas or prog.using is not None:
        need(2, "schema/pipeline blocks")
    if prog.params:
        need(2, "params")
    if prog.pre_calcs or prog.post_calcs:
        need(2, "calc statements")
    calls = set()
    for e in program_exprs(prog):
        for sub in walk_expr(e):
            if isinstance(sub, Call):
                calls.add(sub.name)
    for fn in ("lag", "lead", "param"):
        if fn in calls:
            need(2, f"{fn}()")
    if "coalesce" in calls:
        need(3, "coalesce()")
    for fn, col, _ in prog.aggs or []:
        if fn == "count" and col != "*":
            need(3, "count(column)")
    if prog.sources is not None or prog.withs or prog.joins:
        need(4, "sources/with/join")


# ---------------------------------------------------------------- fingerprints

_M64 = (1 << 64) - 1
_P1 = 0x9E3779B185EBCA87
_P2 = 0xC2B2AE3D27D4EB4F
_P3 = 0x165667B19E3779F9
_P4 = 0x85EBCA77C2B2AE63
_P5 = 0x27D4EB2F165667C5


def _rotl(x, r):
    return ((x << r) | (x >> (64 - r))) & _M64


def _xround(acc, lane):
    acc = (acc + lane * _P2) & _M64
    return (_rotl(acc, 31) * _P1) & _M64


def _xmerge(acc, val):
    acc ^= _xround(0, val)
    return (acc * _P1 + _P4) & _M64


def xxh64(data, seed=0):
    """Pure-python XXH64 (used when the xxhash package is unavailable)."""
    try:
        import xxhash  # type: ignore
        return xxhash.xxh64_intdigest(data, seed)
    except ImportError:
        pass
    import struct
    n = len(data)
    i = 0
    if n >= 32:
        v1 = (seed + _P1 + _P2) & _M64
        v2 = (seed + _P2) & _M64
        v3 = seed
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
            h = _xmerge(h, v)
    else:
        h = (seed + _P5) & _M64
    h = (h + n) & _M64
    while i + 8 <= n:
        (k,) = struct.unpack_from("<Q", data, i)
        h ^= _xround(0, k)
        h = (_rotl(h, 27) * _P1 + _P4) & _M64
        i += 8
    if i + 4 <= n:
        (k,) = struct.unpack_from("<I", data, i)
        h ^= (k * _P1) & _M64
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
        st = os.stat(path)
        if scheme == "mtime_size":
            return {"scheme": "mtime_size", "mtime_epoch_ms": int(st.st_mtime * 1000),
                    "size_bytes": st.st_size}
        with open(path, "rb") as f:
            data = f.read()
        if data[:2] == b"\x1f\x8b":
            try:
                data = gzip.decompress(data)
            except (OSError, EOFError, zlib.error) as e:
                raise BadIO(f"cannot decompress {path}: {e}")
        return {"scheme": "xxhash64", "xxhash64": f"{xxh64(data):016x}",
                "size_bytes": len(data)}
    except OSError as e:
        raise BadIO(f"cannot fingerprint {path}: {e}")


# ---------------------------------------------------------------- run info, state & metadata

def utc_now():
    return datetime.now(timezone.utc)


def iso_ms(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def sha256_hex(data):
    import hashlib
    return hashlib.sha256(data).hexdigest()


class RunInfo:
    """Collects per-file provenance while a pipeline runs."""

    def __init__(self):
        self.files = {}       # path -> {"source", "fmt", "rows_read"}
        self.watermarks = {}  # source -> datetime|None

    def add_sources(self, source_name, srcs):
        for s in srcs:
            n = s.table.num_rows if s.fmt == "parquet" else len(s.records)
            self.files.setdefault(s.path, {"source": source_name, "fmt": s.fmt, "rows_read": n})
        self.watermarks.setdefault(source_name, None)

    def observe(self, source_name, rows):
        cur = self.watermarks.get(source_name)
        for r in rows:
            v = r.get("timestamp")
            if isinstance(v, datetime) and (cur is None or v > cur):
                cur = v
        self.watermarks[source_name] = cur


def atomic_write(path, text, err=BadIO):
    d = os.path.dirname(os.path.abspath(path)) or "."
    import tempfile
    try:
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".part", dir=d)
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
        raise err(f"cannot write {path}: {e}")


def state_path(state_dir, name):
    return os.path.join(state_dir, f"{name}.state.json")


def load_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
    except FileNotFoundError:
        raise ArtifactErr(f"state file {path} not found (cannot resume)")
    except (OSError, UnicodeDecodeError, ValueError) as e:
        raise ArtifactErr(f"malformed state file {path}: {e}")
    ok = (isinstance(st, dict) and isinstance(st.get("pipeline"), str)
          and isinstance(st.get("dsl_sha256"), str) and "ingest_config_sha256" in st
          and isinstance(st.get("last_run"), dict)
          and isinstance(st["last_run"].get("files"), list)
          and all(isinstance(f, dict) and isinstance(f.get("path"), str)
                  for f in st["last_run"]["files"]))
    if not ok:
        raise ArtifactErr(f"malformed state file {path}: missing required fields")
    return st


def render_expr(e):
    if isinstance(e, Col):
        return e.name
    if isinstance(e, Lit):
        if e.type == STR:
            return json.dumps(e.value)
        if e.type == BOOL:
            return "true" if e.value else "false"
        return repr(e.value)
    if isinstance(e, Unary):
        return f"{e.op}{render_expr(e.operand)}"
    if isinstance(e, Binary):
        if e.op in ("&", "|"):
            return f"({render_expr(e.left)} {e.op} {render_expr(e.right)})"
        return f"{render_expr(e.left)}{e.op}{render_expr(e.right)}"
    if isinstance(e, Call):
        return f"{e.name}({', '.join(render_expr(a) for a in e.args)})"
    if isinstance(e, Cast):
        return f"cast({render_expr(e.expr)} as {e.type})"
    return "?"


def on_keys(e):
    if isinstance(e, Binary) and e.op == "&":
        return on_keys(e.left) + on_keys(e.right)
    return [render_expr(e)]


BAD_CLASSES_ORDER = [PARSE_TYPE_MISMATCH, TIMESTAMP_PARSE_ERROR, RUNTIME_ERROR, TYPE_ERROR,
                     MISSING_REQUIRED_FIELD, PARQUET_TYPE_MISMATCH]


def build_file_entries(info, scheme):
    entries = []
    for path in sorted(info.files):
        f = info.files[path]
        entries.append({"source": f["source"], "path": path,
                        "fingerprint": fingerprint(path, scheme), "status": "done"})
    return entries


def build_meta(ctx, prog, info, quality, result, entries):
    bad_by_file = {}
    counts = {c: 0 for c in BAD_CLASSES_ORDER}
    for r in quality.bad:
        bad_by_file[r["file"]] = bad_by_file.get(r["file"], 0) + 1
        counts[r["error"]] = counts.get(r["error"], 0) + 1
    by_source = {}
    for e in entries:
        f = info.files[e["path"]]
        bad = bad_by_file.get(e["path"], 0)
        by_source.setdefault(e["source"], []).append({
            "path": e["path"], "fingerprint": e["fingerprint"], "format": f["fmt"],
            "rows_read": f["rows_read"], "rows_valid": max(f["rows_read"] - bad, 0),
            "rows_bad": bad})
    sources = [{"name": n, "files": sorted(fs, key=lambda x: x["path"])}
               for n, fs in sorted(by_source.items())]
    params = {k: to_json_value(PARAMS[k][1]) for k in sorted(PARAMS)}
    joins = [{"left": j.left, "right": j.right, "type": j.type,
              "temporal_within": getattr(j, "within_text", None), "on_keys": on_keys(j.on)}
             for j in prog.joins]
    window = None
    if prog.window is not None:
        window = {"duration": prog.window_text, "aligned_to_epoch": True}
    is_list = isinstance(result, list)
    completed = utc_now()
    started = ctx["started"]
    return {
        "run": {
            "run_id": ctx["run_id"],
            "started_at": iso_ms(started),
            "completed_at": iso_ms(completed),
            "duration_ms": max(int((completed - started).total_seconds() * 1000), 0),
            "resume": ctx["resume"],
        },
        "versions": {
            "mtl_runtime": RUNTIME_VERSION,
            "dsl_version": ctx["dsl_version"],
            "dsl_sha256": ctx["dsl_sha256"],
            "ingest_config_sha256": ctx["cfg_sha256"],
        },
        "inputs": {
            "sources": sources,
            "params": params,
            "tz": ctx["tz"],
            "timestamp_format": ctx["timestamp_format"],
            "null_markers": sorted(ctx["nulls"]),
        },
        "pipeline": {
            "name": prog.name,
            "schema": prog.using,
            "group_by": list(prog.group_by or []),
            "window": window,
            "aggregates": sorted(a for _, _, a in prog.aggs),
            "post_agg_calcs": sorted(n for n, _, _ in prog.post_calcs),
            "joins": joins,
        },
        "udfs": [],
        "quality": {
            "strict": bool(quality.strict),
            "bad_record_counts": counts,
        },
        "output": {
            "shape": "array" if is_list else "object",
            "row_count": len(result) if is_list else 1,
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


def build_state(ctx, prog, info, entries, prev):
    created = prev.get("created_at") if prev else None
    if not isinstance(created, str):
        created = iso_ms(ctx["started"])
    wm = {s: {"max_timestamp_utc": iso_z(v) if v is not None else None}
          for s, v in sorted(info.watermarks.items())}
    return {
        "pipeline": prog.name,
        "dsl_version": ctx["dsl_version"],
        "dsl_sha256": ctx["dsl_sha256"],
        "ingest_config_sha256": ctx["cfg_sha256"],
        "created_at": created,
        "last_run": {
            "run_id": ctx["run_id"],
            "completed_at": iso_ms(utc_now()),
            "files": entries,
            "watermarks": wm,
        },
    }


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
    ap.add_argument("--ingest-config", default=None)
    ap.add_argument("--meta-out", default=None)
    ap.add_argument("--state-dir", default=None)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--fingerprint", default="mtime_size", choices=["mtime_size", "xxhash64"])
    ap.add_argument("--checkpoint-granularity", default="file",
                    choices=["file", "rowgroup", "line"])
    ap.add_argument("--udf", action="append", default=[])
    args = ap.parse_args(argv)
    started = utc_now()
    if args.resume and not args.state_dir:
        raise ArtifactErr("--resume requires --state-dir")
    if not args.input and args.ingest_config is None:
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
            with open(args.dsl, "rb") as f:
                dsl_bytes = f.read()
            dsl_text = dsl_bytes.decode("utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise BadIO(f"cannot read DSL {args.dsl}: {e}")
    if args.dsl == "-":
        dsl_bytes = dsl_text.encode("utf-8")
    cfg_sha = None
    if args.ingest_config is not None:
        try:
            with open(args.ingest_config, "rb") as f:
                cfg_sha = sha256_hex(f.read())
        except OSError as e:
            raise ConfigErr(f"cannot read ingest config {args.ingest_config}: {e}")

    try:
        if args.tz.upper() == "UTC":
            tz = timezone.utc
        else:
            tz = ZoneInfo(args.tz)
    except (ZoneInfoNotFoundError, ValueError, TypeError, OSError):
        raise BadIO(f"unknown timezone {args.tz!r}")

    version, body_text = split_version_header(dsl_text)
    if version[0] > SUPPORTED_MAJOR or version[0] < 1:
        gate_features(Program(), version)
    prog = parse_program(body_text)
    gate_features(prog, version)
    if prog.name is None:
        prog.name = "default"
    import uuid
    ctx = {"started": started, "run_id": str(uuid.uuid4()), "resume": bool(args.resume),
           "dsl_version": f"{version[0]}.{version[1]}", "dsl_sha256": sha256_hex(dsl_bytes),
           "cfg_sha256": cfg_sha, "tz": args.tz, "timestamp_format": args.timestamp_format,
           "nulls": nulls}
    prev_state = None
    st_path = None
    if args.state_dir:
        st_path = state_path(args.state_dir, prog.name)
        if os.path.exists(args.state_dir) and not os.path.isdir(args.state_dir):
            raise ArtifactErr(f"state dir {args.state_dir} is not a directory")
        if args.resume:
            prev_state = load_state(st_path)
            if prev_state["pipeline"] != prog.name:
                raise ArtifactErr(f"state file {st_path} belongs to pipeline "
                                  f"{prev_state['pipeline']!r}")
            if (prev_state["dsl_sha256"] != ctx["dsl_sha256"]
                    or prev_state["ingest_config_sha256"] != cfg_sha):
                raise ArtifactErr("breaking change: DSL or ingest config differs from the "
                                  "resumed state (start a fresh run without --resume)")
    if (args.state_dir or args.meta_out) and version[1] < SUPPORTED_MINOR:
        sys.stderr.write(f"WARNING:version:DSL declares mtl_version {ctx['dsl_version']}; "
                         f"resume/metadata semantics follow mtl_version 1.{SUPPORTED_MINOR}\n")
    info = RunInfo()
    resolve_params(prog.params, cli_params, tz)
    if args.ingest_config is not None or prog.sources is not None:
        if args.ingest_config is None:
            raise ConfigErr("pipelines with sources { ... } require --ingest-config")
        for sname in prog.schemas:
            resolve_schema(prog.schemas, sname)
        resolved = resolve_schema(prog.schemas, prog.using)
        typecheck_schema(resolved)
        quality = Quality(args.strict)
        cli = {"nulls": nulls, "tz": tz, "timestamp_format": args.timestamp_format}
        schema, get_rows = build_ingest(prog, args.ingest_config, cli, quality, info)
        result = run(prog, schema, get_rows, [], quality)
        return finish(args, ctx, prog, info, quality, result, st_path, prev_state)
    files = discover(args.input, args.recursive, args.format)
    sources = [read_source(*f) for f in files]
    info.add_sources("default", sources)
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
        rows = load_rows(sources, schema, nulls, args.timestamp_format, tz, quality)
        info.observe("default", rows)
        return rows
    result = run(prog, schema, get_rows, schema_calcs, quality)
    return finish(args, ctx, prog, info, quality, result, st_path, prev_state)


def finish(args, ctx, prog, info, quality, result, st_path, prev_state):
    text = json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n"
    need_entries = args.meta_out or st_path
    entries = build_file_entries(info, args.fingerprint) if need_entries else []
    meta_text = None
    if args.meta_out:
        meta = build_meta(ctx, prog, info, quality, result, entries)
        meta_text = json.dumps(meta, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    state_text = None
    if st_path:
        state_text = json.dumps(build_state(ctx, prog, info, entries, prev_state),
                                ensure_ascii=False, indent=2) + "\n"
    quality.write(args.bad_records_out)
    emit_text(text, args.out)
    if meta_text is not None:
        atomic_write(args.meta_out, meta_text)
    if state_text is not None:
        try:
            os.makedirs(args.state_dir, exist_ok=True)
        except OSError as e:
            raise ArtifactErr(f"cannot create state dir {args.state_dir}: {e}")
        atomic_write(st_path, state_text, ArtifactErr)
    return 0


def emit(result, out):
    text = json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n"
    return emit_text(text, out)


def emit_text(text, out):
    if out and out != "-" and out.lower() != "stdout":
        try:
            with open(out, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError as e:
            raise BadIO(f"cannot write output {out}: {e}")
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
