import pytest

from conftest import error_set


def strip_checkpoint2_fields(data):
    """Checkpoint 2 adds spec.network and extra status fields; compare the rest."""
    data = dict(data)
    data["spec"] = {k: v for k, v in data["spec"].items() if k != "network"}
    data["status"] = {"state": data["status"]["state"]}
    return data

MINIMAL = """\
metadata:
  name: "{name}"
spec: {{}}
"""


def minimal(name):
    return MINIMAL.format(name=name)


# ---------------------------------------------------------------- create


def test_create_minimal_applies_defaults(mesh):
    _, data = mesh.create(minimal("alpha"))
    data = strip_checkpoint2_fields(data)
    assert data == {
        "metadata": {"name": "alpha"},
        "spec": {
            "instances": 1,
            "resources": {"memory": {"limit": "1Gi", "request": "1Gi"}},
            "access": {"authentication": {"enabled": True, "digestAlgorithm": "SHA-256"}, "encryption": {"source": "None", "clientMode": "None"}, "permissions": {"enabled": False}},
            "migration": {"strategy": "FullStop"},
            "placement": {"affinity": {"type": "preferred", "scope": "node"}},
        },
        "status": {"state": "Running"},
    }


def test_create_without_spec_key_applies_defaults(mesh):
    _, data = mesh.create("metadata:\n  name: nospec\n")
    assert data["metadata"] == {"name": "nospec"}
    assert data["spec"]["instances"] == 1
    assert data["spec"]["resources"] == {"memory": {"limit": "1Gi", "request": "1Gi"}}
    assert data["spec"]["access"] == {"authentication": {"enabled": True, "digestAlgorithm": "SHA-256"}, "encryption": {"source": "None", "clientMode": "None"}, "permissions": {"enabled": False}}
    assert data["spec"]["migration"] == {"strategy": "FullStop"}
    assert "runtime" not in data["spec"]
    assert data["status"]["state"] == "Running"


