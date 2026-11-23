"""QA round 3 (checkpoint 5): "[checkpoint 1, regression] foreign keys disabled
during drop column".

drop_column rebuilds the table (create copy, copy rows, drop old, rename) with
foreign key enforcement disabled, then re-creates the table's indexes and
triggers. The rebuild must leave the database usable: a trigger whose body
uses the dropped column cannot survive unchanged, otherwise every later write
on the table fails with "no such column" (including writes that foreign key
actions or the application perform). SQLite's own ALTER TABLE DROP COLUMN
refuses such a drop; the tool must either reject the drop (exit 1, nothing
changed) or not leave the stale trigger behind. Either way the table must stay
writable and its foreign keys enforced.
"""
import sqlite3

from conftest import USERS_V1  # noqa: F401  (shared fixtures live in conftest)


def mig(version, *ops):
    return {"version": version, "description": f"v{version}", "operations": list(ops)}


def exec_sql(ws, script):
    con = sqlite3.connect(str(ws.db))
    try:
        con.executescript(script)
        con.commit()
    finally:
        con.close()


SETUP = """
    CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT);
    CREATE TABLE posts (
        id INTEGER PRIMARY KEY,
        user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
        title TEXT,
        legacy TEXT
    );
    CREATE TABLE audit (msg TEXT);
    CREATE TRIGGER posts_audit AFTER UPDATE ON posts
    BEGIN
        INSERT INTO audit VALUES (new.legacy);
    END;
    INSERT INTO users VALUES (1, 'A');
    INSERT INTO posts VALUES (1, 1, 't', 'old');
"""


def _check_outcome(ws, res):
    if res.returncode != 0:
        # Rejecting the drop is acceptable, but then nothing may have changed.
        assert "Error:" in res.stderr
        cols = [r[0] for r in ws.query("SELECT name FROM pragma_table_info('posts')")]
        assert cols == ["id", "user_id", "title", "legacy"]
    else:
        cols = [r[0] for r in ws.query("SELECT name FROM pragma_table_info('posts')")]
        assert cols == ["id", "user_id", "title"]
    assert ws.query("SELECT id, user_id, title FROM posts") == [(1, 1, "t")]


def test_qa5r3_drop_column_used_by_trigger_keeps_table_writable(ws):
    exec_sql(ws, SETUP)
    res = ws.migrate(mig(1, {"type": "drop_column", "table": "posts", "column": "legacy"}))
    _check_outcome(ws, res)
    con = sqlite3.connect(str(ws.db))
    try:
        con.execute("PRAGMA foreign_keys = ON")
        con.execute("UPDATE posts SET title = 'new' WHERE id = 1")
        con.commit()
    finally:
        con.close()
    assert ws.query("SELECT title FROM posts WHERE id = 1") == [("new",)]


def test_qa5r3_drop_column_used_by_trigger_keeps_fk_cascade_working(ws):
    exec_sql(ws, SETUP)
    res = ws.migrate(mig(1, {"type": "drop_column", "table": "posts", "column": "legacy"}))
    _check_outcome(ws, res)
    con = sqlite3.connect(str(ws.db))
    try:
        con.execute("PRAGMA foreign_keys = ON")
        con.execute("UPDATE posts SET user_id = 1 WHERE id = 1")
        con.execute("DELETE FROM users WHERE id = 1")
        con.commit()
    finally:
        con.close()
    assert ws.query("SELECT id FROM posts") == []
