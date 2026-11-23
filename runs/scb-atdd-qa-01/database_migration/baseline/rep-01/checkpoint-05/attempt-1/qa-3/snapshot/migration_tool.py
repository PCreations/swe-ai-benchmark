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
# When set, structural checks irrelevant to dependency validation are relaxed.
_LENIENT = [False]


class MigrationError(Exception):
    """Error that should be reported to the user with exit code 1."""


class SchemaError(MigrationError):
    def __init__(self, msg):
        super().__init__("invalid migration schema: " + msg)


class OperationError(MigrationError):
    def __init__(self, msg):
        super().__init__("invalid operation: " + msg)


class ForeignKeyViolation(MigrationError):
    """A foreign key constraint would be (or is) violated."""


class RollbackFKError(MigrationError):
    def __init__(self):
        super().__init__("cannot rollback: foreign key constraint violation")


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
        if not cols and not _LENIENT[0]:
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
    rollback = data.get("rollback_operations")
    if rollback is not None:
        if not isinstance(rollback, list):
            raise SchemaError("field 'rollback_operations' must be an array")
        rparsed = []
        for i, op in enumerate(rollback):
            try:
                rparsed.append(validate_operation(op, i))
            except SchemaError as e:
                msg = str(e)[len("invalid migration schema: "):]
                raise SchemaError(msg.replace("operation %d" % i,
                                              "rollback operation %d" % i, 1))
        rollback = rparsed
    depends_on = data.get("depends_on")
    if depends_on is None:
        depends_on = []
    if not isinstance(depends_on, list):
        raise SchemaError("field 'depends_on' must be an array")
    deps = []
    for d in depends_on:
        if _is_bool(d) or not isinstance(d, int) or d <= 0:
            raise SchemaError("field 'depends_on' must contain positive integers")
        if d not in deps:
            deps.append(d)
    return {"version": version, "description": description, "operations": parsed,
            "rollback_operations": rollback, "depends_on": deps}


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
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? COLLATE NOCASE", (table,)
    ).fetchone()
    return row is not None


def canonical_table_name(conn, table):
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=? COLLATE NOCASE",
        (table,)).fetchone()
    return row[0] if row else table


def table_columns(conn, table):
    return conn.execute("PRAGMA table_info(%s)" % quote_ident(table)).fetchall()


def read_table_schema(conn, table):
    """Reconstruct column definitions of an existing table."""
    info = table_columns(conn, table)
    sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=? COLLATE NOCASE", (table,)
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
        "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
        "operations TEXT NOT NULL, "
        "rollback_operations TEXT)"
    )
    # Upgrade a _migrations table created by an earlier version of the tool.
    cols = [r[1] for r in table_columns(conn, MIGRATIONS_TABLE)]
    if "operations" not in cols:
        conn.execute("ALTER TABLE _migrations ADD COLUMN operations TEXT")
    if "rollback_operations" not in cols:
        conn.execute("ALTER TABLE _migrations ADD COLUMN rollback_operations TEXT")
    if "depends_on" not in cols:
        conn.execute("ALTER TABLE _migrations ADD COLUMN depends_on TEXT")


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
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=? COLLATE NOCASE", (table,)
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


def _has_rowid_alias(conn, table):
    pk = [r for r in table_columns(conn, table) if r[5]]
    return len(pk) == 1 and (pk[0][2] or "").upper() == "INTEGER"


