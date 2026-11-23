"""Acceptance tests for Checkpoint 4: rollback support."""

import json
import sqlite3

import pytest

from test_data_migrations import assert_error, assert_ok, mig


# ------------------------------------------------------------------ helpers


def users_table():
    return {
        "type": "create_table",
        "table": "users",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
            {"name": "email", "type": "TEXT", "not_null": True, "unique": True},
            {"name": "name", "type": "TEXT", "not_null": True},
        ],
    }


def posts_table():
    return {
        "type": "create_table",
        "table": "posts",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
            {"name": "user_id", "type": "INTEGER", "not_null": True},
            {"name": "title", "type": "TEXT", "not_null": True},
        ],
    }


def add_age():
    return {"type": "add_column", "table": "users",
            "column": {"name": "age", "type": "INTEGER", "not_null": False}}


def fk_posts_user():
    return {
        "type": "add_foreign_key",
        "table": "posts",
        "name": "fk_posts_user_id",
        "columns": ["user_id"],
        "references": {"table": "users", "columns": ["id"]},
    }


def exec_sql(ws, *statements, fk=True):
    con = ws.connect()
    try:
        if fk:
            con.execute("PRAGMA foreign_keys = ON")
        for st in statements:
            con.execute(st)
        con.commit()
    finally:
        con.close()


def fk_list(ws, table):
    return ws.query(
        "SELECT \"table\", \"from\", \"to\" FROM pragma_foreign_key_list(?) ORDER BY id, seq",
        (table,),
    )


def index_names(ws):
    return {r[0] for r in ws.query("SELECT name FROM sqlite_master WHERE type='index'")}


def index_cols(ws, name):
    return [r[0] for r in ws.query("SELECT name FROM pragma_index_info(?) ORDER BY seqno", (name,))]


def rollback_events(res):
    return [e for e in res.events if e.get("event") == "operation_rolled_back"]


def setup_four(ws):
    """Versions 1-4 as in the spec examples."""
    assert_ok(ws.migrate(mig(1, users_table(), description="Create users table")))
    assert_ok(ws.migrate(mig(2, add_age(), description="Add age column")))
    assert_ok(ws.migrate(mig(3, posts_table(), description="Create posts table")))
    assert_ok(ws.migrate(mig(4, fk_posts_user(), description="Add foreign key")))


def people(ws):
    assert_ok(ws.migrate(mig(1, {
        "type": "create_table",
        "table": "users",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "first_name", "type": "TEXT"},
            {"name": "last_name", "type": "TEXT"},
            {"name": "email", "type": "TEXT"},
        ],
    }, description="Create users")))
    exec_sql(
        ws,
        "INSERT INTO users (id, first_name, last_name, email) VALUES (1, 'Ada', 'Lovelace', 'ada@x.org')",
        "INSERT INTO users (id, first_name, last_name, email) VALUES (2, 'Alan', 'Turing', NULL)",
    )


# ------------------------------------------------------------ spec examples


def test_example1_rollback_last_migration(ws):
    assert_ok(ws.migrate(mig(1, users_table(), description="Create users table")))
    assert_ok(ws.migrate(mig(2, add_age(), description="Add age column")))
    assert_ok(ws.migrate(mig(3, posts_table(), description="Create posts table")))
    res = ws.run("rollback", ws.db)
    assert_ok(res)
    assert res.events == [
        {"event": "rollback_started", "version": 3, "description": "Create posts table"},
        {"event": "operation_rolled_back", "type": "create_table", "table": "posts", "version": 3},
        {"event": "rollback_complete", "version": 3},
        {"event": "rollback_finished", "versions_rolled_back": [3], "final_version": 2},
    ]
    assert "posts" not in ws.tables()
    assert "users" in ws.tables()
    assert "age" in ws.columns("users")
    assert ws.applied_versions() == [1, 2]


def test_example2_rollback_count_two(ws):
    setup_four(ws)
    res = ws.run("rollback", ws.db, "--count", "2")
    assert_ok(res)
    assert res.events == [
        {"event": "rollback_started", "version": 4, "description": "Add foreign key"},
        {"event": "operation_rolled_back", "type": "add_foreign_key", "table": "posts",
         "name": "fk_posts_user_id", "version": 4},
        {"event": "rollback_complete", "version": 4},
        {"event": "rollback_started", "version": 3, "description": "Create posts table"},
        {"event": "operation_rolled_back", "type": "create_table", "table": "posts", "version": 3},
        {"event": "rollback_complete", "version": 3},
        {"event": "rollback_finished", "versions_rolled_back": [4, 3], "final_version": 2},
    ]
    assert "posts" not in ws.tables()
    assert ws.applied_versions() == [1, 2]


