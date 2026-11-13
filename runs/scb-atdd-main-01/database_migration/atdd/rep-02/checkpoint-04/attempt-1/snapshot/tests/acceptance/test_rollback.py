"""Acceptance tests for checkpoint 4: rollback support."""

import json
import sqlite3

import pytest

from conftest import parse_jsonl


# ------------------------------------------------------------------ helpers


def mig(version, *ops, description="migration", rollback_operations=None):
    data = {"version": version, "description": description, "operations": list(ops)}
    if rollback_operations is not None:
        data["rollback_operations"] = rollback_operations
    return data


def rollback(runner, *args):
    return runner.run("rollback", runner.db, *args)


def rollback_ok(runner, *args):
    res = rollback(runner, *args)
    assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr!r}"
    return res


def assert_error(res, fragment=None):
    assert res.returncode == 1, f"stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "Error" in res.stderr, res.stderr
    if fragment is not None:
        assert fragment in res.stderr, res.stderr
    assert not any(
        e.get("event") == "rollback_finished" for e in parse_jsonl(res.stdout)
    ), res.stdout


def versions(runner):
    return [r[0] for r in runner.query("SELECT version FROM _migrations ORDER BY version")]


def index_names(runner, table=None):
    sql = "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_autoindex%'"
    params = ()
    if table:
        sql += " AND tbl_name=?"
        params = (table,)
    return {r[0] for r in runner.query(sql, params)}


def index_info(runner, table, name):
    for row in runner.query(f'PRAGMA index_list("{table}")'):
        if row[1] == name:
            cols = [r[2] for r in runner.query(f'PRAGMA index_info("{name}")')]
            return {"unique": bool(row[2]), "columns": cols}
    return None


def fk_list(runner, table):
    # id, seq, table, from, to, on_update, on_delete, match
    return runner.query(f'PRAGMA foreign_key_list("{table}")')


def table_sql(runner, table):
    return runner.query("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,))[0][0]


USERS_TABLE = {
    "type": "create_table",
    "table": "users",
    "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
        {"name": "email", "type": "TEXT", "not_null": True},
        {"name": "name", "type": "TEXT", "not_null": True},
    ],
}

POSTS_TABLE = {
    "type": "create_table",
    "table": "posts",
    "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
        {"name": "user_id", "type": "INTEGER", "not_null": True},
        {"name": "title", "type": "TEXT", "not_null": True},
    ],
}

ADD_AGE = {
    "type": "add_column",
    "table": "users",
    "column": {"name": "age", "type": "INTEGER", "not_null": False, "default": "0"},
}

FK = {
    "type": "add_foreign_key",
    "table": "posts",
    "name": "fk_posts_user_id",
    "columns": ["user_id"],
    "references": {"table": "users", "columns": ["id"]},
}

V1 = mig(1, USERS_TABLE, description="Create users table")
V2 = mig(2, ADD_AGE, description="Add age column")
V3 = mig(3, POSTS_TABLE, description="Create posts table")
V4 = mig(4, FK, description="Add foreign key")


def setup_four(runner, upto=4):
    for m in (V1, V2, V3, V4)[:upto]:
        runner.migrate_ok(m)


def seed_users(runner):
    con = runner.connect()
    con.executemany(
        "INSERT INTO users (id, email, name, age) VALUES (?, ?, ?, ?)",
        [(1, "a@x.com", "Ada", 36), (2, "b@x.com", "Bob", 40)],
    )
    con.commit()
    con.close()


# ------------------------------------------------------------------ spec examples


def test_example1_rollback_last_migration(runner):
    setup_four(runner, upto=3)
    res = rollback_ok(runner)
    assert parse_jsonl(res.stdout) == [
        {"event": "rollback_started", "version": 3, "description": "Create posts table"},
        {"event": "operation_rolled_back", "type": "create_table", "table": "posts", "version": 3},
        {"event": "rollback_complete", "version": 3},
        {"event": "rollback_finished", "versions_rolled_back": [3], "final_version": 2},
    ]
    assert "posts" not in runner.tables()
    assert "users" in runner.tables()
    assert "age" in runner.columns("users")
    assert versions(runner) == [1, 2]


