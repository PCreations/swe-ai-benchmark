"""Acceptance tests for checkpoint 3: vault resources, cross-resource
validation, and mesh deletion conflicts."""
import pytest

from conftest import assert_ok, get_errors, has_error


def mesh_doc(name):
    return f"metadata:\n  name: {name}\n"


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


def vdescribe(mesh, name):
    return mesh.run("vault", "describe", name)


def vdelete(mesh, name):
    return mesh.run("vault", "delete", name)


def vlist(mesh):
    return mesh.run("vault", "list")


def check_failed(res):
    assert res.returncode != 0, res
    return get_errors(res)


@pytest.fixture
def m(mesh):
    assert_ok(mesh.create(mesh_doc("parent")))
    return mesh


# ------------------------------------------------------------------ create

def test_create_applies_defaults(m):
    res = vcreate(m, vault_doc("v1", meshRef="parent"))
    assert res.returncode == 0, res
    out = assert_ok(res)
    assert out["metadata"]["name"] == "v1"
    spec = out["spec"]
    assert spec["meshRef"] == "parent"
    assert spec["vaultName"] == "v1"
    assert spec["updatePolicy"] == "retain"
    assert "template" not in spec or spec["template"] is None
    assert "templateRef" not in spec or spec["templateRef"] is None


def test_create_status_ready_for_stable_mesh(m):
    out = assert_ok(vcreate(m, vault_doc("v1", meshRef="parent")))
    st = out["status"]
    assert st["state"] == "Ready"
    assert st["conditions"] == [{"message": "", "status": "True", "type": "Ready"}]


def test_create_explicit_fields(m):
    out = assert_ok(vcreate(m, vault_doc("v1", meshRef="parent", vaultName="store",
                                         updatePolicy="recreate", template="hello")))
    spec = out["spec"]
    assert spec["vaultName"] == "store"
    assert spec["updatePolicy"] == "recreate"
    assert spec["template"] == "hello"


def test_create_with_template_ref(m):
    out = assert_ok(vcreate(m, vault_doc("v1", meshRef="parent", templateRef="ref-a")))
    assert out["spec"]["templateRef"] == "ref-a"


def test_describe_matches_create(m):
    created = assert_ok(vcreate(m, vault_doc("v1", meshRef="parent", vaultName="s1")))
    res = vdescribe(m, "v1")
    assert res.returncode == 0, res
    described = assert_ok(res)
    assert described == created


def test_vault_does_not_appear_in_mesh_list(m):
    assert_ok(vcreate(m, vault_doc("v1", meshRef="parent")))
    names = [item["name"] for item in assert_ok(m.list())]
    assert names == ["parent"]


# ------------------------------------------------------------------ validation

def test_missing_parent_mesh(m):
    errors = check_failed(vcreate(m, vault_doc("v1", meshRef="ghost")))
    hits = [e for e in errors if e["field"] == "spec.meshRef" and e["type"] == "invalid"]
    assert hits, errors
    assert "ghost" in hits[0]["message"]
    assert vdescribe(m, "v1").returncode != 0


def test_missing_parent_mesh_no_meshes_at_all(mesh):
    errors = check_failed(vcreate(mesh, vault_doc("v1", meshRef="ghost")))
    assert has_error(errors, "spec.meshRef", "invalid"), errors


def test_invalid_update_policy(m):
    errors = check_failed(vcreate(m, vault_doc("v1", meshRef="parent",
                                               updatePolicy="sometimes")))
    assert has_error(errors, "spec.updatePolicy", "invalid"), errors


@pytest.mark.parametrize("policy", ["retain", "recreate"])
def test_valid_update_policies(m, policy):
    out = assert_ok(vcreate(m, vault_doc("v1", meshRef="parent", updatePolicy=policy)))
    assert out["spec"]["updatePolicy"] == policy


def test_template_exclusivity(m):
    errors = check_failed(vcreate(m, vault_doc("v1", meshRef="parent",
                                               template="inline", templateRef="ref")))
    assert has_error(errors, "spec.template", "invalid"), errors
    assert vdescribe(m, "v1").returncode != 0


def test_invalid_metadata_name(m):
    errors = check_failed(vcreate(m, vault_doc("Bad_Name", meshRef="parent")))
    assert has_error(errors, "metadata.name", "invalid"), errors


