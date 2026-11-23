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

KEYWORDS = {"SELECT", "FROM", "WHERE", "AND", "OR", "TRUE", "FALSE", "NULL", "AS", "GROUP", "BY"}
AGG_FUNCS = {"COUNT": "COUNT", "SUM": "SUM", "AVG": "AVG", "AVERAGE": "AVG",
             "MIN": "MIN", "MAX": "MAX", "UNIQUE": "UNIQUE"}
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
        if t.kind != "IDENT":
            self.error("expected source alias")
        from_alias = self.advance().value
        where = None
        if self.is_kw("WHERE"):
            self.advance()
            where = self.parse_or()
        conflates = []
        while self.is_word("CONFLATE"):
            conflates.append(self.parse_conflate())
        group_by = None
        if self.is_kw("GROUP"):
            self.advance()
            self.expect_kw("BY")
            group_by = [self.parse_field_ref()]
            while self.is_punct(","):
                self.advance()
                group_by.append(self.parse_field_ref())
        if self.peek().kind != "EOF":
            self.error("unexpected token")
        validate(select, group_by)
        return Query(select, from_alias, where, conflates, group_by)

    def is_word(self, w):
        t = self.peek()
        return t.kind == "IDENT" and t.value.upper() == w

    def expect_word(self, w):
        if not self.is_word(w):
            self.error(f"expected {w}")
        return self.advance()

    def parse_conflate(self):
        self.expect_word("CONFLATE")
        flavor = "INNER"
        if self.is_word("INTERSECTING"):
            self.advance()
        elif self.is_word("PRESERVING"):
            self.advance()
            for w, f in (("LEFT", "LEFT"), ("RIGHT", "RIGHT"), ("BOTH", "BOTH")):
                if self.is_word(w):
                    self.advance()
                    flavor = f
                    break
            else:
                self.error("expected LEFT, RIGHT or BOTH after PRESERVING")
        t = self.peek()
        if t.kind != "IDENT" or t.value.upper() == "UPON":
            self.error("expected source alias")
        alias = self.advance().value
        self.expect_word("UPON")
        conjuncts = [self.parse_join_conjunct()]
        while self.is_kw("AND"):
            self.advance()
            conjuncts.append(self.parse_join_conjunct())
        return {"flavor": flavor, "alias": alias, "on": conjuncts}

    def parse_join_conjunct(self):
        left = self.parse_field_ref()
        t = self.peek()
        if t.kind != "OP" or t.value != "=":
            self.error("expected '=' in UPON predicate")
        self.advance()
        right = self.parse_field_ref()
        return left, right

    def parse_select_list(self):
        if self.is_punct("*"):
            self.advance()
            if self.is_punct(","):
                self.error("'*' cannot be combined with other select items")
            return None
        items = [self.parse_select_item()]
        while self.is_punct(","):
            self.advance()
            items.append(self.parse_select_item())
        return items

    def parse_select_item(self):
        t = self.peek()
        if t.kind == "PUNCT" and t.value == "*":
            self.error("'*' cannot be combined with other select items")
        nxt = self.tokens[self.i + 1] if self.i + 1 < len(self.tokens) else None
        nxt2 = self.tokens[self.i + 2] if self.i + 2 < len(self.tokens) else None
        if (t.kind == "IDENT" and nxt is not None and nxt.kind == "PUNCT" and nxt.value == "."
                and nxt2 is not None and nxt2.kind == "PUNCT" and nxt2.value == "*"):
            self.advance()
            self.advance()
            self.advance()
            return {"kind": "star", "alias": t.value, "path": None, "key": None}
        if t.kind == "IDENT" and nxt is not None and nxt.kind == "PUNCT" and nxt.value == "(":
            func = AGG_FUNCS.get(t.value.upper())
            if func is None:
                fail("ParseError", f"unknown function {t.value!r} at position {t.pos}")
            self.advance()
            self.advance()
            if self.is_punct("*"):
                if func != "COUNT":
                    self.error(f"{func}(*) is not supported")
                self.advance()
                arg = None
            else:
                arg = self.parse_field_ref()
            self.expect_punct(")")
            name = f"{func}({'*' if arg is None else '.'.join(arg)})"
            item = {"kind": "agg", "func": func, "path": arg, "key": name}
        else:
            path = self.parse_field_ref()
            item = {"kind": "field", "path": path, "key": ".".join(path)}
        if self.is_kw("AS"):
            self.advance()
            t = self.peek()
            if t.kind != "IDENT":
                self.error("expected alias identifier after AS")
            item["key"] = self.advance().value
        return item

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


