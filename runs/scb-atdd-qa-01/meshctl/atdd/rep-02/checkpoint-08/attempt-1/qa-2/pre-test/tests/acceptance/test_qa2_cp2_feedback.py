"""QA round 2 feedback for checkpoint 2.

QA: "resume omitted uses stored: assert 0 == 2"
Spec (Resume): if spec.instances is omitted or null, use
status.desiredInstancesOnResume as the target count.

Corrected in QA round 3: QA's "graceful shutdown persists on stopped update"
shows that an update which simply leaves spec.instances out (e.g. changes only
resources) must keep a stopped mesh stopped. These resume tests therefore send
an explicit `instances: null`, which is the case both QA reports agree on.
"""
import pytest


def make(name, body=""):
    return f"metadata:\n  name: {name}\nspec:\n{body or '  {}'}\n"


def update(mesh, content, filename="update.yaml"):
    path = mesh.write(filename, content)
    return mesh.run("update", "-f", str(path))


def cond_types(data):
    return [c["type"] for c in data["status"]["conditions"]]


@pytest.mark.parametrize(
    "body",
    [
        "  instances: null",
        "  instances: null\n  network:\n    storage:\n      className: gold",
    ],
    ids=["null_only", "null_with_other_field"],
)
def test_resume_omitted_instances_uses_stored(mesh, body):
    rc, _ = mesh.create(make("rom", "  instances: 2"))
    assert rc == 0
    rc, stopped = update(mesh, make("rom", "  instances: 0"), filename="stop.yaml")
    assert rc == 0
    assert stopped["status"]["desiredInstancesOnResume"] == 2

    rc, data = update(mesh, make("rom", body), filename="resume.yaml")
    assert rc == 0, data
    assert data["spec"]["instances"] == 2
    st = data["status"]
    assert st["state"] == "Running"
    assert st["instances"] == {"ready": 0, "starting": 2, "stopped": 0}
    assert "desiredInstancesOnResume" not in st
    assert "GracefulShutdown" not in cond_types(data)

    rc, desc = mesh.run("describe", "rom")
    assert rc == 0
    assert desc["spec"]["instances"] == 2
    assert desc["status"]["state"] == "Running"
    assert desc["status"]["instances"]["ready"] == 2
    assert desc["status"]["instances"]["starting"] == 0
    assert "desiredInstancesOnResume" not in desc["status"]
    assert "GracefulShutdown" not in cond_types(desc)


def test_resume_tilde_null_uses_stored(mesh):
    mesh.create(make("rns", "  instances: 2"))
    update(mesh, make("rns", "  instances: 0"), filename="stop.yaml")
    rc, data = update(mesh, make("rns", "  instances: ~"), filename="resume.yaml")
    assert rc == 0, data
    assert data["spec"]["instances"] == 2
    assert data["status"]["instances"] == {"ready": 0, "starting": 2, "stopped": 0}
    _, desc = mesh.run("describe", "rns")
    assert desc["status"]["instances"]["ready"] == 2
