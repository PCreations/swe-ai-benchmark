import sqlite3

import pytest

from conftest import execute, query, run_tool, table_info, tables

USERS_V1 = {
    "version": 1,
    "description": "Create users table",
    "operations": [
        {
            "type": "create_table",
            "table": "users",
            "columns": [
                {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
                {"name": "email", "type": "TEXT", "not_null": True, "unique": True},
                {"name": "name", "type": "TEXT", "not_null": True},
            ],
        }
    ],
}

ADD_AGE_V2 = {
    "version": 2,
    "description": "Add age column to users",
    "operations": [
        {
            "type": "add_column",
            "table": "users",
            "column": {"name": "age", "type": "INTEGER", "not_null": False, "default": "0"},
        }
    ],
}

MULTI_V3 = {
    "version": 3,
    "description": "Create posts table and add user_id to users",
    "operations": [
        {
            "type": "add_column",
            "table": "users",
            "column": {"name": "user_id", "type": "TEXT", "not_null": False},
        },
        {
            "type": "create_table",
            "table": "posts",
            "columns": [
                {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
                {"name": "title", "type": "TEXT", "not_null": True},
                {"name": "content", "type": "TEXT", "not_null": False},
                {"name": "created_at", "type": "TIMESTAMP", "default": "CURRENT_TIMESTAMP"},
            ],
        },
    ],
}

DROP_V4 = {
    "version": 4,
    "description": "Remove user_id from users",
    "operations": [{"type": "drop_column", "table": "users", "column": "user_id"}],
}


def col_names(db, table):
    return [r[1] for r in table_info(db, table)]


# ---------------------------------------------------------------- success paths


def test_create_table_example(migrate, workdir):
    db = workdir / "app.db"
    assert not db.exists()
    r = migrate(USERS_V1)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "create_table", "table": "users", "version": 1},
        {"event": "migration_complete", "version": 1, "operations_count": 1},
    ]
    assert db.exists()
    assert {"users", "_migrations"} <= tables(db)
    info = {row[1]: row for row in table_info(db, "users")}
    assert list(info) == ["id", "email", "name"]
    assert info["id"][2].upper() == "INTEGER"
    assert info["id"][5] == 1
    assert info["email"][3] == 1
    assert info["name"][3] == 1
    sql = query(db, "SELECT sql FROM sqlite_master WHERE name='users'")[0][0]
    assert "AUTOINCREMENT" in sql.upper()


def test_migrations_table_records_version(migrate, workdir):
    db = workdir / "app.db"
    assert migrate(USERS_V1).returncode == 0
    names = col_names(db, "_migrations")
    assert names == ["version", "description", "applied_at", "operations"]
    rows = query(db, "SELECT version, description, applied_at FROM _migrations")
    assert len(rows) == 1
    assert rows[0][0] == 1
    assert rows[0][1] == "Create users table"
    assert rows[0][2] is not None


def test_create_table_constraints_enforced(migrate, workdir):
    db = workdir / "app.db"
    assert migrate(USERS_V1).returncode == 0
    execute(db, "INSERT INTO users (email, name) VALUES ('a@x', 'A')")
    execute(db, "INSERT INTO users (email, name) VALUES ('b@x', 'B')")
    ids = [r[0] for r in query(db, "SELECT id FROM users ORDER BY id")]
    assert ids == [1, 2]
    with pytest.raises(sqlite3.IntegrityError):
        execute(db, "INSERT INTO users (email, name) VALUES ('a@x', 'C')")
    with pytest.raises(sqlite3.IntegrityError):
        execute(db, "INSERT INTO users (email) VALUES ('c@x')")


def test_add_column_example(migrate, workdir):
    db = workdir / "app.db"
    assert migrate(USERS_V1).returncode == 0
    execute(db, "INSERT INTO users (email, name) VALUES ('a@x', 'A')")
    r = migrate(ADD_AGE_V2)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "add_column", "table": "users",
         "column": "age", "version": 2},
        {"event": "migration_complete", "version": 2, "operations_count": 1},
    ]
    assert col_names(db, "users") == ["id", "email", "name", "age"]
    assert query(db, "SELECT age FROM users") == [(0,)]
    versions = [r[0] for r in query(db, "SELECT version FROM _migrations ORDER BY version")]
    assert versions == [1, 2]


