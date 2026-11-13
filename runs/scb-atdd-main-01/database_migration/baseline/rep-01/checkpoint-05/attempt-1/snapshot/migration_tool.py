#!/usr/bin/env python3
"""Database migration tool for SQLite.

Supports schema operations, data migrations, foreign keys, indexes and check
constraints.
"""

import heapq
import json
import os
import re
import sqlite3
import sys

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
VALID_TYPES = ("INTEGER", "TEXT", "REAL", "BLOB", "TIMESTAMP")
OPERATION_TYPES = ("create_table", "add_column", "drop_column",
                   "transform_data", "migrate_column_data", "backfill_data",
                   "add_foreign_key", "drop_foreign_key", "create_index", "drop_index",
                   "add_check_constraint", "drop_check_constraint")
CONSTRAINT_OPS = ("add_foreign_key", "drop_foreign_key", "create_index", "drop_index",
                  "add_check_constraint", "drop_check_constraint")
FK_ACTIONS = ("CASCADE", "RESTRICT", "SET NULL", "NO ACTION", "SET DEFAULT")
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


def _validate_ident_list(obj, field, ctx):
    vals = _require(obj, field, ctx)
    if not isinstance(vals, list) or not vals:
        raise SchemaError("field '%s' must be a non-empty array%s" % (field, ctx))
    for v in vals:
        _validate_identifier(v, "column name", ctx)
    if len(set(vals)) != len(vals):
        raise SchemaError("duplicate column in field '%s'%s" % (field, ctx))
    return vals


def validate_operation(op, idx, what="operation"):
    ctx = " in %s %d" % (what, idx)
    if not isinstance(op, dict):
        raise SchemaError("operation must be an object%s" % ctx)
    otype = _require(op, "type", ctx)
    if otype not in OPERATION_TYPES:
        raise SchemaError("unknown operation type %s%s" % (json.dumps(otype), ctx))
    if otype == "drop_index":
        _validate_identifier(_require(op, "name", ctx), "index name", ctx)
        return
    table = _require(op, "table", ctx)
    _validate_identifier(table, "table name", ctx)

    if otype in CONSTRAINT_OPS:
        _validate_identifier(_require(op, "name", ctx), "constraint name"
                             if otype != "create_index" else "index name", ctx)

    if otype == "add_foreign_key":
        cols = _validate_ident_list(op, "columns", ctx)
        refs = _require(op, "references", ctx)
        if not isinstance(refs, dict):
            raise SchemaError("field 'references' must be an object%s" % ctx)
        _validate_identifier(_require(refs, "table", ctx), "table name", ctx)
        rcols = _validate_ident_list(refs, "columns", ctx)
        if len(cols) != len(rcols):
            raise SchemaError(
                "number of columns (%d) does not match number of referenced columns (%d)%s"
                % (len(cols), len(rcols), ctx))
        for field in ("on_delete", "on_update"):
            if op.get(field) is not None:
                v = op[field]
                if not isinstance(v, str) or " ".join(v.upper().split()) not in FK_ACTIONS:
                    raise SchemaError("invalid %s action %s (expected one of %s)%s" % (
                        field, json.dumps(v), ", ".join(FK_ACTIONS), ctx))
    elif otype == "create_index":
        _validate_ident_list(op, "columns", ctx)
        if "unique" in op and not isinstance(op["unique"], bool):
            raise SchemaError("field 'unique' must be a boolean%s" % ctx)
    elif otype == "add_check_constraint":
        expr = _require(op, "expression", ctx)
        if not isinstance(expr, str) or not expr.strip():
            raise SchemaError("field 'expression' must be a non-empty string%s" % ctx)
    elif otype == "create_table":
        columns = _require(op, "columns", ctx)
        if not isinstance(columns, list) or (not columns and not _LENIENT[0]):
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


_LENIENT = [False]


def validate_migration(data, lenient=False):
    _LENIENT[0] = lenient
    try:
        _validate_migration(data)
    finally:
        _LENIENT[0] = False


def _validate_migration(data):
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
    if data.get("rollback_operations") is not None:
        rops = data["rollback_operations"]
        if not isinstance(rops, list):
            raise SchemaError("field 'rollback_operations' must be an array")
        for i, op in enumerate(rops):
            validate_operation(op, i, "rollback operation")
    deps = data.get("depends_on")
    if deps is not None:
        if not isinstance(deps, list):
            raise SchemaError("field 'depends_on' must be an array")
        for d in deps:
            if isinstance(d, bool) or not isinstance(d, int) or d <= 0:
                raise SchemaError("field 'depends_on' must contain positive integer versions")


def get_deps(data):
    out = []
    for d in data.get("depends_on") or []:
        if d not in out:
            out.append(d)
    return out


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


_IDENT_PAT = r'(?:"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]|[A-Za-z_][A-Za-z0-9_$]*)'
FK_ITEM_RE = re.compile(
    r"^\s*(?:CONSTRAINT\s+(%s)\s+)?FOREIGN\s+KEY\s*\(([^)]*)\)\s*REFERENCES\s+(%s)"
    r"\s*(?:\(([^)]*)\))?(.*)$" % (_IDENT_PAT, _IDENT_PAT),
    re.IGNORECASE | re.DOTALL)
CHECK_ITEM_RE = re.compile(
    r"^\s*(?:CONSTRAINT\s+(%s)\s+)?CHECK\s*\((.*)\)\s*$" % _IDENT_PAT,
    re.IGNORECASE | re.DOTALL)
TABLE_CONSTRAINT_START_RE = re.compile(
    r"^\s*(CONSTRAINT|PRIMARY\s+KEY|UNIQUE|CHECK|FOREIGN\s+KEY)\b", re.IGNORECASE)


def unquote_ident(text):
    text = text.strip()
    if len(text) >= 2:
        if text[0] == '"' and text[-1] == '"':
            return text[1:-1].replace('""', '"')
        if (text[0], text[-1]) in (("`", "`"), ("[", "]"), ("'", "'")):
            return text[1:-1]
    return text


def _split_ident_list(text):
    return [unquote_ident(p) for p in split_top_level(text) if p.strip()]


def split_top_level(text):
    """Split on commas that are not inside parentheses or quotes."""
    parts, depth, quote, cur = [], 0, None, []
    for ch in text:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "'\"`[":
            quote = "]" if ch == "[" else ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
    parts.append("".join(cur))
    return parts


