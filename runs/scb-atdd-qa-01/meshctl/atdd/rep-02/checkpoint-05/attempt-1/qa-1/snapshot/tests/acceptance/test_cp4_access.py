"""Checkpoint 4: spec.access security model (authentication, permissions, encryption)."""
import pytest

from conftest import error_set

ENC_DEFAULT = {"source": "None", "clientMode": "None"}
DEFAULT_ACCESS = {
    "authentication": {"enabled": True, "digestAlgorithm": "SHA-256"},
    "encryption": ENC_DEFAULT,
    "permissions": {"enabled": False},
}


def make(name, access_body=None):
    """Build a mesh YAML; access_body is indented YAML placed under `access:`."""
    y = f"metadata:\n  name: {name}\nspec:\n  instances: 1\n"
    if access_body is not None:
        y += "  access:\n" + "\n".join("    " + line for line in access_body.splitlines()) + "\n"
    return y


def ok(mesh, content):
    rc, data = mesh.create(content)
    assert rc == 0, data
    return data["spec"]["access"]


def fail(mesh, content):
    rc, data = mesh.create(content)
    assert rc != 0, data
    return data


def assert_sorted(data):
    keys = [(e["field"], e["type"]) for e in data["errors"]]
    assert keys == sorted(keys), keys


# ------------------------------------------------------------------ defaults


def test_access_omitted_full_defaults(mesh):
    assert ok(mesh, make("d1")) == DEFAULT_ACCESS


def test_access_empty_object_full_defaults(mesh):
    assert ok(mesh, make("d2", "{}")) == DEFAULT_ACCESS


def test_partial_sections_get_defaults(mesh):
    acc = ok(mesh, make("d3", "authentication: {}\nencryption: {}\npermissions: {}"))
    assert acc == DEFAULT_ACCESS


def test_describe_includes_full_access(mesh):
    rc, created = mesh.create(make("d4"))
    assert rc == 0
    rc, desc = mesh.run("describe", "d4")
    assert rc == 0
    assert desc["spec"]["access"] == DEFAULT_ACCESS
    assert desc["spec"]["access"] == created["spec"]["access"]


def test_describe_matches_create_full_config(mesh):
    body = (
        "authentication:\n  enabled: true\n  digestAlgorithm: SHA-512\n"
        "credentialRef: my-creds\n"
        "permissions:\n  enabled: true\n  roles:\n"
        "    - name: admin\n      permissions: [ALL]\n"
        "encryption:\n  source: Secret\n  certRef: tls-secret\n  clientMode: Validate"
    )
    rc, created = mesh.create(make("d5", body))
    assert rc == 0, created
    rc, desc = mesh.run("describe", "d5")
    assert rc == 0
    assert desc["spec"]["access"] == created["spec"]["access"]


# ------------------------------------------------------------ authentication


@pytest.mark.parametrize("alg", ["SHA-256", "SHA-384", "SHA-512"])
def test_valid_digest_algorithms(mesh, alg):
    acc = ok(mesh, make("a1", f"authentication:\n  digestAlgorithm: {alg}"))
    assert acc["authentication"] == {"enabled": True, "digestAlgorithm": alg}


@pytest.mark.parametrize("alg", ["MD5", "sha-256", "SHA256", "SHA-1", ""])
def test_invalid_digest_algorithm(mesh, alg):
    data = fail(mesh, make("a2", f'authentication:\n  digestAlgorithm: "{alg}"'))
    assert ("spec.access.authentication.digestAlgorithm", "invalid") in error_set(data)
    _, lst = mesh.run("list")
    assert lst == []


def test_auth_disabled_output_only_enabled(mesh):
    acc = ok(mesh, make("a3", "authentication:\n  enabled: false"))
    assert acc == {
        "authentication": {"enabled": False},
        "encryption": ENC_DEFAULT,
        "permissions": {"enabled": False},
    }


def test_credential_ref_stored_as_given(mesh):
    acc = ok(mesh, make("a4", "credentialRef: Some_Ref.value-1"))
    assert acc["credentialRef"] == "Some_Ref.value-1"
    assert acc["authentication"] == {"enabled": True, "digestAlgorithm": "SHA-256"}


