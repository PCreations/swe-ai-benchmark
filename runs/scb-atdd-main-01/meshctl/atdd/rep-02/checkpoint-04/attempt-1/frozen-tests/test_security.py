"""Acceptance tests: spec.access security model (authentication,
permissions, encryption)."""

import pytest

from conftest import errors_of, has_error


def mesh(name, access_lines=None):
    if access_lines is None:
        return f"metadata:\n  name: {name}\nspec: {{}}\n"
    body = "".join(f"    {line}\n" for line in access_lines.strip("\n").split("\n"))
    return f"metadata:\n  name: {name}\nspec:\n  access:\n{body}"


def ok(out):
    assert isinstance(out, dict) and "errors" not in out, out
    return out


def create_fail(cli, text):
    proc = cli.run("mesh", "create", "-f", str(cli.write(text)))
    assert proc.returncode != 0, proc.stdout
    assert proc.stderr == ""
    import json
    data = json.loads(proc.stdout)
    errs = errors_of(data)
    keys = [(e["field"], e["type"]) for e in errs]
    assert keys == sorted(keys), keys
    return data


def fields(data):
    return [e["field"] for e in errors_of(data)]


# ---------------------------------------------------------------- defaults

def test_defaults_when_access_omitted(cli):
    out = ok(cli.create(mesh("d1")))
    a = out["spec"]["access"]
    assert a["authentication"] == {"enabled": True, "digestAlgorithm": "SHA-256"}
    assert a["encryption"] == {"source": "None", "clientMode": "None"}
    assert a["permissions"] == {"enabled": False}
    assert "credentialRef" not in a


def test_defaults_shown_by_describe(cli):
    ok(cli.create(mesh("d2")))
    a = ok(cli.json("mesh", "describe", "d2"))["spec"]["access"]
    assert a["authentication"] == {"enabled": True, "digestAlgorithm": "SHA-256"}
    assert a["encryption"] == {"source": "None", "clientMode": "None"}
    assert a["permissions"] == {"enabled": False}


def test_empty_access_gets_defaults(cli):
    out = ok(cli.create("metadata:\n  name: d3\nspec:\n  access: {}\n"))
    a = out["spec"]["access"]
    assert a["authentication"] == {"enabled": True, "digestAlgorithm": "SHA-256"}
    assert a["encryption"] == {"source": "None", "clientMode": "None"}
    assert a["permissions"] == {"enabled": False}


# ---------------------------------------------------------------- authentication

@pytest.mark.parametrize("alg", ["SHA-256", "SHA-384", "SHA-512"])
def test_digest_algorithm_valid(cli, alg):
    out = ok(cli.create(mesh("a1", f"authentication:\n  digestAlgorithm: {alg}")))
    assert out["spec"]["access"]["authentication"] == {"enabled": True, "digestAlgorithm": alg}


@pytest.mark.parametrize("alg", ["MD5", "sha-256", "SHA-1", "''"])
def test_digest_algorithm_invalid(cli, alg):
    data = create_fail(cli, mesh("a2", f"authentication:\n  digestAlgorithm: {alg}"))
    assert has_error(data, "spec.access.authentication.digestAlgorithm", "invalid")


def test_credential_ref_stored_as_given(cli):
    out = ok(cli.create(mesh("a3", "credentialRef: my-secret")))
    assert out["spec"]["access"]["credentialRef"] == "my-secret"
    a = ok(cli.json("mesh", "describe", "a3"))["spec"]["access"]
    assert a["credentialRef"] == "my-secret"


def test_auth_disabled_output_only_enabled(cli):
    out = ok(cli.create(mesh("a4", "authentication:\n  enabled: false")))
    a = out["spec"]["access"]
    assert a["authentication"] == {"enabled": False}
    assert "credentialRef" not in a
    a = ok(cli.json("mesh", "describe", "a4"))["spec"]["access"]
    assert a["authentication"] == {"enabled": False}


def test_auth_disabled_forbids_digest(cli):
    data = create_fail(cli, mesh("a5", "authentication:\n  enabled: false\n  digestAlgorithm: SHA-256"))
    assert has_error(data, "spec.access.authentication.digestAlgorithm", "forbidden")


def test_auth_disabled_forbids_credential_ref(cli):
    data = create_fail(cli, mesh("a6", "authentication:\n  enabled: false\ncredentialRef: s1"))
    assert has_error(data, "spec.access.credentialRef", "forbidden")


def test_auth_disabled_both_forbidden_sorted(cli):
    data = create_fail(cli, mesh(
        "a7", "authentication:\n  enabled: false\n  digestAlgorithm: SHA-512\ncredentialRef: s1"))
    assert has_error(data, "spec.access.authentication.digestAlgorithm", "forbidden")
    assert has_error(data, "spec.access.credentialRef", "forbidden")


