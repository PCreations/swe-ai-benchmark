"""Acceptance tests for runtime catalog, warnings, migration strategies and `mesh migrate`."""

import pytest

from conftest import error_pairs


# --- helpers -------------------------------------------------------------------


def doc(name="mg", runtime=None, strategy=None, extra=""):
    lines = [f"metadata:\n  name: {name}\nspec:\n  instances: 2"]
    if runtime is not None:
        lines.append(f'  runtime: "{runtime}"')
    if strategy is not None:
        lines.append(f"  migration:\n    strategy: {strategy}")
    if extra:
        lines.append(extra.rstrip("\n"))
    return "\n".join(lines) + "\n"


def update(mesh, content):
    path = mesh.write(content)
    return mesh.run("update", "-f", str(path))


def ok(code, data):
    assert code == 0, data
    assert isinstance(data, dict) and "errors" not in data, data
    return data


def create_ok(mesh, content):
    return ok(*mesh.create(content))


def update_ok(mesh, content):
    return ok(*update(mesh, content))


def describe(mesh, name="mg"):
    return ok(*mesh.run("describe", name))


def migrate(mesh, name="mg"):
    return mesh.run("migrate", name)


def conds(data):
    cs = data["status"]["conditions"]
    types = [c["type"] for c in cs]
    assert types == sorted(types), types
    return {c["type"]: c for c in cs}


def errors_for(data, field, type_):
    return [e for e in data["errors"] if e["field"] == field and e["type"] == type_]


def assert_no_warnings(data):
    assert data.get("warnings", []) == [], data


def assert_migrating(data, source, target, strategy=None):
    assert data["spec"]["runtime"] == target
    mig = data["status"]["migration"]
    assert mig["sourceRuntime"] == source
    assert mig["targetRuntime"] == target
    assert isinstance(mig["stage"], str) and mig["stage"]
    c = conds(data)["Migration"]
    assert c == {"type": "Migration", "status": "True", "message": ""}
    assert data["status"]["stable"] is False
    return mig


def assert_not_migrating(data):
    assert "migration" not in data["status"], data
    assert "Migration" not in conds(data)


# --- runtime catalog -------------------------------------------------------


@pytest.mark.parametrize("value", ["3.1.1", "4.0.0"])
def test_supported_runtime_accepted_without_warnings(mesh, value):
    data = create_ok(mesh, doc(runtime=value))
    assert data["spec"]["runtime"] == value
    assert_no_warnings(data)


@pytest.mark.parametrize("value", ["1.2.3", "0.0.0", "3.0.1", "9.9.9", "10.20.30"])
def test_non_catalog_runtime_rejected_on_create(mesh, value):
    code, data = mesh.create(doc(runtime=value))
    assert code != 0
    assert ("spec.runtime", "invalid") in error_pairs(data)
    assert "warnings" not in data
    _, listed = mesh.run("list")
    assert listed == []


def test_skipped_runtime_rejected_on_create(mesh):
    code, data = mesh.create(doc(runtime="3.1.0"))
    assert code != 0
    errs = errors_for(data, "spec.runtime", "invalid")
    msgs = [e["message"] for e in errs]
    assert "runtime version '3.1.0' is skipped and cannot be targeted" in msgs, data
    _, listed = mesh.run("list")
    assert listed == []


def test_deprecated_runtime_accepted_with_warning(mesh):
    code, data = mesh.create(doc(runtime="3.0.0"))
    data = ok(code, data)
    assert data["spec"]["runtime"] == "3.0.0"
    assert data["warnings"] == [
        {"field": "spec.runtime", "message": "runtime version '3.0.0' is deprecated"}
    ]
    assert describe(mesh)["spec"]["runtime"] == "3.0.0"


def test_no_runtime_skips_catalog_validation(mesh):
    data = create_ok(mesh, doc())
    assert "runtime" not in data["spec"]
    assert_no_warnings(data)


def test_deprecated_warning_suppressed_when_errors(mesh):
    code, data = mesh.create(
        'metadata:\n  name: mg\nspec:\n  instances: 0\n  runtime: "3.0.0"\n'
    )
    assert code != 0
    assert ("spec.instances", "invalid") in error_pairs(data)
    assert "warnings" not in data
    _, listed = mesh.run("list")
    assert listed == []


