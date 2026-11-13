import json
import sqlite3

import pytest

from conftest import parse_jsonl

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


def assert_error(res):
    assert res.returncode == 1, f"stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "Error" in res.stderr


# ---------------------------------------------------------------- create_table


def test_create_table_output_and_schema(runner):
    assert not runner.db.exists()
    res = runner.migrate_ok(USERS_V1)
    assert parse_jsonl(res.stdout) == [
        {"event": "operation_applied", "type": "create_table", "table": "users", "version": 1},
        {"event": "migration_complete", "version": 1, "operations_count": 1},
    ]
    assert runner.db.exists()
    assert {"users", "_migrations"} <= runner.tables()
    cols = runner.columns("users")
    assert list(cols) == ["id", "email", "name"]
    assert cols["id"]["type"].upper() == "INTEGER"
    assert cols["id"]["pk"] == 1
    assert cols["email"]["notnull"] == 1
    assert cols["name"]["notnull"] == 1


def test_create_table_autoincrement_in_sql(runner):
    runner.migrate_ok(USERS_V1)
    (sql,) = runner.query("SELECT sql FROM sqlite_master WHERE name='users'")[0]
    assert "AUTOINCREMENT" in sql.upper()
    # sqlite_sequence exists only when AUTOINCREMENT is used
    assert "sqlite_sequence" in runner.tables()


def test_create_table_unique_enforced(runner):
    runner.migrate_ok(USERS_V1)
    con = runner.connect()
    con.execute("INSERT INTO users (email, name) VALUES ('a@x', 'A')")
    con.commit()
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO users (email, name) VALUES ('a@x', 'B')")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO users (email) VALUES ('b@x')")
    con.close()


