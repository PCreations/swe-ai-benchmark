"""Acceptance tests: runtime catalog, warnings, migration strategies and
`mesh migrate` lifecycle."""

import json

import pytest

from conftest import errors_of, has_error


DEPRECATED = "3.0.0"
SKIPPED = "3.1.0"
V311 = "3.1.1"
V400 = "4.0.0"
CATALOG_OK = [V311, V400]


def doc(name, spec_lines=""):
    if spec_lines:
        return f"metadata:\n  name: {name}\nspec:\n{spec_lines}"
    return f"metadata:\n  name: {name}\n"


def spec(runtime=None, strategy=None, extra=""):
    lines = ""
    if runtime is not None:
        lines += f"  runtime: '{runtime}'\n"
    if strategy is not None:
        lines += f"  migration:\n    strategy: {strategy}\n"
    return lines + extra


def update(cli, text):
    path = cli.write(text)
    return cli.json("mesh", "update", "-f", str(path))


def update_proc(cli, text):
    path = cli.write(text)
    return cli.run("mesh", "update", "-f", str(path))


def create_proc(cli, text):
    path = cli.write(text)
    return cli.run("mesh", "create", "-f", str(path))


def describe(cli, name):
    return cli.json("mesh", "describe", name)


def migrate(cli, name):
    return cli.json("mesh", "migrate", name)


def ok(out):
    assert isinstance(out, dict) and "errors" not in out, out
    return out


def cond_map(out):
    conds = out["status"]["conditions"]
    types = [c["type"] for c in conds]
    assert types == sorted(types), types
    assert len(types) == len(set(types)), types
    return {c["type"]: c for c in conds}


def no_warnings(out):
    assert out.get("warnings", []) == [], out


def messages(out, field, type_):
    return [e["message"] for e in errors_of(out)
            if e["field"] == field and e["type"] == type_]


def assert_no_migration(out):
    assert "Migration" not in cond_map(out), out
    assert "migration" not in out["status"], out


def assert_migrating(out, source, target, stage=None):
    cm = cond_map(out)
    assert cm["Migration"]["status"] == "True", out
    assert cm["Migration"]["message"] == "", out
    mig = out["status"]["migration"]
    assert mig["sourceRuntime"] == source, mig
    assert mig["targetRuntime"] == target, mig
    assert isinstance(mig["stage"], str) and mig["stage"], mig
    if stage is not None:
        assert mig["stage"] == stage, mig
    assert out["spec"]["runtime"] == target
    assert out["status"]["stable"] is False


REGIONS = ("  regions:\n    local:\n      name: us-east\n      expose:\n        type: Internal\n"
           "    remotes:\n      - name: eu-west\n        url: https://eu.example\n")


# ---------------------------------------------------------------- catalog

@pytest.mark.parametrize("ver", CATALOG_OK)
def test_catalog_supported_accepted_without_warnings(cli, ver):
    proc = create_proc(cli, doc("cat", spec(ver)))
    assert proc.returncode == 0, proc.stdout
    out = ok(json.loads(proc.stdout))
    assert out["spec"]["runtime"] == ver
    no_warnings(out)
    assert_no_migration(out)


@pytest.mark.parametrize("ver", ["1.0.0", "0.0.0", "99.0.0"])
def test_catalog_unknown_version_rejected_on_create(cli, ver):
    proc = create_proc(cli, doc("unk", spec(ver)))
    assert proc.returncode != 0
    out = json.loads(proc.stdout)
    assert has_error(out, "spec.runtime", "invalid"), out
    assert "warnings" not in out
    assert has_error(describe(cli, "unk"), "metadata.name", "not_found")


def test_catalog_skipped_rejected_on_create(cli):
    proc = create_proc(cli, doc("skp", spec(SKIPPED)))
    assert proc.returncode != 0
    out = json.loads(proc.stdout)
    assert f"runtime version '{SKIPPED}' is skipped and cannot be targeted" in \
        messages(out, "spec.runtime", "invalid"), out
    assert has_error(describe(cli, "skp"), "metadata.name", "not_found")


