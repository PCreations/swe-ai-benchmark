"""Acceptance tests: mesh update, merge rules, conditions, instance lifecycle,
storage and replication factor."""
import pytest

from conftest import assert_ok, get_errors, has_error


def doc(name, spec_yaml=None):
    text = f"metadata:\n  name: {name}\n"
    if spec_yaml is not None:
        body = "\n".join("  " + line for line in spec_yaml.strip("\n").splitlines())
        text += f"spec:\n{body}\n"
    return text


def cond_map(out):
    conds = out["status"]["conditions"]
    assert isinstance(conds, list), out
    types = [c["type"] for c in conds]
    assert types == sorted(types), conds
    assert len(types) == len(set(types)), conds
    for c in conds:
        assert set(c) == {"type", "status", "message"}, c
        assert c["status"] in ("True", "False"), c
        assert isinstance(c["message"], str), c
    return {c["type"]: c for c in conds}


def find(errors, field, type_):
    return [e for e in errors if e["field"] == field and e["type"] == type_]


# ------------------------------------------------------------------ create status

def test_create_status_fields(mesh):
    out = assert_ok(mesh.create(doc("st-mesh", "instances: 3")))
    st = out["status"]
    assert st["state"] == "Running"
    assert st["instances"] == {"ready": 3, "starting": 0, "stopped": 0}
    assert st["stable"] is True
    assert "desiredInstancesOnResume" not in st
    assert st["conditions"] == [
        {"type": "Healthy", "status": "True", "message": ""},
        {"type": "PrechecksPassed", "status": "True", "message": ""},
    ]


def test_describe_status_matches_create(mesh):
    created = assert_ok(mesh.create(doc("st-mesh", "instances: 2")))
    described = assert_ok(mesh.describe("st-mesh"))
    assert described["status"] == created["status"]
    assert described["status"]["instances"] == {"ready": 2, "starting": 0, "stopped": 0}


# ------------------------------------------------------------------ storage

def test_storage_defaults_on_create(mesh):
    out = assert_ok(mesh.create(doc("sto-mesh")))
    storage = out["spec"]["network"]["storage"]
    assert storage["size"] == "1Gi"
    assert storage["ephemeral"] is False


def test_storage_explicit_size_kept(mesh):
    out = assert_ok(mesh.create(doc("sto-mesh", "network:\n  storage:\n    size: 5Gi")))
    storage = out["spec"]["network"]["storage"]
    assert storage["size"] == "5Gi"
    assert storage["ephemeral"] is False
    assert assert_ok(mesh.describe("sto-mesh"))["spec"]["network"]["storage"] == storage


def test_storage_ephemeral_outputs_only_ephemeral(mesh):
    out = assert_ok(mesh.create(doc(
        "eph-mesh", "network:\n  storage:\n    ephemeral: true\n    size: 2Gi")))
    assert out["spec"]["network"]["storage"] == {"ephemeral": True}
    described = assert_ok(mesh.describe("eph-mesh"))
    assert described["spec"]["network"]["storage"] == {"ephemeral": True}


@pytest.mark.parametrize("size", ['"1GB"', '"abc"', '"-1Gi"', '"1.5Gi"', '"1gi"'])
def test_storage_size_invalid_format(mesh, size):
    errors = get_errors(mesh.create(doc(
        "bad-sto", f"network:\n  storage:\n    size: {size}")))
    assert has_error(errors, "spec.network.storage.size", "invalid"), errors
    assert has_error(get_errors(mesh.describe("bad-sto")), "metadata.name", "not_found")


def test_update_storage_size_is_immutable(mesh):
    created = assert_ok(mesh.create(doc("imm-mesh", "network:\n  storage:\n    size: 2Gi")))
    errors = get_errors(mesh.update(doc("imm-mesh", "network:\n  storage:\n    size: 4Gi")))
    hits = find(errors, "spec.network.storage.size", "immutable")
    assert hits, errors
    assert hits[0]["message"] == "field 'spec.network.storage.size' is immutable after creation"
    assert assert_ok(mesh.describe("imm-mesh"))["spec"] == created["spec"]


