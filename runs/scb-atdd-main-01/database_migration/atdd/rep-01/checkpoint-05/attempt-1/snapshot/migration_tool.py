#!/usr/bin/env python3
"""Database migration tool for SQLite: applies JSON-described schema migrations."""

import argparse
import json
import os
import re
import sqlite3
import sys

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
VALID_TYPES = {"INTEGER", "TEXT", "REAL", "BLOB", "TIMESTAMP"}
OPERATION_TYPES = {"create_table", "add_column", "drop_column",
                   "transform_data", "migrate_column_data", "backfill_data",
                   "add_foreign_key", "drop_foreign_key", "create_index", "drop_index",
                   "add_check_constraint", "drop_check_constraint"}
FK_ACTIONS = {"CASCADE", "RESTRICT", "SET NULL", "NO ACTION", "SET DEFAULT"}
COLUMN_BOOL_FIELDS = ("primary_key", "auto_increment", "not_null", "unique")

MIGRATIONS_DDL = """CREATE TABLE IF NOT EXISTS _migrations (
  version INTEGER PRIMARY KEY,
  description TEXT NOT NULL,
  applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  operations TEXT NOT NULL
)"""

# Explicit rollback_operations are kept in a side table (created on demand) so
# that _migrations keeps exactly the documented columns.
ROLLBACKS_DDL = """CREATE TABLE IF NOT EXISTS _migration_rollbacks (
  version INTEGER PRIMARY KEY,
  rollback_operations TEXT NOT NULL
)"""

# Operations whose effect on data cannot be undone automatically.
NON_REVERSIBLE = ("transform_data", "backfill_data")


class MigrationError(Exception):
    """Error with a fully formatted message (without the 'Error: ' prefix)."""


class SchemaError(MigrationError):
    def __init__(self, msg):
        super().__init__(f"invalid migration schema: {msg}")


class OperationError(MigrationError):
    def __init__(self, msg):
        super().__init__(f"invalid operation: {msg}")


def quote_ident(name):
    return '"' + name.replace('"', '""') + '"'


def emit(event):
    print(json.dumps(event), flush=True)


# ---------------------------------------------------------------- validation

def _require(obj, field, where):
    if field not in obj:
        raise SchemaError(f"missing required field '{field}'" + (f" in {where}" if where else ""))
    return obj[field]


def validate_identifier(name, kind):
    if not isinstance(name, str) or not IDENT_RE.match(name):
        raise SchemaError(f"invalid {kind} name: {name!r}")


def validate_column(col, where):
    if not isinstance(col, dict):
        raise SchemaError(f"column definition must be an object in {where}")
    name = _require(col, "name", where)
    validate_identifier(name, "column")
    ctype = _require(col, "type", f"column '{name}'")
    if not isinstance(ctype, str) or ctype.upper() not in VALID_TYPES:
        raise SchemaError(f"invalid type for column '{name}': {ctype!r}")
    for f in COLUMN_BOOL_FIELDS:
        if f in col and not isinstance(col[f], bool):
            raise SchemaError(f"field '{f}' of column '{name}' must be a boolean")
    if "default" in col and col["default"] is not None and not isinstance(col["default"], str):
        raise SchemaError(f"field 'default' of column '{name}' must be a string or null")
    if col.get("auto_increment"):
        if ctype.upper() != "INTEGER":
            raise SchemaError(f"auto_increment is only allowed on INTEGER columns (column '{name}')")
        if not col.get("primary_key"):
            raise SchemaError(f"auto_increment requires primary_key (column '{name}')")


def validate_operation(op, idx, label="operation", allow_empty_columns=False):
    where = f"{label} {idx}"
    if not isinstance(op, dict):
        raise SchemaError(f"{where} must be an object")
    otype = _require(op, "type", where)
    if otype not in OPERATION_TYPES:
        raise SchemaError(f"unknown operation type {otype!r} in {where}")
    if otype != "drop_index":
        table = _require(op, "table", where)
        validate_identifier(table, "table")
    if otype in ("add_foreign_key", "drop_foreign_key", "create_index", "drop_index",
                 "add_check_constraint", "drop_check_constraint"):
        validate_identifier(_require(op, "name", where), "constraint/index")
    if otype == "add_foreign_key":
        cols = _identifier_list(op, "columns", where)
        refs = _require(op, "references", where)
        if not isinstance(refs, dict):
            raise SchemaError(f"'references' must be an object in {where}")
        validate_identifier(_require(refs, "table", f"'references' of {where}"), "table")
        ref_cols = _identifier_list(refs, "columns", f"'references' of {where}")
        if len(cols) != len(ref_cols):
            raise SchemaError(
                f"foreign key column count mismatch in {where}: {len(cols)} column(s) "
                f"reference {len(ref_cols)} column(s)")
        for f in ("on_delete", "on_update"):
            if f in op and op[f] is not None:
                if not isinstance(op[f], str) or op[f].strip().upper() not in FK_ACTIONS:
                    raise SchemaError(
                        f"invalid '{f}' action {op[f]!r} in {where}; valid values: "
                        + ", ".join(sorted(FK_ACTIONS)))
    elif otype == "create_index":
        _identifier_list(op, "columns", where)
        if "unique" in op and not isinstance(op["unique"], bool):
            raise SchemaError(f"field 'unique' must be a boolean in {where}")
    elif otype == "add_check_constraint":
        _require_sql(op, "expression", where)
    elif otype == "create_table":
        cols = _require(op, "columns", where)
        if not isinstance(cols, list) or (not cols and not allow_empty_columns):
            raise SchemaError(f"'columns' must be a non-empty list in {where}")
        seen = set()
        pk_count = 0
        for c in cols:
            validate_column(c, where)
            if c["name"] in seen:
                raise SchemaError(f"duplicate column '{c['name']}' in {where}")
            seen.add(c["name"])
            if c.get("primary_key"):
                pk_count += 1
        if pk_count > 1:
            raise SchemaError(f"at most one column can be primary_key in {where}")
    elif otype == "add_column":
        col = _require(op, "column", where)
        validate_column(col, where)
    elif otype == "drop_column":
        col = _require(op, "column", where)
        validate_identifier(col, "column")
    elif otype == "transform_data":
        trs = _require(op, "transformations", where)
        if not isinstance(trs, list) or not trs:
            raise SchemaError(f"'transformations' must be a non-empty list in {where}")
        for j, tr in enumerate(trs):
            twhere = f"transformation {j} of {where}"
            if not isinstance(tr, dict):
                raise SchemaError(f"{twhere} must be an object")
            validate_identifier(_require(tr, "column", twhere), "column")
            _require_sql(tr, "expression", twhere)
    elif otype == "migrate_column_data":
        validate_identifier(_require(op, "from_column", where), "column")
        validate_identifier(_require(op, "to_column", where), "column")
        dv = op.get("default_value")
        if dv is not None and (isinstance(dv, bool) or not isinstance(dv, (str, int, float))):
            raise SchemaError(f"'default_value' must be a string, number or null in {where}")
    elif otype == "backfill_data":
        validate_identifier(_require(op, "column", where), "column")
        value = _require(op, "value", where)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (str, int, float))):
            raise SchemaError(f"'value' must be a SQL expression string, number or null in {where}")
        if op.get("where") is not None:
            _require_sql(op, "where", where)


