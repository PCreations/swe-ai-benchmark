#!/usr/bin/env python3
"""Database migration tool for SQLite (schema, data, constraint and index migrations)."""

import json
import os
import re
import sqlite3
import sys

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
VALID_TYPES = {"INTEGER", "TEXT", "REAL", "BLOB", "TIMESTAMP"}
COLUMN_KEYS = {"name", "type", "primary_key", "auto_increment", "not_null", "unique", "default"}
MIGRATIONS_TABLE = "_migrations"
FK_ACTIONS = ("CASCADE", "RESTRICT", "SET NULL", "NO ACTION", "SET DEFAULT")


class SchemaError(Exception):
    pass


class OperationError(Exception):
    pass


class ConstraintError(OperationError):
    """Operation error whose message is reported without the generic prefix."""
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
    if otype == "drop_index":
        _validate_identifier(_require(op, "name", where), "index name", where)
        if "table" in op:
            _validate_identifier(op["table"], "table name", where)
        return
    table = _require(op, "table", where)
    _validate_identifier(table, "table name", where)

    if otype == "add_foreign_key":
        _validate_identifier(_require(op, "name", where), "constraint name", where)
        cols = _validate_column_list(op, "columns", where)
        refs = _require(op, "references", where)
        if not isinstance(refs, dict):
            raise SchemaError("field 'references' in %s must be an object" % where)
        rwhere = "references of %s" % where
        _validate_identifier(_require(refs, "table", rwhere), "table name", rwhere)
        rcols = _validate_column_list(refs, "columns", rwhere)
        if len(cols) != len(rcols):
            raise SchemaError("number of columns (%d) does not match number of referenced columns (%d) in %s"
                              % (len(cols), len(rcols), where))
        for key in ("on_delete", "on_update"):
            if key in op and op[key] is not None:
                val = op[key]
                if not isinstance(val, str) or " ".join(val.upper().split()) not in FK_ACTIONS:
                    raise SchemaError("invalid %s action %s in %s (expected one of %s)"
                                      % (key, json.dumps(val), where, ", ".join(FK_ACTIONS)))
    elif otype in ("drop_foreign_key", "drop_check_constraint"):
        _validate_identifier(_require(op, "name", where), "constraint name", where)
    elif otype == "create_index":
        _validate_identifier(_require(op, "name", where), "index name", where)
        _validate_column_list(op, "columns", where)
        if "unique" in op and op["unique"] is not None and not isinstance(op["unique"], bool):
            raise SchemaError("field 'unique' in %s must be a boolean" % where)
    elif otype == "add_check_constraint":
        _validate_identifier(_require(op, "name", where), "constraint name", where)
        expr = _require(op, "expression", where)
        if not isinstance(expr, str) or not expr.strip():
            raise SchemaError("field 'expression' in %s must be a non-empty string" % where)
    elif otype == "create_table":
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


def _validate_column_list(obj, key, where):
    cols = _require(obj, key, where)
    if not isinstance(cols, list) or not cols:
        raise SchemaError("field '%s' in %s must be a non-empty array" % (key, where))
    for c in cols:
        _validate_identifier(c, "column name", where)
    if len(set(cols)) != len(cols):
        raise SchemaError("duplicate column in field '%s' of %s" % (key, where))
    return cols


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
    if "depends_on" in data and data["depends_on"] is not None:
        deps = data["depends_on"]
        if not isinstance(deps, list):
            raise SchemaError("field 'depends_on' must be an array")
        for d in deps:
            if isinstance(d, bool) or not isinstance(d, int) or d <= 0:
                raise SchemaError("field 'depends_on' must contain positive integer versions")
    if "rollback_operations" in data and data["rollback_operations"] is not None:
        rops = data["rollback_operations"]
        if not isinstance(rops, list):
            raise SchemaError("field 'rollback_operations' must be an array")
        for i, op in enumerate(rops):
            try:
                validate_operation(op, i)
            except SchemaError as e:
                raise SchemaError("%s (in rollback_operations)" % e)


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
    ref = _column_reference_sql(col)
    if ref:
        parts.append(ref)
    return " ".join(parts)


def _column_reference_sql(col):
    """Optional column-level foreign key: "references" (string "table(col)" /
    "table" or object) or "foreign_key" (object)."""
    spec = col.get("references")
    if spec is None:
        spec = col.get("foreign_key")
    if spec is None or spec is False:
        return None
    rtable, rcols, extra = None, None, {}
    if isinstance(spec, str):
        rtable, rcols = _parse_ref_string(spec)
    elif isinstance(spec, dict):
        extra = spec
        inner = spec.get("references")
        if isinstance(inner, str):
            rtable, rcols = _parse_ref_string(inner)
        elif isinstance(inner, dict):
            rtable = _first(inner, "table", "name")
            rcols = _as_list(_first(inner, "columns", "column"))
        rtable = rtable or _first(spec, "table", "references_table", "referenced_table", "ref_table")
        rcols = rcols or _as_list(_first(spec, "columns", "column", "references_column",
                                         "referenced_column", "ref_column"))
    if not rtable:
        return None
    sql = "REFERENCES " + quote_ident(rtable)
    if rcols:
        sql += " (%s)" % ", ".join(quote_ident(c) for c in rcols)
    for key, kw in (("on_delete", "ON DELETE"), ("on_update", "ON UPDATE")):
        val = extra.get(key) if isinstance(extra, dict) and extra.get(key) else col.get(key)
        if isinstance(val, str) and " ".join(val.upper().split()) in FK_ACTIONS:
            sql += " %s %s" % (kw, " ".join(val.upper().split()))
    return sql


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
        "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
        "operations TEXT NOT NULL, "
        "rollback_operations TEXT)"
    )
    cols = [r[1] for r in table_columns(conn, MIGRATIONS_TABLE)]
    # Upgrade tables created by earlier versions of the tool.
    if "operations" not in cols:
        conn.execute("ALTER TABLE _migrations ADD COLUMN operations TEXT NOT NULL DEFAULT '[]'")
    if "rollback_operations" not in cols:
        conn.execute("ALTER TABLE _migrations ADD COLUMN rollback_operations TEXT")


# --------------------------------------------------------------------------
# Operations
# --------------------------------------------------------------------------

def op_create_table(conn, op):
    table = op["table"]
    if table_exists(conn, table):
        raise OperationError("table '%s' already exists" % table)
    items = [column_sql(c) for c in op["columns"]]
    items.extend(_table_foreign_keys_sql(op))
    conn.execute("CREATE TABLE %s (%s)" % (quote_ident(table), ", ".join(items)))


def _table_foreign_keys_sql(op):
    """Optional table-level foreign keys of create_table ("foreign_keys" array
    or a single "foreign_key" object)."""
    fks = op.get("foreign_keys")
    if fks is None:
        fks = op.get("foreign_key")
    if isinstance(fks, dict):
        fks = [fks]
    if not isinstance(fks, list):
        return []
    out = []
    for fk in fks:
        if not isinstance(fk, dict):
            continue
        local = _as_list(_first(fk, "columns", "column", "from_columns", "from_column"))
        if not local:
            continue
        spec = {k: v for k, v in fk.items()
                if k not in ("columns", "column", "from_columns", "from_column", "name")}
        ref = _column_reference_sql({"references": spec})
        if not ref:
            continue
        sql = "FOREIGN KEY (%s) %s" % (", ".join(quote_ident(c) for c in local), ref)
        if isinstance(fk.get("name"), str) and fk["name"]:
            sql = "CONSTRAINT %s %s" % (quote_ident(fk["name"]), sql)
        out.append(sql)
    return out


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


# --------------------------------------------------------------------------
# CREATE TABLE parsing / table recreation
# --------------------------------------------------------------------------

_TOKEN_RE = re.compile(r'"(?:[^"]|"")*"|`(?:[^`]|``)*`|\[[^\]]*\]|\'(?:[^\']|\'\')*\'|[A-Za-z_][A-Za-z0-9_$]*|\S')
CONSTRAINT_KEYWORDS = {"CONSTRAINT", "PRIMARY", "UNIQUE", "CHECK", "FOREIGN"}


def _unquote(tok):
    if len(tok) >= 2 and tok[0] in '"`[' :
        if tok[0] == '"':
            return tok[1:-1].replace('""', '"')
        if tok[0] == '`':
            return tok[1:-1].replace('``', '`')
        return tok[1:-1]
    return tok


def _tokens(text):
    return _TOKEN_RE.findall(text)


