"""Acceptance tests for checkpoint 2: data migrations."""

import pytest

from conftest import parse_jsonl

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
    (1, "Ada", "Lovelace", "ADA@Example.com", 10),
    (2, "Alan", "Turing", None, None),
    (3, "Grace", None, "grace@example.com", 30),
]


def seed(runner):
    runner.migrate_ok(PEOPLE_V1)
    con = runner.connect()
    con.executemany(
        "INSERT INTO users (id, first_name, last_name, email, score) VALUES (?, ?, ?, ?, ?)",
        ROWS,
    )
    con.commit()
    con.close()


def add_col(name, ctype="TEXT", **extra):
    col = {"name": name, "type": ctype, "not_null": False}
    col.update(extra)
    return {"type": "add_column", "table": "users", "column": col}


def mig(version, *ops, description="data migration"):
    return {"version": version, "description": description, "operations": list(ops)}


def assert_error(res):
    assert res.returncode == 1, f"stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "Error" in res.stderr


def snapshot(runner):
    return {
        "cols": list(runner.columns("users")),
        "rows": runner.query("SELECT * FROM users ORDER BY id"),
        "versions": runner.query("SELECT version FROM _migrations ORDER BY version"),
    }


def assert_events_subset(stdout, expected_ops, version):
    events = parse_jsonl(stdout)
    applied = [e for e in events if e.get("event") == "operation_applied"]
    assert len(applied) == len(expected_ops)
    for ev, (otype, table) in zip(applied, expected_ops):
        assert ev["type"] == otype
        assert ev["table"] == table
        assert ev["version"] == version
    assert events[-1] == {
        "event": "migration_complete",
        "version": version,
        "operations_count": len(expected_ops),
    }


# ---------------------------------------------------------------- backfill_data


def test_backfill_example_add_and_backfill_status(runner):
    seed(runner)
    m = mig(
        3,
        add_col("status"),
        {
            "type": "backfill_data",
            "table": "users",
            "column": "status",
            "value": "'active'",
            "where": "status IS NULL",
        },
        description="Add and backfill status column",
    )
    res = runner.migrate_ok(m)
    assert_events_subset(res.stdout, [("add_column", "users"), ("backfill_data", "users")], 3)
    assert runner.query("SELECT id, status FROM users ORDER BY id") == [
        (1, "active"),
        (2, "active"),
        (3, "active"),
    ]
    assert runner.query("SELECT version, description FROM _migrations WHERE version=3") == [
        (3, "Add and backfill status column")
    ]


def test_backfill_where_limits_rows(runner):
    seed(runner)
    m = mig(
        2,
        {
            "type": "backfill_data",
            "table": "users",
            "column": "email",
            "value": "'unknown@example.com'",
            "where": "email IS NULL",
        },
    )
    runner.migrate_ok(m)
    assert runner.query("SELECT id, email FROM users ORDER BY id") == [
        (1, "ADA@Example.com"),
        (2, "unknown@example.com"),
        (3, "grace@example.com"),
    ]


def test_backfill_without_where_updates_all_rows(runner):
    seed(runner)
    m = mig(2, {"type": "backfill_data", "table": "users", "column": "score", "value": "7"})
    runner.migrate_ok(m)
    assert runner.query("SELECT id, score FROM users ORDER BY id") == [(1, 7), (2, 7), (3, 7)]


def test_backfill_numeric_json_value(runner):
    seed(runner)
    m = mig(
        2,
        {
            "type": "backfill_data",
            "table": "users",
            "column": "score",
            "value": 0,
            "where": "score IS NULL",
        },
    )
    runner.migrate_ok(m)
    assert runner.query("SELECT id, score FROM users ORDER BY id") == [(1, 10), (2, 0), (3, 30)]


def test_backfill_sql_expression_value(runner):
    seed(runner)
    m = mig(
        2,
        {
            "type": "backfill_data",
            "table": "users",
            "column": "email",
            "value": "lower(first_name) || '@example.org'",
            "where": "email IS NULL",
        },
    )
    runner.migrate_ok(m)
    assert runner.query("SELECT email FROM users WHERE id=2") == [("alan@example.org",)]


def test_backfill_expression_referencing_own_column(runner):
    seed(runner)
    m = mig(
        2,
        {
            "type": "backfill_data",
            "table": "users",
            "column": "score",
            "value": "score * 2",
            "where": "score IS NOT NULL",
        },
    )
    runner.migrate_ok(m)
    assert runner.query("SELECT id, score FROM users ORDER BY id") == [
        (1, 20),
        (2, None),
        (3, 60),
    ]


