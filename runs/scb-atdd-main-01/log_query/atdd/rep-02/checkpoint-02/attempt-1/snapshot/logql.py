#!/usr/bin/env python3
"""LogQL: query NDJSON logs with a tiny SQL-like language."""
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

KEYWORDS = {"SELECT", "FROM", "WHERE", "AND", "OR", "TRUE", "FALSE", "NULL", "AS", "GROUP", "BY"}
AGG_FUNCS = {"COUNT": "COUNT", "SUM": "SUM", "AVG": "AVG", "AVERAGE": "AVG", "MIN": "MIN", "MAX": "MAX", "UNIQUE": "UNIQUE"}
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
        group_by = None
        if self.is_kw("GROUP"):
            self.advance()
            self.expect_kw("BY")
            group_by = [self.parse_field_ref()]
            while self.peek().kind == "COMMA":
                self.advance()
                group_by.append(self.parse_field_ref())
        if self.peek().kind != "EOF":
            self.fail("end of query")
        return select, where, group_by

    def parse_select_list(self):
        if self.peek().kind == "STAR":
            self.advance()
            return None
        items = [self.parse_select_item()]
        while self.peek().kind == "COMMA":
            self.advance()
            items.append(self.parse_select_item())
        return items

    def parse_select_item(self):
        tok = self.peek()
        nxt = self.tokens[self.i + 1] if self.i + 1 < len(self.tokens) else None
        if tok.kind == "IDENT" and nxt is not None and nxt.kind == "LPAREN":
            fname = tok.value.upper()
            if fname not in AGG_FUNCS:
                raise LogQLError("PARSE_ERROR", f"unknown function {tok.value!r} at position {tok.pos}")
            func = AGG_FUNCS[fname]
            self.advance()
            self.advance()
            if self.peek().kind == "STAR":
                if func != "COUNT":
                    self.fail("field reference")
                self.advance()
                arg = None
                arg_text = "*"
            else:
                arg = self.parse_field_ref()
                arg_text = ".".join(arg)
            if self.peek().kind != "RPAREN":
                self.fail("')'")
            self.advance()
            item = {"kind": "agg", "func": func, "arg": arg, "name": f"{func}({arg_text})"}
        else:
            field = self.parse_field_ref()
            item = {"kind": "field", "field": field, "name": ".".join(field)}
        if self.is_kw("AS"):
            self.advance()
            tok = self.peek()
            if tok.kind != "IDENT":
                self.fail("alias identifier")
            item["name"] = self.advance().value
        return item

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


def _group_key(v):
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("n", v)
    if isinstance(v, str):
        return ("s", v)
    return ("z", None)  # null, arrays and objects all group as null


def _group_value(v):
    return v if v is None or isinstance(v, (bool, int, float, str)) else None


def _deep_key(v):
    """Hashable key implementing deep JSON equality (object key order ignored)."""
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("n", v)
    if isinstance(v, str):
        return ("s", v)
    if v is None:
        return ("z",)
    if isinstance(v, list):
        return ("a", tuple(_deep_key(x) for x in v))
    if isinstance(v, dict):
        return ("o", frozenset((k, _deep_key(x)) for k, x in v.items()))
    return ("?", repr(v))


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


class _Acc:
    __slots__ = ("func", "arg", "count", "total", "nmin", "nmax", "smin", "smax", "seen", "uniq")

    def __init__(self, func, arg):
        self.func = func
        self.arg = arg
        self.count = 0
        self.total = 0
        self.nmin = self.nmax = self.smin = self.smax = None
        self.seen = set()
        self.uniq = []

    def add(self, rec):
        func = self.func
        if func == "COUNT":
            if self.arg is None or resolve(rec, self.arg) is not None:
                self.count += 1
            return
        v = resolve(rec, self.arg)
        if func in ("SUM", "AVG"):
            if _is_num(v):
                self.total += v
                self.count += 1
        elif func in ("MIN", "MAX"):
            if _is_num(v):
                if self.nmin is None or v < self.nmin:
                    self.nmin = v
                if self.nmax is None or v > self.nmax:
                    self.nmax = v
            elif isinstance(v, str):
                if self.smin is None or v < self.smin:
                    self.smin = v
                if self.smax is None or v > self.smax:
                    self.smax = v
        elif func == "UNIQUE":
            k = _deep_key(v)
            if k not in self.seen:
                self.seen.add(k)
                self.uniq.append(v)

    def result(self):
        func = self.func
        if func == "COUNT":
            return self.count
        if func == "SUM":
            return self.total if self.count else None
        if func == "AVG":
            return self.total / self.count if self.count else None
        if func == "MIN":
            return self.nmin if self.nmin is not None else self.smin
        if func == "MAX":
            return self.nmax if self.nmax is not None else self.smax
        return self.uniq


def validate(select, group_by):
    """Semantic checks. Returns True when the query is an aggregation/grouping query."""
    if group_by is not None:
        seen = set()
        for g in group_by:
            if g in seen:
                raise LogQLError("E_SEMANTIC", f"duplicate GROUP BY field: {'.'.join(g)}")
            seen.add(g)
    if select is None:
        if group_by is not None:
            raise LogQLError("E_SEMANTIC", "SELECT * cannot be used with GROUP BY")
        return False
    names = set()
    for it in select:
        if it["name"] in names:
            raise LogQLError("E_SEMANTIC", f"duplicate output key: {it['name']}")
        names.add(it["name"])
    has_agg = any(it["kind"] == "agg" for it in select)
    if has_agg or group_by is not None:
        gset = set(group_by or [])
        for it in select:
            if it["kind"] == "field" and it["field"] not in gset:
                raise LogQLError(
                    "E_SEMANTIC",
                    f"field {'.'.join(it['field'])} must appear in GROUP BY or be used in an aggregate",
                )
        return True
    return False


def _new_accs(select):
    return [_Acc(it["func"], it["arg"]) if it["kind"] == "agg" else None for it in select]


def run(log_file, sql):
    select, where, group_by = parse_query(sql)
    grouped = validate(select, group_by)
    records = read_records(log_file)
    if not grouped:
        out = []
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
    if not gfields:
        groups[()] = ({}, _new_accs(select))  # global aggregation: always one row
    for rec in records:
        if where is not None and not evaluate(where, rec):
            continue
        vals = [resolve(rec, g) for g in gfields]
        key = tuple(_group_key(v) for v in vals)
        entry = groups.get(key)
        if entry is None:
            entry = ({g: _group_value(v) for g, v in zip(gfields, vals)}, _new_accs(select))
            groups[key] = entry  # dict preserves first-encountered order
        for acc in entry[1]:
            if acc is not None:
                acc.add(rec)
    out = []
    for gvals, accs in groups.values():
        row = {}
        for it, acc in zip(select, accs):
            row[it["name"]] = acc.result() if acc is not None else gvals[it["field"]]
        out.append(row)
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
