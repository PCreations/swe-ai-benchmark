#!/usr/bin/env python3
"""CLI tool that applies JSON-described schema migrations to SQLite databases."""

import json
import re
import sqlite3
import sys

IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SUPPORTED_TYPES = ("INTEGER", "TEXT", "REAL", "BLOB", "TIMESTAMP")
OPERATION_TYPES = (
    "create_table",
    "add_column",
    "drop_column",
    "transform_data",
    "migrate_column_data",
    "backfill_data",
)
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
    table = _require(op, "table", where)
    _check_identifier(table, "table")

    if op_type == "create_table":
        columns = _require(op, "columns", where)
        if not isinstance(columns, list) or not columns:
            raise SchemaError(f"field 'columns' must be a non-empty list in {where}")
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

    uniques = unique_columns(conn, table)
    autoinc = has_autoincrement(conn, table)
    kept = [r for r in info if r[1] != column]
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

    # Explicit indexes not touching the dropped column are recreated afterwards.
    indexes = []
    for name, sql in conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
        (table,),
    ).fetchall():
        idx_cols = [r[2] for r in conn.execute(f"PRAGMA index_info({quote_ident(name)})")]
        if column not in idx_cols and None not in idx_cols:
            indexes.append(sql)

    seq = None
    if autoinc and table_exists(conn, "sqlite_sequence"):
        row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
        seq = row[0] if row else None

    tmp = f"_migration_tmp_{table}"
    suffix = 0
    while table_exists(conn, tmp):
        suffix += 1
        tmp = f"_migration_tmp_{table}_{suffix}"

    col_list = ", ".join(quote_ident(r[1]) for r in kept)
    conn.execute(f"CREATE TABLE {quote_ident(tmp)} ({', '.join(defs)})")
    conn.execute(
        f"INSERT INTO {quote_ident(tmp)} ({col_list}) SELECT {col_list} FROM {quote_ident(table)}"
    )
    conn.execute(f"DROP TABLE {quote_ident(table)}")
    conn.execute(f"ALTER TABLE {quote_ident(tmp)} RENAME TO {quote_ident(table)}")
    for sql in indexes:
        conn.execute(sql)
    if seq is not None:
        conn.execute("DELETE FROM sqlite_sequence WHERE name=?", (table,))
        conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, seq))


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


OPERATIONS = {
    "create_table": op_create_table,
    "add_column": op_add_column,
    "drop_column": op_drop_column,
    "transform_data": op_transform_data,
    "migrate_column_data": op_migrate_column_data,
    "backfill_data": op_backfill_data,
}


# --------------------------------------------------------------------------- driver


def ensure_migrations_table(conn):
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {MIGRATIONS_TABLE} ("
        "version INTEGER PRIMARY KEY, "
        "description TEXT NOT NULL, "
        "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
    )


def apply_migration(migration, db_path):
    version = migration["version"]
    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as exc:
        raise MigrationError(f"SQL error: {exc}")
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        ensure_migrations_table(conn)
        applied = conn.execute(
            f"SELECT 1 FROM {MIGRATIONS_TABLE} WHERE version = ?", (version,)
        ).fetchone()
        if applied:
            sys.stderr.write(f"Warning: Migration version {version} already applied, skipping\n")
            emit({"event": "migration_skipped", "version": version, "reason": "already_applied"})
            return

        events = []
        conn.execute("BEGIN")
        try:
            for op in migration["operations"]:
                OPERATIONS[op["type"]](conn, op)
                event = {"event": "operation_applied", "type": op["type"], "table": op["table"]}
                if op["type"] == "add_column":
                    event["column"] = op["column"]["name"]
                elif op["type"] in ("drop_column", "backfill_data"):
                    event["column"] = op["column"]
                elif op["type"] == "migrate_column_data":
                    event["from_column"] = op["from_column"]
                    event["to_column"] = op["to_column"]
                event["version"] = version
                events.append(event)
            conn.execute(
                f"INSERT INTO {MIGRATIONS_TABLE} (version, description) VALUES (?, ?)",
                (version, migration["description"]),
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


USAGE = "usage: python migration_tool.py migrate <migration.json> <database.db>"


def main(argv):
    if len(argv) != 3 or argv[0] != "migrate":
        sys.stderr.write(f"Error: invalid arguments\n{USAGE}\n")
        return 1
    migration_path, db_path = argv[1], argv[2]
    try:
        migration = load_migration(migration_path)
        apply_migration(migration, db_path)
    except MigrationError as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
