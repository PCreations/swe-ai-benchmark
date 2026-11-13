"""Acceptance tests for checkpoint 5: dependency management and migration chains."""
import json

import pytest


def mig(version, ops=None, description=None, depends_on=None):
    m = {"version": version, "description": description or f"Migration {version}",
         "operations": ops if ops is not None else [
             {"type": "create_table", "table": f"table{version}",
              "columns": [{"name": "id", "type": "INTEGER", "primary_key": True}]}]}
    if depends_on is not None:
        m["depends_on"] = depends_on
    return m


def write_dir(runner, migrations, name="migrations"):
    d = runner.tmp / name
    d.mkdir(exist_ok=True)
    for m in migrations:
        if isinstance(m, tuple):
            fname, content = m
            (d / fname).write_text(content if isinstance(content, str) else json.dumps(content))
        else:
            (d / f"migration_v{m['version']}.json").write_text(json.dumps(m))
    return d


def migrate_all(runner, dirname="migrations/", db="app.db"):
    return runner.run_args("migrate-all", "--migrations-dir", dirname, db)


def validate(runner, file, dirname=None):
    args = ["validate", file]
    if dirname is not None:
        args += ["--migrations-dir", dirname]
    return runner.run_args(*args)


def assert_error(result, *fragments):
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "Error:" in result.stderr, result.stderr
    low = result.stderr.lower()
    for f in fragments:
        assert f.lower() in low, result.stderr


def db_tables(runner):
    if not runner.db.exists():
        return set()
    return {t for t in runner.tables() if not t.startswith("_") and not t.startswith("sqlite_")}


EX1 = [
    {
        "version": 1, "description": "Create users table",
        "operations": [{"type": "create_table", "table": "users", "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
            {"name": "email", "type": "TEXT", "not_null": True, "unique": True}]}],
    },
    {
        "version": 2, "description": "Create posts table", "depends_on": [1],
        "operations": [{"type": "create_table", "table": "posts", "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
            {"name": "user_id", "type": "INTEGER", "not_null": True},
            {"name": "title", "type": "TEXT", "not_null": True}]}],
    },
    {
        "version": 3, "description": "Add foreign key", "depends_on": [1, 2],
        "operations": [{"type": "add_foreign_key", "table": "posts", "name": "fk_posts_user_id",
                        "columns": ["user_id"],
                        "references": {"table": "users", "columns": ["id"]}}],
    },
]


# ------------------------------------------------------------------ migrate-all

def test_migrate_all_example1_exact_output(runner):
    write_dir(runner, EX1)
    r = migrate_all(runner)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert runner.events(r) == [
        {"event": "scan_started", "directory": "migrations/"},
        {"event": "migration_discovered", "file": "migration_v1.json", "version": 1},
        {"event": "migration_discovered", "file": "migration_v2.json", "version": 2},
        {"event": "migration_discovered", "file": "migration_v3.json", "version": 3},
        {"event": "scan_complete", "migrations_found": 3},
        {"event": "dependency_resolution_started"},
        {"event": "dependency_resolved", "order": [1, 2, 3]},
        {"event": "migration_started", "version": 1, "description": "Create users table"},
        {"event": "operation_applied", "type": "create_table", "table": "users", "version": 1},
        {"event": "migration_complete", "version": 1, "operations_count": 1},
        {"event": "migration_started", "version": 2, "description": "Create posts table"},
        {"event": "operation_applied", "type": "create_table", "table": "posts", "version": 2},
        {"event": "migration_complete", "version": 2, "operations_count": 1},
        {"event": "migration_started", "version": 3, "description": "Add foreign key"},
        {"event": "operation_applied", "type": "add_foreign_key", "table": "posts",
         "name": "fk_posts_user_id", "version": 3},
        {"event": "migration_complete", "version": 3, "operations_count": 1},
        {"event": "batch_complete", "migrations_applied": 3, "migrations_skipped": 0,
         "final_version": 3},
    ]
    assert [v for v, _ in runner.migrations()] == [1, 2, 3]
    assert {"users", "posts"} <= runner.tables()
    con = runner.connect()
    try:
        fks = con.execute('PRAGMA foreign_key_list("posts")').fetchall()
    finally:
        con.close()
    assert any(f[2] == "users" and f[3] == "user_id" for f in fks)


def test_migrate_all_skips_already_applied(runner):
    write_dir(runner, EX1)
    r = runner.migrate(EX1[0])
    assert r.returncode == 0, r.stderr
    r = migrate_all(runner)
    assert r.returncode == 0, (r.stdout, r.stderr)
    ev = runner.events(r)
    started = [e["version"] for e in ev if e["event"] == "migration_started"]
    assert started == [2, 3]
    assert ev[-1] == {"event": "batch_complete", "migrations_applied": 2,
                      "migrations_skipped": 1, "final_version": 3}
    assert [v for v, _ in runner.migrations()] == [1, 2, 3]


