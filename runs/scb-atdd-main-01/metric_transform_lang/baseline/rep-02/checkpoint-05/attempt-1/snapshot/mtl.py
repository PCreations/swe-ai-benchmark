#!/usr/bin/env python3
"""MTL: a tiny metric transformation language over CSV sales events."""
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
from decimal import Decimal, ROUND_HALF_UP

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
INT, FLOAT, STRING, TIMESTAMP, BOOL = "int", "float", "string", "timestamp", "bool"
NUMERIC = (INT, FLOAT)

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
REQUIRED = {
    "timestamp": TIMESTAMP,
    "location": STRING,
    "item": STRING,
    "price": FLOAT,
    "quantity": FLOAT,
    "unit": STRING,
    "category": STRING,
}


def check_finite(v):
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("non-finite numeric result")
    return v


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------
NUM_RE = re.compile(r"(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?")
WORD_RE = re.compile(r"[A-Za-z0-9_]*")
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
INT_RE = re.compile(r"\d+")
FLOAT_FULL_RE = re.compile(r"^(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")
DURATION_RE = re.compile(r"^(\d+)([mhd])$")
ANY_DURATION_RE = re.compile(r"^(\d+)([smhd])$")
DUR_MULT = {"s": 1, "m": 60, "h": 3600, "d": 86400}
OPS = ["<=", ">=", "==", "!=", "<", ">", "&", "|", "!", "(", ")", "[", "]",
       ",", "+", "-", "*", "/", "{", "}", ":", "=", "@", "."]


class Tok:
    __slots__ = ("kind", "value", "line")

    def __init__(self, kind, value, line):
        self.kind = kind
        self.value = value
        self.line = line

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.value)


def tokenize(text):
    toks = []
    i = 0
    n = len(text)
    line = 1
    depth = 0

    def emit_newline():
        if not toks:
            return
        last = toks[-1]
        if last.kind == "NL":
            return
        if last.kind == "OP" and last.value == ",":
            return
        if depth > 0:
            return
        # 'aggregate' alone on its line: continue to next line
        if (last.kind == "IDENT" and last.value == "aggregate"
                and (len(toks) == 1 or toks[-2].kind == "NL")):
            return
        toks.append(Tok("NL", None, line))

    while i < n:
        c = text[i]
        if c == "\n":
            emit_newline()
            line += 1
            i += 1
            continue
        if c in " \t\r\f\v":
            i += 1
            continue
        if c == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c in "'\"":
            q = c
            j = i + 1
            while j < n and text[j] != q:
                if text[j] == "\n":
                    raise DSLError("unterminated string literal on line %d" % line)
                if text[j] == "\\":
                    raise DSLError("escape sequences are not allowed in strings (line %d)" % line)
                j += 1
            if j >= n:
                raise DSLError("unterminated string literal on line %d" % line)
            toks.append(Tok("STRING", text[i + 1:j], line))
            i = j + 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and text[i + 1].isdigit()):
            m = NUM_RE.match(text, i)
            j = m.end()
            w = WORD_RE.match(text, j)
            if w.end() > j:
                j = w.end()
            raw = text[i:j]
            if FLOAT_FULL_RE.match(raw):
                if INT_RE.fullmatch(raw):
                    toks.append(Tok("NUMBER", int(raw), line))
                else:
                    toks.append(Tok("NUMBER", float(raw), line))
            elif ANY_DURATION_RE.match(raw):
                toks.append(Tok("DURATION", raw, line))
            else:
                raise DSLError("invalid numeric literal '%s' on line %d" % (raw, line))
            i = j
            continue
        if c.isalpha() or c == "_":
            m = IDENT_RE.match(text, i)
            toks.append(Tok("IDENT", m.group(0), line))
            i = m.end()
            continue
        for op in OPS:
            if text.startswith(op, i):
                if op in ("(", "["):
                    depth += 1
                elif op in (")", "]"):
                    depth = max(0, depth - 1)
                toks.append(Tok("OP", op, line))
                i += len(op)
                break
        else:
            raise DSLError("unexpected character %r on line %d" % (c, line))
    emit_newline()
    # Drop newlines directly followed by a ',' (leading-comma continuation)
    out = []
    for k, t in enumerate(toks):
        if t.kind == "NL" and k + 1 < len(toks) and toks[k + 1].kind == "OP" \
                and toks[k + 1].value == ",":
            continue
        out.append(t)
    return out


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------
class Lit:
    def __init__(self, value, typ):
        self.value = value
        self.typ = typ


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
    def __init__(self, expr, typ):
        self.expr = expr
        self.typ = typ


FUNCS = {"len": (1, 1), "day": (1, 1), "month": (1, 1), "year": (1, 1), "round": (1, 2),
         "coalesce": (2, 2), "starts_with": (2, 2), "ends_with": (2, 2),
         "contains": (2, 2), "lag": (2, 2), "lead": (2, 2), "param": (1, 1)}
STR_FUNCS = ("starts_with", "ends_with", "contains")
AGG_FUNCS = {"average", "median", "sum", "count", "std", "var", "min", "max"}
RESERVED = {"true", "false", "in", "as"}
CMP_OPS = {"<", "<=", ">", ">=", "==", "!="}
TYPES = (STRING, INT, FLOAT, BOOL, TIMESTAMP)
STAGES = ("pre", "post_agg")


def walk(node):
    yield node
    if isinstance(node, Unary):
        yield from walk(node.operand)
    elif isinstance(node, Binary):
        yield from walk(node.left)
        yield from walk(node.right)
    elif isinstance(node, Call):
        for a in node.args:
            yield from walk(a)
    elif isinstance(node, Cast):
        yield from walk(node.expr)


def col_names(node):
    return [n.name for n in walk(node) if isinstance(n, Col)]


class Program:
    def __init__(self):
        self.stmts = []
        self.schemas = {}          # name -> (base, [(name, type, expr, line)])
        self.schema_name = None
        self.pipeline_name = None
        self.params = {}           # name -> (type or None, default Lit or None)
        self.schema_fields = None  # resolved: list of (name, type, expr)
        self.param_values = {}     # name -> (type, value)
        self.sources = None        # [(source_name, alias)]
        self.with_blocks = []      # [(alias, [stmts], line)]
        self.joins = []            # [dict]