def _identifier_list(obj, field, where):
    v = _require(obj, field, where)
    if not isinstance(v, list) or not v:
        raise SchemaError(f"'{field}' must be a non-empty list of column names in {where}")
    for name in v:
        validate_identifier(name, "column")
    if len(set(v)) != len(v):
        raise SchemaError(f"duplicate column in '{field}' in {where}")
    return v


def _require_sql(obj, field, where):
    v = _require(obj, field, where)
    if not isinstance(v, str) or not v.strip():
        raise SchemaError(f"'{field}' must be a non-empty SQL expression string in {where}")
    return v


def validate_migration(data, allow_empty_columns=False):
    if not isinstance(data, dict):
        raise SchemaError("migration must be a JSON object")
    for field in ("version", "description", "operations"):
        _require(data, field, None)
    version = data["version"]
    if not isinstance(version, int) or isinstance(version, bool) or version <= 0:
        raise SchemaError(f"'version' must be a positive integer, got {version!r}")
    if not isinstance(data["description"], str):
        raise SchemaError("'description' must be a string")
    ops = data["operations"]
    if not isinstance(ops, list):
        raise SchemaError("'operations' must be a list")
    for i, op in enumerate(ops):
        validate_operation(op, i, allow_empty_columns=allow_empty_columns)
    validate_depends_on(data)
    if "rollback_operations" in data:
        rops = data["rollback_operations"]
        if not isinstance(rops, list):
            raise SchemaError("'rollback_operations' must be a list")
        for i, op in enumerate(rops):
            validate_operation(op, i, label="rollback operation")


def validate_depends_on(data):
    deps = data.get("depends_on")
    if deps is None:
        return
    if not isinstance(deps, list):
        raise SchemaError("'depends_on' must be a list of version numbers")
    for d in deps:
        if not isinstance(d, int) or isinstance(d, bool) or d <= 0:
            raise SchemaError(f"'depends_on' entries must be positive integers, got {d!r}")


def get_deps(data):
    """Dependencies of a migration, de-duplicated, in declaration order."""
    out = []
    for d in data.get("depends_on") or []:
        if d not in out:
            out.append(d)
    return out


# ---------------------------------------------------------------- SQL building

def column_sql(col, allow_inline_unique=True):
    parts = [quote_ident(col["name"]), col["type"].upper()]
    if col.get("primary_key"):
        parts.append("PRIMARY KEY")
        if col.get("auto_increment"):
            parts.append("AUTOINCREMENT")
    if col.get("not_null"):
        parts.append("NOT NULL")
    if col.get("unique") and allow_inline_unique:
        parts.append("UNIQUE")
    if col.get("default") is not None:
        parts.append(f"DEFAULT ({col['default']})")
    return " ".join(parts)


def create_table_sql(table, columns):
    body = ", ".join(column_sql(c) for c in columns)
    return f"CREATE TABLE {quote_ident(table)} ({body})"


def table_exists(con, table):
    return con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def table_columns(con, table):
    return con.execute(f"PRAGMA table_info({quote_ident(table)})").fetchall()


def introspect_columns(con, table):
    """Rebuild column definitions (our JSON format) from an existing table."""
    info = table_columns(con, table)
    sql = con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()[0] or ""
    autoinc = "AUTOINCREMENT" in sql.upper()
    pk_cols = [r for r in info if r[5] > 0]
    # Columns with single-column UNIQUE constraints (inline or via auto index).
    unique_cols = set()
    for idx in con.execute(f"PRAGMA index_list({quote_ident(table)})").fetchall():
        # idx: seq, name, unique, origin, partial
        if idx[2] and idx[3] == "u" and not idx[4]:
            cols = con.execute(f"PRAGMA index_info({quote_ident(idx[1])})").fetchall()
            if len(cols) == 1 and cols[0][2] is not None:
                unique_cols.add(cols[0][2])
    columns = []
    for cid, name, ctype, notnull, dflt, pk in info:
        col = {"name": name, "type": ctype or ""}
        if pk and len(pk_cols) == 1:
            col["primary_key"] = True
            if autoinc and (ctype or "").upper() == "INTEGER":
                col["auto_increment"] = True
        if notnull:
            col["not_null"] = True
        if name in unique_cols:
            col["unique"] = True
        if dflt is not None:
            col["default"] = dflt
        columns.append(col)
    return columns


# ---------------------------------------------------------------- operations

def op_create_table(con, op):
    table = op["table"]
    if table_exists(con, table):
        raise OperationError(f"table '{table}' already exists")
    con.execute(create_table_sql(table, op["columns"]))


def op_add_column(con, op):
    table = op["table"]
    col = op["column"]
    if not table_exists(con, table):
        raise OperationError(f"table '{table}' does not exist")
    existing = {r[1] for r in table_columns(con, table)}
    if col["name"] in existing:
        raise OperationError(f"column '{col['name']}' already exists in table '{table}'")
    if col.get("primary_key"):
        raise OperationError(f"cannot add PRIMARY KEY column '{col['name']}' to existing table '{table}'")
    con.execute(
        f"ALTER TABLE {quote_ident(table)} ADD COLUMN {column_sql(col, allow_inline_unique=False)}"
    )
    if col.get("unique"):
        idx = f"uq_{table}_{col['name']}"
        con.execute(
            f"CREATE UNIQUE INDEX {quote_ident(idx)} ON {quote_ident(table)} ({quote_ident(col['name'])})"
        )


# ---------------------------------------------------------------- table recreation

_CONSTRAINT_KEYWORDS = ("CONSTRAINT", "PRIMARY", "UNIQUE", "CHECK", "FOREIGN")


def _split_top_level(body):
    """Split a CREATE TABLE body on top-level commas (respecting quotes/parens)."""
    items, depth, cur, i, n = [], 0, [], 0, len(body)
    closers = {"'": "'", '"': '"', "`": "`", "[": "]"}
    while i < n:
        ch = body[i]
        if ch in closers:
            close = closers[ch]
            j = i + 1
            while j < n:
                if body[j] == close:
                    if close != "]" and j + 1 < n and body[j + 1] == close:
                        j += 2
                        continue
                    break
                j += 1
            cur.append(body[i:j + 1])
            i = j + 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            items.append("".join(cur).strip())
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    if "".join(cur).strip():
        items.append("".join(cur).strip())
    return items


def _leading_identifier(text):
    """Return (identifier, rest) for the first identifier in text."""
    text = text.lstrip()
    if not text:
        return "", ""
    q = text[0]
    closers = {'"': '"', "`": "`", "[": "]"}
    if q in closers:
        close = closers[q]
        j, out = 1, []
        while j < len(text):
            if text[j] == close:
                if close != "]" and j + 1 < len(text) and text[j + 1] == close:
                    out.append(close)
                    j += 2
                    continue
                break
            out.append(text[j])
            j += 1
        return "".join(out), text[j + 1:]
    m = re.match(r"[^\s(,]+", text)
    return m.group(0), text[m.end():]


