"""Acceptance tests for Checkpoint 4: rollback support."""

import json
import sqlite3

import pytest

from conftest import execute, query, run_tool, table_info, tables


def mig(version, *ops, description=None, rollback_operations=None):
    data = {"version": version, "description": description or f"migration {version}",
            "operations": list(ops)}
    if rollback_operations is not None:
        data["rollback_operations"] = rollback_operations
    return data


def col_names(db, table):
    return [r[1] for r in table_info(db, table)]


def versions(db):
    return [r[0] for r in query(db, "SELECT version FROM _migrations ORDER BY version")]


def indexes(db):
    return {r[0] for r in query(db, "SELECT name FROM sqlite_master WHERE type='index' "
                                    "AND name NOT LIKE 'sqlite_%'")}


def fk_list(db, table):
    return query(db, f'PRAGMA foreign_key_list("{table}")')


def rollback(workdir, *args, db="app.db"):
    return run_tool(["rollback", workdir / db, *args], workdir)


def assert_ok(r):
    assert r.returncode == 0, (r.stdout, r.stderr)
    return r.events


def assert_error(r, *substrings):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Error:" in r.stderr
    low = r.stderr.lower()
    for s in substrings:
        assert s.lower() in low, r.stderr


def apply_all(migrate, *migrations):
    for m in migrations:
        r = migrate(m)
        assert r.returncode == 0, (m, r.stdout, r.stderr)


USERS_V1 = mig(1, {
    "type": "create_table",
    "table": "users",
    "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
        {"name": "first_name", "type": "TEXT"},
        {"name": "last_name", "type": "TEXT"},
        {"name": "email", "type": "TEXT"},
    ],
}, description="Create users table")

AGE_V2 = mig(2, {"type": "add_column", "table": "users",
                 "column": {"name": "age", "type": "INTEGER", "not_null": False}},
             description="Add age column")

POSTS_V3 = mig(3, {
    "type": "create_table",
    "table": "posts",
    "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
        {"name": "user_id", "type": "INTEGER"},
        {"name": "title", "type": "TEXT"},
    ],
}, description="Create posts table")

FK_V4 = mig(4, {"type": "add_foreign_key", "table": "posts", "name": "fk_posts_user_id",
                "columns": ["user_id"], "references": {"table": "users", "columns": ["id"]}},
            description="Add foreign key")


@pytest.fixture
def db(workdir):
    return workdir / "app.db"


@pytest.fixture
def four(migrate, db):
    apply_all(migrate, USERS_V1, AGE_V2, POSTS_V3, FK_V4)
    execute(db, "INSERT INTO users (first_name, last_name, email, age) VALUES "
                "('Ada', 'Lovelace', 'ada@x', 36)")
    execute(db, "INSERT INTO posts (user_id, title) VALUES (1, 'Hello')")
    return db


# ------------------------------------------------------------------ spec examples


def test_example1_rollback_last_migration(migrate, workdir, db):
    apply_all(migrate, USERS_V1, AGE_V2, POSTS_V3)
    events = assert_ok(rollback(workdir))
    assert events == [
        {"event": "rollback_started", "version": 3, "description": "Create posts table"},
        {"event": "operation_rolled_back", "type": "create_table", "table": "posts",
         "version": 3},
        {"event": "rollback_complete", "version": 3},
        {"event": "rollback_finished", "versions_rolled_back": [3], "final_version": 2},
    ]
    assert "posts" not in tables(db)
    assert "users" in tables(db)
    assert "age" in col_names(db, "users")
    assert versions(db) == [1, 2]


def test_example2_rollback_count_two(four, workdir):
    events = assert_ok(rollback(workdir, "--count", "2"))
    assert events == [
        {"event": "rollback_started", "version": 4, "description": "Add foreign key"},
        {"event": "operation_rolled_back", "type": "add_foreign_key", "table": "posts",
         "name": "fk_posts_user_id", "version": 4},
        {"event": "rollback_complete", "version": 4},
        {"event": "rollback_started", "version": 3, "description": "Create posts table"},
        {"event": "operation_rolled_back", "type": "create_table", "table": "posts",
         "version": 3},
        {"event": "rollback_complete", "version": 3},
        {"event": "rollback_finished", "versions_rolled_back": [4, 3], "final_version": 2},
    ]
    assert "posts" not in tables(four)
    assert versions(four) == [1, 2]
    assert query(four, "SELECT first_name, age FROM users") == [("Ada", 36)]


