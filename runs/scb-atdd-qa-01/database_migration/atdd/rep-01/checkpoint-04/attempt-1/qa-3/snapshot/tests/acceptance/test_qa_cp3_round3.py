"""QA round 3 of checkpoint 3: foreign keys disabled during drop column.

Checkpoint 1 behaviour: drop_column recreates the table (foreign key enforcement
off, create new table, copy data, drop old table, rename new table). The
recreation must leave every *other* part of the schema working exactly as
before, in particular the foreign keys that involve the table:

* a parent table whose referenced key is a composite table-level UNIQUE
  constraint must keep that constraint, otherwise the children's foreign key
  becomes a "foreign key mismatch" and every delete on the parent fails;
* a foreign key declared DEFERRABLE INITIALLY DEFERRED must stay deferred;
* views over the recreated table must not make the rename fail.
"""

import sqlite3

from conftest import query


def make_db(path, script):
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(script)
        conn.commit()
    finally:
        conn.close()


def drop_col(table, column, version=1):
    return {"version": version, "description": "drop column",
            "operations": [{"type": "drop_column", "table": table, "column": column}]}


def expected_events(table, column):
    return [
        {"event": "operation_applied", "type": "drop_column", "table": table,
         "column": column, "version": 1},
        {"event": "migration_complete", "version": 1, "operations_count": 1},
    ]


def test_drop_column_on_parent_keeps_composite_unique_key_for_children(migrate, workdir):
    db = workdir / "app.db"
    make_db(db,
            "CREATE TABLE users (a INTEGER, b INTEGER, age INTEGER, UNIQUE (a, b));"
            "CREATE TABLE posts (id INTEGER PRIMARY KEY, a INTEGER, b INTEGER, "
            "FOREIGN KEY (a, b) REFERENCES users (a, b) ON DELETE CASCADE);"
            "INSERT INTO users VALUES (1, 2, 30), (3, 4, 40);"
            "INSERT INTO posts VALUES (1, 1, 2), (2, 3, 4);")
    r = migrate(drop_col("users", "age"))
    assert r.returncode == 0, r.stderr
    assert r.events == expected_events("users", "age")
    assert [c[1] for c in query(db, "PRAGMA table_info(users)")] == ["a", "b"]

    conn = sqlite3.connect(str(db))
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        # Uniqueness of (a, b) is still enforced.
        try:
            conn.execute("INSERT INTO users VALUES (1, 2)")
            duplicated = True
        except sqlite3.IntegrityError:
            duplicated = False
        assert not duplicated, "composite UNIQUE (a, b) was lost by drop_column"
        conn.rollback()
        # The child's foreign key still works (no "foreign key mismatch").
        conn.execute("DELETE FROM users WHERE a = 1 AND b = 2")
        conn.commit()
        assert conn.execute("SELECT id FROM posts ORDER BY id").fetchall() == [(2,)]
    finally:
        conn.close()


def test_drop_column_keeps_deferrable_foreign_key_deferred(migrate, workdir):
    db = workdir / "app.db"
    make_db(db,
            "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT);"
            "CREATE TABLE posts (id INTEGER PRIMARY KEY, "
            "user_id INTEGER REFERENCES users(id) DEFERRABLE INITIALLY DEFERRED, extra TEXT);"
            "INSERT INTO users VALUES (1, 'ada');"
            "INSERT INTO posts VALUES (1, 1, 'x');")
    r = migrate(drop_col("posts", "extra"))
    assert r.returncode == 0, r.stderr
    assert r.events == expected_events("posts", "extra")
    assert query(db, "SELECT id, user_id FROM posts") == [(1, 1)]

    conn = sqlite3.connect(str(db), isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN")
        # Child inserted before its parent: allowed because the check is deferred.
        conn.execute("INSERT INTO posts (id, user_id) VALUES (2, 5)")
        conn.execute("INSERT INTO users VALUES (5, 'alan')")
        conn.execute("COMMIT")
        assert conn.execute("SELECT id, user_id FROM posts ORDER BY id").fetchall() == [
            (1, 1), (2, 5)]
    finally:
        conn.close()


def test_drop_column_with_view_on_table(migrate, workdir):
    db = workdir / "app.db"
    make_db(db,
            "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, age INTEGER);"
            "CREATE TABLE posts (id INTEGER PRIMARY KEY, "
            "user_id INTEGER REFERENCES users(id) ON DELETE CASCADE, title TEXT);"
            "CREATE VIEW user_names AS SELECT id, name FROM users;"
            "INSERT INTO users VALUES (1, 'ada', 36), (2, 'alan', 41);"
            "INSERT INTO posts VALUES (1, 1, 't1'), (2, 2, 't2');")
    r = migrate(drop_col("users", "age"))
    assert r.returncode == 0, r.stderr
    assert r.events == expected_events("users", "age")
    assert [c[1] for c in query(db, "PRAGMA table_info(users)")] == ["id", "name"]
    assert query(db, "SELECT id, name FROM user_names ORDER BY id") == [(1, "ada"), (2, "alan")]
    assert query(db, "SELECT id, user_id FROM posts ORDER BY id") == [(1, 1), (2, 2)]
