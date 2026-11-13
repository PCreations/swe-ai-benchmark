#!/usr/bin/env python3
"""Database migration tool: applies JSON schema migrations to SQLite databases."""

import argparse
import json
import os
import re
import sqlite3
import sys

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
VALID_TYPES = {"INTEGER", "TEXT", "REAL", "BLOB", "TIMESTAMP"}
FK_ACTIONS = ("CASCADE", "RESTRICT", "SET NULL", "NO ACTION", "SET DEFAULT")

# Operation types and whether they require a "table" field.
OPERATION_TYPES = {
    "create_table": True,
    "add_column": True,
    "drop_column": True,
    "transform_data": True,
    "migrate_column_data": True,
    "backfill_data": True,
    "add_foreign_key": True,
    "drop_foreign_key": True,
    "create_index": True,
    "drop_index": False,
    "add_check_constraint": True,
    "drop_check_constraint": True,
}

# Operations that modify row data (foreign keys are verified afterwards).
DATA_OPERATIONS = {"transform_data", "migrate_column_data", "backfill_data"}

MIGRATIONS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS _migrations (
  version INTEGER PRIMARY KEY,
  description TEXT NOT NULL,
  applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
"""


class MigrationError(Exception):
    """Error with a fully formatted message (without the 'Error: ' prefix)."""


def schema_error(msg):
    return MigrationError(f"invalid migration schema: {msg}")


def op_error(msg):
    return MigrationError(f"invalid operation: {msg}")


def quote_ident(name):
    return '"' + name.replace('"', '""') + '"'


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


# ------------------------------------------------------------------ validation


def _require(obj, field, where):
    if field not in obj:
        suffix = f" in {where}" if where else ""
        raise schema_error(f"missing required field '{field}'{suffix}")
    return obj[field]


def _validate_identifier(value, kind):
    if not isinstance(value, str) or not IDENT_RE.match(value):
        raise schema_error(f"invalid {kind} name: {value!r}")


def _validate_bool(col, field):
    val = col.get(field, False)
    if not isinstance(val, bool):
        raise schema_error(f"field '{field}' of column {col.get('name')!r} must be a boolean")
    return val


def _validate_column_list(value, field, where):
    if not isinstance(value, list) or not value:
        raise schema_error(f"'{field}' in {where} must be a non-empty list of column names")
    for name in value:
        _validate_identifier(name, "column")
    if len(set(value)) != len(value):
        raise schema_error(f"duplicate column in '{field}' of {where}")


def _validate_nonempty_string(value, field, where):
    if not isinstance(value, str) or not value.strip():
        raise schema_error(f"'{field}' in {where} must be a non-empty string")


def validate_column(col, where):
    if not isinstance(col, dict):
        raise schema_error(f"column definition in {where} must be an object")
    name = _require(col, "name", where + " column")
    _validate_identifier(name, "column")
    ctype = _require(col, "type", f"column '{name}'")
    if not isinstance(ctype, str) or ctype.upper() not in VALID_TYPES:
        raise schema_error(
            f"invalid type {ctype!r} for column '{name}' "
            f"(expected one of {', '.join(sorted(VALID_TYPES))})"
        )
    pk = _validate_bool(col, "primary_key")
    ai = _validate_bool(col, "auto_increment")
    _validate_bool(col, "not_null")
    _validate_bool(col, "unique")
    default = col.get("default")
    if default is not None and not isinstance(default, str):
        raise schema_error(f"default for column '{name}' must be a string SQL expression or null")
    if ai and (ctype.upper() != "INTEGER" or not pk):
        raise schema_error(
            f"auto_increment on column '{name}' requires an INTEGER primary_key column"
        )


def validate_operation(op, index):
    where = f"operation {index}"
    if not isinstance(op, dict):
        raise schema_error(f"{where} must be an object")
    otype = _require(op, "type", where)
    if not isinstance(otype, str) or otype not in OPERATION_TYPES:
        raise schema_error(f"unknown operation type {otype!r} in {where}")
    if OPERATION_TYPES[otype]:
        table = _require(op, "table", where)
        _validate_identifier(table, "table")

    if otype == "create_table":
        columns = _require(op, "columns", where)
        if not isinstance(columns, list) or not columns:
            raise schema_error(f"'columns' in {where} must be a non-empty list")
        seen = set()
        pk_count = 0
        for col in columns:
            validate_column(col, where)
            if col["name"] in seen:
                raise schema_error(f"duplicate column '{col['name']}' in {where}")
            seen.add(col["name"])
            if col.get("primary_key", False):
                pk_count += 1
        if pk_count > 1:
            raise schema_error(f"at most one primary key column allowed in {where}")
    elif otype == "add_column":
        column = _require(op, "column", where)
        validate_column(column, where)
    elif otype == "drop_column":
        column = _require(op, "column", where)
        _validate_identifier(column, "column")
    elif otype == "transform_data":
        transformations = _require(op, "transformations", where)
        if not isinstance(transformations, list) or not transformations:
            raise schema_error(f"'transformations' in {where} must be a non-empty list")
        for j, tr in enumerate(transformations):
            tw = f"transformation {j} of {where}"
            if not isinstance(tr, dict):
                raise schema_error(f"{tw} must be an object")
            _validate_identifier(_require(tr, "column", tw), "column")
            _validate_nonempty_string(_require(tr, "expression", tw), "expression", tw)
    elif otype == "migrate_column_data":
        _validate_identifier(_require(op, "from_column", where), "column")
        _validate_identifier(_require(op, "to_column", where), "column")
        _validate_literal(op.get("default_value"), "default_value", where)
    elif otype == "backfill_data":
        _validate_identifier(_require(op, "column", where), "column")
        value = _require(op, "value", where)
        _validate_literal(value, "value", where)
        if isinstance(value, str) and not value.strip():
            raise schema_error(f"'value' in {where} must not be an empty expression")
        cond = op.get("where")
        if cond is not None and (not isinstance(cond, str) or not cond.strip()):
            raise schema_error(f"'where' in {where} must be a non-empty string")
    elif otype == "add_foreign_key":
        _validate_identifier(_require(op, "name", where), "foreign key")
        columns = _require(op, "columns", where)
        _validate_column_list(columns, "columns", where)
        refs = _require(op, "references", where)
        if not isinstance(refs, dict):
            raise schema_error(f"'references' in {where} must be an object")
        _validate_identifier(_require(refs, "table", f"references of {where}"), "table")
        ref_cols = _require(refs, "columns", f"references of {where}")
        _validate_column_list(ref_cols, "references.columns", where)
        if len(columns) != len(ref_cols):
            raise schema_error(
                f"foreign key in {where} has {len(columns)} column(s) but references "
                f"{len(ref_cols)} column(s)"
            )
        for field in ("on_delete", "on_update"):
            action = op.get(field)
            if action is None:
                continue
            if not isinstance(action, str) or _normalize_action(action) not in FK_ACTIONS:
                raise schema_error(
                    f"invalid {field} action {action!r} in {where} "
                    f"(expected one of {', '.join(FK_ACTIONS)})"
                )
    elif otype in ("drop_foreign_key", "drop_check_constraint"):
        kind = "foreign key" if otype == "drop_foreign_key" else "constraint"
        _validate_identifier(_require(op, "name", where), kind)
    elif otype == "create_index":
        _validate_identifier(_require(op, "name", where), "index")
        _validate_column_list(_require(op, "columns", where), "columns", where)
        unique = op.get("unique", False)
        if not isinstance(unique, bool):
            raise schema_error(f"'unique' in {where} must be a boolean")
    elif otype == "drop_index":
        _validate_identifier(_require(op, "name", where), "index")
    elif otype == "add_check_constraint":
        _validate_identifier(_require(op, "name", where), "constraint")
        _validate_nonempty_string(_require(op, "expression", where), "expression", where)


def _normalize_action(action):
    return " ".join(action.upper().split())


def _validate_literal(value, field, where):
    if value is not None and not isinstance(value, (str, int, float, bool)):
        raise schema_error(f"'{field}' in {where} must be a string, number, boolean or null")


def validate_migration(data):
    if not isinstance(data, dict):
        raise schema_error("top-level value must be an object")
    for field in ("version", "description", "operations"):
        if field not in data:
            raise schema_error(f"missing required field '{field}'")
    version = data["version"]
    if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
        raise schema_error("'version' must be a positive integer")
    if not isinstance(data["description"], str):
        raise schema_error("'description' must be a string")
    operations = data["operations"]
    if not isinstance(operations, list):
        raise schema_error("'operations' must be a list")
    for i, op in enumerate(operations):
        validate_operation(op, i)


def load_migration(path):
    if not os.path.isfile(path):
        raise MigrationError(f"migration file not found: {path}")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except json.JSONDecodeError as exc:
        raise MigrationError(f"invalid JSON in migration file {path}: {exc}")
    except (OSError, UnicodeDecodeError) as exc:
        raise MigrationError(f"cannot read migration file {path}: {exc}")
    validate_migration(data)
    return data


# ------------------------------------------------------------------ SQL helpers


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
        parts.append(f"DEFAULT {col['default']}")
    return " ".join(parts)


def table_exists(conn, table):
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def table_columns(conn, table):
    return conn.execute(f"PRAGMA table_info({quote_ident(table)})").fetchall()


def require_table(conn, table):
    if not table_exists(conn, table):
        raise op_error(f"table '{table}' does not exist")


def require_column(conn, table, column):
    if column not in {r[1] for r in table_columns(conn, table)}:
        raise op_error(f"column '{column}' does not exist in table '{table}'")


# ------------------------------------------------------------------ CREATE TABLE parsing

_CONSTRAINT_KEYWORDS = {"CONSTRAINT", "PRIMARY", "UNIQUE", "CHECK", "FOREIGN"}
_IDENT_TOKEN = r'(?:"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]|[A-Za-z_][A-Za-z0-9_$]*)'


def _unquote(token):
    token = token.strip()
    if len(token) >= 2:
        if token[0] == '"' and token[-1] == '"':
            return token[1:-1].replace('""', '"')
        if token[0] == "`" and token[-1] == "`":
            return token[1:-1]
        if token[0] == "[" and token[-1] == "]":
            return token[1:-1]
    return token


def _split_top_level(body):
    """Split the body of a CREATE TABLE statement on top-level commas."""
    items, depth, start, i, n = [], 0, 0, 0, len(body)
    while i < n:
        ch = body[i]
        if ch in "'\"`":
            j = i + 1
            while j < n:
                if body[j] == ch:
                    if j + 1 < n and body[j + 1] == ch:
                        j += 2
                        continue
                    break
                j += 1
            i = j + 1
            continue
        if ch == "[":
            j = body.find("]", i)
            i = (j if j >= 0 else n) + 1
            continue
        if ch == "-" and body.startswith("--", i):
            j = body.find("\n", i)
            i = (j if j >= 0 else n)
            continue
        if ch == "/" and body.startswith("/*", i):
            j = body.find("*/", i + 2)
            i = (j + 2 if j >= 0 else n)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            items.append(body[start:i].strip())
            start = i + 1
        i += 1
    tail = body[start:].strip()
    if tail:
        items.append(tail)
    return items


class TableDef:
    """Structured view of a table's CREATE TABLE statement."""

    def __init__(self, prefix, items, suffix):
        self.prefix = prefix  # e.g. 'CREATE TABLE "x" ('
        self.items = items  # list of dicts: {kind, sql, name, constraint, columns}
        self.suffix = suffix  # text after closing paren (e.g. WITHOUT ROWID)

    def columns(self):
        return [it for it in self.items if it["kind"] == "column"]

    def constraints(self, ctype=None):
        return [
            it for it in self.items
            if it["kind"] == "constraint" and (ctype is None or it["constraint"] == ctype)
        ]

    def find_named(self, ctype, name):
        for it in self.constraints(ctype):
            if it["name"] is not None and it["name"].lower() == name.lower():
                return it
        return None

    def body_sql(self):
        return ", ".join(it["sql"] for it in self.items)

    def create_sql(self, table_name):
        return f"CREATE TABLE {quote_ident(table_name)} ({self.body_sql()}){self.suffix}"


def _paren_columns(sql_fragment):
    m = re.search(r"\(([^()]*)\)", sql_fragment)
    if not m:
        return []
    cols = []
    for part in m.group(1).split(","):
        part = part.strip()
        tok = re.match(_IDENT_TOKEN, part)
        if tok:
            cols.append(_unquote(tok.group(0)))
    return cols


def _parse_item(sql):
    first = re.match(_IDENT_TOKEN, sql)
    first_tok = first.group(0) if first else ""
    if first_tok and first_tok[0] not in "\"`[" and first_tok.upper() in _CONSTRAINT_KEYWORDS:
        name = None
        rest = sql
        if first_tok.upper() == "CONSTRAINT":
            m = re.match(r"CONSTRAINT\s+(" + _IDENT_TOKEN + r")\s*", sql, re.I)
            if m:
                name = _unquote(m.group(1))
                rest = sql[m.end():]
        kw = re.match(r"[A-Za-z]+", rest)
        ctype = kw.group(0).upper() if kw else ""
        if ctype == "PRIMARY":
            ctype = "PRIMARY KEY"
        elif ctype == "FOREIGN":
            ctype = "FOREIGN KEY"
        cols = _paren_columns(rest) if ctype in ("PRIMARY KEY", "UNIQUE", "FOREIGN KEY") else []
        return {"kind": "constraint", "sql": sql, "name": name, "constraint": ctype,
                "columns": cols}
    return {"kind": "column", "sql": sql, "name": _unquote(first_tok), "constraint": None,
            "columns": [_unquote(first_tok)]}


def get_table_def(conn, table):
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    if not row or not row[0]:
        raise op_error(f"cannot read schema of table '{table}'")
    sql = row[0]
    open_idx = sql.index("(")
    close_idx = sql.rindex(")")
    body = sql[open_idx + 1:close_idx]
    items = [_parse_item(s) for s in _split_top_level(body) if s]
    return TableDef(sql[:open_idx + 1], items, sql[close_idx + 1:])


def rebuild_table(conn, table, tdef, copy_columns=None, skip_index=None):
    """Recreate `table` from `tdef`, copying data and recreating indexes.

    Must run with foreign key enforcement disabled (the caller verifies
    referential integrity afterwards with PRAGMA foreign_key_check).
    """
    if copy_columns is None:
        copy_columns = [c["name"] for c in tdef.columns()]
    index_sqls = []
    for name, idx_sql in conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name=? "
        "AND sql IS NOT NULL",
        (table,),
    ).fetchall():
        if skip_index and skip_index(name):
            continue
        index_sqls.append(idx_sql)
    trigger_sqls = [
        r[0] for r in conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger' AND tbl_name=? "
            "AND sql IS NOT NULL",
            (table,),
        ).fetchall()
    ]

    tmp = f"_migration_tmp_{table}"
    n = 0
    while table_exists(conn, tmp):
        n += 1
        tmp = f"_migration_tmp_{table}_{n}"

    col_list = ", ".join(quote_ident(c) for c in copy_columns)
    conn.execute(tdef.create_sql(tmp))
    try:
        conn.execute(
            f"INSERT INTO {quote_ident(tmp)} ({col_list}) "
            f"SELECT {col_list} FROM {quote_ident(table)}"
        )
    except sqlite3.IntegrityError as exc:
        msg = str(exc)
        if msg.upper().startswith("CHECK CONSTRAINT FAILED"):
            detail = msg.split(":", 1)[1].strip() if ":" in msg else ""
            raise MigrationError(
                f"check constraint violation: existing rows in table '{table}' violate "
                f"constraint{(' ' + repr(detail)) if detail else ''}"
            )
        raise MigrationError(f"constraint violation while rebuilding table '{table}': {msg}")
    conn.execute(f"DROP TABLE {quote_ident(table)}")
    conn.execute(f"ALTER TABLE {quote_ident(tmp)} RENAME TO {quote_ident(table)}")
    for s in index_sqls + trigger_sqls:
        conn.execute(s)


