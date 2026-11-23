"""Acceptance tests for checkpoint 7: network exposure, connection details,
management endpoint and `mesh shell`."""
import pytest

from conftest import assert_ok, get_errors, has_error


def doc(name, spec_yaml=None):
    text = f"metadata:\n  name: {name}\n"
    if spec_yaml is not None:
        body = "\n".join("  " + line for line in spec_yaml.strip("\n").splitlines())
        text += f"spec:\n{body}\n"
    return text


def ok(res):
    assert res.returncode == 0, res
    out = assert_ok(res)
    return {k: v for k, v in out.items() if k != "warnings"}


def failed(res):
    assert res.returncode != 0, res
    return get_errors(res)


def assert_sorted(errors):
    keys = [(e["field"], e["type"]) for e in errors]
    assert keys == sorted(keys), errors


def shell(m, name):
    return m.run("mesh", "shell", name)


# ---------------------------------------------------------------- no exposure

def test_no_exposure_no_connection_details(mesh):
    out = ok(mesh.create(doc("plain")))
    assert "connectionDetails" not in out.get("status", {}), out
    out = ok(mesh.describe("plain"))
    assert "connectionDetails" not in out.get("status", {}), out


# ---------------------------------------------------------------- Gateway

def test_gateway_with_hostname(mesh):
    spec = "exposure:\n  type: Gateway\n  hostname: mesh.example.com\n"
    out = ok(mesh.create(doc("gw", spec)))
    expected = {"host": "mesh.example.com", "port": 443, "protocol": "https"}
    assert out["status"]["connectionDetails"] == expected
    out = ok(mesh.describe("gw"))
    assert out["status"]["connectionDetails"] == expected
    assert out["spec"]["exposure"]["type"] == "Gateway"
    assert out["spec"]["exposure"]["hostname"] == "mesh.example.com"


def test_gateway_default_hostname(mesh):
    out = ok(mesh.create(doc("gw2", "exposure:\n  type: Gateway\n")))
    cd = out["status"]["connectionDetails"]
    assert set(cd) == {"host", "port", "protocol"}
    assert isinstance(cd["host"], str) and cd["host"]
    assert cd["port"] == 443
    assert cd["protocol"] == "https"
    assert ok(mesh.describe("gw2"))["status"]["connectionDetails"] == cd


def test_gateway_annotations_preserved(mesh):
    spec = (
        "exposure:\n  type: Gateway\n  hostname: h.example.org\n"
        "  annotations:\n    team: core\n    tier: \"gold\"\n"
    )
    out = ok(mesh.create(doc("gwa", spec)))
    assert out["spec"]["exposure"]["annotations"] == {"team": "core", "tier": "gold"}
    out = ok(mesh.describe("gwa"))
    assert out["spec"]["exposure"]["annotations"] == {"team": "core", "tier": "gold"}


@pytest.mark.parametrize("field,value", [("port", "8443"), ("directPort", "30000")])
def test_gateway_forbidden_fields(mesh, field, value):
    spec = f"exposure:\n  type: Gateway\n  {field}: {value}\n"
    errors = failed(mesh.create(doc("gwf", spec)))
    assert has_error(errors, f"spec.exposure.{field}", "forbidden"), errors
    assert failed(mesh.describe("gwf"))


# ---------------------------------------------------------------- DirectPort

def test_directport_with_direct_port(mesh):
    spec = "exposure:\n  type: DirectPort\n  directPort: 30123\n"
    out = ok(mesh.create(doc("dp", spec)))
    expected = {"host": "dp", "port": 30123, "protocol": "https"}
    assert out["status"]["connectionDetails"] == expected
    assert ok(mesh.describe("dp"))["status"]["connectionDetails"] == expected


