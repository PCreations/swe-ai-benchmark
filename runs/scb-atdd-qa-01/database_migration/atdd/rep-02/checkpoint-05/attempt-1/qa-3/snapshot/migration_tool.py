#!/usr/bin/env python3
"""Database migration tool for SQLite.

Usage:
    python migration_tool.py migrate <migration.json> <database.db>
    python migration_tool.py rollback <database.db> [--to-version N] [--count N]
    python migration_tool.py validate <migration.json> [--migrations-dir DIR]
    python migration_tool.py migrate-all --migrations-dir DIR <database.db>
"""

import argparse
import json
import os
import re
import sqlite3
import sys

IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
VALID_TYPES = ("INTEGER", "TEXT", "REAL", "BLOB", "TIMESTAMP")
OPERATION_TYPES = (
    "create_table", "add_column", "drop_column",
    "transform_data", "migrate_column_data", "backfill_data",
    "add_foreign_key", "drop_foreign_key", "create_index", "drop_index",
    "add_check_constraint", "drop_check_constraint",
)
FK_ACTIONS = ("CASCADE", "RESTRICT", "SET NULL", "NO ACTION", "SET DEFAULT")

# Default expressions that may appear unparenthesised in a column definition.
_LITERAL_DEFAULT_RE = re.compile(
    r"""^(
        [+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?   # numbers
      | [+-]?0[xX][0-9A-Fa-f]+                   # hex integers
      | '([^']|'')*'                             # string literal
      | [xX]'[0-9A-Fa-f]*'                       # blob literal
      | NULL|TRUE|FALSE
      | CURRENT_TIME|CURRENT_DATE|CURRENT_TIMESTAMP
      | \(.*\)                                   # already parenthesised
    )$""",
    re.VERBOSE | re.IGNORECASE | re.DOTALL,
)

MIGRATIONS_TABLE_SQL = (
    "CREATE TABLE IF NOT EXISTS _migrations ("
    "version INTEGER PRIMARY KEY, "
    "description TEXT NOT NULL, "
    "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
    "operations TEXT NOT NULL)"
)
# Marker entry appended to the stored operations array when a migration
# declares explicit rollback_operations.
ROLLBACK_OPS_MARKER = "rollback_operations"


class MigrationError(Exception):
    """Error reported to the user as 'Error: <message>' with exit code 1."""


class SchemaError(MigrationError):
    def __init__(self, message):
        super().__init__(f"invalid migration schema: {message}")


class OperationError(MigrationError):
    def __init__(self, message):
        super().__init__(f"invalid operation: {message}")
        self.detail = message


# --------------------------------------------------------------------------- utils


def quote_ident(name):
    return '"' + name.replace('"', '""') + '"'


def format_default(expr):
    expr = expr.strip()
    if _LITERAL_DEFAULT_RE.match(expr):
        return expr
    return f"({expr})"


def emit(event):
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------------- validation


def _require(obj, field, where):
    if field not in obj:
        suffix = f" in {where}" if where else ""
        raise SchemaError(f"missing required field '{field}'{suffix}")
    return obj[field]


def _check_identifier(value, kind, where):
    if not isinstance(value, str) or not IDENTIFIER_RE.match(value):
        raise SchemaError(f"invalid {kind} name {value!r} in {where}")


def _check_bool(col, key, where):
    if key in col and not isinstance(col[key], bool):
        raise SchemaError(f"field '{key}' must be a boolean in {where}")


def _check_expression(value, key, where):
    if not isinstance(value, str) or not value.strip():
        raise SchemaError(f"field '{key}' must be a non-empty string in {where}")


def _check_value(value, key, where):
    if value is not None and not isinstance(value, (str, int, float)):
        raise SchemaError(f"field '{key}' must be a string, number, boolean or null in {where}")


def _check_column_list(value, key, where):
    if not isinstance(value, list) or not value:
        raise SchemaError(f"'{key}' must be a non-empty list in {where}")
    for name in value:
        _check_identifier(name, "column", where)
    if len(set(value)) != len(value):
        raise SchemaError(f"duplicate column in '{key}' in {where}")
    return value


def validate_column(col, where):
    if not isinstance(col, dict):
        raise SchemaError(f"column definition must be an object in {where}")
    _check_identifier(_require(col, "name", where), "column", where)
    col_type = _require(col, "type", where)
    if not isinstance(col_type, str) or col_type.upper() not in VALID_TYPES:
        raise SchemaError(
            f"invalid column type {col_type!r} in {where} "
            f"(expected one of {', '.join(VALID_TYPES)})"
        )
    for key in ("primary_key", "auto_increment", "not_null", "unique"):
        _check_bool(col, key, where)
    default = col.get("default")
    if default is not None and not isinstance(default, str):
        raise SchemaError(f"field 'default' must be a string or null in {where}")
    if col.get("auto_increment"):
        if col_type.upper() != "INTEGER" or not col.get("primary_key"):
            raise SchemaError(
                f"auto_increment is only allowed on INTEGER PRIMARY KEY columns "
                f"(column '{col['name']}' in {where})"
            )


def validate_operation(op, index):
    where = f"operation {index}"
    if not isinstance(op, dict):
        raise SchemaError(f"{where} must be an object")
    op_type = _require(op, "type", where)
    if op_type not in OPERATION_TYPES:
        raise SchemaError(f"unknown operation type {op_type!r} in {where}")
    where = f"operation {index} ({op_type})"
    if op_type != "drop_index":
        _check_identifier(_require(op, "table", where), "table", where)
    if op_type in ("add_foreign_key", "drop_foreign_key", "create_index", "drop_index",
                   "add_check_constraint", "drop_check_constraint"):
        _check_identifier(_require(op, "name", where), "constraint/index", where)

    if op_type == "create_table":
        columns = _require(op, "columns", where)
        if not isinstance(columns, list):
            raise SchemaError(f"'columns' must be a list in {where}")
        names = set()
        for col in columns:
            validate_column(col, where)
            if col["name"] in names:
                raise SchemaError(f"duplicate column '{col['name']}' in {where}")
            names.add(col["name"])
        if sum(1 for c in columns if c.get("primary_key")) > 1:
            raise SchemaError(f"at most one column can be a primary key in {where}")
    elif op_type == "add_column":
        validate_column(_require(op, "column", where), where)
    elif op_type == "drop_column":
        _check_identifier(_require(op, "column", where), "column", where)
    elif op_type == "transform_data":
        transformations = _require(op, "transformations", where)
        if not isinstance(transformations, list) or not transformations:
            raise SchemaError(f"'transformations' must be a non-empty list in {where}")
        for t in transformations:
            if not isinstance(t, dict):
                raise SchemaError(f"each transformation must be an object in {where}")
            _check_identifier(_require(t, "column", where), "column", where)
            _check_expression(_require(t, "expression", where), "expression", where)
    elif op_type == "migrate_column_data":
        _check_identifier(_require(op, "from_column", where), "column", where)
        _check_identifier(_require(op, "to_column", where), "column", where)
        _check_value(op.get("default_value"), "default_value", where)
    elif op_type == "backfill_data":
        _check_identifier(_require(op, "column", where), "column", where)
        _check_value(_require(op, "value", where), "value", where)
        if op.get("where") is not None:
            _check_expression(op["where"], "where", where)
    elif op_type == "add_foreign_key":
        columns = _check_column_list(_require(op, "columns", where), "columns", where)
        refs = _require(op, "references", where)
        if not isinstance(refs, dict):
            raise SchemaError(f"'references' must be an object in {where}")
        _check_identifier(_require(refs, "table", where), "table", where)
        ref_cols = _check_column_list(_require(refs, "columns", where),
                                      "references.columns", where)
        if len(columns) != len(ref_cols):
            raise SchemaError(
                f"number of columns ({len(columns)}) does not match number of "
                f"referenced columns ({len(ref_cols)}) in {where}"
            )
        for key in ("on_delete", "on_update"):
            value = op.get(key)
            if value is None:
                continue
            if not isinstance(value, str) or " ".join(value.upper().split()) not in FK_ACTIONS:
                raise SchemaError(
                    f"invalid {key} action {value!r} in {where} "
                    f"(expected one of {', '.join(FK_ACTIONS)})"
                )
    elif op_type == "create_index":
        _check_column_list(_require(op, "columns", where), "columns", where)
        _check_bool(op, "unique", where)
    elif op_type == "add_check_constraint":
        _check_expression(_require(op, "expression", where), "expression", where)


