#!/usr/bin/env python3
"""LogQL: query NDJSON logs with a tiny SQL-like language (filtering, grouping, aggregates)."""
import json
import sys

KEYWORDS = {"SELECT", "FROM", "WHERE", "AND", "OR", "TRUE", "FALSE", "NULL"}
OPS = ("<=", ">=", "!=", "=", "<", ">")
AGG_FUNCS = {"COUNT": "COUNT", "SUM": "SUM", "AVG": "AVG", "AVERAGE": "AVG",
             "MIN": "MIN", "MAX": "MAX", "UNIQUE": "UNIQUE"}
MISSING = object()
CANON_KEY = "\0CANON"
CANONS = {}  # name -> {"cands": [ref], "default": value|MISSING, "strict": bool}


class CanonRef(tuple):
    """Parsed CANON.<name> reference; joins to 'CANON.<name>'."""


class LogQLError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def fail(code, message):
    raise LogQLError(code, message)


# ---------------------------------------------------------------- lexer

def is_ident_start(c):
    return c == "_" or ("A" <= c <= "Z") or ("a" <= c <= "z")


def is_ident_char(c):
    return is_ident_start(c) or ("0" <= c <= "9")


def is_digit(c):
    return "0" <= c <= "9"


def tokenize(src):
    toks = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c in " \t\r\n\f\v":
            i += 1
            continue
        start = i
        if is_ident_start(c):
            while i < n and is_ident_char(src[i]):
                i += 1
            word = src[start:i]
            up = word.upper()
            if up in KEYWORDS:
                toks.append(("KW", up, start))
            else:
                toks.append(("IDENT", word, start))
            continue
        if c == "-" or is_digit(c):
            j = i
            if src[j] == "-":
                j += 1
            if j >= n or not is_digit(src[j]):
                fail("PARSE_ERROR", "invalid number at position %d" % start)
            if src[j] == "0":
                j += 1
            else:
                while j < n and is_digit(src[j]):
                    j += 1
            is_float = False
            if j < n and src[j] == ".":
                j += 1
                if j >= n or not is_digit(src[j]):
                    fail("PARSE_ERROR", "invalid number at position %d" % start)
                while j < n and is_digit(src[j]):
                    j += 1
                is_float = True
            if j < n and (is_ident_char(src[j]) or src[j] == "."):
                fail("PARSE_ERROR", "invalid number at position %d" % start)
            text = src[i:j]
            val = float(text) if is_float else int(text)
            toks.append(("NUM", val, start))
            i = j
            continue
        if c == '"':
            i += 1
            buf = []
            while True:
                if i >= n:
                    fail("PARSE_ERROR", "unterminated string at position %d" % start)
                ch = src[i]
                if ch == "\\":
                    if i + 1 >= n:
                        fail("PARSE_ERROR", "unterminated string at position %d" % start)
                    nxt = src[i + 1]
                    if nxt not in ('"', "\\"):
                        fail("PARSE_ERROR", "invalid escape '\\%s' at position %d" % (nxt, i))
                    buf.append(nxt)
                    i += 2
                    continue
                if ch == '"':
                    i += 1
                    break
                buf.append(ch)
                i += 1
            toks.append(("STR", "".join(buf), start))
            continue
        if src.startswith(":=", i):
            toks.append((":=", ":=", start))
            i += 2
            continue
        matched = False
        for op in OPS:
            if src.startswith(op, i):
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
        fail("PARSE_ERROR", "unexpected character %r at position %d" % (c, start))
    toks.append(("EOF", None, n))
    return toks


# ---------------------------------------------------------------- parser

