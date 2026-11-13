"""Acceptance tests for exposure, connection details, management endpoint and `mesh shell`."""

import pytest

from conftest import error_pairs


def ok(data):
    assert isinstance(data, dict) and "errors" not in data, data
    return data


def create_ok(mesh, content):
    code, data = mesh.create(content)
    assert code == 0, data
    return ok(data)


def update(mesh, content):
    path = mesh.write(content)
    return mesh.run("update", "-f", str(path))


def describe(mesh, name):
    code, data = mesh.run("describe", name)
    assert code == 0, data
    return ok(data)


def rejected(mesh, content):
    code, data = mesh.create(content)
    assert code != 0, data
    pairs = error_pairs(data)
    keys = [(e["field"], e["type"]) for e in data["errors"]]
    assert keys == sorted(keys), keys
    _, listed = mesh.run("list")
    assert listed == [], listed
    return data, pairs


def find_error(data, field, type_):
    for e in data["errors"]:
        if e["field"] == field and e["type"] == type_:
            return e
    raise AssertionError(f"no error {field}/{type_} in {data}")


def exp_doc(name, body):
    lines = "".join(f"    {line}\n" for line in body.strip("\n").splitlines())
    return f"metadata:\n  name: {name}\nspec:\n  exposure:\n{lines}"


def check_details(details):
    assert isinstance(details, dict), details
    assert set(details) == {"host", "port", "protocol"}, details
    assert isinstance(details["host"], str) and details["host"], details
    assert isinstance(details["port"], int) and not isinstance(details["port"], bool)
    assert details["protocol"] == "https"
    return details


# --- no exposure ------------------------------------------------------------


def test_no_exposure_no_connection_details(mesh):
    data = create_ok(mesh, "metadata:\n  name: plain\n")
    assert "connectionDetails" not in data["status"]
    assert "connectionDetails" not in describe(mesh, "plain")["status"]


# --- Gateway ------------------------------------------------------------------


def test_gateway_with_hostname(mesh):
    data = create_ok(mesh, exp_doc("gw", "type: Gateway\nhostname: mesh.example.com"))
    assert data["status"]["connectionDetails"] == {
        "host": "mesh.example.com",
        "port": 443,
        "protocol": "https",
    }
    assert describe(mesh, "gw")["status"]["connectionDetails"] == data["status"]["connectionDetails"]


def test_gateway_default_host(mesh):
    data = create_ok(mesh, exp_doc("gw2", "type: Gateway"))
    d = check_details(data["status"]["connectionDetails"])
    assert d["port"] == 443
    assert describe(mesh, "gw2")["status"]["connectionDetails"] == d


def test_gateway_annotations_preserved(mesh):
    data = create_ok(
        mesh,
        exp_doc(
            "gwa",
            'type: Gateway\nhostname: h.example\nannotations:\n'
            '  "a.example/x": "1"\n  b: hello\n',
        ),
    )
    expected = {"a.example/x": "1", "b": "hello"}
    assert data["spec"]["exposure"]["annotations"] == expected
    assert data["spec"]["exposure"]["type"] == "Gateway"
    assert data["spec"]["exposure"]["hostname"] == "h.example"
    assert describe(mesh, "gwa")["spec"]["exposure"]["annotations"] == expected


@pytest.mark.parametrize("field,value", [("port", "8080"), ("directPort", "30001")])
def test_gateway_forbidden_fields(mesh, field, value):
    data, pairs = rejected(mesh, exp_doc("gwf", f"type: Gateway\n{field}: {value}"))
    assert (f"spec.exposure.{field}", "forbidden") in pairs, pairs


# --- DirectPort --------------------------------------------------------------


def test_directport_with_direct_port(mesh):
    data = create_ok(mesh, exp_doc("dp", "type: DirectPort\ndirectPort: 30123"))
    assert data["status"]["connectionDetails"] == {
        "host": "dp",
        "port": 30123,
        "protocol": "https",
    }
    assert describe(mesh, "dp")["status"]["connectionDetails"] == data["status"]["connectionDetails"]