def test_example3_rollback_to_version(ws):
    setup_four(ws)
    res = ws.run("rollback", ws.db, "--to-version", "2")
    assert_ok(res)
    assert res.events == [
        {"event": "rollback_started", "version": 4, "description": "Add foreign key"},
        {"event": "operation_rolled_back", "type": "add_foreign_key", "table": "posts",
         "name": "fk_posts_user_id", "version": 4},
        {"event": "rollback_complete", "version": 4},
        {"event": "rollback_started", "version": 3, "description": "Create posts table"},
        {"event": "operation_rolled_back", "type": "create_table", "table": "posts", "version": 3},
        {"event": "rollback_complete", "version": 3},
        {"event": "rollback_finished", "versions_rolled_back": [4, 3], "final_version": 2},
    ]
    assert ws.applied_versions() == [1, 2]
    assert "age" in ws.columns("users")


def test_rollback_to_version_one_leaves_version_one(ws):
    setup_four(ws)
    res = ws.run("rollback", ws.db, "--to-version", "1")
    assert_ok(res)
    assert res.events[-1] == {"event": "rollback_finished",
                              "versions_rolled_back": [4, 3, 2], "final_version": 1}
    assert ws.applied_versions() == [1]
    assert "age" not in ws.columns("users")
    assert set(ws.columns("users")) == {"id", "email", "name"}


def test_rollback_all_migrations_final_version_zero(ws):
    assert_ok(ws.migrate(mig(1, users_table(), description="Create users table")))
    res = ws.run("rollback", ws.db)
    assert_ok(res)
    assert res.events[-1] == {"event": "rollback_finished",
                              "versions_rolled_back": [1], "final_version": 0}
    assert "users" not in ws.tables()
    assert ws.applied_versions() == []


def test_example4_explicit_rollback_operations(ws):
    people(ws)
    assert_ok(ws.migrate(mig(5, {"type": "create_index", "name": "idx_users_email",
                                 "table": "users", "columns": ["email"]})))
    migration = {
        "version": 6,
        "description": "Add and compute full_name",
        "operations": [
            {"type": "add_column", "table": "users",
             "column": {"name": "full_name", "type": "TEXT", "not_null": False}},
            {"type": "transform_data", "table": "users",
             "transformations": [{"column": "full_name",
                                  "expression": "first_name || ' ' || last_name"}]},
        ],
        "rollback_operations": [
            {"type": "drop_column", "table": "users", "column": "full_name"},
        ],
    }
    assert_ok(ws.migrate(migration))
    assert ws.query("SELECT full_name FROM users ORDER BY id") == [("Ada Lovelace",), ("Alan Turing",)]
    res = ws.run("rollback", ws.db)
    assert_ok(res)
    assert res.events == [
        {"event": "rollback_started", "version": 6, "description": "Add and compute full_name"},
        {"event": "operation_rolled_back", "type": "drop_column", "table": "users",
         "column": "full_name", "version": 6},
        {"event": "rollback_complete", "version": 6},
        {"event": "rollback_finished", "versions_rolled_back": [6], "final_version": 5},
    ]
    assert "full_name" not in ws.columns("users")
    assert ws.query("SELECT id, first_name, last_name, email FROM users ORDER BY id") == [
        (1, "Ada", "Lovelace", "ada@x.org"), (2, "Alan", "Turing", None),
    ]
    assert ws.applied_versions() == [1, 5]


