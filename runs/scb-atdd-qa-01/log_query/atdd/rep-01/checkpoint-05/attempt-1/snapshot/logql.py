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
OPERATORS = (":=", "<=", ">=", "!=", "=", "<", ">")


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
        if c in "(),.*{}|[]":
            tokens.append(Token("PUNCT", c, start))
            i += 1
            continue
        fail("ParseError", f"unexpected character {c!r} at position {start}")
    tokens.append(Token("EOF", None, n))
    return tokens


# ---------------------------------------------------------------- parser

CANON_TAG = "\x00CANON"
OUTER_TAG = "\x00UPTREE"


def path_str(path):
    if path[0] == CANON_TAG:
        return "CANON." + path[1]
    if path[0] == OUTER_TAG:
        return "UPTREE." + ".".join(path[1:])
    return ".".join(path)


def is_outer(path):
    return path is not None and path[0] == OUTER_TAG


def is_canon(path):
    return path is not None and path[0] == CANON_TAG


class Parser:
    def __init__(self, text):
        self.text = text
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

    def parse_query(self, top=True):
        self.expect_kw("SELECT")
        select = self.parse_select_list()
        self.expect_kw("FROM")
        t = self.peek()
        if t.kind != "IDENT":
            self.error("expected source alias")
        from_alias = self.advance().value
        where = None
        gloss = None
        while True:
            if where is None and self.is_kw("WHERE"):
                self.advance()
                where = self.parse_or()
            elif gloss is None and self.is_word("GLOSS"):
                gloss = self.parse_gloss()
            else:
                break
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
        if top and self.peek().kind != "EOF":
            self.error("unexpected token")
        validate(select, group_by)
        return Query(select, from_alias, where, conflates, group_by, gloss)

    def parse_gloss(self):
        self.expect_word("GLOSS")
        strict = False
        if self.is_word("STRICT"):
            self.advance()
            strict = True
        self.expect_punct("{")
        decls = []
        while True:
            t = self.peek()
            if t.kind != "IDENT":
                self.error("expected canonical label name")
            name = self.advance().value
            t = self.peek()
            if t.kind != "OP" or t.value != ":=":
                self.error("expected ':='")
            self.advance()
            cands = [self.parse_canon_source()]
            while self.is_punct("|"):
                self.advance()
                cands.append(self.parse_canon_source())
            has_default, default = False, None
            if self.is_word("DEFAULT"):
                self.advance()
                has_default, default = True, self.parse_literal()
            decls.append({"name": name, "cands": cands, "default": default,
                          "has_default": has_default, "pos": t.pos})
            if self.is_punct(","):
                self.advance()
                continue
            break
        self.expect_punct("}")
        return {"strict": strict, "decls": decls}

    def parse_canon_source(self):
        path = self.parse_field_ref()
        if path[0] == CANON_TAG:
            self.error("canonical label cannot be used as a GLOSS candidate")
        if len(path) < 2:
            self.error("GLOSS candidates must be qualified with a source alias")
        return path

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
            if t.value.upper() == "CANON":
                self.error("wildcard is not allowed on CANON")
            self.advance()
            self.advance()
            self.advance()
            return {"kind": "star", "alias": t.value, "path": None, "key": None}
        if self.is_pocket("("):
            sub, text = self.parse_pocket("(")
            item = {"kind": "scalar", "query": sub, "path": None, "key": text}
        elif t.kind == "IDENT" and nxt is not None and nxt.kind == "PUNCT" and nxt.value == "(":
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
            name = f"{func}({'*' if arg is None else path_str(arg)})"
            item = {"kind": "agg", "func": func, "path": arg, "key": name}
        else:
            path = self.parse_field_ref()
            item = {"kind": "field", "path": path, "key": path_str(path)}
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
        if parts[0].upper() == "UPTREE" and len(parts) > 1:
            if len(parts) < 3:
                fail("ParseError", f"UPTREE reference needs an alias and a field at position {t.pos}")
            return (OUTER_TAG,) + tuple(parts[1:])
        if parts[0].upper() == "CANON" and len(parts) > 1:
            if len(parts) != 2:
                fail("ParseError", f"invalid CANON reference at position {t.pos}")
            return (CANON_TAG, parts[1])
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
        if self.is_word("BEHOLDS"):
            self.advance()
            return ("EXISTS", self.parse_table())
        left = self.parse_value(True)
        if self.is_word("AMONGST"):
            self.advance()
            return ("IN", left, self.parse_table())
        t = self.peek()
        if t.kind != "OP" or t.value == ":=":
            self.error("expected comparison operator")
        op = self.advance().value
        for w, kind in (("EITHERWISE", "ANY"), ("EVERYWISE", "ALL")):
            if self.is_word(w):
                self.advance()
                return (kind, left, op, self.parse_table())
        right = self.parse_value(False)
        return ("CMP", left, op, right)

    def is_pocket(self, opener):
        if not self.is_word("POCKET"):
            return False
        nxt = self.tokens[self.i + 1]
        return nxt.kind == "PUNCT" and nxt.value == opener

    def parse_pocket(self, opener):
        start = self.advance()
        self.expect_punct(opener)
        sub = self.parse_query(top=False)
        end = self.expect_punct(")" if opener == "(" else "]")
        return sub, self.text[start.pos:end.pos + 1]

    def parse_table(self):
        if not self.is_pocket("["):
            self.error("expected POCKET[<query>]")
        return self.parse_pocket("[")[0]

    def parse_value(self, left):
        if self.is_pocket("("):
            sub, text = self.parse_pocket("(")
            return ("SCALAR", sub, text)
        if self.is_word("POCKET"):
            self.error("expected POCKET(<query>)")
        if left or self.is_word("UPTREE") or self.is_word("CANON"):
            return ("FIELD", self.parse_field_ref())
        return ("LIT", self.parse_literal())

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
    def __init__(self, select, from_alias, where, conflates, group_by, gloss=None):
        self.gloss = gloss
        self.decls = {d["name"]: d for d in gloss["decls"]} if gloss else {}
        self.select = select
        self.from_alias = from_alias
        self.where = where
        self.conflates = conflates
        self.group_by = group_by