def validate_migration(data):
    if not isinstance(data, dict):
        raise SchemaError("migration must be a JSON object")
    version = _require(data, "version", "")
    description = _require(data, "description", "")
    operations = _require(data, "operations", "")
    if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
        raise SchemaError("'version' must be a positive integer")
    if not isinstance(description, str):
        raise SchemaError("'description' must be a string")
    if not isinstance(operations, list):
        raise SchemaError("'operations' must be a list")
    for i, op in enumerate(operations):
        validate_operation(op, i)
    depends_on = data.get("depends_on", [])
    if depends_on is None:
        depends_on = []
    if not isinstance(depends_on, list) or not all(
            isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in depends_on):
        raise SchemaError("'depends_on' must be a list of positive integer versions")
    if "rollback_operations" in data:
        rollback_ops = data["rollback_operations"]
        if not isinstance(rollback_ops, list):
            raise SchemaError("'rollback_operations' must be a list")
        for i, op in enumerate(rollback_ops):
            try:
                validate_operation(op, i)
            except SchemaError as exc:
                raise SchemaError(f"in rollback_operations: {str(exc).split(': ', 1)[1]}")


def load_migration(path):
    if not os.path.isfile(path):
        raise MigrationError(f"migration file not found: {path}")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (ValueError, UnicodeDecodeError) as exc:
        raise MigrationError(f"invalid JSON in migration file {path}: {exc}")
    except OSError as exc:
        raise MigrationError(f"cannot read migration file {path}: {exc}")
    validate_migration(data)
    return data


# ------------------------------------------------------------------- SQL building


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


# -------------------------------------------------------------- schema inspection


def table_exists(conn, table):
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return row is not None


def table_columns(conn, table):
    """Return list of dicts describing the table columns, in order."""
    rows = conn.execute(f"PRAGMA table_info({quote_ident(table)})").fetchall()
    return [
        {"cid": r[0], "name": r[1], "type": r[2], "notnull": bool(r[3]),
         "default": r[4], "pk": r[5]}
        for r in rows
    ]


def single_column_unique(conn, table):
    """Names of columns carrying a single-column UNIQUE constraint."""
    result = set()
    for idx in conn.execute(f"PRAGMA index_list({quote_ident(table)})").fetchall():
        # (seq, name, unique, origin, partial)
        if idx[2] and idx[3] == "u":
            cols = conn.execute(f"PRAGMA index_info({quote_ident(idx[1])})").fetchall()
            if len(cols) == 1:
                result.add(cols[0][2])
    return result


def table_has_autoincrement(conn, table):
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return bool(row and row[0] and re.search(r"\bAUTOINCREMENT\b", row[0], re.IGNORECASE))


# --------------------------------------------------------------------- operations


def op_create_table(conn, op):
    table = op["table"]
    if table_exists(conn, table):
        raise OperationError(f"table '{table}' already exists")
    if not op["columns"]:
        raise OperationError(f"table '{table}' must have at least one column")
    cols = ", ".join(column_sql(c) for c in op["columns"])
    conn.execute(f"CREATE TABLE {quote_ident(table)} ({cols})")
    return {"type": "create_table", "table": table}


def op_add_column(conn, op):
    table = op["table"]
    col = op["column"]
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    existing = {c["name"] for c in table_columns(conn, table)}
    if col["name"] in existing:
        raise OperationError(f"column '{col['name']}' already exists in table '{table}'")
    conn.execute(f"ALTER TABLE {quote_ident(table)} ADD COLUMN {column_sql(col)}")
    return {"type": "add_column", "table": table, "column": col["name"]}


def op_drop_column(conn, op):
    table = op["table"]
    column = op["column"]
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    columns = table_columns(conn, table)
    target = next((c for c in columns if c["name"] == column), None)
    if target is None:
        raise OperationError(f"column '{column}' does not exist in table '{table}'")
    if len(columns) == 1:
        raise OperationError(f"cannot drop the only column '{column}' of table '{table}'")
    if target["pk"]:
        raise OperationError(f"cannot drop PRIMARY KEY column '{column}' of table '{table}'")

    keep = [c for c in columns if c["name"] != column]
    uniques = single_column_unique(conn, table)
    autoinc = table_has_autoincrement(conn, table)
    pk_cols = sorted((c for c in keep if c["pk"]), key=lambda c: c["pk"])

    # Original text of each column definition (collations, generated
    # columns) keyed by lower-cased column name.
    original_defs = {}
    for d in table_definitions(conn, table):
        if _TABLE_CONSTRAINT_RE.match(d):
            continue
        name = _leading_identifier(d)
        if name is not None:
            original_defs[name.lower()] = d
    generated = {
        r[1]: r[6] for r in conn.execute(
            f"PRAGMA table_xinfo({quote_ident(table)})").fetchall()
        if r[6] in (2, 3)
    }
    order = [r[1] for r in conn.execute(
        f"PRAGMA table_xinfo({quote_ident(table)})").fetchall()]
    by_name = {c["name"]: c for c in keep}

    defs = []
    for name in order:
        if name == column:
            continue
        if name in generated:
            text = original_defs.get(name.lower())
            if text is not None and not _references_column(
                    _mask_literals(text[len(_leading_ident_text(text)):]), column):
                defs.append(text)
            continue
        c = by_name[name]
        parts = [quote_ident(c["name"])]
        if c["type"]:
            parts.append(c["type"])
        collation = _column_collation(original_defs.get(c["name"].lower(), ""))
        if collation:
            parts.append("COLLATE " + collation)
        if len(pk_cols) == 1 and c["pk"]:
            parts.append("PRIMARY KEY")
            if autoinc:
                parts.append("AUTOINCREMENT")
        if c["notnull"]:
            parts.append("NOT NULL")
        if c["name"] in uniques:
            parts.append("UNIQUE")
        if c["default"] is not None:
            parts.append("DEFAULT " + format_default(c["default"]))
        defs.append(" ".join(parts))
    if len(pk_cols) > 1:
        defs.append("PRIMARY KEY (" + ", ".join(quote_ident(c["name"]) for c in pk_cols) + ")")

    # Preserve table-level foreign keys and checks (named or not) that don't
    # reference the dropped column, plus column-level REFERENCES / CHECK
    # clauses of the kept columns (rewritten as table-level constraints).
    keep_names = {c["name"] for c in keep}
    for d in table_definitions(conn, table):
        if _TABLE_CONSTRAINT_RE.match(d):
            if (named_constraints([d]) or _FK_OR_CHECK_RE.match(d)) \
                    and not _constraint_uses_column(d, column):
                defs.append(d)
            elif _is_multi_column_unique(d) and not _references_column(d, column):
                # Single-column UNIQUE is re-emitted at column level above;
                # composite ones must survive the rebuild (child foreign keys
                # may reference them).
                defs.append(d)
            continue
        col_name = _leading_identifier(d)
        if col_name is None or col_name not in keep_names:
            continue
        for extra in _column_level_constraints(d, col_name):
            if not _constraint_uses_column(extra, column):
                defs.append(extra)

    def references_dropped(index_name):
        idx_cols = {r[2] for r in conn.execute(f"PRAGMA index_info({quote_ident(index_name)})")}
        if column in idx_cols:
            return True
        # Expression indexes and partial-index WHERE clauses.
        row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = ?",
                           (index_name,)).fetchone()
        if not row or not row[0]:
            return False
        sql = _mask_literals(row[0])
        return _references_column(sql[sql.index("("):], column)

    def trigger_uses_dropped(trigger_sql):
        # Triggers whose WHEN clause, UPDATE OF list or body use the dropped
        # column would break every later write on the table: drop them with
        # the column, like dependent indexes.
        sql = _mask_literals(_strip_sql_comments(trigger_sql))
        m = re.search(r"\bON\b", sql, re.IGNORECASE)
        return _references_column(sql[m.end():] if m else sql, column)

    rebuild_table(conn, table, defs, keep_columns=[c["name"] for c in keep],
                  skip_index=references_dropped, skip_trigger=trigger_uses_dropped)
    return {"type": "drop_column", "table": table, "column": column}