def test_example5_rollback_data_migration(ws):
    people(ws)
    migration = mig(
        7,
        {"type": "add_column", "table": "users",
         "column": {"name": "email_address", "type": "TEXT", "not_null": False}},
        {"type": "migrate_column_data", "table": "users",
         "from_column": "email", "to_column": "email_address"},
        {"type": "drop_column", "table": "users", "column": "email"},
        description="Migrate email to email_address",
    )
    assert_ok(ws.migrate(migration))
    assert "email" not in ws.columns("users")
    res = ws.run("rollback", ws.db)
    assert_ok(res)
    assert res.events == [
        {"event": "rollback_started", "version": 7, "description": "Migrate email to email_address"},
        {"event": "operation_rolled_back", "type": "drop_column", "table": "users",
         "column": "email", "version": 7},
        {"event": "operation_rolled_back", "type": "migrate_column_data", "table": "users",
         "from_column": "email_address", "to_column": "email", "version": 7},
        {"event": "operation_rolled_back", "type": "add_column", "table": "users",
         "column": "email_address", "version": 7},
        {"event": "rollback_complete", "version": 7},
        {"event": "rollback_finished", "versions_rolled_back": [7], "final_version": 1},
    ]
    cols = ws.columns("users")
    assert "email_address" not in cols
    assert cols["email"]["type"].upper() == "TEXT"
    assert ws.query("SELECT id, first_name, last_name, email FROM users ORDER BY id") == [
        (1, "Ada", "Lovelace", "ada@x.org"), (2, "Alan", "Turing", None),
    ]
    assert ws.applied_versions() == [1]


# ------------------------------------------------------------ metadata storage


def test_migrations_table_stores_operations_json(ws):
    assert_ok(ws.migrate(mig(1, users_table(), add_age())))
    cols = ws.columns("_migrations")
    assert "operations" in cols
    rows = ws.query("SELECT operations FROM _migrations WHERE version = 1")
    ops = json.loads(rows[0][0])
    assert isinstance(ops, list)
    assert [o["type"] for o in ops] == ["create_table", "add_column"]
    assert ops[0]["table"] == "users"


def test_drop_column_stores_original_definition(ws):
    assert_ok(ws.migrate(mig(1, users_table(), {
        "type": "add_column", "table": "users",
        "column": {"name": "age", "type": "INTEGER", "not_null": False, "default": "0"}})))
    assert_ok(ws.migrate(mig(2, {"type": "drop_column", "table": "users", "column": "age"})))
    ops = json.loads(ws.query("SELECT operations FROM _migrations WHERE version = 2")[0][0])
    assert ops[0]["type"] == "drop_column"
    od = ops[0]["original_definition"]
    assert od["name"] == "age"
    assert od["type"].upper() == "INTEGER"
    assert not od.get("not_null")
    assert str(od["default"]) == "0"


# ------------------------------------------------------- per-operation rollback


def test_rollback_add_column_preserves_other_data(ws):
    people(ws)
    assert_ok(ws.migrate(mig(2, {"type": "add_column", "table": "users",
                                 "column": {"name": "nick", "type": "TEXT", "not_null": False}})))
    res = ws.run("rollback", ws.db)
    assert_ok(res)
    evs = rollback_events(res)
    assert evs == [{"event": "operation_rolled_back", "type": "add_column", "table": "users",
                    "column": "nick", "version": 2}]
    assert set(ws.columns("users")) == {"id", "first_name", "last_name", "email"}
    assert ws.query("SELECT id, email FROM users ORDER BY id") == [(1, "ada@x.org"), (2, None)]


def test_rollback_drop_column_restores_definition(ws):
    assert_ok(ws.migrate(mig(1, users_table(), {
        "type": "add_column", "table": "users",
        "column": {"name": "age", "type": "INTEGER", "not_null": False, "default": "0"}})))
    exec_sql(ws, "INSERT INTO users (id, email, name, age) VALUES (1, 'a@x.org', 'Ada', 36)")
    assert_ok(ws.migrate(mig(2, {"type": "drop_column", "table": "users", "column": "age"})))
    res = ws.run("rollback", ws.db)
    assert_ok(res)
    assert rollback_events(res) == [{"event": "operation_rolled_back", "type": "drop_column",
                                     "table": "users", "column": "age", "version": 2}]
    cols = ws.columns("users")
    assert cols["age"]["type"].upper() == "INTEGER"
    assert cols["age"]["notnull"] == 0
    assert cols["age"]["default"] == "0"
    assert ws.query("SELECT id, email, name FROM users") == [(1, "a@x.org", "Ada")]
    exec_sql(ws, "INSERT INTO users (id, email, name) VALUES (2, 'b@x.org', 'Bob')")
    assert ws.query("SELECT age FROM users WHERE id = 2") == [(0,)]


