"""Acceptance tests for checkpoint 4: rollback support."""
import json
import sqlite3

import pytest


def mig(version, ops, description="desc", rollback=None):
    m = {"version": version, "description": description, "operations": ops}
    if rollback is not None:
        m["rollback_operations"] = rollback
    return m


def ok(runner, migration):
    r = runner.migrate(migration)
    assert r.returncode == 0, (r.stdout, r.stderr)
    return r


def rollback(runner, *args):
    return runner.run_args("rollback", runner.db, *args)


def rb_ok(runner, *args):
    r = rollback(runner, *args)
    assert r.returncode == 0, (r.stdout, r.stderr)
    return runner.events(r)


def assert_error(result, *fragments):
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "Error:" in result.stderr
    low = result.stderr.lower()
    for f in fragments:
        assert f.lower() in low, result.stderr
    assert not any('"rollback_finished"' in l for l in result.stdout.splitlines())


def sql(runner, statement, params=()):
    con = runner.connect()
    try:
        rows = con.execute(statement, params).fetchall()
        con.commit()
        return rows
    finally:
        con.close()


def versions(runner):
    return [v for v, _ in runner.migrations()]


def colnames(runner, table):
    return [c[1] for c in runner.columns(table)]


def index_names(runner):
    return {r[0] for r in sql(runner, "SELECT name FROM sqlite_master WHERE type='index' "
                                      "AND sql IS NOT NULL")}


USERS = mig(1, [{
    "type": "create_table", "table": "users",
    "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
        {"name": "email", "type": "TEXT"},
        {"name": "name", "type": "TEXT", "not_null": True},
    ],
}], "Create users table")

ADD_AGE = mig(2, [{
    "type": "add_column", "table": "users",
    "column": {"name": "age", "type": "INTEGER", "not_null": False, "default": "0"},
}], "Add age column")

POSTS = mig(3, [{
    "type": "create_table", "table": "posts",
    "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
        {"name": "user_id", "type": "INTEGER", "not_null": True},
        {"name": "title", "type": "TEXT", "not_null": True},
    ],
}], "Create posts table")

FK_OP = {
    "type": "add_foreign_key", "table": "posts", "name": "fk_posts_user_id",
    "columns": ["user_id"], "references": {"table": "users", "columns": ["id"]},
    "on_delete": "CASCADE",
}
FK = mig(4, [FK_OP], "Add foreign key")


def setup_four(runner):
    for m in (USERS, ADD_AGE, POSTS, FK):
        ok(runner, m)


# ------------------------------------------------------------ spec examples

def test_rollback_last_migration_default(runner):
    for m in (USERS, ADD_AGE, POSTS):
        ok(runner, m)
    events = rb_ok(runner)
    assert events == [
        {"event": "rollback_started", "version": 3, "description": "Create posts table"},
        {"event": "operation_rolled_back", "type": "create_table", "table": "posts", "version": 3},
        {"event": "rollback_complete", "version": 3},
        {"event": "rollback_finished", "versions_rolled_back": [3], "final_version": 2},
    ]
    assert "posts" not in runner.tables()
    assert "age" in colnames(runner, "users")
    assert versions(runner) == [1, 2]


EXPECTED_4_3 = [
    {"event": "rollback_started", "version": 4, "description": "Add foreign key"},
    {"event": "operation_rolled_back", "type": "add_foreign_key", "table": "posts",
     "name": "fk_posts_user_id", "version": 4},
    {"event": "rollback_complete", "version": 4},
    {"event": "rollback_started", "version": 3, "description": "Create posts table"},
    {"event": "operation_rolled_back", "type": "create_table", "table": "posts", "version": 3},
    {"event": "rollback_complete", "version": 3},
    {"event": "rollback_finished", "versions_rolled_back": [4, 3], "final_version": 2},
]


def test_rollback_count(runner):
    setup_four(runner)
    assert rb_ok(runner, "--count", "2") == EXPECTED_4_3
    assert "posts" not in runner.tables()
    assert "users" in runner.tables()
    assert versions(runner) == [1, 2]


