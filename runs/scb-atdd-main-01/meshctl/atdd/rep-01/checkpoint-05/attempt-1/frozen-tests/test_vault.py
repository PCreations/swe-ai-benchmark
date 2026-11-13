"""Acceptance tests for the vault resource kind."""

import pytest

from conftest import error_pairs

READY = [{"message": "", "status": "True", "type": "Ready"}]


def ok(code, data):
    assert code == 0, data
    assert isinstance(data, dict) and "errors" not in data, data
    return data


def rejected(code, data, *pairs):
    assert code == 1, data
    found = error_pairs(data)
    for pair in pairs:
        assert pair in found, (pair, data)
    return found


def make_mesh(mesh, name):
    return ok(*mesh.create(f"metadata:\n  name: {name}\n"))


def vault_doc(name, mesh_ref=None, **spec):
    lines = ["metadata:", f"  name: {name}", "spec:"]
    if mesh_ref is not None:
        lines.append(f"  meshRef: {mesh_ref}")
    for key, value in spec.items():
        lines.append(f"  {key}: {value}")
    if len(lines) == 3:
        lines[-1] = "spec: {}"
    return "\n".join(lines) + "\n"


def vupdate(vault, content):
    return vault.run("update", "-f", str(vault.write(content)))


def find_error(data, field, type_):
    for e in data["errors"]:
        if e["field"] == field and e["type"] == type_:
            return e
    raise AssertionError(f"no error {field}/{type_} in {data}")


# --- create / defaults --------------------------------------------------------


def test_create_minimal_applies_defaults(mesh, vault):
    make_mesh(mesh, "m1")
    data = ok(*vault.create(vault_doc("v1", "m1")))
    assert data["metadata"] == {"name": "v1"}
    spec = data["spec"]
    assert spec["meshRef"] == "m1"
    assert spec["vaultName"] == "v1"
    assert spec["updatePolicy"] == "retain"
    assert "template" not in spec
    assert "templateRef" not in spec
    assert data["status"]["state"] == "Ready"
    assert data["status"]["conditions"] == READY


def test_create_full_spec_preserves_values(mesh, vault):
    make_mesh(mesh, "m1")
    data = ok(
        *vault.create(
            vault_doc("v1", "m1", vaultName="store-a", updatePolicy="recreate", template='"tpl body"')
        )
    )
    spec = data["spec"]
    assert spec["meshRef"] == "m1"
    assert spec["vaultName"] == "store-a"
    assert spec["updatePolicy"] == "recreate"
    assert spec["template"] == "tpl body"
    assert "templateRef" not in spec


def test_create_with_template_ref(mesh, vault):
    make_mesh(mesh, "m1")
    data = ok(*vault.create(vault_doc("v1", "m1", templateRef="shared-tpl")))
    assert data["spec"]["templateRef"] == "shared-tpl"
    assert "template" not in data["spec"]


def test_update_policy_retain_explicit(mesh, vault):
    make_mesh(mesh, "m1")
    data = ok(*vault.create(vault_doc("v1", "m1", updatePolicy="retain")))
    assert data["spec"]["updatePolicy"] == "retain"


def test_describe_matches_create(mesh, vault):
    make_mesh(mesh, "m1")
    created = ok(*vault.create(vault_doc("v1", "m1", templateRef="t")))
    described = ok(*vault.run("describe", "v1"))
    assert described == created


def test_vault_persisted_across_invocations_and_separate_from_mesh(mesh, vault):
    make_mesh(mesh, "m1")
    ok(*vault.create(vault_doc("v1", "m1")))
    code, meshes = mesh.run("list")
    assert code == 0
    assert [i["name"] for i in meshes] == ["m1"]
    code, vaults = vault.run("list")
    assert code == 0
    assert [i["name"] for i in vaults] == ["v1"]


# --- list ---------------------------------------------------------------------


