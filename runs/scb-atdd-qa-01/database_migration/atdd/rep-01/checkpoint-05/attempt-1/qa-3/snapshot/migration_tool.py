#!/usr/bin/env python3
"""CLI tool that applies JSON-described schema migrations to SQLite databases."""

import heapq
import json
import os
import re
import sqlite3
import sys
from collections import Counter

IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SUPPORTED_TYPES = ("INTEGER", "TEXT", "REAL", "BLOB", "TIMESTAMP")
OPERATION_TYPES = (
    "create_table",
    "add_column",
    "drop_column",
    "transform_data",
    "migrate_column_data",
    "backfill_data",
    "add_foreign_key",
    "drop_foreign_key",
    "create_index",
    "drop_index",
    "add_check_constraint",
    "drop_check_constraint",
)
FK_ACTIONS = ("CASCADE", "RESTRICT", "SET NULL", "NO ACTION", "SET DEFAULT")
MIGRATIONS_TABLE = "_migrations"


class MigrationError(Exception):
    """Error reported to the user as 'Error: <message>'."""


class SchemaError(MigrationError):
    def __init__(self, message):
        super().__init__(f"invalid migration schema: {message}")


class OperationError(MigrationError):
    def __init__(self, message):
        super().__init__(f"invalid operation: {message}")


def quote_ident(name):
    return '"' + name.replace('"', '""') + '"'


def emit(event):
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


# --------------------------------------------------------------------------- validation


def _require(obj, field, where):
    if field not in obj:
        suffix = f" in {where}" if where else ""
        raise SchemaError(f"missing required field '{field}'{suffix}")
    return obj[field]


def _check_identifier(value, what):
    if not isinstance(value, str) or not IDENTIFIER_RE.match(value):
        raise SchemaError(f"invalid {what} name: {value!r}")


def _check_bool(col, field, where):
    if field in col and not isinstance(col[field], bool):
        raise SchemaError(f"field '{field}' must be a boolean in {where}")


def _check_expression(value, field, where):
    if not isinstance(value, str) or not value.strip():
        raise SchemaError(f"field '{field}' must be a non-empty SQL expression string in {where}")


def _check_literal(value, field, where):
    if value is not None and not isinstance(value, (str, int, float)):
        raise SchemaError(f"field '{field}' must be a string, number or null in {where}")
    if isinstance(value, bool):
        raise SchemaError(f"field '{field}' must be a string, number or null in {where}")


def _check_column_list(value, field, where):
    if not isinstance(value, list) or not value:
        raise SchemaError(f"field '{field}' must be a non-empty list in {where}")
    for name in value:
        _check_identifier(name, "column")
    if len(set(value)) != len(value):
        raise SchemaError(f"duplicate column in field '{field}' in {where}")


def validate_column(col, where):
    if not isinstance(col, dict):
        raise SchemaError(f"column definition must be an object in {where}")
    name = _require(col, "name", where)
    _check_identifier(name, "column")
    col_type = _require(col, "type", f"column '{name}'")
    if not isinstance(col_type, str) or col_type.upper() not in SUPPORTED_TYPES:
        raise SchemaError(
            f"invalid type {col_type!r} for column '{name}' "
            f"(expected one of {', '.join(SUPPORTED_TYPES)})"
        )
    for flag in ("primary_key", "auto_increment", "not_null", "unique"):
        _check_bool(col, flag, f"column '{name}'")
    if "default" in col and col["default"] is not None and not isinstance(col["default"], str):
        raise SchemaError(f"field 'default' must be a string or null in column '{name}'")
    if col.get("auto_increment"):
        if col_type.upper() != "INTEGER":
            raise SchemaError(f"auto_increment is only allowed on INTEGER columns ('{name}')")
        if not col.get("primary_key"):
            raise SchemaError(f"auto_increment requires primary_key ('{name}')")


def validate_operation(op, index):
    where = f"operation {index}"
    if not isinstance(op, dict):
        raise SchemaError(f"{where} must be an object")
    op_type = _require(op, "type", where)
    if op_type not in OPERATION_TYPES:
        raise SchemaError(f"unknown operation type {op_type!r} in {where}")
    if op_type == "drop_index":
        _check_identifier(_require(op, "name", where), "index")
        return
    table = _require(op, "table", where)
    _check_identifier(table, "table")

    if op_type == "create_table":
        columns = _require(op, "columns", where)
        if not isinstance(columns, list):
            raise SchemaError(f"field 'columns' must be a list in {where}")
        seen = set()
        for col in columns:
            validate_column(col, where)
            if col["name"] in seen:
                raise SchemaError(f"duplicate column '{col['name']}' in {where}")
            seen.add(col["name"])
        if sum(1 for c in columns if c.get("primary_key")) > 1:
            raise SchemaError(f"at most one column can be primary_key in {where}")
    elif op_type == "add_column":
        col = _require(op, "column", where)
        validate_column(col, where)
    elif op_type == "drop_column":
        col = _require(op, "column", where)
        _check_identifier(col, "column")
    elif op_type == "transform_data":
        transformations = _require(op, "transformations", where)
        if not isinstance(transformations, list) or not transformations:
            raise SchemaError(f"field 'transformations' must be a non-empty list in {where}")
        for j, tr in enumerate(transformations):
            tr_where = f"transformation {j} of {where}"
            if not isinstance(tr, dict):
                raise SchemaError(f"{tr_where} must be an object")
            _check_identifier(_require(tr, "column", tr_where), "column")
            _check_expression(_require(tr, "expression", tr_where), "expression", tr_where)
    elif op_type == "migrate_column_data":
        _check_identifier(_require(op, "from_column", where), "column")
        _check_identifier(_require(op, "to_column", where), "column")
        _check_literal(op.get("default_value"), "default_value", where)
    elif op_type == "add_foreign_key":
        _check_identifier(_require(op, "name", where), "foreign key")
        _check_column_list(_require(op, "columns", where), "columns", where)
        refs = _require(op, "references", where)
        if not isinstance(refs, dict):
            raise SchemaError(f"field 'references' must be an object in {where}")
        _check_identifier(_require(refs, "table", f"references of {where}"), "table")
        _check_column_list(_require(refs, "columns", f"references of {where}"),
                           "references.columns", where)
        for field in ("on_delete", "on_update"):
            if field in op and op[field] is not None:
                value = op[field]
                if not isinstance(value, str) or " ".join(value.upper().split()) not in FK_ACTIONS:
                    raise SchemaError(
                        f"invalid {field} action {value!r} in {where} "
                        f"(expected one of {', '.join(FK_ACTIONS)})"
                    )
    elif op_type == "create_index":
        _check_identifier(_require(op, "name", where), "index")
        _check_column_list(_require(op, "columns", where), "columns", where)
        _check_bool(op, "unique", where)
    elif op_type == "add_check_constraint":
        _check_identifier(_require(op, "name", where), "check constraint")
        _check_expression(_require(op, "expression", where), "expression", where)
    elif op_type in ("drop_foreign_key", "drop_check_constraint"):
        _check_identifier(_require(op, "name", where), "constraint")
    else:  # backfill_data
        _check_identifier(_require(op, "column", where), "column")
        value = _require(op, "value", where)
        if isinstance(value, str):
            _check_expression(value, "value", where)
        else:
            _check_literal(value, "value", where)
        cond = op.get("where")
        if cond is not None:
            _check_expression(cond, "where", where)


def validate_migration(data):
    if not isinstance(data, dict):
        raise SchemaError("migration must be a JSON object")
    for field in ("version", "description", "operations"):
        _require(data, field, "")
    version = data["version"]
    if not isinstance(version, int) or isinstance(version, bool) or version <= 0:
        raise SchemaError("field 'version' must be a positive integer")
    if not isinstance(data["description"], str):
        raise SchemaError("field 'description' must be a string")
    operations = data["operations"]
    if not isinstance(operations, list):
        raise SchemaError("field 'operations' must be a list")
    for i, op in enumerate(operations):
        validate_operation(op, i)
    if "depends_on" in data:
        deps = data["depends_on"]
        if not isinstance(deps, list) or not all(
                isinstance(d, int) and not isinstance(d, bool) and d > 0 for d in deps):
            raise SchemaError("field 'depends_on' must be a list of positive integers")
    if "rollback_operations" in data:
        rollback_ops = data["rollback_operations"]
        if not isinstance(rollback_ops, list):
            raise SchemaError("field 'rollback_operations' must be a list")
        for i, op in enumerate(rollback_ops):
            try:
                validate_operation(op, i)
            except SchemaError as exc:
                raise SchemaError(f"{_failure_detail(exc)} (in rollback_operations)")


