#!/usr/bin/env python3
"""LogQL Part 1: parse a tiny SQL-like query and run it over NDJSON logs."""
import argparse
import json
import re
import sys


class LogQLError(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def fail(err, exit_code=1):
    payload = {"error": {"code": err.code, "message": err.message}}
    if err.details:
        payload["error"]["details"] = err.details
    sys.stderr.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stderr.flush()
    sys.exit(exit_code)


# ---------------------------------------------------------------- lexer

KEYWORDS = {"SELECT", "FROM", "WHERE", "AND", "OR", "TRUE", "FALSE", "NULL"}
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
NUMBER_RE = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
OPS = ["<=", ">=", "!=", "=", "<", ">"]


class Token:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind  # KW, IDENT, NUMBER, STRING, OP, COMMA, DOT, LPAREN, RPAREN, STAR, EOF
        self.value = value
        self.pos = pos

    def __repr__(self):
        return f"Token({self.kind},{self.value!r},{self.pos})"


def tokenize(q):
    tokens = []
    i, n = 0, len(q)
    while i < n:
        c = q[i]
        if c.isspace():
            i += 1
            continue
        if c == '"':
            j = i + 1
            buf = []
            while True:
                if j >= n:
                    raise LogQLError("PARSE_ERROR", "Unterminated string literal", position=i)
                ch = q[j]
                if ch == "\\":
                    if j + 1 >= n:
                        raise LogQLError("PARSE_ERROR", "Unterminated string literal", position=i)
                    nxt = q[j + 1]
                    if nxt in ('"', "\\"):
                        buf.append(nxt)
                        j += 2
                        continue
                    raise LogQLError("PARSE_ERROR", f"Invalid escape sequence '\\{nxt}' in string",
                                     position=j)
                if ch == '"':
                    break
                buf.append(ch)
                j += 1
            tokens.append(Token("STRING", "".join(buf), i))
            i = j + 1
            continue
        if c == "-" or c.isdigit():
            m = NUMBER_RE.match(q, i)
            if not m:
                raise LogQLError("PARSE_ERROR", f"Invalid number at position {i}", position=i)
            end = m.end()
            # Reject trailing junk glued to a number (e.g. 1e5, 01, 1.5.2, 12abc)
            if end < n and (q[end].isalnum() or q[end] in "_."):
                raise LogQLError("PARSE_ERROR", f"Invalid number at position {i}", position=i)
            text = m.group(0)
            val = float(text) if "." in text else int(text)
            tokens.append(Token("NUMBER", val, i))
            i = end
            continue
        if c.isalpha() or c == "_":
            m = IDENT_RE.match(q, i)
            word = m.group(0)
            if word.upper() in KEYWORDS:
                tokens.append(Token("KW", word.upper(), i))
            else:
                tokens.append(Token("IDENT", word, i))
            i = m.end()
            continue
        matched = False
        for op in OPS:
            if q.startswith(op, i):
                tokens.append(Token("OP", op, i))
                i += len(op)
                matched = True
                break
        if matched:
            continue
        simple = {",": "COMMA", ".": "DOT", "(": "LPAREN", ")": "RPAREN", "*": "STAR"}
        if c in simple:
            tokens.append(Token(simple[c], c, i))
            i += 1
            continue
        raise LogQLError("PARSE_ERROR", f"Unexpected character {c!r} at position {i}", position=i)
    tokens.append(Token("EOF", None, n))
    return tokens


# ---------------------------------------------------------------- parser

class Parser:
    def __init__(self, tokens):
        self.toks = tokens
        self.i = 0

    def peek(self):
        return self.toks[self.i]

    def advance(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def describe(self, t):
        if t.kind == "EOF":
            return "end of query"
        if t.kind == "STRING":
            return f"string \"{t.value}\""
        return f"'{t.value}'"

    def error(self, expected):
        t = self.peek()
        raise LogQLError("PARSE_ERROR",
                         f"Expected {expected} but found {self.describe(t)} at position {t.pos}",
                         position=t.pos)

    def expect_kw(self, kw):
        t = self.peek()
        if t.kind == "KW" and t.value == kw:
            return self.advance()
        self.error(kw)

    def parse_query(self):
        self.expect_kw("SELECT")
        select = self.parse_select_list()
        self.expect_kw("FROM")
        t = self.peek()
        if t.kind != "IDENT":
            self.error("table name 'logs'")
        if t.value != "logs":
            raise LogQLError("PARSE_ERROR",
                             f"Unknown table '{t.value}'; only 'logs' is supported",
                             position=t.pos)
        self.advance()
        where = None
        t = self.peek()
        if t.kind == "KW" and t.value == "WHERE":
            self.advance()
            where = self.parse_or()
        if self.peek().kind != "EOF":
            self.error("end of query")
        return select, where

    def parse_select_list(self):
        if self.peek().kind == "STAR":
            self.advance()
            return None
        fields = [self.parse_field_ref()]
        while self.peek().kind == "COMMA":
            self.advance()
            fields.append(self.parse_field_ref())
        seen = set()
        for f in fields:
            key = ".".join(f)
            if key in seen:
                raise LogQLError("PARSE_ERROR", f"Duplicate field in select list: '{key}'")
            seen.add(key)
        return fields

    def parse_field_ref(self):
        t = self.peek()
        if t.kind != "IDENT":
            self.error("field name")
        parts = [self.advance().value]
        while self.peek().kind == "DOT":
            self.advance()
            t = self.peek()
            if t.kind != "IDENT":
                self.error("field name after '.'")
            parts.append(self.advance().value)
        return tuple(parts)

    def parse_or(self):
        left = self.parse_and()
        while self.peek().kind == "KW" and self.peek().value == "OR":
            self.advance()
            right = self.parse_and()
            left = ("OR", left, right)
        return left

    def parse_and(self):
        left = self.parse_primary()
        while self.peek().kind == "KW" and self.peek().value == "AND":
            self.advance()
            right = self.parse_primary()
            left = ("AND", left, right)
        return left

    def parse_primary(self):
        t = self.peek()
        if t.kind == "LPAREN":
            self.advance()
            e = self.parse_or()
            if self.peek().kind != "RPAREN":
                self.error("')'")
            self.advance()
            return e
        if t.kind != "IDENT":
            self.error("field name or '('")
        field = self.parse_field_ref()
        t = self.peek()
        if t.kind != "OP":
            self.error("comparison operator")
        op = self.advance().value
        lit = self.parse_literal()
        return ("PRED", field, op, lit)

    def parse_literal(self):
        t = self.peek()
        if t.kind in ("NUMBER", "STRING"):
            self.advance()
            return t.value
        if t.kind == "KW" and t.value in ("TRUE", "FALSE", "NULL"):
            self.advance()
            return {"TRUE": True, "FALSE": False, "NULL": None}[t.value]
        self.error("literal")


def parse_query(q):
    return Parser(tokenize(q)).parse_query()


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


def kind_of(v):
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
    vk, lk = kind_of(value), kind_of(lit)
    if lk == "null":
        if op == "=":
            return vk == "null"
        if op == "!=":
            return vk in ("bool", "number", "string")
        return False
    if vk != lk or vk in ("null", "complex"):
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
    if tag == "PRED":
        _, field, op, lit = expr
        return compare(resolve(record, field), op, lit)
    if tag == "AND":
        return evaluate(expr[1], record) and evaluate(expr[2], record)
    return evaluate(expr[1], record) or evaluate(expr[2], record)


def _reject_constant(name):
    raise ValueError(f"Invalid JSON constant {name}")


def read_records(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.read().split("\n")
    except FileNotFoundError:
        raise LogQLError("IO_ERROR", f"Log file not found: {path}")
    except UnicodeDecodeError:
        raise LogQLError("IO_ERROR", f"Log file is not valid UTF-8: {path}")
    except OSError as e:
        raise LogQLError("IO_ERROR", f"Cannot read log file {path}: {e.strerror or e}")
    records = []
    for lineno, line in enumerate(lines, 1):
        if line.strip() == "":
            continue
        try:
            obj = json.loads(line, parse_constant=_reject_constant)
        except ValueError as e:
            raise LogQLError("INVALID_JSON", f"Invalid JSON on line {lineno}: {e}", line=lineno)
        if not isinstance(obj, dict):
            raise LogQLError("INVALID_JSON", f"Line {lineno} is not a JSON object", line=lineno)
        records.append(obj)
    return records


def run(log_file, query):
    select, where = parse_query(query)
    records = read_records(log_file)
    out = []
    for rec in records:
        if where is not None and not evaluate(where, rec):
            continue
        if select is None:
            out.append(rec)
        else:
            out.append({".".join(f): resolve(rec, f) for f in select})
    return out


# ---------------------------------------------------------------- CLI

class _ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise LogQLError("USAGE_ERROR", message)


def main(argv=None):
    ap = _ArgParser(prog="logql.py", add_help=True)
    ap.add_argument("--log-file", required=True)
    ap.add_argument("--query", required=True)
    ap.add_argument("--output")
    try:
        args = ap.parse_args(argv)
        result = run(args.log_file, args.query)
        text = json.dumps(result, ensure_ascii=False)
        if args.output:
            try:
                with open(args.output, "w", encoding="utf-8") as fh:
                    fh.write(text + "\n")
            except OSError as e:
                raise LogQLError("IO_ERROR",
                                 f"Cannot write output file {args.output}: {e.strerror or e}")
        else:
            sys.stdout.buffer.write((text + "\n").encode("utf-8"))
            sys.stdout.flush()
    except LogQLError as e:
        fail(e)
    except RecursionError:
        fail(LogQLError("PARSE_ERROR", "Query is too deeply nested"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