def test_list_empty(vault):
    code, data = vault.run("list")
    assert code == 0
    assert data == []


def test_list_sorted_by_name(mesh, vault):
    make_mesh(mesh, "m1")
    for name in ["zz", "ab", "a1", "a-b", "0a"]:
        ok(*vault.create(vault_doc(name, "m1")))
    code, data = vault.run("list")
    assert code == 0
    assert [i["name"] for i in data] == ["0a", "a-b", "a1", "ab", "zz"]


# --- describe / delete --------------------------------------------------------


def test_describe_missing(vault):
    code, data = vault.run("describe", "nope")
    rejected(code, data, ("metadata.name", "not_found"))
    assert error_pairs(data) == {("metadata.name", "not_found")}


def test_delete_missing(vault):
    code, data = vault.run("delete", "nope")
    assert error_pairs(data) == {("metadata.name", "not_found")}
    assert code == 1


def test_update_missing(mesh, vault):
    make_mesh(mesh, "m1")
    code, data = vupdate(vault, vault_doc("nope", "m1"))
    rejected(code, data, ("metadata.name", "not_found"))


def test_delete_vault(mesh, vault):
    make_mesh(mesh, "m1")
    ok(*vault.create(vault_doc("gone", "m1")))
    ok(*vault.create(vault_doc("kept", "m1")))
    data = ok(*vault.run("delete", "gone"))
    assert data["metadata"] == {"name": "gone"}
    assert isinstance(data["message"], str) and data["message"].strip()
    code, listed = vault.run("list")
    assert [i["name"] for i in listed] == ["kept"]
    code, described = vault.run("describe", "gone")
    rejected(code, described, ("metadata.name", "not_found"))


def test_recreate_after_delete(mesh, vault):
    make_mesh(mesh, "m1")
    ok(*vault.create(vault_doc("v1", "m1")))
    ok(*vault.run("delete", "v1"))
    data = ok(*vault.create(vault_doc("v1", "m1", updatePolicy="recreate")))
    assert data["spec"]["updatePolicy"] == "recreate"


# --- validation ---------------------------------------------------------------


def test_missing_parent_mesh(vault):
    code, data = vault.create(vault_doc("v1", "ghost-mesh"))
    rejected(code, data, ("spec.meshRef", "invalid"))
    assert "ghost-mesh" in find_error(data, "spec.meshRef", "invalid")["message"]
    code, listed = vault.run("list")
    assert listed == []


def test_parent_mesh_deleted_before_vault_create(mesh, vault):
    make_mesh(mesh, "m1")
    ok(*mesh.run("delete", "m1"))
    code, data = vault.create(vault_doc("v1", "m1"))
    rejected(code, data, ("spec.meshRef", "invalid"))


def test_meshref_required(vault):
    code, data = vault.create(vault_doc("v1"))
    assert code == 1, data
    fields = {f for f, _ in error_pairs(data)}
    assert "spec.meshRef" in fields


def test_name_required(mesh, vault):
    make_mesh(mesh, "m1")
    code, data = vault.create("spec:\n  meshRef: m1\n")
    rejected(code, data, ("metadata.name", "required"))


@pytest.mark.parametrize("name", ["Bad_Name", "-ab", "ab-", "a"])
def test_name_invalid(mesh, vault, name):
    make_mesh(mesh, "m1")
    code, data = vault.create(f'metadata:\n  name: "{name}"\nspec:\n  meshRef: m1\n')
    rejected(code, data, ("metadata.name", "invalid"))


@pytest.mark.parametrize("policy", ["Retain", "delete", '""', "always"])
def test_invalid_update_policy(mesh, vault, policy):
    make_mesh(mesh, "m1")
    code, data = vault.create(vault_doc("v1", "m1", updatePolicy=policy))
    rejected(code, data, ("spec.updatePolicy", "invalid"))
    code, listed = vault.run("list")
    assert listed == []


