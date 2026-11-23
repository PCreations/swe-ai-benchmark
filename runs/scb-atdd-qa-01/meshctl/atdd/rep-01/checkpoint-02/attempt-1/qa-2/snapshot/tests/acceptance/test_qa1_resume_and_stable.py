"""QA round 1 regressions: resume with omitted spec.instances, and
status.stable during stop."""
from conftest import assert_ok


def doc(name, spec_yaml=None):
    text = f"metadata:\n  name: {name}\n"
    if spec_yaml is not None:
        body = "\n".join("  " + line for line in spec_yaml.strip("\n").splitlines())
        text += f"spec:\n{body}\n"
    return text


def stop(mesh, name, count):
    assert_ok(mesh.create(doc(name, f"instances: {count}\nnetwork:\n  replicationFactor: 1")))
    return assert_ok(mesh.update(doc(name, "instances: 0")))


def cond_types(out):
    return [c["type"] for c in out["status"]["conditions"]]


def check_resumed(mesh, name, out, count):
    st = out["status"]
    assert out["spec"]["instances"] == count
    assert st["state"] == "Running"
    assert st["instances"] == {"ready": 0, "starting": count, "stopped": 0}
    assert "desiredInstancesOnResume" not in st
    assert "GracefulShutdown" not in cond_types(out)

    after = assert_ok(mesh.describe(name))
    assert after["spec"]["instances"] == count
    assert after["status"]["state"] == "Running"
    assert after["status"]["instances"] == {"ready": count, "starting": 0, "stopped": 0}
    assert "desiredInstancesOnResume" not in after["status"]
    assert "GracefulShutdown" not in cond_types(after)


# Note (QA round 2): a former test here expected an update whose spec only
# changed other fields (no spec.instances) to resume a stopped mesh. QA round 2
# showed that GracefulShutdown must persist in that case, so that test was
# removed; see test_qa2_stopped_update.py.


def test_resume_with_no_spec_uses_stored(mesh):
    stop(mesh, "res-nospec", 2)
    out = assert_ok(mesh.update(doc("res-nospec")))
    check_resumed(mesh, "res-nospec", out, 2)


def test_stable_false_on_stop(mesh):
    out = stop(mesh, "stop-stable", 3)
    assert out["status"]["state"] == "Stopped"
    assert out["status"]["stable"] is False
