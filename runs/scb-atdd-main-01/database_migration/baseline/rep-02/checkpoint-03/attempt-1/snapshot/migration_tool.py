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


FK_ACTIONS = {"CASCADE", "RESTRICT", "SET NULL", "NO ACTION", "SET DEFAULT"}


def validate_column_list(value, field, where):
    if not isinstance(value, list) or not value:
        raise schema_error("field '%s' in %s must be a non-empty array" % (field, where))
    for c in value:
        validate_identifier(c, "column name")
    if len(set(value)) != len(value):
        raise schema_error("duplicate column in field '%s' in %s" % (field, where))
    return list(value)


def require_fields(op, fields, where):
    for field in fields:
        if field not in op:
            raise schema_error("missing required field '%s' in %s" % (field, where))


def validate_constraint_operation(op, otype, where):
    if otype == "drop_index":
        require_fields(op, ("name",), where)
        validate_identifier(op["name"], "index name")
        return {"type": otype, "name": op["name"]}

    require_fields(op, ("table", "name"), where)
    validate_identifier(op["table"], "table name")
    kind = "index name" if otype == "create_index" else "constraint name"
    validate_identifier(op["name"], kind)
    base = {"type": otype, "table": op["table"], "name": op["name"]}

    if otype == "add_foreign_key":
        require_fields(op, ("columns", "references"), where)
        cols = validate_column_list(op["columns"], "columns", where)
        ref = op["references"]
        if not isinstance(ref, dict):
            raise schema_error("field 'references' in %s must be an object" % where)
        if "table" not in ref:
            raise schema_error("missing required field 'references.table' in %s" % where)
        if "columns" not in ref:
            raise schema_error("missing required field 'references.columns' in %s" % where)
        validate_identifier(ref["table"], "table name")
        ref_cols = validate_column_list(ref["columns"], "references.columns", where)
        if len(cols) != len(ref_cols):
            raise schema_error(
                "foreign key '%s': number of columns (%d) does not match number of referenced columns (%d)"
                % (op["name"], len(cols), len(ref_cols)))
        actions = {}
        for field in ("on_delete", "on_update"):
            val = op.get(field)
            if val is None:
                actions[field] = None
                continue
            norm = " ".join(val.upper().split()) if isinstance(val, str) else None
            if norm not in FK_ACTIONS:
                raise schema_error("invalid value for '%s' in %s: %r (expected one of %s)"
                                   % (field, where, val, ", ".join(sorted(FK_ACTIONS))))
            actions[field] = norm
        base.update({"columns": cols, "ref_table": ref["table"], "ref_columns": ref_cols})
        base.update(actions)
        return base
    if otype == "drop_foreign_key" or otype == "drop_check_constraint":
        return base
    if otype == "create_index":
        require_fields(op, ("columns",), where)
        base["columns"] = validate_column_list(op["columns"], "columns", where)
        unique = op.get("unique", False)
        if unique is None:
            unique = False
        if not isinstance(unique, bool):
            raise schema_error("field 'unique' in %s must be a boolean" % where)
        base["unique"] = unique
        return base
    if otype == "add_check_constraint":
        require_fields(op, ("expression",), where)
        expr = op["expression"]
        if not isinstance(expr, str) or not expr.strip():
            raise schema_error("field 'expression' in %s must be a non-empty string" % where)
        base["expression"] = expr.strip()
        return base
    raise schema_error("unknown operation type %r in %s" % (otype, where))


CONSTRAINT_OPS = {"add_foreign_key", "drop_foreign_key", "create_index", "drop_index",
                  "add_check_constraint", "drop_check_constraint"}


def validate_operation(op, index):
    where = "operation %d" % index
    if not isinstance(op, dict):
        raise schema_error("%s must be an object" % where)
    if "type" not in op:
        raise schema_error("missing required field 'type' in %s" % where)
    otype = op["type"]
    if isinstance(otype, str) and otype in CONSTRAINT_OPS:
        return validate_constraint_operation(op, otype, where)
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


