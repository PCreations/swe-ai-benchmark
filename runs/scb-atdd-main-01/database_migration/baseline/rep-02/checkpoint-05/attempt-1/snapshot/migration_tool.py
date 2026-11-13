#!/usr/bin/env python3
"""Database migration tool for SQLite.

Usage:
    python migration_tool.py migrate <migration.json> <database.db>
    python migration_tool.py migrate-all --migrations-dir <dir> <database.db>
    python migration_tool.py validate <migration.json> [--migrations-dir <dir>]
    python migration_tool.py rollback <database.db> [--to-version <v>] [--count <n>]
"""
import heapq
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


def validate_operation(op, index, lenient=False):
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
        if not isinstance(cols, list) or (not cols and not lenient):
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


def validate_migration(data, lenient=False):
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
    norm_ops = [validate_operation(op, i, lenient) for i, op in enumerate(ops)]
    deps = data.get("depends_on")
    if deps is None:
        deps = []
    if not isinstance(deps, list):
        raise schema_error("field 'depends_on' must be an array")
    for d in deps:
        if isinstance(d, bool) or not isinstance(d, int) or d <= 0:
            raise schema_error("field 'depends_on' must contain positive integer versions")
    clean_deps = []
    for d in deps:
        if d not in clean_deps:
            clean_deps.append(d)
    result = {"version": version, "description": data["description"], "operations": norm_ops,
              "depends_on": clean_deps}
    rb = data.get("rollback_operations")
    if rb is not None:
        if not isinstance(rb, list):
            raise schema_error("field 'rollback_operations' must be an array")
        for i, op in enumerate(rb):
            try:
                validate_operation(op, i)
            except MigrationError as e:
                raise MigrationError(str(e).replace("operation %d" % i, "rollback operation %d" % i))
        result["rollback_operations"] = rb
    return result


def load_migration(path, lenient=False):
    if not os.path.isfile(path):
        raise MigrationError("migration file not found: %s" % path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise MigrationError("invalid JSON in migration file: %s" % e)
    except (OSError, UnicodeDecodeError) as e:
        raise MigrationError("cannot read migration file: %s" % e)
    return validate_migration(data, lenient)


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
    if row_key_columns(conn, table) == ["rowid"] and "WITHOUT ROWID" not in " ".join(
            (tdef.suffix or "").upper().split()):
        col_list = "rowid, " + col_list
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




def op_event(op):
    """Base event fields describing an operation (without results)."""
    ev = {"type": op["type"]}
    if op["type"] in ("create_index", "drop_index"):
        if op.get("table"):
            ev["table"] = op["table"]
        ev["name"] = op["name"]
        return ev
    ev["table"] = op["table"]
    if "name" in op:
        ev["name"] = op["name"]
    if op["type"] == "add_column":
        ev["column"] = op["column"]["name"]
    elif op["type"] in ("drop_column", "backfill_data"):
        ev["column"] = op["column"]
    elif op["type"] == "migrate_column_data":
        ev["from_column"] = op["from_column"]
        ev["to_column"] = op["to_column"]
    elif op["type"] == "transform_data":
        ev["columns"] = [t["column"] for t in op["transformations"]]
    return ev


# ---------------------------------------------------------------------------
# Rollback metadata capture
# ---------------------------------------------------------------------------

def row_key_columns(conn, table):
    """Columns that identify rows of `table` stably (primary key, else rowid)."""
    cols = get_columns(conn, table)
    pk = [c["name"] for c in sorted(cols, key=lambda c: c["pk_seq"]) if c["pk_seq"]]
    if pk:
        return pk
    if any(c["name"].lower() in ("rowid", "_rowid_", "oid") for c in cols):
        return None
    sql = " ".join((table_sql(conn, table) or "").upper().split())
    if "WITHOUT ROWID" in sql:
        return None
    return ["rowid"]


def encode_value(v):
    if isinstance(v, (bytes, bytearray, memoryview)):
        return {"__blob__": bytes(v).hex()}
    return v


def decode_value(v):
    if isinstance(v, dict) and "__blob__" in v:
        return bytes.fromhex(v["__blob__"])
    return v


def index_sqls(conn, table):
    return [r[0] for r in conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL "
        "ORDER BY name", (table,)).fetchall()]


