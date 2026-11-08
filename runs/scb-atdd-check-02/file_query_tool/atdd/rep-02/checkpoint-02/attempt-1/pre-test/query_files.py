#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of CSV files.

Usage:
    python query_files.py --data <dir> --sql <query or file> [--out <file>]
"""
import argparse
import csv
import os
import re
import sys
from decimal import Decimal, InvalidOperation
from functools import cmp_to_key


class QueryError(Exception):
    pass


# =========================================================================== tokenizer
KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC", "LIMIT",
    "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX"}

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<num>\d+(?:\.\d+)?(?![A-Za-z_]))
  | (?P<str>'(?:[^']|'')*')
  | (?P<qid>"(?:[^"]|"")*"|`[^`]*`)
  | (?P<id>[A-Za-z_0-9][A-Za-z_0-9]*)
  | (?P<op><=|>=|!=|<>|=|<|>|\(|\)|,|\.|\*|;|-)
    """,
    re.VERBOSE,
)


class Tok:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind, self.value, self.pos = kind, value, pos


def tokenize(sql):
    toks = []
    pos = 0
    while pos < len(sql):
        m = TOKEN_RE.match(sql, pos)
        if not m:
            raise QueryError(f"unexpected character {sql[pos]!r} at position {pos}")
        kind = m.lastgroup
        text = m.group(kind)
        if kind == "ws":
            pass
        elif kind == "num":
            toks.append(Tok("num", text, pos))
        elif kind == "str":
            toks.append(Tok("str", text[1:-1].replace("''", "'"), pos))
        elif kind == "qid":
            if text[0] == '"':
                toks.append(Tok("id", text[1:-1].replace('""', '"'), pos))
            else:
                toks.append(Tok("id", text[1:-1], pos))
        elif kind == "id":
            up = text.upper()
            if up in KEYWORDS:
                toks.append(Tok("kw", up, pos))
            else:
                toks.append(Tok("id", text, pos))
        else:
            toks.append(Tok("op", "!=" if text == "<>" else text, pos))
        pos = m.end()
    toks.append(Tok("eof", None, pos))
    return toks


# =========================================================================== AST
class ColRef:
    def __init__(self, parts):
        self.parts = parts  # qualifier parts + column name
        self.resolved = None  # (binding_index, column_index)

    @property
    def name(self):
        return self.parts[-1]

    @property
    def qualifier(self):
        return ".".join(self.parts[:-1]) if len(self.parts) > 1 else None

    def text(self):
        return ".".join(self.parts)


class Literal:
    def __init__(self, value):
        self.value = value

    def text(self):
        if isinstance(self.value, str):
            return "'" + self.value.replace("'", "''") + "'"
        return "NULL" if self.value is None else str(self.value)


class Agg:
    def __init__(self, func, arg):
        self.func = func  # COUNT/SUM/MIN/MAX
        self.arg = arg  # ColRef, or None for COUNT(*)

    def text(self):
        return f"{self.func}({'*' if self.arg is None else self.arg.text()})"


class Compare:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Like:
    def __init__(self, left, pattern, negate):
        self.left, self.pattern, self.negate = left, pattern, negate


class IsNull:
    def __init__(self, operand, negate):
        self.operand, self.negate = operand, negate


class BoolOp:
    def __init__(self, op, items):
        self.op, self.items = op, items  # AND / OR


class Not:
    def __init__(self, item):
        self.item = item


class Star:
    def __init__(self, qualifier=None):
        self.qualifier = qualifier


class SelectItem:
    def __init__(self, expr, alias):
        self.expr, self.alias = expr, alias


class TableRef:
    def __init__(self, name, alias):
        self.name, self.alias = name, alias


class Join:
    def __init__(self, kind, table, cond):
        self.kind, self.table, self.cond = kind, table, cond


class OrderItem:
    def __init__(self, expr, desc):
        self.expr, self.desc = expr, desc