def test_example3_rollback_to_version(four, workdir):
    events = assert_ok(rollback(workdir, "--to-version", "2"))
    assert [e["event"] for e in events] == [
        "rollback_started", "operation_rolled_back", "rollback_complete",
        "rollback_started", "operation_rolled_back", "rollback_complete",
        "rollback_finished",
    ]
    assert events[-1] == {"event": "rollback_finished", "versions_rolled_back": [4, 3],
                          "final_version": 2}
    assert versions(four) == [1, 2]
    assert "posts" not in tables(four)
    assert "age" in col_names(four, "users")


def test_rollback_to_version_one_keeps_version_one(four, workdir):
    events = assert_ok(rollback(workdir, "--to-version", "1"))
    assert events[-1] == {"event": "rollback_finished", "versions_rolled_back": [4, 3, 2],
                          "final_version": 1}
    assert versions(four) == [1]
    assert col_names(four, "users") == ["id", "first_name", "last_name", "email"]
    assert query(four, "SELECT first_name, email FROM users") == [("Ada", "ada@x")]


def test_rollback_add_foreign_key_removes_fk_only(four, workdir):
    assert fk_list(four, "posts")
    assert_ok(rollback(workdir))
    assert fk_list(four, "posts") == []
    assert query(four, "SELECT user_id, title FROM posts") == [(1, "Hello")]
    assert versions(four) == [1, 2, 3]


def test_example4_explicit_rollback_operations(migrate, workdir, db):
    apply_all(migrate, USERS_V1)
    execute(db, "INSERT INTO users (first_name, last_name) VALUES ('Ada', 'Lovelace')")
    m = mig(2,
            {"type": "add_column", "table": "users",
             "column": {"name": "full_name", "type": "TEXT", "not_null": False}},
            {"type": "transform_data", "table": "users",
             "transformations": [{"column": "full_name",
                                  "expression": "first_name || ' ' || last_name"}]},
            description="Add and compute full_name",
            rollback_operations=[{"type": "drop_column", "table": "users",
                                  "column": "full_name"}])
    apply_all(migrate, m)
    assert query(db, "SELECT full_name FROM users") == [("Ada Lovelace",)]
    events = assert_ok(rollback(workdir))
    assert events == [
        {"event": "rollback_started", "version": 2, "description": "Add and compute full_name"},
        {"event": "operation_rolled_back", "type": "drop_column", "table": "users",
         "column": "full_name", "version": 2},
        {"event": "rollback_complete", "version": 2},
        {"event": "rollback_finished", "versions_rolled_back": [2], "final_version": 1},
    ]
    assert "full_name" not in col_names(db, "users")
    assert versions(db) == [1]


def test_explicit_rollback_operations_executed_in_listed_order(migrate, workdir, db):
    apply_all(migrate, USERS_V1)
    m = mig(2,
            {"type": "add_column", "table": "users",
             "column": {"name": "a", "type": "TEXT", "not_null": False}},
            {"type": "add_column", "table": "users",
             "column": {"name": "b", "type": "TEXT", "not_null": False}},
            {"type": "backfill_data", "table": "users", "column": "a", "value": "'x'"},
            rollback_operations=[
                {"type": "drop_column", "table": "users", "column": "a"},
                {"type": "drop_column", "table": "users", "column": "b"},
            ])
    apply_all(migrate, m)
    events = assert_ok(rollback(workdir))
    rolled = [e for e in events if e["event"] == "operation_rolled_back"]
    assert [e["column"] for e in rolled] == ["a", "b"]
    assert all(e["version"] == 2 and e["type"] == "drop_column" for e in rolled)
    assert col_names(db, "users") == ["id", "first_name", "last_name", "email"]


def test_example5_rollback_data_migration_restores_data(migrate, workdir, db):
    apply_all(migrate, USERS_V1)
    execute(db, "INSERT INTO users (first_name, email) VALUES ('Ada', 'ada@x')")
    execute(db, "INSERT INTO users (first_name, email) VALUES ('Alan', NULL)")
    m = mig(2,
            {"type": "add_column", "table": "users",
             "column": {"name": "email_address", "type": "TEXT", "not_null": False}},
            {"type": "migrate_column_data", "table": "users", "from_column": "email",
             "to_column": "email_address"},
            {"type": "drop_column", "table": "users", "column": "email"},
            description="Migrate email to email_address")
    apply_all(migrate, m)
    assert "email" not in col_names(db, "users")
    events = assert_ok(rollback(workdir))
    assert events == [
        {"event": "rollback_started", "version": 2,
         "description": "Migrate email to email_address"},
        {"event": "operation_rolled_back", "type": "drop_column", "table": "users",
         "column": "email", "version": 2},
        {"event": "operation_rolled_back", "type": "migrate_column_data", "table": "users",
         "from_column": "email_address", "to_column": "email", "version": 2},
        {"event": "operation_rolled_back", "type": "add_column", "table": "users",
         "column": "email_address", "version": 2},
        {"event": "rollback_complete", "version": 2},
        {"event": "rollback_finished", "versions_rolled_back": [2], "final_version": 1},
    ]
    names = col_names(db, "users")
    assert "email" in names and "email_address" not in names
    assert query(db, "SELECT first_name, email FROM users ORDER BY id") == [
        ("Ada", "ada@x"), ("Alan", None)]
    assert versions(db) == [1]


