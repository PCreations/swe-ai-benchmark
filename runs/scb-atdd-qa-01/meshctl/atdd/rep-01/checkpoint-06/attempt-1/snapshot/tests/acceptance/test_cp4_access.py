"""Acceptance tests for checkpoint 4: spec.access security model
(authentication, permissions, encryption)."""
import pytest

from conftest import assert_ok, get_errors, has_error


def access_doc(access_yaml, name="sec-mesh"):
    body = "\n".join("    " + line for line in access_yaml.strip("\n").splitlines())
    return f"metadata:\n  name: {name}\nspec:\n  access:\n{body}\n"


def create_ok(mesh, doc):
    res = mesh.create(doc)
    assert res.returncode == 0, res
    return assert_ok(res)


def create_fail(mesh, doc):
    res = mesh.create(doc)
    assert res.returncode != 0, res
    return get_errors(res)


def assert_rejected(mesh, doc, field, type_):
    errors = create_fail(mesh, doc)
    assert has_error(errors, field, type_), errors
    return errors


def assert_not_stored(mesh, name="sec-mesh"):
    assert mesh.describe(name).returncode != 0


# ------------------------------------------------------------------ defaults

DEFAULT_ACCESS = {
    "authentication": {"enabled": True, "digestAlgorithm": "SHA-256"},
    "encryption": {"source": "None", "clientMode": "None"},
    "permissions": {"enabled": False},
}


def test_access_omitted_gets_full_defaults(mesh):
    out = create_ok(mesh, "metadata:\n  name: sec-mesh\n")
    assert out["spec"]["access"] == DEFAULT_ACCESS


def test_access_empty_object_gets_full_defaults(mesh):
    out = create_ok(mesh, "metadata:\n  name: sec-mesh\nspec:\n  access: {}\n")
    assert out["spec"]["access"] == DEFAULT_ACCESS


def test_describe_includes_access_defaults(mesh):
    created = create_ok(mesh, "metadata:\n  name: sec-mesh\n")
    res = mesh.describe("sec-mesh")
    assert res.returncode == 0, res
    described = assert_ok(res)
    assert described["spec"]["access"] == DEFAULT_ACCESS
    assert described["spec"]["access"] == created["spec"]["access"]


def test_partial_access_fills_remaining_defaults(mesh):
    out = create_ok(mesh, access_doc("encryption:\n  source: Secret\n  certRef: my-cert"))
    access = out["spec"]["access"]
    assert access["authentication"] == {"enabled": True, "digestAlgorithm": "SHA-256"}
    assert access["permissions"] == {"enabled": False}
    assert access["encryption"] == {"source": "Secret", "certRef": "my-cert",
                                    "clientMode": "None"}


# ------------------------------------------------------------------ authentication

@pytest.mark.parametrize("algo", ["SHA-256", "SHA-384", "SHA-512"])
def test_digest_algorithm_valid(mesh, algo):
    out = create_ok(mesh, access_doc(f"authentication:\n  digestAlgorithm: {algo}"))
    assert out["spec"]["access"]["authentication"] == {"enabled": True,
                                                       "digestAlgorithm": algo}


@pytest.mark.parametrize("algo", ['"MD5"', '"sha-256"', '"SHA256"', '"SHA-1"', '""', "256"])
def test_digest_algorithm_invalid(mesh, algo):
    assert_rejected(mesh, access_doc(f"authentication:\n  digestAlgorithm: {algo}"),
                    "spec.access.authentication.digestAlgorithm", "invalid")
    assert_not_stored(mesh)


def test_explicit_auth_enabled_with_algorithm(mesh):
    out = create_ok(mesh, access_doc(
        "authentication:\n  enabled: true\n  digestAlgorithm: SHA-512"))
    assert out["spec"]["access"]["authentication"] == {"enabled": True,
                                                       "digestAlgorithm": "SHA-512"}


def test_auth_disabled_contains_only_enabled(mesh):
    out = create_ok(mesh, access_doc("authentication:\n  enabled: false"))
    access = out["spec"]["access"]
    assert access["authentication"] == {"enabled": False}
    assert "credentialRef" not in access
    described = assert_ok(mesh.describe("sec-mesh"))
    assert described["spec"]["access"]["authentication"] == {"enabled": False}