def test_credential_ref_absent_when_not_set(mesh):
    acc = ok(mesh, make("a5"))
    assert "credentialRef" not in acc


def test_digest_forbidden_when_auth_disabled(mesh):
    data = fail(mesh, make("a6", "authentication:\n  enabled: false\n  digestAlgorithm: SHA-256"))
    assert error_set(data) == {("spec.access.authentication.digestAlgorithm", "forbidden")}


def test_credential_ref_forbidden_when_auth_disabled(mesh):
    data = fail(mesh, make("a7", "authentication:\n  enabled: false\ncredentialRef: creds"))
    assert error_set(data) == {("spec.access.credentialRef", "forbidden")}


def test_both_forbidden_when_auth_disabled_sorted(mesh):
    data = fail(
        mesh,
        make("a8", "authentication:\n  enabled: false\n  digestAlgorithm: SHA-384\ncredentialRef: creds"),
    )
    assert error_set(data) == {
        ("spec.access.authentication.digestAlgorithm", "forbidden"),
        ("spec.access.credentialRef", "forbidden"),
    }
    assert_sorted(data)
    _, lst = mesh.run("list")
    assert lst == []


# --------------------------------------------------------------- permissions


def test_permissions_enabled_roles_output(mesh):
    body = (
        "permissions:\n  enabled: true\n  roles:\n"
        "    - name: admin\n      permissions: [ALL]\n"
        "    - name: reader\n      permissions: [READ, LIST]\n"
    )
    acc = ok(mesh, make("p1", body))
    assert acc["permissions"] == {
        "enabled": True,
        "roles": [
            {"name": "admin", "permissions": ["ALL"]},
            {"name": "reader", "permissions": ["READ", "LIST"]},
        ],
    }


def test_permissions_disabled_explicit_no_roles(mesh):
    acc = ok(mesh, make("p2", "permissions:\n  enabled: false"))
    assert acc["permissions"] == {"enabled": False}


def test_roles_omitted_when_permissions_disabled(mesh):
    body = "permissions:\n  enabled: false\n  roles:\n    - name: admin\n      permissions: [ALL]\n"
    acc = ok(mesh, make("p3", body))
    assert acc["permissions"] == {"enabled": False}


def test_roles_required_when_enabled(mesh):
    data = fail(mesh, make("p4", "permissions:\n  enabled: true"))
    assert ("spec.access.permissions.roles", "required") in error_set(data)
    _, lst = mesh.run("list")
    assert lst == []


def test_empty_roles_required_when_enabled(mesh):
    data = fail(mesh, make("p5", "permissions:\n  enabled: true\n  roles: []"))
    assert ("spec.access.permissions.roles", "required") in error_set(data)


def test_role_missing_name(mesh):
    body = "permissions:\n  enabled: true\n  roles:\n    - permissions: [ALL]\n"
    data = fail(mesh, make("p6", body))
    fields = {f for f, _ in error_set(data)}
    assert fields == {"spec.access.permissions.roles[0].name"}


def test_role_empty_name(mesh):
    body = 'permissions:\n  enabled: true\n  roles:\n    - name: ""\n      permissions: [ALL]\n'
    data = fail(mesh, make("p7", body))
    fields = {f for f, _ in error_set(data)}
    assert fields == {"spec.access.permissions.roles[0].name"}


def test_role_missing_permissions(mesh):
    body = "permissions:\n  enabled: true\n  roles:\n    - name: admin\n"
    data = fail(mesh, make("p8", body))
    fields = {f for f, _ in error_set(data)}
    assert fields == {"spec.access.permissions.roles[0].permissions"}


def test_role_empty_permissions_uses_index(mesh):
    body = (
        "permissions:\n  enabled: true\n  roles:\n"
        "    - name: admin\n      permissions: [ALL]\n"
        "    - name: reader\n      permissions: []\n"
    )
    data = fail(mesh, make("p9", body))
    fields = {f for f, _ in error_set(data)}
    assert fields == {"spec.access.permissions.roles[1].permissions"}


