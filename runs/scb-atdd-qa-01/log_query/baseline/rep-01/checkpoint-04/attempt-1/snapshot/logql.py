#!/usr/bin/env python3
"""LogQL: tiny SQL-like queries (filtering, GROUP BY, aggregates) over NDJSON logs."""
import argparse
import json
import os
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
        if q.startswith(":=", i):
            tokens.append(Token("ASSIGN", ":=", i))
            i += 2
            continue
        simple = {",": "COMMA", ".": "DOT", "(": "LPAREN", ")": "RPAREN", "*": "STAR",
                  "|": "PIPE", "{": "LBRACE", "}": "RBRACE"}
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

    def peek_word(self, *words, offset=0):
        t = self.toks[min(self.i + offset, len(self.toks) - 1)]
        return t.kind == "IDENT" and t.value.upper() in words

    def parse_alias(self, what="source alias"):
        t = self.peek()
        if t.kind != "IDENT":
            self.error(what)
        return self.advance()

    def parse_conjunct(self):
        left = self.parse_field_ref()
        t = self.peek()
        if not (t.kind == "OP" and t.value == "="):
            self.error("'='")
        self.advance()
        right = self.parse_field_ref()
        return (left, right)

    def parse_query(self):
        self.expect_kw("SELECT")
        select = self.parse_select_list()
        self.expect_kw("FROM")
        from_tok = self.parse_alias("table name")
        where = None
        t = self.peek()
        if t.kind == "KW" and t.value == "WHERE":
            self.advance()
            where = self.parse_or()
        gloss = None
        if self.peek_word("GLOSS"):
            try:
                gloss = self.parse_gloss()
            except LogQLError as e:
                if e.code == "PARSE_ERROR":
                    e.code = "E_PARSE"
                raise
        conflates = []
        while self.peek_word("CONFLATE"):
            self.advance()
            flavor = "INNER"
            if self.peek_word("INTERSECTING") and self.toks[self.i + 1].kind == "IDENT":
                self.advance()
            elif self.peek_word("PRESERVING") and self.peek_word("LEFT", "RIGHT", "BOTH", offset=1) \
                    and self.toks[self.i + 2].kind == "IDENT":
                self.advance()
                flavor = self.advance().value.upper()
            elif self.peek_word("PRESERVING") and self.toks[self.i + 1].kind == "IDENT" \
                    and not self.peek_word("UPON", offset=2):
                self.advance()
                self.error("LEFT, RIGHT or BOTH")
            alias_tok = self.parse_alias()
            if not self.peek_word("UPON"):
                self.error("UPON")
            self.advance()
            conjuncts = [self.parse_conjunct()]
            while self.peek().kind == "KW" and self.peek().value == "AND":
                self.advance()
                conjuncts.append(self.parse_conjunct())
            conflates.append({"flavor": flavor, "alias": alias_tok.value, "on": conjuncts})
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
        return {"select": select, "from": from_tok.value, "from_pos": from_tok.pos,
                "where": where, "conflates": conflates, "group_by": group_by, "gloss": gloss}

    def parse_gloss(self):
        self.advance()  # GLOSS
        strict = False
        if self.peek_word("STRICT"):
            self.advance()
            strict = True
        if self.peek().kind != "LBRACE":
            self.error("'{'")
        self.advance()
        decls = []
        while True:
            t = self.peek()
            if t.kind != "IDENT":
                self.error("canonical label name")
            name = self.advance().value
            if self.peek().kind != "ASSIGN":
                self.error("':='")
            self.advance()
            sources = [self.parse_field_ref()]
            while self.peek().kind == "PIPE":
                self.advance()
                sources.append(self.parse_field_ref())
            default = None
            if self.peek_word("DEFAULT"):
                self.advance()
                default = self.parse_literal()
            decls.append({"name": name, "sources": sources, "default": default})
            if self.peek().kind == "COMMA":
                self.advance()
                continue
            break
        if self.peek().kind != "RBRACE":
            self.error("'}' or ','")
        self.advance()
        return {"strict": strict, "decls": decls}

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
            if any(it["agg"] or it.get("star") for it in items):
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
        elif t.kind == "IDENT" and self.toks[self.i + 1].kind == "DOT" \
                and self.toks[self.i + 2].kind == "STAR" and t.value.upper() != "CANON":
            self.i += 3
            return {"agg": None, "field": None, "star": t.value, "name": None}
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
        if t.value.upper() == "CANON" and self.toks[self.i + 1].kind == "DOT":
            self.i += 2
            n = self.peek()
            if n.kind == "STAR":
                raise LogQLError("E_PARSE", f"Wildcard 'CANON.*' is not allowed at position {n.pos}",
                                 position=n.pos)
            if n.kind != "IDENT":
                self.error("canonical label name after 'CANON.'")
            self.advance()
            if self.peek().kind == "DOT":
                raise LogQLError("E_PARSE", f"Invalid canonical reference at position {t.pos}",
                                 position=t.pos)
            return ("CANON", n.value)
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
        return compare(getv(record, field), op, lit)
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
            elif getv(rec, self.field) is not None:
                self.count += 1
            return
        v = getv(rec, self.field)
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


