"""Acceptance tests for checkpoint 6: runtime catalog, warnings, migration
strategies, migration lifecycle and `mesh migrate`.

Known catalog entries used here:
  3.0.0 deprecated, 3.1.0 skipped, 3.1.1 supported, 4.0.0 supported.
"""
import json

import pytest

from conftest import assert_ok, get_errors, has_error

MIGRATION_COND = {"type": "Migration", "status": "True", "message": ""}
MAX_STAGES = 20


def doc(name, spec_yaml=None):
    text = f"metadata:\n  name: {name}\n"
    if spec_yaml is not None:
        body = "\n".join("  " + line for line in spec_yaml.strip("\n").splitlines())
        text += f"spec:\n{body}\n"
    return text


def spec_lines(runtime=None, strategy=None, extra=""):
    lines = []
    if runtime is not None:
        lines.append(f'runtime: "{runtime}"')
    if strategy is not None:
        lines.append(f"migration:\n  strategy: {strategy}")
    if extra:
        lines.append(extra.strip("\n"))
    return "\n".join(lines) if lines else None


def ok(res):
    assert res.returncode == 0, res
    return assert_ok(res)


def failed(res):
    assert res.returncode != 0, res
    errors = get_errors(res)
    assert "warnings" not in res.json, res
    return errors


def ok_any_stderr(res):
    """Successful result; warnings might be reported on stdout or stderr."""
    assert res.returncode == 0, res
    assert isinstance(res.json, dict), res
    assert "errors" not in res.json, res
    return res.json


def get_warnings(res):
    """Return the warnings list of a result (empty list when none reported)."""
    if isinstance(res.json, dict) and "warnings" in res.json:
        return res.json["warnings"]
    if res.stderr.strip():
        try:
            data = json.loads(res.stderr)
        except ValueError:
            return []
        if isinstance(data, dict) and "warnings" in data:
            return data["warnings"]
    return []


def resource(out):
    """Drop a possible top-level warnings key, leaving the mesh resource."""
    return {k: v for k, v in out.items() if k != "warnings"}


def conds(out):
    return {c["type"]: c for c in out["status"]["conditions"]}


def migrate(m, name):
    return m.run("mesh", "migrate", name)


def errors_with(errors, field, type_):
    return [e for e in errors if e["field"] == field and e["type"] == type_]


def has_message(errors, field, type_, message):
    return any(e["message"] == message for e in errors_with(errors, field, type_))


def assert_no_migration(out):
    assert "Migration" not in conds(out), out
    assert "migration" not in out["status"], out


def assert_migrating(out, source, target, stage=None):
    assert conds(out).get("Migration") == MIGRATION_COND, out
    mig = out["status"]["migration"]
    assert set(mig) == {"sourceRuntime", "stage", "targetRuntime"}, mig
    assert mig["sourceRuntime"] == source
    assert mig["targetRuntime"] == target
    assert isinstance(mig["stage"], str) and mig["stage"]
    if stage is not None:
        assert mig["stage"] == stage
    assert out["spec"]["runtime"] == target
    assert out["status"]["stable"] is False


def start(m, name, source, target, strategy=None, extra=""):
    ok_any_stderr(m.create(doc(name, spec_lines(source, strategy, extra))))
    out = resource(ok(m.update(doc(name, spec_lines(target)))))
    return out


# ------------------------------------------------------------------ catalog

@pytest.mark.parametrize("version", ["3.1.1", "4.0.0"])
def test_supported_version_accepted_on_create_without_warnings(mesh, version):
    res = mesh.create(doc("cat-mesh", spec_lines(version)))
    out = ok(res)
    assert out["spec"]["runtime"] == version
    assert get_warnings(res) == []
    assert_no_migration(out)
    assert out["status"]["stable"] is True


@pytest.mark.parametrize("version", ["1.2.3", "0.0.0", "3.0.1", "3.2.0", "10.20.30"])
def test_unlisted_version_rejected_on_create(mesh, version):
    errors = failed(mesh.create(doc("cat-mesh", spec_lines(version))))
    assert has_error(errors, "spec.runtime", "invalid"), errors
    assert has_error(get_errors(mesh.describe("cat-mesh")), "metadata.name", "not_found")