_UNIQUE_CONSTRAINT_RE = re.compile(
    r'^\s*(?:CONSTRAINT\s+(?:"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]|[A-Za-z_][A-Za-z0-9_$]*)\s+)?'
    r'UNIQUE\s*\((.*)\)', re.IGNORECASE | re.DOTALL)


def _is_multi_column_unique(definition):
    m = _UNIQUE_CONSTRAINT_RE.match(definition)
    if not m:
        return False
    return len(_split_definitions(m.group(1))) > 1


def _require_table(conn, table):
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    return {c["name"] for c in table_columns(conn, table)}


def _require_column(columns, table, column):
    if column not in columns:
        raise OperationError(f"column '{column}' does not exist in table '{table}'")


def _value_sql(value):
    """A string value is a SQL expression; other JSON scalars are bound literals."""
    if isinstance(value, str):
        return f"({value})", []
    return "?", [value]


def _run_update(conn, sql, params, what):
    try:
        conn.execute(sql, params)
    except sqlite3.IntegrityError as exc:
        raise MigrationError(f"data migration failed ({what}): {exc}")
    except sqlite3.Error as exc:
        raise MigrationError(f"invalid SQL expression in {what}: {exc}")


def op_transform_data(conn, op):
    table = op["table"]
    columns = _require_table(conn, table)
    for t in op["transformations"]:
        column = t["column"]
        _require_column(columns, table, column)
        _run_update(
            conn,
            f"UPDATE {quote_ident(table)} SET {quote_ident(column)} = ({t['expression']})",
            [],
            f"transformation of column '{column}'",
        )
    return {"type": "transform_data", "table": table}


def op_migrate_column_data(conn, op):
    table = op["table"]
    src, dst = op["from_column"], op["to_column"]
    columns = _require_table(conn, table)
    _require_column(columns, table, src)
    _require_column(columns, table, dst)
    default = op.get("default_value")
    if default is None:
        expr, params = quote_ident(src), []
    else:
        # Same convention as backfill_data's value: a string is a SQL
        # expression, other JSON scalars are bound literals.
        default_sql, params = _value_sql(default)
        expr = f"COALESCE({quote_ident(src)}, {default_sql})"
    _run_update(
        conn,
        f"UPDATE {quote_ident(table)} SET {quote_ident(dst)} = {expr}",
        params,
        f"migration from '{src}' to '{dst}'",
    )
    return {"type": "migrate_column_data", "table": table,
            "from_column": src, "to_column": dst}


def op_backfill_data(conn, op):
    table = op["table"]
    column = op["column"]
    columns = _require_table(conn, table)
    _require_column(columns, table, column)
    expr, params = _value_sql(op["value"])
    sql = f"UPDATE {quote_ident(table)} SET {quote_ident(column)} = {expr}"
    if op.get("where") is not None:
        sql += f" WHERE ({op['where']})"
    _run_update(conn, sql, params, f"backfill of column '{column}'")
    return {"type": "backfill_data", "table": table, "column": column}


# ------------------------------------------------- table definitions & rebuilds

_NAMED_CONSTRAINT_RE = re.compile(
    r'^\s*CONSTRAINT\s+("(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]|[A-Za-z_][A-Za-z0-9_$]*)\s+'
    r'(FOREIGN\s+KEY|CHECK)\b',
    re.IGNORECASE,
)
_TABLE_CONSTRAINT_RE = re.compile(
    r"^\s*(CONSTRAINT|PRIMARY\s+KEY|UNIQUE|CHECK|FOREIGN\s+KEY)\b", re.IGNORECASE
)


_FK_OR_CHECK_RE = re.compile(r"^\s*(CHECK|FOREIGN\s+KEY)\b", re.IGNORECASE)
_IDENT = r'(?:"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]|[A-Za-z_][A-Za-z0-9_$]*)'
_COLUMN_FK_RE = re.compile(
    r'(?<![A-Za-z0-9_$])(?:CONSTRAINT\s+(' + _IDENT + r')\s+)?REFERENCES\s+(' + _IDENT +
    r'\s*(?:\([^)]*\))?'
    r'(?:\s+(?:ON\s+(?:DELETE|UPDATE)\s+(?:SET\s+NULL|SET\s+DEFAULT|CASCADE|RESTRICT|'
    r'NO\s+ACTION)|MATCH\s+[A-Za-z_]+))*'
    r'(?:\s+(?:NOT\s+)?DEFERRABLE(?:\s+INITIALLY\s+(?:DEFERRED|IMMEDIATE))?)?)',
    re.IGNORECASE,
)
_COLUMN_CHECK_RE = re.compile(
    r'(?<![A-Za-z0-9_$])(?:CONSTRAINT\s+(' + _IDENT + r')\s+)?CHECK\s*\(', re.IGNORECASE)


def _leading_identifier(definition):
    m = re.match(r"\s*(" + _IDENT + r")", definition)
    return _unquote(m.group(1)) if m else None


_COLLATE_RE = re.compile(r'(?<![A-Za-z0-9_$])COLLATE\s+(' + _IDENT + r')', re.IGNORECASE)


def _leading_ident_text(definition):
    m = re.match(r"\s*(" + _IDENT + r")", definition)
    return m.group(0) if m else ""


def _column_collation(definition):
    """The COLLATE clause of a column definition, if any (raw collation name)."""
    if not definition:
        return None
    masked = _mask_literals(definition)
    m = _COLLATE_RE.search(masked)
    return definition[m.start(1):m.end(1)] if m else None


def _table_options(sql):
    """Trailing table options of a CREATE TABLE statement (WITHOUT ROWID, STRICT)."""
    tail = sql[sql.rindex(")") + 1:].strip().rstrip(";").strip()
    return tail


def _mask_literals(text):
    """Replace quoted string literals with spaces (same length) for scanning."""
    return re.sub(r"'(?:[^']|'')*'", lambda m: " " * len(m.group(0)), text)


def _column_level_constraints(definition, col_name):
    """Extract column-level REFERENCES and CHECK clauses as table constraints."""
    out = []
    masked = _mask_literals(definition)
    for m in _COLUMN_FK_RE.finditer(masked):
        name = definition[m.start(1):m.end(1)] if m.group(1) else None
        target = definition[m.start(2):m.end(2)]
        prefix = f"CONSTRAINT {name} " if name else ""
        out.append(f"{prefix}FOREIGN KEY ({quote_ident(col_name)}) REFERENCES {target}")
    for m in _COLUMN_CHECK_RE.finditer(masked):
        depth, j = 1, m.end()
        while j < len(masked) and depth:
            if masked[j] == "(":
                depth += 1
            elif masked[j] == ")":
                depth -= 1
            j += 1
        if depth:
            continue
        name = definition[m.start(1):m.end(1)] if m.group(1) else None
        prefix = f"CONSTRAINT {name} " if name else ""
        out.append(prefix + "CHECK (" + definition[m.end():j - 1] + ")")
    return out


def _unquote(name):
    if len(name) >= 2 and name[0] == name[-1] and name[0] in "\"`'":
        return name[1:-1].replace(name[0] * 2, name[0])
    if len(name) >= 2 and name[0] == "[" and name[-1] == "]":
        return name[1:-1]
    return name


def _strip_sql_comments(sql):
    """Replace SQL comments (-- ... and /* ... */) outside quotes with a space."""
    out, i, n = [], 0, len(sql)
    closers = {"'": "'", '"': '"', "`": "`", "[": "]"}
    while i < n:
        ch = sql[i]
        if ch in closers:
            end = closers[ch]
            j = i + 1
            while j < n:
                if sql[j] == end:
                    if end != "]" and j + 1 < n and sql[j + 1] == end:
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


def _split_definitions(body):
    """Split the body of a CREATE TABLE statement on top-level commas."""
    parts, buf, depth, i = [], [], 0, 0
    closers = {"'": "'", '"': '"', "`": "`", "[": "]"}
    while i < len(body):
        ch = body[i]
        if ch in closers:
            end = closers[ch]
            j = i + 1
            while j < len(body):
                if body[j] == end:
                    if end != "]" and j + 1 < len(body) and body[j + 1] == end:
                        j += 2
                        continue
                    break
                j += 1
            buf.append(body[i:j + 1])
            i = j + 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    if "".join(buf).strip():
        parts.append("".join(buf).strip())
    return parts


