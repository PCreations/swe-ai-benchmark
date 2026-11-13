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
OPERATORS = (":=", "<=", ">=", "!=", "=", "<", ">")
CANON_TAG = "\x00CANON"
OUTER_TAG = "\x00UPTREE"


def fmt_path(path):
    if path and path[0] == CANON_TAG:
        return "CANON." + path[1]
    if path and path[0] == OUTER_TAG:
        return "UPTREE." + ".".join(path[1:])
    return ".".join(path)


def is_outer(path):
    return bool(path) and path[0] == OUTER_TAG


def is_canon(path):
    return bool(path) and path[0] == CANON_TAG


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
        if c in "(),.*{}|[]":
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
    def __init__(self, select, where, group_by=None, source="logs", conflates=None,
                 gloss=None, strict=False):
        # select: None for '*', else list of items:
        #   ("field", path, key), ("agg", func, path_or_None, key), ("star", alias)
        self.select = select
        self.where = where
        self.group_by = group_by  # None or list of path tuples
        self.source = source  # anchor alias
        # conflates: list of (flavor, alias, [(left_path, right_path, pos), ...])
        self.conflates = conflates or []
        # gloss: None or dict name -> (candidates list of paths, default)
        self.gloss = gloss
        self.strict = strict

    @property
    def is_aggregate(self):
        return self.select is not None and any(it[0] == "agg" for it in self.select)


def semantic_error(message, pos=None):
    if pos is None:
        return LogQLError("SemanticError", message)
    return LogQLError("SemanticError", message, position=pos)