def rebuild_table(conn, table, items, suffix="", drop_column=None, extra=None,
                  extra_indexes=()):
    """Recreate `table` with the given body items, preserving data/indexes.

    `extra` is an optional (column, select_expression) pair for a column that
    does not exist in the current table; the expression may reference the
    source table as `_src`.
    """
    table = canonical_table_name(conn, table)
    indexes = [sql for name, sql, cols in user_indexes(conn, table)
               if drop_column is None or
               (drop_column not in cols and None not in cols)]
    indexes.extend(extra_indexes)
    new_cols = [it["name"] for it in items if it["kind"] == "column"]
    keep_rowid = ("WITHOUT ROWID" not in " ".join(suffix.upper().split())
                  and not _has_rowid_alias(conn, table))
    src_cols = [c for c in new_cols if extra is None or c != extra[0]]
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
    dst = [quote_ident(c) for c in src_cols]
    sel = ["_src.%s" % quote_ident(c) for c in src_cols]
    if extra is not None:
        dst.append(quote_ident(extra[0]))
        sel.append(extra[1])
    if keep_rowid:
        dst.insert(0, "rowid")
        sel.insert(0, "_src.rowid")
    try:
        conn.execute("INSERT INTO %s (%s) SELECT %s FROM %s AS _src"
                     % (quote_ident(tmp), ", ".join(dst), ", ".join(sel),
                        quote_ident(table)))
    except sqlite3.IntegrityError as e:
        msg = str(e)
        if "CHECK" in msg.upper():
            raise MigrationError("check constraint violation: %s" % msg)
        raise MigrationError("constraint violation: %s" % msg)
    triggers = [r[0] for r in conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='trigger' AND tbl_name=? COLLATE NOCASE "
        "AND sql IS NOT NULL", (table,)).fetchall()]
    seq = None
    if table_exists(conn, "sqlite_sequence"):
        row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name=? COLLATE NOCASE",
                           (table,)).fetchone()
        seq = row[0] if row else None
    conn.execute("DROP TABLE %s" % quote_ident(table))
    conn.execute("ALTER TABLE %s RENAME TO %s" % (quote_ident(tmp), quote_ident(table)))
    for isql in indexes:
        conn.execute(isql)
    for tsql in triggers:
        try:
            conn.execute(tsql)
        except sqlite3.Error:
            pass
    if seq is not None and table_exists(conn, "sqlite_sequence"):
        row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name=? COLLATE NOCASE",
                           (table,)).fetchone()
        if row is None:
            if "AUTOINCREMENT" in get_table_sql(conn, table).upper():
                conn.execute("INSERT INTO sqlite_sequence (name, seq) "
                             "VALUES (?, ?)", (table, seq))
        elif row[0] is None or row[0] < seq:
            conn.execute("UPDATE sqlite_sequence SET seq=? WHERE name=? COLLATE NOCASE",
                         (seq, table))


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
            raise ForeignKeyViolation("foreign key error on table '%s': %s" % (t, e))
        for key, rowids in found.items():
            if len(rowids) > _FK_BASELINE.get(key, 0):
                raise ForeignKeyViolation(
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
    # Any foreign key definition left dangling by the drop (a "foreign key
    # mismatch") is tolerated, just like SQLite's native DROP COLUMN with
    # foreign keys disabled.
    for t in _all_tables(conn):
        try:
            _fk_violations(conn, t)
        except sqlite3.Error:
            _FK_BASELINE_ERRORS.add(t)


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
            raise ForeignKeyViolation("foreign key violation: %s" % msg)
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
NON_REVERSIBLE = ("transform_data", "backfill_data")


def operation_event(op, event_name, version):
    event = {"event": event_name, "type": op["type"]}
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
    return event


# --------------------------------------------------------------------------
# Rollback metadata capture (performed before an operation is applied)
# --------------------------------------------------------------------------

def _encode_value(v):
    if isinstance(v, bytes):
        return {"__blob__": v.hex()}
    return v


def _decode_value(v):
    if isinstance(v, dict) and "__blob__" in v:
        return bytes.fromhex(v["__blob__"])
    return v


def capture_metadata(conn, op):
    """Return a JSON-serialisable copy of `op` with rollback metadata."""
    stored = json.loads(json.dumps(op))
    otype = op["type"]
    try:
        if otype == "drop_column":
            table, column = op["table"], op["column"]
            if not table_exists(conn, table):
                return stored
            items, _ = table_items(conn, table)
            col_items = [it for it in items if it["kind"] == "column"]
            pos = next((i for i, it in enumerate(col_items)
                        if it["name"] == column), None)
            if pos is None:
                return stored
            columns, _ = read_table_schema(conn, table)
            cdef = next(c for c in columns if c["name"] == column)
            stored["original_definition"] = {
                "name": column,
                "type": cdef["type"],
                "not_null": cdef["not_null"],
                "default": cdef["default"],
                "primary_key": cdef["primary_key"],
                "unique": cdef["unique"],
            }
            stored["original_sql"] = col_items[pos]["sql"]
            stored["original_position"] = pos
            stored["removed_constraints"] = [
                it["sql"] for it in items
                if it["kind"] != "column" and column in it.get("columns", [])]
            stored["removed_indexes"] = [
                sql for name, sql, cols in user_indexes(conn, table)
                if column in cols or None in cols]
            rows = conn.execute("SELECT rowid, %s FROM %s" % (
                quote_ident(column), quote_ident(table))).fetchall()
            stored["original_data"] = [[r[0], _encode_value(r[1])] for r in rows]
        elif otype == "drop_foreign_key":
            if not table_exists(conn, op["table"]):
                return stored
            items, _ = table_items(conn, op["table"])
            i = _named_constraint(items, "foreign", op["name"])
            if i is not None:
                it = items[i]
                stored["original_definition"] = {
                    "name": op["name"],
                    "columns": it.get("columns", []),
                    "references": {"table": it.get("ref_table"),
                                   "columns": it.get("ref_columns", [])},
                    "sql": it["sql"],
                }
        elif otype == "drop_check_constraint":
            if not table_exists(conn, op["table"]):
                return stored
            items, _ = table_items(conn, op["table"])
            i = _named_constraint(items, "check", op["name"])
            if i is not None:
                it = items[i]
                m = re.search(r"\bCHECK\s*\((.*)\)\s*$", it["sql"], re.I | re.S)
                stored["original_definition"] = {
                    "name": op["name"],
                    "expression": m.group(1).strip() if m else None,
                    "sql": it["sql"],
                }
        elif otype == "drop_index":
            row = conn.execute(
                "SELECT sql, tbl_name FROM sqlite_master "
                "WHERE type='index' AND name=?", (op["name"],)).fetchone()
            if row is not None and row[0]:
                cols = [r[2] for r in conn.execute(
                    "PRAGMA index_info(%s)" % quote_ident(op["name"])).fetchall()]
                unique = bool(re.match(r"^\s*CREATE\s+UNIQUE\b", row[0], re.I))
                stored["table"] = row[1]
                stored["original_definition"] = {
                    "name": op["name"], "table": row[1], "columns": cols,
                    "unique": unique, "sql": row[0],
                }
    except (sqlite3.Error, MigrationError, StopIteration):
        pass
    return stored


# --------------------------------------------------------------------------
# Rollback operations
# --------------------------------------------------------------------------

class RollbackFailed(MigrationError):
    def __init__(self, msg):
        super().__init__("rollback failed: " + msg)


class MissingRollback(MigrationError):
    def __init__(self, version, otype):
        super().__init__("cannot rollback version %d: missing rollback_operations "
                         "for %s" % (version, otype))


def _strip_prefix(msg):
    for p in ("invalid operation: ", "rollback failed: "):
        if msg.startswith(p):
            return msg[len(p):]
    return msg


def _fk_refs_to(conn, table, column=None, exclude_self=True):
    """Foreign keys (in any table) that reference `table` (and `column`)."""
    out = []
    for other in _all_tables(conn):
        if exclude_self and other == table:
            continue
        for row in conn.execute(
                "PRAGMA foreign_key_list(%s)" % quote_ident(other)).fetchall():
            if row[2] != table:
                continue
            if column is None or row[4] == column or (
                    row[4] is None and column in
                    [r[1] for r in table_columns(conn, table) if r[5]]):
                out.append(other)
    return out


def rb_create_table(conn, op):
    table = op["table"]
    if not table_exists(conn, table):
        raise RollbackFailed("table '%s' does not exist" % table)
    if _fk_refs_to(conn, table):
        raise RollbackFKError()
    conn.execute("DROP TABLE %s" % quote_ident(table))


def _drop_column_checked(conn, table, column, auto_index=None):
    if not table_exists(conn, table):
        raise RollbackFailed("table '%s' does not exist" % table)
    if column not in [r[1] for r in table_columns(conn, table)]:
        raise RollbackFailed(
            "column '%s' does not exist in table '%s'" % (column, table))
    if _fk_refs_to(conn, table, column):
        raise RollbackFKError()
    items, _ = table_items(conn, table)
    for it in items:
        if it["kind"] == "foreign" and column in it.get("columns", []):
            raise RollbackFKError()
    for name, sql, cols in user_indexes(conn, table):
        if column in cols or None in cols:
            if name == auto_index:
                conn.execute("DROP INDEX %s" % quote_ident(name))
                continue
            raise RollbackFailed(
                "cannot drop column '%s': index '%s' depends on it"
                % (column, name))
    op_drop_column(conn, {"table": table, "column": column})


def rb_add_column(conn, op):
    col = op["column"]
    name = col["name"] if isinstance(col, dict) else col
    _drop_column_checked(conn, op["table"], name,
                         auto_index="uq_%s_%s" % (op["table"], name))


def _zero_value_sql(ctype):
    ctype = (ctype or "").upper()
    if ctype == "INTEGER":
        return "0"
    if ctype == "REAL":
        return "0.0"
    if ctype == "BLOB":
        return "X''"
    return "''"


def rb_drop_column(conn, op):
    table, column = op["table"], op["column"]
    if not table_exists(conn, table):
        raise RollbackFailed("table '%s' does not exist" % table)
    items, suffix = table_items(conn, table)
    col_items = [i for i, it in enumerate(items) if it["kind"] == "column"]
    if column in [items[i]["name"] for i in col_items]:
        raise RollbackFailed(
            "column '%s' already exists in table '%s'" % (column, table))
    odef = op.get("original_definition") or {}
    col_sql = op.get("original_sql")
    if not col_sql:
        ctype = odef.get("type") or "TEXT"
        col_sql = column_sql({
            "name": column, "type": ctype,
            "primary_key": False, "auto_increment": False,
            "not_null": bool(odef.get("not_null")),
            "unique": bool(odef.get("unique")),
            "default": None if odef.get("default") is None else str(odef["default"]),
        })
    pos = op.get("original_position")
    if not isinstance(pos, int) or pos >= len(col_items):
        insert_at = (col_items[-1] + 1) if col_items else 0
    else:
        insert_at = col_items[max(pos, 0)]
    items.insert(insert_at, parse_item(col_sql))
    for csql in op.get("removed_constraints") or []:
        items.append(parse_item(csql))

    # Fallback value for rows without preserved data.
    default = odef.get("default")
    if default is not None:
        fallback = "(%s)" % default
    elif odef.get("not_null"):
        fallback = _zero_value_sql(odef.get("type"))
    else:
        fallback = "NULL"
    data = op.get("original_data")
    if data:
        conn.execute("DROP TABLE IF EXISTS temp._rb_restore")
        conn.execute("CREATE TEMP TABLE _rb_restore (rid INTEGER PRIMARY KEY, val)")
        conn.executemany("INSERT OR REPLACE INTO temp._rb_restore VALUES (?, ?)",
                         [(r[0], _decode_value(r[1])) for r in data])
        expr = ("CASE WHEN EXISTS (SELECT 1 FROM temp._rb_restore WHERE rid = "
                "_src.rowid) THEN (SELECT val FROM temp._rb_restore WHERE rid = "
                "_src.rowid) ELSE %s END" % fallback)
    else:
        expr = fallback
    try:
        rebuild_table(conn, table, items, suffix, extra=(column, expr),
                      extra_indexes=op.get("removed_indexes") or [])
    finally:
        if data:
            conn.execute("DROP TABLE IF EXISTS temp._rb_restore")
    check_foreign_keys(conn, [table])


def rb_add_foreign_key(conn, op):
    op_drop_foreign_key(conn, op)


def _readd_constraint(conn, op, kind):
    table, name = op["table"], op["name"]
    _require_table(conn, table)
    items, suffix = table_items(conn, table)
    if _named_constraint(items, kind, name) is not None:
        raise RollbackFailed("%s '%s' already exists on table '%s'" % (
            "foreign key" if kind == "foreign" else "check constraint",
            name, table))
    odef = op["original_definition"]
    if kind == "check":
        expr = odef.get("expression")
        if expr:
            _check_expression(conn, table, expr)
            bad = conn.execute("SELECT COUNT(*) FROM %s WHERE NOT (%s)"
                               % (quote_ident(table), expr)).fetchone()[0]
            if bad:
                raise RollbackFailed(
                    "check constraint violation: %d existing row(s) in table '%s' "
                    "do not satisfy constraint '%s' (%s)" % (bad, table, name, expr))
    items.append(parse_item(odef["sql"]))
    rebuild_table(conn, table, items, suffix)
    if kind == "foreign":
        check_foreign_keys(conn, [table])


def rb_drop_foreign_key(conn, op):
    _readd_constraint(conn, op, "foreign")


def rb_create_index(conn, op):
    name = op["name"]
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?",
                       (name,)).fetchone()
    if row is None:
        raise RollbackFailed("index '%s' does not exist" % name)
    conn.execute("DROP INDEX %s" % quote_ident(name))