def test_update_storage_size_immutable_even_when_ephemeral(mesh):
    assert_ok(mesh.create(doc(
        "imm-eph", "network:\n  storage:\n    ephemeral: true\n    size: 2Gi")))
    errors = get_errors(mesh.update(doc("imm-eph", "network:\n  storage:\n    size: 3Gi")))
    assert has_error(errors, "spec.network.storage.size", "immutable"), errors
    # Switching back to non-ephemeral reveals the originally stored size.
    out = assert_ok(mesh.update(doc("imm-eph", "network:\n  storage:\n    ephemeral: false")))
    assert out["spec"]["network"]["storage"]["size"] == "2Gi"
    assert out["spec"]["network"]["storage"]["ephemeral"] is False


def test_update_storage_same_size_accepted(mesh):
    assert_ok(mesh.create(doc("same-sz", "network:\n  storage:\n    size: 2Gi")))
    out = assert_ok(mesh.update(doc("same-sz", "network:\n  storage:\n    size: 2Gi")))
    assert out["spec"]["network"]["storage"]["size"] == "2Gi"


def test_update_default_size_is_immutable(mesh):
    assert_ok(mesh.create(doc("def-sz")))
    errors = get_errors(mesh.update(doc("def-sz", "network:\n  storage:\n    size: 2Gi")))
    assert has_error(errors, "spec.network.storage.size", "immutable"), errors
    assert assert_ok(mesh.describe("def-sz"))["spec"]["network"]["storage"]["size"] == "1Gi"


def test_update_class_name_keeps_size_and_replication(mesh):
    created = assert_ok(mesh.create(doc(
        "cls-mesh",
        "instances: 3\nnetwork:\n  replicationFactor: 2\n  storage:\n    size: 3Gi")))
    out = assert_ok(mesh.update(doc("cls-mesh", "network:\n  storage:\n    className: fast")))
    net = out["spec"]["network"]
    assert net["storage"]["className"] == "fast"
    assert net["storage"]["size"] == "3Gi"
    assert net["storage"]["ephemeral"] is False
    assert net["replicationFactor"] == 2
    assert created["spec"]["network"]["replicationFactor"] == 2
    described = assert_ok(mesh.describe("cls-mesh"))
    assert described["spec"]["network"] == net


def test_update_class_name_keeps_default_size_and_replication(mesh):
    created = assert_ok(mesh.create(doc("cls-def", "instances: 3")))
    out = assert_ok(mesh.update(doc("cls-def", "network:\n  storage:\n    className: slow")))
    assert out["spec"]["network"]["storage"]["className"] == "slow"
    assert out["spec"]["network"]["storage"]["size"] == "1Gi"
    assert (out["spec"]["network"]["replicationFactor"]
            == created["spec"]["network"]["replicationFactor"])


# ------------------------------------------------------------------ replication

@pytest.mark.parametrize("instances", [1, 2, 3, 5])
def test_replication_factor_default_within_bounds(mesh, instances):
    out = assert_ok(mesh.create(doc("rf-mesh", f"instances: {instances}")))
    rf = out["spec"]["network"]["replicationFactor"]
    assert isinstance(rf, int) and not isinstance(rf, bool)
    assert 1 <= rf <= instances


def test_replication_factor_explicit_kept(mesh):
    out = assert_ok(mesh.create(doc(
        "rf-mesh", "instances: 4\nnetwork:\n  replicationFactor: 3")))
    assert out["spec"]["network"]["replicationFactor"] == 3


def test_replication_factor_exceeds_instances_on_create(mesh):
    errors = get_errors(mesh.create(doc(
        "rf-bad", "instances: 2\nnetwork:\n  replicationFactor: 7")))
    hits = find(errors, "spec.network.replicationFactor", "invalid")
    assert hits, errors
    assert "7" in hits[0]["message"] and "2" in hits[0]["message"], hits
    assert has_error(get_errors(mesh.describe("rf-bad")), "metadata.name", "not_found")