class Parser:
    def __init__(self, tokens, src=""):
        self.tokens = tokens
        self.src = src
        self.i = 0
        self.depth = 0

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

    def parse_query(self, sub=False):
        self.expect_kw("SELECT")
        select = self.parse_select_list()
        self.expect_kw("FROM")
        tok = self.peek()
        if tok.kind != "IDENT":
            self.fail("source alias")
        source = self.advance().value
        where = None
        gloss, strict = None, False
        if sub and self.is_word("GLOSS"):
            # inside subqueries GLOSS may also precede WHERE
            gloss, strict = self.parse_gloss()
        if self.is_kw("WHERE"):
            self.advance()
            where = self.parse_or()
        if gloss is None and self.is_word("GLOSS"):
            gloss, strict = self.parse_gloss()
        conflates = []
        while self.is_word("CONFLATE"):
            conflates.append(self.parse_conflate())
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
                        f"duplicate field in GROUP BY: {fmt_path(path)}", tok.pos
                    )
                seen.add(path)
                group_by.append(path)
                if self.is_punct(","):
                    self.advance()
                    continue
                break
        if not sub and self.peek().kind != "EOF":
            self.fail("end of query")
        query = Query(select, where, group_by, source, conflates, gloss, strict)
        validate(query, group_pos)
        return query

    def is_word(self, word):
        tok = self.peek()
        return tok.kind == "IDENT" and tok.value.upper() == word

    def parse_gloss(self):
        self.advance()  # GLOSS
        strict = False
        if self.is_word("STRICT"):
            self.advance()
            strict = True
        self.expect_punct("{")
        decls = {}
        while True:
            tok = self.peek()
            if tok.kind != "IDENT":
                self.fail("canonical label name")
            name = self.advance().value
            if name in decls:
                raise semantic_error(f"CANON.{name} is declared more than once", tok.pos)
            op = self.peek()
            if op.kind != "OP" or op.value != ":=":
                self.fail("':='")
            self.advance()
            cands = []
            while True:
                ctok = self.peek()
                path = self.parse_field_ref(allow_canon=False)
                if len(path) < 2:
                    raise semantic_error(
                        f"candidate '{fmt_path(path)}' for CANON.{name} must be qualified with a source alias",
                        ctok.pos,
                    )
                cands.append(path)
                if self.is_punct("|"):
                    self.advance()
                    continue
                break
            default = None
            if self.is_word("DEFAULT"):
                self.advance()
                default = self.parse_literal()
            decls[name] = (cands, default)
            if self.is_punct(","):
                self.advance()
                continue
            break
        self.expect_punct("}")
        return decls, strict

    def parse_conflate(self):
        self.advance()  # CONFLATE
        flavor = "INNER"
        if self.is_word("INTERSECTING"):
            self.advance()
        elif self.is_word("PRESERVING"):
            self.advance()
            tok = self.peek()
            if tok.kind == "IDENT" and tok.value.upper() in ("LEFT", "RIGHT", "BOTH"):
                flavor = self.advance().value.upper()
            else:
                self.fail("LEFT, RIGHT or BOTH")
        tok = self.peek()
        if tok.kind != "IDENT":
            self.fail("source alias")
        alias = self.advance().value
        if not self.is_word("UPON"):
            self.fail("UPON")
        self.advance()
        conjuncts = []
        while True:
            left = self.parse_field_ref()
            tok = self.peek()
            if tok.kind != "OP" or tok.value != "=":
                self.fail("'='")
            self.advance()
            right = self.parse_field_ref()
            conjuncts.append((left, right, tok.pos))
            if self.is_kw("AND"):
                self.advance()
                continue
            break
        return (flavor, alias, conjuncts)

    def parse_select_list(self):
        if self.is_punct("*"):
            self.advance()
            return None
        items = []
        seen = set()
        while True:
            tok = self.peek()
            item = self.parse_select_item()
            key = ("*", item[1]) if item[0] == "star" else item[-1]
            if key in seen:
                raise semantic_error(f"duplicate output key in select list: {key}", tok.pos)
            seen.add(key)
            items.append(item)
            if self.is_punct(","):
                self.advance()
                continue
            break
        return items

    def peek_next(self):
        return self.tokens[self.i + 1] if self.i + 1 < len(self.tokens) else self.tokens[-1]

    def at_pocket(self):
        nxt = self.peek_next()
        return self.is_word("POCKET") and nxt.kind == "PUNCT" and nxt.value in ("(", "[")

    def parse_pocket(self, kind, single_column=True):
        """Parse POCKET(<query>) (kind '(') or POCKET[<query>] (kind '[')."""
        if not self.at_pocket():
            self.fail("POCKET[<query>]" if kind == "[" else "POCKET(<query>)")
        if self.peek_next().value != kind:
            what = "table subquery POCKET[...]" if kind == "(" else "scalar subquery POCKET(...)"
            raise parse_error(f"{what} is not allowed here", self.peek().pos)
        self.advance()
        self.advance()
        start = self.peek().pos
        self.depth += 1
        query = self.parse_query(sub=True)
        self.depth -= 1
        close = ")" if kind == "(" else "]"
        end = self.expect_punct(close).pos
        text = self.src[start:end].strip()
        if single_column:
            sel = query.select
            if sel is None or len(sel) != 1 or sel[0][0] == "star":
                raise semantic_error("subquery must select exactly one column", start)
        return query, text

    def parse_select_item(self):
        tok = self.peek()
        nxt = self.peek_next()
        if self.at_pocket():
            query, text = self.parse_pocket("(")
            return ("scalar", query, self.parse_alias(text))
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
            default = f"{func}({'*' if path is None else fmt_path(path)})"
            return ("agg", func, path, self.parse_alias(default))
        path = self.parse_field_ref(allow_star=True)
        if path[-1] == "*":
            return ("star", path[0])
        return ("field", path, self.parse_alias(fmt_path(path)))

    def parse_alias(self, default):
        if not self.is_kw("AS"):
            return default
        self.advance()
        tok = self.peek()
        if tok.kind != "IDENT":
            self.fail("alias identifier")
        self.advance()
        return tok.value

    def parse_field_ref(self, allow_star=False, allow_canon=True):
        tok = self.peek()
        if tok.kind != "IDENT":
            self.fail("field reference")
        if tok.value == "CANON" and allow_canon:
            self.advance()
            self.expect_punct(".")
            ntok = self.peek()
            if ntok.kind != "IDENT":
                self.fail("canonical label name after 'CANON.'")
            self.advance()
            if self.is_punct("."):
                self.fail("end of canonical reference")
            return (CANON_TAG, ntok.value)
        if tok.value.upper() == "UPTREE":
            self.advance()
            self.expect_punct(".")
            atok = self.peek()
            if atok.kind != "IDENT":
                self.fail("source alias after 'UPTREE.'")
            self.advance()
            if not self.is_punct("."):
                self.fail("'.' and a field name after 'UPTREE.<alias>'")
            parts = [OUTER_TAG, atok.value]
            while self.is_punct("."):
                self.advance()
                ftok = self.peek()
                if ftok.kind != "IDENT":
                    self.fail("identifier after '.'")
                parts.append(self.advance().value)
            return tuple(parts)
        parts = [self.advance().value]
        while self.is_punct("."):
            self.advance()
            tok = self.peek()
            if allow_star and len(parts) == 1 and tok.kind == "PUNCT" and tok.value == "*":
                self.advance()
                parts.append("*")
                break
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
        if self.is_word("BEHOLDS"):
            self.advance()
            query, _text = self.parse_pocket("[", single_column=False)
            return ("exists", query)
        return self.parse_predicate()

    def parse_value(self, left):
        tok = self.peek()
        if self.at_pocket():
            query, text = self.parse_pocket("(")
            return ("scalar", query, text)
        if tok.kind == "IDENT":
            path = self.parse_field_ref()
            if not left and not (is_canon(path) or is_outer(path) or len(path) >= 2):
                raise parse_error(
                    f"expected literal, got {fmt_path(path)!r}", tok.pos
                )
            return ("path", path)
        if left:
            self.fail("field reference")
        return ("lit", self.parse_literal())

    def parse_predicate(self):
        left = self.parse_value(left=True)
        if self.is_word("AMONGST"):
            self.advance()
            query, _text = self.parse_pocket("[")
            return ("in", left, query)
        tok = self.peek()
        if tok.kind != "OP" or tok.value == ":=":
            self.fail("comparison operator")
        op = self.advance().value
        for word, kind in (("EITHERWISE", "any"), ("EVERYWISE", "all")):
            if self.is_word(word):
                self.advance()
                query, _text = self.parse_pocket("[")
                return (kind, left, op, query)
        right = self.parse_value(left=False)
        return ("cmp", left, op, right)

    def parse_literal(self):
        tok = self.peek()
        if tok.kind in ("NUMBER", "STRING"):
            self.advance()
            return tok.value
        if tok.kind == "KW" and tok.value in ("TRUE", "FALSE", "NULL"):
            self.advance()
            return {"TRUE": True, "FALSE": False, "NULL": None}[tok.value]
        self.fail("literal")