def table_definitions(conn, table):
    """Return the list of column/constraint definitions of a table."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    if not row or not row[0]:
        raise OperationError(f"cannot read definition of table '{table}'")
    sql = _strip_sql_comments(row[0])
    start = sql.index("(")
    end = sql.rindex(")")
    return _split_definitions(sql[start + 1:end])


def named_constraints(defs, kind=None):
    """Map constraint name -> (index in defs, kind) for named FK/CHECK constraints."""
    result = {}
    for i, d in enumerate(defs):
        m = _NAMED_CONSTRAINT_RE.match(d)
        if not m:
            continue
        k = "check" if m.group(2).upper() == "CHECK" else "foreign_key"
        if kind is None or k == kind:
            result[_unquote(m.group(1))] = (i, k)
    return result


def _unique_tmp_name(conn, table):
    tmp = f"_migration_tmp_{table}"
    n = 0
    while table_exists(conn, tmp):
        n += 1
        tmp = f"_migration_tmp_{table}_{n}"
    return tmp


def rebuild_table(conn, table, defs, keep_columns=None, skip_index=None, skip_trigger=None):
    """Recreate `table` with the given definitions, copying data and indexes.

    Must run with foreign key enforcement off (see migrate()); integrity is
    verified explicitly afterwards.
    """
    if keep_columns is None:
        keep_columns = [c["name"] for c in table_columns(conn, table)]
    indexes = [
        sql for name, sql in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = ? "
            "AND sql IS NOT NULL", (table,)
        ).fetchall()
        if not (skip_index and skip_index(name))
    ]
    triggers = [
        r[0] for r in conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = ? "
            "AND sql IS NOT NULL", (table,)
        ).fetchall()
        if not (skip_trigger and skip_trigger(r[0]))
    ]
    seq = None
    if table_exists(conn, "sqlite_sequence"):
        row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()
        seq = row[0] if row else None

    tmp = _unique_tmp_name(conn, table)
    col_list = ", ".join(quote_ident(c) for c in keep_columns)
    table_sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()[0]
    options = _table_options(_strip_sql_comments(table_sql))
    conn.execute(f"CREATE TABLE {quote_ident(tmp)} ({', '.join(defs)})"
                 + (f" {options}" if options else ""))
    conn.execute(
        f"INSERT INTO {quote_ident(tmp)} ({col_list}) "
        f"SELECT {col_list} FROM {quote_ident(table)}"
    )
    # Legacy rename semantics: views/triggers elsewhere that mention `table`
    # must neither be re-parsed (the table is momentarily missing) nor
    # rewritten; they refer to the same name again once the rename is done.
    legacy = conn.execute("PRAGMA legacy_alter_table").fetchone()[0]
    conn.execute("PRAGMA legacy_alter_table = ON")
    try:
        conn.execute(f"DROP TABLE {quote_ident(table)}")
        conn.execute(f"ALTER TABLE {quote_ident(tmp)} RENAME TO {quote_ident(table)}")
    finally:
        conn.execute(f"PRAGMA legacy_alter_table = {'ON' if legacy else 'OFF'}")
    for sql in indexes:
        conn.execute(sql)
    for sql in triggers:
        conn.execute(sql)
    if seq is not None and table_exists(conn, "sqlite_sequence"):
        conn.execute("UPDATE sqlite_sequence SET seq = max(seq, ?) WHERE name = ?", (seq, table))


_FK_LOCAL_COLUMNS_RE = re.compile(r"\bFOREIGN\s+KEY\s*\(([^)]*)\)", re.IGNORECASE)


def _constraint_uses_column(definition, column):
    """Whether a table-level constraint depends on `column` of its own table.

    For a foreign key only the local (child) columns matter: the referenced
    table and columns belong to the parent table.
    """
    m = _FK_LOCAL_COLUMNS_RE.search(_mask_literals(definition))
    if m:
        local = {_unquote(c.strip()) for c in _split_definitions(m.group(1))}
        return column.lower() in {c.lower() for c in local}
    return _references_column(definition, column)


def _references_column(definition, column):
    pattern = r'(?<![A-Za-z0-9_$])("' + re.escape(column) + r'"|`' + re.escape(column) + \
        r'`|\[' + re.escape(column) + r'\]|' + re.escape(column) + r')(?![A-Za-z0-9_$])'
    return re.search(pattern, definition, re.IGNORECASE) is not None


def foreign_key_violations(conn, table=None):
    sql = "PRAGMA foreign_key_check" + (f"({quote_ident(table)})" if table else "")
    return conn.execute(sql).fetchall()


def all_foreign_key_violations(conn):
    """Violations across the database, checked table by table.

    Tables whose foreign keys cannot be resolved by SQLite ("foreign key
    mismatch", e.g. the referenced parent column was dropped while foreign
    key enforcement was off) are skipped instead of aborting the check.
    """
    try:
        return foreign_key_violations(conn)
    except sqlite3.Error:
        pass
    rows = []
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall()]
    for t in tables:
        try:
            rows.extend(foreign_key_violations(conn, t))
        except sqlite3.Error:
            continue
    return rows


def _violation_counts(rows):
    counts = {}
    for r in rows:
        key = (r[0], r[2])
        counts[key] = counts.get(key, 0) + 1
    return counts


def fk_violation_error(rows):
    child, _, parent, _ = rows[0]
    return MigrationError(
        f"foreign key violation: referenced row in '{parent}' table does not exist "
        f"({len(rows)} row(s) in '{child}' affected)"
    )


# ------------------------------------------------------- foreign key operations

_TYPE_FAMILIES = {
    "INTEGER": {"INTEGER", "REAL", "TIMESTAMP"},
    "REAL": {"INTEGER", "REAL", "TIMESTAMP"},
    "TEXT": {"TEXT", "TIMESTAMP"},
    "TIMESTAMP": {"INTEGER", "REAL", "TEXT", "TIMESTAMP"},
    "BLOB": {"BLOB"},
}


def _types_compatible(a, b):
    a, b = (a or "").upper(), (b or "").upper()
    if not a or not b or a == b:
        return True
    if a not in _TYPE_FAMILIES or b not in _TYPE_FAMILIES:
        return True
    return b in _TYPE_FAMILIES[a]


def _fk_graph(conn):
    graph = {}
    for (name,) in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall():
        graph[name] = {r[2] for r in conn.execute(
            f"PRAGMA foreign_key_list({quote_ident(name)})").fetchall()}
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


def op_add_foreign_key(conn, op):
    table, name = op["table"], op["name"]
    columns = op["columns"]
    ref_table = op["references"]["table"]
    ref_columns = op["references"]["columns"]
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    if not table_exists(conn, ref_table):
        raise MigrationError(
            f"cannot add foreign key: referenced table '{ref_table}' does not exist")
    local = {c["name"]: c for c in table_columns(conn, table)}
    remote = {c["name"]: c for c in table_columns(conn, ref_table)}
    for c in columns:
        if c not in local:
            raise MigrationError(
                f"cannot add foreign key: column '{table}.{c}' does not exist")
    for c in ref_columns:
        if c not in remote:
            raise MigrationError(
                f"cannot add foreign key: referenced column '{ref_table}.{c}' does not exist")
    for c, rc in zip(columns, ref_columns):
        if not _types_compatible(local[c]["type"], remote[rc]["type"]):
            raise MigrationError(
                f"cannot add foreign key: column '{table}.{c}' ({local[c]['type']}) is not "
                f"compatible with referenced column '{ref_table}.{rc}' ({remote[rc]['type']})"
            )
    defs = table_definitions(conn, table)
    if name in named_constraints(defs):
        raise OperationError(f"constraint '{name}' already exists on table '{table}'")
    if ref_table != table and _reaches(_fk_graph(conn), ref_table, table):
        raise MigrationError(
            f"cannot add foreign key '{name}': circular foreign key dependency between "
            f"'{table}' and '{ref_table}'"
        )

    clause = (
        f"CONSTRAINT {quote_ident(name)} FOREIGN KEY "
        f"({', '.join(quote_ident(c) for c in columns)}) REFERENCES {quote_ident(ref_table)} "
        f"({', '.join(quote_ident(c) for c in ref_columns)})"
    )
    for key, word in (("on_delete", "ON DELETE"), ("on_update", "ON UPDATE")):
        if op.get(key):
            clause += f" {word} {' '.join(op[key].upper().split())}"
    rebuild_table(conn, table, defs + [clause])
    try:
        violations = foreign_key_violations(conn, table)
    except sqlite3.Error as exc:
        raise MigrationError(f"cannot add foreign key '{name}': {exc}")
    if violations:
        raise fk_violation_error(violations)
    return {"type": "add_foreign_key", "table": table, "name": name}


def _drop_named_constraint(conn, op, kind, label):
    table, name = op["table"], op["name"]
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    defs = table_definitions(conn, table)
    found = named_constraints(defs, kind)
    if name not in found:
        raise OperationError(f"{label} '{name}' does not exist on table '{table}'")
    idx = found[name][0]
    rebuild_table(conn, table, defs[:idx] + defs[idx + 1:])
    return {"type": op["type"], "table": table, "name": name}


def op_drop_foreign_key(conn, op):
    return _drop_named_constraint(conn, op, "foreign_key", "foreign key")


# ------------------------------------------------------------ check constraints


def op_add_check_constraint(conn, op):
    table, name, expression = op["table"], op["name"], op["expression"]
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    defs = table_definitions(conn, table)
    if name in named_constraints(defs):
        raise OperationError(f"constraint '{name}' already exists on table '{table}'")
    clause = f"CONSTRAINT {quote_ident(name)} CHECK ({expression})"
    try:
        rebuild_table(conn, table, defs + [clause])
    except sqlite3.IntegrityError as exc:
        if "CHECK" in str(exc).upper():
            raise MigrationError(
                f"check constraint violation: existing rows in '{table}' do not satisfy "
                f"constraint '{name}' ({expression})"
            )
        raise MigrationError(f"cannot add check constraint '{name}': {exc}")
    except sqlite3.Error as exc:
        raise MigrationError(f"invalid check constraint expression for '{name}': {exc}")
    return {"type": "add_check_constraint", "table": table, "name": name}


def op_drop_check_constraint(conn, op):
    return _drop_named_constraint(conn, op, "check", "check constraint")


# ----------------------------------------------------------------------- indexes


def op_create_index(conn, op):
    name, table, columns = op["name"], op["table"], op["columns"]
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (name,)
    ).fetchone():
        raise MigrationError(f"index '{name}' already exists")
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = ?", (name,)
    ).fetchone():
        raise MigrationError(f"cannot create index '{name}': name already used by another object")
    existing = _require_table(conn, table)
    for c in columns:
        _require_column(existing, table, c)
    unique = "UNIQUE " if op.get("unique") else ""
    try:
        conn.execute(
            f"CREATE {unique}INDEX {quote_ident(name)} ON {quote_ident(table)} "
            f"({', '.join(quote_ident(c) for c in columns)})"
        )
    except sqlite3.IntegrityError as exc:
        raise MigrationError(
            f"cannot create unique index '{name}': existing rows in '{table}' contain "
            f"duplicate values ({exc})"
        )
    return {"type": "create_index", "name": name, "table": table}


def op_drop_index(conn, op):
    name = op["name"]
    row = conn.execute(
        "SELECT tbl_name, sql FROM sqlite_master WHERE type = 'index' AND name = ?", (name,)
    ).fetchone()
    if row is None:
        raise OperationError(f"index '{name}' does not exist")
    if row[1] is None:
        raise OperationError(
            f"index '{name}' is created automatically by a table constraint and cannot be dropped")
    conn.execute(f"DROP INDEX {quote_ident(name)}")
    return {"type": "drop_index", "name": name, "table": row[0]}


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


# ---------------------------------------------------------------------- migrate


def resolve_with_directory(migration_path, migration, migrations_dir):
    """Return (found, order): the migrations needed to apply `migration`
    (its transitive dependencies first), in dependency order."""
    found = merge_target(scan_directory(migrations_dir), migration_path, migration)
    version = migration["version"]
    graph = {v: dependencies_of(m) for v, (_, _, m) in found.items()}
    needed = dependency_closure(graph, version)
    sub = {v: graph[v] for v in needed if v in graph}
    check_graph(sub, first=version)
    return found, topological_order(sub)


def migrate(migration_path, db_path, migrations_dir=None):
    migration = load_migration(migration_path)
    version = migration["version"]
    plan = None
    if migrations_dir is not None:
        plan = resolve_with_directory(migration_path, migration, migrations_dir)

    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as exc:
        raise MigrationError(f"SQL error: {exc}")

    try:
        try:
            conn.execute("PRAGMA foreign_keys = OFF")
            ensure_migrations_table(conn)
            applied = {r[0] for r in conn.execute("SELECT version FROM _migrations")}
        except sqlite3.Error as exc:
            raise MigrationError(f"SQL error: {exc}")

        if version in applied:
            print(f"Warning: Migration version {version} already applied, skipping",
                  file=sys.stderr)
            emit({"event": "migration_skipped", "version": version,
                  "reason": "already_applied"})
            return

        deps = dependencies_of(migration)
        if plan is None:
            check_dependencies_applied(conn, migration)
            if deps:
                emit({"event": "dependency_check", "version": version,
                      "depends_on": deps, "status": "ok"})
            events = apply_migration(conn, migration)
            for event in events:
                emit(event)
            emit({"event": "migration_complete", "version": version,
                  "operations_count": len(events)})
            return

        found, order = plan
        if deps:
            emit({"event": "dependency_check", "version": version,
                  "depends_on": deps, "status": "ok"})
        for v in order:
            if v in applied:
                continue
            m = found[v][2]
            check_dependencies_applied(conn, m)
            emit({"event": "migration_started", "version": v,
                  "description": m["description"]})
            events = apply_migration(conn, m)
            for event in events:
                emit(event)
            emit({"event": "migration_complete", "version": v,
                  "operations_count": len(events)})
            applied.add(v)
    finally:
        conn.close()


def dependencies_of(migration):
    return list(migration.get("depends_on") or [])


def check_dependencies_applied(conn, migration):
    version = migration["version"]
    deps = dependencies_of(migration)
    if version in deps:
        raise MigrationError(f"circular dependency detected: cycle [{version}, {version}]")
    for dep in deps:
        if dep > version:
            raise MigrationError(
                f"migration version {version} cannot depend on future version {dep}")
    try:
        applied = {r[0] for r in conn.execute("SELECT version FROM _migrations")}
    except sqlite3.Error as exc:
        raise MigrationError(f"SQL error: {exc}")
    missing = [d for d in deps if d not in applied]
    if missing:
        raise MigrationError(
            f"dependency version {missing[0]} not applied (required by version {version})")


def apply_migration(conn, migration):
    """Apply a migration inside its own transaction; return the operation events."""
    version = migration["version"]
    # Foreign key enforcement is switched off while operations run so that
    # table recreation (drop, copy, rename) cannot trigger cascading actions
    # on dependent tables; referential integrity is instead verified with
    # PRAGMA foreign_key_check: any violation introduced by the migration
    # aborts it and rolls everything back.
    try:
        baseline = _violation_counts(all_foreign_key_violations(conn))
    except sqlite3.Error:
        baseline = None
    events = []
    stored_ops = []
    try:
        conn.execute("BEGIN")
        for op in migration["operations"]:
            stored_ops.append(capture_metadata(conn, op))
            result = OPERATIONS[op["type"]](conn, op)
            event = {"event": "operation_applied"}
            event.update(result)
            event["version"] = version
            events.append(event)
        if baseline is not None:
            # Compare per (child, parent) counts rather than rowids: table
            # recreation may renumber rowids of pre-existing orphan rows.
            after_rows = all_foreign_key_violations(conn)
            after = _violation_counts(after_rows)
            grown = {k for k, n in after.items() if n > baseline.get(k, 0)}
            if grown:
                new = sorted((r for r in after_rows if (r[0], r[2]) in grown), key=repr)
                raise fk_violation_error(new)
        if "rollback_operations" in migration:
            stored_ops.append({"type": ROLLBACK_OPS_MARKER,
                               "operations": migration["rollback_operations"]})
        conn.execute(
            "INSERT INTO _migrations (version, description, operations) VALUES (?, ?, ?)",
            (version, migration["description"], json.dumps(stored_ops)),
        )
        conn.execute("COMMIT")
    except sqlite3.Error as exc:
        _rollback(conn)
        raise MigrationError(f"SQL error: {exc}")
    except BaseException:
        _rollback(conn)
        raise
    return events


# ------------------------------------------------------------- rollback support


def ensure_migrations_table(conn):
    conn.execute(MIGRATIONS_TABLE_SQL)
    cols = {c["name"] for c in table_columns(conn, "_migrations")}
    if "operations" not in cols:
        # Databases created by earlier versions of the tool.
        conn.execute("ALTER TABLE _migrations ADD COLUMN operations TEXT NOT NULL DEFAULT '[]'")


def capture_metadata(conn, op):
    """Copy of `op` enriched with what is needed to roll it back later."""
    stored = json.loads(json.dumps(op))
    op_type = op["type"]
    if op_type == "drop_column" and table_exists(conn, op["table"]):
        col = next((c for c in table_columns(conn, op["table"]) if c["name"] == op["column"]),
                   None)
        if col is not None:
            stored["original_definition"] = {
                "name": col["name"],
                "type": col["type"],
                "not_null": col["notnull"],
                "default": col["default"],
                "unique": col["name"] in single_column_unique(conn, op["table"]),
            }
    elif op_type in ("drop_foreign_key", "drop_check_constraint") \
            and table_exists(conn, op["table"]):
        kind = "foreign_key" if op_type == "drop_foreign_key" else "check"
        defs = table_definitions(conn, op["table"])
        found = named_constraints(defs, kind)
        if op["name"] in found:
            stored["original_definition"] = {"sql": defs[found[op["name"]][0]]}
    elif op_type == "drop_index":
        row = conn.execute(
            "SELECT tbl_name, sql FROM sqlite_master WHERE type = 'index' AND name = ?",
            (op["name"],),
        ).fetchone()
        if row is not None and row[1] is not None:
            info = conn.execute(f"PRAGMA index_info({quote_ident(op['name'])})").fetchall()
            unique = conn.execute(
                f"SELECT \"unique\" FROM pragma_index_list(?) WHERE name = ?",
                (row[0], op["name"]),
            ).fetchone()
            stored["original_definition"] = {
                "table": row[0],
                "columns": [r[2] for r in sorted(info)],
                "unique": bool(unique and unique[0]),
                "sql": row[1],
            }
    return stored


NON_REVERSIBLE = ("transform_data", "backfill_data")
NEEDS_DEFINITION = ("drop_foreign_key", "drop_index", "drop_check_constraint")


def _fk_rollback_error(detail=None):
    msg = "cannot rollback: foreign key constraint violation"
    return MigrationError(f"{msg} ({detail})" if detail else msg)


def _undo_create_table(conn, op):
    table = op["table"]
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    for (other,) in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name != ?", (table,)
    ).fetchall():
        refs = {r[2] for r in conn.execute(
            f"PRAGMA foreign_key_list({quote_ident(other)})").fetchall()}
        if table in refs:
            raise _fk_rollback_error(f"table '{other}' references table '{table}'")
    conn.execute(f"DROP TABLE {quote_ident(table)}")
    return {"type": "create_table", "table": table}


def _undo_add_column(conn, op):
    table, column = op["table"], op["column"]["name"]
    if table_exists(conn, table):
        for name, sql in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = ? "
            "AND sql IS NOT NULL", (table,)
        ).fetchall():
            cols = {r[2] for r in conn.execute(f"PRAGMA index_info({quote_ident(name)})")}
            if column in cols:
                raise OperationError(
                    f"cannot drop column '{column}': index '{name}' depends on it")
    op_drop_column(conn, {"type": "drop_column", "table": table, "column": column})
    return {"type": "add_column", "table": table, "column": column}


def _undo_drop_column(conn, op):
    table, column = op["table"], op["column"]
    original = op.get("original_definition") or {"name": column, "type": "TEXT"}
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    columns = table_columns(conn, table)
    if any(c["name"] == column for c in columns):
        raise OperationError(f"column '{column}' already exists in table '{table}'")
    col = {"name": column, "type": original.get("type") or "TEXT",
           "not_null": bool(original.get("not_null")),
           "unique": bool(original.get("unique")),
           "default": original.get("default")}
    has_rows = conn.execute(f"SELECT 1 FROM {quote_ident(table)} LIMIT 1").fetchone()
    if col["not_null"] and col["default"] is None and has_rows:
        # Existing rows have no value for the restored column.
        col["not_null"] = False
    parts = [quote_ident(column)]
    if col["type"]:
        parts.append(col["type"])
    if col["not_null"]:
        parts.append("NOT NULL")
    if col["unique"]:
        parts.append("UNIQUE")
    if col["default"] is not None:
        parts.append("DEFAULT " + format_default(str(col["default"])))
    defs = table_definitions(conn, table)
    # Column definitions must precede table-level constraints.
    pos = next((i for i, d in enumerate(defs) if _TABLE_CONSTRAINT_RE.match(d)), len(defs))
    defs = defs[:pos] + [" ".join(parts)] + defs[pos:]
    rebuild_table(conn, table, defs,
                  keep_columns=[c["name"] for c in columns])
    if col["default"] is not None and has_rows:
        # Rows copied during the rebuild got NULL; give them the column default.
        conn.execute(
            f"UPDATE {quote_ident(table)} SET {quote_ident(column)} = "
            f"{format_default(str(col['default']))}"
        )
    return {"type": "drop_column", "table": table, "column": column}


def _original(op):
    """Stored definition of a dropped object: `original_definition` merged over
    the fields of the operation itself (either may carry the details)."""
    merged = {k: v for k, v in op.items() if k not in ("type", "original_definition")}
    original = op.get("original_definition")
    if isinstance(original, str):
        merged["sql"] = original
    elif isinstance(original, dict):
        merged.update(original)
    return merged


def _as_list(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
        return value
    return None


def _constraint_clause(op):
    """SQL clause re-creating a dropped foreign key / check constraint, or None."""
    d = _original(op)
    name = op.get("name") or d.get("name")
    if isinstance(d.get("sql"), str) and d["sql"].strip():
        return d["sql"]
    if not isinstance(name, str):
        return None
    prefix = f"CONSTRAINT {quote_ident(name)} "
    if op.get("type") == "drop_check_constraint":
        expr = next((d[k] for k in ("expression", "check", "condition")
                     if isinstance(d.get(k), str) and d[k].strip()), None)
        return prefix + f"CHECK ({expr})" if expr else None
    refs = d.get("references")
    if isinstance(refs, dict):
        ref_table, ref_cols = refs.get("table"), refs.get("columns", refs.get("column"))
    else:
        ref_table = refs if isinstance(refs, str) else next(
            (d[k] for k in ("references_table", "referenced_table", "ref_table")
             if isinstance(d.get(k), str)), None)
        ref_cols = next((d[k] for k in ("references_columns", "referenced_columns",
                                        "ref_columns") if k in d), None)
    cols = _as_list(d.get("columns", d.get("column")))
    ref_cols = _as_list(ref_cols)
    if not isinstance(ref_table, str) or not cols or not ref_cols:
        return None
    clause = (prefix + f"FOREIGN KEY ({', '.join(quote_ident(c) for c in cols)}) "
              f"REFERENCES {quote_ident(ref_table)} "
              f"({', '.join(quote_ident(c) for c in ref_cols)})")
    for key, word in (("on_delete", "ON DELETE"), ("on_update", "ON UPDATE")):
        action = d.get(key)
        if isinstance(action, str) and " ".join(action.upper().split()) in FK_ACTIONS:
            clause += f" {word} {' '.join(action.upper().split())}"
    return clause


def _index_sql(op):
    """(table, CREATE INDEX statement) re-creating a dropped index, or None."""
    d = _original(op)
    name = op.get("name") or d.get("name")
    table = d.get("table")
    if isinstance(d.get("sql"), str) and d["sql"].strip() and isinstance(table, str):
        return table, d["sql"]
    cols = _as_list(d.get("columns", d.get("column")))
    if not isinstance(name, str) or not isinstance(table, str) or not cols:
        return None
    unique = "UNIQUE " if d.get("unique") else ""
    return table, (f"CREATE {unique}INDEX {quote_ident(name)} ON {quote_ident(table)} "
                   f"({', '.join(quote_ident(c) for c in cols)})")


def _readd_constraint(conn, op, label):
    table, name = op["table"], op["name"]
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    defs = table_definitions(conn, table)
    if name in named_constraints(defs):
        raise OperationError(f"constraint '{name}' already exists on table '{table}'")
    clause = _constraint_clause(op)
    if clause is None:
        raise MigrationError(f"rollback failed: missing original definition of {label} '{name}'")
    try:
        rebuild_table(conn, table, defs + [clause])
    except sqlite3.IntegrityError as exc:
        raise MigrationError(
            f"rollback failed: existing rows in '{table}' violate {label} '{name}' ({exc})")
    return {"type": op["type"], "table": table, "name": name}


def _undo_drop_foreign_key(conn, op):
    result = _readd_constraint(conn, op, "foreign key")
    try:
        violations = foreign_key_violations(conn, op["table"])
    except sqlite3.Error as exc:
        raise MigrationError(f"rollback failed: {exc}")
    if violations:
        raise _fk_rollback_error(
            f"{len(violations)} row(s) in '{op['table']}' violate foreign key '{op['name']}'")
    return result


def _undo_create_index(conn, op):
    name = op["name"]
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (name,)
    ).fetchone():
        raise OperationError(f"index '{name}' does not exist")
    conn.execute(f"DROP INDEX {quote_ident(name)}")
    return {"type": "create_index", "name": name, "table": op["table"]}


def _undo_drop_index(conn, op):
    name = op["name"]
    spec = _index_sql(op)
    if spec is None:
        raise MigrationError(f"rollback failed: missing original definition of index '{name}'")
    table, sql = spec
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (name,)).fetchone():
        raise OperationError(f"index '{name}' already exists")
    if not table_exists(conn, table):
        raise OperationError(f"table '{table}' does not exist")
    try:
        conn.execute(sql)
    except sqlite3.IntegrityError as exc:
        raise MigrationError(f"rollback failed: cannot recreate unique index '{name}' ({exc})")
    return {"type": "drop_index", "name": name, "table": table}


def _undo_migrate_column_data(conn, op):
    result = op_migrate_column_data(conn, {
        "type": "migrate_column_data", "table": op["table"],
        "from_column": op["to_column"], "to_column": op["from_column"],
    })
    return result


UNDO = {
    "create_table": _undo_create_table,
    "add_column": _undo_add_column,
    "drop_column": _undo_drop_column,
    "add_foreign_key": lambda conn, op: _drop_named_constraint(
        conn, op, "foreign_key", "foreign key"),
    "drop_foreign_key": _undo_drop_foreign_key,
    "create_index": _undo_create_index,
    "drop_index": _undo_drop_index,
    "add_check_constraint": lambda conn, op: _drop_named_constraint(
        conn, op, "check", "check constraint"),
    "drop_check_constraint": lambda conn, op: _readd_constraint(conn, op, "check constraint"),
    "migrate_column_data": _undo_migrate_column_data,
}


def plan_rollback(version, stored):
    """Return a list of (function, op) steps undoing a stored migration."""
    invalid = MigrationError(f"cannot rollback version {version}: invalid stored operations")
    if isinstance(stored, str):
        try:
            stored = json.loads(stored)
        except ValueError:
            raise invalid
    explicit = None
    if isinstance(stored, dict):
        # A stored migration object: {"operations": [...], "rollback_operations": [...]}.
        explicit = stored.get("rollback_operations")
        stored = stored.get("operations", [])
        if isinstance(stored, str):
            try:
                stored = json.loads(stored)
            except ValueError:
                raise invalid
    if not isinstance(stored, list) or not all(isinstance(o, dict) for o in stored):
        raise invalid
    if explicit is None:
        marker = next((o for o in stored if o.get("type") == ROLLBACK_OPS_MARKER), None)
        if marker is not None:
            explicit = marker.get("operations")
    if explicit is not None:
        if not isinstance(explicit, list) or not all(
                isinstance(o, dict) and o.get("type") in OPERATIONS for o in explicit):
            raise invalid
        return [(OPERATIONS[o["type"]], o) for o in explicit]
    steps = []
    for op in reversed(stored):
        op_type = op.get("type")
        if op_type == ROLLBACK_OPS_MARKER:
            continue
        if op_type in NON_REVERSIBLE:
            raise MigrationError(
                f"cannot rollback version {version}: missing rollback_operations for {op_type}")
        if op_type in NEEDS_DEFINITION and (
                _index_sql(op) if op_type == "drop_index" else _constraint_clause(op)) is None:
            raise MigrationError(
                f"cannot rollback version {version}: missing original definition for {op_type}")
        if op_type not in UNDO:
            raise MigrationError(
                f"cannot rollback version {version}: unsupported operation {op_type!r}")
        steps.append((UNDO[op_type], op))
    return steps


def rollback(db_path, to_version=None, count=None):
    if to_version is not None and count is not None:
        raise MigrationError("--to-version and --count cannot be used together")
    if count is not None and count < 1:
        raise MigrationError("--count must be a positive integer")
    if not os.path.isfile(db_path):
        raise MigrationError("no migrations to rollback")
    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as exc:
        raise MigrationError(f"SQL error: {exc}")

    try:
        try:
            conn.execute("PRAGMA foreign_keys = OFF")
            if not table_exists(conn, "_migrations"):
                raise MigrationError("no migrations to rollback")
            ensure_migrations_table(conn)
            applied = conn.execute(
                "SELECT version, description, operations FROM _migrations "
                "ORDER BY version DESC"
            ).fetchall()
        except sqlite3.Error as exc:
            raise MigrationError(f"SQL error: {exc}")
        if not applied:
            raise MigrationError("no migrations to rollback")

        if to_version is not None:
            if to_version != 0 and to_version not in {r[0] for r in applied}:
                raise MigrationError(f"version {to_version} not found")
            targets = [r for r in applied if r[0] > to_version]
        else:
            targets = applied[:count or 1]

        plans = []
        for version, description, operations in targets:
            try:
                stored = json.loads(operations) if operations else []
            except ValueError:
                raise MigrationError(
                    f"cannot rollback version {version}: invalid stored operations")
            plans.append((version, description, plan_rollback(version, stored)))

        try:
            baseline = _violation_counts(all_foreign_key_violations(conn))
        except sqlite3.Error:
            baseline = None
        events = []
        try:
            conn.execute("BEGIN")
            for version, description, steps in plans:
                events.append({"event": "rollback_started", "version": version,
                               "description": description})
                for func, op in steps:
                    try:
                        result = func(conn, op)
                    except OperationError as exc:
                        raise MigrationError(f"rollback failed: {exc.detail}")
                    except sqlite3.Error as exc:
                        raise MigrationError(f"rollback failed: {exc}")
                    except MigrationError as exc:
                        msg = str(exc)
                        if msg.startswith(("rollback failed", "cannot rollback")):
                            raise
                        raise MigrationError(f"rollback failed: {msg}")
                    event = {"event": "operation_rolled_back"}
                    event.update(result)
                    event["version"] = version
                    events.append(event)
                conn.execute("DELETE FROM _migrations WHERE version = ?", (version,))
                events.append({"event": "rollback_complete", "version": version})
            if baseline is not None:
                after = _violation_counts(all_foreign_key_violations(conn))
                if any(n > baseline.get(k, 0) for k, n in after.items()):
                    raise _fk_rollback_error()
            row = conn.execute("SELECT MAX(version) FROM _migrations").fetchone()
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            _rollback(conn)
            raise MigrationError(f"rollback failed: {exc}")
        except BaseException:
            _rollback(conn)
            raise

        for event in events:
            emit(event)
        emit({"event": "rollback_finished",
              "versions_rolled_back": [p[0] for p in plans],
              "final_version": row[0] if row and row[0] is not None else 0})
    finally:
        conn.close()


def _rollback(conn):
    try:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
    except sqlite3.Error:
        pass


# ------------------------------------------------------------ dependency graph


class CycleError(MigrationError):
    def __init__(self, cycle):
        super().__init__(
            "circular dependency detected: cycle [" + ", ".join(map(str, cycle)) + "]")
        self.cycle = cycle


def load_migration_quiet(path):
    """Load a migration, reporting any problem as an invalid migration file."""
    try:
        return load_migration(path)
    except MigrationError:
        raise MigrationError(f"invalid migration file: {os.path.basename(str(path))}")


def scan_directory(directory, on_discovered=None):
    """Return {version: (file_name, path, migration)} for all JSON files in a directory."""
    if not os.path.isdir(directory):
        raise MigrationError(f"migrations directory not found: {directory}")
    found = {}
    for name in sorted(os.listdir(directory)):
        path = os.path.join(directory, name)
        if not name.lower().endswith(".json") or not os.path.isfile(path):
            continue
        migration = load_migration_quiet(path)
        version = migration["version"]
        if version in found:
            raise MigrationError(
                f"duplicate migration version {version} in {found[version][0]} and {name}")
        found[version] = (name, path, migration)
        if on_discovered:
            on_discovered(name, version)
    return found


def find_missing_dependency(graph, versions=None):
    for version in (versions if versions is not None else sorted(graph)):
        for dep in graph[version]:
            if dep not in graph:
                return version, dep
    return None


def find_cycle(graph, start_order):
    """DFS with white/gray/black colouring; return the first cycle found or None."""
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {v: WHITE for v in graph}
    for root in start_order:
        if color[root] != WHITE:
            continue
        path = [root]
        color[root] = GRAY
        stack = [(root, iter(graph[root]))]
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                color[node] = BLACK
                stack.pop()
                path.pop()
                continue
            if nxt not in color:
                continue
            if color[nxt] == GRAY:
                return path[path.index(nxt):] + [nxt]
            if color[nxt] == WHITE:
                color[nxt] = GRAY
                path.append(nxt)
                stack.append((nxt, iter(graph[nxt])))
    return None


def find_future_dependency(graph, versions=None):
    for version in (versions if versions is not None else sorted(graph)):
        for dep in graph[version]:
            if dep >= version:
                return version, dep
    return None


def topological_order(graph):
    """Kahn's algorithm; ties are broken by the lowest version for determinism."""
    import heapq
    indegree = {v: 0 for v in graph}
    dependents = {v: [] for v in graph}
    for v, deps in graph.items():
        for d in set(deps):
            indegree[v] += 1
            dependents[d].append(v)
    ready = [v for v, n in indegree.items() if n == 0]
    heapq.heapify(ready)
    order = []
    while ready:
        v = heapq.heappop(ready)
        order.append(v)
        for w in dependents[v]:
            indegree[w] -= 1
            if indegree[w] == 0:
                heapq.heappush(ready, w)
    if len(order) != len(graph):
        raise MigrationError("dependency resolution failed: conflicting requirements")
    return order