class Query:
    def __init__(self):
        self.distinct = False
        self.items = []
        self.table = None
        self.joins = []
        self.where = None
        self.group_by = []
        self.having = None
        self.order_by = []
        self.limit = None
        self.offset = None


def children(e):
    """Sub-expressions of a boolean/operand expression node."""
    if isinstance(e, Compare):
        return [e.left, e.right]
    if isinstance(e, Like):
        return [e.left, e.pattern]
    if isinstance(e, IsNull):
        return [e.operand]
    if isinstance(e, BoolOp):
        return list(e.items)
    if isinstance(e, Not):
        return [e.item]
    return []


# =========================================================================== parser
class Parser:
    def __init__(self, sql):
        self.toks = tokenize(sql)
        self.i = 0

    @property
    def cur(self):
        return self.toks[self.i]

    def peek(self, k=1):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def advance(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def is_kw(self, *names):
        return self.cur.kind == "kw" and self.cur.value in names

    def is_op(self, *ops):
        return self.cur.kind == "op" and self.cur.value in ops

    def accept_kw(self, *names):
        if self.is_kw(*names):
            return self.advance()
        return None

    def expect_kw(self, name):
        if not self.is_kw(name):
            self.error(f"expected {name}")
        return self.advance()

    def expect_op(self, op):
        if not self.is_op(op):
            self.error(f"expected '{op}'")
        return self.advance()

    def error(self, msg):
        t = self.cur
        found = "end of query" if t.kind == "eof" else repr(t.value)
        raise QueryError(f"syntax error: {msg}, found {found}")

    def ident(self):
        if self.cur.kind == "id":
            return self.advance().value
        self.error("expected identifier")

    # -- grammar
    def parse(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        q.items = self.select_list()
        self.expect_kw("FROM")
        q.table = self.table_ref()
        while self.is_kw("INNER", "LEFT", "RIGHT", "FULL", "JOIN"):
            kind = "INNER"
            if not self.is_kw("JOIN"):
                kind = self.advance().value
                if kind != "INNER":
                    self.accept_kw("OUTER")
            self.expect_kw("JOIN")
            table = self.table_ref()
            self.expect_kw("ON")
            cond = self.bool_expr()
            q.joins.append(Join(kind, table, cond))
        if self.accept_kw("WHERE"):
            q.where = self.bool_expr()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.column_ref())
            while self.is_op(","):
                self.advance()
                q.group_by.append(self.column_ref())
        if self.accept_kw("HAVING"):
            q.having = self.bool_expr()
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            q.order_by.append(self.order_item())
            while self.is_op(","):
                self.advance()
                q.order_by.append(self.order_item())
        if self.accept_kw("LIMIT"):
            q.limit = self.nonneg_int()
        if self.accept_kw("OFFSET"):
            q.offset = self.nonneg_int()
        while self.is_op(";"):
            self.advance()
        if self.cur.kind != "eof":
            self.error("unexpected token")
        return q

    def nonneg_int(self):
        if self.cur.kind != "num" or not self.cur.value.isdigit():
            self.error("expected non-negative integer")
        return int(self.advance().value)

    def select_list(self):
        items = [self.select_item()]
        while self.is_op(","):
            self.advance()
            items.append(self.select_item())
        return items

    def select_item(self):
        if self.is_op("*"):
            self.advance()
            return SelectItem(Star(), None)
        # qualifier.*
        if self.cur.kind == "id":
            j = self.i
            parts = []
            while self.toks[j].kind in ("id", "num") and self.toks[j + 1].kind == "op" \
                    and self.toks[j + 1].value == ".":
                parts.append(self.toks[j].value)
                j += 2
                if self.toks[j].kind == "op" and self.toks[j].value == "*":
                    self.i = j + 1
                    return SelectItem(Star(".".join(parts)), None)
        expr = self.operand()
        alias = None
        if self.accept_kw("AS"):
            if self.cur.kind in ("id", "str"):
                alias = self.advance().value
            else:
                self.error("expected alias")
        elif self.cur.kind == "id":
            alias = self.advance().value
        return SelectItem(expr, alias)

    def table_ref(self):
        parts = [self.name_part()]
        while self.is_op("."):
            self.advance()
            parts.append(self.name_part())
        name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.cur.kind == "id":
            alias = self.advance().value
        return TableRef(name, alias)

    def name_part(self):
        if self.cur.kind in ("id", "num"):
            return self.advance().value
        self.error("expected table name")

    def column_ref(self):
        parts = [self.ident()]
        while self.is_op(".") and self.peek().kind in ("id", "num"):
            self.advance()
            parts.append(self.advance().value)
        return ColRef(parts)

    def order_item(self):
        if self.cur.kind == "num" and self.cur.value.isdigit():
            expr = Literal(int(self.advance().value))
            expr.position = True
        else:
            expr = self.operand()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return OrderItem(expr, desc)

    def operand(self):
        t = self.cur
        if t.kind == "str":
            self.advance()
            return Literal(t.value)
        if t.kind == "num":
            self.advance()
            return Literal(parse_number_literal(t.value))
        if t.kind == "op" and t.value == "-" and self.peek().kind == "num":
            self.advance()
            return Literal(-parse_number_literal(self.advance().value))
        if t.kind == "kw" and t.value == "NULL":
            self.advance()
            return Literal(None)
        if t.kind == "id":
            if t.value.upper() in AGGREGATES and self.peek().kind == "op" \
                    and self.peek().value == "(":
                func = self.advance().value.upper()
                self.expect_op("(")
                if self.is_op("*"):
                    if func != "COUNT":
                        self.error(f"{func}(*) is not allowed")
                    self.advance()
                    arg = None
                else:
                    arg = self.column_ref()
                self.expect_op(")")
                return Agg(func, arg)
            return self.column_ref()
        self.error("expected operand")

    def bool_expr(self):
        items = [self.and_expr()]
        while self.accept_kw("OR"):
            items.append(self.and_expr())
        return items[0] if len(items) == 1 else BoolOp("OR", items)

    def and_expr(self):
        items = [self.not_expr()]
        while self.accept_kw("AND"):
            items.append(self.not_expr())
        return items[0] if len(items) == 1 else BoolOp("AND", items)

    def not_expr(self):
        if self.accept_kw("NOT"):
            return Not(self.not_expr())
        return self.predicate()

    def predicate(self):
        if self.is_op("("):
            self.advance()
            e = self.bool_expr()
            self.expect_op(")")
            return e
        left = self.operand()
        if self.is_op("=", "!=", "<", "<=", ">", ">="):
            op = self.advance().value
            return Compare(op, left, self.operand())
        if self.is_kw("NOT") and self.peek().kind == "kw" and self.peek().value == "LIKE":
            self.advance()
            self.advance()
            return Like(left, self.operand(), True)
        if self.accept_kw("LIKE"):
            return Like(left, self.operand(), False)
        if self.accept_kw("IS"):
            negate = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, negate)
        self.error("expected comparison operator")