def load_migration(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        raise MigrationError(f"migration file not found: {path}")
    except OSError as exc:
        raise MigrationError(f"cannot read migration file {path}: {exc}")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise MigrationError(f"invalid JSON in migration file {path}: {exc}")
    validate_migration(data)
    return data


# --------------------------------------------------------------------------- SQL helpers


def column_sql(col):
    parts = [quote_ident(col["name"]), col["type"].upper()]
    if col.get("primary_key"):
        parts.append("PRIMARY KEY")
        if col.get("auto_increment"):
            parts.append("AUTOINCREMENT")
    if col.get("not_null"):
        parts.append("NOT NULL")
    if col.get("unique"):
        parts.append("UNIQUE")
    default = col.get("default")
    if default is not None:
        parts.append(f"DEFAULT {default}")
    return " ".join(parts)


def table_exists(conn, table):
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def table_columns(conn, table):
    """Return PRAGMA table_info rows: (cid, name, type, notnull, dflt_value, pk)."""
    return conn.execute(f"PRAGMA table_info({quote_ident(table)})").fetchall()


def unique_columns(conn, table):
    """Names of columns carrying a single-column UNIQUE constraint."""
    result = set()
    for idx in conn.execute(f"PRAGMA index_list({quote_ident(table)})").fetchall():
        # (seq, name, unique, origin, partial)
        name, unique, origin = idx[1], idx[2], idx[3]
        if unique and origin == "u":
            cols = conn.execute(f"PRAGMA index_info({quote_ident(name)})").fetchall()
            if len(cols) == 1:
                result.add(cols[0][2])
    return result


def has_autoincrement(conn, table):
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return bool(row and row[0] and "AUTOINCREMENT" in row[0].upper())


# --------------------------------------------------------------------------- operations


def op_create_table(conn, op):
    table = op["table"]
    if table_exists(conn, table):
        raise OperationError(f"table '{table}' already exists")
    if not op["columns"]:
        raise OperationError(f"cannot create table '{table}' without columns")
    cols = ", ".join(column_sql(c) for c in op["columns"])
    conn.execute(f"CREATE TABLE {quote_ident(table)} ({cols})")


def op_add_column(conn, op):
    table = op["table"]
    col = op["column"]
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    names = [r[1] for r in table_columns(conn, table)]
    if col["name"] in names:
        raise OperationError(f"column '{col['name']}' already exists in table '{table}'")
    conn.execute(f"ALTER TABLE {quote_ident(table)} ADD COLUMN {column_sql(col)}")


def op_drop_column(conn, op):
    table = op["table"]
    column = op["column"]
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    info = table_columns(conn, table)
    names = [r[1] for r in info]
    if column not in names:
        raise OperationError(f"column '{column}' does not exist in table '{table}'")
    if len(names) == 1:
        raise OperationError(f"cannot drop the only column '{column}' of table '{table}'")
    target = next(r for r in info if r[1] == column)
    if target[5]:
        raise OperationError(f"cannot drop primary key column '{column}' of table '{table}'")

    kept = [r for r in info if r[1] != column]

    def keep_index(name):
        idx_cols = [r[2] for r in conn.execute(f"PRAGMA index_info({quote_ident(name)})")]
        return column not in idx_cols and None not in idx_cols

    verbatim = _verbatim_definitions(conn, table, column, [r[1] for r in kept])
    if verbatim is not None:
        rebuild_table(conn, table, verbatim, [r[1] for r in kept], keep_index)
        return

    uniques = unique_columns(conn, table)
    autoinc = has_autoincrement(conn, table)
    pk_cols = sorted((r for r in kept if r[5]), key=lambda r: r[5])

    defs = []
    for _cid, name, ctype, notnull, dflt, pk in kept:
        parts = [quote_ident(name)]
        if ctype:
            parts.append(ctype)
        if pk and len(pk_cols) == 1:
            parts.append("PRIMARY KEY")
            if autoinc and (ctype or "").upper() == "INTEGER":
                parts.append("AUTOINCREMENT")
        if notnull:
            parts.append("NOT NULL")
        if name in uniques:
            parts.append("UNIQUE")
        if dflt is not None:
            parts.append(f"DEFAULT {dflt}")
        defs.append(" ".join(parts))
    if len(pk_cols) > 1:
        defs.append("PRIMARY KEY (" + ", ".join(quote_ident(r[1]) for r in pk_cols) + ")")

    # Multi-column UNIQUE constraints not involving the dropped column are kept
    # (they may be the parent key of another table's foreign key).
    for idx in conn.execute(f"PRAGMA index_list({quote_ident(table)})").fetchall():
        if idx[2] and idx[3] == "u":
            idx_cols = [r[2] for r in sorted(
                conn.execute(f"PRAGMA index_info({quote_ident(idx[1])})").fetchall())]
            if len(idx_cols) > 1 and column not in idx_cols and None not in idx_cols:
                defs.append("UNIQUE (" + ", ".join(quote_ident(c) for c in idx_cols) + ")")

    # Table constraints (foreign keys, checks) not involving the column are kept.
    table_fk_cols = []
    for item in split_table_items(table_sql(conn, table)):
        upper = item.lstrip().upper()
        parsed = parse_named_constraint(item)
        if parsed:
            kind = parsed[0]
        elif re.match(r"FOREIGN\s+KEY\b", upper):
            kind = "fk"
        elif re.match(r"CHECK\b", upper):
            kind = "check"
        else:
            continue
        if kind == "fk":
            cols = fk_item_columns(item)
            table_fk_cols.append(cols)
            if column in cols:
                continue
        if kind == "check" and item_mentions_column(item, column):
            continue
        defs.append(item)

    column_items = {}
    for item in split_table_items(table_sql(conn, table)):
        if _TABLE_CONSTRAINT_START.match(item):
            continue
        m = re.match(r'\s*(?:"((?:[^"]|"")*)"|`([^`]*)`|\[([^\]]*)\]|([^\s(]+))', item)
        if m:
            name = next(g for g in m.groups() if g is not None).replace('""', '"')
            column_items[name.lower()] = item

    # Column-level (inline) REFERENCES clauses are lost when the column definitions are
    # rebuilt from table_info, so recreate them as table-level foreign keys.
    groups = {}
    for fk_id, seq, parent, from_col, to_col, on_update, on_delete, _match in conn.execute(
            f"PRAGMA foreign_key_list({quote_ident(table)})").fetchall():
        g = groups.setdefault(fk_id, {"parent": parent, "from": [], "to": [],
                                      "on_update": on_update, "on_delete": on_delete})
        g["from"].append((seq, from_col))
        g["to"].append((seq, to_col))
    remaining = list(table_fk_cols)
    for fk_id in sorted(groups, reverse=True):
        g = groups[fk_id]
        from_cols = [c for _s, c in sorted(g["from"])]
        to_cols = [c for _s, c in sorted(g["to"])]
        match = next((c for c in remaining
                      if [x.lower() for x in c] == [x.lower() for x in from_cols]), None)
        if match is not None:
            remaining.remove(match)
            continue
        if column in from_cols:
            continue
        clause = (f"FOREIGN KEY ({', '.join(quote_ident(c) for c in from_cols)}) "
                  f"REFERENCES {quote_ident(g['parent'])}")
        if all(c is not None for c in to_cols):
            clause += f" ({', '.join(quote_ident(c) for c in to_cols)})"
        for keyword, action in (("ON UPDATE", g["on_update"]), ("ON DELETE", g["on_delete"])):
            if action and action.upper() != "NO ACTION":
                clause += f" {keyword} {action}"
        if len(from_cols) == 1:
            deferrable = inline_deferrable(column_items.get(from_cols[0].lower(), ""))
            if deferrable:
                clause += f" {deferrable}"
        defs.append(clause)

    rebuild_table(conn, table, defs, [r[1] for r in kept], keep_index)


_COLUMN_NAME_RE = re.compile(r'\s*(?:"((?:[^"]|"")*)"|`([^`]*)`|\[([^\]]*)\]|([^\s(]+))')


def _verbatim_definitions(conn, table, column, kept_names):
    """Definitions of `table` without `column`, taken verbatim from its CREATE statement.

    Keeping the original text preserves every column and table constraint exactly
    (inline REFERENCES clauses with their actions, CHECK, COLLATE, ...). Returns None
    when the statement cannot be reused safely; the caller then rebuilds the
    definitions from the table metadata instead.
    """
    sql = table_sql(conn, table)
    if not sql:
        return None
    try:
        items = split_table_items(sql)
    except ValueError:
        return None
    defs, seen = [], []
    for item in items:
        if not item:
            return None
        if _TABLE_CONSTRAINT_START.match(item):
            if item_mentions_column(item, column):
                continue
            defs.append(item)
            continue
        m = _COLUMN_NAME_RE.match(item)
        if not m:
            return None
        raw = m.group(0)
        name = next(g for g in m.groups() if g is not None)
        if m.group(1) is not None:
            name = name.replace('""', '"')
        if name.lower() == column.lower():
            continue
        if item_mentions_column(item[len(raw):], column):
            return None  # e.g. inline CHECK / generated column using the dropped column
        seen.append(name)
        defs.append(item)
    if [n.lower() for n in seen] != [n.lower() for n in kept_names]:
        return None
    return defs


def _require_table(conn, table):
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    return [r[1] for r in table_columns(conn, table)]


def _require_column(names, table, column):
    if column not in names:
        raise OperationError(f"column '{column}' does not exist in table '{table}'")


def _run_update(conn, sql, params, context):
    try:
        conn.execute(sql, params)
    except sqlite3.IntegrityError as exc:
        raise OperationError(f"data migration failed for {context}: {exc}")
    except sqlite3.Error as exc:
        raise OperationError(f"invalid SQL expression for {context}: {exc}")


def op_transform_data(conn, op):
    table = op["table"]
    names = _require_table(conn, table)
    for tr in op["transformations"]:
        column = tr["column"]
        _require_column(names, table, column)
        _run_update(
            conn,
            f"UPDATE {quote_ident(table)} SET {quote_ident(column)} = ({tr['expression']})",
            (),
            f"column '{column}' of table '{table}'",
        )


def op_migrate_column_data(conn, op):
    table = op["table"]
    names = _require_table(conn, table)
    src, dst = op["from_column"], op["to_column"]
    _require_column(names, table, src)
    _require_column(names, table, dst)
    default = op.get("default_value")
    if default is None:
        sql = f"UPDATE {quote_ident(table)} SET {quote_ident(dst)} = {quote_ident(src)}"
        params = ()
    elif isinstance(default, str):
        # String defaults are SQL expressions (e.g. "'unknown'"), like backfill values.
        if not default.strip():
            raise OperationError(f"default_value must be a non-empty SQL expression")
        sql = (f"UPDATE {quote_ident(table)} SET {quote_ident(dst)} = "
               f"COALESCE({quote_ident(src)}, ({default}))")
        params = ()
    else:
        sql = (f"UPDATE {quote_ident(table)} SET {quote_ident(dst)} = "
               f"COALESCE({quote_ident(src)}, ?)")
        params = (default,)
    _run_update(conn, sql, params, f"column '{dst}' of table '{table}'")


def op_backfill_data(conn, op):
    table = op["table"]
    names = _require_table(conn, table)
    column = op["column"]
    _require_column(names, table, column)
    value = op["value"]
    if isinstance(value, str):
        value_sql, params = f"({value})", ()
    else:
        value_sql, params = "?", (value,)
    sql = f"UPDATE {quote_ident(table)} SET {quote_ident(column)} = {value_sql}"
    cond = op.get("where")
    if cond is not None:
        sql += f" WHERE ({cond})"
    _run_update(conn, sql, params, f"column '{column}' of table '{table}'")


# --------------------------------------------------------------------------- table SQL parsing


def table_sql(conn, table):
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row[0] if row else None


def split_table_items(sql):
    """Split the body of a CREATE TABLE statement into its top-level definitions."""
    start = sql.index("(")
    items, buf, depth, quote = [], [], 0, None
    i = start + 1
    closers = {'"': '"', "'": "'", "`": "`", "[": "]"}
    while i < len(sql):
        ch = sql[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                if quote != "]" and i + 1 < len(sql) and sql[i + 1] == quote:
                    buf.append(sql[i + 1])
                    i += 1
                else:
                    quote = None
        elif ch in closers:
            quote = closers[ch]
            buf.append(ch)
        elif ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            if depth == 0:
                break
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            items.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        items.append(tail)
    return items


_CONSTRAINT_RE = re.compile(
    r'^CONSTRAINT\s+(?:"((?:[^"]|"")*)"|`([^`]*)`|\[([^\]]*)\]|([A-Za-z_][A-Za-z0-9_]*))\s+'
    r"(FOREIGN\s+KEY|CHECK|PRIMARY\s+KEY|UNIQUE)\b",
    re.IGNORECASE,
)
_TABLE_CONSTRAINT_START = re.compile(r"^(CONSTRAINT|PRIMARY\s+KEY|FOREIGN\s+KEY|CHECK|UNIQUE)\b",
                                     re.IGNORECASE)


def parse_named_constraint(item):
    """Return (kind, name) for a named table constraint ('fk' / 'check'), else None."""
    m = _CONSTRAINT_RE.match(item)
    if not m:
        return None
    name = next(g for g in m.groups()[:4] if g is not None).replace('""', '"')
    kind = " ".join(m.group(5).upper().split())
    if kind == "FOREIGN KEY":
        return "fk", name
    if kind == "CHECK":
        return "check", name
    return None


def named_constraints(conn, table, kind):
    """Map constraint name -> item text for constraints of the given kind."""
    result = {}
    for item in split_table_items(table_sql(conn, table)):
        parsed = parse_named_constraint(item)
        if parsed and parsed[0] == kind:
            result[parsed[1]] = item
    return result


def fk_item_columns(item):
    m = re.search(r"FOREIGN\s+KEY\s*\(([^)]*)\)", item, re.IGNORECASE)
    if not m:
        return []
    return [c.strip().strip('"`[]') for c in m.group(1).split(",")]


def item_mentions_column(item, column):
    pattern = r'(?<![A-Za-z0-9_])["`\[]?' + re.escape(column) + r'["`\]]?(?![A-Za-z0-9_])'
    # Ignore the constraint name itself.
    body = _CONSTRAINT_RE.sub(lambda m: m.group(5), item, count=1)
    return re.search(pattern, body, re.IGNORECASE) is not None


# --------------------------------------------------------------------------- table rebuild


_DEFERRABLE_RE = re.compile(
    r"\bREFERENCES\b.*?\b((?:NOT\s+)?DEFERRABLE(?:\s+INITIALLY\s+(?:DEFERRED|IMMEDIATE))?)",
    re.IGNORECASE | re.DOTALL)


def inline_deferrable(item):
    m = _DEFERRABLE_RE.search(item or "")
    return " ".join(m.group(1).upper().split()) if m else None


_TABLE_OPTIONS_RE = re.compile(
    r"\)\s*((?:WITHOUT\s+ROWID|STRICT)(?:\s*,\s*(?:WITHOUT\s+ROWID|STRICT))*)\s*;?\s*$",
    re.IGNORECASE)


def table_options(sql):
    """Table options (WITHOUT ROWID, STRICT) following the column definitions."""
    m = _TABLE_OPTIONS_RE.search(sql or "")
    return " " + " ".join(m.group(1).upper().split()) if m else ""


def rebuild_table(conn, table, defs, columns, keep_index=None):
    """Recreate `table` with the given definitions, copying `columns` across.

    Explicit indexes (optionally filtered by keep_index(name)) and the
    AUTOINCREMENT sequence are preserved.
    """
    indexes = []
    for name, sql in conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
        (table,),
    ).fetchall():
        if keep_index is None or keep_index(name):
            indexes.append(sql)

    triggers = [r[0] for r in conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='trigger' AND tbl_name=? AND sql IS NOT NULL",
        (table,),
    ).fetchall()]

    seq = None
    if table_exists(conn, "sqlite_sequence"):
        row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
        seq = row[0] if row else None

    tmp = f"_migration_tmp_{table}"
    suffix = 0
    while table_exists(conn, tmp):
        suffix += 1
        tmp = f"_migration_tmp_{table}_{suffix}"

    col_list = ", ".join(quote_ident(c) for c in columns)
    options = table_options(table_sql(conn, table))
    try:
        conn.execute(f"CREATE TABLE {quote_ident(tmp)} ({', '.join(defs)}){options}")
    except sqlite3.Error as exc:
        raise OperationError(f"cannot recreate table '{table}': {exc}")
    try:
        conn.execute(
            f"INSERT INTO {quote_ident(tmp)} ({col_list}) SELECT {col_list} FROM {quote_ident(table)}"
        )
    except sqlite3.IntegrityError as exc:
        msg = str(exc)
        if "CHECK constraint failed" in msg:
            raise MigrationError(
                f"check constraint violation: existing data in table '{table}' violates "
                f"constraint ({msg})"
            )
        raise MigrationError(f"constraint violation while copying table '{table}': {msg}")
    conn.execute(f"DROP TABLE {quote_ident(table)}")
    # Legacy rename semantics: views/triggers referring to `table` are not
    # re-validated against the intermediate schema (the SQLite-documented
    # procedure for recreating a table).
    conn.execute("PRAGMA legacy_alter_table = ON")
    try:
        conn.execute(f"ALTER TABLE {quote_ident(tmp)} RENAME TO {quote_ident(table)}")
    finally:
        conn.execute("PRAGMA legacy_alter_table = OFF")
    for sql in indexes:
        conn.execute(sql)
    for sql in triggers:
        try:
            conn.execute(sql)
        except sqlite3.Error:
            pass  # trigger refers to a column that no longer exists
    if seq is not None and table_exists(conn, "sqlite_sequence"):
        conn.execute("DELETE FROM sqlite_sequence WHERE name=?", (table,))
        conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, seq))


