#!/usr/bin/env python3
"""Database migration tool for SQLite.

Usage:
    python migration_tool.py migrate <migration.json> <database.db>
"""
import json
import os
import re
import sqlite3
import sys

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
VALID_TYPES = {"INTEGER", "TEXT", "REAL", "BLOB", "TIMESTAMP"}
COLUMN_KEYS = {"name", "type", "primary_key", "auto_increment", "not_null", "unique", "default"}


class MigrationError(Exception):
    """Error with a fully formatted message (without the 'Error: ' prefix)."""


def schema_error(msg):
    return MigrationError("invalid migration schema: " + msg)


def op_error(msg):
    return MigrationError("invalid operation: " + msg)


def quote_ident(name):
    return '"' + str(name).replace('"', '""') + '"'


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def validate_identifier(value, what):
    if not isinstance(value, str):
        raise schema_error("%s must be a string" % what)
    if not IDENT_RE.match(value):
        raise schema_error("invalid %s: '%s'" % (what, value))


def validate_column(col, where):
    if not isinstance(col, dict):
        raise schema_error("column definition in %s must be an object" % where)
    for field in ("name", "type"):
        if field not in col:
            raise schema_error("missing required field '%s' in column definition" % field)
    validate_identifier(col["name"], "column name")
    ctype = col["type"]
    if not isinstance(ctype, str) or ctype.upper() not in VALID_TYPES:
        raise schema_error("invalid column type for '%s': %r" % (col["name"], ctype))
    for flag in ("primary_key", "auto_increment", "not_null", "unique"):
        if flag in col and not isinstance(col[flag], bool):
            raise schema_error("field '%s' of column '%s' must be a boolean" % (flag, col["name"]))
    default = col.get("default")
    if default is not None and (isinstance(default, bool) or not isinstance(default, (str, int, float))):
        raise schema_error("field 'default' of column '%s' must be a string or null" % col["name"])
    if col.get("auto_increment"):
        if ctype.upper() != "INTEGER" or not col.get("primary_key"):
            raise schema_error(
                "auto_increment is only allowed on INTEGER PRIMARY KEY columns (column '%s')" % col["name"])
    norm = {
        "name": col["name"],
        "type": ctype.upper(),
        "primary_key": bool(col.get("primary_key", False)),
        "auto_increment": bool(col.get("auto_increment", False)),
        "not_null": bool(col.get("not_null", False)),
        "unique": bool(col.get("unique", False)),
        "default": None if default is None else str(default),
    }
    return norm


def validate_operation(op, index):
    where = "operation %d" % index
    if not isinstance(op, dict):
        raise schema_error("%s must be an object" % where)
    if "type" not in op:
        raise schema_error("missing required field 'type' in %s" % where)
    otype = op["type"]
    if "table" not in op:
        raise schema_error("missing required field 'table' in %s" % where)
    validate_identifier(op["table"], "table name")

    if otype == "create_table":
        if "columns" not in op:
            raise schema_error("missing required field 'columns' in %s" % where)
        cols = op["columns"]
        if not isinstance(cols, list) or not cols:
            raise schema_error("field 'columns' in %s must be a non-empty array" % where)
        norm_cols = [validate_column(c, where) for c in cols]
        seen = set()
        for c in norm_cols:
            if c["name"] in seen:
                raise schema_error("duplicate column name '%s' in table '%s'" % (c["name"], op["table"]))
            seen.add(c["name"])
        if sum(1 for c in norm_cols if c["primary_key"]) > 1:
            raise schema_error("at most one column can be a primary key in table '%s'" % op["table"])
        return {"type": otype, "table": op["table"], "columns": norm_cols}
    if otype == "add_column":
        if "column" not in op:
            raise schema_error("missing required field 'column' in %s" % where)
        return {"type": otype, "table": op["table"], "column": validate_column(op["column"], where)}
    if otype == "drop_column":
        if "column" not in op:
            raise schema_error("missing required field 'column' in %s" % where)
        validate_identifier(op["column"], "column name")
        return {"type": otype, "table": op["table"], "column": op["column"]}
    if otype == "transform_data":
        if "transformations" not in op:
            raise schema_error("missing required field 'transformations' in %s" % where)
        trs = op["transformations"]
        if not isinstance(trs, list) or not trs:
            raise schema_error("field 'transformations' in %s must be a non-empty array" % where)
        norm = []
        for tr in trs:
            if not isinstance(tr, dict):
                raise schema_error("transformation in %s must be an object" % where)
            for field in ("column", "expression"):
                if field not in tr:
                    raise schema_error("missing required field '%s' in transformation" % field)
            validate_identifier(tr["column"], "column name")
            if not isinstance(tr["expression"], str) or not tr["expression"].strip():
                raise schema_error("field 'expression' in transformation must be a non-empty string")
            ctype = tr.get("type")
            if ctype is not None and (not isinstance(ctype, str) or ctype.upper() not in VALID_TYPES):
                raise schema_error("invalid column type for '%s': %r" % (tr["column"], ctype))
            norm.append({"column": tr["column"], "expression": tr["expression"],
                         "type": ctype.upper() if ctype else None})
        return {"type": otype, "table": op["table"], "transformations": norm}
    if otype == "migrate_column_data":
        for field in ("from_column", "to_column"):
            if field not in op:
                raise schema_error("missing required field '%s' in %s" % (field, where))
            validate_identifier(op[field], "column name")
        dv = op.get("default_value")
        if dv is not None and not isinstance(dv, (str, int, float)):
            raise schema_error("field 'default_value' in %s must be a scalar or null" % where)
        return {"type": otype, "table": op["table"], "from_column": op["from_column"],
                "to_column": op["to_column"], "default_value": dv}
    if otype == "backfill_data":
        for field in ("column", "value"):
            if field not in op:
                raise schema_error("missing required field '%s' in %s" % (field, where))
        validate_identifier(op["column"], "column name")
        value = op["value"]
        if value is not None and not isinstance(value, (str, int, float)):
            raise schema_error("field 'value' in %s must be a scalar or null" % where)
        cond = op.get("where")
        if cond is not None and (not isinstance(cond, str) or not cond.strip()):
            raise schema_error("field 'where' in %s must be a non-empty string" % where)
        return {"type": otype, "table": op["table"], "column": op["column"],
                "value": value, "where": cond}
    raise schema_error("unknown operation type %r in %s" % (otype, where))