def test_auth_disabled_still_has_other_defaults(mesh):
    out = create_ok(mesh, access_doc("authentication:\n  enabled: false"))
    access = out["spec"]["access"]
    assert access["encryption"] == {"source": "None", "clientMode": "None"}
    assert access["permissions"] == {"enabled": False}


def test_auth_disabled_with_digest_algorithm_forbidden(mesh):
    errors = assert_rejected(
        mesh,
        access_doc("authentication:\n  enabled: false\n  digestAlgorithm: SHA-256"),
        "spec.access.authentication.digestAlgorithm", "forbidden")
    assert not has_error(errors, "spec.access.authentication.digestAlgorithm", "invalid")
    assert_not_stored(mesh)


def test_auth_disabled_with_credential_ref_forbidden(mesh):
    assert_rejected(
        mesh,
        access_doc("authentication:\n  enabled: false\ncredentialRef: my-creds"),
        "spec.access.credentialRef", "forbidden")
    assert_not_stored(mesh)


def test_auth_disabled_with_both_forbidden(mesh):
    errors = create_fail(mesh, access_doc(
        "authentication:\n  enabled: false\n  digestAlgorithm: SHA-384\n"
        "credentialRef: my-creds"))
    assert has_error(errors, "spec.access.authentication.digestAlgorithm", "forbidden"), errors
    assert has_error(errors, "spec.access.credentialRef", "forbidden"), errors


def test_credential_ref_stored_as_given(mesh):
    out = create_ok(mesh, access_doc("credentialRef: My_Creds.Secret-1"))
    access = out["spec"]["access"]
    assert access["credentialRef"] == "My_Creds.Secret-1"
    assert access["authentication"] == {"enabled": True, "digestAlgorithm": "SHA-256"}
    described = assert_ok(mesh.describe("sec-mesh"))
    assert described["spec"]["access"]["credentialRef"] == "My_Creds.Secret-1"


def test_credential_ref_absent_when_not_set(mesh):
    out = create_ok(mesh, "metadata:\n  name: sec-mesh\n")
    assert "credentialRef" not in out["spec"]["access"]


# ------------------------------------------------------------------ permissions

def test_permissions_disabled_by_default_has_no_roles(mesh):
    out = create_ok(mesh, "metadata:\n  name: sec-mesh\n")
    assert out["spec"]["access"]["permissions"] == {"enabled": False}


def test_permissions_enabled_with_roles(mesh):
    out = create_ok(mesh, access_doc(
        "permissions:\n"
        "  enabled: true\n"
        "  roles:\n"
        "    - name: admin\n"
        "      permissions: [ALL]\n"
        "    - name: reader\n"
        "      permissions: [READ, LIST]\n"))
    perms = out["spec"]["access"]["permissions"]
    assert perms["enabled"] is True
    assert perms["roles"] == [
        {"name": "admin", "permissions": ["ALL"]},
        {"name": "reader", "permissions": ["READ", "LIST"]},
    ]
    described = assert_ok(mesh.describe("sec-mesh"))
    assert described["spec"]["access"]["permissions"] == perms


def test_permissions_enabled_without_roles_required(mesh):
    assert_rejected(mesh, access_doc("permissions:\n  enabled: true"),
                    "spec.access.permissions.roles", "required")
    assert_not_stored(mesh)


def test_permissions_enabled_with_empty_roles_required(mesh):
    assert_rejected(mesh, access_doc("permissions:\n  enabled: true\n  roles: []"),
                    "spec.access.permissions.roles", "required")


def test_permissions_enabled_with_null_roles_required(mesh):
    assert_rejected(mesh, access_doc("permissions:\n  enabled: true\n  roles: null"),
                    "spec.access.permissions.roles", "required")


@pytest.mark.parametrize("role", [
    "permissions: [READ]",
    'name: ""\n      permissions: [READ]',
    "name: null\n      permissions: [READ]",
])
def test_role_missing_or_empty_name(mesh, role):
    doc = access_doc(
        "permissions:\n"
        "  enabled: true\n"
        "  roles:\n"
        "    - name: ok-role\n"
        "      permissions: [READ]\n"
        f"    - {role}\n")
    errors = create_fail(mesh, doc)
    fields = [e["field"] for e in errors]
    assert "spec.access.permissions.roles[1].name" in fields, errors
    assert "spec.access.permissions.roles[0].name" not in fields, errors
    assert_not_stored(mesh)