def rebuild_with_items(conn, table, items):
    columns = [r[1] for r in table_columns(conn, table)]
    rebuild_table(conn, table, items, columns)


# --------------------------------------------------------------------------- foreign keys


_NUMERIC_TYPES = {"INTEGER", "INT", "REAL", "NUMERIC"}
_TEXT_TYPES = {"TEXT", "TIMESTAMP"}


def types_compatible(a, b):
    a, b = (a or "").upper(), (b or "").upper()
    if not a or not b or a == b:
        return True
    return (a in _NUMERIC_TYPES and b in _NUMERIC_TYPES) or (a in _TEXT_TYPES and b in _TEXT_TYPES)


def referenced_key_is_unique(conn, table, columns):
    info = table_columns(conn, table)
    pk = [r[1] for r in sorted((r for r in info if r[5]), key=lambda r: r[5])]
    if pk and set(pk) == set(columns):
        return True
    for idx in conn.execute(f"PRAGMA index_list({quote_ident(table)})").fetchall():
        if idx[2] and not idx[4]:
            cols = [r[2] for r in conn.execute(f"PRAGMA index_info({quote_ident(idx[1])})")]
            if set(cols) == set(columns) and len(cols) == len(columns):
                return True
    return False


def fk_graph(conn):
    graph = {}
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        refs = {r[2] for r in conn.execute(f"PRAGMA foreign_key_list({quote_ident(name)})")}
        graph[name] = refs
    return graph


