#!/usr/bin/env python3
"""Database migration tool for SQLite (checkpoint 1: basic schema migrations)."""

import json
import os
import re
import sqlite3
import sys

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
VALID_TYPES = {"INTEGER", "TEXT", "REAL", "BLOB", "TIMESTAMP"}
COLUMN_KEYS = {"name", "type", "primary_key", "auto_increment", "not_null", "unique", "default"}
MIGRATIONS_TABLE = "_migrations"


class SchemaError(Exception):
    pass


class OperationError(Exception):
    pass


def quote_ident(name):
    return '"' + str(name).replace('"', '""') + '"'


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def fail(msg):
    sys.stdout.flush()
    sys.stderr.write("Error: " + msg + "\n")
    sys.stderr.flush()
    sys.exit(1)


# --------------------------------------------------------------------------
# Schema validation
# --------------------------------------------------------------------------

def _require(obj, key, where):
    if key not in obj:
        if where:
            raise SchemaError("missing required field '%s' in %s" % (key, where))
        raise SchemaError("missing required field '%s'" % key)
    return obj[key]


def _validate_identifier(value, what, where):
    if not isinstance(value, str):
        raise SchemaError("%s in %s must be a string" % (what, where))
    if not IDENT_RE.match(value):
        raise SchemaError("invalid %s '%s' in %s" % (what, value, where))


def validate_column(col, where):
    if not isinstance(col, dict):
        raise SchemaError("column definition in %s must be an object" % where)
    name = _require(col, "name", where)
    _validate_identifier(name, "column name", where)
    cwhere = "column '%s' of %s" % (name, where)
    ctype = _require(col, "type", cwhere)
    if not isinstance(ctype, str) or ctype.upper() not in VALID_TYPES:
        raise SchemaError("invalid type %s for %s (expected one of %s)"
                          % (json.dumps(ctype), cwhere, ", ".join(sorted(VALID_TYPES))))
    for flag in ("primary_key", "auto_increment", "not_null", "unique"):
        if flag in col and not isinstance(col[flag], bool):
            raise SchemaError("field '%s' of %s must be a boolean" % (flag, cwhere))
    if "default" in col and col["default"] is not None and not isinstance(col["default"], str):
        raise SchemaError("field 'default' of %s must be a string or null" % cwhere)
    if col.get("auto_increment"):
        if ctype.upper() != "INTEGER" or not col.get("primary_key"):
            raise SchemaError("auto_increment is only allowed on INTEGER primary key columns (%s)" % cwhere)


