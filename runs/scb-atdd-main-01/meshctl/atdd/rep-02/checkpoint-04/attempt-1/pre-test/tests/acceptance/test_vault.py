"""Acceptance tests: vault resource management."""

import pytest

from conftest import errors_of, has_error


def mesh_doc(name):
    return f"metadata:\n  name: {name}\nspec: {{}}\n"


def vault_doc(name, mesh_ref=None, **spec):
    lines = [f"metadata:\n  name: {name}\n", "spec:\n"]
    if mesh_ref is not None:
        lines.append(f"  meshRef: {mesh_ref}\n")
    for key, value in spec.items():
        lines.append(f"  {key}: {value}\n")
    if len(lines) == 2:
        return f"metadata:\n  name: {name}\nspec: {{}}\n"
    return "".join(lines)


def vcreate(cli, text):
    return cli.json("vault", "create", "-f", str(cli.write(text)))


def vupdate(cli, text):
    return cli.json("vault", "update", "-f", str(cli.write(text)))


def vdescribe(cli, name):
    return cli.json("vault", "describe", name)


def ok(out):
    assert isinstance(out, dict) and "errors" not in out, out
    return out


def failing(cli, *args):
    proc = cli.run(*args)
    assert proc.returncode != 0, proc.stdout
    assert proc.stderr == ""
    return proc


@pytest.fixture
def mesh(cli):
    ok(cli.create(mesh_doc("m1")))
    return "m1"


# ---------------------------------------------------------------- create

def test_create_applies_defaults(cli, mesh):
    out = ok(vcreate(cli, vault_doc("v1", mesh)))
    assert out["metadata"] == {"name": "v1"}
    s = out["spec"]
    assert s["meshRef"] == "m1"
    assert s["vaultName"] == "v1"
    assert s["updatePolicy"] == "retain"
    assert "template" not in s
    assert "templateRef" not in s


def test_create_exit_code_zero(cli, mesh):
    proc = cli.run("vault", "create", "-f", str(cli.write(vault_doc("v1", mesh))))
    assert proc.returncode == 0, proc.stdout
    assert proc.stderr == ""


def test_create_explicit_fields_preserved(cli, mesh):
    out = ok(vcreate(cli, vault_doc("v2", mesh, vaultName="store-a",
                                    updatePolicy="recreate", template="hello")))
    s = out["spec"]
    assert s["vaultName"] == "store-a"
    assert s["updatePolicy"] == "recreate"
    assert s["template"] == "hello"
    assert "templateRef" not in s


def test_create_template_ref_only(cli, mesh):
    out = ok(vcreate(cli, vault_doc("v3", mesh, templateRef="tpl-1")))
    assert out["spec"]["templateRef"] == "tpl-1"
    assert "template" not in out["spec"]


def test_create_status_ready(cli, mesh):
    out = ok(vcreate(cli, vault_doc("v1", mesh)))
    st = out["status"]
    assert st["state"] == "Ready"
    assert st["conditions"] == [{"message": "", "status": "True", "type": "Ready"}]


def test_describe_matches_create(cli, mesh):
    created = ok(vcreate(cli, vault_doc("v1", mesh, template="abc")))
    assert vdescribe(cli, "v1") == created


# ---------------------------------------------------------------- validation

def test_missing_parent_mesh(cli):
    out = vcreate(cli, vault_doc("v1", "ghost-mesh"))
    assert has_error(out, "spec.meshRef", "invalid"), out
    msg = [e["message"] for e in errors_of(out) if e["field"] == "spec.meshRef"]
    assert any("ghost-mesh" in m for m in msg), msg
    assert has_error(vdescribe(cli, "v1"), "metadata.name", "not_found")


def test_missing_parent_mesh_exit_code(cli):
    failing(cli, "vault", "create", "-f", str(cli.write(vault_doc("v1", "ghost"))))


def test_mesh_ref_required(cli, mesh):
    out = vcreate(cli, vault_doc("v1"))
    assert any(e["field"] == "spec.meshRef" for e in errors_of(out)), out


@pytest.mark.parametrize("name", ["Bad", "-x", "x-", "a_b", "a"])
def test_invalid_name(cli, mesh, name):
    out = vcreate(cli, vault_doc(name, mesh))
    assert has_error(out, "metadata.name", "invalid"), out