def creates_cycle(conn, table, ref_table):
    if table == ref_table:
        return False  # self-references (e.g. parent_id) are allowed
    graph = fk_graph(conn)
    stack, seen = [ref_table], set()
    while stack:
        node = stack.pop()
        if node == table:
            return True
        if node in seen:
            continue
        seen.add(node)
        stack.extend(r for r in graph.get(node, ()) if r != node)
    return False


def _violation_keys(conn, table, rows):
    """Identify violating rows independently of their rowid.

    A table rebuild (drop_column, add_foreign_key, ...) may renumber rowids
    (gaps left by deleted rows, WITHOUT ROWID tables), so violations are keyed
    by the referenced table, the foreign key columns and their values.
    """
    fk_cols = {}
    try:
        for fk_id, seq, _parent, from_col, *_rest in conn.execute(
                f"PRAGMA foreign_key_list({quote_ident(table)})").fetchall():
            fk_cols.setdefault(fk_id, []).append((seq, from_col))
    except sqlite3.Error:
        pass
    keys = Counter()
    for _tbl, rowid, parent, fk_id in rows:
        cols = tuple(c for _s, c in sorted(fk_cols.get(fk_id, [])))
        values = None
        if rowid is not None and cols:
            try:
                row = conn.execute(
                    f"SELECT {', '.join(quote_ident(c) for c in cols)} FROM "
                    f"{quote_ident(table)} WHERE _rowid_ = ?", (rowid,)).fetchone()
                values = tuple(row) if row is not None else None
            except sqlite3.Error:
                values = None
        keys[(parent, cols, values)] += 1
    return keys


def fk_violations(conn, table):
    try:
        rows = conn.execute(f"PRAGMA foreign_key_check({quote_ident(table)})").fetchall()
    except sqlite3.Error:
        return Counter()
    return _violation_keys(conn, table, rows)


def check_foreign_keys(conn, table, ignore=None, strict=True):
    """Raise if `table` has foreign key violations not already present in `ignore`
    (a Counter as returned by fk_violations).

    With strict=False, a malformed foreign key definition (e.g. "foreign key
    mismatch": the parent key is missing or not unique) is tolerated: SQLite
    accepts such schemas while enforcement is off, and operations that merely
    rebuild a table (drop_column, ...) must not start failing because of them.
    """
    try:
        rows = conn.execute(f"PRAGMA foreign_key_check({quote_ident(table)})").fetchall()
    except sqlite3.Error as exc:
        if not strict:
            return
        raise OperationError(f"invalid foreign key on table '{table}': {exc}")
    new = _violation_keys(conn, table, rows) - Counter(ignore or {})
    if new:
        parent = next(iter(new))[0]
        raise MigrationError(
            f"foreign key violation: referenced row in '{parent}' table does not exist "
            f"({sum(new.values())} row(s) in table '{table}')"
        )


def op_add_foreign_key(conn, op):
    table, name = op["table"], op["name"]
    columns = op["columns"]
    ref_table = op["references"]["table"]
    ref_columns = op["references"]["columns"]
    if not table_exists(conn, table):
        raise OperationError(f"cannot add foreign key: table '{table}' does not exist")
    info = {r[1]: r for r in table_columns(conn, table)}
    for col in columns:
        if col not in info:
            raise OperationError(
                f"cannot add foreign key: column '{table}.{col}' does not exist")
    if not table_exists(conn, ref_table):
        raise OperationError(
            f"cannot add foreign key: referenced table '{ref_table}' does not exist")
    ref_info = {r[1]: r for r in table_columns(conn, ref_table)}
    for col in ref_columns:
        if col not in ref_info:
            raise OperationError(
                f"cannot add foreign key: referenced column '{ref_table}.{col}' does not exist")
    if len(columns) != len(ref_columns):
        raise OperationError(
            f"cannot add foreign key '{name}': {len(columns)} column(s) reference "
            f"{len(ref_columns)} column(s)")
    for col, ref in zip(columns, ref_columns):
        if not types_compatible(info[col][2], ref_info[ref][2]):
            raise OperationError(
                f"cannot add foreign key '{name}': column '{table}.{col}' ({info[col][2]}) is "
                f"not compatible with '{ref_table}.{ref}' ({ref_info[ref][2]})")
    if not referenced_key_is_unique(conn, ref_table, ref_columns):
        raise OperationError(
            f"cannot add foreign key '{name}': referenced columns "
            f"{', '.join(ref_table + '.' + c for c in ref_columns)} must be a primary key "
            f"or have a unique constraint")
    if name in named_constraints(conn, table, "fk"):
        raise OperationError(f"foreign key '{name}' already exists on table '{table}'")
    if creates_cycle(conn, table, ref_table):
        raise OperationError(
            f"cannot add foreign key '{name}': circular foreign key dependency between "
            f"'{table}' and '{ref_table}'")

    clause = (f"CONSTRAINT {quote_ident(name)} FOREIGN KEY "
              f"({', '.join(quote_ident(c) for c in columns)}) REFERENCES {quote_ident(ref_table)} "
              f"({', '.join(quote_ident(c) for c in ref_columns)})")
    for field, keyword in (("on_delete", "ON DELETE"), ("on_update", "ON UPDATE")):
        if op.get(field):
            clause += f" {keyword} {' '.join(op[field].upper().split())}"
    items = split_table_items(table_sql(conn, table)) + [clause]
    rebuild_with_items(conn, table, items)
    check_foreign_keys(conn, table)


def op_drop_foreign_key(conn, op):
    table, name = op["table"], op["name"]
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    if name not in named_constraints(conn, table, "fk"):
        raise OperationError(f"foreign key '{name}' does not exist on table '{table}'")
    items = [i for i in split_table_items(table_sql(conn, table))
             if parse_named_constraint(i) != ("fk", name)]
    rebuild_with_items(conn, table, items)


# --------------------------------------------------------------------------- indexes


def op_create_index(conn, op):
    name, table, columns = op["name"], op["table"], op["columns"]
    existing = conn.execute(
        "SELECT type FROM sqlite_master WHERE name=? COLLATE NOCASE", (name,)
    ).fetchone()
    if existing:
        if existing[0] == "index":
            raise OperationError(f"index '{name}' already exists")
        raise OperationError(f"cannot create index '{name}': a {existing[0]} with that name exists")
    names = _require_table(conn, table)
    for col in columns:
        _require_column(names, table, col)
    unique = "UNIQUE " if op.get("unique") else ""
    try:
        conn.execute(
            f"CREATE {unique}INDEX {quote_ident(name)} ON {quote_ident(table)} "
            f"({', '.join(quote_ident(c) for c in columns)})"
        )
    except sqlite3.IntegrityError as exc:
        raise MigrationError(
            f"cannot create unique index '{name}': existing data in table '{table}' "
            f"contains duplicate values ({exc})")


