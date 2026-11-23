#!/usr/bin/env python3
"""Database migration tool for SQLite (schema, data, FKs, indexes, checks)."""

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


FK_ACTIONS = ("CASCADE", "RESTRICT", "SET NULL", "NO ACTION", "SET DEFAULT")


def _validate_column_list(op, field, where):
    cols = _require(op, field, where) if isinstance(op, dict) else op
    if not isinstance(cols, list):
        raise SchemaError("field '%s' must be an array in %s" % (field, where))
    if not cols:
        raise SchemaError("field '%s' must not be empty in %s" % (field, where))
    for c in cols:
        validate_identifier(c, "column", where)
    if len(set(cols)) != len(cols):
        raise SchemaError("duplicate column in field '%s' in %s" % (field, where))
    return list(cols)


def _validate_name(op, kind, where):
    name = _require(op, "name", where)
    validate_identifier(name, kind, where)
    return name


def _validate_fk_action(op, field, where):
    v = op.get(field)
    if v is None:
        return None
    if not isinstance(v, str):
        raise SchemaError("field '%s' must be a string in %s" % (field, where))
    norm = " ".join(v.upper().split())
    if norm not in FK_ACTIONS:
        raise SchemaError(
            "invalid value %s for field '%s' in %s (expected one of %s)"
            % (json.dumps(v), field, where, ", ".join(FK_ACTIONS)))
    return norm


def _v_add_foreign_key(op, otype, table, where):
    name = _validate_name(op, "foreign key", where)
    cols = _validate_column_list(op, "columns", where)
    ref = _require(op, "references", where)
    if not isinstance(ref, dict):
        raise SchemaError("field 'references' must be an object in %s" % where)
    rwhere = "field 'references' of %s" % where
    rtable = _require(ref, "table", rwhere)
    validate_identifier(rtable, "table", rwhere)
    rcols = _validate_column_list(ref, "columns", rwhere)
    if len(cols) != len(rcols):
        raise SchemaError(
            "number of columns (%d) does not match number of referenced "
            "columns (%d) in %s" % (len(cols), len(rcols), where))
    return {"type": otype, "table": table, "name": name, "columns": cols,
            "ref_table": rtable, "ref_columns": rcols,
            "on_delete": _validate_fk_action(op, "on_delete", where),
            "on_update": _validate_fk_action(op, "on_update", where)}


def _v_named(kind):
    def v(op, otype, table, where):
        return {"type": otype, "table": table,
                "name": _validate_name(op, kind, where)}
    return v


def _v_create_index(op, otype, table, where):
    name = _validate_name(op, "index", where)
    cols = _validate_column_list(op, "columns", where)
    unique = op.get("unique", False)
    if unique is None:
        unique = False
    if not _is_bool(unique):
        raise SchemaError("field 'unique' must be a boolean in %s" % where)
    return {"type": otype, "table": table, "name": name, "columns": cols,
            "unique": unique}


def _v_add_check(op, otype, table, where):
    name = _validate_name(op, "constraint", where)
    expr = _require(op, "expression", where)
    if not isinstance(expr, str) or not expr.strip():
        raise SchemaError(
            "field 'expression' must be a non-empty string in %s" % where)
    return {"type": otype, "table": table, "name": name,
            "expression": expr.strip()}


CONSTRAINT_VALIDATORS = {
    "add_foreign_key": _v_add_foreign_key,
    "drop_foreign_key": _v_named("foreign key"),
    "create_index": _v_create_index,
    "add_check_constraint": _v_add_check,
    "drop_check_constraint": _v_named("constraint"),
}


def validate_operation(op, index):
    where = "operation %d" % index
    if not isinstance(op, dict):
        raise SchemaError("%s must be an object" % where)
    otype = _require(op, "type", where)
    if not isinstance(otype, str):
        raise SchemaError("field 'type' must be a string in %s" % where)
    if otype == "drop_index":
        where = "operation %d (%s)" % (index, otype)
        name = _require(op, "name", where)
        validate_identifier(name, "index", where)
        return {"type": otype, "name": name}
    table = _require(op, "table", where)
    validate_identifier(table, "table", where)
    where = "operation %d (%s)" % (index, otype)

    if otype in CONSTRAINT_VALIDATORS:
        return CONSTRAINT_VALIDATORS[otype](op, otype, table, where)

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


