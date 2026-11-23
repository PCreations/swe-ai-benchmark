"""QA round 2 of checkpoint 5: "simple dependency" scenario.

QA observed that no ``dependency_check`` event is reported for version 3 of
the spec's simple dependency chain (v3 depends_on [1, 2]):
    assert None == {'event': 'dependency_check', 'version': 3,
                    'depends_on': [1, 2], 'status': 'ok'}

`validate` already emits it, so the missing event is on the apply path: the
spec requires dependencies to be validated before a migration is applied, and
the dependency check is reported with the same event as in `validate`.
"""

import json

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


def dep_check(events, version):
    return next((e for e in events
                 if e.get("event") == "dependency_check" and e.get("version") == version), None)


def index_of(events, pred):
    return next(i for i, e in enumerate(events) if pred(e))


def assert_checked_before_applied(events, version):
    i_check = index_of(events, lambda e: e.get("event") == "dependency_check"
                       and e.get("version") == version)
    i_applied = index_of(events, lambda e: e.get("event") == "operation_applied"
                         and e.get("version") == version)
    assert i_check < i_applied


def test_migrate_with_dir_reports_dependency_check(workdir):
    d = spec_dir(workdir)
    db = workdir / "app.db"
    r = run_tool(["migrate", d / "migration_v3.json", db, "--migrations-dir", d], workdir)
    assert r.returncode == 0, r.stderr
    assert dep_check(r.events, 3) == EXPECTED
    assert_checked_before_applied(r.events, 3)
    assert [v for (v,) in query(db, "SELECT version FROM _migrations ORDER BY version")] == \
        [1, 2, 3]


def test_migrate_with_satisfied_dependencies_reports_dependency_check(workdir):
    d = spec_dir(workdir)
    db = workdir / "app.db"
    for n in (1, 2):
        r = run_tool(["migrate", d / f"migration_v{n}.json", db], workdir)
        assert r.returncode == 0, r.stderr
    r = run_tool(["migrate", d / "migration_v3.json", db], workdir)
    assert r.returncode == 0, r.stderr
    assert dep_check(r.events, 3) == EXPECTED
    assert_checked_before_applied(r.events, 3)


def test_validate_spec_v3_reports_dependency_check(workdir):
    # Control: validate already behaves as specified for the same files.
    d = spec_dir(workdir)
    r = run_tool(["validate", d / "migration_v3.json", "--migrations-dir", d], workdir)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "validation_started", "migration_file": "migration_v3.json"},
        EXPECTED,
        {"event": "validation_complete", "version": 3, "status": "valid"},
    ]
