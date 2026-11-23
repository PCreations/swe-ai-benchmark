"""QA round 1 (checkpoint 4): update that disables authentication must
revalidate the merged (stored + patch) state, so a digestAlgorithm present in
the stored spec is reported as forbidden alongside credentialRef."""
from conftest import error_set
from test_cp4_access import make, ok


def _disable_auth(mesh, name):
    path = mesh.write("upd.yaml", make(name, "authentication:\n  enabled: false"))
    return mesh.run("update", "-f", str(path))


def test_update_disable_auth_explicit_digest_and_credref_forbidden(mesh):
    before = ok(mesh, make("q1", "credentialRef: creds\nauthentication:\n  digestAlgorithm: SHA-512"))
    rc, data = _disable_auth(mesh, "q1")
    assert rc != 0, data
    errs = error_set(data)
    assert ("spec.access.authentication.digestAlgorithm", "forbidden") in errs
    assert ("spec.access.credentialRef", "forbidden") in errs
    keys = [(e["field"], e["type"]) for e in data["errors"]]
    assert keys == sorted(keys), keys
    _, desc = mesh.run("describe", "q1")
    assert desc["spec"]["access"] == before


def test_update_disable_auth_defaulted_digest_and_credref_forbidden(mesh):
    before = ok(mesh, make("q2", "credentialRef: creds"))
    assert before["authentication"]["digestAlgorithm"] == "SHA-256"
    rc, data = _disable_auth(mesh, "q2")
    assert rc != 0, data
    errs = error_set(data)
    assert ("spec.access.authentication.digestAlgorithm", "forbidden") in errs
    assert ("spec.access.credentialRef", "forbidden") in errs
    _, desc = mesh.run("describe", "q2")
    assert desc["spec"]["access"] == before