# ---- schema text manipulation ---------------------------------------------

TOKEN_RE = re.compile(
    r'"(?:[^"]|"")*"|`(?:[^`]|``)*`|\[[^\]]*\]|\'(?:[^\']|\'\')*\'|\w+|\S')


def tokenize(text):
    return TOKEN_RE.findall(text)


def unquote(tok):
    if len(tok) >= 2:
        if tok[0] == '"' and tok[-1] == '"':
            return tok[1:-1].replace('""', '"')
        if tok[0] == '`' and tok[-1] == '`':
            return tok[1:-1].replace('``', '`')
        if tok[0] == '[' and tok[-1] == ']':
            return tok[1:-1]
    return tok


def _scan(sql):
    """Yield (index, char, depth) for characters outside quotes."""
    depth = 0
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch in "'\"`":
            j = i + 1
            while j < n:
                if sql[j] == ch:
                    if j + 1 < n and sql[j + 1] == ch:
                        j += 2
                        continue
                    break
                j += 1
            i = j + 1
            continue
        if ch == "[":
            j = sql.find("]", i)
            i = (j if j >= 0 else n) + 1
            continue
        if ch == "(":
            yield i, ch, depth
            depth += 1
        elif ch == ")":
            depth -= 1
            yield i, ch, depth
        else:
            yield i, ch, depth
        i += 1


def split_table_sql(sql):
    """Return (prefix, items, suffix) for a CREATE TABLE statement."""
    start = end = None
    for i, ch, depth in _scan(sql):
        if ch == "(" and depth == 0 and start is None:
            start = i
        elif ch == ")" and depth == 0 and start is not None:
            end = i
    if start is None or end is None:
        raise MigrationError("cannot parse table definition: %s" % sql)
    body = sql[start + 1:end]
    items = []
    last = 0
    for i, ch, depth in _scan(body):
        if ch == "," and depth == 0:
            items.append(body[last:i].strip())
            last = i + 1
    items.append(body[last:].strip())
    return sql[:start], [it for it in items if it], sql[end + 1:]


TABLE_CONSTRAINT_KW = ("CONSTRAINT", "PRIMARY", "UNIQUE", "CHECK", "FOREIGN")


def _paren_idents(tokens, pos):
    """Parse '( a, b )' starting at tokens[pos]; return (names, next_pos)."""
    names = []
    if pos >= len(tokens) or tokens[pos] != "(":
        return names, pos
    pos += 1
    depth = 1
    while pos < len(tokens) and depth:
        t = tokens[pos]
        if t == "(":
            depth += 1
        elif t == ")":
            depth -= 1
        elif t != "," and depth == 1:
            if not names or tokens[pos - 1] in ("(", ","):
                names.append(unquote(t))
        pos += 1
    return names, pos


def parse_item(item):
    """Classify a CREATE TABLE body item."""
    tokens = tokenize(item)
    if not tokens:
        return {"kind": "other", "sql": item, "tokens": tokens}
    first = tokens[0].upper()
    if first not in TABLE_CONSTRAINT_KW:
        return {"kind": "column", "name": unquote(tokens[0]), "sql": item,
                "tokens": tokens}
    name = None
    rest = tokens
    if first == "CONSTRAINT" and len(tokens) > 1:
        name = unquote(tokens[1])
        rest = tokens[2:]
    kw = rest[0].upper() if rest else ""
    info = {"kind": kw.lower() or "other", "name": name, "sql": item,
            "tokens": tokens, "columns": []}
    if kw == "FOREIGN":
        cols, pos = _paren_idents(rest, 2)
        info["kind"] = "foreign"
        info["columns"] = cols
        if pos < len(rest) and rest[pos].upper() == "REFERENCES":
            info["ref_table"] = unquote(rest[pos + 1]) if pos + 1 < len(rest) else None
            info["ref_columns"], _ = _paren_idents(rest, pos + 2)
    elif kw in ("PRIMARY", "UNIQUE"):
        pos = 2 if kw == "PRIMARY" else 1
        info["columns"], _ = _paren_idents(rest, pos)
    elif kw == "CHECK":
        info["columns"] = [unquote(t) for t in rest[1:]]
    return info


