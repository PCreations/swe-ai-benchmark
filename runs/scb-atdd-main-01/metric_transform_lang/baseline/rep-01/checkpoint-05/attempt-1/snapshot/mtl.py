#!/usr/bin/env python3
"""MTL: a small metric transformation language over CSV sales events."""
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
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None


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


class ConfigErr(MTLError):
    kind = "config_error"
    code = 5


class VersionErr(MTLError):
    kind = "artifact_error"
    code = 6


# --------------------------------------------------------------------------
# Types
# --------------------------------------------------------------------------

INT, FLOAT, STR, TS, BOOL = "int", "float", "string", "timestamp", "bool"
NUMERIC = (INT, FLOAT)


def is_num(t):
    return t in NUMERIC


def same_kind(a, b):
    if is_num(a) and is_num(b):
        return True
    return a == b


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

# --------------------------------------------------------------------------
# Timestamp parsing
# --------------------------------------------------------------------------

ISO_RE = re.compile(
    r"^\s*(\d{4})-(\d{2})-(\d{2})"
    r"(?:[Tt ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?)?"
    r"\s*(Z|z|[+-]\d{2}(?::?\d{2})?)?\s*$"
)


def get_tz(name):
    if name.upper() in ("UTC", "Z"):
        return timezone.utc
    if ZoneInfo is None:
        raise IOErr("timezone support unavailable for %r" % name)
    try:
        return ZoneInfo(name)
    except Exception:
        raise IOErr("unknown timezone %r" % name)


def parse_offset(s):
    if s in ("Z", "z"):
        return timezone.utc
    sign = -1 if s[0] == "-" else 1
    body = s[1:].replace(":", "")
    hh = int(body[:2])
    mm = int(body[2:4]) if len(body) > 2 else 0
    return timezone(sign * timedelta(hours=hh, minutes=mm))


def parse_iso(s, tz):
    m = ISO_RE.match(s)
    if not m:
        raise ValueError(s)
    y, mo, d, hh, mi, ss, frac, off = m.groups()
    micro = 0
    if frac:
        micro = int((frac + "000000")[:6])
    dt = datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0),
                  int(ss or 0), micro)
    if off:
        dt = dt.replace(tzinfo=parse_offset(off))
    else:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc)


def parse_ts(s, tz, fmt):
    if fmt:
        dt = datetime.strptime(s.strip(), fmt)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(timezone.utc)
    return parse_iso(s, tz)


def fmt_ts(dt):
    dt = dt.astimezone(timezone.utc)
    if dt.microsecond:
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------
# Lexer
# --------------------------------------------------------------------------

TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<str>'[^'\\]*'|"[^"\\]*")
  | (?P<num>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)
  | (?P<op>==|!=|<=|>=|<|>|&|\||!|\(|\)|\[|\]|,|\+|-|\*|/|%|=|:|@|\{|\})
""", re.VERBOSE)


class Tok:
    __slots__ = ("kind", "val", "pos")

    def __init__(self, kind, val, pos):
        self.kind, self.val, self.pos = kind, val, pos

    def __repr__(self):
        return "%s(%r)" % (self.kind, self.val)


def tokenize(text):
    toks = []
    pos = 0
    n = len(text)
    while pos < n:
        m = TOKEN_RE.match(text, pos)
        if not m:
            ch = text[pos]
            if ch in "'\"":
                raise DSLError("unterminated or invalid string literal at position %d" % pos)
            raise DSLError("unexpected character %r at position %d" % (ch, pos))
        kind = m.lastgroup
        val = m.group(kind)
        if kind == "num":
            # a number immediately followed by identifier chars is invalid (e.g. 10m outside window)
            end = m.end()
            if end < n and (text[end].isalnum() or text[end] == "_"):
                raise DSLError("invalid numeric literal at position %d" % pos)
        if kind != "ws":
            toks.append(Tok(kind, val, pos))
        pos = m.end()
    toks.append(Tok("eof", None, pos))
    return toks


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------

class Lit:
    def __init__(self, value, typ):
        self.value, self.typ = value, typ


class Col:
    def __init__(self, name):
        self.name = name


class Unary:
    def __init__(self, op, expr):
        self.op, self.expr = op, expr


class Bin:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Call:
    def __init__(self, fn, args):
        self.fn, self.args = fn, args


class Param:
    def __init__(self, name):
        self.name = name


class Cast:
    def __init__(self, expr, typ):
        self.expr, self.typ = expr, typ


FUNCS = {"len": (1, 1), "day": (1, 1), "month": (1, 1), "year": (1, 1),
         "round": (1, 2), "coalesce": (2, 2), "lag": (2, 2), "lead": (2, 2),
         "starts_with": (2, 2), "ends_with": (2, 2), "contains": (2, 2)}
TYPES = (STR, INT, FLOAT, BOOL, TS)
UDFS = {}  # name -> {"fn", "args", "returns", "hash", "path"}
STR_OPS = ("starts_with", "ends_with", "contains")


class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def accept(self, kind, val=None):
        t = self.peek()
        if t.kind == kind and (val is None or t.val == val):
            self.i += 1
            return t
        return None

    def expect(self, kind, val=None):
        t = self.accept(kind, val)
        if t is None:
            got = self.peek()
            raise DSLError("expected %s but found %s" % (
                val or kind, "end of input" if got.kind == "eof" else repr(got.val)))
        return t

    def at_op_ident(self, val):
        t = self.peek()
        return t.kind == "ident" and t.val == val

    def at_op(self, val):
        t = self.peek()
        return t.kind == "op" and t.val == val

    # expr := or
    def expr(self):
        return self.or_()

    def or_(self):
        left = self.and_()
        while self.accept("op", "|"):
            left = Bin("|", left, self.and_())
        return left

    def and_(self):
        left = self.not_()
        while self.accept("op", "&"):
            left = Bin("&", left, self.not_())
        return left

    def not_(self):
        if self.accept("op", "!"):
            return Unary("!", self.not_())
        return self.cmp()

    def cmp(self):
        left = self.add()
        t = self.peek()
        if t.kind == "op" and t.val in ("==", "!=", "<", "<=", ">", ">="):
            self.next()
            right = self.add()
            return Bin(t.val, left, right)
        if t.kind == "ident" and t.val == "in":
            self.next()
            right = self.add()
            return Bin("in", left, right)
        if t.kind == "ident" and t.val in STR_OPS:
            self.next()
            right = self.add()
            return Call(t.val, [left, right])
        return left

    def add(self):
        left = self.mul()
        while True:
            t = self.peek()
            if t.kind == "op" and t.val in ("+", "-"):
                self.next()
                left = Bin(t.val, left, self.mul())
            else:
                return left

    def mul(self):
        left = self.unary()
        while True:
            t = self.peek()
            if t.kind == "op" and t.val in ("*", "/", "%"):
                self.next()
                left = Bin(t.val, left, self.unary())
            else:
                return left

    def unary(self):
        if self.accept("op", "-"):
            e = self.unary()
            if isinstance(e, Lit) and e.typ in NUMERIC:
                return Lit(-e.value, e.typ)
            return Unary("-", e)
        if self.accept("op", "+"):
            return self.unary()
        return self.primary()

    def primary(self):
        t = self.next()
        if t.kind == "num":
            v = t.val
            if re.fullmatch(r"\d+", v):
                return Lit(int(v), INT)
            return Lit(float(v), FLOAT)
        if t.kind == "str":
            return Lit(t.val[1:-1], STR)
        if t.kind == "ident":
            if t.val == "true":
                return Lit(True, BOOL)
            if t.val == "false":
                return Lit(False, BOOL)
            if t.val == "in":
                raise DSLError("unexpected keyword 'in'")
            if self.at_op("("):
                self.next()
                if t.val == "param":
                    a = self.next()
                    if a.kind != "str":
                        raise DSLError("param() requires a quoted parameter name")
                    self.expect("op", ")")
                    return Param(a.val[1:-1])
                if t.val == "cast":
                    inner = self.expr()
                    self.expect("ident", "as")
                    ty = self.expect("ident").val
                    if ty not in TYPES:
                        raise DSLError("unknown type %r in cast" % ty)
                    self.expect("op", ")")
                    return Cast(inner, ty)
                if t.val not in FUNCS and t.val in UDFS:
                    args = []
                    if not self.at_op(")"):
                        args.append(self.expr())
                        while self.accept("op", ","):
                            args.append(self.expr())
                    self.expect("op", ")")
                    if len(args) != len(UDFS[t.val]["args"]):
                        raise DSLError("wrong number of arguments to %s()" % t.val)
                    return Call(t.val, args)
                if t.val not in FUNCS:
                    raise DSLError("unknown function %r" % t.val)
                args = []
                if not self.at_op(")"):
                    args.append(self.expr())
                    while self.accept("op", ","):
                        args.append(self.expr())
                self.expect("op", ")")
                lo, hi = FUNCS[t.val]
                if not (lo <= len(args) <= hi):
                    raise DSLError("wrong number of arguments to %s()" % t.val)
                return Call(t.val, args)
            return Col(t.val)
        if t.kind == "op" and t.val == "(":
            e = self.expr()
            self.expect("op", ")")
            return e
        if t.kind == "eof":
            raise DSLError("unexpected end of expression")
        raise DSLError("unexpected token %r" % t.val)


def parse_expr_tokens(p):
    return p.expr()


# --------------------------------------------------------------------------
# Statements
# --------------------------------------------------------------------------

AGG_FUNCS = ("average", "median", "sum", "count", "std", "var", "min", "max")
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DUR_RE = re.compile(r"^\s*(\d+)\s*([mhd])\s*$")


def strip_comment(line):
    q = None
    for i, ch in enumerate(line):
        if q:
            if ch == q:
                q = None
        elif ch in "'\"":
            q = ch
        elif ch == "#":
            return line[:i]
    return line


def paren_depth(s):
    depth = 0
    q = None
    for ch in s:
        if q:
            if ch == q:
                q = None
        elif ch in "'\"":
            q = ch
        else:
            if ch in "([":
                depth += 1
            elif ch in ")]":
                depth -= 1
    return depth


def logical_lines(text):
    raw = [strip_comment(l).strip() for l in text.splitlines()]
    out = []
    buf = None
    for line in raw:
        if not line:
            continue
        if buf is None and line.startswith(",") and out:
            buf = out.pop() + " " + line
        elif buf is None:
            buf = line
        else:
            buf = buf + " " + line
        if paren_depth(buf) > 0 or buf.endswith(",") or \
                (re.fullmatch(r"aggregate", buf)):
            continue
        out.append(buf)
        buf = None
    if buf is not None:
        out.append(buf)
    return out


class Program:
    def __init__(self):
        self.steps = []          # ('filter', e) | ('apply', e, name) | ('calc', e, name, type)
        self.group_by = None     # list of names
        self.window = None       # seconds, or ('param', name)
        self.aggs = None         # list of (fn, col or None, alias)
        self.post_calcs = []     # list of (name, expr, type)
        self.params = {}         # name -> (type or None, default Lit or None)
        self.schema_types = None  # physical field types (schema mode)
        self.schema_calcs = []   # list of (name, expr, type)
        self.exec_steps = None
        self.schemas = {}
        self.using = None
        self.sources = None      # list of (source_name, alias)
        self.withs = []          # list of (alias, steps, post_agg_flag)
        self.joins = []          # list of dicts
        self.null_ts_bad = False
        self.name = None
        self.window_text = None


def parse_call_stmt(line, name):
    """Parse `name(<...>)` returning token parser positioned inside parens."""
    toks = tokenize(line)
    p = Parser(toks)
    p.expect("ident", name)
    p.expect("op", "(")
    return p


def name_tok(p):
    t = p.next()
    if t.kind == "ident":
        return t.val
    if t.kind == "str" and IDENT_RE.match(t.val[1:-1]):
        return t.val[1:-1]
    raise DSLError("expected column name but found %s" % (
        "end of input" if t.kind == "eof" else repr(t.val)))


def parse_type(p):
    t = p.next()
    if t.kind != "ident" or t.val not in TYPES:
        raise DSLError("unknown type %r" % (t.val if t.kind != "eof" else "end of input"))
    return t.val


def parse_calc(line):
    p = Parser(tokenize(line))
    p.expect("ident", "calc")
    name = p.expect("ident").val
    if name in ("true", "false", "in"):
        raise DSLError("invalid calc name %r" % name)
    p.expect("op", "=")
    e = p.expr()
    p.expect("op", ":")
    typ = parse_type(p)
    stage = "pre"
    if p.accept("op", "@"):
        p.expect("ident", "stage")
        p.expect("op", "(")
        st = p.expect("ident").val
        if st not in ("pre", "post_agg"):
            raise DSLError("unknown stage %r" % st)
        stage = st
        p.expect("op", ")")
    p.expect("eof")
    return name, e, typ, stage


def parse_statements(lines, prog):
    calc_names = set()
    for line in lines:
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)", line)
        if not m:
            raise DSLError("invalid statement: %s" % line)
        kw = m.group(1)
        if kw == "filter":
            p = parse_call_stmt(line, "filter")
            e = p.expr()
            p.expect("op", ")")
            p.expect("eof")
            prog.steps.append(("filter", e))
        elif kw == "apply":
            p = parse_call_stmt(line, "apply")
            e = p.expr()
            p.expect("op", ",")
            name = p.expect("ident").val
            if name in ("true", "false", "in"):
                raise DSLError("invalid column name %r" % name)
            p.expect("op", ")")
            p.expect("eof")
            prog.steps.append(("apply", e, name))
        elif kw == "calc":
            name, e, typ, stage = parse_calc(line)
            if name in calc_names:
                raise DSLError("duplicate calc name %r" % name)
            calc_names.add(name)
            if stage == "pre":
                prog.steps.append(("calc", e, name, typ))
            else:
                prog.post_calcs.append((name, e, typ))
        elif kw == "group_by":
            if prog.group_by is not None:
                raise DSLError("multiple group_by statements")
            p = parse_call_stmt(line, "group_by")
            cols = []
            if p.accept("op", "["):
                cols.append(name_tok(p))
                while p.accept("op", ","):
                    cols.append(name_tok(p))
                p.expect("op", "]")
            else:
                cols.append(name_tok(p))
            p.expect("op", ")")
            p.expect("eof")
            if len(set(cols)) != len(cols):
                raise DSLError("duplicate column in group_by")
            prog.group_by = cols
        elif kw == "window":
            if prog.window is not None:
                raise DSLError("multiple window statements")
            m2 = re.fullmatch(r"window\s*\(\s*(\d+)\s*([A-Za-z]+)\s*\)", line)
            m3 = re.fullmatch(r"""window\s*\(\s*param\s*\(\s*(?:'([^']*)'|"([^"]*)")\s*\)\s*\)""", line)
            if m3:
                prog.window = ("param", m3.group(1) if m3.group(1) is not None else m3.group(2))
                continue
            if not m2:
                raise DSLError("invalid window statement: %s" % line)
            prog.window = parse_duration(int(m2.group(1)), m2.group(2))
            prog.window_text = "%d%s" % (int(m2.group(1)), m2.group(2))
        elif kw == "aggregate":
            if prog.aggs is not None:
                raise DSLError("multiple aggregate statements")
            prog.aggs = parse_aggs(line)
        else:
            raise DSLError("unknown statement %r" % kw)
    if prog.aggs is None:
        raise DSLError("missing aggregate statement")
    reserved = set(prog.group_by or [])
    if prog.window is not None:
        reserved |= {"window_start", "window_end"}
    for _, _, alias in prog.aggs:
        if alias in reserved:
            raise DSLError("aggregate alias %r conflicts with output key" % alias)
    reserved |= {a for _, _, a in prog.aggs}
    for name, _, _ in prog.post_calcs:
        if name in reserved:
            raise DSLError("post_agg calc %r conflicts with output key" % name)
    return prog


def parse_duration(n, unit):
    if unit not in ("m", "h", "d"):
        raise DSLError("invalid duration unit %r" % unit)
    if n <= 0:
        raise DSLError("window duration must be positive")
    return n * {"m": 60, "h": 3600, "d": 86400}[unit]


def find_block_end(text, start):
    """text[start] == '{'; return index of matching '}'."""
    depth = 0
    q = None
    for i in range(start, len(text)):
        ch = text[i]
        if q:
            if ch == q:
                q = None
        elif ch in "'\"":
            q = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
    raise DSLError("unterminated block (missing '}')")


def expr_cols(e, out=None):
    if out is None:
        out = set()
    if isinstance(e, Col):
        out.add(e.name)
    elif isinstance(e, Unary):
        expr_cols(e.expr, out)
    elif isinstance(e, Bin):
        expr_cols(e.left, out)
        expr_cols(e.right, out)
    elif isinstance(e, Call):
        for a in e.args:
            expr_cols(a, out)
    elif isinstance(e, Cast):
        expr_cols(e.expr, out)
    return out


def has_window_fn(e):
    if isinstance(e, Call):
        if e.fn in ("lag", "lead"):
            return True
        return any(has_window_fn(a) for a in e.args)
    if isinstance(e, Unary):
        return has_window_fn(e.expr)
    if isinstance(e, Bin):
        return has_window_fn(e.left) or has_window_fn(e.right)
    if isinstance(e, Cast):
        return has_window_fn(e.expr)
    return False


def split_body_lines(body):
    lines = []
    for l in body.split("\n"):
        lines.extend(x for x in l.split(";"))
    return logical_lines("\n".join(lines))


def parse_schema_fields(body):
    fields = []
    seen = set()
    for line in split_body_lines(body):
        p = Parser(tokenize(line))
        name = p.expect("ident").val
        p.expect("op", ":")
        typ = parse_type(p)
        expr = None
        if p.accept("op", "="):
            expr = p.expr()
        p.expect("eof")
        if name in seen:
            raise DSLError("duplicate field %r in schema" % name)
        seen.add(name)
        fields.append((name, typ, expr))
    return fields


def parse_params(body):
    params = {}
    for line in split_body_lines(body):
        p = Parser(tokenize(line))
        name = p.expect("ident").val
        typ = None
        default = None
        if p.accept("op", ":"):
            typ = parse_type(p)
        if p.accept("op", "="):
            lit = p.unary()
            if not isinstance(lit, Lit):
                raise DSLError("parameter default must be a literal")
            default = lit
        p.expect("eof")
        if name in params:
            raise DSLError("duplicate parameter %r" % name)
        if default is not None:
            if typ is None:
                typ = default.typ
            elif typ == default.typ:
                pass
            elif typ == FLOAT and default.typ == INT:
                default = Lit(float(default.value), FLOAT)
            elif typ == TS and default.typ == STR:
                pass
            else:
                raise TypeErr("default for parameter %r is %s, expected %s"
                              % (name, default.typ, typ))
        params[name] = (typ or STR, default)
    return params


def resolve_schema(schemas, name):
    stack = []

    def rec(n):
        if n not in schemas:
            raise DSLError("unknown schema %r" % n)
        if n in stack:
            raise DSLError("circular schema inheritance involving %r" % n)
        stack.append(n)
        base, fields = schemas[n]
        if base is not None:
            flat, calc_order = rec(base)
            flat = dict((k, list(v)) for k, v in flat.items())
            calc_order = list(calc_order)
        else:
            flat, calc_order = {}, []
        for fname, ftype, fexpr in fields:
            if fname in flat:
                old = flat[fname][0]
                if not (old == ftype or (old == INT and ftype == FLOAT)):
                    raise TypeErr("illegal override of field %r: %s -> %s" % (fname, old, ftype))
            if fexpr is not None:
                if has_window_fn(fexpr):
                    raise DSLError("lag/lead not allowed in schema field %r" % fname)
                known = set(flat) - {fname}
                for c in expr_cols(fexpr):
                    if c not in known:
                        raise DSLError("schema field %r references unknown or later field %r"
                                       % (fname, c))
            if fname in flat:
                flat[fname][0] = ftype
                if fexpr is not None:
                    flat[fname][1] = fexpr
                    if fname in calc_order:
                        calc_order.remove(fname)
                    calc_order.append(fname)
            else:
                flat[fname] = [ftype, fexpr]
                if fexpr is not None:
                    calc_order.append(fname)
        stack.pop()
        return flat, calc_order

    return rec(name)


def parse_program(text):
    clean = "\n".join(strip_comment(l) for l in text.splitlines())
    m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)", clean)
    if not m or m.group(1) not in ("schema", "pipeline"):
        prog = Program()
        return parse_statements(logical_lines(text), prog)

    schemas = {}
    pipeline = None
    pos = 0
    n = len(clean)
    while True:
        while pos < n and clean[pos].isspace():
            pos += 1
        if pos >= n:
            break
        ms = re.compile(r"schema\s+([A-Za-z_]\w*)(?:\s+extends\s+([A-Za-z_]\w*))?\s*\{").match(clean, pos)
        mp = re.compile(r"pipeline\s+([A-Za-z_]\w*)\s+using\s+([A-Za-z_]\w*)\s*\{").match(clean, pos)
        if ms:
            brace = ms.end() - 1
            end = find_block_end(clean, brace)
            sname = ms.group(1)
            if sname in schemas:
                raise DSLError("duplicate schema %r" % sname)
            schemas[sname] = (ms.group(2), parse_schema_fields(clean[brace + 1:end]))
            pos = end + 1
        elif mp:
            if pipeline is not None:
                raise DSLError("multiple pipeline blocks")
            brace = mp.end() - 1
            end = find_block_end(clean, brace)
            pipeline = (mp.group(1), mp.group(2), clean[brace + 1:end])
            pos = end + 1
        else:
            snippet = clean[pos:pos + 30].split("\n")[0]
            raise DSLError("invalid top-level declaration: %s" % snippet)
    if pipeline is None:
        raise DSLError("missing pipeline block")
    _, using, body = pipeline
    # check every schema resolves (cycles / unknown bases)
    for sname in schemas:
        resolve_schema(schemas, sname)
    if using not in schemas:
        raise DSLError("pipeline uses unknown schema %r" % using)
    flat, calc_order = resolve_schema(schemas, using)

    prog = Program()
    mpar = re.search(r"(?:^|\n)\s*params\s*\{", body)
    if mpar:
        brace = mpar.end() - 1
        end = find_block_end(body, brace)
        prog.params = parse_params(body[brace + 1:end])
        body = body[:mpar.start()] + "\n" + body[end + 1:]
        if re.search(r"(?:^|\n)\s*params\s*\{", body):
            raise DSLError("multiple params blocks")
    normal, sources, withs, joins = split_pipeline_body(body)
    prog.sources, prog.withs, prog.joins = sources, withs, joins
    if joins and sources is None:
        raise DSLError("join requires a sources { ... } block")
    if sources is not None and not joins:
        raise DSLError("multi-source pipelines must combine sources with join")
    if withs and sources is None:
        raise DSLError("with blocks require a sources { ... } block")
    if sources is not None:
        known = {a for _, a in sources}
        for alias, _, _ in withs:
            if alias not in known:
                raise DSLError("with block references unknown alias %r" % alias)
        for i, j in enumerate(joins):
            for a in (j["left"], j["right"]):
                if a not in known:
                    raise DSLError("join references unknown alias %r" % a)
            if j["left"] == j["right"]:
                raise DSLError("cannot join alias %r with itself" % j["left"])
            known.add("_")
            if j["as"]:
                if j["as"] in known:
                    raise DSLError("join alias %r already defined" % j["as"])
                known.add(j["as"])
    parse_statements(logical_lines(normal), prog)
    prog.schemas = schemas
    prog.using = using
    prog.name = pipeline[0]
    prog.schema_types = {k: v[0] for k, v in flat.items() if v[1] is None}
    prog.schema_calcs = [(k, flat[k][1], flat[k][0]) for k in calc_order]
    return prog


