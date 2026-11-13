"""Acceptance tests for meshctl create validation and error reporting."""

import pytest

from conftest import error_pairs


def spec_doc(spec_yaml: str, name: str = "valid-mesh") -> str:
    body = "\n".join("  " + line for line in spec_yaml.strip("\n").splitlines())
    return f"metadata:\n  name: {name}\nspec:\n{body}\n"


def assert_rejected(mesh, content, expected_pair):
    _, data = mesh.create(content)
    pairs = error_pairs(data)
    assert expected_pair in pairs, data
    _, listed = mesh.run("list")
    assert listed == []
    return pairs


def assert_accepted(mesh, content):
    _, data = mesh.create(content)
    assert "errors" not in data, data
    assert data["status"]["state"] == "Running"
    return data


# --- metadata.name ---------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        "spec:\n  instances: 1\n",
        "metadata: {}\n",
        "metadata:\n  name:\n",
        "metadata:\n  name: null\n",
        'metadata:\n  name: ""\n',
    ],
    ids=["no-metadata", "no-name", "empty-value", "null", "empty-string"],
)
def test_name_required(mesh, content):
    assert_rejected(mesh, content, ("metadata.name", "required"))


@pytest.mark.parametrize(
    "name",
    ["a", "-ab", "ab-", "Ab", "aB", "a_b", "a.b", "a b", "ab!"],
)
def test_name_invalid_format(mesh, name):
    assert_rejected(mesh, f'metadata:\n  name: "{name}"\n', ("metadata.name", "invalid"))


@pytest.mark.parametrize("name", ["ab", "a-b", "a--b", "00", "x1-y2-z3"])
def test_name_valid_format(mesh, name):
    data = assert_accepted(mesh, f'metadata:\n  name: "{name}"\n')
    assert data["metadata"]["name"] == name


# --- spec.instances --------------------------------------------------------


@pytest.mark.parametrize("value", ["0", "-1", "1.5", '"two"', '"3"'])
def test_instances_invalid(mesh, value):
    assert_rejected(mesh, spec_doc(f"instances: {value}"), ("spec.instances", "invalid"))


@pytest.mark.parametrize("value", [1, 7, 100])
def test_instances_valid(mesh, value):
    data = assert_accepted(mesh, spec_doc(f"instances: {value}"))
    assert data["spec"]["instances"] == value


# --- spec.runtime ----------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ['"1.2"', "1.2", '"1"', '"1.2.3.4"', '"a.b.c"', '"1.-2.3"', '"v1.2.3"', '"1.2.x"', '"1..3"'],
)
def test_runtime_invalid(mesh, value):
    assert_rejected(mesh, spec_doc(f"runtime: {value}"), ("spec.runtime", "invalid"))


@pytest.mark.parametrize("value", ["3.0.0", "3.1.1", "4.0.0"])
def test_runtime_valid(mesh, value):
    data = assert_accepted(mesh, spec_doc(f'runtime: "{value}"'))
    assert data["spec"]["runtime"] == value


# --- spec.resources.memory -------------------------------------------------


def test_memory_limit_required_when_memory_present(mesh):
    assert_rejected(
        mesh,
        spec_doc("resources:\n  memory:\n    request: 1Gi"),
        ("spec.resources.memory.limit", "required"),
    )


def test_memory_limit_required_when_memory_empty(mesh):
    assert_rejected(
        mesh,
        spec_doc("resources:\n  memory: {}"),
        ("spec.resources.memory.limit", "required"),
    )


@pytest.mark.parametrize("value", ["1GB", "1gi", "-1Gi", "1.5Gi", "abc", "1Pi", "Gi", "500m", "1 Gi"])
def test_memory_limit_invalid_quantity(mesh, value):
    assert_rejected(
        mesh,
        spec_doc(f'resources:\n  memory:\n    limit: "{value}"'),
        ("spec.resources.memory.limit", "invalid"),
    )


@pytest.mark.parametrize("value", ["1GB", "-1Mi", "x"])
def test_memory_request_invalid_quantity(mesh, value):
    assert_rejected(
        mesh,
        spec_doc(f'resources:\n  memory:\n    limit: 2Gi\n    request: "{value}"'),
        ("spec.resources.memory.request", "invalid"),
    )


@pytest.mark.parametrize("value", ["0", "1024", "1Ki", "512Mi", "4Gi", "2Ti"])
def test_memory_valid_quantities(mesh, value):
    data = assert_accepted(mesh, spec_doc(f'resources:\n  memory:\n    limit: "{value}"'))
    assert data["spec"]["resources"]["memory"] == {"limit": value, "request": value}


def test_memory_plain_integer_yaml_accepted(mesh):
    assert_accepted(mesh, spec_doc("resources:\n  memory:\n    limit: 2048\n    request: 1024"))


def _memory_exceeds_fields(pairs):
    return {f for f, t in pairs if t == "invalid" and f.startswith("spec.resources.memory.")}


@pytest.mark.parametrize(
    "limit,req",
    [("1Gi", "2Gi"), ("1000", "1Ki"), ("1023Mi", "1Gi"), ("1Ti", "1025Gi")],
)
def test_memory_request_exceeds_limit(mesh, limit, req):
    _, data = mesh.create(
        spec_doc(f'resources:\n  memory:\n    limit: "{limit}"\n    request: "{req}"')
    )
    assert _memory_exceeds_fields(error_pairs(data)), data
    _, listed = mesh.run("list")
    assert listed == []


@pytest.mark.parametrize(
    "limit,req",
    [("1Gi", "1024Mi"), ("1Ki", "1024"), ("2Gi", "1Gi"), ("1Ti", "1Gi"), ("1Gi", "0")],
)
def test_memory_request_within_limit_across_units(mesh, limit, req):
    data = assert_accepted(
        mesh, spec_doc(f'resources:\n  memory:\n    limit: "{limit}"\n    request: "{req}"')
    )
    assert data["spec"]["resources"]["memory"] == {"limit": limit, "request": req}


