#!/usr/bin/env python3
"""Database migration tool: applies JSON schema migrations to SQLite databases."""

import argparse
import json
import os
import re
import sqlite3
import sys

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
VALID_TYPES = {"INTEGER", "TEXT", "REAL", "BLOB", "TIMESTAMP"}
OPERATION_TYPES = {
    "create_table",
    "add_column",
    "drop_column",
    "transform_data",
    "migrate_column_data",
    "backfill_data",
}

MIGRATIONS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS _migrations (
  version INTEGER PRIMARY KEY,
  description TEXT NOT NULL,
  applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
"""


class MigrationError(Exception):
    """Error with a fully formatted message (without the 'Error: ' prefix)."""


def schema_error(msg):
    return MigrationError(f"invalid migration schema: {msg}")


def op_error(msg):
    return MigrationError(f"invalid operation: {msg}")


def quote_ident(name):
    return '"' + name.replace('"', '""') + '"'


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


# ------------------------------------------------------------------ validation


def _require(obj, field, where):
    if field not in obj:
        suffix = f" in {where}" if where else ""
        raise schema_error(f"missing required field '{field}'{suffix}")
    return obj[field]


def _validate_identifier(value, kind):
    if not isinstance(value, str) or not IDENT_RE.match(value):
        raise schema_error(f"invalid {kind} name: {value!r}")


def _validate_bool(col, field):
    val = col.get(field, False)
    if not isinstance(val, bool):
        raise schema_error(f"field '{field}' of column {col.get('name')!r} must be a boolean")
    return val


def validate_column(col, where):
    if not isinstance(col, dict):
        raise schema_error(f"column definition in {where} must be an object")
    name = _require(col, "name", where + " column")
    _validate_identifier(name, "column")
    ctype = _require(col, "type", f"column '{name}'")
    if not isinstance(ctype, str) or ctype.upper() not in VALID_TYPES:
        raise schema_error(
            f"invalid type {ctype!r} for column '{name}' "
            f"(expected one of {', '.join(sorted(VALID_TYPES))})"
        )
    pk = _validate_bool(col, "primary_key")
    ai = _validate_bool(col, "auto_increment")
    _validate_bool(col, "not_null")
    _validate_bool(col, "unique")
    default = col.get("default")
    if default is not None and not isinstance(default, str):
        raise schema_error(f"default for column '{name}' must be a string SQL expression or null")
    if ai and (ctype.upper() != "INTEGER" or not pk):
        raise schema_error(
            f"auto_increment on column '{name}' requires an INTEGER primary_key column"
        )


def validate_operation(op, index):
    where = f"operation {index}"
    if not isinstance(op, dict):
        raise schema_error(f"{where} must be an object")
    otype = _require(op, "type", where)
    if otype not in OPERATION_TYPES:
        raise schema_error(f"unknown operation type {otype!r} in {where}")
    table = _require(op, "table", where)
    _validate_identifier(table, "table")

    if otype == "create_table":
        columns = _require(op, "columns", where)
        if not isinstance(columns, list) or not columns:
            raise schema_error(f"'columns' in {where} must be a non-empty list")
        seen = set()
        pk_count = 0
        for col in columns:
            validate_column(col, where)
            if col["name"] in seen:
                raise schema_error(f"duplicate column '{col['name']}' in {where}")
            seen.add(col["name"])
            if col.get("primary_key", False):
                pk_count += 1
        if pk_count > 1:
            raise schema_error(f"at most one primary key column allowed in {where}")
    elif otype == "add_column":
        column = _require(op, "column", where)
        validate_column(column, where)
    elif otype == "drop_column":
        column = _require(op, "column", where)
        _validate_identifier(column, "column")
    elif otype == "transform_data":
        transformations = _require(op, "transformations", where)
        if not isinstance(transformations, list) or not transformations:
            raise schema_error(f"'transformations' in {where} must be a non-empty list")
        for j, tr in enumerate(transformations):
            tw = f"transformation {j} of {where}"
            if not isinstance(tr, dict):
                raise schema_error(f"{tw} must be an object")
            _validate_identifier(_require(tr, "column", tw), "column")
            expr = _require(tr, "expression", tw)
            if not isinstance(expr, str) or not expr.strip():
                raise schema_error(f"'expression' in {tw} must be a non-empty string")
    elif otype == "migrate_column_data":
        _validate_identifier(_require(op, "from_column", where), "column")
        _validate_identifier(_require(op, "to_column", where), "column")
        _validate_literal(op.get("default_value"), "default_value", where)
    elif otype == "backfill_data":
        _validate_identifier(_require(op, "column", where), "column")
        value = _require(op, "value", where)
        _validate_literal(value, "value", where)
        if isinstance(value, str) and not value.strip():
            raise schema_error(f"'value' in {where} must not be an empty expression")
        cond = op.get("where")
        if cond is not None and (not isinstance(cond, str) or not cond.strip()):
            raise schema_error(f"'where' in {where} must be a non-empty string")


def _validate_literal(value, field, where):
    if value is not None and not isinstance(value, (str, int, float, bool)):
        raise schema_error(f"'{field}' in {where} must be a string, number, boolean or null")


def validate_migration(data):
    if not isinstance(data, dict):
        raise schema_error("top-level value must be an object")
    for field in ("version", "description", "operations"):
        if field not in data:
            raise schema_error(f"missing required field '{field}'")
    version = data["version"]
    if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
        raise schema_error("'version' must be a positive integer")
    if not isinstance(data["description"], str):
        raise schema_error("'description' must be a string")
    operations = data["operations"]
    if not isinstance(operations, list):
        raise schema_error("'operations' must be a list")
    for i, op in enumerate(operations):
        validate_operation(op, i)


def load_migration(path):
    if not os.path.isfile(path):
        raise MigrationError(f"migration file not found: {path}")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except json.JSONDecodeError as exc:
        raise MigrationError(f"invalid JSON in migration file {path}: {exc}")
    except (OSError, UnicodeDecodeError) as exc:
        raise MigrationError(f"cannot read migration file {path}: {exc}")
    validate_migration(data)
    return data


# ------------------------------------------------------------------ SQL helpers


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
    if col.get("default") is not None:
        parts.append(f"DEFAULT {col['default']}")
    return " ".join(parts)


def table_exists(conn, table):
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def table_columns(conn, table):
    return conn.execute(f"PRAGMA table_info({quote_ident(table)})").fetchall()


def require_table(conn, table):
    if not table_exists(conn, table):
        raise op_error(f"table '{table}' does not exist")


# ------------------------------------------------------------------ operations


def op_create_table(conn, op):
    table = op["table"]
    if table_exists(conn, table):
        raise op_error(f"table '{table}' already exists")
    cols = ", ".join(column_sql(c) for c in op["columns"])
    conn.execute(f"CREATE TABLE {quote_ident(table)} ({cols})")


def op_add_column(conn, op):
    table = op["table"]
    col = op["column"]
    require_table(conn, table)
    existing = {r[1] for r in table_columns(conn, table)}
    if col["name"] in existing:
        raise op_error(f"column '{col['name']}' already exists in table '{table}'")
    conn.execute(f"ALTER TABLE {quote_ident(table)} ADD COLUMN {column_sql(col)}")


def op_drop_column(conn, op):
    table = op["table"]
    column = op["column"]
    require_table(conn, table)
    info = table_columns(conn, table)
    names = [r[1] for r in info]
    if column not in names:
        raise op_error(f"column '{column}' does not exist in table '{table}'")
    if len(names) == 1:
        raise op_error(f"cannot drop column '{column}': it is the only column in table '{table}'")
    target = next(r for r in info if r[1] == column)
    if target[5]:
        raise op_error(f"cannot drop primary key column '{column}' from table '{table}'")

    (table_sql,) = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    autoincrement = bool(table_sql and re.search(r"\bAUTOINCREMENT\b", table_sql, re.I))

    # Single-column UNIQUE constraints and explicitly created indexes.
    unique_cols = set()
    recreate_indexes = []
    for idx in conn.execute(f"PRAGMA index_list({quote_ident(table)})").fetchall():
        idx_name, is_unique, origin = idx[1], idx[2], idx[3]
        idx_cols = [r[2] for r in conn.execute(f"PRAGMA index_info({quote_ident(idx_name)})")]
        if column in idx_cols:
            continue
        if origin == "u" and is_unique:
            if len(idx_cols) == 1:
                unique_cols.add(idx_cols[0])
            else:
                recreate_indexes.append(("unique_constraint", idx_cols))
        elif origin == "c":
            (idx_sql,) = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (idx_name,)
            ).fetchone()
            if idx_sql:
                recreate_indexes.append(("sql", idx_sql))

    pk_cols = sorted((r for r in info if r[5]), key=lambda r: r[5])
    keep = [r for r in info if r[1] != column]
    defs = []
    for _cid, name, ctype, notnull, dflt, pk in keep:
        parts = [quote_ident(name)]
        if ctype:
            parts.append(ctype)
        if pk and len(pk_cols) == 1:
            parts.append("PRIMARY KEY")
            if autoincrement:
                parts.append("AUTOINCREMENT")
        if notnull:
            parts.append("NOT NULL")
        if name in unique_cols:
            parts.append("UNIQUE")
        if dflt is not None:
            parts.append(f"DEFAULT ({dflt})")
        defs.append(" ".join(parts))
    if len(pk_cols) > 1:
        defs.append("PRIMARY KEY (" + ", ".join(quote_ident(r[1]) for r in pk_cols) + ")")
    for kind, payload in recreate_indexes:
        if kind == "unique_constraint":
            defs.append("UNIQUE (" + ", ".join(quote_ident(c) for c in payload) + ")")

    tmp = f"_migration_tmp_{table}"
    n = 0
    while table_exists(conn, tmp):
        n += 1
        tmp = f"_migration_tmp_{table}_{n}"

    col_list = ", ".join(quote_ident(r[1]) for r in keep)
    conn.execute(f"CREATE TABLE {quote_ident(tmp)} ({', '.join(defs)})")
    conn.execute(
        f"INSERT INTO {quote_ident(tmp)} ({col_list}) SELECT {col_list} FROM {quote_ident(table)}"
    )
    conn.execute(f"DROP TABLE {quote_ident(table)}")
    conn.execute(f"ALTER TABLE {quote_ident(tmp)} RENAME TO {quote_ident(table)}")
    for kind, payload in recreate_indexes:
        if kind == "sql":
            conn.execute(payload)


def require_column(conn, table, column):
    if column not in {r[1] for r in table_columns(conn, table)}:
        raise op_error(f"column '{column}' does not exist in table '{table}'")


def _data_error(op, exc):
    return MigrationError(
        f"data migration failed in {op['type']} on table '{op['table']}': {exc}"
    )


def _value_sql(value):
    """Return (sql, params) for a value: strings are SQL expressions,
    JSON numbers/booleans/null are bound as literal values."""
    if isinstance(value, str):
        return f"({value})", ()
    if isinstance(value, bool):
        value = int(value)
    return "?", (value,)


def op_transform_data(conn, op):
    table = op["table"]
    require_table(conn, table)
    for tr in op["transformations"]:
        column = tr["column"]
        if column not in {r[1] for r in table_columns(conn, table)}:
            conn.execute(f"ALTER TABLE {quote_ident(table)} ADD COLUMN {quote_ident(column)}")
        try:
            conn.execute(
                f"UPDATE {quote_ident(table)} SET {quote_ident(column)} = ({tr['expression']})"
            )
        except sqlite3.Error as exc:
            raise _data_error(op, f"invalid expression for column '{column}': {exc}")


def op_migrate_column_data(conn, op):
    table = op["table"]
    src, dst = op["from_column"], op["to_column"]
    require_table(conn, table)
    require_column(conn, table, src)
    require_column(conn, table, dst)
    default = op.get("default_value")
    if isinstance(default, bool):
        default = int(default)
    try:
        if default is None:
            conn.execute(
                f"UPDATE {quote_ident(table)} SET {quote_ident(dst)} = {quote_ident(src)}"
            )
        else:
            conn.execute(
                f"UPDATE {quote_ident(table)} SET {quote_ident(dst)} = "
                f"COALESCE({quote_ident(src)}, ?)",
                (default,),
            )
    except sqlite3.Error as exc:
        raise _data_error(op, exc)


def op_backfill_data(conn, op):
    table = op["table"]
    column = op["column"]
    require_table(conn, table)
    require_column(conn, table, column)
    value_sql, params = _value_sql(op["value"])
    sql = f"UPDATE {quote_ident(table)} SET {quote_ident(column)} = {value_sql}"
    if op.get("where") is not None:
        sql += f" WHERE ({op['where']})"
    try:
        conn.execute(sql, params)
    except sqlite3.Error as exc:
        raise _data_error(op, exc)


OPERATIONS = {
    "create_table": op_create_table,
    "add_column": op_add_column,
    "drop_column": op_drop_column,
    "transform_data": op_transform_data,
    "migrate_column_data": op_migrate_column_data,
    "backfill_data": op_backfill_data,
}


# ------------------------------------------------------------------ driver


def migrate(migration_path, db_path):
    data = load_migration(migration_path)
    version = data["version"]

    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as exc:
        raise MigrationError(f"SQL error: {exc}")

    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute(MIGRATIONS_TABLE_SQL)

        if conn.execute("SELECT 1 FROM _migrations WHERE version=?", (version,)).fetchone():
            sys.stderr.write(f"Warning: Migration version {version} already applied, skipping\n")
            emit({"event": "migration_skipped", "version": version, "reason": "already_applied"})
            return

        events = []
        conn.execute("BEGIN")
        try:
            for op in data["operations"]:
                OPERATIONS[op["type"]](conn, op)
                event = {"event": "operation_applied", "type": op["type"], "table": op["table"]}
                if op["type"] == "add_column":
                    event["column"] = op["column"]["name"]
                elif op["type"] in ("drop_column", "backfill_data"):
                    event["column"] = op["column"]
                elif op["type"] == "migrate_column_data":
                    event["from_column"] = op["from_column"]
                    event["to_column"] = op["to_column"]
                elif op["type"] == "transform_data":
                    event["columns"] = [t["column"] for t in op["transformations"]]
                event["version"] = version
                events.append(event)
            conn.execute(
                "INSERT INTO _migrations (version, description) VALUES (?, ?)",
                (version, data["description"]),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

        for event in events:
            emit(event)
        emit({"event": "migration_complete", "version": version, "operations_count": len(events)})
    except sqlite3.Error as exc:
        raise MigrationError(f"SQL error: {exc}")
    finally:
        conn.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Apply JSON schema migrations to SQLite.")
    sub = parser.add_subparsers(dest="command", required=True)
    p_migrate = sub.add_parser("migrate", help="apply a migration file to a database")
    p_migrate.add_argument("migration_file")
    p_migrate.add_argument("database")
    args = parser.parse_args(argv)

    try:
        if args.command == "migrate":
            migrate(args.migration_file, args.database)
    except MigrationError as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