@pytest.mark.parametrize("value", ["0", "-1"])
def test_replication_factor_below_one(mesh, value):
    errors = get_errors(mesh.create(doc(
        "rf-bad", f"instances: 3\nnetwork:\n  replicationFactor: {value}")))
    assert has_error(errors, "spec.network.replicationFactor", "invalid"), errors


def test_update_replication_factor_exceeds_instances(mesh):
    created = assert_ok(mesh.create(doc(
        "rf-up", "instances: 3\nnetwork:\n  replicationFactor: 1")))
    errors = get_errors(mesh.update(doc("rf-up", "network:\n  replicationFactor: 4")))
    hits = find(errors, "spec.network.replicationFactor", "invalid")
    assert hits, errors
    assert "4" in hits[0]["message"] and "3" in hits[0]["message"], hits
    assert assert_ok(mesh.describe("rf-up"))["spec"] == created["spec"]


def test_update_scale_down_below_replication_factor_rejected(mesh):
    created = assert_ok(mesh.create(doc(
        "rf-down", "instances: 4\nnetwork:\n  replicationFactor: 3")))
    errors = get_errors(mesh.update(doc("rf-down", "instances: 2")))
    hits = find(errors, "spec.network.replicationFactor", "invalid")
    assert hits, errors
    assert "3" in hits[0]["message"] and "2" in hits[0]["message"], hits
    described = assert_ok(mesh.describe("rf-down"))
    assert described["spec"] == created["spec"]
    assert described["status"]["instances"] == {"ready": 4, "starting": 0, "stopped": 0}


def test_update_does_not_recompute_replication_default(mesh):
    assert_ok(mesh.create(doc(
        "rf-keep", "instances: 3\nnetwork:\n  replicationFactor: 1")))
    out = assert_ok(mesh.update(doc("rf-keep", "instances: 6")))
    assert out["spec"]["network"]["replicationFactor"] == 1


# ------------------------------------------------------------------ update basics

def test_update_missing_mesh_not_found(mesh):
    errors = get_errors(mesh.update(doc("ghost", "instances: 2")))
    assert has_error(errors, "metadata.name", "not_found"), errors
    assert has_error(get_errors(mesh.describe("ghost")), "metadata.name", "not_found")


def test_update_merges_leaf_fields(mesh):
    assert_ok(mesh.create(doc("merge-mesh", """\
instances: 2
runtime: 3.1.1
resources:
  memory:
    limit: 2Gi
    request: 1Gi
access:
  authentication:
    enabled: true
""")))
    out = assert_ok(mesh.update(doc("merge-mesh", """\
runtime: 4.0.0
resources:
  memory:
    request: 512Mi
""")))
    spec = out["spec"]
    assert spec["instances"] == 2
    assert spec["runtime"] == "4.0.0"
    assert spec["resources"]["memory"] == {"limit": "2Gi", "request": "512Mi"}
    assert spec["access"] == {
        "authentication": {"enabled": True, "digestAlgorithm": "SHA-256"},
        "encryption": {"source": "None", "clientMode": "None"},
        "permissions": {"enabled": False},
    }
    assert spec["migration"] == {"strategy": "FullStop"}
    assert assert_ok(mesh.describe("merge-mesh"))["spec"] == spec


def test_update_nested_boolean(mesh):
    created = assert_ok(mesh.create(doc("auth-mesh", "instances: 2\nruntime: 4.0.0")))
    out = assert_ok(mesh.update(doc(
        "auth-mesh", "access:\n  authentication:\n    enabled: false")))
    assert out["spec"]["access"]["authentication"] == {"enabled": False}
    for key in ("instances", "runtime", "resources", "migration", "network"):
        assert out["spec"][key] == created["spec"][key], key