def test_unlisted_version_rejected_on_update(mesh):
    created = ok(mesh.create(doc("cat-mesh", spec_lines("3.1.1"))))
    errors = failed(mesh.update(doc("cat-mesh", spec_lines("9.9.9"))))
    assert has_error(errors, "spec.runtime", "invalid"), errors
    assert resource(ok(mesh.describe("cat-mesh"))) == created


def test_skipped_version_rejected_on_create(mesh):
    errors = failed(mesh.create(doc("cat-mesh", spec_lines("3.1.0"))))
    assert has_message(errors, "spec.runtime", "invalid",
                       "runtime version '3.1.0' is skipped and cannot be targeted"), errors


def test_skipped_version_rejected_on_update(mesh):
    created = ok(mesh.create(doc("cat-mesh")))
    errors = failed(mesh.update(doc("cat-mesh", spec_lines("3.1.0"))))
    assert has_message(errors, "spec.runtime", "invalid",
                       "runtime version '3.1.0' is skipped and cannot be targeted"), errors
    assert resource(ok(mesh.describe("cat-mesh"))) == created


def test_absent_runtime_skips_catalog(mesh):
    res = mesh.create(doc("cat-mesh", "instances: 2"))
    out = ok(res)
    assert "runtime" not in out["spec"]
    assert get_warnings(res) == []
    res = mesh.update(doc("cat-mesh", "instances: 3"))
    ok(res)
    assert get_warnings(res) == []


# ------------------------------------------------------------------ warnings

DEPRECATED_WARNING = {"field": "spec.runtime",
                      "message": "runtime version '3.0.0' is deprecated"}


def test_deprecated_version_create_succeeds_with_warning(mesh):
    res = mesh.create(doc("dep-mesh", spec_lines("3.0.0")))
    out = ok_any_stderr(res)
    assert res.returncode == 0
    assert get_warnings(res) == [DEPRECATED_WARNING]
    assert out["spec"]["runtime"] == "3.0.0"
    described = resource(ok_any_stderr(mesh.describe("dep-mesh")))
    assert described["spec"]["runtime"] == "3.0.0"


def test_deprecated_version_update_succeeds_with_warning(mesh):
    ok(mesh.create(doc("dep-mesh")))
    res = mesh.update(doc("dep-mesh", spec_lines("3.0.0")))
    out = ok_any_stderr(res)
    assert get_warnings(res) == [DEPRECATED_WARNING]
    assert out["spec"]["runtime"] == "3.0.0"
    # First assignment: no migration.
    assert_no_migration(out)


def test_deprecated_version_no_warning_when_errors(mesh):
    res = mesh.create(doc("dep-mesh", spec_lines("3.0.0", extra="instances: -1")))
    errors = failed(res)
    assert has_error(errors, "spec.instances", "invalid"), errors
    assert get_warnings(res) == []


def test_deprecated_version_no_warning_when_update_fails(mesh):
    ok(mesh.create(doc("dep-mesh")))
    res = mesh.update(doc("dep-mesh", spec_lines("3.0.0", extra="instances: -1")))
    errors = failed(res)
    assert has_error(errors, "spec.instances", "invalid"), errors
    assert get_warnings(res) == []


# ------------------------------------------------------------------ strategy values

@pytest.mark.parametrize("strategy", ["FullStop", "LiveMigration", "RollingPatch"])
def test_strategy_values_accepted(mesh, strategy):
    out = ok(mesh.create(doc("strat-mesh", spec_lines(strategy=strategy))))
    assert out["spec"]["migration"] == {"strategy": strategy}
    assert resource(ok(mesh.describe("strat-mesh")))["spec"]["migration"] == {
        "strategy": strategy}


def test_strategy_default_full_stop(mesh):
    out = ok(mesh.create(doc("strat-mesh")))
    assert out["spec"]["migration"] == {"strategy": "FullStop"}


@pytest.mark.parametrize("value", ["Rolling", "livemigration", "rollingPatch", "Live"])
def test_strategy_invalid_values(mesh, value):
    errors = failed(mesh.create(doc("strat-mesh", spec_lines(strategy=value))))
    assert has_error(errors, "spec.migration.strategy", "invalid"), errors


def test_strategy_update_without_migration(mesh):
    ok(mesh.create(doc("strat-mesh", spec_lines("3.1.1"))))
    out = ok(mesh.update(doc("strat-mesh", spec_lines(strategy="RollingPatch"))))
    assert out["spec"]["migration"] == {"strategy": "RollingPatch"}
    assert_no_migration(out)