# ---------------------------------------------------------------------------
# CREATE TABLE parsing (for table recreation)
# ---------------------------------------------------------------------------

def _scan(sql):
    """Yield (index, char, depth) for characters outside quotes/comments."""
    i, n, depth = 0, len(sql), 0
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
            j = sql.find("]", i + 1)
            i = n if j < 0 else j + 1
            continue
        if sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if ch == "(":
            depth += 1
            yield i, ch, depth
        elif ch == ")":
            yield i, ch, depth
            depth -= 1
        else:
            yield i, ch, depth
        i += 1


def _tokens(text):
    """Split a fragment into simple tokens (identifiers/keywords, quoted names, symbols)."""
    toks = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
        elif ch in "'\"`":
            j = i + 1
            while j < n:
                if text[j] == ch:
                    if j + 1 < n and text[j + 1] == ch:
                        j += 2
                        continue
                    break
                j += 1
            toks.append(text[i:j + 1])
            i = j + 1
        elif ch == "[":
            j = text.find("]", i)
            j = n - 1 if j < 0 else j
            toks.append(text[i:j + 1])
            i = j + 1
        elif ch.isalnum() or ch == "_":
            j = i
            while j < n and (text[j].isalnum() or text[j] in "_$"):
                j += 1
            toks.append(text[i:j])
            i = j
        else:
            toks.append(ch)
            i += 1
    return toks


def unquote(tok):
    if len(tok) >= 2 and tok[0] in "'\"`" and tok[-1] == tok[0]:
        return tok[1:-1].replace(tok[0] * 2, tok[0])
    if len(tok) >= 2 and tok[0] == "[" and tok[-1] == "]":
        return tok[1:-1]
    return tok


class TableDef(object):
    """Parsed CREATE TABLE statement: list of column/constraint items."""

    def __init__(self, sql):
        body_start = body_end = None
        for i, ch, depth in _scan(sql):
            if ch == "(" and depth == 1 and body_start is None:
                body_start = i
            elif ch == ")" and depth == 1 and body_start is not None:
                body_end = i
                break
        if body_start is None or body_end is None:
            raise MigrationError("cannot parse table definition: %s" % sql)
        self.suffix = sql[body_end + 1:].strip()
        body = sql[body_start + 1:body_end]
        items, last = [], 0
        for i, ch, depth in _scan(body):
            if ch == "," and depth == 0:
                items.append(body[last:i].strip())
                last = i + 1
        items.append(body[last:].strip())
        self.items = [self._classify(it) for it in items if it]

    @staticmethod
    def _classify(text):
        toks = _tokens(text)
        item = {"sql": text, "kind": "column", "name": None}
        if not toks:
            return item
        first = toks[0].upper()
        pos = 0
        if first == "CONSTRAINT" and len(toks) >= 3:
            item["name"] = unquote(toks[1])
            pos = 2
        kw = toks[pos].upper() if pos < len(toks) else ""
        if first == "CONSTRAINT" or kw in ("PRIMARY", "UNIQUE", "CHECK", "FOREIGN"):
            if kw in ("PRIMARY", "UNIQUE", "CHECK", "FOREIGN"):
                item["kind"] = {"PRIMARY": "primary_key", "UNIQUE": "unique",
                                "CHECK": "check", "FOREIGN": "foreign_key"}[kw]
            else:
                item["kind"] = "constraint"
            rest = toks[pos + 1:]
            if item["kind"] == "check":
                item["expression"] = _check_expression(text)
            if rest and rest[0].upper() == "KEY":
                rest = rest[1:]
            if item["kind"] in ("foreign_key", "primary_key", "unique"):
                item["columns"] = _paren_names(rest)
            if item["kind"] == "foreign_key":
                upper = [t.upper() for t in rest]
                if "REFERENCES" in upper:
                    k = upper.index("REFERENCES")
                    if k + 1 < len(rest):
                        item["ref_table"] = unquote(rest[k + 1])
                        item["ref_columns"] = _paren_names(rest[k + 2:])
        else:
            item["column"] = unquote(toks[0])
        return item

    def find(self, kind, name):
        for it in self.items:
            if it["kind"] == kind and it["name"] is not None and it["name"].lower() == name.lower():
                return it
        return None

    def body_sql(self):
        return ", ".join(it["sql"] for it in self.items)