def validate_migration(data):
    if not isinstance(data, dict):
        raise schema_error("migration must be a JSON object")
    for field in ("version", "description", "operations"):
        if field not in data:
            raise schema_error("missing required field '%s'" % field)
    version = data["version"]
    if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
        raise schema_error("field 'version' must be a positive integer")
    if not isinstance(data["description"], str):
        raise schema_error("field 'description' must be a string")
    ops = data["operations"]
    if not isinstance(ops, list):
        raise schema_error("field 'operations' must be an array")
    norm_ops = [validate_operation(op, i) for i, op in enumerate(ops)]
    return {"version": version, "description": data["description"], "operations": norm_ops}


def load_migration(path):
    if not os.path.isfile(path):
        raise MigrationError("migration file not found: %s" % path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise MigrationError("invalid JSON in migration file: %s" % e)
    except (OSError, UnicodeDecodeError) as e:
        raise MigrationError("cannot read migration file: %s" % e)
    return validate_migration(data)


# ---------------------------------------------------------------------------
# SQL generation / introspection
# ---------------------------------------------------------------------------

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
        parts.append("DEFAULT " + col["default"])
    return " ".join(parts)


def create_table_sql(table, columns):
    return "CREATE TABLE %s (%s)" % (quote_ident(table), ", ".join(column_sql(c) for c in columns))


def table_exists(conn, table):
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    return row is not None


def get_columns(conn, table):
    """Reconstruct column definitions of an existing table."""
    info = conn.execute("PRAGMA table_info(%s)" % quote_ident(table)).fetchall()
    sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    table_sql = (sql_row[0] or "") if sql_row else ""
    has_autoinc = "AUTOINCREMENT" in table_sql.upper()
    pk_count = sum(1 for r in info if r[5])

    unique_cols = set()
    for idx in conn.execute("PRAGMA index_list(%s)" % quote_ident(table)).fetchall():
        # columns: seq, name, unique, origin, partial
        unique, origin = idx[2], (idx[3] if len(idx) > 3 else "u")
        if unique and origin == "u":
            idx_cols = conn.execute("PRAGMA index_info(%s)" % quote_ident(idx[1])).fetchall()
            if len(idx_cols) == 1:
                unique_cols.add(idx_cols[0][2])

    cols = []
    for cid, name, ctype, notnull, dflt, pk in info:
        is_pk = bool(pk) and pk_count == 1
        cols.append({
            "name": name,
            "type": ctype,
            "primary_key": is_pk,
            "auto_increment": is_pk and has_autoinc and (ctype or "").upper() == "INTEGER",
            "not_null": bool(notnull),
            "unique": name in unique_cols,
            "default": dflt,
            "pk_seq": pk,
        })
    return cols


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------

def op_create_table(conn, op):
    if table_exists(conn, op["table"]):
        raise op_error("table '%s' already exists" % op["table"])
    conn.execute(create_table_sql(op["table"], op["columns"]))


def op_add_column(conn, op):
    table, col = op["table"], op["column"]
    if not table_exists(conn, table):
        raise MigrationError("SQL error: no such table: %s" % table)
    existing = [c["name"] for c in get_columns(conn, table)]
    if col["name"] in existing:
        raise op_error("column '%s' already exists in table '%s'" % (col["name"], table))
    if col["primary_key"] and any(c["primary_key"] for c in get_columns(conn, table)):
        raise op_error("table '%s' already has a primary key" % table)
    conn.execute("ALTER TABLE %s ADD COLUMN %s" % (quote_ident(table), column_sql(col)))


def op_drop_column(conn, op):
    table, column = op["table"], op["column"]
    if not table_exists(conn, table):
        raise MigrationError("SQL error: no such table: %s" % table)
    cols = get_columns(conn, table)
    names = [c["name"] for c in cols]
    if column not in names:
        raise op_error("column '%s' does not exist in table '%s'" % (column, table))
    if len(cols) == 1:
        raise op_error("cannot drop column '%s': it is the only column in table '%s'" % (column, table))
    target = next(c for c in cols if c["name"] == column)
    if target["pk_seq"]:
        raise op_error("cannot drop primary key column '%s' from table '%s'" % (column, table))

    keep = [c for c in cols if c["name"] != column]
    composite_pk = [c["name"] for c in sorted(keep, key=lambda c: c["pk_seq"]) if c["pk_seq"]]
    composite = len(composite_pk) > 1

    # Remember user-defined indexes that don't reference the dropped column.
    indexes = []
    for name, sql in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
            (table,)).fetchall():
        idx_cols = [r[2] for r in conn.execute("PRAGMA index_info(%s)" % quote_ident(name)).fetchall()]
        if column not in idx_cols:
            indexes.append(sql)

    tmp = "_migration_tmp_" + table
    n = 0
    while table_exists(conn, tmp):
        n += 1
        tmp = "_migration_tmp_%s_%d" % (table, n)

    col_defs = [column_sql(c) for c in keep]
    if composite:
        col_defs.append("PRIMARY KEY (%s)" % ", ".join(quote_ident(c) for c in composite_pk))
    conn.execute("CREATE TABLE %s (%s)" % (quote_ident(tmp), ", ".join(col_defs)))
    col_list = ", ".join(quote_ident(c["name"]) for c in keep)
    conn.execute("INSERT INTO %s (%s) SELECT %s FROM %s"
                 % (quote_ident(tmp), col_list, col_list, quote_ident(table)))
    conn.execute("DROP TABLE %s" % quote_ident(table))
    conn.execute("ALTER TABLE %s RENAME TO %s" % (quote_ident(tmp), quote_ident(table)))
    for sql in indexes:
        conn.execute(sql)