@pytest.mark.parametrize("role", [
    "name: writer",
    "name: writer\n      permissions: []",
    "name: writer\n      permissions: null",
])
def test_role_missing_or_empty_permissions(mesh, role):
    doc = access_doc(
        "permissions:\n"
        "  enabled: true\n"
        "  roles:\n"
        f"    - {role}\n")
    errors = create_fail(mesh, doc)
    fields = [e["field"] for e in errors]
    assert "spec.access.permissions.roles[0].permissions" in fields, errors
    assert_not_stored(mesh)


def test_role_missing_name_and_permissions_reports_both(mesh):
    doc = access_doc(
        "permissions:\n"
        "  enabled: true\n"
        "  roles:\n"
        "    - name: a\n"
        "      permissions: [X]\n"
        "    - name: b\n"
        "      permissions: [Y]\n"
        "    - {}\n")
    errors = create_fail(mesh, doc)
    fields = [e["field"] for e in errors]
    assert "spec.access.permissions.roles[2].name" in fields, errors
    assert "spec.access.permissions.roles[2].permissions" in fields, errors


def test_duplicate_role_names(mesh):
    doc = access_doc(
        "permissions:\n"
        "  enabled: true\n"
        "  roles:\n"
        "    - name: admin\n"
        "      permissions: [ALL]\n"
        "    - name: admin\n"
        "      permissions: [READ]\n")
    assert_rejected(mesh, doc, "spec.access.permissions.roles", "duplicate")
    assert_not_stored(mesh)


def test_distinct_role_names_not_duplicate(mesh):
    doc = access_doc(
        "permissions:\n"
        "  enabled: true\n"
        "  roles:\n"
        "    - name: admin\n"
        "      permissions: [ALL]\n"
        "    - name: Admin\n"
        "      permissions: [ALL]\n")
    out = create_ok(mesh, doc)
    assert [r["name"] for r in out["spec"]["access"]["permissions"]["roles"]] == [
        "admin", "Admin"]


def test_permissions_explicitly_disabled(mesh):
    out = create_ok(mesh, access_doc("permissions:\n  enabled: false"))
    assert out["spec"]["access"]["permissions"] == {"enabled": False}


def test_roles_not_output_when_permissions_disabled(mesh):
    out = create_ok(mesh, access_doc(
        "permissions:\n"
        "  enabled: false\n"
        "  roles:\n"
        "    - name: admin\n"
        "      permissions: [ALL]\n"))
    assert "roles" not in out["spec"]["access"]["permissions"]
    described = assert_ok(mesh.describe("sec-mesh"))
    assert "roles" not in described["spec"]["access"]["permissions"]


# ------------------------------------------------------------------ encryption

def test_encryption_source_none_explicit(mesh):
    out = create_ok(mesh, access_doc("encryption:\n  source: None"))
    assert out["spec"]["access"]["encryption"] == {"source": "None", "clientMode": "None"}


def test_encryption_secret_with_cert_ref(mesh):
    out = create_ok(mesh, access_doc("encryption:\n  source: Secret\n  certRef: tls-cert"))
    enc = out["spec"]["access"]["encryption"]
    assert enc == {"source": "Secret", "certRef": "tls-cert", "clientMode": "None"}
    described = assert_ok(mesh.describe("sec-mesh"))
    assert described["spec"]["access"]["encryption"] == enc


def test_encryption_service_with_cert_service_ref(mesh):
    out = create_ok(mesh, access_doc(
        "encryption:\n  source: Service\n  certServiceRef: cert-svc"))
    enc = out["spec"]["access"]["encryption"]
    assert enc == {"source": "Service", "certServiceRef": "cert-svc", "clientMode": "None"}


@pytest.mark.parametrize("value", ['"none"', '"secret"', '"Vault"', '""', "1"])
def test_encryption_source_invalid(mesh, value):
    assert_rejected(mesh, access_doc(f"encryption:\n  source: {value}"),
                    "spec.access.encryption.source", "invalid")
    assert_not_stored(mesh)