class Parser:
    def __init__(self, src):
        self.toks = tokenize(src)
        self.pos = 0

    def peek(self):
        return self.toks[self.pos]

    def next(self):
        t = self.toks[self.pos]
        self.pos += 1
        return t

    def describe(self, t):
        if t[0] == "EOF":
            return "end of query"
        return "%r at position %d" % (t[1], t[2])

    def expect_kw(self, kw):
        t = self.next()
        if t[0] != "KW" or t[1] != kw:
            fail("PARSE_ERROR", "expected %s, got %s" % (kw, self.describe(t)))

    def is_kw(self, kw):
        t = self.peek()
        return t[0] == "KW" and t[1] == kw

    def is_word(self, word, offset=0):
        t = self.toks[min(self.pos + offset, len(self.toks) - 1)]
        return t[0] == "IDENT" and t[1].upper() == word

    def parse_query(self):
        self.expect_kw("SELECT")
        select = self.parse_select_list()
        self.expect_kw("FROM")
        t = self.next()
        if t[0] != "IDENT":
            fail("PARSE_ERROR", "expected source alias, got %s" % self.describe(t))
        from_alias = (t[1], t[2])
        where = None
        gloss = None
        if self.is_word("GLOSS"):
            gloss = self.parse_gloss()
        if self.is_kw("WHERE"):
            self.next()
            where = self.parse_or()
        if gloss is None and self.is_word("GLOSS"):
            gloss = self.parse_gloss()
        joins = []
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
                    fail("PARSE_ERROR", "expected LEFT, RIGHT or BOTH after PRESERVING, got %s"
                         % self.describe(t))
                flavor = w
            t = self.next()
            if t[0] != "IDENT":
                fail("PARSE_ERROR", "expected source alias after CONFLATE, got %s" % self.describe(t))
            alias = t[1]
            if not self.is_word("UPON"):
                fail("PARSE_ERROR", "expected UPON, got %s" % self.describe(self.peek()))
            self.next()
            conds = [self.parse_join_conjunct()]
            while self.is_kw("AND"):
                self.next()
                conds.append(self.parse_join_conjunct())
            joins.append({"flavor": flavor, "alias": alias, "conds": conds})
        if where is None and joins and self.is_kw("WHERE"):
            self.next()
            where = self.parse_or()
        if gloss is None and joins and self.is_word("GLOSS"):
            gloss = self.parse_gloss()
        group_by = None
        if self.is_word("GROUP"):
            self.next()
            if not self.is_word("BY"):
                fail("PARSE_ERROR", "expected BY, got %s" % self.describe(self.peek()))
            self.next()
            group_by = [self.parse_field_ref()]
            while self.peek()[0] == ",":
                self.next()
                group_by.append(self.parse_field_ref())
        t = self.peek()
        if t[0] != "EOF":
            fail("PARSE_ERROR", "unexpected token %s" % self.describe(t))
        return {"select": select, "from": from_alias, "where": where,
                "joins": joins, "group_by": group_by, "gloss": gloss}

    def parse_gloss(self):
        self.next()
        strict = False
        if self.is_word("STRICT"):
            self.next()
            strict = True
        t = self.next()
        if t[0] != "{":
            fail("PARSE_ERROR", "expected '{' after GLOSS, got %s" % self.describe(t))
        decls = []
        while True:
            t = self.next()
            if t[0] != "IDENT":
                fail("PARSE_ERROR", "expected canonical label name, got %s" % self.describe(t))
            name = t[1]
            t2 = self.next()
            if t2[0] != ":=":
                fail("PARSE_ERROR", "expected ':=' after canonical label, got %s" % self.describe(t2))
            cands = [self.parse_field_ref()]
            while self.peek()[0] == "|":
                self.next()
                cands.append(self.parse_field_ref())
            default = MISSING
            if self.is_word("DEFAULT"):
                self.next()
                default = self.parse_literal()
            decls.append({"name": name, "cands": cands, "default": default, "pos": t[2]})
            t = self.next()
            if t[0] == "}":
                break
            if t[0] != ",":
                fail("PARSE_ERROR", "expected ',' or '}' in GLOSS, got %s" % self.describe(t))
        return {"strict": strict, "decls": decls}

    def parse_join_conjunct(self):
        left = self.parse_field_ref()
        t = self.next()
        if t[0] != "OP" or t[1] != "=":
            fail("PARSE_ERROR", "expected '=' in UPON predicate, got %s" % self.describe(t))
        right = self.parse_field_ref()
        return (left, right)

    def parse_select_list(self):
        if self.peek()[0] == "*":
            self.next()
            if self.peek()[0] == ",":
                comma = self.peek()
                rest = []
                while self.peek()[0] == ",":
                    self.next()
                    rest.append(self.parse_select_item())
                if any(it["agg"] for it in rest):
                    fail("SEMANTIC_ERROR", "SELECT * cannot be combined with aggregates")
                fail("PARSE_ERROR", "unexpected token %s" % self.describe(comma))
            return None
        items = [self.parse_select_item()]
        while self.peek()[0] == ",":
            self.next()
            items.append(self.parse_select_item())
        return items

    def parse_select_item(self):
        t = self.peek()
        if t[0] == "IDENT" and self.toks[self.pos + 1][0] == "(":
            fname = t[1].upper()
            if fname not in AGG_FUNCS:
                fail("PARSE_ERROR", "unknown function %r at position %d" % (t[1], t[2]))
            self.next()
            self.next()
            if self.peek()[0] == "*":
                if fname != "COUNT":
                    fail("PARSE_ERROR", "%s(*) is not allowed at position %d" % (fname, self.peek()[2]))
                self.next()
                arg = None
                argtext = "*"
            else:
                arg = self.parse_field_ref()
                argtext = ".".join(arg)
            t2 = self.next()
            if t2[0] != ")":
                fail("PARSE_ERROR", "expected ')', got %s" % self.describe(t2))
            canon = AGG_FUNCS[fname]
            item = {"agg": canon, "field": arg, "key": "%s(%s)" % (canon, argtext), "star": None}
        elif (t[0] == "IDENT" and self.toks[self.pos + 1][0] == "."
              and self.toks[min(self.pos + 2, len(self.toks) - 1)][0] == "*"):
            if t[1].upper() == "CANON":
                fail("PARSE_ERROR", "wildcard CANON.* is not allowed at position %d" % t[2])
            self.next()
            self.next()
            self.next()
            return {"agg": None, "field": None, "key": None, "star": t[1]}
        else:
            f = self.parse_field_ref()
            item = {"agg": None, "field": f, "key": ".".join(f), "star": None}
        if self.is_word("AS"):
            self.next()
            t = self.next()
            if t[0] != "IDENT":
                fail("PARSE_ERROR", "expected alias name after AS, got %s" % self.describe(t))
            item["key"] = t[1]
        return item

    def parse_field_ref(self):
        t = self.next()
        if t[0] != "IDENT":
            fail("PARSE_ERROR", "expected field name, got %s" % self.describe(t))
        if t[1].upper() == "CANON" and self.peek()[0] == ".":
            self.next()
            t2 = self.next()
            if t2[0] == "*":
                fail("PARSE_ERROR", "wildcard CANON.* is not allowed at position %d" % t2[2])
            if t2[0] != "IDENT":
                fail("PARSE_ERROR", "expected canonical label after 'CANON.', got %s" % self.describe(t2))
            if self.peek()[0] == ".":
                fail("PARSE_ERROR", "unexpected token %s" % self.describe(self.peek()))
            return CanonRef(("CANON", t2[1]))
        parts = [t[1]]
        while self.peek()[0] == ".":
            self.next()
            t = self.next()
            if t[0] != "IDENT":
                fail("PARSE_ERROR", "expected field name after '.', got %s" % self.describe(t))
            parts.append(t[1])
        return tuple(parts)

    def parse_or(self):
        left = self.parse_and()
        while self.is_kw("OR"):
            self.next()
            right = self.parse_and()
            left = ("OR", left, right)
        return left

    def parse_and(self):
        left = self.parse_primary()
        while self.is_kw("AND"):
            self.next()
            right = self.parse_primary()
            left = ("AND", left, right)
        return left

    def parse_primary(self):
        t = self.peek()
        if t[0] == "(":
            self.next()
            e = self.parse_or()
            t = self.next()
            if t[0] != ")":
                fail("PARSE_ERROR", "expected ')', got %s" % self.describe(t))
            return e
        field = self.parse_field_ref()
        t = self.next()
        if t[0] != "OP":
            fail("PARSE_ERROR", "expected comparison operator, got %s" % self.describe(t))
        op = t[1]
        lit = self.parse_literal()
        return ("CMP", field, op, lit)

    def parse_literal(self):
        t = self.next()
        if t[0] in ("NUM", "STR"):
            return t[1]
        if t[0] == "KW" and t[1] in ("TRUE", "FALSE", "NULL"):
            return {"TRUE": True, "FALSE": False, "NULL": None}[t[1]]
        fail("PARSE_ERROR", "expected literal, got %s" % self.describe(t))


