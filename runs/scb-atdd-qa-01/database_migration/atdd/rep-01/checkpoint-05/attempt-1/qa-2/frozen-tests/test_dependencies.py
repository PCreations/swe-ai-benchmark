"""Acceptance tests for Checkpoint 5: dependency management and migration chains."""

import json

import pytest

from conftest import query, run_tool, table_info, tables


def col(name, type_="TEXT", **kw):
    d = {"name": name, "type": type_}
    d.update(kw)
    return d


ID = col("id", "INTEGER", primary_key=True, auto_increment=True)


def mig(version, *ops, depends_on=None, description=None):
    data = {"version": version, "description": description or f"Migration {version}",
            "operations": list(ops)}
    if depends_on is not None:
        data["depends_on"] = depends_on
    return data


def simple(version, depends_on=None, table=None):
    return mig(version, {"type": "create_table", "table": table or f"table{version}",
                         "columns": [ID]}, depends_on=depends_on)


def write_dir(workdir, migrations, name="migrations"):
    d = workdir / name
    d.mkdir(exist_ok=True)
    for m in migrations:
        (d / f"migration_v{m['version']}.json").write_text(json.dumps(m))
    return d


def assert_error(r, *substrings):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Error:" in r.stderr
    low = r.stderr.lower()
    for s in substrings:
        assert s.lower() in low, r.stderr


def safe_events(r):
    out = []
    for line in r.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def migrate_all(workdir, db="app.db", dirname="migrations/"):
    return run_tool(["migrate-all", "--migrations-dir", dirname, workdir / db], workdir)


def validate(workdir, file, dirname=None):
    args = ["validate", file]
    if dirname is not None:
        args += ["--migrations-dir", dirname]
    return run_tool(args, workdir)


def versions(db):
    return [r[0] for r in query(db, "SELECT version FROM _migrations ORDER BY version")]


EXAMPLE1 = [
    mig(1, {"type": "create_table", "table": "users", "columns": [
        ID, col("email", not_null=True, unique=True)]}, description="Create users table"),
    mig(2, {"type": "create_table", "table": "posts", "columns": [
        ID, col("user_id", "INTEGER", not_null=True), col("title", not_null=True)]},
        depends_on=[1], description="Create posts table"),
    mig(3, {"type": "add_foreign_key", "table": "posts", "name": "fk_posts_user_id",
            "columns": ["user_id"], "references": {"table": "users", "columns": ["id"]}},
        depends_on=[1, 2], description="Add foreign key"),
]


# ------------------------------------------------------------------ migrate-all