def op_drop_index(conn, op):
    name = op["name"]
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (name,)
    ).fetchone()
    if row is None:
        raise OperationError(f"index '{name}' does not exist")
    if row[0] is None:
        raise OperationError(f"cannot drop index '{name}': it is created by a table constraint")
    conn.execute(f"DROP INDEX {quote_ident(name)}")


# --------------------------------------------------------------------------- check constraints


def op_add_check_constraint(conn, op):
    table, name, expression = op["table"], op["name"], op["expression"]
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    if name in named_constraints(conn, table, "check"):
        raise OperationError(f"check constraint '{name}' already exists on table '{table}'")
    try:
        conn.execute(f"SELECT 1 FROM {quote_ident(table)} WHERE ({expression}) LIMIT 0")
    except sqlite3.Error as exc:
        raise OperationError(f"invalid check constraint expression for '{name}': {exc}")
    bad = conn.execute(
        f"SELECT COUNT(*) FROM {quote_ident(table)} WHERE NOT ({expression})"
    ).fetchone()[0]
    if bad:
        raise MigrationError(
            f"check constraint violation: {bad} existing row(s) in table '{table}' "
            f"violate constraint '{name}' ({expression})")
    items = split_table_items(table_sql(conn, table))
    items.append(f"CONSTRAINT {quote_ident(name)} CHECK ({expression})")
    rebuild_with_items(conn, table, items)


def op_drop_check_constraint(conn, op):
    table, name = op["table"], op["name"]
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    if name not in named_constraints(conn, table, "check"):
        raise OperationError(f"check constraint '{name}' does not exist on table '{table}'")
    items = [i for i in split_table_items(table_sql(conn, table))
             if parse_named_constraint(i) != ("check", name)]
    rebuild_with_items(conn, table, items)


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


# --------------------------------------------------------------------------- driver


IRREVERSIBLE = ("transform_data", "backfill_data")
ROLLBACK_TABLE = "_migrations_rollback"


def ensure_migrations_table(conn):
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {MIGRATIONS_TABLE} ("
        "version INTEGER PRIMARY KEY, "
        "description TEXT NOT NULL, "
        "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
        "operations TEXT NOT NULL)"
    )
    names = [r[1] for r in table_columns(conn, MIGRATIONS_TABLE)]
    if "operations" not in names:
        # Databases created by earlier versions of the tool.
        conn.execute(f"ALTER TABLE {MIGRATIONS_TABLE} "
                     "ADD COLUMN operations TEXT NOT NULL DEFAULT '[]'")


def operation_event(op, version, event_name):
    event = {"event": event_name, "type": op["type"]}
    if op["type"] == "create_index":
        event["name"] = op["name"]
        event["table"] = op["table"]
    elif op["type"] == "drop_index":
        event["name"] = op["name"]
    else:
        event["table"] = op["table"]
    if op["type"] in ("add_foreign_key", "drop_foreign_key",
                      "add_check_constraint", "drop_check_constraint"):
        event["name"] = op["name"]
    if op["type"] == "add_column":
        event["column"] = op["column"]["name"]
    elif op["type"] in ("drop_column", "backfill_data"):
        event["column"] = op["column"]
    elif op["type"] == "migrate_column_data":
        event["from_column"] = op["from_column"]
        event["to_column"] = op["to_column"]
    event["version"] = version
    return event


def capture_metadata(conn, op):
    """Return a copy of `op` enriched with what is needed to roll it back."""
    stored = json.loads(json.dumps(op))
    kind = op["type"]
    try:
        if kind == "drop_column" and table_exists(conn, op["table"]):
            row = next((r for r in table_columns(conn, op["table"]) if r[1] == op["column"]),
                       None)
            if row is not None:
                stored["original_definition"] = {
                    "name": row[1],
                    "type": row[2] or "TEXT",
                    "not_null": bool(row[3]),
                    "default": row[4],
                    "unique": row[1] in unique_columns(conn, op["table"]),
                }
        elif kind == "drop_index":
            row = conn.execute(
                "SELECT tbl_name, sql FROM sqlite_master WHERE type='index' AND name=?",
                (op["name"],)).fetchone()
            if row is not None and row[1]:
                info = conn.execute(f"PRAGMA index_list({quote_ident(row[0])})").fetchall()
                unique = next((bool(r[2]) for r in info if r[1] == op["name"]), False)
                cols = [r[2] for r in sorted(conn.execute(
                    f"PRAGMA index_info({quote_ident(op['name'])})").fetchall())]
                stored["table"] = row[0]
                stored["original_definition"] = {
                    "name": op["name"], "table": row[0], "columns": cols,
                    "unique": unique, "sql": row[1]}
        elif kind in ("drop_foreign_key", "drop_check_constraint") and \
                table_exists(conn, op["table"]):
            ckind = "fk" if kind == "drop_foreign_key" else "check"
            item = named_constraints(conn, op["table"], ckind).get(op["name"])
            if item is not None:
                stored["original_definition"] = {"name": op["name"], "sql": item.strip()}
                if ckind == "check":
                    m = re.search(r"\bCHECK\s*\((.*)\)\s*$", item.strip(),
                                  re.IGNORECASE | re.DOTALL)
                    if m:
                        stored["original_definition"]["expression"] = m.group(1)
    except sqlite3.Error:
        pass
    return stored


def apply_migration(migration, db_path, announce=False, report_deps=False):
    version = migration["version"]
    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as exc:
        raise MigrationError(f"SQL error: {exc}")
    try:
        # Foreign keys are enabled for the connection, but table recreation must not
        # trigger implicit cascades when an old table is dropped, so enforcement is
        # switched off for the migration transaction and integrity is verified
        # explicitly with PRAGMA foreign_key_check before committing.
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA foreign_keys = OFF")
        ensure_migrations_table(conn)
        applied = conn.execute(
            f"SELECT 1 FROM {MIGRATIONS_TABLE} WHERE version = ?", (version,)
        ).fetchone()
        if applied:
            sys.stderr.write(f"Warning: Migration version {version} already applied, skipping\n")
            emit({"event": "migration_skipped", "version": version, "reason": "already_applied"})
            return False

        applied_versions = {r[0] for r in conn.execute(
            f"SELECT version FROM {MIGRATIONS_TABLE}").fetchall()}
        missing = [d for d in migration.get("depends_on") or [] if d not in applied_versions]
        if missing:
            raise MigrationError(
                f"migration version {version} has unsatisfied dependencies: "
                f"{', '.join(str(d) for d in missing)} not applied")
        deps = list(migration.get("depends_on") or [])
        if report_deps and deps:
            emit({"event": "dependency_check", "version": version, "depends_on": deps,
                  "status": "ok"})
        if announce:
            emit({"event": "migration_started", "version": version,
                  "description": migration["description"]})

        events = []
        stored_ops = []
        conn.execute("BEGIN")
        # Violations already present before the migration (e.g. data inserted while
        # foreign keys were disabled) do not make the migration fail; only new ones do.
        baseline = {}
        for table in {op["table"] for op in migration["operations"] if "table" in op}:
            if table_exists(conn, table):
                baseline[table] = fk_violations(conn, table)
        try:
            for op in migration["operations"]:
                stored_ops.append(capture_metadata(conn, op))
                OPERATIONS[op["type"]](conn, op)
                events.append(operation_event(op, version, "operation_applied"))
            for table in sorted({op["table"] for op in migration["operations"] if "table" in op}):
                if table_exists(conn, table):
                    check_foreign_keys(conn, table, baseline.get(table), strict=False)
            conn.execute(
                f"INSERT INTO {MIGRATIONS_TABLE} (version, description, operations) "
                "VALUES (?, ?, ?)",
                (version, migration["description"], json.dumps(stored_ops)),
            )
            if table_exists(conn, ROLLBACK_TABLE):
                conn.execute(f"DELETE FROM {ROLLBACK_TABLE} WHERE version = ?", (version,))
            if "rollback_operations" in migration:
                conn.execute(f"CREATE TABLE IF NOT EXISTS {ROLLBACK_TABLE} ("
                             "version INTEGER PRIMARY KEY, operations TEXT NOT NULL)")
                conn.execute(f"INSERT INTO {ROLLBACK_TABLE} (version, operations) VALUES (?, ?)",
                             (version, json.dumps(migration["rollback_operations"])))
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

        for event in events:
            emit(event)
        emit({"event": "migration_complete", "version": version, "operations_count": len(events)})
        return True
    except sqlite3.Error as exc:
        raise MigrationError(f"SQL error: {exc}")
    finally:
        conn.close()