class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.pos = 0
        self.window_lit = None

    def peek(self, off=0):
        p = self.pos + off
        return self.toks[p] if p < len(self.toks) else None

    def next(self):
        t = self.peek()
        if t is None:
            raise DSLError("unexpected end of input")
        self.pos += 1
        return t

    def is_op(self, v, off=0):
        t = self.peek(off)
        return t is not None and t.kind == "OP" and t.value == v

    def is_ident(self, v=None, off=0):
        t = self.peek(off)
        return t is not None and t.kind == "IDENT" and (v is None or t.value == v)

    def expect_op(self, v):
        t = self.peek()
        if t is None or t.kind != "OP" or t.value != v:
            raise DSLError("expected '%s' %s" % (v, self._where(t)))
        self.pos += 1
        return t

    def expect_ident(self, what="identifier"):
        t = self.peek()
        if t is None or t.kind != "IDENT" or t.value in RESERVED:
            raise DSLError("expected %s %s" % (what, self._where(t)))
        self.pos += 1
        return t.value

    @staticmethod
    def _where(t):
        if t is None:
            return "at end of input"
        if t.kind == "NL":
            return "at end of line %d" % t.line
        return "near %r on line %d" % (t.value, t.line)

    # ---- program ----
    def skip_nl(self):
        while self.peek() is not None and self.peek().kind == "NL":
            self.pos += 1

    def end_of_item(self, closer="}"):
        """After a block item: require NL or the closing brace."""
        t = self.peek()
        if t is None:
            raise DSLError("unexpected end of input (missing '%s')" % closer)
        if t.kind == "NL":
            self.pos += 1
            return
        if t.kind == "OP" and t.value == closer:
            return
        raise DSLError("unexpected token %s" % self._where(t))

    def parse_program(self):
        self.skip_nl()
        if self.is_ident("schema") or self.is_ident("pipeline"):
            return self.parse_blocks()
        prog = Program()
        stmts = []
        while self.peek() is not None:
            if self.peek().kind == "NL":
                self.pos += 1
                continue
            stmts.append(self.parse_statement())
            t = self.peek()
            if t is not None:
                if t.kind != "NL":
                    raise DSLError("unexpected token %s" % self._where(t))
                self.pos += 1
        prog.stmts = stmts
        return prog

    def parse_type(self):
        t = self.peek()
        if t is None or t.kind != "IDENT" or t.value not in TYPES:
            raise DSLError("expected type (string, int, float, bool, timestamp) %s"
                           % self._where(t))
        self.pos += 1
        return t.value

    def parse_blocks(self):
        prog = Program()
        npipes = 0
        while True:
            self.skip_nl()
            t = self.peek()
            if t is None:
                break
            if self.is_ident("schema"):
                self.pos += 1
                name = self.expect_ident("schema name")
                if name in prog.schemas:
                    raise DSLError("duplicate schema '%s'" % name)
                base = None
                if self.is_ident("extends"):
                    self.pos += 1
                    base = self.expect_ident("base schema name")
                    if self.is_op(","):
                        raise DSLError("multiple inheritance is not allowed (schema '%s')" % name)
                self.skip_nl()
                self.expect_op("{")
                fields = []
                seen = set()
                while True:
                    self.skip_nl()
                    if self.is_op("}"):
                        self.pos += 1
                        break
                    ft = self.peek()
                    if ft is None:
                        raise DSLError("unterminated schema block '%s'" % name)
                    fname = self.expect_ident("field name")
                    if fname in seen:
                        raise DSLError("duplicate field '%s' in schema '%s'" % (fname, name))
                    seen.add(fname)
                    self.expect_op(":")
                    ftyp = self.parse_type()
                    expr = None
                    if self.is_op("="):
                        self.pos += 1
                        expr = self.parse_expr()
                    fields.append((fname, ftyp, expr, ft.line))
                    self.end_of_item()
                prog.schemas[name] = (base, fields)
            elif self.is_ident("pipeline"):
                self.pos += 1
                npipes += 1
                if npipes > 1:
                    raise DSLError("exactly one pipeline block is allowed")
                prog.pipeline_name = self.expect_ident("pipeline name")
                if not self.is_ident("using"):
                    raise DSLError("expected 'using <SchemaName>' %s" % self._where(self.peek()))
                self.pos += 1
                prog.schema_name = self.expect_ident("schema name")
                self.skip_nl()
                self.expect_op("{")
                nparams = 0
                seen_body = False
                while True:
                    self.skip_nl()
                    if self.is_op("}"):
                        self.pos += 1
                        break
                    if self.peek() is None:
                        raise DSLError("unterminated pipeline block")
                    if self.is_ident("sources"):
                        if prog.sources is not None:
                            raise DSLError("at most one sources block is allowed")
                        if seen_body:
                            raise DSLError("'sources' must appear before any other statement")
                        self.pos += 1
                        prog.sources = self.parse_sources()
                        self.end_of_item()
                        continue
                    if self.is_ident("params") and not self.is_op("(", 1):
                        pass
                    else:
                        seen_body = True
                    if self.is_ident("with"):
                        line = self.next().line
                        alias = self.expect_ident("source alias")
                        self.skip_nl()
                        self.expect_op("{")
                        prog.with_blocks.append((alias, self.parse_with_body(alias), line))
                        self.end_of_item()
                        continue
                    if self.is_ident("join"):
                        self.pos += 1
                        prog.joins.append(self.parse_join())
                        self.end_of_item()
                        continue
                    if self.is_ident("params") and not self.is_op("(", 1):
                        nparams += 1
                        if nparams > 1:
                            raise DSLError("at most one params block is allowed")
                        self.pos += 1
                        self.skip_nl()
                        self.expect_op("{")
                        self.parse_params(prog)
                        self.end_of_item()
                        continue
                    prog.stmts.append(self.parse_statement())
                    self.end_of_item()
            else:
                raise DSLError("expected 'schema' or 'pipeline' block %s" % self._where(t))
            t = self.peek()
            if t is not None and t.kind != "NL":
                raise DSLError("unexpected token %s" % self._where(t))
        if npipes != 1:
            raise DSLError("exactly one pipeline block is required")
        return prog

    def parse_sources(self):
        self.skip_nl()
        self.expect_op("{")
        out = []
        while True:
            self.skip_nl()
            if self.is_op("}"):
                self.pos += 1
                break
            if self.peek() is None:
                raise DSLError("unterminated sources block")
            name = self.expect_ident("source name")
            alias = name
            if self.is_ident("as"):
                self.pos += 1
                alias = self.expect_ident("source alias")
            out.append((name, alias))
            self.skip_nl()
            if self.is_op(","):
                self.pos += 1
            elif not self.is_op("}"):
                raise DSLError("expected ',' or '}' in sources block %s" % self._where(self.peek()))
        if not out:
            raise DSLError("sources block must bind at least one source")
        aliases = [a for _, a in out]
        if len(set(aliases)) != len(aliases):
            raise DSLError("duplicate source alias in sources block")
        return out

    def parse_with_body(self, alias):
        stmts = []
        while True:
            self.skip_nl()
            if self.is_op("}"):
                self.pos += 1
                return stmts
            if self.peek() is None:
                raise DSLError("unterminated 'with %s' block" % alias)
            st = self.parse_statement()
            if st[0] not in ("calc", "filter"):
                raise DSLError("'%s' is not allowed inside 'with %s' (only pre-stage calcs "
                               "and filters)" % (st[0], alias))
            stmts.append(st)
            self.end_of_item()

    def _skip_nl_peek_ident(self, v):
        save = self.pos
        self.skip_nl()
        if self.is_ident(v):
            return True
        self.pos = save
        return False

    def parse_join_ref(self):
        t = self.peek()
        if t is not None and t.kind == "IDENT" and t.value not in RESERVED:
            self.pos += 1
            return t.value
        raise DSLError("expected source alias, join alias or '_' %s" % self._where(t))

    def parse_join(self):
        line = self.toks[self.pos - 1].line
        left = self.parse_join_ref()
        self.skip_nl()
        if not self.is_ident("with"):
            raise DSLError("expected 'with' in join %s" % self._where(self.peek()))
        self.pos += 1
        right = self.parse_join_ref()
        if not self._skip_nl_peek_ident("on"):
            raise DSLError("join requires an 'on (...)' predicate %s" % self._where(self.peek()))
        self.pos += 1
        on = self.parse_expr()
        within = None
        within_lit = None
        if self._skip_nl_peek_ident("within"):
            self.pos += 1
            d = self.next()
            m = ANY_DURATION_RE.match(str(d.value)) if d.kind == "DURATION" else None
            if m is None:
                raise DSLError("expected duration literal after 'within' %s" % self._where(d))
            within = int(m.group(1)) * DUR_MULT[m.group(2)]
            within_lit = str(d.value)
        jtype = "inner"
        if self._skip_nl_peek_ident("type"):
            self.pos += 1
            t = self.peek()
            if t is None or t.kind != "IDENT" or t.value not in ("inner", "left", "right", "full"):
                raise DSLError("expected join type inner|left|right|full %s" % self._where(t))
            self.pos += 1
            jtype = t.value
        if not self._skip_nl_peek_ident("project"):
            raise DSLError("join requires a 'project { ... }' block %s"
                           % self._where(self.peek()))
        self.pos += 1
        self.skip_nl()
        self.expect_op("{")
        proj = []
        while True:
            self.skip_nl()
            if self.is_op("}"):
                self.pos += 1
                break
            if self.peek() is None:
                raise DSLError("unterminated project block")
            e = self.parse_expr()
            if self.is_ident("as"):
                self.pos += 1
                name = self.expect_ident("column name")
            elif isinstance(e, Col):
                name = e.name.split(".")[-1]
            else:
                raise DSLError("project expression requires 'as <name>' %s"
                               % self._where(self.peek()))
            proj.append((e, name))
            if self.is_op(","):
                self.pos += 1
            elif self.peek() is not None and self.peek().kind == "NL":
                pass
            elif not self.is_op("}"):
                raise DSLError("unexpected token in project block %s" % self._where(self.peek()))
        if not proj:
            raise DSLError("project block must define at least one column")
        names = [n for _, n in proj]
        for n in names:
            if names.count(n) > 1:
                raise DSLError("duplicate column '%s' in project" % n)
        alias = None
        if self._skip_nl_peek_ident("as"):
            self.pos += 1
            alias = self.expect_ident("join alias")
        return {"left": left, "right": right, "on": on, "within": within, "type": jtype,
                "project": proj, "alias": alias, "line": line,
                "within_lit": within_lit}

    def parse_literal(self):
        t = self.peek()
        neg = False
        if self.is_op("-"):
            neg = True
            self.pos += 1
            t = self.peek()
        if t is None:
            raise DSLError("expected literal at end of input")
        if t.kind == "NUMBER":
            self.pos += 1
            v = -t.value if neg else t.value
            return Lit(v, INT if isinstance(v, int) else FLOAT)
        if neg:
            raise DSLError("expected numeric literal %s" % self._where(t))
        if t.kind == "STRING":
            self.pos += 1
            return Lit(t.value, STRING)
        if self.is_ident("true") or self.is_ident("false"):
            self.pos += 1
            return Lit(t.value == "true", BOOL)
        raise DSLError("expected literal %s" % self._where(t))

    def parse_params(self, prog):
        while True:
            self.skip_nl()
            if self.is_op("}"):
                self.pos += 1
                return
            if self.peek() is None:
                raise DSLError("unterminated params block")
            name = self.expect_ident("parameter name")
            if name in prog.params:
                raise DSLError("duplicate parameter '%s'" % name)
            typ = None
            default = None
            if self.is_op(":"):
                self.pos += 1
                typ = self.parse_type()
            if self.is_op("="):
                self.pos += 1
                default = self.parse_literal()
            prog.params[name] = (typ, default)
            self.end_of_item()

    def parse_statement(self):
        t = self.peek()
        if t.kind != "IDENT":
            raise DSLError("expected statement %s" % self._where(t))
        kw = t.value
        self.pos += 1
        if kw == "calc":
            name = self.expect_ident("calc name")
            self.expect_op("=")
            e = self.parse_expr()
            self.expect_op(":")
            typ = self.parse_type()
            stage = "pre"
            if self.is_op("@"):
                self.pos += 1
                if not self.is_ident("stage"):
                    raise DSLError("expected '@stage(...)' %s" % self._where(self.peek()))
                self.pos += 1
                self.expect_op("(")
                st = self.peek()
                if st is None or st.kind != "IDENT" or st.value not in STAGES:
                    raise DSLError("expected stage 'pre' or 'post_agg' %s" % self._where(st))
                self.pos += 1
                stage = st.value
                self.expect_op(")")
            return ("calc", (name, e, typ, stage), t.line)
        if kw == "filter":
            self.expect_op("(")
            e = self.parse_expr()
            self.expect_op(")")
            return ("filter", e, t.line)
        if kw == "apply":
            self.expect_op("(")
            e = self.parse_expr()
            self.expect_op(",")
            name = self.expect_ident("column name")
            self.expect_op(")")
            return ("apply", (e, name), t.line)
        if kw == "group_by":
            self.expect_op("(")
            cols = []

            def gcol():
                st = self.peek()
                if st is not None and st.kind == "STRING":
                    if not IDENT_RE.fullmatch(st.value):
                        raise DSLError("invalid column name %r in group_by" % st.value)
                    self.pos += 1
                    return st.value
                return self.expect_ident("column name")
            if self.is_op("["):
                self.pos += 1
                cols.append(gcol())
                while self.is_op(","):
                    self.pos += 1
                    cols.append(gcol())
                self.expect_op("]")
            else:
                cols.append(gcol())
            self.expect_op(")")
            if len(set(cols)) != len(cols):
                raise DSLError("duplicate column in group_by")
            return ("group_by", cols, t.line)
        if kw == "window":
            self.expect_op("(")
            d = self.next()
            if d.kind != "DURATION":
                raise DSLError("expected duration literal (e.g. 10m, 1h, 7d) %s" % self._where(d))
            m = DURATION_RE.match(d.value)
            if m is None:
                raise DSLError("invalid window duration '%s'" % d.value)
            amount = int(m.group(1))
            if amount <= 0:
                raise DSLError("window duration must be positive")
            mult = {"m": 60, "h": 3600, "d": 86400}[m.group(2)]
            self.window_lit = d.value
            self.expect_op(")")
            return ("window", amount * mult, t.line)
        if kw == "aggregate":
            aggs = [self.parse_agg_item()]
            while self.is_op(","):
                self.pos += 1
                aggs.append(self.parse_agg_item())
            aliases = [a[2] for a in aggs]
            if len(set(aliases)) != len(aliases):
                raise DSLError("duplicate aggregate alias")
            return ("aggregate", aggs, t.line)
        raise DSLError("unknown statement '%s' on line %d" % (kw, t.line))

    def parse_agg_item(self):
        t = self.peek()
        if t is None or t.kind != "IDENT" or t.value not in AGG_FUNCS:
            raise DSLError("expected aggregate function %s" % self._where(t))
        fn = t.value
        self.pos += 1
        self.expect_op("(")
        if self.is_op("*"):
            self.pos += 1
            if fn != "count":
                raise DSLError("only count may take '*'")
            col = None
        else:
            col = self.expect_ident("column name")
        self.expect_op(")")
        if not self.is_ident("as"):
            raise DSLError("expected 'as <alias>' %s" % self._where(self.peek()))
        self.pos += 1
        alias = self.expect_ident("alias")
        return (fn, col, alias)

    # ---- expressions ----
    def parse_expr(self):
        left = self.parse_and()
        while self.is_op("|"):
            self.pos += 1
            left = Binary("|", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_not()
        while self.is_op("&"):
            self.pos += 1
            left = Binary("&", left, self.parse_not())
        return left

    def parse_not(self):
        if self.is_op("!"):
            self.pos += 1
            return Unary("!", self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self):
        left = self.parse_add()
        t = self.peek()
        if t is not None and t.kind == "OP" and t.value in CMP_OPS:
            self.pos += 1
            right = self.parse_add()
            node = Binary(t.value, left, right)
        elif self.is_ident("in"):
            self.pos += 1
            right = self.parse_add()
            node = Binary("in", left, right)
        elif t is not None and t.kind == "IDENT" and t.value in STR_FUNCS \
                and not self.is_op("(", 1):
            self.pos += 1
            right = self.parse_add()
            node = Call(t.value, [left, right])
        else:
            return left
        t = self.peek()
        if (t is not None and t.kind == "OP" and t.value in CMP_OPS) or self.is_ident("in") \
                or (t is not None and t.kind == "IDENT" and t.value in STR_FUNCS):
            raise DSLError("chained comparisons are not allowed %s" % self._where(t))
        return node

    def parse_add(self):
        left = self.parse_mul()
        while self.is_op("+") or self.is_op("-"):
            op = self.next().value
            left = Binary(op, left, self.parse_mul())
        return left

    def parse_mul(self):
        left = self.parse_unary()
        while self.is_op("*") or self.is_op("/"):
            op = self.next().value
            left = Binary(op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.is_op("-"):
            self.pos += 1
            operand = self.parse_unary()
            if isinstance(operand, Lit) and operand.typ in NUMERIC:
                return Lit(-operand.value, operand.typ)
            return Unary("-", operand)
        if self.is_op("+"):
            self.pos += 1
            return Unary("+", self.parse_unary())
        return self.parse_primary()

    def parse_primary(self):
        t = self.peek()
        if t is None or t.kind == "NL":
            raise DSLError("expected expression %s" % self._where(t))
        if t.kind == "NUMBER":
            self.pos += 1
            return Lit(t.value, INT if isinstance(t.value, int) else FLOAT)
        if t.kind == "STRING":
            self.pos += 1
            return Lit(t.value, STRING)
        if t.kind == "OP" and t.value == "(":
            self.pos += 1
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if t.kind == "IDENT":
            if t.value == "true":
                self.pos += 1
                return Lit(True, BOOL)
            if t.value == "false":
                self.pos += 1
                return Lit(False, BOOL)
            if t.value in RESERVED:
                raise DSLError("unexpected keyword %s" % self._where(t))
            self.pos += 1
            if t.value == "cast" and self.is_op("("):
                self.pos += 1
                e = self.parse_expr()
                if not self.is_ident("as"):
                    raise DSLError("expected 'as <type>' in cast %s" % self._where(self.peek()))
                self.pos += 1
                typ = self.parse_type()
                self.expect_op(")")
                return Cast(e, typ)
            if self.is_op("("):
                if t.value not in FUNCS:
                    raise DSLError("unknown function '%s' on line %d" % (t.value, t.line))
                self.pos += 1
                args = []
                if not self.is_op(")"):
                    args.append(self.parse_expr())
                    while self.is_op(","):
                        self.pos += 1
                        args.append(self.parse_expr())
                self.expect_op(")")
                lo, hi = FUNCS[t.value]
                if not (lo <= len(args) <= hi):
                    raise DSLError("wrong number of arguments to %s()" % t.value)
                if t.value == "param" and not (isinstance(args[0], Lit)
                                               and args[0].typ == STRING):
                    raise DSLError("param() requires a quoted parameter name")
                return Call(t.value, args)
            if self.is_op(".") and self.peek(1) is not None and self.peek(1).kind == "IDENT":
                self.pos += 1
                return Col(t.value + "." + self.next().value)
            return Col(t.value)
        raise DSLError("unexpected token %s" % self._where(t))


def parse_dsl(text):
    parser = Parser(tokenize(text))
    prog = parser.parse_program()
    prog.window_lit = parser.window_lit
    stmts = prog.stmts
    counts = {}
    names = set()
    for kind, payload, _ in stmts:
        if kind == "calc":
            if payload[0] in names:
                raise DSLError("duplicate calc '%s'" % payload[0])
            names.add(payload[0])
    for kind, _, _ in stmts:
        counts[kind] = counts.get(kind, 0) + 1
    if counts.get("aggregate", 0) != 1:
        raise DSLError("exactly one aggregate statement is required (found %d)"
                       % counts.get("aggregate", 0))
    if counts.get("group_by", 0) > 1:
        raise DSLError("at most one group_by statement is allowed")
    if counts.get("window", 0) > 1:
        raise DSLError("at most one window statement is allowed")
    validate_multi(prog)
    return prog


def validate_multi(prog):
    if prog.sources is None:
        if prog.joins:
            raise DSLError("join requires a 'sources { ... }' block")
        if prog.with_blocks:
            raise DSLError("'with' blocks require a 'sources { ... }' block")
        return
    if not prog.joins:
        raise DSLError("multi-source pipelines must combine sources with 'join'")
    aliases = {a for _, a in prog.sources}
    for alias, stmts, _ in prog.with_blocks:
        if alias not in aliases:
            raise DSLError("unknown source alias '%s' in 'with' block" % alias)
    known = set(aliases)
    for i, j in enumerate(prog.joins):
        for ref in (j["left"], j["right"]):
            if ref == "_":
                if i == 0:
                    raise DSLError("'_' cannot be used in the first join")
            elif ref not in known:
                raise DSLError("unknown join input '%s'" % ref)
        if j["left"] == j["right"]:
            raise DSLError("cannot join '%s' with itself" % j["left"])
        if j["alias"] is not None:
            if j["alias"] in known or j["alias"] == "_":
                raise DSLError("join alias '%s' is already defined" % j["alias"])
            known.add(j["alias"])


def legal_override(old, new):
    return old == new or (old == INT and new == FLOAT)


def resolve_schema(prog, name, stack=()):
    if name not in prog.schemas:
        raise DSLError("unknown schema '%s'" % name)
    if name in stack:
        raise DSLError("circular schema inheritance: %s" % " -> ".join(stack + (name,)))
    base, own = prog.schemas[name]
    fields = []
    if base is not None:
        fields = [list(f) for f in resolve_schema(prog, base, stack + (name,))]
    idx = {f[0]: i for i, f in enumerate(fields)}
    for fname, ftyp, expr, _ in own:
        if fname in idx:
            f = fields[idx[fname]]
            if not legal_override(f[1], ftyp):
                raise TypeErr("illegal type override of '%s' in schema '%s': %s -> %s"
                              % (fname, name, f[1], ftyp))
            f[1] = ftyp
            if expr is not None:
                f[2] = expr
        else:
            idx[fname] = len(fields)
            fields.append([fname, ftyp, expr])
    return [tuple(f) for f in fields]


def calc_type_ok(inferred, declared):
    return inferred == declared or (inferred == INT and declared == FLOAT)


def validate_schema_fields(fields):
    env = {}
    names = [f[0] for f in fields]
    for i, (fname, ftyp, expr) in enumerate(fields):
        if expr is not None:
            for c in col_names(expr):
                if c not in env:
                    if c in names:
                        raise DSLError("schema field '%s' references '%s' before it is declared"
                                       % (fname, c))
                    raise DSLError("schema field '%s' references unknown field '%s'" % (fname, c))
            t = typecheck(expr, env, "row")
            if not calc_type_ok(t, ftyp):
                raise TypeErr("calculated field '%s' declared %s but expression is %s"
                              % (fname, ftyp, t))
        env[fname] = ftyp


INT_PARAM_RE = re.compile(r"^[+-]?\d+$")


def parse_param_value(name, typ, raw, tz):
    s = raw.strip()
    try:
        if typ == STRING:
            return raw
        if typ == INT:
            if not INT_PARAM_RE.match(s):
                raise ValueError()
            return int(s)
        if typ == FLOAT:
            return parse_float(s)
        if typ == BOOL:
            if s.lower() not in ("true", "false"):
                raise ValueError()
            return s.lower() == "true"
        if typ == TIMESTAMP:
            return parse_iso(s, tz)
    except (ValueError, OverflowError):
        pass
    raise TypeErr("parameter '%s' value %r is not a valid %s" % (name, raw, typ))


def resolve_params(prog, cli, tz):
    values = {}
    for name, (typ, default) in prog.params.items():
        if typ is None:
            typ = default.typ if default is not None else STRING
        if name in cli:
            values[name] = (typ, parse_param_value(name, typ, cli[name], tz))
        elif default is not None:
            v = default.value
            if typ == default.typ:
                pass
            elif typ == FLOAT and default.typ == INT:
                v = float(v)
            elif typ == TIMESTAMP and default.typ == STRING:
                v = parse_param_value(name, typ, v, tz)
            else:
                raise TypeErr("parameter '%s' default is %s, declared %s"
                              % (name, default.typ, typ))
            values[name] = (typ, v)
        else:
            raise DSLError("parameter '%s' has no default and was not provided" % name)
    return values


def subst_params(node, params):
    if isinstance(node, Call) and node.name == "param":
        name = node.args[0].value
        if name not in params:
            raise DSLError("unknown parameter '%s'" % name)
        typ, v = params[name]
        lit = Lit(v, typ)
        lit.from_param = True
        return lit
    if isinstance(node, Unary):
        return Unary(node.op, subst_params(node.operand, params))
    if isinstance(node, Binary):
        return Binary(node.op, subst_params(node.left, params), subst_params(node.right, params))
    if isinstance(node, Call):
        return Call(node.name, [subst_params(a, params) for a in node.args])
    if isinstance(node, Cast):
        return Cast(subst_params(node.expr, params), node.typ)
    return node


def prepare(prog, cli_params, tz):
    """Resolve schemas and params; substitute params into all expressions."""
    params = resolve_params(prog, cli_params, tz)
    prog.param_values = params

    def sub(e):
        return subst_params(e, params) if e is not None else None

    for sname in list(prog.schemas):
        base, own = prog.schemas[sname]
        prog.schemas[sname] = (base, [(f, t, sub(e), ln) for f, t, e, ln in own])
    def sub_stmts(stmts):
        new = []
        for kind, payload, line in stmts:
            if kind in ("filter",):
                payload = sub(payload)
            elif kind == "apply":
                payload = (sub(payload[0]), payload[1])
            elif kind == "calc":
                n, e, t, st = payload
                payload = (n, sub(e), t, st)
            new.append((kind, payload, line))
        return new
    prog.stmts = sub_stmts(prog.stmts)
    prog.with_blocks = [(a, sub_stmts(st), ln) for a, st, ln in prog.with_blocks]
    for j in prog.joins:
        j["on"] = sub(j["on"])
        j["project"] = [(sub(e), n) for e, n in j["project"]]
    if prog.schema_name is not None:
        # Resolve every schema (detects cycles / illegal overrides everywhere)
        for sname in prog.schemas:
            resolve_schema(prog, sname)
        prog.schema_fields = resolve_schema(prog, prog.schema_name)
        for sname in prog.schemas:
            validate_schema_fields(resolve_schema(prog, sname))


# --------------------------------------------------------------------------
# Type checking
# --------------------------------------------------------------------------
def typecheck(node, schema, stage="row"):
    if isinstance(node, Lit):
        return node.typ
    if isinstance(node, Col):
        if node.name not in schema:
            raise TypeErr("unknown column '%s'" % node.name)
        return schema[node.name]
    if isinstance(node, Unary):
        t = typecheck(node.operand, schema, stage)
        if node.op == "!":
            if t != BOOL:
                raise TypeErr("'!' requires a boolean operand, got %s" % t)
            return BOOL
        if t not in NUMERIC:
            raise TypeErr("unary '%s' requires a numeric operand, got %s" % (node.op, t))
        return t
    if isinstance(node, Binary):
        op = node.op
        if op == "in":
            if not (isinstance(node.left, Lit) and node.left.typ == STRING):
                raise TypeErr("left side of 'in' must be a string literal")
            if not isinstance(node.right, Col):
                raise TypeErr("right side of 'in' must be a string column")
            rt = typecheck(node.right, schema, stage)
            if rt != STRING:
                raise TypeErr("right side of 'in' must be a string column, got %s" % rt)
            return BOOL
        lt = typecheck(node.left, schema, stage)
        rt = typecheck(node.right, schema, stage)
        if op in ("&", "|"):
            if lt != BOOL or rt != BOOL:
                raise TypeErr("'%s' requires boolean operands, got %s and %s" % (op, lt, rt))
            return BOOL
        if op in CMP_OPS:
            if lt in NUMERIC and rt in NUMERIC:
                return BOOL
            if lt == rt and lt in (STRING, TIMESTAMP):
                return BOOL
            if lt == rt == BOOL and op in ("==", "!="):
                return BOOL
            raise TypeErr("cannot compare %s with %s using '%s'" % (lt, rt, op))
        if op in ("+", "-", "*", "/"):
            if lt not in NUMERIC or rt not in NUMERIC:
                raise TypeErr("'%s' requires numeric operands, got %s and %s" % (op, lt, rt))
            if op == "/":
                return FLOAT
            return INT if (lt == INT and rt == INT) else FLOAT
        raise TypeErr("unknown operator '%s'" % op)
    if isinstance(node, Cast):
        src = typecheck(node.expr, schema, stage)
        dst = node.typ
        ok = (src == dst or dst == STRING or src == STRING
              or (src in NUMERIC and dst in NUMERIC)
              or (src == BOOL and dst in NUMERIC) or (src in NUMERIC and dst == BOOL))
        if not ok:
            raise TypeErr("cannot cast %s to %s" % (src, dst))
        return dst
    if isinstance(node, Call) and node.name in ("lag", "lead"):
        if stage != "post":
            raise DSLError("%s() is only allowed in @stage(post_agg) calcs" % node.name)
        k = node.args[1]
        if not isinstance(k, Lit):
            raise DSLError("%s() offset must be an integer literal or int param" % node.name)
        if k.typ != INT:
            raise TypeErr("%s() offset must be an int, got %s" % (node.name, k.typ))
        if k.value <= 0:
            if getattr(k, "from_param", False):
                raise RuntimeErr("%s() offset must be positive, got %d" % (node.name, k.value))
            raise DSLError("%s() offset must be a positive integer" % node.name)
        return typecheck(node.args[0], schema, stage)
    if isinstance(node, Call) and node.name == "param":
        raise DSLError("unknown parameter '%s'" % node.args[0].value)
    if isinstance(node, Call):
        ats = [typecheck(a, schema, stage) for a in node.args]
        if node.name == "coalesce":
            a, b = ats
            if a == b:
                return a
            if a in NUMERIC and b in NUMERIC:
                return FLOAT
            raise TypeErr("coalesce() arguments must have the same type, got %s and %s" % (a, b))
        if node.name in STR_FUNCS:
            if ats[0] != STRING or ats[1] != STRING:
                raise TypeErr("%s() requires string arguments, got %s and %s"
                              % (node.name, ats[0], ats[1]))
            return BOOL
        if node.name == "len":
            if ats[0] != STRING:
                raise TypeErr("len() requires a string argument, got %s" % ats[0])
            return INT
        if node.name in ("day", "month", "year"):
            if ats[0] != TIMESTAMP:
                raise TypeErr("%s() requires a timestamp argument, got %s" % (node.name, ats[0]))
            return INT
        if node.name == "round":
            if ats[0] not in NUMERIC:
                raise TypeErr("round() requires a numeric argument, got %s" % ats[0])
            if len(ats) > 1 and ats[1] != INT:
                raise TypeErr("round() digits must be an integer, got %s" % ats[1])
            return FLOAT
    raise TypeErr("invalid expression")


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------
def round_half_away(x, digits):
    if x is None:
        return None
    d = Decimal(repr(float(x)))
    q = Decimal(1).scaleb(-digits)
    try:
        r = d.quantize(q, rounding=ROUND_HALF_UP)
    except Exception:
        return float(x)
    return check_finite(float(r))


def evaluate(node, row, ctx=None):
    if isinstance(node, Lit):
        return node.value
    if isinstance(node, Col):
        return row.get(node.name)
    if isinstance(node, Unary):
        v = evaluate(node.operand, row, ctx)
        if node.op == "!":
            return None if v is None else (not v)
        if v is None:
            return None
        return -v if node.op == "-" else v
    if isinstance(node, Binary):
        op = node.op
        if op == "&":
            l = evaluate(node.left, row, ctx)
            if l is False:
                return False
            r = evaluate(node.right, row, ctx)
            if r is False:
                return False
            if l is None or r is None:
                return None
            return True
        if op == "|":
            l = evaluate(node.left, row, ctx)
            if l is True:
                return True
            r = evaluate(node.right, row, ctx)
            if r is True:
                return True
            if l is None or r is None:
                return None
            return False
        l = evaluate(node.left, row, ctx)
        r = evaluate(node.right, row, ctx)
        if op == "in":
            if l is None or r is None:
                return None
            return l in r
        if op in CMP_OPS:
            if l is None or r is None:
                return None
            if op == "<":
                return l < r
            if op == "<=":
                return l <= r
            if op == ">":
                return l > r
            if op == ">=":
                return l >= r
            if op == "==":
                return l == r
            return l != r
        if l is None or r is None:
            return None
        try:
            if op == "+":
                res = l + r
            elif op == "-":
                res = l - r
            elif op == "*":
                res = l * r
            else:
                if r == 0:
                    raise RuntimeErr("division by zero")
                res = l / r
        except OverflowError:
            raise RuntimeErr("numeric overflow")
        return check_finite(res)
    if isinstance(node, Cast):
        return do_cast(evaluate(node.expr, row, ctx), node.typ)
    if isinstance(node, Call) and node.name in ("lag", "lead"):
        if ctx is None:
            return None
        rows, idx = ctx
        k = node.args[1].value
        j = idx - k if node.name == "lag" else idx + k
        if j < 0 or j >= len(rows):
            return None
        return evaluate(node.args[0], rows[j], (rows, j))
    if isinstance(node, Call) and node.name == "coalesce":
        a = evaluate(node.args[0], row, ctx)
        if a is None or (isinstance(a, float) and math.isnan(a)):
            return evaluate(node.args[1], row, ctx)
        return a
    if isinstance(node, Call):
        args = [evaluate(a, row, ctx) for a in node.args]
        v = args[0]
        if node.name in STR_FUNCS:
            w = args[1]
            if v is None or w is None:
                return None
            if node.name == "starts_with":
                return v.startswith(w)
            if node.name == "ends_with":
                return v.endswith(w)
            return w in v
        if v is None:
            return None
        if node.name == "len":
            return len(v)
        if node.name == "day":
            return v.astimezone(timezone.utc).day
        if node.name == "month":
            return v.astimezone(timezone.utc).month
        if node.name == "year":
            return v.astimezone(timezone.utc).year
        if node.name == "round":
            digits = args[1] if len(args) > 1 else 0
            if digits is None:
                return None
            return round_half_away(v, int(digits))
    raise RuntimeErr("cannot evaluate expression")


DEFAULT_TZ = [timezone.utc]


def do_cast(v, typ):
    if v is None:
        return None
    try:
        if typ == STRING:
            if isinstance(v, bool):
                return "true" if v else "false"
            if isinstance(v, datetime):
                return fmt_ts(v)
            return str(v)
        if typ == INT:
            if isinstance(v, str):
                s = v.strip()
                if INT_PARAM_RE.match(s):
                    return int(s)
                return int(parse_float(s))
            return int(v)
        if typ == FLOAT:
            if isinstance(v, str):
                return parse_float(v.strip())
            return check_finite(float(v))
        if typ == BOOL:
            if isinstance(v, str):
                s = v.strip().lower()
                if s not in ("true", "false"):
                    raise ValueError()
                return s == "true"
            return bool(v)
        if typ == TIMESTAMP:
            if isinstance(v, datetime):
                return v
            return parse_iso(str(v), DEFAULT_TZ[0])
    except (ValueError, OverflowError):
        pass
    raise RuntimeErr("cannot cast %r to %s" % (v, typ))


# --------------------------------------------------------------------------
# Timestamps
# --------------------------------------------------------------------------
ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})"
    r"(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?)?"
    r"\s*(Z|z|[+-]\d{2}(?::?\d{2})?)?$"
)


