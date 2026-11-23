"""Checkpoint 6: runtime catalog, warnings, migration strategies, `mesh migrate`."""
import pytest

from conftest import error_set

_counter = {"n": 0}

SKIPPED_MSG = "runtime version '3.1.0' is skipped and cannot be targeted"
DEPRECATED_WARNING = {"field": "spec.runtime", "message": "runtime version '3.0.0' is deprecated"}
RUNTIME_LOCK_MSG = "cannot change runtime version while a migration is in progress"
STRATEGY_LOCK_MSG = "cannot change migration strategy while a migration is in progress"
MULTI_REGION_MSG = "LiveMigration strategy is not supported with multi-region topology"


def doc(name, body):
    return f"metadata:\n  name: {name}\nspec:\n{body}\n"


def spec_body(runtime=None, strategy=None, instances=None, extra=""):
    lines = []
    if instances is not None:
        lines.append(f"  instances: {instances}")
    if runtime is not None:
        lines.append(f'  runtime: "{runtime}"')
    if strategy is not None:
        lines.append(f"  migration:\n    strategy: {strategy}")
    if extra:
        lines.append(extra)
    return "\n".join(lines) or "  {}"


def create(mesh, name, **kw):
    _counter["n"] += 1
    return mesh.create(doc(name, spec_body(**kw)), filename=f"c{_counter['n']}.yaml")


def update(mesh, name, **kw):
    _counter["n"] += 1
    path = mesh.write(f"u{_counter['n']}.yaml", doc(name, spec_body(**kw)))
    return mesh.run("update", "-f", str(path))


def ok(rc_data):
    rc, data = rc_data
    assert rc == 0, data
    assert "errors" not in data, data
    return data


def fail(rc_data):
    rc, data = rc_data
    assert rc != 0, data
    assert "warnings" not in data, data
    return data


def conds(data):
    return {c["type"]: c for c in data["status"]["conditions"]}


def messages(data, field, type_):
    return [e["message"] for e in data["errors"] if e["field"] == field and e["type"] == type_]


def no_warnings(data):
    assert data.get("warnings", []) == [], data


def assert_no_migration(data):
    assert "Migration" not in conds(data), data
    assert "migration" not in data["status"], data


def start_migration(mesh, name, strategy="FullStop", src="3.1.1", dst="4.0.0"):
    ok(create(mesh, name, runtime=src, strategy=strategy))
    return ok(update(mesh, name, runtime=dst))


def migrate(mesh, name):
    return mesh.run("migrate", name)


# ------------------------------------------------------------------ catalog


@pytest.mark.parametrize("version", ["3.1.1", "4.0.0"])
def test_create_supported_runtime_accepted_without_warning(mesh, version):
    data = ok(create(mesh, "sup", runtime=version))
    assert data["spec"]["runtime"] == version
    no_warnings(data)
    assert_no_migration(data)
    assert data["status"]["stable"] is True


def test_create_deprecated_runtime_accepted_with_warning(mesh):
    data = ok(create(mesh, "dep", runtime="3.0.0"))
    assert data["spec"]["runtime"] == "3.0.0"
    assert data["warnings"] == [DEPRECATED_WARNING]
    _, desc = mesh.run("describe", "dep")
    assert desc["spec"]["runtime"] == "3.0.0"


def test_create_skipped_runtime_rejected(mesh):
    data = fail(create(mesh, "skp", runtime="3.1.0"))
    assert error_set(data) == {("spec.runtime", "invalid")}
    assert messages(data, "spec.runtime", "invalid") == [SKIPPED_MSG]
    _, lst = mesh.run("list")
    assert lst == []


@pytest.mark.parametrize("version", ["3.0.5", "3.2.0", "0.0.1"])
def test_create_unlisted_runtime_rejected(mesh, version):
    data = fail(create(mesh, "unl", runtime=version))
    assert error_set(data) == {("spec.runtime", "invalid")}
    _, lst = mesh.run("list")
    assert lst == []


def test_create_without_runtime_skips_catalog(mesh):
    data = ok(create(mesh, "nort"))
    assert "runtime" not in data["spec"]
    no_warnings(data)


def test_update_skipped_runtime_rejected_and_not_persisted(mesh):
    ok(create(mesh, "us"))
    data = fail(update(mesh, "us", runtime="3.1.0"))
    assert error_set(data) == {("spec.runtime", "invalid")}
    assert SKIPPED_MSG in messages(data, "spec.runtime", "invalid")
    _, desc = mesh.run("describe", "us")
    assert "runtime" not in desc["spec"]


