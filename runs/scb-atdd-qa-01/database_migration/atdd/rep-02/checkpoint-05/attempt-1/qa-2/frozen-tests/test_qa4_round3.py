"""QA round 3 (checkpoint 4): "[checkpoint 1, regression] foreign keys disabled
during drop column".

drop_column rebuilds the table (create copy, copy rows, drop, rename) with
foreign key enforcement disabled, then verifies referential integrity. The
rebuilt table must be equivalent to the original minus the dropped column;
anything else changes how foreign keys and data behave afterwards:

* column collations must be kept: a parent key declared `COLLATE NOCASE`
  matches child values case-insensitively. Losing the collation turns valid
  child rows into "violations" and the drop is wrongly rejected;
* table options (WITHOUT ROWID, STRICT) and generated columns must be kept;
* indexes depending on the dropped column through an expression or a partial
  index WHERE clause are dependent objects of that column and are dropped
  with it, like plain indexes on it; they must not make the rebuild fail.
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


def table_sql(ws, table):
    return ws.query("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,))[0][0]


def drop(ws, table, column):
    return ws.migrate(mig(1, {"type": "drop_column", "table": table, "column": column}))


def test_qa4r3_drop_column_keeps_nocase_parent_key_used_by_child_fk(ws):
    exec_sql(ws, """
        CREATE TABLE users (code TEXT COLLATE NOCASE PRIMARY KEY, nickname TEXT);
        CREATE TABLE posts (id INTEGER PRIMARY KEY, user_code TEXT REFERENCES users(code));
        INSERT INTO users VALUES ('ABC', 'a');
        INSERT INTO posts VALUES (1, 'abc');
    """)
    assert ws.query("PRAGMA foreign_key_check") == []
    res = drop(ws, "users", "nickname")
    assert_ok(res)
    assert "nickname" not in ws.columns("users")
    assert "NOCASE" in table_sql(ws, "users").upper()
    assert ws.query("PRAGMA foreign_key_check") == []
    assert ws.query("SELECT * FROM posts") == [(1, "abc")]
    assert ws.query("SELECT * FROM users") == [("ABC",)]


def test_qa4r3_drop_column_keeps_column_collation(ws):
    exec_sql(ws, """
        CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT COLLATE NOCASE, age INTEGER);
        INSERT INTO users VALUES (1, 'A@X.COM', 3);
    """)
    assert_ok(drop(ws, "users", "age"))
    assert ws.query("SELECT id FROM users WHERE email = 'a@x.com'") == [(1,)]


def test_qa4r3_drop_column_keeps_without_rowid_parent(ws):
    exec_sql(ws, """
        CREATE TABLE users (id INTEGER PRIMARY KEY, nickname TEXT, name TEXT) WITHOUT ROWID;
        CREATE TABLE posts (id INTEGER PRIMARY KEY,
                            user_id INTEGER REFERENCES users(id) ON DELETE CASCADE);
        INSERT INTO users VALUES (1, 'n', 'Ann');
        INSERT INTO posts VALUES (10, 1);
    """)
    assert_ok(drop(ws, "users", "nickname"))
    assert "WITHOUT ROWID" in table_sql(ws, "users").upper()
    assert ws.query("SELECT * FROM users") == [(1, "Ann")]
    assert ws.query("SELECT * FROM posts") == [(10, 1)]
    assert ws.query("PRAGMA foreign_key_check") == []


def test_qa4r3_drop_column_keeps_strict_table(ws):
    exec_sql(ws, """
        CREATE TABLE users (id INTEGER PRIMARY KEY, nickname TEXT, age INTEGER) STRICT;
        INSERT INTO users VALUES (1, 'n', 30);
    """)
    assert_ok(drop(ws, "users", "nickname"))
    assert "STRICT" in table_sql(ws, "users").upper()
    con = ws.connect()
    try:
        try:
            con.execute("INSERT INTO users VALUES (2, 'not a number')")
            raised = False
        except sqlite3.Error:
            raised = True
    finally:
        con.close()
    assert raised, "STRICT typing was lost by the rebuild"


def test_qa4r3_drop_column_keeps_generated_column(ws):
    exec_sql(ws, """
        CREATE TABLE users (id INTEGER PRIMARY KEY, nickname TEXT, name TEXT,
                            shout TEXT GENERATED ALWAYS AS (upper(name)) VIRTUAL);
        INSERT INTO users (id, nickname, name) VALUES (1, 'n', 'ann');
    """)
    assert_ok(drop(ws, "users", "nickname"))
    assert ws.query("SELECT id, name, shout FROM users") == [(1, "ann", "ANN")]


def test_qa4r3_drop_column_used_by_expression_index(ws):
    exec_sql(ws, """
        CREATE TABLE users (id INTEGER PRIMARY KEY, nickname TEXT, name TEXT);
        CREATE INDEX idx_users_lower_nick ON users (lower(nickname));
        CREATE INDEX idx_users_name ON users (name);
        INSERT INTO users VALUES (1, 'n', 'Ann');
    """)
    res = drop(ws, "users", "nickname")
    assert_ok(res)
    assert "nickname" not in ws.columns("users")
    idx = {r[0] for r in ws.query(
        "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='users'")}
    assert "idx_users_lower_nick" not in idx
    assert "idx_users_name" in idx
    assert ws.query("SELECT * FROM users") == [(1, "Ann")]


def test_qa4r3_drop_column_used_by_partial_index_where(ws):
    exec_sql(ws, """
        CREATE TABLE users (id INTEGER PRIMARY KEY, nickname TEXT, name TEXT);
        CREATE INDEX idx_users_named ON users (name) WHERE nickname IS NOT NULL;
        INSERT INTO users VALUES (1, 'n', 'Ann');
    """)
    res = drop(ws, "users", "nickname")
    assert_ok(res)
    assert "nickname" not in ws.columns("users")
    assert ws.query("SELECT * FROM users") == [(1, "Ann")]