def require_table(conn, table):
    if not table_exists(conn, table):
        raise MigrationError("SQL error: no such table: %s" % table)
    return get_columns(conn, table)


def require_column(cols, table, column):
    for c in cols:
        if c["name"] == column:
            return c
    raise op_error("column '%s' does not exist in table '%s'" % (column, table))


def check_sql_fragment(conn, table, fragment, kind):
    """Verify that an SQL expression / WHERE clause compiles against the table."""
    sql = ("SELECT (%s) FROM %s LIMIT 0" if kind == "expression"
           else "SELECT 1 FROM %s WHERE (%s) LIMIT 0")
    sql = sql % ((fragment, quote_ident(table)) if kind == "expression" else (quote_ident(table), fragment))
    try:
        conn.execute(sql).fetchall()
    except (sqlite3.Error, sqlite3.Warning, ValueError) as e:
        raise op_error("invalid SQL %s '%s': %s" % (kind, fragment, e))


def fragment_is_valid(conn, table, fragment):
    try:
        check_sql_fragment(conn, table, fragment, "expression")
        return True
    except MigrationError:
        return False


NUMERIC_TYPES = {"INTEGER", "REAL"}


def count_text(conn, table, column):
    return conn.execute("SELECT COUNT(*) FROM %s WHERE typeof(%s) IN ('text', 'blob')"
                        % (quote_ident(table), quote_ident(column))).fetchone()[0]


def run_update(conn, table, col, set_sql, params=(), where=None):
    """Execute an UPDATE, detecting data type mismatches for numeric columns."""
    column = col["name"]
    numeric = (col["type"] or "").upper() in NUMERIC_TYPES
    before = count_text(conn, table, column) if numeric else 0
    sql = "UPDATE %s SET %s = %s" % (quote_ident(table), quote_ident(column), set_sql)
    if where:
        sql += " WHERE (%s)" % where
    try:
        cur = conn.execute(sql, params)
    except sqlite3.IntegrityError as e:
        raise MigrationError("data migration failed for column '%s' in table '%s': %s"
                             % (column, table, e))
    except (sqlite3.Error, sqlite3.Warning, ValueError) as e:
        raise MigrationError("SQL error: %s" % e)
    if numeric and count_text(conn, table, column) > before:
        raise MigrationError("data type mismatch: non-%s value written to column '%s' (%s) in table '%s'"
                             % ("numeric", column, col["type"].upper(), table))
    return cur.rowcount


