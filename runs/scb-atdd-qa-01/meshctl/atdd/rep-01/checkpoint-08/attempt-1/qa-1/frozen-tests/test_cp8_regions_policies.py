"""Acceptance tests for checkpoint 8: multi-region topology, telemetry tags,
placement defaults, config bundle refresh tracking and extensions."""
import json

import pytest

from conftest import assert_ok, get_errors, has_error


# ---------------------------------------------------------------- helpers

def doc(name, spec_yaml=None, tags_yaml=None):
    text = f"metadata:\n  name: {name}\n"
    if tags_yaml is not None:
        body = "\n".join("    " + line for line in tags_yaml.strip("\n").splitlines())
        text += f"  tags:\n{body}\n"
    if spec_yaml is not None:
        body = "\n".join("  " + line for line in spec_yaml.strip("\n").splitlines())
        text += f"spec:\n{body}\n"
    return text


def ok(res):
    assert res.returncode == 0, res
    out = assert_ok(res)
    return {k: v for k, v in out.items() if k != "warnings"}


def ok_any_stderr(res):
    assert res.returncode == 0, res
    assert isinstance(res.json, dict), res
    assert "errors" not in res.json, res
    return res.json


def get_warnings(res):
    if isinstance(res.json, dict) and "warnings" in res.json:
        return res.json["warnings"]
    if res.stderr.strip():
        try:
            data = json.loads(res.stderr)
        except ValueError:
            return []
        if isinstance(data, dict) and "warnings" in data:
            return data["warnings"]
    return []


def failed(res):
    assert res.returncode != 0, res
    return get_errors(res)


def assert_not_stored(m, name):
    assert m.describe(name).returncode != 0


def conds(out):
    return [c["type"] for c in out["status"]["conditions"]]


LOCAL = "name: us-east\nexpose:\n  type: Internal"


def regions(local=LOCAL, extra=""):
    body = "\n".join("    " + l for l in local.strip("\n").splitlines())
    text = f"regions:\n  local:\n{body}"
    if extra:
        text += "\n" + "\n".join("  " + l for l in extra.strip("\n").splitlines())
    return text


KS = "secretRef: {s}\nalias: {a}\nfilename: {f}"


def keystore(key, secret="sec", alias="al", filename="ks.p12"):
    body = "\n".join("  " + l for l in KS.format(s=secret, a=alias, f=filename).splitlines())
    return f"{key}:\n{body}"


def encryption(*parts):
    lines = []
    for p in parts:
        lines.extend("  " + l for l in p.strip("\n").splitlines())
    return "encryption:\n" + "\n".join(lines) if lines else "encryption: {}"


DEFAULT_DISCOVERY = {
    "type": "relay",
    "heartbeat": {"enabled": True, "interval": 10000, "timeout": 30000},
}


# ---------------------------------------------------------------- always present

def test_placement_defaulted_when_omitted(mesh):
    out = ok(mesh.create(doc("p1")))
    assert out["spec"]["placement"] == {"affinity": {"type": "preferred", "scope": "node"}}
    assert ok(mesh.describe("p1"))["spec"]["placement"] == out["spec"]["placement"]


def test_telemetry_probe_default_enabled(mesh):
    out = ok(mesh.create(doc("t1")))
    assert out["status"]["telemetryProbe"] == {"enabled": True}
    assert ok(mesh.describe("t1"))["status"]["telemetryProbe"] == {"enabled": True}


# ---------------------------------------------------------------- tags & telemetry

def test_tags_persisted(mesh):
    tags = 'team: core\nenv: "prod"\nmesh.io/telemetry: "true"'
    out = ok(mesh.create(doc("tg", tags_yaml=tags)))
    expected = {"team": "core", "env": "prod", "mesh.io/telemetry": "true"}
    assert out["metadata"]["tags"] == expected
    assert ok(mesh.describe("tg"))["metadata"]["tags"] == expected


def test_telemetry_disabled(mesh):
    tags = 'mesh.io/telemetry: "false"\nmesh.io/targetLabels: "region,env"'
    out = ok(mesh.create(doc("td", tags_yaml=tags)))
    assert out["status"]["telemetryProbe"] == {"enabled": False}
    assert ok(mesh.describe("td"))["status"]["telemetryProbe"] == {"enabled": False}


def test_telemetry_explicit_true(mesh):
    out = ok(mesh.create(doc("te", tags_yaml='mesh.io/telemetry: "true"')))
    assert out["status"]["telemetryProbe"] == {"enabled": True}