# --------------------------------------------------------------------------- rollback


class RollbackFailed(MigrationError):
    pass


def _failure_detail(exc):
    msg = str(exc)
    for prefix in ("invalid operation: ", "invalid migration schema: "):
        if msg.startswith(prefix):
            return msg[len(prefix):]
    return msg


def _referencing_tables(conn, table):
    result = []
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        if name == table:
            continue
        refs = {r[2] for r in conn.execute(f"PRAGMA foreign_key_list({quote_ident(name)})")}
        if table in refs:
            result.append(name)
    return result


def _definition(op):
    """Original definition of a dropped object: stored metadata over op fields."""
    defn = {k: v for k, v in op.items() if k not in ("type", "original_definition")}
    orig = op.get("original_definition")
    if isinstance(orig, dict):
        defn.update({k: v for k, v in orig.items() if v is not None})
    return defn


def _has_definition(op):
    defn = _definition(op)
    if defn.get("sql"):
        return True
    kind = op["type"]
    if kind == "drop_index":
        return bool(defn.get("table")) and isinstance(defn.get("columns"), list) \
            and bool(defn["columns"])
    if kind == "drop_foreign_key":
        refs = defn.get("references")
        return isinstance(defn.get("columns"), list) and isinstance(refs, dict) \
            and "table" in refs and isinstance(refs.get("columns"), list)
    if kind == "drop_check_constraint":
        return isinstance(defn.get("expression"), str) and bool(defn["expression"].strip())
    return True


def _dependent_indexes(conn, table, column):
    names = []
    for name, sql in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name=? "
            "AND sql IS NOT NULL ORDER BY name", (table,)).fetchall():
        cols = [r[2] for r in conn.execute(f"PRAGMA index_info({quote_ident(name)})")]
        if column in cols or (None in cols and item_mentions_column(sql, column)):
            names.append(name)
    return names


_CONSTRAINT_START = re.compile(r"^\s*(CONSTRAINT|PRIMARY\s+KEY|FOREIGN\s+KEY|UNIQUE|CHECK)\b",
                               re.IGNORECASE)


def _readd_unique_column(conn, table, col):
    """Re-add a column carrying a UNIQUE constraint (needs a table rebuild)."""
    if not table_exists(conn, table):
        raise RollbackFailed(f"rollback failed: table '{table}' does not exist")
    columns = [r[1] for r in table_columns(conn, table)]
    if col["name"] in columns:
        raise OperationError(f"column '{col['name']}' already exists in table '{table}'")
    items = split_table_items(table_sql(conn, table))
    pos = next((i for i, item in enumerate(items) if _CONSTRAINT_START.match(item)),
               len(items))
    items.insert(pos, column_sql(col))
    try:
        rebuild_table(conn, table, items, columns)
    except MigrationError as exc:
        raise MigrationError(f"cannot restore unique column '{col['name']}' of table "
                             f"'{table}': {_failure_detail(exc)}")


def reverse_operation(conn, op, version):
    """Undo a single applied operation; return the event describing it."""
    kind = op["type"]
    event = operation_event(op, version, "operation_rolled_back")
    if kind == "create_table":
        table = op["table"]
        if not table_exists(conn, table):
            raise RollbackFailed(f"rollback failed: table '{table}' does not exist")
        if _referencing_tables(conn, table):
            raise MigrationError("cannot rollback: foreign key constraint violation")
        conn.execute(f"DROP TABLE {quote_ident(table)}")
    elif kind == "add_column":
        table, column = op["table"], op["column"]["name"]
        if table_exists(conn, table):
            for name in _dependent_indexes(conn, table, column):
                raise MigrationError(
                    f"cannot rollback version {version}: index '{name}' depends on "
                    f"column '{column}' of table '{table}'")
        op_drop_column(conn, {"type": "drop_column", "table": table, "column": column})
    elif kind == "drop_column":
        orig = dict(op.get("original_definition") or {"name": op["column"], "type": "TEXT"})
        col = {"name": orig.get("name", op["column"]), "type": orig.get("type") or "TEXT",
               "not_null": bool(orig.get("not_null")), "default": orig.get("default"),
               "unique": bool(orig.get("unique"))}
        if col["default"] is not None and not isinstance(col["default"], str):
            col["default"] = json.dumps(col["default"])
        if col["not_null"] and col["default"] is None:
            col["not_null"] = False  # existing rows cannot be given a value
        if col["unique"]:
            _readd_unique_column(conn, op["table"], col)
        else:
            col.pop("unique")
            op_add_column(conn, {"type": "add_column", "table": op["table"], "column": col})
    elif kind == "migrate_column_data":
        names = _require_table(conn, op["table"])
        src, dst = op["to_column"], op["from_column"]
        _require_column(names, op["table"], src)
        _require_column(names, op["table"], dst)
        _run_update(conn, f"UPDATE {quote_ident(op['table'])} SET {quote_ident(dst)} = "
                          f"{quote_ident(src)}", (), f"column '{dst}' of table '{op['table']}'")
        event["from_column"], event["to_column"] = src, dst
    elif kind == "add_foreign_key":
        op_drop_foreign_key(conn, op)
    elif kind == "drop_foreign_key" or kind == "drop_check_constraint":
        table = op["table"]
        if not table_exists(conn, table):
            raise RollbackFailed(f"rollback failed: table '{table}' does not exist")
        ckind = "fk" if kind == "drop_foreign_key" else "check"
        if op["name"] in named_constraints(conn, table, ckind):
            raise OperationError(f"constraint '{op['name']}' already exists on table '{table}'")
        defn = _definition(op)
        if defn.get("sql"):
            items = split_table_items(table_sql(conn, table)) + [defn["sql"]]
            rebuild_with_items(conn, table, items)
            if ckind == "fk":
                check_foreign_keys(conn, table)
        elif ckind == "fk":
            fk_op = {"type": "add_foreign_key", "table": table, "name": op["name"],
                     "columns": defn["columns"], "references": defn["references"]}
            for field in ("on_delete", "on_update"):
                if defn.get(field):
                    fk_op[field] = defn[field]
            op_add_foreign_key(conn, fk_op)
        else:
            op_add_check_constraint(conn, {"type": "add_check_constraint", "table": table,
                                           "name": op["name"],
                                           "expression": defn["expression"]})
    elif kind == "create_index":
        op_drop_index(conn, op)
    elif kind == "drop_index":
        defn = _definition(op)
        table = defn.get("table")
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE name=? COLLATE NOCASE",
                              (op["name"],)).fetchone()
        if exists:
            raise OperationError(f"index '{op['name']}' already exists")
        if not table or not table_exists(conn, table):
            raise RollbackFailed(f"rollback failed: table '{table}' does not exist")
        event = {"event": "operation_rolled_back", "type": "drop_index", "name": op["name"],
                 "table": table, "version": version}
        if defn.get("sql"):
            try:
                conn.execute(defn["sql"])
            except sqlite3.IntegrityError as exc:
                raise MigrationError(f"cannot recreate unique index '{op['name']}': {exc}")
        else:
            op_create_index(conn, {"type": "create_index", "name": op["name"], "table": table,
                                   "columns": defn["columns"],
                                   "unique": bool(defn.get("unique"))})
    elif kind == "add_check_constraint":
        op_drop_check_constraint(conn, op)
    else:  # pragma: no cover - checked beforehand
        raise MigrationError(f"cannot rollback {kind}")
    return event


def rollback_plan(version, ops, explicit):
    """Validate that a migration can be rolled back; raise otherwise."""
    if explicit is not None:
        for i, op in enumerate(explicit):
            try:
                validate_operation(op, i)
            except MigrationError as exc:
                raise MigrationError(f"cannot rollback version {version}: invalid "
                                     f"rollback_operations: {_failure_detail(exc)}")
        return
    for i, op in enumerate(ops):
        try:
            validate_operation(op, i)
        except MigrationError as exc:
            raise MigrationError(f"cannot rollback version {version}: invalid stored "
                                 f"operation: {_failure_detail(exc)}")
        kind = op["type"]
        if kind in IRREVERSIBLE:
            raise MigrationError(
                f"cannot rollback version {version}: missing rollback_operations for {kind}")
        if kind in ("drop_foreign_key", "drop_check_constraint", "drop_index") and \
                not _has_definition(op):
            raise MigrationError(
                f"cannot rollback version {version}: missing rollback_operations for {kind} "
                f"(original definition was not recorded)")