# ------------------------------------------------------------------ foreign key checks


def check_foreign_keys(conn, table, fk_ids=None):
    rows = conn.execute(f"PRAGMA foreign_key_check({quote_ident(table)})").fetchall()
    for child, _rowid, parent, fkid in rows:
        if fk_ids is not None and fkid not in fk_ids:
            continue
        raise MigrationError(
            f"foreign key violation: referenced row in '{parent}' table does not exist "
            f"(table '{child}')"
        )


def _fk_graph(conn):
    graph = {}
    for (name,) in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall():
        for r in conn.execute(f"PRAGMA foreign_key_list({quote_ident(name)})").fetchall():
            if r[2] != name:
                graph.setdefault(name, set()).add(r[2])
    return graph


def _reaches(graph, start, target):
    seen, stack = set(), [start]
    while stack:
        node = stack.pop()
        if node == target:
            return True
        if node in seen:
            continue
        seen.add(node)
        stack.extend(graph.get(node, ()))
    return False


def _type_class(decl):
    decl = (decl or "").upper()
    if not decl:
        return None
    if "INT" in decl:
        return "numeric"
    if any(k in decl for k in ("CHAR", "CLOB", "TEXT")):
        return "text"
    if "BLOB" in decl:
        return "blob"
    if any(k in decl for k in ("REAL", "FLOA", "DOUB")):
        return "numeric"
    if decl in ("TIMESTAMP", "DATETIME", "DATE"):
        return "timestamp"
    return "numeric"


