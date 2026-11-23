#!/usr/bin/env python3
"""LogQL: query NDJSON logs with a tiny SQL-like language."""
import argparse
import json
import re
import sys

AGG_FUNCS = {
    "COUNT": "COUNT", "SUM": "SUM", "AVG": "AVG", "AVERAGE": "AVG",
    "MIN": "MIN", "MAX": "MAX", "UNIQUE": "UNIQUE",
}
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

    def check_word(self, word):
        tok = self.peek()
        return tok.kind == "IDENT" and tok.value.upper() == word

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
        group_by = None
        if self.check_word("GROUP"):
            self.next()
            if not self.check_word("BY"):
                self.expect("KW", "BY")
            self.next()
            group_by = [self.parse_field_ref()]
            while self.check("PUNCT", ","):
                self.next()
                group_by.append(self.parse_field_ref())
        self.expect("EOF", what="end of query")
        return validate(select, where, group_by)

    def parse_select_list(self):
        if self.check("PUNCT", "*"):
            self.next()
            items = [None]
        else:
            items = [self.parse_select_item()]
        while self.check("PUNCT", ","):
            self.next()
            if self.check("PUNCT", "*"):
                self.next()
                items.append(None)
            else:
                items.append(self.parse_select_item())
        return items

    def parse_select_item(self):
        tok = self.peek()
        nxt = self.tokens[min(self.i + 1, len(self.tokens) - 1)]
        if tok.kind == "IDENT" and nxt.kind == "PUNCT" and nxt.value == "(":
            name = tok.value.upper()
            if name not in AGG_FUNCS:
                raise LogQLError("PARSE_ERROR", f"unknown function {tok.value!r} at position {tok.pos}")
            func = AGG_FUNCS[name]
            self.next()
            self.next()
            if self.check("PUNCT", "*"):
                if func != "COUNT":
                    raise LogQLError("PARSE_ERROR", f"{func}(*) is not supported")
                self.next()
                arg, arg_text = None, "*"
            else:
                arg = self.parse_field_ref()
                arg_text = ".".join(arg)
            self.expect("PUNCT", ")")
            item = {"kind": "agg", "func": func, "arg": arg, "key": f"{func}({arg_text})"}
        else:
            path = self.parse_field_ref()
            item = {"kind": "field", "path": path, "key": ".".join(path)}
        if self.check_word("AS"):
            self.next()
            item["key"] = self.expect("IDENT", what="alias").value
        return item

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
    q = parse_query(query)
    records = read_records(log_file)
    if where := q["where"]:
        records = [r for r in records if evaluate(where, r)]
    if not q["aggregate"]:
        if q["select"] is None:
            return records
        return [{it["key"]: resolve(r, it["path"]) for it in q["select"]} for r in records]

    items = q["select"]
    group_by = q["group_by"]
    groups = {}
    if group_by is None:
        groups[()] = ([], [_new_state(it) for it in items if it["kind"] == "agg"])
    for rec in records:
        if group_by is None:
            gk = ()
            vals = []
        else:
            vals = [_group_value(resolve(rec, p)) for p in group_by]
            gk = tuple(_canon(v) for v in vals)
        entry = groups.get(gk)
        if entry is None:
            entry = groups[gk] = (vals, [_new_state(it) for it in items if it["kind"] == "agg"])
        states = entry[1]
        j = 0
        for it in items:
            if it["kind"] == "agg":
                _update(it, states[j], rec)
                j += 1

    out = []
    gindex = {p: i for i, p in enumerate(group_by or [])}
    for vals, states in groups.values():
        row = {}
        j = 0
        for it in items:
            if it["kind"] == "agg":
                row[it["key"]] = _finish(it, states[j])
                j += 1
            else:
                row[it["key"]] = vals[gindex[it["path"]]]
        out.append(row)
    return out


# ---------------------------------------------------------------- aggregation

def validate(select, where, group_by):
    if select == [None]:
        select = None
    elif select is not None and None in select:
        raise LogQLError("PARSE_ERROR", "'*' cannot be combined with other select items")
    aggregate = select is not None and any(it["kind"] == "agg" for it in select)
    if group_by is not None:
        seen = set()
        for p in group_by:
            if p in seen:
                raise LogQLError("E_SEMANTIC", f"duplicate GROUP BY field: {'.'.join(p)}")
            seen.add(p)
        if select is None:
            raise LogQLError("E_SEMANTIC", "SELECT * cannot be used with GROUP BY")
        aggregate = True
    if select is not None:
        keys = set()
        for it in select:
            if it["key"] in keys:
                raise LogQLError("E_SEMANTIC", f"duplicate output key: {it['key']}")
            keys.add(it["key"])
    if aggregate:
        gset = set(group_by or [])
        for it in select:
            if it["kind"] == "field" and it["path"] not in gset:
                raise LogQLError(
                    "E_SEMANTIC",
                    f"field {'.'.join(it['path'])} must appear in GROUP BY or be aggregated",
                )
    return {"select": select, "where": where, "group_by": group_by, "aggregate": aggregate}


def _group_value(v):
    return None if isinstance(v, (dict, list)) else v


def _canon(v):
    """Hashable canonical form with JSON-type-aware deep equality."""
    if v is None:
        return ("z",)
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("n", v)
    if isinstance(v, str):
        return ("s", v)
    if isinstance(v, list):
        return ("a", tuple(_canon(x) for x in v))
    if isinstance(v, dict):
        return ("o", tuple(sorted((k, _canon(x)) for k, x in v.items())))
    return ("?", repr(v))


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _new_state(it):
    f = it["func"]
    if f == "COUNT":
        return [0]
    if f in ("SUM", "AVG"):
        return [0, 0]  # total, count
    if f in ("MIN", "MAX"):
        return [None, None]  # best number, best string
    return [set(), []]  # UNIQUE: seen, values


def _update(it, st, rec):
    f = it["func"]
    if f == "COUNT":
        if it["arg"] is None or resolve(rec, it["arg"]) is not None:
            st[0] += 1
        return
    v = resolve(rec, it["arg"])
    if f in ("SUM", "AVG"):
        if _is_num(v):
            st[0] += v
            st[1] += 1
    elif f in ("MIN", "MAX"):
        better = (lambda a, b: a < b) if f == "MIN" else (lambda a, b: a > b)
        if _is_num(v):
            if st[0] is None or better(v, st[0]):
                st[0] = v
        elif isinstance(v, str):
            if st[1] is None or better(v, st[1]):
                st[1] = v
    else:
        c = _canon(v)
        if c not in st[0]:
            st[0].add(c)
            st[1].append(v)


def _finish(it, st):
    f = it["func"]
    if f == "COUNT":
        return st[0]
    if f == "SUM":
        return st[0] if st[1] else None
    if f == "AVG":
        return st[0] / st[1] if st[1] else None
    if f in ("MIN", "MAX"):
        return st[0] if st[0] is not None else st[1]
    return st[1]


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
