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

KEYWORDS = {
    "SELECT", "FROM", "WHERE", "AND", "OR", "TRUE", "FALSE", "NULL", "AS", "GROUP", "BY",
}
AGG_FUNCS = {"COUNT", "SUM", "AVG", "AVERAGE", "MIN", "MAX", "UNIQUE"}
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
    def __init__(self, select, where, group_by=None):
        # select: None for '*', else list of items:
        #   ("field", path, key) or ("agg", func, path_or_None, key)
        self.select = select
        self.where = where
        self.group_by = group_by  # None or list of path tuples

    @property
    def is_aggregate(self):
        return self.select is not None and any(it[0] == "agg" for it in self.select)


def semantic_error(message, pos=None):
    if pos is None:
        return LogQLError("SemanticError", message)
    return LogQLError("SemanticError", message, position=pos)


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
        group_by = None
        group_pos = None
        if self.is_kw("GROUP"):
            group_pos = self.advance().pos
            self.expect_kw("BY")
            group_by = []
            seen = set()
            while True:
                tok = self.peek()
                path = self.parse_field_ref()
                if path in seen:
                    raise semantic_error(
                        f"duplicate field in GROUP BY: {'.'.join(path)}", tok.pos
                    )
                seen.add(path)
                group_by.append(path)
                if self.is_punct(","):
                    self.advance()
                    continue
                break
        if self.peek().kind != "EOF":
            self.fail("end of query")
        query = Query(select, where, group_by)
        validate(query, group_pos)
        return query

    def parse_select_list(self):
        if self.is_punct("*"):
            self.advance()
            return None
        items = []
        seen = set()
        while True:
            tok = self.peek()
            item = self.parse_select_item()
            key = item[-1]
            if key in seen:
                raise semantic_error(f"duplicate output key in select list: {key}", tok.pos)
            seen.add(key)
            items.append(item)
            if self.is_punct(","):
                self.advance()
                continue
            break
        return items

    def parse_select_item(self):
        tok = self.peek()
        nxt = self.tokens[self.i + 1] if self.i + 1 < len(self.tokens) else None
        if tok.kind == "IDENT" and nxt is not None and nxt.kind == "PUNCT" and nxt.value == "(":
            func = tok.value.upper()
            if func not in AGG_FUNCS:
                raise parse_error(f"unknown aggregate function {tok.value!r}", tok.pos)
            if func == "AVERAGE":
                func = "AVG"
            self.advance()
            self.advance()
            if self.is_punct("*"):
                if func != "COUNT":
                    raise parse_error(f"{func}(*) is not allowed", self.peek().pos)
                self.advance()
                path = None
            else:
                path = self.parse_field_ref()
            self.expect_punct(")")
            default = f"{func}({'*' if path is None else '.'.join(path)})"
            return ("agg", func, path, self.parse_alias(default))
        path = self.parse_field_ref()
        return ("field", path, self.parse_alias(".".join(path)))

    def parse_alias(self, default):
        if not self.is_kw("AS"):
            return default
        self.advance()
        tok = self.peek()
        if tok.kind != "IDENT":
            self.fail("alias identifier")
        self.advance()
        return tok.value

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


def validate(query, group_pos=None):
    """Semantic checks that need the whole query."""
    if query.select is None:
        if query.group_by is not None:
            raise semantic_error("SELECT * cannot be used with GROUP BY", group_pos)
        return
    if not query.is_aggregate and query.group_by is None:
        return
    grouped = set(query.group_by or ())
    for it in query.select:
        if it[0] == "field" and it[1] not in grouped:
            raise semantic_error(
                f"field {'.'.join(it[1])} must appear in GROUP BY or be aggregated"
            )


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


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def group_key(v):
    """Hashable, type-distinct key for a scalar group value (complex -> null)."""
    if v is None or isinstance(v, (dict, list)):
        return ("z",)
    if isinstance(v, bool):
        return ("b", v)
    if _is_number(v):
        return ("n", v)
    return ("s", v)


def deep_key(v):
    """Hashable key implementing deep JSON value equality."""
    if v is None:
        return ("z",)
    if isinstance(v, bool):
        return ("b", v)
    if _is_number(v):
        return ("n", v)
    if isinstance(v, str):
        return ("s", v)
    if isinstance(v, list):
        return ("a", tuple(deep_key(x) for x in v))
    return ("o", frozenset((k, deep_key(x)) for k, x in v.items()))


class Agg:
    __slots__ = ("func", "count", "total", "nmin", "nmax", "smin", "smax", "seen", "values")

    def __init__(self, func):
        self.func = func
        self.count = 0
        self.total = 0
        self.nmin = self.nmax = self.smin = self.smax = None
        self.seen = set()
        self.values = []

    def add(self, v):
        f = self.func
        if f == "COUNT":
            if v is not None:
                self.count += 1
        elif f in ("SUM", "AVG"):
            if _is_number(v):
                self.count += 1
                self.total += v
        elif f in ("MIN", "MAX"):
            if _is_number(v):
                if self.nmin is None or v < self.nmin:
                    self.nmin = v
                if self.nmax is None or v > self.nmax:
                    self.nmax = v
            elif isinstance(v, str):
                if self.smin is None or v < self.smin:
                    self.smin = v
                if self.smax is None or v > self.smax:
                    self.smax = v
        elif f == "UNIQUE":
            k = deep_key(v)
            if k not in self.seen:
                self.seen.add(k)
                self.values.append(v)

    def result(self):
        f = self.func
        if f == "COUNT":
            return self.count
        if f == "SUM":
            return self.total if self.count else None
        if f == "AVG":
            return self.total / self.count if self.count else None
        if f == "MIN":
            return self.nmin if self.nmin is not None else self.smin
        if f == "MAX":
            return self.nmax if self.nmax is not None else self.smax
        return self.values


def execute_grouped(query, records):
    group_by = query.group_by or []
    gb_index = {p: i for i, p in enumerate(group_by)}
    items = query.select
    groups = {}  # key tuple -> (group values, list of Agg or None)
    for rec in records:
        vals = []
        for p in group_by:
            v = resolve(rec, p)
            vals.append(None if isinstance(v, (dict, list)) else v)
        key = tuple(group_key(v) for v in vals)
        entry = groups.get(key)
        if entry is None:
            entry = (vals, [Agg(it[1]) if it[0] == "agg" else None for it in items])
            groups[key] = entry
        for it, agg in zip(items, entry[1]):
            if agg is not None:
                if it[2] is None:  # COUNT(*)
                    agg.count += 1
                else:
                    agg.add(resolve(rec, it[2]))
    if not groups and not group_by:
        groups[()] = ([], [Agg(it[1]) if it[0] == "agg" else None for it in items])
    out = []
    for vals, aggs in groups.values():
        row = {}
        for it, agg in zip(items, aggs):
            if agg is None:
                row[it[2]] = vals[gb_index[it[1]]]
            else:
                row[it[3]] = agg.result()
        out.append(row)
    return out


def execute(query, log_path):
    records = (
        rec
        for rec in iter_records(log_path)
        if query.where is None or evaluate(query.where, rec)
    )
    if query.is_aggregate or query.group_by is not None:
        return execute_grouped(query, records)
    out = []
    for rec in records:
        if query.select is None:
            out.append(rec)
        else:
            out.append({it[2]: resolve(rec, it[1]) for it in query.select})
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
