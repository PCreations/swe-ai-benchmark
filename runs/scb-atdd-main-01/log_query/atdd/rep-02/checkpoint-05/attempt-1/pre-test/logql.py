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
OPS = (":=", "<=", ">=", "!=", "=", "<", ">")
CK = "\x00CANON"  # internal key under which canonical values are stored in a row


class CanonRef(tuple):
    """A CANON.<name> reference (a 2-tuple ("CANON", name))."""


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
        simple = {"(": "LPAREN", ")": "RPAREN", ",": "COMMA", ".": "DOT", "*": "STAR",
                  "{": "LBRACE", "}": "RBRACE", "|": "PIPE"}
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
        if tok.kind != "IDENT":
            if tok.kind == "KW":
                raise LogQLError("UNKNOWN_TABLE", f"unknown table {tok.value!r}")
            self.fail("table name")
        anchor = self.advance().value
        where = None
        if self.is_kw("WHERE"):
            self.advance()
            where = self.parse_or()
        gloss = None
        if self.is_word("GLOSS"):
            self.advance()
            gloss = self.parse_gloss()
        conflates = []
        while self.is_word("CONFLATE"):
            self.advance()
            conflates.append(self.parse_conflate())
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
        return {"select": select, "from": anchor, "where": where, "conflates": conflates, "group_by": group_by,
                "gloss": gloss}

    def parse_gloss(self):
        strict = False
        if self.is_word("STRICT"):
            self.advance()
            strict = True
        if self.peek().kind != "LBRACE":
            self.fail("'{'")
        self.advance()
        decls = [self.parse_canon_decl()]
        while self.peek().kind == "COMMA":
            self.advance()
            decls.append(self.parse_canon_decl())
        if self.peek().kind != "RBRACE":
            self.fail("'}'")
        self.advance()
        return {"strict": strict, "decls": decls}

    def parse_canon_decl(self):
        tok = self.peek()
        if tok.kind != "IDENT":
            self.fail("canonical label name")
        name = self.advance().value
        tok = self.peek()
        if tok.kind != "OP" or tok.value != ":=":
            self.fail("':='")
        self.advance()
        sources = [self.parse_plain_field_ref()]
        while self.peek().kind == "PIPE":
            self.advance()
            sources.append(self.parse_plain_field_ref())
        default = None
        if self.is_word("DEFAULT"):
            self.advance()
            default = self.parse_literal()
        return {"name": name, "sources": sources, "default": default}

    def parse_plain_field_ref(self):
        ref = self.parse_field_ref()
        if isinstance(ref, CanonRef):
            raise LogQLError("E_PARSE", "CANON references are not allowed as GLOSS candidates")
        return ref

    def is_word(self, word):
        """Contextual (non-reserved) keyword match."""
        tok = self.peek()
        return tok.kind == "IDENT" and tok.value.upper() == word

    def parse_conflate(self):
        flavor = "INNER"
        if self.is_word("INTERSECTING"):
            self.advance()
        elif self.is_word("PRESERVING"):
            self.advance()
            for w in ("LEFT", "RIGHT", "BOTH"):
                if self.is_word(w):
                    self.advance()
                    flavor = w
                    break
            else:
                self.fail("LEFT, RIGHT or BOTH")
        if self.peek().kind != "IDENT":
            self.fail("source alias")
        alias = self.advance().value
        if not self.is_word("UPON"):
            self.fail("UPON")
        self.advance()
        preds = [self.parse_conjunct()]
        while self.is_kw("AND"):
            self.advance()
            preds.append(self.parse_conjunct())
        return {"flavor": flavor, "alias": alias, "preds": preds}

    def parse_conjunct(self):
        left = self.parse_field_ref()
        tok = self.peek()
        if tok.kind != "OP" or tok.value != "=":
            self.fail("'='")
        self.advance()
        return (left, self.parse_field_ref())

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
            nxt2 = self.tokens[self.i + 2] if self.i + 2 < len(self.tokens) else None
            if tok.kind == "IDENT" and nxt is not None and nxt.kind == "DOT" and nxt2 is not None and nxt2.kind == "STAR":
                if tok.value.upper() == "CANON":
                    raise LogQLError("E_PARSE", f"wildcard is not allowed on CANON at position {tok.pos}")
                self.i += 3
                return {"kind": "star", "alias": tok.value, "name": tok.value + ".*"}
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
            if tok.kind == "STAR" and parts[0].upper() == "CANON":
                raise LogQLError("E_PARSE", f"wildcard is not allowed on CANON at position {tok.pos}")
            if tok.kind != "IDENT":
                self.fail("identifier after '.'")
            parts.append(self.advance().value)
        if parts[0].upper() == "CANON":
            if len(parts) != 2:
                raise LogQLError("E_PARSE", f"invalid CANON reference at position {tok.pos}")
            return CanonRef(("CANON", parts[1]))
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
    check_unique_names(select)
    has_agg = any(it["kind"] == "agg" for it in select)
    if has_agg or group_by is not None:
        gset = set(group_by or [])
        for it in select:
            if it["kind"] == "star":
                raise LogQLError("E_SEMANTIC", f"{it['name']} cannot be used with aggregates or GROUP BY")
            if it["kind"] == "field" and it["field"] not in gset:
                raise LogQLError(
                    "E_SEMANTIC",
                    f"field {'.'.join(it['field'])} must appear in GROUP BY or be used in an aggregate",
                )
        return True
    return False


