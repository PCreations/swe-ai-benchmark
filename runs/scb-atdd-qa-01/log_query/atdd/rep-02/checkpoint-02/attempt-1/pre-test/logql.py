#!/usr/bin/env python3
"""LogQL: query NDJSON logs with a tiny SQL-like language."""
import argparse
import json
import re
import sys

KEYWORDS = {"SELECT", "FROM", "WHERE", "AND", "OR", "TRUE", "FALSE", "NULL"}
OPS = ("!=", "<=", ">=", "=", "<", ">")


class LogQLError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------- lexer

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUMBER_RE = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")


class Token:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind  # KW, IDENT, NUMBER, STRING, OP, PUNCT, EOF
        self.value = value
        self.pos = pos

    def __repr__(self):
        return f"{self.kind}({self.value!r})@{self.pos}"


def tokenize(text):
    tokens = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
            continue
        if c in "(),.*":
            tokens.append(Token("PUNCT", c, i))
            i += 1
            continue
        if c in "!<>=":
            for op in OPS:
                if text.startswith(op, i):
                    tokens.append(Token("OP", op, i))
                    i += len(op)
                    break
            else:
                raise LogQLError("LEX_ERROR", f"unexpected character {c!r} at position {i}")
            continue
        if c == '"':
            start = i
            i += 1
            buf = []
            while True:
                if i >= n:
                    raise LogQLError("LEX_ERROR", f"unterminated string starting at position {start}")
                ch = text[i]
                if ch == '"':
                    i += 1
                    break
                if ch == "\\":
                    if i + 1 < n and text[i + 1] in '"\\':
                        buf.append(text[i + 1])
                        i += 2
                        continue
                    raise LogQLError("LEX_ERROR", f"invalid escape sequence at position {i}")
                buf.append(ch)
                i += 1
            tokens.append(Token("STRING", "".join(buf), start))
            continue
        if c == "-" or c.isdigit():
            m = _NUMBER_RE.match(text, i)
            if not m:
                raise LogQLError("LEX_ERROR", f"invalid number at position {i}")
            end = m.end()
            if end < n and (text[end].isalnum() or text[end] in "_."):
                raise LogQLError("LEX_ERROR", f"invalid number at position {i}")
            s = m.group(0)
            value = float(s) if "." in s else int(s)
            tokens.append(Token("NUMBER", value, i))
            i = end
            continue
        m = _IDENT_RE.match(text, i)
        if m:
            word = m.group(0)
            if word.upper() in KEYWORDS:
                tokens.append(Token("KW", word.upper(), i))
            else:
                tokens.append(Token("IDENT", word, i))
            i = m.end()
            continue
        raise LogQLError("LEX_ERROR", f"unexpected character {c!r} at position {i}")
    tokens.append(Token("EOF", None, n))
    return tokens


# ---------------------------------------------------------------- parser

class Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0

    def peek(self):
        return self.tokens[self.i]

    def next(self):
        tok = self.tokens[self.i]
        self.i += 1
        return tok

    def check(self, kind, value=None):
        tok = self.peek()
        return tok.kind == kind and (value is None or tok.value == value)

    def expect(self, kind, value=None, what=None):
        tok = self.peek()
        if not self.check(kind, value):
            desc = what or (value if value is not None else kind)
            found = "end of query" if tok.kind == "EOF" else repr(tok.value)
            raise LogQLError("PARSE_ERROR", f"expected {desc} at position {tok.pos}, found {found}")
        return self.next()

    def parse_query(self):
        self.expect("KW", "SELECT")
        select = self.parse_select_list()
        self.expect("KW", "FROM")
        tbl = self.expect("IDENT", what="table name")
        if tbl.value != "logs":
            raise LogQLError("PARSE_ERROR", f"unknown table {tbl.value!r}; only 'logs' is supported")
        where = None
        if self.check("KW", "WHERE"):
            self.next()
            where = self.parse_or()
        self.expect("EOF", what="end of query")
        return select, where

    def parse_select_list(self):
        if self.check("PUNCT", "*"):
            self.next()
            return None
        fields = [self.parse_field_ref()]
        while self.check("PUNCT", ","):
            self.next()
            fields.append(self.parse_field_ref())
        seen = set()
        for f in fields:
            key = ".".join(f)
            if key in seen:
                raise LogQLError("PARSE_ERROR", f"duplicate field in select list: {key}")
            seen.add(key)
        return fields

    def parse_field_ref(self):
        parts = [self.expect("IDENT", what="field name").value]
        while self.check("PUNCT", "."):
            self.next()
            parts.append(self.expect("IDENT", what="field name").value)
        return tuple(parts)

    def parse_or(self):
        node = self.parse_and()
        while self.check("KW", "OR"):
            self.next()
            node = ("or", node, self.parse_and())
        return node

    def parse_and(self):
        node = self.parse_primary()
        while self.check("KW", "AND"):
            self.next()
            node = ("and", node, self.parse_primary())
        return node

    def parse_primary(self):
        if self.check("PUNCT", "("):
            self.next()
            node = self.parse_or()
            self.expect("PUNCT", ")")
            return node
        field = self.parse_field_ref()
        op = self.expect("OP", what="comparison operator").value
        return ("cmp", field, op, self.parse_literal())

    def parse_literal(self):
        tok = self.peek()
        if tok.kind in ("NUMBER", "STRING"):
            self.next()
            return tok.value
        if tok.kind == "KW" and tok.value in ("TRUE", "FALSE", "NULL"):
            self.next()
            return {"TRUE": True, "FALSE": False, "NULL": None}[tok.value]
        found = "end of query" if tok.kind == "EOF" else repr(tok.value)
        raise LogQLError("PARSE_ERROR", f"expected literal at position {tok.pos}, found {found}")


def parse_query(text):
    return Parser(tokenize(text)).parse_query()


# ---------------------------------------------------------------- evaluation

def resolve(record, path):
    cur = record
    for part in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _kind(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    return "complex"


def compare(value, op, literal):
    vk, lk = _kind(value), _kind(literal)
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
            return value == literal
        if op == "!=":
            return value != literal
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
    if kind == "and":
        return evaluate(node[1], record) and evaluate(node[2], record)
    if kind == "or":
        return evaluate(node[1], record) or evaluate(node[2], record)
    _, field, op, literal = node
    return compare(resolve(record, field), op, literal)


# ---------------------------------------------------------------- I/O

def read_records(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except FileNotFoundError:
        raise LogQLError("IO_ERROR", f"log file not found: {path}")
    except (OSError, UnicodeDecodeError) as exc:
        raise LogQLError("IO_ERROR", f"cannot read log file {path}: {exc}")
    records = []
    for lineno, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError as exc:
            raise LogQLError("INVALID_JSON", f"line {lineno}: invalid JSON: {exc.msg}")
        if not isinstance(rec, dict):
            raise LogQLError("INVALID_JSON", f"line {lineno}: record is not a JSON object")
        records.append(rec)
    return records


def run(log_file, query):
    select, where = parse_query(query)
    out = []
    for rec in read_records(log_file):
        if where is not None and not evaluate(where, rec):
            continue
        if select is None:
            out.append(rec)
        else:
            out.append({".".join(f): resolve(rec, f) for f in select})
    return out


class _ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise LogQLError("USAGE_ERROR", message)


def emit_error(err):
    sys.stderr.write(json.dumps({"error": {"code": err.code, "message": err.message}}) + "\n")


def main(argv=None):
    parser = _ArgParser(prog="logql.py", add_help=True)
    parser.add_argument("--log-file", required=True)
    parser.add_argument("--query", required=True)
    parser.add_argument("--output")
    try:
        args = parser.parse_args(argv)
        result = run(args.log_file, args.query)
        payload = json.dumps(result, ensure_ascii=False)
        if args.output:
            try:
                with open(args.output, "w", encoding="utf-8") as fh:
                    fh.write(payload + "\n")
            except OSError as exc:
                raise LogQLError("IO_ERROR", f"cannot write output file: {exc}")
        else:
            sys.stdout.buffer.write((payload + "\n").encode("utf-8"))
            sys.stdout.flush()
    except LogQLError as err:
        emit_error(err)
        return 1
    except RecursionError:
        emit_error(LogQLError("PARSE_ERROR", "query is too deeply nested"))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
