"""QA round 3 of checkpoint 5.

1. "simple dependency": QA observed
       {'event': 'dependency_check', 'version': 2, 'depends_on': [1], 'status': 'ok'}
    where it expected
       {'event': 'dependency_check', 'version': 3, 'depends_on': [1, 2], 'status': 'ok'}
   i.e. when migrating version 3 of the spec's simple chain with --migrations-dir,
   the dependency check reported is the one of the requested migration (v3), not
   those of the prerequisites applied on the way.

2. checkpoint 1 regression "foreign keys disabled during drop column": because
   foreign keys are disabled while the table is recreated, the tool must verify
   integrity itself. Dropping a parent column that another table's foreign key
   references leaves a dangling foreign key ("foreign key mismatch") and must be
   rejected, leaving the database unchanged.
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


def test_drop_column_referenced_by_other_table_fk_is_rejected(workdir):
    db = workdir / "app.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        "CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT UNIQUE, age INTEGER);"
        "CREATE TABLE posts (id INTEGER PRIMARY KEY, "
        "user_email TEXT REFERENCES users(email) ON DELETE CASCADE);"
        "INSERT INTO users VALUES (1, 'a@x', 30);"
        "INSERT INTO posts VALUES (1, 'a@x');")
    conn.commit()
    conn.close()
    before = query(db, "SELECT sql FROM sqlite_master WHERE name='users'")
    path = workdir / "m1.json"
    path.write_text(json.dumps({"version": 1, "description": "drop email", "operations": [
        {"type": "drop_column", "table": "users", "column": "email"}]}))
    r = run_tool(["migrate", path, db], workdir)
    assert r.returncode == 1, r.stdout
    assert r.stderr.startswith("Error:")
    assert query(db, "SELECT sql FROM sqlite_master WHERE name='users'") == before
    assert query(db, "SELECT id, email, age FROM users") == [(1, "a@x", 30)]
    assert query(db, "SELECT id, user_email FROM posts") == [(1, "a@x")]
    # The child's foreign key is still usable (no "foreign key mismatch").
    conn = sqlite3.connect(str(db))
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("INSERT INTO posts VALUES (2, 'a@x')")
        conn.commit()
    finally:
        conn.close()