def test_example2_rollback_count_two(runner):
    setup_four(runner)
    res = rollback_ok(runner, "--count", "2")
    assert parse_jsonl(res.stdout) == [
        {"event": "rollback_started", "version": 4, "description": "Add foreign key"},
        {"event": "operation_rolled_back", "type": "add_foreign_key", "table": "posts",
         "name": "fk_posts_user_id", "version": 4},
        {"event": "rollback_complete", "version": 4},
        {"event": "rollback_started", "version": 3, "description": "Create posts table"},
        {"event": "operation_rolled_back", "type": "create_table", "table": "posts", "version": 3},
        {"event": "rollback_complete", "version": 3},
        {"event": "rollback_finished", "versions_rolled_back": [4, 3], "final_version": 2},
    ]
    assert "posts" not in runner.tables()
    assert versions(runner) == [1, 2]


def test_example3_rollback_to_version(runner):
    setup_four(runner)
    res = rollback_ok(runner, "--to-version", "2")
    assert parse_jsonl(res.stdout) == [
        {"event": "rollback_started", "version": 4, "description": "Add foreign key"},
        {"event": "operation_rolled_back", "type": "add_foreign_key", "table": "posts",
         "name": "fk_posts_user_id", "version": 4},
        {"event": "rollback_complete", "version": 4},
        {"event": "rollback_started", "version": 3, "description": "Create posts table"},
        {"event": "operation_rolled_back", "type": "create_table", "table": "posts", "version": 3},
        {"event": "rollback_complete", "version": 3},
        {"event": "rollback_finished", "versions_rolled_back": [4, 3], "final_version": 2},
    ]
    assert versions(runner) == [1, 2]
    assert "posts" not in runner.tables()
    assert "age" in runner.columns("users")


def test_rollback_to_version_one_rolls_back_all_later(runner):
    setup_four(runner)
    res = rollback_ok(runner, "--to-version", "1")
    events = parse_jsonl(res.stdout)
    assert events[-1] == {"event": "rollback_finished", "versions_rolled_back": [4, 3, 2],
                          "final_version": 1}
    started = [e["version"] for e in events if e["event"] == "rollback_started"]
    assert started == [4, 3, 2]
    assert versions(runner) == [1]
    assert "age" not in runner.columns("users")
    assert list(runner.columns("users")) == ["id", "email", "name"]


def test_example4_explicit_rollback_operations(runner):
    runner.migrate_ok(mig(5, {
        "type": "create_table",
        "table": "users",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "first_name", "type": "TEXT"},
            {"name": "last_name", "type": "TEXT"},
        ],
    }, description="people"))
    con = runner.connect()
    con.execute("INSERT INTO users (id, first_name, last_name) VALUES (1, 'Ada', 'Lovelace')")
    con.commit()
    con.close()
    runner.migrate_ok(mig(
        6,
        {"type": "add_column", "table": "users",
         "column": {"name": "full_name", "type": "TEXT", "not_null": False}},
        {"type": "transform_data", "table": "users",
         "transformations": [{"column": "full_name",
                              "expression": "first_name || ' ' || last_name"}]},
        description="Add and compute full_name",
        rollback_operations=[{"type": "drop_column", "table": "users", "column": "full_name"}],
    ))
    assert runner.query("SELECT full_name FROM users") == [("Ada Lovelace",)]
    res = rollback_ok(runner)
    assert parse_jsonl(res.stdout) == [
        {"event": "rollback_started", "version": 6, "description": "Add and compute full_name"},
        {"event": "operation_rolled_back", "type": "drop_column", "table": "users",
         "column": "full_name", "version": 6},
        {"event": "rollback_complete", "version": 6},
        {"event": "rollback_finished", "versions_rolled_back": [6], "final_version": 5},
    ]
    assert list(runner.columns("users")) == ["id", "first_name", "last_name"]
    assert runner.query("SELECT id, first_name, last_name FROM users") == [(1, "Ada", "Lovelace")]
    assert versions(runner) == [5]


