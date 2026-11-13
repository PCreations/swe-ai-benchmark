"""Acceptance tests for checkpoint 2: data migrations."""
import pytest


def mig(version, ops, description="desc"):
    return {"version": version, "description": description, "operations": ops}


def assert_error(result, *fragments):
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "Error:" in result.stderr
    low = result.stderr.lower()
    for f in fragments:
        assert f.lower() in low, result.stderr


PEOPLE_V1 = mig(1, [{
    "type": "create_table", "table": "users",
    "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
        {"name": "first_name", "type": "TEXT"},
        {"name": "last_name", "type": "TEXT"},
        {"name": "email", "type": "TEXT"},
        {"name": "status", "type": "TEXT"},
        {"name": "age", "type": "INTEGER"},
    ],
}], "Create users")

ROWS = [
    (1, "Ada", "Lovelace", "ada@x.org", None, 36),
    (2, "Alan", "Turing", None, "banned", 41),
    (3, "Grace", None, "grace@x.org", None, None),
]


def setup_people(runner):
    r = runner.migrate(PEOPLE_V1)
    assert r.returncode == 0, r.stderr
    con = runner.connect()
    try:
        con.executemany(
            "INSERT INTO users (id, first_name, last_name, email, status, age) VALUES (?,?,?,?,?,?)",
            ROWS,
        )
        con.commit()
    finally:
        con.close()


def select(runner, sql):
    con = runner.connect()
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def snapshot(runner):
    return (select(runner, "SELECT * FROM users ORDER BY id"),
            [c[1] for c in runner.columns("users")],
            runner.migrations())


def applied_events(runner, r):
    return [e for e in runner.events(r) if e.get("event") == "operation_applied"]


# ---------------------------------------------------------------- backfill_data