# ------------------------------------------------------------------ lifecycle

def test_first_assignment_does_not_start_migration(mesh):
    ok(mesh.create(doc("life-mesh")))
    out = ok(mesh.update(doc("life-mesh", spec_lines("3.1.1"))))
    assert out["spec"]["runtime"] == "3.1.1"
    assert_no_migration(out)
    assert out["status"]["stable"] is True


def test_same_version_update_does_not_start_migration(mesh):
    ok(mesh.create(doc("life-mesh", spec_lines("3.1.1"))))
    out = ok(mesh.update(doc("life-mesh", spec_lines("3.1.1"))))
    assert_no_migration(out)
    assert out["status"]["stable"] is True


def test_full_stop_version_change_starts_migration(mesh):
    out = start(mesh, "life-mesh", "3.1.1", "4.0.0")
    assert_migrating(out, "3.1.1", "4.0.0", stage="Migrate")
    assert conds(out)["Healthy"]["status"] == "True"
    described = resource(ok(mesh.describe("life-mesh")))
    assert described == out


def test_full_stop_migrate_completes(mesh):
    start(mesh, "life-mesh", "3.1.1", "4.0.0")
    out = resource(ok(migrate(mesh, "life-mesh")))
    assert out["metadata"] == {"name": "life-mesh"}
    assert out["spec"]["runtime"] == "4.0.0"
    assert out["spec"]["migration"] == {"strategy": "FullStop"}
    assert_no_migration(out)
    assert out["status"]["stable"] is True
    assert conds(out)["Healthy"]["status"] == "True"
    assert conds(out)["PrechecksPassed"]["status"] == "True"
    assert resource(ok(mesh.describe("life-mesh"))) == out


def test_deprecated_source_migration(mesh):
    ok_any_stderr(mesh.create(doc("life-mesh", spec_lines("3.0.0"))))
    res = mesh.update(doc("life-mesh", spec_lines("3.1.1")))
    out = resource(ok(res))
    assert get_warnings(res) == []
    assert_migrating(out, "3.0.0", "3.1.1", stage="Migrate")


def test_migrate_again_after_completion_fails(mesh):
    start(mesh, "life-mesh", "3.1.1", "4.0.0")
    ok(migrate(mesh, "life-mesh"))
    errors = failed(migrate(mesh, "life-mesh"))
    assert has_message(errors, "status.migration", "invalid",
                       "no active migration for mesh 'life-mesh'"), errors


def test_migrate_without_migration_fails(mesh):
    created = ok(mesh.create(doc("idle-mesh", spec_lines("3.1.1"))))
    errors = failed(migrate(mesh, "idle-mesh"))
    assert has_message(errors, "status.migration", "invalid",
                       "no active migration for mesh 'idle-mesh'"), errors
    assert resource(ok(mesh.describe("idle-mesh"))) == created


def test_migrate_missing_mesh_not_found(mesh):
    errors = failed(migrate(mesh, "ghost"))
    assert has_error(errors, "metadata.name", "not_found"), errors


def test_new_version_change_after_completion(mesh):
    out = start(mesh, "life-mesh", "3.0.0", "3.1.1")
    ok(migrate(mesh, "life-mesh"))
    out = resource(ok(mesh.update(doc("life-mesh", spec_lines("4.0.0")))))
    assert_migrating(out, "3.1.1", "4.0.0", stage="Migrate")


# ------------------------------------------------------------------ downgrades

@pytest.mark.parametrize("strategy", ["FullStop", "RollingPatch", "LiveMigration"])
def test_downgrade_rejected(mesh, strategy):
    created = ok(mesh.create(doc("down-mesh", spec_lines("4.0.0", strategy))))
    errors = failed(mesh.update(doc("down-mesh", spec_lines("3.1.1"))))
    assert has_message(errors, "spec.runtime", "invalid",
                       "version downgrade from '4.0.0' to '3.1.1' is not allowed"), errors
    assert resource(ok(mesh.describe("down-mesh"))) == created


def test_downgrade_to_deprecated_rejected_without_warning(mesh):
    ok(mesh.create(doc("down-mesh", spec_lines("3.1.1"))))
    res = mesh.update(doc("down-mesh", spec_lines("3.0.0")))
    errors = failed(res)
    assert has_message(errors, "spec.runtime", "invalid",
                       "version downgrade from '3.1.1' to '3.0.0' is not allowed"), errors
    assert get_warnings(res) == []