def test_rollback_to_version_exclusive(runner):
    setup_four(runner)
    assert rb_ok(runner, "--to-version", "2") == EXPECTED_4_3
    assert "posts" not in runner.tables()
    assert "age" in colnames(runner, "users")
    assert versions(runner) == [1, 2]


def test_rollback_count_one_explicit(runner):
    setup_four(runner)
    events = rb_ok(runner, "--count", "1")
    assert events[-1] == {"event": "rollback_finished", "versions_rolled_back": [4],
                          "final_version": 3}
    assert sql(runner, "PRAGMA foreign_key_list(posts)") == []
    assert "posts" in runner.tables()
    assert versions(runner) == [1, 2, 3]


def test_explicit_rollback_operations_used(runner):
    ok(runner, mig(1, [{
        "type": "create_table", "table": "users",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "first_name", "type": "TEXT"},
            {"name": "last_name", "type": "TEXT"},
        ],
    }], "Create users"))
    sql(runner, "INSERT INTO users VALUES (1, 'Ann', 'Lee')")
    ok(runner, mig(6, [
        {"type": "add_column", "table": "users",
         "column": {"name": "full_name", "type": "TEXT", "not_null": False}},
        {"type": "transform_data", "table": "users",
         "transformations": [{"column": "full_name",
                              "expression": "first_name || ' ' || last_name"}]},
    ], "Add and compute full_name",
        rollback=[{"type": "drop_column", "table": "users", "column": "full_name"}]))
    assert sql(runner, "SELECT full_name FROM users") == [("Ann Lee",)]
    events = rb_ok(runner)
    assert events == [
        {"event": "rollback_started", "version": 6, "description": "Add and compute full_name"},
        {"event": "operation_rolled_back", "type": "drop_column", "table": "users",
         "column": "full_name", "version": 6},
        {"event": "rollback_complete", "version": 6},
        {"event": "rollback_finished", "versions_rolled_back": [6], "final_version": 1},
    ]
    assert colnames(runner, "users") == ["id", "first_name", "last_name"]
    assert sql(runner, "SELECT id, first_name, last_name FROM users") == [(1, "Ann", "Lee")]
    assert versions(runner) == [1]


