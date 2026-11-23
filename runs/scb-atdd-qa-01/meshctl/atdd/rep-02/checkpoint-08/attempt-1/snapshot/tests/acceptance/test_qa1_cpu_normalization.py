"""QA round 1: CPU quantities are normalized to millicores in output.

QA observed whole-core CPU values (e.g. "1", "2", "0") echoed verbatim, while
the expected output is the millicore form ("1000m", "2000m", "0m").
Memory quantities are not affected.
"""
import pytest


def cpu_yaml(name, limit, request=None, quote=True):
    q = '"' if quote else ""
    body = f"metadata:\n  name: {name}\nspec:\n  resources:\n    cpu:\n      limit: {q}{limit}{q}\n"
    if request is not None:
        body += f"      request: {q}{request}{q}\n"
    return body


@pytest.mark.parametrize("cores,expected", [("1", "1000m"), ("2", "2000m")])
def test_cpu_normalization_whole_cores(mesh, cores, expected):
    _, data = mesh.create(cpu_yaml("cpunorm", cores, cores))
    assert data["spec"]["resources"]["cpu"] == {"limit": expected, "request": expected}


@pytest.mark.parametrize("cores,expected", [(1, "1000m"), (2, "2000m")])
def test_cpu_normalization_unquoted_integer_cores(mesh, cores, expected):
    _, data = mesh.create(cpu_yaml("cpuint", cores, cores, quote=False))
    assert data["spec"]["resources"]["cpu"] == {"limit": expected, "request": expected}


def test_cpu_request_normalization(mesh):
    _, data = mesh.create(cpu_yaml("cpureqnorm", "2000m", "1"))
    assert data["spec"]["resources"]["cpu"] == {"limit": "2000m", "request": "1000m"}


def test_cpu_default_request_from_limit_is_normalized(mesh):
    _, data = mesh.create(cpu_yaml("cpudefnorm", "1"))
    assert data["spec"]["resources"]["cpu"] == {"limit": "1000m", "request": "1000m"}


def test_create_explicit_full_spec_normalizes_cpu(mesh):
    _, data = mesh.create(
        """\
metadata:
  name: explicit
spec:
  instances: 2
  runtime: 4.0.0
  resources:
    memory:
      limit: 4Gi
      request: 2Gi
    cpu:
      limit: "2"
      request: "1"
  access:
    authentication:
      enabled: true
  migration:
    strategy: FullStop
"""
    )
    data = dict(data)
    data["spec"] = {k: v for k, v in data["spec"].items() if k != "network"}
    data["status"] = {"state": data["status"]["state"]}
    assert data == {
        "metadata": {"name": "explicit"},
        "spec": {
            "instances": 2,
            "runtime": "4.0.0",
            "resources": {
                "memory": {"limit": "4Gi", "request": "2Gi"},
                "cpu": {"limit": "2000m", "request": "1000m"},
            },
            "access": {"authentication": {"enabled": True, "digestAlgorithm": "SHA-256"}, "encryption": {"source": "None", "clientMode": "None"}, "permissions": {"enabled": False}},
            "migration": {"strategy": "FullStop"},
            "placement": {"affinity": {"type": "preferred", "scope": "node"}},
        },
        "status": {"state": "Running"},
    }


def test_zero_resources(mesh):
    _, data = mesh.create(
        'metadata:\n  name: zero\nspec:\n  resources:\n'
        '    memory:\n      limit: "0"\n      request: "0"\n'
        '    cpu:\n      limit: "0"\n      request: "0"\n'
    )
    assert data["spec"]["resources"]["cpu"] == {"limit": "0m", "request": "0m"}
    assert data["spec"]["resources"]["memory"] == {"limit": "0", "request": "0"}


def test_describe_returns_normalized_cpu(mesh):
    mesh.create(cpu_yaml("cpudesc", "2", "1"))
    _, data = mesh.run("describe", "cpudesc")
    assert data["spec"]["resources"]["cpu"] == {"limit": "2000m", "request": "1000m"}
