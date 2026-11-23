"""Checkpoint 3: vault resources, cross-resource validation and mesh delete conflicts."""
import json
import subprocess
import sys

import pytest

from conftest import TIMEOUT, error_set


def run_vault(mesh, *args):
    proc = subprocess.run(
        [sys.executable, "meshctl.py", "vault", *args],
        cwd=mesh.workdir,
        env=mesh.env,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    assert proc.stderr == "", f"unexpected stderr: {proc.stderr!r}"
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        pytest.fail(f"stdout is not JSON: {proc.stdout!r}")
    return proc.returncode, data


def vault_yaml(name, body=""):
    return f"metadata:\n  name: {name}\nspec:\n{body or '  {}'}\n"


def vcreate(mesh, content, filename="vault.yaml"):
    path = mesh.write(filename, content)
    return run_vault(mesh, "create", "-f", str(path))


def vupdate(mesh, content, filename="vault-update.yaml"):
    path = mesh.write(filename, content)
    return run_vault(mesh, "update", "-f", str(path))


def make_mesh(mesh, name):
    rc, data = mesh.create(f"metadata:\n  name: {name}\nspec:\n  instances: 1\n", filename=f"mesh-{name}.yaml")
    assert rc == 0, data
    return data


READY = {"type": "Ready", "status": "True", "message": ""}


# ---------------------------------------------------------------- create


def test_create_applies_defaults(mesh):
    make_mesh(mesh, "m1")
    rc, data = vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))
    assert rc == 0, data
    assert data["metadata"]["name"] == "v1"
    spec = data["spec"]
    assert spec["meshRef"] == "m1"
    assert spec["vaultName"] == "v1"
    assert spec["updatePolicy"] == "retain"
    assert "template" not in spec or spec["template"] is None
    assert "templateRef" not in spec or spec["templateRef"] is None


def test_create_explicit_fields(mesh):
    make_mesh(mesh, "m1")
    rc, data = vcreate(
        mesh,
        vault_yaml(
            "v2",
            "  meshRef: m1\n  vaultName: store-a\n  updatePolicy: recreate\n  template: hello",
        ),
    )
    assert rc == 0, data
    spec = data["spec"]
    assert spec["meshRef"] == "m1"
    assert spec["vaultName"] == "store-a"
    assert spec["updatePolicy"] == "recreate"
    assert spec["template"] == "hello"


def test_create_with_template_ref(mesh):
    make_mesh(mesh, "m1")
    rc, data = vcreate(mesh, vault_yaml("v3", "  meshRef: m1\n  templateRef: tmpl-1"))
    assert rc == 0, data
    assert data["spec"]["templateRef"] == "tmpl-1"


def test_create_status_ready_when_mesh_stable(mesh):
    created = make_mesh(mesh, "m1")
    assert created["status"]["stable"] is True
    rc, data = vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))
    assert rc == 0, data
    assert data["status"]["state"] == "Ready"
    assert data["status"]["conditions"] == [READY]


def test_status_state_consistent_with_ready(mesh):
    make_mesh(mesh, "m1")
    rc, upd = mesh.run("update", "-f", str(mesh.write("scale.yaml", "metadata:\n  name: m1\nspec:\n  instances: 3\n")))
    assert rc == 0, upd
    rc, data = vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))
    assert rc == 0, data
    conds = data["status"]["conditions"]
    assert len(conds) == 1 and conds[0]["type"] == "Ready"
    assert conds[0]["status"] in ("True", "False")
    expected = "Ready" if conds[0]["status"] == "True" else "Pending"
    assert data["status"]["state"] == expected


def test_create_missing_mesh(mesh):
    rc, data = vcreate(mesh, vault_yaml("v1", "  meshRef: ghost-mesh"))
    assert rc != 0
    assert ("spec.meshRef", "invalid") in error_set(data)
    msgs = [e["message"] for e in data["errors"] if e["field"] == "spec.meshRef"]
    assert any("ghost-mesh" in m for m in msgs)
    _, lst = run_vault(mesh, "list")
    assert lst == []


def test_create_missing_meshref_rejected(mesh):
    rc, data = vcreate(mesh, vault_yaml("v1", "  vaultName: x"))
    assert rc != 0
    assert any(f == "spec.meshRef" for f, _ in error_set(data))


@pytest.mark.parametrize("bad", ["Bad_Name", "-abc", "a"])
def test_create_invalid_name(mesh, bad):
    make_mesh(mesh, "m1")
    rc, data = vcreate(mesh, vault_yaml(bad, "  meshRef: m1"))
    assert rc != 0
    assert ("metadata.name", "invalid") in error_set(data)


def test_create_missing_name(mesh):
    make_mesh(mesh, "m1")
    rc, data = vcreate(mesh, "metadata: {}\nspec:\n  meshRef: m1\n")
    assert rc != 0
    assert any(f == "metadata.name" for f, _ in error_set(data))


