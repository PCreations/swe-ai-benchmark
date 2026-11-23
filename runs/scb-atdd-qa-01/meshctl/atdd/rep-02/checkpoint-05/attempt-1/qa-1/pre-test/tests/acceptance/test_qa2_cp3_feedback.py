"""QA round 2 feedback for checkpoint 3 (vaults).

QA scenario "vault ready after mesh resume" failed with `'False' == 'True'`:
once a stopped parent mesh has been resumed, the vault's `Ready` condition must
be "True" (state "Ready") when observed through the vault commands directly,
without first running `mesh describe` on the parent.
"""
import pytest

from test_cp3_vault import make_mesh, run_vault, vault_yaml, vcreate

READY = {"message": "", "status": "True", "type": "Ready"}


def mesh_yaml(name, body):
    return f"metadata:\n  name: {name}\nspec:\n{body}\n"


def ready_condition(data):
    conds = [c for c in data["status"]["conditions"] if c["type"] == "Ready"]
    assert len(conds) == 1, data
    return conds[0]


def stop(mesh, name):
    rc, upd = mesh.run("update", "-f", str(mesh.write("stop.yaml", mesh_yaml(name, "  instances: 0"))))
    assert rc == 0, upd
    assert upd["status"]["state"] == "Stopped"


def resume(mesh, name, resume_body):
    rc, upd = mesh.run("update", "-f", str(mesh.write("resume.yaml", mesh_yaml(name, resume_body))))
    assert rc == 0, upd
    assert upd["status"]["state"] == "Running"
    assert upd["spec"]["instances"] > 0


RESUME_BODIES = pytest.mark.parametrize(
    "resume_body",
    ["  instances: 2", "  instances: null", "  {}"],
    ids=["explicit", "null", "omitted"],
)


@RESUME_BODIES
def test_existing_vault_ready_after_mesh_resume_describe(mesh, resume_body):
    make_mesh(mesh, "m1")
    stop(mesh, "m1")
    rc, data = vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))
    assert rc == 0, data

    resume(mesh, "m1", resume_body)

    rc, desc = run_vault(mesh, "describe", "v1")
    assert rc == 0, desc
    assert ready_condition(desc)["status"] == "True"
    assert ready_condition(desc) == READY
    assert desc["status"]["state"] == "Ready"


@RESUME_BODIES
def test_existing_vault_ready_after_mesh_resume_list(mesh, resume_body):
    make_mesh(mesh, "m1")
    stop(mesh, "m1")
    rc, data = vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))
    assert rc == 0, data

    resume(mesh, "m1", resume_body)

    rc, listed = run_vault(mesh, "list")
    assert rc == 0, listed
    (entry,) = [e for e in listed if e["name"] == "v1"]
    assert ready_condition(entry)["status"] == "True"
    assert entry["status"]["state"] == "Ready"


@RESUME_BODIES
def test_vault_created_after_mesh_resume_is_ready(mesh, resume_body):
    make_mesh(mesh, "m1")
    stop(mesh, "m1")
    resume(mesh, "m1", resume_body)

    rc, data = vcreate(mesh, vault_yaml("v2", "  meshRef: m1"))
    assert rc == 0, data
    assert ready_condition(data)["status"] == "True"
    assert ready_condition(data) == READY
    assert data["status"]["state"] == "Ready"
