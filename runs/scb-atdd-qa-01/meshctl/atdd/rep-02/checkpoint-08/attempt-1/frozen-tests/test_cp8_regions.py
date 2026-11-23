"""Checkpoint 8: regions, telemetry tags, placement, config bundle refresh, extensions."""
import pytest

from conftest import error_set

_counter = {"n": 0}

LIVE_MSG = "LiveMigration strategy is not supported with multi-region topology"
EXT_MSG = "exactly one of 'url' or 'artifact' must be set"
DEFAULT_PLACEMENT = {"affinity": {"type": "preferred", "scope": "node"}}
DEFAULT_DISCOVERY = {
    "type": "relay",
    "heartbeat": {"enabled": True, "interval": 10000, "timeout": 30000},
}

LOCAL_MIN = """  regions:
    local:
      name: us-east
      expose:
        type: Internal
"""


def doc(name, body="  {}", meta=""):
    return f"metadata:\n  name: {name}\n{meta}spec:\n{body}\n"


def create(mesh, name, body="  {}", meta=""):
    _counter["n"] += 1
    return mesh.create(doc(name, body, meta), filename=f"c{_counter['n']}.yaml")


def update(mesh, name, body="  {}", meta=""):
    _counter["n"] += 1
    path = mesh.write(f"u{_counter['n']}.yaml", doc(name, body, meta))
    return mesh.run("update", "-f", str(path))


def ok(rc_data):
    rc, data = rc_data
    assert rc == 0, data
    assert "errors" not in data, data
    return data


def fail(rc_data):
    rc, data = rc_data
    assert rc != 0, data
    error_set(data)
    return data


def messages(data, field, type_):
    return [e["message"] for e in data["errors"] if e["field"] == field and e["type"] == type_]


def conds(data):
    return {c["type"]: c for c in data["status"]["conditions"]}


def describe(mesh, name):
    rc, data = mesh.run("describe", name)
    assert rc == 0, data
    return data


def assert_not_created(mesh, name):
    rc, data = mesh.run("describe", name)
    assert rc != 0, data
    assert error_set(data) == {("metadata.name", "not_found")}


def local(expose="Internal", extra=""):
    body = f"  regions:\n    local:\n      name: us-east\n      expose:\n        type: {expose}\n"
    return body + extra


KS = "{secretRef: s1, alias: a1, filename: f1.p12}"


# ---------------------------------------------------------------- always-present output


def test_placement_and_telemetry_present_by_default(mesh):
    data = ok(create(mesh, "plain"))
    assert data["spec"]["placement"] == DEFAULT_PLACEMENT
    assert data["status"]["telemetryProbe"] == {"enabled": True}
    desc = describe(mesh, "plain")
    assert desc["spec"]["placement"] == DEFAULT_PLACEMENT
    assert desc["status"]["telemetryProbe"] == {"enabled": True}


def test_single_region_has_no_region_conditions(mesh):
    data = ok(create(mesh, "single"))
    assert "regions" not in data["spec"]
    c = conds(data)
    assert "DiscoveryRelayReady" not in c
    assert "RegionViewFormed" not in c


# ---------------------------------------------------------------- tags


def test_tags_persisted(mesh):
    meta = '  tags:\n    team: platform\n    "example.io/owner": alice\n'
    data = ok(create(mesh, "tagged", meta=meta))
    assert data["metadata"]["tags"] == {"team": "platform", "example.io/owner": "alice"}
    desc = describe(mesh, "tagged")
    assert desc["metadata"]["tags"] == {"team": "platform", "example.io/owner": "alice"}


# ---------------------------------------------------------------- telemetry


def test_telemetry_explicit_true_without_labels(mesh):
    data = ok(create(mesh, "t1", meta='  tags:\n    mesh.io/telemetry: "true"\n'))
    assert data["status"]["telemetryProbe"] == {"enabled": True}


def test_telemetry_disabled(mesh):
    meta = '  tags:\n    mesh.io/telemetry: "false"\n    mesh.io/targetLabels: "region,env"\n'
    data = ok(create(mesh, "t2", meta=meta))
    assert data["status"]["telemetryProbe"] == {"enabled": False}
    assert describe(mesh, "t2")["status"]["telemetryProbe"] == {"enabled": False}


def test_telemetry_single_label_category(mesh):
    meta = '  tags:\n    mesh.io/targetLabels: "region,env"\n'
    data = ok(create(mesh, "t3", meta=meta))
    assert data["status"]["telemetryProbe"] == {
        "enabled": True,
        "labels": {"targetLabels": ["region", "env"]},
    }


