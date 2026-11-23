"""QA round 2 of checkpoint 3: foreign keys disabled during drop column.

Checkpoint 1 behaviour: drop_column only rebuilds the table, with foreign key
enforcement switched off. It must not fail because a foreign key in the
database is malformed in a way that SQLite accepts while enforcement is off
(e.g. it references a parent column that is not unique, or one that does not
exist). Checkpoint 1 never checked foreign keys at all, so such schemas
must keep working: the column is dropped, the data is kept, and the foreign
key definition is left as it was.
"""

import sqlite3

import pytest

from conftest import query


def make_db(path, script):
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(script)
        conn.commit()
    finally:
        conn.close()


SCHEMAS = {
    # Parent column is not PRIMARY KEY / UNIQUE -> "foreign key mismatch" if checked.
    "non_unique_parent_column": (
        "CREATE TABLE users (id INTEGER, name TEXT);"
        "CREATE TABLE posts (id INTEGER PRIMARY KEY, "
        "user_id INTEGER REFERENCES users(id), title TEXT, extra TEXT);"
        "INSERT INTO users VALUES (1, 'ada');"
        "INSERT INTO posts VALUES (1, 1, 't1', 'x'), (2, 1, 't2', 'y');"
    ),
    # Parent column does not exist at all.
    "missing_parent_column": (
        "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT);"
        "CREATE TABLE posts (id INTEGER PRIMARY KEY, "
        "user_id INTEGER REFERENCES users(uid), title TEXT, extra TEXT);"
        "INSERT INTO users VALUES (1, 'ada');"
        "INSERT INTO posts VALUES (1, 1, 't1', 'x'), (2, 1, 't2', 'y');"
    ),
}


@pytest.mark.parametrize("kind", sorted(SCHEMAS))
def test_drop_column_ignores_malformed_foreign_keys(migrate, workdir, kind):
    db = workdir / "app.db"
    make_db(db, SCHEMAS[kind])
    r = migrate({"version": 1, "description": "drop column",
                 "operations": [{"type": "drop_column", "table": "posts", "column": "extra"}]})
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "drop_column", "table": "posts",
         "column": "extra", "version": 1},
        {"event": "migration_complete", "version": 1, "operations_count": 1},
    ]
    assert [c[1] for c in query(db, "PRAGMA table_info(posts)")] == ["id", "user_id", "title"]
    assert query(db, "SELECT id, user_id, title FROM posts ORDER BY id") == [
        (1, 1, "t1"), (2, 1, "t2")]
    fks = query(db, "PRAGMA foreign_key_list(posts)")
    assert [(f[2], f[3]) for f in fks] == [("users", "user_id")]
    assert query(db, "SELECT version FROM _migrations") == [(1,)]


def test_drop_referenced_parent_column_then_child_column(migrate, workdir):
    db = workdir / "app.db"
    make_db(db,
            "CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT UNIQUE, age INTEGER);"
            "CREATE TABLE posts (id INTEGER PRIMARY KEY, "
            "email TEXT REFERENCES users(email), extra TEXT);"
            "INSERT INTO users VALUES (1, 'a@x', 30);"
            "INSERT INTO posts VALUES (1, 'a@x', 'q');")
    r = migrate({"version": 1, "description": "drop columns", "operations": [
        {"type": "drop_column", "table": "users", "column": "email"},
        {"type": "drop_column", "table": "posts", "column": "extra"},
    ]})
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "drop_column", "table": "users",
         "column": "email", "version": 1},
        {"event": "operation_applied", "type": "drop_column", "table": "posts",
         "column": "extra", "version": 1},
        {"event": "migration_complete", "version": 1, "operations_count": 2},
    ]
    assert query(db, "SELECT id, age FROM users") == [(1, 30)]
    assert query(db, "SELECT id, email FROM posts") == [(1, "a@x")]
