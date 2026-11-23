"""QA round 2 (checkpoint 3): vault Ready must follow the parent mesh's
stability.

1. A vault whose parent mesh becomes unstable (scaling update reports
   ``status.stable = false``) must report Ready=False / state Pending.
2. A vault whose parent mesh is stopped (``spec.instances: 0``) must report
   Ready=False / state Pending, whether the vault is created before or after
   the stop.

No ``mesh describe`` is issued between the mesh change and the vault
observation, so the vault sees the mesh exactly as the update left it.
"""
from conftest import assert_ok


def mesh_doc(name, instances):
    return (f"metadata:\n  name: {name}\nspec:\n  instances: {instances}\n"
            f"  network:\n    replicationFactor: 1\n")


def vault_doc(name, mesh_ref):
    return f"metadata:\n  name: {name}\nspec:\n  meshRef: {mesh_ref}\n"


def vcreate(mesh, text):
    return mesh.run("vault", "create", "-f", str(mesh.write(text)))


def check_pending(out):
    conds = out["status"]["conditions"]
    assert len(conds) == 1, out
    assert conds[0]["type"] == "Ready", out
    assert conds[0]["status"] == "False", out
    assert out["status"]["state"] == "Pending", out


def check_ready(out):
    assert out["status"]["conditions"] == [
        {"message": "", "status": "True", "type": "Ready"}], out
    assert out["status"]["state"] == "Ready", out


def test_vault_pending_after_parent_scales_up(mesh):
    assert_ok(mesh.create(mesh_doc("parent", 2)))
    check_ready(assert_ok(vcreate(mesh, vault_doc("v1", "parent"))))

    upd = assert_ok(mesh.update(mesh_doc("parent", 3)))
    assert upd["status"]["stable"] is False, upd

    check_pending(assert_ok(mesh.run("vault", "describe", "v1")))
    listed = assert_ok(mesh.run("vault", "list"))
    assert listed == [{"name": "v1", "status": {"state": "Pending"}}]


def test_vault_created_on_unstable_parent_is_pending(mesh):
    assert_ok(mesh.create(mesh_doc("parent", 2)))
    upd = assert_ok(mesh.update(mesh_doc("parent", 4)))
    assert upd["status"]["stable"] is False, upd

    check_pending(assert_ok(vcreate(mesh, vault_doc("v1", "parent"))))


def test_vault_pending_after_parent_stopped(mesh):
    assert_ok(mesh.create(mesh_doc("parent", 2)))
    check_ready(assert_ok(vcreate(mesh, vault_doc("v1", "parent"))))

    upd = assert_ok(mesh.update(mesh_doc("parent", 0)))
    assert upd["status"]["state"] == "Stopped", upd

    check_pending(assert_ok(mesh.run("vault", "describe", "v1")))
    listed = assert_ok(mesh.run("vault", "list"))
    assert listed == [{"name": "v1", "status": {"state": "Pending"}}]


def test_vault_created_on_stopped_mesh_is_pending(mesh):
    assert_ok(mesh.create(mesh_doc("parent", 2)))
    upd = assert_ok(mesh.update(mesh_doc("parent", 0)))
    assert upd["status"]["state"] == "Stopped", upd

    check_pending(assert_ok(vcreate(mesh, vault_doc("v1", "parent"))))
