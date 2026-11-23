#!/usr/bin/env python3
"""LogQL: SQL-like queries (filter, aggregate, CONFLATE joins) over NDJSON files."""
import json
import re
import sys


class LogQLError(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def fail(code, message, **details):
    raise LogQLError(code, message, **details)


# ---------------------------------------------------------------- lexer

KEYWORDS = {"SELECT", "FROM", "WHERE", "AND", "OR", "TRUE", "FALSE", "NULL"}
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
NUMBER_RE = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?")
OPS = [":=", "<=", ">=", "!=", "=", "<", ">"]


class Token:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind  # KW, IDENT, NUMBER, STRING, OP, PUNCT, EOF
        self.value = value
        self.pos = pos

    def __repr__(self):
        return "Token(%s,%r,%d)" % (self.kind, self.value, self.pos)


def tokenize(src):
    tokens = []
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        if c.isspace():
            i += 1
            continue
        if c in "(),.*{}|[]":
            tokens.append(Token("PUNCT", c, i))
            i += 1
            continue
        matched_op = None
        for op in OPS:
            if src.startswith(op, i):
                matched_op = op
                break
        if matched_op:
            tokens.append(Token("OP", matched_op, i))
            i += len(matched_op)
            continue
        if c == '"':
            start = i
            i += 1
            buf = []
            while True:
                if i >= n:
                    fail("PARSE_ERROR", "unterminated string literal", position=start)
                ch = src[i]
                if ch == "\\":
                    if i + 1 >= n:
                        fail("PARSE_ERROR", "unterminated string literal", position=start)
                    nxt = src[i + 1]
                    if nxt in ('"', "\\"):
                        buf.append(nxt)
                        i += 2
                        continue
                    fail("PARSE_ERROR", "invalid escape sequence '\\%s'" % nxt, position=i)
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
                fail("PARSE_ERROR", "invalid number literal", position=i)
            end = m.end()
            # Reject things like 01, 1., 1e5, 1abc
            if end < n and (src[end].isalnum() or src[end] in "_."):
                fail("PARSE_ERROR", "invalid number literal", position=i)
            text = m.group(0)
            value = float(text) if m.group(2) else int(text)
            tokens.append(Token("NUMBER", value, i))
            i = end
            continue
        m = IDENT_RE.match(src, i)
        if m:
            word = m.group(0)
            if word.upper() in KEYWORDS:  # GROUP/BY/AS handled contextually
                tokens.append(Token("KW", word.upper(), i))
            else:
                tokens.append(Token("IDENT", word, i))
            i = m.end()
            continue
        fail("PARSE_ERROR", "unexpected character %r" % c, position=i)
    tokens.append(Token("EOF", None, n))
    return tokens


# ---------------------------------------------------------------- parser
# AST:
#   ("pred", path_tuple, op, literal_value)
#   ("and", left, right)
#   ("or", left, right)


class Parser:
    def __init__(self, src):
        self.src = src
        self.tokens = tokenize(src)
        self.i = 0

    def peek(self):
        return self.tokens[self.i]

    def advance(self):
        t = self.tokens[self.i]
        if t.kind != "EOF":
            self.i += 1
        return t

    def describe(self, t):
        if t.kind == "EOF":
            return "end of query"
        return repr(t.value)

    def error(self, expected):
        t = self.peek()
        fail("PARSE_ERROR", "expected %s but found %s" % (expected, self.describe(t)),
             position=t.pos)

    def expect_kw(self, kw):
        t = self.peek()
        if t.kind == "KW" and t.value == kw:
            return self.advance()
        self.error(kw)

    def is_kw(self, kw):
        t = self.peek()
        return t.kind == "KW" and t.value == kw

    def is_punct(self, p, offset=0):
        t = self.tokens[min(self.i + offset, len(self.tokens) - 1)]
        return t.kind == "PUNCT" and t.value == p

    def is_word(self, word, offset=0):
        t = self.tokens[min(self.i + offset, len(self.tokens) - 1)]
        return t.kind == "IDENT" and t.value.upper() == word

    def parse_ident(self, what):
        t = self.peek()
        if t.kind != "IDENT":
            self.error(what)
        return self.advance()

    def parse_query(self, terminator=None):
        self.expect_kw("SELECT")
        select = self.parse_select_list()
        self.expect_kw("FROM")
        from_tok = self.parse_ident("source alias")
        where = None
        where_before = False
        gloss = None
        conflates = []
        while True:
            if where is None and self.is_kw("WHERE"):
                self.advance()
                where = self.parse_or()
                where_before = not conflates
            elif gloss is None and self.is_word("GLOSS"):
                gloss = self.parse_gloss()
            elif self.is_word("CONFLATE"):
                conflates.append(self.parse_conflate())
            else:
                break
        group_by = None
        if self.is_word("GROUP"):
            self.advance()
            if not self.is_word("BY"):
                self.error("BY")
            self.advance()
            group_by = []
            while True:
                start = self.peek().pos
                path = self.parse_field_ref()
                group_by.append((path, start))
                if self.is_punct(","):
                    self.advance()
                    continue
                break
        if terminator is None:
            if self.peek().kind != "EOF":
                self.error("end of query")
        elif not self.is_punct(terminator):
            self.error("'%s'" % terminator)
        return {"select": select, "from": from_tok, "where": where,
                "where_before": where_before,
                "conflates": conflates, "group_by": group_by, "gloss": gloss}

    def parse_conflate(self):
        self.advance()  # CONFLATE
        flavor = "inner"
        if self.is_word("INTERSECTING"):
            self.advance()
        elif self.is_word("PRESERVING"):
            self.advance()
            if self.is_word("LEFT"):
                flavor = "left"
            elif self.is_word("RIGHT"):
                flavor = "right"
            elif self.is_word("BOTH"):
                flavor = "both"
            else:
                self.error("LEFT, RIGHT or BOTH")
            self.advance()
        alias_tok = self.parse_ident("source alias")
        if not self.is_word("UPON"):
            self.error("UPON")
        self.advance()
        conds = []
        while True:
            lpos = self.peek().pos
            left = self.parse_field_ref()
            t = self.peek()
            if not (t.kind == "OP" and t.value == "="):
                self.error("'='")
            self.advance()
            right = self.parse_field_ref()
            conds.append((left, right, lpos))
            if self.is_kw("AND"):
                self.advance()
                continue
            break
        return (alias_tok, flavor, conds)

    def parse_subquery(self, kind):
        """POCKET '(' query ')' or POCKET '[' query ']' -> ("sub", kind, ast, text, pos)."""
        t = self.advance()  # POCKET
        opener, closer = ("(", ")") if kind == "scalar" else ("[", "]")
        if not self.is_punct(opener):
            self.error("'%s'" % opener)
        self.advance()
        ast = self.parse_query(closer)
        close_tok = self.advance()
        text = self.src[t.pos:close_tok.pos + 1]
        return ("sub", kind, ast, text, t.pos)

    def is_pocket(self, opener):
        return self.is_word("POCKET") and self.is_punct(opener, 1)

    def parse_table_sub(self):
        if not self.is_pocket("["):
            self.error("POCKET[...] table subquery")
        return self.parse_subquery("table")

    def parse_value(self):
        """<value_expr>: field ref, canon ref, outer ref, literal or scalar POCKET."""
        t = self.peek()
        if self.is_pocket("("):
            return self.parse_subquery("scalar")
        if self.is_pocket("["):
            fail("E_PARSE", "table subquery POCKET[...] is only allowed after BEHOLDS, "
                 "AMONGST, EITHERWISE or EVERYWISE", position=t.pos)
        if t.kind in ("NUMBER", "STRING") or (t.kind == "KW" and t.value in
                                              ("TRUE", "FALSE", "NULL")):
            return ("lit", self.parse_literal())
        return ("field", self.parse_field_ref(), t.pos)

    def parse_gloss(self):
        """GLOSS [STRICT] { name := a.x | b.y [DEFAULT lit], ... } -> (strict, decls)."""
        if not self.is_word("GLOSS"):
            return None
        self.advance()
        strict = False
        if self.is_word("STRICT"):
            self.advance()
            strict = True
        if not self.is_punct("{"):
            self.error("'{'")
        self.advance()
        decls = []
        while True:
            name_tok = self.peek()
            if name_tok.kind != "IDENT":
                self.error("canonical label name")
            self.advance()
            t = self.peek()
            if not (t.kind == "OP" and t.value == ":="):
                self.error("':='")
            self.advance()
            cands = []
            while True:
                cpos = self.peek().pos
                path = self.parse_field_ref()
                if path and path[0] == CANON_MARK:
                    fail("E_PARSE", "GLOSS candidates must be qualified field references",
                         position=cpos)
                cands.append((path, cpos))
                if self.is_punct("|"):
                    self.advance()
                    continue
                break
            default = None
            if self.is_word("DEFAULT"):
                self.advance()
                default = self.parse_literal()
            decls.append((name_tok, cands, default))
            if self.is_punct(","):
                self.advance()
                continue
            break
        if not self.is_punct("}"):
            self.error("'}'")
        self.advance()
        return (strict, decls)

    def parse_select_list(self):
        if self.is_punct("*"):
            self.advance()
            return None
        items = []
        while True:
            items.append(self.parse_select_item())
            if self.is_punct(","):
                self.advance()
                continue
            break
        return items

    def parse_select_item(self):
        # Returns (output_name, kind, func, path, pos); kind is "field", "agg" or "star".
        t = self.peek()
        pos = t.pos
        if t.kind == "IDENT" and self.is_punct(".", 1) and self.is_punct("*", 2):
            if t.value.upper() == "CANON":
                fail("E_PARSE", "wildcard CANON.* is not allowed", position=t.pos)
            self.advance()
            self.advance()
            self.advance()
            return (None, "star", None, (t.value,), pos)
        return self.parse_select_item_inner() + (pos,)

    def parse_select_item_inner(self):
        t = self.peek()
        nxt = self.tokens[self.i + 1] if self.i + 1 < len(self.tokens) else None
        if (t.kind == "IDENT" and nxt is not None and nxt.kind == "PUNCT" and nxt.value == "("
                and not self.is_pocket("(")):
            func = t.value.upper()
            if func == "AVERAGE":
                func = "AVG"
            if func not in AGG_FUNCS:
                fail("PARSE_ERROR", "unknown function %r" % t.value, position=t.pos)
            self.advance()
            self.advance()  # '('
            if self.is_punct("*"):
                if func != "COUNT":
                    self.error("field reference")
                self.advance()
                path = None
                arg = "*"
            else:
                path = self.parse_field_ref()
                arg = path_text(path)
            if not self.is_punct(")"):
                self.error("')'")
            self.advance()
            name = "%s(%s)" % (func, arg)
            name = self.parse_as(name)
            return (name, "agg", func, path)
        if t.kind != "IDENT":
            self.error("field reference")
        v = self.parse_value()
        if v[0] == "field":
            name = self.parse_as(path_text(v[1]))
            return (name, "field", None, v[1])
        name = self.parse_as(v[3])
        return (name, "value", None, v)

    def parse_as(self, default):
        if self.is_word("AS"):
            self.advance()
            t = self.peek()
            if t.kind != "IDENT":
                self.error("alias identifier")
            self.advance()
            return t.value
        return default

    def parse_field_ref(self):
        t = self.peek()
        if t.kind != "IDENT":
            self.error("field reference")
        if t.value.upper() == "CANON" and self.is_punct(".", 1):
            self.advance()
            self.advance()
            t = self.peek()
            if t.kind == "PUNCT" and t.value == "*":
                fail("E_PARSE", "wildcard CANON.* is not allowed", position=t.pos)
            if t.kind != "IDENT":
                fail("E_PARSE", "expected canonical label name after 'CANON.'", position=t.pos)
            self.advance()
            if self.is_punct("."):
                fail("E_PARSE", "canonical label reference cannot have sub-fields",
                     position=self.peek().pos)
            return (CANON_MARK, t.value)
        if t.value.upper() == "UPTREE" and self.is_punct(".", 1):
            self.advance()
            self.advance()
            parts = []
            while True:
                t = self.peek()
                if t.kind != "IDENT":
                    self.error("identifier after '.'")
                parts.append(self.advance().value)
                if not self.is_punct("."):
                    break
                self.advance()
            if len(parts) < 2:
                self.error("'.' and field name after UPTREE alias")
            return (UPTREE_MARK,) + tuple(parts)
        parts = [self.advance().value]
        while self.is_punct("."):
            self.advance()
            t = self.peek()
            if t.kind != "IDENT":
                self.error("identifier after '.'")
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
            if not self.is_punct(")"):
                self.error("')'")
            self.advance()
            return expr
        if self.is_word("BEHOLDS") and not self.is_punct(".", 1):
            self.advance()
            return ("exists", self.parse_table_sub())
        return self.parse_predicate()

    def parse_predicate(self):
        left = self.parse_value()
        if self.is_word("AMONGST"):
            self.advance()
            return ("in", left, self.parse_table_sub())
        t = self.peek()
        if t.kind != "OP" or t.value == ":=":
            self.error("comparison operator")
        op = self.advance().value
        if self.is_word("EITHERWISE") and not self.is_punct(".", 1):
            self.advance()
            return ("any", left, op, self.parse_table_sub())
        if self.is_word("EVERYWISE") and not self.is_punct(".", 1):
            self.advance()
            return ("all", left, op, self.parse_table_sub())
        right = self.parse_value()
        return ("cmp", left, op, right)

    def parse_literal(self):
        t = self.peek()
        if t.kind in ("NUMBER", "STRING"):
            self.advance()
            return t.value
        if t.kind == "KW" and t.value in ("TRUE", "FALSE", "NULL"):
            self.advance()
            return {"TRUE": True, "FALSE": False, "NULL": None}[t.value]
        self.error("literal")


AGG_FUNCS = {"COUNT", "SUM", "AVG", "MIN", "MAX", "UNIQUE"}
CANON_MARK = "\x00CANON"
UPTREE_MARK = "\x00UPTREE"   # raw parsed outer reference
OUTER_MARK = "\x00OUTER"     # resolved outer reference: (OUTER_MARK, alias, subpath)
SUB_MARK = "\x00SUB"         # scalar subquery value: (SUB_MARK, plan)
LIT_MARK = "\x00LIT"         # literal value: (LIT_MARK, value)
OUTER_KEY = "\x00env"        # row key holding the enclosing-query bindings


def path_text(path):
    if path and path[0] == CANON_MARK:
        return "CANON." + path[1]
    if path and path[0] == UPTREE_MARK:
        return "UPTREE." + ".".join(path[1:])
    return ".".join(path)


# ---------------------------------------------------------------- analysis


def analyze(ast, sources, outer=()):
    """Validate the parsed query against bound sources and build a plan.

    `outer` is a tuple of alias lists of the enclosing queries (innermost last).
    """
    from_tok = ast["from"]
    anchor = from_tok.value
    if anchor not in sources:
        fail("UNKNOWN_TABLE", "unknown source alias %r" % anchor, position=from_tok.pos)
    multi = bool(ast["conflates"])
    aliases = [anchor]
    for alias_tok, _flavor, _conds in ast["conflates"]:
        a = alias_tok.value
        if a not in sources:
            fail("E_SEMANTIC", "unknown source alias %r" % a, position=alias_tok.pos)
        if a in aliases:
            fail("E_SEMANTIC", "alias %r used more than once" % a, position=alias_tok.pos)
        aliases.append(a)
    all_aliases = set(aliases)
    outer_aliases = set()

    def outer_bound(alias):
        return any(alias in lvl for lvl in outer)

    def outer_ref(path, pos):
        if not outer_bound(path[1]):
            fail("E_SEMANTIC", "UPTREE.%s: alias %r is not bound in any enclosing query"
                 % (".".join(path[1:]), path[1]), position=pos)
        outer_aliases.add(path[1])
        return (OUTER_MARK, path[1], tuple(path[2:]))

    def subplan(sub, single):
        _tag, kind, sub_ast, text, spos = sub
        sp = analyze(sub_ast, sources, tuple(outer) + (tuple(aliases),))
        all_aliases.update(sp["all_aliases"])
        outer_aliases.update(sp["outer_aliases"] - set(aliases))
        if single:
            sel = sp["select"]
            if sel is None or len(sel) != 1 or sel[0][1] == "star":
                fail("E_SEMANTIC", "%s subquery must select exactly one column: %s"
                     % (kind, text), position=spos)
        return sp

    canons = {}
    gloss = ast.get("gloss")
    if gloss is not None:
        strict, decls = gloss
        for name_tok, cands, default in decls:
            name = name_tok.value
            if name in canons:
                fail("E_SEMANTIC", "CANON.%s is declared more than once" % name,
                     position=name_tok.pos)
            resolved = []
            for path, cpos in cands:
                if path and path[0] == UPTREE_MARK:
                    resolved.append(outer_ref(path, cpos))
                    continue
                if len(path) < 2 or path[0] not in aliases:
                    fail("E_SEMANTIC", "unknown alias in GLOSS candidate %r for CANON.%s"
                         % (".".join(path), name), position=cpos)
                resolved.append((path[0], tuple(path[1:])))
            canons[name] = (CANON_MARK, name, tuple(resolved), default, strict)

    def ref(path, scope=aliases, pos=None):
        """Resolve a raw dotted path into (alias, subpath) or a canon reference."""
        if path and path[0] == UPTREE_MARK:
            return outer_ref(path, pos)
        if path and path[0] == CANON_MARK:
            if path[1] not in canons:
                fail("E_SEMANTIC", "undeclared canonical label CANON.%s" % path[1],
                     position=pos)
            return canons[path[1]]
        if multi:
            if len(path) < 2 or path[0] not in aliases:
                fail("E_SEMANTIC", "field reference %r must be qualified with a query alias"
                     % ".".join(path), position=pos)
            if path[0] not in scope:
                fail("E_SEMANTIC", "alias %r is not in scope here" % path[0], position=pos)
            return (path[0], tuple(path[1:]))
        if len(path) >= 2 and path[0] == anchor:
            return (anchor, tuple(path[1:]))
        if len(path) >= 2 and outer_bound(path[0]):
            fail("E_SEMANTIC", "alias %r belongs to an enclosing query; use UPTREE.%s"
                 % (path[0], ".".join(path)), position=pos)
        return (anchor, tuple(path))

    def val(v):
        if v[0] == "field":
            return ref(v[1], pos=v[2])
        if v[0] == "lit":
            return (LIT_MARK, v[1])
        if v[0] == "sub":
            if v[1] != "scalar":
                fail("E_PARSE", "table subquery not allowed here", position=v[4])
            return (SUB_MARK, subplan(v, True))
        raise AssertionError("bad value")

    joins = []
    for idx, (alias_tok, flavor, conds) in enumerate(ast["conflates"]):
        new = alias_tok.value
        scope = aliases[:idx + 2]
        keyed = []    # (left_ref, right_ref); right_ref evaluated on the new record only
        filters = []  # (ref1, ref2), both from already-joined aliases
        prev = set(scope[:-1])

        def side(r):
            if r[0] != CANON_MARK:
                return "R" if r[0] == new else "L"
            als = {c[0] for c in r[2]} & set(scope)
            if als and als <= prev:
                return "L"
            if als == {new}:
                return "R"
            return None

        for left, right, pos in conds:
            lr = ref(left, scope, pos)
            rr = ref(right, scope, pos)
            if (lr[0] not in (CANON_MARK, OUTER_MARK) and rr[0] not in (CANON_MARK, OUTER_MARK)
                    and lr[0] == rr[0]):
                fail("E_SEMANTIC", "UPON condition must compare two different aliases",
                     position=pos)
            sl, sr = side(lr), side(rr)
            if sl is None and sr is None:
                sl, sr = "L", "R"
            elif sl is None:
                sl = "L" if sr == "R" else "R"
            elif sr is None:
                sr = "L" if sl == "R" else "R"
            if sl == "R" and sr == "R":
                fail("E_SEMANTIC", "UPON condition must reference the conflated source "
                     "and an already-joined source", position=pos)
            if sr == "R" and sl == "L":
                keyed.append((lr, rr))
            elif sl == "R":
                keyed.append((rr, lr))
            else:
                filters.append((lr, rr))
        # Per the GLOSS spec (example 4), an INTERSECTING conflation keyed on a
        # canonical label keeps unmatched anchor-side rows (with nulls).
        if flavor == "inner" and any(a[0] == CANON_MARK or b[0] == CANON_MARK
                                     for a, b in keyed + filters):
            flavor = "left"
        joins.append({"alias": new, "flavor": flavor, "keyed": keyed, "filters": filters})

    def check_where_ref(r):
        if r[0] == CANON_MARK and any(c[0] not in (anchor, OUTER_MARK) for c in r[2]):
            fail("E_SEMANTIC", "CANON.%s cannot be used in WHERE: its candidates must "
                 "all reference the anchor source %r" % (r[1], anchor))
        return r

    def resolve_where(expr):
        k = expr[0]
        if k == "cmp":
            rhs = expr[3]
            if rhs[0] == "field":
                p = rhs[1]
                if not (p and (p[0] in (CANON_MARK, UPTREE_MARK)
                               or (len(p) >= 2 and p[0] in aliases))):
                    fail("E_PARSE", "expected literal or qualified field reference on the "
                         "right-hand side of a comparison but found %r" % path_text(p),
                         position=rhs[2])
            return ("cmp", check_where_ref(val(expr[1])), expr[2], check_where_ref(val(rhs)))
        if k == "exists":
            return ("exists", subplan(expr[1], False))
        if k == "in":
            return ("in", check_where_ref(val(expr[1])), subplan(expr[2], True))
        if k in ("any", "all"):
            return (k, check_where_ref(val(expr[1])), expr[2], subplan(expr[3], True))
        return (k, resolve_where(expr[1]), resolve_where(expr[2]))

    where = resolve_where(ast["where"]) if ast["where"] is not None else None

    def ref_aliases(r, acc):
        if r[0] == CANON_MARK:
            acc.update(c[0] for c in r[2] if c[0] != OUTER_MARK)
        elif r[0] == SUB_MARK:
            acc.update(r[1]["outer_aliases"] & set(aliases))
        elif r[0] not in (OUTER_MARK, LIT_MARK):
            acc.add(r[0])

    def where_aliases(expr, acc):
        k = expr[0]
        if k == "cmp":
            ref_aliases(expr[1], acc)
            ref_aliases(expr[3], acc)
        elif k == "exists":
            acc.update(expr[1]["outer_aliases"] & set(aliases))
        elif k in ("in", "any", "all"):
            ref_aliases(expr[1], acc)
            acc.update(expr[-1]["outer_aliases"] & set(aliases))
        else:
            where_aliases(expr[1], acc)
            where_aliases(expr[2], acc)
        return acc

    # A WHERE written before CONFLATE that only touches the anchor filters the
    # anchor rows before conflation (so outer joins still preserve the other side).
    pre_where = None
    if (where is not None and ast.get("where_before") and ast["conflates"]
            and where_aliases(where, set()) <= {aliases[0]}):
        pre_where, where = where, None

    select = ast["select"]
    if select is None:
        if multi:
            fail("E_SEMANTIC", "SELECT * is not allowed with CONFLATE; use alias.*")
        items = None
    else:
        items = []
        for name, kind, func, path, pos in select:
            if kind == "star":
                a = path[0]
                if a not in aliases:
                    fail("E_SEMANTIC", "unknown alias %r in %s.*" % (a, a), position=pos)
                items.append((None, "star", None, a))
            elif kind == "agg":
                items.append((name, "agg", func, ref(path, pos=pos) if path else None))
            elif kind == "value":
                items.append((name, "value", None, val(path)))
            else:
                items.append((name, "field", None, ref(path, pos=pos)))

    group_by = None
    if ast["group_by"] is not None:
        group_by = []
        for path, pos in ast["group_by"]:
            r = ref(path, pos=pos)
            if r in group_by:
                fail("E_SEMANTIC", "duplicate field in GROUP BY: %s" % path_text(path),
                     position=pos)
            group_by.append(r)

    has_agg = items is not None and any(it[1] == "agg" for it in items)
    if has_agg:
        for name, kind, _func, r in items:
            if kind == "star":
                fail("E_SEMANTIC", "%s.* cannot be combined with aggregates" % r)
            if kind in ("field", "value"):
                if r[0] in (OUTER_MARK, SUB_MARK, LIT_MARK):
                    continue
                if group_by is None:
                    fail("E_SEMANTIC", "non-aggregate field %s requires GROUP BY" % name)
                if r not in group_by:
                    fail("E_SEMANTIC", "field %s must appear in GROUP BY" % name)

    seen = set()
    for name, kind, _f, _r in items or []:
        if kind == "star":
            continue
        if name in seen:
            fail("E_SEMANTIC", "duplicate output key '%s'" % name)
        seen.add(name)

    return {"mode": "agg" if has_agg else "plain", "anchor": anchor, "aliases": aliases,
            "joins": joins, "where": where, "pre_where": pre_where, "select": items,
            "group_by": group_by or [],
            "strict_canons": [c for c in canons.values() if c[4]],
            "all_aliases": all_aliases, "outer_aliases": outer_aliases}


# ---------------------------------------------------------------- evaluation

_MISSING = object()


def resolve(record, path):
    cur = record
    for part in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part, _MISSING)
        if cur is _MISSING:
            return None
    return cur