def _new_accs(select):
    return [_Acc(it["func"], it["arg"]) if it["kind"] == "agg" else None for it in select]


def check_unique_names(select):
    names = set()
    for it in select:
        if it["kind"] == "star":
            continue
        if it["name"] in names:
            raise LogQLError("E_SEMANTIC", f"duplicate output key '{it['name']}'")
        names.add(it["name"])


def _where_fields(node, out):
    if node is None:
        return out
    if node[0] in ("AND", "OR"):
        _where_fields(node[1], out)
        _where_fields(node[2], out)
    else:
        out.append(node[1])
    return out


def _map_where(node, fn):
    if node is None:
        return None
    if node[0] in ("AND", "OR"):
        return (node[0], _map_where(node[1], fn), _map_where(node[2], fn))
    return ("CMP", fn(node[1]), node[2], node[3])


def _map_refs(q, fn):
    """Rewrite every field path of the query with fn (names are kept)."""
    if q["select"] is not None:
        for it in q["select"]:
            if it["kind"] == "field":
                it["field"] = fn(it["field"])
            elif it["kind"] == "agg" and it["arg"] is not None:
                it["arg"] = fn(it["arg"])
    if q["group_by"] is not None:
        q["group_by"] = [fn(g) for g in q["group_by"]]
    q["where"] = _map_where(q["where"], fn)


def _canon_eval(name, paths, default, strict):
    """Build a per-row evaluator for a canonical label from its candidate paths."""
    if not strict:
        def ev(row):
            for p in paths:
                v = resolve(row, p)
                if v is not None:
                    return v
            return default
        return ev

    def ev_strict(row):
        found = None
        fkey = None
        for p in paths:
            v = resolve(row, p)
            if v is None:
                continue
            if fkey is None:
                found, fkey = v, _deep_key(v)
            elif _deep_key(v) != fkey:
                raise LogQLError("E_RUNTIME", f"conflict in CANON.{name}")
        return default if fkey is None else found
    return ev_strict


def _plan_gloss(q):
    """Validate GLOSS declarations and CANON references; rewrite references to internal paths."""
    anchor = q["from"]
    aliases = [anchor] + [c["alias"] for c in q["conflates"]]
    gloss = q.get("gloss")
    decls = {}
    strict = False
    if gloss is not None:
        strict = gloss["strict"]
        for d in gloss["decls"]:
            if d["name"] in decls:
                raise LogQLError("E_SEMANTIC", f"CANON.{d['name']} is declared more than once")
            for p in d["sources"]:
                if len(p) < 2 or p[0] not in aliases:
                    raise LogQLError(
                        "E_SEMANTIC",
                        f"GLOSS candidate '{'.'.join(p)}' for CANON.{d['name']} must be qualified with a "
                        f"source alias of the query ({', '.join(aliases)})",
                    )
            decls[d["name"]] = d
    q["canon_decls"] = decls
    q["canon_strict"] = strict

    def check(ref):
        if ref[1] not in decls:
            raise LogQLError("E_SEMANTIC", f"CANON.{ref[1]} is not declared in GLOSS")
        return decls[ref[1]]

    for f in _where_fields(q["where"], []):
        if isinstance(f, CanonRef):
            d = check(f)
            if any(p[0] != anchor for p in d["sources"]):
                raise LogQLError(
                    "E_SEMANTIC",
                    f"CANON.{f[1]} cannot be used in WHERE: all its candidates must reference '{anchor}'",
                )
    for c in q["conflates"]:
        for side in c["preds"]:
            for ref in side:
                if isinstance(ref, CanonRef):
                    check(ref)

    def fn(p):
        if isinstance(p, CanonRef):
            check(p)
            return (CK, p[1])
        return p

    _map_refs(q, fn)
    single = not q["conflates"]
    q["canon"] = [
        (name, _canon_eval(name, [p[1:] if single else p for p in d["sources"]], d["default"], strict))
        for name, d in decls.items()
    ]


