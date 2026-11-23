#!/usr/bin/env python3
"""Database migration tool for SQLite (checkpoint 1: basic schema migrations)."""

import json
import os
import re
import sqlite3
import sys

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
VALID_TYPES = ("INTEGER", "TEXT", "REAL", "BLOB", "TIMESTAMP")
MIGRATIONS_TABLE = "_migrations"


class MigrationError(Exception):
    """Error that should be reported to the user with exit code 1."""


class SchemaError(MigrationError):
    def __init__(self, msg):
        super().__init__("invalid migration schema: " + msg)


class OperationError(MigrationError):
    def __init__(self, msg):
        super().__init__("invalid operation: " + msg)


def quote_ident(name):
    return '"' + str(name).replace('"', '""') + '"'


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _is_bool(v):
    return isinstance(v, bool)


def _require(obj, field, where):
    if field not in obj:
        if where:
            raise SchemaError("missing required field '%s' in %s" % (field, where))
        raise SchemaError("missing required field '%s'" % field)
    return obj[field]


def validate_identifier(name, kind, where):
    if not isinstance(name, str):
        raise SchemaError("%s name must be a string in %s" % (kind, where))
    if not IDENT_RE.match(name):
        raise SchemaError("invalid %s name '%s' in %s" % (kind, name, where))


def validate_column(col, where):
    if not isinstance(col, dict):
        raise SchemaError("column definition must be an object in %s" % where)
    name = _require(col, "name", where)
    validate_identifier(name, "column", where)
    cwhere = "column '%s' of %s" % (name, where)
    ctype = _require(col, "type", cwhere)
    if not isinstance(ctype, str) or ctype.upper() not in VALID_TYPES:
        raise SchemaError(
            "invalid type %s for %s (expected one of %s)"
            % (json.dumps(ctype), cwhere, ", ".join(VALID_TYPES))
        )
    ctype = ctype.upper()
    for flag in ("primary_key", "auto_increment", "not_null", "unique"):
        if flag in col and not _is_bool(col[flag]):
            raise SchemaError("field '%s' must be a boolean for %s" % (flag, cwhere))
    default = col.get("default")
    if default is not None:
        if _is_bool(default) or not isinstance(default, (str, int, float)):
            raise SchemaError("field 'default' must be a string or null for %s" % cwhere)
        default = str(default)
        if default.strip() == "":
            raise SchemaError("field 'default' must not be empty for %s" % cwhere)
    pk = bool(col.get("primary_key", False))
    ai = bool(col.get("auto_increment", False))
    if ai and not (ctype == "INTEGER" and pk):
        raise SchemaError(
            "auto_increment requires an INTEGER primary_key column for %s" % cwhere
        )
    return {
        "name": name,
        "type": ctype,
        "primary_key": pk,
        "auto_increment": ai,
        "not_null": bool(col.get("not_null", False)),
        "unique": bool(col.get("unique", False)),
        "default": default,
    }


