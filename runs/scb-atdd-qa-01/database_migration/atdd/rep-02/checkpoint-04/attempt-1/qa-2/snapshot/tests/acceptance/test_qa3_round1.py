"""QA round 1 (checkpoint 3): "foreign keys disabled during drop column".

Checkpoint 1 regression: drop_column recreates the table, which must be done
with foreign key enforcement disabled, and the recreated table must keep every
foreign key (and check constraint) it had, including unnamed, column-level
`REFERENCES` clauses created outside the tool. Dropping a column must neither
cascade into dependent tables nor silently strip referential integrity.
"""

import sqlite3

import pytest

from conftest import USERS_V1


def mig(version, *ops):
    return {"version": version, "description": f"v{version}", "operations": list(ops)}


def assert_ok(res):
    assert res.returncode == 0, res.stderr
    assert res.events[-1]["event"] == "migration_complete", res.stdout


def exec_sql(ws, script):
    con = sqlite3.connect(str(ws.db))
    try:
        con.executescript(script)
        con.commit()
    finally:
        con.close()


def fk_list(ws, table):
    return [
        (r[2], r[3], r[4], r[6])  # parent table, from, to, on_delete
        for r in ws.query(f"PRAGMA foreign_key_list({table})")
    ]


def seed_raw(ws):
    exec_sql(ws, """
        CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, age INTEGER);
        CREATE TABLE posts (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title TEXT,
            extra TEXT
        );
        INSERT INTO users VALUES (1, 'a', 30), (2, 'b', 40);
        INSERT INTO posts VALUES (1, 1, 't1', 'x'), (2, 2, 't2', 'y');
    """)


def test_qa_drop_column_keeps_unnamed_column_level_foreign_key(ws):
    seed_raw(ws)
    res = ws.migrate(mig(1, {"type": "drop_column", "table": "posts", "column": "extra"}))
    assert_ok(res)
    assert ws.query("SELECT id, user_id, title FROM posts ORDER BY id") == [
        (1, 1, "t1"), (2, 2, "t2")]
    assert fk_list(ws, "posts") == [("users", "user_id", "id", "CASCADE")]


def test_qa_drop_column_foreign_key_still_enforced_afterwards(ws):
    seed_raw(ws)
    assert_ok(ws.migrate(mig(1, {"type": "drop_column", "table": "posts", "column": "extra"})))
    con = sqlite3.connect(str(ws.db))
    try:
        con.execute("PRAGMA foreign_keys = ON")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO posts (id, user_id, title) VALUES (3, 999, 't3')")
    finally:
        con.close()


def test_qa_drop_column_on_parent_does_not_cascade_to_children(ws):
    seed_raw(ws)
    res = ws.migrate(mig(1, {"type": "drop_column", "table": "users", "column": "age"}))
    assert_ok(res)
    assert ws.query("SELECT id, name FROM users ORDER BY id") == [(1, "a"), (2, "b")]
    assert ws.query("SELECT id, user_id, title, extra FROM posts ORDER BY id") == [
        (1, 1, "t1", "x"), (2, 2, "t2", "y")]
    assert fk_list(ws, "posts") == [("users", "user_id", "id", "CASCADE")]


def test_qa_drop_column_keeps_tool_created_foreign_key_and_children(ws):
    assert_ok(ws.migrate(USERS_V1))
    assert_ok(ws.migrate(mig(2,
        {"type": "add_column", "table": "users",
         "column": {"name": "age", "type": "INTEGER"}},
        {"type": "create_table", "table": "posts", "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "user_id", "type": "INTEGER", "not_null": True},
            {"name": "note", "type": "TEXT"}]},
        {"type": "add_foreign_key", "table": "posts", "name": "fk_posts_user_id",
         "columns": ["user_id"], "references": {"table": "users", "columns": ["id"]},
         "on_delete": "CASCADE"})))
    exec_sql(ws, """
        INSERT INTO users (id, email, name, age) VALUES (1, 'a@x', 'A', 1);
        INSERT INTO posts (id, user_id, note) VALUES (1, 1, 'n');
    """)
    assert_ok(ws.migrate(mig(3, {"type": "drop_column", "table": "users", "column": "age"})))
    assert_ok(ws.migrate(mig(4, {"type": "drop_column", "table": "posts", "column": "note"})))
    assert ws.query("SELECT id, user_id FROM posts") == [(1, 1)]
    assert fk_list(ws, "posts") == [("users", "user_id", "id", "CASCADE")]


def test_qa_drop_column_keeps_unnamed_table_level_foreign_key(ws):
    exec_sql(ws, """
        CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE posts (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            extra TEXT,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        INSERT INTO users VALUES (1, 'a');
        INSERT INTO posts VALUES (1, 1, 'x');
    """)
    assert_ok(ws.migrate(mig(1, {"type": "drop_column", "table": "posts", "column": "extra"})))
    assert ws.query("SELECT id, user_id FROM posts") == [(1, 1)]
    assert fk_list(ws, "posts") == [("users", "user_id", "id", "CASCADE")]