def _upon_operand(ref, seen, alias, decls, strict):
    """Return {side: evaluator} for a UPON operand; side 'L' = prior rows, 'R' = new source records."""
    allowed = set(seen) | {alias}
    if not isinstance(ref, CanonRef):
        _check_qualified(ref, allowed)
        if ref[0] == alias:
            rest = ref[1:]
            return {"R": lambda rec: resolve(rec, rest)}
        return {"L": lambda row: resolve(row, ref)}
    d = decls[ref[1]]
    out = {}
    lpaths = [p for p in d["sources"] if p[0] in seen]
    rpaths = [p[1:] for p in d["sources"] if p[0] == alias]
    if lpaths:
        out["L"] = _canon_eval(ref[1], lpaths, d["default"], strict)
    if rpaths:
        out["R"] = _canon_eval(ref[1], rpaths, d["default"], strict)
    if not out:
        raise LogQLError("E_SEMANTIC", f"CANON.{ref[1]} has no candidate available when conflating {alias!r}")
    return out


def _check_qualified(path, allowed):
    if path and path[0] == CK:
        return
    if len(path) < 2 or path[0] not in allowed:
        raise LogQLError(
            "E_SEMANTIC",
            f"field reference '{'.'.join(path)}' must be qualified with a source alias ({', '.join(sorted(allowed))})",
        )


def plan(q, sources):
    """Semantic analysis of the query against the bound sources."""
    anchor = q["from"]
    if anchor not in sources:
        raise LogQLError("UNKNOWN_TABLE", f"unknown source alias {anchor!r}")
    conflates = q["conflates"]
    for c in conflates:
        if c["alias"] not in sources:
            raise LogQLError("UNKNOWN_TABLE", f"unknown source alias {c['alias']!r}")
    _plan_gloss(q)
    decls, strict = q["canon_decls"], q["canon_strict"]
    if not conflates:
        if q["select"] is not None:
            for it in q["select"]:
                if it["kind"] == "star" and it["alias"] != anchor:
                    raise LogQLError("E_SEMANTIC", f"unknown source alias {it['alias']!r} in {it['name']}")
        # Single source: references may optionally be qualified with the alias.
        _map_refs(q, lambda p: p[1:] if len(p) >= 2 and p[0] == anchor else p)
        return
    if q["select"] is None:
        raise LogQLError("E_SEMANTIC", "SELECT * is not allowed with CONFLATE; use <alias>.*")
    seen = [anchor]
    for c in conflates:
        alias = c["alias"]
        if alias not in sources:
            raise LogQLError("UNKNOWN_TABLE", f"unknown source alias {alias!r}")
        if alias in seen:
            raise LogQLError("E_SEMANTIC", f"source alias {alias!r} is already part of the query")
        allowed = set(seen) | {alias}
        norm = []
        for left, right in c["preds"]:
            if isinstance(left, CanonRef) or isinstance(right, CanonRef):
                lo = _upon_operand(left, seen, alias, decls, strict)
                ro = _upon_operand(right, seen, alias, decls, strict)
                if "L" in lo and "R" in ro:
                    norm.append((lo["L"], ro["R"]))
                elif "R" in lo and "L" in ro:
                    norm.append((ro["L"], lo["R"]))
                else:
                    raise LogQLError(
                        "E_SEMANTIC", f"UPON conjunct must relate earlier sources to the conflated alias {alias!r}"
                    )
                continue
            _check_qualified(left, allowed)
            _check_qualified(right, allowed)
            if left[0] == right[0]:
                raise LogQLError("E_SEMANTIC", "UPON sides must reference two different aliases")
            if right[0] == alias:
                norm.append(_field_pair(left, right[1:]))
            elif left[0] == alias:
                norm.append(_field_pair(right, left[1:]))
            else:
                raise LogQLError("E_SEMANTIC", f"UPON conjunct must reference the conflated alias {alias!r}")
        c["norm"] = norm
        seen.append(alias)
    allowed = set(seen)
    for it in q["select"]:
        if it["kind"] == "field":
            _check_qualified(it["field"], allowed)
        elif it["kind"] == "agg" and it["arg"] is not None:
            _check_qualified(it["arg"], allowed)
        elif it["kind"] == "star" and it["alias"] not in allowed:
            raise LogQLError("E_SEMANTIC", f"unknown source alias {it['alias']!r} in {it['name']}")
    for g in q["group_by"] or []:
        _check_qualified(g, allowed)
    for f in _where_fields(q["where"], []):
        _check_qualified(f, allowed)


