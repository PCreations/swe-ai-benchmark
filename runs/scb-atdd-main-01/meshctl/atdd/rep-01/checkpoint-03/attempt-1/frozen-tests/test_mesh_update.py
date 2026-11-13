"""Acceptance tests for mesh update, status, conditions, storage and replication."""

import pytest

from conftest import error_pairs


def update(mesh, content):
    path = mesh.write(content)
    return mesh.run("update", "-f", str(path))


def cond_map(data):
    conds = data["status"]["conditions"]
    assert isinstance(conds, list)
    types = [c["type"] for c in conds]
    assert types == sorted(types), types
    assert len(types) == len(set(types)), types
    for c in conds:
        assert c["status"] in ("True", "False"), c
        assert isinstance(c["message"], str), c
    return {c["type"]: c for c in conds}


def ok(data):
    assert isinstance(data, dict) and "errors" not in data, data
    return data


def create_ok(mesh, content):
    code, data = mesh.create(content)
    assert code == 0, data
    return ok(data)


def update_ok(mesh, content):
    code, data = update(mesh, content)
    assert code == 0, data
    return ok(data)


def describe(mesh, name):
    code, data = mesh.run("describe", name)
    assert code == 0, data
    return ok(data)


def find_error(data, field, type_):
    for e in data["errors"]:
        if e["field"] == field and e["type"] == type_:
            return e
    raise AssertionError(f"no error {field}/{type_} in {data}")


BASE3 = """
metadata:
  name: m3
spec:
  instances: 3
  runtime: "1.2.3"
  resources:
    memory:
      limit: 2Gi
      request: 1Gi
  network:
    replicationFactor: 1
    storage:
      size: 5Gi
"""


# --- create-time status ------------------------------------------------------


def test_create_initial_status(mesh):
    data = create_ok(mesh, "metadata:\n  name: st\nspec:\n  instances: 2\n")
    status = data["status"]
    assert status["state"] == "Running"
    assert status["stable"] is True
    assert status["instances"] == {"ready": 2, "starting": 0, "stopped": 0}
    assert "desiredInstancesOnResume" not in status
    assert status["conditions"] == [
        {"type": "Healthy", "status": "True", "message": ""},
        {"type": "PrechecksPassed", "status": "True", "message": ""},
    ]


def test_describe_after_create_matches(mesh):
    created = create_ok(mesh, "metadata:\n  name: st\nspec:\n  instances: 2\n")
    assert describe(mesh, "st") == created


# --- storage -------------------------------------------------------------------


def test_storage_defaults_on_create(mesh):
    data = create_ok(mesh, "metadata:\n  name: sd\n")
    storage = data["spec"]["network"]["storage"]
    assert storage["ephemeral"] is False
    assert storage["size"] == "1Gi"


def test_storage_explicit_size(mesh):
    data = create_ok(
        mesh, "metadata:\n  name: sz\nspec:\n  network:\n    storage:\n      size: 10Gi\n"
    )
    assert data["spec"]["network"]["storage"]["size"] == "10Gi"
    assert data["spec"]["network"]["storage"]["ephemeral"] is False


def test_storage_ephemeral_output_only_ephemeral(mesh):
    data = create_ok(
        mesh,
        "metadata:\n  name: eph\nspec:\n  network:\n    storage:\n"
        "      ephemeral: true\n      size: 2Gi\n",
    )
    assert data["spec"]["network"]["storage"] == {"ephemeral": True}
    assert describe(mesh, "eph")["spec"]["network"]["storage"] == {"ephemeral": True}


@pytest.mark.parametrize("value", ["1GB", "-1Gi", "abc", "1.5Gi"])
def test_storage_size_invalid_format(mesh, value):
    _, data = mesh.create(
        f'metadata:\n  name: bad\nspec:\n  network:\n    storage:\n      size: "{value}"\n'
    )
    assert ("spec.network.storage.size", "invalid") in error_pairs(data)
    _, listed = mesh.run("list")
    assert listed == []