def table_body_items(conn, table):
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    sql = (row[0] or "") if row else ""
    # Locate the outermost parenthesised body, skipping quoted identifiers.
    quote, start, depth, end = None, None, 0, None
    for i, ch in enumerate(sql):
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in "'\"`[":
            quote = "]" if ch == "[" else ch
        elif ch == "(":
            if start is None:
                start = i
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0 and start is not None:
                end = i
                break
    if start is None or end is None:
        return []
    return [p.strip() for p in split_top_level(sql[start + 1:end]) if p.strip()]


def table_constraints(conn, table):
    """Return the table-level FOREIGN KEY / CHECK constraints of `table`."""
    result = []
    for item in table_body_items(conn, table):
        if not TABLE_CONSTRAINT_START_RE.match(item):
            continue
        m = FK_ITEM_RE.match(item)
        if m:
            result.append({
                "kind": "fk",
                "name": unquote_ident(m.group(1)) if m.group(1) else None,
                "columns": _split_ident_list(m.group(2)),
                "ref_table": unquote_ident(m.group(3)),
                "ref_columns": _split_ident_list(m.group(4) or ""),
                "sql": item,
            })
            continue
        m = CHECK_ITEM_RE.match(item)
        if m:
            result.append({
                "kind": "check",
                "name": unquote_ident(m.group(1)) if m.group(1) else None,
                "expression": m.group(2),
                "sql": item,
            })
    # Foreign keys declared inline on columns (REFERENCES ...) are not table-level
    # items; recover them through PRAGMA so a rebuild keeps them.
    declared = set((tuple(c["columns"]), c["ref_table"].lower())
                   for c in result if c["kind"] == "fk")
    groups = {}
    for r in conn.execute("PRAGMA foreign_key_list(%s)" % quote_ident(table)).fetchall():
        groups.setdefault(r[0], []).append(r)
    for _fid, rows in sorted(groups.items()):
        rows.sort(key=lambda r: r[1])
        cols = [r[3] for r in rows]
        ref_table = rows[0][2]
        if (tuple(cols), ref_table.lower()) in declared:
            continue
        ref_cols = [r[4] for r in rows if r[4] is not None]
        sql = "FOREIGN KEY (%s) REFERENCES %s" % (
            ", ".join(quote_ident(c) for c in cols), quote_ident(ref_table))
        if ref_cols:
            sql += " (%s)" % ", ".join(quote_ident(c) for c in ref_cols)
        if rows[0][6] and rows[0][6] != "NO ACTION":
            sql += " ON DELETE " + rows[0][6]
        if rows[0][5] and rows[0][5] != "NO ACTION":
            sql += " ON UPDATE " + rows[0][5]
        result.append({"kind": "fk", "name": None, "columns": cols,
                       "ref_table": ref_table, "ref_columns": ref_cols, "sql": sql})
    return result


def _expr_mentions(expr, column):
    pat = r'(?<![A-Za-z0-9_$])(%s|"%s"|`%s`|\[%s\])(?![A-Za-z0-9_$])' % ((re.escape(column),) * 4)
    return re.search(pat, expr, re.IGNORECASE) is not None


def rebuild_table(conn, table, drop=None, add=None, add_constraint=None,
                  drop_constraint=None, add_select=None):
    """Recreate `table`.

    Optionally drops column `drop`, appends column dict `add`, appends table
    constraint SQL `add_constraint`, or removes the named constraint given as a
    (kind, name) tuple in `drop_constraint`.
    """
    columns, composite_pk, multi_unique, indexes = describe_table(conn, table)
    constraints = table_constraints(conn, table)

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
    for c in constraints:
        if drop_constraint and c["kind"] == drop_constraint[0] and c["name"] == drop_constraint[1]:
            continue
        if drop is not None:
            if c["kind"] == "fk" and drop in c["columns"]:
                continue
            if c["kind"] == "check" and _expr_mentions(c["expression"], drop):
                continue
        defs.append(c["sql"])
    if add_constraint:
        defs.append(add_constraint)

    tmp = "_migration_tmp_" + table
    n = 0
    while table_exists(conn, tmp):
        n += 1
        tmp = "_migration_tmp_%s_%d" % (table, n)

    conn.execute("CREATE TABLE %s (%s)" % (quote_ident(tmp), ", ".join(defs)))
    names = [quote_ident(c["name"]) for c in kept]
    src = list(names)
    # Keep rowids stable across rebuilds (needed to restore dropped column data)
    # unless the table has an INTEGER PRIMARY KEY, which already is the rowid.
    pk_alias = [c for c in kept if c["primary_key"] and c["type"].upper() == "INTEGER"]
    if not pk_alias and not any(c["name"].lower() in ("rowid", "_rowid_", "oid")
                                for c in kept):
        names.insert(0, "rowid")
        src.insert(0, quote_ident(table) + ".rowid")
    if add is not None and add_select is not None:
        names.append(quote_ident(add["name"]))
        src.append(add_select)
    conn.execute("INSERT INTO %s (%s) SELECT %s FROM %s" % (
        quote_ident(tmp), ", ".join(names), ", ".join(src), quote_ident(table)))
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
    for child, fk in referencing_fks(conn, table):
        if child != table and column in fk["ref_columns"]:
            raise OperationError(
                "cannot drop column '%s': it is referenced by foreign key %sin table '%s'"
                % (column, ("'%s' " % fk["name"]) if fk["name"] else "", child))
    rebuild_table(conn, table, drop=column)


# ---------------------------------------------------------------------------
# Foreign keys, indexes and check constraints
# ---------------------------------------------------------------------------

def user_tables(conn):
    return [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()]


def referencing_fks(conn, table):
    """Yield (child_table, fk) for every foreign key that references `table`."""
    out = []
    for t in user_tables(conn):
        for c in table_constraints(conn, t):
            if c["kind"] == "fk" and c["ref_table"].lower() == table.lower():
                if not c["ref_columns"]:
                    c = dict(c, ref_columns=[r[1] for r in table_columns(conn, table) if r[5] > 0])
                out.append((t, c))
    return out


def check_foreign_keys(conn, table):
    """Raise if rows of `table` (or rows of tables referencing it) violate an FK."""
    tables = [table] + [child for child, _ in referencing_fks(conn, table)]
    seen = set()
    for t in tables:
        if t in seen or not table_exists(conn, t):
            continue
        seen.add(t)
        try:
            row = conn.execute("PRAGMA foreign_key_check(%s)" % quote_ident(t)).fetchone()
        except sqlite3.OperationalError as exc:
            raise OperationError("foreign key error: %s" % exc)
        if row is not None:
            raise MigrationError(
                "foreign key violation: referenced row in '%s' table does not exist" % row[2])


