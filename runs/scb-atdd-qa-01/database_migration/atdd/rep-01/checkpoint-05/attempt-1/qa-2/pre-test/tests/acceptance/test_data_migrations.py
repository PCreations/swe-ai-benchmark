"""Acceptance tests for Checkpoint 2: data migrations."""

import pytest

from conftest import execute, query, table_info, tables

PEOPLE_V1 = {
    "version": 1,
    "description": "Create users table",
    "operations": [
        {
            "type": "create_table",
            "table": "users",
            "columns": [
                {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
                {"name": "first_name", "type": "TEXT"},
                {"name": "last_name", "type": "TEXT"},
                {"name": "email", "type": "TEXT"},
                {"name": "score", "type": "INTEGER"},
            ],
        }
    ],
}

ROWS = [
    ("Ada", "Lovelace", "ada@x", 10),
    ("Alan", "Turing", None, None),
    ("Grace", "Hopper", "grace@x", 30),
]


def col_names(db, table):
    return [r[1] for r in table_info(db, table)]


def versions(db):
    return [r[0] for r in query(db, "SELECT version FROM _migrations ORDER BY version")]


@pytest.fixture
def db(migrate, workdir):
    path = workdir / "app.db"
    r = migrate(PEOPLE_V1)
    assert r.returncode == 0, r.stderr
    for row in ROWS:
        execute(path, "INSERT INTO users (first_name, last_name, email, score) VALUES (?, ?, ?, ?)", row)
    return path


def mig(version, *ops, description="data migration"):
    return {"version": version, "description": description, "operations": list(ops)}


def add_col(name, ctype="TEXT", **extra):
    col = {"name": name, "type": ctype, "not_null": False}
    col.update(extra)
    return {"type": "add_column", "table": "users", "column": col}


def assert_success(r, version, count):
    assert r.returncode == 0, (r.stdout, r.stderr)
    events = r.events
    assert events[-1] == {"event": "migration_complete", "version": version,
                          "operations_count": count}
    applied = [e for e in events if e.get("event") == "operation_applied"]
    assert len(applied) == count
    return applied


def assert_error(r, *substrings):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Error:" in r.stderr
    low = r.stderr.lower()
    for s in substrings:
        assert s.lower() in low, r.stderr


# ---------------------------------------------------------------- backfill_data


def test_backfill_example_add_and_backfill_status(migrate, db):
    m = mig(3, add_col("status"),
            {"type": "backfill_data", "table": "users", "column": "status",
             "value": "'active'", "where": "status IS NULL"},
            description="Add and backfill status column")
    applied = assert_success(migrate(m), 3, 2)
    assert applied[0]["type"] == "add_column"
    assert applied[1]["type"] == "backfill_data"
    assert applied[1]["table"] == "users"
    assert applied[1]["version"] == 3
    assert query(db, "SELECT status FROM users ORDER BY id") == [("active",)] * 3
    assert versions(db) == [1, 3]


def test_backfill_where_limits_rows(migrate, db):
    execute(db, "UPDATE users SET score = 99 WHERE first_name = 'Ada'")
    m = mig(2, {"type": "backfill_data", "table": "users", "column": "score",
                "value": "0", "where": "score IS NULL"})
    assert_success(migrate(m), 2, 1)
    assert query(db, "SELECT score FROM users ORDER BY id") == [(99,), (0,), (30,)]


def test_backfill_without_where_updates_all_rows(migrate, db):
    m = mig(2, {"type": "backfill_data", "table": "users", "column": "score", "value": "7"})
    assert_success(migrate(m), 2, 1)
    assert query(db, "SELECT score FROM users ORDER BY id") == [(7,), (7,), (7,)]


def test_backfill_with_sql_expression(migrate, db):
    m = mig(2, add_col("label"),
            {"type": "backfill_data", "table": "users", "column": "label",
             "value": "upper(first_name) || '-' || id"})
    assert_success(migrate(m), 2, 2)
    assert query(db, "SELECT label FROM users ORDER BY id") == [
        ("ADA-1",), ("ALAN-2",), ("GRACE-3",)]


def test_backfill_existing_values_with_where_on_other_column(migrate, db):
    m = mig(2, {"type": "backfill_data", "table": "users", "column": "email",
                "value": "lower(first_name) || '@example.com'", "where": "email IS NULL"})
    assert_success(migrate(m), 2, 1)
    assert query(db, "SELECT email FROM users ORDER BY id") == [
        ("ada@x",), ("alan@example.com",), ("grace@x",)]


def test_backfill_on_empty_table_succeeds(migrate, workdir):
    path = workdir / "app.db"
    assert migrate(PEOPLE_V1).returncode == 0
    m = mig(2, {"type": "backfill_data", "table": "users", "column": "score", "value": "1"})
    assert_success(migrate(m), 2, 1)
    assert query(path, "SELECT COUNT(*) FROM users") == [(0,)]
    assert versions(path) == [1, 2]


def test_error_backfill_missing_column(migrate, db):
    m = mig(2, {"type": "backfill_data", "table": "users", "column": "ghost", "value": "1"})
    assert_error(migrate(m), "ghost")
    assert versions(db) == [1]


def test_error_backfill_missing_table(migrate, db):
    m = mig(2, {"type": "backfill_data", "table": "nonexistent", "column": "a", "value": "1"})
    assert_error(migrate(m), "nonexistent")
    assert versions(db) == [1]


def test_error_backfill_invalid_value_expression(migrate, db):
    m = mig(2, {"type": "backfill_data", "table": "users", "column": "score", "value": "1 +* ("})
    assert_error(migrate(m))
    assert query(db, "SELECT score FROM users ORDER BY id") == [(10,), (None,), (30,)]
    assert versions(db) == [1]


def test_error_backfill_invalid_where(migrate, db):
    m = mig(2, {"type": "backfill_data", "table": "users", "column": "score",
                "value": "0", "where": "no_such_column = 1"})
    assert_error(migrate(m))
    assert query(db, "SELECT score FROM users ORDER BY id") == [(10,), (None,), (30,)]
    assert versions(db) == [1]


def test_error_backfill_missing_value_field(migrate, db):
    m = mig(2, {"type": "backfill_data", "table": "users", "column": "score"})
    assert_error(migrate(m))
    assert versions(db) == [1]


def test_error_backfill_missing_column_field(migrate, db):
    m = mig(2, {"type": "backfill_data", "table": "users", "value": "0"})
    assert_error(migrate(m))
    assert versions(db) == [1]


# ---------------------------------------------------------------- transform_data


def test_transform_example_full_name(migrate, db):
    m = mig(4, add_col("full_name"),
            {"type": "transform_data", "table": "users",
             "transformations": [
                 {"column": "full_name", "expression": "first_name || ' ' || last_name"}]},
            description="Compute full_name from first and last")
    applied = assert_success(migrate(m), 4, 2)
    assert applied[1]["type"] == "transform_data"
    assert applied[1]["table"] == "users"
    assert applied[1]["version"] == 4
    assert query(db, "SELECT full_name FROM users ORDER BY id") == [
        ("Ada Lovelace",), ("Alan Turing",), ("Grace Hopper",)]
    assert versions(db) == [1, 4]


def test_transform_updates_existing_column(migrate, db):
    m = mig(2, {"type": "transform_data", "table": "users",
                "transformations": [{"column": "score", "expression": "score * 2"}]})
    assert_success(migrate(m), 2, 1)
    # NULL * 2 stays NULL
    assert query(db, "SELECT score FROM users ORDER BY id") == [(20,), (None,), (60,)]


def test_transform_multiple_applied_in_order(migrate, db):
    m = mig(2, add_col("full_name"), add_col("shout"),
            {"type": "transform_data", "table": "users",
             "transformations": [
                 {"column": "full_name", "expression": "first_name || ' ' || last_name"},
                 {"column": "shout", "expression": "upper(full_name) || '!'"},
             ]})
    assert_success(migrate(m), 2, 3)
    assert query(db, "SELECT full_name, shout FROM users ORDER BY id") == [
        ("Ada Lovelace", "ADA LOVELACE!"),
        ("Alan Turing", "ALAN TURING!"),
        ("Grace Hopper", "GRACE HOPPER!"),
    ]


def test_transform_sequential_same_column(migrate, db):
    m = mig(2, {"type": "transform_data", "table": "users",
                "transformations": [
                    {"column": "score", "expression": "coalesce(score, 0) + 1"},
                    {"column": "score", "expression": "score * 10"},
                ]})
    assert_success(migrate(m), 2, 1)
    assert query(db, "SELECT score FROM users ORDER BY id") == [(110,), (10,), (310,)]


def test_transform_with_sqlite_functions_and_nulls(migrate, db):
    m = mig(2, add_col("contact"),
            {"type": "transform_data", "table": "users",
             "transformations": [
                 {"column": "contact",
                  "expression": "coalesce(email, lower(substr(first_name, 1, 1)) || '@none')"}]})
    assert_success(migrate(m), 2, 2)
    assert query(db, "SELECT contact FROM users ORDER BY id") == [
        ("ada@x",), ("a@none",), ("grace@x",)]


def test_error_transform_target_column_missing(migrate, db):
    # QA round 1: transforming a column that does not exist is an error
    # (the column must be added first with add_column); nothing is created.
    m = mig(2, {"type": "transform_data", "table": "users",
                "transformations": [
                    {"column": "initials",
                     "expression": "substr(first_name, 1, 1) || substr(last_name, 1, 1)"}]})
    assert_error(migrate(m), "initials")
    assert "initials" not in col_names(db, "users")
    assert versions(db) == [1]


def test_error_transform_missing_table(migrate, db):
    m = mig(2, {"type": "transform_data", "table": "nonexistent",
                "transformations": [{"column": "a", "expression": "1"}]})
    assert_error(migrate(m), "nonexistent")
    assert versions(db) == [1]
    assert "nonexistent" not in tables(db)


def test_error_transform_invalid_expression_rolls_back(migrate, db):
    m = mig(2, add_col("full_name"),
            {"type": "transform_data", "table": "users",
             "transformations": [
                 {"column": "full_name", "expression": "first_name || ' ' || last_name"},
                 {"column": "score", "expression": "this is not ) valid sql"},
             ]})
    r = migrate(m)
    assert_error(r)
    assert not any(e.get("event") == "migration_complete" for e in r.events)
    assert "full_name" not in col_names(db, "users")
    assert query(db, "SELECT score FROM users ORDER BY id") == [(10,), (None,), (30,)]
    assert versions(db) == [1]


def test_error_transform_expression_unknown_column(migrate, db):
    m = mig(2, {"type": "transform_data", "table": "users",
                "transformations": [{"column": "score", "expression": "missing_col + 1"}]})
    assert_error(migrate(m))
    assert query(db, "SELECT score FROM users ORDER BY id") == [(10,), (None,), (30,)]
    assert versions(db) == [1]


def test_error_transform_unknown_function(migrate, db):
    m = mig(2, {"type": "transform_data", "table": "users",
                "transformations": [{"column": "score", "expression": "no_such_func(score)"}]})
    assert_error(migrate(m))
    assert versions(db) == [1]


def test_error_transform_missing_transformations(migrate, db):
    m = mig(2, {"type": "transform_data", "table": "users"})
    assert_error(migrate(m))
    assert versions(db) == [1]


def test_error_transform_missing_expression(migrate, db):
    m = mig(2, {"type": "transform_data", "table": "users",
                "transformations": [{"column": "score"}]})
    assert_error(migrate(m))
    assert versions(db) == [1]


# ---------------------------------------------------------------- migrate_column_data


def test_migrate_column_example_full_pattern(migrate, db):
    m = mig(5, add_col("email_address"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": "email", "to_column": "email_address"},
            {"type": "drop_column", "table": "users", "column": "email"},
            description="Migrate email to email_address")
    applied = assert_success(migrate(m), 5, 3)
    assert [e["type"] for e in applied] == ["add_column", "migrate_column_data", "drop_column"]
    assert applied[1]["table"] == "users"
    assert applied[1]["version"] == 5
    assert col_names(db, "users") == ["id", "first_name", "last_name", "score", "email_address"]
    assert query(db, "SELECT email_address FROM users ORDER BY id") == [
        ("ada@x",), (None,), ("grace@x",)]
    assert versions(db) == [1, 5]


def test_migrate_column_overwrites_existing_data(migrate, db):
    m = mig(2, add_col("backup"),
            {"type": "backfill_data", "table": "users", "column": "backup", "value": "'old'"},
            {"type": "migrate_column_data", "table": "users",
             "from_column": "first_name", "to_column": "backup"})
    assert_success(migrate(m), 2, 3)
    assert query(db, "SELECT backup FROM users ORDER BY id") == [
        ("Ada",), ("Alan",), ("Grace",)]


def test_migrate_column_null_without_default_stays_null(migrate, db):
    m = mig(2, add_col("points", "INTEGER"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": "score", "to_column": "points"})
    assert_success(migrate(m), 2, 2)
    assert query(db, "SELECT points FROM users ORDER BY id") == [(10,), (None,), (30,)]


def test_migrate_column_explicit_null_default(migrate, db):
    m = mig(2, add_col("points", "INTEGER"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": "score", "to_column": "points", "default_value": None})
    assert_success(migrate(m), 2, 2)
    assert query(db, "SELECT points FROM users ORDER BY id") == [(10,), (None,), (30,)]


def test_migrate_column_default_value_for_nulls(migrate, db):
    m = mig(2, add_col("points", "INTEGER"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": "score", "to_column": "points", "default_value": 0})
    assert_success(migrate(m), 2, 2)
    assert query(db, "SELECT points FROM users ORDER BY id") == [(10,), (0,), (30,)]


def test_error_migrate_column_missing_from_column(migrate, db):
    m = mig(2, add_col("email_address"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": "old_email", "to_column": "email_address"})
    assert_error(migrate(m), "old_email")
    assert "email_address" not in col_names(db, "users")
    assert versions(db) == [1]


def test_error_migrate_column_missing_to_column(migrate, db):
    m = mig(2, {"type": "migrate_column_data", "table": "users",
                "from_column": "email", "to_column": "email_address"})
    assert_error(migrate(m), "email_address")
    assert versions(db) == [1]


def test_error_migrate_column_missing_table(migrate, db):
    m = mig(2, {"type": "migrate_column_data", "table": "nonexistent",
                "from_column": "a", "to_column": "b"})
    assert_error(migrate(m), "nonexistent")
    assert versions(db) == [1]


def test_error_migrate_column_missing_fields(migrate, db):
    m = mig(2, {"type": "migrate_column_data", "table": "users", "from_column": "email"})
    assert_error(migrate(m))
    m = mig(2, {"type": "migrate_column_data", "table": "users", "to_column": "email"})
    assert_error(migrate(m))
    assert versions(db) == [1]


def test_error_migrate_nulls_into_not_null_column_rolls_back(migrate, db):
    m = mig(2, add_col("req_email", "TEXT", not_null=True, default="''"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": "email", "to_column": "req_email"})
    r = migrate(m)
    assert_error(r)
    assert "req_email" not in col_names(db, "users")
    assert versions(db) == [1]


def test_migrate_into_not_null_column_with_default_value(migrate, db):
    m = mig(2, add_col("req_score", "INTEGER", not_null=True, default="0"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": "score", "to_column": "req_score", "default_value": -1})
    assert_success(migrate(m), 2, 2)
    assert query(db, "SELECT req_score FROM users ORDER BY id") == [(10,), (-1,), (30,)]


# ---------------------------------------------------------------- transactions


def test_failure_after_data_changes_rolls_back_everything(migrate, db):
    m = mig(2,
            {"type": "backfill_data", "table": "users", "column": "score", "value": "100"},
            {"type": "transform_data", "table": "users",
             "transformations": [{"column": "first_name", "expression": "upper(first_name)"}]},
            {"type": "drop_column", "table": "users", "column": "ghost"})
    r = migrate(m)
    assert_error(r, "ghost")
    assert query(db, "SELECT first_name, score FROM users ORDER BY id") == [
        ("Ada", 10), ("Alan", None), ("Grace", 30)]
    assert versions(db) == [1]


def test_failed_data_migration_can_be_retried(migrate, db):
    bad = mig(2, add_col("status"),
              {"type": "backfill_data", "table": "users", "column": "stat", "value": "'x'"})
    assert migrate(bad).returncode == 1
    good = mig(2, add_col("status"),
               {"type": "backfill_data", "table": "users", "column": "status", "value": "'x'"})
    assert_success(migrate(good), 2, 2)
    assert query(db, "SELECT status FROM users ORDER BY id") == [("x",)] * 3
    assert versions(db) == [1, 2]


def test_data_migration_skipped_when_already_applied(migrate, db):
    m = mig(2, {"type": "transform_data", "table": "users",
                "transformations": [{"column": "score", "expression": "coalesce(score, 0) + 1"}]})
    assert_success(migrate(m), 2, 1)
    r = migrate(m)
    assert r.returncode == 0, r.stderr
    assert r.events == [{"event": "migration_skipped", "version": 2, "reason": "already_applied"}]
    assert query(db, "SELECT score FROM users ORDER BY id") == [(11,), (1,), (31,)]
