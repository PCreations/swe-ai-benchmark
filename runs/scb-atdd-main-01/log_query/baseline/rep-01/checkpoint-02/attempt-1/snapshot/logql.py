#!/usr/bin/env python3
"""LogQL: query NDJSON logs with a tiny SQL-like language (filtering, grouping, aggregates)."""
import json
import sys

KEYWORDS = {"SELECT", "FROM", "WHERE", "AND", "OR", "TRUE", "FALSE", "NULL"}
OPS = ("<=", ">=", "!=", "=", "<", ">")
AGG_FUNCS = {"COUNT": "COUNT", "SUM": "SUM", "AVG": "AVG", "AVERAGE": "AVG",
             "MIN": "MIN", "MAX": "MAX", "UNIQUE": "UNIQUE"}
MISSING = object()


class LogQLError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def fail(code, message):
    raise LogQLError(code, message)


# ---------------------------------------------------------------- lexer

def is_ident_start(c):
    return c == "_" or ("A" <= c <= "Z") or ("a" <= c <= "z")


def is_ident_char(c):
    return is_ident_start(c) or ("0" <= c <= "9")


def is_digit(c):
    return "0" <= c <= "9"


def tokenize(src):
    toks = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c in " \t\r\n\f\v":
            i += 1
            continue
        start = i
        if is_ident_start(c):
            while i < n and is_ident_char(src[i]):
                i += 1
            word = src[start:i]
            up = word.upper()
            if up in KEYWORDS:
                toks.append(("KW", up, start))
            else:
                toks.append(("IDENT", word, start))
            continue
        if c == "-" or is_digit(c):
            j = i
            if src[j] == "-":
                j += 1
            if j >= n or not is_digit(src[j]):
                fail("PARSE_ERROR", "invalid number at position %d" % start)
            if src[j] == "0":
                j += 1
            else:
                while j < n and is_digit(src[j]):
                    j += 1
            is_float = False
            if j < n and src[j] == ".":
                j += 1
                if j >= n or not is_digit(src[j]):
                    fail("PARSE_ERROR", "invalid number at position %d" % start)
                while j < n and is_digit(src[j]):
                    j += 1
                is_float = True
            if j < n and (is_ident_char(src[j]) or src[j] == "."):
                fail("PARSE_ERROR", "invalid number at position %d" % start)
            text = src[i:j]
            val = float(text) if is_float else int(text)
            toks.append(("NUM", val, start))
            i = j
            continue
        if c == '"':
            i += 1
            buf = []
            while True:
                if i >= n:
                    fail("PARSE_ERROR", "unterminated string at position %d" % start)
                ch = src[i]
                if ch == "\\":
                    if i + 1 >= n:
                        fail("PARSE_ERROR", "unterminated string at position %d" % start)
                    nxt = src[i + 1]
                    if nxt not in ('"', "\\"):
                        fail("PARSE_ERROR", "invalid escape '\\%s' at position %d" % (nxt, i))
                    buf.append(nxt)
                    i += 2
                    continue
                if ch == '"':
                    i += 1
                    break
                buf.append(ch)
                i += 1
            toks.append(("STR", "".join(buf), start))
            continue
        matched = False
        for op in OPS:
            if src.startswith(op, i):
                toks.append(("OP", op, start))
                i += len(op)
                matched = True
                break
        if matched:
            continue
        if c in "(),.*":
            toks.append((c, c, start))
            i += 1
            continue
        fail("PARSE_ERROR", "unexpected character %r at position %d" % (c, start))
    toks.append(("EOF", None, n))
    return toks


# ---------------------------------------------------------------- parser