def where_values(node):
    if node is None:
        return
    k = node[0]
    if k in ("AND", "OR"):
        yield from where_values(node[1])
        yield from where_values(node[2])
    elif k == "CMP":
        yield node[1]
        yield node[3]
    elif k in ("IN", "ANY", "ALL"):
        yield node[1]


def where_fields(node):
    for v in where_values(node):
        if v[0] == "FIELD":
            yield v[1]


def where_tables(node):
    if node is None:
        return
    k = node[0]
    if k in ("AND", "OR"):
        yield from where_tables(node[1])
        yield from where_tables(node[2])
    elif k == "EXISTS":
        yield node[1]
    elif k == "IN":
        yield node[2]
    elif k in ("ANY", "ALL"):
        yield node[3]


def subqueries(q):
    """Yield (subquery, is_table) for every directly nested subquery of q."""
    for it in q.select or []:
        if it["kind"] == "scalar":
            yield it["query"], False
    for v in where_values(q.where):
        if v[0] == "SCALAR":
            yield v[1], False
    for t in where_tables(q.where):
        yield t, True


def query_aliases(q):
    return [q.from_alias] + [c["alias"] for c in q.conflates]


def outer_refs(q):
    """Aliases of all UPTREE references in q and its nested subqueries."""
    paths = list(all_paths(q))
    for d in (q.gloss or {}).get("decls", []):
        paths.extend(d["cands"])
    out = {p[1] for p in paths if is_outer(p)}
    for sub, _ in subqueries(q):
        out |= outer_refs(sub)
    return out