@pytest.mark.parametrize("bad", ["always", "Retain", "RECREATE", ""])
def test_create_invalid_update_policy(mesh, bad):
    make_mesh(mesh, "m1")
    rc, data = vcreate(mesh, vault_yaml("v1", f'  meshRef: m1\n  updatePolicy: "{bad}"'))
    assert rc != 0
    assert ("spec.updatePolicy", "invalid") in error_set(data)


def test_template_exclusivity(mesh):
    make_mesh(mesh, "m1")
    rc, data = vcreate(mesh, vault_yaml("v1", "  meshRef: m1\n  template: abc\n  templateRef: ref"))
    assert rc != 0
    assert ("spec.template", "invalid") in error_set(data)
    rc, _ = run_vault(mesh, "describe", "v1")
    assert rc != 0


def test_duplicate_metadata_name(mesh):
    make_mesh(mesh, "m1")
    rc, _ = vcreate(mesh, vault_yaml("v1", "  meshRef: m1\n  vaultName: a"))
    assert rc == 0
    rc, data = vcreate(mesh, vault_yaml("v1", "  meshRef: m1\n  vaultName: b"))
    assert rc != 0
    assert ("metadata.name", "duplicate") in error_set(data)
    _, desc = run_vault(mesh, "describe", "v1")
    assert desc["spec"]["vaultName"] == "a"


def test_duplicate_mesh_vault_pair(mesh):
    make_mesh(mesh, "m1")
    rc, _ = vcreate(mesh, vault_yaml("v1", "  meshRef: m1\n  vaultName: shared"))
    assert rc == 0
    rc, data = vcreate(mesh, vault_yaml("v2", "  meshRef: m1\n  vaultName: shared"))
    assert rc != 0
    assert ("spec.vaultName", "duplicate") in error_set(data)
    msgs = [e["message"] for e in data["errors"] if e["field"] == "spec.vaultName"]
    assert any("shared" in m for m in msgs)
    rc, _ = run_vault(mesh, "describe", "v2")
    assert rc != 0


def test_duplicate_pair_via_default_vault_name(mesh):
    make_mesh(mesh, "m1")
    rc, _ = vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))
    assert rc == 0
    rc, data = vcreate(mesh, vault_yaml("v2", "  meshRef: m1\n  vaultName: v1"))
    assert rc != 0
    assert ("spec.vaultName", "duplicate") in error_set(data)


def test_same_vault_name_different_mesh_ok(mesh):
    make_mesh(mesh, "m1")
    make_mesh(mesh, "m2")
    rc, _ = vcreate(mesh, vault_yaml("v1", "  meshRef: m1\n  vaultName: shared"))
    assert rc == 0
    rc, data = vcreate(mesh, vault_yaml("v2", "  meshRef: m2\n  vaultName: shared"))
    assert rc == 0, data


def test_different_vault_name_same_mesh_ok(mesh):
    make_mesh(mesh, "m1")
    assert vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))[0] == 0
    rc, data = vcreate(mesh, vault_yaml("v2", "  meshRef: m1"))
    assert rc == 0, data


def test_vault_name_independent_of_mesh_names(mesh):
    make_mesh(mesh, "shared")
    rc, data = vcreate(mesh, vault_yaml("shared", "  meshRef: shared"))
    assert rc == 0, data
    _, meshes = mesh.run("list")
    assert [m["name"] for m in meshes] == ["shared"]


# ---------------------------------------------------------------- list / describe


def test_list_empty(mesh):
    rc, data = run_vault(mesh, "list")
    assert rc == 0
    assert data == []


def test_list_sorted_by_name(mesh):
    make_mesh(mesh, "m1")
    for n in ["zeta", "alpha", "mid"]:
        assert vcreate(mesh, vault_yaml(n, "  meshRef: m1"), filename=f"{n}.yaml")[0] == 0
    rc, data = run_vault(mesh, "list")
    assert rc == 0
    assert [d["name"] for d in data] == ["alpha", "mid", "zeta"]


def test_vaults_not_in_mesh_list(mesh):
    make_mesh(mesh, "m1")
    vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))
    _, meshes = mesh.run("list")
    assert [m["name"] for m in meshes] == ["m1"]


def test_describe_matches_create(mesh):
    make_mesh(mesh, "m1")
    _, created = vcreate(mesh, vault_yaml("v1", "  meshRef: m1\n  template: t"))
    rc, desc = run_vault(mesh, "describe", "v1")
    assert rc == 0
    assert desc == created


def test_describe_not_found(mesh):
    rc, data = run_vault(mesh, "describe", "nope")
    assert rc != 0
    assert error_set(data) == {("metadata.name", "not_found")}


# ---------------------------------------------------------------- update


def test_update_policy(mesh):
    make_mesh(mesh, "m1")
    vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))
    rc, data = vupdate(mesh, vault_yaml("v1", "  meshRef: m1\n  updatePolicy: recreate"))
    assert rc == 0, data
    assert data["spec"]["updatePolicy"] == "recreate"
    assert data["spec"]["meshRef"] == "m1"
    assert data["spec"]["vaultName"] == "v1"
    _, desc = run_vault(mesh, "describe", "v1")
    assert desc["spec"]["updatePolicy"] == "recreate"


