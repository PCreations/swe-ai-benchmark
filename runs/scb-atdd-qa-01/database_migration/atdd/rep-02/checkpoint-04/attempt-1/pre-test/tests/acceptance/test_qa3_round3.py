"""QA round 3 (checkpoint 3): "[checkpoint 1, regression] foreign keys disabled
during drop column".

drop_column recreates the table with foreign key enforcement disabled. With
enforcement off, SQLite lets a parent-table column be dropped even when a
child table's foreign key references it (this is how drop_column behaved in
checkpoint 1, before any foreign key logic existed). The integrity check that
runs after the migration must not turn that into a hard
"foreign key mismatch" SQL error that aborts and rolls back the drop.
"""

import sqlite3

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


def test_qa3_drop_parent_column_referenced_by_raw_child_fk(ws):
    exec_sql(ws, """
        CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT UNIQUE, age INTEGER);
        CREATE TABLE posts (
            id INTEGER PRIMARY KEY,
            author_email TEXT REFERENCES users(email),
            title TEXT
        );
        INSERT INTO users VALUES (1, 'a@x', 30);
        INSERT INTO posts VALUES (1, 'a@x', 't');
    """)
    res = ws.migrate(mig(1, {"type": "drop_column", "table": "users", "column": "email"}))
    assert_ok(res)
    assert res.events[0] == {"event": "operation_applied", "type": "drop_column",
                             "table": "users", "column": "email", "version": 1}
    assert "email" not in ws.columns("users")
    assert ws.query("SELECT id, age FROM users") == [(1, 30)]
    assert ws.query("SELECT id, author_email, title FROM posts") == [(1, "a@x", "t")]
    assert ws.applied_versions() == [1]


def test_qa3_drop_parent_column_referenced_by_tool_created_fk(ws):
    assert_ok(ws.migrate(USERS_V1))
    assert_ok(ws.migrate(mig(2,
        {"type": "create_table", "table": "posts", "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "author_email", "type": "TEXT"},
            {"name": "title", "type": "TEXT"}]},
        {"type": "add_foreign_key", "table": "posts", "name": "fk_posts_author_email",
         "columns": ["author_email"],
         "references": {"table": "users", "columns": ["email"]}})))
    exec_sql(ws, """
        INSERT INTO users (id, email, name) VALUES (1, 'a@x', 'A');
        INSERT INTO posts (id, author_email, title) VALUES (1, 'a@x', 't');
    """)
    res = ws.migrate(mig(3, {"type": "drop_column", "table": "users", "column": "email"}))
    assert_ok(res)
    assert "email" not in ws.columns("users")
    assert ws.query("SELECT id, name FROM users") == [(1, "A")]
    assert ws.query("SELECT id, author_email, title FROM posts") == [(1, "a@x", "t")]
    assert ws.applied_versions() == [1, 2, 3]