def validate_operation(op, idx):
    where = "operation %d" % idx
    if not isinstance(op, dict):
        raise SchemaError("%s must be an object" % where)
    otype = _require(op, "type", where)
    if not isinstance(otype, str):
        raise SchemaError("field 'type' in %s must be a string" % where)
    table = _require(op, "table", where)
    _validate_identifier(table, "table name", where)

    if otype == "create_table":
        columns = _require(op, "columns", where)
        if not isinstance(columns, list) or not columns:
            raise SchemaError("field 'columns' in %s must be a non-empty array" % where)
        seen = set()
        pk_count = 0
        for col in columns:
            validate_column(col, where)
            if col["name"] in seen:
                raise SchemaError("duplicate column '%s' in %s" % (col["name"], where))
            seen.add(col["name"])
            if col.get("primary_key"):
                pk_count += 1
        if pk_count > 1:
            raise SchemaError("at most one column may be a primary key in %s" % where)
    elif otype == "add_column":
        col = _require(op, "column", where)
        validate_column(col, where)
    elif otype == "drop_column":
        col = _require(op, "column", where)
        _validate_identifier(col, "column name", where)
    elif otype == "transform_data":
        trs = _require(op, "transformations", where)
        if not isinstance(trs, list) or not trs:
            raise SchemaError("field 'transformations' in %s must be a non-empty array" % where)
        for j, tr in enumerate(trs):
            twhere = "transformation %d of %s" % (j, where)
            if not isinstance(tr, dict):
                raise SchemaError("%s must be an object" % twhere)
            _validate_identifier(_require(tr, "column", twhere), "column name", twhere)
            expr = _require(tr, "expression", twhere)
            if not isinstance(expr, str) or not expr.strip():
                raise SchemaError("field 'expression' in %s must be a non-empty string" % twhere)
            if "type" in tr and (not isinstance(tr["type"], str) or tr["type"].upper() not in VALID_TYPES):
                raise SchemaError("invalid type %s in %s" % (json.dumps(tr["type"]), twhere))
            if "where" in tr and tr["where"] is not None and (
                    not isinstance(tr["where"], str) or not tr["where"].strip()):
                raise SchemaError("field 'where' in %s must be a non-empty string" % twhere)
    elif otype == "migrate_column_data":
        for key in ("from_column", "to_column"):
            _validate_identifier(_require(op, key, where), key.replace("_", " "), where)
        if "default_value" in op:
            _validate_scalar(op["default_value"], "default_value", where)
    elif otype == "backfill_data":
        _validate_identifier(_require(op, "column", where), "column name", where)
        _validate_scalar(_require(op, "value", where), "value", where)
        if "where" in op and op["where"] is not None and (
                not isinstance(op["where"], str) or not op["where"].strip()):
            raise SchemaError("field 'where' in %s must be a non-empty string" % where)
    else:
        raise SchemaError("unknown operation type '%s' in %s" % (otype, where))


def _validate_scalar(value, field, where):
    if value is not None and not isinstance(value, (str, int, float, bool)):
        raise SchemaError("field '%s' in %s must be a string, number, boolean or null" % (field, where))


def validate_migration(data):
    if not isinstance(data, dict):
        raise SchemaError("migration must be a JSON object")
    version = _require(data, "version", None)
    if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
        raise SchemaError("field 'version' must be a positive integer")
    description = _require(data, "description", None)
    if not isinstance(description, str):
        raise SchemaError("field 'description' must be a string")
    operations = _require(data, "operations", None)
    if not isinstance(operations, list):
        raise SchemaError("field 'operations' must be an array")
    for i, op in enumerate(operations):
        validate_operation(op, i)


# --------------------------------------------------------------------------
# SQL helpers
# --------------------------------------------------------------------------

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
        parts.append("DEFAULT " + _default_expr(default))
    return " ".join(parts)


def _default_expr(expr):
    expr = expr.strip()
    # Simple literals / keywords can be used directly; anything else is wrapped
    # in parentheses so arbitrary expressions are accepted by SQLite.
    if re.match(r"^(?:[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|'(?:[^']|'')*'|NULL|TRUE|FALSE|"
                r"CURRENT_TIMESTAMP|CURRENT_DATE|CURRENT_TIME|X'[0-9A-Fa-f]*'|\(.*\))$",
                expr, re.IGNORECASE | re.DOTALL):
        return expr
    return "(" + expr + ")"


def table_exists(conn, table):
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def table_columns(conn, table):
    return conn.execute("PRAGMA table_info(%s)" % quote_ident(table)).fetchall()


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
    cols = ", ".join(column_sql(c) for c in op["columns"])
    conn.execute("CREATE TABLE %s (%s)" % (quote_ident(table), cols))


def op_add_column(conn, op):
    table = op["table"]
    col = op["column"]
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    existing = [r[1] for r in table_columns(conn, table)]
    if col["name"] in existing:
        raise OperationError("column '%s' already exists in table '%s'" % (col["name"], table))
    if col.get("primary_key"):
        raise OperationError("cannot add PRIMARY KEY column '%s' to existing table '%s'"
                             % (col["name"], table))
    if col.get("unique"):
        # SQLite cannot ADD COLUMN with UNIQUE; add column then a unique index.
        plain = dict(col)
        plain["unique"] = False
        conn.execute("ALTER TABLE %s ADD COLUMN %s" % (quote_ident(table), column_sql(plain)))
        idx_name = "uq_%s_%s" % (table, col["name"])
        conn.execute("CREATE UNIQUE INDEX %s ON %s (%s)"
                     % (quote_ident(idx_name), quote_ident(table), quote_ident(col["name"])))
    else:
        conn.execute("ALTER TABLE %s ADD COLUMN %s" % (quote_ident(table), column_sql(col)))


