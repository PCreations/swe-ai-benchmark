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
        if c in "(),.*{}|":
            tokens.append(Token("PUNCT", c, i))
            i += 1
            continue
        if text.startswith(":=", i):
            tokens.append(Token("PUNCT", ":=", i))
            i += 2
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

JOIN_FLAVORS = {"LEFT": "left", "RIGHT": "right", "BOTH": "both"}


class Parser:
    def __init__(self, tokens, aliases=("logs",)):
        self.tokens = tokens
        self.i = 0
        self.aliases = set(aliases)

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
        if tbl.value not in self.aliases:
            raise LogQLError("PARSE_ERROR", f"unknown source alias {tbl.value!r}")
        where = None
        if self.check("KW", "WHERE"):
            self.next()
            where = self.parse_or()
        gloss = None
        if self.check_word("GLOSS"):
            gloss = self.parse_gloss()
        joins = []
        while self.check_word("CONFLATE"):
            joins.append(self.parse_conflate())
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
        return validate(select, where, group_by, tbl.value, joins, gloss)

    def parse_gloss(self):
        self.next()
        strict = False
        if self.check_word("STRICT"):
            self.next()
            strict = True
        self._expect_p("PUNCT", "{", "'{'")
        decls = [self.parse_canon_decl()]
        while self.check("PUNCT", ","):
            self.next()
            decls.append(self.parse_canon_decl())
        self._expect_p("PUNCT", "}", "'}'")
        return {"strict": strict, "decls": decls}

    def _expect_p(self, kind, value=None, what=None):
        try:
            return self.expect(kind, value, what)
        except LogQLError as err:
            raise LogQLError("E_PARSE", err.message)

    def parse_canon_decl(self):
        name = self._expect_p("IDENT", what="canonical label name").value
        self._expect_p("PUNCT", ":=", "':='")
        cands = [self._canon_source()]
        while self.check("PUNCT", "|"):
            self.next()
            cands.append(self._canon_source())
        default = None
        if self.check_word("DEFAULT"):
            self.next()
            try:
                default = self.parse_literal()
            except LogQLError as err:
                raise LogQLError("E_PARSE", err.message)
        return {"name": name, "cands": cands, "default": default}

    def _canon_source(self):
        try:
            path = self.parse_field_ref()
        except LogQLError as err:
            raise LogQLError("E_PARSE", err.message)
        if len(path) < 2:
            raise LogQLError("E_PARSE", f"GLOSS candidate {'.'.join(path)!r} must be alias-qualified")
        if path[0] == "CANON":
            raise LogQLError("E_PARSE", "GLOSS candidates cannot reference CANON labels")
        return path

    def parse_conflate(self):
        self.next()
        flavor = "inner"
        if self.check_word("INTERSECTING"):
            self.next()
        elif self.check_word("PRESERVING"):
            self.next()
            tok = self.peek()
            word = tok.value.upper() if tok.kind == "IDENT" else None
            if word not in JOIN_FLAVORS:
                found = "end of query" if tok.kind == "EOF" else repr(tok.value)
                raise LogQLError(
                    "PARSE_ERROR", f"expected LEFT, RIGHT or BOTH at position {tok.pos}, found {found}"
                )
            self.next()
            flavor = JOIN_FLAVORS[word]
        alias = self.expect("IDENT", what="source alias").value
        if alias not in self.aliases:
            raise LogQLError("PARSE_ERROR", f"unknown source alias {alias!r}")
        if not self.check_word("UPON"):
            self.expect("KW", "UPON")
        self.next()
        conds = [self.parse_join_conjunct()]
        while self.check("KW", "AND"):
            self.next()
            conds.append(self.parse_join_conjunct())
        return {"alias": alias, "flavor": flavor, "conds": conds}

    def parse_join_conjunct(self):
        left = self.parse_field_ref()
        self.expect("OP", "=", what="'='")
        right = self.parse_field_ref()
        return (left, right)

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
            if (tok.kind == "IDENT" and nxt.kind == "PUNCT" and nxt.value == "."
                    and self.tokens[min(self.i + 2, len(self.tokens) - 1)].kind == "PUNCT"
                    and self.tokens[min(self.i + 2, len(self.tokens) - 1)].value == "*"):
                if tok.value == "CANON":
                    raise LogQLError("E_PARSE", "CANON.* wildcard is not allowed")
                self.next()
                self.next()
                self.next()
                return {"kind": "star", "alias": tok.value}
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
        if parts[0] == "CANON" and len(parts) < 2:
            raise LogQLError("E_PARSE", "CANON reference requires a label name")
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