# ---------------------------------------------------------------- validation

class Query:
    def __init__(self, select, from_alias, where, conflates, group_by):
        self.select = select
        self.from_alias = from_alias
        self.where = where
        self.conflates = conflates
        self.group_by = group_by


def where_fields(node):
    if node is None:
        return
    if node[0] in ("AND", "OR"):
        yield from where_fields(node[1])
        yield from where_fields(node[2])
    else:
        yield node[1]


def validate_query(q, sources):
    aliases = [q.from_alias] + [c["alias"] for c in q.conflates]
    for al in aliases:
        if al not in sources:
            fail("SemanticError", f"unknown source alias {al!r}")
    if len(set(aliases)) != len(aliases):
        fail("SemanticError", "a source alias may appear only once in a query")
    for it in q.select or []:
        if it["kind"] == "star" and it["alias"] not in aliases:
            fail("SemanticError", f"unknown source alias {it['alias']!r} in select list")
    if not q.conflates:
        return
    if q.select is None:
        fail("SemanticError", "SELECT * is not allowed with CONFLATE")
    known = set(aliases)

    def check(path):
        if len(path) < 2 or path[0] not in known:
            fail("SemanticError", f"field reference {'.'.join(path)!r} must be qualified "
                                  "with a source alias")

    for it in q.select:
        if it["path"] is not None:
            check(it["path"])
    for g in q.group_by or []:
        check(g)
    for f in where_fields(q.where):
        check(f)
    seen = {q.from_alias}
    for c in q.conflates:
        for left, right in c["on"]:
            check(left)
            check(right)
            sides = {left[0], right[0]}
            if len(sides) != 2 or c["alias"] not in sides or not (sides - {c["alias"]}) <= seen:
                fail("SemanticError", "each UPON conjunct must compare the conflated alias "
                                      "with a previously introduced alias")
        seen.add(c["alias"])


def validate(select, group_by):
    has_agg = select is not None and any(it["kind"] == "agg" for it in select)
    if select is None:
        if group_by is not None:
            fail("SemanticError", "SELECT * cannot be used with GROUP BY")
        return
    if any(it["kind"] == "star" for it in select) and (has_agg or group_by is not None):
        fail("SemanticError", "alias.* cannot be combined with aggregates or GROUP BY")
    seen = set()
    for it in select:
        if it["kind"] == "star":
            continue
        if it["key"] in seen:
            fail("SemanticError", f"duplicate output key in select list: {it['key']}")
        seen.add(it["key"])
    if group_by is not None:
        gseen = set()
        for g in group_by:
            if g in gseen:
                fail("SemanticError", f"duplicate GROUP BY field: {'.'.join(g)}")
            gseen.add(g)
        for it in select:
            if it["kind"] == "field" and it["path"] not in gseen:
                fail("SemanticError",
                     f"field {'.'.join(it['path'])} must appear in GROUP BY or be aggregated")
    elif has_agg:
        for it in select:
            if it["kind"] == "field":
                fail("SemanticError",
                     f"field {'.'.join(it['path'])} must appear in GROUP BY or be aggregated")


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


# ---------------------------------------------------------------- aggregation

def canon(v):
    """Hashable canonical form implementing deep JSON value equality."""
    if v is None:
        return ("z",)
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("n", v)
    if isinstance(v, str):
        return ("s", v)
    if isinstance(v, list):
        return ("l", tuple(canon(x) for x in v))
    if isinstance(v, dict):
        return ("d", frozenset((k, canon(x)) for k, x in v.items()))
    return ("o", repr(v))


def group_value(v):
    if isinstance(v, (dict, list)):
        return None
    return v