def test_template_and_template_ref_exclusive(mesh, vault):
    make_mesh(mesh, "m1")
    code, data = vault.create(vault_doc("v1", "m1", template="body", templateRef="ref"))
    rejected(code, data, ("spec.template", "invalid"))
    code, listed = vault.run("list")
    assert listed == []


def test_multiple_errors_reported(vault):
    code, data = vault.create(
        vault_doc("v1", "ghost", updatePolicy="bogus", template="a", templateRef="b")
    )
    rejected(
        code,
        data,
        ("spec.meshRef", "invalid"),
        ("spec.updatePolicy", "invalid"),
        ("spec.template", "invalid"),
    )


# --- duplicates ---------------------------------------------------------------


def test_duplicate_metadata_name(mesh, vault):
    make_mesh(mesh, "m1")
    make_mesh(mesh, "m2")
    ok(*vault.create(vault_doc("v1", "m1", updatePolicy="recreate")))
    code, data = vault.create(vault_doc("v1", "m2", vaultName="other"))
    rejected(code, data, ("metadata.name", "duplicate"))
    described = ok(*vault.run("describe", "v1"))
    assert described["spec"]["meshRef"] == "m1"
    assert described["spec"]["updatePolicy"] == "recreate"


def test_duplicate_mesh_vault_name_pair(mesh, vault):
    make_mesh(mesh, "m1")
    ok(*vault.create(vault_doc("v1", "m1", vaultName="store")))
    code, data = vault.create(vault_doc("v2", "m1", vaultName="store"))
    rejected(code, data, ("spec.vaultName", "duplicate"))
    msg = find_error(data, "spec.vaultName", "duplicate")["message"]
    assert "store" in msg
    code, listed = vault.run("list")
    assert [i["name"] for i in listed] == ["v1"]


def test_duplicate_pair_with_defaulted_vault_name(mesh, vault):
    make_mesh(mesh, "m1")
    ok(*vault.create(vault_doc("v1", "m1")))  # vaultName defaults to v1
    code, data = vault.create(vault_doc("v2", "m1", vaultName="v1"))
    rejected(code, data, ("spec.vaultName", "duplicate"))


def test_same_vault_name_on_different_meshes_allowed(mesh, vault):
    make_mesh(mesh, "m1")
    make_mesh(mesh, "m2")
    ok(*vault.create(vault_doc("v1", "m1", vaultName="store")))
    data = ok(*vault.create(vault_doc("v2", "m2", vaultName="store")))
    assert data["spec"]["vaultName"] == "store"


def test_different_vault_names_on_same_mesh_allowed(mesh, vault):
    make_mesh(mesh, "m1")
    ok(*vault.create(vault_doc("v1", "m1", vaultName="store-a")))
    ok(*vault.create(vault_doc("v2", "m1", vaultName="store-b")))
    code, listed = vault.run("list")
    assert [i["name"] for i in listed] == ["v1", "v2"]


# --- update -------------------------------------------------------------------


def test_update_mutable_fields(mesh, vault):
    make_mesh(mesh, "m1")
    ok(*vault.create(vault_doc("v1", "m1", vaultName="store")))
    data = ok(
        *vupdate(
            vault, vault_doc("v1", "m1", vaultName="store", updatePolicy="recreate", templateRef="r1")
        )
    )
    assert data["spec"]["meshRef"] == "m1"
    assert data["spec"]["vaultName"] == "store"
    assert data["spec"]["updatePolicy"] == "recreate"
    assert data["spec"]["templateRef"] == "r1"
    assert data["status"]["state"] == "Ready"
    assert data["status"]["conditions"] == READY
    assert ok(*vault.run("describe", "v1")) == data


def test_update_mesh_ref_immutable(mesh, vault):
    make_mesh(mesh, "m1")
    make_mesh(mesh, "m2")
    ok(*vault.create(vault_doc("v1", "m1")))
    code, data = vupdate(vault, vault_doc("v1", "m2", vaultName="v1"))
    rejected(code, data, ("spec.meshRef", "immutable"))
    assert ok(*vault.run("describe", "v1"))["spec"]["meshRef"] == "m1"