def parse_table(con, table):
    """Return (columns, constraints) parsed from the table's CREATE statement.

    columns: list of (name, definition_sql)
    constraints: list of dicts with keys name (or None), kind, sql
    """
    row = con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    sql = row[0] if row else ""
    start = sql.index("(")
    end = sql.rindex(")")
    columns, constraints = [], []
    for item in _split_top_level(sql[start + 1:end]):
        first = item.split(None, 1)[0].upper() if item.split() else ""
        first = first.split("(")[0]
        if first in _CONSTRAINT_KEYWORDS:
            name, rest = None, item
            if first == "CONSTRAINT":
                name, rest = _leading_identifier(item[len("CONSTRAINT"):])
            kind = rest.lstrip().split(None, 1)[0].split("(")[0].upper() if rest.strip() else ""
            constraints.append({"name": name, "kind": kind, "sql": item})
        else:
            name, _ = _leading_identifier(item)
            columns.append((name, item))
    return columns, constraints


def recreate_table(con, table, columns, constraints, dropped_columns=(), copy_columns=None):
    """Rebuild a table with new column/constraint definitions, keeping data and indexes."""
    indexes = []
    for name, sql in con.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
        (table,),
    ).fetchall():
        idx_cols = [r[2] for r in con.execute(f"PRAGMA index_info({quote_ident(name)})").fetchall()]
        if any(c in dropped_columns for c in idx_cols):
            continue
        indexes.append(sql)
    tmp = f"_tmp_{table}"
    n = 0
    while table_exists(con, tmp):
        n += 1
        tmp = f"_tmp_{table}_{n}"
    body = ", ".join([c[1] for c in columns] + [c["sql"] for c in constraints])
    con.execute(f"CREATE TABLE {quote_ident(tmp)} ({body})")
    names = [c[0] for c in columns] if copy_columns is None else list(copy_columns)
    col_list = ", ".join(quote_ident(c) for c in names)
    try:
        con.execute(
            f"INSERT INTO {quote_ident(tmp)} ({col_list}) SELECT {col_list} FROM {quote_ident(table)}"
        )
    except sqlite3.IntegrityError as e:
        msg = str(e)
        if msg.upper().startswith("CHECK"):
            raise MigrationError(f"check constraint violation while rebuilding table '{table}': {msg}")
        raise MigrationError(f"constraint violation while rebuilding table '{table}': {msg}")
    con.execute(f"DROP TABLE {quote_ident(table)}")
    con.execute(f"ALTER TABLE {quote_ident(tmp)} RENAME TO {quote_ident(table)}")
    for sql in indexes:
        con.execute(sql)


def _fk_columns(text):
    """Local column names of a FOREIGN KEY constraint SQL."""
    m = re.search(r"FOREIGN\s+KEY\s*\(([^)]*)\)", text, re.IGNORECASE)
    if not m:
        return []
    return [_leading_identifier(p)[0] for p in m.group(1).split(",")]


def op_drop_column(con, op):
    table = op["table"]
    name = op["column"]
    if not table_exists(con, table):
        raise OperationError(f"table '{table}' does not exist")
    info = {r[1]: r for r in table_columns(con, table)}
    if name not in info:
        raise OperationError(f"column '{name}' does not exist in table '{table}'")
    if len(info) == 1:
        raise OperationError(f"cannot drop column '{name}': it is the only column in table '{table}'")
    if info[name][5] > 0:
        raise OperationError(f"cannot drop PRIMARY KEY column '{name}' from table '{table}'")
    columns, constraints = parse_table(con, table)
    for c in constraints:
        if c["kind"] == "FOREIGN" and name in _fk_columns(c["sql"]):
            raise OperationError(
                f"cannot drop column '{name}': it is used by foreign key '{c['name']}' "
                f"in table '{table}' (drop the foreign key first)")
    keep = [c for c in columns if c[0] != name]
    try:
        recreate_table(con, table, keep, constraints, dropped_columns=(name,))
    except sqlite3.OperationalError as e:
        raise OperationError(f"cannot drop column '{name}' from table '{table}': {e}")


# ---------------------------------------------------------------- constraints / indexes

def _type_group(t):
    t = (t or "").upper()
    if not t:
        return None
    if "INT" in t:
        return "INTEGER"
    if any(k in t for k in ("CHAR", "CLOB", "TEXT", "TIME", "DATE")):
        return "TEXT"
    if "BLOB" in t:
        return "BLOB"
    if any(k in t for k in ("REAL", "FLOA", "DOUB")):
        return "REAL"
    return "NUMERIC"


def _named_constraint(constraints, name):
    for c in constraints:
        if c["name"] is not None and c["name"].lower() == name.lower():
            return c
    return None


def _fk_graph(con):
    graph = {}
    for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        graph[t] = {r[2] for r in con.execute(f"PRAGMA foreign_key_list({quote_ident(t)})").fetchall()}
    return graph


def _reaches(graph, start, target):
    seen, stack = set(), [start]
    while stack:
        node = stack.pop()
        if node == target:
            return True
        if node in seen:
            continue
        seen.add(node)
        stack.extend(graph.get(node, ()))
    return False


def _parent_key_is_unique(con, table, cols):
    info = table_columns(con, table)
    pk = [r[1] for r in sorted((r for r in info if r[5] > 0), key=lambda r: r[5])]
    if pk and set(pk) == set(cols):
        return True
    for idx in con.execute(f"PRAGMA index_list({quote_ident(table)})").fetchall():
        if idx[2] and not idx[4]:
            idx_cols = [r[2] for r in con.execute(f"PRAGMA index_info({quote_ident(idx[1])})").fetchall()]
            if set(idx_cols) == set(cols) and len(idx_cols) == len(cols):
                return True
    return False


def op_add_foreign_key(con, op):
    table, name = op["table"], op["name"]
    ref_table = op["references"]["table"]
    cols, ref_cols = op["columns"], op["references"]["columns"]
    if not table_exists(con, table):
        raise MigrationError(f"cannot add foreign key: table '{table}' does not exist")
    if not table_exists(con, ref_table):
        raise MigrationError(f"cannot add foreign key: referenced table '{ref_table}' does not exist")
    local = {r[1]: r for r in table_columns(con, table)}
    remote = {r[1]: r for r in table_columns(con, ref_table)}
    for c in cols:
        if c not in local:
            raise MigrationError(f"cannot add foreign key: column '{table}.{c}' does not exist")
    for c in ref_cols:
        if c not in remote:
            raise MigrationError(f"cannot add foreign key: referenced column '{ref_table}.{c}' does not exist")
    for c, rc in zip(cols, ref_cols):
        g1, g2 = _type_group(local[c][2]), _type_group(remote[rc][2])
        if g1 is not None and g2 is not None and g1 != g2:
            raise MigrationError(
                f"cannot add foreign key: incompatible types between '{table}.{c}' "
                f"({local[c][2]}) and '{ref_table}.{rc}' ({remote[rc][2]})")
    if not _parent_key_is_unique(con, ref_table, ref_cols):
        raise MigrationError(
            f"cannot add foreign key: referenced column(s) '{ref_table}."
            + ", ".join(ref_cols) + "' must be a PRIMARY KEY or have a UNIQUE index")
    columns, constraints = parse_table(con, table)
    if _named_constraint(constraints, name):
        raise MigrationError(f"constraint '{name}' already exists on table '{table}'")
    if ref_table != table and _reaches(_fk_graph(con), ref_table, table):
        raise MigrationError(
            f"circular foreign key dependency: '{ref_table}' already depends on '{table}'")
    on_delete = (op.get("on_delete") or "NO ACTION").strip().upper()
    on_update = (op.get("on_update") or "NO ACTION").strip().upper()
    fk_sql = (f"CONSTRAINT {quote_ident(name)} FOREIGN KEY ("
              + ", ".join(quote_ident(c) for c in cols) + f") REFERENCES {quote_ident(ref_table)} ("
              + ", ".join(quote_ident(c) for c in ref_cols) + f") ON DELETE {on_delete} ON UPDATE {on_update}")
    constraints.append({"name": name, "kind": "FOREIGN", "sql": fk_sql})
    recreate_table(con, table, columns, constraints)
    violation = con.execute(f"PRAGMA foreign_key_check({quote_ident(table)})").fetchone()
    if violation:
        raise MigrationError(
            f"foreign key violation: referenced row in '{violation[2]}' table does not exist "
            f"(row {violation[1]} of '{table}' violates '{name}')")