def _vexpr_paths(v):
    if v[0] == "path":
        yield v[1]


def _where_paths(expr):
    if expr is None:
        return
    kind = expr[0]
    if kind == "cmp":
        yield from _vexpr_paths(expr[1])
        yield from _vexpr_paths(expr[3])
    elif kind in ("in", "any", "all"):
        yield from _vexpr_paths(expr[1])
    elif kind in ("and", "or"):
        yield from _where_paths(expr[1])
        yield from _where_paths(expr[2])


def _where_subqueries(expr):
    if expr is None:
        return
    kind = expr[0]
    if kind == "cmp":
        for v in (expr[1], expr[3]):
            if v[0] == "scalar":
                yield v[1]
    elif kind == "exists":
        yield expr[1]
    elif kind in ("in", "any", "all"):
        if expr[1][0] == "scalar":
            yield expr[1][1]
        yield expr[-1]
    elif kind in ("and", "or"):
        yield from _where_subqueries(expr[1])
        yield from _where_subqueries(expr[2])


def query_aliases(query):
    return [query.source] + [c[1] for c in query.conflates]


def all_queries(query):
    """The query and every nested subquery."""
    yield query
    for it in query.select or ():
        if it[0] == "scalar":
            yield from all_queries(it[1])
    for sub in _where_subqueries(query.where):
        yield from all_queries(sub)