def _type_group(decl):
    t = (decl or "").upper()
    if not t:
        return None
    if "INT" in t:
        return "numeric"
    if "CHAR" in t or "CLOB" in t or "TEXT" in t:
        return "text"
    if "BLOB" in t:
        return "blob"
    if "REAL" in t or "FLOA" in t or "DOUB" in t:
        return "numeric"
    if "TIMESTAMP" in t or "DATE" in t or "TIME" in t:
        return "datetime"
    return "numeric"


def _types_compatible(a, b):
    ga, gb = _type_group(a), _type_group(b)
    if ga is None or gb is None or ga == gb:
        return True
    return {ga, gb} == {"text", "datetime"}


def _fk_reaches(conn, start, target):
    """True if following foreign keys from table `start` reaches `target`."""
    stack, seen = [start], set()
    while stack:
        t = stack.pop()
        if t.lower() in seen:
            continue
        seen.add(t.lower())
        for c in table_constraints(conn, t) if table_exists(conn, t) else []:
            if c["kind"] != "fk":
                continue
            parent = c["ref_table"]
            if parent.lower() == t.lower():
                continue
            if parent.lower() == target.lower():
                return True
            stack.append(parent)
    return False


def _is_parent_key(conn, table, cols):
    pk = [r[1] for r in table_columns(conn, table) if r[5] > 0]
    if pk and set(pk) == set(cols) and len(pk) == len(cols):
        return True
    for idx in conn.execute("PRAGMA index_list(%s)" % quote_ident(table)).fetchall():
        if not idx[2] or (len(idx) > 4 and idx[4]):
            continue
        icols = [r[2] for r in conn.execute(
            "PRAGMA index_info(%s)" % quote_ident(idx[1])).fetchall()]
        if set(icols) == set(cols) and len(icols) == len(cols):
            return True
    return False


def op_add_foreign_key(conn, op):
    table, name = op["table"], op["name"]
    cols = op["columns"]
    ref_table = op["references"]["table"]
    ref_cols = op["references"]["columns"]
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    if any(c["kind"] == "fk" and c["name"] == name for c in table_constraints(conn, table)):
        raise OperationError("foreign key '%s' already exists on table '%s'" % (name, table))
    local = {r[1]: r for r in table_columns(conn, table)}
    for c in cols:
        if c not in local:
            raise OperationError("cannot add foreign key: column '%s.%s' does not exist"
                                 % (table, c))
    if not table_exists(conn, ref_table):
        raise OperationError("cannot add foreign key: referenced table '%s' does not exist"
                             % ref_table)
    remote = {r[1]: r for r in table_columns(conn, ref_table)}
    for c in ref_cols:
        if c not in remote:
            raise OperationError("cannot add foreign key: referenced column '%s.%s' does not exist"
                                 % (ref_table, c))
    if len(cols) != len(ref_cols):
        raise OperationError(
            "cannot add foreign key: number of columns (%d) does not match number of "
            "referenced columns (%d)" % (len(cols), len(ref_cols)))
    for c, rc in zip(cols, ref_cols):
        if not _types_compatible(local[c][2], remote[rc][2]):
            raise OperationError(
                "cannot add foreign key: column '%s.%s' (%s) is not compatible with "
                "referenced column '%s.%s' (%s)"
                % (table, c, local[c][2], ref_table, rc, remote[rc][2]))
    if not _is_parent_key(conn, ref_table, ref_cols):
        raise OperationError(
            "cannot add foreign key: referenced column(s) %s must be a primary key or have "
            "a unique constraint" % ", ".join("'%s.%s'" % (ref_table, c) for c in ref_cols))
    if ref_table.lower() != table.lower() and _fk_reaches(conn, ref_table, table):
        raise OperationError(
            "circular foreign key dependency: '%s' already depends on '%s'" % (ref_table, table))

    sql = "CONSTRAINT %s FOREIGN KEY (%s) REFERENCES %s (%s)" % (
        quote_ident(name), ", ".join(quote_ident(c) for c in cols),
        quote_ident(ref_table), ", ".join(quote_ident(c) for c in ref_cols))
    for field, kw in (("on_delete", "ON DELETE"), ("on_update", "ON UPDATE")):
        if op.get(field):
            sql += " %s %s" % (kw, " ".join(op[field].upper().split()))
    rebuild_table(conn, table, add_constraint=sql)
    check_foreign_keys(conn, table)


def op_drop_foreign_key(conn, op):
    table, name = op["table"], op["name"]
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    if not any(c["kind"] == "fk" and c["name"] == name for c in table_constraints(conn, table)):
        raise OperationError("foreign key '%s' does not exist on table '%s'" % (name, table))
    rebuild_table(conn, table, drop_constraint=("fk", name))


def op_create_index(conn, op):
    name, table, cols = op["name"], op["table"], op["columns"]
    row = conn.execute("SELECT type FROM sqlite_master WHERE lower(name) = lower(?)",
                       (name,)).fetchone()
    if row is not None:
        if row[0] == "index":
            raise OperationError("index '%s' already exists" % name)
        raise OperationError("cannot create index '%s': a %s with that name already exists"
                             % (name, row[0]))
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    existing = {r[1] for r in table_columns(conn, table)}
    for c in cols:
        if c not in existing:
            raise OperationError("column '%s' does not exist in table '%s'" % (c, table))
    unique = bool(op.get("unique"))
    col_sql = ", ".join(quote_ident(c) for c in cols)
    if unique:
        dup = conn.execute(
            "SELECT 1 FROM %s WHERE %s GROUP BY %s HAVING COUNT(*) > 1 LIMIT 1" % (
                quote_ident(table),
                " AND ".join("%s IS NOT NULL" % quote_ident(c) for c in cols), col_sql)
        ).fetchone()
        if dup is not None:
            raise OperationError(
                "cannot create unique index '%s': duplicate values exist in column(s) %s of "
                "table '%s'" % (name, ", ".join("'%s'" % c for c in cols), table))
    conn.execute("CREATE %sINDEX %s ON %s (%s)" % (
        "UNIQUE " if unique else "", quote_ident(name), quote_ident(table), col_sql))