def canon_value(row, r):
    _mark, name, cands, default, strict = r
    result = None
    first_key = None
    for c in cands:
        v = row_value(row, c)
        if v is None:
            continue
        if result is None:
            result = v
            if not strict:
                return v
            first_key = deep_key(v)
        elif deep_key(v) != first_key:
            fail("E_RUNTIME", "LOGQL_ERROR: conflict in CANON.%s" % name)
    return default if result is None else result


_DATA = {}
_SUB_CACHE = {}


def sub_env(row):
    """Bindings visible to a subquery: enclosing env overridden by the current row."""
    env = dict(row.get(OUTER_KEY) or {})
    for k, v in row.items():
        if k != OUTER_KEY:
            env[k] = v
    return env


def run_sub(plan, row):
    if not plan["outer_aliases"]:
        key = id(plan)
        if key not in _SUB_CACHE:
            _SUB_CACHE[key] = run_query(plan, _DATA, {})
        return _SUB_CACHE[key]
    return run_query(plan, _DATA, sub_env(row))


def first_value(out_row):
    return next(iter(out_row.values())) if isinstance(out_row, dict) and out_row else None


def scalar_sub(plan, row):
    res = run_sub(plan, row)
    if not res:
        return None
    if len(res) > 1:
        fail("E_RUNTIME", "LOGQL_ERROR: scalar subquery POCKET(...) returned %d rows"
             % len(res))
    return first_value(res[0])


