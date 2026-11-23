"""Additional checkpoint 3 tests: circular FKs, drop_column with constraints, FK checks."""

import sqlite3

import pytest

from conftest import execute, query
from test_constraints import (assert_error, assert_success, check, db, fk, fk_list,  # noqa: F401
                              mig, versions)


def test_circular_foreign_key_dependency_fails(migrate, db):
    m = mig(2, {"type": "add_column", "table": "users",
                "column": {"name": "fav_post", "type": "INTEGER"}})
    assert_success(migrate(m), 2, 1)
    assert_success(migrate(mig(3, fk())), 3, 1)
    r = migrate(mig(4, fk(name="fk_users_fav_post", table="users", columns=["fav_post"],
                          ref_table="posts", ref_columns=["id"])))
    assert_error(r, "circular")
    assert fk_list(db, "users") == []
    assert versions(db) == [1, 2, 3]


def test_self_referencing_foreign_key_allowed(migrate, db):
    m = mig(2, {"type": "add_column", "table": "users",
                "column": {"name": "manager_id", "type": "INTEGER"}},
            fk(name="fk_users_manager", table="users", columns=["manager_id"],
               ref_table="users", ref_columns=["id"]))
    assert_success(migrate(m), 2, 2)
    assert [(f[2], f[3]) for f in fk_list(db, "users")] == [("users", "manager_id")]


def test_drop_column_keeps_unrelated_constraints(migrate, db):
    m = mig(2, fk(on_delete="CASCADE"),
            check("chk_posts_title", "length(title) > 0", table="posts"))
    assert_success(migrate(m), 2, 2)
    assert_success(migrate(mig(3, {"type": "drop_column", "table": "posts",
                                   "column": "created_at"})), 3, 1)
    assert [(f[2], f[3]) for f in fk_list(db, "posts")] == [("users", "user_id")]
    with pytest.raises(sqlite3.IntegrityError):
        execute(db, "INSERT INTO posts (user_id, title) VALUES (1, '')")


def test_drop_column_removes_constraints_on_that_column(migrate, db):
    assert_success(migrate(mig(2, check("chk_users_age", "age >= 0"))), 2, 1)
    assert_success(migrate(mig(3, {"type": "drop_column", "table": "users",
                                   "column": "age"})), 3, 1)
    assert_success(migrate(mig(4, check("chk_users_age", "length(name) > 0"))), 4, 1)


def test_data_operation_breaking_foreign_key_rolls_back(migrate, db):
    assert_success(migrate(mig(2, fk())), 2, 1)
    r = migrate(mig(3, {"type": "backfill_data", "table": "posts", "column": "user_id",
                        "value": 999}))
    assert_error(r, "foreign key violation")
    assert query(db, "SELECT DISTINCT user_id FROM posts ORDER BY user_id") == [(1,), (3,)]
    assert versions(db) == [1, 2]


def test_foreign_key_to_non_unique_column_fails(migrate, db):
    r = migrate(mig(2, fk(columns=["user_id"], ref_columns=["age"])))
    assert_error(r)
    assert fk_list(db, "posts") == []


def test_invalid_check_expression_fails(migrate, db):
    r = migrate(mig(2, check("chk_bad", "nonexistent_col > 0")))
    assert_error(r, "chk_bad")
    assert versions(db) == [1]
