"""QA round 1 regressions for Checkpoint 2.

The operation_applied event of migrate_column_data must describe the data
movement: it reports the source and destination columns as `from_column` and
`to_column` (instead of a single `column` key).
"""

from test_data_migrations import ROWS, add_col, assert_error, assert_ok, mig, ops_events, seed, snapshot


def mcd_event(version, from_col, to_col, table="users"):
    return {
        "event": "operation_applied",
        "type": "migrate_column_data",
        "table": table,
        "from_column": from_col,
        "to_column": to_col,
        "version": version,
    }


def add_event(version, column, table="users"):
    return {"event": "operation_applied", "type": "add_column", "table": table,
            "column": column, "version": version}


def test_qa_migrate_column_data_event(ws):
    seed(ws)
    res = ws.migrate(
        mig(2,
            add_col("new_email"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": "email", "to_column": "new_email"})
    )
    assert_ok(res)
    assert ops_events(res) == [add_event(2, "new_email"), mcd_event(2, "email", "new_email")]
    assert res.events[-1] == {"event": "migration_complete", "version": 2, "operations_count": 2}
    assert ws.query("SELECT id, new_email FROM users ORDER BY id") == [
        (1, "ada@x.org"), (2, None), (3, "grace@x.org")
    ]


def test_qa_complete_column_migration_events(ws):
    seed(ws)
    res = ws.migrate(
        mig(5,
            add_col("email_address"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": "email", "to_column": "email_address"},
            {"type": "drop_column", "table": "users", "column": "email"},
            description="Migrate email to email_address")
    )
    assert_ok(res)
    assert ops_events(res) == [
        add_event(5, "email_address"),
        mcd_event(5, "email", "email_address"),
        {"event": "operation_applied", "type": "drop_column", "table": "users",
         "column": "email", "version": 5},
    ]
    assert res.events[-1] == {"event": "migration_complete", "version": 5, "operations_count": 3}
    assert ws.query("SELECT id, email_address FROM users ORDER BY id") == [
        (1, "ada@x.org"), (2, None), (3, "grace@x.org")
    ]


def test_qa_migrate_column_data_default_value_for_null_event(ws):
    seed(ws)
    res = ws.migrate(
        mig(2,
            add_col("new_email"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": "email", "to_column": "new_email",
             # default_value strings are SQL expressions (QA round 2), so the
             # constant is written as a quoted SQL string literal.
             "default_value": "'unknown@x.org'"})
    )
    assert_ok(res)
    assert ops_events(res) == [add_event(2, "new_email"), mcd_event(2, "email", "new_email")]
    assert ws.query("SELECT id, new_email FROM users ORDER BY id") == [
        (1, "ada@x.org"), (2, "unknown@x.org"), (3, "grace@x.org")
    ]


def test_qa_migrate_column_data_null_without_default_event(ws):
    seed(ws)
    con = ws.connect()
    try:
        con.execute("ALTER TABLE users ADD COLUMN new_email TEXT")
        con.execute("UPDATE users SET new_email = 'old'")
        con.commit()
    finally:
        con.close()
    res = ws.migrate(
        mig(2, {"type": "migrate_column_data", "table": "users",
                "from_column": "email", "to_column": "new_email"})
    )
    assert_ok(res)
    assert ops_events(res) == [mcd_event(2, "email", "new_email")]
    assert res.events[-1] == {"event": "migration_complete", "version": 2, "operations_count": 1}
    assert ws.query("SELECT id, new_email FROM users ORDER BY id") == [
        (1, "ada@x.org"), (2, None), (3, "grace@x.org")
    ]


def test_qa_migrate_column_data_overwrites_existing_values_event(ws):
    seed(ws)
    res = ws.migrate(
        mig(2, {"type": "migrate_column_data", "table": "users",
                "from_column": "first_name", "to_column": "email"})
    )
    assert_ok(res)
    assert ops_events(res) == [mcd_event(2, "first_name", "email")]
    assert res.events[-1] == {"event": "migration_complete", "version": 2, "operations_count": 1}
    assert ws.query("SELECT id, email FROM users ORDER BY id") == [
        (r[0], r[1]) for r in ROWS
    ]


def test_qa_transform_target_column_not_exists(ws):
    seed(ws)
    before = snapshot(ws)
    res = ws.migrate(
        mig(2, {"type": "transform_data", "table": "users", "transformations": [
            {"column": "full_name", "expression": "first_name || ' ' || last_name"},
        ]})
    )
    assert_error(res, "full_name")
    assert "full_name" not in ws.columns("users")
    assert snapshot(ws) == before
    assert ws.applied_versions() == [1]