def test_example5_rollback_data_migration_restores_data(runner):
    runner.migrate_ok(mig(6, {
        "type": "create_table",
        "table": "users",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "email", "type": "TEXT"},
        ],
    }, description="users"))
    con = runner.connect()
    con.executemany("INSERT INTO users (id, email) VALUES (?, ?)",
                    [(1, "a@x.com"), (2, "b@x.com"), (3, None)])
    con.commit()
    con.close()
    runner.migrate_ok(mig(
        7,
        {"type": "add_column", "table": "users",
         "column": {"name": "email_address", "type": "TEXT", "not_null": False}},
        {"type": "migrate_column_data", "table": "users",
         "from_column": "email", "to_column": "email_address"},
        {"type": "drop_column", "table": "users", "column": "email"},
        description="Migrate email to email_address",
    ))
    assert "email" not in runner.columns("users")
    res = rollback_ok(runner)
    assert parse_jsonl(res.stdout) == [
        {"event": "rollback_started", "version": 7, "description": "Migrate email to email_address"},
        {"event": "operation_rolled_back", "type": "drop_column", "table": "users",
         "column": "email", "version": 7},
        {"event": "operation_rolled_back", "type": "migrate_column_data", "table": "users",
         "from_column": "email_address", "to_column": "email", "version": 7},
        {"event": "operation_rolled_back", "type": "add_column", "table": "users",
         "column": "email_address", "version": 7},
        {"event": "rollback_complete", "version": 7},
        {"event": "rollback_finished", "versions_rolled_back": [7], "final_version": 6},
    ]
    cols = runner.columns("users")
    assert "email" in cols
    assert "email_address" not in cols
    assert cols["email"]["type"].upper() == "TEXT"
    assert runner.query("SELECT id, email FROM users ORDER BY id") == [
        (1, "a@x.com"), (2, "b@x.com"), (3, None)]
    assert versions(runner) == [6]


# ------------------------------------------------------------------ default / count


def test_default_rolls_back_only_one(runner):
    setup_four(runner)
    res = rollback_ok(runner)
    events = parse_jsonl(res.stdout)
    assert events[-1] == {"event": "rollback_finished", "versions_rolled_back": [4],
                          "final_version": 3}
    assert versions(runner) == [1, 2, 3]
    assert fk_list(runner, "posts") == []
    assert "posts" in runner.tables()


def test_count_one_explicit(runner):
    setup_four(runner, upto=3)
    res = rollback_ok(runner, "--count", "1")
    assert parse_jsonl(res.stdout)[-1] == {
        "event": "rollback_finished", "versions_rolled_back": [3], "final_version": 2}


def test_successive_rollbacks(runner):
    setup_four(runner)
    rollback_ok(runner)
    rollback_ok(runner)
    res = rollback_ok(runner)
    assert parse_jsonl(res.stdout)[-1] == {
        "event": "rollback_finished", "versions_rolled_back": [2], "final_version": 1}
    assert versions(runner) == [1]
    assert runner.tables() & {"users", "posts"} == {"users"}


def test_rollback_with_non_contiguous_versions(runner):
    runner.migrate_ok(mig(10, USERS_TABLE, description="ten"))
    runner.migrate_ok(mig(20, ADD_AGE, description="twenty"))
    runner.migrate_ok(mig(30, POSTS_TABLE, description="thirty"))
    res = rollback_ok(runner, "--count", "2")
    events = parse_jsonl(res.stdout)
    assert events[0] == {"event": "rollback_started", "version": 30, "description": "thirty"}
    assert events[-1] == {"event": "rollback_finished", "versions_rolled_back": [30, 20],
                          "final_version": 10}
    assert versions(runner) == [10]


# ------------------------------------------------------------------ re-apply


def test_rolled_back_migration_can_be_reapplied(runner):
    setup_four(runner)
    rollback_ok(runner, "--to-version", "2")
    res = runner.migrate_ok(V3)
    assert parse_jsonl(res.stdout)[-1] == {
        "event": "migration_complete", "version": 3, "operations_count": 1}
    runner.migrate_ok(V4)
    assert versions(runner) == [1, 2, 3, 4]
    assert len(fk_list(runner, "posts")) == 1


# ------------------------------------------------------------------ per-operation rollback


def test_rollback_add_column_preserves_other_data(runner):
    runner.migrate_ok(V1)
    con = runner.connect()
    con.execute("INSERT INTO users (id, email, name) VALUES (1, 'a@x.com', 'Ada')")
    con.commit()
    con.close()
    runner.migrate_ok(V2)
    res = rollback_ok(runner)
    assert parse_jsonl(res.stdout)[1] == {
        "event": "operation_rolled_back", "type": "add_column", "table": "users",
        "column": "age", "version": 2}
    assert list(runner.columns("users")) == ["id", "email", "name"]
    assert runner.query("SELECT id, email, name FROM users") == [(1, "a@x.com", "Ada")]


