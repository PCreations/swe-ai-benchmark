"""QA round 1: CPU quantities are normalized to millicores in output."""
import pytest

from conftest import assert_ok


def doc(name, cpu_yaml):
    return (f"metadata:\n  name: {name}\nspec:\n  resources:\n    cpu:\n"
            + "".join(f"      {line}\n" for line in cpu_yaml.strip().splitlines()))


@pytest.mark.parametrize("core,milli", [("1", "1000m"), ("2", "2000m")])
def test_cpu_core_limit_normalized_to_millicores(mesh, core, milli):
    out = assert_ok(mesh.create(doc("cpu-norm", f'limit: "{core}"\nrequest: 100m')))
    assert out["spec"]["resources"]["cpu"]["limit"] == milli
    described = assert_ok(mesh.describe("cpu-norm"))
    assert described["spec"]["resources"]["cpu"]["limit"] == milli


def test_cpu_request_core_count_normalized(mesh):
    out = assert_ok(mesh.create(doc("cpu-req", 'limit: "2"\nrequest: "1"')))
    assert out["spec"]["resources"]["cpu"] == {"limit": "2000m", "request": "1000m"}


def test_cpu_request_defaults_to_normalized_limit(mesh):
    out = assert_ok(mesh.create(doc("cpu-def", 'limit: "1"')))
    assert out["spec"]["resources"]["cpu"] == {"limit": "1000m", "request": "1000m"}


def test_cpu_unquoted_integer_normalized(mesh):
    out = assert_ok(mesh.create(doc("cpu-int", "limit: 2")))
    assert out["spec"]["resources"]["cpu"] == {"limit": "2000m", "request": "2000m"}


def test_zero_resources(mesh):
    out = assert_ok(mesh.create(
        "metadata:\n  name: zero\nspec:\n  resources:\n"
        '    memory:\n      limit: "0"\n      request: "0"\n'
        '    cpu:\n      limit: "0"\n      request: "0"\n'))
    assert out["spec"]["resources"]["cpu"] == {"limit": "0m", "request": "0m"}
    assert out["spec"]["resources"]["memory"] == {"limit": "0", "request": "0"}


def test_create_explicit_full_spec(mesh):
    out = assert_ok(mesh.create("""\
metadata:
  name: explicit
spec:
  instances: 2
  runtime: 1.2.3
  resources:
    memory:
      limit: 2Gi
      request: 1Gi
    cpu:
      limit: "2"
      request: 500m
  access:
    authentication:
      enabled: true
  migration:
    strategy: FullStop
"""))
    assert out["spec"]["resources"] == {
        "memory": {"limit": "2Gi", "request": "1Gi"},
        "cpu": {"limit": "2000m", "request": "500m"},
    }
