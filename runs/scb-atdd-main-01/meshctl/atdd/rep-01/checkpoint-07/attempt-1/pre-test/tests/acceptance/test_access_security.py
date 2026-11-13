"""Acceptance tests for spec.access: authentication, permissions and encryption."""

import pytest

from conftest import error_pairs

AUTH = "spec.access.authentication"
ROLES = "spec.access.permissions.roles"
ENC = "spec.access.encryption"

DEFAULT_ENCRYPTION = {"source": "None", "clientMode": "None"}
DEFAULT_PERMISSIONS = {"enabled": False}
DEFAULT_ACCESS = {
    "authentication": {"enabled": True, "digestAlgorithm": "SHA-256"},
    "encryption": DEFAULT_ENCRYPTION,
    "permissions": DEFAULT_PERMISSIONS,
}


def access_doc(access_yaml: str, name: str = "sec-mesh") -> str:
    body = "\n".join("    " + line for line in access_yaml.strip("\n").splitlines())
    return f"metadata:\n  name: {name}\nspec:\n  access:\n{body}\n"


def rejected(mesh, content):
    code, data = mesh.create(content)
    assert code != 0, data
    pairs = error_pairs(data)
    _, listed = mesh.run("list")
    assert listed == []
    return data, pairs


def accepted(mesh, content, name="sec-mesh"):
    code, data = mesh.create(content)
    assert code == 0, data
    assert "errors" not in data, data
    assert data["status"]["state"] == "Running"
    _, described = mesh.run("describe", name)
    assert described["spec"]["access"] == data["spec"]["access"]
    return data["spec"]["access"]


def fields(data):
    return {e["field"] for e in data["errors"]}


# --- defaults --------------------------------------------------------------


def test_access_omitted_full_defaults(mesh):
    code, data = mesh.create("metadata:\n  name: dflt\n")
    assert code == 0, data
    assert data["spec"]["access"] == DEFAULT_ACCESS
    _, described = mesh.run("describe", "dflt")
    assert described["spec"]["access"] == DEFAULT_ACCESS


def test_access_empty_object_full_defaults(mesh):
    access = accepted(mesh, "metadata:\n  name: sec-mesh\nspec:\n  access: {}\n")
    assert access == DEFAULT_ACCESS


def test_authentication_enabled_only_gets_default_digest(mesh):
    access = accepted(mesh, access_doc("authentication:\n  enabled: true"))
    assert access == DEFAULT_ACCESS


def test_authentication_disabled_output_only_enabled(mesh):
    access = accepted(mesh, access_doc("authentication:\n  enabled: false"))
    assert access == {
        "authentication": {"enabled": False},
        "encryption": DEFAULT_ENCRYPTION,
        "permissions": DEFAULT_PERMISSIONS,
    }


# --- authentication --------------------------------------------------------


@pytest.mark.parametrize("algo", ["SHA-256", "SHA-384", "SHA-512"])
def test_digest_algorithm_valid(mesh, algo):
    access = accepted(mesh, access_doc(f"authentication:\n  digestAlgorithm: {algo}"))
    assert access["authentication"] == {"enabled": True, "digestAlgorithm": algo}


@pytest.mark.parametrize("algo", ['"MD5"', '"sha-256"', '"SHA256"', '"SHA-1"', '""', "256"])
def test_digest_algorithm_invalid(mesh, algo):
    _, pairs = rejected(mesh, access_doc(f"authentication:\n  digestAlgorithm: {algo}"))
    assert (f"{AUTH}.digestAlgorithm", "invalid") in pairs, pairs


@pytest.mark.parametrize("algo", ["SHA-256", "SHA-512"])
def test_digest_algorithm_forbidden_when_auth_disabled(mesh, algo):
    _, pairs = rejected(
        mesh, access_doc(f"authentication:\n  enabled: false\n  digestAlgorithm: {algo}")
    )
    assert (f"{AUTH}.digestAlgorithm", "forbidden") in pairs, pairs