def test_multiple_operations_in_order(migrate, workdir):
    db = workdir / "app.db"
    assert migrate(USERS_V1).returncode == 0
    r = migrate(MULTI_V3)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "add_column", "table": "users",
         "column": "user_id", "version": 3},
        {"event": "operation_applied", "type": "create_table", "table": "posts", "version": 3},
        {"event": "migration_complete", "version": 3, "operations_count": 2},
    ]
    assert "user_id" in col_names(db, "users")
    assert col_names(db, "posts") == ["id", "title", "content", "created_at"]
    execute(db, "INSERT INTO posts (title) VALUES ('hello')")
    created = query(db, "SELECT created_at FROM posts")[0][0]
    assert created is not None


def test_drop_column_preserves_data(migrate, workdir):
    db = workdir / "app.db"
    assert migrate(USERS_V1).returncode == 0
    assert migrate(MULTI_V3).returncode == 0
    execute(db, "INSERT INTO users (email, name, user_id) VALUES ('a@x', 'Alice', 'u1')")
    execute(db, "INSERT INTO users (email, name, user_id) VALUES ('b@x', 'Bob', 'u2')")
    r = migrate(DROP_V4)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "drop_column", "table": "users",
         "column": "user_id", "version": 4},
        {"event": "migration_complete", "version": 4, "operations_count": 1},
    ]
    assert col_names(db, "users") == ["id", "email", "name"]
    assert query(db, "SELECT id, email, name FROM users ORDER BY id") == [
        (1, "a@x", "Alice"),
        (2, "b@x", "Bob"),
    ]
    # constraints are preserved on the recreated table
    with pytest.raises(sqlite3.IntegrityError):
        execute(db, "INSERT INTO users (email, name) VALUES ('a@x', 'Dup')")
    names = tables(db)
    assert "users" in names
    assert not any(n != "users" and "users" in n for n in names)
    versions = [r[0] for r in query(db, "SELECT version FROM _migrations ORDER BY version")]
    assert versions == [1, 3, 4]


def test_skip_already_applied(migrate, workdir):
    db = workdir / "app.db"
    assert migrate(USERS_V1).returncode == 0
    r = migrate(USERS_V1)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "migration_skipped", "version": 1, "reason": "already_applied"}
    ]
    assert "Warning: Migration version 1 already applied, skipping" in r.stderr
    assert query(db, "SELECT COUNT(*) FROM _migrations") == [(1,)]


def test_skip_checks_version_not_content(migrate, workdir):
    assert migrate(USERS_V1).returncode == 0
    other = {
        "version": 1,
        "description": "something else",
        "operations": [
            {"type": "create_table", "table": "other",
             "columns": [{"name": "id", "type": "INTEGER"}]}
        ],
    }
    r = migrate(other)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "migration_skipped", "version": 1, "reason": "already_applied"}
    ]
    assert "other" not in tables(workdir / "app.db")


def test_all_types_and_defaults(migrate, workdir):
    db = workdir / "app.db"
    m = {
        "version": 1,
        "description": "types",
        "operations": [
            {
                "type": "create_table",
                "table": "things",
                "columns": [
                    {"name": "i", "type": "INTEGER", "default": "5"},
                    {"name": "t", "type": "TEXT", "default": "'hello'"},
                    {"name": "r", "type": "REAL", "default": "1.5"},
                    {"name": "b", "type": "BLOB"},
                    {"name": "ts", "type": "TIMESTAMP", "default": None},
                ],
            }
        ],
    }
    r = migrate(m)
    assert r.returncode == 0, r.stderr
    types = {row[1]: row[2].upper() for row in table_info(db, "things")}
    assert types == {"i": "INTEGER", "t": "TEXT", "r": "REAL", "b": "BLOB", "ts": "TIMESTAMP"}
    execute(db, "INSERT INTO things (b) VALUES (NULL)")
    assert query(db, "SELECT i, t, r, b, ts FROM things") == [(5, "hello", 1.5, None, None)]