def parse_iso(s, default_tz):
    m = ISO_RE.match(s.strip())
    if not m:
        raise ValueError("invalid ISO 8601 timestamp: %r" % s)
    y, mo, d, hh, mi, ss, frac, off = m.groups()
    micro = 0
    if frac:
        micro = int((frac + "000000")[:6])
    dt = datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0), int(ss or 0), micro)
    if off is None:
        return attach_tz(dt, default_tz)
    if off in ("Z", "z"):
        return dt.replace(tzinfo=timezone.utc)
    sign = 1 if off[0] == "+" else -1
    body = off[1:].replace(":", "")
    oh = int(body[:2])
    om = int(body[2:4]) if len(body) > 2 else 0
    return dt.replace(tzinfo=timezone(sign * timedelta(hours=oh, minutes=om)))


def attach_tz(dt, tz):
    if tz is timezone.utc:
        return dt.replace(tzinfo=timezone.utc)
    return dt.replace(tzinfo=tz)


def make_ts_parser(fmt, tz):
    if fmt is None:
        return lambda s: parse_iso(s, tz)

    def p(s):
        dt = datetime.strptime(s.strip(), fmt)
        if dt.tzinfo is None:
            dt = attach_tz(dt, tz)
        return dt
    return p


def fmt_ts(dt):
    u = dt.astimezone(timezone.utc)
    s = u.strftime("%Y-%m-%dT%H:%M:%S")
    if u.microsecond:
        s += (".%06d" % u.microsecond).rstrip("0")
    return s + "Z"


