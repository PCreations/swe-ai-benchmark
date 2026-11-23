#!/usr/bin/env python3
"""Database migration tool for SQLite.

Usage:
    python migration_tool.py migrate <migration.json> <database.db>
"""

import argparse
import json
import os
import re
import sqlite3
import sys

IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
VALID_TYPES = ("INTEGER", "TEXT", "REAL", "BLOB", "TIMESTAMP")
OPERATION_TYPES = (
    "create_table", "add_column", "drop_column",
    "transform_data", "migrate_column_data", "backfill_data",
)

# Default expressions that may appear unparenthesised in a column definition.
_LITERAL_DEFAULT_RE = re.compile(
    r"""^(
        [+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?   # numbers
      | [+-]?0[xX][0-9A-Fa-f]+                   # hex integers
      | '([^']|'')*'                             # string literal
      | [xX]'[0-9A-Fa-f]*'                       # blob literal
      | NULL|TRUE|FALSE
      | CURRENT_TIME|CURRENT_DATE|CURRENT_TIMESTAMP
      | \(.*\)                                   # already parenthesised
    )$""",
    re.VERBOSE | re.IGNORECASE | re.DOTALL,
)

MIGRATIONS_TABLE_SQL = (
    "CREATE TABLE IF NOT EXISTS _migrations ("
    "version INTEGER PRIMARY KEY, "
    "description TEXT NOT NULL, "
    "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
)


class MigrationError(Exception):
    """Error reported to the user as 'Error: <message>' with exit code 1."""


class SchemaError(MigrationError):
    def __init__(self, message):
        super().__init__(f"invalid migration schema: {message}")


class OperationError(MigrationError):
    def __init__(self, message):
        super().__init__(f"invalid operation: {message}")


# --------------------------------------------------------------------------- utils


def quote_ident(name):
    return '"' + name.replace('"', '""') + '"'


def format_default(expr):
    expr = expr.strip()
    if _LITERAL_DEFAULT_RE.match(expr):
        return expr
    return f"({expr})"


def emit(event):
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------------- validation


def _require(obj, field, where):
    if field not in obj:
        suffix = f" in {where}" if where else ""
        raise SchemaError(f"missing required field '{field}'{suffix}")
    return obj[field]


def _check_identifier(value, kind, where):
    if not isinstance(value, str) or not IDENTIFIER_RE.match(value):
        raise SchemaError(f"invalid {kind} name {value!r} in {where}")


def _check_bool(col, key, where):
    if key in col and not isinstance(col[key], bool):
        raise SchemaError(f"field '{key}' must be a boolean in {where}")


def _check_expression(value, key, where):
    if not isinstance(value, str) or not value.strip():
        raise SchemaError(f"field '{key}' must be a non-empty string in {where}")


def _check_value(value, key, where):
    if value is not None and not isinstance(value, (str, int, float)):
        raise SchemaError(f"field '{key}' must be a string, number, boolean or null in {where}")


def validate_column(col, where):
    if not isinstance(col, dict):
        raise SchemaError(f"column definition must be an object in {where}")
    _check_identifier(_require(col, "name", where), "column", where)
    col_type = _require(col, "type", where)
    if not isinstance(col_type, str) or col_type.upper() not in VALID_TYPES:
        raise SchemaError(
            f"invalid column type {col_type!r} in {where} "
            f"(expected one of {', '.join(VALID_TYPES)})"
        )
    for key in ("primary_key", "auto_increment", "not_null", "unique"):
        _check_bool(col, key, where)
    default = col.get("default")
    if default is not None and not isinstance(default, str):
        raise SchemaError(f"field 'default' must be a string or null in {where}")
    if col.get("auto_increment"):
        if col_type.upper() != "INTEGER" or not col.get("primary_key"):
            raise SchemaError(
                f"auto_increment is only allowed on INTEGER PRIMARY KEY columns "
                f"(column '{col['name']}' in {where})"
            )