def test_encryption_secret_without_cert_ref_required(mesh):
    assert_rejected(mesh, access_doc("encryption:\n  source: Secret"),
                    "spec.access.encryption.certRef", "required")
    assert_not_stored(mesh)


def test_encryption_service_without_cert_service_ref_required(mesh):
    assert_rejected(mesh, access_doc("encryption:\n  source: Service"),
                    "spec.access.encryption.certServiceRef", "required")
    assert_not_stored(mesh)


def test_encryption_secret_with_cert_service_ref_forbidden(mesh):
    errors = assert_rejected(
        mesh,
        access_doc("encryption:\n  source: Secret\n  certRef: c\n  certServiceRef: s"),
        "spec.access.encryption.certServiceRef", "forbidden")
    assert not any(e["field"] == "spec.access.encryption.certRef" for e in errors), errors


def test_encryption_service_with_cert_ref_forbidden(mesh):
    errors = assert_rejected(
        mesh,
        access_doc("encryption:\n  source: Service\n  certServiceRef: s\n  certRef: c"),
        "spec.access.encryption.certRef", "forbidden")
    assert not any(e["field"] == "spec.access.encryption.certServiceRef"
                   for e in errors), errors


@pytest.mark.parametrize("extra,field", [
    ("certRef: c", "spec.access.encryption.certRef"),
    ("certServiceRef: s", "spec.access.encryption.certServiceRef"),
])
def test_encryption_none_with_refs_forbidden(mesh, extra, field):
    assert_rejected(mesh, access_doc(f"encryption:\n  source: None\n  {extra}"),
                    field, "forbidden")


@pytest.mark.parametrize("extra,field", [
    ("certRef: c", "spec.access.encryption.certRef"),
    ("certServiceRef: s", "spec.access.encryption.certServiceRef"),
])
def test_encryption_default_source_with_refs_forbidden(mesh, extra, field):
    assert_rejected(mesh, access_doc(f"encryption:\n  {extra}"), field, "forbidden")


def test_encryption_none_with_both_refs_forbidden(mesh):
    errors = create_fail(mesh, access_doc(
        "encryption:\n  source: None\n  certRef: c\n  certServiceRef: s"))
    assert has_error(errors, "spec.access.encryption.certRef", "forbidden"), errors
    assert has_error(errors, "spec.access.encryption.certServiceRef", "forbidden"), errors


@pytest.mark.parametrize("mode", ["None", "Authenticate", "Validate"])
@pytest.mark.parametrize("src", [
    "source: Secret\n  certRef: c",
    "source: Service\n  certServiceRef: s",
])
def test_client_mode_valid_with_real_source(mesh, src, mode):
    out = create_ok(mesh, access_doc(f"encryption:\n  {src}\n  clientMode: {mode}"))
    assert out["spec"]["access"]["encryption"]["clientMode"] == mode


def test_client_mode_none_with_source_none(mesh):
    out = create_ok(mesh, access_doc("encryption:\n  source: None\n  clientMode: None"))
    assert out["spec"]["access"]["encryption"] == {"source": "None", "clientMode": "None"}


@pytest.mark.parametrize("mode", ["Authenticate", "Validate"])
def test_client_mode_requires_source_other_than_none(mesh, mode):
    errors = create_fail(mesh, access_doc(f"encryption:\n  source: None\n  clientMode: {mode}"))
    assert any(e["field"].startswith("spec.access.encryption") and e["type"] == "invalid"
               for e in errors), errors
    assert_not_stored(mesh)


@pytest.mark.parametrize("mode", ["Authenticate", "Validate"])
def test_client_mode_with_default_source_invalid(mesh, mode):
    errors = create_fail(mesh, access_doc(f"encryption:\n  clientMode: {mode}"))
    assert any(e["field"].startswith("spec.access.encryption") and e["type"] == "invalid"
               for e in errors), errors


@pytest.mark.parametrize("mode", ['"none"', '"Require"', '"validate"', '""', "1"])
def test_client_mode_invalid_value(mesh, mode):
    assert_rejected(mesh, access_doc(
        f"encryption:\n  source: Secret\n  certRef: c\n  clientMode: {mode}"),
        "spec.access.encryption.clientMode", "invalid")
    assert_not_stored(mesh)


# ------------------------------------------------------------------ combined / errors