def epoch_us(dt):
    return (dt - EPOCH) // timedelta(microseconds=1)


# --------------------------------------------------------------------------
# CSV loading
# --------------------------------------------------------------------------
INT_VAL_RE = re.compile(r"^[+-]?\d+$")


def parse_float(s):
    v = float(s)
    if not math.isfinite(v):
        raise ValueError("non-finite")
    return v


FLOAT_VAL_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
DEFAULT_NULLS = ("null", "NULL", "NaN")

PARSE_TYPE_MISMATCH = "PARSE_TYPE_MISMATCH"
TIMESTAMP_PARSE_ERROR = "TIMESTAMP_PARSE_ERROR"
RUNTIME_ERROR = "RUNTIME_ERROR"
TYPE_ERROR = "TYPE_ERROR"
MISSING_REQUIRED_FIELD = "MISSING_REQUIRED_FIELD"
PARQUET_TYPE_MISMATCH = "PARQUET_TYPE_MISMATCH"


class BadValue(Exception):
    def __init__(self, cls, msg, ctx=None):
        super().__init__(msg)
        self.cls = cls
        self.msg = msg
        self.ctx = ctx or {}


def infer_type(values):
    vals = [v.strip() for v in values]
    vals = [v for v in vals if v != ""]
    if not vals:
        return STRING
    if all(INT_VAL_RE.match(v) for v in vals):
        return INT
    try:
        for v in vals:
            if not FLOAT_VAL_RE.match(v):
                raise ValueError()
            parse_float(v)
        return FLOAT
    except (ValueError, OverflowError):
        pass
    if all(v.lower() in ("true", "false") for v in vals):
        return BOOL
    return STRING


def is_null_text(s, nulls):
    st = s.strip()
    return st == "" or s in nulls or st in nulls


def conv_text(s, t, col, ts_parser, nulls):
    if is_null_text(s, nulls):
        return None
    if t == STRING:
        return s
    st = s.strip()
    ctx = {"column": col, "value": s, "expected_type": t}
    if t == TIMESTAMP:
        try:
            return ts_parser(st)
        except (ValueError, OverflowError, TypeError):
            raise BadValue(TIMESTAMP_PARSE_ERROR,
                           "cannot parse timestamp %r in column '%s'" % (s, col), ctx)
    try:
        if t == INT:
            if not INT_VAL_RE.match(st):
                raise ValueError()
            return int(st)
        if t == FLOAT:
            if not FLOAT_VAL_RE.match(st):
                raise ValueError()
            return parse_float(st)
        if t == BOOL:
            low = st.lower()
            if low not in ("true", "false"):
                raise ValueError()
            return low == "true"
    except (ValueError, OverflowError):
        pass
    raise BadValue(PARSE_TYPE_MISMATCH,
                   "invalid %s value %r in column '%s'" % (t, s, col), ctx)


EXT_FORMATS = ((".csv.gz", "csv"), (".csv", "csv"), (".tsv.gz", "tsv"), (".tsv", "tsv"),
               (".parquet", "parquet"))


def ext_format(path):
    low = os.path.basename(path).lower()
    for ext, f in EXT_FORMATS:
        if low.endswith(ext):
            return f
    return None


def detect_format(path, forced):
    f = ext_format(path)
    if f is not None:
        return f
    if forced != "auto":
        return forced
    try:
        with open(path, "rb") as fh:
            head = fh.read(4)
    except OSError as e:
        raise IOErr("cannot read input '%s': %s" % (path, e))
    if head == b"PAR1":
        return "parquet"
    if os.path.basename(path).lower().endswith((".tsv.gz", ".tsv")):
        return "tsv"
    return "csv"


def discover_inputs(inputs, recursive, forced):
    found = {}

    def add(p):
        key = os.path.realpath(p)
        disp = os.path.normpath(p)
        if key not in found or disp < found[key]:
            found[key] = disp

    def wanted(name):
        if name.startswith("."):
            return False
        if ext_format(name) is not None:
            return True
        return forced != "auto" and "." not in name

    def scan_dir(d):
        if recursive:
            for root, dirs, files in os.walk(d):
                dirs[:] = sorted(x for x in dirs if not x.startswith("."))
                for fn in files:
                    if wanted(fn):
                        add(os.path.join(root, fn))
        else:
            try:
                names = os.listdir(d)
            except OSError as e:
                raise IOErr("cannot list directory '%s': %s" % (d, e))
            for fn in names:
                p = os.path.join(d, fn)
                if os.path.isfile(p) and wanted(fn):
                    add(p)

    for inp in inputs:
        if os.path.isdir(inp):
            scan_dir(inp)
        elif os.path.isfile(inp):
            add(inp)
        elif glob.has_magic(inp):
            for m in sorted(glob.glob(inp, recursive=True)):
                if os.path.isdir(m):
                    scan_dir(m)
                elif os.path.isfile(m):
                    add(m)
        else:
            raise IOErr("input path not found: '%s'" % inp)
    if not found:
        raise IOErr("no input files matched")
    return sorted(found.values())


class TextInput:
    def __init__(self, path, header, recs):
        self.path = path
        self.header = header
        self.recs = recs
        self.columns = set(header)


class ParquetInput:
    def __init__(self, path, table):
        self.path = path
        self.table = table
        self.columns = set(table.column_names)


def read_text(path, delim):
    try:
        with open(path, "rb") as fh:
            magic = fh.read(2)
        if magic == b"\x1f\x8b":
            f = gzip.open(path, "rt", encoding="utf-8-sig", newline="")
        else:
            f = open(path, "r", encoding="utf-8-sig", newline="")
        with f:
            reader = csv.reader(f, delimiter=delim, quotechar='"', doublequote=True)
            try:
                header = next(reader)
            except StopIteration:
                raise IOErr("input file '%s' is empty (header row required)" % path)
            recs = []
            while True:
                start = reader.line_num + 1
                try:
                    r = next(reader)
                except StopIteration:
                    break
                if not r or (len(r) == 1 and r[0].strip() == ""):
                    continue
                recs.append((start, r))
    except IOErr:
        raise
    except (OSError, EOFError, zlib.error, UnicodeDecodeError, csv.Error) as e:
        raise IOErr("cannot read input '%s': %s" % (path, e))
    header = [h.strip() for h in header]
    if len(set(header)) != len(header):
        raise IOErr("duplicate column names in header of '%s'" % path)
    return TextInput(path, header, recs)


def read_parquet(path):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise IOErr("parquet support requires pyarrow")
    try:
        table = pq.read_table(path)
    except Exception as e:  # pyarrow raises a variety of error types
        raise IOErr("cannot read parquet '%s': %s" % (path, e))
    if len(set(table.column_names)) != len(table.column_names):
        raise IOErr("duplicate column names in parquet '%s'" % path)
    return ParquetInput(path, table)


def load_inputs(paths, forced):
    out = []
    for p in paths:
        fmt = detect_format(p, forced)
        out.append(tracked_read(p, fmt, "default"))
    return out


def arrow_kind(at):
    import pyarrow as pa
    if pa.types.is_dictionary(at):
        at = at.value_type
    if pa.types.is_boolean(at):
        return BOOL
    if pa.types.is_integer(at):
        return INT
    if pa.types.is_floating(at) or pa.types.is_decimal(at):
        return FLOAT
    if pa.types.is_string(at) or pa.types.is_large_string(at) \
            or pa.types.is_binary(at) or pa.types.is_large_binary(at):
        return STRING
    if pa.types.is_timestamp(at):
        return TIMESTAMP
    return None


NAIVE_EPOCH = datetime(1970, 1, 1)
_BADCELL = object()


def parquet_column(table, name, t, tz):
    """Return a list of python values (or (_BADCELL, msg)) for column `name` as type t."""
    import pyarrow as pa
    col = table.column(name)
    at = col.type
    if pa.types.is_dictionary(at):
        col = col.cast(at.value_type)
        at = at.value_type
    kind = arrow_kind(at)
    n = len(col)
    ok = kind == t or (t == FLOAT and kind == INT)
    if kind == FLOAT and pa.types.is_decimal(at):
        ok = ok and t == FLOAT
    if not ok:
        vals = col.to_pylist() if n else []
        msg = "parquet column '%s' has type %s, expected %s" % (name, at, t)
        return [None if v is None else (_BADCELL, msg, repr(v)) for v in vals]
    if t == TIMESTAMP:
        unit = at.unit
        tzname = at.tz
        raw = col.cast(pa.int64()).to_pylist()
        div = {"s": None, "ms": None, "us": 1, "ns": 1000}[unit]
        out = []
        for v in raw:
            if v is None:
                out.append(None)
                continue
            if unit == "s":
                us = v * 1000000
            elif unit == "ms":
                us = v * 1000
            else:
                us = v // div
            try:
                if tzname:
                    out.append(EPOCH + timedelta(microseconds=us))
                else:
                    naive = NAIVE_EPOCH + timedelta(microseconds=us)
                    out.append(attach_tz(naive, tz).astimezone(timezone.utc))
            except (OverflowError, ValueError):
                out.append((_BADCELL, "timestamp out of range in column '%s'" % name, str(v)))
        return out
    vals = col.to_pylist()
    out = []
    for v in vals:
        if v is None:
            out.append(None)
        elif t == STRING:
            if isinstance(v, bytes):
                try:
                    v = v.decode("utf-8")
                except UnicodeDecodeError:
                    out.append((_BADCELL, "invalid UTF-8 in column '%s'" % name, repr(v)))
                    continue
            out.append(v)
        elif t == FLOAT:
            f = float(v)
            out.append(None if math.isnan(f) else
                       (f if math.isfinite(f) else
                        (_BADCELL, "non-finite value in column '%s'" % name, repr(v))))
        elif t == INT:
            out.append(int(v))
        else:
            out.append(v)
    return out


def build_schema(prog, inputs):
    """Column name -> type for physical columns read from input files."""
    if prog.schema_fields is not None:
        return {n: t for n, t, e in prog.schema_fields if e is None}
    schema = dict(REQUIRED)
    text_vals = {}
    pq_types = {}
    order = []
    for inp in inputs:
        if isinstance(inp, TextInput):
            for i, h in enumerate(inp.header):
                if h in REQUIRED:
                    continue
                if h not in text_vals and h not in pq_types:
                    order.append(h)
                lst = text_vals.setdefault(h, [])
                lst.extend(r[i] for _, r in inp.recs if i < len(r))
        else:
            for fld in inp.table.schema:
                h = fld.name
                if h in REQUIRED:
                    continue
                k = arrow_kind(fld.type)
                if k is None:
                    continue
                if h not in text_vals and h not in pq_types:
                    order.append(h)
                pq_types.setdefault(h, set()).add(k)
    for h in order:
        kinds = set(pq_types.get(h, ()))
        if h in text_vals:
            vals = [v for v in text_vals[h] if not is_null_text(v, NULLS[0])]
            if vals or not kinds:
                kinds.add(infer_type(vals))
        if len(kinds) == 1:
            schema[h] = kinds.pop()
        elif kinds <= {INT, FLOAT}:
            schema[h] = FLOAT
        else:
            schema[h] = STRING
    return schema


NULLS = [frozenset(DEFAULT_NULLS)]


def gen_records(inputs, colschema, ts_parser, tz, strict):
    """Yield (meta, row, err) in deterministic file/line order.

    meta = (file, line_or_None, sort_index, extra_ctx)
    err  = None or (classification, message, context)
    """
    nulls = NULLS[0]
    for inp in inputs:
        missing = [c for c in colschema if c not in inp.columns]
        if missing and strict:
            raise TypeErr("input '%s' is missing column(s): %s" % (inp.path, ", ".join(missing)))
        if isinstance(inp, TextInput):
            idx = {h: i for i, h in enumerate(inp.header)}
            nh = len(inp.header)
            for line, r in inp.recs:
                meta = (inp.path, line, line, {})
                if len(r) != nh:
                    cls = MISSING_REQUIRED_FIELD if len(r) < nh else PARSE_TYPE_MISMATCH
                    yield meta, None, (cls, "row has %d fields, expected %d" % (len(r), nh),
                                       {"fields": len(r), "expected_fields": nh})
                    continue
                row = {}
                err = None
                for c, t in colschema.items():
                    i = idx.get(c)
                    if i is None:
                        row[c] = None
                        continue
                    try:
                        row[c] = conv_text(r[i], t, c, ts_parser, nulls)
                    except BadValue as e:
                        err = (e.cls, e.msg, e.ctx)
                        break
                yield meta, (None if err else row), err
        else:
            table = inp.table
            cols = {}
            for c, t in colschema.items():
                if c in inp.columns:
                    cols[c] = parquet_column(table, c, t, tz)
            for i in range(table.num_rows):
                meta = (inp.path, None, i + 1, {"row_index": i})
                row = {}
                err = None
                for c, t in colschema.items():
                    lst = cols.get(c)
                    v = None if lst is None else lst[i]
                    if isinstance(v, tuple) and len(v) == 3 and v[0] is _BADCELL:
                        err = (PARQUET_TYPE_MISMATCH, v[1],
                               {"column": c, "value": v[2], "expected_type": t, "row_index": i})
                        break
                    row[c] = v
                yield meta, (None if err else row), err


class BadLog:
    def __init__(self, path, strict):
        self.path = path
        self.strict = strict
        self.records = []

    def add(self, meta, cls, msg, ctx):
        f, line, sidx, extra = meta
        c = dict(extra)
        c.update(ctx or {})
        self.records.append((f, sidx, len(self.records), {
            "file": f, "line": line, "error": cls, "message": msg, "context": c}))
        if self.strict:
            self.write()
            if cls == RUNTIME_ERROR:
                raise RuntimeErr("%s (%s line %s)" % (msg, f, line if line is not None else sidx))
            raise TypeErr("%s (%s line %s)" % (msg, f, line if line is not None else sidx))

    def write(self):
        if not self.path or not self.records:
            return
        recs = sorted(self.records, key=lambda r: (r[0], r[1], r[2]))
        try:
            with open(self.path, "w", encoding="utf-8") as fh:
                for _, _, _, obj in recs:
                    fh.write(json.dumps(obj, ensure_ascii=False, sort_keys=True,
                                        default=str) + "\n")
        except OSError as e:
            raise IOErr("cannot write bad records '%s': %s" % (self.path, e))



