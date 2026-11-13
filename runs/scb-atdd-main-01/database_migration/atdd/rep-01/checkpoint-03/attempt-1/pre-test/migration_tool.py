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
                   "transform_data", "migrate_column_data", "backfill_data"}
COLUMN_BOOL_FIELDS = ("primary_key", "auto_increment", "not_null", "unique")

MIGRATIONS_DDL = """CREATE TABLE IF NOT EXISTS _migrations (
  version INTEGER PRIMARY KEY,
  description TEXT NOT NULL,
  applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)"""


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


def validate_operation(op, idx):
    where = f"operation {idx}"
    if not isinstance(op, dict):
        raise SchemaError(f"{where} must be an object")
    otype = _require(op, "type", where)
    if otype not in OPERATION_TYPES:
        raise SchemaError(f"unknown operation type {otype!r} in {where}")
    table = _require(op, "table", where)
    validate_identifier(table, "table")
    if otype == "create_table":
        cols = _require(op, "columns", where)
        if not isinstance(cols, list) or not cols:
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


def _require_sql(obj, field, where):
    v = _require(obj, field, where)
    if not isinstance(v, str) or not v.strip():
        raise SchemaError(f"'{field}' must be a non-empty SQL expression string in {where}")
    return v


def validate_migration(data):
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
        validate_operation(op, i)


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


def op_drop_column(con, op):
    table = op["table"]
    name = op["column"]
    if not table_exists(con, table):
        raise OperationError(f"table '{table}' does not exist")
    columns = introspect_columns(con, table)
    names = [c["name"] for c in columns]
    if name not in names:
        raise OperationError(f"column '{name}' does not exist in table '{table}'")
    if len(columns) == 1:
        raise OperationError(f"cannot drop column '{name}': it is the only column in table '{table}'")
    info = {r[1]: r for r in table_columns(con, table)}
    if info[name][5] > 0:
        raise OperationError(f"cannot drop PRIMARY KEY column '{name}' from table '{table}'")

    # Explicitly created indexes (not auto indexes) to recreate afterwards.
    indexes = []
    for idx in con.execute(f"PRAGMA index_list({quote_ident(table)})").fetchall():
        if idx[3] != "c":
            continue
        idx_cols = [r[2] for r in con.execute(f"PRAGMA index_info({quote_ident(idx[1])})").fetchall()]
        if name in idx_cols:
            continue
        if idx[1] == f"uq_{table}_{name}":
            continue
        row = con.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (idx[1],)
        ).fetchone()
        if row and row[0]:
            indexes.append(row[0])

    keep = [c for c in columns if c["name"] != name]
    tmp = f"_tmp_{table}"
    n = 0
    while table_exists(con, tmp):
        n += 1
        tmp = f"_tmp_{table}_{n}"
    col_list = ", ".join(quote_ident(c["name"]) for c in keep)
    con.execute(create_table_sql(tmp, keep))
    con.execute(
        f"INSERT INTO {quote_ident(tmp)} ({col_list}) SELECT {col_list} FROM {quote_ident(table)}"
    )
    con.execute(f"DROP TABLE {quote_ident(table)}")
    con.execute(f"ALTER TABLE {quote_ident(tmp)} RENAME TO {quote_ident(table)}")
    for sql in indexes:
        con.execute(sql)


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
}


# ---------------------------------------------------------------- driver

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

    try:
        con = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as e:
        raise MigrationError(f"SQL error: {e}")
    try:
        con.execute("PRAGMA foreign_keys = OFF")
        con.execute(MIGRATIONS_DDL)
        if con.execute("SELECT 1 FROM _migrations WHERE version=?", (version,)).fetchone():
            print(f"Warning: Migration version {version} already applied, skipping", file=sys.stderr)
            emit({"event": "migration_skipped", "version": version, "reason": "already_applied"})
            return
        con.execute("BEGIN")
        try:
            events = []
            for op in data["operations"]:
                OPERATIONS[op["type"]](con, op)
                ev = {"event": "operation_applied", "type": op["type"], "table": op["table"]}
                if op["type"] == "add_column":
                    ev["column"] = op["column"]["name"]
                elif op["type"] in ("drop_column", "backfill_data"):
                    ev["column"] = op["column"]
                elif op["type"] == "migrate_column_data":
                    ev["from_column"] = op["from_column"]
                    ev["to_column"] = op["to_column"]
                ev["version"] = version
                events.append(ev)
            con.execute(
                "INSERT INTO _migrations (version, description) VALUES (?, ?)",
                (version, data["description"]),
            )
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
    except sqlite3.Error as e:
        raise MigrationError(f"SQL error: {e}")
    finally:
        con.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="SQLite schema migration tool")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("migrate", help="apply a migration file to a database")
    p.add_argument("migration_file")
    p.add_argument("database")
    args = parser.parse_args(argv)

    try:
        if args.command == "migrate":
            migrate(args.migration_file, args.database)
    except MigrationError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