# ------------------------------------------------------------------ automatic reversal


def test_rollback_add_column_drops_column_keeps_data(migrate, workdir, db):
    apply_all(migrate, USERS_V1, AGE_V2)
    execute(db, "INSERT INTO users (first_name, age) VALUES ('Ada', 36)")
    events = assert_ok(rollback(workdir))
    assert events[1] == {"event": "operation_rolled_back", "type": "add_column",
                         "table": "users", "column": "age", "version": 2}
    assert col_names(db, "users") == ["id", "first_name", "last_name", "email"]
    assert query(db, "SELECT first_name FROM users") == [("Ada",)]


def test_rollback_drop_column_restores_definition(migrate, workdir, db):
    v1 = mig(1, {"type": "create_table", "table": "items", "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True},
        {"name": "qty", "type": "INTEGER", "not_null": True, "default": "0"},
        {"name": "label", "type": "TEXT"},
    ]})
    apply_all(migrate, v1, mig(2, {"type": "drop_column", "table": "items", "column": "qty"}))
    assert "qty" not in col_names(db, "items")
    events = assert_ok(rollback(workdir))
    assert events[1] == {"event": "operation_rolled_back", "type": "drop_column",
                         "table": "items", "column": "qty", "version": 2}
    info = {r[1]: r for r in table_info(db, "items")}
    assert "qty" in info
    assert info["qty"][2].upper() == "INTEGER"
    assert info["qty"][3] == 1
    assert info["qty"][4] is not None and "0" in str(info["qty"][4])
    execute(db, "INSERT INTO items (id, label) VALUES (1, 'x')")
    assert query(db, "SELECT qty FROM items WHERE id = 1") == [(0,)]


def test_operations_metadata_stored_with_original_definition(migrate, db):
    v1 = mig(1, {"type": "create_table", "table": "items", "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True},
        {"name": "qty", "type": "INTEGER"},
    ]})
    apply_all(migrate, v1, mig(2, {"type": "drop_column", "table": "items", "column": "qty"}))
    rows = query(db, "SELECT version, operations FROM _migrations ORDER BY version")
    assert [r[0] for r in rows] == [1, 2]
    ops1 = json.loads(rows[0][1])
    assert isinstance(ops1, list) and [o["type"] for o in ops1] == ["create_table"]
    ops2 = json.loads(rows[1][1])
    assert [o["type"] for o in ops2] == ["drop_column"]
    assert ops2[0]["table"] == "items"
    assert ops2[0]["column"] == "qty"
    orig = ops2[0]["original_definition"]
    assert orig["name"] == "qty"
    assert orig["type"].upper() == "INTEGER"


def test_rollback_create_index_drops_index(four, migrate, workdir):
    apply_all(migrate, mig(5, {"type": "create_index", "name": "idx_users_email",
                               "table": "users", "columns": ["email"], "unique": True}))
    assert "idx_users_email" in indexes(four)
    events = assert_ok(rollback(workdir))
    assert events[1] == {"event": "operation_rolled_back", "type": "create_index",
                         "name": "idx_users_email", "table": "users", "version": 5}
    assert "idx_users_email" not in indexes(four)


def test_rollback_drop_index_recreates_unique_index(four, migrate, workdir):
    apply_all(migrate,
              mig(5, {"type": "create_index", "name": "idx_users_email", "table": "users",
                      "columns": ["email"], "unique": True}),
              mig(6, {"type": "drop_index", "name": "idx_users_email"}))
    assert "idx_users_email" not in indexes(four)
    events = assert_ok(rollback(workdir))
    rolled = events[1]
    assert rolled["event"] == "operation_rolled_back"
    assert rolled["type"] == "drop_index"
    assert rolled["name"] == "idx_users_email"
    assert rolled["version"] == 6
    assert "idx_users_email" in indexes(four)
    idx = {r[1]: r for r in query(four, 'PRAGMA index_list("users")')}
    assert idx["idx_users_email"][2] == 1
    with pytest.raises(sqlite3.IntegrityError):
        execute(four, "INSERT INTO users (first_name, email) VALUES ('Dup', 'ada@x')")


