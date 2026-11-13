"""Acceptance tests for regions, telemetry tags, placement, config bundle refresh and extensions."""

import pytest

from conftest import error_pairs


# --- helpers -------------------------------------------------------------------


def update(mesh, content):
    path = mesh.write(content)
    return mesh.run("update", "-f", str(path))


def ok(code, data):
    assert code == 0, data
    assert isinstance(data, dict) and "errors" not in data, data
    return data


def create_ok(mesh, content):
    return ok(*mesh.create(content))


def update_ok(mesh, content):
    return ok(*update(mesh, content))


def describe(mesh, name="tp"):
    return ok(*mesh.run("describe", name))


def conds(data):
    cs = data["status"]["conditions"]
    types = [c["type"] for c in cs]
    assert types == sorted(types), types
    return {c["type"]: c for c in cs}


def assert_rejected(mesh, content, field, type_):
    code, data = mesh.create(content)
    assert code != 0, data
    assert (field, type_) in error_pairs(data), data
    _, listed = mesh.run("list")
    assert listed == []
    return data


def doc(extra="", tags=None, name="tp"):
    out = f"metadata:\n  name: {name}\n"
    if tags is not None:
        out += "  tags:\n"
        for k, v in tags.items():
            out += f'    "{k}": "{v}"\n'
    out += "spec:\n  instances: 2\n"
    if extra:
        out += extra.rstrip("\n") + "\n"
    return out


def regions(local_body="", remotes=None, name="us-east", expose="Internal"):
    out = "  regions:\n    local:\n"
    if name is not None:
        out += f"      name: {name}\n"
    if expose is not None:
        out += f"      expose:\n        type: {expose}\n"
    if local_body:
        for line in local_body.strip("\n").split("\n"):
            out += "      " + line + "\n"
    if remotes is not None:
        out += "    remotes: " + remotes + "\n"
    return out


KEYSTORE = "{secretRef: s1, alias: a1, filename: f1.p12}"
DEFAULT_DISCOVERY = {
    "type": "relay",
    "heartbeat": {"enabled": True, "interval": 10000, "timeout": 30000},
}
DEFAULT_PLACEMENT = {"affinity": {"type": "preferred", "scope": "node"}}


# --- always-present output ------------------------------------------------------


def test_placement_and_telemetry_present_by_default(mesh):
    data = create_ok(mesh, doc())
    assert data["spec"]["placement"] == DEFAULT_PLACEMENT
    assert data["status"]["telemetryProbe"] == {"enabled": True}
    d = describe(mesh)
    assert d["spec"]["placement"] == DEFAULT_PLACEMENT
    assert d["status"]["telemetryProbe"] == {"enabled": True}


# --- tags -----------------------------------------------------------------------


def test_tags_persisted(mesh):
    tags = {"team": "core", "env": "prod", "mesh.io/telemetry": "true"}
    data = create_ok(mesh, doc(tags=tags))
    assert data["metadata"]["tags"] == tags
    assert describe(mesh)["metadata"]["tags"] == tags


# --- single region ---------------------------------------------------------------


def test_single_region_has_no_region_conditions(mesh):
    data = create_ok(mesh, doc())
    c = conds(data)
    assert "DiscoveryRelayReady" not in c
    assert "RegionViewFormed" not in c
    assert "regions" not in data["spec"]


# --- regions: valid ---------------------------------------------------------------


def test_regions_minimal_defaults(mesh):
    data = create_ok(mesh, doc(regions()))
    local = data["spec"]["regions"]["local"]
    assert local["name"] == "us-east"
    assert local["expose"]["type"] == "Internal"
    assert local["discovery"] == DEFAULT_DISCOVERY
    assert "maxRelayNodes" not in local
    assert "encryption" not in local
    assert data.get("warnings", []) == []
    assert describe(mesh)["spec"]["regions"] == data["spec"]["regions"]


@pytest.mark.parametrize("expose", ["Internal", "DirectPort", "Balancer"])
def test_regions_expose_types_accepted(mesh, expose):
    data = create_ok(mesh, doc(regions(expose=expose)))
    assert data["spec"]["regions"]["local"]["expose"]["type"] == expose