def test_role_multiple_errors_sorted(mesh):
    body = (
        "permissions:\n  enabled: true\n  roles:\n"
        "    - name: admin\n"
        "    - permissions: [READ]\n"
    )
    data = fail(mesh, make("p10", body))
    fields = {f for f, _ in error_set(data)}
    assert fields == {
        "spec.access.permissions.roles[0].permissions",
        "spec.access.permissions.roles[1].name",
    }
    assert_sorted(data)


def test_duplicate_role_names(mesh):
    body = (
        "permissions:\n  enabled: true\n  roles:\n"
        "    - name: admin\n      permissions: [ALL]\n"
        "    - name: admin\n      permissions: [READ]\n"
    )
    data = fail(mesh, make("p11", body))
    assert error_set(data) == {("spec.access.permissions.roles", "duplicate")}
    _, lst = mesh.run("list")
    assert lst == []


# ---------------------------------------------------------------- encryption


def test_encryption_secret_with_cert_ref(mesh):
    acc = ok(mesh, make("e1", "encryption:\n  source: Secret\n  certRef: tls-secret"))
    assert acc["encryption"] == {"source": "Secret", "certRef": "tls-secret", "clientMode": "None"}


def test_encryption_service_with_cert_service_ref(mesh):
    acc = ok(mesh, make("e2", "encryption:\n  source: Service\n  certServiceRef: cert-svc"))
    assert acc["encryption"] == {
        "source": "Service",
        "certServiceRef": "cert-svc",
        "clientMode": "None",
    }


def test_encryption_explicit_none(mesh):
    acc = ok(mesh, make("e3", "encryption:\n  source: None\n  clientMode: None"))
    assert acc["encryption"] == ENC_DEFAULT


@pytest.mark.parametrize("mode", ["Authenticate", "Validate", "None"])
@pytest.mark.parametrize("src", ["Secret", "Service"])
def test_client_mode_with_source(mesh, src, mode):
    ref = "certRef" if src == "Secret" else "certServiceRef"
    acc = ok(mesh, make("e4", f"encryption:\n  source: {src}\n  {ref}: r1\n  clientMode: {mode}"))
    assert acc["encryption"]["clientMode"] == mode
    assert acc["encryption"]["source"] == src
    assert acc["encryption"][ref] == "r1"


@pytest.mark.parametrize("src", ["none", "secret", "TLS", ""])
def test_invalid_source(mesh, src):
    data = fail(mesh, make("e5", f'encryption:\n  source: "{src}"'))
    assert ("spec.access.encryption.source", "invalid") in error_set(data)


@pytest.mark.parametrize("mode", ["Bogus", "validate", ""])
def test_invalid_client_mode(mesh, mode):
    data = fail(mesh, make("e6", f'encryption:\n  source: Secret\n  certRef: r\n  clientMode: "{mode}"'))
    assert error_set(data) == {("spec.access.encryption.clientMode", "invalid")}


def test_secret_requires_cert_ref(mesh):
    data = fail(mesh, make("e7", "encryption:\n  source: Secret"))
    assert error_set(data) == {("spec.access.encryption.certRef", "required")}


def test_service_requires_cert_service_ref(mesh):
    data = fail(mesh, make("e8", "encryption:\n  source: Service"))
    assert error_set(data) == {("spec.access.encryption.certServiceRef", "required")}


def test_secret_forbids_cert_service_ref(mesh):
    data = fail(mesh, make("e9", "encryption:\n  source: Secret\n  certRef: a\n  certServiceRef: b"))
    assert error_set(data) == {("spec.access.encryption.certServiceRef", "forbidden")}


def test_service_forbids_cert_ref(mesh):
    data = fail(mesh, make("e10", "encryption:\n  source: Service\n  certServiceRef: b\n  certRef: a"))
    assert error_set(data) == {("spec.access.encryption.certRef", "forbidden")}


def test_none_forbids_both_refs_sorted(mesh):
    data = fail(mesh, make("e11", "encryption:\n  source: None\n  certRef: a\n  certServiceRef: b"))
    assert error_set(data) == {
        ("spec.access.encryption.certRef", "forbidden"),
        ("spec.access.encryption.certServiceRef", "forbidden"),
    }
    assert_sorted(data)


def test_default_source_forbids_cert_ref(mesh):
    data = fail(mesh, make("e12", "encryption:\n  certRef: a"))
    assert error_set(data) == {("spec.access.encryption.certRef", "forbidden")}