def test_update_vault_name_immutable(mesh, vault):
    make_mesh(mesh, "m1")
    ok(*vault.create(vault_doc("v1", "m1", vaultName="store")))
    code, data = vupdate(vault, vault_doc("v1", "m1", vaultName="other"))
    rejected(code, data, ("spec.vaultName", "immutable"))
    assert ok(*vault.run("describe", "v1"))["spec"]["vaultName"] == "store"


def test_update_defaulted_vault_name_immutable(mesh, vault):
    make_mesh(mesh, "m1")
    ok(*vault.create(vault_doc("v1", "m1")))
    code, data = vupdate(vault, vault_doc("v1", "m1", vaultName="changed"))
    rejected(code, data, ("spec.vaultName", "immutable"))


def test_update_invalid_policy_rejected_and_not_persisted(mesh, vault):
    make_mesh(mesh, "m1")
    ok(*vault.create(vault_doc("v1", "m1")))
    code, data = vupdate(vault, vault_doc("v1", "m1", vaultName="v1", updatePolicy="never"))
    rejected(code, data, ("spec.updatePolicy", "invalid"))
    assert ok(*vault.run("describe", "v1"))["spec"]["updatePolicy"] == "retain"


def test_update_both_templates_rejected(mesh, vault):
    make_mesh(mesh, "m1")
    ok(*vault.create(vault_doc("v1", "m1")))
    code, data = vupdate(
        vault, vault_doc("v1", "m1", vaultName="v1", template="a", templateRef="b")
    )
    rejected(code, data, ("spec.template", "invalid"))


def test_update_parent_mesh_missing(mesh, vault):
    make_mesh(mesh, "m1")
    ok(*vault.create(vault_doc("v1", "m1")))
    # Parent mesh cannot be deleted while vault exists, so simulate a
    # missing parent by asking for a nonexistent one; meshRef must be valid.
    code, data = vupdate(vault, vault_doc("v1", "ghost", vaultName="v1"))
    assert code == 1, data
    found = error_pairs(data)
    assert ("spec.meshRef", "invalid") in found or ("spec.meshRef", "immutable") in found


# --- mesh deletion conflict -----------------------------------------------------


def test_mesh_delete_blocked_by_vaults(mesh, vault):
    make_mesh(mesh, "m1")
    ok(*vault.create(vault_doc("dep-a", "m1")))
    ok(*vault.create(vault_doc("dep-b", "m1", vaultName="other")))
    code, data = mesh.run("delete", "m1")
    rejected(code, data, ("metadata.name", "conflict"))
    msg = find_error(data, "metadata.name", "conflict")["message"]
    assert "dep-a" in msg and "dep-b" in msg
    described = ok(*mesh.run("describe", "m1"))
    assert described["metadata"]["name"] == "m1"


def test_mesh_delete_allowed_after_vaults_removed(mesh, vault):
    make_mesh(mesh, "m1")
    ok(*vault.create(vault_doc("v1", "m1")))
    code, data = mesh.run("delete", "m1")
    assert code == 1
    ok(*vault.run("delete", "v1"))
    data = ok(*mesh.run("delete", "m1"))
    assert data["metadata"] == {"name": "m1"}


def test_mesh_delete_unaffected_by_vaults_of_other_mesh(mesh, vault):
    make_mesh(mesh, "m1")
    make_mesh(mesh, "m2")
    ok(*vault.create(vault_doc("v1", "m2")))
    ok(*mesh.run("delete", "m1"))
    code, data = mesh.run("delete", "m2")
    rejected(code, data, ("metadata.name", "conflict"))
    msg = find_error(data, "metadata.name", "conflict")["message"]
    assert "v1" in msg