def _check_expression(text):
    """Return the expression inside CHECK(...) of a table constraint item."""
    start = None
    for i, ch, depth in _scan(text):
        if ch == "(" and depth == 1 and start is None:
            start = i
        elif ch == ")" and depth == 1 and start is not None:
            return text[start + 1:i].strip()
    return None


def _paren_names(toks):
    """Return identifiers inside the first parenthesised list of tokens."""
    if not toks or toks[0] != "(":
        return []
    names, depth = [], 0
    for t in toks:
        if t == "(":
            depth += 1
        elif t == ")":
            depth -= 1
            if depth == 0:
                break
        elif depth == 1 and t != ",":
            if t.upper() in ("COLLATE", "ASC", "DESC"):
                continue
            names.append(unquote(t))
    return names


def table_sql(conn, table):
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    return row[0] if row else None


def get_table_def(conn, table):
    return TableDef(table_sql(conn, table))


def unique_tmp_name(conn, table):
    tmp = "_migration_tmp_" + table
    n = 0
    while conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (tmp,)).fetchone():
        n += 1
        tmp = "_migration_tmp_%s_%d" % (table, n)
    return tmp


def recreate_table(conn, table, tdef, keep_columns, skip_index=None):
    """Recreate `table` using the (modified) TableDef, copying `keep_columns`."""
    dependents = conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE type IN ('index', 'trigger') "
        "AND tbl_name=? AND sql IS NOT NULL", (table,)).fetchall()
    if skip_index:
        dependents = [d for d in dependents if not (d[0] == "index" and skip_index(d[1]))]
    tmp = unique_tmp_name(conn, table)
    create = "CREATE TABLE %s (%s)" % (quote_ident(tmp), tdef.body_sql())
    if tdef.suffix:
        create += " " + tdef.suffix
    try:
        conn.execute(create)
    except sqlite3.Error as e:
        raise MigrationError("SQL error: failed to recreate table '%s': %s" % (table, e))
    col_list = ", ".join(quote_ident(c) for c in keep_columns)
    try:
        conn.execute("INSERT INTO %s (%s) SELECT %s FROM %s"
                     % (quote_ident(tmp), col_list, col_list, quote_ident(table)))
    except sqlite3.IntegrityError as e:
        msg = str(e)
        if "CHECK constraint failed" in msg:
            raise MigrationError("check constraint violation: %s" % msg)
        raise MigrationError("constraint violation while copying table '%s': %s" % (table, msg))
    conn.execute("DROP TABLE %s" % quote_ident(table))
    conn.execute("ALTER TABLE %s RENAME TO %s" % (quote_ident(tmp), quote_ident(table)))
    for _kind, _name, sql in dependents:
        conn.execute(sql)