def test_regions_gateway_with_transport_keystore(mesh):
    body = f"encryption:\n  transportKeyStore: {KEYSTORE}\n  trustStore: {KEYSTORE}\n"
    data = create_ok(mesh, doc(regions(body, expose="Gateway")))
    enc = data["spec"]["regions"]["local"]["encryption"]
    assert enc["protocol"] == "TLSv1.3"
    assert enc["transportKeyStore"] == {"secretRef": "s1", "alias": "a1", "filename": "f1.p12"}
    assert enc["trustStore"] == {"secretRef": "s1", "alias": "a1", "filename": "f1.p12"}
    assert "relayKeyStore" not in enc
    assert data.get("warnings", []) == []


def test_regions_conditions_added_and_stable_unaffected(mesh):
    data = create_ok(mesh, doc(regions()))
    c = conds(data)
    assert c["DiscoveryRelayReady"] == {"type": "DiscoveryRelayReady", "status": "False", "message": ""}
    assert c["RegionViewFormed"] == {"type": "RegionViewFormed", "status": "False", "message": ""}
    assert data["status"]["stable"] is True
    c2 = conds(describe(mesh))
    assert "DiscoveryRelayReady" in c2 and "RegionViewFormed" in c2


def test_max_relay_nodes_preserved(mesh):
    data = create_ok(mesh, doc(regions("maxRelayNodes: 3")))
    assert data["spec"]["regions"]["local"]["maxRelayNodes"] == 3


@pytest.mark.parametrize("protocol", ["TLSv1.2", "TLSv1.3"])
def test_encryption_protocol_accepted(mesh, protocol):
    body = f"encryption:\n  protocol: {protocol}\n  trustStore: {KEYSTORE}\n"
    data = create_ok(mesh, doc(regions(body)))
    assert data["spec"]["regions"]["local"]["encryption"]["protocol"] == protocol


def test_missing_truststore_warns(mesh):
    body = f"encryption:\n  relayKeyStore: {KEYSTORE}\n"
    code, data = mesh.create(doc(regions(body)))
    data = ok(code, data)
    ws = data.get("warnings", [])
    assert ws, data
    assert any(w["field"].startswith("spec.regions.local.encryption") for w in ws), ws
    for w in ws:
        assert isinstance(w["message"], str) and w["message"]
    assert describe(mesh)["metadata"]["name"] == "tp"


def test_remotes_preserved_in_order(mesh):
    remotes = (
        "[{name: zeta, url: 'https://z.example:7800'},"
        " {name: alpha, url: 'https://a.example:7800', credentialRef: cred,"
        " namespace: ns, clusterRef: c1}]"
    )
    data = create_ok(mesh, doc(regions(remotes=remotes)))
    assert data["spec"]["regions"]["remotes"] == [
        {"name": "zeta", "url": "https://z.example:7800"},
        {
            "name": "alpha",
            "url": "https://a.example:7800",
            "credentialRef": "cred",
            "namespace": "ns",
            "clusterRef": "c1",
        },
    ]


def test_remotes_empty_array_allowed(mesh):
    data = create_ok(mesh, doc(regions(remotes="[]")))
    assert data["spec"]["regions"]["local"]["name"] == "us-east"


# --- regions: invalid -----------------------------------------------------------


def test_regions_missing_local(mesh):
    assert_rejected(mesh, doc("  regions:\n    remotes: []\n"), "spec.regions.local", "required")


def test_regions_missing_local_name(mesh):
    assert_rejected(mesh, doc(regions(name=None)), "spec.regions.local.name", "required")


def test_regions_missing_expose_type(mesh):
    assert_rejected(mesh, doc(regions(expose=None)), "spec.regions.local.expose.type", "required")


def test_regions_invalid_expose_type(mesh):
    assert_rejected(
        mesh, doc(regions(expose="NodePort")), "spec.regions.local.expose.type", "invalid"
    )


@pytest.mark.parametrize("value", ["0", "-1", "null", '"3"'])
def test_invalid_max_relay_nodes(mesh, value):
    assert_rejected(
        mesh,
        doc(regions(f"maxRelayNodes: {value}")),
        "spec.regions.local.maxRelayNodes",
        "invalid",
    )