def test_telemetry_all_label_categories_preserve_order(mesh):
    meta = (
        "  tags:\n"
        '    mesh.io/telemetry: "true"\n'
        '    mesh.io/targetLabels: "zeta,alpha"\n'
        '    mesh.io/probeTargetLabels: "b,a,c"\n'
        '    mesh.io/instanceLabels: "pod"\n'
    )
    data = ok(create(mesh, "t4", meta=meta))
    expected = {
        "enabled": True,
        "labels": {
            "targetLabels": ["zeta", "alpha"],
            "probeTargetLabels": ["b", "a", "c"],
            "instanceLabels": ["pod"],
        },
    }
    assert data["status"]["telemetryProbe"] == expected
    assert describe(mesh, "t4")["status"]["telemetryProbe"] == expected


# ---------------------------------------------------------------- placement


def test_placement_explicit_values(mesh):
    body = "  placement:\n    affinity:\n      type: required\n      scope: zone"
    data = ok(create(mesh, "pl", body))
    assert data["spec"]["placement"] == {"affinity": {"type": "required", "scope": "zone"}}
    assert describe(mesh, "pl")["spec"]["placement"] == {"affinity": {"type": "required", "scope": "zone"}}


def test_placement_partial_defaults(mesh):
    data = ok(create(mesh, "pl2", "  placement:\n    affinity:\n      scope: zone"))
    assert data["spec"]["placement"] == {"affinity": {"type": "preferred", "scope": "zone"}}
    data = ok(create(mesh, "pl3", "  placement: {}"))
    assert data["spec"]["placement"] == DEFAULT_PLACEMENT


@pytest.mark.parametrize(
    "body,field",
    [
        ("  placement: 5", "spec.placement"),
        ("  placement:\n    - a", "spec.placement"),
        ("  placement:\n    affinity: hard", "spec.placement.affinity"),
        ("  placement:\n    affinity:\n      type: soft", "spec.placement.affinity.type"),
        ("  placement:\n    affinity:\n      scope: rack", "spec.placement.affinity.scope"),
    ],
)
def test_placement_invalid(mesh, body, field):
    data = fail(create(mesh, "plbad", body))
    assert (field, "invalid") in error_set(data)
    assert_not_created(mesh, "plbad")


# ---------------------------------------------------------------- regions: basics


def test_regions_minimal_defaults_and_conditions(mesh):
    data = ok(create(mesh, "mr", LOCAL_MIN))
    loc = data["spec"]["regions"]["local"]
    assert loc["name"] == "us-east"
    assert loc["expose"]["type"] == "Internal"
    assert "maxRelayNodes" not in loc
    assert "encryption" not in loc
    assert loc["discovery"] == DEFAULT_DISCOVERY
    c = conds(data)
    assert c["DiscoveryRelayReady"] == {"type": "DiscoveryRelayReady", "status": "False", "message": ""}
    assert c["RegionViewFormed"] == {"type": "RegionViewFormed", "status": "False", "message": ""}
    types = [x["type"] for x in data["status"]["conditions"]]
    assert types == sorted(types)
    assert data["status"]["stable"] is True
    desc = describe(mesh, "mr")
    assert desc["spec"]["regions"]["local"]["discovery"] == DEFAULT_DISCOVERY
    dtypes = [x["type"] for x in desc["status"]["conditions"]]
    assert "DiscoveryRelayReady" in dtypes and "RegionViewFormed" in dtypes
    assert dtypes == sorted(dtypes)
    assert desc["status"]["stable"] is True


@pytest.mark.parametrize("expose", ["Internal", "DirectPort", "Balancer"])
def test_regions_expose_types_accepted(mesh, expose):
    data = ok(create(mesh, "ex", local(expose)))
    assert data["spec"]["regions"]["local"]["expose"]["type"] == expose


def test_regions_max_relay_nodes(mesh):
    data = ok(create(mesh, "relay", local(extra="      maxRelayNodes: 3\n")))
    assert data["spec"]["regions"]["local"]["maxRelayNodes"] == 3


@pytest.mark.parametrize("value", ["0", "-1", "null", '"3"', "1.5", "true"])
def test_regions_max_relay_nodes_invalid(mesh, value):
    data = fail(create(mesh, "relaybad", local(extra=f"      maxRelayNodes: {value}\n")))
    assert ("spec.regions.local.maxRelayNodes", "invalid") in error_set(data)
    assert_not_created(mesh, "relaybad")