def _query_paths(query):
    """Yield every field/canon path referenced by the query (outside GLOSS)."""
    for it in query.select or ():
        if it[0] == "field":
            yield it[1]
        elif it[0] == "agg" and it[2] is not None:
            yield it[2]
    yield from query.group_by or ()
    yield from _where_paths(query.where)
    for _flavor, _alias, conjuncts in query.conflates:
        for left, right, _pos in conjuncts:
            yield left
            yield right


def validate_canon(query):
    gloss = query.gloss or {}
    for p in _query_paths(query):
        if is_canon(p) and p[1] not in gloss:
            raise semantic_error(f"CANON.{p[1]} is not declared in GLOSS")


def path_aliases(query, path):
    """Set of source aliases a path depends on."""
    if is_canon(path):
        return {c[0] for c in query.gloss[path[1]][0] if not is_outer(c)}
    if is_outer(path):
        return set()
    return {path[0]}


def validate_sources(query, bound, outer=frozenset()):
    """Check that every alias used by the query is bound and qualification rules hold.

    ``outer`` is the set of aliases bound by enclosing queries (for UPTREE).
    """
    validate_canon(query)
    aliases = query_aliases(query)
    seen = set()
    for a in aliases:
        if a in seen:
            raise semantic_error(f"alias '{a}' is used more than once")
        seen.add(a)
        if a not in bound:
            raise semantic_error(f"unknown source alias '{a}'")
    outer_paths = [p for p in _query_paths(query) if is_outer(p)]
    for _name, (cands, _default) in (query.gloss or {}).items():
        outer_paths.extend(c for c in cands if is_outer(c))
    for p in outer_paths:
        if p[1] not in outer:
            if not outer:
                raise semantic_error(
                    f"'{fmt_path(p)}' is not allowed outside a subquery"
                )
            raise semantic_error(
                f"'{fmt_path(p)}': alias '{p[1]}' is not bound in any enclosing query"
            )
    for it in query.select or ():
        if it[0] == "scalar":
            validate_sources(it[1], bound, frozenset(outer) | seen)
    for sub in _where_subqueries(query.where):
        validate_sources(sub, bound, frozenset(outer) | {query.source})
    conflate = bool(query.conflates)
    for it in query.select or ():
        if it[0] == "star" and it[1] not in seen:
            raise semantic_error(f"unknown source alias '{it[1]}' in '{it[1]}.*'")
    for name, (cands, _default) in (query.gloss or {}).items():
        for c in cands:
            if not is_outer(c) and c[0] not in seen:
                raise semantic_error(
                    f"candidate '{fmt_path(c)}' for CANON.{name} uses unknown alias '{c[0]}'"
                )
    for p in _where_paths(query.where):
        if is_canon(p):
            bad = path_aliases(query, p) - {query.source}
            if bad:
                raise semantic_error(
                    f"CANON.{p[1]} cannot be used in WHERE: its candidates reference "
                    f"non-anchor alias(es) {', '.join(sorted(bad))}"
                )
    if not conflate:
        return

    def check(path, allowed, what):
        if is_canon(path) or is_outer(path):
            return
        if len(path) < 2:
            raise semantic_error(
                f"field reference '{'.'.join(path)}' in {what} must be qualified with a source alias"
            )
        if path[0] not in allowed:
            raise semantic_error(
                f"field reference '{'.'.join(path)}' in {what} uses unknown or out-of-scope alias '{path[0]}'"
            )

    for it in query.select:
        if it[0] == "field":
            check(it[1], seen, "SELECT")
        elif it[0] == "agg" and it[2] is not None:
            check(it[2], seen, "aggregate argument")
    for p in query.group_by or ():
        check(p, seen, "GROUP BY")
    for p in _where_paths(query.where):
        check(p, {query.source}, "WHERE (only the FROM alias may be referenced)")
    for i, (_flavor, alias, conjuncts) in enumerate(query.conflates):
        scope = set(aliases[: i + 2])
        for left, right, pos in conjuncts:
            check(left, scope, "UPON")
            check(right, scope, "UPON")
            if (not is_canon(left) and not is_canon(right) and not is_outer(left)
                    and not is_outer(right) and left[0] == right[0]):
                raise semantic_error(
                    "UPON equality must compare fields of two different aliases", pos
                )