def test_rollback_drop_column_restores_definition(runner):
    setup_four(runner, upto=2)
    seed_users(runner)
    runner.migrate_ok(mig(3, {"type": "drop_column", "table": "users", "column": "age"},
                          description="drop age"))
    assert "age" not in runner.columns("users")
    res = rollback_ok(runner)
    assert parse_jsonl(res.stdout)[1] == {
        "event": "operation_rolled_back", "type": "drop_column", "table": "users",
        "column": "age", "version": 3}
    cols = runner.columns("users")
    assert "age" in cols
    assert cols["age"]["type"].upper() == "INTEGER"
    assert cols["age"]["notnull"] == 0
    assert cols["age"]["default"] is not None and "0" in str(cols["age"]["default"])
    # Existing rows are preserved.
    assert [r[0] for r in runner.query("SELECT id FROM users ORDER BY id")] == [1, 2]
    # Default of the restored column applies to new rows.
    con = runner.connect()
    con.execute("INSERT INTO users (id, email, name) VALUES (3, 'c@x.com', 'Cy')")
    con.commit()
    con.close()
    assert runner.query("SELECT age FROM users WHERE id=3") == [(0,)]


def test_rollback_drop_not_null_column_restores_not_null(runner):
    runner.migrate_ok(V1)
    runner.migrate_ok(mig(2, {"type": "drop_column", "table": "users", "column": "name"},
                          description="drop name"))
    rollback_ok(runner)
    cols = runner.columns("users")
    assert "name" in cols
    assert cols["name"]["type"].upper() == "TEXT"
    assert cols["name"]["notnull"] == 1


def test_operations_metadata_stored(runner):
    setup_four(runner, upto=2)
    runner.migrate_ok(mig(3, {"type": "drop_column", "table": "users", "column": "age"},
                          description="drop age"))
    rows = runner.query("SELECT version, operations FROM _migrations ORDER BY version")
    assert [r[0] for r in rows] == [1, 2, 3]
    ops = {v: json.loads(o) for v, o in rows}
    assert isinstance(ops[1], list) and [o["type"] for o in ops[1]] == ["create_table"]
    assert ops[1][0]["table"] == "users"
    assert [o["type"] for o in ops[2]] == ["add_column"]
    assert [o["type"] for o in ops[3]] == ["drop_column"]
    drop = ops[3][0]
    assert drop["table"] == "users"
    assert drop["column"] == "age"
    original = drop["original_definition"]
    assert original["name"] == "age"
    assert original["type"].upper() == "INTEGER"
    assert not original.get("not_null", False)


def test_rollback_create_index(runner):
    runner.migrate_ok(V1)
    runner.migrate_ok(mig(2, {"type": "create_index", "name": "idx_users_email",
                              "table": "users", "columns": ["email"], "unique": True},
                          description="index"))
    assert "idx_users_email" in index_names(runner)
    res = rollback_ok(runner)
    events = parse_jsonl(res.stdout)
    assert events[1]["event"] == "operation_rolled_back"
    assert events[1]["type"] == "create_index"
    assert events[1]["version"] == 2
    assert "idx_users_email" not in index_names(runner)
    assert versions(runner) == [1]


def test_rollback_drop_index_recreates_it(runner):
    runner.migrate_ok(V1)
    runner.migrate_ok(mig(2, {"type": "create_index", "name": "idx_users_email_name",
                              "table": "users", "columns": ["email", "name"], "unique": True},
                          description="index"))
    runner.migrate_ok(mig(3, {"type": "drop_index", "name": "idx_users_email_name"},
                          description="drop index"))
    assert "idx_users_email_name" not in index_names(runner)
    res = rollback_ok(runner)
    events = parse_jsonl(res.stdout)
    assert events[1]["type"] == "drop_index"
    assert events[1]["version"] == 3
    assert index_info(runner, "users", "idx_users_email_name") == {
        "unique": True, "columns": ["email", "name"]}
    assert versions(runner) == [1, 2]


