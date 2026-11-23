"""Acceptance tests for Checkpoint 2: data migration operations."""

import pytest


def assert_ok(res):
    assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr!r}"


def assert_error(res, *fragments):
    assert res.returncode == 1, f"stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "Error:" in res.stderr
    low = res.stderr.lower()
    for f in fragments:
        assert f.lower() in low, f"expected {f!r} in stderr {res.stderr!r}"


def mig(version, *ops, description="test migration"):
    return {"version": version, "description": description, "operations": list(ops)}


PEOPLE_V1 = mig(
    1,
    {
        "type": "create_table",
        "table": "users",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "first_name", "type": "TEXT"},
            {"name": "last_name", "type": "TEXT"},
            {"name": "email", "type": "TEXT"},
            {"name": "age", "type": "INTEGER"},
        ],
    },
    description="Create users",
)

ROWS = [
    (1, "Ada", "Lovelace", "ada@x.org", 36),
    (2, "Alan", "Turing", None, 41),
    (3, "Grace", "Hopper", "grace@x.org", None),
]


def seed(ws):
    assert_ok(ws.migrate(PEOPLE_V1))
    con = ws.connect()
    try:
        con.executemany(
            "INSERT INTO users (id, first_name, last_name, email, age) VALUES (?, ?, ?, ?, ?)",
            ROWS,
        )
        con.commit()
    finally:
        con.close()


def snapshot(ws):
    return ws.query("SELECT * FROM users ORDER BY id")


def add_col(name, type_="TEXT", **extra):
    col = {"name": name, "type": type_, "not_null": False}
    col.update(extra)
    return {"type": "add_column", "table": "users", "column": col}


def ops_events(res):
    return [e for e in res.events if e.get("event") == "operation_applied"]


# ------------------------------------------------------------- backfill_data


def test_backfill_example_add_and_backfill_status(ws):
    seed(ws)
    res = ws.migrate(
        mig(
            3,
            add_col("status"),
            {"type": "backfill_data", "table": "users", "column": "status",
             "value": "'active'", "where": "status IS NULL"},
            description="Add and backfill status column",
        )
    )
    assert_ok(res)
    assert ws.query("SELECT id, status FROM users ORDER BY id") == [
        (1, "active"), (2, "active"), (3, "active")
    ]
    assert ws.applied_versions() == [1, 3]
    evs = ops_events(res)
    assert [e["type"] for e in evs] == ["add_column", "backfill_data"]
    assert all(e["table"] == "users" and e["version"] == 3 for e in evs)
    assert res.events[-1] == {"event": "migration_complete", "version": 3,
                              "operations_count": 2}


def test_backfill_where_limits_rows(ws):
    seed(ws)
    res = ws.migrate(
        mig(2, {"type": "backfill_data", "table": "users", "column": "email",
                "value": "'unknown'", "where": "email IS NULL"})
    )
    assert_ok(res)
    assert ws.query("SELECT id, email FROM users ORDER BY id") == [
        (1, "ada@x.org"), (2, "unknown"), (3, "grace@x.org")
    ]


def test_backfill_without_where_updates_all_rows(ws):
    seed(ws)
    res = ws.migrate(
        mig(2, {"type": "backfill_data", "table": "users", "column": "age", "value": "0"})
    )
    assert_ok(res)
    assert ws.query("SELECT id, age FROM users ORDER BY id") == [(1, 0), (2, 0), (3, 0)]


def test_backfill_with_sql_expression_referencing_columns(ws):
    seed(ws)
    res = ws.migrate(
        mig(2, {"type": "backfill_data", "table": "users", "column": "email",
                "value": "lower(first_name) || '@example.com'"})
    )
    assert_ok(res)
    assert ws.query("SELECT id, email FROM users ORDER BY id") == [
        (1, "ada@example.com"), (2, "alan@example.com"), (3, "grace@example.com")
    ]