def test_telemetry_single_label_category(mesh):
    out = ok(mesh.create(doc("tl", tags_yaml='mesh.io/targetLabels: "region,env"')))
    assert out["status"]["telemetryProbe"] == {
        "enabled": True, "labels": {"targetLabels": ["region", "env"]}}
    assert ok(mesh.describe("tl"))["status"]["telemetryProbe"] == out["status"]["telemetryProbe"]


def test_telemetry_all_label_categories_preserve_order(mesh):
    tags = ('mesh.io/targetLabels: "zeta,alpha"\n'
            'mesh.io/probeTargetLabels: "b,a,c"\n'
            'mesh.io/instanceLabels: "pod"')
    out = ok(mesh.create(doc("ta", tags_yaml=tags)))
    assert out["status"]["telemetryProbe"] == {
        "enabled": True,
        "labels": {
            "targetLabels": ["zeta", "alpha"],
            "probeTargetLabels": ["b", "a", "c"],
            "instanceLabels": ["pod"],
        },
    }


# ---------------------------------------------------------------- placement

def test_placement_explicit(mesh):
    spec = "placement:\n  affinity:\n    type: required\n    scope: zone"
    out = ok(mesh.create(doc("pe", spec)))
    assert out["spec"]["placement"] == {"affinity": {"type": "required", "scope": "zone"}}


def test_placement_partial_defaults(mesh):
    out = ok(mesh.create(doc("pp", "placement:\n  affinity:\n    scope: zone")))
    assert out["spec"]["placement"] == {"affinity": {"type": "preferred", "scope": "zone"}}
    out = ok(mesh.create(doc("pp2", "placement: {}")))
    assert out["spec"]["placement"] == {"affinity": {"type": "preferred", "scope": "node"}}


@pytest.mark.parametrize("spec,field", [
    ("placement: 5", "spec.placement"),
    ("placement: [a]", "spec.placement"),
    ("placement:\n  affinity: zone", "spec.placement.affinity"),
    ("placement:\n  affinity:\n    type: sometimes", "spec.placement.affinity.type"),
    ("placement:\n  affinity:\n    scope: region", "spec.placement.affinity.scope"),
])
def test_placement_invalid(mesh, spec, field):
    errors = failed(mesh.create(doc("pi", spec)))
    assert has_error(errors, field, "invalid"), errors
    assert_not_stored(mesh, "pi")


# ---------------------------------------------------------------- single region

def test_single_region_no_region_conditions(mesh):
    out = ok(mesh.create(doc("sr")))
    assert "regions" not in out["spec"]
    assert "DiscoveryRelayReady" not in conds(out)
    assert "RegionViewFormed" not in conds(out)


# ---------------------------------------------------------------- regions happy path

def test_regions_minimal_defaults(mesh):
    out = ok(mesh.create(doc("rg", regions())))
    local = out["spec"]["regions"]["local"]
    assert local["name"] == "us-east"
    assert local["expose"] == {"type": "Internal"}
    assert local["discovery"] == DEFAULT_DISCOVERY
    assert "maxRelayNodes" not in local
    assert "encryption" not in local
    assert ok(mesh.describe("rg"))["spec"]["regions"] == out["spec"]["regions"]


def test_regions_conditions_sorted_and_stable(mesh):
    out = ok(mesh.create(doc("rc", regions())))
    cs = out["status"]["conditions"]
    types = [c["type"] for c in cs]
    assert types == sorted(types)
    by = {c["type"]: c for c in cs}
    assert by["DiscoveryRelayReady"] == {"type": "DiscoveryRelayReady", "status": "False", "message": ""}
    assert by["RegionViewFormed"] == {"type": "RegionViewFormed", "status": "False", "message": ""}
    assert by["Healthy"]["status"] == "True"
    assert out["status"]["stable"] is True
    d = ok(mesh.describe("rc"))
    assert d["status"]["conditions"] == cs
    assert d["status"]["stable"] is True


@pytest.mark.parametrize("etype", ["Internal", "DirectPort", "Balancer"])
def test_regions_expose_types(mesh, etype):
    local = f"name: r1\nexpose:\n  type: {etype}"
    out = ok(mesh.create(doc("rx", regions(local))))
    assert out["spec"]["regions"]["local"]["expose"]["type"] == etype


def test_regions_max_relay_nodes(mesh):
    out = ok(mesh.create(doc("mr", regions(LOCAL + "\nmaxRelayNodes: 3"))))
    assert out["spec"]["regions"]["local"]["maxRelayNodes"] == 3


