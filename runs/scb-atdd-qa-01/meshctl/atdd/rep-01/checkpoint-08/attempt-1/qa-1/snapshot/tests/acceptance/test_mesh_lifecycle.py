"""Acceptance tests: create / describe / list / delete happy paths and lookups."""
from conftest import assert_ok, get_errors, has_error


def core(out):
    """Project a resource onto the fields covered by the original contract.

    Later checkpoints add spec.network, spec.placement (always present since
    checkpoint 8) and extra status fields; these tests only pin the original
    fields plus status.state.
    """
    spec = {k: v for k, v in out["spec"].items() if k not in ("network", "placement")}
    return {
        "metadata": out["metadata"],
        "spec": spec,
        "status": {"state": out["status"]["state"]},
    }

MINIMAL = """\
metadata:
  name: {name}
"""

FULL = """\
metadata:
  name: full-mesh
spec:
  instances: 3
  runtime: 4.0.0
  resources:
    memory:
      limit: 2Gi
      request: 512Mi
    cpu:
      limit: "2"
      request: 500m
  access:
    authentication:
      enabled: false
  migration:
    strategy: FullStop
"""

DEFAULT_SPEC = {
    "instances": 1,
    "resources": {"memory": {"limit": "1Gi", "request": "1Gi"}},
    "access": {
        "authentication": {"enabled": True, "digestAlgorithm": "SHA-256"},
        "encryption": {"source": "None", "clientMode": "None"},
        "permissions": {"enabled": False},
    },
    "migration": {"strategy": "FullStop"},
}


def test_create_minimal_applies_all_defaults(mesh):
    out = core(assert_ok(mesh.create(MINIMAL.format(name="alpha"))))
    assert out == {
        "metadata": {"name": "alpha"},
        "spec": DEFAULT_SPEC,
        "status": {"state": "Running"},
    }


def test_create_with_empty_spec_applies_defaults(mesh):
    out = assert_ok(mesh.create("metadata:\n  name: beta\nspec: {}\n"))
    assert out["metadata"] == {"name": "beta"}
    assert core(out)["spec"] == DEFAULT_SPEC
    assert out["status"]["state"] == "Running"


def test_create_minimal_omits_fields_without_defaults(mesh):
    out = assert_ok(mesh.create(MINIMAL.format(name="alpha")))
    assert "runtime" not in out["spec"]
    assert "cpu" not in out["spec"]["resources"]


def test_create_full_spec_preserves_values(mesh):
    out = core(assert_ok(mesh.create(FULL)))
    assert out == {
        "metadata": {"name": "full-mesh"},
        "spec": {
            "instances": 3,
            "runtime": "4.0.0",
            "resources": {
                "memory": {"limit": "2Gi", "request": "512Mi"},
                "cpu": {"limit": "2000m", "request": "500m"},
            },
            "access": {
                "authentication": {"enabled": False},
                "encryption": {"source": "None", "clientMode": "None"},
                "permissions": {"enabled": False},
            },
            "migration": {"strategy": "FullStop"},
        },
        "status": {"state": "Running"},
    }


def test_request_defaults_to_limit(mesh):
    out = assert_ok(mesh.create("""\
metadata:
  name: req-default
spec:
  resources:
    memory:
      limit: 4Gi
    cpu:
      limit: 750m
"""))
    assert out["spec"]["resources"]["memory"] == {"limit": "4Gi", "request": "4Gi"}
    assert out["spec"]["resources"]["cpu"] == {"limit": "750m", "request": "750m"}


def test_partial_nested_sections_get_defaults(mesh):
    out = assert_ok(mesh.create("""\
metadata:
  name: partial
spec:
  instances: 2
  access: {}
  migration: {}
"""))
    assert out["spec"]["instances"] == 2
    assert out["spec"]["access"] == DEFAULT_SPEC["access"]
    assert out["spec"]["migration"] == {"strategy": "FullStop"}
    assert out["spec"]["resources"]["memory"] == {"limit": "1Gi", "request": "1Gi"}


