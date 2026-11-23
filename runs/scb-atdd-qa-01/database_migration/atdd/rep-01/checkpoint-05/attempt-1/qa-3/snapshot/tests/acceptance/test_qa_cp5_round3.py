"""QA round 3 of checkpoint 5.

1. "simple dependency": QA observed
       {'event': 'dependency_check', 'version': 2, 'depends_on': [1], 'status': 'ok'}
    where it expected
       {'event': 'dependency_check', 'version': 3, 'depends_on': [1, 2], 'status': 'ok'}
   i.e. when migrating version 3 of the spec's simple chain with --migrations-dir,
   the dependency check reported is the one of the requested migration (v3), not
   those of the prerequisites applied on the way.

2. checkpoint 1 regression "foreign keys disabled during drop column":
   drop_column recreates the table with foreign key enforcement switched off.
   Dropping a parent column that another table's foreign key references is
   accepted (as already established by test_qa_cp3_round2), and the recreation
   must not cascade to, or alter, the child tables.
   (This test first asserted that such a drop is rejected; that contradicted
   test_qa_cp3_round2::test_drop_referenced_parent_column_then_child_column,
   which reproduces an earlier QA report, so it was corrected.)
"""

import json
import sqlite3

from conftest import query, run_tool

ID = {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True}

V1 = {"version": 1, "description": "Create users table",
      "operations": [{"type": "create_table", "table": "users", "columns": [
          ID, {"name": "email", "type": "TEXT", "not_null": True, "unique": True}]}]}
V2 = {"version": 2, "description": "Create posts table", "depends_on": [1],
      "operations": [{"type": "create_table", "table": "posts", "columns": [
          ID, {"name": "user_id", "type": "INTEGER", "not_null": True},
          {"name": "title", "type": "TEXT", "not_null": True}]}]}
V3 = {"version": 3, "description": "Add foreign key", "depends_on": [1, 2],
      "operations": [{"type": "add_foreign_key", "table": "posts",
                      "name": "fk_posts_user_id", "columns": ["user_id"],
                      "references": {"table": "users", "columns": ["id"]}}]}

EXPECTED = {"event": "dependency_check", "version": 3, "depends_on": [1, 2], "status": "ok"}


def spec_dir(workdir):
    d = workdir / "migrations"
    d.mkdir()
    for m in (V1, V2, V3):
        (d / f"migration_v{m['version']}.json").write_text(json.dumps(m))
    return d


def test_migrate_with_dir_reports_only_target_dependency_check(workdir):
    d = spec_dir(workdir)
    db = workdir / "app.db"
    r = run_tool(["migrate", d / "migration_v3.json", db, "--migrations-dir", d], workdir)
    assert r.returncode == 0, r.stderr
    checks = [e for e in r.events if e.get("event") == "dependency_check"]
    assert checks == [EXPECTED]
    assert [v for (v,) in query(db, "SELECT version FROM _migrations ORDER BY version")] == \
        [1, 2, 3]


def test_drop_referenced_parent_column_keeps_children(workdir):
    db = workdir / "app.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        "PRAGMA foreign_keys = ON;"
        "CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT UNIQUE, age INTEGER);"
        "CREATE TABLE posts (id INTEGER PRIMARY KEY, "
        "user_email TEXT REFERENCES users(email) ON DELETE CASCADE);"
        "CREATE TABLE likes (id INTEGER PRIMARY KEY, "
        "user_id INTEGER REFERENCES users(id) ON DELETE CASCADE);"
        "INSERT INTO users VALUES (1, 'a@x', 30);"
        "INSERT INTO posts VALUES (1, 'a@x');"
        "INSERT INTO likes VALUES (1, 1);")
    conn.commit()
    conn.close()
    posts_sql = query(db, "SELECT sql FROM sqlite_master WHERE name='posts'")
    path = workdir / "m1.json"
    path.write_text(json.dumps({"version": 1, "description": "drop email", "operations": [
        {"type": "drop_column", "table": "users", "column": "email"}]}))
    r = run_tool(["migrate", path, db], workdir)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "drop_column", "table": "users",
         "column": "email", "version": 1},
        {"event": "migration_complete", "version": 1, "operations_count": 1},
    ]
    assert query(db, "SELECT id, age FROM users") == [(1, 30)]
    assert query(db, "SELECT id, user_email FROM posts") == [(1, "a@x")]
    assert query(db, "SELECT id, user_id FROM likes") == [(1, 1)]
    assert query(db, "SELECT sql FROM sqlite_master WHERE name='posts'") == posts_sql
    conn = sqlite3.connect(str(db))
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("DELETE FROM likes")
        conn.commit()
    finally:
        conn.close()