# ------------------------------------------------------------------ RollingPatch

def test_rolling_patch_minor_change_rejected(mesh):
    created = ok(mesh.create(doc("roll-mesh", spec_lines("3.1.1", "RollingPatch"))))
    errors = failed(mesh.update(doc("roll-mesh", spec_lines("4.0.0"))))
    runtime_errors = errors_with(errors, "spec.runtime", "invalid")
    assert len(runtime_errors) == 1, errors
    assert resource(ok(mesh.describe("roll-mesh"))) == created
    assert_no_migration(created)


def test_rolling_patch_both_rules_fail_reports_both(mesh):
    created = ok_any_stderr(mesh.create(doc("roll-mesh", spec_lines("3.0.0", "RollingPatch"))))
    errors = failed(mesh.update(doc("roll-mesh", spec_lines("3.1.1"))))
    runtime_errors = errors_with(errors, "spec.runtime", "invalid")
    assert len(runtime_errors) == 2, errors
    assert runtime_errors[0]["message"] != runtime_errors[1]["message"], errors
    described = resource(ok_any_stderr(mesh.describe("roll-mesh")))
    assert described == resource(created)


def test_rolling_patch_with_strategy_change_in_same_update(mesh):
    ok(mesh.create(doc("roll-mesh", spec_lines("3.1.1"))))
    errors = failed(mesh.update(doc("roll-mesh", spec_lines("4.0.0", "RollingPatch"))))
    assert len(errors_with(errors, "spec.runtime", "invalid")) == 1, errors


# ------------------------------------------------------------------ LiveMigration

def run_to_completion(m, name, first):
    stages = [first["status"]["migration"]["stage"]]
    for _ in range(MAX_STAGES):
        out = resource(ok(migrate(m, name)))
        if "migration" not in out["status"]:
            assert "Migration" not in conds(out), out
            return stages, out
        assert conds(out).get("Migration") == MIGRATION_COND, out
        assert out["status"]["stable"] is False
        mig = out["status"]["migration"]
        assert mig["sourceRuntime"] == first["status"]["migration"]["sourceRuntime"]
        assert mig["targetRuntime"] == first["status"]["migration"]["targetRuntime"]
        assert resource(ok(m.describe(name))) == out
        stages.append(mig["stage"])
    pytest.fail(f"migration did not complete within {MAX_STAGES} steps: {stages}")


def test_live_migration_starts_and_has_multiple_stages(mesh):
    out = start(mesh, "live-mesh", "3.1.1", "4.0.0", "LiveMigration")
    assert_migrating(out, "3.1.1", "4.0.0")
    stages, final = run_to_completion(mesh, "live-mesh", out)
    assert len(stages) >= 2, stages
    assert len(set(stages)) == len(stages), stages
    assert final["spec"]["runtime"] == "4.0.0"
    assert final["status"]["stable"] is True
    assert resource(ok(mesh.describe("live-mesh"))) == final
    errors = failed(migrate(mesh, "live-mesh"))
    assert has_error(errors, "status.migration", "invalid"), errors


def test_live_migration_stage_sequence_deterministic(mesh):
    out = start(mesh, "live-a", "3.1.1", "4.0.0", "LiveMigration")
    stages_a, _ = run_to_completion(mesh, "live-a", out)
    out = start(mesh, "live-b", "3.0.0", "3.1.1", "LiveMigration")
    stages_b, _ = run_to_completion(mesh, "live-b", out)
    assert stages_a == stages_b


def test_live_migration_rollback(mesh):
    start(mesh, "live-mesh", "3.1.1", "4.0.0", "LiveMigration")
    out = resource(ok(mesh.update(doc("live-mesh", spec_lines("3.1.1")))))
    assert out["spec"]["runtime"] == "3.1.1"
    assert_no_migration(out)
    assert out["status"]["stable"] is True
    assert resource(ok(mesh.describe("live-mesh"))) == out
    errors = failed(migrate(mesh, "live-mesh"))
    assert has_error(errors, "status.migration", "invalid"), errors