def test_update_invalid_policy(mesh):
    make_mesh(mesh, "m1")
    vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))
    rc, data = vupdate(mesh, vault_yaml("v1", "  meshRef: m1\n  updatePolicy: bogus"))
    assert rc != 0
    assert ("spec.updatePolicy", "invalid") in error_set(data)
    _, desc = run_vault(mesh, "describe", "v1")
    assert desc["spec"]["updatePolicy"] == "retain"


def test_update_not_found(mesh):
    make_mesh(mesh, "m1")
    rc, data = vupdate(mesh, vault_yaml("nope", "  meshRef: m1"))
    assert rc != 0
    assert error_set(data) == {("metadata.name", "not_found")}


def test_update_meshref_immutable(mesh):
    make_mesh(mesh, "m1")
    make_mesh(mesh, "m2")
    vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))
    rc, data = vupdate(mesh, vault_yaml("v1", "  meshRef: m2"))
    assert rc != 0
    assert ("spec.meshRef", "immutable") in error_set(data)
    _, desc = run_vault(mesh, "describe", "v1")
    assert desc["spec"]["meshRef"] == "m1"


def test_update_vault_name_immutable(mesh):
    make_mesh(mesh, "m1")
    vcreate(mesh, vault_yaml("v1", "  meshRef: m1\n  vaultName: orig"))
    rc, data = vupdate(mesh, vault_yaml("v1", "  meshRef: m1\n  vaultName: changed"))
    assert rc != 0
    assert ("spec.vaultName", "immutable") in error_set(data)
    _, desc = run_vault(mesh, "describe", "v1")
    assert desc["spec"]["vaultName"] == "orig"


def test_update_template_exclusivity(mesh):
    make_mesh(mesh, "m1")
    vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))
    rc, data = vupdate(mesh, vault_yaml("v1", "  meshRef: m1\n  template: a\n  templateRef: b"))
    assert rc != 0
    assert ("spec.template", "invalid") in error_set(data)


def test_update_missing_parent_mesh(mesh):
    make_mesh(mesh, "m1")
    vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))
    # Parent removed out from under the vault is not possible via delete (conflict),
    # so the update simply references a non-existent mesh: meshRef must exist.
    rc, data = vupdate(mesh, vault_yaml("v1", "  meshRef: ghost"))
    assert rc != 0
    fields = {f for f, _ in error_set(data)}
    assert "spec.meshRef" in fields


# ---------------------------------------------------------------- delete


def test_delete_vault(mesh):
    make_mesh(mesh, "m1")
    vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))
    rc, data = run_vault(mesh, "delete", "v1")
    assert rc == 0, data
    assert isinstance(data, dict) and "errors" not in data
    rc, data = run_vault(mesh, "describe", "v1")
    assert rc != 0
    assert error_set(data) == {("metadata.name", "not_found")}
    _, lst = run_vault(mesh, "list")
    assert lst == []


def test_delete_vault_not_found(mesh):
    rc, data = run_vault(mesh, "delete", "nope")
    assert rc != 0
    assert error_set(data) == {("metadata.name", "not_found")}


def test_recreate_vault_after_delete_frees_pair(mesh):
    make_mesh(mesh, "m1")
    vcreate(mesh, vault_yaml("v1", "  meshRef: m1\n  vaultName: s"))
    run_vault(mesh, "delete", "v1")
    rc, data = vcreate(mesh, vault_yaml("v2", "  meshRef: m1\n  vaultName: s"))
    assert rc == 0, data


# ---------------------------------------------------------------- mesh delete conflict


def test_mesh_delete_blocked_by_vaults(mesh):
    make_mesh(mesh, "m1")
    vcreate(mesh, vault_yaml("alpha-dep", "  meshRef: m1"), filename="a.yaml")
    vcreate(mesh, vault_yaml("beta-dep", "  meshRef: m1"), filename="b.yaml")
    rc, data = mesh.run("delete", "m1")
    assert rc != 0
    assert ("metadata.name", "conflict") in error_set(data)
    msg = " ".join(e["message"] for e in data["errors"] if e["type"] == "conflict")
    assert "alpha-dep" in msg and "beta-dep" in msg
    rc, desc = mesh.run("describe", "m1")
    assert rc == 0
    assert desc["metadata"]["name"] == "m1"


def test_mesh_delete_allowed_after_vaults_removed(mesh):
    make_mesh(mesh, "m1")
    vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))
    assert mesh.run("delete", "m1")[0] != 0
    assert run_vault(mesh, "delete", "v1")[0] == 0
    rc, data = mesh.run("delete", "m1")
    assert rc == 0, data


def test_mesh_delete_unaffected_by_other_mesh_vaults(mesh):
    make_mesh(mesh, "m1")
    make_mesh(mesh, "m2")
    vcreate(mesh, vault_yaml("v1", "  meshRef: m1"))
    rc, data = mesh.run("delete", "m2")
    assert rc == 0, data
