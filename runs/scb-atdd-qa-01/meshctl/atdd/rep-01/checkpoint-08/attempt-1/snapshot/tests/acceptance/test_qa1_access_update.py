"""QA round 1 (checkpoint 4): updates to spec.access must revalidate the
merged (stored + update) state instead of silently dropping stored values
that are no longer allowed."""
from conftest import assert_ok, get_errors, has_error

BASE = """metadata:
  name: my-mesh
spec:
  instances: 1
  resources:
    memory:
      limit: 1Gi
      request: 1Gi
"""


def with_access(access_yaml):
    body = "\n".join("    " + line for line in access_yaml.strip("\n").splitlines())
    return BASE + "  access:\n" + body + "\n"


def update_doc(access_yaml):
    body = "\n".join("    " + line for line in access_yaml.strip("\n").splitlines())
    return "metadata:\n  name: my-mesh\nspec:\n  access:\n" + body + "\n"


def create_ok(mesh, doc):
    res = mesh.create(doc)
    assert res.returncode == 0, res
    return assert_ok(res)


def assert_update_rejected_state_kept(mesh, created, update_yaml, expected):
    res = mesh.update(update_doc(update_yaml))
    assert res.returncode == 1, res
    errors = get_errors(res)
    pairs = {(e["field"], e["type"]) for e in errors}
    for item in expected:
        assert item in pairs, errors
    keys = [(e["field"], e["type"]) for e in errors]
    assert keys == sorted(keys), errors
    described = mesh.describe("my-mesh")
    assert described.returncode == 0, described
    assert assert_ok(described)["spec"]["access"] == created["spec"]["access"]


def test_auth_disable_update_rejects_stored_credential_ref(mesh):
    created = create_ok(mesh, with_access("credentialRef: my-creds"))
    assert created["spec"]["access"]["credentialRef"] == "my-creds"
    assert_update_rejected_state_kept(
        mesh, created, "authentication:\n  enabled: false",
        [("spec.access.credentialRef", "forbidden")])


def test_auth_disable_update_rejects_stored_explicit_algorithm_and_credential(mesh):
    created = create_ok(mesh, with_access(
        "authentication:\n  enabled: true\n  digestAlgorithm: SHA-512\n"
        "credentialRef: my-creds"))
    assert_update_rejected_state_kept(
        mesh, created, "authentication:\n  enabled: false",
        [("spec.access.credentialRef", "forbidden")])


def test_encryption_source_change_rejects_stored_cert_ref(mesh):
    created = create_ok(mesh, with_access(
        "encryption:\n  source: Secret\n  certRef: my-cert"))
    assert_update_rejected_state_kept(
        mesh, created, "encryption:\n  source: Service",
        [("spec.access.encryption.certRef", "forbidden"),
         ("spec.access.encryption.certServiceRef", "required")])


def test_encryption_source_change_with_new_ref_still_rejects_stored_cert_ref(mesh):
    created = create_ok(mesh, with_access(
        "encryption:\n  source: Secret\n  certRef: my-cert"))
    assert_update_rejected_state_kept(
        mesh, created, "encryption:\n  source: Service\n  certServiceRef: my-svc",
        [("spec.access.encryption.certRef", "forbidden")])


def test_encryption_source_none_update_rejects_stored_cert_ref_and_client_mode(mesh):
    created = create_ok(mesh, with_access(
        "encryption:\n  source: Secret\n  certRef: my-cert\n  clientMode: Authenticate"))
    assert_update_rejected_state_kept(
        mesh, created, "encryption:\n  source: None",
        [("spec.access.encryption.certRef", "forbidden"),
         ("spec.access.encryption.clientMode", "invalid")])


def test_encryption_source_none_update_rejects_stored_cert_ref(mesh):
    created = create_ok(mesh, with_access(
        "encryption:\n  source: Secret\n  certRef: my-cert"))
    assert_update_rejected_state_kept(
        mesh, created, "encryption:\n  source: None",
        [("spec.access.encryption.certRef", "forbidden")])
