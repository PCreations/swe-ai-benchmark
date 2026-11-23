"""QA round 1 feedback for checkpoint 2 (update / lifecycle / replication)."""
import pytest

from conftest import error_set


def make(name, body=""):
    return f"metadata:\n  name: {name}\nspec:\n{body or '  {}'}\n"


def update(mesh, content, filename="update.yaml"):
    path = mesh.write(filename, content)
    return mesh.run("update", "-f", str(path))


def find_condition(data, type_):
    for c in data["status"]["conditions"]:
        if c["type"] == type_:
            return c
    return None


# QA: "rf default [3_instances]: assert 3 == 2"
def test_rf_default_three_instances_is_two(mesh):
    rc, data = mesh.create(make("rf3", "  instances: 3"))
    assert rc == 0
    assert data["spec"]["network"]["replicationFactor"] == 2


def test_rf_default_single_instance_is_one(mesh):
    _, data = mesh.create(make("rf1", "  instances: 1"))
    assert data["spec"]["network"]["replicationFactor"] == 1


# QA: "deep merge preserves siblings: assert 3 == 2"
def test_deep_merge_preserves_siblings(mesh):
    mesh.create(make("dm", "  instances: 3\n  network:\n    storage:\n      size: 4Gi"))
    rc, data = update(mesh, make("dm", "  network:\n    storage:\n      className: gold"))
    assert rc == 0
    net = data["spec"]["network"]
    assert net["storage"]["className"] == "gold"
    assert net["storage"]["size"] == "4Gi"
    assert net["replicationFactor"] == 2
    _, desc = mesh.run("describe", "dm")
    assert desc["spec"]["network"]["replicationFactor"] == 2


# QA: "update preserves default rf: assert 3 == 1"
def test_update_preserves_default_rf(mesh):
    _, created = mesh.create(make("prf", "  instances: 1"))
    assert created["spec"]["network"]["replicationFactor"] == 1
    rc, data = update(mesh, make("prf", "  instances: 3"))
    assert rc == 0
    assert data["spec"]["instances"] == 3
    assert data["spec"]["network"]["replicationFactor"] == 1
    _, desc = mesh.run("describe", "prf")
    assert desc["spec"]["network"]["replicationFactor"] == 1


# QA: "stable false on stop: assert True is False"
def test_stable_false_on_stop(mesh):
    mesh.create(make("sst", "  instances: 3"))
    rc, data = update(mesh, make("sst", "  instances: 0"))
    assert rc == 0
    assert data["status"]["state"] == "Stopped"
    assert data["status"]["stable"] is False


# QA: "graceful shutdown persists on stopped update"
# Restored in QA round 3: the round-2 version sent an explicit instances: 0,
# which hid QA's actual scenario. QA updates an unrelated field (resources) on a
# stopped mesh WITHOUT spec.instances; the mesh must stay stopped (omitted
# fields keep stored values). Only an explicit `instances: null` (or a positive
# count) resumes.
@pytest.mark.parametrize(
    "body",
    [
        "  resources:\n    memory:\n      limit: 2Gi\n      request: 1Gi",
        "  network:\n    storage:\n      className: gold",
    ],
    ids=["resources", "storage_class"],
)
def test_graceful_shutdown_persists_on_stopped_update(mesh, body):
    mesh.create(
        make("gsp", "  instances: 3\n  resources:\n    memory:\n      limit: 1Gi\n      request: 1Gi")
    )
    update(mesh, make("gsp", "  instances: 0"), filename="stop.yaml")
    rc, data = update(mesh, make("gsp", body), filename="other.yaml")
    assert rc == 0, data
    assert data["spec"]["instances"] == 0
    assert find_condition(data, "GracefulShutdown") is not None
    assert data["status"]["state"] == "Stopped"
    assert data["status"]["desiredInstancesOnResume"] == 3
    assert data["status"]["instances"] == {"ready": 0, "starting": 0, "stopped": 3}
    _, desc = mesh.run("describe", "gsp")
    assert find_condition(desc, "GracefulShutdown") is not None
    assert desc["status"]["desiredInstancesOnResume"] == 3
    assert desc["spec"]["instances"] == 0
    assert desc["status"]["state"] == "Stopped"


def test_graceful_shutdown_persists_on_explicit_zero_update(mesh):
    mesh.create(make("gsz", "  instances: 3\n  resources:\n    memory:\n      limit: 1Gi"))
    update(mesh, make("gsz", "  instances: 0"), filename="stop.yaml")
    rc, data = update(
        mesh,
        make("gsz", "  instances: 0\n  resources:\n    memory:\n      limit: 2Gi"),
        filename="mem.yaml",
    )
    assert rc == 0
    assert data["spec"]["resources"]["memory"]["limit"] == "2Gi"
    assert find_condition(data, "GracefulShutdown") is not None
    assert data["status"]["desiredInstancesOnResume"] == 3


# QA (checkpoint 1 regression): "invalid instances [zero]"
def test_create_with_zero_instances_invalid(mesh):
    rc, data = mesh.create("metadata:\n  name: inst\nspec:\n  instances: 0\n")
    assert rc == 1
    assert error_set(data) == {("spec.instances", "invalid")}
    _, lst = mesh.run("list")
    assert lst == []