def test_directport_with_port_and_direct_port(mesh):
    data = create_ok(mesh, exp_doc("dp2", "type: DirectPort\nport: 8443\ndirectPort: 30124"))
    assert data["status"]["connectionDetails"] == {
        "host": "dp2",
        "port": 30124,
        "protocol": "https",
    }


def test_directport_default_port(mesh):
    data = create_ok(mesh, exp_doc("dp3", "type: DirectPort"))
    d = check_details(data["status"]["connectionDetails"])
    assert d["host"] == "dp3"


@pytest.mark.parametrize(
    "body,field",
    [
        ("hostname: h.example", "hostname"),
        ("annotations:\n  a: b", "annotations"),
    ],
)
def test_directport_forbidden_fields(mesh, body, field):
    data, pairs = rejected(mesh, exp_doc("dpf", f"type: DirectPort\n{body}"))
    assert (f"spec.exposure.{field}", "forbidden") in pairs, pairs


# --- Balancer -----------------------------------------------------------------


def test_balancer_with_port(mesh):
    data = create_ok(mesh, exp_doc("lb", "type: Balancer\nport: 9443"))
    assert data["status"]["connectionDetails"] == {
        "host": "lb-external",
        "port": 9443,
        "protocol": "https",
    }
    assert describe(mesh, "lb")["status"]["connectionDetails"] == data["status"]["connectionDetails"]


def test_balancer_default_port(mesh):
    data = create_ok(mesh, exp_doc("lb2", "type: Balancer"))
    d = check_details(data["status"]["connectionDetails"])
    assert d["host"] == "lb2-external"
    port = data["spec"]["exposure"].get("port")
    if port is not None:
        assert d["port"] == port


@pytest.mark.parametrize(
    "body,field",
    [
        ("hostname: h.example", "hostname"),
        ("annotations:\n  a: b", "annotations"),
        ("directPort: 30001", "directPort"),
    ],
)
def test_balancer_forbidden_fields(mesh, body, field):
    data, pairs = rejected(mesh, exp_doc("lbf", f"type: Balancer\n{body}"))
    assert (f"spec.exposure.{field}", "forbidden") in pairs, pairs


def test_balancer_multiple_forbidden_sorted(mesh):
    data, pairs = rejected(
        mesh,
        exp_doc("lbm", "type: Balancer\nhostname: h\ndirectPort: 30001\nannotations:\n  a: b"),
    )
    for f in ("annotations", "directPort", "hostname"):
        assert (f"spec.exposure.{f}", "forbidden") in pairs, pairs


# --- type validation -----------------------------------------------------------


@pytest.mark.parametrize("body", ["hostname: h.example", "type: null", 'type: ""'])
def test_exposure_type_required(mesh, body):
    data, pairs = rejected(mesh, exp_doc("et", body))
    assert ("spec.exposure.type", "required") in pairs, pairs


@pytest.mark.parametrize("value", ["Ingress", "gateway", "NodePort", "LoadBalancer"])
def test_exposure_type_invalid(mesh, value):
    data, pairs = rejected(mesh, exp_doc("et", f"type: {value}"))
    assert ("spec.exposure.type", "invalid") in pairs, pairs


def test_exposure_errors_combined_and_sorted(mesh):
    data, pairs = rejected(
        mesh,
        "metadata:\n  name: comb\nspec:\n  instances: 0\n  exposure:\n"
        "    type: Gateway\n    port: 1\n    directPort: 2\n",
    )
    assert ("spec.instances", "invalid") in pairs, pairs
    assert ("spec.exposure.port", "forbidden") in pairs, pairs
    assert ("spec.exposure.directPort", "forbidden") in pairs, pairs


# --- management endpoint ------------------------------------------------------