def test_multiple_errors_reported(m):
    errors = check_failed(vcreate(m, vault_doc("v1", meshRef="ghost",
                                               updatePolicy="never")))
    assert has_error(errors, "spec.meshRef", "invalid"), errors
    assert has_error(errors, "spec.updatePolicy", "invalid"), errors


# ------------------------------------------------------------------ duplicates

def test_duplicate_metadata_name(m):
    assert_ok(m.create(mesh_doc("other")))
    assert_ok(vcreate(m, vault_doc("v1", meshRef="parent")))
    errors = check_failed(vcreate(m, vault_doc("v1", meshRef="other", vaultName="x")))
    assert has_error(errors, "metadata.name", "duplicate"), errors
    assert assert_ok(vdescribe(m, "v1"))["spec"]["meshRef"] == "parent"


def test_duplicate_mesh_vault_pair(m):
    assert_ok(vcreate(m, vault_doc("v1", meshRef="parent", vaultName="shared")))
    errors = check_failed(vcreate(m, vault_doc("v2", meshRef="parent", vaultName="shared")))
    hits = [e for e in errors if e["field"] == "spec.vaultName" and e["type"] == "duplicate"]
    assert hits, errors
    assert "shared" in hits[0]["message"]
    assert vdescribe(m, "v2").returncode != 0


def test_duplicate_pair_with_defaulted_vault_name(m):
    assert_ok(vcreate(m, vault_doc("v1", meshRef="parent")))
    errors = check_failed(vcreate(m, vault_doc("v2", meshRef="parent", vaultName="v1")))
    assert has_error(errors, "spec.vaultName", "duplicate"), errors


def test_same_vault_name_on_different_meshes_ok(m):
    assert_ok(m.create(mesh_doc("other")))
    assert_ok(vcreate(m, vault_doc("v1", meshRef="parent", vaultName="shared")))
    out = assert_ok(vcreate(m, vault_doc("v2", meshRef="other", vaultName="shared")))
    assert out["spec"]["vaultName"] == "shared"
    assert out["spec"]["meshRef"] == "other"


def test_vault_may_share_name_with_mesh(m):
    out = assert_ok(vcreate(m, vault_doc("parent", meshRef="parent")))
    assert out["metadata"]["name"] == "parent"
    assert out["spec"]["vaultName"] == "parent"


# ------------------------------------------------------------------ list

def test_list_sorted_by_name(m):
    for name in ["zeta", "alpha", "mid"]:
        assert_ok(vcreate(m, vault_doc(name, meshRef="parent")))
    res = vlist(m)
    assert res.returncode == 0, res
    out = assert_ok(res)
    assert isinstance(out, list)
    assert [item["name"] for item in out] == ["alpha", "mid", "zeta"]


def test_list_empty(mesh):
    res = vlist(mesh)
    assert res.returncode == 0, res
    assert assert_ok(res) == []


# ------------------------------------------------------------------ not found

@pytest.mark.parametrize("op", ["describe", "delete"])
def test_not_found(m, op):
    errors = check_failed(m.run("vault", op, "nope"))
    assert has_error(errors, "metadata.name", "not_found"), errors


def test_update_not_found(m):
    errors = check_failed(vupdate(m, vault_doc("nope", meshRef="parent")))
    assert has_error(errors, "metadata.name", "not_found"), errors


# ------------------------------------------------------------------ update

def test_update_mutable_fields(m):
    assert_ok(vcreate(m, vault_doc("v1", meshRef="parent", vaultName="s1")))
    res = vupdate(m, vault_doc("v1", meshRef="parent", vaultName="s1",
                               updatePolicy="recreate", templateRef="ref-b"))
    assert res.returncode == 0, res
    out = assert_ok(res)
    assert out["spec"]["updatePolicy"] == "recreate"
    assert out["spec"]["templateRef"] == "ref-b"
    assert out["spec"]["meshRef"] == "parent"
    assert out["spec"]["vaultName"] == "s1"
    described = assert_ok(vdescribe(m, "v1"))
    assert described["spec"]["updatePolicy"] == "recreate"
    assert described["spec"]["templateRef"] == "ref-b"