# ------------------------------------------------------------------ operations


def op_create_table(conn, op):
    table = op["table"]
    if table_exists(conn, table):
        raise op_error(f"table '{table}' already exists")
    cols = ", ".join(column_sql(c) for c in op["columns"])
    conn.execute(f"CREATE TABLE {quote_ident(table)} ({cols})")


def op_add_column(conn, op):
    table = op["table"]
    col = op["column"]
    require_table(conn, table)
    existing = {r[1] for r in table_columns(conn, table)}
    if col["name"] in existing:
        raise op_error(f"column '{col['name']}' already exists in table '{table}'")
    conn.execute(f"ALTER TABLE {quote_ident(table)} ADD COLUMN {column_sql(col)}")


def op_drop_column(conn, op):
    table = op["table"]
    column = op["column"]
    require_table(conn, table)
    info = table_columns(conn, table)
    names = [r[1] for r in info]
    if column not in names:
        raise op_error(f"column '{column}' does not exist in table '{table}'")
    if len(names) == 1:
        raise op_error(f"cannot drop column '{column}': it is the only column in table '{table}'")
    target = next(r for r in info if r[1] == column)
    if target[5]:
        raise op_error(f"cannot drop primary key column '{column}' from table '{table}'")

    # Refuse if other tables reference this column.
    for (other,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        if other == table:
            continue
        for r in conn.execute(f"PRAGMA foreign_key_list({quote_ident(other)})").fetchall():
            if r[2] == table and r[4] == column:
                raise op_error(
                    f"cannot drop column '{column}': it is referenced by a foreign key "
                    f"on table '{other}'"
                )

    tdef = get_table_def(conn, table)
    col_re = re.compile(
        r'(?<![A-Za-z0-9_$])(?:"' + re.escape(column.replace('"', '""')) + r'"|`'
        + re.escape(column) + r"`|\[" + re.escape(column) + r"\]|"
        + re.escape(column) + r")(?![A-Za-z0-9_$])",
        re.I,
    )
    new_items = []
    for it in tdef.items:
        if it["kind"] == "column":
            if it["name"] == column:
                continue
        elif it["constraint"] == "CHECK":
            if col_re.search(it["sql"]):
                label = f"'{it['name']}'" if it["name"] else "on the table"
                raise op_error(
                    f"cannot drop column '{column}': it is used by check constraint {label}"
                )
        elif column in it["columns"]:
            continue
        new_items.append(it)
    tdef.items = new_items

    def skip_index(idx_name):
        cols = [r[2] for r in conn.execute(f"PRAGMA index_info({quote_ident(idx_name)})")]
        return column in cols

    keep = [n for n in names if n != column]
    rebuild_table(conn, table, tdef, copy_columns=keep, skip_index=skip_index)


def _data_error(op, exc):
    return MigrationError(
        f"data migration failed in {op['type']} on table '{op['table']}': {exc}"
    )


def _value_sql(value):
    """Return (sql, params) for a value: strings are SQL expressions,
    JSON numbers/booleans/null are bound as literal values."""
    if isinstance(value, str):
        return f"({value})", ()
    if isinstance(value, bool):
        value = int(value)
    return "?", (value,)


def op_transform_data(conn, op):
    table = op["table"]
    require_table(conn, table)
    for tr in op["transformations"]:
        column = tr["column"]
        if column not in {r[1] for r in table_columns(conn, table)}:
            conn.execute(f"ALTER TABLE {quote_ident(table)} ADD COLUMN {quote_ident(column)}")
        try:
            conn.execute(
                f"UPDATE {quote_ident(table)} SET {quote_ident(column)} = ({tr['expression']})"
            )
        except sqlite3.Error as exc:
            raise _data_error(op, f"invalid expression for column '{column}': {exc}")


def op_migrate_column_data(conn, op):
    table = op["table"]
    src, dst = op["from_column"], op["to_column"]
    require_table(conn, table)
    require_column(conn, table, src)
    require_column(conn, table, dst)
    default = op.get("default_value")
    if isinstance(default, bool):
        default = int(default)
    try:
        if default is None:
            conn.execute(
                f"UPDATE {quote_ident(table)} SET {quote_ident(dst)} = {quote_ident(src)}"
            )
        else:
            conn.execute(
                f"UPDATE {quote_ident(table)} SET {quote_ident(dst)} = "
                f"COALESCE({quote_ident(src)}, ?)",
                (default,),
            )
    except sqlite3.Error as exc:
        raise _data_error(op, exc)


def op_backfill_data(conn, op):
    table = op["table"]
    column = op["column"]
    require_table(conn, table)
    require_column(conn, table, column)
    value_sql, params = _value_sql(op["value"])
    sql = f"UPDATE {quote_ident(table)} SET {quote_ident(column)} = {value_sql}"
    if op.get("where") is not None:
        sql += f" WHERE ({op['where']})"
    try:
        conn.execute(sql, params)
    except sqlite3.Error as exc:
        raise _data_error(op, exc)


def _is_unique_key(conn, table, columns):
    """True if `columns` (as a set) are the primary key or covered by a unique index."""
    info = table_columns(conn, table)
    pk = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]]
    if pk and set(pk) == set(columns):
        return True
    for idx in conn.execute(f"PRAGMA index_list({quote_ident(table)})").fetchall():
        if not idx[2] or (len(idx) > 4 and idx[4]):  # not unique, or partial
            continue
        cols = [r[2] for r in conn.execute(f"PRAGMA index_info({quote_ident(idx[1])})")]
        if set(cols) == set(columns) and len(cols) == len(columns):
            return True
    return False