def validate_operation(op, index):
    where = f"operation {index}"
    if not isinstance(op, dict):
        raise SchemaError(f"{where} must be an object")
    op_type = _require(op, "type", where)
    if op_type not in OPERATION_TYPES:
        raise SchemaError(f"unknown operation type {op_type!r} in {where}")
    where = f"operation {index} ({op_type})"
    _check_identifier(_require(op, "table", where), "table", where)

    if op_type == "create_table":
        columns = _require(op, "columns", where)
        if not isinstance(columns, list) or not columns:
            raise SchemaError(f"'columns' must be a non-empty list in {where}")
        names = set()
        for col in columns:
            validate_column(col, where)
            if col["name"] in names:
                raise SchemaError(f"duplicate column '{col['name']}' in {where}")
            names.add(col["name"])
        if sum(1 for c in columns if c.get("primary_key")) > 1:
            raise SchemaError(f"at most one column can be a primary key in {where}")
    elif op_type == "add_column":
        validate_column(_require(op, "column", where), where)
    elif op_type == "drop_column":
        _check_identifier(_require(op, "column", where), "column", where)
    elif op_type == "transform_data":
        transformations = _require(op, "transformations", where)
        if not isinstance(transformations, list) or not transformations:
            raise SchemaError(f"'transformations' must be a non-empty list in {where}")
        for t in transformations:
            if not isinstance(t, dict):
                raise SchemaError(f"each transformation must be an object in {where}")
            _check_identifier(_require(t, "column", where), "column", where)
            _check_expression(_require(t, "expression", where), "expression", where)
    elif op_type == "migrate_column_data":
        _check_identifier(_require(op, "from_column", where), "column", where)
        _check_identifier(_require(op, "to_column", where), "column", where)
        _check_value(op.get("default_value"), "default_value", where)
    elif op_type == "backfill_data":
        _check_identifier(_require(op, "column", where), "column", where)
        _check_value(_require(op, "value", where), "value", where)
        if op.get("where") is not None:
            _check_expression(op["where"], "where", where)


def validate_migration(data):
    if not isinstance(data, dict):
        raise SchemaError("migration must be a JSON object")
    version = _require(data, "version", "")
    description = _require(data, "description", "")
    operations = _require(data, "operations", "")
    if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
        raise SchemaError("'version' must be a positive integer")
    if not isinstance(description, str):
        raise SchemaError("'description' must be a string")
    if not isinstance(operations, list):
        raise SchemaError("'operations' must be a list")
    for i, op in enumerate(operations):
        validate_operation(op, i)


def load_migration(path):
    if not os.path.isfile(path):
        raise MigrationError(f"migration file not found: {path}")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (ValueError, UnicodeDecodeError) as exc:
        raise MigrationError(f"invalid JSON in migration file {path}: {exc}")
    except OSError as exc:
        raise MigrationError(f"cannot read migration file {path}: {exc}")
    validate_migration(data)
    return data


# ------------------------------------------------------------------- SQL building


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
        parts.append("DEFAULT " + format_default(col["default"]))
    return " ".join(parts)


# -------------------------------------------------------------- schema inspection


def table_exists(conn, table):
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return row is not None


def table_columns(conn, table):
    """Return list of dicts describing the table columns, in order."""
    rows = conn.execute(f"PRAGMA table_info({quote_ident(table)})").fetchall()
    return [
        {"cid": r[0], "name": r[1], "type": r[2], "notnull": bool(r[3]),
         "default": r[4], "pk": r[5]}
        for r in rows
    ]


def single_column_unique(conn, table):
    """Names of columns carrying a single-column UNIQUE constraint."""
    result = set()
    for idx in conn.execute(f"PRAGMA index_list({quote_ident(table)})").fetchall():
        # (seq, name, unique, origin, partial)
        if idx[2] and idx[3] == "u":
            cols = conn.execute(f"PRAGMA index_info({quote_ident(idx[1])})").fetchall()
            if len(cols) == 1:
                result.add(cols[0][2])
    return result


def table_has_autoincrement(conn, table):
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return bool(row and row[0] and re.search(r"\bAUTOINCREMENT\b", row[0], re.IGNORECASE))


# --------------------------------------------------------------------- operations