def rb_drop_index(conn, op):
    odef = op["original_definition"]
    name = op["name"]
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone():
        raise RollbackFailed("index '%s' already exists" % name)
    if not table_exists(conn, odef["table"]):
        raise RollbackFailed("table '%s' does not exist" % odef["table"])
    try:
        conn.execute(odef["sql"])
    except sqlite3.IntegrityError as e:
        raise RollbackFailed("cannot re-create unique index '%s': %s" % (name, e))


def rb_add_check_constraint(conn, op):
    op_drop_check_constraint(conn, op)


def rb_drop_check_constraint(conn, op):
    _readd_constraint(conn, op, "check")


def rb_migrate_column_data(conn, op):
    table = op["table"]
    _require_table(conn, table)
    cols = _column_types(conn, table)
    src, dst = op["to_column"], op["from_column"]
    _require_column(cols, table, src)
    _require_column(cols, table, dst)
    _run_update(conn, "UPDATE %s SET %s = %s"
                % (quote_ident(table), quote_ident(dst), quote_ident(src)))


ROLLBACKS = {
    "create_table": rb_create_table,
    "add_column": rb_add_column,
    "drop_column": rb_drop_column,
    "add_foreign_key": rb_add_foreign_key,
    "drop_foreign_key": rb_drop_foreign_key,
    "create_index": rb_create_index,
    "drop_index": rb_drop_index,
    "add_check_constraint": rb_add_check_constraint,
    "drop_check_constraint": rb_drop_check_constraint,
    "migrate_column_data": rb_migrate_column_data,
}

NEEDS_DEFINITION = ("drop_foreign_key", "drop_index", "drop_check_constraint")


