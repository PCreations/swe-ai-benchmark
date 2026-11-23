"""Checkpoint 7: exposure, connection details, management endpoint, `mesh shell`."""
import json

import pytest

from conftest import error_set

_counter = {"n": 0}


def doc(name, body="  {}"):
    return f"metadata:\n  name: {name}\nspec:\n{body}\n"


def create(mesh, name, body="  {}"):
    _counter["n"] += 1
    return mesh.create(doc(name, body), filename=f"c{_counter['n']}.yaml")


def update(mesh, name, body="  {}"):
    _counter["n"] += 1
    path = mesh.write(f"u{_counter['n']}.yaml", doc(name, body))
    return mesh.run("update", "-f", str(path))


def ok(rc_data):
    rc, data = rc_data
    assert rc == 0, data
    assert "errors" not in data, data
    return data


def fail(rc_data):
    rc, data = rc_data
    assert rc != 0, data
    return data


def messages(data, field, type_):
    return [e["message"] for e in data["errors"] if e["field"] == field and e["type"] == type_]


def assert_sorted(data):
    keys = [(e["field"], e["type"]) for e in data["errors"]]
    assert keys == sorted(keys), keys


def assert_not_created(mesh, name):
    rc, data = mesh.run("describe", name)
    assert rc != 0, data
    assert error_set(data) == {("metadata.name", "not_found")}


GATEWAY_FULL = """  exposure:
    type: Gateway
    hostname: mesh.example.com
    annotations:
      team: platform
      "example.io/tls": "true"
"""


# ---------------------------------------------------------------- no exposure


def test_no_exposure_has_no_connection_details(mesh):
    data = ok(create(mesh, "plain"))
    assert "connectionDetails" not in data["status"]
    assert "managementConnectionDetails" not in data["status"]
    _, desc = mesh.run("describe", "plain")
    assert "connectionDetails" not in desc["status"]
    assert "managementConnectionDetails" not in desc["status"]


# ---------------------------------------------------------------- Gateway


def test_gateway_with_hostname_and_annotations(mesh):
    data = ok(create(mesh, "gw", GATEWAY_FULL))
    expected = {"host": "mesh.example.com", "port": 443, "protocol": "https"}
    assert data["status"]["connectionDetails"] == expected
    exp = data["spec"]["exposure"]
    assert exp["type"] == "Gateway"
    assert exp["hostname"] == "mesh.example.com"
    assert exp["annotations"] == {"team": "platform", "example.io/tls": "true"}
    _, desc = mesh.run("describe", "gw")
    assert desc["status"]["connectionDetails"] == expected
    assert desc["spec"]["exposure"]["annotations"] == {"team": "platform", "example.io/tls": "true"}


def test_gateway_without_hostname_uses_default_host(mesh):
    data = ok(create(mesh, "gwd", "  exposure:\n    type: Gateway"))
    cd = data["status"]["connectionDetails"]
    assert set(cd) == {"host", "port", "protocol"}
    assert isinstance(cd["host"], str) and cd["host"]
    assert cd["port"] == 443
    assert cd["protocol"] == "https"
    _, desc = mesh.run("describe", "gwd")
    assert desc["status"]["connectionDetails"] == cd


# ---------------------------------------------------------------- DirectPort


def test_directport_with_direct_port(mesh):
    data = ok(create(mesh, "dp", "  exposure:\n    type: DirectPort\n    directPort: 30222"))
    expected = {"host": "dp", "port": 30222, "protocol": "https"}
    assert data["status"]["connectionDetails"] == expected
    assert data["spec"]["exposure"]["directPort"] == 30222
    _, desc = mesh.run("describe", "dp")
    assert desc["status"]["connectionDetails"] == expected


def test_directport_without_direct_port_uses_default(mesh):
    data = ok(create(mesh, "dpd", "  exposure:\n    type: DirectPort"))
    cd = data["status"]["connectionDetails"]
    assert set(cd) == {"host", "port", "protocol"}
    assert cd["host"] == "dpd"
    assert isinstance(cd["port"], int) and not isinstance(cd["port"], bool)
    assert cd["protocol"] == "https"


def test_directport_with_port_and_direct_port(mesh):
    data = ok(create(mesh, "dpp", "  exposure:\n    type: DirectPort\n    port: 11222\n    directPort: 31000"))
    assert data["status"]["connectionDetails"] == {"host": "dpp", "port": 31000, "protocol": "https"}
    assert data["spec"]["exposure"]["port"] == 11222


# ---------------------------------------------------------------- Balancer


