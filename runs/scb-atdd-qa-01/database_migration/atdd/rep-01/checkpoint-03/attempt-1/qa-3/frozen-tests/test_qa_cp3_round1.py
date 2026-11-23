"""QA round 1 of checkpoint 3: foreign keys must be disabled during drop_column.

Checkpoint 1 behaviour: drop_column recreates the table with foreign key
enforcement switched off, so pre-existing data that violates a foreign key
(e.g. rows inserted while enforcement was off) must not make drop_column fail,
and the table's foreign keys must survive the recreation.
"""

import sqlite3

import pytest

from conftest import query


def make_db(path, posts_ddl):
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, age INTEGER);"
            + posts_ddl + ";"
            "INSERT INTO users VALUES (1, 'ada', 36), (2, 'alan', 41);"
            "INSERT INTO posts (id, user_id, title, extra) VALUES"
            " (1, 1, 't1', 'x'), (2, 2, 't2', 'y'), (3, 99, 'orphan', 'z');"
        )
        conn.commit()
    finally:
        conn.close()


def drop_col(table, column, version=1):
    return {"version": version, "description": "drop column",
            "operations": [{"type": "drop_column", "table": table, "column": column}]}


FK_DDLS = {
    "inline": "CREATE TABLE posts (id INTEGER PRIMARY KEY, "
              "user_id INTEGER REFERENCES users(id) ON DELETE CASCADE, title TEXT, extra TEXT)",
    "unnamed_table_fk": "CREATE TABLE posts (id INTEGER PRIMARY KEY, user_id INTEGER, "
                        "title TEXT, extra TEXT, FOREIGN KEY (user_id) REFERENCES users(id) "
                        "ON DELETE CASCADE)",
    "named_fk": "CREATE TABLE posts (id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT, "
                "extra TEXT, CONSTRAINT fk_posts_user FOREIGN KEY (user_id) "
                "REFERENCES users(id) ON DELETE CASCADE)",
}


@pytest.mark.parametrize("kind", sorted(FK_DDLS))
def test_drop_column_with_preexisting_fk_violations_succeeds(migrate, workdir, kind):
    db = workdir / "app.db"
    make_db(db, FK_DDLS[kind])
    r = migrate(drop_col("posts", "extra"))
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "drop_column", "table": "posts",
         "column": "extra", "version": 1},
        {"event": "migration_complete", "version": 1, "operations_count": 1},
    ]
    assert query(db, "SELECT id, user_id, title FROM posts ORDER BY id") == [
        (1, 1, "t1"), (2, 2, "t2"), (3, 99, "orphan")]
    assert [c[1] for c in query(db, "PRAGMA table_info(posts)")] == ["id", "user_id", "title"]


@pytest.mark.parametrize("kind", sorted(FK_DDLS))
def test_drop_column_preserves_foreign_keys_of_table(migrate, workdir, kind):
    db = workdir / "app.db"
    make_db(db, FK_DDLS[kind])
    r = migrate(drop_col("posts", "extra"))
    assert r.returncode == 0, r.stderr
    fks = query(db, "PRAGMA foreign_key_list(posts)")
    assert [(f[2], f[3], f[4], f[6]) for f in fks] == [("users", "user_id", "id", "CASCADE")]


def test_drop_column_on_parent_does_not_cascade_to_children(migrate, workdir):
    db = workdir / "app.db"
    make_db(db, FK_DDLS["inline"])
    r = migrate(drop_col("users", "age"))
    assert r.returncode == 0, r.stderr
    assert query(db, "SELECT id, user_id FROM posts ORDER BY id") == [(1, 1), (2, 2), (3, 99)]
    assert query(db, "SELECT id, name FROM users ORDER BY id") == [(1, "ada"), (2, "alan")]