def _split_top_level(text):
    """Split text on commas that are not nested in parentheses or quotes."""
    parts, depth, cur, i, n = [], 0, [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch in "'\"`[":
            close = "]" if ch == "[" else ch
            j = i + 1
            while j < n:
                if text[j] == close:
                    if close != "]" and j + 1 < n and text[j + 1] == close:
                        j += 2
                        continue
                    break
                j += 1
            cur.append(text[i:j + 1])
            i = j + 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    if "".join(cur).strip():
        parts.append("".join(cur).strip())
    return parts


def _find_body(sql):
    """Return (start, end) indexes of the column-definition body in CREATE TABLE sql."""
    i, n, depth, start = 0, len(sql), 0, None
    while i < n:
        ch = sql[i]
        if ch in "'\"`[":
            close = "]" if ch == "[" else ch
            j = i + 1
            while j < n and sql[j] != close:
                j += 1
            i = j + 1
            continue
        if ch == "(":
            if depth == 0 and start is None:
                start = i + 1
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0 and start is not None:
                return start, i
        i += 1
    raise OperationError("cannot parse table definition: %s" % sql)


def strip_sql_comments(sql):
    """Replace SQL comments (-- ... and /* ... */) outside quotes with a space."""
    out, i, n = [], 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch in "'\"`[":
            close = "]" if ch == "[" else ch
            j = i + 1
            while j < n:
                if sql[j] == close:
                    if close != "]" and j + 1 < n and sql[j + 1] == close:
                        j += 2
                        continue
                    break
                j += 1
            out.append(sql[i:j + 1])
            i = j + 1
            continue
        if sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j
            out.append(" ")
            continue
        if sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            i = n if j < 0 else j + 2
            out.append(" ")
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def get_table_sql(conn, table):
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    if row is None or not row[0]:
        raise OperationError("table '%s' does not exist" % table)
    return strip_sql_comments(row[0])


def parse_table(conn, table):
    """Return (items, suffix) where items are top-level definitions of the table."""
    sql = get_table_sql(conn, table)
    start, end = _find_body(sql)
    return _split_top_level(sql[start:end]), sql[end + 1:].strip()


def item_info(item):
    """Classify a definition item.

    Returns dict with keys: kind ('column', 'foreign_key', 'check', 'primary_key',
    'unique', 'other'), name (constraint or column name), columns (list).
    """
    toks = _tokens(item)
    if not toks:
        return {"kind": "other", "name": None, "columns": []}
    first = toks[0].upper()
    if first not in CONSTRAINT_KEYWORDS:
        return {"kind": "column", "name": _unquote(toks[0]), "columns": [_unquote(toks[0])]}
    name = None
    idx = 0
    if first == "CONSTRAINT" and len(toks) > 1:
        name = _unquote(toks[1])
        idx = 2
    kw = toks[idx].upper() if idx < len(toks) else ""
    kind = {"FOREIGN": "foreign_key", "CHECK": "check", "PRIMARY": "primary_key",
            "UNIQUE": "unique"}.get(kw, "other")
    cols = []
    if kind in ("foreign_key", "primary_key", "unique"):
        m = re.search(r"\(([^)]*)\)", item[item.upper().find(kw):])
        if m:
            for part in _split_top_level(m.group(1)):
                t = _tokens(part)
                if t:
                    cols.append(_unquote(t[0]))
    elif kind == "check":
        cols = [_unquote(t) for t in toks[idx + 1:] if t[0] in '"`[' or IDENT_RE.match(t)]
    return {"kind": kind, "name": name, "columns": cols}


def _named_constraints(items):
    out = {}
    for it in items:
        info = item_info(it)
        if info["kind"] != "column" and info["name"]:
            out[info["name"]] = (it, info)
    return out


def _tmp_name(conn, table):
    tmp = "_tmp_migration_%s" % table
    n = 0
    while table_exists(conn, tmp):
        n += 1
        tmp = "_tmp_migration_%s_%d" % (table, n)
    return tmp


def rebuild_table(conn, table, items, suffix="", keep_columns=None, skip_index_columns=(),
                  extra_values=(), extra_objects=()):
    """Recreate a table with new definition items, preserving data and indexes.

    extra_values: list of (column, sql_expr) evaluated against the old table
    (aliased as "_old") to populate additional columns.
    extra_objects: additional SQL statements (e.g. CREATE INDEX) to run afterwards.
    """
    if keep_columns is None:
        keep_columns = [r[1] for r in table_columns(conn, table)]
    objects = conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE tbl_name=? AND type IN ('index', 'trigger') "
        "AND sql IS NOT NULL", (table,)).fetchall()
    tmp = _tmp_name(conn, table)
    col_list = ", ".join(quote_ident(c) for c in keep_columns)
    sel_list = ", ".join("_old." + quote_ident(c) for c in keep_columns)
    for c, expr in extra_values:
        col_list += ", " + quote_ident(c)
        sel_list += ", " + expr
    conn.execute("CREATE TABLE %s (%s)%s" % (quote_ident(tmp), ", ".join(items),
                                              (" " + suffix) if suffix else ""))
    try:
        conn.execute("INSERT INTO %s (%s) SELECT %s FROM %s AS _old"
                     % (quote_ident(tmp), col_list, sel_list, quote_ident(table)))
    except sqlite3.IntegrityError as e:
        msg = str(e)
        if msg.upper().startswith("CHECK"):
            raise ConstraintError("check constraint violation: %s" % msg)
        raise OperationError("constraint violation while recreating table '%s': %s" % (table, msg))
    seq = None
    if table_exists(conn, "sqlite_sequence"):
        row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
        seq = row[0] if row else None
    conn.execute("DROP TABLE %s" % quote_ident(table))
    conn.execute("ALTER TABLE %s RENAME TO %s" % (quote_ident(tmp), quote_ident(table)))
    if seq is not None:
        # Preserve the AUTOINCREMENT counter of the original table.
        cur = conn.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
        if cur is None:
            conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, seq))
        elif cur[0] is None or cur[0] < seq:
            conn.execute("UPDATE sqlite_sequence SET seq=? WHERE name=?", (seq, table))
    for otype, name, sql in objects:
        if otype == "index" and skip_index_columns:
            cols = _index_columns_from_sql(sql)
            if any(c in cols for c in skip_index_columns):
                continue
        conn.execute(sql)
    for sql in extra_objects:
        conn.execute(sql)


def _index_columns_from_sql(sql):
    sql = strip_sql_comments(sql)
    start, end = _find_body(sql)
    cols = []
    for part in _split_top_level(sql[start:end]):
        cols.extend(_unquote(t) for t in _tokens(part) if t[0] in '"`[' or IDENT_RE.match(t))
    return cols


def _referencing_fks(conn, table):
    """Return list of (child_table, fk_rows) whose foreign keys reference `table`."""
    out = []
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        rows = [r for r in conn.execute("PRAGMA foreign_key_list(%s)" % quote_ident(name)).fetchall()
                if r[2] == table]
        if rows:
            out.append((name, rows))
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
    # Foreign key enforcement is disabled during the table recreation, so
    # foreign keys in other tables referencing this table do not block it.

    items, suffix = parse_table(conn, table)
    new_items = []
    for it in items:
        inf = item_info(it)
        if inf["kind"] == "column":
            if inf["name"] == column:
                continue
        elif column in inf["columns"]:
            label = ("'%s'" % inf["name"]) if inf["name"] else ""
            if inf["kind"] == "unique" and len(inf["columns"]) == 1:
                continue
            if inf["kind"] == "foreign_key":
                # Foreign key enforcement is disabled during the table
                # recreation; a foreign key constraint whose referencing
                # columns include the dropped column is dropped with it.
                continue
            what = {"foreign_key": "foreign key", "check": "check constraint"}.get(inf["kind"], "constraint")
            raise OperationError(("cannot drop column '%s': it is used by %s %s"
                                  % (column, what, label)).rstrip())
        new_items.append(it)
    keep = [c for c in names if c != column]
    rebuild_table(conn, table, new_items, suffix, keep_columns=keep, skip_index_columns=(column,))


# --------------------------------------------------------------------------
# Foreign keys, indexes and check constraints
# --------------------------------------------------------------------------

def _fk_violation_error(conn, table, fk_name=None):
    rows = conn.execute("PRAGMA foreign_key_check(%s)" % quote_ident(table)).fetchall()
    if rows:
        parent = rows[0][2]
        detail = "%d row(s) in table '%s'" % (len(rows), table)
        if fk_name:
            detail += " violate foreign key '%s'" % fk_name
        raise ConstraintError("foreign key violation: referenced row in '%s' table does not exist (%s)"
                              % (parent, detail))


def check_foreign_keys(conn, table):
    """Verify foreign keys where `table` is either the child or the parent."""
    if not table_exists(conn, table):
        return
    try:
        _fk_violation_error(conn, table)
        for child, _rows in _referencing_fks(conn, table):
            if child == table:
                continue
            try:
                _fk_violation_error(conn, child)
            except sqlite3.OperationalError as e:
                # A dangling foreign key definition in another table (e.g. a
                # referenced column was dropped) is not caused by this
                # operation; ignore it rather than failing.
                if "mismatch" not in str(e):
                    raise
    except sqlite3.OperationalError as e:
        raise OperationError("foreign key check failed: %s" % e)


def _fk_graph(conn):
    graph = {}
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        for r in conn.execute("PRAGMA foreign_key_list(%s)" % quote_ident(name)).fetchall():
            if r[2] != name:
                graph.setdefault(name, set()).add(r[2])
    return graph