def test_regions_custom_discovery(mesh):
    local = LOCAL + ("\ndiscovery:\n  type: relay\n  heartbeat:\n"
                     "    enabled: true\n    interval: 5000\n    timeout: 6000")
    out = ok(mesh.create(doc("cd", regions(local))))
    d = out["spec"]["regions"]["local"]["discovery"]
    assert d["type"] == "relay"
    assert d["heartbeat"]["interval"] == 5000
    assert d["heartbeat"]["timeout"] == 6000


def test_regions_remotes_order_and_optional_fields(mesh):
    remotes = ("remotes:\n"
               "  - name: zz\n    url: https://zz.example\n"
               "  - name: aa\n    url: https://aa.example\n    credentialRef: cred\n"
               "    namespace: ns\n    clusterRef: cl")
    out = ok(mesh.create(doc("rm", regions(extra=remotes))))
    assert out["spec"]["regions"]["remotes"] == [
        {"name": "zz", "url": "https://zz.example"},
        {"name": "aa", "url": "https://aa.example", "credentialRef": "cred",
         "namespace": "ns", "clusterRef": "cl"},
    ]
    assert ok(mesh.describe("rm"))["spec"]["regions"]["remotes"] == out["spec"]["regions"]["remotes"]


def test_regions_empty_remotes(mesh):
    out = ok(mesh.create(doc("re", regions(extra="remotes: []"))))
    assert out["spec"]["regions"]["remotes"] == []


def test_regions_duplicate_remote(mesh):
    remotes = ("remotes:\n"
               "  - name: a\n    url: u1\n"
               "  - name: b\n    url: u2\n"
               "  - name: a\n    url: u3")
    errors = failed(mesh.create(doc("rd", regions(extra=remotes))))
    assert has_error(errors, "spec.regions.remotes[2].name", "duplicate"), errors
    assert not has_error(errors, "spec.regions.remotes[0].name", "duplicate"), errors
    assert_not_stored(mesh, "rd")


# ---------------------------------------------------------------- encryption

def test_encryption_full_with_default_protocol(mesh):
    enc = encryption(keystore("transportKeyStore"), keystore("relayKeyStore", "s2", "a2", "r.p12"),
                     keystore("trustStore", "s3", "a3", "t.p12"))
    out = ok(mesh.create(doc("en", regions(LOCAL + "\n" + enc))))
    e = out["spec"]["regions"]["local"]["encryption"]
    assert e["protocol"] == "TLSv1.3"
    assert e["transportKeyStore"] == {"secretRef": "sec", "alias": "al", "filename": "ks.p12"}
    assert e["relayKeyStore"] == {"secretRef": "s2", "alias": "a2", "filename": "r.p12"}
    assert e["trustStore"] == {"secretRef": "s3", "alias": "a3", "filename": "t.p12"}
    assert get_warnings(mesh.create(doc("en2", regions(LOCAL + "\n" + enc)))) == []


def test_encryption_explicit_protocol(mesh):
    enc = encryption("protocol: TLSv1.2", keystore("trustStore"))
    out = ok(mesh.create(doc("ep", regions(LOCAL + "\n" + enc))))
    assert out["spec"]["regions"]["local"]["encryption"]["protocol"] == "TLSv1.2"


def test_encryption_missing_truststore_warns(mesh):
    enc = encryption("protocol: TLSv1.3")
    res = mesh.create(doc("ew", regions(LOCAL + "\n" + enc)))
    out = ok_any_stderr(res)
    assert out["metadata"]["name"] == "ew"
    warns = get_warnings(res)
    assert warns, res
    assert ok(mesh.describe("ew"))["spec"]["regions"]["local"]["encryption"]["protocol"] == "TLSv1.3"


def test_gateway_requires_transport_keystore(mesh):
    local = "name: g\nexpose:\n  type: Gateway\n" + encryption(keystore("trustStore"))
    errors = failed(mesh.create(doc("gk", regions(local))))
    assert has_error(errors, "spec.regions.local.encryption.transportKeyStore", "required"), errors
    assert_not_stored(mesh, "gk")


def test_gateway_without_encryption_requires_transport_keystore(mesh):
    local = "name: g\nexpose:\n  type: Gateway"
    errors = failed(mesh.create(doc("gk2", regions(local))))
    assert has_error(errors, "spec.regions.local.encryption.transportKeyStore", "required"), errors


