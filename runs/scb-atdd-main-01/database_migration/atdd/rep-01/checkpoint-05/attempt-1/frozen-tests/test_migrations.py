import copy
import json
import sqlite3

import pytest

from conftest import USERS_V1


def mig(version, ops, description="desc"):
    return {"version": version, "description": description, "operations": ops}


def assert_error(result, *fragments):
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "Error:" in result.stderr
    low = result.stderr.lower()
    for f in fragments:
        assert f.lower() in low, result.stderr


# ---------- success paths ----------

def test_create_table_output_and_schema(runner):
    r = runner.migrate(USERS_V1)
    assert r.returncode == 0, r.stderr
    assert runner.events(r) == [
        {"event": "operation_applied", "type": "create_table", "table": "users", "version": 1},
        {"event": "migration_complete", "version": 1, "operations_count": 1},
    ]
    assert runner.db.exists()
    assert {"users", "_migrations"} <= runner.tables()
    cols = runner.columns("users")
    assert [c[1] for c in cols] == ["id", "email", "name"]
    by = {c[1]: c for c in cols}
    assert by["id"][2].upper() == "INTEGER" and by["id"][5] == 1
    assert by["email"][3] == 1 and by["name"][3] == 1
    assert runner.migrations() == [(1, "Create users table")]


def test_create_table_constraints_enforced(runner):
    assert runner.migrate(USERS_V1).returncode == 0
    con = runner.connect()
    try:
        sql = con.execute("SELECT sql FROM sqlite_master WHERE name='users'").fetchone()[0]
        assert "AUTOINCREMENT" in sql.upper()
        con.execute("INSERT INTO users (email, name) VALUES ('a@x', 'A')")
        con.commit()
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO users (email, name) VALUES ('a@x', 'B')")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO users (email, name) VALUES ('b@x', NULL)")
    finally:
        con.close()


def test_migrations_table_schema(runner):
    assert runner.migrate(USERS_V1).returncode == 0
    cols = {c[1] for c in runner.columns("_migrations")}
    # Checkpoint 4 extends _migrations with an 'operations' column.
    assert cols == {"version", "description", "applied_at", "operations"}
    con = runner.connect()
    try:
        row = con.execute("SELECT applied_at FROM _migrations WHERE version=1").fetchone()
        assert row[0] is not None
    finally:
        con.close()


def test_defaults_applied(runner):
    m = mig(1, [{
        "type": "create_table", "table": "items",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "label", "type": "TEXT", "default": "'none'"},
            {"name": "qty", "type": "INTEGER", "default": "0"},
            {"name": "price", "type": "REAL"},
            {"name": "data", "type": "BLOB"},
            {"name": "created_at", "type": "TIMESTAMP", "default": "CURRENT_TIMESTAMP"},
        ],
    }])
    r = runner.migrate(m)
    assert r.returncode == 0, r.stderr
    con = runner.connect()
    try:
        con.execute("INSERT INTO items (id) VALUES (1)")
        label, qty, created = con.execute("SELECT label, qty, created_at FROM items").fetchone()
        assert label == "none" and qty == 0 and created is not None
    finally:
        con.close()
    types = {c[1]: c[2].upper() for c in runner.columns("items")}
    assert types == {"id": "INTEGER", "label": "TEXT", "qty": "INTEGER", "price": "REAL",
                     "data": "BLOB", "created_at": "TIMESTAMP"}


def test_add_column(runner):
    assert runner.migrate(USERS_V1).returncode == 0
    m = mig(2, [{"type": "add_column", "table": "users",
                 "column": {"name": "age", "type": "INTEGER", "not_null": False, "default": "0"}}],
            "Add age column to users")
    r = runner.migrate(m)
    assert r.returncode == 0, r.stderr
    assert runner.events(r) == [
        {"event": "operation_applied", "type": "add_column", "table": "users", "column": "age", "version": 2},
        {"event": "migration_complete", "version": 2, "operations_count": 1},
    ]
    assert [c[1] for c in runner.columns("users")] == ["id", "email", "name", "age"]
    assert runner.migrations() == [(1, "Create users table"), (2, "Add age column to users")]
    con = runner.connect()
    try:
        con.execute("INSERT INTO users (email, name) VALUES ('a', 'b')")
        assert con.execute("SELECT age FROM users").fetchone()[0] == 0
    finally:
        con.close()


def test_multiple_operations_in_order(runner):
    assert runner.migrate(USERS_V1).returncode == 0
    m = mig(3, [
        {"type": "add_column", "table": "users", "column": {"name": "user_id", "type": "TEXT", "not_null": False}},
        {"type": "create_table", "table": "posts", "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
            {"name": "title", "type": "TEXT", "not_null": True},
            {"name": "content", "type": "TEXT", "not_null": False},
            {"name": "created_at", "type": "TIMESTAMP", "default": "CURRENT_TIMESTAMP"},
        ]},
    ])
    r = runner.migrate(m)
    assert r.returncode == 0, r.stderr
    assert runner.events(r) == [
        {"event": "operation_applied", "type": "add_column", "table": "users", "column": "user_id", "version": 3},
        {"event": "operation_applied", "type": "create_table", "table": "posts", "version": 3},
        {"event": "migration_complete", "version": 3, "operations_count": 2},
    ]
    assert "posts" in runner.tables()