def _find_path(graph, start, goal):
    stack = [(start, [start])]
    seen = set()
    while stack:
        node, path = stack.pop()
        if node == goal:
            return path
        if node in seen:
            continue
        seen.add(node)
        for nxt in sorted(graph.get(node, ())):
            stack.append((nxt, path + [nxt]))
    return None


def _numeric_affinity(aff):
    return aff in ("INTEGER", "REAL", "NUMERIC")


def _is_unique_key(conn, table, cols):
    info = table_columns(conn, table)
    pk = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]]
    if pk and set(pk) == set(cols):
        return True
    for row in conn.execute("PRAGMA index_list(%s)" % quote_ident(table)).fetchall():
        if row[2] and not (len(row) > 4 and row[4]):
            icols = [r[2] for r in conn.execute("PRAGMA index_info(%s)" % quote_ident(row[1])).fetchall()]
            if set(icols) == set(cols) and len(icols) == len(cols):
                return True
    return False


def op_add_foreign_key(conn, op):
    table, name = op["table"], op["name"]
    ref = op["references"]
    rtable, rcols = ref["table"], ref["columns"]
    cols = op["columns"]
    if not table_exists(conn, table):
        raise ConstraintError("cannot add foreign key: table '%s' does not exist" % table)
    if not table_exists(conn, rtable):
        raise ConstraintError("cannot add foreign key: referenced table '%s' does not exist" % rtable)
    tcols = {r[1]: r for r in table_columns(conn, table)}
    rinfo = {r[1]: r for r in table_columns(conn, rtable)}
    for c in cols:
        if c not in tcols:
            raise ConstraintError("cannot add foreign key: column '%s.%s' does not exist" % (table, c))
    for c in rcols:
        if c not in rinfo:
            raise ConstraintError("cannot add foreign key: referenced column '%s.%s' does not exist"
                                  % (rtable, c))
    if len(cols) != len(rcols):
        raise ConstraintError("cannot add foreign key: number of columns does not match referenced columns")
    for c, rc in zip(cols, rcols):
        a, b = _affinity(tcols[c][2]), _affinity(rinfo[rc][2])
        if a != b and not (_numeric_affinity(a) and _numeric_affinity(b)):
            raise ConstraintError("cannot add foreign key: column '%s.%s' (%s) is not compatible with "
                                  "referenced column '%s.%s' (%s)"
                                  % (table, c, tcols[c][2], rtable, rc, rinfo[rc][2]))
    if not _is_unique_key(conn, rtable, rcols):
        raise ConstraintError("cannot add foreign key: referenced columns %s of table '%s' must be a "
                              "primary key or have a unique constraint"
                              % (", ".join("'%s'" % c for c in rcols), rtable))
    items, suffix = parse_table(conn, table)
    if name in _named_constraints(items):
        raise ConstraintError("foreign key '%s' already exists on table '%s'" % (name, table))
    if rtable != table:
        path = _find_path(_fk_graph(conn), rtable, table)
        if path:
            raise ConstraintError("circular foreign key dependency: %s"
                                  % " -> ".join([table] + path))
    fk = "CONSTRAINT %s FOREIGN KEY (%s) REFERENCES %s (%s)" % (
        quote_ident(name), ", ".join(quote_ident(c) for c in cols), quote_ident(rtable),
        ", ".join(quote_ident(c) for c in rcols))
    for key, kw in (("on_delete", "ON DELETE"), ("on_update", "ON UPDATE")):
        if op.get(key):
            fk += " %s %s" % (kw, " ".join(op[key].upper().split()))
    rebuild_table(conn, table, items + [fk], suffix)
    _fk_violation_error(conn, table, name)


def op_drop_foreign_key(conn, op):
    table, name = op["table"], op["name"]
    if not table_exists(conn, table):
        raise ConstraintError("table '%s' does not exist" % table)
    items, suffix = parse_table(conn, table)
    found = _named_constraints(items).get(name)
    if not found or found[1]["kind"] != "foreign_key":
        raise ConstraintError("foreign key '%s' does not exist on table '%s'" % (name, table))
    rebuild_table(conn, table, [it for it in items if it is not found[0]], suffix)


def op_add_check_constraint(conn, op):
    table, name, expr = op["table"], op["name"], op["expression"]
    if not table_exists(conn, table):
        raise ConstraintError("table '%s' does not exist" % table)
    items, suffix = parse_table(conn, table)
    if name in _named_constraints(items):
        raise ConstraintError("check constraint '%s' already exists on table '%s'" % (name, table))
    try:
        conn.execute("SELECT 1 FROM %s WHERE (%s) LIMIT 0" % (quote_ident(table), expr)).fetchall()
    except sqlite3.Error as e:
        raise ConstraintError("invalid check constraint expression '%s': %s" % (expr, e))
    bad = conn.execute("SELECT COUNT(*) FROM %s WHERE NOT (%s)" % (quote_ident(table), expr)).fetchone()[0]
    if bad:
        raise ConstraintError("check constraint violation: %d existing row(s) in table '%s' do not "
                              "satisfy constraint '%s' (%s)" % (bad, table, name, expr))
    rebuild_table(conn, table, items + ["CONSTRAINT %s CHECK (%s)" % (quote_ident(name), expr)], suffix)


def op_drop_check_constraint(conn, op):
    table, name = op["table"], op["name"]
    if not table_exists(conn, table):
        raise ConstraintError("table '%s' does not exist" % table)
    items, suffix = parse_table(conn, table)
    found = _named_constraints(items).get(name)
    if not found or found[1]["kind"] != "check":
        raise ConstraintError("check constraint '%s' does not exist on table '%s'" % (name, table))
    rebuild_table(conn, table, [it for it in items if it is not found[0]], suffix)


def op_create_index(conn, op):
    table, name, cols = op["table"], op["name"], op["columns"]
    if not table_exists(conn, table):
        raise ConstraintError("table '%s' does not exist" % table)
    existing = conn.execute("SELECT type FROM sqlite_master WHERE name=? COLLATE NOCASE",
                            (name,)).fetchone()
    if existing is not None:
        if existing[0] == "index":
            raise ConstraintError("index '%s' already exists" % name)
        raise ConstraintError("cannot create index '%s': a %s with that name already exists"
                              % (name, existing[0]))
    tcols = [r[1] for r in table_columns(conn, table)]
    for c in cols:
        if c not in tcols:
            raise ConstraintError("cannot create index '%s': column '%s' does not exist in table '%s'"
                                  % (name, c, table))
    unique = bool(op.get("unique"))
    try:
        conn.execute("CREATE %sINDEX %s ON %s (%s)" % (
            "UNIQUE " if unique else "", quote_ident(name), quote_ident(table),
            ", ".join(quote_ident(c) for c in cols)))
    except sqlite3.IntegrityError as e:
        raise ConstraintError("cannot create unique index '%s': duplicate values exist in %s of table '%s' (%s)"
                              % (name, ", ".join("'%s'" % c for c in cols), table, e))


def op_drop_index(conn, op):
    name = op["name"]
    row = conn.execute("SELECT tbl_name, sql FROM sqlite_master WHERE type='index' AND name=?",
                       (name,)).fetchone()
    if row is None:
        raise ConstraintError("index '%s' does not exist" % name)
    if row[1] is None:
        raise ConstraintError("cannot drop index '%s': it is an automatic index created for a "
                              "table constraint" % name)
    if op.get("table") and op["table"] != row[0]:
        raise ConstraintError("index '%s' does not belong to table '%s'" % (name, op["table"]))
    conn.execute("DROP INDEX %s" % quote_ident(name))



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
        if str(e).upper().startswith("CHECK"):
            raise ConstraintError("check constraint violation: %s while updating column '%s' of table '%s'"
                                  % (e, column, table))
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
    "add_foreign_key": op_add_foreign_key,
    "drop_foreign_key": op_drop_foreign_key,
    "create_index": op_create_index,
    "drop_index": op_drop_index,
    "add_check_constraint": op_add_check_constraint,
    "drop_check_constraint": op_drop_check_constraint,
}

DATA_OPERATIONS = {"transform_data", "migrate_column_data", "backfill_data"}
NON_REVERSIBLE = {"transform_data", "backfill_data"}


# --------------------------------------------------------------------------
# Rollback metadata capture (run *before* an operation is applied)
# --------------------------------------------------------------------------

def _paren_content(text):
    """Return the content of the first top-level parenthesised group of text."""
    try:
        start, end = _find_body(text)
    except OperationError:
        return None
    return text[start:end].strip()


def _json_safe(value):
    return value is None or isinstance(value, (str, int, float))


