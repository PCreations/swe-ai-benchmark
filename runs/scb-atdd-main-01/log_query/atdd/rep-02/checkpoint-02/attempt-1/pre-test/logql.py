#!/usr/bin/env python3
"""LogQL Part 1: query NDJSON logs with a tiny SQL-like language."""
import argparse
import json
import re
import sys


class LogQLError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# ------------------------------------------------------------------ lexer

KEYWORDS = {"SELECT", "FROM", "WHERE", "AND", "OR", "TRUE", "FALSE", "NULL"}
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
NUMBER_RE = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
OPS = ("<=", ">=", "!=", "=", "<", ">")


class Token:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind  # KW, IDENT, NUMBER, STRING, OP, LPAREN, RPAREN, COMMA, DOT, STAR, EOF
        self.value = value
        self.pos = pos

    def __repr__(self):
        return f"Token({self.kind},{self.value!r})"


def tokenize(src):
    tokens = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c.isspace():
            i += 1
            continue
        if c == '"':
            start = i
            i += 1
            buf = []
            while True:
                if i >= n:
                    raise LogQLError("PARSE_ERROR", f"unterminated string at position {start}")
                ch = src[i]
                if ch == "\\":
                    if i + 1 < n and src[i + 1] in ('"', "\\"):
                        buf.append(src[i + 1])
                        i += 2
                        continue
                    raise LogQLError("PARSE_ERROR", f"invalid escape sequence at position {i}")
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
                raise LogQLError("PARSE_ERROR", f"invalid number at position {i}")
            end = m.end()
            # Reject trailing characters that would make this an invalid number
            if end < n and (src[end].isalnum() or src[end] in "._"):
                raise LogQLError("PARSE_ERROR", f"invalid number at position {i}")
            text = m.group(0)
            value = float(text) if "." in text else int(text)
            tokens.append(Token("NUMBER", value, i))
            i = end
            continue
        if c.isalpha() or c == "_":
            m = IDENT_RE.match(src, i)
            word = m.group(0)
            if word.upper() in KEYWORDS:
                tokens.append(Token("KW", word.upper(), i))
            else:
                tokens.append(Token("IDENT", word, i))
            i = m.end()
            continue
        matched = False
        for op in OPS:
            if src.startswith(op, i):
                tokens.append(Token("OP", op, i))
                i += len(op)
                matched = True
                break
        if matched:
            continue
        simple = {"(": "LPAREN", ")": "RPAREN", ",": "COMMA", ".": "DOT", "*": "STAR"}
        if c in simple:
            tokens.append(Token(simple[c], c, i))
            i += 1
            continue
        raise LogQLError("PARSE_ERROR", f"unexpected character {c!r} at position {i}")
    tokens.append(Token("EOF", None, n))
    return tokens


# ------------------------------------------------------------------ parser


class Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0

    def peek(self):
        return self.tokens[self.i]

    def advance(self):
        tok = self.tokens[self.i]
        self.i += 1
        return tok

    def fail(self, expected):
        tok = self.peek()
        got = "end of query" if tok.kind == "EOF" else repr(tok.value)
        raise LogQLError("PARSE_ERROR", f"expected {expected} but found {got} at position {tok.pos}")

    def expect_kw(self, kw):
        tok = self.peek()
        if tok.kind == "KW" and tok.value == kw:
            return self.advance()
        self.fail(kw)

    def is_kw(self, kw):
        tok = self.peek()
        return tok.kind == "KW" and tok.value == kw

    def parse_query(self):
        self.expect_kw("SELECT")
        select = self.parse_select_list()
        self.expect_kw("FROM")
        tok = self.peek()
        if tok.kind != "IDENT" or tok.value != "logs":
            if tok.kind in ("IDENT", "KW"):
                raise LogQLError("UNKNOWN_TABLE", f"unknown table {tok.value!r}; only 'logs' is supported")
            self.fail("table name 'logs'")
        self.advance()
        where = None
        if self.is_kw("WHERE"):
            self.advance()
            where = self.parse_or()
        if self.peek().kind != "EOF":
            self.fail("end of query")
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
            if f in seen:
                raise LogQLError("DUPLICATE_FIELD", f"duplicate field in select list: {'.'.join(f)}")
            seen.add(f)
        return fields

    def parse_field_ref(self):
        tok = self.peek()
        if tok.kind != "IDENT":
            self.fail("field reference")
        parts = [self.advance().value]
        while self.peek().kind == "DOT":
            self.advance()
            tok = self.peek()
            if tok.kind != "IDENT":
                self.fail("identifier after '.'")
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
        if self.peek().kind == "LPAREN":
            self.advance()
            node = self.parse_or()
            if self.peek().kind != "RPAREN":
                self.fail("')'")
            self.advance()
            return node
        field = self.parse_field_ref()
        tok = self.peek()
        if tok.kind != "OP":
            self.fail("comparison operator")
        op = self.advance().value
        lit = self.parse_literal()
        return ("CMP", field, op, lit)

    def parse_literal(self):
        tok = self.peek()
        if tok.kind in ("NUMBER", "STRING"):
            self.advance()
            return tok.value
        if tok.kind == "KW" and tok.value in ("TRUE", "FALSE", "NULL"):
            self.advance()
            return {"TRUE": True, "FALSE": False, "NULL": None}[tok.value]
        self.fail("literal")


def parse_query(sql):
    return Parser(tokenize(sql)).parse_query()


# ------------------------------------------------------------------ evaluation

_MISSING = None


def resolve(record, path):
    cur = record
    for part in path:
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


def _type_of(v):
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
    vt, lt = _type_of(value), _type_of(lit)
    if lt == "null":
        if op == "=":
            return vt == "null"
        if op == "!=":
            return vt in ("bool", "number", "string")
        return False
    if vt != lt:
        return False
    if vt == "bool":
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


def evaluate(node, record):
    kind = node[0]
    if kind == "AND":
        return evaluate(node[1], record) and evaluate(node[2], record)
    if kind == "OR":
        return evaluate(node[1], record) or evaluate(node[2], record)
    _, field, op, lit = node
    return compare(resolve(record, field), op, lit)


# ------------------------------------------------------------------ IO


def read_records(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = fh.read()
    except FileNotFoundError:
        raise LogQLError("FILE_NOT_FOUND", f"log file not found: {path}")
    except UnicodeDecodeError as e:
        raise LogQLError("INVALID_ENCODING", f"log file is not valid UTF-8: {e}")
    except OSError as e:
        raise LogQLError("IO_ERROR", f"cannot read log file: {e}")
    records = []
    for lineno, line in enumerate(data.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError as e:
            raise LogQLError("INVALID_JSON", f"invalid JSON on line {lineno}: {e}")
        if not isinstance(obj, dict):
            raise LogQLError("INVALID_JSON", f"line {lineno} is not a JSON object")
        records.append(obj)
    return records


def run(log_file, sql):
    select, where = parse_query(sql)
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


def emit_error(code, message):
    sys.stderr.write(json.dumps({"error": {"code": code, "message": message}}, ensure_ascii=False) + "\n")


class _ArgParser(argparse.ArgumentParser):
    def error(self, message):
        emit_error("INVALID_ARGUMENTS", message)
        sys.exit(2)


def main(argv=None):
    parser = _ArgParser(prog="logql.py", add_help=True)
    parser.add_argument("--log-file", required=True)
    parser.add_argument("--query", required=True)
    parser.add_argument("--output")
    args = parser.parse_args(argv)
    try:
        result = run(args.log_file, args.query)
    except LogQLError as e:
        emit_error(e.code, e.message)
        return 1
    except RecursionError:
        emit_error("PARSE_ERROR", "query is too deeply nested")
        return 1
    text = json.dumps(result, ensure_ascii=False)
    if args.output:
        try:
            with open(args.output, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
        except OSError as e:
            emit_error("IO_ERROR", f"cannot write output file: {e}")
            return 1
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