def test_regions_missing_local(mesh):
    data = fail(create(mesh, "noloc", "  regions:\n    remotes: []"))
    assert ("spec.regions.local", "required") in error_set(data)
    assert_not_created(mesh, "noloc")


def test_regions_missing_name_and_expose(mesh):
    data = fail(create(mesh, "nn", "  regions:\n    local:\n      maxRelayNodes: 2"))
    errs = error_set(data)
    assert ("spec.regions.local.name", "required") in errs
    assert ("spec.regions.local.expose.type", "required") in errs


def test_regions_empty_name_required(mesh):
    body = '  regions:\n    local:\n      name: ""\n      expose:\n        type: Internal'
    data = fail(create(mesh, "en", body))
    assert ("spec.regions.local.name", "required") in error_set(data)


def test_regions_invalid_expose_type(mesh):
    data = fail(create(mesh, "badexp", local("NodePort")))
    assert ("spec.regions.local.expose.type", "invalid") in error_set(data)
    assert_not_created(mesh, "badexp")


# ---------------------------------------------------------------- regions: encryption


def test_encryption_defaults_protocol_and_warns_without_truststore(mesh):
    extra = f"      encryption:\n        relayKeyStore: {KS}\n"
    data = ok(create(mesh, "enc", local(extra=extra)))
    enc = data["spec"]["regions"]["local"]["encryption"]
    assert enc["protocol"] == "TLSv1.3"
    assert enc["relayKeyStore"] == {"secretRef": "s1", "alias": "a1", "filename": "f1.p12"}
    assert "transportKeyStore" not in enc
    assert "trustStore" not in enc
    warnings = data.get("warnings")
    assert isinstance(warnings, list) and warnings, data
    assert any(w["field"].startswith("spec.regions.local.encryption") for w in warnings), warnings
    for w in warnings:
        assert isinstance(w.get("message"), str) and w["message"]
    # persisted despite warning
    assert describe(mesh, "enc")["spec"]["regions"]["local"]["encryption"]["protocol"] == "TLSv1.3"


def test_encryption_with_truststore_no_warning(mesh):
    extra = f"      encryption:\n        protocol: TLSv1.2\n        trustStore: {KS}\n"
    data = ok(create(mesh, "enc2", local(extra=extra)))
    enc = data["spec"]["regions"]["local"]["encryption"]
    assert enc["protocol"] == "TLSv1.2"
    assert enc["trustStore"] == {"secretRef": "s1", "alias": "a1", "filename": "f1.p12"}
    assert data.get("warnings", []) == []


def test_no_encryption_no_warning(mesh):
    data = ok(create(mesh, "noenc", LOCAL_MIN))
    assert data.get("warnings", []) == []


def test_gateway_requires_transport_keystore(mesh):
    data = fail(create(mesh, "gw", local("Gateway", f"      encryption:\n        trustStore: {KS}\n")))
    assert ("spec.regions.local.encryption.transportKeyStore", "required") in error_set(data)
    assert_not_created(mesh, "gw")


def test_gateway_without_encryption_requires_transport_keystore(mesh):
    data = fail(create(mesh, "gw0", local("Gateway")))
    assert ("spec.regions.local.encryption.transportKeyStore", "required") in error_set(data)


def test_gateway_with_transport_keystore_accepted(mesh):
    extra = f"      encryption:\n        transportKeyStore: {KS}\n        trustStore: {KS}\n"
    data = ok(create(mesh, "gwok", local("Gateway", extra)))
    enc = data["spec"]["regions"]["local"]["encryption"]
    assert enc["transportKeyStore"] == {"secretRef": "s1", "alias": "a1", "filename": "f1.p12"}
    assert data["spec"]["regions"]["local"]["expose"]["type"] == "Gateway"


def test_encryption_invalid_protocol(mesh):
    extra = f"      encryption:\n        protocol: TLSv1.1\n        trustStore: {KS}\n"
    data = fail(create(mesh, "proto", local(extra=extra)))
    assert ("spec.regions.local.encryption.protocol", "invalid") in error_set(data)


def test_encryption_non_object(mesh):
    data = fail(create(mesh, "encstr", local(extra="      encryption: tls\n")))
    assert ("spec.regions.local.encryption", "invalid") in error_set(data)