def test_backfill_on_empty_table_succeeds(runner):
    runner.migrate_ok(PEOPLE_V1)
    m = mig(2, {"type": "backfill_data", "table": "users", "column": "score", "value": "1"})
    runner.migrate_ok(m)
    assert runner.query("SELECT COUNT(*) FROM users") == [(0,)]
    assert (2,) in runner.query("SELECT version FROM _migrations")


def test_backfill_missing_column_errors(runner):
    seed(runner)
    before = snapshot(runner)
    m = mig(
        2,
        {"type": "backfill_data", "table": "users", "column": "status", "value": "'x'"},
    )
    res = runner.migrate(m)
    assert_error(res)
    assert "status" in res.stderr
    assert snapshot(runner) == before


def test_backfill_missing_table_errors(runner):
    seed(runner)
    before = snapshot(runner)
    m = mig(
        2,
        {"type": "backfill_data", "table": "nope", "column": "status", "value": "'x'"},
    )
    res = runner.migrate(m)
    assert_error(res)
    assert "nope" in res.stderr
    assert snapshot(runner) == before


def test_backfill_invalid_where_errors(runner):
    seed(runner)
    before = snapshot(runner)
    m = mig(
        2,
        {
            "type": "backfill_data",
            "table": "users",
            "column": "score",
            "value": "1",
            "where": "no_such_column = 1",
        },
    )
    res = runner.migrate(m)
    assert_error(res)
    assert snapshot(runner) == before


def test_backfill_missing_column_field_rejected(runner):
    seed(runner)
    m = mig(2, {"type": "backfill_data", "table": "users", "value": "1"})
    res = runner.migrate(m)
    assert_error(res)
    assert "column" in res.stderr
    assert runner.query("SELECT version FROM _migrations WHERE version=2") == []


# ---------------------------------------------------------------- transform_data


def test_transform_example_full_name(runner):
    seed(runner)
    m = mig(
        4,
        add_col("full_name"),
        {
            "type": "transform_data",
            "table": "users",
            "transformations": [
                {"column": "full_name", "expression": "first_name || ' ' || last_name"}
            ],
        },
        description="Compute full_name from first and last",
    )
    res = runner.migrate_ok(m)
    assert_events_subset(res.stdout, [("add_column", "users"), ("transform_data", "users")], 4)
    # NULL handling follows SQL semantics: concatenation with NULL yields NULL
    assert runner.query("SELECT id, full_name FROM users ORDER BY id") == [
        (1, "Ada Lovelace"),
        (2, "Alan Turing"),
        (3, None),
    ]


def test_transform_updates_existing_column_with_function(runner):
    seed(runner)
    m = mig(
        2,
        {
            "type": "transform_data",
            "table": "users",
            "transformations": [{"column": "email", "expression": "lower(email)"}],
        },
    )
    runner.migrate_ok(m)
    assert runner.query("SELECT id, email FROM users ORDER BY id") == [
        (1, "ada@example.com"),
        (2, None),
        (3, "grace@example.com"),
    ]


def test_transform_coalesce_handles_nulls(runner):
    seed(runner)
    m = mig(
        2,
        add_col("full_name"),
        {
            "type": "transform_data",
            "table": "users",
            "transformations": [
                {
                    "column": "full_name",
                    "expression": "first_name || COALESCE(' ' || last_name, '')",
                }
            ],
        },
    )
    runner.migrate_ok(m)
    assert runner.query("SELECT id, full_name FROM users ORDER BY id") == [
        (1, "Ada Lovelace"),
        (2, "Alan Turing"),
        (3, "Grace"),
    ]


def test_transform_multiple_transformations_applied_in_order(runner):
    seed(runner)
    m = mig(
        2,
        add_col("full_name"),
        {
            "type": "transform_data",
            "table": "users",
            "transformations": [
                {"column": "full_name", "expression": "first_name || ' ' || last_name"},
                {"column": "full_name", "expression": "upper(full_name)"},
                {"column": "score", "expression": "length(full_name)"},
            ],
        },
    )
    runner.migrate_ok(m)
    assert runner.query("SELECT id, full_name, score FROM users ORDER BY id") == [
        (1, "ADA LOVELACE", 12),
        (2, "ALAN TURING", 11),
        (3, None, None),
    ]


def test_transform_creates_missing_column(runner):
    seed(runner)
    m = mig(
        2,
        {
            "type": "transform_data",
            "table": "users",
            "transformations": [
                {"column": "initials", "expression": "substr(first_name, 1, 1)"}
            ],
        },
    )
    runner.migrate_ok(m)
    assert "initials" in runner.columns("users")
    assert runner.query("SELECT id, initials FROM users ORDER BY id") == [
        (1, "A"),
        (2, "A"),
        (3, "G"),
    ]