def rollback_event(op, version):
    if op["type"] == "migrate_column_data":
        op = dict(op, from_column=op["to_column"], to_column=op["from_column"])
    if op["type"] == "add_column" and isinstance(op.get("column"), str):
        op = dict(op, column={"name": op["column"]})
    return operation_event(op, "operation_rolled_back", version)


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
    for dep in migration["depends_on"]:
        if dep == version:
            raise MigrationError("circular dependency detected: cycle [%d, %d]"
                                 % (version, version))
    for dep in migration["depends_on"]:
        if dep > version:
            raise MigrationError("migration version %d cannot depend on future "
                                 "version %d" % (version, dep))

    try:
        conn = sqlite3.connect(db_path, isolation_level=None, timeout=30)
    except sqlite3.Error as e:
        raise MigrationError("SQL error: %s" % e)

    try:
        apply_migration(conn, migration, check_deps=True)
    finally:
        conn.close()


def _reenable_foreign_keys(conn):
    """Foreign keys are disabled only while a migration transaction runs
    (table recreation during drop column etc.); turn them back on afterwards."""
    try:
        if not conn.in_transaction:
            conn.execute("PRAGMA foreign_keys = ON")
    except sqlite3.Error:
        pass


def apply_migration(conn, migration, check_deps=False, batch=False):
    """Apply one validated migration; returns True if applied, False if skipped."""
    version = migration["version"]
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
            if not batch:
                sys.stderr.write(
                    "Warning: Migration version %d already applied, skipping\n"
                    % version)
            emit({"event": "migration_skipped", "version": version,
                  "reason": "already_applied"})
            return False

        if check_deps and migration["depends_on"]:
            deps = migration["depends_on"]
            missing = [d for d in deps if conn.execute(
                "SELECT 1 FROM _migrations WHERE version = ?",
                (d,)).fetchone() is None]
            if missing:
                emit({"event": "dependency_check", "version": version,
                      "depends_on": deps, "status": "error",
                      "missing": missing})
                raise MigrationError(
                    "dependency version %d not applied" % missing[0])
            emit({"event": "dependency_check", "version": version,
                  "depends_on": deps, "status": "ok"})

        if batch:
            emit({"event": "migration_started", "version": version,
                  "description": migration["description"]})
        record_fk_baseline(conn)
        conn.execute("BEGIN")
        try:
            stored_ops = []
            for op in migration["operations"]:
                stored_ops.append(capture_metadata(conn, op))
                OPERATIONS[op["type"]](conn, op)
                if op["type"] in DATA_OPERATIONS:
                    check_foreign_keys(conn, related_tables(conn, op["table"]))
                emit(operation_event(op, "operation_applied", version))
            touched = {op.get("table") for op in migration["operations"]}
            graph = foreign_key_graph(conn)
            final = [t for t, refs in graph.items()
                     if t in touched or (refs & touched)]
            check_foreign_keys(conn, final)
            rb = migration["rollback_operations"]
            conn.execute(
                "INSERT INTO _migrations (version, description, operations, "
                "rollback_operations, depends_on) VALUES (?, ?, ?, ?, ?)",
                (version, migration["description"], json.dumps(stored_ops),
                 None if rb is None else json.dumps(rb),
                 json.dumps(migration["depends_on"])),
            )
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            _reenable_foreign_keys(conn)
        emit({"event": "migration_complete", "version": version,
              "operations_count": len(migration["operations"])})
        return True
    except sqlite3.Error as e:
        raise MigrationError("SQL error: %s" % e)


def _invalid_metadata(version):
    return MigrationError(
        "cannot rollback version %d: invalid operations metadata" % version)


def _parse_json_text(text, version):
    """Decode stored JSON (tolerating double encoding)."""
    value = text
    for _ in range(3):
        if isinstance(value, bytes):
            value = value.decode("utf-8", "replace")
        if not isinstance(value, str):
            return value
        if not value.strip():
            return None
        try:
            value = json.loads(value)
        except ValueError:
            raise _invalid_metadata(version)
    return value


def _load_json_ops(text, version):
    """Return (operations, rollback_operations) from stored metadata."""
    if text is None:
        return None, None
    value = _parse_json_text(text, version)
    if value is None:
        return None, None
    if isinstance(value, dict):
        ops = value.get("operations")
        rb = value.get("rollback_operations")
        if ops is None and "type" in value:
            ops = [value]
        if ops is not None and not isinstance(ops, list):
            raise _invalid_metadata(version)
        if rb is not None and not isinstance(rb, list):
            raise _invalid_metadata(version)
        return ops, rb
    if not isinstance(value, list):
        raise _invalid_metadata(version)
    ops, rb = [], None
    for item in value:
        if isinstance(item, dict) and "type" not in item and (
                "rollback_operations" in item or "operations" in item):
            if isinstance(item.get("rollback_operations"), list):
                rb = item["rollback_operations"]
            if isinstance(item.get("operations"), list):
                ops.extend(item["operations"])
            continue
        ops.append(item)
    return ops, rb


def _as_list(v):
    if v is None:
        return []
    if isinstance(v, str):
        return [v]
    if isinstance(v, (list, tuple)):
        return [c for c in v if isinstance(c, str)]
    return []


def _odef(op):
    odef = op.get("original_definition")
    if odef is None:
        for key in ("original", "definition", "original_constraint",
                    "original_index", "original_foreign_key"):
            if op.get(key) is not None:
                odef = op[key]
                break
    return odef