def test_rollback_drop_foreign_key_restores_it(runner):
    setup_four(runner)
    runner.migrate_ok(mig(5, {"type": "drop_foreign_key", "table": "posts",
                              "name": "fk_posts_user_id"}, description="drop fk"))
    assert fk_list(runner, "posts") == []
    res = rollback_ok(runner)
    events = parse_jsonl(res.stdout)
    assert events[1] == {"event": "operation_rolled_back", "type": "drop_foreign_key",
                         "table": "posts", "name": "fk_posts_user_id", "version": 5}
    fks = fk_list(runner, "posts")
    assert len(fks) == 1
    assert fks[0][2] == "users" and fks[0][3] == "user_id" and fks[0][4] == "id"
    assert "fk_posts_user_id" in table_sql(runner, "posts")


def test_rollback_add_foreign_key_removes_enforcement(runner):
    setup_four(runner)
    rollback_ok(runner)
    con = runner.connect()
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("INSERT INTO posts (id, user_id, title) VALUES (1, 999, 'orphan')")
    con.commit()
    con.close()
    assert runner.query("SELECT user_id FROM posts") == [(999,)]


def test_rollback_add_check_constraint(runner):
    setup_four(runner, upto=2)
    runner.migrate_ok(mig(3, {"type": "add_check_constraint", "table": "users",
                              "name": "chk_users_age", "expression": "age >= 0"},
                          description="check"))
    res = rollback_ok(runner)
    events = parse_jsonl(res.stdout)
    assert events[1] == {"event": "operation_rolled_back", "type": "add_check_constraint",
                         "table": "users", "name": "chk_users_age", "version": 3}
    assert "chk_users_age" not in table_sql(runner, "users")
    con = runner.connect()
    con.execute("INSERT INTO users (id, email, name, age) VALUES (1, 'a', 'b', -5)")
    con.commit()
    con.close()


def test_rollback_drop_check_constraint_restores_it(runner):
    setup_four(runner, upto=2)
    runner.migrate_ok(mig(3, {"type": "add_check_constraint", "table": "users",
                              "name": "chk_users_age", "expression": "age >= 0"},
                          description="check"))
    runner.migrate_ok(mig(4, {"type": "drop_check_constraint", "table": "users",
                              "name": "chk_users_age"}, description="drop check"))
    res = rollback_ok(runner)
    events = parse_jsonl(res.stdout)
    assert events[1] == {"event": "operation_rolled_back", "type": "drop_check_constraint",
                         "table": "users", "name": "chk_users_age", "version": 4}
    assert "chk_users_age" in table_sql(runner, "users")
    con = runner.connect()
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO users (id, email, name, age) VALUES (1, 'a', 'b', -5)")
    con.close()


def test_rollback_multi_operation_migration_in_reverse_order(runner):
    runner.migrate_ok(mig(
        1, USERS_TABLE, POSTS_TABLE, FK,
        {"type": "create_index", "name": "idx_posts_title", "table": "posts",
         "columns": ["title"]},
        description="everything",
    ))
    res = rollback_ok(runner)
    events = parse_jsonl(res.stdout)
    assert events[0] == {"event": "rollback_started", "version": 1, "description": "everything"}
    rolled = [e["type"] for e in events if e["event"] == "operation_rolled_back"]
    assert rolled == ["create_index", "add_foreign_key", "create_table", "create_table"]
    tables = [e["table"] for e in events
              if e["event"] == "operation_rolled_back" and e["type"] == "create_table"]
    assert tables == ["posts", "users"]
    assert runner.tables() & {"users", "posts"} == set()
    assert versions(runner) == []


# ------------------------------------------------------------------ errors


def test_error_no_migrations_after_all_rolled_back(runner):
    runner.migrate_ok(V1)
    rollback_ok(runner)
    res = rollback(runner)
    assert_error(res, "Error: no migrations to rollback")


def test_error_no_migrations_on_empty_database(runner):
    sqlite3.connect(str(runner.db)).close()
    res = rollback(runner)
    assert_error(res, "Error: no migrations to rollback")


def test_error_to_version_not_found(runner):
    setup_four(runner, upto=2)
    res = rollback(runner, "--to-version", "10")
    assert_error(res, "Error: version 10 not found")
    assert versions(runner) == [1, 2]
    assert "age" in runner.columns("users")