def foreign_key_violation_check(conn, table=None):
    if table is None:
        rows = conn.execute("PRAGMA foreign_key_check").fetchall()
    else:
        rows = conn.execute("PRAGMA foreign_key_check(%s)" % quote_ident(table)).fetchall()
    if rows:
        child, rowid, parent, _fkid = rows[0][:4]
        raise MigrationError(
            "foreign key violation: referenced row in '%s' table does not exist "
            "(%d row(s) in '%s' violate the constraint%s)"
            % (parent, len(rows), child, "" if rowid is None else ", first rowid %s" % rowid))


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
    # Columns referenced by foreign keys in other tables cannot be dropped.
    for other, in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        if other == table:
            continue
        for fk in conn.execute("PRAGMA foreign_key_list(%s)" % quote_ident(other)).fetchall():
            if fk[2] == table and fk[4] == column:
                raise op_error("cannot drop column '%s' from table '%s': it is referenced by a "
                               "foreign key in table '%s'" % (column, table, other))

    tdef = get_table_def(conn, table)
    new_items = []
    for it in tdef.items:
        if it["kind"] == "column":
            if it["column"] == column:
                continue
        elif column in it.get("columns", []):
            continue  # constraint on the dropped column (foreign key / unique / pk)
        elif it["kind"] == "check":
            probe = "SELECT 1 FROM (SELECT %s FROM %s) WHERE %s LIMIT 0" % (
                ", ".join(quote_ident(c) for c in names if c != column), quote_ident(table),
                "(%s)" % it.get("expression"))
            try:
                conn.execute(probe).fetchall()
            except sqlite3.Error:
                continue  # check constraint references the dropped column
        new_items.append(it)
    tdef.items = new_items

    def skip(idx_name):
        idx_cols = [r[2] for r in conn.execute("PRAGMA index_info(%s)" % quote_ident(idx_name)).fetchall()]
        return column in idx_cols or None in idx_cols

    recreate_table(conn, table, tdef, [c for c in names if c != column], skip)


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
        if "CHECK constraint failed" in str(e):
            raise MigrationError("check constraint violation: %s (column '%s' in table '%s')"
                                 % (e, column, table))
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


TYPE_GROUPS = [{"INTEGER", "INT", "REAL", "NUMERIC", "BIGINT", "SMALLINT", "FLOAT", "DOUBLE",
                "BOOLEAN", "DECIMAL"},
               {"TEXT", "VARCHAR", "CHAR", "CLOB", "TIMESTAMP", "DATETIME", "DATE"},
               {"BLOB"}]


def types_compatible(a, b):
    a = (a or "").upper().split("(")[0].strip()
    b = (b or "").upper().split("(")[0].strip()
    if not a or not b or a == b:
        return True
    for group in TYPE_GROUPS:
        if a in group and b in group:
            return True
    return False


def fk_graph(conn):
    graph = {}
    for name, in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
        refs = set()
        for fk in conn.execute("PRAGMA foreign_key_list(%s)" % quote_ident(name)).fetchall():
            if fk[2] != name:
                refs.add(fk[2])
        graph[name] = refs
    return graph


def find_path(graph, start, goal):
    stack, seen = [(start, [start])], {start}
    while stack:
        node, path = stack.pop()
        if node == goal:
            return path
        for nxt in sorted(graph.get(node, ())):
            if nxt not in seen:
                seen.add(nxt)
                stack.append((nxt, path + [nxt]))
    return None


def is_unique_key(conn, table, columns, cols_info):
    target = set(columns)
    pk = [c["name"] for c in sorted(cols_info, key=lambda c: c["pk_seq"]) if c["pk_seq"]]
    if pk and set(pk) == target:
        return True
    for idx in conn.execute("PRAGMA index_list(%s)" % quote_ident(table)).fetchall():
        if idx[2] and (len(idx) < 5 or not idx[4]):
            idx_cols = [r[2] for r in conn.execute("PRAGMA index_info(%s)" % quote_ident(idx[1])).fetchall()]
            if set(idx_cols) == target and len(idx_cols) == len(target):
                return True
    return False