# --- spec.resources.cpu ----------------------------------------------------


def test_cpu_limit_required_when_cpu_present(mesh):
    assert_rejected(
        mesh,
        spec_doc("resources:\n  cpu:\n    request: 500m"),
        ("spec.resources.cpu.limit", "required"),
    )


@pytest.mark.parametrize("value", ["0.5", "1.5m", "-1", "1Gi", "abc", "m", "100M", "1 m"])
def test_cpu_limit_invalid_quantity(mesh, value):
    assert_rejected(
        mesh,
        spec_doc(f'resources:\n  cpu:\n    limit: "{value}"'),
        ("spec.resources.cpu.limit", "invalid"),
    )


def test_cpu_request_invalid_quantity(mesh):
    assert_rejected(
        mesh,
        spec_doc('resources:\n  cpu:\n    limit: "2"\n    request: "0.5"'),
        ("spec.resources.cpu.request", "invalid"),
    )


@pytest.mark.parametrize("value", ["0", "1", "4", "100m", "2500m"])
def test_cpu_valid_quantities(mesh, value):
    data = assert_accepted(mesh, spec_doc(f'resources:\n  cpu:\n    limit: "{value}"'))
    assert data["spec"]["resources"]["cpu"] == {"limit": value, "request": value}


@pytest.mark.parametrize("limit,req", [("1", "2"), ("500m", "501m"), ("1", "1001m")])
def test_cpu_request_exceeds_limit(mesh, limit, req):
    _, data = mesh.create(
        spec_doc(f'resources:\n  cpu:\n    limit: "{limit}"\n    request: "{req}"')
    )
    fields = {f for f, t in error_pairs(data) if t == "invalid" and f.startswith("spec.resources.cpu.")}
    assert fields, data
    _, listed = mesh.run("list")
    assert listed == []


@pytest.mark.parametrize("limit,req", [("1", "1000m"), ("2", "500m"), ("1000m", "1")])
def test_cpu_request_within_limit_across_units(mesh, limit, req):
    data = assert_accepted(
        mesh, spec_doc(f'resources:\n  cpu:\n    limit: "{limit}"\n    request: "{req}"')
    )
    assert data["spec"]["resources"]["cpu"] == {"limit": limit, "request": req}


# --- spec.migration.strategy -----------------------------------------------


@pytest.mark.parametrize("value", ["Rolling", "fullstop", '""', "FullStop2", "livemigration", "Rolling_Patch"])
def test_migration_strategy_invalid(mesh, value):
    assert_rejected(
        mesh, spec_doc(f"migration:\n  strategy: {value}"), ("spec.migration.strategy", "invalid")
    )


def test_migration_strategy_fullstop_accepted(mesh):
    data = assert_accepted(mesh, spec_doc("migration:\n  strategy: FullStop"))
    assert data["spec"]["migration"]["strategy"] == "FullStop"


# --- access ----------------------------------------------------------------


def test_authentication_disabled_preserved(mesh):
    data = assert_accepted(mesh, spec_doc("access:\n  authentication:\n    enabled: false"))
    assert data["spec"]["access"]["authentication"]["enabled"] is False
    _, described = mesh.run("describe", "valid-mesh")
    assert described["spec"]["access"]["authentication"]["enabled"] is False


# --- autoScaling -----------------------------------------------------------


def test_autoscaling_top_level_forbidden(mesh):
    assert_rejected(
        mesh,
        spec_doc("autoScaling:\n  enabled: true"),
        ("spec.autoScaling", "forbidden"),
    )


def test_autoscaling_forbidden_even_when_null(mesh):
    assert_rejected(mesh, spec_doc("autoScaling: null"), ("spec.autoScaling", "forbidden"))


def test_autoscaling_nested_forbidden_with_full_path(mesh):
    assert_rejected(
        mesh,
        spec_doc("resources:\n  autoScaling:\n    min: 1"),
        ("spec.resources.autoScaling", "forbidden"),
    )


# --- multiple errors -------------------------------------------------------


def test_multiple_errors_reported_together(mesh):
    content = """
metadata:
  name: Bad_Name
spec:
  instances: 0
  runtime: "1.2"
  resources:
    cpu:
      request: 100m
  migration:
    strategy: Rolling
  autoScaling: {}
"""
    pairs = assert_rejected(mesh, content, ("metadata.name", "invalid"))
    for expected in [
        ("spec.instances", "invalid"),
        ("spec.runtime", "invalid"),
        ("spec.resources.cpu.limit", "required"),
        ("spec.migration.strategy", "invalid"),
        ("spec.autoScaling", "forbidden"),
    ]:
        assert expected in pairs, pairs


# --- parse errors ----------------------------------------------------------


def test_missing_file_is_parse_error(mesh, tmp_path):
    _, data = mesh.run("create", "-f", str(tmp_path / "does-not-exist.yaml"))
    assert error_pairs(data) == {("", "parse")}


def test_malformed_yaml_is_parse_error(mesh):
    path = mesh.write("metadata:\n  name: [unclosed\n  : : :\n")
    _, data = mesh.run("create", "-f", str(path))
    assert error_pairs(data) == {("", "parse")}
    _, listed = mesh.run("list")
    assert listed == []


@pytest.mark.parametrize("content", ["- a\n- b\n", "just a string\n", "42\n"])
def test_non_mapping_document_rejected(mesh, content):
    _, data = mesh.create(content)
    error_pairs(data)
    _, listed = mesh.run("list")
    assert listed == []