def test_update_mesh_ref_immutable(m):
    assert_ok(m.create(mesh_doc("other")))
    assert_ok(vcreate(m, vault_doc("v1", meshRef="parent", vaultName="s1")))
    errors = check_failed(vupdate(m, vault_doc("v1", meshRef="other", vaultName="s1")))
    assert has_error(errors, "spec.meshRef", "immutable"), errors
    assert assert_ok(vdescribe(m, "v1"))["spec"]["meshRef"] == "parent"


def test_update_vault_name_immutable(m):
    assert_ok(vcreate(m, vault_doc("v1", meshRef="parent", vaultName="s1")))
    errors = check_failed(vupdate(m, vault_doc("v1", meshRef="parent", vaultName="s2")))
    assert has_error(errors, "spec.vaultName", "immutable"), errors
    assert assert_ok(vdescribe(m, "v1"))["spec"]["vaultName"] == "s1"


def test_update_defaulted_vault_name_immutable(m):
    assert_ok(vcreate(m, vault_doc("v1", meshRef="parent")))
    errors = check_failed(vupdate(m, vault_doc("v1", meshRef="parent", vaultName="other")))
    assert has_error(errors, "spec.vaultName", "immutable"), errors


def test_update_invalid_policy(m):
    assert_ok(vcreate(m, vault_doc("v1", meshRef="parent")))
    errors = check_failed(vupdate(m, vault_doc("v1", meshRef="parent", vaultName="v1",
                                               updatePolicy="bogus")))
    assert has_error(errors, "spec.updatePolicy", "invalid"), errors
    assert assert_ok(vdescribe(m, "v1"))["spec"]["updatePolicy"] == "retain"


def test_update_template_exclusivity(m):
    assert_ok(vcreate(m, vault_doc("v1", meshRef="parent")))
    errors = check_failed(vupdate(m, vault_doc("v1", meshRef="parent", vaultName="v1",
                                               template="t", templateRef="r")))
    assert has_error(errors, "spec.template", "invalid"), errors


# ------------------------------------------------------------------ delete

def test_delete_vault(m):
    assert_ok(vcreate(m, vault_doc("v1", meshRef="parent")))
    res = vdelete(m, "v1")
    assert res.returncode == 0, res
    out = assert_ok(res)
    assert isinstance(out, dict)
    assert vdescribe(m, "v1").returncode != 0
    assert assert_ok(vlist(m)) == []
    # Name and identity pair are free again.
    assert_ok(vcreate(m, vault_doc("v1", meshRef="parent")))


# ------------------------------------------------------------------ mesh delete conflict

def test_mesh_delete_blocked_by_vaults(m):
    assert_ok(vcreate(m, vault_doc("dep-one", meshRef="parent")))
    assert_ok(vcreate(m, vault_doc("dep-two", meshRef="parent", vaultName="other")))
    res = m.delete("parent")
    errors = check_failed(res)
    hits = [e for e in errors if e["type"] == "conflict"]
    assert hits, errors
    assert any(e["field"] == "metadata.name" for e in hits), errors
    text = " ".join(e["message"] for e in hits)
    assert "dep-one" in text and "dep-two" in text
    assert m.describe("parent").returncode == 0
    assert vdescribe(m, "dep-one").returncode == 0


def test_mesh_delete_after_vaults_removed(m):
    assert_ok(vcreate(m, vault_doc("va", meshRef="parent")))
    assert m.delete("parent").returncode != 0
    assert_ok(vdelete(m, "va"))
    res = m.delete("parent")
    assert res.returncode == 0, res
    assert_ok(res)
    assert m.describe("parent").returncode != 0


def test_mesh_delete_unaffected_by_vaults_of_other_mesh(m):
    assert_ok(m.create(mesh_doc("other")))
    assert_ok(vcreate(m, vault_doc("va", meshRef="parent")))
    res = m.delete("other")
    assert res.returncode == 0, res
    assert_ok(res)


# ------------------------------------------------------------------ mesh still works

def test_mesh_commands_unchanged(m):
    assert_ok(vcreate(m, vault_doc("va", meshRef="parent")))
    out = assert_ok(m.describe("parent"))
    assert out["metadata"]["name"] == "parent"
    assert out["status"]["state"] == "Running"