class Parser:
    def __init__(self, src):
        self.toks = tokenize(src)
        self.pos = 0

    def peek(self):
        return self.toks[self.pos]

    def next(self):
        t = self.toks[self.pos]
        self.pos += 1
        return t

    def describe(self, t):
        if t[0] == "EOF":
            return "end of query"
        return "%r at position %d" % (t[1], t[2])

    def expect_kw(self, kw):
        t = self.next()
        if t[0] != "KW" or t[1] != kw:
            fail("PARSE_ERROR", "expected %s, got %s" % (kw, self.describe(t)))

    def is_kw(self, kw):
        t = self.peek()
        return t[0] == "KW" and t[1] == kw

    def is_word(self, word, offset=0):
        t = self.toks[min(self.pos + offset, len(self.toks) - 1)]
        return t[0] == "IDENT" and t[1].upper() == word

    def parse_query(self):
        self.expect_kw("SELECT")
        select = self.parse_select_list()
        self.expect_kw("FROM")
        t = self.next()
        if t[0] != "IDENT" or t[1] != "logs":
            fail("PARSE_ERROR", "expected table 'logs', got %s" % self.describe(t))
        where = None
        if self.is_kw("WHERE"):
            self.next()
            where = self.parse_or()
        group_by = None
        if self.is_word("GROUP"):
            self.next()
            if not self.is_word("BY"):
                fail("PARSE_ERROR", "expected BY, got %s" % self.describe(self.peek()))
            self.next()
            group_by = [self.parse_field_ref()]
            while self.peek()[0] == ",":
                self.next()
                group_by.append(self.parse_field_ref())
        t = self.peek()
        if t[0] != "EOF":
            fail("PARSE_ERROR", "unexpected token %s" % self.describe(t))
        return select, where, group_by

    def parse_select_list(self):
        if self.peek()[0] == "*":
            self.next()
            if self.peek()[0] == ",":
                comma = self.peek()
                rest = []
                while self.peek()[0] == ",":
                    self.next()
                    rest.append(self.parse_select_item())
                if any(it["agg"] for it in rest):
                    fail("SEMANTIC_ERROR", "SELECT * cannot be combined with aggregates")
                fail("PARSE_ERROR", "unexpected token %s" % self.describe(comma))
            return None
        items = [self.parse_select_item()]
        while self.peek()[0] == ",":
            self.next()
            items.append(self.parse_select_item())
        seen = set()
        for it in items:
            if it["key"] in seen:
                fail("SEMANTIC_ERROR", "duplicate output key in select list: %s" % it["key"])
            seen.add(it["key"])
        return items

    def parse_select_item(self):
        t = self.peek()
        if t[0] == "IDENT" and self.toks[self.pos + 1][0] == "(":
            fname = t[1].upper()
            if fname not in AGG_FUNCS:
                fail("PARSE_ERROR", "unknown function %r at position %d" % (t[1], t[2]))
            self.next()
            self.next()
            if self.peek()[0] == "*":
                if fname != "COUNT":
                    fail("PARSE_ERROR", "%s(*) is not allowed at position %d" % (fname, self.peek()[2]))
                self.next()
                arg = None
                argtext = "*"
            else:
                arg = self.parse_field_ref()
                argtext = ".".join(arg)
            t2 = self.next()
            if t2[0] != ")":
                fail("PARSE_ERROR", "expected ')', got %s" % self.describe(t2))
            canon = AGG_FUNCS[fname]
            item = {"agg": canon, "field": arg, "key": "%s(%s)" % (canon, argtext)}
        else:
            f = self.parse_field_ref()
            item = {"agg": None, "field": f, "key": ".".join(f)}
        if self.is_word("AS"):
            self.next()
            t = self.next()
            if t[0] != "IDENT":
                fail("PARSE_ERROR", "expected alias name after AS, got %s" % self.describe(t))
            item["key"] = t[1]
        return item

    def parse_field_ref(self):
        t = self.next()
        if t[0] != "IDENT":
            fail("PARSE_ERROR", "expected field name, got %s" % self.describe(t))
        parts = [t[1]]
        while self.peek()[0] == ".":
            self.next()
            t = self.next()
            if t[0] != "IDENT":
                fail("PARSE_ERROR", "expected field name after '.', got %s" % self.describe(t))
            parts.append(t[1])
        return tuple(parts)

    def parse_or(self):
        left = self.parse_and()
        while self.is_kw("OR"):
            self.next()
            right = self.parse_and()
            left = ("OR", left, right)
        return left

    def parse_and(self):
        left = self.parse_primary()
        while self.is_kw("AND"):
            self.next()
            right = self.parse_primary()
            left = ("AND", left, right)
        return left

    def parse_primary(self):
        t = self.peek()
        if t[0] == "(":
            self.next()
            e = self.parse_or()
            t = self.next()
            if t[0] != ")":
                fail("PARSE_ERROR", "expected ')', got %s" % self.describe(t))
            return e
        field = self.parse_field_ref()
        t = self.next()
        if t[0] != "OP":
            fail("PARSE_ERROR", "expected comparison operator, got %s" % self.describe(t))
        op = t[1]
        lit = self.parse_literal()
        return ("CMP", field, op, lit)

    def parse_literal(self):
        t = self.next()
        if t[0] in ("NUM", "STR"):
            return t[1]
        if t[0] == "KW" and t[1] in ("TRUE", "FALSE", "NULL"):
            return {"TRUE": True, "FALSE": False, "NULL": None}[t[1]]
        fail("PARSE_ERROR", "expected literal, got %s" % self.describe(t))