def test_credential_ref_stored_as_given(mesh):
    access = accepted(mesh, access_doc('credentialRef: "my-Secret_ref.1"'))
    assert access["credentialRef"] == "my-Secret_ref.1"
    assert access["authentication"] == {"enabled": True, "digestAlgorithm": "SHA-256"}


def test_credential_ref_absent_when_not_set(mesh):
    access = accepted(mesh, access_doc("authentication:\n  digestAlgorithm: SHA-384"))
    assert "credentialRef" not in access


def test_credential_ref_forbidden_when_auth_disabled(mesh):
    _, pairs = rejected(
        mesh, access_doc("authentication:\n  enabled: false\ncredentialRef: creds")
    )
    assert ("spec.access.credentialRef", "forbidden") in pairs, pairs


def test_auth_disabled_both_forbidden_reported_together(mesh):
    _, pairs = rejected(
        mesh,
        access_doc(
            "authentication:\n  enabled: false\n  digestAlgorithm: SHA-384\ncredentialRef: creds"
        ),
    )
    assert (f"{AUTH}.digestAlgorithm", "forbidden") in pairs, pairs
    assert ("spec.access.credentialRef", "forbidden") in pairs, pairs


# --- permissions -----------------------------------------------------------


def test_permissions_enabled_with_roles_preserved(mesh):
    access = accepted(
        mesh,
        access_doc(
            """
permissions:
  enabled: true
  roles:
    - name: admin
      permissions: [read, write, admin]
    - name: reader
      permissions: [read]
"""
        ),
    )
    assert access["permissions"]["enabled"] is True
    assert access["permissions"]["roles"] == [
        {"name": "admin", "permissions": ["read", "write", "admin"]},
        {"name": "reader", "permissions": ["read"]},
    ]
    assert access["authentication"] == {"enabled": True, "digestAlgorithm": "SHA-256"}
    assert access["encryption"] == DEFAULT_ENCRYPTION


def test_permissions_explicitly_disabled(mesh):
    access = accepted(mesh, access_doc("permissions:\n  enabled: false"))
    assert access["permissions"] == {"enabled": False}


def test_roles_omitted_from_output_when_permissions_disabled(mesh):
    access = accepted(
        mesh,
        access_doc(
            "permissions:\n  enabled: false\n  roles:\n    - name: admin\n      permissions: [all]"
        ),
    )
    assert "roles" not in access["permissions"]
    assert access["permissions"]["enabled"] is False


@pytest.mark.parametrize(
    "perm_yaml",
    [
        "permissions:\n  enabled: true",
        "permissions:\n  enabled: true\n  roles: []",
        "permissions:\n  enabled: true\n  roles: null",
    ],
    ids=["missing", "empty", "null"],
)
def test_roles_required_when_enabled(mesh, perm_yaml):
    _, pairs = rejected(mesh, access_doc(perm_yaml))
    assert (ROLES, "required") in pairs, pairs


@pytest.mark.parametrize(
    "role_yaml",
    [
        "- permissions: [read]",
        '- name: ""\n  permissions: [read]',
        "- name:\n  permissions: [read]",
    ],
    ids=["missing", "empty", "null"],
)
def test_role_name_required(mesh, role_yaml):
    role = "\n".join("    " + line for line in role_yaml.splitlines())
    data, _ = rejected(mesh, access_doc(f"permissions:\n  enabled: true\n  roles:\n{role}"))
    assert f"{ROLES}[0].name" in fields(data), data


@pytest.mark.parametrize(
    "role_yaml",
    [
        "- name: admin",
        "- name: admin\n  permissions: []",
        "- name: admin\n  permissions:",
    ],
    ids=["missing", "empty", "null"],
)
def test_role_permissions_required(mesh, role_yaml):
    role = "\n".join("    " + line for line in role_yaml.splitlines())
    data, _ = rejected(mesh, access_doc(f"permissions:\n  enabled: true\n  roles:\n{role}"))
    assert f"{ROLES}[0].permissions" in fields(data), data