def op_add_foreign_key(conn, op):
    table, name = op["table"], op["name"]
    columns = op["columns"]
    ref_table = op["references"]["table"]
    ref_columns = op["references"]["columns"]
    if not table_exists(conn, table):
        raise op_error(f"cannot add foreign key: table '{table}' does not exist")
    if not table_exists(conn, ref_table):
        raise op_error(f"cannot add foreign key: referenced table '{ref_table}' does not exist")
    local = {r[1]: r for r in table_columns(conn, table)}
    for c in columns:
        if c not in local:
            raise op_error(f"cannot add foreign key: column '{table}.{c}' does not exist")
    remote = {r[1]: r for r in table_columns(conn, ref_table)}
    for c in ref_columns:
        if c not in remote:
            raise op_error(
                f"cannot add foreign key: referenced column '{ref_table}.{c}' does not exist"
            )
    for lc, rc in zip(columns, ref_columns):
        lt, rt = _type_class(local[lc][2]), _type_class(remote[rc][2])
        if lt is not None and rt is not None and lt != rt:
            raise op_error(
                f"cannot add foreign key: column '{table}.{lc}' ({local[lc][2]}) is not "
                f"compatible with referenced column '{ref_table}.{rc}' ({remote[rc][2]})"
            )
    if not _is_unique_key(conn, ref_table, ref_columns):
        raise op_error(
            f"cannot add foreign key: referenced column(s) "
            f"{', '.join(ref_table + '.' + c for c in ref_columns)} must be a primary key "
            f"or have a unique index"
        )

    tdef = get_table_def(conn, table)
    if tdef.find_named("FOREIGN KEY", name):
        raise op_error(f"foreign key '{name}' already exists on table '{table}'")
    if ref_table != table:
        if _reaches(_fk_graph(conn), ref_table, table):
            raise op_error(
                f"cannot add foreign key '{name}': circular foreign key dependency between "
                f"'{table}' and '{ref_table}'"
            )

    fk_sql = (
        f"CONSTRAINT {quote_ident(name)} FOREIGN KEY ("
        + ", ".join(quote_ident(c) for c in columns)
        + f") REFERENCES {quote_ident(ref_table)} ("
        + ", ".join(quote_ident(c) for c in ref_columns)
        + ")"
    )
    if op.get("on_delete") is not None:
        fk_sql += f" ON DELETE {_normalize_action(op['on_delete'])}"
    if op.get("on_update") is not None:
        fk_sql += f" ON UPDATE {_normalize_action(op['on_update'])}"
    tdef.items.append(_parse_item(fk_sql))
    rebuild_table(conn, table, tdef)
    # Verify existing rows of the table against its foreign keys.
    check_foreign_keys(conn, table)