def test_directport_default_port(mesh):
    out = ok(mesh.create(doc("dp2", "exposure:\n  type: DirectPort\n")))
    cd = out["status"]["connectionDetails"]
    assert cd["host"] == "dp2"
    assert cd["protocol"] == "https"
    assert isinstance(cd["port"], int) and not isinstance(cd["port"], bool)
    assert set(cd) == {"host", "port", "protocol"}


@pytest.mark.parametrize("field,value", [
    ("hostname", "x.example.com"),
    ("annotations", "{a: b}"),
])
def test_directport_forbidden_fields(mesh, field, value):
    spec = f"exposure:\n  type: DirectPort\n  {field}: {value}\n"
    errors = failed(mesh.create(doc("dpf", spec)))
    assert has_error(errors, f"spec.exposure.{field}", "forbidden"), errors


# ---------------------------------------------------------------- Balancer

def test_balancer_with_port(mesh):
    spec = "exposure:\n  type: Balancer\n  port: 8443\n"
    out = ok(mesh.create(doc("lb", spec)))
    expected = {"host": "lb-external", "port": 8443, "protocol": "https"}
    assert out["status"]["connectionDetails"] == expected
    assert ok(mesh.describe("lb"))["status"]["connectionDetails"] == expected


def test_balancer_default_port(mesh):
    out = ok(mesh.create(doc("lb2", "exposure:\n  type: Balancer\n")))
    cd = out["status"]["connectionDetails"]
    assert cd["host"] == "lb2-external"
    assert cd["protocol"] == "https"
    assert isinstance(cd["port"], int) and not isinstance(cd["port"], bool)


@pytest.mark.parametrize("field,value", [
    ("hostname", "x.example.com"),
    ("annotations", "{a: b}"),
    ("directPort", "30000"),
])
def test_balancer_forbidden_fields(mesh, field, value):
    spec = f"exposure:\n  type: Balancer\n  {field}: {value}\n"
    errors = failed(mesh.create(doc("lbf", spec)))
    assert has_error(errors, f"spec.exposure.{field}", "forbidden"), errors


def test_forbidden_errors_sorted(mesh):
    spec = "exposure:\n  type: Gateway\n  port: 1\n  directPort: 2\n"
    errors = failed(mesh.create(doc("srt", spec)))
    assert has_error(errors, "spec.exposure.directPort", "forbidden"), errors
    assert has_error(errors, "spec.exposure.port", "forbidden"), errors
    assert_sorted(errors)


# ---------------------------------------------------------------- type

@pytest.mark.parametrize("type_line", ["", "  type: null\n", "  type: \"\"\n"])
def test_exposure_type_required(mesh, type_line):
    spec = "exposure:\n" + (type_line or "  hostname: a.example.com\n")
    errors = failed(mesh.create(doc("treq", spec)))
    assert has_error(errors, "spec.exposure.type", "required"), errors
    assert failed(mesh.describe("treq"))


@pytest.mark.parametrize("value", ["NodePort", "gateway", "Ingress"])
def test_exposure_type_invalid(mesh, value):
    spec = f"exposure:\n  type: {value}\n"
    errors = failed(mesh.create(doc("tinv", spec)))
    assert has_error(errors, "spec.exposure.type", "invalid"), errors


# ---------------------------------------------------------------- management

def test_management_enabled_details(mesh):
    out = ok(mesh.create(doc("mg", "management:\n  enabled: true\n")))
    expected = {"host": "mg-admin", "port": 9990, "protocol": "https"}
    assert out["status"]["managementConnectionDetails"] == expected
    assert out["spec"]["management"]["enabled"] is True
    out = ok(mesh.describe("mg"))
    assert out["status"]["managementConnectionDetails"] == expected


def test_management_default_false(mesh):
    out = ok(mesh.create(doc("mgd")))
    # Earlier checkpoints compare the full spec, so an unconfigured
    # management section may be omitted; if rendered it must be false.
    assert out["spec"].get("management", {}).get("enabled", False) is False
    assert "managementConnectionDetails" not in out.get("status", {}), out