def _fk_definition_sql(op):
    odef = _odef(op)
    if isinstance(odef, str):
        if re.search(r"\bREFERENCES\b", odef, re.I):
            sql = odef.strip()
            if not re.match(r"^\s*(CONSTRAINT|FOREIGN)\b", sql, re.I):
                return None
            if not re.match(r"^\s*CONSTRAINT\b", sql, re.I):
                sql = "CONSTRAINT %s %s" % (quote_ident(op["name"]), sql)
            return sql
        return None
    src = dict(op)
    if isinstance(odef, dict):
        if isinstance(odef.get("sql"), str) and odef["sql"].strip():
            return odef["sql"]
        src.update(odef)
    cols = _as_list(src.get("columns")) or _as_list(src.get("column"))
    ref = src.get("references")
    rtable, rcols = src.get("ref_table"), _as_list(src.get("ref_columns"))
    if isinstance(ref, dict):
        rtable = ref.get("table") or rtable
        rcols = (_as_list(ref.get("columns")) or _as_list(ref.get("column"))
                 or rcols)
    elif isinstance(ref, str):
        m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?:\((.*)\))?\s*$", ref)
        if m:
            rtable = m.group(1)
            if m.group(2):
                rcols = [c.strip().strip('"') for c in m.group(2).split(",")]
    rtable = rtable or src.get("references_table") or src.get("referenced_table")
    rcols = (rcols or _as_list(src.get("references_columns"))
             or _as_list(src.get("referenced_columns"))
             or _as_list(src.get("references_column"))
             or _as_list(src.get("referenced_column")))
    if not cols or not isinstance(rtable, str) or not rtable:
        return None
    name = src.get("name") or op["name"]
    sql = "CONSTRAINT %s FOREIGN KEY (%s) REFERENCES %s" % (
        quote_ident(name), ", ".join(quote_ident(c) for c in cols),
        quote_ident(rtable))
    if rcols:
        sql += " (%s)" % ", ".join(quote_ident(c) for c in rcols)
    for field, kw in (("on_delete", "ON DELETE"), ("on_update", "ON UPDATE")):
        v = src.get(field)
        if isinstance(v, str) and " ".join(v.upper().split()) in FK_ACTIONS:
            sql += " %s %s" % (kw, " ".join(v.upper().split()))
    return sql


def _check_definition(op):
    """Return (expression, sql) for a dropped check constraint, or None."""
    odef = _odef(op)
    expr = sql = None
    if isinstance(odef, str):
        if re.match(r"^\s*(CONSTRAINT|CHECK)\b", odef, re.I):
            sql = odef.strip()
        else:
            expr = odef.strip()
    elif isinstance(odef, dict):
        if isinstance(odef.get("sql"), str) and odef["sql"].strip():
            sql = odef["sql"].strip()
        for key in ("expression", "check", "condition"):
            if isinstance(odef.get(key), str) and odef[key].strip():
                expr = odef[key].strip()
                break
    if expr is None and sql is None:
        for key in ("expression", "check", "condition"):
            if isinstance(op.get(key), str) and op[key].strip():
                expr = op[key].strip()
                break
    if sql is not None:
        if not re.match(r"^\s*CONSTRAINT\b", sql, re.I):
            sql = "CONSTRAINT %s %s" % (quote_ident(op["name"]), sql)
        if expr is None:
            m = re.search(r"\bCHECK\s*\((.*)\)\s*$", sql, re.I | re.S)
            expr = m.group(1).strip() if m else None
        return expr, sql
    if expr is None:
        return None
    if re.match(r"^CHECK\s*\(", expr, re.I):
        m = re.match(r"^CHECK\s*\((.*)\)\s*$", expr, re.I | re.S)
        if m:
            expr = m.group(1).strip()
    return expr, "CONSTRAINT %s CHECK (%s)" % (quote_ident(op["name"]), expr)


def _index_definition(op):
    """Return (table, sql) for a dropped index, or None."""
    odef = _odef(op)
    src = dict(op)
    if isinstance(odef, str):
        if re.match(r"^\s*CREATE\b", odef, re.I):
            m = re.search(r"\bON\s+[\"`\[]?([A-Za-z_][A-Za-z0-9_]*)", odef, re.I)
            table = op.get("table") or (m.group(1) if m else None)
            return (table, odef.strip()) if table else None
        return None
    if isinstance(odef, dict):
        src.update({k: v for k, v in odef.items() if v is not None})
    table = src.get("table") or src.get("_table")
    sql = src.get("sql")
    if isinstance(sql, str) and sql.strip():
        if not table:
            m = re.search(r"\bON\s+[\"`\[]?([A-Za-z_][A-Za-z0-9_]*)", sql, re.I)
            table = m.group(1) if m else None
        return (table, sql) if table else None
    cols = _as_list(src.get("columns")) or _as_list(src.get("column"))
    if not table or not cols:
        return None
    unique = bool(src.get("unique"))
    name = src.get("name") or op["name"]
    return table, "CREATE %sINDEX %s ON %s (%s)" % (
        "UNIQUE " if unique else "", quote_ident(name), quote_ident(table),
        ", ".join(quote_ident(c) for c in cols))


def _normalize_auto_op(op, version):
    """Prepare a stored operation for automatic rollback (or raise)."""
    if not isinstance(op, dict) or not isinstance(op.get("type"), str):
        raise _invalid_metadata(version)
    otype = op["type"]
    if otype in NON_REVERSIBLE:
        raise MissingRollback(version, otype)
    if otype not in ROLLBACKS:
        raise _invalid_metadata(version)
    op = dict(op)
    if otype == "drop_index":
        if not isinstance(op.get("name"), str):
            raise _invalid_metadata(version)
        d = _index_definition(op)
        if d is None:
            raise MissingRollback(version, otype)
        op["table"] = d[0]
        op["original_definition"] = {"table": d[0], "sql": d[1]}
        return op
    if not isinstance(op.get("table"), str):
        raise _invalid_metadata(version)
    if otype == "drop_foreign_key":
        if not isinstance(op.get("name"), str):
            raise _invalid_metadata(version)
        sql = _fk_definition_sql(op)
        if sql is None:
            raise MissingRollback(version, otype)
        op["original_definition"] = {"sql": sql}
    elif otype == "drop_check_constraint":
        if not isinstance(op.get("name"), str):
            raise _invalid_metadata(version)
        d = _check_definition(op)
        if d is None:
            raise MissingRollback(version, otype)
        op["original_definition"] = {"expression": d[0], "sql": d[1]}
    elif otype in ("add_foreign_key", "add_check_constraint", "create_index"):
        if not isinstance(op.get("name"), str):
            raise _invalid_metadata(version)
    elif otype == "create_table":
        pass
    elif otype == "add_column":
        col = op.get("column")
        if not (isinstance(col, str) or
                (isinstance(col, dict) and isinstance(col.get("name"), str))):
            raise _invalid_metadata(version)
    elif otype == "drop_column":
        col = op.get("column")
        if isinstance(col, dict) and isinstance(col.get("name"), str):
            op.setdefault("original_definition", col)
            op["column"] = col = col["name"]
        if not isinstance(col, str):
            raise _invalid_metadata(version)
        if not isinstance(op.get("original_definition"), dict):
            op["original_definition"] = {}
    elif otype == "migrate_column_data":
        if not (isinstance(op.get("from_column"), str)
                and isinstance(op.get("to_column"), str)):
            raise _invalid_metadata(version)
    return op