def test_non_catalog_runtime_rejected_on_update(mesh):
    create_ok(mesh, doc(runtime="3.1.1"))
    code, data = update(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "5.5.5"\n')
    assert code != 0
    assert ("spec.runtime", "invalid") in error_pairs(data)
    d = describe(mesh)
    assert d["spec"]["runtime"] == "3.1.1"
    assert_not_migrating(d)


def test_skipped_runtime_rejected_on_update(mesh):
    create_ok(mesh, doc())
    code, data = update(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "3.1.0"\n')
    assert code != 0
    msgs = [e["message"] for e in errors_for(data, "spec.runtime", "invalid")]
    assert "runtime version '3.1.0' is skipped and cannot be targeted" in msgs, data
    assert "runtime" not in describe(mesh)["spec"]


def test_first_assignment_deprecated_warns_on_update(mesh):
    create_ok(mesh, doc())
    data = update_ok(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "3.0.0"\n')
    assert data["spec"]["runtime"] == "3.0.0"
    assert data["warnings"] == [
        {"field": "spec.runtime", "message": "runtime version '3.0.0' is deprecated"}
    ]
    assert_not_migrating(data)


# --- strategy values -----------------------------------------------------------


@pytest.mark.parametrize("value", ["FullStop", "LiveMigration", "RollingPatch"])
def test_strategy_values_accepted(mesh, value):
    data = create_ok(mesh, doc(strategy=value))
    assert data["spec"]["migration"]["strategy"] == value
    assert describe(mesh)["spec"]["migration"]["strategy"] == value


def test_strategy_defaults_to_fullstop(mesh):
    assert create_ok(mesh, doc())["spec"]["migration"]["strategy"] == "FullStop"


# --- first assignment ----------------------------------------------------------


def test_create_with_runtime_does_not_start_migration(mesh):
    data = create_ok(mesh, doc(runtime="3.1.1"))
    assert_not_migrating(data)
    assert data["status"]["stable"] is True


def test_first_assignment_on_update_does_not_start_migration(mesh):
    create_ok(mesh, doc())
    data = update_ok(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "4.0.0"\n')
    assert data["spec"]["runtime"] == "4.0.0"
    assert_not_migrating(data)
    d = describe(mesh)
    assert_not_migrating(d)
    assert d["status"]["stable"] is True


def test_same_runtime_update_does_not_start_migration(mesh):
    create_ok(mesh, doc(runtime="4.0.0"))
    data = update_ok(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "4.0.0"\n')
    assert_not_migrating(data)
    assert_not_migrating(describe(mesh))


# --- downgrades ------------------------------------------------------------------


@pytest.mark.parametrize("strategy", ["FullStop", "LiveMigration", "RollingPatch"])
def test_downgrade_forbidden(mesh, strategy):
    create_ok(mesh, doc(runtime="4.0.0", strategy=strategy))
    code, data = update(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "3.1.1"\n')
    assert code != 0
    msgs = [e["message"] for e in errors_for(data, "spec.runtime", "invalid")]
    assert "version downgrade from '4.0.0' to '3.1.1' is not allowed" in msgs, data
    assert "warnings" not in data
    d = describe(mesh)
    assert d["spec"]["runtime"] == "4.0.0"
    assert_not_migrating(d)


def test_downgrade_to_deprecated_has_no_warning(mesh):
    create_ok(mesh, doc(runtime="3.1.1"))
    code, data = update(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "3.0.0"\n')
    assert code != 0
    msgs = [e["message"] for e in errors_for(data, "spec.runtime", "invalid")]
    assert "version downgrade from '3.1.1' to '3.0.0' is not allowed" in msgs, data
    assert "warnings" not in data


# --- FullStop --------------------------------------------------------------------


def test_fullstop_migration_lifecycle(mesh):
    create_ok(mesh, doc(runtime="3.1.1"))
    data = update_ok(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "4.0.0"\n')
    mig = assert_migrating(data, "3.1.1", "4.0.0")
    assert mig["stage"] == "Migrate"
    assert set(mig) == {"sourceRuntime", "stage", "targetRuntime"}
    assert conds(data)["Healthy"]["status"] == "True"

    # persisted and not auto-completed by describe
    d = describe(mesh)
    assert_migrating(d, "3.1.1", "4.0.0")
    assert d["status"]["migration"]["stage"] == "Migrate"
    assert describe(mesh) == d

    code, done = migrate(mesh)
    done = ok(code, done)
    assert done["metadata"]["name"] == "mg"
    assert done["spec"]["runtime"] == "4.0.0"
    assert_not_migrating(done)
    assert done["status"]["stable"] is True
    assert describe(mesh) == done


def test_fullstop_from_deprecated_source(mesh):
    create_ok(mesh, doc(runtime="3.0.0"))
    data = update_ok(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "3.1.1"\n')
    assert_migrating(data, "3.0.0", "3.1.1")
    assert_no_warnings(data)


def test_migration_start_can_set_strategy_in_same_update(mesh):
    create_ok(mesh, doc(runtime="3.1.1"))
    data = update_ok(
        mesh,
        'metadata:\n  name: mg\nspec:\n  runtime: "4.0.0"\n'
        "  migration:\n    strategy: LiveMigration\n",
    )
    assert data["spec"]["migration"]["strategy"] == "LiveMigration"
    assert_migrating(data, "3.1.1", "4.0.0")


# --- RollingPatch ----------------------------------------------------------------


def test_rolling_patch_minor_change_rejected(mesh):
    create_ok(mesh, doc(runtime="3.1.1", strategy="RollingPatch"))
    code, data = update(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "4.0.0"\n')
    assert code != 0
    assert len(errors_for(data, "spec.runtime", "invalid")) == 1, data
    d = describe(mesh)
    assert d["spec"]["runtime"] == "3.1.1"
    assert_not_migrating(d)


def test_rolling_patch_both_rules_fail_reports_two_errors(mesh):
    create_ok(mesh, doc(runtime="3.0.0", strategy="RollingPatch"))
    code, data = update(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "3.1.1"\n')
    assert code != 0
    errs = errors_for(data, "spec.runtime", "invalid")
    assert len(errs) == 2, data
    assert errs[0]["message"] != errs[1]["message"]
    assert "warnings" not in data
    d = describe(mesh)
    assert d["spec"]["runtime"] == "3.0.0"
    assert_not_migrating(d)


# --- LiveMigration ---------------------------------------------------------------


def start_live(mesh):
    create_ok(mesh, doc(runtime="3.1.1", strategy="LiveMigration"))
    data = update_ok(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "4.0.0"\n')
    return assert_migrating(data, "3.1.1", "4.0.0")


def test_live_migration_multiple_stages(mesh):
    first = start_live(mesh)
    stages = [first["stage"]]
    for _ in range(20):
        code, data = migrate(mesh)
        data = ok(code, data)
        assert data["spec"]["runtime"] == "4.0.0"
        if "migration" not in data["status"]:
            assert_not_migrating(data)
            assert data["status"]["stable"] is True
            break
        mig = assert_migrating(data, "3.1.1", "4.0.0")
        assert mig["stage"] != stages[-1]
        stages.append(mig["stage"])
        assert describe(mesh) == data
    else:
        pytest.fail(f"migration never completed: {stages}")
    assert len(stages) >= 2, stages
    assert len(stages) == len(set(stages)), stages
    assert_not_migrating(describe(mesh))


def test_live_migration_stage_sequence_is_deterministic(mesh, tmp_path):
    def run_all():
        seq = [describe(mesh)["status"]["migration"]["stage"]]
        while True:
            _, data = migrate(mesh)
            if "migration" not in data["status"]:
                return seq
            seq.append(data["status"]["migration"]["stage"])
            assert len(seq) < 25

    start_live(mesh)
    seq1 = run_all()
    # second migration on a fresh mesh
    ok(*mesh.run("delete", "mg"))
    start_live(mesh)
    seq2 = run_all()
    assert seq1 == seq2


def test_live_migration_rollback(mesh):
    start_live(mesh)
    data = update_ok(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "3.1.1"\n')
    assert data["spec"]["runtime"] == "3.1.1"
    assert_not_migrating(data)
    d = describe(mesh)
    assert d["spec"]["runtime"] == "3.1.1"
    assert_not_migrating(d)
    assert d["status"]["stable"] is True


def test_live_migration_rollback_after_advancing(mesh):
    start_live(mesh)
    _, data = migrate(mesh)
    if "migration" not in data["status"]:
        pytest.fail("LiveMigration must have multiple stages")
    data = update_ok(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "3.1.1"\n')
    assert_not_migrating(data)
    assert describe(mesh)["spec"]["runtime"] == "3.1.1"


def test_live_migration_rejected_with_regions_on_create(mesh):
    code, data = mesh.create(
        doc(
            runtime="3.1.1",
            strategy="LiveMigration",
            extra=(
                "  regions:\n    local:\n      name: us-east\n"
                "      expose:\n        type: Internal\n"
                "    remotes:\n      - name: eu-west\n        url: https://eu-west.example\n"
            ),
        )
    )
    assert code != 0
    msgs = [e["message"] for e in errors_for(data, "spec.migration.strategy", "invalid")]
    assert "LiveMigration strategy is not supported with multi-region topology" in msgs, data
    _, listed = mesh.run("list")
    assert listed == []


# --- updates during active migration ---------------------------------------------


def start_fullstop(mesh):
    create_ok(mesh, doc(runtime="3.1.1"))
    data = update_ok(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "4.0.0"\n')
    assert_migrating(data, "3.1.1", "4.0.0")


def test_fullstop_runtime_change_during_migration_rejected(mesh):
    start_fullstop(mesh)
    before = describe(mesh)
    code, data = update(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "3.1.1"\n')
    assert code != 0
    msgs = [e["message"] for e in errors_for(data, "spec.runtime", "invalid")]
    assert "cannot change runtime version while a migration is in progress" in msgs, data
    assert describe(mesh) == before


def test_strategy_change_during_migration_rejected(mesh):
    start_fullstop(mesh)
    before = describe(mesh)
    code, data = update(
        mesh, "metadata:\n  name: mg\nspec:\n  migration:\n    strategy: LiveMigration\n"
    )
    assert code != 0
    msgs = [e["message"] for e in errors_for(data, "spec.migration.strategy", "invalid")]
    assert "cannot change migration strategy while a migration is in progress" in msgs, data
    assert describe(mesh) == before


def test_live_strategy_change_during_migration_rejected(mesh):
    start_live(mesh)
    code, data = update(
        mesh, "metadata:\n  name: mg\nspec:\n  migration:\n    strategy: FullStop\n"
    )
    assert code != 0
    msgs = [e["message"] for e in errors_for(data, "spec.migration.strategy", "invalid")]
    assert "cannot change migration strategy while a migration is in progress" in msgs, data
    assert describe(mesh)["spec"]["migration"]["strategy"] == "LiveMigration"


def test_runtime_and_strategy_change_during_migration_both_reported(mesh):
    start_fullstop(mesh)
    code, data = update(
        mesh,
        'metadata:\n  name: mg\nspec:\n  runtime: "3.1.1"\n'
        "  migration:\n    strategy: RollingPatch\n",
    )
    assert code != 0
    pairs = error_pairs(data)
    assert ("spec.runtime", "invalid") in pairs
    assert ("spec.migration.strategy", "invalid") in pairs


def test_other_fields_updatable_during_migration(mesh):
    start_fullstop(mesh)
    data = update_ok(
        mesh, "metadata:\n  name: mg\nspec:\n  resources:\n    memory:\n      limit: 2Gi\n"
    )
    assert data["spec"]["resources"]["memory"]["limit"] == "2Gi"
    assert_migrating(data, "3.1.1", "4.0.0")
    d = describe(mesh)
    assert d["spec"]["resources"]["memory"]["limit"] == "2Gi"
    assert_migrating(d, "3.1.1", "4.0.0")


def test_same_runtime_and_strategy_during_migration_allowed(mesh):
    start_fullstop(mesh)
    data = update_ok(
        mesh,
        'metadata:\n  name: mg\nspec:\n  runtime: "4.0.0"\n'
        "  migration:\n    strategy: FullStop\n",
    )
    assert_migrating(data, "3.1.1", "4.0.0")


def test_scaling_during_migration_keeps_migration(mesh):
    start_fullstop(mesh)
    data = update_ok(mesh, "metadata:\n  name: mg\nspec:\n  instances: 3\n")
    assert_migrating(data, "3.1.1", "4.0.0")
    d = describe(mesh)
    assert_migrating(d, "3.1.1", "4.0.0")
    assert "Scaling" not in conds(d)
    assert d["status"]["stable"] is False
    done = ok(*migrate(mesh))
    assert_not_migrating(done)
    assert done["status"]["stable"] is True
    assert done["spec"]["instances"] == 3


def test_new_migration_after_completion(mesh):
    create_ok(mesh, doc(runtime="3.0.0"))
    update_ok(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "3.1.1"\n')
    ok(*migrate(mesh))
    data = update_ok(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "4.0.0"\n')
    assert_migrating(data, "3.1.1", "4.0.0")


# --- mesh migrate errors ---------------------------------------------------------


def test_migrate_missing_mesh(mesh):
    code, data = migrate(mesh, "ghost")
    assert code != 0
    assert ("metadata.name", "not_found") in error_pairs(data)


def test_migrate_without_active_migration(mesh):
    create_ok(mesh, doc(runtime="3.1.1"))
    before = describe(mesh)
    code, data = migrate(mesh)
    assert code != 0
    errs = errors_for(data, "status.migration", "invalid")
    assert [e["message"] for e in errs] == ["no active migration for mesh 'mg'"], data
    assert describe(mesh) == before


def test_migrate_after_completion_errors(mesh):
    start_fullstop(mesh)
    ok(*migrate(mesh))
    code, data = migrate(mesh)
    assert code != 0
    assert ("status.migration", "invalid") in error_pairs(data)


# --- warnings ordering -----------------------------------------------------------


def test_warnings_do_not_change_exit_code_on_update(mesh):
    create_ok(mesh, doc())
    code, data = update(mesh, 'metadata:\n  name: mg\nspec:\n  runtime: "3.0.0"\n')
    assert code == 0
    ws = data["warnings"]
    assert ws == sorted(ws, key=lambda w: (w["field"], w["message"]))