def op_drop_foreign_key(conn, op):
    table, name = op["table"], op["name"]
    require_table(conn, table)
    tdef = get_table_def(conn, table)
    item = tdef.find_named("FOREIGN KEY", name)
    if item is None:
        raise op_error(f"foreign key '{name}' does not exist on table '{table}'")
    tdef.items = [it for it in tdef.items if it is not item]
    rebuild_table(conn, table, tdef)


def op_create_index(conn, op):
    table, name = op["table"], op["name"]
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name=? COLLATE NOCASE", (name,)
    ).fetchone():
        raise op_error(f"index '{name}' already exists")
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name=? COLLATE NOCASE", (name,)
    ).fetchone():
        raise op_error(f"cannot create index '{name}': name is already used by another object")
    require_table(conn, table)
    for c in op["columns"]:
        require_column(conn, table, c)
    unique = "UNIQUE " if op.get("unique", False) else ""
    sql = (
        f"CREATE {unique}INDEX {quote_ident(name)} ON {quote_ident(table)} ("
        + ", ".join(quote_ident(c) for c in op["columns"])
        + ")"
    )
    try:
        conn.execute(sql)
    except sqlite3.IntegrityError as exc:
        raise MigrationError(
            f"cannot create unique index '{name}': existing rows in table '{table}' contain "
            f"duplicate values ({exc})"
        )