def op_drop_foreign_key(con, op):
    table, name = op["table"], op["name"]
    if not table_exists(con, table):
        raise MigrationError(f"cannot drop foreign key: table '{table}' does not exist")
    columns, constraints = parse_table(con, table)
    c = _named_constraint(constraints, name)
    if c is None or c["kind"] != "FOREIGN":
        raise MigrationError(f"foreign key '{name}' does not exist on table '{table}'")
    constraints.remove(c)
    recreate_table(con, table, columns, constraints)


def op_add_check_constraint(con, op):
    table, name, expr = op["table"], op["name"], op["expression"]
    if not table_exists(con, table):
        raise MigrationError(f"cannot add check constraint: table '{table}' does not exist")
    columns, constraints = parse_table(con, table)
    if _named_constraint(constraints, name):
        raise MigrationError(f"constraint '{name}' already exists on table '{table}'")
    try:
        bad = con.execute(f"SELECT COUNT(*) FROM {quote_ident(table)} WHERE NOT ({expr})").fetchone()[0]
    except sqlite3.Error as e:
        raise MigrationError(f"invalid check constraint expression for '{name}': {e}")
    if bad:
        raise MigrationError(
            f"check constraint violation: {bad} existing row(s) in table '{table}' "
            f"violate '{name}' ({expr})")
    constraints.append({"name": name, "kind": "CHECK",
                        "sql": f"CONSTRAINT {quote_ident(name)} CHECK ({expr})"})
    try:
        recreate_table(con, table, columns, constraints)
    except sqlite3.OperationalError as e:
        raise MigrationError(f"invalid check constraint expression for '{name}': {e}")


def op_drop_check_constraint(con, op):
    table, name = op["table"], op["name"]
    if not table_exists(con, table):
        raise MigrationError(f"cannot drop check constraint: table '{table}' does not exist")
    columns, constraints = parse_table(con, table)
    c = _named_constraint(constraints, name)
    if c is None or c["kind"] != "CHECK":
        raise MigrationError(f"check constraint '{name}' does not exist on table '{table}'")
    constraints.remove(c)
    recreate_table(con, table, columns, constraints)


def op_create_index(con, op):
    table, name, cols = op["table"], op["name"], op["columns"]
    if not table_exists(con, table):
        raise MigrationError(f"cannot create index '{name}': table '{table}' does not exist")
    if con.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND lower(name)=lower(?)",
                   (name,)).fetchone():
        raise MigrationError(f"index '{name}' already exists")
    if con.execute("SELECT 1 FROM sqlite_master WHERE lower(name)=lower(?)", (name,)).fetchone():
        raise MigrationError(f"cannot create index '{name}': name is already used by another object")
    existing = {r[1] for r in table_columns(con, table)}
    for c in cols:
        if c not in existing:
            raise MigrationError(f"cannot create index '{name}': column '{table}.{c}' does not exist")
    unique = "UNIQUE " if op.get("unique") else ""
    try:
        con.execute(f"CREATE {unique}INDEX {quote_ident(name)} ON {quote_ident(table)} ("
                    + ", ".join(quote_ident(c) for c in cols) + ")")
    except sqlite3.IntegrityError as e:
        raise MigrationError(
            f"cannot create unique index '{name}': existing data in table '{table}' "
            f"contains duplicate values ({e})")


def op_drop_index(con, op):
    name = op["name"]
    row = con.execute("SELECT name, tbl_name, sql FROM sqlite_master WHERE type='index' "
                      "AND lower(name)=lower(?)", (name,)).fetchone()
    if row is None:
        raise MigrationError(f"index '{name}' does not exist")
    if row[2] is None:
        raise MigrationError(f"cannot drop index '{name}': it is an internal index backing a "
                             f"table constraint")
    op["_table"] = row[1]
    con.execute(f"DROP INDEX {quote_ident(row[0])}")


def _require_table(con, table):
    if not table_exists(con, table):
        raise OperationError(f"table '{table}' does not exist")


def _require_column(con, table, column):
    if column not in {r[1] for r in table_columns(con, table)}:
        raise OperationError(f"column '{column}' does not exist in table '{table}'")


def _run_update(con, sql, params, context):
    try:
        con.execute(sql, params)
    except sqlite3.IntegrityError as e:
        raise OperationError(f"data migration failed for {context}: {e}")
    except sqlite3.Error as e:
        raise OperationError(f"invalid SQL expression in {context}: {e}")


def op_transform_data(con, op):
    table = op["table"]
    _require_table(con, table)
    for tr in op["transformations"]:
        col = tr["column"]
        existing = {r[1] for r in table_columns(con, table)}
        if col not in existing:
            con.execute(f"ALTER TABLE {quote_ident(table)} ADD COLUMN {quote_ident(col)}")
        _run_update(
            con,
            f"UPDATE {quote_ident(table)} SET {quote_ident(col)} = ({tr['expression']})",
            (),
            f"transformation of column '{col}' in table '{table}'",
        )


def op_migrate_column_data(con, op):
    table = op["table"]
    src, dst = op["from_column"], op["to_column"]
    _require_table(con, table)
    _require_column(con, table, src)
    _require_column(con, table, dst)
    dv = op.get("default_value")
    if dv is None:
        sql, params = f"UPDATE {quote_ident(table)} SET {quote_ident(dst)} = {quote_ident(src)}", ()
    else:
        sql = (f"UPDATE {quote_ident(table)} SET {quote_ident(dst)} = "
               f"COALESCE({quote_ident(src)}, ?)")
        params = (dv,)
    _run_update(con, sql, params, f"migration of '{src}' to '{dst}' in table '{table}'")


def op_backfill_data(con, op):
    table = op["table"]
    col = op["column"]
    _require_table(con, table)
    _require_column(con, table, col)
    value = op["value"]
    params = ()
    if isinstance(value, str):
        value_sql = f"({value})"
    else:
        value_sql, params = "?", (value,)
    sql = f"UPDATE {quote_ident(table)} SET {quote_ident(col)} = {value_sql}"
    if op.get("where") is not None:
        sql += f" WHERE ({op['where']})"
    _run_update(con, sql, params, f"backfill of column '{col}' in table '{table}'")