class Agg:
    def __init__(self, func):
        self.func = func
        self.count = 0
        self.total = 0
        self.num_min = self.num_max = None
        self.str_min = self.str_max = None
        self.uniq_seen = set()
        self.uniq = []

    def add(self, value, present):
        f = self.func
        if f == "COUNT":
            if present and value is not None:
                self.count += 1
        elif f in ("SUM", "AVG"):
            if _is_number(value):
                self.count += 1
                self.total += value
        elif f in ("MIN", "MAX"):
            if _is_number(value):
                if self.num_min is None or value < self.num_min:
                    self.num_min = value
                if self.num_max is None or value > self.num_max:
                    self.num_max = value
            elif isinstance(value, str):
                if self.str_min is None or value < self.str_min:
                    self.str_min = value
                if self.str_max is None or value > self.str_max:
                    self.str_max = value
        elif f == "UNIQUE":
            c = canon(value)
            if c not in self.uniq_seen:
                self.uniq_seen.add(c)
                self.uniq.append(value)

    def add_row(self):
        self.count += 1

    def result(self):
        f = self.func
        if f == "COUNT":
            return self.count
        if f == "SUM":
            return self.total if self.count else None
        if f == "AVG":
            return self.total / self.count if self.count else None
        if f == "MIN":
            return self.num_min if self.num_min is not None else self.str_min
        if f == "MAX":
            return self.num_max if self.num_max is not None else self.str_max
        return self.uniq


_MISSING = object()


def resolve_present(record, path):
    cur = record
    for part in path:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return _MISSING
    return cur


def aggregate(records, select, group_by):
    groups = {}
    order = []

    def new_group(key_values):
        g = {"keys": key_values, "aggs": [Agg(it["func"]) if it["kind"] == "agg" else None
                                          for it in select]}
        return g

    if group_by is None:
        g = new_group({})
        groups[()] = g
        order.append(g)
    for rec in records:
        if group_by is None:
            g = groups[()]
        else:
            vals = [group_value(resolve(rec, p)) for p in group_by]
            hkey = tuple(canon(v) for v in vals)
            g = groups.get(hkey)
            if g is None:
                g = new_group(dict(zip(group_by, vals)))
                groups[hkey] = g
                order.append(g)
        for it, agg in zip(select, g["aggs"]):
            if agg is None:
                continue
            if it["path"] is None:
                agg.add_row()
            else:
                v = resolve_present(rec, it["path"])
                if v is _MISSING:
                    agg.add(None, False)
                else:
                    agg.add(v, True)
    rows = []
    for g in order:
        row = {}
        for it, agg in zip(select, g["aggs"]):
            if agg is None:
                row[it["key"]] = g["keys"][it["path"]]
            else:
                row[it["key"]] = agg.result()
        rows.append(row)
    return rows


# ---------------------------------------------------------------- conflation

def join_matches(row, rec, alias, conjuncts):
    for left, right in conjuncts:
        lv = rec if left[0] == alias else row.get(left[0])
        rv = rec if right[0] == alias else row.get(right[0])
        if canon(resolve(lv, left[1:])) != canon(resolve(rv, right[1:])):
            return False
    return True


def conflate(q, data):
    rows = [{q.from_alias: rec} for rec in data[q.from_alias]]
    present = [q.from_alias]
    for c in q.conflates:
        alias = c["alias"]
        right = data[alias]
        out = []
        left_matched = [False] * len(rows)
        right_matched = [False] * len(right)
        flavor = c["flavor"]

        def emit(li, ri):
            merged = dict(rows[li])
            merged[alias] = right[ri]
            out.append(merged)
            left_matched[li] = True
            right_matched[ri] = True

        if flavor == "BOTH":
            # Matched pairs grouped by conflate row (file order), anchors in file order.
            for ri, rec in enumerate(right):
                for li, row in enumerate(rows):
                    if join_matches(row, rec, alias, c["on"]):
                        emit(li, ri)
        else:
            for li, row in enumerate(rows):
                hit = False
                for ri, rec in enumerate(right):
                    if join_matches(row, rec, alias, c["on"]):
                        emit(li, ri)
                        hit = True
                if flavor == "LEFT" and not hit:
                    # Unmatched anchor rows keep their anchor position.
                    merged = dict(row)
                    merged[alias] = None
                    out.append(merged)
        if flavor == "BOTH":
            for li, row in enumerate(rows):
                if not left_matched[li]:
                    merged = dict(row)
                    merged[alias] = None
                    out.append(merged)
        if c["flavor"] in ("RIGHT", "BOTH"):
            for ri, rec in enumerate(right):
                if not right_matched[ri]:
                    merged = {al: None for al in present}
                    merged[alias] = rec
                    out.append(merged)
        rows = out
        present.append(alias)
    return rows