def parse_query(text, aliases=("logs",)):
    return Parser(tokenize(text), aliases).parse_query()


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


def evaluate(node, record, get=resolve):
    kind = node[0]
    if kind == "and":
        return evaluate(node[1], record, get) and evaluate(node[2], record, get)
    if kind == "or":
        return evaluate(node[1], record, get) or evaluate(node[2], record, get)
    _, field, op, literal = node
    return compare(get(record, field), op, literal)


def resolve_joined(row, path):
    return resolve(row.get(path[0]), path[1:])


def where_paths(node):
    if node is None:
        return
    if node[0] in ("and", "or"):
        yield from where_paths(node[1])
        yield from where_paths(node[2])
    else:
        yield node[1]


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


def _top_keys(records):
    keys = {}
    for r in records:
        for k in r:
            keys.setdefault(k, None)
    return list(keys)


def _make_getter(anchor, joined, gloss):
    decls = {d["name"]: d for d in (gloss or {}).get("decls", [])}
    strict = bool(gloss and gloss["strict"])

    def canon_value(row, name):
        d = decls[name]
        chosen = None
        found = False
        for c in d["cands"]:
            v = resolve_joined(row, c)
            if v is None:
                continue
            if not found:
                chosen, found = v, True
                if not strict:
                    break
            elif _canon(v) != _canon(chosen):
                raise LogQLError("E_RUNTIME", f"conflict in CANON.{name}")
        return chosen if found else d["default"]

    def get(row, path):
        if _is_canon(path):
            return resolve(canon_value(row, path[1]), path[2:])
        if not joined and not (len(path) > 1 and path[0] == anchor):
            return resolve(row.get(anchor), path)
        return resolve_joined(row, path)

    return get


def _join(rows, alias, right, flavor, conds, prior, get=None):
    """Join accumulated rows with `right`.

    Ordering (matches the specification's examples):
      inner/right: anchor order, then conflate order; right appends unmatched right rows.
      left: anchor order, unmatched anchor rows kept in place (null-extended).
      both: matched pairs ordered by conflate row, then anchor row; then unmatched
            left rows; then unmatched right rows.
    """
    get = get or resolve_joined

    def side(path, other):
        if _is_canon(path):
            if _is_canon(other):
                return None
            return "prior" if other[0] == alias else "right"
        return "right" if path[0] == alias else "prior"

    # Spec (Part 4, example 4): an INTERSECTING conflation whose UPON uses a CANON
    # label keeps unmatched anchor-side rows, null-extended.
    if flavor == "inner" and any(_is_canon(l) or _is_canon(r) for l, r in conds):
        flavor = "left"

    sided = []
    for l, r in conds:
        ls, rs = side(l, r), side(r, l)
        if ls is None:
            ls, rs = "prior", "right"
        sided.append((l, ls, r, rs))

    def match(row, rec):
        cand = dict(row)
        cand[alias] = rec
        views = {"prior": dict(row, **{alias: None}), "right": {alias: rec}}
        ok = all(
            _canon(get(views[ls], l)) == _canon(get(views[rs], r)) for l, ls, r, rs in sided
        )
        return cand if ok else None

    def null_left(rec):
        cand = {a: None for a in prior}
        cand[alias] = rec
        return cand

    out = []
    if flavor == "both":
        left_hit = [False] * len(rows)
        unmatched_right = []
        for rec in right:
            hit = False
            for i, row in enumerate(rows):
                cand = match(row, rec)
                if cand is not None:
                    out.append(cand)
                    left_hit[i] = hit = True
            if not hit:
                unmatched_right.append(rec)
        for i, row in enumerate(rows):
            if not left_hit[i]:
                out.append(dict(row, **{alias: None}))
        out.extend(null_left(rec) for rec in unmatched_right)
        return out
    right_hit = [False] * len(right)
    for row in rows:
        hit = False
        for j, rec in enumerate(right):
            cand = match(row, rec)
            if cand is not None:
                out.append(cand)
                right_hit[j] = hit = True
        if not hit and flavor == "left":
            out.append(dict(row, **{alias: None}))
    if flavor == "right":
        out.extend(null_left(rec) for j, rec in enumerate(right) if not right_hit[j])
    return out


