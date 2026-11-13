"""Acceptance tests: network exposure, connection details, management endpoint
and `mesh shell`."""

import json

import pytest

from conftest import errors_of, has_error


def doc(name, spec_lines=""):
    if spec_lines:
        return f"metadata:\n  name: {name}\nspec:\n{spec_lines}"
    return f"metadata:\n  name: {name}\n"


def ok(out):
    assert isinstance(out, dict) and "errors" not in out, out
    return out


def update(cli, text):
    path = cli.write(text)
    return cli.json("mesh", "update", "-f", str(path))


def describe(cli, name):
    return cli.json("mesh", "describe", name)


def shell(cli, *args):
    proc = cli.run("mesh", "shell", *args)
    assert proc.stderr == "", proc.stderr
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        pytest.fail(f"stdout is not JSON: {proc.stdout!r}")
    return proc, data


def assert_sorted(out):
    errs = errors_of(out)
    keys = [(e["field"], e["type"]) for e in errs]
    assert keys == sorted(keys), keys


def check_details(d):
    assert set(d) == {"host", "port", "protocol"}, d
    assert isinstance(d["host"], str) and d["host"], d
    assert isinstance(d["port"], int) and not isinstance(d["port"], bool), d
    assert d["protocol"] == "https"


# ---------------------------------------------------------------- no exposure

def test_no_exposure_no_connection_details(cli):
    out = ok(cli.create(doc("plain")))
    assert "connectionDetails" not in out["status"]
    d = ok(describe(cli, "plain"))
    assert "connectionDetails" not in d["status"]


# ---------------------------------------------------------------- Gateway

def test_gateway_with_hostname(cli):
    out = ok(cli.create(doc("gw", (
        "  exposure:\n"
        "    type: Gateway\n"
        "    hostname: mesh.example.com\n"
    ))))
    assert out["spec"]["exposure"]["type"] == "Gateway"
    assert out["spec"]["exposure"]["hostname"] == "mesh.example.com"
    cd = out["status"]["connectionDetails"]
    check_details(cd)
    assert cd == {"host": "mesh.example.com", "port": 443, "protocol": "https"}
    d = ok(describe(cli, "gw"))
    assert d["status"]["connectionDetails"] == cd
    assert d["spec"]["exposure"] == out["spec"]["exposure"]


def test_gateway_without_hostname_uses_default_host(cli):
    out = ok(cli.create(doc("gw2", "  exposure:\n    type: Gateway\n")))
    cd = out["status"]["connectionDetails"]
    check_details(cd)
    assert cd["port"] == 443
    assert ok(describe(cli, "gw2"))["status"]["connectionDetails"] == cd


def test_gateway_annotations_preserved(cli):
    out = ok(cli.create(doc("gwa", (
        "  exposure:\n"
        "    type: Gateway\n"
        "    hostname: a.example.org\n"
        "    annotations:\n"
        "      ingress.example/class: public\n"
        "      team: core\n"
    ))))
    ann = {"ingress.example/class": "public", "team": "core"}
    assert out["spec"]["exposure"]["annotations"] == ann
    assert ok(describe(cli, "gwa"))["spec"]["exposure"]["annotations"] == ann


@pytest.mark.parametrize("field,value", [("port", "8443"), ("directPort", "30001")])
def test_gateway_forbidden_fields(cli, field, value):
    out = cli.create(doc("gwf", (
        "  exposure:\n"
        "    type: Gateway\n"
        f"    {field}: {value}\n"
    )))
    assert has_error(out, f"spec.exposure.{field}", "forbidden"), out
    assert has_error(describe(cli, "gwf"), "metadata.name", "not_found")


# ---------------------------------------------------------------- DirectPort

def test_directport_with_direct_port(cli):
    out = ok(cli.create(doc("dp", (
        "  exposure:\n"
        "    type: DirectPort\n"
        "    directPort: 30222\n"
    ))))
    cd = out["status"]["connectionDetails"]
    assert cd == {"host": "dp", "port": 30222, "protocol": "https"}
    assert ok(describe(cli, "dp"))["status"]["connectionDetails"] == cd


def test_directport_default_port(cli):
    out = ok(cli.create(doc("dpd", "  exposure:\n    type: DirectPort\n")))
    cd = out["status"]["connectionDetails"]
    check_details(cd)
    assert cd["host"] == "dpd"
    assert isinstance(out["spec"]["exposure"]["port"], int)


