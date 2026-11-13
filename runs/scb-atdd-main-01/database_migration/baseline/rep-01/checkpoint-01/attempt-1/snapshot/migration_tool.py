#!/usr/bin/env python3
"""Database migration tool for SQLite (checkpoint 1: basic schema migrations)."""

import json
import os
import re
import sqlite3
import sys

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
VALID_TYPES = ("INTEGER", "TEXT", "REAL", "BLOB", "TIMESTAMP")
OPERATION_TYPES = ("create_table", "add_column", "drop_column")
BOOL_FLAGS = ("primary_key", "auto_increment", "not_null", "unique")

# Default expressions that can be emitted without surrounding parentheses.
SIMPLE_DEFAULT_RE = re.compile(
    r"""^(
        [+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?   # numeric literal
      | [+-]?0[xX][0-9A-Fa-f]+                    # hex literal
      | '([^']|'')*'                              # string literal
      | [xX]'[0-9A-Fa-f]*'                        # blob literal
      | NULL|TRUE|FALSE
      | CURRENT_TIMESTAMP|CURRENT_DATE|CURRENT_TIME
    )$""",
    re.IGNORECASE | re.VERBOSE,
)


class MigrationError(Exception):
    pass


class SchemaError(MigrationError):
    def __str__(self):
        return "invalid migration schema: " + self.args[0]


class OperationError(MigrationError):
    def __str__(self):
        return "invalid operation: " + self.args[0]


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def warn(msg):
    sys.stderr.write("Warning: " + msg + "\n")
    sys.stderr.flush()


def fail(msg):
    sys.stderr.write("Error: " + msg + "\n")
    sys.stderr.flush()
    sys.exit(1)


def quote_ident(name):
    return '"' + name.replace('"', '""') + '"'


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _require(obj, field, ctx):
    if field not in obj:
        raise SchemaError("missing required field '%s'%s" % (field, ctx))
    return obj[field]


def _validate_identifier(value, what, ctx):
    if not isinstance(value, str):
        raise SchemaError("%s must be a string%s" % (what, ctx))
    if not IDENT_RE.match(value):
        raise SchemaError("invalid %s '%s'%s" % (what, value, ctx))


def validate_column(col, ctx):
    if not isinstance(col, dict):
        raise SchemaError("column definition must be an object%s" % ctx)
    name = _require(col, "name", ctx)
    _validate_identifier(name, "column name", ctx)
    cctx = "%s (column '%s')" % (ctx, name)
    ctype = _require(col, "type", cctx)
    if not isinstance(ctype, str) or ctype.upper() not in VALID_TYPES:
        raise SchemaError("invalid column type %s%s" % (json.dumps(ctype), cctx))
    for flag in BOOL_FLAGS:
        if flag in col and not isinstance(col[flag], bool):
            raise SchemaError("field '%s' must be a boolean%s" % (flag, cctx))
    if "default" in col:
        d = col["default"]
        if d is not None and (isinstance(d, bool) or not isinstance(d, (str, int, float))):
            raise SchemaError("field 'default' must be a string or null%s" % cctx)
        if isinstance(d, str) and d.strip() == "":
            raise SchemaError("field 'default' must not be empty%s" % cctx)
    if col.get("auto_increment"):
        if ctype.upper() != "INTEGER" or not col.get("primary_key"):
            raise SchemaError(
                "auto_increment is only allowed on INTEGER PRIMARY KEY columns%s" % cctx)


def validate_operation(op, idx):
    ctx = " in operation %d" % idx
    if not isinstance(op, dict):
        raise SchemaError("operation must be an object%s" % ctx)
    otype = _require(op, "type", ctx)
    if otype not in OPERATION_TYPES:
        raise SchemaError("unknown operation type %s%s" % (json.dumps(otype), ctx))
    table = _require(op, "table", ctx)
    _validate_identifier(table, "table name", ctx)

    if otype == "create_table":
        columns = _require(op, "columns", ctx)
        if not isinstance(columns, list) or not columns:
            raise SchemaError("field 'columns' must be a non-empty array%s" % ctx)
        seen = set()
        pk_count = 0
        for col in columns:
            validate_column(col, ctx)
            if col["name"] in seen:
                raise SchemaError("duplicate column '%s'%s" % (col["name"], ctx))
            seen.add(col["name"])
            if col.get("primary_key"):
                pk_count += 1
        if pk_count > 1:
            raise SchemaError("at most one column can be a primary key%s" % ctx)
    elif otype == "add_column":
        col = _require(op, "column", ctx)
        validate_column(col, ctx)
    elif otype == "drop_column":
        col = _require(op, "column", ctx)
        _validate_identifier(col, "column name", ctx)