def run(sources, query):
    q = parse_query(query, sources.keys())
    anchor = q["anchor"]
    data = {anchor: read_records(sources[anchor])}
    for j in q["joins"]:
        data.setdefault(j["alias"], read_records(sources[j["alias"]]))

    # expand alias.* items now that source keys are known
    if q["select"] is not None:
        items = []
        for it in q["select"]:
            if it["kind"] == "star":
                for k in _top_keys(data[it["alias"]]):
                    path = (it["alias"], k) if q["joins"] else (k,)
                    items.append({"kind": "field", "path": path, "key": f"{it['alias']}.{k}"})
            else:
                items.append(it)
        keys = set()
        for it in items:
            if it["key"] in keys:
                raise LogQLError("E_SEMANTIC", f"duplicate output key '{it['key']}'")
            keys.add(it["key"])
        q["select"] = items

    where = q["where"]
    gloss = q.get("gloss")
    if not q["joins"] and gloss is None:
        get = resolve
        records = data[anchor]
        if where:
            records = [r for r in records if evaluate(where, r)]
    else:
        get = _make_getter(anchor, bool(q["joins"]), gloss)
        anchor_only = all(_is_canon(p) or p[0] == anchor for p in where_paths(where))
        anchor_recs = data[anchor]
        if where and anchor_only:
            anchor_recs = [r for r in anchor_recs if evaluate(where, {anchor: r}, get)]
        records = [{anchor: r} for r in anchor_recs]
        prior = [anchor]
        for j in q["joins"]:
            records = _join(records, j["alias"], data[j["alias"]], j["flavor"], j["conds"], prior, get)
            prior.append(j["alias"])
        if where and not anchor_only:
            records = [r for r in records if evaluate(where, r, get)]
        if gloss is not None and gloss["strict"]:
            for r in records:
                for d in gloss["decls"]:
                    get(r, ("CANON", d["name"]))
        if q["select"] is None:
            if q["joins"]:
                raise LogQLError("E_SEMANTIC", "SELECT * is not allowed with CONFLATE")
            records = [r[anchor] for r in records]
            get = resolve

    if not q["aggregate"]:
        if q["select"] is None:
            return records
        return [{it["key"]: get(r, it["path"]) for it in q["select"]} for r in records]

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
            vals = [_group_value(get(rec, p)) for p in group_by]
            gk = tuple(_canon(v) for v in vals)
        entry = groups.get(gk)
        if entry is None:
            entry = groups[gk] = (vals, [_new_state(it) for it in items if it["kind"] == "agg"])
        states = entry[1]
        j = 0
        for it in items:
            if it["kind"] == "agg":
                _update(it, states[j], rec, get)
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

def _is_canon(path):
    return path[0] == "CANON" and len(path) >= 2


def _validate_gloss(select, where, group_by, anchor, joins, gloss):
    participating = {anchor} | {j["alias"] for j in joins}
    decls = {}
    for d in (gloss or {}).get("decls", []):
        if d["name"] in decls:
            raise LogQLError("E_SEMANTIC", f"CANON.{d['name']} is declared more than once")
        for c in d["cands"]:
            if c[0] not in participating:
                raise LogQLError(
                    "E_SEMANTIC", f"unknown alias {c[0]!r} in GLOSS candidate {'.'.join(c)}"
                )
        decls[d["name"]] = d

    def check(path):
        if _is_canon(path) and path[1] not in decls:
            raise LogQLError("E_SEMANTIC", f"undeclared canonical label CANON.{path[1]}")

    for it in select or []:
        if it["kind"] == "field":
            check(it["path"])
        elif it["kind"] == "agg" and it["arg"] is not None:
            check(it["arg"])
    for p in group_by or []:
        check(p)
    for j in joins:
        for l, r in j["conds"]:
            check(l)
            check(r)
    for p in where_paths(where):
        check(p)
        if _is_canon(p) and any(c[0] != anchor for c in decls[p[1]]["cands"]):
            raise LogQLError(
                "E_SEMANTIC",
                f"CANON.{p[1]} cannot be used in WHERE: not all candidates reference {anchor!r}",
            )