def validate_operation(op, index):
    where = "operation %d" % index
    if not isinstance(op, dict):
        raise SchemaError("%s must be an object" % where)
    otype = _require(op, "type", where)
    if not isinstance(otype, str):
        raise SchemaError("field 'type' must be a string in %s" % where)
    table = _require(op, "table", where)
    validate_identifier(table, "table", where)
    where = "operation %d (%s)" % (index, otype)

    if otype == "create_table":
        cols = _require(op, "columns", where)
        if not isinstance(cols, list):
            raise SchemaError("field 'columns' must be an array in %s" % where)
        if not cols:
            raise SchemaError("field 'columns' must not be empty in %s" % where)
        parsed = [validate_column(c, where) for c in cols]
        seen = set()
        for c in parsed:
            if c["name"] in seen:
                raise SchemaError("duplicate column '%s' in %s" % (c["name"], where))
            seen.add(c["name"])
        if sum(1 for c in parsed if c["primary_key"]) > 1:
            raise SchemaError("at most one column can be primary_key in %s" % where)
        return {"type": otype, "table": table, "columns": parsed}

    if otype == "add_column":
        col = _require(op, "column", where)
        parsed = validate_column(col, where)
        return {"type": otype, "table": table, "column": parsed}

    if otype == "drop_column":
        col = _require(op, "column", where)
        validate_identifier(col, "column", where)
        return {"type": otype, "table": table, "column": col}

    if otype == "transform_data":
        trs = _require(op, "transformations", where)
        if not isinstance(trs, list):
            raise SchemaError("field 'transformations' must be an array in %s" % where)
        if not trs:
            raise SchemaError("field 'transformations' must not be empty in %s" % where)
        parsed = []
        for i, t in enumerate(trs):
            twhere = "transformation %d of %s" % (i, where)
            if not isinstance(t, dict):
                raise SchemaError("%s must be an object" % twhere)
            col = _require(t, "column", twhere)
            validate_identifier(col, "column", twhere)
            expr = _require(t, "expression", twhere)
            if not isinstance(expr, str) or not expr.strip():
                raise SchemaError(
                    "field 'expression' must be a non-empty string in %s" % twhere)
            ctype = t.get("type")
            if ctype is not None:
                if not isinstance(ctype, str) or ctype.upper() not in VALID_TYPES:
                    raise SchemaError(
                        "invalid type %s for %s (expected one of %s)"
                        % (json.dumps(ctype), twhere, ", ".join(VALID_TYPES))
                    )
                ctype = ctype.upper()
            parsed.append({"column": col, "expression": expr, "type": ctype})
        return {"type": otype, "table": table, "transformations": parsed}

    if otype == "migrate_column_data":
        src = _require(op, "from_column", where)
        validate_identifier(src, "column", where)
        dst = _require(op, "to_column", where)
        validate_identifier(dst, "column", where)
        default = op.get("default_value")
        if default is not None and not isinstance(default, (str, int, float)):
            raise SchemaError(
                "field 'default_value' must be a scalar or null in %s" % where)
        return {"type": otype, "table": table, "from_column": src,
                "to_column": dst, "default_value": default}

    if otype == "backfill_data":
        col = _require(op, "column", where)
        validate_identifier(col, "column", where)
        value = _require(op, "value", where)
        if value is not None and not isinstance(value, (str, int, float)):
            raise SchemaError("field 'value' must be a scalar or null in %s" % where)
        cond = op.get("where")
        if cond is not None and (not isinstance(cond, str) or not cond.strip()):
            raise SchemaError("field 'where' must be a non-empty string in %s" % where)
        return {"type": otype, "table": table, "column": col,
                "value": value, "where": cond}

    raise SchemaError("unknown operation type '%s' in operation %d" % (otype, index))


def validate_migration(data):
    if not isinstance(data, dict):
        raise SchemaError("migration must be a JSON object")
    version = _require(data, "version", None)
    if _is_bool(version) or not isinstance(version, int) or version <= 0:
        raise SchemaError("field 'version' must be a positive integer")
    description = _require(data, "description", None)
    if not isinstance(description, str):
        raise SchemaError("field 'description' must be a string")
    ops = _require(data, "operations", None)
    if not isinstance(ops, list):
        raise SchemaError("field 'operations' must be an array")
    parsed = [validate_operation(op, i) for i, op in enumerate(ops)]
    return {"version": version, "description": description, "operations": parsed}


# --------------------------------------------------------------------------
# SQL generation
# --------------------------------------------------------------------------

def column_sql(col):
    parts = [quote_ident(col["name"]), col["type"]]
    if col["primary_key"]:
        parts.append("PRIMARY KEY")
        if col["auto_increment"]:
            parts.append("AUTOINCREMENT")
    if col["not_null"]:
        parts.append("NOT NULL")
    if col["unique"]:
        parts.append("UNIQUE")
    if col["default"] is not None:
        d = col["default"]
        # Wrap non-trivial expressions in parentheses so SQLite accepts them.
        if re.match(r"^(-?\d+(\.\d+)?|'([^']|'')*'|[A-Za-z_]+|NULL)$", d.strip(), re.I):
            parts.append("DEFAULT " + d.strip())
        elif d.strip().startswith("("):
            parts.append("DEFAULT " + d.strip())
        else:
            parts.append("DEFAULT (" + d.strip() + ")")
    return " ".join(parts)


def create_table_sql(table, columns):
    return "CREATE TABLE %s (%s)" % (
        quote_ident(table),
        ", ".join(column_sql(c) for c in columns),
    )


# --------------------------------------------------------------------------
# Database helpers
# --------------------------------------------------------------------------

def table_exists(conn, table):
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def table_columns(conn, table):
    return conn.execute("PRAGMA table_info(%s)" % quote_ident(table)).fetchall()