def test_catalog_deprecated_accepted_with_warning_on_create(cli):
    proc = create_proc(cli, doc("dep", spec(DEPRECATED)))
    assert proc.returncode == 0, proc.stdout
    assert proc.stderr == ""
    out = ok(json.loads(proc.stdout))
    assert out["spec"]["runtime"] == DEPRECATED
    assert out["warnings"] == [
        {"field": "spec.runtime", "message": f"runtime version '{DEPRECATED}' is deprecated"}
    ]
    assert out["status"]["state"] == "Running"
    d = describe(cli, "dep")
    assert d["spec"]["runtime"] == DEPRECATED
    assert_no_migration(d)


def test_deprecated_no_warning_when_errors(cli):
    out = cli.create(doc("depe", spec(DEPRECATED, extra="  instances: -1\n")))
    assert has_error(out, "spec.instances", "invalid"), out
    assert "warnings" not in out, out
    assert has_error(describe(cli, "depe"), "metadata.name", "not_found")


def test_no_runtime_skips_catalog(cli):
    out = ok(cli.create(doc("nort", "  instances: 2\n")))
    assert "runtime" not in out["spec"]
    no_warnings(out)


def test_catalog_unknown_version_rejected_on_update(cli):
    created = ok(cli.create(doc("unku", spec(V311))))
    out = update(cli, doc("unku", spec("99.0.0")))
    assert has_error(out, "spec.runtime", "invalid"), out
    d = describe(cli, "unku")
    assert d["spec"] == created["spec"]
    assert_no_migration(d)


def test_catalog_skipped_rejected_on_update(cli):
    created = ok(cli.create(doc("skpu", spec(DEPRECATED))))
    proc = update_proc(cli, doc("skpu", spec(SKIPPED)))
    assert proc.returncode != 0
    out = json.loads(proc.stdout)
    assert f"runtime version '{SKIPPED}' is skipped and cannot be targeted" in \
        messages(out, "spec.runtime", "invalid"), out
    assert "warnings" not in out
    d = describe(cli, "skpu")
    assert d["spec"] == created["spec"]
    assert_no_migration(d)


def test_first_assignment_on_update_no_migration(cli):
    ok(cli.create(doc("first", "  instances: 1\n")))
    out = ok(update(cli, doc("first", spec(V311))))
    assert out["spec"]["runtime"] == V311
    assert_no_migration(out)
    assert out["status"]["stable"] is True
    d = describe(cli, "first")
    assert d["spec"]["runtime"] == V311
    assert_no_migration(d)


def test_first_assignment_deprecated_on_update_warns(cli):
    ok(cli.create(doc("firstd", "  instances: 1\n")))
    proc = update_proc(cli, doc("firstd", spec(DEPRECATED)))
    assert proc.returncode == 0, proc.stdout
    out = ok(json.loads(proc.stdout))
    assert out["spec"]["runtime"] == DEPRECATED
    assert out["warnings"] == [
        {"field": "spec.runtime", "message": f"runtime version '{DEPRECATED}' is deprecated"}
    ]
    assert_no_migration(out)


# ---------------------------------------------------------------- strategy values

@pytest.mark.parametrize("strategy", ["FullStop", "LiveMigration", "RollingPatch"])
def test_strategy_values_accepted(cli, strategy):
    out = ok(cli.create(doc("strat", spec(V311, strategy))))
    assert out["spec"]["migration"]["strategy"] == strategy
    assert describe(cli, "strat")["spec"]["migration"]["strategy"] == strategy


def test_strategy_default_full_stop(cli):
    out = ok(cli.create(doc("sdef", spec(V311))))
    assert out["spec"]["migration"]["strategy"] == "FullStop"


@pytest.mark.parametrize("strategy", ["Rolling", "livemigration", "Live", "BlueGreen"])
def test_strategy_invalid(cli, strategy):
    out = cli.create(doc("sinv", spec(V311, strategy)))
    assert has_error(out, "spec.migration.strategy", "invalid"), out


def test_strategy_invalid_on_update(cli):
    created = ok(cli.create(doc("sinvu", spec(V311))))
    out = update(cli, doc("sinvu", spec(strategy="Blue")))
    assert has_error(out, "spec.migration.strategy", "invalid"), out
    assert describe(cli, "sinvu")["spec"] == created["spec"]