def _unique_columns(conn, table):
    """Return set of column names with single-column UNIQUE constraints."""
    result = set()
    for row in conn.execute("PRAGMA index_list(%s)" % quote_ident(table)).fetchall():
        name, unique, origin = row[1], row[2], row[3]
        if unique and origin == "u":
            info = conn.execute("PRAGMA index_info(%s)" % quote_ident(name)).fetchall()
            if len(info) == 1:
                result.add(info[0][2])
    return result


def _explicit_indexes(conn, table):
    """Return list of (name, sql, [columns]) for user-created indexes."""
    out = []
    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
        (table,),
    ).fetchall()
    for name, sql in rows:
        cols = [r[2] for r in conn.execute("PRAGMA index_info(%s)" % quote_ident(name)).fetchall()]
        out.append((name, sql, cols))
    return out


def op_drop_column(conn, op):
    table = op["table"]
    column = op["column"]
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    info = table_columns(conn, table)
    names = [r[1] for r in info]
    if column not in names:
        raise OperationError("column '%s' does not exist in table '%s'" % (column, table))
    if len(names) == 1:
        raise OperationError("cannot drop column '%s': it is the only column in table '%s'"
                             % (column, table))
    pk_cols = [r[1] for r in info if r[5]]
    if column in pk_cols:
        raise OperationError("cannot drop PRIMARY KEY column '%s' from table '%s'" % (column, table))

    create_sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    has_autoinc = bool(create_sql_row and create_sql_row[0]
                       and re.search(r"\bAUTOINCREMENT\b", create_sql_row[0], re.IGNORECASE))
    uniques = _unique_columns(conn, table)
    indexes = _explicit_indexes(conn, table)

    defs = []
    keep = []
    for cid, name, ctype, notnull, dflt, pk in info:
        if name == column:
            continue
        keep.append(name)
        parts = [quote_ident(name)]
        if ctype:
            parts.append(ctype)
        if pk and len(pk_cols) == 1:
            parts.append("PRIMARY KEY")
            if has_autoinc:
                parts.append("AUTOINCREMENT")
        if notnull:
            parts.append("NOT NULL")
        if name in uniques:
            parts.append("UNIQUE")
        if dflt is not None:
            parts.append("DEFAULT " + _default_expr(dflt))
        defs.append(" ".join(parts))
    if len(pk_cols) > 1:
        defs.append("PRIMARY KEY (%s)" % ", ".join(quote_ident(c) for c in pk_cols))

    tmp = "_tmp_migration_%s" % table
    n = 0
    while table_exists(conn, tmp):
        n += 1
        tmp = "_tmp_migration_%s_%d" % (table, n)

    col_list = ", ".join(quote_ident(c) for c in keep)
    conn.execute("CREATE TABLE %s (%s)" % (quote_ident(tmp), ", ".join(defs)))
    conn.execute("INSERT INTO %s (%s) SELECT %s FROM %s"
                 % (quote_ident(tmp), col_list, col_list, quote_ident(table)))
    conn.execute("DROP TABLE %s" % quote_ident(table))
    conn.execute("ALTER TABLE %s RENAME TO %s" % (quote_ident(tmp), quote_ident(table)))
    for _name, sql, cols in indexes:
        if column not in cols:
            conn.execute(sql)


# --------------------------------------------------------------------------
# Data migration operations
# --------------------------------------------------------------------------

SQL_KEYWORD_VALUES = {"NULL", "TRUE", "FALSE", "CURRENT_TIMESTAMP", "CURRENT_DATE", "CURRENT_TIME"}