def op_create_table(conn, op):
    table = op["table"]
    if table_exists(conn, table):
        raise OperationError(f"table '{table}' already exists")
    cols = ", ".join(column_sql(c) for c in op["columns"])
    conn.execute(f"CREATE TABLE {quote_ident(table)} ({cols})")
    return {"type": "create_table", "table": table}


def op_add_column(conn, op):
    table = op["table"]
    col = op["column"]
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    existing = {c["name"] for c in table_columns(conn, table)}
    if col["name"] in existing:
        raise OperationError(f"column '{col['name']}' already exists in table '{table}'")
    conn.execute(f"ALTER TABLE {quote_ident(table)} ADD COLUMN {column_sql(col)}")
    return {"type": "add_column", "table": table, "column": col["name"]}


def op_drop_column(conn, op):
    table = op["table"]
    column = op["column"]
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    columns = table_columns(conn, table)
    target = next((c for c in columns if c["name"] == column), None)
    if target is None:
        raise OperationError(f"column '{column}' does not exist in table '{table}'")
    if len(columns) == 1:
        raise OperationError(f"cannot drop the only column '{column}' of table '{table}'")
    if target["pk"]:
        raise OperationError(f"cannot drop PRIMARY KEY column '{column}' of table '{table}'")

    keep = [c for c in columns if c["name"] != column]
    uniques = single_column_unique(conn, table)
    autoinc = table_has_autoincrement(conn, table)
    pk_cols = sorted((c for c in keep if c["pk"]), key=lambda c: c["pk"])

    defs = []
    for c in keep:
        parts = [quote_ident(c["name"])]
        if c["type"]:
            parts.append(c["type"])
        if len(pk_cols) == 1 and c["pk"]:
            parts.append("PRIMARY KEY")
            if autoinc:
                parts.append("AUTOINCREMENT")
        if c["notnull"]:
            parts.append("NOT NULL")
        if c["name"] in uniques:
            parts.append("UNIQUE")
        if c["default"] is not None:
            parts.append("DEFAULT " + format_default(c["default"]))
        defs.append(" ".join(parts))
    if len(pk_cols) > 1:
        defs.append("PRIMARY KEY (" + ", ".join(quote_ident(c["name"]) for c in pk_cols) + ")")

    # Preserve explicit indexes that don't reference the dropped column.
    indexes = []
    for name, sql in conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = ? "
        "AND sql IS NOT NULL",
        (table,),
    ).fetchall():
        idx_cols = {r[2] for r in conn.execute(f"PRAGMA index_info({quote_ident(name)})")}
        if column not in idx_cols:
            indexes.append(sql)

    tmp = f"_migration_tmp_{table}"
    n = 0
    while table_exists(conn, tmp):
        n += 1
        tmp = f"_migration_tmp_{table}_{n}"

    col_list = ", ".join(quote_ident(c["name"]) for c in keep)
    conn.execute(f"CREATE TABLE {quote_ident(tmp)} ({', '.join(defs)})")
    conn.execute(
        f"INSERT INTO {quote_ident(tmp)} ({col_list}) "
        f"SELECT {col_list} FROM {quote_ident(table)}"
    )
    conn.execute(f"DROP TABLE {quote_ident(table)}")
    conn.execute(f"ALTER TABLE {quote_ident(tmp)} RENAME TO {quote_ident(table)}")
    for sql in indexes:
        conn.execute(sql)
    return {"type": "drop_column", "table": table, "column": column}


def _require_table(conn, table):
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    return {c["name"] for c in table_columns(conn, table)}


def _require_column(columns, table, column):
    if column not in columns:
        raise OperationError(f"column '{column}' does not exist in table '{table}'")


def _value_sql(value):
    """A string value is a SQL expression; other JSON scalars are bound literals."""
    if isinstance(value, str):
        return f"({value})", []
    return "?", [value]


def _run_update(conn, sql, params, what):
    try:
        conn.execute(sql, params)
    except sqlite3.IntegrityError as exc:
        raise MigrationError(f"data migration failed ({what}): {exc}")
    except sqlite3.Error as exc:
        raise MigrationError(f"invalid SQL expression in {what}: {exc}")