def validate(query, group_pos=None):
    """Semantic checks that need the whole query."""
    if query.select is None:
        if query.conflates:
            raise semantic_error("SELECT * cannot be used with CONFLATE; use <alias>.*")
        if query.group_by is not None:
            raise semantic_error("SELECT * cannot be used with GROUP BY", group_pos)
        return
    stars = {it[1] for it in query.select if it[0] == "star"}
    if stars:
        if query.is_aggregate or query.group_by is not None:
            raise semantic_error("<alias>.* cannot be used with aggregates or GROUP BY")
        for it in query.select:
            if it[0] == "field" and len(it[1]) == 2 and it[1][0] in stars and it[2] == ".".join(it[1]):
                raise semantic_error(f"duplicate output key '{it[2]}'")
    if not query.is_aggregate and query.group_by is None:
        return
    grouped = set(query.group_by or ())
    for it in query.select:
        if it[0] == "field" and it[1] not in grouped:
            raise semantic_error(
                f"field {'.'.join(it[1])} must appear in GROUP BY or be aggregated"
            )


def parse_query(src, bound=None):
    query = Parser(tokenize(src), src).parse_query()
    validate_sources(query, {"logs"} if bound is None else bound)
    return query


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
    if vk == "complex":
        if op == "=":
            return deep_key(value) == deep_key(lit)
        if op == "!=":
            return deep_key(value) != deep_key(lit)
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


def execute_grouped(query, records, get=resolve, scalar=None):
    group_by = query.group_by or []
    gb_index = {p: i for i, p in enumerate(group_by)}
    items = query.select
    groups = {}  # key tuple -> (group values, list of Agg or None)
    for rec in records:
        vals = []
        for p in group_by:
            v = get(rec, p)
            vals.append(None if isinstance(v, (dict, list)) else v)
        key = tuple(group_key(v) for v in vals)
        entry = groups.get(key)
        if entry is None:
            entry = (vals, [Agg(it[1]) if it[0] == "agg" else None for it in items], rec)
            groups[key] = entry
        for it, agg in zip(items, entry[1]):
            if agg is not None:
                if it[2] is None:  # COUNT(*)
                    agg.count += 1
                else:
                    v = get(rec, it[2])
                    if v is None and it[1] == "UNIQUE" and is_canon(it[2]):
                        continue  # unresolved canonical labels are not collected
                    agg.add(v)
    if not groups and not group_by:
        groups[()] = ([], [Agg(it[1]) if it[0] == "agg" else None for it in items], {})
    out = []
    for vals, aggs, first in groups.values():
        row = {}
        for it, agg in zip(items, aggs):
            if it[0] == "scalar":
                row[it[2]] = scalar(it[1], first)
            elif agg is None:
                row[it[2]] = vals[gb_index[it[1]]]
            else:
                row[it[3]] = agg.result()
        out.append(row)
    return out