def get_table_sql(conn, table):
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    if not row or not row[0]:
        raise OperationError("table '%s' does not exist" % table)
    return row[0]


def table_items(conn, table):
    prefix, items, suffix = split_table_sql(get_table_sql(conn, table))
    return [parse_item(it) for it in items], suffix


def user_indexes(conn, table):
    """Return [(name, sql, [columns])] for explicitly created indexes."""
    out = []
    for idx in conn.execute("PRAGMA index_list(%s)" % quote_ident(table)).fetchall():
        origin = idx[3] if len(idx) > 3 else "c"
        if origin != "c":
            continue
        cols = [r[2] for r in conn.execute(
            "PRAGMA index_info(%s)" % quote_ident(idx[1])).fetchall()]
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (idx[1],)
        ).fetchone()
        if row and row[0]:
            out.append((idx[1], row[0], cols))
    return out


def rebuild_table(conn, table, items, suffix="", drop_column=None):
    """Recreate `table` with the given body items, preserving data/indexes."""
    indexes = [sql for name, sql, cols in user_indexes(conn, table)
               if drop_column is None or
               (drop_column not in cols and None not in cols)]
    new_cols = [it["name"] for it in items if it["kind"] == "column"]
    tmp = "_tmp_" + table
    n = 0
    while table_exists(conn, tmp):
        n += 1
        tmp = "_tmp_%s_%d" % (table, n)
    sql = "CREATE TABLE %s (%s)%s" % (
        quote_ident(tmp), ", ".join(it["sql"] for it in items), suffix)
    try:
        conn.execute(sql)
    except sqlite3.Error as e:
        raise MigrationError("cannot recreate table '%s': %s" % (table, e))
    col_list = ", ".join(quote_ident(c) for c in new_cols)
    try:
        conn.execute("INSERT INTO %s (%s) SELECT %s FROM %s"
                     % (quote_ident(tmp), col_list, col_list, quote_ident(table)))
    except sqlite3.IntegrityError as e:
        msg = str(e)
        if "CHECK" in msg.upper():
            raise MigrationError("check constraint violation: %s" % msg)
        raise MigrationError("constraint violation: %s" % msg)
    conn.execute("DROP TABLE %s" % quote_ident(table))
    conn.execute("ALTER TABLE %s RENAME TO %s" % (quote_ident(tmp), quote_ident(table)))
    for isql in indexes:
        conn.execute(isql)


def foreign_key_graph(conn):
    graph = {}
    for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        refs = set()
        for row in conn.execute(
                "PRAGMA foreign_key_list(%s)" % quote_ident(name)).fetchall():
            refs.add(row[2])
        graph[name] = refs
    return graph


# Foreign key violations that already existed before the migration started
# (e.g. rows inserted while enforcement was off).  Only violations introduced
# by the migration itself are reported.
_FK_BASELINE = {}
# Tables whose PRAGMA foreign_key_check already failed before the migration
# (e.g. a pre-existing foreign key mismatch); errors on them are tolerated.
_FK_BASELINE_ERRORS = set()


def _all_tables(conn):
    return [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]


def record_fk_baseline(conn):
    _FK_BASELINE.clear()
    _FK_BASELINE_ERRORS.clear()
    for t in _all_tables(conn):
        try:
            found = _fk_violations(conn, t)
        except sqlite3.Error:
            _FK_BASELINE_ERRORS.add(t)
            continue
        for key, rowids in found.items():
            _FK_BASELINE[key] = len(rowids)


