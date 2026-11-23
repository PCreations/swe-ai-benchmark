#!/usr/bin/env python3
"""LogQL: query NDJSON logs with a tiny SQL-like language."""
import json
import sys


class LogQLError(Exception):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind
        self.message = message


def fail(kind, message):
    raise LogQLError(kind, message)


# ---------------------------------------------------------------- lexer

KEYWORDS = {"SELECT", "FROM", "WHERE", "AND", "OR", "TRUE", "FALSE", "NULL"}
OPERATORS = ("<=", ">=", "!=", "=", "<", ">")


class Token:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind  # IDENT, KW, NUMBER, STRING, OP, PUNCT, EOF
        self.value = value
        self.pos = pos

    def __repr__(self):
        return f"{self.kind}({self.value!r})@{self.pos}"


def _is_ident_start(c):
    return c == "_" or ("A" <= c <= "Z") or ("a" <= c <= "z")


def _is_ident_char(c):
    return _is_ident_start(c) or ("0" <= c <= "9")


def _is_digit(c):
    return "0" <= c <= "9"


def tokenize(text):
    tokens = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n\f\v":
            i += 1
            continue
        start = i
        if _is_ident_start(c):
            while i < n and _is_ident_char(text[i]):
                i += 1
            word = text[start:i]
            if word.upper() in KEYWORDS:
                tokens.append(Token("KW", word.upper(), start))
            else:
                tokens.append(Token("IDENT", word, start))
            continue
        if _is_digit(c) or (c == "-" and i + 1 < n and _is_digit(text[i + 1])):
            if c == "-":
                i += 1
            if text[i] == "0":
                i += 1
            else:
                while i < n and _is_digit(text[i]):
                    i += 1
            is_float = False
            if i < n and text[i] == ".":
                if i + 1 < n and _is_digit(text[i + 1]):
                    i += 1
                    while i < n and _is_digit(text[i]):
                        i += 1
                    is_float = True
                else:
                    fail("ParseError", f"invalid number literal at position {start}")
            if i < n and (_is_ident_char(text[i]) or text[i] == "."):
                fail("ParseError", f"invalid number literal at position {start}")
            raw = text[start:i]
            tokens.append(Token("NUMBER", float(raw) if is_float else int(raw), start))
            continue
        if c == '"':
            i += 1
            buf = []
            while True:
                if i >= n:
                    fail("ParseError", f"unterminated string literal at position {start}")
                ch = text[i]
                if ch == '"':
                    i += 1
                    break
                if ch == "\\":
                    if i + 1 < n and text[i + 1] in ('"', "\\"):
                        buf.append(text[i + 1])
                        i += 2
                        continue
                    fail("ParseError", f"invalid escape sequence at position {i}")
                buf.append(ch)
                i += 1
            tokens.append(Token("STRING", "".join(buf), start))
            continue
        matched = False
        for op in OPERATORS:
            if text.startswith(op, i):
                tokens.append(Token("OP", op, start))
                i += len(op)
                matched = True
                break
        if matched:
            continue
        if c in "(),.*":
            tokens.append(Token("PUNCT", c, start))
            i += 1
            continue
        fail("ParseError", f"unexpected character {c!r} at position {start}")
    tokens.append(Token("EOF", None, n))
    return tokens


# ---------------------------------------------------------------- parser

class Parser:
    def __init__(self, text):
        self.tokens = tokenize(text)
        self.i = 0

    def peek(self):
        return self.tokens[self.i]

    def advance(self):
        tok = self.tokens[self.i]
        if tok.kind != "EOF":
            self.i += 1
        return tok

    def is_kw(self, kw):
        t = self.peek()
        return t.kind == "KW" and t.value == kw

    def is_punct(self, p):
        t = self.peek()
        return t.kind == "PUNCT" and t.value == p

    def expect_kw(self, kw):
        if not self.is_kw(kw):
            self.error(f"expected {kw}")
        return self.advance()

    def expect_punct(self, p):
        if not self.is_punct(p):
            self.error(f"expected '{p}'")
        return self.advance()

    def error(self, msg):
        t = self.peek()
        found = "end of query" if t.kind == "EOF" else repr(t.value)
        fail("ParseError", f"{msg} at position {t.pos}, found {found}")

    def parse_query(self):
        self.expect_kw("SELECT")
        select = self.parse_select_list()
        self.expect_kw("FROM")
        t = self.peek()
        if t.kind != "IDENT" or t.value != "logs":
            self.error("expected table name 'logs'")
        self.advance()
        where = None
        if self.is_kw("WHERE"):
            self.advance()
            where = self.parse_or()
        if self.peek().kind != "EOF":
            self.error("unexpected token")
        return select, where

    def parse_select_list(self):
        if self.is_punct("*"):
            self.advance()
            return None
        fields = [self.parse_field_ref()]
        while self.is_punct(","):
            self.advance()
            fields.append(self.parse_field_ref())
        seen = set()
        for f in fields:
            key = ".".join(f)
            if key in seen:
                fail("SemanticError", f"duplicate field in select list: {key}")
            seen.add(key)
        return fields

    def parse_field_ref(self):
        t = self.peek()
        if t.kind != "IDENT":
            self.error("expected field reference")
        parts = [self.advance().value]
        while self.is_punct("."):
            self.advance()
            t = self.peek()
            if t.kind != "IDENT":
                self.error("expected identifier after '.'")
            parts.append(self.advance().value)
        return tuple(parts)

    def parse_or(self):
        node = self.parse_and()
        while self.is_kw("OR"):
            self.advance()
            node = ("OR", node, self.parse_and())
        return node

    def parse_and(self):
        node = self.parse_primary()
        while self.is_kw("AND"):
            self.advance()
            node = ("AND", node, self.parse_primary())
        return node

    def parse_primary(self):
        if self.is_punct("("):
            self.advance()
            node = self.parse_or()
            self.expect_punct(")")
            return node
        field = self.parse_field_ref()
        t = self.peek()
        if t.kind != "OP":
            self.error("expected comparison operator")
        op = self.advance().value
        literal = self.parse_literal()
        return ("CMP", field, op, literal)

    def parse_literal(self):
        t = self.peek()
        if t.kind in ("NUMBER", "STRING"):
            self.advance()
            return t.value
        if t.kind == "KW" and t.value in ("TRUE", "FALSE", "NULL"):
            self.advance()
            return {"TRUE": True, "FALSE": False, "NULL": None}[t.value]
        self.error("expected literal")