# ---------------------------------------------------------------- planning

def getv(row, ref):
    """Resolve a normalized field ref (alias, path) against a combined row {alias: record}."""
    alias, path = ref
    if alias == CANON_TAG:
        return resolve_canon(row, path)
    return resolve(row.get(alias), path)


CANON_TAG = "\0CANON"
_CANON_DECLS = {}
_CANON_STRICT = [False]


def resolve_canon(row, name):
    sources, default = _CANON_DECLS[name]
    if not _CANON_STRICT[0]:
        for alias, path in sources:
            v = resolve(row.get(alias), path)
            if v is not None:
                return v
        return default
    found = _MISSING
    for alias, path in sources:
        v = resolve(row.get(alias), path)
        if v is None:
            continue
        if found is _MISSING:
            found = v
        elif canon(found) != canon(v):
            raise LogQLError("E_RUNTIME", f"LOGQL_ERROR: conflict in CANON.{name}")
    return default if found is _MISSING else found


def is_canon(ref):
    return ref[0] == CANON_TAG


def ref_text(ref):
    return ".".join(ref)


def plan(q, sources, legacy_logs_only):
    """Validate the parsed query against bound sources; normalize field refs to (alias, path)."""
    select, where, group_by, conflates = q["select"], q["where"], q["group_by"], q["conflates"]
    anchor = q["from"]
    multi = bool(conflates)

    if anchor not in sources:
        if legacy_logs_only and not multi:
            raise LogQLError("PARSE_ERROR",
                             f"Unknown table '{anchor}'; only 'logs' is supported",
                             position=q["from_pos"])
        raise LogQLError("E_SEMANTIC", f"Unknown source alias '{anchor}'")
    aliases = [anchor]
    for c in conflates:
        a = c["alias"]
        if a not in sources:
            raise LogQLError("E_SEMANTIC", f"Unknown source alias '{a}'")
        if a in aliases:
            raise LogQLError("E_SEMANTIC", f"Source alias '{a}' used more than once in query")
        aliases.append(a)
    alias_set = set(aliases)

    # GLOSS declarations
    gloss = q.get("gloss")
    _CANON_DECLS.clear()
    _CANON_STRICT[0] = bool(gloss and gloss["strict"])
    canon_aliases = {}
    if gloss:
        for d in gloss["decls"]:
            if d["name"] in _CANON_DECLS:
                raise LogQLError("E_SEMANTIC", f"CANON.{d['name']} is declared more than once")
            srcs = []
            for s in d["sources"]:
                if s[0] == "CANON":
                    raise LogQLError("E_SEMANTIC",
                                     f"CANON.{d['name']} candidates must be source field references")
                if len(s) < 2 or s[0] not in alias_set:
                    raise LogQLError("E_SEMANTIC",
                                     f"Unknown source alias '{s[0]}' in GLOSS candidate "
                                     f"'{ref_text(s)}' for CANON.{d['name']}")
                srcs.append((s[0], tuple(s[1:])))
            _CANON_DECLS[d["name"]] = (srcs, d["default"])
            canon_aliases[d["name"]] = {a for a, _ in srcs}

    def norm(parts, scope=alias_set):
        if len(parts) == 2 and parts[0] == "CANON":
            if parts[1] not in _CANON_DECLS:
                raise LogQLError("E_SEMANTIC", f"CANON.{parts[1]} is not declared")
            return (CANON_TAG, parts[1])
        if multi:
            if len(parts) < 2 or parts[0] not in alias_set:
                raise LogQLError("E_SEMANTIC",
                                 f"Field reference '{ref_text(parts)}' must be qualified with a "
                                 "source alias when CONFLATE is used")
            if parts[0] not in scope:
                raise LogQLError("E_SEMANTIC",
                                 f"Alias '{parts[0]}' is not in scope in '{ref_text(parts)}'")
            return (parts[0], tuple(parts[1:]))
        if len(parts) > 1 and parts[0] == anchor:
            return (anchor, tuple(parts[1:]))
        return (anchor, tuple(parts))

    def norm_expr(e):
        if e[0] == "PRED":
            r = norm(e[1])
            if is_canon(r) and canon_aliases[r[1]] != {anchor}:
                raise LogQLError("E_SEMANTIC",
                                 f"CANON.{r[1]} cannot be used in WHERE: all of its candidates "
                                 f"must reference the anchor source '{anchor}'")
            return ("PRED", r, e[2], e[3])
        return (e[0], norm_expr(e[1]), norm_expr(e[2]))

    # GROUP BY duplicates (by written text)
    if group_by is not None:
        seen = set()
        for g in group_by:
            if g in seen:
                raise LogQLError("E_SEMANTIC", f"Duplicate field in GROUP BY: '{ref_text(g)}'")
            seen.add(g)

    if select is None:
        if multi:
            raise LogQLError("E_SEMANTIC", "SELECT * is not allowed when CONFLATE is used")
        if group_by is not None:
            raise LogQLError("E_SEMANTIC", "SELECT * cannot be used with GROUP BY")
    else:
        names = set()
        for it in select:
            if it.get("star"):
                if it["star"] not in alias_set:
                    raise LogQLError("E_SEMANTIC", f"Unknown source alias '{it['star']}' in "
                                     f"'{it['star']}.*'")
                continue
            if it["name"] in names:
                raise LogQLError("E_SEMANTIC", f"duplicate output key '{it['name']}'")
            names.add(it["name"])

    # Join predicates: each conjunct must reference two different in-scope aliases.
    joins = []
    scope = {anchor}
    for c in conflates:
        scope = scope | {c["alias"]}
        conj = []
        has_canon = False
        for l, r in c["on"]:
            nl, nr = norm(l, scope), norm(r, scope)
            if is_canon(nl) or is_canon(nr):
                has_canon = True
            elif nl[0] == nr[0]:
                raise LogQLError("E_SEMANTIC",
                                 f"Join condition '{ref_text(l)} = {ref_text(r)}' must reference "
                                 "two different aliases")
            conj.append((nl, nr))
        flavor = c["flavor"]
        if has_canon and flavor == "INNER":
            # Canon-based conflation keeps anchor rows without a match (spec example 4).
            flavor = "LEFT"
        joins.append({"alias": c["alias"], "flavor": flavor, "on": conj})

    nselect = None
    if select is not None:
        nselect = []
        for it in select:
            it = dict(it)
            if it["field"] is not None:
                it["field"] = norm(it["field"])
            nselect.append(it)
    ngroup = None if group_by is None else [norm(g) for g in group_by]
    nwhere = None if where is None else norm_expr(where)

    has_agg = nselect is not None and any(it["agg"] for it in nselect)
    grouped = has_agg or ngroup is not None
    if grouped:
        gset = set(ngroup or [])
        for orig, it in zip(select, nselect):
            if it.get("star"):
                raise LogQLError("E_SEMANTIC", f"'{it['star']}.*' cannot be used with GROUP BY "
                                 "or aggregate functions")
            if it["agg"] is None and it["field"] not in gset:
                raise LogQLError("E_SEMANTIC",
                                 f"Field '{ref_text(orig['field'])}' must appear in GROUP BY "
                                 "or be used in an aggregate function")
    return {"anchor": anchor, "aliases": aliases, "select": nselect, "where": nwhere,
            "group_by": ngroup, "joins": joins, "grouped": grouped}


