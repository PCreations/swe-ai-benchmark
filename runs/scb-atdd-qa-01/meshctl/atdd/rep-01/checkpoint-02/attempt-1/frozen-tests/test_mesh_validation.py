"""Acceptance tests: validation and error mapping for `mesh create`."""
import pytest

from conftest import assert_ok, get_errors, has_error


def spec_doc(spec_yaml, name="valid-name"):
    body = "\n".join("  " + line for line in spec_yaml.strip("\n").splitlines())
    return f"metadata:\n  name: {name}\nspec:\n{body}\n"


def assert_rejected(mesh, doc, field, type_):
    errors = get_errors(mesh.create(doc))
    assert has_error(errors, field, type_), errors
    return errors


# ---------------------------------------------------------------- metadata.name

@pytest.mark.parametrize("doc", [
    "spec:\n  instances: 1\n",
    "metadata: {}\n",
    "metadata:\n  name:\n",
    "metadata:\n  name: null\n",
    'metadata:\n  name: ""\n',
])
def test_name_missing_null_or_empty_is_required(mesh, doc):
    assert_rejected(mesh, doc, "metadata.name", "required")


@pytest.mark.parametrize("name", [
    "a", "Ab", "ABC", "-ab", "ab-", "a_b", "a.b", "a b", "my-Mesh", "-",
])
def test_name_bad_format_is_invalid(mesh, name):
    assert_rejected(mesh, f'metadata:\n  name: "{name}"\n', "metadata.name", "invalid")


@pytest.mark.parametrize("name", ["ab", "a1", "9z", "my-mesh", "a--b", "00"])
def test_name_valid_formats_accepted(mesh, name):
    out = assert_ok(mesh.create(f'metadata:\n  name: "{name}"\n'))
    assert out["metadata"]["name"] == name


# ---------------------------------------------------------------- spec.instances

@pytest.mark.parametrize("value", ["0", "-1", "1.5", '"abc"'])
def test_instances_invalid(mesh, value):
    assert_rejected(mesh, spec_doc(f"instances: {value}"), "spec.instances", "invalid")


def test_instances_large_value_accepted(mesh):
    out = assert_ok(mesh.create(spec_doc("instances: 25")))
    assert out["spec"]["instances"] == 25


# ---------------------------------------------------------------- spec.runtime

@pytest.mark.parametrize("value", [
    '"1.2"', '"1"', '"1.2.3.4"', '"a.b.c"', '"1.2.x"', '"-1.2.3"', '"v1.2.3"',
    '"1..3"', "1.2",
])
def test_runtime_invalid(mesh, value):
    assert_rejected(mesh, spec_doc(f"runtime: {value}"), "spec.runtime", "invalid")


@pytest.mark.parametrize("value", ["0.0.0", "1.2.3", "10.20.30"])
def test_runtime_valid(mesh, value):
    out = assert_ok(mesh.create(spec_doc(f'runtime: "{value}"')))
    assert out["spec"]["runtime"] == value


# ---------------------------------------------------------------- resources.memory

def test_memory_without_limit_is_required(mesh):
    assert_rejected(
        mesh,
        spec_doc("resources:\n  memory:\n    request: 1Gi"),
        "spec.resources.memory.limit", "required",
    )


@pytest.mark.parametrize("value", [
    "1G", "1.5Gi", "-1Gi", "abc", "1gi", "1Ei", "Gi", "1 Gi", "1m", "-5",
])
def test_memory_limit_bad_quantity_is_invalid(mesh, value):
    assert_rejected(
        mesh,
        spec_doc(f'resources:\n  memory:\n    limit: "{value}"'),
        "spec.resources.memory.limit", "invalid",
    )


@pytest.mark.parametrize("value", ["1G", "abc", "1.5Mi", "-1Mi"])
def test_memory_request_bad_quantity_is_invalid(mesh, value):
    assert_rejected(
        mesh,
        spec_doc(f'resources:\n  memory:\n    limit: 4Gi\n    request: "{value}"'),
        "spec.resources.memory.request", "invalid",
    )


@pytest.mark.parametrize("limit,req", [
    ("1Gi", "1024Mi"),
    ("1Ki", "1024"),
    ("1Ti", "1024Gi"),
    ("2048", "2Ki"),
    ("0", "0"),
    ("1Mi", "512Ki"),
])
def test_memory_valid_quantities(mesh, limit, req):
    out = assert_ok(mesh.create(spec_doc(
        f'resources:\n  memory:\n    limit: "{limit}"\n    request: "{req}"')))
    assert out["spec"]["resources"]["memory"] == {"limit": limit, "request": req}


@pytest.mark.parametrize("limit,req", [
    ("1Gi", "2Gi"),
    ("1Gi", "1025Mi"),
    ("1Ki", "1025"),
    ("512Mi", "1Gi"),
])
def test_memory_request_exceeding_limit_is_invalid(mesh, limit, req):
    errors = get_errors(mesh.create(spec_doc(
        f'resources:\n  memory:\n    limit: "{limit}"\n    request: "{req}"')))
    assert any(
        e["type"] == "invalid"
        and e["field"] in ("spec.resources.memory.request", "spec.resources.memory.limit")
        for e in errors
    ), errors


# ---------------------------------------------------------------- resources.cpu

def test_cpu_without_limit_is_required(mesh):
    assert_rejected(
        mesh,
        spec_doc("resources:\n  cpu:\n    request: 500m"),
        "spec.resources.cpu.limit", "required",
    )