JOIN_TYPES = ("inner", "left", "right", "full")
STMT_START_RE = re.compile(
    r"\n[ \t]*(join|with|window|group_by|aggregate|filter|calc|apply|sources)\b")
JOIN_ALIAS_RE = re.compile(r"\(\s*[A-Za-z_]\w*\s*(?:⋈|\bjoin\b)\s*[A-Za-z_]\w*\s*\)")


def parse_sources_body(body):
    p = Parser(tokenize(body))
    out = []
    seen = set()
    while p.peek().kind != "eof":
        name = p.expect("ident").val
        alias = name
        if p.accept("ident", "as"):
            alias = p.expect("ident").val
        if "." in name or "." in alias or alias == "_":
            raise DSLError("invalid source binding %r as %r" % (name, alias))
        if alias in seen:
            raise DSLError("duplicate source alias %r" % alias)
        seen.add(alias)
        out.append((name, alias))
        if not p.accept("op", ","):
            p.expect("eof")
            break
    if not out:
        raise DSLError("empty sources block")
    return out


def parse_with_body(body):
    steps = []
    post_agg = False
    names = set()
    for line in split_body_lines(body):
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)", line)
        kw = m.group(1) if m else None
        if kw == "filter":
            p = parse_call_stmt(line, "filter")
            e = p.expr()
            p.expect("op", ")")
            p.expect("eof")
            steps.append(("filter", e))
        elif kw == "apply":
            p = parse_call_stmt(line, "apply")
            e = p.expr()
            p.expect("op", ",")
            name = p.expect("ident").val
            p.expect("op", ")")
            p.expect("eof")
            steps.append(("apply", e, name))
        elif kw == "calc":
            name, e, typ, stage = parse_calc(line)
            if name in names:
                raise DSLError("duplicate calc name %r" % name)
            names.add(name)
            if stage != "pre":
                post_agg = True
            steps.append(("calc", e, name, typ))
        elif kw in ("group_by", "window", "aggregate"):
            raise DSLError("%s is not allowed inside a with block" % kw)
        else:
            raise DSLError("invalid statement in with block: %s" % line)
    return steps, post_agg


def parse_join(text):
    """text: the join header (without 'join' keyword and project block)."""
    header = JOIN_ALIAS_RE.sub(" _ ", text)
    within = None
    mw = re.search(r"\bwithin\b", header)
    if mw:
        mw2 = re.compile(r"within\s+(\d+)\s*([A-Za-z]+)\b").match(header, mw.start())
        if not mw2:
            raise DSLError("invalid within duration")
        n, unit = int(mw2.group(1)), mw2.group(2)
        mult = {"s": 1, "m": 60, "h": 3600, "d": 86400}.get(unit)
        if mult is None:
            raise DSLError("invalid duration unit %r" % unit)
        within = n * mult
        header = header[:mw2.start()] + " " + header[mw2.end():]
        if re.search(r"\bwithin\b", header):
            raise DSLError("multiple within clauses")
    p = Parser(tokenize(header))
    left = p.expect("ident").val
    p.expect("ident", "with")
    right = p.expect("ident").val
    if "." in left or "." in right:
        raise DSLError("invalid join operand")
    p.expect("ident", "on")
    on = p.expr()
    jtype = "inner"
    if p.accept("ident", "type"):
        jtype = p.expect("ident").val
        if jtype not in JOIN_TYPES:
            raise DSLError("unknown join type %r" % jtype)
    p.expect("eof")
    return {"left": left, "right": right, "on": on, "within": within, "type": jtype}


def parse_project_body(body):
    p = Parser(tokenize(body))
    items = []
    seen = set()
    while p.peek().kind != "eof":
        e = p.expr()
        if isinstance(e, Col) and not p.at_op_ident("as"):
            name = e.name.split(".")[-1]
        else:
            p.expect("ident", "as")
            name = p.expect("ident").val
        if "." in name or name in ("true", "false", "in"):
            raise DSLError("invalid projected column name %r" % name)
        if name in seen:
            raise DSLError("duplicate column %r in project" % name)
        seen.add(name)
        items.append((e, name))
        if not p.accept("op", ","):
            p.expect("eof")
            break
    if not items:
        raise DSLError("empty project block")
    return items


def split_pipeline_body(body):
    text = body
    n = len(text)
    pos = 0
    normal = []
    sources = None
    withs = []
    joins = []
    seen_other = False
    while True:
        while pos < n and text[pos].isspace():
            pos += 1
        if pos >= n:
            break
        ms = re.compile(r"sources\s*\{").match(text, pos)
        mw = re.compile(r"with\s+([A-Za-z_]\w*)\s*\{").match(text, pos)
        mj = re.compile(r"join\b").match(text, pos)
        if ms:
            if sources is not None:
                raise DSLError("multiple sources blocks")
            if seen_other:
                raise DSLError("sources { ... } must appear before other statements")
            brace = ms.end() - 1
            end = find_block_end(text, brace)
            sources = parse_sources_body(text[brace + 1:end])
            pos = end + 1
        elif mw:
            seen_other = True
            brace = mw.end() - 1
            end = find_block_end(text, brace)
            steps, post_agg = parse_with_body(text[brace + 1:end])
            withs.append((mw.group(1), steps, post_agg))
            pos = end + 1
        elif re.compile(r"with\b").match(text, pos):
            raise DSLError("invalid with block")
        elif mj:
            seen_other = True
            start = mj.end()
            mpj = re.compile(r"\bproject\s*\{").search(text, start)
            mstop = STMT_START_RE.search(text, start)
            if mpj is None or (mstop is not None and mstop.start() < mpj.start()):
                raise DSLError("join without project { ... }")
            j = parse_join(text[start:mpj.start()])
            brace = mpj.end() - 1
            end = find_block_end(text, brace)
            j["project"] = parse_project_body(text[brace + 1:end])
            pos = end + 1
            ma = re.compile(r"\s*as\s+([A-Za-z_]\w*)\b").match(text, pos)
            j["as"] = None
            if ma:
                j["as"] = ma.group(1)
                pos = ma.end()
            joins.append(j)
        else:
            seen_other = True
            nl = text.find("\n", pos)
            if nl < 0:
                nl = n
            line = text[pos:nl]
            if re.match(r"project\b", line):
                raise DSLError("project { ... } outside of a join")
            normal.append(line)
            pos = nl
    return "\n".join(normal), sources, withs, joins


