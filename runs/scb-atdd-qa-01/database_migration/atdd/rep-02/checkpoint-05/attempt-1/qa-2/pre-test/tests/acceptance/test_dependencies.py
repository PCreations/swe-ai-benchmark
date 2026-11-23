"""Acceptance tests for Checkpoint 5: dependencies, validate and migrate-all."""

import json

import pytest

from test_data_migrations import assert_error, assert_ok
from test_rollback import add_age, fk_posts_user, posts_table, users_table


# ------------------------------------------------------------------ helpers


def table_op(name):
    return {
        "type": "create_table",
        "table": name,
        "columns": [{"name": "id", "type": "INTEGER", "primary_key": True}],
    }


def dmig(version, *ops, depends_on=None, description=None):
    data = {
        "version": version,
        "description": description or f"Migration {version}",
        "operations": list(ops),
    }
    if depends_on is not None:
        data["depends_on"] = depends_on
    return data


def write_dir(ws, migrations, dirname="migrations"):
    d = ws.path / dirname
    d.mkdir(exist_ok=True)
    for m in migrations:
        (d / f"migration_v{m['version']}.json").write_text(json.dumps(m))
    return d


def of(events, name):
    return [e for e in events if e.get("event") == name]


def assert_topological(order, migrations):
    pos = {v: i for i, v in enumerate(order)}
    for m in migrations:
        for dep in m.get("depends_on", []):
            assert pos[dep] < pos[m["version"]], f"{dep} must precede {m['version']} in {order}"


def example1():
    return [
        dmig(1, users_table(), description="Create users table"),
        dmig(2, posts_table(), depends_on=[1], description="Create posts table"),
        dmig(3, fk_posts_user(), depends_on=[1, 2], description="Add foreign key"),
    ]


def cycle_migrations():
    return [
        dmig(1, table_op("table1"), depends_on=[3]),
        dmig(2, table_op("table2"), depends_on=[1]),
        dmig(3, table_op("table3"), depends_on=[2]),
    ]


# ------------------------------------------------------------------ migrate-all