def _require_table(conn, table):
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    return {r[1]: r for r in table_columns(conn, table)}


def _require_column(cols, table, column):
    if column not in cols:
        raise OperationError("column '%s' does not exist in table '%s'" % (column, table))
    return cols[column]


def _check_expression(conn, table, expr, what):
    """Make sure the SQL expression compiles against the table."""
    try:
        conn.execute("SELECT (%s) FROM %s LIMIT 0" % (expr, quote_ident(table))).fetchall()
    except sqlite3.Error as e:
        raise OperationError("invalid SQL expression in %s: %s (%s)" % (what, expr, e))


def _check_where(conn, table, where, what):
    try:
        conn.execute("SELECT 1 FROM %s WHERE (%s) LIMIT 0" % (quote_ident(table), where)).fetchall()
    except sqlite3.Error as e:
        raise OperationError("invalid where clause in %s: %s (%s)" % (what, where, e))


def _affinity(decl_type):
    t = (decl_type or "").upper()
    if "INT" in t:
        return "INTEGER"
    if any(k in t for k in ("CHAR", "CLOB", "TEXT")):
        return "TEXT"
    if not t or "BLOB" in t:
        return "BLOB"
    if any(k in t for k in ("REAL", "FLOA", "DOUB")):
        return "REAL"
    return "NUMERIC"


def _check_types(conn, table, column, decl_type):
    """Raise if a numeric column ended up holding non-numeric values."""
    if _affinity(decl_type) not in ("INTEGER", "REAL"):
        return
    bad = conn.execute(
        "SELECT COUNT(*) FROM %s WHERE typeof(%s) IN ('text', 'blob')"
        % (quote_ident(table), quote_ident(column))).fetchone()[0]
    if bad:
        raise OperationError("data type mismatch: %d value(s) in %s column '%s' of table '%s' "
                             "are not numeric" % (bad, decl_type, column, table))


def _run_update(conn, sql, params, table, column):
    try:
        return conn.execute(sql, params).rowcount
    except sqlite3.IntegrityError as e:
        raise OperationError("constraint violation while updating column '%s' of table '%s': %s"
                             % (column, table, e))


def op_transform_data(conn, op):
    table = op["table"]
    cols = _require_table(conn, table)
    total = 0
    for i, tr in enumerate(op["transformations"]):
        column = tr["column"]
        expr = tr["expression"]
        where = tr.get("where")
        what = "transformation %d of column '%s'" % (i, column)
        _check_expression(conn, table, expr, what)
        if where:
            _check_where(conn, table, where, what)
        _require_column(cols, table, column)
        sql = "UPDATE %s SET %s = (%s)" % (quote_ident(table), quote_ident(column), expr)
        if where:
            sql += " WHERE (%s)" % where
        total += _run_update(conn, sql, (), table, column)
        _check_types(conn, table, column, cols[column][2])
    return None


def op_migrate_column_data(conn, op):
    table = op["table"]
    src, dst = op["from_column"], op["to_column"]
    cols = _require_table(conn, table)
    _require_column(cols, table, src)
    dst_info = _require_column(cols, table, dst)
    default = op.get("default_value")
    if default is None:
        sql = "UPDATE %s SET %s = %s" % (quote_ident(table), quote_ident(dst), quote_ident(src))
        params = ()
    else:
        # Like backfill values, a string default may be an SQL literal or
        # expression (e.g. "'unknown'"); anything that does not compile as
        # SQL is used verbatim as a string constant.
        frag, params = _value_sql(default, cols)
        if not params:
            try:
                _check_expression(conn, table, frag, "default value")
            except OperationError:
                frag, params = "?", (default,)
        sql = ("UPDATE %s SET %s = COALESCE(%s, %s)"
               % (quote_ident(table), quote_ident(dst), quote_ident(src), frag))
    rows = _run_update(conn, sql, params, table, dst)
    _check_types(conn, table, dst, dst_info[2])
    return None


