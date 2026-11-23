"""QA round 1 for checkpoint 4 (rollback support).

Several scenarios seed the `_migrations` table directly with the metadata
format described in the specification (operations JSON with
`original_definition`) instead of relying on the tool's own private format.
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


def migrate(tmp, db, m):
    path = tmp / f"m{m['version']}.json"
    path.write_text(json.dumps(m))
    r = run_tool(["migrate", path, db], tmp)
    assert r.returncode == 0, (r.stdout, r.stderr)


def rollback(tmp, db, *args):
    return run_tool(["rollback", db, *args], tmp)


def ok(r):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "Traceback" not in r.stderr
    return r.events


BASE = ("CREATE TABLE users (id INTEGER PRIMARY KEY, first_name TEXT, last_name TEXT, "
        "email TEXT, age INTEGER);"
        "INSERT INTO users VALUES (1, 'Ada', 'L', 'ada@x', 30);")
V1 = (1, "Create users table", [{
    "type": "create_table", "table": "users",
    "columns": [{"name": "id", "type": "INTEGER", "primary_key": True},
                {"name": "first_name", "type": "TEXT"}, {"name": "last_name", "type": "TEXT"},
                {"name": "email", "type": "TEXT"}, {"name": "age", "type": "INTEGER"}]}])


def test_explicit_rollback_operations_from_stored_metadata(tmp_path):
    db = tmp_path / "app.db"
    seed(db, BASE + "ALTER TABLE users ADD COLUMN full_name TEXT;"
                    "UPDATE users SET full_name = first_name || ' ' || last_name;",
         [V1, (5, "Add computed column", {
             "operations": [
                 {"type": "add_column", "table": "users",
                  "column": {"name": "full_name", "type": "TEXT", "not_null": False}},
                 {"type": "transform_data", "table": "users",
                  "transformations": [{"column": "full_name",
                                       "expression": "first_name || ' ' || last_name"}]}],
             "rollback_operations": [
                 {"type": "drop_column", "table": "users", "column": "full_name"}]})])
    events = ok(rollback(tmp_path, db))
    assert events == [
        {"event": "rollback_started", "version": 5, "description": "Add computed column"},
        {"event": "operation_rolled_back", "type": "drop_column", "table": "users",
         "column": "full_name", "version": 5},
        {"event": "rollback_complete", "version": 5},
        {"event": "rollback_finished", "versions_rolled_back": [5], "final_version": 1},
    ]
    assert "full_name" not in [r[1] for r in q(db, "PRAGMA table_info(users)")]


def test_rollback_drop_check_constraint_from_stored_definition(tmp_path):
    db = tmp_path / "app.db"
    seed(db, BASE, [V1, (2, "Drop age check", [{
        "type": "drop_check_constraint", "table": "users", "name": "chk_age",
        "original_definition": {"name": "chk_age", "expression": "age >= 0"}}])])
    events = ok(rollback(tmp_path, db))
    assert events[1] == {"event": "operation_rolled_back", "type": "drop_check_constraint",
                         "table": "users", "name": "chk_age", "version": 2}
    with pytest.raises(sqlite3.IntegrityError):
        ex(db, "INSERT INTO users (first_name, age) VALUES ('Neg', -1)")
    assert q(db, "SELECT first_name FROM users") == [("Ada",)]


def test_rollback_drop_foreign_key_from_stored_definition(tmp_path):
    db = tmp_path / "app.db"
    seed(db, BASE + "CREATE TABLE posts (id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT);"
                    "INSERT INTO posts VALUES (1, 1, 'Hello');",
         [V1, (2, "Drop fk", [{
             "type": "drop_foreign_key", "table": "posts", "name": "fk_posts_user_id",
             "original_definition": {"name": "fk_posts_user_id", "columns": ["user_id"],
                                     "references": {"table": "users", "columns": ["id"]},
                                     "on_delete": "CASCADE"}}])])
    events = ok(rollback(tmp_path, db))
    assert events[1] == {"event": "operation_rolled_back", "type": "drop_foreign_key",
                         "table": "posts", "name": "fk_posts_user_id", "version": 2}
    fks = q(db, "PRAGMA foreign_key_list(posts)")
    assert [(f[2], f[3], f[4]) for f in fks] == [("users", "user_id", "id")]
    assert q(db, "SELECT id, user_id, title FROM posts") == [(1, 1, "Hello")]


def test_rollback_drop_index_from_stored_definition(tmp_path):
    db = tmp_path / "app.db"
    seed(db, BASE, [V1, (2, "Drop email index", [{
        "type": "drop_index", "name": "idx_users_email", "table": "users",
        "original_definition": {"name": "idx_users_email", "table": "users",
                                "columns": ["email"], "unique": True}}])])
    events = ok(rollback(tmp_path, db))
    assert events[1]["type"] == "drop_index"
    assert events[1]["name"] == "idx_users_email"
    idx = {r[1]: r[2] for r in q(db, "PRAGMA index_list(users)")}
    assert idx.get("idx_users_email") == 1
    with pytest.raises(sqlite3.IntegrityError):
        ex(db, "INSERT INTO users (first_name, email) VALUES ('Dup', 'ada@x')")


def test_rollback_drop_column_restores_unique_constraint(tmp_path):
    db = tmp_path / "app.db"
    migrate(tmp_path, db, {"version": 1, "description": "users", "operations": [{
        "type": "create_table", "table": "users",
        "columns": [{"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "email", "type": "TEXT", "unique": True}]}]})
    migrate(tmp_path, db, {"version": 2, "description": "drop email", "operations": [
        {"type": "drop_column", "table": "users", "column": "email"}]})
    ok(rollback(tmp_path, db))
    ex(db, "INSERT INTO users (email) VALUES ('a@x')")
    with pytest.raises(sqlite3.IntegrityError):
        ex(db, "INSERT INTO users (email) VALUES ('a@x')")


def test_rollback_add_column_fails_with_dependent_index(tmp_path):
    db = tmp_path / "app.db"
    migrate(tmp_path, db, {"version": 1, "description": "users", "operations": [{
        "type": "create_table", "table": "users",
        "columns": [{"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "email", "type": "TEXT"}]}]})
    migrate(tmp_path, db, {"version": 2, "description": "add age", "operations": [{
        "type": "add_column", "table": "users",
        "column": {"name": "age", "type": "INTEGER"}}]})
    ex(db, "CREATE INDEX idx_users_age ON users(age)")
    r = rollback(tmp_path, db)
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Error:" in r.stderr and "Traceback" not in r.stderr
    assert r.stdout.strip() == ""
    assert "age" in [c[1] for c in q(db, "PRAGMA table_info(users)")]
    assert q(db, "SELECT version FROM _migrations ORDER BY version") == [(1,), (2,)]
    assert "idx_users_age" in {r[1] for r in q(db, "PRAGMA index_list(users)")}


def test_drop_column_with_foreign_keys_does_not_cascade_or_lose_fks(tmp_path):
    """Checkpoint 1 regression: drop_column runs with FK enforcement disabled."""
    db = tmp_path / "app.db"
    ex(db, "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, age INTEGER);"
           "CREATE TABLE posts (id INTEGER PRIMARY KEY, "
           "user_id INTEGER REFERENCES users(id) ON DELETE CASCADE, title TEXT);"
           "CREATE TABLE likes (id INTEGER PRIMARY KEY, "
           "user_id INTEGER REFERENCES users(id) ON DELETE SET NULL);"
           "INSERT INTO users VALUES (1, 'Ada', 30);"
           "INSERT INTO posts VALUES (1, 1, 'Hello');"
           "INSERT INTO likes VALUES (1, 1);", fk=True)
    migrate(tmp_path, db, {"version": 1, "description": "drop age", "operations": [
        {"type": "drop_column", "table": "users", "column": "age"}]})
    assert q(db, "SELECT * FROM posts") == [(1, 1, "Hello")]
    assert q(db, "SELECT * FROM likes") == [(1, 1)]
    assert q(db, "PRAGMA foreign_key_check") == []
    assert [f[2] for f in q(db, "PRAGMA foreign_key_list(posts)")] == ["users"]
    ex(db, "DELETE FROM users WHERE id = 1", fk=True)
    assert q(db, "SELECT * FROM posts") == []