def test_migrate_all_rerun_applies_nothing(runner):
    write_dir(runner, EX1)
    r = migrate_all(runner)
    assert r.returncode == 0, r.stderr
    r = migrate_all(runner)
    assert r.returncode == 0, (r.stdout, r.stderr)
    ev = runner.events(r)
    assert not [e for e in ev if e["event"] == "migration_started"]
    assert {"event": "dependency_resolved", "order": [1, 2, 3]} in ev
    assert ev[-1] == {"event": "batch_complete", "migrations_applied": 0,
                      "migrations_skipped": 3, "final_version": 3}


def test_migrate_all_discovers_by_version_field_not_filename(runner):
    ms = [("a_users.json", EX1[0]), ("b_posts.json", EX1[1]), ("c_fk.json", EX1[2])]
    write_dir(runner, ms)
    r = migrate_all(runner)
    assert r.returncode == 0, (r.stdout, r.stderr)
    ev = runner.events(r)
    disc = {e["file"]: e["version"] for e in ev if e["event"] == "migration_discovered"}
    assert disc == {"a_users.json": 1, "b_posts.json": 2, "c_fk.json": 3}
    assert {"event": "scan_complete", "migrations_found": 3} in ev
    assert [v for v, _ in runner.migrations()] == [1, 2, 3]


def _assert_topological(order, deps):
    pos = {v: i for i, v in enumerate(order)}
    for v, ds in deps.items():
        for d in ds:
            assert pos[d] < pos[v], (order, v, d)


COMPLEX_DEPS = {1: [], 2: [1], 3: [1], 4: [2, 3], 5: [4]}


def complex_migrations():
    return [mig(v, depends_on=d or None) for v, d in COMPLEX_DEPS.items()]


def test_migrate_all_complex_graph_topological_order(runner):
    write_dir(runner, complex_migrations())
    r = migrate_all(runner)
    assert r.returncode == 0, (r.stdout, r.stderr)
    ev = runner.events(r)
    resolved = [e for e in ev if e["event"] == "dependency_resolved"]
    assert len(resolved) == 1
    order = resolved[0]["order"]
    assert sorted(order) == [1, 2, 3, 4, 5]
    _assert_topological(order, COMPLEX_DEPS)
    started = [e["version"] for e in ev if e["event"] == "migration_started"]
    assert started == order
    assert ev[-1] == {"event": "batch_complete", "migrations_applied": 5,
                      "migrations_skipped": 0, "final_version": 5}
    assert {f"table{v}" for v in range(1, 6)} <= runner.tables()


def test_migrate_all_circular_dependency_rejected(runner):
    write_dir(runner, [mig(1, depends_on=[3]), mig(2, depends_on=[1]), mig(3, depends_on=[2])])
    r = migrate_all(runner)
    assert_error(r, "circular dependency")
    assert not db_tables(runner)
    assert not any('"migration_started"' in l for l in r.stdout.splitlines())


def test_migrate_all_missing_dependency_rejected_before_any_apply(runner):
    write_dir(runner, [mig(1), mig(2, depends_on=[1]), mig(3, depends_on=[10])])
    r = migrate_all(runner)
    assert_error(r, "dependency version 10 not found")
    assert not db_tables(runner)
    assert not any('"migration_started"' in l for l in r.stdout.splitlines())


def test_migrate_all_future_dependency_rejected(runner):
    write_dir(runner, [mig(4), mig(5, depends_on=[6]), mig(6, depends_on=[4])])
    r = migrate_all(runner)
    assert_error(r, "migration version 5 cannot depend on future version 6")
    assert not db_tables(runner)


def test_migrate_all_duplicate_versions_rejected(runner):
    write_dir(runner, [("migration_v1.json", mig(1)), ("migration_v1_copy.json", mig(1)),
                       ("migration_v2.json", mig(2, depends_on=[1]))])
    r = migrate_all(runner)
    assert_error(r)
    assert not db_tables(runner)


def test_migrate_all_self_dependency_rejected(runner):
    write_dir(runner, [mig(1), mig(2, depends_on=[2])])
    r = migrate_all(runner)
    assert_error(r)
    assert not db_tables(runner)


# ---------------------------------------------------------------------- validate

def test_validate_success_with_dir_exact(runner):
    ms = [mig(1), mig(2, depends_on=[1]), mig(3, depends_on=[1]), mig(4, depends_on=[2]),
          mig(5, depends_on=[3, 4])]
    write_dir(runner, ms)
    r = validate(runner, "migrations/migration_v5.json", "migrations/")
    assert r.returncode == 0, (r.stdout, r.stderr)
    ev = runner.events(r)
    assert ev[0]["event"] == "validation_started"
    assert ev[0]["migration_file"].endswith("migration_v5.json")
    assert ev[1:] == [
        {"event": "dependency_check", "version": 5, "depends_on": [3, 4], "status": "ok"},
        {"event": "validation_complete", "version": 5, "status": "valid"},
    ]
    assert not (runner.tmp / "app.db").exists()