def test_update_unlisted_runtime_rejected(mesh):
    ok(create(mesh, "uu", runtime="3.1.1"))
    data = fail(update(mesh, "uu", runtime="9.9.9"))
    assert ("spec.runtime", "invalid") in error_set(data)
    _, desc = mesh.run("describe", "uu")
    assert desc["spec"]["runtime"] == "3.1.1"
    assert_no_migration(desc)


def test_first_assignment_on_update_does_not_start_migration(mesh):
    ok(create(mesh, "first", instances=2))
    data = ok(update(mesh, "first", runtime="3.1.1"))
    assert data["spec"]["runtime"] == "3.1.1"
    assert_no_migration(data)
    assert data["status"]["stable"] is True
    no_warnings(data)


def test_first_assignment_deprecated_on_update_warns(mesh):
    ok(create(mesh, "fdep"))
    data = ok(update(mesh, "fdep", runtime="3.0.0"))
    assert data["spec"]["runtime"] == "3.0.0"
    assert data["warnings"] == [DEPRECATED_WARNING]
    assert_no_migration(data)


def test_no_warnings_when_errors_exist(mesh):
    _counter["n"] += 1
    rc, data = mesh.create(
        doc("Bad_Name", '  runtime: "3.0.0"\n  instances: -1'), filename="werr.yaml"
    )
    assert rc != 0
    assert "warnings" not in data
    assert {("metadata.name", "invalid"), ("spec.instances", "invalid")} <= error_set(data)


# ------------------------------------------------------------------ strategies


@pytest.mark.parametrize("strategy", ["FullStop", "LiveMigration", "RollingPatch"])
def test_strategy_values_accepted(mesh, strategy):
    data = ok(create(mesh, "strat", strategy=strategy))
    assert data["spec"]["migration"] == {"strategy": strategy}


@pytest.mark.parametrize("strategy", ["Live", "rollingpatch", "Rolling"])
def test_strategy_invalid(mesh, strategy):
    data = fail(create(mesh, "strat", strategy=strategy))
    assert error_set(data) == {("spec.migration.strategy", "invalid")}


def test_strategy_default_fullstop(mesh):
    data = ok(create(mesh, "dflt"))
    assert data["spec"]["migration"] == {"strategy": "FullStop"}


def test_live_migration_rejected_with_regions(mesh):
    _counter["n"] += 1
    rc, data = mesh.create(
        doc("lmr", "  migration:\n    strategy: LiveMigration\n  regions:\n    local:\n      name: us-east-1\n      expose:\n        type: Internal"),
        filename="lmr.yaml",
    )
    assert rc != 0, data
    assert ("spec.migration.strategy", "invalid") in error_set(data)
    assert MULTI_REGION_MSG in messages(data, "spec.migration.strategy", "invalid")


# ------------------------------------------------------------------ version change rules


@pytest.mark.parametrize("strategy", ["FullStop", "LiveMigration", "RollingPatch"])
def test_downgrade_rejected(mesh, strategy):
    ok(create(mesh, "down", runtime="4.0.0", strategy=strategy))
    data = fail(update(mesh, "down", runtime="3.1.1"))
    assert error_set(data) == {("spec.runtime", "invalid")}
    assert "version downgrade from '4.0.0' to '3.1.1' is not allowed" in messages(
        data, "spec.runtime", "invalid"
    )
    _, desc = mesh.run("describe", "down")
    assert desc["spec"]["runtime"] == "4.0.0"
    assert_no_migration(desc)


def test_fullstop_downgrade_single_error(mesh):
    ok(create(mesh, "down1", runtime="4.0.0"))
    data = fail(update(mesh, "down1", runtime="3.1.1"))
    assert messages(data, "spec.runtime", "invalid") == [
        "version downgrade from '4.0.0' to '3.1.1' is not allowed"
    ]


def test_rolling_patch_cross_minor_rejected(mesh):
    # 3.1.1 -> 4.0.0: major/minor differ (target major is >= 4).
    ok(create(mesh, "rp1", runtime="3.1.1", strategy="RollingPatch"))
    data = fail(update(mesh, "rp1", runtime="4.0.0"))
    assert error_set(data) == {("spec.runtime", "invalid")}
    assert len(messages(data, "spec.runtime", "invalid")) == 1
    _, desc = mesh.run("describe", "rp1")
    assert desc["spec"]["runtime"] == "3.1.1"
    assert_no_migration(desc)