# ---------------------------------------------------------------- evaluation

def resolve(record, path):
    cur = record
    for p in path:
        if isinstance(cur, dict):
            cur = cur.get(p)
        else:
            return None
    return cur


def kind(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "num"
    if isinstance(v, str):
        return "str"
    return "complex"


def compare(value, op, lit):
    vk, lk = kind(value), kind(lit)
    if lk == "null":
        if op == "=":
            return vk == "null"
        if op == "!=":
            return vk in ("bool", "num", "str")
        return False
    if vk != lk:
        return False
    if vk == "bool":
        if op == "=":
            return value == lit
        if op == "!=":
            return value != lit
        return False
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
    tag = expr[0]
    if tag == "AND":
        return evaluate(expr[1], record) and evaluate(expr[2], record)
    if tag == "OR":
        return evaluate(expr[1], record) or evaluate(expr[2], record)
    _, field, op, lit = expr
    return compare(resolve(record, field), op, lit)


# ---------------------------------------------------------------- IO / CLI

def _reject_constant(name):
    raise ValueError("invalid JSON constant %s" % name)


def read_records(path):
    try:
        with open(path, "rb") as f:
            data = f.read()
    except FileNotFoundError:
        fail("IO_ERROR", "log file not found: %s" % path)
    except OSError as e:
        fail("IO_ERROR", "cannot read log file %s: %s" % (path, e.strerror or e))
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        fail("INPUT_ERROR", "log file is not valid UTF-8")
    if text.startswith("﻿"):
        text = text[1:]
    records = []
    for lineno, line in enumerate(text.split("\n"), 1):
        if line.strip() == "":
            continue
        try:
            obj = json.loads(line, parse_constant=_reject_constant)
        except ValueError as e:
            fail("INPUT_ERROR", "invalid JSON on line %d: %s" % (lineno, e))
        if not isinstance(obj, dict):
            fail("INPUT_ERROR", "line %d is not a JSON object" % lineno)
        records.append(obj)
    return records


def parse_args(argv):
    opts = {}
    known = {"--log-file": "log_file", "--query": "query", "--output": "output"}
    i = 0
    while i < len(argv):
        a = argv[i]
        if "=" in a and a.split("=", 1)[0] in known:
            k, v = a.split("=", 1)
        elif a in known:
            k = a
            if i + 1 >= len(argv):
                fail("USAGE_ERROR", "missing value for %s" % a)
            i += 1
            v = argv[i]
        else:
            fail("USAGE_ERROR", "unknown argument: %s" % a)
        name = known[k]
        if name in opts:
            fail("USAGE_ERROR", "duplicate argument: %s" % k)
        opts[name] = v
        i += 1
    for req in ("--log-file", "--query"):
        if known[req] not in opts:
            fail("USAGE_ERROR", "missing required argument: %s" % req)
    return opts


def resolve_present(record, path):
    cur = record
    for p in path:
        if isinstance(cur, dict) and p in cur:
            cur = cur[p]
        else:
            return MISSING
    return cur


def group_value(v):
    if isinstance(v, (dict, list)):
        return None
    return v


def value_key(v):
    """Hashable key implementing deep equality with distinct JSON types."""
    if v is None:
        return ("n",)
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("d", v)
    if isinstance(v, str):
        return ("s", v)
    if isinstance(v, list):
        return ("a", tuple(value_key(x) for x in v))
    if isinstance(v, dict):
        return ("o", frozenset((k, value_key(x)) for k, x in v.items()))
    return ("?", repr(v))


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


class AggState:
    __slots__ = ("func", "field", "count", "total", "nnum", "num", "str", "seen", "uniq")

    def __init__(self, func, field):
        self.func = func
        self.field = field
        self.count = 0
        self.total = 0
        self.nnum = 0
        self.num = MISSING
        self.str = MISSING
        self.seen = set()
        self.uniq = []

    def add(self, rec):
        f = self.func
        if f == "COUNT":
            if self.field is None:
                self.count += 1
            else:
                v = resolve_present(rec, self.field)
                if v is not MISSING and v is not None:
                    self.count += 1
            return
        v = resolve_present(rec, self.field)
        if v is MISSING:
            return
        if f in ("SUM", "AVG"):
            if is_num(v):
                self.total += v
                self.nnum += 1
        elif f in ("MIN", "MAX"):
            if is_num(v):
                if self.num is MISSING or (v < self.num if f == "MIN" else v > self.num):
                    self.num = v
            elif isinstance(v, str):
                if self.str is MISSING or (v < self.str if f == "MIN" else v > self.str):
                    self.str = v
        elif f == "UNIQUE":
            k = value_key(v)
            if k not in self.seen:
                self.seen.add(k)
                self.uniq.append(v)

    def result(self):
        f = self.func
        if f == "COUNT":
            return self.count
        if f == "SUM":
            return self.total if self.nnum else None
        if f == "AVG":
            return self.total / self.nnum if self.nnum else None
        if f in ("MIN", "MAX"):
            if self.num is not MISSING:
                return self.num
            if self.str is not MISSING:
                return self.str
            return None
        return self.uniq


def validate(select, group_by):
    has_agg = select is not None and any(it["agg"] for it in select)
    if group_by is not None:
        seen = set()
        for g in group_by:
            if g in seen:
                fail("SEMANTIC_ERROR", "duplicate field in GROUP BY: %s" % ".".join(g))
            seen.add(g)
    if select is None:
        if group_by is not None:
            fail("SEMANTIC_ERROR", "SELECT * is not allowed with GROUP BY")
        return False
    if not has_agg and group_by is None:
        return False
    gset = set(group_by or ())
    for it in select:
        if it["agg"] is None and it["field"] not in gset:
            if group_by is None:
                fail("SEMANTIC_ERROR", "field %s must be aggregated or appear in GROUP BY" % it["key"])
            fail("SEMANTIC_ERROR", "field %s is not in GROUP BY" % ".".join(it["field"]))
    return True


def aggregate(records, where, select, group_by):
    groups = {}
    order = []
    gfields = group_by or []
    for rec in records:
        if where is not None and not evaluate(where, rec):
            continue
        gvals = [group_value(resolve(rec, g)) for g in gfields]
        key = tuple(value_key(v) for v in gvals)
        entry = groups.get(key)
        if entry is None:
            entry = (dict(zip(gfields, gvals)),
                     [AggState(it["agg"], it["field"]) if it["agg"] else None for it in select])
            groups[key] = entry
            order.append(key)
        for st in entry[1]:
            if st is not None:
                st.add(rec)
    if group_by is None and not order:
        entry = ({}, [AggState(it["agg"], it["field"]) if it["agg"] else None for it in select])
        groups[()] = entry
        order.append(())
    out = []
    for key in order:
        gmap, states = groups[key]
        row = {}
        for it, st in zip(select, states):
            row[it["key"]] = st.result() if st is not None else gmap[it["field"]]
        out.append(row)
    return out


def run(argv):
    opts = parse_args(argv)
    select, where, group_by = Parser(opts["query"]).parse_query()
    grouped = validate(select, group_by)
    records = read_records(opts["log_file"])
    if grouped:
        out = aggregate(records, where, select, group_by)
    else:
        out = []
        for rec in records:
            if where is not None and not evaluate(where, rec):
                continue
            if select is None:
                out.append(rec)
            else:
                out.append({it["key"]: resolve(rec, it["field"]) for it in select})
    payload = json.dumps(out, ensure_ascii=False)
    if opts.get("output") is not None:
        try:
            with open(opts["output"], "w", encoding="utf-8") as f:
                f.write(payload)
                f.write("\n")
        except OSError as e:
            fail("IO_ERROR", "cannot write output file %s: %s" % (opts["output"], e.strerror or e))
    else:
        sys.stdout.buffer.write(payload.encode("utf-8") + b"\n")
        sys.stdout.flush()


def main():
    try:
        run(sys.argv[1:])
    except LogQLError as e:
        err = {"error": {"code": e.code, "message": e.message}}
        sys.stderr.write(json.dumps(err) + "\n")
        sys.exit(1)
    except RecursionError:
        sys.stderr.write(json.dumps({"error": {"code": "PARSE_ERROR", "message": "query too deeply nested"}}) + "\n")
        sys.exit(1)
    except Exception as e:  # pragma: no cover
        sys.stderr.write(json.dumps({"error": {"code": "INTERNAL_ERROR", "message": str(e)}}) + "\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
