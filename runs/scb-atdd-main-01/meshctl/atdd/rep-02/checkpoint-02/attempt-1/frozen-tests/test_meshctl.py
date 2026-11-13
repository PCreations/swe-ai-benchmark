import pytest

from conftest import errors_of, has_error

def mesh_yaml(name="demo", spec=""):
    if spec:
        return f"metadata:\n  name: {name}\nspec:\n{spec}"
    return f"metadata:\n  name: {name}\nspec: {{}}\n"


# ---------- create: defaults ----------

def test_create_minimal_applies_defaults(cli):
    out = cli.create(mesh_yaml("demo"))
    assert out["metadata"] == {"name": "demo"}
    spec = out["spec"]
    assert spec["instances"] == 1
    assert spec["resources"]["memory"] == {"limit": "1Gi", "request": "1Gi"}
    assert "cpu" not in spec["resources"]
    assert spec["access"]["authentication"]["enabled"] is True
    assert spec["migration"]["strategy"] == "FullStop"
    assert "runtime" not in spec
    assert out["status"]["state"] == "Running"


def test_create_without_spec_key_applies_defaults(cli):
    out = cli.create("metadata:\n  name: nospec\n")
    assert "errors" not in out
    assert out["spec"]["instances"] == 1
    assert out["spec"]["resources"]["memory"] == {"limit": "1Gi", "request": "1Gi"}
    assert out["status"]["state"] == "Running"


def test_create_full_spec_preserved(cli):
    spec = (
        "  instances: 3\n"
        "  runtime: 1.2.3\n"
        "  resources:\n"
        "    memory:\n"
        "      limit: 2Gi\n"
        "      request: 512Mi\n"
        "    cpu:\n"
        "      limit: 2\n"
        "      request: 500m\n"
        "  access:\n"
        "    authentication:\n"
        "      enabled: false\n"
        "  migration:\n"
        "    strategy: FullStop\n"
    )
    out = cli.create(mesh_yaml("full-mesh", spec))
    s = out["spec"]
    assert s["instances"] == 3
    assert s["runtime"] == "1.2.3"
    assert s["resources"]["memory"] == {"limit": "2Gi", "request": "512Mi"}
    assert str(s["resources"]["cpu"]["limit"]) == "2"
    assert s["resources"]["cpu"]["request"] == "500m"
    assert s["access"]["authentication"]["enabled"] is False
    assert s["migration"]["strategy"] == "FullStop"


def test_memory_request_defaults_to_limit(cli):
    spec = "  resources:\n    memory:\n      limit: 4Gi\n"
    out = cli.create(mesh_yaml("memonly", spec))
    assert out["spec"]["resources"]["memory"] == {"limit": "4Gi", "request": "4Gi"}


def test_cpu_request_defaults_to_limit(cli):
    spec = "  resources:\n    cpu:\n      limit: 250m\n"
    out = cli.create(mesh_yaml("cpuonly", spec))
    assert out["spec"]["resources"]["cpu"] == {"limit": "250m", "request": "250m"}
    assert out["spec"]["resources"]["memory"] == {"limit": "1Gi", "request": "1Gi"}


def test_request_equal_to_limit_ok(cli):
    spec = (
        "  resources:\n"
        "    memory:\n      limit: 1024Mi\n      request: 1Gi\n"
        "    cpu:\n      limit: 1000m\n      request: '1'\n"
    )
    out = cli.create(mesh_yaml("equal", spec))
    assert "errors" not in out, out


@pytest.mark.parametrize("mem", ["0", "1048576", "1Ki", "100Mi", "3Gi", "1Ti"])
def test_valid_memory_quantities(cli, mem):
    spec = f"  resources:\n    memory:\n      limit: '{mem}'\n"
    out = cli.create(mesh_yaml("memq", spec))
    assert "errors" not in out, out
    assert str(out["spec"]["resources"]["memory"]["limit"]) == mem


@pytest.mark.parametrize("name", ["ab", "a1", "my-mesh-01", "0abc", "a--b"])
def test_valid_names(cli, name):
    out = cli.create(mesh_yaml(name))
    assert out["metadata"]["name"] == name