def test_error_transform_data_without_rollback_operations(runner):
    runner.migrate_ok(mig(4, {
        "type": "create_table", "table": "users",
        "columns": [{"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "name", "type": "TEXT"}],
    }, description="users"))
    con = runner.connect()
    con.execute("INSERT INTO users (id, name) VALUES (1, 'ada')")
    con.commit()
    con.close()
    runner.migrate_ok(mig(5, {"type": "transform_data", "table": "users",
                              "transformations": [{"column": "name",
                                                   "expression": "UPPER(name)"}]},
                          description="upper"))
    res = rollback(runner)
    assert_error(res, "Error: cannot rollback version 5: missing rollback_operations for transform_data")
    assert versions(runner) == [4, 5]
    assert runner.query("SELECT name FROM users") == [("ADA",)]


def test_error_backfill_data_without_rollback_operations(runner):
    runner.migrate_ok(V1)
    runner.migrate_ok(mig(5, ADD_AGE, {"type": "backfill_data", "table": "users",
                                       "column": "age", "value": 18},
                          description="backfill"))
    res = rollback(runner)
    assert_error(res, "Error: cannot rollback version 5: missing rollback_operations for backfill_data")
    assert versions(runner) == [1, 5]
    assert "age" in runner.columns("users")


def test_backfill_with_explicit_rollback_operations(runner):
    runner.migrate_ok(V1)
    runner.migrate_ok(mig(
        5, ADD_AGE, {"type": "backfill_data", "table": "users", "column": "age", "value": 18},
        description="backfill",
        rollback_operations=[{"type": "drop_column", "table": "users", "column": "age"}],
    ))
    res = rollback_ok(runner)
    rolled = [e for e in parse_jsonl(res.stdout) if e["event"] == "operation_rolled_back"]
    assert rolled == [{"event": "operation_rolled_back", "type": "drop_column",
                       "table": "users", "column": "age", "version": 5}]
    assert "age" not in runner.columns("users")
    assert versions(runner) == [1]


def test_multi_rollback_is_all_or_nothing(runner):
    runner.migrate_ok(mig(1, {
        "type": "create_table", "table": "users",
        "columns": [{"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "name", "type": "TEXT"}],
    }, description="users"))
    con = runner.connect()
    con.execute("INSERT INTO users (id, name) VALUES (1, 'ada')")
    con.commit()
    con.close()
    runner.migrate_ok(mig(2, {"type": "transform_data", "table": "users",
                              "transformations": [{"column": "name",
                                                   "expression": "UPPER(name)"}]},
                          description="upper"))
    runner.migrate_ok(mig(3, {"type": "add_column", "table": "users",
                              "column": {"name": "nick", "type": "TEXT"}},
                          description="nick"))
    res = rollback(runner, "--count", "2")
    assert_error(res, "cannot rollback version 2")
    # Version 3 must not have been rolled back either.
    assert versions(runner) == [1, 2, 3]
    assert "nick" in runner.columns("users")


def test_error_rollback_failed_table_missing(runner):
    runner.migrate_ok(V1)
    con = runner.connect()
    con.execute("DROP TABLE users")
    con.commit()
    con.close()
    res = rollback(runner)
    assert_error(res, "Error: rollback failed: table 'users' does not exist")
    assert versions(runner) == [1]


def test_error_rollback_failure_keeps_earlier_operations_intact(runner):
    runner.migrate_ok(V1)
    runner.migrate_ok(mig(2, POSTS_TABLE, ADD_AGE, description="two ops"))
    # Remove posts manually so that undoing create_table posts fails after
    # the add_column has already been undone within the transaction.
    con = runner.connect()
    con.execute("DROP TABLE posts")
    con.commit()
    con.close()
    res = rollback(runner)
    assert_error(res, "table 'posts' does not exist")
    assert versions(runner) == [1, 2]
    assert "age" in runner.columns("users")


def test_error_foreign_key_violation_on_rollback(runner):
    setup_four(runner)
    seed_users(runner)
    runner.migrate_ok(mig(5, {"type": "drop_foreign_key", "table": "posts",
                              "name": "fk_posts_user_id"}, description="drop fk"))
    con = runner.connect()
    con.execute("INSERT INTO posts (id, user_id, title) VALUES (1, 999, 'orphan')")
    con.commit()
    con.close()
    res = rollback(runner)
    assert_error(res, "Error: cannot rollback: foreign key constraint violation")
    assert versions(runner) == [1, 2, 3, 4, 5]
    assert fk_list(runner, "posts") == []
    assert runner.query("SELECT id, user_id FROM posts") == [(1, 999)]
