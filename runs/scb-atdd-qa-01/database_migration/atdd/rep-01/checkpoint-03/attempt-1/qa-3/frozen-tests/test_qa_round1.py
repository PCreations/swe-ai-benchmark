"""Regression tests for QA round 1 of checkpoint 2."""

from conftest import query, table_info
from test_data_migrations import add_col, assert_error, assert_success, mig, versions  # noqa: F401
from test_data_migrations import db  # noqa: F401  (fixture)


def test_qa_transform_data_event_format(migrate, db):
    m = mig(2, add_col("full_name"),
            {"type": "transform_data", "table": "users",
             "transformations": [
                 {"column": "full_name", "expression": "first_name || ' ' || last_name"}]})
    r = migrate(m)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "add_column", "table": "users",
         "column": "full_name", "version": 2},
        {"event": "operation_applied", "type": "transform_data", "table": "users",
         "version": 2},
        {"event": "migration_complete", "version": 2, "operations_count": 2},
    ]


def test_qa_transformations_applied_in_order_event_format(migrate, db):
    m = mig(2, add_col("full_name"),
            {"type": "transform_data", "table": "users",
             "transformations": [
                 {"column": "full_name", "expression": "first_name"},
                 {"column": "full_name", "expression": "full_name || ' ' || last_name"},
             ]})
    r = migrate(m)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "add_column", "table": "users",
         "column": "full_name", "version": 2},
        {"event": "operation_applied", "type": "transform_data", "table": "users",
         "version": 2},
        {"event": "migration_complete", "version": 2, "operations_count": 2},
    ]
    assert query(db, "SELECT full_name FROM users ORDER BY id") == [
        ("Ada Lovelace",), ("Alan Turing",), ("Grace Hopper",)]


def test_qa_migrate_column_default_value_is_sql_expression(migrate, db):
    m = mig(2, add_col("contact"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": "email", "to_column": "contact",
             "default_value": "'unknown'"})
    assert_success(migrate(m), 2, 2)
    assert query(db, "SELECT id, email, contact FROM users ORDER BY id") == [
        (1, "ada@x", "ada@x"), (2, None, "unknown"), (3, "grace@x", "grace@x")]


def test_qa_transform_target_column_not_exists_fails(migrate, db):
    m = mig(2, {"type": "transform_data", "table": "users",
                "transformations": [{"column": "nickname", "expression": "first_name"}]})
    r = migrate(m)
    assert_error(r, "nickname")
    assert r.stdout.strip() == ""
    assert "nickname" not in [c[1] for c in table_info(db, "users")]
    assert versions(db) == [1]