def test_validate_circular_dependency_example2(runner):
    write_dir(runner, [mig(1, depends_on=[3]), mig(2, depends_on=[1]), mig(3, depends_on=[2])])
    r = validate(runner, "migrations/migration_v1.json", "migrations/")
    assert_error(r, "circular dependency detected: cycle [1, 3, 2, 1]")
    ev = runner.events(r)
    assert ev[0]["event"] == "validation_started"
    assert ev[0]["migration_file"].endswith("migration_v1.json")
    assert ev[1:] == [
        {"event": "dependency_check", "version": 1, "depends_on": [3], "status": "ok"},
        {"event": "circular_dependency_detected", "cycle": [1, 3, 2, 1], "status": "error"},
        {"event": "validation_complete", "version": 1, "status": "invalid"},
    ]


def test_validate_no_dependencies_without_dir(runner):
    (runner.tmp / "migration_v5.json").write_text(json.dumps(mig(5)))
    r = validate(runner, "migration_v5.json")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert runner.events(r) == [
        {"event": "validation_started", "migration_file": "migration_v5.json"},
        {"event": "validation_complete", "version": 5, "status": "valid"},
    ]


def test_validate_dependencies_without_dir_warns(runner):
    (runner.tmp / "migration_v5.json").write_text(json.dumps(mig(5, depends_on=[3, 4])))
    r = validate(runner, "migration_v5.json")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert runner.events(r) == [
        {"event": "validation_started", "migration_file": "migration_v5.json"},
        {"event": "dependency_check", "version": 5, "depends_on": [3, 4], "status": "warning",
         "message": "cannot verify dependencies without --migrations-dir"},
        {"event": "validation_complete", "version": 5, "status": "valid"},
    ]


def test_validate_missing_dependency(runner):
    write_dir(runner, [mig(1), mig(5, depends_on=[1, 10])])
    r = validate(runner, "migrations/migration_v5.json", "migrations/")
    assert_error(r, "dependency version 10 not found")
    ev = runner.events(r)
    assert ev[-1] == {"event": "validation_complete", "version": 5, "status": "invalid"}


def test_validate_future_dependency(runner):
    write_dir(runner, [mig(4), mig(5, depends_on=[6]), mig(6, depends_on=[4])])
    r = validate(runner, "migrations/migration_v5.json", "migrations/")
    assert_error(r, "migration version 5 cannot depend on future version 6")
    ev = runner.events(r)
    assert ev[-1] == {"event": "validation_complete", "version": 5, "status": "invalid"}


def test_validate_invalid_json(runner):
    (runner.tmp / "migration_v5.json").write_text("{not valid json")
    r = validate(runner, "migration_v5.json")
    assert_error(r, "invalid migration file", "migration_v5.json")


def test_validate_does_not_touch_database(runner):
    write_dir(runner, EX1)
    r = validate(runner, "migrations/migration_v3.json", "migrations/")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert not db_tables(runner)
    assert not list(runner.tmp.glob("*.db"))


# ---------------------------------------------------------- single migrate mode

def test_single_migrate_with_unsatisfied_dependency_fails(runner):
    r = runner.migrate(mig(2, depends_on=[1]))
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Error:" in r.stderr
    assert "table2" not in db_tables(runner)


def test_single_migrate_with_satisfied_dependency_succeeds(runner):
    r = runner.migrate(mig(1))
    assert r.returncode == 0, r.stderr
    r = runner.migrate(mig(2, depends_on=[1]))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert [v for v, _ in runner.migrations()] == [1, 2]


# ------------------------------------------------------- rollback with deps

def test_rollback_after_migrate_all_respects_dependencies(runner):
    ms = [mig(1), mig(2), mig(3, depends_on=[1]), mig(4, depends_on=[2]),
          mig(5, depends_on=[3, 4])]
    write_dir(runner, ms)
    r = migrate_all(runner)
    assert r.returncode == 0, (r.stdout, r.stderr)
    r = runner.run_args("rollback", runner.db, "--to-version", 2)
    assert r.returncode == 0, (r.stdout, r.stderr)
    ev = runner.events(r)
    rolled = ev[-1]["versions_rolled_back"]
    assert ev[-1]["event"] == "rollback_finished"
    assert ev[-1]["final_version"] == 2
    assert rolled[0] == 5
    assert sorted(rolled) == [3, 4, 5]
    assert [v for v, _ in runner.migrations()] == [1, 2]
    assert {"table1", "table2"} == db_tables(runner)