# ---------------------------------------------------------------- execution

def conflate(rows, right_alias, right_recs, flavor, on):
    hash_conj = []   # (left_ref, right_ref) where right_ref belongs to the new alias
    other = []
    for l, r in on:
        if r[0] == right_alias:
            hash_conj.append((l, r))
        elif l[0] == right_alias:
            hash_conj.append((r, l))
        elif is_canon(r) and not is_canon(l):
            hash_conj.append((l, r))
        elif is_canon(l) and not is_canon(r):
            hash_conj.append((r, l))
        elif is_canon(l) and is_canon(r):
            hash_conj.append((l, r))
        else:
            other.append((l, r))
    index = {}
    for j, rec in enumerate(right_recs):
        probe = {right_alias: rec}
        key = tuple(canon(getv(probe, r)) for _, r in hash_conj)
        index.setdefault(key, []).append(j)
    all_idx = list(range(len(right_recs)))

    # Ordering (per spec examples):
    #   INNER / RIGHT: matched pairs in left order, then conflate order per left row
    #   LEFT: left order; unmatched left rows stay in place (null-padded)
    #   BOTH: matched pairs in conflate order, then left order per conflate row;
    #         then unmatched left rows, then unmatched right rows
    out, left_unmatched, pairs = [], [], []
    right_hit = [False] * len(right_recs)
    for li, row in enumerate(rows):
        if hash_conj:
            key = tuple(canon(getv(row, l)) for l, _ in hash_conj)
            cands = index.get(key, ())
        else:
            cands = all_idx
        hit = False
        for j in cands:
            combined = dict(row)
            combined[right_alias] = right_recs[j]
            if all(canon(getv(combined, a)) == canon(getv(combined, b)) for a, b in other):
                if flavor == "BOTH":
                    pairs.append((j, li, combined))
                else:
                    out.append(combined)
                right_hit[j] = True
                hit = True
        if not hit and flavor in ("LEFT", "BOTH"):
            combined = dict(row)
            combined[right_alias] = None
            if flavor == "LEFT":
                out.append(combined)
            else:
                left_unmatched.append(combined)
    if flavor == "BOTH":
        pairs.sort(key=lambda t: (t[0], t[1]))
        out = [c for _, _, c in pairs] + left_unmatched
    if flavor in ("RIGHT", "BOTH"):
        for j, rec in enumerate(right_recs):
            if not right_hit[j]:
                out.append({right_alias: rec})
    return out