def test_transform_missing_table_errors(runner):
    seed(runner)
    before = snapshot(runner)
    m = mig(
        2,
        {
            "type": "transform_data",
            "table": "ghosts",
            "transformations": [{"column": "x", "expression": "1"}],
        },
    )
    res = runner.migrate(m)
    assert_error(res)
    assert "ghosts" in res.stderr
    assert snapshot(runner) == before


def test_transform_invalid_expression_errors_and_rolls_back(runner):
    seed(runner)
    before = snapshot(runner)
    m = mig(
        2,
        add_col("full_name"),
        {
            "type": "transform_data",
            "table": "users",
            "transformations": [
                {"column": "full_name", "expression": "first_name || ' ' || last_name"},
                {"column": "email", "expression": "no_such_column || 'x'"},
            ],
        },
    )
    res = runner.migrate(m)
    assert_error(res)
    assert res.stdout.strip() == "" or all(
        e.get("event") != "migration_complete" for e in parse_jsonl(res.stdout)
    )
    assert snapshot(runner) == before


def test_transform_syntax_error_expression(runner):
    seed(runner)
    before = snapshot(runner)
    m = mig(
        2,
        {
            "type": "transform_data",
            "table": "users",
            "transformations": [{"column": "email", "expression": "lower(email"}],
        },
    )
    res = runner.migrate(m)
    assert_error(res)
    assert snapshot(runner) == before


def test_transform_unknown_function_errors(runner):
    seed(runner)
    before = snapshot(runner)
    m = mig(
        2,
        {
            "type": "transform_data",
            "table": "users",
            "transformations": [{"column": "email", "expression": "not_a_function(email)"}],
        },
    )
    res = runner.migrate(m)
    assert_error(res)
    assert snapshot(runner) == before


def test_transform_missing_transformations_rejected(runner):
    seed(runner)
    m = mig(2, {"type": "transform_data", "table": "users"})
    res = runner.migrate(m)
    assert_error(res)
    assert "transformations" in res.stderr
    assert runner.query("SELECT version FROM _migrations WHERE version=2") == []


# ---------------------------------------------------------- migrate_column_data


def test_migrate_column_data_copies_values(runner):
    seed(runner)
    m = mig(
        2,
        add_col("contact"),
        {
            "type": "migrate_column_data",
            "table": "users",
            "from_column": "email",
            "to_column": "contact",
        },
    )
    res = runner.migrate_ok(m)
    assert_events_subset(
        res.stdout, [("add_column", "users"), ("migrate_column_data", "users")], 2
    )
    assert runner.query("SELECT id, contact FROM users ORDER BY id") == [
        (1, "ADA@Example.com"),
        (2, None),
        (3, "grace@example.com"),
    ]
    # source column untouched
    assert runner.query("SELECT id, email FROM users ORDER BY id") == [
        (1, "ADA@Example.com"),
        (2, None),
        (3, "grace@example.com"),
    ]


def test_migrate_column_data_overwrites_existing_data(runner):
    seed(runner)
    m = mig(
        2,
        {
            "type": "migrate_column_data",
            "table": "users",
            "from_column": "first_name",
            "to_column": "last_name",
        },
    )
    runner.migrate_ok(m)
    assert runner.query("SELECT id, last_name FROM users ORDER BY id") == [
        (1, "Ada"),
        (2, "Alan"),
        (3, "Grace"),
    ]


def test_migrate_column_data_default_value_for_nulls(runner):
    seed(runner)
    m = mig(
        2,
        add_col("points", "INTEGER"),
        {
            "type": "migrate_column_data",
            "table": "users",
            "from_column": "score",
            "to_column": "points",
            "default_value": 0,
        },
    )
    runner.migrate_ok(m)
    assert runner.query("SELECT id, points FROM users ORDER BY id") == [(1, 10), (2, 0), (3, 30)]


def test_migrate_column_data_null_default_value(runner):
    seed(runner)
    m = mig(
        2,
        add_col("points", "INTEGER"),
        {
            "type": "migrate_column_data",
            "table": "users",
            "from_column": "score",
            "to_column": "points",
            "default_value": None,
        },
    )
    runner.migrate_ok(m)
    assert runner.query("SELECT id, points FROM users ORDER BY id") == [
        (1, 10),
        (2, None),
        (3, 30),
    ]


def test_complete_column_migration_example(runner):
    seed(runner)
    m = mig(
        5,
        add_col("email_address"),
        {
            "type": "migrate_column_data",
            "table": "users",
            "from_column": "email",
            "to_column": "email_address",
        },
        {"type": "drop_column", "table": "users", "column": "email"},
        description="Migrate email to email_address",
    )
    res = runner.migrate_ok(m)
    assert_events_subset(
        res.stdout,
        [("add_column", "users"), ("migrate_column_data", "users"), ("drop_column", "users")],
        5,
    )
    cols = runner.columns("users")
    assert "email" not in cols
    assert "email_address" in cols
    assert runner.query("SELECT id, first_name, email_address FROM users ORDER BY id") == [
        (1, "Ada", "ADA@Example.com"),
        (2, "Alan", None),
        (3, "Grace", "grace@example.com"),
    ]