def test_invalid_encryption_protocol(mesh):
    body = f"encryption:\n  protocol: TLSv1.1\n  trustStore: {KEYSTORE}\n"
    assert_rejected(
        mesh, doc(regions(body)), "spec.regions.local.encryption.protocol", "invalid"
    )


def test_non_object_encryption(mesh):
    assert_rejected(
        mesh, doc(regions("encryption: tls")), "spec.regions.local.encryption", "invalid"
    )


def test_gateway_requires_transport_keystore(mesh):
    body = f"encryption:\n  trustStore: {KEYSTORE}\n"
    assert_rejected(
        mesh,
        doc(regions(body, expose="Gateway")),
        "spec.regions.local.encryption.transportKeyStore",
        "required",
    )


def test_gateway_without_encryption_requires_transport_keystore(mesh):
    assert_rejected(
        mesh,
        doc(regions(expose="Gateway")),
        "spec.regions.local.encryption.transportKeyStore",
        "required",
    )


@pytest.mark.parametrize("missing", ["secretRef", "alias", "filename"])
def test_keystore_missing_subfield(mesh, missing):
    fields = {"secretRef": "s1", "alias": "a1", "filename": "f1.p12"}
    del fields[missing]
    ks = "{" + ", ".join(f"{k}: {v}" for k, v in fields.items()) + "}"
    body = f"encryption:\n  relayKeyStore: {ks}\n  trustStore: {KEYSTORE}\n"
    assert_rejected(
        mesh,
        doc(regions(body)),
        f"spec.regions.local.encryption.relayKeyStore.{missing}",
        "required",
    )


def test_invalid_discovery_type(mesh):
    assert_rejected(
        mesh,
        doc(regions("discovery:\n  type: dns")),
        "spec.regions.local.discovery.type",
        "invalid",
    )


def test_non_object_discovery(mesh):
    assert_rejected(
        mesh, doc(regions("discovery: relay")), "spec.regions.local.discovery", "invalid"
    )


@pytest.mark.parametrize("interval,timeout", [(30000, 30000), (40000, 30000)])
def test_heartbeat_interval_not_less_than_timeout(mesh, interval, timeout):
    body = (
        "discovery:\n  type: relay\n  heartbeat:\n    enabled: true\n"
        f"    interval: {interval}\n    timeout: {timeout}\n"
    )
    assert_rejected(
        mesh, doc(regions(body)), "spec.regions.local.discovery.heartbeat", "invalid"
    )


def test_valid_custom_heartbeat(mesh):
    body = (
        "discovery:\n  type: relay\n  heartbeat:\n    enabled: true\n"
        "    interval: 5000\n    timeout: 20000\n"
    )
    data = create_ok(mesh, doc(regions(body)))
    assert data["spec"]["regions"]["local"]["discovery"] == {
        "type": "relay",
        "heartbeat": {"enabled": True, "interval": 5000, "timeout": 20000},
    }


def test_duplicate_remote_name(mesh):
    remotes = (
        "[{name: a, url: 'https://a1'}, {name: b, url: 'https://b'},"
        " {name: a, url: 'https://a2'}]"
    )
    data = assert_rejected(
        mesh, doc(regions(remotes=remotes)), "spec.regions.remotes[2].name", "duplicate"
    )
    assert ("spec.regions.remotes[0].name", "duplicate") not in error_pairs(data)


def test_truststore_warning_suppressed_on_error(mesh):
    body = f"encryption:\n  protocol: SSLv3\n  relayKeyStore: {KEYSTORE}\n"
    data = assert_rejected(
        mesh, doc(regions(body)), "spec.regions.local.encryption.protocol", "invalid"
    )
    assert "warnings" not in data


# --- LiveMigration restriction ---------------------------------------------------

LIVE_MSG = "LiveMigration strategy is not supported with multi-region topology"


def test_live_migration_rejected_with_regions_create(mesh):
    data = assert_rejected(
        mesh,
        doc("  migration:\n    strategy: LiveMigration\n" + regions()),
        "spec.migration.strategy",
        "invalid",
    )
    msgs = [e["message"] for e in data["errors"] if e["field"] == "spec.migration.strategy"]
    assert LIVE_MSG in msgs