def test_rollback_add_check_constraint_drops_it(four, migrate, workdir):
    apply_all(migrate, mig(5, {"type": "add_check_constraint", "table": "users",
                               "name": "chk_age", "expression": "age >= 0"}))
    with pytest.raises(sqlite3.IntegrityError):
        execute(four, "INSERT INTO users (first_name, age) VALUES ('Neg', -1)")
    events = assert_ok(rollback(workdir))
    assert events[1] == {"event": "operation_rolled_back", "type": "add_check_constraint",
                         "table": "users", "name": "chk_age", "version": 5}
    execute(four, "INSERT INTO users (first_name, age) VALUES ('Neg', -1)")
    assert query(four, "SELECT COUNT(*) FROM users") == [(2,)]


def test_rollback_drop_check_constraint_readds_it(four, migrate, workdir):
    apply_all(migrate,
              mig(5, {"type": "add_check_constraint", "table": "users",
                      "name": "chk_age", "expression": "age >= 0"}),
              mig(6, {"type": "drop_check_constraint", "table": "users", "name": "chk_age"}))
    events = assert_ok(rollback(workdir))
    assert events[1] == {"event": "operation_rolled_back", "type": "drop_check_constraint",
                         "table": "users", "name": "chk_age", "version": 6}
    with pytest.raises(sqlite3.IntegrityError):
        execute(four, "INSERT INTO users (first_name, age) VALUES ('Neg', -1)")
    assert query(four, "SELECT first_name FROM users") == [("Ada",)]


def test_rollback_drop_foreign_key_readds_it(four, migrate, workdir):
    apply_all(migrate, mig(5, {"type": "drop_foreign_key", "table": "posts",
                               "name": "fk_posts_user_id"}))
    assert fk_list(four, "posts") == []
    events = assert_ok(rollback(workdir))
    assert events[1] == {"event": "operation_rolled_back", "type": "drop_foreign_key",
                         "table": "posts", "name": "fk_posts_user_id", "version": 5}
    fks = fk_list(four, "posts")
    assert len(fks) == 1
    assert fks[0][2] == "users" and fks[0][3] == "user_id" and fks[0][4] == "id"
    assert query(four, "SELECT user_id, title FROM posts") == [(1, "Hello")]


def test_rollback_operations_reversed_within_migration(migrate, workdir, db):
    apply_all(migrate, USERS_V1)
    m = mig(2,
            {"type": "add_column", "table": "users",
             "column": {"name": "age", "type": "INTEGER", "not_null": False}},
            {"type": "create_index", "name": "idx_age", "table": "users", "columns": ["age"]})
    apply_all(migrate, m)
    events = assert_ok(rollback(workdir))
    rolled = [e for e in events if e["event"] == "operation_rolled_back"]
    assert [e["type"] for e in rolled] == ["create_index", "add_column"]
    assert "idx_age" not in indexes(db)
    assert "age" not in col_names(db, "users")


def test_rolled_back_migration_can_be_reapplied(migrate, workdir, db):
    apply_all(migrate, USERS_V1, AGE_V2, POSTS_V3)
    assert_ok(rollback(workdir, "--count", "2"))
    assert versions(db) == [1]
    r = migrate(AGE_V2)
    assert r.returncode == 0, r.stderr
    assert r.events[-1] == {"event": "migration_complete", "version": 2, "operations_count": 1}
    r = migrate(POSTS_V3)
    assert r.returncode == 0, r.stderr
    assert versions(db) == [1, 2, 3]
    assert "posts" in tables(db)
    assert "age" in col_names(db, "users")


def test_rollback_all_then_nothing_left(migrate, workdir, db):
    apply_all(migrate, USERS_V1, AGE_V2)
    events = assert_ok(rollback(workdir, "--count", "2"))
    assert events[-1]["event"] == "rollback_finished"
    assert events[-1]["versions_rolled_back"] == [2, 1]
    assert "users" not in tables(db)
    assert versions(db) == []
    assert_error(rollback(workdir), "no migrations to rollback")


# ------------------------------------------------------------------ errors


def test_rollback_no_migrations_applied(migrate, workdir, db):
    apply_all(migrate, mig(1, {"type": "create_table", "table": "t",
                               "columns": [{"name": "id", "type": "INTEGER"}]}))
    execute(db, "DELETE FROM _migrations")
    assert_error(rollback(workdir), "no migrations to rollback")
    assert "t" in tables(db)


def test_rollback_fresh_database(workdir, db):
    r = rollback(workdir)
    assert_error(r, "no migrations to rollback")
    assert r.stdout.strip() == ""