def test_create_table_defaults(runner):
    mig = {
        "version": 1,
        "description": "defaults",
        "operations": [
            {
                "type": "create_table",
                "table": "items",
                "columns": [
                    {"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "qty", "type": "INTEGER", "default": "0"},
                    {"name": "label", "type": "TEXT", "default": "'none'"},
                    {"name": "price", "type": "REAL"},
                    {"name": "data", "type": "BLOB"},
                    {"name": "created_at", "type": "TIMESTAMP", "default": "CURRENT_TIMESTAMP"},
                ],
            }
        ],
    }
    runner.migrate_ok(mig)
    cols = runner.columns("items")
    assert {k: v["type"].upper() for k, v in cols.items()} == {
        "id": "INTEGER",
        "qty": "INTEGER",
        "label": "TEXT",
        "price": "REAL",
        "data": "BLOB",
        "created_at": "TIMESTAMP",
    }
    con = runner.connect()
    con.execute("INSERT INTO items (id) VALUES (1)")
    con.commit()
    qty, label, created = con.execute("SELECT qty, label, created_at FROM items").fetchone()
    con.close()
    assert qty == 0
    assert label == "none"
    assert created is not None


def test_create_table_null_default_allowed(runner):
    mig = {
        "version": 1,
        "description": "null default",
        "operations": [
            {
                "type": "create_table",
                "table": "t",
                "columns": [{"name": "a", "type": "TEXT", "default": None}],
            }
        ],
    }
    runner.migrate_ok(mig)
    assert list(runner.columns("t")) == ["a"]


def test_create_table_already_exists(runner):
    runner.migrate_ok(USERS_V1)
    mig = dict(USERS_V1, version=2)
    res = runner.migrate(mig)
    assert_error(res)
    assert "already exists" in res.stderr
    assert runner.query("SELECT version FROM _migrations WHERE version=2") == []


def test_create_table_case_sensitive_name_preserved(runner):
    mig = {
        "version": 1,
        "description": "case",
        "operations": [
            {
                "type": "create_table",
                "table": "MyTable",
                "columns": [{"name": "SomeCol", "type": "TEXT"}],
            }
        ],
    }
    runner.migrate_ok(mig)
    assert "MyTable" in runner.tables()
    assert list(runner.columns("MyTable")) == ["SomeCol"]


def test_create_table_reserved_word_identifiers_are_quoted(runner):
    mig = {
        "version": 1,
        "description": "reserved",
        "operations": [
            {
                "type": "create_table",
                "table": "order",
                "columns": [
                    {"name": "select", "type": "TEXT"},
                    {"name": "group", "type": "INTEGER"},
                ],
            }
        ],
    }
    res = runner.migrate_ok(mig)
    assert "order" in runner.tables()
    assert list(runner.columns("order")) == ["select", "group"]


@pytest.mark.parametrize(
    "name",
    ["1users", "users; DROP TABLE x", "bad-name", "has space", 'q"uote', ""],
)
def test_create_table_invalid_table_name(runner, name):
    mig = {
        "version": 1,
        "description": "bad",
        "operations": [
            {"type": "create_table", "table": name, "columns": [{"name": "a", "type": "TEXT"}]}
        ],
    }
    assert_error(runner.migrate(mig))


@pytest.mark.parametrize("name", ["9col", "col-x", "a b", "x;y"])
def test_create_table_invalid_column_name(runner, name):
    mig = {
        "version": 1,
        "description": "bad",
        "operations": [
            {"type": "create_table", "table": "t", "columns": [{"name": name, "type": "TEXT"}]}
        ],
    }
    assert_error(runner.migrate(mig))


def test_create_table_underscore_identifier_valid(runner):
    mig = {
        "version": 1,
        "description": "underscore",
        "operations": [
            {
                "type": "create_table",
                "table": "_private_t1",
                "columns": [{"name": "_c_2", "type": "TEXT"}],
            }
        ],
    }
    runner.migrate_ok(mig)
    assert "_private_t1" in runner.tables()


def test_create_table_multiple_primary_keys_rejected(runner):
    mig = {
        "version": 1,
        "description": "two pks",
        "operations": [
            {
                "type": "create_table",
                "table": "t",
                "columns": [
                    {"name": "a", "type": "INTEGER", "primary_key": True},
                    {"name": "b", "type": "INTEGER", "primary_key": True},
                ],
            }
        ],
    }
    assert_error(runner.migrate(mig))


def test_auto_increment_on_non_integer_rejected(runner):
    mig = {
        "version": 1,
        "description": "bad ai",
        "operations": [
            {
                "type": "create_table",
                "table": "t",
                "columns": [
                    {"name": "a", "type": "TEXT", "primary_key": True, "auto_increment": True}
                ],
            }
        ],
    }
    assert_error(runner.migrate(mig))


def test_auto_increment_without_primary_key_rejected(runner):
    mig = {
        "version": 1,
        "description": "bad ai",
        "operations": [
            {
                "type": "create_table",
                "table": "t",
                "columns": [{"name": "a", "type": "INTEGER", "auto_increment": True}],
            }
        ],
    }
    assert_error(runner.migrate(mig))


def test_invalid_column_type_rejected(runner):
    mig = {
        "version": 1,
        "description": "bad type",
        "operations": [
            {"type": "create_table", "table": "t", "columns": [{"name": "a", "type": "VARCHAR"}]}
        ],
    }
    assert_error(runner.migrate(mig))


def test_create_table_missing_columns_rejected(runner):
    mig = {
        "version": 1,
        "description": "no cols",
        "operations": [{"type": "create_table", "table": "t"}],
    }
    assert_error(runner.migrate(mig))


def test_column_missing_name_rejected(runner):
    mig = {
        "version": 1,
        "description": "no name",
        "operations": [{"type": "create_table", "table": "t", "columns": [{"type": "TEXT"}]}],
    }
    assert_error(runner.migrate(mig))


def test_column_missing_type_rejected(runner):
    mig = {
        "version": 1,
        "description": "no type",
        "operations": [{"type": "create_table", "table": "t", "columns": [{"name": "a"}]}],
    }
    assert_error(runner.migrate(mig))


# ---------------------------------------------------------------- add_column


def test_add_column_output_and_schema(runner):
    runner.migrate_ok(USERS_V1)
    res = runner.migrate_ok(ADD_AGE_V2)
    assert parse_jsonl(res.stdout) == [
        {
            "event": "operation_applied",
            "type": "add_column",
            "table": "users",
            "column": "age",
            "version": 2,
        },
        {"event": "migration_complete", "version": 2, "operations_count": 1},
    ]
    cols = runner.columns("users")
    assert list(cols) == ["id", "email", "name", "age"]
    assert cols["age"]["type"].upper() == "INTEGER"


def test_add_column_default_applies_to_existing_rows(runner):
    runner.migrate_ok(USERS_V1)
    con = runner.connect()
    con.execute("INSERT INTO users (email, name) VALUES ('a@x', 'A')")
    con.commit()
    con.close()
    runner.migrate_ok(ADD_AGE_V2)
    assert runner.query("SELECT email, name, age FROM users") == [("a@x", "A", 0)]


def test_add_column_text_default(runner):
    runner.migrate_ok(USERS_V1)
    mig = {
        "version": 2,
        "description": "status",
        "operations": [
            {
                "type": "add_column",
                "table": "users",
                "column": {"name": "status", "type": "TEXT", "not_null": True, "default": "'active'"},
            }
        ],
    }
    runner.migrate_ok(mig)
    con = runner.connect()
    con.execute("INSERT INTO users (email, name) VALUES ('a@x', 'A')")
    con.commit()
    con.close()
    assert runner.query("SELECT status FROM users") == [("active",)]
    assert runner.columns("users")["status"]["notnull"] == 1


def test_add_column_table_missing(runner):
    runner.migrate_ok(USERS_V1)
    mig = {
        "version": 2,
        "description": "bad",
        "operations": [
            {
                "type": "add_column",
                "table": "nonexistent",
                "column": {"name": "x", "type": "TEXT"},
            }
        ],
    }
    res = runner.migrate(mig)
    assert_error(res)
    assert "nonexistent" in res.stderr
    assert runner.query("SELECT version FROM _migrations WHERE version=2") == []


def test_add_column_on_fresh_db_table_missing(runner):
    mig = {
        "version": 1,
        "description": "bad",
        "operations": [
            {"type": "add_column", "table": "users", "column": {"name": "x", "type": "TEXT"}}
        ],
    }
    assert_error(runner.migrate(mig))


def test_add_column_already_exists(runner):
    runner.migrate_ok(USERS_V1)
    mig = {
        "version": 2,
        "description": "dup",
        "operations": [
            {"type": "add_column", "table": "users", "column": {"name": "email", "type": "TEXT"}}
        ],
    }
    res = runner.migrate(mig)
    assert_error(res)
    assert "email" in res.stderr
    assert runner.query("SELECT version FROM _migrations WHERE version=2") == []


def test_add_column_invalid_name(runner):
    runner.migrate_ok(USERS_V1)
    mig = {
        "version": 2,
        "description": "bad",
        "operations": [
            {"type": "add_column", "table": "users", "column": {"name": "bad name", "type": "TEXT"}}
        ],
    }
    assert_error(runner.migrate(mig))


def test_add_column_missing_column_field(runner):
    runner.migrate_ok(USERS_V1)
    mig = {"version": 2, "description": "bad", "operations": [{"type": "add_column", "table": "users"}]}
    assert_error(runner.migrate(mig))


# ---------------------------------------------------------------- multiple ops


def test_multiple_operations_in_order(runner):
    runner.migrate_ok(USERS_V1)
    runner.migrate_ok(ADD_AGE_V2)
    res = runner.migrate_ok(MULTI_V3)
    assert parse_jsonl(res.stdout) == [
        {
            "event": "operation_applied",
            "type": "add_column",
            "table": "users",
            "column": "user_id",
            "version": 3,
        },
        {"event": "operation_applied", "type": "create_table", "table": "posts", "version": 3},
        {"event": "migration_complete", "version": 3, "operations_count": 2},
    ]
    assert "user_id" in runner.columns("users")
    assert list(runner.columns("posts")) == ["id", "title", "content", "created_at"]


def test_operations_depend_on_earlier_ones_in_same_migration(runner):
    mig = {
        "version": 1,
        "description": "create then alter",
        "operations": [
            {"type": "create_table", "table": "t", "columns": [
                {"name": "id", "type": "INTEGER", "primary_key": True},
                {"name": "a", "type": "TEXT"},
            ]},
            {"type": "add_column", "table": "t", "column": {"name": "b", "type": "REAL"}},
            {"type": "drop_column", "table": "t", "column": "a"},
        ],
    }
    res = runner.migrate_ok(mig)
    events = parse_jsonl(res.stdout)
    assert events == [
        {"event": "operation_applied", "type": "create_table", "table": "t", "version": 1},
        {"event": "operation_applied", "type": "add_column", "table": "t", "column": "b", "version": 1},
        {"event": "operation_applied", "type": "drop_column", "table": "t", "column": "a", "version": 1},
        {"event": "migration_complete", "version": 1, "operations_count": 3},
    ]
    assert list(runner.columns("t")) == ["id", "b"]


# ---------------------------------------------------------------- drop_column


def setup_users_with_user_id(runner):
    runner.migrate_ok(USERS_V1)
    runner.migrate_ok(ADD_AGE_V2)
    runner.migrate_ok(MULTI_V3)


def test_drop_column_output_and_schema(runner):
    setup_users_with_user_id(runner)
    res = runner.migrate_ok(DROP_V4)
    assert parse_jsonl(res.stdout) == [
        {
            "event": "operation_applied",
            "type": "drop_column",
            "table": "users",
            "column": "user_id",
            "version": 4,
        },
        {"event": "migration_complete", "version": 4, "operations_count": 1},
    ]
    assert list(runner.columns("users")) == ["id", "email", "name", "age"]
    assert "users" in runner.tables()


def test_drop_column_preserves_data_and_constraints(runner):
    setup_users_with_user_id(runner)
    con = runner.connect()
    con.execute("INSERT INTO users (email, name, age, user_id) VALUES ('a@x', 'A', 30, 'u1')")
    con.execute("INSERT INTO users (email, name, age, user_id) VALUES ('b@x', 'B', 40, 'u2')")
    con.commit()
    con.close()
    runner.migrate_ok(DROP_V4)
    assert runner.query("SELECT id, email, name, age FROM users ORDER BY id") == [
        (1, "a@x", "A", 30),
        (2, "b@x", "B", 40),
    ]
    cols = runner.columns("users")
    assert cols["id"]["pk"] == 1
    assert cols["email"]["notnull"] == 1
    assert cols["name"]["notnull"] == 1
    con = runner.connect()
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO users (email, name) VALUES ('a@x', 'dup')")
    con.close()
    # no leftover temporary tables
    assert runner.tables() - {"users", "posts", "_migrations", "sqlite_sequence"} == set()


def test_drop_column_preserves_defaults(runner):
    setup_users_with_user_id(runner)
    runner.migrate_ok(DROP_V4)
    con = runner.connect()
    con.execute("INSERT INTO users (email, name) VALUES ('c@x', 'C')")
    con.commit()
    con.close()
    assert runner.query("SELECT age FROM users WHERE email='c@x'") == [(0,)]


def test_drop_column_table_missing(runner):
    runner.migrate_ok(USERS_V1)
    mig = {
        "version": 2,
        "description": "bad",
        "operations": [{"type": "drop_column", "table": "nope", "column": "x"}],
    }
    res = runner.migrate(mig)
    assert_error(res)
    assert "nope" in res.stderr


def test_drop_column_column_missing(runner):
    runner.migrate_ok(USERS_V1)
    mig = {
        "version": 2,
        "description": "bad",
        "operations": [{"type": "drop_column", "table": "users", "column": "ghost"}],
    }
    res = runner.migrate(mig)
    assert_error(res)
    assert "ghost" in res.stderr
    assert list(runner.columns("users")) == ["id", "email", "name"]
    assert runner.query("SELECT version FROM _migrations WHERE version=2") == []


def test_drop_primary_key_column_rejected(runner):
    runner.migrate_ok(USERS_V1)
    mig = {
        "version": 2,
        "description": "bad",
        "operations": [{"type": "drop_column", "table": "users", "column": "id"}],
    }
    assert_error(runner.migrate(mig))
    assert list(runner.columns("users")) == ["id", "email", "name"]


def test_drop_only_column_rejected(runner):
    mig1 = {
        "version": 1,
        "description": "single",
        "operations": [
            {"type": "create_table", "table": "solo", "columns": [{"name": "only", "type": "TEXT"}]}
        ],
    }
    runner.migrate_ok(mig1)
    mig2 = {
        "version": 2,
        "description": "bad",
        "operations": [{"type": "drop_column", "table": "solo", "column": "only"}],
    }
    assert_error(runner.migrate(mig2))
    assert list(runner.columns("solo")) == ["only"]


def test_drop_column_with_reserved_word_names(runner):
    mig1 = {
        "version": 1,
        "description": "reserved",
        "operations": [
            {
                "type": "create_table",
                "table": "order",
                "columns": [
                    {"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "select", "type": "TEXT"},
                    {"name": "from", "type": "TEXT"},
                ],
            }
        ],
    }
    runner.migrate_ok(mig1)
    con = runner.connect()
    con.execute('INSERT INTO "order" ("select", "from") VALUES (\'s\', \'f\')')
    con.commit()
    con.close()
    runner.migrate_ok(
        {
            "version": 2,
            "description": "drop",
            "operations": [{"type": "drop_column", "table": "order", "column": "from"}],
        }
    )
    assert list(runner.columns("order")) == ["id", "select"]
    assert runner.query('SELECT id, "select" FROM "order"') == [(1, "s")]


# ---------------------------------------------------------------- tracking


def test_migrations_table_records_version(runner):
    runner.migrate_ok(USERS_V1)
    runner.migrate_ok(ADD_AGE_V2)
    rows = runner.query("SELECT version, description, applied_at FROM _migrations ORDER BY version")
    assert [(r[0], r[1]) for r in rows] == [
        (1, "Create users table"),
        (2, "Add age column to users"),
    ]
    assert all(r[2] is not None for r in rows)
    cols = runner.columns("_migrations")
    # Checkpoint 4 extends the table with an ``operations`` column.
    assert list(cols)[:3] == ["version", "description", "applied_at"]
    assert "operations" in cols
    assert cols["version"]["pk"] == 1


def test_skip_already_applied(runner):
    runner.migrate_ok(USERS_V1)
    res = runner.migrate(USERS_V1)
    assert res.returncode == 0, res.stderr
    assert parse_jsonl(res.stdout) == [
        {"event": "migration_skipped", "version": 1, "reason": "already_applied"}
    ]
    assert "Warning: Migration version 1 already applied, skipping" in res.stderr
    assert runner.query("SELECT COUNT(*) FROM _migrations") == [(1,)]


def test_skip_is_by_version_not_content(runner):
    runner.migrate_ok(USERS_V1)
    different = {
        "version": 1,
        "description": "something else",
        "operations": [
            {"type": "create_table", "table": "other", "columns": [{"name": "a", "type": "TEXT"}]}
        ],
    }
    res = runner.migrate(different)
    assert res.returncode == 0, res.stderr
    assert parse_jsonl(res.stdout) == [
        {"event": "migration_skipped", "version": 1, "reason": "already_applied"}
    ]
    assert "other" not in runner.tables()


def test_empty_operations_list(runner):
    res = runner.migrate_ok({"version": 7, "description": "noop", "operations": []})
    assert parse_jsonl(res.stdout) == [
        {"event": "migration_complete", "version": 7, "operations_count": 0}
    ]
    assert runner.query("SELECT version FROM _migrations") == [(7,)]


def test_existing_database_without_migrations_table(runner):
    con = runner.connect()
    con.execute("CREATE TABLE legacy (x INTEGER)")
    con.execute("INSERT INTO legacy VALUES (42)")
    con.commit()
    con.close()
    runner.migrate_ok(USERS_V1)
    assert {"legacy", "users", "_migrations"} <= runner.tables()
    assert runner.query("SELECT x FROM legacy") == [(42,)]


def test_custom_database_filename(runner):
    db = runner.workdir / "data.sqlite"
    runner.migrate_ok(USERS_V1, db=db)
    assert db.exists()
    assert "users" in runner.tables(db=db)


# ---------------------------------------------------------------- file / schema errors


def test_migration_file_not_found(runner):
    res = runner.run("migrate", "missing.json", runner.db)
    assert_error(res)
    assert "Error: migration file not found" in res.stderr
    assert "missing.json" in res.stderr


def test_invalid_json(runner):
    path = runner.write_migration("{not valid json")
    res = runner.run("migrate", path, runner.db)
    assert_error(res)


def test_missing_operations_field(runner):
    res = runner.migrate({"version": 1, "description": "x"})
    assert_error(res)
    assert "Error: invalid migration schema: missing required field 'operations'" in res.stderr


def test_missing_version_field(runner):
    res = runner.migrate({"description": "x", "operations": []})
    assert_error(res)
    assert "version" in res.stderr


def test_missing_description_field(runner):
    assert_error(runner.migrate({"version": 1, "operations": []}))


@pytest.mark.parametrize("version", [0, -1, "1", 1.5, None])
def test_invalid_version(runner, version):
    assert_error(runner.migrate({"version": version, "description": "x", "operations": []}))


def test_operations_not_a_list(runner):
    assert_error(runner.migrate({"version": 1, "description": "x", "operations": {}}))


def test_top_level_not_object(runner):
    path = runner.write_migration(json.dumps([1, 2, 3]))
    assert_error(runner.run("migrate", path, runner.db))


def test_unknown_operation_type(runner):
    mig = {
        "version": 1,
        "description": "x",
        "operations": [{"type": "rename_universe", "table": "t"}],
    }
    assert_error(runner.migrate(mig))


def test_operation_missing_type(runner):
    mig = {"version": 1, "description": "x", "operations": [{"table": "t"}]}
    assert_error(runner.migrate(mig))


def test_operation_missing_table(runner):
    mig = {
        "version": 1,
        "description": "x",
        "operations": [{"type": "create_table", "columns": [{"name": "a", "type": "TEXT"}]}],
    }
    assert_error(runner.migrate(mig))


def test_drop_column_missing_column_field(runner):
    runner.migrate_ok(USERS_V1)
    mig = {"version": 2, "description": "x", "operations": [{"type": "drop_column", "table": "users"}]}
    assert_error(runner.migrate(mig))


def test_failed_migration_not_recorded(runner):
    runner.migrate_ok(USERS_V1)
    mig = {
        "version": 5,
        "description": "fails",
        "operations": [
            {"type": "add_column", "table": "users", "column": {"name": "zz", "type": "TEXT"}},
            {"type": "drop_column", "table": "users", "column": "does_not_exist"},
        ],
    }
    assert_error(runner.migrate(mig))
    assert runner.query("SELECT version FROM _migrations WHERE version=5") == []
