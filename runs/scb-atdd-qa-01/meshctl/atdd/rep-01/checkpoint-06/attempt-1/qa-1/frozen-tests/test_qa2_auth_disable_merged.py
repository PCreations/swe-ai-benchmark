"""QA round 2 (checkpoint 4): "auth disable update revalidates merged state".

When an update disables authentication, the merged (stored + update) state is
revalidated. A digestAlgorithm the user explicitly set on create is part of
that stored state, so it must be reported as forbidden (together with any
stored credentialRef) and the update must be rejected without changing state.
"""
import pytest

from conftest import assert_ok, get_errors

BASE = """metadata:
  name: my-mesh
spec:
  instances: 1
  resources:
    memory:
      limit: 1Gi
      request: 1Gi
"""

DISABLE = "metadata:\n  name: my-mesh\nspec:\n  access:\n    authentication:\n      enabled: false\n"


def with_access(access_yaml):
    body = "\n".join("    " + line for line in access_yaml.strip("\n").splitlines())
    return BASE + "  access:\n" + body + "\n"


def run_disable(mesh, create_access):
    created = mesh.create(with_access(create_access))
    assert created.returncode == 0, created
    created = assert_ok(created)
    res = mesh.update(DISABLE)
    assert res.returncode == 1, res
    errors = get_errors(res)
    pairs = {(e["field"], e["type"]) for e in errors}
    keys = [(e["field"], e["type"]) for e in errors]
    assert keys == sorted(keys), errors
    described = mesh.describe("my-mesh")
    assert described.returncode == 0, described
    assert assert_ok(described)["spec"]["access"] == created["spec"]["access"]
    return pairs, errors


@pytest.mark.parametrize("algo", ["SHA-256", "SHA-384", "SHA-512"])
def test_auth_disable_update_reports_stored_algorithm_and_credential(mesh, algo):
    pairs, errors = run_disable(
        mesh,
        f"authentication:\n  enabled: true\n  digestAlgorithm: {algo}\n"
        "credentialRef: my-creds")
    assert ("spec.access.authentication.digestAlgorithm", "forbidden") in pairs, errors
    assert ("spec.access.credentialRef", "forbidden") in pairs, errors


@pytest.mark.parametrize("algo", ["SHA-256", "SHA-512"])
def test_auth_disable_update_reports_stored_algorithm_without_enabled_flag(mesh, algo):
    pairs, errors = run_disable(
        mesh, f"authentication:\n  digestAlgorithm: {algo}\ncredentialRef: my-creds")
    assert ("spec.access.authentication.digestAlgorithm", "forbidden") in pairs, errors
    assert ("spec.access.credentialRef", "forbidden") in pairs, errors


@pytest.mark.parametrize("algo", ["SHA-256", "SHA-512"])
def test_auth_disable_update_reports_stored_algorithm_alone(mesh, algo):
    pairs, errors = run_disable(mesh, f"authentication:\n  digestAlgorithm: {algo}")
    assert ("spec.access.authentication.digestAlgorithm", "forbidden") in pairs, errors


# The failing QA scenario: the digestAlgorithm stored on create was filled in
# by the default ("SHA-256") and is part of the stored spec. Disabling
# authentication by update merges onto that stored spec, so the merged state
# carries a digestAlgorithm and it must be reported as forbidden alongside the
# stored credentialRef. (Disabling authentication on a mesh with no other
# auth-dependent values is covered by test_update_nested_boolean and
# test_update_disabling_auth_drops_defaulted_algorithm and is not changed.)

def test_auth_disable_update_reports_defaulted_algorithm_and_credential(mesh):
    pairs, errors = run_disable(mesh, "credentialRef: my-creds")
    assert ("spec.access.authentication.digestAlgorithm", "forbidden") in pairs, errors
    assert ("spec.access.credentialRef", "forbidden") in pairs, errors


def test_auth_disable_update_reports_defaulted_algorithm_enabled_true(mesh):
    pairs, errors = run_disable(
        mesh, "authentication:\n  enabled: true\ncredentialRef: my-creds")
    assert ("spec.access.authentication.digestAlgorithm", "forbidden") in pairs, errors
    assert ("spec.access.credentialRef", "forbidden") in pairs, errors