@pytest.mark.parametrize("value", ["1.5", "abc", "-1", "500M", "1Gi", "m", "1 m", "-100m"])
def test_cpu_limit_bad_quantity_is_invalid(mesh, value):
    assert_rejected(
        mesh,
        spec_doc(f'resources:\n  cpu:\n    limit: "{value}"'),
        "spec.resources.cpu.limit", "invalid",
    )


@pytest.mark.parametrize("value", ["0.5", "xyz", "100Mi"])
def test_cpu_request_bad_quantity_is_invalid(mesh, value):
    assert_rejected(
        mesh,
        spec_doc(f'resources:\n  cpu:\n    limit: "4"\n    request: "{value}"'),
        "spec.resources.cpu.request", "invalid",
    )


# CPU quantities are reported normalized to millicores (QA round 1).
@pytest.mark.parametrize("limit,req,exp_limit,exp_req", [
    ("1", "1000m", "1000m", "1000m"),
    ("2", "1", "2000m", "1000m"),
    ("500m", "250m", "500m", "250m"),
    ("1000m", "1", "1000m", "1000m"),
    ("0", "0m", "0m", "0m"),
])
def test_cpu_valid_quantities(mesh, limit, req, exp_limit, exp_req):
    out = assert_ok(mesh.create(spec_doc(
        f'resources:\n  cpu:\n    limit: "{limit}"\n    request: "{req}"')))
    assert out["spec"]["resources"]["cpu"] == {"limit": exp_limit, "request": exp_req}
    # memory default still applied alongside an explicit cpu block
    assert out["spec"]["resources"]["memory"] == {"limit": "1Gi", "request": "1Gi"}


@pytest.mark.parametrize("limit,req", [
    ("1", "1001m"),
    ("1", "2"),
    ("250m", "500m"),
])
def test_cpu_request_exceeding_limit_is_invalid(mesh, limit, req):
    errors = get_errors(mesh.create(spec_doc(
        f'resources:\n  cpu:\n    limit: "{limit}"\n    request: "{req}"')))
    assert any(
        e["type"] == "invalid"
        and e["field"] in ("spec.resources.cpu.request", "spec.resources.cpu.limit")
        for e in errors
    ), errors


# ---------------------------------------------------------------- migration

@pytest.mark.parametrize("value", ["Rolling", "fullstop", "FullStop2"])
def test_migration_strategy_invalid(mesh, value):
    assert_rejected(
        mesh, spec_doc(f"migration:\n  strategy: {value}"),
        "spec.migration.strategy", "invalid",
    )


# ---------------------------------------------------------------- autoScaling

def test_autoscaling_at_spec_level_is_forbidden(mesh):
    assert_rejected(
        mesh, spec_doc("autoScaling:\n  enabled: true"),
        "spec.autoScaling", "forbidden",
    )


def test_autoscaling_scalar_is_forbidden(mesh):
    assert_rejected(mesh, spec_doc("autoScaling: false"), "spec.autoScaling", "forbidden")


def test_autoscaling_nested_under_spec_is_forbidden(mesh):
    assert_rejected(
        mesh,
        spec_doc("resources:\n  memory:\n    limit: 1Gi\n  autoScaling:\n    max: 3"),
        "spec.resources.autoScaling", "forbidden",
    )


def test_forbidden_create_does_not_persist(mesh):
    get_errors(mesh.create(spec_doc("autoScaling: {}", name="auto")))
    errors = get_errors(mesh.describe("auto"))
    assert has_error(errors, "metadata.name", "not_found"), errors


# ---------------------------------------------------------------- multiple errors

def test_all_errors_reported_together(mesh):
    doc = """\
metadata:
  name: Bad_Name
spec:
  instances: 0
  runtime: "1.2"
  resources:
    memory:
      request: 1Gi
    cpu:
      limit: "1"
      request: "2"
  migration:
    strategy: Rolling
  autoScaling:
    enabled: true
"""
    errors = get_errors(mesh.create(doc))
    assert has_error(errors, "metadata.name", "invalid"), errors
    assert has_error(errors, "spec.instances", "invalid"), errors
    assert has_error(errors, "spec.runtime", "invalid"), errors
    assert has_error(errors, "spec.resources.memory.limit", "required"), errors
    assert any(e["type"] == "invalid" and e["field"].startswith("spec.resources.cpu.")
               for e in errors), errors
    assert has_error(errors, "spec.migration.strategy", "invalid"), errors
    assert has_error(errors, "spec.autoScaling", "forbidden"), errors


# ---------------------------------------------------------------- parse errors

def test_missing_file_is_parse_error(mesh, tmp_path):
    res = mesh.run("mesh", "create", "-f", str(tmp_path / "does-not-exist.yaml"))
    errors = get_errors(res)
    assert has_error(errors, "", "parse"), errors


def test_malformed_yaml_is_parse_error(mesh):
    errors = get_errors(mesh.create("metadata:\n  name: [unclosed\n  : : :\n"))
    assert has_error(errors, "", "parse"), errors


def test_malformed_yaml_bad_indentation_is_parse_error(mesh):
    errors = get_errors(mesh.create("metadata:\n  name: x\n bad: indent\n    - y\n"))
    assert has_error(errors, "", "parse"), errors


def test_non_mapping_document_rejected(mesh):
    res = mesh.create("- just\n- a\n- list\n")
    get_errors(res)
    listed = assert_ok(mesh.list())
    assert listed == [] or all(isinstance(i, dict) for i in listed)