def test_migrate_column_data_missing_from_column_errors(runner):
    seed(runner)
    before = snapshot(runner)
    m = mig(
        2,
        {
            "type": "migrate_column_data",
            "table": "users",
            "from_column": "old_email",
            "to_column": "email",
        },
    )
    res = runner.migrate(m)
    assert_error(res)
    assert "old_email" in res.stderr
    assert snapshot(runner) == before


def test_migrate_column_data_missing_to_column_errors(runner):
    seed(runner)
    before = snapshot(runner)
    m = mig(
        2,
        {
            "type": "migrate_column_data",
            "table": "users",
            "from_column": "email",
            "to_column": "new_email",
        },
    )
    res = runner.migrate(m)
    assert_error(res)
    assert "new_email" in res.stderr
    assert snapshot(runner) == before


def test_migrate_column_data_missing_table_errors(runner):
    seed(runner)
    before = snapshot(runner)
    m = mig(
        2,
        {
            "type": "migrate_column_data",
            "table": "accounts",
            "from_column": "a",
            "to_column": "b",
        },
    )
    res = runner.migrate(m)
    assert_error(res)
    assert "accounts" in res.stderr
    assert snapshot(runner) == before


@pytest.mark.parametrize("missing", ["from_column", "to_column"])
def test_migrate_column_data_missing_field_rejected(runner, missing):
    seed(runner)
    op = {
        "type": "migrate_column_data",
        "table": "users",
        "from_column": "email",
        "to_column": "first_name",
    }
    del op[missing]
    res = runner.migrate(mig(2, op))
    assert_error(res)
    assert missing in res.stderr
    assert runner.query("SELECT first_name FROM users ORDER BY id") == [
        ("Ada",),
        ("Alan",),
        ("Grace",),
    ]


# ---------------------------------------------------------------- transactions


def test_failure_rolls_back_schema_and_data_changes(runner):
    seed(runner)
    before = snapshot(runner)
    m = mig(
        2,
        add_col("status"),
        {"type": "backfill_data", "table": "users", "column": "status", "value": "'active'"},
        {
            "type": "transform_data",
            "table": "users",
            "transformations": [{"column": "email", "expression": "upper(email)"}],
        },
        {"type": "backfill_data", "table": "users", "column": "missing_col", "value": "1"},
    )
    res = runner.migrate(m)
    assert_error(res)
    assert snapshot(runner) == before
    assert "status" not in runner.columns("users")


def test_constraint_violation_during_backfill_rolls_back(runner):
    mig1 = {
        "version": 1,
        "description": "Create accounts",
        "operations": [
            {
                "type": "create_table",
                "table": "accounts",
                "columns": [
                    {"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "handle", "type": "TEXT", "not_null": True, "unique": True},
                ],
            }
        ],
    }
    runner.migrate_ok(mig1)
    con = runner.connect()
    con.executemany("INSERT INTO accounts (id, handle) VALUES (?, ?)", [(1, "a"), (2, "b")])
    con.commit()
    con.close()
    m = mig(
        2,
        {"type": "backfill_data", "table": "accounts", "column": "handle", "value": "'same'"},
    )
    res = runner.migrate(m)
    assert_error(res)
    assert runner.query("SELECT id, handle FROM accounts ORDER BY id") == [(1, "a"), (2, "b")]
    assert runner.query("SELECT version FROM _migrations WHERE version=2") == []


def test_data_migration_can_be_retried_after_failure(runner):
    seed(runner)
    bad = mig(
        2,
        add_col("status"),
        {"type": "backfill_data", "table": "users", "column": "status", "value": "bogus("},
    )
    assert_error(runner.migrate(bad))
    good = mig(
        2,
        add_col("status"),
        {"type": "backfill_data", "table": "users", "column": "status", "value": "'ok'"},
    )
    runner.migrate_ok(good)
    assert runner.query("SELECT DISTINCT status FROM users") == [("ok",)]


def test_data_migration_skipped_when_already_applied(runner):
    seed(runner)
    m = mig(2, {"type": "backfill_data", "table": "users", "column": "score", "value": "score + 1",
                "where": "score IS NOT NULL"})
    runner.migrate_ok(m)
    res = runner.migrate_ok(m)
    assert parse_jsonl(res.stdout) == [
        {"event": "migration_skipped", "version": 2, "reason": "already_applied"}
    ]
    assert runner.query("SELECT id, score FROM users ORDER BY id") == [
        (1, 11),
        (2, None),
        (3, 31),
    ]