def test_strategy_change_without_migration_allowed(cli):
    ok(cli.create(doc("schg", spec(V311))))
    out = ok(update(cli, doc("schg", spec(strategy="LiveMigration"))))
    assert out["spec"]["migration"]["strategy"] == "LiveMigration"
    assert out["spec"]["runtime"] == V311
    assert_no_migration(out)


# ---------------------------------------------------------------- downgrades

@pytest.mark.parametrize("strategy", ["FullStop", "LiveMigration", "RollingPatch"])
def test_downgrade_forbidden(cli, strategy):
    created = ok(cli.create(doc("down", spec(V400, strategy))))
    proc = update_proc(cli, doc("down", spec(V311)))
    assert proc.returncode != 0
    out = json.loads(proc.stdout)
    assert f"version downgrade from '{V400}' to '{V311}' is not allowed" in \
        messages(out, "spec.runtime", "invalid"), out
    d = describe(cli, "down")
    assert d["spec"] == created["spec"]
    assert_no_migration(d)


def test_downgrade_to_deprecated_forbidden_no_warning(cli):
    ok(cli.create(doc("downd", spec(V311))))
    out = update(cli, doc("downd", spec(DEPRECATED)))
    assert f"version downgrade from '{V311}' to '{DEPRECATED}' is not allowed" in \
        messages(out, "spec.runtime", "invalid"), out
    assert "warnings" not in out
    assert describe(cli, "downd")["spec"]["runtime"] == V311


# ---------------------------------------------------------------- FullStop

def test_full_stop_upgrade_starts_migration(cli):
    ok(cli.create(doc("fs", spec(V311, extra="  instances: 2\n"))))
    proc = update_proc(cli, doc("fs", spec(V400)))
    assert proc.returncode == 0, proc.stdout
    out = ok(json.loads(proc.stdout))
    assert_migrating(out, V311, V400, stage="Migrate")
    assert out["status"]["migration"] == {
        "sourceRuntime": V311, "stage": "Migrate", "targetRuntime": V400}
    d = describe(cli, "fs")
    assert_migrating(d, V311, V400, stage="Migrate")
    assert d["spec"]["instances"] == 2


def test_full_stop_from_deprecated_upgrade(cli):
    ok(cli.create(doc("fsd", spec(DEPRECATED))))
    out = ok(update(cli, doc("fsd", spec(V400))))
    assert_migrating(out, DEPRECATED, V400, stage="Migrate")
    no_warnings(out)


def test_full_stop_migrate_completes(cli):
    ok(cli.create(doc("fsc", spec(V311))))
    ok(update(cli, doc("fsc", spec(V400))))
    proc = cli.run("mesh", "migrate", "fsc")
    assert proc.returncode == 0, proc.stdout
    assert proc.stderr == ""
    out = ok(json.loads(proc.stdout))
    assert out["metadata"] == {"name": "fsc"}
    assert out["spec"]["runtime"] == V400
    assert_no_migration(out)
    assert out["status"]["stable"] is True
    assert set(cond_map(out)) == {"Healthy", "PrechecksPassed"}
    d = describe(cli, "fsc")
    assert d == out


def test_migrate_twice_errors_after_completion(cli):
    ok(cli.create(doc("twice", spec(V311))))
    ok(update(cli, doc("twice", spec(V400))))
    ok(migrate(cli, "twice"))
    proc = cli.run("mesh", "migrate", "twice")
    assert proc.returncode != 0
    out = json.loads(proc.stdout)
    assert "no active migration for mesh 'twice'" in \
        messages(out, "status.migration", "invalid"), out


# ---------------------------------------------------------------- mesh migrate errors

def test_migrate_missing_mesh(cli):
    proc = cli.run("mesh", "migrate", "ghost")
    assert proc.returncode != 0
    assert proc.stderr == ""
    out = json.loads(proc.stdout)
    assert has_error(out, "metadata.name", "not_found"), out


def test_migrate_no_active_migration(cli):
    created = ok(cli.create(doc("idle", spec(V311))))
    proc = cli.run("mesh", "migrate", "idle")
    assert proc.returncode != 0
    out = json.loads(proc.stdout)
    assert "no active migration for mesh 'idle'" in \
        messages(out, "status.migration", "invalid"), out
    assert describe(cli, "idle") == created