def test_balancer_with_port(mesh):
    data = ok(create(mesh, "lb", "  exposure:\n    type: Balancer\n    port: 8443"))
    expected = {"host": "lb-external", "port": 8443, "protocol": "https"}
    assert data["status"]["connectionDetails"] == expected
    _, desc = mesh.run("describe", "lb")
    assert desc["status"]["connectionDetails"] == expected


def test_balancer_without_port_uses_default(mesh):
    data = ok(create(mesh, "lbd", "  exposure:\n    type: Balancer"))
    cd = data["status"]["connectionDetails"]
    assert set(cd) == {"host", "port", "protocol"}
    assert cd["host"] == "lbd-external"
    assert isinstance(cd["port"], int) and not isinstance(cd["port"], bool)
    assert cd["protocol"] == "https"
    # spec.exposure.port has a default; it should be consistent with the details
    assert data["spec"]["exposure"].get("port", cd["port"]) == cd["port"]


# ---------------------------------------------------------------- type errors


@pytest.mark.parametrize(
    "body",
    [
        "  exposure:\n    hostname: a.example.com",
        "  exposure:\n    type: null",
        '  exposure:\n    type: ""',
    ],
    ids=["missing", "null", "empty"],
)
def test_exposure_type_required(mesh, body):
    data = fail(create(mesh, "noty", body))
    assert ("spec.exposure.type", "required") in error_set(data)
    assert ("spec.exposure.type", "invalid") not in error_set(data)
    assert_not_created(mesh, "noty")


def test_exposure_type_required_only_error(mesh):
    data = fail(create(mesh, "noty2", '  exposure:\n    type: ""'))
    assert error_set(data) == {("spec.exposure.type", "required")}


@pytest.mark.parametrize("value", ["NodePort", "gateway", "Ingress"])
def test_exposure_type_invalid(mesh, value):
    data = fail(create(mesh, "badty", f"  exposure:\n    type: {value}"))
    assert error_set(data) == {("spec.exposure.type", "invalid")}
    assert_not_created(mesh, "badty")


# ---------------------------------------------------------------- forbidden fields


@pytest.mark.parametrize(
    "mode,extra,fields",
    [
        ("Gateway", "    port: 8443", ["spec.exposure.port"]),
        ("Gateway", "    directPort: 30000", ["spec.exposure.directPort"]),
        ("DirectPort", "    hostname: a.example.com", ["spec.exposure.hostname"]),
        ("DirectPort", "    annotations:\n      a: b", ["spec.exposure.annotations"]),
        ("Balancer", "    directPort: 30000", ["spec.exposure.directPort"]),
        ("Balancer", "    hostname: a.example.com", ["spec.exposure.hostname"]),
        ("Balancer", "    annotations:\n      a: b", ["spec.exposure.annotations"]),
    ],
)
def test_forbidden_fields_per_mode(mesh, mode, extra, fields):
    data = fail(create(mesh, "forb", f"  exposure:\n    type: {mode}\n{extra}"))
    assert error_set(data) == {(f, "forbidden") for f in fields}
    assert_not_created(mesh, "forb")


def test_multiple_forbidden_fields_sorted(mesh):
    body = (
        "  exposure:\n    type: Gateway\n    port: 1\n    directPort: 2\n    hostname: h.example.com"
    )
    data = fail(create(mesh, "forb2", body))
    assert error_set(data) == {
        ("spec.exposure.directPort", "forbidden"),
        ("spec.exposure.port", "forbidden"),
    }
    assert_sorted(data)


def test_errors_sorted_across_fields(mesh):
    body = "  instances: -1\n  exposure:\n    type: Balancer\n    hostname: x.example.com"
    data = fail(create(mesh, "srt", body))
    s = error_set(data)
    assert ("spec.exposure.hostname", "forbidden") in s
    assert ("spec.instances", "invalid") in s
    assert_sorted(data)


# ---------------------------------------------------------------- management


def test_management_enabled_has_admin_details(mesh):
    data = ok(create(mesh, "mg", "  management:\n    enabled: true"))
    expected = {"host": "mg-admin", "port": 9990, "protocol": "https"}
    assert data["status"]["managementConnectionDetails"] == expected
    assert data["spec"]["management"]["enabled"] is True
    assert "connectionDetails" not in data["status"]
    _, desc = mesh.run("describe", "mg")
    assert desc["status"]["managementConnectionDetails"] == expected


def test_management_disabled_by_default(mesh):
    data = ok(create(mesh, "mgd"))
    assert data["spec"].get("management", {}).get("enabled", False) is False
    assert "managementConnectionDetails" not in data["status"]