def validate_migration(data):
    if not isinstance(data, dict):
        raise SchemaError("migration must be a JSON object")
    for field in ("version", "description", "operations"):
        _require(data, field, "")
    version = data["version"]
    if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
        raise SchemaError("field 'version' must be a positive integer")
    if not isinstance(data["description"], str):
        raise SchemaError("field 'description' must be a string")
    ops = data["operations"]
    if not isinstance(ops, list):
        raise SchemaError("field 'operations' must be an array")
    for i, op in enumerate(ops):
        validate_operation(op, i)


# ---------------------------------------------------------------------------
# SQL generation
# ---------------------------------------------------------------------------

def format_default(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return repr(value)
    text = value.strip()
    if SIMPLE_DEFAULT_RE.match(text) or (text.startswith("(") and text.endswith(")")):
        return text
    return "(" + text + ")"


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


# ---------------------------------------------------------------------------
# Introspection
# ---------------------------------------------------------------------------

def table_exists(conn, table):
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def table_columns(conn, table):
    return conn.execute("PRAGMA table_info(%s)" % quote_ident(table)).fetchall()


def describe_table(conn, table):
    """Reconstruct column definitions and extra table constraints/indexes."""
    sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    table_sql = (sql_row[0] or "") if sql_row else ""
    has_autoinc = re.search(r"\bAUTOINCREMENT\b", table_sql, re.IGNORECASE) is not None

    info = table_columns(conn, table)
    pk_cols = [r for r in info if r[5] > 0]
    pk_cols.sort(key=lambda r: r[5])

    single_unique = set()
    multi_unique = []
    for idx in conn.execute("PRAGMA index_list(%s)" % quote_ident(table)).fetchall():
        # (seq, name, unique, origin, partial)
        name, origin = idx[1], idx[3] if len(idx) > 3 else "c"
        if origin != "u":
            continue
        cols = [r[2] for r in conn.execute(
            "PRAGMA index_info(%s)" % quote_ident(name)).fetchall()]
        if len(cols) == 1:
            single_unique.add(cols[0])
        else:
            multi_unique.append(cols)

    columns = []
    for cid, name, ctype, notnull, dflt, pk in info:
        col = {
            "name": name,
            "type": ctype or "",
            "not_null": bool(notnull),
            "unique": name in single_unique,
            "default": dflt,
            "primary_key": len(pk_cols) == 1 and pk > 0,
            "auto_increment": len(pk_cols) == 1 and pk > 0 and has_autoinc,
        }
        columns.append(col)

    composite_pk = [r[1] for r in pk_cols] if len(pk_cols) > 1 else None

    indexes = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name=? "
        "AND sql IS NOT NULL", (table,)
    ).fetchall()
    explicit_indexes = []
    for name, sql in indexes:
        cols = [r[2] for r in conn.execute(
            "PRAGMA index_info(%s)" % quote_ident(name)).fetchall()]
        explicit_indexes.append((name, sql, cols))

    return columns, composite_pk, multi_unique, explicit_indexes


def raw_column_sql(col):
    """Column SQL for a column reconstructed from introspection (raw default)."""
    parts = [quote_ident(col["name"])]
    if col["type"]:
        parts.append(col["type"])
    if col["primary_key"]:
        parts.append("PRIMARY KEY")
        if col["auto_increment"]:
            parts.append("AUTOINCREMENT")
    if col["not_null"]:
        parts.append("NOT NULL")
    if col["unique"]:
        parts.append("UNIQUE")
    if col["default"] is not None:
        parts.append("DEFAULT " + col["default"])
    return " ".join(parts)


def rebuild_table(conn, table, drop=None, add=None):
    """Recreate `table`, optionally dropping column `drop` or appending column dict `add`."""
    columns, composite_pk, multi_unique, indexes = describe_table(conn, table)

    kept = [c for c in columns if c["name"] != drop]
    defs = [raw_column_sql(c) for c in kept]
    if add is not None:
        defs.append(column_sql(add))
    if composite_pk and (drop is None or drop not in composite_pk):
        defs.append("PRIMARY KEY (%s)" % ", ".join(quote_ident(c) for c in composite_pk))
    for ucols in multi_unique:
        if drop in ucols:
            continue
        defs.append("UNIQUE (%s)" % ", ".join(quote_ident(c) for c in ucols))

    tmp = "_migration_tmp_" + table
    n = 0
    while table_exists(conn, tmp):
        n += 1
        tmp = "_migration_tmp_%s_%d" % (table, n)

    conn.execute("CREATE TABLE %s (%s)" % (quote_ident(tmp), ", ".join(defs)))
    col_list = ", ".join(quote_ident(c["name"]) for c in kept)
    conn.execute("INSERT INTO %s (%s) SELECT %s FROM %s" % (
        quote_ident(tmp), col_list, col_list, quote_ident(table)))
    conn.execute("DROP TABLE %s" % quote_ident(table))
    conn.execute("ALTER TABLE %s RENAME TO %s" % (quote_ident(tmp), quote_ident(table)))
    for _name, sql, cols in indexes:
        if drop is not None and drop in cols:
            continue
        conn.execute(sql)


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------