def op_add_foreign_key(conn, op):
    table, name = op["table"], op["name"]
    if not table_exists(conn, table):
        raise MigrationError("cannot add foreign key: table '%s' does not exist" % table)
    cols = get_columns(conn, table)
    by_name = {c["name"]: c for c in cols}
    for c in op["columns"]:
        if c not in by_name:
            raise MigrationError("cannot add foreign key: column '%s.%s' does not exist" % (table, c))
    ref_table = op["ref_table"]
    if ref_table == table:
        ref_cols = cols
    elif not table_exists(conn, ref_table):
        raise MigrationError("cannot add foreign key: referenced table '%s' does not exist" % ref_table)
    else:
        ref_cols = get_columns(conn, ref_table)
    ref_by_name = {c["name"]: c for c in ref_cols}
    for c in op["ref_columns"]:
        if c not in ref_by_name:
            raise MigrationError("cannot add foreign key: referenced column '%s.%s' does not exist"
                                 % (ref_table, c))
    for c, rc in zip(op["columns"], op["ref_columns"]):
        if not types_compatible(by_name[c]["type"], ref_by_name[rc]["type"]):
            raise MigrationError(
                "cannot add foreign key: column '%s.%s' (%s) is not compatible with referenced "
                "column '%s.%s' (%s)" % (table, c, by_name[c]["type"], ref_table, rc,
                                         ref_by_name[rc]["type"]))
    if not is_unique_key(conn, ref_table, op["ref_columns"], ref_cols):
        raise MigrationError(
            "cannot add foreign key: referenced column(s) %s must be a primary key or have a "
            "unique constraint" % ", ".join("'%s.%s'" % (ref_table, c) for c in op["ref_columns"]))
    tdef = get_table_def(conn, table)
    if tdef.find("foreign_key", name):
        raise MigrationError("foreign key '%s' already exists in table '%s'" % (name, table))
    if ref_table != table:
        path = find_path(fk_graph(conn), ref_table, table)
        if path:
            raise MigrationError("circular foreign key dependency: %s"
                                 % " -> ".join([table] + path))
    if op["on_delete"] == "SET NULL" or op["on_update"] == "SET NULL":
        for c in op["columns"]:
            if by_name[c]["not_null"]:
                raise MigrationError(
                    "cannot add foreign key '%s': SET NULL action on NOT NULL column '%s.%s'"
                    % (name, table, c))

    sql = "CONSTRAINT %s FOREIGN KEY (%s) REFERENCES %s (%s)" % (
        quote_ident(name), ", ".join(quote_ident(c) for c in op["columns"]),
        quote_ident(ref_table), ", ".join(quote_ident(c) for c in op["ref_columns"]))
    if op["on_delete"]:
        sql += " ON DELETE " + op["on_delete"]
    if op["on_update"]:
        sql += " ON UPDATE " + op["on_update"]
    tdef.items.append(TableDef._classify(sql))
    recreate_table(conn, table, tdef, [c["name"] for c in cols])
    foreign_key_violation_check(conn, table)


def op_drop_foreign_key(conn, op):
    table, name = op["table"], op["name"]
    if not table_exists(conn, table):
        raise MigrationError("SQL error: no such table: %s" % table)
    tdef = get_table_def(conn, table)
    item = tdef.find("foreign_key", name)
    if item is None:
        raise MigrationError("foreign key '%s' does not exist in table '%s'" % (name, table))
    tdef.items.remove(item)
    recreate_table(conn, table, tdef, [c["name"] for c in get_columns(conn, table)])


def op_create_index(conn, op):
    table, name = op["table"], op["name"]
    if not table_exists(conn, table):
        raise MigrationError("cannot create index '%s': table '%s' does not exist" % (name, table))
    row = conn.execute("SELECT type FROM sqlite_master WHERE name=? COLLATE NOCASE", (name,)).fetchone()
    if row is not None:
        if row[0] == "index":
            raise MigrationError("index '%s' already exists" % name)
        raise MigrationError("cannot create index '%s': a %s with that name already exists" % (name, row[0]))
    cols = get_columns(conn, table)
    names = [c["name"] for c in cols]
    for c in op["columns"]:
        if c not in names:
            raise MigrationError("cannot create index '%s': column '%s.%s' does not exist" % (name, table, c))
    col_sql = ", ".join(quote_ident(c) for c in op["columns"])
    if op["unique"]:
        dup = conn.execute("SELECT COUNT(*) FROM (SELECT 1 FROM %s WHERE %s GROUP BY %s HAVING COUNT(*) > 1)"
                           % (quote_ident(table),
                              " AND ".join("%s IS NOT NULL" % quote_ident(c) for c in op["columns"]),
                              col_sql)).fetchone()[0]
        if dup:
            raise MigrationError("cannot create unique index '%s': duplicate values exist in column(s) %s of table '%s'"
                                 % (name, ", ".join("'%s'" % c for c in op["columns"]), table))
    try:
        conn.execute("CREATE %sINDEX %s ON %s (%s)" % ("UNIQUE " if op["unique"] else "",
                                                       quote_ident(name), quote_ident(table), col_sql))
    except sqlite3.IntegrityError as e:
        raise MigrationError("cannot create unique index '%s': %s" % (name, e))
    return {"_table": table}


