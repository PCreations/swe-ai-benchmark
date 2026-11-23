"""QA round 1 of checkpoint 5: dependency management.

Reproduces the scenarios QA reported as failing:
- single `migrate` with --migrations-dir resolves and applies dependencies
  (simple / transitive chains, already-applied dependencies are skipped);
- `validate` reports the migration file by its file name;
- validating a file that is also present in the migrations directory (same
  version) is not a duplicate-version error;
- spec examples use `create_table` with `"columns": []`; such files are valid
  migration files (validate without dir, circular dependency detection).
"""

import json

from conftest import query, run_tool, tables


ID = {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True}


def write(path, data):
    path.write_text(json.dumps(data))
    return path


def chain_dir(workdir):
    d = workdir / "migrations"
    d.mkdir()
    write(d / "migration_v1.json", {
        "version": 1, "description": "Create users table",
        "operations": [{"type": "create_table", "table": "users", "columns": [
            ID, {"name": "email", "type": "TEXT", "not_null": True, "unique": True}]}]})
    write(d / "migration_v2.json", {
        "version": 2, "description": "Create posts table", "depends_on": [1],
        "operations": [{"type": "create_table", "table": "posts", "columns": [
            ID, {"name": "user_id", "type": "INTEGER", "not_null": True},
            {"name": "title", "type": "TEXT", "not_null": True}]}]})
    write(d / "migration_v3.json", {
        "version": 3, "description": "Add foreign key", "depends_on": [2],
        "operations": [{"type": "add_foreign_key", "table": "posts",
                        "name": "fk_posts_user_id", "columns": ["user_id"],
                        "references": {"table": "users", "columns": ["id"]}}]})
    return d


def applied(db):
    return [r[0] for r in query(db, "SELECT version FROM _migrations ORDER BY version")]


def started(r):
    return [e["version"] for e in r.events if e.get("event") == "migration_started"]


def test_migrate_single_with_migrations_dir_applies_dependencies(workdir):
    d = chain_dir(workdir)
    db = workdir / "app.db"
    r = run_tool(["migrate", d / "migration_v2.json", db, "--migrations-dir", d], workdir)
    assert r.returncode == 0, r.stderr
    assert applied(db) == [1, 2]
    assert {"users", "posts"} <= tables(db)


def test_migrate_single_with_migrations_dir_transitive(workdir):
    d = chain_dir(workdir)
    db = workdir / "app.db"
    r = run_tool(["migrate", d / "migration_v3.json", db, "--migrations-dir", d], workdir)
    assert r.returncode == 0, r.stderr
    assert applied(db) == [1, 2, 3]
    assert started(r) == [1, 2, 3]
    fks = query(db, "PRAGMA foreign_key_list(posts)")
    assert [(f[2], f[3], f[4]) for f in fks] == [("users", "user_id", "id")]


def test_migrate_single_with_migrations_dir_skips_applied_dependencies(workdir):
    d = chain_dir(workdir)
    db = workdir / "app.db"
    r1 = run_tool(["migrate", d / "migration_v1.json", db], workdir)
    assert r1.returncode == 0, r1.stderr
    r = run_tool(["migrate", d / "migration_v3.json", db, "--migrations-dir", d], workdir)
    assert r.returncode == 0, r.stderr
    assert applied(db) == [1, 2, 3]
    assert 1 not in started(r)
    assert started(r) == [2, 3]


def test_validate_reports_file_name(workdir):
    d = workdir / "migrations"
    d.mkdir()
    for v, deps in ((3, None), (4, [3]), (5, [3, 4])):
        m = {"version": v, "description": f"m{v}",
             "operations": [{"type": "create_table", "table": f"t{v}", "columns": [ID]}]}
        if deps:
            m["depends_on"] = deps
        write(d / f"migration_v{v}.json", m)
    r = run_tool(["validate", d / "migration_v5.json", "--migrations-dir", d], workdir)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "validation_started", "migration_file": "migration_v5.json"},
        {"event": "dependency_check", "version": 5, "depends_on": [3, 4], "status": "ok"},
        {"event": "validation_complete", "version": 5, "status": "valid"},
    ]


def test_validate_copy_of_dir_migration_with_empty_depends_on(workdir):
    d = workdir / "migrations"
    d.mkdir()
    m1 = {"version": 1, "description": "Create users", "depends_on": [],
          "operations": [{"type": "create_table", "table": "users", "columns": [ID]}]}
    m2 = {"version": 2, "description": "Create posts", "depends_on": [1],
          "operations": [{"type": "create_table", "table": "posts", "columns": [ID]}]}
    write(d / "migration_v1.json", m1)
    write(d / "migration_v2.json", m2)
    target = write(workdir / "migration_v1.json", m1)
    r = run_tool(["validate", target, "--migrations-dir", d], workdir)
    assert r.returncode == 0, r.stderr
    assert r.events[-1] == {"event": "validation_complete", "version": 1, "status": "valid"}
    assert not any(e.get("status") == "error" for e in r.events)


def test_validate_without_dir_accepts_empty_columns(workdir):
    target = write(workdir / "migration_v5.json", {
        "version": 5, "description": "Migration 5", "depends_on": [3, 4],
        "operations": [{"type": "create_table", "table": "table5", "columns": []}]})
    r = run_tool(["validate", target], workdir)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "validation_started", "migration_file": "migration_v5.json"},
        {"event": "dependency_check", "version": 5, "depends_on": [3, 4],
         "status": "warning",
         "message": "cannot verify dependencies without --migrations-dir"},
        {"event": "validation_complete", "version": 5, "status": "valid"},
    ]


def cycle_dir(workdir):
    d = workdir / "migrations"
    d.mkdir()
    for v, dep in ((1, 3), (2, 1), (3, 2)):
        write(d / f"migration_v{v}.json", {
            "version": v, "description": f"Migration {v}", "depends_on": [dep],
            "operations": [{"type": "create_table", "table": f"table{v}", "columns": []}]})
    return d


def test_validate_circular_dependency_spec_example(workdir):
    d = cycle_dir(workdir)
    r = run_tool(["validate", d / "migration_v1.json", "--migrations-dir", d], workdir)
    assert r.returncode == 1
    assert "Error: circular dependency detected: cycle [1, 3, 2, 1]" in r.stderr
    assert r.events == [
        {"event": "validation_started", "migration_file": "migration_v1.json"},
        {"event": "dependency_check", "version": 1, "depends_on": [3], "status": "ok"},
        {"event": "circular_dependency_detected", "cycle": [1, 3, 2, 1], "status": "error"},
        {"event": "validation_complete", "version": 1, "status": "invalid"},
    ]


def test_migrate_all_circular_dependency_spec_example(workdir):
    d = cycle_dir(workdir)
    r = run_tool(["migrate-all", "--migrations-dir", d, workdir / "app.db"], workdir)
    assert r.returncode == 1
    assert "circular dependency detected" in r.stderr
    assert any(e.get("event") == "circular_dependency_detected" for e in r.events)