def test_full_access_configuration(mesh):
    out = create_ok(mesh, access_doc(
        "authentication:\n"
        "  enabled: true\n"
        "  digestAlgorithm: SHA-384\n"
        "credentialRef: creds\n"
        "permissions:\n"
        "  enabled: true\n"
        "  roles:\n"
        "    - name: ops\n"
        "      permissions: [READ, WRITE]\n"
        "encryption:\n"
        "  source: Service\n"
        "  certServiceRef: svc\n"
        "  clientMode: Validate\n"))
    assert out["spec"]["access"] == {
        "authentication": {"enabled": True, "digestAlgorithm": "SHA-384"},
        "credentialRef": "creds",
        "permissions": {"enabled": True,
                        "roles": [{"name": "ops", "permissions": ["READ", "WRITE"]}]},
        "encryption": {"source": "Service", "certServiceRef": "svc",
                       "clientMode": "Validate"},
    }
    described = assert_ok(mesh.describe("sec-mesh"))
    assert described["spec"]["access"] == out["spec"]["access"]


def test_access_errors_sorted_by_field_then_type(mesh):
    errors = create_fail(mesh, access_doc(
        "authentication:\n"
        "  enabled: false\n"
        "  digestAlgorithm: SHA-256\n"
        "credentialRef: creds\n"
        "permissions:\n"
        "  enabled: true\n"
        "encryption:\n"
        "  source: Secret\n"
        "  certServiceRef: s\n"))
    for field, type_ in [
        ("spec.access.authentication.digestAlgorithm", "forbidden"),
        ("spec.access.credentialRef", "forbidden"),
        ("spec.access.permissions.roles", "required"),
        ("spec.access.encryption.certRef", "required"),
        ("spec.access.encryption.certServiceRef", "forbidden"),
    ]:
        assert has_error(errors, field, type_), errors
    keys = [(e["field"], e["type"]) for e in errors]
    assert keys == sorted(keys), errors


def test_access_errors_sorted_with_other_spec_errors(mesh):
    doc = ("metadata:\n  name: sec-mesh\nspec:\n  instances: 0\n  access:\n"
           "    encryption:\n      source: Bogus\n"
           "    authentication:\n      digestAlgorithm: MD5\n")
    errors = create_fail(mesh, doc)
    assert has_error(errors, "spec.instances", "invalid"), errors
    assert has_error(errors, "spec.access.encryption.source", "invalid"), errors
    assert has_error(errors, "spec.access.authentication.digestAlgorithm", "invalid"), errors
    keys = [(e["field"], e["type"]) for e in errors]
    assert keys == sorted(keys), errors


# ------------------------------------------------------------------ update

def test_update_disabling_auth_drops_defaulted_algorithm(mesh):
    # QA round 1: this test previously created the mesh with a credentialRef
    # and expected the update to silently drop it. QA requires updates to
    # revalidate the merged state, so a stored credentialRef must be rejected
    # (see test_qa1_access_update.py). Only the defaulted digestAlgorithm,
    # never set by the user, is dropped when authentication is disabled.
    create_ok(mesh, "metadata:\n  name: sec-mesh\n")
    res = mesh.update(access_doc("authentication:\n  enabled: false"))
    assert res.returncode == 0, res
    access = assert_ok(res)["spec"]["access"]
    assert access["authentication"] == {"enabled": False}
    assert "credentialRef" not in access


def test_update_disabling_auth_with_explicit_algorithm_forbidden(mesh):
    create_ok(mesh, "metadata:\n  name: sec-mesh\n")
    res = mesh.update(access_doc(
        "authentication:\n  enabled: false\n  digestAlgorithm: SHA-512"))
    assert res.returncode != 0, res
    assert has_error(get_errors(res), "spec.access.authentication.digestAlgorithm",
                     "forbidden")


def test_update_invalid_access_rejected_and_state_kept(mesh):
    created = create_ok(mesh, "metadata:\n  name: sec-mesh\n")
    res = mesh.update(access_doc("encryption:\n  source: Secret"))
    assert res.returncode != 0, res
    assert has_error(get_errors(res), "spec.access.encryption.certRef", "required")
    assert assert_ok(mesh.describe("sec-mesh"))["spec"]["access"] == created["spec"]["access"]