def test_operations_depend_on_earlier_ones_in_same_migration(runner):
    m = mig(1, [
        {"type": "create_table", "table": "t", "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "a", "type": "TEXT"}]},
        {"type": "add_column", "table": "t", "column": {"name": "b", "type": "TEXT"}},
        {"type": "drop_column", "table": "t", "column": "a"},
    ])
    r = runner.migrate(m)
    assert r.returncode == 0, r.stderr
    assert [e["type"] for e in runner.events(r)[:-1]] == ["create_table", "add_column", "drop_column"]
    assert runner.events(r)[-1] == {"event": "migration_complete", "version": 1, "operations_count": 3}
    assert [c[1] for c in runner.columns("t")] == ["id", "b"]


def test_drop_column_preserves_data(runner):
    assert runner.migrate(USERS_V1).returncode == 0
    assert runner.migrate(mig(2, [{"type": "add_column", "table": "users",
                                   "column": {"name": "user_id", "type": "TEXT"}}])).returncode == 0
    con = runner.connect()
    con.execute("INSERT INTO users (email, name, user_id) VALUES ('a@x', 'Alice', 'u1')")
    con.execute("INSERT INTO users (email, name, user_id) VALUES ('b@x', 'Bob', 'u2')")
    con.commit()
    con.close()
    r = runner.migrate(mig(4, [{"type": "drop_column", "table": "users", "column": "user_id"}],
                           "Remove user_id from users"))
    assert r.returncode == 0, r.stderr
    assert runner.events(r) == [
        {"event": "operation_applied", "type": "drop_column", "table": "users", "column": "user_id", "version": 4},
        {"event": "migration_complete", "version": 4, "operations_count": 1},
    ]
    cols = runner.columns("users")
    assert [c[1] for c in cols] == ["id", "email", "name"]
    by = {c[1]: c for c in cols}
    assert by["id"][5] == 1 and by["email"][3] == 1 and by["name"][3] == 1
    con = runner.connect()
    try:
        rows = con.execute("SELECT id, email, name FROM users ORDER BY id").fetchall()
        assert rows == [(1, "a@x", "Alice"), (2, "b@x", "Bob")]
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO users (email, name) VALUES ('a@x', 'Dup')")
    finally:
        con.close()
    tables = runner.tables()
    assert "users" in tables
    # no leftover temp tables
    assert tables - {"users", "_migrations", "sqlite_sequence"} == set()
    assert [v for v, _ in runner.migrations()] == [1, 2, 4]


def test_skip_already_applied(runner):
    assert runner.migrate(USERS_V1).returncode == 0
    r = runner.migrate(USERS_V1)
    assert r.returncode == 0, r.stderr
    assert runner.events(r) == [{"event": "migration_skipped", "version": 1, "reason": "already_applied"}]
    assert "Warning: Migration version 1 already applied, skipping" in r.stderr
    assert runner.migrations() == [(1, "Create users table")]


def test_skip_does_not_execute_operations(runner):
    assert runner.migrate(USERS_V1).returncode == 0
    other = mig(1, [{"type": "create_table", "table": "other",
                     "columns": [{"name": "x", "type": "TEXT"}]}])
    r = runner.migrate(other)
    assert r.returncode == 0
    assert runner.events(r) == [{"event": "migration_skipped", "version": 1, "reason": "already_applied"}]
    assert "other" not in runner.tables()


def test_creates_db_in_nested_existing_dir(runner, tmp_path):
    db = tmp_path / "sub" / "new.db"
    db.parent.mkdir()
    r = runner.migrate(USERS_V1, db=db)
    assert r.returncode == 0, r.stderr
    assert db.exists()


# ---------- error paths ----------

def test_missing_migration_file(runner):
    r = runner.run_args("migrate", runner.tmp / "nope.json", runner.db)
    assert_error(r, "not found")


def test_invalid_json(runner):
    r = runner.migrate("{not json")
    assert_error(r)


@pytest.mark.parametrize("field", ["version", "description", "operations"])
def test_missing_required_field(runner, field):
    m = copy.deepcopy(USERS_V1)
    del m[field]
    r = runner.migrate(m)
    assert_error(r, "invalid migration schema", field)


@pytest.mark.parametrize("version", [0, -1, "1", 1.5, None])
def test_invalid_version(runner, version):
    m = copy.deepcopy(USERS_V1)
    m["version"] = version
    r = runner.migrate(m)
    assert_error(r)


def test_operations_not_list(runner):
    r = runner.migrate({"version": 1, "description": "d", "operations": "x"})
    assert_error(r)


def test_unknown_operation_type(runner):
    r = runner.migrate(mig(1, [{"type": "frobnicate", "table": "users"}]))
    assert_error(r)


def test_invalid_column_type(runner):
    r = runner.migrate(mig(1, [{"type": "create_table", "table": "t",
                                "columns": [{"name": "a", "type": "VARCHAR"}]}]))
    assert_error(r)


@pytest.mark.parametrize("name", ["1abc", "bad-name", "a b", "x;DROP TABLE y", ""])
def test_invalid_table_name(runner, name):
    r = runner.migrate(mig(1, [{"type": "create_table", "table": name,
                                "columns": [{"name": "a", "type": "TEXT"}]}]))
    assert_error(r)


def test_invalid_column_name(runner):
    r = runner.migrate(mig(1, [{"type": "create_table", "table": "t",
                                "columns": [{"name": "bad name", "type": "TEXT"}]}]))
    assert_error(r)


def test_valid_identifier_with_underscore(runner):
    r = runner.migrate(mig(1, [{"type": "create_table", "table": "_my_Table2",
                                "columns": [{"name": "_col_1", "type": "TEXT"}]}]))
    assert r.returncode == 0, r.stderr
    assert "_my_Table2" in runner.tables()


def test_multiple_primary_keys(runner):
    r = runner.migrate(mig(1, [{"type": "create_table", "table": "t", "columns": [
        {"name": "a", "type": "INTEGER", "primary_key": True},
        {"name": "b", "type": "INTEGER", "primary_key": True}]}]))
    assert_error(r)


def test_auto_increment_on_text(runner):
    r = runner.migrate(mig(1, [{"type": "create_table", "table": "t", "columns": [
        {"name": "a", "type": "TEXT", "primary_key": True, "auto_increment": True}]}]))
    assert_error(r)


def test_auto_increment_without_primary_key(runner):
    r = runner.migrate(mig(1, [{"type": "create_table", "table": "t", "columns": [
        {"name": "a", "type": "INTEGER", "auto_increment": True}]}]))
    assert_error(r)


def test_create_existing_table(runner):
    assert runner.migrate(USERS_V1).returncode == 0
    m = copy.deepcopy(USERS_V1)
    m["version"] = 2
    r = runner.migrate(m)
    assert_error(r, "invalid operation", "users", "already exists")
    assert [v for v, _ in runner.migrations()] == [1]


def test_add_column_missing_table(runner):
    r = runner.migrate(mig(1, [{"type": "add_column", "table": "nonexistent",
                                "column": {"name": "a", "type": "TEXT"}}]))
    assert_error(r, "nonexistent")


def test_add_existing_column(runner):
    assert runner.migrate(USERS_V1).returncode == 0
    r = runner.migrate(mig(2, [{"type": "add_column", "table": "users",
                                "column": {"name": "email", "type": "TEXT"}}]))
    assert_error(r, "email", "already exists")
    assert [v for v, _ in runner.migrations()] == [1]


def test_drop_column_missing_table(runner):
    r = runner.migrate(mig(1, [{"type": "drop_column", "table": "nonexistent", "column": "a"}]))
    assert_error(r, "nonexistent")


def test_drop_missing_column(runner):
    assert runner.migrate(USERS_V1).returncode == 0
    r = runner.migrate(mig(2, [{"type": "drop_column", "table": "users", "column": "ghost"}]))
    assert_error(r, "ghost")
    assert [c[1] for c in runner.columns("users")] == ["id", "email", "name"]


def test_drop_primary_key_column(runner):
    assert runner.migrate(USERS_V1).returncode == 0
    r = runner.migrate(mig(2, [{"type": "drop_column", "table": "users", "column": "id"}]))
    assert_error(r)
    assert [c[1] for c in runner.columns("users")] == ["id", "email", "name"]


def test_drop_only_column(runner):
    assert runner.migrate(mig(1, [{"type": "create_table", "table": "t",
                                   "columns": [{"name": "a", "type": "TEXT"}]}])).returncode == 0
    r = runner.migrate(mig(2, [{"type": "drop_column", "table": "t", "column": "a"}]))
    assert_error(r)
    assert [c[1] for c in runner.columns("t")] == ["a"]


def test_failed_migration_not_recorded(runner):
    r = runner.migrate(mig(1, [
        {"type": "create_table", "table": "t", "columns": [{"name": "a", "type": "TEXT"}]},
        {"type": "add_column", "table": "missing", "column": {"name": "b", "type": "TEXT"}},
    ]))
    assert r.returncode == 1
    con = runner.connect()
    try:
        exists = con.execute(
            "SELECT 1 FROM sqlite_master WHERE name='_migrations'").fetchone()
        if exists:
            assert con.execute("SELECT COUNT(*) FROM _migrations").fetchone()[0] == 0
    finally:
        con.close()
    assert not any(e.get("event") == "migration_complete" for e in runner.events(r))
