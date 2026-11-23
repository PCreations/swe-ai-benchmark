#!/usr/bin/env python3
"""LogQL Part 1: parse a tiny SQL-like query and run it over an NDJSON log file."""
import json
import math
import re
import sys


class LogQLError(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def fail(code, message, **details):
    raise LogQLError(code, message, **details)


# ---------------------------------------------------------------- lexer

KEYWORDS = {"SELECT", "FROM", "WHERE", "AND", "OR", "TRUE", "FALSE", "NULL"}
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
NUMBER_RE = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?")
OPS = ["<=", ">=", "!=", "=", "<", ">"]


class Token:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind  # KW, IDENT, NUMBER, STRING, OP, PUNCT, EOF
        self.value = value
        self.pos = pos

    def __repr__(self):
        return "Token(%s,%r,%d)" % (self.kind, self.value, self.pos)


def tokenize(src):
    tokens = []
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        if c.isspace():
            i += 1
            continue
        if c in "(),.*":
            tokens.append(Token("PUNCT", c, i))
            i += 1
            continue
        matched_op = None
        for op in OPS:
            if src.startswith(op, i):
                matched_op = op
                break
        if matched_op:
            tokens.append(Token("OP", matched_op, i))
            i += len(matched_op)
            continue
        if c == '"':
            start = i
            i += 1
            buf = []
            while True:
                if i >= n:
                    fail("PARSE_ERROR", "unterminated string literal", position=start)
                ch = src[i]
                if ch == "\\":
                    if i + 1 >= n:
                        fail("PARSE_ERROR", "unterminated string literal", position=start)
                    nxt = src[i + 1]
                    if nxt in ('"', "\\"):
                        buf.append(nxt)
                        i += 2
                        continue
                    fail("PARSE_ERROR", "invalid escape sequence '\\%s'" % nxt, position=i)
                if ch == '"':
                    i += 1
                    break
                buf.append(ch)
                i += 1
            tokens.append(Token("STRING", "".join(buf), start))
            continue
        if c == "-" or c.isdigit():
            m = NUMBER_RE.match(src, i)
            if not m:
                fail("PARSE_ERROR", "invalid number literal", position=i)
            end = m.end()
            # Reject things like 01, 1., 1e5, 1abc
            if end < n and (src[end].isalnum() or src[end] in "_."):
                fail("PARSE_ERROR", "invalid number literal", position=i)
            text = m.group(0)
            value = float(text) if m.group(2) else int(text)
            tokens.append(Token("NUMBER", value, i))
            i = end
            continue
        m = IDENT_RE.match(src, i)
        if m:
            word = m.group(0)
            if word.upper() in KEYWORDS:  # GROUP/BY/AS handled contextually
                tokens.append(Token("KW", word.upper(), i))
            else:
                tokens.append(Token("IDENT", word, i))
            i = m.end()
            continue
        fail("PARSE_ERROR", "unexpected character %r" % c, position=i)
    tokens.append(Token("EOF", None, n))
    return tokens


# ---------------------------------------------------------------- parser
# AST:
#   ("pred", path_tuple, op, literal_value)
#   ("and", left, right)
#   ("or", left, right)


class Parser:
    def __init__(self, src):
        self.tokens = tokenize(src)
        self.i = 0

    def peek(self):
        return self.tokens[self.i]

    def advance(self):
        t = self.tokens[self.i]
        if t.kind != "EOF":
            self.i += 1
        return t

    def describe(self, t):
        if t.kind == "EOF":
            return "end of query"
        return repr(t.value)

    def error(self, expected):
        t = self.peek()
        fail("PARSE_ERROR", "expected %s but found %s" % (expected, self.describe(t)),
             position=t.pos)

    def expect_kw(self, kw):
        t = self.peek()
        if t.kind == "KW" and t.value == kw:
            return self.advance()
        self.error(kw)

    def is_kw(self, kw):
        t = self.peek()
        return t.kind == "KW" and t.value == kw

    def is_punct(self, p):
        t = self.peek()
        return t.kind == "PUNCT" and t.value == p

    def is_word(self, word, offset=0):
        t = self.tokens[min(self.i + offset, len(self.tokens) - 1)]
        return t.kind == "IDENT" and t.value.upper() == word

    def parse_query(self):
        self.expect_kw("SELECT")
        select = self.parse_select_list()
        self.expect_kw("FROM")
        t = self.peek()
        if t.kind != "IDENT":
            self.error("table name 'logs'")
        if t.value != "logs":
            fail("UNKNOWN_TABLE", "unknown table %r; only 'logs' is supported" % t.value,
                 position=t.pos)
        self.advance()
        where = None
        if self.is_kw("WHERE"):
            self.advance()
            where = self.parse_or()
        group_by = None
        if self.is_word("GROUP"):
            self.advance()
            if not self.is_word("BY"):
                self.error("BY")
            self.advance()
            group_by = []
            while True:
                start = self.peek().pos
                path = self.parse_field_ref()
                if path in group_by:
                    fail("E_SEMANTIC", "duplicate field in GROUP BY: %s" % ".".join(path),
                         position=start)
                group_by.append(path)
                if self.is_punct(","):
                    self.advance()
                    continue
                break
        if self.peek().kind != "EOF":
            self.error("end of query")
        return analyze(select, where, group_by)

    def parse_select_list(self):
        if self.is_punct("*"):
            self.advance()
            return None
        items = []
        seen = set()
        while True:
            start = self.peek().pos
            item = self.parse_select_item()
            name = item[0]
            if name in seen:
                fail("E_SEMANTIC", "duplicate output key in select list: %s" % name,
                     position=start)
            seen.add(name)
            items.append(item)
            if self.is_punct(","):
                self.advance()
                continue
            break
        return items

    def parse_select_item(self):
        # Returns (output_name, kind, func, path); kind is "field" or "agg".
        t = self.peek()
        nxt = self.tokens[self.i + 1] if self.i + 1 < len(self.tokens) else None
        if t.kind == "IDENT" and nxt is not None and nxt.kind == "PUNCT" and nxt.value == "(":
            func = t.value.upper()
            if func == "AVERAGE":
                func = "AVG"
            if func not in AGG_FUNCS:
                fail("PARSE_ERROR", "unknown function %r" % t.value, position=t.pos)
            self.advance()
            self.advance()  # '('
            if self.is_punct("*"):
                if func != "COUNT":
                    self.error("field reference")
                self.advance()
                path = None
                arg = "*"
            else:
                path = self.parse_field_ref()
                arg = ".".join(path)
            if not self.is_punct(")"):
                self.error("')'")
            self.advance()
            name = "%s(%s)" % (func, arg)
            name = self.parse_alias(name)
            return (name, "agg", func, path)
        path = self.parse_field_ref()
        name = self.parse_alias(".".join(path))
        return (name, "field", None, path)

    def parse_alias(self, default):
        if self.is_word("AS"):
            self.advance()
            t = self.peek()
            if t.kind != "IDENT":
                self.error("alias identifier")
            self.advance()
            return t.value
        return default

    def parse_field_ref(self):
        t = self.peek()
        if t.kind != "IDENT":
            self.error("field reference")
        parts = [self.advance().value]
        while self.is_punct("."):
            self.advance()
            t = self.peek()
            if t.kind != "IDENT":
                self.error("identifier after '.'")
            parts.append(self.advance().value)
        return tuple(parts)

    def parse_or(self):
        left = self.parse_and()
        while self.is_kw("OR"):
            self.advance()
            right = self.parse_and()
            left = ("or", left, right)
        return left

    def parse_and(self):
        left = self.parse_primary()
        while self.is_kw("AND"):
            self.advance()
            right = self.parse_primary()
            left = ("and", left, right)
        return left

    def parse_primary(self):
        if self.is_punct("("):
            self.advance()
            expr = self.parse_or()
            if not self.is_punct(")"):
                self.error("')'")
            self.advance()
            return expr
        return self.parse_predicate()

    def parse_predicate(self):
        path = self.parse_field_ref()
        t = self.peek()
        if t.kind != "OP":
            self.error("comparison operator")
        op = self.advance().value
        lit = self.parse_literal()
        return ("pred", path, op, lit)

    def parse_literal(self):
        t = self.peek()
        if t.kind in ("NUMBER", "STRING"):
            self.advance()
            return t.value
        if t.kind == "KW" and t.value in ("TRUE", "FALSE", "NULL"):
            self.advance()
            return {"TRUE": True, "FALSE": False, "NULL": None}[t.value]
        self.error("literal")


AGG_FUNCS = {"COUNT", "SUM", "AVG", "MIN", "MAX", "UNIQUE"}


def analyze(select, where, group_by):
    """Validate selection rules and return a query plan dict."""
    has_agg = select is not None and any(it[1] == "agg" for it in select)
    if not has_agg:
        # Part 1 behaviour: no grouping.
        return {"mode": "plain", "select": select, "where": where}
    for name, kind, _func, path in select:
        if kind == "field":
            if group_by is None:
                fail("E_SEMANTIC", "non-aggregate field %s requires GROUP BY"
                     % ".".join(path))
            if path not in group_by:
                fail("E_SEMANTIC", "field %s must appear in GROUP BY" % ".".join(path))
    return {"mode": "agg", "select": select, "where": where, "group_by": group_by or []}


def parse_query(src):
    return Parser(src).parse_query()


# ---------------------------------------------------------------- evaluation

_MISSING = object()


def resolve(record, path):
    cur = record
    for part in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part, _MISSING)
        if cur is _MISSING:
            return None
    return cur


