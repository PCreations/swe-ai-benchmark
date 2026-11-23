"""QA round 3 of checkpoint 4: regression "foreign keys disabled during drop column".

Checkpoint 1 behaviour: drop_column recreates the table with foreign key
enforcement switched off, so data that already violated a foreign key before
the migration must not make drop_column fail. Earlier fixes only covered
tables whose rows keep the same rowid across the recreation (INTEGER PRIMARY
KEY tables without gaps). These tests cover tables whose rowids are not
stable: a rowid table with gaps left by deleted rows and a WITHOUT ROWID table.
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


USERS = ("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT);"
         "INSERT INTO users VALUES (1, 'ada');")


def test_drop_column_with_fk_violation_in_table_with_rowid_gaps(migrate, workdir):
    db = workdir / "app.db"
    make_db(db, USERS +
            "CREATE TABLE posts (title TEXT, user_id INTEGER REFERENCES users(id), extra TEXT);"
            "INSERT INTO posts VALUES ('t1', 1, 'a'), ('t2', 1, 'b'), ('t3', 99, 'c');"
            "DELETE FROM posts WHERE title = 't1';")
    r = migrate(drop_col("posts", "extra"))
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "drop_column", "table": "posts",
         "column": "extra", "version": 1},
        {"event": "migration_complete", "version": 1, "operations_count": 1},
    ]
    assert query(db, "SELECT title, user_id FROM posts ORDER BY title") == [
        ("t2", 1), ("t3", 99)]
    assert [c[1] for c in query(db, "PRAGMA table_info(posts)")] == ["title", "user_id"]
    fks = query(db, "PRAGMA foreign_key_list(posts)")
    assert [(f[2], f[3], f[4]) for f in fks] == [("users", "user_id", "id")]


def test_drop_column_with_fk_violation_in_without_rowid_table(migrate, workdir):
    db = workdir / "app.db"
    make_db(db, USERS +
            "CREATE TABLE posts (slug TEXT PRIMARY KEY, "
            "user_id INTEGER REFERENCES users(id), extra TEXT) WITHOUT ROWID;"
            "INSERT INTO posts VALUES ('a', 1, 'x'), ('b', 99, 'y');")
    r = migrate(drop_col("posts", "extra"))
    assert r.returncode == 0, r.stderr
    assert query(db, "SELECT slug, user_id FROM posts ORDER BY slug") == [
        ("a", 1), ("b", 99)]
    assert [c[1] for c in query(db, "PRAGMA table_info(posts)")] == ["slug", "user_id"]
