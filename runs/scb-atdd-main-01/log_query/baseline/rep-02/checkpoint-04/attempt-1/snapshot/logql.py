#!/usr/bin/env python3
"""LogQL: parse a tiny SQL-like query, filter NDJSON logs, project / group / aggregate."""
import argparse
import json
import sys

KEYWORDS = {"SELECT", "FROM", "WHERE", "AND", "OR", "TRUE", "FALSE", "NULL"}
AGG_FUNCS = {"COUNT": "COUNT", "SUM": "SUM", "AVG": "AVG", "AVERAGE": "AVG",
             "MIN": "MIN", "MAX": "MAX", "UNIQUE": "UNIQUE"}
OPS = (":=", "<=", ">=", "!=", "=", "<", ">")
CANON_KEY = "\x00CANON"


class LogQLError(Exception):
    def __init__(self, code, message, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra


def fail(code, message, **extra):
    raise LogQLError(code, message, **extra)


# ---------------------------------------------------------------- lexer
def tokenize(q):
    toks = []  # (kind, value, pos)
    i, n = 0, len(q)
    while i < n:
        c = q[i]
        if c.isspace():
            i += 1
            continue
        start = i
        if c.isascii() and (c.isalpha() or c == "_"):
            while i < n and q[i].isascii() and (q[i].isalnum() or q[i] == "_"):
                i += 1
            word = q[start:i]
            if word.upper() in KEYWORDS:
                toks.append(("KW", word.upper(), start))
            else:
                toks.append(("IDENT", word, start))
            continue
        if c == '"':
            i += 1
            buf = []
            while True:
                if i >= n:
                    fail("PARSE_ERROR", "unterminated string literal", position=start)
                ch = q[i]
                if ch == "\\":
                    if i + 1 < n and q[i + 1] in ('"', "\\"):
                        buf.append(q[i + 1])
                        i += 2
                        continue
                    fail("PARSE_ERROR", "invalid escape sequence in string literal", position=i)
                if ch == '"':
                    i += 1
                    break
                buf.append(ch)
                i += 1
            toks.append(("STRING", "".join(buf), start))
            continue
        if c.isdigit() or (c == "-" and i + 1 < n and q[i + 1].isdigit()):
            if c == "-":
                i += 1
            if q[i] == "0":
                i += 1
            else:
                while i < n and q[i].isdigit():
                    i += 1
            is_float = False
            if i < n and q[i] == ".":
                i += 1
                if not (i < n and q[i].isdigit()):
                    fail("PARSE_ERROR", "invalid number literal", position=start)
                while i < n and q[i].isdigit():
                    i += 1
                is_float = True
            # Reject things like 01, 1e5, 12abc
            if i < n and (q[i].isalnum() or q[i] in "_."):
                fail("PARSE_ERROR", "invalid number literal", position=start)
            text = q[start:i]
            toks.append(("NUMBER", float(text) if is_float else int(text), start))
            continue
        matched = False
        for op in OPS:
            if q.startswith(op, i):
                toks.append(("OP", op, start))
                i += len(op)
                matched = True
                break
        if matched:
            continue
        if c in "(),.*{}|":
            toks.append((c, c, start))
            i += 1
            continue
        fail("PARSE_ERROR", "unexpected character %r" % c, position=start)
    toks.append(("EOF", None, n))
    return toks


def check_unique_keys(items):
    seen = set()
    for it in items:
        if it[0] == "ASTAR":
            continue
        key = it[-1]
        if key in seen:
            fail("E_SEMANTIC", "duplicate output key '%s'" % key)
        seen.add(key)


# ---------------------------------------------------------------- parser
class Parser:
    def __init__(self, q):
        self.toks = tokenize(q)
        self.i = 0

    def peek(self):
        return self.toks[self.i]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def is_kw(self, kw):
        t = self.peek()
        return t[0] == "KW" and t[1] == kw

    def expect_kw(self, kw):
        t = self.next()
        if not (t[0] == "KW" and t[1] == kw):
            self.err("expected %s" % kw, t)

    def err(self, msg, t):
        found = "end of query" if t[0] == "EOF" else repr(t[1])
        fail("PARSE_ERROR", "%s, found %s" % (msg, found), position=t[2])

    def is_word(self, word, offset=0):
        t = self.toks[self.i + offset]
        return t[0] == "IDENT" and t[1].upper() == word

    def parse_query(self):
        self.expect_kw("SELECT")
        select = self.parse_select_list()
        self.expect_kw("FROM")
        t = self.next()
        if t[0] != "IDENT":
            if t[0] == "KW":
                fail("PARSE_ERROR", "invalid source alias %r" % t[1], position=t[2])
            self.err("expected source alias", t)
        from_alias = (t[1], t[2])
        where = None
        if self.is_kw("WHERE"):
            self.next()
            where = self.parse_or()
        gloss = None
        if self.is_word("GLOSS"):
            self.next()
            strict = False
            if self.is_word("STRICT"):
                self.next()
                strict = True
            t = self.next()
            if t[0] != "{":
                self.err("expected '{' after GLOSS", t)
            decls = [self.parse_canon_decl()]
            while self.peek()[0] == ",":
                self.next()
                decls.append(self.parse_canon_decl())
            t = self.next()
            if t[0] != "}":
                self.err("expected '}' to close GLOSS block", t)
            gloss = {"strict": strict, "decls": decls}
        conflates = []
        while self.is_word("CONFLATE"):
            self.next()
            flavor = "INNER"
            if self.is_word("INTERSECTING"):
                self.next()
            elif self.is_word("PRESERVING"):
                self.next()
                t = self.next()
                w = t[1].upper() if t[0] == "IDENT" else None
                if w not in ("LEFT", "RIGHT", "BOTH"):
                    self.err("expected LEFT, RIGHT or BOTH after PRESERVING", t)
                flavor = w
            t = self.next()
            if t[0] != "IDENT":
                self.err("expected source alias after CONFLATE", t)
            alias = (t[1], t[2])
            t = self.next()
            if not (t[0] == "IDENT" and t[1].upper() == "UPON"):
                self.err("expected UPON", t)
            preds = [self.parse_join_conjunct()]
            while self.is_kw("AND"):
                self.next()
                preds.append(self.parse_join_conjunct())
            conflates.append((flavor, alias, preds))
        group = None
        if self.is_word("GROUP"):
            self.next()
            t = self.next()
            if not (t[0] == "IDENT" and t[1].upper() == "BY"):
                self.err("expected BY", t)
            group = [self.parse_field_ref()]
            while self.peek()[0] == ",":
                self.next()
                group.append(self.parse_field_ref())
        t = self.peek()
        if t[0] != "EOF":
            self.err("unexpected token", t)
        return {"select": select, "from": from_alias, "where": where,
                "conflates": conflates, "group": group, "gloss": gloss}

    def parse_canon_decl(self):
        t = self.next()
        if t[0] != "IDENT":
            self.err("expected canonical label name", t)
        name = t[1]
        t2 = self.next()
        if not (t2[0] == "OP" and t2[1] == ":="):
            self.err("expected ':=' in GLOSS declaration", t2)
        cands = [self.parse_field_ref()]
        while self.peek()[0] == "|":
            self.next()
            cands.append(self.parse_field_ref())
        default = None
        if self.is_word("DEFAULT"):
            self.next()
            default = self.parse_literal()
        return (name, cands, default, t[2])

    def parse_join_conjunct(self):
        left = self.parse_field_ref()
        t = self.next()
        if not (t[0] == "OP" and t[1] == "="):
            self.err("expected '=' in UPON predicate", t)
        right = self.parse_field_ref()
        return (left, right)

    def parse_select_list(self):
        items = [self.parse_select_item()]
        while self.peek()[0] == ",":
            self.next()
            items.append(self.parse_select_item())
        has_star = any(it[0] == "STAR" for it in items)
        has_agg = any(it[0] == "AGG" for it in items)
        if has_agg and any(it[0] == "ASTAR" for it in items):
            fail("E_SEMANTIC", "alias.* cannot be combined with aggregate functions")
        if has_star:
            if has_agg:
                fail("E_SEMANTIC", "SELECT * cannot be combined with aggregate functions")
            if len(items) > 1:
                fail("PARSE_ERROR", "'*' cannot be combined with other select items")
            return None
        check_unique_keys(items)
        return items

    def parse_select_item(self):
        t = self.peek()
        if t[0] == "*":
            self.next()
            return ("STAR",)
        if t[0] == "IDENT" and self.toks[self.i + 1][0] == "(":
            fname = t[1].upper()
            if fname not in AGG_FUNCS:
                fail("PARSE_ERROR", "unknown function %r" % t[1], position=t[2])
            self.next()
            self.next()  # (
            if self.peek()[0] == "*":
                if fname != "COUNT":
                    self.err("'*' is only allowed in COUNT", self.peek())
                self.next()
                arg = None
                argtext = "*"
            else:
                arg = self.parse_field_ref()
                argtext = ".".join(arg)
            t2 = self.next()
            if t2[0] != ")":
                self.err("expected ')'", t2)
            canon = AGG_FUNCS[fname]
            name = self.parse_alias() or "%s(%s)" % (canon, argtext)
            return ("AGG", canon, arg, name)
        if (t[0] == "IDENT" and self.toks[self.i + 1][0] == "."
                and self.toks[self.i + 2][0] == "*"):
            if t[1].upper() == "CANON":
                fail("E_PARSE", "wildcard is not allowed in the CANON namespace",
                     position=t[2])
            self.next()
            self.next()
            self.next()
            return ("ASTAR", t[1])
        field = self.parse_field_ref()
        name = self.parse_alias() or ".".join(field)
        return ("FIELD", field, name)

    def parse_alias(self):
        if self.is_word("AS"):
            self.next()
            t = self.next()
            if t[0] != "IDENT":
                self.err("expected alias name after AS", t)
            return t[1]
        return None

    def parse_field_ref(self):
        t = self.next()
        if t[0] != "IDENT":
            self.err("expected field name", t)
        parts = [t[1]]
        while self.peek()[0] == ".":
            self.next()
            t = self.next()
            if t[0] != "IDENT":
                self.err("expected field name after '.'", t)
            parts.append(t[1])
        if parts[0].upper() == "CANON" and len(parts) > 1:
            if len(parts) != 2:
                fail("E_PARSE", "CANON reference must be CANON.<name>", position=t[2])
            return ("CANON", parts[1])
        return tuple(parts)

    def parse_or(self):
        left = self.parse_and()
        while self.is_kw("OR"):
            self.next()
            left = ("OR", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_primary()
        while self.is_kw("AND"):
            self.next()
            left = ("AND", left, self.parse_primary())
        return left

    def parse_primary(self):
        if self.peek()[0] == "(":
            self.next()
            e = self.parse_or()
            t = self.next()
            if t[0] != ")":
                self.err("expected ')'", t)
            return e
        field = self.parse_field_ref()
        t = self.next()
        if t[0] != "OP":
            self.err("expected comparison operator", t)
        op = t[1]
        lit = self.parse_literal()
        return ("CMP", field, op, lit)

    def parse_literal(self):
        t = self.next()
        if t[0] in ("NUMBER", "STRING"):
            return t[1]
        if t[0] == "KW" and t[1] in ("TRUE", "FALSE", "NULL"):
            return {"TRUE": True, "FALSE": False, "NULL": None}[t[1]]
        self.err("expected literal", t)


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


def kind(v):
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
    vk, lk = kind(value), kind(lit)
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
    if tag == "AND":
        return evaluate(expr[1], record) and evaluate(expr[2], record)
    if tag == "OR":
        return evaluate(expr[1], record) or evaluate(expr[2], record)
    _, field, op, lit = expr
    return compare(resolve(record, field), op, lit)


# ---------------------------------------------------------------- aggregation
def resolve_present(record, path):
    cur = record
    for p in path:
        if isinstance(cur, dict) and p in cur:
            cur = cur[p]
        else:
            return _MISSING
    return cur


def validate(select, group):
    if group is not None:
        seen = set()
        for g in group:
            if g in seen:
                fail("E_SEMANTIC", "duplicate field in GROUP BY: %s" % ".".join(g))
            seen.add(g)
    if select is None or not any(it[0] == "AGG" for it in select):
        return
    gset = set(group or ())
    for it in select:
        if it[0] == "FIELD" and it[1] not in gset:
            fail("E_SEMANTIC", "field %s must appear in GROUP BY or be used in an aggregate"
                 % ".".join(it[1]))


def group_value(v):
    if isinstance(v, (dict, list)):
        return None
    return v


def group_key(v):
    k = kind(v)
    if k == "null":
        return ("null",)
    return (k, v)


def canon(v):
    if isinstance(v, dict):
        return ("o", frozenset((k, canon(x)) for k, x in v.items()))
    if isinstance(v, list):
        return ("a", tuple(canon(x) for x in v))
    return group_key(v)


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


class Acc:
    def __init__(self, func, arg):
        self.func, self.arg = func, arg
        self.count = 0
        self.total = 0
        self.n = 0
        self.num_best = None
        self.str_best = None
        self.uniq = []
        self.uniq_seen = set()

    def add(self, rec):
        f = self.func
        if f == "COUNT" and self.arg is None:
            self.count += 1
            return
        v = resolve_present(rec, self.arg)
        if f == "COUNT":
            if v is not _MISSING and v is not None:
                self.count += 1
        elif f in ("SUM", "AVG"):
            if is_num(v):
                self.total += v
                self.n += 1
        elif f in ("MIN", "MAX"):
            better = (lambda a, b: a < b) if f == "MIN" else (lambda a, b: a > b)
            if is_num(v):
                if self.num_best is None or better(v, self.num_best):
                    self.num_best = v
            elif isinstance(v, str):
                if self.str_best is None or better(v, self.str_best):
                    self.str_best = v
        elif f == "UNIQUE":
            if v is _MISSING:
                return
            c = canon(v)
            if c not in self.uniq_seen:
                self.uniq_seen.add(c)
                self.uniq.append(v)

    def result(self):
        f = self.func
        if f == "COUNT":
            return self.count
        if f == "SUM":
            return self.total if self.n else None
        if f == "AVG":
            return self.total / self.n if self.n else None
        if f in ("MIN", "MAX"):
            return self.num_best if self.num_best is not None else self.str_best
        return self.uniq


def aggregate(select, group, rows):
    aggs = [it for it in select if it[0] == "AGG"]
    if not group:
        accs = [Acc(it[1], it[2]) for it in aggs]
        for rec in rows:
            for a in accs:
                a.add(rec)
        return [{it[3]: a.result() for it, a in zip(aggs, accs)}]
    groups = {}
    order = []
    for rec in rows:
        vals = tuple(group_value(resolve(rec, g)) for g in group)
        key = tuple(group_key(v) for v in vals)
        entry = groups.get(key)
        if entry is None:
            entry = (dict(zip(group, vals)), [Acc(it[1], it[2]) for it in aggs])
            groups[key] = entry
            order.append(key)
        for a in entry[1]:
            a.add(rec)
    out = []
    for key in order:
        gvals, accs = groups[key]
        ai = iter(accs)
        row = {}
        for it in select:
            if it[0] == "FIELD":
                row[it[2]] = gvals[it[1]]
            else:
                row[it[3]] = next(ai).result()
        out.append(row)
    return out


# ---------------------------------------------------------------- I/O
def read_records(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().split("\n")
    except FileNotFoundError:
        fail("FILE_NOT_FOUND", "log file not found: %s" % path)
    except UnicodeDecodeError:
        fail("INVALID_LOG_FILE", "log file is not valid UTF-8: %s" % path)
    except OSError as e:
        fail("FILE_ERROR", "cannot read log file: %s" % e)
    records = []
    for lineno, line in enumerate(lines, 1):
        if line.strip() == "":
            continue
        try:
            obj = json.loads(line)
        except ValueError as e:
            fail("INVALID_JSON", "invalid JSON on line %d: %s" % (lineno, e), line=lineno)
        if not isinstance(obj, dict):
            fail("INVALID_JSON", "line %d is not a JSON object" % lineno, line=lineno)
        records.append(obj)
    return records


class _ArgParser(argparse.ArgumentParser):
    def error(self, message):
        fail("INVALID_ARGUMENTS", message)


def bind_sources(args):
    sources = {}

    def bind(alias, path):
        if alias in sources and sources[alias] != path:
            fail("E_SEMANTIC", "conflicting bindings for alias '%s'" % alias)
        sources[alias] = path

    for spec in args.source or ():
        alias, sep, path = spec.partition("=")
        alias = alias.strip()
        if not sep or not alias or not path:
            fail("INVALID_ARGUMENTS", "invalid --source value %r (expected alias=path)" % spec)
        if not (alias[0].isascii() and (alias[0].isalpha() or alias[0] == "_")
                and all(c.isascii() and (c.isalnum() or c == "_") for c in alias)):
            fail("INVALID_ARGUMENTS", "invalid source alias %r" % alias)
        bind(alias, path)
    if args.log_file is not None:
        bind("logs", args.log_file)
    if not sources:
        fail("INVALID_ARGUMENTS", "at least one of --log-file or --source is required")
    return sources


def map_expr(expr, fn):
    if expr is None:
        return None
    if expr[0] in ("AND", "OR"):
        return (expr[0], map_expr(expr[1], fn), map_expr(expr[2], fn))
    return ("CMP", fn(expr[1]), expr[2], expr[3])


def analyze(q, sources):
    """Validate aliases/qualification; normalise field paths. Returns (q, scope)."""
    from_alias, pos = q["from"]
    if from_alias not in sources:
        fail("UNKNOWN_TABLE", "unknown source alias '%s'" % from_alias, position=pos)
    scope = [from_alias]
    conflates = q["conflates"]
    joined = bool(conflates)
    select = q["select"]

    if joined:
        for _, (alias, apos), _ in conflates:
            if alias not in sources:
                fail("UNKNOWN_TABLE", "unknown source alias '%s'" % alias, position=apos)
            if alias in scope:
                fail("E_SEMANTIC", "alias '%s' is used more than once" % alias)
            scope.append(alias)
        if select is None:
            fail("E_SEMANTIC", "SELECT * is not allowed with CONFLATE; use alias.*")

        def qual(path):
            if len(path) < 2 or path[0] not in scope:
                fail("E_SEMANTIC", "field reference '%s' must be qualified with a source "
                     "alias in scope" % ".".join(path))
            return path
    else:
        def qual(path):
            if len(path) >= 2 and path[0] == from_alias:
                return path[1:]
            return path

    # ---- GLOSS declarations
    decls = {}
    gloss = q.get("gloss")
    if gloss is not None:
        for name, cands, default, _ in gloss["decls"]:
            if name in decls:
                fail("E_SEMANTIC", "CANON.%s is declared more than once" % name)
            norm = []
            for c in cands:
                if len(c) < 2 or c[0] not in scope:
                    fail("E_SEMANTIC", "unknown alias '%s' in GLOSS declaration of CANON.%s"
                         % (c[0], name))
                norm.append(c if joined else c[1:])
            anchor_only = all(c[0] == from_alias for c in cands)
            decls[name] = (norm, default, anchor_only)

    def is_canon(path):
        return len(path) == 2 and path[0] == "CANON"

    def canon_name(path):
        if path[1] not in decls:
            fail("E_SEMANTIC", "undeclared canonical label CANON.%s" % path[1])
        return path[1]

    base_qual = qual

    def qual(path):
        if is_canon(path):
            return (CANON_KEY, canon_name(path))
        return base_qual(path)

    def qual_where(path):
        if is_canon(path):
            name = canon_name(path)
            if not decls[name][2]:
                fail("E_SEMANTIC", "CANON.%s cannot be used in WHERE: not all candidates "
                     "reference the anchor source '%s'" % (name, from_alias))
        return qual(path)

    if select is not None:
        new_sel = []
        for it in select:
            if it[0] == "FIELD":
                new_sel.append(("FIELD", qual(it[1]), it[2]))
            elif it[0] == "AGG":
                new_sel.append(("AGG", it[1], None if it[2] is None else qual(it[2]), it[3]))
            else:
                if it[1] not in scope:
                    fail("E_SEMANTIC", "unknown alias '%s' in %s.*" % (it[1], it[1]))
                new_sel.append(it)
        select = new_sel
    where = map_expr(q["where"], qual_where)
    group = None if q["group"] is None else [qual(g) for g in q["group"]]

    new_conf = []
    for i, (flavor, (alias, _), preds) in enumerate(conflates):
        before = scope[:i + 1]
        np = []
        uses_canon = False
        for l, r in preds:
            lc, rc = is_canon(l), is_canon(r)
            if lc or rc:
                uses_canon = True
                lspec = ("C", canon_name(l)) if lc else ("F", base_qual(l))
                rspec = ("C", canon_name(r)) if rc else ("F", base_qual(r))
                if lc and rc:
                    np.append((lspec, rspec))
                    continue
                plain = rspec if lc else lspec
                cspec = lspec if lc else rspec
                if plain[1][0] == alias:
                    np.append((cspec, plain))
                elif plain[1][0] in before:
                    np.append((plain, cspec))
                else:
                    fail("E_SEMANTIC", "UPON conjunct must relate '%s' to a previously "
                         "introduced alias" % alias)
                continue
            l, r = qual(l), qual(r)
            if l[0] == r[0]:
                fail("E_SEMANTIC", "UPON conjunct must reference two different aliases")
            if r[0] == alias and l[0] in before:
                np.append((("F", l), ("F", r)))
            elif l[0] == alias and r[0] in before:
                np.append((("F", r), ("F", l)))
            else:
                fail("E_SEMANTIC", "UPON conjunct %s = %s must relate '%s' to a previously "
                     "introduced alias" % (".".join(l), ".".join(r), alias))
        if uses_canon and flavor == "INNER":
            # Canonical-label joins keep unmatched anchor rows.
            flavor = "LEFT"
        new_conf.append((flavor, alias, np))

    validate(select, group)
    return {"select": select, "from": from_alias, "where": where,
            "conflates": new_conf, "group": group, "joined": joined,
            "decls": decls, "strict": bool(gloss and gloss["strict"])}, scope


def canon_eval(decls, strict, row, name):
    cands, default, _ = decls[name]
    found = _MISSING
    for c in cands:
        v = resolve(row, c)
        if v is None:
            continue
        if found is _MISSING:
            found = v
            if not strict:
                break
        elif canon(v) != canon(found):
            fail("E_RUNTIME", "LOGQL_ERROR: conflict in CANON.%s" % name)
    return default if found is _MISSING else found


def with_canon(decls, strict, row):
    nr = dict(row)
    nr[CANON_KEY] = {name: canon_eval(decls, strict, row, name) for name in decls}
    return nr


def conflate(left_rows, right_recs, flavor, alias, preds, prior, ev):
    index = {}
    for j, rec in enumerate(right_recs):
        rrow = {alias: rec}
        key = tuple(canon(ev(rrow, rp)) for _, rp in preds)
        index.setdefault(key, []).append(j)
    out = []
    unmatched_left = []
    right_hit = [False] * len(right_recs)
    pairs = []  # (left_idx, right_idx)

    def extend(row, rec):
        nr = dict(row)
        nr[alias] = rec
        out.append(nr)

    for i, row in enumerate(left_rows):
        key = tuple(canon(ev(row, lp)) for lp, _ in preds)
        matches = index.get(key)
        if matches:
            for j in matches:
                right_hit[j] = True
                pairs.append((i, j))
                if flavor != "BOTH":
                    extend(row, right_recs[j])
        else:
            if flavor == "LEFT":
                extend(row, None)  # unmatched anchor rows stay in anchor order
            unmatched_left.append(row)
    if flavor == "BOTH":
        # matched pairs ordered by conflate file order, then anchor order
        for i, j in sorted(pairs, key=lambda p: (p[1], p[0])):
            extend(left_rows[i], right_recs[j])
        for row in unmatched_left:
            extend(row, None)
    if flavor in ("RIGHT", "BOTH"):
        for j, rec in enumerate(right_recs):
            if not right_hit[j]:
                nr = {a: None for a in prior}
                nr[alias] = rec
                out.append(nr)
    return out


def top_keys(records):
    seen = {}
    for r in records:
        for k in r:
            if k not in seen:
                seen[k] = True
    return list(seen)


def run(argv):
    ap = _ArgParser(prog="logql.py", add_help=False)
    ap.add_argument("--log-file")
    ap.add_argument("--source", action="append")
    ap.add_argument("--query", required=True)
    ap.add_argument("--output")
    args = ap.parse_args(argv)

    sources = bind_sources(args)
    q, scope = analyze(Parser(args.query).parse_query(), sources)
    select, where, group, joined = q["select"], q["where"], q["group"], q["joined"]

    data = {}
    for alias in scope:
        if alias not in data:
            data[alias] = read_records(sources[alias])

    if joined:
        rows = [{q["from"]: r} for r in data[q["from"]]]
        prior = [q["from"]]
        decls, strict = q["decls"], q["strict"]

        def ev(row, spec):
            if spec[0] == "F":
                return resolve(row, spec[1])
            return canon_eval(decls, strict, row, spec[1])

        for flavor, alias, preds in q["conflates"]:
            rows = conflate(rows, data[alias], flavor, alias, preds, prior, ev)
            prior.append(alias)
    else:
        rows = data[q["from"]]
    if q["decls"]:
        rows = [with_canon(q["decls"], q["strict"], r) for r in rows]
    if where is not None:
        rows = [r for r in rows if evaluate(where, r)]

    if select is not None and any(it[0] == "ASTAR" for it in select):
        expanded = []
        for it in select:
            if it[0] != "ASTAR":
                expanded.append(it)
                continue
            for k in top_keys(data[it[1]]):
                path = (it[1], k) if joined else (k,)
                expanded.append(("FIELD", path, "%s.%s" % (it[1], k)))
        check_unique_keys(expanded)
        select = expanded

    if select is not None and any(it[0] == "AGG" for it in select):
        out = aggregate(select, group, rows)
    elif select is None:
        out = [{k: v for k, v in r.items() if k != CANON_KEY} for r in rows]
    else:
        out = [{it[2]: resolve(rec, it[1]) for it in select} for rec in rows]

    text = json.dumps(out, ensure_ascii=False)
    if args.output:
        try:
            with open(args.output, "w", encoding="utf-8") as f:
                f.write(text)
                f.write("\n")
        except OSError as e:
            fail("OUTPUT_ERROR", "cannot write output file: %s" % e)
    else:
        sys.stdout.write(text + "\n")


def main():
    try:
        run(sys.argv[1:])
    except LogQLError as e:
        err = {"code": e.code, "message": e.message}
        err.update(e.extra)
        sys.stderr.write(json.dumps({"error": err}, ensure_ascii=False) + "\n")
        sys.exit(1)
    except Exception as e:  # pragma: no cover
        sys.stderr.write(json.dumps({"error": {"code": "INTERNAL_ERROR", "message": str(e)}}) + "\n")
        sys.exit(1)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    main()