def _value_sql(value, cols):
    """Return (sql_fragment, params) for a backfill value."""
    if value is None:
        return "NULL", ()
    if isinstance(value, bool):
        return "?", (int(value),)
    if isinstance(value, (int, float)):
        return "?", (value,)
    stripped = value.strip()
    if not stripped:
        return "?", (value,)
    # A bare word that is neither a column nor an SQL keyword is a plain string constant.
    if IDENT_RE.match(stripped) and stripped not in cols and stripped.upper() not in SQL_KEYWORD_VALUES:
        return "?", (value,)
    return "(%s)" % value, ()


def op_backfill_data(conn, op):
    table = op["table"]
    column = op["column"]
    cols = _require_table(conn, table)
    info = _require_column(cols, table, column)
    frag, params = _value_sql(op["value"], cols)
    if not params:
        _check_expression(conn, table, frag, "backfill value for column '%s'" % column)
    sql = "UPDATE %s SET %s = %s" % (quote_ident(table), quote_ident(column), frag)
    where = op.get("where")
    if where:
        _check_where(conn, table, where, "backfill of column '%s'" % column)
        sql += " WHERE (%s)" % where
    rows = _run_update(conn, sql, params, table, column)
    _check_types(conn, table, column, info[2])
    return None


OPERATIONS = {
    "create_table": op_create_table,
    "add_column": op_add_column,
    "drop_column": op_drop_column,
    "transform_data": op_transform_data,
    "migrate_column_data": op_migrate_column_data,
    "backfill_data": op_backfill_data,
}


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def load_migration(path):
    if not os.path.isfile(path):
        fail("migration file not found: %s" % path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (ValueError, UnicodeDecodeError) as e:
        fail("invalid JSON in migration file: %s: %s" % (path, e))
    except OSError as e:
        fail("cannot read migration file: %s: %s" % (path, e))
    try:
        validate_migration(data)
    except SchemaError as e:
        fail("invalid migration schema: %s" % e)
    return data


def cmd_migrate(migration_path, db_path):
    data = load_migration(migration_path)
    version = data["version"]

    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as e:
        fail("SQL error: %s" % e)

    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        ensure_migrations_table(conn)
        row = conn.execute("SELECT 1 FROM _migrations WHERE version = ?", (version,)).fetchone()
        if row is not None:
            sys.stderr.write("Warning: Migration version %d already applied, skipping\n" % version)
            emit({"event": "migration_skipped", "version": version, "reason": "already_applied"})
            return 0

        events = []
        conn.execute("BEGIN")
        try:
            for op in data["operations"]:
                extra = OPERATIONS[op["type"]](conn, op)
                event = {"event": "operation_applied", "type": op["type"], "table": op["table"]}
                if op["type"] == "add_column":
                    event["column"] = op["column"]["name"]
                elif op["type"] in ("drop_column", "backfill_data"):
                    event["column"] = op["column"]
                elif op["type"] == "migrate_column_data":
                    event["from_column"] = op["from_column"]
                    event["to_column"] = op["to_column"]
                if extra:
                    event.update(extra)
                event["version"] = version
                events.append(event)
            conn.execute("INSERT INTO _migrations (version, description) VALUES (?, ?)",
                         (version, data["description"]))
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        for ev in events:
            emit(ev)
        emit({"event": "migration_complete", "version": version,
              "operations_count": len(data["operations"])})
        return 0
    except OperationError as e:
        fail("invalid operation: %s" % e)
    except sqlite3.Error as e:
        fail("SQL error: %s" % e)
    finally:
        conn.close()


def main(argv):
    if len(argv) < 1:
        fail("usage: migration_tool.py migrate <migration.json> <database.db>")
    cmd = argv[0]
    if cmd == "migrate":
        if len(argv) != 3:
            fail("usage: migration_tool.py migrate <migration.json> <database.db>")
        return cmd_migrate(argv[1], argv[2])
    fail("unknown command: %s" % cmd)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