OPERATIONS = {
    "create_table": op_create_table,
    "add_column": op_add_column,
    "drop_column": op_drop_column,
    "transform_data": op_transform_data,
    "migrate_column_data": op_migrate_column_data,
    "backfill_data": op_backfill_data,
    "add_foreign_key": op_add_foreign_key,
    "drop_foreign_key": op_drop_foreign_key,
    "create_index": op_create_index,
    "drop_index": op_drop_index,
    "add_check_constraint": op_add_check_constraint,
    "drop_check_constraint": op_drop_check_constraint,
}


def operation_event(op, version):
    otype = op["type"]
    ev = {"event": "operation_applied", "type": otype}
    if otype in ("create_index", "drop_index"):
        ev["name"] = op["name"]
        ev["table"] = op.get("table", op.get("_table"))
    else:
        ev["table"] = op["table"]
    if otype == "add_column":
        ev["column"] = op["column"]["name"]
    elif otype in ("drop_column", "backfill_data"):
        ev["column"] = op["column"]
    elif otype == "migrate_column_data":
        ev["from_column"] = op["from_column"]
        ev["to_column"] = op["to_column"]
    elif otype in ("add_foreign_key", "drop_foreign_key",
                   "add_check_constraint", "drop_check_constraint"):
        ev["name"] = op["name"]
    ev["version"] = version
    return ev


def fk_violations(con):
    """Set of current foreign key violations, or None if they cannot be computed."""
    try:
        return {(r[0], r[1], r[2]) for r in con.execute("PRAGMA foreign_key_check").fetchall()}
    except sqlite3.Error:
        return None


# ---------------------------------------------------------------- rollback metadata

def _index_rows(con, table):
    """(name, sql, columns, unique) for explicitly created indexes of a table."""
    out = []
    for name, sql in con.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
        (table,),
    ).fetchall():
        cols = [r[2] for r in con.execute(f"PRAGMA index_info({quote_ident(name)})").fetchall()]
        unique = bool(re.match(r"\s*CREATE\s+UNIQUE\b", sql, re.IGNORECASE))
        out.append((name, sql, cols, unique))
    return out


def _parse_fk_sql(text):
    m = re.search(r"REFERENCES\s+(\"(?:[^\"]|\"\")*\"|[^\s(]+)\s*\(([^)]*)\)", text, re.IGNORECASE)
    info = {"columns": _fk_columns(text)}
    if m:
        info["references"] = {"table": _leading_identifier(m.group(1))[0],
                              "columns": [_leading_identifier(p)[0] for p in m.group(2).split(",")]}
    for key, kw in (("on_delete", "DELETE"), ("on_update", "UPDATE")):
        a = re.search(rf"ON\s+{kw}\s+(SET\s+NULL|SET\s+DEFAULT|NO\s+ACTION|CASCADE|RESTRICT)",
                      text, re.IGNORECASE)
        if a:
            info[key] = " ".join(a.group(1).upper().split())
    return info


def capture_metadata(con, op):
    """Before applying a destructive operation, record what is needed to undo it."""
    otype = op["type"]
    if otype == "drop_index":
        row = con.execute("SELECT name, tbl_name, sql FROM sqlite_master WHERE type='index' "
                          "AND lower(name)=lower(?)", (op["name"],)).fetchone()
        if row and row[2]:
            cols = [r[2] for r in con.execute(f"PRAGMA index_info({quote_ident(row[0])})").fetchall()]
            op["original_definition"] = {
                "name": row[0], "table": row[1], "columns": cols,
                "unique": bool(re.match(r"\s*CREATE\s+UNIQUE\b", row[2], re.IGNORECASE)),
                "sql": row[2]}
        return
    table = op.get("table")
    if otype not in ("drop_column", "drop_foreign_key", "drop_check_constraint") \
            or not table_exists(con, table):
        return
    if otype == "drop_column":
        name = op["column"]
        defs = {c["name"]: c for c in introspect_columns(con, table)}
        if name not in defs:
            return
        columns, _ = parse_table(con, table)
        pos = next((i for i, c in enumerate(columns) if c[0] == name), len(columns))
        op["original_definition"] = defs[name]
        op["original_sql"] = columns[pos][1] if pos < len(columns) else None
        op["original_position"] = pos
        op["dropped_indexes"] = [sql for _, sql, cols, _u in _index_rows(con, table) if name in cols]
        return
    _, constraints = parse_table(con, table)
    c = _named_constraint(constraints, op["name"])
    if c is None:
        return
    if otype == "drop_foreign_key" and c["kind"] == "FOREIGN":
        d = {"name": c["name"], "sql": c["sql"]}
        d.update(_parse_fk_sql(c["sql"]))
        op["original_definition"] = d
    elif otype == "drop_check_constraint" and c["kind"] == "CHECK":
        m = re.search(r"CHECK\s*\((.*)\)\s*$", c["sql"], re.IGNORECASE | re.DOTALL)
        op["original_definition"] = {"name": c["name"], "sql": c["sql"],
                                     "expression": m.group(1).strip() if m else None}


# ---------------------------------------------------------------- rollback operations

class RollbackFailed(MigrationError):
    def __init__(self, msg):
        super().__init__(f"rollback failed: {msg}")


FK_ROLLBACK_MSG = "cannot rollback: foreign key constraint violation"


def _rb_table(con, table):
    if not table_exists(con, table):
        raise RollbackFailed(f"table '{table}' does not exist")


def _rb_column(con, table, column, present=True):
    exists = column in {r[1] for r in table_columns(con, table)}
    if present and not exists:
        raise RollbackFailed(f"column '{column}' does not exist in table '{table}'")
    if not present and exists:
        raise RollbackFailed(f"column '{column}' already exists in table '{table}'")


def _missing_metadata(version, otype):
    return MigrationError(f"cannot rollback version {version}: missing original definition "
                          f"for {otype} (provide rollback_operations)")


def rb_create_table(con, op, version):
    table = op["table"]
    _rb_table(con, table)
    for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        if t.lower() == table.lower():
            continue
        for r in con.execute(f"PRAGMA foreign_key_list({quote_ident(t)})").fetchall():
            if r[2].lower() == table.lower():
                raise MigrationError(
                    f"{FK_ROLLBACK_MSG}: table '{t}' references '{table}' "
                    f"(drop the foreign key first)")
    con.execute(f"DROP TABLE {quote_ident(table)}")


def rb_add_column(con, op, version):
    table, name = op["table"], op["column"]["name"]
    _rb_table(con, table)
    _rb_column(con, table, name)
    auto_unique = f"uq_{table}_{name}"
    for idx, _sql, cols, _u in _index_rows(con, table):
        if name in cols and idx != auto_unique:
            raise RollbackFailed(f"cannot drop column '{name}' from table '{table}': "
                                 f"index '{idx}' depends on it")
    op_drop_column(con, {"type": "drop_column", "table": table, "column": name})