_DEFINING_OPS = {
    "drop_index": "create_index",
    "drop_foreign_key": "add_foreign_key",
    "drop_check_constraint": "add_check_constraint",
}


def _stored_ops(value):
    if isinstance(value, dict):
        value = value.get("operations", [])
    return value if isinstance(value, list) else []


def resolve_definitions(ops, earlier):
    """Fill in missing definitions of dropped objects from the operations that
    created them (earlier operations of the same migration, then earlier
    migrations recorded in _migrations). `earlier` is in application order."""
    resolved = []
    for i, op in enumerate(ops):
        if isinstance(op, dict) and op.get("type") in _DEFINING_OPS and \
                not _has_definition(op):
            creator_type = _DEFINING_OPS[op["type"]]
            candidates = list(earlier) + [o for o in ops[:i]]
            for prev in reversed(candidates):
                if not isinstance(prev, dict) or prev.get("type") != creator_type or \
                        prev.get("name") != op.get("name"):
                    continue
                if op["type"] != "drop_index" and op.get("table") is not None and \
                        prev.get("table") != op.get("table"):
                    continue
                defn = {k: v for k, v in prev.items() if k != "type"}
                op = dict(op)
                orig = dict(op.get("original_definition") or {}) \
                    if isinstance(op.get("original_definition"), dict) else {}
                for k, v in defn.items():
                    orig.setdefault(k, v)
                op["original_definition"] = orig
                if op["type"] == "drop_index" and not op.get("table"):
                    op["table"] = defn.get("table")
                break
        resolved.append(op)
    return resolved


def _load_json(text, version):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        raise MigrationError(
            f"cannot rollback version {version}: invalid stored operations metadata")


def rollback_migrations(db_path, to_version=None, count=None):
    import os
    if not os.path.exists(db_path):
        raise MigrationError("no migrations to rollback")
    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as exc:
        raise MigrationError(f"SQL error: {exc}")
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        if not table_exists(conn, MIGRATIONS_TABLE):
            raise MigrationError("no migrations to rollback")
        ensure_migrations_table(conn)
        rows = conn.execute(f"SELECT version, description, operations FROM {MIGRATIONS_TABLE} "
                            "ORDER BY version DESC").fetchall()
        if not rows:
            raise MigrationError("no migrations to rollback")
        if to_version is not None:
            if to_version != 0 and to_version not in {r[0] for r in rows}:
                raise MigrationError(f"version {to_version} not found")
            targets = [r for r in rows if r[0] > to_version]
        else:
            targets = rows[:count]

        explicit = {}
        if table_exists(conn, ROLLBACK_TABLE):
            for v, ops in conn.execute(f"SELECT version, operations FROM {ROLLBACK_TABLE}"):
                explicit[v] = _load_json(ops, v)
        if "rollback_operations" in [r[1] for r in table_columns(conn, MIGRATIONS_TABLE)]:
            for v, ops in conn.execute(f"SELECT version, rollback_operations FROM "
                                       f"{MIGRATIONS_TABLE} WHERE rollback_operations "
                                       "IS NOT NULL"):
                explicit.setdefault(v, _load_json(ops, v))
        plans = []
        for version, description, ops_json in targets:
            ops = _load_json(ops_json or "[]", version)
            rollback_ops = explicit.get(version)
            if isinstance(ops, dict):
                if rollback_ops is None and ops.get("rollback_operations") is not None:
                    rollback_ops = ops["rollback_operations"]
                ops = ops.get("operations", [])
            if not isinstance(ops, list) or \
                    (rollback_ops is not None and not isinstance(rollback_ops, list)):
                raise MigrationError(
                    f"cannot rollback version {version}: invalid stored operations metadata")
            if rollback_ops is None:
                earlier = []
                for v, _d, other_json in reversed(rows):
                    if v >= version:
                        continue
                    try:
                        earlier.extend(_stored_ops(json.loads(other_json or "[]")))
                    except (TypeError, ValueError):
                        continue
                ops = resolve_definitions(ops, earlier)
            rollback_plan(version, ops, rollback_ops)
            plans.append((version, description, ops, rollback_ops))

        events = []
        conn.execute("BEGIN")
        try:
            baseline = Counter()
            for (name,) in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                baseline.update({(name,) + k: n for k, n in fk_violations(conn, name).items()})
            for version, description, ops, rollback_ops in plans:
                events.append({"event": "rollback_started", "version": version,
                               "description": description})
                try:
                    if rollback_ops is not None:
                        for op in rollback_ops:
                            OPERATIONS[op["type"]](conn, op)
                            events.append(operation_event(op, version,
                                                          "operation_rolled_back"))
                    else:
                        for op in reversed(ops):
                            events.append(reverse_operation(conn, op, version))
                except RollbackFailed:
                    raise
                except OperationError as exc:
                    raise RollbackFailed(f"rollback failed: {_failure_detail(exc)}")
                conn.execute(f"DELETE FROM {MIGRATIONS_TABLE} WHERE version = ?", (version,))
                if table_exists(conn, ROLLBACK_TABLE):
                    conn.execute(f"DELETE FROM {ROLLBACK_TABLE} WHERE version = ?", (version,))
                events.append({"event": "rollback_complete", "version": version})
            for (name,) in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                current = Counter({(name,) + k: n
                                   for k, n in fk_violations(conn, name).items()})
                if current - baseline:
                    raise MigrationError("cannot rollback: foreign key constraint violation")
            row = conn.execute(f"SELECT MAX(version) FROM {MIGRATIONS_TABLE}").fetchone()
            final_version = row[0] if row and row[0] is not None else 0
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        for event in events:
            emit(event)
        emit({"event": "rollback_finished",
              "versions_rolled_back": [p[0] for p in plans],
              "final_version": final_version})
    except sqlite3.Error as exc:
        raise MigrationError(f"rollback failed: {exc}")
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise MigrationError(f"rollback failed: invalid stored operation metadata ({exc!r})")
    finally:
        conn.close()


# --------------------------------------------------------------------------- CLI


USAGE = ("usage: python migration_tool.py migrate <migration.json> <database.db> [--migrations-dir <dir>]\n"
         "       python migration_tool.py migrate-all --migrations-dir <dir> <database.db>\n"
         "       python migration_tool.py validate <migration.json> [--migrations-dir <dir>]\n"
         "       python migration_tool.py rollback <database.db> "
         "[--to-version <version>] [--count <n>]")


def _parse_int(value, option):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise MigrationError(f"invalid value for {option}: {value!r}\n{USAGE}")
    return number


def run_rollback(args):
    db_path, to_version, count = None, None, None
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("--to-version", "--count"):
            if i + 1 >= len(args):
                raise MigrationError(f"missing value for {arg}\n{USAGE}")
            number = _parse_int(args[i + 1], arg)
            if arg == "--to-version":
                if number < 0:
                    raise MigrationError(f"invalid value for --to-version: {number}")
                to_version = number
            else:
                if number < 1:
                    raise MigrationError(f"invalid value for --count: {number}")
                count = number
            i += 2
        elif arg.startswith("--"):
            raise MigrationError(f"unknown option {arg}\n{USAGE}")
        elif db_path is None:
            db_path = arg
            i += 1
        else:
            raise MigrationError(f"invalid arguments\n{USAGE}")
    if db_path is None:
        raise MigrationError(f"invalid arguments\n{USAGE}")
    if to_version is not None and count is not None:
        raise MigrationError("--to-version and --count cannot be combined")
    if to_version is None and count is None:
        count = 1
    rollback_migrations(db_path, to_version=to_version, count=count)


# --------------------------------------------------------------------------- dependencies


def _parse_dir_option(args, positional_count):
    """Split args into positionals and an optional --migrations-dir value."""
    positionals, directory = [], None
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--migrations-dir":
            if i + 1 >= len(args) or directory is not None:
                raise MigrationError(f"invalid arguments\n{USAGE}")
            directory = args[i + 1]
            i += 2
        elif arg.startswith("--migrations-dir="):
            directory = arg.split("=", 1)[1]
            i += 1
        else:
            positionals.append(arg)
            i += 1
    if len(positionals) != positional_count:
        raise MigrationError(f"invalid arguments\n{USAGE}")
    return positionals, directory


def load_migration_file(path):
    """Load a migration, reporting any parse/schema problem as an invalid file."""
    try:
        return load_migration(path)
    except MigrationError as exc:
        if isinstance(exc, SchemaError) or "invalid JSON" in str(exc):
            raise MigrationError(f"invalid migration file: {os.path.basename(path)} ({exc})")
        raise


