"""QA round 2 for checkpoint 4 (rollback support).

QA's failing scenarios roll back drop_check_constraint / drop_foreign_key /
drop_index migrations whose `_migrations.operations` entries hold the
migration operations as written in the migration file (the spec says the
column "stores a JSON array of all operations in the migration"), i.e. with
no `original_definition`. The definition of the dropped object is still
available: it was created by an earlier migration recorded in
`_migrations` (add_check_constraint / add_foreign_key / create_index), so the
rollback must recreate it from that history instead of refusing.
"""

import json
import sqlite3

import pytest

from conftest import run_tool


def q(db, sql):
    conn = sqlite3.connect(str(db))
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def ex(db, script, fk=False):
    conn = sqlite3.connect(str(db))
    try:
        if fk:
            conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(script)
        conn.commit()
    finally:
        conn.close()


def seed(db, script, rows):
    ex(db, script)
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE IF NOT EXISTS _migrations (version INTEGER PRIMARY KEY, "
                 "description TEXT NOT NULL, applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
                 "operations TEXT NOT NULL)")
    for version, desc, ops in rows:
        conn.execute("INSERT INTO _migrations (version, description, operations) "
                     "VALUES (?, ?, ?)", (version, desc, json.dumps(ops)))
    conn.commit()
    conn.close()


def rollback(tmp, db, *args):
    return run_tool(["rollback", db, *args], tmp)


def ok(r):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "Traceback" not in r.stderr
    return r.events


def migrate(tmp, db, m):
    path = tmp / f"m{m['version']}.json"
    path.write_text(json.dumps(m))
    r = run_tool(["migrate", path, db], tmp)
    assert r.returncode == 0, (r.stdout, r.stderr)
    return r


USERS_COLS = [{"name": "id", "type": "INTEGER", "primary_key": True},
              {"name": "name", "type": "TEXT"},
              {"name": "email", "type": "TEXT"},
              {"name": "age", "type": "INTEGER"}]
V1 = (1, "Create users table", [{"type": "create_table", "table": "users",
                                 "columns": USERS_COLS}])


def test_rollback_drop_check_constraint_definition_from_history(tmp_path):
    db = tmp_path / "app.db"
    seed(db, "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, email TEXT, age INTEGER);"
             "INSERT INTO users VALUES (1, 'Ada', 'ada@x', 30);",
         [V1,
          (2, "Add age check", [{"type": "add_check_constraint", "table": "users",
                                 "name": "chk_age", "expression": "age >= 0"}]),
          (3, "Drop age check", [{"type": "drop_check_constraint", "table": "users",
                                  "name": "chk_age"}])])
    events = ok(rollback(tmp_path, db))
    assert events == [
        {"event": "rollback_started", "version": 3, "description": "Drop age check"},
        {"event": "operation_rolled_back", "type": "drop_check_constraint",
         "table": "users", "name": "chk_age", "version": 3},
        {"event": "rollback_complete", "version": 3},
        {"event": "rollback_finished", "versions_rolled_back": [3], "final_version": 2},
    ]
    with pytest.raises(sqlite3.IntegrityError):
        ex(db, "INSERT INTO users (name, age) VALUES ('Neg', -1)")
    assert q(db, "SELECT id, name, age FROM users") == [(1, "Ada", 30)]
    assert q(db, "SELECT version FROM _migrations ORDER BY version") == [(1,), (2,)]


def test_rollback_drop_foreign_key_definition_from_history(tmp_path):
    db = tmp_path / "app.db"
    seed(db, "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, email TEXT, age INTEGER);"
             "CREATE TABLE posts (id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT);"
             "INSERT INTO users VALUES (1, 'Ada', 'ada@x', 30);"
             "INSERT INTO posts VALUES (1, 1, 'Hello');",
         [V1,
          (2, "Create posts table", [{"type": "create_table", "table": "posts", "columns": [
              {"name": "id", "type": "INTEGER", "primary_key": True},
              {"name": "user_id", "type": "INTEGER"}, {"name": "title", "type": "TEXT"}]}]),
          (3, "Add foreign key", [{"type": "add_foreign_key", "table": "posts",
                                   "name": "fk_posts_user_id", "columns": ["user_id"],
                                   "references": {"table": "users", "columns": ["id"]},
                                   "on_delete": "CASCADE"}]),
          (4, "Drop foreign key", [{"type": "drop_foreign_key", "table": "posts",
                                    "name": "fk_posts_user_id"}])])
    events = ok(rollback(tmp_path, db))
    assert events == [
        {"event": "rollback_started", "version": 4, "description": "Drop foreign key"},
        {"event": "operation_rolled_back", "type": "drop_foreign_key",
         "table": "posts", "name": "fk_posts_user_id", "version": 4},
        {"event": "rollback_complete", "version": 4},
        {"event": "rollback_finished", "versions_rolled_back": [4], "final_version": 3},
    ]
    fks = q(db, "PRAGMA foreign_key_list(posts)")
    assert [(f[2], f[3], f[4], f[6]) for f in fks] == [("users", "user_id", "id", "CASCADE")]
    assert q(db, "SELECT id, user_id, title FROM posts") == [(1, 1, "Hello")]