def test_rolling_patch_both_rules_reported(mesh):
    # 3.0.0 -> 3.1.1: minor differs AND target major < 4.
    ok(create(mesh, "rp2", runtime="3.0.0", strategy="RollingPatch"))
    data = fail(update(mesh, "rp2", runtime="3.1.1"))
    assert error_set(data) == {("spec.runtime", "invalid")}
    msgs = messages(data, "spec.runtime", "invalid")
    assert len(msgs) == 2
    assert len(set(msgs)) == 2


def test_fullstop_upgrade_from_deprecated(mesh):
    ok(create(mesh, "fs", runtime="3.0.0"))
    data = ok(update(mesh, "fs", runtime="4.0.0"))
    assert data["spec"]["runtime"] == "4.0.0"
    assert data["status"]["migration"] == {
        "sourceRuntime": "3.0.0",
        "stage": "Migrate",
        "targetRuntime": "4.0.0",
    }
    no_warnings(data)


# ------------------------------------------------------------------ lifecycle


def test_fullstop_migration_start(mesh):
    data = start_migration(mesh, "mig")
    assert data["spec"]["runtime"] == "4.0.0"
    c = conds(data)
    assert c["Migration"] == {"type": "Migration", "status": "True", "message": ""}
    assert data["status"]["migration"] == {
        "sourceRuntime": "3.1.1",
        "stage": "Migrate",
        "targetRuntime": "4.0.0",
    }
    assert data["status"]["stable"] is False
    _, desc = mesh.run("describe", "mig")
    assert desc["status"]["migration"] == data["status"]["migration"]
    assert "Migration" in conds(desc)
    assert desc["status"]["stable"] is False
    assert desc["spec"]["runtime"] == "4.0.0"


def test_fullstop_migrate_completes(mesh):
    start_migration(mesh, "mig")
    rc, data = migrate(mesh, "mig")
    assert rc == 0, data
    assert data["metadata"]["name"] == "mig"
    assert data["spec"]["runtime"] == "4.0.0"
    assert_no_migration(data)
    assert data["status"]["stable"] is True
    assert {"Healthy", "PrechecksPassed"} <= set(conds(data))
    _, desc = mesh.run("describe", "mig")
    assert desc == data


def test_migrate_twice_errors(mesh):
    start_migration(mesh, "mig")
    rc, _ = migrate(mesh, "mig")
    assert rc == 0
    rc, data = migrate(mesh, "mig")
    assert rc != 0
    assert error_set(data) == {("status.migration", "invalid")}
    assert messages(data, "status.migration", "invalid") == ["no active migration for mesh 'mig'"]


def test_migrate_no_active_migration(mesh):
    ok(create(mesh, "idle", runtime="3.1.1"))
    rc, data = migrate(mesh, "idle")
    assert rc != 0
    assert error_set(data) == {("status.migration", "invalid")}
    assert messages(data, "status.migration", "invalid") == ["no active migration for mesh 'idle'"]


def test_migrate_missing_mesh(mesh):
    rc, data = migrate(mesh, "ghost")
    assert rc != 0
    assert error_set(data) == {("metadata.name", "not_found")}


def test_live_migration_multi_stage(mesh):
    data = start_migration(mesh, "live", strategy="LiveMigration")
    assert data["status"]["migration"]["sourceRuntime"] == "3.1.1"
    assert data["status"]["migration"]["targetRuntime"] == "4.0.0"
    stages = [data["status"]["migration"]["stage"]]
    assert isinstance(stages[0], str) and stages[0]
    assert conds(data)["Migration"]["status"] == "True"
    for _ in range(20):
        rc, data = migrate(mesh, "live")
        assert rc == 0, data
        if "migration" not in data["status"]:
            break
        assert conds(data)["Migration"]["status"] == "True"
        assert data["status"]["stable"] is False
        stages.append(data["status"]["migration"]["stage"])
    else:
        pytest.fail("LiveMigration never completed")
    assert len(stages) >= 2
    assert len(set(stages)) == len(stages)
    assert_no_migration(data)
    assert data["status"]["stable"] is True
    assert data["spec"]["runtime"] == "4.0.0"