def test_gateway_with_transport_keystore_ok(mesh):
    local = "name: g\nexpose:\n  type: Gateway\n" + encryption(
        keystore("transportKeyStore"), keystore("trustStore"))
    out = ok(mesh.create(doc("gok", regions(local))))
    assert out["spec"]["regions"]["local"]["expose"]["type"] == "Gateway"


@pytest.mark.parametrize("store,missing", [
    ("transportKeyStore", "secretRef"),
    ("relayKeyStore", "alias"),
    ("trustStore", "filename"),
])
def test_keystore_missing_subfield(mesh, store, missing):
    vals = {"secretRef": "s", "alias": "a", "filename": "f"}
    vals.pop(missing)
    body = "\n".join(f"    {k}: {v}" for k, v in vals.items())
    enc = f"encryption:\n  {store}:\n{body}"
    if store != "trustStore":
        enc += "\n" + "\n".join("  " + l for l in keystore("trustStore").splitlines())
    errors = failed(mesh.create(doc("ks", regions(LOCAL + "\n" + enc))))
    assert has_error(errors, f"spec.regions.local.encryption.{store}.{missing}", "required"), errors


# ---------------------------------------------------------------- region validation

def test_regions_missing_local(mesh):
    errors = failed(mesh.create(doc("ml", "regions:\n  remotes: []")))
    assert has_error(errors, "spec.regions.local", "required"), errors
    assert_not_stored(mesh, "ml")


@pytest.mark.parametrize("local,field,type_", [
    ("expose:\n  type: Internal", "spec.regions.local.name", "required"),
    ("name: x", "spec.regions.local.expose.type", "required"),
    ("name: x\nexpose: {}", "spec.regions.local.expose.type", "required"),
    ("name: x\nexpose:\n  type: NodePort", "spec.regions.local.expose.type", "invalid"),
    (LOCAL + "\nmaxRelayNodes: 0", "spec.regions.local.maxRelayNodes", "invalid"),
    (LOCAL + "\nmaxRelayNodes: -2", "spec.regions.local.maxRelayNodes", "invalid"),
    (LOCAL + "\nmaxRelayNodes: null", "spec.regions.local.maxRelayNodes", "invalid"),
    (LOCAL + "\nmaxRelayNodes: \"3\"", "spec.regions.local.maxRelayNodes", "invalid"),
    (LOCAL + "\nmaxRelayNodes: 1.5", "spec.regions.local.maxRelayNodes", "invalid"),
    (LOCAL + "\nencryption:\n  protocol: TLSv1.1", "spec.regions.local.encryption.protocol", "invalid"),
    (LOCAL + "\nencryption: yes-please", "spec.regions.local.encryption", "invalid"),
    (LOCAL + "\nencryption: [a]", "spec.regions.local.encryption", "invalid"),
    (LOCAL + "\ndiscovery: relay", "spec.regions.local.discovery", "invalid"),
    (LOCAL + "\ndiscovery:\n  type: dns", "spec.regions.local.discovery.type", "invalid"),
    (LOCAL + "\ndiscovery:\n  type: relay\n  heartbeat:\n    interval: 30000\n    timeout: 30000",
     "spec.regions.local.discovery.heartbeat", "invalid"),
    (LOCAL + "\ndiscovery:\n  type: relay\n  heartbeat:\n    interval: 50000\n    timeout: 1000",
     "spec.regions.local.discovery.heartbeat", "invalid"),
])
def test_regions_local_invalid(mesh, local, field, type_):
    errors = failed(mesh.create(doc("bad", regions(local))))
    assert has_error(errors, field, type_), errors
    assert_not_stored(mesh, "bad")


# ---------------------------------------------------------------- configBundleRef

def test_config_bundle_ref_create_no_refresh(mesh):
    out = ok(mesh.create(doc("cb", "configBundleRef: bundle-a")))
    assert out["spec"]["configBundleRef"] == "bundle-a"
    assert "configRefresh" not in out["status"]


def test_config_bundle_ref_create_invalid(mesh):
    errors = failed(mesh.create(doc("cbi", "configBundleRef: 42")))
    assert has_error(errors, "spec.configBundleRef", "invalid"), errors
    assert_not_stored(mesh, "cbi")