def capture_before(conn, op):
    """Collect information needed to reverse `op` (called before it runs)."""
    t = op["type"]
    meta = {}
    if t == "drop_column" and table_exists(conn, op["table"]):
        table, column = op["table"], op["column"]
        cols = get_columns(conn, table)
        col = next((c for c in cols if c["name"] == column), None)
        if col is None:
            return meta
        definition = dict((k, col[k]) for k in
                          ("name", "type", "primary_key", "auto_increment", "not_null", "unique", "default"))
        meta["original_definition"] = definition
        tdef = get_table_def(conn, table)
        item = next((it for it in tdef.items if it["kind"] == "column" and it["column"] == column), None)
        meta["_items_before"] = [it["sql"] for it in tdef.items]
        meta["_indexes_before"] = index_sqls(conn, table)
        if item is not None:
            meta["original_sql"] = item["sql"]
        key = row_key_columns(conn, table)
        if key:
            rows = conn.execute("SELECT %s, %s FROM %s" % (
                ", ".join(quote_ident(k) if k != "rowid" else "rowid" for k in key),
                quote_ident(column), quote_ident(table))).fetchall()
            meta["original_data"] = {"key": key,
                                     "rows": [[encode_value(v) for v in r] for r in rows]}
    elif t == "drop_foreign_key" and table_exists(conn, op["table"]):
        item = get_table_def(conn, op["table"]).find("foreign_key", op["name"])
        if item is not None:
            meta["original_definition"] = {
                "columns": item.get("columns", []),
                "references": {"table": item.get("ref_table"), "columns": item.get("ref_columns", [])},
                "sql": item["sql"],
            }
    elif t == "drop_index":
        row = conn.execute("SELECT name, tbl_name, sql FROM sqlite_master WHERE type='index' "
                           "AND name=? COLLATE NOCASE", (op["name"],)).fetchone()
        if row is not None and row[2]:
            idx_cols = [r[2] for r in conn.execute("PRAGMA index_info(%s)" % quote_ident(row[0])).fetchall()]
            unique = any(r[1] == row[0] and r[2] for r in
                         conn.execute("PRAGMA index_list(%s)" % quote_ident(row[1])).fetchall())
            meta["table"] = row[1]
            meta["original_definition"] = {"name": row[0], "table": row[1], "columns": idx_cols,
                                           "unique": bool(unique), "sql": row[2]}
    elif t == "drop_check_constraint" and table_exists(conn, op["table"]):
        item = get_table_def(conn, op["table"]).find("check", op["name"])
        if item is not None:
            meta["original_definition"] = {"name": op["name"], "expression": item.get("expression"),
                                           "sql": item["sql"]}
    return meta


def capture_after(conn, op, meta):
    """Finish metadata collection after `op` ran."""
    if op["type"] == "drop_column" and "_items_before" in meta:
        table = op["table"]
        after_items = set(it["sql"] for it in get_table_def(conn, table).items)
        after_idx = set(index_sqls(conn, table))
        removed = [s for s in meta.pop("_items_before")
                   if s not in after_items and s != meta.get("original_sql")]
        meta["dependent_constraints"] = removed
        meta["dependent_indexes"] = [s for s in meta.pop("_indexes_before") if s not in after_idx]
    return meta


# ---------------------------------------------------------------------------
# _migrations table
# ---------------------------------------------------------------------------