def test_storage_size_immutable(mesh):
    create_ok(mesh, BASE3)
    code, data = update(
        mesh, "metadata:\n  name: m3\nspec:\n  network:\n    storage:\n      size: 6Gi\n"
    )
    assert code != 0
    e = find_error(data, "spec.network.storage.size", "immutable")
    assert e["message"] == "field 'spec.network.storage.size' is immutable after creation"
    assert describe(mesh, "m3")["spec"]["network"]["storage"]["size"] == "5Gi"


def test_storage_size_immutable_even_when_ephemeral(mesh):
    create_ok(
        mesh,
        "metadata:\n  name: eph\nspec:\n  network:\n    storage:\n"
        "      ephemeral: true\n      size: 2Gi\n",
    )
    _, data = update(
        mesh, "metadata:\n  name: eph\nspec:\n  network:\n    storage:\n      size: 3Gi\n"
    )
    assert ("spec.network.storage.size", "immutable") in error_pairs(data)
    # flipping ephemeral off reveals the stored, unchanged size
    flipped = update_ok(
        mesh,
        "metadata:\n  name: eph\nspec:\n  network:\n    storage:\n      ephemeral: false\n",
    )
    assert flipped["spec"]["network"]["storage"]["size"] == "2Gi"
    assert flipped["spec"]["network"]["storage"]["ephemeral"] is False


def test_storage_same_size_update_allowed(mesh):
    create_ok(mesh, BASE3)
    data = update_ok(
        mesh, "metadata:\n  name: m3\nspec:\n  network:\n    storage:\n      size: 5Gi\n"
    )
    assert data["spec"]["network"]["storage"]["size"] == "5Gi"


def test_classname_update_keeps_size_and_replication(mesh):
    create_ok(mesh, BASE3)
    data = update_ok(
        mesh,
        "metadata:\n  name: m3\nspec:\n  network:\n    storage:\n      className: fast-ssd\n",
    )
    net = data["spec"]["network"]
    assert net["storage"]["className"] == "fast-ssd"
    assert net["storage"]["size"] == "5Gi"
    assert net["storage"]["ephemeral"] is False
    assert net["replicationFactor"] == 1
    assert describe(mesh, "m3")["spec"]["network"] == net


# --- replication factor ------------------------------------------------------


@pytest.mark.parametrize("instances", [1, 2, 3, 5])
def test_replication_factor_default_within_bounds(mesh, instances):
    data = create_ok(mesh, f"metadata:\n  name: rf\nspec:\n  instances: {instances}\n")
    rf = data["spec"]["network"]["replicationFactor"]
    assert isinstance(rf, int) and not isinstance(rf, bool)
    assert 1 <= rf <= instances


def test_replication_factor_explicit(mesh):
    data = create_ok(
        mesh,
        "metadata:\n  name: rf\nspec:\n  instances: 3\n  network:\n    replicationFactor: 2\n",
    )
    assert data["spec"]["network"]["replicationFactor"] == 2


@pytest.mark.parametrize("value", [0, -1])
def test_replication_factor_below_one_rejected(mesh, value):
    _, data = mesh.create(
        f"metadata:\n  name: rf\nspec:\n  instances: 3\n  network:\n"
        f"    replicationFactor: {value}\n"
    )
    assert ("spec.network.replicationFactor", "invalid") in error_pairs(data)
    _, listed = mesh.run("list")
    assert listed == []


def test_replication_factor_exceeding_instances_rejected_on_create(mesh):
    _, data = mesh.create(
        "metadata:\n  name: rf\nspec:\n  instances: 2\n  network:\n    replicationFactor: 5\n"
    )
    e = find_error(data, "spec.network.replicationFactor", "invalid")
    assert "5" in e["message"] and "2" in e["message"], e
    _, listed = mesh.run("list")
    assert listed == []