def parse_aggs(line):
    toks = tokenize(line)
    p = Parser(toks)
    p.expect("ident", "aggregate")
    aggs = []
    seen = set()
    while True:
        fn = p.expect("ident").val
        if fn not in AGG_FUNCS:
            raise DSLError("unknown aggregate function %r" % fn)
        p.expect("op", "(")
        if p.accept("op", "*"):
            col = None
        else:
            col = p.expect("ident").val
        p.expect("op", ")")
        p.expect("ident", "as")
        alias = p.expect("ident").val
        if alias in seen:
            raise DSLError("duplicate aggregate alias %r" % alias)
        seen.add(alias)
        aggs.append((fn, col, alias))
        if p.accept("op", ","):
            continue
        p.expect("eof")
        break
    return aggs


# --------------------------------------------------------------------------
# Type checking
# --------------------------------------------------------------------------

PARAMS = {}   # name -> (type, value)

CAST_OK = {
    STR: set(TYPES),
    INT: {STR, INT, FLOAT, BOOL, TS},
    FLOAT: {STR, INT, FLOAT, BOOL, TS},
    BOOL: {STR, INT, FLOAT, BOOL},
    TS: {STR, INT, FLOAT, TS},
}


def typecheck(e, schema, ctx=None):
    ctx = ctx or {}
    if isinstance(e, Lit):
        return e.typ
    if isinstance(e, Col):
        if e.name not in schema:
            if not ctx.get("post") and e.name in ctx.get("aliases", ()):
                raise DSLError("aggregate alias %r cannot be used before aggregation" % e.name)
            if ctx.get("unknown_dsl"):
                raise DSLError("unknown field %r" % e.name)
            raise TypeErr("unknown column %r" % e.name)
        return schema[e.name]
    if isinstance(e, Param):
        if e.name not in PARAMS:
            raise DSLError("undeclared parameter %r" % e.name)
        return PARAMS[e.name][0]
    if isinstance(e, Cast):
        t = typecheck(e.expr, schema, ctx)
        if t not in CAST_OK[e.typ]:
            raise TypeErr("cannot cast %s to %s" % (t, e.typ))
        return e.typ
    if isinstance(e, Unary):
        t = typecheck(e.expr, schema, ctx)
        if e.op == "!":
            if t != BOOL:
                raise TypeErr("operator ! requires boolean, got %s" % t)
            return BOOL
        if not is_num(t):
            raise TypeErr("unary - requires numeric, got %s" % t)
        return t
    if isinstance(e, Bin):
        if e.op == "in":
            if not (isinstance(e.left, Lit) and e.left.typ == STR):
                raise TypeErr("left side of 'in' must be a string literal")
            if not isinstance(e.right, Col):
                raise TypeErr("right side of 'in' must be a string column")
            rt = typecheck(e.right, schema, ctx)
            if rt != STR:
                raise TypeErr("right side of 'in' must be a string column, got %s" % rt)
            return BOOL
        lt = typecheck(e.left, schema, ctx)
        rt = typecheck(e.right, schema, ctx)
        if e.op in ("&", "|"):
            if lt != BOOL or rt != BOOL:
                raise TypeErr("operator %s requires booleans, got %s and %s" % (e.op, lt, rt))
            return BOOL
        if e.op in ("==", "!=", "<", "<=", ">", ">="):
            if not same_kind(lt, rt):
                raise TypeErr("cannot compare %s with %s" % (lt, rt))
            if lt == BOOL and e.op not in ("==", "!="):
                raise TypeErr("cannot order booleans with %s" % e.op)
            return BOOL
        # arithmetic
        if not (is_num(lt) and is_num(rt)):
            raise TypeErr("operator %s requires numeric operands, got %s and %s" % (e.op, lt, rt))
        if e.op == "/":
            return FLOAT
        return INT if (lt == INT and rt == INT) else FLOAT
    if isinstance(e, Call):
        if e.fn in ("lag", "lead"):
            if not ctx.get("post"):
                raise DSLError("%s() is only allowed in @stage(post_agg) calcs" % e.fn)
            k = e.args[1]
            if isinstance(k, Lit):
                if k.typ != INT:
                    raise TypeErr("%s() offset must be an integer, got %s" % (e.fn, k.typ))
                if k.value <= 0:
                    raise DSLError("%s() offset must be a positive integer" % e.fn)
            elif isinstance(k, Param):
                kt = typecheck(k, schema, ctx)
                if kt != INT:
                    raise TypeErr("%s() offset parameter must be int, got %s" % (e.fn, kt))
            else:
                raise DSLError("%s() offset must be an integer literal or int parameter" % e.fn)
            return typecheck(e.args[0], schema, ctx)
        ts = [typecheck(a, schema, ctx) for a in e.args]
        if e.fn in UDFS and e.fn not in FUNCS:
            u = UDFS[e.fn]
            for i, (got, want) in enumerate(zip(ts, u["args"])):
                if not (got == want or (want == FLOAT and got == INT)):
                    raise TypeErr("argument %d of %s() must be %s, got %s"
                                  % (i + 1, e.fn, want, got))
            return u["returns"]
        if e.fn == "len":
            if ts[0] != STR:
                raise TypeErr("len() requires a string, got %s" % ts[0])
            return INT
        if e.fn in ("day", "month", "year"):
            if ts[0] != TS:
                raise TypeErr("%s() requires a timestamp, got %s" % (e.fn, ts[0]))
            return INT
        if e.fn == "round":
            if not is_num(ts[0]):
                raise TypeErr("round() requires a number, got %s" % ts[0])
            if len(ts) > 1 and ts[1] != INT:
                raise TypeErr("round() digits must be an integer, got %s" % ts[1])
            return FLOAT
        if e.fn == "coalesce":
            if ts[0] == ts[1]:
                return ts[0]
            if is_num(ts[0]) and is_num(ts[1]):
                return FLOAT
            raise TypeErr("coalesce() arguments must have the same type, got %s and %s"
                          % (ts[0], ts[1]))
        if e.fn in STR_OPS:
            if ts[0] != STR or ts[1] != STR:
                raise TypeErr("%s() requires strings, got %s and %s" % (e.fn, ts[0], ts[1]))
            return BOOL
    raise TypeErr("invalid expression")


def check_calc_type(name, declared, inferred):
    if declared == inferred or (declared == FLOAT and inferred == INT):
        return
    raise TypeErr("calc %r declared %s but expression is %s" % (name, declared, inferred))


def agg_type(fn, col, env):
    if fn == "count":
        return INT
    if fn in ("sum", "min", "max"):
        return env[col]
    return FLOAT


def check_program(prog, schema):
    env = dict(schema)
    aliases = {a for _, _, a in prog.aggs}
    ctx = {"aliases": aliases}

    # schema-level calcs, then hoisted pipeline pre calcs, then remaining steps
    order = [("calc", e, n, t, "schema") for n, e, t in prog.schema_calcs]
    hoisted, rest = [], []
    late_names = set()
    for step in prog.steps:
        if step[0] == "calc":
            if expr_cols(step[1]) & late_names:
                rest.append(step)
                late_names.add(step[2])
            else:
                hoisted.append(step)
        else:
            if step[0] == "apply":
                late_names.add(step[2])
            rest.append(step)
    order += hoisted + rest

    for step in order:
        if step[0] == "filter":
            t = typecheck(step[1], env, ctx)
            if t != BOOL:
                raise TypeErr("filter expression must be boolean, got %s" % t)
        elif step[0] == "apply":
            env[step[2]] = typecheck(step[1], env, ctx)
        else:
            e, name, decl = step[1], step[2], step[3]
            if len(step) > 4:
                t = typecheck(e, env, dict(ctx, unknown_dsl=True))
            else:
                if name in env:
                    raise DSLError("calc %r collides with existing field" % name)
                if has_window_fn(e):
                    raise DSLError("lag/lead only allowed in @stage(post_agg) calcs")
                t = typecheck(e, env, ctx)
            check_calc_type(name, decl, t)
            env[name] = decl
    prog.exec_steps = order

    for c in prog.group_by or []:
        if c not in env:
            raise TypeErr("unknown group_by column %r" % c)
    if prog.window is not None:
        if env.get("timestamp") != TS:
            raise TypeErr("window requires a timestamp column 'timestamp'")
    for fn, col, alias in prog.aggs:
        if col is None:
            if fn != "count":
                raise TypeErr("%s(*) is not allowed; only count(*)" % fn)
            continue
        if col not in env:
            if col in aliases:
                raise DSLError("aggregate alias %r cannot be aggregated" % col)
            raise TypeErr("unknown column %r in aggregate" % col)
        if fn != "count" and not is_num(env[col]):
            raise TypeErr("aggregate %s() requires numeric column, %r is %s" % (fn, col, env[col]))

    penv = {}
    if prog.window is not None:
        penv["window_start"] = TS
        penv["window_end"] = TS
    for c in prog.group_by or []:
        penv[c] = env[c]
    for fn, col, alias in prog.aggs:
        penv[alias] = agg_type(fn, col, env)
    pctx = {"post": True}
    for name, e, decl in prog.post_calcs:
        if name in penv:
            raise DSLError("calc %r collides with existing output key" % name)
        t = typecheck(e, penv, pctx)
        check_calc_type(name, decl, t)
        penv[name] = decl
    return env


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------

def check_finite(v):
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("non-finite numeric result")
    return v


def round_half_away(x, digits):
    if x is None or digits is None:
        return None
    try:
        d = Decimal(repr(float(x)))
        q = Decimal(1).scaleb(-int(digits))
        r = d.quantize(q, rounding=ROUND_HALF_UP)
        return check_finite(float(r))
    except (InvalidOperation, OverflowError, ValueError):
        if int(digits) < 0:
            return 0.0
        return float(x)


def to_str(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, datetime):
        return fmt_ts(v)
    return str(v)


def do_cast(v, typ):
    if v is None:
        return None
    try:
        if typ == STR:
            return to_str(v)
        if typ == INT:
            if isinstance(v, datetime):
                return int((v - EPOCH) // timedelta(seconds=1))
            if isinstance(v, str):
                s = v.strip()
                if INT_RE.match(s):
                    return int(s)
                return int(parse_float(s))
            return int(v)
        if typ == FLOAT:
            if isinstance(v, datetime):
                return (v - EPOCH).total_seconds()
            if isinstance(v, str):
                return parse_float(v)
            return float(v)
        if typ == BOOL:
            if isinstance(v, str):
                s = v.strip().lower()
                if s in ("true", "false"):
                    return s == "true"
                raise ValueError(v)
            return bool(v)
        if typ == TS:
            if isinstance(v, datetime):
                return v
            if isinstance(v, str):
                return parse_ts(v, CAST_TZ[0], CAST_TZ[1])
            return EPOCH + timedelta(seconds=v)
    except (ValueError, OverflowError, TypeError):
        raise RuntimeErr("cannot cast %r to %s" % (v, typ))
    return v


CAST_TZ = [timezone.utc, None]


def evaluate(e, row, post=None):
    if isinstance(e, Lit):
        return e.value
    if isinstance(e, Col):
        return row.get(e.name)
    if isinstance(e, Param):
        return PARAMS[e.name][1]
    if isinstance(e, Cast):
        return check_finite(do_cast(evaluate(e.expr, row, post), e.typ))
    if isinstance(e, Unary):
        v = evaluate(e.expr, row, post)
        if e.op == "!":
            return None if v is None else (not v)
        return None if v is None else -v
    if isinstance(e, Bin):
        op = e.op
        if op == "&":
            l = evaluate(e.left, row, post)
            if l is False:
                return False
            r = evaluate(e.right, row, post)
            if l is None or r is None:
                return False if r is False else None
            return l and r
        if op == "|":
            l = evaluate(e.left, row, post)
            if l is True:
                return True
            r = evaluate(e.right, row, post)
            if r is True:
                return True
            if l is None or r is None:
                return None
            return False
        l = evaluate(e.left, row, post)
        r = evaluate(e.right, row, post)
        if l is None or r is None:
            return None
        if op == "in":
            return l in r
        if op == "==":
            return l == r
        if op == "!=":
            return l != r
        if op == "<":
            return l < r
        if op == "<=":
            return l <= r
        if op == ">":
            return l > r
        if op == ">=":
            return l >= r
        try:
            if op == "+":
                res = l + r
            elif op == "-":
                res = l - r
            elif op == "*":
                res = l * r
            elif op == "/":
                res = l / r
            elif op == "%":
                res = l % r
        except ZeroDivisionError:
            raise RuntimeErr("division by zero")
        except OverflowError:
            raise RuntimeErr("numeric overflow")
        return check_finite(res)
    if isinstance(e, Call):
        if e.fn == "coalesce":
            a = evaluate(e.args[0], row, post)
            if a is None or (isinstance(a, float) and math.isnan(a)):
                return evaluate(e.args[1], row, post)
            return a
        if e.fn in ("lag", "lead"):
            k = evaluate(e.args[1], row, post)
            if not isinstance(k, int) or isinstance(k, bool) or k <= 0:
                raise RuntimeErr("%s() offset must be a positive integer, got %r" % (e.fn, k))
            if post is None:
                return None
            rows, i = post
            j = i - k if e.fn == "lag" else i + k
            if j < 0 or j >= len(rows):
                return None
            return evaluate(e.args[0], rows[j], (rows, j))
        args = [evaluate(a, row, post) for a in e.args]
        if e.fn in UDFS and e.fn not in FUNCS:
            return call_udf(e.fn, args)
        v = args[0]
        if v is None:
            return None
        if e.fn in STR_OPS:
            if args[1] is None:
                return None
            if e.fn == "starts_with":
                return v.startswith(args[1])
            if e.fn == "ends_with":
                return v.endswith(args[1])
            return args[1] in v
        if e.fn == "len":
            return len(v)
        if e.fn == "day":
            return v.day
        if e.fn == "month":
            return v.month
        if e.fn == "year":
            return v.year
        if e.fn == "round":
            digits = args[1] if len(args) > 1 else 0
            return round_half_away(v, digits)
    raise RuntimeErr("invalid expression")


def coerce_decl(v, decl):
    if decl == FLOAT and isinstance(v, int) and not isinstance(v, bool):
        return float(v)
    return v


# --------------------------------------------------------------------------
# Parameters
# --------------------------------------------------------------------------

def parse_param_value(name, typ, s, tz, fmt):
    try:
        if typ == STR:
            return s
        st = s.strip()
        if typ == INT:
            if not INT_RE.match(st):
                raise ValueError(s)
            return int(st)
        if typ == FLOAT:
            return parse_float(st)
        if typ == BOOL:
            if st.lower() not in ("true", "false"):
                raise ValueError(s)
            return st.lower() == "true"
        if typ == TS:
            return parse_ts(st, tz, fmt)
    except (ValueError, OverflowError):
        raise TypeErr("parameter %r value %r is not a valid %s" % (name, s, typ))
    return s


def resolve_params(prog, cli, tz, fmt):
    PARAMS.clear()
    for name, val in cli.items():
        if name not in prog.params:
            PARAMS[name] = (STR, val)
    for name, (typ, default) in prog.params.items():
        if name in cli:
            PARAMS[name] = (typ, parse_param_value(name, typ, cli[name], tz, fmt))
        elif default is not None:
            v = default.value
            if typ == TS:
                v = parse_param_value(name, typ, v, tz, fmt)
            PARAMS[name] = (typ, v)
        else:
            raise DSLError("parameter %r has no default and was not provided" % name)
    if isinstance(prog.window, tuple):
        pname = prog.window[1]
        if pname not in PARAMS:
            raise DSLError("undeclared parameter %r" % pname)
        typ, v = PARAMS[pname]
        if typ != STR:
            raise TypeErr("window parameter %r must be a duration string" % pname)
        m = re.fullmatch(r"\s*(\d+)\s*([A-Za-z]+)\s*", v)
        if not m:
            raise DSLError("invalid window duration %r" % v)
        prog.window = parse_duration(int(m.group(1)), m.group(2))
        prog.window_text = "%d%s" % (int(m.group(1)), m.group(2))


# --------------------------------------------------------------------------
# CSV loading
# --------------------------------------------------------------------------

REQUIRED = {"timestamp": TS, "location": STR, "item": STR, "price": FLOAT,
            "quantity": FLOAT, "unit": STR, "category": STR}

INT_RE = re.compile(r"^[+-]?\d+$")
FLOAT_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?$")
TSLIKE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}")