def test_rollback_column_data_migration(runner):
    ok(runner, USERS)
    sql(runner, "INSERT INTO users (id, email, name) VALUES (1, 'a@x', 'Ann'), (2, 'b@x', 'Bob')")
    ok(runner, mig(7, [
        {"type": "add_column", "table": "users",
         "column": {"name": "email_address", "type": "TEXT", "not_null": False}},
        {"type": "migrate_column_data", "table": "users",
         "from_column": "email", "to_column": "email_address"},
        {"type": "drop_column", "table": "users", "column": "email"},
    ], "Migrate email to email_address"))
    assert "email" not in colnames(runner, "users")
    events = rb_ok(runner)
    assert events == [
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
    cols = colnames(runner, "users")
    assert "email" in cols and "email_address" not in cols
    assert sql(runner, "SELECT id, email, name FROM users ORDER BY id") == [
        (1, "a@x", "Ann"), (2, "b@x", "Bob")]
    assert versions(runner) == [1]


# ------------------------------------------------------------ per-operation rollback

def test_rollback_add_column_drops_it_and_keeps_data(runner):
    ok(runner, USERS)
    sql(runner, "INSERT INTO users (id, email, name) VALUES (1, 'a@x', 'Ann')")
    ok(runner, ADD_AGE)
    events = rb_ok(runner)
    assert events[1] == {"event": "operation_rolled_back", "type": "add_column",
                         "table": "users", "column": "age", "version": 2}
    assert colnames(runner, "users") == ["id", "email", "name"]
    assert sql(runner, "SELECT id, email, name FROM users") == [(1, "a@x", "Ann")]


def test_rollback_drop_column_restores_definition(runner):
    ok(runner, USERS)
    ok(runner, ADD_AGE)
    sql(runner, "INSERT INTO users (id, email, name, age) VALUES (1, 'a@x', 'Ann', 5)")
    ok(runner, mig(3, [{"type": "drop_column", "table": "users", "column": "age"}], "Drop age"))
    assert "age" not in colnames(runner, "users")
    events = rb_ok(runner)
    assert events[1] == {"event": "operation_rolled_back", "type": "drop_column",
                         "table": "users", "column": "age", "version": 3}
    info = {c[1]: c for c in runner.columns("users")}
    assert "age" in info
    assert info["age"][2].upper() == "INTEGER"
    assert info["age"][3] == 0  # nullable
    assert str(info["age"][4]).strip("'\"") == "0"
    # Existing rows still there; new rows get the restored default.
    sql(runner, "INSERT INTO users (id, email, name) VALUES (2, 'b@x', 'Bob')")
    assert sql(runner, "SELECT age FROM users WHERE id=2") == [(0,)]
    assert sql(runner, "SELECT id, email, name FROM users ORDER BY id") == [
        (1, "a@x", "Ann"), (2, "b@x", "Bob")]
    assert versions(runner) == [1, 2]


def test_operations_metadata_stored(runner):
    ok(runner, USERS)
    ok(runner, ADD_AGE)
    ok(runner, mig(3, [{"type": "drop_column", "table": "users", "column": "age"}], "Drop age"))
    rows = dict(sql(runner, "SELECT version, operations FROM _migrations"))
    ops1 = json.loads(rows[1])
    assert isinstance(ops1, list) and len(ops1) == 1
    assert ops1[0]["type"] == "create_table" and ops1[0]["table"] == "users"
    ops3 = json.loads(rows[3])
    assert len(ops3) == 1 and ops3[0]["type"] == "drop_column"
    orig = ops3[0]["original_definition"]
    assert orig["name"] == "age"
    assert orig["type"].upper() == "INTEGER"
    assert not orig.get("not_null", False)
    assert str(orig.get("default")).strip("'\"") == "0"


def test_rollback_drop_foreign_key_restores_it(runner):
    setup_four(runner)
    ok(runner, mig(5, [{"type": "drop_foreign_key", "table": "posts",
                        "name": "fk_posts_user_id"}], "Drop fk"))
    assert sql(runner, "PRAGMA foreign_key_list(posts)") == []
    events = rb_ok(runner)
    assert events[1] == {"event": "operation_rolled_back", "type": "drop_foreign_key",
                         "table": "posts", "name": "fk_posts_user_id", "version": 5}
    fks = sql(runner, "PRAGMA foreign_key_list(posts)")
    assert len(fks) == 1
    assert fks[0][2] == "users" and fks[0][3] == "user_id" and fks[0][4] == "id"
    assert fks[0][6].upper() == "CASCADE"
    assert versions(runner) == [1, 2, 3, 4]


def test_rollback_create_index_drops_it(runner):
    ok(runner, USERS)
    ok(runner, mig(2, [{"type": "create_index", "table": "users", "name": "idx_users_email",
                        "columns": ["email"], "unique": True}], "Index"))
    assert "idx_users_email" in index_names(runner)
    events = rb_ok(runner)
    ev = events[1]
    assert ev["event"] == "operation_rolled_back" and ev["type"] == "create_index"
    assert ev["version"] == 2 and ev.get("name") == "idx_users_email"
    assert "idx_users_email" not in index_names(runner)
    assert versions(runner) == [1]


def test_rollback_drop_index_recreates_it(runner):
    ok(runner, USERS)
    ok(runner, mig(2, [{"type": "create_index", "table": "users", "name": "idx_users_email",
                        "columns": ["email"], "unique": True}], "Index"))
    ok(runner, mig(3, [{"type": "drop_index", "name": "idx_users_email"}], "Drop index"))
    assert "idx_users_email" not in index_names(runner)
    events = rb_ok(runner)
    ev = events[1]
    assert ev["event"] == "operation_rolled_back" and ev["type"] == "drop_index"
    assert ev["version"] == 3 and ev.get("name") == "idx_users_email"
    assert "idx_users_email" in index_names(runner)
    idx = {r[1]: r for r in sql(runner, "PRAGMA index_list(users)")}
    assert idx["idx_users_email"][2] == 1  # unique restored
    assert [r[2] for r in sql(runner, "PRAGMA index_info(idx_users_email)")] == ["email"]
    assert versions(runner) == [1, 2]


def test_rollback_add_check_constraint_drops_it(runner):
    ok(runner, USERS)
    ok(runner, ADD_AGE)
    ok(runner, mig(3, [{"type": "add_check_constraint", "table": "users",
                        "name": "chk_age", "expression": "age >= 0"}], "Check"))
    with pytest.raises(sqlite3.IntegrityError):
        sql(runner, "INSERT INTO users (email, name, age) VALUES ('a', 'A', -1)")
    events = rb_ok(runner)
    assert events[1] == {"event": "operation_rolled_back", "type": "add_check_constraint",
                         "table": "users", "name": "chk_age", "version": 3}
    sql(runner, "INSERT INTO users (email, name, age) VALUES ('a', 'A', -1)")
    assert sql(runner, "SELECT age FROM users") == [(-1,)]


def test_rollback_drop_check_constraint_restores_it(runner):
    ok(runner, USERS)
    ok(runner, ADD_AGE)
    ok(runner, mig(3, [{"type": "add_check_constraint", "table": "users",
                        "name": "chk_age", "expression": "age >= 0"}], "Check"))
    sql(runner, "INSERT INTO users (id, email, name, age) VALUES (1, 'a', 'A', 3)")
    ok(runner, mig(4, [{"type": "drop_check_constraint", "table": "users",
                        "name": "chk_age"}], "Drop check"))
    sql(runner, "INSERT INTO users (id, email, name, age) VALUES (2, 'b', 'B', 4)")
    events = rb_ok(runner)
    assert events[1] == {"event": "operation_rolled_back", "type": "drop_check_constraint",
                         "table": "users", "name": "chk_age", "version": 4}
    with pytest.raises(sqlite3.IntegrityError):
        sql(runner, "INSERT INTO users (email, name, age) VALUES ('c', 'C', -1)")
    assert sql(runner, "SELECT id, age FROM users ORDER BY id") == [(1, 3), (2, 4)]
    assert versions(runner) == [1, 2, 3]


def test_operations_rolled_back_in_reverse_order(runner):
    ok(runner, USERS)
    ok(runner, mig(2, [
        {"type": "add_column", "table": "users",
         "column": {"name": "age", "type": "INTEGER"}},
        {"type": "create_index", "table": "users", "name": "idx_age", "columns": ["age"]},
        {"type": "add_check_constraint", "table": "users", "name": "chk_age",
         "expression": "age >= 0"},
    ], "Multi"))
    events = rb_ok(runner)
    types = [e["type"] for e in events if e["event"] == "operation_rolled_back"]
    assert types == ["add_check_constraint", "create_index", "add_column"]
    assert colnames(runner, "users") == ["id", "email", "name"]
    assert "idx_age" not in index_names(runner)


def test_rolled_back_migration_can_be_reapplied(runner):
    for m in (USERS, ADD_AGE, POSTS):
        ok(runner, m)
    rb_ok(runner)
    r = ok(runner, POSTS)
    assert any(e.get("event") == "migration_complete" for e in runner.events(r))
    assert "posts" in runner.tables()
    assert versions(runner) == [1, 2, 3]


def test_rollback_preserves_other_tables_data(runner):
    setup_four(runner)
    sql(runner, "INSERT INTO users (id, email, name) VALUES (1, 'a@x', 'Ann')")
    sql(runner, "INSERT INTO posts (id, user_id, title) VALUES (1, 1, 'p1')")
    rb_ok(runner)  # drops fk on posts
    assert sql(runner, "SELECT id, user_id, title FROM posts") == [(1, 1, "p1")]
    assert sql(runner, "SELECT id, email, name FROM users") == [(1, "a@x", "Ann")]


# ------------------------------------------------------------ errors

def test_error_no_migrations(runner):
    r = rollback(runner)
    assert_error(r, "no migrations to rollback")


def test_error_no_migrations_after_everything_rolled_back(runner):
    ok(runner, USERS)
    rb_ok(runner)
    assert versions(runner) == []
    assert "users" not in runner.tables()
    assert_error(rollback(runner), "no migrations to rollback")


def test_error_version_not_found(runner):
    for m in (USERS, ADD_AGE, POSTS):
        ok(runner, m)
    r = rollback(runner, "--to-version", "10")
    assert_error(r, "version 10 not found")
    assert versions(runner) == [1, 2, 3]
    assert "posts" in runner.tables()


def test_error_missing_rollback_operations(runner):
    ok(runner, USERS)
    ok(runner, mig(5, [
        {"type": "add_column", "table": "users",
         "column": {"name": "full_name", "type": "TEXT", "not_null": False}},
        {"type": "transform_data", "table": "users",
         "transformations": [{"column": "full_name", "expression": "name || '!'"}]},
    ], "Add computed column"))
    r = rollback(runner)
    assert_error(r, "cannot rollback version 5: missing rollback_operations for transform_data")
    assert "full_name" in colnames(runner, "users")
    assert versions(runner) == [1, 5]


def test_error_missing_rollback_operations_backfill(runner):
    ok(runner, USERS)
    ok(runner, ADD_AGE)
    ok(runner, mig(3, [{"type": "backfill_data", "table": "users", "column": "age",
                        "value": 7}], "Backfill"))
    r = rollback(runner)
    assert_error(r, "cannot rollback version 3: missing rollback_operations for backfill_data")
    assert versions(runner) == [1, 2, 3]


def test_multi_rollback_is_all_or_nothing(runner):
    ok(runner, USERS)
    ok(runner, mig(2, [
        {"type": "add_column", "table": "users",
         "column": {"name": "full_name", "type": "TEXT"}},
        {"type": "transform_data", "table": "users",
         "transformations": [{"column": "full_name", "expression": "name"}]},
    ], "Transform"))
    ok(runner, POSTS)
    r = rollback(runner, "--count", "2")
    assert_error(r, "cannot rollback version 2", "transform_data")
    assert "posts" in runner.tables()
    assert "full_name" in colnames(runner, "users")
    assert versions(runner) == [1, 2, 3]


def test_error_rollback_violates_foreign_key(runner):
    setup_four(runner)
    ok(runner, mig(5, [{"type": "drop_foreign_key", "table": "posts",
                        "name": "fk_posts_user_id"}], "Drop fk"))
    # Orphan row that would violate the re-added foreign key.
    sql(runner, "INSERT INTO posts (id, user_id, title) VALUES (1, 99, 'orphan')")
    r = rollback(runner)
    assert_error(r, "cannot rollback", "foreign key")
    assert sql(runner, "PRAGMA foreign_key_list(posts)") == []
    assert sql(runner, "SELECT id, user_id FROM posts") == [(1, 99)]
    assert versions(runner) == [1, 2, 3, 4, 5]


def test_error_rollback_target_table_missing(runner):
    for m in (USERS, ADD_AGE, POSTS):
        ok(runner, m)
    sql(runner, "DROP TABLE posts")
    r = rollback(runner)
    assert_error(r, "rollback failed", "table 'posts' does not exist")
    assert versions(runner) == [1, 2, 3]


def test_failed_explicit_rollback_is_transactional(runner):
    ok(runner, USERS)
    ok(runner, mig(2, [
        {"type": "add_column", "table": "users",
         "column": {"name": "nick", "type": "TEXT"}},
        {"type": "transform_data", "table": "users",
         "transformations": [{"column": "nick", "expression": "name"}]},
    ], "Nick", rollback=[
        {"type": "drop_column", "table": "users", "column": "nick"},
        {"type": "drop_column", "table": "nonexistent", "column": "x"},
    ]))
    r = rollback(runner)
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Error:" in r.stderr
    assert "nick" in colnames(runner, "users")
    assert versions(runner) == [1, 2]