def test_management_enable_on_update_immutable(mesh):
    ok(mesh.create(doc("mgi")))
    errors = failed(mesh.update(doc("mgi", "management:\n  enabled: true\n")))
    assert {
        "field": "spec.management.enabled",
        "type": "immutable",
        "message": "field 'spec.management.enabled' is immutable after creation",
    } in errors, errors
    out = ok(mesh.describe("mgi"))
    assert out["spec"].get("management", {}).get("enabled", False) is False
    assert "managementConnectionDetails" not in out["status"]


def test_management_disable_on_update_immutable(mesh):
    ok(mesh.create(doc("mgj", "management:\n  enabled: true\n")))
    errors = failed(mesh.update(doc("mgj", "management:\n  enabled: false\n")))
    assert {
        "field": "spec.management.enabled",
        "type": "immutable",
        "message": "field 'spec.management.enabled' is immutable after creation",
    } in errors, errors
    out = ok(mesh.describe("mgj"))
    assert out["spec"]["management"]["enabled"] is True
    assert out["status"]["managementConnectionDetails"]["host"] == "mgj-admin"


def test_management_same_value_update_ok(mesh):
    ok(mesh.create(doc("mgs", "management:\n  enabled: true\n")))
    out = ok(mesh.update(doc("mgs", "management:\n  enabled: true\n")))
    assert out["spec"]["management"]["enabled"] is True


def test_management_and_exposure_together(mesh):
    spec = "exposure:\n  type: Balancer\n  port: 9443\nmanagement:\n  enabled: true\n"
    out = ok(mesh.create(doc("both", spec)))
    assert out["status"]["connectionDetails"] == {
        "host": "both-external", "port": 9443, "protocol": "https"}
    assert out["status"]["managementConnectionDetails"] == {
        "host": "both-admin", "port": 9990, "protocol": "https"}


# ---------------------------------------------------------------- mesh shell

def test_shell_not_found(mesh):
    errors = failed(shell(mesh, "ghost"))
    assert has_error(errors, "metadata.name", "not_found"), errors


def test_shell_no_exposure(mesh):
    ok(mesh.create(doc("noexp")))
    errors = failed(shell(mesh, "noexp"))
    assert {
        "field": "spec.exposure",
        "type": "invalid",
        "message": "mesh 'noexp' has no exposure configured",
    } in errors, errors


def test_shell_balancer(mesh):
    ok(mesh.create(doc("sb", "exposure:\n  type: Balancer\n  port: 7443\n")))
    res = shell(mesh, "sb")
    assert res.returncode == 0, res
    assert res.stderr == "", res
    assert res.json == {"host": "sb-external", "port": 7443, "protocol": "https"}


def test_shell_gateway(mesh):
    ok(mesh.create(doc("sg", "exposure:\n  type: Gateway\n  hostname: sg.example.net\n")))
    res = shell(mesh, "sg")
    assert res.returncode == 0, res
    assert res.json == {"host": "sg.example.net", "port": 443, "protocol": "https"}


def test_shell_directport_matches_describe(mesh):
    ok(mesh.create(doc("sd", "exposure:\n  type: DirectPort\n")))
    res = shell(mesh, "sd")
    assert res.returncode == 0, res
    assert res.json == ok(mesh.describe("sd"))["status"]["connectionDetails"]
    assert res.json["host"] == "sd"


def test_exposure_added_on_update(mesh):
    ok(mesh.create(doc("late")))
    ok(mesh.update(doc("late", "exposure:\n  type: Balancer\n  port: 6443\n")))
    out = ok(mesh.describe("late"))
    assert out["status"]["connectionDetails"] == {
        "host": "late-external", "port": 6443, "protocol": "https"}
    res = shell(mesh, "late")
    assert res.returncode == 0, res
    assert res.json == {"host": "late-external", "port": 6443, "protocol": "https"}