# ---------------------------------------------------------------- evaluation

def resolve(record, path):
    cur = record
    for p in path:
        if isinstance(cur, dict):
            cur = cur.get(p)
        else:
            return None
    return cur


def kind(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "num"
    if isinstance(v, str):
        return "str"
    return "complex"


def compare(value, op, lit):
    vk, lk = kind(value), kind(lit)
    if lk == "null":
        if op == "=":
            return vk == "null"
        if op == "!=":
            return vk in ("bool", "num", "str")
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


def canon_eval(row, name, present=False):
    d = CANONS[name]
    result = MISSING
    any_present = False
    for cand in d["cands"]:
        v = present_value(row, cand)
        if v is MISSING:
            continue
        any_present = True
        if v is None:
            continue
        if result is MISSING:
            result = v
            if not d["strict"]:
                break
        elif value_key(v) != value_key(result):
            fail("RUNTIME_ERROR", "LOGQL_ERROR: conflict in CANON.%s" % name)
    if result is MISSING:
        if d["default"] is not MISSING:
            return d["default"]
        if present and not any_present:
            return MISSING
        return None
    return result


def get_value(row, ref):
    if ref[0] == CANON_KEY:
        return canon_eval(row, ref[1])
    rec = row.get(ref[0])
    if rec is None:
        return None
    return resolve(rec, ref[1])


def evaluate(expr, row):
    tag = expr[0]
    if tag == "AND":
        return evaluate(expr[1], row) and evaluate(expr[2], row)
    if tag == "OR":
        return evaluate(expr[1], row) or evaluate(expr[2], row)
    _, field, op, lit = expr
    return compare(get_value(row, field), op, lit)


# ---------------------------------------------------------------- IO / CLI

def _reject_constant(name):
    raise ValueError("invalid JSON constant %s" % name)


def read_records(path):
    try:
        with open(path, "rb") as f:
            data = f.read()
    except FileNotFoundError:
        fail("IO_ERROR", "log file not found: %s" % path)
    except OSError as e:
        fail("IO_ERROR", "cannot read log file %s: %s" % (path, e.strerror or e))
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        fail("INPUT_ERROR", "log file is not valid UTF-8")
    if text.startswith("﻿"):
        text = text[1:]
    records = []
    for lineno, line in enumerate(text.split("\n"), 1):
        if line.strip() == "":
            continue
        try:
            obj = json.loads(line, parse_constant=_reject_constant)
        except ValueError as e:
            fail("INPUT_ERROR", "invalid JSON on line %d: %s" % (lineno, e))
        if not isinstance(obj, dict):
            fail("INPUT_ERROR", "line %d is not a JSON object" % lineno)
        records.append(obj)
    return records


def parse_args(argv):
    opts = {"sources": []}
    known = {"--log-file": "log_file", "--query": "query", "--output": "output", "--source": "source"}
    i = 0
    while i < len(argv):
        a = argv[i]
        if "=" in a and a.split("=", 1)[0] in known:
            k, v = a.split("=", 1)
        elif a in known:
            k = a
            if i + 1 >= len(argv):
                fail("USAGE_ERROR", "missing value for %s" % a)
            i += 1
            v = argv[i]
        else:
            fail("USAGE_ERROR", "unknown argument: %s" % a)
        name = known[k]
        if name == "source":
            if "=" not in v:
                fail("USAGE_ERROR", "invalid --source value (expected alias=path): %s" % v)
            alias, path = v.split("=", 1)
            if not alias or not is_ident_start(alias[0]) or not all(is_ident_char(c) for c in alias):
                fail("USAGE_ERROR", "invalid source alias: %r" % alias)
            if path == "":
                fail("USAGE_ERROR", "missing path for source alias %s" % alias)
            opts["sources"].append((alias, path))
        else:
            if name in opts:
                fail("USAGE_ERROR", "duplicate argument: %s" % k)
            opts[name] = v
        i += 1
    if "query" not in opts:
        fail("USAGE_ERROR", "missing required argument: --query")
    if "log_file" not in opts and not opts["sources"]:
        fail("USAGE_ERROR", "missing required argument: --log-file or --source")
    return opts


def bind_sources(opts):
    bindings = {}
    pairs = list(opts["sources"])
    if "log_file" in opts:
        pairs.insert(0, ("logs", opts["log_file"]))
    for alias, path in pairs:
        if alias in bindings and bindings[alias] != path:
            fail("SEMANTIC_ERROR", "conflicting bindings for source alias '%s'" % alias)
        bindings[alias] = path
    return bindings


def resolve_present(record, path):
    cur = record
    for p in path:
        if isinstance(cur, dict) and p in cur:
            cur = cur[p]
        else:
            return MISSING
    return cur


def present_value(row, ref):
    if ref[0] == CANON_KEY:
        return canon_eval(row, ref[1], present=True)
    rec = row.get(ref[0])
    if rec is None:
        return None  # null-extended side of an outer conflation
    return resolve_present(rec, ref[1])


def group_value(v):
    if isinstance(v, (dict, list)):
        return None
    return v


def value_key(v):
    """Hashable key implementing deep equality with distinct JSON types."""
    if v is None:
        return ("n",)
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("d", v)
    if isinstance(v, str):
        return ("s", v)
    if isinstance(v, list):
        return ("a", tuple(value_key(x) for x in v))
    if isinstance(v, dict):
        return ("o", frozenset((k, value_key(x)) for k, x in v.items()))
    return ("?", repr(v))


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


class AggState:
    __slots__ = ("func", "field", "count", "total", "nnum", "num", "str", "seen", "uniq")

    def __init__(self, func, field):
        self.func = func
        self.field = field
        self.count = 0
        self.total = 0
        self.nnum = 0
        self.num = MISSING
        self.str = MISSING
        self.seen = set()
        self.uniq = []

    def add(self, rec):
        f = self.func
        if f == "COUNT":
            if self.field is None:
                self.count += 1
            else:
                v = present_value(rec, self.field)
                if v is not MISSING and v is not None:
                    self.count += 1
            return
        v = present_value(rec, self.field)
        if v is MISSING:
            return
        if f in ("SUM", "AVG"):
            if is_num(v):
                self.total += v
                self.nnum += 1
        elif f in ("MIN", "MAX"):
            if is_num(v):
                if self.num is MISSING or (v < self.num if f == "MIN" else v > self.num):
                    self.num = v
            elif isinstance(v, str):
                if self.str is MISSING or (v < self.str if f == "MIN" else v > self.str):
                    self.str = v
        elif f == "UNIQUE":
            k = value_key(v)
            if k not in self.seen:
                self.seen.add(k)
                self.uniq.append(v)

    def result(self):
        f = self.func
        if f == "COUNT":
            return self.count
        if f == "SUM":
            return self.total if self.nnum else None
        if f == "AVG":
            return self.total / self.nnum if self.nnum else None
        if f in ("MIN", "MAX"):
            if self.num is not MISSING:
                return self.num
            if self.str is not MISSING:
                return self.str
            return None
        return self.uniq


def validate(select, group_by):
    has_agg = select is not None and any(it["agg"] for it in select)
    if group_by is not None:
        seen = set()
        for g in group_by:
            if g["ref"] in seen:
                fail("SEMANTIC_ERROR", "duplicate field in GROUP BY: %s" % g["text"])
            seen.add(g["ref"])
    if select is None:
        if group_by is not None:
            fail("SEMANTIC_ERROR", "SELECT * is not allowed with GROUP BY")
        return False
    has_star = any(it["star"] for it in select)
    if has_star and (has_agg or group_by is not None):
        fail("SEMANTIC_ERROR", "alias.* cannot be combined with aggregates or GROUP BY")
    if not has_agg and group_by is None:
        return False
    gset = set(g["ref"] for g in group_by or ())
    for it in select:
        if it["agg"] is None and it["field"] not in gset:
            if group_by is None:
                fail("SEMANTIC_ERROR", "field %s must be aggregated or appear in GROUP BY" % it["key"])
            fail("SEMANTIC_ERROR", "field %s is not in GROUP BY" % it["text"])
    return True


def aggregate(rows, select, group_by):
    groups = {}
    order = []
    grefs = [g["ref"] for g in group_by or []]
    for row in rows:
        gvals = [group_value(get_value(row, g)) for g in grefs]
        key = tuple(value_key(v) for v in gvals)
        entry = groups.get(key)
        if entry is None:
            entry = (dict(zip(grefs, gvals)),
                     [AggState(it["agg"], it["field"]) if it["agg"] else None for it in select])
            groups[key] = entry
            order.append(key)
        for st in entry[1]:
            if st is not None:
                st.add(row)
    if group_by is None and not order:
        entry = ({}, [AggState(it["agg"], it["field"]) if it["agg"] else None for it in select])
        groups[()] = entry
        order.append(())
    out = []
    for key in order:
        gmap, states = groups[key]
        row = {}
        for it, st in zip(select, states):
            row[it["key"]] = st.result() if st is not None else gmap[it["field"]]
        out.append(row)
    return out


class Binder:
    """Resolves raw field paths to (alias, path) references."""

    def __init__(self, anchor, aliases, multi):
        self.anchor = anchor
        self.aliases = aliases
        self.multi = multi
        self.in_where = False

    def ref(self, parts, scope=None):
        if isinstance(parts, CanonRef):
            name = parts[1]
            if name not in CANONS:
                fail("SEMANTIC_ERROR", "undeclared canonical label 'CANON.%s'" % name)
            if self.in_where and any(c[0] != self.anchor for c in CANONS[name]["cands"]):
                fail("SEMANTIC_ERROR", "CANON.%s cannot be used in WHERE: not all candidates "
                     "reference the anchor source '%s'" % (name, self.anchor))
            return (CANON_KEY, name)
        scope = self.aliases if scope is None else scope
        text = ".".join(parts)
        if self.multi:
            if len(parts) < 2:
                fail("SEMANTIC_ERROR", "field reference '%s' must be qualified with a source alias" % text)
            if parts[0] not in scope:
                fail("SEMANTIC_ERROR", "unknown source alias '%s' in '%s'" % (parts[0], text))
            return (parts[0], tuple(parts[1:]))
        if len(parts) >= 2 and parts[0] == self.anchor:
            return (self.anchor, tuple(parts[1:]))
        return (self.anchor, tuple(parts))

    def expr(self, e):
        if e[0] in ("AND", "OR"):
            return (e[0], self.expr(e[1]), self.expr(e[2]))
        _, field, op, lit = e
        return ("CMP", self.ref(field), op, lit)


def plan(q, bindings, only_log_file):
    anchor, apos = q["from"]
    if anchor not in bindings:
        if only_log_file:
            fail("PARSE_ERROR", "expected table 'logs', got %r at position %d" % (anchor, apos))
        fail("SEMANTIC_ERROR", "unknown source alias '%s'" % anchor)
    aliases = [anchor]
    for j in q["joins"]:
        if j["alias"] not in bindings:
            fail("SEMANTIC_ERROR", "unknown source alias '%s'" % j["alias"])
        if j["alias"] in aliases:
            fail("SEMANTIC_ERROR", "source alias '%s' is used more than once" % j["alias"])
        aliases.append(j["alias"])
    multi = bool(q["joins"])
    binder = Binder(anchor, aliases, multi)
    CANONS.clear()
    if q["gloss"] is not None:
        strict = q["gloss"]["strict"]
        for d in q["gloss"]["decls"]:
            if d["name"] in CANONS:
                fail("SEMANTIC_ERROR", "canonical label 'CANON.%s' is declared more than once" % d["name"])
            cands = []
            for c in d["cands"]:
                text = ".".join(c)
                if isinstance(c, CanonRef):
                    fail("SEMANTIC_ERROR", "candidate '%s' cannot reference a canonical label" % text)
                if len(c) >= 2 and c[0] in aliases:
                    cands.append((c[0], tuple(c[1:])))
                elif only_log_file and not multi:
                    cands.append(binder.ref(c))
                else:
                    fail("SEMANTIC_ERROR", "unknown source alias '%s' in '%s'" % (c[0], text))
            CANONS[d["name"]] = {"cands": cands, "default": d["default"], "strict": strict}
    select = q["select"]
    if select is None and multi:
        fail("SEMANTIC_ERROR", "SELECT * is not allowed with CONFLATE; use alias.*")
    if select is not None:
        for it in select:
            if it["star"] is not None:
                if it["star"] not in aliases:
                    fail("SEMANTIC_ERROR", "unknown source alias '%s' in '%s.*'" % (it["star"], it["star"]))
            elif it["field"] is not None:
                it["text"] = ".".join(it["field"])
                it["field"] = binder.ref(it["field"])
        seen = set()
        for it in select:
            if it["key"] is None:
                continue
            if it["key"] in seen:
                fail("SEMANTIC_ERROR", "duplicate output key '%s'" % it["key"])
            seen.add(it["key"])
    binder.in_where = True
    where = binder.expr(q["where"]) if q["where"] is not None else None
    binder.in_where = False
    group_by = None
    if q["group_by"] is not None:
        group_by = [{"ref": binder.ref(g), "text": ".".join(g)} for g in q["group_by"]]
    joins = []
    for idx, j in enumerate(q["joins"]):
        scope = aliases[:idx + 2]
        conds = []
        for lp, rp in j["conds"]:
            lr, rr = binder.ref(lp, scope), binder.ref(rp, scope)
            if lr[0] == rr[0] and lr[0] != CANON_KEY:
                fail("SEMANTIC_ERROR", "UPON predicate sides must reference different aliases: %s = %s"
                     % (".".join(lp), ".".join(rp)))
            conds.append((lr, rr, ref_side(lr, j["alias"], scope), ref_side(rr, j["alias"], scope)))
        joins.append({"flavor": j["flavor"], "alias": j["alias"], "conds": conds})
    grouped = validate(select, group_by)
    return {"anchor": anchor, "aliases": aliases, "multi": multi, "select": select,
            "where": where, "group_by": group_by, "joins": joins, "grouped": grouped}


def ref_side(ref, new_alias, scope):
    """'new' if the reference is evaluated against the conflated source, else 'old'."""
    if ref[0] != CANON_KEY:
        return "new" if ref[0] == new_alias else "old"
    cands = [c for c in CANONS[ref[1]]["cands"] if c[0] in scope]
    if not cands:
        return "old"
    if all(c[0] == new_alias for c in cands):
        return "new"
    if all(c[0] != new_alias for c in cands):
        return "old"
    return "new" if cands[0][0] == new_alias else "old"


def conflate(rows, prior_aliases, join, records):
    alias = join["alias"]
    flavor = join["flavor"]
    conds = join["conds"]
    new_refs, old_refs = [], []
    hashable = True
    for lr, rr, ls, rs in conds:
        if rs == "new" and ls == "old":
            new_refs.append(rr)
            old_refs.append(lr)
        elif ls == "new" and rs == "old":
            new_refs.append(lr)
            old_refs.append(rr)
        else:
            hashable = False
    right_rows = [{alias: r} for r in records]
    matches = []
    left_matched = [False] * len(rows)
    right_matched = [False] * len(records)
    if hashable:
        index = {}
        for ri, rrow in enumerate(right_rows):
            k = tuple(value_key(get_value(rrow, ref)) for ref in new_refs)
            index.setdefault(k, []).append(ri)
        for li, lrow in enumerate(rows):
            k = tuple(value_key(get_value(lrow, ref)) for ref in old_refs)
            for ri in index.get(k, ()):
                matches.append((li, ri))
    else:
        for li, lrow in enumerate(rows):
            for ri, rec in enumerate(records):
                merged = dict(lrow)
                merged[alias] = rec
                if all(value_key(get_value(merged, a)) == value_key(get_value(merged, b))
                       for a, b, _, _ in conds):
                    matches.append((li, ri))
    for li, ri in matches:
        left_matched[li] = True
        right_matched[ri] = True

    def merge(li, ri):
        merged = dict(rows[li])
        merged[alias] = records[ri]
        return merged

    if flavor == "LEFT":
        # anchor order; unmatched anchor rows stay in their anchor position
        by_left = {}
        for li, ri in matches:
            by_left.setdefault(li, []).append(ri)
        out = []
        for li, lrow in enumerate(rows):
            if li in by_left:
                out.extend(merge(li, ri) for ri in by_left[li])
            else:
                merged = dict(lrow)
                merged[alias] = None
                out.append(merged)
        return out
    if flavor == "BOTH":
        matches.sort(key=lambda m: (m[1], m[0]))
    out = [merge(li, ri) for li, ri in matches]
    if flavor == "BOTH":
        for li, lrow in enumerate(rows):
            if not left_matched[li]:
                merged = dict(lrow)
                merged[alias] = None
                out.append(merged)
    if flavor in ("RIGHT", "BOTH"):
        for ri, rec in enumerate(records):
            if not right_matched[ri]:
                merged = {a: None for a in prior_aliases}
                merged[alias] = rec
                out.append(merged)
    return out


def star_keys(records):
    keys = {}
    for r in records:
        for k in r:
            if k not in keys:
                keys[k] = True
    return list(keys)


def run(argv):
    opts = parse_args(argv)
    bindings = bind_sources(opts)
    q = Parser(opts["query"]).parse_query()
    p = plan(q, bindings, not opts["sources"])
    data = {}
    for alias in p["aliases"]:
        data[alias] = read_records(bindings[alias])
    anchor = p["anchor"]
    rows = [{anchor: r} for r in data[anchor]]
    for idx, j in enumerate(p["joins"]):
        rows = conflate(rows, p["aliases"][:idx + 1], j, data[j["alias"]])
    if p["where"] is not None:
        rows = [r for r in rows if evaluate(p["where"], r)]
    select = p["select"]
    if p["grouped"]:
        out = aggregate(rows, select, p["group_by"])
    elif select is None:
        out = [r[anchor] for r in rows]
    else:
        cols = []
        for it in select:
            if it["star"] is not None:
                a = it["star"]
                for k in star_keys(data[a]):
                    cols.append(("%s.%s" % (a, k), (a, (k,))))
            else:
                cols.append((it["key"], it["field"]))
        seen = set()
        for key, _ in cols:
            if key in seen:
                fail("SEMANTIC_ERROR", "duplicate output key '%s'" % key)
            seen.add(key)
        out = [{key: get_value(r, ref) for key, ref in cols} for r in rows]
    payload = json.dumps(out, ensure_ascii=False)
    if opts.get("output") is not None:
        try:
            with open(opts["output"], "w", encoding="utf-8") as f:
                f.write(payload)
                f.write("\n")
        except OSError as e:
            fail("IO_ERROR", "cannot write output file %s: %s" % (opts["output"], e.strerror or e))
    else:
        sys.stdout.buffer.write(payload.encode("utf-8") + b"\n")
        sys.stdout.flush()


def short_code(code):
    return "E_" + code.split("_")[0]


def main():
    try:
        run(sys.argv[1:])
    except LogQLError as e:
        err = {"error": {"code": e.code, "message": e.message}, "code": short_code(e.code)}
        sys.stderr.write(json.dumps(err) + "\n")
        sys.exit(1)
    except RecursionError:
        sys.stderr.write(json.dumps({"error": {"code": "PARSE_ERROR", "message": "query too deeply nested"}, "code": "E_PARSE"}) + "\n")
        sys.exit(1)
    except Exception as e:  # pragma: no cover
        sys.stderr.write(json.dumps({"error": {"code": "INTERNAL_ERROR", "message": str(e)}, "code": "E_INTERNAL"}) + "\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