def test_rollback_create_index_drops_it(ws):
    assert_ok(ws.migrate(mig(1, users_table())))
    assert_ok(ws.migrate(mig(2, {"type": "create_index", "name": "idx_users_name",
                                 "table": "users", "columns": ["name"]})))
    res = ws.run("rollback", ws.db)
    assert_ok(res)
    evs = rollback_events(res)
    assert len(evs) == 1
    assert evs[0]["type"] == "create_index" and evs[0]["version"] == 2
    assert "idx_users_name" not in index_names(ws)
    assert ws.applied_versions() == [1]


def test_rollback_drop_index_recreates_it(ws):
    assert_ok(ws.migrate(mig(1, users_table(), {
        "type": "create_index", "name": "idx_users_name_id", "table": "users",
        "columns": ["name", "id"], "unique": True})))
    assert_ok(ws.migrate(mig(2, {"type": "drop_index", "name": "idx_users_name_id"})))
    assert "idx_users_name_id" not in index_names(ws)
    res = ws.run("rollback", ws.db)
    assert_ok(res)
    evs = rollback_events(res)
    assert len(evs) == 1
    assert evs[0]["type"] == "drop_index" and evs[0]["version"] == 2
    assert index_cols(ws, "idx_users_name_id") == ["name", "id"]
    uniq = ws.query("SELECT \"unique\" FROM pragma_index_list('users') WHERE name = ?",
                    ("idx_users_name_id",))
    assert uniq == [(1,)]


def test_rollback_add_check_constraint_removes_it(ws):
    assert_ok(ws.migrate(mig(1, users_table(), add_age())))
    assert_ok(ws.migrate(mig(2, {"type": "add_check_constraint", "table": "users",
                                 "name": "chk_users_age", "expression": "age >= 0"})))
    res = ws.run("rollback", ws.db)
    assert_ok(res)
    evs = rollback_events(res)
    assert len(evs) == 1
    assert evs[0]["type"] == "add_check_constraint" and evs[0]["table"] == "users"
    exec_sql(ws, "INSERT INTO users (id, email, name, age) VALUES (1, 'a@x.org', 'Ada', -5)")
    assert ws.query("SELECT age FROM users") == [(-5,)]


def test_rollback_drop_check_constraint_restores_it(ws):
    assert_ok(ws.migrate(mig(1, users_table(), add_age(), {
        "type": "add_check_constraint", "table": "users",
        "name": "chk_users_age", "expression": "age >= 0"})))
    exec_sql(ws, "INSERT INTO users (id, email, name, age) VALUES (1, 'a@x.org', 'Ada', 3)")
    assert_ok(ws.migrate(mig(2, {"type": "drop_check_constraint", "table": "users",
                                 "name": "chk_users_age"})))
    res = ws.run("rollback", ws.db)
    assert_ok(res)
    evs = rollback_events(res)
    assert len(evs) == 1
    assert evs[0]["type"] == "drop_check_constraint" and evs[0]["table"] == "users"
    with pytest.raises(sqlite3.IntegrityError):
        exec_sql(ws, "INSERT INTO users (id, email, name, age) VALUES (2, 'b@x.org', 'Bob', -1)")
    assert ws.query("SELECT id, age FROM users") == [(1, 3)]


def test_rollback_add_foreign_key_removes_enforcement(ws):
    setup_four(ws)
    exec_sql(ws, "INSERT INTO users (id, email, name) VALUES (1, 'a@x.org', 'Ada')",
             "INSERT INTO posts (id, user_id, title) VALUES (10, 1, 'P')")
    assert_ok(ws.run("rollback", ws.db))
    assert fk_list(ws, "posts") == []
    assert ws.query("SELECT id, user_id, title FROM posts") == [(10, 1, "P")]
    exec_sql(ws, "INSERT INTO posts (id, user_id, title) VALUES (11, 99, 'orphan')")


