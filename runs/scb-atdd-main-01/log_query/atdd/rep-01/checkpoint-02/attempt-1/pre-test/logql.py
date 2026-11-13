#!/usr/bin/env python3
"""LogQL: query NDJSON logs with a tiny SQL-like language."""

import argparse
import json
import sys


class LogQLError(Exception):
    def __init__(self, kind, message, **extra):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.extra = extra

    def to_json(self):
        err = {"type": self.kind, "message": self.message}
        err.update(self.extra)
        return {"error": err}


# ---------------------------------------------------------------- lexer

KEYWORDS = {"SELECT", "FROM", "WHERE", "AND", "OR", "TRUE", "FALSE", "NULL"}
OPERATORS = ("<=", ">=", "!=", "=", "<", ">")


class Token:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind  # KW, IDENT, NUMBER, STRING, OP, PUNCT, EOF
        self.value = value
        self.pos = pos

    def __repr__(self):
        return f"Token({self.kind}, {self.value!r}, {self.pos})"


def _is_ident_start(c):
    return c == "_" or ("A" <= c <= "Z") or ("a" <= c <= "z")


def _is_ident_char(c):
    return _is_ident_start(c) or ("0" <= c <= "9")


def _is_digit(c):
    return "0" <= c <= "9"


def parse_error(message, pos):
    return LogQLError("ParseError", message, position=pos)


def tokenize(src):
    tokens = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c.isspace():
            i += 1
            continue
        start = i
        if _is_ident_start(c):
            while i < n and _is_ident_char(src[i]):
                i += 1
            word = src[start:i]
            if word.upper() in KEYWORDS:
                tokens.append(Token("KW", word.upper(), start))
            else:
                tokens.append(Token("IDENT", word, start))
            continue
        if c == "-" or _is_digit(c):
            j = i
            if src[j] == "-":
                j += 1
            if j >= n or not _is_digit(src[j]):
                raise parse_error("invalid number literal", start)
            if src[j] == "0":
                j += 1
            else:
                while j < n and _is_digit(src[j]):
                    j += 1
            is_float = False
            if j < n and src[j] == ".":
                j += 1
                if j >= n or not _is_digit(src[j]):
                    raise parse_error("invalid number literal", start)
                while j < n and _is_digit(src[j]):
                    j += 1
                is_float = True
            if j < n and (_is_ident_char(src[j]) or src[j] == "."):
                raise parse_error("invalid number literal", start)
            text = src[start:j]
            value = float(text) if is_float else int(text)
            tokens.append(Token("NUMBER", value, start))
            i = j
            continue
        if c == '"':
            j = i + 1
            buf = []
            while True:
                if j >= n:
                    raise parse_error("unterminated string literal", start)
                ch = src[j]
                if ch == "\\":
                    if j + 1 >= n:
                        raise parse_error("unterminated string literal", start)
                    nxt = src[j + 1]
                    if nxt in ('"', "\\"):
                        buf.append(nxt)
                        j += 2
                        continue
                    raise parse_error(f"invalid escape sequence '\\{nxt}'", j)
                if ch == '"':
                    j += 1
                    break
                buf.append(ch)
                j += 1
            tokens.append(Token("STRING", "".join(buf), start))
            i = j
            continue
        matched = False
        for op in OPERATORS:
            if src.startswith(op, i):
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
        raise parse_error(f"unexpected character {c!r}", start)
    tokens.append(Token("EOF", None, n))
    return tokens


# ---------------------------------------------------------------- parser
#
# AST:
#   ("pred", path_tuple, op, literal)
#   ("and", left, right)
#   ("or", left, right)


class Query:
    def __init__(self, select, where):
        self.select = select  # None for '*', else list of path tuples
        self.where = where


class Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0

    def peek(self):
        return self.tokens[self.i]

    def advance(self):
        tok = self.tokens[self.i]
        if tok.kind != "EOF":
            self.i += 1
        return tok

    def describe(self, tok):
        if tok.kind == "EOF":
            return "end of query"
        if tok.kind == "STRING":
            return f"string {json.dumps(tok.value)}"
        return repr(str(tok.value))

    def fail(self, expected):
        tok = self.peek()
        raise parse_error(f"expected {expected}, got {self.describe(tok)}", tok.pos)

    def is_kw(self, kw):
        tok = self.peek()
        return tok.kind == "KW" and tok.value == kw

    def is_punct(self, p):
        tok = self.peek()
        return tok.kind == "PUNCT" and tok.value == p

    def expect_kw(self, kw):
        if not self.is_kw(kw):
            self.fail(kw)
        return self.advance()

    def expect_punct(self, p):
        if not self.is_punct(p):
            self.fail(f"'{p}'")
        return self.advance()

    def parse_query(self):
        self.expect_kw("SELECT")
        select = self.parse_select_list()
        self.expect_kw("FROM")
        tok = self.peek()
        if tok.kind != "IDENT" or tok.value != "logs":
            self.fail("table name 'logs'")
        self.advance()
        where = None
        if self.is_kw("WHERE"):
            self.advance()
            where = self.parse_or()
        if self.peek().kind != "EOF":
            self.fail("end of query")
        return Query(select, where)

    def parse_select_list(self):
        if self.is_punct("*"):
            self.advance()
            return None
        fields = []
        seen = set()
        while True:
            tok = self.peek()
            path = self.parse_field_ref()
            if path in seen:
                raise LogQLError(
                    "SemanticError",
                    f"duplicate field in select list: {'.'.join(path)}",
                    position=tok.pos,
                )
            seen.add(path)
            fields.append(path)
            if self.is_punct(","):
                self.advance()
                continue
            break
        return fields

    def parse_field_ref(self):
        tok = self.peek()
        if tok.kind != "IDENT":
            self.fail("field reference")
        parts = [self.advance().value]
        while self.is_punct("."):
            self.advance()
            tok = self.peek()
            if tok.kind != "IDENT":
                self.fail("identifier after '.'")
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
            self.expect_punct(")")
            return expr
        return self.parse_predicate()

    def parse_predicate(self):
        path = self.parse_field_ref()
        tok = self.peek()
        if tok.kind != "OP":
            self.fail("comparison operator")
        op = self.advance().value
        lit = self.parse_literal()
        return ("pred", path, op, lit)

    def parse_literal(self):
        tok = self.peek()
        if tok.kind in ("NUMBER", "STRING"):
            self.advance()
            return tok.value
        if tok.kind == "KW" and tok.value in ("TRUE", "FALSE", "NULL"):
            self.advance()
            return {"TRUE": True, "FALSE": False, "NULL": None}[tok.value]
        self.fail("literal")


def parse_query(src):
    return Parser(tokenize(src)).parse_query()


# ---------------------------------------------------------------- evaluation

_MISSING = None


def resolve(record, path):
    cur = record
    for part in path:
        if isinstance(cur, dict):
            cur = cur.get(part, _MISSING)
        else:
            return None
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


def compare(value, op, lit):
    vk, lk = _kind(value), _kind(lit)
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
    kind = expr[0]
    if kind == "pred":
        _, path, op, lit = expr
        return compare(resolve(record, path), op, lit)
    if kind == "and":
        return evaluate(expr[1], record) and evaluate(expr[2], record)
    if kind == "or":
        return evaluate(expr[1], record) or evaluate(expr[2], record)
    raise AssertionError(f"unknown node {kind}")


def _reject_constant(name):
    raise ValueError(f"non-standard JSON constant {name}")


def iter_records(path):
    try:
        f = open(path, "r", encoding="utf-8")
    except FileNotFoundError:
        raise LogQLError("IOError", f"log file not found: {path}")
    except OSError as e:
        raise LogQLError("IOError", f"cannot open log file: {path}: {e.strerror}")
    with f:
        lineno = 0
        try:
            for line in f:
                lineno += 1
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line, parse_constant=_reject_constant)
                except (json.JSONDecodeError, ValueError) as e:
                    msg = getattr(e, "msg", str(e))
                    raise LogQLError(
                        "InputError", f"invalid JSON on line {lineno}: {msg}", line=lineno
                    )
                if not isinstance(rec, dict):
                    raise LogQLError(
                        "InputError", f"line {lineno} is not a JSON object", line=lineno
                    )
                yield rec
        except UnicodeDecodeError:
            raise LogQLError("InputError", f"invalid UTF-8 on line {lineno + 1}", line=lineno + 1)


def execute(query, log_path):
    out = []
    for rec in iter_records(log_path):
        if query.where is not None and not evaluate(query.where, rec):
            continue
        if query.select is None:
            out.append(rec)
        else:
            out.append({".".join(p): resolve(rec, p) for p in query.select})
    return out


# ---------------------------------------------------------------- CLI


class _ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise LogQLError("UsageError", message)


def emit_error(err):
    sys.stderr.write(json.dumps(err.to_json(), ensure_ascii=False) + "\n")
    sys.stderr.flush()


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    parser = _ArgParser(prog="logql.py", add_help=True)
    parser.add_argument("--log-file", required=True)
    parser.add_argument("--query", required=True)
    parser.add_argument("--output")
    try:
        args = parser.parse_args(argv)
        query = parse_query(args.query)
        result = execute(query, args.log_file)
        text = json.dumps(result, ensure_ascii=False)
        if args.output:
            try:
                with open(args.output, "w", encoding="utf-8") as f:
                    f.write(text)
                    f.write("\n")
            except OSError as e:
                raise LogQLError("IOError", f"cannot write output file: {args.output}: {e.strerror}")
        else:
            sys.stdout.write(text + "\n")
            sys.stdout.flush()
    except LogQLError as e:
        emit_error(e)
        return 1
    except RecursionError:
        emit_error(LogQLError("ParseError", "query nesting too deep"))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