def plan_rollback(conn, version, description, ops_text, rb_text):
    """Return (mode, ops) for rolling back one migration, or raise."""
    ops, embedded_rb = _load_json_ops(ops_text, version)
    explicit, _ = _load_json_ops(rb_text, version)
    if explicit is None:
        explicit = embedded_rb
    if explicit is not None:
        try:
            explicit = [validate_operation(op, i) for i, op in enumerate(explicit)]
        except SchemaError as e:
            raise MigrationError("cannot rollback version %d: %s" % (
                version, _strip_prefix(str(e))))
        return "explicit", explicit
    if ops is None:
        raise MigrationError(
            "cannot rollback version %d: no operation metadata stored" % version)
    # Report non-reversible operations first.
    for op in ops:
        if isinstance(op, dict) and op.get("type") in NON_REVERSIBLE:
            raise MissingRollback(version, op["type"])
    normalized = [_normalize_auto_op(op, version) for op in ops]
    return "auto", list(reversed(normalized))


def _run_rollback_op(conn, func, op):
    try:
        func(conn, op)
    except (RollbackFKError, ForeignKeyViolation):
        raise RollbackFKError()
    except MissingRollback:
        raise
    except MigrationError as e:
        raise RollbackFailed(_strip_prefix(str(e)))
    except sqlite3.Error as e:
        raise RollbackFailed(str(e))
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as e:
        raise RollbackFailed("invalid rollback metadata for %s (%s)" % (
            (op or {}).get("type", "operation") if isinstance(op, dict)
            else "operation", e))


def rollback(db_path, to_version=None, count=None):
    if not os.path.isfile(db_path):
        raise MigrationError("no migrations to rollback")
    try:
        conn = sqlite3.connect(db_path, isolation_level=None, timeout=30)
    except sqlite3.Error as e:
        raise MigrationError("SQL error: %s" % e)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        if not table_exists(conn, MIGRATIONS_TABLE):
            raise MigrationError("no migrations to rollback")
        ensure_migrations_table(conn)
        applied = conn.execute(
            "SELECT version, description, operations, rollback_operations "
            "FROM _migrations ORDER BY version DESC").fetchall()
        if not applied:
            raise MigrationError("no migrations to rollback")
        versions = [r[0] for r in applied]
        if to_version is not None:
            if to_version != 0 and to_version not in versions:
                raise MigrationError("version %d not found" % to_version)
            targets = [r for r in applied if r[0] > to_version]
        else:
            targets = applied[:count if count is not None else 1]

        targets = order_rollback(conn, targets)
        plans = [(r[0], r[1]) + plan_rollback(conn, *r) for r in targets]

        record_fk_baseline(conn)
        conn.execute("BEGIN")
        try:
            for version, description, mode, ops in plans:
                emit({"event": "rollback_started", "version": version,
                      "description": description})
                for op in ops:
                    if mode == "explicit":
                        _run_rollback_op(conn, OPERATIONS[op["type"]], op)
                        if op["type"] in DATA_OPERATIONS:
                            _run_rollback_op(
                                conn, lambda c, o: check_foreign_keys(
                                    c, related_tables(c, o["table"])), op)
                        emit(operation_event(op, "operation_rolled_back", version))
                    else:
                        _run_rollback_op(conn, ROLLBACKS[op["type"]], op)
                        emit(rollback_event(op, version))
                conn.execute("DELETE FROM _migrations WHERE version = ?", (version,))
                emit({"event": "rollback_complete", "version": version})
            _run_rollback_op(
                conn, lambda c, o: check_foreign_keys(c, _all_tables(c)), None)
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            _reenable_foreign_keys(conn)
        row = conn.execute("SELECT MAX(version) FROM _migrations").fetchone()
        emit({"event": "rollback_finished",
              "versions_rolled_back": [p[0] for p in plans],
              "final_version": row[0] if row and row[0] is not None else 0})
    except sqlite3.Error as e:
        raise MigrationError("SQL error: %s" % e)
    finally:
        conn.close()


# --------------------------------------------------------------------------
# Dependency management
# --------------------------------------------------------------------------

