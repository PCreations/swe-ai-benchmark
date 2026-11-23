"""QA round 1 (checkpoint 5) regressions.

Covers the scenarios QA reported as failing:
- `migrate <file> <db> --migrations-dir <dir>` (single migration mode with
  dependency resolution: missing dependencies are applied first, transitively,
  already-applied ones are skipped, unknown dependencies are rejected).
- validate reports the migration file name (as in the spec examples).
- validate with an empty depends_on, where the validated file also lives
  (as a copy) in the migrations directory.
- create_table with "columns": [] as used verbatim in the spec (Example 2),
  which made validate/circular-dependency scenarios fail as "invalid file".
- checkpoint 1 regression around drop_column on tables with foreign keys.
"""

import json
import sqlite3

from test_rollback import fk_posts_user, posts_table, users_table


def dmig(version, *ops, depends_on=None, description=None):
    data = {
        "version": version,
        "description": description or f"Migration {version}",
        "operations": list(ops),
    }
    if depends_on is not None:
        data["depends_on"] = depends_on
    return data


def table_op(name):
    return {"type": "create_table", "table": name,
            "columns": [{"name": "id", "type": "INTEGER", "primary_key": True}]}


def write_dir(ws, migrations, dirname="migrations"):
    d = ws.path / dirname
    d.mkdir(exist_ok=True)
    for m in migrations:
        (d / f"migration_v{m['version']}.json").write_text(json.dumps(m))
    return d


def of(events, name):
    return [e for e in events if e.get("event") == name]


def chain():
    return [
        dmig(1, users_table(), description="Create users table"),
        dmig(2, posts_table(), depends_on=[1], description="Create posts table"),
        dmig(3, fk_posts_user(), depends_on=[1, 2], description="Add foreign key"),
    ]


# ------------------------------------------------- migrate with --migrations-dir


def test_qa5_migrate_with_migrations_dir_simple_dependency(ws):
    migs = chain()[:2]
    d = write_dir(ws, migs)
    res = ws.run("migrate", d / "migration_v2.json", ws.db, "--migrations-dir", d)
    assert res.returncode == 0, res.stderr
    assert ws.applied_versions() == [1, 2]
    assert {"users", "posts"} <= ws.tables()
    assert of(res.events, "migration_complete")[-1]["version"] == 2


def test_qa5_migrate_with_migrations_dir_option_before_positionals(ws):
    d = write_dir(ws, chain()[:2])
    res = ws.run("migrate", "--migrations-dir", d, d / "migration_v2.json", ws.db)
    assert res.returncode == 0, res.stderr
    assert ws.applied_versions() == [1, 2]


def test_qa5_migrate_transitive_dependencies(ws):
    d = write_dir(ws, chain())
    res = ws.run("migrate", d / "migration_v3.json", ws.db, "--migrations-dir", d)
    assert res.returncode == 0, res.stderr
    assert ws.applied_versions() == [1, 2, 3]
    completed = [e["version"] for e in of(res.events, "migration_complete")]
    assert completed == [1, 2, 3]
    fks = ws.query("SELECT \"table\", \"from\", \"to\" FROM pragma_foreign_key_list('posts')")
    assert fks == [("users", "user_id", "id")]


def test_qa5_migrate_skips_already_applied_dependencies(ws):
    migs = chain()
    d = write_dir(ws, migs)
    first = ws.run("migrate", d / "migration_v1.json", ws.db)
    assert first.returncode == 0, first.stderr
    con = sqlite3.connect(str(ws.db))
    con.execute("INSERT INTO users (email, name) VALUES ('a@x', 'A')")
    con.commit()
    con.close()
    res = ws.run("migrate", d / "migration_v3.json", ws.db, "--migrations-dir", d)
    assert res.returncode == 0, res.stderr
    assert ws.applied_versions() == [1, 2, 3]
    completed = [e["version"] for e in of(res.events, "migration_complete")]
    assert completed == [2, 3]
    started = [e.get("version") for e in of(res.events, "migration_started")]
    assert 1 not in started
    # v1 was not re-run: existing data still there.
    assert ws.query("SELECT email FROM users") == [("a@x",)]


def test_qa5_migrate_missing_dependency_with_dir_fails(ws):
    d = write_dir(ws, [dmig(1, table_op("t1")),
                       dmig(2, table_op("t2"), depends_on=[1, 10])])
    res = ws.run("migrate", d / "migration_v2.json", ws.db, "--migrations-dir", d)
    assert res.returncode == 1
    assert "Error: dependency version 10 not found" in res.stderr
    assert "t2" not in ws.tables()
    assert 2 not in ws.applied_versions()


def test_qa5_migrate_circular_dependency_with_dir_fails(ws):
    d = write_dir(ws, [dmig(1, table_op("t1"), depends_on=[3]),
                       dmig(2, table_op("t2"), depends_on=[1]),
                       dmig(3, table_op("t3"), depends_on=[2])])
    res = ws.run("migrate", d / "migration_v3.json", ws.db, "--migrations-dir", d)
    assert res.returncode == 1
    assert "Error: circular dependency detected" in res.stderr
    assert not ({"t1", "t2", "t3"} & ws.tables())