def _capture_drop_column(conn, op):
    table, column = op["table"], op["column"]
    if not table_exists(conn, table):
        return op
    info = table_columns(conn, table)
    row = next((r for r in info if r[1] == column), None)
    if row is None:
        return op
    out = dict(op)
    defn = {"name": column, "type": row[2] or "", "not_null": bool(row[3]),
            "default": row[4]}
    items, _suffix = parse_table(conn, table)
    col_item = None
    dropped_constraints = []
    for it in items:
        inf = item_info(it)
        if inf["kind"] == "column":
            if inf["name"] == column:
                col_item = it
        elif column in inf["columns"] and inf["kind"] in ("unique", "foreign_key"):
            dropped_constraints.append(it)
    defn["unique"] = bool(col_item and re.search(r"\bUNIQUE\b", col_item, re.IGNORECASE))
    out["original_definition"] = defn
    if col_item:
        out["original_sql"] = col_item
    if dropped_constraints:
        out["dropped_constraints"] = dropped_constraints
    idx_sql = []
    for (sql,) in conn.execute("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? "
                               "AND sql IS NOT NULL", (table,)).fetchall():
        if column in _index_columns_from_sql(sql):
            idx_sql.append(sql)
    if idx_sql:
        out["dropped_indexes"] = idx_sql
    # Preserve the column's data keyed by a single-column primary key.
    pk = [r[1] for r in info if r[5]]
    if len(pk) == 1:
        rows = conn.execute("SELECT %s, %s FROM %s WHERE %s IS NOT NULL" % (
            quote_ident(pk[0]), quote_ident(column), quote_ident(table), quote_ident(column))).fetchall()
        if all(_json_safe(k) and _json_safe(v) for k, v in rows):
            out["original_data"] = {"key": pk[0], "rows": [[k, v] for k, v in rows]}
    return out


def _capture_drop_foreign_key(conn, op):
    table, name = op["table"], op["name"]
    if not table_exists(conn, table):
        return op
    items, _ = parse_table(conn, table)
    found = _named_constraints(items).get(name)
    if not found or found[1]["kind"] != "foreign_key":
        return op
    item = found[0]
    out = dict(op)
    defn = {"name": name, "columns": found[1]["columns"]}
    m = re.search(r"\bREFERENCES\s+(\"(?:[^\"]|\"\")*\"|`[^`]*`|\[[^\]]*\]|[A-Za-z_][A-Za-z0-9_$]*)\s*\(([^)]*)\)",
                  item, re.IGNORECASE)
    if m:
        defn["references"] = {"table": _unquote(m.group(1)),
                              "columns": [_unquote(_tokens(p)[0]) for p in _split_top_level(m.group(2))
                                          if _tokens(p)]}
    for key, kw in (("on_delete", "DELETE"), ("on_update", "UPDATE")):
        mm = re.search(r"\bON\s+%s\s+(SET\s+NULL|SET\s+DEFAULT|NO\s+ACTION|CASCADE|RESTRICT)" % kw,
                       item, re.IGNORECASE)
        if mm:
            defn[key] = " ".join(mm.group(1).upper().split())
    defn["sql"] = item
    out["original_definition"] = defn
    return out


def _capture_drop_check(conn, op):
    table, name = op["table"], op["name"]
    if not table_exists(conn, table):
        return op
    items, _ = parse_table(conn, table)
    found = _named_constraints(items).get(name)
    if not found or found[1]["kind"] != "check":
        return op
    item = found[0]
    pos = re.search(r"\bCHECK\b", item, re.IGNORECASE)
    expr = _paren_content(item[pos.end():]) if pos else None
    out = dict(op)
    out["original_definition"] = {"name": name, "expression": expr, "sql": item}
    return out


def _capture_drop_index(conn, op):
    name = op["name"]
    row = conn.execute("SELECT tbl_name, sql FROM sqlite_master WHERE type='index' AND name=?",
                       (name,)).fetchone()
    if row is None or row[1] is None:
        return op
    cols = [r[2] for r in conn.execute("PRAGMA index_info(%s)" % quote_ident(name)).fetchall()]
    unique = bool(re.match(r"\s*CREATE\s+UNIQUE\b", row[1], re.IGNORECASE))
    out = dict(op)
    out["original_definition"] = {"name": name, "table": row[0], "columns": cols,
                                  "unique": unique, "sql": row[1]}
    return out


CAPTURE = {
    "drop_column": _capture_drop_column,
    "drop_foreign_key": _capture_drop_foreign_key,
    "drop_check_constraint": _capture_drop_check,
    "drop_index": _capture_drop_index,
}


def capture_metadata(conn, op):
    fn = CAPTURE.get(op["type"])
    if fn is None:
        return dict(op)
    try:
        return fn(conn, op)
    except (OperationError, sqlite3.Error):
        return dict(op)


def operation_event(event_name, op, version):
    otype = op["type"]
    if otype in ("create_index", "drop_index"):
        event = {"event": event_name, "type": otype, "name": op["name"]}
        if op.get("table"):
            event["table"] = op["table"]
    else:
        event = {"event": event_name, "type": otype, "table": op["table"]}
    if otype in ("add_foreign_key", "drop_foreign_key", "add_check_constraint", "drop_check_constraint"):
        event["name"] = op["name"]
    elif otype == "add_column":
        event["column"] = op["column"]["name"] if isinstance(op["column"], dict) else op["column"]
    elif otype in ("drop_column", "backfill_data"):
        event["column"] = op["column"]
    elif otype == "migrate_column_data":
        event["from_column"] = op["from_column"]
        event["to_column"] = op["to_column"]
    event["version"] = version
    return event


# --------------------------------------------------------------------------
# Rollback
# --------------------------------------------------------------------------

class RollbackError(Exception):
    """Error whose message is reported verbatim (after 'Error: ')."""
    pass


FK_VIOLATION_MSG = "cannot rollback: foreign key constraint violation"


def _placeholder(decl_type):
    aff = _affinity(decl_type)
    if aff in ("INTEGER", "REAL", "NUMERIC"):
        return "0"
    if aff == "TEXT":
        return "''"
    return "X''"


def _rb_create_table(conn, op):
    table = op["table"]
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    for child, _rows in _referencing_fks(conn, table):
        if child != table:
            raise RollbackError(FK_VIOLATION_MSG)
    conn.execute("DROP TABLE %s" % quote_ident(table))


def _rb_add_column(conn, op):
    table = op["table"]
    coldef = op["column"] if isinstance(op["column"], dict) else {"name": op["column"]}
    column = coldef["name"]
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    for child, rows in _referencing_fks(conn, table):
        if any(r[4] == column for r in rows):
            raise RollbackError(FK_VIOLATION_MSG)
    if column in [r[1] for r in table_columns(conn, table)]:
        # Dependent objects (indexes) on the column block the rollback.
        for name, sql in conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name=? "
                "AND sql IS NOT NULL", (table,)).fetchall():
            if coldef.get("unique") and name == "uq_%s_%s" % (table, column):
                continue  # created by the add_column operation itself
            cols = [r[2] for r in conn.execute("PRAGMA index_info(%s)" % quote_ident(name)).fetchall()]
            if column in cols or column in _index_columns_from_sql(sql):
                raise OperationError("cannot drop column '%s': index '%s' depends on it"
                                     % (column, name))
    op_drop_column(conn, {"type": "drop_column", "table": table, "column": column})


def _column_item_sql(defn):
    parts = [quote_ident(defn["name"])]
    if defn.get("type"):
        parts.append(defn["type"])
    if defn.get("not_null"):
        parts.append("NOT NULL")
    if defn.get("unique"):
        parts.append("UNIQUE")
    if defn.get("default") is not None:
        parts.append("DEFAULT " + _default_expr(str(defn["default"])))
    return " ".join(parts)