def project(records, select, data, alias_rec):
    star_keys = {}
    keys = []
    for it in select:
        if it["kind"] == "star":
            if it["alias"] not in star_keys:
                ks = {}
                for rec in data[it["alias"]]:
                    for k in rec:
                        ks.setdefault(k, None)
                star_keys[it["alias"]] = list(ks)
            keys.extend(f"{it['alias']}.{k}" for k in star_keys[it["alias"]])
        else:
            keys.append(it["key"])
    seen = set()
    for k in keys:
        if k in seen:
            fail("SemanticError", f"duplicate output key '{k}'")
        seen.add(k)
    rows = []
    for row in records:
        out = {}
        for it in select:
            if it["kind"] == "star":
                rec = alias_rec(row, it["alias"])
                for k in star_keys[it["alias"]]:
                    out[f"{it['alias']}.{k}"] = rec.get(k) if isinstance(rec, dict) else None
            else:
                out[it["key"]] = resolve(row, it["path"])
        rows.append(out)
    return rows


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


def bind_source(sources, alias, path):
    if alias in sources and sources[alias] != path:
        fail("SemanticError", f"alias {alias!r} is bound to multiple paths")
    sources[alias] = path


def parse_args(argv):
    opts = {}
    sources = {}
    names = {"--log-file": "log_file", "--query": "query", "--output": "output",
             "--source": "source"}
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
        if key == "--source":
            alias, sep, path = val.partition("=")
            if not sep or not alias or not path:
                fail("UsageError", f"invalid --source value {val!r}, expected <alias>=<path>")
            if not (_is_ident_start(alias[0]) and all(_is_ident_char(c) for c in alias)):
                fail("UsageError", f"invalid source alias {alias!r}")
            bind_source(sources, alias, path)
        elif key == "--log-file":
            bind_source(sources, "logs", val)
        else:
            opts[names[key]] = val
        i += 1
    if "query" not in opts:
        fail("UsageError", "missing required argument --query")
    if not sources:
        fail("UsageError", "missing required argument --log-file or --source")
    opts["sources"] = sources
    return opts


def run(argv):
    opts = parse_args(argv)
    q = Parser(opts["query"]).parse_query()
    validate_query(q, opts["sources"])
    data = {}
    for al in [q.from_alias] + [c["alias"] for c in q.conflates]:
        data[al] = read_records(opts["sources"][al])
    select, where, group_by = q.select, q.where, q.group_by
    star_data = dict(data)
    if q.conflates:
        if where is not None and all(f[0] == q.from_alias for f in where_fields(where)):
            # WHERE belongs to the anchor (it precedes CONFLATE in the grammar):
            # filter anchor rows before conflation so outer joins still
            # preserve the other side's rows.
            data[q.from_alias] = [rec for rec in data[q.from_alias]
                                  if evaluate(where, {q.from_alias: rec})]
            where = None
        records = conflate(q, data)

        def alias_rec(row, alias):
            return row.get(alias)
    else:
        records = data[q.from_alias]

        def alias_rec(row, alias):
            return row
    if where is not None:
        records = [rec for rec in records if evaluate(where, rec)]
    if select is None:
        rows = records
    elif group_by is not None or any(it["kind"] == "agg" for it in select):
        rows = aggregate(records, select, group_by)
    else:
        rows = project(records, select, star_data, alias_rec)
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


ERROR_CODES = {
    "ParseError": "E_PARSE",
    "SemanticError": "E_SEMANTIC",
    "UsageError": "E_USAGE",
    "IOError": "E_IO",
    "InputError": "E_INPUT",
}


def main():
    try:
        run(sys.argv[1:])
    except LogQLError as e:
        err = {"error": {"type": e.kind, "code": ERROR_CODES.get(e.kind, "E_UNKNOWN"),
                         "message": e.message}}
        sys.stderr.buffer.write(json.dumps(err, ensure_ascii=False).encode("utf-8") + b"\n")
        sys.stderr.flush()
        return 1
    except RecursionError:
        err = {"error": {"type": "ParseError", "code": "E_PARSE", "message": "query nesting too deep"}}
        sys.stderr.buffer.write(json.dumps(err).encode("utf-8") + b"\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