def test_backfill_example_add_and_backfill_status(runner):
    r0 = runner.migrate(mig(1, [{
        "type": "create_table", "table": "users",
        "columns": [{"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "name", "type": "TEXT"}],
    }]))
    assert r0.returncode == 0, r0.stderr
    con = runner.connect()
    con.executemany("INSERT INTO users (id, name) VALUES (?, ?)", [(1, "a"), (2, "b")])
    con.commit()
    con.close()
    m = mig(3, [
        {"type": "add_column", "table": "users",
         "column": {"name": "status", "type": "TEXT", "not_null": False}},
        {"type": "backfill_data", "table": "users", "column": "status",
         "value": "'active'", "where": "status IS NULL"},
    ], "Add and backfill status column")
    r = runner.migrate(m)
    assert r.returncode == 0, r.stderr
    assert select(runner, "SELECT id, status FROM users ORDER BY id") == [(1, "active"), (2, "active")]
    assert runner.migrations()[-1] == (3, "Add and backfill status column")
    evs = runner.events(r)
    applied = applied_events(runner, r)
    assert [(e["type"], e["table"]) for e in applied] == [
        ("add_column", "users"), ("backfill_data", "users")]
    assert all(e.get("version") == 3 for e in applied)
    assert evs[-1] == {"event": "migration_complete", "version": 3, "operations_count": 2}


def test_backfill_where_only_matching_rows(runner):
    setup_people(runner)
    r = runner.migrate(mig(2, [{"type": "backfill_data", "table": "users", "column": "status",
                                "value": "'active'", "where": "status IS NULL"}]))
    assert r.returncode == 0, r.stderr
    assert select(runner, "SELECT id, status FROM users ORDER BY id") == [
        (1, "active"), (2, "banned"), (3, "active")]


def test_backfill_without_where_updates_all_rows(runner):
    setup_people(runner)
    r = runner.migrate(mig(2, [{"type": "backfill_data", "table": "users", "column": "status",
                                "value": "'pending'"}]))
    assert r.returncode == 0, r.stderr
    assert select(runner, "SELECT status FROM users ORDER BY id") == [
        ("pending",), ("pending",), ("pending",)]


def test_backfill_with_sql_expression(runner):
    setup_people(runner)
    r = runner.migrate(mig(2, [{"type": "backfill_data", "table": "users", "column": "status",
                                "value": "upper(first_name) || '-' || id"}]))
    assert r.returncode == 0, r.stderr
    assert select(runner, "SELECT status FROM users ORDER BY id") == [
        ("ADA-1",), ("ALAN-2",), ("GRACE-3",)]


def test_backfill_numeric_expression_with_where(runner):
    setup_people(runner)
    r = runner.migrate(mig(2, [{"type": "backfill_data", "table": "users", "column": "age",
                                "value": "coalesce(age, 0) + 1", "where": "id >= 2"}]))
    assert r.returncode == 0, r.stderr
    assert select(runner, "SELECT age FROM users ORDER BY id") == [(36,), (42,), (1,)]


def test_backfill_missing_column_errors(runner):
    setup_people(runner)
    before = snapshot(runner)
    r = runner.migrate(mig(2, [{"type": "backfill_data", "table": "users", "column": "ghost",
                                "value": "'x'"}]))
    assert_error(r, "ghost")
    assert snapshot(runner) == before


def test_backfill_missing_table_errors(runner):
    setup_people(runner)
    r = runner.migrate(mig(2, [{"type": "backfill_data", "table": "nonexistent", "column": "status",
                                "value": "'x'"}]))
    assert_error(r, "nonexistent")
    assert runner.migrations() == [(1, "Create users")]


def test_backfill_invalid_expression_errors(runner):
    setup_people(runner)
    before = snapshot(runner)
    r = runner.migrate(mig(2, [{"type": "backfill_data", "table": "users", "column": "status",
                                "value": "'a' ||| (("}]))
    assert_error(r)
    assert snapshot(runner) == before


def test_backfill_invalid_where_errors(runner):
    setup_people(runner)
    before = snapshot(runner)
    r = runner.migrate(mig(2, [{"type": "backfill_data", "table": "users", "column": "status",
                                "value": "'x'", "where": "no_such_col = 1"}]))
    assert_error(r)
    assert snapshot(runner) == before


def test_backfill_null_into_not_null_column_errors(runner):
    r0 = runner.migrate(mig(1, [{
        "type": "create_table", "table": "t",
        "columns": [{"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "v", "type": "TEXT", "not_null": True}],
    }]))
    assert r0.returncode == 0, r0.stderr
    con = runner.connect()
    con.execute("INSERT INTO t (id, v) VALUES (1, 'keep')")
    con.commit()
    con.close()
    r = runner.migrate(mig(2, [{"type": "backfill_data", "table": "t", "column": "v", "value": "NULL"}]))
    assert_error(r)
    assert select(runner, "SELECT id, v FROM t") == [(1, "keep")]
    assert [v for v, _ in runner.migrations()] == [1]


def test_backfill_missing_column_field_is_error(runner):
    setup_people(runner)
    r = runner.migrate(mig(2, [{"type": "backfill_data", "table": "users", "value": "'x'"}]))
    assert_error(r)
    assert [v for v, _ in runner.migrations()] == [1]


# ---------------------------------------------------------------- transform_data

def test_transform_example_full_name(runner):
    setup_people(runner)
    m = mig(4, [
        {"type": "add_column", "table": "users",
         "column": {"name": "full_name", "type": "TEXT", "not_null": False}},
        {"type": "transform_data", "table": "users",
         "transformations": [{"column": "full_name", "expression": "first_name || ' ' || last_name"}]},
    ], "Compute full_name from first and last")
    r = runner.migrate(m)
    assert r.returncode == 0, r.stderr
    # NULL last_name propagates as NULL under SQL semantics
    assert select(runner, "SELECT id, full_name FROM users ORDER BY id") == [
        (1, "Ada Lovelace"), (2, "Alan Turing"), (3, None)]
    applied = applied_events(runner, r)
    assert [(e["type"], e["table"]) for e in applied] == [
        ("add_column", "users"), ("transform_data", "users")]
    assert runner.events(r)[-1] == {"event": "migration_complete", "version": 4, "operations_count": 2}
    assert runner.migrations()[-1] == (4, "Compute full_name from first and last")


def test_transform_updates_existing_column(runner):
    setup_people(runner)
    r = runner.migrate(mig(2, [{"type": "transform_data", "table": "users", "transformations": [
        {"column": "email", "expression": "lower(first_name) || '@example.com'"}]}]))
    assert r.returncode == 0, r.stderr
    assert select(runner, "SELECT email FROM users ORDER BY id") == [
        ("ada@example.com",), ("alan@example.com",), ("grace@example.com",)]


def test_transform_multiple_applied_in_order(runner):
    setup_people(runner)
    r = runner.migrate(mig(2, [{"type": "transform_data", "table": "users", "transformations": [
        {"column": "status", "expression": "upper(first_name)"},
        {"column": "email", "expression": "status || '!'"},
        {"column": "age", "expression": "length(email)"},
    ]}]))
    assert r.returncode == 0, r.stderr
    assert select(runner, "SELECT status, email, age FROM users ORDER BY id") == [
        ("ADA", "ADA!", 4), ("ALAN", "ALAN!", 5), ("GRACE", "GRACE!", 6)]


def test_transform_handles_null_with_coalesce(runner):
    setup_people(runner)
    r = runner.migrate(mig(2, [{"type": "transform_data", "table": "users", "transformations": [
        {"column": "status", "expression": "coalesce(last_name, 'unknown')"}]}]))
    assert r.returncode == 0, r.stderr
    assert select(runner, "SELECT status FROM users ORDER BY id") == [
        ("Lovelace",), ("Turing",), ("unknown",)]


def test_transform_creates_missing_column(runner):
    setup_people(runner)
    r = runner.migrate(mig(2, [{"type": "transform_data", "table": "users", "transformations": [
        {"column": "display", "expression": "first_name || '#' || id"}]}]))
    assert r.returncode == 0, r.stderr
    assert "display" in [c[1] for c in runner.columns("users")]
    assert select(runner, "SELECT display FROM users ORDER BY id") == [
        ("Ada#1",), ("Alan#2",), ("Grace#3",)]


def test_transform_missing_table_errors(runner):
    setup_people(runner)
    r = runner.migrate(mig(2, [{"type": "transform_data", "table": "nonexistent", "transformations": [
        {"column": "x", "expression": "1"}]}]))
    assert_error(r, "nonexistent")
    assert "nonexistent" not in runner.tables()
    assert [v for v, _ in runner.migrations()] == [1]


def test_transform_invalid_expression_errors(runner):
    setup_people(runner)
    before = snapshot(runner)
    r = runner.migrate(mig(2, [{"type": "transform_data", "table": "users", "transformations": [
        {"column": "status", "expression": "first_name +* )("}]}]))
    assert_error(r)
    assert snapshot(runner) == before


def test_transform_expression_unknown_column_errors(runner):
    setup_people(runner)
    before = snapshot(runner)
    r = runner.migrate(mig(2, [{"type": "transform_data", "table": "users", "transformations": [
        {"column": "status", "expression": "no_such_column || 'x'"}]}]))
    assert_error(r)
    assert snapshot(runner) == before


def test_transform_later_failure_rolls_back_earlier_transformations(runner):
    setup_people(runner)
    before = snapshot(runner)
    r = runner.migrate(mig(2, [{"type": "transform_data", "table": "users", "transformations": [
        {"column": "status", "expression": "'changed'"},
        {"column": "email", "expression": "bogus_fn_xyz(email)"},
    ]}]))
    assert_error(r)
    assert snapshot(runner) == before


def test_transform_missing_transformations_is_error(runner):
    setup_people(runner)
    r = runner.migrate(mig(2, [{"type": "transform_data", "table": "users"}]))
    assert_error(r)
    assert [v for v, _ in runner.migrations()] == [1]


# ---------------------------------------------------------------- migrate_column_data

def test_migrate_column_data_overwrites_target(runner):
    setup_people(runner)
    r = runner.migrate(mig(2, [{"type": "migrate_column_data", "table": "users",
                                "from_column": "first_name", "to_column": "status"}]))
    assert r.returncode == 0, r.stderr
    assert select(runner, "SELECT status FROM users ORDER BY id") == [("Ada",), ("Alan",), ("Grace",)]
    applied = applied_events(runner, r)
    assert [(e["type"], e["table"]) for e in applied] == [("migrate_column_data", "users")]
    assert runner.events(r)[-1] == {"event": "migration_complete", "version": 2, "operations_count": 1}


def test_migrate_column_data_null_without_default_stays_null(runner):
    setup_people(runner)
    r = runner.migrate(mig(2, [{"type": "migrate_column_data", "table": "users",
                                "from_column": "last_name", "to_column": "status"}]))
    assert r.returncode == 0, r.stderr
    # row 2 had 'banned' which is overwritten; row 3 has NULL source
    assert select(runner, "SELECT status FROM users ORDER BY id") == [("Lovelace",), ("Turing",), (None,)]


def test_migrate_column_data_explicit_null_default(runner):
    setup_people(runner)
    r = runner.migrate(mig(2, [{"type": "migrate_column_data", "table": "users",
                                "from_column": "email", "to_column": "status",
                                "default_value": None}]))
    assert r.returncode == 0, r.stderr
    assert select(runner, "SELECT status FROM users ORDER BY id") == [
        ("ada@x.org",), (None,), ("grace@x.org",)]


def test_migrate_column_data_default_value_for_nulls(runner):
    setup_people(runner)
    r = runner.migrate(mig(2, [{"type": "migrate_column_data", "table": "users",
                                "from_column": "age", "to_column": "status",
                                "default_value": 0}]))
    assert r.returncode == 0, r.stderr
    rows = select(runner, "SELECT status FROM users ORDER BY id")
    # status is TEXT, so integer values get TEXT affinity
    assert [str(v[0]) for v in rows] == ["36", "41", "0"]


def test_complete_column_migration_example(runner):
    setup_people(runner)
    m = mig(5, [
        {"type": "add_column", "table": "users",
         "column": {"name": "email_address", "type": "TEXT", "not_null": False}},
        {"type": "migrate_column_data", "table": "users",
         "from_column": "email", "to_column": "email_address"},
        {"type": "drop_column", "table": "users", "column": "email"},
    ], "Migrate email to email_address")
    r = runner.migrate(m)
    assert r.returncode == 0, r.stderr
    cols = [c[1] for c in runner.columns("users")]
    assert "email" not in cols and "email_address" in cols
    assert select(runner, "SELECT id, email_address, first_name FROM users ORDER BY id") == [
        (1, "ada@x.org", "Ada"), (2, None, "Alan"), (3, "grace@x.org", "Grace")]
    applied = applied_events(runner, r)
    assert [e["type"] for e in applied] == ["add_column", "migrate_column_data", "drop_column"]
    assert runner.events(r)[-1] == {"event": "migration_complete", "version": 5, "operations_count": 3}
    assert runner.migrations()[-1] == (5, "Migrate email to email_address")


@pytest.mark.parametrize("from_col,to_col,missing", [
    ("ghost", "status", "ghost"),
    ("email", "phantom", "phantom"),
])
def test_migrate_column_data_missing_column_errors(runner, from_col, to_col, missing):
    setup_people(runner)
    before = snapshot(runner)
    r = runner.migrate(mig(2, [{"type": "migrate_column_data", "table": "users",
                                "from_column": from_col, "to_column": to_col}]))
    assert_error(r, missing)
    assert snapshot(runner) == before


def test_migrate_column_data_missing_table_errors(runner):
    setup_people(runner)
    r = runner.migrate(mig(2, [{"type": "migrate_column_data", "table": "nonexistent",
                                "from_column": "a", "to_column": "b"}]))
    assert_error(r, "nonexistent")
    assert [v for v, _ in runner.migrations()] == [1]


def test_migrate_column_data_null_into_not_null_errors(runner):
    r0 = runner.migrate(mig(1, [{
        "type": "create_table", "table": "t",
        "columns": [{"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "src", "type": "TEXT"},
                    {"name": "dst", "type": "TEXT", "not_null": True}],
    }]))
    assert r0.returncode == 0, r0.stderr
    con = runner.connect()
    con.executemany("INSERT INTO t (id, src, dst) VALUES (?, ?, ?)", [(1, "a", "x"), (2, None, "y")])
    con.commit()
    con.close()
    r = runner.migrate(mig(2, [{"type": "migrate_column_data", "table": "t",
                                "from_column": "src", "to_column": "dst"}]))
    assert_error(r)
    assert select(runner, "SELECT id, src, dst FROM t ORDER BY id") == [(1, "a", "x"), (2, None, "y")]
    assert [v for v, _ in runner.migrations()] == [1]


# ---------------------------------------------------------------- transactions

def test_failure_rolls_back_whole_migration_including_schema(runner):
    setup_people(runner)
    before = snapshot(runner)
    m = mig(2, [
        {"type": "add_column", "table": "users",
         "column": {"name": "nickname", "type": "TEXT", "not_null": False}},
        {"type": "backfill_data", "table": "users", "column": "nickname", "value": "first_name"},
        {"type": "transform_data", "table": "users", "transformations": [
            {"column": "status", "expression": "'migrated'"}]},
        {"type": "migrate_column_data", "table": "users",
         "from_column": "does_not_exist", "to_column": "status"},
    ])
    r = runner.migrate(m)
    assert_error(r, "does_not_exist")
    assert snapshot(runner) == before
    assert not any(e.get("event") == "migration_complete" for e in runner.events(r))


def test_data_ops_after_rollback_can_be_retried(runner):
    setup_people(runner)
    bad = mig(2, [
        {"type": "backfill_data", "table": "users", "column": "status", "value": "'x'"},
        {"type": "backfill_data", "table": "users", "column": "ghost", "value": "'x'"},
    ])
    assert runner.migrate(bad).returncode == 1
    good = mig(2, [{"type": "backfill_data", "table": "users", "column": "status", "value": "'x'"}])
    r = runner.migrate(good)
    assert r.returncode == 0, r.stderr
    assert select(runner, "SELECT DISTINCT status FROM users") == [("x",)]
    assert [v for v, _ in runner.migrations()] == [1, 2]


def test_data_migration_skipped_when_already_applied(runner):
    setup_people(runner)
    m = mig(2, [{"type": "backfill_data", "table": "users", "column": "age", "value": "coalesce(age, 0) + 10"}])
    assert runner.migrate(m).returncode == 0
    r = runner.migrate(m)
    assert r.returncode == 0, r.stderr
    assert runner.events(r) == [{"event": "migration_skipped", "version": 2, "reason": "already_applied"}]
    assert select(runner, "SELECT age FROM users ORDER BY id") == [(46,), (51,), (10,)]