def _rb_drop_column(conn, op):
    table, column = op["table"], op["column"]
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    existing = [r[1] for r in table_columns(conn, table)]
    if column in existing:
        raise OperationError("column '%s' already exists in table '%s'" % (column, table))
    defn = op.get("original_definition")
    if isinstance(defn, str) and defn.strip():
        defn = {"type": defn.strip()}
    if not isinstance(defn, dict):
        defn = {}
    defn = dict(defn)
    defn["name"] = column
    if not isinstance(defn.get("type"), str):
        defn["type"] = "TEXT"
    if "not_null" not in defn and "nullable" in defn:
        defn["not_null"] = not defn["nullable"]
    item = op.get("original_sql") if isinstance(op.get("original_sql"), str) else None
    item = item or _column_item_sql(defn)
    items, suffix = parse_table(conn, table)
    col_items = [it for it in items if item_info(it)["kind"] == "column"]
    con_items = [it for it in items if item_info(it)["kind"] != "column"]
    new_items = col_items + [item] + con_items
    for c in op.get("dropped_constraints", []):
        cinf = item_info(c)
        if all(x in existing or x == column for x in cinf["columns"]) and c not in new_items:
            if cinf["kind"] == "foreign_key":
                m = re.search(r"\bREFERENCES\s+(\"(?:[^\"]|\"\")*\"|[A-Za-z_][A-Za-z0-9_$]*)", c, re.IGNORECASE)
                if m and not table_exists(conn, _unquote(m.group(1))):
                    continue
            new_items.append(c)

    needs_fill = defn.get("not_null") and defn.get("default") is None
    fill = _placeholder(defn.get("type")) if needs_fill else None
    extra = []
    data = op.get("original_data")
    use_temp = False
    if data and data.get("rows") and data.get("key") in existing:
        conn.execute("DROP TABLE IF EXISTS temp._rb_data")
        conn.execute("CREATE TEMP TABLE _rb_data (k, v)")
        conn.executemany("INSERT INTO temp._rb_data (k, v) VALUES (?, ?)", data["rows"])
        use_temp = True
        lookup = "(SELECT v FROM temp._rb_data WHERE k = _old.%s)" % quote_ident(data["key"])
        if fill is None and defn.get("default") is not None:
            fill = _default_expr(str(defn["default"]))
        extra.append((column, "COALESCE(%s, %s)" % (lookup, fill) if fill else lookup))
    elif fill is not None:
        extra.append((column, fill))
    indexes = []
    for sql in op.get("dropped_indexes", []):
        if all(c in existing or c == column for c in _index_columns_from_sql(sql)):
            m = re.match(r"\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?"
                         r"(\"(?:[^\"]|\"\")*\"|`[^`]*`|\[[^\]]*\]|[A-Za-z_][A-Za-z0-9_$]*)", sql, re.IGNORECASE)
            if m and conn.execute("SELECT 1 FROM sqlite_master WHERE name=?",
                                  (_unquote(m.group(1)),)).fetchone():
                continue
            indexes.append(sql)
    try:
        rebuild_table(conn, table, new_items, suffix, keep_columns=existing,
                      extra_values=extra, extra_objects=indexes)
    finally:
        if use_temp:
            conn.execute("DROP TABLE IF EXISTS temp._rb_data")


def _as_list(value):
    if value is None:
        return None
    if isinstance(value, str):
        return [p.strip() for p in value.split(",") if p.strip()]
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    return None


def _first(d, *keys):
    for k in keys:
        if isinstance(d, dict) and d.get(k) not in (None, "", []):
            return d[k]
    return None


def _parse_ref_string(text):
    """Parse 'table(col, ...)', 'table.col' or 'table' into (table, [cols])."""
    m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_$]*)\.([A-Za-z_][A-Za-z0-9_$]*)\s*$", text)
    if m:
        return m.group(1), [m.group(2)]
    m = re.match(r"\s*(\"(?:[^\"]|\"\")*\"|`[^`]*`|\[[^\]]*\]|[A-Za-z_][A-Za-z0-9_$]*)\s*(?:\(([^)]*)\))?\s*$",
                 text)
    if not m:
        return None, None
    cols = None
    if m.group(2) is not None:
        cols = [_unquote(_tokens(p)[0]) for p in _split_top_level(m.group(2)) if _tokens(p)]
    return _unquote(m.group(1)), cols


def _definition(op):
    """Return the stored original definition of a dropped object as a
    normalised dict, or None when nothing usable has been stored.

    Accepts definitions stored as a dict (various key spellings), as a raw
    SQL string, or as fields directly on the operation itself."""
    otype = op.get("type")
    raw = op.get("original_definition")
    if raw is None:
        raw = op.get("definition")
    if isinstance(raw, str):
        s = raw.strip()
        if otype == "drop_check_constraint":
            if re.search(r"\bCHECK\b", s, re.IGNORECASE):
                raw = {"sql": s}
            else:
                raw = {"expression": s}
        elif otype == "drop_index":
            raw = {"sql": s} if re.match(r"CREATE\b", s, re.IGNORECASE) else {"columns": s}
        elif otype == "drop_foreign_key":
            raw = {"sql": s}
        else:
            raw = {"type": s}
    if not isinstance(raw, dict):
        raw = {}
    # Fall back to fields stored directly on the operation.
    merged = {k: v for k, v in op.items() if k not in ("type", "original_definition", "definition")}
    merged.update(raw)
    defn = dict(merged)
    name = op.get("name")
    sql = defn.get("sql") if isinstance(defn.get("sql"), str) else None

    if otype == "drop_foreign_key":
        if sql:
            s = sql.strip()
            if not re.match(r"CONSTRAINT\b", s, re.IGNORECASE):
                if re.match(r"FOREIGN\s+KEY\b", s, re.IGNORECASE):
                    s = "CONSTRAINT %s %s" % (quote_ident(name), s)
                elif re.match(r"REFERENCES\b", s, re.IGNORECASE):
                    cols = _as_list(_first(defn, "columns", "column", "from_columns", "from_column"))
                    s = ("CONSTRAINT %s FOREIGN KEY (%s) %s"
                         % (quote_ident(name), ", ".join(quote_ident(c) for c in cols), s)) if cols else None
                else:
                    s = None
            sql = s
        ref = defn.get("references")
        rtable, rcols = None, None
        if isinstance(ref, dict):
            rtable = _first(ref, "table", "name")
            rcols = _as_list(_first(ref, "columns", "column"))
        elif isinstance(ref, str):
            rtable, rcols = _parse_ref_string(ref)
        rtable = rtable or _first(defn, "referenced_table", "references_table", "ref_table",
                                  "foreign_table", "parent_table", "to_table")
        rcols = rcols or _as_list(_first(defn, "referenced_columns", "references_columns", "ref_columns",
                                         "foreign_columns", "parent_columns", "to_columns",
                                         "referenced_column", "ref_column", "to_column"))
        cols = _as_list(_first(defn, "columns", "column", "from_columns", "from_column"))
        if sql and not rtable:
            m = re.search(r"\bREFERENCES\s+(\"(?:[^\"]|\"\")*\"|`[^`]*`|\[[^\]]*\]|[A-Za-z_][A-Za-z0-9_$]*)",
                          sql, re.IGNORECASE)
            if m:
                rtable = _unquote(m.group(1))
        if not sql and not (rtable and cols):
            return None
        out = {"name": name, "sql": sql, "columns": cols,
               "references": {"table": rtable, "columns": rcols or cols}}
        for key in ("on_delete", "on_update"):
            if isinstance(defn.get(key), str) and defn[key].strip():
                out[key] = " ".join(defn[key].upper().split())
        return out

    if otype == "drop_check_constraint":
        expr = _first(defn, "expression", "check", "expr", "condition", "check_expression")
        if not isinstance(expr, str):
            expr = None
        if expr and re.match(r"\s*CHECK\b", expr, re.IGNORECASE):
            sql, expr = expr, None
        if not expr and sql:
            pos = re.search(r"\bCHECK\b", sql, re.IGNORECASE)
            expr = _paren_content(sql[pos.end():]) if pos else None
        if not expr:
            return None
        return {"name": name, "expression": expr}

    if otype == "drop_index":
        cols = _as_list(_first(defn, "columns", "column"))
        table = _first(defn, "table", "table_name")
        if sql and not re.match(r"\s*CREATE\b", sql, re.IGNORECASE):
            sql = None
        if not sql and not (cols and table):
            return None
        return {"name": defn.get("name") or name, "table": table, "columns": cols,
                "unique": bool(defn.get("unique")), "sql": sql}

    return defn


def _rb_add_foreign_key(conn, op):
    op_drop_foreign_key(conn, {"type": "drop_foreign_key", "table": op["table"], "name": op["name"]})


def _rb_drop_foreign_key(conn, op):
    table, name = op["table"], op["name"]
    defn = _definition(op)
    if defn is None:
        raise RollbackError("cannot rollback: missing original definition of foreign key '%s'" % name)
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    items, suffix = parse_table(conn, table)
    if name in _named_constraints(items):
        raise OperationError("foreign key '%s' already exists on table '%s'" % (name, table))
    if defn.get("sql"):
        fk = defn["sql"]
    else:
        ref = defn["references"]
        fk = "CONSTRAINT %s FOREIGN KEY (%s) REFERENCES %s (%s)" % (
            quote_ident(name), ", ".join(quote_ident(c) for c in defn["columns"]),
            quote_ident(ref["table"]), ", ".join(quote_ident(c) for c in ref["columns"]))
        for key, kw in (("on_delete", "ON DELETE"), ("on_update", "ON UPDATE")):
            if defn.get(key):
                fk += " %s %s" % (kw, defn[key])
    ref_table = (defn.get("references") or {}).get("table")
    if ref_table and not table_exists(conn, ref_table):
        raise OperationError("referenced table '%s' does not exist" % ref_table)
    rebuild_table(conn, table, items + [fk], suffix)
    if conn.execute("PRAGMA foreign_key_check(%s)" % quote_ident(table)).fetchall():
        raise RollbackError(FK_VIOLATION_MSG)


def _rb_create_index(conn, op):
    name = op["name"]
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (name,)).fetchone() is None:
        raise OperationError("index '%s' does not exist" % name)
    conn.execute("DROP INDEX %s" % quote_ident(name))


