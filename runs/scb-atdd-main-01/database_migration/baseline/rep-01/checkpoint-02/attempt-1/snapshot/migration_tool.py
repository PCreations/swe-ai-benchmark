#!/usr/bin/env python3
"""Database migration tool for SQLite (checkpoint 1: basic schema migrations)."""

import json
import os
import re
import sqlite3
import sys

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
VALID_TYPES = ("INTEGER", "TEXT", "REAL", "BLOB", "TIMESTAMP")
OPERATION_TYPES = ("create_table", "add_column", "drop_column",
                   "transform_data", "migrate_column_data", "backfill_data")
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
    elif otype == "transform_data":
        trs = _require(op, "transformations", ctx)
        if not isinstance(trs, list) or not trs:
            raise SchemaError("field 'transformations' must be a non-empty array%s" % ctx)
        for tr in trs:
            if not isinstance(tr, dict):
                raise SchemaError("transformation must be an object%s" % ctx)
            _validate_identifier(_require(tr, "column", ctx), "column name", ctx)
            expr = _require(tr, "expression", ctx)
            if not isinstance(expr, str) or not expr.strip():
                raise SchemaError("field 'expression' must be a non-empty string%s" % ctx)
    elif otype == "migrate_column_data":
        _validate_identifier(_require(op, "from_column", ctx), "column name", ctx)
        _validate_identifier(_require(op, "to_column", ctx), "column name", ctx)
        if "default_value" in op:
            d = op["default_value"]
            if d is not None and not isinstance(d, (str, int, float, bool)):
                raise SchemaError("field 'default_value' must be a scalar or null%s" % ctx)
    elif otype == "backfill_data":
        _validate_identifier(_require(op, "column", ctx), "column name", ctx)
        v = _require(op, "value", ctx)
        if v is not None and not isinstance(v, (str, int, float, bool)):
            raise SchemaError("field 'value' must be a scalar or null%s" % ctx)
        if isinstance(v, str) and not v.strip():
            raise SchemaError("field 'value' must not be empty%s" % ctx)
        if op.get("where") is not None:
            if not isinstance(op["where"], str) or not op["where"].strip():
                raise SchemaError("field 'where' must be a non-empty string%s" % ctx)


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


# ---------------------------------------------------------------------------
# Data operations
# ---------------------------------------------------------------------------

def _require_table(conn, table):
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)


def _column_info(conn, table, column):
    for r in table_columns(conn, table):
        if r[1] == column:
            return r
    return None


def _require_column(conn, table, column):
    info = _column_info(conn, table, column)
    if info is None:
        raise OperationError("column '%s' does not exist in table '%s'" % (column, table))
    return info


def _has_extra_statement(sql):
    """True if `sql` contains a ';' outside of string literals / quoted identifiers."""
    quote = None
    for ch in sql.strip().rstrip(";"):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"`[":
            quote = "]" if ch == "[" else ch
        elif ch == ";":
            return True
    return False


def _check_sql(conn, table, fragment, sql, what):
    if _has_extra_statement(fragment):
        raise OperationError("invalid SQL %s '%s': multiple statements not allowed"
                             % (what, fragment))
    try:
        conn.execute(sql).fetchall()
    except (sqlite3.Error, sqlite3.Warning) as exc:
        raise OperationError("invalid SQL %s '%s': %s" % (what, fragment, exc))


def _check_expression(conn, table, expr, what="expression"):
    _check_sql(conn, table, expr,
               "SELECT (%s) FROM %s LIMIT 0" % (expr, quote_ident(table)), what)


def _check_where(conn, table, where):
    if where is not None:
        _check_sql(conn, table, where,
                   "SELECT 1 FROM %s WHERE (%s) LIMIT 0" % (quote_ident(table), where),
                   "where clause")


def _is_numeric_type(decl_type):
    t = (decl_type or "").upper()
    if not t or t == "TIMESTAMP":
        return False
    if "CHAR" in t or "CLOB" in t or "TEXT" in t or "BLOB" in t:
        return False
    return True


def _check_types(conn, table, column, where=None):
    """Raise if values stored in a numeric column could not be converted."""
    info = _column_info(conn, table, column)
    if not _is_numeric_type(info[2]):
        return
    sql = "SELECT %s FROM %s WHERE typeof(%s) IN ('text', 'blob')" % (
        quote_ident(column), quote_ident(table), quote_ident(column))
    if where:
        sql += " AND (%s)" % where
    row = conn.execute(sql + " LIMIT 1").fetchone()
    if row is not None:
        val = row[0] if isinstance(row[0], str) else repr(row[0])
        raise OperationError("data type mismatch: cannot store value %s in %s column '%s'"
                             % (json.dumps(val), info[2], column))