def _fk_violations(conn, table=None):
    """Map (child, parent, from-columns) -> list of offending rows."""
    if table is None:
        rows = conn.execute("PRAGMA foreign_key_check").fetchall()
    else:
        rows = conn.execute(
            "PRAGMA foreign_key_check(%s)" % quote_ident(table)).fetchall()
    fkcols = {}
    out = {}
    for child, rowid, parent, fkid in rows:
        if child not in fkcols:
            cols = {}
            for r in conn.execute(
                    "PRAGMA foreign_key_list(%s)" % quote_ident(child)).fetchall():
                cols.setdefault(r[0], []).append(r[3])
            fkcols[child] = cols
        key = (child, parent, tuple(fkcols[child].get(fkid, ())))
        out.setdefault(key, []).append(rowid)
    return out


def check_foreign_keys(conn, tables):
    """Raise a descriptive error if any of `tables` has new FK violations."""
    for t in tables:
        if not table_exists(conn, t):
            continue
        try:
            found = _fk_violations(conn, t)
        except sqlite3.Error as e:
            if t in _FK_BASELINE_ERRORS:
                continue
            raise MigrationError("foreign key error on table '%s': %s" % (t, e))
        for key, rowids in found.items():
            if len(rowids) > _FK_BASELINE.get(key, 0):
                raise MigrationError(
                    "foreign key violation: referenced row in '%s' table does "
                    "not exist (table '%s', rowid %s)"
                    % (key[1], key[0], rowids[-1]))


def related_tables(conn, table):
    """`table` plus every table holding a foreign key that references it."""
    out = [table]
    for t, refs in foreign_key_graph(conn).items():
        if t != table and table in refs:
            out.append(t)
    return out


def op_drop_column(conn, op):
    table = op["table"]
    column = op["column"]
    if not table_exists(conn, table):
        raise OperationError("table '%s' does not exist" % table)
    items, suffix = table_items(conn, table)
    col_items = [it for it in items if it["kind"] == "column"]
    names = [it["name"] for it in col_items]
    if column not in names:
        raise OperationError(
            "column '%s' does not exist in table '%s'" % (column, table)
        )
    if len(col_items) == 1:
        raise OperationError(
            "cannot drop column '%s': it is the only column in table '%s'"
            % (column, table)
        )
    pk_names = [r[1] for r in table_columns(conn, table) if r[5]]
    if column in pk_names:
        raise OperationError(
            "cannot drop PRIMARY KEY column '%s' from table '%s'" % (column, table)
        )
    # Foreign keys are disabled during drop column (as with SQLite's native
    # ALTER TABLE DROP COLUMN, references from other tables do not block the
    # drop).  Tables whose foreign keys pointed at the dropped column end up
    # with a "foreign key mismatch"; that must not fail the migration.
    for other in _all_tables(conn):
        if other == table:
            continue
        for row in conn.execute(
                "PRAGMA foreign_key_list(%s)" % quote_ident(other)).fetchall():
            if row[2] == table and (row[4] == column or row[4] is None):
                _FK_BASELINE_ERRORS.add(other)
    keep = []
    for it in items:
        if it["kind"] == "column":
            if it["name"] == column:
                continue
        elif column in it.get("columns", []):
            continue
        keep.append(it)
    rebuild_table(conn, table, keep, suffix, drop_column=column)


# ---- foreign keys, indexes, check constraints -----------------------------

def _named_constraint(items, kind, name):
    for i, it in enumerate(items):
        if it["kind"] == kind and it.get("name") == name:
            return i
    return None


def _unique_sets(conn, table):
    sets = []
    pk = [r[1] for r in sorted(table_columns(conn, table), key=lambda r: r[5]) if r[5]]
    if pk:
        sets.append(set(pk))
    for idx in conn.execute("PRAGMA index_list(%s)" % quote_ident(table)).fetchall():
        if idx[2] and not (len(idx) > 4 and idx[4]):
            cols = [r[2] for r in conn.execute(
                "PRAGMA index_info(%s)" % quote_ident(idx[1])).fetchall()]
            sets.append(set(cols))
    return sets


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
        for nxt in graph.get(node, ()):
            stack.append((nxt, path + [nxt]))
    return None