def test_live_migration_rejected_with_regions_update(mesh):
    create_ok(mesh, doc(regions()))
    before = describe(mesh)
    code, data = update(
        mesh, "metadata:\n  name: tp\nspec:\n  migration:\n    strategy: LiveMigration\n"
    )
    assert code != 0, data
    assert ("spec.migration.strategy", "invalid") in error_pairs(data)
    msgs = [e["message"] for e in data["errors"] if e["field"] == "spec.migration.strategy"]
    assert LIVE_MSG in msgs
    assert describe(mesh) == before


def test_live_migration_allowed_single_region(mesh):
    data = create_ok(mesh, doc("  migration:\n    strategy: LiveMigration\n"))
    assert data["spec"]["migration"]["strategy"] == "LiveMigration"


# --- telemetry ---------------------------------------------------------------------


def test_telemetry_labels(mesh):
    tags = {
        "mesh.io/targetLabels": "region,env",
        "mesh.io/instanceLabels": "zone",
    }
    data = create_ok(mesh, doc(tags=tags))
    assert data["status"]["telemetryProbe"] == {
        "enabled": True,
        "labels": {"targetLabels": ["region", "env"], "instanceLabels": ["zone"]},
    }
    assert describe(mesh)["status"]["telemetryProbe"] == data["status"]["telemetryProbe"]


def test_telemetry_all_label_categories(mesh):
    tags = {
        "mesh.io/telemetry": "true",
        "mesh.io/targetLabels": "b,a",
        "mesh.io/probeTargetLabels": "p",
        "mesh.io/instanceLabels": "z,y,x",
    }
    data = create_ok(mesh, doc(tags=tags))
    assert data["status"]["telemetryProbe"] == {
        "enabled": True,
        "labels": {
            "targetLabels": ["b", "a"],
            "probeTargetLabels": ["p"],
            "instanceLabels": ["z", "y", "x"],
        },
    }


def test_telemetry_explicit_true_no_labels(mesh):
    data = create_ok(mesh, doc(tags={"mesh.io/telemetry": "true"}))
    assert data["status"]["telemetryProbe"] == {"enabled": True}


def test_telemetry_disabled_only_enabled_false(mesh):
    tags = {"mesh.io/telemetry": "false", "mesh.io/targetLabels": "region,env"}
    data = create_ok(mesh, doc(tags=tags))
    assert data["status"]["telemetryProbe"] == {"enabled": False}
    assert describe(mesh)["status"]["telemetryProbe"] == {"enabled": False}


# --- placement ---------------------------------------------------------------------


def test_placement_explicit_values(mesh):
    data = create_ok(
        mesh, doc("  placement:\n    affinity:\n      type: required\n      scope: zone\n")
    )
    assert data["spec"]["placement"] == {"affinity": {"type": "required", "scope": "zone"}}
    assert describe(mesh)["spec"]["placement"] == data["spec"]["placement"]


def test_placement_partial_defaults(mesh):
    data = create_ok(mesh, doc("  placement:\n    affinity:\n      scope: zone\n"))
    assert data["spec"]["placement"] == {"affinity": {"type": "preferred", "scope": "zone"}}


def test_placement_empty_object_defaults(mesh):
    data = create_ok(mesh, doc("  placement: {}\n"))
    assert data["spec"]["placement"] == DEFAULT_PLACEMENT


def test_placement_non_object(mesh):
    assert_rejected(mesh, doc("  placement: zone\n"), "spec.placement", "invalid")


def test_placement_affinity_non_object(mesh):
    assert_rejected(
        mesh, doc("  placement:\n    affinity: required\n"), "spec.placement.affinity", "invalid"
    )


def test_placement_invalid_type(mesh):
    assert_rejected(
        mesh,
        doc("  placement:\n    affinity:\n      type: always\n"),
        "spec.placement.affinity.type",
        "invalid",
    )


def test_placement_invalid_scope(mesh):
    assert_rejected(
        mesh,
        doc("  placement:\n    affinity:\n      scope: rack\n"),
        "spec.placement.affinity.scope",
        "invalid",
    )


# --- config bundle ref ---------------------------------------------------------------


def cb_update(mesh, value_line):
    return update(mesh, "metadata:\n  name: tp\nspec:\n" + value_line)


