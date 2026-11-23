#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of CSV files."""
import argparse
import csv
import os
import re
import sys


class QueryError(Exception):
    pass


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC",
    "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "NULL", "IS", "IN",
}

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<comment>--[^\n]*)
  | (?P<num>\d+(?:\.\d+)?)
  | (?P<str>'(?:[^']|'')*')
  | (?P<qid>"(?:[^"]|"")*"|`[^`]*`)
  | (?P<id>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|!=|<>|=|<|>)
  | (?P<punct>[(),.*;])
    """,
    re.VERBOSE,
)


class Tok:
    __slots__ = ("kind", "value", "start", "end")

    def __init__(self, kind, value, start, end):
        self.kind, self.value, self.start, self.end = kind, value, start, end

    def __repr__(self):
        return f"Tok({self.kind},{self.value!r})"


def tokenize(text):
    toks = []
    pos = 0
    while pos < len(text):
        m = TOKEN_RE.match(text, pos)
        if not m:
            raise QueryError(f"Unexpected character at position {pos}: {text[pos]!r}")
        kind = m.lastgroup
        raw = m.group()
        if kind in ("ws", "comment"):
            pass
        elif kind == "num":
            toks.append(Tok("num", float(raw) if "." in raw else int(raw), m.start(), m.end()))
        elif kind == "str":
            toks.append(Tok("str", raw[1:-1].replace("''", "'"), m.start(), m.end()))
        elif kind == "qid":
            v = raw[1:-1]
            if raw[0] == '"':
                v = v.replace('""', '"')
            toks.append(Tok("id", v, m.start(), m.end()))
        elif kind == "id":
            if raw.upper() in KEYWORDS:
                toks.append(Tok("kw", raw.upper(), m.start(), m.end()))
            else:
                toks.append(Tok("id", raw, m.start(), m.end()))
        elif kind == "op":
            toks.append(Tok("op", "!=" if raw == "<>" else raw, m.start(), m.end()))
        else:
            toks.append(Tok("punct", raw, m.start(), m.end()))
        pos = m.end()
    # Drop trailing semicolons
    while toks and toks[-1].kind == "punct" and toks[-1].value == ";":
        toks.pop()
    toks.append(Tok("eof", None, len(text), len(text)))
    return toks


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class Literal:
    def __init__(self, value):
        self.value = value


class ColumnRef:
    def __init__(self, parts):
        self.parts = parts  # list of identifiers; last one is column name
        self.resolved = None  # (source_index, column_index)

    @property
    def name(self):
        return self.parts[-1]


class Aggregate:
    def __init__(self, func, arg):
        self.func = func  # COUNT/SUM/MIN/MAX
        self.arg = arg  # None for COUNT(*), else ColumnRef


class BinOp:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Not:
    def __init__(self, operand):
        self.operand = operand


class IsNull:
    def __init__(self, operand, negated):
        self.operand, self.negated = operand, negated


class InList:
    def __init__(self, operand, items, negated):
        self.operand, self.items, self.negated = operand, items, negated


AGG_FUNCS = {"COUNT", "SUM", "MIN", "MAX"}


class Query:
    def __init__(self):
        self.distinct = False
        self.select = []  # list of (expr, alias, text) ; expr None means '*'
        self.from_table = None  # (name, alias)
        self.join = None  # (kind, (name, alias), on_expr)
        self.where = None
        self.group_by = []
        self.having = None
        self.order_by = []  # (expr, desc)
        self.limit = None
        self.offset = None


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Parser:
    def __init__(self, text):
        self.text = text
        self.toks = tokenize(text)
        self.i = 0

    def peek(self, offset=0):
        return self.toks[min(self.i + offset, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def at_kw(self, *kws):
        t = self.peek()
        return t.kind == "kw" and t.value in kws

    def at_punct(self, p):
        t = self.peek()
        return t.kind == "punct" and t.value == p

    def accept_kw(self, kw):
        if self.at_kw(kw):
            return self.next()
        return None

    def expect_kw(self, kw):
        t = self.next()
        if t.kind != "kw" or t.value != kw:
            raise QueryError(f"Expected {kw}, got {t.value!r}")
        return t

    def expect_punct(self, p):
        t = self.next()
        if t.kind != "punct" or t.value != p:
            raise QueryError(f"Expected {p!r}, got {t.value!r}")
        return t

    def expect_id(self):
        t = self.next()
        if t.kind != "id":
            raise QueryError(f"Expected identifier, got {t.value!r}")
        return t.value

    def parse(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        q.select.append(self.parse_select_item())
        while self.at_punct(","):
            self.next()
            q.select.append(self.parse_select_item())
        self.expect_kw("FROM")
        q.from_table = self.parse_table_ref()
        if self.at_kw("INNER", "LEFT", "RIGHT", "FULL", "JOIN"):
            kind = "INNER"
            if self.at_kw("INNER", "LEFT", "RIGHT", "FULL"):
                kind = self.next().value
                self.accept_kw("OUTER")
            self.expect_kw("JOIN")
            table = self.parse_table_ref()
            self.expect_kw("ON")
            on = self.parse_expr()
            q.join = (kind, table, on)
        if self.accept_kw("WHERE"):
            q.where = self.parse_expr()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.parse_column_ref())
            while self.at_punct(","):
                self.next()
                q.group_by.append(self.parse_column_ref())
        if self.accept_kw("HAVING"):
            q.having = self.parse_expr()
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            q.order_by.append(self.parse_order_item())
            while self.at_punct(","):
                self.next()
                q.order_by.append(self.parse_order_item())
        if self.accept_kw("LIMIT"):
            q.limit = self.parse_nonneg_int()
        if self.accept_kw("OFFSET"):
            q.offset = self.parse_nonneg_int()
        t = self.peek()
        if t.kind != "eof":
            raise QueryError(f"Unexpected token {t.value!r}")
        return q

    def parse_nonneg_int(self):
        t = self.next()
        if t.kind != "num" or not isinstance(t.value, int):
            raise QueryError("Expected non-negative integer")
        return t.value

    def parse_select_item(self):
        if self.at_punct("*"):
            self.next()
            return (None, None, "*")
        start = self.peek().start
        expr = self.parse_expr()
        end = self.toks[self.i - 1].end
        text = self.text[start:end]
        alias = None
        if self.accept_kw("AS"):
            alias = self.expect_id()
        elif self.peek().kind == "id":
            alias = self.next().value
        return (expr, alias, text)

    def parse_table_ref(self):
        parts = [self.expect_id()]
        while self.at_punct("."):
            self.next()
            parts.append(self.expect_id())
        name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.expect_id()
        elif self.peek().kind == "id":
            alias = self.next().value
        return (name, alias)

    def parse_column_ref(self):
        parts = [self.expect_id()]
        while self.at_punct("."):
            self.next()
            parts.append(self.expect_id())
        return ColumnRef(parts)

    def parse_order_item(self):
        expr = self.parse_expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return (expr, desc)

    # boolean expressions -------------------------------------------------
    def parse_expr(self):
        left = self.parse_and()
        while self.accept_kw("OR"):
            left = BinOp("OR", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_not()
        while self.accept_kw("AND"):
            left = BinOp("AND", left, self.parse_not())
        return left

    def parse_not(self):
        if self.accept_kw("NOT"):
            return Not(self.parse_not())
        return self.parse_comparison()

    def parse_comparison(self):
        left = self.parse_primary()
        t = self.peek()
        if t.kind == "op":
            self.next()
            return BinOp(t.value, left, self.parse_primary())
        if self.at_kw("NOT") and self.peek(1).kind == "kw" and self.peek(1).value == "LIKE":
            self.next()
            self.next()
            return Not(BinOp("LIKE", left, self.parse_primary()))
        if self.accept_kw("LIKE"):
            return BinOp("LIKE", left, self.parse_primary())
        if self.at_kw("IN") or (self.at_kw("NOT") and self.peek(1).kind == "kw"
                                and self.peek(1).value == "IN"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("IN")
            self.expect_punct("(")
            items = [self.parse_primary()]
            while self.at_punct(","):
                self.next()
                items.append(self.parse_primary())
            self.expect_punct(")")
            return InList(left, items, neg)
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, neg)
        return left

    def parse_primary(self):
        t = self.peek()
        if t.kind == "punct" and t.value == "(":
            self.next()
            e = self.parse_expr()
            self.expect_punct(")")
            return e
        if t.kind == "num":
            self.next()
            return Literal(t.value)
        if t.kind == "op" and t.value == "-" :
            raise QueryError("Unexpected '-'")
        if t.kind == "str":
            self.next()
            return Literal(t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.next()
            return Literal(None)
        if t.kind == "id":
            nxt = self.peek(1)
            if t.value.upper() in AGG_FUNCS and nxt.kind == "punct" and nxt.value == "(":
                func = t.value.upper()
                self.next()
                self.next()
                if self.at_punct("*"):
                    if func != "COUNT":
                        raise QueryError(f"{func}(*) is not allowed")
                    self.next()
                    arg = None
                else:
                    arg = self.parse_column_ref()
                self.expect_punct(")")
                return Aggregate(func, arg)
            return self.parse_column_ref()
        raise QueryError(f"Unexpected token {t.value!r}")


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

def discover_tables(data_dir):
    if not os.path.isdir(data_dir):
        raise QueryError(f"Data directory not found: {data_dir}")
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for fname in sorted(files):
            if not fname.lower().endswith(".csv"):
                continue
            path = os.path.join(root, fname)
            rel = os.path.relpath(path, data_dir)
            parts = rel.split(os.sep)
            parts[-1] = parts[-1][: -len(".csv")]
            parts = [p.replace(".", "_") for p in parts]
            tables[".".join(parts)] = path
    return tables


def _parse_number(s):
    try:
        return int(s)
    except ValueError:
        pass
    try:
        f = float(s)
    except ValueError:
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


def load_table(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        try:
            header = next(reader)
        except StopIteration:
            raise QueryError(f"Invalid CSV (no header): {path}")
        header = [h.strip() for h in header]
        if not any(header):
            raise QueryError(f"Invalid CSV (no header): {path}")
        raw_rows = []
        for r in reader:
            if not r:
                continue
            r = list(r[: len(header)]) + [""] * (len(header) - len(r))
            raw_rows.append(r)
    # Infer column types: numeric if every non-empty value parses as a number.
    ncols = len(header)
    rows = [[None if v.strip() == "" else v for v in r] for r in raw_rows]
    for c in range(ncols):
        vals = [r[c] for r in rows if r[c] is not None]
        if not vals:
            continue
        parsed = [_parse_number(v.strip()) for v in vals]
        if all(p is not None for p in parsed):
            for r in rows:
                if r[c] is not None:
                    r[c] = _parse_number(r[c].strip())
    return header, rows


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

class Source:
    def __init__(self, name, alias, header, rows):
        self.name = name
        self.alias = alias
        self.header = header
        self.rows = rows


def resolve_column(ref, sources):
    parts = ref.parts
    col = parts[-1]
    if len(parts) == 1:
        matches = []
        for si, s in enumerate(sources):
            for ci, h in enumerate(s.header):
                if h == col:
                    matches.append((si, ci))
        if not matches:
            # case-insensitive fallback
            for si, s in enumerate(sources):
                for ci, h in enumerate(s.header):
                    if h.lower() == col.lower():
                        matches.append((si, ci))
        if not matches:
            raise QueryError(f"Unknown column: {col}")
        if len(matches) > 1:
            raise QueryError(f"Ambiguous column: {col}")
        return matches[0]
    qual = ".".join(parts[:-1])
    for si, s in enumerate(sources):
        names = [s.alias] if s.alias else [s.name]
        if qual in names or qual.replace(".", "_") in names:
            for ci, h in enumerate(s.header):
                if h == col:
                    return (si, ci)
            for ci, h in enumerate(s.header):
                if h.lower() == col.lower():
                    return (si, ci)
            raise QueryError(f"Unknown column: {'.'.join(parts)}")
    raise QueryError(f"Unknown table or alias: {qual}")


def walk(expr):
    yield expr
    if isinstance(expr, BinOp):
        yield from walk(expr.left)
        yield from walk(expr.right)
    elif isinstance(expr, Not):
        yield from walk(expr.operand)
    elif isinstance(expr, IsNull):
        yield from walk(expr.operand)
    elif isinstance(expr, InList):
        yield from walk(expr.operand)
        for it in expr.items:
            yield from walk(it)
    elif isinstance(expr, Aggregate) and expr.arg is not None:
        yield from walk(expr.arg)


def has_aggregate(expr):
    return any(isinstance(e, Aggregate) for e in walk(expr))


def resolve_all(expr, sources):
    for e in walk(expr):
        if isinstance(e, ColumnRef):
            e.resolved = resolve_column(e, sources)


def _coerce_pair(a, b):
    a_num = isinstance(a, (int, float)) and not isinstance(a, bool)
    b_num = isinstance(b, (int, float)) and not isinstance(b, bool)
    if a_num and not b_num and isinstance(b, str):
        nb = _parse_number(b.strip())
        if nb is not None:
            return a, nb
        return str(a), b
    if b_num and not a_num and isinstance(a, str):
        na = _parse_number(a.strip())
        if na is not None:
            return na, b
        return a, str(b)
    return a, b


_like_cache = {}


def like_match(value, pattern):
    rx = _like_cache.get(pattern)
    if rx is None:
        out = []
        for ch in pattern:
            if ch == "%":
                out.append(".*")
            elif ch == "_":
                out.append(".")
            else:
                out.append(re.escape(ch))
        rx = re.compile("".join(out), re.DOTALL)
        _like_cache[pattern] = rx
    return rx.fullmatch(value) is not None


def compare(op, a, b):
    if a is None or b is None:
        return None
    if op == "LIKE":
        return like_match(str(a), str(b))
    a, b = _coerce_pair(a, b)
    try:
        if op == "=":
            return a == b
        if op == "!=":
            return a != b
        if op == "<":
            return a < b
        if op == "<=":
            return a <= b
        if op == ">":
            return a > b
        if op == ">=":
            return a >= b
    except TypeError:
        return None
    raise QueryError(f"Unknown operator {op}")


def compute_aggregate(agg, rows):
    if agg.arg is None:
        return len(rows)
    si, ci = agg.arg.resolved
    vals = []
    for r in rows:
        src = r[si]
        if src is None:
            continue
        v = src[ci]
        if v is not None:
            vals.append(v)
    if agg.func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if agg.func == "SUM":
        if not all(isinstance(v, (int, float)) for v in vals):
            raise QueryError(f"SUM requires a numeric column: {agg.arg.name}")
        total = sum(vals)
        if isinstance(total, float):
            total = round(total, 10)
        return total
    try:
        if agg.func == "MIN":
            return min(vals)
        return max(vals)
    except TypeError:
        vals = [str(v) for v in vals]
        return min(vals) if agg.func == "MIN" else max(vals)


def evaluate(expr, row, group=None):
    """Evaluate expr. `row` is a tuple of per-source rows. `group` is the list
    of rows in the current group (when evaluating aggregates)."""
    if isinstance(expr, Literal):
        return expr.value
    if isinstance(expr, ColumnRef):
        si, ci = expr.resolved
        src = row[si] if row is not None else None
        return None if src is None else src[ci]
    if isinstance(expr, Aggregate):
        if group is None:
            raise QueryError("Aggregate not allowed here")
        return compute_aggregate(expr, group)
    if isinstance(expr, Not):
        v = evaluate(expr.operand, row, group)
        return None if v is None else (not truthy(v))
    if isinstance(expr, IsNull):
        v = evaluate(expr.operand, row, group)
        return (v is not None) if expr.negated else (v is None)
    if isinstance(expr, InList):
        v = evaluate(expr.operand, row, group)
        if v is None:
            return None
        saw_null = False
        found = False
        for it in expr.items:
            c = compare("=", v, evaluate(it, row, group))
            if c is None:
                saw_null = True
            elif c:
                found = True
                break
        if found:
            return not expr.negated
        if saw_null:
            return None
        return expr.negated
    if isinstance(expr, BinOp):
        if expr.op == "AND":
            l = evaluate(expr.left, row, group)
            if l is not None and not truthy(l):
                return False
            r = evaluate(expr.right, row, group)
            if r is not None and not truthy(r):
                return False
            if l is None or r is None:
                return None
            return True
        if expr.op == "OR":
            l = evaluate(expr.left, row, group)
            if l is not None and truthy(l):
                return True
            r = evaluate(expr.right, row, group)
            if r is not None and truthy(r):
                return True
            if l is None or r is None:
                return None
            return False
        return compare(expr.op, evaluate(expr.left, row, group),
                       evaluate(expr.right, row, group))
    raise QueryError("Unsupported expression")


def truthy(v):
    if isinstance(v, bool):
        return v
    if v is None:
        return False
    if isinstance(v, (int, float)):
        return v != 0
    return bool(v)


def sort_key_value(v):
    if v is None:
        return (0, 0)
    if isinstance(v, bool):
        return (1, int(v))
    if isinstance(v, (int, float)):
        return (1, v)
    return (2, str(v))


class Reverse:
    __slots__ = ("v",)

    def __init__(self, v):
        self.v = v

    def __lt__(self, other):
        return other.v < self.v

    def __eq__(self, other):
        return self.v == other.v


def execute(q, tables):
    def load(ref):
        name, alias = ref
        path = tables.get(name)
        if path is None:
            path = tables.get(name.replace(".", "_"))
        if path is None:
            raise QueryError(f"Unknown table: {name}")
        header, rows = load_table(path)
        return Source(name, alias, header, rows)

    sources = [load(q.from_table)]
    if q.join:
        sources.append(load(q.join[1]))
        if len(sources) == 2:
            n0 = sources[0].alias or sources[0].name
            n1 = sources[1].alias or sources[1].name
            if n0 == n1:
                raise QueryError(f"Duplicate table name/alias: {n0}")

    # Expand SELECT * and resolve names
    select = []
    for expr, alias, text in q.select:
        if expr is None:
            for si, s in enumerate(sources):
                for ci, h in enumerate(s.header):
                    ref = ColumnRef([h])
                    ref.resolved = (si, ci)
                    select.append((ref, None, h))
        else:
            resolve_all(expr, sources)
            select.append((expr, alias, text))

    if q.where is not None:
        if has_aggregate(q.where):
            raise QueryError("Aggregates are not allowed in WHERE")
        resolve_all(q.where, sources)
    for g in q.group_by:
        g.resolved = resolve_column(g, sources)

    out_names = []
    for expr, alias, text in select:
        if alias:
            out_names.append(alias)
        elif isinstance(expr, ColumnRef):
            out_names.append(expr.name)
        else:
            out_names.append(text)

    # ORDER BY: may reference output aliases/column positions
    order_specs = []  # (kind, payload, desc) kind: 'out' index or 'expr'
    for expr, desc in q.order_by:
        if isinstance(expr, Literal) and isinstance(expr.value, int) and not isinstance(expr.value, bool):
            idx = expr.value - 1
            if not 0 <= idx < len(select):
                raise QueryError("ORDER BY position out of range")
            order_specs.append(("out", idx, desc))
            continue
        if isinstance(expr, ColumnRef) and len(expr.parts) == 1:
            aliases = [i for i, (_, a, _) in enumerate(select) if a is not None and a == expr.name]
            if not aliases:
                aliases = [i for i, (_, a, _) in enumerate(select)
                           if a is not None and a.lower() == expr.name.lower()]
            if aliases:
                order_specs.append(("out", aliases[0], desc))
                continue
        resolve_all(expr, sources)
        order_specs.append(("expr", expr, desc))

    if q.having is not None:
        resolve_all(q.having, sources)

    grouped = bool(q.group_by) or any(has_aggregate(e) for e, _, _ in select) \
        or q.having is not None \
        or any(k == "expr" and has_aggregate(p) for k, p, _ in order_specs)

    if not grouped:
        for k, p, _ in order_specs:
            if k == "expr" and has_aggregate(p):
                raise QueryError("Aggregate in ORDER BY requires grouping")

    # Validate grouping
    if grouped:
        group_cols = {g.resolved for g in q.group_by}

        def check(expr, where):
            def rec(e):
                if isinstance(e, Aggregate):
                    return
                if isinstance(e, ColumnRef):
                    if e.resolved not in group_cols:
                        raise QueryError(
                            f"Column '{'.'.join(e.parts)}' must appear in GROUP BY "
                            f"or be used in an aggregate ({where})")
                elif isinstance(e, BinOp):
                    rec(e.left)
                    rec(e.right)
                elif isinstance(e, (Not, IsNull)):
                    rec(e.operand)
                elif isinstance(e, InList):
                    rec(e.operand)
                    for it in e.items:
                        rec(it)
            rec(expr)

        for expr, _, _ in select:
            check(expr, "SELECT")
        if q.having is not None:
            check(q.having, "HAVING")
        for k, p, _ in order_specs:
            if k == "expr":
                check(p, "ORDER BY")

    # Build joined rows
    left_rows = sources[0].rows
    if q.join:
        kind, _, on = q.join
        if has_aggregate(on):
            raise QueryError("Aggregates are not allowed in ON")
        resolve_all(on, sources)
        right_rows = sources[1].rows
        joined = []
        right_matched = [False] * len(right_rows)
        # Hash join for simple equality across both sides
        hash_cols = None
        if isinstance(on, BinOp) and on.op == "=" and isinstance(on.left, ColumnRef) \
                and isinstance(on.right, ColumnRef):
            a, b = on.left.resolved, on.right.resolved
            if a[0] == 0 and b[0] == 1:
                hash_cols = (a[1], b[1])
            elif a[0] == 1 and b[0] == 0:
                hash_cols = (b[1], a[1])
        if hash_cols is not None:
            lc, rc = hash_cols
            index = {}
            for ri, rr in enumerate(right_rows):
                k = rr[rc]
                if k is None:
                    continue
                index.setdefault(_hash_key(k), []).append(ri)
            for lr in left_rows:
                k = lr[lc]
                matches = [] if k is None else index.get(_hash_key(k), [])
                matches = [ri for ri in matches if compare("=", k, right_rows[ri][rc])]
                if matches:
                    for ri in matches:
                        right_matched[ri] = True
                        joined.append((lr, right_rows[ri]))
                elif kind in ("LEFT", "FULL"):
                    joined.append((lr, None))
        else:
            for lr in left_rows:
                found = False
                for ri, rr in enumerate(right_rows):
                    if truthy(evaluate(on, (lr, rr))):
                        found = True
                        right_matched[ri] = True
                        joined.append((lr, rr))
                if not found and kind in ("LEFT", "FULL"):
                    joined.append((lr, None))
        if kind in ("RIGHT", "FULL"):
            for ri, rr in enumerate(right_rows):
                if not right_matched[ri]:
                    joined.append((None, rr))
        rows = joined
    else:
        rows = [(r,) for r in left_rows]

    if q.where is not None:
        rows = [r for r in rows if truthy(evaluate(q.where, r))]

    # Produce output rows: list of (values, context_row, group)
    results = []
    if grouped:
        groups = {}
        order = []
        for r in rows:
            key = tuple(_hash_key(evaluate(g, r)) for g in q.group_by)
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(r)
        if not q.group_by and not groups:
            groups[()] = []
            order.append(())
        for key in order:
            grows = groups[key]
            rep = grows[0] if grows else None
            if q.having is not None:
                hv = evaluate(q.having, rep, grows)
                if hv is None or not truthy(hv):
                    continue
            vals = [evaluate(e, rep, grows) for e, _, _ in select]
            results.append((vals, rep, grows))
    else:
        for r in rows:
            vals = [evaluate(e, r) for e, _, _ in select]
            results.append((vals, r, None))

    if q.distinct:
        seen = set()
        uniq = []
        for item in results:
            k = tuple(_hash_key(v) for v in item[0])
            if k in seen:
                continue
            seen.add(k)
            uniq.append(item)
        results = uniq

    if order_specs:
        def key(item):
            vals, rep, grows = item
            parts = []
            for kind, payload, desc in order_specs:
                if kind == "out":
                    v = vals[payload]
                else:
                    v = evaluate(payload, rep, grows)
                kv = sort_key_value(v)
                parts.append(Reverse(kv) if desc else kv)
            return parts
        results.sort(key=key)

    out = [vals for vals, _, _ in results]
    if q.offset:
        out = out[q.offset:]
    if q.limit is not None:
        out = out[: q.limit]
    return out_names, out


def _hash_key(v):
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def format_value(v, null="NULL"):
    if v is None:
        return null
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        r = round(v, 10)
        s = repr(r)
        if "e" in s or "E" in s:
            s = f"{r:.10f}".rstrip("0").rstrip(".")
        return s
    return str(v)


def to_markdown(names, rows):
    cells = [[format_value(v) for v in r] for r in rows]
    header = [str(n) for n in names]
    widths = [max(3, len(h)) for h in header]
    for r in cells:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))

    def esc(s):
        return s.replace("|", "\\|")

    lines = ["| " + " | ".join(esc(h).ljust(widths[i]) for i, h in enumerate(header)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in cells:
        lines.append("| " + " | ".join(esc(c).ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, names, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(names)
        for r in rows:
            w.writerow([format_value(v, null="") for v in r])


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def read_sql(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8") as f:
            return f.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over CSV files.")
    ap.add_argument("--data", required=True, help="Directory containing CSV files")
    ap.add_argument("--sql", required=True, help="SQL query or path to a SQL file")
    ap.add_argument("--out", help="Optional output CSV path")
    args = ap.parse_args(argv)
    try:
        sql = read_sql(args.sql).strip()
        if not sql:
            raise QueryError("Empty query")
        query = Parser(sql).parse()
        tables = discover_tables(args.data)
        names, rows = execute(query, tables)
    except QueryError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (OSError, csv.Error, UnicodeDecodeError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    print(to_markdown(names, rows))
    if args.out:
        try:
            write_csv(args.out, names, rows)
        except OSError as e:
            print(f"Error writing output: {e}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