def test_rollback_drop_index_definition_from_history(tmp_path):
    db = tmp_path / "app.db"
    seed(db, "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, email TEXT, age INTEGER);"
             "INSERT INTO users VALUES (1, 'Ada', 'ada@x', 30);",
         [(1, "Create users table", [
             {"type": "create_table", "table": "users", "columns": USERS_COLS},
             {"type": "create_index", "name": "idx_users_email", "table": "users",
              "columns": ["email"], "unique": True}]),
          (2, "Drop email index", [{"type": "drop_index", "name": "idx_users_email"}])])
    events = ok(rollback(tmp_path, db))
    assert events[0] == {"event": "rollback_started", "version": 2,
                         "description": "Drop email index"}
    assert events[1]["event"] == "operation_rolled_back"
    assert events[1]["type"] == "drop_index"
    assert events[1]["name"] == "idx_users_email"
    assert events[1]["version"] == 2
    assert events[2:] == [
        {"event": "rollback_complete", "version": 2},
        {"event": "rollback_finished", "versions_rolled_back": [2], "final_version": 1},
    ]
    idx = {r[1]: r[2] for r in q(db, "PRAGMA index_list(users)")}
    assert idx.get("idx_users_email") == 1
    with pytest.raises(sqlite3.IntegrityError):
        ex(db, "INSERT INTO users (name, email) VALUES ('Dup', 'ada@x')")


def test_rollback_drop_index_event_includes_table(tmp_path):
    """The rollback of drop_index recreates an index on a table; like every other
    operation_rolled_back event in the specification, it names that table."""
    db = tmp_path / "app.db"
    migrate(tmp_path, db, {"version": 1, "description": "Create users table", "operations": [
        {"type": "create_table", "table": "users", "columns": USERS_COLS},
        {"type": "create_index", "name": "idx_users_email", "table": "users",
         "columns": ["email"], "unique": True}]})
    migrate(tmp_path, db, {"version": 2, "description": "Drop email index", "operations": [
        {"type": "drop_index", "name": "idx_users_email"}]})
    events = ok(rollback(tmp_path, db))
    assert events == [
        {"event": "rollback_started", "version": 2, "description": "Drop email index"},
        {"event": "operation_rolled_back", "type": "drop_index", "name": "idx_users_email",
         "table": "users", "version": 2},
        {"event": "rollback_complete", "version": 2},
        {"event": "rollback_finished", "versions_rolled_back": [2], "final_version": 1},
    ]
    assert "idx_users_email" in {r[1] for r in q(db, "PRAGMA index_list(users)")}


def test_drop_column_on_parent_with_restrict_and_cascade_children(tmp_path):
    """Checkpoint 1 regression: foreign keys are disabled while drop_column
    recreates the table, so referencing rows are neither deleted (CASCADE),
    nulled (SET NULL) nor blocking (RESTRICT), and enforcement still works after."""
    db = tmp_path / "app.db"
    ex(db, "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, age INTEGER);"
           "CREATE TABLE posts (id INTEGER PRIMARY KEY, "
           "user_id INTEGER REFERENCES users(id) ON DELETE CASCADE);"
           "CREATE TABLE orders (id INTEGER PRIMARY KEY, "
           "user_id INTEGER REFERENCES users(id) ON DELETE RESTRICT);"
           "CREATE TABLE likes (id INTEGER PRIMARY KEY, "
           "user_id INTEGER REFERENCES users(id) ON DELETE SET NULL);"
           "INSERT INTO users VALUES (1, 'Ada', 30), (2, 'Bob', 40);"
           "INSERT INTO posts VALUES (1, 1), (2, 2);"
           "INSERT INTO orders VALUES (1, 1);"
           "INSERT INTO likes VALUES (1, 2);", fk=True)
    r = migrate(tmp_path, db, {"version": 1, "description": "drop age", "operations": [
        {"type": "drop_column", "table": "users", "column": "age"}]})
    assert r.events[-1] == {"event": "migration_complete", "version": 1,
                            "operations_count": 1}
    assert [c[1] for c in q(db, "PRAGMA table_info(users)")] == ["id", "name"]
    assert q(db, "SELECT * FROM users ORDER BY id") == [(1, "Ada"), (2, "Bob")]
    assert q(db, "SELECT * FROM posts ORDER BY id") == [(1, 1), (2, 2)]
    assert q(db, "SELECT * FROM orders") == [(1, 1)]
    assert q(db, "SELECT * FROM likes") == [(1, 2)]
    assert q(db, "PRAGMA foreign_key_check") == []
    with pytest.raises(sqlite3.IntegrityError):
        ex(db, "DELETE FROM users WHERE id = 1", fk=True)
    ex(db, "DELETE FROM users WHERE id = 2", fk=True)
    assert q(db, "SELECT * FROM posts") == [(1, 1)]
    assert q(db, "SELECT * FROM likes") == [(1, None)]