def test_replication_factor_post_merge_check_on_scale_down(mesh):
    create_ok(
        mesh,
        "metadata:\n  name: rf\nspec:\n  instances: 4\n  network:\n    replicationFactor: 3\n",
    )
    code, data = update(mesh, "metadata:\n  name: rf\nspec:\n  instances: 2\n")
    assert code != 0
    e = find_error(data, "spec.network.replicationFactor", "invalid")
    assert "3" in e["message"] and "2" in e["message"], e
    d = describe(mesh, "rf")
    assert d["spec"]["instances"] == 4
    assert d["status"]["instances"]["ready"] == 4


def test_replication_factor_update_exceeding_instances(mesh):
    create_ok(mesh, BASE3)
    _, data = update(
        mesh, "metadata:\n  name: m3\nspec:\n  network:\n    replicationFactor: 4\n"
    )
    assert ("spec.network.replicationFactor", "invalid") in error_pairs(data)
    assert describe(mesh, "m3")["spec"]["network"]["replicationFactor"] == 1


# --- update basics -----------------------------------------------------------


def test_update_missing_mesh_not_found(mesh):
    code, data = update(mesh, "metadata:\n  name: ghost\nspec:\n  instances: 2\n")
    assert code != 0
    assert ("metadata.name", "not_found") in error_pairs(data)
    _, listed = mesh.run("list")
    assert listed == []


def test_update_merges_partial_fields(mesh):
    created = create_ok(mesh, BASE3)
    data = update_ok(mesh, 'metadata:\n  name: m3\nspec:\n  runtime: "1.3.0"\n')
    spec = data["spec"]
    assert spec["runtime"] == "1.3.0"
    assert spec["instances"] == 3
    assert spec["resources"] == created["spec"]["resources"]
    assert spec["network"] == created["spec"]["network"]
    assert spec["access"] == created["spec"]["access"]
    assert describe(mesh, "m3")["spec"] == spec


def test_update_nested_merge_field_by_field(mesh):
    create_ok(mesh, BASE3)
    data = update_ok(
        mesh,
        "metadata:\n  name: m3\nspec:\n  resources:\n    memory:\n      limit: 4Gi\n",
    )
    assert data["spec"]["resources"]["memory"] == {"limit": "4Gi", "request": "1Gi"}
    assert data["spec"]["runtime"] == "1.2.3"


def test_update_does_not_reapply_defaults(mesh):
    create_ok(
        mesh,
        "metadata:\n  name: nd\nspec:\n  access:\n    authentication:\n      enabled: false\n",
    )
    data = update_ok(mesh, 'metadata:\n  name: nd\nspec:\n  runtime: "2.0.0"\n')
    assert data["spec"]["access"]["authentication"]["enabled"] is False
    assert data["spec"]["runtime"] == "2.0.0"


def test_update_validation_failure_persists_nothing(mesh):
    create_ok(mesh, BASE3)
    before = describe(mesh, "m3")
    code, data = update(
        mesh,
        """
metadata:
  name: m3
spec:
  instances: 2
  runtime: "bad"
  network:
    storage:
      size: 9Gi
      className: other
""",
    )
    assert code != 0
    pairs = error_pairs(data)
    assert ("spec.runtime", "invalid") in pairs
    assert ("spec.network.storage.size", "immutable") in pairs
    assert describe(mesh, "m3") == before


def test_update_invalid_instances_rejected(mesh):
    create_ok(mesh, BASE3)
    _, data = update(mesh, "metadata:\n  name: m3\nspec:\n  instances: -1\n")
    assert ("spec.instances", "invalid") in error_pairs(data)
    assert describe(mesh, "m3")["spec"]["instances"] == 3


def test_update_missing_name_rejected(mesh):
    create_ok(mesh, BASE3)
    code, data = update(mesh, "spec:\n  instances: 2\n")
    assert code != 0
    error_pairs(data)
    assert describe(mesh, "m3")["spec"]["instances"] == 3


# --- scaling -------------------------------------------------------------------