def test_migrate_no_runtime(cli):
    ok(cli.create(doc("nort-m")))
    out = migrate(cli, "nort-m")
    assert "no active migration for mesh 'nort-m'" in \
        messages(out, "status.migration", "invalid"), out


# ---------------------------------------------------------------- RollingPatch

def test_rolling_patch_minor_change_rejected(cli):
    created = ok(cli.create(doc("rp", spec(V311, "RollingPatch"))))
    out = update(cli, doc("rp", spec(V400)))
    assert has_error(out, "spec.runtime", "invalid"), out
    d = describe(cli, "rp")
    assert d["spec"] == created["spec"]
    assert_no_migration(d)


def test_rolling_patch_both_rules_fail_reports_both(cli):
    ok(cli.create(doc("rp2", spec(DEPRECATED, "RollingPatch"))))
    out = update(cli, doc("rp2", spec(V311)))
    msgs = messages(out, "spec.runtime", "invalid")
    assert len(msgs) >= 2, out
    assert len(set(msgs)) >= 2, out
    assert "warnings" not in out
    d = describe(cli, "rp2")
    assert d["spec"]["runtime"] == DEPRECATED
    assert_no_migration(d)


def test_rolling_patch_errors_accumulate_with_other_errors(cli):
    ok(cli.create(doc("rp3", spec(DEPRECATED, "RollingPatch"))))
    out = update(cli, doc("rp3", spec(V311, extra="  instances: -2\n")))
    assert has_error(out, "spec.instances", "invalid"), out
    assert len(messages(out, "spec.runtime", "invalid")) >= 2, out


# ---------------------------------------------------------------- LiveMigration

def test_live_migration_rejected_with_regions_on_version_change(cli):
    created = ok(cli.create(doc("lmr", spec(V311, "LiveMigration"))))
    out = update(cli, doc("lmr", spec(V400, extra=REGIONS)))
    assert "LiveMigration strategy is not supported with multi-region topology" in \
        messages(out, "spec.migration.strategy", "invalid"), out
    d = describe(cli, "lmr")
    assert d["spec"]["runtime"] == V311
    assert_no_migration(d)
    assert d["spec"] == created["spec"]


def test_live_migration_upgrade_multi_stage(cli):
    ok(cli.create(doc("lm", spec(V311, "LiveMigration"))))
    out = ok(update(cli, doc("lm", spec(V400))))
    assert_migrating(out, V311, V400)
    first = out["status"]["migration"]["stage"]
    d = describe(cli, "lm")
    assert_migrating(d, V311, V400, stage=first)

    stages = [first]
    step = ok(migrate(cli, "lm"))
    # LiveMigration has multiple stages: first advance does not complete.
    assert_migrating(step, V311, V400)
    assert step["status"]["migration"]["stage"] != first
    assert describe(cli, "lm") == step
    stages.append(step["status"]["migration"]["stage"])

    done = None
    for _ in range(20):
        step = ok(migrate(cli, "lm"))
        if "migration" not in step["status"]:
            done = step
            break
        assert_migrating(step, V311, V400)
        stage = step["status"]["migration"]["stage"]
        assert stage != stages[-1]
        stages.append(stage)
    assert done is not None, stages
    assert_no_migration(done)
    assert done["spec"]["runtime"] == V400
    assert done["status"]["stable"] is True
    assert describe(cli, "lm") == done
    after = migrate(cli, "lm")
    assert has_error(after, "status.migration", "invalid"), after


def test_live_migration_rollback(cli):
    ok(cli.create(doc("lmb", spec(V311, "LiveMigration"))))
    ok(update(cli, doc("lmb", spec(V400))))
    proc = update_proc(cli, doc("lmb", spec(V311)))
    assert proc.returncode == 0, proc.stdout
    out = ok(json.loads(proc.stdout))
    assert out["spec"]["runtime"] == V311
    assert_no_migration(out)
    assert out["status"]["stable"] is True
    d = describe(cli, "lmb")
    assert d["spec"]["runtime"] == V311
    assert_no_migration(d)
    assert has_error(migrate(cli, "lmb"), "status.migration", "invalid")


def test_live_migration_rollback_after_stage_advance(cli):
    ok(cli.create(doc("lmb2", spec(V311, "LiveMigration"))))
    ok(update(cli, doc("lmb2", spec(V400))))
    ok(migrate(cli, "lmb2"))
    out = ok(update(cli, doc("lmb2", spec(V311))))
    assert out["spec"]["runtime"] == V311
    assert_no_migration(out)


