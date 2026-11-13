#!/usr/bin/env python3
"""LogQL Part 1: parse a tiny SQL-like query, filter NDJSON logs, project fields."""
import argparse
import json
import sys

KEYWORDS = {"SELECT", "FROM", "WHERE", "AND", "OR", "TRUE", "FALSE", "NULL"}
OPS = ("<=", ">=", "!=", "=", "<", ">")


class LogQLError(Exception):
    def __init__(self, code, message, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra


def fail(code, message, **extra):
    raise LogQLError(code, message, **extra)


# ---------------------------------------------------------------- lexer
def tokenize(q):
    toks = []  # (kind, value, pos)
    i, n = 0, len(q)
    while i < n:
        c = q[i]
        if c.isspace():
            i += 1
            continue
        start = i
        if c.isascii() and (c.isalpha() or c == "_"):
            while i < n and q[i].isascii() and (q[i].isalnum() or q[i] == "_"):
                i += 1
            word = q[start:i]
            if word.upper() in KEYWORDS:
                toks.append(("KW", word.upper(), start))
            else:
                toks.append(("IDENT", word, start))
            continue
        if c == '"':
            i += 1
            buf = []
            while True:
                if i >= n:
                    fail("PARSE_ERROR", "unterminated string literal", position=start)
                ch = q[i]
                if ch == "\\":
                    if i + 1 < n and q[i + 1] in ('"', "\\"):
                        buf.append(q[i + 1])
                        i += 2
                        continue
                    fail("PARSE_ERROR", "invalid escape sequence in string literal", position=i)
                if ch == '"':
                    i += 1
                    break
                buf.append(ch)
                i += 1
            toks.append(("STRING", "".join(buf), start))
            continue
        if c.isdigit() or (c == "-" and i + 1 < n and q[i + 1].isdigit()):
            if c == "-":
                i += 1
            if q[i] == "0":
                i += 1
            else:
                while i < n and q[i].isdigit():
                    i += 1
            is_float = False
            if i < n and q[i] == ".":
                i += 1
                if not (i < n and q[i].isdigit()):
                    fail("PARSE_ERROR", "invalid number literal", position=start)
                while i < n and q[i].isdigit():
                    i += 1
                is_float = True
            # Reject things like 01, 1e5, 12abc
            if i < n and (q[i].isalnum() or q[i] in "_."):
                fail("PARSE_ERROR", "invalid number literal", position=start)
            text = q[start:i]
            toks.append(("NUMBER", float(text) if is_float else int(text), start))
            continue
        matched = False
        for op in OPS:
            if q.startswith(op, i):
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
        fail("PARSE_ERROR", "unexpected character %r" % c, position=start)
    toks.append(("EOF", None, n))
    return toks


# ---------------------------------------------------------------- parser
class Parser:
    def __init__(self, q):
        self.toks = tokenize(q)
        self.i = 0

    def peek(self):
        return self.toks[self.i]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def is_kw(self, kw):
        t = self.peek()
        return t[0] == "KW" and t[1] == kw

    def expect_kw(self, kw):
        t = self.next()
        if not (t[0] == "KW" and t[1] == kw):
            self.err("expected %s" % kw, t)

    def err(self, msg, t):
        found = "end of query" if t[0] == "EOF" else repr(t[1])
        fail("PARSE_ERROR", "%s, found %s" % (msg, found), position=t[2])

    def parse_query(self):
        self.expect_kw("SELECT")
        select = self.parse_select_list()
        self.expect_kw("FROM")
        t = self.next()
        if t[0] != "IDENT" or t[1] != "logs":
            if t[0] in ("IDENT", "KW"):
                fail("UNKNOWN_TABLE" if t[0] == "IDENT" else "PARSE_ERROR",
                     "table must be 'logs', found %r" % t[1], position=t[2])
            self.err("expected table name 'logs'", t)
        where = None
        if self.is_kw("WHERE"):
            self.next()
            where = self.parse_or()
        t = self.peek()
        if t[0] != "EOF":
            self.err("unexpected token", t)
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
            key = ".".join(f)
            if key in seen:
                fail("DUPLICATE_FIELD", "duplicate field in select list: %s" % key)
            seen.add(key)
        return fields

    def parse_field_ref(self):
        t = self.next()
        if t[0] != "IDENT":
            self.err("expected field name", t)
        parts = [t[1]]
        while self.peek()[0] == ".":
            self.next()
            t = self.next()
            if t[0] != "IDENT":
                self.err("expected field name after '.'", t)
            parts.append(t[1])
        return tuple(parts)

    def parse_or(self):
        left = self.parse_and()
        while self.is_kw("OR"):
            self.next()
            left = ("OR", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_primary()
        while self.is_kw("AND"):
            self.next()
            left = ("AND", left, self.parse_primary())
        return left

    def parse_primary(self):
        if self.peek()[0] == "(":
            self.next()
            e = self.parse_or()
            t = self.next()
            if t[0] != ")":
                self.err("expected ')'", t)
            return e
        field = self.parse_field_ref()
        t = self.next()
        if t[0] != "OP":
            self.err("expected comparison operator", t)
        op = t[1]
        lit = self.parse_literal()
        return ("CMP", field, op, lit)

    def parse_literal(self):
        t = self.next()
        if t[0] in ("NUMBER", "STRING"):
            return t[1]
        if t[0] == "KW" and t[1] in ("TRUE", "FALSE", "NULL"):
            return {"TRUE": True, "FALSE": False, "NULL": None}[t[1]]
        self.err("expected literal", t)


# ---------------------------------------------------------------- evaluation
_MISSING = object()


def resolve(record, path):
    cur = record
    for p in path:
        if isinstance(cur, dict) and p in cur:
            cur = cur[p]
        else:
            return None
    return cur


def kind(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    return "complex"


def compare(value, op, lit):
    vk, lk = kind(value), kind(lit)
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


# ---------------------------------------------------------------- I/O
def read_records(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().split("\n")
    except FileNotFoundError:
        fail("FILE_NOT_FOUND", "log file not found: %s" % path)
    except UnicodeDecodeError:
        fail("INVALID_LOG_FILE", "log file is not valid UTF-8: %s" % path)
    except OSError as e:
        fail("FILE_ERROR", "cannot read log file: %s" % e)
    records = []
    for lineno, line in enumerate(lines, 1):
        if line.strip() == "":
            continue
        try:
            obj = json.loads(line)
        except ValueError as e:
            fail("INVALID_JSON", "invalid JSON on line %d: %s" % (lineno, e), line=lineno)
        if not isinstance(obj, dict):
            fail("INVALID_JSON", "line %d is not a JSON object" % lineno, line=lineno)
        records.append(obj)
    return records


class _ArgParser(argparse.ArgumentParser):
    def error(self, message):
        fail("INVALID_ARGUMENTS", message)


def run(argv):
    ap = _ArgParser(prog="logql.py", add_help=False)
    ap.add_argument("--log-file", required=True)
    ap.add_argument("--query", required=True)
    ap.add_argument("--output")
    args = ap.parse_args(argv)

    select, where = Parser(args.query).parse_query()
    records = read_records(args.log_file)

    out = []
    for rec in records:
        if where is not None and not evaluate(where, rec):
            continue
        if select is None:
            out.append(rec)
        else:
            out.append({".".join(f): resolve(rec, f) for f in select})

    text = json.dumps(out, ensure_ascii=False)
    if args.output:
        try:
            with open(args.output, "w", encoding="utf-8") as f:
                f.write(text)
                f.write("\n")
        except OSError as e:
            fail("OUTPUT_ERROR", "cannot write output file: %s" % e)
    else:
        sys.stdout.write(text + "\n")


def main():
    try:
        run(sys.argv[1:])
    except LogQLError as e:
        err = {"code": e.code, "message": e.message}
        err.update(e.extra)
        sys.stderr.write(json.dumps({"error": err}, ensure_ascii=False) + "\n")
        sys.exit(1)
    except Exception as e:  # pragma: no cover
        sys.stderr.write(json.dumps({"error": {"code": "INTERNAL_ERROR", "message": str(e)}}) + "\n")
        sys.exit(1)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    main()