@pytest.mark.parametrize("ver", ["0.0.0", "10.20.30", "1.0.0"])
def test_valid_runtime(cli, ver):
    out = cli.create(mesh_yaml("rt", f"  runtime: '{ver}'\n"))
    assert out["spec"]["runtime"] == ver


# ---------- create: validation errors ----------

@pytest.mark.parametrize(
    "doc",
    [
        "spec: {}\n",
        "metadata: {}\nspec: {}\n",
        "metadata:\n  name:\nspec: {}\n",
        "metadata:\n  name: ''\nspec: {}\n",
    ],
)
def test_name_required(cli, doc):
    out = cli.create(doc)
    assert has_error(out, "metadata.name", "required"), out


@pytest.mark.parametrize(
    "name", ["a", "-ab", "ab-", "Abc", "my_mesh", "my.mesh", "has space", "UPPER"]
)
def test_name_invalid(cli, name):
    out = cli.create(f"metadata:\n  name: '{name}'\nspec: {{}}\n")
    assert has_error(out, "metadata.name", "invalid"), out


@pytest.mark.parametrize("val", ["-1", "1.5", "'3'", "abc", "true"])
def test_instances_invalid(cli, val):
    out = cli.create(mesh_yaml("inst", f"  instances: {val}\n"))
    assert has_error(out, "spec.instances", "invalid"), out


@pytest.mark.parametrize("ver", ["1.2", "1.2.3.4", "a.b.c", "1.-2.3", "v1.2.3", "1..3", ""])
def test_runtime_invalid(cli, ver):
    out = cli.create(mesh_yaml("rt", f"  runtime: '{ver}'\n"))
    assert has_error(out, "spec.runtime", "invalid"), out


def test_memory_limit_required(cli):
    spec = "  resources:\n    memory:\n      request: 1Gi\n"
    out = cli.create(mesh_yaml("mem", spec))
    assert has_error(out, "spec.resources.memory.limit", "required"), out


def test_cpu_limit_required(cli):
    spec = "  resources:\n    cpu:\n      request: 100m\n"
    out = cli.create(mesh_yaml("cpu", spec))
    assert has_error(out, "spec.resources.cpu.limit", "required"), out


@pytest.mark.parametrize("q", ["1GB", "1G", "-1Gi", "1.5Gi", "abc", "1Pi", "1gi", "Mi"])
def test_memory_limit_invalid(cli, q):
    spec = f"  resources:\n    memory:\n      limit: '{q}'\n"
    out = cli.create(mesh_yaml("mem", spec))
    assert has_error(out, "spec.resources.memory.limit", "invalid"), out


def test_memory_request_invalid(cli):
    spec = "  resources:\n    memory:\n      limit: 1Gi\n      request: 1XB\n"
    out = cli.create(mesh_yaml("mem", spec))
    assert has_error(out, "spec.resources.memory.request", "invalid"), out


@pytest.mark.parametrize("q", ["1.5", "-1", "100M", "abc", "m", "1 m"])
def test_cpu_limit_invalid(cli, q):
    spec = f"  resources:\n    cpu:\n      limit: '{q}'\n"
    out = cli.create(mesh_yaml("cpu", spec))
    assert has_error(out, "spec.resources.cpu.limit", "invalid"), out


def test_cpu_request_invalid(cli):
    spec = "  resources:\n    cpu:\n      limit: '1'\n      request: 0.5\n"
    out = cli.create(mesh_yaml("cpu", spec))
    assert has_error(out, "spec.resources.cpu.request", "invalid"), out


def test_memory_request_exceeds_limit(cli):
    spec = "  resources:\n    memory:\n      limit: 512Mi\n      request: 1Gi\n"
    out = cli.create(mesh_yaml("mem", spec))
    assert has_error(out, "spec.resources.memory.request", "invalid"), out


def test_memory_request_exceeds_limit_plain_bytes(cli):
    spec = "  resources:\n    memory:\n      limit: '1Ki'\n      request: '1025'\n"
    out = cli.create(mesh_yaml("mem", spec))
    assert has_error(out, "spec.resources.memory.request", "invalid"), out


def test_cpu_request_exceeds_limit(cli):
    spec = "  resources:\n    cpu:\n      limit: 500m\n      request: '1'\n"
    out = cli.create(mesh_yaml("cpu", spec))
    assert has_error(out, "spec.resources.cpu.request", "invalid"), out