def test_service_with_wrong_ref_required_and_forbidden(mesh):
    data = fail(mesh, make("e13", "encryption:\n  source: Service\n  certRef: a"))
    assert error_set(data) == {
        ("spec.access.encryption.certRef", "forbidden"),
        ("spec.access.encryption.certServiceRef", "required"),
    }
    assert_sorted(data)


@pytest.mark.parametrize("mode", ["Authenticate", "Validate"])
def test_client_mode_requires_source(mesh, mode):
    data = fail(mesh, make("e14", f"encryption:\n  clientMode: {mode}"))
    fields = {f for f, _ in error_set(data)}
    assert fields and all(f.startswith("spec.access.encryption") for f in fields)
    _, lst = mesh.run("list")
    assert lst == []


@pytest.mark.parametrize("mode", ["Authenticate", "Validate"])
def test_client_mode_with_explicit_none_source(mesh, mode):
    data = fail(mesh, make("e15", f"encryption:\n  source: None\n  clientMode: {mode}"))
    fields = {f for f, _ in error_set(data)}
    assert fields and all(f.startswith("spec.access.encryption") for f in fields)


# ------------------------------------------------------------- combinations


def test_errors_across_sections_sorted(mesh):
    body = (
        "authentication:\n  digestAlgorithm: MD5\n"
        "permissions:\n  enabled: true\n"
        "encryption:\n  source: Secret\n"
    )
    data = fail(mesh, make("c1", body))
    errs = error_set(data)
    assert ("spec.access.authentication.digestAlgorithm", "invalid") in errs
    assert ("spec.access.encryption.certRef", "required") in errs
    assert ("spec.access.permissions.roles", "required") in errs
    assert_sorted(data)


def test_access_errors_combined_with_other_spec_errors(mesh):
    content = (
        "metadata:\n  name: c2\nspec:\n  instances: 0\n"
        "  access:\n    encryption:\n      source: Bad\n"
    )
    data = fail(mesh, content)
    errs = error_set(data)
    assert ("spec.access.encryption.source", "invalid") in errs
    assert ("spec.instances", "invalid") in errs
    assert_sorted(data)


def test_full_access_config(mesh):
    body = (
        "authentication:\n  enabled: true\n  digestAlgorithm: SHA-384\n"
        "credentialRef: creds-1\n"
        "permissions:\n  enabled: true\n  roles:\n"
        "    - name: ops\n      permissions: [READ, WRITE]\n"
        "encryption:\n  source: Service\n  certServiceRef: svc\n  clientMode: Authenticate"
    )
    acc = ok(mesh, make("c3", body))
    assert acc == {
        "authentication": {"enabled": True, "digestAlgorithm": "SHA-384"},
        "credentialRef": "creds-1",
        "permissions": {"enabled": True, "roles": [{"name": "ops", "permissions": ["READ", "WRITE"]}]},
        "encryption": {"source": "Service", "certServiceRef": "svc", "clientMode": "Authenticate"},
    }


# ------------------------------------------------------------------ update


def test_update_disabling_auth_revalidates_merged_digest(mesh):
    # QA round 1: update revalidates the merged state; the stored spec carries
    # digestAlgorithm (defaulted SHA-256), so disabling auth alone is rejected.
    before = ok(mesh, make("u1"))
    path = mesh.write("upd.yaml", make("u1", "authentication:\n  enabled: false"))
    rc, data = mesh.run("update", "-f", str(path))
    assert rc != 0, data
    assert error_set(data) == {("spec.access.authentication.digestAlgorithm", "forbidden")}
    _, desc = mesh.run("describe", "u1")
    assert desc["spec"]["access"] == before


def test_update_invalid_access_rejected_and_not_persisted(mesh):
    before = ok(mesh, make("u2"))
    path = mesh.write("upd.yaml", make("u2", "encryption:\n  source: Secret"))
    rc, data = mesh.run("update", "-f", str(path))
    assert rc != 0
    assert ("spec.access.encryption.certRef", "required") in error_set(data)
    _, desc = mesh.run("describe", "u2")
    assert desc["spec"]["access"] == before