def test_failed_create_not_stored(cli):
    create_fail(cli, mesh("a8", "authentication:\n  digestAlgorithm: MD5"))
    proc = cli.run("mesh", "describe", "a8")
    assert proc.returncode != 0


# ---------------------------------------------------------------- permissions

ROLES = (
    "permissions:\n"
    "  enabled: true\n"
    "  roles:\n"
    "  - name: admin\n"
    "    permissions: [ALL]\n"
    "  - name: reader\n"
    "    permissions: [READ, BULK_READ]\n"
)


def test_permissions_enabled_roles_output(cli):
    out = ok(cli.create(mesh("p1", ROLES)))
    p = out["spec"]["access"]["permissions"]
    assert p["enabled"] is True
    assert p["roles"] == [
        {"name": "admin", "permissions": ["ALL"]},
        {"name": "reader", "permissions": ["READ", "BULK_READ"]},
    ]
    p = ok(cli.json("mesh", "describe", "p1"))["spec"]["access"]["permissions"]
    assert p["roles"][1] == {"name": "reader", "permissions": ["READ", "BULK_READ"]}


def test_permissions_disabled_roles_not_output(cli):
    text = ROLES.replace("enabled: true", "enabled: false")
    out = ok(cli.create(mesh("p2", text)))
    assert out["spec"]["access"]["permissions"] == {"enabled": False}


def test_permissions_enabled_missing_roles(cli):
    data = create_fail(cli, mesh("p3", "permissions:\n  enabled: true"))
    assert has_error(data, "spec.access.permissions.roles", "required")


def test_permissions_enabled_empty_roles(cli):
    data = create_fail(cli, mesh("p4", "permissions:\n  enabled: true\n  roles: []"))
    assert has_error(data, "spec.access.permissions.roles", "required")


def test_role_missing_name(cli):
    data = create_fail(cli, mesh("p5", (
        "permissions:\n  enabled: true\n  roles:\n"
        "  - name: ok\n    permissions: [READ]\n"
        "  - permissions: [READ]\n")))
    assert "spec.access.permissions.roles[1].name" in fields(data)
    assert "spec.access.permissions.roles[0].name" not in fields(data)


def test_role_empty_name(cli):
    data = create_fail(cli, mesh("p6", (
        "permissions:\n  enabled: true\n  roles:\n"
        "  - name: ''\n    permissions: [READ]\n")))
    assert "spec.access.permissions.roles[0].name" in fields(data)


def test_role_missing_permissions(cli):
    data = create_fail(cli, mesh("p7", (
        "permissions:\n  enabled: true\n  roles:\n"
        "  - name: r1\n")))
    assert "spec.access.permissions.roles[0].permissions" in fields(data)


def test_role_empty_permissions(cli):
    data = create_fail(cli, mesh("p8", (
        "permissions:\n  enabled: true\n  roles:\n"
        "  - name: r1\n    permissions: [READ]\n"
        "  - name: r2\n    permissions: []\n")))
    assert "spec.access.permissions.roles[1].permissions" in fields(data)
    assert "spec.access.permissions.roles[0].permissions" not in fields(data)


def test_duplicate_role_names(cli):
    data = create_fail(cli, mesh("p9", (
        "permissions:\n  enabled: true\n  roles:\n"
        "  - name: r1\n    permissions: [READ]\n"
        "  - name: r1\n    permissions: [WRITE]\n")))
    assert has_error(data, "spec.access.permissions.roles", "duplicate")


def test_multiple_role_errors_sorted(cli):
    data = create_fail(cli, mesh("p10", (
        "permissions:\n  enabled: true\n  roles:\n"
        "  - permissions: []\n"
        "  - name: ''\n")))
    f = fields(data)
    for want in ("spec.access.permissions.roles[0].name",
                 "spec.access.permissions.roles[0].permissions",
                 "spec.access.permissions.roles[1].name",
                 "spec.access.permissions.roles[1].permissions"):
        assert want in f, f


# ---------------------------------------------------------------- encryption

def test_encryption_secret(cli):
    out = ok(cli.create(mesh("e1", "encryption:\n  source: Secret\n  certRef: tls-secret")))
    e = out["spec"]["access"]["encryption"]
    assert e == {"source": "Secret", "certRef": "tls-secret", "clientMode": "None"}
    e = ok(cli.json("mesh", "describe", "e1"))["spec"]["access"]["encryption"]
    assert e == {"source": "Secret", "certRef": "tls-secret", "clientMode": "None"}


def test_encryption_service(cli):
    out = ok(cli.create(mesh("e2", "encryption:\n  source: Service\n  certServiceRef: svc-ca")))
    e = out["spec"]["access"]["encryption"]
    assert e == {"source": "Service", "certServiceRef": "svc-ca", "clientMode": "None"}