def test_keystore_missing_subfields(mesh):
    extra = "      encryption:\n        trustStore: {secretRef: s1}\n"
    data = fail(create(mesh, "ksmiss", local(extra=extra)))
    errs = error_set(data)
    assert ("spec.regions.local.encryption.trustStore.alias", "required") in errs
    assert ("spec.regions.local.encryption.trustStore.filename", "required") in errs
    assert ("spec.regions.local.encryption.trustStore.secretRef", "required") not in errs


# ---------------------------------------------------------------- regions: discovery


def test_discovery_explicit(mesh):
    extra = (
        "      discovery:\n        type: relay\n        heartbeat:\n"
        "          enabled: false\n          interval: 5000\n          timeout: 20000\n"
    )
    data = ok(create(mesh, "disc", local(extra=extra)))
    assert data["spec"]["regions"]["local"]["discovery"] == {
        "type": "relay",
        "heartbeat": {"enabled": False, "interval": 5000, "timeout": 20000},
    }


def test_discovery_invalid_type(mesh):
    data = fail(create(mesh, "dt", local(extra="      discovery:\n        type: gossip\n")))
    assert ("spec.regions.local.discovery.type", "invalid") in error_set(data)
    assert_not_created(mesh, "dt")


def test_discovery_non_object(mesh):
    data = fail(create(mesh, "dno", local(extra="      discovery: relay\n")))
    assert ("spec.regions.local.discovery", "invalid") in error_set(data)


@pytest.mark.parametrize("interval,timeout", [(30000, 30000), (40000, 30000)])
def test_discovery_heartbeat_interval_not_less_than_timeout(mesh, interval, timeout):
    extra = (
        "      discovery:\n        type: relay\n        heartbeat:\n"
        f"          interval: {interval}\n          timeout: {timeout}\n"
    )
    data = fail(create(mesh, "hb", local(extra=extra)))
    assert ("spec.regions.local.discovery.heartbeat", "invalid") in error_set(data)


# ---------------------------------------------------------------- regions: remotes


def test_remotes_order_and_optional_fields(mesh):
    body = LOCAL_MIN + (
        "    remotes:\n"
        "      - name: zz\n        url: https://zz.example.com\n"
        "      - name: aa\n        url: https://aa.example.com\n        credentialRef: cred\n"
        "        namespace: ns\n        clusterRef: c1\n"
    )
    data = ok(create(mesh, "rem", body))
    expected = [
        {"name": "zz", "url": "https://zz.example.com"},
        {"name": "aa", "url": "https://aa.example.com", "credentialRef": "cred", "namespace": "ns", "clusterRef": "c1"},
    ]
    assert data["spec"]["regions"]["remotes"] == expected
    assert describe(mesh, "rem")["spec"]["regions"]["remotes"] == expected


def test_remotes_empty_array_accepted(mesh):
    data = ok(create(mesh, "rem0", LOCAL_MIN + "    remotes: []\n"))
    assert data["spec"]["regions"].get("remotes", []) == []


def test_remotes_duplicate_name_on_later_index(mesh):
    body = LOCAL_MIN + (
        "    remotes:\n"
        "      - name: a\n        url: https://a1\n"
        "      - name: b\n        url: https://b\n"
        "      - name: a\n        url: https://a2\n"
    )
    data = fail(create(mesh, "dup", body))
    errs = error_set(data)
    assert ("spec.regions.remotes[2].name", "duplicate") in errs
    assert ("spec.regions.remotes[0].name", "duplicate") not in errs
    assert_not_created(mesh, "dup")


# ---------------------------------------------------------------- LiveMigration restriction


def test_live_migration_with_regions_rejected_on_create(mesh):
    data = fail(create(mesh, "lm", LOCAL_MIN + "  migration:\n    strategy: LiveMigration"))
    assert LIVE_MSG in messages(data, "spec.migration.strategy", "invalid")
    assert_not_created(mesh, "lm")


def test_live_migration_without_regions_accepted(mesh):
    data = ok(create(mesh, "lm0", "  migration:\n    strategy: LiveMigration"))
    assert data["spec"]["migration"]["strategy"] == "LiveMigration"


def test_live_migration_rejected_on_update_of_regional_mesh(mesh):
    ok(create(mesh, "lmu", LOCAL_MIN))
    data = fail(update(mesh, "lmu", "  migration:\n    strategy: LiveMigration"))
    assert LIVE_MSG in messages(data, "spec.migration.strategy", "invalid")
    assert describe(mesh, "lmu")["spec"]["migration"]["strategy"] == "FullStop"


