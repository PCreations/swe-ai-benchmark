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
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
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
    parse_statements(logical_lines(body), prog)
    prog.schema_types = {k: v[0] for k, v in flat.items() if v[1] is None}
    prog.schema_calcs = [(k, flat[k][1], flat[k][0]) for k in calc_order]
    return prog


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
        with open(path, "rb") as f:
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
            with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as f:
                first = f.readline()
        else:
            with open(path, "r", encoding="utf-8-sig", newline="") as f:
                first = f.readline()
    except (OSError, UnicodeDecodeError, EOFError, zlib.error) as ex:
        raise IOErr("cannot read %r: %s" % (path, ex))
    return sniff_text_format(first), gz


# ---------------------------- readers -------------------------------------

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
            f = gzip.open(path, "rt", encoding="utf-8-sig", newline="")
        else:
            f = open(path, "r", encoding="utf-8-sig", newline="")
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
    return TextFile(path, header, records)


def read_parquet(path):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise IOErr("parquet support requires pyarrow")
    try:
        table = pq.read_table(path)
    except Exception as ex:
        raise IOErr("cannot read Parquet %r: %s" % (path, ex))
    names = list(table.column_names)
    if len(set(names)) != len(names):
        raise IOErr("duplicate column names in %r" % path)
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
            kept.append(out)
    rows = kept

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
# CLI
# --------------------------------------------------------------------------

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
    bad = None
    args = None
    try:
        args = ap.parse_args(argv)
        inputs = list(args.input) + list(args.csv)
        if not inputs:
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
            else:
                with open(args.dsl, "r", encoding="utf-8-sig") as f:
                    dsl_text = f.read()
        except (OSError, UnicodeDecodeError) as ex:
            raise IOErr("cannot read DSL %r: %s" % (args.dsl, ex))
        prog = parse_program(dsl_text)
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
        files = discover(inputs, args.recursive, fmt_opt)
        schema, rows = load_inputs(files, fmt_opt, nulls, tz, args.timestamp_format,
                                   prog.schema_types, bad, referenced_columns(prog))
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
        return 0
    except MTLError as ex:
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
        sys.stderr.write("ERROR:runtime_error:%s\n" % str(ex).replace("\n", " "))
        return 4


if __name__ == "__main__":
    sys.exit(main())