def read_table_schema(conn, table):
    """Reconstruct column definitions of an existing table."""
    info = table_columns(conn, table)
    sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    table_sql = (sql_row[0] or "") if sql_row else ""
    has_autoinc = "AUTOINCREMENT" in table_sql.upper()
    pk_cols = [r for r in info if r[5]]

    unique_cols = set()
    for idx in conn.execute("PRAGMA index_list(%s)" % quote_ident(table)).fetchall():
        # idx: seq, name, unique, origin, partial
        if idx[2] and len(idx) > 3 and idx[3] == "u":
            idx_cols = conn.execute(
                "PRAGMA index_info(%s)" % quote_ident(idx[1])
            ).fetchall()
            if len(idx_cols) == 1:
                unique_cols.add(idx_cols[0][2])

    columns = []
    for cid, name, ctype, notnull, dflt, pk in info:
        is_pk = bool(pk) and len(pk_cols) == 1
        columns.append({
            "name": name,
            "type": ctype or "",
            "primary_key": is_pk,
            "auto_increment": is_pk and has_autoinc and (ctype or "").upper() == "INTEGER",
            "not_null": bool(notnull),
            "unique": name in unique_cols,
            "default": dflt,
        })
    return columns, [r[1] for r in pk_cols]


def ensure_migrations_table(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS _migrations ("
        "version INTEGER PRIMARY KEY, "
        "description TEXT NOT NULL, "
        "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
    )


# --------------------------------------------------------------------------
# Operations
# --------------------------------------------------------------------------

def op_create_table(conn, op):
    table = op["table"]
    if table_exists(conn, table):
        raise OperationError("table '%s' already exists" % table)
    conn.execute(create_table_sql(table, op["columns"]))


def op_add_column(conn, op):
    table = op["table"]
    col = op["column"]
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    existing = [r[1] for r in table_columns(conn, table)]
    if col["name"] in existing:
        raise OperationError(
            "column '%s' already exists in table '%s'" % (col["name"], table)
        )
    if col["primary_key"]:
        raise OperationError(
            "cannot add PRIMARY KEY column '%s' to existing table '%s'"
            % (col["name"], table)
        )
    if col["unique"]:
        # SQLite cannot add a UNIQUE column via ALTER TABLE; add a unique index.
        plain = dict(col, unique=False)
        conn.execute(
            "ALTER TABLE %s ADD COLUMN %s" % (quote_ident(table), column_sql(plain))
        )
        conn.execute(
            "CREATE UNIQUE INDEX %s ON %s (%s)"
            % (
                quote_ident("uq_%s_%s" % (table, col["name"])),
                quote_ident(table),
                quote_ident(col["name"]),
            )
        )
    else:
        conn.execute(
            "ALTER TABLE %s ADD COLUMN %s" % (quote_ident(table), column_sql(col))
        )


def op_drop_column(conn, op):
    table = op["table"]
    column = op["column"]
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    columns, pk_names = read_table_schema(conn, table)
    names = [c["name"] for c in columns]
    if column not in names:
        raise OperationError(
            "column '%s' does not exist in table '%s'" % (column, table)
        )
    if len(columns) == 1:
        raise OperationError(
            "cannot drop column '%s': it is the only column in table '%s'"
            % (column, table)
        )
    if column in pk_names:
        raise OperationError(
            "cannot drop PRIMARY KEY column '%s' from table '%s'" % (column, table)
        )

    # Preserve indexes that do not reference the dropped column.
    kept_indexes = []
    for idx in conn.execute("PRAGMA index_list(%s)" % quote_ident(table)).fetchall():
        origin = idx[3] if len(idx) > 3 else "c"
        if origin != "c":
            continue
        idx_cols = [
            r[2] for r in conn.execute(
                "PRAGMA index_info(%s)" % quote_ident(idx[1])
            ).fetchall()
        ]
        if column in idx_cols or None in idx_cols:
            continue
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (idx[1],)
        ).fetchone()
        if row and row[0]:
            kept_indexes.append(row[0])

    keep = [c for c in columns if c["name"] != column]
    tmp = "_tmp_" + table
    n = 0
    while table_exists(conn, tmp):
        n += 1
        tmp = "_tmp_%s_%d" % (table, n)

    defs = []
    for c in keep:
        parts = [quote_ident(c["name"])]
        if c["type"]:
            parts.append(c["type"])
        if c["primary_key"]:
            parts.append("PRIMARY KEY")
            if c["auto_increment"]:
                parts.append("AUTOINCREMENT")
        if c["not_null"]:
            parts.append("NOT NULL")
        if c["unique"]:
            parts.append("UNIQUE")
        if c["default"] is not None:
            parts.append("DEFAULT " + c["default"])
        defs.append(" ".join(parts))
    conn.execute("CREATE TABLE %s (%s)" % (quote_ident(tmp), ", ".join(defs)))
    col_list = ", ".join(quote_ident(c["name"]) for c in keep)
    conn.execute(
        "INSERT INTO %s (%s) SELECT %s FROM %s"
        % (quote_ident(tmp), col_list, col_list, quote_ident(table))
    )
    conn.execute("DROP TABLE %s" % quote_ident(table))
    conn.execute(
        "ALTER TABLE %s RENAME TO %s" % (quote_ident(tmp), quote_ident(table))
    )
    for sql in kept_indexes:
        conn.execute(sql)