def parse_float(s):
    s = s.strip()
    if not FLOAT_RE.match(s):
        raise ValueError(s)
    v = float(s)
    if not math.isfinite(v):
        raise ValueError(s)
    return v


DEFAULT_NULLS = ("", "null", "NULL", "NaN")
GLOB_CHARS = re.compile(r"[*?\[]")

BAD_EXIT = {
    "PARSE_TYPE_MISMATCH": TypeErr,
    "TIMESTAMP_PARSE_ERROR": TypeErr,
    "TYPE_ERROR": TypeErr,
    "MISSING_REQUIRED_FIELD": TypeErr,
    "PARQUET_TYPE_MISMATCH": TypeErr,
    "RUNTIME_ERROR": RuntimeErr,
}


class BadRecords:
    """Collects rejected rows; in strict mode the first one aborts."""

    def __init__(self, strict):
        self.strict = strict
        self.items = []

    def add(self, file, line, kind, message, context=None, row_index=None):
        rec = {
            "file": file,
            "line": line,
            "row_index": row_index,
            "error_type": kind,
            "error": kind,
            "message": message,
            "context": context or {},
        }
        self.items.append(rec)
        if self.strict:
            loc = "%s:%s" % (file, line if line is not None else "row %s" % row_index)
            raise BAD_EXIT[kind]("%s at %s: %s" % (kind, loc, message))

    def sorted_items(self):
        def key(r):
            pos = r["line"] if r["line"] is not None else (r["row_index"] or 0)
            return (r["file"], pos)
        return sorted(self.items, key=key)

    def write(self, path):
        if not self.items or not path:
            return
        try:
            d = os.path.dirname(path)
            if d and not os.path.isdir(d):
                os.makedirs(d, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                for r in self.sorted_items():
                    f.write(json.dumps(r, ensure_ascii=False, sort_keys=True,
                                       default=str) + "\n")
        except OSError as ex:
            raise IOErr("cannot write bad records %r: %s" % (path, ex))


class RowFail(Exception):
    def __init__(self, kind, message, context):
        Exception.__init__(self, message)
        self.kind, self.message, self.context = kind, message, context


# ---------------------------- file discovery ------------------------------

def ext_format(path):
    """Return (format, gz) from the extension, or (None, gz) if ambiguous."""
    low = os.path.basename(path).lower()
    if low.endswith(".csv.gz"):
        return "csv", True
    if low.endswith(".tsv.gz"):
        return "tsv", True
    if low.endswith(".csv"):
        return "csv", False
    if low.endswith(".tsv"):
        return "tsv", False
    if low.endswith(".parquet"):
        return "parquet", False
    if low.endswith(".gz"):
        return None, True
    return None, False


def has_no_ext(path):
    return "." not in os.path.basename(path).lstrip(".")


def dir_files(d, recursive, forced):
    out = []
    if recursive:
        for root, dirs, files in os.walk(d):
            dirs[:] = sorted(x for x in dirs if not x.startswith("."))
            for fn in files:
                out.append(os.path.join(root, fn))
    else:
        try:
            names = os.listdir(d)
        except OSError as ex:
            raise IOErr("cannot list directory %r: %s" % (d, ex))
        out = [os.path.join(d, n) for n in names if os.path.isfile(os.path.join(d, n))]
    keep = []
    for p in out:
        if os.path.basename(p).startswith("."):
            continue
        fmt, _ = ext_format(p)
        if fmt is not None or (forced != "auto" and has_no_ext(p)):
            keep.append(p)
    return keep


def discover(inputs, recursive, forced):
    found = {}
    for inp in inputs:
        if os.path.isdir(inp):
            paths = dir_files(inp, recursive, forced)
        elif os.path.isfile(inp):
            paths = [inp]
        elif GLOB_CHARS.search(inp):
            matches = sorted(glob.glob(inp, recursive=recursive))
            if not matches:
                raise IOErr("input pattern %r matched no files" % inp)
            paths = []
            for m in matches:
                if os.path.isdir(m):
                    paths.extend(dir_files(m, recursive, forced))
                elif os.path.isfile(m):
                    paths.append(m)
        else:
            raise IOErr("input %r does not exist" % inp)
        for p in paths:
            key = os.path.normcase(os.path.realpath(p))
            norm = os.path.normpath(p)
            if key not in found or norm < found[key]:
                found[key] = norm
    files = sorted(set(found.values()))
    if not files:
        raise IOErr("no input files found")
    return files


def sniff_text_format(first_line):
    if "\t" in first_line and "," not in first_line:
        return "tsv"
    return "csv"


def resolve_format(path, forced):
    fmt, gz = ext_format(path)
    if fmt is not None:
        return fmt, gz
    try:
        with open(phys(path), "rb") as f:
            head = f.read(4)
    except OSError as ex:
        raise IOErr("cannot read %r: %s" % (path, ex))
    if head[:2] == b"\x1f\x8b":
        gz = True
    if forced in ("csv", "tsv", "parquet"):
        return forced, gz
    if head == b"PAR1":
        return "parquet", False
    try:
        if gz:
            with gzip.open(phys(path), "rt", encoding="utf-8-sig", newline="") as f:
                first = f.readline()
        else:
            with open(phys(path), "r", encoding="utf-8-sig", newline="") as f:
                first = f.readline()
    except (OSError, UnicodeDecodeError, EOFError, zlib.error) as ex:
        raise IOErr("cannot read %r: %s" % (path, ex))
    return sniff_text_format(first), gz


# ---------------------------- readers -------------------------------------

PHYS = {}        # canonical path -> physical path to actually read (resume cache)
FILE_STATS = {}  # canonical path -> {"format", "rows_read"}


def canon(path):
    return os.path.abspath(path)


def phys(path):
    return PHYS.get(canon(path), path)


def note_file(path, fmt, n):
    FILE_STATS[canon(path)] = {"format": fmt, "rows_read": n}


class TextFile:
    def __init__(self, path, header, records):
        self.path, self.header, self.records = path, header, records


class ParquetFile:
    def __init__(self, path, table):
        self.path, self.table = path, table
        self.header = list(table.column_names)


def read_text(path, fmt, gz):
    delim = "\t" if fmt == "tsv" else ","
    records = []
    try:
        if gz:
            f = gzip.open(phys(path), "rt", encoding="utf-8-sig", newline="")
        else:
            f = open(phys(path), "r", encoding="utf-8-sig", newline="")
        with f:
            reader = csv.reader(f, delimiter=delim, quotechar='"', doublequote=True)
            header = None
            prev = 0
            for r in reader:
                start = prev + 1
                prev = reader.line_num
                if header is None:
                    if not r:
                        continue
                    header = r
                    continue
                if not r or (len(r) == 1 and r[0].strip() == "" and len(header) > 1):
                    continue
                records.append((start, r))
    except (OSError, UnicodeDecodeError, csv.Error, EOFError, zlib.error) as ex:
        raise IOErr("cannot read %s %r: %s" % (fmt.upper(), path, ex))
    if header is None:
        raise IOErr("file %r is empty (missing header)" % path)
    header = [h.strip() for h in header]
    if len(set(header)) != len(header):
        raise IOErr("duplicate column names in header of %r" % path)
    note_file(path, fmt, len(records))
    return TextFile(path, header, records)


def read_parquet(path):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise IOErr("parquet support requires pyarrow")
    try:
        table = pq.read_table(phys(path))
    except Exception as ex:
        raise IOErr("cannot read Parquet %r: %s" % (path, ex))
    names = list(table.column_names)
    if len(set(names)) != len(names):
        raise IOErr("duplicate column names in %r" % path)
    note_file(path, "parquet", table.num_rows)
    return ParquetFile(path, table)


# ---------------------------- conversion ----------------------------------

def is_null_marker(raw, nulls):
    return raw in nulls or raw.strip() in nulls


def convert_text(raw, typ, col, nulls, tz, fmt):
    if is_null_marker(raw, nulls):
        return None
    s = raw.strip()
    if s == "":
        return None
    if typ == STR:
        return raw
    if typ in NUMERIC and s.lower() == "nan":
        return None
    try:
        if typ == FLOAT:
            return parse_float(s)
        if typ == INT:
            if not INT_RE.match(s):
                raise ValueError(s)
            return int(s)
        if typ == BOOL:
            if s.lower() not in ("true", "false"):
                raise ValueError(s)
            return s.lower() == "true"
        if typ == TS:
            return parse_ts(s, tz, fmt)
    except (ValueError, OverflowError):
        kind = "TIMESTAMP_PARSE_ERROR" if typ == TS else "PARSE_TYPE_MISMATCH"
        raise RowFail(kind, "invalid %s value %r in column %r" % (typ, raw, col),
                      {"column": col, "value": raw, "expected_type": typ})
    return raw


def arrow_kind(t):
    import pyarrow as pa
    if pa.types.is_dictionary(t):
        return arrow_kind(t.value_type)
    if pa.types.is_boolean(t):
        return BOOL
    if pa.types.is_integer(t):
        return INT
    if pa.types.is_floating(t) or pa.types.is_decimal(t):
        return FLOAT
    if pa.types.is_string(t) or pa.types.is_large_string(t) or \
            pa.types.is_binary(t) or pa.types.is_large_binary(t):
        return STR
    if pa.types.is_timestamp(t):
        return TS
    if pa.types.is_null(t):
        return "null"
    return None


MISMATCH = object()
TS_DIV = {"s": 1, "ms": 1000, "us": 1000000, "ns": 1000000000}


def parquet_column(col, typ, nulls, tz):
    """Return list of python values (or MISMATCH sentinels / RowFail)."""
    import pyarrow as pa
    t = col.type
    if pa.types.is_dictionary(t):
        col = pa.chunked_array([c.dictionary_decode() for c in col.chunks],
                               type=t.value_type)
        t = t.value_type
    kind = arrow_kind(t)
    n = len(col)
    if kind == "null":
        return [None] * n, str(t)
    ok = kind == typ or (typ == FLOAT and kind == INT)
    if not ok:
        return [None if v is None else MISMATCH for v in col.to_pylist()], str(t)
    if kind == TS:
        unit = t.unit
        naive = t.tz is None
        raw = col.cast(pa.int64()).to_pylist()
        out = []
        div = TS_DIV[unit]
        naive_epoch = datetime(1970, 1, 1)
        for v in raw:
            if v is None:
                out.append(None)
                continue
            secs, rem = divmod(v, div)
            micro = rem * 1000000 // div
            try:
                if naive:
                    dt = (naive_epoch + timedelta(seconds=secs, microseconds=micro))
                    dt = dt.replace(tzinfo=tz).astimezone(timezone.utc)
                else:
                    dt = EPOCH + timedelta(seconds=secs, microseconds=micro)
            except (OverflowError, ValueError):
                dt = MISMATCH
            out.append(dt)
        return out, str(t)
    vals = col.to_pylist()
    out = []
    for v in vals:
        if v is None:
            out.append(None)
        elif typ == FLOAT:
            fv = float(v)
            if math.isnan(fv):
                out.append(None)
            elif not math.isfinite(fv):
                out.append(MISMATCH)
            else:
                out.append(fv)
        elif typ == STR:
            if isinstance(v, bytes):
                try:
                    v = v.decode("utf-8")
                except UnicodeDecodeError:
                    out.append(MISMATCH)
                    continue
            out.append(None if is_null_marker(v, nulls) else v)
        else:
            out.append(v)
    return out, str(t)


# ---------------------------- loading -------------------------------------

def infer_type(values, nulls, tz, fmt):
    vals = [v.strip() for v in values if not is_null_marker(v, nulls) and v.strip() != ""]
    if not vals:
        return STR
    if all(INT_RE.match(v) for v in vals):
        return INT
    if all(FLOAT_RE.match(v) or v.lower() == "nan" for v in vals):
        return FLOAT
    if all(v.lower() in ("true", "false") for v in vals):
        return BOOL
    if all(TSLIKE_RE.match(v) for v in vals):
        try:
            for v in vals:
                parse_ts(v, tz, fmt)
            return TS
        except Exception:
            pass
    return STR


def load_inputs(files, forced, nulls, tz, fmt, types, bad, referenced):
    """Load all files; returns (schema, rows) where rows are (meta, dict)."""
    loaded = []
    for path in files:
        ffmt, gz = resolve_format(path, forced)
        if ffmt == "parquet":
            loaded.append(read_parquet(path))
        else:
            loaded.append(read_text(path, ffmt, gz))

    # Build effective schema
    if types is not None:
        schema = dict(types)
    else:
        schema = dict(REQUIRED)
        extras = []
        for lf in loaded:
            for h in lf.header:
                if h not in schema and h not in extras:
                    extras.append(h)
        for h in extras:
            text_vals = []
            in_text = False
            pq_kind = None
            for lf in loaded:
                if h not in lf.header:
                    continue
                if isinstance(lf, TextFile):
                    in_text = True
                    idx = lf.header.index(h)
                    text_vals.extend(r[idx] for _, r in lf.records if idx < len(r))
                elif pq_kind is None:
                    k = arrow_kind(lf.table.schema.field(h).type)
                    pq_kind = k if k in TYPES else STR
            schema[h] = infer_type(text_vals, nulls, tz, fmt) if in_text else (pq_kind or STR)

    cols = list(schema)
    rows = []
    for lf in loaded:
        missing = [c for c in cols if c not in lf.header]
        if bad.strict:
            miss_ref = [c for c in missing if c in referenced]
            if miss_ref:
                bad.items.append({
                    "file": lf.path, "line": 1 if isinstance(lf, TextFile) else None,
                    "row_index": None, "error_type": "MISSING_REQUIRED_FIELD",
                    "error": "MISSING_REQUIRED_FIELD",
                    "message": "missing column(s): %s" % ", ".join(miss_ref),
                    "context": {"columns": miss_ref}})
                raise TypeErr("file %r is missing required column(s): %s"
                              % (lf.path, ", ".join(miss_ref)))
        if isinstance(lf, TextFile):
            idx = {h: i for i, h in enumerate(lf.header)}
            width = len(lf.header)
            for lineno, r in lf.records:
                if len(r) < width and all(h not in schema for h in lf.header[len(r):]):
                    r = list(r) + [""] * (width - len(r))
                if len(r) < width:
                    bad.add(lf.path, lineno, "MISSING_REQUIRED_FIELD",
                            "line has %d fields, expected %d" % (len(r), width),
                            {"fields": len(r), "expected_fields": width, "raw": r})
                    continue
                if len(r) > width:
                    bad.add(lf.path, lineno, "PARSE_TYPE_MISMATCH",
                            "line has %d fields, expected %d" % (len(r), width),
                            {"fields": len(r), "expected_fields": width, "raw": r})
                    continue
                rec = {}
                try:
                    for c in cols:
                        if c in idx:
                            rec[c] = convert_text(r[idx[c]], schema[c], c, nulls, tz, fmt)
                        else:
                            rec[c] = None
                except RowFail as rf:
                    ctx = dict(rf.context)
                    ctx["raw"] = dict(zip(lf.header, r))
                    bad.add(lf.path, lineno, rf.kind, rf.message, ctx)
                    continue
                rows.append(((lf.path, lineno, None), rec))
        else:
            n = lf.table.num_rows
            colvals = {}
            coltypes = {}
            for c in cols:
                if c in lf.header:
                    colvals[c], coltypes[c] = parquet_column(
                        lf.table.column(c), schema[c], nulls, tz)
            for i in range(n):
                rec = {}
                fail = None
                for c in cols:
                    if c not in colvals:
                        rec[c] = None
                        continue
                    v = colvals[c][i]
                    if v is MISMATCH:
                        fail = c
                        break
                    rec[c] = v
                if fail is not None:
                    bad.add(lf.path, None, "PARQUET_TYPE_MISMATCH",
                            "column %r has parquet type %s, expected %s"
                            % (fail, coltypes[fail], schema[fail]),
                            {"column": fail, "parquet_type": coltypes[fail],
                             "expected_type": schema[fail]}, row_index=i)
                    continue
                rows.append(((lf.path, None, i), rec))
    return schema, rows



# --------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------

def osum(vals):
    """Order-independent sum: exact for ints, correctly rounded for floats."""
    if all(isinstance(v, int) for v in vals):
        return sum(vals)
    return math.fsum(vals)


def compute_agg(fn, col, rows):
    if col is None:
        return len(rows)
    vals = [r.get(col) for r in rows]
    vals = [v for v in vals if v is not None]
    if fn == "count":
        return len(vals)
    if not vals:
        return None
    n = len(vals)
    try:
        if fn == "sum":
            res = osum(vals)
        elif fn == "average":
            res = osum(vals) / n
        elif fn == "min":
            res = min(vals)
        elif fn == "max":
            res = max(vals)
        elif fn == "median":
            s = sorted(vals)
            mid = n // 2
            if n % 2:
                res = s[mid]
            else:
                res = (s[mid - 1] + s[mid]) / 2
        elif fn in ("var", "std"):
            mean = osum(vals) / n
            var = math.fsum((v - mean) ** 2 for v in vals) / n
            res = math.sqrt(var) if fn == "std" else var
        else:
            raise RuntimeErr("unknown aggregate %s" % fn)
    except OverflowError:
        raise RuntimeErr("numeric overflow in aggregate")
    return check_finite(res)


def sort_key_value(v):
    if v is None:
        return (0, 0)
    if isinstance(v, bool):
        return (1, int(v))
    if isinstance(v, (int, float)):
        return (2, v)
    if isinstance(v, datetime):
        return (3, v.timestamp())
    return (4, v)


def json_value(v):
    if isinstance(v, datetime):
        return fmt_ts(v)
    return v


def eval_row(steps, r):
    """Run pre-stage steps on one row; returns the row or None if filtered."""
    r = dict(r)
    for step in steps:
        if step[0] == "filter":
            if evaluate(step[1], r) is not True:
                return None
        else:
            e, name = step[1], step[2]
            decl = step[3] if step[0] == "calc" else None
            try:
                r[name] = coerce_decl(evaluate(e, r), decl)
            except RuntimeErr as ex:
                raise RowFail("RUNTIME_ERROR", str(ex), {"field": name})
            except TypeError as ex:
                raise RowFail("TYPE_ERROR", str(ex), {"field": name})
    return r


def run(prog, schema, rows, bad=None):
    check_program(prog, schema)
    if bad is None:
        bad = BadRecords(True)
    kept = []
    for meta, r in rows:
        try:
            out = eval_row(prog.exec_steps, r)
        except RowFail as rf:
            ctx = dict(rf.context)
            ctx["row"] = {k: json_value(v) for k, v in r.items()}
            bad.add(meta[0], meta[1], rf.kind, rf.message, ctx, row_index=meta[2])
            continue
        except RuntimeErr as ex:
            ctx = {"row": {k: json_value(v) for k, v in r.items()}}
            bad.add(meta[0], meta[1], "RUNTIME_ERROR", str(ex), ctx, row_index=meta[2])
            continue
        if out is not None:
            kept.append((meta, out))
    rows = []
    for meta, r in kept:
        if prog.window is not None and prog.null_ts_bad and r.get("timestamp") is None:
            bad.add(meta[0], meta[1], "MISSING_REQUIRED_FIELD",
                    "row has null timestamp after join projection and cannot be windowed",
                    {"field": "timestamp",
                     "row": {k: json_value(v) for k, v in r.items()}}, row_index=meta[2])
            continue
        rows.append(r)

    aggs_sorted = sorted(prog.aggs, key=lambda a: a[2])
    post_names = sorted(n for n, _, _ in prog.post_calcs)

    def agg_obj(group_rows):
        return [(alias, compute_agg(fn, col, group_rows)) for fn, col, alias in aggs_sorted]

    def apply_post(recs):
        for name, e, decl in prog.post_calcs:
            vals = [coerce_decl(evaluate(e, recs[i], (recs, i)), decl)
                    for i in range(len(recs))]
            for rec, v in zip(recs, vals):
                rec[name] = v

    gb = prog.group_by or []
    if not gb and prog.window is None:
        rec = dict(agg_obj(rows))
        apply_post([rec])
        keys = [a[2] for a in aggs_sorted] + post_names
        return {k: json_value(rec[k]) for k in keys}

    buckets = {}
    width = prog.window
    for r in rows:
        key = []
        if width is not None:
            ts = r.get("timestamp")
            if ts is None:
                continue
            secs = (ts - EPOCH) // timedelta(seconds=1)
            key.append(secs - (secs % width))
        for c in gb:
            key.append(r.get(c))
        key = tuple(key)
        buckets.setdefault(key, []).append(r)

    def bkey(k):
        return tuple(sort_key_value(v) for v in k)

    recs = []
    keys = []
    if width is not None:
        keys += ["window_start", "window_end"]
    keys += list(gb) + [a[2] for a in aggs_sorted] + post_names
    for key in sorted(buckets, key=bkey):
        rec = {}
        i = 0
        if width is not None:
            start = EPOCH + timedelta(seconds=key[0])
            rec["window_start"] = start
            rec["window_end"] = start + timedelta(seconds=width)
            i = 1
        for c, v in zip(gb, key[i:]):
            rec[c] = v
        rec.update(agg_obj(buckets[key]))
        recs.append(rec)
    apply_post(recs)
    return [{k: json_value(rec[k]) for k in keys} for rec in recs]


# --------------------------------------------------------------------------
# Ingest config
# --------------------------------------------------------------------------

SOURCE_KEYS = {"name", "inputs", "recursive", "format", "schema", "precedence", "tz",
               "nulls", "mapping", "required", "timestamp_format", "timestamp-format"}
MAPPING_KEYS = {"rename", "cast", "defaults", "drop"}


class Source:
    pass


def read_ingest_config(path):
    if not os.path.exists(path):
        raise ConfigErr("ingest config %r not found" % path)
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as ex:
        raise IOErr("cannot read ingest config %r: %s" % (path, ex))
    data = None
    is_json = path.lower().endswith(".json")
    try:
        data = json.loads(text)
    except ValueError as ex:
        if is_json:
            raise ConfigErr("malformed JSON ingest config: %s" % ex)
        try:
            import yaml
        except ImportError:
            raise ConfigErr("YAML ingest config requires PyYAML")
        try:
            data = yaml.safe_load(text)
        except Exception as ex2:
            raise ConfigErr("malformed YAML ingest config: %s" % str(ex2).replace("\n", " "))
    return data


def _str_list(v, what, allow_str=True):
    if allow_str and isinstance(v, str):
        return [v]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ConfigErr("%s must be a list of strings" % what)
    return list(v)


def validate_config(data, prog, cli):
    if not isinstance(data, dict):
        raise ConfigErr("ingest config must be a mapping with a 'sources' list")
    srcs = data.get("sources")
    if not isinstance(srcs, list) or not srcs:
        raise ConfigErr("ingest config must define a non-empty 'sources' list")
    out = {}
    order = []
    for i, sd in enumerate(srcs):
        if not isinstance(sd, dict):
            raise ConfigErr("source #%d must be a mapping" % (i + 1))
        name = sd.get("name")
        if not isinstance(name, str) or not IDENT_RE.match(name):
            raise ConfigErr("source #%d has an invalid or missing name" % (i + 1))
        if name in out:
            raise ConfigErr("duplicate source name %r" % name)
        unknown = set(sd) - SOURCE_KEYS
        if unknown:
            raise ConfigErr("source %r has unknown key(s): %s" % (name, ", ".join(sorted(unknown))))
        s = Source()
        s.name = name
        if "inputs" not in sd:
            raise ConfigErr("source %r has no inputs" % name)
        s.inputs = _str_list(sd["inputs"], "source %r inputs" % name)
        if not s.inputs:
            raise ConfigErr("source %r has no inputs" % name)
        rec = sd.get("recursive", cli["recursive"])
        if not isinstance(rec, bool):
            raise ConfigErr("source %r: recursive must be a boolean" % name)
        s.recursive = rec
        fmt = sd.get("format", cli["format"])
        if not isinstance(fmt, str) or fmt.lower() not in ("auto", "csv", "tsv", "parquet"):
            raise ConfigErr("source %r: invalid format %r" % (name, fmt))
        s.format = fmt.lower()
        prec = sd.get("precedence", 0)
        if isinstance(prec, bool) or not isinstance(prec, (int, float)):
            raise ConfigErr("source %r: precedence must be a number" % name)
        s.precedence = prec
        if "tz" in sd and sd["tz"] is not None:
            if not isinstance(sd["tz"], str):
                raise ConfigErr("source %r: tz must be a string" % name)
            try:
                s.tz = get_tz(sd["tz"])
            except IOErr:
                raise ConfigErr("source %r: unknown timezone %r" % (name, sd["tz"]))
        else:
            s.tz = cli["tz"]
        tsf = sd.get("timestamp_format", sd.get("timestamp-format", cli["timestamp_format"]))
        if tsf is not None and not isinstance(tsf, str):
            raise ConfigErr("source %r: timestamp_format must be a string" % name)
        s.ts_fmt = tsf
        if "nulls" in sd and sd["nulls"] is not None:
            nl = sd["nulls"]
            if isinstance(nl, str):
                nl = nl.split(",")
            s.nulls = set(_str_list(nl, "source %r nulls" % name, False))
        else:
            s.nulls = cli["nulls"]
        mp = sd.get("mapping") or {}
        if not isinstance(mp, dict):
            raise ConfigErr("source %r: mapping must be a mapping" % name)
        bad_keys = set(mp) - MAPPING_KEYS
        if bad_keys:
            raise ConfigErr("source %r: unknown mapping directive(s): %s"
                            % (name, ", ".join(sorted(bad_keys))))
        s.drop = _str_list(mp.get("drop") or [], "source %r mapping.drop" % name)
        ren = mp.get("rename") or {}
        if not isinstance(ren, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                for k, v in ren.items()):
            raise ConfigErr("source %r: mapping.rename must map strings to strings" % name)
        if len(set(ren.values())) != len(ren):
            raise ConfigErr("source %r: mapping.rename has conflicting targets" % name)
        s.rename = dict(ren)
        cast = mp.get("cast") or {}
        if not isinstance(cast, dict):
            raise ConfigErr("source %r: mapping.cast must be a mapping" % name)
        for k, v in cast.items():
            if not isinstance(k, str) or not isinstance(v, str) or v not in TYPES:
                raise ConfigErr("source %r: cannot cast %r to unknown type %r" % (name, k, v))
        s.cast = dict(cast)
        dft = mp.get("defaults") or {}
        if not isinstance(dft, dict):
            raise ConfigErr("source %r: mapping.defaults must be a mapping" % name)
        for k, v in dft.items():
            if not isinstance(k, str) or isinstance(v, (list, dict)):
                raise ConfigErr("source %r: invalid default for %r" % (name, k))
        s.defaults = dict(dft)
        s.required = _str_list(sd.get("required") or [], "source %r required" % name)
        sch = sd.get("schema")
        if sch is not None:
            if not isinstance(sch, str) or sch not in prog.schemas:
                raise ConfigErr("source %r references unknown schema %r" % (name, sch))
            flat, calc_order = resolve_schema(prog.schemas, sch)
            s.types = {k: v[0] for k, v in flat.items() if v[1] is None}
            s.calcs = [(k, flat[k][1], flat[k][0]) for k in calc_order]
        else:
            s.types = None
            s.calcs = []
        s.files = []
        out[name] = s
        order.append(s)
    return out


def expand_source(src, base_dir):
    found = set()
    for inp in src.inputs:
        cands = [inp]
        if not os.path.isabs(inp) and base_dir and os.path.abspath(base_dir) != os.getcwd():
            cands.append(os.path.join(base_dir, inp))
        paths = []
        for c in cands:
            if os.path.isdir(c):
                paths = dir_files(c, src.recursive, src.format)
            elif os.path.isfile(c):
                paths = [c]
            elif GLOB_CHARS.search(c):
                paths = []
                for m in sorted(glob.glob(c, recursive=src.recursive or "**" in c)):
                    if os.path.isdir(m):
                        paths.extend(dir_files(m, src.recursive, src.format))
                    elif os.path.isfile(m):
                        paths.append(m)
            else:
                continue
            if paths:
                break
        else:
            if not GLOB_CHARS.search(inp):
                raise IOErr("source %r input %r does not exist" % (src.name, inp))
        for p in paths:
            found.add(os.path.abspath(p))
    return found


def assign_files(sources, base_dir):
    owners = {}
    for s in sources.values():
        for f in expand_source(s, base_dir):
            owners.setdefault(f, []).append(s)
    for f, cands in owners.items():
        best = min(c.precedence for c in cands)
        top = [c for c in cands if c.precedence == best]
        if len(top) > 1:
            raise ConfigErr("file %r matches sources %s with equal precedence %s"
                            % (f, ", ".join(sorted(c.name for c in top)), best))
        top[0].files.append(f)
    for s in sources.values():
        s.files.sort()


# ---------------------------- per-source loading ---------------------------

def py_type_ok(v, typ):
    if typ == STR:
        return isinstance(v, str)
    if typ == BOOL:
        return isinstance(v, bool)
    if typ == INT:
        return isinstance(v, int) and not isinstance(v, bool)
    if typ == FLOAT:
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if typ == TS:
        return isinstance(v, datetime)
    return False


def explicit_cast(v, typ, col, src):
    if v is None:
        return None
    if isinstance(v, str) and typ != STR:
        return convert_text(v, typ, col, src.nulls, src.tz, src.ts_fmt)
    if py_type_ok(v, typ):
        return float(v) if typ == FLOAT else v
    try:
        saved = CAST_TZ[0], CAST_TZ[1]
        CAST_TZ[0], CAST_TZ[1] = src.tz, src.ts_fmt
        try:
            return do_cast(v, typ)
        finally:
            CAST_TZ[0], CAST_TZ[1] = saved
    except RuntimeErr:
        raise RowFail("TIMESTAMP_PARSE_ERROR" if typ == TS else "PARSE_TYPE_MISMATCH",
                      "cannot cast %r in column %r to %s" % (v, col, typ),
                      {"column": col, "value": json_value(v), "expected_type": typ})


def conform(v, typ, col, src, parquet):
    if v is None:
        return None
    if isinstance(v, float) and math.isnan(v):
        return None
    if py_type_ok(v, typ):
        return float(v) if typ == FLOAT else v
    if isinstance(v, str):
        return convert_text(v, typ, col, src.nulls, src.tz, src.ts_fmt)
    kind = "PARQUET_TYPE_MISMATCH" if parquet else "PARSE_TYPE_MISMATCH"
    raise RowFail(kind, "value %r in column %r does not conform to %s" % (json_value(v), col, typ),
                  {"column": col, "value": json_value(v), "expected_type": typ})


def raw_rows_of_file(path, src, bad):
    ffmt, gz = resolve_format(path, src.format)
    out = []
    if ffmt == "parquet":
        lf = read_parquet(path)
        cols = {}
        for c in lf.header:
            col = lf.table.column(c)
            k = arrow_kind(col.type)
            if k in TYPES:
                vals, _ = parquet_column(col, k, src.nulls, src.tz)
            elif k == "null":
                vals = [None] * lf.table.num_rows
            else:
                vals = [MISMATCH if v is not None else None for v in col.to_pylist()]
            cols[c] = vals
        for i in range(lf.table.num_rows):
            rec = {}
            fail = None
            for c in lf.header:
                v = cols[c][i]
                if v is MISMATCH:
                    fail = c
                    break
                rec[c] = v
            if fail is not None:
                bad.add(path, None, "PARQUET_TYPE_MISMATCH",
                        "column %r has an unsupported parquet value" % fail,
                        {"column": fail}, row_index=i)
                continue
            out.append(((path, None, i), rec, True))
        return out
    lf = read_text(path, ffmt, gz)
    width = len(lf.header)
    for lineno, r in lf.records:
        if len(r) != width:
            kind = "MISSING_REQUIRED_FIELD" if len(r) < width else "PARSE_TYPE_MISMATCH"
            bad.add(path, lineno, kind, "line has %d fields, expected %d" % (len(r), width),
                    {"fields": len(r), "expected_fields": width, "raw": r})
            continue
        rec = {}
        for h, v in zip(lf.header, r):
            rec[h] = None if (is_null_marker(v, src.nulls) or v.strip() == "") else v
        out.append(((path, lineno, None), rec, False))
    return out


def ingest_source(src, bad):
    """Return (env, rows) for a configured source; rows are (meta, dict)."""
    raws = []
    for path in src.files:
        raws.extend(raw_rows_of_file(path, src, bad))
    mapped = []
    for meta, rec, is_pq in raws:
        try:
            for c in src.drop:
                rec.pop(c, None)
            if src.rename:
                new = {}
                for k, v in rec.items():
                    new[src.rename.get(k, k)] = v
                rec = new
            for c, t in src.cast.items():
                if c in rec:
                    rec[c] = explicit_cast(rec[c], t, c, src)
            for c, v in src.defaults.items():
                if rec.get(c) is None:
                    rec[c] = v
        except RowFail as rf:
            ctx = dict(rf.context)
            ctx["row"] = {k: json_value(v) for k, v in rec.items()}
            bad.add(meta[0], meta[1], rf.kind, rf.message, ctx, row_index=meta[2])
            continue
        mapped.append((meta, rec, is_pq))

    if src.types is not None:
        types = dict(src.types)
    else:
        types = dict(REQUIRED)
        for _, rec, _ in mapped:
            for k in rec:
                if k not in types:
                    types[k] = None
        for k in [k for k, v in types.items() if v is None]:
            vals = [rec.get(k) for _, rec, _ in mapped if rec.get(k) is not None]
            strs = [v for v in vals if isinstance(v, str)]
            if vals and len(strs) == len(vals):
                types[k] = infer_type(strs, src.nulls, src.tz, src.ts_fmt)
            elif vals:
                v0 = next(v for v in vals if not isinstance(v, str))
                types[k] = next((t for t in (BOOL, INT, FLOAT, TS, STR) if py_type_ok(v0, t)), STR)
            else:
                types[k] = STR

    env = dict(types)
    calc_steps = [("calc", e, n, t, "schema") for n, e, t in src.calcs]
    for n, e, t in src.calcs:
        t2 = typecheck(e, env, {"unknown_dsl": True})
        check_calc_type(n, t, t2)
        env[n] = t

    rows = []
    for meta, rec, is_pq in mapped:
        try:
            out = {}
            for c, t in types.items():
                out[c] = conform(rec.get(c), t, c, src, is_pq)
            for c in src.required:
                v = out[c] if c in out else rec.get(c)
                if v is None:
                    raise RowFail("MISSING_REQUIRED_FIELD", "required field %r is null or missing" % c,
                                  {"field": c})
            if calc_steps:
                out = eval_row(calc_steps, out)
        except RowFail as rf:
            ctx = dict(rf.context)
            ctx["row"] = {k: json_value(v) for k, v in rec.items()}
            bad.add(meta[0], meta[1], rf.kind, rf.message, ctx, row_index=meta[2])
            continue
        except RuntimeErr as ex:
            bad.add(meta[0], meta[1], "RUNTIME_ERROR", str(ex), {}, row_index=meta[2])
            continue
        rows.append((meta, out))
    return env, rows


# ---------------------------- joins ----------------------------------------

def check_steps(steps, env):
    env = dict(env)
    for step in steps:
        if step[0] == "filter":
            t = typecheck(step[1], env)
            if t != BOOL:
                raise TypeErr("filter expression must be boolean, got %s" % t)
        elif step[0] == "apply":
            env[step[2]] = typecheck(step[1], env)
        else:
            e, name, decl = step[1], step[2], step[3]
            if name in env:
                raise DSLError("calc %r collides with existing field" % name)
            if has_window_fn(e):
                raise DSLError("lag/lead only allowed in @stage(post_agg) calcs")
            check_calc_type(name, decl, typecheck(e, env))
            env[name] = decl
    return env


def join_env(L, lenv, R, renv):
    """Return (combined env, mapping name->(side, col), ambiguous set)."""
    env, where = {}, {}
    amb = set(lenv) & set(renv)
    for side, alias, e in ((0, L, lenv), (1, R, renv)):
        for c, t in e.items():
            env["%s.%s" % (alias, c)] = t
            where["%s.%s" % (alias, c)] = (side, c)
            if c not in amb:
                env[c] = t
                where[c] = (side, c)
    return env, where, amb


def check_ambiguous(e, amb, what):
    for c in expr_cols(e):
        if c in amb:
            raise DSLError("ambiguous column %r in %s; qualify it with a source alias" % (c, what))


def plan_join(j, envs, is_first):
    L, R = j["left"], j["right"]
    if is_first and L == "_":
        raise DSLError("the first join must combine two named sources")
    for a in (L, R):
        if a not in envs:
            raise DSLError("join references unknown alias %r" % a)
    if L == R:
        raise DSLError("cannot join alias %r with itself" % L)
    lenv, renv = envs[L], envs[R]
    env, where, amb = join_env(L, lenv, R, renv)
    check_ambiguous(j["on"], amb, "join condition")
    t = typecheck(j["on"], env)
    if t != BOOL:
        raise TypeErr("join condition must be boolean, got %s" % t)
    if j["within"] is not None:
        if lenv.get("timestamp") != TS or renv.get("timestamp") != TS:
            raise DSLError("within requires a timestamp on both sides of the join")
    out = {}
    items = list(j["project"])
    for e, name in items:
        check_ambiguous(e, amb, "project")
        if has_window_fn(e):
            raise DSLError("lag/lead not allowed in project")
        out[name] = typecheck(e, env)
    if "timestamp" not in out:
        lt, rt = lenv.get("timestamp") == TS, renv.get("timestamp") == TS
        if lt and rt:
            raise TypeErr("ambiguous timestamp after join; project a 'timestamp' column")
        if lt or rt:
            items.append((Col("%s.timestamp" % (L if lt else R)), "timestamp"))
            out["timestamp"] = TS
        else:
            raise TypeErr("missing timestamp after join projection")
    elif out["timestamp"] != TS:
        raise TypeErr("projected 'timestamp' must be a timestamp, got %s" % out["timestamp"])
    j["items"] = items
    j["where"] = where
    envs["_"] = out
    if j["as"]:
        if j["as"] in envs and j["as"] != "_":
            raise DSLError("join alias %r already defined" % j["as"])
        envs[j["as"]] = out
    return out


def conjuncts(e):
    if isinstance(e, Bin) and e.op == "&":
        return conjuncts(e.left) + conjuncts(e.right)
    return [e]


def side_dict(alias, row, cols, where, side):
    d = {}
    for c in cols:
        v = row.get(c) if row is not None else None
        d["%s.%s" % (alias, c)] = v
        if where.get(c) == (side, c):
            d[c] = v
    return d


def exec_join(j, rels, envs_l, envs_r, bad):
    L, R = j["left"], j["right"]
    lrows, rrows = rels[L], rels[R]
    where = j["where"]
    lcols, rcols = list(envs_l), list(envs_r)
    ld = [side_dict(L, r, lcols, where, 0) for _, r in lrows]
    rd = [side_dict(R, r, rcols, where, 1) for _, r in rrows]
    lnull = side_dict(L, None, lcols, where, 0)
    rnull = side_dict(R, None, rcols, where, 1)

    def side_of(e):
        sides = {where[c][0] for c in expr_cols(e) if c in where}
        return sides

    lkeys, rkeys = [], []
    for c in conjuncts(j["on"]):
        if isinstance(c, Bin) and c.op == "==":
            sl, sr = side_of(c.left), side_of(c.right)
            if sl == {0} and sr == {1}:
                lkeys.append(c.left)
                rkeys.append(c.right)
            elif sl == {1} and sr == {0}:
                lkeys.append(c.right)
                rkeys.append(c.left)
    within = j["within"]
    lts = "%s.timestamp" % L
    rts = "%s.timestamp" % R

    def match(a, b):
        row = dict(a)
        row.update(b)
        if evaluate(j["on"], row) is not True:
            return None
        if within is not None:
            t1, t2 = a.get(lts), b.get(rts)
            if t1 is None or t2 is None:
                return None
            if abs((t1 - t2).total_seconds()) > within:
                return None
        return row

    index = None
    if lkeys:
        index = {}
        for i, b in enumerate(rd):
            k = tuple(evaluate(e, b) for e in rkeys)
            if any(v is None for v in k):
                continue
            index.setdefault(k, []).append(i)

    pairs = []
    rmatched = [False] * len(rd)
    for i, a in enumerate(ld):
        if index is not None:
            k = tuple(evaluate(e, a) for e in lkeys)
            cands = [] if any(v is None for v in k) else index.get(k, [])
        else:
            cands = range(len(rd))
        hit = False
        for jx in cands:
            row = match(a, rd[jx])
            if row is not None:
                hit = True
                rmatched[jx] = True
                pairs.append((lrows[i][0], row))
        if not hit and j["type"] in ("left", "full"):
            row = dict(a)
            row.update(rnull)
            pairs.append((lrows[i][0], row))
    if j["type"] in ("right", "full"):
        for jx, b in enumerate(rd):
            if not rmatched[jx]:
                row = dict(lnull)
                row.update(b)
                pairs.append((rrows[jx][0], row))

    out = []
    for meta, row in pairs:
        try:
            rec = {}
            for e, name in j["items"]:
                rec[name] = evaluate(e, row)
        except (RuntimeErr, TypeError) as ex:
            bad.add(meta[0], meta[1], "RUNTIME_ERROR", str(ex), {}, row_index=meta[2])
            continue
        out.append((meta, rec))
    return out


def run_ingest(prog, args, cli, bad):
    data = read_ingest_config(args.ingest_config)
    sources = validate_config(data, prog, cli)
    if prog.sources is not None:
        for name, alias in prog.sources:
            if name not in sources:
                raise ConfigErr("sources block references unknown source %r" % name)
    aliases = {a: n for n, a in (prog.sources or [])}
    for alias, _, _ in prog.withs:
        if alias not in aliases:
            raise DSLError("with block references unknown alias %r" % alias)
    assign_files(sources, os.path.dirname(os.path.abspath(args.ingest_config)))

    loaded = {}

    def load(name):
        if name not in loaded:
            if RUN[0] is not None:
                RUN[0].register(name, sources[name].files)
            loaded[name] = ingest_source(sources[name], bad)
            if RUN[0] is not None:
                RUN[0].note_rows(name, loaded[name][1])
        return loaded[name]

    if prog.sources is None:
        # concatenate all sources into the pipeline schema
        rows = []
        for name in sorted(sources):
            rows.extend(load(name)[1])
        schema = dict(prog.schema_types)
        return run(prog, schema, rows, bad)

    # static planning (types)
    envs = {}
    for name, alias in prog.sources:
        envs[alias] = dict(load(name)[0]) if sources[name].types is None else None
    for name, alias in prog.sources:
        if envs[alias] is None:
            s = sources[name]
            env = dict(s.types)
            for n, e, t in s.calcs:
                env[n] = t
            envs[alias] = env
    with_steps = {}
    for alias, steps, post_agg in prog.withs:
        if post_agg:
            raise TypeErr("post_agg calcs are not allowed inside with %s { ... }" % alias)
        with_steps.setdefault(alias, []).extend(steps)
    for alias, steps in with_steps.items():
        envs[alias] = check_steps(steps, envs[alias])
    plan_envs = dict(envs)
    side_envs = []
    for i, j in enumerate(prog.joins):
        le, re_ = plan_envs.get(j["left"]), plan_envs.get(j["right"])
        plan_join(j, plan_envs, i == 0)
        side_envs.append((le, re_))
    final_env = plan_envs["_"]
    prog.schema_calcs = []
    prog.null_ts_bad = True
    check_program(prog, final_env)

    # execution
    rels = {}
    for name, alias in prog.sources:
        rows = load(name)[1]
        steps = with_steps.get(alias)
        if steps:
            kept = []
            for meta, r in rows:
                try:
                    out = eval_row(steps, r)
                except RowFail as rf:
                    bad.add(meta[0], meta[1], rf.kind, rf.message, dict(rf.context),
                            row_index=meta[2])
                    continue
                except RuntimeErr as ex:
                    bad.add(meta[0], meta[1], "RUNTIME_ERROR", str(ex), {}, row_index=meta[2])
                    continue
                if out is not None:
                    kept.append((meta, out))
            rows = kept
        rels[alias] = rows
    for j, (le, re_) in zip(prog.joins, side_envs):
        res = exec_join(j, rels, le, re_, bad)
        rels["_"] = res
        if j["as"]:
            rels[j["as"]] = res
    return run(prog, final_env, rels["_"], bad)


# --------------------------------------------------------------------------
# Versioning / feature gates
# --------------------------------------------------------------------------

RUNTIME_VERSION = "1.5.0"
SUPPORTED_MAJOR = 1
SUPPORTED_MINOR = 5
VERSION_RE = re.compile(r"mtl_version\s+(\d+)\.(\d+)")


def extract_version(text):
    """Return ((major, minor), text with the header line blanked)."""
    lines = text.split("\n")
    for i, raw in enumerate(lines):
        line = strip_comment(raw).strip()
        if not line:
            continue
        if not re.match(r"mtl_version\b", line):
            raise VersionErr("missing mtl_version header (must be the first non-comment line)")
        m = VERSION_RE.fullmatch(line)
        if not m:
            raise DSLError("invalid mtl_version header: %s" % line)
        major, minor = int(m.group(1)), int(m.group(2))
        if major != SUPPORTED_MAJOR:
            raise VersionErr("unsupported mtl_version %d.%d (runtime supports %d.x)"
                             % (major, minor, SUPPORTED_MAJOR))
        lines[i] = ""
        return (major, minor), "\n".join(lines)
    raise VersionErr("missing mtl_version header")


def walk_expr(e, fn):
    fn(e)
    if isinstance(e, Unary):
        walk_expr(e.expr, fn)
    elif isinstance(e, Bin):
        walk_expr(e.left, fn)
        walk_expr(e.right, fn)
    elif isinstance(e, Call):
        for a in e.args:
            walk_expr(a, fn)
    elif isinstance(e, Cast):
        walk_expr(e.expr, fn)


def program_features(prog):
    """Return list of (minor, description) of features used by the program."""
    feats = []
    exprs = []
    if prog.schemas:
        feats.append((2, "schema blocks"))
        for _, (base, fields) in prog.schemas.items():
            if base is not None:
                feats.append((2, "schema inheritance"))
            for _, _, fe in fields:
                if fe is not None:
                    exprs.append(fe)
    if prog.params:
        feats.append((2, "params block"))
    if isinstance(prog.window, tuple) or getattr(prog, "window_param", False):
        feats.append((2, "param() window"))

    def add_steps(steps):
        for st in steps:
            if st[0] == "calc":
                feats.append((2, "calc"))
            exprs.append(st[1])

    add_steps(prog.steps)
    if prog.post_calcs:
        feats.append((2, "post_agg calc"))
    for _, e, _ in prog.post_calcs:
        exprs.append(e)
    for fn, col, _ in prog.aggs or []:
        if fn == "count" and col is not None:
            feats.append((3, "count(column)"))
    if prog.sources is not None:
        feats.append((4, "sources block"))
    if prog.withs:
        feats.append((4, "with block"))
    for alias, steps, _ in prog.withs:
        add_steps(steps)
    for j in prog.joins:
        feats.append((4, "join"))
        exprs.append(j["on"])
        for e, _ in j.get("project") or []:
            exprs.append(e)

    def visit(e):
        if isinstance(e, Param):
            feats.append((2, "param()"))
        elif isinstance(e, Call):
            if e.fn in ("lag", "lead"):
                feats.append((2, "%s()" % e.fn))
            elif e.fn == "coalesce":
                feats.append((3, "coalesce()"))
            elif e.fn not in FUNCS and e.fn in UDFS:
                feats.append((4, "UDF %s()" % e.fn))
    for e in exprs:
        walk_expr(e, visit)
    return feats


def check_version_gates(prog, version, uses_ingest):
    feats = program_features(prog)
    if uses_ingest:
        feats.append((4, "ingest config"))
    if UDFS:
        feats.append((4, "UDF registration"))
    major, minor = version
    for need, what in sorted(feats, key=lambda f: -f[0]):
        if need > minor:
            raise DSLError("%s requires mtl_version 1.%d (declared %d.%d)"
                           % (what, need, major, minor))


# --------------------------------------------------------------------------
# UDFs
# --------------------------------------------------------------------------

PY_TYPES = {float: FLOAT, int: INT, str: STR, bool: BOOL, datetime: TS}
TYPE_ALIASES = {"float": FLOAT, "double": FLOAT, "int": INT, "integer": INT,
                "string": STR, "str": STR, "bool": BOOL, "boolean": BOOL,
                "timestamp": TS, "datetime": TS}


def _udf_type(t, where):
    if isinstance(t, str) and t.lower() in TYPE_ALIASES:
        return TYPE_ALIASES[t.lower()]
    if t in PY_TYPES:
        return PY_TYPES[t]
    raise ConfigErr("unsupported type %r in %s" % (t, where))


def register_udf(name, fn, args, returns, path, file_hash):
    if not isinstance(name, str) or not IDENT_RE.match(name):
        raise ConfigErr("invalid UDF name %r" % (name,))
    if name in FUNCS or name in AGG_FUNCS or name in ("param", "cast", "true", "false", "in"):
        raise ConfigErr("UDF %r conflicts with a built-in function" % name)
    if name in UDFS:
        raise ConfigErr("duplicate UDF %r" % name)
    if not callable(fn):
        raise ConfigErr("UDF %r is not callable" % name)
    if not isinstance(args, (list, tuple)):
        raise ConfigErr("UDF %r args must be a list of types" % name)
    targs = [_udf_type(a, "UDF %r args" % name) for a in args]
    tret = _udf_type(returns, "UDF %r return type" % name)
    import hashlib
    h = hashlib.sha256(("%s|%s|%s->%s" % (file_hash, name, ",".join(targs), tret))
                       .encode("utf-8")).hexdigest()
    UDFS[name] = {"fn": fn, "args": targs, "returns": tret, "hash": h, "path": path}


def load_udf_file(path):
    import hashlib
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as ex:
        raise ConfigErr("cannot read UDF file %r: %s" % (path, ex))
    fhash = hashlib.sha256(data).hexdigest()
    ns = {"__name__": "mtl_udf_%s" % fhash[:12], "__file__": os.path.abspath(path)}
    try:
        code = compile(data, path, "exec")
        exec(code, ns)
    except Exception as ex:
        raise ConfigErr("cannot load UDF file %r: %s" % (path, str(ex).replace("\n", " ")))
    count = [0]

    def reg(name, fn=None, args=None, returns=None):
        if fn is None and args is None and returns is None and isinstance(name, dict):
            d = name
            name, fn, args, returns = d.get("name"), d.get("fn"), d.get("args"), d.get("returns")
        if args is None or returns is None:
            raise ConfigErr("UDF %r must declare args and returns" % (name,))
        register_udf(name, fn, args, returns, path, fhash)
        count[0] += 1

    class Registry:
        register = staticmethod(reg)

        def __call__(self, *a, **k):
            return reg(*a, **k)

    decl = ns.get("UDFS")
    if decl is None:
        decl = ns.get("udfs")
    try:
        if callable(ns.get("register")):
            ns["register"](Registry())
        if isinstance(decl, dict):
            for name in sorted(decl):
                d = decl[name]
                if not isinstance(d, dict):
                    raise ConfigErr("UDF %r declaration must be an object" % name)
                reg(name, d.get("fn") or d.get("func") or d.get("impl") or ns.get(name),
                    d.get("args"), d.get("returns") or d.get("return"))
        elif isinstance(decl, list):
            for d in decl:
                if not isinstance(d, dict):
                    raise ConfigErr("UDF declaration must be an object")
                reg(d.get("name"), d.get("fn") or d.get("func") or d.get("impl")
                    or ns.get(d.get("name")), d.get("args"), d.get("returns") or d.get("return"))
        elif decl is not None:
            raise ConfigErr("UDFS in %r must be a dict or list" % path)
        if count[0] == 0:
            import inspect
            for name in sorted(ns):
                fn = ns[name]
                if name.startswith("_") or not inspect.isfunction(fn) or \
                        fn.__module__ != ns["__name__"] or name == "register":
                    continue
                sig = inspect.signature(fn)
                ann = [p.annotation for p in sig.parameters.values()]
                if any(a is inspect.Parameter.empty for a in ann) or \
                        sig.return_annotation is inspect.Signature.empty:
                    continue
                reg(name, fn, ann, sig.return_annotation)
    except MTLError:
        raise
    except Exception as ex:
        raise ConfigErr("UDF registration failed in %r: %s" % (path, ex))
    if count[0] == 0:
        raise ConfigErr("no UDFs registered by %r" % path)


def call_udf(name, args):
    u = UDFS[name]
    if any(a is None for a in args):
        return None
    try:
        v = u["fn"](*args)
    except MTLError:
        raise
    except Exception as ex:
        raise RuntimeErr("UDF %s() failed: %s" % (name, ex))
    if v is None:
        return None
    t = u["returns"]
    if isinstance(v, float) and math.isnan(v):
        return None
    if not py_type_ok(v, t):
        raise RuntimeErr("UDF %s() returned %r, expected %s" % (name, v, t))
    if t == FLOAT:
        v = check_finite(float(v))
    return v


# --------------------------------------------------------------------------
# Fingerprints, state, metadata
# --------------------------------------------------------------------------

def iso_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def fingerprint(path, scheme):
    try:
        st = os.stat(path)
    except OSError as ex:
        raise IOErr("cannot stat %r: %s" % (path, ex))
    if scheme == "mtime_size":
        return {"scheme": "mtime_size", "mtime_epoch_ms": st.st_mtime_ns // 1000000,
                "size_bytes": st.st_size}
    try:
        import xxhash
    except ImportError:
        raise ConfigErr("--fingerprint xxhash64 requires the xxhash package")
    h = xxhash.xxh64()
    try:
        with open(path, "rb") as f:
            magic = f.read(2)
        opener = gzip.open if magic == b"\x1f\x8b" else open
        with opener(path, "rb") as f:
            while True:
                chunk = f.read(1 << 20)
                if not chunk:
                    break
                h.update(chunk)
    except (OSError, EOFError, zlib.error) as ex:
        raise IOErr("cannot read %r: %s" % (path, ex))
    return {"scheme": "xxhash64", "hash": h.hexdigest(), "size_bytes": st.st_size}


def sha256_hex(data):
    import hashlib
    return hashlib.sha256(data).hexdigest()


def atomic_write(path, text):
    d = os.path.dirname(os.path.abspath(path))
    tmp = os.path.join(d, ".%s.tmp-%d" % (os.path.basename(path), os.getpid()))
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError as ex:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise IOErr("cannot write %r: %s" % (path, ex))


def safe_name(name):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name)