def ensure_migrations_table(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS _migrations ("
        "version INTEGER PRIMARY KEY, "
        "description TEXT NOT NULL, "
        "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
        "operations TEXT NOT NULL DEFAULT '[]', "
        "rollback_operations TEXT, "
        "depends_on TEXT)")
    names = [r[1] for r in conn.execute("PRAGMA table_info(_migrations)").fetchall()]
    if "operations" not in names:
        conn.execute("ALTER TABLE _migrations ADD COLUMN operations TEXT NOT NULL DEFAULT '[]'")
    if "rollback_operations" not in names:
        conn.execute("ALTER TABLE _migrations ADD COLUMN rollback_operations TEXT")
    if "depends_on" not in names:
        conn.execute("ALTER TABLE _migrations ADD COLUMN depends_on TEXT")


def open_db(db_path):
    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as e:
        raise MigrationError("SQL error: %s" % e)
    # Foreign keys must be disabled while tables are rebuilt (SQLite's
    # documented table-recreation procedure): with enforcement on, dropping
    # a referenced table runs an implicit DELETE that would fire ON DELETE
    # actions on child rows. Because PRAGMA foreign_keys cannot be changed
    # inside a transaction, integrity is enforced explicitly via
    # PRAGMA foreign_key_check after data operations, after add_foreign_key
    # and before commit.
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
    except sqlite3.Error as e:
        conn.close()
        raise MigrationError("SQL error: %s" % e)
    return conn


def applied_versions(conn):
    return set(r[0] for r in conn.execute("SELECT version FROM _migrations").fetchall())


def apply_migration(conn, migration, announce=False):
    """Apply a validated migration in its own transaction and emit events."""
    version = migration["version"]
    if announce:
        emit({"event": "migration_started", "version": version,
              "description": migration["description"]})
    events = []
    stored_ops = []
    conn.execute("BEGIN")
    try:
        for op in migration["operations"]:
            meta = capture_before(conn, op)
            result = dict(OPERATIONS[op["type"]](conn, op) or {})
            if op["type"] in DATA_OPS:
                foreign_key_violation_check(conn)
            stored = dict(op)
            stored.update(capture_after(conn, op, meta))
            stored_ops.append(stored)
            ev = {"event": "operation_applied"}
            base = op_event(op)
            if op["type"] == "drop_index":
                base.pop("table", None)
            ev.update(base)
            result.pop("_table", None)
            ev.update(result)
            ev["version"] = version
            events.append(ev)
        foreign_key_violation_check(conn)
        rb = migration.get("rollback_operations")
        conn.execute("INSERT INTO _migrations (version, description, operations, rollback_operations, "
                     "depends_on) VALUES (?, ?, ?, ?, ?)",
                     (version, migration["description"], json.dumps(stored_ops),
                      None if rb is None else json.dumps(rb),
                      json.dumps(migration.get("depends_on") or [])))
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    for ev in events:
        emit(ev)
    emit({"event": "migration_complete", "version": version,
          "operations_count": len(migration["operations"])})


def check_applied_dependencies(migration, applied):
    """Dependency checks for applying a single migration against a database."""
    version = migration["version"]
    deps = migration.get("depends_on") or []
    if version in deps:
        raise CycleError([version, version])
    for d in deps:
        if d > version:
            raise MigrationError("migration version %d cannot depend on future version %d" % (version, d))
    for d in deps:
        if d not in applied:
            raise MigrationError("dependency version %d not found" % d)


def migrate(migration_path, db_path):
    migration = load_migration(migration_path)
    version = migration["version"]
    conn = open_db(db_path)
    try:
        ensure_migrations_table(conn)
        row = conn.execute("SELECT 1 FROM _migrations WHERE version = ?", (version,)).fetchone()
        if row is not None:
            sys.stderr.write("Warning: Migration version %d already applied, skipping\n" % version)
            emit({"event": "migration_skipped", "version": version, "reason": "already_applied"})
            return
        check_applied_dependencies(migration, applied_versions(conn))
        apply_migration(conn, migration)
    except sqlite3.Error as e:
        raise MigrationError("SQL error: %s" % e)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Dependency graph
# ---------------------------------------------------------------------------

class CycleError(MigrationError):
    def __init__(self, cycle):
        self.cycle = list(cycle)
        MigrationError.__init__(self, "circular dependency detected: cycle [%s]"
                                % ", ".join(str(c) for c in cycle))


def find_cycle(graph, start_order):
    """DFS with white/gray/black colouring. Edges go migration -> dependency.
    Returns the first cycle found (first element == last element) or None."""
    WHITE, GRAY, BLACK = 0, 1, 2
    color = dict((n, WHITE) for n in graph)
    for root in start_order:
        if color.get(root, BLACK) != WHITE:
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
                    return path[path.index(nxt):] + [nxt]
                if color[nxt] == WHITE:
                    color[nxt] = GRAY
                    path.append(nxt)
                    stack.append(iter(graph[nxt]))
                    advanced = True
                    break
            if not advanced:
                color[path.pop()] = BLACK
                stack.pop()
    return None


def topological_order(graph):
    """Kahn's algorithm; dependencies first, ties broken by lowest version."""
    indegree = dict((n, 0) for n in graph)
    dependents = dict((n, []) for n in graph)
    for node, deps in graph.items():
        for d in deps:
            if d in graph:
                indegree[node] += 1
                dependents[d].append(node)
    heap = [n for n, deg in indegree.items() if deg == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        n = heapq.heappop(heap)
        order.append(n)
        for m in dependents[n]:
            indegree[m] -= 1
            if indegree[m] == 0:
                heapq.heappush(heap, m)
    if len(order) != len(graph):
        raise MigrationError("dependency resolution failed: conflicting requirements")
    return order


def check_graph(migrations, start_order):
    """Validate a {version: migration} map and return a topological order.
    Check order: dependency existence, cycles, forward dependencies."""
    graph = dict((v, list(m.get("depends_on") or [])) for v, m in migrations.items())
    for v in start_order:
        for d in graph[v]:
            if d not in graph:
                raise MigrationError("dependency version %d not found" % d)
    cycle = find_cycle(graph, start_order)
    if cycle:
        raise CycleError(cycle)
    for v in start_order:
        for d in graph[v]:
            if d > v:
                raise MigrationError("migration version %d cannot depend on future version %d" % (v, d))
    return topological_order(graph)


def scan_directory(directory, on_discovered=None):
    """Parse every .json file in `directory`. Returns {version: (path, migration)}."""
    if not os.path.isdir(directory):
        raise MigrationError("migrations directory not found: %s" % directory)
    found = []
    for name in sorted(os.listdir(directory)):
        path = os.path.join(directory, name)
        if not name.lower().endswith(".json") or not os.path.isfile(path):
            continue
        try:
            migration = load_migration(path, lenient=True)
        except MigrationError:
            raise MigrationError("invalid migration file: %s" % name)
        found.append((migration["version"], name, path, migration))
    found.sort(key=lambda x: (x[0], x[1]))
    result = {}
    for version, name, path, migration in found:
        if on_discovered:
            on_discovered(name, version)
        if version in result:
            raise MigrationError("duplicate migration version %d: %s and %s"
                                 % (version, os.path.basename(result[version][0]), name))
        result[version] = (path, migration)
    return result


def same_file(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def validate_command(migration_path, migrations_dir=None):
    path = migration_path
    if not os.path.isfile(path) and migrations_dir and not os.path.isabs(path):
        alt = os.path.join(migrations_dir, path)
        if os.path.isfile(alt):
            path = alt
    name = os.path.basename(migration_path)
    emit({"event": "validation_started", "migration_file": name})
    try:
        migration = load_migration(path, lenient=True)
    except MigrationError as e:
        emit({"event": "validation_complete", "status": "invalid"})
        if str(e).startswith("migration file not found"):
            raise
        raise MigrationError("invalid migration file: %s" % name)
    version = migration["version"]
    deps = migration["depends_on"]

    def invalid(err):
        emit({"event": "validation_complete", "version": version, "status": "invalid"})
        raise err

    if migrations_dir is None:
        if deps:
            emit({"event": "dependency_check", "version": version, "depends_on": deps,
                  "status": "warning", "message": "cannot verify dependencies without --migrations-dir"})
        if version in deps:
            emit({"event": "circular_dependency_detected", "cycle": [version, version], "status": "error"})
            invalid(CycleError([version, version]))
        for d in deps:
            if d > version:
                err = MigrationError("migration version %d cannot depend on future version %d" % (version, d))
                emit({"event": "invalid_dependency", "version": version, "dependency": d,
                      "status": "error", "message": str(err)})
                invalid(err)
        emit({"event": "validation_complete", "version": version, "status": "valid"})
        return

    try:
        scanned = scan_directory(migrations_dir)
    except MigrationError as e:
        invalid(e)
    migrations = dict((v, m) for v, (p, m) in scanned.items())
    if version in scanned and not same_file(scanned[version][0], path) and scanned[version][1] != migration:
        invalid(MigrationError("duplicate migration version %d: %s and %s"
                               % (version, name, os.path.basename(scanned[version][0]))))
    migrations[version] = migration

    if deps:
        missing = [d for d in deps if d not in migrations]
        if missing:
            err = MigrationError("dependency version %d not found" % missing[0])
            emit({"event": "dependency_check", "version": version, "depends_on": deps,
                  "status": "error", "message": str(err)})
            invalid(err)
        emit({"event": "dependency_check", "version": version, "depends_on": deps, "status": "ok"})
    start_order = [version] + sorted(v for v in migrations if v != version)
    try:
        check_graph(migrations, start_order)
    except CycleError as e:
        emit({"event": "circular_dependency_detected", "cycle": e.cycle, "status": "error"})
        invalid(e)
    except MigrationError as e:
        emit({"event": "dependency_error", "status": "error", "message": str(e)})
        invalid(e)
    emit({"event": "validation_complete", "version": version, "status": "valid"})


def migrate_all(migrations_dir, db_path):
    emit({"event": "scan_started", "directory": migrations_dir})
    scanned = scan_directory(
        migrations_dir, lambda name, v: emit({"event": "migration_discovered", "file": name, "version": v}))
    emit({"event": "scan_complete", "migrations_found": len(scanned)})
    emit({"event": "dependency_resolution_started"})
    migrations = dict((v, m) for v, (p, m) in scanned.items())
    order = check_graph(migrations, sorted(migrations))
    emit({"event": "dependency_resolved", "order": order})
    # Full (strict) validation of every migration before touching the database.
    strict = {}
    for v in order:
        path = scanned[v][0]
        try:
            strict[v] = load_migration(path)
        except MigrationError:
            raise MigrationError("invalid migration file: %s" % os.path.basename(path))

    conn = open_db(db_path)
    try:
        ensure_migrations_table(conn)
        applied = applied_versions(conn)
        n_applied = n_skipped = 0
        for v in order:
            if v in applied:
                n_skipped += 1
                continue
            check_applied_dependencies(strict[v], applied)
            apply_migration(conn, strict[v], announce=True)
            applied.add(v)
            n_applied += 1
        final = conn.execute("SELECT MAX(version) FROM _migrations").fetchone()[0]
        emit({"event": "batch_complete", "migrations_applied": n_applied,
              "migrations_skipped": n_skipped, "final_version": final if final is not None else 0})
    except sqlite3.Error as e:
        raise MigrationError("SQL error: %s" % e)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Rollback
# ---------------------------------------------------------------------------

class FKRollbackError(MigrationError):
    pass


FK_ROLLBACK_MSG = "cannot rollback: foreign key constraint violation"
NON_REVERSIBLE = {"transform_data", "backfill_data"}
NEEDS_DEFINITION = {"drop_column", "drop_foreign_key", "drop_index", "drop_check_constraint"}


def rb_fail(msg):
    return MigrationError("rollback failed: " + msg)


def rb_require_table(conn, table):
    if not table_exists(conn, table):
        raise rb_fail("table '%s' does not exist" % table)


def referencing_fks(conn, table, column=None):
    """Foreign keys in other tables that reference `table` (optionally `column`)."""
    out = []
    for other, in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        if other == table:
            continue
        for fk in conn.execute("PRAGMA foreign_key_list(%s)" % quote_ident(other)).fetchall():
            if fk[2] == table and (column is None or fk[4] == column or
                                   (fk[4] is None and column_is_pk(conn, table, column))):
                out.append(other)
    return out


def column_is_pk(conn, table, column):
    return any(c["name"] == column and c["pk_seq"] for c in get_columns(conn, table))


def rb_create_table(conn, op):
    table = op["table"]
    rb_require_table(conn, table)
    if referencing_fks(conn, table):
        raise FKRollbackError(FK_ROLLBACK_MSG)
    conn.execute("DROP TABLE %s" % quote_ident(table))
    return {"type": "create_table", "table": table}


def rb_drop_named_column(conn, table, column):
    rb_require_table(conn, table)
    cols = get_columns(conn, table)
    if column not in [c["name"] for c in cols]:
        raise rb_fail("column '%s' does not exist in table '%s'" % (column, table))
    if referencing_fks(conn, table, column):
        raise FKRollbackError(FK_ROLLBACK_MSG)
    for idx in conn.execute("PRAGMA index_list(%s)" % quote_ident(table)).fetchall():
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?",
                           (idx[1],)).fetchone()
        if not sql or sql[0] is None:
            continue
        idx_cols = [r[2] for r in conn.execute("PRAGMA index_info(%s)" % quote_ident(idx[1])).fetchall()]
        if column in idx_cols:
            raise MigrationError("cannot rollback: column '%s' in table '%s' has dependent index '%s'"
                                 % (column, table, idx[1]))
    op_drop_column(conn, {"table": table, "column": column})


def rb_add_column(conn, op):
    table, column = op["table"], op["column"]["name"]
    rb_drop_named_column(conn, table, column)
    return {"type": "add_column", "table": table, "column": column}


def rb_drop_column(conn, op):
    table, column = op["table"], op["column"]
    rb_require_table(conn, table)
    definition = op.get("original_definition") or {"name": column, "type": "TEXT"}
    col = {"name": column, "type": definition.get("type") or "",
           "primary_key": bool(definition.get("primary_key")),
           "auto_increment": bool(definition.get("auto_increment")),
           "not_null": bool(definition.get("not_null")),
           "unique": bool(definition.get("unique")),
           "default": definition.get("default")}
    if column in [c["name"] for c in get_columns(conn, table)]:
        raise rb_fail("column '%s' already exists in table '%s'" % (column, table))

    # 1. Add the column in a relaxed form (ALTER TABLE cannot add NOT NULL /
    #    UNIQUE columns without defaults), keeping a constant default if possible.
    base = "ALTER TABLE %s ADD COLUMN %s %s" % (quote_ident(table), quote_ident(column), col["type"])
    added = False
    if col["default"] is not None:
        try:
            conn.execute(base + " DEFAULT " + col["default"])
            added = True
        except sqlite3.Error:
            pass
    if not added:
        conn.execute(base)

    # 2. Restore preserved data.
    data = op.get("original_data")
    if data and data.get("rows"):
        key = data["key"]
        cur_names = [c["name"] for c in get_columns(conn, table)]
        if all(k == "rowid" or k in cur_names for k in key):
            where = " AND ".join("%s IS ?" % ("rowid" if k == "rowid" else quote_ident(k)) for k in key)
            sql = "UPDATE %s SET %s = ? WHERE %s" % (quote_ident(table), quote_ident(column), where)
            for r in data["rows"]:
                vals = [decode_value(v) for v in r]
                conn.execute(sql, [vals[-1]] + vals[:-1])

    # 3. Restore the full column definition and dependent constraints.
    original_sql = op.get("original_sql") or column_sql(col)
    constraints = list(op.get("dependent_constraints") or [])
    relaxed_needed = (col["not_null"] or col["unique"] or col["primary_key"] or
                      (col["default"] is not None and not added) or constraints)
    if relaxed_needed or op.get("original_sql"):
        tdef = get_table_def(conn, table)
        for it in tdef.items:
            if it["kind"] == "column" and it["column"] == column:
                it["sql"] = original_sql
        existing = set(it["sql"] for it in tdef.items)
        for s in constraints:
            if s not in existing:
                tdef.items.append(TableDef._classify(s))
        try:
            recreate_table(conn, table, tdef, [c["name"] for c in get_columns(conn, table)])
        except MigrationError as e:
            raise rb_fail("cannot restore column '%s' in table '%s': %s" % (column, table, e))
    for s in op.get("dependent_indexes") or []:
        try:
            conn.execute(s)
        except sqlite3.Error as e:
            raise rb_fail("cannot restore index on column '%s' in table '%s': %s" % (column, table, e))
    return {"type": "drop_column", "table": table, "column": column}


def rb_add_foreign_key(conn, op):
    rb_require_table(conn, op["table"])
    try:
        op_drop_foreign_key(conn, op)
    except MigrationError as e:
        raise rb_fail(str(e))
    return {"type": "add_foreign_key", "table": op["table"], "name": op["name"]}


def rb_drop_foreign_key(conn, op):
    table, name = op["table"], op["name"]
    rb_require_table(conn, table)
    tdef = get_table_def(conn, table)
    if tdef.find("foreign_key", name):
        raise rb_fail("foreign key '%s' already exists in table '%s'" % (name, table))
    definition = op["original_definition"]
    tdef.items.append(TableDef._classify(definition["sql"]))
    recreate_table(conn, table, tdef, [c["name"] for c in get_columns(conn, table)])
    if conn.execute("PRAGMA foreign_key_check(%s)" % quote_ident(table)).fetchall():
        raise FKRollbackError(FK_ROLLBACK_MSG)
    return {"type": "drop_foreign_key", "table": table, "name": name}


def rb_create_index(conn, op):
    rb_require_table(conn, op["table"])
    row = conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND name=? COLLATE NOCASE",
                       (op["name"],)).fetchone()
    if row is None:
        raise rb_fail("index '%s' does not exist" % op["name"])
    conn.execute("DROP INDEX %s" % quote_ident(row[0]))
    return {"type": "create_index", "table": op["table"], "name": op["name"]}


def rb_drop_index(conn, op):
    definition = op["original_definition"]
    table = definition["table"]
    rb_require_table(conn, table)
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name=? COLLATE NOCASE",
                    (op["name"],)).fetchone():
        raise rb_fail("index '%s' already exists" % op["name"])
    try:
        conn.execute(definition["sql"])
    except sqlite3.IntegrityError as e:
        raise rb_fail("cannot re-create index '%s': %s" % (op["name"], e))
    return {"type": "drop_index", "table": table, "name": op["name"]}