def check_graph(graph, first=None):
    """Raise on missing dependencies, cycles or forward dependencies."""
    order = sorted(graph)
    if first is not None:
        order = [first] + [v for v in order if v != first]
    missing = find_missing_dependency(graph, order)
    if missing:
        raise MigrationError(f"dependency version {missing[1]} not found")
    cycle = find_cycle(graph, order)
    if cycle:
        raise CycleError(cycle)
    future = find_future_dependency(graph, order)
    if future:
        raise MigrationError(
            f"migration version {future[0]} cannot depend on future version {future[1]}")


# -------------------------------------------------------------------- validate


def merge_target(found, migration_file, migration):
    """Add the migration being processed to the scanned directory map.

    The same migration may be present in the directory (it is usually the
    very same file, or a copy of it); only a *different* migration using the
    same version number is a duplicate."""
    version = migration["version"]
    name = os.path.basename(str(migration_file))
    if version in found:
        other_name, other_path, other = found[version]
        same = (os.path.realpath(other_path) == os.path.realpath(str(migration_file))
                or other_name == name or other == migration)
        if not same:
            raise MigrationError(
                f"duplicate migration version {version} in {other_name} and {name}")
    found[version] = (name, str(migration_file), migration)
    return found


def dependency_closure(graph, version):
    """All versions reachable from `version` through depends_on (incl. itself)."""
    seen = set()
    stack = [version]
    while stack:
        v = stack.pop()
        if v in seen:
            continue
        seen.add(v)
        if v not in graph:
            continue
        stack.extend(graph[v])
    return seen