def star_keys(recs):
    keys, seen = [], set()
    for rec in recs:
        for k in rec:
            if k not in seen:
                seen.add(k)
                keys.append(k)
    return keys


def run(sources, query, legacy_logs_only=False):
    p = plan(parse_query(query), sources, legacy_logs_only)
    data = {}
    for a in p["aliases"]:
        data[a] = read_records(sources[a])

    anchor = p["anchor"]
    rows = [{anchor: rec} for rec in data[anchor]]
    where = p["where"]

    def expr_aliases(e, acc):
        if e[0] == "PRED":
            acc.add(anchor if is_canon(e[1]) else e[1][0])
        else:
            expr_aliases(e[1], acc)
            expr_aliases(e[2], acc)
        return acc

    # WHERE precedes CONFLATE in the grammar: when it only references the
    # anchor alias it filters anchor rows before conflation (so outer joins
    # still emit unmatched conflate rows).
    if where is not None and expr_aliases(where, set()) <= {anchor}:
        rows = [r for r in rows if evaluate(where, r)]
        where = None
    for j in p["joins"]:
        rows = conflate(rows, j["alias"], data[j["alias"]], j["flavor"], j["on"])
    if where is not None:
        rows = [r for r in rows if evaluate(where, r)]
    if _CANON_STRICT[0]:
        for r in rows:
            for name in _CANON_DECLS:
                resolve_canon(r, name)

    select = p["select"]
    out = []
    if not p["grouped"]:
        if select is None:
            return [r[anchor] for r in rows]
        # expand alias.* into columns
        cols = []
        names = set()
        for it in select:
            if it.get("star"):
                a = it["star"]
                for k in star_keys(data[a]):
                    cols.append((f"{a}.{k}", (a, (k,))))
            else:
                cols.append((it["name"], it["field"]))
        for name, _ in cols:
            if name in names:
                raise LogQLError("E_SEMANTIC", f"duplicate output key '{name}'")
            names.add(name)
        for r in rows:
            out.append({name: getv(r, ref) for name, ref in cols})
        return out

    gfields = p["group_by"] or []
    groups = {}
    order = []

    def new_group(gvals):
        return (gvals, [Agg(it["agg"], it["field"]) if it["agg"] else None for it in select])

    if not gfields:
        g = new_group({})
        groups[()] = g
        order.append(g)
    for rec in rows:
        vals = []
        key = []
        for gf in gfields:
            v = getv(rec, gf)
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
    ap.add_argument("--log-file")
    ap.add_argument("--source", action="append", default=[])
    ap.add_argument("--query", required=True)
    ap.add_argument("--output")
    try:
        args = ap.parse_args(argv)
        bindings = []
        if args.log_file is not None:
            bindings.append(("logs", args.log_file))
        for spec in args.source:
            alias, sep, path = spec.partition("=")
            alias = alias.strip()
            if not sep or not path or not IDENT_RE.fullmatch(alias):
                raise LogQLError("USAGE_ERROR",
                                 f"Invalid --source '{spec}'; expected <alias>=<path>")
            bindings.append((alias, path))
        if not bindings:
            raise LogQLError("USAGE_ERROR",
                             "At least one of --log-file or --source is required")
        sources = {}
        for alias, path in bindings:
            if alias in sources and os.path.abspath(sources[alias]) != os.path.abspath(path):
                raise LogQLError("E_SEMANTIC",
                                 f"Conflicting bindings for alias '{alias}': "
                                 f"'{sources[alias]}' and '{path}'")
            sources.setdefault(alias, path)
        legacy = not args.source
        result = run(sources, args.query, legacy)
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