def op_drop_index(conn, op):
    name = op["name"]
    row = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='index' AND name=? COLLATE NOCASE",
        (name,),
    ).fetchone()
    if row is None:
        raise op_error(f"index '{name}' does not exist")
    if row[1] is None:
        raise op_error(f"cannot drop index '{name}': it is created automatically by a constraint")
    conn.execute(f"DROP INDEX {quote_ident(row[0])}")


def op_add_check_constraint(conn, op):
    table, name = op["table"], op["name"]
    require_table(conn, table)
    tdef = get_table_def(conn, table)
    if tdef.find_named("CHECK", name):
        raise op_error(f"check constraint '{name}' already exists on table '{table}'")
    expr = op["expression"]
    # Validate the expression syntax/columns before rebuilding.
    try:
        conn.execute(f"SELECT 1 FROM {quote_ident(table)} WHERE ({expr}) LIMIT 0")
    except sqlite3.Error as exc:
        raise op_error(f"invalid check constraint expression for '{name}': {exc}")
    tdef.items.append(_parse_item(f"CONSTRAINT {quote_ident(name)} CHECK ({expr})"))
    try:
        rebuild_table(conn, table, tdef)
    except MigrationError as exc:
        if str(exc).startswith("check constraint violation"):
            raise MigrationError(
                f"check constraint violation: existing rows in table '{table}' do not "
                f"satisfy '{name}' ({expr})"
            )
        raise