# ---------------------------------------------------------------- active migration updates

@pytest.mark.parametrize("strategy", ["FullStop"])
def test_runtime_change_rejected_during_migration(cli, strategy):
    ok(cli.create(doc("act", spec(DEPRECATED, strategy))))
    started = ok(update(cli, doc("act", spec(V311))))
    out = update(cli, doc("act", spec(V400)))
    assert "cannot change runtime version while a migration is in progress" in \
        messages(out, "spec.runtime", "invalid"), out
    d = describe(cli, "act")
    assert d == started


def test_full_stop_rollback_rejected_during_migration(cli):
    ok(cli.create(doc("fsrb", spec(V311))))
    started = ok(update(cli, doc("fsrb", spec(V400))))
    out = update(cli, doc("fsrb", spec(V311)))
    assert "cannot change runtime version while a migration is in progress" in \
        messages(out, "spec.runtime", "invalid"), out
    assert describe(cli, "fsrb") == started


def test_live_migration_runtime_change_to_other_rejected(cli):
    ok(cli.create(doc("lmo", spec(DEPRECATED, "LiveMigration"))))
    started = ok(update(cli, doc("lmo", spec(V311))))
    out = update(cli, doc("lmo", spec(V400)))
    assert "cannot change runtime version while a migration is in progress" in \
        messages(out, "spec.runtime", "invalid"), out
    assert describe(cli, "lmo") == started


@pytest.mark.parametrize("strategy,new", [("FullStop", "LiveMigration"),
                                          ("LiveMigration", "FullStop"),
                                          ("FullStop", "RollingPatch")])
def test_strategy_change_rejected_during_migration(cli, strategy, new):
    ok(cli.create(doc("sact", spec(V311, strategy))))
    started = ok(update(cli, doc("sact", spec(V400))))
    out = update(cli, doc("sact", spec(strategy=new)))
    assert "cannot change migration strategy while a migration is in progress" in \
        messages(out, "spec.migration.strategy", "invalid"), out
    assert describe(cli, "sact") == started


def test_runtime_and_strategy_change_both_reported(cli):
    ok(cli.create(doc("both", spec(DEPRECATED))))
    ok(update(cli, doc("both", spec(V311))))
    out = update(cli, doc("both", spec(V400, "LiveMigration")))
    assert "cannot change runtime version while a migration is in progress" in \
        messages(out, "spec.runtime", "invalid"), out
    assert "cannot change migration strategy while a migration is in progress" in \
        messages(out, "spec.migration.strategy", "invalid"), out


def test_other_fields_update_allowed_during_migration(cli):
    ok(cli.create(doc("oth", spec(V311))))
    ok(update(cli, doc("oth", spec(V400))))
    out = ok(update(cli, doc("oth", "  resources:\n    memory:\n      limit: 2Gi\n")))
    assert out["spec"]["resources"]["memory"]["limit"] == "2Gi"
    assert_migrating(out, V311, V400, stage="Migrate")
    d = describe(cli, "oth")
    assert_migrating(d, V311, V400, stage="Migrate")
    assert d["spec"]["resources"]["memory"]["limit"] == "2Gi"


def test_same_runtime_and_strategy_resubmitted_during_migration(cli):
    ok(cli.create(doc("same", spec(V311))))
    ok(update(cli, doc("same", spec(V400))))
    out = ok(update(cli, doc("same", spec(V400, "FullStop"))))
    assert_migrating(out, V311, V400, stage="Migrate")


# ---------------------------------------------------------------- stability

def test_stable_false_during_migration_true_after(cli):
    created = ok(cli.create(doc("stab", spec(V311))))
    assert created["status"]["stable"] is True
    out = ok(update(cli, doc("stab", spec(V400))))
    assert out["status"]["stable"] is False
    assert describe(cli, "stab")["status"]["stable"] is False
    listed = {m["name"]: m for m in cli.json("mesh", "list")}
    assert listed["stab"]["status"]["stable"] is False
    done = ok(migrate(cli, "stab"))
    assert done["status"]["stable"] is True
    assert describe(cli, "stab")["status"]["stable"] is True