def kind_of(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    return "composite"


def compare(value, op, lit):
    vk = kind_of(value)
    lk = kind_of(lit)
    if lk == "null":
        if op == "=":
            return vk == "null"
        if op == "!=":
            return vk in ("bool", "number", "string")
        return False
    if vk != lk:
        return False
    if vk == "bool":
        if op == "=":
            return value == lit
        if op == "!=":
            return value != lit
        return False
    # number or string
    if op == "=":
        return value == lit
    if op == "!=":
        return value != lit
    if op == "<":
        return value < lit
    if op == "<=":
        return value <= lit
    if op == ">":
        return value > lit
    if op == ">=":
        return value >= lit
    return False


def evaluate(expr, record):
    kind = expr[0]
    if kind == "pred":
        _, path, op, lit = expr
        return compare(resolve(record, path), op, lit)
    if kind == "and":
        return evaluate(expr[1], record) and evaluate(expr[2], record)
    if kind == "or":
        return evaluate(expr[1], record) or evaluate(expr[2], record)
    raise AssertionError("bad expr")


# ---------------------------------------------------------------- aggregation


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def group_value(v):
    """Coerce a value for grouping: arrays/objects become null."""
    if isinstance(v, (list, dict)):
        return None
    return v


def group_key_part(v):
    if v is None:
        return ("n",)
    if isinstance(v, bool):
        return ("b", v)
    if is_number(v):
        return ("d", v)
    return ("s", v)


def deep_key(v):
    """Hashable key implementing deep JSON value equality."""
    if v is None:
        return ("n",)
    if isinstance(v, bool):
        return ("b", v)
    if is_number(v):
        return ("d", v)
    if isinstance(v, str):
        return ("s", v)
    if isinstance(v, list):
        return ("a", tuple(deep_key(x) for x in v))
    if isinstance(v, dict):
        return ("o", frozenset((k, deep_key(x)) for k, x in v.items()))
    return ("?", repr(v))


class Agg:
    __slots__ = ("func", "count", "total", "num_min", "num_max", "str_min", "str_max",
                 "seen", "values")

    def __init__(self, func):
        self.func = func
        self.count = 0
        self.total = 0
        self.num_min = self.num_max = None
        self.str_min = self.str_max = None
        self.seen = set() if func == "UNIQUE" else None
        self.values = [] if func == "UNIQUE" else None

    def add_row(self, value, present):
        f = self.func
        if f == "COUNT":
            if present:
                self.count += 1
        elif f in ("SUM", "AVG"):
            if is_number(value):
                self.total += value
                self.count += 1
        elif f in ("MIN", "MAX"):
            if is_number(value):
                if self.num_min is None or value < self.num_min:
                    self.num_min = value
                if self.num_max is None or value > self.num_max:
                    self.num_max = value
            elif isinstance(value, str):
                if self.str_min is None or value < self.str_min:
                    self.str_min = value
                if self.str_max is None or value > self.str_max:
                    self.str_max = value
        elif f == "UNIQUE":
            k = deep_key(value)
            if k not in self.seen:
                self.seen.add(k)
                self.values.append(value)

    def result(self):
        f = self.func
        if f == "COUNT":
            return self.count
        if f == "SUM":
            return self.total if self.count else None
        if f == "AVG":
            return self.total / self.count if self.count else None
        if f == "MIN":
            return self.num_min if self.num_min is not None else self.str_min
        if f == "MAX":
            return self.num_max if self.num_max is not None else self.str_max
        if f == "UNIQUE":
            return self.values
        raise AssertionError("bad agg")


def run_aggregate(plan, records):
    select = plan["select"]
    group_by = plan["group_by"]
    where = plan["where"]
    agg_items = [(i, func, path) for i, (_n, kind, func, path) in enumerate(select)
                 if kind == "agg"]
    groups = {}
    order = []
    for rec in records:
        if where is not None and not evaluate(where, rec):
            continue
        if group_by:
            gvals = [group_value(resolve(rec, p)) for p in group_by]
            key = tuple(group_key_part(v) for v in gvals)
        else:
            gvals = []
            key = ()
        st = groups.get(key)
        if st is None:
            st = (gvals, [Agg(func) for _i, func, _p in agg_items])
            groups[key] = st
            order.append(key)
        for agg, (_i, func, path) in zip(st[1], agg_items):
            if path is None:  # COUNT(*)
                agg.count += 1
                continue
            value = resolve(rec, path)
            agg.add_row(value, value is not None)
    if not group_by and not order:
        groups[()] = ([], [Agg(func) for _i, func, _p in agg_items])
        order.append(())
    result = []
    for key in order:
        gvals, aggs = groups[key]
        agg_iter = iter(aggs)
        row = {}
        for name, kind, _func, path in select:
            if kind == "agg":
                row[name] = next(agg_iter).result()
            else:
                row[name] = gvals[group_by.index(path)]
        result.append(row)
    return result


# ---------------------------------------------------------------- IO / CLI


def _reject_constant(name):
    fail("INVALID_LOG_LINE", "non-standard JSON constant %s" % name)


def read_records(path):
    try:
        with open(path, "rb") as f:
            data = f.read()
    except FileNotFoundError:
        fail("FILE_NOT_FOUND", "log file not found: %s" % path)
    except OSError as e:
        fail("FILE_ERROR", "cannot read log file %s: %s" % (path, e))
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        fail("INVALID_LOG_FILE", "log file is not valid UTF-8: %s" % e)
    if text.startswith("﻿"):
        text = text[1:]
    for lineno, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line, parse_constant=_reject_constant)
        except LogQLError as e:
            e.details["line"] = lineno
            raise
        except ValueError as e:
            fail("INVALID_LOG_LINE", "invalid JSON on line %d: %s" % (lineno, e), line=lineno)
        if not isinstance(obj, dict):
            fail("INVALID_LOG_LINE", "line %d is not a JSON object" % lineno, line=lineno)
        yield obj