def validate_command(migration_file, migrations_dir=None):
    emit({"event": "validation_started",
          "migration_file": os.path.basename(str(migration_file))})
    migration = load_migration_quiet(migration_file)
    version = migration["version"]
    deps = dependencies_of(migration)

    def invalid(exc):
        emit({"event": "validation_complete", "version": version, "status": "invalid"})
        raise exc

    if migrations_dir is None:
        if deps:
            emit({"event": "dependency_check", "version": version, "depends_on": deps,
                  "status": "warning",
                  "message": "cannot verify dependencies without --migrations-dir"})
        emit({"event": "validation_complete", "version": version, "status": "valid"})
        return

    try:
        found = scan_directory(migrations_dir)
        merge_target(found, migration_file, migration)
    except MigrationError as exc:
        invalid(exc)
    graph = {v: dependencies_of(m) for v, (_, _, m) in found.items()}

    if deps:
        missing = [d for d in deps if d not in graph]
        emit({"event": "dependency_check", "version": version, "depends_on": deps,
              "status": "error" if missing else "ok"})
        if missing:
            invalid(MigrationError(f"dependency version {missing[0]} not found"))
    try:
        check_graph(graph, first=version)
    except CycleError as exc:
        emit({"event": "circular_dependency_detected", "cycle": exc.cycle,
              "status": "error"})
        invalid(exc)
    except MigrationError as exc:
        invalid(exc)
    emit({"event": "validation_complete", "version": version, "status": "valid"})