def test_role_errors_use_index_of_offending_role(mesh):
    data, _ = rejected(
        mesh,
        access_doc(
            """
permissions:
  enabled: true
  roles:
    - name: ok
      permissions: [read]
    - permissions: [read]
    - name: second
      permissions: []
"""
        ),
    )
    f = fields(data)
    assert f"{ROLES}[1].name" in f, data
    assert f"{ROLES}[2].permissions" in f, data
    assert f"{ROLES}[0].name" not in f, data
    assert f"{ROLES}[0].permissions" not in f, data
    assert f"{ROLES}[1].permissions" not in f, data
    assert f"{ROLES}[2].name" not in f, data


def test_duplicate_role_names(mesh):
    _, pairs = rejected(
        mesh,
        access_doc(
            """
permissions:
  enabled: true
  roles:
    - name: admin
      permissions: [read]
    - name: reader
      permissions: [read]
    - name: admin
      permissions: [write]
"""
        ),
    )
    assert (ROLES, "duplicate") in pairs, pairs


# --- encryption ------------------------------------------------------------


@pytest.mark.parametrize("value", ['"Foo"', '"none"', '"secret"', '"SERVICE"', '""'])
def test_encryption_source_invalid(mesh, value):
    _, pairs = rejected(mesh, access_doc(f"encryption:\n  source: {value}"))
    assert (f"{ENC}.source", "invalid") in pairs, pairs


@pytest.mark.parametrize("value", ['"Foo"', '"none"', '"authenticate"', '"Required"', '""'])
def test_encryption_client_mode_invalid(mesh, value):
    _, pairs = rejected(
        mesh, access_doc(f"encryption:\n  source: Secret\n  certRef: tls\n  clientMode: {value}")
    )
    assert (f"{ENC}.clientMode", "invalid") in pairs, pairs


def test_encryption_source_none_explicit(mesh):
    access = accepted(mesh, access_doc("encryption:\n  source: None\n  clientMode: None"))
    assert access["encryption"] == DEFAULT_ENCRYPTION


def test_encryption_secret_with_cert_ref(mesh):
    access = accepted(mesh, access_doc("encryption:\n  source: Secret\n  certRef: tls-secret"))
    assert access["encryption"] == {
        "source": "Secret",
        "certRef": "tls-secret",
        "clientMode": "None",
    }


def test_encryption_service_with_cert_service_ref(mesh):
    access = accepted(
        mesh, access_doc("encryption:\n  source: Service\n  certServiceRef: cert-svc")
    )
    assert access["encryption"] == {
        "source": "Service",
        "certServiceRef": "cert-svc",
        "clientMode": "None",
    }


@pytest.mark.parametrize("mode", ["None", "Authenticate", "Validate"])
@pytest.mark.parametrize(
    "src_yaml,expected",
    [
        ("source: Secret\n  certRef: tls", {"source": "Secret", "certRef": "tls"}),
        (
            "source: Service\n  certServiceRef: svc",
            {"source": "Service", "certServiceRef": "svc"},
        ),
    ],
    ids=["secret", "service"],
)
def test_encryption_client_modes_with_cert_source(mesh, mode, src_yaml, expected):
    access = accepted(mesh, access_doc(f"encryption:\n  {src_yaml}\n  clientMode: {mode}"))
    assert access["encryption"] == {**expected, "clientMode": mode}


def test_encryption_secret_requires_cert_ref(mesh):
    _, pairs = rejected(mesh, access_doc("encryption:\n  source: Secret"))
    assert (f"{ENC}.certRef", "required") in pairs, pairs


def test_encryption_secret_forbids_cert_service_ref(mesh):
    _, pairs = rejected(
        mesh, access_doc("encryption:\n  source: Secret\n  certRef: tls\n  certServiceRef: svc")
    )
    assert (f"{ENC}.certServiceRef", "forbidden") in pairs, pairs
    assert (f"{ENC}.certRef", "forbidden") not in pairs, pairs