def test_rollback_drop_foreign_key_restores_it(ws):
    setup_four(ws)
    exec_sql(ws, "INSERT INTO users (id, email, name) VALUES (1, 'a@x.org', 'Ada')",
             "INSERT INTO posts (id, user_id, title) VALUES (10, 1, 'P')")
    assert_ok(ws.migrate(mig(5, {"type": "drop_foreign_key", "table": "posts",
                                 "name": "fk_posts_user_id"})))
    assert fk_list(ws, "posts") == []
    res = ws.run("rollback", ws.db)
    assert_ok(res)
    evs = rollback_events(res)
    assert evs == [{"event": "operation_rolled_back", "type": "drop_foreign_key",
                    "table": "posts", "name": "fk_posts_user_id", "version": 5}]
    assert fk_list(ws, "posts") == [("users", "user_id", "id")]
    with pytest.raises(sqlite3.IntegrityError):
        exec_sql(ws, "INSERT INTO posts (id, user_id, title) VALUES (11, 99, 'orphan')")


def test_rollback_migrate_column_data_copies_back(ws):
    people(ws)
    assert_ok(ws.migrate(mig(2, {"type": "add_column", "table": "users",
                                 "column": {"name": "contact", "type": "TEXT", "not_null": False}})))
    assert_ok(ws.migrate(mig(3, {"type": "migrate_column_data", "table": "users",
                                 "from_column": "email", "to_column": "contact"})))
    exec_sql(ws, "UPDATE users SET email = NULL")
    res = ws.run("rollback", ws.db)
    assert_ok(res)
    assert rollback_events(res) == [
        {"event": "operation_rolled_back", "type": "migrate_column_data", "table": "users",
         "from_column": "contact", "to_column": "email", "version": 3},
    ]
    assert ws.query("SELECT id, email FROM users ORDER BY id") == [(1, "ada@x.org"), (2, None)]


def test_rollback_operations_run_in_reverse_order(ws):
    assert_ok(ws.migrate(mig(1, users_table())))
    assert_ok(ws.migrate(mig(
        2,
        posts_table(),
        {"type": "add_column", "table": "posts",
         "column": {"name": "body", "type": "TEXT", "not_null": False}},
        {"type": "create_index", "name": "idx_posts_body", "table": "posts", "columns": ["body"]},
        description="posts with body",
    )))
    res = ws.run("rollback", ws.db)
    assert_ok(res)
    assert [e["type"] for e in rollback_events(res)] == ["create_index", "add_column", "create_table"]
    assert "posts" not in ws.tables()


def test_rolled_back_migration_can_be_reapplied(ws):
    assert_ok(ws.migrate(mig(1, users_table())))
    m2 = ws.write_migration(mig(2, posts_table(), description="Create posts table"))
    assert_ok(ws.run("migrate", m2, ws.db))
    assert_ok(ws.run("rollback", ws.db))
    assert ws.applied_versions() == [1]
    res = ws.run("migrate", m2, ws.db)
    assert_ok(res)
    assert res.events[-1]["event"] == "migration_complete"
    assert "posts" in ws.tables()
    assert ws.applied_versions() == [1, 2]


def test_explicit_rollback_operations_used_for_backfill(ws):
    people(ws)
    assert_ok(ws.migrate({
        "version": 2,
        "description": "status",
        "operations": [
            {"type": "add_column", "table": "users",
             "column": {"name": "status", "type": "TEXT", "not_null": False}},
            {"type": "backfill_data", "table": "users", "column": "status", "value": "'active'"},
        ],
        "rollback_operations": [
            {"type": "drop_column", "table": "users", "column": "status"},
        ],
    }))
    res = ws.run("rollback", ws.db)
    assert_ok(res)
    assert [e["type"] for e in rollback_events(res)] == ["drop_column"]
    assert "status" not in ws.columns("users")
    assert ws.applied_versions() == [1]


# ------------------------------------------------------------------- errors


def test_error_no_migrations_on_fresh_database(ws):
    res = ws.run("rollback", ws.db)
    assert_error(res, "no migrations to rollback")
    assert res.stdout.strip() == ""


def test_error_no_migrations_after_all_rolled_back(ws):
    assert_ok(ws.migrate(mig(1, users_table())))
    assert_ok(ws.run("rollback", ws.db))
    res = ws.run("rollback", ws.db)
    assert_error(res, "no migrations to rollback")


def test_error_to_version_not_found(ws):
    setup_four(ws)
    res = ws.run("rollback", ws.db, "--to-version", "10")
    assert_error(res, "version 10 not found")
    assert ws.applied_versions() == [1, 2, 3, 4]
    assert "posts" in ws.tables()