def rb_add_check_constraint(conn, op):
    rb_require_table(conn, op["table"])
    op_drop_check_constraint(conn, op)
    return {"type": "add_check_constraint", "table": op["table"], "name": op["name"]}


def rb_drop_check_constraint(conn, op):
    rb_require_table(conn, op["table"])
    expr = op["original_definition"]["expression"]
    op_add_check_constraint(conn, {"table": op["table"], "name": op["name"], "expression": expr})
    return {"type": "drop_check_constraint", "table": op["table"], "name": op["name"]}


def rb_migrate_column_data(conn, op):
    table = op["table"]
    rb_require_table(conn, table)
    op_migrate_column_data(conn, {"table": table, "from_column": op["to_column"],
                                  "to_column": op["from_column"], "default_value": None})
    return {"type": "migrate_column_data", "table": table,
            "from_column": op["to_column"], "to_column": op["from_column"]}


AUTO_ROLLBACK = {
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


def run_explicit_rollback_op(conn, op):
    if op["type"] != "create_table" and op.get("table") and not table_exists(conn, op["table"]):
        raise rb_fail("table '%s' does not exist" % op["table"])
    OPERATIONS[op["type"]](conn, op)
    if op["type"] in DATA_OPS:
        if conn.execute("PRAGMA foreign_key_check").fetchall():
            raise FKRollbackError(FK_ROLLBACK_MSG)
    return op_event(op)


def wrap_rollback_error(e):
    msg = str(e)
    if isinstance(e, FKRollbackError) or msg.startswith("rollback failed") or msg.startswith("cannot rollback"):
        return e
    if "foreign key violation" in msg:
        return FKRollbackError(FK_ROLLBACK_MSG)
    return rb_fail(msg)


def plan_rollback(version, ops, rollback_ops):
    """Return a list of (kind, op) steps, or raise if the version is not reversible."""
    if rollback_ops is not None:
        return [("explicit", op) for op in rollback_ops]
    for op in ops:
        t = op.get("type")
        if t in NON_REVERSIBLE or t not in AUTO_ROLLBACK:
            raise MigrationError("cannot rollback version %d: missing rollback_operations for %s" % (version, t))
        if t in NEEDS_DEFINITION and t != "drop_column" and not op.get("original_definition"):
            raise MigrationError("cannot rollback version %d: missing rollback_operations for %s" % (version, t))
    return [("auto", op) for op in reversed(ops)]


def parse_deps(deps_json):
    try:
        deps = json.loads(deps_json) if deps_json else []
    except ValueError:
        return []
    return [d for d in deps if isinstance(d, int)] if isinstance(deps, list) else []


def order_rollback_targets(applied, targets):
    """Order rollback targets so dependents are rolled back before their
    dependencies, and refuse rollbacks that would leave a remaining migration
    without one of its dependencies. Returns rows without the depends_on field."""
    deps = dict((r[0], parse_deps(r[4])) for r in applied)
    target_set = set(r[0] for r in targets)
    for r in applied:
        if r[0] in target_set:
            continue
        for d in deps[r[0]]:
            if d in target_set:
                raise MigrationError("cannot rollback version %d: version %d depends on it" % (d, r[0]))
    # Kahn's algorithm on the reversed graph (restricted to targets): a version
    # can be rolled back once every target that depends on it has been.
    pending = dict((v, 0) for v in target_set)
    for v in target_set:
        for d in deps[v]:
            if d in target_set and d != v:
                pending[d] += 1
    heap = [-v for v, n in pending.items() if n == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        v = -heapq.heappop(heap)
        order.append(v)
        for d in deps[v]:
            if d in target_set and d != v:
                pending[d] -= 1
                if pending[d] == 0:
                    heapq.heappush(heap, -d)
    if len(order) != len(target_set):
        raise MigrationError("dependency resolution failed: conflicting requirements")
    rows = dict((r[0], r[:4]) for r in targets)
    return [rows[v] for v in order]


def rollback(db_path, to_version=None, count=None):
    if not os.path.isfile(db_path):
        raise MigrationError("no migrations to rollback")
    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as e:
        raise MigrationError("SQL error: %s" % e)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        if not table_exists(conn, "_migrations"):
            raise MigrationError("no migrations to rollback")
        names = [r[1] for r in conn.execute("PRAGMA table_info(_migrations)").fetchall()]
        cols = "version, description, %s, %s, %s" % (
            "operations" if "operations" in names else "NULL",
            "rollback_operations" if "rollback_operations" in names else "NULL",
            "depends_on" if "depends_on" in names else "NULL")
        applied = conn.execute("SELECT %s FROM _migrations ORDER BY version DESC" % cols).fetchall()
        if not applied:
            raise MigrationError("no migrations to rollback")
        versions = [r[0] for r in applied]
        if to_version is not None:
            if to_version != 0 and to_version not in versions:
                raise MigrationError("version %d not found" % to_version)
            targets = [r for r in applied if r[0] > to_version]
        else:
            targets = applied[:count if count is not None else 1]
        targets = order_rollback_targets(applied, targets)

        plans = []
        for version, description, ops_json, rb_json in targets:
            try:
                ops = json.loads(ops_json) if ops_json else []
                rb_ops = json.loads(rb_json) if rb_json else None
            except ValueError:
                raise MigrationError("cannot rollback version %d: corrupted operation metadata" % version)
            if rb_ops is not None:
                rb_ops = [validate_operation(op, i) for i, op in enumerate(rb_ops)]
            plans.append((version, description, plan_rollback(version, ops, rb_ops)))

        events = []
        rolled = []
        conn.execute("BEGIN")
        try:
            for version, description, steps in plans:
                events.append({"event": "rollback_started", "version": version, "description": description})
                for kind, op in steps:
                    try:
                        if kind == "explicit":
                            ev = run_explicit_rollback_op(conn, op)
                        else:
                            ev = AUTO_ROLLBACK[op["type"]](conn, op)
                    except MigrationError as e:
                        raise wrap_rollback_error(e)
                    except sqlite3.Error as e:
                        raise rb_fail(str(e))
                    out = {"event": "operation_rolled_back"}
                    out.update(ev)
                    out["version"] = version
                    events.append(out)
                conn.execute("DELETE FROM _migrations WHERE version = ?", (version,))
                events.append({"event": "rollback_complete", "version": version})
                rolled.append(version)
            if conn.execute("PRAGMA foreign_key_check").fetchall():
                raise FKRollbackError(FK_ROLLBACK_MSG)
            final = conn.execute("SELECT MAX(version) FROM _migrations").fetchone()[0]
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        for ev in events:
            emit(ev)
        emit({"event": "rollback_finished", "versions_rolled_back": rolled,
              "final_version": final if final is not None else 0})
    except sqlite3.Error as e:
        raise MigrationError("SQL error: %s" % e)
    finally:
        conn.close()


USAGE = ("Usage:\n"
         "  python migration_tool.py migrate <migration.json> <database.db>\n"
         "  python migration_tool.py migrate-all --migrations-dir <dir> <database.db>\n"
         "  python migration_tool.py validate <migration.json> [--migrations-dir <dir>]\n"
         "  python migration_tool.py rollback <database.db> [--to-version <version>] [--count <n>]")


def parse_int(value, name, minimum):
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValueError("%s must be an integer" % name)
    if n < minimum:
        raise ValueError("%s must be >= %d" % (name, minimum))
    return n


def parse_dir_option(rest):
    """Split args into (positionals, migrations_dir)."""
    positionals, mdir = [], None
    i = 0
    while i < len(rest):
        arg = rest[i]
        if arg.startswith("--migrations-dir="):
            mdir = arg.split("=", 1)[1]
            i += 1
        elif arg == "--migrations-dir":
            if i + 1 >= len(rest):
                raise ValueError("--migrations-dir requires a value")
            mdir = rest[i + 1]
            i += 2
        elif arg.startswith("--"):
            raise ValueError("unexpected argument '%s'" % arg)
        else:
            positionals.append(arg)
            i += 1
    return positionals, mdir


def main(argv):
    try:
        if argv and argv[0] in ("validate", "migrate-all"):
            try:
                pos, mdir = parse_dir_option(argv[1:])
                if len(pos) != 1:
                    raise ValueError("expected exactly one %s argument"
                                     % ("migration file" if argv[0] == "validate" else "database"))
                if argv[0] == "migrate-all" and not mdir:
                    raise ValueError("--migrations-dir is required")
            except ValueError as e:
                sys.stderr.write("Error: invalid arguments: %s\n%s\n" % (e, USAGE))
                return 1
            if argv[0] == "validate":
                validate_command(pos[0], mdir)
            else:
                migrate_all(mdir, pos[0])
            return 0
        if len(argv) == 3 and argv[0] == "migrate":
            migrate(argv[1], argv[2])
            return 0
        if len(argv) >= 2 and argv[0] == "rollback":
            db_path, rest = argv[1], argv[2:]
            to_version = count = None
            i = 0
            try:
                while i < len(rest):
                    arg = rest[i]
                    if arg.startswith("--to-version=") or arg.startswith("--count="):
                        arg, val = arg.split("=", 1)
                        i += 1
                    elif arg in ("--to-version", "--count") and i + 1 < len(rest):
                        val = rest[i + 1]
                        i += 2
                    else:
                        raise ValueError("unexpected argument '%s'" % arg)
                    if arg == "--to-version":
                        to_version = parse_int(val, "--to-version", 0)
                    else:
                        count = parse_int(val, "--count", 1)
                if to_version is not None and count is not None:
                    raise ValueError("--to-version and --count cannot be used together")
            except ValueError as e:
                sys.stderr.write("Error: invalid arguments: %s\n%s\n" % (e, USAGE))
                return 1
            rollback(db_path, to_version, count)
            return 0
    except MigrationError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    sys.stderr.write("Error: invalid arguments\n%s\n" % USAGE)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