def parse_args(argv):
    opts = {}
    allowed = {"--log-file": "log_file", "--query": "query", "--output": "output"}
    i = 0
    while i < len(argv):
        arg = argv[i]
        name, val = arg, None
        if arg.startswith("--") and "=" in arg:
            name, val = arg.split("=", 1)
        if name not in allowed:
            fail("INVALID_ARGUMENTS", "unknown argument: %s" % arg)
        if val is None:
            if i + 1 >= len(argv):
                fail("INVALID_ARGUMENTS", "missing value for %s" % name)
            val = argv[i + 1]
            i += 2
        else:
            i += 1
        key = allowed[name]
        if key in opts:
            fail("INVALID_ARGUMENTS", "argument specified more than once: %s" % name)
        opts[key] = val
    for name, key in (("--log-file", "log_file"), ("--query", "query")):
        if key not in opts:
            fail("INVALID_ARGUMENTS", "missing required argument %s" % name)
    return opts


def run(argv):
    opts = parse_args(argv)
    plan = parse_query(opts["query"])
    records = read_records(opts["log_file"])
    if plan["mode"] == "agg":
        result = run_aggregate(plan, records)
    else:
        select, where = plan["select"], plan["where"]
        result = []
        for rec in records:
            if where is not None and not evaluate(where, rec):
                continue
            if select is None:
                result.append(rec)
            else:
                result.append({name: resolve(rec, path) for name, _k, _f, path in select})
    out = json.dumps(result, ensure_ascii=False)
    if "output" in opts:
        try:
            with open(opts["output"], "w", encoding="utf-8") as f:
                f.write(out)
                f.write("\n")
        except OSError as e:
            fail("OUTPUT_ERROR", "cannot write output file %s: %s" % (opts["output"], e))
    else:
        sys.stdout.buffer.write(out.encode("utf-8") + b"\n")
        sys.stdout.flush()


def main():
    try:
        run(sys.argv[1:])
    except LogQLError as e:
        err = {"error": {"code": e.code, "message": e.message}}
        err["error"].update(e.details)
        sys.stderr.write(json.dumps(err, ensure_ascii=False) + "\n")
        return 1
    except Exception as e:  # pragma: no cover - safety net
        err = {"error": {"code": "INTERNAL_ERROR", "message": str(e)}}
        sys.stderr.write(json.dumps(err, ensure_ascii=False) + "\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