def test_regions_added_on_update_to_live_migration_mesh_rejected(mesh):
    ok(create(mesh, "lmu2", "  migration:\n    strategy: LiveMigration"))
    data = fail(update(mesh, "lmu2", LOCAL_MIN))
    assert LIVE_MSG in messages(data, "spec.migration.strategy", "invalid")
    assert "regions" not in describe(mesh, "lmu2")["spec"]


# ---------------------------------------------------------------- configBundleRef


def test_config_bundle_ref_create(mesh):
    data = ok(create(mesh, "cb", "  configBundleRef: bundle-a"))
    assert data["spec"]["configBundleRef"] == "bundle-a"
    assert "configRefresh" not in data["status"]
    desc = describe(mesh, "cb")
    assert desc["spec"]["configBundleRef"] == "bundle-a"
    assert "configRefresh" not in desc["status"]


def test_config_bundle_ref_invalid_on_create(mesh):
    data = fail(create(mesh, "cbbad", "  configBundleRef: 42"))
    assert ("spec.configBundleRef", "invalid") in error_set(data)
    assert_not_created(mesh, "cbbad")


def test_config_bundle_ref_change_produces_transient_refresh(mesh):
    ok(create(mesh, "cbc", "  configBundleRef: bundle-a"))
    data = ok(update(mesh, "cbc", "  configBundleRef: bundle-b"))
    assert data["spec"]["configBundleRef"] == "bundle-b"
    assert data["status"]["configRefresh"] == {
        "currentRef": "bundle-b",
        "pending": True,
        "previousRef": "bundle-a",
    }
    desc = describe(mesh, "cbc")
    assert desc["spec"]["configBundleRef"] == "bundle-b"
    assert "configRefresh" not in desc["status"]


def test_config_bundle_ref_first_value_on_update(mesh):
    ok(create(mesh, "cbf"))
    data = ok(update(mesh, "cbf", "  configBundleRef: bundle-x"))
    assert data["status"]["configRefresh"] == {
        "currentRef": "bundle-x",
        "pending": True,
        "previousRef": None,
    }


def test_config_bundle_ref_omitted_keeps_value(mesh):
    ok(create(mesh, "cbk", "  configBundleRef: bundle-a"))
    data = ok(update(mesh, "cbk", "  instances: 2"))
    assert data["spec"]["configBundleRef"] == "bundle-a"
    assert "configRefresh" not in data["status"]
    assert describe(mesh, "cbk")["spec"]["configBundleRef"] == "bundle-a"


def test_config_bundle_ref_same_value_no_refresh(mesh):
    ok(create(mesh, "cbs", "  configBundleRef: bundle-a"))
    data = ok(update(mesh, "cbs", "  configBundleRef: bundle-a"))
    assert "configRefresh" not in data["status"]


def test_config_bundle_ref_null_clears(mesh):
    ok(create(mesh, "cbn", "  configBundleRef: bundle-a"))
    data = ok(update(mesh, "cbn", "  configBundleRef: null"))
    assert "configBundleRef" not in data["spec"]
    assert data["status"]["configRefresh"] == {
        "currentRef": None,
        "pending": True,
        "previousRef": "bundle-a",
    }
    desc = describe(mesh, "cbn")
    assert "configBundleRef" not in desc["spec"]
    assert "configRefresh" not in desc["status"]


# ---------------------------------------------------------------- extensions


def test_extensions_order_and_integrity(mesh):
    body = (
        "  extensions:\n"
        "    - url: https://ext.example.com/a.jar\n      integrity: sha256-abc\n"
        "    - artifact: org.example:ext:1.0\n"
    )
    data = ok(create(mesh, "ext", body))
    expected = [
        {"url": "https://ext.example.com/a.jar", "integrity": "sha256-abc"},
        {"artifact": "org.example:ext:1.0"},
    ]
    assert data["spec"]["extensions"] == expected
    assert describe(mesh, "ext")["spec"]["extensions"] == expected


@pytest.mark.parametrize(
    "entry",
    [
        "{url: https://a, artifact: b}",
        "{integrity: sha256-abc}",
    ],
)
def test_extensions_exactly_one_source(mesh, entry):
    body = f"  extensions:\n    - url: https://ok\n    - {entry}"
    data = fail(create(mesh, "extbad", body))
    assert EXT_MSG in messages(data, "spec.extensions[1]", "invalid")
    assert ("spec.extensions[0]", "invalid") not in error_set(data)
    assert_not_created(mesh, "extbad")