def test_scale_up_transient_then_settled(mesh):
    create_ok(mesh, BASE3)
    data = update_ok(mesh, "metadata:\n  name: m3\nspec:\n  instances: 5\n")
    assert data["spec"]["instances"] == 5
    st = data["status"]
    assert st["state"] == "Running"
    assert st["instances"]["ready"] == 3
    assert st["instances"]["starting"] == 2
    assert st["stable"] is False
    conds = cond_map(data)
    assert conds["Scaling"]["status"] == "True"
    assert conds["Scaling"]["message"] != ""

    d = describe(mesh, "m3")
    assert d["spec"]["instances"] == 5
    assert d["status"]["instances"]["ready"] == 5
    assert d["status"]["instances"]["starting"] == 0
    assert d["status"]["state"] == "Running"
    assert d["status"]["stable"] is True
    assert "Scaling" not in cond_map(d)
    # remains settled
    assert describe(mesh, "m3") == d


def test_scale_down_transient_then_settled(mesh):
    create_ok(mesh, BASE3)
    data = update_ok(mesh, "metadata:\n  name: m3\nspec:\n  instances: 2\n")
    assert data["spec"]["instances"] == 2
    assert cond_map(data)["Scaling"]["status"] == "True"

    d = describe(mesh, "m3")
    assert "Scaling" not in cond_map(d)
    assert d["status"]["instances"]["ready"] == 2
    assert d["status"]["instances"]["starting"] == 0
    assert d["status"]["state"] == "Running"


def test_conditions_keep_healthy_during_scaling(mesh):
    create_ok(mesh, BASE3)
    data = update_ok(mesh, "metadata:\n  name: m3\nspec:\n  instances: 4\n")
    types = [c["type"] for c in data["status"]["conditions"]]
    assert types == sorted(types)
    assert "Scaling" in types


# --- stop / resume ----------------------------------------------------------


def stop(mesh):
    create_ok(mesh, BASE3)
    return update_ok(mesh, "metadata:\n  name: m3\nspec:\n  instances: 0\n")


def assert_stopped(data):
    st = data["status"]
    assert data["spec"]["instances"] == 0
    assert st["state"] == "Stopped"
    assert st["instances"] == {"ready": 0, "starting": 0, "stopped": 3}
    assert st["desiredInstancesOnResume"] == 3
    gs = cond_map(data)["GracefulShutdown"]
    assert gs == {"type": "GracefulShutdown", "status": "True", "message": ""}


def test_stop(mesh):
    assert_stopped(stop(mesh))


def test_stop_persists_until_resume(mesh):
    stop(mesh)
    d = describe(mesh, "m3")
    assert_stopped(d)
    assert_stopped(describe(mesh, "m3"))
    _, listed = mesh.run("list")
    assert listed[0]["name"] == "m3"
    assert listed[0]["status"]["state"] == "Stopped"


def assert_resumed_response(data, target):
    st = data["status"]
    assert data["spec"]["instances"] == target
    assert st["state"] == "Running"
    assert st["instances"] == {"ready": 0, "starting": target, "stopped": 0}
    assert "desiredInstancesOnResume" not in st
    assert "GracefulShutdown" not in cond_map(data)


def assert_resumed_settled(data, target):
    st = data["status"]
    assert data["spec"]["instances"] == target
    assert st["state"] == "Running"
    assert st["instances"]["ready"] == target
    assert st["instances"]["starting"] == 0
    assert "desiredInstancesOnResume" not in st
    assert "GracefulShutdown" not in cond_map(data)


def test_resume_with_explicit_count(mesh):
    stop(mesh)
    data = update_ok(mesh, "metadata:\n  name: m3\nspec:\n  instances: 4\n")
    assert_resumed_response(data, 4)
    assert_resumed_settled(describe(mesh, "m3"), 4)


def test_resume_with_null_instances_uses_desired(mesh):
    stop(mesh)
    data = update_ok(mesh, "metadata:\n  name: m3\nspec:\n  instances: null\n")
    assert_resumed_response(data, 3)
    assert_resumed_settled(describe(mesh, "m3"), 3)