def op_drop_index(conn, op):
    name = op["name"]
    row = conn.execute("SELECT name, tbl_name, sql FROM sqlite_master WHERE type='index' AND name=? COLLATE NOCASE",
                       (name,)).fetchone()
    if row is None:
        raise MigrationError("index '%s' does not exist" % name)
    if row[2] is None:
        raise MigrationError("cannot drop index '%s': it is an internal index of table '%s'" % (name, row[1]))
    conn.execute("DROP INDEX %s" % quote_ident(row[0]))


def op_add_check_constraint(conn, op):
    table, name, expr = op["table"], op["name"], op["expression"]
    if not table_exists(conn, table):
        raise MigrationError("SQL error: no such table: %s" % table)
    tdef = get_table_def(conn, table)
    if tdef.find("check", name):
        raise MigrationError("check constraint '%s' already exists in table '%s'" % (name, table))
    check_sql_fragment(conn, table, expr, "expression")
    bad = conn.execute("SELECT COUNT(*) FROM %s WHERE NOT (%s)" % (quote_ident(table), expr)).fetchone()[0]
    if bad:
        raise MigrationError("check constraint violation: %d existing row(s) in table '%s' violate "
                             "constraint '%s' (%s)" % (bad, table, name, expr))
    tdef.items.append(TableDef._classify("CONSTRAINT %s CHECK (%s)" % (quote_ident(name), expr)))
    recreate_table(conn, table, tdef, [c["name"] for c in get_columns(conn, table)])


def op_drop_check_constraint(conn, op):
    table, name = op["table"], op["name"]
    if not table_exists(conn, table):
        raise MigrationError("SQL error: no such table: %s" % table)
    tdef = get_table_def(conn, table)
    item = tdef.find("check", name)
    if item is None:
        raise MigrationError("check constraint '%s' does not exist in table '%s'" % (name, table))
    tdef.items.remove(item)
    recreate_table(conn, table, tdef, [c["name"] for c in get_columns(conn, table)])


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

DATA_OPS = {"transform_data", "migrate_column_data", "backfill_data"}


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
        # Foreign keys must be disabled while tables are rebuilt (SQLite's
        # documented table-recreation procedure): with enforcement on, dropping
        # a referenced table runs an implicit DELETE that would fire ON DELETE
        # actions on child rows. Because PRAGMA foreign_keys cannot be changed
        # inside a transaction, integrity is enforced explicitly via
        # PRAGMA foreign_key_check after data operations, after add_foreign_key
        # and before commit.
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
                result = dict(OPERATIONS[op["type"]](conn, op) or {})
                if op["type"] in DATA_OPS:
                    foreign_key_violation_check(conn)
                ev = {"event": "operation_applied", "type": op["type"]}
                if op["type"] in ("create_index", "drop_index"):
                    ev["name"] = op["name"]
                    if op["type"] == "create_index":
                        ev["table"] = op["table"]
                else:
                    ev["table"] = op["table"]
                    if "name" in op:
                        ev["name"] = op["name"]
                result.pop("_table", None)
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
            foreign_key_violation_check(conn)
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