# --------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------
def exact_sum(values):
    """Order-independent sum (exact for ints, correctly rounded for floats)."""
    if any(isinstance(v, float) for v in values):
        try:
            return math.fsum(values)
        except OverflowError:
            raise RuntimeErr("numeric overflow")
    return sum(values)


def compute_agg(fn, values, nrows):
    if fn == "count":
        return nrows if values is None else len(values)
    if not values:
        return None
    n = len(values)
    if fn == "sum":
        res = exact_sum(values)
    elif fn == "average":
        res = exact_sum(values) / n
    elif fn == "median":
        s = sorted(values)
        mid = n // 2
        res = s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2
    elif fn in ("var", "std"):
        mean = exact_sum(values) / n
        res = math.fsum((v - mean) ** 2 for v in values) / n
        if fn == "std":
            res = math.sqrt(res)
    elif fn == "min":
        res = min(values)
    elif fn == "max":
        res = max(values)
    else:
        raise RuntimeErr("unknown aggregate %s" % fn)
    return check_finite(res)


def sort_key_value(v):
    if v is None:
        return (0, 0)
    if isinstance(v, datetime):
        return (1, epoch_us(v))
    if isinstance(v, bool):
        return (1, int(v))
    return (1, v)


def json_value(v):
    if isinstance(v, datetime):
        return fmt_ts(v)
    if isinstance(v, float):
        check_finite(v)
    return v


# --------------------------------------------------------------------------
# Pipeline
# --------------------------------------------------------------------------
def agg_result_type(fn, coltype):
    if fn == "count":
        return INT
    if fn in ("sum", "min", "max"):
        return coltype
    return FLOAT


def coerce_calc(v, typ):
    if typ == FLOAT and isinstance(v, int) and not isinstance(v, bool):
        return float(v)
    return v