def test_case_sensitive_names_and_quoting(migrate, workdir):
    db = workdir / "app.db"
    m = {
        "version": 7,
        "description": "keywords as names",
        "operations": [
            {
                "type": "create_table",
                "table": "order",
                "columns": [
                    {"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "select", "type": "TEXT"},
                    {"name": "_Group", "type": "TEXT"},
                ],
            },
            {"type": "add_column", "table": "order",
             "column": {"name": "where", "type": "TEXT"}},
            {"type": "drop_column", "table": "order", "column": "select"},
        ],
    }
    r = migrate(m)
    assert r.returncode == 0, r.stderr
    assert col_names(db, "order") == ["id", "_Group", "where"]
    assert r.events[-1] == {"event": "migration_complete", "version": 7, "operations_count": 3}


def test_add_column_not_null_with_default(migrate, workdir):
    db = workdir / "app.db"
    assert migrate(USERS_V1).returncode == 0
    execute(db, "INSERT INTO users (email, name) VALUES ('a@x', 'A')")
    m = {
        "version": 2,
        "description": "status",
        "operations": [
            {"type": "add_column", "table": "users",
             "column": {"name": "status", "type": "TEXT", "not_null": True,
                        "default": "'active'"}}
        ],
    }
    r = migrate(m)
    assert r.returncode == 0, r.stderr
    assert query(db, "SELECT status FROM users") == [("active",)]
    info = {row[1]: row for row in table_info(db, "users")}
    assert info["status"][3] == 1


def test_existing_db_file_is_used(workdir):
    db = workdir / "existing.db"
    execute(db, "CREATE TABLE legacy (x INTEGER)")
    execute(db, "INSERT INTO legacy VALUES (42)")
    path = workdir / "m.json"
    import json

    path.write_text(json.dumps({
        "version": 1, "description": "add",
        "operations": [{"type": "add_column", "table": "legacy",
                        "column": {"name": "y", "type": "TEXT"}}],
    }))
    r = run_tool(["migrate", path, db], workdir)
    assert r.returncode == 0, r.stderr
    assert query(db, "SELECT x, y FROM legacy") == [(42, None)]
    assert "_migrations" in tables(db)


# ---------------------------------------------------------------- error paths


def assert_error(r, *substrings):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Error:" in r.stderr
    low = r.stderr.lower()
    for s in substrings:
        assert s.lower() in low, r.stderr


def test_error_migration_file_not_found(workdir):
    r = run_tool(["migrate", "missing.json", "app.db"], workdir)
    assert_error(r, "migration file not found", "missing.json")


def test_error_invalid_json(migrate):
    r = migrate("{not valid json")
    assert_error(r)


def test_error_missing_operations(migrate):
    r = migrate({"version": 1, "description": "x"})
    assert_error(r, "invalid migration schema", "operations")


def test_error_missing_version(migrate):
    r = migrate({"description": "x", "operations": []})
    assert_error(r, "invalid migration schema", "version")


def test_error_missing_description(migrate):
    r = migrate({"version": 1, "operations": []})
    assert_error(r, "invalid migration schema", "description")


@pytest.mark.parametrize("version", [0, -1, "1", 1.5, None, True])
def test_error_invalid_version(migrate, version):
    r = migrate({"version": version, "description": "x", "operations": []})
    assert_error(r, "invalid migration schema")


def test_error_operations_not_list(migrate):
    r = migrate({"version": 1, "description": "x", "operations": {}})
    assert_error(r, "invalid migration schema")


def test_error_unknown_operation_type(migrate):
    r = migrate({"version": 1, "description": "x",
                 "operations": [{"type": "explode", "table": "users"}]})
    assert_error(r)


def _create(table, columns, version=1):
    return {"version": version, "description": "c",
            "operations": [{"type": "create_table", "table": table, "columns": columns}]}


@pytest.mark.parametrize("name", ["1users", "user-s", "us ers", "", "users;drop"])
def test_error_invalid_table_name(migrate, workdir, name):
    r = migrate(_create(name, [{"name": "id", "type": "INTEGER"}]))
    assert_error(r)
    db = workdir / "app.db"
    if db.exists():
        assert name not in tables(db)


@pytest.mark.parametrize("name", ["9col", "co-l", "c'ol", ""])
def test_error_invalid_column_name(migrate, name):
    r = migrate(_create("t", [{"name": name, "type": "TEXT"}]))
    assert_error(r)


def test_error_invalid_column_type(migrate):
    r = migrate(_create("t", [{"name": "a", "type": "VARCHAR"}]))
    assert_error(r)


def test_error_column_missing_name(migrate):
    r = migrate(_create("t", [{"type": "TEXT"}]))
    assert_error(r)


def test_error_multiple_primary_keys(migrate):
    r = migrate(_create("t", [
        {"name": "a", "type": "INTEGER", "primary_key": True},
        {"name": "b", "type": "INTEGER", "primary_key": True},
    ]))
    assert_error(r)


def test_error_auto_increment_non_integer(migrate):
    r = migrate(_create("t", [
        {"name": "a", "type": "TEXT", "primary_key": True, "auto_increment": True},
    ]))
    assert_error(r)


def test_error_auto_increment_without_primary_key(migrate):
    r = migrate(_create("t", [{"name": "a", "type": "INTEGER", "auto_increment": True}]))
    assert_error(r)


def test_error_create_existing_table(migrate, workdir):
    assert migrate(USERS_V1).returncode == 0
    dup = dict(USERS_V1, version=2)
    r = migrate(dup)
    assert_error(r, "already exists", "users")
    versions = [r[0] for r in query(workdir / "app.db", "SELECT version FROM _migrations")]
    assert versions == [1]


def test_error_add_column_missing_table(migrate, workdir):
    r = migrate({"version": 1, "description": "x", "operations": [
        {"type": "add_column", "table": "nonexistent",
         "column": {"name": "a", "type": "TEXT"}}]})
    assert_error(r, "nonexistent")
    db = workdir / "app.db"
    if db.exists() and "_migrations" in tables(db):
        assert query(db, "SELECT COUNT(*) FROM _migrations") == [(0,)]


def test_error_add_existing_column(migrate, workdir):
    assert migrate(USERS_V1).returncode == 0
    r = migrate({"version": 2, "description": "x", "operations": [
        {"type": "add_column", "table": "users",
         "column": {"name": "email", "type": "TEXT"}}]})
    assert_error(r, "email")
    versions = [r[0] for r in query(workdir / "app.db", "SELECT version FROM _migrations")]
    assert versions == [1]


def test_error_drop_column_missing_table(migrate):
    r = migrate({"version": 1, "description": "x", "operations": [
        {"type": "drop_column", "table": "nonexistent", "column": "a"}]})
    assert_error(r, "nonexistent")


def test_error_drop_missing_column(migrate, workdir):
    assert migrate(USERS_V1).returncode == 0
    r = migrate({"version": 2, "description": "x", "operations": [
        {"type": "drop_column", "table": "users", "column": "ghost"}]})
    assert_error(r, "ghost")
    assert col_names(workdir / "app.db", "users") == ["id", "email", "name"]


def test_error_drop_primary_key_column(migrate, workdir):
    assert migrate(USERS_V1).returncode == 0
    r = migrate({"version": 2, "description": "x", "operations": [
        {"type": "drop_column", "table": "users", "column": "id"}]})
    assert_error(r)
    assert col_names(workdir / "app.db", "users") == ["id", "email", "name"]


def test_error_drop_only_column(migrate, workdir):
    assert migrate(_create("solo", [{"name": "only", "type": "TEXT"}])).returncode == 0
    r = migrate({"version": 2, "description": "x", "operations": [
        {"type": "drop_column", "table": "solo", "column": "only"}]})
    assert_error(r)
    assert col_names(workdir / "app.db", "solo") == ["only"]


def test_failed_migration_can_be_retried_after_fix(migrate, workdir):
    assert migrate(USERS_V1).returncode == 0
    bad = {"version": 2, "description": "bad", "operations": [
        {"type": "drop_column", "table": "users", "column": "ghost"}]}
    assert migrate(bad).returncode == 1
    r = migrate(ADD_AGE_V2)
    assert r.returncode == 0, r.stderr
    assert r.events[-1] == {"event": "migration_complete", "version": 2, "operations_count": 1}