def test_backfill_numeric_expression(ws):
    seed(ws)
    res = ws.migrate(
        mig(2, {"type": "backfill_data", "table": "users", "column": "age",
                "value": "age + 1", "where": "age IS NOT NULL"})
    )
    assert_ok(res)
    assert ws.query("SELECT id, age FROM users ORDER BY id") == [(1, 37), (2, 42), (3, None)]


def test_backfill_on_empty_table_succeeds(ws):
    assert_ok(ws.migrate(PEOPLE_V1))
    res = ws.migrate(
        mig(2, {"type": "backfill_data", "table": "users", "column": "email",
                "value": "'x'"})
    )
    assert_ok(res)
    assert ws.applied_versions() == [1, 2]
    assert snapshot(ws) == []


def test_backfill_missing_column_fails_and_rolls_back(ws):
    seed(ws)
    before = snapshot(ws)
    res = ws.migrate(
        mig(2,
            add_col("status"),
            {"type": "backfill_data", "table": "users", "column": "ghost",
             "value": "'x'"})
    )
    assert_error(res, "ghost")
    assert "status" not in ws.columns("users")
    assert snapshot(ws) == before
    assert ws.applied_versions() == [1]


def test_backfill_missing_table_fails(ws):
    seed(ws)
    res = ws.migrate(
        mig(2, {"type": "backfill_data", "table": "nonexistent", "column": "x",
                "value": "'x'"})
    )
    assert_error(res, "nonexistent")
    assert ws.applied_versions() == [1]


def test_backfill_invalid_expression_fails_and_rolls_back(ws):
    seed(ws)
    before = snapshot(ws)
    res = ws.migrate(
        mig(2,
            {"type": "backfill_data", "table": "users", "column": "email",
             "value": "'changed'"},
            {"type": "backfill_data", "table": "users", "column": "age",
             "value": "1 +* (("})
    )
    assert_error(res)
    assert snapshot(ws) == before
    assert ws.applied_versions() == [1]


def test_backfill_invalid_where_fails(ws):
    seed(ws)
    before = snapshot(ws)
    res = ws.migrate(
        mig(2, {"type": "backfill_data", "table": "users", "column": "email",
                "value": "'x'", "where": "no_such_column = 1"})
    )
    assert_error(res)
    assert snapshot(ws) == before
    assert ws.applied_versions() == [1]


def test_backfill_null_into_not_null_column_fails_and_rolls_back(ws):
    assert_ok(ws.migrate(mig(1, {"type": "create_table", "table": "users", "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True},
        {"name": "name", "type": "TEXT", "not_null": True},
    ]})))
    con = ws.connect()
    con.execute("INSERT INTO users (id, name) VALUES (1, 'a')")
    con.commit()
    con.close()
    res = ws.migrate(
        mig(2,
            add_col("extra"),
            {"type": "backfill_data", "table": "users", "column": "name", "value": "NULL"})
    )
    assert_error(res)
    assert ws.query("SELECT id, name FROM users") == [(1, "a")]
    assert "extra" not in ws.columns("users")
    assert ws.applied_versions() == [1]


# ------------------------------------------------------------ transform_data


def test_transform_example_full_name(ws):
    seed(ws)
    res = ws.migrate(
        mig(
            4,
            add_col("full_name"),
            {"type": "transform_data", "table": "users", "transformations": [
                {"column": "full_name", "expression": "first_name || ' ' || last_name"}
            ]},
            description="Compute full_name from first and last",
        )
    )
    assert_ok(res)
    assert ws.query("SELECT id, full_name FROM users ORDER BY id") == [
        (1, "Ada Lovelace"), (2, "Alan Turing"), (3, "Grace Hopper")
    ]
    evs = ops_events(res)
    assert [e["type"] for e in evs] == ["add_column", "transform_data"]
    assert all(e["table"] == "users" and e["version"] == 4 for e in evs)
    assert res.events[-1] == {"event": "migration_complete", "version": 4,
                              "operations_count": 2}
    assert ws.applied_versions() == [1, 4]