def op_transform_data(conn, op):
    table = op["table"]
    columns = _require_table(conn, table)
    for t in op["transformations"]:
        column = t["column"]
        _require_column(columns, table, column)
        _run_update(
            conn,
            f"UPDATE {quote_ident(table)} SET {quote_ident(column)} = ({t['expression']})",
            [],
            f"transformation of column '{column}'",
        )
    return {"type": "transform_data", "table": table}


def op_migrate_column_data(conn, op):
    table = op["table"]
    src, dst = op["from_column"], op["to_column"]
    columns = _require_table(conn, table)
    _require_column(columns, table, src)
    _require_column(columns, table, dst)
    default = op.get("default_value")
    if default is None:
        expr, params = quote_ident(src), []
    else:
        # Same convention as backfill_data's value: a string is a SQL
        # expression, other JSON scalars are bound literals.
        default_sql, params = _value_sql(default)
        expr = f"COALESCE({quote_ident(src)}, {default_sql})"
    _run_update(
        conn,
        f"UPDATE {quote_ident(table)} SET {quote_ident(dst)} = {expr}",
        params,
        f"migration from '{src}' to '{dst}'",
    )
    return {"type": "migrate_column_data", "table": table,
            "from_column": src, "to_column": dst}


def op_backfill_data(conn, op):
    table = op["table"]
    column = op["column"]
    columns = _require_table(conn, table)
    _require_column(columns, table, column)
    expr, params = _value_sql(op["value"])
    sql = f"UPDATE {quote_ident(table)} SET {quote_ident(column)} = {expr}"
    if op.get("where") is not None:
        sql += f" WHERE ({op['where']})"
    _run_update(conn, sql, params, f"backfill of column '{column}'")
    return {"type": "backfill_data", "table": table, "column": column}


OPERATIONS = {
    "create_table": op_create_table,
    "add_column": op_add_column,
    "drop_column": op_drop_column,
    "transform_data": op_transform_data,
    "migrate_column_data": op_migrate_column_data,
    "backfill_data": op_backfill_data,
}


# ---------------------------------------------------------------------- migrate


def migrate(migration_path, db_path):
    migration = load_migration(migration_path)
    version = migration["version"]

    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as exc:
        raise MigrationError(f"SQL error: {exc}")

    try:
        try:
            conn.execute("PRAGMA foreign_keys = OFF")
            conn.execute(MIGRATIONS_TABLE_SQL)
            applied = conn.execute(
                "SELECT 1 FROM _migrations WHERE version = ?", (version,)
            ).fetchone()
        except sqlite3.Error as exc:
            raise MigrationError(f"SQL error: {exc}")

        if applied:
            print(f"Warning: Migration version {version} already applied, skipping",
                  file=sys.stderr)
            emit({"event": "migration_skipped", "version": version,
                  "reason": "already_applied"})
            return

        events = []
        try:
            conn.execute("BEGIN")
            for op in migration["operations"]:
                result = OPERATIONS[op["type"]](conn, op)
                event = {"event": "operation_applied", "type": result["type"],
                         "table": result["table"]}
                for key in ("column", "from_column", "to_column"):
                    if key in result:
                        event[key] = result[key]
                event["version"] = version
                events.append(event)
            conn.execute(
                "INSERT INTO _migrations (version, description) VALUES (?, ?)",
                (version, migration["description"]),
            )
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            _rollback(conn)
            raise MigrationError(f"SQL error: {exc}")
        except BaseException:
            _rollback(conn)
            raise

        for event in events:
            emit(event)
        emit({"event": "migration_complete", "version": version,
              "operations_count": len(events)})
    finally:
        conn.close()


def _rollback(conn):
    try:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
    except sqlite3.Error:
        pass


def main(argv=None):
    parser = argparse.ArgumentParser(prog="migration_tool.py",
                                     description="Apply schema migrations to SQLite databases.")
    sub = parser.add_subparsers(dest="command", required=True)
    p_migrate = sub.add_parser("migrate", help="apply a migration file to a database")
    p_migrate.add_argument("migration_file")
    p_migrate.add_argument("database")
    args = parser.parse_args(argv)

    try:
        if args.command == "migrate":
            migrate(args.migration_file, args.database)
    except MigrationError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