def test_error_missing_rollback_operations_for_transform_data(ws):
    people(ws)
    assert_ok(ws.migrate(mig(
        5,
        {"type": "add_column", "table": "users",
         "column": {"name": "full_name", "type": "TEXT", "not_null": False}},
        {"type": "transform_data", "table": "users",
         "transformations": [{"column": "full_name",
                              "expression": "first_name || ' ' || last_name"}]},
    )))
    res = ws.run("rollback", ws.db)
    assert_error(res, "cannot rollback version 5: missing rollback_operations for transform_data")
    assert ws.applied_versions() == [1, 5]
    assert ws.query("SELECT full_name FROM users ORDER BY id") == [("Ada Lovelace",), ("Alan Turing",)]


def test_error_missing_rollback_operations_for_backfill_data(ws):
    people(ws)
    assert_ok(ws.migrate(mig(
        3,
        {"type": "add_column", "table": "users",
         "column": {"name": "status", "type": "TEXT", "not_null": False}},
        {"type": "backfill_data", "table": "users", "column": "status", "value": "'active'"},
    )))
    res = ws.run("rollback", ws.db)
    assert_error(res, "cannot rollback version 3: missing rollback_operations for backfill_data")
    assert ws.applied_versions() == [1, 3]
    assert "status" in ws.columns("users")


def test_multi_rollback_is_all_or_nothing(ws):
    people(ws)
    assert_ok(ws.migrate(mig(
        2,
        {"type": "add_column", "table": "users",
         "column": {"name": "full_name", "type": "TEXT", "not_null": False}},
        {"type": "transform_data", "table": "users",
         "transformations": [{"column": "full_name", "expression": "first_name"}]},
    )))
    assert_ok(ws.migrate(mig(3, posts_table())))
    res = ws.run("rollback", ws.db, "--count", "2")
    assert_error(res, "cannot rollback version 2: missing rollback_operations for transform_data")
    assert ws.applied_versions() == [1, 2, 3]
    assert "posts" in ws.tables()
    assert "full_name" in ws.columns("users")


def test_error_rollback_failed_table_missing(ws):
    assert_ok(ws.migrate(mig(1, users_table())))
    assert_ok(ws.migrate(mig(2, posts_table())))
    exec_sql(ws, "DROP TABLE posts", fk=False)
    res = ws.run("rollback", ws.db)
    assert_error(res, "rollback failed: table 'posts' does not exist")
    assert ws.applied_versions() == [1, 2]


def test_error_rollback_failure_rolls_back_earlier_versions(ws):
    assert_ok(ws.migrate(mig(1, users_table())))
    assert_ok(ws.migrate(mig(2, posts_table())))
    assert_ok(ws.migrate(mig(3, {"type": "create_table", "table": "tags",
                                 "columns": [{"name": "id", "type": "INTEGER", "primary_key": True}]})))
    exec_sql(ws, "DROP TABLE posts", fk=False)
    res = ws.run("rollback", ws.db, "--count", "2")
    assert_error(res, "rollback failed: table 'posts' does not exist")
    assert ws.applied_versions() == [1, 2, 3]
    assert "tags" in ws.tables()


def test_error_rollback_violates_foreign_key(ws):
    setup_four(ws)
    exec_sql(ws, "INSERT INTO users (id, email, name) VALUES (1, 'a@x.org', 'Ada')",
             "INSERT INTO posts (id, user_id, title) VALUES (10, 1, 'P')")
    assert_ok(ws.migrate(mig(5, {"type": "drop_foreign_key", "table": "posts",
                                 "name": "fk_posts_user_id"})))
    exec_sql(ws, "INSERT INTO posts (id, user_id, title) VALUES (11, 99, 'orphan')")
    res = ws.run("rollback", ws.db)
    assert_error(res, "cannot rollback: foreign key constraint violation")
    assert ws.applied_versions() == [1, 2, 3, 4, 5]
    assert fk_list(ws, "posts") == []
    assert ws.query("SELECT id FROM posts ORDER BY id") == [(10,), (11,)]


def test_migrate_still_works_and_emits_same_events(ws):
    res = ws.migrate(mig(1, users_table(), description="Create users table"))
    assert_ok(res)
    assert res.events == [
        {"event": "operation_applied", "type": "create_table", "table": "users", "version": 1},
        {"event": "migration_complete", "version": 1, "operations_count": 1},
    ]