# ---------------------------------------------------------------- evaluation

def resolve(record, path):
    cur = record
    for part in path:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def compare(value, op, literal):
    if literal is None:
        if op == "=":
            return value is None
        if op == "!=":
            return value is not None and isinstance(value, (str, int, float, bool))
        return False
    if value is None or isinstance(value, (dict, list)):
        return False
    if isinstance(literal, bool):
        if not isinstance(value, bool):
            return False
        if op == "=":
            return value == literal
        if op == "!=":
            return value != literal
        return False
    if _is_number(literal):
        if not _is_number(value):
            return False
    elif isinstance(literal, str):
        if not isinstance(value, str):
            return False
    else:
        return False
    if op == "=":
        return value == literal
    if op == "!=":
        return value != literal
    if op == "<":
        return value < literal
    if op == "<=":
        return value <= literal
    if op == ">":
        return value > literal
    if op == ">=":
        return value >= literal
    return False


def evaluate(node, record):
    kind = node[0]
    if kind == "AND":
        return evaluate(node[1], record) and evaluate(node[2], record)
    if kind == "OR":
        return evaluate(node[1], record) or evaluate(node[2], record)
    _, field, op, literal = node
    return compare(resolve(record, field), op, literal)


# ---------------------------------------------------------------- I/O

def read_records(path):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as e:
        fail("IOError", f"cannot read log file {path!r}: {e.strerror or e}")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        fail("InputError", f"log file is not valid UTF-8: {e}")
    if text.startswith("﻿"):
        text = text[1:]
    records = []
    for lineno, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as e:
            fail("InputError", f"invalid JSON on line {lineno}: {e.msg}")
        if not isinstance(obj, dict):
            fail("InputError", f"line {lineno} is not a JSON object")
        records.append(obj)
    return records


def parse_args(argv):
    opts = {}
    names = {"--log-file": "log_file", "--query": "query", "--output": "output"}
    i = 0
    while i < len(argv):
        arg = argv[i]
        key, val = arg, None
        if arg.startswith("--") and "=" in arg:
            key, val = arg.split("=", 1)
        if key not in names:
            fail("UsageError", f"unknown argument: {arg}")
        if val is None:
            if i + 1 >= len(argv):
                fail("UsageError", f"missing value for {key}")
            val = argv[i + 1]
            i += 1
        opts[names[key]] = val
        i += 1
    for req in ("--log-file", "--query"):
        if names[req] not in opts:
            fail("UsageError", f"missing required argument {req}")
    return opts


def run(argv):
    opts = parse_args(argv)
    select, where = Parser(opts["query"]).parse_query()
    records = read_records(opts["log_file"])
    rows = []
    for rec in records:
        if where is not None and not evaluate(where, rec):
            continue
        if select is None:
            rows.append(rec)
        else:
            rows.append({".".join(f): resolve(rec, f) for f in select})
    out = json.dumps(rows, ensure_ascii=False)
    if opts.get("output"):
        try:
            with open(opts["output"], "w", encoding="utf-8") as fh:
                fh.write(out)
                fh.write("\n")
        except OSError as e:
            fail("IOError", f"cannot write output file {opts['output']!r}: {e.strerror or e}")
    else:
        sys.stdout.buffer.write(out.encode("utf-8") + b"\n")
        sys.stdout.flush()


def main():
    try:
        run(sys.argv[1:])
    except LogQLError as e:
        err = {"error": {"type": e.kind, "message": e.message}}
        sys.stderr.buffer.write(json.dumps(err, ensure_ascii=False).encode("utf-8") + b"\n")
        sys.stderr.flush()
        return 1
    except RecursionError:
        err = {"error": {"type": "ParseError", "message": "query nesting too deep"}}
        sys.stderr.buffer.write(json.dumps(err).encode("utf-8") + b"\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