# --------------------------------------------------------------------- validate


def test_qa5_validate_reports_file_name(ws):
    migs = [dmig(3, table_op("t3")), dmig(4, table_op("t4")),
            dmig(5, fk_posts_user(), depends_on=[3, 4])]
    d = write_dir(ws, migs)
    res = ws.run("validate", d / "migration_v5.json", "--migrations-dir", d)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        {"event": "validation_started", "migration_file": "migration_v5.json"},
        {"event": "dependency_check", "version": 5, "depends_on": [3, 4], "status": "ok"},
        {"event": "validation_complete", "version": 5, "status": "valid"},
    ]


def test_qa5_validate_empty_depends_on_with_copy_in_dir(ws):
    m1 = dmig(1, table_op("t1"), depends_on=[])
    d = write_dir(ws, [m1, dmig(2, table_op("t2"), depends_on=[1])])
    f = ws.path / "migration_v1.json"
    f.write_text(json.dumps(m1))
    res = ws.run("validate", f, "--migrations-dir", d)
    assert res.returncode == 0, res.stderr
    assert res.events[-1] == {"event": "validation_complete", "version": 1,
                              "status": "valid"}
    assert not of(res.events, "circular_dependency_detected")


def test_qa5_validate_without_dir_empty_columns_table(ws):
    m = dmig(5, {"type": "create_table", "table": "table5", "columns": []},
             depends_on=[3, 4])
    f = ws.write_migration(m, name="migration_v5.json")
    res = ws.run("validate", f)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        {"event": "validation_started", "migration_file": "migration_v5.json"},
        {"event": "dependency_check", "version": 5, "depends_on": [3, 4],
         "status": "warning",
         "message": "cannot verify dependencies without --migrations-dir"},
        {"event": "validation_complete", "version": 5, "status": "valid"},
    ]


def test_qa5_validate_circular_dependency_spec_example2(ws):
    migs = [
        {"version": 1, "description": "Migration 1", "depends_on": [3],
         "operations": [{"type": "create_table", "table": "table1", "columns": []}]},
        {"version": 2, "description": "Migration 2", "depends_on": [1],
         "operations": [{"type": "create_table", "table": "table2", "columns": []}]},
        {"version": 3, "description": "Migration 3", "depends_on": [2],
         "operations": [{"type": "create_table", "table": "table3", "columns": []}]},
    ]
    d = write_dir(ws, migs)
    res = ws.run("validate", d / "migration_v1.json", "--migrations-dir", d)
    assert res.returncode == 1
    assert res.events == [
        {"event": "validation_started", "migration_file": "migration_v1.json"},
        {"event": "dependency_check", "version": 1, "depends_on": [3], "status": "ok"},
        {"event": "circular_dependency_detected", "cycle": [1, 3, 2, 1], "status": "error"},
        {"event": "validation_complete", "version": 1, "status": "invalid"},
    ]
    assert "Error: circular dependency detected: cycle [1, 3, 2, 1]" in res.stderr
    assert not ws.db.exists()


# ------------------------------------- checkpoint 1: drop_column with foreign keys


def _exec(ws, script):
    con = sqlite3.connect(str(ws.db))
    try:
        con.executescript(script)
        con.commit()
    finally:
        con.close()


def test_qa5_drop_column_on_child_with_fk_keeps_rows_and_rolls_back(ws):
    _exec(ws, """
        PRAGMA foreign_keys = ON;
        CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, extra TEXT);
        CREATE TABLE posts (
            id INTEGER PRIMARY KEY,
            user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            title TEXT
        );
        INSERT INTO users VALUES (1, 'A', 'x');
        INSERT INTO posts VALUES (1, 1, 't');
    """)
    res = ws.migrate(dmig(1, {"type": "drop_column", "table": "users", "column": "extra"}))
    assert res.returncode == 0, res.stderr
    res = ws.migrate(dmig(2, {"type": "drop_column", "table": "posts", "column": "title"}))
    assert res.returncode == 0, res.stderr
    # Cascades must not have fired while tables were recreated.
    assert ws.query("SELECT id, user_id FROM posts") == [(1, 1)]
    assert ws.query("SELECT id, name FROM users") == [(1, "A")]
    fks = ws.query("SELECT \"table\", \"from\", \"to\", on_delete "
                   "FROM pragma_foreign_key_list('posts')")
    assert fks == [("users", "user_id", "id", "CASCADE")]

    rb = ws.run("rollback", ws.db, "--to-version", "0")
    assert rb.returncode == 0, rb.stderr
    assert "title" in ws.columns("posts")
    assert "extra" in ws.columns("users")
    assert ws.query("SELECT id, user_id FROM posts") == [(1, 1)]
    assert ws.query("SELECT id, name FROM users") == [(1, "A")]
    fks = ws.query("SELECT \"table\", \"from\", \"to\", on_delete "
                   "FROM pragma_foreign_key_list('posts')")
    assert fks == [("users", "user_id", "id", "CASCADE")]