def validate(select, where, group_by, anchor="logs", joins=(), gloss=None):
    if select is not None and select != [None] and None not in select:
        _validate_gloss(select, where, group_by, anchor, joins, gloss)
    elif select == [None]:
        _validate_gloss(None, where, group_by, anchor, joins, gloss)
    if select == [None]:
        select = None
    elif select is not None and None in select:
        raise LogQLError("PARSE_ERROR", "'*' cannot be combined with other select items")
    if joins:
        if select is None:
            raise LogQLError("E_SEMANTIC", "SELECT * is not allowed with CONFLATE")
        _validate_joins(select, where, group_by, anchor, joins)
    elif select is not None:
        for it in select:
            if it["kind"] == "star" and it["alias"] != anchor:
                raise LogQLError("E_SEMANTIC", f"unknown alias {it['alias']!r} in {it['alias']}.*")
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
            if it["kind"] == "star":
                continue
            if it["key"] in keys:
                raise LogQLError("E_SEMANTIC", f"duplicate output key: {it['key']}")
            keys.add(it["key"])
    if aggregate:
        gset = set(group_by or [])
        for it in select:
            if it["kind"] == "star":
                raise LogQLError("E_SEMANTIC", f"{it['alias']}.* cannot be used with aggregation")
            if it["kind"] == "field" and it["path"] not in gset:
                raise LogQLError(
                    "E_SEMANTIC",
                    f"field {'.'.join(it['path'])} must appear in GROUP BY or be aggregated",
                )
    return {"select": select, "where": where, "group_by": group_by, "aggregate": aggregate,
            "anchor": anchor, "joins": list(joins), "gloss": gloss}


def _validate_joins(select, where, group_by, anchor, joins):
    participating = {anchor}
    for j in joins:
        if j["alias"] in participating:
            raise LogQLError("E_SEMANTIC", f"alias {j['alias']!r} is already part of the query")
        participating.add(j["alias"])
        for l, r in j["conds"]:
            for p in (l, r):
                _check_qualified(p, participating)
            if not _is_canon(l) and not _is_canon(r) and l[0] == r[0]:
                raise LogQLError("E_SEMANTIC", "UPON sides must reference two different aliases")

    for it in select:
        if it["kind"] == "star":
            if it["alias"] not in participating:
                raise LogQLError("E_SEMANTIC", f"unknown alias {it['alias']!r} in {it['alias']}.*")
        elif it["kind"] == "field":
            _check_qualified(it["path"], participating)
        elif it["arg"] is not None:
            _check_qualified(it["arg"], participating)
    for p in where_paths(where):
        _check_qualified(p, participating)
    for p in group_by or []:
        _check_qualified(p, participating)


def _check_qualified(path, participating):
    if _is_canon(path):
        return
    if len(path) < 2 or path[0] not in participating:
        raise LogQLError(
            "E_SEMANTIC",
            f"field reference {'.'.join(path)!r} must be qualified with a participating alias",
        )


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


def _update(it, st, rec, get=resolve):
    f = it["func"]
    if f == "COUNT":
        if it["arg"] is None or get(rec, it["arg"]) is not None:
            st[0] += 1
        return
    v = get(rec, it["arg"])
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
    if err.code in ("E_RUNTIME", "E_PARSE"):
        payload = {"error": f"LOGQL_ERROR: {err.message}", "code": err.code}
    else:
        payload = {"error": {"code": err.code, "message": err.message}}
    sys.stderr.write(json.dumps(payload) + "\n")


def build_sources(args):
    pairs = []
    if args.log_file is not None:
        pairs.append(("logs", args.log_file))
    for spec in args.source:
        alias, sep, path = spec.partition("=")
        if not sep or not _IDENT_RE.fullmatch(alias) or not path:
            raise LogQLError("USAGE_ERROR", f"invalid --source {spec!r}; expected <alias>=<path>")
        pairs.append((alias, path))
    if not pairs:
        raise LogQLError("USAGE_ERROR", "at least one of --log-file or --source is required")
    sources = {}
    for alias, path in pairs:
        if alias in sources and sources[alias] != path:
            raise LogQLError("E_SEMANTIC", f"alias {alias!r} is bound to multiple paths")
        sources[alias] = path
    return sources


def main(argv=None):
    parser = _ArgParser(prog="logql.py", add_help=True)
    parser.add_argument("--log-file")
    parser.add_argument("--source", action="append", default=[])
    parser.add_argument("--query", required=True)
    parser.add_argument("--output")
    try:
        args = parser.parse_args(argv)
        result = run(build_sources(args), args.query)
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