def test_config_bundle_ref_create(mesh):
    data = create_ok(mesh, doc("  configBundleRef: bundle-a\n"))
    assert data["spec"]["configBundleRef"] == "bundle-a"
    assert "configRefresh" not in data["status"]
    assert describe(mesh)["spec"]["configBundleRef"] == "bundle-a"


def test_config_bundle_ref_invalid_on_create(mesh):
    assert_rejected(mesh, doc("  configBundleRef: 42\n"), "spec.configBundleRef", "invalid")


def test_config_bundle_ref_change_produces_refresh(mesh):
    create_ok(mesh, doc("  configBundleRef: bundle-a\n"))
    data = ok(*cb_update(mesh, "  configBundleRef: bundle-b\n"))
    assert data["spec"]["configBundleRef"] == "bundle-b"
    assert data["status"]["configRefresh"] == {
        "currentRef": "bundle-b",
        "pending": True,
        "previousRef": "bundle-a",
    }
    d = describe(mesh)
    assert d["spec"]["configBundleRef"] == "bundle-b"
    assert "configRefresh" not in d["status"]


def test_config_bundle_ref_first_value(mesh):
    create_ok(mesh, doc())
    data = ok(*cb_update(mesh, "  configBundleRef: bundle-a\n"))
    assert data["status"]["configRefresh"] == {
        "currentRef": "bundle-a",
        "pending": True,
        "previousRef": None,
    }
    assert "configRefresh" not in describe(mesh)["status"]


def test_config_bundle_ref_cleared_with_null(mesh):
    create_ok(mesh, doc("  configBundleRef: bundle-a\n"))
    data = ok(*cb_update(mesh, "  configBundleRef: null\n"))
    assert "configBundleRef" not in data["spec"]
    assert data["status"]["configRefresh"] == {
        "currentRef": None,
        "pending": True,
        "previousRef": "bundle-a",
    }
    d = describe(mesh)
    assert "configBundleRef" not in d["spec"]
    assert "configRefresh" not in d["status"]


def test_config_bundle_ref_omitted_keeps_value(mesh):
    create_ok(mesh, doc("  configBundleRef: bundle-a\n"))
    data = ok(*cb_update(mesh, "  instances: 3\n"))
    assert data["spec"]["configBundleRef"] == "bundle-a"
    assert "configRefresh" not in data["status"]
    assert describe(mesh)["spec"]["configBundleRef"] == "bundle-a"


def test_config_bundle_ref_same_value_no_refresh(mesh):
    create_ok(mesh, doc("  configBundleRef: bundle-a\n"))
    data = ok(*cb_update(mesh, "  configBundleRef: bundle-a\n"))
    assert data["spec"]["configBundleRef"] == "bundle-a"
    assert "configRefresh" not in data["status"]


def test_config_refresh_not_carried_to_next_update(mesh):
    create_ok(mesh, doc("  configBundleRef: bundle-a\n"))
    ok(*cb_update(mesh, "  configBundleRef: bundle-b\n"))
    data = ok(*cb_update(mesh, "  instances: 3\n"))
    assert "configRefresh" not in data["status"]


# --- extensions ---------------------------------------------------------------------


def test_extensions_preserved_in_order(mesh):
    ext = (
        "  extensions:\n"
        "    - url: https://ext.example/z.jar\n"
        "      integrity: sha256-abc\n"
        "    - artifact: org.example:a:1.0\n"
    )
    data = create_ok(mesh, doc(ext))
    assert data["spec"]["extensions"] == [
        {"url": "https://ext.example/z.jar", "integrity": "sha256-abc"},
        {"artifact": "org.example:a:1.0"},
    ]
    assert describe(mesh)["spec"]["extensions"] == data["spec"]["extensions"]


@pytest.mark.parametrize(
    "entry",
    [
        "{url: 'https://x', artifact: 'g:a:1'}",
        "{integrity: sha256-abc}",
    ],
)
def test_extensions_exactly_one_source(mesh, entry):
    ext = f"  extensions:\n    - artifact: ok:a:1\n    - {entry}\n"
    data = assert_rejected(mesh, doc(ext), "spec.extensions[1]", "invalid")
    msgs = [e["message"] for e in data["errors"] if e["field"] == "spec.extensions[1]"]
    assert "exactly one of 'url' or 'artifact' must be set" in msgs
    assert ("spec.extensions[0]", "invalid") not in error_pairs(data)