def test_live_migration_rollback_after_advancing(mesh):
    first = start(mesh, "live-mesh", "3.1.1", "4.0.0", "LiveMigration")
    out = resource(ok(migrate(mesh, "live-mesh")))
    assert "migration" in out["status"], out  # LiveMigration has multiple stages
    assert out["status"]["migration"]["stage"] != first["status"]["migration"]["stage"]
    out = resource(ok(mesh.update(doc("live-mesh", spec_lines("3.1.1")))))
    assert out["spec"]["runtime"] == "3.1.1"
    assert_no_migration(out)


def test_live_migration_rejected_with_regions(mesh):
    created = ok(mesh.create(doc("live-mesh", spec_lines("3.1.1", "LiveMigration"))))
    errors = failed(mesh.update(doc("live-mesh", spec_lines(
        "4.0.0", extra="regions:\n  - eu-west-1\n  - us-east-1"))))
    assert has_message(errors, "spec.migration.strategy", "invalid",
                       "LiveMigration strategy is not supported with multi-region topology"), errors
    assert resource(ok(mesh.describe("live-mesh"))) == created


# ------------------------------------------------------------------ updates during migration

def test_runtime_change_rejected_during_full_stop_migration(mesh):
    out = start(mesh, "busy-mesh", "3.0.0", "3.1.1")
    errors = failed(mesh.update(doc("busy-mesh", spec_lines("4.0.0"))))
    assert has_message(errors, "spec.runtime", "invalid",
                       "cannot change runtime version while a migration is in progress"), errors
    assert resource(ok(mesh.describe("busy-mesh"))) == out


def test_rollback_rejected_for_full_stop(mesh):
    out = start(mesh, "busy-mesh", "3.1.1", "4.0.0")
    errors = failed(mesh.update(doc("busy-mesh", spec_lines("3.1.1"))))
    assert has_message(errors, "spec.runtime", "invalid",
                       "cannot change runtime version while a migration is in progress"), errors
    assert resource(ok(mesh.describe("busy-mesh"))) == out


def test_strategy_change_rejected_during_migration(mesh):
    out = start(mesh, "busy-mesh", "3.1.1", "4.0.0")
    errors = failed(mesh.update(doc("busy-mesh", spec_lines(strategy="LiveMigration"))))
    assert has_message(errors, "spec.migration.strategy", "invalid",
                       "cannot change migration strategy while a migration is in progress"), errors
    assert resource(ok(mesh.describe("busy-mesh"))) == out


def test_strategy_change_rejected_during_live_migration(mesh):
    start(mesh, "busy-mesh", "3.1.1", "4.0.0", "LiveMigration")
    errors = failed(mesh.update(doc("busy-mesh", spec_lines(strategy="FullStop"))))
    assert has_message(errors, "spec.migration.strategy", "invalid",
                       "cannot change migration strategy while a migration is in progress"), errors


def test_other_fields_allowed_during_migration(mesh):
    start(mesh, "busy-mesh", "3.1.1", "4.0.0")
    out = resource(ok(mesh.update(doc(
        "busy-mesh", "resources:\n  memory:\n    limit: 4Gi\n    request: 2Gi"))))
    assert out["spec"]["resources"]["memory"] == {"limit": "4Gi", "request": "2Gi"}
    assert_migrating(out, "3.1.1", "4.0.0", stage="Migrate")
    done = resource(ok(migrate(mesh, "busy-mesh")))
    assert_no_migration(done)
    assert done["spec"]["resources"]["memory"] == {"limit": "4Gi", "request": "2Gi"}


def test_same_runtime_and_strategy_allowed_during_migration(mesh):
    start(mesh, "busy-mesh", "3.1.1", "4.0.0")
    out = resource(ok(mesh.update(doc("busy-mesh", spec_lines("4.0.0", "FullStop")))))
    assert_migrating(out, "3.1.1", "4.0.0", stage="Migrate")


def test_migration_condition_keeps_mesh_unstable_after_settle(mesh):
    start(mesh, "busy-mesh", "3.1.1", "4.0.0")
    # Further reads and unrelated updates do not settle the migration away.
    resource(ok(mesh.describe("busy-mesh")))
    out = resource(ok(mesh.update(doc("busy-mesh"))))
    assert_migrating(out, "3.1.1", "4.0.0", stage="Migrate")
    assert resource(ok(mesh.describe("busy-mesh")))["status"]["stable"] is False