def table_sub(plan, row):
    return [first_value(r) for r in run_sub(plan, row)]


def row_value(row, r):
    m = r[0]
    if m == CANON_MARK:
        return canon_value(row, r)
    if m == OUTER_MARK:
        env = row.get(OUTER_KEY) or {}
        rec = env.get(r[1])
        if rec is None:
            return None
        return resolve(rec, r[2])
    if m == SUB_MARK:
        return scalar_sub(r[1], row)
    if m == LIT_MARK:
        return r[1]
    rec = row.get(m)
    if rec is None:
        return None
    return resolve(rec, r[1])


def kind_of(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    return "composite"


def compare(value, op, lit):
    vk = kind_of(value)
    lk = kind_of(lit)
    if vk == "null" or lk == "null":
        if op == "=":
            return vk == lk
        if op == "!=":
            # `x != null` holds for present scalar values; a null/missing value
            # never satisfies `!=` against a non-null operand.
            return lk == "null" and vk in ("bool", "number", "string")
        return False
    if vk != lk:
        return False
    if vk == "composite":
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
    # number or string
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


def evaluate(expr, row):
    kind = expr[0]
    if kind == "cmp":
        _, left, op, right = expr
        return compare(row_value(row, left), op, row_value(row, right))
    if kind == "exists":
        return bool(run_sub(expr[1], row))
    if kind == "in":
        k = deep_key(row_value(row, expr[1]))
        return any(deep_key(x) == k for x in table_sub(expr[2], row))
    if kind == "any":
        v = row_value(row, expr[1])
        return any(compare(v, expr[2], x) for x in table_sub(expr[3], row))
    if kind == "all":
        v = row_value(row, expr[1])
        return all(compare(v, expr[2], x) for x in table_sub(expr[3], row))
    if kind == "and":
        return evaluate(expr[1], row) and evaluate(expr[2], row)
    if kind == "or":
        return evaluate(expr[1], row) or evaluate(expr[2], row)
    raise AssertionError("bad expr")


# ---------------------------------------------------------------- aggregation


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def group_value(v):
    """Coerce a value for grouping: arrays/objects become null."""
    if isinstance(v, (list, dict)):
        return None
    return v


def group_key_part(v):
    if v is None:
        return ("n",)
    if isinstance(v, bool):
        return ("b", v)
    if is_number(v):
        return ("d", v)
    return ("s", v)


def deep_key(v):
    """Hashable key implementing deep JSON value equality."""
    if v is None:
        return ("n",)
    if isinstance(v, bool):
        return ("b", v)
    if is_number(v):
        return ("d", v)
    if isinstance(v, str):
        return ("s", v)
    if isinstance(v, list):
        return ("a", tuple(deep_key(x) for x in v))
    if isinstance(v, dict):
        return ("o", frozenset((k, deep_key(x)) for k, x in v.items()))
    return ("?", repr(v))


class Agg:
    __slots__ = ("func", "count", "total", "num_min", "num_max", "str_min", "str_max",
                 "seen", "values")

    def __init__(self, func):
        self.func = func
        self.count = 0
        self.total = 0
        self.num_min = self.num_max = None
        self.str_min = self.str_max = None
        self.seen = set() if func == "UNIQUE" else None
        self.values = [] if func == "UNIQUE" else None

    def add_row(self, value, present):
        f = self.func
        if f == "COUNT":
            if present:
                self.count += 1
        elif f in ("SUM", "AVG"):
            if is_number(value):
                self.total += value
                self.count += 1
        elif f in ("MIN", "MAX"):
            if is_number(value):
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
            k = deep_key(value)
            if k not in self.seen:
                self.seen.add(k)
                self.values.append(value)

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
        if f == "UNIQUE":
            return self.values
        raise AssertionError("bad agg")


def ref_correlated(plan, r):
    m = r[0]
    if m == OUTER_MARK:
        return True
    if m == CANON_MARK:
        return any(c[0] == OUTER_MARK for c in r[2])
    if m == SUB_MARK:
        return bool(r[1]["outer_aliases"] - set(plan["aliases"]))
    return False


def residual_ok(plan, expr, row):
    """Evaluate `expr` treating correlated leaf predicates as satisfied."""
    k = expr[0]
    if k == "and":
        return residual_ok(plan, expr[1], row) and residual_ok(plan, expr[2], row)
    if k == "or":
        return residual_ok(plan, expr[1], row) or residual_ok(plan, expr[2], row)
    own = set(plan["aliases"])
    if k == "cmp":
        corr = ref_correlated(plan, expr[1]) or ref_correlated(plan, expr[3])
    elif k == "exists":
        corr = bool(expr[1]["outer_aliases"] - own)
    else:
        corr = ref_correlated(plan, expr[1]) or bool(expr[-1]["outer_aliases"] - own)
    if corr:
        return True
    return evaluate(expr, row)


def run_aggregate(plan, rows, env=None):
    select = plan["select"]
    group_by = plan["group_by"]
    agg_items = [(func, r) for (_n, kind, func, r) in select if kind == "agg"]
    if not rows and not group_by and plan.get("outer_aliases"):
        # Correlated aggregate subquery with no matching rows: the spec (examples
        # 1 and 4) aggregates over one all-null row, as an outer-join
        # decorrelation would, so COUNT(*) yields 1 while COUNT(field) yields 0.
        # The correlated predicates act as the outer-join condition; any other
        # (uncorrelated) predicates still filter the null-extended row.
        null_row = {OUTER_KEY: env or {}}
        for a in plan["aliases"]:
            null_row[a] = None
        if all(residual_ok(plan, w, null_row)
               for w in (plan.get("pre_where"), plan["where"]) if w is not None):
            rows = [null_row]
    groups = {}
    order = []
    for row in rows:
        if group_by:
            gvals = [group_value(row_value(row, r)) for r in group_by]
            key = tuple(group_key_part(v) for v in gvals)
        else:
            gvals = []
            key = ()
        st = groups.get(key)
        if st is None:
            st = (gvals, [Agg(func) for func, _r in agg_items], row)
            groups[key] = st
            order.append(key)
        for agg, (_func, r) in zip(st[1], agg_items):
            if r is None:  # COUNT(*)
                agg.count += 1
                continue
            value = row_value(row, r)
            agg.add_row(value, value is not None)
    if not group_by and not order:
        groups[()] = ([], [Agg(func) for func, _r in agg_items], {OUTER_KEY: env or {}})
        order.append(())
    result = []
    for key in order:
        gvals, aggs, first_row = groups[key]
        agg_iter = iter(aggs)
        out = {}
        for name, kind, _func, r in select:
            if kind == "agg":
                out[name] = next(agg_iter).result()
            elif r in group_by:
                out[name] = gvals[group_by.index(r)]
            else:
                out[name] = row_value(first_row, r)
        result.append(out)
    return result


# ---------------------------------------------------------------- conflation


def conflate(left_rows, right_recs, join, env=None):
    """Combine accumulated rows with one more source.

    Ordering: INTERSECTING / PRESERVING RIGHT emit matched pairs in left order
    (then right order); PRESERVING LEFT interleaves unmatched left rows in left
    order; PRESERVING BOTH emits matched pairs ordered by right row then left
    row, followed by unmatched left rows and unmatched right rows.
    """
    alias = join["alias"]
    flavor = join["flavor"]
    keyed = join["keyed"]
    filters = join["filters"]
    index = {}
    for j, rec in enumerate(right_recs):
        rrow = {alias: rec, OUTER_KEY: env or {}}
        key = tuple(deep_key(row_value(rrow, rr)) for _lr, rr in keyed)
        index.setdefault(key, []).append(j)
    pairs = []
    unmatched_left = []
    matched_right = set()
    left_out = []
    for i, row in enumerate(left_rows):
        js = ()
        if all(deep_key(row_value(row, r1)) == deep_key(row_value(row, r2))
               for r1, r2 in filters):
            key = tuple(deep_key(row_value(row, lr)) for lr, _rr in keyed)
            js = index.get(key, ())
        if js:
            for j in js:
                pairs.append((i, j))
                matched_right.add(j)
                left_out.append((i, j))
        else:
            unmatched_left.append(i)
            left_out.append((i, None))
    if flavor == "inner":
        out = pairs
    elif flavor == "left":
        out = left_out
    elif flavor == "right":
        out = pairs + [(None, j) for j in range(len(right_recs)) if j not in matched_right]
    else:
        out = sorted(pairs, key=lambda p: (p[1], p[0]))
        out += [(i, None) for i in unmatched_left]
        out += [(None, j) for j in range(len(right_recs)) if j not in matched_right]
    result = []
    for i, j in out:
        row = dict(left_rows[i]) if i is not None else {OUTER_KEY: env or {}}
        row[alias] = right_recs[j] if j is not None else None
        result.append(row)
    return result


def star_keys(records):
    keys = {}
    for rec in records:
        for k in rec:
            keys.setdefault(k, True)
    return list(keys)


def run_query(plan, data, env=None):
    anchor = plan["anchor"]
    env = env or {}
    rows = [{anchor: rec, OUTER_KEY: env} for rec in data[anchor]]
    if plan.get("pre_where") is not None:
        rows = [row for row in rows if evaluate(plan["pre_where"], row)]
    for join in plan["joins"]:
        rows = conflate(rows, data[join["alias"]], join, env)
    where = plan["where"]
    if where is not None:
        rows = [row for row in rows if evaluate(where, row)]
    for c in plan.get("strict_canons", ()):
        for row in rows:
            canon_value(row, c)
    if plan["mode"] == "agg":
        return run_aggregate(plan, rows, env)
    select = plan["select"]
    if select is None:
        return [row[anchor] for row in rows]
    columns = []
    seen = set()
    for name, kind, _f, r in select:
        if kind == "star":
            cols = [("%s.%s" % (r, k), (r, (k,))) for k in star_keys(data[r])]
        else:
            cols = [(name, r)]
        for cname, cref in cols:
            if cname in seen:
                fail("E_SEMANTIC", "duplicate output key '%s'" % cname)
            seen.add(cname)
            columns.append((cname, cref))
    return [{name: row_value(row, r) for name, r in columns} for row in rows]


# ---------------------------------------------------------------- IO / CLI


def _reject_constant(name):
    fail("INVALID_LOG_LINE", "non-standard JSON constant %s" % name)


def read_records(path):
    try:
        with open(path, "rb") as f:
            data = f.read()
    except FileNotFoundError:
        fail("FILE_NOT_FOUND", "log file not found: %s" % path)
    except OSError as e:
        fail("FILE_ERROR", "cannot read log file %s: %s" % (path, e))
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        fail("INVALID_LOG_FILE", "log file is not valid UTF-8: %s" % e)
    if text.startswith("﻿"):
        text = text[1:]
    records = []
    for lineno, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line, parse_constant=_reject_constant)
        except LogQLError as e:
            e.details["line"] = lineno
            raise
        except ValueError as e:
            fail("INVALID_LOG_LINE", "invalid JSON on line %d: %s" % (lineno, e), line=lineno)
        if not isinstance(obj, dict):
            fail("INVALID_LOG_LINE", "line %d is not a JSON object" % lineno, line=lineno)
        records.append(obj)
    return records


