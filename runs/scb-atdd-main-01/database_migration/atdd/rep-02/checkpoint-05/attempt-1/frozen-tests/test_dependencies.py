"""Acceptance tests for checkpoint 5: dependencies, validate and migrate-all."""

import json
import subprocess
import sys

import pytest

from conftest import TOOL, parse_jsonl


# ------------------------------------------------------------------ helpers


def run(cwd, *args):
    return subprocess.run(
        [sys.executable, str(TOOL), *[str(a) for a in args]],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=30,
        stdin=subprocess.DEVNULL,
    )


def ok(res):
    assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr!r}"
    return parse_jsonl(res.stdout)


def err(res, fragment=None):
    assert res.returncode == 1, f"stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "Error" in res.stderr, res.stderr
    if fragment is not None:
        assert fragment in res.stderr, res.stderr
    return res


def mig(version, *ops, description=None, depends_on=None):
    data = {
        "version": version,
        "description": description or f"Migration {version}",
        "operations": list(ops),
    }
    if depends_on is not None:
        data["depends_on"] = depends_on
    return data


def table_op(name, extra_cols=()):
    cols = [{"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True}]
    cols.extend(extra_cols)
    return {"type": "create_table", "table": name, "columns": cols}


def write(dirpath, data, name):
    dirpath.mkdir(parents=True, exist_ok=True)
    path = dirpath / name
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return path


USERS_V1 = {
    "version": 1,
    "description": "Create users table",
    "operations": [
        {
            "type": "create_table",
            "table": "users",
            "columns": [
                {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
                {"name": "email", "type": "TEXT", "not_null": True, "unique": True},
            ],
        }
    ],
}

POSTS_V2 = {
    "version": 2,
    "description": "Create posts table",
    "depends_on": [1],
    "operations": [
        {
            "type": "create_table",
            "table": "posts",
            "columns": [
                {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
                {"name": "user_id", "type": "INTEGER", "not_null": True},
                {"name": "title", "type": "TEXT", "not_null": True},
            ],
        }
    ],
}

FK_V3 = {
    "version": 3,
    "description": "Add foreign key",
    "depends_on": [1, 2],
    "operations": [
        {
            "type": "add_foreign_key",
            "table": "posts",
            "name": "fk_posts_user_id",
            "columns": ["user_id"],
            "references": {"table": "users", "columns": ["id"]},
        }
    ],
}


def example1(mdir):
    write(mdir, USERS_V1, "migration_v1.json")
    write(mdir, POSTS_V2, "migration_v2.json")
    write(mdir, FK_V3, "migration_v3.json")


def cycle_example(mdir):
    for v, dep in ((1, 3), (2, 1), (3, 2)):
        write(
            mdir,
            {
                "version": v,
                "description": f"Migration {v}",
                "depends_on": [dep],
                "operations": [{"type": "create_table", "table": f"table{v}", "columns": []}],
            },
            f"migration_v{v}.json",
        )


def tables(db):
    import sqlite3

    con = sqlite3.connect(str(db))
    try:
        return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        con.close()


def applied_versions(db):
    import sqlite3

    con = sqlite3.connect(str(db))
    try:
        return [r[0] for r in con.execute("SELECT version FROM _migrations ORDER BY version")]
    finally:
        con.close()


def assert_topo(order, deps):
    pos = {v: i for i, v in enumerate(order)}
    for v, ds in deps.items():
        for d in ds:
            assert pos[d] < pos[v], f"{d} must come before {v} in {order}"


# ------------------------------------------------------------------ migrate-all


def test_migrate_all_example1_exact_output(tmp_path):
    example1(tmp_path / "migrations")
    events = ok(run(tmp_path, "migrate-all", "--migrations-dir", "migrations/", "app.db"))
    assert events[0] == {"event": "scan_started", "directory": "migrations/"}
    discovered = [e for e in events if e["event"] == "migration_discovered"]
    assert sorted((e["file"], e["version"]) for e in discovered) == [
        ("migration_v1.json", 1),
        ("migration_v2.json", 2),
        ("migration_v3.json", 3),
    ]
    rest = events[1 + len(discovered):]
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
    db = tmp_path / "app.db"
    assert {"users", "posts"} <= tables(db)
    assert applied_versions(db) == [1, 2, 3]


def test_migrate_all_skips_already_applied(tmp_path):
    mdir = tmp_path / "migrations"
    example1(mdir)
    ok(run(tmp_path, "migrate", mdir / "migration_v1.json", "app.db"))
    events = ok(run(tmp_path, "migrate-all", "--migrations-dir", "migrations/", "app.db"))
    started = [e["version"] for e in events if e["event"] == "migration_started"]
    assert started == [2, 3]
    assert events[-1] == {"event": "batch_complete", "migrations_applied": 2,
                          "migrations_skipped": 1, "final_version": 3}
    assert applied_versions(tmp_path / "app.db") == [1, 2, 3]


def test_migrate_all_rerun_applies_nothing(tmp_path):
    example1(tmp_path / "migrations")
    ok(run(tmp_path, "migrate-all", "--migrations-dir", "migrations/", "app.db"))
    events = ok(run(tmp_path, "migrate-all", "--migrations-dir", "migrations/", "app.db"))
    assert not [e for e in events if e["event"] == "migration_started"]
    assert events[-1] == {"event": "batch_complete", "migrations_applied": 0,
                          "migrations_skipped": 3, "final_version": 3}


def test_migrate_all_discovers_by_version_field_not_filename(tmp_path):
    mdir = tmp_path / "migrations"
    write(mdir, mig(1, table_op("a")), "zzz_first.json")
    write(mdir, mig(2, table_op("b"), depends_on=[1]), "aaa_second.json")
    events = ok(run(tmp_path, "migrate-all", "--migrations-dir", "migrations/", "app.db"))
    discovered = sorted((e["file"], e["version"]) for e in events
                        if e["event"] == "migration_discovered")
    assert discovered == [("aaa_second.json", 2), ("zzz_first.json", 1)]
    resolved = [e for e in events if e["event"] == "dependency_resolved"]
    assert resolved == [{"event": "dependency_resolved", "order": [1, 2]}]
    started = [e["version"] for e in events if e["event"] == "migration_started"]
    assert started == [1, 2]
    assert {"a", "b"} <= tables(tmp_path / "app.db")


def test_migrate_all_complex_graph_topological_order(tmp_path):
    mdir = tmp_path / "migrations"
    deps = {1: [], 2: [1], 3: [1], 4: [2, 3], 5: [4]}
    for v, ds in deps.items():
        write(mdir, mig(v, table_op(f"t{v}"), depends_on=ds), f"migration_v{v}.json")
    events = ok(run(tmp_path, "migrate-all", "--migrations-dir", "migrations/", "app.db"))
    (resolved,) = [e for e in events if e["event"] == "dependency_resolved"]
    order = resolved["order"]
    assert sorted(order) == [1, 2, 3, 4, 5]
    assert_topo(order, deps)
    started = [e["version"] for e in events if e["event"] == "migration_started"]
    assert started == order
    assert {e["event"] for e in events} >= {"scan_complete"}
    assert [e for e in events if e["event"] == "scan_complete"] == [
        {"event": "scan_complete", "migrations_found": 5}
    ]
    assert events[-1] == {"event": "batch_complete", "migrations_applied": 5,
                          "migrations_skipped": 0, "final_version": 5}
    assert applied_versions(tmp_path / "app.db") == [1, 2, 3, 4, 5]


def test_migrate_all_without_depends_on_field(tmp_path):
    mdir = tmp_path / "migrations"
    write(mdir, mig(1, table_op("a")), "migration_v1.json")
    write(mdir, mig(2, table_op("b"), depends_on=[]), "migration_v2.json")
    events = ok(run(tmp_path, "migrate-all", "--migrations-dir", "migrations/", "app.db"))
    assert events[-1] == {"event": "batch_complete", "migrations_applied": 2,
                          "migrations_skipped": 0, "final_version": 2}


def test_migrate_all_circular_dependency_rejected(tmp_path):
    cycle_example(tmp_path / "migrations")
    res = err(run(tmp_path, "migrate-all", "--migrations-dir", "migrations/", "app.db"),
              "circular dependency detected")
    events = parse_jsonl(res.stdout)
    assert not [e for e in events if e["event"] in ("migration_started", "migration_complete",
                                                     "batch_complete")]
    db = tmp_path / "app.db"
    if db.exists():
        assert not ({"table1", "table2", "table3"} & tables(db))


def test_migrate_all_missing_dependency(tmp_path):
    mdir = tmp_path / "migrations"
    write(mdir, mig(1, table_op("a")), "migration_v1.json")
    write(mdir, mig(2, table_op("b"), depends_on=[1, 10]), "migration_v2.json")
    res = err(run(tmp_path, "migrate-all", "--migrations-dir", "migrations/", "app.db"),
              "Error: dependency version 10 not found")
    assert not [e for e in parse_jsonl(res.stdout) if e["event"] == "migration_complete"]
    db = tmp_path / "app.db"
    if db.exists():
        assert not ({"a", "b"} & tables(db))


def test_migrate_all_future_dependency(tmp_path):
    mdir = tmp_path / "migrations"
    write(mdir, mig(5, table_op("a"), depends_on=[6]), "migration_v5.json")
    write(mdir, mig(6, table_op("b")), "migration_v6.json")
    res = err(run(tmp_path, "migrate-all", "--migrations-dir", "migrations/", "app.db"),
              "Error: migration version 5 cannot depend on future version 6")
    assert not [e for e in parse_jsonl(res.stdout) if e["event"] == "migration_complete"]


def test_migrate_all_duplicate_versions_rejected(tmp_path):
    mdir = tmp_path / "migrations"
    write(mdir, mig(1, table_op("a")), "migration_v1.json")
    write(mdir, mig(1, table_op("b")), "migration_v1_dup.json")
    res = err(run(tmp_path, "migrate-all", "--migrations-dir", "migrations/", "app.db"))
    assert not [e for e in parse_jsonl(res.stdout) if e["event"] == "migration_complete"]


def test_migrate_all_then_rollback_reverse_dependency_order(tmp_path):
    mdir = tmp_path / "migrations"
    deps = {1: [], 2: [1], 3: [2], 4: [2], 5: [3, 4]}
    for v, ds in deps.items():
        write(mdir, mig(v, table_op(f"t{v}"), depends_on=ds), f"migration_v{v}.json")
    ok(run(tmp_path, "migrate-all", "--migrations-dir", "migrations/", "app.db"))
    events = ok(run(tmp_path, "rollback", "app.db", "--to-version", "2"))
    rolled = [e["version"] for e in events if e["event"] == "rollback_complete"]
    assert sorted(rolled) == [3, 4, 5]
    assert rolled[0] == 5
    finished = [e for e in events if e["event"] == "rollback_finished"]
    assert len(finished) == 1 and finished[0]["final_version"] == 2
    db = tmp_path / "app.db"
    assert applied_versions(db) == [1, 2]
    t = tables(db)
    assert {"t1", "t2"} <= t
    assert not ({"t3", "t4", "t5"} & t)


# ------------------------------------------------------------------ single migrate


def test_single_migrate_with_unsatisfied_dependency_fails(tmp_path):
    p = write(tmp_path, POSTS_V2, "migration_v2.json")
    res = err(run(tmp_path, "migrate", p, "app.db"))
    assert not [e for e in parse_jsonl(res.stdout) if e["event"] == "migration_complete"]
    db = tmp_path / "app.db"
    if db.exists():
        assert "posts" not in tables(db)


def test_single_migrate_with_satisfied_dependency_succeeds(tmp_path):
    p1 = write(tmp_path, USERS_V1, "migration_v1.json")
    p2 = write(tmp_path, POSTS_V2, "migration_v2.json")
    ok(run(tmp_path, "migrate", p1, "app.db"))
    events = ok(run(tmp_path, "migrate", p2, "app.db"))
    assert {"event": "migration_complete", "version": 2, "operations_count": 1} in events
    assert "posts" in tables(tmp_path / "app.db")


# ------------------------------------------------------------------ validate


def test_validate_success_with_dependencies(tmp_path):
    mdir = tmp_path / "migrations"
    for v in (1, 2, 3, 4):
        write(mdir, mig(v, table_op(f"t{v}")), f"migration_v{v}.json")
    write(mdir, mig(5, table_op("t5"), depends_on=[3, 4]), "migration_v5.json")
    events = ok(run(mdir, "validate", "migration_v5.json", "--migrations-dir", "."))
    assert events == [
        {"event": "validation_started", "migration_file": "migration_v5.json"},
        {"event": "dependency_check", "version": 5, "depends_on": [3, 4], "status": "ok"},
        {"event": "validation_complete", "version": 5, "status": "valid"},
    ]
    assert not list(tmp_path.rglob("*.db"))


def test_validate_circular_dependency_example(tmp_path):
    mdir = tmp_path / "migrations"
    cycle_example(mdir)
    res = err(run(mdir, "validate", "migration_v1.json", "--migrations-dir", "."))
    assert parse_jsonl(res.stdout) == [
        {"event": "validation_started", "migration_file": "migration_v1.json"},
        {"event": "dependency_check", "version": 1, "depends_on": [3], "status": "ok"},
        {"event": "circular_dependency_detected", "cycle": [1, 3, 2, 1], "status": "error"},
        {"event": "validation_complete", "version": 1, "status": "invalid"},
    ]
    assert "Error: circular dependency detected: cycle [1, 3, 2, 1]" in res.stderr


def test_validate_self_dependency_is_circular(tmp_path):
    mdir = tmp_path / "migrations"
    write(mdir, mig(1, table_op("a"), depends_on=[1]), "migration_v1.json")
    res = err(run(mdir, "validate", "migration_v1.json", "--migrations-dir", "."),
              "circular dependency detected")
    events = parse_jsonl(res.stdout)
    assert events[-1] == {"event": "validation_complete", "version": 1, "status": "invalid"}


def test_validate_no_dependencies_no_dir(tmp_path):
    write(tmp_path, mig(5, table_op("t5")), "migration_v5.json")
    events = ok(run(tmp_path, "validate", "migration_v5.json"))
    assert events == [
        {"event": "validation_started", "migration_file": "migration_v5.json"},
        {"event": "validation_complete", "version": 5, "status": "valid"},
    ]


def test_validate_dependencies_without_dir_warns(tmp_path):
    write(tmp_path, mig(5, table_op("t5"), depends_on=[3, 4]), "migration_v5.json")
    events = ok(run(tmp_path, "validate", "migration_v5.json"))
    assert events == [
        {"event": "validation_started", "migration_file": "migration_v5.json"},
        {"event": "dependency_check", "version": 5, "depends_on": [3, 4],
         "status": "warning", "message": "cannot verify dependencies without --migrations-dir"},
        {"event": "validation_complete", "version": 5, "status": "valid"},
    ]


def test_validate_missing_dependency(tmp_path):
    mdir = tmp_path / "migrations"
    write(mdir, mig(1, table_op("a")), "migration_v1.json")
    write(mdir, mig(5, table_op("b"), depends_on=[1, 10]), "migration_v5.json")
    res = err(run(mdir, "validate", "migration_v5.json", "--migrations-dir", "."),
              "Error: dependency version 10 not found")
    events = parse_jsonl(res.stdout)
    assert events[0] == {"event": "validation_started", "migration_file": "migration_v5.json"}
    assert events[-1] == {"event": "validation_complete", "version": 5, "status": "invalid"}


def test_validate_future_dependency(tmp_path):
    mdir = tmp_path / "migrations"
    write(mdir, mig(5, table_op("a"), depends_on=[6]), "migration_v5.json")
    write(mdir, mig(6, table_op("b")), "migration_v6.json")
    res = err(run(mdir, "validate", "migration_v5.json", "--migrations-dir", "."),
              "Error: migration version 5 cannot depend on future version 6")
    events = parse_jsonl(res.stdout)
    assert events[-1] == {"event": "validation_complete", "version": 5, "status": "invalid"}


def test_validate_invalid_json_file(tmp_path):
    write(tmp_path, "{not valid json", "migration_v5.json")
    res = err(run(tmp_path, "validate", "migration_v5.json"),
              "invalid migration file: migration_v5.json")
    assert not [e for e in parse_jsonl(res.stdout)
                if e.get("event") == "validation_complete" and e.get("status") == "valid"]


def test_validate_invalid_migration_structure(tmp_path):
    write(tmp_path, {"description": "no version", "operations": []}, "migration_v5.json")
    res = err(run(tmp_path, "validate", "migration_v5.json"))
    assert not [e for e in parse_jsonl(res.stdout)
                if e.get("event") == "validation_complete" and e.get("status") == "valid"]


def test_validate_does_not_touch_database(tmp_path):
    mdir = tmp_path / "migrations"
    example1(mdir)
    ok(run(mdir, "validate", "migration_v3.json", "--migrations-dir", "."))
    assert not list(tmp_path.rglob("*.db"))