def op_drop_index(conn, op):
    name = op["name"]
    row = conn.execute("SELECT name, sql FROM sqlite_master WHERE type='index' AND name = ?",
                       (name,)).fetchone()
    if row is None:
        raise OperationError("index '%s' does not exist" % name)
    if row[1] is None:
        raise OperationError("cannot drop index '%s': it is an internal index created by a "
                             "table constraint" % name)
    conn.execute("DROP INDEX %s" % quote_ident(name))


def op_add_check_constraint(conn, op):
    table, name, expr = op["table"], op["name"], op["expression"]
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    if any(c["kind"] == "check" and c["name"] == name for c in table_constraints(conn, table)):
        raise OperationError("check constraint '%s' already exists on table '%s'"
                             % (name, table))
    _check_expression(conn, table, expr, "check expression")
    bad = conn.execute("SELECT COUNT(*) FROM %s WHERE NOT (%s)"
                       % (quote_ident(table), expr)).fetchone()[0]
    if bad:
        raise MigrationError(
            "check constraint violation: %d existing row(s) in table '%s' do not satisfy "
            "constraint '%s' (%s)" % (bad, table, name, expr.strip()))
    try:
        rebuild_table(conn, table, add_constraint="CONSTRAINT %s CHECK (%s)"
                      % (quote_ident(name), expr.strip()))
    except sqlite3.IntegrityError as exc:
        raise MigrationError("check constraint violation: %s" % exc)
    except sqlite3.OperationalError as exc:
        raise OperationError("invalid check expression '%s': %s" % (expr, exc))


def op_drop_check_constraint(conn, op):
    table, name = op["table"], op["name"]
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    if not any(c["kind"] == "check" and c["name"] == name
               for c in table_constraints(conn, table)):
        raise OperationError("check constraint '%s' does not exist on table '%s'"
                             % (name, table))
    rebuild_table(conn, table, drop_constraint=("check", name))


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
        if str(exc).upper().startswith("CHECK CONSTRAINT FAILED"):
            raise MigrationError("check constraint violation: %s" % exc)
        if "FOREIGN KEY" in str(exc).upper():
            raise MigrationError("foreign key violation: %s" % exc)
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
    "add_foreign_key": op_add_foreign_key,
    "drop_foreign_key": op_drop_foreign_key,
    "create_index": op_create_index,
    "drop_index": op_drop_index,
    "add_check_constraint": op_add_check_constraint,
    "drop_check_constraint": op_drop_check_constraint,
}

DATA_OPS = ("transform_data", "migrate_column_data", "backfill_data")


def operation_event(op, version):
    otype = op["type"]
    event = {"event": "operation_applied", "type": otype}
    if otype == "drop_index":
        event["name"] = op["name"]
    elif otype == "create_index":
        event["name"] = op["name"]
        event["table"] = op["table"]
    else:
        event["table"] = op["table"]
        if otype in CONSTRAINT_OPS:
            event["name"] = op["name"]
    if otype == "add_column":
        event["column"] = op["column"]["name"]
    elif otype in ("drop_column", "backfill_data"):
        event["column"] = op["column"]
    elif otype == "migrate_column_data":
        event["from_column"] = op["from_column"]
        event["to_column"] = op["to_column"]
    event["version"] = version
    return event


# ---------------------------------------------------------------------------
# Migration metadata
# ---------------------------------------------------------------------------