def op_drop_check_constraint(conn, op):
    table, name = op["table"], op["name"]
    require_table(conn, table)
    tdef = get_table_def(conn, table)
    item = tdef.find_named("CHECK", name)
    if item is None:
        raise op_error(f"check constraint '{name}' does not exist on table '{table}'")
    tdef.items = [it for it in tdef.items if it is not item]
    rebuild_table(conn, table, tdef)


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


def operation_event(op, version):
    otype = op["type"]
    event = {"event": "operation_applied", "type": otype}
    if otype in ("create_index", "drop_index"):
        event["name"] = op["name"]
        if otype == "create_index":
            event["table"] = op["table"]
    else:
        event["table"] = op["table"]
    if otype == "add_column":
        event["column"] = op["column"]["name"]
    elif otype in ("drop_column", "backfill_data"):
        event["column"] = op["column"]
    elif otype == "migrate_column_data":
        event["from_column"] = op["from_column"]
        event["to_column"] = op["to_column"]
    elif otype == "transform_data":
        event["columns"] = [t["column"] for t in op["transformations"]]
    elif otype in ("add_foreign_key", "drop_foreign_key",
                   "add_check_constraint", "drop_check_constraint"):
        event["name"] = op["name"]
    event["version"] = version
    return event


# ------------------------------------------------------------------ driver