@pytest.mark.parametrize("mode", ["Authenticate", "Validate", "None"])
def test_encryption_client_mode_with_secret(cli, mode):
    out = ok(cli.create(mesh("e3", (
        f"encryption:\n  source: Secret\n  certRef: c\n  clientMode: {mode}"))))
    assert out["spec"]["access"]["encryption"]["clientMode"] == mode


def test_encryption_client_mode_with_service(cli):
    out = ok(cli.create(mesh("e3b", (
        "encryption:\n  source: Service\n  certServiceRef: s\n  clientMode: Validate"))))
    assert out["spec"]["access"]["encryption"]["clientMode"] == "Validate"


def test_encryption_explicit_none(cli):
    out = ok(cli.create(mesh("e4", "encryption:\n  source: None\n  clientMode: None")))
    assert out["spec"]["access"]["encryption"] == {"source": "None", "clientMode": "None"}


def test_encryption_invalid_source(cli):
    data = create_fail(cli, mesh("e5", "encryption:\n  source: Vault"))
    assert has_error(data, "spec.access.encryption.source", "invalid")


def test_encryption_invalid_client_mode(cli):
    data = create_fail(cli, mesh("e6", (
        "encryption:\n  source: Secret\n  certRef: c\n  clientMode: Bogus")))
    assert has_error(data, "spec.access.encryption.clientMode", "invalid")


def test_encryption_secret_requires_cert_ref(cli):
    data = create_fail(cli, mesh("e7", "encryption:\n  source: Secret"))
    assert has_error(data, "spec.access.encryption.certRef", "required")


def test_encryption_service_requires_cert_service_ref(cli):
    data = create_fail(cli, mesh("e8", "encryption:\n  source: Service"))
    assert has_error(data, "spec.access.encryption.certServiceRef", "required")


def test_encryption_secret_forbids_cert_service_ref(cli):
    data = create_fail(cli, mesh("e9", (
        "encryption:\n  source: Secret\n  certRef: c\n  certServiceRef: s")))
    assert has_error(data, "spec.access.encryption.certServiceRef", "forbidden")


def test_encryption_service_forbids_cert_ref(cli):
    data = create_fail(cli, mesh("e10", (
        "encryption:\n  source: Service\n  certServiceRef: s\n  certRef: c")))
    assert has_error(data, "spec.access.encryption.certRef", "forbidden")


def test_encryption_none_forbids_refs(cli):
    data = create_fail(cli, mesh("e11", (
        "encryption:\n  source: None\n  certRef: c\n  certServiceRef: s")))
    assert has_error(data, "spec.access.encryption.certRef", "forbidden")
    assert has_error(data, "spec.access.encryption.certServiceRef", "forbidden")


def test_encryption_default_source_forbids_cert_ref(cli):
    data = create_fail(cli, mesh("e12", "encryption:\n  certRef: c"))
    assert has_error(data, "spec.access.encryption.certRef", "forbidden")


@pytest.mark.parametrize("mode", ["Authenticate", "Validate"])
def test_encryption_client_mode_requires_source(cli, mode):
    data = create_fail(cli, mesh("e13", f"encryption:\n  clientMode: {mode}"))
    assert any(f.startswith("spec.access.encryption") for f in fields(data)), data


@pytest.mark.parametrize("mode", ["Authenticate", "Validate"])
def test_encryption_client_mode_with_explicit_none_source(cli, mode):
    data = create_fail(cli, mesh("e14", f"encryption:\n  source: None\n  clientMode: {mode}"))
    assert any(f.startswith("spec.access.encryption") for f in fields(data)), data


# ---------------------------------------------------------------- combined

def test_full_access_section(cli):
    text = mesh("c1", (
        "authentication:\n  enabled: true\n  digestAlgorithm: SHA-384\n"
        "credentialRef: creds\n"
        "encryption:\n  source: Secret\n  certRef: tls\n  clientMode: Authenticate\n"
        + ROLES.rstrip("\n")))
    out = ok(cli.create(text))
    a = out["spec"]["access"]
    assert a["authentication"] == {"enabled": True, "digestAlgorithm": "SHA-384"}
    assert a["credentialRef"] == "creds"
    assert a["encryption"] == {"source": "Secret", "certRef": "tls", "clientMode": "Authenticate"}
    assert a["permissions"]["enabled"] is True
    assert len(a["permissions"]["roles"]) == 2
    assert ok(cli.json("mesh", "describe", "c1"))["spec"]["access"] == a


def test_errors_across_sections_sorted(cli):
    text = mesh("c2", (
        "authentication:\n  digestAlgorithm: MD5\n"
        "encryption:\n  source: Bogus\n"
        "permissions:\n  enabled: true"))
    data = create_fail(cli, text)
    assert has_error(data, "spec.access.authentication.digestAlgorithm", "invalid")
    assert has_error(data, "spec.access.encryption.source", "invalid")
    assert has_error(data, "spec.access.permissions.roles", "required")
