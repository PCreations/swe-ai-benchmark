"""QA round 1 (checkpoint 3) regressions for vault resources.

1. A vault whose parent mesh was stopped and then resumed must report
   Ready=True / state Ready: the mesh transition is transient and completes
   before the next observation (as ``mesh describe`` already shows).
2. An update that changes ``spec.meshRef`` to a mesh that does not exist is
   reported both as ``immutable`` and as ``invalid`` (missing parent mesh).
3. An update with several independent problems reports every one of them.
   QA's expected list is given in (field, type) order, so the errors are
   checked as a set and also for that deterministic order.
"""
from conftest import assert_ok, get_errors


def mesh_doc(name, instances=None):
    text = f"metadata:\n  name: {name}\n"
    if instances is not None:
        text += f"spec:\n  instances: {instances}\n  network:\n    replicationFactor: 1\n"
    return text


def vault_doc(name, **spec):
    text = f"metadata:\n  name: {name}\n"
    if spec:
        text += "spec:\n"
        for key, value in spec.items():
            text += f"  {key}: {value}\n"
    return text


def vcreate(mesh, text):
    return mesh.run("vault", "create", "-f", str(mesh.write(text)))


def vupdate(mesh, text):
    return mesh.run("vault", "update", "-f", str(mesh.write(text)))


def pairs(res):
    assert res.returncode != 0, res
    return [(e["field"], e["type"]) for e in get_errors(res)]


READY = [{"message": "", "status": "True", "type": "Ready"}]


def test_vault_ready_after_mesh_resume(mesh):
    assert_ok(mesh.create(mesh_doc("parent", 2)))
    assert_ok(vcreate(mesh, vault_doc("v1", meshRef="parent")))
    assert_ok(mesh.update(mesh_doc("parent", 0)))      # stop
    assert_ok(mesh.update(mesh_doc("parent", 2)))      # resume

    out = assert_ok(mesh.run("vault", "describe", "v1"))
    assert out["status"]["conditions"][0]["status"] == "True", out
    assert out["status"]["conditions"] == READY
    assert out["status"]["state"] == "Ready"

    listed = assert_ok(mesh.run("vault", "list"))
    assert listed == [{"name": "v1", "status": {"state": "Ready"}}]


def test_vault_ready_after_mesh_resume_with_no_spec(mesh):
    assert_ok(mesh.create(mesh_doc("parent", 3)))
    assert_ok(vcreate(mesh, vault_doc("v1", meshRef="parent")))
    assert_ok(mesh.update(mesh_doc("parent", 0)))      # stop
    assert_ok(mesh.update(mesh_doc("parent")))         # resume with stored count

    out = assert_ok(mesh.run("vault", "describe", "v1"))
    assert out["status"]["conditions"] == READY
    assert out["status"]["state"] == "Ready"


def test_vault_update_missing_meshref_reports_both(mesh):
    assert_ok(mesh.create(mesh_doc("parent")))
    assert_ok(vcreate(mesh, vault_doc("v1", meshRef="parent")))
    res = vupdate(mesh, vault_doc("v1", meshRef="ghost"))
    got = pairs(res)
    assert sorted(got) == [("spec.meshRef", "immutable"), ("spec.meshRef", "invalid")]
    msgs = [e["message"] for e in res.json["errors"]
            if e["field"] == "spec.meshRef" and e["type"] == "invalid"]
    assert any("ghost" in m for m in msgs), res
    # Nothing was persisted.
    out = assert_ok(mesh.run("vault", "describe", "v1"))
    assert out["spec"]["meshRef"] == "parent"


def test_vault_update_mixed_errors(mesh):
    assert_ok(mesh.create(mesh_doc("parent")))
    assert_ok(mesh.create(mesh_doc("other")))
    assert_ok(vcreate(mesh, vault_doc("v1", meshRef="parent")))
    res = vupdate(mesh, vault_doc("v1", meshRef="other", vaultName="renamed",
                                  updatePolicy="sometimes", template="inline",
                                  templateRef="ref"))
    got = pairs(res)
    expected = [
        ("spec.meshRef", "immutable"),
        ("spec.template", "invalid"),
        ("spec.updatePolicy", "invalid"),
        ("spec.vaultName", "immutable"),
    ]
    assert sorted(got) == expected
    assert got == expected