def test_management_enabled_details(mesh):
    data = create_ok(mesh, "metadata:\n  name: adm\nspec:\n  management:\n    enabled: true\n")
    assert data["spec"]["management"]["enabled"] is True
    assert data["status"]["managementConnectionDetails"] == {
        "host": "adm-admin",
        "port": 9990,
        "protocol": "https",
    }
    assert (
        describe(mesh, "adm")["status"]["managementConnectionDetails"]
        == data["status"]["managementConnectionDetails"]
    )


def test_management_default_disabled(mesh):
    data = create_ok(mesh, "metadata:\n  name: noadm\n")
    assert data["spec"].get("management", {}).get("enabled", False) is False
    assert "managementConnectionDetails" not in data["status"]


def test_management_enabled_independent_of_exposure(mesh):
    data = create_ok(
        mesh,
        "metadata:\n  name: both\nspec:\n  management:\n    enabled: true\n"
        "  exposure:\n    type: Balancer\n    port: 7000\n",
    )
    assert data["status"]["connectionDetails"] == {
        "host": "both-external",
        "port": 7000,
        "protocol": "https",
    }
    assert data["status"]["managementConnectionDetails"]["host"] == "both-admin"


@pytest.mark.parametrize("before,after", [("false", "true"), ("true", "false")])
def test_management_enabled_immutable(mesh, before, after):
    create_ok(mesh, f"metadata:\n  name: im\nspec:\n  management:\n    enabled: {before}\n")
    code, data = update(mesh, f"metadata:\n  name: im\nspec:\n  management:\n    enabled: {after}\n")
    assert code != 0, data
    e = find_error(data, "spec.management.enabled", "immutable")
    assert e["message"] == "field 'spec.management.enabled' is immutable after creation"
    assert describe(mesh, "im")["spec"]["management"]["enabled"] is (before == "true")


def test_management_enabled_from_default_immutable(mesh):
    create_ok(mesh, "metadata:\n  name: im2\n")
    code, data = update(mesh, "metadata:\n  name: im2\nspec:\n  management:\n    enabled: true\n")
    assert code != 0, data
    find_error(data, "spec.management.enabled", "immutable")
    assert "managementConnectionDetails" not in describe(mesh, "im2")["status"]


def test_management_same_value_update_ok(mesh):
    create_ok(mesh, "metadata:\n  name: im3\nspec:\n  management:\n    enabled: true\n")
    code, data = update(
        mesh,
        "metadata:\n  name: im3\nspec:\n  instances: 2\n  management:\n    enabled: true\n",
    )
    assert code == 0, data
    assert data["status"]["managementConnectionDetails"]["host"] == "im3-admin"


# --- mesh shell ------------------------------------------------------------------


def test_shell_returns_connection_details(mesh):
    created = create_ok(mesh, exp_doc("sh", "type: Gateway\nhostname: sh.example"))
    code, data = mesh.run("shell", "sh")
    assert code == 0, data
    assert data == {"host": "sh.example", "port": 443, "protocol": "https"}
    assert data == created["status"]["connectionDetails"]


def test_shell_balancer(mesh):
    create_ok(mesh, exp_doc("shb", "type: Balancer\nport: 6000"))
    code, data = mesh.run("shell", "shb")
    assert code == 0, data
    assert data == {"host": "shb-external", "port": 6000, "protocol": "https"}


def test_shell_missing_mesh(mesh):
    code, data = mesh.run("shell", "ghost")
    assert code != 0, data
    assert error_pairs(data) == {("metadata.name", "not_found")}


def test_shell_no_exposure(mesh):
    create_ok(mesh, "metadata:\n  name: closed\n")
    code, data = mesh.run("shell", "closed")
    assert code != 0, data
    assert error_pairs(data) == {("spec.exposure", "invalid")}
    e = find_error(data, "spec.exposure", "invalid")
    assert e["message"] == "mesh 'closed' has no exposure configured"