def validate_query(q, sources, outer_scopes=()):
    aliases = query_aliases(q)
    for al in aliases:
        if al not in sources:
            fail("SemanticError", f"unknown source alias {al!r}")
    enclosing = set().union(*outer_scopes) if outer_scopes else set()
    paths = list(all_paths(q))
    for d in (q.gloss or {}).get("decls", []):
        paths.extend(d["cands"])
    for p in paths:
        if is_outer(p) and p[1] not in enclosing:
            fail("SemanticError", f"UPTREE.{p[1]} does not refer to an enclosing query alias")
    for c in q.conflates:
        for pair in c["on"]:
            if any(is_outer(x) for x in pair):
                fail("SemanticError", "UPTREE references are not supported in UPON")
    for sub, _ in subqueries(q):
        if sub.select is None or len(sub.select) != 1 or sub.select[0]["kind"] == "star":
            fail("SemanticError", "a subquery must select exactly one column")
        validate_query(sub, sources, tuple(outer_scopes) + (set(aliases),))
    if len(set(aliases)) != len(aliases):
        fail("SemanticError", "a source alias may appear only once in a query")
    for it in q.select or []:
        if it["kind"] == "star" and it["alias"] not in aliases:
            fail("SemanticError", f"unknown source alias {it['alias']!r} in select list")
    known = set(aliases)
    validate_gloss(q, known)
    if not q.conflates:
        return
    if q.select is None:
        fail("SemanticError", "SELECT * is not allowed with CONFLATE")

    def check(path):
        if is_canon(path) or is_outer(path):
            return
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
    bad = "each UPON conjunct must compare the conflated alias with a previously introduced alias"
    for c in q.conflates:
        sides_info = []
        for left, right in c["on"]:
            check(left)
            check(right)
            lc, rc = is_canon(left), is_canon(right)
            if lc and rc:
                # Left operand evaluates on the existing rows, right on the conflated rows.
                sides_info.append(("old", "new"))
            elif lc or rc:
                field = right if lc else left
                if field[0] == c["alias"]:
                    fs, cs = "new", "old"
                elif field[0] in seen:
                    fs, cs = "old", "new"
                else:
                    fail("SemanticError", bad)
                sides_info.append((cs, fs) if lc else (fs, cs))
            else:
                sides = {left[0], right[0]}
                if len(sides) != 2 or c["alias"] not in sides or not (sides - {c["alias"]}) <= seen:
                    fail("SemanticError", bad)
                sides_info.append(("new" if left[0] == c["alias"] else "old",
                                   "new" if right[0] == c["alias"] else "old"))
        c["sides"] = sides_info
        seen.add(c["alias"])


def all_paths(q):
    for it in q.select or []:
        if it.get("path") is not None:
            yield it["path"]
    for g in q.group_by or []:
        yield g
    yield from where_fields(q.where)
    for c in q.conflates:
        for left, right in c["on"]:
            yield left
            yield right


def validate_gloss(q, known):
    names = set()
    for d in (q.gloss or {}).get("decls", []):
        if d["name"] in names:
            fail("SemanticError", f"CANON.{d['name']} is declared more than once")
        names.add(d["name"])
        for cand in d["cands"]:
            if cand[0] not in known and not is_outer(cand):
                fail("SemanticError", f"unknown source alias {cand[0]!r} in CANON.{d['name']}")
    for path in all_paths(q):
        if is_canon(path) and path[1] not in names:
            fail("SemanticError", f"undeclared canonical label CANON.{path[1]}")
    for f in where_fields(q.where):
        if is_canon(f) and any(c[0] != q.from_alias and not is_outer(c)
                               for c in q.decls[f[1]]["cands"]):
            fail("SemanticError", f"CANON.{f[1]} cannot be used in WHERE: not all candidates "
                                  "reference the anchor source")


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
                fail("SemanticError", f"duplicate GROUP BY field: {path_str(g)}")
            gseen.add(g)
        for it in select:
            if it["kind"] == "field" and it["path"] not in gseen:
                fail("SemanticError",
                     f"field {path_str(it['path'])} must appear in GROUP BY or be aggregated")
    elif has_agg:
        for it in select:
            if it["kind"] == "field":
                fail("SemanticError",
                     f"field {path_str(it['path'])} must appear in GROUP BY or be aggregated")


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


def compare_values(a, op, b):
    """Compare two arbitrary values; structured values use deep equality."""
    if b is not None and (isinstance(a, (dict, list)) or isinstance(b, (dict, list))):
        if op == "=":
            return canon(a) == canon(b)
        if op == "!=":
            return (isinstance(a, (dict, list)) and isinstance(b, (dict, list))
                    and canon(a) != canon(b))
        return False
    return compare(a, op, b)


def evaluate(node, record, ev):
    kind = node[0]
    if kind == "AND":
        return evaluate(node[1], record, ev) and evaluate(node[2], record, ev)
    if kind == "OR":
        return evaluate(node[1], record, ev) or evaluate(node[2], record, ev)
    if kind == "CMP":
        _, left, op, right = node
        return compare_values(ev.value(left, record), op, ev.value(right, record))
    if kind == "EXISTS":
        return len(ev.column(node[1], record)) > 0
    if kind == "IN":
        v = canon(ev.value(node[1], record))
        return any(canon(x) == v for x in ev.column(node[2], record))
    v = ev.value(node[1], record)
    vals = ev.column(node[3], record)
    if kind == "ANY":
        return any(compare_values(v, node[2], x) for x in vals)
    return all(compare_values(v, node[2], x) for x in vals)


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