class RunState:
    """Tracks discovered files, resume skipping, and the raw-byte cache."""

    def __init__(self, args, pipeline, dsl_sha, cfg_sha, version):
        self.args = args
        self.pipeline = pipeline
        self.dsl_sha, self.cfg_sha = dsl_sha, cfg_sha
        self.version = version
        self.scheme = args.fingerprint
        self.state_dir = args.state_dir
        self.prev = None
        self.files = {}      # canonical path -> {"source", "fingerprint", "skipped"}
        self.watermarks = {}
        self.cache_dir = None
        self.new_cache = []
        if self.state_dir:
            if os.path.exists(self.state_dir) and not os.path.isdir(self.state_dir):
                raise VersionErr("state dir %r exists and is not a directory" % self.state_dir)
            try:
                os.makedirs(self.state_dir, exist_ok=True)
            except OSError as ex:
                raise VersionErr("cannot create state dir %r: %s" % (self.state_dir, ex))
            self.state_path = os.path.join(self.state_dir, safe_name(pipeline) + ".state.json")
            self.cache_dir = os.path.join(self.state_dir, safe_name(pipeline) + ".cache")
            if args.resume:
                self.prev = self.load_prev()
        self.prev_files = {}
        if self.prev:
            for f in self.prev["last_run"]["files"]:
                self.prev_files[f["path"]] = f

    def load_prev(self):
        if not os.path.isfile(self.state_path):
            raise VersionErr("cannot resume: state file %r not found" % self.state_path)
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                st = json.load(f)
            ok = (isinstance(st, dict) and isinstance(st.get("last_run"), dict)
                  and isinstance(st["last_run"].get("files"), list)
                  and all(isinstance(x, dict) and isinstance(x.get("path"), str)
                          for x in st["last_run"]["files"]))
        except (OSError, ValueError) as ex:
            raise VersionErr("cannot resume: malformed state file %r: %s" % (self.state_path, ex))
        if not ok:
            raise VersionErr("cannot resume: malformed state file %r" % self.state_path)
        if st.get("pipeline") not in (None, self.pipeline):
            raise VersionErr("cannot resume: state belongs to pipeline %r" % st.get("pipeline"))
        if st.get("dsl_sha256") != self.dsl_sha:
            raise VersionErr("cannot resume: breaking change detected (dsl_sha256 mismatch)")
        if st.get("ingest_config_sha256") != self.cfg_sha:
            raise VersionErr("cannot resume: breaking change detected "
                             "(ingest_config_sha256 mismatch)")
        return st

    def cache_file(self, path, fp):
        key = sha256_hex((path + "\0" + json.dumps(fp, sort_keys=True)).encode("utf-8"))
        return os.path.join(self.cache_dir, key[:40])

    def register(self, source, paths):
        for p in paths:
            cp = canon(p)
            if cp in self.files:
                continue
            fp = fingerprint(p, self.scheme)
            skipped = False
            if self.cache_dir:
                cf = self.cache_file(cp, fp)
                prev = self.prev_files.get(cp)
                if prev is not None and prev.get("status") == "done" and \
                        prev.get("fingerprint") == fp and os.path.isfile(cf):
                    skipped = True
                    PHYS[cp] = cf
                else:
                    # snapshot the exact bytes we are about to process
                    import shutil
                    try:
                        os.makedirs(self.cache_dir, exist_ok=True)
                        tmp = cf + ".tmp-%d" % os.getpid()
                        shutil.copyfile(p, tmp)
                        self.new_cache.append((tmp, cf))
                        PHYS[cp] = tmp
                    except OSError:
                        PHYS.pop(cp, None)
            self.files[cp] = {"source": source, "fingerprint": fp, "skipped": skipped}

    def note_rows(self, source, rows):
        best = self.watermarks.get(source)
        for _, r in rows:
            v = r.get("timestamp")
            if isinstance(v, datetime) and (best is None or v > best):
                best = v
        self.watermarks[source] = best

    def cleanup_tmp(self):
        for tmp, _ in self.new_cache:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def commit(self, completed_at, run_id):
        if not self.state_dir:
            return
        for tmp, cf in self.new_cache:
            try:
                os.replace(tmp, cf)
            except OSError:
                pass
        files = []
        for cp in sorted(self.files):
            f = self.files[cp]
            files.append({"source": f["source"], "path": cp, "fingerprint": f["fingerprint"],
                          "status": "done"})
        wm = {}
        for src in sorted(self.watermarks):
            v = self.watermarks[src]
            wm[src] = {"max_timestamp_utc": fmt_ts(v) if v is not None else None}
        created = self.prev.get("created_at") if self.prev else None
        state = {
            "pipeline": self.pipeline,
            "dsl_version": "%d.%d" % self.version,
            "dsl_sha256": self.dsl_sha,
            "ingest_config_sha256": self.cfg_sha,
            "created_at": created or completed_at,
            "last_run": {
                "run_id": run_id,
                "completed_at": completed_at,
                "files": files,
                "watermarks": wm,
            },
        }
        atomic_write(self.state_path, json.dumps(state, indent=2, ensure_ascii=False) + "\n")
        keep = {os.path.basename(self.cache_file(cp, f["fingerprint"]))
                for cp, f in self.files.items()}
        try:
            for n in os.listdir(self.cache_dir):
                if n not in keep:
                    try:
                        os.unlink(os.path.join(self.cache_dir, n))
                    except OSError:
                        pass
        except OSError:
            pass


