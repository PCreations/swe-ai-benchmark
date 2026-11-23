#!/usr/bin/env python3
"""MTL: a tiny metric transform language over CSV sales events."""
import argparse
import csv
import glob
import gzip
import os
import zlib
import json
import math
import re
import sys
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

    def __init__(self, msg):
        super().__init__(msg)
        self.msg = msg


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


class VersionErr(MTLError):
    kind, code = "artifact_error", 6


# --------------------------------------------------------------------------
# Types
# --------------------------------------------------------------------------
INT, FLOAT, STRING, BOOL, TS = "int", "float", "string", "bool", "timestamp"
NUMERIC = (INT, FLOAT)


def is_num(t):
    return t in NUMERIC


# --------------------------------------------------------------------------
# Timestamp parsing / formatting
# --------------------------------------------------------------------------
ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})"
    r"(?:[Tt ](\d{2})(?::?(\d{2})(?::?(\d{2})(?:[.,](\d+))?)?)?)?"
    r"\s*(Z|z|[+-]\d{2}(?::?\d{2})?)?$"
)


def parse_iso(s, default_tz):
    m = ISO_RE.match(s.strip())
    if not m:
        raise ValueError("bad timestamp")
    y, mo, d, h, mi, se, frac, off = m.groups()
    micro = 0
    if frac:
        micro = int((frac + "000000")[:6])
    dt = datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0),
                  int(se or 0), micro)
    if off:
        if off in ("Z", "z"):
            tz = timezone.utc
        else:
            sign = -1 if off[0] == "-" else 1
            digits = off[1:].replace(":", "")
            hh = int(digits[:2])
            mm = int(digits[2:4]) if len(digits) > 2 else 0
            tz = timezone(sign * timedelta(hours=hh, minutes=mm))
        dt = dt.replace(tzinfo=tz)
    else:
        dt = dt.replace(tzinfo=default_tz)
    return dt.astimezone(timezone.utc)


def parse_ts(s, default_tz, fmt):
    if fmt is None:
        return parse_iso(s, default_tz)
    dt = datetime.strptime(s.strip(), fmt)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt.astimezone(timezone.utc)


def fmt_ts(dt):
    dt = dt.astimezone(timezone.utc)
    if dt.microsecond:
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%f").rstrip("0") + "Z"
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

# --------------------------------------------------------------------------
# DSL tokenizer
# --------------------------------------------------------------------------
TOKEN_RE = re.compile(r"""
 (?P<ws>\s+)
|(?P<num>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
|(?P<str>'[^']*'|"[^"]*")
|(?P<id>[A-Za-z_][A-Za-z0-9_]*)
|(?P<op><=|>=|==|!=|<|>|&|\||!|\(|\)|\[|\]|,|\+|-|\*|/|\{|\}|:|@|=|;|\.)
""", re.X)


class Tok:
    __slots__ = ("kind", "val")

    def __init__(self, kind, val):
        self.kind, self.val = kind, val

    def __repr__(self):
        return "%s:%r" % (self.kind, self.val)


def tokenize(text):
    toks = []
    pos = 0
    while pos < len(text):
        m = TOKEN_RE.match(text, pos)
        if not m:
            if text[pos] in "'\"":
                raise DSLError("unterminated string literal")
            raise DSLError("unexpected character %r" % text[pos])
        kind = m.lastgroup
        val = m.group()
        pos = m.end()
        if kind == "ws":
            continue
        if kind == "num":
            # a number directly followed by an identifier char is malformed
            if pos < len(text) and (text[pos].isalnum() or text[pos] == "_"):
                raise DSLError("malformed number near %r" % text[m.start():pos + 1])
            if re.fullmatch(r"\d+", val):
                toks.append(Tok("int", int(val)))
            else:
                toks.append(Tok("float", float(val)))
        elif kind == "str":
            inner = val[1:-1]
            if "\\" in inner:
                raise DSLError("escape sequences are not allowed in string literals")
            toks.append(Tok("str", inner))
        elif kind == "id":
            toks.append(Tok("id", val))
        else:
            toks.append(Tok("op", val))
    return toks


# --------------------------------------------------------------------------
# Expression parser -> AST tuples
# --------------------------------------------------------------------------
FUNCS = {"len": (1, 1), "day": (1, 1), "month": (1, 1), "year": (1, 1),
         "round": (1, 2), "param": (1, 1), "lag": (2, 2), "lead": (2, 2),
         "coalesce": (2, 2), "starts_with": (2, 2), "ends_with": (2, 2),
         "contains": (2, 2)}
STR_OPS = ("starts_with", "ends_with", "contains")
TYPE_NAMES = {"string": STRING, "int": INT, "float": FLOAT, "bool": BOOL,
              "timestamp": TS}
CMP_OPS = ("<", "<=", ">", ">=", "==", "!=")
RESERVED = {"true", "false", "in"}


class Parser:
    def __init__(self, toks, qual=False):
        self.toks = toks
        self.i = 0
        self.qual = qual

    def peek(self, off=0):
        j = self.i + off
        return self.toks[j] if j < len(self.toks) else None

    def is_op(self, val, off=0):
        t = self.peek(off)
        return t is not None and t.kind == "op" and t.val == val

    def is_id(self, val, off=0):
        t = self.peek(off)
        return t is not None and t.kind == "id" and t.val == val

    def next(self):
        t = self.peek()
        if t is None:
            raise DSLError("unexpected end of statement")
        self.i += 1
        return t

    def expect_op(self, val):
        t = self.peek()
        if t is None or t.kind != "op" or t.val != val:
            raise DSLError("expected %r but found %s" % (
                val, "end of statement" if t is None else repr(t.val)))
        self.i += 1

    def expect_ident(self):
        t = self.peek()
        if t is None or t.kind != "id" or t.val in RESERVED:
            raise DSLError("expected identifier but found %s" % (
                "end of statement" if t is None else repr(t.val)))
        self.i += 1
        return t.val

    def at_end(self):
        return self.i >= len(self.toks)

    def expect_end(self):
        if not self.at_end():
            raise DSLError("unexpected token %r" % self.peek().val)

    # grammar
    def expr(self):
        return self.or_expr()

    def or_expr(self):
        left = self.and_expr()
        while self.is_op("|"):
            self.i += 1
            left = ("or", left, self.and_expr())
        return left

    def and_expr(self):
        left = self.not_expr()
        while self.is_op("&"):
            self.i += 1
            left = ("and", left, self.not_expr())
        return left

    def not_expr(self):
        if self.is_op("!"):
            self.i += 1
            return ("not", self.not_expr())
        return self.cmp_expr()

    def cmp_expr(self):
        left = self.add_expr()
        t = self.peek()
        if t is not None and t.kind == "op" and t.val in CMP_OPS:
            self.i += 1
            right = self.add_expr()
            return ("cmp", t.val, left, right)
        if self.is_id("in"):
            self.i += 1
            right = self.add_expr()
            return ("in", left, right)
        if t is not None and t.kind == "id" and t.val in STR_OPS \
                and not self.is_op("(", 1):
            self.i += 1
            right = self.add_expr()
            return ("call", t.val, [left, right])
        return left

    def add_expr(self):
        left = self.mul_expr()
        while self.is_op("+") or self.is_op("-"):
            op = self.next().val
            left = ("arith", op, left, self.mul_expr())
        return left

    def mul_expr(self):
        left = self.unary()
        while self.is_op("*") or self.is_op("/"):
            op = self.next().val
            left = ("arith", op, left, self.unary())
        return left

    def unary(self):
        if self.is_op("-"):
            self.i += 1
            return ("neg", self.unary())
        if self.is_op("+"):
            self.i += 1
            return ("pos", self.unary())
        return self.primary()

    def primary(self):
        t = self.next()
        if t.kind == "int":
            return ("lit", INT, t.val)
        if t.kind == "float":
            return ("lit", FLOAT, t.val)
        if t.kind == "str":
            return ("lit", STRING, t.val)
        if t.kind == "id":
            if t.val == "true":
                return ("lit", BOOL, True)
            if t.val == "false":
                return ("lit", BOOL, False)
            if t.val == "in":
                raise DSLError("unexpected keyword 'in'")
            if t.val == "cast" and self.is_op("("):
                self.i += 1
                e = self.expr()
                if not self.is_id("as"):
                    raise DSLError("cast requires 'as <type>'")
                self.i += 1
                tn = self.expect_ident()
                if tn not in TYPE_NAMES:
                    raise DSLError("unknown type %r" % tn)
                self.expect_op(")")
                return ("cast", e, TYPE_NAMES[tn])
            if self.is_op("("):
                if t.val not in FUNCS:
                    raise DSLError("unknown function %r" % t.val)
                self.i += 1
                args = []
                if not self.is_op(")"):
                    args.append(self.expr())
                    while self.is_op(","):
                        self.i += 1
                        args.append(self.expr())
                self.expect_op(")")
                lo, hi = FUNCS[t.val]
                if not (lo <= len(args) <= hi):
                    raise DSLError("wrong number of arguments for %s()" % t.val)
                return ("call", t.val, args)
            if self.qual and self.is_op(".") and self.peek(1) is not None \
                    and self.peek(1).kind == "id":
                self.i += 2
                return ("col", t.val + "." + self.toks[self.i - 1].val)
            return ("col", t.val)
        if t.kind == "op" and t.val == "(":
            e = self.expr()
            self.expect_op(")")
            return e
        raise DSLError("unexpected token %r" % t.val)


# --------------------------------------------------------------------------
# DSL statements
# --------------------------------------------------------------------------
AGG_FUNCS = {"average", "median", "sum", "count", "std", "var", "min", "max"}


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


def depth_of(text):
    depth = 0
    in_str = None
    for ch in text:
        if in_str:
            if ch == in_str:
                in_str = None
        elif ch in "'\"":
            in_str = ch
        else:
            if ch in "([":
                depth += 1
            elif ch in ")]":
                depth -= 1
    return depth


def split_statements(text):
    lines = [strip_comment(l).strip() for l in text.splitlines()]
    lines = [l for l in lines if l]
    stmts = []
    buf = None
    for idx, line in enumerate(lines):
        buf = line if buf is None else buf + " " + line
        nxt = lines[idx + 1] if idx + 1 < len(lines) else None
        cont = (depth_of(buf) > 0 or buf.endswith(",") or buf == "aggregate"
                or (nxt is not None and nxt.startswith(",")))
        if cont and nxt is not None:
            continue
        stmts.append(buf)
        buf = None
    return stmts


DUR_RE = re.compile(r"^window\s*\(\s*(\d+)\s*([mhd])\s*\)$")


def parse_duration(s):
    dm = re.match(r"^\s*(\d+)\s*([mhd])\s*$", s)
    if not dm:
        return None
    n = int(dm.group(1))
    if n <= 0:
        raise DSLError("window duration must be positive")
    return n * {"m": 60, "h": 3600, "d": 86400}[dm.group(2)]


def parse_program(text, allow_calc=False):
    return parse_statements(split_statements(text), allow_calc)


def parse_statements(stmts, allow_calc=False):
    prog = {"ops": [], "group_by": None, "window": None, "aggs": None,
            "calcs": []}
    for stmt in stmts:
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)", stmt)
        if not m:
            raise DSLError("invalid statement: %s" % stmt)
        kw = m.group(1)
        if kw == "window":
            if prog["window"] is not None:
                raise DSLError("multiple window statements")
            dm = DUR_RE.match(stmt)
            if dm:
                prog["window"] = parse_duration(dm.group(1) + dm.group(2))
                continue
            pm = re.match(r"""^window\s*\(\s*param\s*\(\s*(?:'([^']*)'|"([^"]*)")\s*\)\s*\)$""", stmt)
            if pm and allow_calc:
                prog["window"] = ("param", pm.group(1) if pm.group(1) is not None
                                  else pm.group(2))
                continue
            raise DSLError("invalid window statement: %s" % stmt)
        toks = tokenize(stmt)
        p = Parser(toks)
        p.i = 1
        if kw == "calc" and allow_calc:
            name = p.expect_ident()
            p.expect_op("=")
            e = p.expr()
            p.expect_op(":")
            tn = p.expect_ident()
            if tn not in TYPE_NAMES:
                raise DSLError("unknown type %r" % tn)
            p.expect_op("@")
            if not p.is_id("stage"):
                raise DSLError("calc requires @stage(pre|post_agg)")
            p.i += 1
            p.expect_op("(")
            stage = p.expect_ident()
            if stage not in ("pre", "post_agg"):
                raise DSLError("invalid stage %r" % stage)
            p.expect_op(")")
            p.expect_end()
            prog["calcs"].append((name, e, TYPE_NAMES[tn], stage))
            continue
        if kw == "filter":
            p.expect_op("(")
            e = p.expr()
            p.expect_op(")")
            p.expect_end()
            prog["ops"].append(("filter", e))
        elif kw == "apply":
            p.expect_op("(")
            e = p.expr()
            p.expect_op(",")
            name = p.expect_ident()
            p.expect_op(")")
            p.expect_end()
            prog["ops"].append(("apply", e, name))
        elif kw == "group_by":
            if prog["group_by"] is not None:
                raise DSLError("multiple group_by statements")
            p.expect_op("(")
            cols = []

            def colname():
                t = p.peek()
                if t is not None and t.kind == "str":
                    p.i += 1
                    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", t.val):
                        raise DSLError("invalid column name %r" % t.val)
                    return t.val
                return p.expect_ident()
            if p.is_op("["):
                p.i += 1
                cols.append(colname())
                while p.is_op(","):
                    p.i += 1
                    cols.append(colname())
                p.expect_op("]")
            else:
                cols.append(colname())
            p.expect_op(")")
            p.expect_end()
            if len(set(cols)) != len(cols):
                raise DSLError("duplicate column in group_by")
            prog["group_by"] = cols
        elif kw == "aggregate":
            if prog["aggs"] is not None:
                raise DSLError("multiple aggregate statements")
            aggs = []
            aliases = set()
            while True:
                fn = p.expect_ident()
                if fn not in AGG_FUNCS:
                    raise DSLError("unknown aggregate function %r" % fn)
                p.expect_op("(")
                if p.is_op("*"):
                    p.i += 1
                    if fn != "count":
                        raise DSLError("only count accepts '*'")
                    col = None
                else:
                    col = p.expect_ident()
                p.expect_op(")")
                if not p.is_id("as"):
                    raise DSLError("aggregate entry requires 'as <alias>'")
                p.i += 1
                alias = p.expect_ident()
                if alias in aliases:
                    raise DSLError("duplicate aggregate alias %r" % alias)
                aliases.add(alias)
                aggs.append((fn, col, alias))
                if p.is_op(","):
                    p.i += 1
                    continue
                break
            p.expect_end()
            prog["aggs"] = aggs
        else:
            raise DSLError("unknown statement %r" % kw)
    if prog["aggs"] is None:
        raise DSLError("exactly one aggregate statement is required")
    return prog


# --------------------------------------------------------------------------
# Type check + compile expressions to closures
# --------------------------------------------------------------------------
def check_finite(v):
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("non-finite numeric result")
    return v