def _try_load(path):
    """Load and validate a migration file, mapping any failure to a uniform error."""
    name = os.path.basename(path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.loads(f.read())
        _LENIENT[0] = True
        try:
            return validate_migration(data)
        finally:
            _LENIENT[0] = False
    except (OSError, ValueError, MigrationError):
        raise MigrationError("invalid migration file: %s" % name)


def scan_migrations(directory, events=True, skip_invalid=False):
    """Return dict version -> (filename, path, migration)."""
    if not os.path.isdir(directory):
        raise MigrationError("migrations directory not found: %s" % directory)
    found = {}
    for name in sorted(os.listdir(directory)):
        path = os.path.join(directory, name)
        if not name.lower().endswith(".json") or not os.path.isfile(path):
            continue
        try:
            mig = _try_load(path)
        except MigrationError:
            if skip_invalid:
                continue
            raise
        v = mig["version"]
        if v in found:
            raise MigrationError("duplicate migration version %d: %s and %s"
                                 % (v, found[v][0], name))
        found[v] = (name, path, mig)
    if events:
        for v in sorted(found):
            emit({"event": "migration_discovered", "file": found[v][0],
                  "version": v})
    return found


def find_cycle(graph, start_nodes=None):
    """DFS with white/gray/black colouring. graph: node -> list of deps.

    Returns the cycle as a list (first node repeated at the end) or None.
    """
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {n: WHITE for n in graph}
    order = list(start_nodes or []) + sorted(graph)
    for root in order:
        if root not in graph or color[root] != WHITE:
            continue
        path = [root]
        color[root] = GRAY
        stack = [iter(graph[root])]
        while stack:
            advanced = False
            for nxt in stack[-1]:
                if nxt not in graph:
                    continue
                if color[nxt] == GRAY:
                    i = path.index(nxt)
                    return path[i:] + [nxt]
                if color[nxt] == WHITE:
                    color[nxt] = GRAY
                    path.append(nxt)
                    stack.append(iter(graph[nxt]))
                    advanced = True
                    break
            if not advanced:
                stack.pop()
                color[path.pop()] = BLACK
    return None


def topological_sort(graph):
    """Kahn's algorithm; smallest available version first. graph: node -> deps."""
    import heapq
    indeg = {n: 0 for n in graph}
    dependents = {n: [] for n in graph}
    for n, deps in graph.items():
        for d in deps:
            if d in graph:
                indeg[n] += 1
                dependents[d].append(n)
    heap = [n for n, k in indeg.items() if k == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        n = heapq.heappop(heap)
        order.append(n)
        for m in dependents[n]:
            indeg[m] -= 1
            if indeg[m] == 0:
                heapq.heappush(heap, m)
    if len(order) != len(graph):
        raise MigrationError("dependency resolution failed: conflicting requirements")
    return order


def _cycle_error(cycle):
    emit({"event": "circular_dependency_detected", "cycle": cycle,
          "status": "error"})
    return MigrationError("circular dependency detected: cycle [%s]"
                          % ", ".join(str(c) for c in cycle))


def _future_dep(version, deps):
    for d in deps:
        if d > version:
            return d
    return None


def validate_command(migration_file, migrations_dir=None):
    name = os.path.basename(migration_file)
    emit({"event": "validation_started", "migration_file": name})
    path = migration_file
    if (not os.path.isfile(path) and migrations_dir
            and os.path.isfile(os.path.join(migrations_dir, migration_file))):
        path = os.path.join(migrations_dir, migration_file)
    version = None

    def invalid(err):
        emit({"event": "validation_complete", "version": version,
              "status": "invalid"})
        return err

    if not os.path.isfile(path):
        raise invalid(MigrationError("migration file not found: %s" % migration_file))
    try:
        mig = _try_load(path)
    except MigrationError as e:
        raise invalid(e)
    version = mig["version"]
    deps = mig["depends_on"]

    if migrations_dir is not None:
        try:
            found = scan_migrations(migrations_dir, events=False,
                                    skip_invalid=True)
        except MigrationError as e:
            raise invalid(e)
        same = found.get(version)
        if same is not None:
            try:
                is_same = os.path.samefile(same[1], path)
            except OSError:
                is_same = False
            if not is_same and same[2] != mig:
                raise invalid(MigrationError(
                    "duplicate migration version %d: %s and %s"
                    % (version, same[0], name)))
        graph = {v: list(m[2]["depends_on"]) for v, m in found.items()}
        graph[version] = list(deps)
        if deps:
            missing = [d for d in deps if d not in graph]
            if missing:
                emit({"event": "dependency_check", "version": version,
                      "depends_on": deps, "status": "error",
                      "missing": missing})
                raise invalid(MigrationError(
                    "dependency version %d not found" % missing[0]))
            emit({"event": "dependency_check", "version": version,
                  "depends_on": deps, "status": "ok"})
    else:
        graph = {version: list(deps)}
        if deps:
            emit({"event": "dependency_check", "version": version,
                  "depends_on": deps, "status": "warning",
                  "message": "cannot verify dependencies without --migrations-dir"})

    cycle = find_cycle(graph, [version])
    if cycle:
        raise invalid(_cycle_error(cycle))
    future = _future_dep(version, deps)
    if future is not None:
        emit({"event": "future_dependency_detected", "version": version,
              "dependency": future, "status": "error"})
        raise invalid(MigrationError(
            "migration version %d cannot depend on future version %d"
            % (version, future)))
    emit({"event": "validation_complete", "version": version, "status": "valid"})


def migrate_all(migrations_dir, db_path):
    emit({"event": "scan_started", "directory": migrations_dir})
    found = scan_migrations(migrations_dir)
    emit({"event": "scan_complete", "migrations_found": len(found)})
    emit({"event": "dependency_resolution_started"})
    graph = {v: list(m[2]["depends_on"]) for v, m in found.items()}
    for v in sorted(graph):
        for d in graph[v]:
            if d not in graph:
                raise MigrationError("dependency version %d not found" % d)
    cycle = find_cycle(graph)
    if cycle:
        raise _cycle_error(cycle)
    for v in sorted(graph):
        future = _future_dep(v, graph[v])
        if future is not None:
            raise MigrationError(
                "migration version %d cannot depend on future version %d"
                % (v, future))
    order = topological_sort(graph)
    emit({"event": "dependency_resolved", "order": order})

    try:
        conn = sqlite3.connect(db_path, isolation_level=None, timeout=30)
    except sqlite3.Error as e:
        raise MigrationError("SQL error: %s" % e)
    applied = skipped = 0
    try:
        for v in order:
            if apply_migration(conn, found[v][2], batch=True):
                applied += 1
            else:
                skipped += 1
        try:
            row = conn.execute("SELECT MAX(version) FROM _migrations").fetchone()
        except sqlite3.Error:
            row = None
        final = row[0] if row and row[0] is not None else 0
    finally:
        conn.close()
    emit({"event": "batch_complete", "migrations_applied": applied,
          "migrations_skipped": skipped, "final_version": final})


def migrate_with_dependencies(migration_path, db_path, migrations_dir):
    """Apply a migration together with its (transitive) dependencies found in
    `migrations_dir`, in dependency order, skipping already-applied ones."""
    path = migration_path
    if (not os.path.isfile(path)
            and os.path.isfile(os.path.join(migrations_dir, migration_path))):
        path = os.path.join(migrations_dir, migration_path)
    migration = load_migration(path)
    version = migration["version"]
    found = scan_migrations(migrations_dir, events=False)
    same = found.get(version)
    if same is not None:
        try:
            is_same = os.path.samefile(same[1], path)
        except OSError:
            is_same = False
        if not is_same and same[2] != migration:
            raise MigrationError("duplicate migration version %d: %s and %s"
                                 % (version, same[0], os.path.basename(path)))
    migs = {v: m[2] for v, m in found.items()}
    migs[version] = migration
    graph = {v: list(m["depends_on"]) for v, m in migs.items()}

    emit({"event": "dependency_resolution_started"})
    # Transitive closure of the target's dependencies.
    needed = set()
    todo = [version]
    while todo:
        v = todo.pop()
        if v in needed:
            continue
        needed.add(v)
        for d in graph[v]:
            if d not in graph:
                raise MigrationError("dependency version %d not found" % d)
            todo.append(d)
    sub = {v: [d for d in graph[v] if d in needed] for v in needed}
    cycle = find_cycle(sub, [version])
    if cycle:
        raise _cycle_error(cycle)
    for v in sorted(sub):
        future = _future_dep(v, sub[v])
        if future is not None:
            raise MigrationError(
                "migration version %d cannot depend on future version %d"
                % (v, future))
    order = topological_sort(sub)
    emit({"event": "dependency_resolved", "order": order})

    try:
        conn = sqlite3.connect(db_path, isolation_level=None, timeout=30)
    except sqlite3.Error as e:
        raise MigrationError("SQL error: %s" % e)
    try:
        for v in order:
            if v == version:
                apply_migration(conn, migration, check_deps=True)
            else:
                apply_migration(conn, migs[v], batch=True)
    finally:
        conn.close()


def _stored_deps(text):
    try:
        value = json.loads(text) if text else []
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    return [d for d in value if isinstance(d, int) and not isinstance(d, bool)]


def order_rollback(conn, targets):
    """Order rollback targets so dependents are rolled back before dependencies,
    and make sure no remaining migration depends on a rolled-back one."""
    rows = conn.execute("SELECT version, depends_on FROM _migrations").fetchall()
    deps = {r[0]: _stored_deps(r[1]) for r in rows}
    target_set = {r[0] for r in targets}
    for v in sorted(deps):
        if v in target_set:
            continue
        for d in deps[v]:
            if d in target_set:
                raise MigrationError(
                    "cannot rollback version %d: version %d depends on it" % (d, v))
    # Reverse topological order (Kahn on the dependents relation), highest first.
    import heapq
    remaining = {v: 0 for v in target_set}
    for v in target_set:
        for d in deps.get(v, []):
            if d in target_set:
                remaining[d] += 1
    heap = [-v for v, k in remaining.items() if k == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        v = -heapq.heappop(heap)
        order.append(v)
        for d in deps.get(v, []):
            if d in target_set:
                remaining[d] -= 1
                if remaining[d] == 0:
                    heapq.heappush(heap, -d)
    if len(order) != len(target_set):
        raise MigrationError("dependency resolution failed: conflicting requirements")
    by_version = {r[0]: r for r in targets}
    return [by_version[v] for v in order]


def parse_dir_args(args, command, positional_name):
    positional = None
    mdir = None
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--migrations-dir" or a.startswith("--migrations-dir="):
            if "=" in a:
                mdir = a.split("=", 1)[1]
            else:
                if i + 1 >= len(args):
                    raise MigrationError("option --migrations-dir requires a value")
                mdir = args[i + 1]
                i += 1
        elif a.startswith("--"):
            raise MigrationError("unknown option: %s" % a)
        elif positional is None:
            positional = a
        else:
            raise MigrationError("unexpected argument: %s" % a)
        i += 1
    if positional is None:
        raise MigrationError("%s requires a %s argument" % (command, positional_name))
    return positional, mdir


def parse_migrate_args(args):
    positional = []
    mdir = None
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--migrations-dir" or a.startswith("--migrations-dir="):
            if "=" in a:
                mdir = a.split("=", 1)[1]
            else:
                if i + 1 >= len(args):
                    raise MigrationError("option --migrations-dir requires a value")
                mdir = args[i + 1]
                i += 1
        elif a.startswith("--") and len(a) > 2:
            raise MigrationError("unknown option: %s" % a)
        else:
            positional.append(a)
        i += 1
    if len(positional) != 2:
        raise MigrationError("migrate requires 2 arguments")
    return positional[0], positional[1], mdir


USAGE = ("usage: python migration_tool.py migrate <migration.json> <database.db> "
         "[--migrations-dir <dir>]\n"
         "       python migration_tool.py rollback <database.db> "
         "[--to-version <version>] [--count <n>]\n"
         "       python migration_tool.py validate <migration.json> "
         "[--migrations-dir <dir>]\n"
         "       python migration_tool.py migrate-all --migrations-dir <dir> "
         "<database.db>")


def _parse_int_option(name, value):
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise MigrationError("invalid value for %s: %s" % (name, value))
    return n


def parse_rollback_args(args):
    db = None
    to_version = count = None
    i = 0
    while i < len(args):
        a = args[i]
        name, value = a, None
        if a.startswith("--") and "=" in a:
            name, value = a.split("=", 1)
        if name in ("--to-version", "--count"):
            if value is None:
                if i + 1 >= len(args):
                    raise MigrationError("option %s requires a value" % name)
                value = args[i + 1]
                i += 1
            n = _parse_int_option(name, value)
            if name == "--to-version":
                if n < 0:
                    raise MigrationError("invalid value for --to-version: %s" % value)
                to_version = n
            else:
                if n < 1:
                    raise MigrationError("invalid value for --count: %s" % value)
                count = n
        elif a.startswith("--"):
            raise MigrationError("unknown option: %s" % a)
        elif db is None:
            db = a
        else:
            raise MigrationError("unexpected argument: %s" % a)
        i += 1
    if db is None:
        raise MigrationError("rollback requires a database argument")
    if to_version is not None and count is not None:
        raise MigrationError("--to-version and --count cannot be used together")
    return db, to_version, count


def main(argv):
    if len(argv) < 1 or argv[0] in ("-h", "--help"):
        sys.stderr.write(USAGE + "\n")
        return 1 if len(argv) < 1 else 0
    command = argv[0]
    if command not in ("migrate", "rollback", "validate", "migrate-all"):
        sys.stderr.write("Error: unknown command: %s\n%s\n" % (command, USAGE))
        return 1
    try:
        if command == "migrate":
            try:
                mfile, db, mdir = parse_migrate_args(argv[1:])
            except MigrationError as e:
                sys.stderr.write("Error: %s\n%s\n" % (e, USAGE))
                return 1
            if mdir is None:
                migrate(mfile, db)
            else:
                migrate_with_dependencies(mfile, db, mdir)
        elif command == "validate":
            validate_command(*parse_dir_args(argv[1:], "validate", "migration file"))
        elif command == "migrate-all":
            db, mdir = parse_dir_args(argv[1:], "migrate-all", "database")
            if mdir is None:
                raise MigrationError("migrate-all requires --migrations-dir")
            migrate_all(mdir, db)
        else:
            rollback(*parse_rollback_args(argv[1:]))
    except MigrationError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    except sqlite3.Error as e:
        sys.stderr.write("Error: SQL error: %s\n" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