def _field_pair(lpath, rpath):
    return (lambda row: resolve(row, lpath), lambda rec: resolve(rec, rpath))


def conflate(rows, right, c):
    """Join combined rows (dict alias -> record) with the records of a new source."""
    alias, flavor, preds = c["alias"], c["flavor"], c["norm"]

    def lkey(row):
        return tuple(_deep_key(f(row)) for f, _ in preds)

    def rkey(rec):
        return tuple(_deep_key(f(rec)) for _, f in preds)

    out = []
    r_matched = [False] * len(right)
    if flavor == "BOTH":
        lindex = {}
        for i, row in enumerate(rows):
            lindex.setdefault(lkey(row), []).append(i)
        l_matched = [False] * len(rows)
        for j, rec in enumerate(right):
            for i in lindex.get(rkey(rec), ()):
                out.append({**rows[i], alias: rec})
                l_matched[i] = r_matched[j] = True
        for i, row in enumerate(rows):
            if not l_matched[i]:
                out.append({**row, alias: None})
    else:
        rindex = {}
        for j, rec in enumerate(right):
            rindex.setdefault(rkey(rec), []).append(j)
        for row in rows:
            matches = rindex.get(lkey(row), ())
            for j in matches:
                out.append({**row, alias: right[j]})
                r_matched[j] = True
            if not matches and flavor == "LEFT":
                out.append({**row, alias: None})
    if flavor in ("RIGHT", "BOTH"):
        for j, rec in enumerate(right):
            if not r_matched[j]:
                out.append({alias: rec})
    return out


def _top_keys(records):
    keys = {}
    for rec in records:
        for k in rec:
            keys.setdefault(k, None)
    return list(keys)


def run(sources, sql):
    q = parse_query(sql)
    plan(q, sources)
    select, where, group_by = q["select"], q["where"], q["group_by"]
    grouped = validate(select, group_by)
    anchor = q["from"]
    loaded = {anchor: read_records(sources[anchor])}
    for c in q["conflates"]:
        loaded[c["alias"]] = read_records(sources[c["alias"]])
    if q["conflates"]:
        records = [{anchor: rec} for rec in loaded[anchor]]
        for c in q["conflates"]:
            records = conflate(records, loaded[c["alias"]], c)
    else:
        records = loaded[anchor]
    canon = q["canon"]
    if canon:
        records = [{**rec, CK: {name: ev(rec) for name, ev in canon}} for rec in records]
    if select is not None and any(it["kind"] == "star" for it in select):
        expanded = []
        for it in select:
            if it["kind"] != "star":
                expanded.append(it)
                continue
            a = it["alias"]
            for k in _top_keys(loaded[a]):
                path = (a, k) if q["conflates"] else (k,)
                expanded.append({"kind": "field", "field": path, "name": f"{a}.{k}"})
        select = expanded
        check_unique_names(select)
    if not grouped:
        out = []
        for rec in records:
            if where is not None and not evaluate(where, rec):
                continue
            if select is None:
                out.append({k: v for k, v in rec.items() if k != CK} if canon else rec)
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
    parser.add_argument("--log-file")
    parser.add_argument("--source", action="append", default=[])
    parser.add_argument("--query", required=True)
    parser.add_argument("--output")
    args = parser.parse_args(argv)
    bindings = []
    if args.log_file is not None:
        bindings.append(("logs", args.log_file))
    for spec in args.source:
        alias, sep, path = spec.partition("=")
        alias = alias.strip()
        if not sep or not alias or not path or not IDENT_RE.fullmatch(alias):
            parser.error(f"invalid --source value {spec!r}; expected <alias>=<path>")
        bindings.append((alias, path))
    if not bindings:
        parser.error("at least one of --log-file or --source is required")
    try:
        sources = {}
        for alias, path in bindings:
            if alias in sources and sources[alias] != path:
                raise LogQLError("E_SEMANTIC", f"conflicting bindings for source alias {alias!r}")
            sources[alias] = path
        result = run(sources, args.query)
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