ALIAS_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def parse_args(argv):
    opts = {}
    bindings = []  # (alias, path) in the order given
    allowed = {"--log-file": "log_file", "--query": "query", "--output": "output",
               "--source": "source"}
    i = 0
    while i < len(argv):
        arg = argv[i]
        name, val = arg, None
        if arg.startswith("--") and "=" in arg:
            name, val = arg.split("=", 1)
        if name not in allowed:
            fail("INVALID_ARGUMENTS", "unknown argument: %s" % arg)
        if val is None:
            if i + 1 >= len(argv):
                fail("INVALID_ARGUMENTS", "missing value for %s" % name)
            val = argv[i + 1]
            i += 2
        else:
            i += 1
        key = allowed[name]
        if key == "source":
            alias, sep, path = val.partition("=")
            if not sep or not ALIAS_RE.match(alias) or not path:
                fail("INVALID_ARGUMENTS", "--source expects <alias>=<path>, got %r" % val)
            bindings.append((alias, path))
            continue
        if key in opts:
            fail("INVALID_ARGUMENTS", "argument specified more than once: %s" % name)
        opts[key] = val
        if key == "log_file":
            bindings.append(("logs", val))
    if "query" not in opts:
        fail("INVALID_ARGUMENTS", "missing required argument --query")
    if not bindings:
        fail("INVALID_ARGUMENTS", "missing required argument --log-file or --source")
    sources = {}
    for alias, path in bindings:
        if alias in sources and sources[alias] != path:
            fail("E_SEMANTIC", "alias '%s' bound to conflicting paths" % alias)
        sources[alias] = path
    opts["sources"] = sources
    return opts