def _rb_drop_index(conn, op):
    defn = _definition(op)
    if defn is None:
        raise RollbackError("cannot rollback: missing original definition of index '%s'" % op["name"])
    name = defn.get("name", op["name"])
    table = defn.get("table") or op.get("table")
    if table and not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone():
        raise OperationError("index '%s' already exists" % name)
    try:
        if defn.get("sql"):
            conn.execute(defn["sql"])
        else:
            conn.execute("CREATE %sINDEX %s ON %s (%s)" % (
                "UNIQUE " if defn.get("unique") else "", quote_ident(name), quote_ident(table),
                ", ".join(quote_ident(c) for c in defn["columns"])))
    except sqlite3.IntegrityError as e:
        raise OperationError("cannot re-create unique index '%s': %s" % (name, e))


def _rb_add_check(conn, op):
    op_drop_check_constraint(conn, {"type": "drop_check_constraint", "table": op["table"],
                                    "name": op["name"]})


def _rb_drop_check(conn, op):
    defn = _definition(op) or {}
    expr = defn.get("expression")
    if not expr:
        raise OperationError("original expression of check constraint '%s' is unknown" % op["name"])
    op_add_check_constraint(conn, {"type": "add_check_constraint", "table": op["table"],
                                   "name": op["name"], "expression": expr})


def _rb_migrate_column_data(conn, op):
    op_migrate_column_data(conn, {"type": "migrate_column_data", "table": op["table"],
                                  "from_column": op["to_column"], "to_column": op["from_column"]})


ROLLBACKS = {
    "create_table": _rb_create_table,
    "add_column": _rb_add_column,
    "drop_column": _rb_drop_column,
    "add_foreign_key": _rb_add_foreign_key,
    "drop_foreign_key": _rb_drop_foreign_key,
    "create_index": _rb_create_index,
    "drop_index": _rb_drop_index,
    "add_check_constraint": _rb_add_check,
    "drop_check_constraint": _rb_drop_check,
    "migrate_column_data": _rb_migrate_column_data,
}

# Operations that need metadata captured at apply time to be reversed.
NEEDS_DEFINITION = {"drop_foreign_key", "drop_index", "drop_check_constraint"}


def plan_rollback(version, operations, rollback_ops):
    """Return list of (kind, op) steps; kind is 'explicit' or 'auto'."""
    if rollback_ops is not None:
        return [("explicit", op) for op in rollback_ops]
    steps = []
    for op in reversed(operations):
        otype = op.get("type")
        if otype in NON_REVERSIBLE or otype not in ROLLBACKS:
            raise RollbackError("cannot rollback version %d: missing rollback_operations for %s"
                                % (version, otype))
        if otype in NEEDS_DEFINITION and _definition(op) is None:
            raise RollbackError("cannot rollback version %d: missing rollback_operations for %s"
                                % (version, otype))
        steps.append(("auto", op))
    return steps


def rollback_event(kind, op, version):
    if kind == "auto" and op["type"] == "migrate_column_data":
        swapped = dict(op)
        swapped["from_column"], swapped["to_column"] = op["to_column"], op["from_column"]
        return operation_event("operation_rolled_back", swapped, version)
    if kind == "auto" and op["type"] == "drop_index" and not op.get("table"):
        withtable = dict(op)
        table = (_definition(op) or {}).get("table")
        if table:
            withtable["table"] = table
        return operation_event("operation_rolled_back", withtable, version)
    return operation_event("operation_rolled_back", op, version)


def _fk_violation_counts(conn):
    """Count foreign key violations per (child table, parent table)."""
    counts = {}
    try:
        rows = conn.execute("PRAGMA foreign_key_check").fetchall()
    except sqlite3.OperationalError:
        return None
    for r in rows:
        counts[(r[0], r[2])] = counts.get((r[0], r[2]), 0) + 1
    return counts


def _fk_check_all(conn, baseline=None):
    """Fail if the rollback introduced foreign key violations.  Violations
    that already existed before the rollback (foreign key enforcement is
    disabled while tables are recreated) are not attributed to it."""
    counts = _fk_violation_counts(conn)
    if not counts:
        return
    baseline = baseline or {}
    for key, n in counts.items():
        if n > baseline.get(key, 0):
            raise RollbackError(FK_VIOLATION_MSG)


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


def get_depends_on(data):
    deps = data.get("depends_on")
    if not deps:
        return []
    out = []
    for d in deps:
        if d not in out:
            out.append(d)
    return out


def operation_applied_event(op, extra, version):
    if op["type"] in ("create_index", "drop_index"):
        event = {"event": "operation_applied", "type": op["type"], "name": op["name"]}
        if op["type"] == "create_index":
            event["table"] = op["table"]
    else:
        event = {"event": "operation_applied", "type": op["type"], "table": op["table"]}
    if op["type"] in ("add_foreign_key", "drop_foreign_key",
                      "add_check_constraint", "drop_check_constraint"):
        event["name"] = op["name"]
    elif op["type"] == "add_column":
        event["column"] = op["column"]["name"]
    elif op["type"] in ("drop_column", "backfill_data"):
        event["column"] = op["column"]
    elif op["type"] == "migrate_column_data":
        event["from_column"] = op["from_column"]
        event["to_column"] = op["to_column"]
    if extra:
        event.update(extra)
    event["version"] = version
    return event


def apply_migration(conn, data):
    """Apply one migration inside its own transaction; return the operation events."""
    version = data["version"]
    events = []
    stored_ops = []
    conn.execute("BEGIN")
    try:
        for op in data["operations"]:
            stored_ops.append(capture_metadata(conn, op))
            extra = OPERATIONS[op["type"]](conn, op)
            if op["type"] in DATA_OPERATIONS:
                check_foreign_keys(conn, op["table"])
            events.append(operation_applied_event(op, extra, version))
        rops = data.get("rollback_operations")
        conn.execute("INSERT INTO _migrations (version, description, operations, rollback_operations) "
                     "VALUES (?, ?, ?, ?)",
                     (version, data["description"], json.dumps(stored_ops),
                      json.dumps(rops) if rops is not None else None))
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    return events


def _fail_apply_error(e):
    if isinstance(e, ConstraintError):
        fail(str(e))
    if isinstance(e, OperationError):
        fail("invalid operation: %s" % e)
    fail("SQL error: %s" % e)


def _resolve_dependency_chain(data, migration_path, migrations_dir):
    """Return (order, {version: data}) of the target migration and its
    transitive dependencies, validated and topologically sorted."""
    version = data["version"]
    scanned, bad = scan_migrations_dir(migrations_dir)
    if scanned is None:
        fail("invalid migration file: %s" % bad)
    if "duplicate" in scanned and bad is not None:
        dup = scanned["duplicate"]
        fail("duplicate migration version %d" % dup)
    datas = {v: d for v, (p, d) in scanned.items()}
    datas[version] = data
    # Transitive closure of the target's dependencies.
    closure, stack = set(), [version]
    while stack:
        v = stack.pop()
        if v in closure:
            continue
        if v not in datas:
            fail("dependency version %d not found" % v)
        closure.add(v)
        stack.extend(get_depends_on(datas[v]))
    graph = {v: get_depends_on(datas[v]) for v in closure}
    problem = graph_problems(graph, [version])
    if problem:
        kind, info = problem
        if kind == "cycle":
            fail("circular dependency detected: cycle %s" % _cycle_text(info))
        if kind == "future":
            fail("migration version %d cannot depend on future version %d" % info)
        fail("dependency version %d not found" % info[1])
    order = topo_sort(graph)
    if order is None:
        fail("dependency resolution failed: conflicting requirements")
    for v in order:
        if v != version and not full_schema_ok(datas[v]):
            fail("invalid migration file: %s" % os.path.basename(scanned[v][0]))
    return order, datas


def cmd_migrate(migration_path, db_path, migrations_dir=None):
    data = load_migration(migration_path)
    version = data["version"]
    deps = get_depends_on(data)
    if version in deps:
        fail("circular dependency detected: cycle [%d, %d]" % (version, version))
    for d in deps:
        if d > version:
            fail("migration version %d cannot depend on future version %d" % (version, d))
    order, datas = [version], {version: data}
    if migrations_dir is not None:
        order, datas = _resolve_dependency_chain(data, migration_path, migrations_dir)

    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as e:
        fail("SQL error: %s" % e)

    try:
        # Foreign key enforcement is switched off for the duration of the
        # migration transaction because SQLite's table-recreation pattern
        # (drop + rename) would otherwise fire ON DELETE actions on child
        # tables.  Integrity is instead verified explicitly with
        # PRAGMA foreign_key_check after every operation that can affect it.
        conn.execute("PRAGMA foreign_keys = OFF")
        ensure_migrations_table(conn)
        row = conn.execute("SELECT 1 FROM _migrations WHERE version = ?", (version,)).fetchone()
        if row is not None:
            sys.stderr.write("Warning: Migration version %d already applied, skipping\n" % version)
            emit({"event": "migration_skipped", "version": version, "reason": "already_applied"})
            return 0
        applied = {r[0] for r in conn.execute("SELECT version FROM _migrations")}
        if migrations_dir is None:
            for d in deps:
                if d not in applied:
                    emit({"event": "dependency_check", "version": version, "depends_on": deps,
                          "status": "error", "message": "dependency version %d not found" % d})
                    fail("dependency version %d not found" % d)
            if deps:
                emit({"event": "dependency_check", "version": version, "depends_on": deps,
                      "status": "ok"})
        else:
            if deps:
                emit({"event": "dependency_check", "version": version, "depends_on": deps,
                      "status": "ok"})
            # Apply missing (transitive) dependencies first, in dependency order,
            # skipping the ones already applied.
            for v in order:
                if v == version:
                    continue
                if v in applied:
                    emit({"event": "migration_skipped", "version": v, "reason": "already_applied"})
                    continue
                dep_data = datas[v]
                emit({"event": "migration_started", "version": v,
                      "description": dep_data.get("description", "")})
                for ev in apply_migration(conn, dep_data):
                    emit(ev)
                emit({"event": "migration_complete", "version": v,
                      "operations_count": len(dep_data["operations"])})
                applied.add(v)

        if migrations_dir is not None:
            emit({"event": "migration_started", "version": version,
                  "description": data.get("description", "")})
        events = apply_migration(conn, data)
        for ev in events:
            emit(ev)
        emit({"event": "migration_complete", "version": version,
              "operations_count": len(data["operations"])})
        return 0
    except (OperationError, sqlite3.Error) as e:
        _fail_apply_error(e)
    finally:
        conn.close()