def make_getter(query, env=None):
    """Value lookup for wrapped rows (alias -> record) with CANON and UPTREE support."""
    gloss = query.gloss or {}
    strict = query.strict
    anchor = query.source
    aliases = {anchor} | {c[1] for c in query.conflates}
    standalone = not query.conflates
    env = env or {}

    def get_plain(row, path):
        if path[0] == OUTER_TAG:
            return resolve(env.get(path[1]), path[2:])
        if path[0] in aliases and (len(path) >= 2 or not standalone):
            return resolve(row, path)
        if standalone:  # unqualified reference against the single source
            return resolve(row.get(anchor), path)
        return resolve(row, path)

    def get(row, path):
        if not is_canon(path):
            return get_plain(row, path)
        cands, default = gloss[path[1]]
        found = None
        have = False
        for c in cands:
            v = get_plain(row, c)
            if v is None:
                continue
            if not have:
                found, have = v, True
                if not strict:
                    break
            elif deep_key(v) != deep_key(found):
                raise LogQLError("RuntimeError", f"LOGQL_ERROR: conflict in CANON.{path[1]}",
                                 code="E_RUNTIME")
        return found if have else default

    return get


def conflate(rows, right_records, flavor, alias, conjuncts, get=resolve, aliases_of=None):
    """Join combined rows (alias -> record) with right_records."""
    # Conjuncts with one side only on the new alias and the other side not
    # touching it drive a hash join; the rest are evaluated per candidate pair.
    if aliases_of is None:
        aliases_of = lambda p: {p[0]}  # noqa: E731
    keyed, residual = [], []
    for left, right, _pos in conjuncts:
        la, ra = aliases_of(left), aliases_of(right)
        if ra == {alias} and alias not in la:
            keyed.append((left, right))
        elif la == {alias} and alias not in ra:
            keyed.append((right, left))
        else:
            residual.append((left, right))
    index = {}
    for j, rec in enumerate(right_records):
        wrapped = {alias: rec}
        key = tuple(deep_key(get(wrapped, rp)) for _lp, rp in keyed)
        index.setdefault(key, []).append(j)
    all_idx = list(range(len(right_records)))
    out, unmatched_left = [], []
    matched_right = set()
    for row in rows:
        if keyed:
            key = tuple(deep_key(get(row, lp)) for lp, _rp in keyed)
            candidates = index.get(key, ())
        else:
            candidates = all_idx
        hit = False
        for j in candidates:
            combined = dict(row)
            combined[alias] = right_records[j]
            if all(deep_key(get(combined, l)) == deep_key(get(combined, r)) for l, r in residual):
                out.append(combined)
                matched_right.add(j)
                hit = True
        if not hit and flavor in ("LEFT", "BOTH"):
            nrow = dict(row)
            nrow[alias] = None
            unmatched_left.append(nrow)
    out.extend(unmatched_left)
    if flavor in ("RIGHT", "BOTH"):
        for j, rec in enumerate(right_records):
            if j not in matched_right:
                out.append({alias: rec})
    return out


def _star_keys(records):
    keys = {}
    for rec in records:
        for k in rec:
            keys.setdefault(k, None)
    return list(keys)


class Context:
    """Shared execution state: loaded sources (each file is read once)."""

    def __init__(self, sources):
        self.sources = sources
        self.loaded = {}

    def load(self, alias):
        if alias not in self.loaded:
            self.loaded[alias] = list(iter_records(self.sources[alias]))
        return self.loaded[alias]