def test_describe_returns_full_resource(mesh):
    created = assert_ok(mesh.create(FULL))
    described = assert_ok(mesh.describe("full-mesh"))
    assert described == created


def test_describe_minimal_includes_defaults(mesh):
    assert_ok(mesh.create(MINIMAL.format(name="alpha")))
    out = core(assert_ok(mesh.describe("alpha")))
    assert out == {
        "metadata": {"name": "alpha"},
        "spec": DEFAULT_SPEC,
        "status": {"state": "Running"},
    }


def test_describe_missing_is_not_found(mesh):
    errors = get_errors(mesh.describe("ghost"))
    assert has_error(errors, "metadata.name", "not_found"), errors


def test_list_sorted_by_name(mesh):
    names = ["zeta", "alpha", "a1", "a-z", "m2"]
    for name in names:
        assert_ok(mesh.create(MINIMAL.format(name=name)))
    out = assert_ok(mesh.list())
    assert isinstance(out, list)
    listed = [item["name"] for item in out]
    assert listed == sorted(listed)
    ours = [n for n in listed if n in names]
    assert ours == ["a-z", "a1", "alpha", "m2", "zeta"]
    for item in out:
        if item["name"] in names:
            assert item["status"]["state"] == "Running"


def test_list_with_single_mesh(mesh):
    assert_ok(mesh.create(MINIMAL.format(name="solo")))
    out = assert_ok(mesh.list())
    assert any(i["name"] == "solo" and i["status"]["state"] == "Running"
               for i in out)


def test_delete_prints_confirmation(mesh):
    assert_ok(mesh.create(MINIMAL.format(name="doomed")))
    out = assert_ok(mesh.delete("doomed"))
    assert isinstance(out, dict)
    assert isinstance(out.get("message"), str) and out["message"].strip()
    assert out["metadata"] == {"name": "doomed"}


def test_delete_removes_resource(mesh):
    assert_ok(mesh.create(MINIMAL.format(name="doomed")))
    assert_ok(mesh.create(MINIMAL.format(name="keeper")))
    assert_ok(mesh.delete("doomed"))
    errors = get_errors(mesh.describe("doomed"))
    assert has_error(errors, "metadata.name", "not_found"), errors
    listed = [item["name"] for item in assert_ok(mesh.list())]
    assert "doomed" not in listed
    assert "keeper" in listed
    assert_ok(mesh.describe("keeper"))


def test_delete_missing_is_not_found(mesh):
    errors = get_errors(mesh.delete("ghost"))
    assert has_error(errors, "metadata.name", "not_found"), errors


def test_delete_twice_second_is_not_found(mesh):
    assert_ok(mesh.create(MINIMAL.format(name="once")))
    assert_ok(mesh.delete("once"))
    errors = get_errors(mesh.delete("once"))
    assert has_error(errors, "metadata.name", "not_found"), errors


def test_recreate_after_delete(mesh):
    assert_ok(mesh.create(MINIMAL.format(name="phoenix")))
    assert_ok(mesh.delete("phoenix"))
    out = assert_ok(mesh.create(MINIMAL.format(name="phoenix")))
    assert out["metadata"] == {"name": "phoenix"}


def test_duplicate_create_rejected(mesh):
    first = assert_ok(mesh.create(FULL))
    errors = get_errors(mesh.create(MINIMAL.format(name="full-mesh")))
    assert has_error(errors, "metadata.name", "duplicate"), errors
    # The original resource is untouched.
    assert assert_ok(mesh.describe("full-mesh")) == first


def test_failed_create_does_not_persist(mesh):
    get_errors(mesh.create("metadata:\n  name: broken\nspec:\n  instances: 0\n"))
    errors = get_errors(mesh.describe("broken"))
    assert has_error(errors, "metadata.name", "not_found"), errors
    listed = [item["name"] for item in assert_ok(mesh.list())]
    assert "broken" not in listed