def ensure_migrations_table(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS _migrations ("
        "version INTEGER PRIMARY KEY, "
        "description TEXT NOT NULL, "
        "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
        "operations TEXT NOT NULL, "
        "rollback_operations TEXT)"
    )
    cols = {r[1] for r in table_columns(conn, "_migrations")}
    if "operations" not in cols:
        # Table created by an earlier version of the tool.
        conn.execute("ALTER TABLE _migrations ADD COLUMN operations TEXT NOT NULL DEFAULT '[]'")
    if "rollback_operations" not in cols:
        conn.execute("ALTER TABLE _migrations ADD COLUMN rollback_operations TEXT")
    if "depends_on" not in cols:
        conn.execute("ALTER TABLE _migrations ADD COLUMN depends_on TEXT")


def _encode_value(v):
    if isinstance(v, (bytes, bytearray, memoryview)):
        return {"$blob": bytes(v).hex()}
    return v


def _decode_value(v):
    if isinstance(v, dict) and "$blob" in v:
        return bytes.fromhex(v["$blob"])
    return v


def _find_constraint(conn, table, kind, name):
    for c in table_constraints(conn, table):
        if c["kind"] == kind and c["name"] == name:
            return c
    return None


def capture_metadata(conn, op):
    """Return a copy of `op` annotated with the state needed to roll it back."""
    op = json.loads(json.dumps(op))
    otype = op["type"]
    try:
        if otype == "drop_column":
            table, column = op["table"], op["column"]
            if not table_exists(conn, table):
                return op
            columns, _cpk, _mu, indexes = describe_table(conn, table)
            col = next((c for c in columns if c["name"] == column), None)
            if col is None:
                return op
            op["original_definition"] = {
                "name": col["name"], "type": col["type"], "not_null": col["not_null"],
                "default": col["default"], "unique": col["unique"],
            }
            op["dependent_indexes"] = [sql for _n, sql, cols in indexes if column in cols]
            op["dependent_constraints"] = [
                c["sql"] for c in table_constraints(conn, table)
                if (c["kind"] == "fk" and column in c["columns"])
                or (c["kind"] == "check" and _expr_mentions(c["expression"], column))]
            op["original_data"] = [
                [r[0], _encode_value(r[1])] for r in conn.execute(
                    "SELECT rowid, %s FROM %s WHERE %s IS NOT NULL" % (
                        quote_ident(column), quote_ident(table), quote_ident(column)))]
        elif otype == "drop_foreign_key":
            if table_exists(conn, op["table"]):
                c = _find_constraint(conn, op["table"], "fk", op["name"])
                if c is not None:
                    op["original_definition"] = {
                        "columns": c["columns"],
                        "references": {"table": c["ref_table"], "columns": c["ref_columns"]},
                        "sql": c["sql"],
                    }
        elif otype == "drop_check_constraint":
            if table_exists(conn, op["table"]):
                c = _find_constraint(conn, op["table"], "check", op["name"])
                if c is not None:
                    op["original_definition"] = {"expression": c["expression"], "sql": c["sql"]}
        elif otype == "drop_index":
            row = conn.execute(
                "SELECT tbl_name, sql FROM sqlite_master WHERE type='index' AND name = ?",
                (op["name"],)).fetchone()
            if row is not None and row[1] is not None:
                unique = False
                for idx in conn.execute("PRAGMA index_list(%s)" % quote_ident(row[0])):
                    if idx[1] == op["name"]:
                        unique = bool(idx[2])
                cols = [r[2] for r in conn.execute(
                    "PRAGMA index_info(%s)" % quote_ident(op["name"])).fetchall()]
                op["original_definition"] = {"table": row[0], "columns": cols,
                                             "unique": unique, "sql": row[1]}
    except sqlite3.Error:
        pass
    return op


# ---------------------------------------------------------------------------
# Rollback
# ---------------------------------------------------------------------------

class RollbackError(MigrationError):
    def __str__(self):
        return "rollback failed: " + self.args[0]


FK_VIOLATION = "cannot rollback: foreign key constraint violation"
IRREVERSIBLE_OPS = ("transform_data", "backfill_data")


def _rb_check_fks(conn, table):
    if not table_exists(conn, table):
        return
    try:
        check_foreign_keys(conn, table)
    except MigrationError:
        raise MigrationError(FK_VIOLATION)


def _rb_drop_column(conn, table, column):
    """Drop a column that was added by a migration being rolled back."""
    if not table_exists(conn, table):
        raise RollbackError("table '%s' does not exist" % table)
    existing = table_columns(conn, table)
    if not any(r[1] == column for r in existing):
        raise RollbackError("column '%s' does not exist in table '%s'" % (column, table))
    if len(existing) == 1:
        raise RollbackError("cannot drop column '%s': it is the only column in table '%s'"
                            % (column, table))
    for child, fk in referencing_fks(conn, table):
        if child != table and column in fk["ref_columns"]:
            raise MigrationError(FK_VIOLATION)
    for c in table_constraints(conn, table):
        if c["kind"] == "fk" and column in c["columns"]:
            raise RollbackError("cannot drop column '%s': foreign key %sdepends on it"
                                % (column, ("'%s' " % c["name"]) if c["name"] else ""))
    _cols, _cpk, _mu, indexes = describe_table(conn, table)
    for name, _sql, cols in indexes:
        if column in cols:
            raise RollbackError("cannot drop column '%s': index '%s' depends on it"
                                % (column, name))
    rebuild_table(conn, table, drop=column)


def _rb_restore_column(conn, op):
    table, column = op["table"], op["column"]
    if not table_exists(conn, table):
        raise RollbackError("table '%s' does not exist" % table)
    if _column_info(conn, table, column) is not None:
        raise RollbackError("column '%s' already exists in table '%s'" % (column, table))
    orig = op.get("original_definition") or {"name": column, "type": "TEXT"}
    col = {"name": column, "type": orig.get("type") or "",
           "not_null": bool(orig.get("not_null")), "unique": bool(orig.get("unique")),
           "default": orig.get("default")}
    data = op.get("original_data") or []
    try:
        if data:
            conn.execute("DROP TABLE IF EXISTS temp._migration_restore")
            conn.execute("CREATE TEMP TABLE _migration_restore (id INTEGER PRIMARY KEY, v)")
            conn.executemany("INSERT INTO temp._migration_restore (id, v) VALUES (?, ?)",
                             [(r[0], _decode_value(r[1])) for r in data])
            sel = "(SELECT v FROM temp._migration_restore WHERE id = %s.rowid)" % quote_ident(table)
            if col["default"] is not None and col["not_null"]:
                sel = "COALESCE(%s, %s)" % (sel, format_default(col["default"]))
            rebuild_table(conn, table, add=col, add_select=sel)
            conn.execute("DROP TABLE IF EXISTS temp._migration_restore")
        else:
            op_add_column(conn, {"table": table, "column": col})
    except sqlite3.IntegrityError as exc:
        raise RollbackError("cannot restore column '%s' in table '%s': %s" % (column, table, exc))
    existing = {c["sql"] for c in table_constraints(conn, table)}
    for sql in op.get("dependent_constraints") or []:
        if sql not in existing:
            rebuild_table(conn, table, add_constraint=sql)
    for sql in op.get("dependent_indexes") or []:
        conn.execute(sql)
    _rb_check_fks(conn, table)


def _missing_meta(version, otype):
    return MigrationError("cannot rollback version %d: missing rollback_operations for %s"
                          % (version, otype))


def rollback_auto_op(conn, op, version):
    """Reverse a single stored operation. Returns the event to report."""
    otype = op["type"]
    event = operation_event(op, version)
    event["event"] = "operation_rolled_back"

    if otype == "create_table":
        table = op["table"]
        if not table_exists(conn, table):
            raise RollbackError("table '%s' does not exist" % table)
        for child, _fk in referencing_fks(conn, table):
            if child.lower() != table.lower():
                raise MigrationError(FK_VIOLATION)
        conn.execute("DROP TABLE %s" % quote_ident(table))
    elif otype == "add_column":
        _rb_drop_column(conn, op["table"], op["column"]["name"])
    elif otype == "drop_column":
        _rb_restore_column(conn, op)
    elif otype == "add_foreign_key":
        op_drop_foreign_key(conn, op)
    elif otype == "drop_foreign_key":
        orig = op.get("original_definition")
        if not orig:
            raise _missing_meta(version, otype)
        table = op["table"]
        if not table_exists(conn, table):
            raise RollbackError("table '%s' does not exist" % table)
        if _find_constraint(conn, table, "fk", op["name"]) is not None:
            raise RollbackError("foreign key '%s' already exists on table '%s'"
                                % (op["name"], table))
        ref = orig.get("references", {}).get("table")
        if ref and not table_exists(conn, ref):
            raise MigrationError(FK_VIOLATION)
        rebuild_table(conn, table, add_constraint=orig["sql"])
        _rb_check_fks(conn, table)
    elif otype == "create_index":
        op_drop_index(conn, op)
    elif otype == "drop_index":
        orig = op.get("original_definition")
        if not orig:
            raise _missing_meta(version, otype)
        if not table_exists(conn, orig["table"]):
            raise RollbackError("table '%s' does not exist" % orig["table"])
        if conn.execute("SELECT 1 FROM sqlite_master WHERE lower(name) = lower(?)",
                        (op["name"],)).fetchone():
            raise RollbackError("index '%s' already exists" % op["name"])
        try:
            conn.execute(orig["sql"])
        except sqlite3.IntegrityError as exc:
            raise RollbackError("cannot re-create index '%s': %s" % (op["name"], exc))
    elif otype == "add_check_constraint":
        op_drop_check_constraint(conn, op)
    elif otype == "drop_check_constraint":
        orig = op.get("original_definition")
        if not orig:
            raise _missing_meta(version, otype)
        table = op["table"]
        if not table_exists(conn, table):
            raise RollbackError("table '%s' does not exist" % table)
        if _find_constraint(conn, table, "check", op["name"]) is not None:
            raise RollbackError("check constraint '%s' already exists on table '%s'"
                                % (op["name"], table))
        bad = conn.execute("SELECT COUNT(*) FROM %s WHERE NOT (%s)"
                           % (quote_ident(table), orig["expression"])).fetchone()[0]
        if bad:
            raise RollbackError(
                "check constraint violation: %d existing row(s) in table '%s' do not satisfy "
                "constraint '%s' (%s)" % (bad, table, op["name"], orig["expression"].strip()))
        rebuild_table(conn, table, add_constraint=orig["sql"])
    elif otype == "migrate_column_data":
        rev = {"type": otype, "table": op["table"],
               "from_column": op["to_column"], "to_column": op["from_column"]}
        op_migrate_column_data(conn, rev)
        _rb_check_fks(conn, op["table"])
        event["from_column"], event["to_column"] = rev["from_column"], rev["to_column"]
    else:
        raise _missing_meta(version, otype)
    return event


def run_explicit_op(conn, op, version):
    OPERATIONS[op["type"]](conn, op)
    table = op.get("table")
    if table and op["type"] != "drop_index":
        _rb_check_fks(conn, table)
    event = operation_event(op, version)
    event["event"] = "operation_rolled_back"
    return event


def _parse_json_list(text):
    if text is None:
        return None
    try:
        val = json.loads(text)
    except ValueError:
        return None
    return val if isinstance(val, list) else None


def _parse_int(value, option):
    try:
        return int(value)
    except (TypeError, ValueError):
        fail("invalid value for %s: %s" % (option, value))


def _reverse_dependency_order(targets, deps_map):
    """Order rollback targets so that dependents come before their dependencies."""
    by_version = {r[0]: r for r in targets}
    dependents = {v: 0 for v in by_version}
    for v in by_version:
        for d in deps_map.get(v, []):
            if d in dependents:
                dependents[d] += 1
    heap = [-v for v, c in dependents.items() if c == 0]
    heapq.heapify(heap)
    out = []
    while heap:
        v = -heapq.heappop(heap)
        out.append(by_version[v])
        for d in deps_map.get(v, []):
            if d in dependents:
                dependents[d] -= 1
                if dependents[d] == 0:
                    heapq.heappush(heap, -d)
    if len(out) != len(targets):
        raise MigrationError("dependency resolution failed: conflicting requirements")
    return out


def rollback(db_path, to_version=None, count=None):
    if not os.path.isfile(db_path):
        fail("no migrations to rollback")
    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as exc:
        fail("SQL error: %s" % exc)

    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        if not table_exists(conn, "_migrations"):
            raise MigrationError("no migrations to rollback")
        cols = {r[1] for r in table_columns(conn, "_migrations")}
        select = "SELECT version, description, %s, %s FROM _migrations ORDER BY version DESC" % (
            "operations" if "operations" in cols else "NULL",
            "rollback_operations" if "rollback_operations" in cols else "NULL")
        applied = conn.execute(select).fetchall()
        if not applied:
            raise MigrationError("no migrations to rollback")
        versions = [r[0] for r in applied]

        if to_version is not None:
            if to_version != 0 and to_version not in versions:
                raise MigrationError("version %d not found" % to_version)
            targets = [r for r in applied if r[0] > to_version]
        else:
            n = 1 if count is None else count
            targets = applied[:n]

        # Validate that the rollback won't leave a remaining migration whose
        # dependencies have been removed, then order targets so dependents are
        # rolled back before the migrations they depend on.
        if "depends_on" in cols:
            target_set = {r[0] for r in targets}
            deps_map = {}
            for v, deps_text in conn.execute(
                    "SELECT version, depends_on FROM _migrations ORDER BY version").fetchall():
                deps = [d for d in (_parse_json_list(deps_text) or []) if isinstance(d, int)]
                if v not in target_set:
                    for d in deps:
                        if d in target_set:
                            raise MigrationError(
                                "cannot rollback: version %d is required by version %d" % (d, v))
                deps_map[v] = [d for d in deps if d in target_set]
            targets = _reverse_dependency_order(targets, deps_map)

        # Plan every rollback before touching the database.
        plans = []
        for version, description, ops_text, rops_text in targets:
            rops = _parse_json_list(rops_text)
            if rops is not None:
                plans.append((version, description, True, rops))
                continue
            ops = _parse_json_list(ops_text) or []
            for op in reversed(ops):
                if op.get("type") in IRREVERSIBLE_OPS:
                    raise _missing_meta(version, op["type"])
            plans.append((version, description, False, list(reversed(ops))))

        events = []
        conn.execute("BEGIN")
        try:
            for version, description, explicit, ops in plans:
                events.append({"event": "rollback_started", "version": version,
                               "description": description})
                for op in ops:
                    try:
                        if explicit:
                            events.append(run_explicit_op(conn, op, version))
                        else:
                            events.append(rollback_auto_op(conn, op, version))
                    except RollbackError:
                        raise
                    except OperationError as exc:
                        raise RollbackError(exc.args[0])
                    except MigrationError as exc:
                        if str(exc).startswith("foreign key violation"):
                            raise MigrationError(FK_VIOLATION)
                        raise
                    except sqlite3.Error as exc:
                        raise RollbackError(str(exc))
                conn.execute("DELETE FROM _migrations WHERE version = ?", (version,))
                events.append({"event": "rollback_complete", "version": version})
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise

        row = conn.execute("SELECT MAX(version) FROM _migrations").fetchone()
        events.append({"event": "rollback_finished",
                       "versions_rolled_back": [p[0] for p in plans],
                       "final_version": row[0] if row and row[0] is not None else 0})
        for ev in events:
            emit(ev)
        return 0
    except MigrationError as exc:
        fail(str(exc))
    except sqlite3.Error as exc:
        fail("SQL error: %s" % exc)
    finally:
        conn.close()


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


def apply_migration(conn, data, announce=False):
    """Apply one validated migration inside its own transaction.

    Returns False if it was already applied (nothing done), True otherwise.
    """
    version = data["version"]
    if announce:
        emit({"event": "migration_started", "version": version,
              "description": data["description"]})
    conn.execute("BEGIN")
    try:
        stored_ops = []
        for op in data["operations"]:
            stored_ops.append(capture_metadata(conn, op))
            OPERATIONS[op["type"]](conn, op)
            if op["type"] in DATA_OPS:
                # Foreign keys are verified explicitly (see note in migrate()).
                check_foreign_keys(conn, op["table"])
            emit(operation_event(op, version))
        rops = data.get("rollback_operations")
        conn.execute(
            "INSERT INTO _migrations (version, description, operations, rollback_operations, "
            "depends_on) VALUES (?, ?, ?, ?, ?)",
            (version, data["description"], json.dumps(stored_ops),
             json.dumps(rops) if rops is not None else None,
             json.dumps(get_deps(data))))
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    emit({"event": "migration_complete", "version": version,
          "operations_count": len(data["operations"])})
    return True


def applied_versions(conn):
    return {r[0] for r in conn.execute("SELECT version FROM _migrations").fetchall()}


def migrate(migration_path, db_path):
    data = load_migration(migration_path)
    version = data["version"]
    deps = get_deps(data)
    for d in deps:
        if d == version:
            fail("circular dependency detected: cycle [%d, %d]" % (version, version))
    for d in deps:
        if d > version:
            fail("migration version %d cannot depend on future version %d" % (version, d))

    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as exc:
        fail("SQL error: %s" % exc)

    try:
        # Automatic FK enforcement stays off while the migration transaction
        # runs: table rebuilds (DROP TABLE + RENAME) would otherwise fire
        # ON DELETE actions on child tables. Instead, every operation that may
        # affect referential integrity verifies it explicitly with
        # PRAGMA foreign_key_check, and the transaction is rolled back on any
        # violation.
        conn.execute("PRAGMA foreign_keys = OFF")
        ensure_migrations_table(conn)
        applied = applied_versions(conn)
        if version in applied:
            warn("Migration version %d already applied, skipping" % version)
            emit({"event": "migration_skipped", "version": version, "reason": "already_applied"})
            return 0
        for d in deps:
            if d not in applied:
                raise MigrationError("dependency version %d not found" % d)
        apply_migration(conn, data)
        return 0
    except MigrationError as exc:
        fail(str(exc))
    except sqlite3.Error as exc:
        fail("SQL error: %s" % exc)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Dependency management
# ---------------------------------------------------------------------------

def read_migration_file(path):
    """Parse and validate a migration file; raise MigrationError if invalid."""
    name = os.path.basename(path)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        validate_migration(data, lenient=True)
    except (ValueError, UnicodeDecodeError, OSError, MigrationError):
        raise MigrationError("invalid migration file: %s" % name)
    return data


def scan_directory(directory, announce=False):
    """Return {version: (path, data)} for every JSON file in directory."""
    if not os.path.isdir(directory):
        raise MigrationError("migrations directory not found: %s" % directory)
    found = []
    for name in sorted(os.listdir(directory)):
        path = os.path.join(directory, name)
        if not name.lower().endswith(".json") or not os.path.isfile(path):
            continue
        data = read_migration_file(path)
        found.append((data["version"], name, path, data))
    found.sort(key=lambda t: (t[0], t[1]))
    result = {}
    for version, name, path, data in found:
        if version in result:
            raise MigrationError("duplicate migration version %d: %s and %s" % (
                version, os.path.basename(result[version][0]), name))
        result[version] = (path, data)
        if announce:
            emit({"event": "migration_discovered", "file": name, "version": version})
    return result


def find_missing(graph, versions):
    for v in versions:
        for d in graph[v]:
            if d not in graph:
                return v, d
    return None


def find_cycle(graph, start_order):
    """DFS with white/gray/black colouring. Returns cycle path or None."""
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {v: WHITE for v in graph}
    for root in start_order:
        if color.get(root) != WHITE:
            continue
        path = [root]
        color[root] = GRAY
        stack = [(root, iter(graph[root]))]
        while stack:
            node, it = stack[-1]
            nxt = None
            for d in it:
                if d not in color:
                    continue
                if color[d] == GRAY:
                    idx = path.index(d)
                    return path[idx:] + [d]
                if color[d] == WHITE:
                    nxt = d
                    break
            if nxt is None:
                color[node] = BLACK
                stack.pop()
                path.pop()
            else:
                color[nxt] = GRAY
                path.append(nxt)
                stack.append((nxt, iter(graph[nxt])))
    return None


def find_future(graph, versions):
    for v in versions:
        for d in graph[v]:
            if d > v:
                return v, d
    return None


def topological_sort(graph):
    """Kahn's algorithm; ties broken by lowest version first."""
    indegree = {v: 0 for v in graph}
    dependents = {v: [] for v in graph}
    for v, deps in graph.items():
        for d in deps:
            if d in graph:
                indegree[v] += 1
                dependents[d].append(v)
    heap = [v for v, n in indegree.items() if n == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        v = heapq.heappop(heap)
        order.append(v)
        for w in dependents[v]:
            indegree[w] -= 1
            if indegree[w] == 0:
                heapq.heappush(heap, w)
    if len(order) != len(graph):
        raise MigrationError("dependency resolution failed: conflicting requirements")
    return order


def _cycle_msg(cycle):
    return "circular dependency detected: cycle [%s]" % ", ".join(str(c) for c in cycle)


def validate_command(migration_path, migrations_dir=None):
    name = os.path.basename(migration_path)
    emit({"event": "validation_started", "migration_file": name})
    if not os.path.isfile(migration_path):
        fail("migration file not found: %s" % migration_path)
    try:
        data = read_migration_file(migration_path)
    except MigrationError as exc:
        fail(str(exc))
    version = data["version"]
    deps = get_deps(data)

    def invalid(msg):
        emit({"event": "validation_complete", "version": version, "status": "invalid"})
        fail(msg)

    if migrations_dir is None:
        if deps:
            emit({"event": "dependency_check", "version": version, "depends_on": deps,
                  "status": "warning",
                  "message": "cannot verify dependencies without --migrations-dir"})
            if version in deps:
                cycle = [version, version]
                emit({"event": "circular_dependency_detected", "cycle": cycle,
                      "status": "error"})
                invalid(_cycle_msg(cycle))
            for d in deps:
                if d > version:
                    emit({"event": "future_dependency_detected", "version": version,
                          "dependency": d, "status": "error"})
                    invalid("migration version %d cannot depend on future version %d"
                            % (version, d))
        emit({"event": "validation_complete", "version": version, "status": "valid"})
        return 0

    try:
        found = scan_directory(migrations_dir)
    except MigrationError as exc:
        invalid(str(exc))
    graph = {v: get_deps(d) for v, (p, d) in found.items()}
    # The file being validated takes precedence over a same-version file in the dir.
    graph[version] = deps
    others = sorted(v for v in graph if v != version)

    if deps:
        missing = [d for d in deps if d not in graph]
        if missing:
            emit({"event": "dependency_check", "version": version, "depends_on": deps,
                  "status": "error", "missing": missing})
            invalid("dependency version %d not found" % missing[0])
        emit({"event": "dependency_check", "version": version, "depends_on": deps,
              "status": "ok"})
    miss = find_missing(graph, others)
    if miss:
        emit({"event": "dependency_check", "version": miss[0], "depends_on": graph[miss[0]],
              "status": "error", "missing": [miss[1]]})
        invalid("dependency version %d not found" % miss[1])

    cycle = find_cycle(graph, [version] + others)
    if cycle:
        emit({"event": "circular_dependency_detected", "cycle": cycle, "status": "error"})
        invalid(_cycle_msg(cycle))

    fut = find_future(graph, [version] + others)
    if fut:
        emit({"event": "future_dependency_detected", "version": fut[0],
              "dependency": fut[1], "status": "error"})
        invalid("migration version %d cannot depend on future version %d" % fut)

    emit({"event": "validation_complete", "version": version, "status": "valid"})
    return 0


def migrate_all(migrations_dir, db_path):
    emit({"event": "scan_started", "directory": migrations_dir})
    try:
        found = scan_directory(migrations_dir, announce=True)
    except MigrationError as exc:
        fail(str(exc))
    emit({"event": "scan_complete", "migrations_found": len(found)})
    emit({"event": "dependency_resolution_started"})

    graph = {v: get_deps(d) for v, (p, d) in found.items()}
    versions = sorted(graph)
    miss = find_missing(graph, versions)
    if miss:
        fail("dependency version %d not found" % miss[1])
    cycle = find_cycle(graph, versions)
    if cycle:
        emit({"event": "circular_dependency_detected", "cycle": cycle, "status": "error"})
        fail(_cycle_msg(cycle))
    fut = find_future(graph, versions)
    if fut:
        fail("migration version %d cannot depend on future version %d" % fut)
    try:
        order = topological_sort(graph)
    except MigrationError as exc:
        fail(str(exc))
    emit({"event": "dependency_resolved", "order": order})

    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as exc:
        fail("SQL error: %s" % exc)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        ensure_migrations_table(conn)
        applied = applied_versions(conn)
        n_applied = n_skipped = 0
        for v in order:
            if v in applied:
                n_skipped += 1
                continue
            data = found[v][1]
            validate_migration(data)
            for d in graph[v]:
                if d not in applied:
                    raise MigrationError("dependency version %d not found" % d)
            apply_migration(conn, data, announce=True)
            applied.add(v)
            n_applied += 1
        row = conn.execute("SELECT MAX(version) FROM _migrations").fetchone()
        emit({"event": "batch_complete", "migrations_applied": n_applied,
              "migrations_skipped": n_skipped,
              "final_version": row[0] if row and row[0] is not None else 0})
        return 0
    except MigrationError as exc:
        fail(str(exc))
    except sqlite3.Error as exc:
        fail("SQL error: %s" % exc)
    finally:
        conn.close()


USAGE = ("usage: python migration_tool.py migrate <migration.json> <database.db>\n"
         "       python migration_tool.py rollback <database.db> "
         "[--to-version <version>] [--count <n>]\n"
         "       python migration_tool.py validate <migration.json> [--migrations-dir <dir>]\n"
         "       python migration_tool.py migrate-all --migrations-dir <dir> <database.db>")


def parse_dir_args(args):
    """Split args into (positionals, migrations_dir)."""
    positionals, mdir = [], None
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("--migrations-dir="):
            mdir = a.split("=", 1)[1]
            i += 1
            continue
        if a == "--migrations-dir":
            if i + 1 >= len(args):
                fail("option --migrations-dir requires a value\n%s" % USAGE)
            mdir = args[i + 1]
            i += 2
            continue
        if a.startswith("--"):
            fail("unexpected argument '%s'\n%s" % (a, USAGE))
        positionals.append(a)
        i += 1
    return positionals, mdir


def parse_rollback_args(args):
    db_path, to_version, count = None, None, None
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("--") and "=" in a:
            a, val = a.split("=", 1)
            args = args[:i] + [a, val] + args[i + 1:]
        if a in ("--to-version", "--count"):
            if i + 1 >= len(args):
                fail("option %s requires a value\n%s" % (a, USAGE))
            val = _parse_int(args[i + 1], a)
            if a == "--to-version":
                if val < 0:
                    fail("invalid value for --to-version: %s" % args[i + 1])
                to_version = val
            else:
                if val <= 0:
                    fail("invalid value for --count: %s" % args[i + 1])
                count = val
            i += 2
            continue
        if a.startswith("--") or db_path is not None:
            fail("unexpected argument '%s'\n%s" % (a, USAGE))
        db_path = a
        i += 1
    if db_path is None:
        fail(USAGE)
    if to_version is not None and count is not None:
        fail("--to-version and --count cannot be used together")
    return db_path, to_version, count


def main(argv):
    if len(argv) < 1:
        fail(USAGE)
    command = argv[0]
    if command == "migrate":
        if len(argv) != 3:
            fail(USAGE)
        return migrate(argv[1], argv[2])
    if command == "rollback":
        db_path, to_version, count = parse_rollback_args(argv[1:])
        return rollback(db_path, to_version, count)
    if command == "validate":
        pos, mdir = parse_dir_args(argv[1:])
        if len(pos) != 1:
            fail(USAGE)
        return validate_command(pos[0], mdir)
    if command == "migrate-all":
        pos, mdir = parse_dir_args(argv[1:])
        if len(pos) != 1 or mdir is None:
            fail(USAGE)
        return migrate_all(mdir, pos[0])
    fail("unknown command '%s'\n%s" % (command, USAGE))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]) or 0)
