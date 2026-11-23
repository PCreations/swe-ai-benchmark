"""QA round 1 feedback for checkpoint 3 (vaults).

1. Vault status must reflect the *current* stability of the parent mesh, not a
   snapshot taken when the vault was created/updated.
2. Mixed vault update errors are reported in a deterministic order (sorted by
   field path), as QA's scenario compares the full ordered list.
"""
from conftest import error_set
from test_cp3_vault import make_mesh, run_vault, vault_yaml, vcreate, vupdate


def ready_condition(data):
    conds = [c for c in data["status"]["conditions"] if c["type"] == "Ready"]
    assert len(conds) == 1, data
    return conds[0]


def mesh_yaml(name, instances):
    return f"metadata:\n  name: {name}\nspec:\n  instances: {instances}\n"


def test_vault_pending_after_parent_becomes_unstable(mesh):
    make_mesh(mesh, "m1")
    rc, data = vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))
    assert rc == 0, data
    assert ready_condition(data)["status"] == "True"

    # Scale the parent up: the mesh is now transient (not stable).
    path = mesh.write("scale.yaml", mesh_yaml("m1", 3))
    rc, upd = mesh.run("update", "-f", str(path))
    assert rc == 0, upd
    assert upd["status"]["stable"] is False

    rc, desc = run_vault(mesh, "describe", "v1")
    assert rc == 0, desc
    assert ready_condition(desc)["status"] == "False"
    assert desc["status"]["state"] == "Pending"

    rc, listed = run_vault(mesh, "list")
    assert rc == 0, listed
    (entry,) = [e for e in listed if e["name"] == "v1"]
    assert entry["status"]["state"] == "Pending"


def test_vault_ready_after_mesh_resume(mesh):
    make_mesh(mesh, "m1")
    # Stop the parent mesh: it becomes unstable.
    path = mesh.write("stop.yaml", mesh_yaml("m1", 0))
    rc, upd = mesh.run("update", "-f", str(path))
    assert rc == 0, upd
    assert upd["status"]["stable"] is False

    rc, data = vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))
    assert rc == 0, data
    assert ready_condition(data)["status"] == "False"
    assert data["status"]["state"] == "Pending"

    # Resume the mesh and let it settle (describe resolves transient states).
    path = mesh.write("resume.yaml", mesh_yaml("m1", 2))
    rc, upd = mesh.run("update", "-f", str(path))
    assert rc == 0, upd
    rc, mdesc = mesh.run("describe", "m1")
    assert rc == 0, mdesc
    assert mdesc["status"]["stable"] is True
    assert mdesc["status"]["state"] == "Running"

    rc, desc = run_vault(mesh, "describe", "v1")
    assert rc == 0, desc
    assert ready_condition(desc) == {"message": "", "status": "True", "type": "Ready"}
    assert desc["status"]["state"] == "Ready"

    rc, listed = run_vault(mesh, "list")
    assert rc == 0, listed
    (entry,) = [e for e in listed if e["name"] == "v1"]
    assert entry["status"]["state"] == "Ready"


def test_vault_update_mixed_errors(mesh):
    make_mesh(mesh, "m1")
    make_mesh(mesh, "m2")
    rc, data = vcreate(mesh, vault_yaml("v1", "  meshRef: m1\n  vaultName: orig"))
    assert rc == 0, data

    rc, data = vupdate(
        mesh,
        vault_yaml(
            "v1",
            "  meshRef: m2\n  vaultName: changed\n  updatePolicy: sometimes\n"
            "  template: a\n  templateRef: b",
        ),
    )
    assert rc != 0
    expected = [
        ("spec.meshRef", "immutable"),
        ("spec.template", "invalid"),
        ("spec.updatePolicy", "invalid"),
        ("spec.vaultName", "immutable"),
    ]
    assert error_set(data) == set(expected)
    assert [(e["field"], e["type"]) for e in data["errors"]] == expected

    _, desc = run_vault(mesh, "describe", "v1")
    assert desc["spec"]["meshRef"] == "m1"
    assert desc["spec"]["vaultName"] == "orig"