def _run_update(conn, sql, params=()):
    try:
        return conn.execute(sql, params).rowcount
    except sqlite3.IntegrityError as exc:
        raise OperationError("data migration failed: %s" % exc)
    except sqlite3.OperationalError as exc:
        raise OperationError("data migration failed: %s" % exc)


def _sql_param(value):
    return int(value) if isinstance(value, bool) else value


def op_transform_data(conn, op):
    table = op["table"]
    _require_table(conn, table)
    for tr in op["transformations"]:
        column = tr["column"]
        expr = tr["expression"]
        if _column_info(conn, table, column) is None:
            conn.execute("ALTER TABLE %s ADD COLUMN %s"
                         % (quote_ident(table), quote_ident(column)))
        _check_expression(conn, table, expr)
        _run_update(conn, "UPDATE %s SET %s = (%s)"
                    % (quote_ident(table), quote_ident(column), expr))
        _check_types(conn, table, column)


def op_migrate_column_data(conn, op):
    table = op["table"]
    src, dst = op["from_column"], op["to_column"]
    _require_table(conn, table)
    _require_column(conn, table, src)
    _require_column(conn, table, dst)
    default = op.get("default_value")
    if default is None:
        _run_update(conn, "UPDATE %s SET %s = %s"
                    % (quote_ident(table), quote_ident(dst), quote_ident(src)))
    else:
        _run_update(conn, "UPDATE %s SET %s = COALESCE(%s, ?)"
                    % (quote_ident(table), quote_ident(dst), quote_ident(src)),
                    (_sql_param(default),))
    _check_types(conn, table, dst)


def op_backfill_data(conn, op):
    table = op["table"]
    column = op["column"]
    _require_table(conn, table)
    _require_column(conn, table, column)
    where = op.get("where")
    _check_where(conn, table, where)
    value = op["value"]
    qt, qc = quote_ident(table), quote_ident(column)

    if isinstance(value, str):
        text = value.strip()
        is_literal = False
        if IDENT_RE.match(text) and _column_info(conn, table, text) is None:
            # A bare word that is not a column (e.g. "active"): treat it as a
            # literal unless it is valid SQL on its own (NULL, CURRENT_TIMESTAMP...).
            try:
                conn.execute("SELECT (%s) FROM %s LIMIT 0" % (text, qt)).fetchall()
            except (sqlite3.Error, sqlite3.Warning):
                is_literal = True
        if is_literal:
            set_sql, params = "?", (value,)
        else:
            _check_expression(conn, table, value, "value expression")
            set_sql, params = "(%s)" % value, ()
    else:
        set_sql, params = "?", (_sql_param(value),)

    where_sql = (" WHERE (%s)" % where) if where else ""
    # Remember which rows are affected (the update may change the where result).
    rowids = None
    if where:
        try:
            rowids = [r[0] for r in conn.execute(
                "SELECT rowid FROM %s%s" % (qt, where_sql)).fetchall()]
        except sqlite3.Error:
            rowids = None
    _run_update(conn, "UPDATE %s SET %s = %s%s" % (qt, qc, set_sql, where_sql), params)
    if rowids is None:
        _check_types(conn, table, column)
    elif rowids:
        conn.execute("CREATE TEMP TABLE IF NOT EXISTS _migration_rowids (id INTEGER)")
        conn.execute("DELETE FROM temp._migration_rowids")
        conn.executemany("INSERT INTO temp._migration_rowids VALUES (?)",
                         [(r,) for r in rowids])
        try:
            _check_types(conn, table, column,
                         "rowid IN (SELECT id FROM temp._migration_rowids)")
        finally:
            conn.execute("DROP TABLE IF EXISTS temp._migration_rowids")


OPERATIONS = {
    "create_table": op_create_table,
    "add_column": op_add_column,
    "drop_column": op_drop_column,
    "transform_data": op_transform_data,
    "migrate_column_data": op_migrate_column_data,
    "backfill_data": op_backfill_data,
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
                elif op["type"] in ("drop_column", "backfill_data"):
                    event["column"] = op["column"]
                elif op["type"] == "migrate_column_data":
                    event["from_column"] = op["from_column"]
                    event["to_column"] = op["to_column"]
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