def test_create_full_spec(mesh):
    _, data = mesh.create(
        """\
metadata:
  name: full-mesh-1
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
    )
    data = strip_checkpoint2_fields(data)
    assert data == {
        "metadata": {"name": "full-mesh-1"},
        "spec": {
            "instances": 3,
            "runtime": "4.0.0",
            "resources": {
                "memory": {"limit": "2Gi", "request": "512Mi"},
                # CPU quantities are normalized to millicores (QA round 1).
                "cpu": {"limit": "2000m", "request": "500m"},
            },
            "access": {"authentication": {"enabled": False}, "encryption": {"source": "None", "clientMode": "None"}, "permissions": {"enabled": False}},
            "migration": {"strategy": "FullStop"},
            "placement": {"affinity": {"type": "preferred", "scope": "node"}},
        },
        "status": {"state": "Running"},
    }


def test_runtime_and_cpu_absent_when_omitted(mesh):
    _, data = mesh.create(minimal("beta"))
    assert "runtime" not in data["spec"]
    assert "cpu" not in data["spec"]["resources"]


def test_memory_request_defaults_to_limit(mesh):
    _, data = mesh.create(
        "metadata:\n  name: memdef\nspec:\n  resources:\n    memory:\n      limit: 4Gi\n"
    )
    assert data["spec"]["resources"]["memory"] == {"limit": "4Gi", "request": "4Gi"}


def test_cpu_request_defaults_to_limit(mesh):
    _, data = mesh.create(
        "metadata:\n  name: cpudef\nspec:\n  resources:\n    cpu:\n      limit: 250m\n"
    )
    assert data["spec"]["resources"]["cpu"] == {"limit": "250m", "request": "250m"}
    # memory still defaulted when only cpu given
    assert data["spec"]["resources"]["memory"] == {"limit": "1Gi", "request": "1Gi"}


def test_partial_access_and_migration_objects_get_defaults(mesh):
    _, data = mesh.create(
        "metadata:\n  name: partial\nspec:\n  access: {}\n  migration: {}\n"
    )
    assert data["spec"]["access"] == {"authentication": {"enabled": True, "digestAlgorithm": "SHA-256"}, "encryption": {"source": "None", "clientMode": "None"}, "permissions": {"enabled": False}}
    assert data["spec"]["migration"] == {"strategy": "FullStop"}


@pytest.mark.parametrize("name", ["ab", "a1", "0a", "abc-def", "a-b-c", "12", "x--y"])
def test_valid_names_accepted(mesh, name):
    _, data = mesh.create(minimal(name))
    assert data["metadata"]["name"] == name
    assert data["status"]["state"] == "Running"


@pytest.mark.parametrize(
    "limit,req",
    [("1024", "1024"), ("0", "0"), ("1Ki", "1024"), ("1Ti", "1Gi"), ("2048Mi", "2Gi"), ("1Gi", "1073741824")],
)
def test_valid_memory_quantities(mesh, limit, req):
    _, data = mesh.create(
        f'metadata:\n  name: mem\nspec:\n  resources:\n    memory:\n      limit: "{limit}"\n      request: "{req}"\n'
    )
    assert data["spec"]["resources"]["memory"] == {"limit": limit, "request": req}


@pytest.mark.parametrize(
    "limit,req,exp_limit,exp_req",
    [
        ("1", "1000m", "1000m", "1000m"),
        ("4", "1", "4000m", "1000m"),
        ("1500m", "1", "1500m", "1000m"),
        ("0", "0m", "0m", "0m"),
        ("2000m", "2", "2000m", "2000m"),
    ],
)
def test_valid_cpu_quantities(mesh, limit, req, exp_limit, exp_req):
    # CPU quantities are normalized to millicores in output (QA round 1).
    _, data = mesh.create(
        f'metadata:\n  name: cpu\nspec:\n  resources:\n    cpu:\n      limit: "{limit}"\n      request: "{req}"\n'
    )
    assert data["spec"]["resources"]["cpu"] == {"limit": exp_limit, "request": exp_req}


def test_created_mesh_is_persisted(mesh):
    mesh.create(minimal("persisted"))
    _, data = mesh.run("describe", "persisted")
    assert data["metadata"] == {"name": "persisted"}
    assert data["status"]["state"] == "Running"


# ---------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "doc",
    [
        "metadata: {}\nspec: {}\n",
        "metadata:\n  name: null\nspec: {}\n",
        'metadata:\n  name: ""\nspec: {}\n',
        "spec: {}\n",
    ],
)
def test_name_required(mesh, doc):
    _, data = mesh.create(doc)
    assert ("metadata.name", "required") in error_set(data)


@pytest.mark.parametrize(
    "name", ["a", "-ab", "ab-", "Abc", "ab_c", "ab.c", "ab c", "ABC", "é1"]
)
def test_name_invalid_format(mesh, name):
    _, data = mesh.create(f'metadata:\n  name: "{name}"\nspec: {{}}\n')
    assert error_set(data) == {("metadata.name", "invalid")}


@pytest.mark.parametrize("value", ["-1", "1.5", '"3"', "abc"])
def test_instances_invalid(mesh, value):
    _, data = mesh.create(f"metadata:\n  name: inst\nspec:\n  instances: {value}\n")
    assert error_set(data) == {("spec.instances", "invalid")}


@pytest.mark.parametrize(
    "runtime", ['"1.2"', '"1.2.3.4"', '"v1.2.3"', '"1.a.3"', '"-1.2.3"', '"abc"', '"1..3"', '""']
)
def test_runtime_invalid(mesh, runtime):
    _, data = mesh.create(f"metadata:\n  name: rt\nspec:\n  runtime: {runtime}\n")
    assert error_set(data) == {("spec.runtime", "invalid")}


def test_memory_limit_required(mesh):
    _, data = mesh.create(
        "metadata:\n  name: memreq\nspec:\n  resources:\n    memory:\n      request: 1Gi\n"
    )
    assert ("spec.resources.memory.limit", "required") in error_set(data)


def test_cpu_limit_required(mesh):
    _, data = mesh.create(
        "metadata:\n  name: cpureq\nspec:\n  resources:\n    cpu:\n      request: 100m\n"
    )
    assert ("spec.resources.cpu.limit", "required") in error_set(data)


@pytest.mark.parametrize("bad", ["1G", "1gi", "1.5Gi", "-1Gi", "abc", "1Pi", "Gi", "1 Gi", "100m"])
def test_memory_limit_invalid_quantity(mesh, bad):
    _, data = mesh.create(
        f'metadata:\n  name: memq\nspec:\n  resources:\n    memory:\n      limit: "{bad}"\n'
    )
    assert ("spec.resources.memory.limit", "invalid") in error_set(data)


@pytest.mark.parametrize("bad", ["1G", "abc", "1.5Gi", "-5"])
def test_memory_request_invalid_quantity(mesh, bad):
    _, data = mesh.create(
        f'metadata:\n  name: memq\nspec:\n  resources:\n    memory:\n      limit: 1Gi\n      request: "{bad}"\n'
    )
    assert ("spec.resources.memory.request", "invalid") in error_set(data)


@pytest.mark.parametrize("bad", ["0.5", "1.5", "-1", "abc", "100Mi", "1M", "m", "100 m"])
def test_cpu_limit_invalid_quantity(mesh, bad):
    _, data = mesh.create(
        f'metadata:\n  name: cpuq\nspec:\n  resources:\n    cpu:\n      limit: "{bad}"\n'
    )
    assert ("spec.resources.cpu.limit", "invalid") in error_set(data)


@pytest.mark.parametrize("bad", ["0.1", "abc", "1Gi"])
def test_cpu_request_invalid_quantity(mesh, bad):
    _, data = mesh.create(
        f'metadata:\n  name: cpuq\nspec:\n  resources:\n    cpu:\n      limit: "2"\n      request: "{bad}"\n'
    )
    assert ("spec.resources.cpu.request", "invalid") in error_set(data)


@pytest.mark.parametrize(
    "limit,req", [("1Gi", "2Gi"), ("1024Mi", "1025Mi"), ("1Ki", "1025"), ("1Gi", "1Ti")]
)
def test_memory_request_exceeds_limit(mesh, limit, req):
    _, data = mesh.create(
        f'metadata:\n  name: memx\nspec:\n  resources:\n    memory:\n      limit: "{limit}"\n      request: "{req}"\n'
    )
    assert error_set(data) == {("spec.resources.memory.request", "invalid")}


@pytest.mark.parametrize("limit,req", [("1", "2"), ("500m", "501m"), ("1", "1001m"), ("100m", "1")])
def test_cpu_request_exceeds_limit(mesh, limit, req):
    _, data = mesh.create(
        f'metadata:\n  name: cpux\nspec:\n  resources:\n    cpu:\n      limit: "{limit}"\n      request: "{req}"\n'
    )
    assert error_set(data) == {("spec.resources.cpu.request", "invalid")}


@pytest.mark.parametrize("strategy", ["Rolling", "fullstop", '""', "FullStop "])
def test_migration_strategy_invalid(mesh, strategy):
    value = strategy if strategy == '""' else f'"{strategy}"'
    _, data = mesh.create(
        f"metadata:\n  name: mig\nspec:\n  migration:\n    strategy: {value}\n"
    )
    assert error_set(data) == {("spec.migration.strategy", "invalid")}


def test_autoscaling_forbidden_top_of_spec(mesh):
    _, data = mesh.create(
        "metadata:\n  name: auto\nspec:\n  autoScaling:\n    enabled: true\n"
    )
    assert error_set(data) == {("spec.autoScaling", "forbidden")}


def test_autoscaling_forbidden_nested(mesh):
    _, data = mesh.create(
        "metadata:\n  name: auto\nspec:\n  resources:\n    autoScaling: true\n"
    )
    assert ("spec.resources.autoScaling", "forbidden") in error_set(data)


def test_autoscaling_forbidden_even_when_null(mesh):
    _, data = mesh.create("metadata:\n  name: auto\nspec:\n  autoScaling: null\n")
    assert ("spec.autoScaling", "forbidden") in error_set(data)


def test_multiple_errors_reported_together(mesh):
    _, data = mesh.create(
        """\
metadata:
  name: Bad_Name
spec:
  instances: -1
  runtime: "1.2"
  resources:
    memory:
      limit: 1Gi
      request: 2Gi
    cpu:
      request: 100m
  migration:
    strategy: Rolling
  autoScaling: {}
"""
    )
    errs = error_set(data)
    expected = {
        ("metadata.name", "invalid"),
        ("spec.instances", "invalid"),
        ("spec.runtime", "invalid"),
        ("spec.resources.memory.request", "invalid"),
        ("spec.resources.cpu.limit", "required"),
        ("spec.migration.strategy", "invalid"),
        ("spec.autoScaling", "forbidden"),
    }
    assert expected <= errs


def test_invalid_create_does_not_persist(mesh):
    mesh.create("metadata:\n  name: ghost\nspec:\n  instances: -1\n")
    _, data = mesh.run("list")
    assert data == []
    _, data = mesh.run("describe", "ghost")
    assert error_set(data) == {("metadata.name", "not_found")}


def test_duplicate_create_rejected(mesh):
    _, first = mesh.create(minimal("dup"))
    assert first["metadata"]["name"] == "dup"
    _, data = mesh.create(
        "metadata:\n  name: dup\nspec:\n  instances: 5\n", filename="dup2.yaml"
    )
    assert error_set(data) == {("metadata.name", "duplicate")}
    # original unchanged
    _, desc = mesh.run("describe", "dup")
    assert desc["spec"]["instances"] == 1


# ---------------------------------------------------------------- parse errors


def test_missing_file_is_parse_error(mesh):
    _, data = mesh.run("create", "-f", str(mesh.workdir / "does-not-exist.yaml"))
    assert error_set(data) == {("", "parse")}


def test_malformed_yaml_is_parse_error(mesh):
    _, data = mesh.create("metadata:\n  name: [unclosed\nspec: {\n")
    assert error_set(data) == {("", "parse")}


# ---------------------------------------------------------------- list


def test_list_empty(mesh):
    _, data = mesh.run("list")
    assert data == []


def test_list_sorted_by_name(mesh):
    for i, name in enumerate(["charlie", "alpha", "bravo-2", "bravo", "10", "99"]):
        mesh.create(minimal(name), filename=f"m{i}.yaml")
    _, data = mesh.run("list")
    assert [d["name"] for d in data] == ["10", "99", "alpha", "bravo", "bravo-2", "charlie"]
    assert all(d["status"]["state"] == "Running" for d in data)


# ---------------------------------------------------------------- describe


def test_describe_returns_full_resource(mesh):
    _, created = mesh.create(
        "metadata:\n  name: desc\nspec:\n  instances: 2\n  runtime: 3.1.1\n"
    )
    _, data = mesh.run("describe", "desc")
    assert data == created
    assert data["spec"]["instances"] == 2
    assert data["spec"]["runtime"] == "3.1.1"


def test_describe_not_found(mesh):
    _, data = mesh.run("describe", "nope")
    assert error_set(data) == {("metadata.name", "not_found")}


# ---------------------------------------------------------------- delete


def test_delete_removes_mesh(mesh):
    mesh.create(minimal("gone"), filename="a.yaml")
    mesh.create(minimal("stay"), filename="b.yaml")
    _, data = mesh.run("delete", "gone")
    assert data["metadata"] == {"name": "gone"}
    assert isinstance(data["message"], str) and data["message"]
    _, lst = mesh.run("list")
    assert [d["name"] for d in lst] == ["stay"]
    assert lst[0]["status"]["state"] == "Running"
    _, desc = mesh.run("describe", "gone")
    assert error_set(desc) == {("metadata.name", "not_found")}


def test_delete_not_found(mesh):
    _, data = mesh.run("delete", "nope")
    assert error_set(data) == {("metadata.name", "not_found")}


def test_delete_twice_second_not_found(mesh):
    mesh.create(minimal("once"))
    mesh.run("delete", "once")
    _, data = mesh.run("delete", "once")
    assert error_set(data) == {("metadata.name", "not_found")}


def test_recreate_after_delete(mesh):
    mesh.create(minimal("again"))
    mesh.run("delete", "again")
    _, data = mesh.create(
        "metadata:\n  name: again\nspec:\n  instances: 4\n", filename="again2.yaml"
    )
    assert data["metadata"] == {"name": "again"}
    assert data["spec"]["instances"] == 4