def test_management_explicitly_disabled(mesh):
    data = ok(create(mesh, "mgf", "  management:\n    enabled: false"))
    assert "managementConnectionDetails" not in data["status"]


def test_management_and_exposure_together(mesh):
    body = "  management:\n    enabled: true\n  exposure:\n    type: Balancer\n    port: 9000"
    data = ok(create(mesh, "both", body))
    assert data["status"]["connectionDetails"] == {"host": "both-external", "port": 9000, "protocol": "https"}
    assert data["status"]["managementConnectionDetails"] == {"host": "both-admin", "port": 9990, "protocol": "https"}


@pytest.mark.parametrize("old,new", [("true", "false"), ("false", "true")])
def test_management_enabled_immutable(mesh, old, new):
    ok(create(mesh, "imm", f"  management:\n    enabled: {old}"))
    data = fail(update(mesh, "imm", f"  management:\n    enabled: {new}"))
    assert error_set(data) == {("spec.management.enabled", "immutable")}
    assert messages(data, "spec.management.enabled", "immutable") == [
        "field 'spec.management.enabled' is immutable after creation"
    ]
    _, desc = mesh.run("describe", "imm")
    assert desc["spec"]["management"]["enabled"] is (old == "true")
    if old == "true":
        assert desc["status"]["managementConnectionDetails"]["host"] == "imm-admin"
    else:
        assert "managementConnectionDetails" not in desc["status"]


def test_management_enabled_default_then_enable_is_immutable(mesh):
    ok(create(mesh, "immd"))
    data = fail(update(mesh, "immd", "  management:\n    enabled: true"))
    assert error_set(data) == {("spec.management.enabled", "immutable")}


def test_management_same_value_update_allowed(mesh):
    ok(create(mesh, "same", "  management:\n    enabled: true"))
    ok(update(mesh, "same", "  management:\n    enabled: true\n  instances: 2"))
    _, desc = mesh.run("describe", "same")
    assert desc["spec"]["instances"] == 2
    assert desc["status"]["managementConnectionDetails"] == {
        "host": "same-admin", "port": 9990, "protocol": "https"
    }


# ---------------------------------------------------------------- update exposure


def test_update_adds_exposure(mesh):
    ok(create(mesh, "addx"))
    ok(update(mesh, "addx", "  exposure:\n    type: Balancer\n    port: 7000"))
    _, desc = mesh.run("describe", "addx")
    assert desc["status"]["connectionDetails"] == {"host": "addx-external", "port": 7000, "protocol": "https"}


def test_update_with_invalid_exposure_rejected(mesh):
    ok(create(mesh, "badx"))
    data = fail(update(mesh, "badx", "  exposure:\n    type: Bogus"))
    assert ("spec.exposure.type", "invalid") in error_set(data)
    _, desc = mesh.run("describe", "badx")
    assert "connectionDetails" not in desc["status"]


# ---------------------------------------------------------------- shell


def test_shell_missing_mesh(mesh):
    rc, data = mesh.run("shell", "ghost")
    assert rc != 0
    assert error_set(data) == {("metadata.name", "not_found")}


def test_shell_no_exposure_rejected(mesh):
    ok(create(mesh, "noexp", "  management:\n    enabled: true"))
    rc, data = mesh.run("shell", "noexp")
    assert rc != 0
    assert error_set(data) == {("spec.exposure", "invalid")}
    assert messages(data, "spec.exposure", "invalid") == ["mesh 'noexp' has no exposure configured"]


@pytest.mark.parametrize(
    "name,body,expected",
    [
        ("sg", GATEWAY_FULL, {"host": "mesh.example.com", "port": 443, "protocol": "https"}),
        ("sd", "  exposure:\n    type: DirectPort\n    directPort: 30123",
         {"host": "sd", "port": 30123, "protocol": "https"}),
        ("sb", "  exposure:\n    type: Balancer\n    port: 8443",
         {"host": "sb-external", "port": 8443, "protocol": "https"}),
    ],
)
def test_shell_outputs_connection_details_only(mesh, name, body, expected):
    ok(create(mesh, name, body))
    rc, data = mesh.run("shell", name)
    assert rc == 0, data
    assert data == expected


def test_shell_matches_describe_for_defaults(mesh):
    ok(create(mesh, "sdef", "  exposure:\n    type: Gateway"))
    _, desc = mesh.run("describe", "sdef")
    rc, data = mesh.run("shell", "sdef")
    assert rc == 0, data
    assert data == desc["status"]["connectionDetails"]
