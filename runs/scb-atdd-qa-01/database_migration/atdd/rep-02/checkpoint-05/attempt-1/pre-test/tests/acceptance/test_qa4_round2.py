"""QA round 2 (checkpoint 4): "[checkpoint 1, regression] foreign keys disabled
during drop column".

drop_column rebuilds the table with foreign key enforcement disabled and must
re-create every foreign key that does not involve the dropped column. A
foreign key only involves the dropped column when the column is one of its
*local* (child) columns. The dropped column's name appearing in the *parent*
side of the clause (referenced column or referenced table name) is unrelated
to the drop: such a foreign key must survive and stay enforced. Otherwise the
drop silently removes referential integrity from the table.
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


def fk_list(ws, table):
    return sorted(
        (r[2], r[3], r[4], r[6])  # parent table, from, to, on_delete
        for r in ws.query(f"PRAGMA foreign_key_list({table})")
    )


def orphan_insert_rejected(ws, sql):
    con = sqlite3.connect(str(ws.db))
    try:
        con.execute("PRAGMA foreign_keys = ON")
        try:
            con.execute(sql)
            con.commit()
        except sqlite3.IntegrityError:
            return True
        return False
    finally:
        con.close()


def test_qa4r2_drop_column_named_like_referenced_column_keeps_table_level_fk(ws):
    exec_sql(ws, """
        CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT UNIQUE);
        CREATE TABLE posts (
            id INTEGER PRIMARY KEY,
            author_email TEXT,
            email TEXT,
            FOREIGN KEY (author_email) REFERENCES users(email) ON DELETE CASCADE
        );
        INSERT INTO users VALUES (1, 'a@x');
        INSERT INTO posts VALUES (1, 'a@x', 'contact@x');
    """)
    res = ws.migrate(mig(1, {"type": "drop_column", "table": "posts", "column": "email"}))
    assert_ok(res)
    assert "email" not in ws.columns("posts")
    assert ws.query("SELECT id, author_email FROM posts") == [(1, "a@x")]
    assert fk_list(ws, "posts") == [("users", "author_email", "email", "CASCADE")]
    assert orphan_insert_rejected(
        ws, "INSERT INTO posts (id, author_email) VALUES (2, 'nobody@x')")


def test_qa4r2_drop_column_named_like_referenced_column_keeps_column_level_fk(ws):
    exec_sql(ws, """
        CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT UNIQUE);
        CREATE TABLE posts (
            id INTEGER PRIMARY KEY,
            author_email TEXT REFERENCES users(email),
            email TEXT
        );
        INSERT INTO users VALUES (1, 'a@x');
        INSERT INTO posts VALUES (1, 'a@x', 'contact@x');
    """)
    res = ws.migrate(mig(1, {"type": "drop_column", "table": "posts", "column": "email"}))
    assert_ok(res)
    assert "email" not in ws.columns("posts")
    assert fk_list(ws, "posts") == [("users", "author_email", "email", "NO ACTION")]
    assert orphan_insert_rejected(
        ws, "INSERT INTO posts (id, author_email) VALUES (2, 'nobody@x')")


def test_qa4r2_drop_column_named_like_referenced_column_keeps_tool_created_fk(ws):
    assert_ok(ws.migrate(mig(1,
        {"type": "create_table", "table": "users", "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "email", "type": "TEXT", "unique": True},
        ]},
        {"type": "create_table", "table": "posts", "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "author_email", "type": "TEXT"},
            {"name": "email", "type": "TEXT"},
        ]},
        {"type": "add_foreign_key", "table": "posts", "name": "fk_posts_author_email",
         "columns": ["author_email"],
         "references": {"table": "users", "columns": ["email"]},
         "on_delete": "CASCADE"},
    )))
    res = ws.migrate(mig(2, {"type": "drop_column", "table": "posts", "column": "email"}))
    assert_ok(res)
    assert "email" not in ws.columns("posts")
    assert fk_list(ws, "posts") == [("users", "author_email", "email", "CASCADE")]
    assert orphan_insert_rejected(
        ws, "INSERT INTO posts (id, author_email) VALUES (2, 'nobody@x')")


def test_qa4r2_drop_column_named_like_parent_table_keeps_fk(ws):
    exec_sql(ws, """
        CREATE TABLE users (id INTEGER PRIMARY KEY);
        CREATE TABLE posts (
            id INTEGER PRIMARY KEY,
            user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            users TEXT
        );
        INSERT INTO users VALUES (1);
        INSERT INTO posts VALUES (1, 1, 'legacy');
    """)
    res = ws.migrate(mig(1, {"type": "drop_column", "table": "posts", "column": "users"}))
    assert_ok(res)
    assert "users" not in ws.columns("posts")
    assert fk_list(ws, "posts") == [("users", "user_id", "id", "CASCADE")]
    assert orphan_insert_rejected(ws, "INSERT INTO posts (id, user_id) VALUES (2, 99)")
