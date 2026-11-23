#!/usr/bin/env python3
"""MTL: a tiny metric transform language over CSV sales events."""
import argparse
import csv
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
|(?P<op><=|>=|==|!=|<|>|&|\||!|\(|\)|\[|\]|,|\+|-|\*|/|\{|\}|:|@|=|;)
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
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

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
            return BOOL, (lambda r: bool(lf(r)) and bool(rf(r)))
        return BOOL, (lambda r: bool(lf(r)) or bool(rf(r)))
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
                return False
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
            return False if v is None else (sub in v)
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
                    return False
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


def infer_type(values):
    vals = [v.strip() for v in values if v is not None and v.strip() != ""]
    if not vals:
        return STRING
    if all(INT_RE.match(v) for v in vals):
        return INT
    if all(FLOAT_RE.match(v) for v in vals):
        return FLOAT
    if all(v.lower() in ("true", "false") for v in vals):
        return BOOL
    return STRING


def load_csv(path, tz, ts_fmt, types=None, required=()):
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.reader(fh)
            try:
                header = next(reader)
            except StopIteration:
                raise IOErr("CSV file is empty (header row required)")
            raw_rows = list(reader)
    except IOErr:
        raise
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        raise IOErr("cannot read CSV %s: %s" % (path, e))
    header = [h.strip() for h in header]
    if len(set(header)) != len(header):
        raise IOErr("duplicate column names in CSV header")
    raw_rows = [r for r in raw_rows if any(c.strip() for c in r)]
    ncols = len(header)
    for name in required:
        if name not in header:
            raise IOErr("CSV is missing required column %r declared in schema"
                        % name)
    schema = {}
    for idx, h in enumerate(header):
        if types and h in types:
            schema[h] = types[h]
        elif h in CORE_TYPES:
            schema[h] = CORE_TYPES[h]
        else:
            schema[h] = infer_type(r[idx] if idx < len(r) else None for r in raw_rows)

    rows = []
    for lineno, raw in enumerate(raw_rows, start=2):
        row = {}
        for idx, h in enumerate(header):
            s = raw[idx] if idx < len(raw) else ""
            t = schema[h]
            st = s.strip()
            if t == STRING:
                row[h] = s
                continue
            if st == "":
                row[h] = None
                continue
            try:
                if t == INT:
                    if not INT_RE.match(st):
                        raise ValueError(st)
                    row[h] = int(st)
                elif t == FLOAT:
                    if not FLOAT_RE.match(st):
                        raise ValueError(st)
                    row[h] = float(st)
                elif t == BOOL:
                    if st.lower() not in ("true", "false"):
                        raise ValueError(st)
                    row[h] = st.lower() == "true"
                elif t == TS:
                    row[h] = parse_ts(st, tz, ts_fmt)
            except (ValueError, OverflowError):
                raise TypeErr("invalid %s value %r in column %r (line %d)" %
                              (type_name(t), s, h, lineno))
        rows.append(row)
    return schema, rows


# --------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------
def aggregate(fn, vals):
    if fn == "count":
        return len(vals)
    if not vals:
        return None
    n = len(vals)
    if fn == "sum":
        return sum(vals)
    if fn == "min":
        return min(vals)
    if fn == "max":
        return max(vals)
    if fn == "average":
        return sum(vals) / n
    if fn == "median":
        s = sorted(vals)
        mid = n // 2
        if n % 2:
            return s[mid]
        return (s[mid - 1] + s[mid]) / 2
    mean = sum(vals) / n
    var = sum((x - mean) ** 2 for x in vals) / n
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
    if v is None:
        return (0, 0)
    return (1, v)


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


def run(prog, schema, rows, schema_calcs=()):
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

    # execute
    cur = rows
    for name, f in pre_fns:
        cur = materialize(cur, name, f)
    for op in ops:
        if op[0] == "filter":
            f = op[1]
            cur = [r for r in cur if f(r) is True]
        else:
            cur = materialize(cur, op[2], op[1])

    groups = {}
    order = []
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
                    out[alias] = json_value(aggregate(fn, vals))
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
    prog = parse_statements(split_statements(body), allow_calc=True)
    seen = set()
    for c in prog["calcs"]:
        if c[0] in seen:
            raise DSLError("duplicate calc %r" % c[0])
        seen.add(c[0])
    return {"schemas": schemas, "using": using, "params": params, "prog": prog}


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
# CLI
# --------------------------------------------------------------------------
class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise IOErr("invalid arguments: %s" % message)


def main(argv=None):
    ap = ArgParser(prog="mtl.py", add_help=True)
    ap.add_argument("--csv", required=True)
    ap.add_argument("--dsl", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--tz", default="UTC")
    ap.add_argument("--timestamp-format", dest="ts_fmt", default=None)
    ap.add_argument("--strict", action="store_true", default=False)
    ap.add_argument("--param", action="extend", nargs="+", default=[])
    args = ap.parse_args(argv)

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
            dsl_text = sys.stdin.read()
        else:
            with open(args.dsl, "r", encoding="utf-8-sig") as fh:
                dsl_text = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        raise IOErr("cannot read DSL %s: %s" % (args.dsl, e))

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

    if is_document(dsl_text):
        doc = parse_document(dsl_text)
        types, exprs, calc_order = resolve_schema(doc["using"], doc["schemas"])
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
        physical = [n for n in types if n not in exprs]
        schema_calcs = [(n, types[n], exprs[n], allowed)
                        for n, allowed in calc_order]
        schema, rows = load_csv(args.csv, tz, args.ts_fmt,
                                {n: types[n] for n in physical}, physical)
        for n in physical:
            schema[n] = types[n]
        result = run(prog, schema, rows, schema_calcs)
    else:
        prog = parse_program(dsl_text)
        schema, rows = load_csv(args.csv, tz, args.ts_fmt)
        result = run(prog, schema, rows)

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