def run(prog, schema, rows, on_bad):
    stmts = prog.stmts
    schema = dict(schema)
    group_cols = None
    window_secs = None
    aggs = None
    for kind, payload, _ in stmts:
        if kind == "group_by":
            group_cols = payload
        elif kind == "window":
            window_secs = payload
        elif kind == "aggregate":
            aggs = payload
    agg_aliases = {a[2] for a in aggs}
    apply_names = {p[1] for k, p, _ in stmts if k == "apply"}

    row_ops = []
    # 1) schema-level calculated fields (stage pre)
    for fname, ftyp, expr in (prog.schema_fields or []):
        if expr is not None:
            schema[fname] = ftyp
            row_ops.append(("calc", (expr, fname, ftyp)))
    # 2) pipeline-level pre calcs
    post_calcs = []
    for kind, payload, _ in stmts:
        if kind != "calc":
            continue
        name, expr, typ, stage = payload
        if stage == "post_agg":
            post_calcs.append(payload)
            continue
        if name in schema or name in apply_names:
            raise DSLError("calc '%s' collides with an existing field" % name)
        for c in col_names(expr):
            if c not in schema and c in agg_aliases:
                raise DSLError("pre-stage calc '%s' cannot reference aggregate alias '%s'"
                               % (name, c))
        t = typecheck(expr, schema, "row")
        if not calc_type_ok(t, typ):
            raise TypeErr("calc '%s' declared %s but expression is %s" % (name, typ, t))
        schema[name] = typ
        row_ops.append(("calc", (expr, name, typ)))
    # 3) filter / apply in order
    for kind, payload, _ in stmts:
        if kind == "filter":
            t = typecheck(payload, schema, "row")
            if t != BOOL:
                raise TypeErr("filter expression must be boolean, got %s" % t)
            row_ops.append(("filter", payload))
        elif kind == "apply":
            expr, name = payload
            t = typecheck(expr, schema, "row")
            schema[name] = t
            row_ops.append(("apply", (expr, name)))

    if group_cols:
        for c in group_cols:
            if c not in schema:
                raise TypeErr("unknown group_by column '%s'" % c)
    if window_secs is not None:
        if schema.get("timestamp") != TIMESTAMP:
            raise TypeErr("window requires a 'timestamp' column of type timestamp")
    for fn, col, alias in aggs:
        if col is None:
            continue
        if col not in schema:
            raise TypeErr("unknown aggregate column '%s'" % col)
        if fn != "count" and schema[col] not in NUMERIC:
            raise TypeErr("%s() requires a numeric column, '%s' is %s" % (fn, col, schema[col]))

    # Post-aggregation typing environment
    post_env = {}
    if window_secs is not None:
        post_env["window_start"] = TIMESTAMP
        post_env["window_end"] = TIMESTAMP
    for c in (group_cols or []):
        post_env[c] = schema[c]
    for fn, col, alias in aggs:
        post_env[alias] = agg_result_type(fn, schema.get(col))
    for name, expr, typ, stage in post_calcs:
        if name in post_env or name in ("window_start", "window_end"):
            raise DSLError("post_agg calc '%s' collides with an existing output field" % name)
        t = typecheck(expr, post_env, "post")
        if not calc_type_ok(t, typ):
            raise TypeErr("calc '%s' declared %s but expression is %s" % (name, typ, t))
        post_env[name] = typ

    # Row-level pipeline
    win_us = window_secs * 1000000 if window_secs is not None else None
    out_rows = []
    for meta, row, err in rows:
        if err is not None:
            on_bad(meta, *err)
            continue
        row = dict(row)
        keep = True
        where = None
        try:
            for kind, p in row_ops:
                if kind == "filter":
                    where = ("filter", None)
                    if evaluate(p, row) is not True:
                        keep = False
                        break
                elif kind == "calc":
                    expr, name, typ = p
                    where = ("calc", name)
                    row[name] = coerce_calc(evaluate(expr, row), typ)
                else:
                    expr, name = p
                    where = ("apply", name)
                    row[name] = evaluate(expr, row)
        except RuntimeErr as e:
            on_bad(meta, RUNTIME_ERROR, e.msg,
                   {"stage": "pre", "op": where[0], "field": where[1]})
            continue
        except (TypeErr, TypeError) as e:
            on_bad(meta, TYPE_ERROR, getattr(e, "msg", str(e)),
                   {"stage": "pre", "op": where[0], "field": where[1]})
            continue
        if not keep:
            continue
        if win_us is not None and row.get("timestamp") is None:
            on_bad(meta, MISSING_REQUIRED_FIELD, "timestamp is null; cannot assign window",
                   {"column": "timestamp"})
            continue
        out_rows.append(row)

    buckets = {}
    for row in out_rows:
        key = []
        if win_us is not None:
            ts = row.get("timestamp")
            key.append((epoch_us(ts) // win_us) * win_us)
        if group_cols:
            for c in group_cols:
                key.append(row.get(c))
        buckets.setdefault(tuple(key), []).append(row)

    sorted_aggs = sorted(aggs, key=lambda a: a[2])

    def agg_obj(brows):
        obj = {}
        for fn, col, alias in sorted_aggs:
            if col is None:
                vals = None
            else:
                vals = [r.get(col) for r in brows if r.get(col) is not None]
            obj[alias] = compute_agg(fn, vals, len(brows))
        return obj

    single = win_us is None and not group_cols
    objs = []
    if single:
        objs.append(agg_obj(out_rows))
    else:
        def bkey(k):
            return tuple(sort_key_value(v) for v in k)

        for key in sorted(buckets, key=bkey):
            obj = {}
            rest = list(key)
            if win_us is not None:
                start_us = rest.pop(0)
                start = EPOCH + timedelta(microseconds=start_us)
                obj["window_start"] = start
                obj["window_end"] = start + timedelta(microseconds=win_us)
            if group_cols:
                for c, v in zip(group_cols, rest):
                    obj[c] = v
            obj.update(agg_obj(buckets[key]))
            objs.append(obj)

    # Post-aggregation calcs, evaluated calc-by-calc over the sorted result
    for name, expr, typ, stage in post_calcs:
        vals = [coerce_calc(evaluate(expr, objs[i], (objs, i)), typ) for i in range(len(objs))]
        for o, v in zip(objs, vals):
            o[name] = v
    post_names = sorted(p[0] for p in post_calcs)

    result = []
    for o in objs:
        out = {}
        if win_us is not None:
            out["window_start"] = o["window_start"]
            out["window_end"] = o["window_end"]
        for c in (group_cols or []):
            out[c] = o[c]
        for _, _, alias in sorted_aggs:
            out[alias] = o[alias]
        for n in post_names:
            out[n] = o[n]
        result.append({k: json_value(v) for k, v in out.items()})
    return result[0] if single else result


# --------------------------------------------------------------------------
# Multi-source ingestion (ingest config)
# --------------------------------------------------------------------------
FORMATS = ("auto", "csv", "tsv", "parquet")
MAPPING_KEYS = ("drop", "rename", "cast", "defaults")
NO_PRECEDENCE = float("inf")


class SourceCfg:
    def __init__(self):
        self.name = None
        self.inputs = []
        self.recursive = False
        self.format = None
        self.schema = None
        self.precedence = NO_PRECEDENCE
        self.tz = None
        self.nulls = None
        self.drop = []
        self.rename = {}
        self.cast = {}
        self.defaults = {}
        self.required = []
        self.files = []


def _str_list(v, what, allow_str=True):
    if isinstance(v, str) and allow_str:
        return [v]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ConfigErr("%s must be a list of strings" % what)
    return list(v)


def _str_map(v, what):
    if v is None:
        return {}
    if not isinstance(v, dict) or not all(isinstance(k, str) for k in v):
        raise ConfigErr("%s must be a mapping" % what)
    return dict(v)


def load_ingest_config(path):
    if not os.path.exists(path):
        raise ConfigErr("ingest config '%s' not found" % path)
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise IOErr("cannot read ingest config '%s': %s" % (path, e))
    data = None
    try:
        data = json.loads(text)
    except ValueError:
        try:
            import yaml
        except ImportError:
            raise ConfigErr("ingest config is not valid JSON (YAML support unavailable)")
        try:
            data = yaml.safe_load(text)
        except Exception as e:
            msg = " ".join(str(e).split())
            raise ConfigErr("malformed ingest config: %s" % msg)
    if not isinstance(data, dict) or "sources" not in data:
        raise ConfigErr("ingest config must be a mapping with a 'sources' list")
    srcs = data["sources"]
    if not isinstance(srcs, list) or not srcs:
        raise ConfigErr("'sources' must be a non-empty list")
    out = []
    names = set()
    for i, s in enumerate(srcs):
        if not isinstance(s, dict):
            raise ConfigErr("sources[%d] must be a mapping" % i)
        c = SourceCfg()
        name = s.get("name")
        if not isinstance(name, str) or not IDENT_RE.fullmatch(name):
            raise ConfigErr("sources[%d].name must be an identifier" % i)
        if name in names:
            raise ConfigErr("duplicate source name '%s'" % name)
        names.add(name)
        c.name = name
        where = "source '%s'" % name
        if "inputs" not in s:
            raise ConfigErr("%s: 'inputs' is required" % where)
        c.inputs = _str_list(s["inputs"], "%s: inputs" % where)
        if not c.inputs:
            raise ConfigErr("%s: 'inputs' must not be empty" % where)
        rec = s.get("recursive", False)
        if not isinstance(rec, bool):
            raise ConfigErr("%s: 'recursive' must be a boolean" % where)
        c.recursive = rec
        fmt = s.get("format")
        if fmt is not None:
            if fmt not in FORMATS:
                raise ConfigErr("%s: invalid format %r" % (where, fmt))
            c.format = fmt
        sch = s.get("schema")
        if not isinstance(sch, str) or not sch:
            raise ConfigErr("%s: 'schema' is required" % where)
        c.schema = sch
        if s.get("precedence") is not None:
            p = s["precedence"]
            if isinstance(p, bool) or not isinstance(p, (int, float)):
                raise ConfigErr("%s: 'precedence' must be a number" % where)
            c.precedence = p
        if s.get("tz") is not None:
            if not isinstance(s["tz"], str):
                raise ConfigErr("%s: 'tz' must be a string" % where)
            try:
                c.tz = resolve_tz(s["tz"])
            except IOErr:
                raise ConfigErr("%s: unknown timezone %r" % (where, s["tz"]))
        if s.get("nulls") is not None:
            nv = s["nulls"]
            if isinstance(nv, str):
                nv = nv.split(",")
            c.nulls = frozenset(_str_list(nv, "%s: nulls" % where))
        mp = s.get("mapping")
        if mp is not None:
            if not isinstance(mp, dict):
                raise ConfigErr("%s: 'mapping' must be a mapping" % where)
            for k in mp:
                if k not in MAPPING_KEYS:
                    raise ConfigErr("%s: unknown mapping directive '%s'" % (where, k))
            if mp.get("drop") is not None:
                c.drop = _str_list(mp["drop"], "%s: mapping.drop" % where)
            c.rename = _str_map(mp.get("rename"), "%s: mapping.rename" % where)
            for k, v in c.rename.items():
                if not isinstance(v, str) or not v:
                    raise ConfigErr("%s: mapping.rename target for '%s' must be a string"
                                    % (where, k))
            c.cast = _str_map(mp.get("cast"), "%s: mapping.cast" % where)
            for k, v in c.cast.items():
                if v not in TYPES:
                    raise ConfigErr("%s: cannot cast '%s' to unknown type %r" % (where, k, v))
            c.defaults = _str_map(mp.get("defaults"), "%s: mapping.defaults" % where)
            for k, v in c.defaults.items():
                if v is not None and not isinstance(v, (str, int, float, bool, datetime)):
                    raise ConfigErr("%s: default for '%s' must be a scalar" % (where, k))
        if s.get("required") is not None:
            c.required = _str_list(s["required"], "%s: required" % where)
        out.append(c)
    return out


def _expand_pattern(pat, recursive, fmt, add):
    """Return True if anything matched."""
    found = [False]

    def wanted(name):
        if name.startswith("."):
            return False
        if ext_format(name) is not None:
            return True
        return fmt not in (None, "auto") and "." not in name

    def addf(p):
        found[0] = True
        add(p)

    def scan_dir(d):
        if recursive:
            for root, dirs, files in os.walk(d):
                dirs[:] = sorted(x for x in dirs if not x.startswith("."))
                for fn in files:
                    if wanted(fn):
                        addf(os.path.join(root, fn))
        else:
            try:
                names = os.listdir(d)
            except OSError as e:
                raise IOErr("cannot list directory '%s': %s" % (d, e))
            for fn in names:
                p = os.path.join(d, fn)
                if os.path.isfile(p) and wanted(fn):
                    addf(p)

    if os.path.isdir(pat):
        scan_dir(pat)
    elif os.path.isfile(pat):
        addf(pat)
    elif glob.has_magic(pat):
        for m in sorted(glob.glob(pat, recursive=recursive)):
            if os.path.isdir(m):
                scan_dir(m)
            elif os.path.isfile(m):
                addf(m)
    else:
        return None
    return found[0]


def assign_files(cfgs, config_dir, cli_recursive, cli_format):
    claims = {}   # abspath -> [(precedence, idx, display)]
    for idx, c in enumerate(cfgs):
        fmt = c.format or cli_format
        rec = c.recursive or cli_recursive
        for pat in c.inputs:
            cands = [pat]
            if not os.path.isabs(pat) and config_dir and \
                    os.path.abspath(config_dir) != os.path.abspath("."):
                cands.append(os.path.join(config_dir, pat))
            matched = []
            res = None
            for cand in cands:
                matched = []
                res = _expand_pattern(cand, rec, fmt, matched.append)
                if res:
                    break
            if res is None and all(not glob.has_magic(x) for x in cands):
                raise IOErr("input path not found: '%s' (source '%s')" % (pat, c.name))
            for p in matched:
                key = os.path.abspath(p)
                lst = claims.setdefault(key, [])
                if not any(i == idx for _, i, _ in lst):
                    lst.append((c.precedence, idx, os.path.normpath(p)))
    for c in cfgs:
        c.files = []
    for key in sorted(claims):
        lst = claims[key]
        best = min(p for p, _, _ in lst)
        winners = [x for x in lst if x[0] == best]
        if len(winners) > 1:
            raise ConfigErr("file '%s' matches sources %s with equal precedence"
                            % (winners[0][2], ", ".join(sorted(cfgs[i].name
                                                               for _, i, _ in winners))))
        _, i, disp = winners[0]
        cfgs[i].files.append((key, disp))
    for c in cfgs:
        c.files.sort()


def check_config(prog, cfgs):
    by_name = {c.name: c for c in cfgs}
    for c in cfgs:
        if c.schema not in prog.schemas:
            raise ConfigErr("source '%s' references unknown schema '%s'" % (c.name, c.schema))
    if prog.sources is not None:
        for name, _ in prog.sources:
            if name not in by_name:
                raise ConfigErr("unknown source '%s' (not declared in ingest config)" % name)
    return by_name


def raw_text_records(inp, nulls):
    nh = len(inp.header)
    for line, r in inp.recs:
        meta = (inp.path, line, line, {})
        if len(r) != nh:
            cls = MISSING_REQUIRED_FIELD if len(r) < nh else PARSE_TYPE_MISMATCH
            yield meta, None, (cls, "row has %d fields, expected %d" % (len(r), nh),
                               {"fields": len(r), "expected_fields": nh})
            continue
        yield meta, {h: (None if is_null_text(v, nulls) else v)
                     for h, v in zip(inp.header, r)}, None


def raw_parquet_records(inp, tz):
    table = inp.table
    cols = {}
    for fld in table.schema:
        k = arrow_kind(fld.type)
        if k is None:
            try:
                cols[fld.name] = table.column(fld.name).to_pylist()
            except Exception:
                cols[fld.name] = [(_BADCELL, "unsupported parquet type in column '%s'"
                                   % fld.name, "?")] * table.num_rows
        else:
            cols[fld.name] = parquet_column(table, fld.name, k, tz)
    names = list(table.column_names)
    for i in range(table.num_rows):
        meta = (inp.path, None, i + 1, {"row_index": i})
        row = {}
        err = None
        for c in names:
            v = cols[c][i]
            if isinstance(v, tuple) and len(v) == 3 and v[0] is _BADCELL:
                err = (PARQUET_TYPE_MISMATCH, v[1], {"column": c, "value": v[2],
                                                     "row_index": i})
                break
            row[c] = v
        yield meta, (None if err else row), err


def to_type(v, t, col, ts_parser, nulls, cls_mismatch, tz):
    """Convert a raw (string or typed) value to DSL type t; raise BadValue."""
    if v is None:
        return None
    if isinstance(v, str):
        return conv_text(v, t, col, ts_parser, nulls)
    ok = None
    if isinstance(v, bool):
        if t == BOOL:
            ok = v
    elif isinstance(v, int):
        if t == INT:
            ok = v
        elif t == FLOAT:
            ok = float(v)
    elif isinstance(v, float):
        if math.isnan(v):
            return None
        if t == FLOAT:
            ok = v
    elif isinstance(v, datetime):
        if t == TIMESTAMP:
            ok = v if v.tzinfo is not None else attach_tz(v, tz)
    if ok is None:
        raise BadValue(cls_mismatch, "value %r in column '%s' is not a valid %s" % (v, col, t),
                       {"column": col, "value": repr(v), "expected_type": t})
    return ok


def cast_value(v, t, col, ts_parser, nulls, tz):
    if v is None:
        return None
    if isinstance(v, str):
        return conv_text(v, t, col, ts_parser, nulls)
    if isinstance(v, datetime) and v.tzinfo is None:
        v = attach_tz(v, tz)
    if isinstance(v, datetime) and t != TIMESTAMP and t != STRING:
        raise BadValue(PARSE_TYPE_MISMATCH, "cannot cast timestamp in column '%s' to %s"
                       % (col, t), {"column": col, "value": fmt_ts(v), "expected_type": t})
    if isinstance(v, float) and t == INT and v != int(v):
        pass
    try:
        return do_cast(v, t)
    except RuntimeErr as e:
        raise BadValue(PARSE_TYPE_MISMATCH, "%s in column '%s'" % (e.msg, col),
                       {"column": col, "value": repr(v), "expected_type": t})


def compile_scope_ops(env, stmts, alias, prefix_fn):
    """Typecheck alias-scoped calcs/filters; return list of row ops."""
    ops = []
    for kind, payload, _ in stmts:
        if kind == "calc":
            name, expr, typ, stage = payload
            if stage != "pre":
                raise TypeErr("post_agg calc '%s' is not allowed inside 'with %s'" % (name, alias))
            if name in env:
                raise DSLError("calc '%s' collides with an existing field of '%s'"
                               % (name, alias))
            expr = rewrite_cols(expr, prefix_fn)
            t = typecheck(expr, env, "row")
            if not calc_type_ok(t, typ):
                raise TypeErr("calc '%s' declared %s but expression is %s" % (name, typ, t))
            env[name] = typ
            ops.append(("calc", (expr, name, typ)))
        else:
            expr = rewrite_cols(payload, prefix_fn)
            t = typecheck(expr, env, "row")
            if t != BOOL:
                raise TypeErr("filter expression must be boolean, got %s" % t)
            ops.append(("filter", expr))
    return ops


def rewrite_cols(node, fn):
    if isinstance(node, Col):
        return Col(fn(node.name))
    if isinstance(node, Unary):
        return Unary(node.op, rewrite_cols(node.operand, fn))
    if isinstance(node, Binary):
        return Binary(node.op, rewrite_cols(node.left, fn), rewrite_cols(node.right, fn))
    if isinstance(node, Call):
        return Call(node.name, [rewrite_cols(a, fn) for a in node.args])
    if isinstance(node, Cast):
        return Cast(rewrite_cols(node.expr, fn), node.typ)
    return node


def apply_row_ops(ops, meta, row, on_bad):
    where = (None, None)
    try:
        for kind, p in ops:
            if kind == "filter":
                where = ("filter", None)
                if evaluate(p, row) is not True:
                    return None
            else:
                expr, name, typ = p
                where = ("calc", name)
                row[name] = coerce_calc(evaluate(expr, row), typ)
    except RuntimeErr as e:
        on_bad(meta, RUNTIME_ERROR, e.msg, {"stage": "pre", "op": where[0], "field": where[1]})
        return None
    except (TypeErr, TypeError) as e:
        on_bad(meta, TYPE_ERROR, getattr(e, "msg", str(e)),
               {"stage": "pre", "op": where[0], "field": where[1]})
        return None
    return row


class SourcePlan:
    def __init__(self, prog, cfg, alias, stmts, args):
        self.cfg = cfg
        self.alias = alias
        fields = resolve_schema(prog, cfg.schema)
        self.phys = [(n, t) for n, t, e in fields if e is None]
        env = {}
        ops = []
        for n, t, e in fields:
            env[n] = t
            if e is not None:
                ops.append(("calc", (e, n, t)))

        def strip(name):
            if alias is not None and name.startswith(alias + "."):
                return name[len(alias) + 1:]
            return name
        ops.extend(compile_scope_ops(env, stmts, alias, strip))
        self.env = env
        self.ops = ops
        self.tz = cfg.tz or DEFAULT_TZ[0]
        self.nulls = cfg.nulls if cfg.nulls is not None else NULLS[0]
        self.format = cfg.format or args.format
        self.ts_parser = make_ts_parser(args.timestamp_format, self.tz)
        self.strict = args.strict

    def load(self, on_bad, apply_ops=True):
        out = []
        c = self.cfg
        for _, path in c.files:
            fmt = detect_format(path, self.format)
            inp = tracked_read(path, fmt, c.name)
            if fmt == "parquet":
                gen = raw_parquet_records(inp, self.tz)
                mismatch = PARQUET_TYPE_MISMATCH
            else:
                gen = raw_text_records(inp, self.nulls)
                mismatch = PARSE_TYPE_MISMATCH
            for meta, raw, err in gen:
                if err is not None:
                    on_bad(meta, *err)
                    continue
                row = self.map_row(meta, raw, mismatch, on_bad)
                if row is None:
                    continue
                observe_ts(meta[0], row)
                if apply_ops:
                    row = apply_row_ops(self.ops, meta, row, on_bad)
                    if row is None:
                        continue
                out.append((meta, row))
        return out

    def map_row(self, meta, raw, mismatch, on_bad):
        c = self.cfg
        try:
            for d in c.drop:
                raw.pop(d, None)
            for old, new in c.rename.items():
                if old in raw:
                    raw[new] = raw.pop(old)
            for col, t in c.cast.items():
                if col in raw:
                    raw[col] = cast_value(raw[col], t, col, self.ts_parser, self.nulls, self.tz)
            for col, dv in c.defaults.items():
                if raw.get(col) is None:
                    raw[col] = dv
            for col in c.required:
                v = raw.get(col)
                if v is None or (isinstance(v, str) and is_null_text(v, self.nulls)):
                    raise BadValue(MISSING_REQUIRED_FIELD,
                                   "required field '%s' is missing or null" % col,
                                   {"column": col, "source": c.name})
            row = {}
            for n, t in self.phys:
                if n not in raw:
                    if self.strict:
                        raise BadValue(MISSING_REQUIRED_FIELD,
                                       "field '%s' of schema '%s' is missing" % (n, c.schema),
                                       {"column": n, "source": c.name})
                    row[n] = None
                    continue
                row[n] = to_type(raw[n], t, n, self.ts_parser, self.nulls, mismatch, self.tz)
            return row
        except BadValue as e:
            on_bad(meta, e.cls, e.msg, e.ctx)
            return None


class RelInfo:
    def __init__(self, quals, env):
        self.quals = quals
        self.env = env


def plan_join(j, li, ri):
    lq, rq = li.quals, ri.quals

    def resolve(name):
        if "." in name:
            q, c = name.split(".", 1)
            if q in lq:
                side, env = 0, li.env
            elif q in rq:
                side, env = 1, ri.env
            else:
                raise TypeErr("unknown alias '%s' in join (column '%s')" % (q, name))
            if c not in env:
                raise TypeErr("unknown column '%s' in join" % name)
            return "%d.%s" % (side, c)
        inl, inr = name in li.env, name in ri.env
        if inl and inr:
            raise DSLError("ambiguous column '%s' in join; qualify it with an alias" % name)
        if inl:
            return "0." + name
        if inr:
            return "1." + name
        raise TypeErr("unknown column '%s' in join" % name)

    env = {}
    for k, t in li.env.items():
        env["0." + k] = t
    for k, t in ri.env.items():
        env["1." + k] = t
    on = rewrite_cols(j["on"], resolve)
    t = typecheck(on, env, "row")
    if t != BOOL:
        raise TypeErr("join 'on' predicate must be boolean, got %s" % t)
    if j["within"] is not None:
        if li.env.get("timestamp") != TIMESTAMP or ri.env.get("timestamp") != TIMESTAMP:
            raise DSLError("'within' requires a timestamp column on both sides of the join")
    proj = []
    out_env = {}
    for e, name in j["project"]:
        e2 = rewrite_cols(e, resolve)
        pt = typecheck(e2, env, "row")
        proj.append((e2, name))
        out_env[name] = pt
    if "timestamp" in out_env:
        if out_env["timestamp"] != TIMESTAMP:
            raise TypeErr("projected 'timestamp' must be of type timestamp, got %s"
                          % out_env["timestamp"])
    else:
        lt = li.env.get("timestamp") == TIMESTAMP
        rt = ri.env.get("timestamp") == TIMESTAMP
        if lt and rt:
            raise TypeErr("ambiguous timestamp: both join sides have 'timestamp'; "
                          "project it explicitly")
        if not lt and not rt:
            raise TypeErr("join result has no 'timestamp' column")
        proj.append((Col(("0." if lt else "1.") + "timestamp"), "timestamp"))
        out_env["timestamp"] = TIMESTAMP
    # Equi-join keys for hashing
    keys = []

    def conjuncts(n):
        if isinstance(n, Binary) and n.op == "&":
            return conjuncts(n.left) + conjuncts(n.right)
        return [n]
    for cj in conjuncts(on):
        if isinstance(cj, Binary) and cj.op == "==" and isinstance(cj.left, Col) \
                and isinstance(cj.right, Col):
            a, b = cj.left.name, cj.right.name
            if a[0] == "0" and b[0] == "1":
                keys.append((a, b))
            elif a[0] == "1" and b[0] == "0":
                keys.append((b, a))
    return {"on": on, "project": proj, "env": out_env, "keys": keys,
            "within": j["within"], "type": j["type"]}


def exec_join(plan, left, right, on_bad):
    lp = [(m, {"0." + k: v for k, v in r.items()}) for m, r in left]
    rp = [(m, {"1." + k: v for k, v in r.items()}) for m, r in right]
    keys = plan["keys"]
    within = plan["within"]
    on = plan["on"]
    index = None
    if keys:
        index = {}
        for ri, (_, r) in enumerate(rp):
            k = tuple(r.get(b) for _, b in keys)
            if any(v is None for v in k):
                continue
            index.setdefault(k, []).append(ri)
    jt = plan["type"]
    matched_r = set()
    combos = []
    all_r = range(len(rp))
    for lm, lr in lp:
        if index is not None:
            k = tuple(lr.get(a) for a, _ in keys)
            cands = [] if any(v is None for v in k) else index.get(k, [])
        else:
            cands = all_r
        hit = False
        for ri in cands:
            rr = rp[ri][1]
            if within is not None:
                lt, rt = lr.get("0.timestamp"), rr.get("1.timestamp")
                if lt is None or rt is None:
                    continue
                if abs((lt - rt).total_seconds()) > within:
                    continue
            comb = dict(lr)
            comb.update(rr)
            try:
                ok = evaluate(on, comb) is True
            except RuntimeErr:
                ok = False
            if ok:
                hit = True
                matched_r.add(ri)
                combos.append((lm, comb))
        if not hit and jt in ("left", "full"):
            combos.append((lm, dict(lr)))
    if jt in ("right", "full"):
        for ri, (rm, rr) in enumerate(rp):
            if ri not in matched_r:
                combos.append((rm, dict(rr)))
    out = []
    for meta, comb in combos:
        row = {}
        try:
            for e, name in plan["project"]:
                row[name] = evaluate(e, comb)
        except RuntimeErr as e:
            on_bad(meta, RUNTIME_ERROR, e.msg, {"stage": "join", "op": "project",
                                                 "field": name})
            continue
        out.append((meta, row))
    return out


def run_multi(prog, cfgs, args, on_bad):
    by_name = check_config(prog, cfgs)
    with_stmts = {}
    for alias, stmts, _ in prog.with_blocks:
        with_stmts.setdefault(alias, []).extend(stmts)
    plans = {}
    infos = {}
    for name, alias in prog.sources:
        plans[alias] = SourcePlan(prog, by_name[name], alias, with_stmts.get(alias, []), args)
        infos[alias] = RelInfo({alias}, plans[alias].env)
    jplans = []
    last = None
    for j in prog.joins:
        li = last if j["left"] == "_" else infos[j["left"]]
        ri = last if j["right"] == "_" else infos[j["right"]]
        p = plan_join(j, li, ri)
        jplans.append(p)
        quals = {"_"}
        if j["alias"]:
            quals.add(j["alias"])
        last = RelInfo(quals, p["env"])
        if j["alias"]:
            infos[j["alias"]] = last
    schema = dict(last.env)
    return schema, lambda: _exec_multi(prog, plans, jplans, on_bad)


def _exec_multi(prog, plans, jplans, on_bad):
    data = {}
    for alias, sp in plans.items():
        data[alias] = sp.load(on_bad)
    cur = None
    for j, p in zip(prog.joins, jplans):
        left = cur if j["left"] == "_" else data[j["left"]]
        right = cur if j["right"] == "_" else data[j["right"]]
        cur = exec_join(p, left, right, on_bad)
        if j["alias"]:
            data[j["alias"]] = cur
    return cur


# --------------------------------------------------------------------------
# Part 5: versioning, resumable state, metadata
# --------------------------------------------------------------------------
RUNTIME_VERSION = "1.5.0"
SUPPORTED_MAJOR = 1
SUPPORTED_MINOR = 5
VERSION_LINE_RE = re.compile(r"^mtl_version\s+(\d+)\.(\d+)\s*(#.*)?$")


def split_version_header(text):
    """Return ((major, minor), text_without_header). Line numbers are preserved."""
    lines = text.split("\n")
    for i, ln in enumerate(lines):
        st = ln.strip()
        if st == "" or st.startswith("#"):
            continue
        if not re.match(r"^mtl_version\b", st):
            raise VersionErr("missing 'mtl_version <MAJOR>.<MINOR>' header "
                             "(must be the first non-comment line)")
        m = VERSION_LINE_RE.match(st)
        if m is None:
            raise DSLError("invalid version header %r (expected 'mtl_version "
                           "<MAJOR>.<MINOR>')" % st)
        ver = (int(m.group(1)), int(m.group(2)))
        if ver[0] != SUPPORTED_MAJOR:
            raise VersionErr("unsupported mtl_version %d.%d (this runtime supports %d.x)"
                             % (ver[0], ver[1], SUPPORTED_MAJOR))
        lines[i] = ""
        return ver, "\n".join(lines)
    raise VersionErr("missing 'mtl_version <MAJOR>.<MINOR>' header")


def _expr_features(node, need):
    for n in walk(node):
        if isinstance(n, Call):
            if n.name in ("lag", "lead", "param"):
                need(2, "%s()" % n.name)
            elif n.name == "coalesce":
                need(3, "coalesce()")


def check_feature_gates(prog, ver, uses_ingest_config):
    minor = ver[1]
    required = []

    def need(m, what):
        if minor < m:
            required.append((m, what))

    if prog.schemas or prog.pipeline_name is not None:
        need(2, "schema/pipeline blocks")
    if prog.params:
        need(2, "params")
    for _, fields in prog.schemas.values():
        for _, _, e, _ in fields:
            if e is not None:
                need(2, "calculated schema fields")
                _expr_features(e, need)
    if prog.sources is not None:
        need(4, "sources")
    if prog.with_blocks:
        need(4, "'with' blocks")
    if prog.joins:
        need(4, "join")
        for j in prog.joins:
            _expr_features(j["on"], need)
            for e, _ in j["project"]:
                _expr_features(e, need)
    for alias, stmts, _ in prog.with_blocks:
        for st in stmts:
            _stmt_features(st, need)
    for st in prog.stmts:
        _stmt_features(st, need)
    if uses_ingest_config:
        need(4, "ingest config")
    if required:
        m, what = max(required, key=lambda x: x[0])
        raise DSLError("%s requires mtl_version >= %d.%d (declared %d.%d)"
                       % (what, ver[0], m, ver[0], ver[1]))


def _stmt_features(st, need):
    kind, payload, _ = st
    if kind == "calc":
        need(2, "calc")
        _expr_features(payload[1], need)
    elif kind == "filter":
        _expr_features(payload, need)
    elif kind == "apply":
        _expr_features(payload[0], need)
    elif kind == "aggregate":
        for fn, col, _ in payload:
            if fn == "count" and col is not None:
                need(3, "count(column)")


def iso_z(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + \
        "%03dZ" % (dt.microsecond // 1000)


def sha256_hex(data):
    import hashlib
    return hashlib.sha256(data).hexdigest()


_M64 = (1 << 64) - 1
_P1, _P2, _P3, _P4, _P5 = (11400714785074694791, 14029467366897019727,
                           1609587929392839161, 9650029242287828579, 2870177450012600261)


def _rotl(x, r):
    return ((x << r) | (x >> (64 - r))) & _M64


class _PyXXH64:
    """Pure-python streaming xxHash64 (fallback when the xxhash package is absent)."""

    def __init__(self):
        self.v = [(_P1 + _P2) & _M64, _P2, 0, (-_P1) & _M64]
        self.buf = b""
        self.total = 0

    @staticmethod
    def _round(acc, lane):
        acc = (acc + lane * _P2) & _M64
        return (_rotl(acc, 31) * _P1) & _M64

    def update(self, data):
        import struct
        self.total += len(data)
        data = self.buf + data
        n = len(data) - len(data) % 32
        v = self.v
        for i in range(0, n, 32):
            a, b, c, d = struct.unpack_from("<4Q", data, i)
            v[0] = self._round(v[0], a)
            v[1] = self._round(v[1], b)
            v[2] = self._round(v[2], c)
            v[3] = self._round(v[3], d)
        self.buf = data[n:]

    def hexdigest(self):
        import struct
        v = self.v
        if self.total >= 32:
            h = (_rotl(v[0], 1) + _rotl(v[1], 7) + _rotl(v[2], 12) + _rotl(v[3], 18)) & _M64
            for x in v:
                h ^= self._round(0, x)
                h = (h * _P1 + _P4) & _M64
        else:
            h = _P5
        h = (h + self.total) & _M64
        b = self.buf
        i = 0
        while i + 8 <= len(b):
            k = self._round(0, struct.unpack_from("<Q", b, i)[0])
            h ^= k
            h = (_rotl(h, 27) * _P1 + _P4) & _M64
            i += 8
        if i + 4 <= len(b):
            h ^= (struct.unpack_from("<I", b, i)[0] * _P1) & _M64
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
        return "%016x" % h


def _xxh64():
    try:
        import xxhash
        return xxhash.xxh64()
    except ImportError:
        return _PyXXH64()


def fingerprint_file(path, scheme):
    try:
        st = os.stat(path)
    except OSError as e:
        raise IOErr("cannot stat input '%s': %s" % (path, e))
    if scheme == "mtime_size":
        return {"scheme": "mtime_size", "mtime_epoch_ms": st.st_mtime_ns // 1000000,
                "size_bytes": st.st_size}
    h = _xxh64()
    try:
        with open(path, "rb") as fh:
            magic = fh.read(2)
        opener = gzip.open if magic == b"\x1f\x8b" else open
        with opener(path, "rb") as fh:
            while True:
                chunk = fh.read(1 << 20)
                if not chunk:
                    break
                h.update(chunk)
    except (OSError, EOFError, zlib.error) as e:
        raise IOErr("cannot read input '%s': %s" % (path, e))
    return {"scheme": "xxhash64", "hash": h.hexdigest(), "size_bytes": st.st_size}


def canon_path(p):
    return os.path.realpath(os.path.abspath(p))


class FileTracker:
    """Tracks every input file read during a run; serves cached reads on resume."""

    def __init__(self, scheme, cache_dir=None, prev_files=None):
        self.scheme = scheme
        self.cache_dir = cache_dir
        self.prev = {}
        for f in prev_files or []:
            if f.get("status") == "done":
                self.prev[f.get("path")] = f
        self.files = {}      # canonical path -> info dict
        self.used_cache = set()

    def _cache_name(self, cpath, fp, fmt):
        key = json.dumps([cpath, fp, fmt], sort_keys=True)
        return os.path.join(self.cache_dir, sha256_hex(key.encode("utf-8")) + ".pkl")

    def read(self, path, fmt, source):
        import pickle
        cpath = canon_path(path)
        fp = fingerprint_file(path, self.scheme)
        inp = None
        cname = None
        if self.cache_dir is not None:
            cname = self._cache_name(cpath, fp, fmt)
            old = self.prev.get(cpath)
            if old is not None and old.get("fingerprint") == fp and os.path.isfile(cname):
                try:
                    with open(cname, "rb") as fh:
                        inp = pickle.load(fh)
                    inp.path = path
                except Exception:
                    inp = None
        if inp is None:
            if fmt == "parquet":
                inp = read_parquet(path)
            else:
                inp = read_text(path, "\t" if fmt == "tsv" else ",")
            if cname is not None:
                try:
                    tmp = cname + ".tmp%d" % os.getpid()
                    with open(tmp, "wb") as fh:
                        pickle.dump(inp, fh, protocol=pickle.HIGHEST_PROTOCOL)
                    os.replace(tmp, cname)
                except Exception:
                    pass
        if cname is not None:
            self.used_cache.add(os.path.basename(cname))
        rows = inp.table.num_rows if isinstance(inp, ParquetInput) else len(inp.recs)
        self.files[cpath] = {"source": source, "path": cpath, "fingerprint": fp,
                             "format": fmt, "rows_read": rows, "max_ts": None}
        return inp

    def observe_ts(self, path, ts):
        if not isinstance(ts, datetime):
            return
        info = self.files.get(canon_path(path))
        if info is not None and (info["max_ts"] is None or ts > info["max_ts"]):
            info["max_ts"] = ts

    def cleanup_cache(self):
        if self.cache_dir is None:
            return
        try:
            for fn in os.listdir(self.cache_dir):
                if fn.endswith(".pkl") and fn not in self.used_cache:
                    os.remove(os.path.join(self.cache_dir, fn))
        except OSError:
            pass


TRACKER = [None]


def tracked_read(path, fmt, source):
    tr = TRACKER[0]
    if tr is None:
        if fmt == "parquet":
            return read_parquet(path)
        return read_text(path, "\t" if fmt == "tsv" else ",")
    return tr.read(path, fmt, source)


def observe_ts(path, row):
    tr = TRACKER[0]
    if tr is not None and row is not None:
        tr.observe_ts(path, row.get("timestamp"))


STATE_KEYS = ("pipeline", "dsl_version", "dsl_sha256", "ingest_config_sha256",
              "created_at", "last_run")


def prepare_state_dir(d):
    if os.path.exists(d) and not os.path.isdir(d):
        raise VersionErr("state dir '%s' exists and is not a directory" % d)
    try:
        os.makedirs(d, exist_ok=True)
    except OSError as e:
        raise VersionErr("cannot create state dir '%s': %s" % (d, e))


def state_file_name(state_dir, pipeline):
    return os.path.join(state_dir, "%s.state.json" % pipeline)


def load_state(path, pipeline):
    if not os.path.isfile(path):
        raise VersionErr("cannot resume: state file '%s' not found" % path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError, UnicodeDecodeError) as e:
        raise VersionErr("cannot resume: state file '%s' is malformed: %s" % (path, e))
    if not isinstance(st, dict) or any(k not in st for k in STATE_KEYS):
        raise VersionErr("cannot resume: state file '%s' is malformed (missing fields)" % path)
    lr = st["last_run"]
    if not isinstance(lr, dict) or not isinstance(lr.get("files"), list) or \
            any(not isinstance(f, dict) or not isinstance(f.get("path"), str)
                for f in lr["files"]):
        raise VersionErr("cannot resume: state file '%s' is malformed (last_run)" % path)
    if st["pipeline"] != pipeline:
        raise VersionErr("cannot resume: state belongs to pipeline '%s', not '%s'"
                         % (st["pipeline"], pipeline))
    return st


def atomic_write(path, text):
    d = os.path.dirname(os.path.abspath(path))
    tmp = os.path.join(d, ".%s.tmp%d" % (os.path.basename(path), os.getpid()))
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise IOErr("cannot write '%s': %s" % (path, e))


BAD_CLASSES = (PARSE_TYPE_MISMATCH, TIMESTAMP_PARSE_ERROR, RUNTIME_ERROR, TYPE_ERROR,
               MISSING_REQUIRED_FIELD, PARQUET_TYPE_MISMATCH)


def file_bad_counts(bad):
    per = {}
    for f, sidx, _, obj in bad.records:
        if f is None:
            continue
        per.setdefault(canon_path(f), set()).add(sidx)
    return {k: len(v) for k, v in per.items()}


def watermarks(tracker):
    out = {}
    for info in tracker.files.values():
        w = out.setdefault(info["source"], None)
        ts = info["max_ts"]
        if ts is not None and (w is None or ts > w):
            out[info["source"]] = ts
    return {k: {"max_timestamp_utc": (fmt_ts(v) if v is not None else None)}
            for k, v in sorted(out.items())}


def _on_keys(expr):
    def conj(n):
        if isinstance(n, Binary) and n.op == "&":
            return conj(n.left) + conj(n.right)
        return [n]
    keys = []
    for c in conj(expr):
        if isinstance(c, Binary) and c.op == "==" and isinstance(c.left, Col) \
                and isinstance(c.right, Col):
            keys.append("%s==%s" % (c.left.name, c.right.name))
    return keys


def build_metadata(ctx, prog, result, bad, tracker):
    stmts = prog.stmts
    group_cols, window_secs, aggs = [], None, []
    for kind, payload, _ in stmts:
        if kind == "group_by":
            group_cols = list(payload)
        elif kind == "window":
            window_secs = payload
        elif kind == "aggregate":
            aggs = payload
    post = sorted(p[0] for k, p, _ in stmts if k == "calc" and p[3] == "post_agg")
    badc = file_bad_counts(bad)
    sources = {}
    for cpath in sorted(tracker.files):
        info = tracker.files[cpath]
        nb = min(badc.get(cpath, 0), info["rows_read"])
        sources.setdefault(info["source"], []).append({
            "path": cpath, "fingerprint": info["fingerprint"], "format": info["format"],
            "rows_read": info["rows_read"], "rows_valid": info["rows_read"] - nb,
            "rows_bad": nb})
    counts = {c: 0 for c in BAD_CLASSES}
    for _, _, _, obj in bad.records:
        counts[obj["error"]] = counts.get(obj["error"], 0) + 1
    params = {k: json_value(v[1]) for k, v in sorted(prog.param_values.items())}
    joins = []
    for j in prog.joins:
        joins.append({"left": j["left"], "right": j["right"], "type": j["type"],
                      "temporal_within": j.get("within_lit"), "on_keys": _on_keys(j["on"])})
    window = None
    if window_secs is not None:
        window = {"duration": prog.window_lit, "aligned_to_epoch": True}
    is_obj = isinstance(result, dict)
    return {
        "run": {"run_id": ctx["run_id"], "started_at": iso_z(ctx["started"]),
                "completed_at": iso_z(ctx["completed"]),
                "duration_ms": int((ctx["completed"] - ctx["started"]).total_seconds() * 1000),
                "resume": ctx["resume"]},
        "versions": {"mtl_runtime": RUNTIME_VERSION, "dsl_version": ctx["dsl_version"],
                     "dsl_sha256": ctx["dsl_sha256"],
                     "ingest_config_sha256": ctx["cfg_sha256"]},
        "inputs": {
            "sources": [{"name": n, "files": fs} for n, fs in sorted(sources.items())],
            "params": params,
            "tz": ctx["tz"],
            "timestamp_format": ctx["timestamp_format"],
            "null_markers": sorted(NULLS[0]),
        },
        "pipeline": {
            "name": ctx["pipeline"],
            "schema": prog.schema_name,
            "group_by": group_cols,
            "window": window,
            "aggregates": sorted(a[2] for a in aggs),
            "post_agg_calcs": post,
            "joins": joins,
        },
        "udfs": [],
        "quality": {"strict": bool(ctx["strict"]), "bad_record_counts": counts},
        "output": {
            "shape": "object" if is_obj else "array",
            "row_count": 1 if is_obj else len(result),
            "ordering": {"primary": "window_start" if window_secs is not None else None,
                         "secondary": group_cols},
            "key_ordering": {"window_keys_first": True, "aggregate_aliases_lex": True,
                             "post_agg_calcs_lex": True},
        },
    }


def build_state(ctx, prev, tracker):
    files = []
    for cpath in sorted(tracker.files):
        info = tracker.files[cpath]
        files.append({"source": info["source"], "path": cpath,
                      "fingerprint": info["fingerprint"], "status": "done"})
    return {
        "pipeline": ctx["pipeline"],
        "dsl_version": ctx["dsl_version"],
        "dsl_sha256": ctx["dsl_sha256"],
        "ingest_config_sha256": ctx["cfg_sha256"],
        "created_at": (prev or {}).get("created_at") or iso_z(ctx["started"]),
        "last_run": {
            "run_id": ctx["run_id"],
            "completed_at": iso_z(ctx["completed"]),
            "files": files,
            "watermarks": watermarks(tracker),
        },
    }


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise IOErr("invalid arguments: %s" % message)


def resolve_tz(name):
    if name in ("UTC", "Z", "utc", "Etc/UTC"):
        return timezone.utc
    if ZoneInfo is None:
        raise IOErr("timezone support unavailable")
    try:
        return ZoneInfo(name)
    except Exception:
        raise IOErr("unknown timezone '%s'" % name)


def main(argv=None):
    ap = ArgParser(prog="mtl.py", add_help=True)
    ap.add_argument("--input", dest="inputs", action="append", default=[])
    ap.add_argument("--csv", dest="inputs", action="append")
    ap.add_argument("--dsl", required=True)
    ap.add_argument("--recursive", action="store_true", default=False)
    ap.add_argument("--format", dest="format", default="auto",
                    choices=["auto", "csv", "tsv", "parquet"])
    ap.add_argument("--nulls", default=None)
    ap.add_argument("--bad-records-out", dest="bad_records_out", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--tz", default="UTC")
    ap.add_argument("--timestamp-format", dest="timestamp_format", default=None)
    ap.add_argument("--strict", action="store_true", default=False)
    ap.add_argument("--param", action="append", nargs="+", default=[])
    ap.add_argument("--ingest-config", dest="ingest_config", default=None)
    ap.add_argument("--meta-out", dest="meta_out", default=None)
    ap.add_argument("--state-dir", dest="state_dir", default=None)
    ap.add_argument("--resume", action="store_true", default=False)
    ap.add_argument("--fingerprint", default="mtime_size", choices=["mtime_size", "xxhash64"])
    ap.add_argument("--checkpoint-granularity", dest="checkpoint_granularity", default="file",
                    choices=["file", "rowgroup", "line"])
    ap.add_argument("--udf", dest="udfs", action="append", default=[])
    started = datetime.now(timezone.utc)
    args = ap.parse_args(argv)
    if args.resume and not args.state_dir:
        raise VersionErr("--resume requires --state-dir")
    for u in args.udfs:
        if not os.path.isfile(u):
            raise ConfigErr("UDF file '%s' not found" % u)
    if args.nulls is not None:
        NULLS[0] = frozenset(m.strip() for m in args.nulls.split(",") if m.strip() != "")
    cli_params = {}
    for group in args.param:
        for kv in group:
            if "=" not in kv:
                raise IOErr("invalid --param %r (expected key=value)" % kv)
            k, v = kv.split("=", 1)
            k = k.strip()
            if not IDENT_RE.fullmatch(k):
                raise IOErr("invalid --param name %r" % k)
            cli_params[k] = v

    # Read DSL
    if args.dsl == "-":
        try:
            dsl_bytes = sys.stdin.buffer.read()
            dsl_text = dsl_bytes.decode("utf-8-sig")
        except (OSError, UnicodeDecodeError) as e:
            raise IOErr("cannot read DSL from stdin: %s" % e)
    else:
        try:
            with open(args.dsl, "rb") as f:
                dsl_bytes = f.read()
            dsl_text = dsl_bytes.decode("utf-8-sig")
        except (OSError, UnicodeDecodeError) as e:
            raise IOErr("cannot read DSL '%s': %s" % (args.dsl, e))

    dsl_text = dsl_text.replace("\r\n", "\n")
    ver, dsl_body = split_version_header(dsl_text)
    prog = parse_dsl(dsl_body)
    check_feature_gates(prog, ver, bool(args.ingest_config))
    warnings = []
    if ver[1] < SUPPORTED_MINOR:
        warnings.append("WARNING:version:DSL declares mtl_version %d.%d; using %d.%d semantics "
                        "(runtime supports %d.%d)" % (ver + ver + (SUPPORTED_MAJOR,
                                                                    SUPPORTED_MINOR)))
    tz = resolve_tz(args.tz)
    DEFAULT_TZ[0] = tz
    cfgs = None
    if not args.inputs and not args.ingest_config:
        if prog.sources is not None:
            raise ConfigErr("pipeline declares sources but no --ingest-config was given")
        raise IOErr("invalid arguments: --input or --ingest-config is required")
    cfg_sha = None
    if args.ingest_config:
        cfgs = load_ingest_config(args.ingest_config)
        try:
            with open(args.ingest_config, "rb") as f:
                cfg_sha = sha256_hex(f.read())
        except OSError as e:
            raise IOErr("cannot read ingest config '%s': %s" % (args.ingest_config, e))
    elif prog.sources is not None:
        raise ConfigErr("pipeline declares sources but no --ingest-config was given")
    prepare(prog, cli_params, tz)
    pipeline = prog.pipeline_name or "default"
    ctx = {"run_id": str(__import__("uuid").uuid4()), "started": started,
           "resume": bool(args.resume), "dsl_version": "%d.%d" % ver,
           "dsl_sha256": sha256_hex(dsl_bytes), "cfg_sha256": cfg_sha, "pipeline": pipeline,
           "tz": args.tz, "timestamp_format": args.timestamp_format, "strict": args.strict}
    prev_state = None
    state_path = None
    cache_dir = None
    if args.state_dir:
        prepare_state_dir(args.state_dir)
        state_path = state_file_name(args.state_dir, pipeline)
        if args.resume:
            prev_state = load_state(state_path, pipeline)
            if prev_state["dsl_sha256"] != ctx["dsl_sha256"]:
                raise VersionErr("cannot resume: breaking change (DSL content changed since "
                                 "last run)")
            if prev_state["ingest_config_sha256"] != cfg_sha:
                raise VersionErr("cannot resume: breaking change (ingest config changed "
                                 "since last run)")
        cache_dir = os.path.join(args.state_dir, "%s.cache" % pipeline)
        try:
            os.makedirs(cache_dir, exist_ok=True)
        except OSError as e:
            raise VersionErr("cannot create state cache '%s': %s" % (cache_dir, e))
    tracker = FileTracker(args.fingerprint, cache_dir,
                          prev_state["last_run"]["files"] if prev_state else None)
    TRACKER[0] = tracker
    bad = BadLog(args.bad_records_out, args.strict)
    if cfgs is not None and (prog.sources is not None or not args.inputs):
        check_config(prog, cfgs)
        if prog.sources is None:
            chosen = [c for c in cfgs if c.schema == prog.schema_name] \
                if prog.schema_name else []
            if not chosen and len(cfgs) == 1:
                chosen = cfgs
            if not chosen:
                raise ConfigErr("cannot determine which ingest source feeds pipeline "
                                "(declare a 'sources { ... }' block)")
            splans = [SourcePlan(prog, c, None, [], args) for c in chosen]
            envs = {tuple(sorted(sp.env.items())) for sp in splans}
            if len(envs) != 1:
                raise ConfigErr("ingest sources feeding the pipeline have different schemas")
            schema = dict(splans[0].env)

            def loader():
                out = []
                for sp in splans:
                    out.extend(sp.load(bad.add))
                return out
        else:
            schema, loader = run_multi(prog, cfgs, args, bad.add)
        prog.schema_fields = None
        assign_files(cfgs, os.path.dirname(args.ingest_config), args.recursive, args.format)
        try:
            rows = loader()
        except MTLError:
            bad.write()
            raise
        records = ((m, r, None) for m, r in rows)
    else:
        paths = discover_inputs(args.inputs, args.recursive, args.format)
        inputs = load_inputs(paths, args.format)
        schema = build_schema(prog, inputs)
        ts_parser = make_ts_parser(args.timestamp_format, tz)
        records = observed(gen_records(inputs, schema, ts_parser, tz, args.strict))
    try:
        result = run(prog, schema, records, bad.add)
    except MTLError:
        bad.write()
        raise
    bad.write()

    try:
        text = json.dumps(result, ensure_ascii=False, allow_nan=False)
    except ValueError:
        raise RuntimeErr("non-finite numeric result")
    if args.out and args.out not in ("-", "stdout"):
        try:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(text + "\n")
        except OSError as e:
            raise IOErr("cannot write output '%s': %s" % (args.out, e))
    else:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
    ctx["completed"] = datetime.now(timezone.utc)
    if args.meta_out:
        meta = build_metadata(ctx, prog, result, bad, tracker)
        atomic_write(args.meta_out, json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    if state_path:
        st = build_state(ctx, prev_state, tracker)
        try:
            atomic_write(state_path, json.dumps(st, ensure_ascii=False, indent=2) + "\n")
        except IOErr as e:
            raise VersionErr(e.msg)
        tracker.cleanup_cache()
    for w in warnings:
        sys.stderr.write(w + "\n")
    return 0


def observed(gen):
    for meta, row, err in gen:
        if err is None:
            observe_ts(meta[0], row)
        yield meta, row, err


def entry():
    try:
        code = main()
    except MTLError as e:
        msg = " ".join(str(e.msg).splitlines())
        sys.stderr.write("ERROR:%s:%s\n" % (e.kind, msg))
        code = e.code
    except RecursionError:
        sys.stderr.write("ERROR:bad_dsl:expression nesting too deep\n")
        code = 1
    sys.exit(code)


if __name__ == "__main__":
    entry()