def rb_drop_column(con, op, version):
    table, name = op["table"], op["column"]
    _rb_table(con, table)
    _rb_column(con, table, name, present=False)
    if op.get("original_sql"):
        col_sql = op["original_sql"]
    elif op.get("original_definition"):
        col_sql = column_sql(op["original_definition"])
    else:
        col_sql = f"{quote_ident(name)} TEXT"
    columns, constraints = parse_table(con, table)
    existing = [c[0] for c in columns]
    pos = op.get("original_position", len(columns))
    pos = max(0, min(int(pos), len(columns)))
    columns.insert(pos, (name, col_sql))
    recreate_table(con, table, columns, constraints, copy_columns=existing)
    for sql in op.get("dropped_indexes") or []:
        m = re.match(r"\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+(\"(?:[^\"]|\"\")*\"|\S+)", sql, re.IGNORECASE)
        idx_name = _leading_identifier(m.group(1))[0] if m else None
        if idx_name and con.execute("SELECT 1 FROM sqlite_master WHERE lower(name)=lower(?)",
                                    (idx_name,)).fetchone():
            continue
        try:
            con.execute(sql)
        except sqlite3.IntegrityError as e:
            raise RollbackFailed(f"cannot restore index '{idx_name}' on table '{table}': {e}")
        except sqlite3.OperationalError:
            continue  # index refers to a column that no longer exists: skip it


def rb_migrate_column_data(con, op, version):
    table, src, dst = op["table"], op["from_column"], op["to_column"]
    _rb_table(con, table)
    _rb_column(con, table, src)
    _rb_column(con, table, dst)
    _run_update(con, f"UPDATE {quote_ident(table)} SET {quote_ident(src)} = {quote_ident(dst)}",
                (), f"reverse migration of '{dst}' to '{src}' in table '{table}'")


def rb_add_foreign_key(con, op, version):
    _rb_table(con, op["table"])
    op_drop_foreign_key(con, {"type": "drop_foreign_key", "table": op["table"], "name": op["name"]})


def _restore_constraint(con, op, version, kind):
    table, name = op["table"], op["name"]
    orig = op.get("original_definition") or {}
    if not orig.get("sql"):
        raise _missing_metadata(version, op["type"])
    _rb_table(con, table)
    columns, constraints = parse_table(con, table)
    if _named_constraint(constraints, name):
        raise RollbackFailed(f"constraint '{name}' already exists on table '{table}'")
    constraints.append({"name": name, "kind": kind, "sql": orig["sql"]})
    recreate_table(con, table, columns, constraints)


def rb_drop_foreign_key(con, op, version):
    _restore_constraint(con, op, version, "FOREIGN")
    violation = con.execute(f"PRAGMA foreign_key_check({quote_ident(op['table'])})").fetchone()
    if violation:
        raise MigrationError(
            f"{FK_ROLLBACK_MSG}: row {violation[1]} of '{op['table']}' references a missing "
            f"row in '{violation[2]}' (cannot restore '{op['name']}')")


def rb_create_index(con, op, version):
    name = op["name"]
    row = con.execute("SELECT name FROM sqlite_master WHERE type='index' AND lower(name)=lower(?)",
                      (name,)).fetchone()
    if row is None:
        raise RollbackFailed(f"index '{name}' does not exist")
    con.execute(f"DROP INDEX {quote_ident(row[0])}")


def rb_drop_index(con, op, version):
    name = op["name"]
    orig = op.get("original_definition") or {}
    if not orig.get("sql") and not orig.get("columns"):
        raise _missing_metadata(version, "drop_index")
    table = orig.get("table") or op.get("_table")
    _rb_table(con, table)
    if con.execute("SELECT 1 FROM sqlite_master WHERE lower(name)=lower(?)", (name,)).fetchone():
        raise RollbackFailed(f"index '{name}' already exists")
    sql = orig.get("sql") or (
        f"CREATE {'UNIQUE ' if orig.get('unique') else ''}INDEX {quote_ident(name)} ON "
        f"{quote_ident(table)} (" + ", ".join(quote_ident(c) for c in orig["columns"]) + ")")
    try:
        con.execute(sql)
    except sqlite3.IntegrityError as e:
        raise RollbackFailed(f"cannot recreate unique index '{name}': existing data in table "
                             f"'{table}' contains duplicate values ({e})")
    op["_table"] = table


def rb_add_check_constraint(con, op, version):
    _rb_table(con, op["table"])
    op_drop_check_constraint(con, {"type": "drop_check_constraint", "table": op["table"],
                                   "name": op["name"]})


def rb_drop_check_constraint(con, op, version):
    _restore_constraint(con, op, version, "CHECK")


def rb_not_reversible(con, op, version):
    raise MigrationError(f"cannot rollback version {version}: missing rollback_operations "
                         f"for {op['type']}")


ROLLBACKS = {
    "create_table": rb_create_table,
    "add_column": rb_add_column,
    "drop_column": rb_drop_column,
    "transform_data": rb_not_reversible,
    "migrate_column_data": rb_migrate_column_data,
    "backfill_data": rb_not_reversible,
    "add_foreign_key": rb_add_foreign_key,
    "drop_foreign_key": rb_drop_foreign_key,
    "create_index": rb_create_index,
    "drop_index": rb_drop_index,
    "add_check_constraint": rb_add_check_constraint,
    "drop_check_constraint": rb_drop_check_constraint,
}


def rollback_event(op, version, automatic):
    ev = operation_event(op, version)
    ev["event"] = "operation_rolled_back"
    if automatic and op["type"] == "migrate_column_data":
        ev["from_column"], ev["to_column"] = op["to_column"], op["from_column"]
    return ev


def _run_rollback_step(fn):
    """Run one rollback step, normalising failures into rollback error messages."""
    try:
        fn()
    except MigrationError as e:
        msg = str(e)
        if msg.startswith(("rollback failed", "cannot rollback")):
            raise
        for prefix in ("invalid operation: ",):
            if msg.startswith(prefix):
                msg = msg[len(prefix):]
        raise RollbackFailed(msg)
    except sqlite3.Error as e:
        raise RollbackFailed(str(e))


# ---------------------------------------------------------------- driver

def _ensure_migrations_table(con):
    con.execute(MIGRATIONS_DDL)
    cols = {r[1] for r in table_columns(con, "_migrations")}
    if "operations" not in cols:
        # Table created by an earlier version of the tool: '' marks unknown operations.
        con.execute("ALTER TABLE _migrations ADD COLUMN operations TEXT NOT NULL DEFAULT ''")

def load_migration(path):
    if not os.path.isfile(path):
        raise MigrationError(f"migration file not found: {path}")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise MigrationError(f"invalid JSON in migration file {path}: {e}")
    except OSError as e:
        raise MigrationError(f"cannot read migration file {path}: {e}")
    validate_migration(data)
    return data


def migrate(migration_path, db_path):
    data = load_migration(migration_path)
    version = data["version"]
    for d in get_deps(data):
        if d == version:
            raise MigrationError(f"circular dependency detected: cycle [{version}, {version}]")
        if d > version:
            raise MigrationError(f"migration version {version} cannot depend on future version {d}")
    apply_migration(data, db_path)