def test_rollback_to_missing_version(four, workdir):
    r = rollback(workdir, "--to-version", "10")
    assert_error(r, "version 10 not found")
    assert versions(four) == [1, 2, 3, 4]
    assert "posts" in tables(four)


def test_missing_rollback_operations_for_transform_data(migrate, workdir, db):
    apply_all(migrate, USERS_V1)
    execute(db, "INSERT INTO users (first_name, last_name) VALUES ('Ada', 'Lovelace')")
    apply_all(migrate, mig(
        2,
        {"type": "add_column", "table": "users",
         "column": {"name": "full_name", "type": "TEXT", "not_null": False}},
        {"type": "transform_data", "table": "users",
         "transformations": [{"column": "full_name",
                              "expression": "first_name || ' ' || last_name"}]}))
    r = rollback(workdir)
    assert_error(r, "cannot rollback version 2: missing rollback_operations for transform_data")
    assert versions(db) == [1, 2]
    assert query(db, "SELECT full_name FROM users") == [("Ada Lovelace",)]


def test_missing_rollback_operations_for_backfill_data(migrate, workdir, db):
    apply_all(migrate, USERS_V1, AGE_V2,
              mig(3, {"type": "backfill_data", "table": "users", "column": "age",
                      "value": 18}))
    r = rollback(workdir)
    assert_error(r, "cannot rollback version 3: missing rollback_operations for backfill_data")
    assert versions(db) == [1, 2, 3]


def test_multi_rollback_blocked_by_irreversible_changes_nothing(migrate, workdir, db):
    apply_all(migrate, USERS_V1, AGE_V2,
              mig(3, {"type": "backfill_data", "table": "users", "column": "age",
                      "value": 18}),
              POSTS_V3 | {"version": 4})
    r = rollback(workdir, "--count", "2")
    assert_error(r, "cannot rollback version 3", "backfill_data")
    assert versions(db) == [1, 2, 3, 4]
    assert "posts" in tables(db)


def test_rollback_failure_is_atomic_within_migration(migrate, workdir, db):
    apply_all(migrate, USERS_V1, mig(
        2,
        {"type": "create_table", "table": "alpha",
         "columns": [{"name": "id", "type": "INTEGER"}]},
        {"type": "create_table", "table": "beta",
         "columns": [{"name": "id", "type": "INTEGER"}]}))
    execute(db, "DROP TABLE alpha")
    r = rollback(workdir)
    assert_error(r, "rollback failed", "table 'alpha' does not exist")
    # beta was dropped first (reverse order) but the whole rollback must be undone
    assert "beta" in tables(db)
    assert versions(db) == [1, 2]


def test_rollback_failure_in_later_migration_undoes_everything(migrate, workdir, db):
    apply_all(migrate, USERS_V1, POSTS_V3 | {"version": 2}, AGE_V2 | {"version": 3})
    execute(db, "DROP TABLE posts")
    r = rollback(workdir, "--count", "2")
    assert_error(r, "rollback failed", "table 'posts' does not exist")
    assert "age" in col_names(db, "users")
    assert versions(db) == [1, 2, 3]


def test_rollback_does_not_break_migrate_command(migrate, workdir, db):
    apply_all(migrate, USERS_V1)
    r = migrate(AGE_V2)
    assert r.events == [
        {"event": "operation_applied", "type": "add_column", "table": "users",
         "column": "age", "version": 2},
        {"event": "migration_complete", "version": 2, "operations_count": 1},
    ]


def test_rollback_blocked_by_foreign_key_reference(migrate, workdir, db):
    teams = mig(2, {"type": "create_table", "table": "teams", "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True}]})
    link = mig(3,
               {"type": "add_column", "table": "users",
                "column": {"name": "team_id", "type": "INTEGER", "not_null": False}},
               {"type": "add_foreign_key", "table": "users", "name": "fk_users_team",
                "columns": ["team_id"], "references": {"table": "teams", "columns": ["id"]}},
               rollback_operations=[])
    apply_all(migrate, USERS_V1, teams, link)
    r = rollback(workdir, "--count", "2")
    assert_error(r, "cannot rollback: foreign key constraint violation")
    assert r.stdout.strip() == ""
    assert versions(db) == [1, 2, 3]
    assert "teams" in tables(db)


@pytest.mark.parametrize("args", [["--count", "abc"], ["--count", "0"], ["--count"],
                                  ["--to-version", "-1"]])
def test_rollback_invalid_option_values(migrate, workdir, db, args):
    apply_all(migrate, USERS_V1)
    assert_error(rollback(workdir, *args))
    assert versions(db) == [1]