def op_create_table(conn, op):
    table = op["table"]
    if table_exists(conn, table):
        raise OperationError("table '%s' already exists" % table)
    defs = ", ".join(column_sql(c) for c in op["columns"])
    conn.execute("CREATE TABLE %s (%s)" % (quote_ident(table), defs))


def op_add_column(conn, op):
    table = op["table"]
    col = op["column"]
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    existing = table_columns(conn, table)
    if any(r[1] == col["name"] for r in existing):
        raise OperationError("column '%s' already exists in table '%s'" % (col["name"], table))
    if col.get("primary_key") and any(r[5] > 0 for r in existing):
        raise OperationError("table '%s' already has a primary key" % table)

    default = col.get("default")
    needs_rebuild = (
        col.get("primary_key")
        or col.get("unique")
        or (col.get("not_null") and default is None)
        or (default is not None and not isinstance(default, (int, float))
            and format_default(default).startswith("("))
        or (isinstance(default, str)
            and default.strip().upper() in ("CURRENT_TIMESTAMP", "CURRENT_DATE", "CURRENT_TIME"))
    )
    if needs_rebuild:
        rebuild_table(conn, table, add=col)
    else:
        conn.execute("ALTER TABLE %s ADD COLUMN %s" % (quote_ident(table), column_sql(col)))


def op_drop_column(conn, op):
    table = op["table"]
    column = op["column"]
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    existing = table_columns(conn, table)
    match = [r for r in existing if r[1] == column]
    if not match:
        raise OperationError("column '%s' does not exist in table '%s'" % (column, table))
    if len(existing) == 1:
        raise OperationError("cannot drop column '%s': it is the only column in table '%s'"
                             % (column, table))
    if match[0][5] > 0:
        raise OperationError("cannot drop column '%s': it is a primary key column" % column)
    rebuild_table(conn, table, drop=column)


OPERATIONS = {
    "create_table": op_create_table,
    "add_column": op_add_column,
    "drop_column": op_drop_column,
}


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

def load_migration(path):
    if not os.path.isfile(path):
        fail("migration file not found: %s" % path)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (ValueError, UnicodeDecodeError) as exc:
        fail("invalid JSON in migration file: %s" % exc)
    except OSError as exc:
        fail("cannot read migration file: %s" % exc)
    try:
        validate_migration(data)
    except MigrationError as exc:
        fail(str(exc))
    return data


def migrate(migration_path, db_path):
    data = load_migration(migration_path)
    version = data["version"]

    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as exc:
        fail("SQL error: %s" % exc)

    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS _migrations ("
            "version INTEGER PRIMARY KEY, "
            "description TEXT NOT NULL, "
            "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
        )
        row = conn.execute("SELECT 1 FROM _migrations WHERE version = ?", (version,)).fetchone()
        if row is not None:
            warn("Migration version %d already applied, skipping" % version)
            emit({"event": "migration_skipped", "version": version, "reason": "already_applied"})
            return 0

        conn.execute("BEGIN")
        try:
            for op in data["operations"]:
                OPERATIONS[op["type"]](conn, op)
                event = {"event": "operation_applied", "type": op["type"], "table": op["table"]}
                if op["type"] == "add_column":
                    event["column"] = op["column"]["name"]
                elif op["type"] == "drop_column":
                    event["column"] = op["column"]
                event["version"] = version
                emit(event)
            conn.execute("INSERT INTO _migrations (version, description) VALUES (?, ?)",
                         (version, data["description"]))
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        emit({"event": "migration_complete", "version": version,
              "operations_count": len(data["operations"])})
        return 0
    except MigrationError as exc:
        fail(str(exc))
    except sqlite3.Error as exc:
        fail("SQL error: %s" % exc)
    finally:
        conn.close()


USAGE = "usage: python migration_tool.py migrate <migration.json> <database.db>"


def main(argv):
    if len(argv) < 1:
        fail(USAGE)
    command = argv[0]
    if command == "migrate":
        if len(argv) != 3:
            fail(USAGE)
        return migrate(argv[1], argv[2])
    fail("unknown command '%s'\n%s" % (command, USAGE))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]) or 0)
