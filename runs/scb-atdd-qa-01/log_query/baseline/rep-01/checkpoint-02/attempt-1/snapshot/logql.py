#!/usr/bin/env python3
"""LogQL: tiny SQL-like queries (filtering, GROUP BY, aggregates) over NDJSON logs."""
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

KEYWORDS = {"SELECT", "FROM", "WHERE", "AND", "OR", "TRUE", "FALSE", "NULL", "AS", "GROUP", "BY"}
AGG_FUNCS = {"COUNT", "SUM", "AVERAGE", "AVG", "MIN", "MAX", "UNIQUE"}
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
        group_by = None
        t = self.peek()
        if t.kind == "KW" and t.value == "GROUP":
            self.advance()
            self.expect_kw("BY")
            group_by = [self.parse_field_ref()]
            while self.peek().kind == "COMMA":
                self.advance()
                group_by.append(self.parse_field_ref())
        if self.peek().kind != "EOF":
            self.error("end of query")
        return select, where, group_by

    def parse_select_list(self):
        if self.peek().kind == "STAR" and self.toks[self.i + 1].kind != "COMMA":
            self.advance()
            return None
        items = []
        star_tok = None
        while True:
            if self.peek().kind == "STAR":
                star_tok = star_tok or self.peek()
                self.advance()
            else:
                items.append(self.parse_select_item())
            if self.peek().kind != "COMMA":
                break
            self.advance()
        if star_tok is not None:
            if any(it["agg"] for it in items):
                raise LogQLError("E_SEMANTIC", "SELECT * cannot be combined with aggregate functions")
            raise LogQLError("PARSE_ERROR",
                             f"'*' cannot be combined with other select items at position {star_tok.pos}",
                             position=star_tok.pos)
        return items

    def parse_select_item(self):
        t = self.peek()
        if t.kind == "IDENT" and self.toks[self.i + 1].kind == "LPAREN":
            fname = t.value.upper()
            if fname not in AGG_FUNCS:
                raise LogQLError("PARSE_ERROR", f"Unknown function '{t.value}' at position {t.pos}",
                                 position=t.pos)
            self.advance()
            self.advance()  # (
            if fname == "AVERAGE":
                fname = "AVG"
            if self.peek().kind == "STAR":
                if fname != "COUNT":
                    self.error("field name")
                self.advance()
                arg = None
                arg_text = "*"
            else:
                arg = self.parse_field_ref()
                arg_text = ".".join(arg)
            if self.peek().kind != "RPAREN":
                self.error("')'")
            self.advance()
            item = {"agg": fname, "field": arg, "name": f"{fname}({arg_text})"}
        else:
            field = self.parse_field_ref()
            item = {"agg": None, "field": field, "name": ".".join(field)}
        t = self.peek()
        if t.kind == "KW" and t.value == "AS":
            self.advance()
            t = self.peek()
            if t.kind != "IDENT":
                self.error("alias name")
            item["name"] = self.advance().value
        return item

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


def validate(select, group_by):
    has_agg = select is not None and any(it["agg"] for it in select)
    if group_by is not None:
        seen = set()
        for g in group_by:
            if g in seen:
                raise LogQLError("E_SEMANTIC",
                                 f"Duplicate field in GROUP BY: '{'.'.join(g)}'")
            seen.add(g)
    if select is None:
        if group_by is not None:
            raise LogQLError("E_SEMANTIC", "SELECT * cannot be used with GROUP BY")
        return False
    names = set()
    for it in select:
        if it["name"] in names:
            raise LogQLError("E_SEMANTIC", f"Duplicate output key in select list: '{it['name']}'")
        names.add(it["name"])
    if has_agg or group_by is not None:
        gset = set(group_by or [])
        for it in select:
            if it["agg"] is None and it["field"] not in gset:
                raise LogQLError("E_SEMANTIC",
                                 f"Field '{'.'.join(it['field'])}' must appear in GROUP BY "
                                 "or be used in an aggregate function")
        return True
    return False


def group_key(v):
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("n", v)
    if isinstance(v, str):
        return ("s", v)
    return ("z",)  # null, arrays, objects


def canon(v):
    if v is None:
        return ("z",)
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("n", v)
    if isinstance(v, str):
        return ("s", v)
    if isinstance(v, list):
        return ("a", tuple(canon(x) for x in v))
    return ("o", frozenset((k, canon(x)) for k, x in v.items()))


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


class Agg:
    __slots__ = ("func", "field", "count", "sum", "nnum", "num", "str", "uniq", "useen")

    def __init__(self, func, field):
        self.func = func
        self.field = field
        self.count = 0
        self.sum = 0
        self.nnum = 0
        self.num = None
        self.str = None
        self.uniq = []
        self.useen = set()

    def add(self, rec):
        f = self.func
        if f == "COUNT":
            if self.field is None:
                self.count += 1
            elif resolve(rec, self.field) is not None:
                self.count += 1
            return
        v = resolve(rec, self.field)
        if f in ("SUM", "AVG"):
            if is_number(v):
                self.sum += v
                self.nnum += 1
        elif f == "MIN" or f == "MAX":
            if is_number(v):
                if self.num is None or (v < self.num if f == "MIN" else v > self.num):
                    self.num = v
            elif isinstance(v, str) and self.num is None:
                if self.str is None or (v < self.str if f == "MIN" else v > self.str):
                    self.str = v
        elif f == "UNIQUE":
            k = canon(v)
            if k not in self.useen:
                self.useen.add(k)
                self.uniq.append(v)

    def result(self):
        f = self.func
        if f == "COUNT":
            return self.count
        if f == "SUM":
            return self.sum if self.nnum else None
        if f == "AVG":
            return self.sum / self.nnum if self.nnum else None
        if f in ("MIN", "MAX"):
            return self.num if self.num is not None else self.str
        return self.uniq


def run(log_file, query):
    select, where, group_by = parse_query(query)
    grouped = validate(select, group_by)
    records = read_records(log_file)
    out = []
    if not grouped:
        for rec in records:
            if where is not None and not evaluate(where, rec):
                continue
            if select is None:
                out.append(rec)
            else:
                out.append({it["name"]: resolve(rec, it["field"]) for it in select})
        return out

    gfields = group_by or []
    groups = {}
    order = []

    def new_group(gvals):
        return (gvals, [Agg(it["agg"], it["field"]) if it["agg"] else None for it in select])

    if not gfields:
        g = new_group({})
        groups[()] = g
        order.append(g)
    for rec in records:
        if where is not None and not evaluate(where, rec):
            continue
        vals = []
        key = []
        for gf in gfields:
            v = resolve(rec, gf)
            if isinstance(v, (list, dict)):
                v = None
            vals.append(v)
            key.append(group_key(v))
        key = tuple(key)
        g = groups.get(key)
        if g is None:
            g = new_group(dict(zip(gfields, vals)))
            groups[key] = g
            order.append(g)
        for a in g[1]:
            if a is not None:
                a.add(rec)
    for gvals, aggs in order:
        row = {}
        for it, a in zip(select, aggs):
            row[it["name"]] = a.result() if a is not None else gvals[it["field"]]
        out.append(row)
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