def op_add_foreign_key(conn, op):
    table, name = op["table"], op["name"]
    rtable = op["ref_table"]
    _require_table(conn, table)
    if not table_exists(conn, rtable):
        raise MigrationError(
            "cannot add foreign key: referenced table '%s' does not exist" % rtable)
    items, suffix = table_items(conn, table)
    if _named_constraint(items, "foreign", name) is not None:
        raise MigrationError(
            "foreign key '%s' already exists on table '%s'" % (name, table))
    local = {r[1]: (r[2] or "").upper() for r in table_columns(conn, table)}
    remote = {r[1]: (r[2] or "").upper() for r in table_columns(conn, rtable)}
    for c in op["columns"]:
        if c not in local:
            raise MigrationError(
                "cannot add foreign key: column '%s.%s' does not exist"
                % (table, c))
    for c in op["ref_columns"]:
        if c not in remote:
            raise MigrationError(
                "cannot add foreign key: referenced column '%s.%s' does not exist"
                % (rtable, c))
    for c, rc in zip(op["columns"], op["ref_columns"]):
        if local[c] != remote[rc]:
            raise MigrationError(
                "cannot add foreign key: incompatible column types: '%s.%s' is "
                "%s but referenced column '%s.%s' is %s"
                % (table, c, local[c] or "untyped", rtable, rc,
                   remote[rc] or "untyped"))
    if set(op["ref_columns"]) not in _unique_sets(conn, rtable):
        raise MigrationError(
            "cannot add foreign key: referenced columns %s of table '%s' must be "
            "a primary key or have a unique constraint"
            % (", ".join("'%s'" % c for c in op["ref_columns"]), rtable))
    if rtable != table:
        path = _find_path(foreign_key_graph(conn), rtable, table)
        if path is not None:
            raise MigrationError(
                "circular foreign key dependency: %s"
                % " -> ".join([table] + path))
    sql = "CONSTRAINT %s FOREIGN KEY (%s) REFERENCES %s (%s)" % (
        quote_ident(name),
        ", ".join(quote_ident(c) for c in op["columns"]),
        quote_ident(rtable),
        ", ".join(quote_ident(c) for c in op["ref_columns"]))
    if op["on_delete"]:
        sql += " ON DELETE " + op["on_delete"]
    if op["on_update"]:
        sql += " ON UPDATE " + op["on_update"]
    items.append(parse_item(sql))
    rebuild_table(conn, table, items, suffix)
    check_foreign_keys(conn, [table])


def op_drop_foreign_key(conn, op):
    table, name = op["table"], op["name"]
    _require_table(conn, table)
    items, suffix = table_items(conn, table)
    i = _named_constraint(items, "foreign", name)
    if i is None:
        raise MigrationError(
            "foreign key '%s' does not exist on table '%s'" % (name, table))
    del items[i]
    rebuild_table(conn, table, items, suffix)


def op_create_index(conn, op):
    table, name = op["table"], op["name"]
    _require_table(conn, table)
    row = conn.execute(
        "SELECT type FROM sqlite_master WHERE name=?", (name,)).fetchone()
    if row is not None:
        if row[0] == "index":
            raise MigrationError("index '%s' already exists" % name)
        raise MigrationError(
            "cannot create index '%s': a %s with that name already exists"
            % (name, row[0]))
    cols = {r[1] for r in table_columns(conn, table)}
    for c in op["columns"]:
        if c not in cols:
            raise MigrationError(
                "cannot create index '%s': column '%s' does not exist in table '%s'"
                % (name, c, table))
    try:
        conn.execute("CREATE %sINDEX %s ON %s (%s)" % (
            "UNIQUE " if op["unique"] else "", quote_ident(name),
            quote_ident(table), ", ".join(quote_ident(c) for c in op["columns"])))
    except sqlite3.IntegrityError as e:
        raise MigrationError(
            "cannot create unique index '%s': duplicate values exist in table "
            "'%s' (%s)" % (name, table, e))