def run(argv):
    opts = parse_args(argv)
    ast = Parser(opts["query"]).parse_query()
    plan = analyze(ast, opts["sources"])
    data = {}
    order = list(plan["aliases"]) + [a for a in opts["sources"]
                                     if a in plan["all_aliases"] and a not in plan["aliases"]]
    for alias in order:
        data[alias] = read_records(opts["sources"][alias])
    _DATA.clear()
    _DATA.update(data)
    result = run_query(plan, data)
    out = json.dumps(result, ensure_ascii=False)
    if "output" in opts:
        try:
            with open(opts["output"], "w", encoding="utf-8") as f:
                f.write(out)
                f.write("\n")
        except OSError as e:
            fail("OUTPUT_ERROR", "cannot write output file %s: %s" % (opts["output"], e))
    else:
        sys.stdout.buffer.write(out.encode("utf-8") + b"\n")
        sys.stdout.flush()


CODE_FAMILY = {
    "PARSE_ERROR": "E_PARSE", "INVALID_ARGUMENTS": "E_PARSE",
    "UNKNOWN_TABLE": "E_SEMANTIC", "UNKNOWN_FIELD": "E_SEMANTIC",
    "FILE_NOT_FOUND": "E_IO", "FILE_ERROR": "E_IO", "INVALID_LOG_FILE": "E_IO",
    "INVALID_LOG_LINE": "E_IO", "OUTPUT_ERROR": "E_IO",
}


def main():
    try:
        run(sys.argv[1:])
    except LogQLError as e:
        err = {"error": {"code": e.code, "message": e.message}}
        err["error"].update(e.details)
        err["code"] = CODE_FAMILY.get(e.code, e.code)
        sys.stderr.write(json.dumps(err, ensure_ascii=False) + "\n")
        return 1
    except Exception as e:  # pragma: no cover - safety net
        err = {"error": {"code": "INTERNAL_ERROR", "message": str(e)}, "code": "E_RUNTIME"}
        sys.stderr.write(json.dumps(err, ensure_ascii=False) + "\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