@pytest.mark.parametrize("field,value", [
    ("hostname", "x.example.com"),
    ("annotations", "{a: b}"),
])
def test_directport_forbidden_fields(cli, field, value):
    out = cli.create(doc("dpf", (
        "  exposure:\n"
        "    type: DirectPort\n"
        f"    {field}: {value}\n"
    )))
    assert has_error(out, f"spec.exposure.{field}", "forbidden"), out


# ---------------------------------------------------------------- Balancer

def test_balancer_with_port(cli):
    out = ok(cli.create(doc("lb", (
        "  exposure:\n"
        "    type: Balancer\n"
        "    port: 11223\n"
    ))))
    assert out["spec"]["exposure"]["port"] == 11223
    cd = out["status"]["connectionDetails"]
    assert cd == {"host": "lb-external", "port": 11223, "protocol": "https"}
    assert ok(describe(cli, "lb"))["status"]["connectionDetails"] == cd


def test_balancer_default_port(cli):
    out = ok(cli.create(doc("lbd", "  exposure:\n    type: Balancer\n")))
    cd = out["status"]["connectionDetails"]
    check_details(cd)
    assert cd["host"] == "lbd-external"
    port = out["spec"]["exposure"]["port"]
    assert isinstance(port, int)
    assert cd["port"] == port


@pytest.mark.parametrize("field,value", [
    ("hostname", "x.example.com"),
    ("annotations", "{a: b}"),
    ("directPort", "30001"),
])
def test_balancer_forbidden_fields(cli, field, value):
    out = cli.create(doc("lbf", (
        "  exposure:\n"
        "    type: Balancer\n"
        f"    {field}: {value}\n"
    )))
    assert has_error(out, f"spec.exposure.{field}", "forbidden"), out


def test_multiple_forbidden_fields_sorted(cli):
    out = cli.create(doc("lbm", (
        "  exposure:\n"
        "    type: Balancer\n"
        "    hostname: h.example.com\n"
        "    directPort: 30001\n"
        "    annotations:\n      a: b\n"
    )))
    assert has_error(out, "spec.exposure.hostname", "forbidden"), out
    assert has_error(out, "spec.exposure.directPort", "forbidden"), out
    assert has_error(out, "spec.exposure.annotations", "forbidden"), out
    assert_sorted(out)


# ---------------------------------------------------------------- type

@pytest.mark.parametrize("type_line", [
    "    hostname: a.example.com\n",
    "    type:\n",
    "    type: ''\n",
])
def test_exposure_type_required(cli, type_line):
    out = cli.create(doc("tr", "  exposure:\n" + type_line))
    assert has_error(out, "spec.exposure.type", "required"), out
    assert has_error(describe(cli, "tr"), "metadata.name", "not_found")


@pytest.mark.parametrize("value", ["NodePort", "gateway", "Ingress"])
def test_exposure_type_invalid(cli, value):
    out = cli.create(doc("ti", f"  exposure:\n    type: {value}\n"))
    assert has_error(out, "spec.exposure.type", "invalid"), out


def test_exposure_errors_sorted_with_other_errors(cli):
    out = cli.create(doc("se", (
        "  instances: -1\n"
        "  exposure:\n"
        "    type: Nope\n"
    )))
    assert has_error(out, "spec.exposure.type", "invalid"), out
    assert has_error(out, "spec.instances", "invalid"), out
    assert_sorted(out)


# ---------------------------------------------------------------- update

def test_update_adds_exposure(cli):
    ok(cli.create(doc("ua")))
    out = ok(update(cli, doc("ua", "  exposure:\n    type: Balancer\n    port: 12000\n")))
    assert out["status"]["connectionDetails"] == {
        "host": "ua-external", "port": 12000, "protocol": "https"}
    d = ok(describe(cli, "ua"))
    assert d["status"]["connectionDetails"] == out["status"]["connectionDetails"]


def test_update_keeps_exposure_when_omitted(cli):
    ok(cli.create(doc("uk", "  exposure:\n    type: DirectPort\n    directPort: 30500\n")))
    ok(update(cli, doc("uk", "  instances: 2\n")))
    d = ok(describe(cli, "uk"))
    assert d["status"]["connectionDetails"] == {
        "host": "uk", "port": 30500, "protocol": "https"}


def test_update_forbidden_exposure_field_rejected(cli):
    ok(cli.create(doc("uf", "  exposure:\n    type: Balancer\n")))
    out = update(cli, doc("uf", "  exposure:\n    hostname: h.example.com\n"))
    assert has_error(out, "spec.exposure.hostname", "forbidden"), out
    d = ok(describe(cli, "uf"))
    assert "hostname" not in d["spec"]["exposure"]


# ---------------------------------------------------------------- management