# --------------------------------------------------------------------------
# Dependency management
# --------------------------------------------------------------------------

def read_migration_file(path):
    """Parse and schema-validate a migration file; return data or None if invalid."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        validate_structure(data)
    except (ValueError, UnicodeDecodeError, OSError, SchemaError):
        return None
    return data


def validate_structure(data):
    """Light-weight check sufficient for dependency analysis."""
    if not isinstance(data, dict):
        raise SchemaError("migration must be a JSON object")
    version = data.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
        raise SchemaError("field 'version' must be a positive integer")
    ops = data.get("operations")
    if not isinstance(ops, list) or any(
            not isinstance(o, dict) or not isinstance(o.get("type"), str) for o in ops):
        raise SchemaError("field 'operations' must be an array of operations")
    if not isinstance(data.get("description", ""), str):
        raise SchemaError("field 'description' must be a string")
    deps = data.get("depends_on")
    if deps is not None:
        if not isinstance(deps, list) or any(
                isinstance(d, bool) or not isinstance(d, int) or d <= 0 for d in deps):
            raise SchemaError("field 'depends_on' must be an array of positive integers")


def full_schema_ok(data):
    try:
        validate_migration(data)
        return True
    except SchemaError:
        return False


def scan_migrations_dir(directory, on_discovered=None):
    """Return {version: (path, data)} for all JSON migrations in a directory."""
    if not os.path.isdir(directory):
        fail("migrations directory not found: %s" % directory)
    found = []
    for name in sorted(os.listdir(directory)):
        path = os.path.join(directory, name)
        if not name.lower().endswith(".json") or not os.path.isfile(path):
            continue
        data = read_migration_file(path)
        if data is None:
            return None, name
        found.append((data["version"], name, path, data))
    found.sort(key=lambda t: (t[0], t[1]))
    result = {}
    for version, name, path, data in found:
        if on_discovered:
            on_discovered(name, version)
        if version in result:
            return {"duplicate": version}, name
        result[version] = (path, data)
    return result, None


def find_cycle(graph, start_order):
    """DFS with white/gray/black colouring. Returns a cycle list or None.

    graph: {version: [dependency versions]} (edges to unknown nodes ignored)."""
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {v: WHITE for v in graph}
    for root in start_order:
        if color.get(root, BLACK) != WHITE:
            continue
        stack = [(root, iter(graph[root]))]
        path = [root]
        color[root] = GRAY
        while stack:
            node, it = stack[-1]
            advanced = False
            for nxt in it:
                if nxt not in graph:
                    continue
                if color[nxt] == GRAY:
                    idx = path.index(nxt)
                    return path[idx:] + [nxt]
                if color[nxt] == WHITE:
                    color[nxt] = GRAY
                    path.append(nxt)
                    stack.append((nxt, iter(graph[nxt])))
                    advanced = True
                    break
            if not advanced:
                color[node] = BLACK
                stack.pop()
                path.pop()
    return None


def topo_sort(graph):
    """Kahn's algorithm; ties broken by lowest version. Returns None on a cycle."""
    import heapq
    indeg = {v: 0 for v in graph}
    dependents = {v: [] for v in graph}
    for v, deps in graph.items():
        for d in set(deps):
            if d in graph:
                indeg[v] += 1
                dependents[d].append(v)
    heap = [v for v, n in indeg.items() if n == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        v = heapq.heappop(heap)
        order.append(v)
        for w in dependents[v]:
            indeg[w] -= 1
            if indeg[w] == 0:
                heapq.heappush(heap, w)
    if len(order) != len(graph):
        return None
    return order


def graph_problems(graph, priority=()):
    """Return the first problem in a dependency graph as (kind, info) or None."""
    order = list(priority) + sorted(v for v in graph if v not in priority)
    for v in order:
        for d in graph[v]:
            if d not in graph:
                return ("missing", (v, d))
    cycle = find_cycle(graph, order)
    if cycle:
        return ("cycle", cycle)
    for v in order:
        for d in graph[v]:
            if d > v:
                return ("future", (v, d))
    return None


def _cycle_text(cycle):
    return "[" + ", ".join(str(c) for c in cycle) + "]"


def cmd_validate(migration_path, migrations_dir=None):
    display = os.path.basename(migration_path)
    emit({"event": "validation_started", "migration_file": display})
    name = os.path.basename(migration_path)
    if not os.path.isfile(migration_path):
        emit({"event": "validation_complete", "status": "invalid"})
        fail("migration file not found: %s" % migration_path)
    data = read_migration_file(migration_path)
    if data is None:
        emit({"event": "validation_complete", "status": "invalid"})
        fail("invalid migration file: %s" % name)
    version = data["version"]
    deps = get_depends_on(data)

    def invalid(msg):
        emit({"event": "validation_complete", "version": version, "status": "invalid"})
        fail(msg)

    def report(problem):
        kind, info = problem
        if kind == "cycle":
            emit({"event": "circular_dependency_detected", "cycle": info, "status": "error"})
            invalid("circular dependency detected: cycle %s" % _cycle_text(info))
        if kind == "future":
            v, d = info
            emit({"event": "invalid_dependency", "version": v, "dependency": d, "status": "error",
                  "message": "migration version %d cannot depend on future version %d" % (v, d)})
            invalid("migration version %d cannot depend on future version %d" % (v, d))
        v, d = info
        emit({"event": "invalid_dependency", "version": v, "dependency": d, "status": "error",
              "message": "dependency version %d not found" % d})
        invalid("dependency version %d not found" % d)

    if migrations_dir is None:
        if deps:
            emit({"event": "dependency_check", "version": version, "depends_on": deps,
                  "status": "warning",
                  "message": "cannot verify dependencies without --migrations-dir"})
        if version in deps:
            report(("cycle", [version, version]))
        for d in deps:
            if d > version:
                report(("future", (version, d)))
        emit({"event": "validation_complete", "version": version, "status": "valid"})
        return 0

    scanned, bad = scan_migrations_dir(migrations_dir)
    if scanned is None:
        invalid("invalid migration file: %s" % bad)
    if "duplicate" in scanned and bad is not None:
        invalid("duplicate migration version %d" % scanned["duplicate"])
    graph = {v: get_depends_on(d) for v, (p, d) in scanned.items()}
    graph[version] = deps

    if deps:
        missing = [d for d in deps if d not in graph]
        if missing:
            emit({"event": "dependency_check", "version": version, "depends_on": deps,
                  "status": "error", "message": "dependency version %d not found" % missing[0]})
            invalid("dependency version %d not found" % missing[0])
        emit({"event": "dependency_check", "version": version, "depends_on": deps, "status": "ok"})

    # Cycles and forward dependencies reachable from the validated migration
    # first, then the remainder of the graph.
    cycle = find_cycle(graph, [version] + sorted(v for v in graph if v != version))
    if cycle:
        report(("cycle", cycle))
    for d in deps:
        if d > version:
            report(("future", (version, d)))
    problem = graph_problems(graph, [version])
    if problem:
        report(problem)
    emit({"event": "validation_complete", "version": version, "status": "valid"})
    return 0


def cmd_migrate_all(migrations_dir, db_path):
    emit({"event": "scan_started", "directory": migrations_dir})
    scanned, bad = scan_migrations_dir(
        migrations_dir,
        lambda name, v: emit({"event": "migration_discovered", "file": name, "version": v}))
    if scanned is None:
        fail("invalid migration file: %s" % bad)
    if "duplicate" in scanned and bad is not None:
        fail("duplicate migration version %d" % scanned["duplicate"])
    emit({"event": "scan_complete", "migrations_found": len(scanned)})
    emit({"event": "dependency_resolution_started"})
    graph = {v: get_depends_on(d) for v, (p, d) in scanned.items()}
    problem = graph_problems(graph)
    if problem:
        kind, info = problem
        if kind == "cycle":
            emit({"event": "circular_dependency_detected", "cycle": info, "status": "error"})
            fail("circular dependency detected: cycle %s" % _cycle_text(info))
        if kind == "future":
            fail("migration version %d cannot depend on future version %d" % info)
        fail("dependency version %d not found" % info[1])
    order = topo_sort(graph)
    if order is None:
        fail("dependency resolution failed: conflicting requirements")
    for v in order:
        if not full_schema_ok(scanned[v][1]):
            fail("invalid migration file: %s" % os.path.basename(scanned[v][0]))
    emit({"event": "dependency_resolved", "order": order})

    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as e:
        fail("SQL error: %s" % e)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        ensure_migrations_table(conn)
        applied = {r[0] for r in conn.execute("SELECT version FROM _migrations")}
        n_applied = n_skipped = 0
        for v in order:
            data = scanned[v][1]
            if v in applied:
                n_skipped += 1
                continue
            emit({"event": "migration_started", "version": v,
                  "description": data["description"]})
            events = apply_migration(conn, data)
            for ev in events:
                emit(ev)
            emit({"event": "migration_complete", "version": v,
                  "operations_count": len(data["operations"])})
            applied.add(v)
            n_applied += 1
        final = conn.execute("SELECT MAX(version) FROM _migrations").fetchone()[0]
        emit({"event": "batch_complete", "migrations_applied": n_applied,
              "migrations_skipped": n_skipped, "final_version": final if final is not None else 0})
        return 0
    except (OperationError, sqlite3.Error) as e:
        _fail_apply_error(e)
    finally:
        conn.close()


def _parse_dir_args(args, positional_names, usage):
    positional, mdir = [], None
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--migrations-dir":
            if i + 1 >= len(args):
                fail("missing value for --migrations-dir")
            mdir = args[i + 1]
            i += 1
        elif a.startswith("--migrations-dir="):
            mdir = a.split("=", 1)[1]
        elif a.startswith("--"):
            fail("unknown option: %s\n%s" % (a, usage))
        else:
            positional.append(a)
        i += 1
    if len(positional) != positional_names:
        fail(usage)
    return positional, mdir


def _load_json_list(text):
    if text is None:
        return None
    try:
        val = json.loads(text)
    except (ValueError, TypeError):
        return None
    return val if isinstance(val, list) else None


def _load_json(text):
    if text is None:
        return None
    if isinstance(text, (bytes, bytearray)):
        text = text.decode("utf-8", "replace")
    try:
        val = json.loads(text)
        if isinstance(val, str):
            val = json.loads(val)  # tolerate double-encoded JSON
        return val
    except (ValueError, TypeError):
        return None


def _valid_ops(value):
    return isinstance(value, list) and all(isinstance(o, dict) and isinstance(o.get("type"), str)
                                           for o in value)


def _load_stored_operations(ops_text, rops_text):
    """Return (operations, rollback_operations or None) of a stored migration.

    The operations column normally holds a JSON array; a JSON object holding
    'operations' (and optionally 'rollback_operations') is accepted as well."""
    ops_val = _load_json(ops_text)
    rops = None
    if isinstance(ops_val, dict):
        if ops_val.get("rollback_operations") is not None:
            rops = ops_val["rollback_operations"]
        ops_val = ops_val.get("operations")
    elif isinstance(ops_val, list):
        # Rollback operations may also be embedded as a marker entry.
        plain = []
        for o in ops_val:
            if isinstance(o, dict) and "type" not in o and o.get("rollback_operations") is not None:
                rops = o["rollback_operations"]
            else:
                plain.append(o)
        ops_val = plain
    column_rops = _load_json(rops_text)
    if isinstance(column_rops, dict):
        column_rops = column_rops.get("rollback_operations")
    if column_rops is not None:
        rops = column_rops
    ops = ops_val if isinstance(ops_val, list) else []
    if rops is not None and not _valid_ops(rops):
        rops = None
    ops = [o for o in ops if isinstance(o, dict)]
    return ops, rops


def cmd_rollback(db_path, to_version=None, count=None):
    if not os.path.isfile(db_path):
        fail("no migrations to rollback")
    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as e:
        fail("SQL error: %s" % e)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        if not table_exists(conn, MIGRATIONS_TABLE):
            fail("no migrations to rollback")
        ensure_migrations_table(conn)
        rows = conn.execute("SELECT version, description, operations, rollback_operations "
                            "FROM _migrations ORDER BY version DESC").fetchall()
        if not rows:
            fail("no migrations to rollback")
        versions = [r[0] for r in rows]
        if to_version is not None:
            if to_version != 0 and to_version not in versions:
                fail("version %d not found" % to_version)
            targets = [r for r in rows if r[0] > to_version]
        else:
            n = 1 if count is None else count
            targets = rows[:n]

        # Plan everything first so non-reversible migrations fail before any change.
        plans = []
        for version, description, ops_text, rops_text in targets:
            ops, rops = _load_stored_operations(ops_text, rops_text)
            plans.append((version, description, plan_rollback(version, ops, rops)))

        events = []
        fk_baseline = _fk_violation_counts(conn)
        conn.execute("BEGIN")
        try:
            for version, description, steps in plans:
                events.append({"event": "rollback_started", "version": version,
                               "description": description})
                for kind, op in steps:
                    if kind == "explicit":
                        OPERATIONS[op["type"]](conn, op)
                        if op["type"] in DATA_OPERATIONS:
                            check_foreign_keys(conn, op["table"])
                    else:
                        ROLLBACKS[op["type"]](conn, op)
                    events.append(rollback_event(kind, op, version))
                conn.execute("DELETE FROM _migrations WHERE version = ?", (version,))
                events.append({"event": "rollback_complete", "version": version})
            _fk_check_all(conn, fk_baseline)
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        remaining = conn.execute("SELECT MAX(version) FROM _migrations").fetchone()[0]
        for ev in events:
            emit(ev)
        emit({"event": "rollback_finished", "versions_rolled_back": [p[0] for p in plans],
              "final_version": remaining if remaining is not None else 0})
        return 0
    except RollbackError as e:
        fail(str(e))
    except ConstraintError as e:
        msg = str(e)
        if msg.startswith("foreign key violation"):
            fail(FK_VIOLATION_MSG)
        fail("rollback failed: %s" % msg)
    except OperationError as e:
        fail("rollback failed: %s" % e)
    except sqlite3.Error as e:
        fail("rollback failed: %s" % e)
    except SystemExit:
        raise
    except Exception as e:
        fail("rollback failed: %s" % e)
    finally:
        conn.close()


def _parse_int(value, opt):
    try:
        return int(value)
    except (TypeError, ValueError):
        fail("invalid value for %s: %s" % (opt, value))


def parse_rollback_args(args):
    usage = "usage: migration_tool.py rollback <database.db> [--to-version <version>] [--count <n>]"
    db_path, to_version, count = None, None, None
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--to-version", "--count") or a.startswith("--to-version=") or a.startswith("--count="):
            if "=" in a:
                opt, val = a.split("=", 1)
            else:
                opt = a
                if i + 1 >= len(args):
                    fail("missing value for %s" % opt)
                val = args[i + 1]
                i += 1
            n = _parse_int(val, opt)
            if opt == "--to-version":
                if n < 0:
                    fail("invalid value for --to-version: %s" % val)
                to_version = n
            else:
                if n <= 0:
                    fail("invalid value for --count: %s (must be a positive integer)" % val)
                count = n
        elif a.startswith("--"):
            fail("unknown option: %s\n%s" % (a, usage))
        elif db_path is None:
            db_path = a
        else:
            fail(usage)
        i += 1
    if db_path is None:
        fail(usage)
    return db_path, to_version, count


def main(argv):
    if len(argv) < 1:
        fail("usage: migration_tool.py migrate <migration.json> <database.db>")
    cmd = argv[0]
    if cmd == "migrate":
        usage = "usage: migration_tool.py migrate <migration.json> <database.db> [--migrations-dir <dir>]"
        pos, mdir = _parse_dir_args(argv[1:], 2, usage)
        return cmd_migrate(pos[0], pos[1], mdir)
    if cmd == "rollback":
        db_path, to_version, count = parse_rollback_args(argv[1:])
        return cmd_rollback(db_path, to_version, count)
    if cmd == "validate":
        usage = "usage: migration_tool.py validate <migration.json> [--migrations-dir <dir>]"
        pos, mdir = _parse_dir_args(argv[1:], 1, usage)
        return cmd_validate(pos[0], mdir)
    if cmd == "migrate-all":
        usage = "usage: migration_tool.py migrate-all --migrations-dir <dir> <database.db>"
        pos, mdir = _parse_dir_args(argv[1:], 1, usage)
        if mdir is None:
            fail(usage)
        return cmd_migrate_all(mdir, pos[0])
    fail("unknown command: %s" % cmd)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