def test_transform_updates_existing_column_with_sqlite_functions(ws):
    seed(ws)
    res = ws.migrate(
        mig(2, {"type": "transform_data", "table": "users", "transformations": [
            {"column": "first_name", "expression": "upper(first_name)"},
            {"column": "email", "expression": "coalesce(email, 'none')"},
        ]})
    )
    assert_ok(res)
    assert ws.query("SELECT id, first_name, email FROM users ORDER BY id") == [
        (1, "ADA", "ada@x.org"), (2, "ALAN", "none"), (3, "GRACE", "grace@x.org")
    ]


def test_transform_multiple_transformations_applied_in_order(ws):
    seed(ws)
    res = ws.migrate(
        mig(2,
            add_col("full_name"),
            add_col("name_len", "INTEGER"),
            {"type": "transform_data", "table": "users", "transformations": [
                {"column": "full_name", "expression": "first_name || ' ' || last_name"},
                # depends on the value computed by the previous transformation
                {"column": "name_len", "expression": "length(full_name)"},
                {"column": "full_name", "expression": "full_name || '!'"},
            ]})
    )
    assert_ok(res)
    assert ws.query("SELECT id, full_name, name_len FROM users ORDER BY id") == [
        (1, "Ada Lovelace!", 12), (2, "Alan Turing!", 11), (3, "Grace Hopper!", 12)
    ]


def test_transform_null_propagates(ws):
    seed(ws)
    res = ws.migrate(
        mig(2, {"type": "transform_data", "table": "users", "transformations": [
            {"column": "age", "expression": "age * 2"},
        ]})
    )
    assert_ok(res)
    assert ws.query("SELECT id, age FROM users ORDER BY id") == [(1, 72), (2, 82), (3, None)]


def test_transform_target_column_not_exists_fails(ws):
    # QA round 1: a transform_data target column that does not exist is an
    # error (the column must be added first with add_column); it is not
    # implicitly created.
    seed(ws)
    before = snapshot(ws)
    res = ws.migrate(
        mig(2, {"type": "transform_data", "table": "users", "transformations": [
            {"column": "initials", "expression": "substr(first_name, 1, 1) || substr(last_name, 1, 1)"},
        ]})
    )
    assert_error(res, "initials")
    assert "initials" not in ws.columns("users")
    assert snapshot(ws) == before
    assert ws.applied_versions() == [1]
    assert not ops_events(res)


def test_transform_missing_table_fails(ws):
    seed(ws)
    res = ws.migrate(
        mig(2, {"type": "transform_data", "table": "nonexistent", "transformations": [
            {"column": "x", "expression": "1"},
        ]})
    )
    assert_error(res, "nonexistent")
    assert ws.applied_versions() == [1]


def test_transform_invalid_expression_fails_and_rolls_back(ws):
    seed(ws)
    before = snapshot(ws)
    res = ws.migrate(
        mig(2,
            add_col("full_name"),
            {"type": "transform_data", "table": "users", "transformations": [
                {"column": "full_name", "expression": "first_name || ' ' || last_name"},
                {"column": "age", "expression": "age +* ("},
            ]})
    )
    assert_error(res)
    assert "full_name" not in ws.columns("users")
    assert snapshot(ws) == before
    assert ws.applied_versions() == [1]


def test_transform_expression_referencing_unknown_column_fails(ws):
    seed(ws)
    before = snapshot(ws)
    res = ws.migrate(
        mig(2, {"type": "transform_data", "table": "users", "transformations": [
            {"column": "email", "expression": "no_such_column || 'x'"},
        ]})
    )
    assert_error(res)
    assert snapshot(ws) == before
    assert ws.applied_versions() == [1]


def test_transform_unknown_function_fails(ws):
    seed(ws)
    before = snapshot(ws)
    res = ws.migrate(
        mig(2, {"type": "transform_data", "table": "users", "transformations": [
            {"column": "email", "expression": "definitely_not_a_function(email)"},
        ]})
    )
    assert_error(res)
    assert snapshot(ws) == before
    assert ws.applied_versions() == [1]


