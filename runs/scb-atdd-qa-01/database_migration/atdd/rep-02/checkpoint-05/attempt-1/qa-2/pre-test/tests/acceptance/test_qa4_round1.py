"""QA round 1 (checkpoint 4) regressions.

Rollback reads the `_migrations.operations` metadata. Besides what the tool
stores itself, it must accept metadata written in the form the specification
describes:

* `original_definition` of dropped objects expressed with the same fields as
  the operation that creates them (columns / references for a foreign key,
  expression for a check constraint, table / columns / unique for an index),
  without any raw SQL;
* a stored migration object carrying `operations` and `rollback_operations`
  (explicit rollback).

Rollback must never crash with a traceback.

Checkpoint 1 regression "foreign keys disabled during drop column": the table
rebuild performed by drop_column must keep table-level UNIQUE constraints;
otherwise a child foreign key referencing those columns breaks.
"""

import json
import sqlite3

from conftest import USERS_V1  # noqa: F401


def mig(version, *ops):
    return {"version": version, "description": f"v{version}", "operations": list(ops)}


def assert_migrated(res):
    assert res.returncode == 0, res.stderr
    assert res.events[-1]["event"] == "migration_complete", res.stdout


def assert_rolled_back(res, versions, final):
    assert res.returncode == 0, res.stderr
    assert "Traceback" not in res.stderr
    assert res.events[-1] == {"event": "rollback_finished",
                              "versions_rolled_back": versions,
                              "final_version": final}, res.stdout


def base_schema(ws):
    assert_migrated(ws.migrate(mig(
        1,
        {"type": "create_table", "table": "users", "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "email", "type": "TEXT"},
            {"name": "age", "type": "INTEGER"},
        ]},
        {"type": "create_table", "table": "posts", "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "user_id", "type": "INTEGER"},
        ]},
    )))


def store(ws, version, description, operations):
    con = sqlite3.connect(str(ws.db))
    try:
        con.execute(
            "INSERT INTO _migrations (version, description, operations) VALUES (?, ?, ?)",
            (version, description, json.dumps(operations)),
        )
        con.commit()
    finally:
        con.close()


def insert(ws, sql, params=()):
    con = sqlite3.connect(str(ws.db))
    try:
        con.execute(sql, params)
        con.commit()
    except sqlite3.IntegrityError:
        con.close()
        return False
    con.close()
    return True


# ---------------------------------------------------------- explicit rollback


def test_qa4_explicit_rollback_from_stored_migration_object(ws):
    base_schema(ws)
    insert(ws, "ALTER TABLE users ADD COLUMN full_name TEXT")
    store(ws, 2, "Add and compute full_name", {
        "operations": [
            {"type": "add_column", "table": "users",
             "column": {"name": "full_name", "type": "TEXT", "not_null": False}},
            {"type": "transform_data", "table": "users",
             "transformations": [{"column": "full_name", "expression": "email"}]},
        ],
        "rollback_operations": [
            {"type": "drop_column", "table": "users", "column": "full_name"},
        ],
    })
    res = ws.run("rollback", ws.db)
    assert_rolled_back(res, [2], 1)
    assert res.events == [
        {"event": "rollback_started", "version": 2, "description": "Add and compute full_name"},
        {"event": "operation_rolled_back", "type": "drop_column", "table": "users",
         "column": "full_name", "version": 2},
        {"event": "rollback_complete", "version": 2},
        {"event": "rollback_finished", "versions_rolled_back": [2], "final_version": 1},
    ]
    assert "full_name" not in ws.columns("users")
    assert ws.applied_versions() == [1]


# ------------------------------------------- spec-style original definitions


def test_qa4_rollback_drop_check_constraint_from_expression(ws):
    base_schema(ws)
    store(ws, 2, "Drop age check", [
        {"type": "drop_check_constraint", "table": "users", "name": "chk_age",
         "original_definition": {"name": "chk_age", "expression": "age >= 0"}},
    ])
    res = ws.run("rollback", ws.db)
    assert_rolled_back(res, [2], 1)
    assert ws.applied_versions() == [1]
    assert insert(ws, "INSERT INTO users (id, email, age) VALUES (1, 'a@x', 5)")
    assert not insert(ws, "INSERT INTO users (id, email, age) VALUES (2, 'b@x', -1)")


def test_qa4_rollback_drop_foreign_key_from_structured_definition(ws):
    base_schema(ws)
    store(ws, 2, "Drop posts fk", [
        {"type": "drop_foreign_key", "table": "posts", "name": "fk_posts_user_id",
         "original_definition": {
             "name": "fk_posts_user_id",
             "columns": ["user_id"],
             "references": {"table": "users", "columns": ["id"]},
         }},
    ])
    res = ws.run("rollback", ws.db)
    assert_rolled_back(res, [2], 1)
    assert ws.applied_versions() == [1]
    fks = ws.query("PRAGMA foreign_key_list(posts)")
    assert [(r[2], r[3], r[4]) for r in fks] == [("users", "user_id", "id")]


def test_qa4_rollback_drop_index_from_structured_definition(ws):
    base_schema(ws)
    store(ws, 2, "Drop email index", [
        {"type": "drop_index", "name": "idx_users_email",
         "original_definition": {"name": "idx_users_email", "table": "users",
                                 "columns": ["email"], "unique": True}},
    ])
    res = ws.run("rollback", ws.db)
    assert_rolled_back(res, [2], 1)
    assert ws.applied_versions() == [1]
    rows = ws.query("SELECT tbl_name FROM sqlite_master WHERE type='index' AND name='idx_users_email'")
    assert rows == [("users",)]
    assert insert(ws, "INSERT INTO users (id, email) VALUES (1, 'a@x')")
    assert not insert(ws, "INSERT INTO users (id, email) VALUES (2, 'a@x')")


# ---------------------------------------- checkpoint 1: drop column rebuild


def test_qa4_drop_column_keeps_composite_unique_referenced_by_child_fk(ws):
    con = sqlite3.connect(str(ws.db))
    con.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY, a TEXT, b TEXT, extra TEXT, UNIQUE (a, b));
        CREATE TABLE posts (id INTEGER PRIMARY KEY, ua TEXT, ub TEXT,
            FOREIGN KEY (ua, ub) REFERENCES users (a, b) ON DELETE CASCADE);
        INSERT INTO users VALUES (1, 'x', 'y', 'e');
        INSERT INTO posts VALUES (1, 'x', 'y');
    """)
    con.commit()
    con.close()

    assert_migrated(ws.migrate(mig(1, {"type": "drop_column", "table": "users",
                                       "column": "extra"})))
    assert set(ws.columns("users")) == {"id", "a", "b"}
    assert ws.query("SELECT id, ua, ub FROM posts") == [(1, "x", "y")]

    con = sqlite3.connect(str(ws.db))
    try:
        con.execute("PRAGMA foreign_keys = ON")
        # The child FK must still be usable (no "foreign key mismatch").
        assert con.execute("PRAGMA foreign_key_check").fetchall() == []
        try:
            con.execute("INSERT INTO users (id, a, b) VALUES (2, 'x', 'y')")
            duplicate_accepted = True
        except sqlite3.IntegrityError:
            duplicate_accepted = False
        assert not duplicate_accepted, "UNIQUE (a, b) was lost by drop_column"
    finally:
        con.close()