def apply_migration(data, db_path, batch=False):
    """Apply one validated migration. Returns True if applied, False if already applied."""
    version = data["version"]
    try:
        con = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as e:
        raise MigrationError(f"SQL error: {e}")
    try:
        # Foreign key enforcement is kept off while the migration runs: table
        # recreation (DROP TABLE of a referenced table) would otherwise fire
        # ON DELETE actions and destroy child rows. Integrity is verified instead
        # with PRAGMA foreign_key_check after each add_foreign_key and before
        # COMMIT (any new violation rolls back the whole migration) - the
        # procedure SQLite documents for schema changes.
        con.execute("PRAGMA foreign_keys = OFF")
        _ensure_migrations_table(con)
        if con.execute("SELECT 1 FROM _migrations WHERE version=?", (version,)).fetchone():
            if not batch:
                print(f"Warning: Migration version {version} already applied, skipping",
                      file=sys.stderr)
                emit({"event": "migration_skipped", "version": version,
                      "reason": "already_applied"})
            return False
        applied = {r[0] for r in con.execute("SELECT version FROM _migrations").fetchall()}
        missing = [d for d in get_deps(data) if d not in applied]
        if missing:
            raise MigrationError(
                f"unsatisfied dependency: migration version {version} depends on version "
                f"{missing[0]} which has not been applied")
        if batch:
            emit({"event": "migration_started", "version": version,
                  "description": data["description"]})
        con.execute("BEGIN")
        try:
            events = []
            before = fk_violations(con)
            for op in data["operations"]:
                capture_metadata(con, op)
                OPERATIONS[op["type"]](con, op)
                events.append(operation_event(op, version))
            if before is not None:
                after = fk_violations(con) or set()
                new = sorted(after - before, key=repr)
                if new:
                    t, rowid, parent = new[0]
                    raise MigrationError(
                        f"foreign key violation: referenced row in '{parent}' table does not exist "
                        f"(row {rowid} of table '{t}')")
            con.execute(
                "INSERT INTO _migrations (version, description, operations) VALUES (?, ?, ?)",
                (version, data["description"], json.dumps(data["operations"])),
            )
            if "rollback_operations" in data:
                con.execute(ROLLBACKS_DDL)
                con.execute(
                    "INSERT OR REPLACE INTO _migration_rollbacks (version, rollback_operations) "
                    "VALUES (?, ?)", (version, json.dumps(data["rollback_operations"])))
            elif table_exists(con, "_migration_rollbacks"):
                con.execute("DELETE FROM _migration_rollbacks WHERE version=?", (version,))
            con.execute("COMMIT")
        except BaseException:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        for ev in events:
            emit(ev)
        emit({"event": "migration_complete", "version": version,
              "operations_count": len(data["operations"])})
        return True
    except sqlite3.Error as e:
        raise MigrationError(f"SQL error: {e}")
    finally:
        con.close()


def _select_targets(applied, to_version, count):
    """applied: rows (version, description, operations) sorted by version descending."""
    if to_version is not None:
        if to_version not in {r[0] for r in applied}:
            raise MigrationError(f"version {to_version} not found")
        return [r for r in applied if r[0] > to_version]
    if count is None:
        count = 1
    if count < 1:
        raise MigrationError(f"--count must be a positive integer, got {count}")
    return applied[:count]


def _plan(con, targets):
    """Resolve, for each target migration, the steps to execute (fail early if impossible)."""
    explicit = {}
    if table_exists(con, "_migration_rollbacks"):
        explicit = dict(con.execute(
            "SELECT version, rollback_operations FROM _migration_rollbacks").fetchall())
    plan = []
    for version, description, ops_json in targets:
        if version in explicit:
            plan.append((version, description, json.loads(explicit[version]), False))
            continue
        if not ops_json:
            raise MigrationError(f"cannot rollback version {version}: no operation metadata "
                                 f"stored (migration applied by an older tool version)")
        ops = json.loads(ops_json)
        for op in ops:
            if op["type"] in NON_REVERSIBLE:
                raise MigrationError(f"cannot rollback version {version}: missing "
                                     f"rollback_operations for {op['type']}")
        plan.append((version, description, list(reversed(ops)), True))
    return plan


def rollback(db_path, to_version=None, count=None):
    if not os.path.isfile(db_path):
        raise MigrationError("no migrations to rollback")
    try:
        con = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as e:
        raise MigrationError(f"SQL error: {e}")
    try:
        # Same rationale as in migrate(): enforcement off, integrity verified explicitly.
        con.execute("PRAGMA foreign_keys = OFF")
        if not table_exists(con, "_migrations"):
            raise MigrationError("no migrations to rollback")
        con.execute("BEGIN")
        try:
            _ensure_migrations_table(con)
            applied = con.execute("SELECT version, description, operations FROM _migrations "
                                  "ORDER BY version DESC").fetchall()
            if not applied:
                raise MigrationError("no migrations to rollback")
            targets = _select_targets(applied, to_version, count)
            plan = _plan(con, targets)
            events = []
            before = fk_violations(con)
            for version, description, steps, automatic in plan:
                events.append({"event": "rollback_started", "version": version,
                               "description": description})
                for op in steps:
                    if automatic:
                        fn = ROLLBACKS[op["type"]]
                        _run_rollback_step(lambda: fn(con, op, version))
                    else:
                        _run_rollback_step(lambda: OPERATIONS[op["type"]](con, op))
                    events.append(rollback_event(op, version, automatic))
                con.execute("DELETE FROM _migrations WHERE version=?", (version,))
                if table_exists(con, "_migration_rollbacks"):
                    con.execute("DELETE FROM _migration_rollbacks WHERE version=?", (version,))
                events.append({"event": "rollback_complete", "version": version})
            if before is not None:
                new = sorted((fk_violations(con) or set()) - before, key=repr)
                if new:
                    t, rowid, parent = new[0]
                    raise MigrationError(f"{FK_ROLLBACK_MSG}: row {rowid} of table '{t}' "
                                         f"references a missing row in '{parent}'")
            final = con.execute("SELECT MAX(version) FROM _migrations").fetchone()[0]
            con.execute("COMMIT")
        except BaseException:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        for ev in events:
            emit(ev)
        emit({"event": "rollback_finished", "versions_rolled_back": [p[0] for p in plan],
              "final_version": final if final is not None else 0})
    except sqlite3.Error as e:
        raise MigrationError(f"SQL error: {e}")
    finally:
        con.close()


# ---------------------------------------------------------------- dependency graph

def _node_order(graph, start=None):
    nodes = sorted(graph)
    if start is not None and start in graph:
        nodes.remove(start)
        nodes.insert(0, start)
    return nodes


def find_missing_dependency(graph, known=(), start=None):
    """First (version, dependency) whose dependency does not exist, or None."""
    for v in _node_order(graph, start):
        for d in graph[v]:
            if d not in graph and d not in known:
                return v, d
    return None


def find_cycle(graph, start=None):
    """DFS with white/gray/black marking. Returns the cycle as a closed path, or None."""
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {v: WHITE for v in graph}
    for root in _node_order(graph, start):
        if color[root] != WHITE:
            continue
        path = [root]
        color[root] = GRAY
        stack = [iter(graph[root])]
        while stack:
            nxt = next(stack[-1], None)
            if nxt is None:
                stack.pop()
                color[path.pop()] = BLACK
                continue
            if nxt not in color:
                continue  # dependency outside the graph (e.g. already applied)
            if color[nxt] == GRAY:
                return path[path.index(nxt):] + [nxt]
            if color[nxt] == WHITE:
                color[nxt] = GRAY
                path.append(nxt)
                stack.append(iter(graph[nxt]))
    return None


def find_future_dependency(graph, start=None):
    for v in _node_order(graph, start):
        for d in graph[v]:
            if d >= v:
                return v, d
    return None