@pytest.mark.parametrize("op", [
    {"type": "transform_data", "table": "users"},
    {"type": "transform_data", "table": "users", "transformations": "nope"},
    {"type": "transform_data", "table": "users", "transformations": [{"column": "email"}]},
    {"type": "transform_data", "table": "users", "transformations": [{"expression": "1"}]},
    {"type": "migrate_column_data", "table": "users", "to_column": "email"},
    {"type": "migrate_column_data", "table": "users", "from_column": "email"},
    {"type": "backfill_data", "table": "users", "value": "'x'"},
    {"type": "backfill_data", "column": "email", "value": "'x'"},
])
def test_malformed_data_operations_rejected(ws, op):
    seed(ws)
    before = snapshot(ws)
    res = ws.migrate(mig(2, op))
    assert_error(res)
    assert snapshot(ws) == before
    assert ws.applied_versions() == [1]


# ------------------------------------------------------- migrate_column_data


def test_migrate_column_data_copies_values(ws):
    seed(ws)
    res = ws.migrate(
        mig(2,
            add_col("contact"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": "email", "to_column": "contact"})
    )
    assert_ok(res)
    assert ws.query("SELECT id, email, contact FROM users ORDER BY id") == [
        (1, "ada@x.org", "ada@x.org"), (2, None, None), (3, "grace@x.org", "grace@x.org")
    ]
    evs = ops_events(res)
    assert [e["type"] for e in evs] == ["add_column", "migrate_column_data"]
    assert all(e["table"] == "users" and e["version"] == 2 for e in evs)


def test_migrate_column_data_overwrites_existing_data(ws):
    seed(ws)
    res = ws.migrate(
        mig(2, {"type": "migrate_column_data", "table": "users",
                "from_column": "last_name", "to_column": "first_name"})
    )
    assert_ok(res)
    assert ws.query("SELECT id, first_name, last_name FROM users ORDER BY id") == [
        (1, "Lovelace", "Lovelace"), (2, "Turing", "Turing"), (3, "Hopper", "Hopper")
    ]


def test_migrate_column_data_null_overwrites_without_default(ws):
    seed(ws)
    res = ws.migrate(
        mig(2, {"type": "migrate_column_data", "table": "users",
                "from_column": "email", "to_column": "first_name"})
    )
    assert_ok(res)
    assert ws.query("SELECT id, first_name FROM users ORDER BY id") == [
        (1, "ada@x.org"), (2, None), (3, "grace@x.org")
    ]


def test_migrate_column_data_explicit_null_default(ws):
    seed(ws)
    res = ws.migrate(
        mig(2,
            add_col("contact"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": "email", "to_column": "contact", "default_value": None})
    )
    assert_ok(res)
    assert ws.query("SELECT id, contact FROM users ORDER BY id") == [
        (1, "ada@x.org"), (2, None), (3, "grace@x.org")
    ]


def test_migrate_column_data_default_value_for_null_rows(ws):
    seed(ws)
    res = ws.migrate(
        mig(2,
            add_col("years", "INTEGER"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": "age", "to_column": "years", "default_value": 0})
    )
    assert_ok(res)
    assert ws.query("SELECT id, years FROM users ORDER BY id") == [(1, 36), (2, 41), (3, 0)]


def test_complete_column_migration_example(ws):
    seed(ws)
    res = ws.migrate(
        mig(
            5,
            add_col("email_address"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": "email", "to_column": "email_address"},
            {"type": "drop_column", "table": "users", "column": "email"},
            description="Migrate email to email_address",
        )
    )
    assert_ok(res)
    cols = ws.columns("users")
    assert "email" not in cols
    assert "email_address" in cols
    assert ws.query(
        "SELECT id, first_name, last_name, email_address, age FROM users ORDER BY id"
    ) == [
        (1, "Ada", "Lovelace", "ada@x.org", 36),
        (2, "Alan", "Turing", None, 41),
        (3, "Grace", "Hopper", "grace@x.org", None),
    ]
    evs = ops_events(res)
    assert [e["type"] for e in evs] == ["add_column", "migrate_column_data", "drop_column"]
    assert res.events[-1] == {"event": "migration_complete", "version": 5,
                              "operations_count": 3}
    assert ws.applied_versions() == [1, 5]


@pytest.mark.parametrize("from_col,to_col,missing", [
    ("ghost", "email", "ghost"),
    ("email", "ghost", "ghost"),
])
def test_migrate_column_data_missing_column_fails_and_rolls_back(ws, from_col, to_col, missing):
    seed(ws)
    before = snapshot(ws)
    res = ws.migrate(
        mig(2,
            add_col("contact"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": from_col, "to_column": to_col})
    )
    assert_error(res, missing)
    assert "contact" not in ws.columns("users")
    assert snapshot(ws) == before
    assert ws.applied_versions() == [1]


def test_migrate_column_data_missing_table_fails(ws):
    seed(ws)
    res = ws.migrate(
        mig(2, {"type": "migrate_column_data", "table": "nonexistent",
                "from_column": "a", "to_column": "b"})
    )
    assert_error(res, "nonexistent")
    assert ws.applied_versions() == [1]


def test_migrate_column_data_into_not_null_column_fails_and_rolls_back(ws):
    assert_ok(ws.migrate(mig(1, {"type": "create_table", "table": "users", "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True},
        {"name": "name", "type": "TEXT", "not_null": True},
        {"name": "nick", "type": "TEXT"},
    ]})))
    con = ws.connect()
    con.execute("INSERT INTO users (id, name, nick) VALUES (1, 'a', NULL)")
    con.commit()
    con.close()
    res = ws.migrate(
        mig(2, {"type": "migrate_column_data", "table": "users",
                "from_column": "nick", "to_column": "name"})
    )
    assert_error(res)
    assert ws.query("SELECT id, name, nick FROM users") == [(1, "a", None)]
    assert ws.applied_versions() == [1]


# ------------------------------------------------------------ transactions


def test_failure_after_data_ops_rolls_back_everything(ws):
    seed(ws)
    before = snapshot(ws)
    res = ws.migrate(
        mig(2,
            add_col("full_name"),
            {"type": "transform_data", "table": "users", "transformations": [
                {"column": "full_name", "expression": "first_name || ' ' || last_name"}]},
            {"type": "backfill_data", "table": "users", "column": "email", "value": "'z'"},
            {"type": "drop_column", "table": "users", "column": "ghost"})
    )
    assert_error(res, "ghost")
    assert "full_name" not in ws.columns("users")
    assert snapshot(ws) == before
    assert ws.applied_versions() == [1]


def test_failed_data_migration_can_be_retried(ws):
    seed(ws)
    bad = mig(2, add_col("status"),
              {"type": "backfill_data", "table": "users", "column": "stat", "value": "'a'"})
    assert_error(ws.migrate(bad))
    good = mig(2, add_col("status"),
               {"type": "backfill_data", "table": "users", "column": "status", "value": "'a'"})
    assert_ok(ws.migrate(good))
    assert ws.query("SELECT status FROM users ORDER BY id") == [("a",), ("a",), ("a",)]
    assert ws.applied_versions() == [1, 2]


def test_applied_data_migration_is_skipped(ws):
    seed(ws)
    m = mig(2, {"type": "backfill_data", "table": "users", "column": "age",
                "value": "age + 1", "where": "age IS NOT NULL"})
    assert_ok(ws.migrate(m))
    res = ws.migrate(m)
    assert res.returncode == 0, res.stderr
    assert res.events == [{"event": "migration_skipped", "version": 2,
                           "reason": "already_applied"}]
    # not applied twice
    assert ws.query("SELECT id, age FROM users ORDER BY id") == [(1, 37), (2, 42), (3, None)]