def test_update_with_only_metadata_keeps_everything(mesh):
    created = assert_ok(mesh.create(doc("noop-mesh", "instances: 3\nruntime: 3.1.1")))
    out = assert_ok(mesh.update(doc("noop-mesh")))
    assert out["spec"] == created["spec"]
    assert out["status"]["state"] == "Running"
    assert out["status"]["instances"] == {"ready": 3, "starting": 0, "stopped": 0}
    conds = cond_map(out)
    assert "Scaling" not in conds


def test_update_validation_failure_persists_nothing(mesh):
    created = assert_ok(mesh.create(doc("val-mesh", "instances: 2\nruntime: 3.1.1")))
    errors = get_errors(mesh.update(doc("val-mesh", """\
instances: 5
runtime: "1.2"
resources:
  memory:
    limit: 1Gi
    request: 2Gi
""")))
    assert has_error(errors, "spec.runtime", "invalid"), errors
    assert has_error(errors, "spec.resources.memory.request", "invalid"), errors
    described = assert_ok(mesh.describe("val-mesh"))
    assert described["spec"] == created["spec"]
    assert described["status"] == created["status"]


@pytest.mark.parametrize("value", ["-1", "1.5", '"abc"'])
def test_update_invalid_instances(mesh, value):
    created = assert_ok(mesh.create(doc("inst-mesh", "instances: 2")))
    errors = get_errors(mesh.update(doc("inst-mesh", f"instances: {value}")))
    assert has_error(errors, "spec.instances", "invalid"), errors
    assert assert_ok(mesh.describe("inst-mesh"))["spec"] == created["spec"]


def test_update_forbidden_field_rejected(mesh):
    created = assert_ok(mesh.create(doc("forb-mesh", "instances: 2")))
    errors = get_errors(mesh.update(doc("forb-mesh", "instances: 3\nautoScaling: {}")))
    assert has_error(errors, "spec.autoScaling", "forbidden"), errors
    assert assert_ok(mesh.describe("forb-mesh"))["spec"] == created["spec"]


def test_update_accumulates_immutable_and_invalid(mesh):
    assert_ok(mesh.create(doc("acc-mesh", "instances: 2")))
    errors = get_errors(mesh.update(doc(
        "acc-mesh", 'runtime: "x"\nnetwork:\n  storage:\n    size: 9Gi')))
    assert has_error(errors, "spec.runtime", "invalid"), errors
    assert has_error(errors, "spec.network.storage.size", "immutable"), errors


# ------------------------------------------------------------------ scale up / down

def test_scale_up_transient_then_settles(mesh):
    assert_ok(mesh.create(doc("up-mesh", "instances: 2")))
    out = assert_ok(mesh.update(doc("up-mesh", "instances: 5")))
    assert out["spec"]["instances"] == 5
    st = out["status"]
    assert st["state"] == "Running"
    assert st["instances"]["ready"] == 2
    assert st["instances"]["starting"] == 3
    assert st["stable"] is False
    conds = cond_map(out)
    assert conds["Scaling"]["status"] == "True"
    assert conds["Scaling"]["message"] != ""

    first = assert_ok(mesh.describe("up-mesh"))
    assert first["status"]["instances"]["ready"] == 5
    assert first["status"]["instances"]["starting"] == 0
    assert first["status"]["stable"] is True
    assert "Scaling" not in cond_map(first)

    second = assert_ok(mesh.describe("up-mesh"))
    assert second["status"] == first["status"]


def test_scale_up_keeps_base_conditions(mesh):
    assert_ok(mesh.create(doc("up-cond", "instances: 1")))
    out = assert_ok(mesh.update(doc("up-cond", "instances: 2")))
    conds = cond_map(out)
    assert set(conds) == {"Healthy", "PrechecksPassed", "Scaling"}
    after = cond_map(assert_ok(mesh.describe("up-cond")))
    assert set(after) == {"Healthy", "PrechecksPassed"}