# ---- data migrations ------------------------------------------------------

def _require_table(conn, table):
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)


def _column_types(conn, table):
    return {r[1]: (r[2] or "").upper() for r in table_columns(conn, table)}


def _require_column(cols, table, column):
    if column not in cols:
        raise OperationError(
            "column '%s' does not exist in table '%s'" % (column, table)
        )


def _check_expression(conn, table, expr):
    """Compile an SQL expression against the table without executing it."""
    try:
        conn.execute(
            "SELECT (%s) FROM %s LIMIT 0" % (expr, quote_ident(table))
        ).fetchall()
    except sqlite3.Error as e:
        raise OperationError("invalid SQL expression '%s': %s" % (expr, e))


def _check_where(conn, table, cond):
    if cond is None:
        return
    try:
        conn.execute(
            "SELECT 1 FROM %s WHERE (%s) LIMIT 0" % (quote_ident(table), cond)
        ).fetchall()
    except sqlite3.Error as e:
        raise OperationError("invalid SQL where clause '%s': %s" % (cond, e))


def _check_types(conn, table, column, declared):
    """Detect values that could not be coerced to a numeric declared type."""
    declared = (declared or "").upper()
    if declared in ("INTEGER", "REAL"):
        bad = conn.execute(
            "SELECT %s FROM %s WHERE %s IS NOT NULL "
            "AND typeof(%s) NOT IN ('integer', 'real') LIMIT 1"
            % (quote_ident(column), quote_ident(table), quote_ident(column),
               quote_ident(column))
        ).fetchone()
        if bad is not None:
            val = bad[0] if not isinstance(bad[0], bytes) else "<blob>"
            raise OperationError(
                "data type mismatch: value %s cannot be stored in %s column "
                "'%s' of table '%s'" % (json.dumps(val), declared, column, table)
            )


def _run_update(conn, sql, params=()):
    try:
        return conn.execute(sql, params).rowcount
    except sqlite3.IntegrityError as e:
        raise OperationError("constraint violation: %s" % e)
    except sqlite3.Error as e:
        raise OperationError("data migration failed: %s" % e)


def op_transform_data(conn, op):
    table = op["table"]
    _require_table(conn, table)
    for t in op["transformations"]:
        cols = _column_types(conn, table)
        column = t["column"]
        if column not in cols and t["type"] is None:
            _require_column(cols, table, column)
        if column not in cols:
            conn.execute(
                "ALTER TABLE %s ADD COLUMN %s %s"
                % (quote_ident(table), quote_ident(column), t["type"] or "TEXT")
            )
            cols = _column_types(conn, table)
        _check_expression(conn, table, t["expression"])
        _run_update(
            conn,
            "UPDATE %s SET %s = (%s)"
            % (quote_ident(table), quote_ident(column), t["expression"]),
        )
        _check_types(conn, table, column, cols[column])


def op_migrate_column_data(conn, op):
    table = op["table"]
    _require_table(conn, table)
    cols = _column_types(conn, table)
    src, dst = op["from_column"], op["to_column"]
    _require_column(cols, table, src)
    _require_column(cols, table, dst)
    if op["default_value"] is None:
        _run_update(conn, "UPDATE %s SET %s = %s"
                    % (quote_ident(table), quote_ident(dst), quote_ident(src)))
    else:
        default = op["default_value"]
        use_literal = not isinstance(default, str)
        if not use_literal:
            # Strings are treated like backfill values: a SQL expression
            # (e.g. "'unknown'"), falling back to a literal string constant
            # when the text is not a valid expression (e.g. "unknown").
            try:
                conn.execute(
                    "SELECT (%s) FROM %s LIMIT 0" % (default, quote_ident(table))
                ).fetchall()
            except sqlite3.Error:
                use_literal = True
        base = "UPDATE %s SET %s = COALESCE(%s, " % (
            quote_ident(table), quote_ident(dst), quote_ident(src))
        if use_literal:
            _run_update(conn, base + "?)", (default,))
        else:
            _run_update(conn, base + "(%s))" % default)
    _check_types(conn, table, dst, cols[dst])


