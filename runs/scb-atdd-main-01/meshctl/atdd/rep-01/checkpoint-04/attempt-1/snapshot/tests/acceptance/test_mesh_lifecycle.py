"""Acceptance tests for meshctl create / describe / list / delete happy paths."""

from conftest import error_pairs

MINIMAL = """
metadata:
  name: alpha
"""


def test_create_minimal_applies_all_defaults(mesh):
    _, data = mesh.create(MINIMAL)
    assert data["metadata"] == {"name": "alpha"}
    spec = data["spec"]
    assert spec["instances"] == 1
    assert spec["resources"]["memory"] == {"limit": "1Gi", "request": "1Gi"}
    assert "cpu" not in spec["resources"]
    assert "runtime" not in spec
    assert spec["access"] == {
        "authentication": {"enabled": True, "digestAlgorithm": "SHA-256"},
        "encryption": {"source": "None", "clientMode": "None"},
        "permissions": {"enabled": False},
    }
    assert spec["migration"] == {"strategy": "FullStop"}
    assert data["status"]["state"] == "Running"


def test_create_with_empty_spec_applies_defaults(mesh):
    _, data = mesh.create("metadata:\n  name: beta\nspec: {}\n")
    spec = data["spec"]
    assert spec["instances"] == 1
    assert spec["resources"]["memory"] == {"limit": "1Gi", "request": "1Gi"}
    assert spec["access"]["authentication"]["enabled"] is True
    assert spec["migration"]["strategy"] == "FullStop"
    assert data["status"]["state"] == "Running"


def test_create_full_spec_preserves_values(mesh):
    _, data = mesh.create(
        """
metadata:
  name: full-mesh-01
spec:
  instances: 3
  runtime: "2.10.0"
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
    )
    assert data["metadata"]["name"] == "full-mesh-01"
    spec = data["spec"]
    assert spec["instances"] == 3
    assert spec["runtime"] == "2.10.0"
    assert spec["resources"]["memory"] == {"limit": "2Gi", "request": "512Mi"}
    assert spec["resources"]["cpu"] == {"limit": "2", "request": "500m"}
    assert spec["access"]["authentication"]["enabled"] is False
    assert spec["migration"]["strategy"] == "FullStop"
    assert data["status"]["state"] == "Running"


def test_memory_request_defaults_to_limit(mesh):
    _, data = mesh.create(
        """
metadata:
  name: memdef
spec:
  resources:
    memory:
      limit: 256Mi
"""
    )
    assert data["spec"]["resources"]["memory"] == {"limit": "256Mi", "request": "256Mi"}
    assert "cpu" not in data["spec"]["resources"]


def test_cpu_request_defaults_to_limit_and_memory_still_defaulted(mesh):
    _, data = mesh.create(
        """
metadata:
  name: cpudef
spec:
  resources:
    cpu:
      limit: 250m
"""
    )
    res = data["spec"]["resources"]
    assert res["cpu"] == {"limit": "250m", "request": "250m"}
    assert res["memory"] == {"limit": "1Gi", "request": "1Gi"}


def test_describe_returns_full_resource(mesh):
    _, created = mesh.create(
        """
metadata:
  name: desc
spec:
  instances: 2
  runtime: 1.2.3
"""
    )
    _, described = mesh.run("describe", "desc")
    assert described == created
    assert described["spec"]["runtime"] == "1.2.3"
    assert described["spec"]["instances"] == 2
    assert described["status"]["state"] == "Running"


def test_list_empty(mesh):
    _, data = mesh.run("list")
    assert data == []


def test_list_sorted_by_name(mesh):
    for name in ["bx", "ab", "a1", "a-b", "zz", "0a"]:
        _, created = mesh.create(f'metadata:\n  name: "{name}"\n')
        assert "errors" not in created, created
    _, data = mesh.run("list")
    names = [item["name"] for item in data]
    assert names == ["0a", "a-b", "a1", "ab", "bx", "zz"]
    for item in data:
        assert item["status"]["state"] == "Running"


def test_delete_removes_mesh(mesh):
    mesh.create("metadata:\n  name: gone\n")
    mesh.create("metadata:\n  name: kept\n")
    _, data = mesh.run("delete", "gone")
    assert data["metadata"] == {"name": "gone"}
    assert isinstance(data["message"], str) and data["message"].strip()

    _, listed = mesh.run("list")
    assert [i["name"] for i in listed] == ["kept"]

    _, described = mesh.run("describe", "gone")
    assert ("metadata.name", "not_found") in error_pairs(described)


def test_recreate_after_delete(mesh):
    mesh.create("metadata:\n  name: again\n")
    mesh.run("delete", "again")
    _, data = mesh.create("metadata:\n  name: again\nspec:\n  instances: 4\n")
    assert "errors" not in data
    assert data["spec"]["instances"] == 4


def test_describe_missing(mesh):
    _, data = mesh.run("describe", "nope")
    assert error_pairs(data) == {("metadata.name", "not_found")}


def test_delete_missing(mesh):
    _, data = mesh.run("delete", "nope")
    assert error_pairs(data) == {("metadata.name", "not_found")}


def test_duplicate_create_rejected_and_original_kept(mesh):
    mesh.create("metadata:\n  name: dup\nspec:\n  instances: 2\n")
    _, data = mesh.create("metadata:\n  name: dup\nspec:\n  instances: 5\n")
    assert ("metadata.name", "duplicate") in error_pairs(data)
    _, described = mesh.run("describe", "dup")
    assert described["spec"]["instances"] == 2
    _, listed = mesh.run("list")
    assert [i["name"] for i in listed] == ["dup"]


def test_failed_create_does_not_persist(mesh):
    _, data = mesh.create("metadata:\n  name: bad\nspec:\n  instances: 0\n")
    assert "errors" in data
    _, listed = mesh.run("list")
    assert listed == []
    _, described = mesh.run("describe", "bad")
    assert ("metadata.name", "not_found") in error_pairs(described)