def execute(query, sources, ctx=None, env=None):
    if ctx is None:
        ctx = Context(sources)
        # read every referenced source up front so I/O errors are deterministic
        for q in all_queries(query):
            for alias in query_aliases(q):
                ctx.load(alias)
    env = env or {}
    load = ctx.load
    get = make_getter(query, env)
    own_aliases = query_aliases(query)

    def sub_env(row):
        e = dict(env)
        for a in own_aliases:
            e[a] = row.get(a)
        return e

    def run_sub(sub, row):
        return execute(sub, sources, ctx, sub_env(row))

    def column(sub, row):
        return [next(iter(r.values())) if r else None for r in run_sub(sub, row)]

    def scalar(sub, row):
        rows = run_sub(sub, row)
        if not rows:
            return None
        if len(rows) > 1:
            raise LogQLError(
                "RuntimeError",
                f"scalar subquery returned {len(rows)} rows (expected at most one)",
                code="E_RUNTIME",
            )
        return next(iter(rows[0].values()))

    def value(v, row):
        kind = v[0]
        if kind == "path":
            return get(row, v[1])
        if kind == "lit":
            return v[1]
        return scalar(v[1], row)

    def ev(expr, row):
        kind = expr[0]
        if kind == "cmp":
            return compare(value(expr[1], row), expr[2], value(expr[3], row))
        if kind == "and":
            return ev(expr[1], row) and ev(expr[2], row)
        if kind == "or":
            return ev(expr[1], row) or ev(expr[2], row)
        if kind == "exists":
            return bool(run_sub(expr[1], row))
        if kind == "in":
            v = deep_key(value(expr[1], row))
            return any(deep_key(x) == v for x in column(expr[2], row))
        if kind == "any":
            v = value(expr[1], row)
            return any(compare(v, expr[2], x) for x in column(expr[3], row))
        if kind == "all":
            v = value(expr[1], row)
            return all(compare(v, expr[2], x) for x in column(expr[3], row))
        raise AssertionError(f"unknown node {kind}")

    anchor = query.source
    rows = []
    for rec in load(anchor):
        row = {anchor: rec}
        if query.where is None or ev(query.where, row):
            rows.append(row)
    aliases_of = lambda p: path_aliases(query, p)  # noqa: E731
    for flavor, alias, conjuncts in query.conflates:
        rows = conflate(rows, load(alias), flavor, alias, conjuncts, get, aliases_of)
    if query.is_aggregate or query.group_by is not None:
        return execute_grouped(query, rows, get, scalar)
    if query.select is None:
        if not query.conflates:
            return [row[anchor] for row in rows]
        return rows
    star_keys = {it[1]: _star_keys(load(it[1])) for it in query.select if it[0] == "star"}
    out = []
    for row in rows:
        o = {}
        for it in query.select:
            if it[0] == "star":
                rec = row.get(it[1])
                if not isinstance(rec, dict):
                    rec = {}
                for k in star_keys[it[1]]:
                    o[f"{it[1]}.{k}"] = rec.get(k)
            elif it[0] == "scalar":
                o[it[2]] = scalar(it[1], row)
            else:
                o[it[2]] = get(row, it[1])
        out.append(o)
    return out


# ---------------------------------------------------------------- CLI


class _ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise LogQLError("UsageError", message)


def build_sources(args):
    bindings = []
    if args.log_file is not None:
        bindings.append(("logs", args.log_file))
    for spec in args.source:
        alias, sep, path = spec.partition("=")
        alias = alias.strip()
        if not sep or not alias or not path:
            raise LogQLError("UsageError", f"invalid --source value {spec!r}; expected <alias>=<path>")
        if not _is_ident_start(alias[0]) or not all(_is_ident_char(c) for c in alias):
            raise LogQLError("UsageError", f"invalid source alias {alias!r}")
        bindings.append((alias, path))
    sources = {}
    for alias, path in bindings:
        if alias in sources and sources[alias] != path:
            raise semantic_error(f"conflicting bindings for source alias '{alias}'")
        sources[alias] = path
    return sources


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
    parser.add_argument("--log-file")
    parser.add_argument("--source", action="append", default=[])
    parser.add_argument("--query", required=True)
    parser.add_argument("--output")
    try:
        args = parser.parse_args(argv)
        sources = build_sources(args)
        query = parse_query(args.query, set(sources))
        result = execute(query, sources)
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