def test_migration_strategy_invalid(cli):
    out = cli.create(mesh_yaml("mig", "  migration:\n    strategy: Rolling\n"))
    assert has_error(out, "spec.migration.strategy", "invalid"), out


def test_autoscaling_forbidden_top(cli):
    out = cli.create(mesh_yaml("auto", "  autoScaling:\n    enabled: true\n"))
    assert has_error(out, "spec.autoScaling", "forbidden"), out


def test_autoscaling_forbidden_nested(cli):
    spec = "  resources:\n    autoScaling: true\n"
    out = cli.create(mesh_yaml("auto", spec))
    assert has_error(out, "spec.resources.autoScaling", "forbidden"), out


def test_multiple_errors_reported(cli):
    doc = (
        "metadata:\n  name: Bad_Name\n"
        "spec:\n  instances: 0\n  runtime: x\n  migration:\n    strategy: Nope\n"
    )
    out = cli.create(doc)
    assert has_error(out, "metadata.name", "invalid")
    assert has_error(out, "spec.instances", "invalid")
    assert has_error(out, "spec.runtime", "invalid")
    assert has_error(out, "spec.migration.strategy", "invalid")


def test_invalid_create_not_persisted(cli):
    cli.create(mesh_yaml("bad", "  instances: 0\n"))
    out = cli.json("mesh", "list")
    assert out == []
    d = cli.json("mesh", "describe", "bad")
    assert has_error(d, "metadata.name", "not_found")


# ---------- parse errors ----------

def test_parse_error_bad_yaml(cli):
    out = cli.create("metadata: [unclosed\n  name: : :\n")
    assert has_error(out, "", "parse"), out


def test_parse_error_missing_file(cli):
    out = cli.json("mesh", "create", "-f", str(cli.workdir / "does-not-exist.yaml"))
    assert has_error(out, "", "parse"), out


def test_parse_error_not_mapping(cli):
    out = cli.create("- a\n- b\n")
    errs = errors_of(out)
    assert errs
    assert cli.json("mesh", "list") == []


# ---------- duplicate ----------

def test_duplicate_create(cli):
    first = cli.create(mesh_yaml("dup"))
    assert "errors" not in first
    second = cli.create(mesh_yaml("dup", "  instances: 5\n"))
    assert has_error(second, "metadata.name", "duplicate"), second
    d = cli.json("mesh", "describe", "dup")
    assert d["spec"]["instances"] == 1


# ---------- describe / list / delete ----------

def test_describe_returns_full_resource(cli):
    created = cli.create(mesh_yaml("desc", "  instances: 2\n  runtime: 3.4.5\n"))
    described = cli.json("mesh", "describe", "desc")
    assert described == created


def test_describe_not_found(cli):
    out = cli.json("mesh", "describe", "missing")
    assert has_error(out, "metadata.name", "not_found"), out


def test_list_empty(cli):
    assert cli.json("mesh", "list") == []


def test_list_sorted(cli):
    for n in ["zeta", "alpha", "m1", "beta-2", "beta"]:
        assert "errors" not in cli.create(mesh_yaml(n))
    out = cli.json("mesh", "list")
    assert [m["name"] for m in out] == ["alpha", "beta", "beta-2", "m1", "zeta"]
    assert all(m["status"]["state"] == "Running" for m in out)


def test_delete(cli):
    cli.create(mesh_yaml("gone"))
    cli.create(mesh_yaml("stay"))
    out = cli.json("mesh", "delete", "gone")
    assert out["metadata"] == {"name": "gone"}
    assert isinstance(out["message"], str) and out["message"]
    assert [m["name"] for m in cli.json("mesh", "list")] == ["stay"]
    d = cli.json("mesh", "describe", "gone")
    assert has_error(d, "metadata.name", "not_found")


def test_delete_not_found(cli):
    out = cli.json("mesh", "delete", "nope")
    assert has_error(out, "metadata.name", "not_found"), out


def test_recreate_after_delete(cli):
    cli.create(mesh_yaml("again"))
    cli.json("mesh", "delete", "again")
    out = cli.create(mesh_yaml("again", "  instances: 4\n"))
    assert out["spec"]["instances"] == 4