def test_live_migration_advances_one_stage(mesh):
    data = start_migration(mesh, "live1", strategy="LiveMigration")
    first = data["status"]["migration"]["stage"]
    rc, data = migrate(mesh, "live1")
    assert rc == 0, data
    assert data["status"]["migration"]["stage"] != first
    _, desc = mesh.run("describe", "live1")
    assert desc["status"]["migration"] == data["status"]["migration"]


# ------------------------------------------------------------------ updates during migration


def test_runtime_change_rejected_during_migration(mesh):
    ok(create(mesh, "lock", runtime="3.0.0"))
    ok(update(mesh, "lock", runtime="3.1.1"))
    data = fail(update(mesh, "lock", runtime="4.0.0"))
    assert error_set(data) == {("spec.runtime", "invalid")}
    assert RUNTIME_LOCK_MSG in messages(data, "spec.runtime", "invalid")
    _, desc = mesh.run("describe", "lock")
    assert desc["spec"]["runtime"] == "3.1.1"
    assert desc["status"]["migration"]["targetRuntime"] == "3.1.1"


def test_fullstop_revert_to_source_rejected(mesh):
    start_migration(mesh, "rev")
    data = fail(update(mesh, "rev", runtime="3.1.1"))
    assert error_set(data) == {("spec.runtime", "invalid")}
    assert RUNTIME_LOCK_MSG in messages(data, "spec.runtime", "invalid")
    _, desc = mesh.run("describe", "rev")
    assert desc["spec"]["runtime"] == "4.0.0"
    assert "Migration" in conds(desc)


def test_strategy_change_rejected_during_migration(mesh):
    start_migration(mesh, "sl")
    data = fail(update(mesh, "sl", strategy="LiveMigration"))
    assert error_set(data) == {("spec.migration.strategy", "invalid")}
    assert messages(data, "spec.migration.strategy", "invalid") == [STRATEGY_LOCK_MSG]
    _, desc = mesh.run("describe", "sl")
    assert desc["spec"]["migration"] == {"strategy": "FullStop"}


def test_other_updates_allowed_during_migration(mesh):
    start_migration(mesh, "oth")
    data = ok(update(mesh, "oth", runtime="4.0.0", instances=2))
    assert data["spec"]["instances"] == 2
    assert data["spec"]["runtime"] == "4.0.0"
    assert data["status"]["migration"] == {
        "sourceRuntime": "3.1.1",
        "stage": "Migrate",
        "targetRuntime": "4.0.0",
    }
    assert "Migration" in conds(data)
    _, desc = mesh.run("describe", "oth")
    assert "Migration" in conds(desc)
    assert desc["status"]["stable"] is False
    rc, done = migrate(mesh, "oth")
    assert rc == 0, done
    assert_no_migration(done)
    assert done["spec"]["instances"] == 2


def test_live_migration_rollback(mesh):
    start_migration(mesh, "rb", strategy="LiveMigration")
    data = ok(update(mesh, "rb", runtime="3.1.1"))
    assert data["spec"]["runtime"] == "3.1.1"
    assert_no_migration(data)
    _, desc = mesh.run("describe", "rb")
    assert_no_migration(desc)
    assert desc["spec"]["runtime"] == "3.1.1"
    assert desc["status"]["stable"] is True
    rc, err = migrate(mesh, "rb")
    assert rc != 0
    assert error_set(err) == {("status.migration", "invalid")}


def test_live_migration_strategy_change_rejected(mesh):
    start_migration(mesh, "lsc", strategy="LiveMigration")
    data = fail(update(mesh, "lsc", strategy="FullStop"))
    assert error_set(data) == {("spec.migration.strategy", "invalid")}
    assert messages(data, "spec.migration.strategy", "invalid") == [STRATEGY_LOCK_MSG]


def test_strategy_change_allowed_when_no_migration(mesh):
    ok(create(mesh, "sc", runtime="3.1.1"))
    data = ok(update(mesh, "sc", strategy="LiveMigration"))
    assert data["spec"]["migration"] == {"strategy": "LiveMigration"}


def test_list_reports_migration_status(mesh):
    start_migration(mesh, "lm")
    _, lst = mesh.run("list")
    assert [i["name"] for i in lst] == ["lm"]
    assert lst[0]["status"]["stable"] is False
    assert lst[0]["status"]["migration"]["stage"] == "Migrate"