def op_drop_index(conn, op):
    name = op["name"]
    row = conn.execute(
        "SELECT sql, tbl_name FROM sqlite_master WHERE type='index' AND name=?",
        (name,)).fetchone()
    if row is None:
        raise MigrationError("index '%s' does not exist" % name)
    if row[0] is None:
        raise MigrationError(
            "cannot drop index '%s': it is an internal index created by a "
            "table constraint" % name)
    conn.execute("DROP INDEX %s" % quote_ident(name))
    op["_table"] = row[1]


def op_add_check_constraint(conn, op):
    table, name, expr = op["table"], op["name"], op["expression"]
    _require_table(conn, table)
    items, suffix = table_items(conn, table)
    if _named_constraint(items, "check", name) is not None:
        raise MigrationError(
            "check constraint '%s' already exists on table '%s'" % (name, table))
    _check_expression(conn, table, expr)
    try:
        bad = conn.execute("SELECT COUNT(*) FROM %s WHERE NOT (%s)"
                           % (quote_ident(table), expr)).fetchone()[0]
    except sqlite3.Error as e:
        raise OperationError("invalid SQL expression '%s': %s" % (expr, e))
    if bad:
        raise MigrationError(
            "check constraint violation: %d existing row(s) in table '%s' do not "
            "satisfy constraint '%s' (%s)" % (bad, table, name, expr))
    items.append(parse_item("CONSTRAINT %s CHECK (%s)" % (quote_ident(name), expr)))
    rebuild_table(conn, table, items, suffix)


def op_drop_check_constraint(conn, op):
    table, name = op["table"], op["name"]
    _require_table(conn, table)
    items, suffix = table_items(conn, table)
    i = _named_constraint(items, "check", name)
    if i is None:
        raise MigrationError(
            "check constraint '%s' does not exist on table '%s'" % (name, table))
    del items[i]
    rebuild_table(conn, table, items, suffix)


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
        msg = str(e)
        if "CHECK" in msg.upper():
            raise MigrationError("check constraint violation: %s" % msg)
        if "FOREIGN KEY" in msg.upper():
            raise MigrationError("foreign key violation: %s" % msg)
        raise OperationError("constraint violation: %s" % msg)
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
    "add_foreign_key": op_add_foreign_key,
    "drop_foreign_key": op_drop_foreign_key,
    "create_index": op_create_index,
    "drop_index": op_drop_index,
    "add_check_constraint": op_add_check_constraint,
    "drop_check_constraint": op_drop_check_constraint,
}

DATA_OPERATIONS = ("transform_data", "migrate_column_data", "backfill_data")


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
        # Foreign key enforcement is verified explicitly with
        # PRAGMA foreign_key_check after each relevant operation.  Automatic
        # enforcement stays off during the migration transaction because the
        # table-recreation pattern (DROP TABLE) would otherwise fire ON DELETE
        # actions on child tables.  PRAGMA foreign_keys cannot be toggled
        # inside a transaction, so it is set once here.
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

        record_fk_baseline(conn)
        conn.execute("BEGIN")
        try:
            for op in migration["operations"]:
                OPERATIONS[op["type"]](conn, op)
                if op["type"] in DATA_OPERATIONS:
                    check_foreign_keys(conn, related_tables(conn, op["table"]))
                event = {"event": "operation_applied", "type": op["type"]}
                if op["type"] in ("create_index", "drop_index"):
                    event["name"] = op["name"]
                    if "table" in op:
                        event["table"] = op["table"]
                else:
                    event["table"] = op["table"]
                    if "name" in op:
                        event["name"] = op["name"]
                if op["type"] == "add_column":
                    event["column"] = op["column"]["name"]
                elif op["type"] in ("drop_column", "backfill_data"):
                    event["column"] = op["column"]
                elif op["type"] == "migrate_column_data":
                    event["from_column"] = op["from_column"]
                    event["to_column"] = op["to_column"]
                event["version"] = version
                emit(event)
            touched = {op.get("table") for op in migration["operations"]}
            graph = foreign_key_graph(conn)
            final = [t for t, refs in graph.items()
                     if t in touched or (refs & touched)]
            check_foreign_keys(conn, final)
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