def migrate(migration_path, db_path):
    data = load_migration(migration_path)
    version = data["version"]

    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as exc:
        raise MigrationError(f"SQL error: {exc}")

    try:
        # Foreign key enforcement is toggled per phase: table rebuilds require
        # it to be off (DROP TABLE would otherwise fire cascades), so referential
        # integrity is verified explicitly with PRAGMA foreign_key_check before
        # committing.
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute(MIGRATIONS_TABLE_SQL)

        if conn.execute("SELECT 1 FROM _migrations WHERE version=?", (version,)).fetchone():
            sys.stderr.write(f"Warning: Migration version {version} already applied, skipping\n")
            emit({"event": "migration_skipped", "version": version, "reason": "already_applied"})
            return

        events = []
        conn.execute("BEGIN")
        try:
            for op in data["operations"]:
                OPERATIONS[op["type"]](conn, op)
                if op["type"] in DATA_OPERATIONS:
                    check_foreign_keys(conn, op["table"])
                events.append(operation_event(op, version))
            conn.execute(
                "INSERT INTO _migrations (version, description) VALUES (?, ?)",
                (version, data["description"]),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        conn.execute("PRAGMA foreign_keys = ON")

        for event in events:
            emit(event)
        emit({"event": "migration_complete", "version": version, "operations_count": len(events)})
    except sqlite3.Error as exc:
        raise MigrationError(f"SQL error: {exc}")
    finally:
        conn.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Apply JSON schema migrations to SQLite.")
    sub = parser.add_subparsers(dest="command", required=True)
    p_migrate = sub.add_parser("migrate", help="apply a migration file to a database")
    p_migrate.add_argument("migration_file")
    p_migrate.add_argument("database")
    args = parser.parse_args(argv)

    try:
        if args.command == "migrate":
            migrate(args.migration_file, args.database)
    except MigrationError as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