def op_transform_data(conn, op):
    table = op["table"]
    cols = require_table(conn, table)
    total = 0
    for tr in op["transformations"]:
        names = [c["name"] for c in cols]
        if tr["column"] not in names:
            conn.execute("ALTER TABLE %s ADD COLUMN %s%s"
                         % (quote_ident(table), quote_ident(tr["column"]),
                            (" " + tr["type"]) if tr["type"] else ""))
            cols = get_columns(conn, table)
        col = require_column(cols, table, tr["column"])
        check_sql_fragment(conn, table, tr["expression"], "expression")
        total += run_update(conn, table, col, "(%s)" % tr["expression"])
    return {"rows_affected": total}


def op_migrate_column_data(conn, op):
    table = op["table"]
    cols = require_table(conn, table)
    require_column(cols, table, op["from_column"])
    to_col = require_column(cols, table, op["to_column"])
    src = quote_ident(op["from_column"])
    if op["default_value"] is None:
        n = run_update(conn, table, to_col, src)
    else:
        n = run_update(conn, table, to_col, "COALESCE(%s, ?)" % src, (op["default_value"],))
    return {"rows_affected": n}


def op_backfill_data(conn, op):
    table = op["table"]
    cols = require_table(conn, table)
    col = require_column(cols, table, op["column"])
    if op["where"] is not None:
        check_sql_fragment(conn, table, op["where"], "where clause")
    value = op["value"]
    if isinstance(value, str) and fragment_is_valid(conn, table, value):
        set_sql, params = "(%s)" % value, ()
    else:
        # Non-string constants, or strings that are not valid SQL expressions,
        # are treated as literal values.
        set_sql, params = "?", (value,)
    n = run_update(conn, table, col, set_sql, params, op["where"])
    return {"rows_affected": n}


OPERATIONS = {
    "create_table": op_create_table,
    "add_column": op_add_column,
    "drop_column": op_drop_column,
    "transform_data": op_transform_data,
    "migrate_column_data": op_migrate_column_data,
    "backfill_data": op_backfill_data,
}


# ---------------------------------------------------------------------------
# Main flow
# ---------------------------------------------------------------------------

def emit(event):
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def migrate(migration_path, db_path):
    migration = load_migration(migration_path)
    version = migration["version"]

    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as e:
        raise MigrationError("SQL error: %s" % e)

    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS _migrations ("
            "version INTEGER PRIMARY KEY, "
            "description TEXT NOT NULL, "
            "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)")

        row = conn.execute("SELECT 1 FROM _migrations WHERE version = ?", (version,)).fetchone()
        if row is not None:
            sys.stderr.write("Warning: Migration version %d already applied, skipping\n" % version)
            emit({"event": "migration_skipped", "version": version, "reason": "already_applied"})
            return

        events = []
        conn.execute("BEGIN")
        try:
            for op in migration["operations"]:
                result = OPERATIONS[op["type"]](conn, op) or {}
                ev = {"event": "operation_applied", "type": op["type"], "table": op["table"]}
                if op["type"] == "add_column":
                    ev["column"] = op["column"]["name"]
                elif op["type"] in ("drop_column", "backfill_data"):
                    ev["column"] = op["column"]
                elif op["type"] == "migrate_column_data":
                    ev["from_column"] = op["from_column"]
                    ev["to_column"] = op["to_column"]
                elif op["type"] == "transform_data":
                    ev["columns"] = [t["column"] for t in op["transformations"]]
                ev.update(result)
                ev["version"] = version
                events.append(ev)
            conn.execute("INSERT INTO _migrations (version, description) VALUES (?, ?)",
                         (version, migration["description"]))
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

        for ev in events:
            emit(ev)
        emit({"event": "migration_complete", "version": version,
              "operations_count": len(migration["operations"])})
    except sqlite3.Error as e:
        raise MigrationError("SQL error: %s" % e)
    finally:
        conn.close()


USAGE = "Usage: python migration_tool.py migrate <migration.json> <database.db>"


def main(argv):
    if len(argv) != 3 or argv[0] != "migrate":
        sys.stderr.write("Error: invalid arguments\n%s\n" % USAGE)
        return 1
    try:
        migrate(argv[1], argv[2])
    except MigrationError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