def test_config_bundle_ref_change(mesh):
    ok(mesh.create(doc("cc", "configBundleRef: a")))
    out = ok(mesh.update(doc("cc", "configBundleRef: b")))
    assert out["spec"]["configBundleRef"] == "b"
    assert out["status"]["configRefresh"] == {"currentRef": "b", "pending": True, "previousRef": "a"}
    d = ok(mesh.describe("cc"))
    assert "configRefresh" not in d["status"]
    assert d["spec"]["configBundleRef"] == "b"


def test_config_bundle_ref_first_value(mesh):
    ok(mesh.create(doc("cf")))
    out = ok(mesh.update(doc("cf", "configBundleRef: first")))
    assert out["status"]["configRefresh"] == {"currentRef": "first", "pending": True,
                                              "previousRef": None}
    assert "configRefresh" not in ok(mesh.describe("cf"))["status"]


def test_config_bundle_ref_cleared_with_null(mesh):
    ok(mesh.create(doc("cn", "configBundleRef: a")))
    out = ok(mesh.update(doc("cn", "configBundleRef: null")))
    assert "configBundleRef" not in out["spec"]
    assert out["status"]["configRefresh"] == {"currentRef": None, "pending": True, "previousRef": "a"}
    d = ok(mesh.describe("cn"))
    assert "configBundleRef" not in d["spec"]
    assert "configRefresh" not in d["status"]


def test_config_bundle_ref_omitted_keeps_value(mesh):
    ok(mesh.create(doc("ck", "configBundleRef: a")))
    out = ok(mesh.update(doc("ck", "instances: 1")))
    assert out["spec"]["configBundleRef"] == "a"
    assert "configRefresh" not in out["status"]
    assert ok(mesh.describe("ck"))["spec"]["configBundleRef"] == "a"


def test_config_bundle_ref_same_value_no_refresh(mesh):
    ok(mesh.create(doc("cs", "configBundleRef: a")))
    out = ok(mesh.update(doc("cs", "configBundleRef: a")))
    assert "configRefresh" not in out["status"]


def test_config_refresh_only_in_changing_update(mesh):
    ok(mesh.create(doc("co", "configBundleRef: a")))
    assert "configRefresh" in ok(mesh.update(doc("co", "configBundleRef: b")))["status"]
    out = ok(mesh.update(doc("co", "instances: 1")))
    assert "configRefresh" not in out["status"]


# ---------------------------------------------------------------- extensions

def test_extensions_order_and_optional_integrity(mesh):
    spec = ("extensions:\n"
            "  - url: https://x.example/ext.jar\n    integrity: sha256-abc\n"
            "  - artifact: org:ext:1.0\n"
            "  - url: https://y.example/a.jar")
    out = ok(mesh.create(doc("ex", spec)))
    expected = [
        {"url": "https://x.example/ext.jar", "integrity": "sha256-abc"},
        {"artifact": "org:ext:1.0"},
        {"url": "https://y.example/a.jar"},
    ]
    assert out["spec"]["extensions"] == expected
    assert ok(mesh.describe("ex"))["spec"]["extensions"] == expected


@pytest.mark.parametrize("entry", [
    "url: u\n    artifact: a",
    "integrity: sha",
])
def test_extensions_invalid_entry(mesh, entry):
    spec = f"extensions:\n  - url: ok\n  - {entry}"
    res = mesh.create(doc("exi", spec))
    errors = failed(res)
    matches = [e for e in errors if e["field"] == "spec.extensions[1]" and e["type"] == "invalid"]
    assert matches, errors
    assert matches[0]["message"] == "exactly one of 'url' or 'artifact' must be set"
    assert not has_error(errors, "spec.extensions[0]", "invalid"), errors
    assert_not_stored(mesh, "exi")


# ---------------------------------------------------------------- migration restriction

MSG = "LiveMigration strategy is not supported with multi-region topology"


def test_livemigration_with_object_regions_rejected_on_create(mesh):
    spec = regions() + "\nmigration:\n  strategy: LiveMigration"
    errors = failed(mesh.create(doc("lm", spec)))
    assert any(e["field"] == "spec.migration.strategy" and e["type"] == "invalid"
               and e["message"] == MSG for e in errors), errors
    assert_not_stored(mesh, "lm")


def test_livemigration_with_object_regions_rejected_on_update(mesh):
    created = ok(mesh.create(doc("lu", regions())))
    errors = failed(mesh.update(doc("lu", "migration:\n  strategy: LiveMigration")))
    assert any(e["field"] == "spec.migration.strategy" and e["type"] == "invalid"
               and e["message"] == MSG for e in errors), errors
    assert ok(mesh.describe("lu")) == created