BAD_KINDS = ("PARSE_TYPE_MISMATCH", "TIMESTAMP_PARSE_ERROR", "RUNTIME_ERROR", "TYPE_ERROR",
             "MISSING_REQUIRED_FIELD", "PARQUET_TYPE_MISMATCH")


def fmt_duration(secs):
    for unit, mult in (("d", 86400), ("h", 3600), ("m", 60)):
        if secs % mult == 0:
            return "%d%s" % (secs // mult, unit)
    return "%ds" % secs


def expr_text(e):
    if isinstance(e, Col):
        return e.name
    if isinstance(e, Lit):
        return json.dumps(e.value) if e.typ != STR else "'%s'" % e.value
    if isinstance(e, Param):
        return "param('%s')" % e.name
    if isinstance(e, Unary):
        return "%s%s" % (e.op, expr_text(e.expr))
    if isinstance(e, Bin):
        return "%s%s%s" % (expr_text(e.left), e.op, expr_text(e.right))
    if isinstance(e, Call):
        return "%s(%s)" % (e.fn, ",".join(expr_text(a) for a in e.args))
    if isinstance(e, Cast):
        return "cast(%s as %s)" % (expr_text(e.expr), e.typ)
    return "?"


def build_metadata(ctx):
    prog, args, rs, bad, result = ctx["prog"], ctx["args"], ctx["rs"], ctx["bad"], ctx["result"]
    per_file_bad = {}
    for it in bad.items:
        if it.get("file") is not None:
            k = canon(it["file"])
            per_file_bad[k] = per_file_bad.get(k, 0) + 1
    by_source = {}
    for cp, f in rs.files.items():
        by_source.setdefault(f["source"], []).append(cp)
    sources = []
    for name in sorted(by_source):
        files = []
        for cp in sorted(by_source[name]):
            st = FILE_STATS.get(cp, {})
            read = st.get("rows_read", 0)
            nbad = per_file_bad.get(cp, 0)
            files.append({
                "path": cp,
                "fingerprint": rs.files[cp]["fingerprint"],
                "format": st.get("format") or (ext_format(cp)[0] or "csv"),
                "rows_read": read,
                "rows_valid": max(read - nbad, 0),
                "rows_bad": nbad,
            })
        sources.append({"name": name, "files": files})
    params = {}
    for k in sorted(PARAMS):
        params[k] = json_value(PARAMS[k][1])
    joins = []
    for j in prog.joins:
        keys = []
        for c in conjuncts(j["on"]):
            if isinstance(c, Bin) and c.op == "==":
                keys.append("%s==%s" % (expr_text(c.left), expr_text(c.right)))
        joins.append({"left": j["left"], "right": j["right"], "type": j["type"],
                      "temporal_within": fmt_duration(j["within"]) if j["within"] else None,
                      "on_keys": keys})
    counts = {k: 0 for k in BAD_KINDS}
    for it in bad.items:
        counts[it["error_type"]] = counts.get(it["error_type"], 0) + 1
    is_list = isinstance(result, list)
    window = None
    if prog.window is not None:
        window = {"duration": prog.window_text or fmt_duration(prog.window),
                  "aligned_to_epoch": True}
    return {
        "run": {
            "run_id": ctx["run_id"],
            "started_at": ctx["started_at"],
            "completed_at": ctx["completed_at"],
            "duration_ms": ctx["duration_ms"],
            "resume": bool(args.resume),
        },
        "versions": {
            "mtl_runtime": RUNTIME_VERSION,
            "dsl_version": "%d.%d" % ctx["version"],
            "dsl_sha256": rs.dsl_sha,
            "ingest_config_sha256": rs.cfg_sha,
        },
        "inputs": {
            "sources": sources,
            "params": params,
            "tz": args.tz,
            "timestamp_format": args.timestamp_format,
            "null_markers": sorted(ctx["nulls"]),
        },
        "pipeline": {
            "name": rs.pipeline,
            "schema": prog.using,
            "group_by": list(prog.group_by or []),
            "window": window,
            "aggregates": sorted(a for _, _, a in prog.aggs),
            "post_agg_calcs": sorted(n for n, _, _ in prog.post_calcs),
            "joins": joins,
        },
        "udfs": [{"name": n, "args": list(UDFS[n]["args"]), "returns": UDFS[n]["returns"],
                  "hash": UDFS[n]["hash"]}
                 for n in sorted(UDFS, key=lambda n: (n, ",".join(UDFS[n]["args"])))],
        "quality": {
            "strict": bool(args.strict),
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


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

RUN = [None]


class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise IOErr("invalid arguments: %s" % message)


def referenced_columns(prog):
    refs = set()
    for step in prog.steps:
        expr_cols(step[1], refs)
    for _, e, _ in prog.schema_calcs:
        expr_cols(e, refs)
    refs |= set(prog.group_by or [])
    refs |= {c for _, c, _ in prog.aggs if c is not None}
    if prog.window is not None:
        refs.add("timestamp")
    return refs


def parse_nulls(spec):
    if spec is None:
        return set(DEFAULT_NULLS)
    out = {s for s in spec.split(",")}
    out.add("")
    return out


def main(argv=None):
    ap = ArgParser(prog="mtl.py", add_help=True)
    ap.add_argument("--input", action="append", default=[])
    ap.add_argument("--csv", action="append", default=[])
    ap.add_argument("--dsl", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--tz", default="UTC")
    ap.add_argument("--timestamp-format", dest="timestamp_format", default=None)
    ap.add_argument("--strict", action="store_true", default=False)
    ap.add_argument("--param", action="append", default=[])
    ap.add_argument("--recursive", action="store_true", default=False)
    ap.add_argument("--format", default="auto")
    ap.add_argument("--nulls", default=None)
    ap.add_argument("--bad-records-out", dest="bad_records_out", default=None)
    ap.add_argument("--ingest-config", dest="ingest_config", default=None)
    ap.add_argument("--meta-out", dest="meta_out", default=None)
    ap.add_argument("--state-dir", dest="state_dir", default=None)
    ap.add_argument("--resume", action="store_true", default=False)
    ap.add_argument("--fingerprint", default="mtime_size")
    ap.add_argument("--checkpoint-granularity", dest="checkpoint_granularity", default="file")
    ap.add_argument("--udf", action="append", nargs="+", default=[])
    bad = None
    args = None
    rs = None
    warnings = []
    import time
    import uuid
    t0 = time.time()
    started_at = iso_now()
    run_id = str(uuid.uuid4())
    PHYS.clear()
    FILE_STATS.clear()
    UDFS.clear()
    RUN[0] = None
    try:
        args = ap.parse_args(argv)
        if args.fingerprint not in ("mtime_size", "xxhash64"):
            raise IOErr("invalid --fingerprint %r (expected mtime_size or xxhash64)"
                        % args.fingerprint)
        if args.checkpoint_granularity not in ("file", "rowgroup", "line"):
            raise IOErr("invalid --checkpoint-granularity %r" % args.checkpoint_granularity)
        if args.resume and not args.state_dir:
            raise VersionErr("--resume requires --state-dir")
        inputs = list(args.input) + list(args.csv)
        if not inputs and not args.ingest_config:
            raise IOErr("invalid arguments: --input is required")
        fmt_opt = (args.format or "auto").lower()
        if fmt_opt not in ("auto", "csv", "tsv", "parquet"):
            raise IOErr("invalid --format %r" % args.format)
        nulls = parse_nulls(args.nulls)
        bad = BadRecords(args.strict)
        # DSL
        try:
            if args.dsl == "-":
                dsl_text = sys.stdin.read()
                dsl_bytes = dsl_text.encode("utf-8")
            else:
                with open(args.dsl, "rb") as f:
                    dsl_bytes = f.read()
                dsl_text = dsl_bytes.decode("utf-8-sig")
        except (OSError, UnicodeDecodeError) as ex:
            raise IOErr("cannot read DSL %r: %s" % (args.dsl, ex))
        dsl_text = dsl_text.replace("\r\n", "\n").replace("\r", "\n")
        version, dsl_text = extract_version(dsl_text)
        for group in args.udf or []:
            for upath in group:
                load_udf_file(upath)
        prog = parse_program(dsl_text)
        check_version_gates(prog, version, bool(args.ingest_config))
        if version[1] < SUPPORTED_MINOR:
            warnings.append("WARNING:version:DSL declares mtl_version %d.%d (runtime %d.%d); "
                            "behavior follows the declared version"
                            % (version + (SUPPORTED_MAJOR, SUPPORTED_MINOR)))
        cfg_sha = None
        if args.ingest_config:
            try:
                with open(args.ingest_config, "rb") as f:
                    cfg_sha = sha256_hex(f.read())
            except OSError:
                cfg_sha = None  # reported later as a config error
        rs = RunState(args, prog.name or "default", sha256_hex(dsl_bytes), cfg_sha, version)
        RUN[0] = rs
        tz = get_tz(args.tz)
        CAST_TZ[0], CAST_TZ[1] = tz, args.timestamp_format
        cli_params = {}
        for item in args.param or []:
            if "=" not in item:
                raise IOErr("invalid --param %r (expected key=value)" % item)
            k, v = item.split("=", 1)
            k = k.strip()
            if not IDENT_RE.match(k):
                raise IOErr("invalid --param name %r" % k)
            cli_params[k] = v
        resolve_params(prog, cli_params, tz, args.timestamp_format)
        if args.ingest_config:
            if prog.schema_types is None:
                raise DSLError("--ingest-config requires a DSL with schema and pipeline blocks")
            cli = {"recursive": args.recursive, "format": fmt_opt, "tz": tz,
                   "timestamp_format": args.timestamp_format, "nulls": nulls}
            result = run_ingest(prog, args, cli, bad)
        else:
            if prog.sources is not None:
                raise ConfigErr("pipeline declares sources but --ingest-config was not given")
            files = discover(inputs, args.recursive, fmt_opt)
            rs.register("default", files)
            schema, rows = load_inputs(files, fmt_opt, nulls, tz, args.timestamp_format,
                                       prog.schema_types, bad, referenced_columns(prog))
            rs.note_rows("default", rows)
            result = run(prog, schema, rows, bad)
        try:
            text = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False)
        except ValueError:
            raise RuntimeErr("non-finite numeric result")
        bad.write(args.bad_records_out)
        if args.out and args.out not in ("-", "stdout"):
            try:
                with open(args.out, "w", encoding="utf-8") as f:
                    f.write(text + "\n")
            except OSError as ex:
                raise IOErr("cannot write output %r: %s" % (args.out, ex))
        else:
            sys.stdout.write(text + "\n")
        completed_at = iso_now()
        if args.meta_out:
            meta = build_metadata({
                "prog": prog, "args": args, "rs": rs, "bad": bad, "result": result,
                "run_id": run_id, "started_at": started_at, "completed_at": completed_at,
                "duration_ms": int(round((time.time() - t0) * 1000)), "version": version,
                "nulls": nulls})
            mtext = json.dumps(meta, indent=2, ensure_ascii=False) + "\n"
            try:
                d = os.path.dirname(os.path.abspath(args.meta_out))
                os.makedirs(d, exist_ok=True)
                atomic_write(args.meta_out, mtext)
            except OSError as ex:
                raise IOErr("cannot write metadata %r: %s" % (args.meta_out, ex))
        rs.commit(completed_at, run_id)
        for w in warnings:
            sys.stderr.write(w + "\n")
        return 0
    except MTLError as ex:
        if rs is not None:
            rs.cleanup_tmp()
        if bad is not None and args is not None:
            try:
                bad.write(args.bad_records_out)
            except MTLError:
                pass
        msg = str(ex).replace("\n", " ")
        sys.stderr.write("ERROR:%s:%s\n" % (ex.kind, msg))
        return ex.code
    except RecursionError:
        sys.stderr.write("ERROR:bad_dsl:expression too deeply nested\n")
        return 1
    except Exception as ex:  # last-resort safety net
        if rs is not None:
            rs.cleanup_tmp()
        sys.stderr.write("ERROR:runtime_error:%s\n" % str(ex).replace("\n", " "))
        return 4


if __name__ == "__main__":
    sys.exit(main())