def test_name_required(cli, mesh):
    out = vcreate(cli, "metadata: {}\nspec:\n  meshRef: m1\n")
    assert has_error(out, "metadata.name", "required"), out


@pytest.mark.parametrize("policy", ["Retain", "delete", "always"])
def test_invalid_update_policy(cli, mesh, policy):
    out = vcreate(cli, vault_doc("v1", mesh, updatePolicy=policy))
    assert has_error(out, "spec.updatePolicy", "invalid"), out


def test_template_exclusivity(cli, mesh):
    out = vcreate(cli, vault_doc("v1", mesh, template="a", templateRef="b"))
    assert has_error(out, "spec.template", "invalid"), out
    assert has_error(vdescribe(cli, "v1"), "metadata.name", "not_found")


def test_multiple_errors_reported(cli):
    out = vcreate(cli, vault_doc("v1", "nomesh", updatePolicy="bogus",
                                 template="a", templateRef="b"))
    assert has_error(out, "spec.meshRef", "invalid"), out
    assert has_error(out, "spec.updatePolicy", "invalid"), out
    assert has_error(out, "spec.template", "invalid"), out


def test_parse_error(cli):
    out = vcreate(cli, "metadata: [unclosed\n")
    assert has_error(out, "", "parse"), out


# ---------------------------------------------------------------- duplicates

def test_duplicate_metadata_name(cli, mesh):
    ok(cli.create(mesh_doc("m2")))
    ok(vcreate(cli, vault_doc("v1", mesh)))
    out = vcreate(cli, vault_doc("v1", "m2"))
    assert has_error(out, "metadata.name", "duplicate"), out
    assert vdescribe(cli, "v1")["spec"]["meshRef"] == "m1"


def test_duplicate_mesh_vault_pair(cli, mesh):
    ok(vcreate(cli, vault_doc("v1", mesh, vaultName="shared")))
    out = vcreate(cli, vault_doc("v2", mesh, vaultName="shared"))
    assert has_error(out, "spec.vaultName", "duplicate"), out
    msgs = [e["message"] for e in errors_of(out) if e["field"] == "spec.vaultName"]
    assert any("shared" in m for m in msgs), msgs
    assert has_error(vdescribe(cli, "v2"), "metadata.name", "not_found")


def test_duplicate_pair_via_default_vault_name(cli, mesh):
    ok(vcreate(cli, vault_doc("v1", mesh)))
    out = vcreate(cli, vault_doc("v2", mesh, vaultName="v1"))
    assert has_error(out, "spec.vaultName", "duplicate"), out


def test_same_vault_name_different_mesh_allowed(cli, mesh):
    ok(cli.create(mesh_doc("m2")))
    ok(vcreate(cli, vault_doc("v1", mesh, vaultName="shared")))
    out = ok(vcreate(cli, vault_doc("v2", "m2", vaultName="shared")))
    assert out["spec"]["vaultName"] == "shared"


# ---------------------------------------------------------------- list / describe / delete

def test_list_empty(cli):
    assert cli.json("vault", "list") == []


def test_list_sorted(cli, mesh):
    for n in ["zeta", "alpha", "beta-2", "beta"]:
        ok(vcreate(cli, vault_doc(n, mesh)))
    out = cli.json("vault", "list")
    assert [v["name"] for v in out] == ["alpha", "beta", "beta-2", "zeta"]


def test_vaults_not_in_mesh_list(cli, mesh):
    ok(vcreate(cli, vault_doc("v1", mesh)))
    assert [m["name"] for m in cli.json("mesh", "list")] == ["m1"]


def test_describe_not_found(cli):
    out = vdescribe(cli, "nope")
    assert has_error(out, "metadata.name", "not_found"), out
    failing(cli, "vault", "describe", "nope")


def test_delete(cli, mesh):
    ok(vcreate(cli, vault_doc("v1", mesh)))
    ok(vcreate(cli, vault_doc("v2", mesh)))
    out = ok(cli.json("vault", "delete", "v1"))
    assert out["metadata"] == {"name": "v1"}
    assert isinstance(out["message"], str) and out["message"]
    assert [v["name"] for v in cli.json("vault", "list")] == ["v2"]
    assert has_error(vdescribe(cli, "v1"), "metadata.name", "not_found")