def test_encryption_service_requires_cert_service_ref(mesh):
    _, pairs = rejected(mesh, access_doc("encryption:\n  source: Service"))
    assert (f"{ENC}.certServiceRef", "required") in pairs, pairs


def test_encryption_service_forbids_cert_ref(mesh):
    _, pairs = rejected(
        mesh, access_doc("encryption:\n  source: Service\n  certServiceRef: svc\n  certRef: tls")
    )
    assert (f"{ENC}.certRef", "forbidden") in pairs, pairs
    assert (f"{ENC}.certServiceRef", "forbidden") not in pairs, pairs


@pytest.mark.parametrize("src", ["source: None\n  ", ""], ids=["explicit", "default"])
def test_encryption_none_forbids_cert_refs(mesh, src):
    _, pairs = rejected(mesh, access_doc(f"encryption:\n  {src}certRef: tls\n  certServiceRef: svc"))
    assert (f"{ENC}.certRef", "forbidden") in pairs, pairs
    assert (f"{ENC}.certServiceRef", "forbidden") in pairs, pairs


@pytest.mark.parametrize("mode", ["Authenticate", "Validate"])
@pytest.mark.parametrize("src", ["source: None\n  ", ""], ids=["explicit", "default"])
def test_encryption_none_with_client_mode_rejected(mesh, mode, src):
    data, pairs = rejected(mesh, access_doc(f"encryption:\n  {src}clientMode: {mode}"))
    assert any(t == "invalid" and f.startswith(ENC) for f, t in pairs), data


# --- combined / ordering ---------------------------------------------------


def test_full_access_section_preserved(mesh):
    access = accepted(
        mesh,
        access_doc(
            """
authentication:
  enabled: true
  digestAlgorithm: SHA-512
credentialRef: creds
permissions:
  enabled: true
  roles:
    - name: ops
      permissions: [deploy]
encryption:
  source: Secret
  certRef: tls
  clientMode: Validate
"""
        ),
    )
    assert access == {
        "authentication": {"enabled": True, "digestAlgorithm": "SHA-512"},
        "credentialRef": "creds",
        "permissions": {
            "enabled": True,
            "roles": [{"name": "ops", "permissions": ["deploy"]}],
        },
        "encryption": {"source": "Secret", "certRef": "tls", "clientMode": "Validate"},
    }


def test_access_errors_sorted_by_field_then_type(mesh):
    data, pairs = rejected(
        mesh,
        access_doc(
            """
authentication:
  enabled: false
  digestAlgorithm: SHA-384
credentialRef: creds
permissions:
  enabled: true
  roles:
    - name: a
      permissions: [x]
    - name: a
      permissions: []
    - permissions: [y]
encryption:
  source: Bogus
  clientMode: Bogus
"""
        ),
    )
    keys = [(e["field"], e["type"]) for e in data["errors"]]
    assert keys == sorted(keys), keys
    for expected in [
        (f"{AUTH}.digestAlgorithm", "forbidden"),
        ("spec.access.credentialRef", "forbidden"),
        (f"{ENC}.source", "invalid"),
        (f"{ENC}.clientMode", "invalid"),
    ]:
        assert expected in pairs, pairs
    f = fields(data)
    assert f"{ROLES}[1].permissions" in f, data
    assert f"{ROLES}[2].name" in f, data


def test_access_errors_combined_with_other_errors(mesh):
    data, pairs = rejected(
        mesh,
        "metadata:\n  name: sec-mesh\nspec:\n  instances: 0\n  access:\n"
        "    encryption:\n      source: Secret\n",
    )
    assert ("spec.instances", "invalid") in pairs, pairs
    assert (f"{ENC}.certRef", "required") in pairs, pairs
    keys = [(e["field"], e["type"]) for e in data["errors"]]
    assert keys == sorted(keys), keys