def test_migrate_all_example_chain_exact_output(ws):
    write_dir(ws, example1())
    res = ws.run("migrate-all", "--migrations-dir", "migrations/", ws.db)
    assert_ok(res)
    ev = res.events
    assert ev[0] == {"event": "scan_started", "directory": "migrations/"}
    discovered = of(ev, "migration_discovered")
    assert sorted((e["file"], e["version"]) for e in discovered) == [
        ("migration_v1.json", 1), ("migration_v2.json", 2), ("migration_v3.json", 3)]
    rest = ev[1 + len(discovered):]
    assert rest == [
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
    assert ws.applied_versions() == [1, 2, 3]
    assert {"users", "posts"} <= ws.tables()
    fks = ws.query("SELECT \"table\", \"from\", \"to\" FROM pragma_foreign_key_list('posts')")
    assert ("users", "user_id", "id") in fks


def test_migrate_all_complex_graph_topological_order(ws):
    migs = [
        dmig(1, table_op("t1")),
        dmig(2, table_op("t2"), depends_on=[1]),
        dmig(3, table_op("t3"), depends_on=[1]),
        dmig(4, table_op("t4"), depends_on=[2, 3]),
        dmig(5, table_op("t5"), depends_on=[4]),
    ]
    write_dir(ws, migs)
    res = ws.run("migrate-all", "--migrations-dir", "migrations", ws.db)
    assert_ok(res)
    order = of(res.events, "dependency_resolved")[0]["order"]
    assert sorted(order) == [1, 2, 3, 4, 5]
    assert_topological(order, migs)
    started = [e["version"] for e in of(res.events, "migration_started")]
    assert started == order
    assert of(res.events, "scan_complete")[0]["migrations_found"] == 5
    assert res.events[-1] == {"event": "batch_complete", "migrations_applied": 5,
                              "migrations_skipped": 0, "final_version": 5}
    assert ws.applied_versions() == [1, 2, 3, 4, 5]


def test_migrate_all_discovers_by_version_field_not_filename(ws):
    d = ws.path / "migrations"
    d.mkdir()
    (d / "zzz_first.json").write_text(json.dumps(dmig(1, users_table())))
    (d / "aaa_second.json").write_text(json.dumps(dmig(2, add_age(), depends_on=[1])))
    res = ws.run("migrate-all", "--migrations-dir", d, ws.db)
    assert_ok(res)
    disc = {e["file"]: e["version"] for e in of(res.events, "migration_discovered")}
    assert disc == {"zzz_first.json": 1, "aaa_second.json": 2}
    assert of(res.events, "dependency_resolved")[0]["order"] == [1, 2]
    assert ws.applied_versions() == [1, 2]
    assert "age" in ws.columns("users")


def test_migrate_all_skips_already_applied(ws):
    migs = [
        dmig(1, users_table(), description="Create users table"),
        dmig(2, add_age(), depends_on=[1], description="Add age column"),
        dmig(3, posts_table(), depends_on=[1]),
    ]
    d = write_dir(ws, migs)
    assert_ok(ws.run("migrate", d / "migration_v1.json", ws.db))
    res = ws.run("migrate-all", "--migrations-dir", d, ws.db)
    assert_ok(res)
    started = [e["version"] for e in of(res.events, "migration_started")]
    assert sorted(started) == [2, 3]
    assert res.events[-1] == {"event": "batch_complete", "migrations_applied": 2,
                              "migrations_skipped": 1, "final_version": 3}
    assert ws.applied_versions() == [1, 2, 3]


def test_migrate_all_rerun_skips_everything(ws):
    d = write_dir(ws, example1())
    assert_ok(ws.run("migrate-all", "--migrations-dir", d, ws.db))
    res = ws.run("migrate-all", "--migrations-dir", d, ws.db)
    assert_ok(res)
    assert of(res.events, "migration_started") == []
    assert res.events[-1] == {"event": "batch_complete", "migrations_applied": 0,
                              "migrations_skipped": 3, "final_version": 3}
    assert ws.applied_versions() == [1, 2, 3]


def test_migrate_all_circular_dependency_rejected(ws):
    d = write_dir(ws, cycle_migrations())
    res = ws.run("migrate-all", "--migrations-dir", d, ws.db)
    assert res.returncode == 1
    assert "Error:" in res.stderr
    assert of(res.events, "migration_started") == []
    assert ws.applied_versions() == []
    assert not ({"table1", "table2", "table3"} & (ws.tables() if ws.db.exists() else set()))


def test_migrate_all_missing_dependency(ws):
    d = write_dir(ws, [dmig(1, table_op("t1")), dmig(2, table_op("t2"), depends_on=[10])])
    res = ws.run("migrate-all", "--migrations-dir", d, ws.db)
    assert_error(res, "dependency version 10 not found")
    assert of(res.events, "migration_started") == []
    assert ws.applied_versions() == []


def test_migrate_all_future_dependency(ws):
    d = write_dir(ws, [dmig(5, table_op("t5"), depends_on=[6]), dmig(6, table_op("t6"))])
    res = ws.run("migrate-all", "--migrations-dir", d, ws.db)
    assert_error(res, "migration version 5 cannot depend on future version 6")
    assert of(res.events, "migration_started") == []
    assert ws.applied_versions() == []


def test_migrate_all_duplicate_versions_rejected(ws):
    d = ws.path / "migrations"
    d.mkdir()
    (d / "a.json").write_text(json.dumps(dmig(1, table_op("t1"))))
    (d / "b.json").write_text(json.dumps(dmig(1, table_op("t2"))))
    res = ws.run("migrate-all", "--migrations-dir", d, ws.db)
    assert res.returncode == 1
    assert "Error:" in res.stderr
    assert ws.applied_versions() == []


def test_migrate_all_self_dependency_rejected(ws):
    d = write_dir(ws, [dmig(1, table_op("t1"), depends_on=[1])])
    res = ws.run("migrate-all", "--migrations-dir", d, ws.db)
    assert res.returncode == 1
    assert "Error:" in res.stderr
    assert ws.applied_versions() == []


def test_migrate_all_failure_midway_keeps_earlier_and_exits_1(ws):
    migs = [
        dmig(1, users_table()),
        dmig(2, {"type": "add_column", "table": "nope",
                 "column": {"name": "x", "type": "INTEGER"}}, depends_on=[1]),
    ]
    d = write_dir(ws, migs)
    res = ws.run("migrate-all", "--migrations-dir", d, ws.db)
    assert res.returncode == 1
    assert "Error:" in res.stderr
    assert 2 not in ws.applied_versions()


# ------------------------------------------------------------------ migrate (single)


def test_migrate_single_with_satisfied_dependency(ws):
    d = write_dir(ws, [dmig(1, users_table()), dmig(2, add_age(), depends_on=[1])])
    assert_ok(ws.run("migrate", d / "migration_v1.json", ws.db))
    res = ws.run("migrate", d / "migration_v2.json", ws.db)
    assert_ok(res)
    assert ws.applied_versions() == [1, 2]
    assert "age" in ws.columns("users")


def test_migrate_single_with_unsatisfied_dependency_fails(ws):
    d = write_dir(ws, [dmig(1, table_op("t1")), dmig(2, table_op("t2"), depends_on=[1])])
    res = ws.run("migrate", d / "migration_v2.json", ws.db)
    assert res.returncode == 1
    assert "Error:" in res.stderr
    assert ws.applied_versions() == []
    assert "t2" not in (ws.tables() if ws.db.exists() else set())


def test_migrate_single_empty_depends_on_ok(ws):
    res = ws.migrate(dmig(1, table_op("t1"), depends_on=[]))
    assert_ok(res)
    assert ws.applied_versions() == [1]


# ------------------------------------------------------------------ validate


def test_validate_success_with_dir(ws):
    migs = [
        dmig(1, users_table()),
        dmig(2, posts_table(), depends_on=[1]),
        dmig(3, add_age(), depends_on=[1]),
        dmig(4, table_op("t4")),
        dmig(5, fk_posts_user(), depends_on=[3, 4]),
    ]
    write_dir(ws, migs)
    res = ws.run("validate", "migrations/migration_v5.json", "--migrations-dir", "migrations/")
    assert_ok(res)
    ev = res.events
    assert ev[0]["event"] == "validation_started"
    assert ev[0]["migration_file"].endswith("migration_v5.json")
    assert ev[1:] == [
        {"event": "dependency_check", "version": 5, "depends_on": [3, 4], "status": "ok"},
        {"event": "validation_complete", "version": 5, "status": "valid"},
    ]
    assert not ws.db.exists()


def test_validate_no_dependencies_no_dir(ws):
    p = ws.write_migration(dmig(5, table_op("t5")), name="migration_v5.json")
    res = ws.run("validate", "migration_v5.json")
    assert_ok(res)
    assert res.events == [
        {"event": "validation_started", "migration_file": "migration_v5.json"},
        {"event": "validation_complete", "version": 5, "status": "valid"},
    ]
    assert sorted(x.name for x in ws.path.iterdir()) == [p.name]


def test_validate_dependencies_without_dir_warns(ws):
    ws.write_migration(dmig(5, table_op("t5"), depends_on=[3, 4]), name="migration_v5.json")
    res = ws.run("validate", "migration_v5.json")
    assert_ok(res)
    assert res.events == [
        {"event": "validation_started", "migration_file": "migration_v5.json"},
        {"event": "dependency_check", "version": 5, "depends_on": [3, 4],
         "status": "warning", "message": "cannot verify dependencies without --migrations-dir"},
        {"event": "validation_complete", "version": 5, "status": "valid"},
    ]


def test_validate_circular_dependency_example(ws):
    write_dir(ws, cycle_migrations())
    res = ws.run("validate", "migrations/migration_v1.json", "--migrations-dir", "migrations/")
    assert_error(res, "circular dependency detected: cycle [1, 3, 2, 1]")
    ev = res.events
    assert ev[0]["event"] == "validation_started"
    assert {"event": "circular_dependency_detected", "cycle": [1, 3, 2, 1],
            "status": "error"} in ev
    assert ev[-1] == {"event": "validation_complete", "version": 1, "status": "invalid"}
    assert not ws.db.exists()


def test_validate_missing_dependency(ws):
    write_dir(ws, [dmig(1, table_op("t1")), dmig(5, table_op("t5"), depends_on=[1, 10])])
    res = ws.run("validate", "migrations/migration_v5.json", "--migrations-dir", "migrations")
    assert_error(res, "dependency version 10 not found")
    assert res.events[-1] == {"event": "validation_complete", "version": 5, "status": "invalid"}


def test_validate_future_dependency(ws):
    write_dir(ws, [dmig(5, table_op("t5"), depends_on=[6]), dmig(6, table_op("t6"))])
    res = ws.run("validate", "migrations/migration_v5.json", "--migrations-dir", "migrations")
    assert_error(res, "migration version 5 cannot depend on future version 6")
    assert res.events[-1] == {"event": "validation_complete", "version": 5, "status": "invalid"}


def test_validate_invalid_json_file(ws):
    ws.write_migration("{not json", name="migration_v5.json")
    res = ws.run("validate", "migration_v5.json")
    assert_error(res, "invalid migration file", "migration_v5.json")


def test_validate_does_not_modify_existing_database(ws):
    assert_ok(ws.migrate(dmig(1, users_table())))
    before = ws.db.read_bytes()
    d = write_dir(ws, [dmig(1, users_table()), dmig(2, add_age(), depends_on=[1])])
    res = ws.run("validate", d / "migration_v2.json", "--migrations-dir", d)
    assert_ok(res)
    assert ws.db.read_bytes() == before
    assert ws.applied_versions() == [1]


# ------------------------------------------------------------------ rollback with deps


def test_rollback_after_migrate_all_reverse_dependency_order(ws):
    migs = [
        dmig(1, table_op("t1")),
        dmig(2, table_op("t2"), depends_on=[1]),
        dmig(3, table_op("t3"), depends_on=[1]),
        dmig(4, table_op("t4"), depends_on=[2]),
        dmig(5, table_op("t5"), depends_on=[3, 4]),
    ]
    d = write_dir(ws, migs)
    assert_ok(ws.run("migrate-all", "--migrations-dir", d, ws.db))
    res = ws.run("rollback", ws.db, "--to-version", "2")
    assert_ok(res)
    rolled = [e["version"] for e in of(res.events, "rollback_started")]
    assert sorted(rolled) == [3, 4, 5]
    assert rolled[0] == 5
    assert ws.applied_versions() == [1, 2]
    assert {"t1", "t2"} <= ws.tables()
    assert not ({"t3", "t4", "t5"} & ws.tables())


def test_malformed_depends_on_rejected(ws):
    res = ws.migrate(dmig(1, table_op("t1"), depends_on="2"))
    assert res.returncode == 1
    assert "Error:" in res.stderr
    assert ws.applied_versions() == []


def test_migrate_all_empty_directory(ws):
    (ws.path / "migrations").mkdir()
    res = ws.run("migrate-all", "--migrations-dir", "migrations", ws.db)
    assert_ok(res)
    assert of(res.events, "dependency_resolved") == [
        {"event": "dependency_resolved", "order": []}]
    assert res.events[-1] == {"event": "batch_complete", "migrations_applied": 0,
                              "migrations_skipped": 0, "final_version": 0}