def round_half_away(x, digits):
    if x is None or digits is None:
        return None
    if isinstance(x, float) and not math.isfinite(x):
        raise RuntimeErr("non-finite numeric result")
    try:
        q = Decimal(1).scaleb(-digits)
        r = Decimal(repr(x)).quantize(q, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise RuntimeErr("round overflow")
    return r


def type_name(t):
    return {INT: "int", FLOAT: "float", STRING: "string", BOOL: "bool",
            TS: "timestamp"}.get(t, t)


CTX = {"params": {}, "stage": "pre", "agg_aliases": set(),
       "unknown_err": TypeErr, "post_rows": None, "idx": 0, "tz": timezone.utc}


def compile_lag(name, args, schema):
    if CTX["stage"] != "post_agg":
        raise DSLError("%s() is only allowed in @stage(post_agg) calcs" % name)
    knode = args[1]
    if knode[0] == "lit":
        if knode[1] != INT:
            raise TypeErr("%s() offset must be an int" % name)
        k = knode[2]
        if k <= 0:
            raise DSLError("%s() offset must be a positive integer" % name)
    elif knode[0] == "call" and knode[1] == "param":
        kt, kf = compile_expr(knode, schema)
        if kt != INT:
            raise TypeErr("%s() offset parameter must be an int" % name)
        k = kf(None)
        if k is None or k <= 0:
            raise RuntimeErr("%s() offset must be a positive integer, got %r" %
                             (name, k))
    else:
        raise DSLError("%s() offset must be a positive integer literal or int "
                       "param" % name)
    t, f = compile_expr(args[0], schema)
    step = -k if name == "lag" else k

    def _lag(r):
        rows = CTX["post_rows"]
        i = CTX["idx"]
        j = i + step
        if rows is None or j < 0 or j >= len(rows):
            return None
        CTX["idx"] = j
        try:
            return f(rows[j])
        finally:
            CTX["idx"] = i
    return t, _lag


def fmt_num_str(v):
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e16:
            return repr(v)
        return repr(v)
    return str(v)


def compile_cast(node, schema):
    st, sf = compile_expr(node[1], schema)
    tt = node[2]
    ok = {
        STRING: (STRING, INT, FLOAT, BOOL, TS),
        INT: (INT, FLOAT, BOOL, STRING),
        FLOAT: (INT, FLOAT, BOOL, STRING),
        BOOL: (BOOL, INT, FLOAT, STRING),
        TS: (TS, STRING),
    }[tt]
    if st not in ok:
        raise TypeErr("cannot cast %s to %s" % (type_name(st), type_name(tt)))

    def conv(v):
        if v is None:
            return None
        if tt == STRING:
            if isinstance(v, bool):
                return "true" if v else "false"
            if isinstance(v, datetime):
                return fmt_ts(v)
            return fmt_num_str(v)
        if tt == INT:
            if isinstance(v, str):
                s = v.strip()
                if INT_RE.match(s):
                    return int(s)
                if FLOAT_RE.match(s):
                    return int(float(s))
                raise RuntimeErr("cannot cast %r to int" % v)
            if isinstance(v, float) and not math.isfinite(v):
                raise RuntimeErr("cannot cast non-finite value to int")
            return int(v)
        if tt == FLOAT:
            if isinstance(v, str):
                s = v.strip()
                if not FLOAT_RE.match(s):
                    raise RuntimeErr("cannot cast %r to float" % v)
                return check_finite(float(s))
            return float(v)
        if tt == BOOL:
            if isinstance(v, str):
                s = v.strip().lower()
                if s in ("true", "false"):
                    return s == "true"
                raise RuntimeErr("cannot cast %r to bool" % v)
            return bool(v)
        if tt == TS:
            if isinstance(v, str):
                try:
                    return parse_iso(v, CTX["tz"])
                except (ValueError, OverflowError):
                    raise RuntimeErr("cannot cast %r to timestamp" % v)
            return v
    return tt, (lambda r: conv(sf(r)))


def compile_expr(node, schema):
    kind = node[0]
    if kind == "lit":
        v = node[2]
        return node[1], (lambda r: v)
    if kind == "col":
        name = node[1]
        if name not in schema:
            if CTX["stage"] == "pre" and name in CTX["agg_aliases"]:
                raise DSLError("aggregate alias %r cannot be used in a pre-stage "
                               "expression" % name)
            raise CTX["unknown_err"]("unknown column %r" % name)
        return schema[name], (lambda r: r.get(name))
    if kind == "cast":
        return compile_cast(node, schema)
    if kind in ("and", "or"):
        lt, lf = compile_expr(node[1], schema)
        rt, rf = compile_expr(node[2], schema)
        if lt != BOOL or rt != BOOL:
            raise TypeErr("operands of '%s' must be boolean" %
                          ("&" if kind == "and" else "|"))
        if kind == "and":
            def _and(r):
                a = lf(r)
                if a is False:
                    return False
                b = rf(r)
                if b is False:
                    return False
                if a is None or b is None:
                    return None
                return True
            return BOOL, _and

        def _or(r):
            a = lf(r)
            if a is True:
                return True
            b = rf(r)
            if b is True:
                return True
            if a is None or b is None:
                return None
            return False
        return BOOL, _or
    if kind == "not":
        t, f = compile_expr(node[1], schema)
        if t != BOOL:
            raise TypeErr("operand of '!' must be boolean")

        def _not(r):
            v = f(r)
            return None if v is None else (not v)
        return BOOL, _not
    if kind == "cmp":
        op = node[1]
        lt, lf = compile_expr(node[2], schema)
        rt, rf = compile_expr(node[3], schema)
        ok = (is_num(lt) and is_num(rt)) or (lt == rt and lt in (STRING, TS)) \
            or (lt == rt == BOOL and op in ("==", "!="))
        if not ok:
            raise TypeErr("cannot compare %s with %s using %s" %
                          (type_name(lt), type_name(rt), op))
        import operator
        fn = {"<": operator.lt, "<=": operator.le, ">": operator.gt,
              ">=": operator.ge, "==": operator.eq, "!=": operator.ne}[op]

        def _cmp(r):
            a = lf(r)
            b = rf(r)
            if a is None or b is None:
                return None
            return fn(a, b)
        return BOOL, _cmp
    if kind == "in":
        left, right = node[1], node[2]
        lt, lf = compile_expr(left, schema)
        rt, rf = compile_expr(right, schema)
        if not (left[0] == "lit" and lt == STRING):
            raise TypeErr("left operand of 'in' must be a string literal")
        if rt != STRING or right[0] == "lit":
            raise TypeErr("right operand of 'in' must be a string column")
        sub = left[2]

        def _in(r):
            v = rf(r)
            return None if v is None else (sub in v)
        return BOOL, _in
    if kind in ("neg", "pos"):
        t, f = compile_expr(node[1], schema)
        if not is_num(t):
            raise TypeErr("unary %s requires numeric operand" %
                          ("-" if kind == "neg" else "+"))
        if kind == "pos":
            return t, f

        def _neg(r):
            v = f(r)
            return None if v is None else -v
        return t, _neg
    if kind == "arith":
        op = node[1]
        lt, lf = compile_expr(node[2], schema)
        rt, rf = compile_expr(node[3], schema)
        if not (is_num(lt) and is_num(rt)):
            raise TypeErr("operator '%s' requires numeric operands, got %s and %s"
                          % (op, type_name(lt), type_name(rt)))
        if op == "/":
            rtype = FLOAT
        else:
            rtype = INT if lt == rt == INT else FLOAT

        def _arith(r):
            a = lf(r)
            b = rf(r)
            if a is None or b is None:
                return None
            try:
                if op == "+":
                    v = a + b
                elif op == "-":
                    v = a - b
                elif op == "*":
                    v = a * b
                else:
                    if b == 0:
                        raise RuntimeErr("division by zero")
                    v = a / b
            except OverflowError:
                raise RuntimeErr("numeric overflow")
            return check_finite(v)
        return rtype, _arith
    if kind == "call":
        name, args = node[1], node[2]
        if name == "param":
            a = args[0]
            if a[0] != "lit" or a[1] != STRING:
                raise DSLError("param() requires a string literal name")
            if a[2] not in CTX["params"]:
                raise DSLError("unknown parameter %r" % a[2])
            pt, pv = CTX["params"][a[2]]
            return pt, (lambda r: pv)
        if name in ("lag", "lead"):
            return compile_lag(name, args, schema)
        compiled = [compile_expr(a, schema) for a in args]
        if name == "coalesce":
            (at, af), (bt, bf) = compiled
            if at == bt:
                ot = at
            elif is_num(at) and is_num(bt):
                ot = FLOAT
            else:
                raise TypeErr("coalesce() arguments must have the same type, got "
                              "%s and %s" % (type_name(at), type_name(bt)))

            def _coalesce(r):
                v = af(r)
                if v is None or (isinstance(v, float) and not math.isfinite(v)):
                    v = bf(r)
                if ot == FLOAT and v is not None and not isinstance(v, bool):
                    v = float(v)
                return v
            return ot, _coalesce
        if name in STR_OPS:
            (at, af), (bt, bf) = compiled
            if at != STRING or bt != STRING:
                raise TypeErr("%s() requires string arguments, got %s and %s" %
                              (name, type_name(at), type_name(bt)))

            def _strop(r, name=name):
                a = af(r)
                b = bf(r)
                if a is None or b is None:
                    return None
                if name == "starts_with":
                    return a.startswith(b)
                if name == "ends_with":
                    return a.endswith(b)
                return b in a
            return BOOL, _strop
        at, af = compiled[0]
        if name == "len":
            if at != STRING:
                raise TypeErr("len() requires a string argument, got %s" % type_name(at))
            return INT, (lambda r: None if af(r) is None else len(af(r)))
        if name in ("day", "month", "year"):
            if at != TS:
                raise TypeErr("%s() requires a timestamp argument, got %s" %
                              (name, type_name(at)))

            def _part(r, name=name):
                v = af(r)
                return None if v is None else getattr(v, name)
            return INT, _part
        if name == "round":
            if not is_num(at):
                raise TypeErr("round() requires a numeric argument, got %s" % type_name(at))
            if len(compiled) == 2:
                dt, df = compiled[1]
                if dt != INT:
                    raise TypeErr("round() digits must be an integer, got %s" % type_name(dt))
            else:
                df = (lambda r: 0)
            out_t = FLOAT

            def _round(r):
                d = round_half_away(af(r), df(r))
                if d is None:
                    return None
                return check_finite(float(d))
            return out_t, _round
    raise DSLError("invalid expression")


# --------------------------------------------------------------------------
# CSV loading
# --------------------------------------------------------------------------
CORE_TYPES = {"timestamp": TS, "location": STRING, "item": STRING,
              "price": FLOAT, "quantity": FLOAT, "unit": STRING,
              "category": STRING}
INT_RE = re.compile(r"^[+-]?\d+$")
FLOAT_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?$")


INFERRED_NULL_COLS = set()


def infer_type(values):
    vals = [v.strip() for v in values if v is not None and v.strip() != ""]
    if not vals:
        return STRING
    nums = [v for v in vals if v.lower() not in ("nan", "+nan", "-nan")]
    if nums and all(INT_RE.match(v) for v in nums):
        return INT
    if nums and all(FLOAT_RE.match(v) for v in nums):
        return FLOAT
    if all(v.lower() in ("true", "false") for v in vals):
        return BOOL
    return STRING


SRC_KEY = ("__src__",)
DEFAULT_NULLS = ("", "null", "NULL", "NaN")
EXT_FORMATS = ((".csv.gz", "csv", True), (".tsv.gz", "tsv", True),
               (".csv", "csv", False), (".tsv", "tsv", False),
               (".parquet", "parquet", False))
GLOB_CHARS = re.compile(r"[*?\[]")


class BadRecord(Exception):
    def __init__(self, code, msg, column=None, value=None):
        super().__init__(msg)
        self.code, self.msg, self.column, self.value = code, msg, column, value


def make_bad(src, code, msg, column=None, value=None, raw=None):
    path, line, row = src if src else (None, None, None)
    ctx = {}
    if column is not None:
        ctx["column"] = column
    if value is not None:
        ctx["value"] = value if isinstance(value, (str, int, float, bool)) \
            else str(value)
    if row is not None:
        ctx["row_index"] = row
    if raw is not None:
        ctx["raw"] = raw
    return {"file": path, "line": line, "error": code, "message": msg,
            "column": column, "context": ctx}


def bad_sort_key(b):
    ctx = b.get("context") or {}
    return (b["file"] or "", b["line"] if b["line"] is not None else -1,
            ctx.get("row_index", -1))


def detect_format(path):
    low = os.path.basename(path).lower()
    for ext, fmt, gz in EXT_FORMATS:
        if low.endswith(ext) and len(low) > len(ext):
            return fmt, gz
    return None


def classify(path, forced, explicit):
    det = detect_format(path)
    if det is not None:
        return det
    base = os.path.basename(path)
    if forced in ("csv", "tsv", "parquet"):
        gz = base.lower().endswith(".gz") and forced != "parquet"
        if explicit or "." not in base.lstrip(".") or gz:
            return forced, gz
        return None
    if explicit:
        return sniff_format(path)
    return None


def sniff_format(path):
    """Guess the format of an explicitly named file from its content."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(4096)
    except OSError as e:
        raise IOErr("cannot read %s: %s" % (path, e))
    if head[:4] == b"PAR1":
        return "parquet", False
    gz = False
    if head[:2] == b"\x1f\x8b":
        gz = True
        try:
            with gzip.open(path, "rb") as fh:
                head = fh.read(4096)
        except (OSError, EOFError, zlib.error):
            return "csv", True
    first = head.split(b"\n", 1)[0]
    if b"\t" in first and b"," not in first:
        return "tsv", gz
    return "csv", gz


def list_dir(d, recursive):
    out = []
    if recursive:
        for root, dirs, files in os.walk(d):
            dirs[:] = sorted(x for x in dirs if not x.startswith("."))
            for f in files:
                if not f.startswith("."):
                    out.append(os.path.join(root, f))
    else:
        try:
            names = os.listdir(d)
        except OSError as e:
            raise IOErr("cannot list directory %s: %s" % (d, e))
        for f in names:
            p = os.path.join(d, f)
            if not f.startswith(".") and os.path.isfile(p):
                out.append(p)
    return out


def resolve_inputs(specs, recursive, forced):
    found = {}

    def add(p, explicit):
        fmt = classify(p, forced, explicit)
        if fmt is None:
            return
        key = os.path.normcase(os.path.realpath(p))
        disp = os.path.normpath(p)
        if key not in found or disp < found[key][0]:
            found[key] = (disp, fmt[0], fmt[1])

    for spec in specs:
        special = (spec != "-" and os.path.exists(spec)
                   and not os.path.isfile(spec) and not os.path.isdir(spec))
        if (spec == "-" and not os.path.exists(spec)) or special:
            import tempfile
            try:
                if special:
                    with open(spec, "rb") as sfh:
                        data = sfh.read()
                else:
                    data = sys.stdin.buffer.read()
            except (OSError, ValueError) as e:
                raise IOErr("cannot read %s: %s" % (spec, e))
            fd, tmp = tempfile.mkstemp(prefix="mtl_stdin_")
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            fmt = classify(tmp, forced, True)
            found[tmp] = (tmp, fmt[0], fmt[1])
            continue
        if os.path.isfile(spec):
            add(spec, True)
        elif os.path.isdir(spec):
            for p in list_dir(spec, recursive):
                add(p, False)
        elif GLOB_CHARS.search(spec):
            ms = set(glob.glob(spec, recursive=True))
            if recursive and "**" not in spec:
                d, b = os.path.split(spec)
                ms.update(glob.glob(os.path.join(d or ".", "**", b),
                                    recursive=True))
            matches = sorted(ms)
            for m in matches:
                if os.path.isfile(m):
                    add(m, False)
                elif os.path.isdir(m):
                    for p in list_dir(m, recursive):
                        add(p, False)
        else:
            raise IOErr("input not found: %s" % spec)
    files = sorted(found.values())
    if not files:
        raise IOErr("no supported input files found")
    return files


class FileData:
    def __init__(self, path, fmt):
        self.path, self.fmt = path, fmt
        self.columns = []
        self.records = []   # text: (line, [str]); parquet: (idx, None)
        self.pq_cols = {}   # parquet: name -> (kind, [values])
        self.empty = False


def read_text(path, fmt, gz):
    fd = FileData(path, fmt)
    delim = "\t" if fmt == "tsv" else ","
    try:
        if gz:
            fh = gzip.open(path, "rt", encoding="utf-8-sig", newline="")
        else:
            fh = open(path, "r", encoding="utf-8-sig", newline="")
        with fh:
            reader = csv.reader(fh, delimiter=delim, quotechar='"',
                                doublequote=True)
            def skip(rec):
                if not any(c.strip() for c in rec):
                    return True
                return rec[0].lstrip().startswith("#")
            header = None
            while True:
                try:
                    rec = next(reader)
                except StopIteration:
                    break
                if not skip(rec):
                    header = rec
                    break
            while header is not None:
                start = reader.line_num + 1
                try:
                    rec = next(reader)
                except StopIteration:
                    break
                if skip(rec):
                    continue
                fd.records.append((start, rec))
    except IOErr:
        raise
    except (OSError, EOFError, UnicodeDecodeError, csv.Error,
            zlib.error) as e:
        raise IOErr("cannot read %s: %s" % (path, e))
    if header is None:
        fd.empty = True
        return fd
    header = [h.strip() for h in header]
    if len(set(header)) != len(header):
        raise IOErr("duplicate column names in header of %s" % path)
    fd.columns = header
    return fd


def pq_kind(t):
    import pyarrow as pa
    if pa.types.is_boolean(t):
        return BOOL
    if pa.types.is_integer(t):
        return INT
    if pa.types.is_floating(t) or pa.types.is_decimal(t):
        return FLOAT
    if pa.types.is_string(t) or pa.types.is_large_string(t) or \
            pa.types.is_binary(t) or pa.types.is_large_binary(t):
        return STRING
    if pa.types.is_timestamp(t) or pa.types.is_date(t):
        return TS
    if pa.types.is_null(t):
        return "null"
    return None


def pq_values(arr, tz):
    import pyarrow as pa
    t = arr.type
    if pa.types.is_dictionary(t):
        arr = arr.dictionary_decode()
        t = arr.type
    kind = pq_kind(t)
    if kind == TS and pa.types.is_timestamp(t):
        ints = arr.cast(pa.int64()).to_pylist()
        mult = {"s": (1000000, 1), "ms": (1000, 1), "us": (1, 1),
                "ns": (1, 1000)}[t.unit]
        out = []
        naive = t.tz is None
        for v in ints:
            if v is None:
                out.append(None)
                continue
            us = (v * mult[0]) // mult[1]
            if naive:
                dt = (datetime(1970, 1, 1) + timedelta(microseconds=us))
                dt = dt.replace(tzinfo=tz).astimezone(timezone.utc)
            else:
                dt = EPOCH + timedelta(microseconds=us)
            out.append(dt)
        return kind, out
    vals = arr.to_pylist()
    if kind == TS:  # date
        return kind, [None if v is None else
                      datetime(v.year, v.month, v.day, tzinfo=tz)
                      .astimezone(timezone.utc) for v in vals]
    if kind == FLOAT:
        out = []
        for v in vals:
            if v is not None:
                v = float(v)
                if math.isnan(v):
                    v = None
            out.append(v)
        return kind, out
    if kind == STRING:
        out = []
        for v in vals:
            if isinstance(v, (bytes, bytearray)):
                try:
                    v = v.decode("utf-8")
                except UnicodeDecodeError:
                    v = bytes(v)
            out.append(v)
        return kind, out
    return kind, vals


def read_parquet(path, tz):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise IOErr("pyarrow is required to read parquet files")
    try:
        table = pq.read_table(path)
    except Exception as e:
        raise IOErr("cannot read parquet %s: %s" % (path, e))
    fd = FileData(path, "parquet")
    names = list(table.column_names)
    if len(set(names)) != len(names):
        raise IOErr("duplicate column names in %s" % path)
    fd.columns = names
    for i, n in enumerate(names):
        col = table.column(i).combine_chunks()
        try:
            fd.pq_cols[n] = pq_values(col, tz)
        except Exception:
            fd.pq_cols[n] = None
        if fd.pq_cols[n] is None or fd.pq_cols[n][0] is None:
            try:
                vals = col.to_pylist()
            except Exception:
                vals = ["<unreadable>"] * table.num_rows
            fd.pq_cols[n] = (("unsupported", str(col.type)), vals)
    fd.records = [(i, None) for i in range(table.num_rows)]
    return fd


def conv_text(s, t, nulls, tz, ts_fmt, col):
    st = s.strip()
    if st == "" or s in nulls or st in nulls:
        return None
    if t == STRING:
        return s
    if t in NUMERIC and st.lower() in ("nan", "+nan", "-nan"):
        return None
    if t == INT:
        if not INT_RE.match(st):
            raise BadRecord("PARSE_TYPE_MISMATCH", "invalid int value %r in "
                            "column %r" % (s, col), col, s)
        return int(st)
    if t == FLOAT:
        v = float(st) if FLOAT_RE.match(st) else None
        if v is None or not math.isfinite(v):
            raise BadRecord("PARSE_TYPE_MISMATCH", "invalid float value %r in "
                            "column %r" % (s, col), col, s)
        return v
    if t == BOOL:
        if st.lower() not in ("true", "false"):
            raise BadRecord("PARSE_TYPE_MISMATCH", "invalid bool value %r in "
                            "column %r" % (s, col), col, s)
        return st.lower() == "true"
    if t == TS:
        try:
            return parse_ts(st, tz, ts_fmt)
        except (ValueError, OverflowError):
            raise BadRecord("TIMESTAMP_PARSE_ERROR", "invalid timestamp %r in "
                            "column %r" % (s, col), col, s)
    return s


def conv_pq(v, kind, t, nulls, tz, col):
    if v is None or kind == "null":
        return None
    if kind == STRING and isinstance(v, str):
        if v in nulls or v.strip() in nulls:
            return None
        if t == STRING:
            return v
        try:
            return conv_text(v, t, nulls, tz, None, col)
        except BadRecord as e:
            code = "TIMESTAMP_PARSE_ERROR" if t == TS else "PARQUET_TYPE_MISMATCH"
            raise BadRecord(code, e.msg, col, v)
    if kind == t:
        return v
    if kind == INT and t == FLOAT:
        return float(v)
    kname = kind[1] if isinstance(kind, tuple) else type_name(kind)
    raise BadRecord("PARQUET_TYPE_MISMATCH", "parquet column %r of type %s "
                    "cannot be read as %s" % (col, kname, type_name(t)),
                    col, v)


def load_inputs(files, tz, ts_fmt, nulls, types=None, required=(),
                strict=False):
    """Load all files. Returns (schema, rows, bad_records)."""
    datas = []
    for path, fmt, gz in files:
        datas.append(read_file(path, fmt, gz, tz))

    if types is None:
        # legacy: infer column types across all inputs
        schema = {}
        order = []
        for fd in datas:
            for c in fd.columns:
                if c not in order:
                    order.append(c)
        for c in order:
            if c in CORE_TYPES:
                schema[c] = CORE_TYPES[c]
                continue
            kinds = [fd.pq_cols[c][0] for fd in datas
                     if fd.fmt == "parquet" and c in fd.pq_cols]
            kinds = [k for k in kinds if k in (INT, FLOAT, BOOL, STRING, TS)]
            vals = []
            for fd in datas:
                if fd.fmt == "parquet" or c not in fd.columns:
                    continue
                idx = fd.columns.index(c)
                for _, rec in fd.records:
                    if idx < len(rec):
                        v = rec[idx]
                        if v.strip() not in nulls and v not in nulls:
                            vals.append(v)
            if kinds:
                if vals:
                    kinds.append(infer_type(vals))
                if set(kinds) <= {INT, FLOAT} and FLOAT in kinds:
                    schema[c] = FLOAT
                elif len(set(kinds)) == 1:
                    schema[c] = kinds[0]
                elif TS not in kinds:
                    schema[c] = STRING
                else:
                    schema[c] = kinds[0]
                continue
            schema[c] = infer_type(vals)
            if not vals:
                INFERRED_NULL_COLS.add(c)
    else:
        schema = dict(types)

    for fd in datas:
        for name in required:
            if name not in fd.columns and strict and not fd.empty:
                raise TypeErr("input %s is missing required column %r declared "
                              "in schema" % (fd.path, name))

    rows = []
    bad = []
    cols = list(schema)
    for fd in datas:
        if fd.fmt == "parquet":
            present = [c for c in cols if c in fd.pq_cols]
            for i, _ in fd.records:
                src = (fd.path, None, i)
                row = {c: None for c in cols}
                try:
                    for c in present:
                        kind, vals = fd.pq_cols[c]
                        row[c] = conv_pq(vals[i], kind, schema[c], nulls, tz, c)
                except BadRecord as e:
                    bad.append(make_bad(src, e.code, e.msg, e.column, e.value))
                    continue
                row[SRC_KEY] = src
                rows.append(row)
            continue
        idx = {c: fd.columns.index(c) for c in cols if c in fd.columns}
        for line, rec in fd.records:
            src = (fd.path, line, None)
            row = {c: None for c in cols}
            try:
                for c, j in idx.items():
                    if j >= len(rec):
                        raise BadRecord("MISSING_REQUIRED_FIELD",
                                        "record has %d fields but column %r is "
                                        "field %d" % (len(rec), c, j + 1), c)
                    row[c] = conv_text(rec[j], schema[c], nulls, tz, ts_fmt, c)
            except BadRecord as e:
                b = make_bad(src, e.code, e.msg, e.column, e.value,
                             raw=delim_join(rec, fd.fmt))
                bad.append(b)
                continue
            row[SRC_KEY] = src
            rows.append(row)
    return schema, rows, bad


def delim_join(rec, fmt):
    return ("\t" if fmt == "tsv" else ",").join(rec)


# --------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------
def aggregate(fn, vals):
    if fn == "count":
        return len(vals)
    if not vals:
        return None
    n = len(vals)
    is_int = all(isinstance(v, int) and not isinstance(v, bool) for v in vals)

    def total(xs):
        return sum(xs) if is_int else math.fsum(xs)
    if fn == "sum":
        return total(vals)
    if fn == "min":
        return min(vals)
    if fn == "max":
        return max(vals)
    if fn == "average":
        return total(vals) / n
    if fn == "median":
        s = sorted(vals)
        mid = n // 2
        if n % 2:
            return s[mid]
        return (s[mid - 1] + s[mid]) / 2
    mean = total(vals) / n
    var = math.fsum((x - mean) ** 2 for x in vals) / n
    if fn == "var":
        return var
    if fn == "std":
        return math.sqrt(var)
    raise DSLError("unknown aggregate %s" % fn)


def json_value(v):
    if isinstance(v, datetime):
        return fmt_ts(v)
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("non-finite numeric result")
    return v


def sort_key(v):
    # null group keys sort after all non-null values (NULLS LAST)
    if v is None:
        return (1, 0)
    return (0, v)


def coerce_calc(name, decl, t, f):
    if decl == t:
        return f
    if decl == FLOAT and t == INT:
        return lambda r: (None if f(r) is None else float(f(r)))
    raise TypeErr("calc %r declared as %s but expression is %s" %
                  (name, type_name(decl), type_name(t)))


def materialize(rows, name, f):
    out = []
    for r in rows:
        r2 = dict(r)
        r2[name] = f(r2)
        out.append(r2)
    return out


AGG_INT_PRESERVING = ("sum", "min", "max")


def run(prog, schema, rows, schema_calcs=(), bad=None):
    schema = dict(schema)
    calcs = prog.get("calcs", [])
    agg_aliases = {a[2] for a in prog["aggs"]}
    CTX["agg_aliases"] = agg_aliases
    CTX["stage"] = "pre"

    # schema-level calcs (already validated for forward references)
    pre_fns = []
    for name, decl, node, allowed in schema_calcs:
        env = {k: v for k, v in schema.items() if k in allowed}
        CTX["unknown_err"] = DSLError
        t, f = compile_expr(node, env)
        CTX["unknown_err"] = TypeErr
        pre_fns.append((name, coerce_calc(name, decl, t, f)))
        schema[name] = decl

    # pipeline-level pre calcs
    for name, node, decl, stage in calcs:
        if stage != "pre":
            continue
        if name in schema:
            raise DSLError("calc %r collides with an existing field" % name)
        if name in agg_aliases:
            raise DSLError("calc %r collides with an aggregate alias" % name)
        t, f = compile_expr(node, schema)
        pre_fns.append((name, coerce_calc(name, decl, t, f)))
        schema[name] = decl

    ops = []
    for op in prog["ops"]:
        if op[0] == "filter":
            t, f = compile_expr(op[1], schema)
            if t != BOOL:
                raise TypeErr("filter expression must be boolean, got %s" % type_name(t))
            ops.append(("filter", f))
        else:
            t, f = compile_expr(op[1], schema)
            schema[op[2]] = t
            ops.append(("apply", f, op[2]))
    group_cols = prog["group_by"] or []
    for c in group_cols:
        if c not in schema:
            if c in agg_aliases:
                raise DSLError("aggregate alias %r cannot be used in group_by" % c)
            raise TypeErr("unknown group_by column %r" % c)
    window = prog["window"]
    if window is not None:
        if schema.get("timestamp") != TS:
            raise TypeErr("window requires a timestamp column 'timestamp'")
    agg_types = {}
    for fn, col, alias in prog["aggs"]:
        if col is None:
            agg_types[alias] = INT
            continue
        if col not in schema:
            raise TypeErr("unknown column %r in aggregate" % col)
        if fn == "count":
            agg_types[alias] = INT
            continue
        if not is_num(schema[col]) and col in INFERRED_NULL_COLS and \
                schema[col] == STRING:
            agg_types[alias] = FLOAT
            continue
        if not is_num(schema[col]):
            raise TypeErr("aggregate %s() requires numeric column, %r is %s" %
                          (fn, col, type_name(schema[col])))
        if fn == "count":
            agg_types[alias] = INT
        elif fn in AGG_INT_PRESERVING:
            agg_types[alias] = schema[col]
        else:
            agg_types[alias] = FLOAT

    # post-agg calcs: compile against output environment
    post_env = {}
    if window is not None:
        post_env["window_start"] = TS
        post_env["window_end"] = TS
    for c in group_cols:
        post_env[c] = schema[c]
    for alias, t in agg_types.items():
        if alias in post_env:
            raise DSLError("aggregate alias %r collides with a key" % alias)
        post_env[alias] = t
    post_fns = []
    CTX["stage"] = "post_agg"
    for name, node, decl, stage in calcs:
        if stage != "post_agg":
            continue
        if name in post_env:
            raise DSLError("calc %r collides with an existing field" % name)
        t, f = compile_expr(node, post_env)
        post_fns.append((name, coerce_calc(name, decl, t, f)))
        post_env[name] = decl
    CTX["stage"] = "pre"

    # execute (row by row; row-level failures become bad records)
    cur = []
    for r in rows:
        r2 = dict(r)
        try:
            ok = True
            for name, f in pre_fns:
                r2[name] = f(r2)
            for op in ops:
                if op[0] == "filter":
                    if op[1](r2) is not True:
                        ok = False
                        break
                else:
                    r2[op[2]] = op[1](r2)
        except TypeErr as e:
            if bad is None:
                raise
            bad.append(make_bad(r.get(SRC_KEY), "TYPE_ERROR", e.msg))
            continue
        except RuntimeErr as e:
            if bad is None:
                raise
            bad.append(make_bad(r.get(SRC_KEY), "RUNTIME_ERROR", e.msg))
            continue
        except (ArithmeticError, ValueError, TypeError) as e:
            if bad is None:
                raise RuntimeErr(str(e))
            bad.append(make_bad(r.get(SRC_KEY), "RUNTIME_ERROR", str(e)))
            continue
        if ok:
            cur.append(r2)
    if bad and CTX.get("strict"):
        return None

    groups = {}
    order = []
    if CTX.get("null_ts_bad") and window is not None:
        kept = []
        for r in cur:
            if r.get("timestamp") is None:
                if bad is not None:
                    bad.append(make_bad(r.get(SRC_KEY), "MISSING_REQUIRED_FIELD",
                                        "row has no timestamp after join "
                                        "projection; cannot be windowed",
                                        "timestamp"))
                continue
            kept.append(r)
        cur = kept
    for r in cur:
        key = []
        if window is not None:
            ts = r.get("timestamp")
            if ts is None:
                continue
            secs = (ts - EPOCH) // timedelta(seconds=1)
            key.append((secs // window) * window)
        for c in group_cols:
            key.append(r.get(c))
        key = tuple(key)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(r)

    aggs_sorted = sorted(prog["aggs"], key=lambda a: a[2])

    def compute(rs):
        out = {}
        for fn, col, alias in aggs_sorted:
            if col is None:
                out[alias] = len(rs)
            else:
                vals = [r.get(col) for r in rs]
                vals = [v for v in vals if v is not None]
                try:
                    v = aggregate(fn, vals)
                    if agg_types.get(alias) == FLOAT and \
                            isinstance(v, int) and not isinstance(v, bool):
                        v = float(v)
                    out[alias] = json_value(v)
                except OverflowError:
                    raise RuntimeErr("numeric overflow in aggregate")
        return out

    single = window is None and not group_cols
    envs = []
    if single:
        envs.append(compute(cur))
    else:
        keys = sorted(order, key=lambda k: tuple(sort_key(v) for v in k))
        for k in keys:
            env = {}
            idx = 0
            if window is not None:
                start = EPOCH + timedelta(seconds=k[0])
                env["window_start"] = start
                env["window_end"] = start + timedelta(seconds=window)
                idx = 1
            for c in group_cols:
                env[c] = k[idx]
                idx += 1
            env.update(compute(groups[k]))
            envs.append(env)

    post_names = sorted(n for n, _ in post_fns)
    if post_fns:
        CTX["post_rows"] = envs
        for name, f in post_fns:
            vals = []
            for i, env in enumerate(envs):
                CTX["idx"] = i
                vals.append(f(env))
            for env, v in zip(envs, vals):
                env[name] = v
        CTX["post_rows"] = None

    result = []
    for env in envs:
        obj = {}
        if window is not None:
            obj["window_start"] = fmt_ts(env["window_start"])
            obj["window_end"] = fmt_ts(env["window_end"])
        for c in group_cols:
            obj[c] = json_value(env[c])
        for fn, col, alias in aggs_sorted:
            obj[alias] = json_value(env[alias])
        for n in post_names:
            obj[n] = json_value(env[n])
        result.append(obj)
    if single:
        return result[0]
    return result


# --------------------------------------------------------------------------
# Schema / pipeline documents
# --------------------------------------------------------------------------
IDENT_PAT = r"[A-Za-z_][A-Za-z0-9_]*"


def match_brace(text, pos):
    """text[pos] == '{'; return index of the matching '}'."""
    depth = 0
    in_str = None
    for i in range(pos, len(text)):
        ch = text[i]
        if in_str:
            if ch == in_str:
                in_str = None
        elif ch in "'\"":
            in_str = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
    raise DSLError("unbalanced '{'")


def is_document(text):
    clean = "\n".join(strip_comment(l) for l in text.splitlines())
    m = re.match(r"\s*(" + IDENT_PAT + r")", clean)
    return bool(m) and m.group(1) in ("schema", "pipeline")


def parse_type(p):
    tn = p.expect_ident()
    if tn not in TYPE_NAMES:
        raise DSLError("unknown type %r" % tn)
    return TYPE_NAMES[tn]


def parse_schema_body(body):
    p = Parser(tokenize(body))
    fields = []
    while not p.at_end():
        if p.is_op(";") or p.is_op(","):
            p.i += 1
            continue
        name = p.expect_ident()
        p.expect_op(":")
        t = parse_type(p)
        node = None
        if p.is_op("="):
            p.i += 1
            node = p.expr()
        fields.append((name, t, node))
    return fields


def parse_literal(p):
    t = p.next()
    neg = False
    if t.kind == "op" and t.val in ("-", "+"):
        neg = t.val == "-"
        t = p.next()
        if t.kind not in ("int", "float"):
            raise DSLError("invalid literal")
    if t.kind == "int":
        return INT, (-t.val if neg else t.val)
    if t.kind == "float":
        return FLOAT, (-t.val if neg else t.val)
    if t.kind == "str":
        return STRING, t.val
    if t.kind == "id" and t.val in ("true", "false"):
        return BOOL, t.val == "true"
    raise DSLError("invalid literal %r" % t.val)


def parse_params_body(body):
    p = Parser(tokenize(body))
    params = []
    names = set()
    while not p.at_end():
        if p.is_op(";") or p.is_op(","):
            p.i += 1
            continue
        name = p.expect_ident()
        if name in names:
            raise DSLError("duplicate parameter %r" % name)
        names.add(name)
        t = None
        default = None
        has_default = False
        if p.is_op(":"):
            p.i += 1
            t = parse_type(p)
        if p.is_op("="):
            p.i += 1
            default = parse_literal(p)
            has_default = True
        params.append((name, t, has_default, default))
    return params


def parse_document(text):
    clean = "\n".join(strip_comment(l) for l in text.splitlines())
    pos = 0
    schemas = {}
    pipeline = None
    hdr_schema = re.compile(r"schema\s+(" + IDENT_PAT + r")(?:\s+extends\s+("
                            + IDENT_PAT + r"))?\s*\{")
    hdr_pipe = re.compile(r"pipeline\s+(" + IDENT_PAT + r")\s+using\s+("
                          + IDENT_PAT + r")\s*\{")
    while True:
        while pos < len(clean) and clean[pos].isspace():
            pos += 1
        if pos >= len(clean):
            break
        m = hdr_schema.match(clean, pos)
        if m:
            name, base = m.group(1), m.group(2)
            if name in schemas:
                raise DSLError("duplicate schema %r" % name)
            close = match_brace(clean, m.end() - 1)
            schemas[name] = (base, parse_schema_body(clean[m.end():close]))
            pos = close + 1
            continue
        m = hdr_pipe.match(clean, pos)
        if m:
            if pipeline is not None:
                raise DSLError("only one pipeline block is allowed")
            close = match_brace(clean, m.end() - 1)
            pipeline = (m.group(1), m.group(2), clean[m.end():close])
            pos = close + 1
            continue
        raise DSLError("expected 'schema' or 'pipeline' block near %r" %
                       clean[pos:pos + 30])
    if pipeline is None:
        raise DSLError("exactly one pipeline block is required")
    pname, using, body = pipeline
    params = []
    pm = re.search(r"(?m)^\s*params\s*\{", body)
    if pm:
        close = match_brace(body, pm.end() - 1)
        params = parse_params_body(body[pm.end():close])
        body = body[:pm.start()] + "\n" + body[close + 1:]
        if re.search(r"(?m)^\s*params\s*\{", body):
            raise DSLError("multiple params blocks")
    body, multi = extract_multi(body)
    prog = parse_statements(split_statements(body), allow_calc=True)
    seen = set()
    for c in prog["calcs"]:
        if c[0] in seen:
            raise DSLError("duplicate calc %r" % c[0])
        seen.add(c[0])
    return {"schemas": schemas, "using": using, "params": params, "prog": prog,
            "multi": multi, "name": pname}


def col_refs(node, out):
    if isinstance(node, tuple):
        if node and node[0] == "col":
            out.add(node[1])
            return out
        for x in node:
            col_refs(x, out)
    elif isinstance(node, list):
        for x in node:
            col_refs(x, out)
    return out


def resolve_schema(name, schemas, stack=()):
    if name not in schemas:
        raise DSLError("unknown schema %r" % name)
    if name in stack:
        raise DSLError("circular schema inheritance involving %r" % name)
    base, fields = schemas[name]
    if base is not None:
        btypes, bexprs, border = resolve_schema(base, schemas, stack + (name,))
    else:
        btypes, bexprs, border = {}, {}, []
    types = dict(btypes)
    exprs = dict(bexprs)
    order = list(border)
    inherited = set(btypes)
    seen = set()
    for fname, t, node in fields:
        if fname in seen:
            raise DSLError("duplicate field %r in schema %r" % (fname, name))
        if fname in inherited:
            old = types[fname]
            if not (t == old or (old == INT and t == FLOAT)):
                raise TypeErr("illegal override of %r in schema %r: %s -> %s" %
                              (fname, name, type_name(old), type_name(t)))
        allowed = frozenset(inherited | seen)
        seen.add(fname)
        if node is not None:
            for ref in col_refs(node, set()):
                if ref not in allowed:
                    raise DSLError("schema field %r references unknown or "
                                   "forward field %r" % (fname, ref))
            exprs[fname] = node
            order = [o for o in order if o[0] != fname] + [(fname, allowed)]
        types[fname] = t
    return types, exprs, order


def parse_param_value(raw, t, tz):
    s = raw.strip()
    try:
        if t == STRING:
            return raw
        if t == INT:
            if not INT_RE.match(s):
                raise ValueError(s)
            return int(s)
        if t == FLOAT:
            if not FLOAT_RE.match(s):
                raise ValueError(s)
            v = float(s)
            if not math.isfinite(v):
                raise ValueError(s)
            return v
        if t == BOOL:
            if s.lower() not in ("true", "false"):
                raise ValueError(s)
            return s.lower() == "true"
        if t == TS:
            return parse_iso(s, tz)
    except (ValueError, OverflowError):
        pass
    raise TypeErr("cannot parse %r as %s" % (raw, type_name(t)))


def resolve_params(decls, cli, tz):
    out = {}
    for name, t, has_default, default in decls:
        if t is None:
            t = default[0] if has_default else STRING
        if name in cli:
            out[name] = (t, parse_param_value(cli[name], t, tz))
            continue
        if not has_default:
            raise DSLError("parameter %r has no default and was not provided"
                           % name)
        dt, dv = default
        if dt == t:
            out[name] = (t, dv)
        elif t == FLOAT and dt == INT:
            out[name] = (t, float(dv))
        elif t == TS and dt == STRING:
            out[name] = (t, parse_param_value(dv, TS, tz))
        else:
            raise TypeErr("default for parameter %r must be %s, got %s" %
                          (name, type_name(t), type_name(dt)))
    return out


# --------------------------------------------------------------------------
# Minimal YAML subset parser (fallback when PyYAML is unavailable)
# --------------------------------------------------------------------------
class _YamlError(Exception):
    pass


def _yaml_strip_comment(line):
    in_s = None
    for i, ch in enumerate(line):
        if in_s:
            if ch == in_s:
                in_s = None
        elif ch in "'\"":
            if i == 0 or line[i - 1] in " \t[{,:-":
                in_s = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


_YINT = re.compile(r"^[-+]?\d+$")
_YFLOAT = re.compile(r"^[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?$")


def _yaml_plain(s):
    low = s.lower()
    if low in ("null", "~", ""):
        return None
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if _YINT.match(s):
        return int(s)
    if _YFLOAT.match(s):
        return float(s)
    if low in (".inf", "+.inf"):
        return float("inf")
    if low == "-.inf":
        return float("-inf")
    if low == ".nan":
        return float("nan")
    return s


def _yaml_quoted(s, pos):
    q = s[pos]
    i = pos + 1
    out = []
    while i < len(s):
        ch = s[i]
        if q == "'" and ch == "'":
            if i + 1 < len(s) and s[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            return "".join(out), i + 1
        if q == '"' and ch == "\\":
            if i + 1 >= len(s):
                break
            esc = s[i + 1]
            out.append({"n": "\n", "t": "\t", '"': '"', "\\": "\\",
                        "/": "/", "r": "\r", "0": "\0"}.get(esc, esc))
            i += 2
            continue
        if q == '"' and ch == '"':
            return "".join(out), i + 1
        out.append(ch)
        i += 1
    raise _YamlError("unterminated quoted string")


def _yaml_flow(s):
    pos = [0]

    def ws():
        while pos[0] < len(s) and s[pos[0]].isspace():
            pos[0] += 1

    def value(is_key=False):
        ws()
        if pos[0] >= len(s):
            raise _YamlError("unexpected end of flow collection")
        c = s[pos[0]]
        if c == "[":
            pos[0] += 1
            out = []
            ws()
            if pos[0] < len(s) and s[pos[0]] == "]":
                pos[0] += 1
                return out
            while True:
                out.append(value())
                ws()
                if pos[0] >= len(s):
                    raise _YamlError("unterminated '['")
                if s[pos[0]] == ",":
                    pos[0] += 1
                    ws()
                    if pos[0] < len(s) and s[pos[0]] == "]":
                        pos[0] += 1
                        return out
                    continue
                if s[pos[0]] == "]":
                    pos[0] += 1
                    return out
                raise _YamlError("expected ',' or ']'")
        if c == "{":
            pos[0] += 1
            out = {}
            ws()
            if pos[0] < len(s) and s[pos[0]] == "}":
                pos[0] += 1
                return out
            while True:
                k = value(is_key=True)
                ws()
                if pos[0] < len(s) and s[pos[0]] == ":":
                    pos[0] += 1
                    v = value()
                else:
                    v = None
                if isinstance(k, (list, dict)):
                    raise _YamlError("unhashable key")
                out[k] = v
                ws()
                if pos[0] >= len(s):
                    raise _YamlError("unterminated '{'")
                if s[pos[0]] == ",":
                    pos[0] += 1
                    ws()
                    if pos[0] < len(s) and s[pos[0]] == "}":
                        pos[0] += 1
                        return out
                    continue
                if s[pos[0]] == "}":
                    pos[0] += 1
                    return out
                raise _YamlError("expected ',' or '}'")
        if c in "'\"":
            v, pos[0] = _yaml_quoted(s, pos[0])
            return v
        start = pos[0]
        while pos[0] < len(s):
            ch = s[pos[0]]
            if ch in ",]}":
                break
            if ch == ":" and (is_key or pos[0] + 1 >= len(s)
                              or s[pos[0] + 1] in " ,]}"):
                break
            pos[0] += 1
        return _yaml_plain(s[start:pos[0]].strip())

    v = value()
    ws()
    if pos[0] != len(s):
        raise _YamlError("trailing characters after flow collection")
    return v


def _yaml_scalar(s):
    s = s.strip()
    if not s:
        return None
    if s[0] in "[{":
        return _yaml_flow(s)
    if s[0] in "'\"":
        v, end = _yaml_quoted(s, 0)
        if s[end:].strip():
            raise _YamlError("trailing characters after quoted string")
        return v
    if s[0] in "&*!|>%@`":
        raise _YamlError("unsupported YAML construct %r" % s)
    return _yaml_plain(s)


def _yaml_split_key(content):
    """Return (key, rest) if content is 'key: rest', else None."""
    in_s = None
    depth = 0
    if content[:1] in "[{":
        return None
    for i, ch in enumerate(content):
        if in_s:
            if ch == in_s:
                in_s = None
            continue
        if ch in "'\"" and i == 0:
            in_s = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == ":" and depth == 0 and (i + 1 == len(content)
                                           or content[i + 1] in " \t"):
            key = content[:i].strip()
            if key[:1] in "'\"":
                key, _ = _yaml_quoted(key, 0)
            else:
                key = _yaml_plain(key)
            return key, content[i + 1:].strip()
    return None


def yaml_load(text):
    lines = []
    for raw in text.splitlines():
        if "\t" in raw[:len(raw) - len(raw.lstrip())]:
            raise _YamlError("tabs are not allowed for indentation")
        line = _yaml_strip_comment(raw).rstrip()
        if not line.strip():
            continue
        st = line.strip()
        if st in ("---", "...") or st.startswith("%"):
            continue
        lines.append([len(line) - len(line.lstrip()), line.strip()])

    def balance(content, i):
        # join continuation lines of multi-line flow collections
        while depth_of(content.replace("{", "(").replace("}", ")")) > 0:
            if i + 1 >= len(lines):
                raise _YamlError("unterminated flow collection")
            i += 1
            content += " " + lines[i][1]
        return content, i

    def is_seq(c):
        return c == "-" or c.startswith("- ")

    def block(i, ind):
        if i >= len(lines):
            return None, i
        if is_seq(lines[i][1]):
            out = []
            while i < len(lines) and lines[i][0] == ind and is_seq(lines[i][1]):
                rest = lines[i][1][1:].strip()
                if not rest:
                    if i + 1 < len(lines) and lines[i + 1][0] > ind:
                        v, i = block(i + 1, lines[i + 1][0])
                    else:
                        v, i = None, i + 1
                    out.append(v)
                    continue
                kv = _yaml_split_key(rest) if rest[0] not in "'\"[{" or \
                    _yaml_split_key(rest) else None
                if kv is not None:
                    lines[i] = [ind + (len(lines[i][1]) - len(rest)), rest]
                    v, i = block(i, lines[i][0])
                    out.append(v)
                    continue
                rest, i = balance(rest, i)
                out.append(_yaml_scalar(rest))
                i += 1
            if i < len(lines) and lines[i][0] > ind:
                raise _YamlError("bad indentation")
            return out, i
        out = {}
        while i < len(lines) and lines[i][0] == ind:
            content = lines[i][1]
            if is_seq(content):
                raise _YamlError("unexpected sequence item")
            kv = _yaml_split_key(content)
            if kv is None:
                raise _YamlError("expected 'key: value' near %r" % content)
            k, rest = kv
            if isinstance(k, (list, dict)):
                raise _YamlError("unhashable key")
            if k in out:
                raise _YamlError("duplicate key %r" % k)
            if rest:
                rest, i = balance(rest, i)
                out[k] = _yaml_scalar(rest)
                i += 1
            else:
                i += 1
                if i < len(lines) and (lines[i][0] > ind or
                                       (lines[i][0] == ind and
                                        is_seq(lines[i][1]))):
                    out[k], i = block(i, lines[i][0])
                else:
                    out[k] = None
        if i < len(lines) and lines[i][0] > ind:
            raise _YamlError("bad indentation near %r" % lines[i][1])
        return out, i

    if not lines:
        return None
    if lines[0][1][:1] in "[{" and len(lines) >= 1:
        content, j = balance(lines[0][1], 0)
        if j + 1 != len(lines):
            raise _YamlError("trailing content")
        return _yaml_flow(content)
    v, i = block(0, lines[0][0])
    if i != len(lines):
        raise _YamlError("bad indentation near %r" % lines[i][1])
    return v


# --------------------------------------------------------------------------
# Ingest config
# --------------------------------------------------------------------------
FORMATS = ("auto", "csv", "tsv", "parquet")
JOIN_TYPES = ("inner", "left", "right", "full")


def make_tz(name, err):
    try:
        if name.upper() in ("UTC", "Z"):
            return timezone.utc
        if ZoneInfo is None:
            raise ValueError
        return ZoneInfo(name)
    except Exception:
        raise err("unknown timezone %r" % name)


def read_ingest_config(path):
    if not os.path.exists(path):
        raise ConfigErr("ingest config not found: %s" % path)
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        raise IOErr("cannot read ingest config %s: %s" % (path, e))
    low = path.lower()
    stripped = text.strip()
    if not stripped:
        raise ConfigErr("ingest config %s is empty" % path)
    data = None
    if low.endswith(".json") or (stripped[0] in "{[" and
                                 not low.endswith((".yaml", ".yml"))):
        try:
            data = json.loads(text)
        except ValueError as e:
            if low.endswith(".json"):
                raise ConfigErr("malformed JSON ingest config: %s" % e)
            data = None
    if data is None:
        try:
            import yaml  # type: ignore
            try:
                data = yaml.safe_load(text)
            except yaml.YAMLError as e:
                raise ConfigErr("malformed YAML ingest config: %s" %
                                str(e).replace("\n", " "))
        except ImportError:
            try:
                data = yaml_load(text)
            except _YamlError as e:
                raise ConfigErr("malformed YAML ingest config: %s" % e)
    return data


def _str_list(v, what, allow_str=True):
    if allow_str and isinstance(v, str):
        return [v]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ConfigErr("%s must be a list of strings" % what)
    return list(v)


def _str_map(v, what):
    if v is None:
        return {}
    if not isinstance(v, dict) or not all(
            isinstance(k, str) and isinstance(x, str) for k, x in v.items()):
        raise ConfigErr("%s must be a mapping of strings" % what)
    return dict(v)


def validate_config(data, cli):
    if not isinstance(data, dict):
        raise ConfigErr("ingest config must be a mapping with 'sources'")
    srcs = data.get("sources")
    if not isinstance(srcs, list) or not srcs:
        raise ConfigErr("ingest config requires a non-empty 'sources' list")
    out = []
    names = set()
    for k, s in enumerate(srcs):
        if not isinstance(s, dict):
            raise ConfigErr("sources[%d] must be a mapping" % k)
        name = s.get("name")
        if not isinstance(name, str) or not re.fullmatch(IDENT_PAT, name):
            raise ConfigErr("sources[%d].name must be an identifier" % k)
        if name in names:
            raise ConfigErr("duplicate source name %r" % name)
        names.add(name)
        w = "source %r" % name
        if "inputs" not in s or s["inputs"] is None:
            raise ConfigErr("%s: 'inputs' is required" % w)
        inputs = _str_list(s["inputs"], w + ": inputs")
        if not inputs or any(not x.strip() for x in inputs):
            raise ConfigErr("%s: 'inputs' must be non-empty" % w)
        rec = s.get("recursive", cli["recursive"])
        if not isinstance(rec, bool):
            raise ConfigErr("%s: 'recursive' must be a boolean" % w)
        fmt = s.get("format", cli["format"])
        if not isinstance(fmt, str) or fmt.strip().lower() not in FORMATS:
            raise ConfigErr("%s: invalid format %r" % (w, fmt))
        fmt = fmt.strip().lower()
        schema = s.get("schema")
        if schema is not None and (not isinstance(schema, str)
                                   or not re.fullmatch(IDENT_PAT, schema)):
            raise ConfigErr("%s: 'schema' must be a schema name" % w)
        prec = s.get("precedence", 0)
        if isinstance(prec, bool) or not isinstance(prec, int):
            if isinstance(prec, float) and prec.is_integer():
                prec = int(prec)
            else:
                raise ConfigErr("%s: 'precedence' must be an integer" % w)
        tz = cli["tz"]
        if s.get("tz") is not None:
            if not isinstance(s["tz"], str):
                raise ConfigErr("%s: 'tz' must be a string" % w)
            tz = make_tz(s["tz"], ConfigErr)
        nulls = cli["nulls"]
        if s.get("nulls") is not None:
            if isinstance(s["nulls"], str):
                lst = [x.strip() for x in s["nulls"].split(",")]
            else:
                lst = _str_list(s["nulls"], w + ": nulls", False)
            nulls = frozenset([""] + lst)
        ts_fmt = cli["ts_fmt"]
        tsf = s.get("timestamp_format", s.get("timestamp-format"))
        if tsf is not None:
            if not isinstance(tsf, str):
                raise ConfigErr("%s: 'timestamp_format' must be a string" % w)
            ts_fmt = tsf
        mapping = s.get("mapping") or {}
        if not isinstance(mapping, dict):
            raise ConfigErr("%s: 'mapping' must be a mapping" % w)
        bad_keys = set(mapping) - {"rename", "cast", "defaults", "drop"}
        if bad_keys:
            raise ConfigErr("%s: unknown mapping directive(s) %s" %
                            (w, ", ".join(sorted(map(str, bad_keys)))))
        rename = _str_map(mapping.get("rename"), w + ": mapping.rename")
        if len(set(rename.values())) != len(rename):
            raise ConfigErr("%s: mapping.rename has duplicate targets" % w)
        cast_raw = _str_map(mapping.get("cast"), w + ": mapping.cast")
        cast = {}
        for c, t in cast_raw.items():
            tn = t.strip().lower()
            if tn not in TYPE_NAMES:
                raise ConfigErr("%s: cannot cast %r to unknown type %r" %
                                (w, c, t))
            cast[c] = TYPE_NAMES[tn]
        defaults = mapping.get("defaults") or {}
        if not isinstance(defaults, dict) or not all(
                isinstance(k2, str) for k2 in defaults):
            raise ConfigErr("%s: mapping.defaults must be a mapping" % w)
        for k2, v in defaults.items():
            if isinstance(v, (list, dict)):
                raise ConfigErr("%s: default for %r must be a scalar" % (w, k2))
        drop = []
        if mapping.get("drop") is not None:
            drop = _str_list(mapping["drop"], w + ": mapping.drop")
        required = []
        if s.get("required") is not None:
            required = _str_list(s["required"], w + ": required")
        out.append({"name": name, "inputs": inputs, "recursive": rec,
                    "format": fmt, "schema": schema, "precedence": prec,
                    "tz": tz, "nulls": nulls, "ts_fmt": ts_fmt,
                    "rename": rename, "cast": cast, "defaults": dict(defaults),
                    "drop": drop, "required": required, "index": k})
    return out


def expand_pattern(pat, recursive, fmt, base_dir):
    cands = [pat]
    if not os.path.isabs(pat) and base_dir and \
            os.path.abspath(base_dir) != os.path.abspath("."):
        cands.append(os.path.join(base_dir, pat))
    for c in cands:
        found = []
        if os.path.exists(c) and not os.path.isfile(c) and \
                not os.path.isdir(c):
            for p0, f0, g0 in resolve_inputs([c], recursive, fmt):
                found.append((p0, f0, g0))
        elif os.path.isfile(c):
            det = classify(c, fmt, True)
            found.append((c, det[0], det[1]))
        elif os.path.isdir(c):
            for p in list_dir(c, recursive):
                det = classify(p, fmt, False)
                if det:
                    found.append((p, det[0], det[1]))
        elif GLOB_CHARS.search(c):
            ms = set(glob.glob(c, recursive=True))
            if recursive and "**" not in c:
                d, b = os.path.split(c)
                ms.update(glob.glob(os.path.join(d or ".", "**", b),
                                    recursive=True))
            for m in sorted(ms):
                if os.path.isfile(m):
                    det = classify(m, fmt, False)
                    if det:
                        found.append((m, det[0], det[1]))
                elif os.path.isdir(m):
                    for p in list_dir(m, recursive):
                        det = classify(p, fmt, False)
                        if det:
                            found.append((p, det[0], det[1]))
        else:
            continue
        if found or c == cands[-1]:
            return found
    if not GLOB_CHARS.search(pat):
        raise IOErr("input not found: %s" % pat)
    return []


def assign_files(sources, base_dir):
    claims = {}
    for s in sources:
        for pat in s["inputs"]:
            for p, fmt, gz in expand_pattern(pat, s["recursive"], s["format"],
                                             base_dir):
                key = os.path.normcase(os.path.realpath(p))
                claims.setdefault(key, {})
                prev = claims[key].get(s["name"])
                disp = os.path.normpath(p)
                if prev is None or disp < prev[0]:
                    claims[key][s["name"]] = (disp, fmt, gz, s["precedence"])
    out = {s["name"]: [] for s in sources}
    for key, by_src in claims.items():
        best = min(v[3] for v in by_src.values())
        winners = sorted(n for n, v in by_src.items() if v[3] == best)
        if len(winners) > 1:
            raise ConfigErr("file %s matches sources %s with equal precedence "
                            "%d" % (by_src[winners[0]][0],
                                    ", ".join(repr(w) for w in winners), best))
        disp, fmt, gz, _ = by_src[winners[0]]
        out[winners[0]].append((os.path.abspath(disp), disp, fmt, gz))
    for n in out:
        out[n] = [(d, f, g) for _a, d, f, g in sorted(out[n])]
    return out


# --------------------------------------------------------------------------
# Per-source ingestion: mapping -> schema validation -> required
# --------------------------------------------------------------------------
def _kind_of(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return BOOL
    if isinstance(v, int):
        return INT
    if isinstance(v, float):
        return FLOAT
    if isinstance(v, datetime):
        return TS
    return None   # raw text


def _norm_default(v, tz):
    import datetime as _dtmod
    if isinstance(v, datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=tz)
        return v.astimezone(timezone.utc)
    if isinstance(v, _dtmod.date):
        return datetime(v.year, v.month, v.day, tzinfo=tz).astimezone(
            timezone.utc)
    return v


def convert_value(v, kind, t, nulls, tz, ts_fmt, col, code="PARSE_TYPE_MISMATCH"):
    """Convert a (value, kind) pair to type t; kind None = raw text."""
    if v is None:
        return None
    if kind is None or (kind == STRING and isinstance(v, str)):
        if t == STRING:
            return v
        try:
            return conv_text(v, t, nulls, tz, ts_fmt, col)
        except BadRecord as e:
            raise BadRecord(e.code if t == TS else code, e.msg, col, v)
    if kind == t:
        return v
    if kind == INT and t == FLOAT:
        return float(v)
    kname = kind[1] if isinstance(kind, tuple) else type_name(kind)
    raise BadRecord(code, "column %r of type %s cannot be read as %s" %
                    (col, kname, type_name(t)), col, v)


def cast_value(v, kind, t, nulls, tz, ts_fmt, col):
    if v is None:
        return None
    if kind is None or (kind == STRING and isinstance(v, str)):
        return convert_value(v, None, t, nulls, tz, ts_fmt, col)
    if kind == t:
        return v
    if t == STRING:
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, datetime):
            return fmt_ts(v)
        if isinstance(v, (int, float)):
            return fmt_num_str(v)
    if t == FLOAT and kind in (INT, BOOL):
        return float(v)
    if t == INT and kind in (FLOAT, BOOL):
        if isinstance(v, float) and not math.isfinite(v):
            raise BadRecord("PARSE_TYPE_MISMATCH", "cannot cast non-finite "
                            "value in column %r to int" % col, col, v)
        return int(v)
    if t == BOOL and kind in (INT, FLOAT):
        return bool(v)
    kname = kind[1] if isinstance(kind, tuple) else type_name(kind)
    raise BadRecord("PARSE_TYPE_MISMATCH", "cannot cast column %r of type %s "
                    "to %s" % (col, kname, type_name(t)), col, v)


def ingest_source(src, files, types):
    RUN["cur_source"] = src["name"]
    sch, rows, bad = _ingest_source(src, files, types)
    note_watermark(src["name"], rows)
    return sch, rows, bad


def _ingest_source(src, files, types):
    """Read + map + validate one source. types: physical name->type or None
    (infer). Returns (schema, rows, bad)."""
    tz, nulls, ts_fmt = src["tz"], src["nulls"], src["ts_fmt"]
    datas = []
    for path, fmt, gz in files:
        datas.append(read_file(path, fmt, gz, tz))

    def isnull_text(s):
        return s is None or s.strip() == "" or s in nulls or s.strip() in nulls

    defaults = {k: _norm_default(v, tz) for k, v in src["defaults"].items()}
    mapped = []
    bad = []
    for fd in datas:
        if fd.fmt == "parquet":
            for i, _ in fd.records:
                rec = {}
                for c in fd.columns:
                    kind, vals = fd.pq_cols[c]
                    v = vals[i]
                    if kind == "null" or (kind == STRING and isinstance(v, str)
                                          and (v in nulls or v.strip() in nulls)):
                        v = None
                    rec[c] = (v, kind)
                mapped.append(((fd.path, None, i), rec, None))
        else:
            for line, r in fd.records:
                rec = {}
                for j, c in enumerate(fd.columns):
                    v = r[j] if j < len(r) else None
                    rec[c] = (None if isnull_text(v) else v, None)
                mapped.append(((fd.path, line, None), rec,
                               delim_join(r, fd.fmt)))

    staged = []
    for key, rec, raw in mapped:
        try:
            for c in src["drop"]:
                rec.pop(c, None)
            if src["rename"]:
                new = {}
                for c, v in rec.items():
                    new[src["rename"].get(c, c)] = v
                rec = new
            for c, t in src["cast"].items():
                if c in rec:
                    v, k = rec[c]
                    rec[c] = (cast_value(v, k, t, nulls, tz, ts_fmt, c), t)
            for c, v in defaults.items():
                if c not in rec or rec[c][0] is None:
                    rec[c] = (v, _kind_of(v))
        except BadRecord as e:
            bad.append(make_bad(key, e.code, e.msg, e.column, e.value, raw=raw))
            continue
        staged.append((key, rec, raw))

    if types is None:
        order = []
        for _k, rec, _r in staged:
            for c in rec:
                if c not in order:
                    order.append(c)
        types = {}
        for c in order:
            if c in CORE_TYPES:
                types[c] = CORE_TYPES[c]
                continue
            kinds = set()
            texts = []
            for _k, rec, _r in staged:
                if c in rec and rec[c][0] is not None:
                    if rec[c][1] is None:
                        texts.append(rec[c][0])
                    else:
                        kinds.add(rec[c][1])
            if texts:
                kinds.add(infer_type(texts))
            kinds.discard("null")
            if not kinds:
                types[c] = STRING
                INFERRED_NULL_COLS.add(c)
            elif len(kinds) == 1 and next(iter(kinds)) in TYPE_NAMES.values():
                types[c] = next(iter(kinds))
            elif kinds <= {INT, FLOAT}:
                types[c] = FLOAT
            else:
                types[c] = STRING

    rows = []
    for key, rec, raw in staged:
        row = {}
        try:
            for c, t in types.items():
                if c in rec:
                    v, k = rec[c]
                    code = "PARQUET_TYPE_MISMATCH" if key[1] is None and \
                        k is not None else "PARSE_TYPE_MISMATCH"
                    row[c] = convert_value(v, k, t, nulls, tz, ts_fmt, c, code)
                else:
                    row[c] = None
            for c in src["required"]:
                v = row.get(c, rec.get(c, (None, None))[0])
                if v is None:
                    raise BadRecord("MISSING_REQUIRED_FIELD", "required field "
                                    "%r is null or missing" % c, c)
        except BadRecord as e:
            bad.append(make_bad(key, e.code, e.msg, e.column, e.value, raw=raw))
            continue
        row[SRC_KEY] = key
        rows.append(row)
    return dict(types), rows, bad


# --------------------------------------------------------------------------
# Multi-source DSL: sources {}, with X {}, join ...
# --------------------------------------------------------------------------
REF_PAT = r"(?:\(\s*" + IDENT_PAT + r"\s*(?:⋈|\*|&|join)\s*" + IDENT_PAT + \
    r"\s*\)|" + IDENT_PAT + r")"
JOIN_CONT = {"on", "within", "type", "project", "as", "with"}


def top_line_starts(text):
    out = []
    depth = 0
    in_s = None
    at_ls = True
    for i, ch in enumerate(text):
        if in_s:
            if ch == in_s or ch == "\n":
                in_s = None
                if ch == "\n":
                    at_ls = True
            continue
        if ch == "\n":
            at_ls = True
            continue
        if ch.isspace():
            continue
        if at_ls and depth == 0:
            m = re.match(IDENT_PAT, text[i:i + 64])
            out.append((i, m.group() if m else ch))
        at_ls = False
        if ch in "'\"":
            in_s = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
    return out


def parse_sources_body(body):
    p = Parser(tokenize(body))
    out = []
    while not p.at_end():
        if p.is_op(",") or p.is_op(";"):
            p.i += 1
            continue
        name = p.expect_ident()
        alias = name
        if p.is_id("as"):
            p.i += 1
            alias = p.expect_ident()
        out.append((name, alias))
    if not out:
        raise DSLError("sources {} block is empty")
    return out


def parse_with_body(alias, body):
    p = Parser(tokenize(body), qual=True)
    items = []
    while not p.at_end():
        if p.is_op(";") or p.is_op(","):
            p.i += 1
            continue
        t = p.peek()
        if t.kind != "id":
            raise DSLError("unexpected token %r in with %s {}" % (t.val, alias))
        kw = t.val
        p.i += 1
        if kw == "calc":
            name = p.expect_ident()
            p.expect_op("=")
            e = p.expr()
            p.expect_op(":")
            tn = p.expect_ident()
            if tn not in TYPE_NAMES:
                raise DSLError("unknown type %r" % tn)
            p.expect_op("@")
            if not p.is_id("stage"):
                raise DSLError("calc requires @stage(pre|post_agg)")
            p.i += 1
            p.expect_op("(")
            stage = p.expect_ident()
            if stage not in ("pre", "post_agg"):
                raise DSLError("invalid stage %r" % stage)
            p.expect_op(")")
            items.append(("calc", name, e, TYPE_NAMES[tn], stage))
        elif kw == "filter":
            p.expect_op("(")
            e = p.expr()
            p.expect_op(")")
            items.append(("filter", e))
        elif kw in ("group_by", "window", "aggregate", "apply", "join",
                    "sources", "with", "project"):
            raise DSLError("%s is not allowed inside with %s {}" % (kw, alias))
        else:
            raise DSLError("unknown statement %r in with %s {}" % (kw, alias))
    return items


def parse_join(seg):
    m = re.match(r"join\s+(" + REF_PAT + r")\s+with\s+(" + REF_PAT + r")(.*)$",
                 seg, re.S)
    if not m:
        raise DSLError("invalid join syntax: expected 'join <A> with <B> ...'")

    def ref(r):
        r = r.strip()
        if r.startswith("("):
            parts = re.findall(IDENT_PAT, r[1:-1])
            parts = [x for x in parts if x != "join"]
            return ("pair", parts[0], parts[1])
        return ("name", r)
    left, right, rest = ref(m.group(1)), ref(m.group(2)), m.group(3)
    pm = re.search(r"\bproject\s*\{", rest)
    if not pm:
        raise DSLError("join requires a project { ... } clause")
    header = rest[:pm.start()]
    close = match_brace(rest, pm.end() - 1)
    proj_body = rest[pm.end():close]
    tail = rest[close + 1:].strip()
    jalias = None
    if tail:
        tm = re.fullmatch(r"as\s+(" + IDENT_PAT + r")", tail)
        if not tm:
            raise DSLError("unexpected text after join project: %r" % tail)
        jalias = tm.group(1)
    within = None
    wms = list(re.finditer(r"\bwithin\s+(\d+)\s*([smhd])\b", header))
    if len(wms) > 1:
        raise DSLError("multiple within clauses in join")
    if wms:
        wm = wms[0]
        within = int(wm.group(1)) * {"s": 1, "m": 60, "h": 3600,
                                     "d": 86400}[wm.group(2)]
        header = header[:wm.start()] + " " + header[wm.end():]
    if re.search(r"\bwithin\b", header):
        raise DSLError("invalid within duration in join")
    p = Parser(tokenize(header), qual=True)
    on = None
    jtype = None
    while not p.at_end():
        if p.is_id("on"):
            if on is not None:
                raise DSLError("multiple on clauses in join")
            p.i += 1
            on = p.expr()
        elif p.is_id("type"):
            if jtype is not None:
                raise DSLError("multiple type clauses in join")
            p.i += 1
            t = p.peek()
            aliases_jt = {"full_outer": "full", "outer": "full",
                          "left_outer": "left", "right_outer": "right"}
            tv = t.val.lower() if t is not None and t.kind == "id" else None
            tv = aliases_jt.get(tv, tv)
            if tv not in JOIN_TYPES:
                raise DSLError("invalid join type %s" % (
                    "(missing)" if t is None else repr(t.val)))
            p.i += 1
            jtype = tv
            if jtype != "inner" and p.is_id("outer"):
                p.i += 1
        else:
            raise DSLError("unexpected token %r in join" % p.peek().val)
    if on is None:
        raise DSLError("join requires an on (...) clause")
    if jtype is None:
        raise DSLError("join requires a type <inner|left|right|full> clause")
    pp = Parser(tokenize(proj_body), qual=True)
    proj = []
    while not pp.at_end():
        if pp.is_op(",") or pp.is_op(";"):
            pp.i += 1
            continue
        e = pp.expr()
        if pp.is_id("as"):
            pp.i += 1
            name = pp.expect_ident()
        elif e[0] == "col":
            name = e[1].split(".")[-1]
        else:
            raise DSLError("project entry requires 'as <name>'")
        if not pp.at_end() and not (pp.is_op(",") or pp.is_op(";")):
            raise DSLError("expected ',' in project but found %r" %
                           pp.peek().val)
        proj.append((e, name))
    if not proj:
        raise DSLError("project {} must declare at least one column")
    names = [n for _e, n in proj]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        raise DSLError("duplicate column name(s) after project: %s" %
                       ", ".join(dup))
    return {"left": left, "right": right, "on": on, "within": within,
            "type": jtype, "project": proj, "alias": jalias}


def extract_multi(body):
    starts = top_line_starts(body)
    chars = list(body)
    sources = None
    withs = []
    joins = []
    first_other = None
    cur_end = 0

    def blank(a, b):
        for k in range(a, b):
            if chars[k] != "\n":
                chars[k] = " "
    for idx, (pos, word) in enumerate(starts):
        if pos < cur_end:
            continue
        if word == "sources":
            m = re.compile(r"sources\s*\{").match(body, pos)
            if not m:
                raise DSLError("invalid sources block")
            if sources is not None:
                raise DSLError("multiple sources blocks")
            if first_other is not None:
                raise DSLError("sources {} must appear before any other "
                               "statement")
            close = match_brace(body, m.end() - 1)
            sources = parse_sources_body(body[m.end():close])
            cur_end = close + 1
            blank(pos, cur_end)
            continue
        if word == "with":
            m = re.compile(r"with\s+(" + IDENT_PAT + r")\s*\{").match(body, pos)
            if not m:
                raise DSLError("invalid with block")
            close = match_brace(body, m.end() - 1)
            withs.append((m.group(1), parse_with_body(
                m.group(1), body[m.end():close])))
            cur_end = close + 1
            first_other = first_other if first_other is not None else pos
            blank(pos, cur_end)
            continue
        if word == "join":
            end = len(body)
            for pos2, word2 in starts[idx + 1:]:
                if word2 == "with" and re.compile(
                        r"with\s+" + IDENT_PAT + r"\s*\{").match(body, pos2):
                    end = pos2
                    break
                if word2 not in JOIN_CONT:
                    end = pos2
                    break
            joins.append(parse_join(body[pos:end].strip()))
            cur_end = end
            first_other = first_other if first_other is not None else pos
            blank(pos, cur_end)
            continue
        if first_other is None:
            first_other = pos
    if sources is None and not withs and not joins:
        return body, None
    if sources is None:
        raise DSLError("joins and with-blocks require a sources {} block")
    if not joins:
        raise DSLError("multi-source pipelines must combine sources with join")
    return "".join(chars), {"sources": sources, "withs": withs,
                            "joins": joins}


# --------------------------------------------------------------------------
# Multi-source planning + execution
# --------------------------------------------------------------------------
def _row_error(bad, r, e):
    if isinstance(e, TypeErr):
        code, msg = "TYPE_ERROR", e.msg
    elif isinstance(e, MTLError):
        code, msg = "RUNTIME_ERROR", e.msg
    else:
        code, msg = "RUNTIME_ERROR", str(e)
    if bad is None:
        raise e if isinstance(e, MTLError) else RuntimeErr(msg)
    bad.append(make_bad(r.get(SRC_KEY) if r else None, code, msg))


ROW_ERRORS = (TypeErr, RuntimeErr, ArithmeticError, ValueError, TypeError)


def scoped_env(schema, alias):
    env = dict(schema)
    for c, t in schema.items():
        env[alias + "." + c] = t
    return env


def compile_source(src_schema, types, exprs, calc_order, alias, steps):
    """Compile schema-level calcs + with-block steps for one alias."""
    schema = {n: types[n] for n in types if n not in exprs}
    fns = []
    for name, allowed in calc_order:
        env = {k: v for k, v in schema.items() if k in allowed}
        CTX["unknown_err"] = DSLError
        try:
            t, f = compile_expr(exprs[name], env)
        finally:
            CTX["unknown_err"] = TypeErr
        fns.append(("calc", name, coerce_calc(name, types[name], t, f)))
        schema[name] = types[name]
    for k, t in src_schema.items():
        if k not in schema:
            schema[k] = t
    for item in steps:
        env = scoped_env(schema, alias)
        if item[0] == "calc":
            _, name, node, decl, stage = item
            if stage != "pre":
                raise TypeErr("post_agg calc %r is not allowed inside with %s "
                              "{}" % (name, alias))
            if name in schema:
                raise DSLError("calc %r collides with an existing field of %s"
                               % (name, alias))
            t, f = compile_expr(node, env)
            fns.append(("calc", name, coerce_calc(name, decl, t, f)))
            schema[name] = decl
        else:
            t, f = compile_expr(item[1], env)
            if t != BOOL:
                raise TypeErr("filter expression must be boolean, got %s" %
                              type_name(t))
            fns.append(("filter", f))
    return schema, fns


def exec_source_steps(rows, fns, alias, bad):
    out = []
    for r in rows:
        r2 = dict(r)
        try:
            ok = True
            for fn in fns:
                if fn[0] == "calc":
                    if alias is None:
                        r2[fn[1]] = fn[2](r2)
                    else:
                        q = dict(r2)
                        for k, v in r2.items():
                            if isinstance(k, str):
                                q[alias + "." + k] = v
                        r2[fn[1]] = fn[2](q)
                else:
                    q = dict(r2)
                    for k, v in r2.items():
                        if isinstance(k, str):
                            q[alias + "." + k] = v
                    if fn[1](q) is not True:
                        ok = False
                        break
        except ROW_ERRORS as e:
            _row_error(bad, r, e)
            continue
        if ok:
            out.append(r2)
    return out


def _flatten_and(node, out):
    if node[0] == "and":
        _flatten_and(node[1], out)
        _flatten_and(node[2], out)
    else:
        out.append(node)
    return out


def compile_join(j, lname, lschema, rname, rschema):
    if lname == rname:
        raise DSLError("cannot join %r with itself without distinct aliases"
                       % lname)
    lcols, rcols = set(lschema), set(rschema)
    amb = lcols & rcols
    env = {}
    for c, t in lschema.items():
        env[lname + "." + c] = t
        if c not in amb:
            env[c] = t
    for c, t in rschema.items():
        env[rname + "." + c] = t
        if c not in amb:
            env[c] = t

    def check_refs(node, where):
        for ref in col_refs(node, set()):
            if "." in ref:
                q = ref.split(".", 1)[0]
                if q not in (lname, rname):
                    raise DSLError("unknown alias %r in join %s" % (q, where))
            elif ref in amb:
                raise DSLError("ambiguous column %r in join %s; qualify it "
                               "with %s. or %s." % (ref, where, lname, rname))

    def side(node):
        s = set()
        for ref in col_refs(node, set()):
            if "." in ref:
                s.add("L" if ref.split(".", 1)[0] == lname else "R")
            else:
                s.add("L" if ref in lcols else "R")
        return s

    check_refs(j["on"], "on clause")
    t, on_f = compile_expr(j["on"], env)
    if t != BOOL:
        raise TypeErr("join on predicate must be boolean, got %s" % type_name(t))
    if j["within"] is not None:
        if lschema.get("timestamp") != TS or rschema.get("timestamp") != TS:
            raise DSLError("within requires a timestamp column on both sides "
                           "of the join")
    lkeys, rkeys = [], []
    for conj in _flatten_and(j["on"], []):
        if conj[0] == "cmp" and conj[1] == "==":
            a, b = conj[2], conj[3]
            sa, sb = side(a), side(b)
            if sa == {"L"} and sb == {"R"}:
                lkeys.append(compile_expr(a, env)[1])
                rkeys.append(compile_expr(b, env)[1])
            elif sa == {"R"} and sb == {"L"}:
                lkeys.append(compile_expr(b, env)[1])
                rkeys.append(compile_expr(a, env)[1])
    proj = []
    out_schema = {}
    ts_err = None
    for node, name in j["project"]:
        check_refs(node, "project")
        pt, pf = compile_expr(node, env)
        proj.append((name, pf))
        out_schema[name] = pt
    if "timestamp" in out_schema:
        if out_schema["timestamp"] != TS:
            raise TypeErr("projected 'timestamp' must be a timestamp, got %s" %
                          type_name(out_schema["timestamp"]))
    else:
        lt = lschema.get("timestamp") == TS
        rt = rschema.get("timestamp") == TS
        if lt and rt:
            ts_err = TypeErr("ambiguous timestamp after join: both %s and %s "
                             "have 'timestamp'; project one explicitly"
                             % (lname, rname))
        elif not lt and not rt:
            ts_err = TypeErr("missing timestamp after join project")
        else:
            q = (lname if lt else rname) + ".timestamp"
            proj.append(("timestamp", (lambda r, q=q: r.get(q))))
            out_schema["timestamp"] = TS
    return {"ts_err": ts_err, "lname": lname, "rname": rname, "lcols": list(lschema),
            "rcols": list(rschema), "amb": amb, "on": on_f, "lkeys": lkeys,
            "rkeys": rkeys, "within": j["within"], "type": j["type"],
            "proj": proj, "schema": out_schema}


def exec_join(cj, lrows, rrows, bad):
    lname, rname, amb = cj["lname"], cj["rname"], cj["amb"]

    def qual(r, name, cols):
        d = {}
        for c in cols:
            v = r.get(c) if r is not None else None
            d[name + "." + c] = v
            if c not in amb:
                d[c] = v
        return d
    lq = [qual(r, lname, cj["lcols"]) for r in lrows]
    rq = [qual(r, rname, cj["rcols"]) for r in rrows]
    lnull = qual(None, lname, cj["lcols"])
    rnull = qual(None, rname, cj["rcols"])
    delta = None if cj["within"] is None else timedelta(seconds=cj["within"])
    out = []

    def emit(c, src):
        try:
            row = {name: f(c) for name, f in cj["proj"]}
        except ROW_ERRORS as e:
            _row_error(bad, {SRC_KEY: src}, e)
            return
        row[SRC_KEY] = src
        out.append(row)

    def keyof(fns, d):
        k = []
        for f in fns:
            v = f(d)
            if v is None:
                return None
            k.append(v)
        return tuple(k)

    index = None
    if cj["lkeys"]:
        index = {}
        for jx, d in enumerate(rq):
            try:
                k = keyof(cj["rkeys"], d)
            except ROW_ERRORS:
                k = None
            if k is not None:
                index.setdefault(k, []).append(jx)
    rmatched = [False] * len(rq)
    jtype = cj["type"]
    for ix, l in enumerate(lq):
        if index is not None:
            try:
                k = keyof(cj["lkeys"], l)
            except ROW_ERRORS:
                k = None
            cands = index.get(k, ()) if k is not None else ()
        else:
            cands = range(len(rq))
        matched = False
        for jx in cands:
            c = dict(l)
            c.update(rq[jx])
            try:
                if cj["on"](c) is not True:
                    continue
            except ROW_ERRORS as e:
                _row_error(bad, lrows[ix], e)
                continue
            if delta is not None:
                lt = lrows[ix].get("timestamp")
                rt = rrows[jx].get("timestamp")
                if lt is None or rt is None or abs(lt - rt) > delta:
                    continue
            matched = True
            rmatched[jx] = True
            emit(c, lrows[ix].get(SRC_KEY))
        if not matched and jtype in ("left", "full"):
            c = dict(l)
            c.update(rnull)
            emit(c, lrows[ix].get(SRC_KEY))
    if jtype in ("right", "full"):
        for jx, d in enumerate(rq):
            if not rmatched[jx]:
                c = dict(lnull)
                c.update(d)
                emit(c, rrows[jx].get(SRC_KEY))
    return out


def run_with_config(doc, cfg_path, args, cli, legacy_prog=None):
    data = read_ingest_config(cfg_path)
    sources = validate_config(data, cli)
    by_name = {s["name"]: s for s in sources}
    schemas = doc["schemas"] if doc else {}
    for s in sources:
        if s["schema"] is not None and s["schema"] not in schemas:
            raise ConfigErr("source %r references unknown schema %r" %
                            (s["name"], s["schema"]))
    multi = doc.get("multi") if doc else None
    resolved = {}
    for s in sources:
        if s["schema"] is not None:
            resolved[s["name"]] = resolve_schema(s["schema"], schemas)
    base_dir = os.path.dirname(os.path.abspath(cfg_path))
    bad = []

    if multi is None:
        # no joins: union all sources
        files = assign_files(sources, base_dir)
        if not any(files.values()):
            raise IOErr("no supported input files found")
        if doc is not None:
            types, exprs, calc_order = resolve_schema(doc["using"], schemas)
            physical = {n: types[n] for n in types if n not in exprs}
        else:
            physical = None
        rows = []
        merged = {}
        for s in sources:
            st = None
            if s["name"] in resolved:
                t2, e2, _o = resolved[s["name"]]
                st = {n: t2[n] for n in t2 if n not in e2}
            elif physical is not None:
                st = physical
            sch, rs, b = ingest_source(s, files[s["name"]], st)
            bad.extend(b)
            for k, v in sch.items():
                merged.setdefault(k, v)
            rows.extend(rs)
        if doc is None:
            return run(legacy_prog, merged, rows, bad=bad), bad
        schema_calcs = [(n, types[n], exprs[n], allowed)
                        for n, allowed in calc_order]
        return run(doc["prog"], physical, rows, schema_calcs, bad), bad

    # --- multi-source with joins
    aliases = {}
    for name, alias in multi["sources"]:
        if name not in by_name:
            raise ConfigErr("unknown source %r in sources {} (not in ingest "
                            "config)" % name)
        if alias in aliases:
            raise DSLError("duplicate source alias %r" % alias)
        aliases[alias] = name
    steps = {a: [] for a in aliases}
    for alias, items in multi["withs"]:
        if alias not in aliases:
            raise DSLError("with block references unknown alias %r" % alias)
        steps[alias].extend(items)
    # static source schemas (for typing)
    rel_schema = {}
    src_fns = {}
    for alias, name in aliases.items():
        if name in resolved:
            types, exprs, order = resolved[name]
        else:
            types, exprs, order = None, {}, []
        src_fns[alias] = (types, exprs, order)
    # sources without a schema need data to infer types: ingest eagerly
    files = None
    loaded = {}

    def load(name):
        if name not in loaded:
            t, e, _o = resolved.get(name, (None, {}, []))
            phys = None if t is None else {n: t[n] for n in t if n not in e}
            loaded[name] = ingest_source(by_name[name], files[name], phys)
            bad.extend(loaded[name][2])
        return loaded[name]
    CTX["stage"] = "pre"
    CTX["agg_aliases"] = set()
    compiled_src = {}
    need_infer = [a for a in aliases if src_fns[a][0] is None]
    if need_infer:
        files = assign_files(sources, base_dir)
    for alias in aliases:
        types, exprs, order = src_fns[alias]
        if types is None:
            types = load(aliases[alias])[0]
        sch, fns = compile_source({}, types, exprs, order, alias, steps[alias])
        rel_schema[alias] = sch
        compiled_src[alias] = fns
    named = dict(rel_schema)
    plan = []
    last = None
    pairs = {}
    ts_errs = {}
    for j in multi["joins"]:
        def resolve_ref(ref):
            if ref[0] == "pair":
                key = frozenset(ref[1:])
                if key not in pairs:
                    raise DSLError("no prior join of %s and %s" % ref[1:])
                return pairs[key]
            n = ref[1]
            if n == "_":
                if last is None:
                    raise DSLError("'_' used before any join")
                return last[0], "_"
            if n not in named:
                raise DSLError("unknown source or join alias %r" % n)
            return n, n
        (lid, lname), (rid, rname) = resolve_ref(j["left"]), resolve_ref(j["right"])
        if j["within"] is not None:
            for x in (lid, rid):
                if ts_errs.get(x) is not None:
                    raise ts_errs[x]
        cj = compile_join(j, lname, named[lid], rname, named[rid])
        rid_out = "#join%d" % len(plan)
        if j["alias"] is not None:
            if j["alias"] in named or j["alias"] == "_":
                raise DSLError("join alias %r collides with an existing alias"
                               % j["alias"])
            named[j["alias"]] = cj["schema"]
            rid_out = j["alias"]
        named[rid_out] = cj["schema"]
        ts_errs[rid_out] = cj["ts_err"]
        if j["alias"] is not None:
            ts_errs[j["alias"]] = cj["ts_err"]
        plan.append((lid, rid, cj, rid_out))
        disp = j["alias"] or "_"
        last = (rid_out, disp)
        if j["left"][0] == "name" and j["right"][0] == "name":
            pairs[frozenset((j["left"][1], j["right"][1]))] = (rid_out, disp)
    final_schema = plan[-1][2]["schema"]
    if plan[-1][2]["ts_err"] is not None:
        fprog = doc["prog"]
        refs = set()
        for _n, node, _d, _st in fprog.get("calcs", []):
            col_refs(node, refs)
        for op in fprog["ops"]:
            col_refs(op[1], refs)
        refs.update(fprog["group_by"] or [])
        refs.update(a[1] for a in fprog["aggs"] if a[1] is not None)
        if fprog["window"] is not None or "timestamp" in refs:
            raise plan[-1][2]["ts_err"]

    # --- data
    if files is None:
        files = assign_files(sources, base_dir)
    rels = {}
    for alias, name in aliases.items():
        _sch, rows, _b = load(name)
        rels[alias] = exec_source_steps(rows, compiled_src[alias], alias, bad)
    n_ingest_bad = len(bad)
    for lid, rid, cj, out_id in plan:
        rels[out_id] = exec_join(cj, rels[lid], rels[rid], bad)
    rows = rels[plan[-1][3]]
    CTX["null_ts_bad"] = True
    result = run(doc["prog"], final_schema, rows, (), bad)
    RUN["post_ingest_bad"].update(id(b) for b in bad[n_ingest_bad:])
    return result, bad


# --------------------------------------------------------------------------
# Part 5: versioning, resumable state, metadata
# --------------------------------------------------------------------------
MTL_RUNTIME = "1.5.0"
SUPPORTED_MAJOR = 1
SUPPORTED_MINOR = 5
VERSION_RE = re.compile(r"^mtl_version\s+(\d+)\s*\.\s*(\d+)$")

RUN = {"active": False, "resume": False, "prior": {}, "cache_dir": None,
       "scheme": "mtime_size", "files": {}, "cur_source": "default",
       "watermarks": {}, "new_cache": set(), "post_ingest_bad": set()}


def extract_version(text):
    """Return (major, minor, text with the header line blanked)."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        body = strip_comment(line).strip()
        if not body:
            continue
        if not re.match(r"^mtl_version\b", body):
            raise VersionErr("missing mtl_version header (must be the first "
                             "non-comment line)")
        m = VERSION_RE.match(body)
        if not m:
            raise DSLError("invalid mtl_version header %r" % body)
        major, minor = int(m.group(1)), int(m.group(2))
        if major != SUPPORTED_MAJOR:
            raise VersionErr("unsupported mtl_version %d.%d (supported major "
                             "version: %d)" % (major, minor, SUPPORTED_MAJOR))
        lines[i] = ""
        return major, minor, "\n".join(lines)
    raise VersionErr("missing mtl_version header")


def _walk(node, fn):
    if isinstance(node, tuple):
        fn(node)
        for x in node:
            _walk(x, fn)
    elif isinstance(node, list):
        for x in node:
            _walk(x, fn)
    elif isinstance(node, dict):
        for x in node.values():
            _walk(x, fn)


def required_minor(doc, prog):
    """Return list of (minor, feature) used by the program."""
    feats = []
    if doc is not None:
        feats.append((2, "schema/pipeline blocks"))
        if doc["params"]:
            feats.append((2, "params"))
        if prog.get("calcs"):
            feats.append((2, "calc"))
        if isinstance(prog.get("window"), tuple):
            feats.append((2, "param()"))
        if doc.get("multi") is not None:
            feats.append((4, "sources/joins"))

    def visit(n):
        if n and n[0] == "call":
            if n[1] in ("lag", "lead", "param"):
                feats.append((2, n[1] + "()"))
    trees = [prog.get("ops"), [c[1] for c in prog.get("calcs", [])]]
    if doc is not None:
        for _n, (_b, fields) in doc["schemas"].items():
            trees.append([f[2] for f in fields if f[2] is not None])
        if doc.get("multi") is not None:
            trees.append(doc["multi"])
    for t in trees:
        _walk(t, visit)
    return feats


def check_version_gates(minor, doc, prog):
    for need, feat in sorted(required_minor(doc, prog), reverse=True):
        if need > minor:
            raise DSLError("%s requires mtl_version 1.%d (declared 1.%d)"
                           % (feat, need, minor))


# ---- xxhash64 (pure python fallback) -------------------------------------
_P1, _P2, _P3 = 11400714785074694791, 14029467366897019727, 1609587929392839161
_P4, _P5 = 9650029242287828579, 2870177450012600261
_M64 = (1 << 64) - 1


def _rotl(x, r):
    return ((x << r) | (x >> (64 - r))) & _M64


def _round(acc, lane):
    acc = (acc + lane * _P2) & _M64
    return (_rotl(acc, 31) * _P1) & _M64


def _merge(acc, val):
    acc ^= _round(0, val)
    return (acc * _P1 + _P4) & _M64


class _XXH64:
    def __init__(self, seed=0):
        self.v = [(seed + _P1 + _P2) & _M64, (seed + _P2) & _M64, seed,
                  (seed - _P1) & _M64]
        self.seed = seed
        self.buf = b""
        self.total = 0

    def update(self, data):
        import struct
        self.total += len(data)
        data = self.buf + data
        n = len(data) // 32 * 32
        v = self.v
        if n:
            lanes = struct.unpack("<%dQ" % (n // 8), data[:n])
            v1, v2, v3, v4 = v
            for i in range(0, len(lanes), 4):
                v1 = _round(v1, lanes[i])
                v2 = _round(v2, lanes[i + 1])
                v3 = _round(v3, lanes[i + 2])
                v4 = _round(v4, lanes[i + 3])
            self.v = [v1, v2, v3, v4]
        self.buf = data[n:]

    def intdigest(self):
        import struct
        v1, v2, v3, v4 = self.v
        if self.total >= 32:
            h = (_rotl(v1, 1) + _rotl(v2, 7) + _rotl(v3, 12) +
                 _rotl(v4, 18)) & _M64
            for x in (v1, v2, v3, v4):
                h = _merge(h, x)
        else:
            h = (self.seed + _P5) & _M64
        h = (h + self.total) & _M64
        b = self.buf
        i = 0
        while i + 8 <= len(b):
            k = _round(0, struct.unpack("<Q", b[i:i + 8])[0])
            h ^= k
            h = (_rotl(h, 27) * _P1 + _P4) & _M64
            i += 8
        if i + 4 <= len(b):
            h ^= (struct.unpack("<I", b[i:i + 4])[0] * _P1) & _M64
            h = (_rotl(h, 23) * _P2 + _P3) & _M64
            i += 4
        while i < len(b):
            h ^= (b[i] * _P5) & _M64
            h = (_rotl(h, 11) * _P1) & _M64
            i += 1
        h ^= h >> 33
        h = (h * _P2) & _M64
        h ^= h >> 29
        h = (h * _P3) & _M64
        h ^= h >> 32
        return h

    def hexdigest(self):
        return "%016x" % self.intdigest()


def _new_xxh64():
    try:
        import xxhash
        return xxhash.xxh64()
    except ImportError:
        return _XXH64()


def canonical_path(path):
    return os.path.realpath(os.path.abspath(path))


def fingerprint(path, scheme, gz):
    try:
        if scheme == "xxhash64":
            h = _new_xxh64()
            opener = gzip.open if gz else open
            with opener(path, "rb") as fh:
                while True:
                    chunk = fh.read(1 << 20)
                    if not chunk:
                        break
                    h.update(chunk)
            return {"scheme": "xxhash64", "hash": h.hexdigest(),
                    "size_bytes": os.stat(path).st_size}
        st = os.stat(path)
        return {"scheme": "mtime_size",
                "mtime_epoch_ms": st.st_mtime_ns // 1000000,
                "size_bytes": st.st_size}
    except (OSError, EOFError, zlib.error) as e:
        raise IOErr("cannot read %s: %s" % (path, e))


def _cache_name(canon, fp, fmt, gz, tz):
    import hashlib
    key = json.dumps([canon, fp, fmt, bool(gz), str(tz)], sort_keys=True)
    return hashlib.sha256(key.encode("utf-8")).hexdigest() + ".pkl"


def read_file(path, fmt, gz, tz):
    if not RUN["active"]:
        if fmt == "parquet":
            return read_parquet(path, tz)
        return read_text(path, fmt, gz)
    import pickle
    canon = canonical_path(path)
    fp = fingerprint(path, RUN["scheme"], gz)
    cname = _cache_name(canon, fp, fmt, gz, tz)
    fd = None
    cache_dir = RUN["cache_dir"]
    prev = RUN["prior"].get(canon)
    if (RUN["resume"] and prev is not None and prev.get("status") == "done"
            and prev.get("fingerprint") == fp and cache_dir):
        try:
            with open(os.path.join(cache_dir, cname), "rb") as fh:
                fd = pickle.load(fh)
            fd.path = path
        except Exception:
            fd = None
    if fd is None:
        if fmt == "parquet":
            fd = read_parquet(path, tz)
        else:
            fd = read_text(path, fmt, gz)
        if cache_dir:
            try:
                os.makedirs(cache_dir, exist_ok=True)
                tmp = os.path.join(cache_dir, cname + ".tmp%d" % os.getpid())
                with open(tmp, "wb") as fh:
                    pickle.dump(fd, fh, protocol=pickle.HIGHEST_PROTOCOL)
                os.replace(tmp, os.path.join(cache_dir, cname))
            except Exception:
                pass
    RUN["files"][canon] = {
        "source": RUN["cur_source"], "path": canon, "display": path,
        "fingerprint": fp, "format": fmt, "rows_read": len(fd.records),
        "cache": cname, "status": "done"}
    return fd


def note_watermark(source, rows):
    best = RUN["watermarks"].get(source)
    for r in rows:
        v = r.get("timestamp") if isinstance(r, dict) else None
        if isinstance(v, datetime):
            v = v.astimezone(timezone.utc)
            if best is None or v > best:
                best = v
    RUN["watermarks"][source] = best


def iso_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] \
        + "Z"


def sha256_hex(data):
    import hashlib
    return hashlib.sha256(data).hexdigest()


def atomic_write(path, text):
    d = os.path.dirname(os.path.abspath(path))
    tmp = os.path.join(d, ".%s.tmp%d" % (os.path.basename(path), os.getpid()))
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def state_path(state_dir, pipeline):
    return os.path.join(state_dir, "%s.state.json" % pipeline)


def load_state(path):
    if not os.path.isfile(path):
        raise VersionErr("state file %s not found; cannot resume" % path)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            st = json.load(fh)
        if not isinstance(st, dict):
            raise ValueError("not an object")
        for k in ("pipeline", "dsl_sha256", "last_run"):
            if k not in st:
                raise ValueError("missing %r" % k)
        files = st["last_run"].get("files")
        if not isinstance(files, list):
            raise ValueError("last_run.files must be a list")
        for f in files:
            if not isinstance(f, dict) or "path" not in f or \
                    "fingerprint" not in f:
                raise ValueError("invalid file entry")
    except (OSError, ValueError, AttributeError, TypeError) as e:
        raise VersionErr("malformed state file %s: %s" % (path, e))
    return st


def fmt_duration(secs):
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if secs % n == 0:
            return "%d%s" % (secs // n, unit)
    return "%ds" % secs


def expr_str(n):
    k = n[0]
    if k == "col":
        return n[1]
    if k == "lit":
        if n[1] == STRING:
            return json.dumps(n[2])
        if n[1] == BOOL:
            return "true" if n[2] else "false"
        return repr(n[2])
    if k == "cmp":
        return "%s%s%s" % (expr_str(n[2]), n[1], expr_str(n[3]))
    if k == "call":
        return "%s(%s)" % (n[1], ",".join(expr_str(a) for a in n[2]))
    if k == "not":
        return "not(%s)" % expr_str(n[1])
    if k == "neg":
        return "-" + expr_str(n[1])
    if k in ("and", "or") and len(n) == 3:
        return "(%s %s %s)" % (expr_str(n[1]), k, expr_str(n[2]))
    if len(n) == 4 and isinstance(n[1], str):
        return "(%s%s%s)" % (expr_str(n[2]), n[1], expr_str(n[3]))
    return str(n)


def join_meta(j):
    def ref(r):
        return r[1] if r[0] == "name" else "(%s join %s)" % (r[1], r[2])
    conj = []
    _flatten_and(j["on"], conj)
    return {"left": ref(j["left"]), "right": ref(j["right"]),
            "type": j["type"],
            "temporal_within": None if j["within"] is None
            else fmt_duration(j["within"]),
            "on_keys": [expr_str(c) for c in conj]}


def param_json(v):
    if isinstance(v, datetime):
        return fmt_ts(v)
    return v


BAD_CODES = ("PARSE_TYPE_MISMATCH", "TIMESTAMP_PARSE_ERROR", "RUNTIME_ERROR",
             "TYPE_ERROR", "MISSING_REQUIRED_FIELD", "PARQUET_TYPE_MISMATCH")


def file_bad_counts(bad):
    """display path -> number of distinct bad rows."""
    seen = {}
    for b in bad:
        if not b.get("file") or id(b) in RUN["post_ingest_bad"]:
            continue
        ctx = b.get("context") or {}
        seen.setdefault(b["file"], set()).add(
            (b.get("line"), ctx.get("row_index")))
    return {k: len(v) for k, v in seen.items()}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise IOErr("invalid arguments: %s" % message)


def prepare_doc(doc, cli_params, tz):
    prog = doc["prog"]
    params = resolve_params(doc["params"], cli_params, tz)
    CTX["params"] = params
    if isinstance(prog["window"], tuple):
        pname = prog["window"][1]
        if pname not in params:
            raise DSLError("unknown parameter %r" % pname)
        pt, pv = params[pname]
        if pt != STRING:
            raise TypeErr("window parameter must be a duration string")
        secs = parse_duration(pv)
        if secs is None:
            raise TypeErr("invalid window duration %r" % pv)
        prog["window"] = secs


def main(argv=None):
    ap = ArgParser(prog="mtl.py", add_help=True)
    ap.add_argument("--input", "--csv", dest="inputs", action="extend",
                    nargs="+", default=[])
    ap.add_argument("--recursive", action="store_true", default=False)
    ap.add_argument("--format", dest="fmt", default="auto")
    ap.add_argument("--nulls", default=None)
    ap.add_argument("--bad-records-out", dest="bad_out", default=None)
    ap.add_argument("--dsl", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--tz", default="UTC")
    ap.add_argument("--timestamp-format", dest="ts_fmt", default=None)
    ap.add_argument("--strict", action="store_true", default=False)
    ap.add_argument("--param", action="extend", nargs="+", default=[])
    ap.add_argument("--ingest-config", dest="ingest_config", default=None)
    ap.add_argument("--meta-out", dest="meta_out", default=None)
    ap.add_argument("--state-dir", dest="state_dir", default=None)
    ap.add_argument("--resume", action="store_true", default=False)
    ap.add_argument("--fingerprint", default="mtime_size",
                    choices=("mtime_size", "xxhash64"))
    ap.add_argument("--checkpoint-granularity", dest="granularity",
                    default="file", choices=("file", "rowgroup", "line"))
    ap.add_argument("--udf", dest="udfs", action="extend", nargs="+",
                    default=[])
    ap.add_argument("positional_inputs", nargs="*", default=[])
    args = ap.parse_args(argv)
    started_at = iso_now()
    import time
    t0 = time.monotonic()
    if args.resume and not args.state_dir:
        raise VersionErr("--resume requires --state-dir")
    if args.positional_inputs:
        args.inputs = list(args.inputs) + list(args.positional_inputs)
    if not args.inputs and args.ingest_config is None:
        data = b""
        if args.dsl != "-":
            try:
                if not sys.stdin.isatty():
                    data = sys.stdin.buffer.read()
            except (OSError, ValueError, AttributeError):
                data = b""
        if not data.strip():
            raise IOErr("at least one --input is required")
        import tempfile
        fd, tmp = tempfile.mkstemp(prefix="mtl_stdin_")
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        args.inputs = [tmp]
    fmt = (args.fmt or "auto").strip().lower()
    if fmt not in ("auto", "csv", "tsv", "parquet"):
        raise IOErr("invalid --format %r" % args.fmt)
    if args.nulls is None:
        nulls = frozenset(DEFAULT_NULLS)
    else:
        nulls = frozenset([""] + [m.strip() for m in args.nulls.split(",")])

    # timezone
    try:
        if args.tz.upper() in ("UTC", "Z"):
            tz = timezone.utc
        else:
            if ZoneInfo is None:
                raise IOErr("zoneinfo unavailable")
            tz = ZoneInfo(args.tz)
    except IOErr:
        raise
    except Exception:
        raise IOErr("unknown timezone %r" % args.tz)

    # DSL
    try:
        if args.dsl == "-":
            dsl_bytes = sys.stdin.buffer.read()
        else:
            with open(args.dsl, "rb") as fh:
                dsl_bytes = fh.read()
        dsl_text = dsl_bytes.decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        raise IOErr("cannot read DSL %s: %s" % (args.dsl, e))
    dsl_sha = sha256_hex(dsl_bytes)
    v_major, v_minor, dsl_text = extract_version(dsl_text)
    cfg_sha = None
    if args.ingest_config is not None:
        try:
            with open(args.ingest_config, "rb") as fh:
                cfg_sha = sha256_hex(fh.read())
        except OSError:
            cfg_sha = None
    for u in args.udfs:
        if not os.path.isfile(u):
            raise ConfigErr("cannot read UDF file %s" % u)

    cli_params = {}
    for item in args.param:
        if "=" not in item:
            raise IOErr("invalid --param %r (expected key=value)" % item)
        k, v = item.split("=", 1)
        k = k.strip()
        if not re.fullmatch(IDENT_PAT, k):
            raise IOErr("invalid --param name %r" % k)
        cli_params[k] = v
    CTX["tz"] = tz
    CTX["strict"] = args.strict

    if is_document(dsl_text):
        doc = parse_document(dsl_text)
        prog = doc["prog"]
        pipe_name = doc["name"]
    else:
        doc = None
        prog = parse_program(dsl_text)
        pipe_name = "default"
    check_version_gates(v_minor, doc, prog)
    if v_minor < SUPPORTED_MINOR and (args.state_dir or args.meta_out):
        sys.stderr.write("WARNING:dsl_version:mtl_version %d.%d predates 1.%d;"
                         " resumption/metadata follow 1.%d rules while "
                         "pipeline semantics follow %d.%d\n"
                         % (v_major, v_minor, SUPPORTED_MINOR, SUPPORTED_MINOR,
                            v_major, v_minor))

    state = None
    spath = None
    if args.state_dir:
        if os.path.exists(args.state_dir) and \
                not os.path.isdir(args.state_dir):
            raise VersionErr("state dir %s is not a directory" %
                             args.state_dir)
        spath = state_path(args.state_dir, pipe_name)
        if args.resume:
            state = load_state(spath)
            if state.get("dsl_sha256") != dsl_sha or \
                    state.get("ingest_config_sha256") != cfg_sha:
                raise VersionErr("breaking change: DSL or ingest config "
                                 "differs from saved state; cannot resume")
            RUN["prior"] = {f["path"]: f for f in state["last_run"]["files"]}
        RUN["active"] = True
        RUN["resume"] = args.resume
        RUN["scheme"] = args.fingerprint
        RUN["cache_dir"] = os.path.join(args.state_dir, pipe_name + ".cache")
    elif args.meta_out:
        RUN["active"] = True
        RUN["scheme"] = args.fingerprint

    if args.ingest_config is not None:
        cli = {"recursive": args.recursive, "format": fmt, "tz": tz,
               "nulls": nulls, "ts_fmt": args.ts_fmt}
        if doc is not None:
            resolve_schema(doc["using"], doc["schemas"])
            prepare_doc(doc, cli_params, tz)
            result, bad = run_with_config(doc, args.ingest_config, args, cli)
        else:
            result, bad = run_with_config(None, args.ingest_config, args, cli,
                                          legacy_prog=prog)
    elif doc is not None:
        if doc.get("multi") is not None:
            raise ConfigErr("--ingest-config is required for multi-source "
                            "pipelines")
        types, exprs, calc_order = resolve_schema(doc["using"], doc["schemas"])
        prog = doc["prog"]
        prepare_doc(doc, cli_params, tz)
        physical = [n for n in types if n not in exprs]
        schema_calcs = [(n, types[n], exprs[n], allowed)
                        for n, allowed in calc_order]
        # physical fields actually referenced by the pipeline (transitively
        # through schema-level calcs); only those must be present in strict
        refs = set()
        for _name, node, _decl, _stage in prog.get("calcs", []):
            col_refs(node, refs)
        for op in prog["ops"]:
            col_refs(op[1], refs)
        refs.update(prog["group_by"] or [])
        refs.update(a[1] for a in prog["aggs"] if a[1] is not None)
        if prog["window"] is not None:
            refs.add("timestamp")
        pending = list(refs)
        while pending:
            n = pending.pop()
            if n in exprs:
                for r in col_refs(exprs[n], set()):
                    if r not in refs:
                        refs.add(r)
                        pending.append(r)
        required = [n for n in physical if n in refs]
        files = resolve_inputs(args.inputs, args.recursive, fmt)
        RUN["cur_source"] = "default"
        schema, rows, bad = load_inputs(files, tz, args.ts_fmt, nulls,
                                        {n: types[n] for n in physical},
                                        required, args.strict)
        note_watermark("default", rows)
        result = run(prog, schema, rows, schema_calcs, bad)
    else:
        files = resolve_inputs(args.inputs, args.recursive, fmt)
        RUN["cur_source"] = "default"
        schema, rows, bad = load_inputs(files, tz, args.ts_fmt, nulls,
                                        strict=args.strict)
        note_watermark("default", rows)
        result = run(prog, schema, rows, bad=bad)

    bad.sort(key=bad_sort_key)
    bad_all = list(bad)
    if bad and args.strict:
        bad = bad[:1]
    if args.bad_out:
        try:
            with open(args.bad_out, "w", encoding="utf-8") as fh:
                for b in bad:
                    fh.write(json.dumps(b, ensure_ascii=False, sort_keys=True,
                                        default=str) + "\n")
        except OSError as e:
            raise IOErr("cannot write bad records %s: %s" % (args.bad_out, e))
    if bad and args.strict:
        b = bad[0]
        where = b["file"] + (":%d" % b["line"] if b["line"] is not None else
                             "[row %d]" % b["context"].get("row_index", 0))
        cls = RuntimeErr if b["error"] == "RUNTIME_ERROR" else TypeErr
        raise cls("%s: %s (%s)" % (where, b["message"], b["error"]))

    try:
        text = json.dumps(result, ensure_ascii=False, allow_nan=False)
    except ValueError:
        raise RuntimeErr("non-finite numeric result")
    if args.out is None or args.out == "-":
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
    else:
        try:
            with open(args.out, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
        except OSError as e:
            raise IOErr("cannot write output %s: %s" % (args.out, e))

    if not RUN["active"]:
        return 0
    import uuid
    run_id = str(uuid.uuid4())
    completed_at = iso_now()
    files_sorted = sorted(RUN["files"].values(), key=lambda f: f["path"])
    wm = {}
    for f in files_sorted:
        wm.setdefault(f["source"], None)
    for src, v in RUN["watermarks"].items():
        wm[src] = v
    if args.meta_out:
        per_file_bad = file_bad_counts(bad_all)
        sources = []
        order = []
        if args.ingest_config is not None:
            try:
                order = [s.get("name") for s in
                         (read_ingest_config(args.ingest_config) or {})
                         .get("sources", []) if isinstance(s, dict)]
            except Exception:
                order = []
        names = [n for n in order if n in wm]
        names += sorted(n for n in wm if n not in names)
        for n in names:
            fl = []
            for f in files_sorted:
                if f["source"] != n:
                    continue
                nb = per_file_bad.get(f["display"], 0)
                fl.append({"path": f["path"], "fingerprint": f["fingerprint"],
                           "format": f["format"], "rows_read": f["rows_read"],
                           "rows_valid": max(f["rows_read"] - nb, 0),
                           "rows_bad": nb})
            sources.append({"name": n, "files": fl})
        if args.nulls is None:
            null_markers = list(DEFAULT_NULLS)
        else:
            null_markers = []
            for m in [""] + [m.strip() for m in args.nulls.split(",")]:
                if m not in null_markers:
                    null_markers.append(m)
        params = {k: param_json(v[1]) for k, v in
                  sorted((CTX.get("params") or {}).items())}
        counts = {c: 0 for c in BAD_CODES}
        extra = {}
        for b in bad_all:
            if b["error"] in counts:
                counts[b["error"]] += 1
            else:
                extra[b["error"]] = extra.get(b["error"], 0) + 1
        for k in sorted(extra):
            counts[k] = extra[k]
        gb = list(prog["group_by"] or [])
        win = None
        if isinstance(prog["window"], int):
            win = {"duration": fmt_duration(prog["window"]),
                   "aligned_to_epoch": True}
        multi = doc.get("multi") if doc is not None else None
        meta = {
            "run": {"run_id": run_id, "started_at": started_at,
                    "completed_at": completed_at,
                    "duration_ms": int((time.monotonic() - t0) * 1000),
                    "resume": bool(args.resume)},
            "versions": {"mtl_runtime": MTL_RUNTIME,
                         "dsl_version": "%d.%d" % (v_major, v_minor),
                         "dsl_sha256": dsl_sha,
                         "ingest_config_sha256": cfg_sha},
            "inputs": {"sources": sources, "params": params,
                       "tz": args.tz, "timestamp_format": args.ts_fmt,
                       "null_markers": null_markers},
            "pipeline": {
                "name": pipe_name,
                "schema": doc["using"] if doc is not None else None,
                "group_by": gb,
                "window": win,
                "aggregates": sorted(a[2] for a in prog["aggs"]),
                "post_agg_calcs": sorted(c[0] for c in prog.get("calcs", [])
                                         if c[3] == "post_agg"),
                "joins": [join_meta(j) for j in multi["joins"]]
                if multi else []},
            "udfs": [],
            "quality": {"strict": bool(args.strict),
                        "bad_record_counts": counts},
            "output": {
                "shape": "array" if isinstance(result, list) else "object",
                "row_count": len(result) if isinstance(result, list) else 1,
                "ordering": {"primary": "window_start" if win else None,
                             "secondary": gb},
                "key_ordering": {"window_keys_first": True,
                                 "aggregate_aliases_lex": True,
                                 "post_agg_calcs_lex": True}},
        }
        try:
            atomic_write(args.meta_out, json.dumps(
                meta, ensure_ascii=False, indent=2, default=str) + "\n")
        except OSError as e:
            raise IOErr("cannot write metadata %s: %s" % (args.meta_out, e))
    if spath is not None:
        new_state = {
            "pipeline": pipe_name,
            "dsl_version": "%d.%d" % (v_major, v_minor),
            "dsl_sha256": dsl_sha,
            "ingest_config_sha256": cfg_sha,
            "created_at": (state or {}).get("created_at") or started_at,
            "last_run": {
                "run_id": run_id,
                "completed_at": completed_at,
                "files": [{"source": f["source"], "path": f["path"],
                           "fingerprint": f["fingerprint"], "status": "done"}
                          for f in files_sorted],
                "watermarks": {s: {"max_timestamp_utc":
                                   None if v is None else fmt_ts(v)}
                               for s, v in sorted(wm.items())},
            },
        }
        try:
            os.makedirs(args.state_dir, exist_ok=True)
            atomic_write(spath, json.dumps(new_state, indent=2,
                                           ensure_ascii=False) + "\n")
        except OSError as e:
            raise IOErr("cannot write state %s: %s" % (spath, e))
        keep = {f["cache"] for f in files_sorted}
        try:
            for fn in os.listdir(RUN["cache_dir"]):
                if fn not in keep:
                    os.remove(os.path.join(RUN["cache_dir"], fn))
        except OSError:
            pass
    return 0


def entry():
    try:
        code = main()
    except MTLError as e:
        msg = str(e.msg).replace("\n", " ")
        sys.stderr.write("ERROR:%s:%s\n" % (e.kind, msg))
        code = e.code
    except RecursionError:
        sys.stderr.write("ERROR:bad_dsl:expression nesting too deep\n")
        code = 1
    sys.exit(code)


if __name__ == "__main__":
    entry()