def parse_number_literal(text):
    return int(text) if text.isdigit() else Decimal(text)


# =========================================================================== values
NUM_RE = re.compile(r"^\s*[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?\s*$")


def to_num(v):
    """Numeric (Decimal) view of a value, or None if it is not numeric."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, Decimal):
        return v
    if isinstance(v, int):
        return Decimal(v)
    if isinstance(v, str) and NUM_RE.match(v):
        try:
            return Decimal(v.strip())
        except InvalidOperation:
            return None
    return None


def _cmp(a, b):
    return (a > b) - (a < b)


def compare_values(a, b):
    """Three-way compare of two non-null values (numeric if both numeric)."""
    na, nb = to_num(a), to_num(b)
    if na is not None and nb is not None:
        return _cmp(na, nb)
    return _cmp(str(a), str(b))


def sort_compare(a, b):
    """Total order for sorting: numbers < strings, NULLs last."""
    if a is None or b is None:
        return (a is None) - (b is None)
    na, nb = to_num(a), to_num(b)
    if na is not None and nb is not None:
        return _cmp(na, nb)
    if na is not None:
        return -1
    if nb is not None:
        return 1
    return _cmp(str(a), str(b))


def value_key(v):
    """Hashable key under which equal values (e.g. '30' and '30.0') coincide."""
    if v is None:
        return None
    n = to_num(v)
    if n is not None:
        return ("n", n.normalize())
    return ("s", str(v))


def format_value(v):
    if v is None:
        return None
    if isinstance(v, Decimal):
        return format(v, "f")
    return str(v)


_LIKE_CACHE = {}


def like_match(value, pattern):
    rx = _LIKE_CACHE.get(pattern)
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
        _LIKE_CACHE[pattern] = rx
    return rx.fullmatch(value) is not None


# =========================================================================== tables
def discover_tables(data_dir):
    """Map table name -> csv path. Sub-directories are joined with '.', and
    any '.' inside a file (or directory) name is replaced with '_'."""
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        rel = os.path.relpath(root, data_dir)
        prefix = [] if rel == "." else [p.replace(".", "_") for p in rel.split(os.sep)]
        for fn in sorted(files):
            if not fn.lower().endswith(".csv"):
                continue
            stem = fn[: -len(".csv")]
            if not stem:
                continue
            name = ".".join(prefix + [stem.replace(".", "_")])
            tables.setdefault(name, os.path.join(root, fn))
    return tables


def load_table(path, name):
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        header = None
        for rec in reader:
            if rec and any(c.strip() for c in rec):
                header = [h.strip() for h in rec]
                break
        if header is None:
            raise QueryError(f"table '{name}' ({path}) has no header")
        n = len(header)
        rows = []
        for rec in reader:
            if not rec:
                continue
            vals = [(v if v != "" else None) for v in rec[:n]]
            if len(vals) < n:
                vals += [None] * (n - len(vals))
            rows.append(vals)
    return header, rows


# =========================================================================== engine
class Binding:
    def __init__(self, table_name, alias, columns, rows):
        self.table_name = table_name
        self.alias = alias
        self.columns = columns
        self.col_index = {}
        self.col_index_ci = {}
        for i, c in enumerate(columns):
            self.col_index.setdefault(c, i)
            self.col_index_ci.setdefault(c.lower(), i)
        self.rows = rows

    def matches(self, qualifier):
        name = self.alias if self.alias else self.table_name
        return qualifier.lower() == name.lower()

    def find(self, col):
        if col in self.col_index:
            return self.col_index[col]
        return self.col_index_ci.get(col.lower())


def eval_operand(e, row, group_ctx):
    if isinstance(e, Literal):
        return e.value
    if isinstance(e, ColRef):
        bi, ci = e.resolved
        r = row[bi]
        return None if r is None else r[ci]
    if isinstance(e, Agg):
        if group_ctx is None:
            raise QueryError(f"aggregate {e.text()} not allowed here")
        return group_ctx[id(e)]
    raise QueryError("invalid operand")


_CMP_OPS = {
    "=": lambda c: c == 0, "!=": lambda c: c != 0, "<": lambda c: c < 0,
    "<=": lambda c: c <= 0, ">": lambda c: c > 0, ">=": lambda c: c >= 0,
}


def eval_bool(e, row, group_ctx=None):
    """Three-valued logic: returns True, False or None (unknown)."""
    if isinstance(e, BoolOp):
        stop = e.op == "OR"  # value that short-circuits
        result = not stop
        for it in e.items:
            v = eval_bool(it, row, group_ctx)
            if v is stop:
                return stop
            if v is None:
                result = None
        return result
    if isinstance(e, Not):
        v = eval_bool(e.item, row, group_ctx)
        return None if v is None else not v
    if isinstance(e, Compare):
        a = eval_operand(e.left, row, group_ctx)
        b = eval_operand(e.right, row, group_ctx)
        if a is None or b is None:
            return None
        return _CMP_OPS[e.op](compare_values(a, b))
    if isinstance(e, Like):
        a = eval_operand(e.left, row, group_ctx)
        p = eval_operand(e.pattern, row, group_ctx)
        if a is None or p is None:
            return None
        m = like_match(format_value(a), format_value(p))
        return (not m) if e.negate else m
    if isinstance(e, IsNull):
        v = eval_operand(e.operand, row, group_ctx)
        return (v is not None) if e.negate else (v is None)
    raise QueryError("invalid boolean expression")


def walk(e):
    yield e
    for c in children(e):
        yield from walk(c)


def compute_agg(a, rows):
    if a.func == "COUNT" and a.arg is None:
        return len(rows)
    vals = [v for v in (eval_operand(a.arg, r, None) for r in rows) if v is not None]
    if a.func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if a.func == "SUM":
        total = Decimal(0)
        for v in vals:
            n = to_num(v)
            if n is None:
                raise QueryError(f"SUM over non-numeric value {v!r} in {a.arg.text()}")
            total += n
        return total
    best = vals[0]
    for v in vals[1:]:
        c = sort_compare(v, best)
        if (a.func == "MIN" and c < 0) or (a.func == "MAX" and c > 0):
            best = v
    return best


class Engine:
    def __init__(self, data_dir):
        if not os.path.isdir(data_dir):
            raise QueryError(f"data directory not found: {data_dir}")
        self.tables = discover_tables(data_dir)

    def open_table(self, ref):
        path = self.tables.get(ref.name)
        if path is None:
            lowered = {k.lower(): k for k in self.tables}
            key = lowered.get(ref.name.lower())
            if key is None:
                raise QueryError(f"unknown table: {ref.name}")
            path = self.tables[key]
        header, rows = load_table(path, ref.name)
        return Binding(ref.name, ref.alias, header, rows)

    # -- name resolution
    @staticmethod
    def resolve(col, bindings):
        q = col.qualifier
        matches = []
        for bi, b in enumerate(bindings):
            if q is not None and not b.matches(q):
                continue
            idx = b.find(col.name)
            if idx is not None:
                matches.append((bi, idx))
        if not matches:
            if q is not None and not any(b.matches(q) for b in bindings):
                raise QueryError(f"unknown table or alias: {q}")
            raise QueryError(f"unknown column: {col.text()}")
        if len(matches) > 1:
            raise QueryError(f"ambiguous column: {col.text()}")
        col.resolved = matches[0]
        return matches[0]

    def resolve_expr(self, e, bindings, allow_agg, clause):
        for node in walk(e):
            if isinstance(node, ColRef):
                self.resolve(node, bindings)
            elif isinstance(node, Agg):
                if not allow_agg:
                    raise QueryError(f"aggregate {node.text()} is not allowed in {clause}")
                if node.arg is not None:
                    self.resolve(node.arg, bindings)

    def resolve_or_alias(self, e, bindings, alias_map):
        """Resolve an expression that may also refer to select-list aliases."""
        if isinstance(e, ColRef) and e.qualifier is None:
            try:
                self.resolve(e, bindings)
                return e
            except QueryError:
                if e.name.lower() in alias_map:
                    return alias_map[e.name.lower()]
                raise
        if isinstance(e, Compare):
            return Compare(e.op, self.resolve_or_alias(e.left, bindings, alias_map),
                           self.resolve_or_alias(e.right, bindings, alias_map))
        if isinstance(e, Like):
            return Like(self.resolve_or_alias(e.left, bindings, alias_map),
                        self.resolve_or_alias(e.pattern, bindings, alias_map), e.negate)
        if isinstance(e, IsNull):
            return IsNull(self.resolve_or_alias(e.operand, bindings, alias_map), e.negate)
        if isinstance(e, BoolOp):
            return BoolOp(e.op, [self.resolve_or_alias(i, bindings, alias_map)
                                 for i in e.items])
        if isinstance(e, Not):
            return Not(self.resolve_or_alias(e.item, bindings, alias_map))
        self.resolve_expr(e, bindings, True, "HAVING/ORDER BY")
        return e

    # -- joins
    @staticmethod
    def join(rows, ri, right, join):
        cond = join.cond
        rrows = right.rows
        out = []
        matched_right = set()
        keys = None
        if isinstance(cond, Compare) and cond.op == "=" and \
                isinstance(cond.left, ColRef) and isinstance(cond.right, ColRef):
            a, b = cond.left.resolved, cond.right.resolved
            if a[0] == ri and b[0] < ri:
                keys = (b, a)
            elif b[0] == ri and a[0] < ri:
                keys = (a, b)
        if keys is not None:
            (lb, lc), (_, rc) = keys
            index = {}
            for j, rr in enumerate(rrows):
                k = value_key(rr[rc])
                if k is not None:
                    index.setdefault(k, []).append(j)
            for lr in rows:
                side = lr[lb]
                k = value_key(None if side is None else side[lc])
                hits = index.get(k, ()) if k is not None else ()
                for j in hits:
                    out.append(lr + [rrows[j]])
                    matched_right.add(j)
                if not hits and join.kind in ("LEFT", "FULL"):
                    out.append(lr + [None])
        else:
            for lr in rows:
                hit = False
                for j, rr in enumerate(rrows):
                    combined = lr + [rr]
                    if eval_bool(cond, combined) is True:
                        out.append(combined)
                        matched_right.add(j)
                        hit = True
                if not hit and join.kind in ("LEFT", "FULL"):
                    out.append(lr + [None])
        if join.kind in ("RIGHT", "FULL"):
            for j, rr in enumerate(rrows):
                if j not in matched_right:
                    out.append([None] * ri + [rr])
        return out

    # -- execution
    def execute(self, q):
        bindings = [self.open_table(q.table)]
        for j in q.joins:
            bindings.append(self.open_table(j.table))
        names = [(b.alias or b.table_name).lower() for b in bindings]
        if len(set(names)) != len(names):
            raise QueryError("duplicate table name or alias; use distinct aliases")

        rows = [[r] for r in bindings[0].rows]
        for k, j in enumerate(q.joins, start=1):
            self.resolve_expr(j.cond, bindings[: k + 1], False, "JOIN ... ON")
            rows = self.join(rows, k, bindings[k], j)

        if q.where is not None:
            self.resolve_expr(q.where, bindings, False, "WHERE")
            rows = [r for r in rows if eval_bool(q.where, r) is True]

        # select list
        out_names, out_exprs = [], []
        for item in q.items:
            if isinstance(item.expr, Star):
                qual = item.expr.qualifier
                found = False
                for bi, b in enumerate(bindings):
                    if qual is not None and not b.matches(qual):
                        continue
                    found = True
                    for ci, c in enumerate(b.columns):
                        cr = ColRef([c])
                        cr.resolved = (bi, ci)
                        out_names.append(c)
                        out_exprs.append(cr)
                if not found:
                    raise QueryError(f"unknown table or alias: {qual}")
            else:
                self.resolve_expr(item.expr, bindings, True, "SELECT")
                out_exprs.append(item.expr)
                if item.alias is not None:
                    out_names.append(item.alias)
                elif isinstance(item.expr, ColRef):
                    out_names.append(item.expr.name)
                else:
                    out_names.append(item.expr.text())

        alias_map = {}
        for n, e in zip(out_names, out_exprs):
            alias_map.setdefault(n.lower(), e)

        order_exprs = []
        for oi in q.order_by:
            e = oi.expr
            if getattr(e, "position", False):
                if not 1 <= e.value <= len(out_exprs):
                    raise QueryError(f"ORDER BY position {e.value} is out of range")
                order_exprs.append(out_exprs[e.value - 1])
            else:
                order_exprs.append(self.resolve_or_alias(e, bindings, alias_map))

        having = None
        if q.having is not None:
            having = self.resolve_or_alias(q.having, bindings, alias_map)

        aggs = []
        for root in out_exprs + order_exprs + ([having] if having is not None else []):
            for node in walk(root):
                if isinstance(node, Agg) and all(a is not node for a in aggs):
                    aggs.append(node)

        grouped = bool(q.group_by) or bool(aggs) or having is not None
        results = []  # (output values, sort values)
        if grouped:
            for g in q.group_by:
                self.resolve(g, bindings)
            group_cols = {g.resolved for g in q.group_by}
            for root in out_exprs + order_exprs + ([having] if having is not None else []):
                for node in walk(root):
                    if isinstance(node, ColRef) and node.resolved not in group_cols:
                        raise QueryError(
                            f"column '{node.text()}' must appear in GROUP BY "
                            f"or be used in an aggregate function"
                        )
            groups = {}
            for r in rows:
                key = tuple(value_key(eval_operand(g, r, None)) for g in q.group_by)
                groups.setdefault(key, []).append(r)
            if not q.group_by and not groups:
                groups[()] = []
            for grows in groups.values():
                ctx = {id(a): compute_agg(a, grows) for a in aggs}
                rep = grows[0] if grows else [None] * len(bindings)
                if having is not None and eval_bool(having, rep, ctx) is not True:
                    continue
                results.append(([eval_operand(e, rep, ctx) for e in out_exprs],
                                [eval_operand(e, rep, ctx) for e in order_exprs]))
        else:
            for r in rows:
                results.append(([eval_operand(e, r, None) for e in out_exprs],
                                [eval_operand(e, r, None) for e in order_exprs]))

        if q.distinct:
            seen = set()
            uniq = []
            for vals, sk in results:
                k = tuple(value_key(v) for v in vals)
                if k not in seen:
                    seen.add(k)
                    uniq.append((vals, sk))
            results = uniq

        if q.order_by:
            descs = [oi.desc for oi in q.order_by]

            def cmp(a, b):
                for x, y, d in zip(a[1], b[1], descs):
                    c = sort_compare(x, y)
                    if c:
                        return -c if d else c
                return 0

            results.sort(key=cmp_to_key(cmp))

        start = q.offset or 0
        end = None if q.limit is None else start + q.limit
        return out_names, [[format_value(v) for v in vals] for vals, _ in results[start:end]]


# =========================================================================== output
def to_markdown(header, rows):
    disp = [["NULL" if v is None else v for v in r] for r in rows]
    widths = [max(3, len(h)) for h in header]
    for r in disp:
        for i, v in enumerate(r):
            widths[i] = max(widths[i], len(v))
    lines = ["| " + " | ".join(h.ljust(w) for h, w in zip(header, widths)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in disp:
        lines.append("| " + " | ".join(v.ljust(w) for v, w in zip(r, widths)) + " |")
    return "\n".join(lines)


def write_csv(path, header, rows):
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow(["" if v is None else v for v in r])


def read_sql_arg(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8") as f:
            return f.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over CSV files.")
    ap.add_argument("--data", required=True, help="directory containing CSV files")
    ap.add_argument("--sql", required=True, help="SQL query or path to a .sql file")
    ap.add_argument("--out", help="optional path for a CSV copy of the result")
    args = ap.parse_args(argv)
    try:
        sql = read_sql_arg(args.sql)
        q = Parser(sql.strip()).parse()
        header, rows = Engine(args.data).execute(q)
        if args.out:
            write_csv(args.out, header, rows)
        print(to_markdown(header, rows))
    except (QueryError, OSError, csv.Error) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
