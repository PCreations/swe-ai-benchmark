"""QA round 2 (checkpoint 3): "[checkpoint 1, regression] foreign keys disabled
during drop column".

drop_column recreates the table with foreign key enforcement disabled. That
rebuild must be transparent for the rest of the schema and the data:

* violations that already existed before the migration (orphan rows in a
  legacy database) must not be reported as new violations just because the
  rebuilt table's rowids were renumbered;
* triggers attached to the rebuilt table must survive;
* views selecting from the rebuilt table must not make the operation fail.
"""

import sqlite3

from conftest import USERS_V1  # noqa: F401  (shared fixtures live in conftest)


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


def test_qa2_drop_column_with_preexisting_orphan_and_rowid_gap(ws):
    # Legacy database: posts has no INTEGER PRIMARY KEY (implicit rowid), one
    # pre-existing orphan row, and a gap in rowids from an earlier delete.
    exec_sql(ws, """
        CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE posts (user_id INTEGER REFERENCES users(id), title TEXT, extra TEXT);
        INSERT INTO users VALUES (1, 'a');
        INSERT INTO posts VALUES (1, 't1', 'x'), (1, 't2', 'y'), (99, 'orphan', 'z');
        DELETE FROM posts WHERE title = 't1';
    """)
    res = ws.migrate(mig(1, {"type": "drop_column", "table": "posts", "column": "extra"}))
    assert_ok(res)
    assert sorted(ws.query("SELECT user_id, title FROM posts")) == [
        (1, "t2"), (99, "orphan")]
    assert "extra" not in ws.columns("posts")
    assert ws.applied_versions() == [1]


def test_qa2_drop_column_preserves_triggers_on_table(ws):
    exec_sql(ws, """
        CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE posts (
            id INTEGER PRIMARY KEY,
            user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            extra TEXT
        );
        CREATE TABLE audit (msg TEXT);
        CREATE TRIGGER trg_posts_insert AFTER INSERT ON posts
        BEGIN
            INSERT INTO audit VALUES ('inserted');
        END;
        INSERT INTO users VALUES (1, 'a');
        INSERT INTO posts VALUES (1, 1, 'x');
    """)
    assert ws.query("SELECT msg FROM audit") == [("inserted",)]
    res = ws.migrate(mig(1, {"type": "drop_column", "table": "posts", "column": "extra"}))
    assert_ok(res)
    names = {r[0] for r in ws.query("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    assert "trg_posts_insert" in names
    exec_sql(ws, "INSERT INTO posts (id, user_id) VALUES (2, 1);")
    assert ws.query("SELECT msg FROM audit") == [("inserted",), ("inserted",)]
    assert ws.query("SELECT id, user_id FROM posts ORDER BY id") == [(1, 1), (2, 1)]


def test_qa2_drop_column_on_table_used_by_view(ws):
    exec_sql(ws, """
        CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, age INTEGER);
        CREATE TABLE posts (
            id INTEGER PRIMARY KEY,
            user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            title TEXT
        );
        CREATE VIEW user_names AS SELECT id, name FROM users;
        INSERT INTO users VALUES (1, 'a', 30);
        INSERT INTO posts VALUES (1, 1, 't');
    """)
    res = ws.migrate(mig(1, {"type": "drop_column", "table": "users", "column": "age"}))
    assert_ok(res)
    assert ws.query("SELECT id, name FROM user_names") == [(1, "a")]
    assert ws.query("SELECT id, user_id, title FROM posts") == [(1, 1, "t")]
    assert "age" not in ws.columns("users")