def test_delete_not_found(cli):
    out = cli.json("vault", "delete", "nope")
    assert has_error(out, "metadata.name", "not_found"), out


def test_delete_frees_pair(cli, mesh):
    ok(vcreate(cli, vault_doc("v1", mesh, vaultName="s")))
    ok(cli.json("vault", "delete", "v1"))
    ok(vcreate(cli, vault_doc("v2", mesh, vaultName="s")))


# ---------------------------------------------------------------- update

def test_update_not_found(cli, mesh):
    out = vupdate(cli, vault_doc("ghost", mesh))
    assert has_error(out, "metadata.name", "not_found"), out


def test_update_policy_and_template(cli, mesh):
    ok(vcreate(cli, vault_doc("v1", mesh, vaultName="s")))
    out = ok(vupdate(cli, vault_doc("v1", mesh, vaultName="s",
                                    updatePolicy="recreate", templateRef="ref-x")))
    s = out["spec"]
    assert s["meshRef"] == "m1"
    assert s["vaultName"] == "s"
    assert s["updatePolicy"] == "recreate"
    assert s["templateRef"] == "ref-x"
    assert out["status"]["state"] == "Ready"
    assert vdescribe(cli, "v1")["spec"] == s


def test_update_mesh_ref_immutable(cli, mesh):
    ok(cli.create(mesh_doc("m2")))
    ok(vcreate(cli, vault_doc("v1", mesh)))
    out = vupdate(cli, vault_doc("v1", "m2"))
    assert has_error(out, "spec.meshRef", "immutable"), out
    assert vdescribe(cli, "v1")["spec"]["meshRef"] == "m1"


def test_update_vault_name_immutable(cli, mesh):
    ok(vcreate(cli, vault_doc("v1", mesh, vaultName="orig")))
    out = vupdate(cli, vault_doc("v1", mesh, vaultName="changed"))
    assert has_error(out, "spec.vaultName", "immutable"), out
    assert vdescribe(cli, "v1")["spec"]["vaultName"] == "orig"


def test_update_invalid_policy_not_persisted(cli, mesh):
    ok(vcreate(cli, vault_doc("v1", mesh)))
    out = vupdate(cli, vault_doc("v1", mesh, updatePolicy="bogus"))
    assert has_error(out, "spec.updatePolicy", "invalid"), out
    assert vdescribe(cli, "v1")["spec"]["updatePolicy"] == "retain"


def test_update_template_exclusivity(cli, mesh):
    ok(vcreate(cli, vault_doc("v1", mesh)))
    out = vupdate(cli, vault_doc("v1", mesh, template="a", templateRef="b"))
    assert has_error(out, "spec.template", "invalid"), out


def test_update_missing_parent_mesh(cli, mesh):
    ok(vcreate(cli, vault_doc("v1", mesh)))
    out = vupdate(cli, vault_doc("v1", "ghost"))
    assert has_error(out, "spec.meshRef", "invalid") or \
        has_error(out, "spec.meshRef", "immutable"), out


# ---------------------------------------------------------------- mesh delete conflict

def test_mesh_delete_blocked_by_vaults(cli, mesh):
    ok(vcreate(cli, vault_doc("store-one", mesh)))
    ok(vcreate(cli, vault_doc("store-two", mesh)))
    proc = failing(cli, "mesh", "delete", "m1")
    import json
    out = json.loads(proc.stdout)
    assert has_error(out, "metadata.name", "conflict"), out
    msgs = " ".join(e["message"] for e in errors_of(out))
    assert "store-one" in msgs and "store-two" in msgs, msgs
    assert ok(cli.json("mesh", "describe", "m1"))["metadata"] == {"name": "m1"}


def test_mesh_delete_allowed_after_vaults_removed(cli, mesh):
    ok(vcreate(cli, vault_doc("va", mesh)))
    ok(cli.json("vault", "delete", "va"))
    out = ok(cli.json("mesh", "delete", "m1"))
    assert out["metadata"] == {"name": "m1"}


def test_mesh_delete_unaffected_by_other_mesh_vaults(cli, mesh):
    ok(cli.create(mesh_doc("m2")))
    ok(vcreate(cli, vault_doc("va", "m2")))
    ok(cli.json("mesh", "delete", "m1"))
    assert [m["name"] for m in cli.json("mesh", "list")] == ["m2"]