def topological_sort(graph):
    """Kahn's algorithm; ties broken by lowest version for a deterministic order."""
    import heapq
    indeg = {v: 0 for v in graph}
    dependents = {v: [] for v in graph}
    for v, deps in graph.items():
        for d in deps:
            if d in graph:
                indeg[v] += 1
                dependents[d].append(v)
    ready = [v for v, n in indeg.items() if n == 0]
    heapq.heapify(ready)
    order = []
    while ready:
        v = heapq.heappop(ready)
        order.append(v)
        for w in dependents[v]:
            indeg[w] -= 1
            if indeg[w] == 0:
                heapq.heappush(ready, w)
    if len(order) != len(graph):
        raise MigrationError("dependency resolution failed: conflicting requirements")
    return order


def cycle_error(cycle):
    return MigrationError(f"circular dependency detected: cycle [{', '.join(map(str, cycle))}]")


def future_error(v, d):
    return MigrationError(f"migration version {v} cannot depend on future version {d}")


def parse_migration_file(path, display, allow_empty_columns=False):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        validate_migration(data, allow_empty_columns=allow_empty_columns)
    except (OSError, ValueError, MigrationError) as e:
        err = MigrationError(f"invalid migration file: {display}")
        err.detail = str(e)
        raise err
    return data


def scan_directory(directory, on_discovered=None, allow_empty_columns=False):
    """Return {version: (filename, path, data)} for every .json file in directory."""
    if not os.path.isdir(directory):
        raise MigrationError(f"migrations directory not found: {directory}")
    found = {}
    for name in sorted(os.listdir(directory)):
        path = os.path.join(directory, name)
        if not name.lower().endswith(".json") or not os.path.isfile(path):
            continue
        data = parse_migration_file(path, name, allow_empty_columns)
        v = data["version"]
        if v in found:
            raise MigrationError(
                f"duplicate migration version {v} in files {found[v][0]} and {name}")
        found[v] = (name, path, data)
        if on_discovered:
            on_discovered(name, v)
    return found


def _applied_versions(db_path):
    """Versions recorded in an existing database (read-only; never creates the file)."""
    if not os.path.isfile(db_path):
        return set()
    try:
        con = sqlite3.connect(db_path)
        try:
            if not table_exists(con, "_migrations"):
                return set()
            return {r[0] for r in con.execute("SELECT version FROM _migrations").fetchall()}
        finally:
            con.close()
    except sqlite3.Error as e:
        raise MigrationError(f"SQL error: {e}")


def migrate_all(directory, db_path):
    emit({"event": "scan_started", "directory": directory})
    found = scan_directory(
        directory,
        lambda name, v: emit({"event": "migration_discovered", "file": name, "version": v}))
    emit({"event": "scan_complete", "migrations_found": len(found)})
    emit({"event": "dependency_resolution_started"})
    graph = {v: get_deps(entry[2]) for v, entry in found.items()}
    applied = _applied_versions(db_path)
    missing = find_missing_dependency(graph, known=applied)
    if missing:
        raise MigrationError(f"dependency version {missing[1]} not found")
    cycle = find_cycle(graph)
    if cycle:
        emit({"event": "circular_dependency_detected", "cycle": cycle, "status": "error"})
        raise cycle_error(cycle)
    future = find_future_dependency(graph)
    if future:
        raise future_error(*future)
    order = topological_sort(graph)
    emit({"event": "dependency_resolved", "order": order})
    applied_count = skipped = 0
    for v in order:
        if apply_migration(found[v][2], db_path, batch=True):
            applied_count += 1
        else:
            skipped += 1
    final = max(_applied_versions(db_path) or {0})
    emit({"event": "batch_complete", "migrations_applied": applied_count,
          "migrations_skipped": skipped, "final_version": final})


def validate_command(migration_file, directory=None):
    emit({"event": "validation_started", "migration_file": migration_file})
    version = None

    def invalid(err):
        emit({"event": "validation_complete", "version": version, "status": "invalid"})
        raise err

    try:
        if not os.path.isfile(migration_file):
            raise MigrationError(f"migration file not found: {migration_file}")
        data = parse_migration_file(migration_file, migration_file, allow_empty_columns=True)
    except MigrationError as e:
        invalid(e)
    version = data["version"]
    deps = get_deps(data)
    if directory is None:
        if deps:
            emit({"event": "dependency_check", "version": version, "depends_on": deps,
                  "status": "warning",
                  "message": "cannot verify dependencies without --migrations-dir"})
        emit({"event": "validation_complete", "version": version, "status": "valid"})
        return
    try:
        found = scan_directory(directory, allow_empty_columns=True)
    except MigrationError as e:
        invalid(e)
    if version in found and not os.path.samefile(found[version][1], migration_file):
        invalid(MigrationError(f"duplicate migration version {version} in files "
                               f"{found[version][0]} and {migration_file}"))
    graph = {v: get_deps(entry[2]) for v, entry in found.items()}
    graph[version] = deps
    missing = [d for d in deps if d not in graph]
    if deps:
        ev = {"event": "dependency_check", "version": version, "depends_on": deps,
              "status": "error" if missing else "ok"}
        if missing:
            ev["missing"] = missing
        emit(ev)
    if missing:
        invalid(MigrationError(f"dependency version {missing[0]} not found"))
    other = find_missing_dependency(graph, start=version)
    if other:
        invalid(MigrationError(f"dependency version {other[1]} not found"))
    cycle = find_cycle(graph, start=version)
    if cycle:
        emit({"event": "circular_dependency_detected", "cycle": cycle, "status": "error"})
        invalid(cycle_error(cycle))
    future = find_future_dependency(graph, start=version)
    if future:
        emit({"event": "future_dependency_detected", "version": future[0],
              "dependency": future[1], "status": "error"})
        invalid(future_error(*future))
    emit({"event": "validation_complete", "version": version, "status": "valid"})


def main(argv=None):
    parser = argparse.ArgumentParser(description="SQLite schema migration tool")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("migrate", help="apply a migration file to a database")
    p.add_argument("migration_file")
    p.add_argument("database")
    r = sub.add_parser("rollback", help="roll back applied migrations")
    r.add_argument("database")
    g = r.add_mutually_exclusive_group()
    g.add_argument("--to-version", type=int, dest="to_version",
                   help="roll back every migration above this version (which stays applied)")
    g.add_argument("--count", type=int, help="number of migrations to roll back (default: 1)")
    v = sub.add_parser("validate", help="validate a migration file without applying it")
    v.add_argument("migration_file")
    v.add_argument("--migrations-dir", dest="migrations_dir",
                   help="directory with all migration files (for dependency checking)")
    a = sub.add_parser("migrate-all", help="apply all migrations of a directory in dependency order")
    a.add_argument("--migrations-dir", dest="migrations_dir", required=True)
    a.add_argument("database")
    args = parser.parse_args(argv)

    try:
        if args.command == "migrate":
            migrate(args.migration_file, args.database)
        elif args.command == "rollback":
            rollback(args.database, args.to_version, args.count)
        elif args.command == "validate":
            validate_command(args.migration_file, args.migrations_dir)
        elif args.command == "migrate-all":
            migrate_all(args.migrations_dir, args.database)
    except MigrationError as e:
        print(f"Error: {e}", file=sys.stderr)
        detail = getattr(e, "detail", None)
        if detail:
            print(f"  {detail}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
