"""QA round 1 (checkpoint 7): "exposure mode change on update revalidates merged state".

An update is merged into the stored spec and the merged state is validated.
When the update changes `spec.exposure.type`, sub-fields the user explicitly
set on create remain part of the merged exposure section; any of them that is
not allowed for the new mode is forbidden (full dot-path), the update fails
with exit code 1, and the stored mesh is left unchanged.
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


def with_exposure(exposure_yaml):
    body = "\n".join("    " + line for line in exposure_yaml.strip("\n").splitlines())
    return BASE + "  exposure:\n" + body + "\n"


def update_type(new_type):
    return f"metadata:\n  name: my-mesh\nspec:\n  exposure:\n    type: {new_type}\n"


CASES = [
    # (create exposure, new type, expected forbidden fields)
    ("type: Gateway\nhostname: mesh.example.com\n", "DirectPort",
     {"spec.exposure.hostname"}),
    ("type: Gateway\nhostname: mesh.example.com\n", "Balancer",
     {"spec.exposure.hostname"}),
    ("type: Gateway\nannotations:\n  team: core\n", "Balancer",
     {"spec.exposure.annotations"}),
    ("type: Gateway\nhostname: h.example.org\nannotations:\n  team: core\n", "DirectPort",
     {"spec.exposure.annotations", "spec.exposure.hostname"}),
    ("type: DirectPort\ndirectPort: 30000\n", "Balancer",
     {"spec.exposure.directPort"}),
    ("type: DirectPort\nport: 8443\n", "Gateway",
     {"spec.exposure.port"}),
    ("type: Balancer\nport: 6443\n", "Gateway",
     {"spec.exposure.port"}),
]


@pytest.mark.parametrize("create_exp,new_type,forbidden", CASES)
def test_exposure_mode_change_revalidates_merged_state(mesh, create_exp, new_type, forbidden):
    created = mesh.create(with_exposure(create_exp))
    assert created.returncode == 0, created
    assert_ok(created)
    before = assert_ok(mesh.describe("my-mesh"))

    res = mesh.update(update_type(new_type))
    assert res.returncode == 1, res
    errors = get_errors(res)
    keys = [(e["field"], e["type"]) for e in errors]
    assert keys == sorted(keys), errors
    pairs = set(keys)
    for field in forbidden:
        assert (field, "forbidden") in pairs, errors

    after = assert_ok(mesh.describe("my-mesh"))
    assert after["spec"]["exposure"] == before["spec"]["exposure"], (before, after)
    assert after["status"].get("connectionDetails") == before["status"].get("connectionDetails")


def test_exposure_mode_change_with_compatible_fields_succeeds(mesh):
    # `port` is allowed for both DirectPort and Balancer, so the merged state is valid.
    created = mesh.create(with_exposure("type: DirectPort\nport: 8443\n"))
    assert created.returncode == 0, created
    res = mesh.update(update_type("Balancer"))
    assert res.returncode == 0, res
    out = assert_ok(mesh.describe("my-mesh"))
    assert out["spec"]["exposure"]["type"] == "Balancer"
    assert out["status"]["connectionDetails"] == {
        "host": "my-mesh-external", "port": 8443, "protocol": "https"}