def scan_migrations(directory, announce=False):
    """Return {version: (path, migration)} for every JSON file in the directory."""
    if not os.path.isdir(directory):
        raise MigrationError(f"migrations directory not found: {directory}")
    found = {}
    names = sorted(n for n in os.listdir(directory)
                   if n.lower().endswith(".json") and os.path.isfile(os.path.join(directory, n)))
    for name in names:
        path = os.path.join(directory, name)
        migration = load_migration_file(path)
        version = migration["version"]
        if version in found:
            raise MigrationError(f"duplicate migration version {version}: "
                                 f"{os.path.basename(found[version][0])} and {name}")
        found[version] = (path, migration)
        if announce:
            emit({"event": "migration_discovered", "file": name, "version": version})
    return found


def _deps(migration):
    return list(migration.get("depends_on") or [])


def find_cycle(graph, start_order):
    """DFS with white/gray/black colouring; returns a cycle path or None."""
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {v: WHITE for v in graph}
    stack = []

    def visit(node):
        color[node] = GRAY
        stack.append(node)
        for dep in graph[node]:
            if dep not in graph:
                continue
            if color[dep] == GRAY:
                return stack[stack.index(dep):] + [dep]
            if color[dep] == WHITE:
                cycle = visit(dep)
                if cycle:
                    return cycle
        stack.pop()
        color[node] = BLACK
        return None

    for node in start_order:
        if color.get(node) == WHITE:
            cycle = visit(node)
            if cycle:
                return cycle
    return None


def check_graph(graph, first=None):
    """Validate the dependency graph; returns (kind, message, extra) or None."""
    for version in sorted(graph):
        for dep in graph[version]:
            if dep not in graph:
                return "missing", f"dependency version {dep} not found", {"version": version,
                                                                           "dependency": dep}
    order = sorted(graph)
    if first is not None and first in graph:
        order = [first] + [v for v in order if v != first]
    cycle = find_cycle(graph, order)
    if cycle:
        return ("cycle", f"circular dependency detected: cycle [{', '.join(map(str, cycle))}]",
                {"cycle": cycle})
    for version in sorted(graph):
        for dep in graph[version]:
            if dep >= version:
                return ("future", f"migration version {version} cannot depend on future "
                        f"version {dep}", {"version": version, "dependency": dep})
    return None


def topological_sort(graph):
    """Kahn's algorithm; ties broken by lowest version for determinism."""
    indegree = {v: 0 for v in graph}
    dependents = {v: [] for v in graph}
    for version, deps in graph.items():
        for dep in set(deps):
            indegree[version] += 1
            dependents[dep].append(version)
    ready = [v for v, d in indegree.items() if d == 0]
    heapq.heapify(ready)
    order = []
    while ready:
        node = heapq.heappop(ready)
        order.append(node)
        for nxt in dependents[node]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                heapq.heappush(ready, nxt)
    if len(order) != len(graph):
        raise MigrationError("dependency resolution failed: conflicting requirements")
    return order


def _applied_versions(db_path):
    if not os.path.exists(db_path):
        return set()
    try:
        conn = sqlite3.connect(db_path)
        try:
            if not table_exists(conn, MIGRATIONS_TABLE):
                return set()
            return {r[0] for r in conn.execute(f"SELECT version FROM {MIGRATIONS_TABLE}")}
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise MigrationError(f"SQL error: {exc}")


def run_migrate_all(args):
    (db_path,), directory = _parse_dir_option(args, 1)
    if directory is None:
        raise MigrationError(f"--migrations-dir is required\n{USAGE}")
    emit({"event": "scan_started", "directory": directory})
    found = scan_migrations(directory, announce=True)
    emit({"event": "scan_complete", "migrations_found": len(found)})
    emit({"event": "dependency_resolution_started"})
    graph = {v: _deps(m) for v, (_, m) in found.items()}
    problem = check_graph(graph)
    if problem:
        kind, message, extra = problem
        if kind == "cycle":
            emit({"event": "circular_dependency_detected", "cycle": extra["cycle"],
                  "status": "error"})
        raise MigrationError(message)
    order = topological_sort(graph)
    emit({"event": "dependency_resolved", "order": order})

    applied_before = _applied_versions(db_path)
    applied = skipped = 0
    for version in order:
        if version in applied_before:
            skipped += 1
            emit({"event": "migration_skipped", "version": version, "reason": "already_applied"})
            continue
        if apply_migration(found[version][1], db_path, announce=True):
            applied += 1
        else:
            skipped += 1
    final = _applied_versions(db_path)
    emit({"event": "batch_complete", "migrations_applied": applied,
          "migrations_skipped": skipped, "final_version": max(final) if final else 0})


def run_migrate_with_deps(args):
    """Apply one migration after its (transitive) dependencies from a directory."""
    (path, db_path), directory = _parse_dir_option(args, 2)
    if directory is None:
        raise MigrationError(f"invalid arguments\n{USAGE}")
    migration = load_migration_file(path)
    version = migration["version"]
    found = scan_migrations(directory)
    found[version] = (path, migration)
    graph = {v: _deps(m) for v, (_, m) in found.items()}
    emit({"event": "dependency_resolution_started"})
    problem = check_graph(graph, first=version)
    if problem:
        kind, message, extra = problem
        if kind == "cycle":
            emit({"event": "circular_dependency_detected", "cycle": extra["cycle"],
                  "status": "error"})
        raise MigrationError(message)
    needed, stack = set(), [version]
    while stack:
        node = stack.pop()
        if node in needed:
            continue
        needed.add(node)
        stack.extend(graph[node])
    order = [v for v in topological_sort(graph) if v in needed]
    emit({"event": "dependency_resolved", "order": order})
    applied_before = _applied_versions(db_path)
    for v in order:
        if v in applied_before:
            if v == version:
                apply_migration(found[v][1], db_path, announce=True, report_deps=True)
            else:
                emit({"event": "migration_skipped", "version": v,
                      "reason": "already_applied"})
            continue
        apply_migration(found[v][1], db_path, announce=True, report_deps=(v == version))


def run_validate(args):
    (path,), directory = _parse_dir_option(args, 1)
    emit({"event": "validation_started", "migration_file": os.path.basename(path)})
    migration = load_migration_file(path)
    version = migration["version"]
    deps = _deps(migration)

    def invalid(message):
        emit({"event": "validation_complete", "version": version, "status": "invalid"})
        sys.stderr.write(f"Error: {message}\n")
        return 1

    if directory is None:
        if deps:
            emit({"event": "dependency_check", "version": version, "depends_on": deps,
                  "status": "warning",
                  "message": "cannot verify dependencies without --migrations-dir"})
        if version in deps:
            return invalid(f"circular dependency detected: cycle [{version}, {version}]")
        emit({"event": "validation_complete", "version": version, "status": "valid"})
        return 0

    found = scan_migrations(directory)
    # The validated file takes the place of the directory entry with the same
    # version (typically the same migration, possibly a copy of it).
    found[version] = (path, migration)
    graph = {v: _deps(m) for v, (_, m) in found.items()}

    if deps:
        missing = [d for d in deps if d not in graph]
        if missing:
            emit({"event": "dependency_check", "version": version, "depends_on": deps,
                  "status": "error", "missing": missing})
            return invalid(f"dependency version {missing[0]} not found")
        emit({"event": "dependency_check", "version": version, "depends_on": deps,
              "status": "ok"})

    problem = check_graph(graph, first=version)
    if problem:
        kind, message, extra = problem
        if kind == "cycle":
            emit({"event": "circular_dependency_detected", "cycle": extra["cycle"],
                  "status": "error"})
        elif kind == "future":
            emit({"event": "future_dependency_detected", "version": extra["version"],
                  "dependency": extra["dependency"], "status": "error"})
        else:
            emit({"event": "missing_dependency_detected", "version": extra["version"],
                  "dependency": extra["dependency"], "status": "error"})
        return invalid(message)
    emit({"event": "validation_complete", "version": version, "status": "valid"})
    return 0


def main(argv):
    try:
        if len(argv) == 3 and argv[0] == "migrate" and \
                not any(a.startswith("--migrations-dir") for a in argv):
            migration = load_migration(argv[1])
            apply_migration(migration, argv[2], report_deps=True)
        elif argv and argv[0] == "migrate":
            run_migrate_with_deps(argv[1:])
        elif argv and argv[0] == "rollback":
            run_rollback(argv[1:])
        elif argv and argv[0] == "migrate-all":
            run_migrate_all(argv[1:])
        elif argv and argv[0] == "validate":
            return run_validate(argv[1:])
        else:
            sys.stderr.write(f"Error: invalid arguments\n{USAGE}\n")
            return 1
    except MigrationError as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