def aggregate(records, select, group_by, get=None, get_present=None, item_value=None):
    get = get or resolve
    get_present = get_present or resolve_present
    groups = {}
    order = []

    def new_group(key_values):
        g = {"keys": key_values, "first": None, "has_first": False, "aggs": [Agg(it["func"]) if it["kind"] == "agg" else None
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
            vals = [group_value(get(rec, p)) for p in group_by]
            hkey = tuple(canon(v) for v in vals)
            g = groups.get(hkey)
            if g is None:
                g = new_group(dict(zip(group_by, vals)))
                groups[hkey] = g
                order.append(g)
        if not g["has_first"]:
            g["first"], g["has_first"] = rec, True
        for it, agg in zip(select, g["aggs"]):
            if agg is None:
                continue
            if it["path"] is None:
                agg.add_row()
            else:
                v = get_present(rec, it["path"])
                if v is _MISSING:
                    agg.add(None, False)
                else:
                    agg.add(v, True)
    rows = []
    for g in order:
        row = {}
        for it, agg in zip(select, g["aggs"]):
            if it["kind"] == "scalar":
                row[it["key"]] = item_value(g["first"], it)
            elif agg is None:
                row[it["key"]] = g["keys"][it["path"]]
            else:
                row[it["key"]] = agg.result()
        rows.append(row)
    return rows


# ---------------------------------------------------------------- conflation

def join_matches(row, rec, alias, conjuncts, sides, get):
    new_row = None
    for (left, right), (ls, rs) in zip(conjuncts, sides):
        vals = []
        for path, side in ((left, ls), (right, rs)):
            if is_canon(path):
                if side == "new":
                    if new_row is None:
                        new_row = {alias: rec}
                    vals.append(get(new_row, path))
                else:
                    vals.append(get(row, path))
            else:
                base = rec if path[0] == alias else row.get(path[0])
                vals.append(resolve(base, path[1:]))
        if canon(vals[0]) != canon(vals[1]):
            return False
    return True


def conflate(q, data, get=resolve):
    rows = [{q.from_alias: rec} for rec in data[q.from_alias]]
    present = [q.from_alias]
    for c in q.conflates:
        alias = c["alias"]
        right = data[alias]
        out = []
        left_matched = [False] * len(rows)
        right_matched = [False] * len(right)
        flavor = c["flavor"]
        if flavor == "INNER" and any(is_canon(x) for pair in c["on"] for x in pair):
            # Spec (Part 4, example 4): a CANON-keyed INTERSECTING conflation keeps
            # unmatched anchor rows (with the conflated side null).
            flavor = "LEFT"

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
                    if join_matches(row, rec, alias, c["on"], c["sides"], get):
                        emit(li, ri)
        else:
            for li, row in enumerate(rows):
                hit = False
                for ri, rec in enumerate(right):
                    if join_matches(row, rec, alias, c["on"], c["sides"], get):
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


def project(records, select, data, alias_rec, get=None, item_value=None):
    get = get or resolve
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
            elif it["kind"] == "scalar":
                out[it["key"]] = item_value(row, it)
            else:
                out[it["key"]] = get(row, it["path"])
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


def outer_lookup(frames, alias, path, present=False):
    for frame in reversed(frames):
        if alias in frame:
            return (resolve_present if present else resolve)(frame[alias], path)
    return _MISSING if present else None


def make_getters(q, frames=()):
    """Build field accessors that understand qualified refs, CANON and UPTREE."""
    anchor = q.from_alias
    if q.conflates:
        local_get = resolve
        local_present = resolve_present
    else:
        def local_get(rec, path):
            if len(path) >= 2 and path[0] == anchor:
                path = path[1:]
            return resolve(rec, path)

        def local_present(rec, path):
            if len(path) >= 2 and path[0] == anchor:
                path = path[1:]
            return resolve_present(rec, path)

    def base_get(rec, path):
        if path[0] == OUTER_TAG:
            return outer_lookup(frames, path[1], path[2:])
        return local_get(rec, path)

    def base_present(rec, path):
        if path[0] == OUTER_TAG:
            return outer_lookup(frames, path[1], path[2:], True)
        return local_present(rec, path)

    decls = q.decls
    strict = bool(q.gloss and q.gloss["strict"])

    def canon_value(row, name):
        d = decls[name]
        first = None
        found = False
        for cand in d["cands"]:
            v = base_get(row, cand)
            if v is None:
                continue
            if not found:
                first, found = v, True
                if not strict:
                    break
            elif canon(v) != canon(first):
                fail("RuntimeError", f"conflict in CANON.{name}")
        if not found:
            return d["default"]
        return first

    def get(row, path):
        if is_canon(path):
            return canon_value(row, path[1])
        return base_get(row, path)

    def get_present(row, path):
        if is_canon(path):
            v = canon_value(row, path[1])
            return _MISSING if v is None else v
        return base_present(row, path)

    def check_strict(row):
        if strict:
            for name in decls:
                canon_value(row, name)

    return get, get_present, check_strict


class Context:
    def __init__(self, sources):
        self.sources = sources
        self.cache = {}

    def load(self, alias):
        if alias not in self.cache:
            self.cache[alias] = read_records(self.sources[alias])
        return self.cache[alias]


class Evaluator:
    def __init__(self, q, ctx, frames, get):
        self.q, self.ctx, self.frames, self.get = q, ctx, list(frames), get

    def frame_of(self, row):
        if self.q.conflates:
            return row if isinstance(row, dict) else {}
        return {self.q.from_alias: row}

    def column(self, sub, row):
        rows = execute(sub, self.ctx, self.frames + [self.frame_of(row)])
        return [next(iter(r.values()), None) for r in rows]

    def scalar(self, sub, row):
        vals = self.column(sub, row)
        if not vals:
            return None
        if len(vals) > 1:
            fail("RuntimeError", "scalar subquery returned more than one row")
        return vals[0]

    def value(self, node, row):
        k = node[0]
        if k == "LIT":
            return node[1]
        if k == "FIELD":
            return self.get(row, node[1])
        return self.scalar(node[1], row)


def execute(q, ctx, frames=()):
    data = {al: ctx.load(al) for al in query_aliases(q)}
    select, where, group_by = q.select, q.where, q.group_by
    star_data = dict(data)
    get, get_present, check_strict = make_getters(q, frames)
    ev = Evaluator(q, ctx, frames, get)
    anchor = q.from_alias

    def item_value(row, it):
        return ev.scalar(it["query"], row)

    def anchor_only(f):
        if is_outer(f):
            return True
        if is_canon(f):
            return all(c[0] == anchor or is_outer(c) for c in q.decls[f[1]]["cands"])
        return f[0] == anchor

    if q.conflates:
        nested_refs = set()
        for t in where_tables(where):
            nested_refs |= outer_refs(t)
        for v in where_values(where):
            if v[0] == "SCALAR":
                nested_refs |= outer_refs(v[1])
        others = set(query_aliases(q)) - {anchor}
        if (where is not None and all(anchor_only(f) for f in where_fields(where))
                and not (nested_refs & others)):
            # WHERE belongs to the anchor (it precedes CONFLATE in the grammar):
            # filter anchor rows before conflation so outer joins still
            # preserve the other side's rows.
            data[anchor] = [rec for rec in data[anchor] if evaluate(where, {anchor: rec}, ev)]
            where = None
        records = conflate(q, data, get)

        def alias_rec(row, alias):
            return row.get(alias)
    else:
        records = data[anchor]

        def alias_rec(row, alias):
            return row
    if where is not None:
        records = [rec for rec in records if evaluate(where, rec, ev)]
    for rec in records:
        check_strict(rec)
    if select is None:
        return list(records)
    if group_by is not None or any(it["kind"] == "agg" for it in select):
        return aggregate(records, select, group_by, get, get_present, item_value)
    return project(records, select, star_data, alias_rec, get, item_value)


def run(argv):
    opts = parse_args(argv)
    q = Parser(opts["query"]).parse_query()
    validate_query(q, opts["sources"])
    ctx = Context(opts["sources"])
    def preload(query):
        for al in query_aliases(query):
            ctx.load(al)
        for sub, _ in subqueries(query):
            preload(sub)

    preload(q)
    rows = execute(q, ctx)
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
    "RuntimeError": "E_RUNTIME",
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