# ----------------------------------------------------------------- migrate-all


def migrate_all(migrations_dir, db_path):
    emit({"event": "scan_started", "directory": migrations_dir})
    found = scan_directory(
        migrations_dir,
        on_discovered=lambda name, v: emit(
            {"event": "migration_discovered", "file": name, "version": v}))
    emit({"event": "scan_complete", "migrations_found": len(found)})
    emit({"event": "dependency_resolution_started"})
    graph = {v: dependencies_of(m) for v, (_, _, m) in found.items()}
    check_graph(graph)
    order = topological_order(graph)
    emit({"event": "dependency_resolved", "order": order})

    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
    except sqlite3.Error as exc:
        raise MigrationError(f"SQL error: {exc}")
    try:
        try:
            conn.execute("PRAGMA foreign_keys = OFF")
            ensure_migrations_table(conn)
            applied = {r[0] for r in conn.execute("SELECT version FROM _migrations")}
        except sqlite3.Error as exc:
            raise MigrationError(f"SQL error: {exc}")
        applied_count = skipped = 0
        for version in order:
            if version in applied:
                skipped += 1
                continue
            migration = found[version][2]
            check_dependencies_applied(conn, migration)
            emit({"event": "migration_started", "version": version,
                  "description": migration["description"]})
            events = apply_migration(conn, migration)
            for event in events:
                emit(event)
            emit({"event": "migration_complete", "version": version,
                  "operations_count": len(events)})
            applied_count += 1
        try:
            row = conn.execute("SELECT MAX(version) FROM _migrations").fetchone()
        except sqlite3.Error as exc:
            raise MigrationError(f"SQL error: {exc}")
        emit({"event": "batch_complete", "migrations_applied": applied_count,
              "migrations_skipped": skipped,
              "final_version": row[0] if row and row[0] is not None else 0})
    finally:
        conn.close()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="migration_tool.py",
                                     description="Apply schema migrations to SQLite databases.")
    sub = parser.add_subparsers(dest="command", required=True)
    p_migrate = sub.add_parser("migrate", help="apply a migration file to a database")
    p_migrate.add_argument("migration_file")
    p_migrate.add_argument("database")
    p_migrate.add_argument("--migrations-dir", default=None)
    p_rollback = sub.add_parser("rollback", help="roll back applied migrations")
    p_rollback.add_argument("database")
    p_rollback.add_argument("--to-version", type=int, default=None)
    p_rollback.add_argument("--count", type=int, default=None)
    p_validate = sub.add_parser("validate", help="validate a migration file")
    p_validate.add_argument("migration_file")
    p_validate.add_argument("--migrations-dir", default=None)
    p_all = sub.add_parser("migrate-all", help="apply all migrations from a directory")
    p_all.add_argument("--migrations-dir", required=True)
    p_all.add_argument("database")
    args = parser.parse_args(argv)

    try:
        if args.command == "migrate":
            migrate(args.migration_file, args.database, args.migrations_dir)
        elif args.command == "rollback":
            rollback(args.database, to_version=args.to_version, count=args.count)
        elif args.command == "validate":
            validate_command(args.migration_file, args.migrations_dir)
        elif args.command == "migrate-all":
            migrate_all(args.migrations_dir, args.database)
    except MigrationError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