def test_management_default_disabled(cli):
    out = ok(cli.create(doc("md")))
    assert out["spec"]["management"]["enabled"] is False
    assert "managementConnectionDetails" not in out["status"]


def test_management_enabled(cli):
    out = ok(cli.create(doc("me", "  management:\n    enabled: true\n")))
    assert out["spec"]["management"]["enabled"] is True
    expected = {"host": "me-admin", "port": 9990, "protocol": "https"}
    assert out["status"]["managementConnectionDetails"] == expected
    d = ok(describe(cli, "me"))
    assert d["status"]["managementConnectionDetails"] == expected
    # management endpoint is independent from exposure
    assert "connectionDetails" not in d["status"]


def test_management_with_exposure(cli):
    out = ok(cli.create(doc("mx", (
        "  management:\n    enabled: true\n"
        "  exposure:\n    type: DirectPort\n    directPort: 30123\n"
    ))))
    assert out["status"]["managementConnectionDetails"] == {
        "host": "mx-admin", "port": 9990, "protocol": "https"}
    assert out["status"]["connectionDetails"] == {
        "host": "mx", "port": 30123, "protocol": "https"}


@pytest.mark.parametrize("before,after", [("false", "true"), ("true", "false")])
def test_management_immutable(cli, before, after):
    ok(cli.create(doc("mi", f"  management:\n    enabled: {before}\n")))
    out = update(cli, doc("mi", f"  management:\n    enabled: {after}\n"))
    errs = errors_of(out)
    match = [e for e in errs if e["field"] == "spec.management.enabled"]
    assert match, out
    assert match[0]["type"] == "immutable"
    assert match[0]["message"] == "field 'spec.management.enabled' is immutable after creation"
    d = ok(describe(cli, "mi"))
    assert d["spec"]["management"]["enabled"] is (before == "true")


def test_management_immutable_from_default(cli):
    ok(cli.create(doc("mid")))
    out = update(cli, doc("mid", "  management:\n    enabled: true\n"))
    assert has_error(out, "spec.management.enabled", "immutable"), out
    d = ok(describe(cli, "mid"))
    assert d["spec"]["management"]["enabled"] is False
    assert "managementConnectionDetails" not in d["status"]


def test_management_same_value_update_ok(cli):
    ok(cli.create(doc("ms", "  management:\n    enabled: true\n")))
    out = ok(update(cli, doc("ms", "  management:\n    enabled: true\n  instances: 2\n")))
    assert out["spec"]["management"]["enabled"] is True
    assert out["status"]["managementConnectionDetails"]["host"] == "ms-admin"


def test_management_omitted_on_update_keeps_value(cli):
    ok(cli.create(doc("mo", "  management:\n    enabled: true\n")))
    out = ok(update(cli, doc("mo", "  instances: 3\n")))
    assert out["spec"]["management"]["enabled"] is True
    assert out["status"]["managementConnectionDetails"] == {
        "host": "mo-admin", "port": 9990, "protocol": "https"}


# ---------------------------------------------------------------- mesh shell

def test_shell_balancer(cli):
    ok(cli.create(doc("sh", "  exposure:\n    type: Balancer\n    port: 11500\n")))
    proc, data = shell(cli, "sh")
    assert proc.returncode == 0, proc.stdout
    assert data == {"host": "sh-external", "port": 11500, "protocol": "https"}


def test_shell_gateway(cli):
    ok(cli.create(doc("shg", "  exposure:\n    type: Gateway\n    hostname: g.example.net\n")))
    proc, data = shell(cli, "shg")
    assert proc.returncode == 0, proc.stdout
    assert data == {"host": "g.example.net", "port": 443, "protocol": "https"}


def test_shell_matches_describe(cli):
    ok(cli.create(doc("shd", "  exposure:\n    type: DirectPort\n")))
    proc, data = shell(cli, "shd")
    assert proc.returncode == 0, proc.stdout
    assert data == ok(describe(cli, "shd"))["status"]["connectionDetails"]
    assert "metadata" not in data and "spec" not in data and "status" not in data


def test_shell_not_found(cli):
    proc, data = shell(cli, "ghost")
    assert proc.returncode != 0
    assert has_error(data, "metadata.name", "not_found"), data


def test_shell_no_exposure(cli):
    ok(cli.create(doc("noexp", "  management:\n    enabled: true\n")))
    proc, data = shell(cli, "noexp")
    assert proc.returncode != 0
    errs = errors_of(data)
    assert errs == [{
        "field": "spec.exposure",
        "message": "mesh 'noexp' has no exposure configured",
        "type": "invalid",
    }], errs
