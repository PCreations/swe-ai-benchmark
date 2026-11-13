#!/usr/bin/env python3
"""LogQL Part 1: query NDJSON logs with a tiny SQL-like language."""
import json
import sys

KEYWORDS = {"SELECT", "FROM", "WHERE", "AND", "OR", "TRUE", "FALSE", "NULL"}
OPS = ("<=", ">=", "!=", "=", "<", ">")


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
        t = self.peek()
        if t[0] != "EOF":
            fail("PARSE_ERROR", "unexpected token %s" % self.describe(t))
        return select, where

    def parse_select_list(self):
        if self.peek()[0] == "*":
            self.next()
            return None
        fields = [self.parse_field_ref()]
        while self.peek()[0] == ",":
            self.next()
            fields.append(self.parse_field_ref())
        seen = set()
        for f in fields:
            if f in seen:
                fail("SEMANTIC_ERROR", "duplicate field in select list: %s" % ".".join(f))
            seen.add(f)
        return fields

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


def run(argv):
    opts = parse_args(argv)
    select, where = Parser(opts["query"]).parse_query()
    records = read_records(opts["log_file"])
    out = []
    for rec in records:
        if where is not None and not evaluate(where, rec):
            continue
        if select is None:
            out.append(rec)
        else:
            out.append({".".join(f): resolve(rec, f) for f in select})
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
