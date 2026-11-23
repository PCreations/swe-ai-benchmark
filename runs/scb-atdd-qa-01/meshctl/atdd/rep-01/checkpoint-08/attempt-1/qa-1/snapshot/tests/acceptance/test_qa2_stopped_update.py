"""QA round 2: an update to a stopped mesh that does not touch
spec.instances must keep the mesh stopped (GracefulShutdown persists)."""
from conftest import assert_ok


def doc(name, spec_yaml):
    body = "\n".join("  " + line for line in spec_yaml.strip("\n").splitlines())
    return f"metadata:\n  name: {name}\nspec:\n{body}\n"


def find_condition(out, type_):
    for c in out["status"]["conditions"]:
        if c["type"] == type_:
            return c
    return None


def stop(mesh, name, count):
    assert_ok(mesh.create(doc(name, f"instances: {count}\nnetwork:\n  replicationFactor: 1")))
    out = assert_ok(mesh.update(doc(name, "instances: 0")))
    assert find_condition(out, "GracefulShutdown") is not None
    return out


def check_still_stopped(out, count):
    st = out["status"]
    assert out["spec"]["instances"] == 0
    assert find_condition(out, "GracefulShutdown") == {
        "type": "GracefulShutdown", "status": "True", "message": ""}
    assert st["desiredInstancesOnResume"] == count
    assert st["state"] == "Stopped"
    assert st["instances"]["ready"] == 0
    assert st["instances"]["starting"] == 0


def test_graceful_shutdown_persists_on_stopped_update(mesh):
    stop(mesh, "my-mesh", 3)
    out = assert_ok(mesh.update(doc(
        "my-mesh", "resources:\n  memory:\n    limit: 4Gi\n    request: 1Gi")))
    check_still_stopped(out, 3)
    assert out["spec"]["resources"]["memory"]["limit"] == "4Gi"

    after = assert_ok(mesh.describe("my-mesh"))
    check_still_stopped(after, 3)
    assert after["spec"]["resources"]["memory"]["limit"] == "4Gi"


def test_stopped_update_of_other_field_then_explicit_resume(mesh):
    stop(mesh, "my-mesh2", 3)
    check_still_stopped(assert_ok(mesh.update(doc("my-mesh2", "runtime: 3.1.1"))), 3)
    out = assert_ok(mesh.update(doc("my-mesh2", "instances: 2")))
    assert out["status"]["state"] == "Running"
    assert find_condition(out, "GracefulShutdown") is None
    assert out["status"]["instances"] == {"ready": 0, "starting": 2, "stopped": 0}