def test_scale_down_transient(mesh):
    assert_ok(mesh.create(doc(
        "down-mesh", "instances: 4\nnetwork:\n  replicationFactor: 1")))
    out = assert_ok(mesh.update(doc("down-mesh", "instances: 2")))
    assert out["spec"]["instances"] == 2
    assert out["status"]["state"] == "Running"
    conds = cond_map(out)
    assert conds["Scaling"]["status"] == "True"

    after = assert_ok(mesh.describe("down-mesh"))
    assert "Scaling" not in cond_map(after)
    assert after["status"]["instances"]["ready"] == 2
    assert after["status"]["instances"]["starting"] == 0
    assert after["status"]["stable"] is True


# ------------------------------------------------------------------ stop / resume

def stop(mesh, name, count):
    assert_ok(mesh.create(doc(name, f"instances: {count}\nnetwork:\n  replicationFactor: 1")))
    return assert_ok(mesh.update(doc(name, "instances: 0")))


def assert_stopped(out, count):
    st = out["status"]
    assert out["spec"]["instances"] == 0
    assert st["state"] == "Stopped"
    assert st["instances"] == {"ready": 0, "starting": 0, "stopped": count}
    assert st["desiredInstancesOnResume"] == count
    conds = cond_map(out)
    assert conds["GracefulShutdown"] == {
        "type": "GracefulShutdown", "status": "True", "message": ""}


def test_stop(mesh):
    out = stop(mesh, "stop-mesh", 3)
    assert_stopped(out, 3)


def test_stop_persists_until_resume(mesh):
    stop(mesh, "stop-mesh", 3)
    assert_stopped(assert_ok(mesh.describe("stop-mesh")), 3)
    assert_stopped(assert_ok(mesh.describe("stop-mesh")), 3)
    # An update that sets instances to 0 again keeps the stopped state.
    out = assert_ok(mesh.update(doc("stop-mesh", "instances: 0\nruntime: 3.1.1")))
    assert_stopped(out, 3)
    assert_stopped(assert_ok(mesh.describe("stop-mesh")), 3)


def test_stop_shown_in_list(mesh):
    stop(mesh, "stop-mesh", 2)
    items = assert_ok(mesh.list())
    item = next(i for i in items if i["name"] == "stop-mesh")
    assert item["status"]["state"] == "Stopped"


def test_resume_with_explicit_count(mesh):
    stop(mesh, "res-mesh", 3)
    out = assert_ok(mesh.update(doc("res-mesh", "instances: 4")))
    st = out["status"]
    assert out["spec"]["instances"] == 4
    assert st["state"] == "Running"
    assert st["instances"] == {"ready": 0, "starting": 4, "stopped": 0}
    assert "desiredInstancesOnResume" not in st
    assert "GracefulShutdown" not in cond_map(out)

    after = assert_ok(mesh.describe("res-mesh"))
    assert after["status"]["state"] == "Running"
    assert after["status"]["instances"]["ready"] == 4
    assert after["status"]["instances"]["starting"] == 0
    assert after["status"]["instances"]["stopped"] == 0
    assert "desiredInstancesOnResume" not in after["status"]
    assert "GracefulShutdown" not in cond_map(after)
    assert after["status"]["stable"] is True


def test_resume_with_null_uses_desired(mesh):
    stop(mesh, "res-null", 3)
    out = assert_ok(mesh.update(doc("res-null", "instances: null")))
    st = out["status"]
    assert out["spec"]["instances"] == 3
    assert st["state"] == "Running"
    assert st["instances"] == {"ready": 0, "starting": 3, "stopped": 0}
    assert "desiredInstancesOnResume" not in st
    assert "GracefulShutdown" not in cond_map(out)

    after = assert_ok(mesh.describe("res-null"))
    assert after["spec"]["instances"] == 3
    assert after["status"]["instances"]["ready"] == 3
    assert after["status"]["instances"]["starting"] == 0


def test_stop_then_resume_then_stop_again(mesh):
    stop(mesh, "cycle", 2)
    assert_ok(mesh.update(doc("cycle", "instances: 5")))
    assert_ok(mesh.describe("cycle"))
    out = assert_ok(mesh.update(doc("cycle", "instances: 0")))
    assert_stopped(out, 5)