def test_migrate_all_example1_output(workdir):
    write_dir(workdir, EXAMPLE1)
    r = migrate_all(workdir)
    assert r.returncode == 0, (r.stdout, r.stderr)
    ev = r.events
    assert ev[0]["event"] == "scan_started"
    assert ev[0]["directory"].rstrip("/") == "migrations"
    discovered = [e for e in ev if e["event"] == "migration_discovered"]
    assert sorted((e["file"], e["version"]) for e in discovered) == [
        ("migration_v1.json", 1), ("migration_v2.json", 2), ("migration_v3.json", 3)]
    assert ev[1:4] == discovered
    assert ev[4:] == [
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
    db = workdir / "app.db"
    assert {"users", "posts"} <= tables(db)
    assert versions(db) == [1, 2, 3]
    fks = query(db, 'PRAGMA foreign_key_list("posts")')
    assert any(f[2] == "users" for f in fks)


def test_migrate_all_complex_graph_valid_topological_order(workdir):
    deps = {1: [], 2: [1], 3: [1], 4: [2, 3], 5: [4]}
    write_dir(workdir, [simple(v, d or None) for v, d in deps.items()])
    r = migrate_all(workdir)
    assert r.returncode == 0, (r.stdout, r.stderr)
    resolved = [e for e in r.events if e["event"] == "dependency_resolved"]
    assert len(resolved) == 1
    order = resolved[0]["order"]
    assert sorted(order) == [1, 2, 3, 4, 5]
    for v, ds in deps.items():
        for d in ds:
            assert order.index(d) < order.index(v), order
    started = [e["version"] for e in r.events if e["event"] == "migration_started"]
    assert started == order
    batch = r.events[-1]
    assert batch == {"event": "batch_complete", "migrations_applied": 5,
                     "migrations_skipped": 0, "final_version": 5}
    assert {f"table{v}" for v in deps} <= tables(workdir / "app.db")


def test_migrate_all_discovers_by_version_field_not_filename(workdir):
    d = workdir / "migrations"
    d.mkdir()
    (d / "b_first.json").write_text(json.dumps(simple(1)))
    (d / "a_second.json").write_text(json.dumps(simple(2, [1])))
    r = migrate_all(workdir)
    assert r.returncode == 0, (r.stdout, r.stderr)
    discovered = {e["file"]: e["version"] for e in r.events
                  if e["event"] == "migration_discovered"}
    assert discovered == {"b_first.json": 1, "a_second.json": 2}
    resolved = [e for e in r.events if e["event"] == "dependency_resolved"][0]
    assert resolved["order"] == [1, 2]
    assert versions(workdir / "app.db") == [1, 2]


def test_migrate_all_skips_already_applied(workdir):
    write_dir(workdir, EXAMPLE1)
    single = workdir / "single_v1.json"
    single.write_text(json.dumps(EXAMPLE1[0]))
    r = run_tool(["migrate", single, workdir / "app.db"], workdir)
    assert r.returncode == 0, (r.stdout, r.stderr)

    r = migrate_all(workdir)
    assert r.returncode == 0, (r.stdout, r.stderr)
    started = [e["version"] for e in r.events if e["event"] == "migration_started"]
    assert started == [2, 3]
    assert r.events[-1] == {"event": "batch_complete", "migrations_applied": 2,
                            "migrations_skipped": 1, "final_version": 3}
    assert versions(workdir / "app.db") == [1, 2, 3]


def test_migrate_all_second_run_is_noop(workdir):
    write_dir(workdir, EXAMPLE1)
    r = migrate_all(workdir)
    assert r.returncode == 0, (r.stdout, r.stderr)
    r = migrate_all(workdir)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert not [e for e in r.events if e["event"] == "migration_started"]
    assert r.events[-1] == {"event": "batch_complete", "migrations_applied": 0,
                            "migrations_skipped": 3, "final_version": 3}
    assert versions(workdir / "app.db") == [1, 2, 3]


def test_migrate_all_circular_dependency_rejected_before_applying(workdir):
    write_dir(workdir, [simple(1, [3]), simple(2, [1]), simple(3, [2])])
    r = migrate_all(workdir)
    assert_error(r, "circular dependency detected")
    db = workdir / "app.db"
    if db.exists():
        assert not ({"table1", "table2", "table3"} & tables(db))
    assert not [e for e in safe_events(r) if e["event"] == "migration_started"]


def test_migrate_all_missing_dependency(workdir):
    write_dir(workdir, [simple(1), simple(2, [10])])
    r = migrate_all(workdir)
    assert_error(r, "dependency version 10 not found")
    db = workdir / "app.db"
    if db.exists():
        assert not ({"table1", "table2"} & tables(db))


def test_migrate_all_future_dependency(workdir):
    write_dir(workdir, [simple(5, [6]), simple(6)])
    r = migrate_all(workdir)
    assert_error(r, "migration version 5 cannot depend on future version 6")
    db = workdir / "app.db"
    if db.exists():
        assert not ({"table5", "table6"} & tables(db))


def test_migrate_all_duplicate_versions_rejected(workdir):
    d = write_dir(workdir, [simple(1)])
    (d / "other.json").write_text(json.dumps(simple(1, table="dup")))
    r = migrate_all(workdir)
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Error:" in r.stderr
    db = workdir / "app.db"
    if db.exists():
        assert not ({"table1", "dup"} & tables(db))


def test_migrate_all_stops_on_failing_migration(workdir):
    bad = mig(2, {"type": "add_column", "table": "nope", "column": col("x")}, depends_on=[1])
    write_dir(workdir, [simple(1), bad, simple(3, [2])])
    r = migrate_all(workdir)
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Error:" in r.stderr
    assert "table3" not in tables(workdir / "app.db")
    assert 3 not in versions(workdir / "app.db")


# ------------------------------------------------------------------ validate


def test_validate_single_no_dependencies(workdir):
    f = workdir / "migration_v5.json"
    f.write_text(json.dumps(simple(5)))
    r = validate(workdir, "migration_v5.json")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.events == [
        {"event": "validation_started", "migration_file": "migration_v5.json"},
        {"event": "validation_complete", "version": 5, "status": "valid"},
    ]


def test_validate_with_dependencies_without_dir_warns(workdir):
    (workdir / "migration_v5.json").write_text(json.dumps(simple(5, [3, 4])))
    r = validate(workdir, "migration_v5.json")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.events == [
        {"event": "validation_started", "migration_file": "migration_v5.json"},
        {"event": "dependency_check", "version": 5, "depends_on": [3, 4],
         "status": "warning",
         "message": "cannot verify dependencies without --migrations-dir"},
        {"event": "validation_complete", "version": 5, "status": "valid"},
    ]


def test_validate_with_dir_success(workdir):
    write_dir(workdir, [simple(1), simple(2, [1]), simple(3, [1]), simple(4, [2]),
                        simple(5, [3, 4])])
    r = validate(workdir, "migrations/migration_v5.json", "migrations/")
    assert r.returncode == 0, (r.stdout, r.stderr)
    ev = r.events
    assert len(ev) == 3, ev
    assert ev[0]["event"] == "validation_started"
    assert ev[0]["migration_file"].endswith("migration_v5.json")
    assert ev[1:] == [
        {"event": "dependency_check", "version": 5, "depends_on": [3, 4], "status": "ok"},
        {"event": "validation_complete", "version": 5, "status": "valid"},
    ]


def test_validate_circular_dependency(workdir):
    write_dir(workdir, [simple(1, [3]), simple(2, [1]), simple(3, [2])])
    r = validate(workdir, "migrations/migration_v1.json", "migrations/")
    assert r.returncode == 1, (r.stdout, r.stderr)
    ev = r.events
    assert ev[0]["event"] == "validation_started"
    assert ev[0]["migration_file"].endswith("migration_v1.json")
    assert ev[1:] == [
        {"event": "dependency_check", "version": 1, "depends_on": [3], "status": "ok"},
        {"event": "circular_dependency_detected", "cycle": [1, 3, 2, 1], "status": "error"},
        {"event": "validation_complete", "version": 1, "status": "invalid"},
    ]
    assert "Error: circular dependency detected: cycle [1, 3, 2, 1]" in r.stderr


def test_validate_missing_dependency(workdir):
    write_dir(workdir, [simple(1), simple(2, [1, 10])])
    r = validate(workdir, "migrations/migration_v2.json", "migrations/")
    assert_error(r, "dependency version 10 not found")
    ev = safe_events(r)
    assert ev and ev[-1] == {"event": "validation_complete", "version": 2,
                             "status": "invalid"}


def test_validate_future_dependency(workdir):
    write_dir(workdir, [simple(5, [6]), simple(6)])
    r = validate(workdir, "migrations/migration_v5.json", "migrations/")
    assert_error(r, "migration version 5 cannot depend on future version 6")
    ev = safe_events(r)
    assert ev and ev[-1] == {"event": "validation_complete", "version": 5,
                             "status": "invalid"}


def test_validate_self_dependency_rejected(workdir):
    write_dir(workdir, [simple(1), simple(2, [2])])
    r = validate(workdir, "migrations/migration_v2.json", "migrations/")
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Error:" in r.stderr


def test_validate_invalid_json(workdir):
    (workdir / "migration_v5.json").write_text("{not json")
    r = validate(workdir, "migration_v5.json")
    assert_error(r, "invalid migration file")


def test_validate_invalid_depends_on_type(workdir):
    data = simple(2)
    data["depends_on"] = "1"
    (workdir / "migration_v2.json").write_text(json.dumps(data))
    r = validate(workdir, "migration_v2.json")
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Error:" in r.stderr


def test_validate_empty_depends_on_is_valid(workdir):
    (workdir / "migration_v1.json").write_text(json.dumps(simple(1, [])))
    r = validate(workdir, "migration_v1.json")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.events[-1] == {"event": "validation_complete", "version": 1, "status": "valid"}


def test_validate_does_not_touch_files(workdir):
    write_dir(workdir, EXAMPLE1)
    before = sorted(p.name for p in workdir.rglob("*"))
    r = validate(workdir, "migrations/migration_v3.json", "migrations/")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert sorted(p.name for p in workdir.rglob("*")) == before


# ------------------------------------------------------------------ single migrate


def test_single_migrate_with_satisfied_dependencies(workdir):
    for m in EXAMPLE1:
        p = workdir / f"m{m['version']}.json"
        p.write_text(json.dumps(m))
        r = run_tool(["migrate", p, workdir / "app.db"], workdir)
        assert r.returncode == 0, (m["version"], r.stdout, r.stderr)
    assert versions(workdir / "app.db") == [1, 2, 3]


def test_single_migrate_with_unsatisfied_dependencies_fails(workdir):
    p1 = workdir / "m1.json"
    p1.write_text(json.dumps(simple(1)))
    assert run_tool(["migrate", p1, workdir / "app.db"], workdir).returncode == 0
    p3 = workdir / "m3.json"
    p3.write_text(json.dumps(simple(3, [1, 2])))
    r = run_tool(["migrate", p3, workdir / "app.db"], workdir)
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Error:" in r.stderr
    assert "table3" not in tables(workdir / "app.db")
    assert versions(workdir / "app.db") == [1]


# ------------------------------------------------------------------ rollback


def test_rollback_after_migrate_all_respects_dependencies(workdir):
    deps = {1: None, 2: [1], 3: [1], 4: [2, 3], 5: [3, 4]}
    write_dir(workdir, [simple(v, d) for v, d in deps.items()])
    r = migrate_all(workdir)
    assert r.returncode == 0, (r.stdout, r.stderr)
    db = workdir / "app.db"
    r = run_tool(["rollback", db, "--to-version", "2"], workdir)
    assert r.returncode == 0, (r.stdout, r.stderr)
    rolled = [e["version"] for e in r.events if e["event"] == "rollback_started"]
    assert sorted(rolled) == [3, 4, 5]
    for v, ds in deps.items():
        for d in ds or []:
            if v in rolled and d in rolled:
                assert rolled.index(v) < rolled.index(d), rolled
    assert versions(db) == [1, 2]
    t = tables(db)
    assert {"table1", "table2"} <= t
    assert not ({"table3", "table4", "table5"} & t)
    assert table_info(db, "table1")