def op_backfill_data(conn, op):
    table = op["table"]
    _require_table(conn, table)
    cols = _column_types(conn, table)
    column = op["column"]
    _require_column(cols, table, column)
    cond = op["where"]
    _check_where(conn, table, cond)
    value = op["value"]
    where_sql = (" WHERE (%s)" % cond) if cond is not None else ""
    base = "UPDATE %s SET %s = " % (quote_ident(table), quote_ident(column))
    use_literal = not isinstance(value, str)
    if not use_literal:
        try:
            conn.execute(
                "SELECT (%s) FROM %s LIMIT 0" % (value, quote_ident(table))
            ).fetchall()
        except sqlite3.Error as e:
            # A bare word that is neither a column nor an expression is a
            # literal string constant (e.g. "value": "active").
            if IDENT_RE.match(value.strip()) and "no such column" in str(e):
                use_literal = True
            else:
                raise OperationError("invalid SQL expression '%s': %s" % (value, e))
    if use_literal:
        _run_update(conn, base + "?" + where_sql, (value,))
    else:
        _run_update(conn, base + "(%s)" % value + where_sql)
    _check_types(conn, table, column, cols[column])


OPERATIONS = {
    "create_table": op_create_table,
    "add_column": op_add_column,
    "drop_column": op_drop_column,
    "transform_data": op_transform_data,
    "migrate_column_data": op_migrate_column_data,
    "backfill_data": op_backfill_data,
}


# --------------------------------------------------------------------------
# Main flow
# --------------------------------------------------------------------------

def load_migration(path):
    if not os.path.isfile(path):
        raise MigrationError("migration file not found: %s" % path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        raise MigrationError("cannot read migration file: %s (%s)" % (path, e))
    try:
        data = json.loads(text)
    except ValueError as e:
        raise MigrationError("invalid JSON in migration file %s: %s" % (path, e))
    return validate_migration(data)


def migrate(migration_path, db_path):
    migration = load_migration(migration_path)
    version = migration["version"]

    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as e:
        raise MigrationError("SQL error: %s" % e)

    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        ensure_migrations_table(conn)
        row = conn.execute(
            "SELECT 1 FROM _migrations WHERE version = ?", (version,)
        ).fetchone()
        if row is not None:
            sys.stderr.write(
                "Warning: Migration version %d already applied, skipping\n" % version
            )
            emit({"event": "migration_skipped", "version": version,
                  "reason": "already_applied"})
            return

        conn.execute("BEGIN")
        try:
            for op in migration["operations"]:
                OPERATIONS[op["type"]](conn, op)
                event = {"event": "operation_applied", "type": op["type"],
                         "table": op["table"]}
                if op["type"] == "add_column":
                    event["column"] = op["column"]["name"]
                elif op["type"] in ("drop_column", "backfill_data"):
                    event["column"] = op["column"]
                elif op["type"] == "migrate_column_data":
                    event["from_column"] = op["from_column"]
                    event["to_column"] = op["to_column"]
                event["version"] = version
                emit(event)
            conn.execute(
                "INSERT INTO _migrations (version, description) VALUES (?, ?)",
                (version, migration["description"]),
            )
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        emit({"event": "migration_complete", "version": version,
              "operations_count": len(migration["operations"])})
    except sqlite3.Error as e:
        raise MigrationError("SQL error: %s" % e)
    finally:
        conn.close()


USAGE = "usage: python migration_tool.py migrate <migration.json> <database.db>"


def main(argv):
    if len(argv) < 1 or argv[0] in ("-h", "--help"):
        sys.stderr.write(USAGE + "\n")
        return 1 if len(argv) < 1 else 0
    command = argv[0]
    if command != "migrate":
        sys.stderr.write("Error: unknown command: %s\n%s\n" % (command, USAGE))
        return 1
    if len(argv) != 3:
        sys.stderr.write("Error: migrate requires 2 arguments\n%s\n" % USAGE)
        return 1
    try:
        migrate(argv[1], argv[2])
    except MigrationError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    except sqlite3.Error as e:
        sys.stderr.write("Error: SQL error: %s\n" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
